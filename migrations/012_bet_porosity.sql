-- BET / Porosity tab: one result per material from a Micromeritics workbook.
-- Replaces tbl_bet_measurement (migrations/011_bet.sql), which nothing reads any more.
-- For an existing database run once:
--   gosu postgres psql -d bmac -v ON_ERROR_STOP=1 -f migrations/012_bet_porosity.sql
-- then rerun scripts.dbgen (or restart the app) to grant the roles access.
-- (new databases get this from schemas/0000_schema.sql)

-- Create the table as its owner, so scripts.dbgen can grant it to the other roles.
SET ROLE hazbat_admin;

-- BET surface area and porosity on a material's BET / Porosity tab, imported from one
-- Micromeritics MicroActive workbook (services/bet.py). One result per material: a new
-- import replaces it. BET values are the instrument's own (BET tabular report); the
-- porosity range comes from the DFT pore table (D10–D90 by volume above 20 Å, or the
-- smallest to largest pore width). The arrays hold what the graphs need. The operator and
-- the file path in the workbook header are never stored (GDPR).
CREATE TABLE IF NOT EXISTS tbl_bet_porosity (
    material_id         TEXT PRIMARY KEY REFERENCES tbl_materials(material_id) ON DELETE CASCADE,
    file_name           TEXT,
    sample_name         TEXT,
    analysed_at         TIMESTAMP,
    software            TEXT,                       -- e.g. MicroActive 7.00
    instrument          TEXT,                       -- model only, e.g. 3Flex
    adsorptive          TEXT,                       -- e.g. N2
    bath_temp_k         DOUBLE PRECISION,
    sample_mass_g       DOUBLE PRECISION,
    p0_kpa              DOUBLE PRECISION,           -- median saturation pressure
    q_unit              TEXT,                       -- unit of the quantity adsorbed, e.g. mmol/g
    bet_area_m2g        DOUBLE PRECISION NOT NULL,
    bet_area_err        DOUBLE PRECISION,
    bet_slope           DOUBLE PRECISION,
    bet_intercept       DOUBLE PRECISION,
    bet_c               DOUBLE PRECISION,
    bet_qm              DOUBLE PRECISION,
    bet_r               DOUBLE PRECISION,           -- correlation coefficient
    cross_section_nm2   DOUBLE PRECISION,
    bet_fit_lo          DOUBLE PRECISION,           -- p/p° range of the fitted points
    bet_fit_hi          DOUBLE PRECISION,
    bet_fit_points      INTEGER,
    dft_model           TEXT,
    dft_branch          TEXT,
    dft_lambda          DOUBLE PRECISION,           -- regularisation
    dft_fit_sd          DOUBLE PRECISION,           -- standard deviation of fit, in q_unit
    pore_method         TEXT,                       -- d10_d90 or min_max; NULL with no DFT
    pore_lo_a           DOUBLE PRECISION,           -- the stored porosity range (Å)
    pore_hi_a           DOUBLE PRECISION,
    pore_d10_a          DOUBLE PRECISION,
    pore_d50_a          DOUBLE PRECISION,
    pore_d90_a          DOUBLE PRECISION,
    pore_min_a          DOUBLE PRECISION,
    pore_max_a          DOUBLE PRECISION,
    pore_volume_cm3g    DOUBLE PRECISION,           -- total DFT pore volume
    pore_area_m2g       DOUBLE PRECISION,           -- total DFT pore area
    ads_p               DOUBLE PRECISION[],         -- isotherm, adsorption branch
    ads_q               DOUBLE PRECISION[],
    des_p               DOUBLE PRECISION[],         -- desorption branch
    des_q               DOUBLE PRECISION[],
    dft_p               DOUBLE PRECISION[],         -- DFT isotherm table
    dft_q_exp           DOUBLE PRECISION[],
    dft_q_fit           DOUBLE PRECISION[],
    pore_width_a        DOUBLE PRECISION[],         -- DFT pore table
    pore_cum_cm3g       DOUBLE PRECISION[],
    pore_inc_cm3g       DOUBLE PRECISION[],
    imported_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);

INSERT INTO tbl_unprivileged_tables (table_name) VALUES
    ('tbl_bet_porosity')
ON CONFLICT (table_name) DO NOTHING;

RESET ROLE;

-- If the app connects as a role that scripts.dbgen does not grant (e.g. a Codespace
-- connecting as its own user), give that role access too. Replace hazma with that role:
--   GRANT SELECT, INSERT, UPDATE, DELETE ON tbl_bet_porosity TO hazma;

-- The old BET table is no longer used. Once any rows in it are no longer needed:
--   DROP TABLE IF EXISTS tbl_bet_measurement;
--   DELETE FROM tbl_unprivileged_tables WHERE table_name = 'tbl_bet_measurement';
