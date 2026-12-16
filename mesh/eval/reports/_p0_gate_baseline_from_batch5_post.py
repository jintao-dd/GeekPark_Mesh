# -*- coding: utf-8 -*-
"""Extract P0 gate BEFORE numbers from DIALOGUE_SUITES_DS_LUNA_batch5_post.json."""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "reports" / "DIALOGUE_SUITES_DS_LUNA_batch5_post.json"
OUT = ROOT / "reports" / "P0_GATE_BEFORE.json"

GATE_IDS = None  # filled: all multi + S1-Q02 + S2-Q03


def main() -> int:
    blob = json.loads(SRC.read_text(encoding="utf-8"))
    rows = [
        r
        for r in blob["rows"]
        if r.get("model") == "deepseek/deepseek-v4.1-flash"
        and (r.get("mode") == "multi" or r.get("id") in ("S1-Q02", "S2-Q03"))
    ]
    dump = sum(1 for r in rows if "materials_scaffold_dump" in (r.get("problems") or []))
    contrad = sum(
        1 for r in rows if "contradict_publish_label" in (r.get("problems") or [])
    )
    problem_n = sum(1 for r in rows if r.get("problems"))
    multi = [r for r in rows if r.get("mode") == "multi"]
    wiki_multi = round(
        sum(float(r.get("wiki_score") or 0) for r in multi) / max(1, len(multi)), 2
    )
    wiki_gate = round(
        sum(float(r.get("wiki_score") or 0) for r in rows) / max(1, len(rows)), 2
    )
    out = {
        "source": str(SRC.name),
        "model": "deepseek/deepseek-v4.1-flash",
        "gate": "multi15 + S1-Q02 + S2-Q03",
        "n": len(rows),
        "n_multi": len(multi),
        "dump_hits": dump,
        "contradict_hits": contrad,
        "problem_hits": problem_n,
        "problem_rate": round(problem_n / max(1, len(rows)), 3),
        "wiki_avg_gate": wiki_gate,
        "wiki_avg_multi": wiki_multi,
        "success_criteria": {
            "dump_hits": 0,
            "contradict_hits": 0,
            "note": "必须两项同时清零才算 P0 通过；wiki 只作旁证不单独宣称提升",
        },
        "rows": [
            {
                "id": r.get("id"),
                "mode": r.get("mode"),
                "wiki_score": r.get("wiki_score"),
                "answer_status": r.get("answer_status"),
                "problems": r.get("problems") or [],
            }
            for r in rows
        ],
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: out[k] for k in out if k != "rows"}, ensure_ascii=False, indent=2))
    print("wrote", OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
