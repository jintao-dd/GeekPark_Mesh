"""预设生效优先级 + 测试推送硬闸。"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from app import db, presets, push_service


@pytest.fixture()
def push_db(tmp_path, monkeypatch):
    path = str(tmp_path / "push.db")
    monkeypatch.setenv("MESH_DB", path)
    monkeypatch.delenv("MESH_DB_URL", raising=False)
    import app.db_conn as db_conn

    db_conn.DB_PATH = path
    db_conn.MESH_DB_URL = ""
    db.DB_PATH = path
    db.init_db(seed=False)
    con = db.connect()
    db.migrate(con)
    yield con
    con.close()


def _user(con, *, display, team, open_id="", role="viewer"):
    return db.insert_id(
        con,
        """INSERT INTO users(username, display, role, team, pw_hash, feishu_open_id)
           VALUES (?,?,?,?,?,?)""",
        (display, display, role, team, "x", open_id or None),
    )


def test_resolve_personal_overrides_team_and_company(push_db):
    con = push_db
    uid = _user(con, display="甲", team="编辑部")
    presets.create_preset(
        con, title="公司", question_template="公司题", scope="company", created_by=1
    )
    presets.create_preset(
        con, title="部门", question_template="部门题", scope="team",
        target_team="编辑部", created_by=1,
    )
    presets.create_preset(
        con, title="个人", question_template="个人题", scope="user",
        user_id=uid, created_by=1,
    )
    con.commit()
    rows, src = presets.resolve_effective_presets(con, {"id": uid, "team": "编辑部"})
    assert src == "user"
    assert len(rows) == 1
    assert rows[0]["title"] == "个人"


def test_resolve_team_when_no_personal(push_db):
    con = push_db
    uid = _user(con, display="乙", team="商业化团队")
    presets.create_preset(
        con, title="公司", question_template="公司题", scope="company", created_by=1
    )
    presets.create_preset(
        con, title="部门", question_template="部门题", scope="team",
        target_team="商业化团队", created_by=1,
    )
    con.commit()
    rows, src = presets.resolve_effective_presets(con, {"id": uid, "team": "商业化团队"})
    assert src == "team"
    assert [r["title"] for r in rows] == ["部门"]


def test_resolve_company_default(push_db):
    con = push_db
    uid = _user(con, display="丙", team="投资团队")
    presets.create_preset(
        con, title="公司", question_template="公司题", scope="company", created_by=1
    )
    con.commit()
    rows, src = presets.resolve_effective_presets(con, {"id": uid, "team": "投资团队"})
    assert src == "company"
    assert rows[0]["title"] == "公司"


def test_resolve_none(push_db):
    con = push_db
    uid = _user(con, display="丁", team="社群")
    rows, src = presets.resolve_effective_presets(con, {"id": uid, "team": "社群"})
    assert src == "none"
    assert rows == []


def test_disabled_personal_falls_through(push_db):
    con = push_db
    uid = _user(con, display="戊", team="编辑部")
    pid = presets.create_preset(
        con, title="个人", question_template="个人题", scope="user",
        user_id=uid, created_by=1, enabled=0,
    )
    presets.create_preset(
        con, title="部门", question_template="部门题", scope="team",
        target_team="编辑部", created_by=1,
    )
    con.commit()
    assert pid > 0
    rows, src = presets.resolve_effective_presets(con, {"id": uid, "team": "编辑部"})
    assert src == "team"
    assert rows[0]["title"] == "部门"


def test_test_push_hard_gates_recipient(push_db, monkeypatch):
    con = push_db
    uid = _user(
        con,
        display=presets.PUSH_TEST_DISPLAY,
        team="编辑部",
        open_id=presets.PUSH_TEST_OPEN_ID,
        role="owner",
    )
    presets.create_preset(
        con, title="测", question_template="你好 {user}", scope="user",
        user_id=uid, created_by=uid,
    )
    con.commit()

    captured = {}

    def fake_send(*, receive_id, receive_id_type, msg_type, content):
        captured["receive_id"] = receive_id
        captured["receive_id_type"] = receive_id_type
        captured["msg_type"] = msg_type
        captured["content"] = content
        return {"message_id": "om_test_1"}

    # 即使外部想塞别人，send_test_push 也不接受收件人参数
    out = push_service.send_test_push(
        con,
        operator_user_id=uid,
        content_kind="custom",
        custom_text="仅测试",
        send_fn=fake_send,
    )
    assert out["ok"] is True
    assert captured["receive_id"] == presets.PUSH_TEST_OPEN_ID
    assert captured["receive_id_type"] == "open_id"
    assert out["receive_id"] == presets.PUSH_TEST_OPEN_ID
    logs = push_service.recent_logs(con, 5)
    assert logs
    assert logs[0]["mode"] == "test"
    assert logs[0]["feishu_open_id"] == presets.PUSH_TEST_OPEN_ID
    assert logs[0]["ok"] == 1


def test_test_push_refuses_without_recipient(push_db):
    con = push_db
    # 库里没有杜锦涛
    out = push_service.send_test_push(
        con,
        content_kind="custom",
        custom_text="x",
        send_fn=lambda **kw: {"message_id": "x"},
    )
    assert out["ok"] is False
    assert "找不到测试收件人" in (out.get("error") or "")


def test_lookup_rejects_name_with_wrong_openid(push_db):
    con = push_db
    _user(
        con,
        display=presets.PUSH_TEST_DISPLAY,
        team="编辑部",
        open_id="ou_someone_else",
    )
    con.commit()
    assert presets.lookup_test_recipient(con) is None


def test_render_expands_our_department_to_user_team():
    q = presets.render_question(
        {
            "question_template": (
                "除了我们部门之外，其它团队有哪些与“设计”相关的信息？\r\n"
                "本团队最近做了什么？"
            )
        },
        {"team": "品牌创意团队", "display": "杜锦涛"},
    )
    # 保留指代 + 标注队名，供模型与 workers scope 正则共用
    assert "我们部门（品牌创意团队）" in q
    assert "本团队（品牌创意团队）" in q
    assert "\r" not in q
    from app.agent.supervisor import workers as w

    assert w._ask_person_scope(q.split("\n")[0], has_resolved=False) == "default"
    assert w._ask_person_scope(q.split("\n")[1], has_resolved=False) == "team"


def test_ask_person_scope_excludes_except_our_team():
    from app.agent.supervisor import workers as w

    assert w._ask_person_scope("我们部门最近有什么进展", has_resolved=False) == "team"
    assert (
        w._ask_person_scope(
            "除了我们部门之外，其它团队与设计相关的信息？",
            has_resolved=False,
        )
        == "default"
    )


def test_push_channel_shares_open_id_dm_anchor():
    """push 与 feishu_dm/harness 同属 open_id 身份锚点，但 session 仍隔离。"""
    from app.agent.models import OPEN_ID_DM_CHANNELS
    from app.agent.session_state import session_key_of
    from app.ask_scope import AskScope

    assert "push" in OPEN_ID_DM_CHANNELS
    oid = "ou_test_parity"
    dm = session_key_of(channel="feishu_dm", feishu_open_id=oid, session_id="s1")
    push = session_key_of(channel="push", feishu_open_id=oid, session_id="push-1")
    harness = session_key_of(channel="harness", feishu_open_id=oid, session_id="h1")
    assert dm == f"dm:{oid}"
    assert push.startswith(f"dm:{oid}")
    assert harness.startswith(f"dm:{oid}")
    # 推送不得吞真实私聊会话
    assert push != dm
    assert ":spush-1" in push or push.endswith(":spush-1")

    sk_push = AskScope(
        channel="push", feishu_open_id=oid, user_id=5, web_session_id="push-1"
    ).scope_key
    sk_dm = AskScope(channel="feishu_dm", feishu_open_id=oid, user_id=5).scope_key
    assert sk_push.startswith(f"feishu:dm:{oid}")
    assert sk_dm == f"feishu:dm:{oid}"
    assert sk_push != sk_dm


def test_push_body_keeps_full_answer(push_db, monkeypatch):
    """推送卡片层不得再被旧 6k/12k 砍掉（对齐 CARD_BODY_MAX_PUSH）。"""
    con = push_db
    uid = _user(
        con,
        display=presets.PUSH_TEST_DISPLAY,
        team="品牌创意团队",
        open_id=presets.PUSH_TEST_OPEN_ID,
    )
    long_ans = "甲" * 2500
    pid = presets.create_preset(
        con, title="长答", question_template="问一下", scope="user",
        user_id=uid, created_by=uid,
    )
    con.commit()
    pd = dict(con.execute("SELECT * FROM user_ask_presets WHERE id=?", (pid,)).fetchone())
    user = dict(con.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone())

    monkeypatch.setattr(
        "app.presets.answer_preset",
        lambda *a, **k: ("问一下", long_ans),
    )
    body, ids, err, _meta = push_service._build_body_from_presets(con, user, [pd])
    assert err == ""
    assert ids == [pid]
    assert long_ans in body
    assert "已截断" not in body
    from app.agent import feishu_cards

    card = feishu_cards.answer_card(display_text=body, title="Mesh 推送", query="")
    content = card["elements"][0]["text"]["content"]
    assert long_ans in content
    assert "已截断" not in content or len(body) <= feishu_cards.CARD_BODY_MAX_PUSH


def test_answer_preset_uses_agent_harness(push_db, monkeypatch):
    """推送答题必须走飞书同款 harness，而不是旧 Ask llm.answer_question。"""
    con = push_db
    uid = _user(
        con,
        display=presets.PUSH_TEST_DISPLAY,
        team="编辑部",
        open_id=presets.PUSH_TEST_OPEN_ID,
    )
    pid = presets.create_preset(
        con, title="测", question_template="你好 {user}", scope="user",
        user_id=uid, created_by=uid,
    )
    con.commit()
    pd = dict(con.execute("SELECT * FROM user_ask_presets WHERE id=?", (pid,)).fetchone())
    user = dict(con.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone())

    captured = {}

    def fake_harness(c, payload):
        captured["payload"] = payload
        return {"text": "agent答", "display_text": "agent答·展示"}

    monkeypatch.setattr("app.agent.harness.run_harness", fake_harness)
    q, ans = presets.answer_preset(con, pd, user)
    assert "你好" in q and presets.PUSH_TEST_DISPLAY in q
    assert ans == "agent答·展示"
    assert captured["payload"]["channel"] == "push"
    assert captured["payload"]["feishu_open_id"] == presets.PUSH_TEST_OPEN_ID
    assert captured["payload"]["mesh_user_id"] == uid
    # 不得把收件人主队塞成 explicit_team，否则「除了本队之外」会被收成只查本队
    assert not (captured["payload"].get("team") or "").strip()
    assert not (captured["payload"].get("explicit_team") or "").strip()


def test_schedule_generate_off_by_default(push_db, monkeypatch):
    con = push_db
    uid = _user(con, display="定时甲", team="编辑部", open_id="ou_sched_a")
    presets.create_preset(
        con,
        title="日推",
        question_template="你好",
        scope="user",
        user_id=uid,
        created_by=uid,
        schedule="daily",
        schedule_time="00:00",
    )
    con.commit()
    monkeypatch.delenv("MESH_PUSH_SCHEDULE_GENERATE", raising=False)
    called = {"n": 0}

    def boom(*a, **k):
        called["n"] += 1
        return ("q", "a")

    monkeypatch.setattr(presets, "answer_preset", boom)
    assert presets.run_due_pushes(con) == 0
    assert called["n"] == 0


def test_formal_preview_and_send_team(push_db, monkeypatch):
    con = push_db
    monkeypatch.setenv("MESH_PUSH_FORMAL_ENABLED", "1")
    uid = _user(
        con, display="编辑甲", team="编辑部", open_id="ou_editor_a", role="editor"
    )
    _user(con, display="无OID", team="编辑部", open_id="", role="viewer")
    presets.create_preset(
        con,
        title="部门题",
        question_template="部门近况",
        scope="team",
        target_team="编辑部",
        created_by=uid,
    )
    con.commit()
    monkeypatch.setattr(
        "app.presets.answer_preset",
        lambda *a, **k: ("部门近况", "答：OK"),
    )
    prev = push_service.preview_formal_push(
        con,
        audience={"kind": "team", "team": "编辑部"},
        content_kind="effective_presets",
    )
    assert prev["ok"] is True
    assert prev["n_users"] >= 2
    assert prev["n_with_open_id"] >= 1
    assert prev["confirm_token"]

    sent_ids = []

    def fake_send(*, receive_id, receive_id_type, msg_type, content):
        sent_ids.append(receive_id)
        return {"message_id": "om_" + receive_id[-4:]}

    # 篡改受众应被拒，且不消费 token
    bad = push_service.send_formal_push(
        con,
        audience={"kind": "team", "team": "社群"},
        confirm_token=prev["confirm_token"],
        content_kind="effective_presets",
        send_fn=fake_send,
    )
    assert bad["ok"] is False
    assert "不一致" in (bad.get("error") or "")

    out = push_service.send_formal_push(
        con,
        operator_user_id=uid,
        audience={"kind": "team", "team": "编辑部"},
        confirm_token=prev["confirm_token"],
        content_kind="effective_presets",
        send_fn=fake_send,
    )
    assert out["ok"] is True
    assert out["n_sent"] >= 1
    assert "ou_editor_a" in sent_ids
    logs = push_service.recent_logs(con, 10)
    assert any(r.get("mode") == "formal" and r.get("ok") == 1 for r in logs)


def test_formal_requires_company_ack(push_db, monkeypatch):
    con = push_db
    monkeypatch.setenv("MESH_PUSH_FORMAL_ENABLED", "1")
    _user(con, display="全员甲", team="编辑部", open_id="ou_co_a")
    con.commit()

    def fake_dir(*, force=False):
        return [], [
            {"name": "全员甲", "open_id": "ou_co_a", "department_ids": []},
            {"name": "仅通讯录乙", "open_id": "ou_dir_only", "department_ids": []},
        ]

    monkeypatch.setattr(
        "app.agent.feishu_hands.org_directory.load_directory", fake_dir
    )
    prev = push_service.preview_formal_push(
        con, audience={"kind": "company"}, content_kind="custom"
    )
    assert prev["ok"] is True
    assert prev["audience_source"] == "feishu_directory"
    assert prev["n_users"] == 2
    assert prev["n_matched_mesh"] == 1
    assert prev["n_directory_only"] == 1
    out = push_service.send_formal_push(
        con,
        audience={"kind": "company"},
        confirm_token=prev["confirm_token"],
        content_kind="custom",
        custom_text="广播",
        company_ack=False,
        send_fn=lambda **kw: {"message_id": "x"},
    )
    assert out["ok"] is False
    assert "company_ack" in (out.get("error") or "")


def test_company_overlays_empty_mesh_team_from_directory(push_db, monkeypatch):
    """Mesh 已绑 open_id 但 team 空：公司受众应用通讯录部门映射补 team。"""
    con = push_db
    _user(con, display="山山", team="", open_id="ou_empty_team")
    con.commit()

    def fake_dir(*, force=False):
        return [
            {
                "open_department_id": "od_edit",
                "name": "编辑部",
                "parent_department_id": "0",
            }
        ], [
            {
                "name": "山山",
                "open_id": "ou_empty_team",
                "department_ids": ["od_edit"],
            }
        ]

    monkeypatch.setattr(
        "app.agent.feishu_hands.org_directory.load_directory", fake_dir
    )
    monkeypatch.setattr(
        "app.agent.dept_team_map.map_department_ids",
        lambda ids, parent_lookup=None: (["编辑部"] if ids else []),
    )
    users, meta = push_service._resolve_company_from_directory(con)
    assert len(users) == 1
    assert users[0]["team"] == "编辑部"
    assert meta.get("n_team_overlay") == 1


def test_company_push_uses_directory_and_brief_intro(push_db, monkeypatch):
    con = push_db
    monkeypatch.setenv("MESH_PUSH_FORMAL_ENABLED", "1")
    _user(con, display="甲", team="编辑部", open_id="ou_co_a")
    presets.create_preset(
        con,
        title="公司题",
        question_template="公司近况",
        scope="company",
        created_by=1,
    )
    con.commit()

    def fake_dir(*, force=False):
        return [], [
            {"name": "甲", "open_id": "ou_co_a", "department_ids": []},
            {"name": "乙", "open_id": "ou_dir_b", "department_ids": []},
        ]

    monkeypatch.setattr(
        "app.agent.feishu_hands.org_directory.load_directory", fake_dir
    )
    monkeypatch.setattr(
        "app.presets.answer_preset",
        lambda *a, **k: ("公司近况", "答：本周进展"),
    )
    prev = push_service.preview_formal_push(
        con, audience={"kind": "company"}, content_kind="effective_presets"
    )
    assert prev["ok"] is True
    assert prev["n_with_open_id"] == 2

    bodies = []

    def fake_send(*, receive_id, receive_id_type, msg_type, content):
        bodies.append((receive_id, content))
        return {"message_id": "om_" + receive_id[-4:]}

    out = push_service.send_formal_push(
        con,
        audience={"kind": "company"},
        confirm_token=prev["confirm_token"],
        content_kind="effective_presets",
        company_ack=True,
        send_fn=fake_send,
    )
    assert out["ok"] is True
    assert out["n_sent"] == 2
    assert {r for r, _ in bodies} == {"ou_co_a", "ou_dir_b"}
    for rid, card in bodies:
        title = card.get("header", {}).get("title", {}).get("content") or ""
        # answer_card 结构：elements[0].text.content
        text = card["elements"][0]["text"]["content"]
        assert "Mesh 小纸条" in title or "Mesh 小纸条" in str(card)
        assert "塞你张小纸条" in text
        assert "生效来源" not in text
        assert "Mesh 预设推送" not in text
        assert "GeekPark Mesh" in text
        assert f"[GeekPark Mesh]({push_service.PUSH_HOME_URL})" in text
        if rid == "ou_co_a":
            assert "Hi，甲，塞你张小纸条——" in text
        if rid == "ou_dir_b":
            assert "Hi，乙，塞你张小纸条——" in text


def test_brief_intro_helper(monkeypatch):
    # 钉死 seed，避免本机 roster 脏别名（如把杜锦涛映成 DDD）干扰称呼契约
    monkeypatch.setattr(
        push_service,
        "_load_nickname_map",
        lambda: dict(push_service._SEED_NICKNAME_MAP),
    )
    assert push_service.brief_intro("张三") == "Hi，张三，塞你张小纸条——"
    assert push_service.brief_intro("") == "Hi，同事，塞你张小纸条——"
    assert push_service.brief_intro("杜锦涛").startswith("Hi，锦涛，")
    wrapped = push_service.wrap_push_body("李四", "正文一段\n\n——")
    assert wrapped.startswith("Hi，李四，塞你张小纸条——")
    assert "正文一段" in wrapped
    assert "八成跟你脱不开干系" in wrapped
    assert "What's New" in wrapped
    assert "GeekPark Mesh" in wrapped
    assert f"[GeekPark Mesh]({push_service.PUSH_HOME_URL})" in wrapped
    assert "字迹潦草" in wrapped
    assert "信息库每周更新" in wrapped
    i_update = wrapped.index("信息库每周更新")
    assert wrapped.index("字迹潦草") < i_update < wrapped.index("GeekPark Mesh")
    assert wrapped.count("＊") >= 2
    assert "*( 嘘：" not in wrapped
    # 三条分隔线都在；文末 —— 被剥掉，不跟分隔线叠
    assert wrapped.count(push_service.PUSH_SEP) == 3
    # 视觉上是连续连字符，但不是飞书可吃的纯 --- 行
    assert "-" * 25 in wrapped.replace("\u200b", "")
    assert "\n-------------------------\n" not in wrapped
    assert not wrapped.rstrip().endswith("——")
    # 结构：正文后 sep → CTA → 链 → sep → 免责 → by
    i_body = wrapped.index("正文一段")
    i_cta = wrapped.index("What's New")
    i_disclaimer = wrapped.index("字迹潦草")
    seps = [m.start() for m in re.finditer(re.escape(push_service.PUSH_SEP), wrapped)]
    assert len(seps) == 3
    assert seps[0] < i_body < seps[1] < i_cta < seps[2] < i_disclaimer
    monkeypatch.setattr(
        "app.agent.feishu_reply.corpus_as_of_label",
        lambda: "11月25日",
    )
    dated = push_service.wrap_push_body("李四", "正文一段")
    assert "信息库每周更新，最新更新至11月25日。" in dated
    # 列表前缀统一 ▶︎；分隔线不被改写
    bulleted = push_service.wrap_push_body(
        "王五", "- 第一条\n* 第二条\n  - 嵌套\n不是列表 - 中间减号"
    )
    assert "▶︎ 第一条" in bulleted
    assert "▶︎ 第二条" in bulleted
    assert "  ▶︎ 嵌套" in bulleted
    assert "不是列表 - 中间减号" in bulleted
    assert bulleted.count(push_service.PUSH_SEP) == 3



def test_multi_users_audience_push(push_db, monkeypatch):
    con = push_db
    monkeypatch.setenv("MESH_PUSH_FORMAL_ENABLED", "1")
    a = _user(con, display="甲", team="编辑部", open_id="ou_a1")
    b = _user(con, display="乙", team="社群", open_id="ou_b2")
    presets.create_preset(
        con, title="公司", question_template="近况", scope="company", created_by=1
    )
    con.commit()
    monkeypatch.setattr(
        "app.presets.answer_preset",
        lambda *args, **kwargs: ("近况", f"答给{args[2].get('display')}"),
    )
    prev = push_service.preview_formal_push(
        con,
        audience={"kind": "users", "user_ids": [a, b]},
        content_kind="effective_presets",
    )
    assert prev["ok"] is True
    assert prev["n_users"] == 2
    sent = []

    def fake_send(*, receive_id, receive_id_type, msg_type, content):
        text = content["elements"][0]["text"]["content"]
        sent.append((receive_id, text))
        return {"message_id": "om_x"}

    out = push_service.send_formal_push(
        con,
        audience={"kind": "users", "user_ids": [a, b]},
        confirm_token=prev["confirm_token"],
        content_kind="effective_presets",
        send_fn=fake_send,
    )
    assert out["ok"] is True
    assert out["n_sent"] == 2
    assert {r for r, _ in sent} == {"ou_a1", "ou_b2"}
    # 每人单独成文：称呼 + 答案里带各自 display
    by_rid = dict(sent)
    assert "Hi，甲，塞你张小纸条——" in by_rid["ou_a1"]
    assert "答给甲" in by_rid["ou_a1"]
    assert "Hi，乙，塞你张小纸条——" in by_rid["ou_b2"]
    assert "答给乙" in by_rid["ou_b2"]


def test_formal_disabled_returns_error(push_db, monkeypatch):
    con = push_db
    monkeypatch.delenv("MESH_PUSH_FORMAL_ENABLED", raising=False)
    out = push_service.preview_formal_push(
        con, audience={"kind": "team", "team": "编辑部"}
    )
    assert out["ok"] is False
    assert "未开闸" in (out.get("error") or "")


def test_resolve_presets_for_push_title_sibling(push_db):
    """勾选甲的个人预设时，乙靠同标题拿到自己的那条（可停用）。"""
    con = push_db
    a = _user(con, display="甲", team="品牌创意团队", open_id="ou_a")
    b = _user(con, display="乙", team="品牌创意团队", open_id="ou_b")
    pid_a = presets.create_preset(
        con,
        title="硅谷BD预设",
        question_template="海外活动？",
        scope="user",
        user_id=a,
        enabled=0,
    )
    pid_b = presets.create_preset(
        con,
        title="硅谷BD预设",
        question_template="海外活动？",
        scope="user",
        user_id=b,
        enabled=0,
    )
    con.commit()
    rows_a, src_a = presets.resolve_presets_for_push(
        con, {"id": a, "team": "品牌创意团队"}, [pid_a]
    )
    rows_b, src_b = presets.resolve_presets_for_push(
        con, {"id": b, "team": "品牌创意团队"}, [pid_a]  # 只勾甲的 id
    )
    assert src_a == "picked" and [r["id"] for r in rows_a] == [pid_a]
    assert src_b == "picked" and [r["id"] for r in rows_b] == [pid_b]


def test_push_with_explicit_preset_ids(push_db, monkeypatch):
    con = push_db
    monkeypatch.setenv("MESH_PUSH_FORMAL_ENABLED", "1")
    a = _user(con, display="甲", team="编辑部", open_id="ou_a1")
    b = _user(con, display="乙", team="编辑部", open_id="ou_b2")
    pid_a = presets.create_preset(
        con, title="同题", question_template="问A", scope="user", user_id=a, enabled=0
    )
    pid_b = presets.create_preset(
        con, title="同题", question_template="问A", scope="user", user_id=b, enabled=0
    )
    # 启用的另一题不应被用到
    presets.create_preset(
        con, title="其它", question_template="问B", scope="user", user_id=a, enabled=1
    )
    con.commit()
    n_calls = {"n": 0}

    def fake_answer(
        con, preset, user, *, date_all=True, answer_cache=None, force_refresh=False
    ):
        q = presets.render_question(preset, user)
        team = (user.get("team") or "").strip()
        key = (q.strip(), team)
        if answer_cache is not None and not force_refresh and key in answer_cache:
            return q, answer_cache[key]
        n_calls["n"] += 1
        ans = f"答:{preset.get('title')}：本周有可跟进进展"
        if answer_cache is not None:
            answer_cache[key] = ans
        return q, ans

    monkeypatch.setattr("app.presets.answer_preset", fake_answer)
    prev = push_service.preview_formal_push(
        con,
        audience={"kind": "users", "user_ids": [a, b]},
        content_kind="effective_presets",
        preset_ids=[pid_a],
    )
    assert prev["ok"] is True
    assert prev["preset_ids"] == [pid_a]
    sent = []

    def fake_send(*, receive_id, receive_id_type, msg_type, content):
        sent.append((receive_id, content["elements"][0]["text"]["content"]))
        return {"message_id": "om_x"}

    out = push_service.send_formal_push(
        con,
        audience={"kind": "users", "user_ids": [a, b]},
        confirm_token=prev["confirm_token"],
        content_kind="effective_presets",
        preset_ids=[pid_a],
        send_fn=fake_send,
    )
    assert out["ok"] is True
    assert out["n_sent"] == 2
    texts = " ".join(t for _, t in sent)
    assert "答:同题" in texts
    assert "答:其它" not in texts
    by_uid = {d["user_id"]: d for d in out.get("details") or []}
    assert by_uid[a]["preset_ids"] == [pid_a]
    assert by_uid[b]["preset_ids"] == [pid_b]
    # 同题同团队只成文一次
    assert n_calls["n"] == 1


def test_push_identity_line_omits_name():
    from app.agent.models import IdentityResult
    from app.agent.supervisor import plan as planmod

    line = planmod._identity_line(
        IdentityResult(
            status="bound",
            display_hint="张山山",
            primary_team="品牌创意团队",
            feishu_open_id="ou_x",
            channel="push",
        )
    )
    assert "团队=品牌创意团队" in line
    assert "张山山" not in line
    assert "ou_x" not in line


def test_wrap_push_allows_honest_empty_core(push_db):
    """无材料时小纸条可以空：仍包装发出，不编造业务事实。"""
    con = push_db
    # 诚实空答（与 Ask 同线）
    honest = "已上线周报里没有可用的对应记录，这题答不了。"
    out = push_service.wrap_push_body("杜锦涛", honest, con=con)
    assert "塞你张小纸条" in out
    assert "没有可用的对应记录" in out
    assert "CES" not in out and "面壁智能" not in out
    # 完全空正文 → 占位一句，仍发出
    empty = push_service.wrap_push_body("杜锦涛", "", con=con)
    assert "塞你张小纸条" in empty
    assert "暂无和你强相关" in empty
    assert "CES" not in empty


def test_build_body_keeps_honest_empty_not_fabricated(push_db, monkeypatch):
    """推送拼卡保留诚实空答；不得在空材料时塞进虚构进展。"""
    con = push_db
    uid = _user(
        con,
        display=presets.PUSH_TEST_DISPLAY,
        team="品牌创意团队",
        open_id=presets.PUSH_TEST_OPEN_ID,
    )
    pid = presets.create_preset(
        con,
        title="空题",
        question_template="跨部门协作有哪些",
        scope="user",
        user_id=uid,
        created_by=uid,
    )
    con.commit()
    pd = dict(con.execute("SELECT * FROM user_ask_presets WHERE id=?", (pid,)).fetchone())
    user = dict(con.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone())
    monkeypatch.setattr(
        "app.presets.answer_preset",
        lambda *a, **k: ("跨部门协作有哪些", "材料里没有可用记录，无法列出。"),
    )
    body, ids, err, meta = push_service._build_body_from_presets(con, user, [pd])
    assert err == ""
    assert ids == [pid]
    assert "没有可用记录" in body
    assert "IF 大会" not in body
    assert meta.get("degraded_reasons") == []


def test_push_log_keeps_full_body_up_to_send_limit(push_db):
    """后台推送日志应存完整正文（与发出上限对齐），不再砍到 2000。"""
    con = push_db
    body = "前缀" + ("字" * 2500) + "\nby GeekPark Mesh"
    assert len(body) > 2000
    presets.insert_push_log(
        con,
        preset_id=1,
        user_id=1,
        answer_snippet=body,
        ok=1,
        mode="formal",
        receive_display="测截断",
    )
    con.commit()
    row = con.execute(
        "SELECT answer_snippet FROM preset_push_log WHERE receive_display=?",
        ("测截断",),
    ).fetchone()
    snip = row["answer_snippet"] or ""
    assert len(snip) == len(body)
    assert snip.endswith("by GeekPark Mesh")
    assert "前缀" in snip


def test_push_section_quality_gate_rules():
    assert push_service.push_section_quality("▶︎ 本周品牌侧推进了 A 合作")[0] is True
    assert push_service.push_section_quality("材料里没有可用记录，无法列出。")[0] is True
    assert push_service.push_section_quality("（空）") == (False, "empty")
    assert push_service.push_section_quality("生成失败（timeout）")[0] is False
    dump = (
        "- 团队: 编辑部 · 角色/动作: 写稿\n"
        "- 团队: 品牌 · 角色/动作: 设计\n"
        "- 团队: 产品 · 角色/动作: 评审\n"
        "- 团队: 增长 · 角色/动作: 投放\n"
    )
    ok, reason = push_service.push_section_quality(dump)
    assert ok is False
    assert reason == "materials_dump"
    # 今早事故：兜底铅字 + ### 标题行 / 无关书名号
    thin_dump = (
        "按已查到的材料，简要回答如下：\n"
        "- ### 已上线周报\n"
        "- 《OpenAI 一手好牌打得稀烂》\n"
        "- [《Brad (Bodi) Yuan》](https://geek.feishu.cn/docx/x)\n"
    )
    ok2, reason2 = push_service.push_section_quality(thin_dump)
    assert ok2 is False
    assert reason2 == "materials_dump"
    record_dump = (
        "按已上线周报，简要如下：\n"
        "- ### 已上线周报\n"
        "- ##### 记录 5\n"
        "- **记录序号**: 5\n"
        "- **沟通对象**: 郑潜\n"
    )
    ok3, reason3 = push_service.push_section_quality(record_dump)
    assert ok3 is False
    assert reason3 == "materials_dump"
    # 元借口壳（硬筛选答不出且无实质列表）
    meta = (
        "先说结论：按你给的三个硬条件，现有材料里我先给不出确认名单，"
        "卡点在人脉库侧基本不写融资阶段和成立时间。"
    )
    ok4, reason4 = push_service.push_section_quality(meta)
    assert ok4 is False
    assert reason4 == "meta_excuse"
    # 元借口 + 足够实质要点 → 放过
    meta_ok = (
        "硬条件凑不齐，给不出确认名单；能确认的交叉如下：\n"
        "- Genspark：品牌创意在做预热视频，社群推进硬件稿\n"
        "- EigenFlux：采访本周进行\n"
        "- Dream Labs：思琪侧见面谈受访可能性\n"
        + ("补充交叉细节与材料出处说明。" * 50)
    )
    assert len(meta_ok) >= 700
    assert push_service.push_section_quality(meta_ok)[0] is True


def test_build_body_retries_until_pass_or_abort(push_db, monkeypatch):
    """门槛不过就重生成；用尽仍差 → 不发占位稿，返回 quality_gate_failed。"""
    con = push_db
    monkeypatch.setenv("MESH_PUSH_ANSWER_RETRIES", "1")
    uid = _user(
        con,
        display=presets.PUSH_TEST_DISPLAY,
        team="品牌创意团队",
        open_id=presets.PUSH_TEST_OPEN_ID,
    )
    pid = presets.create_preset(
        con,
        title="低质题",
        question_template="本周要点",
        scope="user",
        user_id=uid,
        created_by=uid,
    )
    con.commit()
    pd = dict(con.execute("SELECT * FROM user_ask_presets WHERE id=?", (pid,)).fetchone())
    user = dict(con.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone())
    calls = {"n": 0}

    def flaky_answer(con, preset, user, *, date_all=True, answer_cache=None, force_refresh=False):
        del date_all, force_refresh
        q = presets.render_question(preset, user)
        calls["n"] += 1
        # 两轮都失败 → 中止推送，不发占位
        ans = "生成失败（boom）"
        if answer_cache is not None:
            answer_cache[(q.strip(), (user.get("team") or "").strip())] = ans
        return q, ans

    monkeypatch.setattr("app.presets.answer_preset", flaky_answer)
    cache: dict = {}
    body, ids, err, meta = push_service._build_body_from_presets(
        con, user, [pd], answer_cache=cache
    )
    assert body == ""
    assert ids == [pid]
    assert calls["n"] == 2  # 首轮 + 1 次重试
    assert err.startswith("quality_gate_failed")
    assert meta["quality_fail_reasons"]
    assert "gen_fail" in meta["quality_fail_reasons"][0]
    # 同队第二人吃失败缓存，不再烧 token
    uid2 = _user(con, display="乙", team="品牌创意团队", open_id="ou_fail_cache2")
    user2 = dict(con.execute("SELECT * FROM users WHERE id=?", (uid2,)).fetchone())
    # 个人预设不适用乙；换用同一 pd 仅测缓存键（问句+team）
    body2, _i2, err2, _m2 = push_service._build_body_from_presets(
        con, user2, [pd], answer_cache=cache
    )
    assert body2 == ""
    assert err2.startswith("quality_gate_failed")
    assert calls["n"] == 2


def test_build_body_retry_recovers_good_draft(push_db, monkeypatch):
    """首轮低质、重试合格 → 用好稿，不降级。"""
    con = push_db
    monkeypatch.setenv("MESH_PUSH_ANSWER_RETRIES", "1")
    uid = _user(
        con,
        display="甲",
        team="编辑部",
        open_id="ou_retry_ok",
    )
    pid = presets.create_preset(
        con,
        title="可恢复",
        question_template="本周进展",
        scope="team",
        target_team="编辑部",
        created_by=uid,
    )
    con.commit()
    pd = dict(con.execute("SELECT * FROM user_ask_presets WHERE id=?", (pid,)).fetchone())
    user = dict(con.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone())
    calls = {"n": 0}

    def recover_answer(con, preset, user, *, date_all=True, answer_cache=None, force_refresh=False):
        del date_all
        q = presets.render_question(preset, user)
        team = (user.get("team") or "").strip()
        key = (q.strip(), team)
        if answer_cache is not None and not force_refresh and key in answer_cache:
            return q, answer_cache[key]
        calls["n"] += 1
        ans = "（空）" if calls["n"] == 1 else "▶︎ 编辑部本周推进了选题会"
        if answer_cache is not None:
            answer_cache[key] = ans
        return q, ans

    monkeypatch.setattr("app.presets.answer_preset", recover_answer)
    cache: dict = {}
    body, _ids, err, meta = push_service._build_body_from_presets(
        con, user, [pd], answer_cache=cache
    )
    assert err == ""
    assert calls["n"] == 2
    assert "选题会" in body
    assert meta.get("degraded_reasons") == []
    # 同队第二人直接吃缓存好稿，不再调用
    uid2 = _user(con, display="乙", team="编辑部", open_id="ou_retry_ok2")
    user2 = dict(con.execute("SELECT * FROM users WHERE id=?", (uid2,)).fetchone())
    body2, _i2, err2, meta2 = push_service._build_body_from_presets(
        con, user2, [pd], answer_cache=cache
    )
    assert err2 == ""
    assert calls["n"] == 2
    assert "选题会" in body2
    assert meta2.get("degraded_reasons") == []


def test_guo_ji_ang_push_nick_is_guo_laoshi_not_xiaoguo():
    """郭冀昂小纸条称呼用郭老师，不用已废弃的小郭。"""
    assert push_service.friendly_name("郭冀昂") == "郭老师"
    assert "小郭" not in push_service.brief_intro("郭冀昂")
    assert push_service.brief_intro("郭冀昂").startswith("Hi，郭老师，")


def test_group_push_batches_by_time_gap(push_db):
    con = push_db
    presets.insert_push_log(
        con,
        preset_id=1,
        user_id=1,
        answer_snippet="甲正文",
        ok=1,
        mode="formal",
        receive_display="甲",
        audience_kind="team",
    )
    presets.insert_push_log(
        con,
        preset_id=1,
        user_id=2,
        answer_snippet="乙正文",
        ok=1,
        mode="formal",
        receive_display="乙",
        audience_kind="team",
    )
    # 强制拉开时间，形成第二批
    con.execute(
        "UPDATE preset_push_log SET pushed_at='2020-01-01 00:00:00' WHERE receive_display='甲'"
    )
    con.execute(
        "UPDATE preset_push_log SET pushed_at='2020-01-01 00:00:30' WHERE receive_display='乙'"
    )
    presets.insert_push_log(
        con,
        preset_id=2,
        user_id=3,
        answer_snippet="丙正文",
        ok=0,
        error="x",
        mode="test",
        receive_display="丙",
        audience_kind="user",
    )
    con.execute(
        "UPDATE preset_push_log SET pushed_at='2020-01-01 01:00:00' WHERE receive_display='丙'"
    )
    con.commit()
    rows = push_service.recent_logs(con, 20)
    batches = push_service.group_push_batches(rows, gap_sec=180)
    assert len(batches) == 2
    # newest first
    assert batches[0]["count"] == 1
    assert batches[0]["items"][0]["receive_display"] == "丙"
    assert batches[0]["fail"] == 1
    assert batches[1]["count"] == 2
    assert batches[1]["ok"] == 2
    names = {x["receive_display"] for x in batches[1]["items"]}
    assert names == {"甲", "乙"}


def test_audience_cooldown_blocks_second_formal(monkeypatch):
    monkeypatch.setenv("MESH_PUSH_AUDIENCE_COOLDOWN_S", "600")
    key = push_service._audience_cooldown_key(
        audience={"kind": "team", "teams": ["品牌创意团队"], "user_ids": []},
        content_kind="effective_presets",
        preset_ids=[],
    )
    push_service._mark_audience_sent(key)
    ok, err = push_service._check_audience_cooldown(key)
    assert ok is False
    assert "冷却" in err


def test_recent_formal_dup_detects_same_preset(push_db, monkeypatch):
    con = push_db
    monkeypatch.setenv("MESH_PUSH_USER_DEDUP_S", "1800")
    uid = _user(con, display="去重甲", team="品牌创意团队", open_id="ou_dedup_a")
    presets.insert_push_log(
        con,
        preset_id=13,
        user_id=uid,
        answer_snippet="旧稿",
        ok=1,
        mode="formal",
        receive_display="去重甲",
        preset_ids="13",
    )
    con.commit()
    assert push_service._recent_formal_dup(con, user_id=uid, preset_ids=[13]) is True
    assert push_service._recent_formal_dup(con, user_id=uid, preset_ids=[99]) is False


def test_send_bridges_each_recipient_even_with_answer_cache(push_db, monkeypatch):
    """同题成文缓存命中时，每个收件人发出成功后仍须挂私聊桥。"""
    from app.agent import session_state as sstore

    sstore.reset_for_tests()
    con = push_db
    monkeypatch.setenv("MESH_PUSH_FORMAL_ENABLED", "1")
    ua = _user(con, display="桥甲", team="编辑部", open_id="ou_bridge_a")
    ub = _user(con, display="桥乙", team="编辑部", open_id="ou_bridge_b")
    presets.create_preset(
        con,
        title="公司桥测",
        question_template="最近有哪些值得跟进的关系？",
        scope="company",
        created_by=1,
    )
    con.commit()

    calls = {"n": 0}

    def fake_answer(con, preset, user, **kwargs):
        calls["n"] += 1
        cache = kwargs.get("answer_cache")
        q = "最近有哪些值得跟进的关系？"
        team = (user.get("team") or "").strip()
        key = (q, team)
        if cache is not None and key in cache:
            return q, cache[key]
        ans = "答：样例关系卡"
        if cache is not None:
            cache[key] = ans
        return q, ans

    monkeypatch.setattr("app.presets.answer_preset", fake_answer)

    def fake_send(*, receive_id, receive_id_type, msg_type, content):
        return {"message_id": "om_" + receive_id[-6:]}

    cache = {}
    for uid, oid in ((ua, "ou_bridge_a"), (ub, "ou_bridge_b")):
        row = dict(con.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone())
        out = push_service._send_one_user(
            con,
            user=row,
            content_kind="effective_presets",
            custom_text="",
            operator_user_id=1,
            audience_kind="company",
            send_fn=fake_send,
            mode="formal",
            answer_cache=cache,
            force_repush=True,
        )
        assert out.get("ok") is True
        assert out.get("bridged") is True
        key = sstore.session_key_of(channel="feishu_dm", feishu_open_id=oid)
        st = sstore.load(key)
        assert any(
            t.get("role") == "assistant" and "样例关系卡" in str(t.get("text") or "")
            for t in (st.recent_turns or [])
        ), oid
    # 第二人应走缓存，成文只生成一次
    assert calls["n"] == 1
