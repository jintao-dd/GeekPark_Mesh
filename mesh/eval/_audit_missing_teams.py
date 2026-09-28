"""Audit Mesh users missing team; propose roster/feishu fills."""
from __future__ import annotations

import json
from app import db
from app.agent.person_resolve import load_roster
from app.agent.dept_team_map import map_department_name, mapped_teams_for_open_id


def main() -> None:
    con = db.connect()
    try:
        rows = con.execute(
            """
            SELECT id, username, display, team, role, feishu_open_id
            FROM users
            WHERE role IN ('viewer','editor','admin','owner')
            ORDER BY id
            """
        ).fetchall()
        roster = {str(p.get("open_id") or "").strip(): p for p in load_roster().get("people") or []}
        missing = []
        filled_preview = []
        for r in rows:
            u = dict(r)
            team = (u.get("team") or "").strip()
            oid = (u.get("feishu_open_id") or "").strip()
            if team:
                continue
            proposed = ""
            source = ""
            if oid and oid in roster:
                teams = roster[oid].get("teams") or []
                if isinstance(teams, list) and teams:
                    raw = str(teams[0]).strip()
                    proposed = map_department_name(raw) or db.normalize_team(raw) or raw
                    source = "roster:" + raw
            if not proposed and oid:
                mapped = mapped_teams_for_open_id(oid)
                if mapped:
                    proposed = mapped[0]
                    source = "feishu_map"
            missing.append(
                {
                    "id": u["id"],
                    "display": u.get("display") or u.get("username"),
                    "open_id": oid[:12] + "…" if oid else "",
                    "has_open_id": bool(oid),
                    "proposed_team": proposed,
                    "source": source,
                }
            )
            if proposed:
                filled_preview.append((u["id"], proposed, source))
        print(
            json.dumps(
                {
                    "n_users": len(rows),
                    "n_missing_team": len(missing),
                    "n_can_autofill": len(filled_preview),
                    "missing": missing,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    finally:
        con.close()


if __name__ == "__main__":
    main()
