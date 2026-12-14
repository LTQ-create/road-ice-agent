"""Model Context Protocol (MCP) JSON-RPC 2.0 server adapter (HTTP & stdio)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from .rag import HybridKnowledgeRetriever
from .tools import ToolRegistry

MCP_PROTOCOL_VERSION = "2024-11-05"


class MCPServerAdapter:
    """Handles MCP JSON-RPC 2.0 lifecycle and tool calls against a ToolRegistry."""

    def __init__(self, registry: ToolRegistry):
        self.registry = registry

    def handle_request(self, payload: dict[str, Any]) -> dict[str, Any]:
        req_id = payload.get("id")
        method = payload.get("method")
        params = payload.get("params") or {}

        if payload.get("jsonrpc") != "2.0" or not method:
            return self._error(req_id, -32600, "Invalid Request: expected JSON-RPC 2.0 with method")

        if method == "initialize":
            return self._result(
                req_id,
                {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "road-ice-agent-mcp", "version": "0.4.2"},
                },
            )

        if method == "notifications/initialized":
            return self._result(req_id, {})

        if method == "tools/list":
            return self._result(req_id, {"tools": self.registry.list_mcp_tools()})

        if method == "tools/call":
            tool_name = params.get("name")
            arguments = params.get("arguments") or {}
            if not tool_name:
                return self._error(req_id, -32602, "Invalid params: missing tool name")
            outcome = self.registry.execute(tool_name, arguments)
            is_error = not bool(outcome.get("ok", False))
            return self._result(
                req_id,
                {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(outcome, ensure_ascii=False),
                        }
                    ],
                    "isError": is_error,
                },
            )

        return self._error(req_id, -32601, f"Method not found: {method}")

    @staticmethod
    def _result(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    @staticmethod
    def _error(req_id: Any, code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def run_stdio_server(state: dict, roads_geojson: dict, knowledge_path: Path | None = None) -> None:
    """Run MCP server over stdin/stdout line-delimited JSON-RPC 2.0."""
    retriever = HybridKnowledgeRetriever(knowledge_path)
    registry = ToolRegistry(state=state, roads_geojson=roads_geojson, retriever=retriever)
    adapter = MCPServerAdapter(registry)

    for line in sys.stdin:
        raw = line.strip()
        if not raw:
            continue
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            resp = adapter._error(None, -32700, f"Parse error: {exc}")
        else:
            resp = adapter.handle_request(payload)
        sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
        sys.stdout.flush()
