"""FastAPI routes for RoadIce Agent investigation, SSE streaming, multi-turn chat, and MCP JSON-RPC 2.0."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from .mcp_server import MCPServerAdapter
from .orchestrator import RoadIceAgentOrchestrator
from .rag import HybridKnowledgeRetriever
from .tools import ToolRegistry


class InvestigateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    road_id: str | None = Field(default=None, pattern=r"^R0[1-6]$")
    question: str = Field(default="请研判当前路段结冰风险并给出核查调度建议", min_length=1, max_length=300)
    max_steps: int = Field(default=8, ge=2, le=12)
    simulate_bad_args: bool = False
    simulate_duplicate_call: bool = False
    simulate_hallucination_draft: bool = False


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str = Field(default="default", min_length=1, max_length=64)
    road_id: str | None = Field(default=None, pattern=r"^R0[1-6]$")
    message: str = Field(min_length=1, max_length=500)


class MCPRequest(BaseModel):
    jsonrpc: str = "2.0"
    id: int | str | None = None
    method: str
    params: dict[str, Any] | None = None
    run_id: str | None = None


def create_agent_router(store, roads: dict, locks: dict[str, asyncio.Lock]) -> APIRouter:
    router = APIRouter()
    retriever = HybridKnowledgeRetriever()

    @router.post("/api/runs/{run_id}/agent/investigate")
    async def investigate_run(run_id: str, request: InvestigateRequest):
        state = store.get(run_id)
        if state is None:
            raise HTTPException(404, "演示运行不存在")
        orchestrator = RoadIceAgentOrchestrator(state=state, roads_geojson=roads, retriever=retriever)
        return await orchestrator.investigate(
            road_id=request.road_id,
            question=request.question,
            max_steps=request.max_steps,
            simulate_bad_args=request.simulate_bad_args,
            simulate_duplicate_call=request.simulate_duplicate_call,
            simulate_hallucination_draft=request.simulate_hallucination_draft,
        )

    @router.post("/api/runs/{run_id}/agent/investigate/stream")
    async def investigate_run_stream(run_id: str, request: InvestigateRequest):
        state = store.get(run_id)
        if state is None:
            raise HTTPException(404, "演示运行不存在")
        orchestrator = RoadIceAgentOrchestrator(state=state, roads_geojson=roads, retriever=retriever)

        async def event_generator():
            async for item in orchestrator.investigate_stream(
                road_id=request.road_id,
                question=request.question,
                max_steps=request.max_steps,
                simulate_bad_args=request.simulate_bad_args,
                simulate_duplicate_call=request.simulate_duplicate_call,
                simulate_hallucination_draft=request.simulate_hallucination_draft,
            ):
                yield f"event: {item['event']}\ndata: {json.dumps(item['data'], ensure_ascii=False)}\n\n"

        return StreamingResponse(
            event_generator(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @router.post("/api/runs/{run_id}/agent/chat")
    async def chat_with_agent(run_id: str, request: ChatRequest):
        async with locks[run_id]:
            state = store.get(run_id)
            if state is None:
                raise HTTPException(404, "演示运行不存在")
            orchestrator = RoadIceAgentOrchestrator(state=state, roads_geojson=roads, retriever=retriever)
            response = await orchestrator.chat(
                session_id=request.session_id,
                message=request.message,
                road_id=request.road_id,
            )
            store.save(state)
            return response

    @router.post("/api/mcp")
    def mcp_endpoint(request: MCPRequest):
        state = store.get(request.run_id) if request.run_id else None
        if state is None:
            # Provide an empty assessment context for schema inspection / stateless RAG & nearby lookup
            state = {
                "run_id": request.run_id or "stateless",
                "as_of": "2026-01-15T22:00:00Z",
                "assessment": {"risks": [], "inspection_queue": []},
                "active_inspections": {},
                "inspection_cases": {},
            }
        registry = ToolRegistry(state=state, roads_geojson=roads, retriever=retriever)
        adapter = MCPServerAdapter(registry)
        return adapter.handle_request(request.model_dump(exclude={"run_id"}))

    return router
