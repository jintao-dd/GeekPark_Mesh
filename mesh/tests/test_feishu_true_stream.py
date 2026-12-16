"""方案 B 端到端真流式：单元测试。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def test_answer_stream_callback_bus():
    from app.agent import answer_stream

    got = []
    answer_stream.set_delta_callback(lambda d, acc: got.append((d, acc)))
    # 注册后默认不推（防中间稿抢写）；需 begin_final 才 active
    assert answer_stream.stream_active() is False
    answer_stream.begin_final_stream()
    assert answer_stream.stream_active() is True
    answer_stream.emit_delta("你", "你")
    answer_stream.emit_delta("好", "你好")
    assert got == [("你", "你"), ("好", "你好")]
    answer_stream.end_final_stream()
    assert answer_stream.stream_active() is False
    answer_stream.reset_delta_callback()
    assert answer_stream.stream_active() is False
    # reset 后 emit 不再触发
    answer_stream.emit_delta("x", "x")
    assert len(got) == 2


def test_answer_stream_swallows_callback_errors():
    from app.agent import answer_stream

    def boom(d, acc):
        raise RuntimeError("should not propagate")

    answer_stream.set_delta_callback(boom)
    answer_stream.begin_final_stream()
    # 不抛
    answer_stream.emit_delta("a", "a")
    answer_stream.reset_delta_callback()


def test_answer_stream_gate_blocks_intermediate():
    """未 begin_final 时，即使回调已注册也不推、不走流式。"""
    from app.agent import answer_stream

    got = []
    answer_stream.set_delta_callback(lambda d, acc: got.append(d))
    assert answer_stream.stream_active() is False
    answer_stream.emit_delta("中间稿", "中间稿")
    assert got == []
    answer_stream.begin_final_stream()
    answer_stream.emit_delta("终答", "终答")
    assert got == ["终答"]
    answer_stream.reset_delta_callback()


def test_llm_call_uses_stream_when_active(monkeypatch):
    from app import llm
    from app.agent import answer_stream

    class FakeProvider:
        def stream(self, system, user, max_tokens=4000, *, task="default"):
            for ch in ["Hel", "lo", "!"]:
                yield ch

        def complete_detail(self, system, user, max_tokens=4000, *, task="default"):
            return {"content": "SHOULD_NOT_BE_USED", "usage": {}}

    monkeypatch.setattr(llm, "get_provider", lambda *a, **k: FakeProvider())
    monkeypatch.setattr(llm, "model_for_task", lambda task="default": "fake-model")

    deltas = []
    answer_stream.set_delta_callback(lambda d, acc: deltas.append(d))
    answer_stream.begin_final_stream()
    try:
        out = llm.call("sys", "usr", json_mode=False, task="answer")
    finally:
        answer_stream.reset_delta_callback()

    assert out == "Hello!"
    assert deltas == ["Hel", "lo", "!"]


def test_llm_call_intermediate_answer_not_streamed(monkeypatch):
    """回调已注册但未 begin_final → 中间 ask/answer 走非流式，不推飞书。"""
    from app import llm
    from app.agent import answer_stream

    class FakeProvider:
        def stream(self, system, user, max_tokens=4000, *, task="default"):
            yield "STREAMED"

        def complete_detail(self, system, user, max_tokens=4000, *, task="default"):
            return {"content": "NONSTREAM", "usage": {}}

    monkeypatch.setattr(llm, "get_provider", lambda *a, **k: FakeProvider())
    monkeypatch.setattr(llm, "model_for_task", lambda task="default": "fake-model")

    called = []
    answer_stream.set_delta_callback(lambda d, acc: called.append(d))
    # 故意不 begin_final
    try:
        out = llm.call("sys", "usr", json_mode=False, task="answer")
    finally:
        answer_stream.reset_delta_callback()
    assert out == "NONSTREAM"
    assert called == []


def test_llm_call_non_answer_task_not_streamed(monkeypatch):
    from app import llm
    from app.agent import answer_stream

    class FakeProvider:
        def stream(self, system, user, max_tokens=4000, *, task="default"):
            yield "STREAMED"

        def complete_detail(self, system, user, max_tokens=4000, *, task="default"):
            return {"content": "NONSTREAM", "usage": {}}

    monkeypatch.setattr(llm, "get_provider", lambda *a, **k: FakeProvider())
    monkeypatch.setattr(llm, "model_for_task", lambda task="default": "fake-model")

    called = []
    answer_stream.set_delta_callback(lambda d, acc: called.append(d))
    answer_stream.begin_final_stream()
    try:
        # task=default 不应走流式
        out = llm.call("sys", "usr", json_mode=False, task="default")
    finally:
        answer_stream.reset_delta_callback()
    assert out == "NONSTREAM"
    assert called == []


def test_finalize_cardkit_streamed_swaps_to_interactive(monkeypatch):
    """同卡真流式收尾：关 streaming 后整卡换成可交互终稿（追问+反馈）。"""
    from app.agent import feishu_api, feishu_bot

    events = []
    monkeypatch.setattr(feishu_api, "update_card_settings", lambda **kw: events.append(("settings", kw)))
    monkeypatch.setattr(feishu_api, "update_card_entity", lambda **kw: events.append(("entity", kw)))
    monkeypatch.setattr(feishu_api, "stream_card_text", lambda **kw: events.append(("stream", kw)))

    def _should_not_call(**kw):
        raise AssertionError("interactive entity ok → must NOT fallback-send a new card")

    monkeypatch.setattr(feishu_api, "create_card_entity", _should_not_call)
    monkeypatch.setattr(feishu_api, "send_card_entity", _should_not_call)
    monkeypatch.setattr(feishu_bot.time, "sleep", lambda *_a, **_k: None)

    import threading
    from app.presets import PUSH_TEST_OPEN_ID

    # 生成期已推过相同正文 → finalize 关 streaming + 换可交互终稿，不再重播
    feishu_bot._finalize_cardkit(
        card_id="c1",
        seq=feishu_api.CardSeq(1),
        display_text="最终清洗后的答案。",
        query="随便问",
        card_lock=threading.Lock(),
        payload={"feishu_open_id": PUSH_TEST_OPEN_ID},
        streamed=True,
        streamed_text="最终清洗后的答案。",
        pushed_text="最终清洗后的答案。",
    )
    kinds = [e[0] for e in events]
    assert "settings" in kinds
    assert "entity" in kinds, "streamed finalize must 整卡换成可交互终稿"
    assert "stream" not in kinds, "same text already on card → no replay"
    entity_card = next(e[1]["card"] for e in events if e[0] == "entity")
    tags = [el.get("tag") for el in entity_card["body"]["elements"]]
    assert "form" in tags


def test_finalize_cardkit_streamed_overwrites_when_final_differs(monkeypatch):
    from app.agent import feishu_api, feishu_bot

    events = []
    monkeypatch.setattr(feishu_api, "update_card_settings", lambda **kw: events.append(("settings", kw)))
    monkeypatch.setattr(feishu_api, "update_card_entity", lambda **kw: events.append(("entity", kw)))
    monkeypatch.setattr(feishu_api, "stream_card_text", lambda **kw: events.append(("stream", kw)))
    monkeypatch.setattr(feishu_api, "create_card_entity", lambda **kw: (_ for _ in ()).throw(AssertionError("no new card")))
    monkeypatch.setattr(feishu_api, "send_card_entity", lambda **kw: (_ for _ in ()).throw(AssertionError("no new card")))
    monkeypatch.setattr(feishu_bot.time, "sleep", lambda *_a, **_k: None)

    import threading
    body = "依据不足，暂不能确认。"
    feishu_bot._finalize_cardkit(
        card_id="c1",
        seq=feishu_api.CardSeq(1),
        display_text=body,
        query="X 量产了吗",
        card_lock=threading.Lock(),
        streamed=True,
        streamed_text="X 已经量产了。",
        pushed_text="X 已经量产了。",
    )
    stream_events = [e for e in events if e[0] == "stream"]
    assert stream_events, "final differs → must push overwrite"
    assert stream_events[0][1]["content"] == body


def test_finalize_pushes_when_never_opened_short_answer(monkeypatch):
    """短答从未开播：pushed_text 空但 final_acc 有全文 → 必须补推，否则卡死在思考文案。"""
    from app.agent import feishu_api, feishu_bot
    import threading

    events = []
    monkeypatch.setattr(feishu_api, "update_card_settings", lambda **kw: events.append(("settings", kw)))
    monkeypatch.setattr(feishu_api, "update_card_entity", lambda **kw: events.append(("entity", kw)))
    monkeypatch.setattr(feishu_api, "stream_card_text", lambda **kw: events.append(("stream", kw)))
    monkeypatch.setattr(feishu_bot.time, "sleep", lambda *_a, **_k: None)

    body = "可以，我在。"
    feishu_bot._finalize_cardkit(
        card_id="c1",
        seq=feishu_api.CardSeq(1),
        display_text=body,
        query="可以了？？？",
        card_lock=threading.Lock(),
        streamed=True,
        streamed_text=body,  # 内存里有全文
        pushed_text="",      # 飞书上从未推过
    )
    stream_events = [e for e in events if e[0] == "stream"]
    assert stream_events, "never opened → must push full body"
    assert stream_events[0][1]["content"] == body


def test_finalize_pushes_when_last_chunk_truncated(monkeypatch):
    """末段未推：final_acc==body 但 pushed 更短 → 必须补推，否则用户看到截断。"""
    from app.agent import feishu_api, feishu_bot
    import threading

    events = []
    monkeypatch.setattr(feishu_api, "update_card_settings", lambda **kw: events.append(("settings", kw)))
    monkeypatch.setattr(feishu_api, "stream_card_text", lambda **kw: events.append(("stream", kw)))
    monkeypatch.setattr(feishu_bot.time, "sleep", lambda *_a, **_k: None)

    body = "完整答案一共有很多字，最后一段容易丢。后面还有更多内容不会被提前截断才对。"
    feishu_bot._finalize_cardkit(
        card_id="c1",
        seq=feishu_api.CardSeq(1),
        display_text=body,
        query="问",
        card_lock=threading.Lock(),
        streamed=True,
        streamed_text=body,
        pushed_text=body[:12],
    )
    stream_events = [e for e in events if e[0] == "stream"]
    assert stream_events and stream_events[0][1]["content"] == body


def test_true_stream_flag(monkeypatch):
    from app.agent import feishu_bot

    monkeypatch.setenv("FEISHU_TRUE_STREAM", "1")
    assert feishu_bot._true_stream_enabled() is True
    monkeypatch.setenv("FEISHU_TRUE_STREAM", "0")
    assert feishu_bot._true_stream_enabled() is False
    monkeypatch.delenv("FEISHU_TRUE_STREAM", raising=False)
    # 默认关生成期真流式：终稿另发答案卡
    assert feishu_bot._true_stream_enabled() is False


def test_finalize_sends_interactive_answer_card(monkeypatch):
    """默认路径：关思考卡 streaming → 新发可交互终稿（创建带追问/反馈，不再流式后替换）。"""
    from app.agent import feishu_api, feishu_bot
    import threading

    events = []
    created = []
    monkeypatch.setattr(
        feishu_api, "update_card_settings", lambda **kw: events.append(("settings", kw))
    )
    monkeypatch.setattr(
        feishu_api, "stream_card_text", lambda **kw: events.append(("stream", kw))
    )
    monkeypatch.setattr(
        feishu_api,
        "create_card_entity",
        lambda card: created.append(card) or "new-card",
    )
    monkeypatch.setattr(
        feishu_api,
        "send_card_entity",
        lambda **kw: events.append(("send", kw)) or {"message_id": "om_new"},
    )
    monkeypatch.setattr(feishu_bot.time, "sleep", lambda *_a, **_k: None)

    from app.presets import PUSH_TEST_OPEN_ID

    body = "这是终稿答案，足够长以便给出续问。"
    feishu_bot._finalize_cardkit(
        card_id="think-card",
        seq=feishu_api.CardSeq(1),
        display_text=body,
        query="随便问",
        card_lock=threading.Lock(),
        payload={"chat_id": "oc_x", "feishu_open_id": PUSH_TEST_OPEN_ID},
        streamed=False,
    )
    kinds = [e[0] for e in events]
    assert "send" in kinds
    assert "stream" not in kinds, "interactive 终稿不再走 stream 替换"
    assert created, "must create interactive answer entity"
    tags = [el.get("tag") for el in created[0]["body"]["elements"]]
    assert "form" in tags
    assert created[0]["config"]["streaming_mode"] is False

    # 非灰度用户：终稿只有正文
    created.clear()
    events.clear()
    feishu_bot._finalize_cardkit(
        card_id="think-card-2",
        seq=feishu_api.CardSeq(1),
        display_text=body,
        query="随便问",
        card_lock=threading.Lock(),
        payload={"chat_id": "oc_y", "feishu_open_id": "ou_not_allowlisted"},
        streamed=False,
    )
    assert created
    tags2 = [el.get("tag") for el in created[0]["body"]["elements"]]
    assert "form" not in tags2


def test_reset_cmd_detection():
    from app.agent import feishu_bot

    assert feishu_bot._is_reset_conversation_cmd("新对话")
    assert feishu_bot._is_reset_conversation_cmd(" 重新开始 ")
    assert not feishu_bot._is_reset_conversation_cmd("新对话里有什么")


def test_answer_stream_concurrent_jobs_do_not_cross_write():
    """并发 job：B 覆盖回调后，A 不得再流式写卡（否则写进 B 的卡片）。"""
    import threading

    from app.agent import answer_stream as A

    got_b: list[str] = []
    A.reset_delta_callback()

    tok_a = A.set_delta_callback(lambda d, acc: (_ for _ in ()).throw(AssertionError("A must not stream")), key="jobA")
    tok_b = A.set_delta_callback(lambda d, acc: got_b.append(d), key="jobB")

    # A 线程开闸：应被拒绝（回调已归 B）
    def _thread_a():
        A.set_current_key("jobA")
        assert A.begin_final_stream() is False
        A.emit_delta("A", "A")

    t = threading.Thread(target=_thread_a)
    t.start()
    t.join()

    # B 线程开闸：允许
    A.set_current_key("jobB")
    assert A.begin_final_stream() is True
    A.emit_delta("B", "B")
    assert got_b == ["B"]

    # A 收尾时用旧 token 注销，不得误清 B 的回调
    A.reset_delta_callback(tok_a)
    assert A.stream_active() is True
    A.emit_delta("B2", "B2")
    assert got_b == ["B", "B2"]

    A.reset_delta_callback(tok_b)
    assert A.stream_active() is False


def test_unwrap_feishu_body_always_decrypts(monkeypatch):
    """带 encrypt 就必须解密，不能在包里塞 event 键绕过。"""
    from app.agent import feishu_bot

    monkeypatch.setattr(feishu_bot, "decrypt_feishu_encrypt", lambda s: '{"header": {"event_type": "x"}}')
    out = feishu_bot.unwrap_feishu_body({"encrypt": "abc", "event": {"forged": True}})
    assert "event" not in out
    assert out["header"]["event_type"] == "x"


def test_verify_feishu_signature_ok_and_replay(monkeypatch):
    import hashlib
    import time as _t

    from app.agent import feishu_bot

    monkeypatch.setenv("FEISHU_ENCRYPT_KEY", "testkey")
    feishu_bot._DEDUP.clear()
    ts = str(int(_t.time()))
    nonce = "n1"
    body = b'{"a":1}'
    sig = hashlib.sha256((ts + nonce + "testkey").encode() + body).hexdigest()
    headers = {"X-Lark-Signature": sig, "X-Lark-Request-Timestamp": ts, "X-Lark-Request-Nonce": nonce}
    ok, reason = feishu_bot.verify_feishu_signature(headers, body)
    assert ok and reason == "ok_sha256"
    # 重放同一 nonce 必须拒绝
    ok2, reason2 = feishu_bot.verify_feishu_signature(headers, body)
    assert ok2 is False and reason2 == "replayed_nonce"


def test_verify_feishu_signature_bad(monkeypatch):
    import time as _t

    from app.agent import feishu_bot

    monkeypatch.setenv("FEISHU_ENCRYPT_KEY", "testkey")
    ts = str(int(_t.time()))
    headers = {"X-Lark-Signature": "deadbeef", "X-Lark-Request-Timestamp": ts, "X-Lark-Request-Nonce": "n9"}
    ok, reason = feishu_bot.verify_feishu_signature(headers, b"{}")
    assert ok is False and reason == "bad_signature"


def test_verify_feishu_signature_card_v1_sha1(monkeypatch):
    """旧版卡片回调：Verification Token + SHA1（不是 Encrypt Key + SHA256）。"""
    import hashlib
    import time as _t

    from app.agent import feishu_bot

    monkeypatch.setenv("FEISHU_ENCRYPT_KEY", "wrong_encrypt")
    monkeypatch.setenv("FEISHU_VERIFICATION_TOKEN", "vt_ok")
    feishu_bot._DEDUP.clear()
    ts = str(int(_t.time()))
    nonce = "nv1"
    body = b'{"open_id":"ou_1","action":{"value":{"q":"hi"}}}'
    sig = hashlib.sha1((ts + nonce + "vt_ok").encode() + body).hexdigest()
    headers = {
        "X-Lark-Signature": sig,
        "X-Lark-Request-Timestamp": ts,
        "X-Lark-Request-Nonce": nonce,
    }
    ok, reason = feishu_bot.verify_feishu_signature(headers, body)
    assert ok and reason == "ok_sha1"


def test_handle_card_action_v1_flat_body(monkeypatch):
    """旧版扁平 card.action 体：不把更新卡片 token 当 Verification Token。"""
    from app.agent import feishu_bot

    monkeypatch.setenv("FEISHU_VERIFICATION_TOKEN", "vt_real")
    monkeypatch.setattr(feishu_bot, "_spawn_message_job", lambda payload: None)
    feishu_bot._DEDUP.clear()
    out = feishu_bot.handle_feishu_event(
        None,
        {
            "app_id": "cli_x",
            "open_id": "ou_real",
            "open_message_id": "om_1",
            "open_chat_id": "ou_real",
            "token": "c-card-update-token",
            "action": {"value": {"q": "还有别人吗？"}, "tag": "button"},
        },
    )
    assert out.get("toast", {}).get("content", "").startswith("收到")
    assert out.get("source") == "card_action"


def test_card_action_dedup_v1_and_v2(monkeypatch):
    """同时订 trigger + trigger_v1 时只跑一次追问任务。"""
    from app.agent import feishu_bot

    spawned: list[dict] = []
    monkeypatch.setattr(feishu_bot, "_spawn_message_job", lambda payload: spawned.append(payload))
    feishu_bot._DEDUP.clear()

    v2 = {
        "schema": "2.0",
        "header": {"event_type": "card.action.trigger", "token": ""},
        "event": {
            "operator": {"open_id": "ou_d"},
            "action": {"value": {"q": "硅谷还有别的触点吗？"}},
            "context": {"open_chat_id": "ou_d", "open_message_id": "om_same"},
        },
    }
    v1 = {
        "open_id": "ou_d",
        "open_message_id": "om_same",
        "open_chat_id": "ou_d",
        "token": "c-update",
        "action": {"value": {"q": "硅谷还有别的触点吗？"}, "tag": "button"},
    }
    out1 = feishu_bot.handle_feishu_event(None, v2)
    out2 = feishu_bot.handle_feishu_event(None, v1)
    assert out1.get("accepted") is True
    assert out2.get("reason") == "duplicate_card_action"
    assert len(spawned) == 1


def test_card_action_channel_matches_session_key():
    """卡片按钮：群/私聊 channel 必须与正常消息一致，否则会丢上下文。"""
    from app.agent import feishu_bot, session_state as sstore

    ev_group = {
        "action": {"value": {"q": "继续"}},
        "operator": {"open_id": "ou_u1"},
        "context": {"open_chat_id": "oc_chat1", "open_message_id": "om_1"},
    }
    p = feishu_bot._parse_card_action(ev_group)
    assert p["channel"] == "feishu_group"
    assert p["inbound_message_id"] == "om_1"
    sk = sstore.session_key_of(channel=p["channel"], feishu_open_id=p["feishu_open_id"], chat_id=p["chat_id"])
    assert sk == "grp:oc_chat1:ou:ou_u1"

    ev_dm = {
        "action": {"value": {"q": "继续"}},
        "operator": {"open_id": "ou_u2"},
        "context": {"open_chat_id": "ou_u2"},
    }
    p2 = feishu_bot._parse_card_action(ev_dm)
    assert p2["channel"] == "feishu_dm"
    sk2 = sstore.session_key_of(channel=p2["channel"], feishu_open_id=p2["feishu_open_id"], chat_id=p2["chat_id"])
    assert sk2 == "dm:ou_u2"


def test_card_action_reads_form_value_and_input_value():
    """schema 2.0 表单提交 / 独立 input 也能解析成追问。"""
    from app.agent import feishu_bot

    form_ev = {
        "action": {
            "tag": "button",
            "name": "mesh_ask",
            "value": {"kind": "ask"},
            "form_value": {"q": "硅谷还有别的触点吗？"},
        },
        "operator": {"open_id": "ou_f1"},
        "context": {"open_chat_id": "ou_f1", "open_message_id": "om_f1"},
    }
    p = feishu_bot._parse_card_action(form_ev)
    assert p["text"] == "硅谷还有别的触点吗？"
    assert p["kind"] == "ask"
    assert p["channel"] == "feishu_dm"

    input_ev = {
        "action": {"tag": "input", "input_value": "还有别人吗？"},
        "operator": {"open_id": "ou_f2"},
        "context": {"open_chat_id": "ou_f2"},
    }
    p2 = feishu_bot._parse_card_action(input_ev)
    assert p2["text"] == "还有别人吗？"
    assert p2["kind"] == "ask"


def test_card_action_feedback_no_ask(monkeypatch):
    """👍/👎 反馈：落库 toast，不 spawn 追问任务；Mesh 卡带回写锁态。"""
    from app.agent import feishu_bot, feishu_cards

    spawned: list = []
    seen: list = []
    monkeypatch.setattr(feishu_bot, "_spawn_message_job", lambda p: spawned.append(p))

    locked = feishu_cards.card_after_feedback(
        display_text="答得清楚的正文。",
        query="问一句",
        turn_id=9,
        sentiment="good",
        card_kind="mesh",
    )

    def _fb(p):
        seen.append(p)
        return {
            "toast": {"type": "success", "content": "感谢认可 👍"},
            "ok": True,
            "source": "card_action",
            "feedback": {"ok": True, "turn_id": 9, "sentiment": "good"},
            "card": {"type": "raw", "data": locked},
        }

    monkeypatch.setattr(feishu_bot, "_handle_card_feedback", _fb)
    feishu_bot._DEDUP.clear()
    out = feishu_bot.handle_feishu_event(
        None,
        {
            "schema": "2.0",
            "header": {"event_type": "card.action.trigger", "token": ""},
            "event": {
                "operator": {"open_id": "ou_fb"},
                "action": {
                    "name": "mesh_fb_good",
                    "value": {
                        "kind": "feedback",
                        "sentiment": "good",
                        "turn_id": 9,
                        "card": "mesh",
                    },
                    "form_value": {"q": "写得清楚"},
                },
                "context": {"open_chat_id": "ou_fb", "open_message_id": "om_fb"},
            },
        },
    )
    assert "感谢" in str(out.get("toast", {}).get("content") or "")
    assert spawned == []
    assert seen and seen[0].get("sentiment") == "good"
    assert out.get("card", {}).get("type") == "raw"
    body_txt = json.dumps(out["card"]["data"]["body"], ensure_ascii=False)
    assert "已反馈" in body_txt and "mesh_fb_good" not in body_txt
    assert "mesh_ask" not in body_txt
    assert '"tag": "form"' not in body_txt and '"tag":"form"' not in body_txt

    p = feishu_bot._parse_card_action(
        {
            "action": {
                "name": "mesh_fb_bad",
                "value": {
                    "kind": "feedback",
                    "sentiment": "bad",
                    "turn_id": 3,
                    "card": "sv_note",
                },
                "form_value": {"q": "串行了"},
            },
            "operator": {"open_id": "ou_x"},
            "context": {"open_chat_id": "ou_x"},
        }
    )
    assert p and p["kind"] == "feedback" and p["sentiment"] == "bad"
    assert p["text"] == "串行了"
    assert p.get("card_kind") == "sv_note"


def test_session_key_legacy_feishu_channel_falls_back():
    """历史 channel="feishu" 也要落到正确会话，而不是 anon:*。"""
    from app.agent import session_state as sstore

    assert (
        sstore.session_key_of(channel="feishu", feishu_open_id="ou_x", chat_id="oc_c")
        == "grp:oc_c:ou:ou_x"
    )
    assert (
        sstore.session_key_of(channel="feishu", feishu_open_id="ou_x", chat_id="ou_x")
        == "dm:ou_x"
    )


def test_identity_profile_cache_avoids_repeat_lookup():
    """人像补全缓存：命中即返回，不再每条消息打飞书 API。"""
    from app.agent import identity as idmod

    idmod.reset_profile_cache_for_tests()
    assert idmod._person_profile_cached("ou_p1") is None
    idmod._person_profile_remember("ou_p1", {"display": "杜锦涛", "feishu_open_id": "ou_p1", "snippet": "CEO"})
    cached = idmod._person_profile_cached("ou_p1")
    assert cached and cached["display"] == "杜锦涛"
    assert idmod._person_profile_cached("ou_missing") is None
    idmod.reset_profile_cache_for_tests()
    assert idmod._person_profile_cached("ou_p1") is None

