# -*- coding: utf-8 -*-
"""Scope Phase 1：IssueRef ⊥ TimeWindow（不改 Tool Contract）。"""
from app.agent.adapters import scope_from_agent
from app.agent.models import (
    AgentContext,
    IdentityResult,
    IssueRef,
    STATUS_ANONYMOUS_WEB,
)
from app.agent.permission import decide_permission


def _identity():
    return IdentityResult(status=STATUS_ANONYMOUS_WEB, channel="harness", mesh_role="viewer")


def _ctx(text: str, *, mode: str, slug: str) -> AgentContext:
    return AgentContext(
        scope_key="test",
        text=text,
        channel="harness",
        issue_ref=IssueRef(mode=mode, slug=slug, locked=False, epoch=0, reason="test"),
    )


class _FakeCon:
    def execute(self, sql, params=()):
        class R:
            def fetchone(self_inner):
                return {"date_start": "2026-09-08", "date_end": "2026-09-08"}

        return R()


def test_latest_recent_clears_retrieval_slug():
    perm = decide_permission(_identity())
    scope, sem = scope_from_agent(
        _identity(),
        perm,
        _ctx("锦涛最近做了什么", mode="latest_published", slug="2026-09-08"),
        con=_FakeCon(),
        query="锦涛最近做了什么",
    )
    assert sem["filter_mode"] == "time_window"
    assert scope.slug == ""
    assert scope.date_from and scope.date_from < "2026-09-08"
    assert sem["issue_slug"] == "2026-09-08"  # Context 锚点仍在


def test_explicit_keeps_slug_lock():
    perm = decide_permission(_identity())
    scope, sem = scope_from_agent(
        _identity(),
        perm,
        _ctx("锦涛最近做了什么", mode="explicit", slug="2026-8-17"),
        con=_FakeCon(),
        query="锦涛最近做了什么",
    )
    assert sem["filter_mode"] == "issue_anchor"
    assert scope.slug == "2026-8-17"


def test_latest_this_week_keeps_anchor():
    perm = decide_permission(_identity())
    scope, sem = scope_from_agent(
        _identity(),
        perm,
        _ctx("本周编辑部关注了什么", mode="latest_published", slug="2026-09-08"),
        con=_FakeCon(),
        query="本周编辑部关注了什么",
    )
    assert sem["filter_mode"] == "issue_anchor"
    assert scope.slug == "2026-09-08"


class _FakePushCon:
    """最新两期：2026-09-22 / 2026-09-15。"""

    def execute(self, sql, params=()):
        sql_l = sql.lower()

        class R:
            def fetchone(self_inner):
                return {"date_start": "2026-09-08", "date_end": "2026-09-08"}

            def fetchall(self_inner):
                if "status='published'" in sql_l or 'status="published"' in sql_l:
                    return [
                        {
                            "slug": "2026-09-22",
                            "period_label": "2026.9.22",
                            "date_start": "2026-09-16",
                            "date_end": "2026-09-22",
                            "published_at": "2026-09-22",
                            "updated_at": "2026-09-22",
                            "status": "published",
                        },
                        {
                            "slug": "2026-09-15",
                            "period_label": "2026.9.15",
                            "date_start": "2026-09-09",
                            "date_end": "2026-09-15",
                            "published_at": "2026-09-15",
                            "updated_at": "2026-09-15",
                            "status": "published",
                        },
                    ]
                return []

        return R()


def test_push_channel_forces_latest_two_issue_window():
    from app.agent.models import IdentityResult, STATUS_BOUND

    ident = IdentityResult(
        status=STATUS_BOUND, channel="push", mesh_role="viewer", primary_team="编辑部"
    )
    perm = decide_permission(ident)
    ctx = AgentContext(
        scope_key="push-test",
        text="我们团队最近做了什么",
        channel="push",
        issue_ref=IssueRef(
            mode="latest_published", slug="2026-09-22", locked=False, epoch=0, reason="test"
        ),
    )
    scope, sem = scope_from_agent(
        ident,
        perm,
        ctx,
        con=_FakePushCon(),
        query="我们团队最近做了什么",
    )
    assert sem["filter_mode"] == "time_window"
    assert scope.channel == "push"
    assert scope.slug == ""
    assert scope.date_from == "2026-09-15"
    assert scope.date_to == "2026-09-22"
