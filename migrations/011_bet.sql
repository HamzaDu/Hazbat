-- BET surface area on the material BET tab (Micromeritics imports).
-- For an existing database run once:
--   gosu postgres psql -d bmac -v ON_ERROR_STOP=1 -f migrations/011_bet.sql
-- then rerun scripts.dbgen (or restart the app) to grant the roles access.
-- (new databases get this from schemas/0000_schema.sql)

-- Create the table as its owner, so scripts.dbgen can grant it to the other roles.
SET ROLE hazbat_admin;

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
