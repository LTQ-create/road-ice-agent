import asyncio
import copy
import json
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .agentarts import AgentArts, utc_now
from .config import ROOT, Settings, load_settings
from .schemas import EvaluateRequest, Observation
from .storage import Store


def iso_utc(value: datetime):
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def normalize_observation(observation: Observation):
    result = observation.model_dump(mode="json")
    result.update({
        "id": str(uuid4()),
        "observed_at": iso_utc(observation.observed_at),
        "observed_at_s": observation.observed_at.timestamp(),
    })
    return result


def add_events(state: dict, previous: dict, result: dict, evaluation: dict):
    old_levels = {risk["road_id"]: risk["risk_level"] for risk in previous.get("risks", [])}
    ranks = {"low": 0, "watch": 1, "high": 2}
    for risk in result["risks"]:
        old = old_levels.get(risk["road_id"])
        level = risk["risk_level"]
        if old == level or (old is None and level in ("low", "unknown")):
            continue
        if level == "unknown":
            kind, title = "evidence_lost", "观测证据失效，需重新核查"
        elif old == "unknown":
            kind, title = "evidence_restored", "补充观测后恢复判断"
        elif old is None:
            kind, title = "raised", "首次触发风险提示"
        elif level == "low":
            kind, title = "cleared", "风险提示降至低风险"
        elif ranks[level] > ranks[old]:
            kind, title = "increased", "风险等级上升"
        else:
            kind, title = "decreased", "风险等级下降"
        state["events"].append({
            "event_id": str(uuid4()),
            "evaluation_id": evaluation["evaluation_id"],
            "road_id": risk["road_id"],
            "generated_at": evaluation["generated_at"],
            "as_of": result["as_of"],
            "event_type": kind,
            "title": title,
            "previous_level": old,
            "risk_level": level,
            "reasons": risk["reasons"],
            "evidence": risk["evidence"],
            "data_issues": risk["data_issues"],
            "suggestion": risk["suggestion"],
            "rule_version": result["rule_version"],
            "execution_mode": evaluation["execution"]["mode"],
            "simulated": True,
        })


def create_app(settings: Settings | None = None):
    settings = settings or load_settings()
    store = Store(settings.db_path)
    store.initialize()
    provider = AgentArts(settings)
    roads = json.loads((ROOT / "data" / "roads.geojson").read_text(encoding="utf-8"))
    scenarios = json.loads((ROOT / "data" / "scenarios.json").read_text(encoding="utf-8"))
    scenario_by_id = {scenario["id"]: scenario for scenario in scenarios}
    road_ids = {feature["properties"]["road_id"] for feature in roads["features"]}
    locks = defaultdict(asyncio.Lock)
    app = FastAPI(title="道路结冰预警 Agent · 模拟演示", version="0.1.0")
    app.state.provider = provider
    app.state.store = store

    async def apply_evaluation(state: dict, request: EvaluateRequest):
        as_of = request.as_of
        previous_time = datetime.fromisoformat(state["as_of"].replace("Z", "+00:00"))
        if as_of < previous_time:
            raise HTTPException(422, "评估时刻不能倒退；需要重放时请重置场景")
        new_observations = []
        for observation in request.observations:
            if observation.road_id not in road_ids:
                raise HTTPException(422, "观测 road_id 不属于示意路网")
            if observation.observed_at > as_of:
                raise HTTPException(422, "观测时间不能晚于评估时间")
            new_observations.append(normalize_observation(observation))
        if request.step_index is not None:
            if not state["step_index"] <= request.step_index <= state["step_index"] + 1:
                raise HTTPException(422, "请顺序执行演示步骤，或重置场景")
            if request.step_index >= len(state["scenario"]["steps"]):
                raise HTTPException(422, "演示步骤不存在")
        if request.mobile_position_index is not None and request.mobile_position_index >= len(roads["mobile_route"]):
            raise HTTPException(422, "车辆位置不在模拟轨迹内")

        # State is loaded as a fresh object. No write is committed before all
        # validation and calculation complete.
        state["observations"].extend(new_observations)
        payload = {
            "roads": [feature["properties"] for feature in roads["features"]],
            "observations": state["observations"],
            "as_of": iso_utc(as_of),
            "as_of_s": as_of.timestamp(),
        }
        result, explanation, execution = await provider.evaluate(payload, state["run_id"])
        previous = state.get("assessment", {})
        evaluation = {
            "evaluation_id": str(uuid4()),
            "generated_at": utc_now(),
            "execution": execution,
            "explanation": explanation,
        }
        add_events(state, previous, result, evaluation)
        state["assessment"] = result
        state["evaluation"] = evaluation
        state["as_of"] = iso_utc(as_of)
        if request.step_index is not None:
            state["step_index"] = request.step_index
        if request.mobile_position_index is not None:
            state["mobile_position_index"] = request.mobile_position_index
        if request.weather is not None:
            state["weather"] = request.weather.model_dump()
        state["history"].append({
            "evaluation_id": evaluation["evaluation_id"],
            "as_of": result["as_of"],
            "risk_levels": {risk["road_id"]: risk["risk_level"] for risk in result["risks"]},
            "metrics": result["metrics"],
            "execution_mode": execution["mode"],
        })
        store.save(state)
        return state

    @app.get("/api/health")
    def health():
        return {
            "status": "ok",
            "version": "0.1.0",
            "data_mode": "simulated",
            "cloud_configured": settings.cloud_configured,
            "last_cloud_call": provider.last_call,
        }

    @app.get("/api/scenarios")
    def list_scenarios():
        return {"scenarios": scenarios, "simulated": True}

    @app.post("/api/scenarios/{scenario_id}/runs", status_code=201)
    async def create_run(scenario_id: str):
        scenario = scenario_by_id.get(scenario_id)
        if scenario is None:
            raise HTTPException(404, "演示场景不存在")
        scenario = copy.deepcopy(scenario)
        initial = scenario.pop("initial_observations")
        step = scenario["steps"][0]
        state = {
            "run_id": str(uuid4()),
            "scenario_id": scenario_id,
            "scenario": scenario,
            "as_of": step["as_of"],
            "step_index": 0,
            "weather": {**step["weather"], "simulated": True},
            "roads": roads,
            "mobile_position_index": 0,
            "observations": [],
            "history": [],
            "events": [],
            "simulated": True,
        }
        request = EvaluateRequest.model_validate({"as_of": step["as_of"], "observations": initial})
        return await apply_evaluation(state, request)

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str):
        state = store.get(run_id)
        if state is None:
            raise HTTPException(404, "演示运行不存在")
        return state

    @app.post("/api/runs/{run_id}/evaluate")
    async def evaluate_run(run_id: str, request: EvaluateRequest):
        async with locks[run_id]:
            state = store.get(run_id)
            if state is None:
                raise HTTPException(404, "演示运行不存在")
            return await apply_evaluation(state, request)

    # The built SPA uses only tabs at /. API routes remain genuine JSON 404s.
    dist = ROOT / "frontend" / "dist"
    if (dist / "assets").exists():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

    @app.get("/", include_in_schema=False)
    def frontend():
        if (dist / "index.html").exists():
            return FileResponse(dist / "index.html")
        return {"message": "请在 frontend 中运行 npm ci 和 npm run build，或启动 Vite 开发服务器。", "docs": "/docs"}

    return app
