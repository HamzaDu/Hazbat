#!/usr/bin/env python3
# Model M1 (mixer power) on the synthetic world and on the real mixer file.
#   Synthetic: the 30 logs from scripts.synth.mixer, in memory.
#   Real: the file in data/real/mixer/. Scores are recorded; nothing real is printed.
#   Figures: synthetic to docs/ml-investigation/figures/, real to data/real/figures/.
#   python3 -m scripts.ml_m1 [--dry-run]

import argparse
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

from scripts.load_world import mixer_csv_to_xlsx  # noqa: E402
from scripts.synth.mixer import make_files  # noqa: E402
from scripts.train_cycle_life import code_version  # noqa: E402
from services.mixing import find_stages, parse_mixer_xlsx  # noqa: E402
from services.mixing_model import ModelError, make_model  # noqa: E402
from services.ml_m1 import score_m1  # noqa: E402
from services.model_registry import mixing_to_standard, record_run  # noqa: E402

REAL_DIR = Path("data/real/mixer")
SYNTH_FIGURES = Path("docs/ml-investigation/figures")
REAL_FIGURES = Path("data/real/figures")
REAL_CARDS = Path("data/real/cards_real")
BLUE = "#2a6fb0"
GREY = "#8a8f98"
ORANGE = "#d9822b"


def runs_from_files(files):
    """(mixing_id, log, stages) tuples from {mixing_id: xlsx bytes}."""
    runs = []
    for mixing_id, data in files.items():
        _, log = parse_mixer_xlsx(data)
        runs.append((mixing_id, log, find_stages(log)))
    return runs


def real_runs():
    paths = sorted(REAL_DIR.glob("*.csv"))
    if not paths:
        raise ModelError(f"No real mixer file in {REAL_DIR}/")
    files = {}
    for index, path in enumerate(paths, start=1):
        files[f"REAL-{index}"] = mixer_csv_to_xlsx(path)
    return runs_from_files(files)


def style_axes(ax):
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.grid(alpha=0.25)


def draw_scatter(scores, title, path):
    """Held-out predicted against actual power, stage-wise."""
    stage = scores["stage_wise"]["scatter"]
    fig, ax = plt.subplots(figsize=(5.5, 5))
    ax.scatter(stage["actual"], stage["predicted"], s=8, alpha=0.5, color=BLUE)
    top = max(max(stage["actual"]), max(stage["predicted"]))
    ax.plot([0, top], [0, top], color=GREY, linestyle="--", label="perfect")
    ax.set_xlabel("Actual total power (W)")
    ax.set_ylabel("Predicted total power (W)")
    ax.set_title(title)
    ax.legend(frameon=False)
    style_axes(ax)
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)


def draw_importance(scores, title, path):
    importance = scores["stage_wise"]["importance"]
    names = [item["feature"] for item in importance]
    values = [item["value"] for item in importance]
    fig, ax = plt.subplots(figsize=(6, 3.5))
    ax.barh(names, values, color=BLUE)
    ax.set_xlabel("Permutation importance (drop in R squared)")
    ax.set_title(title)
    style_axes(ax)
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)


def draw_compare(scores, title, path):
    """MAE of the model and of the baseline, stage-wise and run-wise."""
    stage = scores["stage_wise"]
    labels = ["Leave one stage out"]
    model = [stage["mae_w"]]
    dummy = [stage["baseline_mae_w"]]
    if scores["run_wise"]:
        labels.append("Leave one run out")
        model.append(scores["run_wise"]["mae_w"])
        dummy.append(scores["run_wise"]["baseline_mae_w"])
    positions = list(range(len(labels)))
    fig, ax = plt.subplots(figsize=(6, 4))
    ax.bar(
        [p - 0.2 for p in positions], model, 0.4, color=BLUE, label="Gradient boosting"
    )
    ax.bar(
        [p + 0.2 for p in positions], dummy, 0.4, color=GREY, label="Baseline (mean)"
    )
    ax.set_xticks(positions)
    ax.set_xticklabels(labels)
    ax.set_ylabel("Mean absolute error (W)")
    ax.set_title(title)
    ax.legend(frameon=False)
    style_axes(ax)
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)


def draw_per_run(scores, path):
    """Held-out error of each run, run-wise (synthetic only)."""
    per_run = scores["run_wise"]["per_run_mae_w"]
    names = sorted(per_run)
    values = [per_run[name] for name in names]
    fig, ax = plt.subplots(figsize=(8, 3.5))
    ax.bar(range(len(names)), values, color=ORANGE)
    ax.axhline(
        scores["run_wise"]["baseline_mae_w"],
        color=GREY,
        linestyle="--",
        label="Baseline MAE",
    )
    ax.set_xticks(range(len(names)))
    ax.set_xticklabels([name[-3:] for name in names], rotation=90, fontsize=7)
    ax.set_xlabel("Run held out (last digits of ID)")
    ax.set_ylabel("MAE (W)")
    ax.set_title("Synthetic: error on each unseen run")
    ax.legend(frameon=False)
    style_axes(ax)
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)


def draw_all(scores, folder, label, with_per_run):
    folder.mkdir(parents=True, exist_ok=True)
    draw_scatter(
        scores,
        f"{label}: predicted vs actual (unseen stages)",
        folder / "m1_scatter.png",
    )
    draw_importance(
        scores, f"{label}: feature importance", folder / "m1_importance.png"
    )
    draw_compare(scores, f"{label}: model vs baseline", folder / "m1_compare.png")
    if with_per_run and scores["run_wise"]:
        draw_per_run(scores, folder / "m1_per_run.png")


def show(label, scores):
    stage = scores["stage_wise"]
    print(f"{label}: stage-wise R2 vs baseline recorded, {stage['stages']} stages")
    if scores["run_wise"]:
        print(f"{label}: run-wise check done over {scores['run_wise']['runs']} runs")


def write_numbers(label, scores):
    """Scores as JSON in the gitignored data/real/cards_real/, for the cards."""
    stage = scores["stage_wise"]
    keys = ("runs", "stages", "seconds", "r2", "mae_w", "baseline_r2", "baseline_mae_w")
    numbers = {"stage_wise": {key: stage[key] for key in keys}}
    numbers["importance"] = stage["importance"]
    if scores["run_wise"]:
        run = scores["run_wise"]
        run_keys = ("runs", "seconds", "r2", "mae_w", "baseline_r2", "baseline_mae_w")
        numbers["run_wise"] = {key: run[key] for key in run_keys}
        numbers["run_wise"]["per_run_mae_w"] = run["per_run_mae_w"]
    REAL_CARDS.mkdir(parents=True, exist_ok=True)
    (REAL_CARDS / f"m1_numbers_{label}.json").write_text(json.dumps(numbers, indent=1))


def save(label, scores, source, version, dry_run):
    result = mixing_to_standard(scores["stage_wise"])
    if not dry_run:
        run_id = record_run(result, make_model().get_params(), source, version)
        print(f"{label}: saved as run {run_id}")


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--dry-run", action="store_true", help="score and draw, save no rows"
    )
    args = parser.parse_args(argv)
    version = code_version()

    synthetic = score_m1(runs_from_files(make_files()))
    draw_all(synthetic, SYNTH_FIGURES, "Synthetic", True)
    show("synthetic", synthetic)
    write_numbers("synthetic", synthetic)
    save(
        "synthetic",
        synthetic,
        "synthetic world: 30 generated mixer logs, in memory",
        version,
        args.dry_run,
    )

    try:
        real = score_m1(real_runs())
    except ModelError as e:
        print(f"real: skipped: {e}")
        return
    draw_all(real, REAL_FIGURES, "Real", False)
    show("real", real)
    write_numbers("real", real)
    save(
        "real",
        real,
        "real mixer file (data/real/mixer/), one run",
        version,
        args.dry_run,
    )


if __name__ == "__main__":
    main()
