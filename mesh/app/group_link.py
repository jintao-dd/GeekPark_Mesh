"""群消息 → CRM 联动。记录候选；测试群里对符合的判定回复原消息。"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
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
    con.execute(
        f"""CREATE TABLE IF NOT EXISTS group_link_demand_follows(
          id {pk},
          demand_id INTEGER NOT NULL,
          log_id INTEGER,
          crm_kind TEXT,
          notion_id TEXT,
          crm_name TEXT,
          crm_key TEXT,
          fact TEXT,
          delivery TEXT,
          created_at TEXT
        )"""
    )
    con.execute(
        f"""CREATE TABLE IF NOT EXISTS group_link_item_candidates(
          id {pk},
          notion_id TEXT,
          crm_kind TEXT,
          crm_name TEXT,
          crm_key TEXT,
          item_id INTEGER,
          issue_slug TEXT,
          primary_name TEXT,
          owner_team TEXT,
          delivery TEXT,
          created_at TEXT
        )"""
    )
    con.execute(
        f"""CREATE TABLE IF NOT EXISTS group_link_item_demands(
          id {pk},
          item_id INTEGER UNIQUE,
          issue_id INTEGER,
          issue_slug TEXT,
          owner_team TEXT,
          conditions_json TEXT,
          quote TEXT,
          created_at TEXT
        )"""
    )
    con.execute(
        """CREATE UNIQUE INDEX IF NOT EXISTS idx_gl_follow_once
           ON group_link_demand_follows(demand_id, crm_key)"""
    )
    con.execute(
        """CREATE UNIQUE INDEX IF NOT EXISTS idx_gl_item_once
           ON group_link_item_candidates(notion_id, item_id, crm_key)"""
    )
    if getattr(con, "dialect", "sqlite") == "postgresql":
        for table in (
            "group_link_judgments",
            "group_link_candidates",
            "group_link_demands",
            "group_link_demand_follows",
            "group_link_item_candidates",
            "group_link_item_demands",
        ):
            _repair_serial(con, table)
    if not _has_column(con, "group_link_item_candidates", "delivery"):
        con.execute("ALTER TABLE group_link_item_candidates ADD COLUMN delivery TEXT")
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
        out.sort(key=lambda d: int(d["id"]))
        return out[-6:]
    for r in con.execute(
        "SELECT id, speaker_name, text FROM feishu_group_msg_log "
        "WHERE chat_id=? AND id<? ORDER BY id DESC LIMIT 3",
        (chat_id, log_id),
    ).fetchall():
        _add(r)
    out.sort(key=lambda d: int(d["id"]))
    return out[-3:]


def _context_block(rows: list[dict]) -> str:
    lines = []
    for r in rows:
        who = (r.get("speaker_name") or "").strip() or "某人"
        text = (r.get("text") or "").strip().replace("\n", " ")
        if text:
            lines.append(f"{who}：{text[:300]}")
    return "\n".join(lines)


_SYSTEM = """你是极客公园 Mesh 的群消息分类器。只判断「当前消息」，上下文只用来理解指代。
输出一个 JSON 对象，不要其它文字：
{"kind":"seek|named|continue|none","quote":"","surface":"","surfaces":[],"conditions":[],"continue_as":"","context_note":""}

kind=named：当前消息里点到了具体的人或公司，包括外号。surface 填其中一个原词。点到多个时，surfaces 里逐个填写当前消息中的原词。
kind=seek：当前消息自己写出了要找的方向（行业、领域、地区、身份）。conditions 每一项都必须是当前消息里的方向原词，只留方向，不要整句。不能从更早的闲聊、内部团队猜测里借方向。
当前消息里只要写出了方向，即使带着「也行」「也可以」「多接触一下」，也是 seek，不是 continue。
kind=continue：当前消息自己没有新的人名、公司名或新方向，只是在接上一条已经对上的人或公司。例如还在问同一个人、问有没有同事能对接他、问「这样的人」。continue_as 取 same、intro、similar 之一。
same：还是上一个对象。intro：在问同事能不能对接上一个对象，不是再搜一批新人。similar：要找和上一个对象同类的人。
kind=none：普通聊天、内部团队猜测、或只说「有没有人」但没有任何方向。

quote 必须是当前消息里的连续原文。
不要猜测行业或融资轮次。不要把外号解释成某个真人。不要把「我们的某个团队」当成 CRM 里的行业。"""


def classify_with_llm(text: str, context: str) -> dict:
    from . import llm

    user = f"【上下文】\n{context or '（无）'}\n\n【当前消息】\n{text}"
    data = llm.call(_SYSTEM, user, max_tokens=500, json_mode=True, task="default")
    return data if isinstance(data, dict) else {}


def _like(term: str) -> str:
    return f"%{term.strip()}%"


def _ci(column: str) -> str:
    """大小写不敏感的包含匹配。Postgres 的 LIKE 区分大小写。"""
    return f"LOWER(COALESCE({column},'')) LIKE LOWER(?)"


def _person_fact(row: dict) -> str:
    bits = [row.get("sector") or "", row.get("location") or "", row.get("headline") or ""]
    touched = (row.get("last_touched") or "").strip()
    fact = " · ".join(x.strip() for x in bits if str(x).strip())
    if touched:
        fact = (fact + f" · 最近沟通 {touched[:10]}").strip(" ·")
    return fact[:240]


def _safe_rows(con, sql: str, params: tuple) -> list[dict]:
    try:
        return [dict(r) for r in con.execute(sql, params).fetchall()]
    except Exception:
        return []


def _first_name(raw: str) -> str:
    text = (raw or "").replace("，", ",").replace("、", ",")
    return text.split(",")[0].strip()


def _alias_note(display_name: str, aliases: str) -> str:
    base = (display_name or "").strip().lower()
    parts = []
    for piece in re.split(r"[,，/、|]", aliases or ""):
        name = piece.strip()
        if name and name.lower() != base and name not in parts:
            parts.append(name)
    return "、".join(parts[:3])


def _company_row(con, company_names: str) -> dict:
    name = _first_name(company_names)
    if not name:
        return {}
    rows = _safe_rows(
        con,
        f"""SELECT name, one_liner, sector, stage FROM crm_companies
           WHERE LOWER(name)=LOWER(?) OR {_ci('aliases')} LIMIT 1""",
        (name, _like(name)),
    )
    return rows[0] if rows else {}


def _person_brief(con, person: dict) -> str:
    """点名回复用的档案简介。不含邮箱、微信、LinkedIn。"""
    display = str(person.get("display_name") or "").strip()
    alias = _alias_note(display, str(person.get("aliases") or ""))
    headline = str(person.get("headline") or "").strip()
    company = _first_name(str(person.get("company_names") or ""))
    sector = str(person.get("sector") or "").strip()
    location = str(person.get("location") or "").strip()
    who = display or "这个人"
    if alias:
        who += f"，也叫 {alias}"
    role = headline
    if company and company.lower() not in role.lower():
        role = f"{company} 的 {role}" if role else f"在 {company}"
    bits = [role] if role else []
    if location:
        bits.append(f"人在 {location}")
    sentence = who + "。"
    if bits:
        sentence += "，".join(bits) + "。"
    comp = _company_row(con, company)
    extra = []
    comp_sector = str(comp.get("sector") or "").strip()
    if comp_sector and comp_sector != sector:
        extra.append(f"赛道 {comp_sector}")
    elif sector:
        extra.append(f"赛道 {sector}")
    stage = str(comp.get("stage") or "").strip()
    if stage:
        extra.append(f"阶段 {stage}")
    one = str(comp.get("one_liner") or "").strip()
    if one:
        extra.append(one)
    if extra:
        sentence += "公司：" + "，".join(extra) + "。"
    talks = _safe_rows(
        con,
        """SELECT title, date_start FROM crm_interactions
           WHERE """ + _ci("people_names") + """
           ORDER BY date_start DESC LIMIT 3""",
        (_like(display),),
    ) if display else []
    if talks:
        shown = []
        for t in talks:
            title = str(t.get("title") or "").strip()
            if not title:
                continue
            day = str(t.get("date_start") or "")[:10]
            shown.append(f"{day} {title}".strip())
        sentence += "最近沟通：" + "；".join(shown) + "。" if shown else "还没有沟通记录。"
    else:
        sentence += "还没有沟通记录。"
    takes = _safe_rows(
        con,
        """SELECT name, verdict FROM crm_takes
           WHERE """ + _ci("person_names") + """ LIMIT 2""",
        (_like(display),),
    ) if display else []
    notes = []
    for t in takes:
        verdict = str(t.get("verdict") or "").strip()
        label = str(t.get("name") or "").strip()
        if verdict or label:
            notes.append(verdict or label)
    if notes:
        sentence += "判断：" + "；".join(notes) + "。"
    return sentence[:800]


def _company_brief(con, company: dict) -> str:
    name = str(company.get("name") or "").strip()
    sentence = (name or "这家公司") + "。"
    bits = []
    sector = str(company.get("sector") or "").strip()
    stage = str(company.get("stage") or "").strip()
    one = str(company.get("one_liner") or "").strip()
    if sector:
        bits.append(f"赛道 {sector}")
    if stage:
        bits.append(f"阶段 {stage}")
    if one:
        bits.append(one)
    if bits:
        sentence += "，".join(bits) + "。"
    else:
        sentence += "档案里还没有赛道、阶段或介绍。"
    people = _safe_rows(
        con,
        """SELECT display_name, headline, company_names FROM crm_people
           WHERE """ + _ci("company_names") + " OR " + _ci("headline") + """ LIMIT 20""",
        (_like(name), _like(name)),
    ) if name else []
    names = []
    for person in people:
        blob = f"{person.get('headline') or ''}\n{person.get('company_names') or ''}"
        shown = str(person.get("display_name") or "").strip()
        if shown and shown not in names and _term_in_text(blob, name):
            names.append(shown)
        if len(names) >= 5:
            break
    if names:
        sentence += "档案里的相关的人：" + "、".join(names) + "。"
    return sentence[:800]


def _is_colleague(con, chat_id: str, name: str) -> bool:
    if not chat_id or not name:
        return False
    rows = _safe_rows(
        con,
        """SELECT 1 AS ok FROM feishu_chat_roster
           WHERE chat_id=? AND display_name=? LIMIT 1""",
        (chat_id, name),
    )
    return bool(rows)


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


def _prefer_exact(rows: list[dict], surface: str, fields: tuple[str, ...]) -> list[dict]:
    """全名或整个别名对上时，不用名字里只是带了这几个字的其他档案。"""
    exact = [row for row in rows if any(_name_exact(row, surface, field) for field in fields)]
    return exact or rows


def _match_named(con, surface: str, *, chat_id: str = "") -> tuple[str, list[dict], str]:
    """返回 status, hits, reason。hits 元素含 crm_kind/name/fact。"""
    s = (surface or "").strip()
    if len(s) < 2:
        return "held", [], "指称太短"
    if _is_colleague(con, chat_id, s):
        return "held", [], "这是群里的同事"
    people = con.execute(
        """SELECT display_name, aliases, headline, sector, location, company_names,
                  last_touched, interaction_count
           FROM crm_people
           WHERE """ + _ci("display_name") + " OR " + _ci("aliases"),
        (_like(s), _like(s)),
    ).fetchall()
    solid = _prefer_exact([dict(r) for r in people], s, ("display_name", "aliases"))
    if len(solid) == 1:
        p = solid[0]
        if _is_colleague(con, chat_id, str(p.get("display_name") or "")):
            return "held", [], "这是群里的同事"
        return "matched", [{
            "crm_kind": "person",
            "crm_name": p.get("display_name") or "",
            "fact": _person_brief(con, p),
            "why": f"点名「{s}」对上 CRM 人物",
        }], ""
    if len(solid) > 1:
        return "held", [], "同名多条，不自动推"
    companies = con.execute(
        """SELECT name, aliases, one_liner, sector, stage
           FROM crm_companies
           WHERE """ + _ci("name") + " OR " + _ci("aliases"),
        (_like(s), _like(s)),
    ).fetchall()
    cos = _prefer_exact([dict(r) for r in companies], s, ("name", "aliases"))
    if len(cos) == 1:
        c = cos[0]
        return "matched", [{
            "crm_kind": "company",
            "crm_name": c.get("name") or "",
            "fact": _company_brief(con, c),
            "why": f"点名「{s}」对上 CRM 公司",
        }], ""
    if len(cos) > 1:
        return "held", [], "公司重名，不自动推"
    mentioned = _mention_people(con, s, chat_id=chat_id)
    if mentioned:
        return "matched", mentioned, ""
    return "held", [], "CRM 没有唯一对应"


def _mention_people(con, surface: str, *, chat_id: str = "") -> list[dict]:
    """名字没对上时，把头衔或公司字段里写到这个名字的人列出来。"""
    rows = con.execute(
        """SELECT display_name, aliases, headline, sector, location, company_names,
                  last_touched, interaction_count
           FROM crm_people
           WHERE """ + _ci("headline") + " OR " + _ci("company_names") + """
           ORDER BY CASE WHEN last_touched IS NOT NULL AND TRIM(last_touched)!='' THEN 0 ELSE 1 END,
                    last_touched DESC LIMIT 40""",
        (_like(surface), _like(surface)),
    ).fetchall()
    hits = []
    for row in rows:
        person = dict(row)
        blob = f"{person.get('headline') or ''}\n{person.get('company_names') or ''}"
        if not _term_in_text(blob, surface):
            continue
        display = str(person.get("display_name") or "").strip()
        if not display or _is_colleague(con, chat_id, display):
            continue
        hits.append({
            "crm_kind": "person",
            "crm_name": display,
            "fact": _person_brief(con, person),
            "why": f"点名「{surface}」出现在档案里",
        })
        if len(hits) >= SHORTLIST_MAX:
            break
    return hits


_SEEK_COLS = ("sector", "location", "headline", "company_names", "aliases", "display_name")
_SHORT_LATIN = re.compile(r"^[A-Za-z][A-Za-z0-9+\-]{0,2}$")


def _term_in_text(text: str, term: str) -> bool:
    hay = text or ""
    needle = (term or "").strip()
    if len(needle) < 2:
        return False
    if _SHORT_LATIN.fullmatch(needle):
        return re.search(
            rf"(?<![A-Za-z0-9]){re.escape(needle)}(?![A-Za-z0-9])",
            hay,
            flags=re.IGNORECASE,
        ) is not None
    return needle.casefold() in hay.casefold()


def _blob_matches(blob: str, groups: list[list[str]]) -> bool:
    return all(any(_term_in_text(blob, term) for term in group) for group in groups)


def _row_matches_groups(row: dict, groups: list[list[str]]) -> bool:
    blob = "\n".join(str(row.get(col) or "") for col in _SEEK_COLS)
    return _blob_matches(blob, groups)


def _company_fact(row: dict) -> str:
    bits = [row.get("sector") or "", row.get("stage") or "", row.get("one_liner") or ""]
    return " · ".join(str(x).strip() for x in bits if str(x).strip())[:240]


def _match_companies(con, groups: list[list[str]], useful: list[str], skip: set[str]) -> list[dict]:
    cols = ("name", "aliases", "one_liner", "sector", "stage")
    wheres = []
    params: list[Any] = []
    for group in groups:
        ors = []
        for term in group:
            ors.append("(" + " OR ".join(_ci(col) for col in cols[:4]) + ")")
            params.extend([_like(term)] * 4)
        wheres.append("(" + " OR ".join(ors) + ")")
    sql = "SELECT name, aliases, one_liner, sector, stage FROM crm_companies WHERE " + " AND ".join(wheres)
    hits = []
    try:
        rows = [dict(r) for r in con.execute(sql, tuple(params)).fetchall()]
    except Exception:
        return []
    for row in rows:
        blob = "\n".join(str(row.get(col) or "") for col in cols)
        if not _blob_matches(blob, groups):
            continue
        name = str(row.get("name") or "").strip()
        if not name or name.casefold() in skip:
            continue
        hits.append({
            "crm_kind": "company",
            "crm_name": name,
            "fact": _company_fact(row),
            "why": "条件：" + "、".join(useful),
        })
    return hits


def _match_seek(con, conditions: list[str], *, exclude: set[str] | None = None) -> list[dict]:
    useful = _useful_conditions(conditions)
    groups = _lexical_groups(con, useful)
    if not groups:
        return []
    wheres = []
    params: list[Any] = []
    for group in groups:
        ors = []
        for term in group:
            ors.append("(" + " OR ".join(_ci(col) for col in _SEEK_COLS) + ")")
            params.extend([_like(term)] * len(_SEEK_COLS))
        wheres.append("(" + " OR ".join(ors) + ")")
    sql = (
        "SELECT display_name, headline, sector, location, company_names, "
        "last_touched, interaction_count FROM crm_people WHERE "
        + " AND ".join(wheres)
    )
    rows = [dict(r) for r in con.execute(sql, tuple(params)).fetchall()]
    rows = [row for row in rows if _row_matches_groups(row, groups)]
    skip = {name.casefold() for name in (exclude or set()) if str(name).strip()}
    filled = []
    empty = []
    for row in rows:
        if str(row.get("display_name") or "").casefold() in skip:
            continue
        if str(row.get("last_touched") or "").strip():
            filled.append(row)
        else:
            empty.append(row)
    filled.sort(key=lambda row: str(row.get("last_touched") or ""), reverse=True)
    people = []
    for person in filled + empty:
        people.append({
            "crm_kind": "person",
            "crm_name": person.get("display_name") or "",
            "fact": _person_fact(person),
            "why": "条件：" + "、".join(useful),
        })
    companies = _match_companies(con, groups, useful, skip)
    if companies and len(people) >= SHORTLIST_MAX:
        people = people[: SHORTLIST_MAX - 1]
    else:
        people = people[:SHORTLIST_MAX]
    room = SHORTLIST_MAX - len(people)
    return people + companies[:room]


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


def _last_topic(con, row: dict, *, min_log_id: int = 0) -> dict | None:
    chat_id = str(row.get("chat_id") or "")
    log_id = int(row.get("id") or 0)
    if not chat_id:
        return None
    found = con.execute(
        """SELECT * FROM group_link_judgments
           WHERE chat_id=? AND log_id<? AND log_id>=? AND status='matched'
             AND kind IN ('named','seek','continue')
           ORDER BY log_id DESC LIMIT 1""",
        (chat_id, log_id, int(min_log_id)),
    ).fetchone()
    return dict(found) if found else None


def _topic_name(con, topic: dict) -> str:
    surface = str(topic.get("surface") or "").strip()
    if surface:
        return surface
    hit = con.execute(
        "SELECT crm_name FROM group_link_candidates WHERE log_id=? ORDER BY id LIMIT 1",
        (int(topic["log_id"]),),
    ).fetchone()
    if not hit:
        return ""
    return str(dict(hit).get("crm_name") or "").strip()


def _parse_surfaces(judged: dict, text: str) -> list[str]:
    raw = judged.get("surfaces")
    if not isinstance(raw, list) or not raw:
        one = str(judged.get("surface") or "").strip()
        raw = [one] if one else []
    out: list[str] = []
    for item in raw:
        name = str(item or "").strip()
        if name and _in_text(name, text) and name not in out:
            out.append(name)
    return out


def _grounded_conditions(conds: list[str], text: str) -> list[str]:
    return [c for c in _useful_conditions(conds) if _in_text(c, text)]


_TRAIL = ("相关的人", "相关的", "相关", "领域的", "领域", "方向的", "方向", "方面", "行业")

_DIRECTION_SYSTEM = """只看当前消息，不要从上下文借方向。
当前消息有没有自己写出新的寻找方向（行业、领域、地区或身份）？
「也行」「也可以」「多接触一下」只要带着方向，就算有。
只输出 JSON：{"has_direction":false,"conditions":[]}
conditions 只填方向在当前消息里的原词，不要整句，不要「也行」「相关的」这种接话。
没有新方向时 has_direction 为 false，conditions 为空。"""

_VARIANT_SYSTEM = """下面这些英文来自 CRM 档案，赛道和地区是全量，不是抽样。
为每个中文方向选出所有同一个方向的词或整段原文，不要漏掉同一种写法。
输入 JSON：{"directions":[],"crm_english":[]}。只输出 {"variants":{"原词":["从 crm_english 里选的词"]}}。
不能选列表以外的词，不能换成另一个行业。"""

_LATIN = re.compile(r"[A-Z]{2}|[A-Za-z][A-Za-z0-9+\-]{2,}")


def _shorten_phrase(term: str) -> list[str]:
    """去掉「相关的」「领域」这类接话，留下方向本身。"""
    cur = (term or "").strip()
    if len(cur) < 2:
        return []
    out = [cur]
    changed = True
    while changed:
        changed = False
        for suf in _TRAIL:
            if cur.endswith(suf) and len(cur) - len(suf) >= 2:
                cur = cur[: -len(suf)].strip()
                if cur and cur not in out:
                    out.append(cur)
                changed = True
                break
    return out


def _direction_conditions(text: str) -> list[str]:
    """continue 之后再看一眼：当前句自己写出了方向，就改按这个方向找。"""
    from . import llm

    data = llm.call(
        _DIRECTION_SYSTEM,
        f"【当前消息】\n{text}",
        max_tokens=300,
        json_mode=True,
        task="default",
    )
    if not isinstance(data, dict) or not data.get("has_direction"):
        return []
    return _grounded_conditions(_parse_conditions(data.get("conditions")), text)


def _add_label(ordered: list[str], seen: set[str], value: str) -> None:
    text = " ".join(str(value or "").split())
    if not (2 <= len(text) <= 80):
        return
    key = text.lower()
    if key in seen:
        return
    seen.add(key)
    ordered.append(text)


def _corpus_vocab(con) -> tuple[list[str], list[str]]:
    """赛道和地区原文在前，头衔里的英文词在后。"""
    phrases: list[str] = []
    words: list[str] = []
    seen: set[str] = set()

    def take_phrases(sql: str) -> None:
        try:
            rows = con.execute(sql).fetchall()
        except Exception:
            return
        for row in rows:
            for value in list(row):
                _add_label(phrases, seen, str(value or ""))

    def take_tokens(sql: str) -> None:
        try:
            rows = con.execute(sql).fetchall()
        except Exception:
            return
        for row in rows:
            for value in list(row):
                for tok in _LATIN.findall(str(value or "")):
                    _add_label(words, seen, tok)

    for sql in (
        "SELECT sector FROM crm_people",
        "SELECT sector FROM crm_companies",
        "SELECT location FROM crm_people",
    ):
        take_phrases(sql)
    for sql in (
        "SELECT headline, company_names, aliases, display_name FROM crm_people",
        "SELECT name, aliases, one_liner FROM crm_companies",
    ):
        take_tokens(sql)
    return phrases, words


def _corpus_labels(con) -> list[str]:
    phrases, words = _corpus_vocab(con)
    return phrases + words


def _expand_languages(conds: list[str], labels: list[str] | None = None) -> dict:
    """同一方向的英文短词。只能从档案里已经出现的词里选。"""
    from . import llm

    if not conds:
        return {}
    data = llm.call(
        _VARIANT_SYSTEM,
        json.dumps({"directions": conds, "crm_english": labels or []}, ensure_ascii=False),
        max_tokens=8000,
        json_mode=True,
        task="default",
    )
    if not isinstance(data, dict):
        return {}
    raw = data.get("variants")
    return raw if isinstance(raw, dict) else {}


_CONFIRM_SYSTEM = """判断这些英文是不是和中文方向同一件事。
输入 {"directions":[],"proposed":{"方向":["英文"]}}。
只输出 {"variants":{"方向":["仍是同一件事的英文"]}}。
不是同一件事的删掉。不确定也删掉。不能新增列表里没有的词。"""


def _keep_same_direction(conds: list[str], extra: dict) -> dict:
    """丢掉和中文方向不是同一件事的英文。模型失败时保留原选择。"""
    from . import llm

    if not extra:
        return {}
    data = llm.call(
        _CONFIRM_SYSTEM,
        json.dumps({"directions": conds, "proposed": extra}, ensure_ascii=False),
        max_tokens=4000,
        json_mode=True,
        task="default",
    )
    raw = data.get("variants") if isinstance(data, dict) else None
    if not isinstance(raw, dict):
        return extra
    kept: dict = {}
    for key, vals in extra.items():
        src = vals if isinstance(vals, list) else [vals]
        allowed = {str(item).strip().lower() for item in (raw.get(key) or [])}
        kept[key] = [item for item in src if str(item).strip().lower() in allowed]
    return kept


def _has_variant(extra: dict) -> bool:
    for vals in extra.values():
        if isinstance(vals, str) and vals.strip():
            return True
        if isinstance(vals, list) and any(str(item).strip() for item in vals):
            return True
    return False


def _lexical_groups(con, conds: list[str]) -> list[list[str]]:
    """每个方向一组。组内是中文短词，以及档案里确实有的英文短词。"""
    groups = [_shorten_phrase(c) for c in conds]
    groups = [g for g in groups if g]
    seeds: list[str] = []
    for group in groups:
        for token in group:
            if token not in seeds:
                seeds.append(token)
    try:
        phrases, words = _corpus_vocab(con)
    except Exception:
        log.warning("group_link corpus labels failed", exc_info=True)
        phrases, words = [], []
    labels = phrases + words
    known = {item.lower() for item in labels}
    try:
        extra = _expand_languages(seeds, labels) or {}
    except Exception:
        log.warning("group_link language expand failed", exc_info=True)
        extra = {}
    if not isinstance(extra, dict):
        extra = {}
    if phrases and not _has_variant(extra):
        try:
            extra = _expand_languages(seeds, phrases) or {}
        except Exception:
            log.warning("group_link language retry failed", exc_info=True)
            extra = {}
        if not isinstance(extra, dict):
            extra = {}
    try:
        extra = _keep_same_direction(seeds, extra) or {}
    except Exception:
        log.warning("group_link direction confirm failed", exc_info=True)
    if not isinstance(extra, dict):
        extra = {}
    for group in groups:
        for key, vals in extra.items():
            if str(key) not in group:
                continue
            if isinstance(vals, str):
                vals = [vals]
            if not isinstance(vals, list):
                continue
            for val in vals:
                token = str(val or "").strip()
                if (
                    token
                    and 2 <= len(token) <= 80
                    and token.lower() in known
                    and token not in group
                ):
                    group.append(token)
    return groups


def _org_names(con) -> list[str]:
    names: list[str] = []
    seen: set[str] = set()

    def add(value: str) -> None:
        for piece in re.split(r"[,，/、|]", value or ""):
            name = piece.strip()
            key = name.casefold()
            if len(name) < 2 or key in seen:
                continue
            seen.add(key)
            names.append(name)

    for sql in (
        "SELECT name, aliases FROM crm_companies",
        "SELECT company_names FROM crm_people",
    ):
        try:
            rows = con.execute(sql).fetchall()
        except Exception:
            continue
        for row in rows:
            for value in list(row):
                add(str(value or ""))
    return names


def _similar_terms(con, person: dict) -> list[str]:
    terms = []
    sector = str(person.get("sector") or "").strip()
    company = _first_name(str(person.get("company_names") or ""))
    if sector:
        terms.append(sector)
    if company and company not in terms:
        terms.append(company)
    if terms:
        return terms
    headline = str(person.get("headline") or "").strip()
    if not headline:
        return []
    for name in _org_names(con):
        if _term_in_text(headline, name) and name not in terms:
            terms.append(name)
        if len(terms) >= 4:
            break
    return terms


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
    floor = min((int(item["id"]) for item in ctx_rows), default=int(row["id"]))
    topic = _last_topic(con, row, min_log_id=floor)
    ctx = _context_block(ctx_rows)
    if topic:
        ctx = f"上一条对上的对象：{_topic_name(con, topic) or '（未记下名字）'}。\n{ctx}"
    clf = classify or classify_with_llm
    try:
        judged = clf(text, ctx) or {}
    except Exception as e:
        log.warning("group_link classify failed log=%s: %s", row.get("id"), e)
        _save_judgment(
            con, row, kind="none", quote="", surface="", conditions=[],
            note="", status="held", reason=f"识别失败：{e}",
        )
        con.commit()
        return {"status": "held", "reason": "classify_error"}

    kind = str(judged.get("kind") or "none").strip().lower()
    if kind not in ("seek", "named", "continue", "none"):
        kind = "none"
    quote = str(judged.get("quote") or "").strip()
    surface = str(judged.get("surface") or "").strip()
    conditions = _grounded_conditions(_parse_conditions(judged.get("conditions")), text)
    note = str(judged.get("context_note") or "").strip()
    continue_as = str(judged.get("continue_as") or "").strip().lower()
    if continue_as not in ("same", "intro", "similar"):
        continue_as = "same"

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

    if kind == "continue":
        try:
            extra = _direction_conditions(text)
        except Exception:
            log.warning("group_link direction check failed log=%s", row.get("id"), exc_info=True)
            extra = []
        if extra:
            kind = "seek"
            conditions = extra

    if kind == "continue":
        return _finish_continue(
            con, row, quote=quote, note=note, continue_as=continue_as, topic=topic,
        )

    if kind == "seek":
        if not conditions:
            _save_judgment(
                con, row, kind="seek", quote=quote, surface="", conditions=[],
                note=note, status="none", reason="没有可检索的方向",
            )
            con.commit()
            return {"status": "none", "kind": "seek"}
        hits = _match_seek(con, conditions)
        _save_judgment(
            con, row, kind="seek", quote=quote, surface="", conditions=conditions,
            note=note, status="matched" if hits else "none",
            reason="" if hits else "CRM 没有符合条件的人",
        )
        _save_demand(con, row, conditions, quote)
        if hits:
            _save_candidates(con, row, "seek", hits)
        con.commit()
        return {"status": "matched" if hits else "none", "kind": "seek", "n": len(hits)}

    surfaces = _parse_surfaces(judged, text)
    if not surfaces:
        _save_judgment(
            con, row, kind="named", quote=quote, surface=surface, conditions=[],
            note=note, status="held", reason="指称不在当前消息里",
        )
        con.commit()
        return {"status": "held", "reason": "surface"}
    hits: list[dict] = []
    held_reason = ""
    for name in surfaces:
        status, found, reason = _match_named(con, name, chat_id=str(row.get("chat_id") or ""))
        if status == "matched":
            for hit in found:
                if _same_as_last(con, topic, hit.get("crm_name") or ""):
                    hit["why"] = "repeat"
                    hit["fact"] = ""
            hits.extend(found)
        elif not held_reason:
            held_reason = reason
    if not hits:
        _save_judgment(
            con, row, kind="named", quote=quote, surface=surfaces[0], conditions=[],
            note=note, status="held", reason=held_reason or "CRM 没有唯一对应",
        )
        con.commit()
        return {"status": "held", "kind": "named", "n": 0, "reason": held_reason}
    reason = "repeat" if hits and all(h.get("why") == "repeat" for h in hits) else held_reason
    _save_judgment(
        con, row, kind="named", quote=quote, surface="、".join(surfaces), conditions=[],
        note=note, status="matched", reason=reason,
    )
    _save_candidates(con, row, "named", hits)
    con.commit()
    return {"status": "matched", "kind": "named", "n": len(hits), "reason": reason}


def _same_as_last(con, topic: dict | None, name: str) -> bool:
    if not topic or not name:
        return False
    if str(topic.get("surface") or "").strip() == name:
        return True
    return _topic_name(con, topic) == name


def _finish_continue(
    con,
    row: dict,
    *,
    quote: str,
    note: str,
    continue_as: str,
    topic: dict | None,
) -> dict:
    if not topic:
        _save_judgment(
            con, row, kind="continue", quote=quote, surface="", conditions=[],
            note=note, status="none", reason="没有上一条可接的对象",
        )
        con.commit()
        return {"status": "none", "kind": "continue"}
    if str(topic.get("kind") or "") == "seek":
        conds = _load_conditions(topic.get("conditions_json"))
        if continue_as == "similar":
            shown = {
                str(dict(item).get("crm_name") or "")
                for item in con.execute(
                    "SELECT crm_name FROM group_link_candidates WHERE log_id=?",
                    (int(topic["log_id"]),),
                ).fetchall()
            }
            hits = _match_seek(con, conds, exclude=shown) if conds else []
            reason = "more" if hits else "没有更多"
            _save_judgment(
                con, row, kind="continue", quote=quote, surface="、".join(conds),
                conditions=conds, note=note, status="matched" if hits else "none",
                reason=reason,
            )
            if hits:
                _save_candidates(con, row, "continue", hits)
            con.commit()
            return {
                "status": "matched" if hits else "none",
                "kind": "continue",
                "n": len(hits),
                "reason": reason,
            }
        _save_judgment(
            con, row, kind="continue", quote=quote, surface="", conditions=conds,
            note=note, status="matched", reason="same",
        )
        con.commit()
        return {"status": "matched", "kind": "continue", "reason": "same"}
    name = _topic_name(con, topic)
    if continue_as == "similar":
        people = _safe_rows(
            con,
            """SELECT display_name, aliases, headline, sector, location, company_names,
                      last_touched, interaction_count
               FROM crm_people WHERE display_name=? LIMIT 1""",
            (name,),
        )
        person = people[0] if people else {}
        terms = _similar_terms(con, person)
        hits = _match_seek(con, terms, exclude={name}) if terms else []
        hits = hits[:SHORTLIST_MAX]
        reason = "" if hits else ("档案里没有能找同类的方向" if not terms else "没有同类")
        _save_judgment(
            con, row, kind="continue", quote=quote, surface=name, conditions=terms,
            note=note, status="matched" if hits else "none", reason=reason or "similar",
        )
        if hits:
            _save_candidates(con, row, "continue", hits)
        con.commit()
        return {"status": "matched" if hits else "none", "kind": "continue", "n": len(hits), "reason": reason or "similar"}
    reason = "intro" if continue_as == "intro" else "repeat"
    _save_judgment(
        con, row, kind="continue", quote=quote, surface=name, conditions=[],
        note=note, status="matched", reason=reason,
    )
    if name:
        _save_candidates(con, row, "continue", [{
            "crm_kind": "person" if str(topic.get("kind") or "") != "company" else "company",
            "crm_name": name,
            "fact": "",
            "why": reason,
        }])
    con.commit()
    return {"status": "matched", "kind": "continue", "n": 1 if name else 0, "reason": reason}


_HELD_LINE = {
    "原句不在当前消息里": "引用不在你刚发的这句里，所以没有拿前面的话去匹配。",
    "指称不在当前消息里": "这个称呼不在你刚发的这句里，所以没有拿前面的话去匹配。",
    "同名多条，不自动推": "有多条都像，不自动选。",
    "公司重名，不自动推": "有多家公司都像，不自动选。",
    "CRM 没有唯一对应": "CRM 里没有对得上的唯一记录。外号不会被猜成某个真人。",
    "CRM 没有唯一且有内容的对应": "CRM 里没有对得上的唯一记录。外号不会被猜成某个真人。",
    "指称太短": "这个称呼太短，没有自动对上。",
    "这是群里的同事": "这是群里的同事，不把同事档案当外部联系人发出来。",
}


_FOOT = "测试记录"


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
    if kind == "continue" and status == "matched":
        return True
    if kind == "continue" and reason in ("没有同类", "档案里没有能找同类的方向", "没有更多"):
        return True
    if kind == "seek" and status == "matched":
        return True
    if kind == "seek" and reason in ("CRM 没有符合条件的人", "CRM 没有符合条件且有内容的人"):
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
    who = surface or (candidates[0].get("crm_name") if candidates else "") or "这个称呼"
    lines: list[str] = []
    if kind == "continue" and reason == "intro":
        lines += [
            "群联动 · 点名",
            f"这是在问有没有同事能对接 {who}，不是再找一批人。",
            f"还是 {who}。",
            _FOOT,
        ]
    elif kind == "continue" and reason == "same" and conds:
        lines += [
            "群联动 · 找人",
            "还是在找「" + "」「".join(conds) + "」。",
            _FOOT,
        ]
    elif kind == "continue" and reason in ("repeat", "same"):
        lines += ["群联动 · 点名", f"还是 {who}。", _FOOT]
    elif kind == "continue" and reason == "more":
        joined = "」「".join(conds) if conds else who
        lines += [
            "群联动 · 找人",
            f"按「{joined}」再找，还有 {len(candidates)} 条。",
            "",
        ]
        lines.extend(_candidate_lines(candidates))
        lines += ["", _FOOT]
    elif kind == "continue" and reason == "没有更多":
        joined = "」「".join(conds) if conds else who
        lines += ["群联动 · 找人", f"按「{joined}」再找，没有更多了。", _FOOT]
    elif kind == "continue" and status == "matched":
        lines += [
            "群联动 · 找人",
            f"按 {who} 的档案找同类，找到 {len(candidates)} 条。",
            "",
        ]
        lines.extend(_candidate_lines(candidates))
        lines += ["", _FOOT]
    elif kind == "continue":
        if reason == "档案里没有能找同类的方向":
            body = f"{who} 的档案里没有能用来找同类的方向。"
        else:
            body = f"按 {who} 的档案找同类，现在没有其他人。"
        lines += ["群联动 · 找人", body, _FOOT]
    elif kind == "named" and status == "matched" and reason == "repeat":
        lines += ["群联动 · 点名", f"还是 {who}。", _FOOT]
    elif kind == "named" and status == "matched":
        for c in candidates:
            fact = str(c.get("fact") or "").strip()
            lines.append(fact or str(c.get("crm_name") or ""))
            lines.append("")
        if reason and reason not in ("repeat",):
            lines.append(_HELD_LINE.get(reason, reason))
            lines.append("")
        lines.append(_FOOT)
    elif kind == "named" or reason in ("指称不在当前消息里",):
        lines += [
            "群联动 · 点名 · 先不列人",
            f"「{who}」没有自动对上。",
            _HELD_LINE.get(reason, reason or "没有自动对上。"),
            _FOOT,
        ]
    elif status == "held" and reason == "原句不在当前消息里":
        lines += [
            "群联动 · 先不列人",
            "引用不在你刚发的这句里，所以没有拿前面的话去匹配。",
            _FOOT,
        ]
    elif kind == "seek" and status == "matched":
        joined = "」「".join(conds) if conds else ""
        lines.append("群联动 · 找人")
        if quote:
            lines.append(f"你说：「{quote}」")
        if joined:
            lines.append(f"按「{joined}」找到 {len(candidates)} 条。")
        lines.append("")
        lines.extend(_candidate_lines(candidates))
        lines += ["", _FOOT]
    elif kind == "seek":
        joined = "」「".join(conds) if conds else ""
        lines.append("群联动 · 找人")
        if quote:
            lines.append(f"你说：「{quote}」")
        if joined:
            lines.append(f"按「{joined}」一起看，现在没有同时符合的人。")
        lines.append(_FOOT)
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


def window_start(now: datetime | None = None) -> datetime:
    """上海时区，从两天前那天的零点算到现在。"""
    tz = ZoneInfo("Asia/Shanghai")
    current = now or datetime.now(tz)
    if current.tzinfo is None:
        current = current.replace(tzinfo=tz)
    else:
        current = current.astimezone(tz)
    day = current.date() - timedelta(days=2)
    return datetime(day.year, day.month, day.day, tzinfo=tz)


def review_mark(kind: str, status: str) -> str:
    kind = (kind or "").strip().lower()
    status = (status or "").strip().lower()
    if kind == "named" and status == "matched":
        return "点名"
    if kind == "named":
        return "先不推"
    if kind == "seek" and status == "matched":
        return "找人"
    if kind == "seek":
        return "未对上"
    if kind == "continue":
        return "接着"
    if kind == "none":
        return "闲聊"
    if status == "held":
        return "先不推"
    return ""


_QUIET_TYPE = {
    "image": "图片",
    "file": "文件",
    "audio": "语音",
    "media": "媒体",
    "sticker": "表情",
    "post": "富文本",
    "interactive": "卡片",
    "merge_forward": "合并转发",
}


def _clock(ts: str) -> str:
    s = str(ts or "").strip()
    if len(s) >= 16 and s[4] == "-" and s[7] == "-":
        return f"{s[5:7]}.{s[8:10]}  {s[11:16]}"
    return s


def _line_body(text: str, msg_type: str) -> tuple[str, bool]:
    body = str(text or "").strip()
    if body:
        return body, False
    kind = str(msg_type or "").strip().lower()
    return _QUIET_TYPE.get(kind, kind or "无文字"), True


def load_messages_since(con, since: str) -> list[dict]:
    rows = con.execute(
        """SELECT id, chat_name, speaker_name, speaker_type, msg_type, text,
                  COALESCE(NULLIF(msg_create_time, ''), created_at) AS ts
           FROM feishu_group_msg_log
           WHERE COALESCE(NULLIF(msg_create_time, ''), created_at) >= ?
           ORDER BY COALESCE(NULLIF(msg_create_time, ''), created_at), id""",
        (since,),
    ).fetchall()
    out = []
    for row in rows:
        item = dict(row)
        body, quiet = _line_body(item.get("text") or "", item.get("msg_type") or "")
        item["body"] = body
        item["quiet"] = quiet
        item["clock"] = _clock(item.get("ts") or "")
        item["mark"] = ""
        out.append(item)
    return out


def attach_review_marks(con, rows: list[dict]) -> None:
    """只读已有判定，标在原句旁边。不新判，不发飞书。"""
    ensure_tables(con)
    ids = [int(row["id"]) for row in rows if row.get("id") is not None]
    found: dict[int, str] = {}
    if ids:
        ph = ",".join("?" for _ in ids)
        recs = con.execute(
            f"""SELECT log_id, kind, status FROM group_link_judgments
                WHERE log_id IN ({ph})""",
            tuple(ids),
        ).fetchall()
        for rec in recs:
            item = dict(rec)
            found[int(item["log_id"])] = review_mark(item.get("kind") or "", item.get("status") or "")
    for row in rows:
        if row.get("id") is None:
            continue
        row["mark"] = found.get(int(row["id"]), "")


def arrange_transcript(rows: list[dict]) -> list[dict]:
    order: list[str] = []
    buckets: dict[str, list[dict]] = {}
    for row in rows:
        name = str(row.get("chat_name") or "").strip() or "未命名群"
        if name not in buckets:
            order.append(name)
            buckets[name] = []
        buckets[name].append(row)
    chats = []
    for name in order:
        messages = buckets[name]
        runs: list[dict] = []
        for msg in messages:
            speaker = str(msg.get("speaker_name") or "").strip() or "未署名"
            if runs and runs[-1]["speaker"] == speaker:
                runs[-1]["messages"].append(msg)
            else:
                runs.append({"speaker": speaker, "messages": [msg]})
        speakers: list[str] = []
        seen: set[str] = set()
        for run in runs:
            if run["speaker"] in seen:
                continue
            seen.add(run["speaker"])
            speakers.append(run["speaker"])
        chats.append({
            "name": name,
            "n": len(messages),
            "speakers": speakers,
            "runs": runs,
            "first": _clock(messages[0].get("ts") or "") if messages else "",
            "last": _clock(messages[-1].get("ts") or "") if messages else "",
        })
    chats.sort(key=lambda chat: (-int(chat["n"]), str(chat["name"])))
    return chats


def review_snapshot(con, *, now: datetime | None = None) -> dict:
    start = window_start(now)
    tz = ZoneInfo("Asia/Shanghai")
    current = now or datetime.now(tz)
    if current.tzinfo is None:
        current = current.replace(tzinfo=tz)
    else:
        current = current.astimezone(tz)
    since = start.strftime("%Y-%m-%d %H:%M:%S")
    rows = load_messages_since(con, since)
    attach_review_marks(con, rows)
    chats = arrange_transcript(rows)
    people = {
        str(row.get("speaker_name") or "").strip()
        for row in rows
        if str(row.get("speaker_name") or "").strip()
    }
    try:
        loop = recent_loop(con)
    except Exception:
        log.warning("group_link recent loop failed", exc_info=True)
        loop = {"follows": [], "item_hits": []}
    return {
        "chats": chats,
        "n": len(rows),
        "groups": len(chats),
        "people": len(people),
        "since_label": start.strftime("%m.%d"),
        "until_label": current.strftime("%m.%d"),
        "follows": loop["follows"],
        "item_hits": loop["item_hits"],
    }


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


_FOLLOW_FIELDS = {
    "people": frozenset({
        "display_name", "aliases", "headline", "sector", "company_names", "location",
    }),
    "companies": frozenset({"name", "aliases", "one_liner", "sector", "stage"}),
    "interactions": frozenset({"people_names", "title", "date_start", "interact_type"}),
}


def _name_pieces(raw: str) -> list[str]:
    parts: list[str] = []
    for piece in re.split(r"[,，/、|]", raw or ""):
        name = piece.strip()
        if len(name) >= 2 and name not in parts:
            parts.append(name)
    return parts


def _changed_subjects(con, changes: list[dict]) -> list[dict]:
    """这一轮同步里，值得拿去对需求和过闸条目的人或公司。"""
    people_ids: set[str] = set()
    company_ids: set[str] = set()
    for change in changes:
        kind = str(change.get("entity_kind") or "")
        field = str(change.get("field") or "")
        notion_id = str(change.get("notion_id") or "")
        if not notion_id or field not in _FOLLOW_FIELDS.get(kind, ()):
            continue
        if kind == "people":
            people_ids.add(notion_id)
        elif kind == "companies":
            company_ids.add(notion_id)
        elif kind == "interactions":
            row = con.execute(
                "SELECT people_names FROM crm_interactions WHERE notion_id=?",
                (notion_id,),
            ).fetchone()
            names = _name_pieces(str(dict(row).get("people_names") or "") if row else "")
            for name in names:
                found = con.execute(
                    "SELECT notion_id FROM crm_people WHERE LOWER(display_name)=LOWER(?) LIMIT 1",
                    (name,),
                ).fetchone()
                if found:
                    people_ids.add(str(dict(found).get("notion_id") or ""))
    subjects: list[dict] = []
    for notion_id in people_ids:
        if not notion_id:
            continue
        row = con.execute(
            """SELECT notion_id, display_name, aliases, headline, sector, location,
                      company_names, last_touched, interaction_count
               FROM crm_people WHERE notion_id=?""",
            (notion_id,),
        ).fetchone()
        if not row:
            continue
        person = dict(row)
        name = str(person.get("display_name") or "").strip()
        if not name:
            continue
        subjects.append({
            "crm_kind": "person",
            "notion_id": notion_id,
            "crm_name": name,
            "names": _name_pieces(name) + _name_pieces(str(person.get("aliases") or "")),
            "blob": "\n".join(str(person.get(col) or "") for col in _SEEK_COLS),
            "fact": _person_fact(person),
        })
    for notion_id in company_ids:
        row = con.execute(
            """SELECT notion_id, name, aliases, one_liner, sector, stage
               FROM crm_companies WHERE notion_id=?""",
            (notion_id,),
        ).fetchone()
        if not row:
            continue
        company = dict(row)
        name = str(company.get("name") or "").strip()
        if not name:
            continue
        subjects.append({
            "crm_kind": "company",
            "notion_id": notion_id,
            "crm_name": name,
            "names": _name_pieces(name) + _name_pieces(str(company.get("aliases") or "")),
            "blob": "\n".join(
                str(company.get(col) or "")
                for col in ("name", "aliases", "one_liner", "sector", "stage")
            ),
            "fact": _company_fact(company),
        })
    return subjects


def _person_subject(person: dict) -> dict | None:
    name = str(person.get("display_name") or "").strip()
    if not name:
        return None
    return {
        "crm_kind": "person",
        "notion_id": str(person.get("notion_id") or ""),
        "crm_name": name,
        "names": _name_pieces(name) + _name_pieces(str(person.get("aliases") or "")),
        "blob": "\n".join(str(person.get(col) or "") for col in _SEEK_COLS),
        "fact": _person_fact(person),
    }


def _company_subject(company: dict) -> dict | None:
    name = str(company.get("name") or "").strip()
    if not name:
        return None
    return {
        "crm_kind": "company",
        "notion_id": str(company.get("notion_id") or ""),
        "crm_name": name,
        "names": _name_pieces(name) + _name_pieces(str(company.get("aliases") or "")),
        "blob": "\n".join(
            str(company.get(col) or "")
            for col in ("name", "aliases", "one_liner", "sector", "stage")
        ),
        "fact": _company_fact(company),
    }


def _exact_subjects(con, surface: str) -> list[dict]:
    """条目里写出的名字，只收 CRM 里全名或整个别名对上的档案。"""
    s = (surface or "").strip()
    if len(s) < 2 or s in _GENERIC:
        return []
    found: list[dict] = []
    people = _safe_rows(
        con,
        """SELECT notion_id, display_name, aliases, headline, sector, location,
                  company_names, last_touched, interaction_count
           FROM crm_people
           WHERE """ + _ci("display_name") + " OR " + _ci("aliases"),
        (_like(s), _like(s)),
    )
    for person in people:
        if _name_exact(person, s, "display_name") or _name_exact(person, s, "aliases"):
            subject = _person_subject(person)
            if subject:
                found.append(subject)
    companies = _safe_rows(
        con,
        """SELECT notion_id, name, aliases, one_liner, sector, stage
           FROM crm_companies
           WHERE """ + _ci("name") + " OR " + _ci("aliases"),
        (_like(s), _like(s)),
    )
    for company in companies:
        if _name_exact(company, s, "name") or _name_exact(company, s, "aliases"):
            subject = _company_subject(company)
            if subject:
                found.append(subject)
    return found


_ITEM_DEMAND_SYSTEM = """你在读一条已经过闸的周报条目。
它是不是在说某个团队正在找、正在了解、想接触某一类公司？
只根据这条原文。报道、活动、名单里提到某个行业，但并不是在找这类公司，kind=none。
kind=seek 时，conditions 只写原文里的方向词，不要整句。
只输出 JSON：{"kind":"seek","conditions":[]} 或 {"kind":"none","conditions":[]}。"""


def _classify_item_demand(text: str) -> list[str]:
    from . import llm

    body = (text or "").strip()
    if not body:
        return []
    try:
        data = llm.call(
            _ITEM_DEMAND_SYSTEM,
            body[:800],
            max_tokens=400,
            json_mode=True,
            task="default",
        )
    except Exception:
        log.warning("group_link item demand classify failed", exc_info=True)
        return []
    if not isinstance(data, dict) or str(data.get("kind") or "") != "seek":
        return []
    return _grounded_conditions(_parse_conditions(data.get("conditions")), body)


def _item_names(item: dict) -> list[str]:
    names: list[str] = []
    raw_entities = item.get("entities")
    if isinstance(raw_entities, str):
        try:
            parsed = json.loads(raw_entities or "[]")
        except (TypeError, ValueError):
            parsed = []
    elif isinstance(raw_entities, list):
        parsed = raw_entities
    else:
        parsed = []
    for piece in list(parsed) + [item.get("primary_name") or ""]:
        for name in _name_pieces(str(piece or "")):
            if name not in names:
                names.append(name)
    return names


def _save_item_demand(con, item: dict, conditions: list[str]) -> None:
    quote = str(item.get("text") or "")[:240]
    existed = con.execute(
        "SELECT id FROM group_link_item_demands WHERE item_id=?",
        (int(item["item_id"]),),
    ).fetchone()
    payload = (
        int(item.get("issue_id") or 0),
        item.get("issue_slug") or "",
        item.get("owner_team") or "",
        json.dumps(conditions, ensure_ascii=False),
        quote,
        _stamp(),
        int(item["item_id"]),
    )
    if existed:
        con.execute(
            """UPDATE group_link_item_demands
               SET issue_id=?, issue_slug=?, owner_team=?, conditions_json=?, quote=?, created_at=?
               WHERE item_id=?""",
            payload,
        )
        return
    con.execute(
        """INSERT INTO group_link_item_demands(
             issue_id, issue_slug, owner_team, conditions_json, quote, created_at, item_id
           ) VALUES (?,?,?,?,?,?,?)""",
        payload,
    )


def _match_companies_for_item(con, item: dict, conditions: list[str]) -> int:
    groups = _lexical_groups(con, conditions)
    if not groups:
        return 0
    rows = _safe_rows(
        con,
        """SELECT notion_id, name, aliases, one_liner, sector, stage FROM crm_companies""",
        (),
    )
    added = 0
    for row in rows:
        subject = _company_subject(row)
        if not subject or not _blob_matches(subject["blob"], groups):
            continue
        if _record_item_hit(con, subject, item, subject["crm_name"]):
            added += 1
    return added


def cross_published_issue(con, issue_id: int, *, classify: Callable[[str], list[str]] | None = None) -> dict:
    """发布这一期：过闸条目对现有 CRM。只记候选，不发飞书。"""
    ensure_tables(con)
    judge = classify or _classify_item_demand
    issue = con.execute(
        "SELECT id, slug FROM issues WHERE id=?",
        (int(issue_id),),
    ).fetchone()
    if not issue:
        return {"items": 0, "names": 0, "demands": 0, "companies": 0}
    slug = str(dict(issue).get("slug") or "")
    try:
        rows = con.execute(
            """SELECT id, text, raw_snippet, entities, owner_team, team
               FROM items
               WHERE issue_id=? AND COALESCE(blocked,0)=0 AND merged_into IS NULL""",
            (int(issue_id),),
        ).fetchall()
    except Exception:
        log.warning("group_link cross read items failed", exc_info=True)
        return {"items": 0, "names": 0, "demands": 0, "companies": 0}
    names = 0
    demands = 0
    companies = 0
    for row in rows:
        item = dict(row)
        text = str(item.get("text") or item.get("raw_snippet") or "").strip()
        owner = str(item.get("owner_team") or item.get("team") or "").strip()
        packed = {
            "item_id": int(item["id"]),
            "issue_id": int(issue_id),
            "issue_slug": slug,
            "owner_team": owner,
            "primary_name": text[:80],
            "text": text,
            "entities": item.get("entities"),
        }
        seen: set[str] = set()
        for surface in _item_names(packed):
            for subject in _exact_subjects(con, surface):
                mark = f"{subject['crm_kind']}:{subject['notion_id']}"
                if mark in seen:
                    continue
                seen.add(mark)
                if _record_item_hit(con, subject, packed, subject["crm_name"]):
                    names += 1
        try:
            conds = _useful_conditions(judge(text) or [])
        except Exception:
            log.warning("group_link item demand failed item=%s", item.get("id"), exc_info=True)
            conds = []
        if conds:
            _save_item_demand(con, packed, conds)
            demands += 1
            companies += _match_companies_for_item(con, packed, conds)
        else:
            con.execute(
                "DELETE FROM group_link_item_demands WHERE item_id=?",
                (int(item["id"]),),
            )
    con.commit()
    return {"items": len(rows), "names": names, "demands": demands, "companies": companies}


def _match_item_demands(con, subjects: list[dict]) -> int:
    """CRM 后来的公司，去对发布时留下的条目需求。"""
    try:
        demands = [dict(row) for row in con.execute("SELECT * FROM group_link_item_demands").fetchall()]
    except Exception:
        return 0
    grouped: dict[tuple[str, ...], list[list[str]]] = {}
    added = 0
    companies = [s for s in subjects if s.get("crm_kind") == "company"]
    for demand in demands:
        conds = _useful_conditions(_load_conditions(demand.get("conditions_json")))
        if not conds:
            continue
        key = tuple(conds)
        if key not in grouped:
            grouped[key] = _lexical_groups(con, conds)
        groups = grouped[key]
        if not groups:
            continue
        item = {
            "item_id": demand.get("item_id"),
            "issue_slug": demand.get("issue_slug") or "",
            "primary_name": str(demand.get("quote") or "")[:80],
            "owner_team": demand.get("owner_team") or "",
        }
        for subject in companies:
            if not _blob_matches(str(subject.get("blob") or ""), groups):
                continue
            if _record_item_hit(con, subject, item, subject.get("crm_name") or ""):
                added += 1
    return added


def _open_demands(con) -> list[dict]:
    now = _stamp()
    rows = con.execute(
        """SELECT * FROM group_link_demands
           WHERE COALESCE(expires_at, '') >= ?
           ORDER BY id""",
        (now,),
    ).fetchall()
    return [dict(row) for row in rows]


def _record_demand_hit(con, demand: dict, subject: dict) -> bool:
    key = str(subject.get("crm_name") or "").casefold()
    if not key:
        return False
    existed = con.execute(
        "SELECT id FROM group_link_demand_follows WHERE demand_id=? AND crm_key=?",
        (int(demand["id"]), key),
    ).fetchone()
    if existed:
        return False
    con.execute(
        """INSERT INTO group_link_demand_follows(
             demand_id, log_id, crm_kind, notion_id, crm_name, crm_key,
             fact, delivery, created_at
           ) VALUES (?,?,?,?,?,?,?,?,?)""",
        (
            int(demand["id"]),
            int(demand.get("log_id") or 0),
            subject.get("crm_kind") or "",
            subject.get("notion_id") or "",
            subject.get("crm_name") or "",
            key,
            subject.get("fact") or "",
            "pending" if echo_enabled() else "held",
            _stamp(),
        ),
    )
    return True


def _match_demands(con, subjects: list[dict]) -> int:
    demands = _open_demands(con)
    grouped: dict[tuple[str, ...], list[list[str]]] = {}
    added = 0
    for demand in demands:
        conds = _useful_conditions(_load_conditions(demand.get("conditions_json")))
        if not conds:
            continue
        key = tuple(conds)
        if key not in grouped:
            grouped[key] = _lexical_groups(con, conds)
        groups = grouped[key]
        if not groups:
            continue
        for subject in subjects:
            if not _blob_matches(str(subject.get("blob") or ""), groups):
                continue
            if _record_demand_hit(con, demand, subject):
                added += 1
    return added


def _record_item_hit(con, subject: dict, item: dict, name: str) -> bool:
    item_id = item.get("item_id")
    if item_id is None:
        return False
    key = name.casefold()
    existed = con.execute(
        """SELECT id FROM group_link_item_candidates
           WHERE notion_id=? AND item_id=? AND crm_key=?""",
        (subject.get("notion_id") or "", int(item_id), key),
    ).fetchone()
    if existed:
        return False
    con.execute(
        """INSERT INTO group_link_item_candidates(
             notion_id, crm_kind, crm_name, crm_key, item_id, issue_slug,
             primary_name, owner_team, delivery, created_at
           ) VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (
            subject.get("notion_id") or "",
            subject.get("crm_kind") or "",
            subject.get("crm_name") or "",
            key,
            int(item_id),
            item.get("issue_slug") or "",
            item.get("primary_name") or "",
            item.get("owner_team") or "",
            "held",
            _stamp(),
        ),
    )
    return True


def _item_name_hits(con, name: str) -> list[dict]:
    if len(name) < 2:
        return []
    short = bool(_SHORT_LATIN.fullmatch(name))
    try:
        if short:
            rows = con.execute(
                """SELECT item_id, issue_slug, primary_name, owner_team, text_snippet, entities_json
                   FROM item_facts
                   WHERE LOWER(COALESCE(primary_name,''))=LOWER(?)
                   LIMIT 20""",
                (name,),
            ).fetchall()
        else:
            rows = con.execute(
                """SELECT item_id, issue_slug, primary_name, owner_team, text_snippet, entities_json
                   FROM item_facts
                   WHERE LOWER(COALESCE(primary_name,''))=LOWER(?)
                      OR LOWER(COALESCE(text_snippet,'')) LIKE LOWER(?)
                      OR LOWER(COALESCE(entities_json,'')) LIKE LOWER(?)
                   LIMIT 40""",
                (name, _like(name), _like(name)),
            ).fetchall()
    except Exception:
        return []
    hits = []
    for row in rows:
        item = dict(row)
        primary = str(item.get("primary_name") or "")
        if short:
            if primary.casefold() == name.casefold():
                hits.append(item)
            continue
        blob = "\n".join([
            primary,
            str(item.get("entities_json") or ""),
            str(item.get("text_snippet") or ""),
        ])
        if primary.casefold() != name.casefold() and not _term_in_text(blob, name):
            continue
        hits.append(item)
    return hits


def _match_items(con, subjects: list[dict]) -> int:
    added = 0
    for subject in subjects:
        seen: set[tuple[int, str]] = set()
        for name in subject.get("names") or []:
            for item in _item_name_hits(con, name):
                item_id = int(item.get("item_id") or 0)
                mark = (item_id, name.casefold())
                if not item_id or mark in seen:
                    continue
                seen.add(mark)
                if _record_item_hit(con, subject, item, name):
                    added += 1
    return added


def _follow_text(demand: dict, hits: list[dict]) -> str:
    quote = str(demand.get("quote") or "").strip()
    conds = _useful_conditions(_load_conditions(demand.get("conditions_json")))
    label = quote or "」「".join(conds) or "这条需求"
    lines = [
        "群联动 · 找人",
        f"之前的「{label}」现在对上了 {len(hits)} 条。",
        "",
    ]
    lines.extend(_candidate_lines([
        {"crm_name": hit.get("crm_name") or "", "fact": hit.get("fact") or ""}
        for hit in hits
    ]))
    lines += ["", _FOOT]
    return "\n".join(lines).strip()


def _deliver_demand_follows(con) -> int:
    """把还没发出去的需求回执，回在原来那条群消息下面。"""
    if not echo_enabled():
        return 0
    rows = [
        dict(row)
        for row in con.execute(
            """SELECT f.id, f.demand_id, f.log_id, f.crm_name, f.fact,
                      d.quote, d.conditions_json, m.message_id
               FROM group_link_demand_follows f
               JOIN group_link_demands d ON d.id = f.demand_id
               LEFT JOIN feishu_group_msg_log m ON m.id = f.log_id
               WHERE f.delivery='pending'
               ORDER BY f.id"""
        ).fetchall()
    ]
    grouped: dict[int, list[dict]] = {}
    for row in rows:
        grouped.setdefault(int(row["demand_id"]), []).append(row)
    sent = 0
    for demand_id, hits in grouped.items():
        batch = hits[:SHORTLIST_MAX]
        message_id = str(batch[0].get("message_id") or "").strip()
        ids = [int(hit["id"]) for hit in batch]
        if not message_id:
            con.execute(
                f"UPDATE group_link_demand_follows SET delivery='held' WHERE id IN ({','.join('?' for _ in ids)})",
                tuple(ids),
            )
            continue
        text = _follow_text(batch[0], batch)
        try:
            from .agent import feishu_api

            feishu_api.reply_message(
                message_id=message_id,
                msg_type="text",
                content={"text": text[:3500]},
                uuid=f"glink-d-{demand_id}-{max(ids)}"[:50],
            )
        except Exception:
            log.warning("group_link demand follow failed demand=%s", demand_id, exc_info=True)
            continue
        con.execute(
            f"UPDATE group_link_demand_follows SET delivery='sent' WHERE id IN ({','.join('?' for _ in ids)})",
            tuple(ids),
        )
        sent += 1
    return sent


def follow_crm_changes(con, *, after_id: int = 0) -> dict:
    """CRM 这一轮同步的新变动：对上还挂着的需求就回原消息；对上过闸条目只记候选。"""
    ensure_tables(con)
    try:
        changes = [
            dict(row)
            for row in con.execute(
                "SELECT * FROM crm_field_changes WHERE id>? ORDER BY id",
                (int(after_id),),
            ).fetchall()
        ]
    except Exception:
        log.warning("group_link read crm changes failed", exc_info=True)
        return {"changes": 0, "subjects": 0, "demands": 0, "items": 0, "sent": 0}
    subjects = _changed_subjects(con, changes)
    demands = _match_demands(con, subjects)
    items = _match_items(con, subjects) + _match_item_demands(con, subjects)
    sent = _deliver_demand_follows(con)
    con.commit()
    return {
        "changes": len(changes),
        "subjects": len(subjects),
        "demands": demands,
        "items": items,
        "sent": sent,
    }


def recent_loop(con, *, limit: int = 20) -> dict:
    """页面上看后半环。不发飞书。"""
    ensure_tables(con)
    follows = [
        dict(row)
        for row in con.execute(
            """SELECT f.crm_name, f.fact, f.delivery, f.created_at, d.quote, d.speaker_name
               FROM group_link_demand_follows f
               LEFT JOIN group_link_demands d ON d.id=f.demand_id
               ORDER BY f.id DESC LIMIT ?""",
            (int(limit),),
        ).fetchall()
    ]
    items = [
        dict(row)
        for row in con.execute(
            """SELECT crm_name, primary_name, owner_team, issue_slug, created_at
               FROM group_link_item_candidates
               ORDER BY id DESC LIMIT ?""",
            (int(limit),),
        ).fetchall()
    ]
    return {"follows": follows, "item_hits": items}
