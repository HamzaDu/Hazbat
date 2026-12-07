"""Per-cycle tables into tbl_cycling_data and tbl_cycle_summary (no web code).

Used by the Severson loader (scripts/load_severson.py), the synthetic cycling data and
the upload step (services/cycle_protocol.py). Rows are dicts with the SUMMARY_COLUMNS of
services/cycle_features.py plus the EXTRA_COLUMNS below; a missing value is None.

Severson file format (JSON; scripts/synth/cycling.py writes one):
    {"cells": {"<cell id>": {
        "cycle_life": 812,                # optional, for checking only
        "charge_policy": "6C(40%)-3C",    # optional, kept as the settings comment
        "summary": {
            "QD": [...], "QC": [...],     # Ah per cycle, index 0 = cycle 1
            "chargetime": [...],          # minutes per cycle
            "IR": [...], "Tmax": [...]},
        "cycles": {                       # optional: the curves of cycles 10 and 100
            "9": {"Qdlin": [...]},
            "99": {"Qdlin": [...]}}}}}
This is the in-memory cell structure features_from_severson_cell() already reads. A
real Severson .mat file must first be converted to it (that needs h5py).
"""

import json
import math

from psycopg2.extras import execute_values

from core.db import get_connection
from services.cycle_features import (
    FeatureError,
    features_from_severson_cell,
    save_analysis,
)

EXTRA_COLUMNS = (
    "charge_energy_mwh",
    "discharge_energy_mwh",
    "mean_charge_v",
    "mean_discharge_v",
    "c_rate",
)
SEVERSON = "severson_2019"


def save_cycle_extras(cur, cycling_id, rows):
    """Set the EXTRA_COLUMNS of a file's existing tbl_cycle_summary rows."""
    values = []
    for row in rows:
        entry = [cycling_id, row["cycle_no"]]
        for name in EXTRA_COLUMNS:
            entry.append(row.get(name))
        values.append(tuple(entry))
    if not values:
        return
    execute_values(
        cur,
        "UPDATE tbl_cycle_summary s SET charge_energy_mwh = v.ce, "
        "discharge_energy_mwh = v.de, mean_charge_v = v.cv, "
        "mean_discharge_v = v.dv, c_rate = v.cr "
        "FROM (VALUES %s) AS v(cid, n, ce, de, cv, dv, cr) "
        "WHERE s.cycling_id = v.cid AND s.cycle_no = v.n",
        values,
        template="(%s::int, %s::int, %s::float8, %s::float8, "
        "%s::float8, %s::float8, %s::float8)",
    )


def insert_cycle_table(conn, record_id, rows, info, features=None, error=None):
    """Insert one cycling file row and its per-cycle rows; the caller commits.
    info holds source, protocol, file_path and optionally filename, technique,
    settings_comment, settings_material. An older file with the same source and
    file_path is replaced. Returns the new cycling_id.
    """
    cur = conn.cursor()
    try:
        cur.execute(
            "DELETE FROM tbl_cycling_data WHERE source = %s AND file_path = %s",
            (info["source"], info["file_path"]),
        )
        maximum = None
        for row in rows:
            value = row.get("discharge_mah")
            if value is not None and (maximum is None or value > maximum):
                maximum = value
        cur.execute(
            "INSERT INTO tbl_cycling_data (record_id, filename, file_path, "
            "num_points, max_capacity_mah, num_cycles, protocol, source, "
            "settings_comment, settings_material, technique) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
            "RETURNING cycling_id",
            (
                record_id,
                info.get("filename"),
                info["file_path"],
                len(rows),
                maximum,
                len(rows),
                info.get("protocol"),
                info["source"],
                info.get("settings_comment"),
                info.get("settings_material"),
                info.get("technique"),
            ),
        )
        cycling_id = cur.fetchone()[0]
        summary = []
        for row in rows:
            entry = dict(row)
            entry.setdefault("passed_gate", True)
            summary.append(entry)
        analysis = {
            "summary": summary,
            "gate": [],
            "features": features,
            "error": error,
            "n_cycles": len(rows),
        }
        save_analysis(cycling_id, record_id, analysis, conn=conn)
        save_cycle_extras(cur, cycling_id, summary)
    finally:
        cur.close()
    return cycling_id


def read_cycle_rows(record_id, source=None, conn=None):
    """The per-cycle rows of a record's newest file, in cycle order, as dicts with
    the summary and extra columns (to read back what was stored). source limits
    the choice of file; conn reads inside the caller's transaction."""
    names = [
        "cycle_no",
        "discharge_mah",
        "charge_mah",
        "coulombic_eff",
        "charge_time_s",
        *EXTRA_COLUMNS,
    ]
    newest = "SELECT cycling_id FROM tbl_cycling_data WHERE record_id = %s"
    values = [record_id]
    if source:
        newest += " AND source = %s"
        values.append(source)
    newest += " ORDER BY uploaded_at DESC, cycling_id DESC LIMIT 1"
    query = (
        "SELECT "
        + ", ".join(names)
        + " FROM tbl_cycle_summary WHERE cycling_id = ("
        + newest
        + ") ORDER BY cycle_no"
    )
    own = conn is None
    if own:
        conn = get_connection(read_only=True)
    cur = conn.cursor()
    try:
        cur.execute(query, values)
        found = cur.fetchall()
    finally:
        cur.close()
        if own:
            conn.close()
    rows = []
    for found_row in found:
        rows.append(dict(zip(names, found_row, strict=True)))
    return rows


# --- Severson ------------------------------------------------------------------


def finite_or_none(value):
    """A float, or None for a missing, NaN or infinite value."""
    if value is None:
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def non_negative(value):
    """finite_or_none(), and None for a negative value (the table forbids it)."""
    value = finite_or_none(value)
    if value is not None and value < 0:
        return None
    return value


def severson_rows(cell):
    """Per-cycle rows for one Severson-style cell (see the module docstring).
    Capacity goes from Ah to mAh and charge time from minutes to seconds. A QC or
    chargetime list shorter than QD leaves the missing cycles as None (not recorded).
    """
    summary = cell["summary"]
    discharge = summary["QD"]
    charge = summary.get("QC")
    times = summary.get("chargetime")
    rows = []
    for index, qd in enumerate(discharge):
        discharge_mah = non_negative(None if qd is None else float(qd) * 1000)
        charge_mah = None
        if charge is not None and index < len(charge):
            qc = non_negative(charge[index])
            charge_mah = None if qc is None else qc * 1000
        efficiency = None
        if discharge_mah is not None and charge_mah:
            ratio = discharge_mah / charge_mah
            efficiency = ratio if ratio > 0 else None
        charge_time_s = None
        if times is not None and index < len(times):
            minutes = non_negative(times[index])
            charge_time_s = None if minutes is None else minutes * 60
        rows.append(
            {
                "cycle_no": index + 1,
                "discharge_mah": discharge_mah,
                "charge_mah": charge_mah,
                "coulombic_eff": efficiency,
                "charge_time_s": charge_time_s,
                "passed_gate": bool(discharge_mah),
            }
        )
    return rows


def severson_features(cell):
    """(features, error) for a cell: the early-life features when the cell has
    its cycle 10 and 100 curves and 100 cycles, otherwise (None, why not)."""
    try:
        return features_from_severson_cell(cell), None
    except (KeyError, IndexError, ValueError, FeatureError) as e:
        return None, f"No features: {e!r}"


def read_severson_file(path):
    """The cells of a Severson-style JSON file: {cell id: cell dict}."""
    with open(path) as f:
        return json.load(f)["cells"]


def load_severson_cells(cells, conn=None):
    """Put cells (as read_severson_file() gives them) into tbl_cycling_data and
    tbl_cycle_summary with source 'severson_2019' and protocol 'long_term'. The
    cell ID is the record ID. Returns [(cell id, cycling_id, n cycles)]. Commits,
    unless conn is given (then the caller commits or rolls back).
    """
    own = conn is None
    if own:
        conn = get_connection()
    loaded = []
    try:
        for cell_id in sorted(cells):
            cell = cells[cell_id]
            rows = severson_rows(cell)
            features, error = severson_features(cell)
            info = {
                "source": SEVERSON,
                "protocol": "long_term",
                "file_path": f"{SEVERSON}:{cell_id}",
                "filename": f"{cell_id}.json",
                "technique": "GCPL",
                "settings_comment": cell.get("charge_policy"),
            }
            cycling_id = insert_cycle_table(conn, cell_id, rows, info, features, error)
            loaded.append((cell_id, cycling_id, len(rows)))
        if own:
            conn.commit()
    except Exception:
        if own:
            conn.rollback()
        raise
    finally:
        if own:
            conn.close()
    return loaded
