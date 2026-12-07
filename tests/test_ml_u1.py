"""Model U1: uniformity metrics and scan anomaly detection (services/ml_u1.py).
No database: the scans are small invented dicts."""

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from services.ml_u1 import (
    ModelError,
    analyse_scan,
    analyse_scans,
    control_flags,
    edge_mask,
    load_scans,
    ranked_auc,
    scan_from_row,
)

WIDTH = 60
TRAVERSES = 60
LIMITS = {
    "plus_alarm": 110.0,
    "plus_intervention": 105.0,
    "minus_intervention": 95.0,
    "minus_alarm": 90.0,
}


def make_scan(scan_id, coating_id, gauge="dry", edge_lift=0.0, seed=0, odd_rows=()):
    """A scan of flat profiles at level 100 with a little noise, optionally with the
    outer 15 mm of each side lifted by edge_lift (a fraction)."""
    rng = np.random.default_rng([seed, scan_id])
    cd = np.arange(WIDTH, dtype=float)
    net = 100.0 * (1.0 + rng.normal(0.0, 0.005, size=(TRAVERSES, WIDTH)))
    net[:, edge_mask(cd)] *= 1.0 + edge_lift
    for row in odd_rows:
        net[row, 20:40] *= 1.5  # a bump in the middle of one traverse
    return {
        "scan_id": scan_id,
        "coating_id": coating_id,
        "gauge": gauge,
        "cd_mm": cd,
        "coated_start_mm": 0.0,
        "coated_end_mm": float(WIDTH - 1),
        "foil_level": 2.0,
        "profiles": net + 2.0,
        "lane_average": net.mean(axis=1),
        "is_startup": np.zeros(TRAVERSES, dtype=bool),
        "in_summary": np.ones(TRAVERSES, dtype=bool),
        "limits": dict(LIMITS),
    }


def make_world():
    scans = []
    for i in range(10):
        lift = 0.08 if i in (3, 7) else 0.0
        scans.append(make_scan(i, f"T-{i}", edge_lift=lift))
    return scans


def test_flags_injected_edge_defect_and_beats_baseline():
    result = analyse_scans(make_world(), defect_coatings={"T-3", "T-7"})
    block = result["score"]["gauges"]["dry"]
    assert block["defect_scans"] == 2
    assert block["auc_edge_statistic"] == 1.0
    assert block["auc_edge_statistic"] > block["auc_random"] + 0.3
    by_coating = {s["coating_id"]: s for s in result["per_scan"]}
    assert by_coating["T-3"]["edge_flag_share"] > 0.9
    assert by_coating["T-0"]["edge_flag_share"] < 0.1


def test_within_scan_forest_finds_the_odd_traverse():
    scan = make_scan(1, "T-1", odd_rows=(5,))
    item = analyse_scan(scan)
    position = item["rows"].index(5)
    assert item["forest_flags"][position]


def test_control_chart_uses_the_files_limits():
    values = np.array([100.0, 106.0, 94.0, 111.0, 89.0])
    outside, alarm = control_flags(values, LIMITS)
    assert list(outside) == [False, True, True, True, True]
    assert list(alarm) == [False, False, False, True, True]
    none, _ = control_flags(values, None)
    assert not none.any()


def test_ranked_auc():
    assert ranked_auc([True, False, False], [0.9, 0.1, 0.2]) == 1.0
    assert ranked_auc([True, False], [0.5, 0.5]) == 0.5


def test_too_few_scans_is_a_model_error():
    with pytest.raises(ModelError):
        analyse_scans(make_world()[:2])


def test_too_few_traverses_is_a_model_error():
    scan = make_scan(1, "T-1")
    scan["in_summary"][:] = False
    scan["lane_average"][:] = 0.0
    with pytest.raises(ModelError):
        analyse_scan(scan)


class FakeCursor:
    """Returns the given scan rows once, then nothing."""

    def __init__(self, scan_rows):
        self.scan_rows = scan_rows
        self.queries = 0

    def execute(self, sql, params=None):
        self.queries += 1
        self.last = sql

    def fetchall(self):
        if self.queries == 1:
            return self.scan_rows
        return []

    def fetchone(self):
        return None

    def close(self):
        pass


class FakeConnection:
    def __init__(self, scan_rows):
        self.scan_rows = scan_rows

    def cursor(self):
        return FakeCursor(self.scan_rows)


def test_scans_without_a_coated_region_or_foil_level_are_skipped(caplog):
    no_region = (1, "T-1", "dry", 0.0, 1.0, 24, None, None, None)
    no_foil = (2, "T-2", "wet", 0.0, 1.0, 24, 3.0, 20.0, None)
    assert scan_from_row(FakeCursor([]), no_region) is None
    assert scan_from_row(FakeCursor([]), no_foil) is None
    conn = FakeConnection([no_region, no_foil])
    with caplog.at_level("WARNING"):
        assert load_scans(conn, "T-%") == []
    assert "Skipped 2" in caplog.text


def test_feature_forest_ranks_edge_defect_scans_above_the_rest():
    from services.ml_u1 import feature_forest_scores, scan_features

    scans = make_world()

    scores = feature_forest_scores(scans, {"T-3", "T-7"})

    assert list(scores) == ["dry"]  # the invented world has no wet scans
    block = scores["dry"]
    assert block["scans"] == 10 and block["defect_scans"] == 2
    assert block["auc"] > 0.9
    # The features themselves: the lifted edge shows up in edge_excess
    lifted = scan_features(scans[3])
    plain = scan_features(scans[0])
    assert lifted["edge_excess"] > plain["edge_excess"] + 5
    assert plain["out_of_limit_share"] == 0.0


def test_feature_forest_leaves_out_a_gauge_with_too_few_scans():
    from services.ml_u1 import feature_forest_scores

    # Five scans leave 4 other coatings for each, fewer than the pool needs
    scans = make_world()[:5]

    assert feature_forest_scores(scans, {"T-3"}) == {}
