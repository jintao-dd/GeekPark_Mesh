"""期号日期规则。

规则：
  - 已上线：期号按上线日（published_at）；上线后若更新日更晚，按最新更新日期
  - 草稿：按 date_end（创建默认当天）；若有更新且更新日期更晚，按最新更新日期
    （重新生成预览会抬 updated_at，大日期应跟到当天）

slug 仍是 URL/库内主键，不随期号展示日改写。
"""
from __future__ import annotations

import datetime
import re
from typing import Any


def parse_stamp_date(value: Any) -> datetime.date | None:
    if not value:
        return None
    s = str(value).strip()
    if not s:
        return None
    try:
        return datetime.date.fromisoformat(s[:10])
    except ValueError:
        return None


def normalize_issue_slug(value: Any) -> str:
    """把任意日期字符串规范为 YYYY-MM-DD（补零）。空/非法则返回原样。"""
    if not value:
        return ""
    s = str(value).strip()
    if not s:
        return ""
    # 兼容 2026-8-17、2026/8/17、2026.8.17 等历史缺零写法
    m = re.match(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})$", s)
    if m:
        try:
            return datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
        except ValueError:
            pass
    return s


def is_issue_date_slug(value: Any) -> bool:
    """是否为规范后的 YYYY-MM-DD 期号 token（排除 item/chunk 等）。"""
    s = normalize_issue_slug(value)
    return bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", s or ""))


def load_published_display_map(con) -> dict[str, str]:
    """slug(YYYY-MM-DD) → 读者可见期号（如 2026.8.31）。

    往期周报下拉用的是 display，Ask/飞书若只写 slug 会对不上。
    """
    out: dict[str, str] = {}
    try:
        rows = con.execute(
            "SELECT slug, period_label, date_end, published_at, updated_at, status "
            "FROM issues WHERE status='published'"
        ).fetchall()
    except Exception:
        return out
    for r in rows:
        d = dict(r)
        slug = normalize_issue_slug(d.get("slug")) or str(d.get("slug") or "").strip()
        if not slug:
            continue
        label = issue_display_date(d) or str(d.get("period_label") or "").strip()
        if label:
            out[slug] = label
            # 也收一份不补零 slug，方便旧材料命中
            raw = str(d.get("slug") or "").strip()
            if raw and raw not in out:
                out[raw] = label
    return out


def display_period_for_slug(slug: str, mapping: dict[str, str] | None = None) -> str:
    """优先映射到读者可见期号；没有映射则退回规范 slug。"""
    s = normalize_issue_slug(slug) or str(slug or "").strip()
    if not s:
        return ""
    if mapping:
        if s in mapping:
            return mapping[s]
        raw = str(slug or "").strip()
        if raw in mapping:
            return mapping[raw]
    return s


def rewrite_slugs_to_display_periods(text: str, mapping: dict[str, str] | None) -> str:
    """把正文里的 slug 期号改写成往期菜单同款显示（不改非日期 token）。"""
    if not text or not mapping:
        return text or ""

    def _label_for(raw: str) -> str:
        return display_period_for_slug(raw, mapping)

    def _br(m: re.Match[str]) -> str:
        raw = m.group(1)
        lab = _label_for(raw)
        # 已是「期」后缀则保持
        return f"[{lab} 期]"

    t = text
    # [2026-08-17] / [2026-08-17 期]
    t = re.sub(
        r"\[((?:20\d{2})[-/.](?:0?\d|1[0-2])[-/.](?:0?[1-9]|[12]\d|3[01]))\](?:\s*期)?",
        _br,
        t,
    )
    # 2026-08-17 期（无括号）
    def _bare(m: re.Match[str]) -> str:
        return f"{_label_for(m.group(1))} 期"

    t = re.sub(
        r"(?<![0-9])((?:20\d{2})-(?:0?\d|1[0-2])-(?:0?[1-9]|[12]\d|3[01]))\s*期",
        _bare,
        t,
    )
    return t


def normalize_issue_ref(ref: str) -> str:
    """规范 evidence ref 里的期号段：ev:ctx:2026-8-17:4 → ev:ctx:2026-08-17:4。"""
    r = (ref or "").strip()
    if not r:
        return r
    if r.startswith("issue:"):
        slug = r.split(":", 1)[1]
        return f"issue:{normalize_issue_slug(slug) or slug}"
    m = re.match(r"^(ev:(?:ctx|rel):)([^:]+)(.*)$", r, re.I)
    if m:
        prefix, slug, rest = m.group(1), m.group(2), m.group(3)
        norm = normalize_issue_slug(slug) or slug
        return f"{prefix}{norm}{rest}"
    # 兼容旧式 ev:2026-8-17:item:4251
    m = re.match(r"^(ev:)(\d{4}-\d{1,2}-\d{1,2})(:.*)$", r, re.I)
    if m:
        prefix, slug, rest = m.group(1), m.group(2), m.group(3)
        norm = normalize_issue_slug(slug) or slug
        return f"{prefix}{norm}{rest}"
    return r


def format_period_label(d: datetime.date) -> str:
    """读者可见期号：2026.8.27（月日不补零）。"""
    return f"{d.year}.{d.month}.{d.day}"


def issue_period_date(issue: dict[str, Any] | None) -> datetime.date | None:
    """计算本期应展示/排序用的期号日期。"""
    if not issue:
        return None
    status = str(issue.get("status") or "").strip()
    published = bool(issue.get("published_at")) or status == "published"
    upd = parse_stamp_date(issue.get("updated_at"))
    if published:
        pub = parse_stamp_date(issue.get("published_at"))
        if pub and upd and upd > pub:
            return upd
        return pub or upd or parse_stamp_date(issue.get("date_end"))
    # 草稿：创建日为 date_end；改稿/重新预览后跟最新更新日期
    end = parse_stamp_date(issue.get("date_end"))
    if end and upd and upd > end:
        return upd
    return end or upd


def issue_display_date(issue: dict[str, Any] | None) -> str:
    d = issue_period_date(issue)
    if d:
        return format_period_label(d)
    if not issue:
        return ""
    return (issue.get("period_label") or issue.get("slug") or "").strip()


def period_fields_for_day(day: datetime.date) -> dict[str, str]:
    iso = day.isoformat()
    return {
        "period_label": format_period_label(day),
        "date_start": iso,
        "date_end": iso,
    }


def period_fields_for_stamp(stamp: str | None) -> dict[str, str]:
    day = parse_stamp_date(stamp) or datetime.date.today()
    return period_fields_for_day(day)


def sql_order_published_desc() -> str:
    """已上线列表排序：更新日期优先，否则上线日，否则 date_end。"""
    return (
        "COALESCE(NULLIF(updated_at, ''), NULLIF(published_at, ''), date_end) DESC"
    )


def list_latest_published(con, limit: int = 2) -> list[dict[str, Any]]:
    """已上线期次，按展示排序取最近 N 期（含 slug/日期字段）。"""
    n = max(0, int(limit or 0))
    if n <= 0 or con is None:
        return []
    rows = con.execute(
        "SELECT slug, period_label, date_start, date_end, published_at, updated_at, status "
        "FROM issues WHERE status='published' "
        "AND published_json IS NOT NULL AND TRIM(published_json) != '' "
        f"ORDER BY {sql_order_published_desc()}, id DESC LIMIT ?",
        (n,),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        d["slug"] = normalize_issue_slug(d.get("slug")) or str(d.get("slug") or "").strip()
        if d["slug"]:
            out.append(d)
    return out


def published_window_for_latest(
    con, limit: int = 2
) -> tuple[str | None, str | None, list[dict[str, Any]]]:
    """最新 N 期覆盖的检索时间窗 (date_from, date_to, issues)。

    事实表按 date_end 过滤：date_from 取这 N 期里最早的 date_end（无则 date_start），
    使检索落在「最新 N 期」而不是全量已上线。
    """
    issues = list_latest_published(con, limit=limit)
    if not issues:
        return None, None, []
    starts: list[str] = []
    ends: list[str] = []
    for iss in issues:
        de = str(iss.get("date_end") or "").strip()[:10]
        ds = str(iss.get("date_start") or "").strip()[:10]
        # 窗下沿：优先 date_end（与 entity_team_facts 对齐），否则 date_start
        low = de or ds
        high = de or ds
        if low:
            starts.append(low)
        if high:
            ends.append(high)
    date_from = min(starts) if starts else None
    date_to = max(ends) if ends else None
    return date_from, date_to, issues
