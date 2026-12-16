"""Feishu Agent v1 · display_text / Evidence 对齐（纯单元，无 DB）。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agent.feishu_reply import format_display_text
from app.agent.models import AgentAnswer, ClaimBinding
from app.agent.feishu_bot import parse_im_message, handle_feishu_event


def test_footer_includes_corpus_as_of(monkeypatch):
    monkeypatch.setattr(
        "app.agent.feishu_reply.corpus_as_of_label",
        lambda: "11月25日",
    )
    ans = AgentAnswer(text="场地仍未定。", intent="ask_published", trace={})
    text = format_display_text(
        ans,
        payload={"claim_support": {"support": "supported", "reason": "direct"}},
    )
    assert text.endswith("公司脱敏数据。Mesh 也可能会犯错。请核查重要信息。\n信息库每周更新，最新更新至11月25日。")


def test_display_includes_issue_and_evidence_for_supported():
    ans = AgentAnswer(
        text="XX 尚不能证明已经量产。",
        intent="ask_published",
        evidence_refs=["ev:2026-8-17:item:4251"],
        claim_bindings=[
            ClaimBinding(
                claim="XX 尚不能证明已经量产。",
                evidence_refs=["ev:2026-8-17:item:4251"],
                status="grounded",
                reason="ok",
            )
        ],
        context={"issue_ref": {"slug": "2026-8-17"}},
        trace={},
    )
    text = format_display_text(
        ans,
        payload={
            "issue": "2026-8-17",
            "claim_support": {"support": "supported", "reason": "direct"},
        },
    )
    assert "XX 尚不能证明已经量产。" in text
    assert "公司脱敏数据。Mesh 也可能会犯错。请核查重要信息。" in text
    # 对外不晒内部条目号；不展示「可核对」清单 / 动态来源
    assert "4251" not in text
    assert "条目" not in text
    assert "可核对" not in text
    assert "来源：" not in text


def test_display_hides_check_block_enriches_source_periods():
    ans = AgentAnswer(
        text="命中两条。",
        intent="ask_published",
        evidence_refs=["ev:2026-08-17:item:1", "ev:2026-09-15:item:2"],
        claim_bindings=[],
        context={"issue_ref": {"slug": "2026-08-17"}},
        trace={},
    )
    text = format_display_text(
        ans,
        payload={
            "issue": "2026-08-17",
            "claim_support": {"support": "supported", "reason": "direct"},
        },
    )
    assert "可核对" not in text
    assert "涉及期次" not in text
    assert "来源：" not in text
    assert "公司脱敏数据。Mesh 也可能会犯错。请核查重要信息。" in text
    assert "item" not in text.lower() or "item:" not in text

def test_display_insufficient_without_related_only():
    ans = AgentAnswer(
        text="依据不足，不能确认已量产。",
        intent="ask_published",
        evidence_refs=[],
        claim_bindings=[],
        context={"issue_ref": {"slug": "2026-8-17"}},
        trace={},
    )
    text = format_display_text(
        ans,
        payload={
            "issue": "2026-8-17",
            "claim_support": {"support": "insufficient", "reason": "no_direct_support"},
            "n_hits": 2,
        },
    )
    assert "不足以" in text or "相关" in text
    assert "no_evidence" not in text.lower()
    assert "依据：暂无" not in text


def test_display_no_hit_natural():
    ans = AgentAnswer(
        text="未在已上线周报中找到与问题直接相关的记录。",
        intent="ask_published",
        evidence_refs=[],
        context={"issue_ref": {"slug": "2026-8-17"}},
        trace={},
    )
    text = format_display_text(
        ans,
        payload={"issue": "2026-8-17", "claim_support": {"support": "insufficient", "reason": "no_evidence"}, "n_hits": 0},
    )
    assert "没找到" in text or "没查" in text
    assert "no_evidence" not in text.lower()
    assert "依据：暂无直接命中" not in text


def test_refuse_no_evidence_block():
    ans = AgentAnswer(
        text="当前飞书账号尚未绑定 Mesh 用户。",
        intent="refuse",
        refused=True,
        trace={},
    )
    text = format_display_text(ans)
    assert ans.text in text
    assert "公司脱敏数据。Mesh 也可能会犯错。请核查重要信息。" in text
    assert "信息库每周更新" in text


def test_parse_im_message_dm():
    event = {
        "sender": {"sender_id": {"open_id": "ou_x"}},
        "message": {
            "chat_id": "oc_1",
            "chat_type": "p2p",
            "message_type": "text",
            "content": '{"text":"具身智能进展？"}',
        },
    }
    p = parse_im_message(event)
    assert p is not None
    assert p["feishu_open_id"] == "ou_x"
    assert p["channel"] == "feishu_dm"
    assert "具身智能" in p["text"]


def test_parse_im_message_post_rich_text():
    """飞书富文本输入是 message_type=post，不能当 unsupported 丢掉。"""
    event = {
        "sender": {"sender_type": "user", "sender_id": {"open_id": "ou_x"}},
        "message": {
            "chat_id": "oc_1",
            "chat_type": "p2p",
            "message_type": "post",
            "message_id": "om_post",
            "content": json.dumps(
                {
                    "title": "",
                    "content": [[{"tag": "text", "text": "你好啊，最近有什么进展"}]],
                },
                ensure_ascii=False,
            ),
        },
    }
    p = parse_im_message(event)
    assert p is not None
    assert "你好啊" in p["text"]
    assert "进展" in p["text"]


def test_parse_im_message_mentions():
    event = {
        "sender": {"sender_id": {"open_id": "ou_sender"}},
        "message": {
            "chat_id": "oc_g",
            "chat_type": "group",
            "message_type": "text",
            "content": '{"text":"@_user_1 他是谁"}',
            "mentions": [
                {
                    "key": "@_user_1",
                    "id": {"open_id": "ou_target"},
                    "name": "张山山",
                }
            ],
        },
    }
    p = parse_im_message(event)
    assert p is not None
    assert p["channel"] == "feishu_group"
    assert p["mentions"][0]["open_id"] == "ou_target"
    assert p["mentions"][0]["name"] == "张山山"
    assert "@张山山" in p["text"]
    assert "@_user_1" not in p["text"]


def test_group_requires_at_bot(monkeypatch):
    from app.agent import feishu_bot

    monkeypatch.setenv("MESH_FEISHU_GROUP_REQUIRE_AT", "1")
    monkeypatch.setenv("FEISHU_BOT_OPEN_ID", "ou_mesh_bot")
    monkeypatch.setattr(feishu_bot, "_spawn_message_job", lambda payload: None)

    # 群聊未 @ → 跳过
    no_at = {
        "header": {"event_type": "im.message.receive_v1"},
        "event": {
            "sender": {"sender_type": "user", "sender_id": {"open_id": "ou_u"}},
            "message": {
                "message_id": "om_no_at_1",
                "chat_id": "oc_g1",
                "chat_type": "group",
                "message_type": "text",
                "content": '{"text":"公司最近发生了什么"}',
                "mentions": [],
            },
        },
    }
    out = handle_feishu_event(None, no_at)
    assert out.get("skipped") is True
    assert out.get("reason") == "group_no_at_bot"

    # 只 @ 别人 → 跳过
    at_other = {
        "header": {"event_type": "im.message.receive_v1"},
        "event": {
            "sender": {"sender_type": "user", "sender_id": {"open_id": "ou_u"}},
            "message": {
                "message_id": "om_at_other_1",
                "chat_id": "oc_g1",
                "chat_type": "group",
                "message_type": "text",
                "content": '{"text":"@_user_1 你好"}',
                "mentions": [
                    {"key": "@_user_1", "id": {"open_id": "ou_other"}, "name": "同事"}
                ],
            },
        },
    }
    out2 = handle_feishu_event(None, at_other)
    assert out2.get("reason") == "group_no_at_bot"

    # @ 本 bot → 受理
    at_bot = {
        "header": {"event_type": "im.message.receive_v1"},
        "event": {
            "sender": {"sender_type": "user", "sender_id": {"open_id": "ou_u"}},
            "message": {
                "message_id": "om_at_bot_1",
                "chat_id": "oc_g1",
                "chat_type": "group",
                "message_type": "text",
                "content": '{"text":"@_user_1 公司最近怎样"}',
                "mentions": [
                    {
                        "key": "@_user_1",
                        "id": {"open_id": "ou_mesh_bot"},
                        "name": "Mesh",
                    }
                ],
            },
        },
    }
    out3 = handle_feishu_event(None, at_bot)
    assert out3.get("accepted") is True
    assert out3.get("skipped") is not True

    # 私聊不需 @
    dm = {
        "header": {"event_type": "im.message.receive_v1"},
        "event": {
            "sender": {"sender_type": "user", "sender_id": {"open_id": "ou_u"}},
            "message": {
                "message_id": "om_dm_1",
                "chat_id": "oc_dm",
                "chat_type": "p2p",
                "message_type": "text",
                "content": '{"text":"你好"}',
                "mentions": [],
            },
        },
    }
    out4 = handle_feishu_event(None, dm)
    assert out4.get("accepted") is True


def test_group_at_gate_can_disable(monkeypatch):
    from app.agent import feishu_bot

    monkeypatch.setenv("MESH_FEISHU_GROUP_REQUIRE_AT", "0")
    monkeypatch.setenv("FEISHU_BOT_OPEN_ID", "ou_mesh_bot")
    monkeypatch.setattr(feishu_bot, "_spawn_message_job", lambda payload: None)
    body = {
        "header": {"event_type": "im.message.receive_v1"},
        "event": {
            "sender": {"sender_type": "user", "sender_id": {"open_id": "ou_u"}},
            "message": {
                "message_id": "om_gate_off_1",
                "chat_id": "oc_g2",
                "chat_type": "group",
                "message_type": "text",
                "content": '{"text":"不@也行"}',
                "mentions": [],
            },
        },
    }
    out = handle_feishu_event(None, body)
    assert out.get("accepted") is True


def test_url_verification_challenge():
    out = handle_feishu_event(None, {"type": "url_verification", "challenge": "abc", "token": ""})
    assert out.get("challenge") == "abc"


def test_feishu_encrypt_decrypt_official_sample():
    from app.agent.feishu_bot import decrypt_feishu_encrypt

    # 飞书文档示例
    plain = decrypt_feishu_encrypt(
        "P37w+VZImNgPEO1RBhJ6RtKl7n6zymIbEG1pReEzghk=",
        encrypt_key="test key",
    )
    assert plain == "hello world"


def test_encrypted_url_verification(monkeypatch):
    import base64
    import hashlib
    import json
    from Crypto.Cipher import AES
    from app.agent import feishu_bot

    monkeypatch.setenv("FEISHU_ENCRYPT_KEY", "mesh")
    monkeypatch.setenv("FEISHU_VERIFICATION_TOKEN", "tok123")
    payload = json.dumps(
        {"challenge": "chal-9", "token": "tok123", "type": "url_verification"},
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    key = hashlib.sha256(b"mesh").digest()
    iv = b"0123456789abcdef"
    bs = 16
    pad = bs - len(payload) % bs
    payload_padded = payload + bytes([pad] * pad)
    ct = AES.new(key, AES.MODE_CBC, iv).encrypt(payload_padded)
    enc = base64.b64encode(iv + ct).decode("ascii")
    out = feishu_bot.handle_feishu_event(None, {"encrypt": enc})
    assert out.get("challenge") == "chal-9"


def test_thinking_and_answer_cards():
    from app.agent import feishu_cards

    t = feishu_cards.thinking_card(query="本期关注谁？", stage=0)
    assert t["config"]["update_multi"] is True
    assert t["header"]["title"]["content"] == "Mesh"
    assert "收到" in t["elements"][0]["text"]["content"]
    assert "你的问题" not in t["elements"][0]["text"]["content"]
    t1 = feishu_cards.thinking_card(query="本期关注谁？", stage=1)
    assert "理解" in t1["elements"][0]["text"]["content"] or "检索" in t1["elements"][0]["text"]["content"] or "周报" in t1["elements"][0]["text"]["content"] or "找证据" in t1["elements"][0]["text"]["content"]
    a = feishu_cards.answer_card(
        display_text="答案\n来源：2026-9-8 已上线周报",
        query="硅谷沟通了谁",
        interactive=True,
    )
    assert a["config"]["update_multi"] is True
    assert "答案" in a["elements"][0]["text"]["content"]
    assert "**问：**" not in a["elements"][0]["text"]["content"]
    # 旧版 interactive：底部可点追问按钮（card.action）
    assert any(el.get("tag") == "action" for el in a["elements"])
    btns = next(el for el in a["elements"] if el.get("tag") == "action")["actions"]
    assert btns and btns[0]["tag"] == "button" and btns[0]["value"].get("q")

    sv = feishu_cards.sv_note_card(
        display_text="Hi，锦涛\n▶︎ 本周触点…",
        query="最近硅谷硬件沟通",
        interactive=True,
    )
    assert sv["schema"] == "2.0"
    assert sv["header"]["title"]["content"] == "硅谷小纸条"
    els = sv["body"]["elements"]
    assert any(el.get("tag") == "markdown" for el in els)
    assert sum(1 for el in els if el.get("tag") == "button" and el.get("behaviors")) >= 2
    tip_labels = [
        el.get("content")
        for el in els
        if el.get("tag") == "markdown" and "还想问" in str(el.get("content") or "")
    ]
    assert tip_labels, "快捷追问上方应有引导文案"
    form = next(el for el in els if el.get("tag") == "form")
    assert any(c.get("tag") == "input" and c.get("name") == "q" for c in form["elements"])
    cols = next(c for c in form["elements"] if c.get("tag") == "column_set")["columns"]
    submit_names = {
        el.get("name")
        for col in cols
        for el in (col.get("elements") or [])
        if el.get("form_action_type") == "submit"
    }
    assert submit_names >= {"mesh_fb_good", "mesh_fb_bad"}
    assert "mesh_ask" not in submit_names


def test_cardkit_v2_and_stream_prefixes():
    from app.agent import feishu_cards

    v2 = feishu_cards.thinking_card_v2(query="最近硅谷团队沟通了哪些人", stage=0)
    assert v2["schema"] == "2.0"
    assert v2["config"]["streaming_mode"] is True
    # 思考卡用「瞬上」配置，避免进度文案逐字蹦
    assert v2["config"]["streaming_config"]["print_step"]["default"] >= 200
    assert v2["body"]["elements"][0]["element_id"] == feishu_cards.BODY_ELEMENT_ID
    ans = feishu_cards.answer_card_v2(
        display_text="Alice 与 Bob。\n\n——\n期次：2026-9-8",
        query="最近硅谷团队沟通了哪些人",
        streaming=False,
        turn_id=42,
        interactive=True,
    )
    assert ans["config"]["streaming_mode"] is False
    # 终稿：引导文案 + 可点追问 + 反馈表单
    assert any(
        e.get("tag") == "markdown" and "还想问" in str(e.get("content") or "")
        for e in ans["body"]["elements"]
    )
    assert sum(
        1 for e in ans["body"]["elements"] if e.get("tag") == "button" and e.get("behaviors")
    ) >= 2
    form = next(e for e in ans["body"]["elements"] if e.get("tag") == "form")
    cols = next(c for c in form["elements"] if c.get("tag") == "column_set")["columns"]
    assert {
        el.get("name")
        for col in cols
        for el in (col.get("elements") or [])
        if el.get("form_action_type") == "submit"
    } >= {"mesh_fb_good", "mesh_fb_bad"}
    assert "mesh_ask" not in {
        el.get("name")
        for col in cols
        for el in (col.get("elements") or [])
        if el.get("form_action_type") == "submit"
    }
    # 即使无快捷追问 tips，终稿也必须有反馈表单
    bare = feishu_cards.card_json_v2(
        title="Mesh",
        body_md="短答。",
        streaming=False,
        followups=[],
        interactive=True,
    )
    assert any(e.get("tag") == "form" for e in bare["body"]["elements"])
    locked = feishu_cards.card_after_feedback(
        display_text="Alice 与 Bob。\n\n——\n期次：2026-9-8",
        query="最近硅谷团队沟通了哪些人",
        turn_id=42,
        sentiment="good",
        card_kind="mesh",
    )
    locked_txt = json.dumps(locked["body"], ensure_ascii=False)
    assert "已反馈" in locked_txt and "👍" in locked_txt
    assert "mesh_fb_good" not in locked_txt and "mesh_fb_bad" not in locked_txt
    assert "mesh_ask" not in locked_txt
    assert not any(e.get("tag") == "form" for e in locked["body"]["elements"])
    assert not any(e.get("tag") == "input" for e in locked["body"]["elements"])
    # streaming 空/空白占位不得落成「没捞到」（新对话首帧会闪假失败）
    placeholder = feishu_cards.answer_card_v2(
        display_text=" ", query="新对话", streaming=True
    )
    body0 = placeholder["body"]["elements"][0]
    content0 = str(body0.get("content") or body0.get("text", {}).get("content") or "")
    assert "没捞到" not in content0
    assert "…" in content0 or content0.strip()
    prefs = feishu_cards.fake_stream_prefixes("第一段。第二段内容比较长用于切分。" * 3)
    assert prefs[-1].startswith(prefs[0][:10]) or len(prefs) >= 1
    assert prefs[-1].endswith("切分。") or "第一段" in prefs[-1]


def test_async_accept_spawns_and_dedups(monkeypatch):
    from app.agent import feishu_bot

    calls = []

    def fake_spawn(payload):
        calls.append(payload)

    monkeypatch.setattr(feishu_bot, "_spawn_message_job", fake_spawn)
    feishu_bot._DEDUP.clear()
    body = {
        "header": {"event_type": "im.message.receive_v1"},
        "event": {
            "sender": {"sender_type": "user", "sender_id": {"open_id": "ou_1"}},
            "message": {
                "message_id": "om_test_1",
                "chat_id": "oc_1",
                "chat_type": "p2p",
                "message_type": "text",
                "content": '{"text":"hello"}',
            },
        },
    }
    out1 = feishu_bot.handle_feishu_event(None, body)
    assert out1.get("accepted") is True
    assert out1.get("mode") == "async"
    assert len(calls) == 1
    out2 = feishu_bot.handle_feishu_event(None, body)
    assert out2.get("skipped") is True
    assert out2.get("reason") == "duplicate_event"
    assert len(calls) == 1


def test_skip_non_user_sender():
    p = parse_im_message(
        {
            "sender": {"sender_type": "app", "sender_id": {"open_id": "ou_bot"}},
            "message": {
                "chat_id": "oc_1",
                "chat_type": "p2p",
                "message_type": "text",
                "content": '{"text":"x"}',
            },
        }
    )
    assert p is None


def test_skip_empty_text_even_with_open_id(monkeypatch):
    """有 open_id 但抽不出正文时不得入队（防 qa 问句空白仍跑 Ask）。"""
    from app.agent import feishu_bot

    monkeypatch.setattr(feishu_bot, "_spawn_message_job", lambda payload: None)
    p = parse_im_message(
        {
            "sender": {"sender_type": "user", "sender_id": {"open_id": "ou_u"}},
            "message": {
                "message_id": "om_empty_1",
                "chat_id": "oc_dm",
                "chat_type": "p2p",
                "message_type": "text",
                "content": '{"text":"   "}',
            },
        }
    )
    assert p is None

    body = {
        "header": {"event_type": "im.message.receive_v1"},
        "event": {
            "sender": {"sender_type": "user", "sender_id": {"open_id": "ou_u"}},
            "message": {
                "message_id": "om_empty_2",
                "chat_id": "oc_dm",
                "chat_type": "p2p",
                "message_type": "text",
                "content": '{"text":""}',
            },
        },
    }
    out = handle_feishu_event(None, body)
    assert out.get("skipped") is True
    assert out.get("reason") == "unsupported_or_empty"


def test_skip_non_message_event_callback(monkeypatch):
    from app.agent import feishu_bot

    monkeypatch.setattr(feishu_bot, "_spawn_message_job", lambda payload: None)
    body = {
        "type": "event_callback",
        "event": {
            "type": "user_update",
            "open_id": "ou_u",
            "employee_id": "e1",
        },
    }
    out = handle_feishu_event(None, body)
    assert out.get("skipped") is True
    assert str(out.get("reason") or "").startswith("non_message_event_callback")
