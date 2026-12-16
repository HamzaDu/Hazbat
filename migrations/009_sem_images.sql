-- SEM preview images on the coating and material SEM tabs.
-- For an existing database run once:
--   gosu postgres psql -d bmac -v ON_ERROR_STOP=1 -f migrations/009_sem_images.sql
-- then rerun scripts.dbgen (or restart the app) to grant the roles access.
-- (new databases get this from schemas/0000_schema.sql)

-- Create the table as its owner, so scripts.dbgen can grant it to the other roles.
SET ROLE hazbat_admin;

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
