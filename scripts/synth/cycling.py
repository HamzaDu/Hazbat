"""Synthetic cycling data: per-cycle tables for the world, and a Severson-shaped set.

.mpr files cannot be written, so these start at the stage after galvani: rows for
tbl_cycle_summary (services/cycle_tables.py). Fixed seed, so the files never change.

    python3 -m scripts.synth.cycling            # write data/synthetic/cycling/*.json
    python3 -m scripts.synth.cycling --load     # put the world's cells in the database
    python3 -m scripts.synth.cycling --remove   # delete them again
    python3 -m scripts.load_severson data/synthetic/cycling/severson_synthetic.json

Planted effect 5 (docs/ml-investigation/PLANTED.md): each cell fades at its coating's
fade_pct_per_100_cycles, with a little cell-to-cell spread.
"""

import argparse
import json
from pathlib import Path

import numpy as np

from core.db import get_connection
from scripts.synth.world import SEED, make_world
from services.cycle_tables import insert_cycle_table

OUT_DIR = Path("data/synthetic/cycling")
WORLD_FILE = "world_cycles.json"
SEVERSON_FILE = "severson_synthetic.json"
SOURCE = "synthetic"

WORLD_CYCLES = 200
NOMINAL_MAH = 1000.0
FORMATION_CYCLES = 3
FORMATION_C = 0.1
CYCLING_C = 0.5

SEVERSON_CELLS = 60
SEVERSON_LIFE_RANGE = (150, 1000)
SEVERSON_NOMINAL_AH = 1.1
SEVERSON_START_AH = 1.08
SEVERSON_END_AH = 0.88  # 80 % of nominal: the end of life
V_POINTS = 1000
V_TOP, V_BOTTOM = 3.5, 2.0


def rounded(value):
    return round(float(value), 6)


# --- The world's cells ---------------------------------------------------------


def cell_rows(rng, fade_pct_per_100):
    """Per-cycle rows of one cell: capacity falls linearly by fade_pct_per_100 % of
    its first capacity for every 100 cycles; the first cycles are a slow formation."""
    start = NOMINAL_MAH * (1 + rng.normal(0.0, 0.02))
    fade = fade_pct_per_100 * (1 + rng.normal(0.0, 0.1))
    rows = []
    for number in range(1, WORLD_CYCLES + 1):
        noise = rng.normal(0.0, 0.0003)
        discharge = start * (1 - fade / 100 * (number - 1) / 100) * (1 + noise)
        if number == 1:
            efficiency = 0.92
        else:
            efficiency = 0.999 - abs(rng.normal(0.0, 0.0005))
        charge = discharge / efficiency
        c_rate = FORMATION_C if number <= FORMATION_CYCLES else CYCLING_C
        mean_charge = 3.85 + rng.normal(0.0, 0.005)
        mean_discharge = 3.70 + rng.normal(0.0, 0.005)
        rows.append(
            {
                "cycle_no": number,
                "discharge_mah": rounded(discharge),
                "charge_mah": rounded(charge),
                "coulombic_eff": rounded(discharge / charge),
                "charge_time_s": rounded(charge / (c_rate * start) * 3600),
                "charge_energy_mwh": rounded(charge * mean_charge),
                "discharge_energy_mwh": rounded(discharge * mean_discharge),
                "mean_charge_v": rounded(mean_charge),
                "mean_discharge_v": rounded(mean_discharge),
                "c_rate": c_rate,
            }
        )
    return rows


def make_world_tables(run_seed=SEED):
    """{"cells": {cell id: {"mixing_id", "protocol", "fade_pct_per_100_cycles",
    "rows"}}} for every cell of the shared world."""
    rng = np.random.default_rng(run_seed + 1)
    cells = {}
    for run in make_world(run_seed):
        for cell_id in run["cell_ids"]:
            rows = cell_rows(rng, run["fade_pct_per_100_cycles"])
            cells[cell_id] = {
                "mixing_id": run["mixing_id"],
                "protocol": "long_term",
                "fade_pct_per_100_cycles": run["fade_pct_per_100_cycles"],
                "rows": rows,
            }
    return {"cells": cells}


def load_world_tables(tables, conn=None):
    """Insert the cells into tbl_cycling_data (source 'synthetic') and
    tbl_cycle_summary. Commits, unless conn is given. Returns {cell id: cycling_id}."""
    own = conn is None
    if own:
        conn = get_connection()
    ids = {}
    try:
        for cell_id in sorted(tables["cells"]):
            cell = tables["cells"][cell_id]
            info = {
                "source": SOURCE,
                "protocol": cell["protocol"],
                "file_path": f"{SOURCE}:{cell_id}",
                "filename": f"{cell_id}.synthetic",
            }
            ids[cell_id] = insert_cycle_table(conn, cell_id, cell["rows"], info)
        if own:
            conn.commit()
    except Exception:
        if own:
            conn.rollback()
        raise
    finally:
        if own:
            conn.close()
    return ids


def remove_synthetic():
    """Delete every synthetic file and its per-cycle rows (they go with the file)."""
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("DELETE FROM tbl_cycling_data WHERE source = %s", (SOURCE,))
    count = cur.rowcount
    conn.commit()
    cur.close()
    conn.close()
    return count


# --- Severson-shaped cells -----------------------------------------------------


def voltage_fraction():
    """How far through its discharge a cell is at each grid voltage (0 to 1)."""
    grid = np.linspace(V_TOP, V_BOTTOM, V_POINTS)
    return ((V_TOP - grid) / (V_TOP - V_BOTTOM)) ** 0.6


def severson_cell(rng, cycle_life):
    """One cell in the format of services/cycle_tables.py. Capacity (Ah) falls from
    about 1.08 to 0.88 (80 % of nominal) at cycle_life and the test runs 15 %
    longer. A faster fade also gives a bigger change in the discharge curve between
    cycles 10 and 100, which is what the early-life features pick up."""
    n_cycles = int(cycle_life * 1.15)
    start = SEVERSON_START_AH * (1 + rng.normal(0.0, 0.005))
    numbers = np.arange(1, n_cycles + 1)
    drop = (start - SEVERSON_END_AH) * (numbers / cycle_life) ** 1.15
    qd = start - drop + rng.normal(0.0, 0.002, n_cycles)
    qc = qd / (0.999 - abs(rng.normal(0.0, 0.0005, n_cycles)))
    policy_minutes = rng.uniform(8.0, 14.0)
    chargetime = policy_minutes + rng.normal(0.0, 0.05, n_cycles)
    resistance = 0.016 + 0.00002 * numbers + rng.normal(0.0, 0.0002, n_cycles)
    temperature = 31.0 + rng.normal(0.0, 0.3, n_cycles)

    shape = voltage_fraction()
    curves = {}
    spread = 0.3 * (1 + rng.normal(0.0, 0.5))  # cell-to-cell change of curve shape
    for index in (9, 99):
        base = qd[index] * shape
        bump = spread * (qd[0] - qd[index]) * np.sin(np.pi * shape)
        noise = rng.normal(0.0, 0.0002, V_POINTS)
        curves[str(index)] = {"Qdlin": [rounded(x) for x in base + bump + noise]}
    summary = {
        "QD": [rounded(x) for x in qd],
        "QC": [rounded(x) for x in qc],
        "chargetime": [rounded(x) for x in chargetime],
        "IR": [rounded(x) for x in resistance],
        "Tmax": [rounded(x) for x in temperature],
    }
    return {
        "cycle_life": int(cycle_life),
        "charge_policy": f"synthetic {policy_minutes:.1f} min",
        "summary": summary,
        "cycles": curves,
    }


def make_severson_cells(run_seed=SEED, n_cells=SEVERSON_CELLS):
    """{"cells": {cell id: cell}} with cycle lives spread (log-uniform) over
    SEVERSON_LIFE_RANGE."""
    rng = np.random.default_rng(run_seed + 2)
    low, high = SEVERSON_LIFE_RANGE
    lives = np.exp(rng.uniform(np.log(low), np.log(high), n_cells))
    cells = {}
    for number, life in enumerate(lives):
        cells[f"SYN-SEV-{number + 1:03d}"] = severson_cell(rng, life)
    return {"cells": cells}


def write_all(output_dir=OUT_DIR):
    """Write both files and return their paths."""
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    for name, tables in (
        (WORLD_FILE, make_world_tables()),
        (SEVERSON_FILE, make_severson_cells()),
    ):
        path = out / name
        path.write_text(json.dumps(tables))
        paths.append(path)
    return paths


def main(argv=None):
    parser = argparse.ArgumentParser()
    which = parser.add_mutually_exclusive_group()
    which.add_argument("--load", action="store_true", help="insert the world's cells")
    which.add_argument("--remove", action="store_true", help="delete synthetic files")
    args = parser.parse_args(argv)
    if args.remove:
        print(f"Deleted {remove_synthetic()} synthetic files.")
    elif args.load:
        tables = json.loads((OUT_DIR / WORLD_FILE).read_text())
        print(f"Loaded {len(load_world_tables(tables))} synthetic cells.")
    else:
        for path in write_all():
            print(f"Wrote {path}")


if __name__ == "__main__":
    main()
