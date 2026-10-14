"""Published 只读召回：search / fetch / list_issues。

给对方 AI 的材料包；不做成文、不跑 Agent/Mouth。
"""
from __future__ import annotations

import base64
import html
import json
import os
import re
from typing import Any

from .. import search as searchmod
from ..issue_period import (
    display_period_for_slug,
    issue_display_date,
    list_latest_published,
    load_published_display_map,
    normalize_issue_slug,
    published_window_for_latest,
)

_RE_TAGS = re.compile(r"<[^>]+>")
_BODY_MAX = 8000
_SNIPPET_MAX = 400
_DEFAULT_ISSUE_LIMIT = 2
_DEFAULT_TOP_K = 12
_MAX_TOP_K = 40
_MAX_ISSUE_LIMIT = 8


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


def _plain(text: str, *, limit: int) -> str:
    t = _RE_TAGS.sub("", html.unescape(text or ""))
    t = re.sub(r"\s+", " ", t).strip()
    if len(t) > limit:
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

    n_issues = max(
        1,
        min(
            _MAX_ISSUE_LIMIT,
            int(issue_limit if issue_limit is not None else _DEFAULT_ISSUE_LIMIT),
        ),
    )
    k = max(1, min(_MAX_TOP_K, int(top_k if top_k is not None else _DEFAULT_TOP_K)))
    want_slug = normalize_issue_slug(slug) or (slug or "").strip()

    date_from, date_to, window = published_window_for_latest(con, limit=n_issues)
    if want_slug:
        date_from, date_to = None, None
        window = [iss for iss in list_latest_published(con, limit=50) if iss.get("slug") == want_slug]
        if not window:
            # 仍允许按 slug 搜（可能不在「最新 N」内）
            window = [{"slug": want_slug, "date_end": "", "date_start": "", "period_label": want_slug}]

    if not window and not want_slug:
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
