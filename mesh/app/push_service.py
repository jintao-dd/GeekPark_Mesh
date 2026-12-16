"""Owner 飞书主动推送：测试硬闸 + 正式受众闸 + 生效预设问答。"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from datetime import datetime
from typing import Any, Callable

from . import presets
from .agent import feishu_api
from .agent import feishu_cards

SendFn = Callable[..., dict[str, Any]]

# confirm_token：进程内短时签发（TTL）；同请求内 preview→send 即可
_TOKEN_LOCK = threading.Lock()
_CONFIRM_TOKENS: dict[str, dict[str, Any]] = {}
_TOKEN_TTL_S = 600  # 10 分钟

_COOLDOWN_LOCK = threading.Lock()
_LAST_COMPANY_FORMAL_AT = 0.0
_COMPANY_COOLDOWN_S = 600  # 全员正式推冷却 10 分钟
# 同受众指纹正式推冷却（防短时重复发）；可用 MESH_PUSH_AUDIENCE_COOLDOWN_S 覆盖
_AUDIENCE_COOLDOWN_S_DEFAULT = 1800  # 30 分钟
_LAST_AUDIENCE_FORMAL: dict[str, float] = {}
# 同用户同预设近期已成功推过则跳过（跨进程靠 DB）；可用 MESH_PUSH_USER_DEDUP_S 覆盖
_USER_DEDUP_S_DEFAULT = 1800

# 用户可见卡片：小纸条简报模板
PUSH_CARD_TITLE = "Mesh 小纸条"
PUSH_CARD_TITLE_SV = "硅谷小纸条"
PUSH_BRIEF_TAIL = "塞你张小纸条——"
PUSH_INTRO_LINE = "最近有这么几件事，八成跟你脱不开干系，展开看看："
# 飞书 lark_md 会把「整行 --- / －－－」吃成短虚线 HR。
# 用零宽空格打断，视觉仍是连续 ----------------，不会变虚线。
PUSH_SEP = "\u200b".join(["-"] * 25)
PUSH_CTA_HEAD = (
    "近期别的团队还有哪些大小事正在发生？\n"
    "极客公园 What's New 一键直达↓"
)
PUSH_DISCLAIMER = (
    # 飞书 lark_md 把 ASCII *...* 吃成斜体并隐掉星号；全角＊可原样显示
    "＊( 嘘：AI 小纸条字迹潦草、偶尔串行，若有对不上的，记得自己复核一下 )＊"
)


def push_footer_lines() -> list[str]:
    """小纸条落款前两行：原免责 + 信息库更新日期。"""
    from .agent.feishu_reply import corpus_as_of_label

    as_of = corpus_as_of_label()
    update = f"信息库每周更新，最新更新至{as_of}。" if as_of else "信息库每周更新。"
    return [PUSH_DISCLAIMER, update]
# 落款：Markdown 链在飞书 lark_md 里通常带下划线；首页固定生产域名
PUSH_HOME_URL = "https://mesh.geekpark.ai"
PUSH_SIGN = f"by [GeekPark Mesh]({PUSH_HOME_URL})"
PUSH_ISSUE_LIMIT_DEFAULT = 2
_RE_TRAILING_EMDASH = re.compile(r"(?:\n\s*)?[—－-]{2,}\s*$")
# 成文常用 Markdown 列表符 → 小纸条统一 ▶︎（含嵌套缩进）
_RE_MD_LIST_BULLET = re.compile(r"^(\s*)[-*•]\s+", re.M)
PUSH_LIST_MARK = "▶︎ "

# 内置常用称呼映射；roster 里的 aliases 是反向的 alias→canonical，
# 这里取 canonical→友好称呼（取 aliases 第一个）。
_SEED_NICKNAME_MAP: dict[str, str] = {
    "杜锦涛": "锦涛",
    "张鹏": "老板",
    "张山山": "山总",
    "吴江": "江叔",
    "彭康林": "49",
    "郭冀昂": "郭老师",
}


def _load_nickname_map() -> dict[str, str]:
    # seed 兜底；roster aliases[0] 覆盖 seed（花名册为准，避免再出现「已去小郭但推送仍叫小郭」）
    m: dict[str, str] = dict(_SEED_NICKNAME_MAP)
    try:
        from .agent.person_resolve import load_roster

        for row in load_roster(force=False).get("people") or []:
            name = str(row.get("name") or "").strip()
            aliases = [str(a).strip() for a in (row.get("aliases") or []) if str(a).strip()]
            if name and aliases:
                m[name] = aliases[0]
    except Exception:
        pass
    return m


def friendly_name(display: str | None) -> str:
    """用 roster aliases 把全名转成昵称；没有则用原 display 的前名。"""
    if not display:
        return "同事"
    display = str(display).strip()
    # display 通常是姓名（不含工号/open_id），直接查映射
    nick = _load_nickname_map().get(display)
    if nick:
        return nick
    # 若是中文全名且无映射，取最后两字（避免直呼全名太正式）
    if re.fullmatch(r"[\u4e00-\u9fa5]{2,5}", display) and len(display) >= 3:
        return display[1:]
    return display


def formal_enabled() -> bool:
    return (os.environ.get("MESH_PUSH_FORMAL_ENABLED") or "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def brief_intro(display: str) -> str:
    """推送开头：Hi + 昵称 + 塞你张小纸条——"""
    name = friendly_name(display or "")
    return f"Hi，{name}，{PUSH_BRIEF_TAIL}"


def _push_issue_limit() -> int:
    raw = (os.environ.get("MESH_PUSH_ISSUE_LIMIT") or "").strip()
    try:
        n = int(raw) if raw else PUSH_ISSUE_LIMIT_DEFAULT
    except ValueError:
        n = PUSH_ISSUE_LIMIT_DEFAULT
    return max(1, n)


def _public_base_url() -> str:
    return (os.environ.get("MESH_BASE_URL") or "").rstrip("/")


def whats_new_link_lines(con, *, limit: int | None = None) -> list[str]:
    """最新 N 期 What's New 链接行：🔗 url（发布日期）。"""
    from .issue_period import issue_display_date, list_latest_published

    n = _push_issue_limit() if limit is None else max(1, int(limit))
    issues = list_latest_published(con, limit=n) if con is not None else []
    base = _public_base_url()
    lines: list[str] = []
    for iss in issues:
        slug = str(iss.get("slug") or "").strip()
        if not slug:
            continue
        label = issue_display_date(iss) or slug
        url = f"{base}/{slug}" if base else f"/{slug}"
        # 与约定模板一致：🔗 链接（发布日期）
        lines.append(f"🔗 {url}（{label}）")
    return lines


def restyle_push_bullets(text: str) -> str:
    """把 Markdown 列表前缀 -/* /• 统一成 ▶︎，分隔线里的连字符不动。"""
    return _RE_MD_LIST_BULLET.sub(rf"\1{PUSH_LIST_MARK}", text or "")


def wrap_push_body(display: str, body: str, *, con=None) -> str:
    """小纸条成文：招呼 + 导语 + 分隔×3 + 正文 + What's New 链 + 免责 + 署名。

    产品契约：无材料时正文可以空/诚实说没有（与 Ask 同线）；禁止没据瞎编。
    空答照常包装发出，不做「空纸条拒发」。
    """
    text = (body or "").strip()
    # 已是完整模板则不重复包
    if PUSH_SIGN in text and "塞你张小纸条" in text:
        return text
    # 兼容旧落款（无链接）的已包装正文
    if "by GeekPark Mesh" in text and "塞你张小纸条" in text and PUSH_HOME_URL not in text:
        return text
    intro = brief_intro(display)
    nick = friendly_name(display)
    # 正文若自带 Hi 行，剥掉以免双开头
    if text.startswith(intro):
        text = text[len(intro) :].lstrip("\n")
    elif text.startswith(f"Hi，{nick}"):
        text = re.sub(r"^Hi，[^\n]+\n*", "", text, count=1).strip()
    # mouth 常在文末甩「——」，避免和分隔线叠在一起
    text = _RE_TRAILING_EMDASH.sub("", text).rstrip()
    # 空正文允许：给一句诚实占位，不编造业务事实
    core = restyle_push_bullets(
        text or "（这期暂无和你强相关的条目，去 What's New 翻翻别处的进展吧）"
    )
    parts = [
        intro,
        PUSH_INTRO_LINE,
        "",
        PUSH_SEP,
        "",
        core,
        "",
        PUSH_SEP,
        "",
        PUSH_CTA_HEAD,
        "",
    ]
    links = whats_new_link_lines(con) if con is not None else []
    if links:
        parts.extend(links)
        parts.append("")
    else:
        parts.append("（暂无已上线周报链接）")
        parts.append("")
    parts.extend(
        [
            PUSH_SEP,
            "",
            *push_footer_lines(),
            "",
            PUSH_SIGN,
        ]
    )
    return "\n".join(parts)


def schedule_generate_enabled() -> bool:
    """定时路径是否允许跑 LLM 成文。

    默认关：避免启动维护里静默烧 token、写 log 却不发飞书。
    显式 MESH_PUSH_SCHEDULE_GENERATE=1 才开（仍不发飞书，除非另接出站）。
    """
    return (os.environ.get("MESH_PUSH_SCHEDULE_GENERATE") or "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def _truthy(v: Any) -> bool:
    return str(v or "").strip().lower() in ("1", "true", "yes", "on")


def _strip_source_lines(text: str) -> str:
    """去掉回答正文末尾的「来源：」/说明行，以及飞书固定免责脚注。"""
    if not text:
        return text
    lines = text.split("\n")
    while lines and not lines[-1].strip():
        lines.pop()
    while lines:
        last = lines[-1].strip()
        if (
            last.startswith("来源：")
            or last.startswith("说明：")
            or last.startswith("涉及周报期次：")
            or last.startswith("公司脱敏数据")
            or last.startswith("信息库每周更新")
            or last == "——"
        ):
            lines.pop()
        else:
            break
    return "\n".join(lines).rstrip()


# 旧降级占位文案保留常量（兼容测试/日志引用）；正式推不再用它发出。
PUSH_DEGRADED_SECTION = "（这期暂无和你强相关的条目，去 What's New 翻翻别处的进展吧）"
# 队级缓存：同题用尽重试仍不过关 → 标记失败，同批其余人不再烧 token
_QUALITY_FAIL_CACHE_PREFIX = "\0QUALITY_FAIL:"
# 诚实空答：有材料时不得假空由 mouth 管；这里允许「真的没有」过闸。
# 注意：不含「给不出确认名单」等元借口壳——那种要走 meta_excuse 拦下重试。
_RE_HONEST_EMPTY = re.compile(
    r"(材料里没有|没有可用记录|查不到|无法列出|暂无(?:和你)?强相关|"
    r"没有对应记录|本期没有|这期没有|未找到相关|"
    r"这轮材料不够，没法直接回答)",
)
_RE_GEN_FAIL = re.compile(r"^生成失败")
# 硬筛选元借口壳：几乎只在抱怨字段/条件，没有实质要点
_RE_META_EXCUSE = re.compile(
    r"给不出确认名单|先给不出|凑不齐能逐条成立|卡点在人脉库|"
    r"三个硬条件|材料里\*\*凑不齐|不像能直接出一份合规清单",
)
# 不过关则重生成：默认最多再试 5 次（共 6 轮）；MESH_PUSH_ANSWER_RETRIES 可覆盖 0–10
_PUSH_ANSWER_RETRIES_DEFAULT = 5


def _push_answer_retries() -> int:
    raw = (os.environ.get("MESH_PUSH_ANSWER_RETRIES") or "").strip()
    if not raw:
        return _PUSH_ANSWER_RETRIES_DEFAULT
    try:
        return max(0, min(10, int(raw)))
    except ValueError:
        return _PUSH_ANSWER_RETRIES_DEFAULT

def _audience_cooldown_s() -> int:
    raw = (os.environ.get("MESH_PUSH_AUDIENCE_COOLDOWN_S") or "").strip()
    if not raw:
        return _AUDIENCE_COOLDOWN_S_DEFAULT
    try:
        return max(0, int(raw))
    except ValueError:
        return _AUDIENCE_COOLDOWN_S_DEFAULT


def _user_dedup_s() -> int:
    raw = (os.environ.get("MESH_PUSH_USER_DEDUP_S") or "").strip()
    if not raw:
        return _USER_DEDUP_S_DEFAULT
    try:
        return max(0, int(raw))
    except ValueError:
        return _USER_DEDUP_S_DEFAULT


def _clean_push_section(ans: str) -> str:
    """剥来源脚注 / 死链 / 内部脚手架；空串标成（空）便于门槛识别。"""
    ans_text = (ans or "").strip() or "（空）"
    ans_text = _strip_source_lines(ans_text)
    try:
        from .agent.supervisor.mouth import strip_broken_links, strip_internal_leak

        ans_text = strip_broken_links(strip_internal_leak(ans_text))
    except Exception:
        pass
    return (ans_text or "").strip() or "（空）"


def _looks_like_meta_excuse_shell(text: str) -> bool:
    """硬筛选题答成「给不出名单」壳且几乎无实质要点 → 不合格。"""
    t = (text or "").strip()
    if not t or not _RE_META_EXCUSE.search(t):
        return False
    bullets = [
        ln.strip()
        for ln in t.splitlines()
        if ln.strip().startswith(("-", "•", "▶")) or ln.strip().startswith("▶︎")
    ]
    # 有足够列表要点且篇幅够 → 视为「有结论+沾边事实」，放过
    if len(bullets) >= 3 and len(t) >= 700:
        return False
    return True


def push_section_quality(text: str) -> tuple[bool, str]:
    """小纸条单段成文门槛。返回 (ok, reason)。

    过闸：正常要点、诚实空答。
    不过：生成失败、裸空、材料倒灌/脚手架残留、元借口壳、过短垃圾。
    """
    t = (text or "").strip()
    if not t or t == "（空）":
        return False, "empty"
    if _RE_GEN_FAIL.search(t):
        return False, "gen_fail"
    try:
        from .agent.supervisor.mouth import _looks_like_materials_dump

        if _looks_like_materials_dump(t):
            return False, "materials_dump"
    except Exception:
        pass
    if _looks_like_meta_excuse_shell(t):
        return False, "meta_excuse"
    if _RE_HONEST_EMPTY.search(t):
        return True, "honest_empty"
    # 仅拦明显废话占位；正常短答（如「答给甲」测试/一句结论）放行
    if t in {"无", "没有", "暂无", "好的", "嗯", "ok", "OK", "N/A"}:
        return False, "too_thin"
    return True, "ok"


def _cache_key_for_preset(preset: dict, user: dict) -> tuple[str, str]:
    q = presets.render_question(preset, user)
    team = (user.get("team") or user.get("t") or "").strip()
    return (q.strip(), team)


def _answer_preset_gated(
    con,
    preset: dict,
    user: dict,
    *,
    answer_cache: dict | None = None,
) -> tuple[str, bool, str]:
    """同题成文 + 门槛：不过关就重生成，直到过关或用尽上限。

    返回 (section_text, quality_failed, reason)。
    - quality_failed=False：section 已过关，可推送。
    - quality_failed=True：用尽重试仍不过 → 空正文，**不得推送**。
    合格稿与失败标记都会写 answer_cache，同队同题只定一次。
    """
    key = _cache_key_for_preset(preset, user)
    if answer_cache is not None and key in answer_cache:
        cached = answer_cache[key]
        if isinstance(cached, str) and cached.startswith(_QUALITY_FAIL_CACHE_PREFIX):
            reason = cached[len(_QUALITY_FAIL_CACHE_PREFIX) :] or "quality_fail"
            return "", True, reason
        if isinstance(cached, str):
            ok, reason = push_section_quality(cached)
            if ok:
                return cached, False, reason
            # 缓存里是烂稿 → 清掉再生成
            answer_cache.pop(key, None)

    retries = _push_answer_retries()
    last_reason = "unknown"
    q = ""
    for attempt in range(retries + 1):
        force = attempt > 0
        if force and answer_cache is not None:
            answer_cache.pop(key, None)
        try:
            q, ans = presets.answer_preset(
                con,
                preset,
                user,
                date_all=True,
                answer_cache=answer_cache,
                force_refresh=force,
            )
        except Exception as e:
            last_reason = f"gen_fail:{e}"
            ans = f"生成失败（{e}）"
            # 异常结果不要污染队级缓存
            if answer_cache is not None:
                answer_cache.pop(key, None)
        ans_text = _clean_push_section(ans)
        ok, reason = push_section_quality(ans_text)
        if ok:
            if answer_cache is not None:
                cache_key = key if key[0] else (q.strip(), key[1])
                answer_cache[cache_key] = ans_text
            return ans_text, False, reason
        last_reason = reason
        # 不合格稿从缓存踢掉，继续重生成
        if answer_cache is not None:
            answer_cache.pop(key, None)

    # 用尽仍不过关：记失败标记，禁止推送占位稿
    if answer_cache is not None:
        cache_key = key if key[0] else ((q or "").strip(), key[1])
        answer_cache[cache_key] = _QUALITY_FAIL_CACHE_PREFIX + str(last_reason)
    return "", True, last_reason


def _build_body_from_presets(
    con, user: dict, effective: list[dict], *, answer_cache: dict | None = None
) -> tuple[str, list[int], str, dict[str, Any]]:
    """跑生效预设，拼卡片正文。返回 (markdown, preset_ids, error, meta)。

    任一段门槛用尽仍不过关 → error 非空，正文为空（不发低质/占位稿）。
    meta.quality_fail_reasons：失败原因（可写 push log）。
    meta.degraded_reasons：兼容旧字段，等同 quality_fail_reasons。
    """
    meta: dict[str, Any] = {"degraded_reasons": [], "quality_fail_reasons": []}
    if not effective:
        return "", [], "该用户无生效预设（个人/部门/公司默认皆空）", meta
    parts: list[str] = []
    ids: list[int] = []
    for pd in effective:
        pid = int(pd.get("id") or 0)
        ids.append(pid)
        section, quality_failed, reason = _answer_preset_gated(
            con, pd, user, answer_cache=answer_cache
        )
        if quality_failed:
            tag = f"preset:{pid}:{reason}"
            meta["quality_fail_reasons"].append(tag)
            meta["degraded_reasons"].append(tag)
            return (
                "",
                ids,
                f"quality_gate_failed:{reason}（已重试仍不过关，未推送）",
                meta,
            )
        parts.append(section)
    body = "\n\n---\n\n".join(parts)
    from .agent import feishu_cards as _fcards

    _push_cap = int(getattr(_fcards, "CARD_BODY_MAX_PUSH", 24000) or 24000)
    if len(body) > _push_cap:
        from .agent.supervisor.mouth import clip_text_safe

        body = clip_text_safe(body, _push_cap)
    return body, ids, "", meta


def _normalize_audience(audience: dict | None) -> dict[str, Any]:
    a = dict(audience or {})
    kind = str(a.get("kind") or "").strip().lower()
    if kind not in ("team", "company", "users"):
        raise ValueError("audience.kind 需为 team / company / users")
    teams: list[str] = []
    raw_teams = a.get("teams")
    if isinstance(raw_teams, list):
        for x in raw_teams:
            t = str(x or "").strip()
            if t and t not in teams:
                teams.append(t)
    single = str(a.get("team") or "").strip()
    if single and single not in teams:
        teams.insert(0, single)
    raw_ids = a.get("user_ids") or []
    if not isinstance(raw_ids, list):
        raise ValueError("audience.user_ids 须为数组")
    user_ids: list[int] = []
    for x in raw_ids:
        try:
            user_ids.append(int(x))
        except (TypeError, ValueError):
            continue
    user_ids = sorted(set(user_ids))
    if kind == "team" and not teams:
        raise ValueError("audience.kind=team 时需要 team / teams（可多选）")
    if kind == "users" and not user_ids:
        raise ValueError("audience.kind=users 时需要 user_ids")
    return {
        "kind": kind,
        "team": teams[0] if len(teams) == 1 else "",
        "teams": teams,
        "user_ids": user_ids,
    }


def _audience_fingerprint(norm: dict[str, Any]) -> str:
    payload = json.dumps(norm, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def _mesh_users_by_open_id(con) -> dict[str, dict[str, Any]]:
    rows = con.execute(
        """SELECT id, username, display, team, role, feishu_open_id FROM users
           WHERE feishu_open_id IS NOT NULL AND feishu_open_id != ''"""
    ).fetchall()
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        d = dict(r)
        oid = str(d.get("feishu_open_id") or "").strip()
        if oid:
            out[oid] = d
    return out


def _mesh_team_for_directory_person(
    person: dict[str, Any],
    *,
    parent_lookup: dict[str, str],
) -> str:
    try:
        from .agent.dept_team_map import map_department_ids

        ids = [str(x).strip() for x in (person.get("department_ids") or []) if str(x).strip()]
        teams = map_department_ids(ids, parent_lookup=parent_lookup)
        return (teams[0] if teams else "").strip()
    except Exception:
        return ""


def _resolve_company_from_directory(con) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """全员 = 飞书通讯录（应用可见范围），Mesh users 仅用于绑定预设/日志。"""
    from .agent.feishu_hands import org_directory as od

    try:
        departments, people = od.load_directory(force=False)
    except Exception as e:
        raise ValueError(f"飞书通讯录不可用：{e}") from e
    if not people:
        raise ValueError("飞书通讯录为空（检查应用通讯录权限范围）")

    parent_lookup = {
        str(d.get("open_department_id") or "").strip(): str(
            d.get("parent_department_id") or ""
        ).strip()
        for d in departments or []
        if str(d.get("open_department_id") or "").strip()
    }
    by_oid = _mesh_users_by_open_id(con)
    users: list[dict[str, Any]] = []
    n_matched = 0
    n_team_overlay = 0
    for p in people:
        if not isinstance(p, dict):
            continue
        oid = str(p.get("open_id") or "").strip()
        if not oid:
            continue
        name = str(p.get("name") or "").strip()
        dir_team = _mesh_team_for_directory_person(p, parent_lookup=parent_lookup)
        mesh = by_oid.get(oid)
        if mesh:
            n_matched += 1
            u = dict(mesh)
            if name and not (u.get("display") or "").strip():
                u["display"] = name
            # Mesh 行缺 team 时用通讯录部门映射补上（与全员 69 人同一套规则）
            if not (u.get("team") or "").strip() and dir_team:
                u["team"] = dir_team
                n_team_overlay += 1
            u["audience_source"] = "feishu_directory+mesh"
            users.append(u)
            continue
        users.append(
            {
                "id": None,
                "username": "",
                "display": name or oid,
                "team": dir_team,
                "role": "viewer",
                "feishu_open_id": oid,
                "audience_source": "feishu_directory",
            }
        )
    users.sort(key=lambda u: str(u.get("display") or u.get("feishu_open_id") or ""))
    meta = {
        "audience_source": "feishu_directory",
        "n_directory": len(users),
        "n_matched_mesh": n_matched,
        "n_directory_only": len(users) - n_matched,
        "n_team_overlay": n_team_overlay,
    }
    return users, meta


def resolve_audience_users(
    con, audience: dict | None
) -> tuple[list[dict], dict[str, Any], dict[str, Any]]:
    """解析正式推送受众。返回 (users, normalized_audience, meta)。"""
    norm = _normalize_audience(audience)
    kind = norm["kind"]
    meta: dict[str, Any] = {"audience_source": "mesh_users"}
    if kind == "team":
        teams = list(norm.get("teams") or [])
        if not teams and norm.get("team"):
            teams = [str(norm["team"])]
        if not teams:
            return [], norm, meta
        placeholders = ",".join("?" for _ in teams)
        rows = con.execute(
            f"""SELECT id, username, display, team, role, feishu_open_id FROM users
                WHERE team IN ({placeholders})
                  AND role IN ('viewer','editor','admin','owner')
                ORDER BY team, id""",
            tuple(teams),
        ).fetchall()
        return [dict(r) for r in rows], norm, meta
    if kind == "company":
        users, cmeta = _resolve_company_from_directory(con)
        meta.update(cmeta)
        return users, norm, meta
    ids = norm["user_ids"]
    placeholders = ",".join("?" for _ in ids)
    rows = con.execute(
        f"""SELECT id, username, display, team, role, feishu_open_id FROM users
            WHERE id IN ({placeholders})
            ORDER BY id""",
        tuple(ids),
    ).fetchall()
    return [dict(r) for r in rows], norm, meta


def _recipient_snapshot(users: list[dict]) -> list[dict[str, Any]]:
    """预览时冻结收件人，正式发送不再重拉通讯录。"""
    out: list[dict[str, Any]] = []
    for u in users:
        out.append(
            {
                "id": u.get("id"),
                "username": u.get("username") or "",
                "display": u.get("display") or u.get("username") or "",
                "team": u.get("team") or "",
                "role": u.get("role") or "viewer",
                "feishu_open_id": (u.get("feishu_open_id") or "").strip(),
                "audience_source": u.get("audience_source") or "",
            }
        )
    return out


def _purge_expired_tokens(now: float | None = None) -> None:
    t = time.time() if now is None else now
    dead = [k for k, v in _CONFIRM_TOKENS.items() if float(v.get("exp") or 0) < t]
    for k in dead:
        _CONFIRM_TOKENS.pop(k, None)


def issue_confirm_token(
    *,
    audience: dict[str, Any],
    content_kind: str,
    fingerprint: str,
    n_users: int,
    recipients: list[dict[str, Any]] | None = None,
    preset_ids: list[int] | None = None,
) -> str:
    token = secrets.token_urlsafe(24)
    with _TOKEN_LOCK:
        _purge_expired_tokens()
        _CONFIRM_TOKENS[token] = {
            "exp": time.time() + _TOKEN_TTL_S,
            "fingerprint": fingerprint,
            "audience": audience,
            "content_kind": (content_kind or "effective_presets").strip(),
            "n_users": int(n_users),
            "recipients": list(recipients or []),
            "preset_ids": list(presets._normalize_preset_ids(preset_ids)),
        }
    return token


def consume_confirm_token(
    token: str,
    *,
    audience: dict[str, Any],
    content_kind: str,
    preset_ids: list[int] | None = None,
) -> tuple[bool, str, list[dict[str, Any]], list[int]]:
    tok = (token or "").strip()
    if not tok:
        return False, "缺少 confirm_token（请先预览受众）", [], []
    fp = _audience_fingerprint(audience)
    ck = (content_kind or "effective_presets").strip()
    want_pids = presets._normalize_preset_ids(preset_ids)
    with _TOKEN_LOCK:
        _purge_expired_tokens()
        row = _CONFIRM_TOKENS.get(tok)
        if not row:
            return False, "confirm_token 无效或已过期，请重新预览", [], []
        if float(row.get("exp") or 0) < time.time():
            _CONFIRM_TOKENS.pop(tok, None)
            return False, "confirm_token 已过期，请重新预览", [], []
        if not hmac.compare_digest(str(row.get("fingerprint") or ""), fp):
            return False, "受众与预览不一致，请重新预览", [], []
        if str(row.get("content_kind") or "") != ck:
            return False, "内容类型与预览不一致，请重新预览", [], []
        tok_pids = presets._normalize_preset_ids(row.get("preset_ids"))
        if tok_pids != want_pids:
            return False, "选用预设与预览不一致，请重新预览", [], []
        recipients = list(row.get("recipients") or [])
        _CONFIRM_TOKENS.pop(tok, None)
    return True, "", recipients, tok_pids


def preview_formal_push(
    con,
    *,
    audience: dict | None,
    content_kind: str = "effective_presets",
    preset_ids: list[int] | None = None,
) -> dict[str, Any]:
    """算受众 + 签发 confirm_token。不发飞书、不跑 LLM。"""
    if not formal_enabled():
        return {"ok": False, "error": "正式推送未开闸（MESH_PUSH_FORMAL_ENABLED）"}
    try:
        users, norm, meta = resolve_audience_users(con, audience)
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    with_oid = [u for u in users if (u.get("feishu_open_id") or "").strip()]
    without = [u for u in users if not (u.get("feishu_open_id") or "").strip()]
    fp = _audience_fingerprint(norm)
    ck = (content_kind or "effective_presets").strip()
    pids = presets._normalize_preset_ids(preset_ids)
    snap = _recipient_snapshot(users)
    token = issue_confirm_token(
        audience=norm,
        content_kind=ck,
        fingerprint=fp,
        n_users=len(users),
        recipients=snap,
        preset_ids=pids,
    )
    preview = []
    for u in users[:20]:
        oid = (u.get("feishu_open_id") or "").strip()
        preview.append(
            {
                "id": u.get("id"),
                "display": u.get("display") or u.get("username") or "",
                "team": u.get("team") or "",
                "feishu_open_id": (oid[:8] + "…") if oid else "",
                "has_open_id": bool(oid),
                "audience_source": u.get("audience_source") or meta.get("audience_source") or "",
            }
        )
    return {
        "ok": True,
        "confirm_token": token,
        "expires_in_s": _TOKEN_TTL_S,
        "audience": norm,
        "content_kind": ck,
        "n_users": len(users),
        "n_with_open_id": len(with_oid),
        "n_skip_no_open_id": len(without),
        "n_matched_mesh": int(meta.get("n_matched_mesh") or 0),
        "n_directory_only": int(meta.get("n_directory_only") or 0),
        "audience_source": meta.get("audience_source") or "mesh_users",
        "preset_ids": pids,
        "preview": preview,
        "fingerprint": fp,
    }


def _check_company_cooldown() -> tuple[bool, str]:
    with _COOLDOWN_LOCK:
        now = time.time()
        elapsed = now - _LAST_COMPANY_FORMAL_AT
        if _LAST_COMPANY_FORMAL_AT and elapsed < _COMPANY_COOLDOWN_S:
            left = int(_COMPANY_COOLDOWN_S - elapsed)
            return False, f"全员正式推冷却中，约 {left} 秒后再试"
    return True, ""


def _mark_company_sent() -> None:
    global _LAST_COMPANY_FORMAL_AT
    with _COOLDOWN_LOCK:
        _LAST_COMPANY_FORMAL_AT = time.time()


def _audience_cooldown_key(
    *,
    audience: dict[str, Any],
    content_kind: str,
    preset_ids: list[int] | None,
) -> str:
    """同受众 + 内容种 + 勾选预设 → 冷却指纹。"""
    kind = str(audience.get("kind") or "")
    teams = ",".join(audience.get("teams") or [])
    uids = ",".join(str(x) for x in (audience.get("user_ids") or []))
    pids = ",".join(str(x) for x in (preset_ids or []))
    raw = f"{kind}|{teams}|{uids}|{content_kind}|{pids}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _check_audience_cooldown(key: str) -> tuple[bool, str]:
    cool = _audience_cooldown_s()
    if cool <= 0 or not key:
        return True, ""
    with _COOLDOWN_LOCK:
        last = float(_LAST_AUDIENCE_FORMAL.get(key) or 0.0)
        now = time.time()
        if last and (now - last) < cool:
            left = int(cool - (now - last))
            return False, f"同受众正式推冷却中，约 {left} 秒后再试（或传 force_repush）"
    return True, ""


def _mark_audience_sent(key: str) -> None:
    if not key:
        return
    with _COOLDOWN_LOCK:
        _LAST_AUDIENCE_FORMAL[key] = time.time()


def _recent_formal_dup(
    con,
    *,
    user_id: int | None,
    preset_ids: list[int],
) -> bool:
    """该用户在去重窗内是否已成功收到含任一相同预设的正式推。"""
    window = _user_dedup_s()
    if window <= 0 or not user_id or not preset_ids:
        return False
    try:
        # SQLite datetime('now') 常为 UTC；业务机也可能写本地时。取更早的 cut 以免漏判。
        cut_local = time.strftime(
            "%Y-%m-%d %H:%M:%S", time.localtime(time.time() - window)
        )
        cut_utc = time.strftime(
            "%Y-%m-%d %H:%M:%S", time.gmtime(time.time() - window)
        )
        cut = min(cut_local, cut_utc)
        rows = con.execute(
            """
            SELECT preset_id, preset_ids FROM preset_push_log
            WHERE mode='formal' AND ok=1 AND user_id=? AND pushed_at>=?
            ORDER BY id DESC LIMIT 40
            """,
            (int(user_id), cut),
        ).fetchall()
    except Exception:
        return False
    want = {int(x) for x in preset_ids}
    for r in rows or []:
        ids: set[int] = set()
        pid = r["preset_id"] if hasattr(r, "keys") else r[0]
        try:
            if pid:
                ids.add(int(pid))
        except (TypeError, ValueError):
            pass
        raw = ""
        try:
            raw = str(r["preset_ids"] if hasattr(r, "keys") else (r[1] if len(r) > 1 else ""))
        except Exception:
            raw = ""
        for part in (raw or "").split(","):
            part = part.strip()
            if not part:
                continue
            try:
                ids.add(int(part))
            except ValueError:
                continue
        if ids & want:
            return True
    return False


def _send_one_user(
    con,
    *,
    user: dict,
    content_kind: str,
    custom_text: str,
    operator_user_id: int | None,
    audience_kind: str,
    send_fn: SendFn,
    mode: str = "formal",
    card_template: str = "blue",
    card_title: str | None = None,
    preset_ids: list[int] | None = None,
    preset_channel: str | None = None,
    answer_cache: dict | None = None,
    force_repush: bool = False,
) -> dict[str, Any]:
    open_id = (user.get("feishu_open_id") or "").strip()
    display = user.get("display") or user.get("username") or f"user#{user.get('id')}"
    if not open_id:
        presets.insert_push_log(
            con,
            preset_id=0,
            user_id=user.get("id"),
            answer_snippet="",
            ok=0,
            error="无 feishu_open_id，已跳过",
            mode=mode,
            feishu_open_id="",
            receive_display=str(display),
            audience_kind=audience_kind,
            content_kind=content_kind,
            operator_user_id=operator_user_id,
        )
        return {
            "ok": False,
            "skipped": True,
            "reason": "no_open_id",
            "user_id": user.get("id"),
        }

    used_ids: list[int] = []
    body = ""
    bridge_question = ""
    degraded_reasons: list[str] = []
    if content_kind == "custom":
        body = (custom_text or "").strip()
        if not body:
            return {"ok": False, "error": "自定义文案为空", "user_id": user.get("id")}
        body = wrap_push_body(str(display), body, con=con)
        bridge_question = "（本期小纸条）"
    else:
        effective, source = presets.resolve_presets_for_push(
            con, user, preset_ids, channel=preset_channel
        )
        if source == "none":
            err = "该用户无硅谷/生效预设可推送" if preset_channel else "该用户无生效预设可推送"
            presets.insert_push_log(
                con,
                preset_id=0,
                user_id=user.get("id"),
                answer_snippet="",
                ok=0,
                error=err,
                mode=mode,
                feishu_open_id=open_id,
                receive_display=str(display),
                audience_kind=audience_kind,
                content_kind=content_kind,
                operator_user_id=operator_user_id,
            )
            return {
                "ok": False,
                "skipped": True,
                "reason": "no_presets",
                "user_id": user.get("id"),
                "error": err,
            }
        if source == "picked_none":
            err = "勾选的预设对该用户不适用（无同标题个人/部门/公司预设）"
            presets.insert_push_log(
                con,
                preset_id=0,
                user_id=user.get("id"),
                answer_snippet="",
                ok=0,
                error=err,
                mode=mode,
                feishu_open_id=open_id,
                receive_display=str(display),
                audience_kind=audience_kind,
                content_kind=content_kind,
                operator_user_id=operator_user_id,
            )
            return {
                "ok": False,
                "skipped": True,
                "reason": "picked_none",
                "user_id": user.get("id"),
                "error": err,
            }
        # 正式推去重：同用户同预设短时已成功发过 → 跳过（force_repush 可破）
        eff_ids = [int(p.get("id") or 0) for p in effective if int(p.get("id") or 0) > 0]
        if (
            mode == "formal"
            and not force_repush
            and _recent_formal_dup(con, user_id=user.get("id"), preset_ids=eff_ids)
        ):
            err = "近期已推过同预设，已跳过（传 force_repush 可强制）"
            presets.insert_push_log(
                con,
                preset_id=eff_ids[0] if eff_ids else 0,
                user_id=user.get("id"),
                answer_snippet="",
                ok=0,
                error=err,
                mode=mode,
                feishu_open_id=open_id,
                receive_display=str(display),
                audience_kind=audience_kind,
                content_kind=content_kind,
                preset_ids=",".join(str(x) for x in eff_ids),
                operator_user_id=operator_user_id,
            )
            return {
                "ok": False,
                "skipped": True,
                "reason": "recent_dup",
                "user_id": user.get("id"),
                "error": err,
                "preset_ids": eff_ids,
            }
        body, used_ids, err, build_meta = _build_body_from_presets(
            con, user, effective, answer_cache=answer_cache
        )
        if err:
            skip_reason = (
                "quality_fail"
                if str(err).startswith("quality_gate_failed")
                else "no_presets"
            )
            presets.insert_push_log(
                con,
                preset_id=used_ids[0] if used_ids else 0,
                user_id=user.get("id"),
                answer_snippet="",
                ok=0,
                error=err,
                mode=mode,
                feishu_open_id=open_id,
                receive_display=str(display),
                audience_kind=audience_kind,
                content_kind=content_kind,
                preset_ids=",".join(str(x) for x in used_ids),
                operator_user_id=operator_user_id,
            )
            return {
                "ok": False,
                "skipped": True,
                "reason": skip_reason,
                "user_id": user.get("id"),
                "error": err,
                "preset_ids": used_ids,
            }
        # 轻量个人投影：同题队级底稿只改外壳称呼，不重写成文
        body = wrap_push_body(str(display), body, con=con)
        degraded_reasons = list((build_meta or {}).get("degraded_reasons") or [])
        # 发出成功后再桥：按本收件人挂私聊记忆（与成文缓存解耦，人人必桥）
        try:
            bridge_question = "；".join(
                presets.render_question(pd, user) for pd in (effective or [])
            )[:200]
        except Exception:
            bridge_question = bridge_question or "（本期小纸条）"

    title = (card_title or "").strip() or PUSH_CARD_TITLE
    card = feishu_cards.answer_card(
        display_text=body,
        title=title,
        template=card_template,
        query=bridge_question or "",
        open_id=open_id,
        display=str(display),
    )
    try:
        sent = send_fn(
            receive_id=open_id,
            receive_id_type="open_id",
            msg_type="interactive",
            content=card,
        )
        mid = str((sent or {}).get("message_id") or "")
        log_err = ""
        if content_kind != "custom" and degraded_reasons:
            log_err = "degraded:" + ",".join(degraded_reasons)[:480]
        presets.insert_push_log(
            con,
            preset_id=used_ids[0] if used_ids else 0,
            user_id=user.get("id"),
            answer_snippet=body,
            ok=1,
            error=log_err,
            mode=mode,
            feishu_open_id=open_id,
            receive_display=str(display),
            message_id=mid,
            audience_kind=audience_kind,
            content_kind=content_kind,
            preset_ids=",".join(str(x) for x in used_ids),
            operator_user_id=operator_user_id,
        )
        # 飞书发出成功 → 该收件人私聊必桥（同题缓存命中也不例外）
        try:
            presets.bridge_push_to_dm_session(
                open_id=open_id,
                question=bridge_question or "（本期小纸条）",
                answer=body,
                mesh_user_id=int(user["id"]) if user.get("id") is not None else None,
            )
        except Exception:
            pass
        return {
            "ok": True,
            "user_id": user.get("id"),
            "message_id": mid,
            "n_chars": len(body),
            "preset_ids": used_ids,
            "degraded": bool(degraded_reasons),
            "degraded_reasons": degraded_reasons,
            "bridged": True,
        }
    except Exception as e:
        presets.insert_push_log(
            con,
            preset_id=used_ids[0] if used_ids else 0,
            user_id=user.get("id"),
            answer_snippet=body or "",
            ok=0,
            error=str(e)[:300],
            mode=mode,
            feishu_open_id=open_id,
            receive_display=str(display),
            audience_kind=audience_kind,
            content_kind=content_kind,
            preset_ids=",".join(str(x) for x in used_ids),
            operator_user_id=operator_user_id,
        )
        return {"ok": False, "user_id": user.get("id"), "error": str(e)[:300]}


def send_formal_push(
    con,
    *,
    operator_user_id: int | None = None,
    content_kind: str = "effective_presets",
    custom_text: str = "",
    audience: dict | None = None,
    confirm_token: str = "",
    company_ack: bool = False,
    send_fn: SendFn | None = None,
    preset_ids: list[int] | None = None,
    force_repush: bool = False,
    card_title: str | None = None,
    card_template: str = "blue",
    preset_channel: str | None = None,
) -> dict[str, Any]:
    """正式推送：必须 confirm_token；用预览快照发；无 open_id 跳过记 log。

    force_repush：跳过受众冷却与「同用户同预设近期已发」去重（质量补推时用）。
    """
    if not formal_enabled():
        return {"ok": False, "error": "正式推送未开闸（MESH_PUSH_FORMAL_ENABLED）"}
    content_kind = (content_kind or "effective_presets").strip()
    if content_kind == "custom" and not (custom_text or "").strip():
        return {"ok": False, "error": "自定义文案为空"}
    try:
        norm = _normalize_audience(audience)
    except ValueError as e:
        return {"ok": False, "error": str(e)}

    pids = presets._normalize_preset_ids(preset_ids)
    ok_tok, tok_err, recipients, tok_pids = consume_confirm_token(
        confirm_token, audience=norm, content_kind=content_kind, preset_ids=pids
    )
    if not ok_tok:
        return {"ok": False, "error": tok_err}
    pids = tok_pids
    if recipients:
        users = recipients
    else:
        # 兼容旧 token（无快照）：再解析一次
        try:
            users, _norm2, _meta = resolve_audience_users(con, audience)
        except ValueError as e:
            return {"ok": False, "error": str(e)}

    if norm["kind"] == "company":
        if not _truthy(company_ack):
            return {
                "ok": False,
                "error": "全员推送需勾选确认影响范围（company_ack）",
            }
        cool_ok, cool_err = _check_company_cooldown()
        if not cool_ok and not force_repush:
            return {"ok": False, "error": cool_err}

    aud_key = _audience_cooldown_key(
        audience=norm, content_kind=content_kind, preset_ids=pids
    )
    if not force_repush:
        aud_ok, aud_err = _check_audience_cooldown(aud_key)
        if not aud_ok:
            return {"ok": False, "error": aud_err}

    sender = send_fn or feishu_api.send_message
    sent_ok = 0
    skipped = 0
    failed = 0
    details: list[dict] = []
    # 同题同团队：整批只跑一次 Agent，称呼各自 wrap
    answer_cache: dict = {}
    for u in users:
        one = _send_one_user(
            con,
            user=u,
            content_kind=content_kind,
            custom_text=custom_text,
            operator_user_id=operator_user_id,
            audience_kind=norm["kind"],
            send_fn=sender,
            mode="formal",
            card_template=card_template or "blue",
            card_title=card_title,
            preset_ids=pids,
            preset_channel=preset_channel,
            answer_cache=answer_cache,
            force_repush=bool(force_repush),
        )
        details.append(one)
        if one.get("ok"):
            sent_ok += 1
        elif one.get("skipped"):
            skipped += 1
        else:
            failed += 1
        # 每人落盘一次：否则仅 cache-miss 走 harness 时才会顺带 commit，
        # 同题缓存命中段的 preset_push_log 会在连接归还时 rollback，
        # 造成 n_sent≫日志行数（EDM 后全员推已踩过）。
        try:
            from . import db as _db

            _db.commit_retry(con)
        except Exception:
            pass

    if sent_ok:
        _mark_audience_sent(aud_key)
    if norm["kind"] == "company" and sent_ok:
        _mark_company_sent()

    overall_ok = sent_ok > 0
    err = None
    if not users:
        err = "受众为空"
    elif not overall_ok and failed:
        err = "全部发送失败"
    elif not overall_ok and skipped and not failed:
        if any((d.get("reason") == "recent_dup") for d in details):
            err = "无人可推送（近期已推过同预设；传 force_repush 可强制）"
        else:
            err = "无人可推送（均无 open_id 或无生效预设）"

    return {
        "ok": overall_ok,
        "mode": "formal",
        "audience": norm,
        "n_users": len(users),
        "n_sent": sent_ok,
        "n_skipped": skipped,
        "n_failed": failed,
        "details": details[:50],
        "preset_ids": pids,
        "force_repush": bool(force_repush),
        "error": err,
    }


def send_test_push(
    con,
    *,
    operator_user_id: int | None = None,
    content_kind: str = "effective_presets",
    custom_text: str = "",
    send_fn: SendFn | None = None,
    preset_ids: list[int] | None = None,
    card_title: str | None = None,
    card_template: str = "green",
    preset_channel: str | None = None,
) -> dict[str, Any]:
    """测试推送：收件人强制杜锦涛，忽略一切外部收件人参数。"""
    recipient = presets.lookup_test_recipient(con)
    if not recipient:
        return {
            "ok": False,
            "error": (
                f"找不到测试收件人 {presets.PUSH_TEST_DISPLAY}"
                f"（需 feishu_open_id={presets.PUSH_TEST_OPEN_ID}）"
            ),
        }
    # 硬闸：永不改用其它 id / 显示名
    user = dict(recipient)
    user["feishu_open_id"] = presets.PUSH_TEST_OPEN_ID
    user["display"] = presets.PUSH_TEST_DISPLAY

    content_kind = (content_kind or "effective_presets").strip()
    if content_kind == "custom" and not (custom_text or "").strip():
        return {"ok": False, "error": "自定义文案为空"}

    pids = presets._normalize_preset_ids(preset_ids)
    one = _send_one_user(
        con,
        user=user,
        content_kind=content_kind,
        custom_text=custom_text,
        operator_user_id=operator_user_id,
        audience_kind="test",
        send_fn=send_fn or feishu_api.send_message,
        mode="test",
        card_template=card_template or "green",
        card_title=card_title,
        preset_ids=pids,
        preset_channel=preset_channel,
    )
    if one.get("ok"):
        return {
            "ok": True,
            "receive_id": presets.PUSH_TEST_OPEN_ID,
            "receive_display": presets.PUSH_TEST_DISPLAY,
            "message_id": one.get("message_id") or "",
            "preset_ids": one.get("preset_ids") or pids,
            "n_chars": int(one.get("n_chars") or 0),
        }
    return {
        "ok": False,
        "error": one.get("error") or one.get("reason") or "推送失败",
        "details": one,
    }


def recent_logs(con, limit: int = 30) -> list[dict]:
    lim = max(1, min(500, int(limit or 30)))
    rows = con.execute(
        "SELECT * FROM preset_push_log ORDER BY id DESC LIMIT ?",
        (lim,),
    ).fetchall()
    return [dict(r) for r in rows]


def _parse_push_ts(raw) -> datetime | None:
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw.replace(tzinfo=None) if raw.tzinfo else raw
    s = str(raw).strip()
    if not s:
        return None
    s = s.replace("T", " ").split(".")[0].split("+")[0].strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


def group_push_batches(
    rows: list[dict], *, gap_sec: int = 180
) -> list[dict]:
    """把连续推送聚成「一批」。rows 可为任意顺序；返回 newest-first。

    相邻两条 pushed_at 间隔 ≤ gap_sec（默认 3 分钟）归为同一批，
    覆盖部门推送逐人发出、时间戳错开数十秒的情况。
    """
    if not rows:
        return []
    chrono = sorted(rows, key=lambda r: int(r.get("id") or 0))
    gap = max(30, int(gap_sec or 180))
    clusters: list[list[dict]] = [[chrono[0]]]
    for r in chrono[1:]:
        prev = clusters[-1][-1]
        t0 = _parse_push_ts(prev.get("pushed_at"))
        t1 = _parse_push_ts(r.get("pushed_at"))
        same_wave = False
        if t0 and t1:
            same_wave = abs((t1 - t0).total_seconds()) <= gap
        elif int(r.get("id") or 0) == int(prev.get("id") or 0) + 1:
            same_wave = True
        if same_wave:
            clusters[-1].append(r)
        else:
            clusters.append([r])

    out: list[dict] = []
    for items in clusters:
        ok_n = sum(1 for x in items if int(x.get("ok") or 0) == 1)
        fail_n = len(items) - ok_n
        aud: list[str] = []
        for x in items:
            a = str(x.get("audience_kind") or "").strip()
            if a and a not in aud:
                aud.append(a)
        names = [
            str(x.get("receive_display") or "").strip() or f"#{x.get('id')}"
            for x in items
        ]
        out.append(
            {
                "batch_key": f"{items[0].get('id')}-{items[-1].get('id')}",
                "min_id": int(items[0].get("id") or 0),
                "max_id": int(items[-1].get("id") or 0),
                "started_at": items[0].get("pushed_at"),
                "ended_at": items[-1].get("pushed_at"),
                "count": len(items),
                "ok": ok_n,
                "fail": fail_n,
                "audience_kinds": aud,
                "recipients_preview": names[:12],
                "items": [
                    {
                        "id": x.get("id"),
                        "pushed_at": x.get("pushed_at"),
                        "ok": int(x.get("ok") or 0),
                        "error": x.get("error"),
                        "receive_display": x.get("receive_display"),
                        "audience_kind": x.get("audience_kind"),
                        "content_kind": x.get("content_kind"),
                        "preset_ids": x.get("preset_ids"),
                        "mode": x.get("mode"),
                        "answer_snippet": x.get("answer_snippet") or "",
                    }
                    for x in items
                ],
            }
        )
    out.reverse()
    return out
