"""Agent Tool → Mesh 真实检索能力（非 stub）。

ask.published      → ask_engine.prepare（过闸条目语料；工具名历史兼容）
ask.relations_summary → published_json + relation_display.reader_visible

不在此扩 Planner/ReAct；Answer 优先用 prepare.direct_answer，
否则用检索上下文拼可追溯摘要（避免 Agent 路径强依赖 LLM 才能验收契约）。
可选：环境 MESH_AGENT_USE_LLM=1 时再调 llm 成文。
"""
from __future__ import annotations

import json
import os
import re
from typing import Any

from ..ask_scope import AskScope
from .. import ask_engine, relation_display
from .models import (
    AgentContext,
    ClaimBinding,
    IdentityResult,
    PermissionDecision,
    ToolResult,
)


def _deny_local(tool_id: str, reason: str) -> ToolResult:
    return ToolResult(ok=False, tool_id=tool_id, denied=True, error=reason)


def scope_from_agent(
    identity: IdentityResult,
    permission: PermissionDecision,
    context: AgentContext,
    con=None,
    *,
    query: str = "",
    team_filter: str = "",
    apply_team_focus: bool = False,
) -> tuple[AskScope, dict]:
    """构建 AskScope：IssueRef ⊥ TimeWindow（Context 锚点 ≠ 检索硬锁期次）。

    team_focus 只是权限侧「默认关注队」，不是周报桶硬 ACL。
    只有显式 team_filter / apply_team_focus=True 时才按桶过滤；
    「我们团队」按 Mesh 业务队人名扩召回，不能用叶子部门把同队其他组砍掉。
    """
    from . import temporal as temporal_mod

    qs = permission.query_scope or context.query_scope or {}
    focus = (qs.get("team_focus") or "") if isinstance(qs, dict) else ""
    team = (team_filter or "").strip()
    if not team and apply_team_focus:
        team = (focus or "").strip()
    context_slug = ""
    issue_date_from = None
    issue_date_to = None
    issue_mode = ""
    if context.issue_ref and context.issue_ref.mode != "none":
        context_slug = context.issue_ref.slug or ""
        issue_mode = context.issue_ref.mode or ""
        if con is not None and context_slug:
            row = con.execute(
                "SELECT date_start, date_end FROM issues WHERE slug=?", (context_slug,)
            ).fetchone()
            if row:
                issue_date_from = (row["date_start"] or "").strip() or None
                issue_date_to = (row["date_end"] or "").strip() or None
    q = query or context.text or ""
    sem = temporal_mod.resolve_time_semantics(
        q,
        issue_mode=issue_mode,
        issue_slug=context_slug,
        has_event_time=False,
    )
    # 检索 slug：time_window 清空 → 跨已发布；Context IssueRef 仍保留在 sem.issue_slug
    slug = temporal_mod.retrieval_slug_for_scope(sem, context_slug)
    date_from, date_to = temporal_mod.apply_time_filter_to_dates(
        sem,
        issue_date_from=issue_date_from,
        issue_date_to=issue_date_to,
        query=q,
    )
    channel = context.channel or identity.channel or "web"
    # 推送：强制只看最新两期（覆盖「最近」软窗 / 全量 / 本周钉单期）
    if channel == "push" and con is not None:
        try:
            from ..issue_period import published_window_for_latest

            push_n = int((os.environ.get("MESH_PUSH_ISSUE_LIMIT") or "2").strip() or "2")
            pdf, pdt, _ = published_window_for_latest(con, limit=max(1, push_n))
            if pdf:
                date_from, date_to = pdf, pdt
                slug = ""  # 跨这两期，不钉单期
        except Exception:
            pass
    scope = AskScope(
        channel=channel,
        slug=slug,
        team=team or "",
        date_from=date_from,
        date_to=date_to,
        user_id=identity.mesh_user_id,
        feishu_open_id=identity.feishu_open_id or "",
        chat_id=context.chat_id or "",
        thread_id=context.thread_id or "",
        web_session_id=context.session_id or "",
        role=identity.mesh_role or "viewer",
        user_team=identity.primary_team or "",
    )
    return scope, sem.to_dict()


_CLUE_MARK = "【检索线索"


def _ctx_key(ctx: dict) -> str:
    if not isinstance(ctx, dict):
        return ""
    iid = ctx.get("条目ID") or ctx.get("item_id")
    if iid is not None and str(iid).strip():
        return f"item:{iid}"
    cid = ctx.get("chunk_id") or ctx.get("chunkId")
    if cid:
        return f"chunk:{cid}"
    title = str(ctx.get("标题") or ctx.get("title") or "").strip()
    issue = str(ctx.get("期号") or ctx.get("issue") or "").strip()
    body = str(ctx.get("内容") or ctx.get("body") or "").strip()[:80]
    return f"t:{issue}:{title}:{body}"


def _merge_contexts(*groups: list[dict], limit: int = 100) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    for group in groups:
        for ctx in group or []:
            if not isinstance(ctx, dict):
                continue
            sec = str(ctx.get("章节") or ctx.get("section") or "")
            if sec in ("检索范围", "查询说明", "检索说明"):
                # 保留第一组的范围说明即可
                key = f"meta:{sec}:{ctx.get('标题')}"
            else:
                key = _ctx_key(ctx)
            if not key or key in seen:
                continue
            seen.add(key)
            out.append(ctx)
            if len(out) >= limit:
                return out
    return out


def _prepare_search_contexts(
    con,
    scope: AskScope,
    q: str,
    search_q: str,
) -> list[dict]:
    sq = (search_q or "").strip()
    if not sq:
        return []
    try:
        prep = ask_engine.prepare(con, q, scope, search_q=sq, use_vector=False)
    except TypeError:
        try:
            prep = ask_engine.prepare(con, q, scope, search_q=sq)
        except Exception:
            return []
    except Exception:
        return []
    return list(prep.get("contexts") or [])


def _expand_person_contexts(
    con,
    scope: AskScope,
    q: str,
    person_names: list[str],
) -> list[dict]:
    """人名扩召回：分批独立 prepare，避免长串人名挤爆单次 FTS。"""
    names = [n for n in person_names if n and n not in (q or "")]
    if not names:
        return []
    merged: list[dict] = []
    # 每批 ≤3 个名；最多 4 批，控制成本
    batches = [names[i : i + 3] for i in range(0, min(len(names), 12), 3)]
    for batch in batches[:4]:
        merged.extend(_prepare_search_contexts(con, scope, q, " ".join(batch)))
    return merged


def _expand_team_contexts(
    con,
    scope: AskScope,
    q: str,
    teams: list[str],
) -> list[dict]:
    """团队层扩召回：用队名做检索词，不按桶硬过滤。"""
    merged: list[dict] = []
    for t in teams[:6]:
        label = str(t or "").strip()
        if not label:
            continue
        merged.extend(
            _prepare_search_contexts(con, scope, q, f"{label} 近期进展 重点 关注")
        )
    return merged


def _expand_company_contexts(con, scope: AskScope, q: str) -> list[dict]:
    """公司层保底：各队近期重点，避免「只查人名没命中就空」。"""
    return _prepare_search_contexts(
        con, scope, q, "各队近期重点 重要事项 需要关注 进展"
    )


def _evidence_from_contexts(contexts: list[dict], slug: str) -> list[str]:
    from ..issue_period import is_issue_date_slug, normalize_issue_slug
    refs: list[str] = []
    for i, ctx in enumerate(contexts or []):
        if not isinstance(ctx, dict):
            continue
        sec = str(ctx.get("章节") or ctx.get("section") or "")
        if sec in ("检索范围", "查询说明", "检索说明"):
            continue
        cid = ctx.get("chunk_id") or ctx.get("chunkId")
        iid = ctx.get("条目ID") or ctx.get("item_id")
        if cid:
            refs.append(f"ev:chunk:{cid}")
        elif iid is not None and str(iid).strip():
            refs.append(f"ev:item:{iid}")
        else:
            # 优先库内 slug；期号可能已是读者可见标签（2026.8.31）
            raw = ctx.get("issue_slug") or ctx.get("期号") or ctx.get("issue") or slug or ""
            issue = normalize_issue_slug(raw)
            if not is_issue_date_slug(issue):
                issue = normalize_issue_slug(slug) or ""
            refs.append(f"ev:ctx:{issue or 'na'}:{i}")
    # 去重保序
    seen: set[str] = set()
    out: list[str] = []
    for r in refs:
        if r not in seen:
            seen.add(r)
            out.append(r)
    return out[:100]


_URL_RE = re.compile(r"https?://[^\s)\]>\"'，,；;]+", re.I)


def _extract_urls(*blobs: str) -> list[str]:
    """从正文里抽出完整 URL；截断尾巴（无 TLD 收尾）的丢掉。"""
    out: list[str] = []
    for blob in blobs:
        for m in _URL_RE.findall(blob or ""):
            u = m.rstrip(".,;:。、")
            # 明显被截断的（末尾还在 path 中间、无域名点）跳过
            if len(u) < 12 or "://" not in u:
                continue
            host = u.split("://", 1)[-1].split("/", 1)[0]
            if "." not in host:
                continue
            if u not in out:
                out.append(u)
    return out


def _url_looks_complete(url: str) -> bool:
    """与 mouth.url_looks_complete 共用同一套完整链口径（Batch3）。"""
    from .supervisor.mouth import url_looks_complete

    return url_looks_complete(url)


def _truthy_arg(raw: Any) -> bool:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)):
        return bool(raw)
    return str(raw or "").strip().lower() in ("1", "true", "yes", "y", "on")


def _pointer_as_url(pointer: str) -> str:
    """items.pointer 若是 host/path，补成 https:// 完整链。"""
    p = (pointer or "").strip().strip("<>")
    if not p or any(ch.isspace() for ch in p):
        return ""
    if p.startswith(("http://", "https://")):
        return p if _url_looks_complete(p) else ""
    # about.geekpark.net/slug 或 www.geekpark.net/news/123
    if re.match(r"^(?:www\.)?[A-Za-z0-9.-]+\.[A-Za-z]{2,}/[A-Za-z0-9_./%-]+$", p):
        cand = "https://" + p.lstrip("/")
        return cand if _url_looks_complete(cand) else ""
    return ""


def _bare_item_pointer(pointer: str) -> str:
    try:
        from ..segment_cache import strip_segment_digest_prefix

        return strip_segment_digest_prefix(pointer or "").strip()
    except Exception:
        return (pointer or "").strip()


def extract_source_record_block(
    source_text: str, pointer: str, *, max_chars: int = 12000
) -> str:
    """从聚合 sources.text 按 pointer（如「记录2」）切出单条沟通原始字段块。"""
    bare = _bare_item_pointer(pointer)
    mnum = re.search(r"记录\s*(\d+)", bare)
    if not mnum:
        return ""
    n = mnum.group(1)
    m = re.search(
        rf"#####\s*记录\s*{n}\b.*?(?=\n#####\s*记录\s*\d+|\Z)",
        source_text or "",
        re.S,
    )
    if not m:
        return ""
    cap = max(500, int(max_chars or 12000))
    return (m.group(0) or "").strip()[:cap]


def _fetch_source_record_block(
    con, source_id: Any, pointer: str, *, max_chars: int = 12000
) -> str:
    if con is None or source_id is None or not str(pointer or "").strip():
        return ""
    try:
        sid = int(source_id)
    except Exception:
        return ""
    try:
        row = con.execute(
            "SELECT text FROM sources WHERE id=?", (sid,)
        ).fetchone()
    except Exception:
        return ""
    if not row:
        return ""
    try:
        text = row["text"] if hasattr(row, "keys") else row[0]
    except Exception:
        text = ""
    return extract_source_record_block(
        str(text or ""), str(pointer or ""), max_chars=max_chars
    )


def _body_needs_source_record(body: str) -> bool:
    """抽取过短或只剩「已挂原始记录」时，应用源记录块补上下文。"""
    b = (body or "").strip()
    if len(b) < 80:
        return True
    if "已挂原始记录" in b and len(b) < 160:
        return True
    if re.fullmatch(r".{0,40}沟通交流[，。]?已挂原始记录.{0,40}", b):
        return True
    return False


def _pointer_looks_like_talk_record(pointer: str) -> bool:
    return bool(re.search(r"记录\s*\d+", _bare_item_pointer(pointer or "")))


def _annotate_title_only_source_link(block: str) -> str:
    """「原始记录」仅有标题、无 http 时标明缺口，避免成文谎称有可点地址。"""
    b = (block or "").strip()
    if not b:
        return b
    if re.search(r"https?://", b, re.I):
        return b
    if "源表未填可点" in b or "仅有标题、无链接" in b:
        return b
    m = re.search(
        r"\*\*原始记录（妙记/文档）\*\*\s*[:：]\s*(.+)",
        b,
    )
    if not m:
        return b
    title = (m.group(1) or "").strip()
    # 空 / 无 / 暂无 不当成可解析标题
    if not title or title in ("无", "暂无", "-", "—", "N/A", "n/a"):
        return b + "\n- **原始记录链接**: （源表该行为空，无妙记/文档 URL）"
    # 去掉可能的 markdown 外壳后仍无 http
    bare = re.sub(r"[\[\]\(\)]", "", title).strip()
    if re.search(r"https?://", bare, re.I):
        return b
    note = (
        f"\n- **原始记录链接**: （源表未填可点 URL；仅有标题「{bare[:80]}」。"
        "要地址需飞书现搜该标题，或请填报人补链接。）"
    )
    return b + note


def format_source_record_for_materials(
    block: str, *, full: bool = False, meta_cap: int = 1600, full_cap: int = 10000
) -> str:
    """成文用源记录：默认挂字段+链接；full 时再带抓取的文档正文。"""
    b = (block or "").strip()
    if not b:
        return ""
    if full:
        return _annotate_title_only_source_link(b)[
            : max(1000, int(full_cap or 10000))
        ]
    if "抓取的文档内容" in b:
        head = b.split("抓取的文档内容", 1)[0].rstrip()
        note = "\n\n（源侧已抓取文档正文；本次未展开全文。若要纪要原文请明确要「原始上下文/纪要全文」。）"
        return _annotate_title_only_source_link(head + note)[
            : max(400, int(meta_cap or 1600))
        ]
    return _annotate_title_only_source_link(b)[: max(400, int(meta_cap or 1600))]


def _linked_title(title: str, urls: list[str]) -> str:
    """标题直接带可点 Markdown 链，避免 mouth 因禁「链接:」字段而丢 URL。"""
    t = (title or "").strip()
    if not t:
        return t
    if "](http" in t or "](https" in t:
        return t
    u = ""
    for cand in urls or []:
        if _url_looks_complete(cand):
            u = cand.strip()
            break
    if not u:
        return t
    label = t if (t.startswith("《") and t.endswith("》")) else f"《{t}》"
    # 已是 [《x》](...) 形态则不重复包
    if label.startswith("[") and "](" in label:
        return label
    return f"[{label}]({u})"


def _issue_status_map(con, contexts: list[dict]) -> dict[str, str]:
    """slug → status；供成文区分已上线 vs 仅过闸未上线。"""
    from ..issue_period import normalize_issue_slug

    slugs: set[str] = set()
    for ctx in contexts or []:
        if not isinstance(ctx, dict):
            continue
        raw = ctx.get("issue_slug") or ctx.get("期号") or ctx.get("issue") or ""
        s = normalize_issue_slug(str(raw or "").strip())
        if s:
            slugs.add(s)
    out: dict[str, str] = {}
    if not slugs or con is None:
        return out
    for s in list(slugs)[:40]:
        try:
            from .context import fetch_issue_row

            r = fetch_issue_row(con, s)
        except Exception:
            r = None
        if r is not None:
            try:
                st = r["status"] if "status" in r.keys() else None
            except Exception:
                st = None
            if st is None and isinstance(r, dict):
                st = r.get("status")
            if st is not None:
                out[s] = str(st or "")
    return out


def _hydrate_contexts(
    con, contexts: list[dict], *, include_source_record: bool = False
) -> list[dict]:
    """用 items 表补全正文/团队/角色/链接；沟通类条目挂源记录块（链接+可选抓取正文）。"""
    import json

    from ..issue_period import normalize_issue_slug

    status_map = _issue_status_map(con, contexts or [])
    out: list[dict] = []
    for ctx in contexts or []:
        if not isinstance(ctx, dict):
            continue
        row = dict(ctx)
        raw_slug = row.get("issue_slug") or row.get("期号") or row.get("issue") or ""
        nslug = normalize_issue_slug(str(raw_slug or "").strip())
        if nslug and nslug in status_map:
            row["issue_status"] = status_map[nslug]
            if status_map[nslug] != "published":
                # 短标签：未进已上线周报的过闸条目 → Mesh 数据源（勿写成「已上线周报」）
                row["语料状态"] = "Mesh数据源"
                row["corpus_bucket"] = "mesh_corpus"
            else:
                row["corpus_bucket"] = "published"
        elif not row.get("corpus_bucket"):
            # 无期次状态时：条目索引默认进 Mesh 数据源；周报五块 FTS 通常带 published 期
            src = str(row.get("来源层") or row.get("source") or "").strip()
            if src in ("条目索引", "item_facts", "item_entity_facts"):
                row["corpus_bucket"] = "mesh_corpus"
                row["语料状态"] = row.get("语料状态") or "Mesh数据源"
        iid = row.get("条目ID") or row.get("item_id")
        body = str(row.get("内容") or row.get("body") or "").strip()
        team = str(row.get("归属团队") or row.get("团队") or "").strip()
        title = str(row.get("标题") or row.get("title") or "").strip()
        urls = [
            u
            for u in _extract_urls(body, str(row.get("链接") or ""))
            if _url_looks_complete(u)
        ]
        ptr_url = _pointer_as_url(str(row.get("pointer") or row.get("指针") or ""))
        if ptr_url and ptr_url not in urls:
            urls.insert(0, ptr_url)
        need = (
            (not body)
            or (len(body) < 40)
            or (title and body == title)
            or (not team)
            or (not urls)
        )
        ptr_hint = str(row.get("pointer") or row.get("指针") or "")
        fetch_item = (
            need
            or include_source_record
            or _pointer_looks_like_talk_record(ptr_hint)
            or (not urls)
        )
        if fetch_item and iid is not None and str(iid).strip().isdigit() and con is not None:
            try:
                r = con.execute(
                    """
                    SELECT text, raw_snippet, owner_team, team, entities, roles, signals,
                           source_label, pointer, source_id
                    FROM items WHERE id=?
                    """,
                    (int(iid),),
                ).fetchone()
            except Exception:
                r = None
            if r:
                try:
                    rd = dict(r)
                except Exception:
                    rd = {}
                # FakeCon / 非 items 行：没有正文列就跳过补全
                if "text" in rd or "raw_snippet" in rd or "owner_team" in rd or "team" in rd:
                    text = (rd.get("text") or "").strip()
                    snip = (rd.get("raw_snippet") or "").strip()
                    # 取更长侧作正文；URL 从两侧并集抽取，避免 raw_snippet 截断丢链
                    rich = snip if len(snip) >= len(text) else text
                    if not rich:
                        rich = snip or text
                    ptr = str(rd.get("pointer") or ptr_hint or "")
                    # 沟通记录 pointer：始终挂源字段+链接；要原文 / 空话条目时展开抓取正文
                    if _pointer_looks_like_talk_record(ptr) or _body_needs_source_record(
                        rich or body
                    ):
                        bare = (rich or body or "").strip()
                        empty_talk = ("已挂原始记录" in bare) or (len(bare) < 50)
                        want_full = bool(include_source_record) or (
                            _body_needs_source_record(bare) and empty_talk
                        )
                        src_block = _fetch_source_record_block(
                            con,
                            rd.get("source_id"),
                            ptr,
                            max_chars=12000 if want_full else 4000,
                        )
                        if src_block:
                            for u in _extract_urls(src_block):
                                if _url_looks_complete(u) and u not in urls:
                                    urls.append(u)
                            attach = format_source_record_for_materials(
                                src_block, full=want_full
                            )
                            if attach and "【源沟通记录】" not in (rich or ""):
                                rich = (
                                    f"{rich}\n\n【源沟通记录】\n{attach}"
                                    if rich
                                    else f"【源沟通记录】\n{attach}"
                                )
                            elif (
                                attach
                                and want_full
                                and "抓取的文档内容" in src_block
                                and "抓取的文档内容" not in (rich or "")
                            ):
                                rich = f"{rich}\n\n【源沟通记录】\n{attach}"
                    body_cap = 12000 if include_source_record else 3500
                    if rich and (not body or len(rich) > len(body)):
                        # 内部系统：真实正文尽量完整进材料（仅防极端超长条）
                        row["内容"] = rich[:body_cap]
                        body = row["内容"]
                    urls = [
                        u
                        for u in _extract_urls(body, text, snip, *urls)
                        if _url_looks_complete(u)
                    ]
                    pu = _pointer_as_url(str(rd.get("pointer") or ""))
                    if pu and pu not in urls:
                        urls.insert(0, pu)
                    ot = (rd.get("owner_team") or rd.get("team") or "").strip()
                    if ot and not team:
                        row["归属团队"] = ot
                        team = ot
                    for key, col in (("实体", "entities"), ("角色", "roles"), ("信号", "signals")):
                        if row.get(key):
                            continue
                        raw = rd.get(col)
                        if not raw:
                            continue
                        try:
                            vals = json.loads(raw) if isinstance(raw, str) else raw
                        except Exception:
                            vals = None
                        if isinstance(vals, list) and vals:
                            row[key] = "、".join(str(x) for x in vals[:8] if str(x).strip())
                    if rd.get("source_label") and not row.get("来源提示"):
                        row["来源提示"] = str(rd.get("source_label") or "")[:120]
                    if ptr and not row.get("pointer"):
                        row["pointer"] = ptr
        # 无 item_id 时：按书名号标题回查 items，补完整外链（chunk 常砍断 URL）
        if (not urls) and title and con is not None:
            title_key = ""
            tm = re.search(r"《([^》]{8,120})》", title)
            if tm:
                title_key = tm.group(1).strip()
            if title_key:
                try:
                    hit = con.execute(
                        """
                        SELECT text, raw_snippet, pointer
                        FROM items
                        WHERE text LIKE ? OR raw_snippet LIKE ?
                        ORDER BY id DESC LIMIT 3
                        """,
                        (f"%《{title_key[:40]}》%", f"%《{title_key[:40]}》%"),
                    ).fetchall()
                except Exception:
                    hit = []
                for hr in hit or []:
                    try:
                        hd = dict(hr)
                    except Exception:
                        continue
                    for cand in _extract_urls(
                        str(hd.get("text") or ""), str(hd.get("raw_snippet") or "")
                    ):
                        if _url_looks_complete(cand) and cand not in urls:
                            urls.append(cand)
                    pu = _pointer_as_url(str(hd.get("pointer") or ""))
                    if pu and pu not in urls:
                        urls.insert(0, pu)
                    if urls:
                        break
        if urls:
            row["链接"] = urls[0]
            if len(urls) > 1:
                row["链接列表"] = urls[:4]
        out.append(row)
    return out


_META_ISSUE_KEYS = frozenset({"检索范围", "查询说明", "检索说明", "检索路径"})
_META_SECTION_KEYS = frozenset({"检索范围", "查询说明", "检索说明", "检索路径"})
# 查询说明正文里喂给 LLM 的指令腔，绝不能进用户可见答复
_LLM_INSTR_TAIL_RE = re.compile(
    r"(?:请只根据下列结果回答|若列表为空，明确说|不要编造未列出的主体).*$"
)


def _is_query_meta_ctx(ctx: dict) -> bool:
    issue = str(ctx.get("期号") or "").strip()
    sec = str(ctx.get("章节") or "").strip()
    title = str(ctx.get("标题") or "").strip()
    if issue in _META_ISSUE_KEYS or sec in _META_SECTION_KEYS:
        return True
    if "非全文模糊检索" in title or title.startswith("本答案由主体"):
        return True
    return False


def _humanize_query_preamble(body: str) -> str:
    """保留确定性口径（共 N 个 / 查询类型），剥掉「请只根据下列…」指令尾。"""
    t = (body or "").strip()
    if not t:
        return ""
    t = _LLM_INSTR_TAIL_RE.sub("", t).strip()
    t = re.sub(r"请直接回答\s*\d+[，,].*$", "", t).strip()
    t = re.sub(r"[。；;]\s*$", "。", t)
    return t


def _materials_from_contexts(
    contexts: list[dict],
    q: str,
    *,
    max_items: int = 100,
    admit_meta_out: dict | None = None,
    prefer_person: str = "",
    prefer_team: str = "",
    prefer_teams: list[str] | None = None,
) -> str:
    """给 mouth 的周报材料：期号 + 标题 + 团队 + 正文/角色/链接。

    先做质量+覆盖准入（materials_admission），再拼装；不强塞满 max_items。
    """
    from . import materials_admission as madmit

    admitted, ameta = madmit.admit_contexts(
        contexts,
        q,
        max_items=max_items,
        prefer_person=prefer_person,
        prefer_team=prefer_team,
        prefer_teams=prefer_teams,
    )
    if isinstance(admit_meta_out, dict):
        admit_meta_out.clear()
        admit_meta_out.update(ameta)

    lines_pub: list[str] = []
    lines_mesh: list[str] = []
    for ctx in admitted:
        if not isinstance(ctx, dict):
            continue
        if _is_query_meta_ctx(ctx):
            continue
        title = (ctx.get("标题") or ctx.get("title") or "").strip()
        body = (ctx.get("内容") or ctx.get("body") or "").strip()
        issue = (ctx.get("期号") or "").strip()
        team = (ctx.get("归属团队") or ctx.get("团队") or "").strip()
        roles = (ctx.get("角色") or "").strip()
        ents = (ctx.get("实体") or "").strip()
        urls = [
            u
            for u in _extract_urls(
                str(ctx.get("链接") or ""),
                " ".join(str(u) for u in (ctx.get("链接列表") or []) if u),
                body,
            )
            if _url_looks_complete(u)
        ]
        if not (title or body):
            continue
        # 正文若只是重复标题，尽量仍带出团队/角色
        body_use = body
        if title and body_use:
            # 去掉开头重复的「标题 · 团队」前缀噪音
            if body_use.startswith(title):
                rest = body_use[len(title) :].lstrip(" ·|-")
                if rest:
                    body_use = rest
        bits = []
        if issue:
            bits.append(f"[{issue}]")
        # 完整 URL 直接嵌进标题 Markdown，不再用「链接:」字段（避免成文禁字段时丢链）
        if title:
            bits.append(_linked_title(title, urls))
        elif urls:
            bits.append(f"[相关链接]({urls[0]})")
        if team:
            bits.append(f"团队:{team}")
        if roles:
            bits.append(f"角色/动作:{roles}")
        if ents and ents not in (title or ""):
            bits.append(f"实体:{ents}")
        for u in urls[1:3]:
            bits.append(f"[相关链接]({u})")
        if body_use and body_use not in (title or ""):
            bits.append(body_use[:2500])
        elif not body_use and not team and not roles and not urls:
            # 真的只有标题时也标明缺口，避免成文假装材料够用
            bits.append("（条目缺正文摘要）")
        line = "- " + " · ".join(bits)
        bucket = str(ctx.get("corpus_bucket") or "").strip()
        st = str(ctx.get("语料状态") or "").strip()
        iss = str(ctx.get("issue_status") or "").strip()
        is_mesh = (
            bucket == "mesh_corpus"
            or st == "Mesh数据源"
            or (iss and iss != "published")
        )
        if is_mesh:
            lines_mesh.append(line)
        else:
            lines_pub.append(line)
    if not lines_pub and not lines_mesh:
        return "没有找到与问题直接相关的记录。"
    # 成文材料：分桶「已上线周报」vs「Mesh数据源」；禁止内部检索黑话
    parts: list[str] = ["相关材料如下："]
    if lines_pub:
        parts.append("### 已上线周报")
        parts.extend(lines_pub)
    if lines_mesh:
        parts.append("### Mesh数据源")
        parts.extend(lines_mesh)
    return "\n".join(parts)


def _summary_from_contexts(
    contexts: list[dict],
    q: str,
    *,
    max_items: int = 100,
    prefer_person: str = "",
    prefer_team: str = "",
    prefer_teams: list[str] | None = None,
) -> str:
    """兼容旧调用：与 materials 同口径（含团队/正文）。"""
    return _materials_from_contexts(
        contexts,
        q,
        max_items=max_items,
        prefer_person=prefer_person,
        prefer_team=prefer_team,
        prefer_teams=prefer_teams,
    )


def _structured_summary(contexts: list[dict], q: str, *, max_items: int = 100) -> str:
    """结构化结果成文兜底：先给「查询说明」里的确定性口径（总数/条件），再列主体。

    此前统一走 _summary_from_contexts：它把「查询说明」整条跳过、且只取标题，
    于是「共 N 个」这类唯一确定的结论被丢掉，成文退回「材料不足」。
    结构化检索的总数来自 SQL，本身即结论，必须优先保留。
    """
    head = ""
    lines: list[str] = []
    for ctx in contexts or []:
        if not isinstance(ctx, dict):
            continue
        issue = str(ctx.get("期号") or "")
        title = str(ctx.get("标题") or "").strip()
        body = str(ctx.get("内容") or "").strip()
        team = str(ctx.get("归属团队") or ctx.get("团队") or "").strip()
        if _is_query_meta_ctx(ctx) or issue == "查询说明":
            cleaned = _humanize_query_preamble(body)
            if not head and cleaned:
                head = cleaned
            continue
        if not (title or body):
            continue
        label = title
        if team:
            label = f"{title}（{team}）" if title else team
        lines.append(f"- {label}：{body[:1200]}" if body else f"- {label}")
        if len(lines) >= max_items:
            break
    if not head and not lines:
        return "未在已上线周报中找到与问题直接相关的记录。"
    out = head
    if lines:
        out = (out + "\n\n" if out else "") + "\n".join(lines)
    return out.strip()


def _maybe_llm_answer(
    q: str, contexts: list[dict], *, temporal_block: str = ""
) -> str | None:
    if os.environ.get("MESH_AGENT_USE_LLM", "").strip() not in ("1", "true", "yes"):
        return None
    try:
        from .. import llm

        # Agent 成文：Top-N 由 llm.pack_answer_contexts / MESH_ANSWER_CTX_N 统一裁剪
        ctxs = [c for c in (contexts or []) if isinstance(c, dict)]
        ans = llm.answer_question(q, ctxs, temporal_block=temporal_block)
        if isinstance(ans, dict):
            return (ans.get("answer") or ans.get("text") or "").strip() or None
        return (str(ans) if ans else None) or None
    except Exception:
        return None


def ask_published(
    con,
    identity: IdentityResult,
    permission: PermissionDecision,
    context: AgentContext,
    args: dict[str, Any],
) -> ToolResult:
    """过闸条目检索（blocked=0）+ Temporal 成文约束；不要求 Publish。"""
    from . import temporal as temporal_mod
    from .temporal import TimeSemantics

    slug = (context.issue_ref.slug if context.issue_ref else "") or ""
    issue_status = ""
    db_slug = slug
    if context.issue_ref and context.issue_ref.mode != "none" and slug:
        from .context import fetch_issue_row

        row = fetch_issue_row(con, slug)
        if not row:
            return _deny_local("ask.published", "issue_not_found")
        try:
            db_slug = str(row["slug"] or slug)
        except (KeyError, TypeError):
            db_slug = slug
        try:
            issue_status = str(row["status"] or "")
        except (KeyError, TypeError):
            issue_status = ""
        try:
            issue_id = row["id"]
        except (KeyError, TypeError):
            issue_id = None
        # 钉定期次：须有过闸条目（或已上线叙事）；无材料则空答而非「必须 published」
        n_ok = 1
        if issue_id is not None:
            n_filtered = con.execute(
                "SELECT COUNT(*) c FROM items WHERE issue_id=? AND COALESCE(blocked,0)=0 "
                "AND merged_into IS NULL",
                (issue_id,),
            ).fetchone()
            try:
                n_ok = int((n_filtered["c"] if n_filtered is not None else 0) or 0)
            except (KeyError, TypeError, ValueError):
                n_ok = 1
        try:
            pub_json = row["published_json"] or ""
        except (KeyError, TypeError):
            pub_json = ""
        has_pub = bool(str(pub_json).strip()) and issue_status == "published"
        if n_ok == 0 and not has_pub:
            return ToolResult(
                ok=True,
                tool_id="ask.published",
                payload={
                    "answer": (
                        f"期次 {db_slug} 尚无过闸后的可引用条目"
                        "（可能未完成抽取，或均被敏感规则拦截）。"
                    ),
                    "mode": "none",
                    "n_hits": 0,
                    "issue": db_slug,
                    "issue_status": issue_status,
                    "corpus": "filtered_items",
                },
                evidence_refs=[],
                claim_bindings=[
                    ClaimBinding(
                        claim="无过闸条目",
                        evidence_refs=[],
                        status="unsupported",
                        reason="no_filtered_items",
                    )
                ],
            )
    elif not slug:
        # 无锚点时仍可跨期检索 item_facts；仅提示无 IssueRef
        issue_status = ""

    # Supervisor 写 query；旧路径写 q。二者都要认。
    raw = str(args.get("q") or args.get("query") or context.text or "").strip()
    user_q = raw
    if _CLUE_MARK in raw:
        user_q = raw.split(_CLUE_MARK, 1)[0].strip() or raw
    person_names = [
        str(n).strip()
        for n in (args.get("person_names") or [])
        if str(n or "").strip()
    ]
    q = user_q  # 时间语义 / claim / 成文都以用户原话为准
    # 主检索只用用户原话；人名走分批扩召回合并（禁止把整棵子树塞进一条 FTS）
    search_q = user_q

    explicit_team = str(
        args.get("team") or args.get("team_filter") or args.get("owner_team") or ""
    ).strip()
    apply_focus = bool(args.get("apply_team_focus")) or bool(args.get("my_team"))
    scope, sem_dict = scope_from_agent(
        identity,
        permission,
        context,
        con=con,
        query=q,
        team_filter=explicit_team,
        apply_team_focus=apply_focus,
    )
    sem = TimeSemantics(**{k: sem_dict[k] for k in TimeSemantics.__dataclass_fields__})

    early = temporal_mod.maybe_direct_answer(q, sem)
    if early:
        return ToolResult(
            ok=True,
            tool_id="ask.published",
            payload={
                "answer": early,
                "mode": "temporal_direct",
                "n_hits": 0,
                "issue": slug,
                "llm_used": False,
                "temporal": sem.to_dict(),
            },
            evidence_refs=[],
            claim_bindings=[
                ClaimBinding(
                    claim=early[:500],
                    evidence_refs=[],
                    status="grounded",
                    reason="temporal_hard_rule",
                )
            ],
        )

    prepared = ask_engine.prepare(con, q, scope, search_q=search_q)
    primary_ctxs = list(prepared.get("contexts") or [])
    expand_ctxs = _expand_person_contexts(con, scope, q, person_names)
    expand_teams = [
        str(t).strip()
        for t in (args.get("expand_teams") or args.get("prefer_teams") or [])
        if str(t or "").strip()
    ]
    prefer_team_one = str(args.get("prefer_team") or "").strip()
    if prefer_team_one and prefer_team_one not in expand_teams:
        expand_teams = [prefer_team_one] + expand_teams
    # 花名册队名 → 周报队名（社区内容→社群），扩召回与排序用同一套
    try:
        from .. import db as mesh_db

        normed: list[str] = []
        for t in expand_teams:
            if t and t not in normed:
                normed.append(t)
            nt = mesh_db.normalize_team(t)
            if nt and nt not in normed:
                normed.append(nt)
        expand_teams = normed
    except Exception:
        pass
    team_ctxs = _expand_team_contexts(con, scope, q, expand_teams)
    # 默认宽召回：个人/队/公司都并进候选池（可用 args.broaden_company=0 关闭公司保底）
    broaden = str(args.get("broaden_company", "1")).strip().lower() not in (
        "0",
        "false",
        "no",
        "off",
    )
    company_ctxs = _expand_company_contexts(con, scope, q) if broaden else []
    # 个人 → 团队 → 公司：宽合并；条数交给检索候选池 + 准入，这里只防极端爆炸
    contexts = _merge_contexts(
        primary_ctxs, expand_ctxs, team_ctxs, company_ctxs, limit=220
    )
    from . import claim_support as claim_support_mod

    contexts = claim_support_mod.enrich_contexts_for_denial_counter_evidence(
        con, scope, q, contexts
    )
    # 用 items 表补正文/团队/角色；沟通条目挂源记录；要原文时展开抓取正文
    include_src = _truthy_arg(
        args.get("need_source_record", args.get("include_source_record"))
    )
    contexts = _hydrate_contexts(
        con, contexts, include_source_record=include_src
    )
    evidence = _normalize_evidence_refs(_evidence_from_contexts(contexts, slug))
    n_hits = max(
        int(prepared.get("n_hits") or prepared.get("n_context") or 0),
        len([c for c in contexts if isinstance(c, dict) and str(c.get("章节") or "") not in ("检索范围", "查询说明", "检索说明")]),
    )

    support_assess = claim_support_mod.assess_claim_support(
        q, contexts=contexts, evidence_refs=evidence
    )
    abstain = claim_support_mod.abstain_answer_for_unsupported_claim(support_assess)
    if abstain:
        return ToolResult(
            ok=True,
            tool_id="ask.published",
            payload={
                "answer": abstain,
                "mode": "claim_support_abstain",
                "n_hits": n_hits,
                "issue": slug,
                "llm_used": False,
                "temporal": sem.to_dict(),
                "claim_support": support_assess,
            },
            evidence_refs=[],
            claim_bindings=[
                ClaimBinding(
                    claim=abstain[:500],
                    evidence_refs=[],
                    status="unsupported",
                    reason=support_assess.get("reason") or "claim_unsupported",
                )
            ],
        )

    llm_used = False
    tblock = temporal_mod.prompt_block(sem)
    answer = (prepared.get("direct_answer") or "").strip()
    prefer_person = str(args.get("prefer_person") or "").strip()
    prefer_team = str(args.get("prefer_team") or "").strip()
    prefer_teams = [
        str(t).strip()
        for t in (args.get("prefer_teams") or args.get("expand_teams") or [])
        if str(t or "").strip()
    ]
    # self/team：补提问者本人/主队；named 点名：用其队做排序线索
    rs = str(args.get("retrieve_scope") or "").strip().lower()
    if rs in ("self", "team"):
        if not prefer_person:
            prefer_person = str(getattr(identity, "display_hint", "") or "").strip()
        if not prefer_team:
            prefer_team = str(getattr(identity, "primary_team", "") or "").strip()
            if prefer_team and prefer_team not in prefer_teams:
                prefer_teams = [prefer_team] + prefer_teams
    if prefer_team and prefer_team not in prefer_teams:
        prefer_teams = [prefer_team] + prefer_teams
    if not answer and contexts:
        # 结构化结果的总数由 SQL 确定性算出，是唯一可靠结论：
        # 若交给 LLM 从标题里二次归纳，会把「共 N 个」丢掉甚至答「材料不足」。
        if (prepared.get("mode") or "") == "structured":
            answer = _structured_summary(contexts, q)
        else:
            llm_ans = _maybe_llm_answer(q, contexts, temporal_block=tblock)
            if llm_ans:
                answer = llm_ans
                llm_used = True
            else:
                answer = _summary_from_contexts(
                    contexts,
                    q,
                    prefer_person=prefer_person,
                    prefer_team=prefer_team,
                    prefer_teams=prefer_teams,
                )
    if not answer:
        answer = "未在过闸材料中找到与问题直接相关的记录。"

    answer = temporal_mod.apply_hard_rules(answer, sem)
    # mouth 成文用的完整材料（含团队/正文），与 answer 摘要分离；准入后写入
    admit_meta: dict = {}
    materials = (
        _materials_from_contexts(
            contexts,
            q,
            admit_meta_out=admit_meta,
            prefer_person=prefer_person,
            prefer_team=prefer_team,
            prefer_teams=prefer_teams,
        )
        if contexts
        else ""
    )

    if n_hits > 0 and evidence:
        status = "grounded"
    elif contexts:
        status = "weak"
    else:
        status = "unsupported"

    binding = ClaimBinding(
        claim=answer[:500],
        evidence_refs=evidence[:8],
        status=status,
        reason=f"ask_engine:{prepared.get('mode') or 'unknown'}{'+llm' if llm_used else ''}",
    )
    # 真未命中：标 empty，供 Supervisor need_replan / unused_sources 换源（CRM/飞书）
    # temporal_direct / abstain 是确定性结论，不算 empty。
    mode_out = prepared.get("mode") or "hybrid"
    is_empty_miss = (
        n_hits == 0
        and not (materials or "").strip()
        and mode_out not in ("temporal_direct", "claim_support_abstain", "stats", "cross")
    )
    if not issue_status and slug:
        try:
            _st = con.execute(
                "SELECT status FROM issues WHERE slug=?", (slug,)
            ).fetchone()
            issue_status = str((_st or {}).get("status") or "") if _st else ""
        except Exception:
            pass
    has_pub_sec = "### 已上线周报" in (materials or "")
    has_mesh_sec = "### Mesh数据源" in (materials or "")
    if has_mesh_sec and not has_pub_sec:
        source_tier = "mesh_corpus"
    elif has_pub_sec and not has_mesh_sec:
        source_tier = "published"
    elif has_mesh_sec and has_pub_sec:
        source_tier = "mesh_corpus"  # 混桶材料已自带两节标题；用 mesh 避免整包误标「仅周报」
    else:
        source_tier = "published"
    return ToolResult(
        ok=True,
        tool_id="ask.published",
        payload={
            "answer": answer,
            "materials": materials,
            "mode": mode_out,
            "n_hits": n_hits,
            "n_context": prepared.get("n_context"),
            "issue": slug,
            "issue_status": issue_status,
            "corpus": "filtered_items",
            "source_tier": source_tier,
            "search_q": prepared.get("search_q") or q,
            "latency_ms": prepared.get("latency_ms"),
            "team_scope": prepared.get("team_scope") or scope.team_filter,
            "llm_used": llm_used,
            "temporal": sem.to_dict(),
            "date_from": scope.date_from,
            "date_to": scope.date_to,
            "claim_support": support_assess,
            "empty": is_empty_miss,
            "materials_admission": admit_meta or {},
        },
        evidence_refs=evidence,
        claim_bindings=[binding] if status != "unsupported" else [
            ClaimBinding(
                claim=answer[:500],
                evidence_refs=[],
                status="unsupported",
                reason=binding.reason,
            )
        ],
    )


def _relation_evidence_refs(rel: dict, slug: str, idx: int) -> list[str]:
    from ..issue_period import normalize_issue_slug
    norm_slug = normalize_issue_slug(slug) or slug
    refs: list[str] = []
    for j, ev in enumerate(rel.get("evidence") or []):
        if isinstance(ev, dict):
            iid = ev.get("item_id") or ev.get("id")
            if iid is not None and str(iid).strip():
                refs.append(f"ev:item:{iid}")
                continue
            cid = ev.get("chunk_id")
            if cid:
                refs.append(f"ev:chunk:{cid}")
                continue
        refs.append(f"ev:rel:{norm_slug}:{idx}:{j}")
    if not refs:
        refs.append(f"ev:rel:{norm_slug}:{idx}")
    return refs


def _normalize_evidence_refs(refs: list[str]) -> list[str]:
    """对所有含 issue slug 的 evidence_ref 做防御性格式化。"""
    from ..issue_period import normalize_issue_ref
    out: list[str] = []
    for r in refs or []:
        nr = normalize_issue_ref(r)
        if nr and nr not in out:
            out.append(nr)
    return out


def ask_relations_summary(
    con,
    identity: IdentityResult,
    permission: PermissionDecision,
    context: AgentContext,
    args: dict[str, Any],
) -> ToolResult:
    """真实 Published 关系摘要（reader_visible 口径）。"""
    slug = (context.issue_ref.slug if context.issue_ref else "") or ""
    if not slug or (context.issue_ref and context.issue_ref.mode == "none"):
        return ToolResult(
            ok=True,
            tool_id="ask.relations_summary",
            payload={"answer": "没有可引用的已上线期次，无法汇总关系。", "relations": []},
            evidence_refs=[],
            claim_bindings=[
                ClaimBinding(
                    claim="无 IssueRef",
                    evidence_refs=[],
                    status="unsupported",
                    reason="no_issue_ref",
                )
            ],
        )

    row = con.execute(
        "SELECT status, published_json FROM issues WHERE slug=?", (slug,)
    ).fetchone()
    if not row or row["status"] != "published" or not (row["published_json"] or "").strip():
        return _deny_local("ask.relations_summary", "issue_not_published")

    try:
        data = json.loads(row["published_json"] or "{}")
    except Exception:
        data = {}

    raw = list(data.get("relations") or [])
    # 与 Publish 读者口径一致
    reader, _backlog = relation_display.split_relations_for_publish(raw)
    # 若旧数据无完整卡，仍允许有 title 的 published 关系进入摘要（弱）
    if not reader:
        reader = [
            r for r in raw
            if isinstance(r, dict)
            and (r.get("title") or r.get("body") or r.get("label"))
            and (r.get("decision_tier") or "").lower() != "skip"
        ]

    team_focus = (permission.query_scope or {}).get("team_focus") or ""
    if team_focus:
        filtered = []
        for r in reader:
            teams = r.get("teams") or []
            badges = r.get("team_badges") or []
            blob = " ".join(str(x) for x in list(teams) + list(badges))
            if team_focus in blob or team_focus in (r.get("body") or "") or team_focus in (r.get("title") or ""):
                filtered.append(r)
        # 聚焦过滤为空时仍返回全集摘要说明（不二次 Tool）
        if filtered:
            reader = filtered

    evidence: list[str] = []
    cards: list[dict] = []
    for i, rel in enumerate(reader[:20]):
        refs = _relation_evidence_refs(rel, slug, i)
        evidence.extend(refs)
        cards.append(
            {
                "title": (rel.get("title") or "").strip(),
                "label": (rel.get("label") or "").strip(),
                "body": (rel.get("body") or "").strip()[:240],
                "decision_tier": rel.get("decision_tier") or "",
                "evidence_refs": refs,
            }
        )

    # 去重 evidence
    seen: set[str] = set()
    ev_out: list[str] = []
    for r in evidence:
        if r not in seen:
            seen.add(r)
            ev_out.append(r)

    if cards:
        lines = []
        for c in cards[:8]:
            label = c["label"] or c["decision_tier"] or "关系"
            title = c["title"] or c["body"][:40] or "(无标题)"
            lines.append(f"- [{label}] {title}")
        answer = f"期次 {slug} 已上线关系（{len(cards)}）：\n" + "\n".join(lines)
        if any((r.get("evidence") or []) for r in reader[:20]):
            status = "grounded"
        else:
            status = "weak"
    else:
        answer = f"期次 {slug} 的已上线周报中暂无读者可见关系卡。"
        status = "unsupported"

    binding = ClaimBinding(
        claim=answer[:500],
        evidence_refs=_normalize_evidence_refs(ev_out[:8]),
        status=status,
        reason="published_relations_reader_visible",
    )
    return ToolResult(
        ok=True,
        tool_id="ask.relations_summary",
        payload={
            "answer": answer,
            "relations": cards,
            "count": len(cards),
            "issue": slug,
            "team_focus": team_focus or None,
            "claim_support": {
                "support": "supported" if status == "grounded" else "insufficient",
                "reason": binding.reason,
            },
        },
        evidence_refs=_normalize_evidence_refs(evidence),
        claim_bindings=[binding],
    )
