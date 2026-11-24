from datetime import datetime
from uuid import uuid4


# One field crew handles at most one verification per road every 30 minutes: the same workload
# assumption the Michigan replay scores its alert policies under. Inside the cooldown a road
# keeps its open case, so repeated checks of an unchanged state do not dispatch a crew twice.
# A strictly more urgent task still opens a new case, because an escalation is new information
# for the crew rather than a repeat of an open task.
COOLDOWN_SECONDS = 1800


def case_signature(task: dict, risk: dict) -> dict:
    return {
        "kind": task["kind"],
        "risk_level": task["risk_level"],
        "fields": {
            name: {"state": record["state"], "sources": [source["observation_id"] for source in record["sources"]]}
            for name, record in risk["evidence"].items()
        },
        "forecast": risk["surface_forecast"] if task["kind"] == "check_before_freezing" else None,
    }


def new_case(task: dict, risk: dict, evaluation_id: str, signature: dict) -> dict:
    return {
        "case_id": str(uuid4()),
        "evaluation_id": evaluation_id,
        "issued_at": risk["as_of"],
        "rule_version": risk["rule_version"],
        "task": task,
        "evidence": risk["evidence"],
        "forecast": risk.get("surface_forecast"),
        "signature": signature,
        "receipt": None,
        "simulated": True,
    }


def case_age_seconds(case: dict, as_of: str) -> float:
    issued = datetime.fromisoformat(case["issued_at"].replace("Z", "+00:00"))
    current = datetime.fromisoformat(as_of.replace("Z", "+00:00"))
    return (current - issued).total_seconds()


def reconcile_cases(state: dict, assessment: dict, evaluation_id: str) -> None:
    """Keep the same task across reevaluations of the same supporting evidence.

    A road opens a new case when its queued task changed and either the previous case is older
    than the field cooldown or the new task is more urgent than the open one. A road whose task
    did not change keeps its case, and the case keeps the evidence and forecast it was dispatched
    with, so the exported inspection dataset records what the crew was actually sent to check.
    """
    cases = state.setdefault("inspection_cases", {})
    previous = state.get("active_inspections", {})
    active = {}
    risks = {risk["road_id"]: risk for risk in assessment["risks"]}
    for task in assessment["inspection_queue"]:
        road_id = task["road_id"]
        risk = risks[road_id]
        signature = case_signature(task, risk)
        case_id = previous.get(road_id)
        if case_id is not None and cases[case_id]["signature"] != signature:
            open_case = cases[case_id]
            # Dispatch priority comes from the engine itself, so the cooldown compares the same
            # ordering the queue uses instead of keeping a second copy of the rule.
            escalated = task["priority"] < open_case["task"]["priority"]
            if escalated or case_age_seconds(open_case, risk["as_of"]) >= COOLDOWN_SECONDS:
                case_id = None
        if case_id is None:
            case = new_case(task, risk, evaluation_id, signature)
            case_id = case["case_id"]
            cases[case_id] = case
        active[road_id] = case_id
    state["active_inspections"] = active


def add_control_case(state: dict, risk: dict, evaluation_id: str) -> bool:
    cases = state.setdefault("inspection_cases", {})
    road_id = risk["road_id"]
    if any(case["evaluation_id"] == evaluation_id and case["task"]["road_id"] == road_id
           and case["task"]["kind"] == "control_check" for case in cases.values()):
        return False
    task = {
        "road_id": road_id, "kind": "control_check", "priority": 6, "risk_level": risk["risk_level"],
        "priority_site": False, "suggestion": "记录当前路段的模拟巡查结果。",
    }
    case = new_case(task, risk, evaluation_id, case_signature(task, risk))
    cases[case["case_id"]] = case
    return True


def inspection_dataset(state: dict) -> dict:
    samples = []
    for case in state.get("inspection_cases", {}).values():
        receipt = case["receipt"]
        task = case["task"]
        samples.append({
            "sample_id": case["case_id"],
            "evaluation_id": case["evaluation_id"],
            "road_id": task["road_id"],
            "selection": "manual_control" if task["kind"] == "control_check" else "queue",
            "task_kind": task["kind"],
            "issued_at": case["issued_at"],
            "rule_version": case["rule_version"],
            "risk_level_at_issue": task["risk_level"],
            "evidence_at_issue": case["evidence"],
            "forecast_at_issue": case.get("forecast", case.get("signature", {}).get("forecast")),
            "inspection": {key: receipt[key] for key in ("finding", "inspected_at", "recorded_at")} if receipt else None,
        })
    return {
        "schema_version": 1,
        "run_id": state["run_id"],
        "scenario_id": state["scenario_id"],
        "simulated": True,
        "samples": samples,
    }