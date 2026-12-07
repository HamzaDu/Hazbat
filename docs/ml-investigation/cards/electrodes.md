# Electrode sheet: proposal (REPORT.md section "Electrode sheet")

Status: PROPOSAL ONLY. Nothing here has been applied, loaded or built. No electrode or cell from the workbook is in the
database, and bulk upload is unchanged. Every name, ID and number below is invented (`ABC-CAT-0001` style). What the real
workbook showed is in `data/real/cards_real/electrodes.md` (gitignored). Format notes are in
`docs/data-formats/electrodes.md`.

## 0. What the workbook is, in plain terms
See REPORT_REAL.md (internal).

## 1. Proposed table: `tbl_electrode`

One row per processed electrode (a punched disc, a cut sheet or a pouch electrode), cathode or anode.

Design choices, briefly:
- `coating_id` is a real foreign key to `tbl_coating`, so an electrode cannot exist without a coating (same idea as
  `tbl_coincell.coating_id` today).
- **Inputs are stored; derived numbers are computed by the database** (`GENERATED ALWAYS AS ... STORED`, a column
  Postgres fills in itself from other columns of the same row). Computing the sums in the table avoids spreadsheet formula errors on blank rows. A generated column is NULL
  if any input it needs is NULL.
- **NULL means "not recorded". Zero means "measured as zero".** A missing calendered thickness is NULL, so density and
  porosity are NULL, never a nonsense number. Mass and area columns reject 0 and negatives, so a zero cannot be
  entered by accident.
- Status comes from a fixed list instead of being typed into the sample name.
- `true_density_g_cm3` is stored on the row (copied from the formulation reference block at upload) because porosity
  needs it and the reference block is not in the database.
- Units are in the column names (`_mg`, `_um`, `_cm2`) so nobody has to guess.

```sql
-- Proposal only. Not applied. Same style as migrations/008_coating_features.sql: safe to run twice.
SET ROLE hazbat_admin;

CREATE TABLE IF NOT EXISTS tbl_electrode (
    electrode_id          TEXT PRIMARY KEY,                 -- e.g. ABC-CAT-0001-E01 (coating ID + E + number)
    coating_id            TEXT NOT NULL REFERENCES tbl_coating(coating_id),
    project               TEXT REFERENCES tbl_projects(project_name),
    polarity              TEXT NOT NULL CHECK (polarity IN ('cathode', 'anode')),
    qc_sample_name        TEXT,                              -- the name typed on the bench sheet, kept as written
    punched_on            DATE,                              -- NULL = not recorded
    geometry              TEXT CHECK (geometry IN ('coin_disc', 'pouch_electrode', 'square_sample', 'other')),
    area_cm2              NUMERIC CHECK (area_cm2 > 0),
    sides_coated          SMALLINT CHECK (sides_coated IN (1, 2)),
    foil_thickness_um     NUMERIC CHECK (foil_thickness_um > 0),
    foil_mass_mg          NUMERIC CHECK (foil_mass_mg > 0),  -- blank foil of this geometry
    gross_mass_mg         NUMERIC CHECK (gross_mass_mg > 0),
    thickness_before_um   NUMERIC CHECK (thickness_before_um > 0),  -- gross, before calendering
    thickness_after_um    NUMERIC CHECK (thickness_after_um > 0),   -- gross, after calendering
    true_density_g_cm3    NUMERIC CHECK (true_density_g_cm3 > 0),
    status                TEXT NOT NULL DEFAULT 'ok'
                          CHECK (status IN ('ok', 'dead', 'ripped', 'overcalendered', 'gas_analysis', 'other')),
    comment               TEXT,

    -- Derived by the database. NULL if an input is missing.
    net_mass_mg           NUMERIC GENERATED ALWAYS AS (gross_mass_mg - foil_mass_mg) STORED,
    coat_weight_gsm       NUMERIC GENERATED ALWAYS AS
                              ((gross_mass_mg - foil_mass_mg) / area_cm2 * 10) STORED,   -- mg/cm2 x 10 = g/m2
    net_thickness_um      NUMERIC GENERATED ALWAYS AS (thickness_after_um - foil_thickness_um) STORED,
    density_g_cm3         NUMERIC GENERATED ALWAYS AS
                              ((gross_mass_mg - foil_mass_mg) * 10
                               / NULLIF(area_cm2 * (thickness_after_um - foil_thickness_um), 0)) STORED,
    porosity              NUMERIC GENERATED ALWAYS AS
                              (1 - (gross_mass_mg - foil_mass_mg) * 10
                                   / NULLIF(area_cm2 * (thickness_after_um - foil_thickness_um), 0)
                                   / true_density_g_cm3) STORED,

    -- A disc that fails these is a data error, not an electrode.
    CONSTRAINT electrode_net_mass_positive CHECK (net_mass_mg IS NULL OR net_mass_mg > 0),
    CONSTRAINT electrode_net_thickness_positive CHECK (net_thickness_um IS NULL OR net_thickness_um > 0),
    CONSTRAINT electrode_porosity_range CHECK (porosity IS NULL OR porosity BETWEEN 0 AND 1)
);
CREATE INDEX IF NOT EXISTS idx_electrode_coating ON tbl_electrode (coating_id);

-- Which electrodes went into which cell. record_id is a coin cell, single-layer pouch or multilayer pouch ID
-- (tbl_coincell / tbl_slp / tbl_mlp), so there is no foreign key on it, as with tbl_cycling_data.record_id.
-- A multilayer pouch holds several cathodes and anodes, hence a link table rather than one column.
CREATE TABLE IF NOT EXISTS tbl_cell_electrode (
    record_id     TEXT NOT NULL,
    electrode_id  TEXT NOT NULL REFERENCES tbl_electrode(electrode_id),
    position_no   INTEGER,                                 -- stack position, NULL = not recorded
    PRIMARY KEY (record_id, electrode_id)
);
CREATE INDEX IF NOT EXISTS idx_cell_electrode_record ON tbl_cell_electrode (record_id);

INSERT INTO tbl_unprivileged_tables (table_name) VALUES
    ('tbl_electrode'), ('tbl_cell_electrode')
ON CONFLICT (table_name) DO NOTHING;
-- Then rerun scripts.dbgen (or restart the app) so hazbat_rw and hazbat_ro are granted access.
-- Pages and endpoints returning these rows must filter by project (get_allowed_projects).
```

How to read the SQL: `REFERENCES` makes the database refuse an electrode whose coating does not exist. `CHECK` refuses
bad values at the door. `GENERATED ... STORED` is a column the database fills in. `NULLIF(x, 0)` turns a zero into NULL
so a division gives NULL instead of an error. `ON CONFLICT DO NOTHING` makes the insert safe to repeat.

### How it fits the tables that already exist
- Today `tbl_coincell`, `tbl_slp` and `tbl_mlp` hold `coating_id` directly (the mlp holds `cat_coating_id` and
  `an_coating_id`), and `tbl_coincell.gsm` and `tbl_coating.coat_weight_gsm` / `porosity` are single hand-typed
  numbers. Those stay as they are; nothing is dropped or renamed.
- The new chain is coating -> electrode (`tbl_electrode.coating_id`) -> cell (`tbl_cell_electrode.record_id`). A cell's
  coating is then either the old direct column or reached through its electrodes. `v_coating_features` already counts
  a cell under its coating through the old columns, so it keeps working unchanged.
- Recommended rule: when a coating has electrodes, the coating-level `coat_weight_gsm` and `porosity` are treated as a
  summary of them (mean of status `ok` electrodes) and filled by the upload, not typed. Otherwise there are two
  sources of truth. (Decision for Andrew; not done here.)
- The cell-build part of sheet 2 would map onto columns that `tbl_mlp` lacks. Sketch, separate later migration:
  `dry_mass_g`, `filled_mass_g` (electrolyte mass is the difference), `formation_status` (fixed list: `not_started`,
  `formed`, `failed`, `cycling`, `done`), `measured_capacity_mah`, and `designed_capacity_mah`. `np_ratio` exists on
  `tbl_slp`; `tbl_mlp` has `ac_area_ratio` only.
- Anode IDs in the workbook (`XXXYZZ`) and the placeholder `Cu-foil` anode are cell-build labels, not coating IDs.
  `tbl_electrode.qc_sample_name` keeps the original label; `Cu-foil` becomes "no anode electrode row" (a lithium or
  blank-foil half-cell), not a fake electrode.

## 2. Validation rules at upload

The upload reads the sheet, then checks each row. A row that fails a **reject** rule is not loaded and is listed in the
upload report with its row number and the rule. A **warn** rule loads the row but sets `status` or flags it for review.
See REPORT_REAL.md (internal).

| # | Rule | Action | What it catches |
|---|------|--------|-----------------|
| V1 | Row has a sample name and a gross mass; otherwise it is a blank or template row | reject (silently skip fully blank rows) | formula-only rows between batches |
| V2 | Net mass (gross minus blank foil) is greater than 0 | reject | negative masses from template rows |
| V3 | No spreadsheet error text in any numeric cell (`#DIV/0!`, `#NAME?`, `#VALUE!`, `#REF!`) | reject | broken formulas |
| V4 | Porosity (recomputed, not read from the sheet) is between 0 and 1 | reject, report reason | calendered thickness missing so the net thickness is negative, or a disc pressed past true density |
| V5 | Calendered thickness present when porosity is wanted | warn | the cause of most V4 failures |
| V6 | Status words in the sample name (`dead`, `ripped`, `overcalendered`, `(gas analysis)`) are stripped out into `status`, and the clean name is kept | warn, auto-fix | status typed into the name |
| V7 | Coating ID found in the name is zero-padded to four digits (`ABC-CAT-1` and `ABC-CAT-7` become `ABC-CAT-0001` and `ABC-CAT-0007`), then must exist in `tbl_coating` | auto-fix then reject if unknown | unpadded and mixed IDs |
| V8 | One name, one electrode (no repeated `qc_sample_name` within a coating) | reject duplicate | copy-paste rows |
| V9 | Recomputed coat weight agrees with the sheet's own gsm column within 1 per cent | warn | wrong blank foil mass or area typed for the geometry |
| V10 | Date present | warn only (NULL allowed) | dates only on some rows |

See REPORT_REAL.md (internal).

Notes on the rules:
- Report each row once, with its first failing rule.
- V4 is the rule that matters for ML. Without it, a missing thickness quietly produces a porosity several times too
  large and would poison any model that uses porosity. Recomputing from inputs (the table above does) is safer than
  trusting the sheet's column.
- A calendered-past-true-density disc (status `overcalendered`) also fails V4; it should be loaded with
  `status = 'overcalendered'` and porosity NULL if the lab wants to keep the record, which the strict CHECK above does
  not allow. Decision for Andrew: strict CHECK (reject) or relaxed (store the inputs, hide porosity). Recommended:
  relax the CHECK to an upload warning for status other than `ok`.
- Sheet 2 rules (not in the table): reject measured capacity written as the word `failed` (store NULL and set
  `formation_status = 'failed'`); map status typos (`Fialed`) to the fixed list; treat the N:P column as NULL if it
  holds `#REF!`.

See REPORT_REAL.md (internal).

## 3. Features and targets for the ML models

Per electrode, then summarised per coating (the view's grain).

| Column | Source | Used as | Model |
|--------|--------|---------|-------|
| `coat_weight_gsm` spread within a coating (std, CV, range over status `ok` electrodes) | `tbl_electrode` | **uniformity ground truth**; target to compare with `dry_cv_percent` | U3 (mixing -> uniformity), U2 (wet -> dry) |
| mean `coat_weight_gsm`, `sides_coated` | `tbl_electrode` | feature, and the unit check in section 4 | U1/U2, Mesys check |
| `density_g_cm3`, `porosity`, `net_thickness_um` | `tbl_electrode` | feature (electrode structure) | C1-style cell models, capacity model |
| `np_ratio` (N:P) | cell build | feature | capacity and formation models |
| `electrolyte_mass_g` (filled minus dry) | cell build | feature | formation and first-cycle efficiency |
| `measured_capacity_mah / designed_capacity_mah` | cell build | **target**: capacity delivered against plan | capacity model |
| `formation_pass` (true / false from `formation_status`) | cell build | **target**: classification | formation model |
| solids fraction, knead energy (already in the view) | mixing | feature for the gsm-spread target | U3 |

Why this ties mixing to coating: the workbook's sample names record the slurry process (mixer scale and solids
content), so once discs are linked to a coating the disc coat-weight spread could be compared with the mixing run.
This is a hypothesis, not a result: nothing committed tests it. In the synthetic world the solids fraction does not
affect the dry scan CV (it sets the dry/wet ratio). The disc gsm spread is a possible second target for U3 next to
the scan CV, and is available for both discs and scans of the same coating once linked.

How `v_coating_features` would be extended (names only; nothing created):
- from `tbl_electrode`: `n_electrodes`, `n_electrodes_ok`, `disc_gsm_mean`, `disc_gsm_std`, `disc_gsm_cv_percent`,
  `disc_gsm_range`, `disc_density_mean`, `disc_porosity_mean`, `disc_net_thickness_mean`, `disc_sides_coated`,
  `n_electrodes_dead`.
- scan against disc: `scan_over_disc_gsm` (dry scan `mean_value` divided by `disc_gsm_mean`, see section 4).
- from the cell build, per coating: `mean_np_ratio`, `mean_electrolyte_mass_g`, `mean_measured_over_designed`,
  `formation_pass_fraction`.
- Missing stays NULL in every column. `AVG`, `STDDEV` and `COUNT FILTER (WHERE status = 'ok')` skip NULLs, so one
  missing thickness does not drag a mean to zero. A coating with fewer than three usable discs should give NULL for
  the spread, not a spread of one number.

## 4. The Mesys -> disc check

Aim: once a coating has **both a dry Mesys scan and punched discs**, check that the scan's coat weight agrees with
the discs. This is the only ground-truth test of the Mesys pipeline (foil estimate, trimming, unit).

Computation, per coating:
1. Take the newest dry scan of the coating: `dry_mean` (`mean_value`, net of the estimated foil level, over the trimmed,
   in-summary traverses).
2. Take the disc coat weight `disc_gsm_mean`: the mean of `coat_weight_gsm` over discs with `status = 'ok'` and at least
   three discs. Use only discs with the same `sides_coated` as the web was when it was scanned.
3. Ratio `r = dry_mean / disc_gsm_mean` per coating.
4. With five or more coatings, fit `disc_gsm_mean = k * dry_mean + c` and look at `k`, `c` and the rank correlation.
5. Within a coating, compare scan CV (`dry_cv_percent`, and `dry_md_cv_percent` along the web) with `disc_gsm_cv_percent`.
   Discs are punched from small areas, so the scan CV should be the same size or smaller than the disc CV, never far
   larger. Better still, if the punch position along the web is recorded (see section 5), compare the scan reading at
   that position with that disc.

**The unit question.** The scan file carries no unit. The disc gsm is grams per square metre (net mass per area). The
first unit guesses are g/m2 (`k` close to 1) or mg/cm2 (`k` close to 10 because 1 mg/cm2 is 10 g/m2). A through-web gauge reads everything between its heads. After
the second side is coated it reads the total of both sides, and a disc punched from a double-coated electrode has both
sides in its mass too. So the like-for-like comparison is: scan taken after the first pass against single-sided discs,
scan taken after the second pass against double-coated discs. A session that starts on one pass and continues onto the
second will read about one level and then about twice that level in one file. That is
why `sides_coated` is on the electrode row and why the scan should record how many sides were on the web.

What would **confirm** the Mesys pipeline:
- `k` is the same, within about 10 per cent, for single- and double-sided coatings once sides are matched, and is
  close to a round conversion (1 or 10), which settles the unit.
- The intercept `c` is small compared with the scatter. A large `c` means the foil level subtracted in the parser is
  wrong.
- Rank correlation across coatings is high (above about 0.8 with five or more coatings).
- Scan CV is no larger than a small multiple of disc CV.

What would **refute** it:
- `k` differs between single- and double-sided coatings after matching sides: the unit is not the same quantity, or the
  scan is not through-web.
- `k` is far from a round number (for example 3 or 0.4): the instrument is reporting something other than weight per
  area, or a calibration is in play.
- A large `c`: the foil estimate or the "gross versus net" assumption is wrong.
- Low rank correlation with a sensible `k`: the scan and the discs are not the same piece of web (position or
  coating mismatch), so fix the linking before judging the parser.

Caveat: this check needs a coating with both a dry scan and discs. See REPORT_REAL.md (internal). It can be run on the synthetic world; there the planted dry-to-disc
relation is known, so a test can assert that the check recovers it.

## 5. What to capture next, ranked (value / effort), limited to what this sheet shows

| Rank | Capture | Value | Effort |
|------|---------|-------|--------|
| 1 | BRAID coating ID (four-digit) as its own column on every sheet row, replacing the free-text sample name | Unlocks every join (coating -> electrode -> cell) | Low: one new column and a pick-list |
| 2 | `tbl_electrode` rows loaded with area, foil, gross mass, calendered thickness, status from a list | Gives gsm spread, density and porosity per coating; ground truth for the scan | Low to medium: table plus a template for upload |
| 3 | Number of coated sides (and which side was scanned) | Settles the Mesys unit question | Low |
| 4 | Calendered thickness on every disc | Porosity is the key structure feature | Low (bench habit) |
| 5 | Formation outcome as a fixed list, and measured capacity as a number only | Formation pass/fail target; stops words in number columns | Low |
| 6 | Dry and filled cell mass as numbers | Electrolyte mass feature | Low |
| 7 | Anode as its own electrode row linked to its coating, and an N:P computed rather than typed | Needed for balance features and for anode effects | Medium |
| 8 | Punch position along the web for each disc | Allows scan-versus-disc at the same position | Medium (new routine at the bench) |
| 9 | Date on every row | Ordering and batch effects | Low; low value alone |
| 10 | Formulation (active, carbon black, binder fractions) and true density from the material record rather than a spreadsheet block | Porosity stays correct when the recipe changes | Medium |

## Assumptions
- Electrode IDs are `<coating ID>-E<nn>`. Convention to be confirmed with the lab.
- A disc is "single" or "double" coated for the whole disc, not per side.
- Blank foil mass is looked up per geometry and foil, and stored on the electrode row.
- `coat_weight_gsm` is net mass divided by area, times 10 (milligrams per square centimetre to grams per square metre).
- `status = 'ok'` is the default and means "no problem noted", not "inspected and passed".
- The existing `tbl_coating.coat_weight_gsm` and `porosity` remain in place for now.
- Not decided here: whether to relax the porosity `CHECK` (section 2); this is for Andrew.
