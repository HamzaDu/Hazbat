"""Model U3, mixing -> coating uniformity (services/ml_u3.py). Uses a tiny made-up
table; no database, no SYN-/REAL- rows.

pytest -q tests/test_ml_u3.py
"""

import numpy as np
import pandas as pd
import pytest

from services import ml_u3


def tiny_table(runs=12, seed=1):
    rng = np.random.default_rng(seed)
    knead = rng.uniform(40, 140, runs)
    table = pd.DataFrame(
        {
            "coating_id": [f"T-{i}" for i in range(runs)],
            "mixing_id": [f"M-{i}" for i in range(runs)],
            "knead_energy_kj": knead,
            "total_energy_kj": knead + rng.uniform(10, 40, runs),
            "peak_power_w": rng.uniform(700, 740, runs),
            "stage_count": 4.0,
            "total_pause_s": rng.uniform(0, 600, runs),
            "solids_fraction": rng.uniform(0.55, 0.8, runs),
        }
    )
    table["dry_cv_percent"] = 3.0 - 0.02 * (knead - 90) + rng.normal(0, 0.1, runs)
    return table


def test_obvious_signal_beats_the_dummy():
    result = ml_u3.fit_and_score(tiny_table())
    assert result["r2"] > 0.8
    assert result["mae"] < result["baseline_mae"]
    assert result["coefficients"]["knead_energy_kj"] < 0
    assert result["importance"][0]["feature"] == "knead_energy_kj"


def test_a_run_is_never_split_across_folds():
    from sklearn.model_selection import LeaveOneGroupOut

    table = tiny_table(6)
    table = pd.concat([table, table.assign(coating_id="T-b")], ignore_index=True)
    groups = table["mixing_id"]
    for train, test in LeaveOneGroupOut().split(table, groups=groups):
        assert not set(groups.iloc[train]) & set(groups.iloc[test])
    result = ml_u3.fit_and_score(table)
    assert result["rows"] == 12
    assert result["runs"] == 6


def test_too_few_runs_raises_model_error():
    with pytest.raises(ml_u3.ModelError, match="at least"):
        ml_u3.fit_and_score(tiny_table(4))


def test_rows_without_a_run_are_dropped_so_real_style_rows_raise():
    table = tiny_table(8)
    table["mixing_id"] = None
    with pytest.raises(ml_u3.ModelError):
        ml_u3.fit_and_score(table)


def test_learning_curve_runs_on_a_tiny_table():
    curve = ml_u3.learning_curve(tiny_table(10), sizes=(5, 8, 10), draws=5)
    assert [row["n"] for row in curve] == [5, 8, 10]
    for row in curve:
        assert 0 <= row["share_found"] <= 1
    assert ml_u3.first_n_reaching(curve, 0.0) == 5


def test_standard_shape_has_the_registry_keys():
    shape = ml_u3.to_standard(ml_u3.fit_and_score(tiny_table()))
    assert shape["data_type"] == "coating"
    assert shape["split_method"] == "Leave one mixing run out"
