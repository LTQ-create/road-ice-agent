from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from backend.app.config import Settings
from backend.app.main import create_app


def level(run, road_id):
    return next(risk["risk_level"] for risk in run["assessment"]["risks"] if risk["road_id"] == road_id)


def step_request(step, index):
    inputs = {"as_of", "observations", "surface_forecasts", "weather", "mobile_position_index"}
    return {key: value for key, value in step.items() if key in inputs} | {"step_index": index}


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
    assert mobile["assessment"]["inspection_queue"][0]["road_id"] == "R03"
    assert mobile["assessment"]["inspection_queue"][0]["kind"] == "verify_surface"
    passed = advance(client, mobile)
    assert level(passed, "R04") == "unknown"
    assert passed["assessment"]["metrics"] == mobile["assessment"]["metrics"]
    assert passed["assessment"]["inspection_queue"] == mobile["assessment"]["inspection_queue"]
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


def test_forecast_adds_advance_check_without_raising_measured_risk(client):
    initial = client.post("/api/scenarios/D/runs", json={}).json()
    assert level(initial, "R03") == "watch"
    predicted = advance(client, initial)
    assert level(predicted, "R03") == "watch"
    assert predicted["assessment"]["metrics"] == initial["assessment"]["metrics"]
    task = predicted["assessment"]["inspection_queue"][0]
    assert task["road_id"] == "R03"
    assert task["kind"] == "check_before_freezing"
    assert predicted["history"][-1]["forecast_checks"]["R03"]["target_at"] == "2026-01-15T22:30:00Z"
    assert predicted["events"] == initial["events"]
    repeat = client.post(f"/api/runs/{initial['run_id']}/evaluate", json={
        "as_of": initial["as_of"], "surface_forecasts": initial["scenario"]["steps"][1]["surface_forecasts"],
    })
    assert repeat.status_code == 200
    assert repeat.json()["surface_forecasts"] == predicted["surface_forecasts"]
    assert repeat.json()["events"] == initial["events"]
    measured = advance(client, repeat.json())
    assert level(measured, "R03") == "high"
    assert measured["surface_forecasts"] == {}
    assert measured["assessment"]["inspection_queue"][0]["kind"] == "verify_surface"
    assert measured["history"][-1]["forecast_checks"] == {}


def test_new_temperature_supersedes_an_open_forecast(client):
    initial = client.post("/api/scenarios/D/runs", json={}).json()
    predicted = advance(client, initial)
    recent = "2026-01-15T22:05:00Z"
    response = client.post(f"/api/runs/{predicted['run_id']}/evaluate", json={
        "as_of": recent,
        "observations": [{
            "road_id": "R03", "observed_at": recent, "surface_temperature_c": 1.2,
            "source_kind": "manual", "source_label": "模拟新观测",
        }],
    })
    assert response.status_code == 200
    updated = response.json()["assessment"]
    road = next(item for item in updated["risks"] if item["road_id"] == "R03")
    assert road["risk_level"] == "watch"
    assert road["surface_forecast"] is None
    assert updated["inspection_queue"][0]["kind"] == "monitor_trend"


def test_late_upload_supersedes_only_forecasts_issued_before_its_arrival(client):
    run = client.post("/api/scenarios/D/runs", json={}).json()
    endpoint = f"/api/runs/{run['run_id']}"
    forecast = {
        "road_id": "R03", "issued_at": "2026-01-15T22:02:00Z", "target_at": "2026-01-15T22:32:00Z",
        "surface_temperature_c": -0.2, "model_id": "模拟首次预报",
    }
    started = client.post(f"{endpoint}/evaluate", json={"as_of": forecast["issued_at"], "surface_forecasts": [forecast]})
    assert started.status_code == 200
    predicted = started.json()
    case_id = predicted["active_inspections"]["R03"]
    assert predicted["inspection_cases"][case_id]["task"]["kind"] == "check_before_freezing"

    packet = {
        "road_id": "R03", "observed_at": "2026-01-15T22:01:00Z", "received_at": "2026-01-15T22:05:00Z",
        "surface_temperature_c": 0.6, "source_kind": "mobile", "source_label": "模拟迟到路温",
    }
    premature = client.post(f"{endpoint}/evaluate", json={"as_of": "2026-01-15T22:04:00Z", "observations": [packet]})
    assert premature.status_code == 422
    assert client.get(endpoint).json() == predicted

    accepted = client.post(f"{endpoint}/evaluate", json={"as_of": packet["received_at"], "observations": [packet]})
    assert accepted.status_code == 200
    arrived = accepted.json()
    risk = next(row for row in arrived["assessment"]["risks"] if row["road_id"] == "R03")
    assert risk["risk_level"] == "watch"
    assert risk["surface_forecast"] is None
    assert risk["evidence"]["surface_temperature_c"]["sources"][0]["received_at"] == packet["received_at"]
    assert risk["evidence"]["surface_temperature_c"]["sources"][0]["age_seconds"] == 240
    assert arrived["inspection_cases"][case_id] == predicted["inspection_cases"][case_id]
    assert arrived["assessment"]["inspection_queue"][0]["kind"] == "monitor_trend"

    refreshed = {**forecast, "issued_at": packet["received_at"], "target_at": "2026-01-15T22:35:00Z"}
    result = client.post(f"{endpoint}/evaluate", json={"as_of": packet["received_at"], "surface_forecasts": [refreshed]})
    assert result.status_code == 200
    assert result.json()["assessment"]["inspection_queue"][0]["kind"] == "check_before_freezing"


def test_inspection_receipt_survives_reevaluation_and_rejects_conflicting_retry(client):
    initial = client.post("/api/scenarios/D/runs", json={}).json()
    predicted = advance(client, initial)
    case_id = predicted["active_inspections"]["R03"]
    base = f"/api/runs/{predicted['run_id']}"
    repeated = client.post(f"{base}/evaluate", json={"as_of": predicted["as_of"]}).json()
    assert repeated["active_inspections"]["R03"] == case_id
    assert repeated["inspection_cases"][case_id]["evaluation_id"] == predicted["evaluation"]["evaluation_id"]
    measured = advance(client, repeated)
    assert measured["active_inspections"]["R03"] != case_id

    endpoint = f"{base}/inspections/{case_id}/receipt"
    receipt = {"finding": "ice_present", "notes": "  模拟薄冰  "}
    response = client.post(endpoint, json=receipt)
    assert response.status_code == 200, response.text
    recorded = response.json()
    case = recorded["inspection_cases"][case_id]
    assert case["task"]["kind"] == "check_before_freezing"
    assert case["signature"]["forecast"]["surface_temperature_c"] == -0.2
    assert case["receipt"]["finding"] == "ice_present"
    assert case["receipt"]["notes"] == "模拟薄冰"
    assert case["receipt"]["inspected_at"] == measured["as_of"]
    assert case["receipt"]["simulated"] is True
    assert recorded["assessment"] == measured["assessment"]
    assert recorded["events"] == measured["events"]
    assert client.post(endpoint, json=receipt).json() == recorded
    assert client.post(endpoint, json={"finding": "no_ice_found"}).status_code == 409
    assert client.get(base).json() == recorded
    exported = client.get(f"{base}/inspection-dataset").json()
    sample = next(item for item in exported["samples"] if item["sample_id"] == case_id)
    assert sample["forecast_at_issue"]["surface_temperature_c"] == -0.2
    assert sample["issued_at"] == predicted["as_of"]
    assert sample["inspection"]["inspected_at"] == measured["as_of"]
    other_run = client.post("/api/scenarios/D/runs", json={}).json()
    assert client.post(f"/api/runs/{other_run['run_id']}/inspections/{case_id}/receipt", json=receipt).status_code == 404


def test_inspection_receipt_is_persisted_across_restart(tmp_path):
    settings = Settings(db_path=tmp_path / "checks.sqlite3")
    with TestClient(create_app(settings)) as first:
        run = first.post("/api/scenarios/B/runs", json={}).json()
        case_id = run["active_inspections"]["R03"]
        base = f"/api/runs/{run['run_id']}"
        response = first.post(f"{base}/inspections/{case_id}/receipt", json={"finding": "inconclusive"})
        assert response.status_code == 200
        expected = response.json()
    with TestClient(create_app(settings)) as second:
        assert second.get(base).json() == expected


def test_control_and_queued_samples_export_without_treating_pending_as_negative(client):
    run = client.post("/api/scenarios/B/runs", json={}).json()
    base = f"/api/runs/{run['run_id']}"
    payload = {"road_id": "R01", "evaluation_id": run["evaluation"]["evaluation_id"]}
    endpoint = f"{base}/inspections/control"
    assert client.post(endpoint, json={**payload, "road_id": "R03"}).status_code == 409
    assert client.post(endpoint, json={**payload, "evaluation_id": "old-evaluation"}).status_code == 409
    response = client.post(endpoint, json=payload)
    assert response.status_code == 200
    controlled = response.json()
    assert controlled["assessment"] == run["assessment"]
    assert controlled["active_inspections"] == run["active_inspections"]
    assert client.post(endpoint, json=payload).json() == controlled
    control = next(case for case in controlled["inspection_cases"].values() if case["task"]["kind"] == "control_check")
    receipt = client.post(f"{base}/inspections/{control['case_id']}/receipt", json={
        "finding": "no_ice_found", "notes": "内部模拟备注",
    })
    assert receipt.status_code == 200
    exported = client.get(f"{base}/inspection-dataset")
    assert exported.status_code == 200
    assert "attachment" in exported.headers["content-disposition"]
    dataset = exported.json()
    assert dataset["schema_version"] == 1 and dataset["simulated"]
    samples = dataset["samples"]
    checked = next(sample for sample in samples if sample["sample_id"] == control["case_id"])
    assert checked["selection"] == "manual_control"
    assert checked["inspection"]["finding"] == "no_ice_found"
    assert checked["evidence_at_issue"]["surface_temperature_c"]["value"] == 3
    assert "notes" not in checked["inspection"]
    assert any(sample["selection"] == "queue" and sample["inspection"] is None for sample in samples)


@pytest.mark.parametrize("patch", [
    {"road_id": "NOT-A-ROAD"},
    {"issued_at": "2026-01-15T22:01:00Z", "target_at": "2026-01-15T22:31:00Z"},
    {"target_at": "2026-01-15T22:31:00Z"},
    {"issued_at": "2026-01-15T21:30:00Z", "target_at": "2026-01-15T22:00:00Z"},
])
def test_invalid_forecast_leaves_saved_state_intact(client, patch):
    run = client.post("/api/scenarios/D/runs", json={}).json()
    original = run["scenario"]["steps"][1]["surface_forecasts"][0]
    response = client.post(f"/api/runs/{run['run_id']}/evaluate", json={
        "as_of": run["as_of"], "surface_forecasts": [{**original, **patch}],
    })
    assert response.status_code == 422
    assert client.get(f"/api/runs/{run['run_id']}").json() == run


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


def test_field_cooldown_holds_repeat_tasks_but_opens_escalations(client):
    """0.4.1: one crew per road per 30 minutes, except strictly more urgent tasks."""
    run = client.post("/api/scenarios/D/runs", json={}).json()
    base = f"/api/runs/{run['run_id']}"
    issued = run["active_inspections"]["R03"]

    # An unchanged state inside the cooldown keeps the same case and does not redispatch.
    repeated = client.post(base + "/evaluate", json={"as_of": run["as_of"]}).json()
    assert repeated["active_inspections"]["R03"] == issued

    # A 5-minute step that upgrades the task (monitor_trend -> check_before_freezing) opens a new
    # case, because the crew is now being sent to check a forecast rather than to watch a trend.
    predicted = advance(client, repeated)
    assert predicted["active_inspections"]["R03"] != issued
    assert predicted["inspection_cases"][predicted["active_inspections"]["R03"]]["task"]["kind"] == "check_before_freezing"

    # The same state re-evaluated inside the cooldown keeps that case instead of redispatching.
    held = client.post(base + "/evaluate", json={"as_of": predicted["as_of"]}).json()
    assert held["active_inspections"]["R03"] == predicted["active_inspections"]["R03"]

    # The escalation to verify_surface is more urgent than check_before_freezing, so it opens a case.
    escalated = advance(client, predicted)
    assert escalated["active_inspections"]["R03"] != predicted["active_inspections"]["R03"]
    case = escalated["inspection_cases"][escalated["active_inspections"]["R03"]]
    assert case["task"]["kind"] == "verify_surface"
    assert case["task"]["priority"] == 0

    # Every dispatched case records the engine priority so the queue and the cooldown agree.
    queued = {task["road_id"]: task for task in escalated["assessment"]["inspection_queue"]}
    for case_id in escalated["active_inspections"].values():
        task = escalated["inspection_cases"][case_id]["task"]
        assert "priority" in task
        if task["road_id"] in queued:
            assert task["priority"] == queued[task["road_id"]]["priority"]


def test_workflow_endpoint_and_evaluation_trace_are_persisted(client):
    wf = client.get("/api/workflow")
    assert wf.status_code == 200
    meta = wf.json()
    assert meta["rule_version"] == "0.4.1"
    assert meta["deployment_status"] == "not_deployed"
    assert len(meta["runtime_edges"]) >= 5

    run = client.post("/api/scenarios/B/runs", json={}).json()
    trace = run["evaluation"]["workflow_trace"]
    assert trace["execution_mode"] == "local_rules"
    assert [node["id"] for node in trace["nodes"]] == ["start", "risk_node", "explanation", "reconcile", "end_node"]
    assert next(n for n in trace["nodes"] if n["id"] == "risk_node")["authoritative"] is True
    assert next(n for n in trace["nodes"] if n["id"] == "explanation")["status"] == "fallback"
    assert len(run["workflow_runs"]) == 1
    assert client.get(f"/api/runs/{run['run_id']}").json() == run
