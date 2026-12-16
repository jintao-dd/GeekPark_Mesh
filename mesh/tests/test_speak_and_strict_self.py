"""纯情绪 speak 硬闸 + 本人收窄材料过滤。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import llm
from app.agent.supervisor import mouth, plan
from app.agent.supervisor.types import TieredEnvelope


def test_looks_like_pure_speak():
    assert plan.looks_like_pure_speak("今天好累啊")
    assert plan.looks_like_pure_speak("不想上班了")
    assert plan.looks_like_pure_speak("嗯嗯")
    assert plan.looks_like_pure_speak("哈哈")
    assert not plan.looks_like_pure_speak("最近和我相关的事")
    assert not plan.looks_like_pure_speak("公司最近有什么项目")


def test_self_scope_sticky_covers_execution_narrow():
    from app.agent.supervisor.workers import _SELF_SCOPE_RE

    assert _SELF_SCOPE_RE.search("只要我执行的就行")
    assert _SELF_SCOPE_RE.search("只说和我相关的")
    assert plan.sticky_self_retrieve_scope("只要我执行", "company") == "self"


def test_wants_strict_self():
    assert mouth.wants_strict_self("只说和我相关的就行")
    assert mouth.wants_strict_self("我说的是你只需要告诉我需要执行的事情就行")
    assert mouth.wants_strict_self("只发给我和我相关的就行")
    assert not mouth.wants_strict_self("最近公司有什么大事")


def test_filter_published_to_asker_keeps_named_lines():
    snip = (
        "### 已上线周报\n"
        "- 杜锦涛：AI agent 发布说明\n"
        "- 嘉宾海报模板优先级最高\n"
        "- 锦涛对接英文站\n"
    )
    out = mouth._filter_published_to_asker(snip, ["杜锦涛", "锦涛"])
    assert "AI agent" in out
    assert "英文站" in out
    assert "嘉宾海报" not in out


def test_mark_length_cut():
    assert "已截断" in llm.mark_length_cut("说到一半的句子", "length")
    assert llm.mark_length_cut("完整。", "stop") == "完整。"
    assert llm.mark_length_cut("已经…（已截断）", "length").count("已截断") == 1


def test_materials_block_strict_self_drops_旁观():
    env = TieredEnvelope(
        step_id="s1",
        worker="ask",
        tool="ask.published",
        ok=True,
        tier="published",
        text=(
            "### 已上线周报\n"
            "- 杜锦涛拟写 AI agent 发布说明\n"
            "- 视频播客 case study 转给赵思琪\n"
        ),
        payload={},
    )
    out = mouth.materials_block(
        [env],
        planned_tools=["ask.published"],
        strict_self_asker="杜锦涛",
        strict_self_keys=["杜锦涛"],
    )
    assert "AI agent" in out
    assert "case study" not in out
