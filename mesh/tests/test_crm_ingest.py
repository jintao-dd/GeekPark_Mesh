"""CRM 增量 → T3「硅谷 BD 团队创业者数据库」接入（生成预览前自动拉取）。

覆盖：
- 增量窗口（锚点解耦同步游标、重跑幂等收敛）
- 来源标签、抽取落库、无变动不建来源
- 短行分块（不再 80 行硬截断）
- Take 页面正文进 digest
- status 回报（ok/truncated/no_changes/failed）
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import crm_ingest, db


def _seed_issue(con, slug: str = "test-crm-ingest") -> dict:
    con.execute(
        "INSERT OR REPLACE INTO issues(id,slug,date_start,date_end,period_label,status,draft_json) "
        "VALUES (99001,?, '2026-09-16','2026-09-22','测试','draft','{}')",
        (slug,),
    )
    con.execute("DELETE FROM sources WHERE issue_id=99001")
    con.execute("DELETE FROM items WHERE issue_id=99001")
    con.execute("DELETE FROM crm_sync_state")
    con.execute("DELETE FROM crm_people")
    con.execute("DELETE FROM crm_companies")
    con.execute("DELETE FROM crm_interactions")
    con.execute("DELETE FROM crm_takes")
    con.execute("DELETE FROM crm_page_blocks")
    try:
        con.execute("DELETE FROM crm_cross_anchor")
    except Exception:
        pass
    con.commit()
    crm_ingest.ensure_anchor_schema(con)
    con.commit()
    return dict(con.execute("SELECT * FROM issues WHERE id=99001").fetchone())


def test_incremental_window_only_changed_takes():
    """预览 digest 只吃 Takes，且按 last_edited_time 窗口过滤。"""
    con = db.connect()
    try:
        issue = _seed_issue(con)
        con.execute(
            "INSERT INTO crm_takes(notion_id,name,person_names,verdict,last_edited_time) "
            "VALUES('t-old','旧人','旧人','旧判断','2026-09-19T00:00:00.000Z')"
        )
        con.execute(
            "INSERT INTO crm_takes(notion_id,name,person_names,verdict,last_edited_time) "
            "VALUES('t-new','新人','新人','新判断','2026-09-21T00:00:00.000Z')"
        )
        # People 行即使在窗口内也不进 digest
        con.execute(
            "INSERT INTO crm_people(notion_id,display_name,company_names,headline,last_edited_time) "
            "VALUES('p-new','路人','B','Y','2026-09-21T00:00:00.000Z')"
        )
        con.commit()

        d = crm_ingest.build_digest(con, since_map={"takes": "2026-09-20T00:00:00.000Z"})
        assert d["counts"]["takes"] == 1, d["counts"]
        assert d["counts"].get("people", 0) == 0
        assert "新人" in d["text"] and "旧人" not in d["text"]
        assert "路人" not in d["text"]
        assert issue["slug"] == "test-crm-ingest"
    finally:
        con.close()


def test_digest_skips_people_companies_interactions():
    con = db.connect()
    try:
        _seed_issue(con)
        con.execute(
            "INSERT INTO crm_people(notion_id,display_name,last_edited_time) "
            "VALUES('p1','P','2026-09-21T00:00:00.000Z')"
        )
        con.execute(
            "INSERT INTO crm_companies(notion_id,name,last_edited_time) "
            "VALUES('c1','C','2026-09-21T00:00:00.000Z')"
        )
        con.execute(
            "INSERT INTO crm_interactions(notion_id,title,date_start,last_edited_time) "
            "VALUES('i1','会','2026-09-21','2026-09-21T00:00:00.000Z')"
        )
        con.commit()
        d = crm_ingest.build_digest(
            con, since_map={k: "2026-09-16T00:00:00.000Z" for k in ("takes", "blocks")}
        )
        assert not (d.get("text") or "").strip()
        assert d["counts"]["takes"] == 0
    finally:
        con.close()

def test_ingest_writes_t3_source_with_fixed_label(monkeypatch):
    con = db.connect()
    try:
        issue = _seed_issue(con)
        # 只造 takes，其他表空
        con.execute(
            "INSERT INTO crm_takes(notion_id,name,person_names,verdict,last_edited_time) "
            "VALUES('t1','Yu Su','Yu Su','待见面（9/26）','2026-09-22T03:20:00.000Z')"
        )
        con.commit()
        # 显式 since：本测只验证落库标签，不依赖滚动 lookback
        digest = crm_ingest.build_digest(
            con, since_map={k: "2026-09-16T00:00:00.000Z" for k in crm_ingest._CONSUME_KINDS}
        )
        assert digest["text"]

        # 桩掉 LLM 抽取，验证来源/标签/归属落库
        def _fake_extract(issue_, *, source_id, text):
            return [
                {
                    "zone": 3, "level": "L1", "kind": "fact",
                    "text": "与 Yu Su 待见面（9/26）。",
                    "entities": ["Yu Su"], "roles": ["资源"], "signals": [],
                    "source_label": crm_ingest.SOURCE_LABEL, "pointer": "take: t1", "blocked": 0,
                }
            ]

        monkeypatch.setattr(crm_ingest, "_extract_items", _fake_extract)
        out = crm_ingest.ingest_for_issue(con, issue, digest=digest)
        con.commit()
        assert out["ingested"] is True and out["items"] == 1
        src = con.execute("SELECT * FROM sources WHERE id=?", (out["source_id"],)).fetchone()
        assert src["channel"] == "crm"
        assert src["stype"] == "T3"
        assert src["team"] == "硅谷 BD 团队"
        it = con.execute("SELECT * FROM items WHERE source_id=?", (out["source_id"],)).fetchone()
        assert it["source_label"] == "硅谷 BD 团队创业者数据库"
        assert it["owner_team"] == "硅谷 BD 团队"
        assert it["channel"] == "crm"

        # 同一窗口重复接入：复用同一条 source，不叠加
        out2 = crm_ingest.ingest_for_issue(con, issue, digest=digest)
        con.commit()
        n = con.execute(
            "SELECT COUNT(*) c FROM sources WHERE issue_id=99001 AND channel='crm'"
        ).fetchone()["c"]
        assert n == 1 and out2["source_id"] == out["source_id"]
        assert con.execute(
            "SELECT COUNT(*) c FROM items WHERE issue_id=99001 AND channel='crm'"
        ).fetchone()["c"] == 1
    finally:
        con.close()


def test_new_window_accumulates_and_keeps_previous_items(monkeypatch):
    """回归：新数据到达后再生成预览，上一批 CRM 条目不能被删掉。

    旧实现复用唯一 source 且 _write_items 先删后插，
    窗口收敛后重跑会把 728 条削成 21 条。
    """
    con = db.connect()
    try:
        issue = _seed_issue(con)
        monkeypatch.setattr(
            crm_ingest, "_extract_items",
            lambda issue_, *, source_id, text: [
                {"zone": 3, "level": "L1", "kind": "fact", "text": "x",
                 "entities": [], "roles": [], "signals": [],
                 "source_label": crm_ingest.SOURCE_LABEL, "pointer": "", "blocked": 0}
            ],
        )
        # 窗口 1：4 条
        d1 = {"text": "w1", "counts": {}, "since": {"people": "2026-09-16T00:00:00.000Z"},
              "until": "2026-09-20T00:00:00.000Z", "chunks": 4}
        d1["text"] = "【Notion CRM 增量】\n" + "\n".join(f"- 行{i}" for i in range(4))
        crm_ingest.ingest_for_issue(con, issue, digest=d1, items=[
            {"zone": 3, "level": "L1", "kind": "fact", "text": "x",
             "entities": [], "roles": [], "signals": [],
             "source_label": crm_ingest.SOURCE_LABEL, "pointer": "", "blocked": 0} for _ in range(4)
        ])
        con.commit()
        # 窗口 2：3 条（模拟新增数据）
        d2 = {"text": "w2", "counts": {}, "since": {"people": "2026-09-20T00:00:00.000Z"},
              "until": "2026-09-23T00:00:00.000Z", "chunks": 3}
        d2["text"] = "【Notion CRM 增量】\n" + "\n".join(f"- 新{i}" for i in range(3))
        crm_ingest.ingest_for_issue(con, issue, digest=d2, items=[
            {"zone": 3, "level": "L1", "kind": "fact", "text": "x",
             "entities": [], "roles": [], "signals": [],
             "source_label": crm_ingest.SOURCE_LABEL, "pointer": "", "blocked": 0} for _ in range(3)
        ])
        con.commit()
        assert con.execute(
            "SELECT COUNT(*) c FROM sources WHERE issue_id=99001 AND channel='crm'"
        ).fetchone()["c"] == 2, "两个窗口应有两条 source"
        assert con.execute(
            "SELECT COUNT(*) c FROM items WHERE issue_id=99001 AND channel='crm'"
        ).fetchone()["c"] == 7, "两批条目应累积"

        # 窗口 2 重跑：只替换窗口 2，窗口 1 的 4 条不动
        crm_ingest.ingest_for_issue(con, issue, digest=d2, items=[
            {"zone": 3, "level": "L1", "kind": "fact", "text": "x",
             "entities": [], "roles": [], "signals": [],
             "source_label": crm_ingest.SOURCE_LABEL, "pointer": "", "blocked": 0} for _ in range(3)
        ])
        con.commit()
        assert con.execute(
            "SELECT COUNT(*) c FROM items WHERE issue_id=99001 AND channel='crm'"
        ).fetchone()["c"] == 7, "重跑窗口不应波及上一批"
    finally:
        con.close()


def test_no_changes_makes_no_source(monkeypatch):
    con = db.connect()
    try:
        issue = _seed_issue(con)
        monkeypatch.setenv("MESH_CRM_PREVIEW_INGEST", "1")
        digest = {"text": "", "counts": {"people": 0}, "since": {}, "until": "x"}
        out = crm_ingest.ingest_for_issue(con, issue, digest=digest)
        assert out["ingested"] is False and out["reason"] == "no_changes"
        n = con.execute(
            "SELECT COUNT(*) c FROM sources WHERE issue_id=99001 AND channel='crm'"
        ).fetchone()["c"]
        assert n == 0
    finally:
        con.close()


def test_disabled_env_short_circuits(monkeypatch):
    monkeypatch.setenv("MESH_CRM_PREVIEW_INGEST", "0")
    out = crm_ingest.maybe_ingest_for_issue("test-crm-ingest")
    assert out["ingested"] is False and out["reason"] == "disabled"
    assert out["status"] == "disabled"


# ---------------------------------------------------------------- 锚点


def test_window_uses_lookback_not_sync_cursor(monkeypatch):
    """首次接入：窗口起点 = now − lookback_days，与同步游标、date_start 解耦。"""
    con = db.connect()
    try:
        issue = _seed_issue(con)
        monkeypatch.setenv("MESH_CRM_CROSS_LOOKBACK_DAYS", "5")
        # 同步游标推到很晚，模拟「别人手动同步过」
        con.execute(
            "INSERT INTO crm_sync_state(kind,cursor_last_edited) "
            "VALUES('takes','2026-09-23T00:00:00.000Z')"
        )
        con.commit()
        w = crm_ingest.resolve_window(con, issue)
        floor = crm_ingest.lookback_since(days=5)
        assert w["takes"] == floor, w
        assert w["blocks"] == floor, w
        # 仍是 2026-09-16 的 date_start，但地板不再用它
        assert issue["date_start"] == "2026-09-16"
        assert w["takes"] != "2026-09-16T00:00:00.000Z"
        assert w["takes"] != "2026-09-23T00:00:00.000Z"
        assert "people" not in w
    finally:
        con.close()

def test_lookback_days_clamped(monkeypatch):
    monkeypatch.setenv("MESH_CRM_CROSS_LOOKBACK_DAYS", "0")
    assert crm_ingest.lookback_days() == 1
    monkeypatch.setenv("MESH_CRM_CROSS_LOOKBACK_DAYS", "999")
    assert crm_ingest.lookback_days() == 90
    monkeypatch.delenv("MESH_CRM_CROSS_LOOKBACK_DAYS", raising=False)
    assert crm_ingest.lookback_days() == 7


def test_bare_sync_does_not_eat_window(monkeypatch):
    """裸同步推高 crm_sync_state，窗口与「是否会接入」都不受影响。"""
    con = db.connect()
    try:
        issue = _seed_issue(con)
        # 固定时间线：覆盖种子 takes（09-20），与真实「今天」解耦
        monkeypatch.setenv("MESH_CRM_CROSS_LOOKBACK_DAYS", "30")
        con.execute(
            "INSERT INTO crm_takes(notion_id,name,person_names,verdict,last_edited_time) "
            "VALUES('t1','Yu Su','Yu Su','v','2026-09-20T00:00:00.000Z')"
        )
        con.commit()
        w1 = crm_ingest.resolve_window(con, issue)
        d1 = crm_ingest.build_digest(con, since_map=w1)
        assert d1["counts"]["takes"] == 1

        # 模拟一次裸同步把游标推到最新
        con.execute(
            "INSERT OR REPLACE INTO crm_sync_state(kind,cursor_last_edited) "
            "VALUES('takes','2026-09-23T05:23:00.000Z')"
        )
        con.commit()
        w2 = crm_ingest.resolve_window(con, issue)
        d2 = crm_ingest.build_digest(con, since_map=w2)
        assert w2 == w1, (w1, w2)
        assert d2["counts"]["takes"] == 1, "裸同步后仍应能捞到本期增量"
    finally:
        con.close()


def test_anchor_advances_only_after_consume_and_rerun_is_idempotent(monkeypatch):
    """消费成功后锚点推进；重跑沿用同一锚点，不回溯放大窗口。"""
    con = db.connect()
    try:
        issue = _seed_issue(con)
        con.execute(
            "INSERT INTO crm_takes(notion_id,name,person_names,verdict,last_edited_time) "
            "VALUES('t1','Yu Su','Yu Su','v','2026-09-20T00:00:00.000Z')"
        )
        con.commit()
        monkeypatch.setattr(
            crm_ingest, "_extract_items",
            lambda issue_, *, source_id, text: [
                {"zone": 3, "level": "L1", "kind": "fact", "text": "x",
                 "entities": [], "roles": [], "signals": [],
                 "source_label": crm_ingest.SOURCE_LABEL, "pointer": "", "blocked": 0}
            ],
        )
        monkeypatch.setenv("MESH_CRM_CROSS_LOOKBACK_DAYS", "14")
        w0 = crm_ingest.resolve_window(con, issue)
        assert w0["takes"] == crm_ingest.lookback_since(days=14)

        d = crm_ingest.build_digest(con, since_map=w0)
        crm_ingest.ingest_for_issue(con, issue, digest=d)
        con.commit()

        w1 = crm_ingest.resolve_window(con, issue)
        assert w1["takes"] == d["until"], "消费成功应推进锚点"
        # 重跑：锚点不再回到 lookback 地板（旧 min() 行为会永久钉在最早那天）
        assert w1["takes"] > w0["takes"]
        assert w1["blocks"] > w0["blocks"], "正文锚点也要推进"
        d2 = crm_ingest.build_digest(con, since_map=w1)
        assert d2["counts"]["takes"] == 0, "同一窗口不应被重复消费"
    finally:
        con.close()


# ---------------------------------------------------------------- 分块


def _digest_with_kinds(n_per_kind: int) -> str:
    parts = ["【Notion CRM 增量 · 创业者数据库】", "增量窗口：x ~ y"]
    for i in range(n_per_kind):
        # 短行（<80 字符），正是会被 aggregator 拆段器丢掉的那种
        parts.append(f"- 姓名：人{i}｜公司：公司{i}｜职位：CEO｜城市：SF｜最近接触：2026-09-{i % 28 + 1:02d}")
    return "\n".join(parts)


def test_split_digest_chunks_keeps_short_lines_and_header():
    text = _digest_with_kinds(120)
    chunks = crm_ingest.split_digest_chunks(text)
    assert len(chunks) > 1, "120 行应被切成多块"
    # 所有原始行都要出现在某一块里，一行都不能丢
    all_lines = [ln for c in chunks for ln in c.splitlines() if ln.startswith("- ")]
    assert len(all_lines) == 120, len(all_lines)
    # 每块都带 header，保证抽取有窗口上下文
    for c in chunks:
        assert "Notion CRM 增量" in c
        assert "增量窗口" in c


def test_split_digest_chunks_respects_char_cap():
    text = _digest_with_kinds(200)
    chunks = crm_ingest.split_digest_chunks(text)
    # 字符上限留出 header 余量
    for c in chunks:
        assert len(c) <= crm_ingest._CHUNK_CHARS + 400, len(c)


def test_extract_all_chunks_calls_llm_per_chunk(monkeypatch):
    """分块抽取：每块调一次，且合并后的条目数 = 各块之和。"""
    seen: list[str] = []

    def _fake(issue_, *, source_id, text):
        seen.append(text)
        return [
            {"zone": 3, "level": "L1", "kind": "fact", "text": "t",
             "entities": [], "roles": [], "signals": [],
             "source_label": crm_ingest.SOURCE_LABEL, "pointer": "", "blocked": 0}
        ]

    monkeypatch.setattr(crm_ingest, "_extract_items", _fake)
    items, n_chunks = crm_ingest.extract_all_chunks(
        {"date_start": "2026-09-16", "date_end": "2026-09-22", "period_label": "x"},
        text=_digest_with_kinds(120),
    )
    assert n_chunks == len(seen) and n_chunks > 1
    assert len(items) == n_chunks


def test_extract_all_chunks_survives_one_bad_chunk(monkeypatch):
    """单块失败只跳过该块，不拖垮整次接入。"""
    calls = {"n": 0}

    def _flaky(issue_, *, source_id, text):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("boom")
        return [
            {"zone": 3, "level": "L1", "kind": "fact", "text": "t",
             "entities": [], "roles": [], "signals": [],
             "source_label": crm_ingest.SOURCE_LABEL, "pointer": "", "blocked": 0}
        ]

    monkeypatch.setattr(crm_ingest, "_extract_items", _flaky)
    items, n_chunks = crm_ingest.extract_all_chunks(
        {"date_start": "2026-09-16", "date_end": "2026-09-22", "period_label": "x"},
        text=_digest_with_kinds(160),
    )
    assert n_chunks >= 3
    assert len(items) == n_chunks - 1, "只有坏的那块被跳过"


def test_extract_all_chunks_parallel_runs_all_chunks(monkeypatch):
    """并行路径：所有分块都要被跑到（结果顺序不保证，但条数要对）。"""
    seen: list[str] = []
    import threading

    lock = threading.Lock()

    def _fake(issue_, *, source_id, text):
        with lock:
            seen.append(text)
        return [
            {"zone": 3, "level": "L1", "kind": "fact", "text": "t",
             "entities": [], "roles": [], "signals": [],
             "source_label": crm_ingest.SOURCE_LABEL, "pointer": "", "blocked": 0}
        ]

    monkeypatch.setattr(crm_ingest, "_extract_items", _fake)
    monkeypatch.setenv("MESH_CRM_CHUNK_WORKERS", "4")
    items, n_chunks = crm_ingest.extract_all_chunks(
        {"date_start": "2026-09-16", "date_end": "2026-09-22", "period_label": "x"},
        text=_digest_with_kinds(300),
    )
    assert n_chunks == len(seen) and n_chunks > 4
    assert len(items) == n_chunks


def test_chunks_are_capped(monkeypatch):
    """异常超大窗口：分块数被 _MAX_CHUNKS 兜住，不把 LLM 打爆。"""
    monkeypatch.setattr(crm_ingest, "_MAX_CHUNKS", 3)
    monkeypatch.setattr(
        crm_ingest, "_extract_items",
        lambda issue_, *, source_id, text: [
            {"zone": 3, "level": "L1", "kind": "fact", "text": "t",
             "entities": [], "roles": [], "signals": [],
             "source_label": crm_ingest.SOURCE_LABEL, "pointer": "", "blocked": 0}
        ],
    )
    items, n_chunks = crm_ingest.extract_all_chunks(
        {"date_start": "2026-09-16", "date_end": "2026-09-22", "period_label": "x"},
        text=_digest_with_kinds(300),
    )
    assert n_chunks == 3
    assert len(items) == 3


def test_no_hard_row_cap_for_short_rows():
    """回归：旧的 _CAP_PER_KIND=80 会静默丢掉大量行；Takes 进刊不再截断。"""
    con = db.connect()
    try:
        _seed_issue(con)
        for i in range(150):
            con.execute(
                "INSERT INTO crm_takes(notion_id,name,person_names,verdict,last_edited_time) "
                "VALUES(?,?,?,?,?)",
                (f"t{i}", f"人{i}", f"人{i}", f"判断{i}", "2026-09-20T00:00:00.000Z"),
            )
        con.commit()
        d = crm_ingest.build_digest(con, since_map={"takes": "2026-09-16T00:00:00.000Z", "blocks": "2026-09-16T00:00:00.000Z"})
        assert d["counts"]["takes"] == 150
        assert not d["truncated"], d["truncated"]
        assert d["text"].count("- 对象：") == 150
    finally:
        con.close()


# ---------------------------------------------------------------- 正文（详细沟通记录）


def test_timeline_blocks_enter_digest():
    """Take 页面正文（逐次沟通/跟进记录 Log）必须进交叉面。"""
    con = db.connect()
    try:
        issue = _seed_issue(con)
        con.execute(
            "INSERT INTO crm_takes(notion_id,name,person_names,verdict,last_edited_time) "
            "VALUES('take-1','Brad (Bodi) Yuan','Brad (Bodi) Yuan','专访完成','2026-09-22T00:00:00.000Z')"
        )
        for i, (bt, tx) in enumerate(
            [
                ("paragraph", "2026-08-24 · GeekPark's offers / next steps"),
                ("table_row", "09-22（当前） | 发布（中+英）+ BD三线"),
            ]
        ):
            con.execute(
                "INSERT INTO crm_page_blocks"
                "(notion_id,owner_kind,block_id,parent_block_id,ord,block_type,text,"
                "page_last_edited,synced_at) VALUES(?,?,?,?,?,?,?,?,?)",
                ("take-1", "takes", f"b{i}", "", i, bt, tx, "2026-09-22T00:00:00.000Z", ""),
            )
        con.commit()

        d = crm_ingest.build_digest(con, since_map={"blocks": "2026-09-16T00:00:00.000Z"})
        assert d["counts"]["blocks"] == 1
        assert d["timeline"]["included"] == 1
        assert "详细沟通记录" in d["text"]
        assert "Brad (Bodi) Yuan" in d["text"]
        assert "发布（中+英）+ BD三线" in d["text"], "跟进记录 Log 表行不能丢"
        assert issue["id"] == 99001
    finally:
        con.close()


def test_timeline_respects_page_window():
    """页面未在本期窗口内更新时，正文不重复进 digest。"""
    con = db.connect()
    try:
        _seed_issue(con)
        con.execute(
            "INSERT INTO crm_page_blocks"
            "(notion_id,owner_kind,block_id,parent_block_id,ord,block_type,text,"
            "page_last_edited,synced_at) VALUES(?,?,?,?,?,?,?,?,?)",
            ("take-old", "takes", "b0", "", 0, "paragraph", "旧内容",
             "2026-09-01T00:00:00.000Z", ""),
        )
        con.commit()
        d = crm_ingest.build_digest(con, since_map={"blocks": "2026-09-16T00:00:00.000Z"})
        assert d["counts"]["blocks"] == 0
        assert "旧内容" not in d["text"]
    finally:
        con.close()


def test_anchor_covers_blocks_kind():
    """回归：blocks 必须在消费锚点里，否则每期都会重抽全部页面正文。"""
    con = db.connect()
    try:
        issue = _seed_issue(con)
        assert "blocks" in crm_ingest._CONSUME_KINDS
        w = crm_ingest.resolve_window(con, issue)
        assert "blocks" in w, w
        crm_ingest.commit_anchors(con, issue["id"], "2026-09-23T00:00:00.000Z")
        con.commit()
        assert crm_ingest._load_anchors(con, issue["id"]).get("blocks") == "2026-09-23T00:00:00.000Z"
    finally:
        con.close()


def test_pipeline_skips_crm_sources_even_on_reextract():
    """回归：pipeline 不能整份重抽 CRM source。

    一条 CRM source 可能承载整个窗口的几百条 items，而 pipeline 是
    「DELETE FROM items WHERE source_id 后重插」，整份重抽会把分块成果抹掉。
    故无论 extracted 标记与 reextract 参数如何，都必须跳过。
    """
    import inspect

    from app import pipeline

    src = inspect.getsource(pipeline)
    assert '"crm"' in src and "CRM 交叉已分块接入" in src, "pipeline 缺少 CRM source 跳过逻辑"
    # 跳过判断必须在 DELETE FROM items 之前
    i_skip = src.find('== "crm"')
    i_del = src.find("DELETE FROM items WHERE source_id=?")
    assert 0 < i_skip < i_del, (i_skip, i_del)


def test_delete_issue_clears_crm_anchor():
    """删除一期时锚点也要清掉，避免 issue_id 复用后窗口错乱。"""
    import inspect

    from app import db as db_mod

    src = inspect.getsource(db_mod.delete_issue)
    assert "crm_cross_anchor" in src, "delete_issue 未清理 crm_cross_anchor"


def test_status_reported_for_no_changes(monkeypatch):
    """无变更时 status 必须是显式的 no_changes（以前是静默的）。"""
    con = db.connect()
    try:
        _seed_issue(con)
    finally:
        con.close()

    monkeypatch.setenv("MESH_CRM_PREVIEW_INGEST", "1")
    monkeypatch.setattr(
        crm_ingest, "sync_then_build",
        lambda con=None, issue=None: {"ok": True, "text": "", "counts": {"people": 0}},
    )
    out = crm_ingest.maybe_ingest_for_issue("test-crm-ingest")
    assert out["status"] == "no_changes"
    assert out["ingested"] is False
    assert "window" in out
