"""BET surface area and porosity on a material's BET / Porosity tab (tbl_bet_porosity).

Imports one Micromeritics MicroActive workbook (.xls or .xlsx) holding the report
sheets. BRAID finds the tables by their headings, not by sheet name, as MicroActive
shortens long sheet names (e.g. "DFT P... Isotherm Table"):

- BET tabular report: BET area ± error, slope, intercept, C, Qm, correlation
  coefficient, cross-sectional area, and the fitted points (their p/p° range);
- isotherm linear plot (or the isotherm tabular report): adsorption and desorption;
- DFT pore table: pore width, cumulative and incremental pore volume (optional);
- DFT isotherm table: experimental and fitted quantity adsorbed (optional).

The header gives the sample name, analysis date, adsorptive, bath temperature and
sample mass. The operator and the file path are never read (GDPR).

The imports are taken as reliable, so the instrument's values are stored as they are,
with no checks. One result is kept per material; a new import replaces it.

Porosity range: "d10_d90" is the pore width at 10 % and 90 % of the cumulative DFT pore
volume, leaving out pores below 20 Å (micropores, where the DFT model floor collects
volume); "min_max" is the smallest to largest pore width holding any volume.

The parsed workbook waits under uploads/bet/pending/ between the two import steps,
named by a random token.
"""

import io
import json
import re
import statistics
import time
import uuid
from datetime import datetime
from pathlib import Path

from core.db import get_connection as db_connection

PENDING_DIR = Path("uploads/bet/pending")
PENDING_MAX_AGE_S = 24 * 3600
MAX_BET_BYTES = 10 * 1024 * 1024
MICROPORE_LIMIT_A = 20.0
HEADER_ROWS = 25  # the header block sits above the report title on every sheet

PORE_METHODS = {
    "d10_d90": "D10–D90 by volume",
    "min_max": "Min–max width",
}
TOKEN_PATTERN = re.compile(r"^[0-9a-f]{32}$")
NUMBER = re.compile(r"[-+]?\d[\d,]*\.?\d*(?:[eE][-+]?\d+)?")


def get_connection(read_only=False):
    """A connection that sends text as UTF-8: the workbook holds °, ³ and ² and some
    databases would otherwise make psycopg2 encode them as ASCII and fail."""
    conn = db_connection(read_only=read_only)
    conn.set_client_encoding("UTF8")
    return conn


class BetError(ValueError):
    """A workbook or an import was rejected; the message is shown to the user."""


# --- Reading the workbook -----------------------------------------------------------


def text(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def as_float(value):
    """A cell as a number, or None (blank, text or not finite)."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if number == number and abs(number) != float("inf") else None
    return None


def first_number(value):
    """The first number in a text cell such as "0.6228 ± 0.0054 m²/g"."""
    match = NUMBER.search(text(value))
    return float(match.group().replace(",", "")) if match else None


def numbers_in(value) -> list:
    return [float(m.replace(",", "")) for m in NUMBER.findall(text(value))]


def unit_after(value) -> str:
    """The unit at the end of "0.00638 mmol/g", or ""."""
    parts = text(value).split()
    return parts[-1] if len(parts) > 1 and not NUMBER.fullmatch(parts[-1]) else ""


def open_workbook(name: str, data: bytes) -> list:
    """[(sheet name, rows)] with rows as lists of cell values (str, float or None)."""
    if data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        import xlrd

        try:
            book = xlrd.open_workbook(file_contents=data, on_demand=True)
        except Exception as e:
            raise BetError(f"{name} could not be read as an Excel workbook.") from e
        sheets = []
        for index in range(book.nsheets):
            sheet = book.sheet_by_index(index)
            sheets.append(
                (sheet.name, [sheet.row_values(r) for r in range(sheet.nrows)])
            )
        book.release_resources()
        return sheets
    if data[:2] == b"PK":
        from openpyxl import load_workbook

        try:
            book = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        except Exception as e:
            raise BetError(f"{name} could not be read as an Excel workbook.") from e
        sheets = [
            (sheet.title, [list(row) for row in sheet.iter_rows(values_only=True)])
            for sheet in book.worksheets
        ]
        book.close()
        return sheets
    raise BetError(
        f"{name} is not an Excel workbook. Export the report from MicroActive as .xls "
        "or .xlsx."
    )


def has_title(rows, title: str) -> bool:
    """True if a cell below the header block reads title (case ignored)."""
    want = title.casefold()
    for row in rows[: HEADER_ROWS + 20]:
        if any(text(c).casefold() == want for c in row):
            return True
    return False


def find_header(rows, *starts):
    """The index of the first row whose text cells begin with starts, in order."""
    want = [s.casefold() for s in starts]
    for index, row in enumerate(rows):
        labels = [" ".join(text(c).split()).casefold() for c in row if text(c)]
        if len(labels) >= len(want) and all(
            label.startswith(w) for label, w in zip(labels, want, strict=False)
        ):
            return index
    return None


def numeric_rows(rows, start: int, width: int) -> list:
    """The rows under a header, as lists of width numbers (None for blanks), up to the
    first row with no number."""
    out = []
    for row in rows[start:]:
        values = [as_float(c) for c in (list(row) + [None] * width)[:width]]
        if all(v is None for v in values):
            break
        out.append(values)
    return out


def labelled(rows) -> dict:
    """{label: value} from "Label:" cells and the cell after them."""
    out = {}
    for row in rows:
        row = list(row)
        for i, cell in enumerate(row):
            label = text(cell)
            if not label.endswith(":") or len(label) > 60:
                continue
            rest = [c for c in row[i + 1 :] if text(c) or as_float(c) is not None]
            if rest and not text(rest[0]).endswith(":"):
                out[label[:-1].strip().casefold()] = rest[0]
    return out


def parse_date(value):
    for fmt in (
        "%d/%m/%Y %H:%M:%S",
        "%d/%m/%Y %H:%M",
        "%m/%d/%Y %H:%M:%S",
        "%Y-%m-%d %H:%M:%S",
    ):
        try:
            return datetime.strptime(text(value), fmt)
        except ValueError:
            continue
    return value if isinstance(value, datetime) else None


def read_header(rows) -> dict:
    """The analysis header shared by every sheet. Operator and file path are skipped."""
    head = labelled(rows[:HEADER_ROWS])
    lines = [text(c) for row in rows[:4] for c in row if text(c)]
    software = next((s for s in lines if s.startswith("MicroActive")), None)
    instrument = None
    for line in lines:
        if "serial" in line.casefold():
            instrument = line.split()[0]  # model only, not the serial number
    return {
        "sample_name": text(head.get("sample"))[:120] or None,
        "analysed_at": parse_date(head.get("started") or head.get("completed")),
        "software": software,
        "instrument": instrument,
        "adsorptive": text(head.get("analysis adsorptive")) or None,
        "bath_temp_k": first_number(head.get("analysis bath temp.")),
        "sample_mass_g": first_number(head.get("sample mass")),
    }


def read_bet(sheets) -> dict:
    """BET values and fitted points from the BET tabular report."""
    for _name, rows in sheets:
        if not has_title(rows, "BET Report"):
            continue
        values = labelled(rows)
        area = values.get("bet surface area")
        out = {
            "bet_area_m2g": first_number(area),
            "bet_area_err": (numbers_in(area)[1:2] or [None])[0],
            "bet_slope": first_number(values.get("slope")),
            "bet_intercept": first_number(values.get("y-intercept")),
            "bet_c": first_number(values.get("c")),
            "bet_qm": first_number(values.get("qm")),
            "bet_r": first_number(values.get("correlation coefficient")),
            "cross_section_nm2": first_number(
                values.get("molecular cross-sectional area")
            ),
            "q_unit": unit_after(values.get("qm")) or None,
            "bet_fit_lo": None,
            "bet_fit_hi": None,
            "bet_fit_points": None,
            "header": read_header(rows),
        }
        start = find_header(rows, "Relative Pressure", "Quantity Adsorbed")
        points = (
            [r for r in numeric_rows(rows, start + 1, 2) if None not in r]
            if start is not None
            else []
        )
        if points:
            out["bet_fit_lo"] = min(p for p, _ in points)
            out["bet_fit_hi"] = max(p for p, _ in points)
            out["bet_fit_points"] = len(points)
            if not out["q_unit"]:
                out["q_unit"] = unit_in_brackets(rows[start], 1)
        if out["bet_area_m2g"] is None:
            raise BetError("The BET tabular report has no BET surface area.")
        return out
    raise BetError(
        "No BET tabular report in the workbook. Include the BET report when exporting "
        "from MicroActive."
    )


def unit_in_brackets(row, index):
    labels = [text(c) for c in row if text(c)]
    if index < len(labels):
        match = re.search(r"\(([^)]*)\)", labels[index])
        if match:
            return match.group(1)
    return None


def read_isotherm(sheets) -> dict:
    """Adsorption and desorption points, and the median saturation pressure. The linear
    plot holds both branches; the tabular report is the fallback and gives p°."""
    ads, des, p0 = [], [], None
    for _name, rows in sheets:
        if not has_title(rows, "Isotherm Linear Plot"):
            continue
        start = find_header(rows, "Relative Pressure", "Quantity Adsorbed")
        if not start:
            continue
        branches = [text(c).casefold() for c in rows[start - 1] if text(c)]
        data = numeric_rows(rows, start + 1, 4)
        ads = [(r[0], r[1]) for r in data if r[0] is not None and r[1] is not None]
        des = [(r[2], r[3]) for r in data if r[2] is not None and r[3] is not None]
        if branches and branches[0].endswith("desorption"):
            ads, des = des, ads
        break
    for _name, rows in sheets:
        if not has_title(rows, "Isotherm Tabular Report"):
            continue
        start = find_header(rows, "Relative Pressure")
        if start is None:
            continue
        labels = [" ".join(text(c).split()).casefold() for c in rows[start]]
        col_q = next(
            (i for i, s in enumerate(labels) if s.startswith("quantity adsorbed")), None
        )
        col_p0 = next(
            (i for i, s in enumerate(labels) if s.startswith("saturation pressure")),
            None,
        )
        data = numeric_rows(rows, start + 1, len(labels))
        if col_p0 is not None:
            found = [r[col_p0] for r in data if r[col_p0] is not None]
            p0 = statistics.median(found) if found else None
        if not ads and col_q is not None:
            points = [
                (r[0], r[col_q])
                for r in data
                if r[0] is not None and r[col_q] is not None
            ]
            top = max(range(len(points)), key=lambda i: points[i][0], default=0)
            ads, des = points[: top + 1], points[top + 1 :]
        break
    if not ads:
        raise BetError(
            "No isotherm in the workbook. Include the isotherm linear plot or tabular "
            "report when exporting."
        )
    return {"ads": ads, "des": des, "p0_kpa": p0}


def read_dft(sheets) -> dict:
    """The DFT pore table and isotherm table, or {} if the workbook has no DFT."""
    out = {}
    for _name, rows in sheets:
        if not has_title(rows, "Porosity Distribution by Density Functional Theory"):
            continue
        for row in rows[HEADER_ROWS:]:
            line = " ".join(text(c) for c in row if text(c))
            low = line.casefold()
            if low.startswith("model:"):
                out["dft_model"] = line.split(":", 1)[1].strip()[:120]
            elif low.startswith("isotherm branch:"):
                out["dft_branch"] = line.split(":", 1)[1].strip()[:40]
            elif low.startswith("method:") and "regulari" in low:
                found = numbers_in(line)
                out["dft_lambda"] = found[-1] if found else None
            elif low.startswith("standard deviation of fit:"):
                out["dft_fit_sd"] = first_number(line.split(":", 1)[1])
        start = find_header(rows, "Pore Width", "Cumulative Pore Volume")
        if start is not None and "pore_width_a" not in out:
            table = [r for r in numeric_rows(rows, start + 1, 5) if r[0] is not None]
            out["pore_width_a"] = [r[0] for r in table]
            out["pore_cum_cm3g"] = [r[1] or 0.0 for r in table]
            out["pore_inc_cm3g"] = [r[2] or 0.0 for r in table]
            areas = [r[3] for r in table if r[3] is not None]
            out["pore_area_m2g"] = areas[-1] if areas else None
        start = find_header(rows, "Relative Pressure", "Experimental Quantity")
        if start is not None and "dft_p" not in out:
            table = [r for r in numeric_rows(rows, start + 1, 3) if None not in r]
            out["dft_p"] = [r[0] for r in table]
            out["dft_q_exp"] = [r[1] for r in table]
            out["dft_q_fit"] = [r[2] for r in table]
    if not out.get("pore_width_a"):
        return {}
    return out


def pore_range(widths, cumulative, incremental) -> dict:
    """D10, D50, D90 above MICROPORE_LIMIT_A, the smallest and largest width with
    volume, and the total pore volume."""
    out = {
        k: None
        for k in ("pore_d10_a", "pore_d50_a", "pore_d90_a", "pore_min_a", "pore_max_a")
    }
    out["pore_volume_cm3g"] = cumulative[-1] if cumulative else None
    with_volume = [w for w, v in zip(widths, incremental, strict=True) if v > 0]
    if with_volume:
        out["pore_min_a"], out["pore_max_a"] = min(with_volume), max(with_volume)
    if not cumulative:
        return out
    total = cumulative[-1]
    floor = max(
        (c for w, c in zip(widths, cumulative, strict=True) if w < MICROPORE_LIMIT_A),
        default=0.0,
    )
    if total - floor <= 0:
        return out

    def width_at(fraction):
        target = floor + fraction * (total - floor)
        return next(
            w for w, c in zip(widths, cumulative, strict=True) if c >= target - 1e-15
        )

    out["pore_d10_a"], out["pore_d50_a"], out["pore_d90_a"] = (
        width_at(0.1),
        width_at(0.5),
        width_at(0.9),
    )
    return out


DFT_KEYS = (
    "dft_model",
    "dft_branch",
    "dft_lambda",
    "dft_fit_sd",
    "dft_p",
    "dft_q_exp",
    "dft_q_fit",
    "pore_width_a",
    "pore_cum_cm3g",
    "pore_inc_cm3g",
    "pore_area_m2g",
    "pore_d10_a",
    "pore_d50_a",
    "pore_d90_a",
    "pore_min_a",
    "pore_max_a",
    "pore_volume_cm3g",
)


def read_workbook(name: str, data: bytes) -> dict:
    """Everything the tab stores, read from one workbook."""
    if len(data) > MAX_BET_BYTES:
        raise BetError("The workbook is larger than 10 MB.")
    sheets = open_workbook(name, data)
    bet = read_bet(sheets)
    header = bet.pop("header")
    iso = read_isotherm(sheets)
    dft = read_dft(sheets)
    result = {
        "file_name": Path(name).name[:200] or None,
        **header,
        **bet,
        "p0_kpa": iso["p0_kpa"],
        "ads": iso["ads"],
        "des": iso["des"],
        "sheets": len(sheets),
    }
    result.update({k: None for k in DFT_KEYS})
    result.update(dft)
    if dft:
        result.update(
            pore_range(dft["pore_width_a"], dft["pore_cum_cm3g"], dft["pore_inc_cm3g"])
        )
    return result


def chosen_range(data: dict, method: str):
    """(lo, hi) of the porosity range for a method, or (None, None)."""
    if method == "min_max":
        return data.get("pore_min_a"), data.get("pore_max_a")
    return data.get("pore_d10_a"), data.get("pore_d90_a")


def pore_method(value) -> str:
    return value if value in PORE_METHODS else "d10_d90"


# --- Waiting workbook between steps -------------------------------------------------


def clear_old_pending():
    if not PENDING_DIR.exists():
        return
    cutoff = time.time() - PENDING_MAX_AGE_S
    for path in PENDING_DIR.iterdir():
        if path.stat().st_mtime < cutoff:
            path.unlink(missing_ok=True)


def save_pending(material_id: str, user_key: str, name: str, data: bytes) -> str:
    """Reads the workbook and keeps what was read for step 2; returns a token."""
    parsed = read_workbook(name, data)
    clear_old_pending()
    PENDING_DIR.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex
    parsed["material_id"] = material_id
    parsed["user"] = user_key
    (PENDING_DIR / f"{token}.json").write_text(
        json.dumps(parsed, ensure_ascii=False, default=str), encoding="utf-8"
    )
    return token


def load_pending(token: str, material_id: str, user_key: str):
    """The parsed workbook, or None if there is none for this material and user."""
    if not TOKEN_PATTERN.match(token or ""):
        return None
    path = PENDING_DIR / f"{token}.json"
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("material_id") != material_id or data.get("user") != user_key:
        return None
    if data.get("analysed_at"):
        data["analysed_at"] = datetime.fromisoformat(data["analysed_at"])
    return data


def drop_pending(token: str):
    if TOKEN_PATTERN.match(token or ""):
        (PENDING_DIR / f"{token}.json").unlink(missing_ok=True)


# --- Database -----------------------------------------------------------------------

SCALARS = (
    "file_name",
    "sample_name",
    "analysed_at",
    "software",
    "instrument",
    "adsorptive",
    "bath_temp_k",
    "sample_mass_g",
    "p0_kpa",
    "q_unit",
    "bet_area_m2g",
    "bet_area_err",
    "bet_slope",
    "bet_intercept",
    "bet_c",
    "bet_qm",
    "bet_r",
    "cross_section_nm2",
    "bet_fit_lo",
    "bet_fit_hi",
    "bet_fit_points",
    "dft_model",
    "dft_branch",
    "dft_lambda",
    "dft_fit_sd",
    "pore_d10_a",
    "pore_d50_a",
    "pore_d90_a",
    "pore_min_a",
    "pore_max_a",
    "pore_volume_cm3g",
    "pore_area_m2g",
)
ARRAYS = (
    "dft_p",
    "dft_q_exp",
    "dft_q_fit",
    "pore_width_a",
    "pore_cum_cm3g",
    "pore_inc_cm3g",
)
COLUMNS = (
    SCALARS
    + ARRAYS
    + ("ads_p", "ads_q", "des_p", "des_q", "pore_method", "pore_lo_a", "pore_hi_a")
)


def save_result(material_id: str, data: dict, method: str):
    """Stores the result for a material, replacing any earlier one."""
    method = pore_method(method)
    has_dft = bool(data.get("pore_width_a"))
    values = {k: data.get(k) for k in SCALARS}
    values.update({k: data.get(k) or None for k in ARRAYS})
    values["ads_p"] = [p for p, _ in data["ads"]]
    values["ads_q"] = [q for _, q in data["ads"]]
    values["des_p"] = [p for p, _ in data.get("des") or []]
    values["des_q"] = [q for _, q in data.get("des") or []]
    lo, hi = chosen_range(data, method) if has_dft else (None, None)
    values["pore_method"] = method if has_dft else None
    values["pore_lo_a"], values["pore_hi_a"] = lo, hi
    names = ", ".join(COLUMNS)
    placeholders = ", ".join(["%s"] * (len(COLUMNS) + 1))
    updates = ", ".join(f"{c} = EXCLUDED.{c}" for c in COLUMNS)
    conn = get_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            f"INSERT INTO tbl_bet_porosity (material_id, {names}) "
            f"VALUES ({placeholders}) "
            f"ON CONFLICT (material_id) DO UPDATE SET {updates}, imported_at = now()",
            [material_id] + [values[c] for c in COLUMNS],
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def get_result(material_id: str):
    """The stored result of a material as a dict, or None."""
    conn = get_connection(read_only=True)
    cur = conn.cursor()
    try:
        cur.execute(
            f"SELECT {', '.join(COLUMNS)}, imported_at FROM tbl_bet_porosity "
            "WHERE material_id = %s",
            (material_id,),
        )
        row = cur.fetchone()
        names = [d[0] for d in cur.description] if row else []
    finally:
        cur.close()
        conn.close()
    if not row:
        return None
    result = dict(zip(names, row, strict=True))
    result["ads"] = list(
        zip(result.pop("ads_p") or [], result.pop("ads_q") or [], strict=True)
    )
    result["des"] = list(
        zip(result.pop("des_p") or [], result.pop("des_q") or [], strict=True)
    )
    return result


def set_pore_method(material_id: str, method: str) -> bool:
    """Switches the stored porosity range between D10–D90 and min–max."""
    method = pore_method(method)
    lo, hi = (
        ("pore_min_a", "pore_max_a")
        if method == "min_max"
        else ("pore_d10_a", "pore_d90_a")
    )
    conn = get_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            f"UPDATE tbl_bet_porosity SET pore_method = %s, pore_lo_a = {lo}, "
            f"pore_hi_a = {hi} WHERE material_id = %s AND pore_width_a IS NOT NULL",
            (method, material_id),
        )
        changed = cur.rowcount > 0
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()
    return changed


def delete_result(material_id: str) -> bool:
    conn = get_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            "DELETE FROM tbl_bet_porosity WHERE material_id = %s", (material_id,)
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


def chart_data(data: dict) -> dict:
    """What static/js/bet.js plots, from a parsed workbook or a stored result."""
    return {
        "q_unit": data.get("q_unit") or "mmol/g",
        "ads": [[p, q] for p, q in data.get("ads") or []],
        "des": [[p, q] for p, q in data.get("des") or []],
        "fit_lo": data.get("bet_fit_lo"),
        "fit_hi": data.get("bet_fit_hi"),
        "slope": data.get("bet_slope"),
        "intercept": data.get("bet_intercept"),
        "dft_p": data.get("dft_p") or [],
        "dft_exp": data.get("dft_q_exp") or [],
        "dft_fit": data.get("dft_q_fit") or [],
        "width": data.get("pore_width_a") or [],
        "cum": data.get("pore_cum_cm3g") or [],
        "inc": data.get("pore_inc_cm3g") or [],
        "ranges": {
            "d10_d90": [data.get("pore_d10_a"), data.get("pore_d90_a")],
            "min_max": [data.get("pore_min_a"), data.get("pore_max_a")],
        },
    }
