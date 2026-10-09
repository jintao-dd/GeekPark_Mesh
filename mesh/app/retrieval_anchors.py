"""检索主体锚定：从问句抽强主体，过滤/排序时要求命中。

通用规则，不做具体人名/公司名单特判。
目的：有明确主体时，勿因「最近/记录」等噪声词把无关条目召回顶上来。
"""
from __future__ import annotations

import re
from typing import Any

from . import tokenize

# 问句噪声：出现在问句里但不该驱动召回命中
_QUERY_NOISE_CJK = {
    "最近",
    "近期",
    "记录",
    "材料",
    "内容",
    "情况",
    "进展",
    "消息",
    "话题",
    "信息",
    "讨论",
    "相关",
    "哪些",
    "什么",
    "怎么",
    "如何",
    "有没有",
    "是否",
    "上线",
    "没上线",
    "尚未",
    "如实",
    "说明",
    "来源",
    "期次",
    "周报",
    "条目",
    "语料",
    "过闸",
    "给出",
    "列出",
    "总结",
    "分别",
    "具体",
    "涉及",
    "提到",
    "关注",
    "跟进",
    "接触",
    "采访",
    "沟通",
    "写没",
    "里写",
    "还有",
    "可以",
    "一下",
    "同时",
    "也是",
    "对象",
    "客户",
    "分组",
    "出来",
    "其它",
    "其他",
    "所有",
    "任何",
    "可能",
    "潜在",
    "正在",
    "一共",
    "以及",
}
_SUFFIX_TRIM = re.compile(r"[里中上的了吗呢啊吧]+$")

# 队名/角色词：可作话题，但不能单独当「主体硬过滤」唯一锚点
_TEAM_ROLE_CJK = {
    "商业化",
    "编辑部",
    "投资",
    "视频号",
    "品牌创意",
    "社群",
    "总裁办",
    "硅谷",
    "团队",
    "部门",
    "同事",
    "海外",
    "国内",
}

_LATIN_STOP = {
    "the",
    "and",
    "for",
    "with",
    "from",
    "that",
    "this",
    "what",
    "which",
    "when",
    "where",
    "about",
    "have",
    "has",
    "had",
    "any",
    "all",
    "into",
    "over",
    "under",
    "after",
    "before",
    "record",
    "records",
    "recent",
    "material",
    "materials",
    "published",
    "update",
    "updates",
    "status",
    "team",
    "teams",
}

_LATIN_MULTI = re.compile(
    r"\b([A-Za-z][A-Za-z0-9'.\-]*(?:\s+[A-Za-z][A-Za-z0-9'.\-]*)+)\b"
)
_LATIN_ONE = re.compile(r"\b([A-Za-z][A-Za-z0-9'.\-]{2,})\b")


def _hit_blob(h: dict[str, Any]) -> str:
    return f"{h.get('title') or ''} {h.get('body') or ''} {h.get('sn') or ''}".lower()


def latin_name_groups(q: str) -> list[list[str]]:
    """拉丁专名组：多词姓名优先整组，再补未覆盖的单词。"""
    q = q or ""
    groups: list[list[str]] = []
    covered: set[str] = set()
    for m in _LATIN_MULTI.finditer(q):
        toks = [
            t.lower()
            for t in re.findall(r"[A-Za-z][A-Za-z0-9'.\-]*", m.group(1))
            if len(t) >= 2 and t.lower() not in _LATIN_STOP
        ]
        if toks:
            groups.append(toks)
            covered.update(toks)
    for m in _LATIN_ONE.finditer(q):
        t = m.group(1).lower()
        if t in _LATIN_STOP or t in covered:
            continue
        groups.append([t])
        covered.add(t)
    return groups


def cjk_subject_terms(q: str) -> list[str]:
    """中文内容词（可进 soft ranking）：去掉停用/噪声后的片。"""
    q = q or ""
    out: list[str] = []
    seen: set[str] = set()
    q2 = re.sub(
        r"材料里写没上线也如实说|没有就说没有|有就说来源期次|"
        r"请按团队分组列出来|具体讨论了什么|并说明来源|并分别用一句话介绍",
        " ",
        q,
    )
    for seg in re.findall(r"[\u4e00-\u9fff]+", q2):
        for piece in tokenize._cjk_pieces(seg):
            piece = _SUFFIX_TRIM.sub("", piece)
            if not piece:
                continue
            if piece in _QUERY_NOISE_CJK or piece in _TEAM_ROLE_CJK:
                continue
            if piece in tokenize._STOP or piece in tokenize._VERB_RESIDUE:
                continue
            if any(n in piece for n in _QUERY_NOISE_CJK if len(n) >= 2):
                continue
            if len(piece) < 2 or len(piece) > 8:
                continue
            if piece not in seen:
                seen.add(piece)
                out.append(piece)
    return out


def _is_strong_cjk_piece(piece: str) -> bool:
    """中文强锚：≥3 字实体片，排除队名后缀与口语残片。"""
    if len(piece) < 3:
        return False
    if piece in _QUERY_NOISE_CJK or piece in _TEAM_ROLE_CJK:
        return False
    if piece.endswith(("团队", "部门", "同事")):
        return False
    if any(piece == t or piece.startswith(t) and len(piece) <= len(t) + 2 for t in _TEAM_ROLE_CJK):
        return False
    if any(n in piece for n in _QUERY_NOISE_CJK if len(n) >= 2):
        return False
    return True


def strong_anchor_groups(q: str) -> list[list[str]]:
    """强主体组：命中时启用硬过滤。

    - 拉丁专名组（含单词）优先
    - 中文仅收紧后的实体片（面壁智能…），不做队名/口语硬过滤
    """
    groups = list(latin_name_groups(q))
    for t in cjk_subject_terms(q):
        if _is_strong_cjk_piece(t):
            groups.append([t])
    uniq: list[list[str]] = []
    seen: set[tuple[str, ...]] = set()
    for g in groups:
        key = tuple(g)
        if key in seen:
            continue
        seen.add(key)
        uniq.append(g)
    return uniq


def ranking_terms(q: str) -> set[str]:
    """供 rerank / overlap 使用的词：去掉噪声与队名泛化词。"""
    terms: set[str] = set()
    for g in strong_anchor_groups(q):
        for t in g:
            terms.add(t)
        if len(g) >= 2:
            terms.add(" ".join(g))
    # 保留少量非噪声中文内容词（硬件/具身等主题），但权重走 overlap 自然比例
    for t in cjk_subject_terms(q):
        if t not in _QUERY_NOISE_CJK:
            terms.add(t)
    # 丢掉纯噪声拉丁
    terms = {t for t in terms if t and t.lower() not in _LATIN_STOP and t not in _QUERY_NOISE_CJK}
    return terms


def hit_matches_anchor_group(h: dict[str, Any], group: list[str]) -> bool:
    """一组锚点全部出现在命中里才算（多词姓名防半截误命中）。"""
    if not group:
        return False
    blob = _hit_blob(h)
    phrase = " ".join(group)
    if len(group) >= 2 and phrase in blob:
        return True
    return all(tok.lower() in blob for tok in group)


def hit_matches_any_strong(h: dict[str, Any], groups: list[list[str]]) -> bool:
    return any(hit_matches_anchor_group(h, g) for g in groups or [])


def filter_hits_by_strong_anchors(
    hits: list[dict[str, Any]],
    q: str,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """有强主体时：只保留命中主体的条目；全无则返回空（诚实未召回）。

    无强主体（纯话题/交叉队名问法）→ 不过滤，保持原列表。
    """
    groups = strong_anchor_groups(q)
    meta: dict[str, Any] = {
        "anchor_groups": groups,
        "anchor_filter": "off",
        "pre_filter_n": len(hits or []),
        "post_filter_n": len(hits or []),
    }
    if not groups:
        return list(hits or []), meta

    kept = [h for h in (hits or []) if hit_matches_any_strong(h, groups)]
    meta["anchor_filter"] = "strict"
    meta["post_filter_n"] = len(kept)
    return kept, meta
