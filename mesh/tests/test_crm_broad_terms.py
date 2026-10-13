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
