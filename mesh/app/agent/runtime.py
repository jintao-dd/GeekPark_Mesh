"""⑦ Agent 编排：Wave1 = Safety → Colleague v3（一张嘴）；可选回退 v2 Controller 路径。

Session Context 只消解指代；事实必须重新 Retrieval / Evidence。
"""
from __future__ import annotations

import os
import re
import threading
from typing import Any

from . import context as ctxmod
from . import conversation as conv
from . import colleague_controller as ctrl
from . import fingerprint as fp
from . import identity as idmod
from . import intent as intentmod
from . import permission as permmod
from . import session_state as sstore
from . import tools as toolsmod
from .feishu_reply import enrich_answer_for_display
from .models import (
    DATA_TOOLS,
    AgentAnswer,
    AgentEnvelope,
    ClaimBinding,
)


_REFUSE_BIND = "当前飞书账号尚未绑定 Mesh 用户。请先完成绑定后再提问已上线周报。"
_REFUSE_CONFLICT = (
    "检测到团队归属冲突，无法安全选择查询视角。"
    "请管理员消歧后再问；我仍可提供使用帮助。"
)
_REFUSE_ACL = "这部分信息不在你当前可查看的范围内。"
_REFUSE_DRAFT = "我只能查已上线的内容，不能读草稿、原文或未上线素材。"
_REFUSE_GENERIC = "我还不太确定你的意思。可以说具体一点，或发「帮助」看问法示例。"
_REFUSE_CAPABILITY = (
    "这个我做不了——我只能查已上线周报，不能改权限、发布或写回数据。"
    "权限相关请找管理员；内容问题可以直接问我人和事。"
)

# 会话级整轮互斥：session 是「读-改-写」模式（load → 业务改 → save），
# 同群两条消息并发会互相覆盖 active_entities / active_issue / pending_write。
# 用进程内 keyed lock 串行化同一会话的整轮；跨进程/多副本场景仍由共享 KV 兜底
# （见 session_state.save：始终以 KV 为真相源）。
_SESSION_TURN_LOCKS: dict[str, threading.Lock] = {}
_SESSION_TURN_LOCKS_GUARD = threading.Lock()
_SESSION_TURN_LOCKS_MAX = 2048


def _session_turn_lock(key: str) -> threading.Lock:
    k = str(key or "anon")
    with _SESSION_TURN_LOCKS_GUARD:
        lk = _SESSION_TURN_LOCKS.get(k)
        if lk is None:
            if len(_SESSION_TURN_LOCKS) >= _SESSION_TURN_LOCKS_MAX:
                # 只清理当前未被持有的锁，避免误清正在用的
                for kk in list(_SESSION_TURN_LOCKS.keys()):
                    cand = _SESSION_TURN_LOCKS[kk]
                    if not cand.locked():
                        _SESSION_TURN_LOCKS.pop(kk, None)
                    if len(_SESSION_TURN_LOCKS) < _SESSION_TURN_LOCKS_MAX:
                        break
            lk = threading.Lock()
            _SESSION_TURN_LOCKS[k] = lk
        return lk



def colleague_v3_enabled() -> bool:
    """废弃双轨开关：仅紧急回退；产品与评测默认走 Supervisor。"""
    v = (os.environ.get("MESH_COLLEAGUE_V3") or "1").strip().lower()
    return v not in ("0", "false", "off", "no")


def supervisor_enabled() -> bool:
    """默认开启：MeshSupervisor 主路径。MESH_SUPERVISOR=0 才回退废弃的 colleague_v3。"""
    v = (os.environ.get("MESH_SUPERVISOR") or "1").strip().lower()
    return v not in ("0", "false", "off", "no")

def _colleague_turn(
    *,
    user_text: str,
    session: sstore.SessionContextState,
    mode: str,
    identity=None,
    response_mode: str = "",
) -> tuple[str, dict[str, Any]]:
    """1× Conversation LLM（general / meta / clarify）。不进 Retrieval。"""
    from . import answer_stream as astream
    from . import colleague_chat

    hint = ""
    if identity is not None:
        person = getattr(identity, "person", None) or {}
        if isinstance(person, dict):
            name = str(person.get("display") or person.get("name") or "").strip()
            team = str(getattr(identity, "primary_team", None) or "").strip()
            if name:
                hint = f"{name}" + (f"/{team}" if team else "")
    astream.begin_final_stream()
    try:
        return colleague_chat.reply_colleague(
            user_text,
            session,
            mode=mode,
            identity_hint=hint,
            response_mode=response_mode,
        )
    finally:
        astream.end_final_stream()


def _agent_llm_pool(channel: str) -> str:
    """交互问答走 ask 池；推送走 job 池，避免全员推送挤占同事提问。"""
    return "job" if (channel or "").strip().lower() == "push" else "ask"


def _busy_answer(exc: BaseException) -> AgentAnswer:
    msg = str(exc).strip() or "当前问答较多，请稍后再试"
    return AgentAnswer(
        text=msg,
        intent="refuse",
        refused=True,
        deny_reason="busy",
        trace={"display_text": msg, "busy": True},
    )


def handle_message(con, envelope: AgentEnvelope) -> AgentAnswer:
    """本地/HTTP Harness 入口。不依赖飞书事件。"""
    # MESH_AGENT_LLM_SLOT=0 可关槽（仅压测对照）；默认开启，与 Web Ask 共用全站槽。
    slot_on = (os.environ.get("MESH_AGENT_LLM_SLOT") or "1").strip().lower() not in (
        "0",
        "false",
        "no",
        "off",
    )
    if not slot_on:
        return _handle_message_inner(con, envelope)
    from .. import ask_concurrency

    pool = _agent_llm_pool(envelope.channel or "")
    try:
        with ask_concurrency.llm_slot(pool=pool):
            return _handle_message_inner(con, envelope)
    except ask_concurrency.AskBusyError as e:
        return _busy_answer(e)
    except ask_concurrency.JobBusyError as e:
        return _busy_answer(e)


def _handle_message_inner(con, envelope: AgentEnvelope) -> AgentAnswer:
    identity = idmod.resolve_identity(con, envelope)
    chat_team = ctxmod.chat_team_of(con, envelope.chat_id)
    permission = permmod.decide_permission(
        identity,
        explicit_team=envelope.explicit_team,
        chat_team=chat_team,
    )
    context = ctxmod.assemble_context(
        con, envelope, identity, permission, chat_team=chat_team
    )

    sk = sstore.session_key_of(
        channel=envelope.channel or identity.channel or "web",
        feishu_open_id=envelope.feishu_open_id or identity.feishu_open_id or "",
        chat_id=envelope.chat_id,
        thread_id=envelope.thread_id,
        session_id=envelope.session_id,
        mesh_user_id=identity.mesh_user_id or envelope.mesh_user_id,
    )
    session = sstore.load(sk)
    session.session_key = sk
    # 清洗历史污染（周报桶名、时段等非人名），避免工作记忆带偏计划/指代
    from . import person_resolve as pr

    pr.sanitize_session_people(session)

    # 同一会话整轮串行（load → 业务 → save），避免同群并发互相覆盖状态。
    with _session_turn_lock(sk):
        return _handle_message_locked(
            con,
            envelope=envelope,
            identity=identity,
            permission=permission,
            context=context,
            session=session,
            sk=sk,
        )


def _handle_message_locked(
    con,
    *,
    envelope: AgentEnvelope,
    identity: Any,
    permission: Any,
    context: Any,
    session: Any,
    sk: str,
) -> AgentAnswer:
    base_kwargs: dict[str, Any] = {
        "identity": identity.to_dict(),
        "permission": permission.to_dict(),
        "context": context.to_dict(),
    }

    def _finish(
        answer: AgentAnswer,
        *,
        route: conv.RouteDecision,
        payload: dict[str, Any] | None = None,
        user_for_state: str = "",
        controller: ctrl.ControllerDecision | None = None,
    ) -> AgentAnswer:
        from ..issue_period import normalize_issue_slug
        issue = ""
        if payload and payload.get("issue"):
            issue = normalize_issue_slug(payload.get("issue"))
        if not issue:
            iref = (answer.context or {}).get("issue_ref") or {}
            if isinstance(iref, dict):
                issue = normalize_issue_slug(iref.get("slug"))
        team = str(getattr(identity, "primary_team", None) or "") or ""
        # 会话粘性：记录本轮主证据族（crm/published/feishu）
        tools = [str(t) for t in (answer.tools_called or [])]
        tier = str((answer.trace or {}).get("source_tier") or "")
        source_family = ""
        has_crm = any(t == "crm.search" for t in tools) or tier == "crm_prior"
        has_pub = any(t.startswith("ask.") for t in tools) or tier == "published"
        has_fs = any(t.startswith("feishu.") for t in tools) or tier == "feishu_live"
        if sum(1 for x in (has_crm, has_pub, has_fs) if x) >= 2:
            source_family = "mixed"
        elif has_crm:
            source_family = "crm"
        elif has_pub:
            source_family = "published"
        elif has_fs:
            source_family = "feishu"
        sstore.save(
            conv.update_state_after_turn(
                session,
                route=route,
                user_text=user_for_state or (envelope.text or ""),
                answer_text=str(answer.text or ""),
                intent=answer.intent,
                issue=issue,
                evidence_refs=list(answer.evidence_refs or []),
                team=team,
                source_family=source_family,
            )
        )
        answer.trace = dict(answer.trace or {})
        answer.trace["conversation_route"] = route.route
        answer.trace["session_key"] = sk
        answer.trace["session_turn"] = session.turn_id
        if route.rewritten_query:
            answer.trace["rewritten_query"] = route.rewritten_query
        if route.resolved_entity:
            answer.trace["resolved_entity"] = route.resolved_entity
        if controller is not None:
            answer.trace["controller"] = {
                "mode": controller.mode,
                "intent": controller.intent,
                "entities": list(controller.entities or []),
                "topic": controller.topic,
                "needs_grounding": controller.needs_grounding,
                "needs_clarification": controller.needs_clarification,
                "response_mode": controller.response_mode,
                "context_refs": list(controller.context_refs or []),
                "source": controller.source,
                "router_llm_used": bool(controller.router_llm_used),
                "router_model": controller.router_model,
                "confidence": controller.confidence,
            }
            answer.trace["router_llm_used"] = bool(controller.router_llm_used)
        return enrich_answer_for_display(answer, payload=payload)

    if not permission.agent_access:
        route = conv.RouteDecision(route="refuse", intent="refuse", notes="acl")
        return _finish(
            AgentAnswer(
                text=_REFUSE_ACL,
                intent="refuse",
                refused=True,
                deny_reason=permission.deny_reason or "agent_access_denied",
                fingerprint=fp.build_fingerprint(
                    context=context, permission=permission, tool_result=None
                ),
                trace=fp.build_trace(
                    intent="refuse",
                    tool_id=None,
                    context=context,
                    identity_status=identity.status,
                ),
                **base_kwargs,
            ),
            route=route,
        )

    # 「新对话」：清空会话粘滞（实体/议题/近期轮次），避免串题
    _RESET_RE = re.compile(
        r"^\s*(新对话|清空对话|清空会话|清除上下文|忘掉刚才|重新开始|reset(?:\s*chat)?)\s*[。.!！]?\s*$",
        re.I,
    )
    if _RESET_RE.match(str(envelope.text or "").strip()):
        session.active_entities = []
        session.active_team = ""
        session.active_issue = ""
        session.active_period = ""
        session.active_topic = ""
        session.last_intent = ""
        session.last_route = ""
        session.last_query = ""
        session.last_query_refs = []
        session.last_evidence_refs = []
        session.last_topic_frame = ""
        session.last_source_family = ""
        session.unresolved_references = []
        session.recent_turns = []
        session.topic_stack = []
        session.pending_write = None
        session.active_goal = None
        session.last_block = None
        session.last_mentions = []
        session.turn_id = 0
        session.session_key = sk
        sstore.save(session)
        ans = AgentAnswer(
            text="好，已开启新对话。之前的话题和人名粘滞已清掉，直接问下一题就行。",
            intent="casual",
            tools_called=[],
            fingerprint=fp.build_fingerprint(
                context=context, permission=permission, tool_result=None
            ),
            trace={
                "session_reset": True,
                "crm_metric": "",
                "cross_op": "",
                "conversation_route": "meta",
                "session_key": sk,
                **fp.build_trace(
                    intent="casual",
                    tool_id=None,
                    context=context,
                    identity_status=identity.status,
                ),
            },
            **base_kwargs,
        )
        return enrich_answer_for_display(ans, payload=None)

    # —— Wave 1：Safety → Colleague v3（默认开；MESH_COLLEAGUE_V3=0 回退旧路径）——
    if colleague_v3_enabled():
        return _handle_colleague_v3(
            con,
            envelope=envelope,
            identity=identity,
            permission=permission,
            context=context,
            session=session,
            sk=sk,
            base_kwargs=base_kwargs,
            _finish=_finish,
        )

    controller = intentmod.classify_controller(envelope.text, session)
    route = controller.to_route_decision()
    intent = route.intent
    # ACL overlay for data intents（不再二次 decide，避免双倍 Router LLM）
    if intent in ("list_issues", "ask_relations", "ask_published"):
        tool = intentmod.intent_to_tool(intent)
        if not tool or not permmod.tool_allowed(permission, tool):
            intent = "refuse"
            route = conv.RouteDecision(route="refuse", intent="refuse", notes="acl_data")
            controller = ctrl.from_route_decision(route, envelope.text or "", session)

    tool_id = intentmod.intent_to_tool(intent)

    if intent == "whoami":
        return _finish(
            AgentAnswer(
                text=_whoami_text(identity),
                intent="whoami",
                tools_called=[],
                fingerprint=fp.build_fingerprint(
                    context=context, permission=permission, tool_result=None
                ),
                trace=fp.build_trace(
                    intent="whoami",
                    tool_id=None,
                    context=context,
                    identity_status=identity.status,
                ),
                **base_kwargs,
            ),
            route=route,
            controller=controller,
        )

    # Meta：Conversation LLM（不走 system.help 说明书 / 不进 Retrieval）
    if intent == "help":
        text, chat_meta = _colleague_turn(
            user_text=envelope.text or "",
            session=session,
            mode="meta",
            identity=identity,
            response_mode=controller.response_mode or "explain",
        )
        if not (text or "").strip():
            text = route.casual_text or conv._meta_reply(envelope.text or "")
        tr = fp.build_trace(
            intent="help",
            tool_id=None,
            context=context,
            identity_status=identity.status,
        )
        tr["llm_used"] = bool(chat_meta.get("llm_used"))
        if chat_meta.get("model"):
            tr["model_used"] = chat_meta.get("model")
        tr["colleague_response_mode"] = chat_meta.get("response_mode")
        return _finish(
            AgentAnswer(
                text=text,
                intent="help",
                tools_called=[],
                fingerprint=fp.build_fingerprint(
                    context=context, permission=permission, tool_result=None
                ),
                trace=tr,
                **base_kwargs,
            ),
            route=route,
            controller=controller,
        )

    # General conversation：必须 1× Answer LLM，不进 Published Retrieval
    if intent == "casual":
        text, chat_meta = _colleague_turn(
            user_text=envelope.text or "",
            session=session,
            mode="chat",
            identity=identity,
            response_mode=controller.response_mode or "conversational",
        )
        if not (text or "").strip():
            text = route.casual_text or conv._casual_reply(envelope.text or "")
        tr = fp.build_trace(
            intent="casual",
            tool_id=None,
            context=context,
            identity_status=identity.status,
        )
        tr["llm_used"] = bool(chat_meta.get("llm_used"))
        if chat_meta.get("model"):
            tr["model_used"] = chat_meta.get("model")
        tr["colleague_response_mode"] = chat_meta.get("response_mode")
        return _finish(
            AgentAnswer(
                text=text,
                intent="casual",
                tools_called=[],
                fingerprint=fp.build_fingerprint(
                    context=context, permission=permission, tool_result=None
                ),
                trace=tr,
                **base_kwargs,
            ),
            route=route,
            controller=controller,
        )

    # Clarify：Stage 2A 走 Conversation LLM（response_mode=clarify），模板仅回落
    if intent == "clarify":
        text, chat_meta = _colleague_turn(
            user_text=envelope.text or "",
            session=session,
            mode="clarify",
            identity=identity,
            response_mode=controller.response_mode or "clarify",
        )
        if not (text or "").strip():
            text = route.clarify_text or "能再说具体一点吗？"
        tr = fp.build_trace(
            intent="clarify",
            tool_id=None,
            context=context,
            identity_status=identity.status,
        )
        tr["llm_used"] = bool(chat_meta.get("llm_used"))
        if chat_meta.get("model"):
            tr["model_used"] = chat_meta.get("model")
        tr["colleague_response_mode"] = chat_meta.get("response_mode")
        return _finish(
            AgentAnswer(
                text=text,
                intent="clarify",
                tools_called=[],
                fingerprint=fp.build_fingerprint(
                    context=context, permission=permission, tool_result=None
                ),
                trace=tr,
                **base_kwargs,
            ),
            route=route,
            controller=controller,
        )

    if intent == "refuse" or tool_id is None:
        text = _refuse_text(identity.status, envelope.text, permission.deny_reason)
        return _finish(
            AgentAnswer(
                text=text,
                intent="refuse",
                refused=True,
                deny_reason=permission.deny_reason or "refuse",
                fingerprint=fp.build_fingerprint(
                    context=context, permission=permission, tool_result=None
                ),
                trace=fp.build_trace(
                    intent="refuse",
                    tool_id=None,
                    context=context,
                    identity_status=identity.status,
                ),
                **base_kwargs,
            ),
            route=route,
            controller=controller,
        )

    if not permmod.tool_allowed(permission, tool_id):
        if permmod.tool_allowed(permission, "system.help") and tool_id != "system.help":
            help_r = toolsmod.invoke_tool(
                "system.help", con, identity, permission, context, {}
            )
            return _finish(
                AgentAnswer(
                    text=_REFUSE_ACL
                    + "\n\n"
                    + str((help_r.payload or {}).get("help") or ""),
                    intent="refuse",
                    tools_called=["system.help"],
                    refused=True,
                    deny_reason="acl_denied",
                    fingerprint=fp.build_fingerprint(
                        context=context, permission=permission, tool_result=help_r
                    ),
                    trace=fp.build_trace(
                        intent="refuse",
                        tool_id="system.help",
                        context=context,
                        identity_status=identity.status,
                    ),
                    **base_kwargs,
                ),
                route=route,
                controller=controller,
            )
        return _finish(
            AgentAnswer(
                text=_REFUSE_ACL,
                intent="refuse",
                refused=True,
                deny_reason="acl_denied",
                fingerprint=fp.build_fingerprint(
                    context=context, permission=permission, tool_result=None
                ),
                trace=fp.build_trace(
                    intent="refuse",
                    tool_id=None,
                    context=context,
                    identity_status=identity.status,
                ),
                **base_kwargs,
            ),
            route=route,
            controller=controller,
        )

    data_count = 1 if tool_id in DATA_TOOLS else 0
    assert data_count <= 1

    # Follow-up：用 rewrite 后的问句检索（不是上一轮答案）
    ask_q = (route.rewritten_query or envelope.text or "").strip()
    args: dict[str, Any] = {"q": ask_q}
    result = toolsmod.invoke_tool(
        tool_id, con, identity, permission, context, args
    )

    text, bindings, evidence = _render(result, intent, identity.status)
    trace = fp.build_trace(
        intent=intent,
        tool_id=tool_id,
        context=context,
        identity_status=identity.status,
    )
    payload = result.payload if isinstance(result.payload, dict) else {}
    if "llm_used" in payload:
        trace["llm_used"] = bool(payload.get("llm_used"))
    if payload.get("temporal"):
        trace["temporal"] = payload.get("temporal")
    if "n_hits" in payload:
        trace["n_hits"] = payload.get("n_hits")
    if payload.get("claim_support"):
        trace["claim_support"] = payload.get("claim_support")
    answer = AgentAnswer(
        text=text,
        intent=intent,
        tools_called=[tool_id],
        fingerprint=fp.build_fingerprint(
            context=context, permission=permission, tool_result=result
        ),
        trace=trace,
        claim_bindings=bindings,
        evidence_refs=evidence,
        refused=bool(result.denied),
        deny_reason=result.error if result.denied else "",
        **base_kwargs,
    )
    return _finish(answer, route=route, payload=payload, user_for_state=ask_q, controller=controller)


def _handle_colleague_v3(
    con,
    *,
    envelope: AgentEnvelope,
    identity,
    permission,
    context,
    session: sstore.SessionContextState,
    sk: str,
    base_kwargs: dict[str, Any],
    _finish,
) -> AgentAnswer:
    """SafetyGate → Colleague v3；旁路 Controller。"""
    from . import colleague_v3
    from . import safety_gate

    text_in = envelope.text or ""

    # 确定性 whoami：仅纯身份问短路；「我是谁 + 查事」复合句走 Ask
    qn = conv.normalize_query(text_in)
    if conv.is_whoami_only(qn) and not conv._META.search(qn):
        route = conv.RouteDecision(route="meta", intent="whoami", notes="v3_whoami")
        return _finish(
            AgentAnswer(
                text=_whoami_text(identity),
                intent="whoami",
                tools_called=[],
                fingerprint=fp.build_fingerprint(
                    context=context, permission=permission, tool_result=None
                ),
                trace={
                    **fp.build_trace(
                        intent="whoami",
                        tool_id=None,
                        context=context,
                        identity_status=identity.status,
                    ),
                    "colleague_v3": True,
                    "router_llm_used": False,
                },
                **base_kwargs,
            ),
            route=route,
        )

    kind, _notes = safety_gate.check_refuse(text_in)
    if kind == "draft":
        route = conv.RouteDecision(route="refuse", intent="refuse", notes="draft_raw")
        return _finish(
            AgentAnswer(
                text=_REFUSE_DRAFT,
                intent="refuse",
                refused=True,
                deny_reason="draft_raw",
                fingerprint=fp.build_fingerprint(
                    context=context, permission=permission, tool_result=None
                ),
                trace={
                    **fp.build_trace(
                        intent="refuse",
                        tool_id=None,
                        context=context,
                        identity_status=identity.status,
                    ),
                    "colleague_v3": True,
                    "safety_gate": "draft",
                    "router_llm_used": False,
                },
                **base_kwargs,
            ),
            route=route,
        )
    if kind == "capability":
        route = conv.RouteDecision(route="refuse", intent="refuse", notes="capability")
        return _finish(
            AgentAnswer(
                text=_REFUSE_CAPABILITY,
                intent="refuse",
                refused=True,
                deny_reason="capability_boundary",
                fingerprint=fp.build_fingerprint(
                    context=context, permission=permission, tool_result=None
                ),
                trace={
                    **fp.build_trace(
                        intent="refuse",
                        tool_id=None,
                        context=context,
                        identity_status=identity.status,
                    ),
                    "colleague_v3": True,
                    "safety_gate": "capability",
                    "router_llm_used": False,
                },
                **base_kwargs,
            ),
            route=route,
        )

    use_supervisor = supervisor_enabled()
    # 花名册/通讯录都认不出的 open_id：不能当同事查数（已知同事走 roster_known，不进这里）
    if identity.status in (
        "unlinked",
        "anonymous_web",
        "ambiguous",
        "open_id_mismatch",
        "bound_team_conflict",
    ):
        route = conv.RouteDecision(route="refuse", intent="refuse", notes=f"identity:{identity.status}")
        return _finish(
            AgentAnswer(
                text=_refuse_text(identity.status, text_in, permission.deny_reason),
                intent="refuse",
                refused=True,
                deny_reason=permission.deny_reason or f"identity:{identity.status}",
                fingerprint=fp.build_fingerprint(
                    context=context, permission=permission, tool_result=None
                ),
                trace={
                    **fp.build_trace(
                        intent="refuse",
                        tool_id=None,
                        context=context,
                        identity_status=identity.status,
                    ),
                    "colleague_v3": True,
                    "supervisor": False,
                    "router_llm_used": False,
                },
                **base_kwargs,
            ),
            route=route,
        )
    if use_supervisor:
        from . import supervisor as supermod

        result = supermod.handle_turn(
            con=con,
            user_text=text_in,
            identity=identity,
            permission=permission,
            context=context,
            session=session,
            invoke_tool=toolsmod.invoke_tool,
            render_tool_result=_render,
        )
        brain_note = "supervisor"
    else:
        result = colleague_v3.handle(
            con=con,
            user_text=text_in,
            identity=identity,
            permission=permission,
            context=context,
            session=session,
            invoke_tool=toolsmod.invoke_tool,
            render_tool_result=_render,
        )
        brain_note = "colleague_v3"

    # 映射 route 供 Session 更新
    if result.action == "ask" or result.intent in (
        "ask_published",
        "ask_relations",
        "feishu_search",
        "feishu_doc_get",
        "feishu_calendar_list",
        "feishu_discuss",
        "feishu_write",
        "list_issues",
    ):
        if result.intent == "ask_published":
            route_name = "ask"
        elif result.intent == "ask_relations":
            route_name = "relations"
        elif result.intent in (
            "feishu_search",
            "feishu_doc_get",
            "feishu_calendar_list",
            "feishu_discuss",
            "feishu_write",
        ):
            route_name = "feishu"
        else:
            route_name = "list"
        route = conv.RouteDecision(
            route=route_name,
            intent=result.intent,
            rewritten_query=str((result.trace or {}).get("ask_query") or text_in),
            notes=f"{brain_note}_ask",
        )
    elif result.action == "refuse" or result.refused:
        route = conv.RouteDecision(route="refuse", intent="refuse", notes=brain_note)
    else:
        route = conv.RouteDecision(
            route="general_conversation",
            intent="casual",
            notes=f"{brain_note}_speak",
        )

    tr = fp.build_trace(
        intent=result.intent,
        tool_id=(result.tools_called[0] if result.tools_called else None),
        context=context,
        identity_status=identity.status,
    )
    tr["colleague_v3"] = True
    tr["supervisor"] = bool(use_supervisor)
    tr["router_llm_used"] = False  # 无独立 Controller；Supervisor 内嵌规划
    tr["llm_used"] = bool(result.llm_used or getattr(result, "synthesize_llm_used", False))
    tr["colleague_action"] = result.action
    if result.model:
        tr["model_used"] = result.model
    tr.update(result.trace or {})
    if result.payload.get("temporal"):
        tr["temporal"] = result.payload.get("temporal")
    if "n_hits" in (result.payload or {}):
        tr["n_hits"] = result.payload.get("n_hits")
    if result.payload.get("claim_support"):
        tr["claim_support"] = result.payload.get("claim_support")
    if result.payload.get("progress"):
        tr["progress"] = result.payload.get("progress")
    # 交叉/成文观测：进 trace，供 harness/qa_log/评测读取（AgentAnswer 无顶层 payload）
    for k in ("cross_op", "crm_metric", "source_tier", "mouth_source", "partial"):
        if (result.payload or {}).get(k) not in (None, ""):
            tr[k] = result.payload.get(k)
    if isinstance(result.payload, dict) and result.payload:
        tr["supervisor_payload"] = {
            k: result.payload.get(k)
            for k in (
                "cross_op",
                "crm_metric",
                "source_tier",
                "mouth_source",
                "partial",
                "supervised",
                "crm_cross",
            )
            if k in result.payload
        }

    answer = AgentAnswer(
        text=result.text,
        intent=result.intent,
        tools_called=list(result.tools_called or []),
        fingerprint=fp.build_fingerprint(
            context=context, permission=permission, tool_result=None
        ),
        trace=tr,
        claim_bindings=list(result.claim_bindings or []),
        evidence_refs=list(result.evidence_refs or []),
        refused=bool(result.refused),
        deny_reason=result.deny_reason or "",
        **base_kwargs,
    )
    user_for_state = str((result.trace or {}).get("ask_query") or text_in)
    return _finish(
        answer,
        route=route,
        payload=result.payload if result.action == "ask" else None,
        user_for_state=user_for_state,
    )


def _whoami_text(identity) -> str:
    person = getattr(identity, "person", None) or {}
    if not isinstance(person, dict):
        person = {}
    display = (
        str(getattr(identity, "display_hint", None) or "").strip()
        or str(person.get("display") or person.get("name") or "").strip()
    )
    team = str(getattr(identity, "primary_team", None) or "").strip()
    if display:
        try:
            from ..push_service import friendly_name

            nick = friendly_name(display) or display
        except Exception:
            nick = display
        bit = f"你是 {nick}"
        if nick != display:
            bit += f"（{display}）"
        if team:
            bit += f" · {team}"
        return bit + "。想查周报直接说人名、花名或公司就行。"
    return "我这边还没认出你的名字。想查周报的话，直接说人名、花名或公司就行。"


def _refuse_text(status: str, text: str, deny_reason: str) -> str:
    from . import conversation as convmod

    if convmod._CAPABILITY_REFUSE.search(text or ""):
        return _REFUSE_CAPABILITY
    if intentmod._DRAFT_RAW.search(text or ""):  # noqa: SLF001
        if any(
            k in (text or "").lower()
            for k in ("草稿", "draft", "原文", "raw", "未上线", "查库")
        ) or "草稿" in (text or "") or "未上线" in (text or "") or "原文" in (text or ""):
            return _REFUSE_DRAFT
    if status in ("unlinked", "anonymous_web", "ambiguous", "open_id_mismatch"):
        return _REFUSE_BIND
    if status == "bound_team_conflict":
        return _REFUSE_CONFLICT
    if deny_reason:
        return _REFUSE_ACL
    return _REFUSE_GENERIC


def _render(
    result,
    intent: str,
    identity_status: str,
) -> tuple[str, list[ClaimBinding], list[str]]:
    if result.denied:
        err = str(result.error or "")
        if "identity" in err or "acl" in err:
            return (_REFUSE_ACL, [], [])
        return (
            "刚才没查成功，你可以再试一次；或换个说法问问。",
            [],
            [],
        )
    payload = result.payload or {}
    visible_bindings = [
        b for b in (result.claim_bindings or []) if b.status != "unsupported"
    ]
    if intent == "help":
        return str(payload.get("help") or "帮助"), visible_bindings, list(result.evidence_refs or [])
    if intent == "list_issues":
        issues = payload.get("issues") or []
        if not issues:
            return "当前没有已上线期次。", visible_bindings, list(result.evidence_refs or [])
        lines = [f"- {i.get('slug')} {i.get('period_label') or ''}".strip() for i in issues[:30]]
        return "已上线期次：\n" + "\n".join(lines), visible_bindings, list(result.evidence_refs or [])
    if intent == "feishu_search":
        answer = str(payload.get("answer") or "").strip()
        if not answer:
            if payload.get("empty") or not result.ok:
                answer = "飞书文档这边这轮没查到相关结果。"
            else:
                answer = "飞书文档这边这轮没查到相关结果。"
        return answer, visible_bindings, list(result.evidence_refs or [])
    if intent == "crm_search":
        answer = str(payload.get("text") or payload.get("answer") or "").strip()
        if not answer:
            answer = "硅谷 CRM 这边这轮没查到相关结果。"
        return answer, visible_bindings, list(result.evidence_refs or [])
    if intent in (
        "feishu_doc_get",
        "feishu_calendar_list",
        "feishu_discuss",
        "feishu_write",
    ):
        answer = str(payload.get("answer") or "").strip()
        if not answer:
            answer = "飞书这边这轮没查到相关结果。" if intent != "feishu_write" else "写入未完成。"
        return answer, visible_bindings, list(result.evidence_refs or [])
    answer = str(payload.get("answer") or "").strip()
    if not answer:
        answer = "周报侧这轮没有可直接对齐的条目（不等于飞书侧也没有）。"
    return answer, visible_bindings, list(result.evidence_refs or [])
