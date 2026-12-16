"""飞书花名册 / 群成员按 open_id 对齐。"""
from __future__ import annotations

import json
import logging
import time
from typing import Any

from . import feishu_api

log = logging.getLogger("mesh.group_roster")


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def remove_chat_roster(con, *, chat_id: str, open_id: str) -> bool:
    """成员退群：只删本群 roster，保留 person_map（人还在公司）。"""
    cid = (chat_id or "").strip()
    oid = (open_id or "").strip()
    if not cid or not oid or con is None:
        return False
    try:
        con.execute(
            "DELETE FROM feishu_chat_roster WHERE chat_id=? AND open_id=?",
            (cid, oid),
        )
        con.commit()
        return True
    except Exception as e:
        log.debug("remove_chat_roster failed: %s", e)
        try:
            con.rollback()
        except Exception:
            pass
        return False


def upsert_chat_roster(
    con,
    *,
    chat_id: str,
    open_id: str,
    display_name: str = "",
    chat_name: str = "",
    member_role: str = "",
) -> None:
    cid = (chat_id or "").strip()
    oid = (open_id or "").strip()
    if not cid or not oid or con is None:
        return
    now = _now()
    name = (display_name or "").strip()
    cname = (chat_name or "").strip()
    role = (member_role or "").strip()
    try:
        existing = con.execute(
            "SELECT open_id FROM feishu_chat_roster WHERE chat_id=? AND open_id=?",
            (cid, oid),
        ).fetchone()
    except Exception:
        existing = None
    if existing:
        con.execute(
            """
            UPDATE feishu_chat_roster
            SET display_name=COALESCE(NULLIF(?, ''), display_name),
                chat_name=COALESCE(NULLIF(?, ''), chat_name),
                member_role=COALESCE(NULLIF(?, ''), member_role),
                updated_at=?
            WHERE chat_id=? AND open_id=?
            """,
            (name, cname, role, now, cid, oid),
        )
    else:
        con.execute(
            """
            INSERT INTO feishu_chat_roster(
              chat_id, open_id, display_name, chat_name, member_role, updated_at
            ) VALUES (?,?,?,?,?,?)
            """,
            (cid, oid, name, cname, role, now),
        )


def upsert_person_from_contact(
    con,
    open_id: str,
    *,
    display_name: str = "",
    contact: dict[str, Any] | None = None,
    auto_bind_user: bool = True,
) -> dict[str, Any]:
    """按 open_id 写入/刷新 feishu_person_map；可自动绑 users.feishu_open_id。"""
    from . import group_listen as gl

    oid = (open_id or "").strip()
    if not oid or con is None:
        return {}
    c = contact if isinstance(contact, dict) else {}
    name = (
        (display_name or "").strip()
        or str(c.get("name") or "").strip()
        or str(c.get("en_name") or "").strip()
    )
    union_id = str(c.get("union_id") or "").strip()
    employee_no = str(c.get("employee_no") or "").strip()
    avatar = ""
    av = c.get("avatar")
    if isinstance(av, dict):
        avatar = str(av.get("avatar_origin") or av.get("avatar_72") or "").strip()
    if not avatar:
        avatar = str(c.get("avatar_url") or "").strip()
    dept_ids = c.get("department_ids")
    if not isinstance(dept_ids, list):
        dept_ids = []
    dept_json = json.dumps([str(x) for x in dept_ids], ensure_ascii=False)[:2000]
    now = _now()

    existing = gl.get_person_map(con, oid) or {}
    prev_uid = existing.get("user_id")
    bind_uid = prev_uid
    if auto_bind_user:
        try:
            u = con.execute(
                "SELECT id FROM users WHERE feishu_open_id=? LIMIT 1",
                (oid,),
            ).fetchone()
        except Exception:
            u = None
        if u:
            uid = int(u["id"])
            if prev_uid is None or int(prev_uid or 0) <= 0:
                bind_uid = uid
            elif int(prev_uid) != uid:
                log.info(
                    "roster skip user bind conflict oid=%s have=%s mesh=%s",
                    oid[:16],
                    prev_uid,
                    uid,
                )

    # 基础 upsert 显示名 / 绑定
    gl.upsert_person_map(
        con,
        oid,
        display_name=name or str(existing.get("display_name") or ""),
        user_id=int(bind_uid) if bind_uid not in (None, "") else None,
        bind_user=True if (bind_uid is not None and str(bind_uid) != "") else False,
    )
    # 扩展列
    try:
        cols = set()
        try:
            from .. import db as dbmod

            cols = set(dbmod._cols(con, "feishu_person_map") or [])
        except Exception:
            cols = set()
        sets = ["updated_at=?"]
        params: list[Any] = [now]
        if "union_id" in cols and union_id:
            sets.append("union_id=?")
            params.append(union_id)
        if "employee_no" in cols and employee_no:
            sets.append("employee_no=?")
            params.append(employee_no)
        if "department_ids_json" in cols and dept_json and dept_json != "[]":
            sets.append("department_ids_json=?")
            params.append(dept_json)
        if "avatar_url" in cols and avatar:
            sets.append("avatar_url=?")
            params.append(avatar)
        if "synced_at" in cols:
            sets.append("synced_at=?")
            params.append(now)
        params.append(oid)
        con.execute(
            f"UPDATE feishu_person_map SET {', '.join(sets)} WHERE open_id=?",
            tuple(params),
        )
        con.commit()
    except Exception as e:
        log.debug("person_map enrich failed oid=%s: %s", oid[:16], e)
        try:
            con.rollback()
        except Exception:
            pass
    return gl.get_person_map(con, oid) or {"open_id": oid, "display_name": name}


def sync_chat_roster(con, chat_id: str, *, enrich_contact: bool = True) -> dict[str, Any]:
    """同步单个群成员 → roster + person_map。"""
    cid = (chat_id or "").strip()
    if not cid:
        return {"ok": False, "error": "chat_id_required", "members": 0}
    chat_name = ""
    try:
        info = feishu_api.get_chat(cid)
        chat_name = str(info.get("name") or "").strip()
    except Exception as e:
        log.debug("get_chat failed %s: %s", cid[:16], e)
    try:
        members = feishu_api.list_all_chat_members(cid, max_members=500)
    except Exception as e:
        return {"ok": False, "error": str(e)[:200], "chat_id": cid, "members": 0}

    n_ok = 0
    for m in members:
        if not isinstance(m, dict):
            continue
        oid = str(m.get("open_id") or "").strip()
        if not oid:
            continue
        name = str(m.get("name") or "").strip()
        upsert_chat_roster(
            con,
            chat_id=cid,
            open_id=oid,
            display_name=name,
            chat_name=chat_name,
            member_role=str(m.get("member_id_type") or ""),
        )
        contact = None
        if enrich_contact:
            try:
                contact = feishu_api.get_user(oid)
                time.sleep(0.05)
            except Exception:
                contact = None
        upsert_person_from_contact(
            con, oid, display_name=name, contact=contact, auto_bind_user=True
        )
        n_ok += 1
    try:
        con.commit()
    except Exception:
        pass
    return {
        "ok": True,
        "chat_id": cid,
        "chat_name": chat_name,
        "members": n_ok,
    }


def sync_roster(
    *,
    chat_ids: list[str] | None = None,
    max_chats: int = 200,
    enrich_contact: bool = True,
) -> dict[str, Any]:
    """同步机器人可见群（或指定群）花名册。"""
    from .. import db

    if chat_ids:
        chats = [{"chat_id": str(x).strip(), "name": ""} for x in chat_ids if str(x).strip()]
    else:
        try:
            chats = feishu_api.list_all_bot_group_chats(
                max_chats=max(1, min(int(max_chats or 200), 500))
            )
        except Exception as e:
            return {"ok": False, "error": str(e)[:300], "chats": 0}

    con = db.connect()
    results: list[dict[str, Any]] = []
    try:
        for ch in chats:
            cid = str(ch.get("chat_id") or ch.get("chatId") or "").strip()
            if not cid:
                continue
            out = sync_chat_roster(con, cid, enrich_contact=enrich_contact)
            results.append(out)
            log.info(
                "roster sync chat=%s members=%s ok=%s",
                cid[:16],
                out.get("members"),
                out.get("ok"),
            )
    finally:
        try:
            con.close()
        except Exception:
            pass

    ok_n = sum(1 for r in results if r.get("ok"))
    mem = sum(int(r.get("members") or 0) for r in results)
    return {
        "ok": ok_n == len(results) and bool(results),
        "chats": len(results),
        "chats_ok": ok_n,
        "members_upserted": mem,
        "results": results[:50],
    }


def list_chat_roster(
    con,
    chat_id: str,
    *,
    limit: int = 500,
) -> list[dict[str, Any]]:
    cid = (chat_id or "").strip()
    lim = max(1, min(int(limit or 500), 2000))
    if not cid:
        return []
    try:
        rows = con.execute(
            """
            SELECT r.*, p.user_id, p.display_name AS person_display_name,
                   p.employee_no, p.synced_at,
                   u.username AS bound_username, u.display AS bound_display
            FROM feishu_chat_roster r
            LEFT JOIN feishu_person_map p ON p.open_id = r.open_id
            LEFT JOIN users u ON u.id = p.user_id
            WHERE r.chat_id=?
            ORDER BY COALESCE(NULLIF(r.display_name,''), r.open_id)
            LIMIT ?
            """,
            (cid, lim),
        ).fetchall()
        return [dict(x) for x in rows]
    except Exception as e:
        log.warning("list_chat_roster failed: %s", e)
        try:
            rows = con.execute(
                "SELECT * FROM feishu_chat_roster WHERE chat_id=? LIMIT ?",
                (cid, lim),
            ).fetchall()
            return [dict(x) for x in rows]
        except Exception:
            return []
