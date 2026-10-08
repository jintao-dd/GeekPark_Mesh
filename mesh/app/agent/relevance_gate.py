"""检索后语义相关性闸 — 材料候选上做判断，不按业务实体关键词分流问句。

用于「AI 硬件 / 某类人」这类需语义筛选的题：在喂给 mouth 前丢掉明显跑题条目，
并保留不确定项供成文说明。Ask 路径可选开启（默认开，可用环境变量关）。
"""
from __future__ import annotations

import json
import logging
import os
import re
from typing import Any

log = logging.getLogger("uvicorn.error")

_ITEM_RE = re.compile(r"(?m)^(?:\s*[-*]|\s*\d+[.)]、)\s+(.+)$")
# 结构启发：像在做类别/属性筛选（非业务实体词表）
_FILTERISH_RE = re.compile(
    r"(哪些|哪类|什么类型|相关的|有关的|属于|算不算|关于.{0,12}的"
    r"|base\s*在|位于|赛道|品类|方向上的)",
    re.I,
)


def gate_enabled() -> bool:
    raw = (os.environ.get("MESH_RELEVANCE_GATE") or "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def looks_filterish(user_text: str) -> bool:
    q = (user_text or "").strip()
    if len(q) < 8:
        return False
    return bool(_FILTERISH_RE.search(q))


def _split_items(materials: str, *, limit: int = 40) -> list[str]:
    items: list[str] = []
    for m in _ITEM_RE.finditer(materials or ""):
        line = (m.group(1) or "").strip()
        if len(line) < 8:
            continue
        items.append(line[:320])
        if len(items) >= limit:
            break
    if items:
        return items
    # 无 markdown 列表：按非空行切（CRM/周报材料常是一行一条）
    for line in (materials or "").splitlines():
        p = line.strip()
        if len(p) < 24:
            continue
        if p.startswith("#") or p.startswith("【") or p.startswith("说明"):
            continue
        items.append(p[:320])
        if len(items) >= limit:
            break
    if items:
        return items
    # 再退：按段落
    for para in re.split(r"\n{2,}", materials or ""):
        p = para.strip()
        if len(p) < 20:
            continue
        items.append(p[:320])
        if len(items) >= limit:
            break
    return items


def distill_materials(
    user_text: str,
    materials: str,
    *,
    max_keep: int = 14,
) -> tuple[str, dict[str, Any]]:
    """返回 (可能精简后的材料, meta)。失败则原样返回。"""
    meta: dict[str, Any] = {"applied": False, "reason": ""}
    if not gate_enabled():
        meta["reason"] = "disabled"
        return materials, meta
    body = (materials or "").strip()
    q = (user_text or "").strip()
    if not body or not q:
        meta["reason"] = "empty"
        return materials, meta
    if not looks_filterish(q):
        meta["reason"] = "not_filterish"
        return materials, meta
    items = _split_items(body)
    if len(items) < 4:
        meta["reason"] = "too_few_items"
        return materials, meta

    numbered = "\n".join(f"{i}. {t}" for i, t in enumerate(items))
    system = (
        "你是相关性筛选器。根据用户问句，判断下列材料条目是否相关。"
        "只输出 JSON：{\"keep\":[索引整数…],\"uncertain\":[索引…]}。"
        "keep=明确相关；uncertain=可能相关但不确定。不要编造条目。"
        f"最多 keep {max_keep} 条；宁可多放 uncertain 也不要漏掉可能相关的。"
    )
    user = f"用户问句：{q[:400]}\n\n材料条目：\n{numbered}\n"
    try:
        from .. import llm

        raw = llm.call(system, user, max_tokens=400, json_mode=True, task="answer")
        data = json.loads(raw) if isinstance(raw, str) else {}
        if not isinstance(data, dict):
            data = {}
    except Exception as e:
        log.info("relevance_gate llm fail: %s", e)
        meta["reason"] = "llm_fail"
        return materials, meta

    keep_idx = [int(x) for x in (data.get("keep") or []) if str(x).isdigit() or isinstance(x, int)]
    unc_idx = [
        int(x) for x in (data.get("uncertain") or []) if str(x).isdigit() or isinstance(x, int)
    ]
    keep_idx = [i for i in keep_idx if 0 <= i < len(items)][:max_keep]
    unc_idx = [i for i in unc_idx if 0 <= i < len(items) and i not in keep_idx][:8]
    # 模型只标 uncertain 时：升为 soft keep，避免 empty_keep 白跑一轮
    if not keep_idx and unc_idx:
        keep_idx = unc_idx[:max_keep]
        unc_idx = []
        meta["soft_from_uncertain"] = True
    if not keep_idx and not unc_idx:
        meta["reason"] = "empty_keep"
        return materials, meta

    kept = [items[i] for i in keep_idx]
    uncertain = [items[i] for i in unc_idx]
    lines = [
        "【相关性闸后材料 · 非全集】",
        f"问句筛选：「{q[:80]}」→ 保留 {len(kept)} / 候选 {len(items)}；"
        f"不确定 {len(uncertain)}。成文须说明这是约略范围，不要假装穷尽。",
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
    # 保留原文头部结构提示（源桶标题等）若有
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
            "model": True,
        }
    )
    return out, meta
