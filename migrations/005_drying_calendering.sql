-- Foils, drying and calendering, and the foil and true density used for porosity.
-- For an existing database run once, then restart so the new tables are granted:
--   gosu postgres psql -d bmac -v ON_ERROR_STOP=1 -f migrations/005_drying_calendering.sql
-- (new databases get this from schemas/0000_schema.sql; renumber the file to the next free number)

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
