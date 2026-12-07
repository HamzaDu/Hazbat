-- Protocol label, source and file settings on cycling files, and extra per-cycle columns
-- (new databases get them from schemas/0000_schema.sql).
-- Run once:  gosu postgres psql -d bmac -v ON_ERROR_STOP=1 -f migrations/007_cycling_protocol.sql
-- Filled at upload (services/cycle_protocol.py) and by scripts/load_severson.py.

-- Create the columns as the table owner.
SET ROLE hazbat_admin;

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
