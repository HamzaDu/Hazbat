# Progress

Rules from Andrew (23/11/2026): nothing real in anything committed, not even aggregate scores. Real results go
in `data/real/REPORT_REAL.md` and `data/real/notes_*.md` (gitignored). No downloads, no new dependencies.
Additive edits to existing code only; do not touch `routers/mcp_server.py` or existing templates. Never push.
Run tools from `/opt/venv/bin/` (bare `python3`, `pytest` and `pre-commit` do not see the venv here).

## Stage 0: done
- Ran `scripts.mpr_inspect`; columns and dtypes recorded in `docs/data-formats/biologic.md`.
- Scrubbed real values from all four files in `docs/data-formats/`. The earlier commits in git history still
  contain the old values; the repo is public, so Andrew should decide whether history needs rewriting
  before anything is pushed.

## Stage 1: done (mixer, mesys, biologic), checked in stage 2
Plain terms:
- Mixer: the summary block is now found in any column (the parser only looked in P:Q). Tests cover both layouts. `scripts/synth/mixer.py` makes 30 fake mixer logs.
- Mesys: `services/mesys.py` reads the CSV and works out uniformity numbers per scan. Three new tables
  (migration 006), a `/mesys` upload page, read-only `/api/mesys` endpoints checked against the user's
  projects. Router registered in `main.py`. `scripts/synth/mesys.py` makes wet and dry fake scans.
- Cycling: migration 007 adds a protocol label, source and settings columns to `tbl_cycling_data`, and extra
  per-cycle columns to the existing `tbl_cycle_summary`. Uploading a .mpr now also fills those and suggests
  a protocol (a failure is logged, never fails the upload). `scripts/load_severson.py` loads Severson-style
  JSON; `scripts/synth/cycling.py` makes fake cells.
- Shared fake world: `scripts/synth/world.py`, answer key in `docs/ml-investigation/PLANTED.md`.
- Schema: migrations 006 and 007 appended to `schemas/0000_schema.sql` (idempotent). Note `dbgen` only applies a
  schema file once, so an existing database needs the migration files run by hand (done for the dev database).

## Assumptions
- Used the existing `tbl_cycle_summary` for per-cycle rows instead of a new `tbl_cycling_cycle`
  (data-models.md said none existed; migration 005 has it). Sketch names map to `charge_mah`/`discharge_mah`.
- Cycle life for C1 is the first cycle at or below 80 % of 1.1 Ah nominal (no column for it yet).
- Mesys values are net of an estimated foil level; `unit` is NULL until confirmed.
- PLANTED.md lives in `docs/ml-investigation/` (committed) because `data/` is gitignored.
- Mixer upload takes .xlsx only.

## Open for Andrew
- Mesys unit and the start-up rule.
- See REPORT_REAL.md (internal).
- No protocol field on the cycling upload form (needs a template edit); protocol is auto-detected only.

## Findings in existing code (not fixed)
- `scripts.extract_cycle_features --all` would delete per-cycle rows of non-.mpr sources (Severson, synthetic).
  Needs a `source = 'braid'` filter. Do not run it on the dev database.
- `detect_record_type` does not recognise `SYN-CAT-...` IDs, so `record_visible` is False for non-admins.
- `load_form_options` lists every coating to every user; `save_mixing_run` does not check the coating's
  project against the allowed list.
- The upload route only catches Psycopg2Error (a corrupt .mpr gives a 500) and analyses synchronously.
- Mixer upload accepts .xlsx only.
- ruff is not in /opt/venv; it only exists in the pre-commit cache.

## Stage 2: done (fresh verifier)
- Full `pytest -v`: 379 passed. `pre-commit run --all-files`: all hooks pass.
- Fixed from the verifier's report: 15 over-long lines (E501), a nested comprehension in `services/mesys.py`
  (now a plain loop), a file name in a test (now a made-up one), and a flaky determinism test
  (the synthetic .xlsx embedded the current time; now fixed).
- Checked: world IDs line up across the three generators; `schemas/0000_schema.sql` applies cleanly to an empty
  database and matches the dev one; new endpoints all call `require_login`; no real values in tracked files.
- Seen once, not reproduced: `tests/test_mixing_page.py::test_same_log_twice_rejected` failed in one full run
  and passed on every rerun (it leans on rows left by the earlier test). Watch for it.
- Not covered by the verifier: line-by-line logic review of `services/mesys.py`, `cycle_protocol.py` and
  `cycle_tables.py` (stage 6 reviewer should).

## Stage 3: done (integration)
- `migrations/008_coating_features.sql` (and the end of `schemas/0000_schema.sql`): view `v_coating_features`,
  one row per coating. Mixing numbers, coating numbers, newest wet and dry scan numbers, dry/wet ratio, and
  per-coating first-cycle efficiency and capacity retention of its cells. Missing is NULL, never 0.
  Solids fraction is NULL unless a solvent is listed.
- `scripts/load_world.py`: `--synthetic` loads the 30-run world (materials, coatings, mixing runs, scans, cells,
  cycling) into the dev database; `--real` loads the files in `data/real/` under placeholder IDs
  (`REAL-...`, `MIX-REAL-0001`); each has a `--remove-` option. The synthetic world is loaded in the dev database. See REPORT_REAL.md (internal).
- See REPORT_REAL.md (internal).
- Checked the loaded world through the view: knead energy, solids fraction and dry/wet ratio match the world
  exactly; measured MD drift follows the planted one (r about 0.98); capacity retention follows the planted
  fade (r about -0.98); dry-scan CV tracks the planted CV (r about 0.73).
- Tests: `tests/test_coating_features.py` (9). The Mesys page tests now render their files with their own start
  time, because a scan file can only be loaded once and the loaded world holds the same bytes.
- Full `pytest`: 388 passed (about 3 minutes now the dev database is full); `pre-commit`: all hooks pass.

## Stage 4: done (five models, one subagent each)
Cards are in `docs/ml-investigation/cards/` (synthetic numbers only); real results are in
`data/real/cards_real/` (gitignored). Each model has `services/ml_<id>.py`, `scripts/ml_<id>.py`,
`tests/test_ml_<id>.py` and figures in `docs/ml-investigation/figures/`.
- U1 (scan anomaly): the Isolation Forest does NOT find the planted edge defect (AUC 0.3 to 0.5, random is 0.5);
  a plain edge-versus-centre statistic finds all three (AUC 1.0). The control chart ranks defect scans only
  because the lifted edge raises the lane average. Planted effect 4: partly.
- U2 (wet to dry): across coatings the wet reading does not beat the baseline (each coating dries by its own
  ratio); inside one coating wet predicts dry very well. Planted effect 3 recovered (r 0.98).
- U3 (mixing to uniformity, headline): the headline model does not beat the baseline on held-out runs. Effects 2
  and 3 recovered, 1 and 5 partly. Knead energy is named top in 80 % of random subsets at 25 runs.
- M1 (mixer power): synthetic about 0.95 R2 stage-wise and run-wise (simple generator rules, proves the pipeline
  only).
- C1 (early-life cycling): R2 about 0.99 on 60 synthetic Severson-shaped cells (planted signal, pipeline proof
  only). The 120 world cells never reach 80 %, so they are only ordered.
- Dev database now also holds 60 synthetic Severson-shaped cells (`SYN-SEV-001..060`) and about 12 model-run
  rows from the scripts; re-running a script adds more rows.
- Full `pytest`: 419 passed; `pre-commit`: all hooks pass.

## Stage 5: done (electrode sheet proposal)
- `docs/ml-investigation/cards/electrodes.md`: proposal only (`tbl_electrode` and a link table as SQL, ten upload
  rules, ML features, the Mesys-to-disc check, ranked capture list). Nothing applied or loaded.

## Findings in existing code added in stage 4 (not fixed)
- `train_and_score` (mixer) fits 200-tree boosting on every second; 120 stages took minutes.
- Mixer permutation importance is computed on training data (optimistic); its recorded note says "never saw it",
  true only stage-wise.
- BRAID-world cells have every feature NULL but no `feature_error`, so they look extracted.
- `save_analysis` keeps only the nine reduced features (temperature and resistance features are dropped).
- `model_registry` has no standard shape for the 'coating' data type (U3 builds its own).
- One model subagent spawned a no-op subagent of its own; it changed nothing.

## Stage 6: done (fresh reviewer)
- The reviewer reproduced every number it re-ran and found no leakage that invalidates a score. Findings fixed
  or recorded: see "Independent review (stage 6)" in `REPORT.md`.
- Fixed: effect 5 label and the learning-curve wording, undisclosed caveats, a file-name fragment in
  a test, nested comprehensions, case-only identifiers, `load_cells` column check, Mesys/U1/Severson robustness.
- A file-name timestamp is also in the history of `e3060a6` (removed since); added to the history-scrub item.
- Full `pytest`: 426 passed; `pre-commit`: all hooks pass.
- Open for Andrew: the 16
  synthetic figures are untracked because `.gitignore` ignores `figures/`.

## Stage 7: Summary written last in `REPORT.md`.

## Stage 8: real Severson cells for C1 (done)
- Downloaded the open batch of 2017-06-30 (2.0 GB; the batch 1 file could not be located through the data site's
  API) into `data/open/severson/` (covered by the `data/` ignore). `scripts.load_severson` reads `.mat` files with h5py;
  C1 re-run on 43 real cells (run 439); card, `REPORT.md` and `talk_figures/6_c1_severson_real` updated.

## Next
- Andrew's review. Nothing has been pushed. Decisions are listed under "Next steps" in `REPORT.md`.

## Blockers
- None.
