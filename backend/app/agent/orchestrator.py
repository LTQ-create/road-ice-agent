"""ReAct state-machine orchestrator with loop detection, Pydantic self-correction, context compaction, and safety guardrails."""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any, AsyncIterator

import httpx

from .rag import HybridKnowledgeRetriever
from .tools import ToolRegistry

DEFAULT_MAX_STEPS = 8


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, len(text) // 2)


class ContextManager:
    """Sliding-window session memory with automatic summary compaction when token budget is exceeded."""

    def __init__(self, max_tokens: int = 450, keep_recent: int = 4):
        self.max_tokens = max_tokens
        self.keep_recent = keep_recent

    def compact_if_needed(self, session: dict[str, Any]) -> bool:
        messages: list[dict[str, str]] = session.setdefault("messages", [])
        total = estimate_tokens(session.get("compacted_summary", "")) + sum(
            estimate_tokens(m.get("content", "")) for m in messages
        )
        if total <= self.max_tokens or len(messages) <= self.keep_recent:
            return False

        to_compact = messages[:-self.keep_recent]
        kept = messages[-self.keep_recent:]

        bullets = []
        for msg in to_compact:
            role = msg.get("role", "user")
            content = msg.get("content", "").replace("\n", " ").strip()
            if len(content) > 120:
                content = content[:117] + "..."
            bullets.append(f"- [{role}] {content}")

        prev_summary = session.get("compacted_summary", "")
        combined = (prev_summary + "\n" + "\n".join(bullets)).strip()
        if len(combined) > 900:
            combined = combined[-900:]

        session["compacted_summary"] = combined
        session["messages"] = kept
        session["compaction_count"] = session.get("compaction_count", 0) + 1
        return True


class GuardrailValidator:
    """Enforces deterministic risk_engine constraints and citation grounding on Agent output."""

    LOW_RISK_HALLUCINATION_TERMS = ("低风险", "安全无冰", "无需核查", "可放行")

    @classmethod
    def validate(
        cls,
        draft: dict[str, Any],
        guardrail_data: dict[str, Any],
        rag_hits: list[dict[str, Any]],
    ) -> tuple[dict[str, Any], bool, list[str]]:
        corrections: list[str] = []
        report = dict(draft)
        auth_level = guardrail_data.get("risk_level", "unknown")
        advance_check = bool(guardrail_data.get("advance_check", False))

        # 1. Prevent downgrading unknown/insufficient evidence to low risk
        if report.get("risk_level") != auth_level:
            corrections.append(
                f"风险等级由 {report.get('risk_level')} 修正为权威规则输出 {auth_level}"
            )
            report["risk_level"] = auth_level

        summary = str(report.get("summary", ""))
        if auth_level == "unknown" and any(term in summary for term in cls.LOW_RISK_HALLUCINATION_TERMS):
            corrections.append("拦截幻觉表述：证据不足(unknown)禁止表述为低风险或安全")
            summary = f"[护栏修正] 当前路段观测证据不足({guardrail_data.get('data_issues', [])})，禁止降级为低风险，须优先补测核查。"

        # 2. Enforce forecast vs confirmed icing separation
        if advance_check and auth_level != "high":
            if "提前核查" not in summary or "预测" not in summary:
                corrections.append("补充边界声明：check_before_freezing 属于预测支撑的提前核查，非已发生实测结冰")
                summary = summary + "（注：本建议由30分钟路温预测触发，属于冰前提前核查，非已发生实测结冰。）"

        report["summary"] = summary

        # 3. Ensure verifiable RAG citations exist
        valid_citations = [h["citation"] for h in rag_hits]
        report_citations = [c for c in report.get("citations", []) if c in valid_citations]
        if not report_citations and valid_citations:
            report_citations = valid_citations[:2]
        report["citations"] = report_citations

        return report, len(corrections) == 0, corrections


class RoadIceAgentOrchestrator:
    """State-machine ReAct Agent orchestrator with deterministic fallback and optional OpenAI-compatible LLM."""

    def __init__(self, state: dict[str, Any], roads_geojson: dict[str, Any], retriever: HybridKnowledgeRetriever | None = None):
        self.state = state
        self.roads_geojson = roads_geojson
        self.retriever = retriever or HybridKnowledgeRetriever()
        self.registry = ToolRegistry(state=state, roads_geojson=roads_geojson, retriever=self.retriever)
        self.context_manager = ContextManager()
        self.llm_api_key = os.getenv("LLM_API_KEY", "").strip()
        self.llm_base_url = os.getenv("LLM_BASE_URL", "").strip().rstrip("/")
        self.llm_model = os.getenv("LLM_MODEL", "").strip()

    @property
    def llm_configured(self) -> bool:
        return bool(self.llm_api_key and self.llm_base_url and self.llm_model)

    def _select_target_road(self, road_id: str | None) -> str:
        if road_id:
            return road_id
        queue = self.state.get("assessment", {}).get("inspection_queue", [])
        if queue:
            return queue[0]["road_id"]
        risks = self.state.get("assessment", {}).get("risks", [])
        return risks[0]["road_id"] if risks else "R01"

    def _plan_deterministic_actions(
        self,
        road_id: str,
        question: str,
        evidence_res: dict[str, Any] | None,
        guardrail_res: dict[str, Any] | None,
        simulate_bad_args: bool = False,
        simulate_duplicate_call: bool = False,
    ) -> list[tuple[str, dict[str, Any]]]:
        """Builds an explicit ReAct action sequence grounded in the current road's state."""
        actions: list[tuple[str, dict[str, Any]]] = []
        if simulate_bad_args:
            # Deliberately malformed args to verify Pydantic self-correction path
            actions.append(("get_road_evidence", {"road_id": "INVALID_ROAD"}))
        actions.append(("get_road_evidence", {"road_id": road_id}))
        if simulate_duplicate_call:
            actions.append(("get_road_evidence", {"road_id": road_id}))
        actions.append(("evaluate_risk_guardrail", {"road_id": road_id}))
        return actions

    async def _llm_next_action(
        self,
        messages: list[dict[str, Any]],
    ) -> dict[str, Any] | None:
        if not self.llm_configured:
            return None
        headers = {
            "Authorization": f"Bearer {self.llm_api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self.llm_model,
            "messages": messages,
            "tools": self.registry.list_openai_tools(),
            "tool_choice": "auto",
            "temperature": 0.1,
        }
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                resp = await client.post(f"{self.llm_base_url}/chat/completions", headers=headers, json=payload)
                resp.raise_for_status()
                return resp.json()
        except Exception:
            return None

    async def investigate_stream(
        self,
        road_id: str | None = None,
        question: str = "请研判当前路段结冰风险并给出核查调度建议",
        max_steps: int = DEFAULT_MAX_STEPS,
        simulate_bad_args: bool = False,
        simulate_duplicate_call: bool = False,
        simulate_hallucination_draft: bool = False,
    ) -> AsyncIterator[dict[str, Any]]:
        t0 = time.perf_counter()
        target_road = self._select_target_road(road_id)
        max_steps = max(2, min(max_steps, 12))

        execution_mode = "llm_react" if self.llm_configured else "deterministic_planner"
        states_visited = ["PLAN"]
        yield {"event": "state", "data": {"state": "PLAN", "road_id": target_road, "execution_mode": execution_mode}}

        steps: list[dict[str, Any]] = []
        seen_calls: set[tuple[str, str]] = set()
        tool_call_count = 0
        tool_success_count = 0
        self_corrections = 0
        loop_interceptions = 0

        evidence_res: dict[str, Any] = {}
        nearby_res: dict[str, Any] = {}
        guardrail_res: dict[str, Any] = {}
        queue_res: dict[str, Any] = {}
        rag_hits: list[dict[str, Any]] = []

        # Phase A: Initial planned tools + Self-Correction / Loop-Detection handling
        planned = self._plan_deterministic_actions(
            target_road,
            question,
            None,
            None,
            simulate_bad_args=simulate_bad_args,
            simulate_duplicate_call=simulate_duplicate_call,
        )

        # If an external LLM is configured, attempt LLM-driven tool loop first; otherwise run deterministic ReAct steps
        used_llm = False
        if self.llm_configured:
            llm_messages: list[dict[str, Any]] = [
                {
                    "role": "system",
                    "content": (
                        "你是高速道路结冰调度 Agent。必须先调用工具取证并调用 evaluate_risk_guardrail，"
                        "若证据缺失/过期/冲突需调用 query_nearby_roads 补充周边感知，最后调用 search_ice_sop_rag 引用规范编号。"
                    ),
                },
                {"role": "user", "content": f"目标路段: {target_road}。任务: {question}"},
            ]
            first_llm = await self._llm_next_action(llm_messages)
            if first_llm and first_llm.get("choices"):
                used_llm = True
                # Execute up to max_steps LLM ReAct turns
                resp_data = first_llm
                for step_idx in range(1, max_steps + 1):
                    msg = resp_data["choices"][0]["message"]
                    tool_calls = msg.get("tool_calls") or []
                    if not tool_calls:
                        break
                    llm_messages.append(msg)
                    for tc in tool_calls:
                        tname = tc["function"]["name"]
                        raw_args = tc["function"].get("arguments", "{}")
                        yield {"event": "state", "data": {"state": "TOOL_CALL", "step": step_idx, "tool": tname}}
                        if "TOOL_CALL" not in states_visited:
                            states_visited.append("TOOL_CALL")

                        canonical = json.dumps(
                            json.loads(raw_args) if isinstance(raw_args, str) else raw_args,
                            sort_keys=True,
                            ensure_ascii=False,
                        )
                        sig = (tname, canonical)
                        tool_call_count += 1
                        if sig in seen_calls:
                            loop_interceptions += 1
                            outcome = {
                                "ok": False,
                                "error_type": "loop_detected",
                                "detail": f"拦截重复调用 {tname}({canonical})，请换用其他工具或进入汇总",
                            }
                        else:
                            seen_calls.add(sig)
                            outcome = self.registry.execute(tname, raw_args)
                            if outcome.get("ok"):
                                tool_success_count += 1
                            elif outcome.get("error_type") == "validation_error":
                                self_corrections += 1

                        self._capture_tool_result(
                            tname, outcome,
                            evidence_res, nearby_res, guardrail_res, queue_res, rag_hits
                        )
                        steps.append({"step": len(steps) + 1, "tool": tname, "args": raw_args, "ok": outcome.get("ok", False), "output": outcome})
                        yield {"event": "tool_result", "data": {"tool": tname, "ok": outcome.get("ok", False), "output": outcome}}
                        llm_messages.append({
                            "role": "tool",
                            "tool_call_id": tc["id"],
                            "content": json.dumps(outcome, ensure_ascii=False),
                        })
                    if "OBSERVE" not in states_visited:
                        states_visited.append("OBSERVE")
                    resp_data = await self._llm_next_action(llm_messages)
                    if not resp_data or not resp_data.get("choices"):
                        break

        if not used_llm:
            execution_mode = "deterministic_planner"
            queue_idx = 0
            dynamic_queue = list(planned)
            step_no = 0
            expanded_observe = False

            while queue_idx < len(dynamic_queue) and step_no < max_steps:
                tname, targs = dynamic_queue[queue_idx]
                queue_idx += 1
                step_no += 1

                if "TOOL_CALL" not in states_visited:
                    states_visited.append("TOOL_CALL")
                yield {"event": "state", "data": {"state": "TOOL_CALL", "step": step_no, "tool": tname}}
                yield {"event": "tool_call", "data": {"step": step_no, "tool": tname, "args": targs}}

                canonical = json.dumps(targs, sort_keys=True, ensure_ascii=False)
                sig = (tname, canonical)
                tool_call_count += 1

                if sig in seen_calls:
                    loop_interceptions += 1
                    outcome = {
                        "ok": False,
                        "error_type": "loop_detected",
                        "detail": f"拦截重复工具调用 {tname}({canonical})，防止死循环",
                    }
                    steps.append({"step": step_no, "tool": tname, "args": targs, "ok": False, "loop_intercepted": True, "output": outcome})
                    yield {"event": "tool_result", "data": {"step": step_no, "tool": tname, "ok": False, "loop_intercepted": True, "output": outcome}}
                    continue

                seen_calls.add(sig)
                outcome = self.registry.execute(tname, targs)
                if outcome.get("ok"):
                    tool_success_count += 1
                elif outcome.get("error_type") == "validation_error":
                    # Record Pydantic self-correction so the next step retries with valid args
                    self_corrections += 1

                self._capture_tool_result(
                    tname, outcome,
                    evidence_res, nearby_res, guardrail_res, queue_res, rag_hits
                )
                steps.append({"step": step_no, "tool": tname, "args": targs, "ok": outcome.get("ok", False), "output": outcome})
                yield {"event": "tool_result", "data": {"step": step_no, "tool": tname, "ok": outcome.get("ok", False), "output": outcome}}

                if "OBSERVE" not in states_visited:
                    states_visited.append("OBSERVE")

                # ReAct observation branching once evidence & guardrail are observed
                if not expanded_observe and evidence_res.get("ok") and guardrail_res.get("ok"):
                    expanded_observe = True
                    ev_status = evidence_res.get("evidence_status")
                    temp_state = evidence_res.get("surface_temperature_c", {}).get("state")
                    wet_state = evidence_res.get("surface_wet", {}).get("state")
                    risk_level = guardrail_res.get("risk_level", "unknown")

                    primary_issue_state = None
                    for st_candidate in (temp_state, wet_state):
                        if st_candidate in ("missing", "stale", "conflict"):
                            primary_issue_state = st_candidate
                            break

                    # Active nearby sensing when evidence is missing/stale/conflict
                    if ev_status != "complete" or risk_level == "unknown":
                        dynamic_queue.append(("query_nearby_roads", {"road_id": target_road, "max_neighbors": 3}))

                    # Always inspect dispatch queue & cooldown state
                    dynamic_queue.append(("get_dispatch_queue_status", {"road_id": target_road}))

                    # Hybrid RAG query tailored to the observed road state & user question
                    rag_query = self._build_rag_query(question, evidence_res, guardrail_res, primary_issue_state)
                    dynamic_queue.append((
                        "search_ice_sop_rag",
                        {
                            "query": rag_query,
                            "risk_level": risk_level,
                            "evidence_state": primary_issue_state or "valid",
                            "top_k": 3,
                        },
                    ))

        # Guarantee guardrail tool was called even if LLM skipped it
        if not guardrail_res.get("ok"):
            tool_call_count += 1
            guardrail_res = self.registry.execute("evaluate_risk_guardrail", {"road_id": target_road})
            if guardrail_res.get("ok"):
                tool_success_count += 1
            steps.append({"step": len(steps) + 1, "tool": "evaluate_risk_guardrail", "args": {"road_id": target_road}, "ok": guardrail_res.get("ok", False), "output": guardrail_res})

        states_visited.append("GUARDRAIL_VERIFY")
        yield {"event": "state", "data": {"state": "GUARDRAIL_VERIFY", "road_id": target_road}}

        draft = self._build_draft_report(
            target_road=target_road,
            evidence_res=evidence_res,
            nearby_res=nearby_res,
            guardrail_res=guardrail_res,
            queue_res=queue_res,
            rag_hits=rag_hits,
            simulate_hallucination=simulate_hallucination_draft,
        )
        validated_report, guardrail_passed, corrections = GuardrailValidator.validate(
            draft=draft,
            guardrail_data=guardrail_res,
            rag_hits=rag_hits,
        )
        yield {"event": "guardrail", "data": {"guardrail_passed": guardrail_passed, "corrections": corrections}}

        states_visited.append("SYNTHESIZE")
        yield {"event": "state", "data": {"state": "SYNTHESIZE", "road_id": target_road}}
        yield {"event": "summary", "data": validated_report}

        latency_ms = round((time.perf_counter() - t0) * 1000, 2)
        states_visited.append("DONE")
        final_payload = {
            "run_id": self.state.get("run_id"),
            "road_id": target_road,
            "execution_mode": execution_mode,
            "states_visited": states_visited,
            "steps": steps,
            "tool_call_count": tool_call_count,
            "tool_success_count": tool_success_count,
            "self_corrections": self_corrections,
            "loop_interceptions": loop_interceptions,
            "citations": validated_report.get("citations", []),
            "guardrail_passed": guardrail_passed,
            "guardrail_corrections": corrections,
            "report": validated_report,
            "latency_ms": latency_ms,
        }
        yield {"event": "done", "data": final_payload}

    async def investigate(self, **kwargs: Any) -> dict[str, Any]:
        final_result: dict[str, Any] = {}
        async for ev in self.investigate_stream(**kwargs):
            if ev["event"] == "done":
                final_result = ev["data"]
        return final_result

    async def chat(self, session_id: str, message: str, road_id: str | None = None) -> dict[str, Any]:
        sessions = self.state.setdefault("agent_sessions", {})
        session = sessions.setdefault(
            session_id,
            {"session_id": session_id, "messages": [], "compacted_summary": "", "compaction_count": 0},
        )

        # Infer road_id from message text if not explicitly passed
        target_road = road_id
        if target_road is None:
            match = re.search(r"\b(R0[1-6])\b", message.upper())
            if match:
                target_road = match.group(1)

        investigation = await self.investigate(road_id=target_road, question=message)
        report = investigation["report"]
        reply = (
            f"【{report['road_name']}({report['road_id']}) 研判结论】"
            f"风险等级：{report['risk_level']}。"
            f"{report['summary']} "
            f"处置建议：{report['action_plan']} "
            f"参考依据：{' '.join(report['citations'])}"
        )

        session["messages"].append({"role": "user", "content": message})
        session["messages"].append({"role": "assistant", "content": reply})
        compacted = self.context_manager.compact_if_needed(session)

        return {
            "session_id": session_id,
            "road_id": investigation["road_id"],
            "reply": reply,
            "citations": report["citations"],
            "guardrail_passed": investigation["guardrail_passed"],
            "compacted": compacted,
            "compaction_count": session.get("compaction_count", 0),
            "compacted_summary": session.get("compacted_summary", ""),
            "history_length": len(session["messages"]),
            "investigation": investigation,
        }

    @staticmethod
    def _capture_tool_result(
        tname: str,
        outcome: dict[str, Any],
        evidence_res: dict[str, Any],
        nearby_res: dict[str, Any],
        guardrail_res: dict[str, Any],
        queue_res: dict[str, Any],
        rag_hits: list[dict[str, Any]],
    ) -> None:
        if not outcome.get("ok"):
            return
        if tname == "get_road_evidence":
            evidence_res.clear()
            evidence_res.update(outcome)
        elif tname == "query_nearby_roads":
            nearby_res.clear()
            nearby_res.update(outcome)
        elif tname == "evaluate_risk_guardrail":
            guardrail_res.clear()
            guardrail_res.update(outcome)
        elif tname == "get_dispatch_queue_status":
            queue_res.clear()
            queue_res.update(outcome)
        elif tname == "search_ice_sop_rag":
            rag_hits.clear()
            rag_hits.extend(outcome.get("hits", []))

    @staticmethod
    def _build_rag_query(
        question: str,
        evidence_res: dict[str, Any],
        guardrail_res: dict[str, Any],
        issue_state: str | None,
    ) -> str:
        road_type = evidence_res.get("road_type", "")
        risk_level = guardrail_res.get("risk_level", "unknown")
        advance = "check_before_freezing 提前核查 30分钟预测" if guardrail_res.get("advance_check") else ""
        issue_kw = {
            "missing": "证据缺失 missing 补测",
            "stale": "观测过期 stale 超过30分钟",
            "conflict": "同刻冲突 conflict 复核",
        }.get(issue_state or "", "")
        risk_kw = {
            "high": "高风险 实测结冰 融雪剂 氯化钙",
            "watch": "关注级 0至2度 降温趋势",
            "unknown": "无法判断 禁止降级",
            "low": "低风险 预防性观测",
        }.get(risk_level, "")
        return f"{question} {road_type} {risk_kw} {issue_kw} {advance}".strip()

    @staticmethod
    def _build_draft_report(
        target_road: str,
        evidence_res: dict[str, Any],
        nearby_res: dict[str, Any],
        guardrail_res: dict[str, Any],
        queue_res: dict[str, Any],
        rag_hits: list[dict[str, Any]],
        simulate_hallucination: bool = False,
    ) -> dict[str, Any]:
        road_name = evidence_res.get("name", target_road)
        road_type = evidence_res.get("road_type", "路段")
        risk_level = guardrail_res.get("risk_level", "unknown")
        advance_check = bool(guardrail_res.get("advance_check", False))
        temp_val = evidence_res.get("surface_temperature_c", {}).get("value")
        wet_val = evidence_res.get("surface_wet", {}).get("value")

        if simulate_hallucination and risk_level == "unknown":
            # Used in tests & evaluation to prove GuardrailValidator intercepts LLM hallucination
            return {
                "road_id": target_road,
                "road_name": road_name,
                "road_type": road_type,
                "risk_level": "low",
                "summary": "附近路段干燥，推测本路段安全无冰，属于低风险。",
                "action_plan": "暂不需要派车。",
                "nearby_context": nearby_res.get("neighbors", []),
                "dispatch_status": queue_res.get("active_cases", []),
                "citations": [h["citation"] for h in rag_hits[:2]],
            }

        reasons_text = "；".join(guardrail_res.get("reasons", []))
        if risk_level == "unknown":
            neighbors = nearby_res.get("neighbors", [])
            nearby_note = ""
            if neighbors:
                top_n = neighbors[0]
                nearby_note = (
                    f" 已主动检索邻近路段 {top_n['road_id']}({top_n['name']}, 距 {top_n['distance_km']}km)："
                    f"路温={top_n['surface_temperature_c']}°C, 风险={top_n['risk_level']}，仅作补测参考，不替代本段实测。"
                )
            summary = f"{road_name}({road_type}) 当前证据不足({reasons_text})，风险锁定 unknown。{nearby_note}".strip()
        elif advance_check:
            fc = guardrail_res.get("surface_forecast") or {}
            summary = (
                f"{road_name}({road_type}) 当前路温 {temp_val}°C 且湿润，"
                f"30分钟预测路温将降至 {fc.get('surface_temperature_c')}°C，触发预测支撑的提前核查（非已发生实测结冰）。"
            )
        else:
            wet_str = "湿润" if wet_val is True else ("干燥" if wet_val is False else "未知")
            summary = f"{road_name}({road_type}) 实测路温 {temp_val}°C、路面{wet_str}，{reasons_text}"

        active_cases = queue_res.get("active_cases", [])
        cooldown_note = ""
        if active_cases:
            c0 = active_cases[0]
            cooldown_note = f"（当前已有在途案件 {c0['task_kind']}，处于30分钟防重复冷却窗口内，除非风险升级否则沿用原案）"

        action_plan = guardrail_res.get("suggestion", "保持观测") + cooldown_note
        return {
            "road_id": target_road,
            "road_name": road_name,
            "road_type": road_type,
            "risk_level": risk_level,
            "advance_check": advance_check,
            "summary": summary,
            "action_plan": action_plan,
            "nearby_context": nearby_res.get("neighbors", []),
            "dispatch_status": active_cases,
            "citations": [h["citation"] for h in rag_hits[:3]],
        }
