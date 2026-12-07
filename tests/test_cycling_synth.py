"""Synthetic cycling data (scripts/synth/cycling.py): the generated tables, the planted
fade effect, and the round trip generated table -> loader -> database -> read back.

pytest -q tests/test_cycling_synth.py
"""

import json
import os
import sys
from pathlib import Path

import numpy as np
import pytest
from psycopg2 import OperationalError

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from core.db import get_connection  # noqa: E402
from scripts.synth.cycling import (  # noqa: E402
    SEVERSON_CELLS,
    SEVERSON_END_AH,
    SEVERSON_LIFE_RANGE,
    load_world_tables,
    make_severson_cells,
    make_world_tables,
    write_all,
)
from scripts.synth.world import make_world  # noqa: E402
from services.cycle_tables import (  # noqa: E402
    EXTRA_COLUMNS,
    read_cycle_rows,
    severson_features,
)

COLUMNS = (
    "cycle_no",
    "discharge_mah",
    "charge_mah",
    "coulombic_eff",
    "charge_time_s",
    *EXTRA_COLUMNS,
)


@pytest.fixture(scope="module")
def tables():
    return make_world_tables()


def test_same_seed_same_tables(tables):
    assert make_world_tables() == tables


def test_every_world_cell_has_a_table(tables):
    expected = []
    for run in make_world():
        expected.extend(run["cell_ids"])
    assert sorted(tables["cells"]) == sorted(expected)
    rows = tables["cells"][expected[0]]["rows"]
    assert [r["cycle_no"] for r in rows] == list(range(1, len(rows) + 1))
    assert set(rows[0]) == set(COLUMNS)


def test_faster_planted_fade_gives_faster_measured_fade(tables):
    planted = []
    measured = []
    for cell in tables["cells"].values():
        rows = cell["rows"]
        numbers = [r["cycle_no"] for r in rows]
        capacity = [r["discharge_mah"] for r in rows]
        slope = np.polyfit(numbers, capacity, 1)[0]
        planted.append(cell["fade_pct_per_100_cycles"])
        measured.append(-slope / capacity[0] * 100 * 100)
    assert np.corrcoef(planted, measured)[0, 1] > 0.9


def test_rows_pass_the_table_checks(tables):
    for cell in tables["cells"].values():
        for row in cell["rows"]:
            assert row["discharge_mah"] >= 0
            assert row["coulombic_eff"] > 0
            assert row["charge_energy_mwh"] >= 0


def test_severson_shaped_set():
    cells = make_severson_cells()["cells"]
    assert len(cells) == SEVERSON_CELLS
    lives = sorted(cell["cycle_life"] for cell in cells.values())
    low, high = SEVERSON_LIFE_RANGE
    assert lives[0] >= low - 1
    assert lives[-1] <= high + 1
    assert lives[-1] > 3 * lives[0]


def test_severson_cell_reaches_end_of_life_at_its_cycle_life():
    cells = make_severson_cells()["cells"]
    for cell in list(cells.values())[:10]:
        qd = np.asarray(cell["summary"]["QD"])
        crossing = int(np.argmax(qd <= SEVERSON_END_AH)) + 1
        assert abs(crossing - cell["cycle_life"]) <= 0.1 * cell["cycle_life"]


def test_severson_cells_give_features():
    cells = make_severson_cells()["cells"]
    for cell in list(cells.values())[:5]:
        features, error = severson_features(cell)
        assert error is None
        assert features["log_var_dq"] is not None


def test_files_written_and_readable(tmp_path):
    paths = write_all(tmp_path)
    assert sorted(p.name for p in paths) == [
        "severson_synthetic.json",
        "world_cycles.json",
    ]
    world = json.loads(paths[0].read_text())
    assert world == json.loads(json.dumps(make_world_tables()))


# --- Round trip through the database -------------------------------------------------


def database_available() -> bool:
    try:
        get_connection().close()
        return True
    except OperationalError:
        return False


needs_database = pytest.mark.skipif(
    not database_available(), reason="no database reachable (set DATABASE_URL)"
)


@needs_database
def test_world_tables_round_trip(tables):
    few = {"cells": {}}
    for cell_id in sorted(tables["cells"])[:3]:
        few["cells"][cell_id] = tables["cells"][cell_id]
    conn = get_connection()
    try:
        ids = load_world_tables(few, conn=conn)
        assert len(ids) == 3
        for cell_id, cell in few["cells"].items():
            stored = read_cycle_rows(cell_id, source="synthetic", conn=conn)
            assert stored == cell["rows"]
        cur = conn.cursor()
        cur.execute(
            "SELECT source, protocol FROM tbl_cycling_data WHERE cycling_id = %s",
            (ids[sorted(ids)[0]],),
        )
        assert cur.fetchone() == ("synthetic", "long_term")
        cur.close()
    finally:
        conn.rollback()
        conn.close()


@needs_database
def test_loading_twice_replaces_the_rows(tables):
    cell_id = sorted(tables["cells"])[0]
    one = {"cells": {cell_id: tables["cells"][cell_id]}}
    conn = get_connection()
    try:
        load_world_tables(one, conn=conn)
        load_world_tables(one, conn=conn)
        cur = conn.cursor()
        cur.execute(
            "SELECT count(*) FROM tbl_cycling_data WHERE record_id = %s", (cell_id,)
        )
        assert cur.fetchone()[0] == 1
        cur.close()
    finally:
        conn.rollback()
        conn.close()
