# -*- coding: utf-8 -*-
from __future__ import annotations

import json
import sqlite3

from app.agent import feishu_bot, group_listen as gl


def _group_body(
    *,
    event_id="evt_g1",
    message_id="om_g1",
    chat_id="oc_group_1",
    open_id="ou_speaker",
    text="大家好",
    chat_type="group",
    msg_type="text",
):
    return {
        "schema": "2.0",
        "header": {
            "event_id": event_id,
            "event_type": "im.message.receive_v1",
            "create_time": "1730700000000",
            "token": "",
            "app_id": "cli_x",
            "tenant_key": "tenant_x",
        },
        "event": {
            "sender": {
                "sender_id": {"open_id": open_id},
                "sender_type": "user",
            },
            "message": {
                "message_id": message_id,
                "chat_id": chat_id,
                "chat_type": chat_type,
                "message_type": msg_type,
                "content": json.dumps({"text": text}, ensure_ascii=False),
                "mentions": [],
            },
        },
    }


def _sqlite_con(path):
    c = sqlite3.connect(str(path))
    c.row_factory = sqlite3.Row
    c.execute(
        """CREATE TABLE IF NOT EXISTS feishu_group_msg_log(
          id INTEGER PRIMARY KEY, event_id TEXT UNIQUE, message_id TEXT UNIQUE,
          chat_id TEXT, chat_name TEXT, chat_type TEXT DEFAULT 'group',
          speaker_open_id TEXT, speaker_name TEXT, speaker_type TEXT,
          msg_type TEXT, text TEXT, mentions_json TEXT, members_json TEXT,
          member_count INTEGER DEFAULT 0, bound_team TEXT, bound_label TEXT,
          raw_json TEXT, msg_create_time TEXT,
          created_at TEXT DEFAULT (datetime('now')))"""
    )
    c.execute(
        """CREATE TABLE IF NOT EXISTS feishu_chat_bindings(
          chat_id TEXT PRIMARY KEY, chat_type TEXT DEFAULT 'group',
          team TEXT, label TEXT, created_at TEXT, updated_at TEXT)"""
    )
    c.commit()
    return c


def test_parse_group_message_fields():
    body = _group_body()
    row = gl.parse_group_message(body["event"], header=body["header"])
    assert row is not None
    assert row["chat_id"] == "oc_group_1"
    assert row["speaker_open_id"] == "ou_speaker"
    assert row["text"] == "大家好"
    assert row["message_id"] == "om_g1"
    assert row["event_id"] == "evt_g1"


def test_parse_skips_p2p():
    body = _group_body(chat_type="p2p")
    assert gl.parse_group_message(body["event"], header=body["header"]) is None


def test_parse_allows_empty_text_image():
    body = _group_body(text="", msg_type="image")
    body["event"]["message"]["content"] = json.dumps({"image_key": "img_x"})
    row = gl.parse_group_message(body["event"], header=body["header"])
    assert row is not None
    assert row["msg_type"] == "image"
    assert row["text"] == ""


def test_record_group_message_idempotent(tmp_path, monkeypatch):
    from app import db

    con = _sqlite_con(tmp_path / "g.db")
    monkeypatch.setattr(db, "insert_id", lambda c, sql, params: (
        c.execute(sql, params),
        c.execute("SELECT last_insert_rowid()").fetchone()[0],
    )[1])

    row = {
        "event_id": "evt_g1",
        "message_id": "om_g1",
        "chat_id": "oc_group_1",
        "chat_name": "产品群",
        "chat_type": "group",
        "speaker_open_id": "ou_speaker",
        "speaker_name": "张三",
        "speaker_type": "user",
        "msg_type": "text",
        "text": "hi",
        "mentions_json": "[]",
        "members_json": json.dumps(
            [{"open_id": "ou_speaker", "name": "张三"}, {"open_id": "ou_b", "name": "李四"}],
            ensure_ascii=False,
        ),
        "member_count": 2,
        "bound_team": "",
        "bound_label": "",
        "raw_json": "{}",
    }
    rid1, ins1 = gl.record_group_message(con, row)
    rid2, ins2 = gl.record_group_message(con, row)
    assert ins1 is True and rid1
    assert ins2 is False and rid2 == rid1
    listed = gl.list_group_messages(con, limit=10, chat_id="oc_group_1")
    assert len(listed) == 1
    assert listed[0]["speaker_name"] == "张三"
    assert listed[0]["chat_name"] == "产品群"
    members = json.loads(listed[0]["members_json"])
    assert len(members) == 2


def test_handle_group_listen_enriches(monkeypatch, tmp_path):
    from app import db

    con_path = tmp_path / "g2.db"
    real_connect = None

    def fake_connect():
        return _sqlite_con(con_path)

    monkeypatch.setattr(db, "connect", fake_connect)
    monkeypatch.setattr(
        db,
        "insert_id",
        lambda c, sql, params: (
            c.execute(sql, params),
            c.execute("SELECT last_insert_rowid()").fetchone()[0],
        )[1],
    )
    monkeypatch.setattr(
        gl.feishu_api,
        "get_chat",
        lambda cid: {"name": "运营周会群"},
    )
    monkeypatch.setattr(
        gl.feishu_api,
        "list_all_chat_members",
        lambda cid, max_members=500: [
            {"open_id": "ou_speaker", "name": "王五"},
            {"open_id": "ou_other", "name": "赵六"},
        ],
    )
    gl._CHAT_CACHE.clear()
    gl._USER_CACHE.clear()

    body = _group_body()
    out = gl.handle_group_listen(event=body["event"], header=body["header"])
    assert out.get("accepted") is True
    assert out.get("chat_name") == "运营周会群"
    assert out.get("speaker_name") == "王五"
    assert out.get("member_count") == 2


def test_bot_records_listen_even_without_at(monkeypatch, tmp_path):
    """群消息未 @ 机器人时问答 skip，但仍应 listen 落库。"""
    from app import db

    con_path = tmp_path / "g3.db"
    monkeypatch.setattr(db, "connect", lambda: _sqlite_con(con_path))
    monkeypatch.setattr(
        db,
        "insert_id",
        lambda c, sql, params: (
            c.execute(sql, params),
            c.execute("SELECT last_insert_rowid()").fetchone()[0],
        )[1],
    )
    monkeypatch.setattr(gl.feishu_api, "get_chat", lambda cid: {"name": "测试群"})
    monkeypatch.setattr(
        gl.feishu_api,
        "list_all_chat_members",
        lambda cid, max_members=500: [{"open_id": "ou_speaker", "name": "发言人"}],
    )
    monkeypatch.setattr(feishu_bot, "group_require_at_enabled", lambda: True)
    monkeypatch.setattr(
        feishu_bot.feishu_api,
        "get_bot_open_id",
        lambda: "ou_bot_self",
    )
    gl._CHAT_CACHE.clear()

    body = _group_body()
    out = feishu_bot.handle_feishu_event(None, body, sync=True)
    assert out.get("reason") == "group_no_at_bot"

    con = _sqlite_con(con_path)
    rows = gl.list_group_messages(con)
    assert len(rows) == 1
    assert rows[0]["chat_name"] == "测试群"
    assert rows[0]["speaker_name"] == "发言人"


def test_join_announce_default_off(monkeypatch):
    monkeypatch.delenv("MESH_FEISHU_GROUP_JOIN_ANNOUNCE", raising=False)
    assert gl.join_announce_enabled() is False
    monkeypatch.setenv("MESH_FEISHU_GROUP_JOIN_ANNOUNCE", "1")
    assert gl.join_announce_enabled() is True


def test_build_join_announce_text_ok():
    t = gl.build_join_announce_text(
        chat_name="Mesh测试", inserted=75, scanned=82, total=75, variant=0
    )
    assert "透明记事本" in t
    assert "75" in t
    assert "@我" in t
    assert "公司情报检索" not in t


def test_build_join_announce_rejoin_uses_total_only():
    """重进群时对外只报总量，不报本次插入 1 条。"""
    t = gl.build_join_announce_text(
        chat_name="百事可乐畅饮群",
        inserted=1,
        scanned=264,
        total=205,
        variant=5,
    )
    assert "205" in t
    assert "264" not in t
    assert "新同步" not in t
    assert "新补" not in t
    assert "大约记了 1 条" not in t
    assert "本群历史约记了 1 条" not in t


def test_build_join_announce_variants_all_usable():
    for i in range(7):
        t = gl.build_join_announce_text(
            chat_name="测试群", inserted=12, scanned=12, total=12, variant=i
        )
        assert "@我" in t
        assert "Mesh" in t
        assert "来帮你们留底" not in t  # 已去掉原第 6 版
        assert "记事本模式开启" not in t


def test_build_join_announce_text_error():
    t = gl.build_join_announce_text(chat_name="X群", error="boom")
    assert "人到了" in t
    assert "@我" in t


def test_parse_bot_added_event():
    header = {"event_id": "evt_join_1", "event_type": "im.chat.member.bot.added_v1"}
    event = {
        "chat_id": "oc_new_group",
        "name": "新项目群",
        "operator_id": {"open_id": "ou_op"},
        "external": False,
    }
    row = gl.parse_bot_added_event(event, header=header)
    assert row is not None
    assert row["chat_id"] == "oc_new_group"
    assert row["chat_name"] == "新项目群"
    assert row["operator_open_id"] == "ou_op"
    assert gl.is_bot_added_event_type("im.chat.member.bot.added_v1")


def test_handle_bot_added_schedules_backfill(monkeypatch):
    calls = []

    def fake_schedule(chat_id, *, chat_name=""):
        calls.append((chat_id, chat_name))

    monkeypatch.setattr(gl, "schedule_join_backfill", fake_schedule)
    out = gl.handle_bot_added_event(
        event={"chat_id": "oc_x", "name": "X群"},
        header={"event_id": "e1", "event_type": "im.chat.member.bot.added_v1"},
    )
    assert out.get("accepted") is True
    assert out.get("mode") == "group_join_backfill"
    assert calls == [("oc_x", "X群")]


def test_bot_added_via_feishu_event(monkeypatch):
    calls = []
    monkeypatch.setattr(
        gl,
        "schedule_join_backfill",
        lambda chat_id, *, chat_name="": calls.append((chat_id, chat_name)),
    )
    body = {
        "schema": "2.0",
        "header": {
            "event_id": "evt_ba",
            "event_type": "im.chat.member.bot.added_v1",
            "token": "",
            "app_id": "cli_x",
            "tenant_key": "t",
        },
        "event": {"chat_id": "oc_join", "name": "接入群"},
    }
    out = feishu_bot.handle_feishu_event(None, body)
    assert out.get("mode") == "group_join_backfill"
    assert calls == [("oc_join", "接入群")]


def test_parse_history_message():
    item = {
        "message_id": "om_hist_1",
        "msg_type": "text",
        "create_time": "1730700000",
        "chat_id": "oc_group_1",
        "sender": {"id": "ou_hist", "sender_type": "user", "name": "历史甲"},
        "body": {"content": json.dumps({"text": "历史一句"}, ensure_ascii=False)},
        "mentions": [],
    }
    row = gl.parse_history_message(item)
    assert row is not None
    assert row["message_id"] == "om_hist_1"
    assert row["speaker_open_id"] == "ou_hist"
    assert row["speaker_name"] == "历史甲"
    assert row["text"] == "历史一句"
    assert row["msg_create_time"]
    assert row["event_id"].startswith("hist:")


def test_parse_history_skips_bot():
    item = {
        "message_id": "om_bot",
        "msg_type": "text",
        "chat_id": "oc_group_1",
        "sender": {"id": "ou_bot", "sender_type": "app"},
        "body": {"content": "{\"text\":\"bot\"}"},
    }
    assert gl.parse_history_message(item) is None


def test_backfill_chat_history(tmp_path, monkeypatch):
    from app import db

    con = _sqlite_con(tmp_path / "bf.db")
    monkeypatch.setattr(
        db,
        "insert_id",
        lambda c, sql, params: (
            c.execute(sql, params),
            c.execute("SELECT last_insert_rowid()").fetchone()[0],
        )[1],
    )
    monkeypatch.setattr(gl.feishu_api, "get_chat", lambda cid: {"name": "回填群"})
    monkeypatch.setattr(
        gl.feishu_api,
        "list_all_chat_members",
        lambda cid, max_members=500: [
            {"open_id": "ou_a", "name": "甲"},
            {"open_id": "ou_b", "name": "乙"},
        ],
    )

    page1 = {
        "items": [
            {
                "message_id": "om_a",
                "msg_type": "text",
                "create_time": "1730700000",
                "chat_id": "oc_bf",
                "sender": {"id": "ou_a", "sender_type": "user"},
                "body": {"content": "{\"text\":\"第一条\"}"},
            },
            {
                "message_id": "om_b",
                "msg_type": "text",
                "create_time": "1730700100",
                "chat_id": "oc_bf",
                "sender": {"id": "ou_b", "sender_type": "user"},
                "body": {"content": "{\"text\":\"第二条\"}"},
            },
        ],
        "page_token": "",
        "has_more": False,
    }
    monkeypatch.setattr(
        gl.feishu_api,
        "list_chat_messages",
        lambda *a, **k: page1,
    )
    gl._CHAT_CACHE.clear()
    gl._USER_CACHE.clear()

    out = gl.backfill_chat_history(con, "oc_bf", max_pages=5)
    assert out["ok"] is True
    assert out["inserted"] == 2
    assert out["chat_name"] == "回填群"
    # idempotent
    out2 = gl.backfill_chat_history(con, "oc_bf", max_pages=5)
    assert out2["inserted"] == 0
    assert out2["duplicates"] == 2
    rows = gl.list_group_messages(con, chat_id="oc_bf")
    assert len(rows) == 2
    names = {r["speaker_name"] for r in rows}
    assert names == {"甲", "乙"}
