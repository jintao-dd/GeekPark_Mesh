"""Notion CRM 底库定时增量同步（与周报 crm_cross_anchor 解耦）。

默认每天 09:00 / 21:00（Asia/Shanghai）各跑一次增量 + Take 页面正文。
只推进 crm_sync_state，不碰各期消费锚点。

环境变量：
  MESH_CRM_SYNC_SCHEDULE   默认 1；设 0/false/off 关闭
  MESH_CRM_SYNC_TIMES      默认 09:00,21:00（逗号分隔 HH:MM）
  MESH_CRM_SYNC_TZ         默认 Asia/Shanghai
  MESH_CRM_SYNC_WINDOW_MIN 到点前后容差分钟，默认 20
"""
from __future__ import annotations

import datetime
import logging
import os
import time
from zoneinfo import ZoneInfo

_log = logging.getLogger("mesh.crm_sync_schedule")

_SCHEDULE_KIND = "_mesh_schedule"
_POLL_SEC = 60


def schedule_enabled() -> bool:
    return (os.environ.get("MESH_CRM_SYNC_SCHEDULE") or "1").strip().lower() not in (
        "0",
        "false",
        "no",
        "off",
    )


def schedule_tz() -> ZoneInfo:
    name = (os.environ.get("MESH_CRM_SYNC_TZ") or "Asia/Shanghai").strip() or "Asia/Shanghai"
    try:
        return ZoneInfo(name)
    except Exception:
        return ZoneInfo("Asia/Shanghai")


def schedule_times() -> list[tuple[int, int]]:
    raw = (os.environ.get("MESH_CRM_SYNC_TIMES") or "09:00,21:00").strip()
    out: list[tuple[int, int]] = []
    for part in raw.split(","):
        p = part.strip()
        if not p:
            continue
        try:
            hh, mm = [int(x) for x in p.split(":", 1)]
            if 0 <= hh <= 23 and 0 <= mm <= 59:
                out.append((hh, mm))
        except Exception:
            continue
    return out or [(9, 0), (21, 0)]


def schedule_window_min() -> int:
    try:
        return max(1, min(45, int(os.environ.get("MESH_CRM_SYNC_WINDOW_MIN") or "20")))
    except Exception:
        return 20


def _fmt_hm(hh: int, mm: int) -> str:
    return f"{hh:02d}:{mm:02d}"


def due_slot(now: datetime.datetime | None = None) -> str | None:
    """若当前落在某个到点窗口内，返回 slot id：YYYY-MM-DD|HH:MM。"""
    tz = schedule_tz()
    n = now.astimezone(tz) if now else datetime.datetime.now(tz)
    window = schedule_window_min()
    for hh, mm in schedule_times():
        target = n.replace(hour=hh, minute=mm, second=0, microsecond=0)
        delta = abs((n - target).total_seconds())
        if delta <= window * 60:
            return f"{n.date().isoformat()}|{_fmt_hm(hh, mm)}"
    return None


def _ensure_schedule_row(con) -> None:
    from . import notion_crm

    notion_crm.ensure_crm_schema(con)
    row = con.execute(
        "SELECT kind FROM crm_sync_state WHERE kind=?", (_SCHEDULE_KIND,)
    ).fetchone()
    if row:
        return
    con.execute(
        "INSERT INTO crm_sync_state(kind, status, updated_at) VALUES(?,?,?)",
        (_SCHEDULE_KIND, "idle", datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")),
    )


def last_claimed_slot(con) -> str:
    row = con.execute(
        "SELECT cursor_last_edited FROM crm_sync_state WHERE kind=?",
        (_SCHEDULE_KIND,),
    ).fetchone()
    if not row:
        return ""
    return (row["cursor_last_edited"] if hasattr(row, "keys") else row[0]) or ""


def claim_slot(con, slot: str) -> bool:
    """原子占坑：同一 slot 只让一个进程跑。成功返回 True。"""
    from . import db

    _ensure_schedule_row(con)
    if last_claimed_slot(con) == slot:
        return False
    now = datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
    cur = con.execute(
        "UPDATE crm_sync_state SET cursor_last_edited=?, last_incr_at=?, status=?, "
        "error=?, updated_at=? WHERE kind=? AND COALESCE(cursor_last_edited,'') != ?",
        (slot, now, "running", "", now, _SCHEDULE_KIND, slot),
    )
    db.commit_retry(con)
    try:
        n = int(getattr(cur, "rowcount", 0) or 0)
    except Exception:
        n = 0
    if n > 0:
        return True
    return last_claimed_slot(con) == slot


def mark_slot_done(con, slot: str, *, ok: bool, detail: str = "") -> None:
    from . import db

    now = datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
    con.execute(
        "UPDATE crm_sync_state SET status=?, error=?, last_incr_at=?, updated_at=? WHERE kind=?",
        (
            "ok" if ok else "error",
            (detail or "")[:500],
            now,
            now,
            _SCHEDULE_KIND,
        ),
    )
    db.commit_retry(con)


def maybe_run_once(*, now: datetime.datetime | None = None) -> dict | None:
    """到点则增量同步底库；未到点 / 已跑过 / 关闭则返回 None。"""
    if not schedule_enabled():
        return None
    slot = due_slot(now)
    if not slot:
        return None

    from . import db, notion_crm

    if not notion_crm._token():
        _log.info("crm schedule skip slot=%s (no NOTION_TOKEN)", slot)
        return {"ok": False, "slot": slot, "reason": "no_token"}

    con = db.connect()
    try:
        if not claim_slot(con, slot):
            return {"ok": True, "slot": slot, "skipped": "already_claimed"}
        _log.info("crm schedule sync start slot=%s", slot)
        try:
            out = notion_crm.sync_all(full=False, con=con, with_blocks=True)
            mark_slot_done(con, slot, ok=True, detail="incr+blocks")
            _log.info(
                "crm schedule sync done slot=%s counts=%s",
                slot,
                (out or {}).get("counts"),
            )
            return {"ok": True, "slot": slot, "sync": out}
        except Exception as e:
            mark_slot_done(con, slot, ok=False, detail=str(e)[:500])
            _log.warning("crm schedule sync failed slot=%s: %s", slot, e)
            return {"ok": False, "slot": slot, "error": str(e)[:500]}
    finally:
        con.close()


def run_loop(*, poll_sec: int = _POLL_SEC) -> None:
    """进程内守护循环；由 main 启动线程调用。"""
    _log.info(
        "crm schedule loop on times=%s tz=%s window=%sm",
        ",".join(_fmt_hm(h, m) for h, m in schedule_times()),
        schedule_tz().key,
        schedule_window_min(),
    )
    while True:
        try:
            if schedule_enabled():
                maybe_run_once()
        except Exception as e:
            _log.warning("crm schedule loop tick failed: %s", e)
        time.sleep(max(15, int(poll_sec or _POLL_SEC)))
