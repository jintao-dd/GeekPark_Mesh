# -*- coding: utf-8 -*-
"""同事问答可靠性修复 · 可查评测（tmesh / 本地 harness）。

产出：
- 结构性指标：Worker 信封是否带 cross_op/n_hits；推送桥会话字段；周报 sticky
- 多模型质量：wiki 启发式、evidence、answer_status、latency、relevance_gate 触发率

用法（容器内）：
  python /tmp/_eval_colleague_reliability.py
"""
from __future__ import annotations

import json
import os
import sys
import time
from collections import Counter, defaultdict
from typing import Any

from app import db, llm, model_settings
from app.agent.harness import run_harness
from app.agent.observability import _answer_status
from app.agent import conversation as conv
from app.agent import session_state as sstore
from app.agent.session_state import SessionContextState
from app.presets import bridge_push_to_dm_session

OPEN_ID = os.environ.get("MESH_HARNESS_OPEN_ID") or "ou_fd65363b8ed1e5ddb93dd56e86a35b9b"
MESH_UID = int(os.environ.get("MESH_HARNESS_USER_ID") or "5")
OUT_JSON = "/tmp/_eval_colleague_reliability.json"
OUT_MD = "/tmp/_eval_colleague_reliability.md"
OUT_JSONL = "/tmp/_eval_colleague_reliability.jsonl"
LIVE_ANSWER = os.environ.get("MESH_LIVE_ANSWER") or "x-ai/grok-4.1-fast-non-reasoning"

MODELS = [
    m.strip()
    for m in (
        os.environ.get("MESH_EVAL_MODELS")
        or "x-ai/grok-4.1-fast-non-reasoning,deepseek/deepseek-v4.1-flash,openai/gpt-5.4"
    ).split(",")
    if m.strip()
]

# 含交叉 / 语义筛选 / 普通周报，便于对比
QUESTIONS = [
    "列出其它团队所有与硅谷BD正在同时接触或者可能潜在同时接触的公司或人的信息。",
    "我最近有出海计划，有没有我们正在沟通的base在新加坡的关于AI硬件的公司或者人？",
    "各团队最近关注了哪些硬件相关话题？",
    "英文站最近发了什么？",
    "商业化团队在跟进的客户里，哪些同时也是编辑部的采访对象？",
]


def _log(s: str) -> None:
    sys.stdout.write(s + "\n")
    sys.stdout.flush()


def _wiki_score(text: str) -> float:
    t = (text or "").strip()
    if not t:
        return 0.0
    score = 5.0
    n = len(t)
    if n < 40:
        score -= 1.5
    elif n > 1800:
        score -= 1.0
    elif 80 <= n <= 900:
        score += 0.8
    if any(k in t[:120] for k in ("结论", "没有", "未找到", "共", "清单", "**")):
        score += 0.6
    if t.count("\n-") + t.count("\n*") >= 2:
        score += 0.5
    if "约略" in t or "不确定" in t or "可能相关" in t:
        score += 0.4  # 语义筛选题诚实说明加分
    if "未在已上线周报中找到" in t and n < 120:
        score -= 1.0
    if "【已上线周报】" in t and "团队:" in t:
        score -= 1.5  # 倒材料脚手架
    return max(0.0, min(10.0, round(score, 2)))


_ORIG_MODEL_FOR_TASK = None
_FORCE_ANSWER: str | None = None


def _patched_model_for_task(task: str = "default") -> str | None:
    t = (task or "default").strip().lower()
    if t in ("answer", "sensitive") and _FORCE_ANSWER:
        return _FORCE_ANSWER
    return _ORIG_MODEL_FOR_TASK(task)


def _switch_answer(con, model: str) -> None:
    global _FORCE_ANSWER, _ORIG_MODEL_FOR_TASK
    model_settings.ensure_catalog(con)
    if model not in model_settings.list_models(con):
        ok, err = model_settings.add_model(con, model)
        if not ok:
            raise RuntimeError(f"add_model {model}: {err}")
        con.commit()
    if _ORIG_MODEL_FOR_TASK is None:
        _ORIG_MODEL_FOR_TASK = llm.model_for_task
        llm.model_for_task = _patched_model_for_task  # type: ignore[assignment]
    _FORCE_ANSWER = model
    llm.model_settings_cache_bust()


def _restore_live(con, model: str) -> None:
    global _FORCE_ANSWER, _ORIG_MODEL_FOR_TASK
    _FORCE_ANSWER = None
    if _ORIG_MODEL_FOR_TASK is not None:
        llm.model_for_task = _ORIG_MODEL_FOR_TASK  # type: ignore[assignment]
        _ORIG_MODEL_FOR_TASK = None
    try:
        model_settings.set_live(con, "answer", model)
        con.commit()
    except Exception:
        pass
    llm.model_settings_cache_bust()


def structural_checks() -> dict[str, Any]:
    """不依赖线上模型的结构修复验收。"""
    out: dict[str, Any] = {"ok": True, "checks": {}}

    # 1) 周报 sticky
    st = SessionContextState(
        last_query="英文站最近发了什么",
        last_source_family="published",
        last_intent="ask_published",
        active_entities=["英文站"],
    )
    rw, meta = conv.sticky_rewrite("详细一点", st)
    out["checks"]["published_sticky"] = {
        "pass": bool(meta.get("sticky") and "英文站" in rw),
        "meta": meta,
        "rewritten": rw[:120],
    }

    # 2) 推送桥
    oid = "ou_eval_bridge_probe"
    bridge_push_to_dm_session(
        open_id=oid,
        question="各团队最近关注了哪些硬件相关话题？",
        answer="评测桥答复样例",
    )
    key = sstore.session_key_of(channel="feishu_dm", feishu_open_id=oid)
    loaded = sstore.load(key)
    out["checks"]["push_dm_bridge"] = {
        "pass": "硬件" in (loaded.last_query or "")
        and loaded.last_source_family == "published",
        "last_query": (loaded.last_query or "")[:80],
        "family": loaded.last_source_family,
        "turns": len(loaded.recent_turns or []),
    }

    # 3) Worker 透传（静态源码断言备查 + 运行时在 harness 里看 payload）
    from app.agent.supervisor import workers as wmod
    import inspect

    src = inspect.getsource(wmod.run_step)
    out["checks"]["worker_passthrough_source"] = {
        "pass": all(k in src for k in ("cross_op", "crm_metric", "n_hits", "mode")),
        "has_cross_op": "cross_op" in src,
        "has_n_hits": "n_hits" in src,
    }

    # 4) relevance gate 结构
    from app.agent import relevance_gate as rg

    out["checks"]["relevance_gate_filterish"] = {
        "pass": rg.looks_filterish("base在新加坡的关于AI硬件的公司")
        and not rg.looks_filterish("英文站发了什么"),
    }

    out["ok"] = all(c.get("pass") for c in out["checks"].values())
    return out


def run_one(con, *, model: str, question: str) -> dict[str, Any]:
    t0 = time.monotonic()
    row = run_harness(
        con,
        {
            "text": question,
            "feishu_open_id": OPEN_ID,
            "mesh_user_id": MESH_UID,
            "channel": "harness",
            "session_id": f"eval-rel-{int(time.time() * 1000)}",
        },
    )
    latency_ms = int((time.monotonic() - t0) * 1000)
    text = str(row.get("display_text") or row.get("text") or "")
    trace = row.get("trace") if isinstance(row.get("trace"), dict) else {}
    mouth = trace.get("mouth") if isinstance(trace.get("mouth"), dict) else {}
    sup = trace.get("supervisor_payload") if isinstance(trace.get("supervisor_payload"), dict) else {}
    tools = row.get("tools_called") or []
    try:
        status = str(_answer_status(row) or "unknown")
    except Exception:
        status = str(row.get("answer_status") or "unknown")
    cross_op = str(trace.get("cross_op") or sup.get("cross_op") or "")
    crm_metric = str(trace.get("crm_metric") or sup.get("crm_metric") or "")
    # 交叉题代理：答复/工具是否真正走了交叉语义（可查，不靠猜测）
    preview_l = text
    cross_text_hit = any(
        k in preview_l
        for k in ("两边都", "交叉", "CRM", "同时接触", "重叠")
    ) and ("crm.search" in tools)

    return {
        "model": model,
        "question": question,
        "latency_ms": latency_ms,
        "answer_len": len(text),
        "answer_preview": text[:400],
        "wiki_score": _wiki_score(text),
        "answer_status": status,
        "evidence_count": int(len(row.get("evidence_refs") or [])),
        "tools_called": list(tools),
        "cross_op": cross_op,
        "crm_metric": crm_metric,
        "cross_text_hit": cross_text_hit,
        "source_tier": str(trace.get("source_tier") or sup.get("source_tier") or ""),
        "relevance_gate": mouth.get("relevance_gate") or {},
        "mouth_source": str(
            trace.get("mouth_source")
            or mouth.get("source")
            or sup.get("mouth_source")
            or ""
        ),
        "timings": (trace.get("timings") if isinstance(trace.get("timings"), dict) else {}),
    }


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    by_model: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        by_model[r["model"]].append(r)
    summary = {}
    for m, rs in by_model.items():
        statuses = Counter(str(r.get("answer_status") or "unknown") for r in rs)
        gate_on = sum(1 for r in rs if (r.get("relevance_gate") or {}).get("applied"))
        gate_reasons = Counter(
            str((r.get("relevance_gate") or {}).get("reason") or "missing") for r in rs
        )
        cross_hit = sum(1 for r in rs if r.get("cross_op"))
        cross_text = sum(1 for r in rs if r.get("cross_text_hit"))
        summary[m] = {
            "n": len(rs),
            "wiki_avg": round(sum(r["wiki_score"] for r in rs) / max(1, len(rs)), 2),
            "latency_avg_ms": int(sum(r["latency_ms"] for r in rs) / max(1, len(rs))),
            "evidence_avg": round(
                sum(int(r.get("evidence_count") or 0) for r in rs) / max(1, len(rs)), 2
            ),
            "answer_status": dict(statuses),
            "relevance_gate_applied": gate_on,
            "relevance_gate_rate": round(gate_on / max(1, len(rs)), 2),
            "relevance_gate_reasons": dict(gate_reasons),
            "cross_op_present": cross_hit,
            "cross_op_rate": round(cross_hit / max(1, len(rs)), 2),
            "cross_text_hit": cross_text,
            "cross_text_rate": round(cross_text / max(1, len(rs)), 2),
            "materials_dump_penalty_hits": sum(
                1 for r in rs if "【已上线周报】" in (r.get("answer_preview") or "")
            ),
        }
    return summary


def to_md(structural: dict[str, Any], summary: dict[str, Any], rows: list[dict[str, Any]]) -> str:
    lines = [
        "# 同事问答可靠性评测",
        "",
        f"- 时间：{time.strftime('%Y-%m-%d %H:%M:%S')}",
        f"- 结构检查通过：{structural.get('ok')}",
        "",
        "## 结构修复验收",
        "",
    ]
    for name, c in (structural.get("checks") or {}).items():
        lines.append(f"- **{name}**: `{'PASS' if c.get('pass') else 'FAIL'}` · {json.dumps(c, ensure_ascii=False)[:200]}")
    lines.extend(["", "## 多模型汇总", ""])
    lines.append("| model | n | wiki_avg | latency_ms | evidence_avg | gate_rate | cross_op_rate | statuses |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|---|")
    for m, s in summary.items():
        lines.append(
            f"| {m} | {s['n']} | {s['wiki_avg']} | {s['latency_avg_ms']} | {s['evidence_avg']} | "
            f"{s['relevance_gate_rate']} | {s['cross_op_rate']} | `{s['answer_status']}` |"
        )
    lines.extend(["", "## 逐题摘录", ""])
    for r in rows:
        lines.append(f"### {r['model']}")
        lines.append(f"- Q: {r['question']}")
        lines.append(
            f"- wiki={r['wiki_score']} latency={r['latency_ms']}ms status={r['answer_status']} "
            f"cross_op={r.get('cross_op') or '-'} gate={bool((r.get('relevance_gate') or {}).get('applied'))}"
        )
        lines.append(f"- preview: {r.get('answer_preview', '')[:280]}")
        lines.append("")
    return "\n".join(lines)


def main() -> int:
    structural = structural_checks()
    _log(f"structural_ok={structural['ok']} checks={list((structural.get('checks') or {}).keys())}")

    con = db.connect()
    rows: list[dict[str, Any]] = []
    try:
        for model in MODELS:
            _log(f"== model {model}")
            _switch_answer(con, model)
            for q in QUESTIONS:
                _log(f"  Q: {q[:48]}…")
                try:
                    row = run_one(con, model=model, question=q)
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
                rows.append(row)
                with open(OUT_JSONL, "a", encoding="utf-8") as f:
                    f.write(json.dumps(row, ensure_ascii=False) + "\n")
                _log(
                    f"    wiki={row.get('wiki_score')} ms={row.get('latency_ms')} "
                    f"status={row.get('answer_status')} cross={row.get('cross_op') or '-'} "
                    f"gate={bool((row.get('relevance_gate') or {}).get('applied'))}"
                )
    finally:
        try:
            _restore_live(con, LIVE_ANSWER)
        except Exception:
            pass
        con.close()

    summary = summarize([r for r in rows if not r.get("error")])
    blob = {
        "structural": structural,
        "models": MODELS,
        "questions": QUESTIONS,
        "summary": summary,
        "rows": rows,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    with open(OUT_JSON, "w", encoding="utf-8") as f:
        json.dump(blob, f, ensure_ascii=False, indent=2)
    md = to_md(structural, summary, rows)
    with open(OUT_MD, "w", encoding="utf-8") as f:
        f.write(md)
    _log(f"wrote {OUT_JSON} {OUT_MD}")
    _log(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if structural.get("ok") else 2


if __name__ == "__main__":
    raise SystemExit(main())
