"""可靠性修复：Worker 透传、去重 KV、推送桥、相关性闸、偏好注入。"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agent import feishu_bot
from app.agent import relevance_gate as rgate
from app.agent import session_state as sstore
from app.agent.colleague_core import apply_user_signal
from app.agent.supervisor import workers as workers_mod
from app.agent.supervisor.types import PlanStep
from app.presets import bridge_push_to_dm_session


def setup_function():
    sstore.reset_for_tests()
    with feishu_bot._DEDUP_LOCK:
        feishu_bot._DEDUP.clear()


def test_worker_payload_passthrough_cross_fields():
    step = PlanStep(
        id="s1",
        worker="crm",
        tool="crm.search",
        args={"query": "交叉", "mode": "cross"},
    )
    tool_result = SimpleNamespace(
        ok=True,
        error="",
        payload={
            "empty": False,
            "source_tier": "crm_prior",
            "mode": "cross",
            "cross_op": "both",
            "crm_metric": "company",
            "n_hits": 21,
            "answer": "交叉命中 21",
            "meta": {"x": 1},
        },
    )

    def fake_invoke(*_a, **_k):
        return tool_result

    def fake_render(*_a, **_k):
        return "交叉命中 21", [], []

    env = workers_mod.run_step(
        step,
        con=None,
        identity=SimpleNamespace(status="bound"),
        permission=None,
        context=None,
        invoke_tool=fake_invoke,
        render_tool_result=fake_render,
        user_text="交叉",
    )
    pl = env.payload or {}
    assert pl.get("mode") == "cross"
    assert pl.get("cross_op") == "both"
    assert pl.get("crm_metric") == "company"
    assert pl.get("n_hits") == 21


def test_dedup_seen_uses_shared_kv():
    store: dict[tuple[str, str], dict] = {}

    def fake_read(kind, key):
        return store.get((kind, key))

    def fake_write(kind, key, payload):
        if payload is None:
            store.pop((kind, key), None)
        else:
            store[(kind, key)] = dict(payload)
        return True

    with mock.patch("app.agent.session_kv.read", side_effect=fake_read):
        with mock.patch("app.agent.session_kv.write", side_effect=fake_write):
            with mock.patch("app.agent.session_kv.purge_expired", return_value=0):
                assert feishu_bot._dedup_seen("msg_test_1") is False
                assert feishu_bot._dedup_seen("msg_test_1") is True
                # 清进程缓存后仍应命中 KV
                with feishu_bot._DEDUP_LOCK:
                    feishu_bot._DEDUP.clear()
                assert feishu_bot._dedup_seen("msg_test_1") is True


def test_bridge_push_to_dm_session():
    bridge_push_to_dm_session(
        open_id="ou_bridge_test",
        question="各团队最近关注了哪些硬件相关话题？",
        answer="样例答复：具身与硬件方向…",
        mesh_user_id=None,
    )
    key = sstore.session_key_of(channel="feishu_dm", feishu_open_id="ou_bridge_test")
    st = sstore.load(key)
    assert "硬件" in (st.last_query or "")
    assert st.last_source_family == "published"
    assert any(t.get("role") == "assistant" for t in (st.recent_turns or []))


def test_colleague_pref_signal():
    st = sstore.SessionContextState()
    apply_user_signal(st, "你说短一点，别那么客服")
    assert "短" in (st.colleague_pref or "") or "少解释" in (st.colleague_pref or "")


def test_relevance_gate_default_broad_passthrough(monkeypatch):
    """默认宁可多给材料，不在 mouth 前硬裁。"""
    assert rgate.gate_mode() == "broad"
    assert rgate.looks_filterish("有没有 base 在新加坡的关于 AI 硬件的公司？")

    materials = "\n".join(
        [
            "### 已上线周报",
            "- 新加坡 AI 硬件创业者 A 本周沟通充电方案",
            "- 本地餐饮团购活动报名截止",
            "- Seeed 开源硬件 maker 破圈",
            "- 社群周末桌游报名",
            "- 机器人基础模型方向新进库",
            "- 办公室空调维修通知",
        ]
    )

    def boom(*_a, **_k):
        raise AssertionError("broad mode must not call LLM gate")

    monkeypatch.setattr("app.llm.call", boom)
    out, meta = rgate.distill_materials(
        "有没有我们正在沟通的 base 在新加坡的关于 AI 硬件的公司？",
        materials,
    )
    assert meta.get("applied") is False
    assert meta.get("reason") == "broad_passthrough"
    assert out == materials


def test_relevance_gate_strict_filterish_and_distill(monkeypatch):
    monkeypatch.setenv("MESH_RELEVANCE_GATE", "strict")
    assert rgate.gate_mode() == "strict"
    assert rgate.looks_filterish("有没有 base 在新加坡的关于 AI 硬件的公司？")
    assert rgate.looks_filterish("各团队最近关注了哪些硬件相关话题？")
    assert not rgate.looks_filterish("英文站发了什么")

    materials = "\n".join(
        [
            "### 已上线周报",
            "- 新加坡 AI 硬件创业者 A 本周沟通充电方案",
            "- 本地餐饮团购活动报名截止",
            "- Seeed 开源硬件 maker 破圈",
            "- 社群周末桌游报名",
            "- 机器人基础模型方向新进库",
            "- 办公室空调维修通知",
        ]
    )

    def fake_call(system, user, **_k):
        return '{"keep":[0,2,4],"uncertain":[1]}'

    monkeypatch.setattr("app.llm.call", fake_call)
    out, meta = rgate.distill_materials(
        "有没有我们正在沟通的 base 在新加坡的关于 AI 硬件的公司？",
        materials,
    )
    assert meta.get("applied") is True
    assert "相关性闸" in out
    assert "新加坡 AI 硬件" in out
    assert meta.get("n_keep") == 3


def test_relevance_gate_strict_lexical_fallback_on_empty_keep(monkeypatch):
    monkeypatch.setenv("MESH_RELEVANCE_GATE", "strict")
    materials = "\n".join(
        [
            "- 新加坡 AI 硬件创业者沟通记录",
            "- 办公室空调维修通知",
            "- Seeed 开源硬件 maker",
            "- 桌游周末报名",
            "- 机器人基础模型方向",
        ]
    )

    def empty_keep(_system, _user, **_k):
        return '{"keep":[],"uncertain":[]}'

    monkeypatch.setattr("app.llm.call", empty_keep)
    out, meta = rgate.distill_materials(
        "有没有 base 在新加坡的关于 AI 硬件的公司？",
        materials,
    )
    assert meta.get("applied") is True
    assert meta.get("lexical_fallback") is True
    assert "新加坡" in out
    assert "空调" not in out or meta.get("n_keep", 0) <= 3
