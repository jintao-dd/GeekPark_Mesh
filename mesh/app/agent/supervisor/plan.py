"""MeshSupervisor planner — one LLM owns tool choice and task split."""
from __future__ import annotations

import json
import logging
import re
from typing import Any

from .types import DEFAULT_BUDGET, PlanStep, TaskGraph
from .workers import resolve_worker

log = logging.getLogger("uvicorn.error")

ALLOWED_READ_TOOLS = frozenset(
    {
        "ask.published",
        "ask.relations_summary",
        "context.list_issues",
        "crm.search",
        "feishu.search",
        "feishu.doc.get",
        "feishu.calendar.list",
        "feishu.calendar.propose",
        "feishu.discuss.summary",
    }
)

ALLOWED_WRITE_TOOLS = frozenset(
    {
        "feishu.doc.create",
        "feishu.calendar.create",
        "feishu.im.send",
    }
)

# 用户明确要日程/忙闲才放行日历工具；否则硬剥离（不靠 Prompt）
_CALENDAR_ASK_RE = re.compile(
    r"(日程|日历|会议|忙不忙|空闲|有空|约(?:个|一)?时间|几点开|排期|availability)",
    re.I,
)

# 纯情绪/寒暄且无查事实意图 → 硬闸 speak，挡住 llm_error fallback 与 ensure_* 扳回 work
_PURE_SPEAK_RE = re.compile(
    r"^(?:"
    r"[？?！!。.，,\s嗯哈呵哎]+|"
    r"(?:哈哈|呵呵|嘿嘿|嗯嗯|哦哦|好吧|好的|收到|谢谢|拜拜)+|"
    r"(?:今天)?(?:好累(?:啊|呀)?|好烦(?:啊|呀)?|不想上班(?:了)?|累死了|烦死了)"
    r")$",
    re.I,
)
_FACT_SEEK_RE = re.compile(
    r"(相关|周报|谁|什么|多少|最新|沟通|项目|进度|待办|执行|公司|团队|有没有|哪些)",
    re.I,
)


def looks_like_pure_speak(user_text: str) -> bool:
    """短句纯情绪/寒暄：无事实检索意图。"""
    q = (user_text or "").strip()
    if not q or len(q) > 36:
        return False
    if _FACT_SEEK_RE.search(q):
        return False
    return bool(_PURE_SPEAK_RE.match(q))

# 用户明确要硅谷/对外人脉才放行 crm.search；否则硬剥离
# （会话里残留人名时 Planner 爱顺手加 CRM，把「商业化该关注」答成 CRM 名单）
# 注：此正则仅作遗留 helper；选源以 planner prompt + crm_evidence_hint 软提示为准，不再硬剥离。
_CRM_ASK_RE = re.compile(
    r"(硅谷|CRM|人脉库|对外人脉|创业者库|Notion\s*CRM|思琪侧|海外\s*BD|\bBD\b|湾区)",
    re.I,
)

# 证据提示（软信号，只写入工作记忆，不硬改 steps）：本问像对外库检索
_CRM_EVIDENCE_HINT_RE = re.compile(
    r"(创业者|创始人|初创|融资|[A-C]轮|种子轮|Series\s*[A-C]|"
    r"出海|人脉库|人脉|CRM|硅谷|湾区|Notion|"
    r"找(?:出|到)?\s*\d*\s*个?.{0,16}(?:公司|创业|创始)|"
    r"(?:公司|初创).{0,24}(?:新加坡|旧金山|湾区|硅谷))",
    re.I,
)
# 纯周报队内集合：有此且无对外库强信号时，不注入 CRM 提示
_WEEKLY_SET_HINT_RE = re.compile(
    r"(共同关注|都关注|都接触|同时出现|跨团队|跨部门|交集|差集|"
    r"接触了但.+还没|还没接触)",
    re.I,
)

# 问句带内部队/周报视角 → 人脉题补 CRM 时尽量保留/补上周报分栏
_TEAM_FACE_RE = re.compile(
    r"(编辑部|团队|周报|其它队|其他团队|各部门|跨队|各队)",
    re.I,
)

# 用户明确问组织花名册/有谁才放行 directory；「关注的人或事」不要变成通讯录点名
_ORG_ROSTER_ASK_RE = re.compile(
    r"(有谁|都有谁|谁在|几个人|成员名单|通讯录|花名册|组织架构|编制|都有哪些人)",
    re.I,
)

# 用户明确要飞书现场（文档/群消息/知识库）才放行 research 类 feishu；周报主问不扩飞书
_FEISHU_LIVE_ASK_RE = re.compile(
    r"(飞书\s*(?:文档|群|消息|知识库|wiki|云文档)|云文档|知识库|群消息|聊天记录|飞书里|飞书上|wiki)",
    re.I,
)

# 「作为商业化的你 / 做为编辑部视角」→ 本轮回答视角（可与提问者主队不同）
_ACTING_TEAM_RE = re.compile(
    r"(?:作|做)为(?:一个|一名)?(?P<label>[\u4e00-\u9fffA-Za-z0-9 ·/]{2,24}?)"
    r"(?:团队|部)?"
    r"(?:的你|的角度|视角|身份|来看|来说|来讲|该关注)",
    re.I,
)


def user_asks_calendar(user_text: str) -> bool:
    return bool(_CALENDAR_ASK_RE.search(user_text or ""))


def user_asks_crm(user_text: str) -> bool:
    return bool(_CRM_ASK_RE.search(user_text or ""))


# 公司内部总览/各队跟进：收紧 CRM 误触（「我们公司」≠ 对外创业者库）
_ORG_INTERNAL_OVERVIEW_RE = re.compile(
    r"(我们公司|整个公司|全公司|公司里|公司层面|公司内部|"
    r"公司最近|公司发生|本公司|"
    r"各队.{0,12}在跟|各部门.{0,12}在跟|谁在跟什么)",
    re.I,
)


def crm_evidence_hint(user_text: str) -> bool:
    """人脉/创业者库证据信号：工作记忆软提示 + ensure_crm_evidence_steps 补全共用。"""
    q = user_text or ""
    if not _CRM_EVIDENCE_HINT_RE.search(q):
        return False
    if _WEEKLY_SET_HINT_RE.search(q) and not re.search(
        r"(创业者|初创|融资|CRM|人脉库|硅谷|出海)", q, re.I
    ):
        return False
    # 收紧：内部公司总览无对外库强信号时，不注入 CRM
    if _ORG_INTERNAL_OVERVIEW_RE.search(q) and not re.search(
        r"(创业者|初创|融资|CRM|人脉库|硅谷|出海|湾区|Notion)", q, re.I
    ):
        return False
    return True


def user_asks_org_roster(user_text: str) -> bool:
    return bool(_ORG_ROSTER_ASK_RE.search(user_text or ""))


def user_asks_feishu_live(user_text: str) -> bool:
    return bool(_FEISHU_LIVE_ASK_RE.search(user_text or ""))


def parse_acting_team(user_text: str) -> str:
    """用户指定本轮回答视角队名；解析失败返回空串。不改 identity.primary_team。"""
    m = _ACTING_TEAM_RE.search(user_text or "")
    if not m:
        return ""
    label = str(m.group("label") or "").strip(" 的地得")
    if not label:
        return ""
    try:
        from ... import db

        for cand in (label, label + "团队", label.rstrip("团队") + "团队"):
            hit = db.normalize_team(cand)
            if hit:
                return hit
    except Exception:
        pass
    return ""


_VALID_RETRIEVE_SCOPES = frozenset(
    {"team", "company", "entity", "followup", "self"}
)


def normalize_retrieve_scope(raw: Any) -> str:
    s = str(raw or "").strip().lower()
    if s in _VALID_RETRIEVE_SCOPES:
        return s
    return ""


def sticky_self_retrieve_scope(user_text: str, retrieve_scope: str) -> str:
    """问句显式「和我相关」时钉 self，避免 planner 误成 company/CRM 主视角。"""
    from .workers import _SELF_SCOPE_RE

    q = (user_text or "").strip()
    if q and _SELF_SCOPE_RE.search(q):
        return "self"
    return (retrieve_scope or "").strip().lower() or retrieve_scope


def ensure_self_ask_steps(
    steps: list[PlanStep], *, retrieve_scope: str, user_text: str
) -> tuple[list[PlanStep], dict[str, Any]]:
    """retrieve_scope=self 时必须有 ask.published，钉本人周报，不能只跑 CRM。"""
    info: dict[str, Any] = {"ask_ensured": False}
    if (retrieve_scope or "").strip().lower() != "self":
        return list(steps or []), info
    out = list(steps or [])
    tools = {(s.tool or "").strip() for s in out}
    if "ask.published" in tools or "ask.relations_summary" in tools:
        # 给已有 ask 步骤钉上 retrieve_scope=self
        for s in out:
            if (s.tool or "").strip() in ("ask.published", "ask.relations_summary"):
                args = dict(s.args or {})
                args["retrieve_scope"] = "self"
                s.args = args
        return out, info
    q = (user_text or "").strip()[:160] or "和我相关"
    sid = "ask_self"
    used = {s.id for s in out}
    if sid in used:
        sid = "ask_self_1"
    out.insert(
        0,
        PlanStep(
            id=sid,
            worker=resolve_worker("ask.published", {"query": q, "retrieve_scope": "self"}),
            tool="ask.published",
            args={"query": q, "retrieve_scope": "self"},
            parallel_group="evidence",
        ),
    )
    info["ask_ensured"] = True
    log.info("planner ensured ask.published for retrieve_scope=self q=%s", q[:80])
    return out, info


def normalize_need_urls(raw: Any) -> bool:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)):
        return bool(raw)
    s = str(raw or "").strip().lower()
    return s in ("1", "true", "yes", "y")


def normalize_need_source_record(raw: Any) -> bool:
    """用户要原始沟通/纪要全文时为 true。"""
    return normalize_need_urls(raw)


def _fallback_retrieve_scope(
    user_text: str, *, has_resolved: bool
) -> str:
    """DEBT：planner 未给 retrieve_scope 时的最小回退（沿用既有 person_scope）。"""
    from .workers import _ask_person_scope

    ps = _ask_person_scope(user_text or "", has_resolved=has_resolved)
    if ps == "team":
        return "team"
    if ps == "self":
        return "self"
    if ps == "named":
        return "entity"
    return "company"


def stamp_intent_on_steps(
    steps: list[PlanStep],
    *,
    retrieve_scope: str,
    need_urls: bool,
    need_source_record: bool = False,
) -> list[PlanStep]:
    """把图级意图写进 ask.* / crm 步骤 args，供 workers 只认字段。"""
    out: list[PlanStep] = []
    for s in steps or []:
        tool = (s.tool or "").strip()
        if tool.startswith("ask.") or tool == "crm.search":
            args = dict(s.args or {})
            if retrieve_scope:
                args["retrieve_scope"] = retrieve_scope
            args["need_urls"] = bool(need_urls)
            # 要原文时一并要链接；沟通类 ask 带上源记录展开开关
            if need_source_record and tool.startswith("ask."):
                args["need_source_record"] = True
                args["need_urls"] = True
            elif "need_source_record" not in args:
                args["need_source_record"] = False
            s.args = args
        out.append(s)
    return out



def _is_calendar_step(step: PlanStep) -> bool:
    tool = (step.tool or "").strip()
    if tool.startswith("feishu.calendar"):
        return True
    if tool == "feishu.search":
        rt = str((step.args or {}).get("resource_type") or "").strip().lower()
        return rt == "calendar"
    return False


def strip_calendar_unless_asked(steps: list[PlanStep], user_text: str) -> list[PlanStep]:
    """DEBT(安全约束)：进展/周报类计划里丢掉日历步骤；用户明确问日程则保留。

    意图应以 planner 字段为准；此处仅防日历工具误扩，禁止加新问法分支。
    """
    if not steps or user_asks_calendar(user_text):
        return list(steps or [])
    kept = [s for s in steps if not _is_calendar_step(s)]
    if len(kept) == len(steps):
        return kept
    ids = {s.id for s in kept}
    for s in kept:
        s.depends_on = [d for d in (s.depends_on or []) if d in ids and d != s.id]
    log.info(
        "planner stripped calendar steps (user did not ask schedule) kept=%s dropped=%s",
        len(kept),
        len(steps) - len(kept),
    )
    return kept


def _infer_crm_ensure_mode(user_text: str) -> str:
    """人脉证据补全时的 mode 兜底：有队视角+接触 → cross；公司/初创 → company；其余 auto。"""
    q = user_text or ""
    if re.search(r"(交叉|对照|两边|CRM.*周报|周报.*CRM|人脉库.*周报)", q, re.I):
        return "cross"
    if _TEAM_FACE_RE.search(q) and re.search(r"(接触|跟进|沟通过|对接|见面)", q):
        return "cross"
    # 收紧：勿把「我们公司/整个公司」组织指代当成 CRM 公司档案
    if _ORG_INTERNAL_OVERVIEW_RE.search(q):
        return "auto"
    if re.search(r"(公司|初创|融资|[A-C]轮|Series\s*[A-C])", q, re.I):
        return "company"
    return "auto"


def strip_crm_for_company_internal(
    steps: list[PlanStep], *, retrieve_scope: str, user_text: str
) -> list[PlanStep]:
    """宽召回策略：不再剥 crm.search。
    多源材料进池，相关度由准入/成文判断；禁止在选源阶段按 company 字段砍 CRM。
    """
    _ = (retrieve_scope, user_text)
    return list(steps or [])


def _internal_colleague_names(
    resolved_people: list[Any] | None, user_text: str
) -> list[str]:
    """花名册/通讯录同事名（已解析优先；否则从问句 resolve）。"""
    from .. import person_resolve as pr

    out: list[str] = []
    seen: set[str] = set()

    def _add(name: str) -> None:
        n = (name or "").strip()
        if not n or n in seen:
            return
        if not pr.filter_known_people([n]):
            return
        seen.add(n)
        out.append(n)

    for h in resolved_people or []:
        if isinstance(h, dict):
            _add(str(h.get("canonical") or h.get("name") or ""))
        else:
            _add(str(getattr(h, "canonical", "") or getattr(h, "name", "") or ""))
    if out:
        return out[:8]
    try:
        res = pr.resolve_people_in_text(user_text or "")
        hits = list(getattr(res, "hits", None) or [])
    except Exception:
        hits = []
    for h in hits:
        if isinstance(h, dict):
            _add(str(h.get("canonical") or h.get("name") or ""))
        else:
            _add(str(getattr(h, "canonical", "") or getattr(h, "name", "") or ""))
    return out[:8]


def ensure_feishu_for_source_record(
    steps: list[PlanStep],
    user_text: str,
    *,
    need_source_record: bool,
) -> tuple[list[PlanStep], dict[str, Any]]:
    """要原始记录/地址时，若计划缺飞书 doc/wiki 现搜则补一条 wiki 检索。

    周报表「原始记录」常只有标题无 URL；ask.published 挂不上链时靠飞书现搜补地址。
    """
    info: dict[str, Any] = {"feishu_ensured": False}
    out = list(steps or [])
    if not need_source_record:
        return out, info
    if any(_is_feishu_research_step(s) for s in out):
        return out, info
    q = (user_text or "").strip()[:160]
    if not q:
        return out, info
    used = {s.id for s in out}
    sid = "fs_src_rec"
    if sid in used:
        sid = "fs_src_rec_1"
    args = {"query": q, "resource_type": "wiki", "max_results": 5}
    out.append(
        PlanStep(
            id=sid,
            worker=resolve_worker("feishu.search", args),
            tool="feishu.search",
            args=args,
            parallel_group="evidence",
        ),
    )
    info["feishu_ensured"] = True
    log.info("planner ensured feishu.search wiki for source_record q=%s", q[:80])
    return out, info


def ensure_ask_for_resolved_colleagues(
    steps: list[PlanStep],
    user_text: str,
    *,
    resolved_people: list[Any] | None = None,
) -> tuple[list[PlanStep], dict[str, Any]]:
    """内部同事已点名且计划缺 ask.published 时补周报检索。

    典型误规划：「连冉和 Mike 的沟通」只跑 crm.search——我方沟通人在周报/条目侧，
    CRM 空或噪声不应结案。有 CRM 时并行补 ask；无 CRM 但已点名同事且无任何 ask 也补。
    """
    info: dict[str, Any] = {"ask_ensured": False, "colleagues": []}
    out = list(steps or [])
    tools = {(s.tool or "").strip() for s in out}
    if "ask.published" in tools or "ask.relations_summary" in tools:
        return out, info
    colleagues = _internal_colleague_names(resolved_people, user_text)
    if not colleagues:
        return out, info
    info["colleagues"] = list(colleagues)
    # 已有其它检索且完全没碰 CRM：信任 planner（如纯 directory）
    has_other = any(
        t.startswith("feishu.") or t.startswith("ask.") or t == "context.list_issues"
        for t in tools
    )
    if "crm.search" not in tools and has_other:
        return out, info
    q = (user_text or "").strip()[:160] or "、".join(colleagues)
    sid = "ask_colleague"
    used = {s.id for s in out}
    if sid in used:
        sid = "ask_colleague_1"
    out.insert(
        0,
        PlanStep(
            id=sid,
            worker=resolve_worker("ask.published", {"query": q}),
            tool="ask.published",
            args={"query": q},
            parallel_group="evidence",
        ),
    )
    info["ask_ensured"] = True
    log.info(
        "planner ensured ask.published for colleagues=%s q=%s",
        ",".join(colleagues[:4]),
        q[:80],
    )
    return out, info


def ensure_crm_evidence_steps(
    steps: list[PlanStep], user_text: str
) -> tuple[list[PlanStep], dict[str, Any]]:
    """DEBT(证据安全网)：crm_evidence_hint 为真但计划缺 crm.search 时强制补一条。

    覆盖 planner 漏选人脉库的情况（推送/私聊同路径）。
    长期应由 retrieve_scope + planner 选源取代问句 hint；此处禁止继续加词。
    - 不碰 hint=False 的内部周报题（如跨队提「设计」）。
    - 带队/周报视角时，若缺 ask.published 也补一条作分栏（stats 除外）。
    """
    info: dict[str, Any] = {"crm_ensured": False, "ask_ensured": False, "mode": ""}
    out = list(steps or [])
    q = (user_text or "").strip()
    if not q or not crm_evidence_hint(q):
        return out, info

    tools = {(s.tool or "").strip() for s in out}
    used_ids = {s.id for s in out}

    if "crm.search" not in tools:
        mode = _infer_crm_ensure_mode(q)
        info["mode"] = mode
        sid = "crm_ensured"
        if sid in used_ids:
            sid = "crm_ensured_1"
        args: dict[str, Any] = {"query": q[:160], "mode": mode}
        if mode == "cross":
            args["cross_op"] = "both"
            # 公司/初创属性题按公司对齐；纯找人仍用人
            args["entity_kind"] = (
                "company"
                if re.search(r"(公司|初创|融资|[A-C]轮|Series)", q, re.I)
                else "person"
            )
        out.insert(
            0,
            PlanStep(
                id=sid,
                worker=resolve_worker("crm.search", args),
                tool="crm.search",
                args=args,
                parallel_group="evidence",
            ),
        )
        info["crm_ensured"] = True
        used_ids.add(sid)
        log.info("planner ensured crm.search mode=%s q=%s", mode, q[:80])

    crm_modes = {
        str((s.args or {}).get("mode") or "").strip().lower()
        for s in out
        if (s.tool or "").strip() == "crm.search"
    }
    tools = {(s.tool or "").strip() for s in out}
    # 队/周报视角 + 人脉题：需要周报分栏；stats 计数题不灌周报
    if (
        _TEAM_FACE_RE.search(q)
        and "stats" not in crm_modes
        and "ask.published" not in tools
        and "ask.relations_summary" not in tools
    ):
        sid = "ask_ensured"
        if sid in used_ids:
            sid = "ask_ensured_1"
        args = {"query": q[:160]}
        out.append(
            PlanStep(
                id=sid,
                worker=resolve_worker("ask.published", args),
                tool="ask.published",
                args=args,
                parallel_group="evidence",
            )
        )
        info["ask_ensured"] = True
        log.info("planner ensured ask.published for team-face CRM q=%s", q[:80])

    return out, info


def normalize_crm_steps(steps: list[PlanStep]) -> list[PlanStep]:
    """信任 planner 给的 crm.search 决策，只做安全约束，不做正则意图判定。

    DEBT：stats 剥周报 / cross 子字段兜底仍留作安全网，禁止加新问法分支。
    - stats 步骤旁边的 ask.published/relations_summary 去掉，防脚注把计数混成周报；
    - cross 保留 ask.published（周报分栏），供成文写跨线重叠；脚注仍按 tier 分栏；
    - 缺 mode 时保底为 auto；stats/cross 缺子字段时兜底（safety，不是意图识别）。
    """
    if not steps:
        return list(steps or [])

    crm_modes = {
        str((s.args or {}).get("mode") or "").strip().lower()
        for s in steps
        if (s.tool or "").strip() == "crm.search"
    }
    # 仅 stats 剥周报步骤；cross 需要周报上下文，保留分栏
    strip_ask = "stats" in crm_modes

    kept: list[PlanStep] = []
    for s in steps:
        tool = (s.tool or "").strip()
        if strip_ask and tool in ("ask.published", "ask.relations_summary"):
            continue
        if tool == "crm.search":
            args = dict(s.args or {})
            mode = str(args.get("mode") or "auto").strip().lower()
            if mode not in ("auto", "person", "company", "recent", "take", "stats", "cross"):
                mode = "auto"
            args["mode"] = mode
            # 子字段兜底：planner 没给时才补，且下游 search_crm 仍会再兜一层
            if mode == "cross":
                args.setdefault("cross_op", "both")
                args.setdefault("entity_kind", "person")
            # 召回偏宽：CRM 步骤至少 24 条候选，留给成文判断
            try:
                args["limit"] = max(int(args.get("limit") or 0), 24)
            except (TypeError, ValueError):
                args["limit"] = 24
            s.args = args
        kept.append(s)

    if len(kept) != len(steps):
        ids = {s.id for s in kept}
        for s in kept:
            s.depends_on = [d for d in (s.depends_on or []) if d in ids and d != s.id]
        log.info(
            "planner normalized crm steps (dropped ask for stats footnotes) kept=%s dropped=%s modes=%s",
            len(kept),
            len(steps) - len(kept),
            sorted(str(m or "auto") for m in crm_modes),
        )
    return kept


def _is_directory_step(step: PlanStep) -> bool:
    if (step.tool or "").strip() != "feishu.search":
        return False
    rt = str((step.args or {}).get("resource_type") or "").strip().lower()
    return rt in ("directory", "member", "user")


def strip_directory_unless_roster_asked(
    steps: list[PlanStep], user_text: str
) -> list[PlanStep]:
    """DEBT(安全约束)：「关注的人或事」不要变成通讯录点名；显式花名册才保留 directory。

    禁止继续加问法表；roster 意图应逐步收到 retrieve_scope=team + planner 选 directory。
    """
    if not steps or user_asks_org_roster(user_text):
        return list(steps or [])
    # 角色扮演「该关注什么」时尤其要剥 directory
    if not parse_acting_team(user_text) and not re.search(
        r"关注的?(人|事|人或事|线索|选题)", user_text or ""
    ):
        return list(steps or [])
    kept = [s for s in steps if not _is_directory_step(s)]
    if len(kept) == len(steps):
        return kept
    ids = {s.id for s in kept}
    for s in kept:
        s.depends_on = [d for d in (s.depends_on or []) if d in ids and d != s.id]
    log.info(
        "planner stripped directory steps (not a roster ask) kept=%s dropped=%s",
        len(kept),
        len(steps) - len(kept),
    )
    return kept


def _is_feishu_research_step(step: PlanStep) -> bool:
    """文档/消息/wiki 等现场检索；directory/member/calendar 由各自 strip 处理。"""
    tool = (step.tool or "").strip()
    if tool in ("feishu.doc.get", "feishu.discuss.summary"):
        return True
    if tool != "feishu.search":
        return False
    rt = str((step.args or {}).get("resource_type") or "").strip().lower()
    if rt in ("directory", "member", "user", "calendar"):
        return False
    return True


def strip_feishu_unless_live_asked(
    steps: list[PlanStep],
    user_text: str,
    *,
    keep_for_source_record: bool = False,
) -> list[PlanStep]:
    """DEBT(安全约束)：已有周报主步骤时，非显式问飞书现场则丢掉 doc/wiki/message 扩检。

    need_source_record 时保留：源表常仅有妙记标题无 URL，需飞书现搜补地址。
    """
    if not steps or user_asks_feishu_live(user_text) or keep_for_source_record:
        return list(steps or [])
    has_ask = any(
        (s.tool or "").strip() in ("ask.published", "ask.relations_summary")
        for s in steps
    )
    if not has_ask:
        return list(steps or [])
    kept = [s for s in steps if not _is_feishu_research_step(s)]
    if len(kept) == len(steps):
        return kept
    ids = {s.id for s in kept}
    for s in kept:
        s.depends_on = [d for d in (s.depends_on or []) if d in ids and d != s.id]
    log.info(
        "planner stripped feishu research steps (weekly ask, not live-asked) kept=%s dropped=%s",
        len(kept),
        len(steps) - len(kept),
    )
    return kept


_PLANNER_SYSTEM = """你是 MeshSupervisor（全局掌控 Agent）。只规划与派工，不对用户说话，不做公司事实断言。

根据用户目标、工作记忆、公司先验，输出一个 JSON：

{
  "mode": "speak|work|prepare_write|confirm_write|cancel_write|refuse",
  "band": "simple|ordinary|medium|complex",
  "goal": "一句话目标",
  "retrieve_scope": "team|company|entity|followup|self",
  "need_urls": false,
  "need_source_record": false,
  "speak_hint": "仅 mode=speak 时可选提示",
  "refuse_text": "仅 mode=refuse",
  "write_tool": "仅 prepare_write：feishu.doc.create|feishu.calendar.create|feishu.im.send",
  "write_args": {},
  "steps": [
    {
      "id": "s1",
      "tool": "feishu.search|ask.published|...",
      "args": {},
      "depends_on": [],
      "parallel_group": "",
      "optional": false
    }
  ]
}

结构化意图（必须填，下游只认字段）：
- retrieve_scope：
  · team — 显式「我们团队/部门/组/花名册」或组织指代；可灌主队、扩队友
  · company — 极客公园**内部**公司级问（全公司近期大事、各队谁在跟什么、跨队总览、
    对外成稿/英文站/全员选题等）；不灌主队、**不限提问者主队**
  · entity — 点名公司/产品/人名追问（含「那X呢」有明确对象）
  · followup — 短追问承接上轮结构（详细一点/还有吗），对象靠会话不靠主队
  · self — 「和我相关/我这边」；只钉提问者本人
- need_urls：用户要可点链接/转发/完整 URL 时为 true，否则 false
- need_source_record：用户要**原始沟通/纪要全文/原始上下文/妙记或文档正文/原始记录地址或链接**时为 true
  （主步骤 ask.published 会挂源记录字段；源表常只有标题无 URL）；
  只要周报要点/谁谈过时为 false。为 true 时系统会同时打开 need_urls，并保留/补飞书 wiki 现搜。
- 「我们」歧义（务必分清）：
  · 组织指代（我们团队有谁/我们组进展）→ retrieve_scope=team
  · 公司对外成稿（我们发了什么文章/英文站发稿）→ company，不是 team
  · **我们公司 / 整个公司 / 公司里谁在跟** → company（内部总览），不是 team，也不是 CRM
  · 本队进展（我们最近在推进什么选题且指向本队）→ team
  · 不要把「我们」一律绑提问者主队
- **本人视角（硬）**：
  · 「和我相关 / 我这边 / 关于我」→ retrieve_scope=self，**主步骤必须 ask.published**（钉提问者本人）。
  · 用户收窄「只说/只发和我相关」「只要我执行的」→ 仍 retrieve_scope=self；成文侧只保留点名本人/派给本人的条目。
  · 若同时问与某人交叉（如「有多少和思琪交叉」）→ 可并行 crm.search（mode=cross 或点名该人），
    **禁止**用思琪侧近期沟通全库顶替「和我相关」主答；先答本人周报有没有，再答交叉。
  · 复合句「我是谁 + 查事」→ mode=work 查事，不要当成纯身份闲聊。
- 范围澄清续问（工作记忆有「上一问」时）：
  · 若本问只是把范围扩成全公司/整个公司（承接上一问），retrieve_scope=company；
    ask.published 的 args.query **必须带上上一问主题重写**
    （如「上一问主题 + 全公司各队周报汇总」），禁止只用「整个公司」碎片去检索。

可用源（按意图选用，不要混成一个假事实源）：
- crm.search：硅谷对外人脉/BD 底库。
  **证据层级**：Takes = 沟通详情与跟进判断主源（最完整，含页面跟进记录）；
  Interactions = 轻量事件索引（往往不全，勿当沟通全集）；People/Companies = 档案。
  内部同事通讯录不是这个源。
  **按证据需要选用，不要等用户点名「硅谷/CRM」才查。**
  下列语义 → 主源用 crm.search（可并行一条 ask.published 作周报分栏补充）：
    · 找创业者/创始人/人脉、列 N 个对外联系人；
    · 找初创公司/融资轮次/赛道/地点（如新加坡、湾区）等库内档案属性；
    · 硅谷/海外 BD/思琪侧对外沟通、沟通详情、Takes 判断。
  下列语义 → 不要灌 CRM：
    · 内部同事进展、周报两队/多队的关注交集差集、组织花名册、「该关注什么」按队视角；
    · **极客公园内部总览**（公司最近重要事、整个公司、公司里谁在跟什么、各队跟进地图）
      → 只用 ask.published 汇总各队周报；禁止 crm.search mode=recent 顶替。
  你（planner）自己判断意图，在 args 里给结构化字段，不要指望下游再猜：
    args.query：解析后的全名或原问句。
    args.mode：auto|person|company|recent|take|stats|cross —— 你按语义选：
      · 计数/规模/一共多少人、多少家公司 → stats；
      · 与周报/其它团队对照、是否重叠、谁也在接触同一批人、撞车 → cross；
      · **「最新/最近一条沟通/近期沟通」**（硅谷/人脉库侧）→ **必须 mode=recent**；
        args.query 可短（甚至空），不要塞「硅谷」当唯一检索词去 LIKE 筛掉新 Take；
      · **对外**沟通详情/最近跟进/见了谁（思琪侧/硅谷 BD/人脉库对象）→ take 或 recent；
      · **内部同事**作为我方沟通人/对接人的沟通记录（如「某同事和某某的沟通」）→
        **主源 ask.published**（周报过闸条目含填报人/我方沟通人）；可并行 crm.search 作分栏，
        禁止只跑 CRM 后用「CRM 没命中」结案；
      · 其余找人/找公司 → person|company 或 auto。
    点名对外联系人时 args.query 用库内常见写法（Ted / Teddy 等短称都可）；不要只留地标词。
    mode=stats 时给 args.metric：people_archive|people_touched|companies|takes。
      people_touched = 按 Takes 去重（排除尚未联系），不是 Interactions。
    mode=cross 时给 args.cross_op：both|crm_only|weekly_only，并给 args.entity_kind：person|company。
      （cross = 底库 CRM × 国内各队周报；周报里已进刊的硅谷 CRM 切片会被系统排除，避免假重叠。
      both=底库有且国内队周报也提过。）
      cross 只用于「硅谷 CRM × 已上线周报」的对照；**不要**把「多个团队/跨团队/跨部门同时出现」这类
      周报内部跨队统计判成 cross——那走 ask.published，系统会做确定性的跨队集合运算。
      **同理**：两个周报团队之间的差集/交集（如「A 团队接触了、但 B 团队还没接触」「A 和 B 都接触过的公司」）
      也是周报内部集合运算 → 只用 ask.published（系统按队名做 diff/intersect），不要走 crm.search。
      「硅谷 BD 团队」是周报团队名，问句里出现它**不等于**要查硅谷 CRM 底库。
  禁止用 LIKE 搜到的几条名单冒充「总数」。
- ask.published：已上线周报事实（当期交过并过闸的切片，不是对外人脉全集）。
- feishu.search：飞书现场。必须带 resource_type（group|member|user|directory|doc|message|calendar|wiki|folder）。
  directory 的 keyword 用队名/部门名/姓名，或提问者团队（工作记忆里有）；系统按飞书树展开子部门。列组织不要改去空转周报。
  member 必须 depends_on 列群步骤；user 仅在已知 open_id 时使用。
- feishu.calendar.* / feishu.doc.* / feishu.discuss.summary：日历、文档、讨论。

规划原则：
0a) **先懂意图，再分直接答 vs 要查**：读整句真实要办的事（可多问合一）。语气急/怼/骂不改变意图，禁止因语气改成 speak/闲聊或拒答。
   · 身份确认（我是谁）本身可不查库，但同句若还有「和我相关/交叉/进展」等 → mode=work，必须规划检索，不要只当身份闲聊。
   · 纯情绪/寒暄/吐槽且无查事实意图（表达累、不想上班、嗯嗯、哈哈）→ mode=speak，steps 空；
     **禁止**借机刷本人周报待办清单。
   · 能直接答的不要空跑工具；要事实/名单/交叉/进展的必须 work + 选对源。
0) **召回偏宽（所有问法）**：宁可多给相关证据与上下文，相关性交给成文模型判断。
   args.query 用短而可检索的种子词（人名/公司/赛道词），不要把一长串「A / B / C / D」标签串当唯一查询；
   CRM 步骤 limit 偏大（≥16）；需要时并行 ask.published 作分栏，不要因怕噪声而少查。
1) 需要查数、多源、关联、组织、对外人脉 → mode=work。按意图选源，禁止假设固定问法。
2) 工作记忆里已有具体同事（全名）时：即使问看法/建议，也必须 mode=work，先用这些全名走 ask.published（必要时 directory）；
   不要因为会话残留人名就默认灌 CRM。但若本问本身是找创业者/公司/轮次/出海人脉，主源仍用 crm.search。
3) 组织归属（某组算不算某队、我们团队有谁）→ feishu.search directory；默认「我们团队」按提问者 Mesh 业务队；
   若用户说「作为/做为某队的你」则本轮按该视角队理解，不要用提问者主队同事名单顶替。周报桶名不是飞书上级。
4) 要写入飞书 → prepare_write（系统会再请用户确认）。
5) steps 只用只读工具；写入绝不进 steps。
6) 检索用工作记忆里的全名/团队，不要要求用户再报一遍。
7) 步骤 ≤8；有依赖才写 depends_on；可并行的标同一 parallel_group。
8) 问周报相关 / 内部个人或团队进展 /「该关注什么」→ 主步骤用 ask.published（可并行 directory）；
   不要用 feishu.calendar.* 当主步骤，除非用户明确问日程、会议、忙不忙、空闲。
   **不要**为周报内容题顺手加 feishu.search（doc/wiki/message/group），除非用户明确问飞书文档/群消息/知识库，
   **或** need_source_record=true（要原始记录/妙记地址时必须并行 feishu.search wiki，query 用妙记/文档标题或沟通主题）；
   系统会硬剥离多余飞书扩检，但对 need_source_record 会保留/补 wiki 现搜。
   **区分：若用户问的是「思琪侧 / 硅谷 BD / 对外人脉 / 海外拓展」相关人的最近进展**
   （如「思琪老师最近在干啥」「思琪最近跟进了谁」「Sean 最近有什么动作」），
   这些人的「进展」就是 CRM 里的跟进记录，主步骤走 crm.search（mode=recent/take），
   可并行 ask.published 作周报对照；不要只走 ask.published 然后说 CRM 没内容。
9) CRM 的 stats 步骤不要再并行 ask.published，避免脚注把 CRM 计数证据混成已上线周报。
   mode=cross 或「找人脉/创业者且想对照国内队是否也提过」时可并行一条 ask.published（周报分栏）；禁止把 CRM 说成周报。
   周报内部的跨团队统计（多少/哪些主体出现在多个团队、跨部门同时出现）→ 只用 ask.published，不要加 crm.search。
10) 「公司最近重要的事 / 整个公司」→ retrieve_scope=company + ask.published：
    优先汇总**内部**各队周报要点（跨队事项、本司发稿、总裁办/商业化/编辑等进展）；
    不要用外部行业新闻（如他司模型发布）顶替，除非材料里确实没有内部要点。
11) 只输出 JSON。
"""


def _identity_line(identity: Any) -> str:
    if identity is None:
        return "对方身份：未知"
    person = getattr(identity, "person", None) or {}
    if not isinstance(person, dict):
        person = {}
    name = (
        str(getattr(identity, "display_hint", None) or "").strip()
        or str(person.get("display") or person.get("name") or "").strip()
    )
    team = str(getattr(identity, "primary_team", None) or "").strip()
    oid = str(getattr(identity, "feishu_open_id", None) or "").strip()
    status = str(getattr(identity, "status", None) or "").strip()
    channel = str(getattr(identity, "channel", None) or "").strip()
    bits = [f"绑定={status or 'unknown'}"]
    # 推送：同题多人只保留团队，避免姓名/open_id 带动规划与改写分叉
    if channel == "push":
        if team:
            bits.append(f"团队={team}")
        return "对方身份：" + "；".join(bits)
    if name:
        bits.append(f"姓名={name}")
    if team:
        bits.append(f"团队={team}")
    if oid:
        bits.append(f"open_id={oid}")
    # 短画像一句：完整画像在 company_block；这里给 planner user 侧一眼可见
    try:
        from .. import colleague_profiles as cp

        pp = cp.get_person_profile(oid, name=name)
        if pp and pp.focus_areas:
            bits.append("关注≈" + "、".join(pp.focus_areas[:3]))
    except Exception:
        pass
    return "对方身份：" + "；".join(bits)


def work_memory_block(
    *,
    identity: Any = None,
    session: Any = None,
    resolved_people: list[Any] | None = None,
    user_text: str = "",
) -> str:
    """Planner 的一等输入：人、身份、上一轮，不是句式表。"""
    lines = ["## 工作记忆（规划用，不是事实）"]
    lines.append(_identity_line(identity))

    hits: list[str] = []
    for h in resolved_people or []:
        alias = str(getattr(h, "alias", "") or "").strip()
        canon = str(getattr(h, "canonical", "") or "").strip()
        if isinstance(h, dict):
            alias = str(h.get("alias") or "").strip()
            canon = str(h.get("canonical") or "").strip()
        if canon:
            bit = f"{alias}→{canon}" if alias and alias != canon else canon
            if bit not in hits:
                hits.append(bit)
    if session is not None:
        from .. import person_resolve as pr

        for n in pr.filter_known_people(getattr(session, "active_entities", None) or []):
            if n and n not in hits and not any(n in x for x in hits):
                hits.append(n)
        # Batch5：公司/标题锚点也进工作记忆（不限花名册）
        anchors = [
            a
            for a in pr.keep_session_anchors(
                getattr(session, "active_entities", None) or []
            )
            if a and a not in hits and not any(a in x for x in hits)
        ][:8]
        if anchors:
            lines.append(
                "会话指代锚点（公司/标题/专名，非事实）：" + "、".join(anchors)
            )
    if hits:
        lines.append("已解析人名：" + "；".join(hits[:12]))
        lines.append("检索时用全名；成文提及时优先花名/别名（亲切）。")
        lines.append(
            "若已出现「花名→全名」解析，视为通讯录已命中该同事；"
            "禁止答「没有叫该花名的人」。directory 的 keyword 可用全名。"
        )
        q0 = (user_text or "").strip()
        lines.append(
            "已解析内部同事时：涉及其沟通/对接/近期详情 → 主步骤必须 ask.published（全名），"
            "可并行 crm.search 作对外分栏；禁止只用 CRM 空结果或无关 Takes 结案；"
            "周报/飞书真空就如实说空，不要改口成 CRM 人脉清单。"
        )
        if re.search(r"(他们|她们|他俩|这俩|这两人|对接|动态|关注)", q0):
            lines.append(
                "本问在追已解析的内部同事（指代/对接）：检索 query 用全名。"
            )

    # 周报团队花名册：让 planner 能区分「问句里的队名」与「要查 CRM 底库」。
    # 队名是数据（ingest.TEAMS），不是句式表；出现队名 ≠ 要查硅谷 CRM。
    try:
        from ... import ingest as _ingest

        teams = [t for t in list(getattr(_ingest, "TEAMS", []) or []) if t]
        if teams:
            lines.append(
                "周报团队（已上线期次里出现的业务队）："
                + "、".join(teams[:40])
                + "。问句里出现这些队名且只做队内关注/交集/差集时，用 ask.published；"
                "若同时在找创业者/公司/轮次/出海人脉，主源仍用 crm.search，周报可作分栏。"
            )
    except Exception:
        pass

    if crm_evidence_hint(user_text):
        lines.append(
            "证据提示：本问像对外人脉/创业者/公司库检索 → 优先 crm.search；"
            "若只是周报两队集合运算则仍用 ask.published。"
        )

    if session is None:
        return "\n".join(lines)

    last_q = str(getattr(session, "last_query", "") or "").strip()
    team = str(getattr(session, "active_team", "") or "").strip()
    fam = str(getattr(session, "last_source_family", "") or "").strip().lower()
    if last_q:
        lines.append(f"上一问：{last_q[:200]}")
    if fam:
        lines.append(f"上一轮主源：{fam}")
    if fam == "crm" or str(getattr(session, "last_intent", "") or "") == "crm_search":
        lines.append(
            "会话粘性：上一轮在聊硅谷 CRM / Takes。"
            "若本问是短追问（详细吗/还有谁/历史呢/名单呢），继续 crm.search，"
            "mode=take 或 recent，query 继承上一问主题；不要跳去只查周报。"
        )
    if team:
        lines.append(f"当前组织范围：{team}")
    turns = list(getattr(session, "recent_turns", None) or [])[-4:]
    if turns:
        lines.append("最近对话：")
        for t in turns:
            if not isinstance(t, dict):
                continue
            role = str(t.get("role") or "")
            text = str(t.get("text") or "").strip()
            if text:
                lines.append(f"- {role}: {text[:220]}")
    return "\n".join(lines)


def _acting_team_memory_line(user_text: str, identity: Any = None) -> str:
    acting = parse_acting_team(user_text)
    if not acting:
        return ""
    asker = str(getattr(identity, "primary_team", None) or "").strip()
    if asker and asker != acting:
        return (
            f"本轮用户指定回答视角：{acting}"
            f"（提问者主队是 {asker}，不要用主队同事/「我们团队」顶替此视角；"
            "找创业者/公司/人脉时仍可用 crm.search，队内关注/集合运算用 ask.published）。"
        )
    return f"本轮用户指定回答视角：{acting}（按该队周报材料答；勿把 CRM 名单当成默认「该关注」）。"


def _parse_json(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    text = str(raw or "").strip()
    if not text:
        return {}
    try:
        return json.loads(text)
    except Exception:
        pass
    try:
        m = re.search(r"\{[\s\S]*\}", text)
        if m:
            return json.loads(m.group(0))
    except Exception:
        return {}
    return {}


def _normalize_steps(raw_steps: Any, *, goal: str) -> list[PlanStep]:
    if not isinstance(raw_steps, list):
        return []
    out: list[PlanStep] = []
    seen: set[str] = set()
    for i, item in enumerate(raw_steps[: int(DEFAULT_BUDGET["plan_steps"])]):
        if not isinstance(item, dict):
            continue
        tool = str(item.get("tool") or "").strip()
        if tool not in ALLOWED_READ_TOOLS:
            continue
        sid = str(item.get("id") or f"s{i+1}").strip() or f"s{i+1}"
        if sid in seen:
            sid = f"{sid}_{i+1}"
        seen.add(sid)
        args = item.get("args") if isinstance(item.get("args"), dict) else {}
        args = dict(args)
        if tool == "feishu.search":
            rt = str(args.get("resource_type") or item.get("resource_type") or "").strip().lower()
            if not rt:
                continue
            args["resource_type"] = rt
            args.setdefault("max_results", 12)
        if tool.startswith("ask.") and not str(args.get("query") or "").strip():
            args["query"] = goal[:160]
        deps = item.get("depends_on") if isinstance(item.get("depends_on"), list) else []
        deps = [str(d).strip() for d in deps if str(d).strip()]
        worker = str(item.get("worker") or "").strip() or resolve_worker(tool, args)
        out.append(
            PlanStep(
                id=sid,
                worker=worker,
                tool=tool,
                args=args,
                depends_on=deps,
                parallel_group=str(item.get("parallel_group") or "").strip(),
                optional=bool(item.get("optional")),
            )
        )
    ids = {s.id for s in out}
    for s in out:
        s.depends_on = [d for d in s.depends_on if d in ids and d != s.id]
    return out


def _steps_from_decide_shape(data: dict[str, Any], *, goal: str) -> list[PlanStep]:
    tool = str(data.get("tool") or "").strip()
    if tool not in ALLOWED_READ_TOOLS:
        return []
    args = data.get("args") if isinstance(data.get("args"), dict) else {}
    args = dict(args)
    q = str(data.get("query") or goal or "").strip()[:160]
    if tool.startswith("ask.") and not str(args.get("query") or "").strip():
        args["query"] = q or goal[:160]
    if tool == "feishu.search":
        rt = str(args.get("resource_type") or data.get("resource_type") or "").strip()
        if not rt:
            return []
        args["resource_type"] = rt
        args.setdefault("max_results", 12)
    return _normalize_steps([{"id": "s1", "tool": tool, "args": args}], goal=goal or q)


def plan_turn(
    user_text: str,
    *,
    company_block: str = "",
    identity: Any = None,
    session: Any = None,
    observations: list[dict[str, Any]] | None = None,
    resolved_people: list[Any] | None = None,
) -> tuple[TaskGraph, dict[str, Any]]:
    """Single Supervisor plan (and optional replan with observations)."""
    meta: dict[str, Any] = {"llm_used": False, "model": None, "error": "", "source": "supervisor"}
    q = (user_text or "").strip()
    pending = getattr(session, "pending_write", None) if session is not None else None

    system = _PLANNER_SYSTEM
    if company_block:
        system += "\n\n" + company_block
    user = work_memory_block(
        identity=identity,
        session=session,
        resolved_people=resolved_people,
        user_text=q,
    )
    acting_line = _acting_team_memory_line(q, identity)
    if acting_line:
        user += "\n" + acting_line + "\n"
        meta["acting_team"] = parse_acting_team(q)
    user += f"\n用户目标：{q}\n"
    if isinstance(pending, dict) and pending.get("tool"):
        user += (
            f"当前待确认写入：tool={pending.get('tool')} "
            f"args_keys={list((pending.get('args') or {}).keys())}\n"
        )
    if observations:
        user += "上一轮执行观察（请换源或改 query 再 plan，不要重复同一空转）：\n"
        user += json.dumps(observations[:10], ensure_ascii=False)[:2800] + "\n"
        meta["replan"] = True
    user += "只输出任务 JSON："

    try:
        from ... import llm

        raw = llm.call(system, user, max_tokens=800, json_mode=True, task="answer")
        meta["llm_used"] = True
        meta["model"] = llm.model_for_task("answer")
        data = _parse_json(raw)
    except Exception as e:
        log.warning("supervisor plan failed: %s", e)
        meta["error"] = str(e)[:160]
        meta["source"] = "llm_error"
        # 纯情绪句：失败也不要 fallback 成 ask.published 刷待办
        if looks_like_pure_speak(q):
            meta["pure_speak_gate"] = True
            meta["retrieve_scope"] = ""
            meta["need_urls"] = False
            graph = TaskGraph(
                goal=q[:200],
                mode="speak",
                band="ordinary",
                steps=[],
                speak_hint="先接住情绪，别翻周报待办。",
            )
            meta["step_ids"] = []
            return graph, meta
        fb_scope = _fallback_retrieve_scope(
            q, has_resolved=bool(resolved_people)
        )
        fb_scope = sticky_self_retrieve_scope(q, fb_scope)
        meta["retrieve_scope"] = fb_scope
        meta["retrieve_scope_fallback"] = True
        meta["need_urls"] = False
        fb_steps = _normalize_steps(
            [{"id": "s1", "tool": "ask.published", "args": {"query": q[:160]}}],
            goal=q,
        )
        fb_steps, self_info = ensure_self_ask_steps(
            fb_steps, retrieve_scope=fb_scope, user_text=q
        )
        if self_info.get("ask_ensured"):
            meta["self_ask_ensure"] = self_info
        fb_steps, ensure_info = ensure_crm_evidence_steps(fb_steps, q)
        fb_steps = normalize_crm_steps(fb_steps)
        if ensure_info.get("crm_ensured") or ensure_info.get("ask_ensured"):
            meta["crm_evidence_ensure"] = ensure_info
        fb_steps, col_info = ensure_ask_for_resolved_colleagues(
            fb_steps, q, resolved_people=resolved_people
        )
        if col_info.get("ask_ensured"):
            meta["colleague_ask_ensure"] = col_info
        fb_steps = strip_crm_for_company_internal(
            fb_steps, retrieve_scope=fb_scope, user_text=q
        )
        fb_steps = stamp_intent_on_steps(
            fb_steps,
            retrieve_scope=fb_scope,
            need_urls=False,
            need_source_record=False,
        )
        graph = TaskGraph(
            goal=q[:200],
            mode="work",
            band="ordinary",
            steps=fb_steps,
            retrieve_scope=fb_scope,
            need_urls=False,
            need_source_record=False,
        )
        meta["step_ids"] = [s.id for s in graph.steps]
        meta["mode"] = graph.mode
        return graph, meta

    mode = str(data.get("mode") or data.get("action") or "speak").strip().lower()
    if mode == "ask":
        mode = "work"
    if mode not in (
        "speak",
        "work",
        "prepare_write",
        "confirm_write",
        "cancel_write",
        "refuse",
    ):
        mode = "speak"
    band = str(data.get("band") or "ordinary").strip().lower()
    if band not in ("simple", "ordinary", "medium", "complex"):
        band = "ordinary"
    goal = str(data.get("goal") or q)[:200]
    # 纯情绪/寒暄硬闸：直接 speak，跳过 sticky/ensure 扳回 work
    if looks_like_pure_speak(q):
        meta["pure_speak_gate"] = True
        meta["retrieve_scope"] = ""
        meta["need_urls"] = False
        meta["need_source_record"] = False
        meta["mode"] = "speak"
        meta["step_ids"] = []
        return (
            TaskGraph(
                goal=goal,
                mode="speak",
                band=band,
                steps=[],
                speak_hint=str(data.get("speak_hint") or "先接住情绪，别翻周报待办。")[
                    :200
                ],
            ),
            meta,
        )
    has_resolved = bool(resolved_people)
    retrieve_scope = normalize_retrieve_scope(data.get("retrieve_scope"))
    need_urls = normalize_need_urls(data.get("need_urls"))
    need_source_record = normalize_need_source_record(data.get("need_source_record"))
    if need_source_record:
        need_urls = True
    if not retrieve_scope:
        retrieve_scope = _fallback_retrieve_scope(q, has_resolved=has_resolved)
        meta["retrieve_scope_fallback"] = True
    sticky_self = sticky_self_retrieve_scope(q, retrieve_scope)
    if sticky_self == "self" and retrieve_scope != "self":
        meta["retrieve_scope_sticky_self"] = True
        meta["retrieve_scope_before_sticky"] = retrieve_scope
        retrieve_scope = "self"
        if mode == "speak":
            mode = "work"
    meta["retrieve_scope"] = retrieve_scope
    meta["need_urls"] = need_urls
    meta["need_source_record"] = need_source_record
    # 推送通道：收件人大多无个人飞书 UAT；wiki/doc 现搜必踩 user_auth_required，
    # 再被成文说成「飞书步骤跑了但没返回」。周报侧 need_source_record 仍可展开源表。
    channel = str(getattr(identity, "channel", None) or "").strip().lower()
    push_skip_feishu_live = channel == "push"
    if push_skip_feishu_live:
        meta["push_skip_feishu_live"] = True
    steps = _normalize_steps(data.get("steps"), goal=goal or q)
    if not steps and mode == "work":
        steps = _steps_from_decide_shape(data, goal=goal or q)
    steps = strip_calendar_unless_asked(steps, q)
    steps = strip_directory_unless_roster_asked(steps, q)
    steps = strip_feishu_unless_live_asked(
        steps,
        q,
        keep_for_source_record=need_source_record and not push_skip_feishu_live,
    )
    steps = normalize_crm_steps(steps)
    if not steps and mode == "work":
        steps = _normalize_steps(
            [{"id": "s1", "tool": "ask.published", "args": {"query": q[:160]}}],
            goal=q,
        )
    # self：必须有本人周报检索，不能只跑 CRM
    if mode not in ("refuse", "confirm_write", "cancel_write"):
        steps, self_info = ensure_self_ask_steps(
            steps, retrieve_scope=retrieve_scope, user_text=q
        )
        if self_info.get("ask_ensured"):
            meta["self_ask_ensure"] = self_info
            if mode == "speak":
                mode = "work"
    # 人脉强信号但 planner 漏了 CRM → 补全（内部周报题 hint=False，不碰）
    if mode not in ("refuse", "confirm_write", "cancel_write", "prepare_write"):
        steps, ensure_info = ensure_crm_evidence_steps(steps, q)
        if ensure_info.get("crm_ensured") or ensure_info.get("ask_ensured"):
            meta["crm_evidence_ensure"] = ensure_info
            steps = normalize_crm_steps(steps)
            if mode == "speak":
                mode = "work"
    # 内部同事已点名但只有 CRM / 无周报 → 强制补 ask.published
    if mode not in ("refuse", "confirm_write", "cancel_write", "prepare_write"):
        steps, col_info = ensure_ask_for_resolved_colleagues(
            steps, q, resolved_people=resolved_people
        )
        if col_info.get("ask_ensured"):
            meta["colleague_ask_ensure"] = col_info
            if mode == "speak":
                mode = "work"
    # 要原始记录/地址：源表常无 URL → 补飞书 wiki 现搜（需用户 UAT）
    # push 跳过：全员推无法代收件人授权，硬补只会空转。
    if (
        mode not in ("refuse", "confirm_write", "cancel_write")
        and need_source_record
        and not push_skip_feishu_live
    ):
        steps, fs_info = ensure_feishu_for_source_record(
            steps, q, need_source_record=True
        )
        if fs_info.get("feishu_ensured"):
            meta["source_record_feishu_ensure"] = fs_info
            if mode == "speak":
                mode = "work"
    elif push_skip_feishu_live and need_source_record:
        meta["source_record_feishu_skipped"] = "push_channel"
    # company 内部总览：无对外库信号时剥掉误加 CRM（字段门）
    before_crm_n = sum(1 for s in steps if (s.tool or "").strip() == "crm.search")
    steps = strip_crm_for_company_internal(
        steps, retrieve_scope=retrieve_scope, user_text=q
    )
    after_crm_n = sum(1 for s in steps if (s.tool or "").strip() == "crm.search")
    if before_crm_n > after_crm_n:
        meta["crm_stripped_company_internal"] = True
    steps = stamp_intent_on_steps(
        steps,
        retrieve_scope=retrieve_scope,
        need_urls=need_urls,
        need_source_record=need_source_record,
    )
    write_tool = str(data.get("write_tool") or data.get("tool") or "").strip()
    write_args = data.get("write_args") if isinstance(data.get("write_args"), dict) else {}
    write_args = dict(write_args or {})
    if mode == "prepare_write" and write_tool not in ALLOWED_WRITE_TOOLS:
        if write_tool in ALLOWED_READ_TOOLS:
            mode = "work"
            if not steps:
                steps = _steps_from_decide_shape(
                    {"tool": write_tool, "query": data.get("query") or q, "args": write_args},
                    goal=goal or q,
                )
                steps = stamp_intent_on_steps(
                    steps,
                    retrieve_scope=retrieve_scope,
                    need_urls=need_urls,
                    need_source_record=need_source_record,
                )
            write_tool = ""
        else:
            mode = "speak"
    graph = TaskGraph(
        goal=goal or q[:200],
        mode=mode,
        band=band,
        steps=steps,
        write_tool=write_tool if mode == "prepare_write" else "",
        write_args=write_args if mode == "prepare_write" else {},
        refuse_text=str(data.get("refuse_text") or data.get("text") or "")[:400],
        speak_hint=str(data.get("speak_hint") or "")[:200],
        retrieve_scope=retrieve_scope,
        need_urls=need_urls,
        need_source_record=need_source_record,
        budget=dict(DEFAULT_BUDGET),
    )
    meta["step_ids"] = [s.id for s in graph.steps]
    meta["mode"] = graph.mode
    return graph, meta
