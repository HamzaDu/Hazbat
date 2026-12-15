"""SEM preview images on a coating's or a material's SEM tab (tbl_sem_image).

Each record has one raw and one segmented slot per mixing scale. The scale is only a
label: images are not linked across records. Accepts .tif, .png and .jpg, checked by
their first bytes. The original is kept for download and a PNG copy, at most
PREVIEW_WIDTH wide, is what the browser shows (browsers cannot show TIFF). Files are
saved under uploads/sem/<random>/ so no record ID ends up in a path.
"""

import shutil
import uuid
from io import BytesIO
from pathlib import Path

from PIL import Image, UnidentifiedImageError

from core.db import get_connection

SEM_DIR = Path("uploads/sem")
MAX_SEM_BYTES = 50 * 1024 * 1024
PREVIEW_WIDTH = 1600
Image.MAX_IMAGE_PIXELS = 200_000_000  # large SEM mosaics, but not a decompression bomb

SCALES = {"0.1": "0.1 L", "1": "1 L", "5": "5 L", "10": "10 L"}
KINDS = {"raw": "Raw images", "segmented": "Segmented images"}

# First bytes -> extension of the original
SIGNATURES = (
    (b"\x89PNG\r\n\x1a\n", ".png"),
    (b"\xff\xd8\xff", ".jpg"),
    (b"II*\x00", ".tif"),
    (b"MM\x00*", ".tif"),
)
MEDIA_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".tif": "image/tiff"}

COLUMNS = (
    "image_id, coating_id, material_id, scale, kind, filename, file_path, "
    "preview_path, size_bytes, uploaded_by, uploaded_at"
)
OWNER_COLUMNS = {"coating": "coating_id", "material": "material_id"}


class SemError(ValueError):
    """An image was rejected; the message is shown to the user."""


def detect_extension(data: bytes) -> str:
    """The original's extension from its first bytes. Raises SemError."""
    for signature, extension in SIGNATURES:
        if data.startswith(signature):
            return extension
    raise SemError("Upload a .tif, .png or .jpg image.")


def make_preview(data: bytes) -> bytes:
    """A PNG copy, at most PREVIEW_WIDTH wide, in 8-bit grey or RGB."""
    try:
        image = Image.open(BytesIO(data))
        image.load()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as e:
        raise SemError("The image could not be read.") from e
    if image.mode in ("I;16", "I;16B", "I;16L", "I", "F"):
        # 16-bit and float SEM files: stretch the value range to 8 bits
        image = image.convert("F")
        low, high = image.getextrema()
        scale = 255 / (high - low) if high > low else 1
        image = image.point(lambda v: (v - low) * scale).convert("L")
    elif image.mode not in ("L", "RGB"):
        image = image.convert("RGB")
    if image.width > PREVIEW_WIDTH:
        height = max(1, round(image.height * PREVIEW_WIDTH / image.width))
        image = image.resize((PREVIEW_WIDTH, height))
    out = BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


def image_dict(row) -> dict:
    names = [c.strip() for c in COLUMNS.split(",")]
    image = dict(zip(names, row, strict=True))
    image["owner_id"] = image["coating_id"] or image["material_id"]
    image["owner_type"] = "coating" if image["coating_id"] else "material"
    at = image["uploaded_at"]
    image["uploaded_label"] = at.strftime("%d %b %Y") if at else None
    image["preview_url"] = f"/sem/{image['image_id']}/preview"
    image["download_url"] = f"/sem/{image['image_id']}/download"
    return image


def list_images(owner_type: str, owner_id: str) -> dict:
    """{(scale, kind): image} for one coating or material."""
    column = OWNER_COLUMNS[owner_type]
    conn = get_connection(read_only=True)
    cur = conn.cursor()
    try:
        cur.execute(
            f"SELECT {COLUMNS} FROM tbl_sem_image WHERE {column} = %s", (owner_id,)
        )
        rows = cur.fetchall()
    finally:
        cur.close()
        conn.close()
    images = {}
    for row in rows:
        image = image_dict(row)
        images[(image["scale"], image["kind"])] = image
    return images


def get_image(image_id: int):
    """One image, or None."""
    conn = get_connection(read_only=True)
    cur = conn.cursor()
    try:
        cur.execute(
            f"SELECT {COLUMNS} FROM tbl_sem_image WHERE image_id = %s", (image_id,)
        )
        row = cur.fetchone()
    finally:
        cur.close()
        conn.close()
    return image_dict(row) if row else None


def remove_files(image) -> None:
    """Delete an image's folder (original and preview)."""
    folder = Path(image["file_path"]).parent
    if folder.parent == SEM_DIR:
        shutil.rmtree(folder, ignore_errors=True)


def save_image(owner_type, owner_id, scale, kind, filename, data, uploaded_by=None):
    """Store an image in a slot, replacing what was there. Raises SemError."""
    if owner_type not in OWNER_COLUMNS:
        raise SemError("Unknown record type.")
    if scale not in SCALES:
        raise SemError("Unknown scale.")
    if kind not in KINDS:
        raise SemError("Choose raw or segmented.")
    if not data:
        raise SemError("Choose an image to upload.")
    if len(data) > MAX_SEM_BYTES:
        raise SemError("The image is larger than 50 MB.")
    extension = detect_extension(data)
    preview = make_preview(data)

    folder = SEM_DIR / uuid.uuid4().hex
    folder.mkdir(parents=True)
    file_path = folder / f"original{extension}"
    preview_path = folder / "preview.png"
    file_path.write_bytes(data)
    preview_path.write_bytes(preview)

    column = OWNER_COLUMNS[owner_type]
    old = list_images(owner_type, owner_id).get((scale, kind))
    conn = get_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            f"DELETE FROM tbl_sem_image "
            f"WHERE {column} = %s AND scale = %s AND kind = %s",
            (owner_id, scale, kind),
        )
        cur.execute(
            f"INSERT INTO tbl_sem_image ({column}, scale, kind, filename, file_path, "
            "preview_path, size_bytes, uploaded_by) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            (
                owner_id,
                scale,
                kind,
                Path(filename or f"image{extension}").name,
                str(file_path),
                str(preview_path),
                len(data),
                uploaded_by,
            ),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        shutil.rmtree(folder, ignore_errors=True)
        raise
    finally:
        cur.close()
        conn.close()
    if old:
        remove_files(old)


def delete_image(image) -> None:
    """Remove an image and its files."""
    conn = get_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            "DELETE FROM tbl_sem_image WHERE image_id = %s", (image["image_id"],)
        )
        conn.commit()
    finally:
        cur.close()
        conn.close()
    remove_files(image)


def media_type(image) -> str:
    return MEDIA_TYPES.get(Path(image["file_path"]).suffix, "application/octet-stream")
