-- Particle size distributions on the material PSD tab (Mastersizer imports).
-- For an existing database run once:
--   gosu postgres psql -d bmac -v ON_ERROR_STOP=1 -f migrations/010_psd.sql
-- then rerun scripts.dbgen (or restart the app) to grant the roles access.
-- (new databases get this from schemas/0000_schema.sql)

-- Create the table as its owner, so scripts.dbgen can grant it to the other roles.
SET ROLE hazbat_admin;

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
