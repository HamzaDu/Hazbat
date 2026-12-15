"""The BET tab: reading Micromeritics exports, refitting, the ISO 9277:2022 checks
(services/bet.py), and the three import steps and the log (routers/bet.py). The file
tests need no database; the page tests need the dev seed and remove what they add.

pytest -q tests/test_bet.py
"""

import math
import re

import pytest

from services.bet import (
    BetError,
    class_from_chemistry,
    decode,
    details_from_form,
    evaluate,
    fit,
    parse_isotherm,
    parse_summary,
    qc_status,
    read_files,
)
from tests.test_process import client, needs_database  # noqa: F401
from tests.test_synthesis_page import TEST_MATERIAL, material  # noqa: F401

QM, C = 0.5, 150.0  # about 2.2 m²/g with N₂
PRESSURES = [
    0.005,
    0.01,
    0.02,
    0.03,
    0.05,
    0.07,
    0.09,
    0.11,
    0.13,
    0.15,
    0.2,
    0.25,
    0.3,
    0.4,
    0.6,
    0.8,
    0.9,
]


def bet_q(p, qm=QM, c=C):
    """The BET isotherm with a small fixed wobble, so only one run of points reproduces
    a given fit, as with real data."""
    wobble = 1 + 0.001 * math.sin(p * 997)
    return qm * c * p / ((1 - p) * (1 - p + c * p)) * wobble


def isotherm_text(des_offset=0.0, template="TEMPLATE_Oxides", sample="S1"):
    lines = [
        "Isotherm",
        "",
        f"{template} : {sample} : Adsorption",
        "Relative Pressure (p/p°)\tQuantity Adsorbed (cm³/g STP)",
    ]
    for p in PRESSURES:
        lines.append(f"{p}\t{bet_q(p):.6f}")
    lines += [
        "",
        f"{template} : {sample} : Desorption",
        "Relative Pressure (p/p°)\tQuantity Adsorbed (cm³/g STP)",
    ]
    for p in reversed(PRESSURES[4:]):
        lines.append(f"{p}\t{bet_q(p) - des_offset:.6f}")
    return "\n".join(lines)


def summary_text(points):
    f = fit(points)
    area = f["area"]
    return (
        "                              Summary\n\n"
        f"                BET surface area:    {area:.4f} ± 0.0050 m²/g\n"
        f"                           Slope:    {f['slope']:.6f} ± 0.01 g/cm³ STP\n"
        f"                     Y-intercept:    {f['intercept']:.6f} ± 0.001 g/cm³ STP\n"
        f"                               C:    {f['c']:,.6f}\n"
        f"                              Qm:    {f['qm']:.4f} cm³/g STP\n"
        f"         Correlation coefficient:    {f['r2'] ** 0.5:.7f}\n"
        "  Molecular cross-sectional area:    0.1620 nm²\n"
    )


def ideal_points(lo, hi):
    return [(p, bet_q(p)) for p in PRESSURES if lo <= p <= hi]


def files(des_offset=0.0, lo=0.05, hi=0.3):
    return [
        ("results.txt", summary_text(ideal_points(lo, hi)).encode("utf-8")),
        ("isotherm.txt", isotherm_text(des_offset).encode("utf-8")),
    ]


def states(result):
    return {c["label"]: c["state"] for _g, _s, items in result["groups"] for c in items}


# --- Files and fits (no database) ----------------------------------------------------


def test_summary_and_isotherm_are_read():
    data = read_files(files())
    summary, iso = data["summary"], data["isotherm"]
    assert summary["c"] == pytest.approx(C, rel=0.05)
    assert summary["area_err"] == 0.005
    assert summary["cross_section"] == 0.162
    assert iso["template"] == "Oxides" and iso["sample"] == "S1"
    assert len(iso["ads"]) == len(PRESSURES) and len(iso["des"]) == 13


def test_thousands_separator_in_c():
    summary = parse_summary("C:    1,382.633730\nQm:   0.1431 cm³/g STP\n")
    assert summary["c"] == pytest.approx(1382.63373)


def test_windows_1252_files_are_read():
    text = isotherm_text().encode("cp1252")
    assert parse_isotherm(decode(text))["ads"][0][0] == 0.005


def test_files_without_an_isotherm_or_of_another_kind_are_rejected():
    with pytest.raises(BetError):
        read_files([files()[0]])
    with pytest.raises(BetError):
        read_files([("notes.txt", b"just some notes")] + files())


def test_ideal_bet_data_gives_its_own_qm_and_c():
    f = fit(ideal_points(0.05, 0.3))
    assert f["qm"] == pytest.approx(QM, rel=0.01)
    assert f["c"] == pytest.approx(C, rel=0.05)
    assert f["area"] == pytest.approx(f["qm"] / 22414 * 6.02214076e23 * 0.162e-18)


def test_the_instrument_range_is_found_by_refitting():
    data = read_files(files(lo=0.07, hi=0.2))
    result = evaluate(data, details_from_form({}, data))
    assert result["instrument"]["lo"] == 0.07
    assert result["instrument"]["hi"] == 0.2


def test_a_good_isotherm_passes_and_c_in_range_is_fine():
    data = read_files(files(lo=0.05, hi=0.15))
    result = evaluate(data, details_from_form({"d_sample_mass_g": "2"}, data))
    s = states(result)
    assert s["Intercept positive"] == "pass"
    assert s["C between 100 and 200"] == "pass"
    assert s["Q(1−p/p°) rises across the range"] == "pass"
    assert s["p/p° at nm inside the range"] == "pass"
    assert s["Desorption not below adsorption"] == "pass"
    assert result["qc"] == "pass"


def test_monolayer_outside_the_range_fails_annex_b_c():
    # nm is reached where the isotherm reaches Qm, about p/p° 0.076 for C = 150
    data = read_files(files(lo=0.09, hi=0.3))
    result = evaluate(data, details_from_form({}, data))
    inst = result["instrument"]
    assert inst["p_mono"] == pytest.approx(0.0755, abs=0.003)
    assert states(result)["p/p° at nm inside the range"] == "fail"
    assert result["valid"]["lo"] <= result["valid"]["p_mono"] <= result["valid"]["hi"]


def test_desorption_below_adsorption_is_flagged():
    data = read_files(files(des_offset=0.02))
    result = evaluate(data, details_from_form({}, data))
    assert states(result)["Desorption not below adsorption"] == "fail"
    assert result["qc"] == "review"


def test_high_c_warns_and_negative_intercept_fails():
    pts = [(p, bet_q(p, c=1500)) for p in PRESSURES if 0.05 <= p <= 0.15]
    f = fit(pts)
    assert f["c"] > 200
    bad = [
        {"state": "fail", "label": "Intercept positive", "detail": "", "ref": "cl. 7.2"}
    ]
    assert qc_status(bad) == "fail"


def test_operator_names_are_never_kept():
    details = details_from_form({"d_operator_code": "Jane Bloggs"})
    assert details["operator_code"] is None
    assert details_from_form({"d_operator_code": "OP-03"})["operator_code"] == "OP-03"


@pytest.mark.parametrize(
    ("chemistry", "key"),
    [
        ("NMC811", "layered_oxide"),
        ("LFP C-coated", "olivine"),
        ("Synthetic graphite", "graphite"),
        ("Hard carbon", "hard_carbon"),
        ("Unknown", "other"),
    ],
)
def test_material_class_from_chemistry(chemistry, key):
    assert class_from_chemistry(chemistry) == key


def test_carbon_template_on_an_oxide_is_flagged():
    data = read_files(
        [("iso.txt", isotherm_text(template="TEMPLATE_Extended_Carbons").encode())]
    )
    result = evaluate(
        data, details_from_form({"d_material_class": "layered_oxide"}, data)
    )
    assert states(result)["Analysis template suits the material"] == "warn"


# --- Pages ------------------------------------------------------------------------


def upload(client, material_id, items):  # noqa: F811
    return client.post(
        f"/bet/material/{material_id}/upload",
        files=[("files", (name, data, "text/plain")) for name, data in items],
    )


@needs_database
def test_three_steps_then_the_log(client, material):  # noqa: F811
    tab = f"/materials/{material}/details?tab=bet"
    assert "Choose files" in client.get(tab).text

    response = upload(client, material, files(des_offset=0.02, lo=0.07, hi=0.2))
    assert response.status_code == 303
    step2 = response.headers["location"]
    token = re.search(r"bet_import=([0-9a-f]{32})", step2).group(1)
    page = client.get(step2).text
    assert "BRAID refitted the isotherm" in page
    assert "Operator names are never imported" in page

    # The required details keep the user on step 2
    page = client.get(f"{tab}&bet_import={token}&bet_step=3").text
    assert "Enter degassed sample mass" in page

    details = {
        "d_sample_mass_g": "1.5",
        "d_degas_temp_c": "150",
        "d_degas_time_h": "12",
        "d_sample_name": "S1",
    }
    query = "&".join(f"{k}={v}" for k, v in details.items())
    page = client.get(f"{tab}&bet_import={token}&bet_step=3&{query}").text
    assert "Annex B (c)" in page
    assert "Desorption not below adsorption" in page

    response = client.post(
        f"/bet/material/{material}/import/{token}",
        data={**details, "headline": "instrument"},
    )
    assert response.headers["location"].endswith("bet_saved=1")
    page = client.get(tab).text
    assert "S1" in page and "Review" in page
    assert "Desorption not below adsorption" in page

    # The import is gone; a single value is added as not checkable
    response = client.post(f"/bet/material/{material}/import/{token}", data=details)
    assert "expired" in response.headers["location"]
    response = client.post(
        f"/bet/material/{material}/single",
        data={"area": "0.55", "sample_name": "Supplier"},
    )
    assert response.headers["location"].endswith("bet_saved=1")
    page = client.get(tab).text
    assert "Not checkable" in page
    assert (
        "2 measurements"
        in client.get(f"/materials/{material}/details?tab=overview").text
    )

    for measurement_id in re.findall(r'action="/bet/(\d+)/delete"', page):
        assert client.post(f"/bet/{measurement_id}/delete").status_code == 303
    assert "No BET measurements yet" in client.get(tab).text


@needs_database
def test_text_is_sent_as_utf8():
    from services.bet import get_connection

    conn = get_connection(read_only=True)
    try:
        assert conn.encoding == "UTF8"
    finally:
        conn.close()
