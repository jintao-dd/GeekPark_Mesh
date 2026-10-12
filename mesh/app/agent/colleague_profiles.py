"""Colleague Profiles — 系统生成的人/队画像（先验，非企业事实）。

从花名册 + 队职责种子合成；Ask 路径只读缓存，不在每轮调 LLM。
用途：plan / mouth 知道「在跟谁说话、这队通常关心什么」，用于排序与说话视角。
不是 ACL：全员可见同一份公司数据。
"""
from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

log = logging.getLogger("uvicorn.error")

_DATA_DIR = Path(__file__).resolve().parent / "data"
_PROFILES_PATH = _DATA_DIR / "colleague_profiles.json"
_ROSTER_PATH = _DATA_DIR / "company_people_roster.json"

_CACHE: dict[str, Any] | None = None
_CACHE_SIG: str = ""
_CACHE_LOCK = threading.Lock()

# Mesh 业务队职责种子（系统先验；可被 JSON 覆盖）
_TEAM_MISSIONS: dict[str, dict[str, Any]] = {
    "编辑部": {
        "mission": "选题、稿件、周报内容与媒体叙事；关心行业动态、稿件进度、跨队选题协同。",
        "typical_asks": ["最近选题", "某公司报道", "稿件进度", "编辑部周报"],
        "speak_hints": "对编辑说话时优先内容事实与期次链接，少 CRM 名单堆砌。",
    },
    "商业化团队": {
        "mission": "商务合作、品牌活动、变现与客户关系；关心合作进度、活动、客户触达。",
        "typical_asks": ["合作进展", "客户", "活动", "商业化周报"],
        "speak_hints": "优先合作/活动相关周报与飞书现场；交叉时可补内容侧曝光。",
    },
    "硅谷 BD 团队": {
        "mission": "硅谷/海外 BD 与对外人脉触达；周报桶标签，常与海外拓展人员交叉。",
        "typical_asks": ["硅谷动态", "BD 跟进", "创业者"],
        "speak_hints": "对外人脉主看 CRM Takes；周报「硅谷 BD」只是内容标签。",
    },
    "海外拓展": {
        "mission": "海外关系与 CRM（思琪侧 Takes）；关心创业者、公司库、沟通详情与交叉周报。",
        "typical_asks": ["CRM", "Takes", "创业者详情", "和国内周报交叉"],
        "speak_hints": "默认 Takes 为沟通主源；交叉=底库×国内周报（排除 CRM 进刊回声）。",
    },
    "Global Partnership 团队": {
        "mission": "全球伙伴与对外合作网络。",
        "typical_asks": ["伙伴", "合作网络", "海外合作"],
        "speak_hints": "区分 GP 与硅谷 CRM；问人脉时再拉 crm.search。",
    },
    "英文站": {
        "mission": "英文内容与海外读者触达。",
        "typical_asks": ["英文站发了什么", "英语稿", "海外内容"],
        "speak_hints": "优先英文站周报与发稿列表；保留可点链接。",
    },
    "品牌创意团队": {
        "mission": "品牌、创意、视频与创新技术表达；关心活动视觉、内容创意、品牌项目。",
        "typical_asks": ["品牌项目", "创意进度", "视频", "我们团队在做什么"],
        "speak_hints": "「我们团队」含品牌创意下各叶子；海外拓展问品牌时可按 parent 纳入。",
    },
    "社群": {
        "mission": "Founder Park / 社群运营与活动。",
        "typical_asks": ["社群活动", "FP", "社群周报"],
        "speak_hints": "优先社群活动与成员触达，少投资/BD 术语。",
    },
    "投资团队": {
        "mission": "投资研究与项目跟进；关心赛道、项目与周报里的投资视角。",
        "typical_asks": ["项目", "赛道", "投资周报", "怎么看"],
        "speak_hints": "可给分析性判断但标明观点；事实仍锚定已上线材料。",
    },
    "音频播客团队": {
        "mission": "播客策划、录制与分发。",
        "typical_asks": ["播客选题", "音频进度", "嘉宾"],
        "speak_hints": "优先播客相关周报与排期。",
    },
    "视频号团队": {
        "mission": "视频号内容生产与运营。",
        "typical_asks": ["视频号", "短视频", "播放"],
        "speak_hints": "优先视频号周报与选题。",
    },
    "CEO / 总裁办": {
        "mission": "公司全局、跨队协同与决策支持；关心全公司进展、关键人与跨队交叉。",
        "typical_asks": ["全公司最近", "各队进展", "某人在做什么"],
        "speak_hints": "默认公司全景；按问句切队，不要只锁提问者主队材料。",
    },
}

# 职位 → 关注点启发（生成用，非 ACL）
_JOB_FOCUS: list[tuple[tuple[str, ...], list[str]]] = [
    (("CEO", "总裁"), ["公司全局", "跨队进展", "关键决策"]),
    (("主编", "主笔", "编辑", "记者", "内容"), ["选题", "稿件", "行业动态"]),
    (("商务", "商业化", "客户", "销售"), ["合作", "客户", "活动"]),
    (("投资", "研究"), ["赛道", "项目", "判断"]),
    (("设计", "创意", "品牌", "视觉"), ["品牌项目", "创意表达"]),
    (("视频", "影像"), ["视频内容", "排期"]),
    (("播客", "音频"), ["播客选题", "录制"]),
    (("运营", "社群"), ["活动", "社群", "用户触达"]),
    (("BD", "Partnership", "海外", "拓展"), ["海外人脉", "CRM", "创业者"]),
    (("产品", "技术", "工程"), ["产品进展", "技术动态"]),
]


@dataclass
class PersonProfile:
    open_id: str = ""
    name: str = ""
    aliases: list[str] = field(default_factory=list)
    job_title: str = ""
    employee_no: str = ""
    primary_team: str = ""
    mapped_teams: list[str] = field(default_factory=list)
    role_summary: str = ""
    focus_areas: list[str] = field(default_factory=list)
    teammate_names: list[str] = field(default_factory=list)
    speak_hints: str = ""
    sources: list[str] = field(default_factory=list)
    generated_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> "PersonProfile":
        if not d:
            return cls()
        known = {f.name for f in cls.__dataclass_fields__.values()}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in d.items() if k in known})


@dataclass
class TeamProfile:
    team: str = ""
    mission: str = ""
    typical_asks: list[str] = field(default_factory=list)
    member_names: list[str] = field(default_factory=list)
    speak_hints: str = ""
    sources: list[str] = field(default_factory=list)
    generated_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> "TeamProfile":
        if not d:
            return cls()
        known = {f.name for f in cls.__dataclass_fields__.values()}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in d.items() if k in known})


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _focus_from_job(job_title: str) -> list[str]:
    jt = (job_title or "").strip()
    if not jt:
        return []
    out: list[str] = []
    for keys, foci in _JOB_FOCUS:
        if any(k.lower() in jt.lower() or k in jt for k in keys):
            for f in foci:
                if f not in out:
                    out.append(f)
    return out[:6]


def _normalize_roster_teams(raw_teams: Any) -> list[str]:
    from .identity import normalize_team

    parts: list[str] = []
    if isinstance(raw_teams, list):
        parts = [str(t).strip() for t in raw_teams if str(t).strip()]
    elif raw_teams:
        parts = [p.strip() for p in str(raw_teams).split(",") if p.strip()]
    out: list[str] = []
    for p in parts:
        n = normalize_team(p)
        if n and n not in out:
            out.append(n)
        elif not n and p == "CEO":
            # 花名册常见写法
            if "CEO / 总裁办" not in out:
                out.append("CEO / 总裁办")
    return out


def _prefer_primary(mapped: list[str]) -> str:
    from .identity import _prefer_team

    return _prefer_team(list(mapped)) if mapped else ""


def generate_profiles(*, roster_people: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """从花名册合成人/队画像（确定性模板，无 LLM）。"""
    from . import person_resolve as pr

    people_rows = roster_people
    if people_rows is None:
        people_rows = list(pr.load_roster().get("people") or [])

    generated_at = _now_iso()
    persons: dict[str, dict[str, Any]] = {}
    team_members: dict[str, list[str]] = {}

    for row in people_rows:
        if not isinstance(row, dict):
            continue
        name = str(row.get("name") or "").strip()
        oid = str(row.get("open_id") or "").strip()
        if not name:
            continue
        mapped = _normalize_roster_teams(row.get("teams"))
        primary = _prefer_primary(mapped)
        job = str(row.get("job_title") or "").strip()
        aliases = [
            str(a).strip()
            for a in (row.get("aliases") or [])
            if str(a).strip() and str(a).strip() != name
        ]
        foci = _focus_from_job(job)
        seed = _TEAM_MISSIONS.get(primary) or {}
        if seed.get("typical_asks"):
            for a in seed["typical_asks"][:3]:
                if a not in foci:
                    foci.append(a)
        foci = foci[:6]
        team_bit = primary or ("、".join(mapped[:2]) if mapped else "团队待映射")
        role_summary = f"{name}"
        if job:
            role_summary += f"，{job}"
        role_summary += f"，主队{team_bit}。"
        if foci:
            role_summary += "日常可能关心：" + "、".join(foci[:4]) + "。"
        speak = str(seed.get("speak_hints") or "").strip()
        if not speak:
            speak = "像内部同事：先答问句，按对方职责排序材料，不假装私有权限。"
        key = oid or f"name:{name}"
        persons[key] = PersonProfile(
            open_id=oid,
            name=name,
            aliases=aliases,
            job_title=job,
            employee_no=str(row.get("employee_no") or "").strip(),
            primary_team=primary,
            mapped_teams=mapped,
            role_summary=role_summary[:320],
            focus_areas=foci,
            teammate_names=[],  # 填完队员后再回填
            speak_hints=speak[:200],
            sources=["roster", "team_mission_seed"],
            generated_at=generated_at,
        ).to_dict()
        if primary:
            team_members.setdefault(primary, [])
            if name not in team_members[primary]:
                team_members[primary].append(name)

    # 回填队友
    for p in persons.values():
        team = str(p.get("primary_team") or "").strip()
        if not team:
            continue
        mates = [n for n in team_members.get(team, []) if n != p.get("name")]
        p["teammate_names"] = mates[:16]

    teams: dict[str, dict[str, Any]] = {}
    from .. import ingest

    for team in list(getattr(ingest, "TEAMS", []) or []):
        if team in ("外部媒体", "内容中心·数据聚合", "其他"):
            continue
        seed = _TEAM_MISSIONS.get(team) or {}
        members = list(team_members.get(team) or [])
        teams[team] = TeamProfile(
            team=team,
            mission=str(seed.get("mission") or f"{team}的业务进展与协同。")[:280],
            typical_asks=list(seed.get("typical_asks") or [])[:8],
            member_names=members[:24],
            speak_hints=str(seed.get("speak_hints") or "")[:200],
            sources=["team_mission_seed", "roster"] if members else ["team_mission_seed"],
            generated_at=generated_at,
        ).to_dict()

    return {
        "_doc": (
            "系统生成的同事人/队画像（先验）。用于 Ask 的 plan/mouth 排序与视角；"
            "不是企业事实、不是 ACL。由 colleague_profiles.generate_profiles 从花名册合成；"
            "花名册更新后会自动重生成（进程内）。人工可改 mission/speak_hints，下次生成可能覆盖。"
        ),
        "version": 1,
        "generated_at": generated_at,
        "persons": persons,
        "teams": teams,
    }


def write_profiles(data: dict[str, Any] | None = None, *, path: Path | None = None) -> Path:
    """写 JSON；供部署打包与本地刷新。"""
    blob = data if data is not None else generate_profiles()
    out = path or _PROFILES_PATH
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp")
    tmp.write_text(json.dumps(blob, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(out)
    reset_cache_for_tests()
    return out


def _file_sig() -> str:
    bits: list[str] = []
    for p in (_PROFILES_PATH, _ROSTER_PATH):
        try:
            bits.append(f"{p.name}:{p.stat().st_mtime_ns}")
        except Exception:
            bits.append(f"{p.name}:0")
    return "|".join(bits)


def load_profiles(*, force: bool = False) -> dict[str, Any]:
    """加载画像；缺文件或花名册更新则内存重生成（尽量回写磁盘）。"""
    global _CACHE, _CACHE_SIG
    sig = _file_sig()
    with _CACHE_LOCK:
        if _CACHE is not None and not force and sig == _CACHE_SIG:
            return _CACHE

    data: dict[str, Any] | None = None
    need_regen = force
    if _PROFILES_PATH.is_file():
        try:
            raw = json.loads(_PROFILES_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("persons"), dict):
                data = raw
        except Exception as e:
            log.warning("colleague_profiles load failed: %s", e)
            need_regen = True
    else:
        need_regen = True

    if data is not None and _ROSTER_PATH.is_file() and _PROFILES_PATH.is_file():
        try:
            if _ROSTER_PATH.stat().st_mtime > _PROFILES_PATH.stat().st_mtime:
                need_regen = True
        except Exception:
            pass

    if need_regen or data is None:
        data = generate_profiles()
        try:
            write_profiles(data)
        except Exception as e:
            log.info("colleague_profiles write skipped: %s", e)

    with _CACHE_LOCK:
        _CACHE = data
        _CACHE_SIG = _file_sig()
        return _CACHE


def reset_cache_for_tests() -> None:
    global _CACHE, _CACHE_SIG
    with _CACHE_LOCK:
        _CACHE = None
        _CACHE_SIG = ""


def get_person_profile(open_id: str = "", *, name: str = "") -> PersonProfile | None:
    data = load_profiles()
    persons = data.get("persons") or {}
    oid = (open_id or "").strip()
    if oid and oid in persons:
        return PersonProfile.from_dict(persons[oid])
    want = (name or "").strip()
    if want:
        for row in persons.values():
            if not isinstance(row, dict):
                continue
            if str(row.get("name") or "").strip() == want:
                return PersonProfile.from_dict(row)
    return None


def get_team_profile(team: str) -> TeamProfile | None:
    t = (team or "").strip()
    if not t:
        return None
    from .identity import normalize_team

    nt = normalize_team(t) or t
    teams = load_profiles().get("teams") or {}
    row = teams.get(nt) or teams.get(t)
    if isinstance(row, dict):
        return TeamProfile.from_dict(row)
    return None


def prompt_block_for(
    identity: Any = None,
    *,
    acting_team: str = "",
    max_chars: int = 900,
) -> str:
    """注入 plan/mouth 的画像段。标明先验，禁止当成本轮事实。"""
    oid = str(getattr(identity, "feishu_open_id", "") or "").strip() if identity else ""
    name = ""
    primary = ""
    if identity is not None:
        primary = str(getattr(identity, "primary_team", None) or "").strip()
        name = str(getattr(identity, "display_hint", None) or "").strip()
        person = getattr(identity, "person", None) or {}
        if isinstance(person, dict) and not name:
            name = str(person.get("display") or person.get("name") or "").strip()
        if not oid:
            oid = str(person.get("feishu_open_id") or "").strip() if isinstance(person, dict) else ""

    # 推送多人同题：只保留队画像，避免姓名带动分叉
    channel = str(getattr(identity, "channel", None) or "").strip() if identity else ""
    skip_person = channel == "push"

    lines = [
        "## 提问者/团队画像（系统生成先验 · 非本轮事实 · 非 ACL）",
        "全员可访问同一份公司数据；画像只用于默认排序、视角与说话方式。",
        "禁止把本段写成「今天发生了什么」；事实仍以分桶材料为准。",
    ]

    pp = None if skip_person else get_person_profile(oid, name=name)
    if pp and (pp.role_summary or pp.name):
        lines.append("### 提问者")
        lines.append(pp.role_summary or f"{pp.name}")
        if pp.focus_areas:
            lines.append("关注点：" + "、".join(pp.focus_areas[:6]))
        if pp.teammate_names:
            lines.append("同队同事：" + "、".join(pp.teammate_names[:12]))
        if pp.speak_hints:
            # Batch5：弱提示，勿绑死成文视角
            lines.append(
                "说话提示（弱先验，勿绑死成文）："
                + pp.speak_hints
                + "。本轮以用户问句与分桶材料为准。"
            )

    team_key = (acting_team or "").strip() or primary
    tp = get_team_profile(team_key) if team_key else None
    if tp and tp.team:
        label = "本轮视角队" if (acting_team or "").strip() else "主队"
        lines.append(f"### {label}：{tp.team}")
        if tp.mission:
            lines.append(tp.mission)
        if tp.typical_asks:
            lines.append("常见问法：" + "、".join(tp.typical_asks[:6]))
        if tp.member_names and not (pp and pp.teammate_names):
            lines.append("队员：" + "、".join(tp.member_names[:12]))
        if tp.speak_hints:
            lines.append(
                "队视角提示（弱）："
                + tp.speak_hints
                + "。若与本轮问句/材料冲突，以问句与材料为准。"
            )

    if len(lines) <= 3:
        return ""
    text = "\n".join(lines)
    if len(text) > max_chars:
        text = text[: max_chars - 1] + "…"
    return text


if __name__ == "__main__":
    path = write_profiles()
    data = json.loads(path.read_text(encoding="utf-8"))
    print(
        f"wrote {path} persons={len(data.get('persons') or {})} "
        f"teams={len(data.get('teams') or {})}"
    )
