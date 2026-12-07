"""Model U3: what in the mixing run explains how even the coating comes out?

One row is one coating (a row of v_coating_features). Several coatings from one mixing
run would share their mixing numbers, so every fold holds out whole runs
(leave-one-run-out). A ridge model on standardised features is tried first; gradient
boosting with small trees is used only if it scores better on the held-out runs. The
result is compared with a dummy that guesses the training mean on the same folds.
"""

import numpy as np
import pandas as pd

MIN_RUNS = 5

MIXING_FEATURES = (
    "knead_energy_kj",
    "total_energy_kj",
    "peak_power_w",
    "stage_count",
    "total_pause_s",
    "solids_fraction",
)
TARGET = "dry_cv_percent"
# Margin by which boosting must beat ridge (R2) before it replaces it
BOOST_MARGIN = 0.02
LEARNING_SIZES = (5, 8, 10, 15, 20, 25, 30)

VIEW_COLUMNS = (
    "coating_id",
    "mixing_id",
    "knead_energy_kj",
    "total_energy_kj",
    "peak_power_w",
    "stage_count",
    "total_pause_s",
    "solids_fraction",
    "coat_weight_gsm",
    "porosity",
    "dry_cv_percent",
    "dry_md_cv_percent",
    "dry_wet_ratio",
    "mean_capacity_retention",
)


class ModelError(ValueError):
    """There is not enough data to train; the message is shown to the user."""


def load_table(conn, id_prefix):
    """The coating rows whose coating_id starts with id_prefix, as a DataFrame."""
    query = (
        "SELECT " + ", ".join(VIEW_COLUMNS) + " FROM v_coating_features "
        "WHERE coating_id LIKE %s ORDER BY coating_id"
    )
    cur = conn.cursor()
    try:
        cur.execute(query, (id_prefix + "%",))
        rows = cur.fetchall()
    finally:
        cur.close()
    table = pd.DataFrame(rows, columns=list(VIEW_COLUMNS))
    for name in VIEW_COLUMNS[2:]:
        table[name] = pd.to_numeric(table[name], errors="coerce")
    return table


def usable_rows(table, target_name, features):
    """Rows with a run, the target and every feature recorded (NULL is never 0)."""
    needed = ["mixing_id", target_name, *features]
    return table.dropna(subset=needed).reset_index(drop=True)


def make_ridge():
    from sklearn.linear_model import RidgeCV
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    return make_pipeline(StandardScaler(), RidgeCV(alphas=(0.1, 1.0, 10.0, 100.0)))


def make_boost():
    from sklearn.ensemble import GradientBoostingRegressor

    return GradientBoostingRegressor(
        n_estimators=100,
        max_depth=2,
        learning_rate=0.05,
        subsample=0.8,
        random_state=0,
    )


def held_out_predictions(model, X, y, groups):
    """Each row predicted by a model that never saw its run."""
    from sklearn.model_selection import LeaveOneGroupOut, cross_val_predict

    return cross_val_predict(model, X, y, groups=groups, cv=LeaveOneGroupOut())


def standard_coefficients(X, y):
    """Ridge coefficients on standardised features: sign and size of each effect."""
    model = make_ridge().fit(X, y)
    coefs = model[-1].coef_
    return dict(zip(X.columns, [float(c) for c in coefs], strict=True))


def fit_and_score(table, target_name=TARGET, features=MIXING_FEATURES, seed=0):
    """Score ridge, boosting and a dummy with leave-one-run-out; explain the winner.

    Returns a dict: scores, the chosen model's permutation importance (on the model
    fitted to every row), ridge standardised coefficients and a predicted-vs-actual
    scatter. Raises ModelError with fewer than MIN_RUNS usable runs.
    """
    from sklearn.dummy import DummyRegressor
    from sklearn.inspection import permutation_importance
    from sklearn.metrics import mean_absolute_error, r2_score

    features = list(features)
    data = usable_rows(table, target_name, features)
    run_count = data["mixing_id"].nunique()
    if run_count < MIN_RUNS:
        raise ModelError(
            f"Need at least {MIN_RUNS} mixing runs with a coating and scan numbers "
            f"to train; found {run_count}."
        )

    X, y, groups = data[features], data[target_name], data["mixing_id"]
    ridge_pred = held_out_predictions(make_ridge(), X, y, groups)
    boost_pred = held_out_predictions(make_boost(), X, y, groups)
    base_pred = held_out_predictions(DummyRegressor(), X, y, groups)

    ridge_r2 = float(r2_score(y, ridge_pred))
    boost_r2 = float(r2_score(y, boost_pred))
    if boost_r2 > ridge_r2 + BOOST_MARGIN:
        name, final, predicted = "Gradient boosting", make_boost(), boost_pred
    else:
        name, final, predicted = "Ridge", make_ridge(), ridge_pred
    final.fit(X, y)

    scored = permutation_importance(final, X, y, n_repeats=30, random_state=seed)
    ranked = sorted(
        zip(features, scored.importances_mean, strict=True),
        key=lambda item: item[1],
        reverse=True,
    )
    return {
        "model": name,
        "target": target_name,
        "features": features,
        "rows": int(len(data)),
        "runs": int(run_count),
        "r2": float(r2_score(y, predicted)),
        "mae": float(mean_absolute_error(y, predicted)),
        "baseline_r2": float(r2_score(y, base_pred)),
        "baseline_mae": float(mean_absolute_error(y, base_pred)),
        "ridge_r2": ridge_r2,
        "boost_r2": boost_r2,
        "importance": [{"feature": f, "value": round(float(v), 4)} for f, v in ranked],
        "coefficients": standard_coefficients(X, y),
        "scatter": {
            "actual": [float(v) for v in y],
            "predicted": [float(v) for v in predicted],
        },
    }


def rank_of(result, feature):
    """1 = the most important feature in the permutation importance."""
    names = [item["feature"] for item in result["importance"]]
    return names.index(feature) + 1


def planted_checks(table):
    """Fit the models behind planted effects 1, 2, 3 and 5 (see PLANTED.md).

    Each entry holds the fit, the feature of interest, its ridge coefficient sign and
    its importance rank. Effect 5 also has a control fit without dry CV.
    """
    checks = {}
    plans = (
        ("1", TARGET, MIXING_FEATURES, "knead_energy_kj"),
        ("2", "dry_md_cv_percent", MIXING_FEATURES, "total_pause_s"),
        ("3", "dry_wet_ratio", MIXING_FEATURES, "solids_fraction"),
        (
            "5",
            "mean_capacity_retention",
            ("dry_cv_percent", *MIXING_FEATURES),
            "dry_cv_percent",
        ),
    )
    for key, target_name, features, focus in plans:
        fit = fit_and_score(table, target_name, features)
        checks[key] = {
            "fit": fit,
            "feature": focus,
            "coefficient": fit["coefficients"][focus],
            "rank": rank_of(fit, focus),
        }
    checks["5_control"] = {
        "fit": fit_and_score(table, "mean_capacity_retention", MIXING_FEATURES)
    }
    return checks


def learning_curve(
    table,
    sizes=LEARNING_SIZES,
    draws=200,
    seed=20261123,
    target_name=TARGET,
    focus=None,
):
    """How many runs until the main effect is found?

    For each n, draw n runs at random (no repeats), fit ridge, and record two things:
    whether the focus feature (knead energy) has the right sign (negative) and the
    largest standardised ridge coefficient (so ranks first), and the leave-one-run-out
    R2 inside the subset. The share of draws meeting both sign and top rank is
    "found". With n equal to every run, all draws are the same subset.
    """
    from sklearn.metrics import r2_score

    focus = focus or "knead_energy_kj"
    features = list(MIXING_FEATURES)
    data = usable_rows(table, target_name, features)
    groups = data["mixing_id"].unique()
    if len(groups) < MIN_RUNS:
        raise ModelError(
            f"Need at least {MIN_RUNS} mixing runs for a learning curve; "
            f"found {len(groups)}."
        )
    rng = np.random.default_rng(seed)
    rows = []
    for n in sizes:
        if n > len(groups):
            continue
        found = 0
        right_sign = 0
        scores = []
        for _ in range(draws):
            chosen = rng.choice(groups, size=n, replace=False)
            part = data[data["mixing_id"].isin(chosen)]
            X, y = part[features], part[target_name]
            coefs = standard_coefficients(X, y)
            negative = coefs[focus] < 0
            top = max(coefs, key=lambda name: abs(coefs[name])) == focus
            right_sign += int(negative)
            found += int(negative and top)
            predicted = held_out_predictions(make_ridge(), X, y, part["mixing_id"])
            scores.append(float(r2_score(y, predicted)))
        rows.append(
            {
                "n": int(n),
                "share_found": found / draws,
                "share_right_sign": right_sign / draws,
                "median_r2": float(np.median(scores)),
                "q25_r2": float(np.percentile(scores, 25)),
                "q75_r2": float(np.percentile(scores, 75)),
            }
        )
    return rows


def first_n_reaching(curve, share):
    """The smallest n whose share_found is at least share, or None."""
    for row in curve:
        if row["share_found"] >= share:
            return row["n"]
    return None


def to_standard(result, unit="% CV"):
    """The shared result shape for services.model_registry.record_run."""
    return {
        "data_type": "coating",
        "model": result["model"],
        "target": result["target"],
        "unit": unit,
        "split_method": "Leave one mixing run out",
        "features": result["features"],
        "n_groups": result["runs"],
        "n_train": None,
        "n_test": result["rows"],
        "metric_name": f"MAE ({unit})",
        "metric": result["mae"],
        "baseline_metric": result["baseline_mae"],
        "r2": result["r2"],
        "baseline_r2": result["baseline_r2"],
        "importance": result["importance"],
        "scatter": result["scatter"],
        "metrics": {"ridge_r2": result["ridge_r2"], "boost_r2": result["boost_r2"]},
        "note": "Each coating is predicted by a model that never saw its mixing run; "
        "the baseline guesses the average.",
    }
