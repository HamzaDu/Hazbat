-- BMAC PostgreSQL schema
-- Migrated from the Access backend, same ID convention and relationships,
-- but with FK constraints enforced natively by Postgres.

CREATE TABLE IF NOT EXISTS tbl_projects (
    project_name    TEXT PRIMARY KEY,
    active          BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE TABLE IF NOT EXISTS tbl_materials (
    material_id     TEXT PRIMARY KEY,
    chemistry       TEXT,
    supplier        TEXT,
    date_received   DATE,
    quantity_kg     NUMERIC,
    location        TEXT,
    availability    TEXT,
    notes           TEXT
);

CREATE TABLE IF NOT EXISTS tbl_coating (
    coating_id      TEXT PRIMARY KEY,
    material_id     TEXT NOT NULL REFERENCES tbl_materials(material_id),
    project         TEXT REFERENCES tbl_projects(project_name),
    coating_date    DATE,
    made_by         TEXT,
    coat_weight_gsm NUMERIC,
    porosity        NUMERIC,
    notes           TEXT
);

INSERT INTO tbl_projects (project_name, active) VALUES
    ('LEAP', TRUE),
    ('FAST', TRUE),
    ('Shared', TRUE)
ON CONFLICT (project_name) DO NOTHING;


CREATE TABLE IF NOT EXISTS tbl_slp (
    slp_id              TEXT PRIMARY KEY,
    coating_id           TEXT NOT NULL REFERENCES tbl_coating(coating_id),
    project               TEXT REFERENCES tbl_projects(project_name),
    date_made             DATE,
    made_by               TEXT,
    electrolyte           TEXT,
    formation_capacity    NUMERIC,
    np_ratio              NUMERIC,
    notes                 TEXT
);

CREATE TABLE IF NOT EXISTS tbl_coincell (
    coincell_id         TEXT PRIMARY KEY,
    coating_id            TEXT NOT NULL REFERENCES tbl_coating(coating_id),
    project                TEXT REFERENCES tbl_projects(project_name),
    date_made              DATE,
    made_by                TEXT,
    electrolyte            TEXT,
    formation_capacity     NUMERIC,
    cell_type              TEXT,
    gsm                    NUMERIC,
    notes                  TEXT
);

CREATE TABLE IF NOT EXISTS tbl_mlp (
    mlp_id              TEXT PRIMARY KEY,
    cat_coating_id       TEXT NOT NULL REFERENCES tbl_coating(coating_id),
    an_coating_id        TEXT NOT NULL REFERENCES tbl_coating(coating_id),
    project               TEXT REFERENCES tbl_projects(project_name),
    date_made             DATE,
    electrolyte           TEXT,
    cell_capacity         NUMERIC,
    ac_area_ratio         NUMERIC,
    cathode_count         INTEGER CHECK (cathode_count BETWEEN 1 AND 100),  -- NULL = not recorded
    anode_count           INTEGER GENERATED ALWAYS AS (cathode_count + 1) STORED
);

CREATE TABLE IF NOT EXISTS tbl_users (
    user_id         SERIAL PRIMARY KEY,
    username        TEXT UNIQUE NOT NULL,
    password_hash   TEXT NOT NULL,
    full_name       TEXT,
    is_admin        BOOLEAN NOT NULL DEFAULT FALSE,
    locked          BOOLEAN NOT NULL DEFAULT FALSE,
    twofa_interval  INTERVAL NOT NULL DEFAULT '0 seconds'
);

-- Which projects each (non-admin) user can see. Read at login.
CREATE TABLE IF NOT EXISTS tbl_user_projects (
    user_id         INTEGER NOT NULL REFERENCES tbl_users(user_id) ON DELETE CASCADE,
    project_name    TEXT NOT NULL REFERENCES tbl_projects(project_name),
    PRIMARY KEY (user_id, project_name)
);

-- API keys for non-browser clients. Only a hash of each key is stored.
CREATE TABLE IF NOT EXISTS tbl_api_keys (
    key_id          SERIAL PRIMARY KEY,
    user_id         INTEGER NOT NULL REFERENCES tbl_users(user_id) ON DELETE CASCADE,
    name            TEXT NOT NULL,
    key_hash        TEXT UNIQUE NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_used_at    TIMESTAMPTZ,
    expires_at      TIMESTAMPTZ,
    revoked_at      TIMESTAMPTZ
);

-- Second factors. data holds what the method needs, so a new method needs no schema change.
CREATE TABLE IF NOT EXISTS tbl_user_2fa (
    id              SERIAL PRIMARY KEY,
    user_id         INTEGER NOT NULL REFERENCES tbl_users(user_id) ON DELETE CASCADE,
    method          TEXT NOT NULL,
    name            TEXT NOT NULL,
    data            JSONB NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    confirmed_at    TIMESTAMPTZ,
    last_used_at    TIMESTAMPTZ
);

-- Single-use recovery codes, stored hashed.
CREATE TABLE IF NOT EXISTS tbl_user_recovery_codes (
    id              SERIAL PRIMARY KEY,
    user_id         INTEGER NOT NULL REFERENCES tbl_users(user_id) ON DELETE CASCADE,
    code_hash       TEXT NOT NULL,
    used_at         TIMESTAMPTZ
);

-- Uploaded BioLogic .mpr cycling files, linked to a cell record.
CREATE TABLE IF NOT EXISTS tbl_cycling_data (
    cycling_id        SERIAL PRIMARY KEY,
    record_id         TEXT NOT NULL,
    filename          TEXT,
    file_path         TEXT NOT NULL,
    num_points        INTEGER,
    max_capacity_mah  NUMERIC,
    num_cycles        INTEGER,
    uploaded_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Tables the read/write and read-only roles may use. Every other table is admin-only.
-- A later file that adds a non-sensitive table inserts it here.
CREATE TABLE IF NOT EXISTS tbl_unprivileged_tables (
    table_name      TEXT PRIMARY KEY
);

INSERT INTO tbl_unprivileged_tables (table_name) VALUES
    ('tbl_projects'),
    ('tbl_materials'),
    ('tbl_coating'),
    ('tbl_slp'),
    ('tbl_coincell'),
    ('tbl_mlp'),
    ('tbl_cycling_data')
ON CONFLICT (table_name) DO NOTHING;

-- Certificates of Analysis (COA) attached to a material. Several versions can be
-- kept per material; pages show the newest. Files live in uploads/coa/<material_id>/.
-- preview_path is a PDF copy used for in-browser preview (the original for PDFs,
-- a LibreOffice conversion for Word files; NULL if conversion failed).
CREATE TABLE IF NOT EXISTS tbl_material_coa (
    coa_id          SERIAL PRIMARY KEY,
    material_id     TEXT NOT NULL REFERENCES tbl_materials(material_id) ON DELETE CASCADE,
    filename        TEXT NOT NULL,
    file_kind       TEXT NOT NULL CHECK (file_kind IN ('pdf', 'docx', 'doc')),
    file_path       TEXT NOT NULL,
    preview_path    TEXT,
    size_bytes      INTEGER NOT NULL,
    sha256          TEXT NOT NULL,
    uploaded_by     TEXT,
    uploaded_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_material_coa_material ON tbl_material_coa (material_id, uploaded_at DESC);

INSERT INTO tbl_unprivileged_tables (table_name) VALUES
    ('tbl_material_coa')
ON CONFLICT (table_name) DO NOTHING;

-- Synthesis steps for a material, in order. step_no starts at 1.
-- The UNIQUE constraint's index also serves lookups by material.
CREATE TABLE IF NOT EXISTS tbl_material_synthesis_step (
    step_id         SERIAL PRIMARY KEY,
    material_id     TEXT NOT NULL REFERENCES tbl_materials(material_id) ON DELETE CASCADE,
    step_no         INTEGER NOT NULL CHECK (step_no > 0),
    step_type       TEXT NOT NULL,
    temperature_c   NUMERIC CHECK (temperature_c BETWEEN -273 AND 2000),
    duration_h      NUMERIC CHECK (duration_h > 0),
    atmosphere      TEXT,
    equipment       TEXT,
    notes           TEXT,
    performed_by    TEXT,
    performed_on    DATE,
    UNIQUE (material_id, step_no)
);

INSERT INTO tbl_unprivileged_tables (table_name) VALUES
    ('tbl_material_synthesis_step')
ON CONFLICT (table_name) DO NOTHING;
-- Mixing (slurry) runs: the run, its ingredients, its stages and the 1 Hz mixer log.
-- A coating points at the slurry it was made from (tbl_coating.mixing_id).
CREATE TABLE IF NOT EXISTS tbl_mixing_run (
    mixing_id               TEXT PRIMARY KEY,                 -- e.g. MIX-0001
    project                 TEXT REFERENCES tbl_projects(project_name),
    mixer                   TEXT NOT NULL DEFAULT 'Eirich',
    started_at              TIMESTAMPTZ,
    duration_s              INTEGER CHECK (duration_s >= 0),
    total_energy_kj         NUMERIC,                          -- from the mixer's own summary
    first_addition_energy_kj NUMERIC,
    knead_energy_kj         NUMERIC,
    peak_power_w            NUMERIC,
    made_by                 TEXT,
    source_filename         TEXT,
    source_sha256           TEXT,                             -- stops the same log being loaded twice
    notes                   TEXT,
    UNIQUE (source_sha256)
);

-- What went into the slurry. Each ingredient is a material already in tbl_materials.
CREATE TABLE IF NOT EXISTS tbl_mixing_ingredient (
    mixing_id       TEXT NOT NULL REFERENCES tbl_mixing_run(mixing_id) ON DELETE CASCADE,
    material_id     TEXT NOT NULL REFERENCES tbl_materials(material_id),
    role            TEXT,                                     -- active material, binder, conductive additive, solvent ...
    mass_g          NUMERIC CHECK (mass_g > 0),
    added_in_stage  INTEGER,                                  -- stage_no it was added before; NULL if unknown
    PRIMARY KEY (mixing_id, material_id)
);

-- A rotor-on period of the run, worked out from the log (services/mixing.py).
CREATE TABLE IF NOT EXISTS tbl_mixing_stage (
    mixing_id       TEXT NOT NULL REFERENCES tbl_mixing_run(mixing_id) ON DELETE CASCADE,
    stage_no        INTEGER NOT NULL CHECK (stage_no > 0),
    start_s         INTEGER NOT NULL,
    duration_s      INTEGER NOT NULL CHECK (duration_s > 0),
    pause_before_s  INTEGER NOT NULL DEFAULT 0,               -- rotor-off time before the stage (additions, scraping)
    rotor_rpm       NUMERIC,
    pan_rpm         NUMERIC,
    mean_power_w    NUMERIC,
    peak_power_w    NUMERIC,
    energy_kj       NUMERIC,
    PRIMARY KEY (mixing_id, stage_no)
);

-- The raw log, one row per second. Redundant columns (m/s, kJ, kWh) are not stored.
CREATE TABLE IF NOT EXISTS tbl_mixing_log (
    mixing_id           TEXT NOT NULL REFERENCES tbl_mixing_run(mixing_id) ON DELETE CASCADE,
    t_s                 INTEGER NOT NULL,                     -- seconds since the first row
    rotor_rpm           NUMERIC,
    rotor_power_w       NUMERIC,
    pan_rpm             NUMERIC,
    pan_power_w         NUMERIC,
    temperature_c       NUMERIC,
    total_power_w       NUMERIC,
    cumulative_energy_j NUMERIC,
    PRIMARY KEY (mixing_id, t_s)
);

-- The link to coatings: the slurry a coating was made from (NULL when unknown).
ALTER TABLE tbl_coating
    ADD COLUMN IF NOT EXISTS mixing_id TEXT REFERENCES tbl_mixing_run(mixing_id);
CREATE INDEX IF NOT EXISTS idx_coating_mixing ON tbl_coating (mixing_id);

INSERT INTO tbl_unprivileged_tables (table_name) VALUES
    ('tbl_mixing_run'), ('tbl_mixing_ingredient'), ('tbl_mixing_stage'), ('tbl_mixing_log')
ON CONFLICT (table_name) DO NOTHING;

-- Current collector foils (standard thicknesses; the page builds the names). Used by the foil dropdown on the
-- coating's process page; a foil that is no longer bought is set inactive, not deleted.
CREATE TABLE IF NOT EXISTS tbl_foils (
    foil_id         TEXT PRIMARY KEY,                         -- e.g. AL-15
    material        TEXT NOT NULL CHECK (material IN ('Al', 'Cu')),
    thickness_um    NUMERIC NOT NULL CHECK (thickness_um > 0),
    active          BOOLEAN NOT NULL DEFAULT TRUE
);

INSERT INTO tbl_foils (foil_id, material, thickness_um) VALUES
    ('AL-15', 'Al', 15),
    ('AL-12', 'Al', 12),
    ('CU-12', 'Cu', 12),
    ('CU-10', 'Cu', 10),
    ('CU-8',  'Cu', 8)
ON CONFLICT (foil_id) DO NOTHING;

-- The foil a coating is on, and the true (skeletal) density of a material, which
-- the porosity calculation needs (services/process.py).
ALTER TABLE tbl_coating
    ADD COLUMN IF NOT EXISTS foil_id TEXT REFERENCES tbl_foils(foil_id);
ALTER TABLE tbl_materials
    ADD COLUMN IF NOT EXISTS true_density_g_cm3 NUMERIC CHECK (true_density_g_cm3 > 0);

-- Drying of a coating: a hot plate or vacuum oven in the lab, a floating oven on
-- the pilot line. The fields only one method uses are NULL for the others.
CREATE TABLE IF NOT EXISTS tbl_drying (
    drying_id           SERIAL PRIMARY KEY,
    coating_id          TEXT NOT NULL REFERENCES tbl_coating(coating_id) ON DELETE CASCADE,
    method              TEXT NOT NULL CHECK (method IN ('hot_plate', 'floating_oven', 'vacuum_oven')),
    setpoint_c          NUMERIC CHECK (setpoint_c BETWEEN 0 AND 400),
    duration_min        NUMERIC CHECK (duration_min > 0),
    web_speed_m_min     NUMERIC CHECK (web_speed_m_min > 0),   -- floating oven
    zone_temps_c        TEXT,                                  -- floating oven, e.g. "80, 100, 120"
    atmosphere          TEXT,
    notes               TEXT,
    performed_by        TEXT,
    performed_on        DATE
);
CREATE INDEX IF NOT EXISTS idx_drying_coating ON tbl_drying (coating_id);

-- Calendering passes of a coating (a roller calender with a manually set gap).
-- The gap is the setting; the measured thicknesses are the result.
CREATE TABLE IF NOT EXISTS tbl_calendering (
    calendering_id      SERIAL PRIMARY KEY,
    coating_id          TEXT NOT NULL REFERENCES tbl_coating(coating_id) ON DELETE CASCADE,
    pass_no             INTEGER NOT NULL CHECK (pass_no > 0),
    gap_um              NUMERIC CHECK (gap_um > 0),
    roll_temp_c         NUMERIC CHECK (roll_temp_c BETWEEN 0 AND 300),
    thickness_before_um NUMERIC CHECK (thickness_before_um > 0),   -- electrode incl. foil
    thickness_after_um  NUMERIC CHECK (thickness_after_um > 0),
    notes               TEXT,
    performed_by        TEXT,
    performed_on        DATE,
    UNIQUE (coating_id, pass_no)
);

INSERT INTO tbl_unprivileged_tables (table_name) VALUES
    ('tbl_foils'), ('tbl_drying'), ('tbl_calendering')
ON CONFLICT (table_name) DO NOTHING;

-- Cycle summaries, cell features and the model registry (migrations/005_cycling_ml.sql).
-- Filled by scripts/extract_cycle_features.py and the training scripts, not by the pages.
-- Model values are DOUBLE PRECISION, not NUMERIC, so they come back as floats.

-- One row per full cycle of an uploaded .mpr file (services/cycle_features.py).
-- Cycles the quality gate drops are kept with passed_gate = FALSE, so the gate can be reported.
CREATE TABLE IF NOT EXISTS tbl_cycle_summary (
    cycling_id      INTEGER NOT NULL REFERENCES tbl_cycling_data(cycling_id) ON DELETE CASCADE,
    record_id       TEXT NOT NULL,
    cycle_no        INTEGER NOT NULL CHECK (cycle_no > 0),
    discharge_mah   DOUBLE PRECISION CHECK (discharge_mah >= 0),
    charge_mah      DOUBLE PRECISION CHECK (charge_mah >= 0),
    coulombic_eff   DOUBLE PRECISION CHECK (coulombic_eff > 0),
    charge_time_s   DOUBLE PRECISION CHECK (charge_time_s >= 0),
    passed_gate     BOOLEAN NOT NULL DEFAULT TRUE,
    PRIMARY KEY (cycling_id, cycle_no)
);
CREATE INDEX IF NOT EXISTS idx_cycle_summary_record ON tbl_cycle_summary (record_id);

-- Early-life features of one .mpr file (Severson et al. 2019): the ones a .mpr can give
-- (REDUCED_FEATURES). Capacity in Ah, charge time in minutes. Internal resistance and
-- temperature are not recorded yet; add their columns when they are. Features are NULL when
-- the test is too short; feature_error says why.
CREATE TABLE IF NOT EXISTS tbl_cell_features (
    cycling_id          INTEGER PRIMARY KEY REFERENCES tbl_cycling_data(cycling_id) ON DELETE CASCADE,
    record_id           TEXT NOT NULL,
    n_cycles            INTEGER CHECK (n_cycles >= 0),
    log_var_dq          DOUBLE PRECISION,
    log_abs_min_dq      DOUBLE PRECISION,
    log_abs_skew_dq     DOUBLE PRECISION,
    log_abs_kurt_dq     DOUBLE PRECISION,
    qd_cycle2           DOUBLE PRECISION,
    qd_max_minus_cycle2 DOUBLE PRECISION,
    fade_slope          DOUBLE PRECISION,
    fade_intercept      DOUBLE PRECISION,
    charge_time_2to6    DOUBLE PRECISION,
    v_grid_max          DOUBLE PRECISION,                 -- voltage range of the ΔQ(V) curve
    v_grid_min          DOUBLE PRECISION,
    gate                JSONB NOT NULL DEFAULT '[]',      -- the check_cycles() report
    feature_error       TEXT,
    computed_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_cell_features_record ON tbl_cell_features (record_id);

-- Every model training run, for any data type (mixing, cycling, ...). One row per model and
-- split; metrics holds the full scores and the shared result shape (importance, scatter).
CREATE TABLE IF NOT EXISTS tbl_model_runs (
    run_id          SERIAL PRIMARY KEY,
    data_type       TEXT NOT NULL,                        -- 'mixing', 'cycling'
    model           TEXT NOT NULL,                        -- e.g. 'Gradient boosting', 'Linear fade'
    target          TEXT NOT NULL,
    features        TEXT[] NOT NULL DEFAULT '{}',
    split_method    TEXT NOT NULL,                        -- e.g. 'leave-one-stage-out'
    n_train         INTEGER CHECK (n_train >= 0),
    n_test          INTEGER CHECK (n_test >= 0),
    metric_name     TEXT NOT NULL,                        -- e.g. 'MAE (W)', 'MAPE (%)'
    metric          DOUBLE PRECISION,
    baseline_metric DOUBLE PRECISION,
    metrics         JSONB NOT NULL DEFAULT '{}',
    params          JSONB NOT NULL DEFAULT '{}',
    data_source     TEXT,                                 -- input files and their SHA-256
    code_version    TEXT,                                 -- git commit
    trained_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_model_runs_type ON tbl_model_runs (data_type, trained_at DESC);

INSERT INTO tbl_unprivileged_tables (table_name) VALUES
    ('tbl_cycle_summary'), ('tbl_cell_features'), ('tbl_model_runs')
ON CONFLICT (table_name) DO NOTHING;

-- Mesys coating scans: one wet or dry gauge file per coating, its lane limits and one row per traverse.
-- For an existing database run once:
--   gosu postgres psql -d bmac -v ON_ERROR_STOP=1 -f migrations/006_mesys.sql
-- then rerun scripts.dbgen (or restart the app) to grant the roles access.
-- (new databases get this from schemas/0000_schema.sql)
-- Filled by services/mesys.py at upload. Format notes: docs/data-formats/mesys.md.

-- Create the tables as their owner, so scripts.dbgen can grant them to the other roles.

-- One Mesys CSV: the wet or dry gauge for a coating. The uniformity summary is worked out
-- at upload from the traverses that are not start-up, with the coating edges trimmed using
-- the profile. Values are net of the uncoated foil level (foil_level) estimated from the profile.
CREATE TABLE IF NOT EXISTS tbl_coating_scan (
    scan_id                  SERIAL PRIMARY KEY,
    coating_id               TEXT NOT NULL REFERENCES tbl_coating(coating_id),
    gauge                    TEXT NOT NULL CHECK (gauge IN ('wet', 'dry')),
    unit                     TEXT,                         -- not in the file; NULL until confirmed
    started_at               TIMESTAMPTZ,                  -- first traverse
    traverses                INTEGER NOT NULL CHECK (traverses > 0),
    startup_traverses        INTEGER NOT NULL DEFAULT 0,   -- leading traverses outside the alarm band
    summary_traverses        INTEGER NOT NULL DEFAULT 0,   -- coated, not start-up: the ones the summary uses
    cd_start_mm              NUMERIC,                      -- first profile column
    cd_step_mm               NUMERIC,
    profile_points           INTEGER,
    coated_start_mm          NUMERIC,                      -- coating edges found from the profile
    coated_end_mm            NUMERIC,
    foil_level               NUMERIC,                      -- profile reading off the coating
    mean_value               NUMERIC,
    cv_percent               NUMERIC,                      -- 100 * std / mean over all trimmed profile points
    cd_cv_percent            NUMERIC,                      -- spread of the mean CD profile (edges, streaks)
    md_cv_percent            NUMERIC,                      -- spread of traverse averages (drift along the web)
    out_of_intervention_pct  NUMERIC,                      -- NULL if the file has no limits
    edge_centre_diff_percent NUMERIC,                      -- outer edge bands vs centre, % of centre
    parser_version           TEXT NOT NULL,
    source_filename          TEXT,
    source_sha256            TEXT,                         -- stops the same file being loaded twice
    uploaded_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (source_sha256)
);
CREATE INDEX IF NOT EXISTS idx_coating_scan_coating ON tbl_coating_scan (coating_id);

-- Lane bounds, target and control limits, once per scan. The limits are constant through a file;
-- the lane edges follow the web in real files, so the median is kept.
-- Only lanes that hold data get a row.
CREATE TABLE IF NOT EXISTS tbl_coating_scan_lane (
    scan_id             INTEGER NOT NULL REFERENCES tbl_coating_scan(scan_id) ON DELETE CASCADE,
    lane_no             INTEGER NOT NULL CHECK (lane_no BETWEEN 1 AND 5),
    lower_edge          NUMERIC,                           -- CD mm
    upper_edge          NUMERIC,
    target              NUMERIC,
    plus_alarm          NUMERIC,
    plus_intervention   NUMERIC,
    minus_intervention  NUMERIC,
    minus_alarm         NUMERIC,
    value_offset        NUMERIC,
    PRIMARY KEY (scan_id, lane_no)
);

-- One row per traverse; the CD profile is an array (NULL where the gauge left a blank).
CREATE TABLE IF NOT EXISTS tbl_coating_scan_traverse (
    scan_id             INTEGER NOT NULL REFERENCES tbl_coating_scan(scan_id) ON DELETE CASCADE,
    traverse_no         INTEGER NOT NULL,                  -- Scan Count Absolute
    measured_at         TIMESTAMPTZ,
    x_position          NUMERIC,                           -- along the coating: matches wet to dry
    session_x_position  NUMERIC,
    scan_count          INTEGER,
    average             NUMERIC,
    lane_averages       NUMERIC[],                         -- L1..L5, NULL where the lane is empty
    is_startup          BOOLEAN NOT NULL DEFAULT FALSE,    -- web still ramping up (outside the alarm band)
    in_summary          BOOLEAN NOT NULL DEFAULT FALSE,    -- coated and not start-up
    profile             REAL[],                            -- value at cd_start_mm + i * cd_step_mm
    PRIMARY KEY (scan_id, traverse_no)
);

INSERT INTO tbl_unprivileged_tables (table_name) VALUES
    ('tbl_coating_scan'), ('tbl_coating_scan_lane'), ('tbl_coating_scan_traverse')
ON CONFLICT (table_name) DO NOTHING;

-- Protocol label, source and file settings on cycling files, and extra per-cycle columns
-- (new databases get them from schemas/0000_schema.sql).
-- Run once:  gosu postgres psql -d bmac -v ON_ERROR_STOP=1 -f migrations/007_cycling_protocol.sql
-- Filled at upload (services/cycle_protocol.py) and by scripts/load_severson.py.

-- Create the columns as the table owner.

-- Protocol label, auto-suggested at upload. NULL means not labelled yet.
ALTER TABLE tbl_cycling_data
    ADD COLUMN IF NOT EXISTS protocol TEXT
        CHECK (protocol IN ('formation', 'rate_test', 'long_term', 'gitt', 'eis', 'other'));
-- Where the file came from: 'braid' (an upload), 'severson_2019' (open data), 'synthetic' (tests).
ALTER TABLE tbl_cycling_data
    ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'braid';
-- From the .mpr settings module (or the file name): free-text comment, electrode material, technique.
ALTER TABLE tbl_cycling_data ADD COLUMN IF NOT EXISTS settings_comment TEXT;
ALTER TABLE tbl_cycling_data ADD COLUMN IF NOT EXISTS settings_material TEXT;
ALTER TABLE tbl_cycling_data ADD COLUMN IF NOT EXISTS technique TEXT;

-- Extra per-cycle values. Energy in mWh, voltage in V (energy / capacity), c_rate = current / the
-- cell's first-cycle capacity. NULL means not recorded.
ALTER TABLE tbl_cycle_summary
    ADD COLUMN IF NOT EXISTS charge_energy_mwh DOUBLE PRECISION CHECK (charge_energy_mwh >= 0);
ALTER TABLE tbl_cycle_summary
    ADD COLUMN IF NOT EXISTS discharge_energy_mwh DOUBLE PRECISION CHECK (discharge_energy_mwh >= 0);
ALTER TABLE tbl_cycle_summary ADD COLUMN IF NOT EXISTS mean_charge_v DOUBLE PRECISION;
ALTER TABLE tbl_cycle_summary ADD COLUMN IF NOT EXISTS mean_discharge_v DOUBLE PRECISION;
ALTER TABLE tbl_cycle_summary
    ADD COLUMN IF NOT EXISTS c_rate DOUBLE PRECISION CHECK (c_rate >= 0);

-- One row per coating: mixing run, coating and scan numbers joined for the ML models (docs/ml-investigation).
-- For an existing database run once:
--   gosu postgres psql -d bmac -v ON_ERROR_STOP=1 -f migrations/008_coating_features.sql
-- then rerun scripts.dbgen (or restart the app) to grant the roles access.
-- (new databases get this from schemas/0000_schema.sql)
-- A missing number is NULL ("not recorded"), never 0. Pages and endpoints that return rows from this view
-- must still filter by project (get_allowed_projects); the view does not.

-- Create the view as its owner, so scripts.dbgen can grant it to the other roles.

CREATE OR REPLACE VIEW v_coating_features AS
WITH mixing AS (
    SELECT
        r.mixing_id,
        r.total_energy_kj,
        r.knead_energy_kj,
        r.peak_power_w,
        (SELECT count(*) FROM tbl_mixing_stage s WHERE s.mixing_id = r.mixing_id)
            AS stage_count,
        (SELECT sum(s.pause_before_s) FROM tbl_mixing_stage s WHERE s.mixing_id = r.mixing_id)
            AS total_pause_s,
        -- Solids / all ingredients by mass. NULL unless a solvent is listed, so a missing
        -- solvent is not mistaken for a slurry that is 100 % solids.
        (SELECT
            CASE WHEN count(*) FILTER (WHERE i.role = 'Solvent') > 0
                 THEN sum(i.mass_g) FILTER (WHERE i.role IS DISTINCT FROM 'Solvent') / sum(i.mass_g)
            END
         FROM tbl_mixing_ingredient i WHERE i.mixing_id = r.mixing_id)
            AS solids_fraction
    FROM tbl_mixing_run r
),
-- The newest scan of each gauge, if a coating was scanned more than once.
latest_scan AS (
    SELECT DISTINCT ON (coating_id, gauge)
        coating_id, gauge, mean_value, cv_percent, cd_cv_percent, md_cv_percent,
        edge_centre_diff_percent, out_of_intervention_pct
    FROM tbl_coating_scan
    ORDER BY coating_id, gauge, scan_id DESC
),
-- Every cell cut from a coating (a pouch cell counts under its cathode coating).
coating_cell AS (
    SELECT coincell_id AS record_id, coating_id FROM tbl_coincell
    UNION ALL
    SELECT slp_id, coating_id FROM tbl_slp
    UNION ALL
    SELECT mlp_id, cat_coating_id FROM tbl_mlp
),
-- Per cycling file: efficiency of the first cycle that passed the gate, and the last
-- passed discharge capacity over the first. Needs two passed cycles for retention.
file_stats AS (
    SELECT
        d.cycling_id,
        d.record_id,
        (array_agg(c.coulombic_eff ORDER BY c.cycle_no) FILTER (WHERE c.passed_gate))[1]
            AS first_cycle_ce,
        CASE WHEN count(*) FILTER (WHERE c.passed_gate) >= 2
             THEN (array_agg(c.discharge_mah ORDER BY c.cycle_no DESC) FILTER (WHERE c.passed_gate))[1]
                / NULLIF((array_agg(c.discharge_mah ORDER BY c.cycle_no) FILTER (WHERE c.passed_gate))[1], 0)
        END AS capacity_retention
    FROM tbl_cycling_data d
    JOIN tbl_cycle_summary c ON c.cycling_id = d.cycling_id
    GROUP BY d.cycling_id, d.record_id
),
cell_stats AS (
    SELECT
        cc.coating_id,
        cc.record_id,
        avg(f.first_cycle_ce) AS first_cycle_ce,
        avg(f.capacity_retention) AS capacity_retention
    FROM coating_cell cc
    JOIN file_stats f ON f.record_id = cc.record_id
    GROUP BY cc.coating_id, cc.record_id
),
coating_cells AS (
    SELECT
        coating_id,
        count(*) AS n_cells_cycled,
        avg(first_cycle_ce) AS mean_first_cycle_ce,
        avg(capacity_retention) AS mean_capacity_retention
    FROM cell_stats
    GROUP BY coating_id
)
SELECT
    c.coating_id,
    c.project,
    c.mixing_id,
    m.total_energy_kj,
    m.knead_energy_kj,
    m.peak_power_w,
    m.stage_count,
    m.total_pause_s,
    m.solids_fraction,
    c.coat_weight_gsm,
    c.porosity,
    w.mean_value AS wet_mean,
    w.cv_percent AS wet_cv_percent,
    w.cd_cv_percent AS wet_cd_cv_percent,
    w.md_cv_percent AS wet_md_cv_percent,
    w.edge_centre_diff_percent AS wet_edge_centre_diff_percent,
    w.out_of_intervention_pct AS wet_out_of_intervention_pct,
    d.mean_value AS dry_mean,
    d.cv_percent AS dry_cv_percent,
    d.cd_cv_percent AS dry_cd_cv_percent,
    d.md_cv_percent AS dry_md_cv_percent,
    d.edge_centre_diff_percent AS dry_edge_centre_diff_percent,
    d.out_of_intervention_pct AS dry_out_of_intervention_pct,
    d.mean_value / NULLIF(w.mean_value, 0) AS dry_wet_ratio,
    cc.n_cells_cycled,
    cc.mean_first_cycle_ce,
    cc.mean_capacity_retention
FROM tbl_coating c
LEFT JOIN mixing m ON m.mixing_id = c.mixing_id
LEFT JOIN latest_scan w ON w.coating_id = c.coating_id AND w.gauge = 'wet'
LEFT JOIN latest_scan d ON d.coating_id = c.coating_id AND d.gauge = 'dry'
LEFT JOIN coating_cells cc ON cc.coating_id = c.coating_id;

INSERT INTO tbl_unprivileged_tables (table_name) VALUES
    ('v_coating_features')
ON CONFLICT (table_name) DO NOTHING;

-- SEM preview images on a coating's or a material's SEM tab: one raw and one segmented image
-- per mixing scale. Each image belongs to exactly one coating or one material; the scale is only
-- a label and links nothing. Files are under uploads/sem/ (services/sem.py).
CREATE TABLE IF NOT EXISTS tbl_sem_image (
    image_id        SERIAL PRIMARY KEY,
    coating_id      TEXT REFERENCES tbl_coating(coating_id) ON DELETE CASCADE,
    material_id     TEXT REFERENCES tbl_materials(material_id) ON DELETE CASCADE,
    scale           TEXT NOT NULL CHECK (scale IN ('0.1', '1', '5', '10')),   -- litres
    kind            TEXT NOT NULL CHECK (kind IN ('raw', 'segmented')),
    filename        TEXT NOT NULL,
    file_path       TEXT NOT NULL,
    preview_path    TEXT NOT NULL,                                       -- PNG for the browser
    size_bytes      INTEGER NOT NULL,
    uploaded_by     TEXT,
    uploaded_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK ((coating_id IS NULL) <> (material_id IS NULL))
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_sem_image_slot
    ON tbl_sem_image (COALESCE(coating_id, ''), COALESCE(material_id, ''), scale, kind);

INSERT INTO tbl_unprivileged_tables (table_name) VALUES
    ('tbl_sem_image')
ON CONFLICT (table_name) DO NOTHING;

-- Particle size distributions on a material's PSD tab, imported from Malvern Mastersizer
-- exports (services/psd.py). One row per record in the file: an "Average of 'X'" record is a
-- sample in the log and the runs it averages point at it through parent_id. The 101 size bins
-- are kept as arrays. The operator's name is never stored (GDPR).
CREATE TABLE IF NOT EXISTS tbl_psd_measurement (
    measurement_id      SERIAL PRIMARY KEY,
    material_id         TEXT NOT NULL REFERENCES tbl_materials(material_id) ON DELETE CASCADE,
    parent_id           INTEGER REFERENCES tbl_psd_measurement(measurement_id) ON DELETE CASCADE,
    sample_name         TEXT,
    record_number       INTEGER,
    measured_at         TIMESTAMP,
    accessory           TEXT,
    particle_name       TEXT,
    particle_ri         DOUBLE PRECISION,
    particle_abs_index  DOUBLE PRECISION,
    dispersant          TEXT,
    dispersant_ri       DOUBLE PRECISION,
    obscuration_pct     DOUBLE PRECISION,
    analysis_model      TEXT,
    scattering_model    TEXT,
    result_units        TEXT,
    d10_um              DOUBLE PRECISION,
    d25_um              DOUBLE PRECISION,
    d50_um              DOUBLE PRECISION,
    d75_um              DOUBLE PRECISION,
    d90_um              DOUBLE PRECISION,
    d100_um             DOUBLE PRECISION,
    d43_um              DOUBLE PRECISION,
    d32_um              DOUBLE PRECISION,
    mode_um             DOUBLE PRECISION,
    mode_count          INTEGER,
    gsd                 DOUBLE PRECISION,
    span                DOUBLE PRECISION,
    uniformity          DOUBLE PRECISION,
    specific_surface_area DOUBLE PRECISION,
    residual            DOUBLE PRECISION,
    weighted_residual   DOUBLE PRECISION,
    sizes_um            DOUBLE PRECISION[],
    frequency_pct       DOUBLE PRECISION[],
    cumulative_pct      DOUBLE PRECISION[],
    extra               JSONB NOT NULL DEFAULT '{}',              -- unmapped columns, as text
    iso13320_checked    BOOLEAN NOT NULL,
    usp429_checked      BOOLEAN NOT NULL,
    filename            TEXT,
    imported_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_psd_material ON tbl_psd_measurement (material_id, measured_at DESC);
CREATE INDEX IF NOT EXISTS idx_psd_parent ON tbl_psd_measurement (parent_id);

INSERT INTO tbl_unprivileged_tables (table_name) VALUES
    ('tbl_psd_measurement')
ON CONFLICT (table_name) DO NOTHING;

-- BET surface area on a material's BET tab, imported from Micromeritics text exports
-- (services/bet.py). One row per measurement. Both fits are kept: the instrument's range
-- (found by refitting, as the export does not hold it) and the longest range meeting
-- ISO 9277:2022 Annex B; headline says which gives bet_area_m2g ('entered' for a value
-- with no isotherm). The operator's name is never stored (GDPR); operator_code is an
-- optional pseudonymous lab code.
CREATE TABLE IF NOT EXISTS tbl_bet_measurement (
    measurement_id      SERIAL PRIMARY KEY,
    material_id         TEXT NOT NULL REFERENCES tbl_materials(material_id) ON DELETE CASCADE,
    sample_name         TEXT,
    measured_at         TIMESTAMP,
    material_class      TEXT,
    analysis_template   TEXT,
    adsorbate           TEXT,                       -- n2, kr or ar
    cross_section_nm2   DOUBLE PRECISION,
    p0_kpa              DOUBLE PRECISION,
    p0_source           TEXT,
    gas_purity_pct      DOUBLE PRECISION,
    sample_mass_g       DOUBLE PRECISION,           -- degassed mass
    degas_temp_c        DOUBLE PRECISION,
    degas_time_h        DOUBLE PRECISION,
    degas_mode          TEXT,
    method              TEXT,
    evaluation          TEXT,                       -- multipoint or single_point
    instrument          TEXT,
    reference_material  TEXT,
    operator_code       TEXT,
    summary_area_m2g    DOUBLE PRECISION,           -- as reported by the instrument
    summary_area_err    DOUBLE PRECISION,
    summary_slope       DOUBLE PRECISION,
    summary_intercept   DOUBLE PRECISION,
    summary_c           DOUBLE PRECISION,
    summary_qm          DOUBLE PRECISION,
    summary_r           DOUBLE PRECISION,
    inst_lo             DOUBLE PRECISION,
    inst_hi             DOUBLE PRECISION,
    inst_points         INTEGER,
    inst_slope          DOUBLE PRECISION,
    inst_intercept      DOUBLE PRECISION,
    inst_r2             DOUBLE PRECISION,
    inst_qm             DOUBLE PRECISION,
    inst_c              DOUBLE PRECISION,
    inst_area           DOUBLE PRECISION,
    inst_p_mono         DOUBLE PRECISION,
    valid_lo            DOUBLE PRECISION,
    valid_hi            DOUBLE PRECISION,
    valid_points        INTEGER,
    valid_slope         DOUBLE PRECISION,
    valid_intercept     DOUBLE PRECISION,
    valid_r2            DOUBLE PRECISION,
    valid_qm            DOUBLE PRECISION,
    valid_c             DOUBLE PRECISION,
    valid_area          DOUBLE PRECISION,
    valid_p_mono        DOUBLE PRECISION,
    headline            TEXT NOT NULL,              -- instrument, valid or entered
    bet_area_m2g        DOUBLE PRECISION,
    ads_p               DOUBLE PRECISION[],
    ads_q               DOUBLE PRECISION[],         -- cm³/g STP
    des_p               DOUBLE PRECISION[],
    des_q               DOUBLE PRECISION[],
    checks              JSONB NOT NULL DEFAULT '[]',
    qc                  TEXT NOT NULL,              -- pass, review, fail or none
    filenames           TEXT,
    imported_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_bet_material ON tbl_bet_measurement (material_id, measured_at DESC);

INSERT INTO tbl_unprivileged_tables (table_name) VALUES
    ('tbl_bet_measurement')
ON CONFLICT (table_name) DO NOTHING;
