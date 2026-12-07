"""Settings, extra per-cycle values, protocol label and the upload step
(services/cycle_protocol.py, routers/cycling.py). Synthetic data only.

pytest -q tests/test_cycling_protocol.py
"""

import os
import sys
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from psycopg2 import OperationalError

import main

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from core.db import get_admin_connection, get_connection  # noqa: E402
from services import cycle_protocol  # noqa: E402
from services.cycle_protocol import (  # noqa: E402
    PROTOCOLS,
    analyse_upload,
    cycle_extras,
    fill_after_upload,
    half_currents,
    settings_from_modules,
    suggest_protocol,
    technique_from_filename,
)
from services.cycling import group_full_cycles, split_half_cycles  # noqa: E402

# The columns and types of the real sample: no 'cycle number', 'I/mA' or 'mode'
DTYPE = np.dtype(
    [
        ("flags", "u1"),
        ("Ns", "<u2"),
        ("time/s", "<f8"),
        ("dq/mA.h", "<f8"),
        ("(Q-Qo)/mA.h", "<f8"),
        ("control/V/mA", "<f4"),
        ("Ewe/V", "<f4"),
        ("I Range", "<u2"),
        ("Q charge/discharge/mA.h", "<f8"),
        ("half cycle", "<u4"),
    ]
)
POINTS = 50
CAPACITY = 10.0  # mAh
CURRENT = 5.0  # mA


def make_data(n_cycles=2, current_ma=CURRENT):
    """Charge 3.0 -> 4.0 V then discharge 4.0 -> 3.0 V, n_cycles times, with the
    charge counted up and the discharge counted down from 0, as in the sample."""
    pieces = []
    clock = 0.0
    for half in range(2 * n_cycles):
        piece = np.zeros(POINTS, dtype=DTYPE)
        charging = half % 2 == 0
        fraction = np.linspace(0.0, 1.0, POINTS)
        piece["half cycle"] = half
        piece["time/s"] = clock + fraction * 3600
        clock += 3600
        piece["Ewe/V"] = 3.0 + fraction if charging else 4.0 - fraction
        piece["Q charge/discharge/mA.h"] = fraction * CAPACITY * (1 if charging else -1)
        piece["control/V/mA"] = current_ma if charging else -current_ma
        pieces.append(piece)
    return np.concatenate(pieces)


def make_module(comment, material):
    """A settings module with length-prefixed text where the sample has it."""
    blob = bytearray(400)
    blob[cycle_protocol.COMMENT_LENGTH_AT] = len(comment)
    start = cycle_protocol.COMMENT_LENGTH_AT + 1
    blob[start : start + len(comment)] = comment.encode()
    blob[cycle_protocol.MATERIAL_LENGTH_AT] = len(material)
    start = cycle_protocol.MATERIAL_LENGTH_AT + 1
    blob[start : start + len(material)] = material.encode()
    return {"shortname": b"VMP Set   ", "data": bytes(blob)}


class FakeMpr:
    data = make_data()
    modules = [make_module("test comment", "TESTMAT")]

    def __init__(self, path):
        self.path = path


# --- Protocol label ------------------------------------------------------------


@pytest.mark.parametrize(
    "technique, n_cycles, c_rates, expected",
    [
        ("PEIS", 0, [], "eis"),
        ("GEIS", 40, [0.5] * 40, "eis"),
        ("GITT", 30, [0.1] * 30, "gitt"),
        ("GCPL", 3, [0.1, 0.1, 0.1], "formation"),
        ("GCPL", 12, [0.1] * 3 + [0.5] * 3 + [1.0] * 3 + [2.0] * 3, "rate_test"),
        ("GCPL", 300, [0.5] * 300, "long_term"),
        ("GCPL", 20, [0.5] * 20, "other"),
        ("GCPL", 0, [], "other"),
        (None, 100, [None] * 100, "long_term"),
        (None, 2, [None, None], "formation"),
    ],
)
def test_suggest_protocol(technique, n_cycles, c_rates, expected):
    assert suggest_protocol(technique, n_cycles, c_rates) == expected
    assert expected in PROTOCOLS


def test_close_c_rates_count_as_one():
    rates = [0.5, 0.52, 0.48, 0.5]
    assert suggest_protocol("GCPL", 4, rates) == "formation"


# --- Settings ------------------------------------------------------------------


@pytest.mark.parametrize(
    "filename, expected",
    [
        ("cell_a_GCPL_test.mpr", "GCPL"),
        ("run-peis-2.mpr", "PEIS"),
        ("GITT.mpr", "GITT"),
        ("plain.mpr", None),
        ("GCPLX_1.mpr", None),
        (None, None),
    ],
)
def test_technique_from_filename(filename, expected):
    assert technique_from_filename(filename) == expected


def test_settings_read_from_module():
    modules = [make_module("a comment", "NMC")]
    found = settings_from_modules(modules, "a_GCPL_b.mpr")
    assert found == {"comment": "a comment", "material": "NMC", "technique": "GCPL"}


def test_settings_fall_back_to_the_file_name():
    found = settings_from_modules([], "cell_PEIS_1.mpr")
    assert found == {"comment": None, "material": None, "technique": "PEIS"}


def test_settings_ignore_bytes_that_are_not_text():
    blob = bytes([200]) * 400
    modules = [{"shortname": b"VMP Set   ", "data": blob}]
    found = settings_from_modules(modules, "x.mpr")
    assert found["comment"] is None
    assert found["material"] is None


def test_settings_ignore_other_modules():
    modules = [{"shortname": b"VMP data  ", "data": bytes(400)}]
    assert settings_from_modules(modules, "x.mpr")["comment"] is None


# --- Cycles without a 'cycle number' column ---------------------------------------


def test_cycles_come_from_half_cycles():
    data = make_data(n_cycles=3)
    assert "cycle number" not in data.dtype.names
    cycles = group_full_cycles(split_half_cycles(data, max_points=None))
    assert [c["cycle"] for c in cycles] == [1, 2, 3]
    assert all("charge" in c and "discharge" in c for c in cycles)


def test_current_comes_from_the_control_column():
    data = make_data(n_cycles=2, current_ma=CURRENT)
    currents = half_currents(data)
    assert sorted(currents) == [0, 1, 2, 3]
    assert all(value == pytest.approx(CURRENT) for value in currents.values())


def test_no_current_column_gives_no_currents():
    data = make_data()
    names = [n for n in data.dtype.names if n != "control/V/mA"]
    assert half_currents(data[names]) == {}


def test_extras_energy_voltage_and_c_rate():
    data = make_data(n_cycles=2)
    cycles = group_full_cycles(split_half_cycles(data, max_points=None))
    extras = cycle_extras(cycles, half_currents(data))
    assert [e["cycle_no"] for e in extras] == [1, 2]
    first = extras[0]
    # Voltage rises 3 -> 4 V (and falls 4 -> 3 V) over 10 mAh: 35 mWh, mean 3.5 V
    assert first["charge_energy_mwh"] == pytest.approx(35.0, rel=1e-3)
    assert first["discharge_energy_mwh"] == pytest.approx(35.0, rel=1e-3)
    assert first["mean_charge_v"] == pytest.approx(3.5, rel=1e-3)
    assert first["mean_discharge_v"] == pytest.approx(3.5, rel=1e-3)
    # 5 mA on a 10 mAh first cycle is C/2
    assert first["c_rate"] == pytest.approx(0.5)


def test_extras_without_currents_have_no_c_rate():
    data = make_data()
    cycles = group_full_cycles(split_half_cycles(data, max_points=None))
    extras = cycle_extras(cycles, {})
    assert extras[0]["c_rate"] is None
    assert extras[0]["charge_energy_mwh"] is not None


def test_analyse_upload_on_a_file_without_cycle_number(monkeypatch):
    from galvani import BioLogic

    monkeypatch.setattr(BioLogic, "MPRfile", FakeMpr)
    result = analyse_upload("whatever_GCPL_1.mpr", "whatever_GCPL_1.mpr")
    rows = result["analysis"]["summary"]
    assert [r["cycle_no"] for r in rows] == [1, 2]
    assert rows[0]["discharge_mah"] == pytest.approx(CAPACITY, rel=1e-3)
    assert rows[0]["c_rate"] == pytest.approx(0.5)
    assert result["settings"]["comment"] == "test comment"
    assert result["settings"]["technique"] == "GCPL"
    assert result["protocol"] == "formation"


# --- The upload step never breaks an upload ------------------------------------------


def test_missing_file_is_logged_not_raised(tmp_path):
    assert fill_after_upload("CAT-X", str(tmp_path / "missing.mpr")) is False


def test_analysis_error_is_swallowed(monkeypatch):
    def broken(path, filename=None):
        raise RuntimeError("boom")

    monkeypatch.setattr(cycle_protocol, "analyse_upload", broken)
    assert fill_after_upload("CAT-X", "x.mpr") is False


def test_database_error_is_swallowed(monkeypatch):
    from galvani import BioLogic

    def no_database():
        raise OperationalError("no database")

    monkeypatch.setattr(BioLogic, "MPRfile", FakeMpr)
    monkeypatch.setattr(cycle_protocol, "get_connection", no_database)
    assert fill_after_upload("CAT-X", "x_GCPL.mpr") is False


# --- With a database ---------------------------------------------------------------

RECORD = "CAT-TEST-CYCPROTO"


def database_available() -> bool:
    try:
        get_connection().close()
        return True
    except OperationalError:
        return False


needs_database = pytest.mark.skipif(
    not database_available(), reason="no database reachable (set DATABASE_URL)"
)


def clean_up():
    conn = get_admin_connection()
    cur = conn.cursor()
    cur.execute(
        "SELECT file_path FROM tbl_cycling_data WHERE record_id = %s", (RECORD,)
    )
    paths = [row[0] for row in cur.fetchall()]
    cur.execute("DELETE FROM tbl_cycling_data WHERE record_id = %s", (RECORD,))
    conn.commit()
    cur.close()
    conn.close()
    for path in paths:
        Path(path).unlink(missing_ok=True)


@pytest.fixture
def client(monkeypatch):
    from galvani import BioLogic

    monkeypatch.setattr(BioLogic, "MPRfile", FakeMpr)
    clean_up()
    c = TestClient(main.app, follow_redirects=False)
    assert (
        c.post("/login", data={"username": "dev", "password": "dev"}).status_code == 303
    )
    yield c
    clean_up()


def upload(client):
    files = {
        "file": ("test_GCPL_1.mpr", b"not a real file", "application/octet-stream")
    }
    return client.post("/cycling/upload", data={"record_id": RECORD}, files=files)


def stored_rows():
    conn = get_connection(read_only=True)
    cur = conn.cursor()
    cur.execute(
        "SELECT d.protocol, d.technique, d.settings_comment, d.source, "
        "(SELECT count(*) FROM tbl_cycle_summary s WHERE s.cycling_id = d.cycling_id) "
        "FROM tbl_cycling_data d WHERE d.record_id = %s",
        (RECORD,),
    )
    rows = cur.fetchall()
    cur.close()
    conn.close()
    return rows


@needs_database
def test_upload_fills_cycles_and_protocol(client):
    response = upload(client)
    assert response.status_code == 200
    assert "Uploaded and parsed" in response.text
    assert stored_rows() == [("formation", "GCPL", "test comment", "braid", 2)]


@needs_database
def test_upload_survives_a_failing_cycle_step(client, monkeypatch):
    def broken(path, filename=None):
        raise RuntimeError("boom")

    monkeypatch.setattr(cycle_protocol, "analyse_upload", broken)
    response = upload(client)
    assert response.status_code == 200
    assert "Uploaded and parsed" in response.text
    assert stored_rows() == [(None, None, None, "braid", 0)]
