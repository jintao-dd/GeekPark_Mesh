"""Feishu Agent v1 · 用户可见回复格式。

核心原则：可验证事实回答必须带 Claim 对齐的 Evidence / 期次引用。
Failure UX：no_hit / insufficient / permission / system_error 分腔，禁止统一 no_evidence。
不改 Retrieval / Ranking / Claim Support 判定本身。
"""
from __future__ import annotations

import re
from typing import Any

from .models import AgentAnswer, ClaimBinding

_NO_HIT_MARKERS = (
    "未在已上线周报中找到与问题直接相关的记录",
    "未在已上线语料中找到可引用依据",
    "我目前没查到已发布的内容能确认这件事",
)

_NO_HIT_UX = "这期周报里我没找到能直接回答的内容。你可以换个人名/公司名，或换个说法再问一次。"
_INSUFFICIENT_UX = (
    "有相关记录，但还不足以证明你问的那一点。"
    "可以再具体一点（人名、公司，或问是哪一期）。"
)
_CONTRADICTED_UX = "周报里有和这个说法不太一致的记录，我先不按原说法下结论。"
_SYSTEM_UX = "刚才没查顺，你再发一次我就好。"
_TIMEOUT_UX = "这次有点慢，我这边超时了。你再发一次，或把问题缩短一点。"
_PERMISSION_UX = "这部分信息不在你当前可查看的范围内。"
# 飞书回答底部固定免责（不再挂动态「来源：期次/CRM」）
_FOOTER_DISCLAIMER = "公司脱敏数据。Mesh 也可能会犯错。请核查重要信息。"


def corpus_as_of_label() -> str:
    """最新已上线期的截止日期，写成「11月25日」。没有期次时返回空。"""
    try:
        from .. import db
        from ..issue_period import list_latest_published

        con = db.connect()
        try:
            rows = list_latest_published(con, limit=1)
        finally:
            con.close()
    except Exception:
        return ""
    if not rows:
        return ""
    raw = str(rows[0].get("date_end") or rows[0].get("published_at") or "")[:10]
    parts = raw.split("-")
    if len(parts) != 3 or not (parts[1].isdigit() and parts[2].isdigit()):
        return ""
    return f"{int(parts[1])}月{int(parts[2])}日"


def footer_block() -> str:
    as_of = corpus_as_of_label()
    update = f"信息库每周更新，最新更新至{as_of}。" if as_of else "信息库每周更新。"
    return f"{_FOOTER_DISCLAIMER}\n{update}"


def _with_footer(body: str) -> str:
    text = (body or "").strip()
    while text.endswith(_FOOTER_DISCLAIMER) or text.endswith("信息库每周更新。") or "信息库每周更新，最新更新至" in text.split("\n")[-1]:
        lines = text.split("\n")
        while lines and not lines[-1].strip():
            lines.pop()
        if not lines:
            break
        last = lines[-1].strip()
        if last in (_FOOTER_DISCLAIMER, "——") or last.startswith("信息库每周更新"):
            lines.pop()
            text = "\n".join(lines).strip()
            continue
        break
    foot = footer_block()
    if not text:
        return f"——\n{foot}"
    return f"{text}\n\n——\n{foot}"


def _issue_slug(answer: AgentAnswer, payload: dict[str, Any] | None = None) -> str:
    from ..issue_period import normalize_issue_slug
    p = payload or {}
    if p.get("issue"):
        return normalize_issue_slug(p["issue"])
    ctx = answer.context or {}
    iref = ctx.get("issue_ref") or {}
    if isinstance(iref, dict) and iref.get("slug"):
        return normalize_issue_slug(iref["slug"])
    return ""


def _support_label(answer: AgentAnswer, payload: dict[str, Any] | None = None) -> tuple[str, str]:
    p = payload or {}
    cs = p.get("claim_support") or answer.trace.get("claim_support") or {}
    if isinstance(cs, dict):
        return str(cs.get("support") or "").strip(), str(cs.get("reason") or "").strip()
    for b in answer.claim_bindings or []:
        if b.status == "unsupported":
            return "insufficient", b.reason or ""
        if b.status == "grounded":
            return "supported", b.reason or ""
        if b.status == "weak":
            return "insufficient", b.reason or ""
    return "", ""


def _is_orchestrated(answer: AgentAnswer, payload: dict[str, Any] | None) -> bool:
    """多源编排 / Hands 成文：禁止被 Published no_hit 模板整段替换。"""
    tr = answer.trace or {}
    if isinstance(tr.get("orchestrator"), dict):
        return True
    p = payload or {}
    if isinstance(p.get("columns"), dict) and p.get("columns"):
        return True
    if str(p.get("complexity") or "").lower() in ("complex", "medium"):
        return True
    tier = str(p.get("source_tier") or tr.get("source_tier") or "").lower()
    text = answer.text or ""
    if tier == "feishu_live" and (
        "我查到的" in text or "飞书 live" in text or "按你的目标" in text
    ):
        return True
    return False


def _failure_kind(
    answer: AgentAnswer,
    payload: dict[str, Any] | None,
    support: str,
    reason: str,
) -> str:
    """no_hit | insufficient | contradicted | permission | system_error | timeout | ok"""
    if answer.refused or answer.intent == "refuse":
        dr = (answer.deny_reason or "").lower()
        if "acl" in dr or "permission" in dr or "identity" in dr:
            return "permission"
        return "permission" if "无权" in (answer.text or "") else "ok"
    if answer.intent in ("help", "whoami", "casual", "clarify", "list_issues"):
        return "ok"
    # Orchestrator / 多源 Hands：有现场/CRM 实质内容时保留成文；
    # 整段空命中（无证据、无 hits、罐头未命中）仍走 no_hit UX，避免「材料不够」原样甩给用户。
    if _is_orchestrated(answer, payload):
        body = (answer.text or "").strip()
        if "超时" in body or "timeout" in body.lower():
            return "timeout"
        p = payload or {}
        cols = p.get("columns") if isinstance(p.get("columns"), dict) else {}
        cols_have_text = any(str(v or "").strip() for v in (cols or {}).values())
        has_live = (
            "【飞书" in body
            or "飞书侧" in body
            or "硅谷 CRM" in body
            or "【CRM" in body
            or cols_have_text
        )
        if has_live and not (
            bool(p.get("empty"))
            and not cols_have_text
            and any(m in body for m in _NO_HIT_MARKERS)
        ):
            return "ok"
        n_hits = p.get("n_hits")
        ev = list(answer.evidence_refs or [])
        if not ev:
            for b in answer.claim_bindings or []:
                ev.extend(list(getattr(b, "evidence_refs", None) or []))
        emptyish = bool(p.get("empty")) or reason in ("no_evidence", "no_hit", "empty")
        if emptyish or (
            (n_hits == 0 or n_hits is None)
            and not ev
            and any(m in body for m in _NO_HIT_MARKERS)
        ):
            return "no_hit"
        return "ok"
    if answer.intent in (
        "feishu_search",
        "feishu_doc_get",
        "feishu_calendar_list",
        "feishu_calendar_propose",
        "feishu_discuss",
        "feishu_write",
    ):
        body = (answer.text or "").strip()
        if "超时" in body or "timeout" in body.lower():
            return "timeout"
        # Hands 单工具：不要用周报 no_hit 话术
        if any(m in body for m in _NO_HIT_MARKERS):
            return "ok"
        return "ok"
    body = (answer.text or "").strip()
    if "超时" in body or "timeout" in body.lower() or reason == "timeout":
        return "timeout"
    if any(m in body for m in _NO_HIT_MARKERS) or reason in ("no_evidence", "no_hit", "empty"):
        # n_hits==0 更像 no_hit
        n_hits = (payload or {}).get("n_hits")
        if n_hits == 0 or support in ("", "insufficient", "no_evidence") or any(
            m in body for m in _NO_HIT_MARKERS
        ):
            if support == "contradicted":
                return "contradicted"
            if n_hits and int(n_hits) > 0 and support == "insufficient":
                return "insufficient"
            if any(m in body for m in _NO_HIT_MARKERS) and (not n_hits or int(n_hits or 0) == 0):
                return "no_hit"
            if support == "insufficient":
                return "insufficient"
            return "no_hit"
    if support == "contradicted":
        return "contradicted"
    if support == "insufficient":
        return "insufficient"
    if "没查成功" in body or "再试一次" in body:
        return "system_error"
    return "ok"


def _humanize_ref(ref: str, *, display_map: dict[str, str] | None = None) -> str:
    """对外可见的核对标签。内部条目号 / ev:item / ev:chunk 返回空串（不展示）。"""
    from ..issue_period import (
        display_period_for_slug,
        is_issue_date_slug,
        normalize_issue_ref,
        normalize_issue_slug,
    )

    r = normalize_issue_ref(ref or "").strip()
    if not r:
        return ""
    if r.startswith("crm:stats:"):
        parts = r.split(":")
        return f"CRM统计 {parts[2] if len(parts) > 2 else ''}={parts[3] if len(parts) > 3 else ''}".strip()
    if r.startswith("crm:cross:"):
        return "CRM×周报交叉"
    if r.startswith("crm:"):
        # crm:take:Alice / crm:person:… → 保留短标签，去掉协议前缀
        rest = r.replace("crm:", "", 1)
        return ("CRM·" + rest)[:48]
    # 内部证据指针：禁止把 item/chunk 误当成期号
    if re.match(r"^ev:(?:item|chunk|rel)(:|$)", r, re.I):
        return ""
    # ev:2026-8-17:item:4251 / ev:ctx:2026-09-15:4 → 读者可见期号
    m = re.match(r"^ev:(?:ctx:)?([^:]+)", r, re.I)
    if m:
        token = m.group(1)
        if not is_issue_date_slug(token):
            return ""
        slug = normalize_issue_slug(token)
        label = display_period_for_slug(slug, display_map)
        return f"{label} 期" if label else ""
    # 裸 item:123 / 条目号 → 不对外
    if re.search(r"(?:^|[:/])item[:/]?\d+", r, re.I):
        return ""
    if re.fullmatch(r"\d{3,6}", r):
        return ""
    if re.match(r"^条目\s*\d+", r):
        return ""
    return r[:48]


def _user_facing_check_lines(
    refs: list[str], *, limit: int = 4, display_map: dict[str, str] | None = None
) -> list[str]:
    """去重后的人话核对行（内部用；飞书正文默认不再展示「可核对」块）。"""
    seen: set[str] = set()
    out: list[str] = []
    for r in refs:
        label = _humanize_ref(r, display_map=display_map)
        if not label or label in seen:
            continue
        seen.add(label)
        out.append(f"· {label}")
        if len(out) >= limit:
            break
    return out


def _issue_periods_from_refs(
    refs: list[str], *, limit: int = 6, display_map: dict[str, str] | None = None
) -> list[str]:
    """从 evidence refs 抽出读者可见期号（与往期菜单一致）。"""
    from ..issue_period import display_period_for_slug, is_issue_date_slug, normalize_issue_slug

    seen: set[str] = set()
    out: list[str] = []
    for r in refs or []:
        label = _humanize_ref(str(r), display_map=display_map)
        # _humanize_ref 对期号返回「2026.8.31 期」
        if label.endswith(" 期"):
            lab = label[: -len(" 期")].strip()
        elif label.endswith(" 周报"):
            # 兼容旧测试/旧路径
            raw = label[: -len(" 周报")].strip()
            lab = display_period_for_slug(raw, display_map) if is_issue_date_slug(raw) else ""
        else:
            continue
        if not lab or lab in seen:
            continue
        seen.add(lab)
        out.append(lab)
        if len(out) >= limit:
            break
    # 再扫一遍 refs，防止 humanize 漏掉的日期 slug
    if len(out) < limit:
        for r in refs or []:
            m = re.match(r"^ev:(?:ctx:)?([^:]+)", str(r), re.I)
            if not m or not is_issue_date_slug(m.group(1)):
                continue
            lab = display_period_for_slug(normalize_issue_slug(m.group(1)), display_map)
            if not lab or lab in seen:
                continue
            seen.add(lab)
            out.append(lab)
            if len(out) >= limit:
                break
    return out


def _load_display_map() -> dict[str, str]:
    try:
        from .. import db
        from ..issue_period import load_published_display_map

        con = db.connect()
        try:
            return load_published_display_map(con)
        finally:
            con.close()
    except Exception:
        return {}


def _rewrite_body_for_failure(body: str, kind: str) -> str:
    if kind == "no_hit":
        # 去掉机械检索提示尾巴，换人话
        if any(m in body for m in _NO_HIT_MARKERS) or len(body) < 80:
            return _NO_HIT_UX
        return body
    if kind == "insufficient":
        if any(m in body for m in _NO_HIT_MARKERS) or "依据不足" in body:
            return _INSUFFICIENT_UX
        # 保留模型已写的谨慎结论，不叠模板
        return body
    if kind == "contradicted":
        if any(m in body for m in _NO_HIT_MARKERS):
            return _CONTRADICTED_UX
        return body
    if kind == "system_error":
        return _SYSTEM_UX
    if kind == "timeout":
        return _TIMEOUT_UX
    if kind == "permission":
        return body or _PERMISSION_UX
    return body


def format_display_text(
    answer: AgentAnswer,
    *,
    payload: dict[str, Any] | None = None,
) -> str:
    """组装飞书/产品侧可见正文：Answer + 固定免责脚注。"""
    from ..issue_period import rewrite_slugs_to_display_periods

    body = (answer.text or "").strip()
    if not (answer.refused and answer.intent == "refuse") and answer.intent not in (
        "help",
        "whoami",
        "casual",
        "clarify",
        "list_issues",
    ):
        support, reason = _support_label(answer, payload)
        kind = _failure_kind(answer, payload, support, reason)
        body = _rewrite_body_for_failure(body, kind)
        display_map = _load_display_map()
        if display_map and kind not in ("no_hit", "system_error", "timeout", "permission"):
            body = rewrite_slugs_to_display_periods(body, display_map)

    return _with_footer(body)


def enrich_answer_for_display(
    answer: AgentAnswer,
    *,
    payload: dict[str, Any] | None = None,
) -> AgentAnswer:
    """写入 trace.display_text；不改大脑判定。"""
    display = format_display_text(answer, payload=payload)
    answer.trace = dict(answer.trace or {})
    answer.trace["display_text"] = display
    support, reason = _support_label(answer, payload)
    kind = _failure_kind(answer, payload, support, reason)
    answer.trace["failure_kind"] = kind
    if payload and payload.get("claim_support"):
        answer.trace["claim_support"] = payload.get("claim_support")
    if payload and payload.get("issue"):
        answer.trace["issue"] = payload.get("issue")
    return answer


def claim_bindings_summary(bindings: list[ClaimBinding]) -> list[dict[str, Any]]:
    return [b.to_dict() for b in (bindings or [])]
