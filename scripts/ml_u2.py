#!/usr/bin/env python3
# Model U2, wet to dry prediction (services/ml_u2.py), on the loaded Mesys scans.
#   Synthetic: every SYN-CAT-* coating, grouped by coating; recorded in the registry.
#   Real: REAL-CAT-0001, blocked folds along the web; recorded in the registry, with
#   figures and a card (numbers included) under data/real/ only. Nothing real is
#   printed.
#   python3 -m scripts.ml_u2

from pathlib import Path

import matplotlib

matplotlib.use("Agg")  # files only, no window

import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402

from core.db import get_connection  # noqa: E402
from scripts.train_cycle_life import code_version  # noqa: E402
from services import ml_u2  # noqa: E402
from services.mixing_model import ModelError  # noqa: E402
from services.model_registry import record_run  # noqa: E402

SYNTHETIC_PREFIX = "SYN-CAT-"
REAL_COATING = "REAL-CAT-0001"  # placeholder ID
SYNTHETIC_FIGURES = Path("docs/ml-investigation/figures")
REAL_FIGURES = Path("data/real/figures")
REAL_CARD = Path("data/real/cards_real/u2.md")
SYNTHETIC_SOURCE = "synthetic world, 30 coatings, SYN-CAT-9001..."
REAL_SOURCE = "real, one wet and dry session"

# Palette from the dataviz skill (light surface)
SURFACE = "#fcfcfb"
TEXT = "#0b0b0b"
MUTED = "#52514e"
BLUE = "#2a78d6"
GREY = "#8a8985"


def new_figure():
    fig, ax = plt.subplots(figsize=(5.0, 3.8), facecolor=SURFACE)
    ax.set_facecolor(SURFACE)
    ax.spines[["top", "right"]].set_visible(False)
    ax.tick_params(colors=MUTED)
    return fig, ax


def label_axes(ax, xlabel, ylabel, title):
    ax.set_xlabel(xlabel, color=MUTED)
    ax.set_ylabel(ylabel, color=MUTED)
    ax.set_title(title, color=TEXT, fontsize=10, loc="left")


def save(fig, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.tight_layout()
    fig.savefig(path, dpi=200, facecolor=SURFACE)
    plt.close(fig)


def plot_predicted(result, path, title):
    actual = np.array(result["scatter"]["actual"])
    predicted = np.array(result["scatter"]["predicted"])
    fig, ax = new_figure()
    ax.scatter(actual, predicted, s=8, alpha=0.5, color=BLUE, linewidths=0)
    low = min(actual.min(), predicted.min())
    high = max(actual.max(), predicted.max())
    ax.plot([low, high], [low, high], color=GREY, linewidth=1, label="perfect")
    label_axes(ax, "Measured dry average", "Predicted (held out)", title)
    ax.legend(frameon=False, labelcolor=MUTED)
    save(fig, path)


def plot_importance(result, path, title):
    fig, ax = new_figure()
    names = [i["feature"] for i in result["importance"]]
    values = [i["value"] for i in result["importance"]]
    ax.barh(names, values, color=BLUE)
    label_axes(ax, "Permutation importance (R2 drop)", "", title)
    save(fig, path)


def plot_ratio(fit, path):
    fig, ax = new_figure()
    ax.scatter(fit["solids"], fit["ratio"], s=22, color=BLUE)
    line = np.array([min(fit["solids"]), max(fit["solids"])])
    ax.plot(line, 0.95 * line, color=GREY, linewidth=1, label="planted: 0.95 x solids")
    label_axes(
        ax, "Solids fraction", "Dry / wet mean ratio", "Dry/wet ratio by coating"
    )
    ax.legend(frameon=False, labelcolor=MUTED)
    save(fig, path)


def plot_along_web(table, path):
    fig, ax = new_figure()
    ax.plot(table["x"], table["wet_avg"], color=BLUE, linewidth=1.2, label="wet")
    ax.plot(table["x"], table["dry_avg"], color=GREY, linewidth=1.2, label="dry")
    label_axes(
        ax, "Web position (xPosition)", "Traverse average", "Wet and dry along the web"
    )
    ax.legend(frameon=False, labelcolor=MUTED)
    save(fig, path)


def show(label, result):
    print(
        f"  {label}: {result['model']}, MAE {result['metric']:.3f} "
        f"(baseline {result['baseline_metric']:.3f}), R2 {result['r2']:.3f} "
        f"(baseline {result['baseline_r2']:.3f}), {result['n_groups']} coatings, "
        f"{result['n_test']} rows"
    )


def load_all(conn, ids, mode):
    coatings = []
    for coating_id in ids:
        loaded = ml_u2.load_coating(coating_id, mode, conn)
        if loaded is not None:
            coatings.append((coating_id, loaded[0], loaded[1]))
    return coatings


def run_synthetic(conn, version):
    cur = conn.cursor()
    cur.execute(
        "SELECT DISTINCT coating_id FROM tbl_coating_scan "
        "WHERE coating_id LIKE %s ORDER BY coating_id",
        (SYNTHETIC_PREFIX + "%",),
    )
    ids = [r[0] for r in cur.fetchall()]
    cur.close()
    table = ml_u2.build_table(load_all(conn, ids, "summary"))
    result = ml_u2.train_and_score(table)
    drying = ml_u2.drying_summary(table)
    within = ml_u2.within_coating_scores(table)
    solids = ml_u2.load_solids(ids, conn)
    fit = ml_u2.ratio_vs_solids(drying["per_coating"], solids)
    result["metrics"].update(
        {
            "median_wet_spread_pct": drying["median_wet_spread_pct"],
            "median_dry_spread_pct": drying["median_dry_spread_pct"],
            "median_residual_spread_pct": drying["median_residual_spread_pct"],
            "ratio_solids_r": fit["r"],
            "within_coating": within,
            "rows": len(table),
        }
    )
    run_id = record_run(
        result,
        params={"mode": "summary", "tolerance": ml_u2.POSITION_TOLERANCE},
        data_source=SYNTHETIC_SOURCE,
        code_version=version,
    )
    print(f"Synthetic (run {run_id}):")
    show("grouped by coating", result)
    print(
        f"  spread %: wet {drying['median_wet_spread_pct']:.2f}, "
        f"dry {drying['median_dry_spread_pct']:.2f}, "
        f"dry after wet {drying['median_residual_spread_pct']:.2f}"
    )
    print(
        f"  within coating: MAE {within['median_mae']:.3f} "
        f"(baseline {within['median_baseline_mae']:.3f}), R2 {within['median_r2']:.3f}"
    )
    print(f"  ratio vs solids: r {fit['r']:.3f}, slope {fit['slope']:.3f}")
    plot_predicted(
        result,
        SYNTHETIC_FIGURES / "u2_pred_vs_actual.png",
        "Wet to dry, held-out coatings",
    )
    plot_importance(
        result, SYNTHETIC_FIGURES / "u2_importance.png", "Feature importance"
    )
    plot_ratio(fit, SYNTHETIC_FIGURES / "u2_ratio_vs_solids.png")


def real_lines(mode, table, result, drying):
    lines = [
        f"## Rows: {mode}",
        f"- Matched positions: {len(table)}",
        f"- Model: {result['model']}; split: {result['split_method']}",
        f"- MAE {result['metric']:.4f} (baseline {result['baseline_metric']:.4f})",
        f"- R2 {result['r2']:.4f} (baseline {result['baseline_r2']:.4f})",
        "- Candidates: " + str(result["metrics"]["candidates"]),
        "- Importance: " + str(result["importance"]),
    ]
    if drying is not None:
        one = next(iter(drying["per_coating"].values()))
        lines += [
            (
                f"- Wet spread {one['wet_spread_pct']:.3f} %, dry spread "
                f"{one['dry_spread_pct']:.3f} %, dry spread after wet "
                f"{one['residual_spread_pct']:.3f} %"
            ),
            f"- Dry/wet ratio {one['ratio']:.4f}, slope {one['slope']:.4f}",
        ]
    return lines


def run_real(conn, version):
    card = ["# U2 real results (numbers; do not commit)", ""]
    for mode in ml_u2.ROW_MODES:
        loaded = ml_u2.load_coating(REAL_COATING, mode, conn)
        if loaded is None:
            print("Real: no wet and dry pair found.")
            return
        table = ml_u2.build_table([(REAL_COATING, loaded[0], loaded[1])])
        try:
            result = ml_u2.train_and_score(table)
        except ModelError as error:
            print(f"Real ({mode}): {error}")
            card += [f"## Rows: {mode}", f"- Not scored: {error}", ""]
            continue
        drying = None
        try:
            drying = ml_u2.drying_summary(table)
            result["metrics"]["median_residual_spread_pct"] = drying[
                "median_residual_spread_pct"
            ]
        except ModelError:
            pass
        result["metrics"]["rows"] = len(table)
        run_id = record_run(
            result,
            params={"mode": mode, "tolerance": ml_u2.POSITION_TOLERANCE},
            data_source=f"{REAL_SOURCE} ({mode} rows)",
            code_version=version,
        )
        print(
            f"Real ({mode}): recorded as run {run_id}; "
            f"beats baseline: {result['metric'] < result['baseline_metric']}"
        )
        card += real_lines(mode, table, result, drying) + [""]
        plot_predicted(
            result, REAL_FIGURES / f"u2_real_pred_vs_actual_{mode}.png", f"Real, {mode}"
        )
        plot_along_web(table.sort_values("x"), REAL_FIGURES / f"u2_real_web_{mode}.png")
    REAL_CARD.parent.mkdir(parents=True, exist_ok=True)
    REAL_CARD.write_text("\n".join(card) + "\n")


def main():
    version = code_version()
    conn = get_connection(read_only=True)
    try:
        run_synthetic(conn, version)
        run_real(conn, version)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
