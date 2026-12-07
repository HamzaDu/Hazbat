-- One row per coating: mixing run, coating and scan numbers joined for the ML models (docs/ml-investigation).
-- For an existing database run once:
--   gosu postgres psql -d bmac -v ON_ERROR_STOP=1 -f migrations/008_coating_features.sql
-- then rerun scripts.dbgen (or restart the app) to grant the roles access.
-- (new databases get this from schemas/0000_schema.sql)
-- A missing number is NULL ("not recorded"), never 0. Pages and endpoints that return rows from this view
-- must still filter by project (get_allowed_projects); the view does not.

-- Create the view as its owner, so scripts.dbgen can grant it to the other roles.
SET ROLE hazbat_admin;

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
