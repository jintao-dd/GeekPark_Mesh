"""Preview 后：各部门材料 × CRM 精确对照，飞书通知。

测试阶段：通知只发给 MESH_CRM_DEPT_NOTIFY_OPEN_ID（默认推送测试账号 杜锦涛）。
部门→负责人名单稍后配置；匹配逻辑与通知解耦。
"""
from __future__ import annotations

import json
import logging
import os
import re
from collections import defaultdict
from typing import Any

_log = logging.getLogger("mesh.crm_dept_notify")

_GENERIC = frozenset({"人", "创业者", "创始人", "同事", "朋友", "大佬", "有没有人", "公司", "团队"})
_SKIP_TEAMS = frozenset({"外部媒体", "内容中心·数据聚合", "其他"})


def enabled() -> bool:
    raw = (os.environ.get("MESH_CRM_DEPT_NOTIFY") or "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def notify_open_ids() -> list[str]:
    """测试期默认推送测试 open_id；可用逗号分隔覆盖多人。"""
    raw = (os.environ.get("MESH_CRM_DEPT_NOTIFY_OPEN_ID") or "").strip()
    if raw:
        return [x.strip() for x in raw.split(",") if x.strip()]
    from .presets import PUSH_TEST_OPEN_ID

    return [PUSH_TEST_OPEN_ID]


def _name_pieces(raw: str) -> list[str]:
    parts: list[str] = []
    for piece in re.split(r"[,，/、|;；]", raw or ""):
        name = piece.strip()
        if len(name) >= 2 and name not in parts and name not in _GENERIC:
            parts.append(name)
    return parts


def _like(term: str) -> str:
    return f"%{(term or '').strip()}%"


def _ci(column: str) -> str:
    return f"LOWER(COALESCE({column},'')) LIKE LOWER(?)"


def _name_exact(row: dict, surface: str, field: str) -> bool:
    target = (surface or "").strip().lower()
    if not target:
        return False
    if field == "aliases":
        return any(
            piece.strip().lower() == target
            for piece in re.split(r"[,，/、|]", str(row.get("aliases") or ""))
            if piece.strip()
        )
    return str(row.get(field) or "").strip().lower() == target


def _person_fact(row: dict) -> str:
    bits = [row.get("sector") or "", row.get("location") or "", row.get("headline") or ""]
    touched = (row.get("last_touched") or "").strip()
    fact = " · ".join(x.strip() for x in bits if str(x).strip())
    if touched:
        fact = (fact + f" · 最近沟通 {touched[:10]}").strip(" ·")
    return fact[:240]


def _company_fact(row: dict) -> str:
    bits = [row.get("sector") or "", row.get("stage") or "", row.get("one_liner") or ""]
    return " · ".join(x.strip() for x in bits if str(x).strip())[:240]


def _parse_entities(raw: Any) -> list[str]:
    if isinstance(raw, list):
        vals = raw
    elif isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            vals = parsed if isinstance(parsed, list) else [raw]
        except (TypeError, ValueError, json.JSONDecodeError):
            vals = [raw]
    else:
        vals = []
    names: list[str] = []
    for piece in vals:
        for name in _name_pieces(str(piece or "")):
            if name not in names:
                names.append(name)
    return names


def _exact_crm_hits(con, surface: str) -> list[dict]:
    s = (surface or "").strip()
    if len(s) < 2 or s in _GENERIC:
        return []
    found: list[dict] = []
    seen: set[str] = set()
    try:
        people = [
            dict(r)
            for r in con.execute(
                """SELECT notion_id, display_name, aliases, headline, sector, location,
                          company_names, last_touched
                   FROM crm_people
                   WHERE """
                + _ci("display_name")
                + " OR "
                + _ci("aliases"),
                (_like(s), _like(s)),
            ).fetchall()
        ]
    except Exception:
        people = []
    for person in people:
        if not (_name_exact(person, s, "display_name") or _name_exact(person, s, "aliases")):
            continue
        nid = str(person.get("notion_id") or "")
        key = f"person:{nid or person.get('display_name')}"
        if key in seen:
            continue
        seen.add(key)
        found.append(
            {
                "crm_kind": "person",
                "crm_name": str(person.get("display_name") or "").strip(),
                "notion_id": nid,
                "matched_as": s,
                "fact": _person_fact(person),
            }
        )
    try:
        companies = [
            dict(r)
            for r in con.execute(
                """SELECT notion_id, name, aliases, one_liner, sector, stage
                   FROM crm_companies
                   WHERE """
                + _ci("name")
                + " OR "
                + _ci("aliases"),
                (_like(s), _like(s)),
            ).fetchall()
        ]
    except Exception:
        companies = []
    for company in companies:
        if not (_name_exact(company, s, "name") or _name_exact(company, s, "aliases")):
            continue
        nid = str(company.get("notion_id") or "")
        key = f"company:{nid or company.get('name')}"
        if key in seen:
            continue
        seen.add(key)
        found.append(
            {
                "crm_kind": "company",
                "crm_name": str(company.get("name") or "").strip(),
                "notion_id": nid,
                "matched_as": s,
                "fact": _company_fact(company),
            }
        )
    return found


def compare_issue_items(con, issue_id: int) -> dict[str, Any]:
    """按部门汇总：材料实体与 CRM 人/公司精确命中（排除 channel=crm 回声）。"""
    rows = con.execute(
        """SELECT id, owner_team, entities, primary_name, text, channel, source_label
           FROM items
           WHERE issue_id=? AND blocked=0 AND merged_into IS NULL""",
        (int(issue_id),),
    ).fetchall()
    by_team: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        d = dict(row)
        team = str(d.get("owner_team") or "").strip() or "未归属"
        if team in _SKIP_TEAMS:
            continue
        channel = str(d.get("channel") or "").strip().lower()
        if channel == "crm":
            continue
        names = _parse_entities(d.get("entities"))
        primary = str(d.get("primary_name") or "").strip()
        if primary:
            for name in _name_pieces(primary):
                if name not in names:
                    names.append(name)
        if not names:
            continue
        hit_map: dict[str, dict] = {}
        for name in names:
            for hit in _exact_crm_hits(con, name):
                key = f"{hit['crm_kind']}:{hit.get('notion_id') or hit['crm_name']}"
                if key not in hit_map:
                    hit_map[key] = {
                        **hit,
                        "item_id": d.get("id"),
                        "quote": str(d.get("text") or "")[:160],
                        "source_label": d.get("source_label") or "",
                    }
        if hit_map:
            by_team[team].extend(hit_map.values())

    teams_out: dict[str, Any] = {}
    total_hits = 0
    for team, hits in sorted(by_team.items(), key=lambda kv: kv[0]):
        # 同部门下去重（同一 CRM 档案只留一条，保留首个证据）
        uniq: dict[str, dict] = {}
        for h in hits:
            key = f"{h['crm_kind']}:{h.get('notion_id') or h['crm_name']}"
            if key not in uniq:
                uniq[key] = h
        arranged = list(uniq.values())
        total_hits += len(arranged)
        teams_out[team] = {
            "hit_count": len(arranged),
            "hits": arranged[:40],
        }
    return {
        "teams": teams_out,
        "team_count": len(teams_out),
        "hit_count": total_hits,
    }


def render_notify_text(
    compare: dict[str, Any],
    *,
    slug: str,
    period_label: str = "",
) -> str:
    teams = compare.get("teams") or {}
    if not teams:
        return ""
    title = period_label or slug
    lines = [
        f"【Mesh CRM 联动】{title}",
        f"本期材料与 CRM 精确对上 {compare.get('hit_count') or 0} 条（{compare.get('team_count') or 0} 个部门）。",
        "",
    ]
    for team, block in teams.items():
        hits = block.get("hits") or []
        if not hits:
            continue
        lines.append(f"· {team}（{len(hits)}）")
        for h in hits[:8]:
            kind = "人" if h.get("crm_kind") == "person" else "公司"
            fact = str(h.get("fact") or "").strip()
            bit = f"  - [{kind}] {h.get('crm_name')}"
            if fact:
                bit += f"：{fact}"
            lines.append(bit)
        if len(hits) > 8:
            lines.append(f"  - …另有 {len(hits) - 8} 条")
        lines.append("")
    lines.append(f"预览：/{slug}?preview=1")
    lines.append("（测试期先只推给你；部门负责人名单配置后按部门分发）")
    return "\n".join(lines).strip()


def send_feishu_text(*, open_id: str, text: str) -> dict[str, Any]:
    from .agent import feishu_api

    return feishu_api.send_message(
        receive_id=open_id,
        receive_id_type="open_id",
        msg_type="text",
        content={"text": text},
    )


def notify_compare(
    compare: dict[str, Any],
    *,
    slug: str,
    period_label: str = "",
) -> dict[str, Any]:
    if not enabled():
        return {"status": "skipped", "reason": "disabled"}
    if not (compare.get("hit_count") or 0):
        return {"status": "skipped", "reason": "no_hits"}
    text = render_notify_text(compare, slug=slug, period_label=period_label)
    if not text:
        return {"status": "skipped", "reason": "empty"}
    oids = notify_open_ids()
    sent: list[str] = []
    errors: list[str] = []
    for oid in oids:
        try:
            send_feishu_text(open_id=oid, text=text)
            sent.append(oid)
        except Exception as e:
            _log.warning("crm_dept_notify feishu failed open_id=%s: %s", oid, e)
            errors.append(f"{oid}:{str(e)[:120]}")
    if sent and not errors:
        return {"status": "sent", "recipients": sent, "hit_count": compare.get("hit_count")}
    if sent and errors:
        return {
            "status": "partial",
            "recipients": sent,
            "errors": errors,
            "hit_count": compare.get("hit_count"),
        }
    return {"status": "failed", "errors": errors or ["no_recipients"]}


def attach_to_draft(data: dict, compare: dict[str, Any]) -> dict:
    out = dict(data or {})
    # 草稿侧车：不进读者成文投影时由 strip 逻辑处理；先完整保留供控制台/调试
    out["_crm_dept_compare"] = {
        "team_count": compare.get("team_count") or 0,
        "hit_count": compare.get("hit_count") or 0,
        "teams": {
            team: {
                "hit_count": block.get("hit_count") or 0,
                "hits": [
                    {
                        "crm_kind": h.get("crm_kind"),
                        "crm_name": h.get("crm_name"),
                        "matched_as": h.get("matched_as"),
                        "fact": h.get("fact"),
                        "item_id": h.get("item_id"),
                    }
                    for h in (block.get("hits") or [])[:20]
                ],
            }
            for team, block in (compare.get("teams") or {}).items()
        },
    }
    return out


def run_for_issue(
    con,
    *,
    slug: str,
    issue_id: int,
    period_label: str = "",
    draft: dict | None = None,
    notify: bool = True,
) -> dict[str, Any]:
    """对照 + 可选通知；失败由调用方吞掉，不阻断 Preview。"""
    from . import notion_crm

    try:
        notion_crm.ensure_crm_schema(con)
    except Exception:
        pass
    compare = compare_issue_items(con, issue_id)
    notify_out: dict[str, Any] = {"status": "skipped", "reason": "notify_false"}
    if notify:
        notify_out = notify_compare(compare, slug=slug, period_label=period_label)
    draft_out = None
    if isinstance(draft, dict):
        draft_out = attach_to_draft(draft, compare)
    return {
        "compare": compare,
        "notify": notify_out,
        "draft": draft_out,
        "summary": {
            "team_count": compare.get("team_count") or 0,
            "hit_count": compare.get("hit_count") or 0,
            "notify": notify_out.get("status"),
        },
    }


def patch_draft_sidecar(con, issue_id: int, compare: dict[str, Any]) -> None:
    """把对照结果写回 draft_json sidecar（若草稿可解析）。"""
    col = "draft_json"
    try:
        from .publish_lane import edit_json_column

        col = edit_json_column()
    except Exception:
        col = "draft_json"
    row = con.execute(f"SELECT {col} AS j FROM issues WHERE id=?", (int(issue_id),)).fetchone()
    if not row:
        return
    try:
        data = json.loads(row["j"] or "{}")
    except (TypeError, ValueError, json.JSONDecodeError):
        return
    if not isinstance(data, dict):
        return
    data = attach_to_draft(data, compare)
    import datetime

    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    try:
        from .publish_lane import write_draft_json

        write_draft_json(
            con,
            int(issue_id),
            json.dumps(data, ensure_ascii=False),
            stamp,
        )
    except Exception:
        con.execute(
            f"UPDATE issues SET {col}=? WHERE id=?",
            (json.dumps(data, ensure_ascii=False), int(issue_id)),
        )
