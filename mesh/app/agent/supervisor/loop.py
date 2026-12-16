"""MeshSupervisor loop — assign, observe, verify, replan, one mouth."""
from __future__ import annotations

import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Callable

from ..session_state import SessionContextState
from .. import answer_stream as astream
from . import mouth
from . import plan as planmod
from . import progress as progressmod
from . import verify as verifymod
from . import workers
from . import write_gate
from .types import DEFAULT_BUDGET, PlanStep, SupervisorResult, TaskGraph, TieredEnvelope

log = logging.getLogger("uvicorn.error")

# 共用同一 DB 连接时禁止并行：psycopg2 连接非线程安全。
# 历史故障：planner 同批扇出 3×ask.published → execute~300ms、evidence=0、成文「周报没有返回」。
_DB_SERIAL_TOOLS = frozenset(
    {
        "ask.published",
        "ask.relations_summary",
        "crm.search",
        "context.list_issues",
    }
)


def supervisor_enabled() -> bool:
    v = (os.environ.get("MESH_SUPERVISOR") or "1").strip().lower()
    return v not in ("0", "false", "off", "no")


def _envelope_contributed(e: TieredEnvelope) -> bool:
    """信封是否带来了可用事实（空命中 / 罐头未命中文不算贡献）。"""
    if not getattr(e, "ok", False):
        return False
    pl = getattr(e, "payload", None) or {}
    if not isinstance(pl, dict):
        pl = {}
    if pl.get("empty"):
        return False
    if getattr(e, "need_replan", False) and getattr(e, "replan_reason", "") == "empty_result":
        return False
    n_hits = int(pl.get("n_hits") or 0)
    mats = str(pl.get("materials") or "").strip()
    text = (getattr(e, "text", None) or "").strip()
    if n_hits > 0 or mats:
        return True
    if not text:
        return False
    # 仅罐头「未命中」不算贡献
    if "未在已上线周报" in text[:80] or "没查到相关结果" in text[:80]:
        return False
    return True


def dominant_source_tier(envelopes: list[TieredEnvelope], tools_called: list[str] | None = None) -> str:
    """按**有贡献的证据**定脚注来源，禁止「调过 feishu 工具就标飞书侧」。"""
    tiers: list[str] = []
    for e in envelopes or []:
        if not _envelope_contributed(e):
            continue
        t = (getattr(e, "tier", None) or "").strip()
        tool = str(getattr(e, "tool", "") or "")
        if not t:
            if tool.startswith("feishu."):
                t = "feishu_live"
            elif tool == "crm.search":
                t = "crm_prior"
            else:
                t = "published"
        tiers.append(t)
    if any(t == "published" for t in tiers) and any(t == "mesh_corpus" for t in tiers):
        return "mesh_corpus"
    if any(t == "published" for t in tiers):
        return "published"
    if any(t == "mesh_corpus" for t in tiers):
        return "mesh_corpus"
    if any(t == "crm_prior" for t in tiers):
        return "crm_prior"
    if any(t == "feishu_live" or t.startswith("feishu") for t in tiers):
        return "feishu_live"
    # 全空时再回落工具列表（避免脚注乱飘）
    tools = [str(t) for t in (tools_called or [])]
    if any(t.startswith("feishu.") for t in tools) and not any(t.startswith("ask.") for t in tools):
        return "feishu_live"
    if any(t == "crm.search" for t in tools) and not any(t.startswith("ask.") for t in tools):
        return "crm_prior"
    return "published"


def _remember_org_scope(session: Any, envelopes: list[TieredEnvelope]) -> None:
    """Directory 检索粘滞：仅当尚无 Mesh 主队时写入，避免盖住「我们团队」。"""
    if session is None:
        return
    cur = str(getattr(session, "active_team", "") or "").strip()
    if cur:
        try:
            from ...db import normalize_team

            if normalize_team(cur):
                return
        except Exception:
            pass
    for e in envelopes or []:
        if str(e.tool) != "feishu.search":
            continue
        if str((e.payload or {}).get("resource_type") or "") != "directory":
            continue
        kw = str((e.payload or {}).get("keyword") or "").strip()
        if kw:
            session.active_team = kw[:80]
            return


def _execute_graph(
    graph: TaskGraph,
    *,
    con: Any,
    identity: Any,
    permission: Any,
    context: Any,
    invoke_tool: Callable[..., Any],
    render_tool_result: Callable[..., Any],
    user_text: str = "",
    resolved_names: list[str] | None = None,
) -> tuple[list[TieredEnvelope], list[str], str, list[str]]:
    t0 = time.monotonic()
    budget = dict(graph.budget or DEFAULT_BUDGET)
    max_steps = int(budget.get("plan_steps") or 8)
    max_calls = int(budget.get("tool_calls") or 12)
    wall = float(budget.get("wall_time_sec") or 60.0)
    steps = list(graph.steps or [])[:max_steps]
    done: dict[str, TieredEnvelope] = {}
    tools_called: list[str] = []
    progress: list[str] = []
    budget_hit = ""
    calls = 0

    def _ready(s: PlanStep) -> bool:
        return all(d in done for d in (s.depends_on or []))

    while len(done) < len(steps):
        if time.monotonic() - t0 > wall:
            budget_hit = "wall_time"
            break
        if calls >= max_calls:
            budget_hit = "tool_calls"
            break
        batch = [s for s in steps if s.id not in done and _ready(s)]
        if not batch:
            budget_hit = budget_hit or "dependency_stuck"
            break
        groups: dict[str, list[PlanStep]] = {}
        for s in batch:
            g = s.parallel_group or f"_serial_{s.id}"
            groups.setdefault(g, []).append(s)

        for _g, group_steps in groups.items():
            if time.monotonic() - t0 > wall or calls >= max_calls:
                budget_hit = budget_hit or (
                    "wall_time" if time.monotonic() - t0 > wall else "tool_calls"
                )
                break
            for s in group_steps:
                label = workers.progress_for(s.worker or workers.resolve_worker(s.tool, s.args))
                if label not in progress:
                    progress.append(label)
                    progressmod.emit_progress(label)

            def _run_one(step: PlanStep) -> TieredEnvelope:
                nonlocal calls
                prior = [done[d] for d in (step.depends_on or []) if d in done]
                # 同批之前已完成的步骤也可见（同图上下文）
                prior = list(done.values()) + prior
                env = workers.run_step(
                    step,
                    con=con,
                    identity=identity,
                    permission=permission,
                    context=context,
                    invoke_tool=invoke_tool,
                    render_tool_result=render_tool_result,
                    prior=prior,
                    user_text=user_text,
                    resolved_names=resolved_names,
                )
                calls += 1
                tools_called.append(step.tool)
                return env

            must_serial = len(group_steps) == 1 or any(
                (s.tool or "").strip() in _DB_SERIAL_TOOLS for s in group_steps
            )
            if must_serial:
                for s in group_steps:
                    env = _run_one(s)
                    done[env.step_id] = env
            else:
                # 仅飞书等无共享 con 写路径的 I/O 步骤并行；由环境变量覆盖
                max_workers = int(os.environ.get("MESH_SUPERVISOR_STEP_WORKERS") or 8)
                with ThreadPoolExecutor(max_workers=min(max_workers, len(group_steps))) as pool:
                    futs = {pool.submit(_run_one, s): s for s in group_steps}
                    for fut in as_completed(futs):
                        env = fut.result()
                        done[env.step_id] = env
        if budget_hit:
            break

    ordered = [done[s.id] for s in steps if s.id in done]
    return ordered, tools_called, budget_hit, progress


def handle_turn(
    *,
    con: Any,
    user_text: str,
    identity: Any,
    permission: Any,
    context: Any,
    session: SessionContextState,
    invoke_tool: Callable[..., Any],
    render_tool_result: Callable[..., Any],
) -> SupervisorResult:
    from .. import company_context
    from ...request_cache import RequestCache

    # 请求级缓存：避免同请求内重复构建 company_context / person_resolve
    request_cache = RequestCache(ttl_s=60.0)

    from .. import conversation as convmod

    raw_q = (user_text or "").strip()
    # 会话内语气/偏好信号 → colleague_pref（供 mouth；非事实）
    try:
        from .. import colleague_core as ccore

        ccore.apply_user_signal(session, raw_q)
    except Exception:
        pass
    q, sticky_meta = convmod.sticky_rewrite(raw_q, session)
    company = company_context.assemble(
        identity=identity,
        permission=permission,
        context=context,
        session=session,
        user_text=q,
        request_cache=request_cache,
    )
    company_block = company.prompt_block()

    from .. import person_resolve as pr

    people_res = pr.resolve_people_in_text(q, session=session, request_cache=request_cache)
    pr.sanitize_session_people(session)
    pr.remember_hits(session, people_res.hits)
    resolved_names = [h.canonical for h in people_res.hits if getattr(h, "canonical", "")]
    # 粘性改写带上的会话人名（他们→万东峰…）并入本轮解析
    for n in sticky_meta.get("sticky_people") or []:
        s = str(n or "").strip()
        if s and s not in resolved_names:
            resolved_names.append(s)
    # 花名已解析：问句旁注全名，便于 FTS / planner 用全名检索
    if people_res.hits:
        annotated = str(people_res.expanded_query or "").strip()
        if "【人名解析" in annotated:
            annotated = annotated.split("【人名解析", 1)[0].strip()
        if annotated:
            q = annotated
    if session is not None:
        # 粘性改写后的问句进工作记忆，便于本轮 planner / 下轮承接
        session.last_query = q[:200]
        ident_team = str(getattr(identity, "primary_team", None) or "").strip()
        if ident_team:
            # 每轮用当前发言者主队刷新，防止 directory 关键词或上一发言者粘滞盖住「我们团队」
            session.active_team = ident_team

    # Plan 前只注入「作为某队」视角（给 planner）；主队同事名单等 plan 后按 retrieve_scope 投影。
    acting = ""
    try:
        from .plan import parse_acting_team

        acting = parse_acting_team(q)
        if acting:
            from ..feishu_hands import org_directory as od

            teammates, _label = od.our_team_members(acting, limit=16)
            company_block += (
                "\n\n## 本轮用户指定视角（角色扮演，≠提问者主队）\n"
                f"按「{acting}」视角回答「该关注 / 我们」；"
                "不要用提问者主队同事名单，也不要把硅谷 CRM 当默认关注名单"
                "（除非用户明确问硅谷/人脉/BD）。\n"
            )
            if teammates:
                company_block += f"{acting}同事参考：" + "、".join(teammates) + "\n"
    except Exception:
        pass

    # 系统生成的人/队画像：plan + mouth 共用（先验排序/视角，非事实、非 ACL）
    try:
        from .. import colleague_profiles as cp

        profile_block = cp.prompt_block_for(
            identity, acting_team=str(acting or "").strip()
        )
        if profile_block:
            company_block += "\n\n" + profile_block
    except Exception:
        pass

    # 个人使用偏好（跨 session；MESH_USAGE_PREF 默认关 → 空块，零影响）
    try:
        from .. import usage_prefs as upref

        usage_block = upref.prompt_block_for(identity)
        if usage_block:
            company_block += "\n\n" + usage_block
    except Exception:
        pass

    # 用户会话偏好（说短点 / 像同事）：进成文上下文
    try:
        pref = str(getattr(session, "colleague_pref", "") or "").strip()
        if pref:
            company_block += (
                "\n\n## 本会话用户表达偏好（非事实）\n"
                f"{pref}\n"
                "成文时遵守；不要复读这条偏好给用户。\n"
            )
    except Exception:
        pass

    out = SupervisorResult(
        llm_used=False,
        trace={
            "supervisor": True,
            "colleague_v4": True,
            "sticky_rewrite": sticky_meta if sticky_meta.get("sticky") else None,
            "person_resolve": people_res.to_dict(),
            "company_understanding": {
                "ontology_team": company.ontology.primary_team,
                "wiki_matched": [p.slug for p in company.wiki.matched],
            },
        },
    )

    hard = write_gate.hard_confirm_or_cancel(q, session)
    if hard:
        graph = TaskGraph(goal=q[:200], mode=hard)
        wr = write_gate.run_write(
            mode=hard,
            graph=graph,
            con=con,
            user_text=q,
            identity=identity,
            permission=permission,
            context=context,
            session=session,
            invoke_tool=invoke_tool,
            render_tool_result=render_tool_result,
            company_block=company_block,
        )
        wr.trace = {**out.trace, **(wr.trace or {}), "hard_write": hard}
        return wr

    timings: dict[str, int] = {}
    t_plan = time.monotonic()
    graph, pmeta = planmod.plan_turn(
        q,
        company_block=company_block,
        identity=identity,
        session=session,
        resolved_people=people_res.hits,
    )
    timings["plan_ms"] = int((time.monotonic() - t_plan) * 1000)
    out.llm_used = bool(pmeta.get("llm_used"))
    out.model = pmeta.get("model")
    # Batch5：sticky 结构粘性 → 与 planner followup 对齐（不扩正则路由）
    if sticky_meta.get("sticky"):
        rs = str(getattr(graph, "retrieve_scope", "") or "").strip().lower()
        if rs not in ("followup", "team", "self"):
            graph.retrieve_scope = "followup"
            try:
                graph.steps = planmod.stamp_intent_on_steps(
                    list(graph.steps or []),
                    retrieve_scope="followup",
                    need_urls=bool(getattr(graph, "need_urls", False)),
                )
            except Exception:
                pass
        if sticky_meta.get("reason") == "published_want_link":
            graph.need_urls = True
            try:
                graph.steps = planmod.stamp_intent_on_steps(
                    list(graph.steps or []),
                    retrieve_scope=str(graph.retrieve_scope or "followup"),
                    need_urls=True,
                )
            except Exception:
                pass
        out.trace["sticky_followup_aligned"] = True
    out.trace["retrieve_scope"] = getattr(graph, "retrieve_scope", "") or ""
    out.trace["need_urls"] = bool(getattr(graph, "need_urls", False))
    # Mouth：仅 retrieve_scope=team 时投影主队同事（不写死「我们=主队」）
    try:
        if (
            not acting
            and str(getattr(graph, "retrieve_scope", "") or "") == "team"
        ):
            team = str(getattr(identity, "primary_team", None) or "").strip()
            if team:
                from ..feishu_hands import org_directory as od

                teammates, label = od.our_team_members(team, limit=16)
                if teammates:
                    company_block += (
                        "\n\n## 提问者业务队同事（retrieve_scope=team，「我们团队」= Mesh 业务队："
                        + (label or team)
                        + "）\n"
                        + "、".join(teammates)
                        + "\n规则：这些人算提问者的团队；同业务队下各飞书叶子部门都算。"
                        + "被问到的人若材料里有「部门:」就直接用，不要说缺部门。"
                    )
    except Exception:
        pass
    # CRM 短追问粘性：仅 CRM 会话短追问才保 Takes；周报/他们指代粘性禁止灌 CRM
    sticky_reason = str(sticky_meta.get("reason") or "")
    if sticky_meta.get("sticky") and sticky_reason.startswith("crm"):
        steps = list(graph.steps or [])
        crm_steps = [s for s in steps if (s.tool or "").strip() == "crm.search"]
        if not crm_steps:
            steps.insert(
                0,
                PlanStep(
                    id="crm_sticky",
                    worker=workers.resolve_worker("crm.search", {"mode": "take"}),
                    tool="crm.search",
                    args={"query": q[:160], "mode": "take", "limit": 24},
                    parallel_group="evidence",
                ),
            )
            graph.steps = steps
            out.trace["crm_sticky_ensured"] = True
        else:
            for s in crm_steps:
                args = dict(s.args or {})
                mode_s = str(args.get("mode") or "").strip().lower()
                if mode_s in ("", "auto", "stats", "recent"):
                    args["mode"] = "take"
                args["query"] = str(args.get("query") or q)[:160]
                args["limit"] = max(int(args.get("limit") or 0), 24)
                s.args = args
            out.trace["crm_sticky_forced_take"] = True
    # 已解析全名钉进 ask/crm 步骤，避免 planner 仍用花名空查
    if resolved_names and graph.steps:
        for s in graph.steps:
            tool = (s.tool or "").strip()
            if not (tool.startswith("ask.") or tool == "crm.search"):
                continue
            args = dict(s.args or {})
            names = [
                str(n).strip()
                for n in (args.get("person_names") or [])
                if str(n).strip()
            ]
            for n in resolved_names:
                if n and n not in names:
                    names.append(n)
            if names:
                args["person_names"] = names[:16]
                s.args = args
    out.trace["planner"] = pmeta
    out.trace["task_graph"] = graph.to_dict()
    out.trace["resolved_names"] = list(resolved_names[:12])
    replans_left = int((graph.budget or DEFAULT_BUDGET).get("replans") or 2)

    mode = graph.mode
    if mode in ("prepare_write", "confirm_write", "cancel_write"):
        wr = write_gate.run_write(
            mode=mode,
            graph=graph,
            con=con,
            user_text=q,
            identity=identity,
            permission=permission,
            context=context,
            session=session,
            invoke_tool=invoke_tool,
            render_tool_result=render_tool_result,
            company_block=company_block,
        )
        wr.llm_used = bool(wr.llm_used or out.llm_used)
        wr.trace = {**out.trace, **(wr.trace or {})}
        return wr

    if mode == "refuse":
        out.action = "refuse"
        out.refused = True
        out.deny_reason = "supervisor_refuse"
        out.intent = "refuse"
        out.text = mouth.sanitize(graph.refuse_text or "这个我做不了。")
        return out

    if mode == "speak" or not graph.steps:
        t_mouth = time.monotonic()
        astream.begin_final_stream()
        try:
            text, smeta = mouth.speak(
                q,
                identity,
                session,
                company_block=company_block,
                hint=graph.speak_hint,
            )
        finally:
            astream.end_final_stream()
        timings["mouth_ms"] = int((time.monotonic() - t_mouth) * 1000)
        out.action = "speak"
        out.intent = "casual"
        out.text = text
        out.llm_used = bool(out.llm_used or smeta.get("llm_used"))
        if smeta.get("model"):
            out.model = smeta.get("model")
        out.trace["mouth"] = "speak"
        out.trace["timings"] = timings
        return out

    t_execute = time.monotonic()
    # 主管路径补会话线索：会话状态 + 已解析人名，仅喂检索（不进成文原话）
    # 用户「作为某队」角色扮演时不要灌提问者主队 / 会话残留人名，否则周报召回被带跑。
    search_user_text = q
    try:
        from .plan import _ACTING_TEAM_RE, parse_acting_team

        acting = parse_acting_team(q)
        if acting:
            bare = _ACTING_TEAM_RE.sub("", q).strip(" ，,。.?？") or q
            search_user_text = f"{acting} {bare}"[:400]
        else:
            # 默认不灌 active_team：只认 graph.retrieve_scope=team（planner 字段）。
            # 实体 / 上轮问句仍可作指代线索（换题去粘由 Batch4/5 收）。
            parts: list[str] = []
            if str(getattr(graph, "retrieve_scope", "") or "") == "team":
                team_ctx = str(getattr(session, "active_team", "") or "").strip()
                if team_ctx:
                    parts.append(team_ctx)
            ents = list(getattr(session, "active_entities", None) or [])[:6]
            if ents:
                parts.append("、".join(str(x) for x in ents if str(x).strip()))
            prev = str(getattr(session, "last_query", "") or "").strip()
            if prev and prev != q:
                parts.append(prev[:120])
            extra = " ".join(p for p in parts if p).strip()
            if extra:
                search_user_text = f"{q} {extra}"[:400]
    except Exception:
        search_user_text = q
    envelopes, tools_called, budget_hit, progress = _execute_graph(
        graph,
        con=con,
        identity=identity,
        permission=permission,
        context=context,
        invoke_tool=invoke_tool,
        render_tool_result=render_tool_result,
        user_text=search_user_text,
        resolved_names=resolved_names,
    )
    timings["execute_ms"] = int((time.monotonic() - t_execute) * 1000)
    out.progress = list(progress)
    out.tools_called = list(tools_called)
    _remember_org_scope(session, envelopes)
    verdict = verifymod.verify(envelopes, graph=graph)
    out.trace["verify"] = {
        k: verdict[k]
        for k in ("ok_count", "total", "tiers", "cross_bucket", "want_replan", "replan_reason", "unused_sources")
        if k in verdict
    }

    t_replan = time.monotonic()
    replan_count = 0
    while verdict.get("want_replan") and replans_left > 0:
        replans_left -= 1
        replan_count += 1
        out.trace.setdefault("replans", []).append(verdict.get("replan_reason") or "replan")
        graph2, pmeta2 = planmod.plan_turn(
            q,
            company_block=company_block,
            identity=identity,
            session=session,
            observations=verdict.get("observations") or [],
            resolved_people=people_res.hits,
        )
        out.llm_used = bool(out.llm_used or pmeta2.get("llm_used"))
        out.trace.setdefault("replan_meta", []).append(pmeta2)
        if graph2.mode != "work" or not graph2.steps:
            break
        same_tools = [s.tool for s in graph2.steps] == [s.tool for s in graph.steps]
        same_args = [dict(s.args or {}) for s in graph2.steps] == [
            dict(s.args or {}) for s in graph.steps
        ]
        if same_tools and same_args:
            break
        graph = graph2
        t_reexec = time.monotonic()
        envelopes, tools_called2, budget_hit, progress2 = _execute_graph(
            graph,
            con=con,
            identity=identity,
            permission=permission,
            context=context,
            invoke_tool=invoke_tool,
            render_tool_result=render_tool_result,
            user_text=search_user_text,
            resolved_names=resolved_names,
        )
        timings[f"reexecute_{replan_count}_ms"] = int((time.monotonic() - t_reexec) * 1000)
        out.tools_called.extend(tools_called2)
        for p in progress2:
            if p not in out.progress:
                out.progress.append(p)
        _remember_org_scope(session, envelopes)
        verdict = verifymod.verify(envelopes, graph=graph)
        out.trace["verify"] = {
            k: verdict[k]
            for k in ("ok_count", "total", "tiers", "cross_bucket", "want_replan", "replan_reason", "unused_sources")
            if k in verdict
        }
    timings["replan_ms"] = int((time.monotonic() - t_replan) * 1000)
    timings["replan_count"] = replan_count

    skipped = len(graph.steps or []) - len(envelopes)
    partial = bool(budget_hit) or skipped > 0 or any(not e.ok for e in envelopes)
    t_mouth = time.monotonic()
    astream.begin_final_stream()
    try:
        text, mouth_meta, columns = mouth.synthesize_work(
            q,
            envelopes,
            identity=identity,
            session=session,
            company_block=company_block,
            graph=graph,
            partial=partial,
            budget_hit=budget_hit,
        )
    finally:
        astream.end_final_stream()
    timings["mouth_ms"] = int((time.monotonic() - t_mouth) * 1000)
    out.llm_used = bool(out.llm_used or mouth_meta.get("llm_used"))
    if mouth_meta.get("model"):
        out.model = mouth_meta.get("model")
    out.synthesize_llm_used = bool(mouth_meta.get("llm_used"))
    out.trace["mouth"] = mouth_meta
    out.action = "ask"
    out.intent = (
        "feishu_search"
        if any(str(t).startswith("feishu.") for t in out.tools_called)
        else (
            "crm_search"
            if any(str(t) == "crm.search" for t in out.tools_called)
            and not any(str(t).startswith("ask.") for t in out.tools_called)
            else "ask_published"
        )
    )
    out.text = mouth.sanitize(text)
    # 来源分层：按有贡献的证据主导（空 feishu/空 CRM 调用不再抢脚注）
    source_tier = dominant_source_tier(envelopes, out.tools_called)
    crm_metric = ""
    cross_op = ""
    for e in envelopes:
        pl = getattr(e, "payload", None) or {}
        if isinstance(pl, dict):
            crm_metric = crm_metric or str(pl.get("crm_metric") or "")
            cross_op = cross_op or str(pl.get("cross_op") or pl.get("cross_op_obs") or "")
    out.payload = {
        "columns": columns,
        "partial": partial,
        "complexity": graph.band,
        "source_tier": source_tier,
        "orchestrated": True,
        "supervised": True,
        "progress": list(out.progress),
        "mouth_source": mouth_meta.get("source") or "",
        "crm_metric": crm_metric,
        "cross_op": cross_op,
    }
    out.trace["source_tier"] = out.payload["source_tier"]
    out.trace["crm_metric"] = crm_metric
    out.trace["cross_op"] = cross_op
    out.trace["ask_query"] = q
    out.trace["progress"] = list(out.progress)
    out.trace["envelopes"] = [e.to_dict() for e in envelopes]
    out.trace["budget_hit"] = budget_hit
    out.trace["timings"] = timings
    # 汇总各 step 的 claim 级证据（去重、保序），供 Evidence / answer_status 使用。
    # 此前该字段从未回填 → evidence_refs 恒空、answer_status 恒 unknown。
    ev_all: list[str] = []
    bind_all: list[Any] = []
    for e in envelopes:
        for ref in e.evidence_refs or []:
            s = str(ref)
            if s and s not in ev_all:
                ev_all.append(s)
        for b in e.claim_bindings or []:
            bind_all.append(b)
    out.evidence_refs = ev_all
    out.claim_bindings = bind_all
    log.info(
        "supervisor done mode=work band=%s tools=%s chars=%s evidence=%s bindings=%s "
        "progress=%s timings=%s",
        graph.band,
        out.tools_called,
        len(out.text or ""),
        len(ev_all),
        len(bind_all),
        out.progress,
        timings,
    )
    return out
