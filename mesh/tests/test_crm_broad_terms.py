"""CRM 分词宽召回：长标签串不应整句 LIKE 零命中。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agent import crm_search as cs


def test_crm_query_terms_splits_slash_tags():
    terms = cs._crm_query_terms("出海 / 东南亚 / 新加坡 / 硬件 / 创始人 CEO")
    assert "出海" in terms
    assert "新加坡" in terms or any("新加坡" in t for t in terms)
    assert "硬件" in terms
    # 不应只剩整串
    assert not any(t.count("/") >= 2 for t in terms)


def test_crm_query_terms_keeps_short_seed():
    terms = cs._crm_query_terms("Yu Su")
    assert terms[0] == "Yu Su" or "Yu" in terms


def test_crm_query_terms_does_not_keep_whole_chinese_sentence():
    q = "我想了解一下硅谷那边最新一条沟通的详细信息"
    terms = cs._crm_query_terms(q)
    assert q not in terms
    assert all(len(t) <= 24 for t in terms)


def test_crm_query_terms_expands_teddy_to_ted():
    terms = cs._crm_query_terms("想了解思琪和Teddy Xiao的详细沟通记录")
    assert "Teddy" in terms or "Ted" in terms
    assert "Ted" in terms


def test_wants_recent_takes_for_latest_comms():
    assert cs._wants_recent_takes("我想了解一下硅谷那边最新一条沟通的详细信息", "auto")
    assert cs._wants_recent_takes("最近沟通", "recent")
    assert not cs._wants_recent_takes("马骁腾 Pony Ma呢？", "auto")


def test_geo_meta_only_terms():
    assert cs._terms_are_geo_meta_only(["硅谷"])
    assert cs._terms_are_geo_meta_only([])
    assert not cs._terms_are_geo_meta_only(["马骁腾", "硅谷"])


def test_entity_seed_for_latest_keeps_person():
    seed = cs._entity_seed_for_latest("马骁腾最近沟通")
    assert "马骁腾" in seed
    seed2 = cs._entity_seed_for_latest("Teddy Xiao 最新跟进")
    assert "Ted" in seed2 or "Teddy" in seed2
    # 纯最新无实体 → 空种子，走全库近期
    assert cs._entity_seed_for_latest("我想了解一下硅谷那边最新一条沟通的详细信息") == ""


def test_wants_recent_takes_covers_once_phrasing():
    assert cs._wants_recent_takes("最近一次沟通是什么", "auto")
    assert cs._wants_recent_takes("最近的沟通有哪些", "auto")
