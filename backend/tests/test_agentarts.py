import asyncio
import json

import httpx
import pytest

from backend.app.agentarts import AgentArts, extract_output
from backend.app.config import Settings
from backend.app.risk_engine import main
from .conftest import make_payload


def test_sse_uses_structured_end_node_not_intermediate_prose():
    output = {"result": main(make_payload()), "explanation": "模拟建议", "workflow_version": "v1", "model_id": "model"}
    body = 'data: {"data":{"text":"中间解释"}}\n\n' + "data: " + json.dumps({"data": {"text": json.dumps(output)}}) + "\n\ndata: [DONE]\n\n"
    assert extract_output(body, "text/event-stream") == output


def test_sse_fragmented_end_node_json_is_reassembled():
    output = {"result": main(make_payload()), "explanation": "模拟建议", "workflow_version": "v1", "model_id": "model"}
    text = json.dumps(output)
    body = "data: " + json.dumps({"data": {"node_id": "llm", "text": "中间解释"}}) + "\n\n"
    for part in (text[:35], text[35:120], text[120:]):
        body += "data: " + json.dumps({"data": {"node_id": "end", "text": part}}) + "\n\n"
    assert extract_output(body, "text/event-stream") == output


@pytest.mark.parametrize("case", ["success", "wrong_rule", "wrong_version", "http_error", "timeout"])
def test_real_provider_adapter_with_mock_transport_is_not_live_acceptance(monkeypatch, tmp_path, case):
    payload = make_payload(-1)
    expected = main(payload)
    output = {"result": expected, "explanation": "按给定结果核查 R01", "workflow_version": "workflow-test", "model_id": "model-test"}
    if case == "wrong_rule":
        output["result"] = {**expected, "rule_version": "untrusted-version"}
    if case == "wrong_version":
        output["workflow_version"] = "different"
    actual_client = httpx.AsyncClient

    async def handle(request):
        assert request.headers["Authorization"] == "Bearer not-a-real-key"
        assert request.headers["x-hw-agentarts-session-id"] == "test-session"
        assert "snapshot" in json.loads(request.content)["inputs"]
        if case == "timeout":
            raise httpx.ReadTimeout("simulated timeout", request=request)
        if case == "http_error":
            return httpx.Response(503, json={"message": "not-a-real-key"})
        return httpx.Response(200, json={"data": {"text": json.dumps(output)}})

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: actual_client(transport=httpx.MockTransport(handle), **kwargs))
    provider = AgentArts(Settings(db_path=tmp_path / "unused.db", invoke_url="https://example.invalid/invoke", api_key="not-a-real-key", workflow_version="workflow-test", model_id="model-test"))
    result, _, status = asyncio.run(provider.evaluate(payload, "test-session"))
    assert result == expected
    assert status["mode"] == ("agentarts" if case == "success" else "local_rules")
    assert status["status"] == ("verified" if case == "success" else "failed")
    assert "not-a-real-key" not in json.dumps(status)


def test_unstructured_or_invented_model_prose_is_not_accepted():
    with pytest.raises(ValueError):
        extract_output(json.dumps({"data": {"text": "模型自称高风险"}}), "application/json")
