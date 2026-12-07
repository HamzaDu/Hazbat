"""Model M1, the mixer power model with a leave-one-run-out check (services/ml_m1.py).
No database needed.

pytest -q tests/test_ml_m1.py
"""

import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from services.ml_m1 import MIN_RUNS, ModelError, score_across_runs, score_m1


def make_run(speeds):
    """One run: a 40 s stage at each speed, 5 s apart. Power follows the speed."""
    rows = []
    stage_rows = []
    clock = 0
    for number, rpm in enumerate(speeds, start=1):
        for second in range(40):
            rows.append(
                {
                    "t_s": clock + second,
                    "rotor_rpm": rpm,
                    "total_power_w": rpm / 10 + second * 0.5,
                }
            )
        stage_rows.append(
            {
                "stage_no": number,
                "start_s": clock,
                "duration_s": 40,
                "rotor_rpm": rpm,
                "pause_before_s": 5 if number > 1 else 0,
                "energy_kj": rpm / 10 * 40 / 1000,
            }
        )
        clock += 45
    return pd.DataFrame(rows), pd.DataFrame(stage_rows)


def make_runs(count):
    runs = []
    for number in range(count):
        log, stages = make_run([3000 + 100 * number, 2400, 2000, 1500])
        runs.append((f"MIX-{number}", log, stages))
    return runs


def test_stage_wise_beats_baseline():
    scores = score_m1(make_runs(4))
    stage = scores["stage_wise"]
    assert stage["mae_w"] < stage["baseline_mae_w"]
    assert stage["stages"] == 16


def test_run_wise_beats_baseline():
    run = score_across_runs(make_runs(4))
    assert run["runs"] == 4
    assert run["mae_w"] < run["baseline_mae_w"]
    assert len(run["actual"]) == len(run["predicted"]) == run["seconds"]


def test_too_few_runs_skips_run_wise():
    scores = score_m1(make_runs(1))
    assert scores["run_wise"] is None


def test_run_wise_needs_enough_runs():
    with pytest.raises(ModelError):
        score_across_runs(make_runs(MIN_RUNS - 1))


def test_too_few_stages_raises():
    log, stages = make_run([3000, 2400])
    with pytest.raises(ModelError):
        score_m1([("MIX-1", log, stages)])
