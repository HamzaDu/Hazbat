"""Overview (home) page data (routers/home.py, templates/overview.html).

build_overview() gathers the counts, the recent cell genealogy and the open
items for the projects a user may see. Mixing is optional: if the mixing
tables do not exist yet, those parts show as "not recorded".
"""

from services.lineage import build_lineage

RECENT_CELLS = 10

# Every cell type as (id, type, project, date, cathode coating, anode coating).
# Half cells (SLP, coin cell) have a cathode coating only.
CELLS_SQL = (
    "SELECT mlp_id AS id, 'mlp' AS type, project, date_made, "
    "cat_coating_id AS cat, an_coating_id AS an FROM tbl_mlp "
    "UNION ALL SELECT slp_id, 'slp', project, date_made, coating_id, NULL "
    "FROM tbl_slp "
    "UNION ALL SELECT coincell_id, 'coincell', project, date_made, coating_id, NULL "
    "FROM tbl_coincell"
)


def has_mixing(cur) -> bool:
    cur.execute("SELECT to_regclass('tbl_mixing_run') IS NOT NULL")
    return cur.fetchone()[0]


def scope_clause(allowed, project, column="project"):
    """SQL and params that limit rows to the projects the user may see,
    and to one project if one is chosen. allowed None = admin (all).
    """
    clauses, params = [], []
    if allowed is not None:
        clauses.append(f"{column} = ANY(%s)")
        params.append(list(allowed))
    if project:
        clauses.append(f"{column} = %s")
        params.append(project)
    return (" WHERE " + " AND ".join(clauses)) if clauses else "", params


def visible_projects(cur, allowed):
    """Project names for the project picker."""
    if allowed is None:
        cur.execute("SELECT project_name FROM tbl_projects WHERE active = true")
        return sorted(r[0] for r in cur.fetchall())
    return sorted(allowed)


def one_count(cur, sql, params):
    cur.execute(sql, params)
    return cur.fetchone()[0]


def coating_step(cur, coating_id, mixing):
    """One electrode branch: material, mix and coating (None if no coating)."""
    if not coating_id:
        return None
    if mixing:
        cur.execute(
            "SELECT c.coating_id, c.coat_weight_gsm, m.material_id, m.chemistry, "
            "r.mixing_id, r.total_energy_kj FROM tbl_coating c "
            "LEFT JOIN tbl_materials m ON m.material_id = c.material_id "
            "LEFT JOIN tbl_mixing_run r ON r.mixing_id = c.mixing_id "
            "WHERE c.coating_id = %s",
            (coating_id,),
        )
    else:
        cur.execute(
            "SELECT c.coating_id, c.coat_weight_gsm, m.material_id, m.chemistry, "
            "NULL, NULL FROM tbl_coating c "
            "LEFT JOIN tbl_materials m ON m.material_id = c.material_id "
            "WHERE c.coating_id = %s",
            (coating_id,),
        )
    row = cur.fetchone()
    if not row:
        return {
            "coating_id": coating_id,
            "gsm": None,
            "material_id": None,
            "chemistry": None,
            "mixing_id": None,
            "energy_kj": None,
        }
    return {
        "coating_id": row[0],
        "gsm": float(row[1]) if row[1] is not None else None,
        "material_id": row[2],
        "chemistry": row[3],
        "mixing_id": row[4],
        "energy_kj": round(float(row[5]), 1) if row[5] is not None else None,
    }


def mixing_stages(cur, featured):
    """Energy (kJ) of each stage of the featured cell's first linked mixing run,
    with the three biggest stages' share of the total. None if no run is linked.
    """
    mix_id = next(
        (
            b["mixing_id"]
            for b in (featured["cathode"], featured["anode"])
            if b and b["mixing_id"]
        ),
        None,
    )
    if not mix_id:
        return None
    cur.execute(
        "SELECT energy_kj FROM tbl_mixing_stage WHERE mixing_id = %s "
        "AND energy_kj IS NOT NULL ORDER BY stage_no",
        (mix_id,),
    )
    values = [float(r[0]) for r in cur.fetchall()]
    if not values:
        return None
    total = sum(values)
    top = sorted(range(len(values)), key=lambda i: -values[i])[:3]
    return {
        "mixing_id": mix_id,
        "values": [round(v, 1) for v in values],
        "peak": round(max(values), 1),
        "top": sorted(top),
        "top_share": round(100 * sum(values[i] for i in top) / total) if total else 0,
    }


def branch_linked(step, mixing):
    """True if the branch has its material, and its mix where mixing exists."""
    return bool(step and step["material_id"] and (step["mixing_id"] or not mixing))


def build_overview(cur, allowed, project=None):
    """Everything the overview page shows. allowed is get_allowed_projects()
    (None = admin). project narrows it to one project the user may see.
    """
    projects = visible_projects(cur, allowed)
    if project and project not in projects:
        project = None  # ignore a project the user may not see
    mixing = has_mixing(cur)
    where, params = scope_clause(allowed, project)

    coatings = one_count(cur, f"SELECT COUNT(*) FROM tbl_coating{where}", params)
    n_cells = {
        t: one_count(cur, f"SELECT COUNT(*) FROM {tbl}{where}", params)
        for t, tbl in (
            ("slp", "tbl_slp"),
            ("coincell", "tbl_coincell"),
            ("mlp", "tbl_mlp"),
        )
    }
    mixes = (
        one_count(cur, f"SELECT COUNT(*) FROM tbl_mixing_run{where}", params)
        if mixing
        else None
    )
    materials = one_count(cur, "SELECT COUNT(*) FROM tbl_materials", ())
    traced = one_count(
        cur,
        "SELECT COUNT(*) FROM tbl_coating c WHERE c.material_id IS NOT NULL"
        + (" AND c.mixing_id IS NOT NULL" if mixing else "")
        + (where.replace(" WHERE ", " AND ") if where else ""),
        params,
    )
    energy_kj = None
    if mixing:
        cur.execute(
            "SELECT SUM(r.total_energy_kj) FROM tbl_mixing_run r "
            "WHERE r.mixing_id IN (SELECT mixing_id FROM tbl_coating "
            "WHERE mixing_id IS NOT NULL"
            + (where.replace(" WHERE ", " AND ") if where else "")
            + ")",
            params,
        )
        total = cur.fetchone()[0]
        energy_kj = round(float(total), 1) if total is not None else None

    cur.execute(
        f"SELECT id, type, project, date_made, cat, an FROM ({CELLS_SQL}) c"
        + where
        + f" ORDER BY date_made DESC NULLS LAST, id LIMIT {RECENT_CELLS}",
        params,
    )
    recent = cur.fetchall()

    genealogy = []
    for cell_id, cell_type, cell_project, _date, cat, an in recent:
        cathode = coating_step(cur, cat, mixing)
        anode = coating_step(cur, an, mixing)
        branches = [b for b in (cathode, anode) if b]
        genealogy.append(
            {
                "id": cell_id,
                "type": cell_type,
                "project": cell_project,
                "cathode": cathode,
                "anode": anode,
                "linked": bool(branches)
                and all(branch_linked(b, mixing) for b in branches),
            }
        )

    # Featured chain: the newest multi-layer pouch cell, else the newest cell.
    featured = next((g for g in genealogy if g["type"] == "mlp"), None) or (
        genealogy[0] if genealogy else None
    )
    if featured:
        lineage = build_lineage(cur, featured["type"], featured["id"])
        if lineage:
            featured["completeness"] = lineage["completeness"]
            featured["energy_kwh"] = lineage["totals"].get("energy_kwh")
        kj = [
            b["energy_kj"]
            for b in (featured["cathode"], featured["anode"])
            if b and b["energy_kj"] is not None
        ]
        featured["energy_kj"] = round(sum(kj), 1) if kj else None
        featured["stages"] = mixing_stages(cur, featured) if mixing else None

    cur.execute(
        f"SELECT COUNT(*) FROM ({CELLS_SQL}) c{where}"
        + (" AND" if where else " WHERE")
        + " EXISTS (SELECT 1 FROM tbl_cycling_data d WHERE d.record_id = c.id)",
        params,
    )
    cells_with_cycling = cur.fetchone()[0]
    total_cells = sum(n_cells.values())

    unmixed = (
        one_count(
            cur,
            "SELECT COUNT(*) FROM tbl_coating c WHERE c.mixing_id IS NULL"
            + (where.replace(" WHERE ", " AND ") if where else ""),
            params,
        )
        if mixing
        else None
    )
    open_items = []
    if total_cells and not cells_with_cycling:
        open_items.append(
            ("warn", "No cycling data for any cell.", "/cycling/upload", "Upload")
        )
    elif total_cells and cells_with_cycling < total_cells:
        n = total_cells - cells_with_cycling
        open_items.append(
            (
                "warn",
                f"{n} of {total_cells} cells have no cycling data.",
                "/cycling/upload",
                "Upload",
            )
        )
    if unmixed:
        open_items.append(
            (
                "warn",
                f"{unmixed} coating(s) are not linked to a mixing run.",
                "/mixing",
                "Mixing",
            )
        )
    if not mixing:
        open_items.append(
            ("none", "Mixing is not set up in this database yet.", None, None)
        )
    open_items.append(
        ("none", "Drying and calendering have no data source yet.", None, None)
    )
    if total_cells:
        open_items.append(
            ("warn", "End-of-life passport fields are placeholders.", None, None)
        )

    return {
        "projects": projects,
        "project": project,
        "mixing": mixing,
        "counts": {
            "materials": materials,
            "mixes": mixes,
            "coatings": coatings,
            "cells": total_cells,
            "cells_by_type": n_cells,
            "cells_with_cycling": cells_with_cycling,
            "traced": traced,
        },
        "energy_kj": energy_kj,
        "genealogy": genealogy,
        "featured": featured,
        "open_items": open_items,
        "recent_limit": RECENT_CELLS,
    }
