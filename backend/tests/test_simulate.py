"""Tests for the limits on /simulate inputs and the compliance log behind it."""

import sqlite3
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import main  # noqa: E402


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    """API with the model trained once and the log in a temporary database."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(main, "DB_PATH", tmp_path_factory.mktemp("db") / "test.db")
        with TestClient(main.app) as test_client:
            yield test_client


def logged_rows():
    conn = sqlite3.connect(main.DB_PATH)
    try:
        return conn.execute("SELECT COUNT(*) FROM compliance_log").fetchone()[0]
    finally:
        conn.close()


@pytest.mark.parametrize(
    "field, value",
    [
        ("aircraft_weight_t", 0),
        ("aircraft_weight_t", -5),
        ("aircraft_weight_t", 42.5),
        ("aircraft_weight_t", 78.1),
        ("cruise_altitude_ft", -30000),
        ("cruise_altitude_ft", 9999),
        ("cruise_altitude_ft", 41001),
        ("route_distance_nm", 0),
        ("route_distance_nm", -10),
        ("route_distance_nm", 3501),
    ],
)
def test_impossible_scenario_is_rejected_and_not_logged(client, field, value):
    before = logged_rows()
    response = client.post("/simulate", json={field: value})

    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", field]
    assert logged_rows() == before


@pytest.mark.parametrize(
    "scenario",
    [
        {},
        {"aircraft_weight_t": 78.0},
        {"cruise_altitude_ft": 10000},
        {"cruise_altitude_ft": 41000},
        {"route_distance_nm": 3500, "aircraft_weight_t": 78.0},
    ],
)
def test_valid_scenario_is_simulated_and_logged(client, scenario):
    before = logged_rows()
    response = client.post("/simulate", json=scenario)

    assert response.status_code == 200
    body = response.json()
    records = body["records"]
    assert logged_rows() == before + len(records)
    assert [r["phase"] for r in records] == sorted(
        (r["phase"] for r in records), key=["climb", "cruise", "descent"].index
    )

    # Fuel burned must match the weight the aircraft lost.
    start_t = scenario.get("aircraft_weight_t", 68.0)
    burned_t = body["metrics"]["fuel_total_kg"] / 1000.0
    assert start_t - records[-1]["weight_t"] == pytest.approx(burned_t, abs=0.002)


def test_degraded_engine_burns_one_to_three_percent_more(client):
    records = client.post("/simulate", json={"degraded_engine": True}).json()["records"]
    for row in records:
        ratio = row["fuel_flow_kg_hr"] / row["fuel_flow_openap_raw_kg_hr"]
        assert 1.0099 <= ratio <= 1.0301
