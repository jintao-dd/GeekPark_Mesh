"""主体锚定召回：防噪声词顶上无关实体。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import retrieval_anchors
from app.retriever import _term_overlap, rerank_hits


def test_latin_multiword_groups():
    g = retrieval_anchors.strong_anchor_groups(
        "Akshay Kothari 最近有什么记录？材料里写没上线也如实说。"
    )
    assert ["akshay", "kothari"] in g


def test_cjk_entity_anchor():
    g = retrieval_anchors.strong_anchor_groups("面壁智能最近接触情况怎么样？")
    flat = {" ".join(x) if len(x) > 1 else x[0] for x in g}
    assert "面壁智能" in flat


def test_topic_query_no_strict_team_only_filter():
    """纯交叉/话题问法：两字主题词不触发硬过滤。"""
    q = "各团队最近关注了哪些硬件相关话题？请按团队分组列出来。"
    hits = [
        {"title": "AI 手机", "body": "商业化团队关注 AI 硬件终端"},
        {"title": "具身", "body": "编辑部接触机器人公司"},
    ]
    kept, meta = retrieval_anchors.filter_hits_by_strong_anchors(hits, q)
    assert meta["pre_filter_n"] == 2
    # 无 ≥3 字中文强锚、无拉丁专名 → 不过滤
    assert meta["anchor_filter"] == "off"
    assert len(kept) == 2


def test_cross_team_query_not_killed_by_customer_token():
    q = "商业化团队在跟进的客户里，哪些同时也是编辑部的采访对象？"
    hits = [
        {"title": "海信", "body": "商业化与编辑部都有接触"},
        {"title": "小鹏", "body": "两边名单都出现"},
    ]
    kept, meta = retrieval_anchors.filter_hits_by_strong_anchors(hits, q)
    assert meta["anchor_filter"] == "off"
    assert len(kept) == 2


def test_filter_drops_unrelated_when_latin_subject():
    q = "Akshay Kothari 最近有什么记录？"
    hits = [
        {
            "title": "面壁智能",
            "body": "编辑部与詹杨帆沟通端侧模型，最近有记录",
        },
        {
            "title": "Akshay Kothari",
            "body": "Notion co-founder attended event",
        },
    ]
    kept, meta = retrieval_anchors.filter_hits_by_strong_anchors(hits, q)
    assert meta["anchor_filter"] == "strict"
    assert len(kept) == 1
    assert "Akshay" in (kept[0].get("title") or "")


def test_filter_empty_when_no_subject_hit():
    q = "Akshay Kothari 最近有什么记录？"
    hits = [
        {"title": "面壁智能", "body": "最近记录很多进展"},
        {"title": "中兴通讯", "body": "材料里写了记录"},
    ]
    kept, meta = retrieval_anchors.filter_hits_by_strong_anchors(hits, q)
    assert kept == []
    assert meta["post_filter_n"] == 0


def test_rerank_noise_terms_do_not_outrank_subject():
    q = "Akshay Kothari 最近有什么记录？材料里写没上线也如实说。"
    hits = [
        {
            "title": "面壁智能最近记录",
            "body": "材料里写了最近记录，尚未上线",
            "score": 0.02,
            "source": "fts",
        },
        {
            "title": "Akshay Kothari",
            "body": "Akshay Kothari at Notion event",
            "score": 0.01,
            "source": "fts",
        },
    ]
    ranked = rerank_hits(hits, q, limit=2)
    assert "Akshay" in (ranked[0].get("title") or "")


def test_term_overlap_ignores_query_noise():
    q = "Akshay Kothari 最近有什么记录？材料里写没上线也如实说。"
    bad = {"title": "无关", "body": "最近有记录，材料里写了情况"}
    good = {"title": "Akshay Kothari", "body": "Notion founder notes"}
    assert _term_overlap(q, good) > _term_overlap(q, bad)
