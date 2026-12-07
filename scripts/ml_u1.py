#!/usr/bin/env python3
# Model U1: uniformity metrics and scan anomaly detection (services/ml_u1.py).
#   Synthetic: the coatings SYN-CAT-9001.. are scored against the planted edge defect
#   and the run is saved in the model registry. Figures go to
#   docs/ml-investigation/figures/u1_*.png.
#   Real: REAL-CAT-% scans. No answer key, so only the detectors run. Figures go to
#   data/real/figures/u1_*.png, numbers go to data/real/cards_real/u1.md only.
#   python3 -m scripts.ml_u1 [--only synthetic|real] [--dry-run]

import argparse
from pathlib import Path

import matplotlib

matplotlib.use("Agg")  # files only, no window

import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402

from core.db import get_connection  # noqa: E402
from scripts.train_cycle_life import code_version  # noqa: E402
from services import ml_u1  # noqa: E402
from services.model_registry import record_run  # noqa: E402

SYNTHETIC_LIKE = "SYN-CAT-9%"
REAL_LIKE = "REAL-CAT-%"
# The answer key: planted effect 4 (docs/ml-investigation/PLANTED.md), zero-based runs.
DEFECT_COATINGS = ("SYN-CAT-9006", "SYN-CAT-9015", "SYN-CAT-9024")
SYNTHETIC_FIGURES = Path("docs/ml-investigation/figures")
REAL_FIGURES = Path("data/real/figures")
REAL_CARD = Path("data/real/cards_real/u1.md")
BLUE = "#2a6fb0"
ORANGE = "#d9822b"
GREY = "#8a8f98"


def load(like):
    conn = get_connection(read_only=True)
    try:
        return ml_u1.load_scans(conn, like)
    finally:
        conn.close()


def tidy(ax):
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)


def save(fig, folder, name):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    fig.savefig(path, dpi=150, bbox_inches="tight")
    plt.close(fig)
    print(f"  figure {path}")


def fig_auc(score, folder):
    """AUC of each detector for each gauge against random scores."""
    names = [
        ("auc_pooled_forest", "Pooled forest"),
        ("auc_edge_detector", "Edge detector"),
        ("auc_edge_statistic", "Edge statistic"),
        ("auc_within_forest", "Within-scan forest"),
        ("auc_control_chart", "Control chart"),
    ]
    fig, axes = plt.subplots(1, 2, figsize=(8, 3.6), sharey=True)
    for ax, gauge in zip(axes, ("wet", "dry"), strict=True):
        block = score["gauges"].get(gauge)
        if block is None:
            continue
        values = [block[key] for key, _ in names]
        positions = np.arange(len(names))
        ax.bar(positions, values, color=BLUE, width=0.6)
        ax.axhline(block["auc_random"], color=GREY, linestyle="--")
        ax.text(
            len(names) - 0.5,
            block["auc_random"] + 0.02,
            "random",
            color=GREY,
            ha="right",
        )
        ax.set_xticks(positions)
        ax.set_xticklabels([label for _, label in names], rotation=25, ha="right")
        ax.set_title(
            f"{gauge.capitalize()} scans ({block['defect_scans']} of "
            f"{block['scans']} have the edge defect)",
            fontsize=10,
        )
        ax.set_ylim(0, 1.05)
        tidy(ax)
    axes[0].set_ylabel("AUC, defect scan vs not")
    save(fig, folder, "u1_auc.png")


def fig_ranked(score, folder):
    """Pooled-forest flag share per scan, ranked, defect scans in orange."""
    fig, axes = plt.subplots(1, 2, figsize=(8, 3.6), sharey=True)
    for ax, gauge in zip(axes, ("wet", "dry"), strict=True):
        block = score["gauges"].get(gauge)
        if block is None:
            continue
        order = np.argsort(block["pooled"])[::-1]
        shares = np.array(block["pooled"])[order] * 100
        labels = np.array(block["labels"])[order]
        colours = [ORANGE if x else BLUE for x in labels]
        ax.bar(np.arange(len(shares)), shares, color=colours)
        marks = np.flatnonzero(labels)
        ax.scatter(
            marks,
            np.zeros(len(marks)),
            marker="^",
            s=60,
            color=ORANGE,
            clip_on=False,
            zorder=3,
        )
        ax.set_title(gauge.capitalize(), fontsize=10)
        ax.set_xlabel("Scans, most flagged first")
        tidy(ax)
    axes[0].set_ylabel("Traverses flagged (%)")
    axes[1].text(
        0.97,
        0.9,
        "orange triangles: planted edge defect",
        color=ORANGE,
        transform=axes[1].transAxes,
        ha="right",
    )
    save(fig, folder, "u1_ranked_scans.png")


def fig_position(per_scan, folder, defect, name):
    """Mean signed shape departure from the pool at each cross-web position."""
    fig, axes = plt.subplots(1, 2, figsize=(8, 3.6), sharey=True)
    for ax, gauge in zip(axes, ("wet", "dry"), strict=True):
        items = [s for s in per_scan if s["gauge"] == gauge and "pooled_signed" in s]
        if not items:
            continue
        cd = items[0]["cd"]
        x = cd - cd.min()
        for flag, colour, label in (
            (True, ORANGE, "edge defect"),
            (False, BLUE, "others"),
        ):
            rows = [
                s["pooled_signed"] for s in items if (s["coating_id"] in defect) == flag
            ]
            if rows:
                ax.plot(x, np.mean(rows, axis=0), color=colour, label=label)
        ax.set_title(gauge.capitalize(), fontsize=10)
        ax.set_xlabel("Position across the coating (mm)")
        ax.legend(frameon=False)
        tidy(ax)
    axes[0].set_ylabel("Mean shape minus pool median (%)")
    save(fig, folder, name)


def synthetic_run(dry_run, only_figures=False):
    scans = load(SYNTHETIC_LIKE)
    print(f"synthetic: {len(scans)} scans")
    result = ml_u1.analyse_scans(scans, DEFECT_COATINGS)
    standard = ml_u1.to_standard(result)
    score = result["score"]
    for gauge, block in score["gauges"].items():
        print(
            f"  {gauge}: edge detector AUC {block['auc_edge_detector']:.3f}, "
            f"pooled forest AUC {block['auc_pooled_forest']:.3f}, "
            f"edge statistic {block['auc_edge_statistic']:.3f}, "
            f"within-scan forest {block['auc_within_forest']:.3f}, "
            f"control chart {block['auc_control_chart']:.3f}, "
            f"random {block['auc_random']:.3f}"
        )
    fig_auc(score, SYNTHETIC_FIGURES)
    fig_ranked(score, SYNTHETIC_FIGURES)
    fig_position(
        result["per_scan"], SYNTHETIC_FIGURES, DEFECT_COATINGS, "u1_position.png"
    )
    summarise_synthetic(result)
    if not dry_run:
        params = {
            "edge_mm": ml_u1.EDGE_MM,
            "contamination": ml_u1.CONTAMINATION,
            "n_trees": ml_u1.N_TREES,
            "max_pool_rows": ml_u1.MAX_POOL_ROWS,
        }
        source = f"synthetic world: {len(scans)} scans of SYN-CAT-9001.."
        run_id = record_run(standard, params, source, code_version())
        print(f"  saved as run {run_id}")
    return result


def summarise_synthetic(result):
    """Plain numbers for the model card: shares, agreement, edge share."""
    for group, test in (("defect", True), ("others", False)):
        items = [
            s
            for s in result["per_scan"]
            if (s["coating_id"] in DEFECT_COATINGS) == test
        ]
        if not items:
            continue
        print(f"  {group}: {len(items)} scans")
        print(
            f"    pooled flag share {np.mean([s['pooled_share'] for s in items]):.3f}"
            f", within-scan {np.mean([s['forest_share'] for s in items]):.3f}"
            f", control chart {np.mean([s['chart_share'] for s in items]):.3f}"
        )
        edge_shares = [
            s["pooled_edge_share"] for s in items if s["pooled_edge_share"] is not None
        ]
        print(
            f"    edge/centre deviation ratio {np.mean(edge_shares):.3f}, "
            f"edge statistic {np.mean([s['edge_statistic'] for s in items]):.2f} %"
        )
        agree = [s["agreement"]["agree"] for s in items]
        print(f"    detector agreement {np.mean(agree):.3f}")
    for pair in result["wet_dry"][:0]:
        print(pair)


def real_run(dry_run):
    scans = load(REAL_LIKE)
    print(f"real: {len(scans)} scans")
    if not scans:
        print("  skipped: no REAL-CAT scans")
        return None
    per_scan = []
    kept = []
    for scan in scans:
        try:
            per_scan.append(ml_u1.analyse_scan(scan))
            kept.append(scan)
        except ml_u1.ModelError as e:
            print(f"  skipped scan: {e}")
    if not per_scan:
        return None
    write_real(per_scan, kept)
    if not dry_run:
        standard = real_standard(per_scan)
        source = f"real: {len(per_scan)} scans of REAL-CAT coatings (detectors only)"
        run_id = record_run(standard, {}, source, code_version())
        print(f"  saved as run {run_id}")
    return per_scan


def real_standard(per_scan):
    """A run with no score: the detectors have no answer key on real data."""
    return {
        "data_type": "mesys",
        "model": "Isolation Forest + control chart",
        "target": "Traverse departs from its own scan (no answer key)",
        "unit": "traverses",
        "split_method": "Fitted per scan, no held-out score",
        "features": ["normalised profile shape", "lane average vs limits"],
        "n_groups": len({s["coating_id"] for s in per_scan}),
        "n_train": None,
        "n_test": int(sum(s["usable"] for s in per_scan)),
        "metric_name": "No score (unsupervised, no answer key)",
        "metric": None,
        "baseline_metric": None,
        "r2": None,
        "baseline_r2": None,
        "importance": [],
        "scatter": {"actual": [], "predicted": []},
        "metrics": {"scans": len(per_scan)},
        "note": "Real scans: detectors only, nothing to score against.",
    }


def write_real(per_scan, scans):
    """Real figures and the real card (numbers allowed here, in data/real/ only)."""
    lines = ["# U1 real-data results (gitignored; numbers allowed here)", ""]
    for item in per_scan:
        lines.append(
            f"## scan {item['scan_id']} ({item['coating_id']}, {item['gauge']})"
        )
        lines.append(
            f"- traverses {item['traverses']}, start-up {item['startup_share']:.2f}, "
            f"usable {item['usable']}"
        )
        lines.append(
            f"- flagged: forest {item['forest_share']:.3f}, control chart "
            f"{item['chart_share']:.3f}, alarm {item['alarm_share']:.3f}"
        )
        lines.append(
            f"- start-up traverses in the fit {item['startup_in_fit']}, share of "
            f"those flagged by the forest {item['startup_flagged_share']}"
        )
        lines.append(f"- agreement {item['agreement']}")
        lines.append(
            f"- edge statistic {item['edge_statistic']:.2f} %, edge share of "
            f"within-scan deviation {item['within_edge_share']}"
        )
        lines.append("")
    REAL_CARD.parent.mkdir(parents=True, exist_ok=True)
    REAL_CARD.write_text("\n".join(lines))
    print(f"  card {REAL_CARD}")
    fig, axes = plt.subplots(len(scans), 1, figsize=(8, 3 * len(scans)), squeeze=False)
    for ax, item, scan in zip(axes[:, 0], per_scan, scans, strict=True):
        shapes, rows, cd = ml_u1.shape_table(scan)
        flagged = np.array(item["forest_flags"], dtype=bool)
        ax.plot(cd - cd.min(), np.median(shapes, axis=0), color=BLUE, label="median")
        for shape in shapes[flagged][:15]:
            ax.plot(cd - cd.min(), shape, color=ORANGE, alpha=0.4)
        ax.set_title(f"{item['gauge']} scan: flagged shapes", fontsize=10)
        tidy(ax)
    save(fig, REAL_FIGURES, "u1_real_shapes.png")


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", choices=("synthetic", "real"))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    if args.only != "real":
        try:
            synthetic_run(args.dry_run)
        except ml_u1.ModelError as e:
            print(f"  skipped: {e}")
    if args.only != "synthetic":
        real_run(args.dry_run)


if __name__ == "__main__":
    main()
