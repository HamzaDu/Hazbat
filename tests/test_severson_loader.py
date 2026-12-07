"""Severson loader (services/cycle_tables.py, scripts/load_severson.py): units, missing
values, and the round trip Severson-style file -> database -> read back.

pytest -q tests/test_severson_loader.py
"""

import json
import math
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
from scripts.load_severson import read_severson_mat  # noqa: E402
from scripts.synth.cycling import make_severson_cells  # noqa: E402
from services.cycle_tables import (  # noqa: E402
    load_severson_cells,
    read_cycle_rows,
    read_severson_file,
    severson_rows,
)


def tiny_cell():
    return {
        "cycle_life": 3,
        "charge_policy": "test policy",
        "summary": {
            "QD": [1.05, 1.04, math.nan, 0.0],
            "QC": [1.10, 1.05, 1.05, 1.05],
            "chargetime": [10.0, 9.5, 9.5, -1.0],
        },
    }


def test_units_and_missing_values():
    rows = severson_rows(tiny_cell())
    assert [r["cycle_no"] for r in rows] == [1, 2, 3, 4]
    assert rows[0]["discharge_mah"] == pytest.approx(1050.0)
    assert rows[0]["charge_mah"] == pytest.approx(1100.0)
    assert rows[0]["coulombic_eff"] == pytest.approx(1050 / 1100)
    assert rows[0]["charge_time_s"] == pytest.approx(600.0)
    # NaN capacity is missing and the cycle does not pass; 0 mAh has no efficiency
    assert rows[2]["discharge_mah"] is None
    assert rows[2]["passed_gate"] is False
    assert rows[3]["coulombic_eff"] is None
    assert rows[3]["passed_gate"] is False
    # A negative time is not stored
    assert rows[3]["charge_time_s"] is None


def test_short_qc_and_chargetime_lists_leave_the_rest_unrecorded():
    cell = {"summary": {"QD": [1.0, 0.99, 0.98], "QC": [1.0], "chargetime": [10.0]}}
    rows = severson_rows(cell)
    assert len(rows) == 3
    assert rows[0]["charge_mah"] == pytest.approx(1000.0)
    assert rows[0]["charge_time_s"] == pytest.approx(600.0)
    for row in rows[1:]:
        assert row["charge_mah"] is None
        assert row["coulombic_eff"] is None
        assert row["charge_time_s"] is None


def test_summary_without_optional_arrays():
    rows = severson_rows({"summary": {"QD": [1.0, 0.99]}})
    assert rows[0]["charge_mah"] is None
    assert rows[0]["charge_time_s"] is None
    assert rows[0]["coulombic_eff"] is None


def test_file_is_read(tmp_path):
    path = tmp_path / "cells.json"
    path.write_text(json.dumps({"cells": {"A": tiny_cell()}}))
    assert list(read_severson_file(path)) == ["A"]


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


def few_cells(n=3):
    cells = make_severson_cells()["cells"]
    chosen = {}
    for cell_id in sorted(cells)[:n]:
        chosen[cell_id] = cells[cell_id]
    return chosen


@needs_database
def test_round_trip_and_labels(tmp_path):
    path = tmp_path / "cells.json"
    path.write_text(json.dumps({"cells": few_cells()}))
    cells = read_severson_file(path)
    conn = get_connection()
    try:
        loaded = load_severson_cells(cells, conn=conn)
        assert len(loaded) == 3
        cur = conn.cursor()
        for cell_id, cycling_id, count in loaded:
            expected = severson_rows(cells[cell_id])
            stored = read_cycle_rows(cell_id, source="severson_2019", conn=conn)
            assert len(stored) == count == len(expected)
            for want, got in zip(expected, stored, strict=True):
                for name in ("discharge_mah", "charge_mah", "charge_time_s"):
                    assert got[name] == want[name]
                assert got["coulombic_eff"] == pytest.approx(want["coulombic_eff"])
                assert got["c_rate"] is None
            cur.execute(
                "SELECT source, protocol, num_cycles, settings_comment "
                "FROM tbl_cycling_data WHERE cycling_id = %s",
                (cycling_id,),
            )
            assert cur.fetchone() == (
                "severson_2019",
                "long_term",
                count,
                cells[cell_id]["charge_policy"],
            )
            cur.execute(
                "SELECT feature_error, log_var_dq FROM tbl_cell_features "
                "WHERE cycling_id = %s",
                (cycling_id,),
            )
            error, log_var = cur.fetchone()
            assert error is None
            assert log_var is not None
        cur.close()
    finally:
        conn.rollback()
        conn.close()


@needs_database
def test_reloading_replaces_a_cell():
    cells = few_cells(1)
    conn = get_connection()
    try:
        load_severson_cells(cells, conn=conn)
        load_severson_cells(cells, conn=conn)
        cell_id = next(iter(cells))
        cur = conn.cursor()
        cur.execute(
            "SELECT count(*) FROM tbl_cycling_data WHERE record_id = %s", (cell_id,)
        )
        assert cur.fetchone()[0] == 1
        cur.close()
    finally:
        conn.rollback()
        conn.close()


@needs_database
def test_cell_without_curves_loads_without_features():
    cell = few_cells(1)
    only = next(iter(cell.values()))
    del only["cycles"]
    conn = get_connection()
    try:
        loaded = load_severson_cells(cell, conn=conn)
        cur = conn.cursor()
        cur.execute(
            "SELECT feature_error FROM tbl_cell_features WHERE cycling_id = %s",
            (loaded[0][1],),
        )
        assert cur.fetchone()[0].startswith("No features")
        cur.close()
    finally:
        conn.rollback()
        conn.close()


def write_tiny_mat(path, n_cells, n_cycles):
    """A MATLAB v7.3 style file (HDF5 with object references) of tiny cells, in the
    layout of the original Severson batch files."""
    h5py = pytest.importorskip("h5py")
    reference = h5py.ref_dtype
    with h5py.File(path, "w") as h5:
        batch = h5.create_group("batch")
        summaries = batch.create_dataset("summary", (n_cells, 1), dtype=reference)
        cycles = batch.create_dataset("cycles", (n_cells, 1), dtype=reference)
        lives = batch.create_dataset("cycle_life", (n_cells, 1), dtype=reference)
        for cell in range(n_cells):
            group = h5.create_group(f"s{cell}")
            for name in ("QDischarge", "QCharge", "chargetime", "IR", "Tmax"):
                values = 1.0 + 0.001 * cell + 0.0001 * np.arange(n_cycles)
                group.create_dataset(name, data=values.reshape(1, -1))
            summaries[cell, 0] = group.ref
            curves = h5.create_group(f"c{cell}")
            curve_refs = curves.create_dataset("Qdlin", (n_cycles, 1), dtype=reference)
            for number in range(n_cycles):
                curve = h5.create_dataset(
                    f"c{cell}/q{number}", data=np.full((1, 5), float(number))
                )
                curve_refs[number, 0] = curve.ref
            cycles[cell, 0] = curves.ref
            life = h5.create_dataset(f"life{cell}", data=[[100.0 + cell]])
            lives[cell, 0] = life.ref


def test_read_severson_mat_gives_the_json_structure(tmp_path):
    path = tmp_path / "tiny.mat"
    write_tiny_mat(path, n_cells=3, n_cycles=120)

    cells = read_severson_mat(str(path), "SEV-T", skip={1})

    assert sorted(cells) == ["SEV-T-01", "SEV-T-03"]  # position 1 was skipped
    cell = cells["SEV-T-03"]
    assert cell["cycle_life"] == 102.0
    assert len(cell["summary"]["QD"]) == 120
    assert cell["summary"]["QD"][0] == pytest.approx(1.002)
    # Cycles 10 and 100 are stored under their 0-based positions
    assert sorted(cell["cycles"]) == ["9", "99"]
    assert cell["cycles"]["99"]["Qdlin"] == [99.0] * 5
    assert len(severson_rows(cell)) == 120
