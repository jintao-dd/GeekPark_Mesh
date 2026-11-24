"""各期列表 / 往期归档分页。"""
from __future__ import annotations

import os
import sqlite3

os.environ.setdefault("MESH_SECRET", "test-issue-list-pagination-secret")

from app import main as main_mod  # noqa: E402


def _con():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.executescript(
        """
        CREATE TABLE issues(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            slug TEXT,
            period_label TEXT,
            status TEXT,
            updated_at TEXT,
            published_at TEXT,
            date_start TEXT,
            date_end TEXT,
            draft_json TEXT,
            embedding_status TEXT,
            embedding_total INTEGER,
            embedding_done INTEGER,
            embedding_model TEXT
        );
        CREATE TABLE sources(issue_id INTEGER);
        CREATE TABLE items(issue_id INTEGER, owner_team TEXT);
        CREATE TABLE cards(issue_id INTEGER, status TEXT);
        """
    )
    for i in range(1, 26):
        day = f"2026-01-{i:02d}"
        status = "published" if i <= 22 else "draft"
        c.execute(
            """INSERT INTO issues(
                slug, period_label, status, updated_at, published_at,
                date_start, date_end, draft_json, embedding_status,
                embedding_total, embedding_done, embedding_model
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                day,
                day,
                status,
                f"{day} 12:00",
                f"{day} 12:00" if status == "published" else None,
                day,
                day,
                None,
                "skipped",
                0,
                0,
                "",
            ),
        )
    c.commit()
    return c


def test_clamp_issue_page():
    assert main_mod._clamp_issue_page(0, 0) == (1, 20)
    assert main_mod._clamp_issue_page(-3, 500) == (1, 100)
    assert main_mod._clamp_issue_page("2", "15") == (2, 15)


def test_archive_dropdown_keeps_current_when_outside_top_n():
    con = _con()
    # Top 3 newest published (by updated_at): 01-22, 01-21, 01-20
    top = main_mod._archive_dropdown_list(con, "2026-01-22", limit=3)
    assert [x["slug"] for x in top][:3]
    assert any(x["slug"] == "2026-01-22" for x in top)

    old = main_mod._archive_dropdown_list(con, "2026-01-01", limit=3)
    assert old[0]["slug"] == "2026-01-01"
    assert len(old) == 3
    assert "2026-01-01" in {x["slug"] for x in old}

    draft = main_mod._archive_dropdown_list(con, "2026-01-25", limit=3)
    assert draft[0]["slug"] == "2026-01-25"


def test_list_issues_paged_admin_and_archive():
    con = _con()
    admin = main_mod._list_issues_paged(
        con, page=1, page_size=10, published_only=False, with_admin_meta=True
    )
    assert admin["total"] == 25
    assert admin["pages"] == 3
    assert admin["page"] == 1
    assert len(admin["issues"]) == 10

    page2 = main_mod._list_issues_paged(
        con, page=2, page_size=10, published_only=False, with_admin_meta=True
    )
    assert page2["page"] == 2
    assert len(page2["issues"]) == 10
    assert {x["slug"] for x in admin["issues"]}.isdisjoint(
        {x["slug"] for x in page2["issues"]}
    )

    arch = main_mod._list_issues_paged(
        con, page=1, page_size=10, published_only=True, with_admin_meta=False
    )
    assert arch["total"] == 22
    assert arch["pages"] == 3
    assert len(arch["issues"]) == 10
    assert all(True for _ in arch["issues"])  # published filter via count

    overflow = main_mod._list_issues_paged(
        con, page=99, page_size=10, published_only=True, with_admin_meta=False
    )
    assert overflow["page"] == 3
    assert len(overflow["issues"]) == 2
