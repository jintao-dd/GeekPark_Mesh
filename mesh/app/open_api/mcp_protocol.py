"""Mesh 对外只读召回 → MCP tools 协议层（不依赖 mcp SDK）。

工具与 REST 对齐：
  mesh_query（主入口：意图+召回）/ mesh_list_issues / mesh_search / mesh_fetch / mesh_health

JSON-RPC 2.0：initialize / tools/list / tools/call / ping
"""
from __future__ import annotations

import json
from typing import Any, Callable

from . import recall

PROTOCOL_VERSION = "2024-11-05"
SERVER_NAME = "mesh-open-recall"
SERVER_VERSION = "1.1.0"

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
        "name": "mesh_query",
        "description": (
            "PRIMARY tool: pass the user's natural-language question. "
            "Mesh understands intent, runs mixed recall (weekly RAG chunks/items + CRM when available), "
            "and returns a materials pack. Compose the final answer yourself; do not invent facts."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "question": {
                    "type": "string",
                    "description": "User question in natural language (Chinese or English).",
                },
                "issue_limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 52,
                    "description": (
                        "Optional. Restrict weekly recall to the latest N published issues. "
                        "Omit to use Feishu-like defaults (no hard latest-N lock; time from the question)."
                    ),
                },
                "top_k": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 200,
                    "description": (
                        "Optional. Max materials (weekly + CRM). Default 100 (Feishu-like). Max 200."
                    ),
                },
                "slug": {
                    "type": "string",
                    "description": "Optional issue slug to restrict weekly recall.",
                },
                "include_crm": {
                    "type": "boolean",
                    "default": True,
                    "description": "Include Silicon Valley CRM lane (default true).",
                },
            },
            "required": ["question"],
            "additionalProperties": False,
        },
    },
    {
        "name": "mesh_search",
        "description": (
            "Low-level keyword search over published materials. "
            "Prefer mesh_query for user questions. Returns snippets with ids."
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
                    "maximum": 52,
                    "description": (
                        "Optional. Latest N published issues only. "
                        "Omit for Feishu-like (no hard latest-N lock)."
                    ),
                },
                "top_k": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 200,
                    "description": "Optional. Max hits. Default 100. Max 200.",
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
            "Fetch one Mesh material body by id from mesh_query / mesh_search. "
            "Use when you need fuller text for a hit."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {
                    "type": "string",
                    "description": "Document id from mesh_query or mesh_search results.",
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
                    "mode": "intent_recall_only",
                    "primary_tool": "mesh_query",
                    "tools": [t["name"] for t in TOOL_DEFS],
                }
            )
        if n == "mesh_list_issues":
            limit = args.get("limit", 5)
            return _text_result(recall.list_issues(con, limit=int(limit)))
        if n == "mesh_query":
            question = str(
                args.get("question") or args.get("q") or args.get("query") or ""
            ).strip()
            if not question:
                return _text_result(
                    {"ok": False, "error": "question_required"}, is_error=True
                )
            include_crm = args.get("include_crm")
            include_crm_flag = True
            if include_crm is not None:
                include_crm_flag = str(include_crm).strip().lower() not in (
                    "0",
                    "false",
                    "no",
                    "off",
                )
            out = recall.query(
                con,
                question,
                issue_limit=int(args["issue_limit"])
                if args.get("issue_limit") is not None
                else None,
                top_k=int(args["top_k"]) if args.get("top_k") is not None else None,
                slug=str(args.get("slug") or "").strip(),
                include_crm=include_crm_flag,
            )
            return _text_result(out, is_error=not out.get("ok"))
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
    principal_note: str = "",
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
                "Primary: call mesh_query with the user's natural-language question only. "
                "Defaults match Feishu Q&A (no hard latest-N lock; top_k≈100). "
                "Pass issue_limit / top_k only when you need to override. "
                "Mesh returns materials only (source=weekly|crm); compose the answer yourself. "
                "Optional: mesh_fetch(id) for fuller weekly text; mesh_search for keyword-only."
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
        import time

        t0 = time.time()
        con = con_factory()
        try:
            result = run_tool(con, name, arguments)
        finally:
            try:
                con.close()
            except Exception:
                pass
        # 主入口 mesh_query：全量审计日志 + 质量台摘要
        if name == "mesh_query":
            try:
                from .. import db as _db
                from .. import qa_log as _qa
                from . import audit_log as _audit

                q = str(
                    (arguments or {}).get("question")
                    or (arguments or {}).get("q")
                    or (arguments or {}).get("query")
                    or ""
                ).strip()
                payload: dict = {}
                if isinstance(result, dict):
                    blocks = result.get("content") or []
                    if blocks and isinstance(blocks[0], dict):
                        raw = blocks[0].get("text") or ""
                        if isinstance(raw, str) and raw.strip().startswith("{"):
                            payload = json.loads(raw)
                err = (
                    ""
                    if not (isinstance(result, dict) and result.get("isError"))
                    else str((payload or {}).get("error") or "tool_error")[:200]
                )
                lat = (time.time() - t0) * 1000
                if q:
                    _audit.write_open_audit(
                        principal_label=principal_label or "",
                        principal_note=principal_note or "",
                        key_id="",
                        tool="mesh_query",
                        channel="open_mcp",
                        question=q,
                        result=payload if isinstance(payload, dict) else {},
                        latency_ms=lat,
                        error=err,
                    )
                    log_con = _db.connect()
                    try:
                        _qa.ensure_schema(log_con)
                        _qa.record_open_recall(
                            log_con,
                            principal_label=principal_label or "",
                            principal_note=principal_note or "",
                            tool="mesh_query",
                            question=q,
                            result=payload if isinstance(payload, dict) else {},
                            latency_ms=lat,
                            channel="open_mcp",
                            error=err,
                        )
                        log_con.commit()
                    finally:
                        log_con.close()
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
    principal_note: str = "",
) -> Any:
    """单条或 batch JSON-RPC。"""
    if isinstance(payload, list):
        out = []
        for item in payload:
            resp = handle_rpc(
                item if isinstance(item, dict) else {},
                con_factory=con_factory,
                principal_label=principal_label,
                principal_note=principal_note,
            )
            if resp is not None:
                out.append(resp)
        return out
    if isinstance(payload, dict):
        return handle_rpc(
            payload,
            con_factory=con_factory,
            principal_label=principal_label,
            principal_note=principal_note,
        )
    return {
        "jsonrpc": "2.0",
        "id": None,
        "error": {"code": -32700, "message": "Parse error"},
    }
