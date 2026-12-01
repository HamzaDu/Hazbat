"""Presentation figures from the synthetic world only (16:9, 300 dpi PNG and SVG).

    python3 -m scripts.make_talk_figures                  # all five
    python3 -m scripts.make_talk_figures --only severson  # real open Severson cells
    python3 -m scripts.make_talk_figures --only u1 u3     # some of them
    python3 -m scripts.make_talk_figures --refresh-curve  # redo the slow U3 learning curve

Files go to docs/ml-investigation/talk_figures/. Every number comes from the synthetic
world (SYN- rows in the dev database, or files generated in memory), never from
data/real/. Load the world first: python3 -m scripts.load_world --synthetic.
The exception is "severson": the open Severson et al. 2019 cells (cell IDs SEV-B2-...,
loaded with scripts/load_severson.py), marked with their citation.

Colours are the validated reference palette (blue, orange, aqua; light surface). The
heatmaps use its blue-to-red diverging pair with a grey midpoint.
"""

import argparse
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
from matplotlib.colors import LinearSegmentedColormap  # noqa: E402

from core.db import get_connection  # noqa: E402
from scripts.synth import mesys as synth_mesys  # noqa: E402
from scripts.synth.world import make_world  # noqa: E402
from services import ml_c1, ml_u1, ml_u2, ml_u3  # noqa: E402
from services.mesys import parse_mesys_csv  # noqa: E402

OUTPUT_DIR = Path("docs/ml-investigation/talk_figures")
CURVE_CACHE = Path("data/synthetic/u3_learning_curve.json")
SYNTHETIC_COATINGS = "SYN-CAT-9%"
SEVERSON_PREFIX = "SEV-B2"  # the real open Severson cells
HEATMAP_COATING = "SYN-CAT-9006"  # one of the three planted edge-defect coatings
OUTLIER_ROW_PERCENT = 5.0  # a heatmap row this far from the median row is dropped
SMOOTH_POSITIONS = 15  # running mean over matched web positions in the U2 figure

FIGURE_SIZE = (13.333, 7.5)  # 16:9 in inches
DPI = 300
TICK_SIZE = 14
LABEL_SIZE = 16
NOTE_SIZE = 14

# Reference palette, light surface: categorical slots 1 to 3, text and grid tokens
BLUE = "#2a78d6"
ORANGE = "#eb6834"
AQUA = "#1baf7a"
VIOLET = "#7b61c9"  # fourth series (not in the validated palette)
INK = "#0b0b0b"
MUTED = "#52514e"
GRID = "#e3e2de"
SURFACE = "#ffffff"
# Diverging pair: blue and red arms with a grey midpoint (red arm from the red slot)
DIVERGING = ["#1c5cab", "#6da7ec", "#f0efec", "#ee8a89", "#c02f2f"]
# One-hue sequential ramp (blue steps 300 to 700)
SEQUENTIAL = ["#6da7ec", "#3987e5", "#1c5cab", "#104281", "#0d366b"]


def set_style():
    plt.rcParams.update(
        {
            "font.family": "DejaVu Sans",
            "font.size": TICK_SIZE,
            "axes.labelsize": LABEL_SIZE,
            "xtick.labelsize": TICK_SIZE,
            "ytick.labelsize": TICK_SIZE,
            "legend.fontsize": TICK_SIZE,
            "text.color": INK,
            "axes.labelcolor": INK,
            "xtick.color": MUTED,
            "ytick.color": MUTED,
            "axes.edgecolor": MUTED,
            "axes.spines.top": False,
            "axes.spines.right": False,
            "axes.grid": True,
            "grid.color": GRID,
            "grid.linewidth": 1.0,
            "axes.axisbelow": True,
            "figure.facecolor": SURFACE,
            "axes.facecolor": SURFACE,
            "svg.fonttype": "path",
        }
    )


def new_figure(rows=1, cols=1, **kwargs):
    return plt.subplots(rows, cols, figsize=FIGURE_SIZE, **kwargs)


def add_note(fig, text="Synthetic data"):
    """The small 'Synthetic data' note in the bottom-right corner."""
    fig.text(
        0.992,
        0.012,
        text,
        ha="right",
        va="bottom",
        fontsize=NOTE_SIZE,
        color=MUTED,
    )


def save(fig, name, note="Synthetic data"):
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    add_note(fig, note)
    paths = []
    for extension in ("png", "svg"):
        path = OUTPUT_DIR / f"{name}.{extension}"
        fig.savefig(path, dpi=DPI, facecolor=SURFACE)
        paths.append(path)
    plt.close(fig)
    return paths


def read_only_connection():
    return get_connection(read_only=True)


# --- 1. Mesys heatmap -------------------------------------------------------------


def mesys_deviation(data, filename):
    """(cross-web mm, along-web m, % deviation from the coated mean) of one scan.

    Only coated, non-start-up traverses and the coated width are shown, net of the
    bare-foil level, so the colour is the unevenness of the coating itself.
    """
    parsed = parse_mesys_csv(data, filename)
    scan = parsed["scan"]
    start = float(scan["cd_start_mm"])
    step = float(scan["cd_step_mm"])
    foil = float(scan["foil_level"])
    low = float(scan["coated_start_mm"])
    high = float(scan["coated_end_mm"])
    rows = []
    positions = []
    for traverse in parsed["traverses"]:
        if not traverse["in_summary"]:
            continue
        values = []
        for value in traverse["profile"]:
            values.append(np.nan if value is None else float(value))
        rows.append(values)
        positions.append(float(traverse["x_position"]))
    block = np.array(rows)
    cross_web = start + step * np.arange(block.shape[1])
    inside = (cross_web >= low) & (cross_web <= high)
    net = block[:, inside] - foil
    deviation = (net / np.nanmean(net) - 1.0) * 100.0
    along = np.array(positions) - min(positions)
    # Leave out a start-up traverse the parser kept: its row mean is far from the rest
    row_means = np.nanmean(deviation, axis=1)
    typical = np.median(row_means)
    keep = np.abs(row_means - typical) < OUTLIER_ROW_PERCENT
    return cross_web[inside], along[keep], deviation[keep]


def figure_heatmap():
    rendered, _ = synth_mesys.render_world(6)
    pair = rendered[HEATMAP_COATING]
    panels = {}
    for gauge in ("wet", "dry"):
        data, truth = pair[gauge]
        panels[gauge] = mesys_deviation(data, truth["filename"])
    peak = 0.0
    for cross_web, along, deviation in panels.values():
        peak = max(peak, float(np.nanpercentile(np.abs(deviation), 99.5)))
    limit = float(np.ceil(peak))

    cmap = LinearSegmentedColormap.from_list("diverging", DIVERGING)
    cmap.set_bad("#d9d8d3")
    fig = plt.figure(figsize=FIGURE_SIZE)
    grid = fig.add_gridspec(
        1,
        3,
        width_ratios=[1, 1, 0.045],
        left=0.08,
        right=0.93,
        top=0.96,
        bottom=0.14,
        wspace=0.12,
    )
    wet_ax = fig.add_subplot(grid[0, 0])
    dry_ax = fig.add_subplot(grid[0, 1], sharey=wet_ax)
    bar_ax = fig.add_subplot(grid[0, 2])
    axes = [wet_ax, dry_ax]
    image = None
    for ax, gauge in zip(axes, ("wet", "dry"), strict=True):
        cross_web, along, deviation = panels[gauge]
        image = ax.imshow(
            deviation,
            origin="lower",
            aspect="auto",
            interpolation="nearest",
            cmap=cmap,
            vmin=-limit,
            vmax=limit,
            extent=[cross_web[0], cross_web[-1], along[0], along[-1]],
        )
        ax.grid(False)
        ax.set_xlabel("Cross-web position (mm)")
        ax.text(
            0.03,
            0.96,
            gauge.capitalize(),
            transform=ax.transAxes,
            ha="left",
            va="top",
            fontsize=LABEL_SIZE,
            bbox={"facecolor": SURFACE, "edgecolor": "none", "alpha": 0.9, "pad": 4},
        )
    axes[0].set_ylabel("Along-web position (m)")
    dry_ax.tick_params(labelleft=False)
    axes[0].annotate(
        "Edge thickening",
        xy=(panels["wet"][0][4], panels["wet"][1][-1] * 0.5),
        xytext=(panels["wet"][0][12], panels["wet"][1][-1] * 0.5),
        fontsize=NOTE_SIZE,
        va="center",
        bbox={"facecolor": SURFACE, "edgecolor": "none", "alpha": 0.9, "pad": 4},
        arrowprops={"arrowstyle": "->", "color": INK, "linewidth": 1.5},
    )
    colourbar = fig.colorbar(image, cax=bar_ax)
    colourbar.set_label("Deviation from the coated mean (%)", fontsize=LABEL_SIZE)
    colourbar.ax.tick_params(labelsize=TICK_SIZE)
    colourbar.outline.set_visible(False)
    bar_ax.grid(False)
    return save(fig, "1_mesys_heatmap")


# --- 2. U1: edge statistic against Isolation Forest -------------------------------


def defect_coatings():
    found = []
    for run in make_world():
        if run["edge_defect"]:
            found.append(run["coating_id"])
    return found


def figure_u1():
    return draw_u1("2_u1_edge_vs_forest", with_features=False)


def figure_u1_features():
    """A copy of the U1 figure with the Isolation Forest on per-scan features added."""
    return draw_u1("2b_u1_edge_vs_forest_features", with_features=True)


def draw_u1(name, with_features):
    conn = read_only_connection()
    try:
        scans = ml_u1.load_scans(conn, SYNTHETIC_COATINGS)
    finally:
        conn.close()
    answer_key = defect_coatings()
    result = ml_u1.analyse_scans(scans, answer_key)
    gauges = result["score"]["gauges"]
    series = []
    for label, key, colour in (
        ("Edge vs centre statistic", "auc_edge_statistic", BLUE),
        ("Isolation Forest, within scan", "auc_within_forest", ORANGE),
        ("Isolation Forest, pooled", "auc_pooled_forest", AQUA),
    ):
        series.append((label, [gauges["wet"][key], gauges["dry"][key]], colour))
    if with_features:
        found = ml_u1.feature_forest_scores(scans, set(answer_key))
        series.append(
            (
                "Isolation Forest, per-scan features",
                [found["wet"]["auc"], found["dry"]["auc"]],
                VIOLET,
            )
        )
    width = 0.26 if len(series) == 3 else 0.2
    fig, ax = new_figure()
    for index, (label, values, colour) in enumerate(series):
        shift = index - (len(series) - 1) / 2
        offsets = np.arange(2) + shift * (width + 0.02)
        bars = ax.bar(
            offsets, values, width=width, color=colour, label=label, linewidth=0
        )
        for bar, value in zip(bars, values, strict=True):
            ax.text(
                bar.get_x() + bar.get_width() / 2,
                value + 0.015,
                f"{value:.2f}",
                ha="center",
                va="bottom",
                fontsize=NOTE_SIZE,
                color=INK,
                zorder=5,
                bbox={"facecolor": SURFACE, "edgecolor": "none", "pad": 2},
            )
    ax.axhline(0.5, color=MUTED, linestyle="--", linewidth=2, zorder=1)
    ax.text(
        1.5,
        0.515,
        "Random (0.5)",
        ha="right",
        va="bottom",
        fontsize=NOTE_SIZE,
        color=MUTED,
    )
    ax.set_xticks([0, 1])
    ax.set_xticklabels(["Wet scans", "Dry scans"])
    ax.set_xlim(-0.6, 1.6)
    ax.set_ylim(0, 1.12)
    ax.set_ylabel("AUC: edge-defect scan vs other scans")
    ax.grid(axis="x", visible=False)
    fig.legend(
        *ax.get_legend_handles_labels(),
        loc="lower center",
        ncol=len(series) if len(series) == 3 else 2,
        frameon=False,
        bbox_to_anchor=(0.45, 0.01),
    )
    bottom = 0.17 if len(series) == 3 else 0.22
    fig.subplots_adjust(left=0.09, right=0.98, top=0.96, bottom=bottom)
    return save(fig, name)


# --- 3. U2: wet against dry, one line per coating ---------------------------------


def figure_u2():
    conn = read_only_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT DISTINCT coating_id FROM tbl_coating_scan "
            "WHERE coating_id LIKE %s ORDER BY coating_id",
            (SYNTHETIC_COATINGS,),
        )
        ids = []
        for row in cur.fetchall():
            ids.append(row[0])
        cur.close()
        coatings = []
        for coating_id in ids:
            loaded = ml_u2.load_coating(coating_id, "summary", conn)
            if loaded is not None:
                coatings.append((coating_id, loaded[0], loaded[1]))
        solids = ml_u2.load_solids(ids, conn)
    finally:
        conn.close()
    table = ml_u2.build_table(coatings)

    low = min(solids.values())
    high = max(solids.values())
    cmap = LinearSegmentedColormap.from_list("sequential", SEQUENTIAL)
    fig, ax = new_figure()
    for coating_id in ids:
        part = table[table["coating"] == coating_id].sort_values("x")
        if len(part) < SMOOTH_POSITIONS or coating_id not in solids:
            continue
        # A running mean along the web, so each coating is one readable line
        wet = part["wet_avg"].rolling(SMOOTH_POSITIONS, center=True).mean().dropna()
        dry = part["dry_avg"].rolling(SMOOTH_POSITIONS, center=True).mean().dropna()
        shade = (solids[coating_id] - low) / (high - low)
        ax.plot(
            wet,
            dry,
            color=cmap(shade),
            linewidth=2.5,
            solid_capstyle="round",
        )
    fig.text(
        0.01,
        0.012,
        f"Each line: running mean of {SMOOTH_POSITIONS} matched web positions",
        ha="left",
        va="bottom",
        fontsize=NOTE_SIZE,
        color=MUTED,
    )
    ax.set_xlabel("Wet traverse average (gauge units)")
    ax.set_ylabel("Dry traverse average (gauge units)")
    mappable = plt.cm.ScalarMappable(cmap=cmap, norm=plt.Normalize(vmin=low, vmax=high))
    colourbar = fig.colorbar(mappable, ax=ax, pad=0.02, fraction=0.04)
    colourbar.set_label("Solids fraction (one line per coating)", fontsize=LABEL_SIZE)
    colourbar.ax.tick_params(labelsize=TICK_SIZE)
    colourbar.outline.set_visible(False)
    fig.subplots_adjust(left=0.1, right=0.93, top=0.96, bottom=0.14)
    return save(fig, "3_u2_wet_vs_dry")


# --- 4. U3 learning curve ---------------------------------------------------------


def load_curve(refresh):
    """The learning curve (200 draws per size, as in the report). It takes about ten
    minutes, so it is cached in data/synthetic/ after the first run."""
    if CURVE_CACHE.exists() and not refresh:
        return json.loads(CURVE_CACHE.read_text())
    conn = read_only_connection()
    try:
        table = ml_u3.load_table(conn, "SYN-CAT-")
    finally:
        conn.close()
    curve = ml_u3.learning_curve(table)
    CURVE_CACHE.parent.mkdir(parents=True, exist_ok=True)
    CURVE_CACHE.write_text(json.dumps(curve))
    return curve


def draw_u3_top(ax, sizes, found, sign):
    """The top panel: share of draws that find the planted effect."""
    ax.plot(
        sizes,
        found,
        color=BLUE,
        marker="o",
        markersize=9,
        linewidth=2.5,
        label="Knead energy ranked top",
    )
    ax.plot(
        sizes,
        sign,
        color=ORANGE,
        marker="s",
        markersize=9,
        linewidth=2.5,
        label="Knead energy has the right sign",
    )
    ax.axhline(80, color=MUTED, linestyle=":", linewidth=2)
    ax.set_ylim(0, 105)
    ax.set_ylabel("Share of draws (%)")
    ax.legend(loc="lower right", frameon=False)


def figure_u3(refresh):
    curve = load_curve(refresh)
    sizes = []
    found = []
    sign = []
    median = []
    low = []
    high = []
    baseline = []
    for row in curve:
        n = row["n"]
        sizes.append(n)
        found.append(row["share_found"] * 100)
        sign.append(row["share_right_sign"] * 100)
        median.append(row["median_r2"])
        low.append(row["q25_r2"])
        high.append(row["q75_r2"])
        # Leave-one-out R2 of a model that always predicts the training mean
        baseline.append(1.0 - (n / (n - 1)) ** 2)

    fig, (top, bottom) = new_figure(2, 1, sharex=True)
    draw_u3_top(top, sizes, found, sign)

    bottom.fill_between(sizes, low, high, color=BLUE, alpha=0.18, linewidth=0)
    bottom.plot(
        sizes,
        median,
        color=BLUE,
        marker="o",
        markersize=9,
        linewidth=2.5,
        label="Model, median held-out R² (band: middle half of draws)",
    )
    bottom.plot(
        sizes,
        baseline,
        color=MUTED,
        linestyle="--",
        linewidth=2.5,
        label="Baseline: always predict the mean",
    )
    bottom.axhline(0, color=INK, linewidth=1)
    bottom.set_ylabel("Held-out R²")
    bottom.set_xlabel("Number of runs used")
    bottom.set_xticks(sizes)
    bottom.legend(loc="lower right", frameon=False)
    fig.subplots_adjust(left=0.1, right=0.98, top=0.97, bottom=0.12, hspace=0.12)
    paths = save(fig, "4_u3_learning_curve")

    # Slide version: the top panel only, with its own x-axis
    slide, ax = new_figure()
    draw_u3_top(ax, sizes, found, sign)
    ax.set_xlabel("Number of runs used")
    ax.set_xticks(sizes)
    slide.subplots_adjust(left=0.1, right=0.98, top=0.97, bottom=0.12)
    return paths + save(slide, "4b_u3_learning_curve_slide")


# --- 5. C1: predicted against actual cycle life -----------------------------------


def figure_c1():
    cells = ml_c1.load_cells("severson_2019")
    cells = cells[~cells["cell_id"].str.startswith(SEVERSON_PREFIX)]  # real: severson
    for cell_id in cells["cell_id"]:
        if not str(cell_id).startswith("SYN-SEV"):
            raise SystemExit(f"{cell_id} is not a synthetic cell; stopping.")
    table = ml_c1.training_table(cells)
    result = ml_c1.train_and_score(table)
    actual = np.array(result["scatter"]["actual"])
    predicted = np.array(result["scatter"]["predicted"])
    if actual.max() < 20:  # stored as log cycles
        actual = np.exp(actual)
        predicted = np.exp(predicted)
    score = result["score"][result["model_name"]]

    low = float(min(actual.min(), predicted.min())) * 0.9
    high = float(max(actual.max(), predicted.max())) * 1.05
    fig, ax = new_figure()
    ax.plot([low, high], [low, high], color=MUTED, linestyle="--", linewidth=2)
    ax.scatter(actual, predicted, s=70, color=BLUE, edgecolor=SURFACE, linewidth=1.2)
    ax.set_xlim(low, high)
    ax.set_ylim(low, high)
    ax.set_aspect("equal", adjustable="box")
    ax.set_xlabel("Actual cycle life (cycles to 80 % capacity)")
    ax.set_ylabel("Predicted cycle life (cycles)")
    ax.text(
        high * 0.97,
        low + (high - low) * 0.02,
        "Perfect prediction (y = x)",
        ha="right",
        va="bottom",
        fontsize=NOTE_SIZE,
        color=MUTED,
        rotation=0,
    )
    fig.subplots_adjust(left=0.1, right=0.6, top=0.96, bottom=0.14)
    fig.text(
        0.64,
        0.5,
        "Each dot is a cell predicted by a\n"
        "model that never saw it\n"
        "(leave one cell out)\n\n"
        f"{result['model_name']}\n"
        f"Mean error {score['percent_error']:.1f} %",
        ha="left",
        va="center",
        fontsize=LABEL_SIZE,
        color=INK,
        linespacing=1.4,
    )
    return save(fig, "5_c1_predicted_vs_actual")


# --- 6. C1 on the real Severson cells ---------------------------------------------


SEVERSON_CITATION = (
    "Open data: Severson et al., Nature Energy 4, 383-391 (2019), "
    "doi:10.1038/s41560-019-0356-8"
)


def figure_severson():
    cells = ml_c1.load_cells("severson_2019")
    cells = cells[cells["cell_id"].str.startswith(SEVERSON_PREFIX)]
    table = ml_c1.training_table(cells.reset_index(drop=True))
    result = ml_c1.train_and_score(table, model_name=ml_c1.ELASTIC_NET)
    actual = np.exp(np.array(result["scatter"]["actual"]))
    predicted = np.exp(np.array(result["scatter"]["predicted"]))
    score = result["score"][result["model_name"]]
    baseline = result["score"]["Dummy"]
    tree = result["score"][ml_c1.BOOSTED_TREE]

    low = float(min(actual.min(), predicted.min())) * 0.9
    high = float(max(actual.max(), predicted.max())) * 1.05
    fig, ax = new_figure()
    ax.plot([low, high], [low, high], color=MUTED, linestyle="--", linewidth=2)
    ax.scatter(actual, predicted, s=70, color=BLUE, edgecolor=SURFACE, linewidth=1.2)
    ax.set_xlim(low, high)
    ax.set_ylim(low, high)
    ax.set_aspect("equal", adjustable="box")
    ax.set_xlabel("Actual cycle life (cycles to 80 % capacity)")
    ax.set_ylabel("Predicted cycle life (cycles)")
    ax.text(
        high * 0.97,
        low + (high - low) * 0.02,
        "Perfect prediction (y = x)",
        ha="right",
        va="bottom",
        fontsize=NOTE_SIZE,
        color=MUTED,
    )
    fig.subplots_adjust(left=0.1, right=0.6, top=0.96, bottom=0.14)
    fig.text(
        0.64,
        0.5,
        f"{len(table)} real cells, each predicted\n"
        "by a model that never saw it\n"
        "(leave one cell out)\n\n"
        f"{result['model_name']}\n"
        f"Mean error {score['percent_error']:.1f} %, R\u00b2 {score['r2']:.2f}\n"
        f"Baseline (mean life): R\u00b2 {baseline['r2']:.2f}\n"
        f"Boosted tree, for comparison: R\u00b2 {tree['r2']:.2f}",
        ha="left",
        va="center",
        fontsize=LABEL_SIZE,
        color=INK,
        linespacing=1.4,
    )
    return save(fig, "6_c1_severson_real", SEVERSON_CITATION)


# --- Main -------------------------------------------------------------------------


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--only",
        nargs="+",
        choices=("heatmap", "u1", "u1features", "u2", "u3", "c1", "severson"),
        help="make only these figures",
    )
    parser.add_argument(
        "--refresh-curve",
        action="store_true",
        help="recompute the U3 learning curve instead of using the cached one",
    )
    args = parser.parse_args(argv)
    wanted = args.only or ["heatmap", "u1", "u2", "u3", "c1"]

    set_style()
    makers = {
        "heatmap": figure_heatmap,
        "u1": figure_u1,
        "u1features": figure_u1_features,
        "u2": figure_u2,
        "u3": lambda: figure_u3(args.refresh_curve),
        "c1": figure_c1,
        "severson": figure_severson,
    }
    for name in wanted:
        for path in makers[name]():
            print(f"wrote {path}")


if __name__ == "__main__":
    main()
