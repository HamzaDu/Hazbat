"""The PSD tab: reading Mastersizer exports, matching columns, variability and QC
(services/psd.py), and the three import steps and the log (routers/psd.py). The file
tests need no database; the page tests need the dev seed and remove what they add.

pytest -q tests/test_psd.py
"""

import re
from io import BytesIO

import pytest
from openpyxl import Workbook

from services.psd import (
    PsdError,
    auto_match,
    build_samples,
    cell_text,
    display_name,
    qc_status,
    read_workbook,
)
from tests.test_process import client, needs_database  # noqa: F401
from tests.test_synthesis_page import TEST_MATERIAL, material  # noqa: F401

SIZES = [round(0.5 * 1.15**i, 4) for i in range(40)]
HEADERS = (
    [
        "Record Number",
        "Sample Name",
        "Operator Name",
        "Measurement Date",
        "Measurement Time",
        "Dispersant Name",
        "Laser Obscuration",
        "D [4,3]",
        "Mode",
        "Mode Count",
        "GSD [3]",
        "Span (90,10)",
        "Dx (10)",
        "Dx (50)",
        "Dx (90)",
        "Particle Notes",
        "Raw Sample Data",
        "",
    ]
    + SIZES
    + SIZES
)


def frequency(peak):
    values = []
    for i in range(len(SIZES)):
        values.append(max(0.0, 10 - abs(i - peak) * 2.5))
    return values


def row(number, name, d50, modes=1, peak=12):
    freq = frequency(peak)
    cumulative = []
    total = 0
    for value in freq:
        total += value
        cumulative.append(total)
    return (
        [
            number,
            name,
            "Jane Bloggs",
            "19/11/2026",
            "14:43:33",
            "Water",
            8.79,
            4.32,
            3.68,
            modes,
            1.704,
            1.41,
            d50 * 0.5,
            d50,
            d50 * 1.9,
            "Supplier sheet",
            0,
            0,
        ]
        + freq
        + cumulative
    )


def xlsx(rows, headers=HEADERS) -> bytes:
    book = Workbook()
    sheet = book.active
    sheet.append(headers)
    for r in rows:
        sheet.append(r)
    out = BytesIO()
    book.save(out)
    return out.getvalue()


RUNS_FILE = [
    row(6, "D93A", 3.62, modes=2),
    row(7, "D93A", 3.66, modes=2),
    row(8, "D93A", 3.65, modes=2),
    row(9, "Average of 'D93A'", 3.64, modes=2),
]


# --- Files (no database) ------------------------------------------------------------


def test_columns_are_matched_by_name_and_the_operator_is_never_read():
    sheet = read_workbook(xlsx(RUNS_FILE))
    mapping = auto_match(sheet)
    headers = sheet["headers"]
    assert headers[mapping["d50_um"]] == "Dx (50)"
    assert headers[mapping["gsd"]] == "GSD [3]"
    assert headers[mapping["mode_count"]] == "Mode Count"
    assert mapping["particle_ri"] is None
    samples = build_samples(sheet, mapping)
    assert "Operator Name" not in samples[0]["extra"]
    assert "Jane Bloggs" not in str(samples)
    assert samples[0]["extra"]["Particle Notes"] == "Supplier sheet"


def test_size_bins_are_found_by_position():
    sheet = read_workbook(xlsx(RUNS_FILE))
    assert sheet["sizes"] == SIZES
    assert len(sheet["frequency_cols"]) == len(SIZES)
    assert sheet["cumulative_cols"][0] == sheet["frequency_cols"][-1] + 1


def test_cumulative_is_worked_out_when_the_file_has_none():
    headers = HEADERS[: -len(SIZES)]
    rows = [r[: -len(SIZES)] for r in RUNS_FILE]
    sheet = read_workbook(xlsx(rows, headers))
    assert sheet["cumulative_cols"] is None
    sample = build_samples(sheet, auto_match(sheet))[0]
    assert sample["cumulative_pct"][-1] == pytest.approx(sum(sample["frequency_pct"]))


def test_runs_are_grouped_under_their_average_with_cv():
    sheet = read_workbook(xlsx(RUNS_FILE))
    samples = build_samples(sheet, auto_match(sheet))
    assert len(samples) == 1
    sample = samples[0]
    assert display_name(sample["sample_name"]) == "D93A (avg)"
    assert [r["record_number"] for r in sample["runs"]] == [6, 7, 8]
    check = sample["variability"]
    assert check["runs"] == 3
    d50 = check["rows"][1]
    assert d50["field"] == "D50"
    assert d50["iso13320"] == 6 and d50["usp429"] == 20  # doubled below 10 µm
    assert check["iso13320"] and check["usp429"]
    assert sample["measured_at"].strftime("%Y-%m-%d %H:%M") == "2026-11-19 14:43"


def test_wide_spread_fails_iso_but_not_usp():
    rows = [
        row(1, "S", 3.0),
        row(2, "S", 3.3),
        row(3, "S", 2.7),
        row(4, "Average of 'S'", 3.0),
    ]
    sheet = read_workbook(xlsx(rows))
    check = build_samples(sheet, auto_match(sheet))[0]["variability"]
    assert not check["iso13320"]
    assert check["usp429"]


def test_records_without_an_average_are_samples_without_runs():
    sheet = read_workbook(xlsx([row(1, "A", 3.0), row(2, "B", 4.0)]))
    samples = build_samples(sheet, auto_match(sheet))
    assert [s["sample_name"] for s in samples] == ["A", "B"]
    assert all(s["variability"] is None for s in samples)


def test_non_breaking_spaces_become_spaces():
    assert cell_text("Hydro\xa0EV ") == "Hydro EV"


@needs_database
def test_text_is_sent_as_utf8():
    from services.psd import get_connection

    conn = get_connection(read_only=True)
    try:
        assert conn.encoding == "UTF8"
        cur = conn.cursor()
        cur.execute("SELECT %s", ("Hydro\xa0EV µm",))
        assert cur.fetchone()[0] == "Hydro\xa0EV µm"
    finally:
        conn.close()


@pytest.mark.parametrize(
    ("modes", "status"),
    [(1, "pass"), (2, "bimodal"), (3, "multimodal"), (None, "none")],
)
def test_qc_comes_from_the_mode_count(modes, status):
    assert qc_status(modes) == status


def test_other_files_are_rejected():
    with pytest.raises(PsdError):
        read_workbook(b"Record Number,Sample Name\n1,x\n")
    with pytest.raises(PsdError):
        read_workbook(b"PK\x03\x04 broken")
    with pytest.raises(PsdError):
        read_workbook(xlsx([["1", "x"]], ["Record Number", "Sample Name"]))


# --- Pages ------------------------------------------------------------------------


def upload(client, material_id, data, name="psd.xlsx"):  # noqa: F811
    return client.post(
        f"/psd/material/{material_id}/upload",
        files={"file": (name, data, "application/octet-stream")},
    )


@needs_database
def test_three_steps_then_the_log(client, material):  # noqa: F811
    tab = f"/materials/{material}/details?tab=psd"
    assert "Choose .xlsx" in client.get(tab).text

    response = upload(client, material, xlsx(RUNS_FILE))
    assert response.status_code == 303
    step2 = response.headers["location"]
    token = re.search(r"psd_import=([0-9a-f]{32})", step2).group(1)
    page = client.get(step2).text
    assert "Check these 6 key values" in page
    assert "Operator name is never imported" in page

    page = client.get(f"{tab}&psd_import={token}&psd_step=3").text
    assert "Variability check · ISO 13320" in page
    assert "3 runs" in page

    # Both checks are needed
    response = client.post(
        f"/psd/material/{material}/import/{token}", data={"iso13320": "on"}
    )
    assert "psd_error=" in response.headers["location"]

    response = client.post(
        f"/psd/material/{material}/import/{token}",
        data={"iso13320": "on", "usp429": "on"},
    )
    assert response.headers["location"].endswith("psd_saved=1")
    page = client.get(tab).text
    assert "D93A (avg)" in page
    assert "Run 3 · rec 8" in page
    assert "Bimodal" in page
    assert "Jane Bloggs" not in page

    # The file is gone after the import; the same file again is a new sample
    response = client.post(
        f"/psd/material/{material}/import/{token}",
        data={"iso13320": "on", "usp429": "on"},
    )
    assert "expired" in response.headers["location"]
    measurement_id = re.search(r'action="/psd/(\d+)/delete"', page).group(1)
    assert client.post(f"/psd/{measurement_id}/delete").status_code == 303
    assert "No PSD samples yet" in client.get(tab).text


@needs_database
def test_only_xlsx_is_accepted(client, material):  # noqa: F811
    response = upload(client, material, b"a,b\n1,2\n", name="psd.csv")
    assert "psd_error=" in response.headers["location"]


@needs_database
def test_another_users_token_is_refused(client, material):  # noqa: F811
    step2 = upload(client, material, xlsx(RUNS_FILE)).headers["location"]
    token = re.search(r"psd_import=([0-9a-f]{32})", step2).group(1)
    page = client.get(
        f"/materials/{TEST_MATERIAL}-X/details?tab=psd&psd_import={token}"
    )
    assert page.status_code == 404
    other = f"/materials/CAT-NMC-001/details?tab=psd&psd_import={token}&psd_step=2"
    assert "That import has expired" in client.get(other).text
