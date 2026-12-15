"""Particle size distributions on a material's PSD tab (tbl_psd_measurement).

Imports Malvern Mastersizer exports (.xlsx): one header row, then one row per record.
Each column is matched to a Hazbat field by its name; the user can change the six key
matches and any other. The size distribution is found by position: the columns whose
headers are sizes (0.01 ... 3500 µm), once for the frequency and again for the
cumulative values.

An "Average of 'X'" record is one sample in the log; the runs named X in the same file
are stored under it (parent_id) and give the variability (CV) of D10, D50 and D90. QC
comes from the instrument's own mode count. The operator's name is never imported
(GDPR).

A file waits under uploads/psd/pending/ between the import steps, named by a random
token.
"""

import json
import re
import statistics
import time
import uuid
import zipfile
from datetime import date, datetime
from io import BytesIO
from pathlib import Path

from openpyxl import load_workbook

from core.db import get_connection as db_connection

PENDING_DIR = Path("uploads/psd/pending")
PENDING_MAX_AGE_S = 24 * 3600
MAX_PSD_BYTES = 10 * 1024 * 1024
MIN_BINS = 10

# Hazbat field -> (label, unit, type, column names it is matched to). The keys are
# columns of tbl_psd_measurement; the first name is the Mastersizer 3000 header.
FIELDS = {
    "d10_um": ("D10", "µm", "num", ["Dx (10)", "D10", "Dv10", "Dv (10)"]),
    "d50_um": ("D50", "µm", "num", ["Dx (50)", "D50", "Dv50", "Dv (50)"]),
    "d90_um": ("D90", "µm", "num", ["Dx (90)", "D90", "Dv90", "Dv (90)"]),
    "gsd": ("GSD", "", "num", ["GSD [3]", "GSD"]),
    "span": ("Span", "", "num", ["Span (90,10)", "Span"]),
    "mode_count": ("Mode count", "", "int", ["Mode Count", "Number of Modes"]),
    "sample_name": ("Sample name", "", "text", ["Sample Name"]),
    "record_number": ("Record number", "", "int", ["Record Number"]),
    "measured_date": ("Measurement date", "", "text", ["Measurement Date"]),
    "measured_time": ("Measurement time", "", "text", ["Measurement Time"]),
    "accessory": ("Dispersion unit", "", "text", ["Accessory Name"]),
    "particle_name": ("Particle", "", "text", ["Particle Name"]),
    "particle_ri": (
        "Particle refractive index",
        "",
        "num",
        ["Particle Refractive Index"],
    ),
    "particle_abs_index": (
        "Particle absorption index",
        "",
        "num",
        ["Particle Absorption Index"],
    ),
    "dispersant": ("Dispersant", "", "text", ["Dispersant Name"]),
    "dispersant_ri": (
        "Dispersant refractive index",
        "",
        "num",
        ["Dispersant Refractive Index"],
    ),
    "obscuration_pct": (
        "Laser obscuration",
        "%",
        "num",
        ["Laser Obscuration", "Obscuration"],
    ),
    "analysis_model": ("Analysis model", "", "text", ["Analysis Model"]),
    "scattering_model": ("Scattering model", "", "text", ["Scattering Model"]),
    "result_units": ("Result units", "", "text", ["Result Units"]),
    "d25_um": ("D25", "µm", "num", ["Dx (25)", "D25"]),
    "d75_um": ("D75", "µm", "num", ["Dx (75)", "D75"]),
    "d100_um": ("D100", "µm", "num", ["Dx (100)", "D100"]),
    "d43_um": ("D[4,3]", "µm", "num", ["D [4,3]", "D[4,3]"]),
    "d32_um": ("D[3,2]", "µm", "num", ["D [3,2]", "D[3,2]"]),
    "mode_um": ("Mode", "µm", "num", ["Mode"]),
    "uniformity": ("Uniformity", "", "num", ["Uniformity"]),
    "specific_surface_area": (
        "Specific surface area",
        "m²/kg",
        "num",
        ["Specific Surface Area"],
    ),
    "residual": ("Residual", "%", "num", ["Residual"]),
    "weighted_residual": ("Weighted residual", "%", "num", ["Weighted Residual"]),
}
KEY_FIELDS = ("d10_um", "d50_um", "d90_um", "gsd", "span", "mode_count")

# Never imported: the operator's name (GDPR) and the detector data blocks
SKIPPED = (
    "operatorname",
    "operator",
    "rawsampledata",
    "correctedsampledata",
    "fittosampledata",
)

STORED_COLUMNS = [
    key for key in FIELDS if key not in ("measured_date", "measured_time")
] + ["measured_at", "sizes_um", "frequency_pct", "cumulative_pct", "extra"]

# Limits on the CV (%) of D10, D50 and D90; doubled when the size is below 10 µm
LIMITS = {
    "iso13320": {"d10_um": 5, "d50_um": 3, "d90_um": 5},
    "usp429": {"d10_um": 15, "d50_um": 10, "d90_um": 15},
}
MIN_RUNS = 3

QC_LABELS = {
    "pass": "Pass",
    "bimodal": "Bimodal",
    "multimodal": "Multimodal",
    "none": "—",
}

TOKEN_PATTERN = re.compile(r"^[0-9a-f]{32}$")
AVERAGE_PATTERN = re.compile(r"^Average of '(.*)'$")


def get_connection(read_only=False):
    """A connection that sends and reads text as UTF-8. Mastersizer files hold µ and
    non-breaking spaces, and a database created as SQL_ASCII would otherwise make
    psycopg2 encode them as ASCII and fail."""
    conn = db_connection(read_only=read_only)
    conn.set_client_encoding("UTF8")
    return conn


class PsdError(ValueError):
    """A file or an import was rejected; the message is shown to the user."""


# --- Reading a file -----------------------------------------------------------------


def squash(name: str) -> str:
    """A header reduced to lower-case letters and digits, for matching."""
    return re.sub(r"[^0-9a-z]", "", (name or "").lower())


def as_size(header):
    """The header as a particle size in µm, or None if it is not a number."""
    try:
        size = float(header)
    except (TypeError, ValueError):
        return None
    return size if size > 0 else None


def cell_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.strftime("%d/%m/%Y %H:%M:%S")
    if isinstance(value, date):
        return value.strftime("%d/%m/%Y")
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).replace("\xa0", " ").strip()


def find_bins(headers):
    """(frequency indexes, cumulative indexes, sizes) of the size-distribution columns.
    The sizes rise through the frequency block and start again for the cumulative one.
    """
    blocks = []
    previous = None
    for index, header in enumerate(headers):
        size = as_size(header)
        if size is None:
            previous = None
            continue
        if previous is None or size <= previous:
            blocks.append([])
        blocks[-1].append(index)
        previous = size
    blocks = [block for block in blocks if len(block) >= MIN_BINS]
    if not blocks:
        raise PsdError(
            "No size distribution found: expected columns headed by sizes in µm."
        )
    frequency = blocks[0]
    cumulative = (
        blocks[1] if len(blocks) > 1 and len(blocks[1]) == len(frequency) else None
    )
    sizes = [as_size(headers[i]) for i in frequency]
    return frequency, cumulative, sizes


def read_workbook(data: bytes) -> dict:
    """Headers, rows and size-bin columns of the first sheet. Raises PsdError."""
    if len(data) > MAX_PSD_BYTES:
        raise PsdError("The file is larger than 10 MB.")
    if not data.startswith(b"PK"):
        raise PsdError("Upload the Mastersizer export as an .xlsx file.")
    try:
        book = load_workbook(BytesIO(data), read_only=True, data_only=True)
    except (zipfile.BadZipFile, KeyError, OSError, ValueError) as e:
        raise PsdError("The .xlsx file could not be read.") from e
    try:
        sheet = book.worksheets[0]
        table = [list(row) for row in sheet.iter_rows(values_only=True)]
    finally:
        book.close()
    if not table:
        raise PsdError("The file is empty.")
    headers = [cell_text(h) for h in table[0]]
    rows = []
    for row in table[1:]:
        if any(cell_text(v) for v in row):
            rows.append(row + [None] * (len(headers) - len(row)))
    if not rows:
        raise PsdError("The file has a header row but no records.")
    frequency, cumulative, sizes = find_bins(headers)
    return {
        "headers": headers,
        "rows": rows,
        "frequency_cols": frequency,
        "cumulative_cols": cumulative,
        "sizes": sizes,
    }


def mappable_columns(sheet: dict) -> dict:
    """{index: header} of the columns a field can be matched to."""
    bins = set(sheet["frequency_cols"]) | set(sheet["cumulative_cols"] or [])
    columns = {}
    for index, header in enumerate(sheet["headers"]):
        if not header or index in bins or squash(header) in SKIPPED:
            continue
        columns[index] = header
    return columns


def auto_match(sheet: dict) -> dict:
    """{field: column index or None}, matched by name."""
    by_name = {}
    for index, header in mappable_columns(sheet).items():
        by_name.setdefault(squash(header), index)
    mapping = {}
    for key, (_label, _unit, _type, names) in FIELDS.items():
        mapping[key] = None
        for name in names:
            if squash(name) in by_name:
                mapping[key] = by_name[squash(name)]
                break
    return mapping


def mapping_from_form(sheet: dict, form) -> dict:
    """The automatic matches, changed by any m_<field> values in a form or query
    ("" means not in the file)."""
    mapping = auto_match(sheet)
    allowed = mappable_columns(sheet)
    for key in FIELDS:
        if f"m_{key}" not in form:
            continue
        value = form.get(f"m_{key}")
        if value == "":
            mapping[key] = None
        elif value.isdigit() and int(value) in allowed:
            mapping[key] = int(value)
    return mapping


# --- From rows to samples -------------------------------------------------------------


def to_number(value):
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    else:
        try:
            number = float(str(value).strip().replace(",", ""))
        except ValueError:
            return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def convert(value, kind):
    if kind == "text":
        return cell_text(value) or None
    number = to_number(value)
    if number is None or kind == "num":
        return number
    return int(round(number))


def measured_at(date_value, time_value):
    """A datetime from the date and time columns (dd/mm/yyyy, as exported)."""
    if isinstance(date_value, datetime):
        stamp = date_value
    else:
        text = cell_text(date_value)
        stamp = None
        for pattern in ("%d/%m/%Y", "%Y-%m-%d", "%d/%m/%Y %H:%M:%S"):
            try:
                stamp = datetime.strptime(text, pattern)
                break
            except ValueError:
                continue
        if stamp is None:
            return None
    time_text = cell_text(time_value)
    if time_text:
        for pattern in ("%H:%M:%S", "%H:%M"):
            try:
                t = datetime.strptime(time_text, pattern)
                return stamp.replace(hour=t.hour, minute=t.minute, second=t.second)
            except ValueError:
                continue
    return stamp


def record(sheet: dict, row, mapping: dict) -> dict:
    """One row as a measurement: matched fields, distribution and other columns."""
    values = {}
    for key, (_label, _unit, kind, _names) in FIELDS.items():
        index = mapping.get(key)
        values[key] = convert(row[index], kind) if index is not None else None
    values["measured_at"] = measured_at(
        row[mapping["measured_date"]]
        if mapping.get("measured_date") is not None
        else None,
        row[mapping["measured_time"]]
        if mapping.get("measured_time") is not None
        else None,
    )
    frequency = [to_number(row[i]) or 0.0 for i in sheet["frequency_cols"]]
    if sheet["cumulative_cols"]:
        cumulative = [to_number(row[i]) or 0.0 for i in sheet["cumulative_cols"]]
    else:
        cumulative = []
        total = 0.0
        for value in frequency:
            total += value
            cumulative.append(round(total, 4))
    values["sizes_um"] = sheet["sizes"]
    values["frequency_pct"] = frequency
    values["cumulative_pct"] = cumulative
    used = {i for i in mapping.values() if i is not None}
    extra = {}
    for index, header in mappable_columns(sheet).items():
        text = cell_text(row[index])
        if index not in used and text:
            extra[header] = text
    values["extra"] = extra
    return values


def build_samples(sheet: dict, mapping: dict) -> list:
    """The samples for the log: each average with the runs it averages, then any record
    that is neither."""
    records = [record(sheet, row, mapping) for row in sheet["rows"]]
    averages = []
    for item in records:
        match = AVERAGE_PATTERN.match(item["sample_name"] or "")
        if match:
            item["base_name"] = match.group(1)
            item["runs"] = []
            averages.append(item)
    by_name = {a["base_name"]: a for a in averages}
    samples = list(averages)
    average_ids = {id(a) for a in averages}
    for item in records:
        if id(item) in average_ids:
            continue
        parent = by_name.get(item["sample_name"])
        if parent is not None:
            parent["runs"].append(item)
        else:
            item["runs"] = []
            samples.append(item)
    for sample in samples:
        sample["variability"] = variability(sample)
        sample["qc"] = qc_status(sample["mode_count"])
        sample["name"] = display_name(sample["sample_name"])
    return samples


def variability(sample: dict):
    """CV (%) of D10, D50 and D90 across the sample's runs, against the ISO 13320 and
    USP <429> limits; None with fewer than MIN_RUNS runs."""
    runs = sample.get("runs") or []
    if len(runs) < MIN_RUNS:
        return None
    rows = []
    passes = {"iso13320": True, "usp429": True}
    for key in ("d10_um", "d50_um", "d90_um"):
        values = [r[key] for r in runs if r[key] is not None]
        if len(values) < MIN_RUNS:
            return None
        mean = statistics.mean(values)
        cv = statistics.stdev(values) / mean * 100 if mean else 0.0
        factor = 2 if mean < 10 else 1
        row = {"field": FIELDS[key][0], "mean": mean, "cv": cv}
        for standard, limits in LIMITS.items():
            limit = limits[key] * factor
            row[standard] = limit
            if cv > limit:
                passes[standard] = False
        rows.append(row)
    return {"runs": len(runs), "rows": rows, **passes}


def display_name(name) -> str:
    """ "Average of 'X'" is shown as "X (avg)"."""
    match = AVERAGE_PATTERN.match(name or "")
    return f"{match.group(1)} (avg)" if match else (name or "—")


def qc_status(mode_count) -> str:
    """QC from the instrument's mode count: 1 pass, 2 bimodal, 3 or more multimodal."""
    if mode_count is None:
        return "none"
    if mode_count <= 1:
        return "pass"
    if mode_count == 2:
        return "bimodal"
    return "multimodal"


# --- Waiting files between steps ----------------------------------------------------


def clear_old_pending():
    if not PENDING_DIR.exists():
        return
    cutoff = time.time() - PENDING_MAX_AGE_S
    for path in PENDING_DIR.iterdir():
        if path.stat().st_mtime < cutoff:
            path.unlink(missing_ok=True)


def save_pending(material_id: str, user_key: str, filename: str, data: bytes) -> str:
    """Checks the file and keeps it for the next steps; returns its token."""
    read_workbook(data)
    clear_old_pending()
    PENDING_DIR.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex
    (PENDING_DIR / f"{token}.xlsx").write_bytes(data)
    meta = {
        "material_id": material_id,
        "user": user_key,
        "filename": Path(filename or "").name,
    }
    (PENDING_DIR / f"{token}.json").write_text(json.dumps(meta))
    return token


def load_pending(token: str, material_id: str, user_key: str):
    """(sheet, filename) of a waiting file, or None if there is no such file for this
    material and user."""
    if not TOKEN_PATTERN.match(token or ""):
        return None
    meta_path = PENDING_DIR / f"{token}.json"
    data_path = PENDING_DIR / f"{token}.xlsx"
    if not meta_path.exists() or not data_path.exists():
        return None
    meta = json.loads(meta_path.read_text())
    if meta.get("material_id") != material_id or meta.get("user") != user_key:
        return None
    return read_workbook(data_path.read_bytes()), meta.get("filename") or "file.xlsx"


def drop_pending(token: str):
    if TOKEN_PATTERN.match(token or ""):
        (PENDING_DIR / f"{token}.xlsx").unlink(missing_ok=True)
        (PENDING_DIR / f"{token}.json").unlink(missing_ok=True)


# --- Database -----------------------------------------------------------------------


def insert(cur, material_id, values, parent_id, iso, usp, filename) -> int:
    columns = [
        "material_id",
        "parent_id",
        "iso13320_checked",
        "usp429_checked",
        "filename",
    ]
    params = [material_id, parent_id, iso, usp, filename]
    for column in STORED_COLUMNS:
        columns.append(column)
        value = values.get(column)
        params.append(
            json.dumps(value, ensure_ascii=False) if column == "extra" else value
        )
    placeholders = ", ".join(["%s"] * len(columns))
    cur.execute(
        f"INSERT INTO tbl_psd_measurement ({', '.join(columns)}) "
        f"VALUES ({placeholders}) "
        "RETURNING measurement_id",
        params,
    )
    return cur.fetchone()[0]


def save_samples(material_id, samples, filename, iso13320, usp429) -> int:
    """Stores every sample and its runs; returns the number of samples. Both
    variability checks must be done."""
    if not (iso13320 and usp429):
        raise PsdError(
            "Tick both variability checks (ISO 13320 and USP <429>) to submit."
        )
    if not samples:
        raise PsdError("The file has no records to import.")
    conn = get_connection()
    cur = conn.cursor()
    try:
        for sample in samples:
            parent_id = insert(cur, material_id, sample, None, True, True, filename)
            for run in sample["runs"]:
                insert(cur, material_id, run, parent_id, True, True, filename)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()
    return len(samples)


LIST_COLUMNS = (
    "measurement_id, parent_id, sample_name, record_number, measured_at, d10_um, "
    "d50_um, d90_um, span, gsd, mode_count, iso13320_checked, usp429_checked, "
    "sizes_um, frequency_pct"
)


def list_samples(material_id: str) -> list:
    """The material's log: samples newest first, each with its runs."""
    conn = get_connection(read_only=True)
    cur = conn.cursor()
    try:
        cur.execute(
            f"SELECT {LIST_COLUMNS} FROM tbl_psd_measurement WHERE material_id = %s "
            "ORDER BY measured_at DESC NULLS LAST, measurement_id DESC",
            (material_id,),
        )
        rows = cur.fetchall()
    finally:
        cur.close()
        conn.close()
    names = [c.strip() for c in LIST_COLUMNS.split(",")]
    samples = []
    by_id = {}
    runs = []
    for row in rows:
        item = dict(zip(names, row, strict=True))
        item["qc"] = qc_status(item["mode_count"])
        item["name"] = display_name(item["sample_name"])
        item["runs"] = []
        if item["parent_id"] is None:
            samples.append(item)
            by_id[item["measurement_id"]] = item
        else:
            runs.append(item)
    for run in sorted(
        runs, key=lambda r: (r["record_number"] or 0, r["measurement_id"])
    ):
        parent = by_id.get(run["parent_id"])
        if parent is not None:
            parent["runs"].append(run)
    return samples


def sample_material(measurement_id: int):
    """The material of a top-level sample, or None."""
    conn = get_connection(read_only=True)
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT material_id FROM tbl_psd_measurement "
            "WHERE measurement_id = %s AND parent_id IS NULL",
            (measurement_id,),
        )
        row = cur.fetchone()
    finally:
        cur.close()
        conn.close()
    return row[0] if row else None


def delete_sample(measurement_id: int) -> bool:
    """Removes a sample and its runs."""
    conn = get_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            "DELETE FROM tbl_psd_measurement "
            "WHERE measurement_id = %s AND parent_id IS NULL",
            (measurement_id,),
        )
        deleted = cur.rowcount > 0
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()
    return deleted


def chart_series(samples: list) -> dict:
    """{id: {label, sizes, freq}} for every sample and run, for static/js/psd.js."""
    series = {}
    for sample in samples:
        items = [sample] + sample["runs"]
        for item in items:
            label = item["name"]
            if item["parent_id"] is not None and item["record_number"] is not None:
                label = f"{label} · record {item['record_number']}"
            series[str(item["measurement_id"])] = {
                "label": label,
                "sizes": list(item["sizes_um"] or []),
                "freq": list(item["frequency_pct"] or []),
                "d10": item["d10_um"],
                "d50": item["d50_um"],
                "d90": item["d90_um"],
                "modes": item["mode_count"],
                "qc": qc_status(item["mode_count"]),
            }
    return series
