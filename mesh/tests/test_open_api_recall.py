"""对外只读召回 API：鉴权 + search/fetch/list_issues。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest
from fastapi.testclient import TestClient

from app import db
from app.open_api import keys, recall


@pytest.fixture()
def open_db(tmp_path, monkeypatch):
    path = str(tmp_path / "open_api.db")
    monkeypatch.setenv("MESH_DB", path)
    monkeypatch.delenv("MESH_DB_URL", raising=False)
    monkeypatch.setenv("MESH_BASE_URL", "https://mesh.example.test")
    monkeypatch.setenv("MESH_OPEN_API_KEYS", "test-secret-key:demo-partner")
    monkeypatch.setenv("MESH_SECRET", "open-api-test-mesh-secret")
    import app.db_conn as db_conn

    db_conn.DB_PATH = path
    db_conn.MESH_DB_URL = ""
    db.DB_PATH = path
    db.init_db(seed=False)
    con = db.connect()
    db.migrate(con)
    # 一期 Published + FTS 行
    con.execute(
        "INSERT INTO issues(slug,date_start,date_end,period_label,status,published_json,published_at) "
        "VALUES (?,?,?,?,?,?,?)",
        (
            "2026-10-13",
            "2026-10-06",
            "2026-10-13",
            "2026.10.13",
            "published",
            "{}",
            "2026-10-13 12:00:00",
        ),
    )
    con.execute(
        "INSERT INTO search_fts(issue_slug, section, title, body, date_end) VALUES (?,?,?,?,?)",
        (
            "2026-10-13",
            "抽取条目",
            "面壁智能沟通",
            "本周与面壁智能就端侧模型与智能座舱做了交流，记录了若干行业判断。",
            "2026-10-13",
        ),
    )
    con.execute(
        "INSERT INTO search_fts(issue_slug, section, title, body, date_end) VALUES (?,?,?,?,?)",
        (
            "2026-10-13",
            "本期概览",
            "品牌活动进展",
            "品牌创意团队推进线下活动物料与邀请名单。",
            "2026-10-13",
        ),
    )
    con.commit()
    yield con
    con.close()


def test_key_parse_and_resolve(monkeypatch):
    monkeypatch.setenv("MESH_OPEN_API_KEYS", "aaa:alpha,bbb")
    assert keys.open_api_enabled() is True
    p = keys.resolve_api_key("aaa")
    assert p is not None and p.label == "alpha"
    assert keys.resolve_api_key("nope") is None
    assert keys.extract_bearer_or_header("Bearer aaa", None) == "aaa"
    assert keys.extract_bearer_or_header(None, "bbb") == "bbb"


def test_key_label_with_note(monkeypatch):
    monkeypatch.setenv(
        "MESH_OPEN_API_KEYS", "sec1:mesh-try|杜锦涛自测,sec2:partner-a|Acme对接"
    )
    p = keys.resolve_api_key("sec1")
    assert p is not None
    assert p.label == "mesh-try"
    assert p.note == "杜锦涛自测"
    p2 = keys.resolve_api_key("sec2")
    assert p2 is not None and p2.note == "Acme对接"


def test_db_key_create_resolve_revoke_enable_delete(open_db, monkeypatch):
    """后台 DB Key：创建 → 鉴权 → 停用 → 启用 → 删；明文可回看。"""
    monkeypatch.delenv("MESH_OPEN_API_KEYS", raising=False)
    con = open_db
    assert keys.open_api_enabled() is False
    ok, secret, err, kid_new = keys.create_key(
        con, label="partner-acme", note="测试公司", created_by="tester"
    )
    assert ok and secret and not err and kid_new
    con.commit()
    assert keys.open_api_enabled() is True
    p = keys.resolve_api_key(secret, con=con)
    assert p is not None
    assert p.label == "partner-acme"
    assert p.note == "测试公司"
    rows = keys.list_keys_for_admin(con)
    db_rows = [r for r in rows if r["source"] == "db" and r["label"] == "partner-acme"]
    assert len(db_rows) == 1 and db_rows[0]["enabled"] is True
    assert db_rows[0]["has_secret"] is True
    assert db_rows[0]["secret"] == secret
    kid = int(db_rows[0]["id"])
    assert kid == int(kid_new)
    ok_r, sec_r, err_r = keys.reveal_secret(con, kid)
    assert ok_r and sec_r == secret and not err_r
    ok_n, err_n = keys.update_note(con, kid, "更新后的备注")
    assert ok_n and not err_n
    con.commit()
    p_n = keys.resolve_api_key(secret, con=con)
    assert p_n is not None and p_n.note == "更新后的备注"
    ok2, err2 = keys.revoke_key(con, kid)
    assert ok2 and not err2
    con.commit()
    assert keys.resolve_api_key(secret, con=con) is None
    ok3, err3 = keys.enable_key(con, kid)
    assert ok3 and not err3
    con.commit()
    assert keys.resolve_api_key(secret, con=con) is not None
    ok4, err4 = keys.delete_key(con, kid)
    assert ok4 and not err4
    con.commit()
    assert keys.resolve_api_key(secret, con=con) is None
    assert keys.open_api_enabled() is False


def test_usage_by_principal(open_db):
    from app import qa_log

    con = open_db
    qa_log.ensure_schema(con)
    qa_log.record_open_recall(
        con,
        principal_label="mesh-try",
        principal_note="自测",
        tool="mesh_query",
        question="公司最近发生了什么",
        result={"ok": True, "n": 1, "materials": [{"source": "weekly", "title": "T"}], "sources": {"weekly": 1, "crm": 0}, "scope_mode": "feishu_default", "params": {}},
        latency_ms=12,
        channel="open_mcp",
    )
    con.commit()
    usage = keys.usage_by_principal(con, days=7)
    assert any(u["principal"] == "mesh-try" and u["n"] >= 1 for u in usage)


def test_doc_id_roundtrip():
    doc_id = recall.encode_doc_id("2026-10-13", "抽取条目", "面壁智能沟通")
    assert recall.decode_doc_id(doc_id) == ("2026-10-13", "抽取条目", "面壁智能沟通")
    assert recall.decode_doc_id("!!!") is None


def test_recall_search_fetch_list(open_db):
    con = open_db
    listed = recall.list_issues(con, limit=3)
    assert listed["ok"] is True
    assert listed["n"] >= 1
    assert listed["issues"][0]["slug"] == "2026-10-13"
    assert listed["issues"][0]["url"].startswith("https://mesh.example.test/")

    found = recall.search(con, "面壁智能", issue_limit=2, top_k=10)
    assert found["ok"] is True
    assert found["n"] >= 1
    assert found["mode"] == "recall_only"
    hit = next(r for r in found["results"] if "面壁" in r["title"])
    assert hit["id"]
    assert "面壁" in hit["snippet"] or "端侧" in hit["snippet"]
    assert "<mark>" not in hit["snippet"]

    detail = recall.fetch(con, hit["id"])
    assert detail["ok"] is True
    assert "面壁智能" in detail["body"]
    assert detail["url"].endswith("/2026-10-13")


def test_http_routes_require_key_and_search(open_db, monkeypatch):
    # open_db 已设 MESH_DB / KEYS / SECRET；此处只挂路由，避免拉起整站副作用
    from fastapi import FastAPI
    from app.open_api.router import router as open_router

    app = FastAPI()
    app.include_router(open_router)
    client = TestClient(app)

    r = client.get("/api/v1/open/health")
    assert r.status_code == 401

    headers = {"Authorization": "Bearer test-secret-key"}
    r = client.get("/api/v1/open/health", headers=headers)
    assert r.status_code == 200
    assert r.json()["ok"] is True
    assert r.json()["principal"] == "demo-partner"

    r = client.post(
        "/api/v1/open/search",
        headers=headers,
        json={"query": "面壁"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["n"] >= 1
    doc_id = body["results"][0]["id"]

    r = client.post("/api/v1/open/fetch", headers=headers, json={"id": doc_id})
    assert r.status_code == 200
    assert r.json()["ok"] is True
    assert r.json()["body"]

    r = client.get("/api/v1/open/issues?limit=2", headers=headers)
    assert r.status_code == 200
    assert r.json()["n"] >= 1


def test_http_disabled_without_keys(open_db, monkeypatch):
    monkeypatch.delenv("MESH_OPEN_API_KEYS", raising=False)
    from fastapi import FastAPI
    from app.open_api.router import router as open_router

    app = FastAPI()
    app.include_router(open_router)
    client = TestClient(app)
    r = client.get(
        "/api/v1/open/health",
        headers={"Authorization": "Bearer test-secret-key"},
    )
    assert r.status_code == 503


def test_mcp_initialize_list_search_fetch(open_db):
    from fastapi import FastAPI
    from app.open_api.router import router as open_router

    app = FastAPI()
    app.include_router(open_router)
    client = TestClient(app)
    headers = {"Authorization": "Bearer test-secret-key"}

    r = client.post(
        "/api/v1/open/mcp",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}},
        },
    )
    assert r.status_code == 200
    init = r.json()["result"]
    assert init["serverInfo"]["name"] == "mesh-open-recall"
    assert "tools" in init["capabilities"]

    r = client.post(
        "/api/v1/open/mcp",
        headers=headers,
        json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    )
    names = {t["name"] for t in r.json()["result"]["tools"]}
    assert names >= {
        "mesh_query",
        "mesh_search",
        "mesh_fetch",
        "mesh_list_issues",
        "mesh_health",
    }

    r = client.post(
        "/api/v1/open/mcp",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "mesh_query",
                "arguments": {"question": "面壁智能最近有什么进展", "top_k": 5},
            },
        },
    )
    assert r.status_code == 200
    content = r.json()["result"]["content"][0]["text"]
    import json as _json

    queried = _json.loads(content)
    assert queried["ok"] is True
    assert queried["mode"] == "intent_mixed_recall"
    assert queried["n"] >= 1
    assert queried["materials"]
    assert "sources" in queried
    weekly_hits = [m for m in queried["materials"] if m.get("source") == "weekly"]
    assert weekly_hits
    doc_id = weekly_hits[0]["id"]
    assert "面壁" in (weekly_hits[0].get("body") or "") or "面壁" in (
        weekly_hits[0].get("title") or ""
    )

    r = client.post(
        "/api/v1/open/mcp",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "mesh_fetch", "arguments": {"id": doc_id}},
        },
    )
    fetched = _json.loads(r.json()["result"]["content"][0]["text"])
    assert fetched["ok"] is True
    assert "面壁" in fetched["body"]

    r = client.post(
        "/api/v1/open/query",
        headers=headers,
        json={"question": "公司最近发生了什么", "issue_limit": 2},
    )
    assert r.status_code == 200
    assert r.json()["mode"] == "intent_mixed_recall"

    r = client.get("/api/v1/open/mcp/tools", headers=headers)
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_query_merges_crm_materials(open_db, monkeypatch):
    con = open_db

    def fake_crm(con, *, query="", mode="auto", limit=10, **kwargs):
        return {
            "ok": True,
            "empty": False,
            "mode": "person",
            "query": query,
            "text": "CRM hit",
            "source_tier": "crm_prior",
            "owner_line": "思琪 · 硅谷 CRM",
            "items": [
                {
                    "title": "Yu Su",
                    "snippet": "近期沟通：Agent 议题",
                    "kind": "take",
                }
            ],
            "n_hits": 1,
        }

    monkeypatch.setattr("app.agent.crm_search.search_crm", fake_crm)
    out = recall.query(con, "Yu Su 最近有什么", top_k=8, include_crm=True)
    assert out["mode"] == "intent_mixed_recall"
    assert out["sources"]["crm"] >= 1
    crm_rows = [m for m in out["materials"] if m.get("source") == "crm"]
    assert crm_rows
    assert "Yu Su" in crm_rows[0]["title"]
    assert crm_rows[0]["section"].startswith("CRM")


def test_query_default_scope_matches_feishu_mode(open_db):
    """不传 issue_limit → feishu_default；传了 → latest_n。"""
    con = open_db
    out = recall.query(con, "公司最近发生了什么")
    assert out["ok"] is True
    assert out["scope_mode"] == "feishu_default"
    assert out["params"]["issue_limit"] is None
    assert out["params"]["top_k"] == 100

    out2 = recall.query(con, "公司最近发生了什么", issue_limit=2, top_k=5)
    assert out2["scope_mode"] == "latest_n"
    assert out2["params"]["issue_limit"] == 2
    assert out2["params"]["top_k"] == 5
