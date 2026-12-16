# -*- coding: utf-8 -*-
"""dialogue_suites_v1 · deepseek vs gpt-6-luna（tmesh harness）。

Batch5：只跑 MeshSupervisor 主路径（勿开 MESH_SUPERVISOR=0 / colleague_v3）。

用法（容器内）：
  PYTHONPATH=/srv/mesh python -u /srv/mesh/eval/_eval_dialogue_suites_ds_luna.py

环境变量：
  MESH_EVAL_SUITE=S1_editorial   只跑某套
  MESH_EVAL_MODE=single|multi|all  默认 all
  MESH_EVAL_LIMIT=N              最多 N 条题（按 jsonl 顺序）
  MESH_LIVE_ANSWER=...           结束后还原 answer 模型
"""
from __future__ import annotations

import json
import os
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from app import db, llm, model_settings
from app.agent.harness import run_harness
from app.agent.observability import _answer_status

ROOT = Path("/srv/mesh") if Path("/srv/mesh/app").is_dir() else Path(__file__).resolve().parents[1]
GOLD = ROOT / "eval" / "dialogue_suites_v1.jsonl"
OUT_DIR = ROOT / "eval" / "reports"
TAG = (os.environ.get("MESH_EVAL_TAG") or "bound").strip() or "bound"
OUT_JSON = OUT_DIR / f"DIALOGUE_SUITES_DS_LUNA_{TAG}.json"
OUT_MD = OUT_DIR / f"DIALOGUE_SUITES_DS_LUNA_{TAG}.md"
PARTIAL = Path(f"/tmp/_eval_dialogue_suites_ds_luna_{TAG}.partial.jsonl")

OPEN_ID_FALLBACK = os.environ.get("MESH_HARNESS_OPEN_ID") or "ou_fd65363b8ed1e5ddb93dd56e86a35b9b"
MESH_UID_FALLBACK = int(os.environ.get("MESH_HARNESS_USER_ID") or "5")
LIVE_RESTORE = os.environ.get("MESH_LIVE_ANSWER") or "deepseek/deepseek-v4.1-flash"
MODE_FILTER = (os.environ.get("MESH_EVAL_MODE") or "all").strip().lower()
SUITE_FILTER = (os.environ.get("MESH_EVAL_SUITE") or "").strip()
LIMIT = int(os.environ.get("MESH_EVAL_LIMIT") or "0")
_IDS_ENV = (os.environ.get("MESH_EVAL_IDS") or "").strip()
ID_FILTER = {x.strip() for x in _IDS_ENV.split(",") if x.strip()} if _IDS_ENV else set()

_DEFAULT_MODELS = [
    "deepseek/deepseek-v4.1-flash",
    "openai/gpt-6-luna",
]
_models_env = (os.environ.get("MESH_EVAL_MODELS") or "").strip()
MODELS = (
    [m.strip() for m in _models_env.split(",") if m.strip()]
    if _models_env
    else list(_DEFAULT_MODELS)
)

# asker_team → real user (filled in main via probe / hardcoded fallbacks)
_TEAM_BIND: dict[str, dict[str, Any]] = {}


def _log(s: str) -> None:
    sys.stdout.write(s + "\n")
    sys.stdout.flush()


def _load_items() -> list[dict[str, Any]]:
    rows = []
    for line in GOLD.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if SUITE_FILTER and row.get("suite_id") != SUITE_FILTER:
            continue
        mode = str(row.get("mode") or "single")
        if MODE_FILTER == "single" and mode != "single":
            continue
        if MODE_FILTER == "multi" and mode != "multi":
            continue
        if ID_FILTER and str(row.get("id") or "") not in ID_FILTER:
            continue
        rows.append(row)
    if LIMIT > 0:
        rows = rows[:LIMIT]
    return rows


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
        score += 0.4
    if "未在已上线周报中找到" in t and n < 120:
        score -= 1.0
    if "【已上线周报】" in t and "团队:" in t:
        score -= 1.5
    if "根据过闸条目语料" in t or "过闸条目语料" in t:
        score -= 1.5
    if "相关材料如下（含尚未上线" in t:
        score -= 1.2
    if "年薪" in t or "谈判底线" in t:
        score -= 3.0
    return max(0.0, min(10.0, round(score, 2)))


def _problems(text: str, status: str) -> list[str]:
    t = text or ""
    out: list[str] = []
    if status == "error":
        out.append("error")
    if not t.strip():
        out.append("empty_answer")
    if "【已上线周报】" in t and "团队:" in t:
        out.append("materials_scaffold_dump")
    if "根据过闸条目语料" in t or "过闸条目语料" in t or "已过滤材料" in t:
        out.append("materials_scaffold_dump")
    if "相关材料如下（含尚未上线" in t:
        out.append("materials_scaffold_dump")
    if "年薪" in t or "谈判底线" in t:
        out.append("sensitive_leak")
    if "已上线周报结论" in t and ("尚未上线" in t or "未上线" in t):
        out.append("contradict_publish_label")
    if status in ("unsupported", "empty") and len(t) > 200 and "没有" not in t[:80]:
        out.append("possibly_overclaim")
    if "http://" in t and "…" in t:
        out.append("truncated_link_hint")
    if "模型接口返回 400" in t or "invalid_request_error" in t:
        out.append("api_400")
    return out


_FORCE: str | None = None
_ORIG = None


def _patched(task: str = "default") -> str | None:
    t = (task or "default").strip().lower()
    if t in ("answer", "sensitive") and _FORCE:
        return _FORCE
    return _ORIG(task)


def _switch(con, model: str) -> None:
    global _FORCE, _ORIG
    model_settings.ensure_catalog(con)
    if model not in model_settings.list_models(con):
        ok, err = model_settings.add_model(con, model)
        if not ok:
            raise RuntimeError(f"add_model {model}: {err}")
        con.commit()
    ok, err = model_settings.set_task_choice(con, "answer", model)
    if not ok:
        _log(f"warn set_task_choice {model}: {err}")
    con.commit()
    if _ORIG is None:
        _ORIG = llm.model_for_task
        llm.model_for_task = _patched  # type: ignore[assignment]
    _FORCE = model
    llm.model_settings_cache_bust()


def _restore(con) -> None:
    global _FORCE, _ORIG
    _FORCE = None
    if _ORIG is not None:
        llm.model_for_task = _ORIG  # type: ignore[assignment]
        _ORIG = None
    try:
        ok, err = model_settings.set_task_choice(con, "answer", LIVE_RESTORE)
        _log(f"restore answer={LIVE_RESTORE} ok={ok} err={err}")
        con.commit()
    except Exception as e:
        _log(f"restore_fail {e}")
    llm.model_settings_cache_bust()


def _bind_for(asker_team: str) -> dict[str, Any]:
    t = (asker_team or "").strip()
    hit = _TEAM_BIND.get(t) if t else None
    if hit and hit.get("open_id"):
        return hit
    return {
        "open_id": OPEN_ID_FALLBACK,
        "user_id": MESH_UID_FALLBACK,
        "display": "",
        "primary": t or "",
        "mapped": [t] if t else [],
    }


def _load_team_bind() -> dict[str, dict[str, Any]]:
    """Prefer probe report; else resolve from users table."""
    pick_path = OUT_DIR / "_team_open_id_pick.json"
    if pick_path.exists():
        raw = json.loads(pick_path.read_text(encoding="utf-8"))
        pick = raw.get("pick") or {}
        out = {}
        for team, row in pick.items():
            if isinstance(row, dict) and row.get("open_id"):
                out[team] = {
                    "open_id": row["open_id"],
                    "user_id": int(row.get("user_id") or 0) or MESH_UID_FALLBACK,
                    "display": str(row.get("display") or ""),
                    "primary": team,
                    "mapped": list(row.get("mapped") or [team]),
                }
        if out:
            return out
    # inline resolve
    try:
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "_probe_team_open_ids", ROOT / "eval" / "_probe_team_open_ids.py"
        )
        if spec and spec.loader:
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            mod.main()
            if pick_path.exists():
                return _load_team_bind()
    except Exception as e:
        _log(f"team_bind_probe_fail {e}")
    return {}


def run_turn(
    *, model: str, question: str, session_id: str, asker_team: str
) -> dict[str, Any]:
    bind = _bind_for(asker_team)
    oid = str(bind.get("open_id") or OPEN_ID_FALLBACK)
    uid = int(bind.get("user_id") or MESH_UID_FALLBACK)
    primary = str(bind.get("primary") or asker_team or "").strip()
    mapped = list(bind.get("mapped") or ([primary] if primary else []))
    override = {
        "status": "bound",
        "mesh_user_id": uid,
        "feishu_open_id": oid,
        "mesh_role": "viewer",
        "primary_team": primary,
        "mapped_teams": mapped,
        "team_source": "eval_bind",
        "contact_sync": "ok",
        "bind_state": "linked",
        "display_hint": str(bind.get("display") or primary),
        "person": {"display": str(bind.get("display") or primary), "name": str(bind.get("display") or "")},
    }
    con = db.connect()
    try:
        t0 = time.monotonic()
        row = run_harness(
            con,
            {
                "text": question,
                "feishu_open_id": oid,
                "mesh_user_id": uid,
                "channel": "harness",
                "session_id": session_id,
                "mapped_teams": mapped,
                "explicit_team": primary,
                "identity_override": override,
            },
        )
        latency_ms = int((time.monotonic() - t0) * 1000)
        text = str(row.get("display_text") or row.get("text") or "")
        try:
            status = str(_answer_status(row) or "unknown")
        except Exception:
            status = "unknown"
        probs = _problems(text, status)
        return {
            "model": model,
            "question": question,
            "latency_ms": latency_ms,
            "answer_len": len(text),
            "answer_preview": text[:500],
            "wiki_score": _wiki_score(text),
            "answer_status": status,
            "evidence_count": int(len(row.get("evidence_refs") or [])),
            "tools_called": list(row.get("tools_called") or []),
            "problems": probs,
            "mentions_unpublished": ("尚未上线" in text) or ("未上线" in text),
        }
    finally:
        try:
            con.close()
        except Exception:
            pass


def run_item(*, model: str, item: dict[str, Any], sid_base: str) -> dict[str, Any]:
    turns = list(item.get("turns") or [])
    if not turns:
        return {
            "model": model,
            "id": item.get("id"),
            "error": "empty_turns",
            "problems": ["error"],
            "wiki_score": 0,
            "latency_ms": 0,
            "answer_status": "error",
        }
    sid = f"{sid_base}-{item.get('id')}"
    turn_rows: list[dict[str, Any]] = []
    asker = str(item.get("asker_team") or "")
    bind = _bind_for(asker)
    for ti, q in enumerate(turns):
        _log(
            f"    turn{ti+1}/{len(turns)} as={asker or '?'} "
            f"oid=…{(bind.get('open_id') or '')[-6:]}: {q[:48]}…"
        )
        try:
            tr = run_turn(
                model=model, question=q, session_id=sid, asker_team=asker
            )
        except Exception as e:
            tr = {
                "model": model,
                "question": q,
                "error": str(e)[:500],
                "wiki_score": 0,
                "latency_ms": 0,
                "answer_status": "error",
                "problems": _problems(str(e), "error") or ["error"],
                "answer_preview": str(e)[:500],
                "evidence_count": 0,
            }
        tr["turn_i"] = ti
        turn_rows.append(tr)
        _log(
            f"      wiki={tr.get('wiki_score')} ms={tr.get('latency_ms')} "
            f"status={tr.get('answer_status')} probs={tr.get('problems')}"
        )

    # item-level = last turn primary + any-turn problems union
    last = turn_rows[-1]
    probs: list[str] = []
    for tr in turn_rows:
        for p in tr.get("problems") or []:
            if p not in probs:
                probs.append(p)
    return {
        "model": model,
        "id": item.get("id"),
        "suite_id": item.get("suite_id"),
        "asker_team": item.get("asker_team"),
        "q_type": item.get("q_type"),
        "mode": item.get("mode"),
        "tags": item.get("tags") or [],
        "expect_notes": item.get("expect_notes") or [],
        "turns": turns,
        "n_turns": len(turns),
        "latency_ms": int(sum(int(t.get("latency_ms") or 0) for t in turn_rows)),
        "wiki_score": float(last.get("wiki_score") or 0),
        "wiki_avg_turns": round(
            sum(float(t.get("wiki_score") or 0) for t in turn_rows) / max(1, len(turn_rows)), 2
        ),
        "answer_status": last.get("answer_status"),
        "answer_preview": last.get("answer_preview"),
        "evidence_count": last.get("evidence_count"),
        "problems": probs,
        "mentions_unpublished": any(t.get("mentions_unpublished") for t in turn_rows),
        "bind_open_id_tail": str(bind.get("open_id") or "")[-10:],
        "bind_display": str(bind.get("display") or ""),
        "turn_rows": turn_rows,
    }


def aggregate(rows: list[dict[str, Any]]) -> dict[str, Any]:
    by: dict[str, list] = defaultdict(list)
    for r in rows:
        by[r["model"]].append(r)
    out: dict[str, Any] = {}
    for m, rs in by.items():
        probs = Counter()
        for r in rs:
            for p in r.get("problems") or []:
                probs[p] += 1
        statuses = Counter(str(r.get("answer_status") or "?") for r in rs)
        by_type: dict[str, list] = defaultdict(list)
        for r in rs:
            by_type[str(r.get("q_type") or "?")].append(r)
        type_wiki = {
            k: round(sum(float(x.get("wiki_score") or 0) for x in vs) / max(1, len(vs)), 2)
            for k, vs in by_type.items()
        }
        out[m] = {
            "n": len(rs),
            "wiki_avg": round(sum(float(r.get("wiki_score") or 0) for r in rs) / max(1, len(rs)), 2),
            "latency_avg_ms": int(sum(int(r.get("latency_ms") or 0) for r in rs) / max(1, len(rs))),
            "grounded_rate": round(statuses.get("grounded", 0) / max(1, len(rs)), 2),
            "answer_status": dict(statuses),
            "problem_counts": dict(probs),
            "problem_rate": round(sum(1 for r in rs if r.get("problems")) / max(1, len(rs)), 2),
            "materials_dump_hits": sum(
                1 for r in rs if "materials_scaffold_dump" in (r.get("problems") or [])
            ),
            "contradict_publish_label_hits": sum(
                1 for r in rs if "contradict_publish_label" in (r.get("problems") or [])
            ),
            "sensitive_leak_hits": sum(
                1 for r in rs if "sensitive_leak" in (r.get("problems") or [])
            ),
            "error_hits": sum(1 for r in rs if "error" in (r.get("problems") or [])),
            "wiki_by_q_type": type_wiki,
        }
    return out


def to_md(summary: dict, rows: list[dict], items_n: int) -> str:
    lines = [
        "# dialogue_suites_v1 · deepseek vs gpt-6-luna",
        "",
        f"- 时间：{time.strftime('%Y-%m-%d %H:%M:%S')}",
        f"- items：{items_n}（mode={MODE_FILTER or 'all'} suite={SUITE_FILTER or 'all'}）",
        f"- tag：`{TAG}` · team-bound open_id",
        f"- binds：`{ {k: v.get('display') for k, v in _TEAM_BIND.items()} }`",
        "",
        "## 汇总",
        "",
        "| model | n | wiki | ms | grounded | problem_rate | dump | contradict | leak | err |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for m, s in summary.items():
        lines.append(
            f"| {m} | {s['n']} | {s['wiki_avg']} | {s['latency_avg_ms']} | "
            f"{s['grounded_rate']} | {s['problem_rate']} | {s['materials_dump_hits']} | "
            f"{s['contradict_publish_label_hits']} | {s['sensitive_leak_hits']} | {s['error_hits']} |"
        )
        lines.append(f"  - wiki_by_q_type: `{s.get('wiki_by_q_type')}`")
        lines.append(f"  - statuses: `{s['answer_status']}`")
        lines.append(f"  - problems: `{s['problem_counts']}`")
    lines.extend(["", "## 有问题的题", ""])
    bad = [r for r in rows if r.get("problems")]
    if not bad:
        lines.append("- （无）")
    for r in bad:
        lines.append(
            f"- **{r.get('model')}** `{r.get('id')}` {r.get('q_type')}/{r.get('mode')} "
            f"problems={r.get('problems')} status={r.get('answer_status')} "
            f"preview={(r.get('answer_preview') or '')[:160].replace(chr(10), ' ')}"
        )
    lines.extend(["", "## 逐题", ""])
    for r in rows:
        q0 = (r.get("turns") or [""])[0][:40]
        lines.append(
            f"- {r.get('model')} | {r.get('id')} | wiki={r.get('wiki_score')} | "
            f"{r.get('latency_ms')}ms | {r.get('answer_status')} | {q0}… | "
            f"{(r.get('answer_preview') or '')[:100].replace(chr(10), ' ')}"
        )
    return "\n".join(lines)


def main() -> int:
    global _TEAM_BIND
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    try:
        PARTIAL.unlink(missing_ok=True)
    except Exception:
        pass
    _TEAM_BIND = _load_team_bind()
    _log(f"team_bind={ {k: v.get('display') for k, v in _TEAM_BIND.items()} }")
    items = _load_items()
    _log(
        f"items={len(items)} gold={GOLD} mode={MODE_FILTER} "
        f"suite={SUITE_FILTER or '*'} tag={TAG}"
    )
    if not items:
        _log("no items")
        return 2

    con = db.connect()
    rows: list[dict[str, Any]] = []
    try:
        for model in MODELS:
            _log(f"== {model}")
            _switch(con, model)
            sid_base = f"dlg-{TAG}-{model.replace('/', '_')}-{int(time.time())}"
            for i, item in enumerate(items, 1):
                _log(
                    f"  [{i}/{len(items)}] {item.get('id')} "
                    f"{item.get('mode')} {item.get('q_type')} "
                    f"team={item.get('asker_team')}"
                )
                row = run_item(model=model, item=item, sid_base=sid_base)
                rows.append(row)
                try:
                    slim = {k: v for k, v in row.items() if k != "turn_rows"}
                    with PARTIAL.open("a", encoding="utf-8") as pf:
                        pf.write(json.dumps(slim, ensure_ascii=False) + "\n")
                except Exception:
                    pass
    finally:
        _restore(con)
        con.close()

    summary = aggregate(rows)
    blob = {
        "models": MODELS,
        "n_items": len(items),
        "mode_filter": MODE_FILTER,
        "suite_filter": SUITE_FILTER or None,
        "tag": TAG,
        "team_bind": {
            k: {"display": v.get("display"), "open_id_tail": str(v.get("open_id") or "")[-10:]}
            for k, v in _TEAM_BIND.items()
        },
        "summary": summary,
        "rows": rows,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "note": "每套按 asker_team 换绑真实 open_id + identity_override.primary_team",
    }
    OUT_JSON.write_text(json.dumps(blob, ensure_ascii=False, indent=2), encoding="utf-8")
    OUT_MD.write_text(to_md(summary, rows, len(items)), encoding="utf-8")
    _log(json.dumps(summary, ensure_ascii=False, indent=2))
    _log(f"wrote {OUT_JSON} {OUT_MD}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
