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

-- Current collector foils (standard thicknesses). Used by the foil dropdown on the
-- coating's process page; a foil that is no longer bought is set inactive, not deleted.
CREATE TABLE IF NOT EXISTS tbl_foils (
    foil_id         TEXT PRIMARY KEY,                         -- e.g. AL-15
    material        TEXT NOT NULL CHECK (material IN ('Al', 'Cu')),
    thickness_um    NUMERIC NOT NULL CHECK (thickness_um > 0),
    label           TEXT NOT NULL,
    active          BOOLEAN NOT NULL DEFAULT TRUE
);

INSERT INTO tbl_foils (foil_id, material, thickness_um, label) VALUES
    ('AL-15', 'Al', 15, 'Aluminium 15 µm'),
    ('AL-12', 'Al', 12, 'Aluminium 12 µm'),
    ('CU-12', 'Cu', 12, 'Copper 12 µm'),
    ('CU-10', 'Cu', 10, 'Copper 10 µm'),
    ('CU-8',  'Cu', 8,  'Copper 8 µm')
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
