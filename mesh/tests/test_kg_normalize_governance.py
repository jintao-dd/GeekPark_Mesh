"""KG normalize + derived governance queue (no mock items)."""
from __future__ import annotations

from app.kg import normalize as kg_normalize
from app.kg import service


def test_guess_kind_person_company_team():
    assert kg_normalize.guess_kind("张三", "auto") == "person"
    assert kg_normalize.guess_kind("阿里巴巴集团", None) == "company"
    assert kg_normalize.guess_kind("商业化团队", "auto") == "team"
    assert kg_normalize.guess_kind("已标注公司", "company") == "company"


def test_name_similarity_and_duplicates():
    ents = [
        {"id": "ent:阿里", "db_id": 1, "name": "阿里", "aliases": [], "kind": "company", "db_kind": "company"},
        {"id": "ent:阿里巴巴", "db_id": 2, "name": "阿里巴巴", "aliases": ["阿里"], "kind": "company", "db_kind": "company"},
        {"id": "ent:无关", "db_id": 3, "name": "面壁智能", "aliases": [], "kind": "company", "db_kind": "company"},
    ]
    dups = kg_normalize.duplicate_pairs(ents, min_score=0.82, limit=10)
    assert dups
    assert dups[0]["kind"] == "duplicate"
    assert dups[0]["source"] == "derived"
    names = {dups[0]["entity_a"]["name"], dups[0]["entity_b"]["name"]}
    assert "阿里" in names and "阿里巴巴" in names


def test_unclassified_uses_db_kind():
    ents = [
        {
            "id": "ent:李四",
            "db_id": 9,
            "name": "李四",
            "kind": "person",  # display already guessed
            "db_kind": "auto",
            "roles": "",
            "aliases": [],
        },
        {
            "id": "ent:OK",
            "db_id": 10,
            "name": "OK公司",
            "kind": "company",
            "db_kind": "company",
            "roles": "",
            "aliases": [],
        },
    ]
    items = kg_normalize.unclassified_items(ents, limit=10)
    assert len(items) == 1
    assert items[0]["entity"]["name"] == "李四"
    assert items[0]["suggested_kind"] == "person"


def test_weak_and_orphan_derived():
    ents = [
        {"id": "ent:A", "db_id": 1, "name": "A", "kind": "company"},
        {"id": "ent:B", "db_id": 2, "name": "B", "kind": "person"},
        {"id": "ent:C", "db_id": 3, "name": "C", "kind": "auto"},
    ]
    rels = [
        {
            "id": "rel:1",
            "title": "弱关联样例",
            "weak": True,
            "confidence": 0.4,
            "source_entity": "ent:A",
            "target_entity": "ent:B",
            "issue_slug": "w1",
        }
    ]
    weak = kg_normalize.weak_relation_items(rels, limit=5)
    assert len(weak) == 1 and weak[0]["source"] == "derived"
    orphans = kg_normalize.orphan_items(ents, rels, limit=5)
    assert any(o["entity"]["id"] == "ent:C" for o in orphans)


def test_governance_preview_no_mock(monkeypatch):
    ents = [
        {"id": "ent:甲", "db_id": 1, "name": "甲科技", "kind": "company", "db_kind": "auto", "roles": "", "aliases": []},
        {"id": "ent:甲科技公司", "db_id": 2, "name": "甲科技公司", "kind": "company", "db_kind": "company", "roles": "", "aliases": ["甲科技"]},
        {"id": "ent:孤", "db_id": 3, "name": "孤岛", "kind": "auto", "db_kind": "auto", "roles": "", "aliases": []},
    ]
    rels = [
        {
            "id": "rel:w",
            "title": "外部弱关联",
            "weak": True,
            "confidence": 0.3,
            "source_entity": "ent:甲",
            "target_entity": "ent:甲科技公司",
            "issue_slug": "",
        }
    ]
    items = service._governance_preview(ents, rels)
    assert items
    assert all(i.get("source") == "derived" for i in items)
    kinds = {i["kind"] for i in items}
    assert "duplicate" in kinds or "unclassified" in kinds or "low_confidence" in kinds


def test_apply_entity_kind_rejects_auto():
    assert service.apply_entity_kind(1, "auto")["ok"] is False
    assert service.apply_entity_kind(1, "nope")["ok"] is False


def test_published_relation_prefers_stored_type_and_confidence(monkeypatch):
    """Projection should keep pipeline relation_type / confidence when present."""
    sample = {
        "slug": "w-test",
        "period_label": "测试周",
        "published_json": (
            '{"relations":[{"title":"甲 · 乙","teams":["商业化团队"],'
            '"weak":false,"relation_type":"works_with","confidence":0.42}]}'
        ),
        "published_at": "2026-01-01",
        "updated_at": "2026-01-01",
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
    assert len(rels) == 1
    assert rels[0]["type"] == "works_with"
    assert abs(float(rels[0]["confidence"]) - 0.42) < 1e-6
    assert rels[0]["weak"] is True  # conf < 0.7 promotes weak for governance
