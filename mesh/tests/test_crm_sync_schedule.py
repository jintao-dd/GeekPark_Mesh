"""CRM 定时同步：到点窗口与 slot 占坑（不碰 Notion / 不碰周报锚点）。"""
import datetime
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import crm_sync_schedule as sched


def test_due_slot_morning_and_evening(monkeypatch):
    monkeypatch.setenv("MESH_CRM_SYNC_TIMES", "09:00,21:00")
    monkeypatch.setenv("MESH_CRM_SYNC_TZ", "Asia/Shanghai")
    monkeypatch.setenv("MESH_CRM_SYNC_WINDOW_MIN", "20")
    tz = ZoneInfo("Asia/Shanghai")

    morning = datetime.datetime(2026, 10, 28, 9, 5, tzinfo=tz)
    assert sched.due_slot(morning) == "2026-10-28|09:00"

    evening = datetime.datetime(2026, 10, 28, 21, 10, tzinfo=tz)
    assert sched.due_slot(evening) == "2026-10-28|21:00"

    midday = datetime.datetime(2026, 10, 28, 12, 0, tzinfo=tz)
    assert sched.due_slot(midday) is None


def test_due_slot_outside_window(monkeypatch):
    monkeypatch.setenv("MESH_CRM_SYNC_TIMES", "09:00")
    monkeypatch.setenv("MESH_CRM_SYNC_WINDOW_MIN", "10")
    tz = ZoneInfo("Asia/Shanghai")
    too_late = datetime.datetime(2026, 10, 28, 9, 25, tzinfo=tz)
    assert sched.due_slot(too_late) is None


def test_claim_slot_once():
    from app import db, notion_crm

    con = db.connect()
    try:
        notion_crm.ensure_crm_schema(con)
        con.execute("DELETE FROM crm_sync_state WHERE kind=?", (sched._SCHEDULE_KIND,))
        db.commit_retry(con)
        assert sched.claim_slot(con, "2026-10-28|09:00") is True
        assert sched.claim_slot(con, "2026-10-28|09:00") is False
        assert sched.claim_slot(con, "2026-10-28|21:00") is True
    finally:
        try:
            con.execute("DELETE FROM crm_sync_state WHERE kind=?", (sched._SCHEDULE_KIND,))
            db.commit_retry(con)
        except Exception:
            pass
        con.close()


def test_maybe_run_skips_when_disabled(monkeypatch):
    monkeypatch.setenv("MESH_CRM_SYNC_SCHEDULE", "0")
    assert sched.maybe_run_once() is None


def test_schedule_does_not_touch_cross_anchor_api():
    """契约提醒：定时模块不得写周报消费锚点。"""
    src = Path(sched.__file__).read_text(encoding="utf-8")
    assert "commit_anchors" not in src
    assert "crm_ingest" not in src
    assert "INSERT INTO crm_cross_anchor" not in src
