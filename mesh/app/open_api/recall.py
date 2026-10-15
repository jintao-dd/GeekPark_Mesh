"""Published 只读召回：query / search / fetch / list_issues。

- query：用户原话 → 意图规划 + 召回 → 只返回材料（主入口）
- search/fetch：底层关键词召回 / 按 id 取条
不做成文、不跑 Agent/Mouth。
"""
from __future__ import annotations

import base64
import html
import json
import os
import re
from typing import Any

from .. import ask_engine, search as searchmod
from ..ask_scope import AskScope
from ..issue_period import (
    display_period_for_slug,
    issue_display_date,
    list_latest_published,
    load_published_display_map,
    normalize_issue_slug,
    published_window_for_latest,
)

_RE_TAGS = re.compile(r"<[^>]+>")
# 材料 / fetch 正文：0 = 不截断（只去 HTML 与空白折叠）
_BODY_MAX = 0
_SNIPPET_MAX = 400
# 默认对齐飞书问答：不硬锁最近 N 期（由问句词法时间窗决定）；条数对齐 retriever 成文预算
_DEFAULT_TOP_K = 100
_MAX_TOP_K = 200
_MAX_ISSUE_LIMIT = 52
_META_WINDOW = 8  # 响应里展示的「最近期次」参考条数（非硬过滤）


def _public_base_url() -> str:
    return (os.environ.get("MESH_BASE_URL") or "").rstrip("/")


def issue_url(slug: str) -> str:
    s = normalize_issue_slug(slug) or (slug or "").strip()
    if not s:
        return ""
    base = _public_base_url()
    return f"{base}/{s}" if base else f"/{s}"


def encode_doc_id(issue_slug: str, section: str, title: str) -> str:
    """稳定 id：可逆编码 (slug, section, title)，便于 fetch 无需旁路索引。"""
    payload = json.dumps(
        [
            normalize_issue_slug(issue_slug) or issue_slug,
            section or "",
            title or "",
        ],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return base64.urlsafe_b64encode(payload.encode("utf-8")).decode("ascii").rstrip("=")


def decode_doc_id(doc_id: str) -> tuple[str, str, str] | None:
    raw = (doc_id or "").strip()
    if not raw or len(raw) > 2048:
        return None
    try:
        pad = "=" * (-len(raw) % 4)
        data = json.loads(base64.urlsafe_b64decode(raw + pad).decode("utf-8"))
        if not isinstance(data, list) or len(data) != 3:
            return None
        slug, section, title = (str(data[0] or ""), str(data[1] or ""), str(data[2] or ""))
        slug = normalize_issue_slug(slug) or slug
        if not slug or not title:
            return None
        return slug, section, title
    except Exception:
        return None


def _plain(text: str, *, limit: int = 0) -> str:
    t = _RE_TAGS.sub("", html.unescape(text or ""))
    t = re.sub(r"\s+", " ", t).strip()
    if limit and len(t) > limit:
        return t[: limit - 1] + "…"
    return t


def list_issues(con, *, limit: int = 5) -> dict[str, Any]:
    n = max(1, min(_MAX_ISSUE_LIMIT, int(limit or 5)))
    rows = list_latest_published(con, limit=n)
    issues = []
    for iss in rows:
        slug = str(iss.get("slug") or "").strip()
        issues.append(
            {
                "slug": slug,
                "label": issue_display_date(iss) or slug,
                "date_start": str(iss.get("date_start") or "")[:10],
                "date_end": str(iss.get("date_end") or "")[:10],
                "url": issue_url(slug),
            }
        )
    return {"ok": True, "n": len(issues), "issues": issues}


def search(
    con,
    query: str,
    *,
    issue_limit: int | None = None,
    top_k: int | None = None,
    slug: str = "",
) -> dict[str, Any]:
    q = (query or "").strip()
    if not q:
        return {"ok": False, "error": "query_required", "results": []}

    k = max(1, min(_MAX_TOP_K, int(top_k if top_k is not None else _DEFAULT_TOP_K)))
    want_slug = normalize_issue_slug(slug) or (slug or "").strip()

    date_from, date_to = None, None
    window: list[dict[str, Any]] = []
    if want_slug:
        window = [
            iss
            for iss in list_latest_published(con, limit=50)
            if iss.get("slug") == want_slug
        ]
        if not window:
            window = [
                {
                    "slug": want_slug,
                    "date_end": "",
                    "date_start": "",
                    "period_label": want_slug,
                }
            ]
    elif issue_limit is not None:
        n_issues = max(1, min(_MAX_ISSUE_LIMIT, int(issue_limit)))
        date_from, date_to, window = published_window_for_latest(con, limit=n_issues)
    else:
        # 与飞书一致：不硬锁期次，仅返回最近几期作参考
        window = list(list_latest_published(con, limit=_META_WINDOW) or [])

    if not window and not want_slug and issue_limit is not None:
        return {
            "ok": True,
            "query": q,
            "issue_window": [],
            "results": [],
            "note": "no_published_issues",
        }

    hits = searchmod.fts_search(
        con,
        q,
        slug=want_slug,
        limit=k,
        date_from=None if want_slug else date_from,
        date_to=None if want_slug else date_to,
    )
    display_map = load_published_display_map(con)
    results: list[dict[str, Any]] = []
    for h in hits[:k]:
        iss_slug = normalize_issue_slug(h.get("issue_slug") or "") or str(h.get("issue_slug") or "")
        section = str(h.get("section") or "")
        title = str(h.get("title") or "")
        if not iss_slug or not title:
            continue
        doc_id = encode_doc_id(iss_slug, section, title)
        label = display_period_for_slug(iss_slug, display_map) or iss_slug
        sn = _plain(h.get("sn") or h.get("body") or "", limit=_SNIPPET_MAX)
        results.append(
            {
                "id": doc_id,
                "title": title,
                "section": section,
                "issue_slug": iss_slug,
                "issue_label": label,
                "date_end": str(h.get("date_end") or "")[:10],
                "snippet": sn,
                "url": issue_url(iss_slug),
                "score": float(h.get("score") or 0),
            }
        )

    issue_window = []
    for iss in window:
        s = str(iss.get("slug") or "").strip()
        if not s:
            continue
        issue_window.append(
            {
                "slug": s,
                "label": issue_display_date(iss) or s,
                "url": issue_url(s),
            }
        )

    return {
        "ok": True,
        "query": q,
        "issue_window": issue_window,
        "n": len(results),
        "results": results,
        "mode": "recall_only",
    }


def fetch(con, doc_id: str) -> dict[str, Any]:
    decoded = decode_doc_id(doc_id)
    if not decoded:
        return {"ok": False, "error": "invalid_id"}
    slug, section, title = decoded

    row = None
    try:
        if section:
            row = con.execute(
                """SELECT issue_slug, section, title, body, date_end
                   FROM search_fts
                   WHERE issue_slug=? AND section=? AND title=?
                   LIMIT 1""",
                (slug, section, title),
            ).fetchone()
        if row is None:
            row = con.execute(
                """SELECT issue_slug, section, title, body, date_end
                   FROM search_fts
                   WHERE issue_slug=? AND title=?
                   LIMIT 1""",
                (slug, title),
            ).fetchone()
    except Exception:
        row = None

    if row is None:
        return {"ok": False, "error": "not_found", "id": doc_id}

    d = dict(row)
    iss_slug = normalize_issue_slug(d.get("issue_slug") or "") or str(d.get("issue_slug") or "")
    display_map = load_published_display_map(con)
    label = display_period_for_slug(iss_slug, display_map) or iss_slug
    body = _plain(d.get("body") or "", limit=_BODY_MAX)
    return {
        "ok": True,
        "id": encode_doc_id(iss_slug, str(d.get("section") or ""), str(d.get("title") or "")),
        "title": str(d.get("title") or ""),
        "section": str(d.get("section") or ""),
        "issue_slug": iss_slug,
        "issue_label": label,
        "date_end": str(d.get("date_end") or "")[:10],
        "body": body,
        "url": issue_url(iss_slug),
        "mode": "recall_only",
    }


_META_SECTIONS = frozenset({"检索范围", "查询说明", "检索说明"})


def _open_scope(
    con,
    *,
    issue_limit: int | None = None,
    slug: str = "",
) -> tuple[AskScope, list[dict[str, Any]], str]:
    """构建 Open 召回范围。

    - 默认（不传 issue_limit）：与飞书问答同口径——不硬锁最近 N 期，
      时间窗交给 retriever 词法解析（问句里的「最近/本周」等）。
    - 传 issue_limit：显式收窄为最近 N 期 Published。
    - 传 slug：钉单期。
    返回 (scope, issue_window_meta, scope_mode)。
    """
    want_slug = normalize_issue_slug(slug) or (slug or "").strip()
    if want_slug:
        window = [
            iss
            for iss in list_latest_published(con, limit=50)
            if iss.get("slug") == want_slug
        ]
        if not window:
            window = [
                {
                    "slug": want_slug,
                    "date_end": "",
                    "date_start": "",
                    "period_label": want_slug,
                }
            ]
        scope = AskScope(
            channel="open_api",
            slug=want_slug,
            role="viewer",
            date_all=False,
        )
        return scope, window, "slug"
    if issue_limit is not None:
        n = max(1, min(_MAX_ISSUE_LIMIT, int(issue_limit)))
        date_from, date_to, window = published_window_for_latest(con, limit=n)
        scope = AskScope(
            channel="open_api",
            role="viewer",
            date_from=date_from,
            date_to=date_to,
            date_all=False,
        )
        return scope, list(window or []), "latest_n"
    # 飞书默认：不设 date_from/date_to，由问句词法时间窗决定
    meta_window = list(list_latest_published(con, limit=_META_WINDOW) or [])
    scope = AskScope(channel="open_api", role="viewer", date_all=False)
    return scope, meta_window, "feishu_default"


def _pack_materials(contexts: list[dict], *, limit: int) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for c in contexts or []:
        if not isinstance(c, dict):
            continue
        section = str(c.get("章节") or "").strip()
        if section in _META_SECTIONS:
            continue
        title = str(c.get("标题") or "").strip()
        body = _plain(str(c.get("内容") or ""), limit=_BODY_MAX)
        if not title and not body:
            continue
        iss_slug = normalize_issue_slug(c.get("issue_slug") or "") or str(
            c.get("issue_slug") or ""
        ).strip()
        issue_label = str(c.get("期号") or "").strip() or iss_slug
        doc_id = ""
        if iss_slug and title:
            doc_id = encode_doc_id(iss_slug, section, title)
        out.append(
            {
                "id": doc_id,
                "title": title,
                "section": section,
                "issue_slug": iss_slug,
                "issue_label": issue_label,
                "body": body,
                "url": issue_url(iss_slug) if iss_slug else "",
                "source": "weekly",
                "source_tier": "published",
            }
        )
        if len(out) >= limit:
            break
    return out


def _pack_crm_materials(payload: dict[str, Any], *, limit: int) -> list[dict[str, Any]]:
    """把 crm.search 命中打成与周报材料同形的条目。"""
    out: list[dict[str, Any]] = []
    if not isinstance(payload, dict) or not payload.get("ok"):
        return out
    owner = str(payload.get("owner_line") or "硅谷 CRM").strip()
    for it in payload.get("items") or []:
        if not isinstance(it, dict):
            continue
        title = str(it.get("title") or "").strip()
        body = _plain(str(it.get("snippet") or ""), limit=_BODY_MAX)
        if not title and not body:
            continue
        kind = str(it.get("kind") or "crm").strip() or "crm"
        out.append(
            {
                "id": "",
                "title": title,
                "section": f"CRM·{kind}",
                "issue_slug": "",
                "issue_label": owner,
                "body": body,
                "url": "",
                "source": "crm",
                "source_tier": str(payload.get("source_tier") or "crm_prior"),
                "kind": kind,
            }
        )
        if len(out) >= limit:
            break
    # items 空但有汇总 text 时仍给一块，避免「库有话却无材料」
    if not out:
        text = _plain(str(payload.get("text") or ""), limit=_BODY_MAX)
        if text and not payload.get("empty"):
            out.append(
                {
                    "id": "",
                    "title": "CRM 检索摘要",
                    "section": "CRM·summary",
                    "issue_slug": "",
                    "issue_label": owner,
                    "body": text,
                    "url": "",
                    "source": "crm",
                    "source_tier": str(payload.get("source_tier") or "crm_prior"),
                    "kind": "summary",
                }
            )
    return out


def _recall_crm(con, question: str, *, limit: int) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """周报侧之外并行 CRM 混检；库空/异常时静默跳过。"""
    meta: dict[str, Any] = {"ok": False, "n_hits": 0, "mode": "", "skipped": False}
    try:
        from ..agent.crm_search import search_crm

        payload = search_crm(
            con,
            query=question,
            mode="auto",
            limit=max(5, min(int(limit), 24)),
        )
    except Exception as e:
        meta["error"] = str(e)[:200]
        meta["skipped"] = True
        return [], meta
    if not isinstance(payload, dict):
        meta["skipped"] = True
        return [], meta
    if payload.get("error") == "crm_empty":
        meta["skipped"] = True
        meta["error"] = "crm_empty"
        return [], meta
    meta["ok"] = bool(payload.get("ok"))
    meta["n_hits"] = int(payload.get("n_hits") or 0)
    meta["mode"] = str(payload.get("mode") or "")
    meta["empty"] = bool(payload.get("empty"))
    return _pack_crm_materials(payload, limit=limit), meta


def query(
    con,
    question: str,
    *,
    issue_limit: int | None = None,
    top_k: int | None = None,
    slug: str = "",
    include_crm: bool = True,
) -> dict[str, Any]:
    """主入口：理解意图 + 多源混检材料，不成文。

    - 周报侧：ask_engine.prepare（FTS / item_facts / 可选向量）
    - CRM 侧：crm.search(mode=auto)（与飞书问答同组件；库空则跳过）
    """
    q = (question or "").strip()
    if not q:
        return {"ok": False, "error": "question_required", "materials": []}

    k = max(1, min(_MAX_TOP_K, int(top_k if top_k is not None else _DEFAULT_TOP_K)))
    scope, window, scope_mode = _open_scope(con, issue_limit=issue_limit, slug=slug)

    # 周报侧预算略多于 CRM，避免人脉条目淹没周报切片
    weekly_budget = max(1, (k * 2 + 2) // 3)
    crm_budget = max(0, k - weekly_budget) if include_crm else 0

    prepared = ask_engine.prepare(con, q, scope, history=None, use_vector=True)
    weekly = _pack_materials(
        list(prepared.get("contexts") or []), limit=weekly_budget
    )
    crm_mats: list[dict[str, Any]] = []
    crm_meta: dict[str, Any] = {"ok": False, "n_hits": 0, "skipped": True}
    if include_crm and crm_budget > 0:
        crm_mats, crm_meta = _recall_crm(con, q, limit=crm_budget)

    materials = list(weekly) + list(crm_mats)
    if len(materials) > k:
        materials = materials[:k]

    intent_summary: dict[str, Any] = {}
    plan = prepared.get("retrieval_plan")
    if isinstance(plan, dict):
        intent_summary = {
            "path": plan.get("path"),
            "set_op": plan.get("set_op"),
            "confidence": plan.get("confidence"),
        }
    query_intent = prepared.get("query")
    if isinstance(query_intent, dict) and query_intent:
        intent_summary["structured"] = {
            key: query_intent.get(key)
            for key in ("type", "entity", "team", "date_from", "date_to")
            if query_intent.get(key) is not None
        }
    if include_crm:
        intent_summary["crm"] = {
            "mode": crm_meta.get("mode") or "",
            "n_hits": int(crm_meta.get("n_hits") or 0),
            "skipped": bool(crm_meta.get("skipped")),
        }

    issue_window = []
    for iss in window:
        s = str(iss.get("slug") or "").strip()
        if not s:
            continue
        issue_window.append(
            {
                "slug": s,
                "label": issue_display_date(iss) or s,
                "url": issue_url(s),
            }
        )

    empty_hint = ""
    da = prepared.get("direct_answer")
    if isinstance(da, str) and da.strip() and not materials:
        empty_hint = da.strip()[:500]
    elif not materials and crm_meta.get("error") == "crm_empty":
        empty_hint = "周报侧与硅谷 CRM 本轮均无可用材料（CRM 库可能尚未同步）。"

    n_weekly = sum(1 for m in materials if m.get("source") == "weekly")
    n_crm = sum(1 for m in materials if m.get("source") == "crm")

    return {
        "ok": True,
        "question": q,
        "search_q": prepared.get("search_q") or q,
        "intent": intent_summary,
        "retrieval_mode": prepared.get("mode") or "",
        "scope_mode": scope_mode,
        "params": {
            "issue_limit": issue_limit,
            "top_k": k,
            "include_crm": bool(include_crm),
            "slug": (normalize_issue_slug(slug) or slug or "").strip(),
        },
        "sources": {
            "weekly": n_weekly,
            "crm": n_crm,
            "crm_meta": {
                "mode": crm_meta.get("mode") or "",
                "skipped": bool(crm_meta.get("skipped")),
                "error": crm_meta.get("error") or "",
            },
        },
        "issue_window": issue_window,   
        "n": len(materials),
        "materials": materials,
        "empty_hint": empty_hint,
        "latency_ms": int(prepared.get("latency_ms") or 0),
        "mode": "intent_mixed_recall",
        "note": (
            "Materials may mix weekly RAG chunks/items and CRM hits. "
            "Compose the answer yourself; Mesh does not write the final reply. "
            "Omit issue_limit/top_k for Feishu-like defaults; pass them to override."
        ),
    }
