"""ask.published：query/q 统一；team_focus 默认不当硬桶过滤。"""
from __future__ import annotations

import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agent.adapters import ask_published, scope_from_agent
from app.agent.models import (
    AgentContext,
    IdentityResult,
    IssueRef,
    PermissionDecision,
    STATUS_BOUND,
)


def _ident(team="品牌创意团队"):
    return IdentityResult(
        status=STATUS_BOUND,
        channel="feishu_dm",
        primary_team=team,
        display_hint="杜锦涛",
        feishu_open_id="ou_x",
        mesh_role="viewer",
    )


def _perm(team="品牌创意团队"):
    return PermissionDecision(
        agent_access=True,
        tool_acl=["ask.published"],
        data_visibility={
            "published_only": True,
            "forbid": ["draft", "raw", "unpublished", "source", "sources"],
        },
        query_scope={"mode": "primary", "team_focus": team},
        published_only=True,
    )


def _ctx():
    return AgentContext(
        scope_key="t",
        channel="feishu_dm",
        text="",
        issue_ref=IssueRef(mode="latest_published", slug="2026-09-08"),
    )


class _FakeCon:
    def execute(self, sql, params=()):
        class R:
            def fetchone(self_inner):
                if "FROM issues" in sql or "from issues" in sql.lower():
                    return {
                        "id": 1,
                        "slug": "2026-09-08",
                        "status": "published",
                        "published_json": "{}",
                        "date_start": "2026-09-01",
                        "date_end": "2026-09-08",
                    }
                if "COUNT(*)" in sql or "count(*)" in sql.lower():
                    return {"c": 1}
                return {"date_start": "2026-09-01", "date_end": "2026-09-08"}

            def fetchall(self_inner):
                one = self_inner.fetchone()
                return [one] if one else []

        return R()


def test_scope_default_ignores_team_focus_bucket():
    scope, _ = scope_from_agent(
        _ident(),
        _perm(),
        _ctx(),
        con=_FakeCon(),
        query="最近周报有和我们团队相关的？",
    )
    assert scope.team == ""
    assert scope.team_filter == ""


def test_scope_explicit_team_filter_still_works():
    scope, _ = scope_from_agent(
        _ident(),
        _perm(),
        _ctx(),
        con=_FakeCon(),
        query="视频号团队本周数据",
        team_filter="视频号团队",
    )
    assert scope.team == "视频号团队"


def test_ask_published_reads_query_and_person_names():
    captured = {"calls": []}

    def fake_prepare(con, q, scope, history=None, *, search_q=None, context_refs=None):
        captured["calls"].append({"q": q, "search_q": search_q, "team": scope.team})
        return {
            "contexts": [
                {
                    "期号": "2026-09-08",
                    "章节": "条目",
                    "标题": "赵思琪接触",
                    "内容": "Reverie AI",
                    "条目ID": len(captured["calls"]),
                }
            ],
            "n_hits": 1,
            "n_context": 1,
            "mode": "lexical",
            "search_q": search_q or q,
        }

    with mock.patch("app.agent.adapters.ask_engine.prepare", fake_prepare), mock.patch(
        "app.agent.claim_support.assess_claim_support",
        return_value={"support": "supported", "reason": "ok"},
    ), mock.patch(
        "app.agent.claim_support.abstain_answer_for_unsupported_claim",
        return_value=None,
    ), mock.patch(
        "app.agent.claim_support.enrich_contexts_for_denial_counter_evidence",
        side_effect=lambda *a, **k: a[3] if len(a) > 3 else k.get("contexts") or [],
    ):
        out = ask_published(
            _FakeCon(),
            _ident(),
            _perm(),
            _ctx(),
            {
                "query": "最近周报有和我们团队相关的？",
                "person_names": ["赵思琪", "杜锦涛"],
            },
        )
    assert out.ok
    assert captured["calls"][0]["q"] == "最近周报有和我们团队相关的？"
    assert captured["calls"][0]["search_q"] == "最近周报有和我们团队相关的？"
    assert captured["calls"][0]["team"] == ""
    # expand batches follow
    assert any("赵思琪" in str(c.get("search_q") or "") for c in captured["calls"][1:])
    assert out.payload.get("n_hits", 0) >= 1


def test_expand_person_contexts_batches_names():
    calls = []

    def fake_prepare(con, q, scope, history=None, *, search_q=None, context_refs=None, use_vector=True):
        calls.append({"sq": search_q or q, "use_vector": use_vector})
        return {
            "contexts": [
                {
                    "期号": "2026-09-08",
                    "章节": "条目",
                    "标题": search_q or q,
                    "内容": "x",
                    "条目ID": len(calls),
                }
            ],
            "n_hits": 1,
            "n_context": 1,
            "mode": "lexical",
        }

    from app.ask_scope import AskScope
    from app.agent import adapters as ad

    with mock.patch("app.agent.adapters.ask_engine.prepare", fake_prepare):
        ctxs = ad._expand_person_contexts(
            None,
            AskScope(),
            "最近周报有和我们团队相关的？",
            ["赵思琪", "杜锦涛", "张山山", "Sean Shen", "胡清远", "彭康林"],
        )
    assert len(calls) >= 2
    assert all("最近周报" not in c["sq"] for c in calls)
    # 人名扩召回不得重复走向量（避免每批一次全量 cosine）
    assert all(c["use_vector"] is False for c in calls)
    assert len(ctxs) >= 2


def test_structured_summary_keeps_deterministic_count():
    """结构化结果成文必须保留「查询说明」里的确定性总数，不能只列标题。"""
    from app.agent.adapters import _structured_summary

    ctxs = [
        {
            "期号": "查询说明",
            "章节": "结构化检索",
            "标题": "本答案由主体×团队事实表算出，非全文模糊检索",
            "内容": "查询类型：跨团队主体。按主体名去重后，出现在 ≥2 个团队的主体共 21 个，"
                    "下列展示 21 个。请直接回答 21，不要另算。"
                    " 请只根据下列结果回答；不要编造未列出的主体。",
        },
        {
            "期号": "2026-09-15",
            "章节": "接触",
            "标题": "机器鸭",
            "内容": "出现在 3 个团队：编辑部、英文站、视频号团队",
        },
    ]
    out = _structured_summary(ctxs, "多少家公司在多个团队同时出现过？")
    assert "21" in out
    assert "机器鸭" in out
    # 只列标题、丢掉总数 的旧行为不得回归
    assert "共 21 个" in out
    # 指令腔不得进用户可见摘要
    assert "请只根据下列结果回答" not in out
    assert "不要编造" not in out


def test_materials_skips_query_meta_by_issue():
    """期号=查询说明（章节却是结构化检索）不得进 mouth 材料。"""
    from app.agent.adapters import _materials_from_contexts

    out = _materials_from_contexts(
        [
            {
                "期号": "查询说明",
                "章节": "结构化检索",
                "标题": "本答案由主体×团队事实表算出，非全文模糊检索",
                "内容": "请只根据下列结果回答；不要编造未列出的主体。",
            },
            {
                "期号": "2026.9.15",
                "章节": "接触",
                "标题": "机器鸭",
                "内容": "编辑部推进",
                "归属团队": "编辑部",
            },
        ],
        "跨团队协作",
    )
    assert "[查询说明]" not in out
    assert "请只根据下列" not in out
    assert "机器鸭" in out
    assert "编辑部" in out


def test_structured_summary_without_preamble_falls_back_to_rows():
    from app.agent.adapters import _structured_summary

    out = _structured_summary(
        [{"期号": "2026-09-15", "章节": "接触", "标题": "xAI", "内容": "出现在 3 个团队"}],
        "q",
    )
    assert "xAI" in out


def test_materials_from_contexts_includes_team_and_body():
    """成文材料不得只剩标题词——必须带团队/正文。"""
    from app.agent.adapters import _materials_from_contexts

    out = _materials_from_contexts(
        [
            {
                "期号": "2026.9.16",
                "章节": "接触",
                "标题": "小宇宙",
                "内容": "品牌创意团队推进播客数据合作，对接运营与内容排期",
                "归属团队": "品牌创意团队",
                "角色": "合作推进",
            }
        ],
        "小宇宙有什么内容",
    )
    assert "小宇宙" in out
    assert "品牌创意团队" in out
    assert "播客数据合作" in out
    # 旧行为：只有 "- [期] 小宇宙" 这种标题词行
    assert "团队:" in out or "品牌创意" in out
    # 不得再把内部检索黑话塞进材料头（易被成文原样贴出）
    assert "根据过闸条目语料" not in out
    assert "已过滤材料" not in out
    assert "已上线周报结论" not in out
    assert out.startswith("相关材料如下")


def test_materials_unpublished_label_is_short():
    """未上线条目进 Mesh数据源桶，勿写成长段内部术语。"""
    from app.agent.adapters import _materials_from_contexts

    out = _materials_from_contexts(
        [
            {
                "期号": "2026.9.16",
                "章节": "接触",
                "标题": "Akshay Kothari",
                "内容": "Notion 活动嘉宾，待补充",
                "归属团队": "硅谷 BD",
                "语料状态": "Mesh数据源",
                "issue_status": "draft",
                "corpus_bucket": "mesh_corpus",
            }
        ],
        "Akshay 最近有什么记录",
    )
    assert "### Mesh数据源" in out
    assert "Akshay Kothari" in out
    assert "已过滤材料·尚未上线周报" not in out
    assert "根据过闸条目语料" not in out
    assert "成文勿" not in out


def test_materials_split_published_and_mesh():
    from app.agent.adapters import _materials_from_contexts

    out = _materials_from_contexts(
        [
            {
                "期号": "2026.10.20",
                "章节": "接触过的人和公司",
                "标题": "VibeSay AI",
                "内容": "Mike 沟通交流，编辑部一手对话，已挂原始记录，可对照后续",
                "归属团队": "编辑部",
                "issue_status": "published",
                "corpus_bucket": "published",
            },
            {
                "期号": "2026.10.27",
                "章节": "抽取条目",
                "标题": "连冉 Mike 沟通",
                "内容": "编辑部连冉与 VibeSay AI Mike 的对话纪要要点，过闸条目尚未进已上线周报",
                "归属团队": "编辑部",
                "issue_status": "draft",
                "corpus_bucket": "mesh_corpus",
                "语料状态": "Mesh数据源",
            },
        ],
        "连冉和 Mike 最近沟通",
    )
    assert "### 已上线周报" in out
    assert "### Mesh数据源" in out
    assert "VibeSay AI" in out
    assert "连冉 Mike" in out
    assert out.index("### 已上线周报") < out.index("### Mesh数据源")


def test_ask_published_allows_cross_team_arg_not_bypass():
    """品牌创意同学问视频号/英文站时，planner 带 team= 不应被 team_scope_bypass。"""
    from app.agent import tools as toolsmod

    blocked = toolsmod._guard_common(
        "ask.published",
        _ident(team="品牌创意团队"),
        _perm(team="品牌创意团队"),
        _ctx(),
        args={"query": "视频号团队最近数据怎么样", "team": "视频号团队"},
    )
    assert blocked is None


def test_materials_from_contexts_surfaces_article_url():
    from app.agent.adapters import _materials_from_contexts

    url = "https://about.geekpark.net/wang-xingxing-s-unitree-ipo-afterparty-speech/"
    out = _materials_from_contexts(
        [
            {
                "期号": "2026.8.31",
                "章节": "外部媒体",
                "标题": "宇树科技",
                "内容": f"《Wang Xingxing's Unitree IPO Afterparty Speech》极客公园英文站 8/19 {url}",
                "归属团队": "英文站",
                "链接": url,
            }
        ],
        "英文站发了什么",
    )
    # 完整 URL 嵌进标题 Markdown，不再用「链接:」字段
    assert f"[《宇树科技》]({url})" in out
    assert "链接:" + url not in out
    assert "英文站" in out


def test_materials_keeps_beyond_old_top12(monkeypatch):
    """真实命中不应再被 Top-12 裁掉后半清单。"""
    from app.agent.adapters import _materials_from_contexts

    # 本用例测拼接上限，不测 admission 弱相关过滤
    monkeypatch.setenv("MESH_MATERIALS_ADMIT", "0")
    ctxs = [
        {
            "期号": "2026.8.31",
            "章节": "外部媒体",
            "标题": f"文章{i}",
            "内容": f"正文{i} " + ("详" * 50),
            "归属团队": "英文站",
            "corpus_bucket": "published",
        }
        for i in range(1, 25)
    ]
    out = _materials_from_contexts(ctxs, "英文站发了什么")
    assert "### 已上线周报" in out
    assert "文章13" in out
    assert "文章24" in out
    assert "详" * 20 in out  # 单条正文不再压到 420


def test_materials_splits_published_vs_mesh_corpus(monkeypatch):
    """成文材料分桶：已上线周报 vs Mesh数据源。"""
    from app.agent.adapters import _materials_from_contexts

    monkeypatch.setenv("MESH_MATERIALS_ADMIT", "0")
    out = _materials_from_contexts(
        [
            {
                "期号": "2026.10.20",
                "标题": "已发条目",
                "内容": "周报里写了合作进展",
                "归属团队": "商业化",
                "corpus_bucket": "published",
            },
            {
                "期号": "2026.10.27",
                "标题": "过闸未上线",
                "内容": "脱敏后可检索的草稿期条目",
                "归属团队": "商业化",
                "corpus_bucket": "mesh_corpus",
                "语料状态": "Mesh数据源",
            },
        ],
        "合作进展",
    )
    assert "### 已上线周报" in out
    assert "### Mesh数据源" in out
    assert out.index("### 已上线周报") < out.index("### Mesh数据源")
    assert "已发条目" in out
    assert "过闸未上线" in out


def test_extract_source_record_block_by_pointer():
    from app.agent.adapters import extract_source_record_block

    src = """
##### 记录 1
- **公司名称**: A

##### 记录 2
- **沟通对象**: Mike
- **填报人**: 连冉
- **公司名称**: VibeSay AI
- **对话主题/要点**: 纪要标题
- **沟通时间**: 2026/10/13 00:00

##### 记录 3
- **公司名称**: B
"""
    block = extract_source_record_block(src, "记录2")
    assert "VibeSay AI" in block
    assert "连冉" in block
    assert "2026/10/13" in block
    assert "公司名称**: A" not in block
    assert "公司名称**: B" not in block


def test_format_source_record_meta_vs_full():
    from app.agent.adapters import format_source_record_for_materials

    block = """##### 记录 10
- **沟通对象**: 成旭然
- **原始记录（妙记/文档）**: [https://geek.feishu.cn/wiki/ABC](https://geek.feishu.cn/wiki/ABC)

  **抓取的文档内容**:

  flowtica交流纪要长正文Always-on取舍
"""
    meta = format_source_record_for_materials(block, full=False)
    assert "wiki/ABC" in meta
    assert "成旭然" in meta
    assert "Always-on取舍" not in meta
    full = format_source_record_for_materials(block, full=True)
    assert "Always-on取舍" in full
    assert "wiki/ABC" in full


def test_format_source_record_annotates_title_only():
    from app.agent.adapters import format_source_record_for_materials

    block = """##### 记录 2
- **沟通对象**: Mike
- **原始记录（妙记/文档）**: 极客公园&VibeSay AI
- **沟通时间**: 2026/10/13 00:00
"""
    out = format_source_record_for_materials(block, full=False)
    assert "极客公园&VibeSay AI" in out
    assert "源表未填可点 URL" in out
    assert "https://" not in out


def test_hydrate_attaches_source_url_for_talk_pointer():
    """有记录N pointer 时，即使要点已够长，也要挂源链接。"""
    from app.agent.adapters import _hydrate_contexts

    src_text = """##### 记录 10
- **填报人**: 赵维鹏
- **公司名称**: flowtica
- **原始记录（妙记/文档）**: [https://geek.feishu.cn/wiki/FlowticaDoc](https://geek.feishu.cn/wiki/FlowticaDoc)

  **抓取的文档内容**:

  很长的纪要正文关于Verso
"""

    class _Con:
        def execute(self, sql, params=()):
            class R:
                def __init__(self, rows):
                    self._rows = rows

                def fetchone(self_inner):
                    return self_inner._rows[0] if self_inner._rows else None

                def fetchall(self_inner):
                    return list(self_inner._rows)

            s = str(sql or "")
            if "FROM items" in s:
                long_pt = (
                    "Flowtica · 成旭然（创始人，AI/智能硬件）：就产品定位与团队规划交流，"
                    "第一代笔 Scribe 与第二代墨水屏卡片 Verso（内部代号 Newton），主攻海外高时薪办公人群"
                )
                return R(
                    [
                        {
                            "text": long_pt,
                            "raw_snippet": long_pt,
                            "owner_team": "编辑部",
                            "team": "编辑部",
                            "entities": '["Flowtica", "成旭然"]',
                            "roles": '["嘉宾"]',
                            "signals": "[]",
                            "source_label": "编辑部沟通记录",
                            "pointer": "记录10",
                            "source_id": 175,
                        }
                    ]
                )
            if "FROM sources" in s:
                return R([{"text": src_text}])
            if "FROM issues" in s or "status" in s.lower():
                return R([])
            return R([])

    long_pt = (
        "Flowtica · 成旭然（创始人，AI/智能硬件）：就产品定位与团队规划交流，"
        "第一代笔 Scribe 与第二代墨水屏卡片 Verso（内部代号 Newton），主攻海外高时薪办公人群"
    )
    out = _hydrate_contexts(
        _Con(),
        [
            {
                "期号": "2026-10-20",
                "标题": "Flowtica",
                "内容": long_pt,
                "条目ID": 4163,
                "归属团队": "编辑部",
                "pointer": "记录10",
            }
        ],
        include_source_record=False,
    )
    body = out[0].get("内容") or ""
    assert "【源沟通记录】" in body
    assert "FlowticaDoc" in body or "wiki/FlowticaDoc" in (out[0].get("链接") or "")
    assert "很长的纪要正文" not in body  # 非 full 不展开抓取
    out_full = _hydrate_contexts(
        _Con(),
        [
            {
                "期号": "2026-10-20",
                "标题": "Flowtica",
                "内容": "Flowtica · 成旭然：就产品定位交流",
                "条目ID": 4163,
                "归属团队": "编辑部",
                "pointer": "记录10",
            }
        ],
        include_source_record=True,
    )
    assert "很长的纪要正文" in (out_full[0].get("内容") or "")


def test_hydrate_contexts_fills_body_from_items():
    from app.agent.adapters import _hydrate_contexts

    class _Con:
        def execute(self, sql, params=()):
            class R:
                def fetchone(self_inner):
                    return {
                        "text": "短句",
                        "raw_snippet": "品牌创意与小宇宙谈播客数据与广告合作，负责人跟进排期",
                        "owner_team": "品牌创意团队",
                        "team": "品牌创意团队",
                        "entities": '["小宇宙"]',
                        "roles": '["合作推进"]',
                        "signals": "[]",
                        "source_label": "",
                        "pointer": "",
                        "source_id": None,
                    }

                def fetchall(self_inner):
                    return []

            return R()

    out = _hydrate_contexts(
        _Con(),
        [{"期号": "2026-09-16", "标题": "小宇宙", "内容": "小宇宙", "条目ID": 42}],
    )
    assert out[0]["归属团队"] == "品牌创意团队"
    assert "播客数据" in (out[0].get("内容") or "")
    assert "合作推进" in (out[0].get("角色") or "")


def test_pointer_as_url_and_hydrate_link():
    from app.agent.adapters import _hydrate_contexts, _pointer_as_url, _url_looks_complete

    assert _pointer_as_url("about.geekpark.net/eric-jing-the-all-in-one") == (
        "https://about.geekpark.net/eric-jing-the-all-in-one"
    )
    assert _pointer_as_url("GeekPark English 2026/09/13") == ""
    assert _url_looks_complete(
        "https://about.geekpark.net/conversation-with-the-m"
    ) is False

    class _Con:
        def execute(self, sql, params=()):
            class R:
                def fetchone(self_inner):
                    return {
                        "text": "《Eric Jing》短",
                        "raw_snippet": "《Eric Jing》短",
                        "owner_team": "外部媒体",
                        "team": "外部媒体",
                        "entities": "[]",
                        "roles": "[]",
                        "signals": "[]",
                        "source_label": "",
                        "pointer": "about.geekpark.net/eric-jing-the-all-in-one",
                    }

                def fetchall(self_inner):
                    return []

            return R()

    out = _hydrate_contexts(
        _Con(),
        [{"期号": "2026-08-17", "标题": "《Eric Jing》", "内容": "短", "条目ID": 800}],
    )
    assert "about.geekpark.net/eric-jing" in (out[0].get("链接") or "")


def test_ask_published_payload_carries_materials():
    def fake_prepare(con, q, scope, history=None, *, search_q=None, context_refs=None):
        return {
            "contexts": [
                {
                    "期号": "2026-09-16",
                    "章节": "条目",
                    "标题": "小宇宙",
                    "内容": "品牌创意推进播客合作",
                    "归属团队": "品牌创意团队",
                    "条目ID": 1,
                }
            ],
            "n_hits": 1,
            "n_context": 1,
            "mode": "lexical",
            "search_q": search_q or q,
        }

    with mock.patch("app.agent.adapters.ask_engine.prepare", fake_prepare), mock.patch(
        "app.agent.claim_support.assess_claim_support",
        return_value={"support": "supported", "reason": "ok"},
    ), mock.patch(
        "app.agent.claim_support.abstain_answer_for_unsupported_claim",
        return_value=None,
    ), mock.patch(
        "app.agent.claim_support.enrich_contexts_for_denial_counter_evidence",
        side_effect=lambda *a, **k: a[3] if len(a) > 3 else k.get("contexts") or [],
    ):
        out = ask_published(
            _FakeCon(),
            _ident(),
            _perm(),
            _ctx(),
            {"query": "小宇宙有什么内容"},
        )
    mats = out.payload.get("materials") or ""
    assert "小宇宙" in mats
    assert "品牌创意" in mats or "播客合作" in mats
