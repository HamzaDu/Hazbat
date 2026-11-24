"""Model C1: early-life cycle prediction, after Severson et al. (2019). No web code.

Question: from a cell's first 100 cycles, how well can its cycle life be predicted?
One row is one cell. The target is the natural log of the cycles to 80 % of nominal
capacity (NOMINAL_MAH). The features are the early-life features that
services/cycle_features.py stores in tbl_cell_features (REDUCED_FEATURES).

Each cell is its own group, so scoring is leave-one-cell-out: a cell is predicted by
a model that never saw it. A Dummy model (the mean log life) is scored on the same
folds. The simple model is an elastic net on standardised features, as in the paper;
a small boosted tree is kept only if it has the lower held-out error.
"""

import numpy as np
import pandas as pd
from scipy.stats import pearsonr, spearmanr
from sklearn.dummy import DummyRegressor
from sklearn.ensemble import GradientBoostingRegressor
from sklearn.impute import SimpleImputer
from sklearn.inspection import permutation_importance
from sklearn.linear_model import ElasticNetCV
from sklearn.model_selection import GroupKFold, LeaveOneGroupOut
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from core.db import get_connection
from services.cycle_features import (
    FEATURE_COLUMNS,
    LATE_CYCLE,
    REDUCED_FEATURES,
    early_features,
)

NOMINAL_MAH = 1100.0  # the Severson cells' nominal capacity
END_OF_LIFE = 0.8  # fraction of nominal capacity
SMOOTH_CYCLES = 5  # running median window, to ignore single noisy cycles
MIN_CELLS = 10
IMPORTANCE_FOLDS = 5
IMPORTANCE_REPEATS = 20
MAX_SCATTER_POINTS = 800

DATA_TYPE = "cycling"
ELASTIC_NET = "Elastic net"
BOOSTED_TREE = "Boosted tree"
TARGET = "log(cycles to 80 % of nominal capacity)"
SPLIT_METHOD = "Leave one cell out"
METRIC_NAME = "RMSE (log cycles)"


class ModelError(ValueError):
    """Too few cells to train; the message is shown to the user."""


# --- Life from capacity ---------------------------------------------------------


def cycles_to_end_of_life(capacity_mah, nominal_capacity_mah=NOMINAL_MAH):
    """The first cycle (counting from 1) whose smoothed discharge capacity is at or
    below 80 % of nominal, or None if the test ended before that (censored).
    """
    capacity = np.asarray(capacity_mah, dtype=float)
    if capacity.size < SMOOTH_CYCLES:
        return None
    smooth = pd.Series(capacity).rolling(SMOOTH_CYCLES, center=True).median()
    below = np.flatnonzero(smooth.to_numpy() <= END_OF_LIFE * nominal_capacity_mah)
    if below.size == 0:
        return None
    return int(below[0]) + 1


def capacity_retention(capacity_mah):
    """Last capacity over the best of the first 10 cycles, or NaN without both."""
    capacity = np.asarray(capacity_mah, dtype=float)
    if capacity.size < SMOOTH_CYCLES or not np.isfinite(capacity[:10]).any():
        return np.nan
    return float(capacity[-1] / np.nanmax(capacity[:10]))


def all_missing(row, features):
    """True when none of the features of a row has a value."""
    for name in features:
        if not np.isnan(row[name]):
            return False
    return True


def summary_features(capacity_mah, charge_minutes, features):
    """The features that need only per-cycle summaries, for a cell stored without
    them (a test with no curve of cycles 10 and 100, e.g. the BRAID-world cells).
    The four dQ(V) features stay missing. Returns {} if the test is too short.
    """
    capacity = np.asarray(capacity_mah, dtype=float) / 1000
    if capacity.size < LATE_CYCLE or not np.isfinite(capacity[1:LATE_CYCLE]).all():
        return {}
    # early_features() needs a curve: pass a dummy and drop the dQ(V) features
    found = early_features([0.0, 1.0], capacity, charge_minutes)
    values = {}
    for name in features:
        value = found.get(name)
        if name.endswith("_dq") or value is None:
            values[name] = np.nan
        else:
            values[name] = value
    return values


# --- Loading --------------------------------------------------------------------


def load_cells(source, features=REDUCED_FEATURES, conn=None):
    """One row per cell of a source: cell_id, the features, n_cycles, the
    capacity retention and life (cycles to 80 %, None when censored). Cells without
    features (feature_error set) are left out. Reads the newest file of each cell.
    """
    # Column names go into the SQL, so only the stored feature columns are allowed.
    for name in features:
        if name not in FEATURE_COLUMNS:
            raise ValueError(f"Unknown feature: {name!r}")
    columns = ", ".join("f." + name for name in features)
    query = (
        "SELECT d.cycling_id, d.record_id, f.n_cycles, "
        + columns
        + " FROM tbl_cycling_data d JOIN tbl_cell_features f USING (cycling_id) "
        "WHERE d.source = %s AND f.feature_error IS NULL "
        "AND d.cycling_id = (SELECT MAX(x.cycling_id) FROM tbl_cycling_data x "
        "WHERE x.record_id = d.record_id AND x.source = d.source) "
        "ORDER BY d.record_id"
    )
    own = conn is None
    if own:
        conn = get_connection(read_only=True)
    cur = conn.cursor()
    try:
        cur.execute(query, (source,))
        cells = cur.fetchall()
        rows = []
        for cell in cells:
            cur.execute(
                "SELECT discharge_mah, charge_time_s FROM tbl_cycle_summary "
                "WHERE cycling_id = %s ORDER BY cycle_no",
                (cell[0],),
            )
            capacity = []
            charge_minutes = []
            for value, seconds in cur.fetchall():
                capacity.append(np.nan if value is None else value)
                charge_minutes.append(np.nan if seconds is None else seconds / 60)
            row = {"cell_id": cell[1], "n_cycles": cell[2]}
            for name, value in zip(features, cell[3:], strict=True):
                row[name] = np.nan if value is None else value
            if all_missing(row, features):
                row.update(summary_features(capacity, charge_minutes, features))
            row["retention"] = capacity_retention(capacity)
            row["life"] = cycles_to_end_of_life(capacity)
            rows.append(row)
    finally:
        cur.close()
        if own:
            conn.close()
    return pd.DataFrame(rows)


def training_table(cells):
    """The cells with a known life, plus the log life as the target column."""
    table = cells[cells["life"].notna()].copy()
    table["log_life"] = np.log(table["life"].astype(float))
    return table.reset_index(drop=True)


# --- Models ---------------------------------------------------------------------


def make_model(name):
    """An untrained pipeline: median fill for a missing value, then the model."""
    if name == ELASTIC_NET:
        fit = ElasticNetCV(l1_ratio=[0.1, 0.5, 0.9, 1.0], cv=5, max_iter=20000)
        return make_pipeline(SimpleImputer(strategy="median"), StandardScaler(), fit)
    if name == BOOSTED_TREE:
        fit = GradientBoostingRegressor(
            n_estimators=100, max_depth=2, learning_rate=0.05, random_state=0
        )
        return make_pipeline(SimpleImputer(strategy="median"), fit)
    if name == "Dummy":
        return DummyRegressor(strategy="mean")
    raise ValueError(f"Unknown model: {name}")


def usable_features(table, features):
    """The features with at least one value (an all-missing one cannot be filled)."""
    kept = []
    for name in features:
        if table[name].notna().any():
            kept.append(name)
    return kept


def held_out_predictions(name, features_matrix, y, groups):
    """Leave-one-group-out predictions of y, one per row."""
    predicted = np.zeros(len(y))
    for train, test in LeaveOneGroupOut().split(features_matrix, y, groups):
        model = make_model(name)
        model.fit(features_matrix.iloc[train], y.iloc[train])
        predicted[test] = model.predict(features_matrix.iloc[test])
    return predicted


def rmse(actual, predicted):
    return float(np.sqrt(np.mean((np.asarray(actual) - np.asarray(predicted)) ** 2)))


def r_squared(actual, predicted):
    actual = np.asarray(actual)
    residual = np.sum((actual - np.asarray(predicted)) ** 2)
    total = np.sum((actual - actual.mean()) ** 2)
    return float(1 - residual / total)


def mean_percent_error(actual_log, predicted_log):
    """Mean absolute error of the life in cycles, as a percentage of the true life."""
    actual = np.exp(np.asarray(actual_log))
    predicted = np.exp(np.asarray(predicted_log))
    return float(np.mean(np.abs(predicted - actual) / actual) * 100)


def held_out_importance(name, features_matrix, y, groups):
    """Permutation importance (rise in squared error) on held-out cells, averaged
    over GroupKFold folds, each fold fitted on the other cells only."""
    totals = {}
    for column in features_matrix.columns:
        totals[column] = []
    folds = GroupKFold(n_splits=IMPORTANCE_FOLDS).split(features_matrix, y, groups)
    for train, test in folds:
        model = make_model(name)
        model.fit(features_matrix.iloc[train], y.iloc[train])
        found = permutation_importance(
            model,
            features_matrix.iloc[test],
            y.iloc[test],
            scoring="neg_mean_squared_error",
            n_repeats=IMPORTANCE_REPEATS,
            random_state=0,
        )
        for column, value in zip(
            features_matrix.columns, found.importances_mean, strict=True
        ):
            totals[column].append(value)
    importance = []
    for column in features_matrix.columns:
        importance.append({"feature": column, "value": float(np.mean(totals[column]))})
    importance.sort(key=lambda item: item["value"], reverse=True)
    return importance


def planted_check(table):
    """How strongly log variance of dQ(V) goes with log life across the cells."""
    if "log_var_dq" not in table.columns or table["log_var_dq"].notna().sum() < 3:
        return None
    known = table[table["log_var_dq"].notna()]
    pearson = pearsonr(known["log_var_dq"], known["log_life"])[0]
    spearman = spearmanr(known["log_var_dq"], known["log_life"])[0]
    return {"pearson": float(pearson), "spearman": float(spearman), "n": len(known)}


def scatter_points(actual, predicted):
    count = min(len(actual), MAX_SCATTER_POINTS)
    return {
        "actual": [float(value) for value in actual[:count]],
        "predicted": [float(value) for value in predicted[:count]],
    }


# --- Scoring --------------------------------------------------------------------


def train_and_score(table, features=REDUCED_FEATURES, model_name=None):
    """Score the models on a training_table() and return the shared result shape of
    services/model_registry.py, plus these keys: model_name (the one chosen), score
    (both models' held-out scores), planted, features_used. Raises ModelError when
    there are fewer than MIN_CELLS cells. model_name (ELASTIC_NET or BOOSTED_TREE) fixes
    the reported model; without it the lower held-out RMSE decides.
    """
    if len(table) < MIN_CELLS:
        raise ModelError(
            f"Need at least {MIN_CELLS} cells with a known cycle life; "
            f"found {len(table)}."
        )
    used = usable_features(table, features)
    if not used:
        raise ModelError("No feature has any value.")
    features_matrix, y, groups = table[used], table["log_life"], table["cell_id"]

    scores = {}
    predictions = {}
    for name in ("Dummy", ELASTIC_NET, BOOSTED_TREE):
        predicted = held_out_predictions(name, features_matrix, y, groups)
        predictions[name] = predicted
        scores[name] = {
            "rmse": rmse(y, predicted),
            "r2": r_squared(y, predicted),
            "percent_error": mean_percent_error(y, predicted),
        }

    chosen = ELASTIC_NET
    if model_name is not None:
        if model_name not in (ELASTIC_NET, BOOSTED_TREE):
            raise ValueError(f"Unknown model: {model_name}")
        chosen = model_name
    elif scores[BOOSTED_TREE]["rmse"] < scores[ELASTIC_NET]["rmse"]:
        chosen = BOOSTED_TREE
    importance = held_out_importance(chosen, features_matrix, y, groups)
    best = scores[chosen]
    baseline = scores["Dummy"]
    return {
        "data_type": DATA_TYPE,
        "model": "Early-life cycle prediction (" + chosen.lower() + ")",
        "model_name": chosen,
        "target": TARGET,
        "unit": "log cycles",
        "split_method": SPLIT_METHOD,
        "features": used,
        "features_used": used,
        "n_groups": int(groups.nunique()),
        "n_train": len(table) - 1,
        "n_test": len(table),
        "metric_name": METRIC_NAME,
        "metric": best["rmse"],
        "baseline_metric": baseline["rmse"],
        "r2": best["r2"],
        "baseline_r2": baseline["r2"],
        "importance": importance,
        "scatter": scatter_points(y.to_numpy(), predictions[chosen]),
        "metrics": {
            "percent_error": best["percent_error"],
            "baseline_percent_error": baseline["percent_error"],
            "scores": scores,
        },
        "score": scores,
        "planted": planted_check(table),
        "note": "Each cell is predicted by a model that never saw it; the baseline "
        "guesses the mean log life. Synthetic cells: see the model card.",
    }


def fit_final(table, name, features):
    """The chosen model fitted on every cell of the table."""
    model = make_model(name)
    model.fit(table[features], table["log_life"])
    return model


def score_other_cells(model, cells, features):
    """Predict the life of cells that are not in the training set (for example
    short BRAID tests). Returns a table of cell_id, predicted life in cycles and the
    capacity retention at the last cycle. Also the rank correlation of the
    prediction with that retention, or None with fewer than 3 cells.
    """
    if len(cells) == 0:
        return pd.DataFrame(), None
    predicted_log = model.predict(cells[features])
    out = pd.DataFrame(
        {
            "cell_id": cells["cell_id"].to_numpy(),
            "predicted_life": np.exp(predicted_log),
            "n_cycles": cells["n_cycles"].to_numpy(),
            "retention": cells["retention"].to_numpy(),
        }
    )
    if len(out) < 3:
        return out, None
    rho = spearmanr(out["predicted_life"], out["retention"])[0]
    return out, float(rho)
