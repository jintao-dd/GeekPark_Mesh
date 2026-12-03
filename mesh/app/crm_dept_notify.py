"""Preview 后：各部门材料 × 海外 CRM 对照，飞书通知。

五层（按部门，排除 channel=crm 回声）：
1. 已提到：实体名与 CRM 人/公司全名或整条别名精确对上
2. 方向对照：材料在关注某赛道，CRM 里有同赛道档案
3. 海外已有判断：命中的人带上 Takes / 是否潜在对象 / 最近复盘
4. 双向缺口：国内提到但 CRM 没有；海外近期有动且国内在谈同类
5. 通知：对象 + 依据摘句 + CRM 侧一句事实

测试期只推 MESH_CRM_DEPT_NOTIFY_OPEN_ID（默认杜锦涛）。
方向判断走 task=semantic；模型失败或关闭时，只用原文里出现过的 CRM 赛道词。
"""
from __future__ import annotations

import datetime
import json
import logging
import os
import re
from collections import defaultdict
from typing import Any, Callable

_log = logging.getLogger("mesh.crm_dept_notify")

_GENERIC = frozenset({
    "人", "创业者", "创始人", "同事", "朋友", "大佬", "有没有人", "公司", "团队",
    "AI", "ai", "科技", "互联网", "其他", "Other", "N/A", "NA",
})
_SKIP_TEAMS = frozenset({"外部媒体", "内容中心·数据聚合", "其他"})
_DIRECTION_SYSTEM = """你在判断一条部门材料，这个部门是不是在找、在了解、或建议关注某一类海外公司或人。
只根据原文。
报道、名单、活动里顺带出现行业词，但并不是这个部门在找这类对象，watch=false，conditions=[]。
watch=true 时，conditions 只写原文里出现过的方向或赛道词，2 到 16 个字，不要整句，不要写成具体人名或公司名。
只输出 JSON：{"watch":false,"conditions":[]} 或 {"watch":true,"conditions":["原文里的方向词"]}。"""


def enabled() -> bool:
    raw = (os.environ.get("MESH_CRM_DEPT_NOTIFY") or "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def direction_llm_enabled() -> bool:
    raw = (os.environ.get("MESH_CRM_DEPT_DIRECTION_LLM") or "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def sync_lookback_days() -> int:
    raw = (os.environ.get("MESH_CRM_DEPT_SYNC_DAYS") or "21").strip()
    try:
        n = int(raw)
    except ValueError:
        n = 21
    return max(1, min(90, n))


def notify_open_ids() -> list[str]:
    """测试期默认推送测试 open_id；可用逗号分隔覆盖多人。"""
    raw = (os.environ.get("MESH_CRM_DEPT_NOTIFY_OPEN_ID") or "").strip()
    if raw:
        return [x.strip() for x in raw.split(",") if x.strip()]
    from .presets import PUSH_TEST_OPEN_ID

    return [PUSH_TEST_OPEN_ID]


def _name_pieces(raw: str) -> list[str]:
    parts: list[str] = []
    for piece in re.split(r"[,，/、|;；\n]", raw or ""):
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


def _rows(con, sql: str, params: tuple = ()) -> list[dict]:
    try:
        return [dict(r) for r in con.execute(sql, params).fetchall()]
    except Exception:
        return []


def _exact_crm_hits(con, surface: str) -> list[dict]:
    s = (surface or "").strip()
    if len(s) < 2 or s in _GENERIC:
        return []
    found: list[dict] = []
    seen: set[str] = set()
    people = _rows(
        con,
        """SELECT notion_id, display_name, aliases, headline, sector, location,
                  company_names, last_touched
           FROM crm_people
           WHERE """
        + _ci("display_name")
        + " OR "
        + _ci("aliases"),
        (_like(s), _like(s)),
    )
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
                "sector": str(person.get("sector") or "").strip(),
                "fact": _person_fact(person),
            }
        )
    companies = _rows(
        con,
        """SELECT notion_id, name, aliases, one_liner, sector, stage
           FROM crm_companies
           WHERE """
        + _ci("name")
        + " OR "
        + _ci("aliases"),
        (_like(s), _like(s)),
    )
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
                "sector": str(company.get("sector") or "").strip(),
                "fact": _company_fact(company),
            }
        )
    return found


def _sector_labels(con) -> list[str]:
    labels: list[str] = []
    seen: set[str] = set()
    for table, col in (("crm_companies", "sector"), ("crm_people", "sector"), ("crm_takes", "scenario")):
        for row in _rows(con, f"SELECT DISTINCT {col} AS s FROM {table}"):
            for piece in _name_pieces(str(row.get("s") or "")):
                key = piece.casefold()
                if key in seen or piece in _GENERIC or len(piece) < 2:
                    continue
                seen.add(key)
                labels.append(piece)
    labels.sort(key=len, reverse=True)
    return labels


def _sectors_in_text(text: str, labels: list[str]) -> list[str]:
    raw = text or ""
    folded = raw.casefold()
    found: list[str] = []
    for lab in labels:
        if lab.casefold() in folded:
            if any(lab.casefold() in prev.casefold() and lab.casefold() != prev.casefold() for prev in found):
                continue
            found.append(lab)
    return found[:6]


def default_classify_watch(text: str) -> dict[str, Any]:
    """方向是否值得拿去对海外库。失败时由调用方退回原文赛道词。"""
    body = (text or "").strip()
    if not body or not direction_llm_enabled():
        return {"watch": False, "conditions": [], "llm": "off"}
    try:
        from . import llm

        data = llm.call(
            _DIRECTION_SYSTEM,
            body[:900],
            max_tokens=280,
            json_mode=True,
            task="semantic",
        )
    except Exception:
        _log.warning("crm_dept_notify direction classify failed", exc_info=True)
        return {"watch": False, "conditions": [], "llm": "failed"}
    if not isinstance(data, dict):
        return {"watch": False, "conditions": [], "llm": "failed"}
    conds = []
    for piece in data.get("conditions") or []:
        term = str(piece or "").strip()
        if len(term) < 2 or term in _GENERIC:
            continue
        if term.casefold() not in body.casefold():
            continue
        if term not in conds:
            conds.append(term)
    return {"watch": bool(data.get("watch")) and bool(conds), "conditions": conds[:6], "llm": "ok"}


def _direction_terms(text: str, labels: list[str], classify: Callable[[str], dict] | None) -> list[str]:
    lexical = _sectors_in_text(text, labels)
    judged = (classify or default_classify_watch)(text)
    status = str((judged or {}).get("llm") or "")
    if status in ("off", "failed") or not judged:
        return lexical
    if not judged.get("watch"):
        return []
    grounded = [c for c in (judged.get("conditions") or []) if str(c).casefold() in (text or "").casefold()]
    return grounded or lexical


def _subjects_for_sector(con, sector: str, *, skip: set[str]) -> list[dict]:
    term = (sector or "").strip()
    if len(term) < 2:
        return []
    out: list[dict] = []
    for company in _rows(
        con,
        """SELECT notion_id, name, aliases, one_liner, sector, stage
           FROM crm_companies WHERE """
        + _ci("sector"),
        (_like(term),),
    ):
        if term.casefold() not in str(company.get("sector") or "").casefold():
            continue
        key = f"company:{company.get('notion_id') or company.get('name')}"
        if key in skip:
            continue
        skip.add(key)
        out.append(
            {
                "crm_kind": "company",
                "crm_name": str(company.get("name") or "").strip(),
                "notion_id": str(company.get("notion_id") or ""),
                "sector": term,
                "fact": _company_fact(company),
            }
        )
        if sum(1 for x in out if x["crm_kind"] == "company") >= 3:
            break
    people_n = 0
    for person in _rows(
        con,
        """SELECT notion_id, display_name, headline, sector, location, company_names, last_touched
           FROM crm_people WHERE """
        + _ci("sector"),
        (_like(term),),
    ):
        if term.casefold() not in str(person.get("sector") or "").casefold():
            continue
        key = f"person:{person.get('notion_id') or person.get('display_name')}"
        if key in skip:
            continue
        skip.add(key)
        out.append(
            {
                "crm_kind": "person",
                "crm_name": str(person.get("display_name") or "").strip(),
                "notion_id": str(person.get("notion_id") or ""),
                "sector": term,
                "fact": _person_fact(person),
            }
        )
        people_n += 1
        if people_n >= 2:
            break
    return out


def _overseas_note(con, hit: dict) -> str:
    """命中的人/公司，补海外 Takes 判断。"""
    name = str(hit.get("crm_name") or "").strip()
    if len(name) < 2:
        return ""
    if hit.get("crm_kind") == "person":
        takes = _rows(
            con,
            """SELECT name, verdict, scenario, last_reviewed, is_prospect, person_names
               FROM crm_takes
               WHERE """
            + _ci("person_names")
            + " OR "
            + _ci("name")
            + " ORDER BY COALESCE(last_reviewed, '') DESC LIMIT 8",
            (_like(name), _like(name)),
        )
    else:
        takes = _rows(
            con,
            """SELECT name, verdict, scenario, last_reviewed, is_prospect, person_names
               FROM crm_takes
               WHERE """
            + _ci("name")
            + " OR "
            + _ci("scenario")
            + " OR "
            + _ci("verdict")
            + " ORDER BY COALESCE(last_reviewed, '') DESC LIMIT 8",
            (_like(name), _like(name), _like(name)),
        )
    for take in takes:
        blob = " ".join(str(take.get(k) or "") for k in ("name", "person_names", "scenario", "verdict"))
        if name.casefold() not in blob.casefold():
            continue
        verdict = str(take.get("verdict") or "").strip()
        scenario = str(take.get("scenario") or "").strip()
        reviewed = str(take.get("last_reviewed") or "")[:10]
        prospect = str(take.get("is_prospect") or "").strip()
        bits = [x for x in (verdict, scenario) if x]
        line = "；".join(bits)[:180]
        if prospect and prospect.lower() not in ("0", "false", "no", "否"):
            line = (line + " · 潜在对象").strip(" ·")
        if reviewed:
            line = (line + f" · 复盘 {reviewed}").strip(" ·")
        return line[:240]
    return ""


def _recent_takes(con, since_day: str) -> list[dict]:
    return _rows(
        con,
        """SELECT name, person_names, verdict, scenario, last_reviewed, is_prospect, last_edited_time
           FROM crm_takes
           WHERE substr(COALESCE(last_reviewed, ''),1,10) >= ?
              OR substr(COALESCE(last_edited_time, ''),1,10) >= ?
           ORDER BY COALESCE(last_reviewed, last_edited_time, '') DESC
           LIMIT 40""",
        (since_day, since_day),
    )


def _sync_for_team(takes: list[dict], text: str, sectors: list[str]) -> list[dict]:
    blob = (text or "").casefold()
    sector_keys = [s.casefold() for s in sectors if s]
    out: list[dict] = []
    seen: set[str] = set()
    for take in takes:
        person = str(take.get("person_names") or take.get("name") or "").strip()
        scenario = str(take.get("scenario") or "").strip()
        person_hit = any(p.casefold() in blob for p in _name_pieces(person))
        sector_hit = any(s and s in blob for s in sector_keys) or (
            scenario and scenario.casefold() in blob
        )
        if not person_hit and not sector_hit:
            continue
        key = f"{person}|{scenario}|{take.get('verdict')}"
        if key in seen:
            continue
        seen.add(key)
        why = "国内材料写到同一人" if person_hit else f"国内在谈同类：{scenario or '赛道'}"
        fact_bits = [str(take.get("verdict") or "").strip(), scenario]
        out.append(
            {
                "crm_name": person or scenario or "海外更新",
                "scenario": scenario,
                "why": why,
                "fact": " · ".join(x for x in fact_bits if x)[:200],
                "reviewed": str(take.get("last_reviewed") or take.get("last_edited_time") or "")[:10],
            }
        )
        if len(out) >= 5:
            break
    return out


def compare_issue_items(
    con,
    issue_id: int,
    *,
    classify_watch: Callable[[str], dict] | None = None,
    now: datetime.datetime | None = None,
) -> dict[str, Any]:
    """按部门汇总五层对照。channel=crm 的进刊材料不参与，避免自己撞自己。"""
    rows = _rows(
        con,
        """SELECT id, owner_team, entities, primary_name, text, channel, source_label
           FROM items
           WHERE issue_id=? AND blocked=0 AND merged_into IS NULL""",
        (int(issue_id),),
    )
    labels = _sector_labels(con)
    today = now or datetime.datetime.now()
    since_day = (today - datetime.timedelta(days=sync_lookback_days())).strftime("%Y-%m-%d")
    recent = _recent_takes(con, since_day)

    buckets: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "mentioned": [],
            "directions": [],
            "missing": [],
            "sync": [],
            "_text": [],
            "_sectors": [],
            "_seen": set(),
        }
    )
    for row in rows:
        team = str(row.get("owner_team") or "").strip() or "未归属"
        if team in _SKIP_TEAMS:
            continue
        if str(row.get("channel") or "").strip().lower() == "crm":
            continue
        text = str(row.get("text") or "")
        quote = text[:160]
        names = _parse_entities(row.get("entities"))
        for name in _name_pieces(str(row.get("primary_name") or "")):
            if name not in names:
                names.append(name)
        bucket = buckets[team]
        bucket["_text"].append(text)
        mentioned_names: set[str] = set()
        for name in names:
            hits = _exact_crm_hits(con, name)
            if not hits:
                if len(name) >= 2 and name not in _GENERIC:
                    bucket["missing"].append(
                        {"name": name, "item_id": row.get("id"), "quote": quote}
                    )
                continue
            mentioned_names.add(name.casefold())
            for hit in hits:
                key = f"{hit['crm_kind']}:{hit.get('notion_id') or hit['crm_name']}"
                if key in bucket["_seen"]:
                    continue
                bucket["_seen"].add(key)
                note = _overseas_note(con, hit)
                bucket["mentioned"].append(
                    {
                        **hit,
                        "item_id": row.get("id"),
                        "quote": quote,
                        "source_label": row.get("source_label") or "",
                        "overseas": note,
                        "layer": "mentioned",
                    }
                )
        terms = _direction_terms(text, labels, classify_watch)
        for term in terms:
            subjects = _subjects_for_sector(con, term, skip=bucket["_seen"])
            if not subjects:
                continue
            bucket["_sectors"].append(term)
            bucket["directions"].append(
                {
                    "sector": term,
                    "item_id": row.get("id"),
                    "quote": quote,
                    "subjects": subjects[:5],
                    "layer": "direction",
                }
            )

    teams_out: dict[str, Any] = {}
    totals = {"mentioned": 0, "directions": 0, "missing": 0, "sync": 0}
    for team, bucket in sorted(buckets.items(), key=lambda kv: kv[0]):
        # 缺口只留「一个名字完全没对上」的；已命中的名字去掉
        hit_names = {str(h.get("matched_as") or "").casefold() for h in bucket["mentioned"]}
        missing_uniq: dict[str, dict] = {}
        for gap in bucket["missing"]:
            key = str(gap.get("name") or "").casefold()
            if not key or key in hit_names or key in missing_uniq:
                continue
            missing_uniq[key] = gap
        text_all = "\n".join(bucket["_text"])
        sync = _sync_for_team(recent, text_all, bucket["_sectors"])
        mentioned = bucket["mentioned"][:30]
        directions = bucket["directions"][:8]
        missing = list(missing_uniq.values())[:20]
        if not (mentioned or directions or missing or sync):
            continue
        totals["mentioned"] += len(mentioned)
        totals["directions"] += len(directions)
        totals["missing"] += len(missing)
        totals["sync"] += len(sync)
        teams_out[team] = {
            "hit_count": len(mentioned),
            "hits": mentioned,
            "mentioned": mentioned,
            "directions": directions,
            "missing": missing,
            "sync": sync,
        }
    signal = totals["mentioned"] + totals["directions"] + totals["missing"] + totals["sync"]
    return {
        "teams": teams_out,
        "team_count": len(teams_out),
        "hit_count": totals["mentioned"],
        "signal_count": signal,
        "counts": totals,
    }


def _clip_lines(lines: list[str], limit: int = 3200) -> str:
    text = "\n".join(lines).strip()
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def render_notify_text(
    compare: dict[str, Any],
    *,
    slug: str,
    period_label: str = "",
) -> str:
    teams = compare.get("teams") or {}
    if not teams:
        return ""
    counts = compare.get("counts") or {}
    title = period_label or slug
    lines = [
        f"【Mesh 海外联动】{title}",
        (
            f"已提到 {counts.get('mentioned') or compare.get('hit_count') or 0}"
            f" · 方向 {counts.get('directions') or 0}"
            f" · 海外还没有 {counts.get('missing') or 0}"
            f" · 建议同步 {counts.get('sync') or 0}"
            f"（{compare.get('team_count') or 0} 个部门）"
        ),
        "",
    ]
    for team, block in teams.items():
        lines.append(f"· {team}")
        for h in (block.get("mentioned") or block.get("hits") or [])[:6]:
            kind = "人" if h.get("crm_kind") == "person" else "公司"
            fact = str(h.get("fact") or "").strip()
            bit = f"  已提到 [{kind}] {h.get('crm_name')}"
            if fact:
                bit += f"：{fact}"
            lines.append(bit)
            if h.get("overseas"):
                lines.append(f"    海外判断：{h.get('overseas')}")
            if h.get("quote"):
                lines.append(f"    依据：{str(h.get('quote'))[:80]}")
        for d in (block.get("directions") or [])[:4]:
            names = "、".join(
                str(s.get("crm_name") or "") for s in (d.get("subjects") or [])[:3] if s.get("crm_name")
            )
            lines.append(f"  方向「{d.get('sector')}」↔ {names or '海外库有同赛道档案'}")
            if d.get("quote"):
                lines.append(f"    依据：{str(d.get('quote'))[:80]}")
        for gap in (block.get("missing") or [])[:5]:
            lines.append(f"  国内提到、海外库还没有：{gap.get('name')}")
        for syn in (block.get("sync") or [])[:4]:
            lines.append(
                f"  建议同步：{syn.get('crm_name')}（{syn.get('why')}）"
                + (f"：{syn.get('fact')}" if syn.get("fact") else "")
            )
        lines.append("")
    lines.append(f"预览：/{slug}?preview=1")
    lines.append("（测试期先只推给你；部门负责人名单配置后按部门分发）")
    return _clip_lines(lines)


def send_feishu_text(*, open_id: str, text: str) -> dict[str, Any]:
    from .agent import feishu_api

    return feishu_api.send_message(
        receive_id=open_id,
        receive_id_type="open_id",
        msg_type="text",
        content={"text": text},
    )


def _has_signal(compare: dict[str, Any]) -> bool:
    if compare.get("signal_count"):
        return True
    return bool(compare.get("hit_count"))


def notify_compare(
    compare: dict[str, Any],
    *,
    slug: str,
    period_label: str = "",
) -> dict[str, Any]:
    if not enabled():
        return {"status": "skipped", "reason": "disabled"}
    if not _has_signal(compare):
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
    payload = {
        "recipients": sent,
        "hit_count": compare.get("hit_count"),
        "signal_count": compare.get("signal_count"),
    }
    if sent and not errors:
        return {"status": "sent", **payload}
    if sent and errors:
        return {"status": "partial", "errors": errors, **payload}
    return {"status": "failed", "errors": errors or ["no_recipients"]}


def _trim_hit(h: dict) -> dict:
    return {
        "crm_kind": h.get("crm_kind"),
        "crm_name": h.get("crm_name"),
        "matched_as": h.get("matched_as"),
        "fact": h.get("fact"),
        "overseas": h.get("overseas") or "",
        "quote": str(h.get("quote") or "")[:120],
        "item_id": h.get("item_id"),
        "layer": "mentioned",
    }


def attach_to_draft(data: dict, compare: dict[str, Any]) -> dict:
    out = dict(data or {})
    out["_crm_dept_compare"] = {
        "team_count": compare.get("team_count") or 0,
        "hit_count": compare.get("hit_count") or 0,
        "signal_count": compare.get("signal_count") or 0,
        "counts": compare.get("counts") or {},
        "teams": {
            team: {
                "hit_count": block.get("hit_count") or 0,
                "hits": [_trim_hit(h) for h in (block.get("mentioned") or block.get("hits") or [])[:12]],
                "directions": [
                    {
                        "sector": d.get("sector"),
                        "quote": str(d.get("quote") or "")[:120],
                        "subjects": [
                            {"crm_kind": s.get("crm_kind"), "crm_name": s.get("crm_name"), "fact": s.get("fact")}
                            for s in (d.get("subjects") or [])[:4]
                        ],
                    }
                    for d in (block.get("directions") or [])[:6]
                ],
                "missing": [
                    {"name": g.get("name"), "quote": str(g.get("quote") or "")[:120]}
                    for g in (block.get("missing") or [])[:12]
                ],
                "sync": [
                    {"crm_name": s.get("crm_name"), "why": s.get("why"), "fact": s.get("fact")}
                    for s in (block.get("sync") or [])[:6]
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
    classify_watch: Callable[[str], dict] | None = None,
) -> dict[str, Any]:
    """对照 + 可选通知；失败由调用方吞掉，不阻断 Preview。"""
    from . import notion_crm

    try:
        notion_crm.ensure_crm_schema(con)
    except Exception:
        pass
    compare = compare_issue_items(con, issue_id, classify_watch=classify_watch)
    notify_out: dict[str, Any] = {"status": "skipped", "reason": "notify_false"}
    if notify:
        notify_out = notify_compare(compare, slug=slug, period_label=period_label)
    draft_out = attach_to_draft(draft, compare) if isinstance(draft, dict) else None
    return {
        "compare": compare,
        "notify": notify_out,
        "draft": draft_out,
        "summary": {
            "team_count": compare.get("team_count") or 0,
            "hit_count": compare.get("hit_count") or 0,
            "signal_count": compare.get("signal_count") or 0,
            "counts": compare.get("counts") or {},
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
