"""Overview page data (needs the dev seed).

pytest -q tests/test_overview.py
"""

import os
import sys
from pathlib import Path

import pytest
from psycopg2 import OperationalError

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from core.db import get_connection  # noqa: E402
from services.overview import build_overview  # noqa: E402


def database_available() -> bool:
    try:
        get_connection().close()
        return True
    except OperationalError:
        return False


pytestmark = pytest.mark.skipif(
    not database_available(), reason="no database reachable (set DATABASE_URL)"
)


@pytest.fixture
def cur():
    conn = get_connection(read_only=True)
    cursor = conn.cursor()
    yield cursor
    cursor.close()
    conn.close()


def count(cur, sql, params=()):
    cur.execute(sql, params)
    return cur.fetchone()[0]


def test_admin_counts_match_the_tables(cur):
    o = build_overview(cur, None)
    assert o["counts"]["coatings"] == count(cur, "SELECT COUNT(*) FROM tbl_coating")
    assert o["counts"]["cells_by_type"] == {
        "slp": count(cur, "SELECT COUNT(*) FROM tbl_slp"),
        "coincell": count(cur, "SELECT COUNT(*) FROM tbl_coincell"),
        "mlp": count(cur, "SELECT COUNT(*) FROM tbl_mlp"),
    }
    assert o["counts"]["cells"] == sum(o["counts"]["cells_by_type"].values())


def test_user_with_no_projects_sees_nothing(cur):
    o = build_overview(cur, [])
    assert o["counts"]["coatings"] == 0
    assert o["counts"]["cells"] == 0
    assert o["genealogy"] == []
    assert o["featured"] is None
    assert o["energy_kj"] is None


def test_project_picker_only_offers_allowed_projects(cur):
    o = build_overview(cur, ["LEAP"])
    assert o["projects"] == ["LEAP"]


def test_a_project_the_user_cannot_see_is_ignored(cur):
    """Asking for another project (e.g. ?project=FAST) must not widen the scope."""
    narrow = build_overview(cur, ["LEAP"])
    asked = build_overview(cur, ["LEAP"], project="FAST")
    assert asked["project"] is None
    assert asked["counts"] == narrow["counts"]
    assert [g["id"] for g in asked["genealogy"]] == [
        g["id"] for g in narrow["genealogy"]
    ]


def test_one_project_filter_narrows_counts(cur):
    leap = build_overview(cur, None, project="LEAP")
    assert leap["counts"]["coatings"] == count(
        cur, "SELECT COUNT(*) FROM tbl_coating WHERE project = 'LEAP'"
    )
    assert all(g["project"] == "LEAP" for g in leap["genealogy"])


def test_genealogy_is_limited_and_has_both_electrodes_for_mlp(cur):
    o = build_overview(cur, None)
    assert len(o["genealogy"]) <= o["recent_limit"]
    for g in o["genealogy"]:
        if g["type"] == "mlp":
            assert g["cathode"] and g["anode"]
        else:
            assert g["cathode"] and g["anode"] is None


def test_featured_cell_has_a_passport_score(cur):
    o = build_overview(cur, None)
    if not o["featured"]:
        pytest.skip("no cells in the database")
    k = o["featured"]["completeness"]
    assert 0 <= k["filled"] <= k["total"]


def test_featured_mixing_stages_when_a_mix_is_linked(cur):
    o = build_overview(cur, None)
    f = o["featured"]
    if not (f and o["mixing"] and (f["cathode"] or {}).get("mixing_id")):
        pytest.skip("newest cell has no linked mixing run")
    st = f["stages"]
    if not st:
        pytest.skip("the linked mixing run has no stages")
    assert st["values"] and st["peak"] == max(st["values"])
    assert len(st["top"]) == min(3, len(st["values"]))
    assert 0 < st["top_share"] <= 100
