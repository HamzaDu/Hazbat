-- Mesys coating scans: one wet or dry gauge file per coating, its lane limits and one row per traverse.
-- For an existing database run once:
--   gosu postgres psql -d bmac -v ON_ERROR_STOP=1 -f migrations/006_mesys.sql
-- then rerun scripts.dbgen (or restart the app) to grant the roles access.
-- (new databases get this from schemas/0000_schema.sql)
-- Filled by services/mesys.py at upload. Format notes: docs/data-formats/mesys.md.

-- Create the tables as their owner, so scripts.dbgen can grant them to the other roles.
SET ROLE hazbat_admin;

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
