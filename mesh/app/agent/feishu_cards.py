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


def _clip(text: str, n: int = 6000) -> str:
    try:
        from .supervisor.mouth import clip_text_safe

        return clip_text_safe(text, n)
    except Exception:
        t = (text or "").strip()
        if len(t) <= n:
            return t
        return t[: n - 20] + "\n…（已截断）"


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


# 通用结构续问（不绑业务热词 / 实体名；答得上时最多 3 条）
_GENERIC_FOLLOWUPS: tuple[str, ...] = (
    "能再展开一点吗？",
    "还有相关的吗？",
    "换个角度怎么看？",
)


def followup_suggestions(query: str = "", *, display_text: str = "") -> list[str]:
    """仅在业务答得上时给轻量续问；meta/闲聊/没查到不加。

    不用关键词表特判热门问法；续问只留通用结构形态（最多 3 条）。
    """
    body = display_text or ""
    if any(
        k in body
        for k in (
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
        )
    ):
        return []
    # 过短 / 纯占位不算业务答
    if len(body.strip()) < 12 or body.strip() in ("…", ".", "。"):
        return []
    q = (query or "").strip()
    seen: set[str] = set()
    uniq: list[str] = []
    for s in _GENERIC_FOLLOWUPS:
        if s and s not in seen and s != q:
            seen.add(s)
            uniq.append(s)
    return uniq[:3]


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
    """schema 2.0 可点追问按钮（behaviors.callback）。"""
    out: list[dict[str, Any]] = []
    for i, raw in enumerate(tips[:3]):
        t = str(raw or "").strip()
        if not t:
            continue
        val: dict[str, Any] = {"kind": "ask", "q": t[:200]}
        if turn_id:
            val["turn_id"] = int(turn_id)
        out.append(
            {
                "tag": "button",
                "text": {"tag": "plain_text", "content": t[:40]},
                # 快捷追问一律次按钮，避免和「发送追问」抢主色
                "type": "default",
                "width": "default",
                "behaviors": [{"type": "callback", "value": val}],
            }
        )
    return out


def _ask_feedback_form(
    *,
    turn_id: int | None = None,
    card_kind: str = "mesh",
    feedback_done: str | None = None,
) -> dict[str, Any]:
    """追问 + 反馈表单：输入在上；👍/👎/发送追问 并排。

    - 👍/👎：态度反馈，输入框作可选备注
    - 发送追问：主行动，须有输入内容（服务端校验）
    - feedback_done=good|bad：已反馈则去掉拇指，改展示态，避免重复点
    """
    kind = (card_kind or "mesh").strip() or "mesh"
    ask_val: dict[str, Any] = {"kind": "ask", "card": kind}
    good_val: dict[str, Any] = {"kind": "feedback", "sentiment": "good", "card": kind}
    bad_val: dict[str, Any] = {"kind": "feedback", "sentiment": "bad", "card": kind}
    if turn_id:
        tid = int(turn_id)
        ask_val["turn_id"] = tid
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
        ask_btn = _btn("mesh_ask", "发送追问", typ="primary", value=ask_val)
        return {
            "tag": "form",
            "name": "mesh_followup",
            "elements": [
                {
                    "tag": "markdown",
                    "content": f"**{label}**（仍可继续追问）",
                },
                {
                    "tag": "input",
                    "name": "q",
                    "required": False,
                    "placeholder": {
                        "tag": "plain_text",
                        "content": "继续追问…",
                    },
                    "width": "fill",
                },
                {
                    "tag": "column_set",
                    "flex_mode": "none",
                    "horizontal_spacing": "8px",
                    "columns": [
                        {"tag": "column", "width": "auto", "elements": [ask_btn]},
                    ],
                },
            ],
        }

    good_btn = _btn("mesh_fb_good", "👍 有帮助", typ="default", value=good_val)
    bad_btn = _btn("mesh_fb_bad", "👎 不准", typ="default", value=bad_val)
    ask_btn = _btn("mesh_ask", "发送追问", typ="primary", value=ask_val)
    return {
        "tag": "form",
        "name": "mesh_followup",
        "elements": [
            {
                "tag": "input",
                "name": "q",
                "required": False,
                "placeholder": {
                    "tag": "plain_text",
                    "content": "追问内容；或给 👍/👎 写备注（可选）",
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
                    {"tag": "column", "width": "auto", "elements": [ask_btn]},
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

    streaming 中不加交互件；终稿（streaming=False）默认可点追问 + 追问/反馈表单。
    """
    elements: list[dict[str, Any]] = [
        {
            "tag": "markdown",
            "content": _clip(body_md, 10000) or " ",
            "element_id": BODY_ELEMENT_ID,
        }
    ]
    tips = list(followups or [])
    want_interactive = (not streaming) if interactive is None else bool(interactive)
    if want_interactive:
        # 终稿：有 tips 就挂快捷追问；表单（👍/👎/发送追问）始终挂上
        if tips:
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
        "summary": {"content": summary or ("[生成中…]" if streaming else _clip(body_md, 40))},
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
) -> dict[str, Any]:
    clipped = _clip(display_text, 10000)
    if not clipped:
        # streaming 首帧占位勿用「没捞到」——空正文会落成该默认句，用户先看到假失败
        clipped = "…" if streaming else "这期没捞到可引用的证据。"
    tips = [] if streaming else followup_suggestions(query, display_text=display_text)
    return card_json_v2(
        title="Mesh",
        body_md=clipped,
        template="green",
        streaming=streaming,
        followups=tips,
        summary=_clip(display_text, 36) or ("…" if streaming else "Mesh 回答"),
        turn_id=turn_id,
        card_kind="mesh",
        feedback_done=feedback_done,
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
        val: dict[str, Any] = {"kind": "ask", "q": t[:200]}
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
) -> dict[str, Any]:
    """推送用旧版 interactive 卡：正文 + 底部追问/反馈按钮。"""
    body = _clip(display_text, 12000) or "这期没捞到可引用的证据。"
    tips = list(buttons) if buttons is not None else followup_suggestions(
        query, display_text=display_text
    )
    elements: list[dict[str, Any]] = [
        {
            "tag": "div",
            "text": {"tag": "lark_md", "content": body},
        }
    ]
    action = _action_buttons(tips, turn_id=turn_id, with_feedback=True)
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


# 硅谷小纸条默认追问（生成侧无会话上下文时的结构续问，不绑实体名）
SV_NOTE_DEFAULT_BUTTONS = (
    "还有别人吗？",
    "最近还有别的触点吗？",
    "能再展开一点吗？",
)


def sv_note_card(
    *,
    display_text: str,
    query: str = "",
    title: str = "硅谷小纸条",
    turn_id: int | None = None,
    feedback_done: str | None = None,
) -> dict[str, Any]:
    """硅谷小纸条推送卡：schema 2.0 + 可点追问 + 👍/👎/发送追问表单。"""
    tips = followup_suggestions(query, display_text=display_text)
    if not tips:
        tips = list(SV_NOTE_DEFAULT_BUTTONS)
    body = _clip(display_text, 10000) or "这期没捞到可引用的证据。"
    elements: list[dict[str, Any]] = [
        {"tag": "markdown", "content": body},
    ]
    elements.extend(_schema2_followup_buttons(tips[:3], turn_id=turn_id))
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
    """反馈后回写整卡：拇指锁成「已反馈」，保留追问。"""
    done = "good" if str(sentiment or "").lower() in ("good", "ok", "up") else "bad"
    kind = (card_kind or "mesh").strip() or "mesh"
    if kind == "sv_note":
        return sv_note_card(
            display_text=display_text,
            query=query,
            turn_id=turn_id,
            feedback_done=done,
        )
    return answer_card_v2(
        display_text=display_text,
        query=query,
        streaming=False,
        turn_id=turn_id,
        feedback_done=done,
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
    t = _clip(text, 10000)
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
