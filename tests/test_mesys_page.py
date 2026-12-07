"""Mesys page and API against a real database (needs the dev seed, as the smoke test):
upload, round trip from synthetic file to database and back, and who may see what.

pytest -q tests/test_mesys_page.py
"""

import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from psycopg2 import OperationalError

import main
import routers.mesys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from core.db import get_admin_connection, get_connection  # noqa: E402
from scripts.synth.mesys import STATIONS, numbered_world, render_scan  # noqa: E402
from services.account import hash_password  # noqa: E402
from services.api import create_api_key  # noqa: E402
from services.mesys import SCAN_COLUMNS, get_profiles, parse_mesys_csv  # noqa: E402

# Until main.py lists the router, add it here so the page can be tested.
if not any(getattr(r, "path", "") == "/mesys" for r in main.app.routes):
    main.app.include_router(routers.mesys.router)

PREFIX = "TEST-MESYS"
COATING_A = f"{PREFIX}-A"
COATING_B = f"{PREFIX}-B"
USERNAME = "test_mesys_user"
PASSWORD = "test-mesys-pass"


def database_available() -> bool:
    try:
        get_connection().close()
        return True
    except OperationalError:
        return False


pytestmark = pytest.mark.skipif(
    not database_available(), reason="no database reachable (set DATABASE_URL)"
)


def none_to_nan(values):
    return [np.nan if v is None else v for v in values]


def one(sql):
    conn = get_connection()
    cur = conn.cursor()
    cur.execute(sql)
    row = cur.fetchone()
    cur.close()
    conn.close()
    return row[0] if row else None


def clean_up():
    conn = get_admin_connection()
    cur = conn.cursor()
    cur.execute(
        "DELETE FROM tbl_coating_scan WHERE coating_id LIKE %s", (PREFIX + "%",)
    )
    cur.execute("DELETE FROM tbl_coating WHERE coating_id LIKE %s", (PREFIX + "%",))
    cur.execute("DELETE FROM tbl_users WHERE username = %s", (USERNAME,))
    conn.commit()
    cur.close()
    conn.close()


@pytest.fixture(scope="module")
def setup():
    """Two coatings in two projects, a user who sees only the first project, and
    synthetic files.
    """
    clean_up()
    conn = get_connection(read_only=True)
    cur = conn.cursor()
    cur.execute("SELECT project_name FROM tbl_projects WHERE active ORDER BY 1")
    projects = [r[0] for r in cur.fetchall()]
    cur.close()
    conn.close()
    if len(projects) < 2:
        pytest.skip("needs two active projects")
    material = one("SELECT material_id FROM tbl_materials ORDER BY 1 LIMIT 1")

    conn = get_admin_connection()
    cur = conn.cursor()
    for coating_id, project in ((COATING_A, projects[0]), (COATING_B, projects[1])):
        cur.execute(
            "INSERT INTO tbl_coating (coating_id, material_id, project) "
            "VALUES (%s, %s, %s)",
            (coating_id, material, project),
        )
    cur.execute(
        "INSERT INTO tbl_users (username, password_hash, full_name, is_admin) "
        "VALUES (%s, %s, 'Test', FALSE) RETURNING user_id",
        (USERNAME, hash_password(PASSWORD)),
    )
    user_id = cur.fetchone()[0]
    cur.execute(
        "INSERT INTO tbl_user_projects (user_id, project_name) VALUES (%s, %s)",
        (user_id, projects[0]),
    )
    conn.commit()
    cur.close()
    conn.close()

    # A start time of its own, so the files differ from the synthetic world loaded by
    # scripts.load_world (a scan file can only be loaded once).
    files = {}
    for number, run in enumerate(numbered_world(3)):
        start = datetime(2025, 3, 1, 9, 0, 0) + timedelta(hours=number)
        files[number] = {gauge: render_scan(run, gauge, start) for gauge in STATIONS}
    yield {"user_id": user_id, "files": files}
    clean_up()


@pytest.fixture(scope="module")
def admin(setup):
    c = TestClient(main.app, follow_redirects=False)
    assert (
        c.post("/login", data={"username": "dev", "password": "dev"}).status_code == 303
    )
    return c


@pytest.fixture(scope="module")
def user(setup):
    c = TestClient(main.app, follow_redirects=False)
    response = c.post("/login", data={"username": USERNAME, "password": PASSWORD})
    assert response.status_code == 303
    return c


def upload(client, coating_id, pair, gauge="", name=None):
    data, truth = pair
    filename = name or truth["filename"]
    return client.post(
        "/mesys",
        data={"coating_id": coating_id, "gauge": gauge},
        files={"file": (filename, data, "text/csv")},
    )


def scan_id_of(response):
    assert response.status_code == 303, response.text[:300]
    location = response.headers["location"]
    assert location.startswith("/mesys?scan=") and location.endswith("&saved=1")
    return int(location.split("scan=")[1].split("&")[0])


# --- Access ----------------------------------------------------------------------


def test_login_needed():
    anonymous = TestClient(main.app, follow_redirects=False)
    assert anonymous.get("/mesys").status_code in (302, 303, 307)
    assert anonymous.post("/mesys", data={"coating_id": "x"}).status_code in (
        302,
        303,
        307,
    )
    for path in (
        "/api/mesys/1",
        "/api/mesys/1/traverses",
        f"/api/mesys/coatings/{COATING_A}/scans",
    ):
        assert anonymous.get(path).status_code in (302, 303, 307)


def test_bad_api_key_gets_401():
    anonymous = TestClient(main.app, follow_redirects=False)
    response = anonymous.get("/api/mesys/1", headers={"Authorization": "Bearer nope"})
    assert response.status_code == 401


def test_page_opens(admin):
    page = admin.get("/mesys")
    assert page.status_code == 200
    assert 'name="coating_id"' in page.text and 'name="gauge"' in page.text


# --- Upload checks ---------------------------------------------------------------


def test_wrong_file_type_rejected(admin, setup):
    pair = setup["files"][0]["wet"]
    response = upload(admin, COATING_A, pair, name="scan.xlsx")
    assert response.status_code == 400 and ".csv" in response.text


def test_garbage_file_rejected(admin):
    response = admin.post(
        "/mesys",
        data={"coating_id": COATING_A, "gauge": "wet"},
        files={"file": ("scan.csv", b"not a scan", "text/csv")},
    )
    assert response.status_code == 400


def test_unknown_coating_rejected(admin, setup):
    response = upload(admin, "TEST-MESYS-NOPE", setup["files"][0]["wet"])
    assert (
        response.status_code == 400
        and "TEST-MESYS-NOPE" in response.text.split("<form")[0]
    )


def test_gauge_needed_when_file_name_has_no_station(admin, setup):
    response = upload(admin, COATING_A, setup["files"][0]["wet"], name="scan.csv")
    assert response.status_code == 400 and "wet or dry" in response.text


def test_bad_gauge_rejected(admin, setup):
    response = upload(admin, COATING_A, setup["files"][0]["wet"], gauge="damp")
    assert response.status_code == 400


# --- Round trip ------------------------------------------------------------------


@pytest.fixture(scope="module")
def saved(admin, setup):
    """Run 0's wet file (gauge from the file name) and dry file (gauge chosen)."""
    wet = scan_id_of(upload(admin, COATING_A, setup["files"][0]["wet"]))
    dry = scan_id_of(upload(admin, COATING_A, setup["files"][0]["dry"], gauge="dry"))
    return {"wet": wet, "dry": dry}


def test_gauge_comes_from_the_station_number(admin, saved):
    assert admin.get(f"/api/mesys/{saved['wet']}").json()["scan"]["gauge"] == "wet"
    assert admin.get(f"/api/mesys/{saved['dry']}").json()["scan"]["gauge"] == "dry"


def test_summary_reads_back_as_parsed(admin, saved, setup):
    for gauge in ("wet", "dry"):
        data, truth = setup["files"][0][gauge]
        expected = parse_mesys_csv(data, truth["filename"])
        got = admin.get(f"/api/mesys/{saved[gauge]}").json()
        scan = got["scan"]
        assert scan["coating_id"] == COATING_A
        assert scan["source_filename"] == truth["filename"]
        assert scan["traverses"] == expected["scan"]["traverses"]
        assert scan["startup_traverses"] == expected["scan"]["startup_traverses"]
        for key in SCAN_COLUMNS[3:]:
            want = expected["scan"][key]
            if want is None:
                assert scan[key] is None
            else:
                assert scan[key] == pytest.approx(want, rel=1e-9)
        assert len(got["lanes"]) == 1
        lane = got["lanes"][0]
        assert lane["lane_no"] == 1
        assert lane["target"] == pytest.approx(truth["limits"]["Target"], abs=1e-3)
        assert lane["minus_intervention"] == pytest.approx(
            truth["limits"]["Minus Intevent"], abs=1e-3
        )
        assert lane["value_offset"] == pytest.approx(-truth["foil_level"])


def test_traverses_read_back_as_generated(admin, saved, setup):
    for gauge in ("wet", "dry"):
        truth = setup["files"][0][gauge][1]
        body = admin.get(f"/api/mesys/{saved[gauge]}/traverses").json()
        rows = body["traverses"]
        assert len(rows) == len(truth["x_position"])
        assert [r["x_position"] for r in rows] == pytest.approx(
            list(truth["x_position"])
        )
        assert [r["session_x_position"] for r in rows] == pytest.approx(
            list(truth["session_x_position"])
        )
        assert [r["lane_averages"][0] for r in rows] == pytest.approx(
            list(truth["lane_average"])
        )
        assert [len(r["lane_averages"]) for r in rows] == [5] * len(rows)
        assert rows[0]["lane_averages"][1] is None
        assert [r["traverse_no"] for r in rows] == list(range(1, len(rows) + 1))
        flags = [r["is_startup"] for r in rows]
        assert flags[0] and not flags[-1]


def test_profiles_read_back_as_generated(saved, setup):
    for gauge in ("wet", "dry"):
        truth = setup["files"][0][gauge][1]
        stored = get_profiles(saved[gauge])
        got = np.array(
            [none_to_nan(row) for row in stored],
            dtype=float,
        )
        assert got.shape == truth["profile"].shape
        assert np.allclose(got, truth["profile"], atol=1e-3, equal_nan=True)


def test_scans_listed_for_the_coating(admin, saved):
    body = admin.get(f"/api/mesys/coatings/{COATING_A}/scans").json()
    ids = {s["scan_id"] for s in body["scans"]}
    assert ids == {saved["wet"], saved["dry"]}
    assert {s["gauge"] for s in body["scans"]} == {"wet", "dry"}


def test_page_shows_a_chosen_scan(admin, saved):
    page = admin.get(f"/mesys?scan={saved['dry']}&saved=1")
    assert page.status_code == 200
    assert "Saved." in page.text and COATING_A in page.text


def test_same_file_twice_rejected(admin, saved, setup):
    response = upload(admin, COATING_A, setup["files"][0]["wet"])
    assert response.status_code == 400
    assert f"has already been loaded as scan {saved['wet']}" in response.text


def test_unknown_scan_is_404(admin, saved):
    assert admin.get("/api/mesys/999999999").status_code == 404
    assert admin.get("/api/mesys/999999999/traverses").status_code == 404
    assert admin.get("/api/mesys/abc").status_code == 422


# --- Who may see what ------------------------------------------------------------


@pytest.fixture(scope="module")
def other_project_scan(admin, setup):
    """A scan on the coating in the project the test user does not have."""
    return scan_id_of(upload(admin, COATING_B, setup["files"][1]["dry"], gauge="dry"))


def test_user_sees_their_own_projects_scan(user, saved):
    assert user.get(f"/api/mesys/{saved['wet']}").status_code == 200
    assert user.get(f"/api/mesys/{saved['wet']}/traverses").status_code == 200
    body = user.get(f"/api/mesys/coatings/{COATING_A}/scans").json()
    assert len(body["scans"]) == 2


def test_user_cannot_see_another_projects_scan(user, admin, other_project_scan):
    scan_id = other_project_scan
    assert admin.get(f"/api/mesys/{scan_id}").status_code == 200
    assert user.get(f"/api/mesys/{scan_id}").status_code == 404
    assert user.get(f"/api/mesys/{scan_id}/traverses").status_code == 404
    body = user.get(f"/api/mesys/coatings/{COATING_B}/scans").json()
    assert body["scans"] == []
    page = user.get(f"/mesys?scan={scan_id}")
    assert page.status_code == 200
    assert COATING_B not in page.text
    assert user.get("/mesys").text.count(COATING_B) == 0


def test_user_cannot_upload_to_another_projects_coating(user, setup):
    response = upload(user, COATING_B, setup["files"][2]["dry"], gauge="dry")
    assert response.status_code == 400
    assert "own coatings" in response.text
    assert COATING_B not in response.text.split("<form")[0]
    # nothing was saved
    count = one(
        f"SELECT count(*) FROM tbl_coating_scan WHERE coating_id = '{COATING_B}'"
    )
    assert count == 1  # only the admin's scan from the fixture above


def test_user_can_upload_to_their_own_coating(user, setup):
    response = upload(user, COATING_A, setup["files"][2]["wet"])
    scan_id = scan_id_of(response)
    assert user.get(f"/api/mesys/{scan_id}").status_code == 200


def test_coating_choices_hide_other_projects(user, admin):
    assert COATING_A in user.get("/mesys").text
    assert COATING_B not in user.get("/mesys").text
    assert COATING_B in admin.get("/mesys").text


def test_api_key_follows_the_same_rules(setup, saved, other_project_scan):
    key = create_api_key(setup["user_id"], "test-mesys")
    client = TestClient(main.app, follow_redirects=False)
    headers = {"Authorization": f"Bearer {key}"}
    assert client.get(f"/api/mesys/{saved['wet']}", headers=headers).status_code == 200
    other = client.get(f"/api/mesys/{other_project_scan}", headers=headers)
    assert other.status_code == 404
    other = client.get(f"/api/mesys/{other_project_scan}/traverses", headers=headers)
    assert other.status_code == 404
