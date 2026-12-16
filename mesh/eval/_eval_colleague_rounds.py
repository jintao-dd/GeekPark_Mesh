# -*- coding: utf-8 -*-
"""多轮可靠性评测：同一题集跑 Rounds 次，汇总均值/稳定性。

用法（容器内）：
  MESH_EVAL_ROUNDS=3 MESH_EVAL_MODELS=... python /tmp/_eval_colleague_rounds.py
"""
from __future__ import annotations

import json
import os
import sys
import time
from collections import Counter, defaultdict
from typing import Any

# 复用单轮脚本
import importlib.util

spec = importlib.util.spec_from_file_location(
    "rel_eval", "/tmp/_eval_colleague_reliability.py"
)
rel = importlib.util.module_from_spec(spec)
assert spec and spec.loader
sys.modules["rel_eval"] = rel
spec.loader.exec_module(rel)

OUT_JSON = "/tmp/_eval_colleague_rounds.json"
OUT_MD = "/tmp/_eval_colleague_rounds.md"
ROUNDS = max(1, int(os.environ.get("MESH_EVAL_ROUNDS") or "3"))


def _log(s: str) -> None:
    sys.stdout.write(s + "\n")
    sys.stdout.flush()


def aggregate(all_rows: list[dict[str, Any]]) -> dict[str, Any]:
    by_model: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in all_rows:
        if r.get("error"):
            continue
        by_model[r["model"]].append(r)
    out = {}
    for m, rs in by_model.items():
        gate_on = sum(1 for r in rs if (r.get("relevance_gate") or {}).get("applied"))
        reasons = Counter(
            str((r.get("relevance_gate") or {}).get("reason") or "missing") for r in rs
        )
        cross = sum(1 for r in rs if r.get("cross_op"))
        cross_text = sum(1 for r in rs if r.get("cross_text_hit"))
        lex = sum(
            1 for r in rs if (r.get("relevance_gate") or {}).get("lexical_fallback")
        )
        dump = sum(
            1 for r in rs if "【已上线周报】" in (r.get("answer_preview") or "")
        )
        statuses = Counter(str(r.get("answer_status") or "unknown") for r in rs)
        out[m] = {
            "n": len(rs),
            "wiki_avg": round(sum(r["wiki_score"] for r in rs) / max(1, len(rs)), 2),
            "latency_avg_ms": int(sum(r["latency_ms"] for r in rs) / max(1, len(rs))),
            "evidence_avg": round(
                sum(int(r.get("evidence_count") or 0) for r in rs) / max(1, len(rs)), 2
            ),
            "grounded_rate": round(
                statuses.get("grounded", 0) / max(1, len(rs)), 2
            ),
            "answer_status": dict(statuses),
            "relevance_gate_applied": gate_on,
            "relevance_gate_rate": round(gate_on / max(1, len(rs)), 2),
            "relevance_gate_reasons": dict(reasons),
            "lexical_fallback_count": lex,
            "cross_op_rate": round(cross / max(1, len(rs)), 2),
            "cross_text_rate": round(cross_text / max(1, len(rs)), 2),
            "materials_dump_penalty_hits": dump,
        }
    return out


def per_question(all_rows: list[dict[str, Any]]) -> dict[str, Any]:
    by_q: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in all_rows:
        if r.get("error"):
            continue
        by_q[r["question"]].append(r)
    out = {}
    for q, rs in by_q.items():
        gate = sum(1 for r in rs if (r.get("relevance_gate") or {}).get("applied"))
        out[q] = {
            "n": len(rs),
            "wiki_avg": round(sum(r["wiki_score"] for r in rs) / max(1, len(rs)), 2),
            "gate_rate": round(gate / max(1, len(rs)), 2),
            "cross_op_rate": round(
                sum(1 for r in rs if r.get("cross_op")) / max(1, len(rs)), 2
            ),
            "models": sorted({r["model"] for r in rs}),
        }
    return out


def to_md(structural: dict[str, Any], summary: dict[str, Any], by_q: dict[str, Any], rounds: int) -> str:
    lines = [
        "# 同事问答多轮评测",
        "",
        f"- 时间：{time.strftime('%Y-%m-%d %H:%M:%S')}",
        f"- rounds：{rounds}",
        f"- 结构检查：{structural.get('ok')}",
        "",
        "## 结构验收",
        "",
    ]
    for name, c in (structural.get("checks") or {}).items():
        lines.append(f"- **{name}**: `{'PASS' if c.get('pass') else 'FAIL'}`")
    lines.extend(["", "## 多模型汇总（跨轮）", ""])
    lines.append(
        "| model | n | wiki | ms | grounded | gate_rate | lex_fb | cross_op | dump |"
    )
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|")
    for m, s in summary.items():
        lines.append(
            f"| {m} | {s['n']} | {s['wiki_avg']} | {s['latency_avg_ms']} | "
            f"{s['grounded_rate']} | {s['relevance_gate_rate']} | "
            f"{s['lexical_fallback_count']} | {s['cross_op_rate']} | "
            f"{s['materials_dump_penalty_hits']} |"
        )
        lines.append(f"  - gate reasons: `{s['relevance_gate_reasons']}`")
    lines.extend(["", "## 按题汇总", ""])
    for q, s in by_q.items():
        lines.append(
            f"- **{q[:48]}…** n={s['n']} wiki={s['wiki_avg']} "
            f"gate={s['gate_rate']} cross_op={s['cross_op_rate']}"
        )
    return "\n".join(lines)


def main() -> int:
    structural = rel.structural_checks()
    _log(f"structural_ok={structural.get('ok')} rounds={ROUNDS}")

    from app import db

    con = db.connect()
    all_rows: list[dict[str, Any]] = []
    try:
        for rd in range(1, ROUNDS + 1):
            _log(f"===== ROUND {rd}/{ROUNDS} =====")
            for model in rel.MODELS:
                _log(f"== model {model}")
                rel._switch_answer(con, model)
                for q in rel.QUESTIONS:
                    _log(f"  Q: {q[:48]}…")
                    try:
                        row = rel.run_one(con, model=model, question=q)
                    except Exception as e:
                        row = {
                            "model": model,
                            "question": q,
                            "error": str(e)[:240],
                            "wiki_score": 0,
                            "latency_ms": 0,
                            "answer_status": "error",
                            "evidence_count": 0,
                            "relevance_gate": {},
                            "answer_preview": "",
                        }
                    row["round"] = rd
                    all_rows.append(row)
                    gate = row.get("relevance_gate") or {}
                    _log(
                        f"    wiki={row.get('wiki_score')} ms={row.get('latency_ms')} "
                        f"status={row.get('answer_status')} cross={row.get('cross_op') or '-'} "
                        f"gate={bool(gate.get('applied'))} reason={gate.get('reason')} "
                        f"lex={bool(gate.get('lexical_fallback'))}"
                    )
    finally:
        try:
            rel._restore_live(con, rel.LIVE_ANSWER)
        except Exception:
            pass
        con.close()

    summary = aggregate(all_rows)
    by_q = per_question(all_rows)
    blob = {
        "structural": structural,
        "rounds": ROUNDS,
        "models": rel.MODELS,
        "questions": rel.QUESTIONS,
        "summary": summary,
        "by_question": by_q,
        "rows": all_rows,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "baseline_compare": {
            "note": "上一轮单次评测（修复前可观测）gate_rate=0 empty_keep 为主；本轮看 gate_rate / lexical_fallback / cross_op",
            "prev_gate_rate": 0.0,
            "prev_cross_op_rate": 0.2,
        },
    }
    with open(OUT_JSON, "w", encoding="utf-8") as f:
        json.dump(blob, f, ensure_ascii=False, indent=2)
    with open(OUT_MD, "w", encoding="utf-8") as f:
        f.write(to_md(structural, summary, by_q, ROUNDS))
    _log(f"wrote {OUT_JSON} {OUT_MD}")
    _log(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if structural.get("ok") else 2


if __name__ == "__main__":
    raise SystemExit(main())
