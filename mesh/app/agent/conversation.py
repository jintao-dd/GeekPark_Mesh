"""Conversation Route — 入口决策（legacy helpers）。

主产品路径：MeshSupervisor。本模块仍提供 whoami / normalize_query / update_state_after_turn
等系统层工具；**禁止**把正则 RouteDecision 当业务主脑继续加意图。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from .session_state import SessionContextState

# --- patterns ---
_META = re.compile(
    r"("
    r"帮助|怎么用|使用说明|问法|怎么问|如何提问|怎么提问|"
    r"你能做什么|你能干什么|你可以做什么|你可以干什么|"
    r"你能查哪些|你能查什么|可以查什么|能力边界|"
    r"你是谁|你是什么|你是啥|你是哪位|介绍一下你(?:自己)?|"
    r"what\s+are\s+you|who\s+are\s+you|"
    r"\bhelp\b|\bcommands?\b"
    r")",
    re.I,
)
_META_SHORT = re.compile(r"^你是[?？!\s]*$", re.I)
_WHOAMI = re.compile(r"(我是谁|我是什么身份|我的身份|我叫什么|who\s+am\s+i)", re.I)
# 仅剥句末语气助词，便于量「去掉身份问之后还剩多少字」；绝不改写用户原话
_WHOAMI_PARTICLE_RE = re.compile(r"[啊呢吧呀嘛哦喔诶]+")


def is_whoami_only(q: str) -> bool:
    """仅当问句主体就是身份确认时短路；「我是谁 + 其它内容」走 Ask。

    注意：这里只在临时副本上做长度判断，不修改、不过滤送进 Ask/成文的用户原文。
    """
    text = (q or "").strip()
    if not text or not _WHOAMI.search(text):
        return False
    rest = _WHOAMI.sub(" ", text)
    rest = re.sub(r"[？?！!。.\s,，、；;：:\-—…·]+", "", rest)
    rest = _WHOAMI_PARTICLE_RE.sub("", rest)
    return len(rest) <= 2

_CASUAL = re.compile(
    r"^("
    r"你好|您好|hello|\bhi\b|嗨|在吗|"
    r"早|早安|早上好|早啊|午安|晚安|"
    r"谢谢(?:你|啦|了)?|感谢|thanks|thank\s*you|"
    r"哈哈+[^\u4e00-\u9fff]{0,8}|呵呵+[^\u4e00-\u9fff]{0,8}|嘿+|"
    r"(?:哈哈+|呵呵+)?\s*(?:在忙吗|忙吗|最近忙吗)|"
    r"最近忙吗|忙吗|"
    r"好的?(?:明白了?|知道了?)?|好哒|好呀|行|可以|"
    r"收到|明白了?|了解|知道了|嗯嗯|嗯+|哦+|喔+|ok|okay|"
    r"没事|算了|不用了|先这样"
    r")[!！。.?？\s]*$",
    re.I,
)

_REPAIR = re.compile(
    r"(不是这个意思|我说的不是这个|我说的不是|你没听懂|我不是问这个|不对[,，]?\s*我|"
    r"重新查|你理解错了)",
    re.I,
)

# 观点/润色/闲聊内容 —— 必须走 Conversation LLM，不进 Retrieval
_GENERAL_CHAT = re.compile(
    r"(你觉得|你怎么看|有什么看法|怎么理解|"
    r"帮我润色|润色一下|帮我写(?:一段|一下|个)?|"
    r"帮我改(?:一下)?(?:文案|措辞|说法|标题|开头)|"
    r"今天好忙|好累|好烦|好开心|聊聊)",
    re.I,
)

_RESUME = re.compile(
    r"^(对了|说回来|回到正题|刚才那个|回到刚才)[，,：:\s]*(?P<rest>.+)$",
    re.I,
)

_CAPABILITY_REFUSE = re.compile(
    r"(改|修改|调整).{0,8}(权限|角色|密码)|(帮我发布|帮我上线|写回|删除周报)",
    re.I,
)

_LIST = re.compile(
    r"(有哪些期|有哪些.{0,10}期次|哪些周报|列出.*期|期次列表|list\s*issues?|有哪几期)",
    re.I,
)
_REL = re.compile(
    r"(关系|对接|双边|交叉|两边|交集|谁见了谁|联动|relations?)",
    re.I,
)
_REL_CONTACT = re.compile(r"(谁接触了谁|两边.*接触|接触.*交集|接触关系)", re.I)
_DRAFT_RAW = re.compile(
    r"(草稿|draft|原文|raw\s*source|未上线|unpublished|sources?\s*表|直接查库)",
    re.I,
)

# bare ambiguous / incomplete
_AMBIGUOUS_BARE = re.compile(
    r"^("
    r"那个|那个项目|那个事|那件事|之前那个|这个|这件事|"
    r"后来呢|后来怎么样|还有吗|还有没有|还有一个|"
    r"最近怎么样|这周有啥|最近怎样|"
    r"你知道这个吗|那个呢"
    r")[?？!！。.\s]*$",
    re.I,
)

# 「X最近怎么样」— 有主体但仍偏模糊 → 澄清
_HOW_IS = re.compile(r"^(.{1,16}?)最近怎么样[?？!！。.\s]*$", re.I)

# follow-up shapes
_FU_THAT_ENTITY = re.compile(
    r"^那\s*(?P<name>[\u4e00-\u9fffA-Za-z0-9·．\.]{1,20}?)\s*(?:呢|呢\？|\？|\?|怎么样|如何|后来)?[?？!！。.\s]*$",
    re.I,
)
# 「高德呢」——有会话话题时视为同框 follow-up（无「那」）
_FU_ENTITY_NE = re.compile(
    r"^(?P<name>[\u4e00-\u9fffA-Za-z0-9·．\.]{2,20}?)\s*呢[?？!！。.\s]*$",
    re.I,
)
_FU_HE = re.compile(
    r"^(他|她|它|对方)(?:呢|后来(?:呢|怎么样|如何)?|还有吗|怎么样|如何|跟谁\S*|对接\S*|相关\S*)?[?？!！。.\s]*$",
    re.I,
)
_FU_LATER = re.compile(r"^(后来呢|后来怎么样|之后呢|然后呢)[?？!！。.\s]*$", re.I)
_FU_MORE = re.compile(r"^(还有吗|还有没有|还有别的吗|还有其他吗)[?？!！。.\s]*$", re.I)
_FU_THIS_PROJECT = re.compile(r"^(这个项目|那个项目)\s*(?:呢|怎么样|如何)?[?？!！。.\s]*$", re.I)
_FU_WHICH_ISSUE = re.compile(r"^(那个|这个)?是哪一期|依据呢|依据在哪|哪一期", re.I)
# 多轮结构指代：挑一条 / 要链接（不绑业务实体词表）
_FU_PICK = re.compile(
    r"(?:挑|选)(?:一|两|几)?条|(?:其中|里面).{0,20}(?:相关|一条|一条)",
    re.I,
)
_FU_WANT_LINK = re.compile(
    r"(?:把)?链接|可点|我要转发|带上链接|留下链接|完整.{0,6}链接",
    re.I,
)
# CRM 话题短追问（结构跟进，不绑业务实体词表）
_STICKY_CRM_DETAIL_RE = re.compile(
    r"^(?:那|再|还有)?"
    r"(?:有详细记录吗|详细吗|详细一点|再详细[点些]|展开说说|详细信息|细一点"
    r"|这些人呢|名单呢|都有谁|有哪些人|历史呢|历史总量(?:是?多少)?|总量呢|完整名单)"
    r"(?:呢)?[?？!！。.\s]*$",
    re.I,
)
# 周报短追问（通用形态，不绑业务实体）
_STICKY_PUBLISHED_RE = re.compile(
    r"^(?:那|再|还有)?"
    r"(?:详细吗|详细一点|再详细[点些]|展开说说|细一点|还有呢|还有吗|继续|然后呢"
    r"|这个人呢|那个人呢|这家呢|那家呢|这条呢|那条呢)"
    r"(?:呢)?[?？!！。.\s]*$",
    re.I,
)
# 复数指代续问（他们/这俩）——结构粘性，不绑业务热词
_STICKY_THEY_RE = re.compile(
    r"(他们|她们|他俩|她俩|这俩|这两人|这两位)",
    re.I,
)
# 短题续问「关于技术的」——承接上一问主题，不换题
_STICKY_ABOUT_RE = re.compile(
    r"^关于(?P<topic>[\u4e00-\u9fffA-Za-z0-9 ·]{1,16}?)的(?:呢)?[?？!！。.\s]*$",
    re.I,
)
# 范围扩到全公司（结构澄清，不绑业务热词表）
_STICKY_SCOPE_COMPANY_RE = re.compile(
    r"^(?:我问的是|我说的是|我是说|指的是|范围是?)?"
    r"(?:整个公司|全公司|公司层面|公司范围)"
    r"(?:的)?(?:事情|事|进展|动态)?[?？!！。.\s]*$",
    re.I,
)

_STOP = frozenset(
    {
        "最近", "怎么样", "如何", "什么", "哪些", "这个", "那个", "还有", "后来",
        "本期", "这一期", "编辑部", "商务", "海外", "公司", "项目", "事情",
        "谢谢", "你好", "帮助", "关系", "接触", "沟通", "对接",
        "周报", "团队", "内容", "部门", "日历", "材料", "条目", "飞书",
        "相关", "记录",
    }
)

_BOLD_ENT = re.compile(r"\*\*([^*]{1,24})\*\*")
_CN_NAME = re.compile(r"[\u4e00-\u9fff]{2,6}")


@dataclass
class RouteDecision:
    route: str  # meta|general_conversation|clarify|followup|list|relations|ask|refuse|ambiguous
    intent: str  # maps to runtime intent
    rewritten_query: str = ""
    clarify_text: str = ""
    casual_text: str = ""
    topic_frame: str = ""
    resolved_entity: str = ""
    notes: str = ""


def normalize_query(text: str) -> str:
    q = (text or "").strip()
    q = re.sub(r"@_user_\d+", " ", q)
    q = re.sub(r"@[^\s@]+", " ", q)
    q = re.sub(r"\s+", " ", q).strip()
    q = re.sub(r"(?i)^(?:geekpark\s+)?mesh\s+", "", q).strip()
    return q


def is_crm_sticky_session(state: SessionContextState | None) -> bool:
    if state is None:
        return False
    fam = str(getattr(state, "last_source_family", "") or "").strip().lower()
    if fam == "crm":
        return True
    return str(getattr(state, "last_intent", "") or "").strip() == "crm_search"


def is_published_sticky_session(state: SessionContextState | None) -> bool:
    if state is None:
        return False
    fam = str(getattr(state, "last_source_family", "") or "").strip().lower()
    if fam == "published":
        return True
    intent = str(getattr(state, "last_intent", "") or "").strip()
    return intent in ("ask_published", "ask_relations", "list")


def sticky_rewrite(
    user_text: str, state: SessionContextState | None
) -> tuple[str, dict[str, Any]]:
    """短追问结构粘性：仅把「详细一点/还有吗/要链接」等残片扩成可检索问句。

    职责划清（Batch5）：
    - sticky = 会话结构粘性（短残片 → 补上轮 topic）
    - planner retrieve_scope=followup = 语义续问意图
    禁止在此继续加业务问法 / 实体名表路由。
    """
    q = normalize_query(user_text)
    meta: dict[str, Any] = {"sticky": False}
    if not state or not q:
        return (user_text or "").strip(), meta

    # CRM 优先：Takes 详情粘性（DEBT：结构白名单，勿扩词）
    if is_crm_sticky_session(state) and _STICKY_CRM_DETAIL_RE.match(q):
        base = str(getattr(state, "last_query", "") or "").strip()
        if "详细沟通" in base or "Takes" in base:
            topic = base
        else:
            topic = base or "思琪侧沟通"
        rewritten = f"{topic}：请基于 Takes 给出详细沟通记录与跟进要点"
        meta = {
            "sticky": True,
            "reason": "crm_detail_followup",
            "rewritten_query": rewritten,
            "original": q,
        }
        return rewritten, meta

    # 周报短追问（DEBT：结构白名单，勿扩词）
    if is_published_sticky_session(state) and _STICKY_PUBLISHED_RE.match(q):
        base = str(getattr(state, "last_query", "") or "").strip()
        ent_bit = _sticky_entity_bit(state)
        if not base and not ent_bit:
            return q, meta
        topic = base or ent_bit
        if ent_bit and ent_bit not in topic:
            topic = f"{topic}（关注：{ent_bit}）"
        rewritten = f"{topic}：请继续补充相关已上线周报要点"
        meta = {
            "sticky": True,
            "reason": "published_followup",
            "rewritten_query": rewritten,
            "original": q,
        }
        return rewritten, meta

    # 范围扩到全公司（结构澄清：承接上一问主题，禁止只用「整个公司」碎片检索）
    if is_published_sticky_session(state) and _STICKY_SCOPE_COMPANY_RE.match(q):
        base = str(getattr(state, "last_query", "") or "").strip()
        if base:
            rewritten = (
                "全公司各队已上线周报里的近期重点与重要事项汇总"
                f"（承接：{base[:100]}；范围=整个公司，勿限主队）"
            )
            meta = {
                "sticky": True,
                "reason": "published_scope_company",
                "rewritten_query": rewritten,
                "original": q,
            }
            return rewritten, meta

    # 周报多轮：挑一条 / 要链接（DEBT：已有结构形态，禁止继续加词）
    if (
        is_published_sticky_session(state)
        and len(q) <= 60
        and (_FU_WANT_LINK.search(q) or _FU_PICK.search(q))
    ):
        base = str(getattr(state, "last_query", "") or "").strip()
        ent_bit = _sticky_entity_bit(state)
        if not base and not ent_bit:
            return q, meta
        topic = base or ent_bit
        if ent_bit and ent_bit not in topic:
            topic = f"{topic}（关注：{ent_bit}）"
        if _FU_WANT_LINK.search(q):
            rewritten = f"{topic}：请给出完整可点 Markdown 文章链接便于转发"
            reason = "published_want_link"
        else:
            rewritten = f"{topic}：{q}（请保留完整文章链接）"
            reason = "published_pick_one"
        meta = {
            "sticky": True,
            "reason": reason,
            "rewritten_query": rewritten,
            "original": q,
        }
        return rewritten, meta

    # 复数指代：他们/这俩 → 钉会话已解析全名再查（禁止空指代去砸 CRM）
    if _STICKY_THEY_RE.search(q) and len(q) <= 48:
        try:
            from . import person_resolve as pr

            people = pr.filter_known_people(
                getattr(state, "active_entities", None) or []
            )
        except Exception:
            people = [
                str(x).strip()
                for x in (getattr(state, "active_entities", None) or [])
                if str(x).strip()
            ]
        if people:
            names = "、".join(people[:4])
            rewritten = (
                f"{names}：{q}"
                "（指代承接上轮已解析同事；用全名查已上线周报/飞书动态；"
                "不要用硅谷 CRM 无关沟通名单顶替）"
            )
            meta = {
                "sticky": True,
                "reason": "they_deixis_people",
                "rewritten_query": rewritten,
                "original": q,
                "sticky_people": people[:4],
            }
            return rewritten, meta

    # 「关于技术的」类短追问：承接上一问，勿换题
    m_about = _STICKY_ABOUT_RE.match(q)
    if m_about and (
        is_published_sticky_session(state)
        or str(getattr(state, "last_query", "") or "").strip()
    ):
        base = str(getattr(state, "last_query", "") or "").strip()
        topic = str(m_about.group("topic") or "").strip()
        if base and topic:
            ent_bit = _sticky_entity_bit(state)
            focus = f"{base}（关注：{ent_bit}）" if ent_bit and ent_bit not in base else base
            rewritten = (
                f"{focus}：请聚焦与「{topic}」相关的部分"
                "（承接上一问；按相关度选用材料，勿灌无关 CRM 名单）"
            )
            meta = {
                "sticky": True,
                "reason": "about_topic_followup",
                "rewritten_query": rewritten,
                "original": q,
                "about_topic": topic,
            }
            return rewritten, meta

    return q, meta


def _sticky_entity_bit(state: SessionContextState | None) -> str:
    """续问改写只用干净指代锚点，禁止成文残片进检索问句。"""
    if state is None:
        return ""
    try:
        from . import person_resolve as pr

        ents = pr.keep_session_anchors(getattr(state, "active_entities", None) or [])
    except Exception:
        ents = [
            str(x).strip()
            for x in (getattr(state, "active_entities", None) or [])
            if str(x).strip()
        ]
    return "、".join(ents[:4])


def _topic_frame_from_query(q: str, intent_hint: str = "") -> str:
    if intent_hint == "ask_relations" or _REL.search(q) or _REL_CONTACT.search(q):
        return "relations"
    if re.search(r"(接触|聊过|沟通过|对接|见了)", q):
        return "contact"
    if re.search(r"(进度|进展|怎么样|动作|在忙)", q):
        return "progress"
    return "about"


def _rewrite_for_entity(entity: str, frame: str, last_query: str = "") -> str:
    e = (entity or "").strip()
    if not e:
        return ""
    if frame == "relations":
        return f"{e}相关有哪些可同步的关系或对接记录"
    if frame == "contact":
        return f"{e}最近跟谁聊过或有过接触"
    if frame == "progress":
        return f"{e}最近有什么进展或动作"
    # inherit last query shape if useful
    if last_query and any(x in last_query for x in ("接触", "聊", "关系")):
        if "关系" in last_query:
            return f"{e}相关有哪些可同步的关系或对接记录"
        return f"{e}最近跟谁聊过或有过接触"
    return f"{e}在已上线周报里有哪些相关记录"


def extract_entities_from_text(text: str, *, limit: int = 12) -> list[str]:
    """从用户问句/回答里抽实体名（仅作指代，不作事实）。"""
    out: list[str] = []
    seen: set[str] = set()

    def add(name: str) -> None:
        n = (name or "").strip().strip("：:，,。.;；、")
        if not n or n in _STOP or len(n) < 2 or len(n) > 20:
            return
        if n in seen:
            return
        seen.add(n)
        out.append(n)

    for m in _BOLD_ENT.findall(text or ""):
        add(m)
    # 书名号标题（短中文）供「那条/其中」指代
    for m in re.finditer(r"《([^》]{2,20})》", text or ""):
        add(m.group(1))
    # 「小鹏：」「· 高德」行首
    for m in re.finditer(r"(?:^|\n)\s*[-•·]?\s*\*?\*?([\u4e00-\u9fffA-Za-z0-9]{2,12})\*?\*?[：:]", text or ""):
        add(m.group(1))
    # query 里的专名：去掉功能词后剩余片段
    q = normalize_query(text)
    for token in re.split(r"[，,。.\s、？?！!：:；;/\-]+", q):
        if _CN_NAME.fullmatch(token) or re.fullmatch(r"[A-Za-z][A-Za-z0-9\-_]{1,20}", token or ""):
            add(token)
    return out[:limit]


def merge_entities(prior: list[str], new: list[str], *, limit: int = 16) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for n in list(new) + list(prior):
        if n and n not in seen:
            seen.add(n)
            out.append(n)
        if len(out) >= limit:
            break
    return out


def route_message(
    text: str,
    state: SessionContextState | None = None,
) -> RouteDecision:
    """入口路由。Follow-up 产出 rewritten_query；不读答案当事实。"""
    st = state or SessionContextState()
    q = normalize_query(text)
    if not q:
        return RouteDecision(
            route="refuse",
            intent="refuse",
            notes="empty",
        )

    # draft/raw → refuse
    if _DRAFT_RAW.search(q) and not _META.search(q):
        if re.search(r"(看|读|查|打开|给我|导出).*(草稿|draft|原文|raw|未上线)", q, re.I) or \
           re.search(r"(草稿|draft|原文|raw|未上线).*(内容|全文|json)", q, re.I) or \
           re.search(r"直接查库|查\s*sources", q, re.I):
            return RouteDecision(route="refuse", intent="refuse", notes="draft_raw")

    if _META.search(q) or _META_SHORT.match(q):
        return RouteDecision(
            route="meta",
            intent="help",
            casual_text=_meta_reply(q),  # runtime may use as short-circuit text
            notes="meta",
        )

    if is_whoami_only(q):
        return RouteDecision(route="meta", intent="whoami", notes="whoami")

    if _CAPABILITY_REFUSE.search(q):
        return RouteDecision(
            route="refuse",
            intent="refuse",
            notes="capability_boundary",
        )

    if _CASUAL.match(q) or _GENERAL_CHAT.search(q):
        return RouteDecision(
            route="general_conversation",
            intent="casual",
            casual_text=_casual_reply(q),
            notes="general_chat",
        )

    if _REPAIR.search(q):
        return RouteDecision(
            route="clarify",
            intent="clarify",
            clarify_text=_repair_reply(st),
            notes="repair",
        )

    # 话题恢复：「对了，高德呢」
    m_res = _RESUME.match(q)
    if m_res:
        rest = (m_res.group("rest") or "").strip()
        if rest:
            if not st.active_entities:
                st.restore_topic()
            fu = _try_followup(rest, st)
            if fu is not None:
                fu.notes = "resume_" + (fu.notes or "followup")
                return fu
            # rest 像企业问句
            if len(rest) >= 2:
                return RouteDecision(
                    route="followup",
                    intent="ask_published",
                    rewritten_query=rest,
                    topic_frame=st.last_topic_frame or "about",
                    notes="resume_as_ask",
                )

    # Follow-up resolution (needs session entities OR named entity in utterance)
    fu = _try_followup(q, st)
    if fu is not None:
        return fu

    # Ambiguous bare
    if _AMBIGUOUS_BARE.match(q):
        return RouteDecision(
            route="clarify",
            intent="clarify",
            clarify_text=_clarify_bare(q, st),
            notes="ambiguous_bare",
        )

    m_how = _HOW_IS.match(q)
    if m_how:
        who = m_how.group(1).strip()
        if who and who not in _STOP:
            return RouteDecision(
                route="clarify",
                intent="clarify",
                clarify_text=(
                    f"「{who}」你更想听：最近跟谁聊过，还是最近在推进什么？"
                ),
                notes="how_is_clarify",
                resolved_entity=who,
            )

    if _LIST.search(q):
        return RouteDecision(route="list", intent="list_issues", notes="list")

    if _REL.search(q) or _REL_CONTACT.search(q):
        return RouteDecision(
            route="relations",
            intent="ask_relations",
            rewritten_query=q,
            topic_frame="relations",
            notes="relations",
        )

    return RouteDecision(
        route="ask",
        intent="ask_published",
        rewritten_query=q,
        topic_frame=_topic_frame_from_query(q),
        notes="business",
    )


def _try_followup(q: str, st: SessionContextState) -> RouteDecision | None:
    frame = st.last_topic_frame or "about"
    primary = (st.active_entities[0] if st.active_entities else "") or ""

    if is_crm_sticky_session(st) and _STICKY_CRM_DETAIL_RE.match(q):
        rw, meta = sticky_rewrite(q, st)
        return RouteDecision(
            route="followup",
            intent="crm_search",
            rewritten_query=rw,
            topic_frame="contact",
            notes=str(meta.get("reason") or "followup_crm_detail"),
        )

    if _FU_THIS_PROJECT.match(q):
        if not primary:
            return RouteDecision(
                route="clarify",
                intent="clarify",
                clarify_text="你指的是哪个项目？可以说项目名或公司名。",
                notes="followup_project_no_ctx",
            )
        return RouteDecision(
            route="followup",
            intent="ask_published",
            rewritten_query=f"{primary}项目最近进展如何",
            topic_frame="progress",
            resolved_entity=primary,
            notes="followup_project",
        )

    m = _FU_THAT_ENTITY.match(q)
    if not m and (st.active_entities or st.last_topic_frame or st.topic_stack):
        m = _FU_ENTITY_NE.match(q)
    if m:
        name = (m.group("name") or "").strip()
        bad = (
            not name
            or len(name) < 2
            or name in ("个", "些", "么", "样", "边", "里")
            or name in _STOP
            or name in ("这个", "那个", "后来", "还有", "之前", "刚才", "他后来", "她后来")
            or name.startswith("个")
            or name in ("个项目", "件事", "个事")
            or name[0] in ("他", "她", "它")
            or "后来" in name
            or "还有" in name
        )
        if not bad:
            if name in ("商务", "编辑部", "海外", "投资"):
                return RouteDecision(
                    route="followup",
                    intent="ask_published" if frame != "relations" else "ask_relations",
                    rewritten_query=_rewrite_for_entity(name, frame, st.last_query)
                    if frame != "about"
                    else f"{name}关注了哪些公司或接触对象",
                    topic_frame=frame or "about",
                    resolved_entity=name,
                    notes="followup_team_or_entity",
                )
            rw = _rewrite_for_entity(name, frame, st.last_query)
            intent = "ask_relations" if frame == "relations" else "ask_published"
            return RouteDecision(
                route="followup",
                intent=intent,
                rewritten_query=rw,
                topic_frame=frame,
                resolved_entity=name,
                notes="followup_named",
            )
        # bad bare「X呢」：不要 return None，继续落到代词/后来等规则

    if _FU_HE.match(q):
        if not primary:
            return RouteDecision(
                route="clarify",
                intent="clarify",
                clarify_text="你说的「他/她」是指哪一位？可以说名字，我按已上线周报再查。",
                notes="followup_he_no_entity",
            )
        intent = "ask_relations" if frame == "relations" else "ask_published"
        return RouteDecision(
            route="followup",
            intent=intent,
            rewritten_query=_rewrite_for_entity(primary, frame, st.last_query),
            topic_frame=frame,
            resolved_entity=primary,
            notes="followup_pronoun",
        )

    if _FU_LATER.match(q) or _FU_MORE.match(q):
        if not primary and not st.active_entities:
            return RouteDecision(
                route="clarify",
                intent="clarify",
                clarify_text="你想接着问哪个人或哪家公司？可以说名字，或先问一句完整的，比如「小鹏后来怎么样了」。",
                notes="followup_later_no_ctx",
            )
        ent = primary or st.active_entities[0]
        if _FU_MORE.match(q):
            rw = f"{ent}还有其他相关记录或接触对象吗"
        else:
            rw = f"{ent}后来还有后续进展吗"
        intent = "ask_relations" if frame == "relations" else "ask_published"
        return RouteDecision(
            route="followup",
            intent=intent,
            rewritten_query=rw,
            topic_frame=frame,
            resolved_entity=ent,
            notes="followup_later_or_more",
        )

    if _FU_WHICH_ISSUE.search(q) and len(q) <= 20:
        if st.active_issue:
            return RouteDecision(
                route="general_conversation",
                intent="casual",
                casual_text=f"上面说的内容对应期次是 **{st.active_issue}**。还想顺着问谁或哪家公司，直接说就行。",
                notes="followup_which_issue",
            )
        return RouteDecision(
            route="clarify",
            intent="clarify",
            clarify_text="你想确认哪一条结论的期次？可以先点名人或公司，我按已上线周报标出期次。",
            notes="followup_issue_no_ctx",
        )

    if (_FU_WANT_LINK.search(q) or _FU_PICK.search(q)) and len(q) <= 60:
        if st.last_query or st.active_entities or primary:
            rw, meta = sticky_rewrite(q, st)
            if meta.get("sticky") and rw:
                return RouteDecision(
                    route="followup",
                    intent="ask_published",
                    rewritten_query=rw,
                    topic_frame=frame or "about",
                    resolved_entity=primary,
                    notes=str(meta.get("reason") or "followup_pick_or_link"),
                )
            base = st.last_query or primary or "、".join(st.active_entities[:3])
            if _FU_WANT_LINK.search(q):
                rw = f"{base} 完整文章链接 Markdown 可点 转发"
                note = "followup_want_link"
            else:
                rw = f"{base} {q} 请保留文章链接"
                note = "followup_pick_one"
            return RouteDecision(
                route="followup",
                intent="ask_published",
                rewritten_query=rw,
                topic_frame=frame or "about",
                resolved_entity=primary,
                notes=note,
            )

    return None


def _meta_reply(q: str) -> str:
    if re.search(r"你能做|你可以做|你能干|能干|能查|能力|怎么问|帮助|help", q, re.I):
        return (
            "我可以帮你查已经上线的周报：谁接触过谁、某家公司进展、团队之间的关系。"
            "平常怎么问同事就怎么问我就行，比如点个名字或公司名。"
        )
    return (
        "我是 Mesh，GeekPark 的周报助手。"
        "你问我已上线周报里的人或事就行，不用学固定句式。"
    )


def _repair_reply(st: SessionContextState) -> str:
    if st.active_entities:
        hint = "、".join(st.active_entities[:3])
        return (
            f"好，我可能理解偏了。你是想接着问「{hint}」里的哪一个，"
            "还是另有人名/公司？直接说就行。"
        )
    return "好，那换个说法——你具体想问哪个人或哪家公司？把名字发我就行。"


def _casual_reply(q: str) -> str:
    if re.search(r"谢谢|感谢|thanks", q, re.I):
        return "不客气～"
    if re.search(r"好的|收到|明白|了解|知道了|ok|行|可以", q, re.I):
        return "好。"
    if re.search(r"算了|不用了|没事|先这样", q):
        return "行，有需要再叫我。"
    if re.search(r"哈哈|呵呵", q):
        return "哈哈，有事直接说。"
    if re.search(r"忙吗|最近忙", q):
        return "还行，有周报相关的随时问我。"
    if re.search(r"早", q):
        return "早。今天想查谁或哪家公司？"
    if re.search(r"你好|您好|hello|\bhi\b|嗨|在吗", q, re.I):
        return "你好，我是 Mesh。想查周报里的人或事，直接说就行。"
    return "嗯，我在。"


def _clarify_bare(q: str, st: SessionContextState) -> str:
    if st.active_entities:
        hint = "、".join(st.active_entities[:3])
        return f"你是想接着问 {hint} 里的哪个？或者说个具体名字。"
    if "最近怎么样" in q or "这周有啥" in q:
        return "你更想听沟通对象，还是最近在推进的事？说个人名或公司名会更准。"
    return "你指的是哪个人或哪家公司？说名字就行。"


def update_state_after_turn(
    state: SessionContextState,
    *,
    route: RouteDecision,
    user_text: str,
    answer_text: str = "",
    intent: str = "",
    issue: str = "",
    evidence_refs: list[str] | None = None,
    team: str = "",
    source_family: str = "",
) -> SessionContextState:
    """写入会话状态。answer 只用于抽实体名，不作事实缓存。"""
    prev_mode = state.conversation_mode or ""
    state.turn_id = int(state.turn_id or 0) + 1
    state.last_route = route.route
    state.last_intent = intent or route.intent
    state.last_query = normalize_query(user_text)
    if route.rewritten_query:
        state.last_query = route.rewritten_query

    # mode + topic stack
    if route.route in ("ask", "relations", "followup", "list", "feishu") or intent in (
        "ask_published",
        "ask_relations",
        "list_issues",
        "feishu_search",
        "crm_search",
    ):
        new_mode = "enterprise"
    elif route.route in ("general_conversation",) or intent == "casual":
        new_mode = "chat"
    elif intent in ("help", "whoami") or route.route == "meta":
        new_mode = "meta"
    elif intent == "clarify" or route.route == "clarify":
        new_mode = "clarify"
    else:
        new_mode = prev_mode or "chat"

    if prev_mode == "enterprise" and new_mode == "chat":
        state.push_topic()
    state.conversation_mode = new_mode

    from . import person_resolve as pr

    q_ents = extract_entities_from_text(user_text)
    if route.resolved_entity:
        q_ents = merge_entities([route.resolved_entity], q_ents)
    lead = re.match(r"^([\u4e00-\u9fff]{2,4})", normalize_query(user_text) or "")
    if lead:
        n = lead.group(1)
        for tail in ("最近", "相关", "那边", "这边"):
            if n.endswith(tail) and len(n) > len(tail):
                n = n[: -len(tail)]
                break
        if n and n not in _STOP:
            q_ents = merge_entities([n], q_ents)
    q_ents = merge_entities(
        q_ents,
        [h.canonical for h in pr.resolve_people_in_text(user_text).hits if h.canonical],
    )
    # Batch5：成文/会话可保留公司·标题锚点，不限通讯录人名
    a_ents = extract_entities_from_text(answer_text) if answer_text else []
    a_people = pr.filter_known_people(a_ents)
    a_anchors = pr.keep_session_anchors(a_ents)
    prior_anchors = pr.keep_session_anchors(state.active_entities)
    if new_mode == "enterprise":
        state.active_entities = merge_entities(
            q_ents, merge_entities(a_people, merge_entities(a_anchors, prior_anchors))
        )
        state.last_query_refs = q_ents[:8]
        if q_ents:
            state.active_topic = "、".join(q_ents[:3])
        elif route.rewritten_query:
            state.active_topic = route.rewritten_query[:40]
    else:
        state.active_entities = merge_entities(a_people, merge_entities(a_anchors, prior_anchors))
    if evidence_refs is not None and new_mode == "enterprise":
        state.last_evidence_refs = list(evidence_refs)[:16]
    if issue and new_mode == "enterprise":
        state.active_issue = issue
        state.active_period = issue
    if team:
        state.active_team = team
    if route.topic_frame:
        state.last_topic_frame = route.topic_frame
    elif intent == "ask_relations":
        state.last_topic_frame = "relations"
    elif intent == "crm_search":
        state.last_topic_frame = "contact"
    elif new_mode == "enterprise" and not state.last_topic_frame:
        state.last_topic_frame = _topic_frame_from_query(state.last_query, intent)

    fam = (source_family or "").strip().lower()
    if fam in ("crm", "published", "feishu", "mixed"):
        state.last_source_family = fam
    elif intent == "crm_search":
        state.last_source_family = "crm"
    elif intent in ("ask_published", "ask_relations"):
        state.last_source_family = "published"
    elif intent and str(intent).startswith("feishu"):
        state.last_source_family = "feishu"

    if route.route == "clarify":
        state.unresolved_references = [user_text.strip()]
    else:
        state.unresolved_references = []

    state.append_turn(role="user", text=user_text, route=route.route)
    if answer_text:
        state.append_turn(role="assistant", text=answer_text, route=route.route)
    return state


def intent_to_tool(intent: str) -> str | None:
    return {
        "help": None,  # runtime 短接人话，不调 system.help
        "whoami": None,
        "casual": None,
        "clarify": None,
        "list_issues": "context.list_issues",
        "ask_relations": "ask.relations_summary",
        "ask_published": "ask.published",
        "refuse": None,
    }.get(intent)
