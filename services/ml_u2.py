"""Model U2: wet to dry prediction. No web code.

Question: does drying add non-uniformity, i.e. how well does the wet gauge reading
predict the dry gauge reading at the same piece of web?

Row: one web position (xPosition) seen by both the wet and the dry scan of one
coating. The web can stand still for several traverses, so the traverses at a
position are averaged. Target: the dry traverse average. Features: the wet traverse
average, and the wet profile summary (cross-web spread, edge-to-centre difference).

Folds are grouped by coating. With a single coating that is impossible, so the
rows are cut into contiguous blocks along the web with a gap between train and
test; that is weaker than grouping by coating (neighbours still resemble each other).
"""

import numpy as np
import pandas as pd

from core.db import get_connection
from services.mesys import (
    EDGE_BAND_MM,
    EDGE_TRIM_MM,
    find_coated_rows,
    pair_by_x_position,
)
from services.mixing_model import ModelError

MIN_COATINGS = 4
MIN_BLOCK_ROWS = 15
N_BLOCKS = 5
GAP_ROWS = 2  # rows dropped from training either side of a test block
POSITION_TOLERANCE = 0.02  # metres of web
MAX_SCATTER_POINTS = 800
MIN_ROWS_PER_COATING = 5

BASIC = ("wet_avg",)
PROFILE = ("wet_avg", "wet_cd_cv", "wet_edge_centre")
LABELS = {
    "wet_avg": "Wet average",
    "wet_cd_cv": "Wet cross-web spread",
    "wet_edge_centre": "Wet edge minus centre",
}
ROW_MODES = ("summary", "coated")

# --- Reading the scans -----------------------------------------------------------


def profile_summary(profile_values, scan):
    """(cross-web CV %, edge-to-centre %) of one traverse's profile, net of the foil
    level, over the coating with its edges trimmed. None for a part that cannot be
    worked out. scan: the numbers saved on tbl_coating_scan.
    """
    values = np.array([np.nan if v is None else v for v in profile_values], dtype=float)
    cd_mm = scan["cd_start_mm"] + scan["cd_step_mm"] * np.arange(values.size)
    inside = (cd_mm >= scan["coated_start_mm"] + EDGE_TRIM_MM) & (
        cd_mm <= scan["coated_end_mm"] - EDGE_TRIM_MM
    )
    net = values[inside] - scan["foil_level"]
    cd = cd_mm[inside]
    net_ok = net[~np.isnan(net)]
    if net_ok.size < 8 or not net_ok.mean() > 0:
        return None, None
    cv = 100.0 * float(net_ok.std() / net_ok.mean())
    low = cd[0] + EDGE_BAND_MM
    high = cd[-1] - EDGE_BAND_MM
    edge = np.isfinite(net) & ((cd < low) | (cd > high))
    middle = np.isfinite(net) & (cd >= low) & (cd <= high)
    if not edge.any() or not middle.any() or not net[middle].mean() > 0:
        return cv, None
    diff = 100.0 * float((net[edge].mean() - net[middle].mean()) / net[middle].mean())
    return cv, diff


def read_scan(cur, scan_id, mode):
    """The usable traverses of one scan: dicts with x, average and profile summary.
    mode "summary": coated and not start-up (the parser's in_summary flag).
    mode "coated": coated only, whatever the start-up flag says.
    """
    cur.execute(
        "SELECT cd_start_mm, cd_step_mm, coated_start_mm, coated_end_mm, foil_level "
        "FROM tbl_coating_scan WHERE scan_id = %s",
        (scan_id,),
    )
    found = cur.fetchone()
    scan = {}
    names = ("cd_start_mm", "cd_step_mm", "coated_start_mm", "coated_end_mm")
    for name, value in zip(names, found, strict=False):
        scan[name] = None if value is None else float(value)
    scan["foil_level"] = float(found[4] or 0.0)
    cur.execute(
        "SELECT x_position, average, lane_averages, in_summary, profile "
        "FROM tbl_coating_scan_traverse WHERE scan_id = %s ORDER BY traverse_no",
        (scan_id,),
    )
    rows = cur.fetchall()
    control = []
    for r in rows:
        lanes = r[2] or []
        value = lanes[0] if lanes and lanes[0] is not None else r[1]
        control.append(None if value is None else float(value))
    coated = find_coated_rows(control)
    out = []
    for r, value, is_coated in zip(rows, control, coated, strict=True):
        keep = r[3] if mode == "summary" else is_coated
        if not keep or r[0] is None or value is None:
            continue
        cd_cv, edge = None, None
        if scan["coated_start_mm"] is not None:
            cd_cv, edge = profile_summary(r[4], scan)
        out.append(
            {"x": float(r[0]), "avg": value, "cd_cv": cd_cv, "edge_centre": edge}
        )
    return out


def load_coating(coating_id, mode="summary", conn=None):
    """(wet traverses, dry traverses) of a coating's newest wet and dry scans, or
    None if either is missing. Read only.
    """
    if mode not in ROW_MODES:
        raise ModelError(f"mode must be one of {ROW_MODES}.")
    own = conn is None
    if own:
        conn = get_connection(read_only=True)
    cur = conn.cursor()
    try:
        scans = {}
        for gauge in ("wet", "dry"):
            cur.execute(
                "SELECT scan_id FROM tbl_coating_scan WHERE coating_id = %s "
                "AND gauge = %s ORDER BY scan_id DESC LIMIT 1",
                (coating_id, gauge),
            )
            row = cur.fetchone()
            if row is None:
                return None
            scans[gauge] = row[0]
        return (
            read_scan(cur, scans["wet"], mode),
            read_scan(cur, scans["dry"], mode),
        )
    finally:
        cur.close()
        if own:
            conn.close()


def load_solids(coating_ids, conn=None):
    """{coating_id: solids fraction} for the coatings that have one."""
    own = conn is None
    if own:
        conn = get_connection(read_only=True)
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT coating_id, solids_fraction FROM v_coating_features "
            "WHERE coating_id = ANY(%s) AND solids_fraction IS NOT NULL",
            (list(coating_ids),),
        )
        return {r[0]: float(r[1]) for r in cur.fetchall()}
    finally:
        cur.close()
        if own:
            conn.close()


# --- The table -------------------------------------------------------------------


def mean_of(items, key):
    """Mean of the non-None values of key, or NaN."""
    found = [i[key] for i in items if i[key] is not None]
    if not found:
        return float("nan")
    return float(np.mean(found))


def build_table(coatings, tolerance=POSITION_TOLERANCE):
    """One row per matched web position. coatings: (coating_id, wet traverses, dry
    traverses) tuples as from load_coating(). Columns: coating, x, wet_avg, dry_avg,
    wet_cd_cv, wet_edge_centre, n_wet, n_dry.
    """
    rows = []
    for coating_id, wet, dry in coatings:
        pairs = pair_by_x_position(
            [t["x"] for t in wet], [t["x"] for t in dry], tolerance
        )
        for wet_index, dry_index in pairs:
            wet_here = [wet[i] for i in wet_index]
            dry_here = [dry[j] for j in dry_index]
            rows.append(
                {
                    "coating": coating_id,
                    "x": mean_of(wet_here, "x"),
                    "wet_avg": mean_of(wet_here, "avg"),
                    "dry_avg": mean_of(dry_here, "avg"),
                    "wet_cd_cv": mean_of(wet_here, "cd_cv"),
                    "wet_edge_centre": mean_of(wet_here, "edge_centre"),
                    "n_wet": len(wet_here),
                    "n_dry": len(dry_here),
                }
            )
    columns = [
        "coating",
        "x",
        "wet_avg",
        "dry_avg",
        "wet_cd_cv",
        "wet_edge_centre",
        "n_wet",
        "n_dry",
    ]
    return pd.DataFrame(rows, columns=columns)


# --- Folds -----------------------------------------------------------------------


def grouped_splits(table):
    """Leave-one-coating-out (train, test) index pairs; a coating is never in both."""
    from sklearn.model_selection import LeaveOneGroupOut

    groups = table["coating"].to_numpy()
    X = np.zeros((len(table), 1))
    return list(LeaveOneGroupOut().split(X, groups=groups))


def blocked_splits(n_rows, block_count=N_BLOCKS, gap=GAP_ROWS):
    """(train, test) index pairs for rows already in web order: each test block is
    contiguous and the rows within `gap` of it are left out of training.
    """
    edges = np.linspace(0, n_rows, block_count + 1).astype(int)
    splits = []
    for b in range(block_count):
        test = np.arange(edges[b], edges[b + 1])
        near = np.arange(max(edges[b] - gap, 0), min(edges[b + 1] + gap, n_rows))
        train = np.setdiff1d(np.arange(n_rows), near)
        splits.append((train, test))
    return splits


# --- Models ----------------------------------------------------------------------


def make_linear():
    from sklearn.linear_model import LinearRegression
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    return make_pipeline(StandardScaler(), LinearRegression())


def make_boosting():
    from sklearn.ensemble import GradientBoostingRegressor

    return GradientBoostingRegressor(
        n_estimators=100, max_depth=2, learning_rate=0.05, subsample=0.8, random_state=0
    )


def predict_held_out(make, X, y, splits):
    """Out-of-fold predictions: every row is predicted by a model that never saw it."""
    predicted = np.full(len(y), np.nan)
    for train, test in splits:
        model = make()
        model.fit(X[train], y[train])
        predicted[test] = model.predict(X[test])
    return predicted


def score_of(y, predicted):
    from sklearn.metrics import mean_absolute_error, r2_score

    return float(mean_absolute_error(y, predicted)), float(r2_score(y, predicted))


def score_splits(table, splits, split_method, n_groups):
    """Score the candidates on the given folds and return the shared-shape result.
    Linear on the wet average, linear with the wet profile summary, and boosting
    (kept only if it beats the better linear model on held-out MAE).
    """
    from sklearn.dummy import DummyRegressor
    from sklearn.inspection import permutation_importance

    data = table.dropna(subset=[*PROFILE, "dry_avg"])
    if len(data) != len(table):
        raise ModelError("The table has blank values; drop them before scoring.")
    y = table["dry_avg"].to_numpy()
    candidates = {
        "Linear (wet average)": (make_linear, BASIC),
        "Linear (wet average and profile)": (make_linear, PROFILE),
        "Gradient boosting (profile)": (make_boosting, PROFILE),
    }
    scores = {}
    predictions = {}
    for name, (make, features) in candidates.items():
        X = table[list(features)].to_numpy()
        predicted = predict_held_out(make, X, y, splits)
        predictions[name] = predicted
        scores[name] = score_of(y, predicted)
    base = predict_held_out(DummyRegressor, np.zeros((len(y), 1)), y, splits)
    base_mae, base_r2 = score_of(y, base)

    names = list(candidates)
    best = min(names[:2], key=lambda n: scores[n][0])
    if scores[names[2]][0] < scores[best][0]:
        best = names[2]
    make, features = candidates[best]
    X = table[list(features)].to_numpy()
    final = make().fit(X, y)
    importance = permutation_importance(final, X, y, n_repeats=5, random_state=0)
    ranked = sorted(
        zip(features, importance.importances_mean, strict=True), key=lambda i: i[1]
    )
    pick = np.linspace(0, len(y) - 1, min(len(y), MAX_SCATTER_POINTS)).astype(int)
    mae, r2 = scores[best]
    train_sizes = [len(train) for train, _ in splits]
    return {
        "data_type": "mesys",
        "model": best,
        "target": "Dry traverse average",
        "unit": "gauge units",
        "split_method": split_method,
        "features": list(features),
        "n_groups": n_groups,
        "n_train": int(np.mean(train_sizes)),
        "n_test": int(len(y)),
        "metric_name": "MAE (gauge units)",
        "metric": mae,
        "baseline_metric": base_mae,
        "r2": r2,
        "baseline_r2": base_r2,
        "importance": [
            {"feature": LABELS[name], "value": round(float(value), 4)}
            for name, value in ranked
        ],
        "scatter": {
            "actual": y[pick].round(3).tolist(),
            "predicted": predictions[best][pick].round(3).tolist(),
        },
        "metrics": {
            "folds": len(splits),
            "candidates": {
                name: {"mae": round(s[0], 4), "r2": round(s[1], 4)}
                for name, s in scores.items()
            },
        },
        "note": "Each fold is predicted by a model that never saw it; "
        "the baseline guesses the training mean.",
    }


def train_and_score(table):
    """Score a table of matched positions. Several coatings: leave one coating out.
    One coating: blocked folds along the web (weaker, see the module notes).
    """
    if table.empty:
        raise ModelError("No matched wet and dry positions to train on.")
    coatings = table["coating"].nunique()
    if coatings >= MIN_COATINGS:
        table = table.dropna(subset=[*PROFILE, "dry_avg"]).reset_index(drop=True)
        if table["coating"].nunique() < MIN_COATINGS:
            raise ModelError(f"Need at least {MIN_COATINGS} coatings with full rows.")
        splits = grouped_splits(table)
        return score_splits(table, splits, "Leave one coating out", coatings)
    if coatings > 1:
        raise ModelError(
            f"Need at least {MIN_COATINGS} coatings for grouped folds, or exactly one "
            f"for blocked folds; found {coatings}."
        )
    table = table.dropna(subset=[*PROFILE, "dry_avg"]).sort_values("x")
    table = table.reset_index(drop=True)
    if len(table) < MIN_BLOCK_ROWS:
        raise ModelError(
            f"Need at least {MIN_BLOCK_ROWS} matched positions; found {len(table)}."
        )
    splits = blocked_splits(len(table))
    method = f"Blocked folds along the web (gap {GAP_ROWS} rows), one coating"
    return score_splits(table, splits, method, 1)


# --- Does drying add non-uniformity? -----------------------------------------------


def coating_spreads(part):
    """Spread numbers for one coating's rows, as percentages of the mean level:
    wet spread, dry spread, and the dry spread left after the wet-explained part.
    """
    wet = part["wet_avg"].to_numpy()
    dry = part["dry_avg"].to_numpy()
    slope, intercept = np.polyfit(wet, dry, 1)
    residual = dry - (slope * wet + intercept)
    return {
        "ratio": float(dry.mean() / wet.mean()),
        "slope": float(slope),
        "wet_spread_pct": float(100.0 * wet.std() / wet.mean()),
        "dry_spread_pct": float(100.0 * dry.std() / dry.mean()),
        "residual_spread_pct": float(100.0 * residual.std() / dry.mean()),
    }


def drying_summary(table):
    """Per coating (with enough rows) and overall: does the dry reading carry spread
    that the wet reading does not explain? Overall = the median over coatings.
    """
    per_coating = {}
    for coating_id, part in table.dropna(subset=["wet_avg", "dry_avg"]).groupby(
        "coating"
    ):
        if len(part) >= MIN_ROWS_PER_COATING and part["wet_avg"].std() > 0:
            per_coating[coating_id] = coating_spreads(part)
    if not per_coating:
        raise ModelError("No coating has enough matched positions.")
    frame = pd.DataFrame(per_coating).T
    median = frame.median()
    return {
        "per_coating": per_coating,
        "median_wet_spread_pct": float(median["wet_spread_pct"]),
        "median_dry_spread_pct": float(median["dry_spread_pct"]),
        "median_residual_spread_pct": float(median["residual_spread_pct"]),
        "share_dry_spread_above_wet": float(
            (frame["dry_spread_pct"] > frame["wet_spread_pct"]).mean()
        ),
    }


def ratio_vs_solids(per_coating, solids):
    """Planted effect 3: the dry/wet ratio of each coating against its solids
    fraction. Returns n, Pearson r, and the fitted ratio = a * solids + b.
    """
    ids = [c for c in per_coating if c in solids]
    if len(ids) < MIN_COATINGS:
        raise ModelError(
            f"Need at least {MIN_COATINGS} coatings with a solids fraction."
        )
    ratio = np.array([per_coating[c]["ratio"] for c in ids])
    fraction = np.array([solids[c] for c in ids])
    a, b = np.polyfit(fraction, ratio, 1)
    return {
        "n": len(ids),
        "r": float(np.corrcoef(fraction, ratio)[0, 1]),
        "slope": float(a),
        "intercept": float(b),
        "solids": fraction.tolist(),
        "ratio": ratio.tolist(),
    }


def within_coating_scores(table):
    """Blocked folds inside each coating (its own ratio is learned from its other
    blocks): the median held-out MAE of the linear model and of the baseline, and
    the median R2 of the linear model. Shows what wet can say once the coating's
    ratio is known; weaker than grouping by coating for the reasons in the notes.
    """
    from sklearn.dummy import DummyRegressor

    maes = []
    base_maes = []
    r2s = []
    for _, part in table.dropna(subset=["wet_avg", "dry_avg"]).groupby("coating"):
        part = part.sort_values("x")
        if len(part) < MIN_BLOCK_ROWS:
            continue
        X = part[["wet_avg"]].to_numpy()
        y = part["dry_avg"].to_numpy()
        splits = blocked_splits(len(part))
        mae, r2 = score_of(y, predict_held_out(make_linear, X, y, splits))
        base = predict_held_out(DummyRegressor, X, y, splits)
        maes.append(mae)
        base_maes.append(score_of(y, base)[0])
        r2s.append(r2)
    if not maes:
        raise ModelError("No coating has enough matched positions.")
    return {
        "coatings": len(maes),
        "median_mae": float(np.median(maes)),
        "median_baseline_mae": float(np.median(base_maes)),
        "median_r2": float(np.median(r2s)),
    }
