"""Single Mesh mouth — preserve user intent; do not truncate model answers lightly."""
from __future__ import annotations

import logging
import re
from typing import Any

from .types import TaskGraph, TieredEnvelope

log = logging.getLogger("uvicorn.error")

_LEAK_RE = re.compile(r"""^\s*[\{\[]\s*['"](?:action|mode)['"]\s*:""", re.I)
_FAKE_HANDS = re.compile(
    r"(已创建|正在创建|创建成功|写入成功|已经写进飞书|已发到飞书|日程已建好)",
    re.I,
)
_TAG_RE = re.compile(
    r"\[(?:published|mesh_corpus|feishu_live|crm_prior|wiki_prior|analysis|system)/[^\]]+\]\s*"
)
# 正文里裸期次 [2026-08-17] → [2026-08-17 期]，避免被读成项目发布日
_BARE_ISSUE_BRACKET_RE = re.compile(
    r"\[((?:20\d{2})-(?:0?[1-9]|1[0-2])-(?:0?[1-9]|[12]\d|3[01]))\](?!\s*期)"
)

# 用户问「最新 / 最近 / 新动态 / 最新消息」
_LATEST_QUERY_RE = re.compile(r"最新|最近|新动态|最新消息|最近进展|最近情况|最近动作", re.I)
# 成文里把证据里的有效事实否认掉的常见表达
_NEGATIVE_ANSWER_RE = re.compile(
    r"没有[最新|新|相关]|没有最新动态|没有消息|没有进展|没有.*动态|"
    r"无[最新|新|相关]|无最新动态|无消息|无进展|"
    r"未[有|见]|未有最新|未见.*动态|"
    r"(?:拿不出|给不出|凑不满|找不到).{0,8}(?:公司|人|创业者|条目|匹配)|"
    r"(?:共\s*)?0\s*条|没有可用的对应记录|均为\s*\*\*0\s*条\*\*|命中\s*\*\*0\s*条\*\*|"
    r"没有可列出的记录|无法列出项目",
    re.I,
)

# 成文材料：内部系统优先保真；仅防极端撑爆上下文。飞书卡片另有展示上限。
_MATERIAL_CAP = 128000
_SNIPPET_CAP = 16000

# 用户收窄「只说和我相关 / 只要执行」：成文前硬过滤旁观项（非业务实体特判）
_STRICT_SELF_RE = re.compile(
    r"只(说|发|讲|要|需要).{0,12}(和?我|本人)|"
    r"只要我?(执行|做)|需要我(做|执行)|只发给我|"
    r"只(说|讲)和我相关|和我相关的就行",
    re.I,
)

_ERROR_UX = {
    "open_id_required_for_user": "查同事档案时缺必要身份标识，已改用通讯录姓名检索（或请你点名具体同事）。",
    "chat_id_required_for_members": "列群成员需要先选定一个群；你可以点一个群名让我继续。",
    "user_auth_required": "这项要你的个人飞书授权，授权后我就能继续查个人日历等。",
    "user_lookup_empty": "按身份没查到对应同事档案。",
    "empty": "这一侧暂时没有可读结果。",
    "not_found": "没有找到匹配项。",
    "hands_disabled": "飞书 Hands 未开启，飞书侧查不了。",
    "scope_denied": "当前权限不够，这一侧被拦住了。",
}

_SYNTH_SYSTEM = """你是 GeekPark 内部同事 Mesh（唯一对外的一张嘴）。

任务：像靠谱同事一样，**先听懂这句话要办的事**，再答完。语气（急、怼、骂、玩笑）不改变你要办的事——该答仍答，不要训人、不要因骂人跳过实质问题。

硬规则：
0) **意图优先于语气**：从整句里抽出真实问题（可多问合一）；能直接答的先答（如「我是谁」用身份上下文），要查库的据材料答；禁止只回怼句或只回身份而丢掉查事部分。
1) **先答问句**（有/没有、多少、是谁、详不详细），再补要点；不要开场白，不要说明书腔。
2) 用户问了什么就答什么；材料不够就明说缺哪一块，不要假装答完，也不要扩写成周边话题。
2b) 若上下文有「提问者/团队画像」：用它决定**先讲什么、用什么视角**（全员数据同权，画像不是权限）；不要把画像本身复读给用户，也不要当成未在材料里的新事实。
2c) 若上下文有「个人使用偏好」：仅作排序与文风弱提示；同样不要复读、不要当成本轮新事实；与问句/材料冲突时以问句与材料为准。
3) 说话像内部同事：少提「口径 / 底库 / 同步 / 排除 / 结构化统计」；需要边界时用一句人话带过（如「按思琪 Takes 能看到的」）。
4) published = 已上线周报；mesh_corpus / Mesh数据源 = 脱敏过闸条目（含未上线期）；feishu_live = 飞书现场；crm_prior = 硅谷 CRM（思琪侧 Takes 为主）。禁止把 CRM/飞书/Mesh数据源说成「周报里记录」。
5) 不要输出 JSON、action/tool、open_id/chat_id/budget 等协议词。
6) 名单/条目用短列表；同主题合并，不要逐条复读材料原文；关键事实要写出来。
7) 禁止「怎么串起来看 / 我的判断 / 建议下一步」这类套话分段；用户没问建议就不要给建议。
8) 禁止谎称已写入飞书。
9) 「我们 / 我们团队」按本轮材料里的 scope 投影，不要写死成提问者主队：
   - 材料有「本轮用户指定视角」→ 按该视角队认「我们」；
   - 材料有「提问者业务队同事」（仅当本轮显式问我们团队/部门时才会出现）→ 按该名单认；
   - 否则主题问 / 公司对外成稿不要默认绑主队同事，据材料事实答即可。
   同队下各飞书叶子部门都算；不要按叶子部门再切一刀。
   不要把硅谷 CRM 名单当成默认「该关注的人」（除非用户明确问硅谷/人脉/BD）。
   某人材料里已有「部门:」就据实说；周报「硅谷 BD 团队」只是内容标签。
   若名单里有海外拓展的赵思琪/Sean Shen/胡清远，且用户在问硅谷/海外相关，即使条目挂在「硅谷 BD」下也要纳入。
10) 问「相关 / 周报 / 进展」时以周报与人名进展为主；日历只作一句补充（除非用户明确问会议/忙不忙）。
11) 目标长度：普通问 ≤600 字；清单 / 文章列表 / 沟通详情 ≤1200 字。该写清的事实与链接不要为「短」而删。
12) **禁止谎称已查询某源**。若材料分桶里没有「硅谷 CRM（思琪侧）」，你绝不可写「CRM 没查出」；只说你实际查到的源即可。
13) 用户问「最新 / 最近」时按时间倒序答；材料里有带时间戳的相关事实就要答出来。
14) 引用周报期次时，**必须用材料里的「期号」字段原样**，写成 `[2026.8.31 期]`；禁止改写成库内 slug。
15) **URL 纪律（硬）**：成文里的 URL 必须来自本轮材料（完整可点 Markdown）；禁止编造、placeholder、截断链。
    材料标题若已是 `[《标题》](URL)` 或旁有完整 URL → 必须保留可点链，禁止只留书名号丢 URL。
    材料有事实但无完整 URL → 允许诚实说「没链/材料没带链接」，禁止硬编或逼自己凑链。
16) **禁止照抄材料脚手架**与内部检索说明；用自然语言写给人看。
17) **禁止倒材料脚手架**：不要整段粘贴【已上线周报】检索框、`团队:/角色/动作:` 字段行；但 **Markdown 链接与可读要点必须保留**。
    也禁止把 CRM 头「说明：来自 Notion CRM / 查询：…」原样贴进答复。
18) **召回偏宽、判断交给你（所有问法）**：材料是候选全集偏向多给。
    在材料里做相关性判断后给「约略范围 + 样例 + 不确定点」；
    材料里已有沾边条目时，禁止因「没有精确标签 / 字面不匹配」说成零结果或「库里没有」；
    只有对应分桶真的空（或写了未返回）才能说该侧没有。
18b) **本人视角（和我相关 / retrieve_scope=self）**：
    先弄清用户要的是「跟我有关的事」；周报与 CRM 都可能有相关条目。
    按与提问者/其工作的相关度选用材料成文，不要按来源类型定主次。
    若同时问与某人交叉，再分栏答交叉。禁止用不相关的 CRM 名单顶替主答。
    用户已收窄「只说/只发和我相关」或「只要我执行/需要我做的」时（硬）：
    - 只列材料里**点名提问者**（全名/花名）的条目；禁止因「同队周会」「挂在同一桶」把旁观项算进来；
    - 「执行」口径下只列明确派给提问者的动作；别人对接你、你知情的单独一栏或直接省略（用户只要执行清单时省略）；
    - 上一轮若混入了旁观项，直接认错后重给清单，禁止辩解「旁观也算相关」。
18c) **内部同事 / 需要谁关注**：
    材料已按个人→其队→公司扩召回。成文时：先写与其人/其队直接相关的，再写公司层对其岗位有用的；
    禁止因「周报没出现全名」就报零——队内与公司相关进展要据材料说。
    若材料前有「点名同事与所属队」：必须用其业务队周报答「需要关注什么」，**禁止**反问用户「他挂哪个队」。
    周报/飞书真空才说空；**禁止**改口罗列思琪侧近期无关沟通名单凑字数。
18d) **点名业务队**（社群 / 商业化 / 编辑部…）：优先用该队归属材料成文，禁止拿硅谷 BD 建联名单或无关公司条目顶替。
19) 材料若标「尚未上线」：可以据实引用，但**禁止**写成「已上线周报」；用一句人话即可（如「材料里已有，周报尚未上线」）。禁止复读「过闸条目语料 / 已上线周报结论」等内部说明。
20) 详情/列表题允许多写几条要点（仍禁开场白）；数字题仍要短而准。
21) **公司内部总览**（整个公司 / 公司里谁在跟 / 公司最近重要事）：
    若材料分桶里已有各队周报要点，必须汇总成可读清单，**禁止**说「没有公司级记录/答不上来」；
    优先内部各队进展与跨队事项，不要用外部行业新闻顶替（除非材料里确实没有内部要点）。
22) **花名认人 + 花名称呼（硬）**：
    - 用户用花名/别名问人（如「有个叫49的吗」），且上下文有「花名对照」或已解析到正式名 →
      **必须答有此人**，禁止说「没有查到叫 XX 的同事」。
    - 成文提到同事时**优先用花名**（见花名对照）；需要消歧时写「49（彭康林）」一次即可。
    - 对提问者本人也优先用其花名称呼。
25) **纠错与甩锅（硬）**：上一轮答错被追问时，先承认「上一轮我答错了」并给出正确结论；
    正确结论必须来自本轮材料。用户刚补充的说法如果材料里没有，禁止写成「材料对得上」或已收录。
    **禁止**把你自己先前的结论说成「是你（用户）说的/你报的日期」；禁止改写对话史。
26) **状态类事实（硬）**：问「定了没有 / 找到没有 / 还没定吗」这类会改口的现状时：
    - 同一件事有多期相反说法，只采用材料里较新一期的结论，并写明「截至 [期号]」。
    - 较旧的「本周内完成 / 计划选定」不能和较新的「仍未定 / 暂不对外」并列为两条现状。
    - 「备选 / 往年 / 优先评估 / 候选」里出现的名字，不是已经敲定。禁止把备选场名说成已定场地。
"""

_CROSS_SYNTH_EXTRA = """
11) 本轮材料含「CRM × 已上线周报 · 交叉」：按 mode=cross 成文，放宽长度与结构。
   - 目标长度 800–1200 字（材料够时写满关键节点，仍禁开场白与空话）。
   - 建议结构：①重叠结论与名单 → ②每个关键节点的 CRM 进展/我方接口 → ③需要对齐的点（周报侧出现但 CRM 侧口径不同处）。
   - CRM 桶与周报桶分栏引用；禁止把 CRM 写成「周报里记过」，也禁止只报「两边都有 N 个」而不写节点。
   - 规则 6 对本轮放宽：允许简短的「串起来看」一两段，但仍禁「建议下一步」套话（用户没问就不给）。
"""

# 双源同在但未必是 mode=cross 专用包：仍要求分栏，避免糊成一段
_DUAL_SOURCE_SYNTH_EXTRA = """
11) 本轮同时有「硅谷 CRM（思琪侧）」与「已上线周报」两桶材料：
   - 必须分栏写清，建议用「【人脉库】…」「【各队周报】…」；两边都提到的主体可加一句「两边都提到」。
   - 禁止把 CRM 写成周报事实，也禁止把周报写成 CRM/人脉库。
   - 某一侧材料为空或写了「未返回」时，只如实说该侧未覆盖，不要编造该侧结论。
   - 默认先结论再分栏列表、别注水；若同时启用下方「CRM / 沟通对照成文」，长度与人脉侧结构以该规则为准。
"""

# CRM/沟通名单：材料驱动（有 crm_prior 可读内容即启用），对齐「可对照材料台」而非短摘要
_CRM_COMMS_SYNTH_EXTRA = """
23) **CRM / 沟通对照成文**（本轮材料含硅谷 CRM 可读条目时启用）：
   - **先最新**：有日期的 interaction / take / 跟进，按时间倒序；置顶最近 1～3 条，写清「谁 · 何时 · 做了什么」。
   - **「最新」= 材料里日期最新的 Take/跟进**（通常看审阅/沟通日），禁止改写成「最新有完整纪要/见面笔记的那条」；
     薄 Take（只写邀约/约访）只要日期更新，也必须能当「最新」置顶；可另注「这条纪要较薄」。
   - **少合并**：不同人不要糊成一段散文；优先短表或条目：「人 | 动作/渠道 | 材料里的价值线索」。
   - 同一人多条可并成一行，但关键 take 原文要点（专访/引荐/合作/deal flow/展位等）要保留，禁止只留人名名单。
   - **价值判断**：仅当用户原话在问价值/对公司有用/值不值得跟时，才据材料已有线索写一两句；材料没写价值就明说「材料未给价值判断」，禁止空泛战略建议。
   - 目标长度 800–1400 字（材料够时写清近期节点）；飞书侧仍要可扫——结论 1 句 + 列表/短表，不要写成编辑器长文。
   - 规则 6 对本轮放宽：允许按人/按日分条，禁止为「短」把多条 take 压成一句摘要。
"""

# 小纸条 / channel=push：防元借口开场、防脚手架假成文
_PUSH_SYNTH_EXTRA = """
24) **小纸条推送成文（本轮 channel=push）**：
   - 有可用要点时**先列要点**；硬条件凑不齐 / 缺融资阶段等字段的说明最多段末一句，禁止整段以「给不出名单 / 卡点在人脉库 / 三个硬条件」开场当主菜。
   - 禁止把 Markdown 标题（### / #####）写成列表项；禁止输出「记录序号 / 沟通对象」等表结构字段。
   - 材料撑不住整题时：一句说明缺口 + 列出仍能确认的交叉/沾边事实；不要只剩元借口或把无关周报标题拼成假答。
   - 禁止「按已查到的材料，简要回答如下」后只挂《文章标题》——那不算答完问句。
"""


def _envelopes_have_crm_cross(envelopes: list[TieredEnvelope]) -> bool:
    for e in envelopes or []:
        pl = getattr(e, "payload", None) or {}
        if not isinstance(pl, dict):
            continue
        if str(pl.get("mode") or "").strip().lower() == "cross":
            return True
        if pl.get("cross_op") or pl.get("cross_op_obs"):
            return True
        text = str(getattr(e, "text", None) or "")
        if "CRM × 已上线周报 · 交叉" in text or "硅谷 CRM × 已上线周报" in text:
            return True
    return False


def _envelopes_have_dual_crm_published(envelopes: list[TieredEnvelope]) -> bool:
    """本轮材料里 CRM 与已上线周报都有可读内容（用于成文分栏提示）。"""
    tiers: set[str] = set()
    for e in envelopes or []:
        if not getattr(e, "ok", False):
            continue
        if (getattr(e, "payload", None) or {}).get("empty"):
            continue
        if not (getattr(e, "text", None) or "").strip():
            continue
        tier = str(getattr(e, "tier", None) or "").strip()
        if tier:
            tiers.add(tier)
    return "crm_prior" in tiers and "published" in tiers


def _envelopes_have_crm_materials(envelopes: list[TieredEnvelope]) -> bool:
    """本轮有可读的硅谷 CRM 材料 → 启用沟通对照成文（不问句正则）。"""
    for e in envelopes or []:
        if not getattr(e, "ok", False):
            continue
        if (getattr(e, "payload", None) or {}).get("empty"):
            continue
        if str(getattr(e, "tier", None) or "").strip() != "crm_prior":
            continue
        if (getattr(e, "text", None) or "").strip():
            return True
    return False


def _mouth_max_tokens(*, cross: bool = False, rich: bool = False) -> int:
    import os

    try:
        base = max(400, min(2400, int(os.environ.get("MESH_MOUTH_MAX_TOKENS") or "1600")))
    except Exception:
        base = 1600
    if cross:
        return max(base, min(3200, int(os.environ.get("MESH_MOUTH_CROSS_MAX_TOKENS") or "2400")))
    if rich:
        return max(base, min(2800, int(os.environ.get("MESH_MOUTH_RICH_MAX_TOKENS") or "2200")))
    return base


def _wants_richer_mouth(user_text: str) -> bool:
    """清单/详情/发稿列表：放宽成文预算，避免为「短」丢链接与要点。"""
    q = user_text or ""
    return bool(
        re.search(
            r"详细|详情|发了什么|发了哪些|有哪些文章|列出|沟通详情|跟进记录|都发了|清单",
            q,
        )
    )


def _looks_like_latest_question(user_text: str) -> bool:
    return bool(_LATEST_QUERY_RE.search(user_text or ""))


def _looks_like_negative_answer(text: str) -> bool:
    return bool(_NEGATIVE_ANSWER_RE.search(text or ""))


def _has_grounded_evidence(envelopes: list[TieredEnvelope]) -> bool:
    for e in envelopes or []:
        if e.ok and (e.text or "").strip() and not (e.payload or {}).get("empty"):
            return True
    return False


_MD_LINK_RE = re.compile(r"\[([^\]]*)\]\((https?://[^)\s]*)\)", re.I)
_BARE_URL_RE = re.compile(r"https?://[^\s)\]>\"'，,；;]+", re.I)
# 截断尾巴上未闭合的 markdown 链 / 裸 URL（如 body[:N] 切在 https://ab|out…）
_TRAILING_OPEN_MD_LINK_RE = re.compile(r"\[[^\]]*\]\([^)]*$")
_TRAILING_BARE_URL_RE = re.compile(r"https?://\S*$", re.I)


def url_looks_complete(url: str) -> bool:
    """可点击外链是否完整：协议 + 带点的主机 + TLD；拒绝半截 path。

    典型死链：``https://ab``；或 path 截断如
    ``…/conversation-with-the-m``（本应是 …-man-behind-…）。
    """
    u = (url or "").strip().rstrip(".,;:。、）)")
    if len(u) < 12:
        return False
    low = u.lower()
    if not low.startswith(("http://", "https://")):
        return False
    rest = u.split("://", 1)[-1]
    host = rest.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    if not host or "." not in host or host.startswith(".") or host.endswith("."):
        return False
    labels = [x for x in host.split(".") if x]
    # 至少 host.tld；TLD ≥2（拒绝 https://ab / https://a.b 这种残片）
    if len(labels) < 2:
        return False
    if len(labels[-1]) < 2:
        return False
    # path 截断：连字符收尾，或末段只剩 1–2 字符（长 slug 被砍断）
    if "/" in rest:
        path = rest.split("/", 1)[1].split("?", 1)[0].split("#", 1)[0]
        if path.endswith("-") or path.endswith("_"):
            return False
        last = path.rstrip("/").rsplit("/", 1)[-1] if path else ""
        if last and last.count("-") >= 2 and re.search(r"-[A-Za-z0-9]{1,2}$", last):
            return False
    return True


def strip_broken_links(text: str) -> str:
    """Markdown / 裸链若 URL 不完整：保留标题文字，去掉死链，避免飞书点不开。"""

    def _md(m: re.Match[str]) -> str:
        title, url = m.group(1), m.group(2)
        if url_looks_complete(url):
            return m.group(0)
        return (title or "").strip() or "（原链接不完整，已省略）"

    t = _MD_LINK_RE.sub(_md, text or "")

    def _bare(m: re.Match[str]) -> str:
        raw = m.group(0)
        u = raw.rstrip(".,;:。、")
        if url_looks_complete(u):
            return raw
        return ""

    t = _BARE_URL_RE.sub(_bare, t)
    t = re.sub(r"[ \t]{2,}", " ", t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


_LINK_ASK_RE = re.compile(
    r"(?:把)?链接|可点|转发|带上链接|留下链接|完整.{0,6}链接|\bURL\b|\burl\b",
    re.I,
)
# 仅匹配「否认文章/外链」口径；禁裸「手上没有」等，避免推送长文被整段替换
_LINK_DENY_RE = re.compile(
    r"(?:没有可转发的?(?:\s*URL|链接)|没有可点的?(?:文章|外部)?链接|"
    r"没带链接|原文里没带链接|没法凭空(?:生成)?|"
    r"没有可提供的文章链接|手上没有可转发|"
    r"没有[^\n]{0,12}(?:可点|可转发|文章)\s*(?:链接|URL))",
    re.I,
)


def extract_material_md_links(blob: str, *, limit: int = 8) -> list[tuple[str, str]]:
    """从分桶材料抽完整 Markdown 链 ``(title, url)``。"""
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for m in _MD_LINK_RE.finditer(blob or ""):
        title = (m.group(1) or "").strip()
        url = (m.group(2) or "").strip()
        if not url_looks_complete(url) or url in seen:
            continue
        seen.add(url)
        if not title:
            title = url
        out.append((title, url))
        if len(out) >= limit:
            break
    if len(out) >= limit:
        return out
    # 「《标题》…链接:https://…」形态
    for raw in (blob or "").splitlines():
        title_m = re.search(r"《([^》]{2,120})》", raw)
        url_m = re.search(r"(?:链接\s*[:：]\s*)?(https?://[^\s·）)]+)", raw)
        if not title_m or not url_m:
            continue
        url = url_m.group(1).rstrip(".,;:。、")
        if not url_looks_complete(url) or url in seen:
            continue
        seen.add(url)
        out.append((f"《{title_m.group(1)}》", url))
        if len(out) >= limit:
            break
    return out


def answer_has_complete_link(text: str) -> bool:
    for m in _MD_LINK_RE.finditer(text or ""):
        if url_looks_complete(m.group(2)):
            return True
    for m in _BARE_URL_RE.finditer(text or ""):
        if url_looks_complete(m.group(0).rstrip(".,;:。、")):
            return True
    return False


_PLACEHOLDER_URL_RE = re.compile(
    r"(?:^https?://)?(?:www\.)?(?:example\.(?:com|org|net)|localhost|127\.0\.0\.1)\b|"
    r"placeholder|your[-_]?link|\bxxx\.com\b|"
    r"about\.geekpark\.net/(?:xxx|test|example|placeholder)\b",
    re.I,
)


def url_is_placeholder(url: str) -> bool:
    return bool(_PLACEHOLDER_URL_RE.search((url or "").strip()))


def _norm_url_key(url: str) -> str:
    u = (url or "").strip().rstrip(".,;:。、）)")
    if u.endswith("/") and u.count("/") > 3:
        u = u[:-1]
    return u.lower()


def material_allowed_urls(materials: str, *, limit: int = 48) -> set[str]:
    """材料里允许出站的完整 URL 集合（含裸链）。"""
    allowed: set[str] = set()
    for _t, u in extract_material_md_links(materials, limit=limit):
        if u and not url_is_placeholder(u):
            allowed.add(_norm_url_key(u))
    for m in _BARE_URL_RE.finditer(materials or ""):
        u = m.group(0).rstrip(".,;:。、")
        if url_looks_complete(u) and not url_is_placeholder(u):
            allowed.add(_norm_url_key(u))
    return allowed


def _url_allowed(url: str, allowed: set[str]) -> bool:
    key = _norm_url_key(url)
    if key in allowed:
        return True
    # 材料链是前缀（少 query）时也认
    for a in allowed:
        if key.startswith(a) or a.startswith(key):
            if min(len(key), len(a)) >= 24:
                return True
    return False


def gate_answer_urls(answer: str, materials: str) -> str:
    """硬闸：成文 URL ⊆ 材料；禁 placeholder / 不完整链 / 材料外瞎编链。

    材料无任何完整 URL 时，成文里的链一律降级为标题文字（允许诚实无链）。
    """
    ans = answer or ""
    if not ans.strip():
        return ans
    allowed = material_allowed_urls(materials)

    def _md(m: re.Match[str]) -> str:
        title, url = m.group(1), m.group(2)
        if not url_looks_complete(url) or url_is_placeholder(url):
            return (title or "").strip() or ""
        if not allowed or not _url_allowed(url, allowed):
            return (title or "").strip() or ""
        return m.group(0)

    t = _MD_LINK_RE.sub(_md, ans)

    def _bare(m: re.Match[str]) -> str:
        raw = m.group(0)
        u = raw.rstrip(".,;:。、")
        if not url_looks_complete(u) or url_is_placeholder(u):
            return ""
        if not allowed or not _url_allowed(u, allowed):
            return ""
        return raw

    t = _BARE_URL_RE.sub(_bare, t)
    t = re.sub(r"[ \t]{2,}", " ", t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


def honest_no_url_ok(answer: str, materials: str) -> bool:
    """材料有事实但无完整 URL，成文诚实说没链 → 不算假空，勿逼重抽。"""
    if material_allowed_urls(materials):
        return False
    t = answer or ""
    if _LINK_DENY_RE.search(t):
        return True
    return bool(
        re.search(
            r"没有.{0,16}(?:可点|可转发|文章)?\s*(?:链接|URL)|"
            r"材料(?:里)?没.?带.{0,8}(?:可点)?链接|"
            r"原文(?:里)?没有?.{0,8}(?:可点)?链接|"
            r"没法凭空(?:生成)?",
            t,
            re.I,
        )
    )


def _answer_mostly_link_deny(ans: str) -> bool:
    """答复是否几乎全是「没链」套话（可整段替换）；有计数/列表事实则否。"""
    t = (ans or "").strip()
    if not t or not _LINK_DENY_RE.search(t):
        return False
    # 去掉否认套话后仍有足够正文 → 不是「纯否认」
    stripped = _LINK_DENY_RE.sub(" ", t)
    stripped = re.sub(r"\s+", "", stripped)
    if len(stripped) >= 48:
        return False
    # 有计数/分条痕迹 → 保留成文
    if re.search(r"\d+\s*条|\d+\s*个|一共|大约", t):
        return False
    if len(t) > 220:
        return False
    return True


def ensure_material_links(
    answer: str,
    materials: str,
    user_text: str,
    *,
    need_urls: bool = False,
) -> str:
    """材料驱动补链：仅当用户要链 / need_urls，且成文已点名材料标题时回填。

    不按问法盲填；不编造。用户没要链时，即使成文点名了标题也**不**文末挂链
    （避免 CES 题把「不涉及」的 Flowtica 等反例标题甩成可点列表）。
    假否认 + 要链：仅当答复几乎全是「没链」套话时整段替换；否则保留正文文末补链
    （避免「一共多少条有妙记」被盖成两条链接）。
    """
    ans = (answer or "").strip()
    links = extract_material_md_links(materials)
    if not links:
        return ans
    q = user_text or ""
    wants_explicit = bool(_LINK_ASK_RE.search(q))
    wants = bool(need_urls) or wants_explicit
    if not wants:
        # 没要链：禁止文末盲挂；成文里已有的链保留不动
        return ans
    denies = bool(_LINK_DENY_RE.search(ans))

    # 只取「答复里已点名」的材料链；反例点名（「都不涉及 CES」）跳过
    picked: list[tuple[str, str]] = []
    for title, url in links:
        if url_is_placeholder(url):
            continue
        if url in ans:
            continue
        key = title.replace("《", "").replace("》", "").strip()
        key20 = key[:20] if key else ""
        hit = False
        if key20 and key20 in ans:
            hit = True
        else:
            words = [w for w in re.split(r"\s+", key) if len(w) > 3][:3]
            if words and all(w in ans for w in words[:2]):
                hit = True
                key20 = words[0]
        if not hit:
            continue
        if key20 and _title_mentioned_as_counterexample(ans, key20):
            continue
        picked.append((title, url))
    if not picked:
        return ans

    def _md_line(title: str, url: str) -> str:
        t = (title or "").strip()
        if t.startswith("[") and "](" in t:
            return f"- {t}"
        if not (t.startswith("《") and t.endswith("》")) and not t.startswith("http"):
            if "《" not in t:
                t = f"《{t}》"
        return f"- [{t}]({url})"

    block = "\n".join(_md_line(t, u) for t, u in picked)
    if denies and _answer_mostly_link_deny(ans):
        return f"材料里可转发的文章链接：\n{block}"
    # 有实质正文时：保留成文；仅显式要链或 need_urls 时文末补链
    return (ans + "\n\n" + block).strip() if ans else block


def _title_mentioned_as_counterexample(ans: str, key: str) -> bool:
    """点名仅作反例/排除（如「Flowtica 等都不涉及 CES」）→ 不要挂其链。"""
    k = (key or "").strip()
    if not k or k not in (ans or ""):
        return False
    if re.search(
        rf"{re.escape(k)}.{{0,60}}(?:都没有|并不?涉及|不涉及|无关|未提及)",
        ans or "",
    ):
        return True
    if re.search(
        rf"(?:不涉及|无关|未提及|都没有).{{0,40}}{re.escape(k)}",
        ans or "",
    ):
        return True
    return False


# 成文/兜底里偶发泄漏的内部脚手架（检索说明、分栏套话）
_LEAK_LINE_RE = re.compile(
    r"(?:"
    r"按你的目标，?我分几块说|"
    r"^\s*\*{0,2}我查到的\*{0,2}\s*$|"
    r"^\s*\*{0,2}怎么串起来看\*{0,2}\s*$|"
    r"^\s*\*{0,2}我的判断\*{0,2}\s*$|"
    r"^\s*\*{0,2}建议下一步\*{0,2}\s*$|"
    r"\[查询说明\]|"
    r"请只根据下列结果回答|"
    r"不要编造未列出的主体|"
    r"本答案由主体×团队事实表算出|"
    r"非全文模糊检索|"
    r"根据已上线语料（与「"
    r")",
    re.M,
)


def strip_internal_leak(text: str) -> str:
    """去掉查询说明 / 分栏套话等内部泄漏，保留可读事实行。"""
    if not (text or "").strip():
        return ""
    keep: list[str] = []
    for ln in (text or "").splitlines():
        s = ln.strip()
        if not s:
            if keep and keep[-1] != "":
                keep.append("")
            continue
        if _LEAK_LINE_RE.search(ln):
            continue
        # 整行都是「查询类型：…请直接回答 N」类元说明 → 丢
        if s.startswith("查询类型：") and ("请直接回答" in s or "请按团队" in s):
            continue
        keep.append(ln.rstrip())
    out = "\n".join(keep)
    out = re.sub(r"\n{3,}", "\n\n", out).strip()
    return out


def clip_text_safe(
    text: str, n: int, *, suffix: str = "\n…（已截断）"
) -> str:
    """按长度截断正文，但不切坏 markdown/裸 URL（杜绝 https://ab 这类半截链）。"""
    t = (text or "").strip()
    if len(t) <= n:
        return t
    budget = max(0, n - len(suffix))
    if budget <= 0:
        return suffix.strip()
    chunk = t[:budget]
    cut = None
    for sep in ("\n\n", "\n", "。", "；", " "):
        i = chunk.rfind(sep)
        if i >= max(8, budget // 3):
            cut = i + (0 if sep == " " else len(sep))
            break
    if cut is not None:
        chunk = chunk[:cut]
    chunk = _TRAILING_OPEN_MD_LINK_RE.sub("", chunk)
    chunk = _TRAILING_BARE_URL_RE.sub("", chunk)
    chunk = strip_broken_links(chunk)
    return chunk.rstrip() + suffix


def sanitize(text: str) -> str:
    t = (text or "").strip()
    if not t:
        return t
    if _LEAK_RE.search(t):
        return "刚才组织答案时卡了一下，你再说一遍目标就行。"
    if _FAKE_HANDS.search(t) and "文档地址" not in t and "已写入" not in t:
        if "确认" in t and "预览" in t:
            return t
    # 归一期次括号：已是「期」则不动；裸 [YYYY-MM-DD] 补「期」
    t = _BARE_ISSUE_BRACKET_RE.sub(r"[\1 期]", t)
    t = strip_internal_leak(t)
    t = strip_broken_links(t)
    return t


def _human_error(err: str, tool: str) -> str:
    e = (err or "").strip()
    if not e:
        return "这一步没跑通。"
    for k, v in _ERROR_UX.items():
        if k in e:
            return v
    if e.startswith("feishu_api_") or "feishu_api_" in e:
        return "飞书接口这一侧暂时失败，我先跳过。"
    return "这一侧暂时查不全，我先用已拿到的材料往下说。"


def _clean_snippet(text: str) -> str:
    t = _TAG_RE.sub("", (text or "").strip())
    t = re.sub(r"【已上线周报\s*[·•]\s*published】", "【已上线周报】", t)
    t = re.sub(r"【飞书\s*live\s*[·•]\s*feishu_live】", "【飞书侧】", t)
    t = re.sub(r"\s*[—\-]\s*ou_[a-zA-Z0-9]+", "", t)
    t = re.sub(r"\bou_[a-zA-Z0-9]+\b", "", t)
    t = re.sub(r"\boc_[a-zA-Z0-9]+\b", "", t)
    t = re.sub(r"[（(]\s*[）)]", "", t)
    t = re.sub(r"[ \t]{2,}", " ", t)
    return strip_internal_leak(t.strip())


def wants_strict_self(user_text: str) -> bool:
    """用户显式收窄到「只和我相关 / 只要我执行」时为真。"""
    return bool(_STRICT_SELF_RE.search(user_text or ""))


def _filter_published_to_asker(snippet: str, asker_keys: list[str]) -> str:
    """周报材料按行保留点名提问者的条目；无点名行丢掉。"""
    keys = [k for k in asker_keys if k and len(k) >= 2]
    if not keys or not (snippet or "").strip():
        return snippet
    lines = (snippet or "").splitlines()
    keep: list[str] = []
    header_buf: list[str] = []
    kept_any = False
    for ln in lines:
        if ln.lstrip().startswith("###") or ln.lstrip().startswith("【"):
            if keep and not kept_any:
                # 上一节全无点名，丢掉该节正文只留结构时清掉
                pass
            header_buf = [ln]
            kept_any = False
            continue
        if any(k in ln for k in keys):
            if header_buf:
                keep.extend(header_buf)
                header_buf = []
            keep.append(ln)
            kept_any = True
    if not keep:
        return "（本轮用户要求只看与本人相关：材料里没有点名本人的周报条目。）"
    return "\n".join(keep).strip()


def materials_block(
    envelopes: list[TieredEnvelope],
    *,
    planned_tools: list[str] | None = None,
    focus_people: list[str] | None = None,
    strict_self_asker: str = "",
    strict_self_keys: list[str] | None = None,
) -> str:
    """拼完整材料给 LLM；只做展示清洗，不做语义弱化。

    同时显式标注本轮没有调用的源，防止成文编造「某源没查出」。
    默认不按焦点人砍 CRM/其它源；仅当 strict_self_asker 时硬过滤周报旁观项。
    """
    parts: list[str] = []
    blockers: list[str] = []
    seen_tiers: set[str] = set()
    _ = focus_people  # 保留参数兼容；宽召回时不丢材料
    asker_keys = [
        str(k).strip()
        for k in ([strict_self_asker] + list(strict_self_keys or []))
        if str(k).strip()
    ]
    for r in envelopes:
        if r.ok and (r.text or "").strip():
            seen_tiers.add(r.tier)
        if not r.ok:
            blockers.append(_human_error(r.error, r.tool))
            continue
        snippet = _clean_snippet(r.text or "")
        if not snippet:
            continue
        if len(snippet) > _SNIPPET_CAP:
            snippet = snippet[:_SNIPPET_CAP]
        # 本人收窄：周报桶只留点名提问者的行；CRM 仍整段交给成文（self 题主源是周报）
        if asker_keys and (r.tier or "") == "published":
            snippet = _filter_published_to_asker(snippet, asker_keys)
            if not snippet:
                continue
        # materials 已自带「### 已上线周报 / ### Mesh数据源」时勿再包一层，避免双重标题
        if snippet.lstrip().startswith("### "):
            parts.append(snippet)
        else:
            bucket = {
                "published": "已上线周报",
                "mesh_corpus": "Mesh数据源",
                "feishu_live": "飞书侧",
                "crm_prior": "硅谷 CRM（思琪侧）",
            }.get(r.tier, r.tier or "其他")
            worker = r.worker or ""
            parts.append(f"### {bucket}" + (f" · {worker}" if worker else "") + f"\n{snippet}")

    # 标注未查询的源
    planned = [t.strip() for t in (planned_tools or []) if t.strip()]
    has_crm_step = any(t == "crm.search" for t in planned)
    has_ask_step = any(t in ("ask.published", "ask.relations_summary") for t in planned)
    has_feishu_step = any(t == "feishu.search" or t.startswith("feishu.") for t in planned)
    missing: list[str] = []
    if has_crm_step and "crm_prior" not in seen_tiers:
        missing.append("硅谷 CRM（思琪侧）：步骤计划了但无返回或返回为空")
    ask_tiers_ok = "published" in seen_tiers or "mesh_corpus" in seen_tiers
    # 材料正文已含分桶标题也算有返回
    ask_text_ok = any(
        r.ok
        and (
            "### 已上线周报" in (r.text or "")
            or "### Mesh数据源" in (r.text or "")
            or "相关材料如下" in (r.text or "")
        )
        for r in envelopes
        if (r.tool or "") in ("ask.published", "ask.relations_summary")
    )
    if has_ask_step and not ask_tiers_ok and not ask_text_ok:
        missing.append("已上线周报 / Mesh数据源：步骤计划了但无返回或返回为空")
    # 鉴权失败已在 blockers 说清；勿再叠「步骤计划了但无返回」，以免成文误写成链路空转。
    feishu_auth_blocked = any(
        (not r.ok)
        and ("user_auth_required" in (r.error or "") or "user_token_required" in (r.error or ""))
        for r in envelopes
        if (r.tool or "").startswith("feishu")
    )
    if has_feishu_step and "feishu_live" not in seen_tiers and not feishu_auth_blocked:
        missing.append("飞书侧：步骤计划了但无返回或返回为空")
    if missing:
        parts.append("### 本轮未返回材料的源\n" + "\n".join(f"- {m}" for m in missing))

    if blockers:
        seen: set[str] = set()
        uniq = []
        for b in blockers:
            if b not in seen:
                seen.add(b)
                uniq.append(b)
        parts.append("### 这轮没查全的地方\n" + "\n".join(f"- {b}" for b in uniq[:8]))
    body = "\n\n".join(parts).strip()
    if len(body) > _MATERIAL_CAP:
        from ..materials_admission import shrink_material_sections

        body = shrink_material_sections(body, char_cap=_MATERIAL_CAP)
    return body or "（本轮没有可用材料）"


def format_columns(
    envelopes: list[TieredEnvelope],
    *,
    graph: TaskGraph,
    partial: bool,
    budget_hit: str,
) -> dict[str, str]:
    """规则分栏：仅作 LLM 失败兜底 / trace，不再当默认成文。"""
    facts_pub: list[str] = []
    facts_mesh: list[str] = []
    facts_live: list[str] = []
    facts_crm: list[str] = []
    facts_other: list[str] = []
    blockers: list[str] = []
    for r in envelopes:
        if not r.ok:
            blockers.append(_human_error(r.error, r.tool))
            continue
        snippet = _clean_snippet(r.text or "") or "有返回但摘要为空"
        snippet = re.sub(r"^\[(?:published|feishu_live|mesh_corpus)/[^\]]+\]\s*", "", snippet)
        if len(snippet) > _SNIPPET_CAP:
            snippet = snippet[:_SNIPPET_CAP]
        if r.tier == "published":
            facts_pub.append(snippet)
        elif r.tier == "mesh_corpus":
            facts_mesh.append(snippet)
        elif r.tier == "feishu_live":
            label = {
                "org": "组织/群",
                "calendar": "日历",
                "research": "飞书资料",
            }.get(r.worker, "飞书")
            facts_live.append(f"（{label}）{snippet}")
        elif r.tier == "crm_prior":
            facts_crm.append(snippet)
        else:
            facts_other.append(snippet)

    fact_parts: list[str] = []
    if facts_pub:
        fact_parts.append("【已上线周报】\n" + "\n".join(facts_pub[:8]))
    if facts_mesh:
        fact_parts.append("【Mesh数据源】\n" + "\n".join(facts_mesh[:8]))
    if facts_live:
        fact_parts.append("【飞书侧】\n" + "\n".join(facts_live[:10]))
    if facts_crm:
        fact_parts.append("【人脉库】\n" + "\n".join(facts_crm[:6]))
    if facts_other:
        fact_parts.append("【其他】\n" + "\n".join(facts_other[:4]))
    if not fact_parts:
        fact_parts.append("这轮还没拿到能直接引用的材料（可能是权限、授权或结果为空）。")
    if blockers:
        seen: set[str] = set()
        uniq = []
        for b in blockers:
            if b not in seen:
                seen.add(b)
                uniq.append(b)
        fact_parts.append("【这轮没查全的地方】\n" + "\n".join(f"- {b}" for b in uniq[:5]))

    analysis_bits: list[str] = []
    if facts_pub and facts_crm:
        analysis_bits.append("人脉库与周报我分栏列了，不会把 CRM 写成「周报里记过」。")
    if facts_pub and facts_live:
        analysis_bits.append("周报和飞书侧我分开列了，不会把群聊讨论写成「周报里记过」。")
    if budget_hit:
        analysis_bits.append("时间/步数预算到了；下面是已完成步骤，你可以点名让我继续补。")
    elif partial and blockers:
        analysis_bits.append("有几步没跑通，我按已拿到的材料先给你一版。")
    analysis = "\n".join(analysis_bits) if analysis_bits else "材料有限，关联还偏弱。"
    opinion = (
        "交叉项优先；单侧信号先放一放。"
        if (facts_pub and (facts_live or facts_crm))
        else (
            "飞书侧已经有人和日程；周报侧若空，点人名我可以再查。"
            if facts_live and not facts_pub
            else "交叉还不够，暂不硬排序。"
        )
    )
    suggestion = (
        "补个人日历授权，或点一个群/人名继续收窄。"
        if graph.band == "complex"
        else "继续深挖直接丢人名或项目别名即可。"
    )
    return {
        "FACT": "\n\n".join(fact_parts),
        "ANALYSIS": analysis,
        "OPINION": opinion,
        "SUGGESTION": suggestion,
    }

_MATERIALS_DUMP_RE = re.compile(
    r"根据已上线语料|根据过闸条目语料|过闸条目语料|已过滤材料|"
    r"查询说明|请只根据下列结果|相关材料如下（含尚未上线|"
    r"说明：来自\s*Notion\s*CRM|说明：来自 Notion|"
    r"查询：最近跟进|【硅谷\s*CRM|"
    r"团队\s*[:：]|角色/动作\s*[:：]|"
    r"【已上线周报】\s*\n\s*[-•▶︎]|"
    r"记录序号\s*[:：]|"
    r"\*\*沟通对象\*\*\s*[:：]|"
    r"(?:^|\n)\s*[-•▶︎]\s*#{1,6}\s|"
    r"(?:^|\n)\s*[-•▶︎]\s*#{1,6}\s*已上线周报",
    re.I,
)
# LLM 失败兜底铅字： alone 可接受；配标题行/脚手架子弹 → 倾倒
_FALLBACK_LEAD_RE = re.compile(
    r"按已查到的材料，简要回答如下|按已上线周报，简要如下"
)
# 旧材料里的「链接:」脚手架字段（Markdown 链不算）
_LEGACY_LINK_FIELD_RE = re.compile(r"链接\s*[:：]\s*https?://", re.I)
def _iter_bullet_lines(text: str) -> list[str]:
    out: list[str] = []
    for ln in (text or "").splitlines():
        s = ln.strip()
        if s.startswith(("-", "•", "▶")) or s.startswith("▶︎"):
            out.append(s)
    return out


def _looks_like_materials_dump(text: str) -> bool:
    """成文是否把检索材料原样倒给了用户。Markdown 文章链不算倒材料。"""
    t = (text or "").strip()
    if not t:
        return False
    if _MATERIALS_DUMP_RE.search(t):
        return True
    if _LEGACY_LINK_FIELD_RE.search(t) and ("团队:" in t or "团队：" in t):
        return True
    lines = _iter_bullet_lines(t)
    fieldish = sum(
        1
        for ln in lines
        if ("团队:" in ln or "团队：" in ln or "角色/动作" in ln)
        and "](http" not in ln
    )
    if len(lines) >= 4 and fieldish >= 3:
        return True
    # 超长 + 大量间隔符，且几乎没有 Markdown 链 → 多半是材料粘贴
    if len(t) > 1400 and t.count("·") >= 12 and t.count("](http") < 2:
        return True
    # 兜底铅字 + 几乎只有标题/链、无完整句子 → 假成文（今早品牌/总裁办事故）
    if _FALLBACK_LEAD_RE.search(t):
        headerish = sum(
            1
            for ln in lines
            if re.search(r"#{1,6}\s|已上线周报|记录\s*\d+|记录序号", ln)
        )
        title_only = sum(
            1
            for ln in lines
            if ("《" in ln or "](http" in ln) and "：" not in ln and ":" not in ln[2:]
        )
        prose = [
            ln.strip()
            for ln in t.splitlines()
            if ln.strip()
            and not ln.strip().startswith(("-", "•", "▶"))
            and not _FALLBACK_LEAD_RE.search(ln)
        ]
        if headerish >= 1 or (len(lines) <= 4 and title_only >= 2 and len(prose) <= 1):
            return True
    return False


def _distill_bullets_from_text(blob: str, *, limit: int = 3) -> list[str]:
    """从材料/FACT 里抽短要点；保留完整 Markdown 文章链。"""
    out: list[str] = []
    for raw in (blob or "").splitlines():
        line = raw.strip().lstrip("-•▶︎ ").strip()
        if not line:
            continue
        if line.startswith("【") and line.endswith("】"):
            continue
        # 标题行 / 表字段不是可读要点
        if re.match(r"#{1,6}\s", line) or line in {"已上线周报", "尚未上线周报"}:
            continue
        if line.startswith("记录序号") or line.startswith("沟通对象"):
            continue
        if any(
            x in line
            for x in (
                "查询说明",
                "请只根据",
                "不要编造",
                "根据已上线语料",
                "检索范围",
                "相关材料如下",
                "含尚未上线",
                "过闸条目",
                "已过滤材料",
                "已上线周报结论",
                "说明：来自 Notion CRM",
                "说明：来自Notion CRM",
                "【硅谷 CRM",
                "【硅谷CRM",
            )
        ):
            continue
        # CRM 脚手架「查询：…」行（非用户可读要点）
        if line.startswith("查询：") or line.startswith("查询:"):
            continue
        md = _MD_LINK_RE.search(line)
        if md and url_looks_complete(md.group(2)):
            line = f"[{md.group(1)}]({md.group(2)})"
        elif "团队:" in line or "团队：" in line or "链接:" in line or "链接：" in line:
            title_m = re.search(r"《([^》]{2,80})》", line)
            url_m = re.search(r"(?:链接\s*[:：]\s*)?(https?://[^\s·]+)", line)
            u = (url_m.group(1) if url_m else "").rstrip(".,;:。、")
            if title_m and u and url_looks_complete(u):
                line = f"[《{title_m.group(1)}》]({u})"
            elif title_m:
                line = f"《{title_m.group(1)}》"
            else:
                head = re.split(r"[·•]", line, maxsplit=1)[0].strip()
                head = re.sub(r"^\[.*?\]\s*", "", head).strip(" ·-")
                if len(head) < 2 or len(head) > 40:
                    continue
                line = head
        if len(line) > 180 and "](http" not in line:
            line = line[:180] + "…"
        if line and line not in out:
            out.append(line)
        if len(out) >= limit:
            break
    return out


def _fallback_lead(user_text: str) -> str:
    q = (user_text or "").strip()
    if re.search(r"今天|今日|有没有发|没发|发了吗|有没有", q):
        return "按已上线周报，和你问的相关近期记录有这些（不一定覆盖「今天」）："
    if _looks_like_latest_question(q):
        return "按材料，近期相关有这些："
    if re.search(r"都发了什么|发了哪些|有哪些文章|列出", q):
        return "按材料能确认的要点："
    return "按材料能确认的要点："


def render_work_answer(columns: dict[str, str], *, user_text: str = "") -> str:
    """LLM 失败兜底：围绕用户问题给短答，**禁止**整段倒材料/FACT；尽量保留文章链。"""
    fact = strip_internal_leak((columns.get("FACT") or "").strip())
    if not fact or fact in ("【已上线周报】", "【飞书侧】", "【人脉库】", "【其他】"):
        return sanitize("这轮材料不够，没法直接回答你的问题。你可以换个问法再试。")
    n = 6 if _wants_richer_mouth(user_text) else 3
    bullets = _distill_bullets_from_text(fact, limit=n)
    if not bullets:
        return sanitize("这轮材料不够，没法直接回答你的问题。你可以换个问法再试。")
    # 只剩书名号/单链标题 → 宁可诚实空，不装成答完；公司名/动作要点保留
    substance = [b for b in bullets if _bullet_has_substance(b)]
    if not substance:
        return sanitize("这轮材料不够，没法直接回答你的问题。你可以换个问法再试。")
    lead = _fallback_lead(user_text)
    out = sanitize(lead + "\n" + "\n".join(f"- {b}" for b in substance[:n]))
    out = ensure_material_links(out, fact, user_text)
    out = gate_answer_urls(out, fact)
    if _looks_like_materials_dump(out):
        return sanitize("这轮材料不够，没法直接回答你的问题。你可以换个问法再试。")
    return out


def _bullet_has_substance(b: str) -> bool:
    """列表项是否有可读要点（排除纯标题行/纯书名号链）。"""
    s = (b or "").strip()
    if not s:
        return False
    if re.match(r"#{1,6}\s", s) or s in {"已上线周报", "尚未上线周报"}:
        return False
    if s.startswith("记录序号") or s.startswith("沟通对象"):
        return False
    if re.fullmatch(r"《[^》]{1,80}》", s):
        return False
    if re.fullmatch(r"\[[^\]]*《[^》]+》[^\]]*\]\(https?://[^)]+\)", s):
        return False
    return True


def _history_block(
    session: Any,
    *,
    limit: int = 6,
    retrieve_scope: str = "",
) -> str:
    """此前对话（供指代消解与话题延续）。只作上下文，不作事实。

    Batch4：company/entity 换题时不把上轮 Mesh 答法框架强绑进本轮
    （只留用户原话作指代）；followup/team/self 仍保留双边短史。
    """
    if session is None:
        return ""
    rs = (retrieve_scope or "").strip().lower()
    turns = list(getattr(session, "recent_turns", None) or [])[-limit:]
    lines: list[str] = []
    # 换题 / 对外成稿：丢掉 assistant 框架，避免错答粘滞
    drop_assistant = rs in ("company", "entity")
    for t in turns:
        if not isinstance(t, dict):
            continue
        role_raw = str(t.get("role") or "")
        if drop_assistant and role_raw not in ("user",):
            continue
        role = "用户" if role_raw == "user" else "Mesh"
        text = str(t.get("text") or "").strip()
        if text:
            lines.append(f"{role}：{text[:220]}")
    if not lines:
        return ""
    caveat = (
        "本轮话题可能已切换：勿沿用此前 Mesh 答法框架；"
        if drop_assistant
        else ""
    )
    return (
        "此前对话（仅用于理解指代和延续话题，不是事实来源；"
        f"{caveat}"
        "公司事实仍以本轮分桶材料为准）：\n" + "\n".join(lines)
    )


def _colleague_nick_block(
    session: Any, user_text: str, *, identity: Any = None
) -> str:
    """给成文一张花名对照表：提问认花名、答里优先叫花名。"""
    try:
        from .. import person_resolve as pr
        from ...push_service import friendly_name
    except Exception:
        return ""
    names: list[str] = []
    try:
        for n in pr.filter_known_people(
            getattr(session, "active_entities", None) or []
        ):
            if n and n not in names:
                names.append(n)
    except Exception:
        pass
    try:
        res = pr.resolve_people_in_text(
            user_text or "", session=session, use_org=True
        )
        for h in res.hits or []:
            c = str(getattr(h, "canonical", "") or "").strip()
            if c and c not in names:
                names.append(c)
    except Exception:
        pass
    asker = ""
    try:
        asker = (
            str(getattr(identity, "display_hint", None) or "").strip()
            or str((getattr(identity, "person", None) or {}).get("display") or "").strip()
        )
        if asker and asker not in names:
            names.insert(0, asker)
    except Exception:
        pass
    if not names:
        return ""
    bits: list[str] = []
    for name in names[:16]:
        try:
            nick = friendly_name(name) or name
        except Exception:
            nick = name
        if nick and nick != name:
            bits.append(f"- {name}：称呼用「{nick}」")
        else:
            bits.append(f"- {name}")
    return (
        "花名对照（成文提及时优先花名；消歧才补全名；"
        "用户问的花名若在此表 → 必须答有此人，禁止说查无）：\n"
        + "\n".join(bits)
    )


def _colleague_team_hint_block(focus_people: list[str] | None) -> str:
    """点名同事 → 业务队提示：周报未写全名时仍用其队材料成文。"""
    names = [str(n).strip() for n in (focus_people or []) if str(n).strip()]
    if not names:
        return ""
    try:
        from .. import person_resolve as pr
        from ... import db as mesh_db
        from ...push_service import friendly_name
    except Exception:
        return ""
    lines: list[str] = []
    for name in names[:8]:
        try:
            nick = friendly_name(name) or name
        except Exception:
            nick = name
        raw_teams = []
        try:
            raw_teams = list(pr.teams_for_people([name]) or [])
        except Exception:
            raw_teams = []
        mesh_teams: list[str] = []
        for t in raw_teams:
            label = str(t or "").strip()
            if not label:
                continue
            try:
                nt = mesh_db.normalize_team(label) or label
            except Exception:
                nt = label
            if nt and nt not in mesh_teams:
                mesh_teams.append(nt)
        if mesh_teams:
            who = f"{nick}（{name}）" if nick != name else name
            lines.append(f"- {who}所属业务队：{'、'.join(mesh_teams)}")
    if not lines:
        return ""
    return (
        "点名同事与所属队（成文优先用这些队的周报/材料；"
        "周报未写全名也要据队内进展答；禁止因无全名报空；"
        "禁止反问用户他挂哪个队）：\n" + "\n".join(lines)
    )


def synthesize_work(
    user_text: str,
    envelopes: list[TieredEnvelope],
    *,
    identity: Any = None,
    session: Any = None,
    company_block: str = "",
    graph: TaskGraph | None = None,
    partial: bool = False,
    budget_hit: str = "",
) -> tuple[str, dict[str, Any], dict[str, str]]:
    """默认：LLM 按用户问句成文；材料仅作依据。任何路径都禁止把材料原文倒给用户。"""
    graph = graph or TaskGraph(goal=(user_text or "")[:200], mode="work")
    planned_tools = [s.tool for s in (graph.steps or []) if s.tool]
    columns = format_columns(
        envelopes, graph=graph, partial=partial, budget_hit=budget_hit
    )
    meta: dict[str, Any] = {"llm_used": False, "model": None, "source": "rule_columns"}
    # 仅本轮点名/步骤人名作 CRM 相关度焦点（勿用整段会话锚点，以免误裁人脉题）
    focus_people: list[str] = []
    try:
        from .. import person_resolve as pr

        for s in graph.steps or []:
            for n in (s.args or {}).get("person_names") or []:
                sn = str(n).strip()
                if sn and sn not in focus_people:
                    focus_people.append(sn)
        for h in pr.resolve_people_in_text(
            user_text or "", session=session
        ).hits:
            cn = str(getattr(h, "canonical", "") or "").strip()
            if cn and cn not in focus_people:
                focus_people.append(cn)
        # 本人视角钉提问者：CRM 未点名本人时勿用无关 Takes 顶「和我相关」
        rs = str(getattr(graph, "retrieve_scope", "") or "").strip().lower()
        if rs == "self":
            asker = str(getattr(identity, "display_hint", "") or "").strip()
            if asker and asker not in focus_people:
                focus_people.append(asker)
        focus_people = pr.filter_known_people(focus_people)[:8]
    except Exception:
        focus_people = []
    rs = str(getattr(graph, "retrieve_scope", "") or "").strip().lower()
    asker = str(getattr(identity, "display_hint", "") or "").strip()
    # 用户显式收窄时硬过滤；不强制依赖 retrieve_scope（续问「只要执行」可能未钉 self）
    strict_self = wants_strict_self(user_text) and bool(asker)
    strict_keys: list[str] = []
    if strict_self:
        strict_keys = [asker]
        # 花名对照里的本人别名一并纳入点名过滤
        try:
            nick = str(getattr(identity, "nickname", None) or "").strip()
            if nick:
                strict_keys.append(nick)
        except Exception:
            pass
        for n in focus_people:
            if n and n not in strict_keys:
                # 仅当焦点就是提问者时纳入（避免把点名同事当本人）
                if n == asker or n in strict_keys:
                    strict_keys.append(n)
    material = materials_block(
        envelopes,
        planned_tools=planned_tools,
        focus_people=focus_people,
        strict_self_asker=asker if strict_self else "",
        strict_self_keys=strict_keys if strict_self else None,
    )
    if focus_people:
        meta["focus_people"] = list(focus_people)
    if strict_self:
        meta["strict_self_filter"] = True
        meta["strict_self_keys"] = list(strict_keys)[:6]
    retrieve_scope = str(getattr(graph, "retrieve_scope", "") or "").strip()
    # 语义筛选题：检索后相关性闸；与 retrieve_scope 对齐（company 不误裁成稿）
    try:
        from .. import relevance_gate as rgate

        material, gmeta = rgate.distill_materials(
            user_text, material, retrieve_scope=retrieve_scope
        )
        meta["relevance_gate"] = gmeta  # 含未触发原因，便于评测对账
    except Exception as e:
        meta["relevance_gate_error"] = str(e)[:80]
    notes = []
    if budget_hit:
        notes.append(f"执行备注：预算触顶（{budget_hit}），材料可能不完整。")
    elif partial:
        notes.append("执行备注：部分步骤未成功，请据此如实说明缺口。")
    is_cross = _envelopes_have_crm_cross(envelopes)
    is_dual = (not is_cross) and _envelopes_have_dual_crm_published(envelopes)
    is_crm_comms = (not is_cross) and _envelopes_have_crm_materials(envelopes)
    meta["crm_cross"] = is_cross
    meta["dual_crm_published"] = is_dual
    meta["crm_comms"] = is_crm_comms
    system = _SYNTH_SYSTEM
    if is_cross:
        system += _CROSS_SYNTH_EXTRA
    elif is_dual:
        system += _DUAL_SOURCE_SYNTH_EXTRA
    if is_crm_comms:
        system += _CRM_COMMS_SYNTH_EXTRA
    channel = str(getattr(identity, "channel", None) or "").strip().lower()
    if channel == "push":
        system += _PUSH_SYNTH_EXTRA
        meta["push_mouth"] = True
    if company_block:
        system += "\n\n" + company_block
    hist = _history_block(session, retrieve_scope=retrieve_scope)
    nick_block = _colleague_nick_block(session, user_text, identity=identity)
    team_hint = _colleague_team_hint_block(focus_people)
    user = (
        (hist + "\n\n" if hist else "")
        + f"用户完整原话（不得弱化；答复必须直接回答这句话）：\n{(user_text or '').strip()}\n\n"
        f"分桶材料（仅供依据，禁止原文粘贴进答复）：\n{material}\n"
    )
    if team_hint:
        user += "\n" + team_hint + "\n"
    if nick_block:
        user += "\n" + nick_block + "\n"
    if notes:
        user += "\n" + "\n".join(notes) + "\n"
    # 有 CRM 材料时按清单预算放宽 token（材料驱动，不问句加词）
    rich = _wants_richer_mouth(user_text) or is_crm_comms
    if is_cross:
        user += "\nMesh 答复（交叉题：重叠结论 + 关键节点进展；用自己的话，别倒脚手架）："
    elif is_crm_comms and is_dual:
        user += (
            "\nMesh 答复（人脉库与周报分栏；人脉侧先最新 1～3 条再按人|动作|线索；"
            "可扫短表，别倒脚手架）："
        )
    elif is_crm_comms:
        user += (
            "\nMesh 答复（CRM 对照：先最新 1～3 条，再按人|动作|线索列表；"
            "可扫，别倒脚手架）："
        )
    elif is_dual:
        user += "\nMesh 答复（人脉库与周报分栏；先结论，别倒脚手架）："
    elif rich:
        user += (
            "\nMesh 答复（先直接回答问句；列表可稍长。"
            "材料里已有的 `[《标题》](URL)` 必须原样保留在答复中）："
        )
    else:
        user += "\nMesh 答复（先直接回答用户问句，再短列表；禁止粘贴材料脚手架）："

    def _brief_fallback(*, source: str) -> str:
        meta["source"] = source
        return render_work_answer(columns, user_text=user_text)

    try:
        from ... import llm

        tok = _mouth_max_tokens(cross=is_cross, rich=rich)
        out = llm.call(
            system,
            user,
            max_tokens=tok,
            json_mode=False,
            task="answer",
        )
        meta["llm_used"] = True
        meta["model"] = llm.model_for_task("answer")
        meta["source"] = "llm_mouth"
        text = sanitize(str(out or "").strip())
        if not text:
            text = _brief_fallback(source="rule_columns_empty_llm")
        grounded = [
            e
            for e in envelopes
            if e.ok and (e.text or "").strip() and not (e.payload or {}).get("empty")
        ]
        rich_material = bool(grounded) and max(len(e.text or "") for e in grounded) > 80

        # Guard：成文把材料原文倒出来 → 纠偏重抽，仍失败则短答兜底。
        if text and _looks_like_materials_dump(text):
            log.warning("supervisor mouth materials-dump guard triggered, retrying")
            dump_system = (
                system
                + "\n\n【硬性纠偏】上一版把检索脚手架贴进了答复，这是禁止的。\n"
                "请用自己的话直接回答用户问句；可列要点。\n"
                "禁止：根据已上线语料、查询说明、团队:/角色/动作: 字段行、【已上线周报】整段粘贴。\n"
                "必须保留：材料里已有的 Markdown 文章链接 `[《标题》](URL)`。"
            )
            try:
                out_d = llm.call(
                    dump_system,
                    user,
                    max_tokens=tok,
                    json_mode=False,
                    task="answer",
                )
                text_d = sanitize(str(out_d or "").strip())
                if text_d and not _looks_like_materials_dump(text_d) and not _looks_like_negative_answer(text_d):
                    text = text_d
                    meta["source"] = "llm_mouth_retry_materials_dump"
                else:
                    log.warning("materials-dump retry still bad, brief fallback")
                    text = _brief_fallback(source="rule_columns_materials_dump")
            except Exception as e_d:
                log.warning("materials-dump guard retry failed: %s", e_d)
                text = _brief_fallback(source="rule_columns_materials_dump_err")

        # Guard：材料非空却报「没有/0 条」→ 纠偏重抽。
        # 筛选题下「没有精确命中 + 说明了最接近样例/缺口」不算假空（避免逼模型凑热闹）。
        # 材料有事实但无 URL、成文诚实说没链 → 不算假空（Batch3）。
        _qualified_neg = False
        try:
            from ..relevance_gate import looks_filterish

            if looks_filterish(user_text) and _looks_like_negative_answer(text):
                tlow = text or ""
                if any(
                    k in tlow
                    for k in (
                        "精确",
                        "没有命中",
                        "未命中",
                        "没有匹配",
                        "最接近",
                        "约略",
                        "不确定",
                        "按你问的",
                        "不符合",
                        "没有明确",
                    )
                ):
                    _qualified_neg = True
                    meta["qualified_negative"] = True
        except Exception:
            pass
        if honest_no_url_ok(text or "", material):
            _qualified_neg = True
            meta["honest_no_url"] = True
        if (
            (not _qualified_neg)
            and _looks_like_negative_answer(text)
            and _has_grounded_evidence(envelopes)
        ):
            is_latest = _looks_like_latest_question(user_text)
            if is_latest or rich_material:
                why = "latest" if is_latest else "false_empty"
                log.warning("supervisor mouth negative-%s guard triggered, retrying", why)
                retry_system = (
                    system
                    + "\n\n【硬性纠偏】工作材料里已有可读事实。\n"
                    "禁止回答「0 条 / 没有可用记录 / 无法列出」。\n"
                    "必须用自己的话回答用户问句，并列出材料里确有的要点；禁止粘贴材料原文/字段行。\n"
                    "若用户问「最新/最近」，按时间倒序列出最近条目。"
                    "若是筛选题且没有精确命中，先说缺口，再列最接近样例，不要把无关条目硬塞成答案。"
                )
                try:
                    out2 = llm.call(
                        retry_system,
                        user,
                        max_tokens=tok,
                        json_mode=False,
                        task="answer",
                    )
                    text2 = sanitize(str(out2 or "").strip())
                    if (
                        text2
                        and not _looks_like_negative_answer(text2)
                        and not _looks_like_materials_dump(text2)
                    ):
                        text = text2
                        meta["source"] = f"llm_mouth_retry_{why}"
                    else:
                        log.warning("retry still negative/dump, brief fallback")
                        text = _brief_fallback(source=f"rule_columns_{why}_guard")
                except Exception as e2:
                    log.warning("%s guard retry failed: %s", why, e2)
                    text = _brief_fallback(source=f"rule_columns_{why}_guard_err")

        # cross 材料通常很长；短答更像塌缩，阈值略抬高
        min_chars = 96 if is_cross else 48
        if (
            grounded
            and text
            and len((text or "").strip()) < min_chars
            and rich_material
            and meta.get("source") == "llm_mouth"
        ):
            log.warning("supervisor mouth contradicted non-empty materials")
            text = _brief_fallback(source="rule_columns_contradiction")

        # 最终保险：任何路径都不允许材料倒出（兜底若仍像 dump，改硬短答）
        if text and _looks_like_materials_dump(text):
            log.warning("supervisor mouth final materials-dump block")
            text = _brief_fallback(source="rule_columns_materials_dump_final")
        if text and _looks_like_materials_dump(text):
            log.warning("supervisor mouth hard materials-dump abort")
            meta["source"] = "rule_columns_materials_dump_hard"
            text = sanitize(
                "这轮材料里有相关条目，但我没法整理成可读答复。"
                "你可以换个更具体的问法（公司名/人名/期次）再试。"
            )

        # 材料驱动补链（标题对齐）→ URL⊆材料硬闸（禁编造/placeholder）
        need_urls = bool(getattr(graph, "need_urls", False))
        before_links = text or ""
        text = ensure_material_links(
            before_links, material, user_text, need_urls=need_urls
        )
        if text != before_links and answer_has_complete_link(text):
            meta["links_ensured"] = True
        gated = gate_answer_urls(text or "", material)
        if gated != (text or ""):
            meta["urls_gated"] = True
            text = gated

        return text, meta, columns
    except Exception as e:
        log.warning("supervisor mouth synthesize failed: %s", e)
        meta["error"] = str(e)[:160]
        fb = render_work_answer(columns, user_text=user_text)
        need_urls = bool(getattr(graph, "need_urls", False))
        fb2 = ensure_material_links(fb, material, user_text, need_urls=need_urls)
        return gate_answer_urls(fb2, material), meta, columns


def speak(
    user_text: str,
    identity: Any,
    session: Any,
    *,
    company_block: str = "",
    hint: str = "",
) -> tuple[str, dict[str, Any]]:
    from .. import colleague_v3 as v3

    text, meta = v3._speak_plain(user_text, identity, session, company_block=company_block)
    if hint and len((text or "").strip()) < 8:
        text = hint
    return sanitize(text), meta
