"""The ML Hub's model playground: six scikit-learn regressors, their hyperparameters,
auto-tune by random search inside grouped nested cross-validation, and scoring
(routers/ml_hub.py).

Every model is a Pipeline with StandardScaler, so scaling is learnt inside each training
fold. Folds are grouped (by coating at cell level, by mix batch at coating level), so
near-identical rows never sit on both sides of a split. Rows missing the target or any
input are left out.
"""

import math
import time
import warnings

import numpy as np

from services.model_registry import list_runs, record_run

DATA_TYPE = "ml_hub"
SEED = 0
MAX_FOLDS = 5
INNER_FOLDS = 3
MIN_ROWS = 8
MIN_GROUPS = 3
# GP length scales on standardised inputs: shorter than 0.05 sd only memorises rows
LENGTH_BOUNDS = (0.05, 1e3)


class HubError(ValueError):
    """Not enough data, or a setting that cannot be used; shown to the user."""


class Param:
    """One hyperparameter. kind: 'log' (slider over log10), 'float', 'int' or
    'choice'."""

    def __init__(
        self,
        name,
        kind,
        low=None,
        high=None,
        default=None,
        step=None,
        options=None,
        advanced=False,
        note="",
        search=True,
    ):
        self.name = name
        self.kind = kind
        self.low = low
        self.high = high
        self.default = default
        self.step = step
        self.options = options or ()
        self.advanced = advanced
        self.note = note
        self.search = search

    def parse(self, text):
        """The value from a form field, clamped to the range; the default if
        unusable."""
        if text is None or text == "":
            return self.default
        if self.kind == "choice":
            return text if text in self.options else self.default
        try:
            value = float(text)
        except ValueError:
            return self.default
        if math.isnan(value):
            return self.default
        value = min(max(value, self.low), self.high)
        if self.kind == "int":
            return int(round(value))
        return value

    def sample(self, rng):
        if self.kind == "choice":
            return self.options[rng.integers(len(self.options))]
        if self.kind == "log":
            return float(10 ** rng.uniform(math.log10(self.low), math.log10(self.high)))
        if self.kind == "int":
            return int(rng.integers(self.low, self.high + 1))
        return float(rng.uniform(self.low, self.high))

    def slider(self, value):
        """(min, max, step, position) of the page's range input; log sliders move in
        log10."""
        if self.kind == "log":
            return (
                round(math.log10(self.low), 3),
                round(math.log10(self.high), 3),
                0.01,
                round(math.log10(value), 3),
            )
        return (self.low, self.high, self.step or 1, value)


MODELS = {
    "elastic_net": {
        "label": "Elastic Net",
        "about": "Linear fit with an L1 + L2 penalty. l1_ratio 0 = Ridge, 1 = Lasso.",
        "budget": 60,
        "params": (
            Param("alpha", "log", 1e-4, 10.0, 0.1, note="penalty strength"),
            Param(
                "l1_ratio", "float", 0.0, 1.0, 0.5, step=0.05, note="0 Ridge, 1 Lasso"
            ),
            Param("max_iter", "int", 1000, 50000, 10000, step=1000, advanced=True),
        ),
    },
    "random_forest": {
        "label": "Random forest",
        "about": "Averages many deep trees, each grown on a bootstrap sample.",
        "budget": 8,
        "params": (
            Param("max_depth", "int", 0, 20, 0, note="0 = no limit"),
            Param("min_samples_leaf", "int", 1, 20, 2),
            Param(
                "n_estimators",
                "int",
                50,
                500,
                200,
                step=50,
                search=False,
                note="auto-tune keeps this fixed",
            ),
            Param(
                "max_features",
                "choice",
                default="1.0",
                options=("1.0", "sqrt", "0.5"),
                advanced=True,
            ),
            Param(
                "bootstrap",
                "choice",
                default="true",
                options=("true", "false"),
                advanced=True,
            ),
        ),
    },
    "gradient_boosting": {
        "label": "Gradient boosting",
        "about": "Adds shallow trees one at a time, each fixing the last one's errors.",
        "budget": 10,
        "params": (
            Param("learning_rate", "log", 1e-3, 1.0, 0.05),
            Param("n_estimators", "int", 50, 500, 200, step=50),
            Param("max_depth", "int", 1, 8, 3),
            Param("subsample", "float", 0.5, 1.0, 0.8, step=0.05),
            Param("min_samples_leaf", "int", 1, 20, 2, advanced=True),
            Param(
                "max_features",
                "choice",
                default="1.0",
                options=("1.0", "sqrt", "0.5"),
                advanced=True,
            ),
            Param(
                "loss",
                "choice",
                default="squared_error",
                options=("squared_error", "absolute_error", "huber"),
                advanced=True,
            ),
        ),
    },
    "svr": {
        "label": "SVR",
        "about": "Fits a smooth curve and ignores errors smaller than epsilon.",
        "budget": 60,
        "params": (
            Param("C", "log", 1e-2, 1e3, 1.0),
            Param("gamma", "log", 1e-4, 10.0, 0.1),
            Param("epsilon", "log", 1e-3, 1.0, 0.05),
            Param(
                "kernel",
                "choice",
                default="rbf",
                options=("rbf", "linear", "poly"),
                advanced=True,
            ),
        ),
    },
    "knn": {
        "label": "k-NN",
        "about": "Predicts the average of the k most similar rows.",
        "budget": 60,
        "params": (
            Param("n_neighbors", "int", 1, 30, 5),
            Param(
                "weights", "choice", default="distance", options=("uniform", "distance")
            ),
            Param(
                "p",
                "choice",
                default="2",
                options=("1", "2"),
                advanced=True,
                note="1 Manhattan, 2 Euclidean",
            ),
        ),
    },
    "gaussian_process": {
        "label": "Gaussian process",
        "about": (
            "A distribution over smooth functions: a prediction and its "
            "uncertainty. Length scales are fitted by maximum likelihood."
        ),
        "budget": 12,
        "params": (
            Param(
                "kernel",
                "choice",
                default="rbf",
                options=("rbf", "matern15", "matern25"),
            ),
            Param("noise", "log", 1e-4, 1.0, 0.1, note="noise floor"),
            Param("n_restarts", "int", 0, 5, 1, advanced=True),
        ),
    },
}


def model_spec(key):
    if key not in MODELS:
        raise HubError("Choose a model from the list.")
    return MODELS[key]


def read_params(key, values):
    """{name: value} for a model from the form's hp_ values (defaults where missing)."""
    return {p.name: p.parse(values.get(p.name)) for p in model_spec(key)["params"]}


def fraction_or_word(text):
    try:
        return float(text)
    except ValueError:
        return text


def make_estimator(key, params, n_features=1, n_train=None):
    """The Pipeline for a model with the given hyperparameters."""
    from sklearn.ensemble import GradientBoostingRegressor, RandomForestRegressor
    from sklearn.gaussian_process import GaussianProcessRegressor
    from sklearn.gaussian_process.kernels import RBF, ConstantKernel, Matern
    from sklearn.linear_model import ElasticNet
    from sklearn.neighbors import KNeighborsRegressor
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler
    from sklearn.svm import SVR

    p = params
    if key == "elastic_net":
        model = ElasticNet(
            alpha=p["alpha"],
            l1_ratio=p["l1_ratio"],
            max_iter=p["max_iter"],
            random_state=SEED,
        )
    elif key == "random_forest":
        model = RandomForestRegressor(
            n_estimators=p["n_estimators"],
            max_depth=p["max_depth"] or None,
            min_samples_leaf=p["min_samples_leaf"],
            max_features=fraction_or_word(p["max_features"]),
            bootstrap=p["bootstrap"] == "true",
            random_state=SEED,
        )
    elif key == "gradient_boosting":
        model = GradientBoostingRegressor(
            learning_rate=p["learning_rate"],
            n_estimators=p["n_estimators"],
            max_depth=p["max_depth"],
            subsample=p["subsample"],
            min_samples_leaf=p["min_samples_leaf"],
            max_features=fraction_or_word(p["max_features"]),
            loss=p["loss"],
            random_state=SEED,
        )
    elif key == "svr":
        model = SVR(
            C=p["C"], gamma=p["gamma"], epsilon=p["epsilon"], kernel=p["kernel"]
        )
    elif key == "knn":
        k = p["n_neighbors"]
        if n_train:
            k = max(1, min(k, n_train - 1))
        model = KNeighborsRegressor(n_neighbors=k, weights=p["weights"], p=int(p["p"]))
    else:
        scales = np.ones(n_features)
        if p["kernel"] == "rbf":
            base = RBF(length_scale=scales, length_scale_bounds=LENGTH_BOUNDS)
        else:
            base = Matern(
                length_scale=scales,
                length_scale_bounds=LENGTH_BOUNDS,
                nu=1.5 if p["kernel"] == "matern15" else 2.5,
            )
        model = GaussianProcessRegressor(
            kernel=ConstantKernel() * base,
            alpha=p["noise"],
            normalize_y=True,
            n_restarts_optimizer=p["n_restarts"],
            random_state=SEED,
        )
    return make_pipeline(StandardScaler(), model)


# --- Data
# ------------------------------------------------------------------------------


def model_data(table, target, inputs, target_values, input_values):
    """(X, y, groups, row ids) for the rows with the target and every input.
    target_values and input_values are Series already transformed."""
    if not inputs:
        raise HubError("Tick at least one input.")
    frame = input_values.copy()
    frame["__y"] = target_values
    frame["__group"] = table["group_id"].astype(str)
    frame["__row"] = table["row_id"].astype(str)
    frame = frame.dropna()
    if len(frame) < MIN_ROWS:
        raise HubError(
            f"Need at least {MIN_ROWS} rows with the target and every input; found "
            f"{len(frame)}. Untick sparse inputs or widen the filters."
        )
    groups = frame["__group"].to_numpy()
    if len(set(groups)) < MIN_GROUPS:
        raise HubError(
            f"Need rows from at least {MIN_GROUPS} groups (coatings or mix batches) "
            "for grouped cross-validation."
        )
    X = frame[inputs].to_numpy(dtype=float)
    y = frame["__y"].to_numpy(dtype=float)
    return X, y, groups, frame["__row"].tolist()


def outer_folds(groups):
    from sklearn.model_selection import GroupKFold

    k = min(MAX_FOLDS, len(set(groups)))
    return GroupKFold(n_splits=k), k


# --- Scoring
# ---------------------------------------------------------------------------


def r2(y, predicted):
    total = float(np.sum((y - np.mean(y)) ** 2))
    if total == 0:
        return None
    return 1 - float(np.sum((y - predicted) ** 2)) / total


def baseline(y, groups):
    """Fold MAEs and out-of-fold predictions of guessing the training mean."""
    folds, _ = outer_folds(groups)
    predicted = np.zeros_like(y)
    maes = []
    for train, test in folds.split(y, y, groups):
        predicted[test] = y[train].mean()
        maes.append(float(np.mean(np.abs(y[test] - predicted[test]))))
    return maes, predicted


def summary(y, predicted, maes, base_maes, base_predicted):
    return {
        "mae": float(np.mean(maes)),
        "mae_sd": float(np.std(maes)),
        "fold_mae": [round(m, 6) for m in maes],
        "r2": r2(y, predicted),
        "baseline_mae": float(np.mean(base_maes)),
        "baseline_mae_sd": float(np.std(base_maes)),
        "baseline_r2": r2(y, base_predicted),
    }


def random_candidates(key, n_rows):
    """Up to the model's budget of distinct random settings (seeded), defaults first."""
    spec = model_spec(key)
    rng = np.random.default_rng(SEED)
    tuned = [p for p in spec["params"] if not p.advanced and p.search]
    candidates = [{p.name: p.default for p in spec["params"]}]
    seen = {tuple(sorted(candidates[0].items()))}
    for _ in range(spec["budget"] * 5):
        if len(candidates) >= spec["budget"]:
            break
        candidate = {p.name: p.default for p in spec["params"]}
        for p in tuned:
            candidate[p.name] = p.sample(rng)
        if key == "knn":
            candidate["n_neighbors"] = min(
                candidate["n_neighbors"], max(1, n_rows // 2)
            )
        token = tuple(sorted(candidate.items()))
        if token not in seen:
            seen.add(token)
            candidates.append(candidate)
    return candidates


def cv_mae(key, params, X, y, groups, folds):
    """Mean MAE of one setting over grouped folds of (X, y)."""
    errors = []
    for train, test in folds.split(X, y, groups):
        model = make_estimator(key, params, X.shape[1], len(train))
        model.fit(X[train], y[train])
        errors.append(float(np.mean(np.abs(y[test] - model.predict(X[test])))))
    return float(np.mean(errors))


def search(key, X, y, groups):
    """(best params, best inner MAE) by random search with grouped inner CV."""
    from sklearn.model_selection import GroupKFold

    k = min(INNER_FOLDS, len(set(groups)))
    if k < 2:
        return {p.name: p.default for p in model_spec(key)["params"]}, None
    folds = GroupKFold(n_splits=k)
    best, best_mae = None, None
    for candidate in random_candidates(key, len(y)):
        try:
            mae = cv_mae(key, candidate, X, y, groups, folds)
        except ValueError:
            continue
        if best_mae is None or mae < best_mae:
            best, best_mae = candidate, mae
    if best is None:
        raise HubError("No setting could be fitted to these rows.")
    return best, best_mae


def quiet(function):
    """Run a fitting function without scikit-learn's convergence warnings, which the
    page cannot show."""

    def wrapper(*args):
        from sklearn.exceptions import ConvergenceWarning

        with warnings.catch_warnings():
            warnings.simplefilter("ignore", ConvergenceWarning)
            return function(*args)

    return wrapper


@quiet
def autotune(key, X, y, groups):
    """Nested grouped CV: each outer fold searches on its own training rows and scores
    on its test rows (the honest score). Then one search on all rows fills the
    sliders."""
    folds, k = outer_folds(groups)
    predicted = np.zeros_like(y)
    maes = []
    for train, test in folds.split(X, y, groups):
        params, _ = search(key, X[train], y[train], groups[train])
        model = make_estimator(key, params, X.shape[1], len(train))
        model.fit(X[train], y[train])
        predicted[test] = model.predict(X[test])
        maes.append(float(np.mean(np.abs(y[test] - predicted[test]))))
    best, inner_mae = search(key, X, y, groups)
    base_maes, base_predicted = baseline(y, groups)
    result = summary(y, predicted, maes, base_maes, base_predicted)
    result.update(
        {"params": best, "inner_mae": inner_mae, "folds": k, "predicted": predicted}
    )
    inner = make_estimator(key, best, X.shape[1], len(y))
    inner_predicted = np.zeros_like(y)
    for train, test in outer_folds(groups)[0].split(X, y, groups):
        inner.fit(X[train], y[train])
        inner_predicted[test] = inner.predict(X[test])
    result["inner_r2"] = r2(y, inner_predicted)
    return result


@quiet
def train(key, params, X, y, groups, inputs):
    """Grouped CV score of one fixed setting, with permutation importance on the test
    folds and validation and learning curves."""
    from sklearn.inspection import permutation_importance

    folds, k = outer_folds(groups)
    predicted = np.zeros_like(y)
    maes = []
    importance = np.zeros(X.shape[1])
    for train_rows, test in folds.split(X, y, groups):
        model = make_estimator(key, params, X.shape[1], len(train_rows))
        model.fit(X[train_rows], y[train_rows])
        predicted[test] = model.predict(X[test])
        maes.append(float(np.mean(np.abs(y[test] - predicted[test]))))
        if len(test) > 1:
            scores = permutation_importance(
                model,
                X[test],
                y[test],
                n_repeats=5,
                random_state=SEED,
                scoring="neg_mean_absolute_error",
            )
            importance += scores.importances_mean
    base_maes, base_predicted = baseline(y, groups)
    result = summary(y, predicted, maes, base_maes, base_predicted)
    result.update({"params": params, "folds": k, "predicted": predicted})
    ranked = sorted(zip(inputs, importance / k, strict=True), key=lambda pair: -pair[1])
    result["importance"] = [
        {"feature": f, "value": round(float(v), 6)} for f, v in ranked
    ]
    result["validation_curve"] = validation_curve(key, params, X, y, groups)
    result["learning_curve"] = learning_curve(key, params, X, y, groups)
    return result


def validation_curve(key, params, X, y, groups):
    """Train and test MAE over the model's first slider, other settings fixed."""
    first = next(p for p in model_spec(key)["params"] if p.kind != "choice")
    if first.kind == "log":
        values = list(np.logspace(math.log10(first.low), math.log10(first.high), 5))
    else:
        values = list(np.linspace(first.low, first.high, 5))
    if first.kind == "int":
        values = sorted({int(round(v)) for v in values})
    folds, _ = outer_folds(groups)
    points = []
    for value in values:
        setting = dict(params)
        setting[first.name] = value
        train_err, test_err = [], []
        for train_rows, test in folds.split(X, y, groups):
            model = make_estimator(key, setting, X.shape[1], len(train_rows))
            model.fit(X[train_rows], y[train_rows])
            train_err.append(
                float(np.mean(np.abs(y[train_rows] - model.predict(X[train_rows]))))
            )
            test_err.append(float(np.mean(np.abs(y[test] - model.predict(X[test])))))
        points.append(
            {
                "value": float(value),
                "train": float(np.mean(train_err)),
                "test": float(np.mean(test_err)),
            }
        )
    return {"param": first.name, "log": first.kind == "log", "points": points}


def learning_curve(key, params, X, y, groups):
    """Train and test MAE as the training share of each fold grows."""
    folds, _ = outer_folds(groups)
    rng = np.random.default_rng(SEED)
    points = []
    for share in (0.4, 0.6, 0.8, 1.0):
        train_err, test_err, sizes = [], [], []
        for train_rows, test in folds.split(X, y, groups):
            size = max(3, int(round(share * len(train_rows))))
            subset = rng.permutation(train_rows)[:size]
            model = make_estimator(key, params, X.shape[1], len(subset))
            model.fit(X[subset], y[subset])
            train_err.append(
                float(np.mean(np.abs(y[subset] - model.predict(X[subset]))))
            )
            test_err.append(float(np.mean(np.abs(y[test] - model.predict(X[test])))))
            sizes.append(size)
        points.append(
            {
                "size": int(np.mean(sizes)),
                "train": float(np.mean(train_err)),
                "test": float(np.mean(test_err)),
            }
        )
    return {"points": points}


# --- Registry
# --------------------------------------------------------------------------


def clean(value):
    if isinstance(value, (np.floating, float)):
        return None if math.isnan(value) else float(value)
    if isinstance(value, np.integer):
        return int(value)
    return value


def log_run(
    key, result, experiment, target, inputs, n_groups, group_word, mode, y, config=None
):
    """Save a run to tbl_model_runs and return its run_id."""
    spec = model_spec(key)
    split = (
        f"Nested grouped {result['folds']}-fold CV (by {group_word})"
        if mode == "autotune"
        else f"Grouped {result['folds']}-fold CV (by {group_word})"
    )
    shared = {
        "data_type": DATA_TYPE,
        "model": spec["label"],
        "target": target,
        "unit": None,
        "split_method": split,
        "features": list(inputs),
        "n_groups": n_groups,
        "n_train": None,
        "n_test": len(y),
        "metric_name": "MAE",
        "metric": result["mae"],
        "baseline_metric": result["baseline_mae"],
        "r2": clean(result["r2"]),
        "baseline_r2": clean(result["baseline_r2"]),
        "importance": result.get("importance") or [],
        "scatter": {
            "actual": [round(float(v), 6) for v in y],
            "predicted": [round(float(v), 6) for v in result["predicted"]],
        },
        "metrics": {
            "mae_sd": result["mae_sd"],
            "fold_mae": result["fold_mae"],
            "baseline_mae_sd": result["baseline_mae_sd"],
            "inner_mae": clean(result.get("inner_mae")),
            "inner_r2": clean(result.get("inner_r2")),
        },
        "note": "Every row is predicted by a model that never saw its group.",
    }
    params = {
        "model_key": key,
        "mode": mode,
        "experiment": experiment,
        "seed": SEED,
        "hyperparameters": {k: clean(v) for k, v in result["params"].items()},
        "config": config,
    }
    return record_run(shared, params=params, data_source="ml_hub")


def comparison(experiment):
    """The newest run of each model in this experiment, lowest MAE first, plus the
    baseline."""
    rows, baseline_row = [], None
    for run in list_runs(DATA_TYPE, latest_only=False):
        params = run["params"] or {}
        if params.get("experiment") != experiment:
            continue
        key = params.get("model_key")
        if key not in MODELS or any(r["key"] == key for r in rows):
            continue
        metrics = run["metrics"] or {}
        rows.append(
            {
                "key": key,
                "label": MODELS[key]["label"],
                "run_id": run["run_id"],
                "mae": run["metric"],
                "mae_sd": metrics.get("mae_sd") or 0.0,
                "r2": run["r2"],
                "mode": params.get("mode"),
                "hyperparameters": params.get("hyperparameters") or {},
            }
        )
        if baseline_row is None and run["baseline_metric"] is not None:
            baseline_row = {
                "mae": run["baseline_metric"],
                "mae_sd": metrics.get("baseline_mae_sd") or 0.0,
                "r2": run["baseline_r2"],
            }
    rows.sort(key=lambda r: r["mae"] if r["mae"] is not None else math.inf)
    return rows, baseline_row


@quiet
def predict(key, params, X, y, groups, X_new):
    """Refit one setting on every row and predict X_new. The typical error is the
    grouped-CV MAE of the same setting; the GP also gives its own standard deviation."""
    folds, _ = outer_folds(groups)
    maes = []
    for train_rows, test in folds.split(X, y, groups):
        model = make_estimator(key, params, X.shape[1], len(train_rows))
        model.fit(X[train_rows], y[train_rows])
        maes.append(float(np.mean(np.abs(y[test] - model.predict(X[test])))))
    model = make_estimator(key, params, X.shape[1], len(y))
    model.fit(X, y)
    result = {"mae": float(np.mean(maes)), "n_train": len(y), "std": None}
    if len(X_new) == 0:
        result["predicted"] = []
        return result
    if key == "gaussian_process":
        scaler, gp = model.steps[0][1], model.steps[1][1]
        mean, std = gp.predict(scaler.transform(X_new), return_std=True)
        result["predicted"] = [float(v) for v in mean]
        result["std"] = [float(v) for v in std]
    else:
        result["predicted"] = [float(v) for v in model.predict(X_new)]
    return result


def timed(function, *args):
    start = time.perf_counter()
    result = function(*args)
    return result, round(time.perf_counter() - start, 1)
