# ML investigation report (branch Andrew/Test)

Written 23/11/2026 from the code, cards and notes on this branch. Every number quoted comes from a model card in
`docs/ml-investigation/cards/` (synthetic data) and was checked against that card. Nothing from `data/real/` is
quoted or described here.

Some terms, briefly:
- **Cross-validation (CV)**: hold part of the data back, train on the rest, score on the part held back. Repeat so
  every part is held back once.
- **Grouped CV**: keep whole groups (one coating, one cell) together, so the model is never scored on something it
  has partly seen.
- **Dummy baseline**: a "model" that always predicts the training mean. A useful model must beat it.
- **R2**: 1 is perfect, 0 is no better than the mean, below 0 is worse than the mean.
- **CV percent** (in a Mesys scan): spread divided by mean, as a percentage. Lower means a more even coating.
- **Planted effect**: a rule built into the synthetic data on purpose, so we know the right answer.

## Summary

1. **Built:** Mesys ingestion (parser, tables, upload page, API), per-cycle cycling data with a protocol label and a Severson-style loader, the mixer summary fix, a `v_coating_features` view joining mixing, coating, scans and cells, synthetic generators, five models and an electrode-sheet proposal, with 426 passing tests and a clean `pre-commit`.
2. **What the lineage makes possible:** one query now links a coating's mixing run, scans and cells, and on the synthetic world the planted pause-to-drift and solids-to-dry/wet-ratio effects were recovered cleanly, but the headline mixing-to-uniformity model (U3) does **not** beat the baseline on held-out runs at 30 runs.
3. **Other negative results:** knead energy and the edge defect are only partly recovered, the dry-CV-to-fade effect is not separable, and the Isolation Forest fails where a plain edge statistic works; the high M1 and C1 scores come from simple planted rules and prove the pipeline only.
4. **Real data:** See REPORT_REAL.md (internal).
5. **Needs Andrew:** the Mesys unit and start-up rule, a decision on history (old commits hold real values, nothing is pushed) and on the untracked figures, then the top database changes: protocol on the upload form, slot-die parameters on `tbl_coating`, a cell key, and NULL versus zero.

## Built

### Mixer (Eirich logs)
- Summary-block fix in `services/mixing.py`: the parser now finds the labels (Total Energy, 1st Addition Energy,
  Knead Energy, Peak Power) in any column and takes the value in the next one. Before, it looked only in columns
  P:Q, so a file with them in R:S stored no summary. Tests cover both layouts
  (`tests/test_mixing_synth.py`).
- `scripts/synth/mixer.py` writes 30 fake mixer logs, `data/synthetic/mixer/MIX-9001.xlsx` to `MIX-9030.xlsx`:
  `python3 -m scripts.synth.mixer`.
- Model M1 (`services/ml_m1.py`, `scripts/ml_m1.py`): power model, wraps the existing `services/mixing_model.py`.

### Mesys (coating thickness gauge)
- Parser and storage: `services/mesys.py` (parser version `mesys-1`). It reads the CSV, finds the coated width from
  the profile, estimates and subtracts the bare-foil level, flags start-up traverses and works out the uniformity
  summary at upload.
- Tables (`migrations/006_mesys.sql`, also appended to `schemas/0000_schema.sql`, all in
  `tbl_unprivileged_tables`): `tbl_coating_scan` (one row per file), `tbl_coating_scan_lane` (limits),
  `tbl_coating_scan_traverse` (one row per traverse, profile kept as an array).
- Upload page and API: `routers/mesys.py` (`/mesys` page; read-only `/api/mesys/coatings/{coating_id}/scans`,
  `/api/mesys/{scan_id}`, `/api/mesys/{scan_id}/traverses`), template `templates/mesys.html` (the one new template
  allowed on this branch). Every route starts with `require_login` and filters by the user's projects. The user
  picks the coating ID and wet or dry; wet/dry is suggested from the station number in the file name.
- `scripts/synth/mesys.py` writes wet and dry fake scans per coating into
  `data/synthetic/mesys/<coating_id>/`: `python3 -m scripts.synth.mesys`.
- Models U1 (`services/ml_u1.py`, `scripts/ml_u1.py`) and U2 (`services/ml_u2.py`, `scripts/ml_u2.py`).

### Cycling (BioLogic .mpr and open data)
- `migrations/007_cycling_protocol.sql`: on `tbl_cycling_data` adds `protocol` (formation, rate_test, long_term,
  gitt, eis, other), `source` (default `braid`; also `severson_2019`, `synthetic`), `settings_comment`,
  `settings_material`, `technique`. It also adds per-cycle columns (for example `mean_charge_v`) to the existing
  `tbl_cycle_summary`.
- `services/cycle_protocol.py` suggests the protocol label and fills the per-cycle rows after an upload.
  `services/cycle_tables.py` reads Severson-style JSON into the same tables.
- `scripts/load_severson.py` loads Severson-style JSON, or an original Severson batch `.mat` file (needs h5py, in
  requirements-dev.txt): `python3 -m scripts.load_severson <file.json>` or
  `python3 -m scripts.load_severson <file.mat> --prefix SEV-B2 --skip 7 8 9 15 16`.
- `scripts/synth/cycling.py` writes fake cells: `python3 -m scripts.synth.cycling` (files in
  `data/synthetic/cycling/`), `--load` to insert the world's cells, `--remove` to delete them.
- Model C1 (`services/ml_c1.py`, `scripts/ml_c1.py`).

### Feature view `v_coating_features`
`migrations/008_coating_features.sql` (also in `schemas/0000_schema.sql`). One row per coating, joining:
- the mixing run (energies, peak power, stage count, total pause, solids fraction),
- the coating (`coat_weight_gsm`, `porosity`),
- the newest wet and dry scan (CV, cross-web CV, along-web CV, edge-minus-centre, out-of-intervention share) and
  the dry/wet mean ratio,
- the cells cut from the coating (mean first-cycle efficiency and capacity retention).

Missing is NULL, never 0. Solids fraction is NULL unless a solvent is listed in the recipe. Tests:
`tests/test_coating_features.py`.

### Loaders, generators and the shared world
- `scripts/synth/world.py` is one latent description of 30 mixing runs (seed 20261123, 4 cells per coating) that all
  three generators read, so IDs line up (`SYN-CAT-9001` to `9030`, `MIX-9001` to `9030`). Its answer key is
  `docs/ml-investigation/PLANTED.md` (rewritten by `python3 -m scripts.synth.world`).
- `scripts/load_world.py` loads it into the dev database: `--synthetic` (30 runs), `--real` (the files in
  `data/real/` under placeholder IDs), `--remove-synthetic`, `--remove-real`. It removes what it loaded before
  first, so it can be rerun.
- Model modules: `services/ml_u1.py`, `ml_u2.py`, `ml_u3.py`, `ml_m1.py`, `ml_c1.py`, each with a runner
  `scripts/ml_<id>.py` and tests `tests/test_ml_<id>.py`. Runs are recorded in `tbl_model_runs` through
  `services/model_registry.py`.
- `scripts/mpr_inspect.py` prints the structure of a .mpr file
  (`python3 -m scripts.mpr_inspect path/to/file.mpr`).
- Tests for the new parts: `test_mesys.py`, `test_mesys_page.py`, `test_mesys_synth.py`, `test_mixing_synth.py`,
  `test_cycling_protocol.py`, `test_cycling_synth.py`, `test_severson_loader.py`, `test_coating_features.py`,
  `test_ml_u1.py`, `test_ml_u2.py`, `test_ml_u3.py`, `test_ml_m1.py`, `test_ml_c1.py`.

### What changed in existing code (additive only)
- `main.py`: `mesys` added to the router import and the router list.
- `routers/cycling.py`: after saving an upload it calls `fill_after_upload(...)`, which logs a failure and never
  fails the upload.
- `services/mixing.py`: the summary-block fix above (the one behaviour change allowed).
- `schemas/0000_schema.sql`: migrations 006 to 008 appended (idempotent).
- Existing tests were only adjusted where the new data changed their set-up (`tests/test_mesys_page.py` now renders
  its files with their own start time, because a scan file can only be loaded once).

### What could not be done (needs an edit that was not allowed on this branch)
- No protocol field on the cycling upload form (needs a template edit). The protocol is detected automatically and
  can only be changed in the database.
- No nav link to `/mesys` (needs a template edit). The page is reached by typing the address.
- No MCP tool for the Mesys endpoints (needs an edit to `routers/mcp_server.py`). AGENTS.md says only read-only
  endpoints become tools; the three `/api/mesys` ones qualify.
- The 16 synthetic figures in `docs/ml-investigation/figures/` are not committed: `.gitignore` ignores `figures/`
  (see Next steps).

## How to reproduce
Run from the repo root with the venv tools in `/opt/venv/bin/` (bare `python3`, `pytest` and `pre-commit` do not
see the venv here).
1. Load the synthetic world (needs the dev database): `python3 -m scripts.load_world --synthetic`. Load
   Severson-shaped cells for C1: `python3 -m scripts.synth.cycling` then
   `python3 -m scripts.load_severson data/synthetic/cycling/severson_synthetic.json`. The real sample files, if
   present: `python3 -m scripts.load_world --real`.
2. Run the models: `python3 -m scripts.ml_u1`, `python3 -m scripts.ml_u2`, `python3 -m scripts.ml_u3`,
   `python3 -m scripts.ml_m1`, `python3 -m scripts.ml_c1`. U1 also takes `--only synthetic|real` and `--dry-run`;
   M1 and C1 take `--dry-run`; C1 also takes `--prefix SEV-B2` for the real Severson cells (without it, real cells are left out). Figures go to `docs/ml-investigation/figures/` (synthetic) and
   `data/real/figures/` (real). U3 takes about ten minutes (the learning curve).
3. Tests and lint: `/opt/venv/bin/pytest -v` and `/opt/venv/bin/pre-commit run --all-files`. A full run takes
   about 3 minutes once the dev database is full.
4. Warnings:
   - The ML scripts add rows to `tbl_model_runs` every time they run (the dev database already holds a dozen or
     more). Use `--dry-run` where offered.
   - Do **not** run `python3 -m scripts.extract_cycle_features --all` on the dev database: it deletes per-cycle
     rows of every source, including Severson and synthetic cells (see Findings in existing code).
   - `dbgen` applies a schema file only once, so an existing database needs migrations 006 to 008 run by hand
     (done for the dev database); then rerun `scripts.dbgen` to grant the roles.
   - The real-data steps need `data/real/`, which is gitignored and exists only in this Codespace.

## Model cards
Full cards: `docs/ml-investigation/cards/`. All scores are from the synthetic world unless stated. Figures are in
`docs/ml-investigation/figures/` (not committed, see Next steps).

### U1: uniformity metrics and scan anomaly detection
Card: [cards/u1.md](cards/u1.md). Figures: `u1_auc.png`, `u1_ranked_scans.png`, `u1_position.png`.
- **Question**: where in a scan do traverses (one pass of the gauge across the web) depart from the rest, and where
  across the web do defects sit? Unsupervised; the answer key only scores the ranking.
- **Rows and groups**: one traverse per row, scored per scan (30 wet, 30 dry, 3 of each with the planted edge
  defect). Pooled detectors leave the held-out coating out.
- **Score** (AUC of "defect scan vs not"; 0.5 is random; random baseline 0.51):

| Score | Wet | Dry |
|-------|-----|-----|
| Edge statistic (edge level against centre, no fitting) | 1.00 | 1.00 |
| Edge detector (traverse flags) | 0.50 | 1.00 |
| Control chart (file's own limits) | 0.73 | 0.73 |
| Within-scan Isolation Forest | 0.52 | 0.46 |
| Pooled Isolation Forest | 0.30 | 0.28 |

- **Planted effect 4 (edge thickening): partly.** The plain edge statistic finds all three defect scans with the
  right location. **The Isolation Forest, the detector the brief asked for, fails**: the defect is the same in
  every traverse of a scan, so it looks normal within the scan, and in the pool it is a common shape. It finds odd
  traverses, not odd scans. The control chart ranks defects above others only because a lifted edge raises the
  lane average.
- **Caveats**: the within-scan forest uses a fixed contamination of 5 %, so it flags about 5 % of traverses in every
  scan by construction; its scan-level AUC near 0.5 is partly an artefact of that, not only of the defect being the
  same in every traverse. The explanation for the pooled forest (a common shape in the pool) was not tested. Only 3
  defect scans per gauge, so each AUC moves in steps of about 0.04; the 15 mm edge band matches
  the generator's, which flatters the edge statistic; the headline was chosen after seeing all five scores.
- **Minimum real data**: about 10 or more coatings per gauge to know what a normal edge level is; about 100 usable
  traverses per scan for the within-scan forest.
- **Real data**: See REPORT_REAL.md (internal).

### U2: wet to dry prediction
Card: [cards/u2.md](cards/u2.md). Figures: `u2_pred_vs_actual.png`, `u2_importance.png`, `u2_ratio_vs_solids.png`.
- **Question**: does drying add non-uniformity, i.e. how well does the wet reading predict the dry reading at the
  same bit of web (matched on `xPosition`, tolerance 0.02 m)?
- **Rows and groups**: 3051 matched positions from 30 coatings, leave one coating out; baseline is the training
  mean.
- **Score**:

| Folds | Model | MAE | Baseline MAE | R2 | Baseline R2 |
|-------|-------|-----|--------------|----|-------------|
| Leave one coating out | Linear (wet average) | 12.76 | 12.36 | -0.03 | -0.07 |
| Blocked along the web, inside each coating (median of 30) | Linear (wet average) | 0.33 | 2.20 | 0.94 | n/a |

- **Across coatings the model does not beat the baseline** (MAE is slightly worse than the baseline; R2 is about
  zero for both). Each coating has its own dry/wet ratio, and a model that has not seen the coating cannot know
  it. Inside one coating it works well, but that mostly reflects neighbouring positions being alike.
- **Caveats**: the best of three candidate models was chosen on the same held-out folds that are reported (a small
  optimistic bias), and permutation importance is computed on the training data.
- **Planted effect 3 (dry/wet ratio follows solids fraction): yes.** Per-coating ratio against solids fraction
  r = 0.98, fitted slope 0.90 (planted 0.95), 30 coatings.
- Median over coatings, spread as % of the mean: wet 1.74, dry 1.72, dry spread left after the wet-explained part
  0.37, so drying adds little beyond what the wet scan shows. The card warns the generator shares drift between the
  two files by construction, so this mostly checks the code.
- **Minimum real data**: at least 4 coatings with both scans (code limit); 15 to 20 to see the ratio-by-solids
  relation; 15 or more matched positions per coating.
- **Real data**: See REPORT_REAL.md (internal).

### U3: mixing to coating uniformity (the headline model)
Card: [cards/u3.md](cards/u3.md). Figures: `u3_predicted_vs_actual.png`, `u3_importance.png`,
`u3_learning_curve.png`.
- **Question**: what in the mixing run explains how even the coating is? One row per coating (a row of
  `v_coating_features`); target `dry_cv_percent`; six mixing features; leave one run out (30 groups).
- **Headline result: the model does not beat the baseline.**

| | R2 | MAE (% CV) |
|---|---|---|
| Ridge (kept; boosting scored R2 -0.51) | -0.11 | 0.52 |
| Dummy | -0.07 | 0.50 |

  The choice of ridge over boosting was made on the same held-out folds that are reported, and permutation
  importance is computed on the training data (both optimistic, but neither changes the negative verdict).
  Knead energy is ranked first by permutation importance and has a negative coefficient (the right direction), but
  knead and total energy are correlated at 0.99, the noise is as large as the signal, and with 30 runs the model
  has no usable predictive skill. As a diagnostic only, knead energy alone gives held-out R2 0.15.
- **Planted-effect table (effects 1 to 5)**:

| # | Effect | Tested by | Recovered? | Evidence |
|---|--------|-----------|-----------|----------|
| 1 | More knead energy gives lower dry CV | U3 headline ridge | Partly | Sign right, rank 1 of 6, but held-out R2 -0.11 (dummy -0.07); knead alone 0.15 |
| 2 | Longer pauses give more along-web drift | U3, target `dry_md_cv_percent` | Yes | Ridge R2 0.65 (dummy -0.07); pause coefficient positive, rank 1 |
| 3 | Dry/wet ratio follows solids fraction | U3 (target `dry_wet_ratio`, R2 0.94) and U2 (r 0.98) | Yes | Both models agree |
| 4 | Edge thickening on 3 coatings | U1 | Partly | Edge statistic and (dry only) edge detector find it; Isolation Forest does not |
| 5 | Higher dry CV gives faster fade | U3, target `mean_capacity_retention` | No (not separable) | The ridge coefficient on dry CV is close to zero; boosting won (R2 0.26, ridge 0.16, dummy -0.07) and ranks dry CV 3rd; dropping dry CV scores 0.28, so it adds nothing beyond the mixing columns |

  No tuning was done to improve effects 1 or 5. Effect 5 is an association, since the mixing columns cause the CV.
- **Learning curve (effect 1)**: 200 random subsets of n runs (seed 20261123), ridge fitted to each. "Found" means
  knead energy has a negative coefficient and the largest absolute coefficient of the six.

| n runs | Found (%) | Right sign only (%) | Median held-out R2 |
|---|---|---|---|
| 5 | 13 | 79 | -1.02 |
| 8 | 32 | 92 | -0.62 |
| 10 | 41 | 95 | -0.44 |
| 15 | 56 | 99.5 | -0.22 |
| 20 | 77 | 100 | -0.15 |
| 25 | 90 | 100 | -0.10 |
| 30 | 100 | 100 | -0.11 |

  Of the sizes tried, 25 runs is the first at which knead energy is named the top factor in at least 80 % of draws
  (77 % at 20, 90 % at 25); the right sign alone is reliable from about 10 runs. The n = 30 row is trivial (every
  draw is the same subset). The held-out score never gets above zero, so even 25 to 30 runs give an attribution
  (which factor looks biggest), not a usable prediction. Treat the n values as rough: every subset comes from one
  fixed 30-run world, so the draws overlap and are not independent (the independent reviewer's re-run with another
  seed gave about 69 % at n = 20 against 77 % here), "top" is close to a coin toss between knead and total energy,
  and the effect size is invented, so this says nothing about how many real BRAID runs are needed.
- **Real data**: See REPORT_REAL.md (internal).

### M1: mixer power model
Card: [cards/m1.md](cards/m1.md). Figures: `m1_scatter.png`, `m1_importance.png`, `m1_compare.png`,
`m1_per_run.png`.
- **Question**: can total mixer power be predicted from rotor speed and mix state, for a stage or run never seen?
  Row: one second of rotor-on time. Existing boosting model, unchanged.
- **Synthetic (30 logs, 120 stages)**: leave one stage out R2 0.947, MAE 43.5 W (baseline R2 -0.024, MAE 231.8 W);
  leave one run out R2 0.949, MAE 43.1 W (baseline R2 -0.002, MAE 229.3 W).
- **These high scores come from simple generator rules** (a fixed speed per stage, stage energy spread over its
  seconds with +/-20 % noise). They prove the pipeline works, not that the physics is learned. The predictions sit
  on flat steps per stage.
- **Real data**: See REPORT_REAL.md (internal).
- **Minimum real data**: roughly 10 or more real runs at varied speeds and solids (not measured).
- Planted effects: none apply.

### C1: early-life cycle prediction
Card: [cards/c1.md](cards/c1.md). Figures: `c1_predicted_vs_actual.png`, `c1_importance.png`,
`c1_world_cells.png`, and for the real Severson cells `c1_severson_predicted_vs_actual.png`,
`c1_severson_importance.png`.

**Real Severson cells (open data; Severson et al., Nature Energy 4, 383-391, 2019).** 43 cells of the batch of
2017-06-30 (five continuation cells skipped), loaded with `scripts.load_severson` and scored with
`python3 -m scripts.ml_c1 --prefix SEV-B2` (run 462, `--model "Elastic net"`), leave one cell out against a Dummy baseline on the same folds.
Computed lives match the file's `cycle_life`.

| Model | RMSE (log cycles) | R2 | Mean error in cycles |
|-------|-------------------|----|----------------------|
| Dummy (mean) | 0.220 | -0.05 | 13.2 % |
| Elastic net (reported) | 0.157 | 0.46 | 9.3 % |
| Boosted tree (comparison) | 0.154 | 0.48 | 9.0 % |

- Both models beat the baseline on real cells, and `log_var_dq` is the top feature of the elastic net (correlation
  with log life -0.82), as in the paper. The gain is modest: the lives are bunched (median 481 cycles, most 430 to 560).
- The elastic net is reported although the tree scores slightly better, because one cell of 148 cycles carries much
  of the tree's score: without it the elastic net has R2 0.57 (6.1 % error) and the tree falls to R2 0.19 (scratch
  run, not recorded). The choice was made after seeing these scores, so it is not independent of them.
- 43 cells from one batch; not comparable with the paper's test errors, and no claim about BRAID cells.
- **Question**: from the first 100 cycles, how well can cycle life (cycles to 80 % of 1100 mAh nominal) be
  predicted? 60 synthetic Severson-shaped cells, leave one cell out; features are the nine `REDUCED_FEATURES`.
- **Score**:

| Model | RMSE (log cycles) | R2 | Mean error in cycles |
|-------|-------------------|----|----------------------|
| Dummy (mean) | 0.542 | -0.03 | 50 % |
| Elastic net | 0.080 | 0.98 | 5.8 % |
| Boosted tree (chosen) | 0.055 | 0.99 | 4.6 % |

- **Read this as a pipeline test only.** The synthetic data has a very strong planted signal (log variance of the
  dQ(V) curve against log life correlates at about -0.98, with a smooth, almost noise-free fade), so the high score
  says the table, loader and model code work end to end. It says nothing about real cells. The tree-versus-elastic-net
  choice used the same held-out scores that are reported, so even the pipeline score is slightly optimistic. The
  card's side runs also show that `fade_slope` alone (RMSE 0.046) beats the chosen model, so the chosen model is not
  the best one tried.
- **Planted relationship (dQ(V) variance against life): partly recovered.** It is planted in
  `scripts/synth/cycling.py` and is listed at the end of `PLANTED.md`, separate from effects 1 to 5. A model using it
  alone works (RMSE 0.111), but the best model leans mostly on `fade_slope`, which is nearly a direct measure of life
  here.
- Cells that never reach 80 % are dropped from the training table (survivorship on the target); harmless here, since
  all 60 synthetic cells reach it, but it would bias real data. The verdict that the model leans on `fade_slope` and
  the single-feature scores come from side runs that no committed script reproduces.
- The 120 world cells never reach 80 %, so no error can be computed; their predicted lives only order the cells
  (rank correlation about 0.88 with cycle-200 retention, which is partly circular because `fade_slope` itself tracks
  retention there, and those cells sit at the edge of the training range) and are not lives.
- **Minimum real data**: the Severson batch above is loaded (43 cells); the other two batches would give about 80
  more (original study: about 124 cells). Real BRAID cells must each run to 80 % of nominal. See REPORT_REAL.md
  (internal).

## Real vs synthetic
The repo is public, so real results are not described here. Real numbers are in the gitignored
`data/real/REPORT_REAL.md` and `data/real/cards_real/`; real figures are in `data/real/figures/`.

| Result | Data used | What it can support | What it cannot support |
|--------|-----------|---------------------|------------------------|
| Mixer summary-block fix | Synthetic (tests) | The parser reads the summary in either layout | Anything about run quality |
| Mesys parser, foil estimate, coated-width finding | Synthetic (tests) | The parser loads files in the documented format | Absolute values (unit unconfirmed) |
| U1 scan anomaly detection | Synthetic | The edge statistic recovers the planted defect; the forest fails | The synthetic AUCs transferring to other data |
| U2 wet to dry | Synthetic | The ratio follows solids fraction (effect 3) | Across-coating claims outside the synthetic world |
| U3 mixing to uniformity | Synthetic only | Pipeline, learning-curve method, direction of effects 1 to 3 | Anything about real data, or useful prediction at 30 runs |
| M1 mixer power | Synthetic | Pipeline | Physics, run-level generalisation beyond the generator |
| C1 cycle life | Synthetic (Severson-shaped) and 43 real open Severson cells | Pipeline, loader, feature table; on real open cells, beats the baseline with `log_var_dq` on top | Any claim about BRAID cells; a stable choice of model |
| Cycling upload hook and protocol label | Synthetic (tests) | The per-cycle table fills and a label is suggested | Label accuracy on protocols the tests do not cover |
| `v_coating_features` checks | Synthetic world | The view reproduces the planted values | Lineage for real coatings |
| Electrode sheet proposal | Invented example IDs | A table design and upload rules | Any loaded data (nothing was loaded) |

See REPORT_REAL.md (internal).

No real value (number, name, date, ID) is meant to be in any file committed on this branch from commit `a2c6dd6`
onwards (the independent review checked this and found two slips, below). **Caution:** git commits before `a2c6dd6` ("Record BioLogic
columns, scrub real values from format docs") still contain old values in `docs/data-formats/`. That does not matter
while the branch stays local, but it matters if it is ever pushed (see Next steps).

See REPORT_REAL.md (internal).

## Mesys checks for Andrew to confirm
See REPORT_REAL.md (internal).

## Assumptions
Grouped, de-duplicated from PROGRESS.md and the cards. Choices were made without asking, as instructed.

**Database and schema**
- `tbl_cycle_summary` (migration 005) was extended instead of creating the sketched `tbl_cycling_cycle`, since
  data-models.md was written before it was noticed. Sketch names map to `charge_mah` and `discharge_mah`.
- `PLANTED.md` is committed under `docs/ml-investigation/` because `data/` is gitignored.
- Migrations 006 to 008 were run by hand on the dev database (`dbgen` applies the schema once).
- Mesys summaries use net values and in-summary traverses only (coated and not start-up), edges trimmed from the
  profile.

**Mesys**
- Values are net of an estimated foil level; `unit` is NULL until confirmed. The 15 mm edge band, the 2 mm
  inside-edge skip, the "coated" test (lane average above half the file's 90th percentile) and the 0.02 m pairing
  tolerance are guesses fixed in code.
- Station 1 is wet and station 2 is dry (confirmed by Andrew).
- Wet/dry pairing by `xPosition` assumes both stations share a web counter apart from the stated offset.

**Cycling**
- Cycle life for C1 is the first cycle whose 5-cycle running median discharge capacity is at or below 80 % of
  1100 mAh. There is no cycle-life column in the database yet; the 1100 mAh nominal is a code constant, so another
  nominal value moves every life.
- Only nine reduced features are used, since temperature and resistance are not stored in `tbl_cell_features`.
- The protocol label is a suggestion from the technique and the data; failures to suggest are logged, not raised.

**Models and data**
- Run-level models use the synthetic world (30 runs) because the code needs at least 5 runs that have both a
  mixer log and scans. See REPORT_REAL.md (internal).
- `coat_weight_gsm` and `porosity` were left out of U3 to avoid leakage from process noise.
- The mixer upload takes .xlsx only.
- See REPORT_REAL.md (internal).
- Synthetic noise levels and planted slopes are invented; "no model should get R2 above about 0.9" is the
  generator's design intent, not a measurement (effect 3 reaches 0.94 because that target has very little noise).
- The electrode proposal assumes electrode IDs of the form `<coating ID>-E<nn>`, a disc is single or double coated
  as a whole, and `status = 'ok'` means "no problem noted".
- `data/synthetic/` is gitignored (under `data/`), so generated files are rebuilt from the fixed seed, not committed.

## Database recommendations
Ranked by value over effort (1 is best). "Evidence" is what this work showed for or against.

| Rank | Recommendation | Value / effort |
|------|----------------|----------------|
| 1 | Protocol vocabulary on cycling files (4) | high / low (form field left) |
| 2 | Summaries and `parser_version` stored at upload (1) | high / low (done for Mesys) |
| 3 | Slot-die process parameters on `tbl_coating` (2) | high / low |
| 4 | Distinguish "not recorded" from zero (6) | high / low to medium |
| 5 | `source_sha256` and `parser_version` on every machine-data table (5) | medium / low |
| 6 | One `tbl_cell` or view with a real key (3) | high / medium to high |

1. **Protocol vocabulary (recommendation 4).**
   - Evidence for: C1 can only compare like with like because cells are labelled `long_term`; migration 007 added
     the CHECK list and the auto-suggestion works in tests. Against: the label cannot be set on the upload form
     (template edit not allowed), so labels rely on auto-detection.
   - Value: high (every cycling model needs it). Effort: low.
   - Change: add a protocol select to the cycling upload form and
     `UPDATE tbl_cycling_data SET protocol = %s WHERE cycling_id = %s`.
2. **Store summaries at upload with `parser_version` (recommendation 1).**
   - Evidence for: done in `tbl_coating_scan`; `v_coating_features` and U3 read the summary columns directly and
     never re-read a CSV. Caveat: the summary depends on the unresolved start-up rule, so a version bump will need
     a re-summarise script (traverses are stored, so it can be done from the database).
   - Value: high. Effort: low (done).
   - Change: none now; a later `scripts/resummarise_scans.py` (a new file, not created).
3. **Slot-die process parameters on `tbl_coating` (recommendation 2).**
   - Evidence for: U3's headline model does not beat the baseline using only mixing features. This could not be tested
     directly: the synthetic world has no process parameters, so no card result exists either way. The evidence is
     indirect.
   - Value: high (the obvious missing features). Effort: low.
   - Change: `ALTER TABLE tbl_coating ADD COLUMN line_speed_m_min NUMERIC, ADD COLUMN gap_um NUMERIC,
     ADD COLUMN dryer_temp_c NUMERIC[], ADD COLUMN coated_side TEXT;` (NULL means not recorded).
4. **Not recorded versus zero (recommendation 6).**
   - Evidence for: `v_coating_features` returns NULL for missing. Found in existing code: BRAID-world cells have every feature NULL
     but no `feature_error`, so they look extracted.
   - Value: high. Effort: low to medium.
   - Change: `CHECK (x > 0)` on measured columns, and `feature_error` set whenever features are empty (below).
5. **`source_sha256` and `parser_version` everywhere (recommendation 5).**
   - Evidence for: mixing runs and Mesys scans have a hash (Mesys also has `parser_version`); `tbl_cycling_data`
     has neither, so the same .mpr can be loaded twice and per-cycle features cannot be traced to a code version.
     Mixing runs have no `parser_version`.
   - Value: medium. Effort: low.
   - Change: `ALTER TABLE tbl_cycling_data ADD COLUMN source_sha256 TEXT UNIQUE, ADD COLUMN parser_version TEXT;`
     and `ALTER TABLE tbl_mixing_run ADD COLUMN parser_version TEXT;`.
6. **A single `tbl_cell` or a view with a real key (recommendation 3).**
   - Evidence for: `tbl_cycling_data.record_id` is free text over three cell tables; `v_coating_features` has to
     join through three tables; `detect_record_type` does not recognise `SYN-CAT-` IDs, so `record_visible` is
     False for non-admins. Against: a view is cheaper than a new
     table.
   - Value: high. Effort: medium to high (touches three tables and pages).
   - Change: first `CREATE VIEW v_cell AS SELECT <id> AS cell_id, 'coin' AS kind, coating_id FROM tbl_coincell
     UNION ALL ...` (column names to be checked against the schema), then a foreign key later.

**Added by this work**
- Slot-die parameters: covered in rank 3.
- **`source` filter in `extract_cycle_features`**: `scripts/extract_cycle_features --all` would delete the
  per-cycle rows of Severson and synthetic files (`services/cycle_features.py` deletes from `tbl_cycle_summary` by
  `cycling_id`). Change: restrict the file list with `WHERE source = 'braid'`. Value: high (prevents data loss);
  effort: very low.
- **Cycle-life column**: C1 computes life in code from a constant. Change:
  `ALTER TABLE tbl_cycling_data ADD COLUMN cycles_to_80pct INTEGER;` (NULL if the cell never got there) so targets
  are stored, not recomputed. Value: medium; effort: low.
- **`feature_error` for empty features**: set it whenever extraction yields all NULLs, so empty rows cannot pass as
  extracted. One line in `save_analysis`. Value: medium; effort: very low.
- **NULL versus zero**: see rank 4.
- **Electrode sheet proposals, ranked in one line** (value over effort; details in the next section): BRAID coating
  ID as its own column; `tbl_electrode` rows with a template; coated sides; calendered thickness; formation outcome
  from a list; dry and filled cell mass; anode as an electrode row; punch position; dates; formulation from the
  material record.

## Electrode sheet
Full card: [cards/electrodes.md](cards/electrodes.md). **Proposal only. Nothing was applied, loaded or built.** All
names and IDs in the card are invented.

**The problem.** See REPORT_REAL.md (internal).

**The proposal.**
- `tbl_electrode`: one row per punched disc, cut sheet or pouch electrode, with a real foreign key to
  `tbl_coating`. Inputs are stored (areas, masses, thicknesses). Derived values (net mass, coat weight, density,
  porosity) are `GENERATED ALWAYS AS ... STORED` columns, so the database does the sums. A generated column is NULL
  if any input is NULL; masses and areas reject 0 and negatives; status comes from a fixed list.
- `tbl_cell_electrode`: which electrodes went into which cell (a multilayer pouch holds several).
- Ten upload rules (V1 to V10): reject blank, negative-mass and error-text rows; recompute porosity and reject
  values outside 0 to 1 (the key rule for ML, since a missing thickness otherwise gives a porosity several times too
  large); strip status words out of sample names; zero-pad coating IDs; reject duplicates; warn on a coat weight
  that disagrees with the sheet's own; never reject on a missing date.
- ML use: disc coat-weight spread within a coating is a possible second uniformity target next to the scan CV (a
  hypothesis, untested here); extra features and targets for capacity and formation models.
- **Mesys-to-disc check**: once a coating has a dry scan and discs, compare scan mean with disc mean per coating.
  This is the only ground-truth test of the Mesys parser, and it settles the unit question. The scan reads
  everything between its heads, so match scans to discs by number of coated sides.

```sql
-- Proposal only. Not applied. Safe to run twice.
SET ROLE hazbat_admin;

CREATE TABLE IF NOT EXISTS tbl_electrode (
    electrode_id          TEXT PRIMARY KEY,                 -- e.g. ABC-CAT-0001-E01
    coating_id            TEXT NOT NULL REFERENCES tbl_coating(coating_id),
    project               TEXT REFERENCES tbl_projects(project_name),
    polarity              TEXT NOT NULL CHECK (polarity IN ('cathode', 'anode')),
    qc_sample_name        TEXT,
    punched_on            DATE,                              -- NULL = not recorded
    geometry              TEXT CHECK (geometry IN ('coin_disc', 'pouch_electrode', 'square_sample', 'other')),
    area_cm2              NUMERIC CHECK (area_cm2 > 0),
    sides_coated          SMALLINT CHECK (sides_coated IN (1, 2)),
    foil_thickness_um     NUMERIC CHECK (foil_thickness_um > 0),
    foil_mass_mg          NUMERIC CHECK (foil_mass_mg > 0),
    gross_mass_mg         NUMERIC CHECK (gross_mass_mg > 0),
    thickness_before_um   NUMERIC CHECK (thickness_before_um > 0),
    thickness_after_um    NUMERIC CHECK (thickness_after_um > 0),
    true_density_g_cm3    NUMERIC CHECK (true_density_g_cm3 > 0),
    status                TEXT NOT NULL DEFAULT 'ok'
                          CHECK (status IN ('ok', 'dead', 'ripped', 'overcalendered', 'gas_analysis', 'other')),
    comment               TEXT,
    net_mass_mg           NUMERIC GENERATED ALWAYS AS (gross_mass_mg - foil_mass_mg) STORED,
    coat_weight_gsm       NUMERIC GENERATED ALWAYS AS
                              ((gross_mass_mg - foil_mass_mg) / area_cm2 * 10) STORED,
    net_thickness_um      NUMERIC GENERATED ALWAYS AS (thickness_after_um - foil_thickness_um) STORED,
    density_g_cm3         NUMERIC GENERATED ALWAYS AS
                              ((gross_mass_mg - foil_mass_mg) * 10
                               / NULLIF(area_cm2 * (thickness_after_um - foil_thickness_um), 0)) STORED,
    porosity              NUMERIC GENERATED ALWAYS AS
                              (1 - (gross_mass_mg - foil_mass_mg) * 10
                                   / NULLIF(area_cm2 * (thickness_after_um - foil_thickness_um), 0)
                                   / true_density_g_cm3) STORED,
    CONSTRAINT electrode_net_mass_positive CHECK (net_mass_mg IS NULL OR net_mass_mg > 0),
    CONSTRAINT electrode_net_thickness_positive CHECK (net_thickness_um IS NULL OR net_thickness_um > 0),
    CONSTRAINT electrode_porosity_range CHECK (porosity IS NULL OR porosity BETWEEN 0 AND 1)
);
CREATE INDEX IF NOT EXISTS idx_electrode_coating ON tbl_electrode (coating_id);

CREATE TABLE IF NOT EXISTS tbl_cell_electrode (
    record_id     TEXT NOT NULL,        -- coin cell, single or multilayer pouch ID; no foreign key
    electrode_id  TEXT NOT NULL REFERENCES tbl_electrode(electrode_id),
    position_no   INTEGER,              -- stack position, NULL = not recorded
    PRIMARY KEY (record_id, electrode_id)
);
CREATE INDEX IF NOT EXISTS idx_cell_electrode_record ON tbl_cell_electrode (record_id);

INSERT INTO tbl_unprivileged_tables (table_name) VALUES
    ('tbl_electrode'), ('tbl_cell_electrode')
ON CONFLICT (table_name) DO NOTHING;
-- Then rerun scripts.dbgen so hazbat_rw and hazbat_ro are granted access.
```

**Decisions for Andrew** (from the card): whether the coating-level `coat_weight_gsm` and `porosity` become
summaries of the electrodes (recommended, to avoid two sources of truth); whether the porosity CHECK is strict or
relaxed for over-calendered discs (recommended: relax to an upload warning for status other than `ok`); whether
electrode IDs are `<coating ID>-E<nn>`.

## Findings in existing code (not fixed)
From PROGRESS.md. All were left alone as the brief required.
- `scripts/extract_cycle_features.py` (`--all`, calling `services/cycle_features.py`): would delete per-cycle rows
  of non-.mpr sources (Severson, synthetic). Needs a `source = 'braid'` filter. Matters because it can destroy
  loaded open data.
- `detect_record_type` does not recognise `SYN-CAT-...` IDs, so `record_visible` is False for non-admins. Matters
  for project access, and shows ID detection by prefix is brittle.
- `load_form_options` lists every coating to every user, and `save_mixing_run` does not check the coating's project
  against the allowed list. Matters for project access (AGENTS.md says creating a record checks `project_visible`).
- Cycling upload route (`routers/cycling.py`): catches only `Psycopg2Error`, so a corrupt .mpr gives a 500, and
  analyses synchronously, so a large file blocks the request.
- Mixer upload accepts .xlsx only.
- ruff is not in `/opt/venv`; it exists only in the pre-commit cache, so lint cannot be run directly.
- `train_and_score` (mixer, `services/mixing_model.py`) fits a 200-tree boosting model on every second of data; 120
  stages took minutes.
- Mixer permutation importance is computed on training data (optimistic); the recorded note says the model "never
  saw it", which is true only stage-wise.
- BRAID-world cells have every feature NULL but no `feature_error`, so they look extracted.
- `save_analysis` keeps only the nine reduced features; temperature and resistance features are dropped.
- `model_registry` has no standard shape for the `coating` data type (U3 builds its own).
- Seen once, not reproduced: `tests/test_mixing_page.py::test_same_log_twice_rejected` failed in one full run and
  passed on every rerun (it leans on rows left by an earlier test).

## Independent review (stage 6)
A fresh reviewer, who had not seen the work, read the diff (`91b771e..HEAD`), this report, `PLANTED.md` and the
cards. It re-ran the U1, U2, C1 and most U3 numbers read-only and every one reproduced. It found no leakage that
invalidates a reported score: folds are grouped by coating, run or cell everywhere, anything fitted sits inside the
training fold, and every model has a Dummy baseline on the same folds. It found no real value at HEAD apart from the
two slips below, no SQL injection or path traversal, and every Mesys route calls `require_login` and filters by
project.

**Fixed**
- Effect 5 was labelled "partly"; it is now "no (not separable)". The learning-curve claim ("25 to 30 runs are
  needed") is reworded: it gives an attribution, not a usable prediction, and the n values are rough.
- Model choice on the reported folds (U2, U3, C1, U1 headline), in-sample permutation importance (U2, U3), the fixed
  5 % contamination of the within-scan Isolation Forest, and the C1 survivorship and circularity points are now
  stated in the report.
- A file-name fragment in `tests/test_cycling_protocol.py` (now invented).
- A file-name timestamp in `tests/test_mesys.py` was removed earlier (`b98254e`) but is still in history
  (added to the history item in Next steps).
- Nested comprehensions and identifiers that differ only by case in the new files, and an SQL column list in
  `ml_c1.load_cells` that came from an argument (now checked against a fixed tuple).
- Robustness in `services/mesys.py`: a zero or descending profile step, a scan count too large for its column and a
  race on the duplicate-file check now give a clean `MesysError` instead of a 500 (tests added). U1 now skips scans
  with no coated region instead of crashing, and the Severson loader no longer fails on short charge or time lists.
- The suite after these fixes: 426 passed; `pre-commit` passes.

**Recorded, not fixed**
- Statements about the real data were moved out of committed text into the gitignored
  `data/real/REPORT_REAL.md` on 23/11/2026.
- `services/cycle_protocol.py`: a file with 50 or more cycles is `long_term` even when it has three or more
  C-rates (a long rate test is mislabelled); the settings comment and material are read from fixed byte offsets and
  accepted if they are printable ASCII, so another EC-Lab version could store garbage text.
- `v_coating_features`: capacity retention is last passed discharge over first, whatever the file length or
  protocol, and is averaged over all of a cell's files, so on real data it is not like-for-like. `solids_fraction`
  is silently wrong if an ingredient mass is NULL.
- Weak tests: `tests/test_ml_u3.py` partly tests scikit-learn's `LeaveOneGroupOut`; one U2 test only asserts a
  positive metric; the learning-curve test asserts nothing about "found"; the loaded-world test depends on the dev
  database being loaded and on the generator not changing afterwards.
- The Mesys upload reads the whole body before the 20 MB check (as the mixing upload does), and its error message
  tells a non-admin whether a coating ID exists in another project (negligible).
- Library-style names that differ only by case (`Path`/`path`, `Request`/`request`) were left as the usual FastAPI
  idiom.

## Next steps
Ranked for Andrew.

**Decisions needed first**
1. Mesys unit (g/m2, mg/cm2 or other); then fill `tbl_coating_scan.unit`.
2. The start-up rule (alarm band, intervention band, fixed ramp, or relative to plateau), then re-summarise stored
   scans.
3. See REPORT_REAL.md (internal).
4. **History scrub before any push.** Commits before `a2c6dd6` still contain real values in
   `docs/data-formats/`, and commit `e3060a6` has a file-name timestamp in `tests/test_mesys.py` (removed
   in `b98254e`, still in history). Decide whether to rewrite history (or squash this branch onto a clean base) before the
   branch is ever pushed. Nothing has been pushed.
5. **Figures are not committed.** `.gitignore` line 13 ignores `figures/`, so the 16 files in
   `docs/ml-investigation/figures/` are untracked. Either add a negation rule such as
   `!docs/ml-investigation/figures/` to `.gitignore` (an edit I was not asked to make) or do a one-off
   `git add -f docs/ml-investigation/figures/` (denied in `.claude/settings.json`). Check first that they are all
   synthetic.
6. Read the cards' open points: the U1 headline chosen after seeing the scores, and the C1 model choice made on
   the reported held-out scores.

**Data to collect**
7. More real mixing runs with matching Mesys scans on the same BRAID coating ID. The synthetic learning curve
   suggests a few tens of runs before the main factor can be named, but no number of runs here gave a usable
   prediction, so treat 25 to 30 as a starting point for attribution only.
8. Process parameters for each coating (line speed, gap, dryer temperatures, side) and the number of coated sides.
9. Punched discs with masses, areas and calendered thickness, linked to a coating ID, to run the Mesys-to-disc
   check.
10. Cycling files run to 80 % of nominal capacity with a protocol label, for real C1 targets.

**Engineering**
11. Add the `source = 'braid'` filter to `extract_cycle_features` and a `feature_error` for empty features.
12. Add the protocol field to the cycling upload form, a nav link to `/mesys` and (if wanted) MCP tools for the
    three `/api/mesys` endpoints (each needs a template or `mcp_server.py` edit).
13. Store cycle life, `parser_version` and `source_sha256` on cycling files; then a cell view with a real key.
14. Build `tbl_electrode` and its upload when the lab agrees the rules.
15. Rerun U3 on a joined real dataset once enough runs exist; use knead energy alone or de-correlated energy
    features rather than both energy columns together.
