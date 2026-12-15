"""Foil, drying, calendering, density and porosity (services/process.py,
routers/process.py). The calculations need no database; the page tests need the
dev seed (dev / dev login) and add and remove their own test records.

pytest -q tests/test_process.py
"""

import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from psycopg2 import OperationalError

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

import main  # noqa: E402
from core.db import get_connection  # noqa: E402
from services.process import (  # noqa: E402
    ProcessError,
    build_process,
    clean_calendering,
    clean_drying,
    electrode_density,
    porosity_pct,
    theoretical_density,
)

# 95 : 2.5 : 2.5 active / carbon / binder, plus a solvent that leaves the electrode
INGREDIENTS = [
    ("CAT-TEST-PROC", "active material", 95.0, 4.75),
    ("CAT-TEST-CB", "conductive additive", 2.5, 1.9),
    ("CAT-TEST-PVDF", "binder", 2.5, 1.78),
    ("CAT-TEST-NMP", "solvent", 50.0, None),
]
COATING = "CAT-TEST-PROC-C001"
MIX = "MIX-TEST-PROC"


# --- Calculations (no database) -----------------------------------------------


def test_density_is_gsm_over_coating_thickness():
    # 150 g/m2 on a 15 um foil, 65 um electrode: 50 um of coating, 3.0 g/cm3
    assert electrode_density(150, 65, 15) == pytest.approx(3.0)


@pytest.mark.parametrize(
    "args",
    [(None, 65, 15), (150, None, 15), (150, 65, None), (150, 15, 15), (150, 10, 15)],
)
def test_density_needs_every_input_and_a_coating_thicker_than_zero(args):
    assert electrode_density(*args) is None


def test_theoretical_density_ignores_the_solvent():
    density, missing = theoretical_density(INGREDIENTS)
    assert missing == []
    assert density == pytest.approx(4.40, abs=0.01)


def test_theoretical_density_names_a_missing_true_density():
    incomplete = [INGREDIENTS[0], ("CAT-TEST-CB", "conductive additive", 2.5, None)]
    density, missing = theoretical_density(incomplete)
    assert density is None
    assert missing == ["CAT-TEST-CB"]


def test_theoretical_density_of_nothing_is_none():
    assert theoretical_density([])[0] is None
    assert theoretical_density([INGREDIENTS[3]])[0] is None  # only solvent


def test_porosity_example():
    theory, _ = theoretical_density(INGREDIENTS)
    density = electrode_density(150, 65, 15)
    assert porosity_pct(density, theory) == pytest.approx(31.8, abs=0.2)


def test_porosity_needs_both_densities():
    assert porosity_pct(None, 4.4) is None
    assert porosity_pct(3.0, None) is None


# --- Checking what a user sends ---------------------------------------------------


def test_drying_needs_a_known_method():
    with pytest.raises(ProcessError):
        clean_drying({"method": "microwave"})
    with pytest.raises(ProcessError):
        clean_drying({})


def test_hot_plate_drops_floating_oven_fields():
    cleaned = clean_drying(
        {
            "method": "hot_plate",
            "setpoint_c": "80",
            "web_speed_m_min": "0.5",
            "zone_temps_c": "80, 100",
        }
    )
    assert cleaned["setpoint_c"] == 80
    assert cleaned["web_speed_m_min"] is None
    assert cleaned["zone_temps_c"] is None


def test_floating_oven_keeps_its_fields():
    cleaned = clean_drying(
        {"method": "floating_oven", "web_speed_m_min": "0.5", "zone_temps_c": "80, 100"}
    )
    assert cleaned["web_speed_m_min"] == 0.5
    assert cleaned["zone_temps_c"] == "80, 100"


@pytest.mark.parametrize(
    "values",
    [
        {"setpoint_c": "hot"},
        {"setpoint_c": "-5"},
        {"setpoint_c": "401"},
        {"duration_min": "0"},
        {"performed_on": "yesterday"},
    ],
)
def test_bad_drying_values_are_rejected(values):
    with pytest.raises(ProcessError):
        clean_drying({"method": "hot_plate", **values})


@pytest.mark.parametrize(
    "values",
    [
        {"pass_no": "0"},
        {"pass_no": "1.5"},
        {"gap_um": "-1"},
        {"thickness_before_um": "60", "thickness_after_um": "70"},
        {"roll_temp_c": "301"},
    ],
)
def test_bad_calendering_values_are_rejected(values):
    with pytest.raises(ProcessError):
        clean_calendering(values)


def test_blank_calendering_values_are_none():
    cleaned = clean_calendering({"pass_no": "", "gap_um": " "})
    assert cleaned["pass_no"] is None
    assert cleaned["gap_um"] is None


# --- Pages and database (needs the dev seed) --------------------------------------


def database_available() -> bool:
    try:
        get_connection().close()
        return True
    except OperationalError:
        return False


needs_database = pytest.mark.skipif(
    not database_available(), reason="no database reachable (set DATABASE_URL)"
)


def clear_test_records(cur):
    cur.execute("DELETE FROM tbl_coating WHERE coating_id = %s", (COATING,))
    cur.execute("DELETE FROM tbl_mixing_run WHERE mixing_id = %s", (MIX,))
    cur.execute(
        "DELETE FROM tbl_materials WHERE material_id IN "
        "('CAT-TEST-PROC', 'CAT-TEST-CB', 'CAT-TEST-PVDF', 'CAT-TEST-NMP')"
    )


@pytest.fixture
def coating():
    """A coating (150 g/m2) made from a mix whose ingredients have true
    densities; everything is removed afterwards.
    """
    conn = get_connection()
    cur = conn.cursor()
    clear_test_records(cur)
    for material_id, _role, _mass, density in INGREDIENTS:
        cur.execute(
            "INSERT INTO tbl_materials (material_id, true_density_g_cm3) "
            "VALUES (%s, %s)",
            (material_id, density),
        )
    cur.execute(
        "INSERT INTO tbl_mixing_run (mixing_id, project) VALUES (%s, 'LEAP')", (MIX,)
    )
    for material_id, role, mass, _density in INGREDIENTS:
        cur.execute(
            "INSERT INTO tbl_mixing_ingredient (mixing_id, material_id, role, mass_g) "
            "VALUES (%s, %s, %s, %s)",
            (MIX, material_id, role, mass),
        )
    cur.execute(
        "INSERT INTO tbl_coating (coating_id, material_id, project, coat_weight_gsm, "
        "mixing_id) VALUES (%s, 'CAT-TEST-PROC', 'LEAP', 150, %s)",
        (COATING, MIX),
    )
    conn.commit()
    yield COATING
    clear_test_records(cur)
    conn.commit()
    cur.close()
    conn.close()


@pytest.fixture(scope="module")
def client():
    c = TestClient(main.app, follow_redirects=False)
    response = c.post("/login", data={"username": "dev", "password": "dev"})
    assert response.status_code == 303, "dev login failed - is the dev seed loaded?"
    return c


def page_url(coating_id):
    return f"/coatings/{coating_id}/process"


@needs_database
def test_the_foils_are_seeded():
    conn = get_connection(read_only=True)
    cur = conn.cursor()
    cur.execute("SELECT foil_id, thickness_um FROM tbl_foils WHERE active ORDER BY 1")
    foils = {row[0]: float(row[1]) for row in cur.fetchall()}
    cur.close()
    conn.close()
    assert foils == {"AL-12": 12, "AL-15": 15, "CU-10": 10, "CU-12": 12, "CU-8": 8}


@needs_database
def test_page_lists_the_foils_and_needs_login(client, coating):
    anonymous = TestClient(main.app, follow_redirects=False)
    assert anonymous.get(page_url(coating)).status_code in (302, 303, 307)
    response = client.get(page_url(coating))
    assert response.status_code == 200
    assert "Aluminium 15 µm" in response.text
    assert "Copper 8 µm" in response.text


@needs_database
def test_unknown_or_non_coating_ids_are_not_found(client):
    assert client.get(page_url("CAT-NO-SUCH-C001")).status_code == 404
    assert client.get("/coatings/CAT-NMC-001/process").status_code == 404


@needs_database
def test_foil_and_calendering_give_density_and_porosity(client, coating):
    response = client.post(f"/coatings/{coating}/foil", data={"foil_id": "AL-15"})
    assert response.status_code == 303
    response = client.post(
        f"/coatings/{coating}/calendering",
        data={
            "gap_um": "55",
            "thickness_before_um": "80",
            "thickness_after_um": "65",
            "performed_by": "Tester",
        },
    )
    assert response.status_code == 303

    page = build_process(coating)
    assert page["needs"] == []
    assert page["theoretical_density"] == pytest.approx(4.40, abs=0.01)
    calendering_pass = page["passes"][0]
    assert calendering_pass["pass_no"] == 1
    assert calendering_pass["compression"] == pytest.approx(80 / 65)
    assert calendering_pass["after_density"] == pytest.approx(3.0)
    assert calendering_pass["after_porosity"] == pytest.approx(31.8, abs=0.2)
    assert calendering_pass["before_density"] == pytest.approx(150 / 65, abs=0.01)
    assert calendering_pass["before_porosity"] > calendering_pass["after_porosity"]
    assert page["next_pass"] == 2


@needs_database
def test_missing_inputs_are_listed_not_guessed(client, coating):
    client.post(
        f"/coatings/{coating}/calendering",
        data={"thickness_before_um": "80", "thickness_after_um": "65"},
    )
    page = build_process(coating)  # no foil chosen yet
    assert page["passes"][0]["after_density"] is None
    assert page["passes"][0]["after_porosity"] is None
    assert "the foil" in page["needs"]


@needs_database
def test_a_missing_true_density_is_named(client, coating):
    conn = get_connection()
    cur = conn.cursor()
    cur.execute(
        "UPDATE tbl_materials SET true_density_g_cm3 = NULL "
        "WHERE material_id = 'CAT-TEST-CB'"
    )
    conn.commit()
    cur.close()
    conn.close()
    page = build_process(coating)
    assert "the true density of CAT-TEST-CB" in page["needs"]
    assert page["theoretical_density"] is None


@needs_database
def test_unknown_foil_is_rejected(client, coating):
    response = client.post(f"/coatings/{coating}/foil", data={"foil_id": "AL-99"})
    assert response.status_code == 200
    assert "Choose a foil" in response.text
    assert build_process(coating)["coating"]["foil_id"] is None


@needs_database
def test_pass_numbers_count_up_and_cannot_repeat(client, coating):
    for _ in range(2):
        client.post(f"/coatings/{coating}/calendering", data={"gap_um": "60"})
    assert [p["pass_no"] for p in build_process(coating)["passes"]] == [1, 2]
    response = client.post(
        f"/coatings/{coating}/calendering", data={"pass_no": "2", "gap_um": "50"}
    )
    assert response.status_code == 200
    assert "already exists" in response.text


@needs_database
def test_add_and_delete_drying(client, coating):
    response = client.post(
        f"/coatings/{coating}/drying",
        data={
            "method": "floating_oven",
            "web_speed_m_min": "0.5",
            "zone_temps_c": "80, 100",
        },
    )
    assert response.status_code == 303
    record = build_process(coating)["dryings"][0]
    assert record["method_label"] == "Floating oven"
    assert record["zone_temps_c"] == "80, 100"
    response = client.post(f"/process/drying/{record['drying_id']}/delete")
    assert response.status_code == 303
    assert build_process(coating)["dryings"] == []


@needs_database
def test_deleting_the_coating_removes_its_process_records(client, coating):
    client.post(f"/coatings/{coating}/drying", data={"method": "hot_plate"})
    client.post(f"/coatings/{coating}/calendering", data={"gap_um": "60"})
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("DELETE FROM tbl_coating WHERE coating_id = %s", (coating,))
    cur.execute("SELECT COUNT(*) FROM tbl_drying WHERE coating_id = %s", (coating,))
    assert cur.fetchone()[0] == 0
    cur.execute(
        "SELECT COUNT(*) FROM tbl_calendering WHERE coating_id = %s", (coating,)
    )
    assert cur.fetchone()[0] == 0
    conn.commit()
    cur.close()
    conn.close()


@needs_database
def test_unknown_delete_kind_is_not_found(client):
    assert client.post("/process/nothing/1/delete").status_code == 404
    assert client.post("/process/drying/99999999/delete").status_code == 404


def test_new_sql_is_plain_ascii():
    """Docker databases can use SQL_ASCII, which cannot return non-ASCII text, so
    the foil, drying and calendering SQL keeps to ASCII (names are built in code).
    """
    text = (ROOT / "migrations" / "005_drying_calendering.sql").read_text()
    assert text.isascii()
    assert "label" not in text


# --- The combined process dataset ----------------------------------------------------


def test_role_percentages_leave_out_the_solvent():
    from services.process_dataset import role_percentages

    result = role_percentages(INGREDIENTS)
    assert result["active_pct"] == 95.0
    assert result["conductive_pct"] == 2.5
    assert result["binder_pct"] == 2.5


def test_role_percentages_without_solids_are_none():
    from services.process_dataset import role_percentages

    assert role_percentages([]) == {
        "active_pct": None,
        "conductive_pct": None,
        "binder_pct": None,
    }


def test_csv_leaves_unrecorded_values_blank():
    from services.process_dataset import COLUMNS, to_csv

    row = dict.fromkeys(COLUMNS)
    row["coating_id"] = "X-C001"
    row["porosity_pct"] = 31.8
    lines = to_csv([row]).strip().splitlines()
    assert lines[0].split(",") == list(COLUMNS)
    values = lines[1].split(",")
    assert values[0] == "X-C001"
    assert values[COLUMNS.index("porosity_pct")] == "31.8"
    assert values[COLUMNS.index("project")] == ""


@needs_database
def test_dataset_row_joins_mixing_drying_and_calendering(client, coating):
    from services.process_dataset import build_dataset

    client.post(f"/coatings/{coating}/foil", data={"foil_id": "AL-15"})
    client.post(
        f"/coatings/{coating}/drying",
        data={"method": "hot_plate", "setpoint_c": "80", "duration_min": "45"},
    )
    client.post(
        f"/coatings/{coating}/calendering",
        data={"gap_um": "55", "thickness_before_um": "80", "thickness_after_um": "65"},
    )
    row = next(r for r in build_dataset(None) if r["coating_id"] == coating)
    assert row["mixing_id"] == MIX
    assert row["active_pct"] == 95.0
    assert row["drying_method"] == "hot_plate"
    assert row["drying_setpoint_c"] == 80
    assert row["calender_gap_um"] == 55
    assert row["density_g_cm3"] == pytest.approx(3.0)
    assert row["porosity_pct"] == pytest.approx(31.8, abs=0.1)
    assert row["compression_ratio"] == pytest.approx(80 / 65, abs=0.001)
    # the test mix has no recorded energy, so the row is not complete
    assert row["complete"] is False


@needs_database
def test_dataset_respects_project_scope(client, coating):
    from services.process_dataset import build_dataset

    assert coating in [r["coating_id"] for r in build_dataset(["LEAP"])]
    assert coating not in [r["coating_id"] for r in build_dataset(["FAST"])]
    assert build_dataset([]) == []


@needs_database
def test_process_pages_and_csv_download(client, coating):
    page = client.get("/process")
    assert page.status_code == 200
    assert coating in page.text
    csv_response = client.get("/process/dataset.csv")
    assert csv_response.status_code == 200
    assert csv_response.headers["content-type"].startswith("text/csv")
    assert csv_response.text.startswith("coating_id,project")
    assert coating in csv_response.text
    # an unknown project filter is ignored rather than trusted
    assert client.get("/process?project=NoSuch").status_code == 200
    anonymous = TestClient(main.app, follow_redirects=False)
    assert anonymous.get("/process/dataset.csv").status_code in (302, 303, 307)


@needs_database
def test_coating_page_shows_the_route_in_order(client, coating):
    text = client.get(page_url(coating)).text
    assert text.index("1 · SLURRY MIX") < text.index("2 · DRYING")
    assert text.index("2 · DRYING") < text.index("3 · CALENDERING")


@needs_database
def test_process_page_has_the_guide_the_chart_data_and_the_script(client, coating):
    text = client.get("/process").text
    assert "How it fits together" in text
    assert "Download training dataset" in text
    assert text.index("1 · SLURRY MIX") < text.index("TRAINING SET")
    assert 'id="pdData"' in text
    assert "/static/js/process.js" in text
    assert coating in text  # in the table and in the chart data
    assert client.get("/static/js/process.js").status_code == 200


@needs_database
def test_model_routes_answer_in_words_when_there_is_too_little_data(client, coating):
    response = client.get("/api/process/model?target=porosity_pct")
    assert response.status_code == 422
    assert "at least" in response.json()["error"]
    assert client.get("/api/process/model?target=nonsense").status_code == 422
    assert (
        client.post("/api/process/predict", json={"target": "porosity_pct"}).status_code
        == 422
    )
    assert "Model" in client.get("/process").text


@needs_database
def test_the_model_tab_is_on_the_process_page(client, coating):
    text = client.get("/process").text
    assert 'data-view="model"' in text
    assert 'id="pmTrain"' in text


# --- Detail page -------------------------------------------------------------------


@needs_database
def test_card_has_one_details_button_and_no_process_link(client, coating):
    text = client.get(f"/card/{coating}").text
    assert f'href="/coatings/{coating}/details"' in text
    assert "Drying, calendering &amp; porosity" not in text


@needs_database
def test_details_overview_shows_the_tabs_and_coating(client, coating):
    anonymous = TestClient(main.app, follow_redirects=False)
    assert anonymous.get(f"/coatings/{coating}/details").status_code in (302, 303, 307)
    text = client.get(f"/coatings/{coating}/details").text
    labels = ["Overview", "Coating process", "Drying &amp; calendering", "SEM"]
    labels += ["AMBIC", "Scantech", "Electrode properties", "QC &amp; release"]
    positions = [text.index(f">{label}</a>") for label in labels]
    assert positions == sorted(positions)
    assert f'href="/coatings/{coating}/process"' in text
    assert "Key parameters" in text
    assert "150.0" in text  # coat weight


@needs_database
def test_details_planned_tabs_list_their_fields(client, coating):
    text = client.get(f"/coatings/{coating}/details?tab=ambic").text
    assert "export format still has to be confirmed" in text
    assert 'aria-current="page">AMBIC' in text
    text = client.get(f"/coatings/{coating}/details?tab=properties").text
    assert "peel strength" in text


@needs_database
def test_details_drying_tab_is_the_process_page(client, coating):
    response = client.get(f"/coatings/{coating}/details?tab=drying")
    assert response.status_code == 303
    assert response.headers["location"] == f"/coatings/{coating}/process"
    text = client.get(page_url(coating)).text
    assert 'aria-current="page">Drying &amp; calendering' in text


@needs_database
def test_details_unknown_tab_or_coating(client, coating):
    text = client.get(f"/coatings/{coating}/details?tab=nonsense").text
    assert "Key parameters" in text
    assert client.get("/coatings/CAT-NO-SUCH-C001/details").status_code == 404
    assert client.get("/coatings/CAT-NMC-001/details").status_code == 404
