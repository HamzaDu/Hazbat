"""Mesys CSV parsing and the uniformity maths (services/mesys.py). No database needed.

pytest -q tests/test_mesys.py
"""

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import psycopg2.errors

import services.mesys as mesys_service
from services.mesys import (
    PARSER_VERSION,
    MesysError,
    pair_by_x_position,
    parse_mesys_csv,
    suggest_gauge,
)

LANE_FIELDS = (
    "Lower Edge",
    "Upper Edge",
    "Average",
    "Plus Alarm",
    "Plus Intervent",
    "Target",
    "Minus Intevent",
    "Minus Alarm",
    "Value Offset",
)
# 24 columns across the web, 1 mm apart: 5 of foil, 14 of coating, 5 of foil
POINTS = 24
FOIL = 1.0
LIMITS = {
    "Lower Edge": 1.0,
    "Upper Edge": 24.0,  # spans the whole web, not just the coating
    "Plus Alarm": 14.0,
    "Plus Intervent": 12.5,
    "Target": 11.0,
    "Minus Intevent": 9.5,
    "Minus Alarm": 8.0,
    "Value Offset": -1.0,
}


def make_csv(rows, lane_averages=None, limit_values=LIMITS, extra_fields=3) -> bytes:
    """A small Mesys file with the real layout's quirks. rows: one list of POINTS
    profile values per traverse (None for a blank). lane_averages: L1 Average per
    traverse (default 11).
    """
    names = ["Date", "Session xPosition", "xPosition", "Scan Count"]
    names += ["Scan Count Absolute", "Average ", " ", "xPosMin", "yPosMin"]
    names += ["xPosMax", "yPosMax", " "]
    for lane in range(1, 6):
        names += [f"L{lane} {field} " for field in LANE_FIELDS]
        names.append(" ")
    names += [f"{x}.0" for x in range(1, POINTS + 1)]
    lines = [";".join(names)]
    for i, row in enumerate(rows):
        average = 11.0 if lane_averages is None else lane_averages[i]
        fields = [f"2026-10-01 09:00:{i:02d}", f"{i * 0.5}", f"{i * 0.5}", str(i + 1)]
        fields += [str(i + 1), "5.0", "", "1.0", "4.0", "2.0", "9.0", ""]
        for lane in range(1, 6):
            for field in LANE_FIELDS:
                if lane == 1 and field == "Average":
                    fields.append(str(average))
                elif lane == 1 and field in limit_values:
                    fields.append(str(limit_values[field]))
                else:
                    fields.append("")
            fields.append("")
        fields += ["" if v is None else str(v) for v in row]
        fields += [""] * extra_fields
        lines.append(";".join(fields))
    return ("\r\n".join(lines) + "\r\n").encode("ascii")


def profile(coat, foil_level=FOIL, edge=None):
    """One traverse: foil, 14 coated columns at `coat`, foil. edge: the value of the
    2 columns at each end of the trimmed coating, if different.
    """
    row = [foil_level] * 5 + [coat] * 14 + [foil_level] * 5
    if edge is not None:
        for k in (7, 8, 15, 16):
            row[k] = edge
    return row


# --- Quirks of the file ----------------------------------------------------------


def test_reads_the_layout_quirks():
    data = make_csv([profile(12.0), profile(12.0)])
    parsed = parse_mesys_csv(data, "2026-10-01--09-00-00_Station_2_1.csv")
    scan = parsed["scan"]
    assert scan["traverses"] == 2
    assert scan["profile_points"] == POINTS  # numeric headers only, ' ' columns gone
    assert scan["cd_start_mm"] == 1.0 and scan["cd_step_mm"] == 1.0
    assert len(parsed["traverses"][0]["profile"]) == POINTS
    # the 3 extra fields did not shift anything
    assert parsed["traverses"][0]["profile"][0] == FOIL
    assert parsed["traverses"][0]["traverse_no"] == 1
    assert parsed["traverses"][0]["x_position"] == 0.0
    assert parsed["traverses"][1]["x_position"] == 0.5
    assert parsed["traverses"][1]["measured_at"].second == 1


def test_data_rows_may_have_fewer_or_more_fields():
    plain = parse_mesys_csv(make_csv([profile(12.0)] * 2, extra_fields=0))
    padded = parse_mesys_csv(make_csv([profile(12.0)] * 2, extra_fields=3))
    assert plain["traverses"][0]["profile"] == padded["traverses"][0]["profile"]


def test_only_filled_lanes_are_kept_and_limits_stored_once():
    parsed = parse_mesys_csv(make_csv([profile(12.0)] * 3))
    assert [lane["lane_no"] for lane in parsed["lanes"]] == [1]
    lane = parsed["lanes"][0]
    # the source spells Intevent without an r
    assert lane["minus_intervention"] == 9.5
    assert lane["plus_intervention"] == 12.5
    assert lane["plus_alarm"] == 14.0 and lane["minus_alarm"] == 8.0
    assert lane["target"] == 11.0 and lane["value_offset"] == -1.0
    assert lane["lower_edge"] == 1.0 and lane["upper_edge"] == 24.0
    assert parsed["traverses"][0]["lane_averages"] == [11.0, None, None, None, None]


def test_blank_profile_cells_become_none():
    row = profile(12.0)
    row[10] = None
    parsed = parse_mesys_csv(make_csv([row, profile(12.0)]))
    assert parsed["traverses"][0]["profile"][10] is None
    assert parsed["traverses"][1]["profile"][10] == 12.0


def test_limit_that_changes_gives_a_warning():
    data = make_csv([profile(12.0)] * 2).decode().replace("12.5", "13.5", 1)
    parsed = parse_mesys_csv(data.encode())
    assert any("plus_intervention" in w for w in parsed["warnings"])


def test_hash_and_version_recorded():
    data = make_csv([profile(12.0)] * 2)
    scan = parse_mesys_csv(data, "a.csv")["scan"]
    assert scan["parser_version"] == PARSER_VERSION
    assert len(scan["source_sha256"]) == 64
    assert (
        scan["source_sha256"] == parse_mesys_csv(data, "b.csv")["scan"]["source_sha256"]
    )
    assert scan["source_filename"] == "a.csv"


@pytest.mark.parametrize(
    "name, gauge",
    [
        ("2026-01-01--00-00-00_Station_1_1.csv", "wet"),
        ("2026-01-01--00-00-00_Station_2 1.csv", "dry"),
        ("x_station_2_3.CSV", "dry"),
        ("2026-01-01--00-00-00_Station_3_1.csv", None),
        ("scan.csv", None),
        (None, None),
    ],
)
def test_gauge_suggested_from_station(name, gauge):
    assert suggest_gauge(name) == gauge


# --- Bad files -------------------------------------------------------------------


def test_empty_and_header_only_rejected():
    with pytest.raises(MesysError, match="no data rows"):
        parse_mesys_csv(b"")
    with pytest.raises(MesysError, match="no data rows"):
        parse_mesys_csv(make_csv([]))


def test_missing_date_column_rejected():
    data = make_csv([profile(12.0)] * 2).replace(b"Date;", b"When;", 1)
    with pytest.raises(MesysError, match="Date"):
        parse_mesys_csv(data)


def test_no_profile_columns_rejected():
    with pytest.raises(MesysError, match="profile"):
        parse_mesys_csv(b"Date;Average\r\n2026-10-01 09:00:00;5\r\n")


def test_repeated_scan_count_absolute_rejected():
    data = make_csv([profile(12.0)] * 2).decode().replace(";2;5.0;", ";1;5.0;")
    with pytest.raises(MesysError, match="twice"):
        parse_mesys_csv(data.encode())


def with_profile_headers(data, names):
    """The file with its 24 profile column names swapped for `names`."""
    text = data.decode()
    first, rest = text.split("\n", 1)
    parts = first.split(";")
    parts[-POINTS:] = names
    return (";".join(parts) + "\n" + rest).encode()


def test_profile_headers_must_increase():
    data = make_csv([profile(12.0)] * 2)
    same = with_profile_headers(data, ["5.0"] * POINTS)
    with pytest.raises(MesysError, match="increasing"):
        parse_mesys_csv(same)
    backwards = [f"{x}.0" for x in range(POINTS, 0, -1)]
    with pytest.raises(MesysError, match="increasing"):
        parse_mesys_csv(with_profile_headers(data, backwards))


@pytest.mark.parametrize(
    "old, new",
    [(";1;1;5.0;", ";1;3000000000;5.0;"), (";1;1;5.0;", ";3000000000;1;5.0;")],
)
def test_scan_counts_too_large_for_the_column_rejected(old, new):
    data = make_csv([profile(12.0)] * 2).decode().replace(old, new)
    with pytest.raises(MesysError, match="too large"):
        parse_mesys_csv(data.encode())


class RacingCursor:
    """Finds the coating, finds no earlier copy, then fails the scan insert as if
    another upload had won the race."""

    def execute(self, sql, params=None, *args):
        if sql.startswith("INSERT INTO tbl_coating_scan "):
            raise psycopg2.errors.UniqueViolation("duplicate source_sha256")

    def fetchone(self):
        return None

    def close(self):
        pass


class RacingConnection:
    rolled_back = False

    def cursor(self):
        return RacingCursor()

    def rollback(self):
        RacingConnection.rolled_back = True

    def commit(self):
        pass

    def close(self):
        pass


def test_a_lost_race_on_the_same_file_is_a_clean_error(monkeypatch):
    monkeypatch.setattr(mesys_service, "get_connection", lambda: RacingConnection())
    monkeypatch.setattr(mesys_service, "coating_project", lambda cur, cid: (True, "P"))
    data = make_csv([profile(12.0)] * 2)
    with pytest.raises(MesysError, match="already been loaded"):
        mesys_service.save_scan("C-1", "wet", "a.csv", data, None)
    assert RacingConnection.rolled_back


def test_foil_only_file_gives_no_summary_but_loads():
    parsed = parse_mesys_csv(make_csv([profile(FOIL)] * 3))
    assert parsed["scan"]["cv_percent"] is None
    assert parsed["warnings"]


# --- The maths, on files small enough to do by hand -------------------------------


def test_uniform_coating_has_zero_cv_and_net_mean():
    scan = parse_mesys_csv(make_csv([profile(12.0)] * 3))["scan"]
    assert scan["foil_level"] == pytest.approx(1.0)
    assert scan["mean_value"] == pytest.approx(11.0)  # 12 gross minus the foil
    assert scan["cv_percent"] == pytest.approx(0.0, abs=1e-9)
    assert scan["cd_cv_percent"] == pytest.approx(0.0, abs=1e-9)
    assert scan["md_cv_percent"] == pytest.approx(0.0, abs=1e-9)
    assert scan["edge_centre_diff_percent"] == pytest.approx(0.0, abs=1e-9)


def test_coating_found_from_the_profile_not_the_lane_edges():
    parsed = parse_mesys_csv(make_csv([profile(12.0)] * 3))
    # the lane's edges span all 24 mm, but the coating is columns 6 to 19
    assert parsed["lanes"][0]["lower_edge"] == 1.0
    assert parsed["scan"]["coated_start_mm"] == 6.0
    assert parsed["scan"]["coated_end_mm"] == 19.0


def test_cv_between_traverses_is_md_cv():
    # net values 10 and 12 on alternate traverses: mean 11, std 1
    rows = [profile(11.0), profile(13.0), profile(11.0), profile(13.0)]
    scan = parse_mesys_csv(make_csv(rows))["scan"]
    assert scan["mean_value"] == pytest.approx(11.0)
    assert scan["cv_percent"] == pytest.approx(100.0 / 11.0)
    assert scan["md_cv_percent"] == pytest.approx(100.0 / 11.0)
    assert scan["cd_cv_percent"] == pytest.approx(0.0, abs=1e-9)


def test_cv_across_the_web_is_cd_cv():
    # every traverse the same: net 9 in the left half of the coating, 11 in the right
    row = [FOIL] * 5 + [10.0] * 7 + [12.0] * 7 + [FOIL] * 5
    scan = parse_mesys_csv(make_csv([row] * 3))["scan"]
    # trimmed columns: 2 each side; 5 of net 9 and 5 of net 11, mean 10, std 1
    assert scan["mean_value"] == pytest.approx(10.0)
    assert scan["cv_percent"] == pytest.approx(10.0)
    assert scan["cd_cv_percent"] == pytest.approx(10.0)
    assert scan["md_cv_percent"] == pytest.approx(0.0, abs=1e-9)


def test_edge_thickening_shows_as_edge_minus_centre():
    # trimmed width 10, so the bands are 2 columns each side: edges 11 vs centre 10
    rows = [profile(11.0, edge=12.0)] * 3
    scan = parse_mesys_csv(make_csv(rows))["scan"]
    assert scan["edge_centre_diff_percent"] == pytest.approx(10.0)


def test_edge_slope_is_trimmed_before_the_cv():
    # the outermost 2 coated columns on each side slope down; they must not count
    row = profile(12.0)
    for k in (5, 6, 17, 18):
        row[k] = 9.0
    scan = parse_mesys_csv(make_csv([row] * 3))["scan"]
    assert scan["mean_value"] == pytest.approx(11.0)
    assert scan["cv_percent"] == pytest.approx(0.0, abs=1e-9)


def test_blanks_are_skipped_in_the_maths():
    row = profile(12.0)
    row[10] = None
    scan = parse_mesys_csv(make_csv([row, profile(12.0)]))["scan"]
    assert scan["mean_value"] == pytest.approx(11.0)
    assert scan["cv_percent"] == pytest.approx(0.0, abs=1e-9)


def test_startup_traverses_flagged_not_deleted():
    # the lane average starts at 0 and 5 (below the alarm band 8 to 14)
    rows = [profile(2.0), profile(6.0), profile(12.0), profile(12.0)]
    parsed = parse_mesys_csv(make_csv(rows, lane_averages=[0.0, 5.0, 11.0, 11.0]))
    assert [t["is_startup"] for t in parsed["traverses"]] == [True, True, False, False]
    assert parsed["scan"]["traverses"] == 4
    assert parsed["scan"]["startup_traverses"] == 2
    # the ramp is left out of the summary
    assert parsed["scan"]["mean_value"] == pytest.approx(11.0)
    assert parsed["scan"]["cv_percent"] == pytest.approx(0.0, abs=1e-9)


def test_a_later_dip_is_not_startup_but_counts_outside_intervention():
    rows = [profile(12.0)] * 4
    averages = [11.0, 8.0, 11.0, 11.0]
    parsed = parse_mesys_csv(make_csv(rows, lane_averages=averages))
    assert parsed["scan"]["startup_traverses"] == 0
    assert parsed["scan"]["out_of_intervention_pct"] == pytest.approx(25.0)


def test_out_of_intervention_uses_intervention_limits():
    # limits 9.5 to 12.5: 9.0 and 13.0 are outside, 10 and 12 inside
    averages = [10.0, 9.0, 13.0, 12.0]
    parsed = parse_mesys_csv(make_csv([profile(12.0)] * 4, lane_averages=averages))
    assert parsed["scan"]["out_of_intervention_pct"] == pytest.approx(50.0)


def test_no_limits_means_no_startup_and_no_out_of_intervention():
    parsed = parse_mesys_csv(make_csv([profile(12.0)] * 3, limit_values={}))
    assert parsed["scan"]["startup_traverses"] == 0
    assert parsed["scan"]["out_of_intervention_pct"] is None
    assert parsed["scan"]["cv_percent"] == pytest.approx(0.0, abs=1e-9)


def test_band_never_reached_flags_nothing_and_warns():
    parsed = parse_mesys_csv(make_csv([profile(12.0)] * 3, lane_averages=[0, 1, 2]))
    assert parsed["scan"]["startup_traverses"] == 0
    assert any("alarm band" in w for w in parsed["warnings"])


def test_bare_foil_traverses_are_left_out_of_the_summary():
    # coating, then the web runs bare: those rows read about zero on the lane average
    rows = [profile(12.0)] * 4 + [profile(FOIL)] * 3
    averages = [11.0] * 4 + [0.0] * 3
    parsed = parse_mesys_csv(make_csv(rows, lane_averages=averages))
    assert parsed["scan"]["summary_traverses"] == 4
    assert [t["in_summary"] for t in parsed["traverses"]] == [True] * 4 + [False] * 3
    assert parsed["scan"]["mean_value"] == pytest.approx(11.0)
    # the dry station's bare-foil head is start-up (before the band is first reached)
    head = parse_mesys_csv(
        make_csv(
            [profile(FOIL)] * 2 + [profile(12.0)] * 3,
            lane_averages=[0.0, 0.0, 11.0, 11.0, 11.0],
        )
    )
    assert head["scan"]["startup_traverses"] == 2
    assert head["scan"]["summary_traverses"] == 3


def test_thin_summary_is_warned_about():
    parsed = parse_mesys_csv(make_csv([profile(12.0)] * 3))
    assert any("only 3 traverses" in w for w in parsed["warnings"])


# --- Pairing wet and dry ---------------------------------------------------------


def test_pairing_by_x_position():
    wet = [0.0, 0.25, 0.5, 0.75, 1.0]
    dry = [0.5, 0.75, 1.0, 1.25]
    pairs = pair_by_x_position(wet, dry, tolerance=0.01)
    assert pairs == [([2], [0]), ([3], [1]), ([4], [2])]
    assert np.allclose([wet[w[0]] for w, _ in pairs], [dry[d[0]] for _, d in pairs])


def test_pairing_groups_traverses_that_share_a_position():
    # the web stood still for a few traverses, so one position holds several
    wet = [1.0, 1.0, 1.0, 2.0, 2.0]
    dry = [1.0, 1.0, 2.0, 2.0, 2.0, 2.0]
    assert pair_by_x_position(wet, dry, tolerance=0.01) == [
        ([0, 1, 2], [0, 1]),
        ([3, 4], [2, 3, 4, 5]),
    ]


def test_pairing_ignores_far_traverses_and_blanks():
    assert pair_by_x_position([None, 5.0], [0.0, 1.0], tolerance=0.1) == []
    assert pair_by_x_position([1.0], [], tolerance=0.1) == []
