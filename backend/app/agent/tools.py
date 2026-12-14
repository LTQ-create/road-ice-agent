"""Pydantic-validated domain tools for RoadIce Agent and MCP server."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Any, Callable, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .rag import HybridKnowledgeRetriever


class StrictToolArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class GetRoadEvidenceArgs(StrictToolArgs):
    road_id: str = Field(pattern=r"^R0[1-6]$", description="Target road ID, e.g. R01..R06")


class QueryNearbyRoadsArgs(StrictToolArgs):
    road_id: str = Field(pattern=r"^R0[1-6]$", description="Anchor road ID, e.g. R01..R06")
    max_neighbors: int = Field(default=3, ge=1, le=5, description="Maximum nearby road segments to return (1-5)")


class EvaluateRiskGuardrailArgs(StrictToolArgs):
    road_id: str = Field(pattern=r"^R0[1-6]$", description="Target road ID to evaluate against risk_engine")


class SearchIceSopRagArgs(StrictToolArgs):
    query: str = Field(min_length=2, max_length=200, description="Natural-language query for winter de-icing SOPs or cases")
    risk_level: Literal["low", "watch", "high", "unknown"] | None = Field(
        default=None, description="Optional risk level filter for metadata reranking"
    )
    evidence_state: Literal["valid", "missing", "stale", "conflict"] | None = Field(
        default=None, description="Optional evidence state filter for metadata reranking"
    )
    top_k: int = Field(default=3, ge=1, le=6, description="Number of RAG results to return (1-6)")


class GetDispatchQueueStatusArgs(StrictToolArgs):
    road_id: str | None = Field(default=None, pattern=r"^R0[1-6]$", description="Optional road ID filter")


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    args_model: type[StrictToolArgs]
    handler: Callable[[StrictToolArgs], dict[str, Any]]


def _road_centroid(feature: dict) -> tuple[float, float]:
    coords = feature.get("geometry", {}).get("coordinates", [])
    if not coords:
        return (0.0, 0.0)
    lon = sum(pt[0] for pt in coords) / len(coords)
    lat = sum(pt[1] for pt in coords) / len(coords)
    return (lon, lat)


def _approx_km(p1: tuple[float, float], p2: tuple[float, float]) -> float:
    # Local equirectangular approximation around Harbin lat ~45.74 deg
    dx = (p1[0] - p2[0]) * 111.32 * math.cos(math.radians(45.74))
    dy = (p1[1] - p2[1]) * 111.32
    return round(math.hypot(dx, dy), 3)


class ToolRegistry:
    """Executes domain tools with Pydantic validation, structured error hints, and MCP/OpenAI schema export."""

    def __init__(self, state: dict, roads_geojson: dict, retriever: HybridKnowledgeRetriever):
        self.state = state
        self.roads_geojson = roads_geojson
        self.retriever = retriever
        self._road_props = {
            f["properties"]["road_id"]: f["properties"]
            for f in roads_geojson.get("features", [])
        }
        self._centroids = {
            f["properties"]["road_id"]: _road_centroid(f)
            for f in roads_geojson.get("features", [])
        }
        self._specs: dict[str, ToolSpec] = {}
        self._register_defaults()

    def _register_defaults(self) -> None:
        specs = [
            ToolSpec(
                name="get_road_evidence",
                description="查询指定路段的路面温度与干湿状态观测证据（含 valid/missing/stale/conflict 状态与来源）",
                args_model=GetRoadEvidenceArgs,
                handler=self._get_road_evidence,
            ),
            ToolSpec(
                name="query_nearby_roads",
                description="当目标路段证据缺失、过期或冲突时，基于路网空间距离主动查询相邻路段的实测路温与风险状态",
                args_model=QueryNearbyRoadsArgs,
                handler=self._query_nearby_roads,
            ),
            ToolSpec(
                name="evaluate_risk_guardrail",
                description="调用确定性安全规则引擎(risk_engine)核验指定路段的权威风险等级、理由与提前核查标志",
                args_model=EvaluateRiskGuardrailArgs,
                handler=self._evaluate_risk_guardrail,
            ),
            ToolSpec(
                name="search_ice_sop_rag",
                description="基于混合检索(BM25 + 向量相似度 + RRF 重排)检索冬季除冰应急规范与历史结冰案例并给出引用编号",
                args_model=SearchIceSopRagArgs,
                handler=self._search_ice_sop_rag,
            ),
            ToolSpec(
                name="get_dispatch_queue_status",
                description="查询当前核查队列排序、活跃派工案件(inspection_cases)与 30 分钟防重复派单冷却状态",
                args_model=GetDispatchQueueStatusArgs,
                handler=self._get_dispatch_queue_status,
            ),
        ]
        self._specs = {s.name: s for s in specs}

    def list_openai_tools(self) -> list[dict[str, Any]]:
        return [
            {
                "type": "function",
                "function": {
                    "name": spec.name,
                    "description": spec.description,
                    "parameters": spec.args_model.model_json_schema(),
                },
            }
            for spec in self._specs.values()
        ]

    def list_mcp_tools(self) -> list[dict[str, Any]]:
        return [
            {
                "name": spec.name,
                "description": spec.description,
                "inputSchema": spec.args_model.model_json_schema(),
            }
            for spec in self._specs.values()
        ]

    def execute(self, tool_name: str, raw_args: dict[str, Any] | str | None) -> dict[str, Any]:
        spec = self._specs.get(tool_name)
        if spec is None:
            return {
                "ok": False,
                "error_type": "unknown_tool",
                "detail": f"未知工具: {tool_name}",
                "hint": f"可用工具包括: {', '.join(self._specs.keys())}",
            }

        if isinstance(raw_args, str):
            try:
                parsed_args = json.loads(raw_args) if raw_args.strip() else {}
            except json.JSONDecodeError as exc:
                return {
                    "ok": False,
                    "error_type": "validation_error",
                    "detail": f"JSON 解析失败: {exc}",
                    "hint": "请提供合法 JSON 对象作为工具参数",
                }
        elif isinstance(raw_args, dict):
            parsed_args = raw_args
        elif raw_args is None:
            parsed_args = {}
        else:
            return {
                "ok": False,
                "error_type": "validation_error",
                "detail": "工具参数必须为 JSON 对象",
                "hint": "请传入字典格式参数",
            }

        try:
            validated = spec.args_model.model_validate(parsed_args)
        except ValidationError as exc:
            return {
                "ok": False,
                "error_type": "validation_error",
                "detail": str(exc),
                "hint": f"请检查参数 Schema，road_id 须匹配 R01..R06，多余字段将被拒绝。Schema={spec.args_model.model_json_schema()}",
            }

        return spec.handler(validated)

    def _risk_map(self) -> dict[str, dict]:
        risks = self.state.get("assessment", {}).get("risks", [])
        return {r["road_id"]: r for r in risks}

    def _get_road_evidence(self, args: GetRoadEvidenceArgs) -> dict[str, Any]:
        risk = self._risk_map().get(args.road_id)
        if risk is None:
            return {"ok": False, "error_type": "not_found", "detail": f"未找到路段 {args.road_id}"}
        props = self._road_props.get(args.road_id, {})
        evidence = risk["evidence"]
        temp_ev = evidence["surface_temperature_c"]
        wet_ev = evidence["surface_wet"]
        return {
            "ok": True,
            "road_id": args.road_id,
            "name": props.get("name", args.road_id),
            "road_type": props.get("road_type", "未知"),
            "priority_site": bool(props.get("priority_site", False)),
            "as_of": risk["as_of"],
            "evidence_status": risk["evidence_status"],
            "surface_temperature_c": {
                "state": temp_ev["state"],
                "value": temp_ev["value"],
                "sources": temp_ev["sources"],
            },
            "surface_wet": {
                "state": wet_ev["state"],
                "value": wet_ev["value"],
                "sources": wet_ev["sources"],
            },
            "data_issues": risk["data_issues"],
            "surface_forecast": risk.get("surface_forecast"),
        }

    def _query_nearby_roads(self, args: QueryNearbyRoadsArgs) -> dict[str, Any]:
        anchor = self._centroids.get(args.road_id)
        if anchor is None:
            return {"ok": False, "error_type": "not_found", "detail": f"路段 {args.road_id} 无空间坐标"}
        risk_map = self._risk_map()
        neighbors = []
        for other_id, centroid in self._centroids.items():
            if other_id == args.road_id:
                continue
            risk = risk_map.get(other_id, {})
            props = self._road_props.get(other_id, {})
            ev = risk.get("evidence", {})
            neighbors.append({
                "road_id": other_id,
                "name": props.get("name", other_id),
                "road_type": props.get("road_type", "未知"),
                "distance_km": _approx_km(anchor, centroid),
                "risk_level": risk.get("risk_level", "unknown"),
                "evidence_status": risk.get("evidence_status", "insufficient"),
                "surface_temperature_c": ev.get("surface_temperature_c", {}).get("value"),
                "surface_wet": ev.get("surface_wet", {}).get("value"),
                "temp_state": ev.get("surface_temperature_c", {}).get("state", "missing"),
                "wet_state": ev.get("surface_wet", {}).get("state", "missing"),
            })
        neighbors.sort(key=lambda item: item["distance_km"])
        return {
            "ok": True,
            "anchor_road_id": args.road_id,
            "neighbors": neighbors[: args.max_neighbors],
        }

    def _evaluate_risk_guardrail(self, args: EvaluateRiskGuardrailArgs) -> dict[str, Any]:
        risk = self._risk_map().get(args.road_id)
        if risk is None:
            return {"ok": False, "error_type": "not_found", "detail": f"未找到路段 {args.road_id}"}
        return {
            "ok": True,
            "road_id": args.road_id,
            "rule_version": risk.get("rule_version", "0.4.1"),
            "risk_level": risk["risk_level"],
            "evidence_status": risk["evidence_status"],
            "advance_check": bool(risk.get("advance_check", False)),
            "reasons": risk.get("reasons", []),
            "suggestion": risk.get("suggestion", ""),
            "data_issues": risk.get("data_issues", []),
            "surface_forecast": risk.get("surface_forecast"),
        }

    def _search_ice_sop_rag(self, args: SearchIceSopRagArgs) -> dict[str, Any]:
        hits = self.retriever.search(
            query=args.query,
            risk_level=args.risk_level,
            evidence_state=args.evidence_state,
            top_k=args.top_k,
        )
        return {
            "ok": True,
            "query": args.query,
            "hit_count": len(hits),
            "hits": hits,
        }

    def _get_dispatch_queue_status(self, args: GetDispatchQueueStatusArgs) -> dict[str, Any]:
        queue = self.state.get("assessment", {}).get("inspection_queue", [])
        active_map = self.state.get("active_inspections", {})
        cases = self.state.get("inspection_cases", {})

        filtered_queue = [t for t in queue if args.road_id is None or t["road_id"] == args.road_id]
        active_cases = []
        for rid, cid in active_map.items():
            if args.road_id is not None and rid != args.road_id:
                continue
            case = cases.get(cid)
            if case:
                active_cases.append({
                    "case_id": cid,
                    "road_id": rid,
                    "issued_at": case["issued_at"],
                    "task_kind": case["task"]["kind"],
                    "priority": case["task"]["priority"],
                    "has_receipt": case.get("receipt") is not None,
                    "cooldown_seconds": 1800,
                })
        return {
            "ok": True,
            "as_of": self.state.get("as_of"),
            "queue_length": len(filtered_queue),
            "inspection_queue": filtered_queue,
            "active_cases": active_cases,
        }
