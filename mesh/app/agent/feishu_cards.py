"""飞书 Interactive / CardKit 2.0 卡片组装。

A：阶段态等待文案
B1：终答假流式（全量文本交给飞书打字机）
不改 Agent 大脑。
"""
from __future__ import annotations

import re
from typing import Any


BODY_ELEMENT_ID = "mesh_body"
ACTIONS_ELEMENT_ID = "mesh_actions"

# 飞书单 markdown 元素官方上限约 10 万字，整卡建议 ≤30KB。
# 正文放宽到 2 万 / 2.4 万，减少重要信息被「…（已截断）」砍掉；仍远低于单元素上限。
CARD_BODY_MAX = 20000
CARD_BODY_MAX_PUSH = 24000


def _clip(text: str, n: int = 6000) -> str:
    try:
        from .supervisor.mouth import clip_text_safe

        return clip_text_safe(text, n)
    except Exception:
        t = (text or "").strip()
        if len(t) <= n:
            return t
        return t[: n - 20] + "\n…（已截断）"


def _summary_clip(text: str, n: int = 36) -> str:
    """会话列表/通知预览：短摘要只用省略号，禁止写「已截断」（易被当成正文被砍）。"""
    try:
        from .supervisor.mouth import clip_text_safe

        return clip_text_safe(text, n, suffix="…")
    except Exception:
        t = (text or "").strip()
        if len(t) <= n:
            return t
        return t[: max(0, n - 1)] + "…"


# 思考阶段动态轮播文案。阶段数越大越接近完成。
_THINKING_STAGES: list[str] = [
    "收到，我看一下…",
    "理解你的问题…",
    "检索已发布周报…",
    "查组织架构和日历…",
    "验证证据和关系…",
    "整理最终回答…",
    "马上好…",
]

# Braille spinner frames，纯文本转圈效果
_SPINNER_FRAMES: list[str] = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]


def _spinner(tick: int) -> str:
    return _SPINNER_FRAMES[tick % len(_SPINNER_FRAMES)]


def _normalize_progress(label: str) -> str:
    """去掉 progress 文案里重复的'正在'前缀，避免'正在：正在查'。"""
    s = str(label or "").strip()
    if s.startswith("正在"):
        s = s[2:].lstrip("：: ")
    if s.startswith("在"):
        s = s[1:].lstrip(" ")
    return s


def stage_copy(
    *,
    query: str = "",
    progress: list[str] | None = None,
    stage_index: int = 0,
    tick: int = 0,
) -> str:
    """等待阶段文案。优先展示 Supervisor 派工进度，其次按步骤轮播。"""
    q = _clip(query, 80)
    quote = f"\n\n> {q}" if q else ""
    frame = _spinner(tick)

    # 真实进度优先
    if progress:
        line = "；".join([_normalize_progress(p) for p in progress if p][:3])
        if line:
            return f"{frame} 正在：{line}{quote}"

    # 兜底：按 stage_index 轮播固定阶段文案
    idx = max(0, min(stage_index, len(_THINKING_STAGES) - 1))
    text = _THINKING_STAGES[idx]

    soft = bool(
        re.search(
            r"(写|文章|润色|改写|翻译|帮忙看看|忙死了|哈哈|傻|机械|同事)",
            query or "",
        )
    )
    if soft and idx == 0:
        text = "嗯，我想一下…"

    return f"{frame} {text}{quote}"


# 无业务内容时不给出追问（结构判断，不是热门问法特判）
_FOLLOWUP_SKIP_MARKERS: tuple[str, ...] = (
    "没找到",
    "没查到",
    "不太确定",
    "我是 Mesh",
    "不客气",
    "哈哈",
    "好。",
    "我在。",
    "换个说法",
    "说名字",
    "这期没捞到",
)

# 禁止再当按钮出现的空泛套话（旧固定文案）
_FOLLOWUP_BANNED_GENERIC: frozenset[str] = frozenset(
    {
        "能再展开一点吗？",
        "还有相关的吗？",
        "换个角度怎么看？",
        "还有别人吗？",
        "最近还有别的触点吗？",
        "详细一点",
        "还有吗？",
    }
)


def _followup_llm_enabled() -> bool:
    import os

    return (os.environ.get("MESH_FOLLOWUP_TIPS_LLM") or "1").strip().lower() not in (
        "0",
        "false",
        "no",
        "off",
    )


def _normalize_followup_tip(raw: str, *, query: str = "") -> str:
    t = str(raw or "").strip()
    t = t.strip("「」\"'").strip()
    t = t.replace("\n", " ").strip()
    if not t or t == query:
        return ""
    if t in _FOLLOWUP_BANNED_GENERIC:
        return ""
    if len(t) < 4:
        return ""
    return t[:40]


def _llm_followup_tips(query: str, display_text: str) -> list[str]:
    """根据当前问句 + 本条消息正文生成续问；失败返回空。"""
    try:
        from .. import llm
    except Exception:
        return []
    q = (query or "").strip()[:200]
    body = (display_text or "").strip()[:2500]
    system = (
        "你是 GeekPark Mesh 卡片续问助手。根据用户原问和机器人刚发出的「当前消息正文」，"
        "生成 1～3 条用户可能接着点的短追问。\n"
        "要求：\n"
        "1) 必须紧扣正文里出现的具体人/公司/关系/事实/动作；\n"
        "2) 禁止空泛套话（如「能再展开一点吗」「还有相关的吗」「换个角度怎么看」）；\n"
        "3) 每条 ≤36 字，可单独作为用户下一句提问；\n"
        "4) 不要重复用户原问；正文不足以提出具体续问时 tips 为空数组。\n"
        "只输出 JSON：{\"tips\":[\"...\"]}"
    )
    user = f"用户原问：{q or '（无）'}\n\n当前消息正文：\n{body}"
    try:
        raw = llm.call(
            system,
            user,
            max_tokens=280,
            json_mode=True,
            task="default",
        )
    except Exception:
        return []
    tips_raw: list[Any] = []
    if isinstance(raw, dict):
        tips_raw = list(raw.get("tips") or raw.get("followups") or [])
    elif isinstance(raw, list):
        tips_raw = list(raw)
    elif isinstance(raw, str):
        try:
            import json as _json

            obj = _json.loads(raw)
            if isinstance(obj, dict):
                tips_raw = list(obj.get("tips") or [])
            elif isinstance(obj, list):
                tips_raw = list(obj)
        except Exception:
            return []
    out: list[str] = []
    seen: set[str] = set()
    for item in tips_raw:
        tip = _normalize_followup_tip(item if isinstance(item, str) else str(item or ""), query=q)
        if not tip or tip in seen:
            continue
        seen.add(tip)
        out.append(tip)
        if len(out) >= 3:
            break
    return out


def followup_suggestions(query: str = "", *, display_text: str = "") -> list[str]:
    """Ask 卡 / 小纸条统一：按「当前消息正文」生成可能追问；生成不出则不展示。

    不使用固定三句套话；不用热门问法关键词表特判。
    """
    body = display_text or ""
    if any(k in body for k in _FOLLOWUP_SKIP_MARKERS):
        return []
    if len(body.strip()) < 12 or body.strip() in ("…", ".", "。"):
        return []
    if not _followup_llm_enabled():
        return []
    return _llm_followup_tips(query, body)


def streaming_config() -> dict[str, Any]:
    # 终稿答案卡：匀速打字机（一次推全文，客户端按步上屏；与 estimate 对齐）
    return {
        "print_frequency_ms": {"default": 18, "android": 18, "ios": 18, "pc": 18},
        "print_step": {"default": 16, "android": 16, "ios": 16, "pc": 16},
        "print_strategy": "fast",
    }


def thinking_streaming_config() -> dict[str, Any]:
    """思考/进度卡：几乎瞬间上屏（假流式），避免「收到，我看一下…」逐字蹦。"""
    return {
        "print_frequency_ms": {"default": 10, "android": 10, "ios": 10, "pc": 10},
        "print_step": {"default": 500, "android": 500, "ios": 500, "pc": 500},
        "print_strategy": "fast",
    }


def _schema2_followup_buttons(tips: list[str], *, turn_id: int | None = None) -> list[dict[str, Any]]:
    """schema 2.0 快捷追问：上方引导文案 + 可点按钮（behaviors.callback）。"""
    buttons: list[dict[str, Any]] = []
    for i, raw in enumerate(tips[:3]):
        t = str(raw or "").strip()
        if not t:
            continue
        # chrome=1：下一答继承本卡交互足（群里非白名单点击人也继续挂 tip）
        val: dict[str, Any] = {"kind": "ask", "q": t[:200], "chrome": 1}
        if turn_id:
            val["turn_id"] = int(turn_id)
        buttons.append(
            {
                "tag": "button",
                "text": {"tag": "plain_text", "content": t[:40]},
                # 快捷追问用次按钮
                "type": "default",
                "width": "default",
                "behaviors": [{"type": "callback", "value": val}],
            }
        )
    if not buttons:
        return []
    return [
        {
            "tag": "markdown",
            "content": "你可能还想问：",
        },
        *buttons,
    ]


def _ask_feedback_form(
    *,
    turn_id: int | None = None,
    card_kind: str = "mesh",
    feedback_done: str | None = None,
) -> dict[str, Any]:
    """反馈区：可选备注 + 👍/👎。追问请直接在会话里说，不再挂「发送追问」。

    - 输入框：写反馈建议 / 好评等备注（可选）
    - 👍/👎：提交态度；备注一并落库
    - feedback_done：只留「已反馈」文案，去掉输入框与拇指
    """
    kind = (card_kind or "mesh").strip() or "mesh"
    good_val: dict[str, Any] = {"kind": "feedback", "sentiment": "good", "card": kind}
    bad_val: dict[str, Any] = {"kind": "feedback", "sentiment": "bad", "card": kind}
    if turn_id:
        tid = int(turn_id)
        good_val["turn_id"] = tid
        bad_val["turn_id"] = tid

    def _btn(name: str, label: str, *, typ: str, value: dict[str, Any]) -> dict[str, Any]:
        return {
            "tag": "button",
            "name": name,
            "text": {"tag": "plain_text", "content": label},
            "type": typ,
            "width": "default",
            "form_action_type": "submit",
            "behaviors": [{"type": "callback", "value": value}],
        }

    done = (feedback_done or "").strip().lower()
    if done in ("good", "ok", "up", "bad"):
        label = "已反馈：👍 有帮助" if done in ("good", "ok", "up") else "已反馈：👎 不准"
        return {
            "tag": "markdown",
            "content": f"**{label}**",
        }

    good_btn = _btn("mesh_fb_good", "👍 有帮助", typ="default", value=good_val)
    bad_btn = _btn("mesh_fb_bad", "👎 不准", typ="default", value=bad_val)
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
                    "content": "可选：反馈建议或想说的话",
                },
                "width": "fill",
            },
            {
                "tag": "column_set",
                "flex_mode": "none",
                "horizontal_spacing": "8px",
                "columns": [
                    {"tag": "column", "width": "auto", "elements": [good_btn]},
                    {"tag": "column", "width": "auto", "elements": [bad_btn]},
                ],
            },
        ],
    }


def card_json_v2(
    *,
    title: str,
    body_md: str,
    template: str = "wathet",
    streaming: bool = True,
    followups: list[str] | None = None,
    summary: str = "",
    streaming_cfg: dict[str, Any] | None = None,
    turn_id: int | None = None,
    interactive: bool | None = None,
    card_kind: str = "mesh",
    feedback_done: str | None = None,
) -> dict[str, Any]:
    """卡片 JSON 2.0（CardKit）。

    streaming 中不加交互件；终稿（streaming=False）默认可点追问 + 反馈区。
    """
    elements: list[dict[str, Any]] = [
        {
            "tag": "markdown",
            "content": _clip(body_md, CARD_BODY_MAX) or " ",
            "element_id": BODY_ELEMENT_ID,
        }
    ]
    tips = list(followups or [])
    want_interactive = (not streaming) if interactive is None else bool(interactive)
    if want_interactive:
        # 终稿：有 tips 就挂快捷追问；反馈区（备注 + 👍/👎）始终挂上
        if tips and not feedback_done:
            elements.extend(_schema2_followup_buttons(tips, turn_id=turn_id))
        elements.append(
            _ask_feedback_form(
                turn_id=turn_id,
                card_kind=card_kind,
                feedback_done=feedback_done,
            )
        )
    elif tips:
        # 流式占位：仅 markdown，避免 streaming 卡挂交互组件
        tip_lines = "\n".join(f"- {t[:80]}" for t in tips[:3] if str(t).strip())
        if tip_lines:
            elements.append(
                {
                    "tag": "markdown",
                    "content": f"\n你可以接着问：\n{tip_lines}",
                    "element_id": ACTIONS_ELEMENT_ID,
                }
            )

    cfg: dict[str, Any] = {
        "wide_screen_mode": True,
        "update_multi": True,
        "streaming_mode": bool(streaming),
        "summary": {"content": summary or ("[生成中…]" if streaming else _summary_clip(body_md, 40))},
    }
    if streaming:
        cfg["streaming_config"] = streaming_cfg or streaming_config()

    return {
        "schema": "2.0",
        "header": {
            "template": template,
            "title": {"tag": "plain_text", "content": (title or "Mesh")[:40]},
        },
        "config": cfg,
        "body": {"elements": elements},
    }


def thinking_card_v2(
    *,
    query: str = "",
    stage: int = 0,
    progress: list[str] | None = None,
) -> dict[str, Any]:
    return card_json_v2(
        title="Mesh",
        body_md=stage_copy(
            query=query, progress=progress, stage_index=max(0, stage)
        ),
        template="wathet",
        streaming=True,
        streaming_cfg=thinking_streaming_config(),
        summary="Mesh 检索中…",
    )


def answer_card_v2(
    *,
    display_text: str,
    query: str = "",
    streaming: bool = False,
    turn_id: int | None = None,
    feedback_done: str | None = None,
    open_id: str = "",
    display: str = "",
    interactive: bool | None = None,
    inherit_chrome: bool = False,
) -> dict[str, Any]:
    clipped = _clip(display_text, CARD_BODY_MAX)
    if not clipped:
        # streaming 首帧占位勿用「没捞到」——空正文会落成该默认句，用户先看到假失败
        clipped = "…" if streaming else "这期没捞到可引用的证据。"
    if streaming:
        want = False
    elif interactive is not None:
        want = bool(interactive)
    else:
        from .card_chrome import show_card_chrome

        want = show_card_chrome(
            open_id=open_id, display=display, inherit_chrome=inherit_chrome
        )
    tips = (
        followup_suggestions(query, display_text=display_text)
        if want and not feedback_done
        else []
    )
    return card_json_v2(
        title="Mesh",
        body_md=clipped,
        template="green",
        streaming=streaming,
        followups=tips,
        summary=_summary_clip(display_text, 36) or ("…" if streaming else "Mesh 回答"),
        turn_id=turn_id,
        card_kind="mesh",
        feedback_done=feedback_done if want else None,
        interactive=want,
    )


def error_card_v2(*, message: str, query: str = "") -> dict[str, Any]:
    detail = _clip(message or "未知错误", 400)
    return card_json_v2(
        title="Mesh",
        body_md=f"这次没答上来。\n\n`{detail}`\n\n你可以换个问法再试一次。",
        template="orange",
        streaming=False,
        followups=[],
        summary="Mesh 出错了",
        interactive=False,
    )


# —— 旧版 interactive（无 CardKit 权限时回退）——


def thinking_card(*, query: str = "", stage: int = 0, progress: list[str] | None = None) -> dict[str, Any]:
    return {
        "config": {"wide_screen_mode": True, "update_multi": True},
        "header": {
            "template": "wathet",
            "title": {"tag": "plain_text", "content": "Mesh"},
        },
        "elements": [
            {
                "tag": "div",
                "text": {
                    "tag": "lark_md",
                    "content": stage_copy(
                        query=query, progress=progress, stage_index=max(0, stage)
                    ),
                },
            }
        ],
    }


def _action_buttons(
    tips: list[str],
    *,
    turn_id: int | None = None,
    with_feedback: bool = True,
) -> dict[str, Any] | None:
    """旧版 interactive 卡片底部可点按钮（追问 + 可选反馈）。"""
    actions: list[dict[str, Any]] = []
    for i, raw in enumerate(tips[:3]):
        t = str(raw or "").strip()
        if not t:
            continue
        val: dict[str, Any] = {"kind": "ask", "q": t[:200], "chrome": 1}
        if turn_id:
            val["turn_id"] = int(turn_id)
        actions.append(
            {
                "tag": "button",
                "text": {"tag": "plain_text", "content": t[:40]},
                # 与 schema2 一致：快捷追问用次按钮
                "type": "default",
                "value": val,
            }
        )
    if with_feedback:
        for label, sentiment in (("👍 有帮助", "good"), ("👎 不准", "bad")):
            fb: dict[str, Any] = {"kind": "feedback", "sentiment": sentiment}
            if turn_id:
                fb["turn_id"] = int(turn_id)
            actions.append(
                {
                    "tag": "button",
                    "text": {"tag": "plain_text", "content": label},
                    "type": "default",
                    "value": fb,
                }
            )
    if not actions:
        return None
    return {"tag": "action", "actions": actions}


def answer_card(
    *,
    display_text: str,
    title: str = "Mesh",
    template: str = "green",
    query: str = "",
    buttons: list[str] | None = None,
    turn_id: int | None = None,
    open_id: str = "",
    display: str = "",
    interactive: bool | None = None,
    inherit_chrome: bool = False,
) -> dict[str, Any]:
    """推送用旧版 interactive 卡：正文 + 底部追问/反馈按钮。"""
    from .card_chrome import show_card_chrome

    body = _clip(display_text, CARD_BODY_MAX_PUSH) or "这期没捞到可引用的证据。"
    want = (
        bool(interactive)
        if interactive is not None
        else show_card_chrome(
            open_id=open_id, display=display, inherit_chrome=inherit_chrome
        )
    )
    tips: list[str] = []
    if want:
        tips = list(buttons) if buttons is not None else followup_suggestions(
            query, display_text=display_text
        )
    elements: list[dict[str, Any]] = [
        {
            "tag": "div",
            "text": {"tag": "lark_md", "content": body},
        }
    ]
    action = (
        _action_buttons(tips, turn_id=turn_id, with_feedback=True) if want else None
    )
    if action:
        elements.append(action)
    return {
        "config": {"wide_screen_mode": True, "update_multi": True},
        "header": {
            "template": template,
            "title": {"tag": "plain_text", "content": (title or "Mesh")[:40]},
        },
        "elements": elements,
    }


def sv_note_card(
    *,
    display_text: str,
    query: str = "",
    title: str = "硅谷小纸条",
    turn_id: int | None = None,
    feedback_done: str | None = None,
    open_id: str = "",
    display: str = "",
    interactive: bool | None = None,
    followups: list[str] | None = None,
    inherit_chrome: bool = False,
) -> dict[str, Any]:
    """硅谷小纸条推送卡：schema 2.0 + 可点追问 + 反馈备注/👍👎（灰度名单可见）。

    追问与 Ask 卡同一逻辑：按当前正文上下文生成；生成不出则不展示按钮。
    """
    from .card_chrome import show_card_chrome

    want = (
        bool(interactive)
        if interactive is not None
        else show_card_chrome(
            open_id=open_id, display=display, inherit_chrome=inherit_chrome
        )
    )
    tips = (
        list(followups)
        if followups is not None
        else followup_suggestions(query, display_text=display_text)
    )
    body = _clip(display_text, CARD_BODY_MAX) or "这期没捞到可引用的证据。"
    elements: list[dict[str, Any]] = [
        {"tag": "markdown", "content": body},
    ]
    if want and not feedback_done and tips:
        elements.extend(_schema2_followup_buttons(tips[:3], turn_id=turn_id))
    if want:
        elements.append(
            _ask_feedback_form(
                turn_id=turn_id,
                card_kind="sv_note",
                feedback_done=feedback_done,
            )
        )
    return {
        "schema": "2.0",
        "config": {"wide_screen_mode": True, "update_multi": True},
        "header": {
            "template": "wathet",
            "title": {"tag": "plain_text", "content": (title or "硅谷小纸条")[:40]},
        },
        "body": {"elements": elements},
    }


def card_after_feedback(
    *,
    display_text: str,
    query: str = "",
    turn_id: int | None = None,
    sentiment: str = "good",
    card_kind: str = "mesh",
) -> dict[str, Any]:
    """反馈后回写整卡：去掉输入框与拇指，只留「已反馈」。"""
    done = "good" if str(sentiment or "").lower() in ("good", "ok", "up") else "bad"
    kind = (card_kind or "mesh").strip() or "mesh"
    if kind == "sv_note":
        return sv_note_card(
            display_text=display_text,
            query=query,
            turn_id=turn_id,
            feedback_done=done,
            interactive=True,
        )
    return answer_card_v2(
        display_text=display_text,
        query=query,
        streaming=False,
        turn_id=turn_id,
        feedback_done=done,
        interactive=True,
    )


def error_card(*, message: str, query: str = "") -> dict[str, Any]:
    detail = _clip(message or "未知错误", 400)
    return answer_card(
        display_text=f"这次没答上来。\n\n`{detail}`\n\n你可以换个问法再试一次。",
        title="Mesh",
        template="orange",
        query=query,
    )


def estimate_typewriter_seconds(text: str) -> float:
    """粗估打字机上屏秒数（与 streaming_config 答案侧对齐）。"""
    n = max(1, len(text or ""))
    step = 16
    freq_ms = 18
    return min(2.5, max(0.2, (n / step) * (freq_ms / 1000.0)))


def fake_stream_prefixes(text: str, *, min_chunk: int = 48) -> list[str]:
    """B1：把终答切成递增前缀，便于多次推送（也兼容旧 patch）。"""
    t = _clip(text, CARD_BODY_MAX)
    if not t:
        return [" "]
    parts: list[str] = []
    # 优先按段落/句号切
    buf = ""
    for ch in t:
        buf += ch
        if len(buf) >= min_chunk and ch in "。！？\n":
            parts.append(buf)
    if not parts or parts[-1] != t:
        # 固定步长兜底
        parts = []
        step = max(min_chunk, 60)
        for i in range(step, len(t), step):
            parts.append(t[:i])
        parts.append(t)
    # 去重保序，确保最后是全文
    out: list[str] = []
    for p in parts:
        if not out or p != out[-1]:
            out.append(p)
    if out[-1] != t:
        out.append(t)
    return out
