"""飞书群聊消息 listen-only：落库群身份、成员快照、发言人。

与入职监听同模式：只记不答。问答路径仍由 feishu_bot @ 门控制。

运维前提（开放平台）：
- 订阅 im.message.receive_v1
- 订阅 im.chat.member.bot.added_v1（进群自动回填历史）
- 订阅 im.chat.member.user.added_v1 / deleted_v1（花名册进退群更新）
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
_USER_ADDED_TYPES = frozenset(
    {
        "im.chat.member.user.added_v1",
        "im.chat.member.user.added",
    }
)
_USER_REMOVED_TYPES = frozenset(
    {
        "im.chat.member.user.deleted_v1",
        "im.chat.member.user.deleted",
        "im.chat.member.user.withdrawn_v1",
        "im.chat.member.user.withdrawn",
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


def is_user_added_event_type(event_type: str | None) -> bool:
    t = (event_type or "").strip().lower()
    return t in {x.lower() for x in _USER_ADDED_TYPES}


def is_user_removed_event_type(event_type: str | None) -> bool:
    t = (event_type or "").strip().lower()
    return t in {x.lower() for x in _USER_REMOVED_TYPES}


def invalidate_chat_cache(chat_id: str = "") -> None:
    cid = (chat_id or "").strip()
    with _CHAT_CACHE_LOCK:
        if cid:
            _CHAT_CACHE.pop(cid, None)
        else:
            _CHAT_CACHE.clear()


def _extract_member_users(event: dict[str, Any]) -> list[dict[str, str]]:
    """从成员变更事件抽出 [{open_id, name}, ...]。"""
    out: list[dict[str, str]] = []
    users = event.get("users") or event.get("members") or []
    if isinstance(users, dict):
        users = [users]
    if not isinstance(users, list):
        users = []
    for u in users:
        if not isinstance(u, dict):
            continue
        uid = u.get("user_id") if isinstance(u.get("user_id"), dict) else {}
        if not isinstance(uid, dict):
            uid = {}
        oid = str(
            uid.get("open_id")
            or u.get("open_id")
            or u.get("member_id")
            or ""
        ).strip()
        name = str(u.get("name") or "").strip()
        if oid:
            out.append({"open_id": oid, "name": name})
    # 少数形态：单人摊在根上
    if not out:
        uid = event.get("user_id") if isinstance(event.get("user_id"), dict) else {}
        oid = str(
            (uid or {}).get("open_id")
            or event.get("open_id")
            or ""
        ).strip()
        if oid:
            out.append({"open_id": oid, "name": str(event.get("name") or "").strip()})
    return out


def parse_chat_member_change(
    event: dict[str, Any] | None,
    *,
    header: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    event = event if isinstance(event, dict) else {}
    header = header if isinstance(header, dict) else {}
    chat_id = str(event.get("chat_id") or "").strip()
    if not chat_id:
        return None
    users = _extract_member_users(event)
    if not users:
        return None
    chat_name = str(event.get("name") or event.get("chat_name") or "").strip()
    return {
        "event_id": str(header.get("event_id") or event.get("event_id") or "").strip(),
        "chat_id": chat_id,
        "chat_name": chat_name,
        "users": users,
    }


def handle_user_added_event(
    *,
    event: dict[str, Any] | None,
    header: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """用户进群 → 更新本群花名册 + person_map。"""
    if not listen_enabled():
        return {"ok": True, "skipped": True, "reason": "group_listen_off"}
    parsed = parse_chat_member_change(event, header=header)
    if not parsed:
        return {"ok": True, "skipped": True, "reason": "member_added_parse_empty"}

    from .. import db
    from . import group_roster as roster

    cid = parsed["chat_id"]
    invalidate_chat_cache(cid)
    con = db.connect()
    n = 0
    try:
        chat_name = parsed.get("chat_name") or ""
        if not chat_name:
            try:
                chat_name = str(feishu_api.get_chat(cid).get("name") or "").strip()
            except Exception:
                pass
        for u in parsed["users"]:
            oid = u["open_id"]
            name = u.get("name") or ""
            contact = None
            try:
                contact = feishu_api.get_user(oid)
                name = str(contact.get("name") or name).strip() or name
            except Exception:
                contact = None
            roster.upsert_chat_roster(
                con,
                chat_id=cid,
                open_id=oid,
                display_name=name,
                chat_name=chat_name,
            )
            roster.upsert_person_from_contact(
                con, oid, display_name=name, contact=contact, auto_bind_user=True
            )
            n += 1
        con.commit()
    finally:
        try:
            con.close()
        except Exception:
            pass
    log.info("roster user added chat=%s n=%s", cid[:16], n)
    return {
        "ok": True,
        "accepted": True,
        "mode": "roster_user_added",
        "chat_id": cid,
        "n": n,
    }


def handle_user_removed_event(
    *,
    event: dict[str, Any] | None,
    header: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """用户退群 → 从本群花名册移除（保留 person_map）。"""
    if not listen_enabled():
        return {"ok": True, "skipped": True, "reason": "group_listen_off"}
    parsed = parse_chat_member_change(event, header=header)
    if not parsed:
        return {"ok": True, "skipped": True, "reason": "member_removed_parse_empty"}

    from .. import db
    from . import group_roster as roster

    cid = parsed["chat_id"]
    invalidate_chat_cache(cid)
    con = db.connect()
    n = 0
    try:
        for u in parsed["users"]:
            if roster.remove_chat_roster(con, chat_id=cid, open_id=u["open_id"]):
                n += 1
    finally:
        try:
            con.close()
        except Exception:
            pass
    log.info("roster user removed chat=%s n=%s", cid[:16], n)
    return {
        "ok": True,
        "accepted": True,
        "mode": "roster_user_removed",
        "chat_id": cid,
        "n": n,
    }


def _parse_content_obj(content: Any) -> Any:
    if isinstance(content, dict):
        return content
    raw = str(content or "").strip()
    if not raw:
        return {}
    try:
        obj = json.loads(raw)
        return obj if isinstance(obj, (dict, list)) else {}
    except Exception:
        return {}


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


def _extract_media(content: Any, msg_type: str) -> list[dict[str, Any]]:
    """抽出飞书媒体元数据（image_key / file_key），不落二进制。"""
    obj = _parse_content_obj(content)
    out: list[dict[str, Any]] = []
    mt = (msg_type or "").strip().lower()

    def _push(*, mtype: str, key: str = "", file_name: str = "", duration: Any = None) -> None:
        key = str(key or "").strip()
        if not key and not file_name:
            return
        item: dict[str, Any] = {"type": mtype}
        if key:
            item["key"] = key
        fn = str(file_name or "").strip()
        if fn:
            item["file_name"] = fn
        if duration is not None and str(duration).strip() != "":
            try:
                item["duration"] = int(duration)
            except Exception:
                item["duration"] = str(duration)
        out.append(item)

    if isinstance(obj, dict):
        if mt == "image" or obj.get("image_key"):
            _push(mtype="image", key=str(obj.get("image_key") or ""))
        if mt in ("file", "audio", "media") or obj.get("file_key"):
            mtype = mt if mt in ("file", "audio", "media") else "file"
            if mt == "media" or str(obj.get("file_type") or "").lower() in ("mp4", "video"):
                mtype = "media"
            _push(
                mtype=mtype,
                key=str(obj.get("file_key") or ""),
                file_name=str(obj.get("file_name") or obj.get("name") or ""),
                duration=obj.get("duration"),
            )
        # post 内嵌图 / 媒体
        blocks = obj.get("content")
        if isinstance(blocks, list):
            for row in blocks:
                if not isinstance(row, list):
                    continue
                for cell in row:
                    if not isinstance(cell, dict):
                        continue
                    tag = str(cell.get("tag") or "").strip().lower()
                    if tag in ("img", "image"):
                        _push(
                            mtype="image",
                            key=str(cell.get("image_key") or cell.get("file_key") or ""),
                        )
                    elif tag in ("media", "video"):
                        _push(
                            mtype="media",
                            key=str(cell.get("file_key") or cell.get("image_key") or ""),
                            file_name=str(cell.get("file_name") or ""),
                            duration=cell.get("duration"),
                        )
                    elif tag == "file":
                        _push(
                            mtype="file",
                            key=str(cell.get("file_key") or ""),
                            file_name=str(cell.get("file_name") or ""),
                        )
    # 去重
    seen: set[str] = set()
    uniq: list[dict[str, Any]] = []
    for m in out:
        sig = f"{m.get('type')}|{m.get('key')}|{m.get('file_name')}"
        if sig in seen:
            continue
        seen.add(sig)
        uniq.append(m)
    return uniq[:20]


def _media_placeholder(media: list[dict[str, Any]], msg_type: str) -> str:
    """纯媒体无正文时的可读占位。"""
    mt = (msg_type or "").strip().lower()
    if media:
        kinds = {str(m.get("type") or "") for m in media}
        names = [str(m.get("file_name") or "").strip() for m in media if m.get("file_name")]
        if "image" in kinds and kinds <= {"image"}:
            return "[图片]" if len(media) == 1 else f"[图片×{len(media)}]"
        if "media" in kinds:
            return "[视频]"
        if "audio" in kinds:
            return "[语音]"
        if "file" in kinds:
            return f"[文件:{names[0]}]" if names else "[文件]"
    if mt == "image":
        return "[图片]"
    if mt in ("media", "video"):
        return "[视频]"
    if mt == "audio":
        return "[语音]"
    if mt == "file":
        return "[文件]"
    if mt == "sticker":
        return "[贴纸]"
    return ""


def _resolve_text_and_media(content: Any, msg_type: str) -> tuple[str, list[dict[str, Any]]]:
    text = _extract_text(content, msg_type or "text")
    media = _extract_media(content, msg_type or "")
    if not (text or "").strip():
        text = _media_placeholder(media, msg_type or "")
    return (text or "").strip(), media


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
    parent_id = str(msg.get("parent_id") or event.get("parent_id") or "").strip()
    root_id = str(msg.get("root_id") or event.get("root_id") or "").strip()
    content = msg.get("content") if "content" in msg else event.get("content")
    text, media = _resolve_text_and_media(content, msg_type or "text")
    if text and not text.startswith("["):
        try:
            from .conversation import normalize_query

            text = normalize_query(text)
        except Exception:
            pass

    from . import feishu_bot

    mentions = feishu_bot._parse_mentions(msg.get("mentions") or event.get("mentions") or [])  # noqa: SLF001

    event_id = str(header.get("event_id") or event.get("event_id") or "").strip()
    create_raw = (
        header.get("create_time")
        or msg.get("create_time")
        or event.get("create_time")
        or ""
    )
    msg_create_time = _fmt_msg_create_time(create_raw)
    raw_slim = {
        "message_id": message_id,
        "chat_id": chat_id,
        "chat_type": chat_type,
        "msg_type": msg_type,
        "parent_id": parent_id,
        "root_id": root_id,
        "sender_open_id": open_id,
        "mentions": mentions[:20],
        "media": media[:10],
        "create_time": str(create_raw),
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
        "msg_create_time": msg_create_time,
        "parent_id": parent_id,
        "root_id": root_id,
        "media_json": json.dumps(media, ensure_ascii=False)[:8000] if media else "",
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


def upsert_person_map(
    con,
    open_id: str,
    *,
    display_name: str = "",
    user_id: int | None = None,
    crm_person_id: str | None = None,
    note: str | None = None,
    bind_user: bool = False,
) -> None:
    """写入/刷新 feishu_person_map。bind_user=True 时更新 user_id（可解绑传 None）。"""
    oid = (open_id or "").strip()
    if not oid or con is None:
        return
    name = (display_name or "").strip()
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        existing = con.execute(
            "SELECT open_id, display_name, user_id, crm_person_id, note "
            "FROM feishu_person_map WHERE open_id=?",
            (oid,),
        ).fetchone()
    except Exception:
        existing = None

    if existing:
        prev_name = str(existing["display_name"] or "").strip()
        prev_uid = existing["user_id"]
        prev_crm = str(existing["crm_person_id"] or "").strip()
        prev_note = str(existing["note"] or "").strip()
        new_name = name or prev_name
        if bind_user:
            new_uid = user_id
        else:
            new_uid = prev_uid if user_id is None else user_id
        new_crm = prev_crm if crm_person_id is None else str(crm_person_id or "").strip()
        new_note = prev_note if note is None else str(note or "").strip()
        try:
            con.execute(
                """
                UPDATE feishu_person_map
                SET display_name=?, user_id=?, crm_person_id=?, note=?, updated_at=?
                WHERE open_id=?
                """,
                (new_name, new_uid, new_crm, new_note, now, oid),
            )
            con.commit()
        except Exception as e:
            log.debug("person_map update failed oid=%s: %s", oid[:16], e)
        return

    try:
        con.execute(
            """
            INSERT INTO feishu_person_map(
              open_id, display_name, user_id, crm_person_id, note, updated_at
            ) VALUES (?,?,?,?,?,?)
            """,
            (
                oid,
                name,
                user_id if bind_user else user_id,
                (crm_person_id or "") if crm_person_id is not None else "",
                (note or "") if note is not None else "",
                now,
            ),
        )
        con.commit()
    except Exception as e:
        log.debug("person_map insert failed oid=%s: %s", oid[:16], e)


def get_person_map(con, open_id: str) -> dict[str, Any] | None:
    oid = (open_id or "").strip()
    if not oid or con is None:
        return None
    try:
        r = con.execute(
            "SELECT * FROM feishu_person_map WHERE open_id=?",
            (oid,),
        ).fetchone()
        return dict(r) if r else None
    except Exception:
        return None


def list_person_map(con, *, limit: int = 200) -> list[dict[str, Any]]:
    lim = max(1, min(int(limit or 200), 500))
    try:
        rows = con.execute(
            """
            SELECT p.*, u.username AS bound_username, u.display AS bound_display
            FROM feishu_person_map p
            LEFT JOIN users u ON u.id = p.user_id
            ORDER BY p.updated_at DESC
            LIMIT ?
            """,
            (lim,),
        ).fetchall()
        return [dict(r) for r in rows]
    except Exception:
        try:
            rows = con.execute(
                "SELECT * FROM feishu_person_map ORDER BY updated_at DESC LIMIT ?",
                (lim,),
            ).fetchall()
            return [dict(r) for r in rows]
        except Exception:
            return []


def bind_person_to_user(con, open_id: str, user_id: int | None) -> dict[str, Any]:
    """手工绑定 open_id → Mesh users.id；user_id=None 解绑。"""
    oid = (open_id or "").strip()
    if not oid:
        return {"ok": False, "error": "open_id_required"}
    uid: int | None
    if user_id is None or user_id == "" or int(user_id or 0) <= 0:
        uid = None
    else:
        uid = int(user_id)
        u = con.execute("SELECT id FROM users WHERE id=?", (uid,)).fetchone()
        if not u:
            return {"ok": False, "error": "user_not_found"}
    existing = get_person_map(con, oid) or {}
    upsert_person_map(
        con,
        oid,
        display_name=str(existing.get("display_name") or ""),
        user_id=uid,
        bind_user=True,
    )
    row = get_person_map(con, oid) or {"open_id": oid, "user_id": uid}
    return {"ok": True, "person": row}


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
    speaker_name = str(out.get("speaker_name") or "").strip()
    if not speaker_name:
        for m in members:
            if str(m.get("open_id") or "").strip() == speaker:
                speaker_name = str(m.get("name") or "").strip()
                break
    if not speaker_name and speaker and con is not None:
        pm = get_person_map(con, speaker)
        if pm:
            speaker_name = str(pm.get("display_name") or "").strip()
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
          bound_team, bound_label, raw_json, msg_create_time,
          parent_id, root_id, media_json,
          thread_id, talking_with_json, talk_infer_method
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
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
        row.get("parent_id") or "",
        row.get("root_id") or "",
        row.get("media_json") or "",
        row.get("thread_id") or "",
        row.get("talking_with_json") or "",
        row.get("talk_infer_method") or "",
    )
    rid = dbmod.insert_id(con, sql, params)
    try:
        speaker = str(row.get("speaker_open_id") or "").strip()
        if speaker:
            upsert_person_map(
                con,
                speaker,
                display_name=str(row.get("speaker_name") or ""),
            )
            # 顺带记入本群 roster
            try:
                from . import group_roster as roster

                roster.upsert_chat_roster(
                    con,
                    chat_id=str(row.get("chat_id") or ""),
                    open_id=speaker,
                    display_name=str(row.get("speaker_name") or ""),
                    chat_name=str(row.get("chat_name") or ""),
                )
            except Exception:
                pass
        for m in _safe_json_list(row.get("mentions_json")):
            mid = str(m.get("open_id") or m.get("id") or "").strip()
            mname = str(m.get("name") or m.get("key") or "").strip()
            if mid:
                upsert_person_map(con, mid, display_name=mname)
    except Exception:
        pass
    try:
        con.commit()
    except Exception:
        pass
    # 增量线程推断
    try:
        from . import group_threads as threads

        infer_row = dict(row)
        infer_row["id"] = int(rid)
        threads.infer_message_incremental(con, infer_row)
    except Exception as e:
        log.debug("thread infer after insert failed: %s", e)
    return int(rid), True


def _safe_json_list(raw: Any) -> list[dict[str, Any]]:
    if isinstance(raw, list):
        return [x for x in raw if isinstance(x, dict)]
    s = str(raw or "").strip()
    if not s:
        return []
    try:
        obj = json.loads(s)
        if isinstance(obj, list):
            return [x for x in obj if isinstance(x, dict)]
    except Exception:
        pass
    return []


def _attach_person_and_reply(con, row: dict[str, Any]) -> dict[str, Any]:
    """列表展示：绑定内部人 + 回复父消息摘要 + 媒体解析。"""
    out = dict(row or {})
    speaker = str(out.get("speaker_open_id") or "").strip()
    pm = get_person_map(con, speaker) if speaker else None
    out["bound_user_id"] = pm.get("user_id") if pm else None
    out["person_display_name"] = (pm.get("display_name") if pm else None) or out.get(
        "speaker_name"
    )
    if pm and pm.get("user_id"):
        try:
            u = con.execute(
                "SELECT id, username, display FROM users WHERE id=?",
                (int(pm["user_id"]),),
            ).fetchone()
            if u:
                out["bound_username"] = u["username"]
                out["bound_user_display"] = u["display"] or u["username"]
        except Exception:
            pass

    media_raw = out.get("media_json") or ""
    media = _safe_json_list(media_raw) if not isinstance(media_raw, list) else media_raw
    if not media and isinstance(media_raw, str) and media_raw.strip().startswith("["):
        try:
            parsed = json.loads(media_raw)
            media = parsed if isinstance(parsed, list) else []
        except Exception:
            media = []
    out["media"] = media
    out["media_types"] = sorted(
        {str(m.get("type") or "") for m in media if isinstance(m, dict) and m.get("type")}
    )

    mentions = _safe_json_list(out.get("mentions_json"))
    out["mentions"] = mentions

    parent_id = str(out.get("parent_id") or "").strip()
    reply_to = None
    if parent_id:
        try:
            p = con.execute(
                """
                SELECT message_id, speaker_open_id, speaker_name, text, msg_type
                FROM feishu_group_msg_log WHERE message_id=? LIMIT 1
                """,
                (parent_id,),
            ).fetchone()
            if p:
                reply_to = {
                    "message_id": p["message_id"],
                    "speaker_open_id": p["speaker_open_id"],
                    "speaker_name": p["speaker_name"],
                    "text": (p["text"] or "")[:200],
                    "msg_type": p["msg_type"],
                }
        except Exception:
            pass
    out["reply_to"] = reply_to

    # 优先用库内推断结果；否则回退回复 / @
    stored_tw = _safe_json_list(out.get("talking_with_json"))
    if stored_tw:
        out["talking_with"] = stored_tw
    elif reply_to:
        out["talking_with"] = [
            {
                "open_id": reply_to.get("speaker_open_id"),
                "name": reply_to.get("speaker_name"),
                "via": "reply",
            }
        ]
    elif mentions:
        out["talking_with"] = [
            {
                "open_id": m.get("open_id") or m.get("id"),
                "name": m.get("name") or m.get("key"),
                "via": "mention",
            }
            for m in mentions[:10]
        ]
    else:
        out["talking_with"] = []
    out["thread_id"] = str(out.get("thread_id") or "").strip()
    out["talk_infer_method"] = str(out.get("talk_infer_method") or "").strip()
    return out


def list_group_messages(
    con,
    *,
    limit: int = 50,
    chat_id: str | None = None,
    speaker_open_id: str | None = None,
) -> list[dict]:
    lim = max(1, min(int(limit or 50), 200))
    cid = (chat_id or "").strip()
    speaker = (speaker_open_id or "").strip()
    clauses: list[str] = []
    params: list[Any] = []
    if cid:
        clauses.append("chat_id=?")
        params.append(cid)
    if speaker:
        clauses.append("speaker_open_id=?")
        params.append(speaker)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    rows = con.execute(
        f"SELECT * FROM feishu_group_msg_log{where} ORDER BY id DESC LIMIT ?",
        (*params, lim),
    ).fetchall()
    return [_attach_person_and_reply(con, dict(r)) for r in rows]


def _resource_type_for_media(mtype: str) -> str:
    t = (mtype or "").strip().lower()
    return "image" if t == "image" else "file"


def archive_message_media(
    *,
    log_id: int | None,
    message_id: str,
    chat_id: str,
    media: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """从飞书拉媒体 → 七牛 → 回写 media_json（含 url）。失败不抛。"""
    from . import object_store

    mid = (message_id or "").strip()
    cid = (chat_id or "").strip()
    items = [m for m in (media or []) if isinstance(m, dict)]
    if not mid or not items:
        return items
    if not object_store.qiniu_configured():
        return items

    updated: list[dict[str, Any]] = []
    changed = False
    for m in items:
        out = dict(m)
        if str(out.get("url") or "").strip():
            updated.append(out)
            continue
        key = str(out.get("key") or "").strip()
        if not key:
            updated.append(out)
            continue
        mtype = str(out.get("type") or "file").strip().lower() or "file"
        try:
            blob, ctype = feishu_api.download_message_resource(
                mid,
                key,
                resource_type=_resource_type_for_media(mtype),
            )
            obj_key = object_store.build_object_key(
                chat_id=cid,
                message_id=mid,
                media_key=key,
                mtype=mtype,
                file_name=str(out.get("file_name") or ""),
                mime=ctype,
            )
            url = object_store.upload_bytes(
                blob,
                key=obj_key,
                mime=ctype,
                force_resumable=(mtype in ("media", "video") or ctype.startswith("video/")),
            )
            out["url"] = url
            out["object_key"] = obj_key
            out["archived_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            changed = True
        except Exception as e:
            out["archive_error"] = str(e)[:200]
            log.warning(
                "media archive failed msg=%s key=%s: %s",
                mid[:20],
                key[:24],
                e,
            )
        updated.append(out)

    if changed and log_id:
        try:
            from .. import db

            con = db.connect()
            try:
                con.execute(
                    "UPDATE feishu_group_msg_log SET media_json=? WHERE id=?",
                    (json.dumps(updated, ensure_ascii=False)[:8000], int(log_id)),
                )
                con.commit()
            finally:
                con.close()
        except Exception as e:
            log.warning("media_json update failed id=%s: %s", log_id, e)
    return updated


def schedule_media_archive(
    *,
    log_id: int | None,
    message_id: str,
    chat_id: str,
    media_json: str | list | None,
) -> None:
    """后台归档，不堵 webhook。"""
    from . import object_store

    if not object_store.media_archive_enabled():
        return
    if isinstance(media_json, list):
        media = [m for m in media_json if isinstance(m, dict)]
    else:
        media = _safe_json_list(media_json)
        if not media:
            raw = str(media_json or "").strip()
            if raw.startswith("["):
                try:
                    parsed = json.loads(raw)
                    media = [m for m in parsed if isinstance(m, dict)] if isinstance(parsed, list) else []
                except Exception:
                    media = []
    if not media or not (message_id or "").strip():
        return
    # 已有 url 则跳过
    if all(str(m.get("url") or "").strip() for m in media):
        return

    def _run() -> None:
        try:
            archive_message_media(
                log_id=log_id,
                message_id=message_id,
                chat_id=chat_id,
                media=media,
            )
        except Exception as e:
            log.warning("schedule_media_archive crashed: %s", e)

    threading.Thread(target=_run, name="mesh-media-archive", daemon=True).start()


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

    if inserted and enriched.get("media_json"):
        schedule_media_archive(
            log_id=rid,
            message_id=str(enriched.get("message_id") or ""),
            chat_id=str(enriched.get("chat_id") or ""),
            media_json=enriched.get("media_json"),
        )
    if inserted:
        try:
            from .. import group_link

            group_link.schedule(rid, str(enriched.get("chat_name") or ""))
        except Exception as e:
            log.warning("group_link schedule failed: %s", e)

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
    text, media = _resolve_text_and_media(content, msg_type or "text")
    if text and not text.startswith("["):
        try:
            from .conversation import normalize_query

            text = normalize_query(text)
        except Exception:
            pass

    from . import feishu_bot

    mentions = feishu_bot._parse_mentions(item.get("mentions") or [])  # noqa: SLF001
    create_raw = item.get("create_time") or item.get("create_time_ms") or ""
    msg_create_time = _fmt_msg_create_time(create_raw)
    parent_id = str(item.get("parent_id") or "").strip()
    root_id = str(item.get("root_id") or "").strip()
    raw_slim = {
        "message_id": message_id,
        "chat_id": cid,
        "msg_type": msg_type,
        "parent_id": parent_id,
        "root_id": root_id,
        "create_time": str(create_raw),
        "sender_open_id": open_id,
        "media": media[:10],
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
        "parent_id": parent_id,
        "root_id": root_id,
        "media_json": json.dumps(media, ensure_ascii=False)[:8000] if media else "",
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
            rid, ins = record_group_message(con, row)
            if ins:
                inserted += 1
                try:
                    from . import object_store as _os

                    if _os.media_archive_history_enabled() and row.get("media_json"):
                        schedule_media_archive(
                            log_id=rid,
                            message_id=str(row.get("message_id") or ""),
                            chat_id=cid,
                            media_json=row.get("media_json"),
                        )
                except Exception:
                    pass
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

    条数口径：对外只报总量（库内 total，否则 scanned）。
    """
    gname = (chat_name or "").strip() or "本群"
    if (error or "").strip():
        return (
            f"Mesh 人到了，旧账还在翻——新消息我会先记着。急着问就 @我。"
        )
    # 对外只报总量：库内 total 优先，否则 scanned，再否则 inserted
    total_i = max(0, int(total or 0))
    scanned_i = max(0, int(scanned or 0))
    inserted_i = max(0, int(inserted or 0))
    if total_i > 0:
        n = total_i
    elif scanned_i > 0:
        n = scanned_i
    else:
        n = inserted_i

    if n <= 0:
        hist = "群里暂时没什么旧账可翻，那我就从现在开始听。"
        hist_alt = "历史几乎是空的，我从现在起接着记。"
    else:
        hist = f"刚才把历史翻了一遍，大约记了 {n} 条，保证不抢麦、不剧透。"
        hist_alt = f"聊天记录我已偷偷背完（约 {n} 条），保证不外传。"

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
            f"{'历史已同步约 ' + str(n) + ' 条；' if n else ''}"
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
        # 6（原 7）
        (
            f"Mesh 打卡成功。我已把「以前发生过什么」大致摸清"
            f"{('（约 ' + str(n) + ' 条）') if n else ''}。\n"
            f"平时隐身；你们聊，我听着。\n"
            f"卡壳了就 @我。"
        ),
        # 7（原 8）
        (
            f"嗨，我是 Mesh——公司情报的随身小本本。\n"
            f"{('本群历史约记了 ' + str(n) + ' 条，') if n else ''}"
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
