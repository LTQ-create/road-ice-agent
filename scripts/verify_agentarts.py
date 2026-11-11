"""Real cloud acceptance. No credentials or URLs are written to evidence."""
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.app.agentarts import AgentArts, utc_now
from backend.app.config import load_settings


async def verify():
    settings = load_settings()
    destination = ROOT / "artifacts/cloud-verification.json"
    destination.parent.mkdir(parents=True, exist_ok=True)
    evidence = {"checked_at": utc_now(), "kind": "real_cloud_acceptance", "status": "blocked", "cases": []}
    if not settings.cloud_configured:
        evidence["reason"] = "缺少调用URL、API Key、工作流版本或模型ID；未发出云请求。"
    else:
        provider = AgentArts(settings)
        for name, temperature, wet in [("low", 3.0, True), ("watch", 1.0, True), ("high", -1.0, True), ("unknown", None, None)]:
            observations = [] if temperature is None else [{
                "id": "cloud-probe-" + name, "road_id": "R01", "observed_at": "2026-01-15T22:00:00Z",
                "observed_at_s": 1768514400, "surface_temperature_c": temperature, "surface_wet": wet,
                "source_kind": "mobile", "source_label": "模拟云端验收样例", "simulated": True,
            }]
            from datetime import datetime
            stamp = datetime.fromisoformat("2026-01-15T22:00:00+00:00").timestamp()
            for observation in observations:
                observation["observed_at_s"] = stamp
            payload = {"roads": [{"road_id": "R01"}], "observations": observations, "as_of": "2026-01-15T22:00:00Z", "as_of_s": stamp}
            result, explanation, status = await provider.evaluate(payload, "cloud-acceptance-" + name)
            evidence["cases"].append({"name": name, "passed": status["mode"] == "agentarts" and result["risks"][0]["risk_level"] == name, "execution": status, "input": payload, "result": result, "explanation": explanation})
        evidence["status"] = "passed" if all(case["passed"] for case in evidence["cases"]) else "failed"
    destination.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"status": evidence["status"], "reason": evidence.get("reason"), "evidence": str(destination)}, ensure_ascii=False))
    return 0 if evidence["status"] == "passed" else 2


if __name__ == "__main__":
    sys.exit(asyncio.run(verify()))
