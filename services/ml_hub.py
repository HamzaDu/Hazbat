"""The ML Hub's data: one table of every parameter along the chain, at cell or coating
level, and the correlation matrix, scatter and page state built from it
(routers/ml_hub.py).

Coating-level stages (material to gauge) have one value per coating; cell-level stages
(cell build, cycling) one per cell. A cohort is joined at the most downstream level it
needs: cells if any chosen parameter is a cell's own and the user asked for cell rows,
otherwise coatings, with each coating carrying the mean of its cells. A value that was
not recorded stays missing, and correlations use every row that has both values
(pairwise), with n shown.

Models live in services/ml_hub_model.py.
"""

import hashlib
import math
from urllib.parse import urlencode

import numpy as np
import pandas as pd

from core.db import get_connection
from services.overview import visible_projects
from services.process_dataset import build_dataset

# Stage key: (label, level, colour on the page)
STAGES = {
    "material": ("Material", "coating", "#06b6d4"),
    "mixing": ("Mixing", "coating", "#f97316"),
    "coating": ("Coating", "coating", "#7c3aed"),
    "drying": ("Drying", "coating", "#eab308"),
    "calendering": ("Calendering", "coating", "#f59e0b"),
    "gauge": ("Gauge", "coating", "#94a3b8"),
    "cell_build": ("Cell build", "cell", "#ec4899"),
    "cycling": ("Cycling", "cell", "#2e7d32"),
    "derived": ("Derived", "coating", "#475569"),
}

# Column: (stage, label). Only these columns can be chosen, plotted or modelled.
PARAMETERS = {
    "synth_steps": ("material", "Synthesis steps"),
    "synth_max_temp_c": ("material", "Synthesis max temperature (°C)"),
    "synth_total_h": ("material", "Synthesis total time (h)"),
    "mix_energy_kj": ("mixing", "Mixing energy (kJ)"),
    "knead_energy_kj": ("mixing", "Knead energy (kJ)"),
    "first_addition_energy_kj": ("mixing", "First-addition energy (kJ)"),
    "mix_duration_s": ("mixing", "Mixing duration (s)"),
    "mix_peak_power_w": ("mixing", "Mixer peak power (W)"),
    "mix_stages": ("mixing", "Mixing stages"),
    "total_pause_s": ("mixing", "Total pause (s)"),
    "active_pct": ("mixing", "Active material (%)"),
    "conductive_pct": ("mixing", "Conductive additive (%)"),
    "binder_pct": ("mixing", "Binder (%)"),
    "theoretical_density_g_cm3": ("mixing", "Theoretical density (g/cm³)"),
    "coat_weight_gsm": ("coating", "Coat weight (g/m²)"),
    "foil_um": ("coating", "Foil thickness (µm)"),
    "drying_setpoint_c": ("drying", "Drying temperature (°C)"),
    "drying_duration_min": ("drying", "Drying time (min)"),
    "drying_web_speed_m_min": ("drying", "Web speed (m/min)"),
    "calender_passes": ("calendering", "Calender passes"),
    "calender_gap_um": ("calendering", "Calender gap (µm)"),
    "thickness_before_um": ("calendering", "Thickness before (µm)"),
    "thickness_after_um": ("calendering", "Thickness after (µm)"),
    "compression_ratio": ("calendering", "Compression ratio"),
    "density_g_cm3": ("calendering", "Electrode density (g/cm³)"),
    "porosity_pct": ("calendering", "Porosity (%)"),
    "dry_mean": ("gauge", "Dry gauge mean"),
    "dry_cv_percent": ("gauge", "Dry gauge CV (%)"),
    "dry_cd_cv_percent": ("gauge", "Dry gauge CD CV (%)"),
    "dry_md_cv_percent": ("gauge", "Dry gauge MD CV (%)"),
    "dry_edge_centre_diff": ("gauge", "Dry edge-centre difference (%)"),
    "wet_cv_percent": ("gauge", "Wet gauge CV (%)"),
    "formation_capacity": ("cell_build", "Formation capacity"),
    "np_ratio": ("cell_build", "N/P ratio"),
    "cell_gsm": ("cell_build", "Cell coat weight (g/m²)"),
    "cell_capacity": ("cell_build", "Cell capacity"),
    "ac_area_ratio": ("cell_build", "A/C area ratio"),
    "cathode_count": ("cell_build", "Cathode count"),
    "n_cycles": ("cycling", "Cycles run"),
    "cycle_life": ("cycling", "Cycle life (to 80%)"),
    "first_discharge_mah": ("cycling", "First discharge (mAh)"),
    "retention_100_pct": ("cycling", "Retention at cycle 100 (%)"),
    "mean_ce": ("cycling", "Mean coulombic efficiency"),
    "log_var_dq": ("cycling", "log var ΔQ"),
    "log_abs_min_dq": ("cycling", "log |min ΔQ|"),
    "log_abs_skew_dq": ("cycling", "log |skew ΔQ|"),
    "log_abs_kurt_dq": ("cycling", "log |kurtosis ΔQ|"),
    "qd_cycle2": ("cycling", "Discharge capacity, cycle 2 (Ah)"),
    "qd_max_minus_cycle2": ("cycling", "Max minus cycle 2 capacity (Ah)"),
    "fade_slope": ("cycling", "Fade slope"),
    "fade_intercept": ("cycling", "Fade intercept"),
    "charge_time_2to6": ("cycling", "Charge time, cycles 2-6 (min)"),
}

CELL_FEATURES = (
    "n_cycles",
    "log_var_dq",
    "log_abs_min_dq",
    "log_abs_skew_dq",
    "log_abs_kurt_dq",
    "qd_cycle2",
    "qd_max_minus_cycle2",
    "fade_slope",
    "fade_intercept",
    "charge_time_2to6",
)

# Colour-by choices on the scatter: key: (label, column)
COLOUR_BY = {
    "mix_batch": ("Mix batch", "mixing_id"),
    "coating": ("Coating", "coating_id"),
    "supplier": ("Supplier / lot", "supplier"),
    "operator": ("Operator", "made_by"),
    "date": ("Month made", "month"),
}

CELL_TYPES = ("Coin cell", "SLP", "MLP", "External")
PROTOCOLS = ("formation", "rate_test", "long_term", "gitt", "eis", "other")
SOURCES = ("braid", "severson_2019", "synthetic")

TRANSFORMS = {
    "none": "none",
    "log10": "log10",
    "sqrt": "sqrt",
    "standardise": "standardise",
    "rank": "rank",
}
DERIVED_OPS = {"ratio": "/", "diff": "−"}

MAX_PER_AXIS = 15
MIN_PAIR_N = 5
MIN_COVERAGE = 0.30
DUPLICATE_R = 0.95
END_OF_LIFE = 0.8
PALETTE = ("#2e5fa3", "#f97316", "#2e7d32", "#7c3aed", "#db2777", "#0891b2", "#a16207")
OTHER_COLOUR = "#9aa1b2"


# --- Loading
# ---------------------------------------------------------------------------


def number(value):
    return float(value) if value is not None else None


def coating_extras(cur):
    """{coating_id: {...}} for the upstream values build_dataset() does not give."""
    extras = {}
    cur.execute(
        "SELECT c.coating_id, c.made_by, c.coating_date, m.supplier, c.mixing_id, "
        "r.knead_energy_kj, r.first_addition_energy_kj, "
        "(SELECT SUM(s.pause_before_s) FROM tbl_mixing_stage s "
        "WHERE s.mixing_id = c.mixing_id), "
        "(SELECT COUNT(*) FROM tbl_material_synthesis_step t "
        "WHERE t.material_id = c.material_id), "
        "(SELECT MAX(t.temperature_c) FROM tbl_material_synthesis_step t "
        "WHERE t.material_id = c.material_id), "
        "(SELECT SUM(t.duration_h) FROM tbl_material_synthesis_step t "
        "WHERE t.material_id = c.material_id) "
        "FROM tbl_coating c "
        "LEFT JOIN tbl_materials m ON m.material_id = c.material_id "
        "LEFT JOIN tbl_mixing_run r ON r.mixing_id = c.mixing_id"
    )
    for row in cur.fetchall():
        extras[row[0]] = {
            "made_by": row[1],
            "month": row[2].strftime("%Y-%m") if row[2] else None,
            "supplier": row[3],
            "knead_energy_kj": number(row[5]),
            "first_addition_energy_kj": number(row[6]),
            "total_pause_s": number(row[7]),
            "synth_steps": float(row[8]) if row[8] else None,
            "synth_max_temp_c": number(row[9]),
            "synth_total_h": number(row[10]),
        }
    cur.execute(
        "SELECT coating_id, gauge, mean_value, cv_percent, cd_cv_percent, "
        "md_cv_percent, edge_centre_diff_percent FROM tbl_coating_scan ORDER BY scan_id"
    )
    for row in cur.fetchall():  # the newest scan of each gauge wins
        values = extras.setdefault(row[0], {})
        if row[1] == "dry":
            values["dry_mean"] = number(row[2])
            values["dry_cv_percent"] = number(row[3])
            values["dry_cd_cv_percent"] = number(row[4])
            values["dry_md_cv_percent"] = number(row[5])
            values["dry_edge_centre_diff"] = number(row[6])
        else:
            values["wet_cv_percent"] = number(row[3])
    return extras


def load_coatings(allowed):
    """One row per visible coating with every coating-level parameter."""
    rows = build_dataset(allowed)
    conn = get_connection(read_only=True)
    cur = conn.cursor()
    try:
        extras = coating_extras(cur)
    finally:
        cur.close()
        conn.close()
    for row in rows:
        row.update(extras.get(row["coating_id"], {}))
    columns = ["coating_id", "project", "chemistry", "mixing_id", "material_id"]
    columns += ["made_by", "month", "supplier"]
    columns += [
        c for c, (stage, _) in PARAMETERS.items() if STAGES[stage][1] == "coating"
    ]
    table = pd.DataFrame(rows, columns=columns)
    return table


def cell_rows(cur, allowed):
    """Cells the user may see: (record_id, coating_id, project, cell_type, values)."""
    queries = (
        (
            "Coin cell",
            (
                "SELECT coincell_id, coating_id, project, formation_capacity, gsm "
                "FROM tbl_coincell"
            ),
            ("formation_capacity", "cell_gsm"),
        ),
        (
            "SLP",
            (
                "SELECT slp_id, coating_id, project, formation_capacity, np_ratio "
                "FROM tbl_slp"
            ),
            ("formation_capacity", "np_ratio"),
        ),
        (
            "MLP",
            (
                "SELECT mlp_id, cat_coating_id, project, cell_capacity, "
                "ac_area_ratio, cathode_count FROM tbl_mlp"
            ),
            ("cell_capacity", "ac_area_ratio", "cathode_count"),
        ),
    )
    cells = []
    for cell_type, sql, names in queries:
        values = []
        if allowed is not None:
            sql += " WHERE project = ANY(%s)"
            values.append(list(allowed))
        cur.execute(sql, values)
        for row in cur.fetchall():
            cell = {
                "record_id": row[0],
                "coating_id": row[1],
                "cell_project": row[2],
                "cell_type": cell_type,
            }
            for name, value in zip(names, row[3:], strict=True):
                cell[name] = number(value)
            cells.append(cell)
    return cells


def cycle_outcomes(summary):
    """Cycle life, first discharge, retention at cycle 100 and mean CE from one file's
    (cycle_no, discharge_mah, coulombic_eff) rows in cycle order."""
    discharge = [r[1] for r in summary if r[1] is not None]
    result = dict.fromkeys(
        ("cycle_life", "first_discharge_mah", "retention_100_pct", "mean_ce")
    )
    if not discharge:
        return result
    reference = max(discharge[:10])
    result["first_discharge_mah"] = discharge[0]
    if reference > 0:
        for cycle_no, value, _ in summary:
            if value is not None and value < END_OF_LIFE * reference:
                result["cycle_life"] = float(cycle_no)
                break
        at_100 = [r[1] for r in summary if r[0] == 100 and r[1] is not None]
        if at_100:
            result["retention_100_pct"] = round(100 * at_100[0] / reference, 2)
    efficiencies = [r[2] for r in summary if r[2] is not None]
    if efficiencies:
        result["mean_ce"] = float(np.mean(efficiencies))
    return result


def cycling_values(cur):
    """{record_id: {...}} from each record's newest cycling file."""
    cur.execute(
        "SELECT DISTINCT ON (record_id) cycling_id, record_id, protocol, source "
        "FROM tbl_cycling_data ORDER BY record_id, uploaded_at DESC, cycling_id DESC"
    )
    files = {
        row[0]: {"record_id": row[1], "protocol": row[2], "source": row[3]}
        for row in cur.fetchall()
    }
    if not files:
        return {}
    ids = list(files)
    cur.execute(
        "SELECT cycling_id, " + ", ".join(CELL_FEATURES) + " FROM tbl_cell_features "
        "WHERE cycling_id = ANY(%s)",
        (ids,),
    )
    for row in cur.fetchall():
        for name, value in zip(CELL_FEATURES, row[1:], strict=True):
            files[row[0]][name] = number(value)
    cur.execute(
        "SELECT cycling_id, cycle_no, discharge_mah, coulombic_eff "
        "FROM tbl_cycle_summary WHERE cycling_id = ANY(%s) AND passed_gate "
        "ORDER BY cycling_id, cycle_no",
        (ids,),
    )
    by_file = {}
    for row in cur.fetchall():
        by_file.setdefault(row[0], []).append((row[1], number(row[2]), number(row[3])))
    for cycling_id, summary in by_file.items():
        files[cycling_id].update(cycle_outcomes(summary))
    return {f["record_id"]: f for f in files.values()}


def load_cells(allowed):
    """One row per visible cell with its cell-level parameters. Cycling files whose
    record is not a cell in the database (open datasets) are added for admins only."""
    conn = get_connection(read_only=True)
    cur = conn.cursor()
    try:
        cells = cell_rows(cur, allowed)
        cycling = cycling_values(cur)
    finally:
        cur.close()
        conn.close()
    known = set()
    for cell in cells:
        known.add(cell["record_id"])
        cell.update(cycling.get(cell["record_id"], {}))
    if allowed is None:
        for record_id, values in cycling.items():
            if record_id not in known:
                cell = {
                    "record_id": record_id,
                    "coating_id": None,
                    "cell_type": "External",
                }
                cell.update(values)
                cells.append(cell)
    columns = [
        "record_id",
        "coating_id",
        "cell_project",
        "cell_type",
        "protocol",
        "source",
    ]
    columns += [c for c, (stage, _) in PARAMETERS.items() if STAGES[stage][1] == "cell"]
    return pd.DataFrame(cells, columns=columns)


def load_tables(allowed):
    """(coatings, cells) for the user's projects."""
    return load_coatings(allowed), load_cells(allowed)


# --- Cohort
# ----------------------------------------------------------------------------


def cell_columns():
    return [c for c, (stage, _) in PARAMETERS.items() if STAGES[stage][1] == "cell"]


def filter_cells(cells, state):
    keep = pd.Series(True, index=cells.index)
    if state["cell_type"]:
        keep &= cells["cell_type"] == state["cell_type"]
    if state["protocol"]:
        keep &= cells["protocol"] == state["protocol"]
    if state["source"]:
        keep &= cells["source"] == state["source"]
    return cells[keep]


def cell_filtered(state):
    return bool(state["cell_type"] or state["protocol"] or state["source"])


def build_cohort(coatings, cells, state, level):
    """The rows for one level ('cell' or 'coating') after the filters. A cell carries
    its coating's values; a coating carries the mean of its (filtered) cells."""
    coatings = coatings.copy()
    if state["project"]:
        coatings = coatings[coatings["project"] == state["project"]]
    if state["chemistry"]:
        coatings = coatings[coatings["chemistry"] == state["chemistry"]]
    cells = filter_cells(cells, state)
    upstream_filter = bool(state["project"] or state["chemistry"])
    if level == "cell":
        table = cells.merge(coatings, on="coating_id", how="left")
        if upstream_filter:
            table = table[table["coating_id"].isin(coatings["coating_id"])]
        table["row_id"] = table["record_id"]
        table["group_id"] = table["coating_id"].fillna(table["record_id"])
        return table.reset_index(drop=True)
    means = cells.groupby("coating_id")[cell_columns()].mean()
    table = coatings.merge(means, left_on="coating_id", right_index=True, how="left")
    if cell_filtered(state):
        table = table[table["coating_id"].isin(cells["coating_id"])]
    table["row_id"] = table["coating_id"]
    table["group_id"] = table["mixing_id"].fillna(table["coating_id"])
    return table.reset_index(drop=True)


def level_for(state, columns):
    """'cell' only when cell rows were asked for and a chosen column is a cell's own."""
    if state["rows"] != "cells":
        return "coating"
    for column in columns:
        if stage_level(column, state) == "cell":
            return "cell"
    return "coating"


# --- Derived features and transforms
# ----------------------------------------------------


def parse_derived(text):
    """'a|ratio|b', 'a|diff|b' or 'a|log10' (any transform) -> (a, op, b or None), or
    None."""
    parts = (text or "").split("|")
    if len(parts) == 3 and parts[1] in DERIVED_OPS:
        a, op, b = parts
        if a in PARAMETERS and b in PARAMETERS and a != b:
            return a, op, b
    if len(parts) == 2 and parts[1] in TRANSFORMS and parts[1] != "none":
        if parts[0] in PARAMETERS:
            return parts[0], parts[1], None
    return None


def derived_name(spec):
    a, op, b = spec
    if b is None:
        return f"{op}({a})"
    return f"{a}{DERIVED_OPS[op]}{b}"


def derived_map(state):
    """{name: spec} for the user's derived features."""
    return {derived_name(s): s for s in state["derived"]}


def is_column(name, state):
    return name in PARAMETERS or name in derived_map(state)


def stage_of(name, state):
    if name in PARAMETERS:
        return PARAMETERS[name][0]
    return "derived"


def stage_level(name, state):
    if name in PARAMETERS:
        return STAGES[PARAMETERS[name][0]][1]
    spec = derived_map(state).get(name)
    if not spec:
        return "coating"
    parts = [spec[0]] + ([spec[2]] if spec[2] else [])
    if any(STAGES[PARAMETERS[p][0]][1] == "cell" for p in parts):
        return "cell"
    return "coating"


def label_of(name, state):
    if name in PARAMETERS:
        return PARAMETERS[name][1]
    return name


def transform(series, how):
    """A transformed copy; values a transform cannot take (log of 0 or less) become
    missing."""
    values = pd.to_numeric(series, errors="coerce").astype(float)
    if how == "log10":
        return np.log10(values.where(values > 0))
    if how == "sqrt":
        return np.sqrt(values.where(values >= 0))
    if how == "standardise":
        sd = values.std()
        if not sd or math.isnan(sd):
            return values * np.nan
        return (values - values.mean()) / sd
    if how == "rank":
        return values.rank()
    return values


def add_derived(table, state):
    """The table with the user's derived columns added."""
    table = table.copy()
    for name, (a, op, b) in derived_map(state).items():
        left = pd.to_numeric(table.get(a), errors="coerce")
        if b is None:
            table[name] = transform(left, op)
            continue
        right = pd.to_numeric(table.get(b), errors="coerce")
        if op == "ratio":
            table[name] = left / right.where(right != 0)
        else:
            table[name] = left - right
    return table


def column_values(table, name, how="none"):
    if name not in table:
        return pd.Series(np.nan, index=table.index)
    return transform(table[name], how)


# --- Correlation
# -----------------------------------------------------------------------


def pair_r(x, y, method):
    """(r, n) over the rows with both values; r is None when n < MIN_PAIR_N or a column
    is constant."""
    both = x.notna() & y.notna()
    n = int(both.sum())
    if n < MIN_PAIR_N:
        return None, n
    a, b = x[both], y[both]
    if method == "spearman":
        a, b = a.rank(), b.rank()
    if a.std() == 0 or b.std() == 0:
        return None, n
    return float(np.corrcoef(a, b)[0, 1]), n


def coverage(table, columns):
    """{column: share of rows with a value}."""
    if len(table) == 0:
        return dict.fromkeys(columns, 0.0)
    return {c: float(table[c].notna().mean()) if c in table else 0.0 for c in columns}


def r_colour(r):
    """Diverging fill: blue for negative, red for positive, white near zero."""
    if r is None:
        return "#eef0f5", "#9aa1b2"
    t = min(abs(r), 1.0)
    if r >= 0:
        rgb = (
            255 - int(t * (255 - 192)),
            255 - int(t * (255 - 57)),
            255 - int(t * (255 - 75)),
        )
    else:
        rgb = (
            255 - int(t * (255 - 46)),
            255 - int(t * (255 - 95)),
            255 - int(t * (255 - 163)),
        )
    text = "#ffffff" if t > 0.6 else "#1a1a2e"
    return "#{:02x}{:02x}{:02x}".format(*rgb), text


def correlation_matrix(table, rows, columns, method, state):
    """Cells of the matrix and the strongest links between different parameters."""
    grid, links, seen = [], [], set()
    for row in rows:
        line = []
        for column in columns:
            r, n = pair_r(
                column_values(table, row), column_values(table, column), method
            )
            fill, text = r_colour(r)
            line.append(
                {
                    "row": row,
                    "column": column,
                    "r": r,
                    "n": n,
                    "fill": fill,
                    "text": text,
                    "same": row == column,
                }
            )
            key = tuple(sorted((row, column)))
            if r is not None and row != column and key not in seen:
                seen.add(key)
                links.append(
                    {
                        "a": row,
                        "b": column,
                        "r": r,
                        "n": n,
                        "duplicate": abs(r) >= DUPLICATE_R,
                    }
                )
        grid.append(line)
    links.sort(key=lambda link: -abs(link["r"]))
    return grid, links[:6]


def duplicate_pairs(table, columns):
    """{column: other column it nearly duplicates} among the given columns."""
    found = {}
    for i, a in enumerate(columns):
        for b in columns[i + 1 :]:
            r, _ = pair_r(column_values(table, a), column_values(table, b), "pearson")
            if r is not None and abs(r) >= DUPLICATE_R:
                found.setdefault(b, a)
    return found


# --- Scatter
# ---------------------------------------------------------------------------


def scale(values, low, high, size, flip=False):
    span = (high - low) or 1.0
    out = (np.asarray(values, dtype=float) - low) / span * size
    return size - out if flip else out


def axis_range(values):
    low, high = float(np.min(values)), float(np.max(values))
    pad = (high - low) * 0.06 or abs(high) * 0.06 or 1.0
    return low - pad, high + pad


def tick_values(low, high, count=5):
    return [low + (high - low) * i / (count - 1) for i in range(count)]


def short(value):
    if value == 0:
        return "0"
    if abs(value) >= 1000 or abs(value) < 0.01:
        return f"{value:.2g}"
    return f"{value:.3g}"


def scatter(table, state, width=520, height=300):
    """Points, fit line, legend and r for the chosen X and Y, or None if fewer than 3
    rows have both."""
    x = column_values(table, state["x"], state["xt"])
    y = column_values(table, state["y"], state["yt"])
    both = x.notna() & y.notna()
    if both.sum() < 3:
        return None
    xs, ys = x[both].to_numpy(), y[both].to_numpy()
    rows = table[both]
    x_low, x_high = axis_range(xs)
    y_low, y_high = axis_range(ys)
    px = scale(xs, x_low, x_high, width)
    py = scale(ys, y_low, y_high, height, flip=True)

    label, column = COLOUR_BY[state["colour"]]
    categories = (
        rows[column].fillna("not recorded").astype(str) if column in rows else None
    )
    colours = {}
    if categories is not None:
        for value in categories.value_counts().index:
            colours[value] = (
                PALETTE[len(colours)] if len(colours) < len(PALETTE) else OTHER_COLOUR
            )
    points = []
    for i, row_id in enumerate(rows["row_id"]):
        category = categories.iloc[i] if categories is not None else ""
        points.append(
            {
                "x": round(float(px[i]), 1),
                "y": round(float(py[i]), 1),
                "fill": colours.get(category, OTHER_COLOUR),
                "title": f"{row_id}: {short(xs[i])}, {short(ys[i])} ({category})",
                "highlight": bool(state["cell"]) and str(row_id) == state["cell"],
            }
        )
    line = None
    if np.std(xs) > 0:
        slope, intercept = np.polyfit(xs, ys, 1)
        ends = np.array([x_low, x_high])
        fit = scale(slope * ends + intercept, y_low, y_high, height, flip=True)
        line = {
            "x1": 0,
            "y1": round(float(fit[0]), 1),
            "x2": width,
            "y2": round(float(fit[1]), 1),
        }
    legend = [{"label": k, "fill": v} for k, v in list(colours.items())[: len(PALETTE)]]
    if len(colours) > len(PALETTE):
        legend.append({"label": "other", "fill": OTHER_COLOUR})
    r, n = pair_r(x, y, "pearson")
    return {
        "width": width,
        "height": height,
        "points": points,
        "line": line,
        "legend": legend,
        "colour_label": label,
        "r": r,
        "n": n,
        "x_ticks": [
            {
                "at": round(float(scale([v], x_low, x_high, width)[0]), 1),
                "label": short(v),
            }
            for v in tick_values(x_low, x_high)
        ],
        "y_ticks": [
            {
                "at": round(float(scale([v], y_low, y_high, height, flip=True)[0]), 1),
                "label": short(v),
            }
            for v in tick_values(y_low, y_high)
        ],
    }


# --- Page state
# ------------------------------------------------------------------------


def choice(value, allowed, default):
    return value if value in allowed else default


def parse_state(params):
    """The page's settings from query or form values (anything with get and getlist).
    Unknown values fall back to defaults, so nothing from the request reaches SQL."""
    derived = []
    texts = list(params.getlist("derived"))
    if params.get("d_a") and params.get("d_op"):  # the "add a derived feature" row
        texts.append(
            "|".join(
                v
                for v in (params.get("d_a"), params.get("d_op"), params.get("d_b"))
                if v
            )
        )
    for text in texts[:3]:
        spec = parse_derived(text)
        if spec and spec not in derived:
            derived.append(spec)
    state = {
        "rows": choice(params.get("rows"), ("cells", "coatings"), "cells"),
        "project": params.get("project") or "",
        "chemistry": params.get("chemistry") or "",
        "cell_type": choice(params.get("cell_type"), CELL_TYPES, ""),
        "protocol": choice(params.get("protocol"), PROTOCOLS, ""),
        "source": choice(params.get("source"), SOURCES, ""),
        "mode": choice(params.get("mode"), ("within", "across"), "across"),
        "method": choice(params.get("method"), ("pearson", "spearman"), "pearson"),
        "stages": [s for s in params.getlist("stages") if s in STAGES],
        "row_stages": [s for s in params.getlist("row_stages") if s in STAGES],
        "col_stages": [s for s in params.getlist("col_stages") if s in STAGES],
        "derived": derived,
        "colour": choice(params.get("colour"), COLOUR_BY, "mix_batch"),
        "xt": choice(params.get("xt"), TRANSFORMS, "none"),
        "yt": choice(params.get("yt"), TRANSFORMS, "none"),
        "cell": params.get("cell") or "",
        "model": params.get("model") or "",
        "hp": {k[3:]: v for k, v in params.items() if k.startswith("hp_")},
    }
    names = derived_map(state)
    state["row_params"] = [
        p for p in params.getlist("rp") if p in PARAMETERS or p in names
    ]
    state["col_params"] = [
        p for p in params.getlist("cp") if p in PARAMETERS or p in names
    ]
    state["inputs"] = [
        p for p in params.getlist("inputs") if p in PARAMETERS or p in names
    ]
    x, y = params.get("x"), params.get("y")
    state["x"] = x if x in PARAMETERS or x in names else ""
    state["y"] = y if y in PARAMETERS or y in names else ""
    if not state["stages"]:
        state["stages"] = ["cycling"]
    if not state["row_stages"]:
        state["row_stages"] = ["mixing"]
    if not state["col_stages"]:
        state["col_stages"] = ["coating", "calendering"]
    return state


def state_pairs(state, **changes):
    """(key, value) pairs for a link that keeps the page's settings."""
    s = dict(state)
    s.update(changes)
    pairs = []
    for key in (
        "rows",
        "project",
        "chemistry",
        "cell_type",
        "protocol",
        "source",
        "mode",
        "method",
        "colour",
        "xt",
        "yt",
        "cell",
        "model",
        "x",
        "y",
    ):
        if s.get(key):
            pairs.append((key, s[key]))
    for key in ("stages", "row_stages", "col_stages"):
        pairs.extend((key, v) for v in s[key])
    pairs.extend(("rp", v) for v in s["row_params"])
    pairs.extend(("cp", v) for v in s["col_params"])
    pairs.extend(("inputs", v) for v in s["inputs"])
    for a, op, b in s["derived"]:
        pairs.append(("derived", f"{a}|{op}|{b}" if b else f"{a}|{op}"))
    for key, value in s["hp"].items():
        pairs.append(("hp_" + key, value))
    return pairs


def state_url(state, **changes):
    return "/ml-hub?" + urlencode(state_pairs(state, **changes))


def stage_columns(stages, state):
    columns = [c for c, (stage, _) in PARAMETERS.items() if stage in stages]
    if "derived" in stages:
        columns += list(derived_map(state))
    return columns


def axis_choices(table, stages, state):
    """(columns logged for at least MIN_COVERAGE of rows, hidden [(column, share)])."""
    columns = stage_columns(stages, state)
    shares = coverage(table, columns)
    kept = [c for c in columns if shares[c] >= MIN_COVERAGE]
    hidden = [(c, shares[c]) for c in columns if shares[c] < MIN_COVERAGE]
    return kept, hidden


def chosen(picked, available):
    """The user's picks that are available, else the first available; at most
    MAX_PER_AXIS."""
    picks = [p for p in picked if p in available]
    if not picks:
        picks = list(available)
    return picks[:MAX_PER_AXIS], len(picks) > MAX_PER_AXIS


def experiment_key(state, level, target, inputs):
    """Same filters, level, target, inputs, folds and seed = the same comparison."""
    parts = [
        level,
        state["project"],
        state["chemistry"],
        state["cell_type"],
        state["protocol"],
        state["source"],
        target,
        state["yt"],
        ",".join(sorted(inputs)),
    ]
    return hashlib.sha1("|".join(parts).encode()).hexdigest()[:12]


def filter_options(coatings, allowed):
    conn = get_connection(read_only=True)
    cur = conn.cursor()
    try:
        projects = visible_projects(cur, allowed)
    finally:
        cur.close()
        conn.close()
    chemistries = sorted(c for c in coatings["chemistry"].dropna().unique())
    return {
        "projects": projects,
        "chemistries": chemistries,
        "cell_types": CELL_TYPES,
        "protocols": PROTOCOLS,
        "sources": SOURCES,
    }


def explore(coatings, cells, state):
    """Everything steps 1 to 3 show, and the model rows step 4 needs."""
    page = {"state": state, "stages": STAGES, "parameters": PARAMETERS}
    if state["mode"] == "within":
        row_stages = col_stages = state["stages"]
    else:
        row_stages, col_stages = state["row_stages"], state["col_stages"]
    if state["derived"]:
        row_stages = list(row_stages) + (
            ["derived"] if "derived" not in row_stages else []
        )
    stage_set = set(row_stages) | set(col_stages)
    stage_cols = stage_columns(stage_set, state)
    level = level_for(state, stage_cols)
    table = add_derived(build_cohort(coatings, cells, state, level), state)
    page["level"] = level
    page["n_rows"] = len(table)
    page["n_cells"] = int(len(filter_cells(cells, state)))

    rows_available, rows_hidden = axis_choices(table, row_stages, state)
    cols_available, cols_hidden = axis_choices(table, col_stages, state)
    if state["mode"] == "within":
        rows, over = chosen(state["row_params"] or state["col_params"], rows_available)
        cols, over_c = rows, over
    else:
        rows, over = chosen(state["row_params"], rows_available)
        cols, over_c = chosen(state["col_params"], cols_available)
    page.update(
        {
            "rows_available": rows_available,
            "cols_available": cols_available,
            "hidden": sorted(set(rows_hidden) | set(cols_hidden)),
            "rows": rows,
            "cols": cols,
            "capped": over or over_c,
        }
    )
    grid, links = correlation_matrix(table, rows, cols, state["method"], state)
    page["grid"] = grid
    page["links"] = links
    page["cell_links"] = {
        (c["row"], c["column"]): state_url(state, x=c["row"], y=c["column"])
        for line in grid
        for c in line
    }
    page["join_note"] = join_note(
        level, state, row_stages, col_stages, table, rows, cols
    )

    # Step 3: the scatter, at the level its own two columns need
    if not state["x"] and rows:
        state["x"] = rows[0]
    if not state["y"]:
        state["y"] = (
            "cycle_life" if "cycle_life" in cols else (cols[-1] if cols else "")
        )
    pair_level = level_for(state, [state["x"], state["y"]] + state["inputs"])
    pair_table = add_derived(build_cohort(coatings, cells, state, pair_level), state)
    page["pair_level"] = pair_level
    page["pair_table"] = pair_table
    page["scatter"] = scatter(pair_table, state) if state["x"] and state["y"] else None
    pool = []
    for column in [state["x"]] + rows + cols + state["inputs"]:
        if column and column not in pool and column != state["y"]:
            pool.append(column)
    page["input_pool"] = pool
    page["duplicates"] = duplicate_pairs(pair_table, pool)
    page["all_columns"] = list(PARAMETERS) + list(derived_map(state))
    page["label"] = lambda name: label_of(name, state)
    page["stage_colour"] = lambda name: STAGES[stage_of(name, state)][2]
    return page


def join_note(level, state, row_stages, col_stages, table, rows, cols):
    """The banner under the stage chips: which level rows are joined at and how many
    match."""
    names = sorted({STAGES[s][0].lower() for s in set(row_stages) | set(col_stages)})
    if level == "cell":
        text = "Joined at cell level: each cell carries its coating's upstream values."
    elif state["rows"] == "cells":
        text = (
            "Joined at coating level: every chosen parameter is recorded per "
            "coating, so cells are not counted twice."
        )
    else:
        text = "Joined at coating level: each coating carries the mean of its cells."
    have = 0
    if rows and cols:
        left = table[rows].notna().any(axis=1)
        right = table[cols].notna().any(axis=1)
        have = int((left & right).sum())
    stages = ", ".join(names)
    return f"{text} {len(table)} rows ({stages}); {have} have values on both axes."


# --- Result charts
# ---------------------------------------------------------------------


def predicted_chart(actual, predicted, size=220):
    """Predicted against actual (outer folds) as points in a size x size box, with the
    y = x line."""
    actual = np.asarray(actual, dtype=float)
    predicted = np.asarray(predicted, dtype=float)
    low, high = axis_range(np.concatenate([actual, predicted]))
    xs = scale(actual, low, high, size)
    ys = scale(predicted, low, high, size, flip=True)
    points = [
        {"x": round(float(a), 1), "y": round(float(b), 1)}
        for a, b in zip(xs, ys, strict=True)
    ]
    return {"size": size, "points": points, "low": short(low), "high": short(high)}


def curve_chart(points, x_key, log=False, width=260, height=120):
    """Train and test MAE lines for a validation or learning curve."""
    if not points:
        return None
    xs = np.array([p[x_key] for p in points], dtype=float)
    if log:
        xs = np.log10(xs)
    values = np.array([[p["train"], p["test"]] for p in points], dtype=float)
    x_low, x_high = float(xs.min()), float(xs.max())
    y_low, y_high = axis_range(values.ravel())
    px = scale(xs, x_low, x_high, width)
    lines = {}
    for i, name in enumerate(("train", "test")):
        py = scale(values[:, i], y_low, y_high, height, flip=True)
        lines[name] = " ".join(f"{a:.1f},{b:.1f}" for a, b in zip(px, py, strict=True))
    first, last = points[0][x_key], points[-1][x_key]
    return {
        "width": width,
        "height": height,
        "train": lines["train"],
        "test": lines["test"],
        "x_low": short(first),
        "x_high": short(last),
        "y_low": short(y_low),
        "y_high": short(y_high),
    }


# --- Configuration export and import
# ---------------------------------------------------

CONFIG_KEY = "hazbat_ml_hub_config"
CONFIG_VERSION = 1
MULTI_KEYS = ("stages", "row_stages", "col_stages", "rp", "cp", "inputs", "derived")


class Pairs:
    """Read-only (key, value) pairs with get, getlist and items, like a query string, so
    parse_state reads a loaded configuration the same way as a request."""

    def __init__(self, pairs):
        self.pairs = [(str(k), str(v)) for k, v in pairs]

    def get(self, key, default=None):
        for k, v in self.pairs:
            if k == key:
                return v
        return default

    def getlist(self, key):
        return [v for k, v in self.pairs if k == key]

    def items(self):
        return list(self.pairs)


def state_config(state):
    """The page's settings as a JSON-ready dict that load_config() turns back into
    them."""
    config = {CONFIG_KEY: CONFIG_VERSION, "hp": dict(state["hp"])}
    for key, value in state_pairs(state):
        if key.startswith("hp_"):
            continue
        if key in MULTI_KEYS:
            config.setdefault(key, []).append(value)
        else:
            config[key] = value
    return config


class ConfigError(ValueError):
    """The uploaded file is not an ML Hub configuration; shown to the user."""


def load_config(data):
    """Settings from an exported configuration, or from a run download (which carries
    its configuration under params.config). Unknown keys and values are dropped by
    parse_state, as for a request."""
    if isinstance(data, dict) and isinstance(data.get("params"), dict):
        data = data["params"].get("config") or data
    if not isinstance(data, dict) or data.get(CONFIG_KEY) != CONFIG_VERSION:
        raise ConfigError(
            "That file is not an ML Hub configuration. Use Export configuration, or a "
            "run download from step 6."
        )
    pairs = []
    for key, value in data.items():
        if key in (CONFIG_KEY, "hp"):
            continue
        values = value if isinstance(value, list) else [value]
        for item in values[:40]:
            if isinstance(item, (str, int, float)):
                pairs.append((key, item))
    hp = data.get("hp") if isinstance(data.get("hp"), dict) else {}
    for key, value in hp.items():
        if isinstance(value, (str, int, float)):
            pairs.append(("hp_" + str(key), value))
    return parse_state(Pairs(pairs))


# --- Predictions
# -----------------------------------------------------------------------


def back_transform(value, how):
    """A prediction in the target's own units, or None if the transform cannot be
    undone (standardise and rank depend on the whole cohort)."""
    if value is None:
        return None
    if how == "none":
        return float(value)
    if how == "log10":
        return float(10**value)
    if how == "sqrt":
        return float(value**2) if value >= 0 else 0.0
    return None


def manual_value(text, how):
    """A typed-in input value with the X transform applied, or None if unusable."""
    try:
        value = float(text)
    except (TypeError, ValueError):
        return None
    if math.isnan(value) or math.isinf(value):
        return None
    if how == "log10":
        return math.log10(value) if value > 0 else None
    if how == "sqrt":
        return math.sqrt(value) if value >= 0 else None
    if how in ("standardise", "rank"):
        return None
    return value
