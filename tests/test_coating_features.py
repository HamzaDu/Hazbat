"""The coating feature view (migrations/008) and scripts/load_world.py.

The view tests insert their own rows and roll back. The last test checks the
synthetic world only if it has been loaded with
`python3 -m scripts.load_world --synthetic`.

pytest -q tests/test_coating_features.py
"""

import os
import sys
from pathlib import Path

import pytest
from psycopg2 import OperationalError

from core.db import get_connection
from scripts.load_world import SYNTHETIC_MATERIALS, ingredients_for
from scripts.synth.world import make_world

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)


def database_available() -> bool:
    try:
        get_connection().close()
        return True
    except OperationalError:
        return False


needs_database = pytest.mark.skipif(
    not database_available(), reason="no database reachable (set DATABASE_URL)"
)


@pytest.mark.parametrize("fraction", [0.55, 0.7, 0.8])
def test_ingredients_give_the_requested_solids_fraction(fraction):
    rows = ingredients_for(fraction)
    solids = 0.0
    total = 0.0
    for _material, role, mass in rows:
        total += mass
        if role != "Solvent":
            solids += mass
    assert solids / total == pytest.approx(fraction, abs=1e-3)
    assert len(rows) == len(SYNTHETIC_MATERIALS) + 1


@pytest.fixture
def cur():
    """A cursor with a small lineage inserted. Rolled back afterwards."""
    conn = get_connection()
    cursor = conn.cursor()
    for material, chemistry in (("TFEAT-ACT", "x"), ("TFEAT-NMP", "x")):
        cursor.execute(
            "INSERT INTO tbl_materials (material_id, chemistry) VALUES (%s, %s)",
            (material, chemistry),
        )
    insert_run(cursor, "MIX-TFEAT1", with_solvent=True)
    insert_run(cursor, "MIX-TFEAT2", with_solvent=False)
    insert_coating(cursor, "TFEAT-CAT-1", "MIX-TFEAT1")
    insert_coating(cursor, "TFEAT-CAT-2", "MIX-TFEAT2")
    insert_coating(cursor, "TFEAT-CAT-3", None)
    insert_scan(cursor, "TFEAT-CAT-1", "wet", mean=100.0, cv=2.0)
    insert_scan(cursor, "TFEAT-CAT-1", "dry", mean=50.0, cv=9.0)  # replaced below
    insert_scan(cursor, "TFEAT-CAT-1", "dry", mean=90.0, cv=3.0)  # the newest one
    insert_cells(cursor)
    yield cursor
    conn.rollback()
    cursor.close()
    conn.close()


def insert_run(cursor, mixing_id, with_solvent):
    cursor.execute(
        "INSERT INTO tbl_mixing_run (mixing_id, project, total_energy_kj, "
        "knead_energy_kj, peak_power_w) VALUES (%s, 'LEAP', 100, 40, 500)",
        (mixing_id,),
    )
    for stage_no, pause in ((1, 5), (2, 10)):
        cursor.execute(
            "INSERT INTO tbl_mixing_stage (mixing_id, stage_no, start_s, "
            "duration_s, pause_before_s) VALUES (%s, %s, %s, 60, %s)",
            (mixing_id, stage_no, stage_no * 100, pause),
        )
    cursor.execute(
        "INSERT INTO tbl_mixing_ingredient (mixing_id, material_id, role, mass_g) "
        "VALUES (%s, 'TFEAT-ACT', 'Active material', 30)",
        (mixing_id,),
    )
    if with_solvent:
        cursor.execute(
            "INSERT INTO tbl_mixing_ingredient (mixing_id, material_id, role, "
            "mass_g) VALUES (%s, 'TFEAT-NMP', 'Solvent', 70)",
            (mixing_id,),
        )


def insert_coating(cursor, coating_id, mixing_id):
    cursor.execute(
        "INSERT INTO tbl_coating (coating_id, material_id, project, mixing_id, "
        "coat_weight_gsm) VALUES (%s, 'TFEAT-ACT', 'LEAP', %s, 150)",
        (coating_id, mixing_id),
    )


def insert_scan(cursor, coating_id, gauge, mean, cv):
    cursor.execute(
        "INSERT INTO tbl_coating_scan (coating_id, gauge, traverses, "
        "parser_version, mean_value, cv_percent) VALUES (%s, %s, 10, 'test', %s, %s)",
        (coating_id, gauge, mean, cv),
    )


def insert_cells(cursor):
    cursor.execute(
        "INSERT INTO tbl_coincell (coincell_id, coating_id, project) "
        "VALUES ('TFEAT-CC-1', 'TFEAT-CAT-1', 'LEAP')"
    )
    cursor.execute(
        "INSERT INTO tbl_cycling_data (record_id, file_path) "
        "VALUES ('TFEAT-CC-1', 'test:TFEAT-CC-1') RETURNING cycling_id"
    )
    cycling_id = cursor.fetchone()[0]
    # cycle_no, passed the gate, efficiency, discharge (mAh)
    cycles = (
        (1, False, 0.3, 50.0),
        (2, True, 0.9, 100.0),
        (3, True, 0.99, 95.0),
        (4, True, 0.99, 90.0),
    )
    for cycle_no, passed, efficiency, discharge in cycles:
        cursor.execute(
            "INSERT INTO tbl_cycle_summary (cycling_id, record_id, cycle_no, "
            "discharge_mah, coulombic_eff, passed_gate) "
            "VALUES (%s, 'TFEAT-CC-1', %s, %s, %s, %s)",
            (cycling_id, cycle_no, discharge, efficiency, passed),
        )


def feature_row(cursor, coating_id):
    cursor.execute(
        "SELECT * FROM v_coating_features WHERE coating_id = %s", (coating_id,)
    )
    names = [column[0] for column in cursor.description]
    return dict(zip(names, cursor.fetchone(), strict=True))


@needs_database
def test_mixing_features(cur):
    row = feature_row(cur, "TFEAT-CAT-1")
    assert float(row["knead_energy_kj"]) == 40
    assert float(row["peak_power_w"]) == 500
    assert row["stage_count"] == 2
    assert row["total_pause_s"] == 15
    assert float(row["solids_fraction"]) == pytest.approx(0.3)


@needs_database
def test_solids_fraction_is_null_without_a_solvent(cur):
    row = feature_row(cur, "TFEAT-CAT-2")
    assert row["solids_fraction"] is None
    assert row["stage_count"] == 2


@needs_database
def test_newest_scan_of_each_gauge_is_used(cur):
    row = feature_row(cur, "TFEAT-CAT-1")
    assert float(row["wet_cv_percent"]) == 2.0
    assert float(row["dry_cv_percent"]) == 3.0
    assert float(row["dry_wet_ratio"]) == pytest.approx(0.9)


@needs_database
def test_cell_features_use_passed_cycles_only(cur):
    row = feature_row(cur, "TFEAT-CAT-1")
    assert row["n_cells_cycled"] == 1
    assert row["mean_first_cycle_ce"] == pytest.approx(0.9)
    assert row["mean_capacity_retention"] == pytest.approx(0.9)


@needs_database
def test_missing_numbers_are_null_not_zero(cur):
    row = feature_row(cur, "TFEAT-CAT-3")
    assert row["coat_weight_gsm"] is not None
    for name in (
        "mixing_id",
        "knead_energy_kj",
        "stage_count",
        "total_pause_s",
        "solids_fraction",
        "wet_cv_percent",
        "dry_cv_percent",
        "dry_wet_ratio",
        "n_cells_cycled",
        "mean_capacity_retention",
    ):
        assert row[name] is None, name


@needs_database
def test_loaded_synthetic_world_matches_the_world():
    conn = get_connection(read_only=True)
    cursor = conn.cursor()
    cursor.execute(
        "SELECT coating_id, knead_energy_kj, solids_fraction, dry_wet_ratio "
        "FROM v_coating_features WHERE coating_id LIKE 'SYN-CAT-%'"
    )
    rows = {row[0]: row for row in cursor.fetchall()}
    cursor.close()
    conn.close()
    if not rows:
        pytest.skip("synthetic world not loaded (python3 -m scripts.load_world)")
    for run in make_world():
        row = rows[run["coating_id"]]
        assert float(row[1]) == pytest.approx(run["knead_energy_kj"], abs=0.1)
        assert float(row[2]) == pytest.approx(run["solids_fraction"], abs=0.001)
        assert float(row[3]) == pytest.approx(run["dry_wet_ratio"], abs=0.02)
