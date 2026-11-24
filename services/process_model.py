"""Models trained on the process page's own rows (services/process_dataset.py).

Question they answer: given how a coating was mixed, dried and calendered, what
porosity, electrode density or formation capacity should we expect? The model is
trained on the coatings the user may see, inside the app; nothing is exported.

Only inputs are used as features (settings and recipe), never anything measured
after calendering, so the result is not predicted from itself. Every coating is
predicted by a model that never saw it (leave-one-out) and compared with simply
guessing the average. With few coatings that is a demonstration of the method,
not evidence, and the page says so.
"""

import math

import numpy as np
import pandas as pd

MIN_ROWS = 6  # coatings with the target recorded
MIN_COVERAGE = 0.5  # a feature must be recorded for this share of those coatings

TARGETS = {
    "porosity_pct": "Porosity (%)",
    "density_g_cm3": "Electrode density (g/cm³)",
    "mean_formation_capacity": "Formation capacity",
}

LABELS = {
    "mix_energy_kj": "Mixing energy (kJ)",
    "mix_peak_power_w": "Mixer peak power (W)",
    "active_pct": "Active material (%)",
    "conductive_pct": "Conductive additive (%)",
    "binder_pct": "Binder (%)",
    "drying_setpoint_c": "Drying temperature (°C)",
    "drying_duration_min": "Drying time (min)",
    "calender_gap_um": "Calender gap (µm)",
    "coat_weight_gsm": "Coat weight (g/m²)",
    "foil_um": "Foil thickness (µm)",
}
FEATURES = tuple(LABELS)


class ModelError(ValueError):
    """There is not enough data (or the request is wrong); shown to the user."""


def prepare(rows, target):
    """(feature names kept, X, y) for the rows that have the target recorded.
    Features recorded for too few of those rows are left out.
    """
    if target not in TARGETS:
        raise ModelError("Choose what to predict from the list.")
    used = [r for r in rows if r.get(target) is not None]
    if len(used) < MIN_ROWS:
        raise ModelError(
            f"Need at least {MIN_ROWS} coatings with {TARGETS[target].lower()} "
            f"recorded to train; found {len(used)}."
        )
    table = pd.DataFrame(
        [{name: r.get(name) for name in FEATURES} for r in used], dtype=float
    )
    kept = [
        name
        for name in FEATURES
        if table[name].notna().mean() >= MIN_COVERAGE and table[name].nunique() > 0
    ]
    if not kept:
        raise ModelError(
            "None of the process settings are recorded for these coatings."
        )
    y = pd.Series([float(r[target]) for r in used])
    return kept, table[kept], y, [r["coating_id"] for r in used]


def make_model():
    from sklearn.ensemble import RandomForestRegressor
    from sklearn.impute import SimpleImputer
    from sklearn.pipeline import make_pipeline

    return make_pipeline(
        SimpleImputer(strategy="median"),
        RandomForestRegressor(n_estimators=300, random_state=0),
    )


def train_and_score(rows, target):
    """Train on every coating and score each by leave-one-out. Returns a dict for
    the page. Raises ModelError.
    """
    from sklearn.dummy import DummyRegressor
    from sklearn.metrics import mean_absolute_error, r2_score
    from sklearn.model_selection import LeaveOneOut, cross_val_predict

    kept, X, y, ids = prepare(rows, target)
    cv = LeaveOneOut()
    predicted = cross_val_predict(make_model(), X, y, cv=cv)
    baseline = cross_val_predict(DummyRegressor(), X, y, cv=cv)
    mae = float(mean_absolute_error(y, predicted))
    baseline_mae = float(mean_absolute_error(y, baseline))

    final = make_model().fit(X, y)
    importances = final[-1].feature_importances_
    ranked = sorted(zip(kept, importances, strict=True), key=lambda item: item[1])

    return {
        "target": target,
        "label": TARGETS[target],
        "rows": len(y),
        "r2": float(r2_score(y, predicted)),
        "mae": mae,
        "baseline_r2": float(r2_score(y, baseline)),
        "baseline_mae": baseline_mae,
        "beats_baseline": mae < baseline_mae,
        "features": [
            {"key": name, "label": LABELS[name], "median": float(X[name].median())}
            for name in kept
        ],
        "importance": [
            {"feature": LABELS[name], "value": round(float(value), 4)}
            for name, value in ranked
        ],
        "points": [
            {
                "id": ids[i],
                "actual": round(float(y.iloc[i]), 3),
                "predicted": round(float(predicted[i]), 3),
            }
            for i in range(len(y))
        ],
    }


def predict(rows, target, inputs):
    """What the model expects for a planned process. inputs maps feature names to
    numbers; a missing or blank one is treated as unknown. Raises ModelError.
    """
    kept, X, y, _ids = prepare(rows, target)
    values = {}
    for name in kept:
        raw = inputs.get(name)
        if raw is None or str(raw).strip() == "":
            values[name] = np.nan
            continue
        try:
            number = float(raw)
        except ValueError:
            raise ModelError(f"{LABELS[name]} must be a number.") from None
        if not math.isfinite(number):
            raise ModelError(f"{LABELS[name]} must be a number.")
        values[name] = number
    model = make_model().fit(X, y)
    result = model.predict(pd.DataFrame([values], columns=kept))[0]
    return {"target": target, "label": TARGETS[target], "prediction": float(result)}
