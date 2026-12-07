"""Round trip for synthetic mixer logs (scripts/synth/mixer.py).

File -> parser -> database -> read back. The parser tests need no database; the saving
tests are skipped if none can be reached, and delete their runs afterwards.

pytest -q tests/test_mixing_synth.py
"""

import os
import sys
from pathlib import Path

import pytest
from psycopg2 import OperationalError

from core.db import get_connection
from scripts.synth.mixer import make_files, render_run
from scripts.synth.world import make_world
from services.mixing import find_stages, parse_mixer_xlsx, save_mixing_run

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

PAUSE_TOLERANCE_S = 3  # each gap is at least 1 s, so a tiny pause is rounded up
STAGES_PER_RUN = 4
TEST_PREFIX = "MIX-T"
WORLD = make_world()


def database_available() -> bool:
    try:
        get_connection().close()
        return True
    except OperationalError:
        return False


needs_database = pytest.mark.skipif(
    not database_available(), reason="no database reachable (set DATABASE_URL)"
)


def test_world_files_are_the_same_every_time():
    first = render_run(WORLD[0])
    assert first == render_run(WORLD[0])
    assert first != render_run(WORLD[1])


@pytest.mark.parametrize("summary_column", [15, 17])  # labels in P:Q and in R:S
def test_summary_found_in_both_layouts(summary_column):
    for run in WORLD[:5]:
        summary, log = parse_mixer_xlsx(render_run(run, summary_column))
        stages = find_stages(log)
        assert summary["knead_energy_kj"] == pytest.approx(run["knead_energy_kj"])
        assert summary["total_energy_kj"] == pytest.approx(
            stages["energy_kj"].sum(), rel=1e-6
        )
        assert summary["first_addition_energy_kj"] == pytest.approx(
            stages.loc[0, "energy_kj"], rel=1e-6
        )
        assert summary["peak_power_w"] == pytest.approx(stages["peak_power_w"].max())


def test_stages_match_the_world():
    for run in WORLD:
        _, log = parse_mixer_xlsx(render_run(run))
        stages = find_stages(log)
        assert len(stages) == STAGES_PER_RUN
        assert stages.loc[1, "energy_kj"] == pytest.approx(run["knead_energy_kj"])
        pause = stages["pause_before_s"].sum()
        assert abs(pause - run["pause_total_s"]) <= PAUSE_TOLERANCE_S


def test_clock_rewind_rows_are_dropped():
    _, log = parse_mixer_xlsx(render_run(WORLD[0]))
    assert log["t_s"].is_monotonic_increasing


@pytest.fixture
def saved_runs():
    """Every world run saved as MIX-T..., removed again afterwards."""
    files = make_files()
    ids = {}
    for mixing_id in files:
        ids[mixing_id] = TEST_PREFIX + mixing_id[4:]

    def clean():
        conn = get_connection()
        cur = conn.cursor()
        cur.execute(
            "DELETE FROM tbl_mixing_run WHERE mixing_id LIKE %s", (TEST_PREFIX + "%",)
        )
        conn.commit()
        cur.close()
        conn.close()

    clean()
    for mixing_id, data in files.items():
        save_mixing_run(ids[mixing_id], None, "synthetic", f"{mixing_id}.xlsx", data)
    yield ids
    clean()


@needs_database
def test_round_trip_through_the_database(saved_runs):
    conn = get_connection(read_only=True)
    cur = conn.cursor()
    try:
        for run in WORLD:
            db_id = saved_runs[run["mixing_id"]]
            cur.execute(
                "SELECT total_energy_kj, knead_energy_kj, peak_power_w "
                "FROM tbl_mixing_run WHERE mixing_id = %s",
                (db_id,),
            )
            total, knead, peak = cur.fetchone()
            cur.execute(
                "SELECT count(*), sum(pause_before_s), sum(energy_kj) "
                "FROM tbl_mixing_stage WHERE mixing_id = %s",
                (db_id,),
            )
            stage_count, pause, stage_energy = cur.fetchone()
            assert float(knead) == pytest.approx(run["knead_energy_kj"])
            assert float(total) == pytest.approx(float(stage_energy), rel=1e-6)
            assert float(peak) > 0
            assert stage_count == STAGES_PER_RUN
            assert abs(int(pause) - run["pause_total_s"]) <= PAUSE_TOLERANCE_S
    finally:
        cur.close()
        conn.close()


@needs_database
def test_coating_features_are_available_per_run(saved_runs):
    """What v_coating_features needs, from tbl_mixing_run and tbl_mixing_stage."""
    conn = get_connection(read_only=True)
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT r.mixing_id, r.total_energy_kj, r.knead_energy_kj, r.peak_power_w, "
            "count(s.stage_no), sum(s.pause_before_s) "
            "FROM tbl_mixing_run r JOIN tbl_mixing_stage s USING (mixing_id) "
            "WHERE r.mixing_id LIKE %s GROUP BY r.mixing_id",
            (TEST_PREFIX + "%",),
        )
        rows = cur.fetchall()
    finally:
        cur.close()
        conn.close()
    assert len(rows) == len(WORLD)
    for row in rows:
        assert None not in row
