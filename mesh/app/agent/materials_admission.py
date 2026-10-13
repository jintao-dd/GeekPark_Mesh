"""成文材料准入：相关 + 团队覆盖 + 字符预算。

放在检索排序之后、喂 mouth 之前。不改召回/RRF 基线；只决定「哪些进成文」。
可关：MESH_MATERIALS_ADMIT=0。
"""
from __future__ import annotations

import os
import re
from typing import Any

_TOKEN_RE = re.compile(r"[\u4e00-\u9fff]{2,}|[A-Za-z][A-Za-z0-9+.#-]{1,}", re.I)
_STOP = frozenset(
    {
        "我们",
        "你们",
        "他们",
        "最近",
        "有没有",
        "哪些",
        "什么",
        "相关",
        "公司",
        "或者",
        "以及",
        "进行",
        "讨论",
        "记录",
        "团队",
        "关于",
        "列出",
        "总结",
    }
)
_META_SECTIONS = frozenset({"检索范围", "查询说明", "检索说明"})


def admission_enabled() -> bool:
    raw = (os.environ.get("MESH_MATERIALS_ADMIT") or "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _env_int(name: str, default: int) -> int:
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _query_tokens(q: str) -> list[str]:
    out: list[str] = []
    for t in _TOKEN_RE.findall(q or ""):
        t = t.strip()
        if len(t) < 2 or t in _STOP:
            continue
        if t not in out:
            out.append(t)
    return out[:16]


def _team_of(ctx: dict) -> str:
    t = (
        str(ctx.get("归属团队") or ctx.get("团队") or ctx.get("owner_team") or "")
        .strip()
    )
    return t or "未分队"


def _norm_team_label(team: str) -> str:
    """花名册「社区内容」与周报「社群」等写法归一，便于 prefer_teams 对上。"""
    t = (team or "").strip()
    if not t or t == "未分队":
        return t
    try:
        from .. import db as mesh_db

        n = mesh_db.normalize_team(t)
        return (n or t).strip()
    except Exception:
        return t


def _is_meta(ctx: dict) -> bool:
    sec = str(ctx.get("章节") or ctx.get("section") or "").strip()
    return sec in _META_SECTIONS


def _blob(ctx: dict) -> str:
    return " ".join(
        [
            str(ctx.get("标题") or ctx.get("title") or ""),
            str(ctx.get("内容") or ctx.get("body") or ""),
            str(ctx.get("实体") or ""),
            str(ctx.get("角色") or ""),
        ]
    )


def _overlap_score(q: str, ctx: dict) -> float:
    toks = _query_tokens(q)
    if not toks:
        return 0.0
    low = _blob(ctx).lower()
    hit = sum(1 for t in toks if t.lower() in low)
    return hit / max(1, len(toks))


def _relevance(
    ctx: dict,
    q: str,
    *,
    prefer_person: str = "",
    prefer_team: str = "",
    prefer_teams: list[str] | None = None,
) -> float:
    raw = ctx.get("score")
    try:
        sc = float(raw)
    except (TypeError, ValueError):
        sc = None
    ov = _overlap_score(q, ctx)
    base = ov if sc is None else float(sc) + 0.35 * ov
    # 意图线索加分（如「和我相关」→ 本人/其队更贴意图），不是「某类源必须靠前」
    blob = _blob(ctx)
    person = (prefer_person or "").strip()
    person_hit = bool(person and person in blob)
    if person_hit:
        base += 0.45
    teams = [str(t).strip() for t in (prefer_teams or []) if str(t).strip()]
    one = (prefer_team or "").strip()
    if one and one not in teams:
        teams = [one] + teams
    ctx_team = _team_of(ctx)
    prefer_norm = {_norm_team_label(t) for t in teams if t}
    prefer_norm.discard("")
    ctx_norm = _norm_team_label(ctx_team)
    team_hit = bool(
        prefer_norm
        and (ctx_team in teams or ctx_norm in prefer_norm)
    )
    if team_hit:
        # 人名未进周报正文时，靠其队材料成文；队匹配要够强才能压过公司噪音
        base += 0.55 if (person and not person_hit) else 0.35
    return base


def _est_chars(ctx: dict) -> int:
    """与 adapters 拼装量级接近的字符估计（偏保守）。"""
    title = str(ctx.get("标题") or ctx.get("title") or "")
    body = str(ctx.get("内容") or ctx.get("body") or "")[:2500]
    team = _team_of(ctx)
    extra = 80 + len(team) + len(str(ctx.get("期号") or ""))
    return extra + len(title) + min(len(body), 2500)


def admit_contexts(
    contexts: list[dict] | None,
    q: str,
    *,
    max_items: int | None = None,
    char_budget: int | None = None,
    min_per_team: int | None = None,
    prefer_person: str = "",
    prefer_team: str = "",
    prefer_teams: list[str] | None = None,
) -> tuple[list[dict], dict[str, Any]]:
    """从已排序候选里挑成文材料：弱相关可丢、按队保底、按预算打包。

    prefer_person / prefer_team(s)：意图相关度线索；宽召回后排序，不按来源类型砍源。
    """
    meta: dict[str, Any] = {
        "applied": False,
        "n_in": 0,
        "n_kept": 0,
        "n_dropped_weak": 0,
        "n_dropped_budget": 0,
        "teams_covered": [],
    }
    prefer_person = (prefer_person or "").strip()
    prefer_team = (prefer_team or "").strip()
    prefer_teams_l = [str(t).strip() for t in (prefer_teams or []) if str(t).strip()]
    if prefer_team and prefer_team not in prefer_teams_l:
        prefer_teams_l = [prefer_team] + prefer_teams_l
    rows = [c for c in (contexts or []) if isinstance(c, dict) and not _is_meta(c)]
    meta["n_in"] = len(rows)
    if not rows:
        return [], meta
    if not admission_enabled():
        meta["reason"] = "disabled"
        kept = rows[: max_items or _env_int("MESH_ADMIT_MAX_ITEMS", 100)]
        meta["n_kept"] = len(kept)
        meta["teams_covered"] = sorted({_team_of(c) for c in kept})
        return kept, meta

    max_items = max_items if max_items is not None else _env_int("MESH_ADMIT_MAX_ITEMS", 100)
    char_budget = (
        char_budget
        if char_budget is not None
        else _env_int("MESH_ADMIT_CHAR_BUDGET", 128000)
    )
    min_per_team = (
        min_per_team
        if min_per_team is not None
        else _env_int("MESH_ADMIT_MIN_PER_TEAM", 1)
    )
    weak_ratio = _env_float("MESH_ADMIT_WEAK_RATIO", 0.15)
    weak_overlap = _env_float("MESH_ADMIT_WEAK_OVERLAP", 0.12)

    def _rel(c: dict) -> float:
        return _relevance(
            c,
            q,
            prefer_person=prefer_person,
            prefer_team=prefer_team,
            prefer_teams=prefer_teams_l,
        )

    scored: list[tuple[float, float, dict]] = []
    for c in rows:
        rel = _rel(c)
        ov = _overlap_score(q, c)
        scored.append((rel, ov, c))
    scored.sort(key=lambda x: (-x[0], -x[1]))
    top1 = scored[0][0] if scored else 0.0
    weak_floor = max(0.0, top1 * weak_ratio) if top1 > 0 else 0.0

    # 分队
    by_team: dict[str, list[tuple[float, float, dict]]] = {}
    for rel, ov, c in scored:
        by_team.setdefault(_team_of(c), []).append((rel, ov, c))

    selected: list[dict] = []
    selected_ids: set[int] = set()
    dropped_weak = 0

    def _key(c: dict) -> int:
        return id(c)

    def _try_add(c: dict, *, force: bool = False) -> bool:
        nonlocal dropped_weak
        if _key(c) in selected_ids:
            return False
        if len(selected) >= max_items:
            return False
        est = _est_chars(c)
        used = sum(_est_chars(x) for x in selected)
        if used + est > char_budget and selected and not force:
            return False
        # force 保底时若超预算：仍加入，后面由预算压缩处理
        if force and used + est > char_budget and selected:
            # 尝试挤掉非保底弱条
            pass
        selected.append(c)
        selected_ids.add(_key(c))
        return True

    # 1) 各队保底（队内最高分）；prefer_team 先保底，避免被它队淹没
    floor_ids: set[int] = set()
    team_order = sorted(
        by_team.items(),
        key=lambda kv: (
            0 if prefer_team and kv[0] == prefer_team else 1,
            -len(kv[1]),
        ),
    )
    for team, items in team_order:
        take_n = min(min_per_team, len(items))
        for rel, ov, c in items[:take_n]:
            if _try_add(c, force=True):
                floor_ids.add(_key(c))

    # 2) 按全局分填满；弱相关跳过（非保底）
    for rel, ov, c in scored:
        if _key(c) in selected_ids:
            continue
        is_weak = (rel < weak_floor and ov < weak_overlap) if top1 > 0 else (ov < weak_overlap)
        if is_weak:
            dropped_weak += 1
            continue
        if not _try_add(c, force=False):
            meta["n_dropped_budget"] = meta.get("n_dropped_budget", 0) + 1
            # 预算满则停填非保底
            used = sum(_est_chars(x) for x in selected)
            if used >= char_budget or len(selected) >= max_items:
                break

    # 3) 预算压缩：超标时先删非保底、低分
    def _pack_to_budget(rows_in: list[dict]) -> list[dict]:
        # 保底优先保留，其余按相关分从高到低
        floor = [c for c in rows_in if _key(c) in floor_ids]
        rest = [c for c in rows_in if _key(c) not in floor_ids]
        rest_scored = sorted(rest, key=_rel, reverse=True)
        out: list[dict] = []
        used = 0
        for c in floor + rest_scored:
            est = _est_chars(c)
            if out and used + est > char_budget:
                continue
            if len(out) >= max_items:
                break
            out.append(c)
            used += est
        return out

    before_pack = list(selected)
    selected = _pack_to_budget(selected)
    meta["n_dropped_budget"] = max(
        0, len(before_pack) - len(selected)
    ) + int(meta.get("n_dropped_budget") or 0)

    # 保序：按原 scored 顺序重排已选，便于成文稳定
    order = {_key(c): i for i, (_, _, c) in enumerate(scored)}
    selected.sort(key=lambda c: order.get(_key(c), 10**9))

    meta.update(
        {
            "applied": True,
            "n_kept": len(selected),
            "n_dropped_weak": dropped_weak,
            "teams_covered": sorted({_team_of(c) for c in selected}),
            "max_items": max_items,
            "char_budget": char_budget,
            "weak_floor": round(weak_floor, 5),
            "top1_score": round(top1, 5),
            "prefer_person": prefer_person or "",
            "prefer_team": prefer_team or "",
            "prefer_teams": list(prefer_teams_l),
        }
    )
    return selected, meta


def shrink_material_sections(body: str, *, char_cap: int) -> str:
    """超帽时按 ### 整段收缩，避免尾部切碎半条。"""
    text = (body or "").strip()
    if len(text) <= char_cap:
        return text
    parts = re.split(r"(?m)(?=^### )", text)
    if len(parts) <= 1:
        # 无分节：按行删尾
        lines = text.splitlines()
        out: list[str] = []
        used = 0
        for ln in lines:
            if used + len(ln) + 1 > char_cap and out:
                break
            out.append(ln)
            used += len(ln) + 1
        return "\n".join(out).strip()
    kept: list[str] = []
    used = 0
    for p in parts:
        if not p.strip():
            continue
        if used + len(p) > char_cap and kept:
            break
        kept.append(p)
        used += len(p)
    return "".join(kept).strip()
