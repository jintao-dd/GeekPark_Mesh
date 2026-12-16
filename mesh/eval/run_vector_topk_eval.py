#!/usr/bin/env python3
"""独立评估向量 Top-K 质量（不经 RRF / 规则精排）。

用法（tmesh / 实验进程）:
  MESH_EMBED_ENABLED=1 MESH_VECTOR_ENABLED=1 PYTHONPATH=. \\
    python eval/run_vector_topk_eval.py --reuse-env-db \\
    --gold eval/retrieval_gold_v1_step1_tmesh_patch.jsonl

指标：Hit@K、Recall@K（item 级）、query embed 成功率、空 item 过滤后池大小。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "eval"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--reuse-env-db", action="store_true", required=True)
    ap.add_argument("--gold", default="eval/retrieval_gold_v1_step1_tmesh_patch.jsonl")
    ap.add_argument("--ks", default="5,10,20")
    ap.add_argument("--tag", default="vector_topk")
    args = ap.parse_args()

    os.environ.setdefault("MESH_EMBED_ENABLED", "1")
    os.environ.setdefault("MESH_VECTOR_ENABLED", "1")

    from app import db, embeddings
    from run_recall_baseline import _load_gold, _parse_issue_scope

    gold_path = Path(args.gold)
    if not gold_path.is_absolute():
        gold_path = ROOT / gold_path
    if not gold_path.exists():
        # fallback canonical
        alt = ROOT / "eval" / "retrieval_gold_v1.jsonl"
        print(f"gold missing {gold_path}, fallback {alt}", flush=True)
        gold_path = alt
    gold = _load_gold(gold_path)
    ks = [int(x) for x in args.ks.split(",") if x.strip()]

    con = db.connect()
    rows = []
    t0 = time.time()
    try:
        for i, row in enumerate(gold, 1):
            qid = row["id"]
            query = row["query"]
            rel = {str(x) for x in (row.get("relevant_items") or [])}
            print(f"[{i}/{len(gold)}] {qid}…", flush=True)
            slug, date_from, date_to, scope_meta = _parse_issue_scope(
                con, row.get("scope") or {}, query=query
            )
            te = time.time()
            qvec = embeddings.embed_one(query)
            embed_ms = int((time.time() - te) * 1000)
            embed_ok = bool(qvec)
            err = embeddings.last_error() or ""
            tv = time.time()
            hits = []
            if qvec:
                hits = embeddings.vector_search(
                    con,
                    qvec,
                    slug=slug,
                    team="",
                    date_from=date_from,
                    date_to=date_to,
                    limit=max(ks) if ks else 20,
                )
            vec_ms = int((time.time() - tv) * 1000)
            ids = []
            seen = set()
            null_skipped = 0  # already filtered inside vector_search
            for h in hits:
                iid = h.get("item_id")
                if iid is None or str(iid).strip() == "":
                    null_skipped += 1
                    continue
                s = str(int(iid)) if str(iid).isdigit() else str(iid)
                if s in seen:
                    continue
                seen.add(s)
                ids.append(s)
            metrics = {}
            for k in ks:
                got = set(ids[:k])
                hit = 1.0 if (got & rel) else 0.0
                recall = (len(got & rel) / len(rel)) if rel else 1.0
                metrics[f"hit@{k}"] = hit
                metrics[f"recall@{k}"] = round(recall, 4)
            ranks = {x: ids.index(x) + 1 for x in rel if x in ids}
            rows.append(
                {
                    "id": qid,
                    "category": row.get("category"),
                    "query": query,
                    "scope": {"slug": slug, "date_from": date_from, "date_to": date_to, **scope_meta},
                    "relevant_items": sorted(rel),
                    "vector_items": ids,
                    "gold_ranks": ranks,
                    "metrics": metrics,
                    "embed_ok": embed_ok,
                    "embed_ms": embed_ms,
                    "vector_ms": vec_ms,
                    "embed_error": err[:160],
                    "n_hits": len(ids),
                    "null_item_in_results": null_skipped,
                }
            )
            print(
                f"  embed_ok={embed_ok} hit@20={metrics.get('hit@20')} "
                f"R@20={metrics.get('recall@20')} ranks={ranks} "
                f"embed={embed_ms}ms vec={vec_ms}ms",
                flush=True,
            )
    finally:
        con.close()

    def mean(key: str) -> float:
        vals = [float(r["metrics"][key]) for r in rows if key in r["metrics"]]
        return round(sum(vals) / len(vals), 4) if vals else 0.0

    embed_ok_n = sum(1 for r in rows if r["embed_ok"])
    out = {
        "tag": args.tag,
        "gold": gold_path.name,
        "n": len(rows),
        "embed_success_rate": round(embed_ok_n / max(1, len(rows)), 4),
        "macro_hit@5": mean("hit@5"),
        "macro_hit@10": mean("hit@10"),
        "macro_hit@20": mean("hit@20"),
        "macro_recall@5": mean("recall@5"),
        "macro_recall@10": mean("recall@10"),
        "macro_recall@20": mean("recall@20"),
        "mean_embed_ms": round(
            sum(r["embed_ms"] for r in rows) / max(1, len(rows)), 1
        ),
        "mean_vector_ms": round(
            sum(r["vector_ms"] for r in rows) / max(1, len(rows)), 1
        ),
        "elapsed_s": round(time.time() - t0, 1),
        "note": "vector-only; no RRF/rerank; null item_id filtered in vector_search",
        "results": rows,
    }
    out_dir = ROOT / "eval" / "reports" / "experiments" / "vector_ab"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{args.tag}_VECTOR_TOPK.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    slim = {k: out[k] for k in out if k != "results"}
    print(json.dumps(slim, ensure_ascii=False, indent=2))
    print("wrote", path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
