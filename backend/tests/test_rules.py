import ast
import builtins
import copy
import json

import pytest

from backend.app.config import ROOT
from backend.app.risk_engine import main
from scripts.export_agentarts import build_end_node, build_risk_node
from .conftest import make_payload


@pytest.mark.parametrize("temperature,wet,expected", [(-1, True, "high"), (0, True, "high"), (0.01, True, "watch"), (2, True, "watch"), (2.01, True, "low"), (-5, False, "low")])
def test_thresholds(temperature, wet, expected):
    assert main(make_payload(temperature, wet))["risks"][0]["risk_level"] == expected


@pytest.mark.parametrize("field", ["surface_temperature_c", "surface_wet"])
def test_missing_required_field_is_unknown(field):
    payload = make_payload()
    payload["observations"][0][field] = None
    result = main(payload)
    assert result["risks"][0]["risk_level"] == "unknown"
    assert result["metrics"]["completeness"] == 0.5


@pytest.mark.parametrize("age,expected", [(1800, "watch"), (1801, "unknown")])
def test_freshness_boundary(age, expected):
    assert main(make_payload(age=age))["risks"][0]["risk_level"] == expected


def test_latest_per_field_preserves_other_fields():
    payload = make_payload(-1)
    newer = copy.deepcopy(payload["observations"][0])
    payload["observations"][0]["observed_at_s"] -= 60
    newer.update({"id": "newer", "surface_temperature_c": 3, "surface_wet": None})
    payload["observations"].append(newer)
    risk = main(payload)["risks"][0]
    assert risk["risk_level"] == "low"
    assert risk["evidence"]["surface_wet"]["value"] is True


def test_same_time_conflict_is_unknown_but_equal_duplicates_are_not():
    payload = make_payload(-1)
    duplicate = {**payload["observations"][0], "id": "duplicate"}
    payload["observations"].append(duplicate)
    assert main(payload)["risks"][0]["risk_level"] == "high"
    duplicate["surface_temperature_c"] = 3
    risk = main(payload)["risks"][0]
    assert risk["risk_level"] == "unknown"
    assert risk["evidence"]["surface_temperature_c"]["state"] == "conflict"
    assert len(risk["evidence"]["surface_temperature_c"]["sources"]) == 2


def test_reproducible_does_not_mutate_input_or_use_wall_clock():
    payload = make_payload(-1)
    original = copy.deepcopy(payload)
    assert main(payload) == main(payload)
    assert payload == original


def test_inspection_queue_prioritizes_evidence_then_designated_sites():
    payload = make_payload(-1)
    payload["roads"].extend([
        {"road_id": "R02"}, {"road_id": "R03"},
        {"road_id": "R04", "priority_site": True}, {"road_id": "R05"},
        {"road_id": "R06"}, {"road_id": "R07"},
    ])
    first = payload["observations"][0]
    payload["observations"].extend([
        {**first, "id": "cold", "road_id": "R07", "surface_wet": None},
        {**first, "id": "watch", "road_id": "R06", "surface_temperature_c": 1},
        {**first, "id": "wet", "road_id": "R05", "surface_temperature_c": None},
        {**first, "id": "dry", "road_id": "R02", "surface_wet": False},
    ])
    queue = main(payload)["inspection_queue"]
    assert [(task["road_id"], task["kind"]) for task in queue] == [
        ("R01", "verify_surface"), ("R07", "collect_evidence"), ("R06", "monitor_trend"),
        ("R05", "collect_evidence"), ("R04", "collect_evidence"), ("R03", "collect_evidence"),
    ]
    assert queue[1]["risk_level"] == "unknown"
    assert queue[1]["suggestion"] == "补测湿润状态。"
    assert queue[3]["suggestion"] == "补测路面温度。"


def test_future_observation_rejected():
    with pytest.raises(ValueError, match="晚于"):
        main(make_payload(age=-1))


def freezing_forecast(payload):
    return [{
        "road_id": "R01", "issued_at": payload["as_of"], "issued_at_s": payload["as_of_s"],
        "target_at": "2026-01-15T22:30:00Z", "target_at_s": payload["as_of_s"] + 1800,
        "surface_temperature_c": -0.2, "model_id": "test-30m", "simulated": True,
    }]


@pytest.mark.parametrize("wet,level", [(False, "low"), (None, "unknown")])
def test_temperature_forecast_needs_valid_wet_condition(wet, level):
    payload = make_payload(1.0, wet)
    payload["surface_forecasts"] = freezing_forecast(payload)
    result = main(payload)
    assert result["risks"][0]["risk_level"] == level
    assert not result["risks"][0]["advance_check"]
    assert not any(task["kind"] == "check_before_freezing" for task in result["inspection_queue"])


def test_exported_cloud_code_matches_local_and_uses_python39_syntax():
    source = build_risk_node()
    ast.parse(source, feature_version=(3, 9))
    # AgentArts rejects type() in Python code nodes.
    cloud_builtins = vars(builtins).copy()
    del cloud_builtins["type"]
    namespace = {"__builtins__": cloud_builtins}
    exec(source, namespace)
    predicted = make_payload(1.0)
    predicted["surface_forecasts"] = freezing_forecast(predicted)
    late_upload = copy.deepcopy(predicted)
    late_upload["as_of_s"] += 60
    late_upload["as_of"] = "2026-01-15T22:01:00Z"
    late_upload["observations"][0].update(
        received_at=late_upload["as_of"], received_at_s=late_upload["as_of_s"],
    )
    for payload in [make_payload(3), make_payload(1), make_payload(-1), make_payload(None, None),
                    make_payload(age=1801), predicted, late_upload]:
        cloud_node = namespace["main"]({"snapshot": json.dumps(payload)})
        assert cloud_node["result"] == main(payload)
        assert json.loads(cloud_node["result_json"]) == main(payload)
    assert cloud_node["result"]["risks"][0]["surface_forecast"] is None
    ending = {}
    exec(build_end_node(), ending)
    envelope = json.loads(ending["main"]({"result_json": cloud_node["result_json"], "explanation": "测试解释", "workflow_version": "test", "model_id": "test-model"})["output_json"])
    assert envelope["result"] == cloud_node["result"]


def test_geojson_fixtures_are_schematic_and_consistent():
    network = json.loads((ROOT / "data/roads.geojson").read_text(encoding="utf-8"))
    ids = {feature["properties"]["road_id"] for feature in network["features"]}
    assert len(ids) == 6
    assert len(network["fixed_points"]) == 2
    assert all(point["road_id"] in ids for point in network["fixed_points"])
    for feature in network["features"]:
        assert feature["geometry"]["type"] == "LineString"
        for longitude, latitude in feature["geometry"]["coordinates"]:
            assert -180 <= longitude <= 180 and -90 <= latitude <= 90
