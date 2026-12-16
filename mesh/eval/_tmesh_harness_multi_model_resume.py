"""断点续跑多模型对比测试。"""
import json
import os
import sys
import time

from app import db, llm
from app.agent.harness import run_harness

QUESTIONS = [
    "编辑部接触了面壁智能吗",
    "具身智能有哪些公司",
    "詹杨帆最近有什么动态",
    "视频号团队最近关注了什么",
    "商业化团队在跟进的客户里，哪些同时也是编辑部的采访对象？",
    "各团队最近关注了哪些硬件相关话题？",
    "硅谷 BD 团队有没有接触面壁智能",
    "近30天编辑部接触了谁",
    "除了品牌创意之外，其它任何团队的信息或讨论记录中出现了与“设计”相关的信息？",
    "是否有同事提及了新的公司季度或年度项目？其中可能与品牌创意相关的信息有哪些？",
    "除了商业化团队之外，其它任何团队的信息或讨论记录中，特别是编辑部的选题讨论之中，有任何与商业化团队的讨论中有重合的公司或人？具体讨论了什么？",
    "除了总裁办之外，其它任何团队的信息或讨论记录中，列出所有同一个公司或人但是有公司内多个团队在接触的情况。",
    "列出并总结所有已经确定正在进行的跨部门协作项目。",
    "除了硅谷BD团队之外，其它任何团队的信息或讨论记录中，列出所有商业化团队计划在海外参与或策划的活动。",
    "列出所有编辑部和founder park团队新接触团队或人，并分别用一句话介绍这个团队或人。",
    "列出其它团队所有与硅谷BD正在同时接触或者可能潜在同时接触的公司或人的信息。",
]

MODELS = [
    "anthropic/claude-4.8-opus",
    "anthropic/claude-opus-5",
    "deepseek/deepseek-v4-pro",
    "openai/gpt-5.4-pro",
    "alibaba/qwen3-235b-a22b",
]

OPEN_ID = os.environ.get("MESH_HARNESS_OPEN_ID") or "ou_fd65363b8ed1e5ddb93dd56e86a35b9b"
OUT_JSONL = "/tmp/_tmesh_harness_multi_model.jsonl"
OUT_JSON = "/tmp/_tmesh_harness_multi_model.json"


def _log(line: str) -> None:
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


def _run_one(con, q: str, model: str) -> dict:
    os.environ["MESH_LLM_MODEL_ANSWER"] = model
    llm._MODEL_CACHE.clear()  # noqa: SLF001
    t0 = time.monotonic()
    out = run_harness(con, {
        "text": q,
        "feishu_open_id": OPEN_ID,
        "channel": "harness",
    })
    latency_ms = int((time.monotonic() - t0) * 1000)
    return {
        "model": model,
        "intent": out.get("intent"),
        "text": out.get("text", ""),
        "display_text": out.get("display_text", ""),
        "tools_called": out.get("tools_called"),
        "refused": out.get("refused"),
        "deny_reason": out.get("deny_reason"),
        "latency_ms": latency_ms,
    }


def main() -> None:
    done: set[tuple[str, str]] = set()
    if os.path.exists(OUT_JSONL):
        with open(OUT_JSONL, "r", encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                try:
                    d = json.loads(line)
                    done.add((d.get("model"), d.get("question")))
                except Exception:
                    continue
    con = db.connect()
    try:
        for model in MODELS:
            for q in QUESTIONS:
                if (model, q) in done:
                    _log(f"SKIP {model} | {q}")
                    continue
                _log(f"=== {model} | {q} ===")
                try:
                    r = _run_one(con, q, model)
                except Exception as e:
                    r = {"model": model, "question": q, "error": str(e)}
                else:
                    r["question"] = q
                with open(OUT_JSONL, "a", encoding="utf-8") as f:
                    f.write(json.dumps(r, ensure_ascii=False) + "\n")
                _log(json.dumps({
                    "model": r.get("model"),
                    "intent": r.get("intent"),
                    "refused": r.get("refused"),
                    "latency_ms": r.get("latency_ms"),
                    "text_preview": (r.get("text") or "")[:200],
                }, ensure_ascii=False))
    finally:
        con.close()

    all_results = []
    if os.path.exists(OUT_JSONL):
        with open(OUT_JSONL, "r", encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    try:
                        all_results.append(json.loads(line))
                    except Exception:
                        continue
    with open(OUT_JSON, "w", encoding="utf-8") as f:
        json.dump(all_results, f, ensure_ascii=False, indent=2)
    _log(f"\nSaved {len(all_results)} results to {OUT_JSON}")


if __name__ == "__main__":
    main()
