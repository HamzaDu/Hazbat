# Planted effects (answer key for the synthetic world)

Source: scripts/synth/world.py, seed 20261123, 30 runs, 4 cells per coating. Every model card on
synthetic data says whether it recovered these. All values are invented; nothing here comes from real files.

| # | Effect | Form | Noise |
|---|--------|------|-------|
| 1 | More knead energy gives a lower dry-scan CV | dry_cv = 3.0 - 0.02 * (knead_kj - 90) | N(0, 0.5), floor 0.8 |
| 2 | Longer total pauses give more MD drift | md_drift = 0.5 + 0.004 * pause_s | N(0, 0.3), floor 0.1 |
| 3 | Dry/wet mean ratio tracks solids fraction | ratio = 0.95 * solids | N(0, 0.02) |
| 4 | Edge thickening on 3 coatings (runs 5, 14, 23, zero-based) | extra coat weight in the outer 15 mm | none |
| 5 | Higher dry-scan CV gives faster fade | fade % per 100 cycles = 0.4 + 0.25 * dry_cv | N(0, 0.3), floor 0.05 |

Knead energy is 40-140 kJ, total pause 0-600 s, solids fraction 0.55-0.80, all uniform. Noise is large
enough that no model should get R2 above about 0.9.

## Cycling set (scripts/synth/cycling.py, not part of the world)
The 60-cell Severson-shaped set for model C1 plants its own relationship: the log variance of the delta-Q(V)
curve falls with log cycle life (correlation about -0.98) and the fade is smooth. It is separate from the five
effects above.

## Ranges taken from real files
None used. The generators follow docs/data-formats/ only.
