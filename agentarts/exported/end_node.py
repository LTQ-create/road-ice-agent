def main(args):
    import json
    result = json.loads(args["result_json"])
    output = {
        "result": result,
        "explanation": args["explanation"],
        "workflow_version": args["workflow_version"],
        "model_id": args["model_id"]
    }
    return {"output_json": json.dumps(output, ensure_ascii=False)}
