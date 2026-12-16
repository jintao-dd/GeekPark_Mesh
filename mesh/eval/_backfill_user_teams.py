"""Sync Mesh users.team for the whole Feishu company directory (~69).

- Existing Mesh rows with empty team: fill from roster or Feishu dept map.
- Directory people not yet in Mesh users: insert viewer stubs (fs_<oid>) with team.
- Never overwrite a non-empty users.team.

Usage (inside container / with PYTHONPATH=mesh):
  python -m eval._backfill_user_teams          # dry-run
  python -m eval._backfill_user_teams --apply  # write
"""
from __future__ import annotations

import json
from typing import Any

from app import db
from app.agent.person_resolve import load_roster
from app.agent.dept_team_map import map_department_name, map_department_ids


def _roster_by_oid() -> dict[str, dict]:
    return {
        str(p.get("open_id") or "").strip(): p
        for p in load_roster().get("people") or []
        if str(p.get("open_id") or "").strip()
    }


def _parent_lookup(departments: list[dict]) -> dict[str, str]:
    return {
        str(d.get("open_department_id") or "").strip(): str(
            d.get("parent_department_id") or ""
        ).strip()
        for d in departments or []
        if str(d.get("open_department_id") or "").strip()
    }


def propose_team_for_person(
    *,
    open_id: str,
    person: dict | None,
    roster_by_oid: dict[str, dict],
    parent_lookup: dict[str, str],
) -> tuple[str, str]:
    oid = (open_id or "").strip()
    if oid and oid in roster_by_oid:
        teams = roster_by_oid[oid].get("teams") or []
        if isinstance(teams, list) and teams:
            raw = str(teams[0]).strip()
            if raw:
                proposed = map_department_name(raw) or db.normalize_team(raw) or raw
                if proposed:
                    return proposed.strip(), f"roster:{raw}"
    if person:
        ids = [str(x).strip() for x in (person.get("department_ids") or []) if str(x).strip()]
        mapped = map_department_ids(ids, parent_lookup=parent_lookup)
        if mapped:
            return mapped[0], "feishu_dept"
    return "", ""


def _stub_username(open_id: str) -> str:
    oid = (open_id or "").strip()
    return "fs_" + (oid[-10:] if len(oid) >= 10 else oid or "unknown")


def main(*, apply: bool = False) -> None:
    from app.agent.feishu_hands import org_directory as od

    con = db.connect()
    try:
        departments, people = od.load_directory(force=True)
        parent_lookup = _parent_lookup(list(departments or []))
        roster_by_oid = _roster_by_oid()
        by_oid = {
            str(r["feishu_open_id"] or "").strip(): dict(r)
            for r in con.execute(
                """SELECT id, username, display, team, role, feishu_open_id FROM users
                   WHERE feishu_open_id IS NOT NULL AND feishu_open_id != ''"""
            ).fetchall()
            if str(r["feishu_open_id"] or "").strip()
        }

        updates: list[dict[str, Any]] = []
        inserts: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []
        already_ok: list[dict[str, Any]] = []

        for p in people or []:
            if not isinstance(p, dict):
                continue
            oid = str(p.get("open_id") or "").strip()
            if not oid:
                continue
            name = str(p.get("name") or "").strip() or oid
            mesh = by_oid.get(oid)
            team, source = propose_team_for_person(
                open_id=oid,
                person=p,
                roster_by_oid=roster_by_oid,
                parent_lookup=parent_lookup,
            )

            if mesh:
                cur = (mesh.get("team") or "").strip()
                if cur:
                    already_ok.append(
                        {
                            "id": mesh["id"],
                            "display": mesh.get("display") or name,
                            "team": cur,
                        }
                    )
                    continue
                if not team:
                    skipped.append(
                        {
                            "action": "update",
                            "id": mesh["id"],
                            "display": mesh.get("display") or name,
                            "reason": "no roster/dept map",
                        }
                    )
                    continue
                updates.append(
                    {
                        "id": mesh["id"],
                        "display": mesh.get("display") or name,
                        "team": team,
                        "source": source,
                    }
                )
                if apply:
                    con.execute(
                        "UPDATE users SET team=? WHERE id=? AND (team IS NULL OR team='')",
                        (team, mesh["id"]),
                    )
                continue

            # directory-only → create Mesh stub so Ask/push share the same team row
            if not team:
                skipped.append(
                    {
                        "action": "insert",
                        "display": name,
                        "open_id": oid[:12] + "…",
                        "reason": "no roster/dept map",
                    }
                )
                continue
            uname = _stub_username(oid)
            # username collision (rare): lengthen from open_id
            for candidate in (
                uname,
                "fs_" + oid.replace("-", "")[-16:],
                "fs_" + oid.replace("-", "")[-24:],
            ):
                if not con.execute(
                    "SELECT id FROM users WHERE username=? LIMIT 1", (candidate,)
                ).fetchone():
                    uname = candidate
                    break
            else:
                skipped.append(
                    {
                        "action": "insert",
                        "display": name,
                        "open_id": oid[:12] + "…",
                        "reason": "username collision",
                    }
                )
                continue
            row = {
                "username": uname,
                "display": name,
                "team": team,
                "source": source,
                "open_id": oid[:12] + "…",
            }
            inserts.append(row)
            if apply:
                con.execute(
                    """INSERT INTO users(username,display,role,feishu_open_id,team)
                       VALUES(?,?,?,?,?)""",
                    (uname, name, "viewer", oid, team),
                )

        if apply:
            con.commit()

        print(
            json.dumps(
                {
                    "apply": apply,
                    "n_directory": len([p for p in (people or []) if isinstance(p, dict) and str(p.get("open_id") or "").strip()]),
                    "n_already_ok": len(already_ok),
                    "n_would_update": len(updates),
                    "n_would_insert": len(inserts),
                    "n_updated": len(updates) if apply else 0,
                    "n_inserted": len(inserts) if apply else 0,
                    "n_skipped": len(skipped),
                    "updates": updates,
                    "inserts": inserts,
                    "skipped": skipped,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    finally:
        con.close()


if __name__ == "__main__":
    import sys

    main(apply="--apply" in sys.argv)
