"""飞书问答库存 = 过闸条目（blocked=0），含草稿期；禁原文。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@contextmanager
def _temp_db():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    from app import db, db_conn

    old_env = os.environ.get("MESH_DB")
    old_url = os.environ.get("MESH_DB_URL")
    old_path = db_conn.DB_PATH
    old_mesh_url = db_conn.MESH_DB_URL
    old_db_path = getattr(db, "DB_PATH", None)
    os.environ["MESH_DB"] = path
    os.environ.pop("MESH_DB_URL", None)
    db_conn.DB_PATH = path
    db_conn.MESH_DB_URL = ""
    db.DB_PATH = path
    db.init_db(seed=False)
    try:
        yield path
    finally:
        if old_env is None:
            os.environ.pop("MESH_DB", None)
        else:
            os.environ["MESH_DB"] = old_env
        if old_url is None:
            os.environ.pop("MESH_DB_URL", None)
        else:
            os.environ["MESH_DB_URL"] = old_url
        db_conn.DB_PATH = old_path
        db_conn.MESH_DB_URL = old_mesh_url or ""
        if old_db_path is not None:
            db.DB_PATH = old_db_path
        try:
            os.unlink(path)
        except OSError:
            pass


@pytest.fixture
def draft_issue_with_items():
    with _temp_db():
        from app import db, item_facts

        con = db.connect()
        try:
            con.execute(
                """INSERT INTO issues(slug, date_start, date_end, period_label, status, version)
                   VALUES(?,?,?,?,?,?)""",
                ("2099-01-01", "2099-01-01", "2099-01-07", "2099.1.7", "draft", "v1"),
            )
            iid = con.execute(
                "SELECT id FROM issues WHERE slug=?", ("2099-01-01",)
            ).fetchone()["id"]
            con.execute(
                """INSERT INTO sources(issue_id, stype, team, title, filename, text, extracted, channel)
                   VALUES(?,?,?,?,?,?,?,?)""",
                (iid, "T6", "编辑部", "测试源", "t.txt", "原文含敏感与公开", 1, "manual"),
            )
            sid = con.execute(
                "SELECT id FROM sources WHERE issue_id=?", (iid,)
            ).fetchone()["id"]
            con.execute(
                """INSERT INTO items(
                     issue_id, source_id, team, stype, zone, level, kind, text, raw_snippet,
                     entities, roles, signals, source_label, pointer, blocked, owner_team, channel
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    iid,
                    sid,
                    "编辑部",
                    "T6",
                    3,
                    "L1",
                    "fact",
                    "测试公司甲：沟通中，推进品牌合作",
                    "测试公司甲：沟通中，推进品牌合作",
                    json.dumps(["测试公司甲"], ensure_ascii=False),
                    json.dumps(["客户"], ensure_ascii=False),
                    json.dumps(["合作"], ensure_ascii=False),
                    "编辑部例会提及",
                    "",
                    0,
                    "编辑部",
                    "manual",
                ),
            )
            con.execute(
                """INSERT INTO items(
                     issue_id, source_id, team, stype, zone, level, kind, text, raw_snippet,
                     entities, roles, signals, source_label, pointer, blocked, owner_team, channel
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    iid,
                    sid,
                    "编辑部",
                    "T6",
                    5,
                    "L3",
                    "fact",
                    "某人年薪200万谈判底线",
                    "某人年薪200万谈判底线",
                    json.dumps(["某人"], ensure_ascii=False),
                    json.dumps([]),
                    json.dumps([]),
                    "编辑部例会提及",
                    "",
                    1,
                    "编辑部",
                    "manual",
                ),
            )
            con.commit()
            n = item_facts.reindex_item_facts(con, iid)
            assert n >= 1
            yield con, iid, "2099-01-01"
        finally:
            con.close()


def test_reindex_draft_includes_blocked0_excludes_blocked1(draft_issue_with_items):
    con, _iid, slug = draft_issue_with_items
    rows = list(
        con.execute(
            "SELECT text_snippet, primary_name FROM item_facts WHERE issue_slug=?",
            (slug,),
        )
    )
    blob = " ".join(f"{r['primary_name']} {r['text_snippet']}" for r in rows)
    assert "测试公司甲" in blob
    assert "年薪" not in blob
    assert "谈判底线" not in blob


def test_item_facts_search_hits_draft(draft_issue_with_items):
    from app import item_facts

    con, _iid, slug = draft_issue_with_items
    hits = item_facts.search(con, "测试公司甲", slug=slug, limit=10)
    assert hits, "draft 过闸条应可检索"
    assert any("测试公司甲" in (h.get("title") or h.get("body") or "") for h in hits)


def test_decide_permission_forbids_raw_allows_filtered():
    from app.agent import permission as permmod
    from app.agent.models import IdentityResult, STATUS_BOUND

    ident = IdentityResult(
        status=STATUS_BOUND,
        channel="feishu_dm",
        primary_team="编辑部",
        display_hint="测",
        feishu_open_id="ou_test",
        mesh_role="viewer",
    )
    perm = permmod.decide_permission(ident)
    assert perm.published_only is False
    assert (perm.data_visibility or {}).get("fact_surface") == "filtered_items"
    forbid = set((perm.data_visibility or {}).get("forbid") or [])
    assert "raw" in forbid and "sources" in forbid
    permmod.assert_filtered_corpus(perm)
