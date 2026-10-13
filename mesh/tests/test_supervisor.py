"""MeshSupervisor — global assign/supervise + workers."""
from __future__ import annotations

import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agent import session_state as sstore
from app.agent import supervisor
from app.agent.models import (
    AgentContext,
    IdentityResult,
    IssueRef,
    PermissionDecision,
    ToolResult,
)
from app.agent.supervisor import plan as planmod
from app.agent.supervisor import workers


def setup_function():
    sstore.reset_for_tests()


def test_resolve_worker_org_vs_research():
    assert workers.resolve_worker("feishu.search", {"resource_type": "group"}) == "org"
    assert workers.resolve_worker("feishu.search", {"resource_type": "doc"}) == "research"
    assert workers.resolve_worker("ask.published", {}) == "published"
    assert workers.resolve_worker("feishu.calendar.list", {}) == "calendar"


def test_supervisor_complex_work_path():
    st = sstore.SessionContextState()
    ident = IdentityResult(
        status="bound",
        feishu_open_id="ou_x",
        primary_team="编辑部",
        display_hint="小王",
    )
    perm = PermissionDecision(
        agent_access=True,
        tool_acl=["ask.published", "feishu.search", "feishu.calendar.list"],
        data_visibility={"published_only": True},
        query_scope={"mode": "all_published"},
    )
    ctx = AgentContext(
        scope_key="t",
        channel="feishu_dm",
        issue_ref=IssueRef(mode="latest_published", slug="2026-09-08"),
        text="",
    )
    calls: list[str] = []

    def fake_invoke(tool, con, identity, permission, context, args):
        calls.append(tool)
        tier = "published" if tool.startswith("ask.") else "feishu_live"
        return ToolResult(
            ok=True,
            tool_id=tool,
            payload={
                "source_tier": tier,
                "text": f"mock hit for {tool}",
                "items": [{"title": f"mock:{tool}", "snippet": "ok"}],
            },
        )

    def fake_render(result, intent, status):
        return (f"- {getattr(result, 'payload', {}).get('text') or 'hit'}", [], [])

    def fake_call(system, user, max_tokens=4000, json_mode=False, task="default"):
        if json_mode:
            return {
                "mode": "work",
                "band": "complex",
                "goal": "群成员日历周报",
                "steps": [
                    {
                        "id": "s1",
                        "tool": "feishu.search",
                        "args": {"resource_type": "group"},
                    },
                    {
                        "id": "s2",
                        "tool": "feishu.search",
                        "args": {"resource_type": "member"},
                        "depends_on": ["s1"],
                    },
                    {
                        "id": "s3",
                        "tool": "ask.published",
                        "args": {"query": "近期协作"},
                        "parallel_group": "fanout",
                    },
                    {
                        "id": "s4",
                        "tool": "feishu.calendar.list",
                        "args": {},
                        "parallel_group": "fanout",
                    },
                ],
            }
        if "分桶材料" in (user or "") or "完整原话" in (user or ""):
            return (
                "**我查到的**\n"
                "飞书侧有群与成员；周报侧见材料。\n\n"
                "**我的判断**\n"
                "先盯交叉项。"
            )
        return "闲聊兜底"

    q = "帮我看看我能进哪些群、群里有谁、他们日历怎样，再关联近两期周报里相关的事，哪些值得盯"
    with mock.patch("app.llm.call", side_effect=fake_call):
        with mock.patch("app.llm.model_for_task", return_value="mock"):
            out = supervisor.handle_turn(
                con=None,
                user_text=q,
                identity=ident,
                permission=perm,
                context=ctx,
                session=st,
                invoke_tool=fake_invoke,
                render_tool_result=fake_render,
            )
    assert out.trace.get("supervisor") is True
    assert out.action == "ask"
    assert calls
    assert "feishu.search" in calls
    assert "ask.published" in calls
    # 成文可能经 sanitize 去掉「我查到的」套话；以可读正文为准
    assert out.text and len((out.text or "").strip()) > 8
    assert out.progress
    assert out.payload.get("supervised") is True


def test_supervisor_speak_path():
    st = sstore.SessionContextState()
    ident = IdentityResult(status="bound", primary_team="编辑部", display_hint="小王")
    perm = PermissionDecision(
        agent_access=True,
        tool_acl=["ask.published"],
        data_visibility={"published_only": True},
        query_scope={"mode": "all_published"},
    )
    ctx = AgentContext(
        scope_key="t",
        channel="feishu_dm",
        issue_ref=IssueRef(mode="latest_published", slug="2026-09-08"),
        text="",
    )

    def fake_call(system, user, max_tokens=4000, json_mode=False, task="default"):
        if json_mode:
            return {"mode": "speak", "band": "simple", "goal": "闲聊", "steps": []}
        return "懂，这种日子是挺磨人。"

    with mock.patch("app.llm.call", side_effect=fake_call):
        with mock.patch("app.llm.model_for_task", return_value="mock"):
            out = supervisor.handle_turn(
                con=None,
                user_text="哈哈今天忙死了",
                identity=ident,
                permission=perm,
                context=ctx,
                session=st,
                invoke_tool=lambda *a, **k: None,
                render_tool_result=lambda *a, **k: ("", [], []),
            )
    assert out.action == "speak"
    assert "磨人" in out.text
    assert "action" not in out.text


def test_plan_rejects_write_in_steps():
    steps = planmod._normalize_steps(
        [
            {"id": "s1", "tool": "feishu.doc.create", "args": {"title": "x"}},
            {"id": "s2", "tool": "ask.published", "args": {"query": "x"}},
        ],
        goal="建文档",
    )
    assert len(steps) == 1
    assert steps[0].tool == "ask.published"


def test_enrich_about_me_query_uses_identity():
    from app.agent.supervisor.types import PlanStep

    ident = IdentityResult(
        status="bound",
        feishu_open_id="ou_x",
        primary_team="编辑部",
        display_hint="杜锦涛",
    )
    step = PlanStep(
        id="s1",
        worker="published",
        tool="ask.published",
        args={"query": "列出最近周报和我有关的内容"},
    )
    args = workers.enrich_args(
        step,
        identity=ident,
        context=None,
        user_text="列出最近周报和我有关的内容",
    )
    assert args["query"] == "列出最近周报和我有关的内容"
    assert "杜锦涛" in (args.get("person_names") or [])


def test_enrich_ask_push_does_not_pin_asker_on_default():
    """推送同题应对齐召回：default scope 不把收件人姓名灌进 person_names。"""
    from app.agent.supervisor.types import PlanStep

    class Ctx:
        channel = "push"

    ident = IdentityResult(
        status="bound",
        display_hint="张山山",
        primary_team="品牌创意团队",
        channel="push",
    )
    step = PlanStep(
        id="s1",
        worker="published",
        tool="ask.published",
        args={"query": "除了总裁办之外多团队接触"},
    )
    args = workers.enrich_args(
        step,
        identity=ident,
        context=Ctx(),
        user_text="除了总裁办之外多团队接触",
    )
    assert "张山山" not in (args.get("person_names") or [])


def test_enrich_ask_dm_default_does_not_pin_asker():
    """DM 话题问（default）不钉提问者，避免人名 FTS 挤掉主题召回。"""
    from app.agent.supervisor.types import PlanStep

    class Ctx:
        channel = "feishu_dm"

    step = PlanStep(
        id="s1",
        worker="published",
        tool="ask.published",
        args={"query": "我们英文站都发了什么文章"},
    )
    args = workers.enrich_args(
        step,
        identity=IdentityResult(
            status="bound",
            display_hint="杜锦涛",
            primary_team="品牌创意团队",
            channel="feishu_dm",
        ),
        context=Ctx(),
        user_text="我们英文站都发了什么文章",
    )
    assert "杜锦涛" not in (args.get("person_names") or [])


def test_enrich_no_article_list_fagao_injection():
    """Batch0：已删发稿清单特判——不再硬补「发稿」，default 也不钉提问者。"""
    from app.agent.supervisor.types import PlanStep, TieredEnvelope

    class Ctx:
        channel = "feishu_dm"

    prior = [
        TieredEnvelope(
            step_id="p0",
            worker="org",
            ok=True,
            tool="feishu.search",
            tier="feishu_live",
            text="x",
            payload={"person_names": ["张三", "李四"]},
        )
    ]
    step = PlanStep(
        id="s1",
        worker="published",
        tool="ask.published",
        args={"query": "我们最近发了什么文章？有具体链接吗"},
    )
    args = workers.enrich_args(
        step,
        identity=IdentityResult(
            status="bound",
            display_hint="杜锦涛",
            primary_team="品牌创意团队",
            channel="feishu_dm",
        ),
        context=Ctx(),
        prior=prior,
        user_text="我们最近发了什么文章？有具体链接吗",
    )
    names = args.get("person_names") or []
    # default：不钉提问者、不灌 prior 人名、不硬补发稿
    assert "杜锦涛" not in names
    assert "张三" not in names
    assert "李四" not in names
    assert "发稿" not in (args.get("query") or "")


def test_retrieve_scope_field_overrides_question_shape():
    """Batch2：ask 步骤只认 retrieve_scope 字段；company 即使问句像团队也不灌队。"""
    from app.agent.supervisor import plan as planmod
    from app.agent.supervisor.types import PlanStep

    class Ctx:
        channel = "feishu_dm"

    step = PlanStep(
        id="s1",
        worker="published",
        tool="ask.published",
        args={
            "query": "我们团队最近发了什么文章",
            "retrieve_scope": "company",
            "need_urls": True,
        },
    )
    args = workers.enrich_args(
        step,
        identity=IdentityResult(
            status="bound",
            display_hint="杜锦涛",
            primary_team="品牌创意团队",
            channel="feishu_dm",
        ),
        context=Ctx(),
        user_text="我们团队最近发了什么文章",
    )
    # company → default person_scope：不钉提问者、不扩队友
    assert "杜锦涛" not in (args.get("person_names") or [])
    assert args.get("need_urls") is True
    assert planmod.normalize_retrieve_scope("followup") == "followup"
    stamped = planmod.stamp_intent_on_steps(
        [PlanStep(id="a", worker="published", tool="ask.published", args={"query": "x"})],
        retrieve_scope="entity",
        need_urls=False,
    )
    assert stamped[0].args["retrieve_scope"] == "entity"


def test_enrich_user_without_open_id_rewrites_directory():
    from app.agent.supervisor.types import PlanStep

    step = PlanStep(
        id="s1",
        worker="org",
        tool="feishu.search",
        args={"resource_type": "user", "query": "张三"},
    )
    args = workers.enrich_args(
        step,
        identity=IdentityResult(status="bound", display_hint="小王"),
        context=None,
        user_text="查张三",
    )
    assert args["resource_type"] == "directory"
    assert "张三" in (args.get("keyword") or args.get("query") or "")


def test_enrich_ask_with_prior_member_names():
    """named scope：prior 人名可扩召回；default 主题问不灌。"""
    from app.agent.supervisor.types import PlanStep, TieredEnvelope

    prior = [
        TieredEnvelope(
            step_id="m1",
            worker="org",
            tool="feishu.search",
            ok=True,
            tier="feishu_live",
            text="- 杜锦涛\n- 张山山",
            payload={"person_names": ["杜锦涛", "张山山", "彭康林"]},
        )
    ]
    step = PlanStep(
        id="s_ask",
        worker="published",
        tool="ask.published",
        args={"query": "近期周报"},
    )
    # default：不灌 prior
    args_default = workers.enrich_args(
        step,
        identity=IdentityResult(status="bound", display_hint="小王"),
        context=None,
        prior=prior,
        user_text="关联这些人的周报",
    )
    assert args_default["query"] == "近期周报"
    assert "杜锦涛" not in (args_default.get("person_names") or [])

    # named：resolved 触发 named，允许 prior 扩召回
    args_named = workers.enrich_args(
        step,
        identity=IdentityResult(status="bound", display_hint="小王"),
        context=None,
        prior=prior,
        user_text="关联这些人的周报",
        resolved_names=["杜锦涛"],
    )
    assert "杜锦涛" in (args_named.get("person_names") or [])
    assert "张山山" in (args_named.get("person_names") or [])


def test_mouth_strips_open_ids():
    from app.agent.supervisor import mouth

    cleaned = mouth._clean_snippet(
        "（组织/群）- 杜锦涛 — ou_fd65363b8ed1e5ddb93dd56e86a35b9b\n"
        "- CCC技术组 oc_788f30e4deab02247b1a524629c5b387"
    )
    assert "ou_" not in cleaned
    assert "oc_" not in cleaned
    assert "杜锦涛" in cleaned


def test_mouth_system_keeps_biz_team_people_despite_weekly_bucket():
    from app.agent.supervisor import mouth

    assert "业务队" in mouth._SYNTH_SYSTEM
    assert "硅谷 BD" in mouth._SYNTH_SYSTEM
    assert "赵思琪" in mouth._SYNTH_SYSTEM
    # Batch1：我们按 scope 投影，不写死=主队
    assert "不要写死" in mouth._SYNTH_SYSTEM or "不要默认绑" in mouth._SYNTH_SYSTEM


def test_mouth_max_tokens_capped():
    from app.agent.supervisor import mouth

    assert mouth._mouth_max_tokens() <= 2000
    assert mouth._mouth_max_tokens() >= 400


def test_enrich_ask_includes_biz_team_teammates(monkeypatch):
    from app.agent.supervisor import workers
    from app.agent.supervisor.types import PlanStep
    from app.agent.models import IdentityResult

    def fake_our_team(team, *, limit=24):
        return (["赵思琪", "Sean Shen", "胡清远", "杜锦涛"][:limit], team)

    monkeypatch.setattr(
        "app.agent.feishu_hands.org_directory.our_team_members",
        fake_our_team,
    )
    step = PlanStep(
        id="s1",
        worker="published",
        tool="ask.published",
        args={"query": "最近周报有和我们团队相关的？"},
    )
    args = workers.enrich_args(
        step,
        identity=IdentityResult(
            status="bound",
            feishu_open_id="ou_x",
            primary_team="品牌创意团队",
            display_hint="杜锦涛",
        ),
        context=None,
        user_text="最近周报有和我们团队相关的？",
    )
    q = args["query"]
    names = args.get("person_names") or []
    assert q == "最近周报有和我们团队相关的？"
    assert "赵思琪" in names
    assert "Sean Shen" in names
    assert "【检索线索" not in q
    assert "一律算「我们团队相关」" not in q


def test_enrich_prefers_planner_query_over_raw_utterance():
    """Planner 按工作记忆改写的检索词优先；原话不得覆盖它。"""
    from app.agent.supervisor import workers
    from app.agent.supervisor.types import PlanStep
    from app.agent.models import IdentityResult

    step = PlanStep(
        id="s1",
        worker="published",
        tool="ask.published",
        args={"query": "杜锦涛 最近进展"},
    )
    args = workers.enrich_args(
        step,
        identity=IdentityResult(status="bound", display_hint="杜锦涛"),
        context=None,
        user_text="他后来呢",
    )
    assert args["query"] == "杜锦涛 最近进展"
    assert args["q"].startswith("杜锦涛 最近进展")
    assert "【检索线索" in args["q"]
    assert "他后来呢" in args["q"]


def test_enrich_falls_back_to_utterance_when_planner_empty():
    from app.agent.supervisor import workers
    from app.agent.supervisor.types import PlanStep
    from app.agent.models import IdentityResult

    step = PlanStep(
        id="s1",
        worker="published",
        tool="ask.published",
        args={},
    )
    args = workers.enrich_args(
        step,
        identity=IdentityResult(status="bound", display_hint="杜锦涛"),
        context=None,
        user_text="最近谁在跟进具身智能",
    )
    assert args["query"] == "最近谁在跟进具身智能"


def test_mouth_history_block_renders_recent_turns():
    from app.agent.supervisor import mouth
    from app.agent.session_state import SessionContextState

    st = SessionContextState(session_key="dm:ou_x")
    st.recent_turns = [
        {"role": "user", "text": "杜锦涛最近怎么样"},
        {"role": "assistant", "text": "他在推具身智能这条线。"},
    ]
    block = mouth._history_block(st)
    assert "此前对话" in block
    assert "杜锦涛最近怎么样" in block
    assert "不是事实来源" in block
    assert mouth._history_block(None) == ""


def test_mouth_history_block_drops_assistant_on_company_scope():
    """Batch4：company 换题不把上轮 Mesh 答法强绑进本轮。"""
    from app.agent.supervisor import mouth
    from app.agent.session_state import SessionContextState

    st = SessionContextState(session_key="dm:ou_x")
    st.recent_turns = [
        {"role": "user", "text": "我们团队最近做什么"},
        {"role": "assistant", "text": "品牌创意在推三个片子。"},
        {"role": "user", "text": "英文站发了什么"},
    ]
    block = mouth._history_block(st, retrieve_scope="company")
    assert "英文站发了什么" in block or "我们团队最近做什么" in block
    assert "品牌创意在推三个片子" not in block
    assert "话题可能已切换" in block


def test_enrich_about_me_skips_teammate_dump(monkeypatch):
    from app.agent.supervisor import workers
    from app.agent.supervisor.types import PlanStep
    from app.agent.models import IdentityResult

    monkeypatch.setattr(
        "app.agent.feishu_hands.org_directory.our_team_members",
        lambda *a, **k: (["赵思琪", "Sean Shen", "胡清远"], "品牌创意团队"),
    )
    step = PlanStep(
        id="s1",
        worker="published",
        tool="ask.published",
        args={"query": "列出最近周报和我有关的内容"},
    )
    args = workers.enrich_args(
        step,
        identity=IdentityResult(
            status="bound",
            primary_team="品牌创意团队",
            display_hint="杜锦涛",
        ),
        context=None,
        user_text="列出最近周报和我有关的内容",
    )
    names = args.get("person_names") or []
    assert names == ["杜锦涛"]
    assert "赵思琪" not in names


def test_enrich_named_colleague_skips_asker():
    from app.agent.supervisor.types import PlanStep

    step = PlanStep(
        id="s1",
        worker="published",
        tool="ask.published",
        args={"query": "思琪最近在忙什么？"},
    )
    args = workers.enrich_args(
        step,
        identity=IdentityResult(
            status="bound",
            primary_team="品牌创意团队",
            display_hint="杜锦涛",
        ),
        context=None,
        user_text="思琪最近在忙什么？",
        resolved_names=["赵思琪"],
    )
    names = args.get("person_names") or []
    assert "赵思琪" in names
    assert "杜锦涛" not in names


def test_strip_calendar_unless_asked_progress():
    from app.agent.supervisor.types import PlanStep

    steps = [
        PlanStep(id="a", worker="published", tool="ask.published", args={"query": "进展"}),
        PlanStep(id="b", worker="calendar", tool="feishu.calendar.list", args={}),
        PlanStep(
            id="c",
            worker="org",
            tool="feishu.search",
            args={"resource_type": "calendar"},
            depends_on=["b"],
        ),
    ]
    kept = planmod.strip_calendar_unless_asked(steps, "最近有什么进展")
    assert [s.tool for s in kept] == ["ask.published"]
    kept2 = planmod.strip_calendar_unless_asked(steps, "这周我日历上忙不忙")
    assert len(kept2) == 3


def test_parse_acting_team_commercial_roleplay():
    assert planmod.parse_acting_team(
        "作为商业化团队的你，过去这段时间极客公园有哪些可能要关注的人或事？"
    ) == "商业化团队"
    assert planmod.parse_acting_team(
        "你看清楚我的问题了吗？我说做为商业化的你应该关注的"
    ) == "商业化团队"
    assert planmod.parse_acting_team("硅谷团队最近在做什么？") == ""


def test_normalize_crm_steps_trusts_planner_mode():
    from app.agent.supervisor.types import PlanStep

    # planner 决定走 cross：保留 ask.published 作周报分栏；cross 子字段兜底
    steps = [
        PlanStep(id="a", worker="published", tool="ask.published", args={"query": "关注"}),
        PlanStep(
            id="b",
            worker="crm",
            tool="crm.search",
            args={"query": "其它团队是否同时接触", "mode": "cross"},
        ),
    ]
    kept = planmod.normalize_crm_steps(steps)
    assert [s.tool for s in kept] == ["ask.published", "crm.search"]
    crm = kept[1]
    assert crm.args["mode"] == "cross"
    assert crm.args.get("cross_op") == "both"
    assert crm.args.get("entity_kind") == "person"

    # planner 决定 stats：剥 ask.published，防脚注把计数混成周报
    steps_stats = [
        PlanStep(id="a", worker="published", tool="ask.published", args={"query": "多少人"}),
        PlanStep(
            id="b",
            worker="crm",
            tool="crm.search",
            args={"query": "接触了多少人", "mode": "stats", "metric": "people_touched"},
        ),
    ]
    kept_stats = planmod.normalize_crm_steps(steps_stats)
    assert [s.tool for s in kept_stats] == ["crm.search"]

    # planner 决定普通检索：不剥 ask.published，保留原意图
    steps2 = [
        PlanStep(id="a", worker="published", tool="ask.published", args={"query": "关注"}),
        PlanStep(id="b", worker="crm", tool="crm.search", args={"query": "赵思琪", "mode": "auto"}),
    ]
    kept2 = planmod.normalize_crm_steps(steps2)
    assert [s.tool for s in kept2] == ["ask.published", "crm.search"]


def test_crm_evidence_hint_soft_signal():
    # 找创业者 / 新加坡初创 → 应提示 CRM 证据
    assert planmod.crm_evidence_hint("我想找出来10个关于AI硬件相关的创业者")
    assert planmod.crm_evidence_hint(
        "有没有接触融资B轮以上的与AI硬件相关的base在新加坡的初创公司？"
    )
    # 纯队内集合 → 不提示
    assert not planmod.crm_evidence_hint("投资团队和商业化共同关注")
    # 点名 CRM → 提示
    assert planmod.crm_evidence_hint("你查查硅谷 CRM")
    # 内部品牌创意题 → 不提示（避免灌 CRM）
    assert not planmod.crm_evidence_hint(
        "除了品牌创意部门之外，其它任何团队的信息或讨论记录中出现了与“设计”相关的信息？"
    )
    assert not planmod.crm_evidence_hint(
        "是否有同事提及了新的公司季度或年度项目？其中可能与品牌创意相关的信息有哪些？"
    )
    # 公司内部总览 / 谁在跟什么 → 不灌 CRM
    assert not planmod.crm_evidence_hint("我们公司里谁在跟什么")
    assert not planmod.crm_evidence_hint("想了解一下近期公司发生的比较重要的事情")
    assert not planmod.crm_evidence_hint("我问的是整个公司")


def test_strip_crm_for_company_internal_overview():
    """宽召回：company 题不再剥 CRM，多源进池由成文排序。"""
    from app.agent.supervisor.types import PlanStep

    q = "我们公司里谁在跟什么"
    steps = [
        PlanStep(id="s1", worker="published", tool="ask.published", args={"query": q}),
        PlanStep(
            id="s2",
            worker="crm",
            tool="crm.search",
            args={"query": q, "mode": "recent"},
        ),
    ]
    out = planmod.strip_crm_for_company_internal(
        steps, retrieve_scope="company", user_text=q
    )
    assert [s.tool for s in out] == ["ask.published", "crm.search"]
    q2 = "硅谷 CRM 里最近跟进了哪些创业者"
    steps2 = [
        PlanStep(id="s1", worker="crm", tool="crm.search", args={"query": q2, "mode": "recent"}),
    ]
    out2 = planmod.strip_crm_for_company_internal(
        steps2, retrieve_scope="company", user_text=q2
    )
    assert [s.tool for s in out2] == ["crm.search"]


def test_ensure_crm_evidence_steps_injects_for_startup_query():
    from app.agent.supervisor.types import PlanStep

    q = (
        "近编辑部或其他团队有没有接触融资B轮以上的与AI硬件相关的"
        "base在新加坡的初创公司？"
    )
    # planner 漏了 CRM，只给了周报
    steps = [
        PlanStep(id="s1", worker="published", tool="ask.published", args={"query": q[:80]}),
    ]
    out, info = planmod.ensure_crm_evidence_steps(steps, q)
    assert info["crm_ensured"] is True
    assert info["mode"] == "cross"
    tools = [s.tool for s in out]
    assert tools[0] == "crm.search"
    assert "ask.published" in tools
    crm = out[0]
    assert crm.args["mode"] == "cross"
    assert crm.args.get("entity_kind") == "company"


def test_ensure_crm_evidence_steps_skips_internal_weekly():
    from app.agent.supervisor.types import PlanStep

    q = "除了品牌创意部门之外，其它任何团队出现了与设计相关的信息？"
    steps = [
        PlanStep(id="s1", worker="published", tool="ask.published", args={"query": q}),
    ]
    out, info = planmod.ensure_crm_evidence_steps(steps, q)
    assert info["crm_ensured"] is False
    assert [s.tool for s in out] == ["ask.published"]


def test_ensure_crm_evidence_steps_adds_ask_for_team_face_crm_only():
    from app.agent.supervisor.types import PlanStep

    q = "编辑部有没有接触融资B轮以上的新加坡AI硬件初创公司？"
    steps = [
        PlanStep(
            id="c1",
            worker="crm",
            tool="crm.search",
            args={"query": q[:80], "mode": "company"},
        ),
    ]
    out, info = planmod.ensure_crm_evidence_steps(steps, q)
    assert info["crm_ensured"] is False
    assert info["ask_ensured"] is True
    assert [s.tool for s in out] == ["crm.search", "ask.published"]


def test_ensure_crm_evidence_steps_idempotent_when_crm_present():
    from app.agent.supervisor.types import PlanStep

    q = "找10个AI硬件相关的创业者"
    steps = [
        PlanStep(
            id="c1",
            worker="crm",
            tool="crm.search",
            args={"query": q, "mode": "person"},
        ),
    ]
    out, info = planmod.ensure_crm_evidence_steps(steps, q)
    assert info["crm_ensured"] is False
    assert info["ask_ensured"] is False  # 无队视角，不硬补周报
    assert [s.tool for s in out] == ["crm.search"]


def test_plan_turn_ensures_crm_when_planner_omits(monkeypatch):
    """LLM 只排了 ask.published 时，人脉强信号题仍补上 crm.search。"""
    import json

    q = (
        "近编辑部或其他团队有没有接触融资B轮以上的与AI硬件相关的"
        "base在新加坡的初创公司？"
    )

    def fake_call(system, user, max_tokens=4000, json_mode=False, task="default"):
        assert json_mode
        return {
            "mode": "work",
            "band": "ordinary",
            "goal": q[:80],
            "steps": [
                {"id": "s1", "tool": "ask.published", "args": {"query": q[:80]}},
            ],
        }

    monkeypatch.setattr("app.llm.call", fake_call)
    monkeypatch.setattr("app.llm.model_for_task", lambda *a, **k: "mock")
    graph, meta = planmod.plan_turn(q)
    tools = [s.tool for s in graph.steps]
    assert "crm.search" in tools
    assert "ask.published" in tools
    assert meta.get("crm_evidence_ensure", {}).get("crm_ensured") is True
    crm = next(s for s in graph.steps if s.tool == "crm.search")
    assert crm.args.get("mode") == "cross"


def test_plan_turn_does_not_ensure_crm_for_design_weekly(monkeypatch):
    q = "除了品牌创意部门之外，其它任何团队出现了与设计相关的信息？"

    def fake_call(system, user, max_tokens=4000, json_mode=False, task="default"):
        return {
            "mode": "work",
            "band": "ordinary",
            "goal": q[:80],
            "steps": [
                {"id": "s1", "tool": "ask.published", "args": {"query": q[:80]}},
            ],
        }

    monkeypatch.setattr("app.llm.call", fake_call)
    monkeypatch.setattr("app.llm.model_for_task", lambda *a, **k: "mock")
    graph, meta = planmod.plan_turn(q)
    assert [s.tool for s in graph.steps] == ["ask.published"]
    assert not meta.get("crm_evidence_ensure")


def test_work_memory_injects_crm_evidence_hint():
    block = planmod.work_memory_block(
        user_text="找10个AI硬件相关的创业者",
    )
    assert "证据提示" in block
    assert "crm.search" in block
    block2 = planmod.work_memory_block(user_text="投资团队和商业化共同关注")
    assert "证据提示" not in block2


def test_strip_directory_unless_roster_asked_focus_question():
    from app.agent.supervisor.types import PlanStep

    steps = [
        PlanStep(id="a", worker="published", tool="ask.published", args={"query": "关注"}),
        PlanStep(
            id="b",
            worker="org",
            tool="feishu.search",
            args={"resource_type": "directory", "keyword": "商业化团队"},
        ),
    ]
    q = "作为商业化团队的你，过去这段时间极客公园有哪些可能要关注的人或事？"
    kept = planmod.strip_directory_unless_roster_asked(steps, q)
    assert [s.tool for s in kept] == ["ask.published"]
    kept2 = planmod.strip_directory_unless_roster_asked(
        steps, "商业化团队都有谁？"
    )
    assert len(kept2) == 2


def test_strip_feishu_unless_live_asked_weekly_question():
    from app.agent.supervisor.types import PlanStep

    steps = [
        PlanStep(id="a", worker="published", tool="ask.published", args={"query": "小宇宙"}),
        PlanStep(
            id="b",
            worker="research",
            tool="feishu.search",
            args={"resource_type": "doc", "query": "小宇宙"},
        ),
        PlanStep(
            id="c",
            worker="research",
            tool="feishu.search",
            args={"resource_type": "wiki", "query": "设计"},
        ),
    ]
    kept = planmod.strip_feishu_unless_live_asked(steps, "小宇宙有什么内容")
    assert [s.tool for s in kept] == ["ask.published"]
    kept2 = planmod.strip_feishu_unless_live_asked(steps, "飞书文档里小宇宙怎么写的")
    assert len(kept2) == 3
    # 无周报主步骤时不剥（纯飞书问）
    only_fs = steps[1:]
    kept3 = planmod.strip_feishu_unless_live_asked(only_fs, "小宇宙有什么内容")
    assert len(kept3) == 2


def test_db_tools_run_serial_not_threadpooled(monkeypatch):
    """同批多个 ask.published 不得共享 con 并行（会空召回）。"""
    import app.agent.supervisor.loop as loopmod
    from app.agent.supervisor.types import PlanStep, TaskGraph

    def _boom(*a, **k):
        raise AssertionError("DB tools must not use ThreadPoolExecutor")

    monkeypatch.setattr(loopmod, "ThreadPoolExecutor", _boom)

    def fake_invoke(tool, con, identity, permission, context, args):
        from app.agent.models import ToolResult

        return ToolResult(
            ok=True,
            tool_id=tool,
            payload={"answer": f"ok:{args.get('query')}", "n_hits": 1},
            evidence_refs=["ev:1"],
        )

    def fake_render(result, intent, status):
        return (str((result.payload or {}).get("answer") or ""), [], list(result.evidence_refs or []))

    graph = TaskGraph(
        goal="英文站",
        mode="work",
        steps=[
            PlanStep(
                id="a",
                worker="published",
                tool="ask.published",
                args={"query": "英文站"},
                parallel_group="fanout",
            ),
            PlanStep(
                id="b",
                worker="published",
                tool="ask.published",
                args={"query": "发文"},
                parallel_group="fanout",
            ),
            PlanStep(
                id="c",
                worker="published",
                tool="ask.published",
                args={"query": "文章"},
                parallel_group="fanout",
            ),
        ],
    )
    envs, tools, *_ = loopmod._execute_graph(
        graph,
        con=None,
        identity=None,
        permission=None,
        context=None,
        invoke_tool=fake_invoke,
        render_tool_result=fake_render,
        user_text="我们英文站都发了什么文章",
    )
    assert tools == ["ask.published", "ask.published", "ask.published"]
    assert len(envs) == 3
    assert all(e.ok and e.evidence_refs for e in envs)


def test_enrich_ask_acting_team_focuses_bucket(monkeypatch):
    from app.agent.supervisor import workers
    from app.agent.supervisor.types import PlanStep
    from app.agent.models import IdentityResult

    monkeypatch.setattr(
        "app.agent.feishu_hands.org_directory.our_team_members",
        lambda team, *, limit=24: (["商业化甲", "商业化乙"][:limit], team),
    )
    step = PlanStep(
        id="s1",
        worker="published",
        tool="ask.published",
        args={"query": "该关注什么"},
    )
    args = workers.enrich_args(
        step,
        identity=IdentityResult(
            status="bound",
            primary_team="品牌创意团队",
            display_hint="杜锦涛",
        ),
        context=None,
        user_text="作为商业化团队的你，过去这段时间极客公园有哪些可能要关注的人或事？",
    )
    assert args.get("team") == "商业化团队"
    assert args.get("apply_team_focus") is True
    # 角色扮演：不钉提问者本人进 person_names
    assert "杜锦涛" not in (args.get("person_names") or [])
    # 检索词应去掉「作为…的你」壳并带视角队
    assert "作为" not in (args.get("query") or "")
    assert "商业化团队" in (args.get("query") or "")


def test_mouth_system_calendar_not_primary_for_progress():
    from app.agent.supervisor import mouth

    assert "日历" in mouth._SYNTH_SYSTEM
    assert "补充" in mouth._SYNTH_SYSTEM


def test_mouth_hides_protocol_noise():
    from app.agent.supervisor import mouth
    from app.agent.supervisor.types import TaskGraph, TieredEnvelope

    cols = mouth.format_columns(
        [
            TieredEnvelope(
                step_id="a",
                worker="published",
                tool="ask.published",
                ok=True,
                tier="published",
                text="[published/published] 周报有一条推进",
            ),
            TieredEnvelope(
                step_id="b",
                worker="org",
                tool="feishu.search",
                ok=False,
                tier="feishu_live",
                error="open_id_required_for_user",
            ),
        ],
        graph=TaskGraph(goal="t", band="complex", mode="work"),
        partial=True,
        budget_hit="",
    )
    assert "published/published" not in cols["FACT"]
    assert "open_id_required" not in cols["FACT"]
    assert "budget=" not in cols["ANALYSIS"]
    assert "通讯录" in cols["FACT"] or "没查全" in cols["FACT"]


def test_supervisor_enabled_default_on(monkeypatch):
    monkeypatch.delenv("MESH_SUPERVISOR", raising=False)
    assert supervisor.supervisor_enabled() is True
    monkeypatch.setenv("MESH_SUPERVISOR", "0")
    assert supervisor.supervisor_enabled() is False


def test_worker_step_keeps_evidence_and_bindings():
    """run_step 必须保留 render_tool_result 的 bindings/evidence（此前被丢弃）。"""
    from app.agent.models import ClaimBinding
    from app.agent.supervisor.types import PlanStep

    def fake_invoke(tool, con, identity, permission, context, args):
        return ToolResult(ok=True, tool_id=tool, payload={"answer": "答", "n_hits": 2})

    def fake_render(result, intent, status):
        b = ClaimBinding(claim="面壁智能", evidence_refs=["item:101"], status="grounded")
        return ("- 面壁智能", [b], ["item:101"])

    env = workers.run_step(
        PlanStep(id="s1", worker="published", tool="ask.published", args={"q": "面壁"}),
        con=None,
        identity=IdentityResult(status="bound", primary_team="编辑部"),
        permission=PermissionDecision(
            agent_access=True,
            tool_acl=["ask.published"],
            data_visibility={"published_only": True},
            query_scope={"mode": "all_published"},
        ),
        context=None,
        invoke_tool=fake_invoke,
        render_tool_result=fake_render,
    )
    assert env.evidence_refs == ["item:101"]
    assert len(env.claim_bindings) == 1
    assert env.claim_bindings[0].status == "grounded"


def test_supervisor_backfills_evidence_on_result(monkeypatch):
    """收尾必须把各 step 证据汇总回填到 SupervisorResult（否则 answer_status 恒 unknown）。"""
    from app.agent.models import ClaimBinding

    st = sstore.SessionContextState()
    ident = IdentityResult(status="bound", feishu_open_id="ou_x", primary_team="编辑部")
    perm = PermissionDecision(
        agent_access=True,
        tool_acl=["ask.published"],
        data_visibility={"published_only": True},
        query_scope={"mode": "all_published"},
    )
    ctx = AgentContext(
        scope_key="t",
        channel="feishu_dm",
        issue_ref=IssueRef(mode="latest_published", slug="2026-09-08"),
        text="",
    )

    def fake_invoke(tool, con, identity, permission, context, args):
        return ToolResult(ok=True, tool_id=tool, payload={"answer": "答"})

    def fake_render(result, intent, status):
        b = ClaimBinding(claim="c", evidence_refs=["item:7"], status="grounded")
        return ("- 答", [b], ["item:7"])

    def fake_call(system, user, max_tokens=4000, json_mode=False, task="default"):
        if json_mode:
            return {
                "mode": "work",
                "band": "ordinary",
                "goal": "周报",
                "steps": [
                    {"id": "s1", "worker": "published", "tool": "ask.published", "args": {"q": "x"}}
                ],
            }
        return "整理好了。"

    monkeypatch.setattr("app.llm.call", fake_call)
    monkeypatch.setattr("app.llm.model_for_task", lambda *a, **k: "mock")
    monkeypatch.setattr(
        "app.agent.supervisor.mouth.synthesize_work",
        lambda *a, **k: ("答", {"llm_used": False}, {"FACT": "x"}),
    )
    out = supervisor.handle_turn(
        con=None,
        user_text="最近周报有什么",
        identity=ident,
        permission=perm,
        context=ctx,
        session=st,
        invoke_tool=fake_invoke,
        render_tool_result=fake_render,
    )
    assert out.evidence_refs == ["item:7"]
    assert len(out.claim_bindings) == 1


def test_progress_callback_emits_during_work(monkeypatch):
    from app.agent.supervisor import progress as progressmod

    seen: list[str] = []
    token = progressmod.set_progress_callback(lambda lab: seen.append(lab))
    try:
        st = sstore.SessionContextState()
        ident = IdentityResult(status="bound", feishu_open_id="ou_x", primary_team="编辑部")
        perm = PermissionDecision(
            agent_access=True,
            tool_acl=["ask.published"],
            data_visibility={"published_only": True},
            query_scope={"mode": "all_published"},
        )
        ctx = AgentContext(
            scope_key="t",
            channel="feishu_dm",
            issue_ref=IssueRef(mode="latest_published", slug="2026-09-08"),
            text="",
        )

        def fake_invoke(tool, con, identity, permission, context, args):
            return ToolResult(
                ok=True,
                tool_id=tool,
                payload={"source_tier": "published", "text": "hit", "items": []},
            )

        def fake_render(result, intent, status):
            return ("- hit", [], [])

        def fake_call(system, user, max_tokens=4000, json_mode=False, task="default"):
            if json_mode:
                return {
                    "mode": "work",
                    "band": "ordinary",
                    "goal": "周报",
                    "steps": [
                        {
                            "id": "s1",
                            "worker": "published",
                            "tool": "ask.published",
                            "args": {"q": "进展"},
                        }
                    ],
                }
            return "整理好了。"

        monkeypatch.setattr("app.llm.call", fake_call)
        monkeypatch.setattr("app.llm.model_for_task", lambda *a, **k: "mock")
        monkeypatch.setattr(
            "app.agent.supervisor.mouth.synthesize_work",
            lambda *a, **k: ("答", {"llm_used": False}, {"FACT": "x"}),
        )
        out = supervisor.handle_turn(
            con=None,
            user_text="最近周报有什么",
            identity=ident,
            permission=perm,
            context=ctx,
            session=st,
            invoke_tool=fake_invoke,
            render_tool_result=fake_render,
        )
        assert out.action == "ask"
        assert any("周报" in p for p in (out.progress or seen))
        assert seen  # callback fired
    finally:
        progressmod.reset_progress_callback(token)

def test_write_gate_prepare_and_confirm_via_writer(monkeypatch):
    from app.agent.supervisor import write_gate
    from app.agent.supervisor.types import TaskGraph

    st = sstore.SessionContextState()
    ident = IdentityResult(status="bound", feishu_open_id="ou_x", primary_team="编辑部")
    perm = PermissionDecision(
        agent_access=True,
        tool_acl=["feishu.doc.create"],
        data_visibility={"published_only": True},
        query_scope={"mode": "all_published"},
    )
    ctx = AgentContext(
        scope_key="t",
        channel="feishu_dm",
        chat_id="oc_chat",
        issue_ref=IssueRef(mode="latest_published", slug="2026-09-08"),
        text="",
    )

    monkeypatch.setattr("app.agent.feishu_hands.hands_enabled", lambda: True)
    monkeypatch.setattr("app.agent.feishu_hands.write_enabled", lambda: True)
    monkeypatch.setattr(
        "app.agent.supervisor.mouth.speak",
        lambda *a, **k: ("文档正文草稿", {"llm_used": False}),
    )

    prep = write_gate.run_write(
        mode="prepare_write",
        graph=TaskGraph(
            goal="写文档",
            mode="prepare_write",
            write_tool="feishu.doc.create",
            write_args={"title": "测试"},
        ),
        con=None,
        user_text="帮我创建飞书文档介绍 Mesh",
        identity=ident,
        permission=perm,
        context=ctx,
        session=st,
        invoke_tool=lambda *a, **k: None,
        render_tool_result=lambda *a, **k: ("", [], []),
    )
    assert prep.trace.get("supervisor_owned_write") is True
    assert st.pending_write and st.pending_write.get("tool") == "feishu.doc.create"
    assert "确认" in (prep.text or "")

    calls: list[str] = []

    def fake_invoke(tool, con, identity, permission, context, args):
        calls.append(tool)
        assert args.get("confirmed") is True
        return ToolResult(
            ok=True,
            tool_id=tool,
            payload={"meta": {"url": "https://example.com/doc"}, "text": "created"},
        )

    def fake_render(result, intent, status):
        return ("文档已创建", [], [])
    
    monkeypatch.setattr(
        "app.agent.supervisor.mouth.speak",
        lambda *a, **k: ("写好了，文档已创建。", {"llm_used": False}),
    )
    conf = write_gate.run_write(
        mode="confirm_write",
        graph=TaskGraph(goal="确认", mode="confirm_write"),
        con=None,
        user_text="确认",
        identity=ident,
        permission=perm,
        context=ctx,
        session=st,
        invoke_tool=fake_invoke,
        render_tool_result=fake_render,
    )
    assert calls == ["feishu.doc.create"]
    assert conf.trace.get("writer_envelope")
    assert st.pending_write is None
    assert "example.com" in (conf.text or "") or "写好了" in (conf.text or "")


def test_thinking_card_shows_progress():
    from app.agent import feishu_cards

    body = feishu_cards.stage_copy(
        query="查一下",
        progress=["正在查组织/群成员", "正在查日历"],
        stage_index=1,
        tick=1,
    )
    assert "组织" in body
    assert "正在：" in body
    assert "\u280b" in body or "\u2819" in body  # Braille spinner frame
    card = feishu_cards.thinking_card(
        query="查一下", stage=1, progress=["正在查已上线周报"]
    )
    assert "周报" in str(card)
    # 无 progress 时按 stage_index 轮播
    body2 = feishu_cards.stage_copy(query="查一下", stage_index=3, tick=0)
    assert "检索" in body2 or "查" in body2

