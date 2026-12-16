# -*- coding: utf-8 -*-
from __future__ import annotations

import json

from app.agent import group_listen as gl
from app.agent import group_roster as roster
from app.agent import group_threads as threads
from test_group_listen import _sqlite_con


def test_roster_auto_bind_user(tmp_path, monkeypatch):
    con = _sqlite_con(tmp_path / "roster.db")
    con.execute(
        "INSERT INTO users(id, username, display, pw_hash, role, feishu_open_id) "
        "VALUES (9,'bob','Bob','x','editor','ou_bob')"
    )
    con.commit()

    monkeypatch.setattr(
        roster.feishu_api,
        "get_chat",
        lambda cid: {"name": "对齐群"},
    )
    monkeypatch.setattr(
        roster.feishu_api,
        "list_all_chat_members",
        lambda cid, max_members=500: [
            {"open_id": "ou_bob", "name": "鲍勃"},
            {"open_id": "ou_other", "name": "路人"},
        ],
    )
    monkeypatch.setattr(
        roster.feishu_api,
        "get_user",
        lambda oid: {
            "name": "鲍勃正式" if oid == "ou_bob" else "路人正式",
            "union_id": f"un_{oid}",
            "employee_no": "E1" if oid == "ou_bob" else "",
            "department_ids": ["od_1"],
        },
    )

    out = roster.sync_chat_roster(con, "oc_align", enrich_contact=True)
    assert out["ok"] is True
    assert out["members"] == 2
    members = roster.list_chat_roster(con, "oc_align")
    assert len(members) == 2
    bob = next(m for m in members if m["open_id"] == "ou_bob")
    assert bob["user_id"] == 9
    assert bob.get("bound_username") == "bob"
    pm = gl.get_person_map(con, "ou_bob")
    assert pm["display_name"] in ("鲍勃正式", "鲍勃")
    assert pm["user_id"] == 9


def test_thread_window_defaults_one_day(monkeypatch):
    monkeypatch.delenv("MESH_GROUP_THREAD_WINDOW_SEC", raising=False)
    monkeypatch.delenv("MESH_GROUP_THREAD_EXTEND_SEC", raising=False)
    assert threads.thread_window_sec() == 86400
    assert threads.thread_extend_sec() == 259200


def test_context_extends_when_prev_in_thread():
    # 上一轮已是 context，隔 36h 仍可并入（放宽窗 3 天）
    a = {
        "message_id": "om_a",
        "speaker_open_id": "ou_a",
        "speaker_name": "甲",
        "parent_id": "",
        "mentions_json": "[]",
        "msg_create_time": "2026-01-01 10:00:00",
        "thread_id": "om_a",
        "talking_with_json": "[]",
        "talk_infer_method": "context",
    }
    b = {
        "message_id": "om_b",
        "speaker_open_id": "ou_b",
        "speaker_name": "乙",
        "parent_id": "",
        "mentions_json": "[]",
        "msg_create_time": "2026-01-02 22:00:00",  # +36h
    }
    f = threads.infer_one(b, prev=a, parent=None, id_to_msg={"om_a": a})
    assert f["talk_infer_method"] == "context"
    assert f["thread_id"] == "om_a"


def test_roster_user_added_and_removed(tmp_path, monkeypatch):
    con_path = tmp_path / "mem.db"
    from app import db

    monkeypatch.setattr(db, "connect", lambda: _sqlite_con(con_path))
    monkeypatch.setattr(gl.feishu_api, "get_chat", lambda cid: {"name": "变动群"})
    monkeypatch.setattr(
        gl.feishu_api,
        "get_user",
        lambda oid: {"name": "新人甲", "union_id": "un_x"},
    )

    added = gl.handle_user_added_event(
        event={
            "chat_id": "oc_m",
            "users": [{"user_id": {"open_id": "ou_new"}, "name": "新人"}],
        },
        header={"event_id": "ea1", "event_type": "im.chat.member.user.added_v1"},
    )
    assert added.get("accepted") is True
    con = _sqlite_con(con_path)
    rows = roster.list_chat_roster(con, "oc_m")
    assert any(r["open_id"] == "ou_new" for r in rows)

    removed = gl.handle_user_removed_event(
        event={
            "chat_id": "oc_m",
            "users": [{"user_id": {"open_id": "ou_new"}, "name": "新人"}],
        },
        header={"event_id": "er1", "event_type": "im.chat.member.user.deleted_v1"},
    )
    assert removed.get("accepted") is True
    rows2 = roster.list_chat_roster(con, "oc_m")
    assert not any(r["open_id"] == "ou_new" for r in rows2)
    # person_map 仍保留
    assert gl.get_person_map(con, "ou_new") is not None


def test_infer_reply_mention_context():
    # reply
    parent = {
        "message_id": "om_p",
        "speaker_open_id": "ou_a",
        "speaker_name": "甲",
        "thread_id": "om_p",
        "talking_with_json": "[]",
    }
    reply = {
        "message_id": "om_r",
        "speaker_open_id": "ou_b",
        "speaker_name": "乙",
        "parent_id": "om_p",
        "root_id": "om_p",
        "mentions_json": "[]",
        "msg_create_time": "2026-01-01 12:00:10",
    }
    f = threads.infer_one(
        reply,
        prev=None,
        parent=parent,
        id_to_msg={"om_p": parent},
    )
    assert f["talk_infer_method"] == "reply"
    assert f["thread_id"] == "om_p"
    tw = json.loads(f["talking_with_json"])
    assert tw[0]["open_id"] == "ou_a"
    assert tw[0]["via"] == "reply"

    # mention
    msg_m = {
        "message_id": "om_m",
        "speaker_open_id": "ou_a",
        "mentions_json": json.dumps(
            [{"open_id": "ou_c", "name": "丙"}], ensure_ascii=False
        ),
        "parent_id": "",
        "root_id": "",
        "msg_create_time": "2026-01-01 12:00:00",
    }
    f2 = threads.infer_one(msg_m, prev=None, parent=None, id_to_msg={})
    assert f2["talk_infer_method"] == "mention"
    assert json.loads(f2["talking_with_json"])[0]["open_id"] == "ou_c"

    # context A then B within window
    a = {
        "message_id": "om_a",
        "speaker_open_id": "ou_a",
        "speaker_name": "甲",
        "parent_id": "",
        "mentions_json": "[]",
        "msg_create_time": "2026-01-01 12:00:00",
        "thread_id": "om_a",
        "talking_with_json": "[]",
        "talk_infer_method": "none",
    }
    b = {
        "message_id": "om_b",
        "speaker_open_id": "ou_b",
        "speaker_name": "乙",
        "parent_id": "",
        "mentions_json": "[]",
        "msg_create_time": "2026-01-01 12:05:00",
    }
    f3 = threads.infer_one(b, prev=a, parent=None, id_to_msg={"om_a": a}, window_sec=900)
    assert f3["talk_infer_method"] == "context"
    assert f3["thread_id"] == "om_a"
    assert json.loads(f3["talking_with_json"])[0]["open_id"] == "ou_a"


def test_infer_threads_for_chat_persists(tmp_path, monkeypatch):
    from app import db

    con = _sqlite_con(tmp_path / "th.db")
    monkeypatch.setattr(
        db,
        "insert_id",
        lambda c, sql, params: (
            c.execute(sql, params),
            c.execute("SELECT last_insert_rowid()").fetchone()[0],
        )[1],
    )
    rows = [
        {
            "event_id": "e1",
            "message_id": "om_1",
            "chat_id": "oc_t",
            "chat_name": "T",
            "chat_type": "group",
            "speaker_open_id": "ou_a",
            "speaker_name": "甲",
            "speaker_type": "user",
            "msg_type": "text",
            "text": "hello",
            "mentions_json": "[]",
            "members_json": "[]",
            "member_count": 0,
            "bound_team": "",
            "bound_label": "",
            "raw_json": "{}",
            "msg_create_time": "2026-01-01 10:00:00",
            "parent_id": "",
            "root_id": "",
            "media_json": "",
        },
        {
            "event_id": "e2",
            "message_id": "om_2",
            "chat_id": "oc_t",
            "chat_name": "T",
            "chat_type": "group",
            "speaker_open_id": "ou_b",
            "speaker_name": "乙",
            "speaker_type": "user",
            "msg_type": "text",
            "text": "hi back",
            "mentions_json": "[]",
            "members_json": "[]",
            "member_count": 0,
            "bound_team": "",
            "bound_label": "",
            "raw_json": "{}",
            "msg_create_time": "2026-01-01 10:02:00",
            "parent_id": "",
            "root_id": "",
            "media_json": "",
        },
    ]
    for r in rows:
        gl.record_group_message(con, r)

    out = threads.infer_threads_for_chat(con, "oc_t")
    assert out["ok"] is True
    assert out["updated"] == 2
    listed = gl.list_group_messages(con, chat_id="oc_t", limit=10)
    by_mid = {x["message_id"]: x for x in listed}
    assert by_mid["om_2"]["talk_infer_method"] == "context"
    assert by_mid["om_2"]["thread_id"] == by_mid["om_1"]["thread_id"] or by_mid[
        "om_2"
    ]["thread_id"] == "om_1"
    assert any(t.get("open_id") == "ou_a" for t in by_mid["om_2"]["talking_with"])
