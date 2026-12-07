"""Settings, extra per-cycle values and the protocol label of an uploaded .mpr file
(no web code). routers/cycling.py calls fill_after_upload() once a file is saved.

The sample file has no 'cycle number', 'I/mA' or 'mode' column, so cycles come from
'half cycle' (services/cycling.py) and the current from 'control/V/mA'.
"""

import logging
import math
import re

import numpy as np

from core.db import get_connection
from services.cycle_features import analyse_cycles, gate_step, save_analysis
from services.cycle_tables import save_cycle_extras
from services.cycling import group_full_cycles, split_half_cycles

log = logging.getLogger(__name__)

PROTOCOLS = ("formation", "rate_test", "long_term", "gitt", "eis", "other")
TECHNIQUES = ("GCPL", "GITT", "PEIS", "GEIS", "OCV", "CV", "CA", "CP", "MB")
EIS_TECHNIQUES = ("PEIS", "GEIS")
CURRENT_COLUMNS = ("I/mA", "control/V/mA")  # first one found is used

FORMATION_MAX_CYCLES = 5  # a few cycles at one rate
RATE_TEST_MIN_RATES = 3  # distinct C-rates for a rate test
LONG_TERM_MIN_CYCLES = 50

# Text in the settings module is a length byte then the text, at these places in the
# sample file. A place that does not look like text gives None.
COMMENT_LENGTH_AT = 7
MATERIAL_LENGTH_AT = 286


# --- Settings ------------------------------------------------------------------


def technique_from_filename(filename):
    """The technique named in a file name (e.g. GCPL), or None."""
    if not filename:
        return None
    words = re.split(r"[^A-Za-z0-9]+", filename)
    for word in words:
        if word.upper() in TECHNIQUES:
            return word.upper()
    return None


def text_at(blob, length_at):
    """The text whose length byte is at length_at in blob, or None if the bytes
    there do not look like plain text."""
    if length_at >= len(blob):
        return None
    length = blob[length_at]
    raw = blob[length_at + 1 : length_at + 1 + length]
    if length == 0 or len(raw) != length:
        return None
    if not re.fullmatch(rb"[ -~]+", raw):
        return None
    return raw.decode("ascii").strip() or None


def settings_blob(modules):
    """The data of the VMP settings module in galvani's module list, or None."""
    for module in modules:
        name = bytes(module["shortname"]).strip(b"\x00 ")
        if name.startswith(b"VMP Set"):
            return bytes(module["data"])
    return None


def read_settings(path, filename=None):
    """{"comment", "material", "technique"} of a .mpr file. Comment and material
    come from the settings module; the technique comes from the file name. Any of
    them may be None."""
    from galvani import BioLogic

    mpr = BioLogic.MPRfile(str(path))
    return settings_from_modules(mpr.modules, filename or str(path))


def settings_from_modules(modules, filename):
    """read_settings() on modules already read by galvani."""
    comment = None
    material = None
    blob = settings_blob(modules)
    if blob is not None:
        comment = text_at(blob, COMMENT_LENGTH_AT)
        material = text_at(blob, MATERIAL_LENGTH_AT)
    return {
        "comment": comment,
        "material": material,
        "technique": technique_from_filename(filename),
    }


# --- Per-cycle values ----------------------------------------------------------


def half_energy_mwh(part):
    """Energy of a half-cycle in mWh: the integral of voltage over capacity."""
    capacity = np.asarray(part["capacity_mah"], dtype=float)
    voltage = np.asarray(part["voltage_v"], dtype=float)
    if len(capacity) < 2:
        return None
    steps = np.abs(np.diff(capacity))
    middle = (voltage[1:] + voltage[:-1]) / 2
    return float(np.sum(middle * steps))


def mean_voltage(energy, part):
    """Energy over capacity in V, or None for an empty half-cycle."""
    if energy is None:
        return None
    capacity = part["capacity_mah"][-1]
    if not capacity:
        return None
    return energy / capacity


def half_currents(data):
    """{half cycle: typical current in mA (median of the absolute value)} from the
    current column, or {} if the file has none."""
    names = data.dtype.names if hasattr(data, "dtype") and data.dtype.names else ()
    column = None
    for name in CURRENT_COLUMNS:
        if name in names:
            column = name
            break
    if column is None:
        return {}
    halves = data["half cycle"]
    currents = {}
    for number in sorted(set(int(x) for x in halves)):
        values = np.abs(np.asarray(data[column][halves == number], dtype=float))
        values = values[np.isfinite(values)]
        if values.size:
            currents[number] = float(np.median(values))
    return currents


def first_capacity(cycles):
    """Reference capacity in mAh for C-rates: the first cycle with a discharge (or
    else a charge), or None."""
    for cycle in cycles:
        for name in ("discharge", "charge"):
            if name in cycle and cycle[name]["capacity_mah"][-1] > 0:
                return cycle[name]["capacity_mah"][-1]
    return None


def cycle_extras(cycles, currents):
    """One dict per cycle: cycle_no, charge and discharge energy (mWh) and mean
    voltage (V), and c_rate (current / first-cycle capacity). None where it cannot
    be worked out."""
    reference = first_capacity(cycles)
    rows = []
    for cycle in cycles:
        row = {
            "cycle_no": cycle["cycle"],
            "charge_energy_mwh": None,
            "discharge_energy_mwh": None,
            "mean_charge_v": None,
            "mean_discharge_v": None,
            "c_rate": None,
        }
        amps = []
        for name in ("charge", "discharge"):
            part = cycle.get(name)
            if not part:
                continue
            energy = half_energy_mwh(part)
            row[name + "_energy_mwh"] = energy
            row["mean_" + name + "_v"] = mean_voltage(energy, part)
            if part["half_cycle"] in currents:
                amps.append(currents[part["half_cycle"]])
        if amps and reference:
            row["c_rate"] = (sum(amps) / len(amps)) / reference
        rows.append(row)
    return rows


# --- Protocol label ------------------------------------------------------------


def distinct_rates(c_rates):
    """How many different C-rates there are. Rates within about 40 % of each
    other count as one (half-octave bins)."""
    bins = set()
    for rate in c_rates:
        if rate is not None and rate > 0 and math.isfinite(rate):
            bins.add(round(2 * math.log2(rate)))
    return len(bins)


def suggest_protocol(technique, n_cycles, c_rates):
    """One of PROTOCOLS. EIS and GITT come from the technique. Otherwise, from
    the data: several C-rates is a rate test, many cycles a long-term test, a few
    cycles at one rate a formation, anything else other. c_rates holds one value
    per cycle (None where unknown)."""
    if technique in EIS_TECHNIQUES:
        return "eis"
    if technique == "GITT":
        return "gitt"
    if n_cycles < 1:
        return "other"
    rates = distinct_rates(c_rates)
    if rates >= RATE_TEST_MIN_RATES and n_cycles < LONG_TERM_MIN_CYCLES:
        return "rate_test"
    if n_cycles >= LONG_TERM_MIN_CYCLES:
        return "long_term"
    if rates <= 1 and n_cycles <= FORMATION_MAX_CYCLES:
        return "formation"
    return "other"


# --- Reading a file and storing the results -------------------------------------


def analyse_upload(path, filename=None):
    """Everything the upload step stores for a .mpr file: {"settings", "analysis"
    (analyse_cycles() output, its summary rows holding the extra columns too),
    "protocol"}. Raises if the file cannot be read."""
    from galvani import BioLogic

    mpr = BioLogic.MPRfile(str(path))
    settings = settings_from_modules(mpr.modules, filename or str(path))
    halves = split_half_cycles(mpr.data, max_points=None, with_time=True)
    cycles = group_full_cycles(halves)
    analysis = analyse_cycles(cycles)
    count = analysis["n_cycles"]
    analysis["gate"].insert(0, gate_step("Readable .mpr file", count, count, True))

    extras = cycle_extras(cycles, half_currents(mpr.data))
    by_number = {}
    for extra in extras:
        by_number[extra["cycle_no"]] = extra
    rates = []
    for row in analysis["summary"]:
        extra = by_number[row["cycle_no"]]
        row.update(extra)
        rates.append(extra["c_rate"])
    protocol = suggest_protocol(settings["technique"], count, rates)
    return {"settings": settings, "analysis": analysis, "protocol": protocol}


def store_upload(conn, cycling_id, record_id, result):
    """Write an analyse_upload() result: the per-cycle rows, the features, and the
    protocol and settings on the file's row. The caller commits."""
    analysis = result["analysis"]
    save_analysis(cycling_id, record_id, analysis, conn=conn)
    cur = conn.cursor()
    try:
        save_cycle_extras(cur, cycling_id, analysis["summary"])
        settings = result["settings"]
        cur.execute(
            "UPDATE tbl_cycling_data SET protocol = %s, settings_comment = %s, "
            "settings_material = %s, technique = %s WHERE cycling_id = %s",
            (
                result["protocol"],
                settings["comment"],
                settings["material"],
                settings["technique"],
                cycling_id,
            ),
        )
    finally:
        cur.close()


def clean_text(value):
    """Text for the database: no NUL bytes (PostgreSQL refuses them)."""
    if value is None:
        return None
    return value.replace("\x00", "")


def fill_after_upload(record_id, file_path, filename=None):
    """Fill tbl_cycle_summary and the protocol label for a file just saved by the
    upload page. Never raises: any failure is logged and False is returned, so an
    upload is never lost because of this step."""
    try:
        result = analyse_upload(file_path, filename)
        for key in ("comment", "material"):
            result["settings"][key] = clean_text(result["settings"][key])
        conn = get_connection()
        try:
            cur = conn.cursor()
            cur.execute(
                "SELECT cycling_id FROM tbl_cycling_data WHERE record_id = %s "
                "AND file_path = %s ORDER BY cycling_id DESC LIMIT 1",
                (record_id, file_path),
            )
            row = cur.fetchone()
            cur.close()
            if row is None:
                raise LookupError("the uploaded file has no row in tbl_cycling_data")
            store_upload(conn, row[0], record_id, result)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
    except Exception:
        log.exception("Per-cycle step failed for %s; the upload is kept", file_path)
        return False
    return True
