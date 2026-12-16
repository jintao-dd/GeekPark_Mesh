"""Notion CRM 检索（硅谷/思琪·Lilyann 对外沟通底盘）。

People 为枢纽；Takes=沟通详情主源（最完整）；Interactions=轻量事件壳（往往不全）。
支持 mode=stats（结构化计数）与 mode=cross（与周报交叉）。
不进 Published Ask 主链；source_tier=crm_prior。
永不返回 email / wechat。
"""
from __future__ import annotations

import re
from typing import Any

from .models import ClaimBinding, ToolResult

# CRM 字段里的对外名 → 对内称呼
_OWNER_DISPLAY = {
    "lilyann": "思琪（Lilyann）",
    "lilyanna": "思琪（Lilyann）",
    "sean shen": "Sean Shen",
}

_SIQI_ALIASES = frozenset({"思琪", "赵思琪", "lilyann", "lilyanna", "siqi"})

# 触发 CRM 的关键词（与 supervisor.plan._CRM_ASK_RE 对齐）
_CRM_CTX_RE = re.compile(
    r"(硅谷|CRM|人脉库|对外人脉|创业者库|Notion\s*CRM|思琪侧|海外\s*BD|\bBD\b|湾区|思琪)",
    re.I,
)
_WEEKLY_EXPLICIT_RE = re.compile(r"(周报|已上线|本期|上期|往期|期次)", re.I)
_COUNT_RE = re.compile(
    r"(多少|几[个位家]|一共|总共|总数|规模|计数|有几)",
    re.I,
)
_ARCHIVE_RE = re.compile(
    r"(档案|人脉库|底库|一共有多少人|总共有多少人|CRM\s*里?有多少人|库里有多少)",
    re.I,
)
_COMPANY_RE = re.compile(r"(公司|企业|机构)", re.I)
_TAKE_RE = re.compile(r"(判断|Take|takes|跟进判断|下一步|verdict)", re.I)
_TOUCH_RE = re.compile(
    r"(接触|沟通过|跟进过|见面|见过|聊过|拜访|对接|互动|沟通)",
    re.I,
)
_CROSS_RE = re.compile(
    r"(交叉|两边|周报里有没有|CRM\s*有但|周报有但|都出现|只有CRM|只有周报|"
    r"CRM.*周报|周报.*CRM|人脉库.*周报|周报.*人脉)",
    re.I,
)
# Takes 里尚未真正沟通的条目（档案预填），不计「沟通过」
_PRECONTACT_RE = re.compile(
    r"(尚未联系|待联系|Pre-contact|未接触|还没联系|未联系|尚未接触)",
    re.I,
)

_METRIC_LABELS = {
    "people_archive": "人脉档案人数",
    "people_touched": "沟通过的人数（Takes 去重，排除尚未联系）",
    "companies": "公司档案数",
    "takes": "有判断的 Takes 数（含尚未联系）",
}


def _is_precontact_verdict(verdict: str) -> bool:
    return bool(_PRECONTACT_RE.search(verdict or ""))


def _owner_label(raw: str) -> str:
    s = (raw or "").strip()
    if not s:
        return "思琪侧"
    parts = []
    for p in re.split(r"[,，、/]", s):
        p = p.strip()
        if not p:
            continue
        parts.append(_OWNER_DISPLAY.get(p.lower(), p))
    return "、".join(parts) if parts else "思琪侧"


def _like(q: str) -> str:
    return f"%{(q or '').strip()}%"


# CJK 上限 12：避免整句中文被 {2,} 贪成一个超长 LIKE 词（零命中或乱命中）
_CRM_TERM_RE = re.compile(r"[\u4e00-\u9fff]{2,12}|[A-Za-z][A-Za-z0-9+.#-]{1,}")
_CRM_TERM_STOP = frozenset(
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
        "计划",
        "信息",
        "讨论",
        "记录",
        "团队",
        "帮我",
        "找一些",
        "找人",
        "可以",
        "了解",
        "一下",
        "这个",
        "详细",
        "信息",
        "创业者",  # 太泛，单独搜噪声大；靠其它词 + 宽召回
        "创始人",
        "沟通",
        "跟进",
        "我想",
        "那边",
        "一条",
        "最新",
        "近期",
    }
)
# 仅地标/库名、无具体人企时：按「近期 Takes」召回，避免 LIKE%硅谷% 只捞到旧的带标签条目
_CRM_GEO_META_TERMS = frozenset(
    {
        "硅谷",
        "湾区",
        "crm",
        "人脉库",
        "海外",
        "bd",
        "思琪侧",
        "思琪",
        "lilyann",
        "notion",
    }
)
_LATEST_COMMS_RE = re.compile(
    r"最新一条|最近一条|最近一次|上一次沟通|"
    r"最新沟通|最近沟通|近期沟通|最新跟进|最近跟进|"
    r"最新的?沟通|最近的?沟通|最新的?跟进|最近的?跟进|"
    r"最新.*沟通|沟通.*最新|最近.*沟通|最近见了谁|最近聊了谁",
    re.I,
)
# 常见英文名短称：库里是 Ted Xiao，用户常写 Teddy
_PERSON_TERM_ALIASES = {
    "teddy": ("Ted", "Teddy"),
    "ted": ("Ted", "Teddy"),
}
# 「最新」问句里剥掉的噪声，留下人名/公司种子
_LATEST_NOISE_RE = re.compile(
    r"最新一条|最近一条|最近一次|上一次|"
    r"最新的?沟通|最近的?沟通|近期沟通|最新的?跟进|最近的?跟进|"
    r"详细信息|详细|沟通记录|跟进记录|沟通详情|"
    r"我想了解|了解一下|帮我查|可以看|有没有|见了谁|聊了谁",
    re.I,
)


def _crm_query_terms(q: str) -> list[str]:
    """把「出海 / AI 硬件 / 新加坡」拆成可 LIKE 的短词；整句过长时避免零命中。"""
    raw = (q or "").strip()
    if not raw:
        return []
    parts: list[str] = []
    for chunk in re.split(r"[\s/／|｜,，、;；+]+", raw):
        chunk = chunk.strip()
        if len(chunk) >= 2:
            parts.append(chunk)
    toks: list[str] = []

    def _looks_like_full_question(s: str) -> bool:
        # 整句中文问不当 LIKE 种子（会零命中或乱命中）
        if len(s) > 16 and not re.search(r"[A-Za-z0-9]", s):
            return True
        if ("？" in s or "?" in s) and len(s) > 10:
            return True
        return False

    for p in parts or [raw]:
        if (
            2 <= len(p) <= 24
            and p not in _CRM_TERM_STOP
            and not _looks_like_full_question(p)
        ):
            if p not in toks:
                toks.append(p)
        for t in _CRM_TERM_RE.findall(p):
            t = t.strip()
            if len(t) < 2 or t in _CRM_TERM_STOP:
                continue
            if _looks_like_full_question(t):
                continue
            if t not in toks:
                toks.append(t)
            # 人名短称展开（Teddy → Ted）
            for alt in _PERSON_TERM_ALIASES.get(t.lower(), ()):
                if alt not in toks:
                    toks.append(alt)
    # 短专名/短种子保留；整句问句与长标签串不整句 LIKE
    if (
        2 <= len(raw) <= 40
        and raw not in toks
        and not re.search(r"[/／|｜,，、;；]", raw)
        and not _looks_like_full_question(raw)
    ):
        toks.insert(0, raw)
    toks = [t for t in toks if len(t) <= 24 and not _looks_like_full_question(t)]
    return toks[:12]


def _wants_recent_takes(q: str, mode: str) -> bool:
    """「最新/最近一条沟通」应走按 last_reviewed 的近期 Takes，不要被地标词筛旧。"""
    m = (mode or "").strip().lower()
    if m == "recent":
        return True
    return bool(_LATEST_COMMS_RE.search(q or ""))


def _terms_are_geo_meta_only(terms: list[str]) -> bool:
    if not terms:
        return True
    for t in terms:
        tl = (t or "").strip().lower()
        if not tl:
            continue
        if tl in _CRM_GEO_META_TERMS or (t or "").strip() in _CRM_GEO_META_TERMS:
            continue
        if tl in _CRM_TERM_STOP or (t or "").strip() in _CRM_TERM_STOP:
            continue
        return False
    return True


def _entity_seed_for_latest(q: str) -> str:
    """从「人+最新」问句抽出人名/公司种子；纯最新问句则返回空（走全库近期）。"""
    raw = (q or "").strip()
    if not raw:
        return ""
    s = _LATEST_NOISE_RE.sub(" ", raw)
    for w in sorted(_CRM_GEO_META_TERMS | _CRM_TERM_STOP, key=len, reverse=True):
        if not w:
            continue
        s = re.sub(re.escape(w), " ", s, flags=re.I)
    s = re.sub(r"[？?！!。．\.，,、；;：:\s]+", " ", s).strip()
    # 英文专名优先保留
    latin = re.findall(r"[A-Za-z][A-Za-z0-9+.#\-']{1,}", s)
    out: list[str] = []
    for t in latin:
        if t.lower() in _CRM_GEO_META_TERMS or t.lower() in _CRM_TERM_STOP:
            continue
        if t not in out:
            out.append(t)
        for alt in _PERSON_TERM_ALIASES.get(t.lower(), ()):
            if alt not in out:
                out.append(alt)
    # 剩余短中文块（2–8）当专名候选
    for t in re.findall(r"[\u4e00-\u9fff]{2,8}", s):
        if t in _CRM_TERM_STOP or t in _CRM_GEO_META_TERMS:
            continue
        if t not in out:
            out.append(t)
    return " ".join(out[:6]).strip()


def _table_ready(con) -> bool:
    try:
        n = con.execute("SELECT COUNT(*) AS c FROM crm_people").fetchone()["c"]
        return int(n or 0) > 0
    except Exception:
        try:
            con.rollback()
        except Exception:
            pass
        return False


def is_crm_context(q: str) -> bool:
    return bool(_CRM_CTX_RE.search(q or ""))


def is_weekly_explicit(q: str) -> bool:
    return bool(_WEEKLY_EXPLICIT_RE.search(q or ""))


def is_crm_count_question(q: str) -> bool:
    """硅谷/CRM 语境下的计数问句 → 应走 stats，不走周报 count。"""
    q = q or ""
    if not is_crm_context(q):
        return False
    if is_weekly_explicit(q):
        return False
    return bool(_COUNT_RE.search(q))


def is_crm_cross_question(q: str) -> bool:
    q = q or ""
    if not _CROSS_RE.search(q):
        return False
    return is_crm_context(q) or is_weekly_explicit(q) or bool(re.search(r"周报", q))


def infer_crm_metric(q: str) -> str:
    """从问句推断 stats metric。"""
    q = q or ""
    if _TAKE_RE.search(q) and not _TOUCH_RE.search(q):
        return "takes"
    if _COMPANY_RE.search(q) and not re.search(r"多少人|几个人", q):
        return "companies"
    if _ARCHIVE_RE.search(q) and not _TOUCH_RE.search(q):
        return "people_archive"
    if _TOUCH_RE.search(q) or re.search(r"接触了多少|跟进了多少|见了多少", q):
        return "people_touched"
    if re.search(r"多少人|几个人", q):
        if _ARCHIVE_RE.search(q) or re.search(r"一共|总共|库里|底库", q):
            return "people_archive"
        return "people_touched"
    if re.search(r"多少家|几家公司", q):
        return "companies"
    return "people_archive"


def _split_people_names(raw: str) -> list[str]:
    out: list[str] = []
    for part in re.split(r"[,，、/;；|]", raw or ""):
        name = part.strip()
        if not name or name in out:
            continue
        out.append(name)
    return out


def stats_crm(
    con,
    *,
    metric: str = "people_archive",
    date_from: str | None = None,
    date_to: str | None = None,
    sample_limit: int = 12,
    query: str = "",
) -> dict[str, Any]:
    """结构化计数。total 来自 SQL/去重，禁止用 sample 长度冒充。"""
    m = (metric or "people_archive").strip().lower()
    if m not in _METRIC_LABELS:
        m = "people_archive"
    sample: list[dict[str, Any]] = []
    total = 0
    event_count = 0
    caveats: list[str] = []
    window = {"date_from": date_from or "", "date_to": date_to or ""}

    if m == "people_archive":
        total = int(con.execute("SELECT COUNT(*) AS c FROM crm_people").fetchone()["c"] or 0)
        rows = con.execute(
            """
            SELECT display_name, company_names, headline, last_touched
            FROM crm_people
            ORDER BY
              CASE WHEN last_touched IS NOT NULL AND TRIM(last_touched) != '' THEN 0 ELSE 1 END,
              display_name
            LIMIT ?
            """,
            (int(sample_limit),),
        ).fetchall()
        sample = [
            {
                "name": r["display_name"] or "",
                "company": r["company_names"] or "",
                "headline": r["headline"] or "",
                "last_touched": r["last_touched"] or "",
            }
            for r in rows
        ]
        caveats.append("这是 Notion CRM 人脉档案总数，进库不等于沟通过。")
    elif m == "companies":
        total = int(con.execute("SELECT COUNT(*) AS c FROM crm_companies").fetchone()["c"] or 0)
        rows = con.execute(
            "SELECT name, one_liner, sector, stage FROM crm_companies ORDER BY name LIMIT ?",
            (int(sample_limit),),
        ).fetchall()
        sample = [
            {
                "name": r["name"] or "",
                "one_liner": r["one_liner"] or "",
                "sector": r["sector"] or "",
                "stage": r["stage"] or "",
            }
            for r in rows
        ]
        caveats.append("这是公司档案数，不是「接触过的公司」去重。")
    elif m == "takes":
        where = "verdict IS NOT NULL AND TRIM(verdict) != ''"
        params: list[Any] = []
        if date_from:
            where += " AND last_reviewed IS NOT NULL AND last_reviewed >= ?"
            params.append(date_from)
        if date_to:
            where += " AND last_reviewed IS NOT NULL AND last_reviewed <= ?"
            params.append(date_to)
        total = int(
            con.execute(f"SELECT COUNT(*) AS c FROM crm_takes WHERE {where}", params).fetchone()["c"]
            or 0
        )
        rows = con.execute(
            f"""
            SELECT name, person_names, verdict, scenario, owner, last_reviewed
            FROM crm_takes WHERE {where}
            ORDER BY last_reviewed DESC, name LIMIT ?
            """,
            [*params, int(sample_limit)],
        ).fetchall()
        sample = [
            {
                "person": r["person_names"] or "",
                "name": r["name"] or "",
                "verdict": (r["verdict"] or "")[:160],
                "owner": _owner_label(r["owner"] or "Lilyann"),
                "last_reviewed": r["last_reviewed"] or "",
            }
            for r in rows
        ]
        caveats.append(
            "Takes 含跟进判断与沟通详情，属 CRM 语境，不是已上线周报事实；"
            "本口径含「尚未联系」预填条，若问沟通过多少人请用 people_touched。"
        )
    else:  # people_touched — Takes 是沟通主源；Interactions 过薄，不作计数依据
        where = "verdict IS NOT NULL AND TRIM(verdict) != ''"
        params: list[Any] = []
        if date_from:
            where += " AND last_reviewed IS NOT NULL AND last_reviewed >= ?"
            params.append(date_from)
        if date_to:
            where += " AND last_reviewed IS NOT NULL AND last_reviewed <= ?"
            params.append(date_to)
        rows = con.execute(
            f"""
            SELECT name, person_names, verdict, owner, last_reviewed
            FROM crm_takes WHERE {where}
            ORDER BY last_reviewed DESC, name
            """,
            params,
        ).fetchall()
        contacted = [r for r in rows if not _is_precontact_verdict(r["verdict"] or "")]
        event_count = len(contacted)
        seen: dict[str, dict[str, Any]] = {}
        for r in contacted:
            names = _split_people_names(r["person_names"] or "")
            if not names and (r["name"] or "").strip():
                names = [(r["name"] or "").strip()]
            if not names:
                names = ["（未挂人）"]
            for name in names:
                key = name.casefold()
                if key not in seen:
                    seen[key] = {
                        "name": name,
                        "last_date": r["last_reviewed"] or "",
                        "last_type": "Take",
                        "events": 1,
                        "verdict": (r["verdict"] or "")[:120],
                    }
                else:
                    seen[key]["events"] = int(seen[key].get("events") or 0) + 1
                    if (r["last_reviewed"] or "") > (seen[key].get("last_date") or ""):
                        seen[key]["last_date"] = r["last_reviewed"] or ""
                        seen[key]["verdict"] = (r["verdict"] or "")[:120]
        ordered = sorted(
            seen.values(),
            key=lambda x: (x.get("last_date") or "", x.get("name") or ""),
            reverse=True,
        )
        total = len(ordered)
        sample = ordered[: int(sample_limit)]
        takes_total = int(con.execute("SELECT COUNT(*) AS c FROM crm_takes").fetchone()["c"] or 0)
        pre_n = len(rows) - event_count
        caveats.append(
            f"按 Takes（沟通详情主源）去重计人；已排除「尚未联系/待联系」"
            f"{f' {pre_n} 条' if pre_n else ''}。"
            f"当前底库共 {takes_total} 条 Takes"
            + (f"，本窗已沟通口径 {event_count} 条" if (date_from or date_to) else f"，已沟通口径 {event_count} 条")
            + "。"
        )
        if event_count and total:
            caveats.append(
                f"Takes {event_count} 条 / 去重人数 {total}（同一人多条 Takes 不计多人）。"
            )
        try:
            ix_total = int(
                con.execute("SELECT COUNT(*) AS c FROM crm_interactions").fetchone()["c"] or 0
            )
        except Exception:
            ix_total = 0
        if ix_total:
            caveats.append(
                f"Interactions 事件表另有 {ix_total} 条（偏事件壳，通常不如 Takes 完整），不计入本口径。"
            )

    label = _METRIC_LABELS[m]
    lines = [
        "【硅谷 CRM · 结构化统计】",
        "说明：来自 Notion CRM 底库，不是已上线周报。",
        f"口径：{label}",
        f"总数：**{total}**",
    ]
    if query:
        lines.append(f"查询：{query}")
    if date_from or date_to:
        lines.append(f"时间窗：{date_from or '不限'} → {date_to or '至今'}")
    for c in caveats:
        lines.append(f"注意：{c}")
    if sample:
        lines.append("")
        lines.append(f"## 样例（最多 {len(sample)} 条，不是总数）")
        for it in sample:
            if m == "people_touched":
                bit = f"- **{it.get('name')}**"
                if it.get("last_date"):
                    bit += f"（审阅 {it['last_date']}）"
                if it.get("events") and int(it.get("events") or 0) > 1:
                    bit += f" · {it['events']} 条 Takes"
                if it.get("verdict"):
                    bit += f"：{it['verdict'][:80]}"
                lines.append(bit)
            elif m == "companies":
                bit = f"- **{it.get('name')}**"
                if it.get("sector"):
                    bit += f"｜{it['sector']}"
                lines.append(bit)
            elif m == "takes":
                who = it.get("person") or it.get("name") or "（未挂人）"
                lines.append(f"- **{who}**：{(it.get('verdict') or '')[:80]}")
            else:
                bit = f"- **{it.get('name')}**"
                if it.get("company"):
                    bit += f" @ {it['company']}"
                lines.append(bit)

    return {
        "ok": True,
        "empty": total <= 0,
        "mode": "stats",
        "metric": m,
        "metric_label": label,
        "total": total,
        "event_count": event_count,
        "sample": sample,
        "sample_n": len(sample),
        "window": window,
        "caveats": caveats,
        "query": query,
        "text": "\n".join(lines),
        "source_tier": "crm_prior",
        "owner_line": "思琪（Lilyann）· 硅谷 CRM",
        "items": [
            {
                "title": it.get("name") or it.get("person") or label,
                "snippet": str(
                    it.get("verdict") or it.get("company") or it.get("last_date") or ""
                )[:80],
                "kind": f"stats:{m}",
            }
            for it in sample[:8]
        ],
        "n_hits": total,
        "crm_metric": m,
    }


def _row_person(r) -> dict[str, Any]:
    return {
        "name": r["display_name"] or "",
        "company": r["company_names"] or "",
        "headline": r["headline"] or "",
        "sector": r["sector"] or "",
        "location": r["location"] or "",
        "last_touched": r["last_touched"] or "",
    }


def _search_people_once(con, term: str, *, limit: int) -> list[dict[str, Any]]:
    t = (term or "").strip()
    if not t:
        return []
    rows = con.execute(
        """
        SELECT display_name, company_names, headline, sector, location,
               last_touched, interaction_count
        FROM crm_people
        WHERE display_name LIKE ? OR aliases LIKE ? OR company_names LIKE ?
              OR headline LIKE ? OR COALESCE(sector,'') LIKE ?
              OR COALESCE(location,'') LIKE ?
        ORDER BY
          CASE WHEN display_name LIKE ? THEN 0 ELSE 1 END,
          CASE WHEN last_touched IS NOT NULL AND TRIM(last_touched) != '' THEN 0 ELSE 1 END,
          display_name
        LIMIT ?
        """,
        (_like(t), _like(t), _like(t), _like(t), _like(t), _like(t), _like(t), int(limit)),
    ).fetchall()
    out = [_row_person(r) for r in rows]
    if out:
        return out
    rows2 = con.execute(
        """
        SELECT display_name, company_names, headline, sector, location,
               last_touched, interaction_count
        FROM crm_people
        WHERE company_names LIKE ?
        ORDER BY
          CASE WHEN last_touched IS NOT NULL AND TRIM(last_touched) != '' THEN 0 ELSE 1 END,
          display_name
        LIMIT ?
        """,
        (_like(t), int(limit)),
    ).fetchall()
    return [_row_person(r) for r in rows2]


def _search_people(con, q: str, *, limit: int = 8) -> list[dict[str, Any]]:
    """整句 + 分词并集；宁可多召，留给成文判断。"""
    terms = _crm_query_terms(q) or ([q.strip()] if (q or "").strip() else [])
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    per = max(int(limit), 8)
    for term in terms:
        for p in _search_people_once(con, term, limit=per):
            key = (p.get("name") or "").strip().lower()
            if not key or key in seen:
                continue
            seen.add(key)
            out.append(p)
            if len(out) >= int(limit):
                return out
    return out


def _row_company(r) -> dict[str, Any]:
    return {
        "name": r["name"] or "",
        "one_liner": r["one_liner"] or "",
        "sector": r["sector"] or "",
        "stage": r["stage"] or "",
        "website": r["website"] or "",
    }


def _search_companies_once(con, term: str, *, limit: int) -> list[dict[str, Any]]:
    t = (term or "").strip()
    if not t:
        return []
    rows = con.execute(
        """
        SELECT name, one_liner, sector, stage, website
        FROM crm_companies
        WHERE name LIKE ? OR aliases LIKE ? OR one_liner LIKE ? OR sector LIKE ?
        ORDER BY CASE WHEN name LIKE ? THEN 0 ELSE 1 END, name
        LIMIT ?
        """,
        (_like(t), _like(t), _like(t), _like(t), _like(t), int(limit)),
    ).fetchall()
    out = [_row_company(r) for r in rows]
    if out:
        return out
    rows2 = con.execute(
        """
        SELECT name, one_liner, sector, stage, website
        FROM crm_companies
        WHERE people_names LIKE ?
        ORDER BY name
        LIMIT ?
        """,
        (_like(t), int(limit)),
    ).fetchall()
    return [_row_company(r) for r in rows2]


def _search_companies(con, q: str, *, limit: int = 8) -> list[dict[str, Any]]:
    terms = _crm_query_terms(q) or ([q.strip()] if (q or "").strip() else [])
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    per = max(int(limit), 8)
    for term in terms:
        for c in _search_companies_once(con, term, limit=per):
            key = (c.get("name") or "").strip().lower()
            if not key or key in seen:
                continue
            seen.add(key)
            out.append(c)
            if len(out) >= int(limit):
                return out
    return out


def _search_interactions(
    con,
    q: str = "",
    *,
    recent: bool = False,
    limit: int = 12,
) -> list[dict[str, Any]]:
    if recent or not (q or "").strip():
        rows = con.execute(
            """
            SELECT title, date_start, interact_type, people_names, our_side, output_link
            FROM crm_interactions
            ORDER BY date_start DESC, title DESC
            LIMIT ?
            """,
            (int(limit),),
        ).fetchall()
        return [
            {
                "date": r["date_start"] or "",
                "type": r["interact_type"] or "",
                "people": r["people_names"] or "",
                "title": r["title"] or "",
                "our_side": _owner_label(r["our_side"] or ""),
                "output_link": r["output_link"] or "",
            }
            for r in rows
        ]

    terms = _crm_query_terms(q) or [q.strip()]
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    per = max(int(limit), 8)
    for term in terms:
        rows = con.execute(
            """
            SELECT title, date_start, interact_type, people_names, our_side, output_link
            FROM crm_interactions
            WHERE title LIKE ? OR people_names LIKE ? OR interact_type LIKE ?
                  OR our_side LIKE ?
            ORDER BY date_start DESC
            LIMIT ?
            """,
            (_like(term), _like(term), _like(term), _like(term), int(per)),
        ).fetchall()
        for r in rows:
            key = f"{r['date_start']}|{r['title']}|{r['people_names']}"
            if key in seen:
                continue
            seen.add(key)
            out.append(
                {
                    "date": r["date_start"] or "",
                    "type": r["interact_type"] or "",
                    "people": r["people_names"] or "",
                    "title": r["title"] or "",
                    "our_side": _owner_label(r["our_side"] or ""),
                    "output_link": r["output_link"] or "",
                }
            )
            if len(out) >= int(limit):
                return out
    return out


def _takes_from_rows(rows) -> list[dict[str, Any]]:
    items = [
        {
            "notion_id": r["notion_id"] or "",
            "person": r["person_names"] or "",
            "name": r["name"] or "",
            "verdict": r["verdict"] or "",
            "scenario": r["scenario"] or "",
            "owner": _owner_label(r["owner"] or "Lilyann"),
            "last_reviewed": r["last_reviewed"] or "",
            "is_prospect": r["is_prospect"] or "",
        }
        for r in rows
    ]
    contacted = [t for t in items if not _is_precontact_verdict(t.get("verdict") or "")]
    pre = [t for t in items if _is_precontact_verdict(t.get("verdict") or "")]
    contacted.sort(key=lambda t: t.get("last_reviewed") or "", reverse=True)
    pre.sort(key=lambda t: t.get("last_reviewed") or "", reverse=True)
    return contacted + pre


def _search_takes(con, q: str = "", *, limit: int = 10) -> list[dict[str, Any]]:
    # 多取一些再排序：已沟通 Takes 优先，尚未联系垫后
    fetch_n = max(int(limit) * 2, int(limit) + 8)
    if not (q or "").strip() or (q or "").strip().lower() in _SIQI_ALIASES:
        rows = con.execute(
            """
            SELECT notion_id, name, person_names, verdict, scenario, owner, last_reviewed, is_prospect
            FROM crm_takes
            WHERE verdict IS NOT NULL AND TRIM(verdict) != ''
            ORDER BY last_reviewed DESC, name
            LIMIT ?
            """,
            (int(fetch_n),),
        ).fetchall()
        return _takes_from_rows(rows)[: int(limit)]

    terms = _crm_query_terms(q)
    # 分词后只剩停用/地标 → 按近期全量 Takes，避免整句或「硅谷」LIKE 把最新条目滤掉
    if not terms or _terms_are_geo_meta_only(terms):
        rows = con.execute(
            """
            SELECT notion_id, name, person_names, verdict, scenario, owner, last_reviewed, is_prospect
            FROM crm_takes
            WHERE verdict IS NOT NULL AND TRIM(verdict) != ''
            ORDER BY last_reviewed DESC, name
            LIMIT ?
            """,
            (int(fetch_n),),
        ).fetchall()
        return _takes_from_rows(rows)[: int(limit)]
    merged: list[dict[str, Any]] = []
    seen: set[str] = set()
    per = max(fetch_n, 12)
    for term in terms:
        rows = con.execute(
            """
            SELECT notion_id, name, person_names, verdict, scenario, owner, last_reviewed, is_prospect
            FROM crm_takes
            WHERE person_names LIKE ? OR name LIKE ? OR verdict LIKE ? OR scenario LIKE ?
            ORDER BY last_reviewed DESC, name
            LIMIT ?
            """,
            (_like(term), _like(term), _like(term), _like(term), int(per)),
        ).fetchall()
        for t in _takes_from_rows(rows):
            key = (t.get("notion_id") or t.get("person") or t.get("name") or "").strip().lower()
            if not key or key in seen:
                continue
            seen.add(key)
            merged.append(t)
            if len(merged) >= int(limit):
                return merged
    return merged[: int(limit)]


def _wants_takes_analysis_pack(q: str, mode: str) -> bool:
    """详情/近期沟通：多塞 Takes + timeline，供 mouth 分析。"""
    m = (mode or "").strip().lower()
    if m in ("take", "recent"):
        return True
    qq = q or ""
    return any(x in qq for x in ("详细", "跟进记录", "Takes", "沟通详情", "沟通记录"))


def _infer_mode(q: str, mode: str) -> str:
    m = (mode or "").strip().lower()
    if m in ("person", "company", "recent", "take", "stats", "cross"):
        return m
    # 意图由 planner（LLM）决定；这里不再用正则猜 stats/cross，缺就走 auto
    return "auto"


def _format_text(
    *,
    mode: str,
    query: str,
    people: list[dict],
    companies: list[dict],
    interactions: list[dict],
    takes: list[dict],
    broad_note: str = "",
) -> str:
    lines = [
        "【硅谷 CRM · 思琪（Lilyann）侧跟进】",
        "说明：来自 Notion CRM 底库，不是本期已上线周报。",
        "召回偏宽：下列为候选材料，相关性由成文判断；不要因标签字面不全就当零结果。",
    ]
    if broad_note:
        lines.append(broad_note)
    if query:
        lines.append(f"查询：{query}")

    if takes:
        lines.append("")
        lines.append("## 沟通详情（Takes · 主源）")
        for t in takes:
            who = t["person"] or t["name"] or "（未挂人）"
            bit = f"- **{who}**"
            if t["last_reviewed"]:
                bit += f"（审阅 {t['last_reviewed']}）"
            bit += f"：{t['verdict']}"
            if t["scenario"]:
                bit += f"｜场景：{t['scenario']}"
            lines.append(bit)
            # Take 页面正文 = 逐次沟通/判断变更的完整时间线，单条 verdict 装不下。
            tl = (t.get("timeline") or "").strip()
            if tl:
                lines.append("  <跟进记录>")
                for ln in tl.splitlines():
                    if ln.strip():
                        lines.append(f"  {ln}")
                lines.append("  </跟进记录>")

    if interactions:
        lines.append("")
        lines.append("## 事件索引（Interactions · 补充分，往往不全）")
        for ix in interactions:
            bit = f"- {ix['date'] or '?'} · {ix['type'] or '沟通'}"
            if ix["people"]:
                bit += f" · {ix['people']}"
            if ix["title"] and ix["title"] not in bit:
                bit += f" — {ix['title']}"
            if ix["our_side"]:
                bit += f"（我方：{ix['our_side']}）"
            lines.append(bit)

    if people and mode in ("person", "auto"):
        lines.append("")
        lines.append("## 人脉档案（People）")
        for p in people:
            bit = f"- **{p['name']}**"
            if p["company"]:
                bit += f" @ {p['company']}"
            if p["headline"]:
                bit += f" — {p['headline']}"
            lines.append(bit)

    if companies:
        lines.append("")
        lines.append("## 公司（Companies）")
        for c in companies:
            bit = f"- **{c['name']}**"
            if c["sector"]:
                bit += f"｜{c['sector']}"
            if c["one_liner"]:
                bit += f" — {c['one_liner']}"
            lines.append(bit)

    if not (takes or interactions or people or companies):
        lines.append("")
        lines.append("这轮 CRM 里没有匹配到人/沟通/判断。")
    return "\n".join(lines)


def search_crm(
    con,
    *,
    query: str = "",
    mode: str = "auto",
    limit: int = 10,
    metric: str = "",
    date_from: str | None = None,
    date_to: str | None = None,
    cross_op: str = "",
    entity_kind: str = "person",
    weekly_team: str = "",
) -> dict[str, Any]:
    """返回 payload dict（供 Tool 包装）。"""
    q = (query or "").strip()
    if not _table_ready(con):
        return {
            "ok": False,
            "empty": True,
            "error": "crm_empty",
            "text": "硅谷 CRM 底库还是空的（尚未从 Notion 同步）。",
            "source_tier": "crm_prior",
            "items": [],
            "n_hits": 0,
        }

    m = _infer_mode(q, mode)

    if m == "stats":
        from .. import qa_structured

        met = (metric or "").strip() or infer_crm_metric(q)
        df, dt = date_from, date_to
        if not df and not dt and met in ("people_touched", "takes"):
            w_from, w_to, _days = qa_structured.parse_window(q)
            df, dt = w_from, w_to
        return stats_crm(
            con,
            metric=met,
            date_from=df,
            date_to=dt,
            sample_limit=max(3, min(int(limit), 20)),
            query=q,
        )

    if m == "cross":
        from . import crm_cross

        op = (cross_op or "").strip() or crm_cross.infer_cross_op(q)
        kind = (entity_kind or "person").strip() or crm_cross.infer_entity_kind(q)
        df, dt = date_from, date_to
        if not df and not dt:
            from .. import qa_structured

            w_from, w_to, _days = qa_structured.parse_window(q)
            df, dt = w_from, w_to
        return crm_cross.cross_crm_weekly(
            con,
            op=op,
            entity_kind=kind,
            date_from=df,
            date_to=dt,
            weekly_team=weekly_team,
            query=q,
            limit=max(5, min(int(limit), 40)),
        )

    people: list[dict] = []
    companies: list[dict] = []
    interactions: list[dict] = []
    takes: list[dict] = []
    analysis = _wants_takes_analysis_pack(q, m)
    # 默认偏宽：多塞 Takes/人档，留给 mouth 判断
    take_limit = max(int(limit), 28) if analysis else max(int(limit), 24)
    people_limit = max(int(limit), 24)
    timeline_n = 10 if analysis else 8
    broad_note = ""

    force_recent = _wants_recent_takes(q, m)
    if m == "recent" or force_recent or (m == "auto" and not q):
        # 近期 / 「最新一条沟通」：按 last_reviewed；若问句里还有人名/公司种子则先按种子筛再按时间排
        entity_seed = _entity_seed_for_latest(q) if q else ""
        if entity_seed:
            takes = _search_takes(con, entity_seed, limit=take_limit)
            interactions = _search_interactions(
                con, entity_seed, recent=True, limit=min(8, take_limit)
            )
            # 种子过窄零命中时回退全库近期，避免空答
            if not takes:
                takes = _search_takes(con, "", limit=take_limit)
                interactions = _search_interactions(
                    con, "", recent=True, limit=min(8, take_limit)
                )
                broad_note = (
                    f"本轮按「{entity_seed}」精确命中 Takes 为空，已回退近期沟通候选；"
                    "成文须先说明是否点名命中。"
                )
        else:
            takes = _search_takes(con, "", limit=take_limit)
            interactions = _search_interactions(
                con, "", recent=True, limit=min(8, take_limit)
            )
    elif m == "take":
        takes = _search_takes(con, q, limit=take_limit)
        if q:
            interactions = _search_interactions(con, q, limit=min(6, take_limit))
            people = _search_people(con, q, limit=max(6, people_limit // 2))
    elif m == "company":
        companies = _search_companies(con, q, limit=people_limit)
    elif m == "person":
        people = _search_people(con, q, limit=people_limit) if q else []
        takes = (
            _search_takes(con, q, limit=take_limit)
            if q
            else _search_takes(con, "", limit=max(10, take_limit // 2))
        )
        interactions = (
            _search_interactions(con, q, limit=min(8, limit))
            if q
            else _search_interactions(con, "", recent=True, limit=6)
        )
        if not people and not takes and not interactions and q:
            companies = _search_companies(con, q, limit=8)
    else:
        people = _search_people(con, q, limit=people_limit)
        takes = _search_takes(con, q, limit=take_limit)
        interactions = _search_interactions(con, q, limit=min(8, take_limit))
        companies = _search_companies(con, q, limit=8)

    # 精确/分词仍偏薄：补近期 Takes 作候选——但「和我/交叉」禁止灌全库近期，避免顶替本人视角
    thin = len(people) + len(takes) + len(companies) < 3
    block_recent_dump = bool(
        re.search(r"(交叉|和我|与我|我相关|我有关|我这边|关于我|我自己|本人)", q or "")
    )
    if q and thin and not block_recent_dump:
        extra_takes = _search_takes(con, "", limit=take_limit)
        seen_t = {
            (t.get("notion_id") or t.get("person") or t.get("name") or "").strip().lower()
            for t in takes
        }
        for t in extra_takes:
            key = (t.get("notion_id") or t.get("person") or t.get("name") or "").strip().lower()
            if key and key not in seen_t:
                takes.append(t)
                seen_t.add(key)
            if len(takes) >= take_limit:
                break
        if not interactions:
            interactions = _search_interactions(con, "", recent=True, limit=min(8, take_limit))
        if not people:
            people = _search_people(con, q, limit=people_limit) or people
        broad_note = (
            "本轮按问句精确命中偏少，已追加近期沟通候选供判断；"
            "成文须先说明是否精确匹配，再列沾边样例，禁止说成「库里完全没有」。"
        )
    elif q and thin and block_recent_dump:
        broad_note = (
            "本轮为本人/交叉视角：精确命中偏少，**未**灌入近期全库候选；"
            "成文须先说本人或交叉是否有记录，禁止用无关近期沟通顶替。"
        )

    # 命中 Take 时挂上页面正文（详细沟通记录）。分析包多挂几条供 mouth 归纳。
    if takes:
        from .. import notion_crm

        for t in takes[:timeline_n]:
            nid = t.get("notion_id") or ""
            if nid:
                t["timeline"] = notion_crm.page_timeline_text(con, nid)

    text = _format_text(
        mode=m,
        query=q,
        people=people,
        companies=companies,
        interactions=interactions,
        takes=takes,
        broad_note=broad_note,
    )
    items = []
    for t in takes:
        items.append(
            {
                "title": t.get("person") or t.get("name"),
                "snippet": t.get("verdict"),
                "kind": "take",
            }
        )
        if (t.get("timeline") or "").strip():
            items.append(
                {
                    "title": f"{t.get('person') or t.get('name')} · 跟进记录",
                    "snippet": t["timeline"],
                    "kind": "take_timeline",
                }
            )
    for ix in interactions:
        items.append(
            {
                "title": ix.get("title") or ix.get("people"),
                "snippet": f"{ix.get('date')} {ix.get('type')}",
                "kind": "interaction",
            }
        )
    for p in people:
        items.append(
            {
                "title": p.get("name"),
                "snippet": p.get("company") or p.get("headline"),
                "kind": "person",
            }
        )

    return {
        "ok": True,
        "empty": not bool(items),
        "mode": m,
        "query": q,
        "text": text,
        "source_tier": "crm_prior",
        "owner_line": "思琪（Lilyann）· 硅谷 CRM",
        "people": people,
        "companies": companies,
        "interactions": interactions,
        "takes": takes,
        "items": items,
        "n_hits": len(items),
    }


def tool_crm_search(
    con,
    identity: Any,
    permission: Any,
    context: Any,
    args: dict[str, Any] | None = None,
) -> ToolResult:
    args = args or {}
    q = str(args.get("query") or args.get("q") or args.get("keyword") or "").strip()
    mode = str(args.get("mode") or "auto").strip()
    limit = int(args.get("limit") or args.get("max_results") or 24)
    metric = str(args.get("metric") or "").strip()
    date_from = str(args.get("date_from") or "").strip() or None
    date_to = str(args.get("date_to") or "").strip() or None
    cross_op = str(args.get("cross_op") or args.get("op") or "").strip()
    entity_kind = str(args.get("entity_kind") or args.get("kind") or "person").strip()
    weekly_team = str(args.get("weekly_team") or args.get("team") or "").strip()
    payload = search_crm(
        con,
        query=q,
        mode=mode,
        limit=limit,
        metric=metric,
        date_from=date_from,
        date_to=date_to,
        cross_op=cross_op,
        entity_kind=entity_kind,
        weekly_team=weekly_team,
    )
    ok = bool(payload.get("ok")) and not payload.get("error")
    refs = []
    if payload.get("mode") == "stats":
        refs.append(f"crm:stats:{payload.get('metric')}:{payload.get('total')}")
    elif payload.get("mode") == "cross":
        refs.append(f"crm:cross:{payload.get('cross_op')}:{payload.get('n_hits')}")
    for it in payload.get("items") or []:
        kind = it.get("kind") or "crm"
        title = str(it.get("title") or "")[:40]
        if title:
            refs.append(f"crm:{kind}:{title}")
    n = int(payload.get("n_hits") or 0)
    claim = ClaimBinding(
        claim=(
            f"CRM {payload.get('metric_label') or payload.get('mode')}={payload.get('total', n)}"
            if payload.get("mode") == "stats"
            else f"CRM hits={n}"
        ),
        evidence_refs=refs[:8],
        status="grounded" if n or payload.get("mode") == "stats" else "unsupported",
        reason="notion_crm_search",
    )
    return ToolResult(
        ok=ok,
        tool_id="crm.search",
        error=str(payload.get("error") or ""),
        payload=payload,
        evidence_refs=refs[:12],
        claim_bindings=[claim],
    )
