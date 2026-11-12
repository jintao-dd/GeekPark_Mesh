"""群消息上下文线程 / 对话对象推断（确定性规则，无 LLM）。"""
from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime
from typing import Any

log = logging.getLogger("mesh.group_threads")


def thread_window_sec() -> int:
    """基础上下文窗：默认 1 天。"""
    raw = (os.environ.get("MESH_GROUP_THREAD_WINDOW_SEC") or "86400").strip()
    try:
        return max(60, min(int(raw), 7 * 86400))
    except Exception:
        return 86400


def thread_extend_sec() -> int:
    """上一轮已在对话线程中时的放宽窗：默认 3 天（不少于基础窗）。"""
    base = thread_window_sec()
    raw = (os.environ.get("MESH_GROUP_THREAD_EXTEND_SEC") or "259200").strip()
    try:
        ext = max(60, min(int(raw), 7 * 86400))
    except Exception:
        ext = 259200
    return max(base, ext)


def _effective_window_sec(prev: dict[str, Any] | None, base: int | None = None) -> int:
    win = int(base if base is not None else thread_window_sec())
    if not prev:
        return win
    method = str(prev.get("talk_infer_method") or "").strip().lower()
    # 已有有效对话串时放宽，避免跨半天/隔夜接话被切断
    if method and method != "none":
        return max(win, thread_extend_sec())
    return win


def _parse_ts(row: dict[str, Any]) -> float:
    for key in ("msg_create_time", "created_at"):
        s = str(row.get(key) or "").strip()
        if not s:
            continue
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
            try:
                return datetime.strptime(s[:19], fmt).timestamp()
            except Exception:
                pass
        try:
            return float(s)
        except Exception:
            pass
    return 0.0


def _safe_list(raw: Any) -> list[dict[str, Any]]:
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


def _name_for(open_id: str, *, hint: str = "", roster_names: dict[str, str] | None = None) -> str:
    if hint:
        return hint
    if roster_names and open_id in roster_names:
        return roster_names[open_id]
    return ""


def _talking_entry(open_id: str, name: str, via: str) -> dict[str, str]:
    return {
        "open_id": (open_id or "").strip(),
        "name": (name or "").strip(),
        "via": via,
    }


def infer_one(
    msg: dict[str, Any],
    *,
    prev: dict[str, Any] | None,
    parent: dict[str, Any] | None,
    id_to_msg: dict[str, dict[str, Any]],
    roster_names: dict[str, str] | None = None,
    window_sec: int | None = None,
) -> dict[str, Any]:
    """对单条消息推断 thread_id / talking_with / method。返回要写回的字段。"""
    base_win = int(window_sec if window_sec is not None else thread_window_sec())
    win = _effective_window_sec(prev, base_win)
    mid = str(msg.get("message_id") or "").strip()
    speaker = str(msg.get("speaker_open_id") or "").strip()
    parent_id = str(msg.get("parent_id") or "").strip()
    root_id = str(msg.get("root_id") or "").strip()
    mentions = _safe_list(msg.get("mentions_json"))

    # 1) 回复
    if parent_id:
        p = parent or id_to_msg.get(parent_id)
        p_speaker = str((p or {}).get("speaker_open_id") or "").strip()
        p_name = str((p or {}).get("speaker_name") or "").strip()
        thread = (
            root_id
            or str((p or {}).get("thread_id") or "").strip()
            or parent_id
            or mid
        )
        talking = []
        if p_speaker and p_speaker != speaker:
            talking.append(
                _talking_entry(
                    p_speaker,
                    _name_for(p_speaker, hint=p_name, roster_names=roster_names),
                    "reply",
                )
            )
        return {
            "thread_id": thread,
            "talking_with_json": json.dumps(talking, ensure_ascii=False),
            "talk_infer_method": "reply",
        }

    # 2) @
    mention_people = []
    for m in mentions:
        oid = str(m.get("open_id") or m.get("id") or "").strip()
        if not oid or oid == speaker:
            continue
        mention_people.append(
            _talking_entry(
                oid,
                _name_for(oid, hint=str(m.get("name") or ""), roster_names=roster_names),
                "mention",
            )
        )
    if mention_people:
        thread = mid
        if prev:
            prev_ts = _parse_ts(prev)
            cur_ts = _parse_ts(msg)
            if prev_ts and cur_ts and abs(cur_ts - prev_ts) <= win:
                prev_tw = _safe_list(prev.get("talking_with_json"))
                prev_ids = {
                    str(x.get("open_id") or "")
                    for x in prev_tw
                } | {str(prev.get("speaker_open_id") or "")}
                cur_ids = {x["open_id"] for x in mention_people} | {speaker}
                if prev_ids & cur_ids:
                    thread = str(prev.get("thread_id") or prev.get("message_id") or mid)
        return {
            "thread_id": thread,
            "talking_with_json": json.dumps(mention_people, ensure_ascii=False),
            "talk_infer_method": "mention",
        }

    # 3) 时间窗上下文
    if prev:
        prev_ts = _parse_ts(prev)
        cur_ts = _parse_ts(msg)
        if prev_ts and cur_ts and abs(cur_ts - prev_ts) <= win:
            prev_speaker = str(prev.get("speaker_open_id") or "").strip()
            prev_tw = _safe_list(prev.get("talking_with_json"))
            prev_other_ids = {
                str(x.get("open_id") or "").strip()
                for x in prev_tw
                if str(x.get("open_id") or "").strip()
            }
            same_continue = bool(speaker and speaker == prev_speaker)
            # 同一人续说；或被上一条点到；或窗内换人接话（A↔B）
            join = same_continue or (speaker in prev_other_ids) or (
                bool(prev_speaker) and bool(speaker) and speaker != prev_speaker
            )
            if join:
                thread = str(prev.get("thread_id") or prev.get("message_id") or mid)
                talking = []
                if prev_speaker and prev_speaker != speaker:
                    talking.append(
                        _talking_entry(
                            prev_speaker,
                            _name_for(
                                prev_speaker,
                                hint=str(prev.get("speaker_name") or ""),
                                roster_names=roster_names,
                            ),
                            "context",
                        )
                    )
                for x in prev_tw:
                    oid = str(x.get("open_id") or "").strip()
                    if not oid or oid == speaker:
                        continue
                    if any(t["open_id"] == oid for t in talking):
                        continue
                    talking.append(
                        _talking_entry(
                            oid,
                            _name_for(
                                oid, hint=str(x.get("name") or ""), roster_names=roster_names
                            ),
                            "context",
                        )
                    )
                return {
                    "thread_id": thread,
                    "talking_with_json": json.dumps(talking[:10], ensure_ascii=False),
                    "talk_infer_method": "context",
                }

    # 4) 新开
    return {
        "thread_id": mid or "",
        "talking_with_json": "[]",
        "talk_infer_method": "none",
    }


def infer_threads_for_chat(
    con,
    chat_id: str,
    *,
    limit: int = 5000,
) -> dict[str, Any]:
    """按时间升序全量重算某群线程字段。"""
    cid = (chat_id or "").strip()
    if not cid or con is None:
        return {"ok": False, "error": "chat_id_required", "updated": 0}
    lim = max(1, min(int(limit or 5000), 20000))
    rows = con.execute(
        """
        SELECT id, message_id, chat_id, speaker_open_id, speaker_name,
               parent_id, root_id, mentions_json, msg_create_time, created_at,
               thread_id, talking_with_json, talk_infer_method
        FROM feishu_group_msg_log
        WHERE chat_id=?
        ORDER BY COALESCE(NULLIF(msg_create_time,''), created_at) ASC, id ASC
        LIMIT ?
        """,
        (cid, lim),
    ).fetchall()
    msgs = [dict(r) for r in rows]
    id_to_msg: dict[str, dict[str, Any]] = {}
    roster_names: dict[str, str] = {}
    try:
        for r in con.execute(
            "SELECT open_id, display_name FROM feishu_chat_roster WHERE chat_id=?",
            (cid,),
        ).fetchall():
            oid = str(r["open_id"] or "").strip()
            if oid:
                roster_names[oid] = str(r["display_name"] or "").strip()
    except Exception:
        pass
    try:
        for r in con.execute(
            "SELECT open_id, display_name FROM feishu_person_map"
        ).fetchall():
            oid = str(r["open_id"] or "").strip()
            if oid and oid not in roster_names:
                roster_names[oid] = str(r["display_name"] or "").strip()
    except Exception:
        pass

    updated = 0
    prev: dict[str, Any] | None = None
    win = thread_window_sec()
    for msg in msgs:
        mid = str(msg.get("message_id") or "").strip()
        parent = id_to_msg.get(str(msg.get("parent_id") or "").strip())
        fields = infer_one(
            msg,
            prev=prev,
            parent=parent,
            id_to_msg=id_to_msg,
            roster_names=roster_names,
            window_sec=win,
        )
        msg.update(fields)
        if mid:
            id_to_msg[mid] = msg
        try:
            con.execute(
                """
                UPDATE feishu_group_msg_log
                SET thread_id=?, talking_with_json=?, talk_infer_method=?
                WHERE id=?
                """,
                (
                    fields.get("thread_id") or "",
                    fields.get("talking_with_json") or "[]",
                    fields.get("talk_infer_method") or "none",
                    int(msg["id"]),
                ),
            )
            updated += 1
        except Exception as e:
            log.debug("thread update failed id=%s: %s", msg.get("id"), e)
        prev = msg
    try:
        con.commit()
    except Exception:
        pass
    return {"ok": True, "chat_id": cid, "scanned": len(msgs), "updated": updated}


def infer_message_incremental(con, row: dict[str, Any]) -> dict[str, Any]:
    """新消息写入后：用同群上一条 + 父消息推断并回写。"""
    cid = str(row.get("chat_id") or "").strip()
    rid = row.get("id")
    if not cid or rid is None or con is None:
        return {}
    prev = None
    try:
        prev_r = con.execute(
            """
            SELECT id, message_id, chat_id, speaker_open_id, speaker_name,
                   parent_id, root_id, mentions_json, msg_create_time, created_at,
                   thread_id, talking_with_json, talk_infer_method
            FROM feishu_group_msg_log
            WHERE chat_id=? AND id<?
            ORDER BY id DESC LIMIT 1
            """,
            (cid, int(rid)),
        ).fetchone()
        prev = dict(prev_r) if prev_r else None
    except Exception:
        prev = None
    parent = None
    parent_id = str(row.get("parent_id") or "").strip()
    if parent_id:
        try:
            pr = con.execute(
                """
                SELECT id, message_id, speaker_open_id, speaker_name, thread_id,
                       talking_with_json, parent_id, root_id
                FROM feishu_group_msg_log WHERE message_id=? LIMIT 1
                """,
                (parent_id,),
            ).fetchone()
            parent = dict(pr) if pr else None
        except Exception:
            parent = None
    id_to_msg: dict[str, dict[str, Any]] = {}
    if parent and parent.get("message_id"):
        id_to_msg[str(parent["message_id"])] = parent
    if prev and prev.get("message_id"):
        id_to_msg[str(prev["message_id"])] = prev
    fields = infer_one(row, prev=prev, parent=parent, id_to_msg=id_to_msg)
    try:
        con.execute(
            """
            UPDATE feishu_group_msg_log
            SET thread_id=?, talking_with_json=?, talk_infer_method=?
            WHERE id=?
            """,
            (
                fields.get("thread_id") or "",
                fields.get("talking_with_json") or "[]",
                fields.get("talk_infer_method") or "none",
                int(rid),
            ),
        )
        con.commit()
    except Exception as e:
        log.debug("incremental thread infer failed: %s", e)
    return fields
