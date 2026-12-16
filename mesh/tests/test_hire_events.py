# -*- coding: utf-8 -*-
from __future__ import annotations

import json
import sqlite3

from app.agent import feishu_bot, hire_events as hire_mod


def _hire_body(*, event_id="evt_hire_1", open_id="ou_newhire", name="测试新人"):
    return {
        "schema": "2.0",
        "header": {
            "event_id": event_id,
            "event_type": "contact.user.created_v3",
            "create_time": "1730700000000",
            "token": "",
            "app_id": "cli_x",
            "tenant_key": "tenant_x",
        },
        "event": {
            "object": {
                "open_id": open_id,
                "union_id": "on_u",
                "name": name,
                "nickname": "新人花名",
                "employee_no": "G-999",
                "employee_type": 1,
                "job_title": "编辑",
                "join_time": 1730688000,
                "department_ids": ["od_dept_1"],
                "status": {
                    "is_activated": True,
                    "is_resigned": False,
                    "is_frozen": False,
                    "is_exited": False,
                    "is_unjoin": False,
                },
            }
        },
    }


def _sqlite_con(path):
    c = sqlite3.connect(str(path))
    c.row_factory = sqlite3.Row
    c.execute(
        """CREATE TABLE IF NOT EXISTS feishu_hire_log(
          id INTEGER PRIMARY KEY, event_id TEXT UNIQUE, event_type TEXT,
          feishu_open_id TEXT, union_id TEXT, user_id TEXT,
          display_name TEXT, en_name TEXT, nickname TEXT, employee_no TEXT,
          employee_type INTEGER, job_title TEXT, join_time INTEGER,
          department_ids_json TEXT, status_json TEXT, raw_json TEXT,
          action_status TEXT DEFAULT 'pending',
          created_at TEXT DEFAULT (datetime('now')))"""
    )
    c.commit()
    return c


def test_parse_hire_payload_extracts_fields():
    body = _hire_body()
    row = hire_mod.parse_hire_payload(
        event_type="contact.user.created_v3",
        event=body["event"],
        header=body["header"],
    )
    assert row is not None
    assert row["feishu_open_id"] == "ou_newhire"
    assert row["display_name"] == "测试新人"
    assert row["employee_no"] == "G-999"
    assert row["employee_type"] == 1
    assert row["join_time"] == 1730688000
    assert json.loads(row["department_ids_json"]) == ["od_dept_1"]
    assert row["action_status"] == "pending"


def test_record_hire_event_idempotent(tmp_path, monkeypatch):
    from app import db

    con = _sqlite_con(tmp_path / "hire.db")

    def _insert_id(c, sql, params=()):
        cur = c.execute(sql, params)
        return int(cur.lastrowid)

    monkeypatch.setattr(db, "insert_id", _insert_id)
    body = _hire_body(event_id="evt_dup")
    parsed = hire_mod.parse_hire_payload(
        event_type="contact.user.created_v3",
        event=body["event"],
        header=body["header"],
    )
    id1, ins1 = hire_mod.record_hire_event(con, parsed)
    id2, ins2 = hire_mod.record_hire_event(con, parsed)
    assert ins1 is True and id1
    assert ins2 is False and id2 == id1
    n = con.execute("SELECT COUNT(*) AS n FROM feishu_hire_log").fetchone()["n"]
    assert int(n) == 1
    con.close()


def test_handle_feishu_event_records_hire(tmp_path, monkeypatch):
    from app import db

    db_path = tmp_path / "hire2.db"

    def _connect():
        return _sqlite_con(db_path)

    def _insert_id(c, sql, params=()):
        cur = c.execute(sql, params)
        return int(cur.lastrowid)

    monkeypatch.setattr(db, "connect", _connect)
    monkeypatch.setattr(db, "insert_id", _insert_id)
    monkeypatch.setattr(hire_mod, "bump_org_directory_async", lambda: None)

    body = _hire_body(event_id="evt_bot_1", open_id="ou_bot_hire", name="入职甲")
    out = feishu_bot.handle_feishu_event(None, body)
    assert out.get("ok") is True
    assert out.get("mode") == "hire_listen"
    assert out.get("inserted") is True
    assert out.get("display_name") == "入职甲"
    assert out.get("action_status") == "pending"

    out2 = feishu_bot.handle_feishu_event(None, body)
    assert out2.get("inserted") is False
    assert out2.get("hire_log_id") == out.get("hire_log_id")


def test_user_update_still_skipped(monkeypatch):
    """非入职的通讯录更新仍跳过，不当成提问。"""
    monkeypatch.setattr(feishu_bot, "_spawn_message_job", lambda payload: None)
    body = {
        "type": "event_callback",
        "event": {
            "type": "user_update",
            "open_id": "ou_u",
            "employee_id": "e1",
        },
    }
    out = feishu_bot.handle_feishu_event(None, body)
    assert out.get("skipped") is True
    assert str(out.get("reason") or "").startswith("non_message_event_callback")
