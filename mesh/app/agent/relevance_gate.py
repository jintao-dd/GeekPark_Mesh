"""检索后语义相关性闸 — 默认放行，把判断交给成文模型。

产品默认：**宁可多给相关证据和上下文**，由 mouth 做语义筛选；
不再在喂模型前硬裁材料（避免「没标签就当没有」）。

严格裁剪仅在 MESH_RELEVANCE_GATE=strict|hard|1 时开启（实验/对照）。
"""
from __future__ import annotations

import json
import logging
import os
import re
from typing import Any

log = logging.getLogger("uvicorn.error")

_ITEM_RE = re.compile(r"(?m)^(?:\s*[-*]|\s*\d+[.)]、)\s+(.+)$")
# 结构启发：像在做类别/属性/地点筛选（非业务实体词表）
_FILTERISH_RE = re.compile(
    r"(哪些|哪类|什么类型|相关的|有关的|相关话题|属于|算不算|关于.{0,16}的"
    r"|base\s*在|位于|赛道|品类|方向上的|正在沟通的"
    r"|有没有.{0,24}(?:公司|人|创业者|对象)"
    r"|同时(?:接触|出现)|重合|交叉)",
    re.I,
)
_TOKEN_RE = re.compile(r"[\u4e00-\u9fff]{2,}|[A-Za-z][A-Za-z0-9+.#-]{1,}", re.I)
_STOP_TOK = frozenset(
    {
        "我们",
        "你们",
        "他们",
        "最近",
        "有没有",
        "哪些",
        "什么",
        "相关",
        "话题",
        "公司",
        "或者",
        "以及",
        "进行",
        "沟通",
        "正在",
        "计划",
        "信息",
        "讨论",
        "记录",
        "团队",
        "其它",
        "其他",
        "列出",
        "总结",
        "关于",
    }
)


def gate_mode() -> str:
    """broad（默认放行）| strict（硬裁）| off。"""
    raw = (os.environ.get("MESH_RELEVANCE_GATE") or "broad").strip().lower()
    if raw in ("0", "false", "no", "off"):
        return "off"
    if raw in ("1", "true", "yes", "on", "strict", "hard", "filter"):
        return "strict"
    return "broad"


def gate_enabled() -> bool:
    """兼容旧调用：仅 strict 视为「闸开启会裁剪」。"""
    return gate_mode() == "strict"


def looks_filterish(user_text: str) -> bool:
    q = (user_text or "").strip()
    if len(q) < 8:
        return False
    return bool(_FILTERISH_RE.search(q))


def _split_items(materials: str, *, limit: int = 48) -> list[str]:
    items: list[str] = []
    seen: set[str] = set()

    def add(line: str) -> None:
        p = (line or "").strip()
        if len(p) < 8:
            return
        key = p[:80]
        if key in seen:
            return
        seen.add(key)
        items.append(p[:320])

    for m in _ITEM_RE.finditer(materials or ""):
        add(m.group(1) or "")
        if len(items) >= limit:
            return items
    if len(items) >= 4:
        return items
    # 无 markdown 列表：按非空行切（CRM/周报材料常是一行一条）
    for line in (materials or "").splitlines():
        p = line.strip()
        if p.startswith("#") or p.startswith("【") or p.startswith("说明"):
            continue
        if p.startswith("###"):
            continue
        add(p)
        if len(items) >= limit:
            return items
    if len(items) >= 4:
        return items
    for para in re.split(r"\n{2,}", materials or ""):
        add(para)
        if len(items) >= limit:
            break
    return items


def _query_tokens(q: str) -> list[str]:
    toks = []
    for t in _TOKEN_RE.findall(q or ""):
        t = t.strip()
        if len(t) < 2 or t in _STOP_TOK:
            continue
        if t not in toks:
            toks.append(t)
    return toks[:16]


def _lexical_rank(q: str, items: list[str], *, max_keep: int) -> tuple[list[int], list[int]]:
    """LLM 空结果时的确定性回退：按问句 token 重叠打分。"""
    toks = _query_tokens(q)
    if not toks:
        return [], []
    scored: list[tuple[float, int]] = []
    for i, it in enumerate(items):
        low = it.lower()
        hit = 0
        for t in toks:
            if t.lower() in low:
                hit += 1
        if hit <= 0:
            continue
        # 短命中也给分；多 token 命中加权
        score = hit + (0.25 * hit * hit / max(1, len(toks)))
        scored.append((score, i))
    scored.sort(key=lambda x: (-x[0], x[1]))
    if not scored:
        return [], []
    # 分数阈值：至少 1 token；前 max_keep 为 keep，其后少量为 uncertain
    keep = [i for s, i in scored[:max_keep] if s >= 1.0]
    rest = [i for s, i in scored[max_keep : max_keep + 6] if s >= 1.0]
    return keep, rest


def _parse_gate_json(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    text = str(raw or "").strip()
    if not text:
        return {}
    try:
        data = json.loads(text)
        return data if isinstance(data, dict) else {}
    except Exception:
        pass
    m = re.search(r"\{[\s\S]*\}", text)
    if not m:
        return {}
    try:
        data = json.loads(m.group(0))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _as_indices(raw: Any, n: int) -> list[int]:
    out: list[int] = []
    if not isinstance(raw, list):
        return out
    for x in raw:
        try:
            i = int(x)
        except Exception:
            continue
        if 0 <= i < n and i not in out:
            out.append(i)
    return out


def distill_materials(
    user_text: str,
    materials: str,
    *,
    max_keep: int = 14,
    retrieve_scope: str = "",
) -> tuple[str, dict[str, Any]]:
    """返回 (可能精简后的材料, meta)。失败则原样返回。

    retrieve_scope=company/followup：对外成稿 / 短追问勿误裁带链命中（Batch4）。
    """
    meta: dict[str, Any] = {"applied": False, "reason": ""}
    mode = gate_mode()
    if mode in ("broad", "off"):
        meta["reason"] = "broad_passthrough" if mode == "broad" else "disabled"
        meta["gate_mode"] = mode
        return materials, meta
    body = (materials or "").strip()
    q = (user_text or "").strip()
    if not body or not q:
        meta["reason"] = "empty"
        return materials, meta
    rs = (retrieve_scope or "").strip().lower()
    # 对外成稿 / 结构追问：跳过语义硬裁，避免英文站成稿被 filterish 误删
    if rs in ("company", "followup"):
        meta["reason"] = f"scope_{rs}_passthrough"
        meta["retrieve_scope"] = rs
        return materials, meta
    if not looks_filterish(q):
        meta["reason"] = "not_filterish"
        return materials, meta
    meta["gate_mode"] = "strict"
    items = _split_items(body)
    if len(items) < 3:
        meta["reason"] = "too_few_items"
        meta["n_candidates"] = len(items)
        return materials, meta

    numbered = "\n".join(f"{i}. {t}" for i, t in enumerate(items))
    system = (
        "你是相关性筛选器。根据用户问句，判断下列材料条目是否相关。"
        "只输出 JSON：{\"keep\":[索引整数…],\"uncertain\":[索引…]}。"
        "keep=明确相关；uncertain=可能相关但不确定。不要编造条目。"
        "宁可多放 uncertain，也不要输出空 keep（除非全部明显跑题）。"
        "若条目带完整文章 URL / 对外成稿标题，优先保留。"
        f"最多 keep {max_keep} 条。"
    )
    user = f"用户问句：{q[:400]}\n\n材料条目：\n{numbered}\n"
    data: dict[str, Any] = {}
    try:
        from .. import llm

        raw = llm.call(system, user, max_tokens=500, json_mode=True, task="answer")
        data = _parse_gate_json(raw)
        meta["model"] = True
    except Exception as e:
        log.info("relevance_gate llm fail: %s", e)
        meta["llm_error"] = str(e)[:120]

    keep_idx = _as_indices(data.get("keep"), len(items))[:max_keep]
    unc_idx = [i for i in _as_indices(data.get("uncertain"), len(items)) if i not in keep_idx][:8]

    # team/entity 等仍可能筛：强制保留带完整 Markdown 链的条目，防误裁成稿
    for i, it in enumerate(items):
        if "](http" in it or "](https" in it:
            if i not in keep_idx:
                keep_idx.append(i)
            if i in unc_idx:
                unc_idx = [x for x in unc_idx if x != i]
    keep_idx = keep_idx[: max_keep + 8]

    if not keep_idx and unc_idx:
        keep_idx = unc_idx[:max_keep]
        unc_idx = []
        meta["soft_from_uncertain"] = True

    if not keep_idx:
        lex_keep, lex_unc = _lexical_rank(q, items, max_keep=max_keep)
        if lex_keep:
            keep_idx = lex_keep
            unc_idx = [i for i in lex_unc if i not in keep_idx][:6]
            meta["lexical_fallback"] = True
            meta["reason_detail"] = "llm_empty_or_fail"

    if not keep_idx:
        meta["reason"] = "empty_keep"
        meta["n_candidates"] = len(items)
        return materials, meta

    # 闸后仍保留过多（>85%）：视为几乎没筛，标 soft_pass 但仍输出标注
    ratio = len(keep_idx) / max(1, len(items))
    kept = [items[i] for i in keep_idx]
    uncertain = [items[i] for i in unc_idx]
    lines = [
        "【相关性闸后材料 · 非全集】",
        f"问句筛选：「{q[:80]}」→ 保留 {len(kept)} / 候选 {len(items)}；"
        f"不确定 {len(uncertain)}。成文须说明这是约略范围，不要假装穷尽。"
        "若没有精确命中筛选条件，先说清楚缺口，再列最接近的样例。",
        "",
        "### 较相关",
    ]
    for t in kept:
        lines.append(f"- {t}")
    if uncertain:
        lines.append("")
        lines.append("### 可能相关（不确定）")
        for t in uncertain:
            lines.append(f"- {t}")
    head = ""
    for line in body.splitlines()[:6]:
        if line.startswith("###") or line.startswith("【"):
            head += line + "\n"
    out = (head + "\n".join(lines)).strip()
    meta.update(
        {
            "applied": True,
            "reason": "ok",
            "n_candidates": len(items),
            "n_keep": len(kept),
            "n_uncertain": len(uncertain),
            "keep_ratio": round(ratio, 2),
        }
    )
    return out, meta
