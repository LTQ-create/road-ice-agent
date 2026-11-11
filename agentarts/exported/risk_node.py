def main(args):
    import json
    def evaluate_snapshot(args):
        rule_version = "0.1.0"
        ttl_seconds = 1800
        as_of_s = args["as_of_s"]
        observations = args["observations"]
        fields = ["surface_temperature_c", "surface_wet"]
        field_names = {"surface_temperature_c": "路面温度", "surface_wet": "湿润状态"}
        for observation in observations:
            if observation["observed_at_s"] > as_of_s:
                raise ValueError("观测时间不能晚于评估时间")

        risks = []
        covered_count = 0
        complete_field_count = 0
        for road in args["roads"]:
            evidence = {}
            issues = []
            for field in fields:
                candidates = [
                    obs for obs in observations
                    if obs["road_id"] == road["road_id"] and obs.get(field) is not None
                ]
                fresh = [obs for obs in candidates if as_of_s - obs["observed_at_s"] <= ttl_seconds]
                state = "missing"
                selected = []
                value = None
                if fresh:
                    newest = max(obs["observed_at_s"] for obs in fresh)
                    selected = sorted(
                        [obs for obs in fresh if obs["observed_at_s"] == newest],
                        key=lambda obs: obs["id"],
                    )
                    values = [obs[field] for obs in selected]
                    if any(item != values[0] for item in values):
                        state = "conflict"
                    else:
                        state = "valid"
                        value = values[0]
                elif candidates:
                    state = "stale"
                    newest = max(obs["observed_at_s"] for obs in candidates)
                    selected = sorted(
                        [obs for obs in candidates if obs["observed_at_s"] == newest],
                        key=lambda obs: obs["id"],
                    )
                evidence[field] = {
                    "state": state,
                    "value": value,
                    "sources": [
                        {
                            "observation_id": obs["id"],
                            "source_kind": obs["source_kind"],
                            "source_label": obs["source_label"],
                            "observed_at": obs["observed_at"],
                            "age_seconds": as_of_s - obs["observed_at_s"],
                            "simulated": obs["simulated"],
                            "value": obs[field],
                        }
                        for obs in selected
                    ],
                }
                if state != "valid":
                    issues.append({"field": field, "kind": state})

            valid_count = sum(1 for field in fields if evidence[field]["state"] == "valid")
            complete_field_count += valid_count
            if valid_count:
                covered_count += 1
            if issues:
                level = "unknown"
                issue_labels = {"missing": "缺失", "stale": "已过期", "conflict": "存在同刻冲突"}
                reasons = [field_names[item["field"]] + issue_labels[item["kind"]] for item in issues]
                suggestion = "补充有效路温与湿润状态；证据不足时安排人工核查。"
            else:
                temperature = evidence["surface_temperature_c"]["value"]
                wet = evidence["surface_wet"]["value"]
                if wet and temperature <= 0:
                    level = "high"
                    reasons = ["有效路温不高于 0°C，且有湿润证据，满足演示规则的结冰条件。"]
                    suggestion = "优先核查该路段的实际路面状态，由道路管理人员决定后续措施。"
                elif wet and temperature <= 2:
                    level = "watch"
                    reasons = ["有效路温位于 0–2°C 且路面湿润，触发关注规则。"]
                    suggestion = "关注后续路温变化，必要时补充现场观测。"
                else:
                    level = "low"
                    reasons = ["有效观测为干燥状态，或路温高于 2°C，当前演示规则给出低风险。"]
                    suggestion = "保持观测；低风险仅表示本规则下的结果，不构成道路安全保证。"

            risks.append({
                "road_id": road["road_id"],
                "risk_level": level,
                "evidence_status": "complete" if not issues else "insufficient",
                "evidence": evidence,
                "data_issues": issues,
                "reasons": reasons,
                "suggestion": suggestion,
                "as_of": args["as_of"],
                "rule_version": rule_version,
                "simulated": True,
            })

        count = len(args["roads"])
        counts = {"low": 0, "watch": 0, "high": 0, "unknown": 0}
        for risk in risks:
            counts[risk["risk_level"]] += 1
        return {
            "rule_version": rule_version,
            "as_of": args["as_of"],
            "simulated": True,
            "risks": risks,
            "metrics": {
                "road_count": count,
                "covered_count": covered_count,
                "coverage": covered_count / count if count else 0,
                "complete_field_count": complete_field_count,
                "required_field_count": count * 2,
                "completeness": complete_field_count / (count * 2) if count else 0,
                "counts": counts,
            },
        }
    result = evaluate_snapshot(json.loads(args["snapshot"]))
    return {"result": result, "result_json": json.dumps(result, ensure_ascii=False)}
