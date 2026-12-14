"""KG Batches A–E: register split, dirty names, soft merge, evidence projection."""
from __future__ import annotations

from app import db
from app.kg import normalize as kg_normalize
from app.kg import service


def test_register_entities_splits_relation_titles():
    names = db._entity_names_from_relation_title("面壁智能 · 商业化团队")
    assert "面壁智能" in names
    assert "商业化团队" in names
    assert "面壁智能 · 商业化团队" not in names


def test_register_entities_keeps_simple_name():
    names = db._entity_names_from_relation_title("Notta")
    assert names == {"Notta"}


def test_dirty_name_items():
    ents = [
        {"id": "ent:dirty", "db_id": 1, "name": "甲 · 乙", "kind": "auto"},
        {"id": "ent:clean", "db_id": 2, "name": "面壁智能", "kind": "company"},
    ]
    items = kg_normalize.dirty_name_items(ents, limit=10)
    assert len(items) == 1
    assert items[0]["kind"] == "dirty_name"
    assert "甲" in items[0]["suggested_parts"] or "乙" in items[0]["suggested_parts"]


def test_weak_review_deep_link():
    rels = [
        {
            "id": "rel:1",
            "title": "弱",
            "weak": True,
            "confidence": 0.3,
            "source_entity": "ent:A",
            "target_entity": "ent:B",
            "issue_slug": "2026-w1",
        }
    ]
    items = kg_normalize.weak_relation_items(rels)
    assert items[0]["actions"]["review"].endswith("#weakBox")
    assert "edge=rel:1" in items[0]["actions"]["graph"]


def test_evidence_passthrough(monkeypatch):
    sample = {
        "slug": "w-ev",
        "period_label": "证据周",
        "published_json": (
            '{"relations":[{"title":"甲 · 乙","teams":["编辑部"],"weak":true,'
            '"relation_type":"external_weak","confidence":0.5,'
            '"item_ids":[11,22],'
            '"provenance_ok":true,'
            '"evidence":[{"item_id":11,"team":"编辑部","snippet":"谈了端侧"}]}]}'
        ),
        "published_at": "2026-01-02",
        "updated_at": "2026-01-02",
    }

    class _FakeCon:
        def execute(self, *_a, **_k):
            class _R:
                def fetchall(self_inner):
                    return [sample]

            return _R()

        def close(self):
            pass

    monkeypatch.setattr(service.db, "connect", lambda: _FakeCon())
    rels = service.load_published_relations(1)
    assert rels[0]["item_ids"] == [11, 22]
    assert rels[0]["evidence"][0]["snippet"] == "谈了端侧"
    assert rels[0]["provenance_ok"] is True
    edge = service._edge_from_rel(rels[0])
    assert edge["evidence"][0]["item_id"] == 11


def test_soft_merge_and_aliases_roundtrip(tmp_path, monkeypatch):
    """Use an isolated SQLite file so we don't touch prod/local mesh.db."""
    import sqlite3

    db_path = tmp_path / "kg_merge.db"
    con = sqlite3.connect(str(db_path))
    con.row_factory = sqlite3.Row
    con.execute(
        "CREATE TABLE entities("
        "id INTEGER PRIMARY KEY, name TEXT UNIQUE, kind TEXT, roles TEXT, "
        "first_issue TEXT, listed INTEGER DEFAULT 0, aliases TEXT, merged_into INTEGER)"
    )
    con.execute(
        "INSERT INTO entities(id,name,kind,aliases) VALUES(1,'面壁','company','[]')"
    )
    con.execute(
        "INSERT INTO entities(id,name,kind,aliases) VALUES(2,'面壁智能','company','[\"面壁AI\"]')"
    )
    con.commit()
    con.close()

    class _Con:
        def __init__(self):
            self._c = sqlite3.connect(str(db_path))
            self._c.row_factory = sqlite3.Row

        def execute(self, *a, **k):
            return self._c.execute(*a, **k)

        def commit(self):
            self._c.commit()

        def rollback(self):
            self._c.rollback()

        def close(self):
            self._c.close()

    monkeypatch.setattr(service.db, "connect", lambda: _Con())

    aliases = service.apply_entity_aliases(1, ["MiniMax", "面壁"])
    assert aliases["ok"] is True
    assert "MiniMax" in aliases["entity"]["aliases"]

    merged = service.soft_merge_entities(1, 2)
    assert merged["ok"] is True
    assert "面壁智能" in merged["keep"]["aliases"]
    assert merged["merged"]["merged_into"] == 1

    # merged entity hidden from default load
    # load_entities uses connect — still patched
    # But SELECT may pull both; merged_into filter should drop #2
    # Re-open via patched connect by inserting another check:
    c = _Con()
    row = c.execute("SELECT merged_into, aliases FROM entities WHERE id=2").fetchone()
    assert int(row["merged_into"]) == 1
    keep_aliases = c.execute("SELECT aliases FROM entities WHERE id=1").fetchone()["aliases"]
    assert "面壁智能" in keep_aliases
    c.close()


def test_governance_includes_dirty(monkeypatch):
    ents = [
        {"id": "ent:d", "db_id": 1, "name": "甲 · 乙", "kind": "auto", "db_kind": "auto", "roles": "", "aliases": []},
    ]
    items = service._governance_preview(ents, [])
    assert any(i["kind"] == "dirty_name" for i in items)
    summary = service.governance_summary(items)
    assert summary["dirty_name"] >= 1
