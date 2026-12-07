"""One row per coating across mixing, drying and calendering, for charts and for
training models (routers/process.py: /process and /process/dataset.csv).

Every value is read from what was recorded; a value that was not recorded is
None (an empty CSV cell), never a guess. A row is "complete" when the inputs a
model needs are all present.
"""

import csv
import io

from core.db import get_connection
from services.overview import scope_clause
from services.process import SOLVENT_WORD, build_process

COLUMNS = (
    "coating_id",
    "project",
    "material_id",
    "chemistry",
    "foil_id",
    "foil_um",
    "coat_weight_gsm",
    "mixing_id",
    "mix_energy_kj",
    "mix_duration_s",
    "mix_peak_power_w",
    "mix_stages",
    "active_pct",
    "conductive_pct",
    "binder_pct",
    "drying_method",
    "drying_setpoint_c",
    "drying_duration_min",
    "drying_web_speed_m_min",
    "calender_passes",
    "calender_gap_um",
    "thickness_before_um",
    "thickness_after_um",
    "compression_ratio",
    "theoretical_density_g_cm3",
    "density_g_cm3",
    "porosity_pct",
    "cells",
    "mean_formation_capacity",
)

# A row is complete (usable as a training example) when these are present.
REQUIRED = (
    "mix_energy_kj",
    "drying_method",
    "calender_gap_um",
    "porosity_pct",
)

ROLE_WORDS = {
    "active_pct": ("active",),
    "conductive_pct": ("conductive", "carbon"),
    "binder_pct": ("binder",),
}


def role_percentages(ingredients):
    """Mass per cent of active material, conductive additive and binder among
    the solids (solvent left out). Values are None if no solids are recorded.
    """
    solids = [i for i in ingredients if SOLVENT_WORD not in (i[1] or "").lower()]
    total = sum(i[2] for i in solids)
    result = dict.fromkeys(ROLE_WORDS)
    if total <= 0:
        return result
    for column, words in ROLE_WORDS.items():
        mass = sum(
            i[2] for i in solids if any(w in (i[1] or "").lower() for w in words)
        )
        result[column] = round(100 * mass / total, 2)
    return result


def cell_numbers(cur, coating_id):
    """(number of cells made from the coating, mean formation capacity of its
    single-layer and coin cells; None if none was recorded).
    """
    cur.execute(
        "SELECT (SELECT COUNT(*) FROM tbl_slp WHERE coating_id = %(c)s) "
        "+ (SELECT COUNT(*) FROM tbl_coincell WHERE coating_id = %(c)s) "
        "+ (SELECT COUNT(*) FROM tbl_mlp WHERE cat_coating_id = %(c)s "
        "OR an_coating_id = %(c)s)",
        {"c": coating_id},
    )
    cells = cur.fetchone()[0]
    cur.execute(
        "SELECT AVG(capacity) FROM ("
        "SELECT formation_capacity AS capacity FROM tbl_slp WHERE coating_id = %(c)s "
        "UNION ALL SELECT formation_capacity FROM tbl_coincell "
        "WHERE coating_id = %(c)s) x",
        {"c": coating_id},
    )
    mean = cur.fetchone()[0]
    return cells, round(float(mean), 1) if mean is not None else None


def dataset_row(cur, coating_id, chemistry):
    """One coating's row, or None if it has gone."""
    page = build_process(coating_id)
    if not page:
        return None
    coating, mix, final = page["coating"], page["mix"], page["final"]
    drying = page["dryings"][-1] if page["dryings"] else None
    passes = page["passes"]
    last = passes[-1] if passes else None
    first_before = next(
        (p["thickness_before_um"] for p in passes if p["thickness_before_um"]), None
    )
    ratio = None
    if first_before and final["thickness_um"]:
        ratio = round(first_before / final["thickness_um"], 3)
    cells, capacity = cell_numbers(cur, coating_id)
    row = dict.fromkeys(COLUMNS)
    row.update(
        {
            "coating_id": coating_id,
            "project": coating["project"],
            "material_id": coating["material_id"],
            "chemistry": chemistry,
            "foil_id": coating["foil_id"],
            "foil_um": coating["foil_um"],
            "coat_weight_gsm": coating["gsm"],
            "mixing_id": coating["mixing_id"],
            "drying_method": drying["method"] if drying else None,
            "drying_setpoint_c": drying["setpoint_c"] if drying else None,
            "drying_duration_min": drying["duration_min"] if drying else None,
            "drying_web_speed_m_min": drying["web_speed_m_min"] if drying else None,
            "calender_passes": len(passes),
            "calender_gap_um": last["gap_um"] if last else None,
            "thickness_before_um": first_before,
            "thickness_after_um": final["thickness_um"],
            "compression_ratio": ratio,
            "theoretical_density_g_cm3": rounded(page["theoretical_density"], 3),
            "density_g_cm3": rounded(final["density"], 3),
            "porosity_pct": rounded(final["porosity"], 1),
            "cells": cells,
            "mean_formation_capacity": capacity,
        }
    )
    if mix:
        row["mix_energy_kj"] = mix["energy_kj"]
        row["mix_duration_s"] = mix["duration_s"]
        row["mix_peak_power_w"] = mix["peak_power_w"]
        row["mix_stages"] = len(mix["stages"]) or None
    row.update(role_percentages(page["ingredients"]))
    return row


def rounded(value, places):
    return round(value, places) if value is not None else None


def build_dataset(allowed, project=None):
    """Rows for the coatings a user may see (allowed is get_allowed_projects();
    None = all), optionally narrowed to one project, newest coating first.
    """
    where, params = scope_clause(allowed, project, "c.project")
    conn = get_connection(read_only=True)
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT c.coating_id, m.chemistry FROM tbl_coating c "
            "LEFT JOIN tbl_materials m ON m.material_id = c.material_id"
            + where
            + " ORDER BY c.coating_date DESC NULLS LAST, c.coating_id",
            params,
        )
        coatings = cur.fetchall()
        rows = [dataset_row(cur, cid, chem) for cid, chem in coatings]
    finally:
        cur.close()
        conn.close()
    rows = [r for r in rows if r]
    for row in rows:
        row["complete"] = all(row[c] is not None for c in REQUIRED)
    return rows


def stage_counts(rows) -> dict:
    """How many of the rows have each step recorded, for the guide at the top of
    the page.
    """
    return {
        "total": len(rows),
        "mix": sum(1 for r in rows if r["mix_energy_kj"] is not None),
        "drying": sum(1 for r in rows if r["drying_method"]),
        "calendering": sum(1 for r in rows if r["calender_passes"]),
        "result": sum(1 for r in rows if r["porosity_pct"] is not None),
        "complete": sum(1 for r in rows if r["complete"]),
    }


def to_csv(rows) -> str:
    """The rows as CSV text; None becomes an empty cell."""
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(COLUMNS)
    for row in rows:
        writer.writerow(["" if row[c] is None else row[c] for c in COLUMNS])
    return out.getvalue()
