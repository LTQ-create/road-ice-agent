from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from backend.app.config import Settings
from backend.app.main import create_app


def level(run, road_id):
    return next(risk["risk_level"] for risk in run["assessment"]["risks"] if risk["road_id"] == road_id)


def step_request(step, index):
    return {key: value for key, value in step.items() if key in ("as_of", "observations", "weather", "mobile_position_index")} | {"step_index": index}


def advance(client, run):
    index = run["step_index"] + 1
    response = client.post(f"/api/runs/{run['run_id']}/evaluate", json=step_request(run["scenario"]["steps"][index], index))
    assert response.status_code == 200, response.text
    return response.json()


def test_b_mobile_observation_changes_coverage_but_passage_does_not(client):
    response = client.post("/api/scenarios/B/runs", json={})
    assert response.status_code == 201
    run = response.json()
    assert level(run, "R03") == "unknown"
    assert run["assessment"]["metrics"]["covered_count"] == 2
    assert run["assessment"]["metrics"]["complete_field_count"] == 4
    mobile = advance(client, run)
    assert level(mobile, "R03") == "high"
    assert mobile["assessment"]["metrics"]["covered_count"] == 3
    assert mobile["assessment"]["metrics"]["complete_field_count"] == 6
    passed = advance(client, mobile)
    assert level(passed, "R04") == "unknown"
    assert passed["assessment"]["metrics"] == mobile["assessment"]["metrics"]
    assert len(passed["events"]) == len(mobile["events"])
    assert client.get(f"/api/runs/{run['run_id']}").json() == passed


def test_a_changes_levels_and_same_level_does_not_duplicate_alert(client):
    run = client.post("/api/scenarios/A/runs", json={}).json()
    assert level(run, "R01") == "low"
    run = advance(client, run)
    assert level(run, "R01") == "watch"
    run = advance(client, run)
    assert level(run, "R01") == "high"
    response = client.post(f"/api/runs/{run['run_id']}/evaluate", json={"as_of": run["as_of"]})
    assert response.status_code == 200
    assert len(response.json()["events"]) == len(run["events"])


def test_c_same_weather_different_surface_temperatures(client):
    run = client.post("/api/scenarios/C/runs", json={}).json()
    assert level(run, "R01") == "low"
    assert level(run, "R02") == "high"


def test_expired_evidence_is_not_risk_cleared(client):
    run = client.post("/api/scenarios/C/runs", json={}).json()
    later = (datetime.fromisoformat(run["as_of"].replace("Z", "+00:00")) + timedelta(minutes=35)).isoformat()
    expired = client.post(f"/api/runs/{run['run_id']}/evaluate", json={"as_of": later}).json()
    assert all(risk["risk_level"] == "unknown" for risk in expired["assessment"]["risks"])
    event = next(event for event in reversed(expired["events"]) if event["road_id"] == "R02")
    assert event["event_type"] == "evidence_lost"
    assert event["previous_level"] == "high"
    assert expired["assessment"]["metrics"]["coverage"] == 0
    # Earlier event snapshots retain their original evidence.
    assert expired["events"][0]["evidence"]["surface_temperature_c"]["value"] == -1


def test_reset_creates_independent_run_with_reproducible_baseline(client):
    first = client.post("/api/scenarios/B/runs", json={}).json()
    changed = advance(client, first)
    second = client.post("/api/scenarios/B/runs", json={}).json()
    assert second["run_id"] != first["run_id"]
    assert second["assessment"]["metrics"] == first["assessment"]["metrics"]
    assert len(second["history"]) == 1
    assert client.get(f"/api/runs/{first['run_id']}").json() == changed


@pytest.mark.parametrize("patch", [
    {"observed_at": "2026-01-15T22:01:00Z"},
    {"observed_at": "2026-01-15T22:00:00"},
    {"road_id": "NOT-A-ROAD"},
    {"surface_temperature_c": "cold"},
    {"surface_wet": "true"},
    {"simulated": False},
    {"surface_temperature_c": None, "surface_wet": None},
])
def test_invalid_input_is_422_and_does_not_change_saved_run(client, patch):
    run = client.post("/api/scenarios/B/runs", json={}).json()
    observation = {"road_id": "R03", "observed_at": run["as_of"], "surface_temperature_c": -1.0, "surface_wet": True, "source_kind": "mobile", "source_label": "模拟测试", **patch}
    response = client.post(f"/api/runs/{run['run_id']}/evaluate", json={"as_of": run["as_of"], "observations": [observation]})
    assert response.status_code == 422
    assert client.get(f"/api/runs/{run['run_id']}").json() == run


def test_conflict_and_invalid_time_never_return_successful_low_risk(client):
    run = client.post("/api/scenarios/C/runs", json={}).json()
    observation = {"road_id": "R02", "observed_at": run["as_of"], "surface_temperature_c": 3.0, "surface_wet": True, "source_kind": "mobile", "source_label": "模拟冲突来源"}
    changed = client.post(f"/api/runs/{run['run_id']}/evaluate", json={"as_of": run["as_of"], "observations": [observation]}).json()
    assert level(changed, "R02") == "unknown"
    assert client.post(f"/api/runs/{run['run_id']}/evaluate", json={"as_of": "2026-01-15T21:00:00Z"}).status_code == 422


def test_health_and_404_are_honest_and_contain_no_credentials(client):
    health = client.get("/api/health").json()
    assert not health["cloud_configured"]
    assert health["last_cloud_call"]["status"] == "not_called"
    run = client.post("/api/scenarios/B/runs", json={}).json()
    assert run["evaluation"]["execution"]["status"] == "not_configured"
    assert run["evaluation"]["execution"]["mode"] == "local_rules"
    assert client.get("/api/runs/missing").status_code == 404
    assert client.post("/api/scenarios/missing/runs", json={}).status_code == 404
    assert client.get("/api/missing").status_code == 404


def test_sqlite_survives_new_application_instance(tmp_path):
    settings = Settings(db_path=tmp_path / "persistent.sqlite3")
    with TestClient(create_app(settings)) as first:
        run = first.post("/api/scenarios/B/runs", json={}).json()
    with TestClient(create_app(settings)) as second:
        assert second.get(f"/api/runs/{run['run_id']}").json() == run
