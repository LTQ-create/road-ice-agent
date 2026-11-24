def main(args):
    import json
    def evaluate_snapshot(args):
        rule_version = "0.4.1"
        ttl_seconds = 1800
        as_of_s = args["as_of_s"]
        observations = args["observations"]
        fields = ["surface_temperature_c", "surface_wet"]
        field_names = {"surface_temperature_c": "路面温度", "surface_wet": "湿润状态"}
        for observation in observations:
            sampled = observation["observed_at_s"]
            if sampled > as_of_s:
                raise ValueError("观测时间不能晚于评估时间")
            if ("received_at" in observation) != ("received_at_s" in observation):
                raise ValueError("接收时间需同时提供字符串和秒值")
            received = observation.get("received_at_s", sampled)
            if not sampled <= received <= as_of_s:
                raise ValueError("接收时间须介于采集与评估之间")

        forecasts = {}
        for forecast in args.get("surface_forecasts", []):
            road_id = forecast["road_id"]
            issued = forecast["issued_at_s"]
            target = forecast["target_at_s"]
            if issued > as_of_s or abs(target - issued - 1800) > 1e-6:
                raise ValueError("路温预测的发报时刻或 30 分钟时效不合法")
            predicted_temperature = forecast["surface_temperature_c"]
            if (
                not isinstance(predicted_temperature, (int, float))
                or isinstance(predicted_temperature, bool)
                or not -float("inf") < predicted_temperature < float("inf")
            ):
                raise ValueError("预测路温须为有限数值")
            if target > as_of_s:
                if road_id in forecasts:
                    raise ValueError("同一路段只能使用一条有效路温预测")
                forecasts[road_id] = forecast

        risks = []
        inspection_tasks = []
        covered_count = 0
        complete_field_count = 0
        for road in args["roads"]:
            evidence = {}
            issues = []
            temperature_available_at = None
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
                if field == "surface_temperature_c" and selected:
                    temperature_available_at = max(obs.get("received_at_s", obs["observed_at_s"]) for obs in selected)
                evidence[field] = {
                    "state": state,
                    "value": value,
                    "sources": [
                        {
                            "observation_id": obs["id"],
                            "source_kind": obs["source_kind"],
                            "source_label": obs["source_label"],
                            "observed_at": obs["observed_at"],
                            **({"received_at": obs["received_at"]} if "received_at" in obs else {}),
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
            temperature = evidence["surface_temperature_c"]["value"]
            wet = evidence["surface_wet"]["value"]
            forecast = forecasts.get(road["road_id"])
            if forecast and temperature_available_at is not None and temperature_available_at > forecast["issued_at_s"]:
                forecast = None
            advance_check = bool(
                forecast and not issues and wet is True and temperature > 0
                and forecast["surface_temperature_c"] <= 0
            )
            if issues:
                level = "unknown"
                issue_labels = {"missing": "缺失", "stale": "已过期", "conflict": "存在同刻冲突"}
                reasons = [field_names[item["field"]] + issue_labels[item["kind"]] for item in issues]
                field_actions = {"missing": "补测", "stale": "更新", "conflict": "复核冲突并重新测量"}
                suggestion = "，".join(field_actions[item["kind"]] + field_names[item["field"]] for item in issues) + "。"
                # A confirmed sub-zero reading warrants quick confirmation of surface state.
                priority = 4 if wet is True else 5
                if temperature is not None and temperature <= 0:
                    priority = 1
                task_type = "collect_evidence"
            else:
                if wet and temperature <= 0:
                    level = "high"
                    reasons = ["有效路温不高于 0°C，且有湿润证据，满足演示规则的结冰条件。"]
                    suggestion = "优先核查该路段的实际路面状态，由道路管理人员决定后续措施。"
                    priority = 0
                    task_type = "verify_surface"
                elif wet and temperature <= 2:
                    level = "watch"
                    reasons = ["有效路温位于 0–2°C 且路面湿润，触发关注规则。"]
                    suggestion = "关注后续路温变化，必要时补充现场观测。"
                    priority = 3
                    task_type = "monitor_trend"
                else:
                    level = "low"
                    reasons = ["有效观测为干燥状态，或路温高于 2°C，当前演示规则给出低风险。"]
                    suggestion = "保持观测；低风险仅表示本规则下的结果，不构成道路安全保证。"

            task_suggestion = suggestion
            if advance_check:
                priority = 2
                task_type = "check_before_freezing"
                task_suggestion = "路面湿润，预测路温将降至 0°C 或以下。建议提前核查。"
            if level != "low" or advance_check:
                priority_site = road.get("priority_site") is True
                inspection_tasks.append(((priority, not priority_site, road["road_id"]), {
                    "road_id": road["road_id"],
                    "kind": task_type,
                    "priority": priority,
                    "priority_site": priority_site,
                    "risk_level": level,
                    "suggestion": task_suggestion,
                }))
            risks.append({
                "road_id": road["road_id"],
                "risk_level": level,
                "evidence_status": "complete" if not issues else "insufficient",
                "evidence": evidence,
                "data_issues": issues,
                "reasons": reasons,
                "suggestion": suggestion,
                "surface_forecast": forecast,
                "advance_check": advance_check,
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
            "inspection_queue": [task for _, task in sorted(inspection_tasks, key=lambda entry: entry[0])],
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
