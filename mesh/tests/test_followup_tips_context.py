"""追问按钮：按当前消息上下文生成，不用固定套话。"""
from __future__ import annotations

import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agent.feishu_cards import (
    _normalize_followup_tip,
    answer_card_v2,
    followup_suggestions,
    sv_note_card,
)


def test_skip_on_no_hit_without_llm():
    body = "这期周报里我没找到能直接回答的内容。你可以换个人名/公司名，或换个说法再问一次。"
    assert followup_suggestions("张三最近跟谁聊过", display_text=body) == []


def test_context_tips_from_llm(monkeypatch):
    monkeypatch.setenv("MESH_FOLLOWUP_TIPS_LLM", "1")

    def fake_call(*_a, **_k):
        return {
            "tips": [
                "Mentoriforce 和 Reverie 后来谁接上了？",
                "Kyle Kane 这边社群怎么跟？",
                "能再展开一点吗？",  # 套话应被滤掉
            ]
        }

    monkeypatch.setattr("app.llm.call", fake_call)
    body = (
        "硅谷 BD 已接触 Mentoriforce / Reverie；社群侧 Kyle Kane（onSpark）可承接。"
    )
    tips = followup_suggestions("最近硅谷有什么可同步的？", display_text=body)
    assert len(tips) == 2
    assert "Mentoriforce" in tips[0]
    assert "Kyle Kane" in tips[1]
    assert "能再展开一点吗？" not in tips


def test_llm_off_returns_empty(monkeypatch):
    monkeypatch.setenv("MESH_FOLLOWUP_TIPS_LLM", "0")
    body = "编辑部已约专访甲公司创始人，商业化在跟同一家的赞助。"
    assert followup_suggestions("甲公司近况", display_text=body) == []


def test_normalize_bans_generic():
    assert _normalize_followup_tip("能再展开一点吗？") == ""
    assert _normalize_followup_tip("甲公司赞助条款谈得怎样了？").startswith("甲公司")


def test_sv_note_card_no_default_filler(monkeypatch):
    monkeypatch.setenv("MESH_FOLLOWUP_TIPS_LLM", "0")
    card = sv_note_card(
        display_text="硅谷 BD 本周见了甲乙两人，拟 CES 邀约。",
        query="本周接触",
        interactive=True,
    )
    blob = str(card)
    assert "你可能还想问" not in blob
    assert "能再展开一点吗" not in blob


def test_answer_card_v2_uses_context_tips(monkeypatch):
    monkeypatch.setenv("MESH_FOLLOWUP_TIPS_LLM", "1")
    monkeypatch.setattr(
        "app.llm.call",
        lambda *_a, **_k: {"tips": ["甲公司专访档期定了吗？"]},
    )
    card = answer_card_v2(
        display_text="编辑部准备专访甲公司创始人，商业化同步在谈赞助。",
        query="甲公司",
        interactive=True,
    )
    blob = str(card)
    assert "你可能还想问" in blob
    assert "甲公司专访" in blob
