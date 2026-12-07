"""Run model U3 (mixing -> coating uniformity): python3 -m scripts.ml_u3

Reads the synthetic world from the dev database, scores the headline model, checks
planted effects 1, 2, 3 and 5, draws the learning curve, saves figures, records the
runs in tbl_model_runs and writes the real-data outcome to data/real/cards_real/u3.md.
"""

import json
import subprocess
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

from core.db import get_connection  # noqa: E402
from services import ml_u3  # noqa: E402
from services.model_registry import record_run  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
FIGURES = ROOT / "docs" / "ml-investigation" / "figures"
REAL_CARD = ROOT / "data" / "real" / "cards_real" / "u3.md"
SOURCE = "synthetic world (SYN-CAT-9001..9030), v_coating_features"

BLUE = "#2a6fb0"
GREY = "#8a8f98"
ORANGE = "#d9701f"
LABELS = {
    "knead_energy_kj": "Knead energy",
    "total_energy_kj": "Total energy",
    "peak_power_w": "Peak power",
    "stage_count": "Stage count",
    "total_pause_s": "Total pause",
    "solids_fraction": "Solids fraction",
    "dry_cv_percent": "Dry CV",
}


def style(ax):
    ax.spines[["top", "right"]].set_visible(False)
    ax.grid(color="#e3e5e8", linewidth=0.6)
    ax.set_axisbelow(True)


def plot_scatter(result, path):
    fig, ax = plt.subplots(figsize=(5, 4.5), dpi=150)
    actual = result["scatter"]["actual"]
    predicted = result["scatter"]["predicted"]
    low, high = min(actual + predicted), max(actual + predicted)
    ax.plot([low, high], [low, high], color=GREY, linewidth=1, label="Perfect")
    ax.scatter(actual, predicted, s=36, color=BLUE, edgecolor="white", linewidth=1)
    ax.set_xlabel("Measured dry CV (%)")
    ax.set_ylabel("Predicted dry CV (%), run held out")
    ax.set_title(
        f"{result['model']}: R2 {result['r2']:.2f} "
        f"(dummy {result['baseline_r2']:.2f}), 30 coatings",
        fontsize=10,
    )
    ax.legend(frameon=False)
    style(ax)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)


def plot_importance(result, path):
    items = list(reversed(result["importance"]))
    names = [LABELS[i["feature"]] for i in items]
    values = [i["value"] for i in items]
    colours = [BLUE if i["feature"] == "knead_energy_kj" else GREY for i in items]
    fig, ax = plt.subplots(figsize=(5.5, 3.6), dpi=150)
    ax.barh(names, values, color=colours, height=0.6)
    ax.set_xlabel("Permutation importance (drop in R2 when shuffled)")
    ax.set_title("What explains dry-scan CV", fontsize=10)
    style(ax)
    ax.grid(axis="y", visible=False)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)


def plot_curve(curve, path):
    sizes = [r["n"] for r in curve]
    fig, axes = plt.subplots(1, 2, figsize=(9, 3.8), dpi=150)
    ax = axes[0]
    ax.plot(sizes, [100 * r["share_found"] for r in curve], color=BLUE, marker="o")
    ax.plot(
        sizes,
        [100 * r["share_right_sign"] for r in curve],
        color=GREY,
        marker="o",
        linestyle="--",
        label="Right sign only",
    )
    ax.axhline(80, color=ORANGE, linewidth=0.8)
    ax.axhline(95, color=ORANGE, linewidth=0.8, linestyle=":")
    ax.set_xlabel("Runs in the subset")
    ax.set_ylabel("Draws where knead energy is found (%)")
    ax.set_title("Found = negative and largest effect", fontsize=10)
    ax.set_ylim(0, 102)
    ax.legend(frameon=False, loc="lower right")
    style(ax)
    ax = axes[1]
    ax.plot(sizes, [r["median_r2"] for r in curve], color=BLUE, marker="o")
    ax.fill_between(
        sizes,
        [r["q25_r2"] for r in curve],
        [r["q75_r2"] for r in curve],
        color=BLUE,
        alpha=0.15,
    )
    ax.axhline(0, color=GREY, linewidth=0.8)
    ax.set_xlabel("Runs in the subset")
    ax.set_ylabel("Held-out R2 (median, quartiles)")
    ax.set_title("Held-out score inside the subset", fontsize=10)
    style(ax)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)


def check_summaries(checks):
    """Per check: the feature, coefficient, rank and fit without the plot data."""
    out = {}
    for key, value in checks.items():
        fit = {}
        for name, item in value["fit"].items():
            if name not in ("scatter", "features"):
                fit[name] = item
        out[key] = {
            "feature": value.get("feature"),
            "coefficient": value.get("coefficient"),
            "rank": value.get("rank"),
            "fit": fit,
        }
    return out


def code_version():
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            cwd=ROOT,
            check=True,
        )
        return out.stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def real_outcome(conn):
    """Run the same function on the real coatings; return the error text."""
    table = ml_u3.load_table(conn, "REAL-CAT-")
    try:
        ml_u3.fit_and_score(table)
    except ml_u3.ModelError as error:
        return len(table), str(error)
    return len(table), "unexpectedly trained"


def write_real_card(coatings, message, needed):
    REAL_CARD.parent.mkdir(parents=True, exist_ok=True)
    text = (
        "# U3 on real coatings (not trained)\n\n"
        f"Real coatings in the view: {coatings}. Result of the same function:\n\n"
        f"> ModelError: {message}\n\n"
        "No real mixing run has both a mixer log and scans, so the run-level model is "
        "synthetic-only until real runs accumulate. The synthetic learning curve says "
        f"about {needed} runs are needed before the main effect is found reliably "
        "(95 % of random subsets).\n"
    )
    REAL_CARD.write_text(text)


def main():
    conn = get_connection(read_only=True)
    try:
        table = ml_u3.load_table(conn, "SYN-CAT-")
        real_count, message = real_outcome(conn)
    finally:
        conn.close()

    headline = ml_u3.fit_and_score(table)
    checks = ml_u3.planted_checks(table)
    curve = ml_u3.learning_curve(table)
    n80 = ml_u3.first_n_reaching(curve, 0.8)
    n95 = ml_u3.first_n_reaching(curve, 0.95)

    FIGURES.mkdir(parents=True, exist_ok=True)
    plot_scatter(headline, FIGURES / "u3_predicted_vs_actual.png")
    plot_importance(headline, FIGURES / "u3_importance.png")
    plot_curve(curve, FIGURES / "u3_learning_curve.png")

    version = code_version()
    for key in ("1", "2", "3", "5"):
        fit = checks[key]["fit"]
        unit = {"1": "% CV", "2": "% CV", "3": "ratio", "5": "retention"}[key]
        record_run(
            ml_u3.to_standard(fit, unit),
            params={"effect": key, "seed": 0},
            data_source=SOURCE,
            code_version=version,
        )

    write_real_card(real_count, message, n95)
    summary = {
        "headline": {k: v for k, v in headline.items() if k != "scatter"},
        "checks": check_summaries(checks),
        "curve": curve,
        "n80": n80,
        "n95": n95,
        "real": [real_count, message],
    }
    print(json.dumps(summary, indent=1, default=str))


if __name__ == "__main__":
    main()
