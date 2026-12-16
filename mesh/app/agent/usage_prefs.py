"""个人使用偏好（跨 session）— 与花名册画像分桶。

默认关闭：``MESH_USAGE_PREF=0``（或缺省）时本模块一切读写/注入均为 no-op，
不影响现网 plan/mouth/检索/ACL。

开启后：按 feishu_open_id 聚合常关注队/实体与文风偏好，仅注入 plan/mouth
作排序与说话视角；**不是企业事实、不是 ACL**。

禁止：写回 colleague_profiles.json；用聊天原文冒充公司事实；改变检索权限。
"""
from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

log = logging.getLogger("uvicorn.error")

_MAX_TEAMS = 8
_MAX_ENTITIES = 12
_MAX_KEYWORDS = 10
_MAX_NEG = 8
_BUMP_CAP = 50  # 单键计数上限

# 从问句里捞「像专名」的短词（非意图分流；仅偏好统计用）
_ENTITY_TOKEN = re.compile(
    r"[\u4e00-\u9fff]{2,12}|[A-Za-z][A-Za-z0-9.\-]{1,24}"
)
_STOP = frozenset(
    {
        "我们",
        "你们",
        "他们",
        "什么",
        "怎么",
        "哪些",
        "最近",
        "有没有",
        "一下",
        "详细",
        "一点",
        "还有",
        "相关",
        "进展",
        "情况",
        "团队",
        "周报",
        "公司",
        "客户",
        "请",
        "帮我",
        "看看",
        "告诉",
        "the",
        "and",
        "for",
        "with",
    }
)


def enabled() -> bool:
    """全局开关；默认关，保证未配置时零行为变化。"""
    v = (os.environ.get("MESH_USAGE_PREF") or "0").strip().lower()
    return v in ("1", "true", "yes", "on")


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _truthy_env_rows(con) -> bool:
    return getattr(con, "dialect", "sqlite") == "postgresql"


def ensure_schema(con) -> None:
    """可反复调用；关开关时也会建空表（无读写副作用）。"""
    pg = _truthy_env_rows(con)
    pk = "SERIAL PRIMARY KEY" if pg else "INTEGER PRIMARY KEY"
    ddl = f"""CREATE TABLE IF NOT EXISTS user_usage_prefs(
      id {pk},
      feishu_open_id TEXT NOT NULL,
      mesh_user_id INTEGER,
      focus_teams TEXT,
      focus_entities TEXT,
      style TEXT DEFAULT '',
      boost_keywords TEXT,
      neg_notes TEXT,
      user_enabled INTEGER DEFAULT 1,
      version INTEGER DEFAULT 1,
      updated_at TEXT,
      created_at TEXT DEFAULT (datetime('now'))
    )"""
    try:
        con.execute(ddl)
    except Exception as e:
        log.warning("usage_prefs ensure_schema create failed: %s", e)
        return
    try:
        con.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_usage_prefs_oid "
            "ON user_usage_prefs(feishu_open_id)"
        )
    except Exception:
        pass
    try:
        con.execute(
            "CREATE INDEX IF NOT EXISTS idx_usage_prefs_uid "
            "ON user_usage_prefs(mesh_user_id)"
        )
    except Exception:
        pass


def _loads_counter(raw: Any) -> dict[str, dict[str, Any]]:
    if not raw:
        return {}
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for k, v in data.items():
        key = str(k or "").strip()
        if not key:
            continue
        if isinstance(v, dict):
            n = int(v.get("n") or 0)
            at = str(v.get("at") or "")
        else:
            try:
                n = int(v)
            except Exception:
                n = 0
            at = ""
        if n > 0:
            out[key] = {"n": min(n, _BUMP_CAP), "at": at}
    return out


def _dumps_counter(d: dict[str, dict[str, Any]]) -> str:
    return json.dumps(d, ensure_ascii=False)


def _loads_list(raw: Any) -> list[str]:
    if not raw:
        return []
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
    except Exception:
        return []
    if not isinstance(data, list):
        return []
    out: list[str] = []
    for x in data:
        s = str(x or "").strip()
        if s and s not in out:
            out.append(s)
    return out


def _top_keys(counter: dict[str, dict[str, Any]], limit: int) -> list[str]:
    items = sorted(
        counter.items(),
        key=lambda kv: (-int(kv[1].get("n") or 0), str(kv[1].get("at") or "")),
    )
    return [k for k, _ in items[: max(0, limit)]]


@dataclass
class UsagePref:
    feishu_open_id: str = ""
    mesh_user_id: int | None = None
    focus_teams: list[str] = field(default_factory=list)
    focus_entities: list[str] = field(default_factory=list)
    style: str = ""
    boost_keywords: list[str] = field(default_factory=list)
    neg_notes: list[str] = field(default_factory=list)
    user_enabled: bool = True
    version: int = 1
    updated_at: str = ""

    def is_empty(self) -> bool:
        return not (
            self.focus_teams
            or self.focus_entities
            or self.style
            or self.boost_keywords
            or self.neg_notes
        )


def get_pref(con, *, feishu_open_id: str = "") -> UsagePref | None:
    """读取一人偏好；开关关或无 open_id → None。"""
    if not enabled():
        return None
    oid = (feishu_open_id or "").strip()
    if not oid:
        return None
    try:
        ensure_schema(con)
        row = con.execute(
            "SELECT * FROM user_usage_prefs WHERE feishu_open_id=? LIMIT 1",
            (oid,),
        ).fetchone()
    except Exception as e:
        log.warning("usage_prefs get_pref failed: %s", e)
        return None
    if not row:
        return None
    r = dict(row) if hasattr(row, "keys") else {}
    teams_c = _loads_counter(r.get("focus_teams"))
    ents_c = _loads_counter(r.get("focus_entities"))
    return UsagePref(
        feishu_open_id=oid,
        mesh_user_id=int(r["mesh_user_id"]) if r.get("mesh_user_id") is not None else None,
        focus_teams=_top_keys(teams_c, _MAX_TEAMS),
        focus_entities=_top_keys(ents_c, _MAX_ENTITIES),
        style=str(r.get("style") or "").strip(),
        boost_keywords=_loads_list(r.get("boost_keywords"))[:_MAX_KEYWORDS],
        neg_notes=_loads_list(r.get("neg_notes"))[:_MAX_NEG],
        user_enabled=int(r.get("user_enabled") or 0) != 0,
        version=int(r.get("version") or 1),
        updated_at=str(r.get("updated_at") or ""),
    )


def reset_pref(con, *, feishu_open_id: str) -> bool:
    """清空一人偏好行。开关关时仍允许管理员清理（幂等）。"""
    oid = (feishu_open_id or "").strip()
    if not oid:
        return False
    try:
        ensure_schema(con)
        con.execute("DELETE FROM user_usage_prefs WHERE feishu_open_id=?", (oid,))
        return True
    except Exception as e:
        log.warning("usage_prefs reset failed: %s", e)
        return False


def _bump_counter(
    counter: dict[str, dict[str, Any]],
    keys: list[str],
    *,
    weight: int = 1,
    limit: int,
) -> dict[str, dict[str, Any]]:
    now = _now_iso()
    for k in keys:
        key = str(k or "").strip()
        if not key or len(key) > 40:
            continue
        cur = counter.get(key) or {"n": 0, "at": now}
        cur["n"] = min(_BUMP_CAP, int(cur.get("n") or 0) + max(1, weight))
        cur["at"] = now
        counter[key] = cur
    # 裁剪：只留 top limit
    keep = set(_top_keys(counter, limit))
    return {k: v for k, v in counter.items() if k in keep}


def _upsert_raw(
    con,
    *,
    feishu_open_id: str,
    mesh_user_id: int | None,
    teams_c: dict[str, dict[str, Any]],
    ents_c: dict[str, dict[str, Any]],
    style: str,
    boost: list[str],
    neg: list[str],
    user_enabled: int = 1,
) -> None:
    oid = feishu_open_id.strip()
    now = _now_iso()
    existing = con.execute(
        "SELECT id, version FROM user_usage_prefs WHERE feishu_open_id=? LIMIT 1",
        (oid,),
    ).fetchone()
    payload = (
        mesh_user_id,
        _dumps_counter(teams_c),
        _dumps_counter(ents_c),
        (style or "")[:32],
        json.dumps(boost[:_MAX_KEYWORDS], ensure_ascii=False),
        json.dumps(neg[:_MAX_NEG], ensure_ascii=False),
        int(user_enabled),
        now,
        oid,
    )
    if existing:
        ver = int(dict(existing).get("version") or 1) + 1 if hasattr(existing, "keys") else 1
        con.execute(
            "UPDATE user_usage_prefs SET mesh_user_id=?, focus_teams=?, focus_entities=?, "
            "style=?, boost_keywords=?, neg_notes=?, user_enabled=?, version=?, updated_at=? "
            "WHERE feishu_open_id=?",
            (
                payload[0],
                payload[1],
                payload[2],
                payload[3],
                payload[4],
                payload[5],
                payload[6],
                ver,
                now,
                oid,
            ),
        )
    else:
        con.execute(
            "INSERT INTO user_usage_prefs("
            "feishu_open_id, mesh_user_id, focus_teams, focus_entities, style, "
            "boost_keywords, neg_notes, user_enabled, version, updated_at, created_at"
            ") VALUES (?,?,?,?,?,?,?,?,1,?,?)",
            (oid, payload[0], payload[1], payload[2], payload[3], payload[4], payload[5], payload[6], now, now),
        )


def _load_counters(con, oid: str) -> tuple[dict, dict, str, list[str], list[str], int, int | None]:
    row = con.execute(
        "SELECT * FROM user_usage_prefs WHERE feishu_open_id=? LIMIT 1",
        (oid,),
    ).fetchone()
    if not row:
        return {}, {}, "", [], [], 1, None
    r = dict(row)
    return (
        _loads_counter(r.get("focus_teams")),
        _loads_counter(r.get("focus_entities")),
        str(r.get("style") or ""),
        _loads_list(r.get("boost_keywords")),
        _loads_list(r.get("neg_notes")),
        int(r.get("user_enabled") if r.get("user_enabled") is not None else 1),
        int(r["mesh_user_id"]) if r.get("mesh_user_id") is not None else None,
    )


def observe_turn(
    con,
    *,
    feishu_open_id: str,
    mesh_user_id: int | None = None,
    teams: list[str] | None = None,
    entities: list[str] | None = None,
    style_hint: str = "",
    weight: int = 1,
) -> bool:
    """成功问答后轻量沉淀。开关关 → False 且不写库。"""
    if not enabled():
        return False
    oid = (feishu_open_id or "").strip()
    if not oid or oid.startswith("ou_agent_") or oid.startswith("ou_canary_"):
        return False
    try:
        ensure_schema(con)
        teams_c, ents_c, style, boost, neg, uen, uid = _load_counters(con, oid)
        if uen == 0:
            return False
        team_keys = [str(t).strip() for t in (teams or []) if str(t).strip()]
        ent_keys = [str(e).strip() for e in (entities or []) if str(e).strip()]
        if not team_keys and not ent_keys and not style_hint:
            return False
        if team_keys:
            teams_c = _bump_counter(teams_c, team_keys, weight=weight, limit=_MAX_TEAMS)
        if ent_keys:
            ents_c = _bump_counter(ents_c, ent_keys, weight=weight, limit=_MAX_ENTITIES)
        new_style = style
        hint = (style_hint or "").strip()
        if "短" in hint or "少解释" in hint:
            new_style = "short"
        elif "详细" in hint or "展开" in hint:
            new_style = "detailed"
        _upsert_raw(
            con,
            feishu_open_id=oid,
            mesh_user_id=mesh_user_id if mesh_user_id is not None else uid,
            teams_c=teams_c,
            ents_c=ents_c,
            style=new_style,
            boost=boost,
            neg=neg,
            user_enabled=uen,
        )
        return True
    except Exception as e:
        log.warning("usage_prefs observe_turn failed: %s", e)
        return False


def extract_entity_hints(question: str, *, limit: int = 5) -> list[str]:
    """从问句抽专名候选（偏好统计用，不做意图分流）。"""
    q = (question or "").strip()
    if not q:
        return []
    out: list[str] = []
    for m in _ENTITY_TOKEN.findall(q):
        tok = m.strip()
        if not tok or tok in _STOP or len(tok) < 2:
            continue
        if tok not in out:
            out.append(tok)
        if len(out) >= limit:
            break
    return out


def apply_feedback(
    con,
    *,
    feishu_open_id: str,
    mesh_user_id: int | None = None,
    feedback: str,
    question: str = "",
    note: str = "",
    teams: list[str] | None = None,
) -> bool:
    """人工 good/bad → 偏好巩固或负面备注。开关关 → no-op。"""
    if not enabled():
        return False
    oid = (feishu_open_id or "").strip()
    fb = (feedback or "").strip().lower()
    if not oid or fb not in ("good", "bad", ""):
        return False
    if fb == "":
        return False
    try:
        ensure_schema(con)
        teams_c, ents_c, style, boost, neg, uen, uid = _load_counters(con, oid)
        if uen == 0:
            return False
        ents = extract_entity_hints(question, limit=5)
        team_keys = [str(t).strip() for t in (teams or []) if str(t).strip()]
        if fb == "good":
            if team_keys:
                teams_c = _bump_counter(teams_c, team_keys, weight=2, limit=_MAX_TEAMS)
            if ents:
                ents_c = _bump_counter(ents_c, ents, weight=2, limit=_MAX_ENTITIES)
                for e in ents[:3]:
                    if e not in boost:
                        boost.append(e)
                boost = boost[:_MAX_KEYWORDS]
        else:  # bad
            note_s = (note or "").strip() or (question or "").strip()[:80]
            if note_s:
                entry = note_s[:120]
                neg = [x for x in neg if x != entry]
                neg.insert(0, entry)
                neg = neg[:_MAX_NEG]
        _upsert_raw(
            con,
            feishu_open_id=oid,
            mesh_user_id=mesh_user_id if mesh_user_id is not None else uid,
            teams_c=teams_c,
            ents_c=ents_c,
            style=style,
            boost=boost,
            neg=neg,
            user_enabled=uen,
        )
        return True
    except Exception as e:
        log.warning("usage_prefs apply_feedback failed: %s", e)
        return False


def prompt_block_for(
    identity: Any = None,
    *,
    con=None,
    max_chars: int = 480,
) -> str:
    """注入 plan/mouth。开关关 / push 渠道路 / 无数据 → 空串。"""
    if not enabled():
        return ""
    if identity is None:
        return ""
    channel = str(getattr(identity, "channel", None) or "").strip()
    if channel == "push":
        # 与 colleague_profiles 一致：推送多人同题不带个人偏好
        return ""
    oid = str(getattr(identity, "feishu_open_id", "") or "").strip()
    person = getattr(identity, "person", None) or {}
    if not oid and isinstance(person, dict):
        oid = str(person.get("feishu_open_id") or "").strip()
    if not oid:
        return ""

    pref: UsagePref | None = None
    own_con = False
    try:
        if con is None:
            from .. import db

            con = db.connect()
            own_con = True
        pref = get_pref(con, feishu_open_id=oid)
    except Exception as e:
        log.warning("usage_prefs prompt_block load failed: %s", e)
        pref = None
    finally:
        if own_con and con is not None:
            try:
                con.close()
            except Exception:
                pass

    if pref is None or not pref.user_enabled or pref.is_empty():
        return ""

    lines = [
        "## 个人使用偏好（跨会话沉淀 · 非本轮事实 · 非 ACL · 可关闭）",
        "仅用于默认排序与说话方式；事实仍以分桶材料为准。不要复读本段给用户。",
    ]
    if pref.focus_teams:
        lines.append("常关注团队：" + "、".join(pref.focus_teams[:6]))
    if pref.focus_entities:
        lines.append("常提实体：" + "、".join(pref.focus_entities[:8]))
    if pref.style == "short":
        lines.append("文风偏好：更短、少铺垫。")
    elif pref.style == "detailed":
        lines.append("文风偏好：可适当展开要点。")
    if pref.boost_keywords:
        lines.append("可优先照顾：" + "、".join(pref.boost_keywords[:6]))
    if pref.neg_notes:
        lines.append(
            "近期需避免的答法（人工差评摘要，勿辩解）："
            + "；".join(pref.neg_notes[:3])
        )
    text = "\n".join(lines)
    if len(text) > max_chars:
        text = text[: max_chars - 1] + "…"
    return text


def observe_from_envelope(
    con,
    *,
    envelope: dict[str, Any] | None,
    question: str = "",
    session_entities: list[str] | None = None,
) -> bool:
    """qa_log 落库后调用；仅真实流量 + 开关开时写。"""
    if not enabled():
        return False
    env = envelope or {}
    oid = str(env.get("feishu_open_id") or env.get("open_id") or "").strip()
    uid = env.get("mesh_user_id")
    try:
        mesh_uid = int(uid) if uid is not None and str(uid).strip() != "" else None
    except Exception:
        mesh_uid = None
    teams: list[str] = []
    mt = env.get("mapped_teams")
    if isinstance(mt, (list, tuple)):
        teams = [str(x).strip() for x in mt if str(x).strip()]
    ents = list(session_entities or [])
    if not ents:
        ents = extract_entity_hints(question, limit=4)
    return observe_turn(
        con,
        feishu_open_id=oid,
        mesh_user_id=mesh_uid,
        teams=teams,
        entities=ents,
        weight=1,
    )
