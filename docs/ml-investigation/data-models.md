# Data models for the ML demonstration

What exists on the branch today: `tbl_mixing_run/_stage/_log` (Eirich logs, fully parsed),
`tbl_coating` (with `mixing_id`), cell tables `tbl_coincell`, `tbl_slp`, `tbl_mlp`, and `tbl_cycling_data`
(stores the .mpr file path plus three summary numbers only). There is no Mesys table and no per-cycle table.

## Lineage the models rely on

```mermaid
erDiagram
    tbl_materials ||--o{ tbl_mixing_ingredient : "goes into"
    tbl_mixing_run ||--o{ tbl_mixing_ingredient : has
    tbl_mixing_run ||--o{ tbl_mixing_stage : has
    tbl_mixing_run ||--o{ tbl_coating : "slurry for"
    tbl_coating ||--o{ tbl_coating_scan : "NEW: wet + dry"
    tbl_coating_scan ||--o{ tbl_coating_scan_lane : "NEW: limits"
    tbl_coating_scan ||--o{ tbl_coating_scan_traverse : "NEW: rows"
    tbl_coating ||--o{ tbl_coincell : "cut into"
    tbl_coating ||--o{ tbl_slp : "cut into"
    tbl_coating ||--o{ tbl_mlp : "cut into"
    tbl_cycling_data ||--o{ tbl_cycling_cycle : "NEW: per cycle"
```

## New tables (sketch; adjust after the Mesys checks)

```sql
-- One Mesys CSV: the wet or dry gauge for a coating.
CREATE TABLE tbl_coating_scan (
    scan_id          SERIAL PRIMARY KEY,
    coating_id       TEXT NOT NULL REFERENCES tbl_coating(coating_id),
    gauge            TEXT NOT NULL CHECK (gauge IN ('wet', 'dry')),
    unit             TEXT,                 -- from the checks, e.g. 'g/m2'
    started_at       TIMESTAMPTZ,
    traverses        INTEGER,
    cd_start_mm      NUMERIC,              -- first profile column, e.g. 319.5
    cd_step_mm       NUMERIC,              -- e.g. 1
    -- uniformity summary, worked out at upload (coating edges trimmed)
    mean_value       NUMERIC,
    cv_percent       NUMERIC,              -- 100 · std / mean over all profile points
    cd_cv_percent    NUMERIC,              -- spread of the mean CD profile (edges, streaks)
    md_cv_percent    NUMERIC,              -- spread of traverse averages (drift along the web)
    out_of_intervention_pct NUMERIC,
    parser_version   TEXT NOT NULL,
    source_filename  TEXT,
    source_sha256    TEXT UNIQUE,
    UNIQUE (coating_id, gauge, source_sha256)
);

-- Lane bounds, target and control limits (once per scan if constant in the file).
CREATE TABLE tbl_coating_scan_lane (
    scan_id            INTEGER NOT NULL REFERENCES tbl_coating_scan(scan_id) ON DELETE CASCADE,
    lane_no            INTEGER NOT NULL CHECK (lane_no BETWEEN 1 AND 5),
    lower_edge, upper_edge, target, plus_alarm, plus_intervention,
    minus_intervention, minus_alarm, value_offset  NUMERIC,
    PRIMARY KEY (scan_id, lane_no)
);

-- One row per traverse; the CD profile kept as an array, so a file is hundreds of rows, not 250 x that.
CREATE TABLE tbl_coating_scan_traverse (
    scan_id            INTEGER NOT NULL REFERENCES tbl_coating_scan(scan_id) ON DELETE CASCADE,
    traverse_no        INTEGER NOT NULL,   -- Scan Count Absolute
    measured_at        TIMESTAMPTZ,
    x_position         NUMERIC,
    session_x_position NUMERIC,
    average            NUMERIC,
    lane_averages      NUMERIC[],          -- L1..L5
    profile            REAL[],             -- value at cd_start_mm + i · cd_step_mm
    PRIMARY KEY (scan_id, traverse_no)
);

-- Cycling: protocol label on the file, one row per full cycle.
ALTER TABLE tbl_cycling_data ADD COLUMN protocol TEXT
    CHECK (protocol IN ('formation', 'rate_test', 'long_term', 'gitt', 'eis', 'other'));
ALTER TABLE tbl_cycling_data ADD COLUMN source TEXT NOT NULL DEFAULT 'braid'; -- or 'severson_2019'

CREATE TABLE tbl_cycling_cycle (
    cycling_id              INTEGER NOT NULL REFERENCES tbl_cycling_data(cycling_id) ON DELETE CASCADE,
    cycle_no                INTEGER NOT NULL CHECK (cycle_no > 0),
    charge_capacity_mah     NUMERIC,
    discharge_capacity_mah  NUMERIC,
    coulombic_eff           NUMERIC,
    charge_energy_mwh       NUMERIC,
    discharge_energy_mwh    NUMERIC,
    mean_charge_v           NUMERIC,
    mean_discharge_v        NUMERIC,
    c_rate                  NUMERIC,
    PRIMARY KEY (cycling_id, cycle_no)
);
```

## Feature view: `v_coating_features` (one row per coating)
- mixing: `total_energy_kj`, `knead_energy_kj`, `peak_power_w`, stage count, total pause time, solids fraction
  from ingredient masses
- coating: `coat_weight_gsm`, `porosity`
- wet and dry scans: `cv_percent`, `cd_cv_percent`, `md_cv_percent`, edge-to-centre difference,
  out-of-intervention %, dry/wet mean ratio
- cells (when present): mean first-cycle efficiency and capacity retention of cells cut from the coating

## Demonstration models

| # | Model | Data | Target | What it shows |
|---|-------|------|--------|---------------|
| U1 | Uniformity metrics + scan anomaly detection | **real** scans (many traverses per file) | anomaly flag per traverse (Isolation Forest on profile shape), plus control-chart flags against the file's own intervention limits | Works on under 5 runs; visual. Shows wet vs dry and where defects sit across the web |
| U2 | Wet → dry prediction | real traverses matched on `xPosition`; grouped by session once there are several | dry traverse average from the wet one (matched by MD position) | Whether drying adds non-uniformity; honest with few runs, since folds are by coating |
| U3 | Mixing → coating uniformity (headline) | **synthetic** world (~30 runs), same code then run on the real runs | dry `cv_percent` | The lineage demo. Includes a learning curve showing how many real runs BRAID needs before the effect is detectable |
| M1 | Mixer power model (exists) | real + synthetic runs | power W | Already works; the pattern the others copy |
| C1 | Early-life cycle prediction | Severson in `tbl_cycling_cycle` | log(cycles to 80 %) | The same table and code accept BRAID's own .mpr files later |

Validation rule: CV folds are grouped by mixing run or coating, never random rows.

## Database recommendations to test in the report
1. Store Mesys uniformity summaries at upload, with `parser_version`, so models don't re-read CSVs.
2. Slot-die process parameters on `tbl_coating` (line speed, gap, dryer temperatures, side): the obvious
   missing features for uniformity.
3. A single `tbl_cell` (or a view with a real FK) so cycling links to a cell, not a free-text ID.
4. A protocol vocabulary on cycling files, so cells are compared like for like.
5. `source_sha256` and `parser_version` on every machine-data table.
6. Distinguish "not recorded" from zero everywhere.
