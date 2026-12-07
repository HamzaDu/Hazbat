"""Load the synthetic world, or the real sample files, into the dev database.

    # 30 runs: mixing, coating, scans, cells, cycling
    python3 -m scripts.load_world --synthetic
    # the files in data/real/ (placeholder IDs)
    python3 -m scripts.load_world --real
    python3 -m scripts.load_world --remove-synthetic
    python3 -m scripts.load_world --remove-real

Loading again first removes what the same option loaded before. The real files are
unrelated runs, so their placeholder lineage (REAL-... IDs) is not a real lineage.
Real values are never printed.
"""

import argparse
import io
import shutil
from pathlib import Path

import numpy as np
import pandas as pd

from core.db import get_connection
from scripts.synth import cycling as synth_cycling
from scripts.synth import mesys as synth_mesys
from scripts.synth import mixer as synth_mixer
from scripts.synth.world import make_world
from services.cycle_protocol import fill_after_upload
from services.cycling import upload_path
from services.mesys import save_scan, suggest_gauge
from services.mixing import save_mixing_run

PROJECT = "LEAP"
MADE_BY = "ml-demo"
REAL_DIR = Path("data/real")
SOLID_MASS_G = 100.0  # active + binder + conductive additive per synthetic slurry

# Synthetic materials: id, chemistry, role in the slurry, share of the solids
SYNTHETIC_MATERIALS = (
    ("SYN-MAT-ACT", "NMC (synthetic)", "Active material", 0.96),
    ("SYN-MAT-CB", "Carbon black (synthetic)", "Conductive additive", 0.02),
    ("SYN-MAT-PVDF", "PVDF (synthetic)", "Binder", 0.02),
)
SOLVENT_MATERIAL = ("SYN-MAT-NMP", "NMP (synthetic)")

REAL_MATERIAL = "REAL-MAT-ACT"
REAL_MESYS_COATING = "REAL-CAT-0001"
REAL_MPR_COATING = "REAL-CAT-0002"
REAL_MPR_CELL = "REAL-CC-0001"
REAL_MIXING_ID = "MIX-REAL-0001"


def ingredients_for(solids_fraction):
    """(material_id, role, mass_g) triples whose solids / total mass equals
    solids_fraction."""
    rows = []
    for material_id, _chemistry, role, share in SYNTHETIC_MATERIALS:
        rows.append((material_id, role, round(SOLID_MASS_G * share, 4)))
    solvent_g = SOLID_MASS_G * (1.0 - solids_fraction) / solids_fraction
    rows.append((SOLVENT_MATERIAL[0], "Solvent", round(solvent_g, 4)))
    return rows


def add_material(cur, material_id, chemistry):
    cur.execute(
        "INSERT INTO tbl_materials (material_id, chemistry) VALUES (%s, %s) "
        "ON CONFLICT (material_id) DO NOTHING",
        (material_id, chemistry),
    )


def add_coating(cur, coating_id, material_id, gsm=None, porosity=None):
    cur.execute(
        "INSERT INTO tbl_coating (coating_id, material_id, project, made_by, "
        "coat_weight_gsm, porosity) VALUES (%s, %s, %s, %s, %s, %s)",
        (coating_id, material_id, PROJECT, MADE_BY, gsm, porosity),
    )


def delete_rows(cur, statements):
    """Run (SQL, params) deletes in order. The SQL comes from the callers below."""
    for statement, params in statements:
        cur.execute(statement, params)


def remove_synthetic():
    runs = make_world()
    mixing_ids = []
    for run in runs:
        mixing_ids.append(run["mixing_id"])
    conn = get_connection()
    cur = conn.cursor()
    try:
        delete_rows(
            cur,
            [
                ("DELETE FROM tbl_cycling_data WHERE source = %s", ("synthetic",)),
                ("DELETE FROM tbl_coincell WHERE coincell_id LIKE %s", ("SYN-CAT-%",)),
                (
                    "DELETE FROM tbl_coating_scan WHERE coating_id LIKE %s",
                    ("SYN-CAT-%",),
                ),
                ("DELETE FROM tbl_coating WHERE coating_id LIKE %s", ("SYN-CAT-%",)),
                (
                    "DELETE FROM tbl_mixing_run WHERE mixing_id = ANY(%s)",
                    (mixing_ids,),
                ),
                ("DELETE FROM tbl_materials WHERE material_id LIKE %s", ("SYN-MAT-%",)),
            ],
        )
        conn.commit()
    finally:
        cur.close()
        conn.close()


def load_synthetic(n_runs=None):
    """Load the shared world. Returns how many runs were loaded."""
    remove_synthetic()
    runs = make_world()
    if n_runs is not None:
        runs = runs[:n_runs]
    rng = np.random.default_rng(synth_mesys.SEED + 2)
    mesys_files, _ = synth_mesys.render_world(n_runs)

    conn = get_connection()
    cur = conn.cursor()
    try:
        for material_id, chemistry, _role, _share in SYNTHETIC_MATERIALS:
            add_material(cur, material_id, chemistry)
        add_material(cur, *SOLVENT_MATERIAL)
        # Coating weight and porosity are plain noise: no effect is planted on them.
        for run in runs:
            gsm = float(rng.uniform(140.0, 160.0))
            porosity = float(rng.uniform(0.30, 0.35))
            add_coating(cur, run["coating_id"], "SYN-MAT-ACT", gsm, porosity)
            for cell_id in run["cell_ids"]:
                cur.execute(
                    "INSERT INTO tbl_coincell (coincell_id, coating_id, project, "
                    "made_by, cell_type) VALUES (%s, %s, %s, %s, %s)",
                    (cell_id, run["coating_id"], PROJECT, MADE_BY, "synthetic"),
                )
        conn.commit()
    finally:
        cur.close()
        conn.close()

    for run in runs:
        save_mixing_run(
            run["mixing_id"],
            PROJECT,
            MADE_BY,
            f"{run['mixing_id']}.xlsx",
            synth_mixer.render_run(run),
            ingredients_for(run["solids_fraction"]),
            coating_id=run["coating_id"],
        )
        pair = mesys_files[run["coating_id"]]
        for gauge in ("wet", "dry"):
            data, truth = pair[gauge]
            save_scan(run["coating_id"], gauge, truth["filename"], data, None)

    tables = synth_cycling.make_world_tables()
    wanted = {}
    for run in runs:
        for cell_id in run["cell_ids"]:
            wanted[cell_id] = tables["cells"][cell_id]
    synth_cycling.load_world_tables({"cells": wanted})
    return len(runs)


def mixer_csv_to_xlsx(path):
    """The real mixer export is a latin-1 .csv; the parser reads .xlsx."""
    frame = pd.read_csv(path, encoding="latin-1")
    frame["Date [yyyy-MM-dd]"] = pd.to_datetime(frame.iloc[:, 0], dayfirst=True)
    times = pd.to_datetime(frame.iloc[:, 1], format="%H:%M:%S")
    frame["Time [hh:mm:ss]"] = times.dt.time
    buffer = io.BytesIO()
    frame.to_excel(buffer, index=False)
    return buffer.getvalue()


def remove_real():
    conn = get_connection()
    cur = conn.cursor()
    try:
        delete_rows(
            cur,
            [
                ("DELETE FROM tbl_cycling_data WHERE record_id = %s", (REAL_MPR_CELL,)),
                ("DELETE FROM tbl_coincell WHERE coincell_id = %s", (REAL_MPR_CELL,)),
                (
                    "DELETE FROM tbl_coating_scan WHERE coating_id LIKE %s",
                    ("REAL-CAT-%",),
                ),
                ("DELETE FROM tbl_coating WHERE coating_id LIKE %s", ("REAL-CAT-%",)),
                ("DELETE FROM tbl_mixing_run WHERE mixing_id = %s", (REAL_MIXING_ID,)),
                (
                    "DELETE FROM tbl_materials WHERE material_id LIKE %s",
                    ("REAL-MAT-%",),
                ),
            ],
        )
        conn.commit()
    finally:
        cur.close()
        conn.close()


def load_real():
    """Load whatever is in data/real/. Returns a PASS/FAIL line per source."""
    remove_real()
    conn = get_connection()
    cur = conn.cursor()
    try:
        add_material(cur, REAL_MATERIAL, None)
        add_coating(cur, REAL_MESYS_COATING, REAL_MATERIAL)
        add_coating(cur, REAL_MPR_COATING, REAL_MATERIAL)
        cur.execute(
            "INSERT INTO tbl_coincell (coincell_id, coating_id, project, made_by) "
            "VALUES (%s, %s, %s, %s)",
            (REAL_MPR_CELL, REAL_MPR_COATING, PROJECT, MADE_BY),
        )
        conn.commit()
    finally:
        cur.close()
        conn.close()

    results = []
    for path in sorted((REAL_DIR / "mixer").glob("*.csv")):
        data = mixer_csv_to_xlsx(path)
        save_mixing_run(REAL_MIXING_ID, PROJECT, MADE_BY, "real_mixer.xlsx", data)
        results.append("mixer: PASS")
    for path in sorted((REAL_DIR / "mesys").glob("*.csv")):
        gauge = suggest_gauge(path.name)
        save_scan(REAL_MESYS_COATING, gauge, path.name, path.read_bytes(), None)
        results.append(f"mesys {gauge}: PASS")
    for path in sorted((REAL_DIR / "mpr").glob("*.mpr")):
        target = upload_path(REAL_MPR_CELL, path.name)
        shutil.copyfile(path, target)
        add_cycling_row(REAL_MPR_CELL, target, path.name)
        results.append("mpr: PASS")
    return results


def add_cycling_row(record_id, target, filename):
    """The same row the upload page writes, then the per-cycle step."""
    from galvani import BioLogic

    data = BioLogic.MPRfile(str(target)).data
    conn = get_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            "INSERT INTO tbl_cycling_data (record_id, filename, file_path, "
            "num_points, num_cycles) VALUES (%s, %s, %s, %s, %s)",
            (
                record_id,
                filename,
                str(target),
                len(data),
                int(data["half cycle"].max()) + 1,
            ),
        )
        conn.commit()
    finally:
        cur.close()
        conn.close()
    fill_after_upload(record_id, str(target), filename)


def main(argv=None):
    parser = argparse.ArgumentParser()
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--synthetic", action="store_true")
    which.add_argument("--real", action="store_true")
    which.add_argument("--remove-synthetic", action="store_true")
    which.add_argument("--remove-real", action="store_true")
    args = parser.parse_args(argv)

    if args.synthetic:
        print(f"Loaded {load_synthetic()} synthetic runs.")
    elif args.real:
        for line in load_real():
            print(line)
    elif args.remove_synthetic:
        remove_synthetic()
        print("Removed the synthetic world.")
    else:
        remove_real()
        print("Removed the real sample rows.")


if __name__ == "__main__":
    main()
