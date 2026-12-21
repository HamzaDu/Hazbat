"""The BET / Porosity tab: reading a Micromeritics MicroActive workbook
(services/bet.py), and the two import steps and the stored result (routers/bet.py). The
workbook tests need no database; the page tests need the dev seed and remove what they
add.

The test workbooks are built here with the same layout as a MicroActive export: the
analysis header on every sheet, then the report title and its table.

pytest -q tests/test_bet.py
"""

import io
import json
import re

import pytest
from openpyxl import Workbook

from services.bet import (
    BetError,
    chosen_range,
    open_workbook,
    pore_range,
    read_workbook,
)
from tests.test_process import client, needs_database  # noqa: F401
from tests.test_synthesis_page import material  # noqa: F401

OPERATOR = "QX,ZW"
FILE_PATH = r"S:\Lab\Someone\BET\TEMPLATE_Oxides.SMP"
ADS = [
    (0.005, 0.0043),
    (0.01, 0.0050),
    (0.05, 0.0065),
    (0.07, 0.0068),
    (0.09, 0.0070),
    (0.11, 0.0072),
    (0.13, 0.0073),
    (0.15, 0.0074),
    (0.2, 0.0077),
    (0.3, 0.0082),
    (0.6, 0.0100),
    (0.9, 0.0200),
    (0.99, 0.0450),
]
DES = [(0.98, 0.0420), (0.8, 0.0150), (0.5, 0.0090)]
FITTED = ADS[2:8]
WIDTHS = [15.6, 18.0, 22.0, 30.0, 40.0, 50.0, 60.0, 70.0, 80.0, 87.0]
INCREMENTAL = [0.6, 0.0, 0.0, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.0]


def header(ws, title):
    rows = {
        2: ["MicroActive 7.00", "Flex Version 6.03", "Page 1"],
        3: ["3Flex  Serial # 890  Unit 1  Port 3"],
        6: ["Sample:", "S1"],
        7: ["Operator:", OPERATOR],
        9: ["File:", FILE_PATH],
        12: ["Started:", "27/05/2026 17:47:16", "Analysis adsorptive:", "N2"],
        13: ["Completed:", "27/05/2026 23:58:00", "Analysis bath temp.:", "77.300 K"],
        15: ["Sample mass:", "1.1160 g", "Ambient free space:", "15.5802 cm³ Measured"],
        18: ["Automatic degas:", "No"],
        26: [title],
    }
    for r, values in rows.items():
        for c, value in enumerate(values, start=1):
            ws.cell(r, c, value)


def put(ws, start_row, rows):
    for r, values in enumerate(rows, start=start_row):
        for c, value in enumerate(values, start=1):
            if value is not None:
                ws.cell(r, c, value)


def workbook(dft=True, bet=True, linear=True) -> bytes:
    """A workbook laid out like a MicroActive export."""
    wb = Workbook()
    wb.remove(wb.active)
    ws = wb.create_sheet("Summary")
    header(ws, "Summary Report")
    ws = wb.create_sheet("Isotherm Tabular Report")
    header(ws, "Isotherm Tabular Report")
    put(
        ws,
        28,
        [
            [
                "Relative Pressure (p/p°)",
                "Absolute Pressure (kPa)",
                "Quantity Adsorbed (mmol/g)",
                "Elapsed Time (h:min)",
                "Saturation Pressure (kPa)",
            ],
            [None, None, None, "00:49", 102.0],
        ]
        + [
            [p, p * 102, q, "01:00", 102.0 + i * 0.1]
            for i, (p, q) in enumerate(ADS + DES)
        ],
    )
    if linear:
        ws = wb.create_sheet("Isotherm Linear Plot")
        header(ws, "Isotherm Linear Plot")
        put(
            ws,
            29,
            [
                ["TEMPLATE : S1 : Adsorption", None, "TEMPLATE : S1 : Desorption"],
                ["Relative Pressure (p/p°)", "Quantity Adsorbed (mmol/g)"] * 2,
            ],
        )
        rows = []
        for i in range(max(len(ADS), len(DES))):
            a = ADS[i] if i < len(ADS) else (None, None)
            d = DES[i] if i < len(DES) else (None, None)
            rows.append([*a, *d])
        put(ws, 31, rows)
    if bet:
        ws = wb.create_sheet("BET Tabular Report")
        header(ws, "BET Report")
        put(
            ws,
            28,
            [
                ["BET surface area:", "0.6228 ± 0.0054 m²/g"],
                ["Slope:", "156.52933 ± 1.34509 g/mmol"],
                ["Y-intercept:", "0.11329 ± 0.14187 g/mmol"],
                ["C:", "1,382.633730 "],
                ["Qm:", "0.00638 mmol/g"],
                ["Correlation coefficient:", "0.9998523 "],
                ["Molecular cross-sectional area:", "0.1620 nm²"],
            ],
        )
        put(
            ws,
            39,
            [
                [
                    "Relative Pressure (p/p°)",
                    "Quantity Adsorbed (mmol/g)",
                    "1/[Q(p°/p - 1)]",
                ]
            ]
            + [[p, q, p / (q * (1 - p))] for p, q in FITTED],
        )
    if dft:
        cumulative, total = [], 0.0
        for v in INCREMENTAL:
            total += v * 1e-4
            cumulative.append(total)
        for name, kind in (
            ("DFT Pore Size Pore Table", "pores"),
            ("DFT P... Isotherm Table", "iso"),
        ):
            ws = wb.create_sheet(name)
            header(ws, "")
            put(
                ws,
                28,
                [
                    ["Porosity Distribution by Density Functional Theory"],
                    ["Model: N2 - Cylindrical Pores - Oxide Surface"],
                    ["Isotherm branch: Adsorption"],
                    ["Method: Non-negative Regularization:  0.00001 "],
                    ["Standard Deviation of Fit: 0.000016 mmol/g"],
                ],
            )
            if kind == "pores":
                put(
                    ws,
                    45,
                    [
                        [
                            "Pore Width (Å)",
                            "Cumulative Pore Volume (cm³/g)",
                            "Incremental Pore Volume (cm³/g)",
                            "Cumulative Pore Area (m²/g)",
                            "Incremental Pore Area (m²/g)",
                        ]
                    ]
                    + [
                        [w, c, v * 1e-4, 0.1 * (i + 1), 0.1]
                        for i, (w, c, v) in enumerate(
                            zip(WIDTHS, cumulative, INCREMENTAL, strict=True)
                        )
                    ],
                )
            else:
                put(
                    ws,
                    37,
                    [
                        [
                            "Relative Pressure\n(p/p°)",
                            "Experimental Quantity Adsorbed (mmol/g)",
                            "Fitted Quantity Adsorbed (mmol/g)",
                            "Absolute Residual (mmol/g)",
                            "Relative Residual",
                        ]
                    ]
                    + [[p, q, q * 1.01, -q * 0.01, -0.01] for p, q in ADS[:10]],
                )
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


# --- Reading the workbook ---------------------------------------------------------


def test_reads_bet_values_and_header():
    d = read_workbook("D93A.xlsx", workbook())
    assert d["bet_area_m2g"] == 0.6228 and d["bet_area_err"] == 0.0054
    assert d["bet_slope"] == 156.52933 and d["bet_intercept"] == 0.11329
    assert d["bet_c"] == pytest.approx(1382.63373)
    assert d["bet_qm"] == 0.00638 and d["q_unit"] == "mmol/g"
    assert d["bet_r"] == 0.9998523 and d["cross_section_nm2"] == 0.162
    assert (d["bet_fit_lo"], d["bet_fit_hi"], d["bet_fit_points"]) == (0.05, 0.15, 6)
    assert d["sample_name"] == "S1" and d["analysed_at"].year == 2026
    assert d["software"] == "MicroActive 7.00" and d["instrument"] == "3Flex"
    assert d["adsorptive"] == "N2" and d["bath_temp_k"] == 77.3
    assert d["sample_mass_g"] == 1.116
    assert d["p0_kpa"] == pytest.approx(102.7)


def test_reads_both_isotherm_branches_from_the_linear_plot():
    d = read_workbook("w.xlsx", workbook())
    assert d["ads"] == ADS and d["des"] == DES


def test_falls_back_to_the_tabular_isotherm():
    d = read_workbook("w.xlsx", workbook(linear=False))
    assert d["ads"] == ADS and d["des"] == DES


def test_reads_dft_tables_and_porosity_range():
    d = read_workbook("w.xlsx", workbook())
    assert d["dft_model"] == "N2 - Cylindrical Pores - Oxide Surface"
    assert d["dft_branch"] == "Adsorption"
    assert d["dft_lambda"] == 1e-5 and d["dft_fit_sd"] == 1.6e-5
    assert d["pore_width_a"] == WIDTHS and len(d["dft_p"]) == 10
    assert d["pore_volume_cm3g"] == pytest.approx(1.2e-4)
    # Above 20 Å the volume is spread evenly over 30-80 Å
    assert (d["pore_d10_a"], d["pore_d50_a"], d["pore_d90_a"]) == (30.0, 50.0, 80.0)
    assert (d["pore_min_a"], d["pore_max_a"]) == (15.6, 80.0)
    assert chosen_range(d, "d10_d90") == (30.0, 80.0)
    assert chosen_range(d, "min_max") == (15.6, 80.0)


def test_operator_and_file_path_are_never_read():
    d = read_workbook("w.xlsx", workbook())
    dumped = json.dumps(d, default=str)
    assert OPERATOR not in dumped and "Someone" not in dumped


def test_workbook_without_dft_has_no_porosity():
    d = read_workbook("w.xlsx", workbook(dft=False))
    assert d["bet_area_m2g"] == 0.6228
    assert d["pore_width_a"] is None and d["pore_d10_a"] is None


def test_pore_range_with_only_micropores():
    out = pore_range([15.6, 18.0], [1e-4, 1e-4], [1e-4, 0.0])
    assert out["pore_d10_a"] is None
    assert (out["pore_min_a"], out["pore_max_a"]) == (15.6, 15.6)


def test_reads_old_excel_files_through_xlrd(monkeypatch):
    import xlrd

    class Sheet:
        name = "BET Tabular Report"
        nrows = 1

        def row_values(self, r):
            return ["BET Report"]

    class Book:
        nsheets = 1

        def sheet_by_index(self, i):
            return Sheet()

        def release_resources(self):
            pass

    monkeypatch.setattr(xlrd, "open_workbook", lambda **kw: Book())
    sheets = open_workbook("w.xls", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 8)
    assert sheets == [("BET Tabular Report", [["BET Report"]])]


@pytest.mark.parametrize(
    "data, message",
    [
        (b"Sample,Area\nS1,0.6\n", "not an Excel workbook"),
        (b"PK\x03\x04broken", "could not be read"),
    ],
)
def test_rejects_files_that_are_not_workbooks(data, message):
    with pytest.raises(BetError, match=message):
        read_workbook("w.csv", data)


def test_rejects_a_workbook_without_the_bet_report():
    with pytest.raises(BetError, match="No BET tabular report"):
        read_workbook("w.xlsx", workbook(bet=False))


# --- Pages ------------------------------------------------------------------------


def upload(client, material_id, data=None):  # noqa: F811
    return client.post(
        f"/bet/material/{material_id}/upload",
        files={"file": ("D93A.xlsx", data or workbook(), "application/vnd.ms-excel")},
    )


@needs_database
def test_import_store_replace_and_delete(client, material):  # noqa: F811
    tab = f"/materials/{material}/details?tab=bet"
    assert "Choose workbook" in client.get(tab).text

    response = upload(client, material)
    assert response.status_code == 303
    step2 = response.headers["location"]
    token = re.search(r"bet_import=([0-9a-f]{32})", step2).group(1)
    page = client.get(step2).text
    assert "Check &amp; submit" in page and "0.6228" in page
    assert "30–80" in page and "never imported" in page
    assert OPERATOR not in page

    response = client.post(
        f"/bet/material/{material}/import/{token}", data={"pore_method": "d10_d90"}
    )
    assert response.headers["location"].endswith("bet_saved=1")
    page = client.get(tab).text
    assert "Stored" in page and "Replace workbook" in page and "30–80" in page
    overview = client.get(f"/materials/{material}/details?tab=overview").text
    assert "0.623 m²/g · 30–80 Å" in overview

    # The stored range can switch to min–max
    client.post(f"/bet/material/{material}/method", data={"pore_method": "min_max"})
    assert "16–80" in client.get(tab).text

    # The token is used up; a new import replaces the result (one per material)
    response = client.post(f"/bet/material/{material}/import/{token}")
    assert "expired" in response.headers["location"]
    token = re.search(
        r"bet_import=([0-9a-f]{32})",
        upload(client, material, workbook(dft=False)).headers["location"],
    ).group(1)
    assert "Replaces the stored result" in client.get(f"{tab}&bet_import={token}").text
    client.post(f"/bet/material/{material}/import/{token}")
    page = client.get(tab).text
    assert "No DFT pore table" in page

    from services.bet import get_connection

    conn = get_connection(read_only=True)
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT count(*), max(pore_method) FROM tbl_bet_porosity "
            "WHERE material_id = %s",
            (material,),
        )
        assert cur.fetchone() == (1, None)
    finally:
        conn.close()

    assert client.post(f"/bet/material/{material}/delete").status_code == 303
    assert "Choose workbook" in client.get(tab).text


@needs_database
def test_bad_workbook_shows_an_error(client, material):  # noqa: F811
    response = upload(client, material, b"not a workbook")
    assert "bet_error" in response.headers["location"]
    page = client.get(response.headers["location"]).text
    assert "not an Excel workbook" in page


@needs_database
def test_stored_values_round_trip(client, material):  # noqa: F811
    from services.bet import get_result, save_result

    data = read_workbook("w.xlsx", workbook())
    save_result(material, data, "d10_d90")
    try:
        stored = get_result(material)
        assert stored["bet_area_m2g"] == 0.6228 and stored["bet_c"] == pytest.approx(
            1382.63373
        )
        assert stored["ads"] == ADS and stored["des"] == DES
        assert stored["pore_width_a"] == WIDTHS
        assert (stored["pore_lo_a"], stored["pore_hi_a"]) == (30.0, 80.0)
        assert stored["dft_model"].startswith("N2")
    finally:
        client.post(f"/bet/material/{material}/delete")


@needs_database
def test_text_is_sent_as_utf8():
    from services.bet import get_connection

    conn = get_connection(read_only=True)
    try:
        assert conn.encoding == "UTF8"
    finally:
        conn.close()
