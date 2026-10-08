"""系统生成人/队画像 — 生成、缓存、注入块。"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agent import colleague_profiles as cp
from app.agent.supervisor import plan as planmod


def setup_function():
    cp.reset_cache_for_tests()


def test_generate_profiles_from_mini_roster():
    roster = [
        {
            "name": "测试甲",
            "open_id": "ou_test_a",
            "job_title": "副主编",
            "teams": ["编辑部"],
            "aliases": ["甲"],
            "employee_no": "",
        },
        {
            "name": "测试丙",
            "open_id": "ou_test_c",
            "job_title": "主笔",
            "teams": ["编辑部"],
            "aliases": [],
            "employee_no": "",
        },
        {
            "name": "测试乙",
            "open_id": "ou_test_b",
            "job_title": "BD",
            "teams": ["海外拓展"],
            "aliases": [],
            "employee_no": "",
        },
    ]
    data = cp.generate_profiles(roster_people=roster)
    persons = data["persons"]
    assert "ou_test_a" in persons
    assert persons["ou_test_a"]["primary_team"] == "编辑部"
    assert "选题" in " ".join(persons["ou_test_a"]["focus_areas"])
    assert "测试丙" in persons["ou_test_a"]["teammate_names"]
    assert "测试乙" not in persons["ou_test_a"]["teammate_names"]
    assert data["teams"]["海外拓展"]["mission"]
    assert "CRM" in data["teams"]["海外拓展"]["mission"] or "Takes" in str(
        data["teams"]["海外拓展"]
    )


def test_prompt_block_for_person_and_team(tmp_path, monkeypatch):
    roster = [
        {
            "name": "赵思琪",
            "open_id": "ou_siqi",
            "job_title": "海外拓展",
            "teams": ["海外拓展"],
            "aliases": ["思琪"],
        }
    ]
    data = cp.generate_profiles(roster_people=roster)
    path = tmp_path / "colleague_profiles.json"
    path.write_text(__import__("json").dumps(data, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(cp, "_PROFILES_PATH", path)
    # roster mtime 不要触发 regen：把 roster 指到同目录空旧文件或禁用
    monkeypatch.setattr(cp, "_ROSTER_PATH", tmp_path / "no_roster.json")
    cp.reset_cache_for_tests()

    ident = SimpleNamespace(
        feishu_open_id="ou_siqi",
        display_hint="赵思琪",
        primary_team="海外拓展",
        person={"name": "赵思琪"},
        channel="feishu_dm",
    )
    block = cp.prompt_block_for(ident)
    assert "提问者/团队画像" in block
    assert "赵思琪" in block
    assert "海外拓展" in block
    assert "非 ACL" in block or "非本轮事实" in block


def test_push_channel_skips_person_name_fork():
    cp.reset_cache_for_tests()
    # 用仓库已生成画像
    data = cp.load_profiles()
    assert data.get("persons")
    # 任取一人
    oid = next(iter(data["persons"]))
    row = data["persons"][oid]
    ident = SimpleNamespace(
        feishu_open_id=oid,
        display_hint=row.get("name"),
        primary_team=row.get("primary_team") or "编辑部",
        person={"name": row.get("name")},
        channel="push",
    )
    block = cp.prompt_block_for(ident)
    assert "### 提问者" not in block
    assert "主队" in block or "视角" in block or "团队画像" in block


def test_identity_line_includes_focus():
    cp.reset_cache_for_tests()
    data = cp.load_profiles()
    # 找一个有 focus 的人
    hit = None
    for oid, row in (data.get("persons") or {}).items():
        if row.get("focus_areas") and row.get("open_id"):
            hit = row
            break
    assert hit
    ident = SimpleNamespace(
        feishu_open_id=hit["open_id"],
        display_hint=hit["name"],
        primary_team=hit.get("primary_team") or "",
        person={"name": hit["name"]},
        status="bound",
        channel="feishu_dm",
    )
    line = planmod._identity_line(ident)
    assert "关注≈" in line
