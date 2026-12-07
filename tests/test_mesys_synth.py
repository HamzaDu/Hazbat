"""The synthetic Mesys generator (scripts/synth/mesys.py): file layout, repeatability
and the planted effects recovered by the parser's summary. No database needed.

pytest -q tests/test_mesys_synth.py
"""

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.synth.mesys import (
    LAG_TRAVERSES,
    N_TRAVERSES,
    STATIONS,
    render_world,
    write_world,
)
from services.mesys import pair_by_x_position, parse_mesys_csv


@pytest.fixture(scope="module")
def world():
    return render_world()


@pytest.fixture(scope="module")
def parsed(world):
    """{coating_id: {"wet": parsed, "dry": parsed}} for every run."""
    rendered, _ = world
    out = {}
    for coating_id, pair in rendered.items():
        out[coating_id] = {}
        for gauge, (data, truth) in pair.items():
            out[coating_id][gauge] = parse_mesys_csv(data, truth["filename"])
    return out


def none_to_nan(values):
    return [np.nan if v is None else v for v in values]


def column(parsed, runs, gauge, key):
    return np.array([parsed[r["coating_id"]][gauge]["scan"][key] for r in runs])


# --- File layout -----------------------------------------------------------------


def test_file_layout_matches_the_format_notes(world):
    rendered, runs = world
    data, truth = rendered[runs[0]["coating_id"]]["dry"]
    assert b"\r\n" in data and b"\n" not in data.replace(b"\r\n", b"")
    lines = data.decode("ascii").split("\r\n")
    assert lines[-1] == ""
    header = lines[0].split(";")
    assert header.count(" ") == 7  # after the traverse block, each lane and the last
    assert any("Minus Intevent" in name for name in header)
    assert any(name != name.strip() for name in header)  # stray spaces
    numeric = [name for name in header if name.strip() and name.strip()[0].isdigit()]
    assert len(numeric) == STATIONS["dry"]["points"]
    # every data row has 3 more fields than the header
    assert {len(line.split(";")) for line in lines[1:-1]} == {len(header) + 3}
    assert len(lines) - 2 == N_TRAVERSES
    assert truth["filename"].endswith("_Station_2_1.csv")
    # date format
    assert lines[1].split(";")[0][4] == "-" and lines[1].split(";")[0][10] == " "


def test_each_station_has_its_own_profile_range(parsed, world):
    _, runs = world
    pair = parsed[runs[0]["coating_id"]]
    assert pair["wet"]["scan"]["cd_start_mm"] != pair["dry"]["scan"]["cd_start_mm"]


def test_only_lane_one_is_filled(parsed, world):
    _, runs = world
    for gauge in ("wet", "dry"):
        scan = parsed[runs[0]["coating_id"]][gauge]
        assert [lane["lane_no"] for lane in scan["lanes"]] == [1]
        assert scan["traverses"][5]["lane_averages"][1:] == [None] * 4


def test_about_a_fifth_of_a_percent_of_cells_are_blank(world):
    rendered, runs = world
    blanks = 0
    cells = 0
    for run in runs[:5]:
        for gauge in ("wet", "dry"):
            profile = rendered[run["coating_id"]][gauge][1]["profile"]
            blanks += int(np.isnan(profile).sum())
            cells += profile.size
    assert 0.0005 < blanks / cells < 0.005


def test_same_seed_gives_the_same_files():
    first, _ = render_world(2)
    second, _ = render_world(2)
    for coating_id in first:
        for gauge in ("wet", "dry"):
            assert first[coating_id][gauge][0] == second[coating_id][gauge][0]


def test_wet_and_dry_names_follow_the_station(world):
    rendered, runs = world
    pair = rendered[runs[0]["coating_id"]]
    assert "_Station_1_" in pair["wet"][1]["filename"]
    assert "_Station_2_" in pair["dry"][1]["filename"]


def test_files_are_written_and_load(tmp_path):
    paths = write_world(tmp_path, n_runs=2)
    assert len(paths) == 4
    for path in paths:
        parsed = parse_mesys_csv(path.read_bytes(), path.name)
        assert parsed["scan"]["traverses"] == N_TRAVERSES


# --- What the parser recovers -----------------------------------------------------


def test_parser_recovers_what_was_generated(parsed, world):
    rendered, runs = world
    for run in runs[:4]:
        for gauge in ("wet", "dry"):
            truth = rendered[run["coating_id"]][gauge][1]
            scan = parsed[run["coating_id"]][gauge]
            assert scan["scan"]["coated_start_mm"] == truth["coated_first_mm"]
            assert scan["scan"]["coated_end_mm"] == truth["coated_last_mm"]
            assert scan["scan"]["foil_level"] == pytest.approx(
                truth["foil_level"], abs=0.1
            )
            got = np.array([none_to_nan(t["profile"]) for t in scan["traverses"]])
            assert np.allclose(got, truth["profile"], equal_nan=True)
            lane = [t["lane_averages"][0] for t in scan["traverses"]]
            assert np.allclose(lane, truth["lane_average"])


def test_startup_is_flagged_at_the_start_only(parsed, world):
    _, runs = world
    wet = parsed[runs[0]["coating_id"]]["wet"]
    dry = parsed[runs[0]["coating_id"]]["dry"]
    wet_flags = [t["is_startup"] for t in wet["traverses"]]
    dry_flags = [t["is_startup"] for t in dry["traverses"]]
    assert 0 < sum(wet_flags) < 20 and wet_flags[0] and not wet_flags[-1]
    # the dry station also starts over bare foil, so it flags more
    assert sum(dry_flags) > sum(wet_flags)
    assert wet_flags == sorted(wet_flags, reverse=True)  # True first, then False


def test_wet_and_dry_pair_up_by_x_position(parsed, world):
    _, runs = world
    pair = parsed[runs[0]["coating_id"]]
    wet_x = [t["x_position"] for t in pair["wet"]["traverses"]]
    dry_x = [t["x_position"] for t in pair["dry"]["traverses"]]
    pairs = pair_by_x_position(wet_x, dry_x, tolerance=0.01)
    # the dry file sees material LAG_TRAVERSES later in session metres, but the
    # corrected xPosition lines up again: every dry traverse finds its wet one
    assert len(pairs) == N_TRAVERSES - LAG_TRAVERSES
    session_wet = [t["session_x_position"] for t in pair["wet"]["traverses"]]
    session_dry = [t["session_x_position"] for t in pair["dry"]["traverses"]]
    assert session_wet == session_dry  # Session xPosition is the same in both


# --- Planted effects (docs/ml-investigation/PLANTED.md, 1 to 4) -------------------


def test_effect_1_dry_cv_follows_the_planted_cv(parsed, world):
    _, runs = world
    planted = np.array([r["dry_cv_percent"] for r in runs])
    defect = np.array([r["edge_defect"] for r in runs])
    for gauge in ("dry", "wet"):
        measured = column(parsed, runs, gauge, "cv_percent")
        # the edge defect adds its own spread, so those runs read high
        assert np.corrcoef(planted[~defect], measured[~defect])[0, 1] > 0.8
        assert np.corrcoef(planted, measured)[0, 1] > 0.6
        assert (measured[defect] > planted[defect]).all()
    dry = column(parsed, runs, "dry", "cv_percent")
    assert abs(np.median(dry[~defect] / planted[~defect]) - 1.0) < 0.1


def test_effect_2_md_drift_follows_the_planted_drift(parsed, world):
    _, runs = world
    planted = np.array([r["md_drift_percent"] for r in runs])
    measured = column(parsed, runs, "dry", "md_cv_percent")
    assert np.corrcoef(planted, measured)[0, 1] > 0.9


def test_effect_3_dry_wet_ratio_follows_the_planted_ratio(parsed, world):
    _, runs = world
    planted = np.array([r["dry_wet_ratio"] for r in runs])
    dry = column(parsed, runs, "dry", "mean_value")
    wet = column(parsed, runs, "wet", "mean_value")
    assert np.corrcoef(planted, dry / wet)[0, 1] > 0.95
    assert np.allclose(dry / wet, planted, rtol=0.05)


def test_effect_4_edge_defect_runs_have_thick_edges(parsed, world):
    _, runs = world
    defect = np.array([r["edge_defect"] for r in runs])
    assert defect.sum() == 3
    for gauge in ("dry", "wet"):
        edge = column(parsed, runs, gauge, "edge_centre_diff_percent")
        assert edge[defect].min() > 2.0
        assert edge[defect].mean() > edge[~defect].mean() + 3.0
        # the other runs have no systematic edge difference (the smooth
        # cross-web shape moves them a little either way)
        assert abs(np.median(edge[~defect])) < 2.0
