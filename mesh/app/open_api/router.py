"""对外只读召回 HTTP 路由：/api/v1/open/*

鉴权：Authorization: Bearer <key> 或 X-Mesh-Api-Key: <key>
环境变量：MESH_OPEN_API_KEYS=secret[:label],...

REST：/health /issues /search /fetch
MCP： POST /mcp  （JSON-RPC 2.0：initialize / tools/list / tools/call）
"""
from __future__ import annotations

import logging
import time
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from .. import ask_rate, db, qa_log
from . import audit_log, keys, mcp_protocol, recall

router = APIRouter(prefix="/api/v1/open", tags=["open-recall"])
_log = logging.getLogger("mesh.open_api")


def _log_open_query(
    *,
    principal: keys.OpenApiPrincipal,
    question: str,
    result: dict[str, Any],
    latency_ms: float,
    tool: str = "query",
    channel: str = "open_api",
    error: str = "",
) -> None:
    # 全量 JSONL + logger（质量台只存摘要）
    try:
        audit_log.write_open_audit(
            principal_label=principal.label,
            principal_note=getattr(principal, "note", "") or "",
            key_id=principal.key_id,
            tool=tool,
            channel=channel,
            question=question,
            result=result,
            latency_ms=latency_ms,
            error=error,
        )
    except Exception as e:
        _log.debug("open audit skip: %s", e)
    try:
        con = db.connect()
        try:
            qa_log.ensure_schema(con)
            qa_log.record_open_recall(
                con,
                principal_label=principal.label,
                principal_note=getattr(principal, "note", "") or "",
                tool=tool,
                question=question,
                result=result,
                latency_ms=latency_ms,
                channel=channel,
                error=error,
            )
            con.commit()
        finally:
            con.close()
    except Exception as e:
        _log.debug("open qa_log skip: %s", e)


def _principal(
    authorization: str | None, x_mesh_api_key: str | None
) -> keys.OpenApiPrincipal:
    if not keys.open_api_enabled():
        raise HTTPException(503, "open API disabled (MESH_OPEN_API_KEYS unset)")
    raw = keys.extract_bearer_or_header(authorization, x_mesh_api_key)
    p = keys.resolve_api_key(raw)
    if not p:
        raise HTTPException(401, "invalid or missing API key")
    return p


def _rate_or_429(principal: keys.OpenApiPrincipal) -> None:
    if not ask_rate.allow(f"open:{principal.key_id}"):
        raise HTTPException(429, "rate limit exceeded")


@router.get("/health")
def open_health(
    authorization: str | None = Header(default=None),
    x_mesh_api_key: str | None = Header(default=None, alias="X-Mesh-Api-Key"),
):
    """连通性探测：鉴权通过即返回 ok（不查库）。"""
    p = _principal(authorization, x_mesh_api_key)
    out = {
        "ok": True,
        "service": "mesh-open-recall",
        "principal": p.label,
        "mode": "recall_only",
    }
    if p.note:
        out["note"] = p.note
    return out


@router.get("/issues")
def open_list_issues(
    limit: int = 5,
    authorization: str | None = Header(default=None),
    x_mesh_api_key: str | None = Header(default=None, alias="X-Mesh-Api-Key"),
):
    p = _principal(authorization, x_mesh_api_key)
    _rate_or_429(p)
    con = db.connect()
    try:
        out = recall.list_issues(con, limit=limit)
    finally:
        con.close()
    out["principal"] = p.label
    return out


@router.post("/query")
def open_query(
    payload: dict[str, Any],
    authorization: str | None = Header(default=None),
    x_mesh_api_key: str | None = Header(default=None, alias="X-Mesh-Api-Key"),
):
    """主入口：用户原话 → 意图 + 周报/CRM 混检材料（不成文）。

    body: {question|q, issue_limit?, top_k?, slug?, include_crm?}
    """
    p = _principal(authorization, x_mesh_api_key)
    _rate_or_429(p)
    question = str(
        (payload or {}).get("question")
        or (payload or {}).get("q")
        or (payload or {}).get("query")
        or ""
    ).strip()
    issue_limit = (payload or {}).get("issue_limit")
    top_k = (payload or {}).get("top_k")
    slug = str((payload or {}).get("slug") or "").strip()
    include_crm = (payload or {}).get("include_crm")
    if include_crm is None:
        include_crm_flag = True
    else:
        include_crm_flag = str(include_crm).strip().lower() not in (
            "0",
            "false",
            "no",
            "off",
        )
    t0 = time.time()
    con = db.connect()
    try:
        out = recall.query(
            con,
            question,
            issue_limit=int(issue_limit) if issue_limit is not None else None,
            top_k=int(top_k) if top_k is not None else None,
            slug=slug,
            include_crm=include_crm_flag,
        )
    finally:
        con.close()
    latency_ms = (time.time() - t0) * 1000
    if not out.get("ok") and out.get("error") == "question_required":
        raise HTTPException(400, "question required")
    out["principal"] = p.label
    if question:
        _log_open_query(
            principal=p,
            question=question,
            result=out,
            latency_ms=latency_ms,
            tool="query",
            channel="open_api",
        )
    return out


@router.post("/search")
def open_search(
    payload: dict[str, Any],
    authorization: str | None = Header(default=None),
    x_mesh_api_key: str | None = Header(default=None, alias="X-Mesh-Api-Key"),
):
    """底层关键词召回。成文由调用方 AI 完成。

    body: {query, issue_limit?, top_k?, slug?}
    主入口请用 POST /query。
    """
    p = _principal(authorization, x_mesh_api_key)
    _rate_or_429(p)
    query = str((payload or {}).get("query") or (payload or {}).get("q") or "").strip()
    issue_limit = (payload or {}).get("issue_limit")
    top_k = (payload or {}).get("top_k")
    slug = str((payload or {}).get("slug") or "").strip()
    con = db.connect()
    try:
        out = recall.search(
            con,
            query,
            issue_limit=int(issue_limit) if issue_limit is not None else None,
            top_k=int(top_k) if top_k is not None else None,
            slug=slug,
        )
    finally:
        con.close()
    if not out.get("ok") and out.get("error") == "query_required":
        raise HTTPException(400, "query required")
    out["principal"] = p.label
    return out


@router.post("/fetch")
def open_fetch(
    payload: dict[str, Any],
    authorization: str | None = Header(default=None),
    x_mesh_api_key: str | None = Header(default=None, alias="X-Mesh-Api-Key"),
):
    """按 search 返回的 id 取单条正文。"""
    p = _principal(authorization, x_mesh_api_key)
    _rate_or_429(p)
    doc_id = str((payload or {}).get("id") or (payload or {}).get("doc_id") or "").strip()
    if not doc_id:
        raise HTTPException(400, "id required")
    con = db.connect()
    try:
        out = recall.fetch(con, doc_id)
    finally:
        con.close()
    if not out.get("ok"):
        err = out.get("error") or "error"
        code = 400 if err == "invalid_id" else 404
        raise HTTPException(code, err)
    out["principal"] = p.label
    return out


@router.get("/fetch/{doc_id}")
def open_fetch_get(
    doc_id: str,
    authorization: str | None = Header(default=None),
    x_mesh_api_key: str | None = Header(default=None, alias="X-Mesh-Api-Key"),
):
    return open_fetch(
        {"id": doc_id},
        authorization=authorization,
        x_mesh_api_key=x_mesh_api_key,
    )


@router.post("/mcp")
async def open_mcp(
    request: Request,
    authorization: str | None = Header(default=None),
    x_mesh_api_key: str | None = Header(default=None, alias="X-Mesh-Api-Key"),
):
    """MCP JSON-RPC 入口（只读 tools：search / fetch / list_issues）。

    对方 AI（Cursor 等）可把此 URL 当远程 MCP，或用本地 stdio 代理转发到此。
    """
    p = _principal(authorization, x_mesh_api_key)
    _rate_or_429(p)
    try:
        payload = await request.json()
    except Exception:
        return JSONResponse(
            {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": "Parse error"},
            },
            status_code=400,
        )
    out = mcp_protocol.handle_payload(
        payload,
        con_factory=db.connect,
        principal_label=p.label,
        principal_note=p.note or "",
    )
    if out is None:
        return Response(status_code=202)
    return JSONResponse(out)


@router.get("/mcp/tools")
def open_mcp_tools_catalog(
    authorization: str | None = Header(default=None),
    x_mesh_api_key: str | None = Header(default=None, alias="X-Mesh-Api-Key"),
):
    """人类可读的工具清单（非 MCP 协议必需）。"""
    p = _principal(authorization, x_mesh_api_key)
    return {
        "ok": True,
        "principal": p.label,
        "endpoint": "/api/v1/open/mcp",
        "tools": mcp_protocol.TOOL_DEFS,
        "mode": "recall_only",
    }
