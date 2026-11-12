"""飞书群聊消息 listen-only：落库群身份、成员快照、发言人。

与入职监听同模式：只记不答。问答路径仍由 feishu_bot @ 门控制。

运维前提（开放平台）：
- 订阅 im.message.receive_v1
- 订阅 im.chat.member.bot.added_v1（进群自动回填历史）
- 开启「接收群聊中所有消息」（否则只能收到 @ 机器人的）
- 应用需有读群信息 / 成员 / 通讯录 / 发消息权限
开关：MESH_FEISHU_GROUP_LISTEN=0 可关（默认开）。
进群提示：MESH_FEISHU_GROUP_JOIN_ANNOUNCE=1 可开（默认关；开启后仅一条短说明，无按钮交互）。
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from typing import Any

from . import feishu_api

log = logging.getLogger("mesh.group_listen")

_BOT_ADDED_TYPES = frozenset(
    {
        "im.chat.member.bot.added_v1",
        "im.chat.member.bot.added",
    }
)

# chat_id → {at, chat_name, members, member_count}
_CHAT_CACHE: dict[str, dict[str, Any]] = {}
_CHAT_CACHE_LOCK = threading.Lock()
_CHAT_CACHE_TTL_SEC = 600.0

# open_id → {at, name}
_USER_CACHE: dict[str, dict[str, Any]] = {}
_USER_CACHE_LOCK = threading.Lock()
_USER_CACHE_TTL_SEC = 1800.0


def listen_enabled() -> bool:
    flag = (os.environ.get("MESH_FEISHU_GROUP_LISTEN") or "1").strip().lower()
    return flag not in ("0", "false", "no", "off")


def join_announce_enabled() -> bool:
    """进群后是否发一条知情短提示。默认关；=1 可开。"""
    flag = (os.environ.get("MESH_FEISHU_GROUP_JOIN_ANNOUNCE") or "0").strip().lower()
    return flag in ("1", "true", "yes", "on")


def is_bot_added_event_type(event_type: str | None) -> bool:
    t = (event_type or "").strip().lower()
    return t in {x.lower() for x in _BOT_ADDED_TYPES}


def _extract_text(content: Any, msg_type: str) -> str:
    from . import feishu_bot

    if isinstance(content, dict):
        if msg_type == "post":
            return feishu_bot._extract_post_text(content)  # noqa: SLF001
        return str(content.get("text") or "").strip() or feishu_bot._extract_post_text(content)
    raw = str(content or "")
    if msg_type == "post":
        return feishu_bot._extract_post_text(raw)
    return feishu_bot._extract_text(raw)


def parse_group_message(
    event: dict[str, Any] | None,
    *,
    header: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """抽出群消息 listen 行；非群 / bot 发言返回 None。空正文也可记。"""
    event = event if isinstance(event, dict) else {}
    header = header if isinstance(header, dict) else {}

    msg = event.get("message") or {}
    if isinstance(msg, str):
        try:
            msg = json.loads(msg)
        except Exception:
            msg = {}
    if not isinstance(msg, dict):
        msg = {}
    if not msg and event.get("message_type") and (event.get("chat_id") or event.get("content") is not None):
        msg = event

    sender = event.get("sender") or {}
    if isinstance(sender, str):
        try:
            sender = json.loads(sender)
        except Exception:
            sender = {}
    if not isinstance(sender, dict):
        sender = {}
    sender_id = sender.get("sender_id") or {}
    if isinstance(sender_id, str):
        try:
            sender_id = json.loads(sender_id)
        except Exception:
            sender_id = {}
    if not isinstance(sender_id, dict):
        sender_id = {}
    if not sender_id and event.get("open_id"):
        sender_id = {"open_id": event.get("open_id")}

    sender_type = str(sender.get("sender_type") or event.get("sender_type") or "user").strip().lower()
    if sender_type and sender_type not in ("user",):
        return None

    chat_type = str(msg.get("chat_type") or event.get("chat_type") or "").strip().lower()
    if chat_type and chat_type != "group":
        return None
    # 缺 chat_type 时：有 chat_id 且不是纯 p2p 私聊标记才收；无 chat_type 的旧回调靠 channel 推断
    chat_id = str(msg.get("chat_id") or event.get("chat_id") or "").strip()
    if not chat_id:
        return None
    if chat_type == "p2p":
        return None
    # 私聊 chat_id 通常也存在；强制要求 chat_type==group，否则缺省时不记私聊
    if not chat_type:
        # 开放平台 v2 群消息必带 chat_type=group；缺省保守跳过
        return None

    open_id = str(
        sender_id.get("open_id")
        or sender_id.get("user_id")
        or event.get("open_id")
        or ""
    ).strip()
    msg_type = str(msg.get("message_type") or event.get("message_type") or "").strip().lower()
    message_id = str(msg.get("message_id") or event.get("message_id") or "").strip()
    content = msg.get("content") if "content" in msg else event.get("content")
    text = _extract_text(content, msg_type or "text")
    if text:
        try:
            from .conversation import normalize_query

            text = normalize_query(text)
        except Exception:
            pass

    from . import feishu_bot

    mentions = feishu_bot._parse_mentions(msg.get("mentions") or event.get("mentions") or [])  # noqa: SLF001

    event_id = str(header.get("event_id") or event.get("event_id") or "").strip()
    raw_slim = {
        "message_id": message_id,
        "chat_id": chat_id,
        "chat_type": chat_type,
        "msg_type": msg_type,
        "sender_open_id": open_id,
        "mentions": mentions[:20],
    }
    return {
        "event_id": event_id,
        "message_id": message_id,
        "chat_id": chat_id,
        "chat_type": chat_type or "group",
        "speaker_open_id": open_id,
        "speaker_type": sender_type or "user",
        "msg_type": msg_type or "",
        "text": (text or "")[:4000],
        "mentions_json": json.dumps(mentions, ensure_ascii=False)[:4000],
        "raw_json": json.dumps(raw_slim, ensure_ascii=False)[:8000],
    }


def _cached_chat_context(chat_id: str) -> dict[str, Any]:
    cid = (chat_id or "").strip()
    now = time.time()
    with _CHAT_CACHE_LOCK:
        hit = _CHAT_CACHE.get(cid)
        if hit and (now - float(hit.get("at") or 0)) < _CHAT_CACHE_TTL_SEC:
            return {
                "chat_name": hit.get("chat_name") or "",
                "members": list(hit.get("members") or []),
                "member_count": int(hit.get("member_count") or 0),
            }

    chat_name = ""
    members: list[dict[str, Any]] = []
    try:
        info = feishu_api.get_chat(cid)
        chat_name = str(info.get("name") or "").strip()
        if not chat_name and isinstance(info.get("i18n_names"), dict):
            i18n = info["i18n_names"]
            chat_name = str(i18n.get("zh_cn") or i18n.get("en_us") or "").strip()
    except Exception as e:
        log.warning("group_listen get_chat failed chat=%s: %s", cid[:16], e)

    try:
        members = feishu_api.list_all_chat_members(cid, max_members=500)
    except Exception as e:
        log.warning("group_listen list_members failed chat=%s: %s", cid[:16], e)

    out = {
        "chat_name": chat_name,
        "members": members,
        "member_count": len(members),
    }
    with _CHAT_CACHE_LOCK:
        _CHAT_CACHE[cid] = {"at": now, **out}
    return out


def _cached_user_name(open_id: str) -> str:
    oid = (open_id or "").strip()
    if not oid:
        return ""
    now = time.time()
    with _USER_CACHE_LOCK:
        hit = _USER_CACHE.get(oid)
        if hit and (now - float(hit.get("at") or 0)) < _USER_CACHE_TTL_SEC:
            return str(hit.get("name") or "")
    name = ""
    try:
        user = feishu_api.get_user(oid)
        name = str(
            user.get("name")
            or user.get("nickname")
            or user.get("en_name")
            or ""
        ).strip()
    except Exception as e:
        log.debug("group_listen get_user failed oid=%s: %s", oid[:16], e)
    with _USER_CACHE_LOCK:
        _USER_CACHE[oid] = {"at": now, "name": name}
    return name


def enrich_row(row: dict[str, Any], con=None) -> dict[str, Any]:
    """补群名、成员快照、发言人姓名；可选读 feishu_chat_bindings.team。"""
    out = dict(row or {})
    cid = str(out.get("chat_id") or "").strip()
    ctx = _cached_chat_context(cid) if cid else {"chat_name": "", "members": [], "member_count": 0}
    out["chat_name"] = ctx.get("chat_name") or ""
    members = ctx.get("members") or []
    out["members_json"] = json.dumps(members, ensure_ascii=False)[:20000]
    out["member_count"] = int(ctx.get("member_count") or len(members))

    speaker = str(out.get("speaker_open_id") or "").strip()
    speaker_name = ""
    for m in members:
        if str(m.get("open_id") or "").strip() == speaker:
            speaker_name = str(m.get("name") or "").strip()
            break
    if not speaker_name and speaker:
        speaker_name = _cached_user_name(speaker)
    out["speaker_name"] = speaker_name

    team = ""
    label = ""
    if con is not None and cid:
        try:
            r = con.execute(
                "SELECT team, label FROM feishu_chat_bindings WHERE chat_id=?",
                (cid,),
            ).fetchone()
            if r:
                team = str(r["team"] or "").strip()
                label = str(r["label"] or "").strip()
        except Exception:
            pass
    out["bound_team"] = team
    out["bound_label"] = label
    if label and not out.get("chat_name"):
        out["chat_name"] = label
    return out


def record_group_message(con, row: dict[str, Any]) -> tuple[int | None, bool]:
    """写入 feishu_group_msg_log。按 message_id / event_id 幂等。"""
    if not row:
        return None, False
    message_id = str(row.get("message_id") or "").strip()
    event_id = str(row.get("event_id") or "").strip()
    if message_id:
        exists = con.execute(
            "SELECT id FROM feishu_group_msg_log WHERE message_id=?",
            (message_id,),
        ).fetchone()
        if exists:
            return int(exists["id"]), False
    if event_id:
        exists = con.execute(
            "SELECT id FROM feishu_group_msg_log WHERE event_id=?",
            (event_id,),
        ).fetchone()
        if exists:
            return int(exists["id"]), False

    from .. import db as dbmod

    sql = """
        INSERT INTO feishu_group_msg_log(
          event_id, message_id, chat_id, chat_name, chat_type,
          speaker_open_id, speaker_name, speaker_type,
          msg_type, text, mentions_json, members_json, member_count,
          bound_team, bound_label, raw_json, msg_create_time
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """
    params = (
        event_id or None,
        message_id or None,
        row.get("chat_id") or "",
        row.get("chat_name") or "",
        row.get("chat_type") or "group",
        row.get("speaker_open_id") or "",
        row.get("speaker_name") or "",
        row.get("speaker_type") or "user",
        row.get("msg_type") or "",
        row.get("text") or "",
        row.get("mentions_json") or "[]",
        row.get("members_json") or "[]",
        int(row.get("member_count") or 0),
        row.get("bound_team") or "",
        row.get("bound_label") or "",
        row.get("raw_json") or "",
        row.get("msg_create_time") or "",
    )
    rid = dbmod.insert_id(con, sql, params)
    try:
        con.commit()
    except Exception:
        pass
    return int(rid), True


def list_group_messages(
    con,
    *,
    limit: int = 50,
    chat_id: str | None = None,
) -> list[dict]:
    lim = max(1, min(int(limit or 50), 200))
    cid = (chat_id or "").strip()
    if cid:
        rows = con.execute(
            """
            SELECT * FROM feishu_group_msg_log
            WHERE chat_id=?
            ORDER BY id DESC LIMIT ?
            """,
            (cid, lim),
        ).fetchall()
    else:
        rows = con.execute(
            "SELECT * FROM feishu_group_msg_log ORDER BY id DESC LIMIT ?",
            (lim,),
        ).fetchall()
    return [dict(r) for r in rows]


def handle_group_listen(
    *,
    event: dict[str, Any] | None,
    header: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """解析 → 富化 → 落库。失败不抛到 webhook。"""
    if not listen_enabled():
        return {"ok": True, "skipped": True, "reason": "group_listen_off"}
    parsed = parse_group_message(event, header=header)
    if not parsed:
        return {"ok": True, "skipped": True, "reason": "not_group_or_empty"}

    from .. import db

    con = db.connect()
    try:
        enriched = enrich_row(parsed, con=con)
        rid, inserted = record_group_message(con, enriched)
    finally:
        try:
            con.close()
        except Exception:
            pass

    log.info(
        "group msg recorded id=%s inserted=%s chat=%s(%s) speaker=%s(%s) members=%s msg_type=%s",
        rid,
        inserted,
        (enriched.get("chat_id") or "")[:16],
        enriched.get("chat_name") or "-",
        (enriched.get("speaker_open_id") or "")[:16],
        enriched.get("speaker_name") or "-",
        enriched.get("member_count"),
        enriched.get("msg_type") or "-",
    )
    return {
        "ok": True,
        "accepted": True,
        "mode": "group_listen",
        "log_id": rid,
        "inserted": inserted,
        "chat_id": enriched.get("chat_id"),
        "chat_name": enriched.get("chat_name"),
        "speaker_open_id": enriched.get("speaker_open_id"),
        "speaker_name": enriched.get("speaker_name"),
        "member_count": enriched.get("member_count"),
    }


def _fmt_msg_create_time(raw: Any) -> str:
    """飞书 create_time 多为秒级时间戳字符串 → 本地可读。"""
    s = str(raw or "").strip()
    if not s:
        return ""
    try:
        ts = int(s)
        if ts > 10_000_000_000:  # ms
            ts = ts // 1000
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))
    except Exception:
        return s[:32]


def parse_history_message(
    item: dict[str, Any] | None,
    *,
    chat_id: str = "",
) -> dict[str, Any] | None:
    """把 GET /im/v1/messages 的一条转成 listen 行；非 user 跳过。"""
    item = item if isinstance(item, dict) else {}
    if item.get("deleted"):
        return None
    sender = item.get("sender") or {}
    if not isinstance(sender, dict):
        sender = {}
    sender_type = str(sender.get("sender_type") or "user").strip().lower()
    if sender_type and sender_type not in ("user",):
        return None

    cid = str(item.get("chat_id") or chat_id or "").strip()
    if not cid:
        return None
    message_id = str(item.get("message_id") or "").strip()
    msg_type = str(item.get("msg_type") or item.get("message_type") or "").strip().lower()
    open_id = str(sender.get("id") or sender.get("open_id") or "").strip()
    # 历史接口偶发带 name
    sender_name_hint = str(sender.get("name") or "").strip()

    body = item.get("body") if isinstance(item.get("body"), dict) else {}
    content = body.get("content") if body else item.get("content")
    text = _extract_text(content, msg_type or "text")
    if text:
        try:
            from .conversation import normalize_query

            text = normalize_query(text)
        except Exception:
            pass

    from . import feishu_bot

    mentions = feishu_bot._parse_mentions(item.get("mentions") or [])  # noqa: SLF001
    create_raw = item.get("create_time") or item.get("create_time_ms") or ""
    msg_create_time = _fmt_msg_create_time(create_raw)
    raw_slim = {
        "message_id": message_id,
        "chat_id": cid,
        "msg_type": msg_type,
        "create_time": str(create_raw),
        "sender_open_id": open_id,
        "source": "history_backfill",
    }
    row = {
        "event_id": f"hist:{message_id}" if message_id else "",
        "message_id": message_id,
        "chat_id": cid,
        "chat_type": "group",
        "speaker_open_id": open_id,
        "speaker_type": sender_type or "user",
        "msg_type": msg_type or "",
        "text": (text or "")[:4000],
        "mentions_json": json.dumps(mentions, ensure_ascii=False)[:4000],
        "raw_json": json.dumps(raw_slim, ensure_ascii=False)[:8000],
        "msg_create_time": msg_create_time,
    }
    if sender_name_hint:
        row["speaker_name"] = sender_name_hint
    return row


def backfill_chat_history(
    con,
    chat_id: str,
    *,
    max_pages: int = 200,
    page_size: int = 50,
    chat_name_hint: str = "",
) -> dict[str, Any]:
    """拉取单个群历史并幂等写入。返回统计。"""
    cid = (chat_id or "").strip()
    if not cid:
        return {"ok": False, "error": "chat_id_required", "scanned": 0, "inserted": 0}

    base = {
        "chat_id": cid,
        "chat_type": "group",
        "chat_name": (chat_name_hint or "").strip(),
    }
    enriched_ctx = enrich_row(base, con=con)
    chat_name = enriched_ctx.get("chat_name") or chat_name_hint or ""
    members_json = enriched_ctx.get("members_json") or "[]"
    member_count = int(enriched_ctx.get("member_count") or 0)
    bound_team = enriched_ctx.get("bound_team") or ""
    bound_label = enriched_ctx.get("bound_label") or ""

    scanned = 0
    inserted = 0
    skipped = 0
    dup = 0
    pages = 0
    token = ""
    err = ""
    cap_pages = max(1, min(int(max_pages or 200), 500))
    psz = max(1, min(int(page_size or 50), 50))

    for _ in range(cap_pages):
        try:
            page = feishu_api.list_chat_messages(
                cid,
                page_size=psz,
                page_token=token,
                sort_type="ByCreateTimeAsc",
            )
        except Exception as e:
            err = str(e)[:300]
            log.warning("backfill list_messages failed chat=%s: %s", cid[:16], e)
            break
        pages += 1
        items = page.get("items") or []
        for item in items:
            scanned += 1
            parsed = parse_history_message(item, chat_id=cid)
            if not parsed:
                skipped += 1
                continue
            speaker = str(parsed.get("speaker_open_id") or "").strip()
            speaker_name = str(parsed.get("speaker_name") or "").strip()
            if not speaker_name and speaker:
                # 先从成员快照找
                try:
                    for m in json.loads(members_json):
                        if str(m.get("open_id") or "").strip() == speaker:
                            speaker_name = str(m.get("name") or "").strip()
                            break
                except Exception:
                    pass
                if not speaker_name:
                    speaker_name = _cached_user_name(speaker)
            row = {
                **parsed,
                "chat_name": chat_name,
                "speaker_name": speaker_name,
                "members_json": members_json,
                "member_count": member_count,
                "bound_team": bound_team,
                "bound_label": bound_label,
            }
            _, ins = record_group_message(con, row)
            if ins:
                inserted += 1
            else:
                dup += 1
        if not page.get("has_more"):
            break
        token = str(page.get("page_token") or "").strip()
        if not token:
            break
        time.sleep(0.05)

    out = {
        "ok": not err,
        "chat_id": cid,
        "chat_name": chat_name,
        "pages": pages,
        "scanned": scanned,
        "inserted": inserted,
        "duplicates": dup,
        "skipped": skipped,
        "member_count": member_count,
        "error": err or None,
    }
    log.info(
        "group history backfill chat=%s(%s) pages=%s scanned=%s inserted=%s dup=%s skip=%s err=%s",
        cid[:16],
        chat_name or "-",
        pages,
        scanned,
        inserted,
        dup,
        skipped,
        err or "-",
    )
    return out


def backfill_all_group_history(
    *,
    max_pages_per_chat: int = 200,
    max_chats: int = 200,
    chat_ids: list[str] | None = None,
) -> dict[str, Any]:
    """对机器人可见的全部群（或指定 chat_ids）回填历史。"""
    from .. import db

    wanted = [str(x).strip() for x in (chat_ids or []) if str(x).strip()]
    if wanted:
        chats = [{"chat_id": c, "name": ""} for c in wanted]
    else:
        try:
            chats = feishu_api.list_all_bot_group_chats(max_chats=max_chats)
        except Exception as e:
            return {"ok": False, "error": str(e)[:300], "chats": []}

    con = db.connect()
    results: list[dict[str, Any]] = []
    try:
        for c in chats:
            cid = str(c.get("chat_id") or "").strip()
            if not cid:
                continue
            results.append(
                backfill_chat_history(
                    con,
                    cid,
                    max_pages=max_pages_per_chat,
                    chat_name_hint=str(c.get("name") or ""),
                )
            )
    finally:
        try:
            con.close()
        except Exception:
            pass

    inserted = sum(int(r.get("inserted") or 0) for r in results)
    scanned = sum(int(r.get("scanned") or 0) for r in results)
    errors = [r for r in results if r.get("error")]
    return {
        "ok": len(errors) == 0,
        "n_chats": len(results),
        "scanned": scanned,
        "inserted": inserted,
        "errors": len(errors),
        "chats": results,
    }


def parse_bot_added_event(
    event: dict[str, Any] | None,
    *,
    header: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """抽出机器人进群事件的 chat_id / 群名。"""
    event = event if isinstance(event, dict) else {}
    header = header if isinstance(header, dict) else {}
    chat_id = str(event.get("chat_id") or "").strip()
    if not chat_id:
        return None
    name = str(event.get("name") or "").strip()
    if not name and isinstance(event.get("i18n_names"), dict):
        i18n = event["i18n_names"]
        name = str(i18n.get("zh_cn") or i18n.get("en_us") or "").strip()
    op = event.get("operator_id") if isinstance(event.get("operator_id"), dict) else {}
    return {
        "event_id": str(header.get("event_id") or event.get("event_id") or "").strip(),
        "chat_id": chat_id,
        "chat_name": name,
        "operator_open_id": str(op.get("open_id") or "").strip(),
        "external": bool(event.get("external")),
    }


def build_join_announce_text(
    *,
    chat_name: str = "",
    inserted: int = 0,
    scanned: int = 0,
    total: int = 0,
    error: str = "",
    variant: int | None = None,
) -> str:
    """进群短提示文案（亲切、轻搞怪；默认不发送，需显式打开开关）。

    条数口径：优先用库内总量 / 扫过条数，不能只用「本次新插入」
    （重进群时 inserted 常为 0/1，会误报成「只记了 1 条」）。
    """
    gname = (chat_name or "").strip() or "本群"
    if (error or "").strip():
        return (
            f"Mesh 人到了，旧账还在翻——新消息我会先记着。急着问就 @我。"
        )
    inserted_i = max(0, int(inserted or 0))
    scanned_i = max(0, int(scanned or 0))
    total_i = max(0, int(total or 0))
    # 对外展示「掌握了多少」：库总量与本次扫描取大
    known = max(total_i, scanned_i, inserted_i)

    if known <= 0:
        hist = "群里暂时没什么旧账可翻，那我就从现在开始听。"
        hist_alt = "历史几乎是空的，我从现在起接着记。"
    elif inserted_i > 0 and known > inserted_i:
        hist = (
            f"刚才又把历史翻了一遍，新同步 {inserted_i} 条"
            f"（本群已掌握约 {known} 条），保证不抢麦、不剧透。"
        )
        hist_alt = (
            f"聊天记录核对完毕：新补 {inserted_i} 条，"
            f"库里一共约 {known} 条，保证不外传。"
        )
    elif inserted_i > 0:
        hist = f"刚才把历史翻了一遍，大约记了 {known} 条，保证不抢麦、不剧透。"
        hist_alt = f"聊天记录我已偷偷背完（约 {known} 条），保证不外传。"
    else:
        # 重进群：全是重复，但仍应报「已掌握多少」
        hist = (
            f"历史我刚又核对过（约 {known} 条都在库里），"
            f"没有新的要补，保证不抢麦、不剧透。"
        )
        hist_alt = f"聊天记录早就齐了（约 {known} 条），保证不外传。"

    n = known
    templates = (
        # 1
        (
            f"Mesh 报到！不是来水群的，是来当透明记事本的。\n"
            f"{hist}\n"
            f"平时当透明人；想问公司近况、谁在推什么，直接 @我。"
        ),
        # 2
        (
            f"Mesh 新群打卡成功，{hist_alt}\n"
            f"平时当透明人；想问公司近况、谁在推什么，直接 @我。"
        ),
        # 3
        (
            f"Mesh 溜进来了。\n"
            f"{hist}\n"
            f"问近况、问谁在推什么，@我就行。"
        ),
        # 4
        (
            f"大家好，我是 Mesh，群里的隐形记事员。\n"
            f"{'本群已掌握约 ' + str(n) + ' 条历史；' if n else ''}"
            f"我不抢麦，只怕你们漏线索。\n"
            f"需要情报时 @我。"
        ),
        # 5
        (
            f"Mesh 新群报道：人到了，嘴很严。\n"
            f"{'刚把聊天记录过了一遍（约 ' + str(n) + ' 条），' if n else ''}"
            f"保证不外传、不刷屏。\n"
            f"有事 @我；没事当我不存在。"
        ),
        # 6
        (
            f"Mesh 入座。不是来聊天的，是来帮你们留底的。\n"
            f"{('约 ' + str(n) + ' 条旧账已在库；') if n else ''}"
            f"实时消息也会默默接着记。\n"
            f"想问公司近况，直接 @我。"
        ),
        # 7
        (
            f"Mesh 打卡成功。我已把「以前发生过什么」大致摸清"
            f"{('（约 ' + str(n) + ' 条）') if n else ''}。\n"
            f"平时隐身；你们聊，我听着。\n"
            f"卡壳了就 @我。"
        ),
        # 8
        (
            f"嗨，我是 Mesh——公司情报的随身小本本。\n"
            f"{('本群历史约掌握 ' + str(n) + ' 条，') if n else ''}"
            f"不剧透、不水群。\n"
            f"问进展、问人对齐，@我。"
        ),
    )
    if variant is None:
        # 用 chat 名 + 条数做稳定轮换，同群重复进不会每次乱跳太多
        seed = abs(hash(f"{gname}|{n}"))
        idx = seed % len(templates)
    else:
        idx = int(variant) % len(templates)
    return templates[idx]


def _announce_join(chat_id: str, *, chat_name: str = "", backfill: dict[str, Any] | None = None) -> None:
    if not join_announce_enabled():
        return
    cid = (chat_id or "").strip()
    if not cid:
        return
    bf = backfill or {}
    total = int(bf.get("total") or 0)
    if total <= 0:
        try:
            from .. import db as dbmod

            con = dbmod.connect()
            try:
                row = con.execute(
                    "SELECT COUNT(*) AS n FROM feishu_group_msg_log WHERE chat_id=?",
                    (cid,),
                ).fetchone()
                total = int(row["n"] if row else 0)
            finally:
                con.close()
        except Exception:
            total = 0
    body = build_join_announce_text(
        chat_name=chat_name or str(bf.get("chat_name") or ""),
        inserted=int(bf.get("inserted") or 0),
        scanned=int(bf.get("scanned") or 0),
        total=total,
        error=str(bf.get("error") or ""),
    )
    try:
        feishu_api.send_message(
            receive_id=cid,
            receive_id_type="chat_id",
            msg_type="text",
            content={"text": body},
        )
    except Exception as e:
        log.warning("group join announce failed chat=%s: %s", cid[:16], e)


def _run_join_backfill(chat_id: str, *, chat_name: str = "") -> dict[str, Any]:
    from .. import db

    con = db.connect()
    try:
        return backfill_chat_history(
            con,
            chat_id,
            max_pages=200,
            chat_name_hint=chat_name,
        )
    finally:
        try:
            con.close()
        except Exception:
            pass


def schedule_join_backfill(chat_id: str, *, chat_name: str = "") -> None:
    """后台回填 + 可选进群短提示（不阻塞 webhook）。"""

    def _run() -> None:
        cid = (chat_id or "").strip()
        if not cid:
            return
        try:
            out = _run_join_backfill(cid, chat_name=chat_name)
        except Exception as e:
            log.warning("join backfill crashed chat=%s: %s", cid[:16], e)
            out = {"ok": False, "error": str(e)[:300], "inserted": 0, "scanned": 0}
        try:
            _announce_join(cid, chat_name=chat_name, backfill=out)
        except Exception as e:
            log.warning("join announce wrapper failed: %s", e)

    threading.Thread(
        target=_run,
        name="mesh-group-join-backfill",
        daemon=True,
    ).start()


def handle_bot_added_event(
    *,
    event: dict[str, Any] | None,
    header: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """机器人进群：异步回填该群历史；可选发一条知情短提示（无按钮交互）。"""
    if not listen_enabled():
        return {"ok": True, "skipped": True, "reason": "group_listen_off"}
    parsed = parse_bot_added_event(event, header=header)
    if not parsed:
        return {"ok": True, "skipped": True, "reason": "bot_added_parse_empty"}

    schedule_join_backfill(
        parsed["chat_id"],
        chat_name=str(parsed.get("chat_name") or ""),
    )
    log.info(
        "bot added → schedule backfill chat=%s(%s) operator=%s",
        parsed["chat_id"][:16],
        parsed.get("chat_name") or "-",
        (parsed.get("operator_open_id") or "")[:16],
    )
    return {
        "ok": True,
        "accepted": True,
        "mode": "group_join_backfill",
        "chat_id": parsed["chat_id"],
        "chat_name": parsed.get("chat_name") or "",
        "announce": join_announce_enabled(),
    }


if __name__ == "__main__":
    # docker exec … python -m app.agent.group_listen
    import json
    import sys

    summary = backfill_all_group_history()
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    sys.exit(0 if summary.get("ok") else 1)
