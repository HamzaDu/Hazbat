"""Model U1: uniformity metrics and scan anomaly detection (docs/ml-investigation).

Question: where in a coating scan do traverses depart from the rest, and where across
the web do the defects sit? A row is one traverse of one scan; the group is the coating.

Two detectors, neither needs labels:
  a) Isolation Forest on the profile shape (the net profile divided by its own mean,
     coated region only, start-up and uncoated traverses left out).
       within scan: fitted on that scan's own traverses (finds traverses that depart
       from their own scan).
       pooled: for each coating, fitted on the traverses of the OTHER coatings with the
       same gauge (finds scans whose shape departs from the rest of the world). The
       held-out coating is never in the fit, so there is no leakage.
  b) Control chart: the lane average against the file's own intervention and alarm
     limits (tbl_coating_scan_lane).

A third detector, added later and kept apart from the two above (nothing in
analyse_scans() changes): c) Isolation Forest on a few engineered numbers per scan, see
feature_forest_scores().

No web code and no database: scans arrive as dicts (see load_scans for the database
read, which only selects).
"""

import logging

import numpy as np

EDGE_MM = 15.0  # outer band on each side that counts as "edge"
MIN_SCANS = 4
MIN_TRAVERSES = 20
MAX_POOL_ROWS = 3000
CONTAMINATION = 0.05
EDGE_Z = 3.0  # robust z above the pool for the edge detector
N_TREES = 100
SEED = 0
RANDOM_REPEATS = 200
FEATURE_NAMES = ("edge_excess", "profile_cv", "md_drift", "out_of_limit_share")
MIN_FEATURE_POOL = 8  # scans of other coatings needed to fit the feature forest


LOG = logging.getLogger(__name__)


class ModelError(ValueError):
    """There is not enough data; the message is shown to the user."""


# --- Reading the scans -----------------------------------------------------------


def load_scans(conn, coating_like):
    """Scans whose coating_id matches the LIKE pattern, as dicts (select only)."""
    cur = conn.cursor()
    cur.execute(
        "SELECT scan_id, coating_id, gauge, cd_start_mm, cd_step_mm, profile_points, "
        "coated_start_mm, coated_end_mm, foil_level FROM tbl_coating_scan "
        "WHERE coating_id LIKE %s ORDER BY coating_id, gauge, scan_id",
        (coating_like,),
    )
    scans = []
    skipped = 0
    for row in cur.fetchall():
        scan = scan_from_row(cur, row)
        if scan is None:
            skipped += 1
        else:
            scans.append(scan)
    cur.close()
    if skipped:
        LOG.warning("Skipped %d scan(s) with no coated region or foil level.", skipped)
    return scans


def scan_from_row(cur, row):
    """One scan as a dict, or None when its coated region or foil level is NULL."""
    scan_id, coating_id, gauge, start, step, points = row[:6]
    coat_start, coat_end, foil = row[6:]
    if None in (start, step, coat_start, coat_end, foil):
        return None  # no coated steady traverses, so nothing to analyse
    cur.execute(
        "SELECT plus_alarm, plus_intervention, minus_intervention, minus_alarm "
        "FROM tbl_coating_scan_lane WHERE scan_id = %s AND lane_no = 1",
        (scan_id,),
    )
    lane = cur.fetchone()
    limits = None
    if lane and None not in lane:
        limits = {
            "plus_alarm": float(lane[0]),
            "plus_intervention": float(lane[1]),
            "minus_intervention": float(lane[2]),
            "minus_alarm": float(lane[3]),
        }
    cur.execute(
        "SELECT profile, lane_averages[1], is_startup, in_summary "
        "FROM tbl_coating_scan_traverse WHERE scan_id = %s ORDER BY traverse_no",
        (scan_id,),
    )
    profiles, lane_avg, startup, coated = [], [], [], []
    for profile, average, is_startup, in_summary in cur.fetchall():
        values = [np.nan if v is None else float(v) for v in profile or []]
        if len(values) != points:
            values = [np.nan] * points
        profiles.append(values)
        lane_avg.append(np.nan if average is None else float(average))
        startup.append(bool(is_startup))
        coated.append(bool(in_summary))
    cd_mm = float(start) + float(step) * np.arange(points)
    return {
        "scan_id": scan_id,
        "coating_id": coating_id,
        "gauge": gauge,
        "cd_mm": cd_mm,
        "coated_start_mm": float(coat_start),
        "coated_end_mm": float(coat_end),
        "foil_level": float(foil),
        "profiles": np.array(profiles, dtype=float),
        "lane_average": np.array(lane_avg, dtype=float),
        "is_startup": np.array(startup, dtype=bool),
        "in_summary": np.array(coated, dtype=bool),
        "limits": limits,
    }


# --- Shapes ----------------------------------------------------------------------


def shape_table(scan):
    """(shapes, rows, cd): the usable traverses' net profiles, coated region only,
    each divided by its own mean. rows are the traverse positions in the scan.
    Blank cells take the median of their column. Start-up and uncoated traverses
    are left out (not deleted from the scan), unless that leaves too few; then the
    start-up traverses stay in and analyse_scan reports how many were flagged."""
    cd = scan["cd_mm"]
    inside = (cd >= scan["coated_start_mm"]) & (cd <= scan["coated_end_mm"])
    net = scan["profiles"][:, inside] - scan["foil_level"]
    complete = np.isfinite(net).sum(axis=1) >= 0.8 * net.shape[1]
    usable = scan["in_summary"] & ~scan["is_startup"] & complete
    if usable.sum() < MIN_TRAVERSES:
        # Nearly all start-up (a tight alarm band): keep them, they are flagged later.
        level = scan["lane_average"]
        coated = level > 0.5 * np.nanpercentile(level, 90)
        usable = coated & complete
    rows = np.flatnonzero(usable)
    shapes = net[rows].copy()
    if len(rows) == 0:
        return shapes, rows, cd[inside]
    medians = np.nanmedian(shapes, axis=0)
    blanks = np.isnan(shapes)
    shapes[blanks] = np.take(medians, np.where(blanks)[1])
    means = shapes.mean(axis=1, keepdims=True)
    return shapes / means, rows, cd[inside]


def edge_mask(cd):
    """True for the outer EDGE_MM on each side of the coated region."""
    low = cd.min() + EDGE_MM
    high = cd.max() - EDGE_MM
    return (cd < low) | (cd > high)


def edge_statistic(shapes, cd):
    """Mean edge level minus mean centre level of the average shape, in % of centre."""
    edge = edge_mask(cd)
    if edge.all() or not edge.any():
        return 0.0
    mean_shape = shapes.mean(axis=0)
    return float(100.0 * (mean_shape[edge].mean() / mean_shape[~edge].mean() - 1.0))


# --- Detectors -------------------------------------------------------------------


def edge_levels(shapes, cd):
    """Per traverse: edge level minus centre level, in % of the centre."""
    edge = edge_mask(cd)
    if edge.all() or not edge.any():
        return np.zeros(len(shapes))
    return 100.0 * (shapes[:, edge].mean(axis=1) / shapes[:, ~edge].mean(axis=1) - 1.0)


def robust_flags(values, reference):
    """True where a value is more than EDGE_Z robust spreads above the reference
    median (median absolute deviation, so a few odd reference rows do not move it)."""
    centre = np.median(reference)
    spread = 1.4826 * np.median(np.abs(reference - centre))
    spread = max(spread, 1e-9)
    return (values - centre) / spread > EDGE_Z


def make_forest():
    from sklearn.ensemble import IsolationForest

    return IsolationForest(
        n_estimators=N_TREES, contamination=CONTAMINATION, random_state=SEED
    )


def forest_flags(train, test):
    """Fit on train, return a boolean array: True where a test row is an outlier."""
    model = make_forest().fit(train)
    return model.predict(test) == -1


def control_flags(values, limits):
    """(outside intervention limits, outside alarm limits) as boolean arrays."""
    if limits is None:
        none = np.zeros(len(values), dtype=bool)
        return none, none.copy()
    ok = np.isfinite(values)
    over = ok & (values > limits["plus_intervention"])
    under = ok & (values < limits["minus_intervention"])
    over_alarm = ok & (values > limits["plus_alarm"])
    under_alarm = ok & (values < limits["minus_alarm"])
    return over | under, over_alarm | under_alarm


def agreement(flag_a, flag_b):
    """Share of traverses where both detectors agree, and the overlap of the flags."""
    if len(flag_a) == 0:
        return {"agree": None, "overlap": None}
    same = float(np.mean(flag_a == flag_b))
    either = int((flag_a | flag_b).sum())
    both = int((flag_a & flag_b).sum())
    overlap = None if either == 0 else both / either
    return {"agree": same, "overlap": overlap}


def startup_share(flags, startup):
    """Share of the start-up traverses in the fit that the forest flagged, or None."""
    if not startup.any():
        return None
    return float(flags[startup].mean())


def deviation_by_position(shapes, reference):
    """Mean absolute departure from the reference shape at each cross-web position,
    in % of the level."""
    return 100.0 * np.abs(shapes - reference).mean(axis=0)


def band_shares(deviation, cd):
    """Mean deviation in the edge bands divided by the mean deviation in the centre
    (1 means the departure is spread evenly across the web)."""
    edge = edge_mask(cd)
    if edge.all() or not edge.any():
        return None
    centre = float(deviation[~edge].mean())
    if centre <= 0:
        return None
    return float(deviation[edge].mean() / centre)


def ranked_auc(labels, scores):
    """Probability a positive scan outscores a negative one (ties count half)."""
    labels = np.asarray(labels, dtype=bool)
    scores = np.asarray(scores, dtype=float)
    positive = scores[labels]
    negative = scores[~labels]
    if len(positive) == 0 or len(negative) == 0:
        return None
    wins = 0.0
    for p in positive:
        wins += float((p > negative).sum()) + 0.5 * float((p == negative).sum())
    return wins / (len(positive) * len(negative))


def random_baseline_auc(labels):
    """AUC of random scores: the mean over RANDOM_REPEATS random draws."""
    rng = np.random.default_rng(SEED)
    values = []
    for _ in range(RANDOM_REPEATS):
        values.append(ranked_auc(labels, rng.random(len(labels))))
    return float(np.mean(values))


# --- One scan --------------------------------------------------------------------


def analyse_scan(scan, pool_shapes=None):
    """All the numbers for one scan. pool_shapes: shapes of other coatings (same
    gauge, same width) for the pooled detector, or None to skip it."""
    shapes, rows, cd = shape_table(scan)
    if len(rows) < MIN_TRAVERSES:
        raise ModelError(
            f"Scan {scan['scan_id']} has {len(rows)} usable traverses; "
            f"at least {MIN_TRAVERSES} are needed."
        )
    forest = forest_flags(shapes, shapes)
    over, over_alarm = control_flags(scan["lane_average"][rows], scan["limits"])
    reference = np.median(shapes, axis=0)
    within_dev = (
        deviation_by_position(shapes[forest], reference) if forest.any() else None
    )
    out = {
        "scan_id": scan["scan_id"],
        "coating_id": scan["coating_id"],
        "gauge": scan["gauge"],
        "traverses": int(len(scan["is_startup"])),
        "startup_share": float(np.mean(scan["is_startup"])),
        "usable": int(len(rows)),
        "forest_share": float(forest.mean()),
        "chart_share": float(over.mean()),
        "alarm_share": float(over_alarm.mean()),
        "has_limits": scan["limits"] is not None,
        "agreement": agreement(forest, over),
        "edge_statistic": edge_statistic(shapes, cd),
        "within_edge_share": None
        if within_dev is None
        else band_shares(within_dev, cd),
        "rows": [int(r) for r in rows],
        "forest_flags": [bool(f) for f in forest],
        "startup_in_fit": int(scan["is_startup"][rows].sum()),
        "startup_flagged_share": startup_share(forest, scan["is_startup"][rows]),
        "cd": cd,
    }
    if pool_shapes is not None:
        pooled = forest_flags(pool_shapes, shapes)
        pool_ref = np.median(pool_shapes, axis=0)
        deviation = deviation_by_position(shapes, pool_ref)
        out["pooled_share"] = float(pooled.mean())
        pool_edges = edge_levels(pool_shapes, cd)
        edge_flag = robust_flags(edge_levels(shapes, cd), pool_edges)
        out["edge_flag_share"] = float(edge_flag.mean())
        out["pooled_edge_share"] = band_shares(deviation, cd)
        out["pooled_deviation"] = deviation
        out["pooled_signed"] = 100.0 * (shapes.mean(axis=0) - pool_ref)
    return out


# --- All scans -------------------------------------------------------------------


def pool_for(shape_sets, coating_id, gauge, width):
    """Shapes of every other coating with this gauge and width, thinned to a cap."""
    parts = []
    for (other_coating, other_gauge), shapes in shape_sets.items():
        if other_coating == coating_id or other_gauge != gauge:
            continue
        if shapes.shape[1] != width:
            continue
        parts.append(shapes)
    if not parts:
        return None
    pool = np.vstack(parts)
    if len(pool) > MAX_POOL_ROWS:
        rng = np.random.default_rng(SEED)
        pick = rng.choice(len(pool), MAX_POOL_ROWS, replace=False)
        pool = pool[np.sort(pick)]
    return pool


def analyse_scans(scans, defect_coatings=None):
    """Run both detectors on every scan and, if defect_coatings is given (the answer
    key of a synthetic world), score how well the scans are ranked.

    Returns a dict with per_scan results, a wet/dry comparison and, with an answer
    key, the shared-shape score block.
    """
    if len(scans) < MIN_SCANS:
        raise ModelError(f"{len(scans)} scans found; at least {MIN_SCANS} are needed.")
    shape_sets = {}
    for scan in scans:
        shapes, _, _ = shape_table(scan)
        shape_sets[(scan["coating_id"], scan["gauge"])] = shapes
    per_scan = []
    for scan in scans:
        key = (scan["coating_id"], scan["gauge"])
        width = shape_sets[key].shape[1]
        pool = pool_for(shape_sets, key[0], key[1], width)
        if pool is not None and len(pool) < MIN_TRAVERSES:
            pool = None
        per_scan.append(analyse_scan(scan, pool))
    result = {"per_scan": per_scan, "wet_dry": wet_dry(per_scan)}
    if defect_coatings is not None:
        result["score"] = score_scans(per_scan, set(defect_coatings))
    return result


def wet_dry(per_scan):
    """Wet against dry for each coating that has both: flagged shares and edge stat."""
    by_coating = {}
    for item in per_scan:
        by_coating.setdefault(item["coating_id"], {})[item["gauge"]] = item
    pairs = []
    for coating_id, pair in by_coating.items():
        if "wet" not in pair or "dry" not in pair:
            continue
        pairs.append(
            {
                "coating_id": coating_id,
                "wet_forest": pair["wet"]["forest_share"],
                "dry_forest": pair["dry"]["forest_share"],
                "wet_edge": pair["wet"]["edge_statistic"],
                "dry_edge": pair["dry"]["edge_statistic"],
            }
        )
    return pairs


def score_scans(per_scan, defect_coatings):
    """Ranked AUC of 'edge-defect scan vs not' per gauge, against random scores.

    Scores: the pooled Isolation Forest flag share and the edge statistic. The edge
    statistic fits nothing. The pooled forest for a coating never saw that coating.
    """
    block = {"gauges": {}}
    for gauge in ("wet", "dry"):
        items = [s for s in per_scan if s["gauge"] == gauge and "pooled_share" in s]
        if not items:
            continue
        labels = [s["coating_id"] in defect_coatings for s in items]
        pooled = [s["pooled_share"] for s in items]
        edge = [s["edge_statistic"] for s in items]
        edge_flag = [s["edge_flag_share"] for s in items]
        within = [s["forest_share"] for s in items]
        chart = [s["chart_share"] for s in items]
        block["gauges"][gauge] = {
            "scans": len(items),
            "defect_scans": int(sum(labels)),
            "auc_pooled_forest": ranked_auc(labels, pooled),
            "auc_edge_statistic": ranked_auc(labels, edge),
            "auc_edge_detector": ranked_auc(labels, edge_flag),
            "auc_within_forest": ranked_auc(labels, within),
            "auc_control_chart": ranked_auc(labels, chart),
            "auc_random": random_baseline_auc(labels),
            "labels": labels,
            "pooled": pooled,
            "edge": edge,
            "edge_flag": edge_flag,
            "coatings": [s["coating_id"] for s in items],
        }
    if not block["gauges"]:
        raise ModelError("No gauge has enough scans to build the pooled detector.")
    return block


# --- Isolation Forest on per-scan features ---------------------------------------


def scan_features(scan):
    """One dict of engineered numbers for a scan (raises ModelError if it has too few
    usable traverses):
      edge_excess        the edge statistic (edge level against centre level, %)
      profile_cv         variation of the scan's mean shape across the web (%)
      md_drift           change of the traverse level from the first to the last third
                         of the usable traverses, along the web (%)
      out_of_limit_share share of usable traverses outside the intervention limits
    """
    shapes, rows, cd = shape_table(scan)
    if len(rows) < MIN_TRAVERSES:
        raise ModelError(
            f"Scan {scan['scan_id']} has {len(rows)} usable traverses; "
            f"at least {MIN_TRAVERSES} are needed."
        )
    mean_shape = shapes.mean(axis=0)
    all_cd = scan["cd_mm"]
    inside = (all_cd >= scan["coated_start_mm"]) & (all_cd <= scan["coated_end_mm"])
    net = scan["profiles"][rows][:, inside] - scan["foil_level"]
    level = np.nanmean(net, axis=1)
    third = max(len(level) // 3, 1)
    drift = 100.0 * (level[-third:].mean() / level[:third].mean() - 1.0)
    over, _ = control_flags(scan["lane_average"][rows], scan["limits"])
    return {
        "edge_excess": edge_statistic(shapes, cd),
        "profile_cv": float(100.0 * mean_shape.std() / mean_shape.mean()),
        "md_drift": float(drift),
        "out_of_limit_share": float(over.mean()),
    }


def feature_forest_scores(scans, defect_coatings):
    """Isolation Forest on the scan_features() of each scan, scored like the others.

    One row per scan. For each scan the forest is fitted on the scans of the OTHER
    coatings with the same gauge (the same leave-one-coating-out idea as the pooled
    forest) and the scan's score is how anomalous its row is (higher = more
    anomalous). No scaling: the forest splits each feature between its own minimum
    and maximum, so units do not matter. Same forest settings as the other detectors.
    Returns {gauge: {"auc", "scans", "defect_scans", "scores", "labels",
    "coatings"}}; a gauge with too few scans is left out. defect_coatings is the
    answer key and is only used to score the ranking.
    """
    found = []
    for scan in scans:
        try:
            features = scan_features(scan)
        except ModelError:
            continue
        row = []
        for name in FEATURE_NAMES:
            row.append(features[name])
        if np.isfinite(row).all():
            found.append((scan["coating_id"], scan["gauge"], row))
    result = {}
    for gauge in ("wet", "dry"):
        items = []
        for item in found:
            if item[1] == gauge:
                items.append(item)
        matrix = np.array([item[2] for item in items], dtype=float)
        scores = []
        for index, item in enumerate(items):
            other = []
            for position, candidate in enumerate(items):
                if candidate[0] != item[0]:
                    other.append(position)
            if len(other) < MIN_FEATURE_POOL:
                break
            model = make_forest().fit(matrix[other])
            scores.append(float(-model.score_samples(matrix[index : index + 1])[0]))
        if len(items) == 0 or len(scores) < len(items):
            continue
        labels = []
        for item in items:
            labels.append(item[0] in defect_coatings)
        result[gauge] = {
            "auc": ranked_auc(labels, scores),
            "scans": len(items),
            "defect_scans": int(sum(labels)),
            "scores": scores,
            "labels": labels,
            "coatings": [item[0] for item in items],
        }
    return result


# --- Shared result shape ---------------------------------------------------------


def to_standard(result):
    """The shared shape of services/model_registry.py, scored on the synthetic world.

    The headline metric is the mean of the per-gauge AUCs of the edge statistic (the
    scan's edge level against its centre level; nothing is fitted). Every other
    detector is in importance and metrics; the baseline is the mean
    AUC of random scores.
    """
    score = result["score"]
    gauges = score["gauges"]
    aucs = []
    baselines = []
    for block in gauges.values():
        if block["auc_edge_statistic"] is not None:
            aucs.append(block["auc_edge_statistic"])
            baselines.append(block["auc_random"])
    n_scans = int(sum(b["scans"] for b in gauges.values()))
    coatings = {s["coating_id"] for s in result["per_scan"]}
    importance = []
    for name in (
        "auc_edge_detector",
        "auc_edge_statistic",
        "auc_pooled_forest",
        "auc_within_forest",
        "auc_control_chart",
    ):
        values = [b[name] for b in gauges.values() if b[name] is not None]
        if values:
            importance.append({"feature": name, "value": float(np.mean(values))})
    first = next(iter(gauges.values()))
    scatter = {
        "actual": [1.0 if x else 0.0 for x in first["labels"]],
        "predicted": [float(x) for x in first["pooled"]],
    }
    return {
        "data_type": "mesys",
        "model": "Isolation Forest + control chart",
        "target": "Edge-defect scan (answer key, not used to fit)",
        "unit": "AUC",
        "split_method": "Leave one coating out (pool of the other coatings)",
        "features": ["normalised profile shape", "lane average vs limits"],
        "n_groups": len(coatings),
        "n_train": None,
        "n_test": n_scans,
        "metric_name": "AUC (edge statistic, defect scan vs not)",
        "metric": float(np.mean(aucs)) if aucs else None,
        "baseline_metric": float(np.mean(baselines)) if baselines else None,
        "r2": None,
        "baseline_r2": None,
        "importance": importance,
        "scatter": scatter,
        "metrics": {"gauges": {g: strip_lists(b) for g, b in gauges.items()}},
        "note": "Unsupervised: the answer key only scores the ranking. The pooled "
        "forest for a coating is fitted on the other coatings only.",
    }


def strip_lists(block):
    """The numbers of a gauge block, without the per-scan lists."""
    keep = {}
    for key, value in block.items():
        if not isinstance(value, list):
            keep[key] = value
    return keep
