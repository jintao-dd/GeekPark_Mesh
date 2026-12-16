"""CRM 会话粘性：短追问承接上轮 Takes 话题。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agent import conversation as conv
from app.agent.session_state import SessionContextState


def test_sticky_rewrite_detail_followup():
    st = SessionContextState(
        last_query="思琪一共沟通了多少人",
        last_intent="crm_search",
        last_source_family="crm",
    )
    out, meta = conv.sticky_rewrite("有详细记录吗", st)
    assert meta.get("sticky") is True
    assert "Takes" in out
    assert "思琪" in out or "沟通" in out


def test_sticky_rewrite_noop_without_crm_session():
    st = SessionContextState(last_query="英文站发了什么", last_source_family="published")
    # 「有详细记录吗」仅 CRM 粘性形态；周报侧用「详细一点」等
    out, meta = conv.sticky_rewrite("有详细记录吗", st)
    assert meta.get("sticky") is False
    assert out == "有详细记录吗"


def test_sticky_rewrite_published_followup():
    st = SessionContextState(
        last_query="英文站最近发了什么",
        last_intent="ask_published",
        last_source_family="published",
        active_entities=["英文站"],
    )
    out, meta = conv.sticky_rewrite("详细一点", st)
    assert meta.get("sticky") is True
    assert meta.get("reason") == "published_followup"
    assert "英文站" in out
    # Batch0：无条件追问不再追加「与可点链接」
    assert "可点链接" not in out


def test_sticky_rewrite_published_scope_company():
    """「我问的是整个公司」不得只用三字碎片检索，应扩成全公司汇总。"""
    st = SessionContextState(
        last_query="我们团队最近一期周报里重点记了什么？",
        last_intent="ask_published",
        last_source_family="published",
        active_entities=[],
    )
    out, meta = conv.sticky_rewrite("我问的是整个公司", st)
    assert meta.get("sticky") is True
    assert meta.get("reason") == "published_scope_company"
    assert "全公司" in out
    assert "整个公司" not in out or "范围=整个公司" in out
    assert out != "我问的是整个公司"


def test_sticky_rewrite_filters_chrome_entities():
    """续问改写不得把成文残片拼进「关注：」检索锚点（P0 数据门禁）。"""
    st = SessionContextState(
        last_query="小鹏最近有什么跟进",
        last_intent="ask_published",
        last_source_family="published",
        active_entities=["小鹏", "缺的那一块", "已上线周报", "群访", "相关的材料"],
    )
    out, meta = conv.sticky_rewrite("还有吗", st)
    assert meta.get("sticky") is True
    assert "小鹏" in out
    # 模板里可有「已上线周报要点」；禁止 chrome 进关注锚点
    focus = ""
    if "（关注：" in out:
        focus = out.split("（关注：", 1)[1].split("）", 1)[0]
    assert "缺的那一块" not in out
    assert "群访" not in out
    assert "相关的材料" not in out
    assert "已上线周报" not in focus
    assert "缺的那一块" not in focus


def test_update_state_sets_crm_source_family():
    st = SessionContextState()
    route = conv.RouteDecision(route="list", intent="crm_search")
    conv.update_state_after_turn(
        st,
        route=route,
        user_text="思琪沟通了多少人",
        answer_text="42 人",
        intent="crm_search",
        source_family="crm",
    )
    assert st.last_source_family == "crm"
    assert st.last_topic_frame == "contact"
    assert st.conversation_mode == "enterprise"


def test_followup_route_crm_detail():
    st = SessionContextState(
        last_query="思琪一共沟通了多少人",
        last_intent="crm_search",
        last_source_family="crm",
        active_entities=["思琪"],
    )
    d = conv._try_followup("有详细记录吗", st)
    assert d is not None
    assert d.intent == "crm_search"
    assert d.route == "followup"
    assert "Takes" in (d.rewritten_query or "")


def test_sticky_rewrite_published_want_link():
    st = SessionContextState(
        last_query="英文站最近发稿有哪些",
        last_intent="ask_published",
        last_source_family="published",
        active_entities=["英文站"],
    )
    out, meta = conv.sticky_rewrite("把链接留下来，我要转发。", st)
    assert meta.get("sticky") is True
    assert meta.get("reason") == "published_want_link"
    assert "英文站" in out
    assert "链接" in out or "Markdown" in out


def test_sticky_rewrite_published_pick_one():
    st = SessionContextState(
        last_query="英文站最近发稿有哪些",
        last_intent="ask_published",
        last_source_family="published",
        active_entities=["英文站"],
    )
    out, meta = conv.sticky_rewrite("挑一条和硬件或机器人相关的。", st)
    assert meta.get("sticky") is True
    assert meta.get("reason") == "published_pick_one"
    assert "英文站" in out
    assert "挑一条" in out


def test_followup_want_link_and_pick():
    st = SessionContextState(
        last_query="英文站最近发稿有哪些",
        last_intent="ask_published",
        last_source_family="published",
        active_entities=["英文站"],
    )
    d1 = conv._try_followup("把链接留下来，我要转发。", st)
    assert d1 is not None and d1.route == "followup"
    assert "链接" in (d1.rewritten_query or "") or "Markdown" in (d1.rewritten_query or "")
    d2 = conv._try_followup("挑一条和硬件或机器人相关的。", st)
    assert d2 is not None and d2.route == "followup"
    assert "英文站" in (d2.rewritten_query or "")


def test_sticky_rewrite_they_deixis_pins_session_people(monkeypatch):
    """「他们在和谁对接」应钉上轮全名，不能空指代去砸 CRM。"""
    st = SessionContextState(
        last_query="万老师和郭老师最近有什么动态吗",
        last_intent="ask_published",
        last_source_family="published",
        active_entities=["万东峰", "郭冀昂"],
    )
    monkeypatch.setattr(
        "app.agent.person_resolve.filter_known_people",
        lambda names, **kw: [n for n in (names or []) if n in ("万东峰", "郭冀昂")],
    )
    out, meta = conv.sticky_rewrite("分别说一下他们在和谁对接吧", st)
    assert meta.get("sticky") is True
    assert meta.get("reason") == "they_deixis_people"
    assert "万东峰" in out and "郭冀昂" in out
    assert "CRM" in out or "全名" in out


def test_sticky_rewrite_about_topic_followup():
    st = SessionContextState(
        last_query="我想了解所有发生的和我相关的事情",
        last_intent="ask_published",
        last_source_family="published",
        active_entities=["杜锦涛"],
    )
    out, meta = conv.sticky_rewrite("关于技术的", st)
    assert meta.get("sticky") is True
    assert meta.get("reason") == "about_topic_followup"
    assert "技术" in out
    assert "和我相关" in out or "承接" in out
