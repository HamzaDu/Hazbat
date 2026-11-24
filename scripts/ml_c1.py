#!/usr/bin/env python3
# Model C1: early-life cycle prediction on the synthetic Severson-shaped cells.
# Load them first (python3 -m scripts.load_severson
# data/synthetic/cycling/severson_synthetic.json). Trains on source 'severson_2019',
# scores the short BRAID-world cells (source 'synthetic') with the same fitted model,
# writes two figures and records the run in tbl_model_runs (not with --dry-run).
# With --prefix SEV-B2 only the real Severson cells with that cell ID prefix are used
# (load them first with scripts.load_severson); the BRAID-world scoring is skipped and
# the figures get a "severson" name, so the synthetic ones are kept.
#   python3 -m scripts.ml_c1 [--dry-run] [--prefix SEV-B2] [--model "Elastic net"]

import argparse
from pathlib import Path

import matplotlib

matplotlib.use("Agg")  # files only, no window

import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402

from scripts.train_cycle_life import code_version  # noqa: E402
from services import ml_c1  # noqa: E402
from services.model_registry import record_run  # noqa: E402

TRAIN_SOURCE = "severson_2019"
WORLD_SOURCE = "synthetic"
DATA_SOURCE = (
    "synthetic severson-shaped cells (scripts/synth/cycling.py), source 'severson_2019'"
)
REAL_DATA_SOURCE = (
    "real Severson et al. 2019 cells (open data, batch of 2017-06-30), "
    "source 'severson_2019'"
)
FIGURES = Path("docs/ml-investigation/figures")
BLUE = "#2a6fb0"
GREY = "#6b6b6b"


def predicted_vs_actual(result, path, note="synthetic cells, planted signal"):
    """Held-out predicted against actual log life, with the perfect-fit line."""
    actual = np.array(result["scatter"]["actual"])
    predicted = np.array(result["scatter"]["predicted"])
    low = min(actual.min(), predicted.min()) - 0.1
    high = max(actual.max(), predicted.max()) + 0.1
    fig, ax = plt.subplots(figsize=(4.5, 4.2), dpi=150)
    ax.plot([low, high], [low, high], color=GREY, linewidth=1)
    ax.scatter(actual, predicted, color=BLUE, s=22, alpha=0.85)
    ax.set_xlim(low, high)
    ax.set_ylim(low, high)
    ax.set_xlabel("Actual log(cycle life)")
    ax.set_ylabel("Predicted log(cycle life), held-out cell")
    ax.text(
        low + 0.05,
        high - 0.12,
        f"R2 {result['r2']:.2f} (baseline {result['baseline_r2']:.2f})\n{note}",
        fontsize=8,
        va="top",
    )
    ax.text(high - 0.05, low + 0.1, "perfect", color=GREY, fontsize=8, ha="right")
    ax.spines[["top", "right"]].set_visible(False)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)


def importance_bars(result, path):
    """Held-out permutation importance, largest at the top."""
    items = list(reversed(result["importance"]))
    names = [item["feature"] for item in items]
    values = [item["value"] for item in items]
    fig, ax = plt.subplots(figsize=(5.2, 3.6), dpi=150)
    ax.barh(names, values, color=BLUE)
    ax.axvline(0, color=GREY, linewidth=1)
    ax.set_xlabel("Rise in squared error when shuffled (held-out cells)")
    ax.spines[["top", "right"]].set_visible(False)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)


def world_figure(scored, path):
    """Predicted life of the 200-cycle BRAID-world cells against their retention."""
    fig, ax = plt.subplots(figsize=(4.5, 3.6), dpi=150)
    ax.scatter(scored["predicted_life"], scored["retention"] * 100, color=BLUE, s=18)
    ax.set_xlabel("Predicted cycle life (cycles)")
    ax.set_ylabel("Capacity retention at cycle 200 (%)")
    ax.spines[["top", "right"]].set_visible(False)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="do not record the run")
    parser.add_argument(
        "--model",
        choices=(ml_c1.ELASTIC_NET, ml_c1.BOOSTED_TREE),
        help="report this model instead of the one with the lower held-out RMSE",
    )
    parser.add_argument("--prefix", help="use only cells whose ID starts with this")
    args = parser.parse_args(argv)

    cells = ml_c1.load_cells(TRAIN_SOURCE)
    if args.prefix:
        cells = cells[cells["cell_id"].str.startswith(args.prefix)]
    else:
        cells = cells[~cells["cell_id"].str.startswith("SEV-")]  # real cells: --prefix
    cells = cells.reset_index(drop=True)
    table = ml_c1.training_table(cells)
    print(f"{len(cells)} cells loaded, {len(table)} with a known cycle life.")
    result = ml_c1.train_and_score(table, model_name=args.model)

    for name, score in result["score"].items():
        print(
            f"{name}: RMSE {score['rmse']:.3f} log cycles, R2 {score['r2']:.3f}, "
            f"mean error {score['percent_error']:.1f} %"
        )
    print(f"Chosen: {result['model_name']}")
    for item in result["importance"]:
        print(f"  {item['feature']}: {item['value']:.4f}")
    print(f"Planted check (log_var_dq vs log life): {result['planted']}")

    FIGURES.mkdir(parents=True, exist_ok=True)
    if args.prefix:
        predicted_vs_actual(
            result,
            FIGURES / "c1_severson_predicted_vs_actual.png",
            note="real Severson cells",
        )
        importance_bars(result, FIGURES / "c1_severson_importance.png")
        data_source = REAL_DATA_SOURCE
    else:
        model = ml_c1.fit_final(table, result["model_name"], result["features_used"])
        world = ml_c1.load_cells(WORLD_SOURCE)
        scored, rho = ml_c1.score_other_cells(model, world, result["features_used"])
        unfinished = int(world["life"].isna().sum()) if len(world) else 0
        print(
            f"BRAID-world cells: {len(world)} scored, {unfinished} never reach 80 %; "
            f"rank correlation of predicted life with retention {rho}"
        )
        if len(scored):
            print(scored["predicted_life"].describe().to_string())
        predicted_vs_actual(result, FIGURES / "c1_predicted_vs_actual.png")
        importance_bars(result, FIGURES / "c1_importance.png")
        if len(scored):
            world_figure(scored, FIGURES / "c1_world_cells.png")
        data_source = DATA_SOURCE

    if args.dry_run:
        print("Dry run: nothing recorded.")
        return
    params = {"end_of_life": ml_c1.END_OF_LIFE, "nominal_mah": ml_c1.NOMINAL_MAH}
    run_id = record_run(
        result,
        params=params,
        data_source=data_source,
        code_version=code_version(),
    )
    print(f"Recorded run {run_id}.")


if __name__ == "__main__":
    main()
