"""生成多模型对比测试报告。"""
import json
import sys
from collections import defaultdict
from pathlib import Path


EXCLUDED_MODELS = {"anthropic/claude-4.8-opus", "anthropic/claude-opus-5"}


def main() -> None:
    path = sys.argv[1] if len(sys.argv) > 1 else "_tmesh_harness_multi_model.jsonl"
    results_by_key: dict[tuple[str, str], dict] = {}
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            r = json.loads(line)
            model = r.get("model", "unknown")
            if model in EXCLUDED_MODELS:
                continue
            q = r.get("question", "")
            results_by_key[(model, q)] = r

    # 模型统计
    stats = defaultdict(lambda: {"count": 0, "latency": 0, "text_len": 0, "refused": 0, "errors": 0})
    question_models = defaultdict(lambda: defaultdict(list))
    for (model, q), r in results_by_key.items():
        stats[model]["count"] += 1
        if "error" in r:
            stats[model]["errors"] += 1
            continue
        stats[model]["latency"] += r.get("latency_ms", 0)
        text = r.get("text") or ""
        stats[model]["text_len"] += len(text)
        if r.get("refused"):
            stats[model]["refused"] += 1
        question_models[q][model].append(text)

    lines = []
    lines.append("# 多模型对比测试报告（tmesh）\n")
    lines.append(f"- 总样本数：{len(results_by_key)}\n")
    lines.append(f"- 测试时间：2026-09-26\n")
    lines.append(f"- 用户 Feishu ID：ou_fd65363b8ed1e5ddb93dd56e86a35b9b\n\n")

    lines.append("## 当前可用模型列表\n")
    available_models = [
        "deepseek/deepseek-v4.1-flash",
        "deepseek/deepseek-v4-pro",
        "openai/gpt-5.4",
        "openai/gpt-5.4-pro",
        "alibaba/qwen3-235b-a22b",
    ]
    for m in available_models:
        lines.append(f"- {m}\n")
    lines.append("\n")

    lines.append("## 模型级统计\n")
    lines.append("| 模型 | 样本数 | 平均延迟(ms) | 平均文本长度 | 拒绝数 | 错误数 |\n")
    lines.append("|------|--------|--------------|--------------|--------|--------|\n")
    for model in sorted(stats.keys()):
        s = stats[model]
        count = s["count"]
        avg_lat = s["latency"] // count if count else 0
        avg_len = s["text_len"] // count if count else 0
        lines.append(f"| {model} | {count} | {avg_lat} | {avg_len} | {s['refused']} | {s['errors']} |\n")

    lines.append("\n## 问题级文本长度差异\n")
    for q, models in sorted(question_models.items()):
        if len(models) < 2:
            continue
        lens = {m: sum(len(t) for t in ts) // len(ts) if ts else 0 for m, ts in models.items()}
        if not lens:
            continue
        lines.append(f"\n### {q}\n")
        for m, l in sorted(lens.items()):
            lines.append(f"- {m}: 平均长度 {l}\n")

    out_path = Path(path).with_suffix(".md")
    with open(out_path, "w", encoding="utf-8") as f:
        f.writelines(lines)
    print(f"Report saved to {out_path}")


if __name__ == "__main__":
    main()
