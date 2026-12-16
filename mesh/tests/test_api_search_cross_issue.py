"""读者页 /api/search 必须跨期，不能被 slug 锁成当期。"""
from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@pytest.fixture()
def search_client(tmp_path, monkeypatch):
    monkeypatch.setenv("MESH_SECRET", "search-cross-issue-test-secret")
    monkeypatch.setenv("MESH_DB", str(tmp_path / "search.db"))
    monkeypatch.delenv("MESH_DB_URL", raising=False)
    # 延迟导入，等 env 就绪
    from app.main import app
    from fastapi.testclient import TestClient

    monkeypatch.setattr("app.main.auth.require", lambda *a, **k: {"u": "t", "r": "viewer"})
    return TestClient(app)


def test_api_search_does_not_lock_slug(search_client):
    seen = {}

    def fake_fts(con, q, slug="", limit=40, **kw):
        seen["q"] = q
        seen["slug"] = slug
        seen["limit"] = limit
        return [
            {
                "issue_slug": "2026-09-01",
                "section": "可同步的关系",
                "title": "往期命中",
                "sn": "…",
                "body": "secret",
                "date_end": "2026-09-01",
            },
            {
                "issue_slug": "2026-10-13",
                "section": "关注了什么",
                "title": "本期命中",
                "sn": "…",
                "body": "secret2",
                "date_end": "2026-10-13",
            },
        ]

    with patch("app.main.search.fts_search", side_effect=fake_fts):
        r = search_client.get("/api/search", params={"q": "助听器", "slug": "2026-10-13"})
    assert r.status_code == 200
    assert seen.get("slug") == ""  # 不得锁当期
    hits = r.json()["hits"]
    assert len(hits) == 2
    assert all("body" not in h for h in hits)
    assert hits[0]["issue_slug"] == "2026-10-13"
