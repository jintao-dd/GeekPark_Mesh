"""Preview 后：各部门材料 × 海外 CRM 对照，飞书通知。

正式路径：生成「对照简报」审核卡 → 先发开发同步群 + 测试接收人审核；
点「通过并发送」后再发对照卡（测试期仍是测试接收人 + 群；负责人名单另定）。

对照仍按部门留五层（排除 channel=crm 回声）。飞书审核卡只覆盖「两边都接触过」的人/公司。

测试期接收人：MESH_CRM_DEPT_NOTIFY_OPEN_ID（默认杜锦涛）+ Mesh 硅谷版小报开发同步群。
方向判断走单独模型；对照简报默认 anthropic/claude-fable-5.1（MESH_CRM_DEPT_SYNC_MODEL）。
"""
from __future__ import annotations

import datetime
import json
import logging
import os
import re
from collections import defaultdict
from typing import Any, Callable

_log = logging.getLogger("mesh.crm_dept_notify")

_GENERIC = frozenset({
    "人", "创业者", "创始人", "同事", "朋友", "大佬", "有没有人", "公司", "团队",
    "AI", "ai", "科技", "互联网", "其他", "Other", "N/A", "NA",
})
# 硅谷 BD 的周报材料不参与对照：CRM 人/公司档案就是这个团队提供的。
_SKIP_TEAMS = frozenset({"外部媒体", "内容中心·数据聚合", "其他", "硅谷 BD 团队"})
# 沟通、例会、名单、工作周报。发表稿、外部媒体、活动档案、视频号、播客不参与。
_COMPARE_STYPES = frozenset({"T1", "T3", "T4", "T6", "T8", "T10"})
_DIRECTION_MODEL = "anthropic/claude-opus-5.5"
_SYNC_BRIEF_MODEL = "anthropic/claude-fable-5.1"

_SYNC_BRIEF_SYSTEM = """你在写一张「海外 CRM × 国内部门」本周对照简报。

目的只有一个：同步信息。
让读者看完知道——两边各自已经核实到哪一步、哪里一致、哪里只在单边出现。
不是派工单，不是作战计划，不是催办。

读者看完应能同步认知；要不要跟进、谁去做，由人自己决定，你不要布置。

————————————————
材料
————————————————
【按人材料】= 唯一事实来源。
海外侧：CRM 判断、下一步、未完成项、已定见面等。
国内侧：周报/部门事项里写到的那句。
没有的一侧就写「本期材料未提」，禁止脑补。

不要使用公开网页、融资新闻、履历故事来补关系进展。

状态必须老实：
- 「判断 / 下一步 / open / 还没做完 / 跟进中 / 保持关注」≠ 已完成
- 「目前约定 / 待确认」≠ 已锁定
- 日期、人名、动作只能来自材料

————————————————
价值标准
————————————————
有同步价值才写：至少一侧有具体状态（见面日期、未完成动作、明确判断、部门在盯的事）。
两侧都空、只有头衔背景 → 整段省略。
优先写「两边都能对上号」的人；单边有增量也可以写，但要标明另一侧空白。

————————————————
正文结构（plan，Markdown）
————————————————
**本周对照**
一句话概括：本期值得同步的是哪些线（信息层面，不写「要去完成什么」）。

每人一块：

**人名**
- 海外：压缩成 1–2 句，保留关键日期与未完成标记；不要堆原文
- 国内：周报/部门侧对应的一句；没有则「本期材料未提」
- 对照：一句陈述——一致点、不一致点、或「仅海外有 / 仅国内有」。只描述，不下命令

不要写：国内这周交、交完能推、请思琪补、建议你们、需要去问清、出一页材料。
不要「整体判断」长散文。
不要单独写「信息缺口 / 卡点 / 待核实」区块——缺的一侧在该人「对照」里带过即可。

篇幅：全卡 ≤800 字；每人最多 3 行。

————————————————
输出
————————————————
只输出一个 JSON，不要其它文字、不要代码围栏：
{
  "title": "一句话：本期同步的是什么（信息，不是任务）",
  "plan": "按上面骨架的 Markdown（不要信息缺口区块）"
}
"""


def _direction_call(system: str, user: str, max_tokens: int = 1200, *, retry_thinking: bool = True) -> dict:
    """方向判断单独走指定模型和密钥，不占用全局语义模型。"""
    key = (os.environ.get("MESH_CRM_DEPT_LLM_API_KEY") or "").strip()
    model = (os.environ.get("MESH_CRM_DEPT_LLM_MODEL") or _DIRECTION_MODEL).strip()
    base = (
        os.environ.get("MESH_CRM_DEPT_LLM_BASE_URL")
        or os.environ.get("MESH_LLM_BASE_URL")
        or ""
    ).strip()
    if not key or not base or not model:
        raise RuntimeError("crm dept direction llm is not configured")
    from .llm import parse_json
    from .providers.openai_compat_provider import OpenAICompatProvider

    provider = OpenAICompatProvider()
    provider.key = key
    provider.model = model
    provider.base = base
    provider.force_disable_thinking = True
    detail = provider.complete_detail(system, user, max_tokens=max_tokens, task="semantic")
    text = (detail.get("content") or "").strip() or (detail.get("reasoning") or "").strip()
    if not text and retry_thinking:
        provider.force_disable_thinking = False
        detail = provider.complete_detail(system, user, max_tokens=4000, task="semantic")
        text = (detail.get("content") or "").strip() or (detail.get("reasoning") or "").strip()
    if not text:
        return {}
    try:
        data = parse_json(text)
    except Exception:
        _log.warning("crm dept llm json failed", exc_info=True)
        return {}
    return data if isinstance(data, dict) else {}


_DIRECTION_SYSTEM = """你在判断一条部门材料，这个部门是不是在找、在了解、或建议关注某一类海外公司或人。
只根据原文。
报道、名单、活动里顺带出现行业词，但并不是这个部门在找这类对象，watch=false，conditions=[]。
watch=true 时，conditions 只写原文里出现过的方向或赛道词，2 到 16 个字，不要整句，不要写成具体人名或公司名。
只输出 JSON：{"watch":false,"conditions":[]} 或 {"watch":true,"conditions":["原文里的方向词"]}。"""


_COPY_SYSTEM = """你在给同一个人写两份飞书备忘，一份给国内正在跟进的同事，一份给思琪。两边要能对上同一件事。
只根据材料，不要编造人物、日期、下一步或链接。
表格改成句子，写明日期、当时的下一步、完成了没有。被覆盖的旧判断用一句话说明后来改成了什么。英文备忘译成中文，公司名和人名可以保留原文。
材料里出现的 http 链接必须原样放进 links，一个都不要改。
部门材料是这周的安排。CRM 用材料里的复盘日期，不要说成这周。
给同事的一份：先让他看见思琪的进展。给他自己的安排只留一两句。
给思琪的一份：先让她看见国内这周在做什么。她自己的记录更短，用来对日期和下一步。
没有还没做完的下一步时，handoff 写「两边都接触过，目前没有新的下一步。」
只输出 JSON：
{"title_dept":"","title_crm":"","dept_this_week":"","crm_for_dept":"","dept_for_crm":"","crm_own":"","handoff_dept":"","handoff_crm":"","links":[]}"""


_PLAN_SYSTEM = """你是硅谷 CRM，给国内一个部门写一页策划。这不是进度通报。
国内这周在做的事是题目。材料里对得上的人，是这页方案可以动用的关系。
只根据材料，不要编造见面、日期、判断或链接。
英文收成中文，人名和公司名可以保留。旧判断和表格收成「现在到哪、还差什么」。
不要写成两段对照，也不要写「两边都在跟」。写成：这件事怎么做、用谁、思琪负责引荐什么。
链接原样放进 links。
只输出 JSON：
{"title":"这件事的题目","doing":"国内这周在做的事","contacts":"能用的人，以及现在到哪一步","advice":"建议怎么做","next_dept":"国内下一步","next_crm":"思琪下一步","links":[]}"""


_DOC_POLISH_SYSTEM = """你在把会议纪要里的一句原话收成四个空。卡片上的句子由程序来写，你不要写句子，不要写解释。

只许使用这四行材料：文档标题、说话人、原话、上一句。材料里没有的人、时间、结果，对应的空留空字符串。

act 只能是这三个词里的一个。对不上就留空：
- promise_send：原话是在答应把一样东西发给别人。「行」「没问题」「发给你」只表示答应，不是已经发出，也不是已经收到。
- promise_contact：原话是打算去联系某个人或团队。「去联系」「联系一下」「引荐」只表示打算，不是已经联系上。
- next_event：原话是在说下一场的时间或场合。这是当时说的安排，不是这周新定的。

who 填说话人。材料里写的是 Lilyann，就填思琪。其他人照材料里的名字写，不要换人，不要加人。
to 只有 promise_send 才填，而且必须是上一句或原话里出现的听的人。没有就留空。Lilyann 填思琪。不要把说话人自己填进 to。
what 从原话里照抄那个对象，用原词，不要换成别的东西，不要加「已经」。
when 只有 next_event 才填，而且必须是原话里已经写着的时间，照抄。原话里没有时间就留空。不要用文档标题上的日期充当下一场的时间。

只输出 JSON：{"who":"","to":"","act":"","what":"","when":""}"""


def enabled() -> bool:
    raw = (os.environ.get("MESH_CRM_DEPT_NOTIFY") or "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def copy_llm_enabled() -> bool:
    raw = (os.environ.get("MESH_CRM_DEPT_COPY_LLM") or "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def direction_llm_enabled() -> bool:
    raw = (os.environ.get("MESH_CRM_DEPT_DIRECTION_LLM") or "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def doc_polish_enabled() -> bool:
    raw = (os.environ.get("MESH_CRM_DEPT_DOC_POLISH") or "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def sync_lookback_days() -> int:
    raw = (os.environ.get("MESH_CRM_DEPT_SYNC_DAYS") or "21").strip()
    try:
        n = int(raw)
    except ValueError:
        n = 21
    return max(1, min(90, n))


def notify_open_ids() -> list[str]:
    """测试期默认推送测试 open_id；可用逗号分隔覆盖多人。"""
    raw = (os.environ.get("MESH_CRM_DEPT_NOTIFY_OPEN_ID") or "").strip()
    if raw:
        return [x.strip() for x in raw.split(",") if x.strip()]
    from .presets import PUSH_TEST_OPEN_ID

    return [PUSH_TEST_OPEN_ID]


# 测试期「通过并发送」也推到这个开发同步群；负责人名单定了后再改。
_NOTIFY_GROUP_NAME = "Mesh 硅谷版小报开发同步"


def notify_chat_ids() -> list[str]:
    """测试期外发群。可用 MESH_CRM_DEPT_NOTIFY_CHAT_ID 覆盖（逗号分隔）。"""
    raw = (os.environ.get("MESH_CRM_DEPT_NOTIFY_CHAT_ID") or "").strip()
    if raw:
        return [x.strip() for x in raw.split(",") if x.strip()]
    try:
        from . import db as dbmod

        con = dbmod.connect()
        try:
            row = con.execute(
                """SELECT chat_id FROM feishu_group_msg_log
                   WHERE chat_name=? ORDER BY id DESC LIMIT 1""",
                (_NOTIFY_GROUP_NAME,),
            ).fetchone()
        finally:
            con.close()
        if row:
            cid = str(dict(row).get("chat_id") or "").strip()
            if cid:
                return [cid]
    except Exception as exc:
        _log.warning("notify_chat_ids resolve failed: %s", exc)
    return []


def sync_brief_llm_enabled() -> bool:
    raw = (os.environ.get("MESH_CRM_DEPT_SYNC_LLM") or "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def sync_brief_model() -> str:
    return (os.environ.get("MESH_CRM_DEPT_SYNC_MODEL") or _SYNC_BRIEF_MODEL).strip() or _SYNC_BRIEF_MODEL


def _sources_for_team(compare: dict[str, Any], team: str) -> list[dict[str, Any]]:
    blocks, _, _ = _linked_blocks(compare)
    picked = [block for block in blocks if block[0] == team]
    if not picked:
        return []
    _, people, companies = picked[0]
    sources: list[dict[str, Any]] = []
    for hit in list(people) + list(companies):
        block = _value_block(hit)
        if not block:
            continue
        sources.append(
            {
                "title": block["title"],
                "dept": block["dept"],
                "facts": [
                    {
                        "kind": fact.get("kind"),
                        "day": fact.get("day"),
                        "text": fact.get("text"),
                    }
                    for fact in (block.get("facts") or [])
                ],
                "urls": list(block.get("urls") or []),
            }
        )
    return sources


def _sync_brief_user_prompt(
    *,
    team: str,
    period_label: str,
    slug: str,
    sources: list[dict[str, Any]],
) -> str:
    lines = [
        f"部门：{team}",
        f"期次：{period_label or slug}",
        "",
        "任务：写本周对照简报。只同步信息，不派工、不建议谁去做什么。",
        "纯背景、无状态的人可省略。",
        "",
        "【按人材料】",
    ]
    if not sources:
        lines.append("（本期无可用出处）")
        return "\n".join(lines)
    for src in sources:
        lines.append(f"**{src.get('title') or '未命名'}**")
        dept = str(src.get("dept") or "").strip()
        lines.append(f"- 国内侧：{dept or '本期材料未提'}")
        facts = list(src.get("facts") or [])
        if facts:
            lines.append("- 海外侧：")
            for fact in facts:
                lines.append(
                    f"  · [{fact.get('kind')}] {fact.get('day')}: {fact.get('text')}"
                )
        else:
            lines.append("- 海外侧：本期材料未提")
        urls = list(src.get("urls") or [])
        if urls:
            lines.append("- 链接：")
            for url in urls[:3]:
                lines.append(f"  · {url}")
        lines.append("")
    lines.append("说明：kind=open/next/judgment 表示未完成或判断，勿写成已完成。")
    return "\n".join(lines)


def _call_sync_brief_llm(user: str) -> dict[str, Any]:
    key = (os.environ.get("MESH_LLM_API_KEY") or "").strip()
    base = (os.environ.get("MESH_LLM_BASE_URL") or "").strip()
    model = sync_brief_model()
    if not (key and base and model):
        return {"error": "llm_not_configured"}
    from .llm import parse_json
    from .providers.openai_compat_provider import OpenAICompatProvider

    provider = OpenAICompatProvider()
    provider.key = key
    provider.base = base
    provider.model = model
    provider.force_disable_thinking = True
    detail = provider.complete_detail(_SYNC_BRIEF_SYSTEM, user, max_tokens=4500, task="semantic")
    text = (detail.get("content") or "").strip() or (detail.get("reasoning") or "").strip()
    if not text:
        return {"error": "empty"}
    if "restricted" in text.lower():
        return {"error": "restricted", "raw": text[:200]}
    cleaned = (
        text.replace("\u201c", '\\"')
        .replace("\u201d", '\\"')
        .replace("\u2018", "'")
        .replace("\u2019", "'")
    )
    try:
        data = parse_json(cleaned)
    except Exception:
        try:
            data = parse_json(text)
        except Exception as exc:
            return {"error": f"json:{exc}", "raw": text[:400]}
    return data if isinstance(data, dict) else {"error": "not_dict", "raw": text[:400]}


def _compose_sync_brief_body(title: str, plan: str) -> str:
    plan = "\n".join(
        line
        for line in (plan or "").splitlines()
        if not re.match(r"^\*\*(信息缺口|卡点|待核实|不确定的地方)\*\*", line.strip())
    ).strip()
    title = (title or "").strip()
    if not (title and plan):
        return ""
    return f"{title}\n\n{plan}".strip()


def generate_sync_brief(
    compare: dict[str, Any],
    *,
    team: str,
    slug: str,
    period_label: str = "",
) -> str:
    """生成部门对照简报正文；LLM 失败时回退到规则版 plan 文本。"""
    fallback = render_plan_text(
        compare, team=team, slug=slug, period_label=period_label
    )
    if not sync_brief_llm_enabled():
        return fallback
    sources = _sources_for_team(compare, team)
    if not sources:
        return fallback
    user = _sync_brief_user_prompt(
        team=team,
        period_label=period_label,
        slug=slug,
        sources=sources,
    )
    try:
        out = _call_sync_brief_llm(user)
    except Exception as exc:
        _log.warning("sync brief llm failed team=%s: %s", team, exc)
        return fallback
    body = _compose_sync_brief_body(
        str(out.get("title") or ""),
        str(out.get("plan") or ""),
    )
    if body:
        return body
    _log.warning("sync brief empty team=%s err=%s", team, out.get("error"))
    return fallback


def _name_pieces(raw: str) -> list[str]:
    parts: list[str] = []
    for piece in re.split(r"[,，/、|;；\n]", raw or ""):
        name = piece.strip()
        if len(name) >= 2 and name not in parts and name not in _GENERIC:
            parts.append(name)
    return parts


def _like(term: str) -> str:
    return f"%{(term or '').strip()}%"


def _has_ascii_word(name: str) -> bool:
    return any(ch.isascii() and ch.isalnum() for ch in (name or ""))


def _appears_in_text(text: str, name: str) -> bool:
    """中文允许出现在句子里（具身智能方向）。英文必须是整词，避免 Ada 撞上 adapter。"""
    raw = text or ""
    target = (name or "").strip()
    if len(target) < 2:
        return False
    if not _has_ascii_word(target):
        return target.casefold() in raw.casefold()
    hay = raw.casefold()
    needle = target.casefold()
    start = 0
    while True:
        i = hay.find(needle, start)
        if i < 0:
            return False
        end = i + len(needle)
        before = raw[i - 1] if i else ""
        after = raw[end] if end < len(raw) else ""
        before_bad = bool(before) and before.isascii() and before.isalnum()
        after_bad = bool(after) and after.isascii() and after.isalnum()
        if before_bad or after_bad:
            start = i + 1
            continue
        return True


def _sector_tokens(raw: str) -> list[str]:
    return [p for p in _name_pieces(raw) if p not in _GENERIC]


def _ci(column: str) -> str:
    return f"LOWER(COALESCE({column},'')) LIKE LOWER(?)"


_LEGAL_SUFFIX = frozenset({"inc", "ltd", "llc", "co", "corp", "company", "limited"})
# 活动专名不去对 CRM。CES 这类缩写即使库里有同名公司，也不当沟通对象。
_EVENT_ACRONYMS = frozenset({"ces", "mwc", "ifa", "wwdc", "gtc", "awe", "sxsw", "mwcs"})
_EVENT_HINT = re.compile(
    r"大会|峰会|论坛|展会|博览会|年会|发布会|闭门会|沙龙|活动周|summit|conference|expo|forum",
    re.I,
)
def _is_event_name(name: str) -> bool:
    text = (name or "").strip()
    if not text:
        return False
    if text.casefold() in _EVENT_ACRONYMS:
        return True
    if _EVENT_HINT.search(text):
        return True
    # IF 2027、CES 2026 这类届次。不把「破壳创智2024」这种公司名算成活动。
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9 .&-]{0,24}(?:19|20)\d{2}", text):
        return True
    return False
_CN_SUFFIX = ("股份有限公司", "有限公司", "集团公司", "公司")


def _split_name_pieces(raw: str) -> list[str]:
    return [p.strip() for p in re.split(r"[,，/、|;；（）()\n]", raw or "") if p.strip()]


def _strip_org_suffix(text: str) -> str:
    s = (text or "").strip()
    for suf in _CN_SUFFIX:
        if s.endswith(suf) and len(s) - len(suf) >= 2:
            return s[: -len(suf)].strip()
    return s


def _name_forms(raw: str) -> set[str]:
    """一个字段里的中文名、英文名、颠倒的英文名，都收成可精确对照的写法。

    不把「Bob Fu」拆成 Bob 和 Fu，避免短英文名误撞。
    """
    found: set[str] = set()

    def add(form: str) -> None:
        form = re.sub(r"\s+", " ", (form or "")).strip()
        if len(form) < 2 or form.casefold() in {g.casefold() for g in _GENERIC}:
            return
        found.add(form.casefold())
        stripped = _strip_org_suffix(form)
        if stripped.casefold() != form.casefold():
            found.add(stripped.casefold())

    for piece in _split_name_pieces(raw):
        add(piece)
        for run in re.findall(r"[\u4e00-\u9fff]{2,}", piece):
            add(run)
        tokens = [
            tok
            for tok in re.findall(r"[A-Za-z][A-Za-z.'-]{1,}", piece)
            if tok.casefold() not in _LEGAL_SUFFIX
        ]
        if len(tokens) >= 2:
            add(" ".join(tokens))
            add(" ".join(reversed(tokens)))
            # 三个词以上时，姓和名对调后中间名可能被省掉：Wu Ziyue ↔ Ziyue Zac Wu
            ends = [tokens[0], tokens[-1]]
            add(" ".join(ends))
            add(" ".join(reversed(ends)))
    return found


def _name_exact(row: dict, surface: str, field: str) -> bool:
    target = (surface or "").strip().lower()
    if not target:
        return False
    if field == "aliases":
        return any(
            piece.strip().lower() == target
            for piece in re.split(r"[,，/、|]", str(row.get("aliases") or ""))
            if piece.strip()
        )
    return str(row.get(field) or "").strip().lower() == target


def _person_fact(row: dict) -> str:
    bits = [row.get("sector") or "", row.get("location") or "", row.get("headline") or ""]
    touched = (row.get("last_touched") or "").strip()
    fact = " · ".join(x.strip() for x in bits if str(x).strip())
    if touched:
        fact = (fact + f" · 最近沟通 {touched[:10]}").strip(" ·")
    return fact[:240]


def _company_fact(row: dict) -> str:
    bits = [row.get("sector") or "", row.get("stage") or "", row.get("one_liner") or ""]
    return " · ".join(x.strip() for x in bits if str(x).strip())[:240]


def _parse_entities(raw: Any) -> list[str]:
    if isinstance(raw, list):
        vals = raw
    elif isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            vals = parsed if isinstance(parsed, list) else [raw]
        except (TypeError, ValueError, json.JSONDecodeError):
            vals = [raw]
    else:
        vals = []
    names: list[str] = []
    for piece in vals:
        for name in _name_pieces(str(piece or "")):
            if name not in names:
                names.append(name)
    return names


def _rows(con, sql: str, params: tuple = ()) -> list[dict]:
    try:
        return [dict(r) for r in con.execute(sql, params).fetchall()]
    except Exception:
        _log.warning("crm_dept_notify query failed", exc_info=True)
        return []


def _exact_crm_hits(con, surface: str) -> list[dict]:
    s = (surface or "").strip()
    if len(s) < 2 or s in _GENERIC:
        return []
    found: list[dict] = []
    seen: set[str] = set()
    people = _rows(
        con,
        """SELECT notion_id, display_name, aliases, headline, sector, location,
                  company_names, last_touched
           FROM crm_people
           WHERE """
        + _ci("display_name")
        + " OR "
        + _ci("aliases"),
        (_like(s), _like(s)),
    )
    for person in people:
        if not (_name_exact(person, s, "display_name") or _name_exact(person, s, "aliases")):
            continue
        nid = str(person.get("notion_id") or "")
        key = f"person:{nid or person.get('display_name')}"
        if key in seen:
            continue
        seen.add(key)
        found.append(
            {
                "crm_kind": "person",
                "crm_name": str(person.get("display_name") or "").strip(),
                "notion_id": nid,
                "matched_as": s,
                "sector": str(person.get("sector") or "").strip(),
                "fact": _person_fact(person),
            }
        )
    companies = _rows(
        con,
        """SELECT notion_id, name, aliases, one_liner, sector, stage
           FROM crm_companies
           WHERE """
        + _ci("name")
        + " OR "
        + _ci("aliases"),
        (_like(s), _like(s)),
    )
    for company in companies:
        if not (_name_exact(company, s, "name") or _name_exact(company, s, "aliases")):
            continue
        nid = str(company.get("notion_id") or "")
        key = f"company:{nid or company.get('name')}"
        if key in seen:
            continue
        seen.add(key)
        found.append(
            {
                "crm_kind": "company",
                "crm_name": str(company.get("name") or "").strip(),
                "notion_id": nid,
                "matched_as": s,
                "sector": str(company.get("sector") or "").strip(),
                "fact": _company_fact(company),
            }
        )
    return found


def _hit_from_person(person: dict) -> dict:
    return {
        "crm_kind": "person",
        "crm_name": str(person.get("display_name") or "").strip(),
        "notion_id": str(person.get("notion_id") or ""),
        "sector": str(person.get("sector") or "").strip(),
        "headline": str(person.get("headline") or "").strip(),
        "location": str(person.get("location") or "").strip(),
        "last_touched": str(person.get("last_touched") or "").strip()[:10],
        "fact": _person_fact(person),
    }


def _hit_from_company(company: dict) -> dict:
    return {
        "crm_kind": "company",
        "crm_name": str(company.get("name") or "").strip(),
        "notion_id": str(company.get("notion_id") or ""),
        "sector": str(company.get("sector") or "").strip(),
        "one_liner": str(company.get("one_liner") or "").strip(),
        "fact": _company_fact(company),
    }


def _crm_people_rows(con) -> list[dict]:
    full = """SELECT notion_id, display_name, aliases, headline, sector, location,
                     company_names, last_touched, interaction_count
              FROM crm_people"""
    base = """SELECT notion_id, display_name, aliases, headline, sector, location,
                     company_names, last_touched
              FROM crm_people"""
    try:
        return [dict(r) for r in con.execute(full).fetchall()]
    except Exception:
        return _rows(con, base)


def _contact_name_forms(con) -> set[str]:
    """Takes 和沟通记录里出现过的名字。场景句不收，避免赛道词被当成接触。"""
    forms: set[str] = set()
    for row in _rows(con, "SELECT name, person_names FROM crm_takes"):
        forms |= _name_forms(str(row.get("name") or ""))
        forms |= _name_forms(str(row.get("person_names") or ""))
    for row in _rows(con, "SELECT title, people_names FROM crm_interactions"):
        forms |= _name_forms(str(row.get("people_names") or ""))
        title = str(row.get("title") or "").strip()
        if 2 <= len(title) <= 40:
            forms |= _name_forms(title)
    return forms


def _person_record_touched(person: dict, contact_forms: set[str]) -> bool:
    if str(person.get("last_touched") or "").strip():
        return True
    raw = str(person.get("interaction_count") or "").strip()
    if raw:
        try:
            if float(raw) > 0:
                return True
        except ValueError:
            if raw.lower() not in {"0", "no", "false", "否"}:
                return True
    forms = _name_forms(str(person.get("display_name") or "")) | _name_forms(str(person.get("aliases") or ""))
    return bool(forms & contact_forms)


def _build_crm_index(con) -> dict[str, list[dict]]:
    """写法 -> CRM 档案。同一条档案的中文名和英文名指向同一条。"""
    index: dict[str, list[dict]] = defaultdict(list)
    contact_forms = _contact_name_forms(con)
    touched_companies: set[str] = set()
    for person in _crm_people_rows(con):
        hit = _hit_from_person(person)
        if not hit["crm_name"] and not person.get("aliases"):
            continue
        key = f"person:{hit['notion_id'] or hit['crm_name']}"
        forms = _annotate_name_forms(hit, str(person.get("display_name") or ""), str(person.get("aliases") or ""))
        hit["touched"] = _person_record_touched(person, contact_forms)
        if hit["touched"]:
            touched_companies |= _name_forms(str(person.get("company_names") or ""))
        for form in forms:
            if all(f"person:{item.get('notion_id') or item.get('crm_name')}" != key for item in index[form]):
                index[form].append(hit)
    for company in _rows(
        con,
        """SELECT notion_id, name, aliases, one_liner, sector, stage FROM crm_companies""",
    ):
        hit = _hit_from_company(company)
        if not hit["crm_name"] and not company.get("aliases"):
            continue
        key = f"company:{hit['notion_id'] or hit['crm_name']}"
        forms = _annotate_name_forms(hit, str(company.get("name") or ""), str(company.get("aliases") or ""))
        hit["touched"] = bool(forms & contact_forms) or bool(forms & touched_companies)
        for form in forms:
            if all(f"company:{item.get('notion_id') or item.get('crm_name')}" != key for item in index[form]):
                index[form].append(hit)
    return index


def _annotate_name_forms(hit: dict, display: str, aliases: str) -> set[str]:
    display_forms = _name_forms(display)
    alias_forms = _name_forms(aliases)
    forms = display_forms | alias_forms
    cjk = [form for form in forms if re.search(r"[\u4e00-\u9fff]", form)]
    primary = re.sub(r"\s+", " ", display).strip().casefold()
    short = [
        form
        for form in alias_forms
        if re.fullmatch(r"[a-z][a-z.'-]{0,5}", form)
        and form != primary
        and form not in display_forms
        and cjk
    ]
    hit["cjk_forms"] = cjk
    hit["short_alias_forms"] = short
    return forms


def _index_hits(index: dict[str, list[dict]], surface: str, text: str = "") -> list[dict]:
    found: list[dict] = []
    seen: set[str] = set()
    for form in _name_forms(surface):
        for hit in index.get(form, []):
            if form in set(hit.get("short_alias_forms") or []):
                if not any(cjk in (text or "").casefold() for cjk in hit.get("cjk_forms") or []):
                    continue
            key = f"{hit['crm_kind']}:{hit.get('notion_id') or hit['crm_name']}"
            if key in seen:
                continue
            seen.add(key)
            found.append({**hit, "matched_as": surface})
    return found


def _our_side_names(row: dict) -> list[str]:
    """我方沟通人只用于记录是谁谈的，不拿去对 CRM。"""
    found: list[str] = []

    def add(name: str) -> None:
        name = (name or "").strip()
        if len(name) < 2 or name in found or "沟通" in name:
            return
        # 「与韩乾源的对话」是对方，不是我方
        if name.startswith("与") or name.startswith("和") or "的对话" in name:
            return
        found.append(name)

    label = str(row.get("source_label") or "")
    marked = re.search(r"沟通记录\s*·\s*([^·（(]{2,40})", label)
    if marked:
        for part in re.split(r"[、,，]", marked.group(1)):
            add(part)
    for matched in re.finditer(r"我方[:：]\s*([^\s，,。；;、]{2,20})", str(row.get("text") or "")):
        for part in re.split(r"[、,，]", matched.group(1)):
            add(part)
    return found


def _item_rows(con, issue_id: int) -> list[dict]:
    where = "WHERE issue_id=? AND COALESCE(blocked,0)=0 AND merged_into IS NULL"
    params = (int(issue_id),)
    try:
        return [
            dict(r)
            for r in con.execute(
                f"SELECT id, owner_team, entities, text, channel, source_label, stype FROM items {where}",
                params,
            ).fetchall()
        ]
    except Exception:
        return [
            dict(r)
            for r in con.execute(
                f"SELECT id, owner_team, entities, text, channel, source_label FROM items {where}",
                params,
            ).fetchall()
        ]


def _in_compare_scope(row: dict) -> bool:
    stype = str(row.get("stype") or "").strip().upper()
    if not stype:
        return True
    return stype in _COMPARE_STYPES


def _sector_labels(con) -> list[str]:
    labels: list[str] = []
    seen: set[str] = set()
    # 赛道只来自人/公司档案。Take 的 scenario 是判断场景，不是赛道词表。
    for table, col in (("crm_companies", "sector"), ("crm_people", "sector")):
        for row in _rows(con, f"SELECT DISTINCT {col} AS s FROM {table}"):
            for piece in _name_pieces(str(row.get("s") or "")):
                key = piece.casefold()
                if key in seen or piece in _GENERIC or len(piece) < 2:
                    continue
                seen.add(key)
                labels.append(piece)
    labels.sort(key=len, reverse=True)
    return labels


def default_classify_watch(text: str) -> dict[str, Any]:
    """方向是否值得拿去对海外库。失败时由调用方退回原文赛道词。"""
    body = (text or "").strip()
    if not body or not direction_llm_enabled():
        return {"watch": False, "conditions": [], "llm": "off"}
    try:
        data = _direction_call(_DIRECTION_SYSTEM, body[:900])
    except Exception:
        _log.warning("crm_dept_notify direction classify failed", exc_info=True)
        return {"watch": False, "conditions": [], "llm": "failed"}
    if not isinstance(data, dict):
        return {"watch": False, "conditions": [], "llm": "failed"}
    conds = []
    for piece in data.get("conditions") or []:
        term = str(piece or "").strip()
        if len(term) < 2 or term in _GENERIC:
            continue
        if term.casefold() not in body.casefold():
            continue
        if term not in conds:
            conds.append(term)
    return {"watch": bool(data.get("watch")) and bool(conds), "conditions": conds[:6], "llm": "ok"}


def _auto_sector_label(label: str) -> bool:
    """两个字的赛道词太容易出现在普通句子里，不自动触发。具身智能这类四字词可以。"""
    cjk = re.findall(r"[\u4e00-\u9fff]", label or "")
    if len(cjk) >= 4:
        return True
    return bool(re.search(r"[A-Za-z]{3,}", label or ""))


def _direction_terms(text: str, labels: list[str], classify: Callable[[str], dict] | None) -> list[str]:
    """较长的赛道标签出现在正文里就直接对照。没有这种标签时，才问模型是不是在找某一类对象。"""
    catalog = {lab.casefold(): lab for lab in labels}
    out: list[str] = []
    for lab in labels:
        if _auto_sector_label(lab) and _appears_in_text(text, lab) and lab not in out:
            out.append(lab)
    if out:
        return out
    judged = (classify or default_classify_watch)(text)
    status = str((judged or {}).get("llm") or "")
    if status in ("off", "failed") or not judged or not judged.get("watch"):
        return []
    for raw in judged.get("conditions") or []:
        term = str(raw or "").strip()
        if term.casefold() not in (text or "").casefold():
            continue
        canon = catalog.get(term.casefold())
        if canon and canon not in out:
            out.append(canon)
    return out


def _subjects_for_sector(con, sector: str, *, skip: set[str]) -> list[dict]:
    term = (sector or "").strip()
    if len(term) < 2:
        return []
    out: list[dict] = []
    for company in _rows(
        con,
        """SELECT notion_id, name, aliases, one_liner, sector, stage
           FROM crm_companies WHERE """
        + _ci("sector"),
        (_like(term),),
    ):
        if term.casefold() not in {p.casefold() for p in _sector_tokens(str(company.get("sector") or ""))}:
            continue
        key = f"company:{company.get('notion_id') or company.get('name')}"
        if key in skip:
            continue
        skip.add(key)
        out.append(
            {
                "crm_kind": "company",
                "crm_name": str(company.get("name") or "").strip(),
                "notion_id": str(company.get("notion_id") or ""),
                "sector": term,
                "fact": _company_fact(company),
            }
        )
        if sum(1 for x in out if x["crm_kind"] == "company") >= 3:
            break
    people_n = 0
    for person in _rows(
        con,
        """SELECT notion_id, display_name, headline, sector, location, company_names, last_touched
           FROM crm_people WHERE """
        + _ci("sector"),
        (_like(term),),
    ):
        if term.casefold() not in {p.casefold() for p in _sector_tokens(str(person.get("sector") or ""))}:
            continue
        key = f"person:{person.get('notion_id') or person.get('display_name')}"
        if key in skip:
            continue
        skip.add(key)
        out.append(
            {
                "crm_kind": "person",
                "crm_name": str(person.get("display_name") or "").strip(),
                "notion_id": str(person.get("notion_id") or ""),
                "sector": term,
                "fact": _person_fact(person),
            }
        )
        people_n += 1
        if people_n >= 2:
            break
    return out


def _plain_progress(text: str, limit: int = 420) -> str:
    lines: list[str] = []
    for line in (text or "").splitlines():
        line = re.sub(r"^#+\s*", "", line).strip()
        if not line or line == "---":
            continue
        lines.append(line)
    body = "\n".join(lines).strip()
    if len(body) > limit:
        body = body[: limit - 1].rstrip() + "…"
    return body


def _take_candidates(con, hit: dict) -> list[dict]:
    name = str(hit.get("crm_name") or "").strip()
    if len(name) < 2:
        return []
    if hit.get("crm_kind") == "person":
        where = _ci("person_names") + " OR " + _ci("name")
        params = (_like(name), _like(name))
    else:
        where = _ci("name") + " OR " + _ci("scenario") + " OR " + _ci("verdict")
        params = (_like(name), _like(name), _like(name))
    order = " ORDER BY COALESCE(last_reviewed, '') DESC LIMIT 20"
    full = (
        "SELECT notion_id, name, person_names, verdict, scenario, last_reviewed, is_prospect, owner "
        "FROM crm_takes WHERE " + where + order
    )
    base = (
        "SELECT notion_id, name, person_names, verdict, scenario, last_reviewed, is_prospect "
        "FROM crm_takes WHERE " + where + order
    )
    try:
        return [dict(r) for r in con.execute(full, params).fetchall()]
    except Exception:
        return _rows(con, base, params)


def _take_record(con, take: dict) -> dict:
    body = ""
    nid = str(take.get("notion_id") or "").strip()
    if nid:
        try:
            from .notion_crm import page_timeline_text

            body = _plain_progress(page_timeline_text(con, nid, max_chars=12000), 8000)
        except Exception:
            body = ""
    prospect = str(take.get("is_prospect") or "").strip()
    return {
        "owner": str(take.get("owner") or "").strip(),
        "verdict": str(take.get("verdict") or "").strip(),
        "scenario": str(take.get("scenario") or "").strip(),
        "reviewed": str(take.get("last_reviewed") or "")[:10],
        "body": body,
        "prospect": prospect.lower() not in ("", "0", "false", "no", "否"),
    }


def _take_progress(con, hit: dict) -> dict:
    """这个人在 CRM 里对得上的全部 Takes：判断、场景和正文。"""
    name = str(hit.get("crm_name") or "").strip()
    if len(name) < 2:
        return {}
    records: list[dict] = []
    for take in _take_candidates(con, hit):
        pieces: list[str] = []
        for key in ("name", "person_names", "scenario"):
            pieces.extend(_name_pieces(str(take.get(key) or "")))
        if name.casefold() not in {p.casefold() for p in pieces}:
            continue
        records.append(_take_record(con, take))
    if not records:
        return {}
    return {**records[0], "records": records}


def _overseas_text(progress: dict) -> str:
    if not progress:
        return ""
    bits = [str(progress.get("verdict") or "").strip(), str(progress.get("scenario") or "").strip()]
    line = "；".join(x for x in bits if x)
    if progress.get("prospect"):
        line = (line + " · 潜在对象").strip(" ·")
    reviewed = str(progress.get("reviewed") or "")[:10]
    if reviewed:
        line = (line + f" · 复盘 {reviewed}").strip(" ·")
    return line[:240]


def _matter_excerpt(text: str, name: str, limit: int = 320) -> str:
    """从部门材料里抽出在谈这个人的那几句，而不是整篇周报。"""
    raw = (text or "").strip()
    target = (name or "").strip()
    if len(raw) < 2 or len(target) < 2:
        return ""
    sentences: list[str] = []
    for chunk in re.split(r"[\n]+", raw):
        chunk = chunk.strip()
        if not chunk:
            continue
        sentences.extend(part.strip() for part in re.split(r"(?<=[。！？])", chunk) if part.strip())
    picked = [s for s in sentences if target.casefold() in s.casefold()]
    narrowed: list[str] = []
    for sentence in picked:
        if len(sentence) <= 120:
            narrowed.append(sentence)
            continue
        parts = [p.strip() for p in re.split(r"[，,；;]", sentence) if p.strip()]
        hit = [p for p in parts if target.casefold() in p.casefold()]
        narrowed.append("，".join(hit) if hit and len(hit) < len(parts) else sentence)
    picked = narrowed
    if not picked:
        idx = raw.casefold().find(target.casefold())
        if idx < 0:
            return ""
        picked = [raw[max(0, idx - 40): idx + len(target) + 160].strip()]
    body = "\n".join(picked)
    body = re.sub(r"[ \t]+", " ", body).strip()
    if len(body) > limit:
        body = body[: limit - 1].rstrip() + "…"
    return body


def _remember_matter(prev: dict, text: str, name: str) -> None:
    extra = _matter_excerpt(text, name)
    if not extra:
        return
    matters = prev.setdefault("_matters", [])
    if extra in matters:
        return
    matters.append(extra)
    prev["dept_matter"] = "\n".join(matters)[:700]


def _recent_takes(con, since_day: str) -> list[dict]:
    return _rows(
        con,
        """SELECT name, person_names, verdict, scenario, last_reviewed, is_prospect, last_edited_time
           FROM crm_takes
           WHERE substr(COALESCE(last_reviewed, ''),1,10) >= ?
           ORDER BY last_reviewed DESC
           LIMIT 40""",
        (since_day,),
    )


def _sync_for_team(
    takes: list[dict],
    text: str,
    sectors: list[str],
    *,
    already_mentioned: set[str] | None = None,
) -> list[dict]:
    """近期海外更新里，国内没点名、但在谈同一赛道的，才建议同步。

    已经精确提到的人，判断写在「已提到」上，这里不再重复一条。
    """
    mentioned = {x.casefold() for x in (already_mentioned or set())}
    sector_keys = {s.casefold() for s in sectors if s}
    out: list[dict] = []
    seen: set[str] = set()
    for take in takes:
        person = str(take.get("person_names") or take.get("name") or "").strip()
        scenario = str(take.get("scenario") or "").strip()
        person_bits = _name_pieces(person)
        if any(p.casefold() in mentioned for p in person_bits):
            continue
        person_hit = any(_appears_in_text(text, p) for p in person_bits)
        sector_hit = any(
            tok.casefold() in sector_keys for tok in _sector_tokens(scenario)
        )
        if person_hit or not sector_hit:
            # 人被材料点名：归到「已提到 / 海外还没有」，不在同步里再报一次
            continue
        key = f"{person}|{scenario}|{take.get('verdict')}"
        if key in seen:
            continue
        seen.add(key)
        why = f"国内在谈同类：{scenario or '赛道'}"
        fact_bits = [str(take.get("verdict") or "").strip(), scenario]
        out.append(
            {
                "crm_name": person or scenario or "海外更新",
                "scenario": scenario,
                "why": why,
                "fact": " · ".join(x for x in fact_bits if x)[:200],
                "reviewed": str(take.get("last_reviewed") or take.get("last_edited_time") or "")[:10],
            }
        )
        if len(out) >= 5:
            break
    return out


def compare_issue_items(
    con,
    issue_id: int,
    *,
    classify_watch: Callable[[str], dict] | None = None,
    now: datetime.datetime | None = None,
) -> dict[str, Any]:
    """按部门汇总五层对照。channel=crm 的进刊材料不参与，避免自己撞自己。"""
    rows = _item_rows(con, int(issue_id))
    labels = _sector_labels(con)
    crm_index = _build_crm_index(con)
    today = now or datetime.datetime.now()
    since_day = (today - datetime.timedelta(days=sync_lookback_days())).strftime("%Y-%m-%d")
    recent = _recent_takes(con, since_day)

    buckets: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "mentioned": [],
            "directions": [],
            "missing": [],
            "sync": [],
            "_text": [],
            "_sectors": [],
            "_seen": set(),
        }
    )
    for row in rows:
        team = str(row.get("owner_team") or "").strip() or "未归属"
        if team in _SKIP_TEAMS:
            continue
        if str(row.get("channel") or "").strip().lower() == "crm":
            continue
        if not _in_compare_scope(row):
            continue
        text = str(row.get("text") or "")
        quote = text[:160]
        ours = _our_side_names(row)
        our_forms = set()
        for person in ours:
            our_forms |= _name_forms(person)
        names = [
            name
            for name in _parse_entities(row.get("entities"))
            if _appears_in_text(text, name)
            and not _is_event_name(name)
            and not (_name_forms(name) & our_forms)
        ]
        bucket = buckets[team]
        bucket["_text"].append(text)
        mentioned_names: set[str] = set()
        for name in names:
            hits = _index_hits(crm_index, name, text)
            if not hits:
                if len(name) >= 2 and name not in _GENERIC:
                    bucket["missing"].append(
                        {"name": name, "item_id": row.get("id"), "quote": quote}
                    )
                continue
            mentioned_names.add(name.casefold())
            for hit in hits:
                key = f"{hit['crm_kind']}:{hit.get('notion_id') or hit['crm_name']}"
                if key in bucket["_seen"]:
                    for prev in bucket["mentioned"]:
                        if f"{prev['crm_kind']}:{prev.get('notion_id') or prev['crm_name']}" != key:
                            continue
                        for person in ours:
                            if person not in prev["our_side"]:
                                prev["our_side"].append(person)
                        _remember_matter(prev, text, str(hit.get("crm_name") or name))
                    continue
                bucket["_seen"].add(key)
                progress = _take_progress(con, hit)
                note = _overseas_text(progress)
                matter = _matter_excerpt(text, str(hit.get("crm_name") or name))
                link_name = str(hit.get("crm_name") or name)
                urls = _find_urls("\n".join([
                    matter,
                    note,
                    str(progress.get("body") or ""),
                    str(progress.get("verdict") or ""),
                ]))
                for url in _interaction_links(con, link_name):
                    if url not in urls:
                        urls.append(url)
                bucket["mentioned"].append(
                    {
                        **hit,
                        "item_id": row.get("id"),
                        "quote": quote,
                        "source_label": row.get("source_label") or "",
                        "overseas": note,
                        "progress": progress,
                        "dept_matter": matter,
                        "links": urls,
                        "_matters": [matter] if matter else [],
                        "touched": bool(hit.get("touched")) or bool(note),
                        "our_side": list(ours),
                        "layer": "mentioned",
                    }
                )
        terms = _direction_terms(text, labels, classify_watch)
        for term in terms:
            subjects = _subjects_for_sector(con, term, skip=bucket["_seen"])
            if not subjects:
                continue
            bucket["_sectors"].append(term)
            bucket["directions"].append(
                {
                    "sector": term,
                    "item_id": row.get("id"),
                    "quote": quote,
                    "subjects": subjects[:5],
                    "layer": "direction",
                }
            )

    teams_out: dict[str, Any] = {}
    totals = {"mentioned": 0, "directions": 0, "missing": 0, "sync": 0}
    for team, bucket in sorted(buckets.items(), key=lambda kv: kv[0]):
        # 缺口只留「一个名字完全没对上」的；已命中的名字去掉
        hit_names = {str(h.get("matched_as") or "").casefold() for h in bucket["mentioned"]}
        hit_crm = {str(h.get("crm_name") or "").casefold() for h in bucket["mentioned"]}
        sector_names = {s.casefold() for s in labels}
        gap_names = [str(g.get("name") or "") for g in bucket["missing"]]
        missing_uniq: dict[str, dict] = {}
        for gap in bucket["missing"]:
            key = str(gap.get("name") or "").casefold()
            if not key or key in hit_names or key in hit_crm or key in sector_names or key in missing_uniq:
                continue
            if any(key != other.casefold() and key in other.casefold() for other in gap_names):
                continue
            if any(key in crm or crm in key for crm in hit_crm if crm):
                continue
            missing_uniq[key] = gap
        text_all = "\n".join(bucket["_text"])
        sync = _sync_for_team(
            recent,
            text_all,
            bucket["_sectors"],
            already_mentioned=hit_names | hit_crm,
        )
        _link_company_to_one_person(con, bucket["mentioned"])
        mentioned = bucket["mentioned"][:30]
        directions = bucket["directions"][:8]
        missing = list(missing_uniq.values())[:20]
        if not (mentioned or directions or missing or sync):
            continue
        totals["mentioned"] += len(mentioned)
        totals["directions"] += len(directions)
        totals["missing"] += len(missing)
        totals["sync"] += len(sync)
        teams_out[team] = {
            "hit_count": len(mentioned),
            "hits": mentioned,
            "mentioned": mentioned,
            "directions": directions,
            "missing": missing,
            "sync": sync,
        }
    signal = totals["mentioned"] + totals["directions"] + totals["missing"] + totals["sync"]
    return {
        "teams": teams_out,
        "team_count": len(teams_out),
        "hit_count": totals["mentioned"],
        "signal_count": signal,
        "counts": totals,
    }


def _clip_lines(lines: list[str], limit: int = 3200) -> str:
    text = "\n".join(lines).strip()
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _for_push(hit: dict) -> bool:
    """飞书只收两边都接触过的。旧数据没标 touched 时仍保留，避免漏掉手工样例。"""
    if "touched" not in hit:
        return True
    return bool(hit.get("touched"))


def _who_talked(hit: dict) -> str:
    names = [str(p).strip() for p in (hit.get("our_side") or []) if str(p).strip()]
    return "、".join(names)


def _first_piece(text: str, limit: int = 32) -> str:
    raw = re.sub(r"\s+", " ", (text or "")).strip()
    if not raw:
        return ""
    raw = re.split(r"[。！？\n]", raw, maxsplit=1)[0]
    raw = re.split(r"[；;（(]", raw, maxsplit=1)[0]
    raw = re.split(r"[，,]", raw, maxsplit=1)[0].strip(" ·")
    if len(raw) > limit:
        raw = raw[: limit - 1].rstrip() + "…"
    return raw


def _sector_short(sector: str) -> str:
    first = re.split(r"[/、|]", (sector or "").strip())[0].strip()
    if len(first) < 2 or len(first) > 12 or first in {"其他", "Other", "N/A", "NA"}:
        return ""
    return first


def _short_role(headline: str) -> str:
    h = re.sub(r"\s+", " ", (headline or "")).strip()
    if not h:
        return ""
    found = re.search(r"(?:@| at )\s*([^|;；]{2,24})", h, re.I)
    if found:
        return found.group(1).strip()
    head = re.split(r"[|;；]", h, maxsplit=1)[0].strip()
    if len(head) > 18 or head.casefold() in {"founder", "ceo", "co-founder", "cto"}:
        return ""
    return head


def _short_day(iso: str) -> str:
    found = re.search(r"(\d{4})-(\d{2})-(\d{2})", iso or "")
    if not found:
        return ""
    year, month, day = int(found.group(1)), int(found.group(2)), int(found.group(3))
    if year == datetime.date.today().year:
        return f"{month}月{day}日"
    return f"{year}年{month}月"


def _team_label(name: str) -> str:
    label = (name or "").strip()
    if label.endswith("团队") and len(label) > 2:
        return label[:-2].strip()
    return label


def _our_line(hit: dict) -> str:
    bits: list[str] = []
    who = _who_talked(hit)
    if who:
        bits.append(who + "谈过")
    if hit.get("crm_kind") == "person":
        sector = _sector_short(str(hit.get("sector") or ""))
        role = _short_role(str(hit.get("headline") or ""))
        if sector:
            bits.append(sector)
        if role and role not in " ".join(bits):
            bits.append(role)
    else:
        blurb = _first_piece(str(hit.get("one_liner") or ""), 18)
        sector = _sector_short(str(hit.get("sector") or ""))
        if blurb and not blurb.endswith("…"):
            bits.append(blurb)
        elif sector:
            bits.append(sector)
    if len(bits) > 3:
        bits = bits[:3]
    return " · ".join(bits)


def _crm_line(hit: dict) -> str:
    raw = str(hit.get("overseas") or "")
    reviewed = ""
    found = re.search(r"复盘\s*(\d{4}-\d{2}-\d{2})", raw)
    if found:
        reviewed = found.group(1)
        raw = raw[: found.start()]
    raw = raw.replace("潜在对象", "")
    day = _short_day(str(hit.get("last_touched") or "")) or _short_day(reviewed)
    if not day:
        in_fact = re.search(r"最近沟通\s*(\d{4}-\d{2}-\d{2})", str(hit.get("fact") or ""))
        if in_fact:
            day = _short_day(in_fact.group(1))
    note = _first_piece(raw, 36)
    bits = [b for b in (day, note) if b]
    if not bits:
        return ""
    return "CRM " + " · ".join(bits)


def _crm_who(progress: dict) -> str:
    owner = str((progress or {}).get("owner") or "").strip()
    if owner and "思琪" not in owner and "lilyann" not in owner.casefold():
        return owner
    return "思琪"


def _progress_detail(hit: dict) -> list[str]:
    progress = hit.get("progress") if isinstance(hit.get("progress"), dict) else None
    if progress:
        lines: list[str] = []
        for key in ("verdict", "scenario", "body"):
            val = str(progress.get(key) or "").strip()
            if val and val not in lines:
                lines.append(val)
        return lines
    overseas = str(hit.get("overseas") or "").strip()
    return [overseas] if overseas else []


def _in_brief(hit: dict) -> bool:
    """飞书只留两边都写了内容的：部门在谈什么，CRM 里进展到哪。"""
    if not _for_push(hit):
        return False
    if "dept_matter" not in hit and "progress" not in hit:
        return True
    matter = str(hit.get("dept_matter") or hit.get("quote") or "").strip()
    return bool(matter) and bool(_progress_detail(hit))


def _find_urls(text: str) -> list[str]:
    found: list[str] = []
    for raw in re.findall(r"https?://[^\s<>\]\)\"']+", text or ""):
        url = raw.rstrip(".,;，。、）)")
        if url and url not in found:
            found.append(url)
    return found


def _interaction_links(con, name: str) -> list[str]:
    target = (name or "").strip()
    if len(target) < 2:
        return []
    rows = _rows(
        con,
        "SELECT title, people_names, output_link FROM crm_interactions WHERE "
        + _ci("people_names")
        + " OR "
        + _ci("title")
        + " OR "
        + _ci("output_link"),
        (_like(target), _like(target), _like(target)),
    )
    urls: list[str] = []
    for row in rows:
        blob = " ".join(str(row.get(key) or "") for key in ("title", "people_names", "output_link"))
        if target.casefold() not in blob.casefold():
            continue
        for url in _find_urls(blob):
            if url not in urls:
                urls.append(url)
    return urls


def _link_company_to_one_person(con, mentioned: list[dict]) -> None:
    """部门只点了公司名，思琪对接的是该公司里恰好一位有进展的人，就把两边连上。"""
    known = {
        str(h.get("crm_name") or "").casefold()
        for h in mentioned
        if h.get("crm_kind") == "person"
    }
    for hit in mentioned:
        if hit.get("crm_kind") == "person" or _progress_detail(hit):
            continue
        company = str(hit.get("crm_name") or "").strip()
        if len(company) < 2:
            continue
        forms = _name_forms(company)
        rows = _rows(
            con,
            """SELECT display_name, company_names, last_touched FROM crm_people
               WHERE """
            + _ci("company_names")
            + " ORDER BY COALESCE(last_touched,'') DESC LIMIT 12",
            (_like(company),),
        )
        found: list[tuple[str, dict]] = []
        for row in rows:
            if not (forms & _name_forms(str(row.get("company_names") or ""))):
                continue
            person = str(row.get("display_name") or "").strip()
            if not person or person.casefold() in known:
                continue
            progress = _take_progress(con, {"crm_kind": "person", "crm_name": person})
            if not progress:
                continue
            found.append((person, progress))
            if len(found) > 1:
                break
        if len(found) != 1:
            continue
        person, progress = found[0]
        hit["related_person"] = person
        hit["progress"] = progress
        hit["overseas"] = _overseas_text(progress)
        hit["touched"] = True


def _record_lines(body: str) -> list[str]:
    """Take 正文全部留下。表格改成一行一条，方便读。"""
    out: list[str] = []
    for raw in (body or "").splitlines():
        line = raw.strip()
        if not line or line == "---" or line.lower() == "跟进记录 log":
            continue
        if set(line) <= set("-|: "):
            continue
        if line.startswith("|"):
            cells = [c.strip() for c in line.strip("|").split("|")]
            cells = [c for c in cells if c and not re.fullmatch(r"[-: ]+", c)]
            if not cells or any(
                c in {"日期", "当时的 next step", "上一条完成了吗", "新的 next step / 状态"}
                for c in cells
            ):
                continue
            line = " · ".join(cells)
        if line and line not in out:
            out.append(line)
    return out


def _hit_urls(hit: dict) -> list[str]:
    urls = [str(u).strip() for u in (hit.get("links") or []) if str(u).strip()]
    progress = hit.get("progress") if isinstance(hit.get("progress"), dict) else {}
    blob = "\n".join([
        str(hit.get("dept_matter") or ""),
        str((progress or {}).get("verdict") or ""),
        str((progress or {}).get("scenario") or ""),
        str((progress or {}).get("body") or ""),
    ])
    for url in _find_urls(blob):
        if url not in urls:
            urls.append(url)
    return urls


def _fallback_copy(hit: dict, team: str) -> dict[str, Any]:
    name = str(hit.get("crm_name") or "").strip()
    team_label = (team or "").strip() or _team_label(team) or "部门"
    named = _who_talked(hit)
    who = named or team_label
    matter = str(hit.get("dept_matter") or hit.get("quote") or "").strip() or f"材料里提到了{name}"
    progress = hit.get("progress") if isinstance(hit.get("progress"), dict) else {}
    reviewed = _short_day(str((progress or {}).get("reviewed") or ""))
    crm_who = _crm_who(progress or {})
    related = str(hit.get("related_person") or "").strip()
    if related:
        matter = f"在谈{name}，思琪对接的是其中的{related}。{matter}"
    crm_bits: list[str] = []
    for key in ("verdict", "scenario"):
        val = str((progress or {}).get(key) or "").strip()
        if val and val not in crm_bits:
            crm_bits.append(val)
    for line in _record_lines(str((progress or {}).get("body") or "")):
        if line not in crm_bits:
            crm_bits.append(line)
    crm_text = "\n".join(crm_bits).strip()
    blob = matter + "\n" + crm_text
    has_next = bool(re.search(r"下一步|Next step|尚未|待完成", blob, re.I))
    if has_next:
        handoff_dept = (
            f"你这周的安排，和{crm_who}还没做完的下一步，见面时可以对一下。"
            if named
            else f"{team_label}这周的安排，和{crm_who}还没做完的下一步，见面时可以对一下。"
        )
        handoff_crm = f"{who}这周也在推进，可以和他们对一下你还没做完的下一步。"
    else:
        handoff_dept = "两边都接触过，目前没有新的下一步。"
        handoff_crm = "两边都接触过，目前没有新的下一步。"
    title_who = "你" if named else team_label
    return {
        "title_dept": f"{title_who}这周在跟{name}，{crm_who}也有进展",
        "title_crm": f"{who}这周也在跟{name}",
        "audience": named or team_label,
        "dept_head": "你这周" if named else f"{team_label}这周",
        "dept_this_week": matter,
        "crm_for_dept": crm_text,
        "dept_for_crm": matter,
        "crm_own": crm_text,
        "handoff_dept": handoff_dept,
        "handoff_crm": handoff_crm,
        "links": _hit_urls(hit),
        "reviewed_label": reviewed,
        "crm_who": crm_who,
        "who": who,
    }


def _copy_for(hit: dict, team: str) -> dict[str, Any]:
    cached = hit.get("_copy")
    if isinstance(cached, dict):
        return cached
    base = _fallback_copy(hit, team)
    if not copy_llm_enabled():
        hit["_copy"] = base
        return base
    progress = hit.get("progress") if isinstance(hit.get("progress"), dict) else {}
    user = "\n".join([
        f"团队：{_team_label(team)}",
        f"对象：{hit.get('crm_name') or ''}",
        f"我方同事：{_who_talked(hit) or '未写明'}",
        f"部门材料：{hit.get('dept_matter') or hit.get('quote') or ''}",
        f"若部门谈的是公司，思琪对接的人：{hit.get('related_person') or '无'}",
        f"CRM 负责人：{(progress or {}).get('owner') or '思琪'}",
        f"复盘日期：{(progress or {}).get('reviewed') or ''}",
        f"判断：{(progress or {}).get('verdict') or ''}",
        f"场景：{(progress or {}).get('scenario') or ''}",
        "正文：",
        str((progress or {}).get("body") or ""),
        "链接：",
        "\n".join(base.get("links") or []),
    ])[:6000]
    try:
        data = _direction_call(_COPY_SYSTEM, user, max_tokens=1800)
    except Exception:
        _log.warning("crm dept copy llm failed", exc_info=True)
        data = {}
    merged = dict(base)
    if isinstance(data, dict):
        for key in (
            "title_dept", "title_crm", "dept_this_week", "crm_for_dept",
            "dept_for_crm", "crm_own", "handoff_dept", "handoff_crm",
        ):
            val = str(data.get(key) or "").strip()
            if val:
                merged[key] = val
        model_urls = [str(u).strip() for u in (data.get("links") or []) if str(u).strip()]
        model_urls.extend(_find_urls(json.dumps(data, ensure_ascii=False)))
        links = list(base.get("links") or [])
        for url in model_urls:
            if url not in links:
                links.append(url)
        merged["links"] = links
    hit["_copy"] = merged
    return merged


def _colleague_note(hit: dict, team: str) -> list[str]:
    """同事收到的是一件事，不是两边各干了什么的对照表。"""
    name = str(hit.get("crm_name") or "").strip()
    related = str(hit.get("related_person") or "").strip()
    subject = related or name
    title = f"{name} · {related}" if related and related != name else name
    matter = str(hit.get("dept_matter") or hit.get("quote") or "").strip()
    progress = hit.get("progress") if isinstance(hit.get("progress"), dict) else {}
    verdict = str((progress or {}).get("verdict") or "").strip()
    reviewed = _short_day(str((progress or {}).get("reviewed") or ""))
    team_name = (team or "").strip() or "部门"
    when = f"思琪{reviewed}" if reviewed else "思琪"
    if matter:
        ours = f"{team_name}这周在看{name}：{matter}"
    else:
        ours = f"{team_name}这周提到了{name}"
    if not ours.endswith("。"):
        ours += "。"
    if related and related != name:
        theirs = f"{when}已经在对接{related}"
    else:
        theirs = f"{when}也在对接{subject}"
    if verdict:
        theirs += "：" + (verdict if verdict.endswith("。") else verdict + "。")
    else:
        theirs += "。"
    if re.search(r"采访", verdict):
        close = "要约采访，直接找思琪。"
    elif re.search(r"下一步|尚未|待完成|不合适|等", verdict):
        close = "还没往下走的，找思琪对一下。"
    else:
        close = "要对一下，找思琪。"
    lines = [title, "", ours + theirs + close]
    urls = _hit_urls(hit)
    if urls:
        lines.extend(["", *urls])
    return lines


def _brief_lines(hit: dict, team: str = "", side: str = "both") -> list[str]:
    name = str(hit.get("crm_name") or "").strip()
    if not name:
        return []
    if "dept_matter" not in hit and "progress" not in hit:
        return [name]
    copy = _copy_for(hit, team)
    reviewed = str(copy.get("reviewed_label") or "")
    crm_who = str(copy.get("crm_who") or "思琪")
    crm_head = f"{crm_who} {reviewed}".strip()
    who = str(copy.get("who") or _team_label(team) or "部门")
    own_head = f"你 {reviewed} 的记录".strip() if reviewed else "你的记录"
    audience = str(copy.get("audience") or who)
    give = ("给 " if re.match(r"[A-Za-z]", audience) else "给") + audience
    colleague = [
        name,
        str(copy.get("title_dept") or ""),
        "",
        str(copy.get("dept_head") or "你这周"),
        str(copy.get("dept_this_week") or ""),
        "",
        crm_head,
        str(copy.get("crm_for_dept") or ""),
    ]
    links = [str(u) for u in (copy.get("links") or []) if str(u).strip()]
    if links:
        colleague.extend(["", "链接", *links])
    colleague.extend(["", "可以接上", str(copy.get("handoff_dept") or "")])
    if side == "colleague":
        return _colleague_note(hit, team)
    lines = [
        name,
        str(copy.get("title_dept") or ""),
        "",
        give,
        str(copy.get("dept_head") or "你这周"),
        str(copy.get("dept_this_week") or ""),
        "",
        crm_head,
        str(copy.get("crm_for_dept") or ""),
    ]
    if links:
        lines.extend(["", "链接", *links])
    lines.extend([
        "",
        "可以接上",
        str(copy.get("handoff_dept") or ""),
        "",
        "给思琪",
        str(copy.get("title_crm") or ""),
        "",
        f"{who}这周",
        str(copy.get("dept_for_crm") or ""),
        "",
        own_head,
        str(copy.get("crm_own") or ""),
    ])
    if links:
        lines.extend(["", "链接", *links])
    lines.extend(["", "可以接上", str(copy.get("handoff_crm") or "")])
    return [line for line in lines if line is not None]


def _linked_mentioned(block: dict) -> list[dict]:
    return [h for h in (block.get("mentioned") or []) if _for_push(h)]


def _linked_blocks(compare: dict[str, Any]) -> tuple[list[tuple[str, list[dict], list[dict]]], int, int]:
    blocks: list[tuple[str, list[dict], list[dict]]] = []
    people_n = 0
    company_n = 0
    for team, block in (compare.get("teams") or {}).items():
        linked = [h for h in _linked_mentioned(block) if _in_brief(h)]
        people = [h for h in linked if h.get("crm_kind") == "person"]
        companies = [h for h in linked if h.get("crm_kind") != "person"]
        if not people and not companies:
            continue
        people_n += len(people)
        company_n += len(companies)
        blocks.append((str(team), people, companies))
    return blocks, people_n, company_n


def _count_phrase(people_n: int, company_n: int) -> str:
    bits = []
    if people_n:
        bits.append(f"{people_n} 个人")
    if company_n:
        bits.append(f"{company_n} 家公司")
    return "、".join(bits)


def _append_entries(
    lines: list[str],
    hits: list[dict],
    *,
    team: str,
    limit: int,
    more: str,
    side: str = "both",
) -> None:
    for hit in hits[:limit]:
        lines.extend(_brief_lines(hit, team, side=side))
        lines.append("")
    if len(hits) > limit:
        lines.append(f"还有 {len(hits) - limit} {more}")
        lines.append("")


def render_notify_text(
    compare: dict[str, Any],
    *,
    slug: str,
    period_label: str = "",
) -> str:
    """飞书正文：部门近期在谈什么，以及思琪这边走到哪一步。"""
    blocks, people_n, company_n = _linked_blocks(compare)
    if not blocks:
        return ""
    title = period_label or slug
    lines = [
        f"海外联动  {title}",
        f"{_count_phrase(people_n, company_n)}。每个人两份，先发你看。确认后再分别推给同事和思琪。",
        "",
    ]
    for team, people, companies in blocks:
        lines.append(_team_label(team))
        lines.append("")
        _append_entries(lines, people, team=team, limit=8, more="人")
        _append_entries(lines, companies, team=team, limit=6, more="家")
    lines.append(f"https://mesh.geekpark.ai/{slug}?preview=1")
    return _clip_lines(lines, limit=14000)


def render_colleague_text(
    compare: dict[str, Any],
    *,
    team: str,
    slug: str,
    period_label: str = "",
) -> str:
    """同事实际收到的一条：只有本团队，没有给思琪的那一版。"""
    blocks, _, _ = _linked_blocks(compare)
    picked = [block for block in blocks if block[0] == team]
    if not picked:
        return ""
    _, people, companies = picked[0]
    title = period_label or slug
    lines = [f"海外联动  {title}", team, ""]
    _append_entries(lines, people, team=team, limit=8, more="人", side="colleague")
    _append_entries(lines, companies, team=team, limit=6, more="家", side="colleague")
    lines.append(f"https://mesh.geekpark.ai/{slug}?preview=1")
    return _clip_lines(lines, limit=8000)


def render_colleague_card(
    compare: dict[str, Any],
    *,
    team: str,
    slug: str,
    period_label: str = "",
) -> dict[str, Any] | None:
    text = render_colleague_text(compare, team=team, slug=slug, period_label=period_label)
    if not text:
        return None
    blocks, _, _ = _linked_blocks(compare)
    picked = [block for block in blocks if block[0] == team]
    _, people, companies = picked[0]
    elements: list[dict[str, Any]] = []
    for hit in list(people[:8]) + list(companies[:6]):
        entry = _brief_lines(hit, team, side="colleague")
        if not entry:
            continue
        entry[0] = f"**{entry[0]}**"
        elements.append({"tag": "hr"})
        elements.append({"tag": "markdown", "content": "\n".join(entry).strip()})
    elements.append({"tag": "hr"})
    elements.append(
        {
            "tag": "markdown",
            "content": f"[打开这期预览](https://mesh.geekpark.ai/{slug}?preview=1)",
        }
    )
    return {
        "schema": "2.0",
        "config": {"wide_screen_mode": True, "update_multi": True},
        "header": {
            "template": "blue",
            "title": {"tag": "plain_text", "content": "海外联动"},
            "subtitle": {"tag": "plain_text", "content": team[:40]},
        },
        "body": {"elements": elements},
    }


def _plan_materials(team: str, hits: list[dict]) -> str:
    chunks = [f"部门：{team}"]
    for hit in hits:
        name = str(hit.get("crm_name") or "").strip()
        related = str(hit.get("related_person") or "").strip()
        progress = hit.get("progress") if isinstance(hit.get("progress"), dict) else {}
        lines = [
            f"对象：{name}",
            f"对接人：{related or name}",
            f"国内材料：{str(hit.get('dept_matter') or hit.get('quote') or '')[:240]}",
            f"复盘日期：{(progress or {}).get('reviewed') or ''}",
            f"判断：{str((progress or {}).get('verdict') or '')[:320]}",
            "链接：",
            "\n".join(_hit_urls(hit)[:4]),
        ]
        chunks.append("\n".join(lines))
    return "\n\n".join(chunks)[:5000]


def _fallback_plan(team: str, hits: list[dict]) -> dict[str, Any]:
    matters: list[str] = []
    contacts: list[str] = []
    links: list[str] = []
    for hit in hits:
        name = str(hit.get("crm_name") or "").strip()
        related = str(hit.get("related_person") or "").strip()
        subject = related or name
        matter = str(hit.get("dept_matter") or "").strip()
        if matter and matter not in matters:
            matters.append(matter)
        progress = hit.get("progress") if isinstance(hit.get("progress"), dict) else {}
        verdict = _first_piece(str((progress or {}).get("verdict") or ""), 80)
        reviewed = _short_day(str((progress or {}).get("reviewed") or ""))
        bit = subject
        if reviewed:
            bit += f"，思琪{reviewed}的记录"
        if verdict:
            bit += f"：{verdict}"
        contacts.append(bit)
        for url in _hit_urls(hit):
            if url not in links:
                links.append(url)
    title = str(hits[0].get("crm_name") or team).strip() if hits else team
    doing = "；".join(matters) if matters else f"{team}这周的材料里提到了这些人。"
    return {
        "title": title,
        "doing": doing,
        "contacts": "。".join(contacts) + ("。" if contacts else ""),
        "advice": "用已经有接触的人往下做，不要重新找人。",
        "next_dept": "先定这周要推进的角度。",
        "next_crm": "思琪按这个角度去引荐。",
        "links": links,
    }


def _plan_usable(data: Any) -> bool:
    return isinstance(data, dict) and bool(str(data.get("doing") or "").strip()) and bool(str(data.get("advice") or "").strip())


def _plan_from_project_model(user: str) -> dict:
    """指定模型不可用时，用项目里正在用的模型写策划。"""
    key = (os.environ.get("MESH_LLM_API_KEY") or "").strip()
    model = (os.environ.get("MESH_LLM_MODEL") or "").strip()
    base = (os.environ.get("MESH_LLM_BASE_URL") or "").strip()
    if not (key and model and base):
        return {}
    from .llm import parse_json
    from .providers.openai_compat_provider import OpenAICompatProvider

    provider = OpenAICompatProvider()
    provider.key = key
    provider.model = model
    provider.base = base
    provider.force_disable_thinking = True
    try:
        detail = provider.complete_detail(_PLAN_SYSTEM, user, max_tokens=1600, task="semantic")
    except Exception:
        _log.warning("crm dept plan project model failed", exc_info=True)
        return {}
    text = (detail.get("content") or "").strip() or (detail.get("reasoning") or "").strip()
    if not text or "restricted" in text.lower():
        return {}
    try:
        data = parse_json(text)
    except Exception:
        _log.warning("crm dept plan project model json failed")
        return {}
    return data if isinstance(data, dict) else {}


def _plan_for(compare: dict[str, Any], team: str, hits: list[dict]) -> dict[str, Any]:
    cache = compare.setdefault("_plans", {})
    if isinstance(cache.get(team), dict):
        return cache[team]
    plan = _fallback_plan(team, hits)
    if copy_llm_enabled() and hits:
        user = _plan_materials(team, hits)
        data: dict = {}
        try:
            data = _direction_call(_PLAN_SYSTEM, user, max_tokens=1600, retry_thinking=False)
        except Exception:
            _log.warning("crm dept plan llm failed", exc_info=True)
            data = {}
        if not _plan_usable(data):
            data = _plan_from_project_model(user)
        if _plan_usable(data):
            for key in ("title", "doing", "contacts", "advice", "next_dept", "next_crm"):
                val = str(data.get(key) or "").strip()
                if val:
                    plan[key] = val
            for url in [str(u).strip() for u in (data.get("links") or []) if str(u).strip()]:
                if url not in plan["links"]:
                    plan["links"].append(url)
            for url in _find_urls(json.dumps(data, ensure_ascii=False)):
                if url not in plan["links"]:
                    plan["links"].append(url)
    plan["names"] = _plan_names(hits)
    cache[team] = plan
    return plan


def _plan_names(hits: list[dict]) -> list[str]:
    names: list[str] = []
    for hit in hits:
        for raw in (hit.get("crm_name"), hit.get("related_person")):
            name = str(raw or "").strip()
            if len(name) >= 2 and name not in names:
                names.append(name)
        matter = str(hit.get("dept_matter") or "")
        marked = re.match(r"\s*([\u4e00-\u9fff]{2,6})\s*[：:]", matter)
        if marked:
            name = marked.group(1)
            if name not in names and name not in {"待办", "目前", "另外", "同时", "国内"}:
                names.append(name)
    return names


def _lay_out_people(text: str, names: list[str]) -> str:
    """多个人挤在一段里时，每个人单独成段。"""
    raw = (text or "").strip()
    if not raw:
        return ""
    ordered = sorted({n.strip() for n in names if len(n.strip()) >= 2}, key=len, reverse=True)
    marks: list[tuple[int, int, str]] = []
    taken: list[tuple[int, int]] = []
    for name in ordered:
        for found in re.finditer(re.escape(name), raw):
            if any(not (found.end() <= start or found.start() >= end) for start, end in taken):
                continue
            prev = found.start() - 1
            while prev >= 0 and raw[prev] in " \t":
                prev -= 1
            if prev >= 0 and raw[prev] not in "。！？\n；;：:":
                continue
            marks.append((found.start(), found.end(), name))
            taken.append((found.start(), found.end()))
    marks.sort()
    if len(marks) < 2:
        return raw
    chunks: list[str] = []
    head = raw[: marks[0][0]].strip(" \n；;，,。")
    if head:
        chunks.append(head)
    for i, (start, end, name) in enumerate(marks):
        nxt = marks[i + 1][0] if i + 1 < len(marks) else len(raw)
        body = raw[end:nxt].strip(" \n：:，,。；;、")
        block = f"**{name}**"
        if body:
            block += "\n" + body
        chunks.append(block)
    return "\n\n".join(chunks)


def _address_team(team: str) -> str:
    team = (team or "").strip()
    if re.match(r"[A-Za-z]", team):
        return f"给 {team}"
    return f"给{team}"


def _plan_lines(team: str, plan: dict[str, Any]) -> list[str]:
    title = str(plan.get("title") or team).strip()
    names = [str(n) for n in (plan.get("names") or []) if str(n).strip()]
    lines = [
        _address_team(team),
        title,
        "",
        _lay_out_people(str(plan.get("doing") or ""), names),
        "",
        _lay_out_people(str(plan.get("contacts") or ""), names),
        "",
        "建议",
        _lay_out_people(str(plan.get("advice") or ""), names),
        "",
        "下一步",
        _lay_out_people(str(plan.get("next_dept") or ""), names),
        _lay_out_people(str(plan.get("next_crm") or ""), names),
    ]
    links = [str(u) for u in (plan.get("links") or []) if str(u).strip()]
    if links:
        lines.extend(["", *links])
    return [line for line in lines if line is not None]


def _one_dept_sentence(matter: str) -> str:
    """部门这周只留一句。有见面时间就留带时间的那句。"""
    raw = re.sub(r"\s+", " ", matter or "").strip()
    parts = [part.strip(" ，,、") for part in re.split(r"[。！？；;]", raw) if part.strip()]
    if not parts:
        return ""
    chosen = parts[0]
    if len(parts) > 1:
        dated = [part for part in parts if re.search(r"\d+\s*[号月日]", part)]
        if dated:
            chosen = dated[0]
    limit = 28 if len(parts) > 1 else 48
    if len(chosen) > limit:
        head = re.split(r"[，,]", chosen, maxsplit=1)[0].strip()
        if len(head) >= 6:
            chosen = head
    return chosen[:48]


def _dept_clause(hit: dict) -> str:
    matter = str(hit.get("dept_matter") or hit.get("quote") or "").strip()
    matter = re.sub(r"^在谈.+?。", "", matter).strip()
    marked = re.match(r"^[^：:\n]{1,24}[：:]\s*(.+)$", matter)
    if marked:
        matter = marked.group(1).strip()
    return _one_dept_sentence(matter)


def _crm_sentence(verdict: str) -> str:
    parts = [p.strip() for p in re.split(r"[。\n]", verdict or "") if p.strip()]

    def rank(part: str) -> int:
        if re.search(r"介绍给|邀请|引荐|下一步|next step|等deck|还没|尚未", part, re.I):
            return 0
        if re.search(r"已见|嘉宾|领投|出隐身|种子", part):
            return 1
        if re.search(r"专访|采访", part):
            return 2
        return 3

    if not parts:
        return ""
    best = sorted(parts, key=rank)[0]
    return "" if rank(best) == 3 and len(best) < 8 else best[:180]


def _crm_is_thin(verdict: str, urls: list[str]) -> bool:
    if urls:
        return False
    core = re.sub(r"待约见面|仅约见面|待见面|观察|背景材料暂无|潜在对象", "", verdict or "")
    core = re.sub(r"[\s，,。；;（）()、/]", "", core)
    return len(core) < 8


def _use_line(sentence: str) -> str:
    found = re.search(r"介绍给[^，。；\n]{2,36}", sentence or "")
    if found:
        return "这次办成：" + found.group(0) + "。"
    found = re.search(r"(?:邀请|请他参加)[^，。；\n]{2,36}", sentence or "")
    if found:
        return "这次办成：" + found.group(0) + "。"
    found = re.search(r"引荐[^，。；\n]{2,36}", sentence or "")
    if found:
        return "这次办成：" + found.group(0) + "。"
    return ""


def _progress_records(progress: dict) -> list[dict]:
    records = progress.get("records")
    if isinstance(records, list) and records:
        return [row for row in records if isinstance(row, dict)]
    if any(str(progress.get(key) or "").strip() for key in ("verdict", "body", "scenario")):
        return [progress]
    return []


_OPEN_ACT = re.compile(
    r"尚未|待完成|未落地|未发生|还没|未实际|Next step|下一步|介绍给|邀请参加|引荐|等deck|不合适|保持关注|🔲",
    re.I,
)
_STALE = re.compile(r"superseded|上一条 Verdict|Take created|was, since", re.I)


def _action_key(line: str) -> str:
    text = line or ""
    if "创始人" in text and "北京" in text:
        return "北京创始人"
    if re.search(r"引荐", text) and re.search(r"硬谷|硅谷\s*101|Valley\s*101", text, re.I):
        return "引荐valley101"
    for topic in ("闭门", "Jack", "Mandy", "陆川", "deck", "Demo Day", "发布节奏", "采访", "BD"):
        if topic.lower() in text.lower():
            return topic.casefold()
    found = re.search(
        r"(介绍给[^，。]{2,24}|邀请参加[^，。]{2,24}|引荐[^，。]{2,24})",
        text,
        re.I,
    )
    return (found.group(0) if found else re.sub(r"\s+", "", text)[:24]).casefold()


def _fact_day(line: str, fallback: str) -> str:
    found = re.search(r"(20\d{2})[-/.](\d{1,2})[-/.](\d{1,2})", line or "")
    if found:
        return _short_day(f"{found.group(1)}-{int(found.group(2)):02d}-{int(found.group(3)):02d}")
    found = re.search(r"(?<!\d)(\d{1,2})[-/.](\d{1,2})(?!\d)", line or "")
    if found:
        month, day = int(found.group(1)), int(found.group(2))
        if 1 <= month <= 12 and 1 <= day <= 31:
            return f"{month}月{day}日"
    return fallback


def _grounded(text: str, source: str) -> bool:
    """发出去的句子必须能在原文里找到。对不上就不发。"""
    fact = re.sub(r"\s+", "", text or "")
    blob = re.sub(r"\s+", "", source or "")
    if len(fact) < 4 or not blob:
        return False
    if fact in blob:
        return True
    core = re.sub(r"[，,。；;：:·]", "", fact)
    return len(core) >= 4 and core in re.sub(r"[，,。；;：:·]", "", blob)


def _fact_kind(line: str) -> str:
    if re.search(r"尚未|待完成|还没|未落地|未实际|未发生", line or ""):
        return "open"
    if re.search(r"领投|想对接|重点引子", line or ""):
        return "background"
    if re.search(r"Next step|下一步|(?:^|\s)\d+\s*[)）]", line or "", re.I):
        return "next"
    return "judgment"


def _step_pieces(text: str) -> list[str]:
    """同一条 Next steps 里的 1)、2) 拆开。每一条都还是原文。"""
    if not re.search(r"\d+\s*[)）]", text or ""):
        return [text] if text else []
    kept: list[str] = []
    for part in re.split(r"\d+\s*[)）]", text):
        part = re.sub(r"（[^）]{0,8}）", "", part)
        part = re.sub(r"^(Next steps?|下一步|两项)\s*[：:]*", "", part, flags=re.I)
        part = part.strip(" ：:，,。；;、")
        if len(re.findall(r"[\u4e00-\u9fff]", part)) >= 4:
            kept.append(part)
    return kept or ([text] if text else [])


def _valuable_notes(records: list[dict]) -> list[dict]:
    """每条事实带着自己的日期。只有原文写了没做完，才标成还没做完。"""
    notes: list[dict] = []
    seen: set[str] = set()

    def add(line: str, day: str, source: str) -> None:
        base = _plain_action(line)
        for text in _step_pieces(base):
            _add_note(text, line, day, source)

    def _add_note(text: str, line: str, day: str, source: str) -> None:
        if len(text) < 4 or _STALE.search(text):
            return
        if not re.search(r"[\u4e00-\u9fff]", text):
            return
        if re.search(r"next steps?\b", text, re.I) and len(re.findall(r"[\u4e00-\u9fff]", text)) < 4:
            return
        if not _grounded(text, source):
            return
        key = _action_key(text)
        kind = _fact_kind(line + "\n" + text)
        if key in seen:
            prev = next(item for item in notes if item["key"] == key)
            opens = kind == "open" or prev["kind"] == "open"
            longer = len(text) > len(prev["text"]) and (kind == "open" or prev["kind"] != "open")
            if (kind == "open" and prev["kind"] != "open") or longer:
                prev["text"] = text[:180]
                if opens:
                    prev["kind"] = "open"
                elif kind == "next":
                    prev["kind"] = "next"
                prev["day"] = _fact_day(line, day)
            return
        seen.add(key)
        notes.append({"key": key, "text": text[:180], "kind": kind, "day": _fact_day(line, day)})

    for row in records:
        day = _short_day(str(row.get("reviewed") or ""))
        verdict = str(row.get("verdict") or "").strip()
        clauses = [p.strip(" ·") for p in re.split(r"[。\n]", verdict) if p.strip()]
        source = verdict + "\n" + str(row.get("body") or "")
        if verdict and len(verdict) <= 80 and re.search(
            r"介绍给|邀请|引荐|采访|已见完|嘉宾|已发布|保持关注|不合适|想对接|重点引子", verdict
        ):
            add(verdict, day, source)
        else:
            for clause in clauses:
                if _OPEN_ACT.search(clause) or re.search(r"想对接|重点引子", clause):
                    add(clause, day, source)
        for line in _record_lines(str(row.get("body") or "")):
            if re.search(r"✅", line) or _STALE.search(line):
                continue
            if _OPEN_ACT.search(line) or re.search(r"想对接|重点引子", line):
                add(line, day, source)
    if len(notes) > 1:
        notes = [
            note
            for note in notes
            if note["kind"] in {"open", "next"} or len(re.findall(r"[\u4e00-\u9fff]", note["text"])) >= 8
        ]
    return notes


def _value_block(hit: dict) -> dict[str, Any] | None:
    """只放 CRM 里还能推进这件事的信息。空记录、过时结论和履历不进卡片。"""
    progress = hit.get("progress") if isinstance(hit.get("progress"), dict) else {}
    records = _progress_records(progress or {})
    urls = _hit_urls(hit)
    notes = _valuable_notes(records)
    if not urls and (not notes or all(_crm_is_thin(item["text"], []) for item in notes)):
        return None
    crm_name = str(hit.get("crm_name") or "").strip()
    related = str(hit.get("related_person") or "").strip()
    cn = ""
    marked = re.match(r"\s*([\u4e00-\u9fff]{2,6})\s*[：:]", str(hit.get("dept_matter") or ""))
    if marked and marked.group(1) not in {"待办", "目前", "另外", "同时", "国内"}:
        cn = marked.group(1)
    if related and related != crm_name:
        title = f"{related} · {crm_name}"
    elif cn and cn not in crm_name:
        title = f"{cn} · {crm_name}"
    else:
        title = crm_name
    return {
        "title": title,
        "dept": _dept_clause(hit),
        "facts": notes,
        "urls": urls,
    }


def _plain_action(line: str) -> str:
    text = re.sub(r"\s+", " ", line or "").strip(" ·")
    text = re.sub(r"^(Next steps?|下一步)\s*[：:]\s*", "", text, flags=re.I)
    text = re.sub(r"^[\d./\-（）()当前]+\s*[·:：]\s*", "", text)
    text = re.sub(r"[🔲🔄✅]\s*", "", text)
    text = re.sub(r"\s*·\s*(尚未|待完成|待跟进|待发布).*$", "", text)
    text = re.sub(r"\s+", " ", text).strip(" ·，,。")
    return text


def _collapse_actions(notes: list[str]) -> list[str]:
    """同一件事只留一句。优先留带「还没做完」的那句。"""
    topics = ("闭门", "Jack", "Mandy", "陆川", "deck", "Demo Day", "采访", "多模态", "创始人")
    kept: list[str] = []
    keys: list[str] = []
    for note in notes:
        if note.startswith("思琪") or note == "CRM":
            continue
        text = _plain_action(note)
        if len(text) < 4:
            continue
        topic = next((item for item in topics if item.lower() in text.lower()), "")
        if topic and topic in keys:
            if re.search(r"尚未|待完成|还没|未落地|不合适", text) and not re.search(
                r"尚未|待完成|还没|未落地|不合适", kept[keys.index(topic)]
            ):
                kept[keys.index(topic)] = text
            continue
        kept.append(text)
        keys.append(topic or text[:12])
    return kept


_DOC_CACHE: dict[str, tuple[str, str]] = {}


def _read_feishu_doc(token: str) -> tuple[str, str]:
    if token in _DOC_CACHE:
        return _DOC_CACHE[token]
    title, content = "", ""
    try:
        from .agent.feishu_api import _api_json

        meta = _api_json("GET", f"https://open.feishu.cn/open-apis/docx/v1/documents/{token}")
        title = str(((meta.get("data") or {}).get("document") or {}).get("title") or "").strip()
        raw = _api_json(
            "GET", f"https://open.feishu.cn/open-apis/docx/v1/documents/{token}/raw_content"
        )
        content = str(((raw.get("data") or {}).get("content") or "")).strip()
    except Exception:
        title, content = "", ""
    _DOC_CACHE[token] = (title, content)
    return title, content


def _commitment_clause(sentence: str) -> str:
    """纪要里只留承诺那半句，前后铺垫不要。"""
    found = re.search(
        r"(我把[^，。；\n]{0,30}发给[^，。；\n]{0,16}"
        r"|我去联系[^，。；\n]{0,36}"
        r"|去联系一下[^，。；\n]{0,36}"
        r"|下一场[^，。；\n]{0,28}"
        r"|答应[^，。；\n]{0,28}发给[^，。；\n]{0,12}"
        r"|[^，。；\n]{2,18}引荐[^，。；\n]{0,16})",
        sentence or "",
    )
    if not found:
        return ""
    clause = found.group(0).strip(" ，,。；;、")
    if len(re.findall(r"[\u4e00-\u9fff]", clause)) < 4 and "deck" not in clause.lower():
        return ""
    return clause


def _note_speaker(sentence: str) -> str:
    found = re.search(r"(?:问|答)（([^）]{1,20})）", sentence or "")
    return found.group(1).strip() if found else ""


def _show_person(name: str) -> str:
    text = (name or "").strip()
    if text in {"Lilyann", "思琪"}:
        return "思琪"
    if re.search(r"[A-Za-z]$", text):
        return text + " "
    return text


def _note_people(item: dict) -> set[str]:
    names = set()
    speaker = str(item.get("speaker") or "").strip()
    if speaker:
        names.add(speaker)
    blob = "\n".join(str(item.get(key) or "") for key in ("clause", "prior", "speaker"))
    for found in re.finditer(r"(?:问|答)（([^）]{1,20})）", blob):
        names.add(found.group(1).strip())
    if "Lilyann" in names or "思琪" in names:
        names.update({"Lilyann", "思琪"})
    return {name for name in names if name}


def _acts_for_clause(clause: str) -> set[str]:
    acts = set()
    if re.search(r"发给|给你", clause or ""):
        acts.add("promise_send")
    if re.search(r"联系|引荐", clause or ""):
        acts.add("promise_contact")
    if re.search(r"下一场|Tech Week|Demo Day", clause or "", re.I):
        acts.add("next_event")
    return acts


def _slot_text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _in_source(piece: str, source: str) -> bool:
    token = re.sub(r"\s+", "", piece or "").lower()
    blob = re.sub(r"\s+", "", source or "").lower()
    return len(token) >= 2 and token in blob


def _fit(prefix: str, what: str, suffix: str) -> str:
    if re.search(r"[A-Za-z]", what):
        text = f"{prefix} {what} {suffix}"
    else:
        text = f"{prefix}{what}{suffix}"
    return re.sub(r"\s+", " ", text).strip()


def _sentence_from_slots(item: dict, slots: dict) -> str:
    """只接受对得上原话的空。对不上就返回空，调用方退回原话。"""
    if not isinstance(slots, dict):
        return ""
    clause = str(item.get("clause") or "").strip()
    who = _slot_text(slots.get("who")) or str(item.get("speaker") or "").strip()
    to = _slot_text(slots.get("to"))
    act = _slot_text(slots.get("act"))
    what = _slot_text(slots.get("what"))
    when = _slot_text(slots.get("when"))
    people = _note_people(item)
    allowed = _acts_for_clause(clause)
    if act not in allowed:
        return ""
    if who and who not in people:
        return ""
    if to and (to not in people or _show_person(to) == _show_person(who)):
        return ""
    if not what or len(what) > 24 or not _in_source(what, clause):
        return ""
    if when and (len(when) > 16 or not _in_source(when, clause)):
        return ""
    if act == "promise_send":
        if not who:
            return ""
        if to:
            return _fit(f"{_show_person(who)}答应把", what, f"发给{_show_person(to)}")
        return _fit(f"{_show_person(who)}答应发送", what, "")
    if act == "promise_contact":
        if not who:
            return ""
        return _fit(f"{_show_person(who)}打算联系", what, "")
    if act != "next_event":
        return ""
    if when and _in_source(what, when):
        return f"当时说到，下一场是{when}"
    if when:
        return _fit(f"当时说到，下一场是 {when}的", what, "")
    return _fit("当时说到，下一场是", what, "")


def _polish_from_project_model(user: str) -> dict:
    key = (os.environ.get("MESH_LLM_API_KEY") or "").strip()
    model = (os.environ.get("MESH_LLM_MODEL") or "").strip()
    base = (os.environ.get("MESH_LLM_BASE_URL") or "").strip()
    if not (key and model and base):
        return {}
    from .llm import parse_json
    from .providers.openai_compat_provider import OpenAICompatProvider

    provider = OpenAICompatProvider()
    provider.key = key
    provider.model = model
    provider.base = base
    provider.force_disable_thinking = True
    try:
        detail = provider.complete_detail(_DOC_POLISH_SYSTEM, user, max_tokens=300, task="semantic")
    except Exception:
        _log.warning("crm dept doc polish project model failed", exc_info=True)
        return {}
    text = (detail.get("content") or "").strip() or (detail.get("reasoning") or "").strip()
    if not text or "restricted" in text.lower():
        return {}
    try:
        data = parse_json(text)
    except Exception:
        _log.warning("crm dept doc polish project model json failed")
        return {}
    return data if isinstance(data, dict) else {}


def _polish_slots(item: dict) -> dict:
    if not doc_polish_enabled():
        return {}
    user = "\n".join(
        [
            f"文档标题：{str(item.get('title') or '').strip() or '没有'}",
            f"说话人：{str(item.get('speaker') or '').strip() or '材料里没有写'}",
            f"原话：{str(item.get('clause') or '').strip()}",
            f"上一句：{str(item.get('prior') or '').strip() or '没有'}",
        ]
    )
    data: dict = {}
    try:
        data = _direction_call(_DOC_POLISH_SYSTEM, user, max_tokens=300, retry_thinking=False)
    except Exception:
        _log.warning("crm dept doc polish direction model failed", exc_info=True)
        data = {}
    if not data:
        data = _polish_from_project_model(user)
    return data if isinstance(data, dict) else {}


def _polished_clause(title: str, sentence: str, clause: str, prior: str) -> str:
    """纪要改成一句人话。模型填空失败，或填了材料里没有的内容，就退回原话。"""
    speaker = _note_speaker(sentence)
    if not doc_polish_enabled():
        return clause
    item = {"title": title, "speaker": speaker, "clause": clause, "prior": prior}
    line = _sentence_from_slots(item, _polish_slots(item))
    if line:
        return line
    shown = _show_person(speaker)
    if shown:
        return f"{shown}说：{clause}"
    return clause


def _doc_summaries(urls: list[str], focus: str) -> list[str]:
    """文档标题加一句和这件事有关的摘要。读不到或对不上就不放。"""
    words = [
        word
        for word in ("deck", "陆川", "Demo Day", "Tech Week", "闭门", "Mandy", "Jack", "采访", "引荐")
        if word.lower() in (focus or "").lower()
    ]
    if not words:
        return []
    lines: list[str] = []
    for url in urls:
        found = re.search(r"/docx/([A-Za-z0-9]+)", url or "")
        if not found:
            continue
        title, content = _read_feishu_doc(found.group(1))
        if not title and not content:
            continue
        picked: list[str] = []
        sentences = []
        for sentence in re.split(r"[。\n]", content):
            sentence = re.sub(r"\s+", " ", sentence).strip()
            if len(sentence) >= 8:
                sentences.append(sentence)
        for word in words:
            matched = [sentence for sentence in sentences if word.lower() in sentence.lower()]
            if not matched:
                continue
            best = min(
                matched,
                key=lambda sentence: (
                    0 if re.search(r"发给|联系|引荐|答应|下一场|没问题", sentence) else 1,
                    len(sentence),
                ),
            )
            clause = _commitment_clause(best)
            if not clause or not _grounded(clause, content) or clause in picked:
                continue
            prior = ""
            if best in sentences:
                index = sentences.index(best)
                if index > 0:
                    prev = sentences[index - 1]
                    if _note_speaker(prev) and word.lower() in prev.lower():
                        prior = prev[:120]
            line = _polished_clause(title, best, clause, prior)
            if not line or line in picked:
                continue
            picked.append(line)
            if len(picked) >= 3:
                break
        if not picked:
            continue
        summary = "。".join(picked).rstrip("。") + "。"
        lines.append(f"{title or '纪要'}：{summary}")
        lines.append(url)
    return lines


def _value_plan_lines(team: str, hits: list[dict]) -> list[str]:
    blocks = [block for block in (_value_block(hit) for hit in hits) if block]
    if not blocks:
        return []
    lines = [_address_team(team), ""]
    for block in blocks:
        lines.append(f"**{block['title']}**")
        if block["dept"]:
            lines.append(block["dept"].rstrip("。") + "。")
        for fact in block["facts"]:
            day = str(fact.get("day") or "")
            text = str(fact.get("text") or "").rstrip("。")
            if fact.get("kind") == "open":
                lines.append(f"思琪{day}还没做完：{text}。")
            elif fact.get("kind") == "next":
                lines.append(f"思琪{day}的下一步：{text}。")
            elif fact.get("kind") == "background":
                lines.append(f"思琪{day}：{text}。")
            else:
                lines.append(f"思琪{day}的判断：{text}。")
        focus = "\n".join(str(fact.get("text") or "") for fact in block["facts"])
        summarized = _doc_summaries(block["urls"], focus)
        if summarized:
            lines.extend(summarized)
        else:
            lines.extend(url for url in block["urls"] if "/docx/" not in url)
        lines.append("")
    return lines


def render_plan_text(
    compare: dict[str, Any],
    *,
    team: str,
    slug: str,
    period_label: str = "",
) -> str:
    """一个部门一张卡：只写 CRM 比部门原文多出来、能推进这件事的信息。"""
    blocks, _, _ = _linked_blocks(compare)
    picked = [block for block in blocks if block[0] == team]
    if not picked:
        return ""
    _, people, companies = picked[0]
    hits = list(people) + list(companies)
    lines = _value_plan_lines(team, hits)
    if not lines:
        return ""
    text = [f"海外联动  {period_label or slug}", ""]
    text.extend(lines)
    text.append(f"https://mesh.geekpark.ai/{slug}?preview=1")
    return _clip_lines(text, limit=30000)


def _review_parts(body: str) -> tuple[str, list[str]]:
    """开头说明不动，每个人一块可以改。预览链接不进编辑框。"""
    intro: list[str] = []
    people: list[list[str]] = []
    for line in (body or "").splitlines():
        if line.startswith("http://") or line.startswith("https://"):
            continue
        if line.startswith("**"):
            people.append([line])
        elif people:
            people[-1].append(line)
        else:
            intro.append(line)
    chunks = ["\n".join(block).strip() for block in people]
    return "\n".join(intro).strip(), [chunk for chunk in chunks if chunk]


def _compose_review_body(intro: str, chunks: list[str], slug: str) -> str:
    lines: list[str] = []
    if intro.strip():
        lines.extend([intro.strip(), ""])
    for chunk in chunks:
        text = chunk.strip()
        if text:
            lines.extend([text, ""])
    lines.append(f"https://mesh.geekpark.ai/{slug}?preview=1")
    return "\n".join(lines).strip()


def review_page_url(slug: str, team: str) -> str:
    from urllib.parse import quote

    base = (os.environ.get("MESH_BASE_URL") or "https://mesh.geekpark.ai").rstrip("/")
    # team 用查询参数，避免路径里的中文和空格在飞书 / 登录回跳时被弄坏。
    return (
        f"{base}/admin/crm-dept/{quote(str(slug or ''), safe='')}/review"
        f"?team={quote(str(team or ''), safe='')}"
    )


def _review_button(label: str, act: str, slug: str, team: str, *, typ: str = "default") -> dict[str, Any]:
    if act == "edit":
        url = review_page_url(slug, team)
        return {
            "tag": "button",
            "name": f"crm_dept_{act}",
            "text": {"tag": "plain_text", "content": label},
            "type": typ,
            "width": "default",
            "behaviors": [
                {
                    "type": "open_url",
                    "default_url": url,
                    "pc_url": url,
                    "ios_url": url,
                    "android_url": url,
                }
            ],
        }
    return {
        "tag": "button",
        "name": f"crm_dept_{act}",
        "text": {"tag": "plain_text", "content": label},
        "type": typ,
        "width": "default",
        "behaviors": [
            {
                "type": "callback",
                "value": {
                    "kind": "crm_dept_review",
                    "act": act,
                    "slug": slug,
                    "team": team,
                },
            }
        ],
    }


def save_review_people(
    con,
    slug: str,
    team: str,
    people: list[str],
    *,
    by: str = "",
) -> dict[str, Any]:
    """修改页保存：按人分段写回审核稿。"""
    saved = load_review(con, slug, team)
    body = saved.get("body") or ""
    if not body.strip():
        return {"ok": False, "error": "empty"}
    intro, _ = _review_parts(body)
    chunks = [str(chunk or "").strip() for chunk in (people or []) if str(chunk or "").strip()]
    if not chunks:
        return {"ok": False, "error": "empty_people"}
    body = _compose_review_body(intro, chunks, slug)
    # 改过字就回到待审核，避免未再确认就外发。
    save_review(con, slug, team, body, "draft", by)
    return {
        "ok": True,
        "body": body,
        "status": "draft",
        "updated_at": load_review(con, slug, team).get("updated_at") or "",
    }


def _dispatch_owner_card(*, team: str, slug: str, body: str) -> list[str]:
    card = render_owner_card(team=team, slug=slug, body=body)
    targets: list[str] = []
    owner = owner_open_id(team)
    if owner:
        send_feishu_card(open_id=owner, card=card)
        targets.append(f"open:{owner}")
    for chat_id in notify_chat_ids():
        send_feishu_card_to_chat(chat_id=chat_id, card=card)
        targets.append(f"chat:{chat_id}")
    return targets


def approve_review(
    con,
    slug: str,
    team: str,
    *,
    by: str = "",
    background_send: bool = False,
) -> dict[str, Any]:
    """通过审核。background_send=True 时先落库再异步外发，避免飞书卡片回调超时丢回写。"""
    saved = load_review(con, slug, team)
    body = saved.get("body") or ""
    if not body.strip():
        return {"ok": False, "error": "empty"}
    owner = owner_open_id(team)
    chats = notify_chat_ids()
    already = str(saved.get("status") or "") == "approved"
    if already:
        # 飞书卡 / 修改页各点一次时不重复外发
        return {
            "ok": True,
            "status": "approved",
            "sent": False,
            "owner": owner,
            "chats": chats,
            "duplicate": True,
        }
    save_review(con, slug, team, body, "approved", by)
    if background_send:
        import threading

        def _bg() -> None:
            try:
                _dispatch_owner_card(team=team, slug=slug, body=body)
            except Exception as exc:
                _log.warning("approve background send failed team=%s: %s", team, exc)

        threading.Thread(target=_bg, name=f"crm-dept-approve-{slug}-{team}", daemon=True).start()
        return {
            "ok": True,
            "status": "approved",
            "sent": True,
            "async": True,
            "owner": owner,
            "chats": chats,
        }
    targets = _dispatch_owner_card(team=team, slug=slug, body=body)
    return {
        "ok": True,
        "status": "approved",
        "sent": bool(targets),
        "owner": owner,
        "chats": chats,
        "targets": targets,
    }


def build_review_workspace(con, slug: str, team: str) -> dict[str, Any]:
    """修改页：左边出处，右边可改的发出去正文。"""
    issue = con.execute(
        "SELECT id, slug, period_label FROM issues WHERE slug=?",
        (slug,),
    ).fetchone()
    if not issue:
        return {"ok": False, "error": "issue_not_found"}
    row = dict(issue)
    saved = load_review(con, slug, team)
    body = saved.get("body") or ""
    status = saved.get("status") or "draft"
    # 修改页只读已有对照，不跑方向判断模型，避免打开页面卡住。
    compare = compare_issue_items(
        con,
        int(row["id"]),
        classify_watch=lambda _text: {"watch": False, "conditions": [], "llm": "skip"},
    )
    if not body.strip():
        body = render_plan_text(
            compare,
            team=team,
            slug=slug,
            period_label=str(row.get("period_label") or ""),
        )
        if body.strip():
            save_review(con, slug, team, body, "draft")
            status = "draft"
    if not body.strip():
        return {"ok": False, "error": "empty"}
    intro, chunks = _review_parts(body)
    people_blocks: list[dict[str, Any]] = []
    for chunk in chunks:
        title = chunk.splitlines()[0].strip("* ") if chunk.splitlines() else "这一段"
        people_blocks.append({"title": title, "text": chunk})
    sources: list[dict[str, Any]] = []
    blocks, _, _ = _linked_blocks(compare)
    picked = [block for block in blocks if block[0] == team]
    if picked:
        _, people, companies = picked[0]
        for hit in list(people) + list(companies):
            block = _value_block(hit)
            if not block:
                continue
            sources.append(
                {
                    "title": block["title"],
                    "dept": block["dept"],
                    "facts": [
                        {
                            "kind": fact.get("kind"),
                            "day": fact.get("day"),
                            "text": fact.get("text"),
                        }
                        for fact in (block.get("facts") or [])
                    ],
                    "urls": list(block.get("urls") or []),
                }
            )
    return {
        "ok": True,
        "slug": slug,
        "team": team,
        "period_label": str(row.get("period_label") or ""),
        "status": status,
        "updated_at": saved.get("updated_at") or "",
        "intro": intro,
        "body": body,
        "people": people_blocks,
        "sources": sources,
        "preview_url": f"https://mesh.geekpark.ai/{slug}?preview=1",
        "edit_url": review_page_url(slug, team),
    }


def _ensure_review_table(con) -> None:
    con.execute(
        """CREATE TABLE IF NOT EXISTS crm_dept_review(
             issue_slug TEXT NOT NULL,
             team TEXT NOT NULL,
             body TEXT NOT NULL,
             status TEXT NOT NULL,
             updated_by TEXT,
             updated_at TEXT,
             PRIMARY KEY (issue_slug, team)
           )"""
    )


def load_review(con, slug: str, team: str) -> dict[str, str]:
    _ensure_review_table(con)
    row = con.execute(
        "SELECT body, status, updated_by, updated_at FROM crm_dept_review WHERE issue_slug=? AND team=?",
        (slug, team),
    ).fetchone()
    if not row:
        return {}
    item = dict(row)
    return {key: str(item.get(key) or "") for key in ("body", "status", "updated_by", "updated_at")}


def save_review(con, slug: str, team: str, body: str, status: str, by: str = "") -> None:
    _ensure_review_table(con)
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    con.execute("DELETE FROM crm_dept_review WHERE issue_slug=? AND team=?", (slug, team))
    con.execute(
        """INSERT INTO crm_dept_review(issue_slug, team, body, status, updated_by, updated_at)
           VALUES (?,?,?,?,?,?)""",
        (slug, team, body, status, by, now),
    )


def owner_open_id(team: str) -> str:
    """部门负责人名单未定前：通过后先发给测试接收人（杜锦涛 / MESH_CRM_DEPT_NOTIFY_OPEN_ID）。"""
    _ = team
    ids = notify_open_ids()
    return str(ids[0]).strip() if ids else ""


def _owner_feedback_form(
    *,
    slug: str,
    team: str,
    feedback_done: str | None = None,
) -> dict[str, Any]:
    """外发卡底部：和小纸条一样的备注 + 👍/👎。"""
    done = (feedback_done or "").strip().lower()
    if done in ("good", "ok", "up", "bad"):
        label = "已反馈：👍 有帮助" if done in ("good", "ok", "up") else "已反馈：👎 不准"
        return {"tag": "markdown", "content": f"**{label}**"}

    def _btn(name: str, label: str, sentiment: str) -> dict[str, Any]:
        return {
            "tag": "button",
            "name": name,
            "text": {"tag": "plain_text", "content": label},
            "type": "default",
            "width": "default",
            "form_action_type": "submit",
            "behaviors": [
                {
                    "type": "callback",
                    "value": {
                        "kind": "feedback",
                        "sentiment": sentiment,
                        "card": "crm_dept_sync",
                        "slug": slug,
                        "team": team,
                    },
                }
            ],
        }

    return {
        "tag": "form",
        "name": "mesh_feedback",
        "elements": [
            {
                "tag": "input",
                "name": "q",
                "required": False,
                "placeholder": {
                    "tag": "plain_text",
                    "content": "可选：这条同步哪里不准，或想补充的",
                },
                "width": "fill",
            },
            {
                "tag": "column_set",
                "flex_mode": "none",
                "horizontal_spacing": "8px",
                "columns": [
                    {
                        "tag": "column",
                        "width": "auto",
                        "elements": [_btn("mesh_fb_good", "👍 有帮助", "good")],
                    },
                    {
                        "tag": "column",
                        "width": "auto",
                        "elements": [_btn("mesh_fb_bad", "👎 不准", "bad")],
                    },
                ],
            },
        ],
    }


def render_owner_card(
    *,
    team: str,
    slug: str,
    body: str,
    feedback_done: str | None = None,
) -> dict[str, Any]:
    """发给部门（测试期发给你）的对照简报卡：正文 + 小纸条式反馈区。"""
    intro, chunks = _review_parts(body)
    elements: list[dict[str, Any]] = []
    if intro:
        elements.append({"tag": "markdown", "content": intro})
    for chunk in chunks:
        elements.append({"tag": "markdown", "content": chunk})
    elements.append(
        {
            "tag": "markdown",
            "content": f"[打开这期预览](https://mesh.geekpark.ai/{slug}?preview=1)",
        }
    )
    elements.append(
        _owner_feedback_form(slug=slug, team=team, feedback_done=feedback_done)
    )
    return {
        "schema": "2.0",
        "config": {"wide_screen_mode": True, "update_multi": True},
        "header": {
            "template": "wathet",
            "title": {"tag": "plain_text", "content": f"海外对照 · {_team_label(team)}"[:40]},
            "subtitle": {"tag": "plain_text", "content": "信息同步"},
        },
        "body": {"elements": elements},
    }


def render_review_card(
    *,
    team: str,
    slug: str,
    body: str,
    status: str = "draft",
    mode: str = "read",
) -> dict[str, Any]:
    """群里看的卡。改字去 Mesh 修改页；通过之前不发给负责人。"""
    intro, chunks = _review_parts(body)
    approved = status == "approved"
    elements: list[dict[str, Any]] = []
    if intro:
        elements.append({"tag": "markdown", "content": intro})
    for chunk in chunks:
        elements.append({"tag": "markdown", "content": chunk})
    elements.append(
        {
            "tag": "markdown",
            "content": (
                f"[打开这期预览](https://mesh.geekpark.ai/{slug}?preview=1) · "
                f"[在 Mesh 里修改]({review_page_url(slug, team)})"
            ),
        }
    )
    if approved:
        elements.append(
            {
                "tag": "markdown",
                "content": "已通过，并已发对照卡到测试接收人与开发同步群。",
            }
        )
        elements.append(_review_button("再改一下", "edit", slug, team))
    else:
        elements.append(
            {
                "tag": "markdown",
                "content": "改字请打开 Mesh 修改页。点通过后会发对照卡到测试接收人，并同步到开发群。",
            }
        )
        edit = _review_button("打开修改页", "edit", slug, team)
        approve = _review_button("通过并发送", "approve", slug, team, typ="primary")
        elements.append(
            {
                "tag": "column_set",
                "flex_mode": "none",
                "horizontal_spacing": "8px",
                "columns": [
                    {"tag": "column", "width": "auto", "elements": [edit]},
                    {"tag": "column", "width": "auto", "elements": [approve]},
                ],
            }
        )
    subtitle = "已通过，已发测试接收人+群" if approved else "待审核"
    return {
        "schema": "2.0",
        "config": {"wide_screen_mode": True, "update_multi": True},
        "header": {
            "template": "green" if approved else "blue",
            "title": {"tag": "plain_text", "content": _address_team(team)[:40]},
            "subtitle": {"tag": "plain_text", "content": subtitle},
        },
        "body": {"elements": elements},
    }


def _review_response(toast: str, card: dict[str, Any], *, ok: bool = True, level: str = "success") -> dict[str, Any]:
    return {
        "toast": {"type": level if ok else "error", "content": toast},
        "card": {"type": "raw", "data": card},
        "ok": ok,
        "source": "card_action",
    }


def _review_message_id(event: dict[str, Any]) -> str:
    ctx = event.get("context") if isinstance(event.get("context"), dict) else {}
    mid = str(ctx.get("open_message_id") or ctx.get("message_id") or "").strip()
    if mid:
        return mid
    return str(event.get("open_message_id") or event.get("message_id") or "").strip()


def _patch_review_card(message_id: str, card: dict[str, Any]) -> None:
    """回调回写可能被超时丢掉；再用 message patch 强制刷新群里那张卡。"""
    mid = (message_id or "").strip()
    if not mid:
        return
    try:
        from .agent import feishu_api

        feishu_api.patch_message(message_id=mid, content=card)
    except Exception as exc:
        _log.warning("patch review card failed mid=%s: %s", mid[:24], exc)


def handle_review_action(event: dict[str, Any], con=None) -> dict[str, Any]:
    """群里的通过 / 修改。没有负责人就不外发。"""
    action = event.get("action") if isinstance(event.get("action"), dict) else {}
    value = action.get("value") if isinstance(action, dict) else {}
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except Exception:
            value = {}
    if not isinstance(value, dict):
        value = {}
    operator = event.get("operator") if isinstance(event.get("operator"), dict) else {}
    by = str(operator.get("open_id") or "").strip()
    act = str(value.get("act") or "").strip()
    slug = str(value.get("slug") or "").strip()
    team = str(value.get("team") or "").strip()
    message_id = _review_message_id(event if isinstance(event, dict) else {})
    if not slug or not team:
        return {"toast": {"type": "error", "content": "这张卡缺了部门信息"}, "ok": False, "source": "card_action"}

    own = con is None
    if own:
        from . import db as dbmod

        con = dbmod.connect()
    try:
        saved = load_review(con, slug, team)
        body = saved.get("body") or ""
        status = saved.get("status") or "draft"
        if not body:
            return {
                "toast": {"type": "error", "content": "没找到这张卡的原稿"},
                "ok": False,
                "source": "card_action",
            }
        if act in {"edit", "save", "cancel"}:
            card = render_review_card(team=team, slug=slug, body=body, status=status)
            return _review_response("请到 Mesh 修改页改字", card, level="info")
        if act == "approve":
            # 外发放到后台，先把本卡回写成「已通过」，避免飞书 3s 超时丢状态。
            out = approve_review(con, slug, team, by=by, background_send=True)
            if own:
                con.commit()
            card = render_review_card(
                team=team,
                slug=slug,
                body=body,
                status="approved" if out.get("ok") else (saved.get("status") or "draft"),
            )
            _patch_review_card(message_id, card)
            if out.get("duplicate"):
                return _review_response("已经通过过了，没有再发一条", card, level="info")
            if out.get("sent"):
                return _review_response("已通过，对照卡已发测试接收人并同步到群", card)
            if out.get("ok"):
                return _review_response("已通过，但没有可发送的接收人/群", card, level="info")
            return _review_response(str(out.get("error") or "通过失败"), card, ok=False)
        card = render_review_card(team=team, slug=slug, body=body, status=status)
        return _review_response("没有这个操作", card, ok=False)
    finally:
        if own:
            con.close()


def render_plan_card(
    compare: dict[str, Any],
    *,
    team: str,
    slug: str,
    period_label: str = "",
) -> dict[str, Any] | None:
    blocks, _, _ = _linked_blocks(compare)
    picked = [block for block in blocks if block[0] == team]
    if not picked:
        return None
    _, people, companies = picked[0]
    lines = _value_plan_lines(team, list(people) + list(companies))
    if not lines:
        return None
    chunks: list[str] = []
    current: list[str] = []
    for line in lines:
        if line.startswith("**") and current:
            chunks.append("\n".join(current).strip())
            current = [line]
        else:
            current.append(line)
    if current:
        chunks.append("\n".join(current).strip())
    elements = [{"tag": "markdown", "content": chunk} for chunk in chunks if chunk]
    elements.append(
        {
            "tag": "markdown",
            "content": f"[打开这期预览](https://mesh.geekpark.ai/{slug}?preview=1)",
        }
    )
    return {
        "schema": "2.0",
        "config": {"wide_screen_mode": True, "update_multi": True},
        "header": {
            "template": "blue",
            "title": {"tag": "plain_text", "content": _address_team(team)[:40]},
            "subtitle": {"tag": "plain_text", "content": "CRM 能补上的"},
        },
        "body": {"elements": elements},
    }


def card_enabled() -> bool:
    raw = (os.environ.get("MESH_CRM_DEPT_CARD") or "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def render_notify_card(
    compare: dict[str, Any],
    *,
    slug: str,
    period_label: str = "",
) -> dict[str, Any] | None:
    """飞书卡片：部门分段，人名加粗，CRM 记录单独一行。"""
    blocks, people_n, company_n = _linked_blocks(compare)
    if not blocks:
        return None
    title = period_label or slug
    elements: list[dict[str, Any]] = [
        {
            "tag": "markdown",
            "content": f"{_count_phrase(people_n, company_n)}。每个人两份，先发你看。确认后再分别推给同事和思琪。",
        }
    ]
    for team, people, companies in blocks:
        elements.append({"tag": "hr"})
        elements.append({"tag": "markdown", "content": f"**{_team_label(team)}**"})
        shown = list(people[:8]) + list(companies[:6])
        for hit in shown:
            entry = _brief_lines(hit, team)
            if not entry:
                continue
            entry[0] = f"**{entry[0]}**"
            elements.append({"tag": "markdown", "content": "\n".join(entry).strip()})
        if len(people) > 8:
            elements.append({"tag": "markdown", "content": f"还有 {len(people) - 8} 人"})
        if len(companies) > 6:
            elements.append({"tag": "markdown", "content": f"还有 {len(companies) - 6} 家"})
    elements.append({"tag": "hr"})
    elements.append(
        {
            "tag": "markdown",
            "content": f"[打开这期预览](https://mesh.geekpark.ai/{slug}?preview=1)",
        }
    )
    return {
        "schema": "2.0",
        "config": {"wide_screen_mode": True, "update_multi": True},
        "header": {
            "template": "blue",
            "title": {"tag": "plain_text", "content": "海外联动"},
            "subtitle": {"tag": "plain_text", "content": title[:40]},
        },
        "body": {"elements": elements},
    }


def send_feishu_text(*, open_id: str, text: str) -> dict[str, Any]:
    from .agent import feishu_api

    return feishu_api.send_message(
        receive_id=open_id,
        receive_id_type="open_id",
        msg_type="text",
        content={"text": text},
    )


def send_feishu_card(*, open_id: str, card: dict[str, Any]) -> dict[str, Any]:
    from .agent import feishu_api

    return feishu_api.send_message(
        receive_id=open_id,
        receive_id_type="open_id",
        msg_type="interactive",
        content=card,
    )


def send_feishu_card_to_chat(*, chat_id: str, card: dict[str, Any]) -> dict[str, Any]:
    from .agent import feishu_api

    return feishu_api.send_message(
        receive_id=chat_id,
        receive_id_type="chat_id",
        msg_type="interactive",
        content=card,
    )


def _has_signal(compare: dict[str, Any]) -> bool:
    if compare.get("signal_count"):
        return True
    return bool(compare.get("hit_count"))


def _fingerprint(compare: dict[str, Any]) -> str:
    import hashlib

    teams_body: dict[str, Any] = {}
    for team, block in (compare.get("teams") or {}).items():
        mentioned = []
        for h in _linked_mentioned(block):
            progress = h.get("progress") if isinstance(h.get("progress"), dict) else {}
            facts = [
                {"text": note["text"], "kind": note["kind"], "day": note["day"]}
                for note in _valuable_notes(_progress_records(progress or {}))
            ]
            mentioned.append(
                {
                    "name": h.get("crm_name"),
                    "our_side": sorted({str(p).strip() for p in (h.get("our_side") or []) if str(p).strip()}),
                    "facts": facts,
                }
            )
        if mentioned:
            teams_body[team] = {"mentioned": mentioned}
    body = {"teams": teams_body}
    raw = json.dumps(body, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _notify_state(con, slug: str) -> str:
    con.execute(
        """CREATE TABLE IF NOT EXISTS crm_dept_notify_state(
             issue_slug TEXT PRIMARY KEY,
             fingerprint TEXT,
             sent_at TEXT
           )"""
    )
    row = con.execute(
        "SELECT fingerprint FROM crm_dept_notify_state WHERE issue_slug=?",
        (slug,),
    ).fetchone()
    return str(dict(row).get("fingerprint") or "") if row else ""


def _save_fingerprint(con, slug: str, fingerprint: str) -> None:
    _notify_state(con, slug)
    con.execute("DELETE FROM crm_dept_notify_state WHERE issue_slug=?", (slug,))
    con.execute(
        "INSERT INTO crm_dept_notify_state(issue_slug, fingerprint, sent_at) VALUES (?,?,?)",
        (slug, fingerprint, datetime.datetime.now().strftime("%Y-%m-%d %H:%M")),
    )


def notify_compare(
    compare: dict[str, Any],
    *,
    slug: str,
    period_label: str = "",
    con=None,
) -> dict[str, Any]:
    """新期上线/Preview 后：生成对照简报审核卡，先发群 + 测试接收人。"""
    if not enabled():
        return {"status": "skipped", "reason": "disabled"}
    if not _has_signal(compare):
        return {"status": "skipped", "reason": "no_hits"}
    fingerprint = _fingerprint(compare)
    if con is not None and _notify_state(con, slug) == fingerprint:
        return {"status": "skipped", "reason": "unchanged", "fingerprint": fingerprint}
    blocks, _, _ = _linked_blocks(compare)
    review_cards: list[dict[str, Any]] = []
    teams_sent: list[str] = []
    for team, _, _ in blocks:
        body = generate_sync_brief(
            compare, team=team, slug=slug, period_label=period_label
        )
        if not body.strip():
            continue
        if con is not None:
            try:
                save_review(con, slug, team, body, "draft")
            except Exception as exc:
                _log.warning("save review draft failed team=%s: %s", team, exc)
        review_cards.append(
            render_review_card(team=team, slug=slug, body=body, status="draft")
        )
        teams_sent.append(team)
    if not review_cards:
        return {"status": "skipped", "reason": "empty"}

    oids = notify_open_ids()
    chats = notify_chat_ids()
    sent: list[str] = []
    errors: list[str] = []

    for oid in oids:
        try:
            for card in review_cards:
                send_feishu_card(open_id=oid, card=card)
            sent.append(f"open:{oid}")
        except Exception as e:
            _log.warning("crm_dept_notify feishu open_id failed %s: %s", oid, e)
            errors.append(f"open:{oid}:{str(e)[:120]}")

    for chat_id in chats:
        try:
            for card in review_cards:
                send_feishu_card_to_chat(chat_id=chat_id, card=card)
            sent.append(f"chat:{chat_id}")
        except Exception as e:
            _log.warning("crm_dept_notify feishu chat failed %s: %s", chat_id, e)
            errors.append(f"chat:{chat_id}:{str(e)[:120]}")

    payload = {
        "recipients": sent,
        "teams": teams_sent,
        "hit_count": compare.get("hit_count"),
        "signal_count": compare.get("signal_count"),
    }
    if sent and not errors:
        if con is not None:
            _save_fingerprint(con, slug, fingerprint)
            try:
                con.commit()
            except Exception:
                pass
        return {"status": "sent", **payload}
    if sent and errors:
        if con is not None and sent:
            _save_fingerprint(con, slug, fingerprint)
            try:
                con.commit()
            except Exception:
                pass
        return {"status": "partial", "errors": errors, **payload}
    return {"status": "failed", "errors": errors or ["no_recipients"]}


def _trim_hit(h: dict) -> dict:
    return {
        "crm_kind": h.get("crm_kind"),
        "crm_name": h.get("crm_name"),
        "matched_as": h.get("matched_as"),
        "fact": h.get("fact"),
        "overseas": h.get("overseas") or "",
        "our_side": h.get("our_side") or [],
        "quote": str(h.get("quote") or "")[:120],
        "item_id": h.get("item_id"),
        "layer": "mentioned",
    }


def attach_to_draft(data: dict, compare: dict[str, Any]) -> dict:
    out = dict(data or {})
    out["_crm_dept_compare"] = {
        "team_count": compare.get("team_count") or 0,
        "hit_count": compare.get("hit_count") or 0,
        "signal_count": compare.get("signal_count") or 0,
        "counts": compare.get("counts") or {},
        "teams": {
            team: {
                "hit_count": block.get("hit_count") or 0,
                "hits": [_trim_hit(h) for h in (block.get("mentioned") or block.get("hits") or [])[:12]],
                "directions": [
                    {
                        "sector": d.get("sector"),
                        "quote": str(d.get("quote") or "")[:120],
                        "subjects": [
                            {"crm_kind": s.get("crm_kind"), "crm_name": s.get("crm_name"), "fact": s.get("fact")}
                            for s in (d.get("subjects") or [])[:4]
                        ],
                    }
                    for d in (block.get("directions") or [])[:6]
                ],
                "missing": [
                    {"name": g.get("name"), "quote": str(g.get("quote") or "")[:120]}
                    for g in (block.get("missing") or [])[:12]
                ],
                "sync": [
                    {"crm_name": s.get("crm_name"), "why": s.get("why"), "fact": s.get("fact")}
                    for s in (block.get("sync") or [])[:6]
                ],
            }
            for team, block in (compare.get("teams") or {}).items()
        },
    }
    return out


def run_for_issue(
    con,
    *,
    slug: str,
    issue_id: int,
    period_label: str = "",
    draft: dict | None = None,
    notify: bool = True,
    classify_watch: Callable[[str], dict] | None = None,
) -> dict[str, Any]:
    """对照 + 可选通知；失败由调用方吞掉，不阻断 Preview。"""
    from . import notion_crm

    try:
        notion_crm.ensure_crm_schema(con)
    except Exception:
        pass
    compare = compare_issue_items(con, issue_id, classify_watch=classify_watch)
    notify_out: dict[str, Any] = {"status": "skipped", "reason": "notify_false"}
    if notify:
        notify_out = notify_compare(compare, slug=slug, period_label=period_label, con=con)
    draft_out = attach_to_draft(draft, compare) if isinstance(draft, dict) else None
    return {
        "compare": compare,
        "notify": notify_out,
        "draft": draft_out,
        "summary": {
            "team_count": compare.get("team_count") or 0,
            "hit_count": compare.get("hit_count") or 0,
            "signal_count": compare.get("signal_count") or 0,
            "counts": compare.get("counts") or {},
            "notify": notify_out.get("status"),
        },
    }


def patch_draft_sidecar(con, issue_id: int, compare: dict[str, Any]) -> None:
    """把对照结果写回 draft_json sidecar（若草稿可解析）。"""
    col = "draft_json"
    try:
        from .publish_lane import edit_json_column

        col = edit_json_column()
    except Exception:
        col = "draft_json"
    row = con.execute(f"SELECT {col} AS j FROM issues WHERE id=?", (int(issue_id),)).fetchone()
    if not row:
        return
    try:
        data = json.loads(row["j"] or "{}")
    except (TypeError, ValueError, json.JSONDecodeError):
        return
    if not isinstance(data, dict):
        return
    data = attach_to_draft(data, compare)
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    try:
        from .publish_lane import write_draft_json

        write_draft_json(
            con,
            int(issue_id),
            json.dumps(data, ensure_ascii=False),
            stamp,
        )
    except Exception:
        con.execute(
            f"UPDATE issues SET {col}=? WHERE id=?",
            (json.dumps(data, ensure_ascii=False), int(issue_id)),
        )
