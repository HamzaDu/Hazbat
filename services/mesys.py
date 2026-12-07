"""Mesys coating scans: read a wet or dry gauge CSV, work out its uniformity summary,
save it against a coating and look it up.

Tables: tbl_coating_scan, tbl_coating_scan_lane, tbl_coating_scan_traverse
(migrations/006_mesys.sql). The file format is in docs/data-formats/mesys.md.

Reading a file and the maths need no database (parse_mesys_csv, uniformity_summary),
so tests can run them on their own.
"""

import csv
import hashlib
import io
import re
from datetime import datetime

import numpy as np
from psycopg2 import errors
from psycopg2.extras import execute_values

from core.db import get_connection
from services.records import project_visible

PARSER_VERSION = "mesys-1"
MAX_FILE_BYTES = 20 * 1024 * 1024
GAUGES = ("wet", "dry")
EDGE_TRIM_MM = 2.0  # skipped inside each coating edge, where the profile still slopes
EDGE_BAND_MM = 15.0  # outer band compared with the centre
MIN_COATED_POINTS = 8
# Coated: lane average above this share of the file's 90th percentile.
COATED_FRACTION = 0.5
MIN_SUMMARY_TRAVERSES = 20  # fewer than this and the summary is flagged as thin
# Lane edges follow the web in real files, so they keep the median.
VARYING_KEYS = ("lower_edge", "upper_edge")

# Lane column name (after "L<n> ") -> key. The source spells Intevent without an r.
LANE_FIELDS = {
    "Lower Edge": "lower_edge",
    "Upper Edge": "upper_edge",
    "Average": "average",
    "Plus Alarm": "plus_alarm",
    "Plus Intervent": "plus_intervention",
    "Plus Intevent": "plus_intervention",
    "Target": "target",
    "Minus Intevent": "minus_intervention",
    "Minus Intervent": "minus_intervention",
    "Minus Alarm": "minus_alarm",
    "Value Offset": "value_offset",
}
LIMIT_KEYS = (
    "lower_edge",
    "upper_edge",
    "target",
    "plus_alarm",
    "plus_intervention",
    "minus_intervention",
    "minus_alarm",
    "value_offset",
)
LANE_COUNT = 5
MAX_COUNT = 2_000_000_000  # scan counts are stored in INTEGER columns

# Fixed lists for SQL: column names never come from a request.
SCAN_COLUMNS = (
    "started_at",
    "traverses",
    "startup_traverses",
    "summary_traverses",
    "cd_start_mm",
    "cd_step_mm",
    "profile_points",
    "coated_start_mm",
    "coated_end_mm",
    "foil_level",
    "mean_value",
    "cv_percent",
    "cd_cv_percent",
    "md_cv_percent",
    "out_of_intervention_pct",
    "edge_centre_diff_percent",
)
SUMMARY_KEYS = SCAN_COLUMNS[7:]  # the numbers uniformity_summary() works out
NUMERIC_SCAN_COLUMNS = SCAN_COLUMNS[4:6] + SCAN_COLUMNS[7:]


class MesysError(ValueError):
    """A file or form value was rejected; the message is shown to the user."""


# --- Reading a file --------------------------------------------------------------


def to_float(text):
    """A float, or None for a blank or unreadable cell."""
    text = (text or "").strip()
    if not text:
        return None
    try:
        value = float(text)
    except ValueError:
        return None
    if value != value or value in (float("inf"), float("-inf")):
        return None
    return value


def to_time(text):
    try:
        return datetime.strptime((text or "").strip(), "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def suggest_gauge(filename):
    """'wet' for Station 1, 'dry' for Station 2, otherwise None."""
    found = re.search(r"Station[_ ]*(\d+)", filename or "", re.IGNORECASE)
    if not found:
        return None
    return {"1": "wet", "2": "dry"}.get(found.group(1))


def read_table(data: bytes):
    """(header names, rows) with the names stripped and every row cut to the
    header length (the export adds 3 empty fields to each data row).
    """
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("latin-1")
    rows = list(csv.reader(io.StringIO(text, newline=""), delimiter=";"))
    non_blank = []
    for row in rows:
        if any(cell.strip() for cell in row):
            non_blank.append(row)
    rows = non_blank
    if len(rows) < 2:
        raise MesysError("The file has no data rows.")
    header = [name.strip() for name in rows[0]]
    body = []
    for row in rows[1:]:
        row = row[: len(header)]
        row = row + [""] * (len(header) - len(row))
        body.append(row)
    return header, body


def find_columns(header):
    """Column positions: traverse fields, lane fields and the profile columns."""
    index = {}
    lanes = {n: {} for n in range(1, LANE_COUNT + 1)}
    profile = []
    for position, name in enumerate(header):
        if not name:  # the ' ' separator columns
            continue
        lane = re.match(r"^L([1-5])\s+(.+)$", name)
        if lane and lane.group(2).strip() in LANE_FIELDS:
            key = LANE_FIELDS[lane.group(2).strip()]
            lanes[int(lane.group(1))][key] = position
        elif to_float(name) is not None:
            profile.append((float(name), position))
        else:
            index[name] = position
    return index, lanes, profile


def column_values(body, position):
    return [to_float(row[position]) for row in body]


def parse_mesys_csv(data: bytes, filename=None):
    """Read a Mesys CSV. Returns a dict:
    scan: the tbl_coating_scan columns (with the uniformity summary),
    lanes: one dict per lane that holds data,
    traverses: one dict per row,
    warnings: things worth telling the user,
    filename_gauge: 'wet' or 'dry' from the station number, or None.
    """
    if len(data) > MAX_FILE_BYTES:
        raise MesysError("The file is larger than 20 MB.")
    header, body = read_table(data)
    index, lane_columns, profile_columns = find_columns(header)
    if "Date" not in index:
        raise MesysError("Missing column: Date. Is this a Mesys export?")
    if len(profile_columns) < MIN_COATED_POINTS:
        raise MesysError("No numeric profile columns found.")
    warnings = []

    cd_mm = np.array([c[0] for c in profile_columns])
    positions = [c[1] for c in profile_columns]
    profile = np.full((len(body), len(positions)), np.nan)
    for i, row in enumerate(body):
        for j, position in enumerate(positions):
            value = to_float(row[position])
            if value is not None:
                profile[i, j] = value
    cd_step = float(np.median(np.diff(cd_mm))) if len(cd_mm) > 1 else None
    if cd_step is not None and not cd_step > 0:
        raise MesysError("The profile columns must run in increasing order.")

    lanes, lane_series = read_lanes(body, lane_columns, warnings)
    first_lane = next(iter(lane_series), None)

    def series_of(name):
        if name not in index:
            return [None] * len(body)
        return column_values(body, index[name])

    average = series_of("Average")
    absolute = series_of("Scan Count Absolute")
    x_position = series_of("xPosition")
    session_x = series_of("Session xPosition")
    scan_count = series_of("Scan Count")
    for name, series in (("Scan Count Absolute", absolute), ("Scan Count", scan_count)):
        for value in series:
            if value is not None and not abs(value) <= MAX_COUNT:
                raise MesysError(f"{name} is too large.")
    traverses = []
    seen = set()
    for i, row in enumerate(body):
        number = int(absolute[i]) if absolute[i] is not None else i + 1
        if number in seen:
            raise MesysError(f"Scan Count Absolute {number} appears twice.")
        seen.add(number)
        lane_averages = []
        for lane_no in range(1, LANE_COUNT + 1):
            series = lane_series.get(lane_no)
            lane_averages.append(series[i] if series else None)
        traverses.append(
            {
                "traverse_no": number,
                "measured_at": to_time(row[index["Date"]]),
                "x_position": x_position[i],
                "session_x_position": session_x[i],
                "scan_count": None if scan_count[i] is None else int(scan_count[i]),
                "average": average[i],
                "lane_averages": lane_averages,
                "is_startup": False,
                "in_summary": False,
                "profile": [
                    None if np.isnan(v) else float(v) for v in profile[i].tolist()
                ],
            }
        )
    # The lane average that drives the control chart: lane 1, else the file's Average.
    if first_lane is not None:
        control = lane_series[first_lane]
        limits = next(lane for lane in lanes if lane["lane_no"] == first_lane)
    else:
        control = average
        limits = {}
    startup = find_startup(control, limits, warnings)
    coated = find_coated_rows(control)
    included = [c and not s for c, s in zip(coated, startup, strict=True)]
    for traverse, flag, keep in zip(traverses, startup, included, strict=True):
        traverse["is_startup"] = flag
        traverse["in_summary"] = keep

    summary = uniformity_summary(profile, cd_mm, control, limits, included)
    warnings += summary.pop("warnings")
    stamps = [t["measured_at"] for t in traverses if t["measured_at"]]
    scan = {
        "started_at": min(stamps) if stamps else None,
        "traverses": len(traverses),
        "startup_traverses": int(sum(startup)),
        "summary_traverses": int(sum(included)),
        "cd_start_mm": float(cd_mm[0]),
        "cd_step_mm": cd_step,
        "profile_points": len(cd_mm),
        **summary,
        "parser_version": PARSER_VERSION,
        "source_filename": filename,
        "source_sha256": hashlib.sha256(data).hexdigest(),
    }
    return {
        "scan": scan,
        "lanes": lanes,
        "traverses": traverses,
        "warnings": warnings,
        "filename_gauge": suggest_gauge(filename),
    }


def read_lanes(body, lane_columns, warnings):
    """Lane limits (stored once) and each lane's average series. Only lanes that
    hold data are returned.
    """
    lanes = []
    series = {}
    for lane_no, columns in lane_columns.items():
        lane = {"lane_no": lane_no}
        filled = False
        for key in LIMIT_KEYS:
            lane[key] = None
            if key not in columns:
                continue
            values = column_values(body, columns[key])
            found = [v for v in values if v is not None]
            if not found:
                continue
            filled = True
            lane[key] = found[0]
            if len(set(found)) > 1 and key in VARYING_KEYS:
                lane[key] = float(np.median(found))
            elif len(set(found)) > 1:
                warnings.append(f"L{lane_no} {key} changes within the file.")
        if "average" in columns:
            values = column_values(body, columns["average"])
            if any(v is not None for v in values):
                filled = True
                series[lane_no] = values
        if filled:
            lanes.append(lane)
    return lanes, series


def find_startup(control, limits, warnings):
    """One flag per traverse: True for the leading run of traverses whose lane
    average is outside the alarm band (the web is still ramping up). Once one
    sits inside the band, later ones are never start-up. If none ever does, nothing
    is flagged and a warning says so.
    """
    flags = [False] * len(control)
    high = limits.get("plus_alarm")
    low = limits.get("minus_alarm")
    if high is None or low is None:
        return flags
    first_inside = None
    for i, value in enumerate(control):
        if value is not None and low <= value <= high:
            first_inside = i
            break
    if first_inside is None:
        warnings.append("The lane average never reaches the alarm band.")
        return flags
    for i in range(first_inside):
        flags[i] = True
    return flags


def find_coated_rows(control):
    """One flag per traverse: True when the web carries coating, judged by the lane
    average being above half of the file's 90th percentile (bare foil at the start
    or end of a session reads near zero). With no lane average, every traverse counts.
    """
    values = np.array([np.nan if v is None else v for v in control], dtype=float)
    if np.all(np.isnan(values)):
        return [True] * len(control)
    reference = np.nanpercentile(values, 90)
    if not reference > 0:
        return [False] * len(control)
    return [bool(v > COATED_FRACTION * reference) for v in values]


# --- Maths -----------------------------------------------------------------------


def longest_run(mask):
    """(first, last) index of the longest run of True, or None."""
    best = None
    start = None
    for i, flag in enumerate(list(mask) + [False]):
        if flag and start is None:
            start = i
        elif not flag and start is not None:
            if best is None or i - start > best[1] - best[0] + 1:
                best = (start, i - 1)
            start = None
    return best


def find_coated_region(profile, cd_mm):
    """Column range (first, last) of the coating, from the median profile: columns
    above half way between its lowest and highest level, the longest such run.
    """
    centre = np.nanmedian(profile, axis=0)
    if np.all(np.isnan(centre)):
        return None
    low = np.nanmin(centre)
    high = np.nanmax(centre)
    if not high > low:
        return None
    level = low + 0.5 * (high - low)
    return longest_run(np.nan_to_num(centre, nan=low) >= level)


def cv_percent(values):
    """100 * std / mean of the non-blank values, or None."""
    values = values[~np.isnan(values)]
    if values.size < 2:
        return None
    mean = float(values.mean())
    if not mean > 0:
        return None
    return float(100.0 * values.std() / mean)


def uniformity_summary(profile, cd_mm, control, limits, included):
    """The per-scan summary, from the traverses marked in `included` (coated and not
    start-up) and the columns inside the coating (found from the profile, not from
    the lane edges).

    profile: traverses x CD positions, NaN for blanks. control: the lane average of
    each traverse. limits: the lane's limits. Values are net of the foil level,
    the profile reading outside the coating.
    Returns SUMMARY_KEYS plus "warnings".
    """
    result = {key: None for key in SUMMARY_KEYS}
    result["warnings"] = []
    steady = np.array(included, dtype=bool)
    if not steady.any():
        result["warnings"].append("No coated, steady traverses; no summary.")
        return result
    if steady.sum() < MIN_SUMMARY_TRAVERSES:
        result["warnings"].append(
            f"The summary rests on only {steady.sum()} traverses."
        )
    rows = profile[steady]
    region = find_coated_region(rows, cd_mm)
    if region is None:
        result["warnings"].append("Could not find the coating in the profile.")
        return result
    step = float(np.median(np.diff(cd_mm))) if len(cd_mm) > 1 else 1.0
    trim = int(np.ceil(EDGE_TRIM_MM / step))
    first, last = region[0] + trim, region[1] - trim
    if last - first + 1 < MIN_COATED_POINTS:
        result["warnings"].append("The coated width is too narrow to summarise.")
        return result
    result["coated_start_mm"] = float(cd_mm[region[0]])
    result["coated_end_mm"] = float(cd_mm[region[1]])

    centre = np.nanmedian(rows, axis=0)
    off_coating = np.concatenate(
        [centre[: max(region[0] - trim, 0)], centre[region[1] + trim + 1 :]]
    )
    off_coating = off_coating[~np.isnan(off_coating)]
    foil = float(np.median(off_coating)) if off_coating.size >= 3 else 0.0
    result["foil_level"] = foil

    block = rows[:, first : last + 1] - foil
    mean = float(np.nanmean(block))
    result["mean_value"] = mean
    if not mean > 0:
        result["warnings"].append("The mean coating value is not above zero.")
        return result
    result["cv_percent"] = cv_percent(block.ravel())
    result["cd_cv_percent"] = cv_percent(np.nanmean(block, axis=0))
    result["md_cv_percent"] = cv_percent(np.nanmean(block, axis=1))
    result["edge_centre_diff_percent"] = edge_centre_difference(block, step)

    high = limits.get("plus_intervention")
    low = limits.get("minus_intervention")
    if high is not None and low is not None:
        values = [v for v, keep in zip(control, included, strict=True) if keep]
        values = [v for v in values if v is not None]
        if values:
            outside = [v for v in values if v < low or v > high]
            result["out_of_intervention_pct"] = 100.0 * len(outside) / len(values)
    return result


def edge_centre_difference(block, step):
    """Mean of the two outer bands minus the mean of the middle, as % of the middle.
    block is traverses x coated columns (net values).
    """
    width = block.shape[1]
    band = int(round(EDGE_BAND_MM / step))
    band = max(1, min(band, width // 4))
    edges = np.concatenate([block[:, :band].ravel(), block[:, width - band :].ravel()])
    middle = block[:, band : width - band]
    if middle.size == 0 or np.all(np.isnan(middle)):
        return None
    middle_mean = float(np.nanmean(middle))
    if not middle_mean > 0:
        return None
    return float(100.0 * (np.nanmean(edges) - middle_mean) / middle_mean)


def pair_by_x_position(wet_x, dry_x, tolerance):
    """Match wet and dry traverses that sit at the same xPosition (within tolerance).

    The web can stand still for several traverses, so one xPosition may hold many
    traverses. Returns one (wet indices, dry indices) pair per distinct wet position
    that has a dry position within tolerance, in order of position.
    """
    dry_places = {}
    for j, x in enumerate(dry_x):
        if x is not None:
            dry_places.setdefault(round(x, 4), []).append(j)
    wet_places = {}
    for i, x in enumerate(wet_x):
        if x is not None:
            wet_places.setdefault(round(x, 4), []).append(i)
    dry_keys = np.array(sorted(dry_places))
    pairs = []
    for x in sorted(wet_places):
        if dry_keys.size == 0:
            break
        nearest = dry_keys[int(np.argmin(np.abs(dry_keys - x)))]
        if abs(nearest - x) <= tolerance:
            pairs.append((wet_places[x], dry_places[float(nearest)]))
    return pairs


# --- Saving ----------------------------------------------------------------------


def coating_project(cur, coating_id):
    """(found, project) for a coating."""
    cur.execute("SELECT project FROM tbl_coating WHERE coating_id = %s", (coating_id,))
    row = cur.fetchone()
    return (True, row[0]) if row else (False, None)


def save_scan(coating_id, gauge, filename, data, allowed):
    """Parse the file and save the scan, its lanes and its traverses in one
    transaction. Raises MesysError for a bad file, a coating that does not exist or
    that this user may not use, or a file that was loaded before.
    """
    if gauge not in GAUGES:
        raise MesysError("Choose wet or dry.")
    parsed = parse_mesys_csv(data, filename)
    scan = parsed["scan"]

    conn = get_connection()
    cur = conn.cursor()
    try:
        found, project = coating_project(cur, coating_id or "")
        if not found:
            raise MesysError(f"Coating {coating_id} doesn't exist.")
        if not project_visible(project, allowed):
            raise MesysError("Choose one of your own coatings.")
        cur.execute(
            "SELECT scan_id FROM tbl_coating_scan WHERE source_sha256 = %s",
            (scan["source_sha256"],),
        )
        existing = cur.fetchone()
        if existing:
            raise MesysError(
                f"This file has already been loaded as scan {existing[0]}."
            )

        columns = ["coating_id", "gauge", *SCAN_COLUMNS]
        columns += ["parser_version", "source_filename", "source_sha256"]
        values = [coating_id, gauge]
        values += [scan[c] for c in SCAN_COLUMNS]
        values += [scan["parser_version"], filename, scan["source_sha256"]]
        try:
            cur.execute(
                f"INSERT INTO tbl_coating_scan ({', '.join(columns)}) "
                f"VALUES ({', '.join(['%s'] * len(columns))}) RETURNING scan_id",
                values,
            )
        except errors.UniqueViolation:
            # Another upload of the same file got in after the check above.
            raise MesysError("This file has already been loaded.") from None
        scan_id = cur.fetchone()[0]

        lane_columns = ["lane_no", *LIMIT_KEYS]
        lane_rows = []
        for lane in parsed["lanes"]:
            row = [scan_id]
            for column in lane_columns:
                row.append(lane[column])
            lane_rows.append(tuple(row))
        execute_values(
            cur,
            f"INSERT INTO tbl_coating_scan_lane (scan_id, {', '.join(lane_columns)}) "
            "VALUES %s",
            lane_rows,
        )
        rows = []
        for t in parsed["traverses"]:
            rows.append(
                (
                    scan_id,
                    t["traverse_no"],
                    t["measured_at"],
                    t["x_position"],
                    t["session_x_position"],
                    t["scan_count"],
                    t["average"],
                    t["lane_averages"],
                    t["is_startup"],
                    t["in_summary"],
                    t["profile"],
                )
            )
        execute_values(
            cur,
            "INSERT INTO tbl_coating_scan_traverse (scan_id, traverse_no, measured_at, "
            "x_position, session_x_position, scan_count, average, lane_averages, "
            "is_startup, in_summary, profile) VALUES %s",
            rows,
            template="(%s, %s, %s, %s, %s, %s, %s, %s::numeric[], %s, %s, %s::real[])",
            page_size=200,
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()
    return {"scan_id": scan_id, "warnings": parsed["warnings"], **scan}


# --- Looking scans up --------------------------------------------------------------


def number(value):
    return None if value is None else float(value)


def stamp(value):
    return value.isoformat(timespec="seconds") if value else None


LIST_COLUMNS = ("scan_id", "coating_id", "gauge", "source_filename", *SCAN_COLUMNS)


def scan_row(row):
    scan = dict(zip(LIST_COLUMNS, row, strict=True))
    scan["started_at"] = stamp(scan["started_at"])
    for key in NUMERIC_SCAN_COLUMNS:
        scan[key] = number(scan[key])
    return scan


SCAN_SELECT = (
    f"SELECT s.{', s.'.join(LIST_COLUMNS)}, c.project "
    "FROM tbl_coating_scan s JOIN tbl_coating c ON c.coating_id = s.coating_id "
)


def list_scans(allowed, coating_id=None):
    """The scans this user may see (optionally for one coating), newest first."""
    conn = get_connection(read_only=True)
    cur = conn.cursor()
    try:
        if coating_id:
            cur.execute(
                SCAN_SELECT + "WHERE s.coating_id = %s ORDER BY s.scan_id DESC",
                (coating_id,),
            )
        else:
            cur.execute(SCAN_SELECT + "ORDER BY s.scan_id DESC")
        rows = cur.fetchall()
    finally:
        cur.close()
        conn.close()
    return [scan_row(r[:-1]) for r in rows if project_visible(r[-1], allowed)]


def get_scan(scan_id, allowed):
    """One scan's summary and lane limits, or None if it does not exist or is
    not visible.
    """
    conn = get_connection(read_only=True)
    cur = conn.cursor()
    try:
        cur.execute(SCAN_SELECT + "WHERE s.scan_id = %s", (scan_id,))
        row = cur.fetchone()
        if not row or not project_visible(row[-1], allowed):
            return None
        scan = scan_row(row[:-1])
        cur.execute(
            f"SELECT lane_no, {', '.join(LIMIT_KEYS)} FROM tbl_coating_scan_lane "
            "WHERE scan_id = %s ORDER BY lane_no",
            (scan_id,),
        )
        names = ["lane_no", *LIMIT_KEYS]
        lanes = []
        for r in cur.fetchall():
            lane = dict(zip(names, r, strict=True))
            for key in LIMIT_KEYS:
                lane[key] = number(lane[key])
            lanes.append(lane)
    finally:
        cur.close()
        conn.close()
    return {"scan": scan, "lanes": lanes}


def get_traverse_averages(scan_id, allowed):
    """Each traverse's position and averages (no profiles), or None if the scan
    does not exist or is not visible.
    """
    if get_scan(scan_id, allowed) is None:
        return None
    conn = get_connection(read_only=True)
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT traverse_no, measured_at, x_position, session_x_position, "
            "average, lane_averages, is_startup, in_summary "
            "FROM tbl_coating_scan_traverse "
            "WHERE scan_id = %s ORDER BY traverse_no",
            (scan_id,),
        )
        rows = cur.fetchall()
    finally:
        cur.close()
        conn.close()
    out = []
    for r in rows:
        lane_averages = [number(v) for v in (r[5] or [])]
        out.append(
            {
                "traverse_no": r[0],
                "measured_at": stamp(r[1]),
                "x_position": number(r[2]),
                "session_x_position": number(r[3]),
                "average": number(r[4]),
                "lane_averages": lane_averages,
                "is_startup": r[6],
                "in_summary": r[7],
            }
        )
    return out


def get_profiles(scan_id):
    """Every traverse's profile as a list of lists (None for blanks), with the CD
    position of the first column and the step. For checks and models; no
    visibility check, so callers filter first.
    """
    conn = get_connection(read_only=True)
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT profile FROM tbl_coating_scan_traverse "
            "WHERE scan_id = %s ORDER BY traverse_no",
            (scan_id,),
        )
        return [r[0] for r in cur.fetchall()]
    finally:
        cur.close()
        conn.close()


def visible_coatings(allowed):
    """Coatings this user may upload a scan for: [{"id", "label"}]."""
    conn = get_connection(read_only=True)
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT coating_id, project, coating_date FROM tbl_coating "
            "ORDER BY coating_id"
        )
        rows = cur.fetchall()
    finally:
        cur.close()
        conn.close()
    out = []
    for coating_id, project, coating_date in rows:
        if not project_visible(project, allowed):
            continue
        parts = [str(x) for x in (project, coating_date) if x]
        out.append({"id": coating_id, "label": " · ".join(parts)})
    return out
