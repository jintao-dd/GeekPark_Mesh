"""群消息 → CRM 联动。记录候选；测试群里对符合的判定回复原消息。"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
from datetime import datetime, timedelta
from typing import Any, Callable

log = logging.getLogger("mesh.group_link")

DEFAULT_CHAT = "Mesh 硅谷版小报开发同步"
SHORTLIST_MAX = 5
DEMAND_DAYS = 14
# 统称本身不能单独成为找人条件
_GENERIC = frozenset({"人", "创业者", "创始人", "同事", "朋友", "大佬", "有没有人"})
_WS = re.compile(r"\s+")


def echo_enabled() -> bool:
    """测试群回帖。默认关，MESH_GROUP_LINK_ECHO=1 才发。"""
    return (os.environ.get("MESH_GROUP_LINK_ECHO") or "0").strip().lower() not in (
        "0",
        "false",
        "no",
        "off",
        "",
    )


def enabled() -> bool:
    return (os.environ.get("MESH_GROUP_LINK") or "1").strip().lower() not in (
        "0",
        "false",
        "no",
        "off",
    )


def allowlist() -> set[str]:
    raw = os.environ.get("MESH_GROUP_LINK_CHATS")
    if raw is None:
        return {DEFAULT_CHAT}
    return {x.strip() for x in raw.split(",") if x.strip()}


def chat_allowed(chat_name: str) -> bool:
    return (chat_name or "").strip() in allowlist()


def _pk(con) -> str:
    if getattr(con, "dialect", "sqlite") == "postgresql":
        return "SERIAL PRIMARY KEY"
    return "INTEGER PRIMARY KEY"


def _repair_serial(con, table: str) -> None:
    """已建成的 INTEGER 主键在 Postgres 上不会自动编号，补上序列。"""
    row = con.execute(
        """SELECT column_default FROM information_schema.columns
           WHERE table_schema='public' AND table_name=? AND column_name='id'""",
        (table,),
    ).fetchone()
    if not row:
        return
    default = row["column_default"] if hasattr(row, "keys") else row[0]
    if default:
        return
    seq = f"{table}_id_seq"
    con.execute(f"CREATE SEQUENCE IF NOT EXISTS {seq}")
    con.execute(
        f"SELECT setval('{seq}', COALESCE((SELECT MAX(id) FROM {table}), 0) + 1, false)"
    )
    con.execute(f"ALTER TABLE {table} ALTER COLUMN id SET DEFAULT nextval('{seq}')")
    con.execute(f"ALTER SEQUENCE {seq} OWNED BY {table}.id")


def ensure_tables(con) -> None:
    pk = _pk(con)
    con.execute(
        f"""CREATE TABLE IF NOT EXISTS group_link_judgments(
          id {pk},
          log_id INTEGER UNIQUE,
          chat_id TEXT, chat_name TEXT,
          speaker_open_id TEXT, speaker_name TEXT,
          kind TEXT, quote TEXT, surface TEXT,
          conditions_json TEXT, context_note TEXT,
          status TEXT, reason TEXT, created_at TEXT,
          echoed_at TEXT
        )"""
    )
    con.execute(
        f"""CREATE TABLE IF NOT EXISTS group_link_candidates(
          id {pk},
          log_id INTEGER, kind TEXT, crm_kind TEXT,
          crm_name TEXT, why TEXT, fact TEXT,
          recipient_open_id TEXT, recipient_name TEXT,
          created_at TEXT
        )"""
    )
    con.execute(
        f"""CREATE TABLE IF NOT EXISTS group_link_demands(
          id {pk},
          log_id INTEGER UNIQUE, chat_id TEXT,
          speaker_open_id TEXT, speaker_name TEXT,
          conditions_json TEXT, quote TEXT,
          expires_at TEXT, created_at TEXT
        )"""
    )
    if getattr(con, "dialect", "sqlite") == "postgresql":
        for table in ("group_link_judgments", "group_link_candidates", "group_link_demands"):
            _repair_serial(con, table)
    if not _has_column(con, "group_link_judgments", "echoed_at"):
        con.execute("ALTER TABLE group_link_judgments ADD COLUMN echoed_at TEXT")


def _has_column(con, table: str, col: str) -> bool:
    if getattr(con, "dialect", "sqlite") == "postgresql":
        row = con.execute(
            """SELECT 1 AS ok FROM information_schema.columns
               WHERE table_schema='public' AND table_name=? AND column_name=?""",
            (table, col),
        ).fetchone()
        return bool(row)
    try:
        names = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
    except Exception:
        return False
    return col in names


def _now() -> datetime:
    return datetime.now()


def _stamp(dt: datetime | None = None) -> str:
    return (dt or _now()).strftime("%Y-%m-%d %H:%M:%S")


def _norm(text: str) -> str:
    return _WS.sub("", text or "")


def _has_words(text: str) -> bool:
    return bool(re.search(r"[\u4e00-\u9fffA-Za-z0-9]", text or ""))


def _in_text(fragment: str, text: str) -> bool:
    frag = (fragment or "").strip()
    if not frag:
        return False
    if frag in (text or ""):
        return True
    return _norm(frag) in _norm(text)


def _parse_conditions(raw: Any) -> list[str]:
    if isinstance(raw, str):
        parts = re.split(r"[,，、/|]", raw)
    elif isinstance(raw, list):
        parts = [str(x) for x in raw]
    else:
        parts = []
    out: list[str] = []
    for p in parts:
        t = p.strip()
        if t and t not in out:
            out.append(t)
    return out


def _useful_conditions(conds: list[str]) -> list[str]:
    return [c for c in conds if c not in _GENERIC and len(c) >= 2]


def load_context(con, row: dict) -> list[dict]:
    """回复链 + 本群此条之前的近几条。"""
    chat_id = (row.get("chat_id") or "").strip()
    log_id = int(row.get("id") or 0)
    thread_id = (row.get("thread_id") or row.get("root_id") or "").strip()
    seen: set[int] = set()
    out: list[dict] = []

    def _add(r) -> None:
        d = dict(r)
        i = int(d.get("id") or 0)
        if not i or i in seen or i == log_id:
            return
        seen.add(i)
        out.append(d)

    if thread_id:
        for r in con.execute(
            "SELECT id, speaker_name, text FROM feishu_group_msg_log "
            "WHERE chat_id=? AND (thread_id=? OR message_id=? OR root_id=?) "
            "AND id<? ORDER BY id DESC LIMIT 6",
            (chat_id, thread_id, thread_id, thread_id, log_id),
        ).fetchall():
            _add(r)
    for r in con.execute(
        "SELECT id, speaker_name, text FROM feishu_group_msg_log "
        "WHERE chat_id=? AND id<? ORDER BY id DESC LIMIT 6",
        (chat_id, log_id),
    ).fetchall():
        _add(r)
    out.sort(key=lambda d: int(d["id"]))
    return out[-8:]


def _context_block(rows: list[dict]) -> str:
    lines = []
    for r in rows:
        who = (r.get("speaker_name") or "").strip() or "某人"
        text = (r.get("text") or "").strip().replace("\n", " ")
        if text:
            lines.append(f"{who}：{text[:300]}")
    return "\n".join(lines)


_SYSTEM = """你是极客公园 Mesh 的群消息分类器。只判断「当前消息」，上下文只用来理解它。
输出一个 JSON 对象，不要其它文字：
{"kind":"seek|named|none","quote":"","surface":"","conditions":[],"context_note":""}

kind=seek：当前消息是在找某一类人对接或要推荐（可结合上下文补全条件）。
kind=named：当前消息点到了一个具体的人或公司，包括外号。surface 填这个原词。
kind=none：普通聊天，或只说「有没有人」但没有任何方向。

quote 必须是当前消息里的连续原文。
conditions 只在 seek 时填写，每项是一个可检索条件（方向、地区、身份），例如「Agentic AI」「海外」「硬件」。
不要猜测行业或融资轮次。不要把外号解释成某个真人。"""


def classify_with_llm(text: str, context: str) -> dict:
    from . import llm

    user = f"【上下文】\n{context or '（无）'}\n\n【当前消息】\n{text}"
    data = llm.call(_SYSTEM, user, max_tokens=500, json_mode=True, task="default")
    return data if isinstance(data, dict) else {}


def _like(term: str) -> str:
    return f"%{term.strip()}%"


def _person_fact(row: dict) -> str:
    bits = [row.get("sector") or "", row.get("location") or "", row.get("headline") or ""]
    touched = (row.get("last_touched") or "").strip()
    fact = " · ".join(x.strip() for x in bits if str(x).strip())
    if touched:
        fact = (fact + f" · 最近沟通 {touched[:10]}").strip(" ·")
    return fact[:240]


def _has_substance_person(row: dict) -> bool:
    if str(row.get("headline") or "").strip():
        return True
    if str(row.get("last_touched") or "").strip():
        return True
    try:
        return int(row.get("interaction_count") or 0) > 0
    except (TypeError, ValueError):
        return bool(str(row.get("interaction_count") or "").strip() not in ("", "0"))


def _match_named(con, surface: str) -> tuple[str, list[dict], str]:
    """返回 status, hits, reason。hits 元素含 crm_kind/name/fact。"""
    s = (surface or "").strip()
    if len(s) < 2:
        return "held", [], "指称太短"
    people = con.execute(
        """SELECT display_name, aliases, headline, sector, location, company_names,
                  last_touched, interaction_count
           FROM crm_people
           WHERE display_name LIKE ? OR COALESCE(aliases,'') LIKE ?""",
        (_like(s), _like(s)),
    ).fetchall()
    solid = []
    for r in people:
        d = dict(r)
        if _has_substance_person(d):
            solid.append(d)
    if len(solid) == 1:
        p = solid[0]
        return "matched", [{
            "crm_kind": "person",
            "crm_name": p.get("display_name") or "",
            "fact": _person_fact(p),
            "why": f"点名「{s}」对上 CRM 人物",
        }], ""
    if len(solid) > 1:
        return "held", [], "同名多条，不自动推"
    companies = con.execute(
        """SELECT name, aliases, one_liner, sector, stage
           FROM crm_companies
           WHERE name LIKE ? OR COALESCE(aliases,'') LIKE ?""",
        (_like(s), _like(s)),
    ).fetchall()
    cos = []
    for r in companies:
        d = dict(r)
        if str(d.get("one_liner") or d.get("sector") or d.get("stage") or "").strip():
            cos.append(d)
    if len(cos) == 1:
        c = cos[0]
        fact = " · ".join(
            x for x in (c.get("sector") or "", c.get("stage") or "", c.get("one_liner") or "") if str(x).strip()
        )
        return "matched", [{
            "crm_kind": "company",
            "crm_name": c.get("name") or "",
            "fact": fact[:240],
            "why": f"点名「{s}」对上 CRM 公司",
        }], ""
    if len(cos) > 1:
        return "held", [], "公司重名，不自动推"
    return "held", [], "CRM 没有唯一且有内容的对应"


def _match_seek(con, conditions: list[str]) -> list[dict]:
    useful = _useful_conditions(conditions)
    if not useful:
        return []
    wheres = []
    params: list[Any] = []
    for term in useful:
        wheres.append(
            "(COALESCE(sector,'') LIKE ? OR COALESCE(location,'') LIKE ? "
            "OR COALESCE(headline,'') LIKE ? OR COALESCE(company_names,'') LIKE ? "
            "OR COALESCE(aliases,'') LIKE ? OR COALESCE(display_name,'') LIKE ?)"
        )
        params.extend([_like(term)] * 6)
    sql = (
        "SELECT display_name, headline, sector, location, company_names, "
        "last_touched, interaction_count FROM crm_people WHERE "
        + " AND ".join(wheres)
        + " ORDER BY CASE WHEN last_touched IS NOT NULL AND TRIM(last_touched)!='' THEN 0 ELSE 1 END,"
        " last_touched DESC LIMIT 30"
    )
    hits = []
    for r in con.execute(sql, tuple(params)).fetchall():
        d = dict(r)
        if not _has_substance_person(d):
            continue
        hits.append({
            "crm_kind": "person",
            "crm_name": d.get("display_name") or "",
            "fact": _person_fact(d),
            "why": "条件：" + "、".join(useful),
        })
        if len(hits) >= SHORTLIST_MAX:
            break
    return hits


def _save_judgment(con, row: dict, *, kind: str, quote: str, surface: str,
                   conditions: list[str], note: str, status: str, reason: str) -> None:
    con.execute(
        """INSERT INTO group_link_judgments(
             log_id, chat_id, chat_name, speaker_open_id, speaker_name,
             kind, quote, surface, conditions_json, context_note,
             status, reason, created_at
           ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            int(row["id"]),
            row.get("chat_id") or "",
            row.get("chat_name") or "",
            row.get("speaker_open_id") or "",
            row.get("speaker_name") or "",
            kind,
            quote,
            surface,
            json.dumps(conditions, ensure_ascii=False),
            note[:300],
            status,
            reason[:300],
            _stamp(),
        ),
    )


def _save_candidates(con, row: dict, kind: str, hits: list[dict]) -> None:
    now = _stamp()
    for h in hits:
        con.execute(
            """INSERT INTO group_link_candidates(
                 log_id, kind, crm_kind, crm_name, why, fact,
                 recipient_open_id, recipient_name, created_at
               ) VALUES (?,?,?,?,?,?,?,?,?)""",
            (
                int(row["id"]),
                kind,
                h.get("crm_kind") or "",
                h.get("crm_name") or "",
                h.get("why") or "",
                h.get("fact") or "",
                row.get("speaker_open_id") or "",
                row.get("speaker_name") or "",
                now,
            ),
        )


def _save_demand(con, row: dict, conditions: list[str], quote: str) -> None:
    exp = _stamp(_now() + timedelta(days=DEMAND_DAYS))
    con.execute(
        """INSERT INTO group_link_demands(
             log_id, chat_id, speaker_open_id, speaker_name,
             conditions_json, quote, expires_at, created_at
           ) VALUES (?,?,?,?,?,?,?,?)""",
        (
            int(row["id"]),
            row.get("chat_id") or "",
            row.get("speaker_open_id") or "",
            row.get("speaker_name") or "",
            json.dumps(_useful_conditions(conditions), ensure_ascii=False),
            quote,
            exp,
            _stamp(),
        ),
    )


def process_message(
    con,
    row: dict,
    *,
    classify: Callable[[str, str], dict] | None = None,
) -> dict:
    """对一条已入库群消息做判定。不发飞书。"""
    ensure_tables(con)
    text = (row.get("text") or "").strip()
    if not enabled():
        return {"status": "skipped", "reason": "off"}
    if not chat_allowed(str(row.get("chat_name") or "")):
        return {"status": "skipped", "reason": "chat"}
    st = str(row.get("speaker_type") or "user").strip().lower()
    if st and st != "user":
        return {"status": "skipped", "reason": "bot"}
    if not _has_words(text):
        return {"status": "skipped", "reason": "empty"}
    existed = con.execute(
        "SELECT id FROM group_link_judgments WHERE log_id=?",
        (int(row["id"]),),
    ).fetchone()
    if existed:
        return {"status": "skipped", "reason": "dup"}

    ctx_rows = load_context(con, row)
    clf = classify or classify_with_llm
    try:
        judged = clf(text, _context_block(ctx_rows)) or {}
    except Exception as e:
        log.warning("group_link classify failed log=%s: %s", row.get("id"), e)
        _save_judgment(
            con, row, kind="none", quote="", surface="", conditions=[],
            note="", status="held", reason=f"识别失败：{e}",
        )
        con.commit()
        return {"status": "held", "reason": "classify_error"}

    kind = str(judged.get("kind") or "none").strip().lower()
    if kind not in ("seek", "named", "none"):
        kind = "none"
    quote = str(judged.get("quote") or "").strip()
    surface = str(judged.get("surface") or "").strip()
    conditions = _parse_conditions(judged.get("conditions"))
    note = str(judged.get("context_note") or "").strip()

    if kind == "none":
        _save_judgment(
            con, row, kind="none", quote="", surface="", conditions=[],
            note=note, status="none", reason="",
        )
        con.commit()
        return {"status": "none", "kind": "none"}

    if not _in_text(quote, text):
        _save_judgment(
            con, row, kind=kind, quote=quote, surface=surface, conditions=conditions,
            note=note, status="held", reason="原句不在当前消息里",
        )
        con.commit()
        return {"status": "held", "reason": "quote"}

    if kind == "seek":
        useful = _useful_conditions(conditions)
        if not useful:
            _save_judgment(
                con, row, kind="seek", quote=quote, surface="", conditions=conditions,
                note=note, status="none", reason="没有可检索的方向",
            )
            con.commit()
            return {"status": "none", "kind": "seek"}
        hits = _match_seek(con, useful)
        _save_judgment(
            con, row, kind="seek", quote=quote, surface="", conditions=useful,
            note=note, status="matched" if hits else "none",
            reason="" if hits else "CRM 没有符合条件且有内容的人",
        )
        _save_demand(con, row, useful, quote)
        if hits:
            _save_candidates(con, row, "seek", hits)
        con.commit()
        return {"status": "matched" if hits else "none", "kind": "seek", "n": len(hits)}

    if not _in_text(surface, text):
        _save_judgment(
            con, row, kind="named", quote=quote, surface=surface, conditions=[],
            note=note, status="held", reason="指称不在当前消息里",
        )
        con.commit()
        return {"status": "held", "reason": "surface"}
    status, hits, reason = _match_named(con, surface)
    _save_judgment(
        con, row, kind="named", quote=quote, surface=surface, conditions=[],
        note=note, status=status, reason=reason,
    )
    if status == "matched":
        _save_candidates(con, row, "named", hits)
    con.commit()
    return {"status": status, "kind": "named", "n": len(hits), "reason": reason}


_HELD_LINE = {
    "原句不在当前消息里": "引用不在你刚发的这句里，所以没有拿前面的话去匹配。",
    "指称不在当前消息里": "这个称呼不在你刚发的这句里，所以没有拿前面的话去匹配。",
    "同名多条，不自动推": "有多条都像，不自动选。",
    "公司重名，不自动推": "有多家公司都像，不自动选。",
    "CRM 没有唯一且有内容的对应": "CRM 里没有唯一、而且有头衔或沟通记录的对应。外号不会被猜成某个真人。",
    "指称太短": "这个称呼太短，没有自动对上。",
}


def _load_conditions(raw: Any) -> list[str]:
    if isinstance(raw, list):
        return [str(x) for x in raw if str(x).strip()]
    try:
        data = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    return [str(x) for x in data if str(x).strip()]


def should_echo(judgment: dict) -> bool:
    """点名（对上或挂起）和有方向的找人要回。普通聊天、没有方向的不回。"""
    kind = str(judgment.get("kind") or "")
    status = str(judgment.get("status") or "")
    reason = str(judgment.get("reason") or "")
    if kind == "named" and status in ("matched", "held"):
        return True
    if kind == "seek" and status == "matched":
        return True
    if kind == "seek" and reason == "CRM 没有符合条件且有内容的人":
        return True
    if status == "held" and reason in ("原句不在当前消息里", "指称不在当前消息里"):
        return True
    return False


def _candidate_lines(candidates: list[dict]) -> list[str]:
    lines = []
    for i, c in enumerate(candidates, 1):
        name = str(c.get("crm_name") or "").strip()
        if not name:
            continue
        lines.append(f"{i}. {name}")
        fact = str(c.get("fact") or "").strip()
        if fact:
            lines.append(f"   {fact}")
    return lines


def render_echo(judgment: dict, candidates: list[dict], *, text: str = "") -> str:
    """给测试群的回复正文。不符合推送条件时返回空字符串。"""
    if not should_echo(judgment):
        return ""
    kind = str(judgment.get("kind") or "")
    status = str(judgment.get("status") or "")
    reason = str(judgment.get("reason") or "")
    quote = str(judgment.get("quote") or "").strip()
    surface = str(judgment.get("surface") or "").strip()
    conds = _load_conditions(judgment.get("conditions_json"))
    borrowed = [c for c in conds if c not in (text or "")]
    lines: list[str] = []
    if kind == "named" and status == "matched":
        who = surface or (candidates[0].get("crm_name") if candidates else "") or "这个称呼"
        lines.append("群联动 · 点名")
        lines.append(f"「{who}」对上了 CRM 里的一条。")
        lines.append("")
        lines.extend(_candidate_lines(candidates))
        lines.append("")
        lines.append("测试记录。没有私聊同事，也没有联系上面的人。")
    elif kind == "named" or reason in ("指称不在当前消息里",):
        who = surface or "这个称呼"
        lines.append("群联动 · 点名 · 先不列人")
        lines.append(f"「{who}」没有自动对上。")
        lines.append(_HELD_LINE.get(reason, reason or "没有自动对上。"))
        lines.append("")
        lines.append("测试记录。")
    elif status == "held" and reason == "原句不在当前消息里":
        lines.append("群联动 · 先不列人")
        lines.append("引用不在你刚发的这句里，所以没有拿前面的话去匹配。")
        lines.append("")
        lines.append("测试记录。")
    elif kind == "seek" and status == "matched":
        joined = "」「".join(conds) if conds else ""
        lines.append("群联动 · 找人")
        if quote:
            lines.append(f"你说：「{quote}」")
        if joined:
            lines.append(
                f"按「{joined}」找到 {len(candidates)} 个人。需求再留 14 天，之后新出现的符合的人会再补，同一个人不重复。"
            )
        if borrowed:
            lines.append("方向「" + "」「".join(borrowed) + "」来自前面的对话。")
        lines.append("")
        lines.extend(_candidate_lines(candidates))
        lines.append("")
        lines.append("测试记录。没有私聊同事，也没有联系上面的人。")
    elif kind == "seek":
        joined = "」「".join(conds) if conds else ""
        lines.append("群联动 · 找人")
        if quote:
            lines.append(f"你说：「{quote}」")
        if joined:
            lines.append(f"按「{joined}」一起看，现在没有同时符合、而且档案里有内容的人。")
        lines.append("需求先留 14 天。")
        if borrowed:
            lines.append("方向「" + "」「".join(borrowed) + "」来自前面的对话。")
        lines.append("")
        lines.append("测试记录。没有私聊同事。")
    else:
        return ""
    return "\n".join(line for line in lines if line is not None).strip()


def _send_reply(message_id: str, text: str, *, log_id: int) -> None:
    from .agent import feishu_api

    feishu_api.reply_message(
        message_id=message_id,
        msg_type="text",
        content={"text": text[:3500]},
        uuid=f"glink-{int(log_id)}",
    )


def deliver_echo(con, log_id: int) -> dict:
    """把已保存的判定回复到原群消息下。同一条只发一次。"""
    if not echo_enabled():
        return {"status": "skipped", "reason": "echo_off"}
    ensure_tables(con)
    row = con.execute(
        "SELECT * FROM feishu_group_msg_log WHERE id=?",
        (int(log_id),),
    ).fetchone()
    judgment = con.execute(
        "SELECT * FROM group_link_judgments WHERE log_id=?",
        (int(log_id),),
    ).fetchone()
    if not row or not judgment:
        return {"status": "skipped", "reason": "missing"}
    judged = dict(judgment)
    if str(judged.get("echoed_at") or "").strip():
        return {"status": "skipped", "reason": "already"}
    msg = dict(row)
    if not chat_allowed(str(msg.get("chat_name") or "")):
        return {"status": "skipped", "reason": "chat"}
    cands = [
        dict(r)
        for r in con.execute(
            "SELECT crm_kind, crm_name, why, fact FROM group_link_candidates WHERE log_id=? ORDER BY id",
            (int(log_id),),
        ).fetchall()
    ]
    text = render_echo(judged, cands, text=str(msg.get("text") or ""))
    if not text:
        return {"status": "skipped", "reason": "not_echo"}
    message_id = str(msg.get("message_id") or "").strip()
    if not message_id:
        return {"status": "skipped", "reason": "no_message_id"}
    _send_reply(message_id, text, log_id=int(log_id))
    con.execute(
        "UPDATE group_link_judgments SET echoed_at=? WHERE log_id=?",
        (_stamp(), int(log_id)),
    )
    con.commit()
    return {"status": "sent", "chars": len(text)}


def process_log_id(log_id: int) -> dict:
    from . import db

    con = db.connect()
    try:
        ensure_tables(con)
        row = con.execute(
            "SELECT * FROM feishu_group_msg_log WHERE id=?",
            (int(log_id),),
        ).fetchone()
        if not row:
            return {"status": "skipped", "reason": "missing"}
        result = process_message(con, dict(row))
        if result.get("reason") != "dup":
            try:
                echo = deliver_echo(con, int(log_id))
                if echo.get("status") == "sent":
                    result = {**result, "echo": "sent"}
            except Exception as e:
                log.warning("group_link echo failed log=%s: %s", log_id, e)
        return result
    finally:
        con.close()


def schedule(log_id: int | None, chat_name: str) -> None:
    if not enabled() or not log_id or not chat_allowed(chat_name):
        return

    def _run() -> None:
        try:
            process_log_id(int(log_id))
        except Exception as e:
            log.warning("group_link schedule crashed log=%s: %s", log_id, e)

    threading.Thread(target=_run, name="mesh-group-link", daemon=True).start()


def list_recent(con, *, limit: int = 30) -> list[dict]:
    ensure_tables(con)
    rows = con.execute(
        "SELECT * FROM group_link_judgments ORDER BY id DESC LIMIT ?",
        (int(limit),),
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        cands = con.execute(
            "SELECT crm_kind, crm_name, why, fact, recipient_name FROM group_link_candidates WHERE log_id=? ORDER BY id",
            (d["log_id"],),
        ).fetchall()
        d["candidates"] = [dict(x) for x in cands]
        out.append(d)
    return out
