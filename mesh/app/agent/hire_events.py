"""飞书员工入职事件：只监听落库，不自动推送。

订阅事件：`contact.user.created_v3`（飞书开放平台 · 通讯录 · 员工入职）。
后续确定欢迎/小纸条文案后，再按 `feishu_hire_log.action_status=pending` 批量动作。
"""
from __future__ import annotations

import json
import logging
import threading
from typing import Any

log = logging.getLogger("mesh.hire_events")

HIRE_EVENT_TYPES = frozenset(
    {
        "contact.user.created_v3",
        "contact.user.created",
        # 旧版事件名（若仍有租户推送）
        "user_add",
        "user.add",
    }
)


def is_hire_event_type(event_type: str) -> bool:
    t = (event_type or "").strip().lower()
    if not t:
        return False
    if t in {x.lower() for x in HIRE_EVENT_TYPES}:
        return True
    # 防御：偶发带前缀/大小写漂移
    return t.endswith("contact.user.created_v3") or t.endswith("contact.user.created")


def _as_dict(v: Any) -> dict[str, Any]:
    return v if isinstance(v, dict) else {}


def parse_hire_payload(
    *,
    event_type: str,
    event: dict[str, Any] | None,
    header: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """从飞书事件体抽出入职用户字段；解析失败返回 None。"""
    ev = _as_dict(event)
    hdr = _as_dict(header)
    obj = _as_dict(ev.get("object") or ev.get("user") or ev)
    open_id = str(
        obj.get("open_id")
        or _as_dict(obj.get("user_id") if isinstance(obj.get("user_id"), dict) else {}).get(
            "open_id"
        )
        or ev.get("open_id")
        or ""
    ).strip()
    if not open_id and not obj.get("name") and not obj.get("user_id"):
        return None

    dept_ids = obj.get("department_ids") or obj.get("department") or []
    if not isinstance(dept_ids, list):
        dept_ids = []
    # created 事件文档：部门有时在 old_object（异常兜底）
    if not dept_ids:
        old = _as_dict(ev.get("old_object"))
        raw = old.get("department_ids") or []
        if isinstance(raw, list):
            dept_ids = raw

    status = obj.get("status") if isinstance(obj.get("status"), dict) else {}
    name = str(obj.get("name") or "").strip()
    nickname = str(obj.get("nickname") or "").strip()
    en_name = str(obj.get("en_name") or "").strip()
    display = name or nickname or en_name or open_id or "?"

    join_time = obj.get("join_time")
    try:
        join_time_i = int(join_time) if join_time not in (None, "") else None
    except (TypeError, ValueError):
        join_time_i = None

    emp_type = obj.get("employee_type")
    try:
        emp_type_i = int(emp_type) if emp_type not in (None, "") else None
    except (TypeError, ValueError):
        emp_type_i = None

    # 精简 raw，避免把头像大字段塞爆
    raw_slim = {
        "header": {
            "event_id": hdr.get("event_id"),
            "event_type": hdr.get("event_type") or event_type,
            "create_time": hdr.get("create_time"),
            "tenant_key": hdr.get("tenant_key"),
        },
        "object": {
            k: obj.get(k)
            for k in (
                "open_id",
                "union_id",
                "user_id",
                "name",
                "en_name",
                "nickname",
                "employee_no",
                "employee_type",
                "job_title",
                "join_time",
                "department_ids",
                "status",
                "leader_user_id",
            )
            if k in obj
        },
    }

    return {
        "event_id": str(hdr.get("event_id") or "").strip(),
        "event_type": (event_type or str(hdr.get("event_type") or "")).strip(),
        "feishu_open_id": open_id,
        "union_id": str(obj.get("union_id") or "").strip(),
        "user_id": str(obj.get("user_id") or "").strip()
        if not isinstance(obj.get("user_id"), dict)
        else "",
        "display_name": display,
        "en_name": en_name,
        "nickname": nickname,
        "employee_no": str(obj.get("employee_no") or "").strip(),
        "employee_type": emp_type_i,
        "job_title": str(obj.get("job_title") or "").strip(),
        "join_time": join_time_i,
        "department_ids_json": json.dumps(
            [str(x) for x in dept_ids], ensure_ascii=False
        ),
        "status_json": json.dumps(status, ensure_ascii=False) if status else "",
        "raw_json": json.dumps(raw_slim, ensure_ascii=False)[:8000],
        "action_status": "pending",
    }


def record_hire_event(con, row: dict[str, Any]) -> tuple[int | None, bool]:
    """写入 feishu_hire_log。返回 (id, inserted)。同 event_id 幂等跳过。"""
    if not row:
        return None, False
    event_id = str(row.get("event_id") or "").strip()
    if event_id:
        exists = con.execute(
            "SELECT id FROM feishu_hire_log WHERE event_id=?", (event_id,)
        ).fetchone()
        if exists:
            return int(exists["id"]), False

    from .. import db as dbmod

    sql = """
        INSERT INTO feishu_hire_log(
          event_id, event_type, feishu_open_id, union_id, user_id,
          display_name, en_name, nickname, employee_no, employee_type,
          job_title, join_time, department_ids_json, status_json,
          raw_json, action_status
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """
    params = (
        event_id or None,
        row.get("event_type") or "",
        row.get("feishu_open_id") or "",
        row.get("union_id") or "",
        row.get("user_id") or "",
        row.get("display_name") or "",
        row.get("en_name") or "",
        row.get("nickname") or "",
        row.get("employee_no") or "",
        row.get("employee_type"),
        row.get("job_title") or "",
        row.get("join_time"),
        row.get("department_ids_json") or "[]",
        row.get("status_json") or "",
        row.get("raw_json") or "",
        row.get("action_status") or "pending",
    )
    rid = dbmod.insert_id(con, sql, params)
    try:
        con.commit()
    except Exception:
        pass
    return int(rid), True


def list_hire_events(con, *, limit: int = 50, action_status: str | None = None) -> list[dict]:
    lim = max(1, min(int(limit or 50), 200))
    if action_status:
        rows = con.execute(
            """
            SELECT * FROM feishu_hire_log
            WHERE action_status=?
            ORDER BY id DESC LIMIT ?
            """,
            (action_status, lim),
        ).fetchall()
    else:
        rows = con.execute(
            "SELECT * FROM feishu_hire_log ORDER BY id DESC LIMIT ?",
            (lim,),
        ).fetchall()
    return [dict(r) for r in rows]


def bump_org_directory_async() -> None:
    """入职后后台刷通讯录缓存，方便后续推送受众立刻可见。"""

    def _run() -> None:
        try:
            from .feishu_hands import org_directory as od

            od.load_directory(force=True)
            log.info("org directory refreshed after hire event")
        except Exception as e:
            log.warning("org directory refresh after hire failed: %s", e)

    threading.Thread(target=_run, name="mesh-hire-org-refresh", daemon=True).start()


def handle_hire_event(
    *,
    event_type: str,
    event: dict[str, Any] | None,
    header: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """落库 + 刷通讯录；不做推送。"""
    parsed = parse_hire_payload(event_type=event_type, event=event, header=header)
    if not parsed:
        return {"ok": True, "skipped": True, "reason": "hire_parse_empty"}

    from .. import db

    con = db.connect()
    try:
        rid, inserted = record_hire_event(con, parsed)
    finally:
        try:
            con.close()
        except Exception:
            pass

    log.info(
        "hire event recorded id=%s inserted=%s open_id=%s name=%s event_type=%s",
        rid,
        inserted,
        parsed.get("feishu_open_id"),
        parsed.get("display_name"),
        parsed.get("event_type"),
    )
    if inserted:
        bump_org_directory_async()
    return {
        "ok": True,
        "accepted": True,
        "mode": "hire_listen",
        "hire_log_id": rid,
        "inserted": inserted,
        "feishu_open_id": parsed.get("feishu_open_id"),
        "display_name": parsed.get("display_name"),
        "action_status": "pending",
    }
