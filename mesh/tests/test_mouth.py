"""Mouth 成文层：source 诚实性 + latest guard。"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agent.supervisor import mouth
from app.agent.supervisor.types import TaskGraph, TieredEnvelope


def _env(tier: str, text: str, ok: bool = True, payload=None) -> TieredEnvelope:
    return TieredEnvelope(
        step_id="s1",
        worker=tier,
        tool="ask.published" if tier == "published" else "crm.search",
        ok=ok,
        tier=tier,
        text=text,
        payload=payload or {},
    )


def test_materials_block_lists_missing_sources():
    """标注未返回材料的源，防止 LLM 编造「某源没查出」。"""
    env = _env("published", "- 张岩：拟观察进前沿社")
    out = mouth.materials_block([env], planned_tools=["ask.published", "crm.search"])
    assert "### 本轮未返回材料的源" in out
    assert "硅谷 CRM（思琪侧）" in out


def test_materials_block_no_missing_if_no_step():
    """没计划某源时，不标注缺失。"""
    env = _env("published", "- foo")
    out = mouth.materials_block([env], planned_tools=["ask.published"])
    assert "### 本轮未返回材料的源" not in out


def test_materials_block_feishu_auth_not_double_missing():
    """飞书鉴权失败已在 blockers；勿再叠「步骤计划了但无返回」。"""
    from app.agent.supervisor.types import TieredEnvelope

    pub = _env("published", "- 周报条目")
    fs_fail = TieredEnvelope(
        step_id="fs1",
        worker="research",
        tool="feishu.search",
        ok=False,
        tier="feishu_live",
        error="user_auth_required",
    )
    out = mouth.materials_block(
        [pub, fs_fail], planned_tools=["ask.published", "feishu.search"]
    )
    assert "个人飞书授权" in out
    assert "飞书侧：步骤计划了但无返回或返回为空" not in out


def test_dual_crm_published_detection():
    assert not mouth._envelopes_have_dual_crm_published([_env("published", "- 周报条目")])
    assert not mouth._envelopes_have_dual_crm_published(
        [_env("crm_prior", "- CRM 条目")]
    )
    assert mouth._envelopes_have_dual_crm_published(
        [
            _env("published", "- 周报：编辑部接触 Foo"),
            _env("crm_prior", "- CRM：Foo 为新加坡 AI 硬件 B 轮"),
        ]
    )


def test_crm_materials_detection():
    assert not mouth._envelopes_have_crm_materials([_env("published", "- 周报条目")])
    assert not mouth._envelopes_have_crm_materials(
        [_env("crm_prior", "", payload={"empty": True})]
    )
    assert mouth._envelopes_have_crm_materials(
        [_env("crm_prior", "- 2026-10-14 · 活动 · Eric Zhang")]
    )


def test_synthesize_work_crm_comms_contract(monkeypatch):
    """有 CRM 材料时注入对照成文契约，并放宽 rich token。"""
    seen: dict[str, Any] = {}

    def fake_llm(system, user, *, max_tokens=4000, json_mode=False, task="default"):
        seen["system"] = system
        seen["user"] = user
        seen["max_tokens"] = max_tokens
        return (
            "最新：10/14 见 Eric Zhang（展位）。\n"
            "- Eric Zhang | 活动 | 约 Converge.AI 专访\n"
            "- Leo Y. Liu | DM | 投融资/内容合作"
        )

    monkeypatch.setattr("app.llm.call", fake_llm)
    monkeypatch.setattr("app.llm.model_for_task", lambda *a, **k: "mock")

    text, meta, _ = mouth.synthesize_work(
        "思琪最近沟通了哪些人？对公司有价值吗",
        [
            _env(
                "crm_prior",
                "- 2026-10-14 · 活动 · Eric Zhang：Converge.AI GTM，约专访\n"
                "- 2026-10-14 · DM · Leo Y. Liu：投融资+内容合作",
            )
        ],
        graph=TaskGraph(goal="思琪最近沟通", mode="work"),
    )
    assert meta.get("crm_comms") is True
    assert "CRM / 沟通对照成文" in seen["system"]
    assert "先最新" in seen["system"]
    assert "禁止改写成" in seen["system"] or "完整纪要" in seen["system"]
    assert "禁止" in seen["system"] and "用户" in seen["system"]  # 纠错不甩锅
    assert "CRM 对照" in seen["user"]
    assert seen["max_tokens"] >= 2200  # rich 预算
    assert "Eric Zhang" in text


def test_synthesize_work_crm_comms_with_dual(monkeypatch):
    """双源 + CRM：分栏提示与对照契约同时生效。"""
    seen: dict[str, str] = {}

    def fake_llm(system, user, *, max_tokens=4000, json_mode=False, task="default"):
        seen["system"] = system
        seen["user"] = user
        return "【人脉库】Eric\n【各队周报】编辑部提过相关"

    monkeypatch.setattr("app.llm.call", fake_llm)
    monkeypatch.setattr("app.llm.model_for_task", lambda *a, **k: "mock")

    _, meta, _ = mouth.synthesize_work(
        "思琪和编辑部最近接触了谁",
        [
            _env("published", "- 周报：编辑部接触过相关选题"),
            _env("crm_prior", "- 2026-10-14 · Eric Zhang 展位"),
        ],
        graph=TaskGraph(goal="g", mode="work"),
    )
    assert meta.get("dual_crm_published") is True
    assert meta.get("crm_comms") is True
    assert "分栏" in seen["system"] or "【人脉库】" in seen["system"]
    assert "CRM / 沟通对照成文" in seen["system"]
    assert "人脉侧先最新" in seen["user"] or "先最新" in seen["user"]


def test_format_columns_separates_crm_bucket():
    cols = mouth.format_columns(
        [
            _env("published", "- 周报侧 Foo"),
            _env("crm_prior", "- 人脉侧 Foo B轮"),
        ],
        graph=TaskGraph(goal="g", mode="work"),
        partial=False,
        budget_hit="",
    )
    fact = cols.get("FACT") or ""
    assert "【已上线周报】" in fact
    assert "【人脉库】" in fact


def test_synthesize_work_sets_dual_meta(monkeypatch):
    def fake_llm(system, user, *, max_tokens=4000, json_mode=False, task="default"):
        assert "人脉库" in system or "分栏" in system or "【人脉库】" in user or "分栏" in user
        return "【人脉库】Foo\n【各队周报】编辑部提过 Foo"

    monkeypatch.setattr("app.llm.call", fake_llm)
    monkeypatch.setattr("app.llm.model_for_task", lambda *a, **k: "mock")

    text, meta, _ = mouth.synthesize_work(
        "编辑部有没有接触新加坡AI硬件初创？",
        [
            _env("published", "- 编辑部周报提到 Foo 硬件"),
            _env("crm_prior", "- Foo：新加坡，AI 硬件，B 轮"),
        ],
        graph=TaskGraph(goal="g", mode="work"),
    )
    assert meta.get("dual_crm_published") is True
    assert meta.get("crm_cross") is False
    assert "Foo" in text


def test_latest_guard_triggers_on_negative_answer(monkeypatch):
    """问最新 + 答案写没有 + evidence 非空 → 触发重抽。"""
    calls: list[tuple[str, str]] = []

    def fake_llm(system, user, *, max_tokens=4000, json_mode=False, task="default"):
        calls.append((system, user))
        if len(calls) == 1:
            return "Notta.ai 没有最新动态。"
        return "Notta.ai 张岩拟观察进前沿社（2026-09-15），这是最新动态。"

    monkeypatch.setattr("app.llm.call", fake_llm)
    monkeypatch.setattr("app.llm.model_for_task", lambda *a, **k: "mock")

    text, meta, _ = mouth.synthesize_work(
        user_text="Notta.ai 的最新消息",
        envelopes=[_env("published", "- Notta.ai 创始人张岩拟观察进前沿社（2026-09-15）")],
        graph=TaskGraph(goal="Notta.ai 的最新消息", mode="work"),
    )
    assert len(calls) == 2, "应触发一次重抽"
    assert "硬性纠偏" in calls[1][0]
    assert "拟观察进前沿社" in text
    assert meta.get("source") == "llm_mouth_retry_latest"


def test_latest_guard_falls_back_when_retry_still_negative(monkeypatch):
    """重抽仍然是否定答案，则回落规则分栏（规则分栏会列出证据）。"""
    def fake_llm(system, user, *, max_tokens=4000, json_mode=False, task="default"):
        return "没有最新消息。"

    monkeypatch.setattr("app.llm.call", fake_llm)
    monkeypatch.setattr("app.llm.model_for_task", lambda *a, **k: "mock")

    text, meta, _ = mouth.synthesize_work(
        user_text="Notta.ai 的最新消息",
        envelopes=[_env("published", "- Notta.ai 创始人张岩拟观察进前沿社")],
        graph=TaskGraph(goal="Notta.ai 的最新消息", mode="work"),
    )
    assert "张岩" in text  # 规则分栏会保留证据
    assert meta.get("source") == "rule_columns_latest_guard"


def test_latest_guard_not_triggered_for_non_latest_question(monkeypatch):
    """非最新类问题且否定话术不够「假空」特征时，不触发 guard。"""
    calls: list[tuple[str, str]] = []

    def fake_llm(system, user, *, max_tokens=4000, json_mode=False, task="default"):
        calls.append((system, user))
        return "没有。"

    monkeypatch.setattr("app.llm.call", fake_llm)
    monkeypatch.setattr("app.llm.model_for_task", lambda *a, **k: "mock")

    text, meta, _ = mouth.synthesize_work(
        user_text="Notta.ai 有多少人",
        envelopes=[_env("published", "- 张岩")],
        graph=TaskGraph(goal="Notta.ai 有多少人", mode="work"),
    )
    assert len(calls) == 1
    assert meta.get("source") == "llm_mouth"


def test_false_empty_guard_retries_when_materials_rich(monkeypatch):
    """材料很长却答「0 条」→ 假空纠偏。"""
    calls: list[tuple[str, str]] = []

    def fake_llm(system, user, *, max_tokens=4000, json_mode=False, task="default"):
        calls.append((system, user))
        if len(calls) == 1:
            return "跨部门协作项目共 **0 条**，没有可用的对应记录。"
        return "- IF 大会：商业化启动，编辑部配合主论坛"

    monkeypatch.setattr("app.llm.call", fake_llm)
    monkeypatch.setattr("app.llm.model_for_task", lambda *a, **k: "mock")

    rich = "- IF 大会（商业化 + 编辑部）：" + ("协作细节。" * 20)
    text, meta, _ = mouth.synthesize_work(
        user_text="列出跨部门协作项目",
        envelopes=[_env("published", rich)],
        graph=TaskGraph(goal="列出跨部门协作项目", mode="work"),
    )
    assert len(calls) == 2
    assert "IF 大会" in text
    assert meta.get("source") == "llm_mouth_retry_false_empty"


def test_honest_empty_ok_when_materials_truly_empty(monkeypatch):
    """真没材料时允许诚实空答（小纸条/Ask 同契约：空可以，瞎说不行）。"""
    calls: list[str] = []

    def fake_llm(system, user, *, max_tokens=4000, json_mode=False, task="default"):
        calls.append(system)
        return "已上线周报里没有可用的对应记录，这题答不了。"

    monkeypatch.setattr("app.llm.call", fake_llm)
    monkeypatch.setattr("app.llm.model_for_task", lambda *a, **k: "mock")

    text, meta, _ = mouth.synthesize_work(
        user_text="列出跨部门协作项目",
        envelopes=[_env("published", "", ok=True, payload={"empty": True})],
        graph=TaskGraph(goal="列出跨部门协作项目", mode="work"),
    )
    assert len(calls) == 1  # 不得假空重抽逼编
    assert "没有可用" in text or "答不了" in text
    assert "IF 大会" not in text
    assert meta.get("source") != "llm_mouth_retry_false_empty"


def test_sanitize_marks_bare_issue_brackets_as_period():
    out = mouth.sanitize("- [2026-08-17] 3D 打印项目\n- [2026-09-15 期] Agent")
    assert "[2026-08-17 期]" in out
    assert "[2026-09-15 期]" in out
    # 已带「期」的不重复叠字
    assert "[2026-09-15 期 期]" not in out


def test_sanitize_strips_truncated_markdown_urls():
    raw = (
        "机器鸭 — 编辑部。[《Conversation with Eric Pan》](https://ab) "
        "完整链 [《ok》](https://www.example.com/path/article) "
        "裸截断 https://xy 完整裸 https://news.example.com/a/b"
    )
    out = mouth.sanitize(raw)
    assert "https://ab" not in out
    assert "https://xy" not in out
    assert "Conversation with Eric Pan" in out
    assert "](https://www.example.com/path/article)" in out
    assert "https://news.example.com/a/b" in out
    assert mouth.url_looks_complete("https://ab") is False
    assert mouth.url_looks_complete(
        "https://about.geekpark.net/conversation-with-eric/"
    ) is True
    # path 截断（末段只剩 1 字符）应拒绝
    assert mouth.url_looks_complete(
        "https://about.geekpark.net/conversation-with-the-m"
    ) is False
    assert mouth.url_looks_complete(
        "https://about.geekpark.net/conversation-with-the-man-behind-hugging-face-s-microduck-eric-pan-from-seeed-studio/"
    ) is True


def test_sanitize_strips_query_meta_leak():
    raw = (
        "按你的目标，我分几块说：\n\n"
        "**我查到的**\n"
        "【已上线周报】\n"
        "根据已上线语料（与「跨部门」相关）：\n"
        "- [查询说明] · 请只根据下列结果回答；不要编造未列出的主体。\n"
        "- [2026.9.15 期] · 机器鸭 · 团队:编辑部 · 推进中\n"
    )
    out = mouth.sanitize(raw)
    assert "按你的目标" not in out
    assert "我查到的" not in out
    assert "查询说明" not in out
    assert "请只根据下列" not in out
    assert "机器鸭" in out
    # 兜底：围绕问句短答，禁止整段倒材料/脚手架
    cols = {
        "FACT": (
            "【已上线周报】\n"
            "- [查询说明] · 请只根据下列结果回答\n"
            "- 面壁智能 · 团队:英文站 · 链接:https://x · 角色/动作:采访\n"
            "- 机器鸭 · 团队:编辑部 · 链接:https://y · 角色/动作:推进\n"
            "- IF 大会 · 团队:商业化 · 链接:https://z · 角色/动作:启动\n"
            "- 第四条冗余 · 团队:其他 · 链接:https://w · 角色/动作:占位\n"
        ),
        "ANALYSIS": "交叉还不够",
        "OPINION": "先放一放",
        "SUGGESTION": "继续深挖",
    }
    fb = mouth.render_work_answer(cols, user_text="今天英文站有没有发稿")
    assert "按你的目标" not in fb
    assert "我查到的" not in fb
    assert "建议下一步" not in fb
    assert "查询说明" not in fb
    assert "请只根据" not in fb
    assert "团队:" not in fb
    assert "链接:" not in fb
    assert "面壁智能" in fb
    # 最多几条短要点，不是整段材料
    assert fb.count("\n- ") <= 6
    assert not mouth._looks_like_materials_dump(fb)


def test_distill_keeps_markdown_article_links():
    fact = (
        "【已上线周报】\n"
        "- [2026.9.22] · [《Conversation with Eric Pan》](https://about.geekpark.net/eric-pan/) · 团队:英文站\n"
        "- [2026.8.31] · [《Unitree IPO》](https://about.geekpark.net/unitree/) · 团队:英文站\n"
    )
    bullets = mouth._distill_bullets_from_text(fact, limit=4)
    assert any("about.geekpark.net/eric-pan" in b for b in bullets)
    assert any("](http" in b for b in bullets)
    # 带 Markdown 链的成文不算材料倾倒
    sample = "英文站近期有：\n- [《Conversation with Eric Pan》](https://about.geekpark.net/eric-pan/)\n"
    assert mouth._looks_like_materials_dump(sample) is False


def test_materials_dump_detects_guozha_scaffold():
    """旧/新材料头被原样贴出时都算倾倒。"""
    assert mouth._looks_like_materials_dump(
        "根据过闸条目语料（与「Akshay」相关；含尚未上线周报的已过滤材料，引用时不得称为已上线周报结论）：\n- x"
    )
    assert mouth._looks_like_materials_dump(
        "相关材料如下（含尚未上线条目）：\n- [2026.9.16] · Akshay · 团队:硅谷 BD"
    )
    assert mouth._looks_like_materials_dump("已过滤材料·尚未上线周报 · Akshay")


def test_materials_dump_detects_push_fallback_scaffold():
    """小纸条事故：兜底铅字 + ### / 记录序号 假成文。"""
    assert mouth._looks_like_materials_dump(
        "按已查到的材料，简要回答如下：\n"
        "- ### 已上线周报\n"
        "- 《OpenAI 一手好牌打得稀烂》\n"
        "- [《Brad》](https://example.com/x)\n"
    )
    assert mouth._looks_like_materials_dump(
        "按已上线周报，简要如下：\n- **记录序号**: 5\n- **沟通对象**: 郑潜\n"
    )
    # 正常成文：有动作要点的列表不算倾倒
    assert not mouth._looks_like_materials_dump(
        "有，其它团队提到设计相关：\n"
        "- 公司大会：舞台方案已定，团队做设计\n"
        "- 商业化：CES 展区渲染效果图推进中\n"
    )


def test_render_work_answer_rejects_title_only_bullets():
    """兜底不得把无关书名号包装成「答完了」。"""
    cols = {
        "FACT": (
            "【已上线周报】\n"
            "- ### 已上线周报\n"
            "- 《OpenAI 一手好牌打得稀烂》\n"
            "- [《Brad》](https://about.geekpark.net/x)\n"
        ),
        "ANALYSIS": "",
        "OPINION": "",
        "SUGGESTION": "",
    }
    fb = mouth.render_work_answer(cols, user_text="除了品牌创意，设计相关有哪些？")
    assert "###" not in fb
    assert "材料不够" in fb or "没法直接回答" in fb
    assert not mouth._looks_like_materials_dump(fb)


def test_distill_skips_materials_head_scaffold():
    """兜底抽要点时不得把「相关材料如下」头写进答复（S1-Q02 回归）。"""
    fact = (
        "相关材料如下（含尚未上线条目）：\n"
        "- [2026-09-16 期] · 石上阳 · 创业者\n"
        "- [2026-09-16 期] · 面壁智能 · 接触中\n"
    )
    bullets = mouth._distill_bullets_from_text(fact, limit=4)
    assert bullets
    assert all("相关材料如下" not in b for b in bullets)
    cols = {
        "FACT": fact,
        "ANALYSIS": "",
        "OPINION": "",
        "SUGGESTION": "",
    }
    fb = mouth.render_work_answer(cols, user_text="编辑部近两期新接触了哪些公司或人？")
    assert "相关材料如下" not in fb
    assert not mouth._looks_like_materials_dump(fb)


def test_distill_skips_crm_notion_scaffold():
    """公司总览废答回归：兜底不得把 Notion CRM 头/查询行倒进答复。"""
    fact = (
        "【硅谷 CRM · 思琪（Lilyann）侧跟进】\n"
        "说明：来自 Notion CRM 底库，不是本期已上线周报。\n"
        "查询：最近跟进对外联系人/创业者/公司\n"
        "- 《豆包开始收过路费》\n"
        "- 面壁智能 · 接触中\n"
    )
    assert mouth._looks_like_materials_dump(fact)
    bullets = mouth._distill_bullets_from_text(fact, limit=6)
    assert all("说明：来自" not in b for b in bullets)
    assert all(not b.startswith("查询：") for b in bullets)
    assert all("【硅谷 CRM" not in b for b in bullets)
    cols = {
        "FACT": fact,
        "ANALYSIS": "",
        "OPINION": "",
        "SUGGESTION": "",
    }
    fb = mouth.render_work_answer(cols, user_text="我们公司里谁在跟什么")
    assert "说明：来自 Notion CRM" not in fb
    assert "查询：最近跟进" not in fb


def test_materials_dump_guard_retries_then_brief_fallback(monkeypatch):
    """LLM 把材料原文贴进答复 → 纠偏；仍倒材料则短答兜底。"""
    calls: list[str] = []
    dump = (
        "根据已上线语料（与「今天」相关）：\n"
        "【已上线周报】\n"
        "- [查询说明] · 请只根据下列结果回答\n"
        "- Alpha · 团队:英文站 · 链接:https://a · 角色/动作:发稿\n"
        "- Beta · 团队:编辑部 · 链接:https://b · 角色/动作:采访\n"
        "- Gamma · 团队:商业化 · 链接:https://c · 角色/动作:启动\n"
        "- Delta · 团队:其他 · 链接:https://d · 角色/动作:占位\n"
    )

    def fake_llm(system, user, *, max_tokens=4000, json_mode=False, task="default"):
        calls.append(system)
        # 两次都倒材料，逼出 brief fallback
        return dump

    monkeypatch.setattr("app.llm.call", fake_llm)
    monkeypatch.setattr("app.llm.model_for_task", lambda *a, **k: "mock")

    rich = dump + ("细节。" * 30)
    text, meta, _ = mouth.synthesize_work(
        user_text="今天英文站有没有发稿",
        envelopes=[_env("published", rich)],
        graph=TaskGraph(goal="今天英文站有没有发稿", mode="work"),
    )
    assert len(calls) >= 2
    assert "查询说明" not in text
    assert "根据已上线语料" not in text
    assert "团队:" not in text
    assert not mouth._looks_like_materials_dump(text)
    assert meta.get("source", "").startswith("rule_columns_materials_dump")


def test_ensure_material_links_reinjects_named_on_false_deny():
    """假否认且成文点名了材料标题 → 只回填点名条，不盲填其它链。"""
    materials = (
        "- [《Conversation with Eric Pan》]"
        "(https://about.geekpark.net/eric-pan/)\n"
        "- [《Robot hardware notes》](https://about.geekpark.net/robot/)\n"
    )
    deny = (
        "《Conversation with Eric Pan》我手上没有可转发的 URL——"
        "原文里没带链接，我也没法凭空生成。"
    )
    out = mouth.ensure_material_links(deny, materials, "把链接留下来，我要转发。")
    assert "about.geekpark.net/eric-pan" in out
    assert "](http" in out
    assert "没有可转发" not in out
    assert "robot" not in out


def test_ensure_material_links_appends_when_title_named_and_wants_links():
    """用户要链 + 成文点名材料标题 → 补链。"""
    materials = (
        "[《Conversation with Eric Pan》](https://about.geekpark.net/eric-pan/)"
    )
    ans = "英文站最近发了《Conversation with Eric Pan》专访。"
    out = mouth.ensure_material_links(ans, materials, "把链接留下来，我要转发")
    assert "about.geekpark.net/eric-pan" in out
    assert "Conversation with Eric Pan" in out


def test_ensure_material_links_no_append_without_link_ask():
    """没要链时，即使点名标题（含反例）也不文末挂链。"""
    materials = (
        "- [《Flowtica》](https://geek.feishu.cn/wiki/AAA)\n"
        "- [《源策未来》](https://geek.feishu.cn/minutes/BBB)\n"
        "- [《Taks》](https://geek.feishu.cn/minutes/CCC)\n"
    )
    ans = (
        "编辑部近期热点沟通（Taks/Rex、源策未来、Flowtica 等）"
        "这几条都没有 CES 相关内容。"
    )
    out = mouth.ensure_material_links(
        ans, materials, "编辑部近期有沟通过关于ces相关的吗"
    )
    assert out == ans
    assert "geek.feishu.cn" not in out


def test_ensure_material_links_skips_counterexample_even_when_wants():
    """要链时也不要把「都没有 CES」的反例标题挂成文末列表。"""
    materials = (
        "- [《Flowtica》](https://geek.feishu.cn/wiki/AAA)\n"
        "- [《CES 视频计划》](https://geek.feishu.cn/wiki/CES)\n"
    )
    ans = (
        "编辑部近期热点沟通（Flowtica 等）都没有 CES；"
        "品牌创意有 CES 视频筹备。"
    )
    out = mouth.ensure_material_links(
        ans, materials, "把链接留下来", need_urls=True
    )
    assert "wiki/AAA" not in out
    assert "wiki/CES" not in out  # 未点名标题
    assert out == ans


def test_ensure_material_links_does_not_wipe_count_answer():
    """计数成文里顺带说『有的没链』→ 不得整段换成链接列表。"""
    materials = (
        "- [《源策未来》](https://geek.feishu.cn/minutes/BBB)\n"
        "- [《Flowtica》](https://geek.feishu.cn/wiki/AAA)\n"
    )
    ans = (
        "编辑部本期能对上「有妙记/文档」的沟通大约 3 条："
        "源策未来、Flowtica，以及 VibeSay（源表没带链接，没法凭空生成 URL）。"
        "另有若干只有标题、无 http 的速记，未计入可点链接。"
    )
    out = mouth.ensure_material_links(
        ans,
        materials,
        "编辑部一共有多少个沟通信息有妙记或者文档？",
        need_urls=True,
    )
    assert "大约 3 条" in out or "3 条" in out
    assert not out.startswith("材料里可转发")
    assert "源策未来" in out


def test_ensure_material_links_noop_when_already_linked():
    materials = "[《A》](https://about.geekpark.net/a/)"
    ans = "有一篇：[《A》](https://about.geekpark.net/a/)"
    out = mouth.ensure_material_links(ans, materials, "给几条带可点链接的")
    assert out == ans


def test_ensure_material_links_fills_named_title_when_partial_links():
    """答复已有一条完整链时，仍补点名标题缺的那条。"""
    materials = (
        "- [《Wang》](https://about.geekpark.net/wang/)\n"
        "- [《Conversation with Eric Pan》](https://about.geekpark.net/eric-pan/)\n"
    )
    ans = (
        "有链接的：\n"
        "- [《Wang》](https://about.geekpark.net/wang/)\n"
        "- 《Conversation with Eric Pan》 —— URL 被截断\n"
    )
    out = mouth.ensure_material_links(
        ans, materials, "英文站就一条吗", need_urls=True
    )
    assert "about.geekpark.net/eric-pan" in out
    assert "about.geekpark.net/wang" in out


def test_ensure_material_links_does_not_wipe_push_digest():
    """推送长文若只是『手上没有更多细节』，不得整段替换成链接列表。"""
    materials = "[《X》](https://about.geekpark.net/x/)"
    ans = "手上没有更多细节，只有会议纪要要点。\n- 客户 A\n- 客户 B"
    out = mouth.ensure_material_links(ans, materials, "商业化最近跟进了哪些客户")
    assert out == ans
    assert not out.startswith("材料里可转发")


def test_ensure_material_links_no_blind_fill_without_title():
    """未点名标题时，即使问法像发稿列表也不盲填。"""
    materials = "[《Unrelated》](https://about.geekpark.net/u/)"
    ans = "英文站近期有沟通记录，尚未形成对外成稿。"
    out = mouth.ensure_material_links(ans, materials, "英文站最近发了什么文章")
    assert out == ans


def test_ensure_material_links_false_deny_without_title_noop():
    """假否认但未点名任何材料标题 → 不盲填（Batch0：只认标题对齐）。"""
    materials = (
        "- [《Conversation with Eric Pan》]"
        "(https://about.geekpark.net/eric-pan/)\n"
    )
    deny = "我手上没有可转发的 URL——原文里没带链接，我也没法凭空生成。"
    out = mouth.ensure_material_links(deny, materials, "把链接留下来，我要转发。")
    assert out == deny


def test_gate_answer_urls_drops_fabricated_and_placeholder():
    materials = "[《Eric》](https://about.geekpark.net/eric-pan/)"
    ans = (
        "有两篇：\n"
        "- [《Eric》](https://about.geekpark.net/eric-pan/)\n"
        "- [《Fake》](https://example.com/fake)\n"
        "- [《Made》](https://about.geekpark.net/not-in-materials/)\n"
    )
    out = mouth.gate_answer_urls(ans, materials)
    assert "about.geekpark.net/eric-pan" in out
    assert "example.com" not in out
    assert "not-in-materials" not in out
    assert "Fake" in out or "《Fake》" in out


def test_gate_answer_urls_strips_all_when_materials_have_no_url():
    materials = "编辑部聊了《Eric Pan》，本期周报尚未上线，无外链。"
    ans = "有一篇：[《Eric Pan》](https://about.geekpark.net/eric-pan/)"
    out = mouth.gate_answer_urls(ans, materials)
    assert "http" not in out
    assert "Eric Pan" in out


def test_honest_no_url_ok_when_materials_lack_links():
    materials = "面壁智能：已接触，詹杨帆聊了座舱；材料无外链。"
    ans = "有接触记录，但材料里没带可点链接，没法凭空生成 URL。"
    assert mouth.honest_no_url_ok(ans, materials) is True
    materials2 = "[《A》](https://about.geekpark.net/a/)"
    assert mouth.honest_no_url_ok(ans, materials2) is False


def test_clip_text_safe_does_not_leave_half_url():
    full = (
        "前文。机器鸭 [《Conversation with Eric Pan》]"
        "(https://about.geekpark.net/conversation-with-the-man-behind-hugging-face-s-microduck-eric-pan-from-seeed-studio/) "
        "后文补充。"
    )
    # 故意切在 https://ab|out… 处（与线上死链形态一致）
    cut_at = full.index("https://ab") + len("https://ab")
    naive = full[:cut_at]
    assert naive.endswith("https://ab")
    safe = mouth.clip_text_safe(full, cut_at + 5)
    assert "https://ab" not in safe
    assert "Conversation with Eric Pan" in safe or "机器鸭" in safe
    assert "…（已截断）" in safe


def test_humanize_ref_skips_item_and_maps_display():
    from app.agent.feishu_reply import _humanize_ref, _issue_periods_from_refs

    assert _humanize_ref("ev:item:4251") == ""
    assert _humanize_ref("ev:chunk:abc") == ""
    assert _humanize_ref("ev:ctx:2026-08-17:3", display_map={"2026-08-17": "2026.8.31"}) == "2026.8.31 期"
    periods = _issue_periods_from_refs(
        ["ev:item:1", "ev:ctx:2026-08-17:0", "ev:2026-09-15:item:2"],
        display_map={"2026-08-17": "2026.8.31", "2026-09-15": "2026.9.22"},
    )
    assert "item" not in "".join(periods)
    assert "2026.8.31" in periods
    assert "2026.9.22" in periods


def test_rewrite_slugs_to_display_periods():
    from app.issue_period import rewrite_slugs_to_display_periods

    mapping = {"2026-08-17": "2026.8.31", "2026-09-15": "2026.9.22"}
    out = rewrite_slugs_to_display_periods(
        "- [2026-08-17 期] 3D 打印\n来源：2026-09-15 期",
        mapping,
    )
    assert "[2026.8.31 期]" in out
    assert "2026.9.22 期" in out
    assert "2026-08-17" not in out
