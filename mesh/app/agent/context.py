"""④ Context：Query Scope + IssueRef（不重判权限）。"""
from __future__ import annotations

from typing import Any

from .. import db
from .identity import normalize_team
from .models import AgentContext, AgentEnvelope, IdentityResult, IssueRef, PermissionDecision


def _scope_key(envelope: AgentEnvelope, identity: IdentityResult, issue_slug: str = "") -> str:
    from .models import OPEN_ID_DM_CHANNELS

    channel = envelope.channel or "web"
    if channel == "feishu_group":
        base = f"feishu:grp:{envelope.chat_id or 'unknown'}"
    elif channel in OPEN_ID_DM_CHANNELS and (
        envelope.feishu_open_id or identity.feishu_open_id
    ):
        oid = envelope.feishu_open_id or identity.feishu_open_id
        base = f"feishu:dm:{oid}"
    else:
        uid = identity.mesh_user_id or envelope.mesh_user_id or 0
        base = f"web:u{uid}"
    if envelope.thread_id:
        base += f":t{envelope.thread_id}"
    elif envelope.session_id:
        base += f":s{envelope.session_id}"
    if issue_slug:
        base += f":issue{issue_slug}"
    return base


def _issue_slug_candidates(slug: str) -> list[str]:
    """兼容 2026-8-17 / 2026-08-17 等历史缺零写法。"""
    from ..issue_period import normalize_issue_slug
    import re

    raw = (slug or "").strip()
    norm = normalize_issue_slug(raw) or raw
    out: list[str] = []
    for c in (norm, raw):
        if c and c not in out:
            out.append(c)
    m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})$", norm or "")
    if m:
        loose = f"{int(m.group(1))}-{int(m.group(2))}-{int(m.group(3))}"
        if loose not in out:
            out.append(loose)
    return out


def fetch_issue_row(con, slug: str):
    """按规范/缺零 slug 查 issues 行；找不到返回 None。"""
    from ..issue_period import normalize_issue_slug

    for candidate in _issue_slug_candidates(slug):
        row = con.execute(
            "SELECT id, slug, status, published_json, date_start, date_end "
            "FROM issues WHERE slug=?",
            (candidate,),
        ).fetchone()
        if row is not None:
            # 测试 FakeCon 可能返回缺列 dict；无 slug/status 则视为未命中
            try:
                has_slug = bool(row["slug"]) if "slug" in row.keys() else False
            except Exception:
                has_slug = isinstance(row, dict) and bool(row.get("slug"))
            try:
                has_status = "status" in row.keys()
            except Exception:
                has_status = isinstance(row, dict) and "status" in row
            if has_slug or has_status or (
                isinstance(row, dict) and ("published_json" in row or "status" in row)
            ):
                return row
    norm = normalize_issue_slug(slug) or (slug or "").strip()
    if not norm:
        return None
    try:
        cur = con.execute(
            "SELECT id, slug, status, published_json, date_start, date_end "
            "FROM issues ORDER BY id DESC LIMIT 80"
        )
        rows = cur.fetchall() if hasattr(cur, "fetchall") else list(cur)
    except Exception:
        return None
    for row in rows or []:
        try:
            rs = row["slug"]
        except Exception:
            rs = None
        if normalize_issue_slug(rs) == norm:
            return row
    return None


def _issue_exists(con, slug: str) -> str:
    """返回规范化 slug；不存在则空。问答锚点不再要求 published。"""
    from ..issue_period import normalize_issue_slug

    row = fetch_issue_row(con, slug)
    if not row:
        return ""
    return normalize_issue_slug(row["slug"]) or str(row["slug"] or "")


def _issue_published(con, slug: str) -> bool:
    row = fetch_issue_row(con, slug)
    if not row:
        return False
    if (row["status"] or "") != "published":
        return False
    return bool((row["published_json"] or "").strip())


def _latest_published_slug(con) -> str:
    from ..issue_period import sql_order_published_desc, normalize_issue_slug

    row = con.execute(
        "SELECT slug FROM issues WHERE status='published' "
        "AND published_json IS NOT NULL AND TRIM(published_json) != '' "
        f"ORDER BY {sql_order_published_desc()}, id DESC LIMIT 1"
    ).fetchone()
    return normalize_issue_slug(row["slug"]) if row else ""


def _latest_issue_slug(con) -> str:
    """无已上线期时：用最近一期（含 draft）作上下文锚点。"""
    from ..issue_period import normalize_issue_slug

    row = con.execute(
        "SELECT slug FROM issues ORDER BY date_end DESC, id DESC LIMIT 1"
    ).fetchone()
    return normalize_issue_slug(row["slug"]) if row else ""


def resolve_issue_ref(con, envelope: AgentEnvelope) -> IssueRef:
    """explicit → pinned → latest_published → latest_issue → none。

    期次锚点允许 draft；飞书问答读过闸条目，不要求 Publish。
    """
    from ..issue_period import normalize_issue_slug
    explicit = normalize_issue_slug(envelope.explicit_issue)
    if explicit:
        found = _issue_exists(con, explicit)
        if found:
            return IssueRef(
                mode="explicit",
                slug=found,
                locked=True,  # explicit 即锁定；latest 不自动 lock
                epoch=1,
                reason="explicit",
            )
        return IssueRef(
            mode="none",
            slug="",
            locked=False,
            epoch=0,
            reason="explicit_not_found",
        )

    pinned = normalize_issue_slug(envelope.pinned_issue)
    if pinned:
        found = _issue_exists(con, pinned)
        if found:
            return IssueRef(
                mode="pinned",
                slug=found,
                locked=False,
                epoch=int(envelope.pinned_issue_epoch or 0),
                reason="pinned",
            )
        return IssueRef(
            mode="none",
            slug="",
            locked=False,
            epoch=0,
            reason="pinned_invalidated",
        )

    latest = _latest_published_slug(con)
    if latest:
        return IssueRef(
            mode="latest_published",
            slug=latest,
            locked=False,
            epoch=0,
            reason="latest_published",
        )
    draftish = _latest_issue_slug(con)
    if draftish:
        return IssueRef(
            mode="latest_published",  # 兼容下游 mode 名；实际可能是 draft
            slug=draftish,
            locked=False,
            epoch=0,
            reason="latest_issue",
        )
    return IssueRef(mode="none", slug="", locked=False, epoch=0, reason="no_issue")


def chat_team_of(con, chat_id: str) -> str:
    if not chat_id:
        return ""
    try:
        bound = db.get_feishu_chat_team(con, chat_id)
        return normalize_team(bound) or ""
    except Exception:
        return ""


def assemble_context(
    con,
    envelope: AgentEnvelope,
    identity: IdentityResult,
    permission: PermissionDecision,
    *,
    chat_team: str = "",
) -> AgentContext:
    """组装 Context；不改写 Identity.primary_team。

    chat_team 可由调用方传入（runtime 已为权限判定查过一次），避免同一条消息
    重复查 feishu_chat_bindings。
    """
    if not chat_team:
        chat_team = chat_team_of(con, envelope.chat_id)
    # Permission 已算 query_scope；若群视角与 primary 不同，以 Permission 为准
    # （decide_permission 已传入 chat_team）
    issue = resolve_issue_ref(con, envelope)
    sk = _scope_key(envelope, identity, issue.slug if issue.mode != "none" else "")
    return AgentContext(
        scope_key=sk,
        channel=envelope.channel or identity.channel or "web",
        chat_id=envelope.chat_id,
        thread_id=envelope.thread_id,
        session_id=envelope.session_id,
        query_scope=dict(permission.query_scope or {}),
        issue_ref=issue,
        chat_team=chat_team,
        text=(envelope.text or "").strip(),
        mentions=list(envelope.mentions or []),
    )
