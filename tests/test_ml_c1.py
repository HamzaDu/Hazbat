"""Model C1, early-life cycle prediction (services/ml_c1.py). A tiny synthetic table
and no database.

pytest -q tests/test_ml_c1.py
"""

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from sklearn.model_selection import LeaveOneGroupOut

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from services import ml_c1  # noqa: E402

FEATURES = ("log_var_dq", "fade_slope", "noise_a")


def make_table(n_cells=20, seed=1):
    """One row per cell: log_var_dq tracks log life closely, the others are noise."""
    rng = np.random.default_rng(seed)
    log_life = rng.uniform(5.0, 7.0, n_cells)
    table = pd.DataFrame(
        {
            "cell_id": [f"CELL-{i:02d}" for i in range(n_cells)],
            "log_life": log_life,
            "log_var_dq": -0.8 * log_life + rng.normal(0, 0.05, n_cells),
            "fade_slope": rng.normal(0, 1, n_cells),
            "noise_a": rng.normal(0, 1, n_cells),
        }
    )
    table["life"] = np.exp(table["log_life"])
    return table


def test_beats_dummy_on_an_obvious_signal():
    result = ml_c1.train_and_score(make_table(), features=FEATURES)
    assert result["metric"] < result["baseline_metric"] / 2
    assert result["r2"] > 0.8
    assert result["data_type"] == "cycling"
    assert result["n_groups"] == 20
    assert result["importance"][0]["feature"] == "log_var_dq"
    assert result["planted"]["pearson"] < -0.9


def test_each_cell_is_its_own_group():
    table = make_table()
    splits = LeaveOneGroupOut().split(table, table["log_life"], table["cell_id"])
    for train, test in splits:
        train_cells = set(table["cell_id"].iloc[train])
        test_cells = set(table["cell_id"].iloc[test])
        assert len(test_cells) == 1
        assert not train_cells & test_cells


def test_load_cells_rejects_a_feature_name_that_is_not_a_stored_column():
    with pytest.raises(ValueError, match="Unknown feature"):
        ml_c1.load_cells("synthetic", features=("n_cycles; DROP TABLE x",))


def test_too_few_cells_is_a_model_error():
    with pytest.raises(ml_c1.ModelError):
        ml_c1.train_and_score(make_table(n_cells=5), features=FEATURES)


def test_life_is_the_first_cycle_below_80_percent():
    capacity = np.linspace(1100, 800, 301)  # 1 mAh per cycle fall
    life = ml_c1.cycles_to_end_of_life(capacity)
    assert abs(life - 221) <= 2  # 880 mAh is reached at cycle 221


def test_life_is_none_when_the_test_ends_early():
    assert ml_c1.cycles_to_end_of_life(np.linspace(1100, 1000, 200)) is None
    assert ml_c1.cycles_to_end_of_life([1000, 990]) is None


def test_summary_features_leave_the_dq_features_missing():
    capacity = 1000 - 0.5 * np.arange(200)  # mAh
    minutes = np.full(200, 10.0)
    values = ml_c1.summary_features(capacity, minutes, ml_c1.REDUCED_FEATURES)
    assert np.isnan(values["log_var_dq"])
    assert values["fade_slope"] == pytest.approx(-0.0005, rel=1e-2)
    assert values["charge_time_2to6"] == pytest.approx(10.0)
    assert ml_c1.summary_features(capacity[:50], minutes[:50], ("fade_slope",)) == {}


def test_other_cells_are_scored_without_training_on_them():
    table = make_table()
    model = ml_c1.fit_final(table, ml_c1.ELASTIC_NET, list(FEATURES))
    other = make_table(n_cells=6, seed=2)
    other["n_cycles"] = 200
    other["retention"] = np.linspace(0.9, 0.99, 6)
    scored, rho = ml_c1.score_other_cells(model, other, list(FEATURES))
    assert len(scored) == 6
    assert (scored["predicted_life"] > 0).all()
    assert rho is not None


def test_model_name_fixes_the_reported_model():
    table = make_table()

    forced_tree = ml_c1.train_and_score(table, FEATURES, model_name=ml_c1.BOOSTED_TREE)
    forced_net = ml_c1.train_and_score(table, FEATURES, model_name=ml_c1.ELASTIC_NET)

    assert forced_tree["model_name"] == ml_c1.BOOSTED_TREE
    assert forced_net["model_name"] == ml_c1.ELASTIC_NET
    # Both models are still scored, so the other one stays available as a comparison
    assert set(forced_net["score"]) == {"Dummy", ml_c1.ELASTIC_NET, ml_c1.BOOSTED_TREE}
    with pytest.raises(ValueError):
        ml_c1.train_and_score(table, FEATURES, model_name="Dummy")
