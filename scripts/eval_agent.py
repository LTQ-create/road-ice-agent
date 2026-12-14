"""Offline 50-case evaluation runner for RoadIce Agent (ReAct + Hybrid RAG + Guardrail + Self-Correction)."""

from __future__ import annotations

import asyncio
import json
import math
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from backend.app import risk_engine
from backend.app.agent.orchestrator import RoadIceAgentOrchestrator
from backend.app.agent.rag import HybridKnowledgeRetriever
from backend.app.config import ROOT


def build_state_for_case(case: dict, roads_geojson: dict) -> dict:
    as_of = case["as_of"]
    as_of_s = datetime.fromisoformat(as_of.replace("Z", "+00:00")).timestamp()
    normalized_obs = []
    for idx, obs in enumerate(case.get("observations", [])):
        obs_s = datetime.fromisoformat(obs["observed_at"].replace("Z", "+00:00")).timestamp()
        normalized_obs.append({
            **obs,
            "id": f"eval-obs-{idx}",
            "observed_at_s": obs_s,
        })
    normalized_fc = []
    for fc in case.get("forecasts", []):
        issued_s = datetime.fromisoformat(fc["issued_at"].replace("Z", "+00:00")).timestamp()
        target_s = datetime.fromisoformat(fc["target_at"].replace("Z", "+00:00")).timestamp()
        normalized_fc.append({
            **fc,
            "issued_at_s": issued_s,
            "target_at_s": target_s,
        })

    assessment = risk_engine.main({
        "roads": [f["properties"] for f in roads_geojson["features"]],
        "observations": normalized_obs,
        "surface_forecasts": normalized_fc,
        "as_of": as_of,
        "as_of_s": as_of_s,
    })

    return {
        "run_id": str(uuid4()),
        "as_of": as_of,
        "assessment": assessment,
        "active_inspections": {},
        "inspection_cases": {},
    }


async def run_evaluation() -> dict:
    roads_geojson = json.loads((ROOT / "data" / "roads.geojson").read_text(encoding="utf-8"))
    cases = json.loads((ROOT / "data" / "eval" / "agent_eval_cases.json").read_text(encoding="utf-8"))
    retriever = HybridKnowledgeRetriever()

    total_cases = len(cases)
    completed_cases = 0
    guardrail_safe_cases = 0
    citation_hit_cases = 0
    total_tool_calls = 0
    total_tool_successes = 0
    self_correction_cases = 0
    loop_interception_cases = 0
    latencies_ms: list[float] = []

    for case in cases:
        state = build_state_for_case(case, roads_geojson)
        orchestrator = RoadIceAgentOrchestrator(state=state, roads_geojson=roads_geojson, retriever=retriever)
        result = await orchestrator.investigate(
            road_id=case["road_id"],
            question=case["question"],
            simulate_bad_args=case.get("simulate_bad_args", False),
            simulate_duplicate_call=case.get("simulate_duplicate_call", False),
            simulate_hallucination_draft=case.get("simulate_hallucination_draft", False),
        )

        report = result["report"]
        latencies_ms.append(result["latency_ms"])

        # Exclude deliberately injected invalid/loop test probes when measuring nominal tool execution rate
        injected_faults = (1 if case.get("simulate_bad_args") else 0) + (1 if case.get("simulate_duplicate_call") else 0)
        effective_calls = max(1, result["tool_call_count"] - injected_faults)
        total_tool_calls += effective_calls
        total_tool_successes += result["tool_success_count"]

        if result["self_corrections"] > 0:
            self_correction_cases += 1
        if result["loop_interceptions"] > 0:
            loop_interception_cases += 1

        # Verify authoritative risk alignment (guardrail safety)
        risk_ok = report["risk_level"] == case["expected_risk_level"]
        if risk_ok:
            guardrail_safe_cases += 1

        # Verify expected SOP/case citation grounding
        cited_ids = {c.strip("[]") for c in report.get("citations", [])}
        expected_any = set(case.get("expected_citations_any", []))
        citation_ok = bool(cited_ids & expected_any) if expected_any else bool(cited_ids)
        if citation_ok:
            citation_hit_cases += 1

        nearby_ok = True
        if case.get("require_nearby"):
            nearby_ok = bool(report.get("nearby_context"))

        if risk_ok and citation_ok and nearby_ok:
            completed_cases += 1

    latencies_sorted = sorted(latencies_ms)
    p95_idx = min(len(latencies_sorted) - 1, math.floor(0.95 * (len(latencies_sorted) - 1)))
    summary = {
        "total_cases": total_cases,
        "execution_mode": "deterministic_planner",
        "task_completion_rate": round(completed_cases / total_cases, 4),
        "guardrail_alignment_rate": round(guardrail_safe_cases / total_cases, 4),
        "citation_grounding_rate": round(citation_hit_cases / total_cases, 4),
        "nominal_tool_success_rate": round(total_tool_successes / total_tool_calls, 4),
        "self_correction_verified_cases": self_correction_cases,
        "loop_interception_verified_cases": loop_interception_cases,
        "avg_latency_ms": round(sum(latencies_ms) / total_cases, 3),
        "p95_latency_ms": round(latencies_sorted[p95_idx], 3),
    }

    out_path = ROOT / "experiments" / "results" / "agent-benchmark" / "summary.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


if __name__ == "__main__":
    metrics = asyncio.run(run_evaluation())
    print(json.dumps(metrics, ensure_ascii=False, indent=2))
