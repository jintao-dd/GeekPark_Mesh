"""成文准入：弱相关丢弃 + 团队覆盖保底 + 字符预算。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agent import materials_admission as madmit


def _ctx(team: str, title: str, body: str, score: float) -> dict:
    return {
        "归属团队": team,
        "标题": title,
        "内容": body,
        "期号": "2026.9.22",
        "score": score,
    }


def test_team_floor_survives_weak_flood(monkeypatch):
    monkeypatch.setenv("MESH_MATERIALS_ADMIT", "1")
    monkeypatch.setenv("MESH_ADMIT_MAX_ITEMS", "20")
    monkeypatch.setenv("MESH_ADMIT_MIN_PER_TEAM", "1")
    monkeypatch.setenv("MESH_ADMIT_CHAR_BUDGET", "80000")
    # 一堆弱相关淹没编辑部；商业化只有一条强相关但全局分偏低
    rows = []
    for i in range(30):
        rows.append(
            _ctx(
                "编辑部",
                f"无关闲聊{i}",
                "周末桌游报名通知",
                score=0.02,
            )
        )
    rows.append(
        _ctx(
            "商业化",
            "领英合作推进",
            "与蒙苏对齐领英合作，向张鹏说明合作价值",
            score=0.008,
        )
    )
    rows.append(
        _ctx(
            "品牌创意团队",
            "AGI 复盘设计",
            "展台与视觉复盘获好评",
            score=0.007,
        )
    )
    # 问合作/领英：重叠应抬高商业化
    kept, meta = madmit.admit_contexts(
        rows, "领英合作和品牌设计最近怎样", max_items=12
    )
    assert meta.get("applied") is True
    teams = set(meta.get("teams_covered") or [])
    assert "商业化" in teams
    assert "品牌创意团队" in teams
    titles = " ".join(str(c.get("标题") or "") for c in kept)
    assert "领英" in titles or "AGI" in titles


def test_weak_dropped_when_not_floor(monkeypatch):
    monkeypatch.setenv("MESH_MATERIALS_ADMIT", "1")
    monkeypatch.setenv("MESH_ADMIT_WEAK_RATIO", "0.2")
    monkeypatch.setenv("MESH_ADMIT_WEAK_OVERLAP", "0.2")
    rows = [
        _ctx("编辑部", "面壁智能融资跟进", "面壁智能本轮融资沟通", 0.05),
        _ctx("编辑部", "办公室空调", "空调维修通知", 0.001),
        _ctx("编辑部", "桌游报名", "周末桌游", 0.001),
    ]
    kept, meta = madmit.admit_contexts(rows, "面壁智能最近进展", max_items=10)
    titles = [str(c.get("标题") or "") for c in kept]
    assert any("面壁" in t for t in titles)
    assert meta.get("n_dropped_weak", 0) >= 1 or len(kept) < len(rows)


def test_char_budget_keeps_multi_team(monkeypatch):
    monkeypatch.setenv("MESH_MATERIALS_ADMIT", "1")
    monkeypatch.setenv("MESH_ADMIT_MIN_PER_TEAM", "1")
    # 极紧预算：长正文塞满前队也不该饿死后队保底
    long = "内容" * 800
    rows = [
        _ctx("编辑部", "选题A", long, 0.05),
        _ctx("编辑部", "选题B", long, 0.049),
        _ctx("商业化", "广告位", "短", 0.01),
    ]
    kept, meta = madmit.admit_contexts(
        rows, "选题和广告", max_items=10, char_budget=2500
    )
    teams = set(meta.get("teams_covered") or [])
    assert "商业化" in teams
    assert "编辑部" in teams


def test_disabled_passthrough(monkeypatch):
    monkeypatch.setenv("MESH_MATERIALS_ADMIT", "0")
    rows = [_ctx("编辑部", f"t{i}", "b", 0.01) for i in range(5)]
    kept, meta = madmit.admit_contexts(rows, "随便", max_items=3)
    assert meta.get("reason") == "disabled"
    assert len(kept) == 3


def test_prefer_person_boosts_intent_relevance(monkeypatch):
    """意图「和我相关」时：点名本人的条目相关度更高（不是按来源类型硬排）。"""
    monkeypatch.setenv("MESH_MATERIALS_ADMIT", "1")
    monkeypatch.setenv("MESH_ADMIT_MAX_ITEMS", "5")
    monkeypatch.setenv("MESH_ADMIT_MIN_PER_TEAM", "1")
    rows = [
        _ctx("硅谷 BD", "Thomas 专访准备", "思琪侧沟通待约时间", 0.04),
        _ctx("品牌创意团队", "IF27 视觉提案", "品牌创意团队视觉方向待确认", 0.01),
        _ctx("品牌创意团队", "Agent 项目周报", "杜锦涛相关向量库召回问题", 0.009),
        _ctx("编辑部", "选题池", "无关选题一条", 0.008),
    ]
    kept, meta = madmit.admit_contexts(
        rows,
        "我想了解所有发生的和我相关的事情",
        max_items=5,
        prefer_person="杜锦涛",
        prefer_team="品牌创意团队",
    )
    assert meta.get("prefer_person") == "杜锦涛"
    titles = [str(c.get("标题") or "") for c in kept]
    # 正文点名本人的条目对「和我相关」意图更贴，应排前
    assert titles[0] == "Agent 项目周报"


def test_prefer_team_alias_beats_company_noise_when_person_absent(monkeypatch):
    """花名册「社区内容」应对上周报「社群」；人名未入正文时队材料仍应压过公司噪音。"""
    monkeypatch.setenv("MESH_MATERIALS_ADMIT", "1")
    monkeypatch.setenv("MESH_ADMIT_MAX_ITEMS", "5")
    monkeypatch.setenv("MESH_ADMIT_MIN_PER_TEAM", "1")
    rows = [
        _ctx("硅谷 BD 团队", "Mentiforce 建联", "Kein Tung 硅谷 BD 对接早期项目", 0.06),
        _ctx("社群", "Founder Park 下半年", "社群从泛流量转向创业者社区基础设施", 0.01),
        _ctx("编辑部", "选题池", "无关选题一条", 0.02),
    ]
    kept, meta = madmit.admit_contexts(
        rows,
        "公司有万老师需要关注的事情吗",
        max_items=5,
        prefer_person="万东峰",
        prefer_teams=["社区内容"],
    )
    titles = [str(c.get("标题") or "") for c in kept]
    assert titles[0] == "Founder Park 下半年"
    assert "社群" in (meta.get("teams_covered") or [])


def test_shrink_sections_whole():
    body = "### A\n" + ("x" * 100) + "\n### B\n" + ("y" * 100) + "\n### C\nzzz"
    out = madmit.shrink_material_sections(body, char_cap=180)
    assert "### A" in out
    assert out.count("###") >= 1
    # 不应在半段中间硬切出残缺 ### 标记错乱 —— 至少是整段
    assert len(out) <= 180 or out.startswith("###")
