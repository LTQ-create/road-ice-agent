"""Tests for RoadIce Agent: Hybrid RAG, Pydantic Tools, MCP JSON-RPC 2.0, ReAct Orchestrator, SSE, and Memory."""

from __future__ import annotations

import json

from backend.app.agent.rag import HybridKnowledgeRetriever
from scripts.eval_agent import run_evaluation


def _start_scenario_b_run(client):
    resp = client.post("/api/scenarios/B/runs")
    assert resp.status_code == 201
    return resp.json()


def test_hybrid_rag_retrieves_relevant_sop_and_case():
    retriever = HybridKnowledgeRetriever()
    hits = retriever.search(
        query="证据缺失 过期 禁止降级为低风险",
        risk_level="unknown",
        evidence_state="missing",
        top_k=3,
    )
    assert len(hits) == 3
    doc_ids = [h["doc_id"] for h in hits]
    assert "SOP-03" in doc_ids
    assert hits[0]["bm25_score"] >= 0
    assert hits[0]["vector_score"] >= 0
    assert hits[0]["rrf_score"] > 0


def test_mcp_jsonrpc_lifecycle_and_validation_error(client):
    state = _start_scenario_b_run(client)
    run_id = state["run_id"]

    init_resp = client.post("/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    assert init_resp.status_code == 200
    assert init_resp.json()["result"]["serverInfo"]["name"] == "road-ice-agent-mcp"

    list_resp = client.post("/api/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert list_resp.status_code == 200
    tool_names = {t["name"] for t in list_resp.json()["result"]["tools"]}
    assert {
        "get_road_evidence",
        "query_nearby_roads",
        "evaluate_risk_guardrail",
        "search_ice_sop_rag",
        "get_dispatch_queue_status",
    }.issubset(tool_names)

    valid_call = client.post(
        "/api/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "run_id": run_id,
            "params": {"name": "get_road_evidence", "arguments": {"road_id": "R03"}},
        },
    )
    assert valid_call.status_code == 200
    payload = valid_call.json()["result"]
    assert payload["isError"] is False
    parsed = json.loads(payload["content"][0]["text"])
    assert parsed["ok"] is True
    assert parsed["road_id"] == "R03"

    # Malformed road_id triggers Pydantic validation error cleanly
    bad_call = client.post(
        "/api/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "run_id": run_id,
            "params": {"name": "get_road_evidence", "arguments": {"road_id": "BAD_ID"}},
        },
    )
    assert bad_call.status_code == 200
    bad_payload = bad_call.json()["result"]
    assert bad_payload["isError"] is True
    assert json.loads(bad_payload["content"][0]["text"])["error_type"] == "validation_error"


def test_agent_investigate_nearby_sensing_guardrail_and_loop_protection(client):
    state = _start_scenario_b_run(client)
    run_id = state["run_id"]

    # R03 in s2 initially lacks complete evidence -> Agent must query nearby roads & cite SOP
    resp = client.post(
        f"/api/runs/{run_id}/agent/investigate",
        json={
            "road_id": "R03",
            "question": "R03 证据缺失时如何研判并防止降级误判？",
            "simulate_bad_args": True,
            "simulate_duplicate_call": True,
            "simulate_hallucination_draft": True,
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["states_visited"] == ["PLAN", "TOOL_CALL", "OBSERVE", "GUARDRAIL_VERIFY", "SYNTHESIZE", "DONE"]
    assert data["self_corrections"] == 1
    assert data["loop_interceptions"] == 1
    assert data["guardrail_passed"] is False
    assert len(data["guardrail_corrections"]) >= 1
    assert data["report"]["risk_level"] == "unknown"
    assert len(data["report"]["nearby_context"]) >= 1
    assert len(data["citations"]) >= 1


def test_agent_sse_stream_and_multiturn_chat_compaction(client):
    state = _start_scenario_b_run(client)
    run_id = state["run_id"]

    with client.stream(
        "POST",
        f"/api/runs/{run_id}/agent/investigate/stream",
        json={"road_id": "R02", "question": "分析 R02 当前风险并给出核查建议"},
    ) as stream_resp:
        assert stream_resp.status_code == 200
        body = "".join(stream_resp.iter_text())
        assert "event: state" in body
        assert "event: tool_result" in body
        assert "event: guardrail" in body
        assert "event: done" in body

    # Multi-turn chat persists history in SQLite and triggers ContextManager compaction over budget
    last_chat = None
    for turn in range(6):
        chat_resp = client.post(
            f"/api/runs/{run_id}/agent/chat",
            json={
                "session_id": "duty-shift-1",
                "road_id": "R02",
                "message": f"第{turn + 1}轮巡检追问：请结合历史案例和融雪剂规范详细复盘 R02 的处置优先级与现场冷却约束。",
            },
        )
        assert chat_resp.status_code == 200
        last_chat = chat_resp.json()

    assert last_chat is not None
    assert last_chat["compaction_count"] >= 1
    assert last_chat["history_length"] == 4
    assert "R02" in last_chat["reply"]


def test_agent_50_case_golden_benchmark():
    import asyncio

    summary = asyncio.run(run_evaluation())
    assert summary["total_cases"] == 50
    assert summary["task_completion_rate"] == 1.0
    assert summary["guardrail_alignment_rate"] == 1.0
    assert summary["citation_grounding_rate"] == 1.0
    assert summary["nominal_tool_success_rate"] == 1.0
    assert summary["self_correction_verified_cases"] == 7
    assert summary["loop_interception_verified_cases"] == 7
