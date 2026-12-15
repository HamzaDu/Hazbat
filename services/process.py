"""Drying, calendering, electrode density and porosity of a coating.

Tables: tbl_coating (foil_id), tbl_foils, tbl_drying, tbl_calendering,
tbl_mixing_ingredient and tbl_materials (true_density_g_cm3).

Density and porosity are worked out from what was measured, not stored:
    electrode density (g/cm3) = coat weight (g/m2) / coating thickness (um)
    theoretical density       = 1 / sum(mass fraction / true density)
    porosity                  = 1 - electrode density / theoretical density
The coating thickness is the measured electrode thickness minus the foil.
"""

import math
from datetime import date

from psycopg2 import errors

from core.db import get_connection

METHODS = {
    "hot_plate": "Hot plate",
    "floating_oven": "Floating oven",
    "vacuum_oven": "Vacuum oven",
}

# Ingredients with this word in their role leave the dried electrode.
SOLVENT_WORD = "solvent"

DRYING_COLUMNS = (
    "drying_id, coating_id, method, setpoint_c, duration_min, web_speed_m_min, "
    "zone_temps_c, atmosphere, notes, performed_by, performed_on"
)
CALENDERING_COLUMNS = (
    "calendering_id, coating_id, pass_no, gap_um, roll_temp_c, "
    "thickness_before_um, thickness_after_um, notes, performed_by, performed_on"
)

FIELD_LABELS = {
    "setpoint_c": "Set temperature (°C)",
    "duration_min": "Duration (min)",
    "web_speed_m_min": "Web speed (m/min)",
    "pass_no": "Pass number",
    "gap_um": "Roller gap (µm)",
    "roll_temp_c": "Roll temperature (°C)",
    "thickness_before_um": "Thickness before (µm)",
    "thickness_after_um": "Thickness after (µm)",
    "performed_on": "Date",
}

# (minimum, maximum, minimum counts as valid); matches the table CHECKs.
RANGES = {
    "setpoint_c": (0, 400, True),
    "duration_min": (0, None, False),
    "web_speed_m_min": (0, None, False),
    "gap_um": (0, None, False),
    "roll_temp_c": (0, 300, True),
    "thickness_before_um": (0, None, False),
    "thickness_after_um": (0, None, False),
}


RECORD_TABLES = {
    "drying": ("tbl_drying", "drying_id"),
    "calendering": ("tbl_calendering", "calendering_id"),
}


class ProcessError(ValueError):
    """Values were rejected; the message is shown to the user."""


# --- Checking -----------------------------------------------------------------


def text_value(values: dict, field: str):
    """The value as stripped text, or None if missing or blank."""
    value = values.get(field)
    if value is None:
        return None
    value = str(value).strip()
    return value or None


def number_value(values: dict, field: str):
    """A finite float from the values (None if blank). Raises ProcessError."""
    text = text_value(values, field)
    if text is None:
        return None
    label = FIELD_LABELS[field]
    try:
        number = float(text)
    except ValueError:
        raise ProcessError(f"{label} must be a number.") from None
    if not math.isfinite(number):
        raise ProcessError(f"{label} must be a number.")
    low, high, low_allowed = RANGES[field]
    if number < low or (number == low and not low_allowed):
        raise ProcessError(f"{label} is out of range.")
    if high is not None and number > high:
        raise ProcessError(f"{label} is out of range.")
    return number


def date_value(values: dict):
    """The date as a date (None if blank). Raises ProcessError."""
    text = text_value(values, "performed_on")
    if text is None:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise ProcessError("Date must be a valid date.") from None


def clean_drying(values: dict) -> dict:
    """Tidy and check one drying record's values. Raises ProcessError."""
    method = text_value(values, "method")
    if method not in METHODS:
        raise ProcessError("Choose a drying method.")
    cleaned = {"method": method}
    for field in ("setpoint_c", "duration_min", "web_speed_m_min"):
        cleaned[field] = number_value(values, field)
    for field in ("zone_temps_c", "atmosphere", "notes", "performed_by"):
        cleaned[field] = text_value(values, field)
    cleaned["performed_on"] = date_value(values)
    if method != "floating_oven":  # these only mean something on the web line
        cleaned["web_speed_m_min"] = None
        cleaned["zone_temps_c"] = None
    return cleaned


def clean_calendering(values: dict) -> dict:
    """Tidy and check one calendering pass's values. Raises ProcessError."""
    cleaned = {}
    pass_text = text_value(values, "pass_no")
    if pass_text is None:
        cleaned["pass_no"] = None
    else:
        if not pass_text.isdigit() or int(pass_text) < 1:
            raise ProcessError("Pass number must be a whole number, 1 or more.")
        cleaned["pass_no"] = int(pass_text)
    for field in ("gap_um", "roll_temp_c", "thickness_before_um", "thickness_after_um"):
        cleaned[field] = number_value(values, field)
    before = cleaned["thickness_before_um"]
    after = cleaned["thickness_after_um"]
    if before is not None and after is not None and after > before:
        raise ProcessError(
            "Thickness after calendering cannot exceed the thickness before."
        )
    for field in ("notes", "performed_by"):
        cleaned[field] = text_value(values, field)
    cleaned["performed_on"] = date_value(values)
    return cleaned


# --- Calculations (no database) ------------------------------------------------


def electrode_density(coat_weight_gsm, thickness_um, foil_um):
    """Coating density in g/cm3, or None if an input is missing or the
    thickness is not more than the foil. g/m2 divided by um is g/cm3.
    """
    if coat_weight_gsm is None or thickness_um is None or foil_um is None:
        return None
    coating_um = thickness_um - foil_um
    if coating_um <= 0:
        return None
    return coat_weight_gsm / coating_um


def theoretical_density(ingredients):
    """(density in g/cm3 or None, names of materials with no true density).
    ingredients is (material_id, role, mass_g, true_density) per ingredient;
    solvents are left out. None if nothing is left or a density is missing.
    """
    kept = [i for i in ingredients if SOLVENT_WORD not in (i[1] or "").lower()]
    missing = [i[0] for i in kept if i[3] is None]
    total_mass = sum(i[2] for i in kept)
    if not kept or missing or total_mass <= 0:
        return None, missing
    volume = sum(i[2] / i[3] for i in kept)  # g divided by g/cm3 = cm3
    return total_mass / volume, []


def porosity_pct(density, theoretical):
    """Porosity in per cent, or None if either density is missing."""
    if density is None or not theoretical:
        return None
    return 100 * (1 - density / theoretical)


# --- Reading ---------------------------------------------------------------------


def list_foils(cur):
    """Active foils as (foil_id, material, thickness_um, label), Al then Cu,
    thinnest last within a material.
    """
    cur.execute(
        "SELECT foil_id, material, thickness_um FROM tbl_foils "
        "WHERE active ORDER BY material, thickness_um DESC"
    )
    foils = []
    for foil_id, material, thickness in cur.fetchall():
        name = "Aluminium" if material == "Al" else "Copper"
        foils.append(
            {
                "foil_id": foil_id,
                "material": material,
                "thickness_um": float(thickness),
                "label": f"{name} {float(thickness):g} µm",
            }
        )
    return foils


def coating_row(cur, coating_id):
    """The coating's own values, or None if it does not exist."""
    cur.execute(
        "SELECT c.coating_id, c.project, c.material_id, c.coat_weight_gsm, "
        "c.foil_id, f.thickness_um, c.mixing_id "
        "FROM tbl_coating c LEFT JOIN tbl_foils f ON f.foil_id = c.foil_id "
        "WHERE c.coating_id = %s",
        (coating_id,),
    )
    row = cur.fetchone()
    if not row:
        return None
    return {
        "coating_id": row[0],
        "project": row[1],
        "material_id": row[2],
        "gsm": float(row[3]) if row[3] is not None else None,
        "foil_id": row[4],
        "foil_um": float(row[5]) if row[5] is not None else None,
        "mixing_id": row[6],
    }


def has_mixing(cur) -> bool:
    """True if the mixing tables exist in this database."""
    cur.execute("SELECT to_regclass('tbl_mixing_run') IS NOT NULL")
    return cur.fetchone()[0]


def mix_summary(cur, mixing_id):
    """The linked mixing run's headline numbers and energy per stage, or None
    if there is no run (or no mixing tables).
    """
    if not mixing_id or not has_mixing(cur):
        return None
    cur.execute(
        "SELECT mixing_id, mixer, total_energy_kj, duration_s, peak_power_w "
        "FROM tbl_mixing_run WHERE mixing_id = %s",
        (mixing_id,),
    )
    row = cur.fetchone()
    if not row:
        return None
    cur.execute(
        "SELECT energy_kj FROM tbl_mixing_stage WHERE mixing_id = %s "
        "AND energy_kj IS NOT NULL ORDER BY stage_no",
        (mixing_id,),
    )
    stages = [float(r[0]) for r in cur.fetchall()]
    return {
        "mixing_id": row[0],
        "mixer": row[1],
        "energy_kj": float(row[2]) if row[2] is not None else None,
        "duration_s": int(row[3]) if row[3] is not None else None,
        "peak_power_w": float(row[4]) if row[4] is not None else None,
        "stages": [round(v, 1) for v in stages],
        "stage_peak": max(stages) if stages else None,
    }


def mix_ingredients(cur, mixing_id):
    """(material_id, role, mass_g, true_density) for each ingredient of a mix."""
    if not mixing_id or not has_mixing(cur):
        return []
    cur.execute(
        "SELECT i.material_id, i.role, i.mass_g, m.true_density_g_cm3 "
        "FROM tbl_mixing_ingredient i "
        "JOIN tbl_materials m ON m.material_id = i.material_id "
        "WHERE i.mixing_id = %s ORDER BY i.material_id",
        (mixing_id,),
    )
    return [
        (r[0], r[1], float(r[2]), float(r[3]) if r[3] is not None else None)
        for r in cur.fetchall()
    ]


def drying_records(cur, coating_id):
    cur.execute(
        f"SELECT {DRYING_COLUMNS} FROM tbl_drying WHERE coating_id = %s "
        "ORDER BY performed_on NULLS LAST, drying_id",
        (coating_id,),
    )
    names = [c.strip() for c in DRYING_COLUMNS.split(",")]
    records = [dict(zip(names, r, strict=True)) for r in cur.fetchall()]
    for record in records:
        record["method_label"] = METHODS[record["method"]]
        for field in ("setpoint_c", "duration_min", "web_speed_m_min"):
            if record[field] is not None:
                record[field] = float(record[field])
    return records


def calendering_records(cur, coating_id):
    cur.execute(
        f"SELECT {CALENDERING_COLUMNS} FROM tbl_calendering "
        "WHERE coating_id = %s ORDER BY pass_no",
        (coating_id,),
    )
    names = [c.strip() for c in CALENDERING_COLUMNS.split(",")]
    records = [dict(zip(names, r, strict=True)) for r in cur.fetchall()]
    for record in records:
        for field in (
            "gap_um",
            "roll_temp_c",
            "thickness_before_um",
            "thickness_after_um",
        ):
            if record[field] is not None:
                record[field] = float(record[field])
    return records


def add_density(record, coating, theoretical, key, thickness):
    """Put density and porosity of one thickness into a record under key_*."""
    density = electrode_density(coating["gsm"], thickness, coating["foil_um"])
    record[f"{key}_density"] = density
    record[f"{key}_porosity"] = porosity_pct(density, theoretical)


def build_process(coating_id):
    """Everything the process page shows for one coating, or None if there is
    no such coating. Densities and porosities are None when an input is missing;
    needs lists what to fill in to get them.
    """
    conn = get_connection(read_only=True)
    cur = conn.cursor()
    try:
        coating = coating_row(cur, coating_id)
        if not coating:
            return None
        foils = list_foils(cur)
        ingredients = mix_ingredients(cur, coating["mixing_id"])
        mix = mix_summary(cur, coating["mixing_id"])
        dryings = drying_records(cur, coating_id)
        passes = calendering_records(cur, coating_id)
    finally:
        cur.close()
        conn.close()

    theoretical, missing_density = theoretical_density(ingredients)
    needs = []
    if coating["gsm"] is None:
        needs.append("coat weight (edit the coating)")
    if coating["foil_um"] is None:
        needs.append("the foil")
    if not coating["mixing_id"]:
        needs.append("a linked mixing run (for the theoretical density)")
    elif not ingredients:
        needs.append("the ingredients of the linked mixing run")
    for material_id in missing_density:
        needs.append(f"the true density of {material_id}")

    for record in passes:
        add_density(
            record, coating, theoretical, "before", record["thickness_before_um"]
        )
        add_density(record, coating, theoretical, "after", record["thickness_after_um"])
        before, after = record["thickness_before_um"], record["thickness_after_um"]
        ratio = None
        if before and after:
            ratio = before / after
        record["compression"] = ratio

    final = {"density": None, "porosity": None, "thickness_um": None}
    for record in passes:  # the last pass that has a result
        if record["after_density"] is not None:
            final = {
                "density": record["after_density"],
                "porosity": record["after_porosity"],
                "thickness_um": record["thickness_after_um"],
            }

    return {
        "coating": coating,
        "foils": foils,
        "mix": mix,
        "ingredients": ingredients,
        "final": final,
        "dryings": dryings,
        "passes": passes,
        "theoretical_density": theoretical,
        "needs": needs,
        "methods": METHODS,
        "next_pass": (passes[-1]["pass_no"] + 1) if passes else 1,
    }


# --- Detail page -------------------------------------------------------------------

# Tabs of a coating's detail page, in order. "drying" is the process page above.
DETAIL_TABS = {
    "overview": "Overview",
    "coating": "Coating process",
    "drying": "Drying & calendering",
    "sem": "SEM",
    "ambic": "AMBIC",
    "scantech": "Scantech",
    "properties": "Electrode properties",
    "qc": "QC & release",
}

# What each tab that has no data entry yet will hold; its page lists these so the
# gap is visible. Input forms (and the AMBIC and Scantech parsers) come later.
PLANNED_FIELDS = {
    "coating": [
        "Coating method (slot-die, comma bar, doctor blade)",
        "Coating gap / shim (µm)",
        "Web speed (m/min)",
        "Pump rate (ml/min)",
        "Coat width and coated length",
        "Slurry solids, viscosity and time since mixing",
        "Wet thickness and wet coat weight, target and measured",
        "Dry room dew point",
    ],
    "sem": [
        "Image file, section (surface or cross-section) and calendered or not",
        "Detector, accelerating voltage and magnification",
        "Acquired by and date",
        "Segmentation metrics: thickness, void fraction, agglomerates",
    ],
    "ambic": [
        "Raw AMBIC export, stored as uploaded",
        "Gauge, measured quantity and units",
        "Summary per scan: mean, CV, CD and MD CV, edge vs centre, out of limits",
    ],
    "scantech": [
        "Raw Scantech export, stored as uploaded",
        "Summary per scan: mean, CV, CD and MD CV, edge vs centre, out of limits",
    ],
    "properties": [
        "Adhesion: 90° peel strength (N/cm) and failure mode",
        "Sheet resistance (four-point probe)",
        "Through-plane resistance",
        "Mandrel bend / flexibility",
        "Tortuosity, pore size, surface roughness",
    ],
    "qc": [
        "Release checks against spec, pass or fail",
        "Defect log: type, position, action taken",
        "Usable length and who released it",
    ],
}

# Import status shown on the gauge tabs.
IMPORT_NOTES = {
    "ambic": (
        "Import is not set up yet: the AMBIC export format still has to be confirmed."
    ),
    "scantech": "Import is not set up yet. Scantech is being replaced by AMBIC.",
}


def coating_extra(cur, coating_id):
    """The coating's own fields that the process page does not need."""
    cur.execute(
        "SELECT coating_date, made_by, porosity, notes FROM tbl_coating "
        "WHERE coating_id = %s",
        (coating_id,),
    )
    row = cur.fetchone()
    return {
        "coating_date": row[0],
        "made_by": row[1],
        "entered_porosity": float(row[2]) if row[2] is not None else None,
        "notes": row[3],
    }


def gauge_scans(cur, coating_id):
    """The Mesys gauge scans of the coating, oldest first."""
    cur.execute(
        "SELECT scan_id, gauge, unit, started_at, mean_value, cv_percent, "
        "source_filename FROM tbl_coating_scan WHERE coating_id = %s ORDER BY scan_id",
        (coating_id,),
    )
    scans = []
    for row in cur.fetchall():
        scans.append(
            {
                "scan_id": row[0],
                "gauge": row[1],
                "unit": row[2],
                "started_at": row[3],
                "mean_value": float(row[4]) if row[4] is not None else None,
                "cv_percent": float(row[5]) if row[5] is not None else None,
                "source_filename": row[6],
            }
        )
    return scans


def coating_usage(cur, coating_id):
    """How many SLPs, coin cells and MLPs were made from the coating."""
    cur.execute(
        "SELECT (SELECT count(*) FROM tbl_slp WHERE coating_id = %s), "
        "(SELECT count(*) FROM tbl_coincell WHERE coating_id = %s), "
        "(SELECT count(*) FROM tbl_mlp "
        "WHERE cat_coating_id = %s OR an_coating_id = %s)",
        (coating_id, coating_id, coating_id, coating_id),
    )
    slp, coincell, mlp = cur.fetchone()
    return {"slp": slp, "coincell": coincell, "mlp": mlp}


def build_details(coating_id):
    """Everything the detail page shows for one coating: the process page's
    values plus its own fields, gauge scans and where it was used. None if there
    is no such coating.
    """
    page = build_process(coating_id)
    if not page:
        return None
    conn = get_connection(read_only=True)
    cur = conn.cursor()
    try:
        page["coating"].update(coating_extra(cur, coating_id))
        page["scans"] = gauge_scans(cur, coating_id)
        page["usage"] = coating_usage(cur, coating_id)
    finally:
        cur.close()
        conn.close()
    return page


# --- Writing -----------------------------------------------------------------------


def set_foil(coating_id: str, foil_id) -> None:
    """Set the coating's foil (None clears it). Raises ProcessError for an
    unknown or inactive foil.
    """
    conn = get_connection()
    cur = conn.cursor()
    try:
        if foil_id is not None:
            cur.execute(
                "SELECT 1 FROM tbl_foils WHERE foil_id = %s AND active", (foil_id,)
            )
            if not cur.fetchone():
                raise ProcessError("Choose a foil from the list.")
        cur.execute(
            "UPDATE tbl_coating SET foil_id = %s WHERE coating_id = %s",
            (foil_id, coating_id),
        )
        conn.commit()
    finally:
        cur.close()
        conn.close()


def add_drying(coating_id: str, values: dict) -> None:
    """Add a drying record. Raises ProcessError."""
    cleaned = clean_drying(values)
    conn = get_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            "INSERT INTO tbl_drying (coating_id, method, setpoint_c, duration_min, "
            "web_speed_m_min, zone_temps_c, atmosphere, notes, performed_by, "
            "performed_on) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                coating_id,
                cleaned["method"],
                cleaned["setpoint_c"],
                cleaned["duration_min"],
                cleaned["web_speed_m_min"],
                cleaned["zone_temps_c"],
                cleaned["atmosphere"],
                cleaned["notes"],
                cleaned["performed_by"],
                cleaned["performed_on"],
            ),
        )
        conn.commit()
    finally:
        cur.close()
        conn.close()


def add_calendering(coating_id: str, values: dict) -> None:
    """Add a calendering pass (no pass number = the next one). Raises ProcessError."""
    cleaned = clean_calendering(values)
    conn = get_connection()
    cur = conn.cursor()
    try:
        pass_no = cleaned["pass_no"]
        if pass_no is None:
            cur.execute(
                "SELECT COALESCE(MAX(pass_no), 0) + 1 FROM tbl_calendering "
                "WHERE coating_id = %s",
                (coating_id,),
            )
            pass_no = cur.fetchone()[0]
        try:
            cur.execute(
                "INSERT INTO tbl_calendering (coating_id, pass_no, gap_um, "
                "roll_temp_c, thickness_before_um, thickness_after_um, notes, "
                "performed_by, performed_on) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    coating_id,
                    pass_no,
                    cleaned["gap_um"],
                    cleaned["roll_temp_c"],
                    cleaned["thickness_before_um"],
                    cleaned["thickness_after_um"],
                    cleaned["notes"],
                    cleaned["performed_by"],
                    cleaned["performed_on"],
                ),
            )
        except errors.UniqueViolation:
            conn.rollback()
            raise ProcessError(
                f"Pass {pass_no} already exists for this coating."
            ) from None
        conn.commit()
    finally:
        cur.close()
        conn.close()


def delete_record(table: str, record_id: int):
    """Delete one drying or calendering record and return its coating_id, or
    None if there was no such record. table is 'drying' or 'calendering'.
    """
    table_name, id_column = RECORD_TABLES[table]  # fixed names, never from a request
    conn = get_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            f"DELETE FROM {table_name} WHERE {id_column} = %s RETURNING coating_id",
            (record_id,),
        )
        row = cur.fetchone()
        conn.commit()
    finally:
        cur.close()
        conn.close()
    return row[0] if row else None


def record_coating(table: str, record_id: int):
    """The coating a drying or calendering record belongs to, or None."""
    table_name, id_column = RECORD_TABLES[table]
    conn = get_connection(read_only=True)
    cur = conn.cursor()
    try:
        cur.execute(
            f"SELECT coating_id FROM {table_name} WHERE {id_column} = %s", (record_id,)
        )
        row = cur.fetchone()
    finally:
        cur.close()
        conn.close()
    return row[0] if row else None
