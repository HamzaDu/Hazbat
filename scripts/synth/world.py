"""The shared synthetic world: one latent description of ~30 mixing runs.

Each run has one coating (wet and dry scan) and a few cells. The per-source generators
(mixer, mesys, cycling) read these values and render files, so a planted effect that
spans sources (mixing -> scan -> fade) is consistent. The answer key is
docs/ml-investigation/PLANTED.md, written from PLANTED_TEXT by write_planted().

    python3 -m scripts.synth.world        # rewrites docs/ml-investigation/PLANTED.md
"""

from pathlib import Path

import numpy as np

N_RUNS = 30
CELLS_PER_COATING = 4
DEFECT_RUNS = (5, 14, 23)  # zero-based run numbers that get an edge-thickening defect
SEED = 20261123


def make_world(run_seed=SEED, run_count=N_RUNS):
    """A list of run dicts, the same every time for the same seed.

    Keys: mixing_id, coating_id, cell_ids, knead_energy_kj, pause_total_s,
    solids_fraction, dry_cv_percent, md_drift_percent, dry_wet_ratio, edge_defect,
    fade_pct_per_100_cycles.
    """
    rng = np.random.default_rng(run_seed)
    runs = []
    for number in range(run_count):
        tag = 9001 + number
        knead = rng.uniform(40.0, 140.0)
        pause = rng.uniform(0.0, 600.0)
        solids = rng.uniform(0.55, 0.80)
        # Planted effects (see PLANTED_TEXT); the noise terms keep R2 well below 1.
        dry_cv = 3.0 - 0.02 * (knead - 90.0) + rng.normal(0.0, 0.5)
        dry_cv = max(dry_cv, 0.8)
        md_drift = 0.5 + 0.004 * pause + rng.normal(0.0, 0.3)
        md_drift = max(md_drift, 0.1)
        ratio = 0.95 * solids + rng.normal(0.0, 0.02)
        fade = 0.4 + 0.25 * dry_cv + rng.normal(0.0, 0.3)
        fade = max(fade, 0.05)
        cells = []
        for cell in range(1, CELLS_PER_COATING + 1):
            cells.append(f"SYN-CAT-{tag}-C{cell}")
        runs.append(
            {
                "mixing_id": f"MIX-{tag}",
                "coating_id": f"SYN-CAT-{tag}",
                "cell_ids": cells,
                "knead_energy_kj": float(knead),
                "pause_total_s": float(pause),
                "solids_fraction": float(solids),
                "dry_cv_percent": float(dry_cv),
                "md_drift_percent": float(md_drift),
                "dry_wet_ratio": float(ratio),
                "edge_defect": number in DEFECT_RUNS,
                "fade_pct_per_100_cycles": float(fade),
            }
        )
    return runs


PLANTED_TEXT = """# Planted effects (answer key for the synthetic world)

Source: scripts/synth/world.py, seed {run_seed}, {run_count} runs, {cells} cells per coating. Every model card on
synthetic data says whether it recovered these. All values are invented; nothing here comes from real files.

| # | Effect | Form | Noise |
|---|--------|------|-------|
| 1 | More knead energy gives a lower dry-scan CV | dry_cv = 3.0 - 0.02 * (knead_kj - 90) | N(0, 0.5), floor 0.8 |
| 2 | Longer total pauses give more MD drift | md_drift = 0.5 + 0.004 * pause_s | N(0, 0.3), floor 0.1 |
| 3 | Dry/wet mean ratio tracks solids fraction | ratio = 0.95 * solids | N(0, 0.02) |
| 4 | Edge thickening on 3 coatings (runs {defects}, zero-based) | extra coat weight in the outer 15 mm | none |
| 5 | Higher dry-scan CV gives faster fade | fade % per 100 cycles = 0.4 + 0.25 * dry_cv | N(0, 0.3), floor 0.05 |

Knead energy is 40-140 kJ, total pause 0-600 s, solids fraction 0.55-0.80, all uniform. Noise is large
enough that no model should get R2 above about 0.9.

## Cycling set (scripts/synth/cycling.py, not part of the world)
The 60-cell Severson-shaped set for model C1 plants its own relationship: the log variance of the delta-Q(V)
curve falls with log cycle life (correlation about -0.98) and the fade is smooth. It is separate from the five
effects above.

## Ranges taken from real files
None used. The generators follow docs/data-formats/ only.
"""  # noqa: E501


def write_planted(path="docs/ml-investigation/PLANTED.md"):
    text = PLANTED_TEXT.format(
        run_seed=SEED,
        run_count=N_RUNS,
        cells=CELLS_PER_COATING,
        defects=", ".join(str(n) for n in DEFECT_RUNS),
    )
    Path(path).write_text(text)


if __name__ == "__main__":
    write_planted()
