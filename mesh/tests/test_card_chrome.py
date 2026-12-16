"""答卡交互足灰度：默认仅自测名单可见；tip 继承 + 花名册 display。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def test_chrome_default_only_allowlist(monkeypatch):
    from app.agent import card_chrome, feishu_cards
    from app.presets import PUSH_TEST_OPEN_ID

    monkeypatch.delenv("MESH_CARD_CHROME_PUBLIC", raising=False)
    monkeypatch.delenv("MESH_CARD_CHROME_ALLOWLIST", raising=False)
    assert card_chrome.show_card_chrome(open_id=PUSH_TEST_OPEN_ID) is True
    assert card_chrome.show_card_chrome(open_id="ou_someone_else") is False

    mine = feishu_cards.answer_card_v2(
        display_text="足够长的业务答案正文在这里。",
        query="问",
        open_id=PUSH_TEST_OPEN_ID,
    )
    assert any(e.get("tag") == "form" for e in mine["body"]["elements"])

    other = feishu_cards.answer_card_v2(
        display_text="足够长的业务答案正文在这里。",
        query="问",
        open_id="ou_someone_else",
    )
    assert not any(e.get("tag") == "form" for e in other["body"]["elements"])
    assert not any(e.get("tag") == "button" for e in other["body"]["elements"])


def test_chrome_public_opens_all(monkeypatch):
    from app.agent import card_chrome, feishu_cards

    monkeypatch.setenv("MESH_CARD_CHROME_PUBLIC", "1")
    assert card_chrome.show_card_chrome(open_id="ou_anyone") is True
    c = feishu_cards.sv_note_card(
        display_text="足够长的小纸条正文在这里看看。",
        open_id="ou_anyone",
    )
    assert any(e.get("tag") == "form" for e in c["body"]["elements"])


def test_chrome_inherit_forces_on(monkeypatch):
    from app.agent import card_chrome, feishu_cards

    monkeypatch.delenv("MESH_CARD_CHROME_PUBLIC", raising=False)
    monkeypatch.delenv("MESH_CARD_CHROME_ALLOWLIST", raising=False)
    assert card_chrome.show_card_chrome(open_id="ou_zss", inherit_chrome=True) is True
    card = feishu_cards.answer_card_v2(
        display_text="足够长的业务答案正文在这里。",
        query="即梦展区到哪了",
        open_id="ou_zss",
        inherit_chrome=True,
    )
    assert any(e.get("tag") == "form" for e in card["body"]["elements"])


def test_resolve_display_from_roster(monkeypatch):
    from app.agent import card_chrome

    monkeypatch.setattr(
        "app.agent.person_resolve.lookup_by_open_id",
        lambda oid: {"name": "张山山", "open_id": oid} if oid == "ou_zss" else None,
    )
    assert card_chrome.resolve_display(open_id="ou_zss") == "张山山"
    assert card_chrome.resolve_display(open_id="ou_zss", display="已有名") == "已有名"
    assert card_chrome.resolve_display(open_id="ou_unknown") == ""


def test_chrome_allowlist_by_roster_name(monkeypatch):
    from app.agent import card_chrome

    monkeypatch.delenv("MESH_CARD_CHROME_PUBLIC", raising=False)
    monkeypatch.setenv("MESH_CARD_CHROME_ALLOWLIST", "张山山")
    monkeypatch.setattr(
        "app.agent.person_resolve.lookup_by_open_id",
        lambda oid: {"name": "张山山", "open_id": oid} if oid == "ou_zss" else None,
    )
    assert card_chrome.show_card_chrome(open_id="ou_zss") is True
    assert card_chrome.show_card_chrome(open_id="ou_other") is False


def test_viewer_from_payload_tip_inherit(monkeypatch):
    from app.agent import card_chrome

    monkeypatch.setattr(
        "app.agent.person_resolve.lookup_by_open_id",
        lambda oid: {"name": "张山山", "open_id": oid},
    )
    v = card_chrome.viewer_from_payload(
        {"feishu_open_id": "ou_zss", "inherit_chrome": True}
    )
    assert v["display"] == "张山山"
    assert v["inherit_chrome"] is True
    v2 = card_chrome.viewer_from_payload(
        {"feishu_open_id": "ou_zss", "chrome": 1}
    )
    assert v2["inherit_chrome"] is True


def test_tip_button_value_has_chrome():
    from app.agent import feishu_cards

    els = feishu_cards._schema2_followup_buttons(["下一问怎么了？"], turn_id=9)
    btns = [e for e in els if e.get("tag") == "button"]
    assert btns
    val = btns[0]["behaviors"][0]["value"]
    assert val.get("chrome") == 1
    assert val.get("kind") == "ask"


def test_parse_card_action_tip_inherits_and_roster(monkeypatch):
    from app.agent import feishu_bot

    monkeypatch.setattr(
        "app.agent.card_chrome.resolve_display",
        lambda **kw: "张山山" if kw.get("open_id") == "ou_zss" else "",
    )
    # 新 tip：带 chrome=1
    p = feishu_bot._parse_card_action(
        {
            "action": {"value": {"kind": "ask", "q": "即梦到哪了", "chrome": 1}},
            "operator": {"open_id": "ou_zss"},
            "context": {"open_chat_id": "oc_g1", "open_message_id": "om_1"},
        }
    )
    assert p["display"] == "张山山"
    assert p["inherit_chrome"] is True
    assert p["channel"] == "feishu_group"

    # 旧 tip：无 chrome 标记也继承
    p_old = feishu_bot._parse_card_action(
        {
            "action": {"value": {"kind": "ask", "q": "旧按钮"}},
            "operator": {"open_id": "ou_zss"},
            "context": {"open_chat_id": "oc_g1"},
        }
    )
    assert p_old["inherit_chrome"] is True

    # 反馈不继承 tip chrome
    p_fb = feishu_bot._parse_card_action(
        {
            "action": {
                "name": "mesh_fb_good",
                "value": {"kind": "feedback", "sentiment": "good"},
            },
            "operator": {"open_id": "ou_zss"},
            "context": {"open_chat_id": "ou_zss"},
        }
    )
    assert p_fb["kind"] == "feedback"
    assert p_fb["inherit_chrome"] is False


def test_card_summary_preview_does_not_say_truncated():
    """会话列表摘要短裁切不得写「已截断」，避免误判正文被砍。"""
    from app.agent import feishu_cards

    long = "主视觉动态延展和票务 demo 都在 IF 2027，由某某跟进，并补充更多上下文。" * 3
    card = feishu_cards.answer_card_v2(
        display_text=long,
        query="谁在跟",
        open_id="ou_x",
        interactive=False,
    )
    # CardKit v2：会话列表预览在 config.summary.content
    s = (((card.get("config") or {}).get("summary") or {}).get("content") or "")
    assert s
    assert "已截断" not in s
    assert len(s) <= 40
    body = ""
    for el in (card.get("body") or {}).get("elements") or []:
        if el.get("tag") == "markdown" or el.get("element_id") == "mesh_body":
            body = el.get("content") or ""
            break
    assert body
    assert "已截断" not in body
    assert "主视觉动态延展" in body
    assert len(body) > len(s)
