"""答卡交互足灰度：默认仅自测名单可见。"""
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
