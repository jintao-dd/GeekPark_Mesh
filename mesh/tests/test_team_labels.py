"""GP团队 → Global Partnership 团队 清洗。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.team_labels import GP_TEAM_CANON, scrub_gp_team_text, scrub_issue_labels


def test_scrub_gp_team_variants():
    assert scrub_gp_team_text("GP团队") == GP_TEAM_CANON
    assert scrub_gp_team_text("GP 团队") == GP_TEAM_CANON
    assert scrub_gp_team_text("与GP团队对接") == f"与{GP_TEAM_CANON}对接"
    assert scrub_gp_team_text("→ GP") == f"→ {GP_TEAM_CANON}"
    assert scrub_gp_team_text("GP") == GP_TEAM_CANON
    # 不误伤来源名 / 公司缩写夹在别的词里
    assert scrub_gp_team_text("GP 工作周报") == "GP 工作周报"
    assert scrub_gp_team_text("破壳GP") == "破壳GP"


def test_scrub_issue_tree():
    data = {
        "relations": [
            {
                "title": "GP团队与编辑部",
                "body": "GP 团队在跟",
                "teams": ["GP", "编辑部"],
                "details": ["GP团队记录：已接触"],
            }
        ],
        "_preview_gate_ok": True,
    }
    scrub_issue_labels(data)
    rel = data["relations"][0]
    assert "GP团队" not in rel["title"]
    assert "GP 团队" not in rel["body"]
    assert rel["teams"][0] == GP_TEAM_CANON
    assert GP_TEAM_CANON in rel["details"][0]
    assert data.get("_preview_gate_ok") is True
