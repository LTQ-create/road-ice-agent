import json
from datetime import datetime, timezone
from urllib.parse import urlparse
from uuid import uuid4

import httpx

from .config import Settings
from .risk_engine import main as evaluate_rules


def utc_now():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def template_explanation(result: dict) -> str:
    counts = result["metrics"]["counts"]
    summary = (
        f"本次模拟评估：高风险 {counts['high']} 条、关注 {counts['watch']} 条、"
        f"低风险 {counts['low']} 条、无法判断 {counts['unknown']} 条。"
    )
    queue = result["inspection_queue"]
    if queue:
        first = queue[0]
        return summary + f"当前首项为 {first['road_id']}。{first['suggestion']}"
    return summary + "当前仍需保持例行观测。"


def extract_output(body: str, content_type: str) -> dict:
    """Accept a JSON workflow output or the final output event in an SSE stream.

    Never search for JSON inside prose: the end node must emit the declared
    envelope containing authoritative `result` and separate `explanation`.
    """
    candidates = []
    if "text/event-stream" in content_type:
        for event in body.replace("\r\n", "\n").split("\n\n"):
            data = "\n".join(line[5:].lstrip() for line in event.splitlines() if line.startswith("data:"))
            if data and data != "[DONE]":
                candidates.append(json.loads(data))
    else:
        candidates.append(json.loads(body))

    def envelope(value):
        if isinstance(value, dict) and isinstance(value.get("result"), dict):
            return value
        if isinstance(value, str):
            try:
                return envelope(json.loads(value))
            except (ValueError, TypeError):
                return None
        if isinstance(value, dict):
            # Published AgentArts runtime wraps end-node text in data.text.
            for key in ("outputs", "output", "data", "text", "output_json"):
                if key in value:
                    found = envelope(value[key])
                    if found is not None:
                        return found
        return None

    for candidate in reversed(candidates):
        found = envelope(candidate)
        if found is not None:
            return found
    # Some runtimes split the end-node JSON over multiple data.text events.
    # Group by node so intermediate LLM prose cannot contaminate that envelope.
    fragments = {}
    for candidate in candidates:
        data = candidate.get("data") if isinstance(candidate, dict) else None
        if isinstance(data, dict) and isinstance(data.get("text"), str):
            key = str(data.get("node_id", data.get("node_type", "output")))
            fragments.setdefault(key, []).append(data["text"])
    for parts in reversed(list(fragments.values())):
        found = envelope("".join(parts))
        if found is not None:
            return found
    raise ValueError("工作流结束节点未返回约定的结构化结果")


class AgentArts:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.last_call = {"status": "not_called", "message": "尚未进行真实华为云调用"}

    async def evaluate(self, payload: dict, session_id: str):
        local = evaluate_rules(payload)
        status = {
            "mode": "local_rules",
            "status": "not_configured",
            "message": "未配置 AgentArts 调用地址、凭证、工作流版本及模型 ID",
            "called_at": utc_now(),
            "workflow_version": None,
            "model_id": None,
            "request_id": None,
        }
        explanation = template_explanation(local)
        if self.settings.cloud_configured:
            request_id = str(uuid4())
            status.update({
                "status": "failed",
                "workflow_version": self.settings.workflow_version,
                "model_id": self.settings.model_id,
                "request_id": request_id,
            })
            try:
                if urlparse(self.settings.invoke_url).scheme != "https":
                    raise ValueError("云端调用地址必须使用 HTTPS")
                async with httpx.AsyncClient(timeout=self.settings.timeout_seconds, follow_redirects=False) as client:
                    response = await client.post(
                        self.settings.invoke_url,
                        headers={
                            "Authorization": "Bearer " + self.settings.api_key,
                            "x-hw-agentarts-session-id": session_id,
                            "X-Request-Id": request_id,
                            "X-Invoke-Mode": "published",
                        },
                        json={"inputs": {"snapshot": json.dumps(payload, ensure_ascii=False)}},
                    )
                    response.raise_for_status()
                output = extract_output(response.text, response.headers.get("content-type", ""))
                if output["result"] != local:
                    raise ValueError("云端规则结果与本地单一规则源码不一致")
                if output.get("workflow_version") != self.settings.workflow_version:
                    raise ValueError("云端工作流版本与本地配置不一致")
                if output.get("model_id") != self.settings.model_id:
                    raise ValueError("云端模型 ID 与本地配置不一致")
                if not isinstance(output.get("explanation"), str) or not output["explanation"].strip():
                    raise ValueError("云端未返回解释文本")
                explanation = output["explanation"].strip()
                status.update({"mode": "agentarts", "status": "verified", "message": "真实云端调用成功，规则结果与本地一致"})
            except httpx.TimeoutException:
                status["message"] = "AgentArts 调用超时，已使用本地相同规则"
            except httpx.HTTPStatusError as error:
                status["message"] = f"AgentArts HTTP {error.response.status_code}，已使用本地相同规则"
            except httpx.HTTPError:
                status["message"] = "AgentArts 网络调用失败，已使用本地相同规则"
            except (ValueError, KeyError, TypeError):
                # Keep URLs, provider response bodies and credentials out of UI/logs.
                status["message"] = "云端响应或版本校验失败，已使用本地相同规则；请核对工作流配置"
        self.last_call = status.copy()
        return local, explanation, status
