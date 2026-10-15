"""Mesh 对外只读召回 → MCP tools 协议层（不依赖 mcp SDK）。

工具与 REST 对齐：
  mesh_list_issues / mesh_search / mesh_fetch / mesh_health

JSON-RPC 2.0：initialize / tools/list / tools/call / ping
"""
from __future__ import annotations

import json
from typing import Any, Callable

from . import recall

PROTOCOL_VERSION = "2024-11-05"
SERVER_NAME = "mesh-open-recall"
SERVER_VERSION = "1.0.0"

TOOL_DEFS: list[dict[str, Any]] = [
    {
        "name": "mesh_health",
        "description": "Probe Mesh open recall availability (auth already done by transport).",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "mesh_list_issues",
        "description": (
            "List latest published GeekPark Mesh weekly issues (What's New). "
            "Use before searching when the user asks about recent company updates."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 8,
                    "default": 5,
                    "description": "How many latest published issues to return.",
                }
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "mesh_search",
        "description": (
            "Search Mesh published weekly-report materials (read-only recall). "
            "Returns ranked snippets with ids; call mesh_fetch for full body. "
            "Do NOT invent facts beyond returned materials."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Search query in Chinese or English.",
                },
                "issue_limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 8,
                    "default": 2,
                    "description": "Search within the latest N published issues.",
                },
                "top_k": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 40,
                    "default": 12,
                    "description": "Max hits to return.",
                },
                "slug": {
                    "type": "string",
                    "description": "Optional issue slug to restrict search (e.g. 2026-10-13).",
                },
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "mesh_fetch",
        "description": (
            "Fetch one Mesh material body by id returned from mesh_search. "
            "Use for details before answering."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {
                    "type": "string",
                    "description": "Document id from mesh_search results.",
                }
            },
            "required": ["id"],
            "additionalProperties": False,
        },
    },
]


def _text_result(payload: Any, *, is_error: bool = False) -> dict[str, Any]:
    if isinstance(payload, str):
        text = payload
    else:
        text = json.dumps(payload, ensure_ascii=False, indent=2)
    return {
        "content": [{"type": "text", "text": text}],
        "isError": bool(is_error),
    }


def run_tool(con, name: str, arguments: dict[str, Any] | None) -> dict[str, Any]:
    """执行单个 MCP tool；返回 MCP tools/call result 形状。"""
    args = arguments if isinstance(arguments, dict) else {}
    n = (name or "").strip()
    try:
        if n == "mesh_health":
            return _text_result(
                {
                    "ok": True,
                    "service": SERVER_NAME,
                    "mode": "recall_only",
                    "tools": [t["name"] for t in TOOL_DEFS],
                }
            )
        if n == "mesh_list_issues":
            limit = args.get("limit", 5)
            return _text_result(recall.list_issues(con, limit=int(limit)))
        if n == "mesh_search":
            query = str(args.get("query") or args.get("q") or "").strip()
            if not query:
                return _text_result({"ok": False, "error": "query_required"}, is_error=True)
            out = recall.search(
                con,
                query,
                issue_limit=int(args["issue_limit"]) if args.get("issue_limit") is not None else None,
                top_k=int(args["top_k"]) if args.get("top_k") is not None else None,
                slug=str(args.get("slug") or "").strip(),
            )
            return _text_result(out, is_error=not out.get("ok"))
        if n == "mesh_fetch":
            doc_id = str(args.get("id") or args.get("doc_id") or "").strip()
            if not doc_id:
                return _text_result({"ok": False, "error": "id_required"}, is_error=True)
            out = recall.fetch(con, doc_id)
            return _text_result(out, is_error=not out.get("ok"))
        return _text_result({"ok": False, "error": f"unknown_tool:{n}"}, is_error=True)
    except Exception as e:
        return _text_result({"ok": False, "error": str(e)[:300]}, is_error=True)


def handle_rpc(
    message: dict[str, Any],
    *,
    con_factory: Callable[[], Any],
    principal_label: str = "",
) -> dict[str, Any] | None:
    """处理单条 JSON-RPC。notification 返回 None。"""
    if not isinstance(message, dict):
        return {
            "jsonrpc": "2.0",
            "id": None,
            "error": {"code": -32600, "message": "Invalid Request"},
        }
    mid = message.get("id", None)
    method = str(message.get("method") or "").strip()
    params = message.get("params") if isinstance(message.get("params"), dict) else {}

    # notifications：无 id
    is_notification = "id" not in message

    if method == "notifications/initialized" or method.startswith("notifications/"):
        return None

    if method == "initialize":
        result = {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            "instructions": (
                "Mesh open recall: search published weekly materials, then fetch by id. "
                "Compose answers yourself; do not claim facts absent from tool results."
            ),
        }
        if principal_label:
            result["serverInfo"]["principal"] = principal_label
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    if method in ("ping", "tools/list"):
        if method == "ping":
            return {"jsonrpc": "2.0", "id": mid, "result": {}}
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOL_DEFS}}

    if method == "tools/call":
        name = str(params.get("name") or "").strip()
        arguments = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        con = con_factory()
        try:
            result = run_tool(con, name, arguments)
        finally:
            try:
                con.close()
            except Exception:
                pass
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    if is_notification:
        return None
    return {
        "jsonrpc": "2.0",
        "id": mid,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def handle_payload(
    payload: Any,
    *,
    con_factory: Callable[[], Any],
    principal_label: str = "",
) -> Any:
    """单条或 batch JSON-RPC。"""
    if isinstance(payload, list):
        out = []
        for item in payload:
            resp = handle_rpc(
                item if isinstance(item, dict) else {},
                con_factory=con_factory,
                principal_label=principal_label,
            )
            if resp is not None:
                out.append(resp)
        return out
    if isinstance(payload, dict):
        return handle_rpc(
            payload, con_factory=con_factory, principal_label=principal_label
        )
    return {
        "jsonrpc": "2.0",
        "id": None,
        "error": {"code": -32700, "message": "Parse error"},
    }
