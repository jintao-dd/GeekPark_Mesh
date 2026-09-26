"""分析多模型对比测试结果。"""
import json
import sys
from collections import defaultdict


def load_results(path: str):
    if path.endswith(".jsonl"):
        results = []
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    results.append(json.loads(line))
        return results
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def main() -> None:
    path = sys.argv[1] if len(sys.argv) > 1 else "_tmesh_harness_multi_model.jsonl"
    results = load_results(path)

    stats = defaultdict(lambda: {"count": 0, "latency": 0, "text_len": 0, "refused": 0, "errors": 0})
    question_texts = defaultdict(lambda: defaultdict(list))

    for r in results:
        model = r.get("model", "unknown")
        stats[model]["count"] += 1
        if "error" in r:
            stats[model]["errors"] += 1
            continue
        stats[model]["latency"] += r.get("latency_ms", 0)
        text = r.get("text") or ""
        stats[model]["text_len"] += len(text)
        if r.get("refused"):
            stats[model]["refused"] += 1
        q = r.get("question", "")
        question_texts[q][model].append(text)

    print("# 模型级统计")
    print("| 模型 | 样本数 | 平均延迟(ms) | 平均文本长度 | 拒绝数 | 错误数 |")
    print("|------|--------|--------------|--------------|--------|--------|")
    for model, s in sorted(stats.items()):
        count = s["count"]
        avg_lat = s["latency"] // count if count else 0
        avg_len = s["text_len"] // count if count else 0
        print(f"| {model} | {count} | {avg_lat} | {avg_len} | {s['refused']} | {s['errors']} |")

    print("\n# 问题级文本长度差异（>200字符）")
    for q, models in sorted(question_texts.items()):
        if len(models) < 2:
            continue
        lens = {m: [len(t) for t in ts] for m, ts in models.items()}
        min_len = min(min(v) for v in lens.values() if v)
        max_len = max(max(v) for v in lens.values() if v)
        if max_len - min_len > 200:
            print(f"\nQ: {q[:60]}...")
            for m, ls in sorted(lens.items()):
                print(f"  {m}: 长度={ls[0] if len(ls) == 1 else ls}")


if __name__ == "__main__":
    main()
