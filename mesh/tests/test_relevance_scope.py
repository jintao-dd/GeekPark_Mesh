"""Batch4：relevance gate 与 retrieve_scope 对齐。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agent import relevance_gate as rgate


def test_company_scope_passthrough_keeps_article_links(monkeypatch):
    materials = "\n".join(
        [
            "### 已上线周报",
            "- [《Conversation with Eric Pan》](https://about.geekpark.net/eric-pan/)",
            "- 办公室空调维修通知",
            "- 桌游周末报名",
            "- Seeed 开源硬件",
            "- 本地餐饮团购",
        ]
    )

    def boom(*_a, **_k):
        raise AssertionError("company scope must not call LLM gate")

    monkeypatch.setattr("app.llm.call", boom)
    out, meta = rgate.distill_materials(
        "英文站最近发了什么文章有没有链接",
        materials,
        retrieve_scope="company",
    )
    # 默认 broad：所有 scope 放行；company 仍须完整保留链接
    assert meta.get("reason") in ("broad_passthrough", "scope_company_passthrough")
    assert meta.get("applied") is False
    assert "about.geekpark.net/eric-pan" in out
    assert out == materials
