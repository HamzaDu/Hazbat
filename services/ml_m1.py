"""Model M1: the mixer power model, plus a leave-one-run-out check.

Question: can total mixer power be predicted from rotor speed and the state of
the mix, and how well does it do on a stage, or a whole run, it has never seen?
A row is one second of a mixer log. services/mixing_model.py already scores
leave-one-stage-out; this module calls it unchanged and adds leave-one-run-out.
"""

from services.mixing_model import (
    FEATURES,
    MIN_STAGES,
    ModelError,
    build_table,
    make_model,
    train_and_score,
)

MIN_RUNS = 3


def score_across_runs(runs):
    """Leave-one-run-out scores for the same model, against a Dummy baseline.

    Returns metrics and, for each run, actual and held-out predicted power.
    """
    from sklearn.dummy import DummyRegressor
    from sklearn.metrics import mean_absolute_error, r2_score
    from sklearn.model_selection import LeaveOneGroupOut, cross_val_predict

    data = build_table(runs)
    run_count = data["mixing_id"].nunique() if len(data) else 0
    if run_count < MIN_RUNS:
        raise ModelError(
            f"Need at least {MIN_RUNS} runs to hold one out; found {run_count}."
        )

    X, y, groups = data[list(FEATURES)], data["total_power_w"], data["mixing_id"]
    cv = LeaveOneGroupOut()
    predicted = cross_val_predict(make_model(), X, y, groups=groups, cv=cv)
    baseline = cross_val_predict(DummyRegressor(), X, y, groups=groups, cv=cv)
    data["predicted"] = predicted

    per_run_mae = {}
    for mixing_id, part in data.groupby("mixing_id"):
        per_run_mae[mixing_id] = float(
            mean_absolute_error(part["total_power_w"], part["predicted"])
        )
    return {
        "runs": int(run_count),
        "seconds": int(len(data)),
        "r2": float(r2_score(y, predicted)),
        "mae_w": float(mean_absolute_error(y, predicted)),
        "baseline_r2": float(r2_score(y, baseline)),
        "baseline_mae_w": float(mean_absolute_error(y, baseline)),
        "per_run_mae_w": per_run_mae,
        "actual": y.round(1).tolist(),
        "predicted": data["predicted"].round(1).tolist(),
    }


def score_m1(runs):
    """{'stage_wise': ..., 'run_wise': ...}. run_wise is None with too few runs.

    runs: (mixing_id, log, stages) tuples, as for train_and_score.
    """
    stage_wise = train_and_score(runs)
    run_wise = None
    if len(runs) >= MIN_RUNS:
        run_wise = score_across_runs(runs)
    return {"stage_wise": stage_wise, "run_wise": run_wise}


__all__ = ["MIN_RUNS", "MIN_STAGES", "ModelError", "score_across_runs", "score_m1"]
