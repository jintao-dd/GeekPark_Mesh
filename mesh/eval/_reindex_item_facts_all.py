# -*- coding: utf-8 -*-
"""Rebuild item_facts for all issues (draft + published). Safe for Feishu ask corpus."""
from __future__ import annotations

from app import db, item_facts


def main() -> None:
    con = db.connect()
    n = item_facts.reindex_all_item_facts(con)
    with db.write_lock():
        db.commit_retry(con)
    # counts
    try:
        c = con.execute("SELECT COUNT(*) AS c FROM item_facts").fetchone()["c"]
    except Exception:
        c = -1
    con.close()
    print(f"reindexed_rows={n} item_facts_count={c}")


if __name__ == "__main__":
    main()
