# -*- coding: utf-8 -*-
"""30 人 × 每人 3 轮 · 同 session 多轮隔离压测（harness，不发飞书）。

第 1 轮：每人一道互不相同的具体题
第 2/3 轮：指代续问（详细一点 / 还有呢）
人与人之间并发；同一人三轮串行且共用 session_id。

用法（容器内）：
  MESH_BASE_URL=http://127.0.0.1:8080 MESH_CAP_TAG=prod MESH_CAP_N=30 \\
    PYTHONPATH=/srv/mesh python3.12 -u /tmp/_capacity_multi_turn_30.py
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Any
from urllib import request

sys.path.insert(0, "/tmp")
import importlib.util

_spec = importlib.util.spec_from_file_location(
    "cap3q", "/tmp/_capacity_all_users_3q.py"
)
cap3q = importlib.util.module_from_spec(_spec)
assert _spec and _spec.loader
_spec.loader.exec_module(cap3q)

# 复用 unique-q 题库；每人一题，便于看续问是否粘住本话题
_uq_spec = importlib.util.spec_from_file_location(
    "cap_unique_q", "/tmp/_capacity_all_users_unique_q.py"
)
_uq = importlib.util.module_from_spec(_uq_spec)
assert _uq_spec and _uq_spec.loader
_uq_spec.loader.exec_module(_uq)
QUESTION_BANK = list(_uq.QUESTION_BANK)

FOLLOWUPS = [
    "详细一点，再展开几条。",
    "还有呢？继续补充相关的。",
]

# 用于粗检串会话：从首轮题里抽实体词
_ENTITY_RE = re.compile(
    r"(面壁|助听器|具身|智谱|MiniMax|海螺|OpenAI|Anthropic|Claude|"
    r"DeepMind|英伟达|字节|阿里|腾讯|百度|美团|京东|硅谷|新加坡|"
    r"What's New|Agent|RAG|CES|宇树|月之暗面)"
)


def _markers(q: str) -> set[str]:
    return set(_ENTITY_RE.findall(q or ""))


def _one_turn(
    *,
    base_url: str,
    cookie: str,
    person: dict[str, Any],
    text: str,
    round_i: int,
    session_id: str,
    timeout_s: float,
    idx: int,
) -> dict[str, Any]:
    open_id = person["open_id"]
    request_id = f"amt_{idx:03d}_r{round_i}_{uuid.uuid4().hex[:8]}"
    payload = {
        "text": text,
        "channel": "harness",
        "feishu_open_id": open_id,
        "mesh_user_id": person.get("user_id"),
        "session_id": session_id,
        "request_id": request_id,
    }
    if person.get("team"):
        payload["mapped_teams"] = [person["team"]]
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = request.Request(
        f"{base_url.rstrip('/')}/api/agent/v1/message",
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Cookie": cookie,
            "X-Request-Id": request_id,
        },
    )
    t0 = time.perf_counter()
    try:
        with request.urlopen(req, timeout=timeout_s) as resp:
            raw = resp.read()
            t1 = time.perf_counter()
            status_http = int(resp.status)
            try:
                data = json.loads(raw.decode("utf-8", "replace"))
            except Exception:
                data = {}
            ans = str(data.get("display_text") or data.get("text") or "")
            deny = str(data.get("deny_reason") or "")
            busy = deny == "busy" or "问答较多" in ans
            obs = data.get("observability") if isinstance(data.get("observability"), dict) else {}
            astatus = str(obs.get("answer_status") or data.get("status") or "")
            if data.get("refused") and deny == "busy":
                astatus = "busy"
            wiki = 0.0 if busy else cap3q._wiki_score(ans)
            probs = cap3q._problems(ans, astatus, busy=busy, timeout=False)
            return {
                "ok": 200 <= status_http < 300 and bool(ans.strip()) and not busy,
                "http_status": status_http,
                "busy": busy,
                "timeout": False,
                "total_ms": round((t1 - t0) * 1000.0, 1),
                "server_latency_ms": obs.get("latency_ms"),
                "open_id_tail": open_id[-10:],
                "display": person.get("display") or "",
                "team": person.get("team") or "",
                "round": round_i,
                "question": text,
                "session_id": session_id,
                "answer_status": astatus,
                "wiki": wiki,
                "problems": probs,
                "chars": len(ans),
                "evidence_count": obs.get("evidence_count"),
                "retrieval_n_hits": obs.get("retrieval_n_hits"),
                "model_used": obs.get("model_used"),
                "preview": ans[:280].replace("\n", " "),
                "answer": ans,
                "error": ("busy") if busy else "",
                "request_id": request_id,
                "idx": idx,
            }
    except Exception as e:
        t1 = time.perf_counter()
        msg = str(e)
        is_to = "timed out" in msg.lower() or "timeout" in msg.lower()
        return {
            "ok": False,
            "http_status": 0,
            "busy": False,
            "timeout": is_to,
            "total_ms": round((t1 - t0) * 1000.0, 1),
            "server_latency_ms": None,
            "open_id_tail": open_id[-10:],
            "display": person.get("display") or "",
            "team": person.get("team") or "",
            "round": round_i,
            "question": text,
            "session_id": session_id,
            "answer_status": "error",
            "wiki": 0.0,
            "problems": cap3q._problems("", "error", busy=False, timeout=is_to),
            "chars": 0,
            "evidence_count": None,
            "retrieval_n_hits": None,
            "model_used": None,
            "preview": "",
            "answer": "",
            "error": msg[:200],
            "request_id": request_id,
            "idx": idx,
        }


def _run_person(
    *,
    base_url: str,
    cookie: str,
    person: dict[str, Any],
    q1: str,
    timeout_s: float,
    idx: int,
) -> dict[str, Any]:
    session_id = f"cap-mt30-{idx}-{uuid.uuid4().hex[:8]}"
    turns: list[dict[str, Any]] = []
    texts = [q1, FOLLOWUPS[0], FOLLOWUPS[1]]
    t_person0 = time.perf_counter()
    for ri, text in enumerate(texts, start=1):
        turns.append(
            _one_turn(
                base_url=base_url,
                cookie=cookie,
                person=person,
                text=text,
                round_i=ri,
                session_id=session_id,
                timeout_s=timeout_s,
                idx=idx,
            )
        )
    wall_person = time.perf_counter() - t_person0
    markers = _markers(q1)
    r1_ans = turns[0].get("answer") or ""
    sticky_hits = []
    for t in turns[1:]:
        ans = t.get("answer") or ""
        hit = bool(markers) and any(m in ans for m in markers)
        sticky_hits.append(hit)
        # 若首轮题有实体标记，续问答案完全不含任一标记 → 可能未粘住
        if markers and t.get("ok") and not hit and len(ans) > 40:
            t.setdefault("problems", []).append("followup_topic_miss")
    return {
        "idx": idx,
        "display": person.get("display") or "",
        "team": person.get("team") or "",
        "open_id_tail": person["open_id"][-10:],
        "session_id": session_id,
        "q1": q1,
        "markers": sorted(markers),
        "turns": turns,
        "ok_all": all(t.get("ok") for t in turns),
        "sticky_r2": sticky_hits[0] if sticky_hits else False,
        "sticky_r3": sticky_hits[1] if len(sticky_hits) > 1 else False,
        "wall_s": round(wall_person, 2),
        "r1_preview": (r1_ans[:160] or "").replace("\n", " "),
    }


def _cross_leak(people_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """粗检：别人首轮题的独有实体，是否大段出现在我的 R2/R3。"""
    leaks: list[dict[str, Any]] = []
    for me in people_rows:
        my_m = set(me.get("markers") or [])
        my_follow = " ".join(
            (t.get("answer") or "") for t in (me.get("turns") or [])[1:]
        )
        for other in people_rows:
            if other["idx"] == me["idx"]:
                continue
            other_only = set(other.get("markers") or []) - my_m
            if not other_only:
                continue
            # 要求「独有实体」出现，且我的续问里没有自己的实体时更可疑；
            # 简化：独有实体命中 ≥1 且对方题与我题实体集合不相交
            hits = [m for m in other_only if m in my_follow]
            if hits and not my_m.intersection(set(other.get("markers") or [])):
                # 短命中可能是通用词；至少 1 个且续问较长
                if len(my_follow) > 80 and hits:
                    leaks.append(
                        {
                            "me": me.get("display"),
                            "other": other.get("display"),
                            "hits": hits,
                            "other_q1": (other.get("q1") or "")[:60],
                        }
                    )
    return leaks


def main() -> int:
    base_url = os.environ.get("MESH_BASE_URL") or "http://127.0.0.1:8080"
    timeout_s = float(os.environ.get("MESH_CAPACITY_TIMEOUT") or "600")
    n_people = int(os.environ.get("MESH_CAP_N") or "30")
    secret = (os.environ.get("MESH_SECRET") or "").strip()
    if not secret:
        for p in (
            "/srv/mesh/.env",
            "/opt/geekpark-mesh/.env",
            "/opt/geekpark-tmesh/.env",
            "/tmp/.env",
        ):
            try:
                with open(p, encoding="utf-8", errors="replace") as fh:
                    for line in fh:
                        if line.startswith("MESH_SECRET="):
                            secret = line.split("=", 1)[1].strip().strip('"').strip("'")
                            break
            except Exception:
                pass
            if secret:
                break
    if not secret:
        print("Need MESH_SECRET", file=sys.stderr)
        return 2

    cookie = cap3q._forge_cookie(secret)
    people = cap3q._load_people()
    people = people[: min(n_people, len(people))]
    if len(people) < n_people:
        print(f"warn: only {len(people)} people available", flush=True)
    if not people:
        print("no people", file=sys.stderr)
        return 2

    # 每人不同首题
    bank = list(QUESTION_BANK)
    if len(bank) < len(people):
        print("QUESTION_BANK too small", file=sys.stderr)
        return 2
    assignments = [(people[i], bank[i]) for i in range(len(people))]

    models = {}
    try:
        from app import db, model_settings as ms

        con = db.connect()
        try:
            for t in ("answer", "ask", "semantic"):
                models[t] = ms.get_task_choice(con, t) or ms.env_default_model(t)
        finally:
            con.close()
    except Exception as e:
        models = {"error": str(e)}

    tag = (os.environ.get("MESH_CAP_TAG") or "prod").strip() or "prod"
    n = len(assignments)
    print(
        f"MULTI_TURN people={n} rounds=3 total_req={n * 3} tag={tag} "
        f"base={base_url} models={models} channel=harness NO_FEISHU_SEND",
        flush=True,
    )
    print(
        f"-- {n} people concurrent; each person 3 turns sequential same session ...",
        flush=True,
    )

    t0 = time.perf_counter()
    rows: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=max(1, n)) as pool:
        futs = [
            pool.submit(
                _run_person,
                base_url=base_url,
                cookie=cookie,
                person=person,
                q1=q1,
                timeout_s=timeout_s,
                idx=idx,
            )
            for idx, (person, q1) in enumerate(assignments)
        ]
        done = 0
        for fut in as_completed(futs):
            rows.append(fut.result())
            done += 1
            if done % 5 == 0 or done == n:
                print(f"   people_done {done}/{n}", flush=True)
    wall = time.perf_counter() - t0
    rows.sort(key=lambda r: int(r.get("idx") or 0))

    # flatten turns for agg
    all_turns = [t for r in rows for t in (r.get("turns") or [])]
    overall = cap3q._agg(all_turns)
    by_round: dict[str, Any] = {}
    for ri in (1, 2, 3):
        subset = [t for t in all_turns if t.get("round") == ri]
        by_round[str(ri)] = cap3q._agg(subset)

    leaks = _cross_leak(rows)
    sticky_r2_n = sum(1 for r in rows if r.get("sticky_r2"))
    sticky_r3_n = sum(1 for r in rows if r.get("sticky_r3"))
    ok_people = sum(1 for r in rows if r.get("ok_all"))
    topic_miss = sum(
        1
        for r in rows
        for t in (r.get("turns") or [])
        if "followup_topic_miss" in (t.get("problems") or [])
    )

    # strip full answers from json dump size (keep preview)
    rows_out = []
    for r in rows:
        rr = dict(r)
        turns_out = []
        for t in r.get("turns") or []:
            tt = {k: v for k, v in t.items() if k != "answer"}
            turns_out.append(tt)
        rr["turns"] = turns_out
        rows_out.append(rr)

    report = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "base_url": base_url,
        "channel": "harness",
        "tag": tag,
        "mode": "multi_turn_isolation",
        "n_people": n,
        "rounds": 3,
        "n_requests": n * 3,
        "models": models,
        "wall_s": round(wall, 2),
        "throughput_rps": round((n * 3) / wall, 3) if wall > 0 else 0.0,
        "overall": overall,
        "by_round": by_round,
        "people_ok_all": ok_people,
        "sticky_r2": sticky_r2_n,
        "sticky_r3": sticky_r3_n,
        "followup_topic_miss": topic_miss,
        "cross_leak_candidates": leaks[:40],
        "cross_leak_n": len(leaks),
        "people": rows_out,
    }

    out_json = f"/tmp/CAPACITY_MULTI_TURN_30.{tag}.json"
    out_md = f"/tmp/CAPACITY_MULTI_TURN_30.{tag}.md"
    with open(out_json, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    ov = overall
    tot = ov.get("total_ms") or {}
    wiki = ov.get("wiki") or {}
    lines = [
        f"# 多轮会话隔离压测（{tag}）",
        "",
        f"- 时间：`{report['timestamp']}`",
        f"- 环境：`{base_url}` · channel=`harness`（**不发飞书**）",
        f"- 规模：`{n}` 人 × `3` 轮 = `{n * 3}` 请求（人并发、人内串行、同 session）",
        f"- 模型：`{models}`",
        "",
        "## 1. 容量",
        "",
        "| 指标 | 值 |",
        "|---|---|",
        f"| 请求成功率 | **{ov['success_rate']:.0%}**（{ov['success_n']}/{ov['n']}） |",
        f"| 三人全成功人数 | **{ok_people}/{n}** |",
        f"| busy / timeout | {ov.get('busy_n', 0)} / {ov.get('timeout_n', 0)} |",
        f"| 墙钟 | {report['wall_s']}s |",
        f"| 吞吐 | {report['throughput_rps']} rps |",
        f"| 延迟 P50 / P95 / max | {tot.get('p50')} / {tot.get('p95')} / {tot.get('max')} ms |",
        "",
        "## 2. 分轮",
        "",
        "| 轮次 | 成功率 | P50 ms | wiki 均 |",
        "|---|---|---|---|",
    ]
    for ri in ("1", "2", "3"):
        br = by_round.get(ri) or {}
        bt = br.get("total_ms") or {}
        bw = br.get("wiki") or {}
        lines.append(
            f"| R{ri} | {br.get('success_rate', 0):.0%} | {bt.get('p50')} | {bw.get('mean')} |"
        )
    lines += [
        "",
        "## 3. 会话粘滞 / 隔离",
        "",
        "| 指标 | 值 |",
        "|---|---|",
        f"| R2 命中首轮实体标记 | {sticky_r2_n}/{n} |",
        f"| R3 命中首轮实体标记 | {sticky_r3_n}/{n} |",
        f"| followup_topic_miss | {topic_miss} |",
        f"| 跨人串会话候选 | **{len(leaks)}** |",
        f"| wiki 均 / P50 | {wiki.get('mean')} / {wiki.get('p50')} |",
        f"| problems | `{ov.get('problem_counts') or {}}` |",
        "",
        "## 4. 每人样本（前 20）",
        "",
    ]
    for r in rows[:20]:
        t2 = (r.get("turns") or [None, None])[1] or {}
        t3 = (r.get("turns") or [None, None, None])[2] or {}
        lines.append(
            f"- **{r.get('display')}**（{r.get('team') or '-'}） "
            f"ok_all={r.get('ok_all')} sticky={r.get('sticky_r2')}/{r.get('sticky_r3')} "
            f"wall={r.get('wall_s')}s markers=`{r.get('markers')}`"
        )
        lines.append(f"  - R1 Q: {(r.get('q1') or '')[:70]}")
        lines.append(f"  - R1 A: {(r.get('r1_preview') or '')[:140]}")
        lines.append(f"  - R2 A: {(t2.get('preview') or '')[:140]}")
        lines.append(f"  - R3 A: {(t3.get('preview') or '')[:140]}")
    if leaks:
        lines += ["", "## 5. 串会话候选（前 15）", ""]
        for L in leaks[:15]:
            lines.append(
                f"- me={L.get('me')} ← other={L.get('other')} hits=`{L.get('hits')}` "
                f"other_q1={L.get('other_q1')}"
            )
    lines += [
        "",
        "## 说明",
        "",
        "- harness 通道；每人固定 `session_id` 跑满 3 轮。",
        "- sticky：续问答案是否仍出现首轮题中的实体标记（无标记的题不计入 miss）。",
        "- 跨人串会话：别人首轮独有实体出现在我的 R2/R3（启发式，需人工扫一眼）。",
        "",
    ]
    with open(out_md, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))

    # 使用偏好旁路检查（MESH_USAGE_PREF=1 时 harness 会沉淀）
    pref_n = 0
    pref_sample: list[str] = []
    try:
        from app.agent import usage_prefs as upref
        from app import db

        print(
            f"USAGE_PREF enabled={upref.enabled()} "
            f"(env MESH_USAGE_PREF)",
            flush=True,
        )
        if upref.enabled():
            con = db.connect()
            try:
                upref.ensure_schema(con)
                pref_n = int(
                    con.execute("SELECT COUNT(*) c FROM user_usage_prefs").fetchone()["c"]
                )
                for r in con.execute(
                    "SELECT feishu_open_id, focus_teams, focus_entities, style "
                    "FROM user_usage_prefs ORDER BY updated_at DESC LIMIT 5"
                ).fetchall():
                    rr = dict(r) if hasattr(r, "keys") else {}
                    pref_sample.append(
                        f"{str(rr.get('feishu_open_id') or '')[-8:]} "
                        f"style={rr.get('style') or '-'} "
                        f"teams={(rr.get('focus_teams') or '')[:60]}"
                    )
            finally:
                con.close()
    except Exception as e:
        print(f"USAGE_PREF check_fail: {e}", flush=True)

    print(
        f"DONE people={n} req_ok={ov['success_rate']:.0%} people_ok={ok_people}/{n} "
        f"p50={tot.get('p50')} sticky_r2={sticky_r2_n} sticky_r3={sticky_r3_n} "
        f"topic_miss={topic_miss} cross_leak={len(leaks)} "
        f"busy={ov.get('busy_n')} timeout={ov.get('timeout_n')} "
        f"wall={report['wall_s']}s rps={report['throughput_rps']} "
        f"usage_pref_rows={pref_n}",
        flush=True,
    )
    for s in pref_sample:
        print(f"  pref_sample: {s}", flush=True)
    print(f"wrote {out_json}", flush=True)
    print(f"wrote {out_md}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
