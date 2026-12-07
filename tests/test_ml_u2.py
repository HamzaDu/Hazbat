"""Model U2, wet to dry prediction (services/ml_u2.py). No database needed; the
tables are made-up positions with known answers.

pytest -q tests/test_ml_u2.py
"""

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from services.mixing_model import ModelError  # noqa: E402
from services.ml_u2 import (  # noqa: E402
    blocked_splits,
    build_table,
    drying_summary,
    grouped_splits,
    train_and_score,
)


def make_table(coatings=6, rows=20, seed=0):
    """Each coating has its own dry/wet ratio; dry = ratio * wet plus a little noise."""
    rng = np.random.default_rng(seed)
    parts = []
    for c in range(coatings):
        wet = 100.0 + rng.normal(0.0, 5.0, rows)
        ratio = 0.6 + 0.02 * c
        parts.append(
            pd.DataFrame(
                {
                    "coating": f"C{c}",
                    "x": np.arange(rows) * 0.25,
                    "wet_avg": wet,
                    "dry_avg": ratio * wet + rng.normal(0.0, 0.1, rows),
                    "wet_cd_cv": rng.uniform(1.0, 2.0, rows),
                    "wet_edge_centre": rng.normal(0.0, 1.0, rows),
                    "n_wet": 1,
                    "n_dry": 1,
                }
            )
        )
    return pd.concat(parts, ignore_index=True)


def test_blocked_folds_beat_baseline_on_one_coating():
    table = make_table(coatings=1, rows=40)
    result = train_and_score(table)
    assert result["n_groups"] == 1
    assert "Blocked" in result["split_method"]
    assert result["metric"] < 0.2 * result["baseline_metric"]
    assert result["r2"] > 0.8


def test_grouped_folds_run_and_report_baseline():
    result = train_and_score(make_table())
    assert result["split_method"] == "Leave one coating out"
    assert result["n_groups"] == 6
    assert result["metric"] > 0
    assert result["baseline_metric"] > 0
    assert result["importance"][-1]["feature"] == "Wet average"


def test_too_little_data_is_an_error():
    with pytest.raises(ModelError):
        train_and_score(make_table(coatings=1, rows=8))
    with pytest.raises(ModelError):
        train_and_score(make_table(coatings=2, rows=20))
    with pytest.raises(ModelError):
        train_and_score(make_table().iloc[0:0])


def test_a_coating_is_never_in_train_and_test():
    table = make_table()
    for train, test in grouped_splits(table):
        train_groups = set(table.loc[train, "coating"])
        test_groups = set(table.loc[test, "coating"])
        assert train_groups.isdisjoint(test_groups)


def test_blocked_folds_leave_a_gap():
    for train, test in blocked_splits(40, block_count=5, gap=2):
        assert set(train).isdisjoint(test)
        gaps = []
        for t in train:
            for s in test:
                gaps.append(abs(t - s))
        assert min(gaps) > 2


def test_build_table_averages_traverses_at_a_position():
    wet = [
        {"x": 1.0, "avg": 100.0, "cd_cv": 1.0, "edge_centre": 0.0},
        {"x": 1.0, "avg": 102.0, "cd_cv": 1.0, "edge_centre": 0.0},
        {"x": 2.0, "avg": 110.0, "cd_cv": 1.0, "edge_centre": 0.0},
    ]
    dry = [{"x": 1.0, "avg": 60.0, "cd_cv": None, "edge_centre": None}]
    table = build_table([("C1", wet, dry)])
    assert len(table) == 1
    assert table.loc[0, "wet_avg"] == pytest.approx(101.0)
    assert table.loc[0, "n_wet"] == 2


def test_drying_summary_finds_each_coatings_ratio():
    summary = drying_summary(make_table())
    ratios = [c["ratio"] for c in summary["per_coating"].values()]
    assert ratios == sorted(ratios)
    assert ratios[0] == pytest.approx(0.6, abs=0.02)
    assert summary["median_residual_spread_pct"] < 1.0
