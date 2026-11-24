"""Tests for the in-app models on the process page (services/process_model.py).
The model maths needs no database; the two routes are checked for login and for
errors the user can read.
"""

import random
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import main  # noqa: E402
from services.process_model import (  # noqa: E402
    FEATURES,
    MIN_ROWS,
    ModelError,
    predict,
    train_and_score,
)


def synthetic(count=24, noise=0.0):
    """Porosity falls as the calender gap closes, so there is something to find."""
    rng = random.Random(1)
    rows = []
    for i in range(count):
        gap = 60 + 3 * i
        row = dict.fromkeys(FEATURES)
        row.update(
            coating_id=f"X-C{i:03d}",
            calender_gap_um=gap,
            drying_setpoint_c=80 + (i % 3) * 10,
            mix_energy_kj=rng.uniform(5, 15),
            porosity_pct=20 + 0.3 * gap + rng.uniform(-noise, noise),
        )
        rows.append(row)
    return rows


def test_a_real_relationship_beats_guessing_the_average():
    result = train_and_score(synthetic(), "porosity_pct")
    assert result["rows"] == 24
    assert result["beats_baseline"] is True
    assert result["r2"] > 0.8
    assert result["importance"][-1]["feature"] == "Calender gap (µm)"
    assert len(result["points"]) == 24


def test_noise_is_reported_not_hidden():
    rng = random.Random(2)
    rows = synthetic()
    for row in rows:
        row["porosity_pct"] = rng.uniform(20, 40)
    result = train_and_score(rows, "porosity_pct")
    assert result["r2"] < 0.3


def test_too_few_coatings_is_an_error_the_user_can_read():
    with pytest.raises(ModelError, match=f"at least {MIN_ROWS}"):
        train_and_score(synthetic(MIN_ROWS - 1), "porosity_pct")


def test_unknown_target_is_rejected():
    with pytest.raises(ModelError):
        train_and_score(synthetic(), "compression_ratio")


def test_features_that_are_mostly_blank_are_left_out():
    rows = synthetic()
    for row in rows[:20]:
        row["mix_peak_power_w"] = None
    rows[20]["mix_peak_power_w"] = 100
    result = train_and_score(rows, "porosity_pct")
    assert "Mixer peak power (W)" not in {f["label"] for f in result["features"]}


def test_outputs_are_never_used_as_inputs():
    for forbidden in (
        "porosity_pct",
        "density_g_cm3",
        "thickness_after_um",
        "compression_ratio",
    ):
        assert forbidden not in FEATURES


def test_prediction_follows_the_relationship_and_allows_blanks():
    rows = synthetic()
    wide = predict(rows, "porosity_pct", {"calender_gap_um": "120"})["prediction"]
    tight = predict(
        rows, "porosity_pct", {"calender_gap_um": "60", "mix_energy_kj": ""}
    )["prediction"]
    assert wide > tight


@pytest.mark.parametrize("bad", ["abc", "nan", "inf"])
def test_prediction_rejects_non_numbers(bad):
    with pytest.raises(ModelError):
        predict(synthetic(), "porosity_pct", {"calender_gap_um": bad})


def test_model_routes_need_login():
    anonymous = TestClient(main.app, follow_redirects=False)
    assert anonymous.get("/api/process/model").status_code in (302, 303, 307)
    assert anonymous.post("/api/process/predict", json={}).status_code in (
        302,
        303,
        307,
    )
