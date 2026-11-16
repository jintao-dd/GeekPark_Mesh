"""个性化预设问题与定时推送。"""
from __future__ import annotations

import datetime
import re
from typing import Any

from . import db

# 飞书测试推送硬闸（不可配置改成他人）
PUSH_TEST_OPEN_ID = "ou_fd65363b8ed1e5ddb93dd56e86a35b9b"
PUSH_TEST_DISPLAY = "杜锦涛"

# 预设频道：空/缺省 = 普通 Ask/小纸条；sv_note = 硅谷小纸条（不进生效层）
CHANNEL_DEFAULT = ""
CHANNEL_SV_NOTE = "sv_note"


def _is_default_channel(channel: Any) -> bool:
    ch = (str(channel or "")).strip().lower()
    return ch in ("", "ask", "default", "push")


def _default_channel_sql(alias: str = "") -> str:
    """仅普通小纸条/Ask 生效层：排除 sv_note 等专用频道。"""
    col = f"{alias}.channel" if alias else "channel"
    return (
        f"(COALESCE({col}, '') = '' OR LOWER(TRIM(COALESCE({col}, ''))) "
        f"IN ('ask', 'default', 'push'))"
    )


def _channel_sql(channel: str | None, alias: str = "") -> str:
    """channel=None/默认 → 普通小纸条；否则锁定该频道（如 sv_note）。"""
    if channel is None or _is_default_channel(channel):
        return _default_channel_sql(alias)
    col = f"{alias}.channel" if alias else "channel"
    return f"LOWER(TRIM(COALESCE({col}, '')))=?"


def _enabled_rows(
    con, where: str, args: tuple, *, channel: str | None = None
) -> list[dict]:
    ch_sql = _channel_sql(channel)
    params: list[Any] = list(args)
    if channel is not None and not _is_default_channel(channel):
        params.append((channel or "").strip().lower())
    rows = con.execute(
        f"SELECT * FROM user_ask_presets WHERE enabled=1 AND ({where}) "
        f"AND {ch_sql} ORDER BY id",
        tuple(params),
    ).fetchall()
    return [dict(r) for r in rows]


def resolve_effective_presets(
    con, user: dict, *, channel: str | None = None
) -> tuple[list[dict], str]:
    """个人 > 部门 > 公司默认。返回 (presets, source)。

    source ∈ user | team | company | none
    channel=None：普通小纸条；channel=sv_note：硅谷小纸条（个人 > 公司默认，无部门层）。
    """
    uid = user.get("id")
    team = (user.get("team") or user.get("t") or "").strip()
    sv = channel is not None and not _is_default_channel(channel)
    if uid is not None:
        personal = _enabled_rows(
            con, "scope='user' AND user_id=?", (uid,), channel=channel
        )
        if personal:
            return personal, "user"
    if not sv and team:
        dept = _enabled_rows(
            con, "scope='team' AND target_team=?", (team,), channel=channel
        )
        if dept:
            return dept, "team"
    company = _enabled_rows(con, "scope='company'", (), channel=channel)
    if company:
        return company, "company"
    return [], "none"


def resolve_sv_effective_presets(con, user: dict) -> tuple[list[dict], str]:
    """硅谷小纸条：个人 > 公司默认。"""
    return resolve_effective_presets(con, user, channel=CHANNEL_SV_NOTE)


def _normalize_preset_ids(raw: Any) -> list[int]:
    if raw is None:
        return []
    if isinstance(raw, (str, int)):
        raw = [raw]
    out: list[int] = []
    seen: set[int] = set()
    for x in raw:
        try:
            i = int(x)
        except (TypeError, ValueError):
            continue
        if i <= 0 or i in seen:
            continue
        seen.add(i)
        out.append(i)
    return out


def _preset_applies_to_user(preset: dict, user: dict) -> bool:
    scope = (preset.get("scope") or "").strip()
    uid = user.get("id")
    team = (user.get("team") or user.get("t") or "").strip()
    if scope == "company":
        return True
    if scope == "team":
        return bool(team) and (preset.get("target_team") or "").strip() == team
    if scope == "user":
        return uid is not None and int(preset.get("user_id") or 0) == int(uid)
    return False


def resolve_presets_for_push(
    con,
    user: dict,
    preset_ids: list[int] | None = None,
    *,
    channel: str | None = None,
) -> tuple[list[dict], str]:
    """推送成文用的预设。

    - 未指定 preset_ids：与 resolve_effective_presets 相同（仅启用）。
    - 指定了：按勾选 ID 成文（可含停用）；并按同标题给本用户补齐个人/部门/公司 sibling，
      方便两人各有一条同名个人预设时只勾其中一条也能两边对齐。
    channel：None=普通小纸条；sv_note=硅谷频道。
    """
    picks = _normalize_preset_ids(preset_ids)
    if not picks:
        return resolve_effective_presets(con, user, channel=channel)

    rows = con.execute(
        f"SELECT * FROM user_ask_presets WHERE id IN ({','.join('?' * len(picks))})",
        tuple(picks),
    ).fetchall()
    selected = [dict(r) for r in rows]
    by_id = {int(p["id"]): p for p in selected if p.get("id") is not None}

    out: list[dict] = []
    seen: set[int] = set()
    titles: list[str] = []
    for pid in picks:
        p = by_id.get(pid)
        if not p:
            continue
        title = (p.get("title") or "").strip()
        if title and title not in titles:
            titles.append(title)
        if _preset_applies_to_user(p, user):
            i = int(p["id"])
            if i not in seen:
                seen.add(i)
                out.append(p)

    # 同标题 sibling：本用户个人 / 本部门 / 公司（显式勾选时不要求 enabled）
    # 频道跟勾选题走：硅谷题不和普通小纸条互串
    pick_channels = {
        (str(p.get("channel") or "").strip().lower() or CHANNEL_DEFAULT)
        for p in selected
    }
    for title in titles:
        cands = con.execute(
            """SELECT * FROM user_ask_presets WHERE title=?
               ORDER BY CASE scope WHEN 'user' THEN 0 WHEN 'team' THEN 1 ELSE 2 END, id""",
            (title,),
        ).fetchall()
        for r in cands:
            p = dict(r)
            pch = (str(p.get("channel") or "").strip().lower() or CHANNEL_DEFAULT)
            if pch not in pick_channels and not (
                _is_default_channel(pch) and any(_is_default_channel(c) for c in pick_channels)
            ):
                continue
            if not _preset_applies_to_user(p, user):
                continue
            i = int(p["id"])
            if i in seen:
                continue
            seen.add(i)
            out.append(p)

    if out:
        return out, "picked"
    return [], "picked_none"


def list_push_pick_candidates(
    con,
    *,
    user_ids: list[int] | None = None,
    team: str = "",
    include_company: bool = True,
) -> list[dict]:
    """推送页勾选用候选：公司 + 可选部门 + 指定用户的个人预设（含停用）。"""
    clauses: list[str] = []
    args: list[Any] = []
    if include_company:
        clauses.append("scope='company'")
    team = (team or "").strip()
    if team:
        clauses.append("(scope='team' AND target_team=?)")
        args.append(team)
    uids = _normalize_preset_ids(user_ids)
    if uids:
        clauses.append(
            f"(scope='user' AND user_id IN ({','.join('?' * len(uids))}))"
        )
        args.extend(uids)
    if not clauses:
        return []
    rows = con.execute(
        f"""SELECT * FROM user_ask_presets
            WHERE ({' OR '.join(clauses)}) AND {_default_channel_sql()}
            ORDER BY scope, target_team, user_id, id""",
        tuple(args),
    ).fetchall()
    # 归属显示名
    name_by_uid: dict[int, str] = {}
    if uids:
        ur = con.execute(
            f"SELECT id, display, username FROM users WHERE id IN ({','.join('?' * len(uids))})",
            tuple(uids),
        ).fetchall()
        for u in ur:
            name_by_uid[int(u["id"])] = (u["display"] or u["username"] or f"#{u['id']}")
    out: list[dict] = []
    for r in rows:
        d = dict(r)
        scope = (d.get("scope") or "").strip()
        owner = ""
        if scope == "user":
            owner = name_by_uid.get(int(d.get("user_id") or 0), "") or f"user#{d.get('user_id')}"
        elif scope == "team":
            owner = (d.get("target_team") or "").strip()
        else:
            owner = "全公司"
        q = (d.get("question_template") or "").replace("\r\n", "\n").strip()
        out.append(
            {
                "id": d.get("id"),
                "scope": scope,
                "title": d.get("title") or "",
                "enabled": int(d.get("enabled") or 0),
                "user_id": d.get("user_id"),
                "target_team": d.get("target_team") or "",
                "owner_label": owner,
                "question_preview": q[:120],
            }
        )
    return out


def list_for_user(con, user_id: int, team: str = "") -> list[dict]:
    """Ask 侧：返回该用户当前生效的预设（非三层并集）。"""
    rows, _ = resolve_effective_presets(con, {"id": user_id, "team": team or ""})
    return rows


def list_admin(
    con,
    *,
    scope: str = "",
    target_team: str = "",
    user_id: int | None = None,
    include_disabled: bool = True,
    channel: str | None = None,
) -> list[dict]:
    clauses: list[str] = []
    args: list[Any] = []
    if scope:
        clauses.append("scope=?")
        args.append(scope)
    if target_team:
        clauses.append("target_team=?")
        args.append(target_team)
    if user_id is not None:
        clauses.append("user_id=?")
        args.append(user_id)
    if channel is None:
        clauses.append(_default_channel_sql())
    else:
        ch = (channel or "").strip()
        if _is_default_channel(ch):
            clauses.append(_default_channel_sql())
        else:
            clauses.append("LOWER(TRIM(COALESCE(channel, '')))=?")
            args.append(ch.lower())
    if not include_disabled:
        clauses.append("enabled=1")
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    rows = con.execute(
        f"SELECT * FROM user_ask_presets{where} ORDER BY scope, target_team, user_id, id",
        tuple(args),
    ).fetchall()
    return [dict(r) for r in rows]


def list_sv_note_presets(
    con,
    *,
    include_disabled: bool = True,
    scope: str = "",
    user_id: int | None = None,
) -> list[dict]:
    """硅谷小纸条题池：channel=sv_note；可按 scope/user 筛。"""
    return list_admin(
        con,
        scope=(scope or "").strip(),
        user_id=user_id,
        include_disabled=include_disabled,
        channel=CHANNEL_SV_NOTE,
    )


def create_preset(
    con,
    *,
    title: str,
    question_template: str,
    scope: str = "user",
    user_id: int | None = None,
    target_team: str = "",
    schedule: str = "manual",
    schedule_time: str = "09:00",
    schedule_dow: int | None = None,
    team_scope: str = "",
    channel: str = "",
    created_by: int | None = None,
    enabled: int = 1,
) -> int:
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ch = (channel or "").strip()
    return db.insert_id(
        con,
        """INSERT INTO user_ask_presets(
           scope, user_id, target_team, title, question_template, schedule,
           schedule_time, schedule_dow, team_scope, channel, enabled, created_by,
           created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            scope, user_id, target_team or None, title, question_template, schedule,
            schedule_time, schedule_dow, team_scope or None, ch or None, int(enabled),
            created_by, now, now,
        ),
    )


def update_preset(con, preset_id: int, **fields) -> bool:
    allowed = {
        "title", "question_template", "schedule", "schedule_time", "schedule_dow",
        "team_scope", "enabled", "scope", "target_team", "user_id", "channel",
    }
    sets, vals = [], []
    for k, v in fields.items():
        if k in allowed:
            sets.append(f"{k}=?")
            vals.append(v)
    if not sets:
        return False
    sets.append("updated_at=?")
    vals.append(datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    vals.append(preset_id)
    con.execute(f"UPDATE user_ask_presets SET {', '.join(sets)} WHERE id=?", vals)
    return True


def delete_preset(con, preset_id: int) -> None:
    con.execute("DELETE FROM user_ask_presets WHERE id=?", (preset_id,))


# 推送/预设：把「我们部门」落到收件人 Mesh 业务队（每人部门不同，不能原样丢给模型）
_OUR_TEAM_DEIXIS_RE = re.compile(
    r"(我们|咱们)(的)?(团队|部门|组|组里)|本(团队|部门|组)"
)


def expand_our_team_deixis(text: str, team: str) -> str:
    """把「我们部门」标成收件人 Mesh 业务队，但保留指代原文。

    写成「我们部门（品牌创意团队）」而不是直接替换成队名：
    - 模型看得见具体队
    - workers 里「我们部门 / 除了我们部门之外」的 scope 正则仍能命中
    """
    t = (team or "").strip()
    if not t or not (text or "").strip():
        return text or ""

    def _repl(m: re.Match[str]) -> str:
        raw = m.group(0)
        if t in raw:
            return raw
        return f"{raw}（{t}）"

    return _OUR_TEAM_DEIXIS_RE.sub(_repl, text)


def render_question(preset: dict, user: dict) -> str:
    tpl = preset.get("question_template") or ""
    team = preset.get("team_scope") or user.get("team") or user.get("t") or ""
    display = user.get("display") or user.get("d") or user.get("username") or user.get("u") or ""
    today = datetime.date.today().isoformat()
    out = (
        tpl.replace("{team}", team)
        .replace("{user}", display)
        .replace("{today}", today)
    )
    # 统一换行，避免 \r\n 干扰检索/成文
    out = out.replace("\r\n", "\n").replace("\r", "\n")
    return expand_our_team_deixis(out, team)


def answer_preset(
    con,
    preset: dict,
    user: dict,
    *,
    date_all: bool = True,
    answer_cache: dict | None = None,
    force_refresh: bool = False,
) -> tuple[str, str]:
    """返回 (question, answer)。

    **与飞书私聊同一条大脑：** `run_harness` → `handle_message`（plan→workers→mouth）。
    channel 标 `push` 只为可观测/会话隔离；身份锚点与 `feishu_dm`/`harness`
    同属 OPEN_ID_DM_CHANNELS（按 open_id 认人），不传入 explicit_team。
    date_all 保留兼容；推送路径由 AskScope 强制最新两期窗（见 adapters.scope_from_agent）。

    answer_cache：同一次推送内按 (问句, team) 复用成文，避免同题多人各自漂移。
    force_refresh：忽略缓存重跑（质量门槛失败后的重试）；成功后仍写回 cache。
    """
    del date_all  # 推送窗在 adapters（channel=push）；非推送仍由 parse_window 处理
    import uuid

    from . import llm_sampling
    from .agent.harness import run_harness

    q = render_question(preset, user)
    team = (user.get("team") or user.get("t") or "").strip()
    cache_key = (q.strip(), team)
    if (
        answer_cache is not None
        and not force_refresh
        and cache_key in answer_cache
    ):
        return q, answer_cache[cache_key]

    open_id = (user.get("feishu_open_id") or "").strip()
    uid = user.get("id")
    # 每次推送独立会话，避免历史 active_entities 污染同题召回
    batch = uuid.uuid4().hex[:10]
    tok = llm_sampling.set_push_deterministic(True)
    try:
        # 不传 team/explicit_team：身份里的 primary_team 已够认「我们队」；
        # 若再塞 team 会把 query_scope 打成 explicit，把「除了本队之外」误收成只查本队。
        out = run_harness(
            con,
            {
                "text": q,
                "feishu_open_id": open_id,
                "mesh_user_id": int(uid) if uid is not None else None,
                "channel": "push",
                "session_id": f"push-preset-{preset.get('id')}-u{uid or 0}-{batch}",
            },
        )
    finally:
        llm_sampling.reset_push_deterministic(tok)
    ans = str(out.get("display_text") or out.get("text") or "").strip()
    if answer_cache is not None:
        answer_cache[cache_key] = ans
    # 推送→私聊轻桥：写入 dm:{open_id}，便于用户私聊短追问承接；
    # 推送本身仍用独立 session_id，不污染同题多人采样。
    if open_id and (q or ans):
        try:
            bridge_push_to_dm_session(
                open_id=open_id,
                question=q,
                answer=ans,
                mesh_user_id=int(uid) if uid is not None else None,
            )
        except Exception:
            pass
    return q, ans


def bridge_push_to_dm_session(
    *,
    open_id: str,
    question: str,
    answer: str,
    mesh_user_id: int | None = None,
) -> None:
    """把最近一次推送 Q/A 写入私聊会话工作记忆（非企业事实缓存）。"""
    oid = (open_id or "").strip()
    if not oid:
        return
    from .agent import session_state as sstore

    key = sstore.session_key_of(
        channel="feishu_dm",
        feishu_open_id=oid,
        mesh_user_id=mesh_user_id,
    )
    st = sstore.load(key)
    st.session_key = key
    q = (question or "").strip()[:200]
    a = (answer or "").strip()[:2000]
    if q:
        st.last_query = q
        st.append_turn(role="user", text=q, route="push")
    if a:
        st.append_turn(role="assistant", text=a, route="push")
    # 推送内容默认来自材料问答 → 按周报族粘性，便于「详细一点」
    if not str(st.last_source_family or "").strip():
        st.last_source_family = "published"
    if not str(st.last_intent or "").strip():
        st.last_intent = "ask_published"
    st.conversation_mode = "enterprise"
    sstore.save(st)


def lookup_test_recipient(con) -> dict | None:
    """测试推送唯一收件人：杜锦涛。找不到则返回 None（禁止 fallback）。"""
    oid = PUSH_TEST_OPEN_ID
    row = con.execute(
        "SELECT * FROM users WHERE feishu_open_id=? LIMIT 1",
        (oid,),
    ).fetchone()
    if row:
        return dict(row)
    row = con.execute(
        "SELECT * FROM users WHERE display=? OR username=? LIMIT 1",
        (PUSH_TEST_DISPLAY, PUSH_TEST_DISPLAY),
    ).fetchone()
    if not row:
        return None
    u = dict(row)
    # 名字命中但 open_id 不一致时仍拒绝，避免误推
    stored = (u.get("feishu_open_id") or "").strip()
    if stored and stored != oid:
        return None
    u["feishu_open_id"] = oid
    return u


def _due_now(preset: dict, now: datetime.datetime) -> bool:
    sched = (preset.get("schedule") or "manual").lower()
    if sched in ("manual", "on_publish", ""):
        return False
    st = (preset.get("schedule_time") or "09:00").strip()
    try:
        hh, mm = [int(x) for x in st.split(":", 1)]
    except Exception:
        hh, mm = 9, 0
    if now.hour != hh or abs(now.minute - mm) > 15:
        return False
    last = preset.get("last_pushed_at") or ""
    if last and last[:10] == now.date().isoformat():
        return False
    if sched == "weekly":
        dow = preset.get("schedule_dow")
        if dow is not None and int(dow) != now.weekday():
            return False
    return True


def run_due_pushes(con) -> int:
    """后台：到点预生成 daily/weekly（只写 push_log，默认不发飞书）。

    默认关闭 LLM：需显式 MESH_PUSH_SCHEDULE_GENERATE=1。
    真出站请用 /admin/push 测试/正式推送。
    """
    from . import push_service

    if not push_service.schedule_generate_enabled():
        return 0
    now = datetime.datetime.now()
    n = 0
    preset_rows = con.execute(
        "SELECT * FROM user_ask_presets WHERE enabled=1 AND schedule IN ('daily','weekly') "
        f"AND {_default_channel_sql()}"
    ).fetchall()
    for p in preset_rows:
        pd = dict(p)
        if not _due_now(pd, now):
            continue
        uid = pd.get("user_id")
        if not uid and pd.get("scope") == "team":
            users = con.execute(
                "SELECT * FROM users WHERE team=? AND role IN ('editor','viewer')",
                (pd.get("target_team") or "",),
            ).fetchall()
        elif pd.get("scope") == "company":
            users = con.execute(
                "SELECT * FROM users WHERE role IN ('viewer','editor','admin','owner')"
            ).fetchall()
        else:
            u = con.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
            users = [u] if u else []
        for u in users:
            if not u:
                continue
            user = dict(u)
            # 定时任务也按生效层过滤：仅当该预设属于用户当前生效集合时才推
            effective, _ = resolve_effective_presets(con, user)
            if not any(int(x.get("id") or 0) == int(pd.get("id") or 0) for x in effective):
                continue
            try:
                q, ans = answer_preset(con, pd, user)
                insert_push_log(
                    con,
                    preset_id=pd["id"],
                    user_id=user["id"],
                    answer_snippet=ans or "",
                    ok=1,
                    mode="schedule",
                    content_kind="effective_presets",
                    audience_kind="schedule",
                )
                n += 1
            except Exception as e:
                insert_push_log(
                    con,
                    preset_id=pd["id"],
                    user_id=user["id"],
                    answer_snippet="",
                    ok=0,
                    error=str(e)[:200],
                    mode="schedule",
                    content_kind="effective_presets",
                    audience_kind="schedule",
                )
        con.execute(
            "UPDATE user_ask_presets SET last_pushed_at=? WHERE id=?",
            (now.strftime("%Y-%m-%d %H:%M:%S"), pd["id"]),
        )
    return n


# 与 push_service / feishu_cards 发出上限对齐，后台推送日志展示完整正文（勿再砍到 2000）
PUSH_LOG_SNIPPET_MAX = 12000


def insert_push_log(
    con,
    *,
    preset_id: int | None,
    user_id: int | None,
    answer_snippet: str = "",
    ok: int = 1,
    error: str = "",
    mode: str = "",
    feishu_open_id: str = "",
    receive_display: str = "",
    message_id: str = "",
    audience_kind: str = "",
    content_kind: str = "",
    preset_ids: str = "",
    operator_user_id: int | None = None,
) -> None:
    cols = _push_log_cols(con)
    fields = {
        "preset_id": int(preset_id or 0),
        "user_id": user_id,
        "answer_snippet": (answer_snippet or "")[:PUSH_LOG_SNIPPET_MAX],
        "ok": int(ok),
        "error": (error or "")[:500] or None,
    }
    optional = {
        "mode": mode,
        "feishu_open_id": feishu_open_id,
        "receive_display": receive_display,
        "message_id": message_id,
        "audience_kind": audience_kind,
        "content_kind": content_kind,
        "preset_ids": preset_ids,
        "operator_user_id": operator_user_id,
    }
    for k, v in optional.items():
        if k in cols:
            fields[k] = v
    keys = list(fields.keys())
    placeholders = ",".join("?" for _ in keys)
    con.execute(
        f"INSERT INTO preset_push_log({', '.join(keys)}) VALUES ({placeholders})",
        tuple(fields[k] for k in keys),
    )


_PUSH_LOG_COLS_CACHE: set[str] | None = None


def _push_log_cols(con) -> set[str]:
    global _PUSH_LOG_COLS_CACHE
    try:
        return set(db._cols(con, "preset_push_log"))  # noqa: SLF001
    except Exception:
        return {"preset_id", "user_id", "answer_snippet", "ok", "error", "pushed_at"}
