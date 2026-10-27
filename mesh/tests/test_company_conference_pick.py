"""公司大会上传选项：T9 + 可归属，不落「其他」。"""
from app import ingest
from app.aggregator import sanitize_owner_team


def test_company_conference_in_picks_and_teams():
    assert "公司大会" in ingest.TEAMS
    assert "公司大会" in ingest.SOURCE_PICKS
    assert ingest.TEAM_DEFAULT_STYPE["公司大会"] == "T9"
    assert ingest.STYPE_DEFAULT_TEAM["T9"] == "公司大会"


def test_company_conference_is_valid_owner():
    assert ingest.owner_team_for_pick("公司大会") == "公司大会"
    assert sanitize_owner_team("公司大会") == "公司大会"


def test_guess_conference_filename():
    meta = ingest.infer_source_meta("AGI大会复盘.docx", "", filename_only=True)
    assert meta["stype"] == "T9"
    assert meta["team"] == "公司大会"
