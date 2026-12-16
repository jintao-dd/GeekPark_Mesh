"""宽召候选池：排序前应远大于成文最终条数。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import retriever


def test_candidate_pool_wider_than_final(monkeypatch):
    monkeypatch.delenv("MESH_RECALL_CANDIDATES", raising=False)
    assert retriever._recall_candidate_limit(100) >= 200
    assert retriever._recall_candidate_limit(56) >= 200


def test_candidate_pool_env_override(monkeypatch):
    monkeypatch.setenv("MESH_RECALL_CANDIDATES", "180")
    assert retriever._recall_candidate_limit(100) == 180
    monkeypatch.setenv("MESH_RECALL_CANDIDATES", "50")
    # 不低于 final
    assert retriever._recall_candidate_limit(100) == 100
