"""全量数据 MCP 端到端多维分析集成测试（基于 v1_seed 双工作台完整夹具）。

验证外部智能体可独立于应用内置分析能力，通过 MCP 完整调用：
- 跨工作台学生主数据、学号别名、行政班/教学班在籍记录与显式跨域关联（get_students_dataset）
- 扁平化原始成绩事实，精确保留缺考 NULL（is_absent=True）与真实 0 分（get_scores_dataset）
- 作业批次、逐人例外明细、统计排除标记及隐式已交展开（get_homework_dataset）
- 成长档案与多指标干预目标/基线（get_notes_and_interventions_dataset）
- 官方全年级班级均分、名次段、教学质量分析表与阈值（get_official_benchmarks_dataset）
- 自由只读多表 JOIN + 窗口函数 + JSON 展开分析（execute_readonly_sql）
- 真正的物理只读：全部调用后 chat_session 零写入
"""

from __future__ import annotations

import json
import os
import sys
from datetime import date

import pytest

STRONG_TOKEN = "e" * 48
EXAM_E1 = "2025期中"


def _auth_headers():
    return {
        "Authorization": "Bearer " + STRONG_TOKEN,
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "Host": "localhost:8000",
    }


def _call(client, name, arguments=None) -> dict:
    resp = client.post(
        "/mcp/",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments or {}},
        },
        headers=_auth_headers(),
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["result"]


def _payload(client, name, arguments=None) -> dict:
    res = _call(client, name, arguments)
    assert res.get("isError") is not True, res
    return json.loads(res["content"][0]["text"])


@pytest.fixture(scope="module")
def rich_mcp_client(v1_seed):
    """在 v1_seed 基础上补齐作业、成长/干预档案、官方均分/名次段/教学质量表，供全维度验证。"""
    from app.db import workspace_models as wm
    from app.db.models import SessionLocal

    db = SessionLocal()
    try:
        # 1. 作业批次（甲乙丙应交；乙缺交，丙请假，甲隐式已交；丙列入统计排除）
        hw_assign = wm.HomeworkAssignment(
            data_domain="homeroom",
            class_ref_id=v1_seed.h6_id,
            academic_year_id=v1_seed.ay_id,
            subject="物理",
            homework_type="每日练习",
            assigned_date=date(2025, 11, 1),
            due_date=date(2025, 11, 2),
            batch_token="mcp-test-batch-1",
            expected_members_json=json.dumps([v1_seed.jia_h_id, v1_seed.yi_h_id, v1_seed.bing_h_id]),
            status="active",
        )
        db.add(hw_assign)
        db.flush()
        db.add_all([
            wm.HomeworkSubmission(
                assignment_id=hw_assign.id,
                person_id=v1_seed.yi_h_id,
                submission_status="missing",
                evaluation="未交",
            ),
            wm.HomeworkSubmission(
                assignment_id=hw_assign.id,
                person_id=v1_seed.bing_h_id,
                submission_status="excused",
                evaluation="病假",
            ),
            wm.HomeworkStatsExclusion(
                data_domain="homeroom",
                class_ref_id=v1_seed.h6_id,
                identity_id=v1_seed.bing_h_id,
            ),
        ])

        # 2. 成长档案 + 结构化干预与多指标目标
        note = wm.WsStudentNote(
            data_domain="homeroom",
            person_id=v1_seed.yi_h_id,
            date=date(2025, 11, 10),
            category="谈话",
            content="期中后针对数学与物理错题整理进行面谈。",
            follow_up="两周后抽查错题本",
            follow_up_done=0,
            problem="物理力学大题失分多",
            subject_scope="物理",
            measures="每周完成 2 道专题精练",
            target_metric="subject:物理",
            baseline_value={"value": 84.0, "exam_name": EXAM_E1},
            start_date=date(2025, 11, 10),
            review_date=date(2025, 11, 24),
            status="open",
        )
        db.add(note)
        db.flush()
        db.add(
            wm.WsInterventionTarget(
                note_id=note.id,
                metric="subject:物理",
                baseline_value={"value": 84.0, "unit": "raw"},
                status="open",
            )
        )

        # 3. 官方全年级班级均分表 + 名次段表 + 教学质量表
        db.add(
            wm.WorkspaceClassAverage(
                data_domain="homeroom",
                academic_year_id=v1_seed.ay_id,
                exam_name=EXAM_E1,
                exam_date=date(2025, 11, 6),
                grade=2,
                class_type="平行",
                class_num=6,
                teacher_name="测试班主任",
                subject_averages={"语文": 82.5, "物理": 80.7, "化学": 0},
                total_averages={"主三门": 239.3},
            )
        )
        db.add(
            wm.WorkspaceRankBand(
                data_domain="homeroom",
                academic_year_id=v1_seed.ay_id,
                exam_name=EXAM_E1,
                exam_date=date(2025, 11, 6),
                grade=2,
                total_type="主三门",
                class_num=6,
                teacher_name="测试班主任",
                bands=[{"label": "前50", "lo": 1, "hi": 50, "count": 4}],
            )
        )
        t_exam = wm.TeachingExamScope(
            academic_year_id=v1_seed.ay_id,
            grade=2,
            subject="物理",
            exam_name=EXAM_E1,
            exam_date=date(2025, 11, 6),
            class_snapshot=[{"label": "T6"}],
            aggregates=[{"scope": "grade", "avg": 81.2}],
        )
        db.add(t_exam)
        db.flush()
        db.add(
            wm.TeachingClassQuality(
                exam_id=t_exam.id,
                class_kind="teaching",
                class_label="T6",
                metrics={"avg": 88.0, "pass_rate": 1.0},
                source={"file": "synthetic.xlsx"},
            )
        )
        db.commit()
    finally:
        db.close()

    keys = ("MCP_ENABLED", "MCP_BEARER_TOKEN", "MCP_ALLOWED_HOSTS", "MCP_ALLOWED_ORIGINS")
    original = {k: os.environ.get(k) for k in keys}
    os.environ["MCP_ENABLED"] = "true"
    os.environ["MCP_BEARER_TOKEN"] = STRONG_TOKEN
    os.environ.pop("MCP_ALLOWED_HOSTS", None)
    os.environ.pop("MCP_ALLOWED_ORIGINS", None)
    for mod in list(sys.modules):
        if mod in ("app.main", "app.mcp_server", "app.mcp") or mod.startswith("app.mcp."):
            del sys.modules[mod]

    try:
        import app.main  # noqa: F401
        from fastapi.testclient import TestClient

        with TestClient(app.main.app, base_url="http://localhost:8000") as client:
            yield client
    finally:
        for k, v in original.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        for mod in list(sys.modules):
            if mod == "app.main" or mod == "app.mcp_server" or mod.startswith("app.mcp."):
                del sys.modules[mod]


def test_catalog_and_students_cross_domain_visibility(rich_mcp_client, v1_seed):
    catalog = _payload(rich_mcp_client, "get_data_catalog")
    assert catalog["dimensions"]["academic_years"]
    assert len(catalog["dimensions"]["homeroom_teaching_links"]) == 1
    assert "物理" in catalog["dimensions"]["subjects"]
    assert "主三门" in catalog["dimensions"]["total_types"]

    # 默认同时返回 homeroom 与 teaching 全部学生，且附带显式跨域关联而不错误合并同名戊
    students_res = _payload(rich_mcp_client, "get_students_dataset")
    by_id = {s["person_id"]: s for s in students_res["students"]}
    assert {v1_seed.jia_h_id, v1_seed.jia_t_id, v1_seed.wu_t_id}.issubset(by_id.keys())
    # 甲的 homeroom 身份显式关联到 teaching 身份，且别名完整保留
    jia_h = by_id[v1_seed.jia_h_id]
    assert any(lk["counterpart_person_id"] == v1_seed.jia_t_id for lk in jia_h["cross_domain_links"])
    assert any(a["alias_value"] == "2025H6-01" for a in jia_h["aliases"])
    # 同名「秦甲」的戊（teaching）无任何跨域关联
    assert by_id[v1_seed.wu_t_id]["cross_domain_links"] == []


def test_scores_dataset_preserves_absent_null_and_both_domains(rich_mcp_client, v1_seed):
    # 全量拉取（跨两域 + 含缺考）
    all_scores = _payload(rich_mcp_client, "get_scores_dataset", {"exam_names": [EXAM_E1]})
    domains_seen = {r["data_domain"] for r in all_scores["rows"]}
    assert domains_seen == {"homeroom", "teaching"}

    # 丁在 teaching 域物理缺考：score=None 且 is_absent=True
    ding_rows = [r for r in all_scores["rows"] if r["person_id"] == v1_seed.ding_t_id]
    assert len(ding_rows) == 1
    assert ding_rows[0]["score"] is None
    assert ding_rows[0]["is_absent"] is True

    # include_absent=False 时自动排除缺考行
    present_only = _payload(
        rich_mcp_client,
        "get_scores_dataset",
        {"data_domain": "teaching", "subjects": ["物理"], "include_absent": False},
    )
    assert all(r["score"] is not None and r["is_absent"] is False for r in present_only["rows"])
    assert v1_seed.ding_t_id not in {r["person_id"] for r in present_only["rows"]}


def test_homework_dataset_explicit_and_expanded_implicit_submitted(rich_mcp_client, v1_seed):
    compact = _payload(rich_mcp_client, "get_homework_dataset", {"subjects": ["物理"]})
    assert compact["assignment_count"] == 1
    assert compact["assignments"][0]["expected_count"] == 3
    # 紧凑模式下只返回 2 条显式例外（乙缺交、丙请假）
    assert compact["submission_count"] == 2

    expanded = _payload(
        rich_mcp_client,
        "get_homework_dataset",
        {"subjects": ["物理"], "expand_implicit_submitted": True},
    )
    assert expanded["submission_count"] == 3
    by_pid = {s["person_id"]: s for s in expanded["submissions"]}
    assert by_pid[v1_seed.jia_h_id]["submission_status"] == "submitted"
    assert by_pid[v1_seed.jia_h_id]["is_implicit"] is True
    assert by_pid[v1_seed.yi_h_id]["submission_status"] == "missing"
    assert by_pid[v1_seed.yi_h_id]["is_implicit"] is False
    assert by_pid[v1_seed.bing_h_id]["submission_status"] == "excused"
    assert by_pid[v1_seed.bing_h_id]["is_stats_excluded"] is True


def test_notes_interventions_and_official_benchmarks_datasets(rich_mcp_client, v1_seed):
    notes_res = _payload(
        rich_mcp_client,
        "get_notes_and_interventions_dataset",
        {"only_interventions": True, "status": "open"},
    )
    assert notes_res["total_count"] == 1
    note = notes_res["notes"][0]
    assert note["person_id"] == v1_seed.yi_h_id
    assert note["is_intervention"] is True
    assert note["baseline_value"]["value"] == 84.0
    assert len(note["targets"]) == 1
    assert note["targets"][0]["metric"] == "subject:物理"

    bench = _payload(rich_mcp_client, "get_official_benchmarks_dataset", {"exam_name": EXAM_E1})
    assert len(bench["class_averages"]) == 1
    assert bench["class_averages"][0]["subject_averages"]["化学"] == 0
    assert len(bench["rank_bands"]) == 1
    assert bench["rank_bands"][0]["bands"][0]["count"] == 4
    assert len(bench["teaching_quality"]) == 1
    assert bench["teaching_quality"][0]["class_qualities"][0]["metrics"]["avg"] == 88.0


def test_multidimensional_analytical_sql_and_zero_db_writes(rich_mcp_client, v1_seed):
    """验证外部智能体可自由组合跨工作台成绩 + 作业 JSON 展开 + 干预记录做独立多维 SQL 分析，且零落库写入。"""
    from app.db.models import SessionLocal
    from app.db.workspace_models import ChatSession

    db = SessionLocal()
    try:
        before_sessions = db.query(ChatSession).count()
    finally:
        db.close()

    sql = """
    WITH hw AS (
        SELECT
            CAST(je.value AS INTEGER) AS person_id,
            COUNT(*) AS expected_hw,
            SUM(CASE WHEN hs.submission_status = 'missing' THEN 1 ELSE 0 END) AS missing_hw
        FROM homework_assignment ha
        JOIN json_each(ha.expected_members_json) je
        LEFT JOIN homework_submission hs
            ON hs.assignment_id = ha.id AND hs.person_id = CAST(je.value AS INTEGER)
        WHERE ha.status = 'active'
        GROUP BY CAST(je.value AS INTEGER)
    )
    SELECT
        ls.homeroom_identity_id,
        sh.display_name AS student_name,
        sf_total.score AS main3_total,
        sf_t.score AS teaching_physics,
        COALESCE(hw.expected_hw, 0) AS expected_hw,
        COALESCE(hw.missing_hw, 0) AS missing_hw,
        (SELECT COUNT(*) FROM ws_student_note n WHERE n.person_id = ls.homeroom_identity_id AND n.status = 'open') AS open_interventions,
        RANK() OVER (ORDER BY sf_total.score DESC) AS linked_rank
    FROM linked_student ls
    JOIN homeroom_teaching_link htl ON htl.id = ls.link_id AND htl.status = 'active'
    JOIN ws_student_identity sh ON sh.id = ls.homeroom_identity_id
    LEFT JOIN score_fact sf_total
        ON sf_total.identity_id = ls.homeroom_identity_id
       AND sf_total.data_domain = 'homeroom'
       AND sf_total.total_type = '主三门'
       AND sf_total.exam_name = :exam_name
    LEFT JOIN score_fact sf_t
        ON sf_t.identity_id = ls.teaching_identity_id
       AND sf_t.data_domain = 'teaching'
       AND sf_t.subject = htl.subject
       AND sf_t.exam_name = :exam_name
    LEFT JOIN hw ON hw.person_id = ls.homeroom_identity_id
    ORDER BY linked_rank, ls.homeroom_identity_id
    """
    res = _payload(
        rich_mcp_client,
        "execute_readonly_sql",
        {"sql": sql, "params": {"exam_name": EXAM_E1}},
    )
    assert res["row_count"] == 2
    assert res["rows"][0]["homeroom_identity_id"] == v1_seed.jia_h_id
    assert res["rows"][0]["main3_total"] == 275.0
    assert res["rows"][0]["teaching_physics"] == 91.0
    assert res["rows"][0]["missing_hw"] == 0
    assert res["rows"][0]["open_interventions"] == 0
    assert res["rows"][0]["linked_rank"] == 1

    assert res["rows"][1]["homeroom_identity_id"] == v1_seed.yi_h_id
    assert res["rows"][1]["teaching_physics"] == 85.0
    assert res["rows"][1]["missing_hw"] == 1
    assert res["rows"][1]["open_interventions"] == 1
    assert res["rows"][1]["linked_rank"] == 2

    # 真正的 100% 物理只读：chat_session 零新增
    db = SessionLocal()
    try:
        after_sessions = db.query(ChatSession).count()
    finally:
        db.close()
    assert after_sessions == before_sessions


def test_single_domain_isolation_both_directions_for_parent_and_exclusive_tables(
    rich_mcp_client, v1_seed, monkeypatch
):
    """P1 回归：单域模式（homeroom / teaching 双向）必须通过父表归属过滤无 data_domain 列子表，
    隐藏另一域专属表、跨域关联表及未归类表，且目录计数、样本行与 query_table 规则完全一致。"""
    import sqlite3

    from app.db import workspace_models as wm
    from app.db.models import SessionLocal
    from app.mcp.config import resolve_db_path

    db = SessionLocal()
    try:
        # 补齐 teaching 域作业与提交、teaching 域干预与目标、以及两域独立考试事件
        t_hw = wm.HomeworkAssignment(
            data_domain="teaching",
            class_ref_id=v1_seed.t6_id,
            academic_year_id=v1_seed.ay_id,
            subject="物理",
            homework_type="教学实验",
            assigned_date=date(2025, 11, 3),
            batch_token="mcp-teaching-isolation-batch",
            expected_members_json=json.dumps([v1_seed.jia_t_id, v1_seed.yi_t_id]),
            status="active",
        )
        db.add(t_hw)
        db.flush()
        db.add(
            wm.HomeworkSubmission(
                assignment_id=t_hw.id,
                person_id=v1_seed.yi_t_id,
                submission_status="missing",
                evaluation="TEACHING_ONLY_EVAL",
            )
        )
        t_note = wm.WsStudentNote(
            data_domain="teaching",
            person_id=v1_seed.yi_t_id,
            date=date(2025, 11, 11),
            category="观察",
            content="TEACHING_ONLY_NOTE",
            status="open",
        )
        db.add(t_note)
        db.flush()
        db.add(
            wm.WsInterventionTarget(
                note_id=t_note.id,
                metric="subject:物理_teaching_only",
                baseline_value={"value": 85.0},
                status="open",
            )
        )
        db.commit()
    finally:
        db.close()

    # 额外建一张无法确认域归属的自定义表，验证单域下 fail-closed 隐藏
    db_path = resolve_db_path()
    rw = sqlite3.connect(db_path)
    try:
        rw.execute("CREATE TABLE IF NOT EXISTS unscoped_custom_table (id INTEGER PRIMARY KEY, val TEXT)")
        rw.execute("DELETE FROM unscoped_custom_table")
        rw.execute("INSERT INTO unscoped_custom_table (val) VALUES ('secret')")
        rw.commit()
    finally:
        rw.close()

    try:
        # ── 方向一：MCP_ALLOWED_DOMAINS=homeroom ──
        monkeypatch.setenv("MCP_ALLOWED_DOMAINS", "homeroom")

        cat_h = _payload(rich_mcp_client, "get_data_catalog")
        h_tables = {t["name"]: t for t in cat_h["tables"]}
        for forbidden in (
            "teaching_class",
            "teaching_class_member",
            "teaching_exam_scope",
            "teaching_class_quality",
            "teaching_comparison_roster",
            "homeroom_teaching_link",
            "linked_student",
            "unscoped_custom_table",
        ):
            assert forbidden not in h_tables, f"homeroom 单域不应暴露 {forbidden}"
        # 明确共享表保留，班主任专属表保留
        assert "academic_year" in h_tables and "enrollment" in h_tables

        # homework_submission / ws_intervention_target：目录计数、样本行与 query_table 一致且零 teaching 泄露
        q_sub_h = _payload(rich_mcp_client, "query_table", {"table": "homework_submission"})
        assert q_sub_h["total_count"] == h_tables["homework_submission"]["row_count"]
        assert all(r["evaluation"] != "TEACHING_ONLY_EVAL" for r in q_sub_h["rows"])

        desc_h = _payload(
            rich_mcp_client,
            "describe_schema",
            {"tables": ["homework_submission", "ws_intervention_target"], "include_samples": True, "sample_limit": 10},
        )
        desc_h_map = {t["name"]: t for t in desc_h["tables"]}
        assert desc_h_map["homework_submission"]["row_count"] == q_sub_h["total_count"]
        assert all(r["evaluation"] != "TEACHING_ONLY_EVAL" for r in desc_h_map["homework_submission"]["sample_rows"])
        assert all(
            r["metric"] != "subject:物理_teaching_only"
            for r in desc_h_map["ws_intervention_target"]["sample_rows"]
        )

        # 直接查被隐藏表返回 table_not_accessible
        for denied_tbl in ("teaching_class_member", "linked_student", "unscoped_custom_table"):
            res_denied = _call(rich_mcp_client, "query_table", {"table": denied_tbl})
            assert res_denied["isError"] is True
            assert json.loads(res_denied["content"][0]["text"])["error"] == "table_not_accessible"

        # homeroom 单域下结构化数据集工具照常工作（不触发 authorizer 拦截）
        assert _payload(rich_mcp_client, "get_scores_dataset")["row_count"] > 0
        assert _payload(rich_mcp_client, "get_homework_dataset")["assignment_count"] >= 1

        # ── 方向二：MCP_ALLOWED_DOMAINS=teaching ──
        monkeypatch.setenv("MCP_ALLOWED_DOMAINS", "teaching")

        cat_t = _payload(rich_mcp_client, "get_data_catalog")
        t_tables = {t["name"]: t for t in cat_t["tables"]}
        for forbidden in (
            "administrative_class",
            "enrollment",
            "homeroom_teaching_link",
            "linked_student",
            "unscoped_custom_table",
        ):
            assert forbidden not in t_tables, f"teaching 单域不应暴露 {forbidden}"
        assert "academic_year" in t_tables and "teaching_class_member" in t_tables

        q_sub_t = _payload(rich_mcp_client, "query_table", {"table": "homework_submission"})
        assert q_sub_t["total_count"] == 1 == t_tables["homework_submission"]["row_count"]
        assert q_sub_t["rows"][0]["evaluation"] == "TEACHING_ONLY_EVAL"

        q_tgt_t = _payload(rich_mcp_client, "query_table", {"table": "ws_intervention_target"})
        assert q_tgt_t["total_count"] == 1 == t_tables["ws_intervention_target"]["row_count"]
        assert q_tgt_t["rows"][0]["metric"] == "subject:物理_teaching_only"

        desc_t = _payload(
            rich_mcp_client,
            "describe_schema",
            {"tables": ["homework_submission", "ws_intervention_target"], "include_samples": True, "sample_limit": 10},
        )
        desc_t_map = {t["name"]: t for t in desc_t["tables"]}
        assert desc_t_map["homework_submission"]["row_count"] == 1
        assert [r["evaluation"] for r in desc_t_map["homework_submission"]["sample_rows"]] == ["TEACHING_ONLY_EVAL"]
        assert desc_t_map["ws_intervention_target"]["row_count"] == 1
        assert [r["metric"] for r in desc_t_map["ws_intervention_target"]["sample_rows"]] == [
            "subject:物理_teaching_only"
        ]

        res_enroll_denied = _call(rich_mcp_client, "query_table", {"table": "enrollment"})
        assert res_enroll_denied["isError"] is True
        assert json.loads(res_enroll_denied["content"][0]["text"])["error"] == "table_not_accessible"

        assert _payload(rich_mcp_client, "get_scores_dataset")["row_count"] > 0
        assert _payload(rich_mcp_client, "get_homework_dataset")["assignment_count"] >= 1
    finally:
        monkeypatch.delenv("MCP_ALLOWED_DOMAINS", raising=False)
        rw = sqlite3.connect(db_path)
        try:
            rw.execute("DROP TABLE IF EXISTS unscoped_custom_table")
            rw.commit()
        finally:
            rw.close()


def test_homework_person_filter_before_pagination_and_migrated_roster(rich_mcp_client, v1_seed):
    """P2 回归：
    1) get_homework_dataset 传 person_ids 与 limit=1 时先筛选再计数/分页（含开关隐式展开两种模式）；
    2) migration: 历史批次 expected_members_json='[]' 按布置日班级在籍成员自动还原应交名单并支持隐式展开。
    """
    from app.db import workspace_models as wm
    from app.db.models import SessionLocal

    db = SessionLocal()
    try:
        # 较早批次：仅包含丙（在快照中），且丙有显式缺交
        older = wm.HomeworkAssignment(
            data_domain="homeroom",
            class_ref_id=v1_seed.h6_id,
            academic_year_id=v1_seed.ay_id,
            subject="英语",
            homework_type="默写",
            assigned_date=date(2025, 10, 1),
            batch_token="mcp-pagination-older-bing",
            expected_members_json=json.dumps([v1_seed.bing_h_id]),
            status="active",
        )
        # 较新批次：仅包含甲（不含丙）
        newer = wm.HomeworkAssignment(
            data_domain="homeroom",
            class_ref_id=v1_seed.h6_id,
            academic_year_id=v1_seed.ay_id,
            subject="英语",
            homework_type="默写",
            assigned_date=date(2025, 10, 20),
            batch_token="mcp-pagination-newer-jia",
            expected_members_json=json.dumps([v1_seed.jia_h_id]),
            status="active",
        )
        # 历史迁移批次：expected_members_json 为 '[]'，须按 2025-10-10 当日 H6 有效名册（甲乙丙）还原
        migrated = wm.HomeworkAssignment(
            data_domain="homeroom",
            class_ref_id=v1_seed.h6_id,
            academic_year_id=v1_seed.ay_id,
            subject="化学",
            homework_type="历史收交",
            assigned_date=date(2025, 10, 10),
            batch_token="migration:h:collection:a:test-chem-1",
            expected_members_json="[]",
            status="active",
        )
        db.add_all([older, newer, migrated])
        db.flush()
        db.add_all([
            wm.HomeworkSubmission(
                assignment_id=older.id,
                person_id=v1_seed.bing_h_id,
                submission_status="missing",
                evaluation="未交默写",
            ),
            wm.HomeworkSubmission(
                assignment_id=migrated.id,
                person_id=v1_seed.yi_h_id,
                submission_status="missing",
                evaluation="历史缺交",
            ),
        ])
        db.commit()
    finally:
        db.close()

    # 1. 分页前过滤验证（关闭与开启隐式展开两种情况）：仅查英语 + 丙 + limit=1
    for expand in (False, True):
        res = _payload(
            rich_mcp_client,
            "get_homework_dataset",
            {
                "subjects": ["英语"],
                "person_ids": [v1_seed.bing_h_id],
                "expand_implicit_submitted": expand,
                "limit": 1,
                "offset": 0,
            },
        )
        assert res["total_assignments"] == 1
        assert res["assignment_count"] == 1
        assert res["truncated"] is False
        assert res["assignments"][0]["batch_token"] == "mcp-pagination-older-bing"
        assert res["submission_count"] == 1
        assert res["submissions"][0]["person_id"] == v1_seed.bing_h_id

    # 2. 迁移批次应交名册还原与隐式已交展开验证
    mig_expanded = _payload(
        rich_mcp_client,
        "get_homework_dataset",
        {
            "subjects": ["化学"],
            "expand_implicit_submitted": True,
        },
    )
    assert mig_expanded["assignment_count"] == 1
    a = mig_expanded["assignments"][0]
    assert a["expected_members_source"] == "event_date_roster"
    assert a["expected_count"] == 3
    assert set(a["expected_members"]) == {v1_seed.jia_h_id, v1_seed.yi_h_id, v1_seed.bing_h_id}

    sub_by_pid = {s["person_id"]: s for s in mig_expanded["submissions"]}
    assert sub_by_pid[v1_seed.jia_h_id]["submission_status"] == "submitted"
    assert sub_by_pid[v1_seed.jia_h_id]["is_implicit"] is True
    assert sub_by_pid[v1_seed.yi_h_id]["submission_status"] == "missing"
    assert sub_by_pid[v1_seed.yi_h_id]["is_implicit"] is False
    assert sub_by_pid[v1_seed.bing_h_id]["submission_status"] == "submitted"
    assert sub_by_pid[v1_seed.bing_h_id]["is_implicit"] is True

    # 按隐式已交学生（甲）过滤迁移批次同样在分页前命中
    mig_for_jia = _payload(
        rich_mcp_client,
        "get_homework_dataset",
        {
            "subjects": ["化学"],
            "person_ids": [v1_seed.jia_h_id],
            "expand_implicit_submitted": True,
            "limit": 1,
        },
    )
    assert mig_for_jia["total_assignments"] == 1
    assert mig_for_jia["assignment_count"] == 1
    assert mig_for_jia["submissions"][0]["person_id"] == v1_seed.jia_h_id
    assert mig_for_jia["submissions"][0]["is_implicit"] is True


def test_homework_object_format_snapshot_and_migrated_snapshot_priority(rich_mcp_client, v1_seed):
    """第二轮 P2 回归：
    1) 对象格式 {"person_ids": [...]} 与数组格式在应交人数、按人筛选和隐式已交展开上完全一致；
    2) migration: 批次已含有效对象快照时优先采用快照，不回退覆盖为全班名册。
    """
    from app.db import workspace_models as wm
    from app.db.models import SessionLocal

    db = SessionLocal()
    try:
        obj_batch = wm.HomeworkAssignment(
            data_domain="homeroom",
            class_ref_id=v1_seed.h6_id,
            academic_year_id=v1_seed.ay_id,
            subject="生物",
            homework_type="对象快照练习",
            assigned_date=date(2025, 10, 12),
            batch_token="mcp-obj-snapshot-bio-1",
            expected_members_json=json.dumps({"person_ids": [v1_seed.jia_h_id, v1_seed.yi_h_id]}),
            status="active",
        )
        # 迁移批次但自带有效对象快照（仅含甲），不应被全班 3 人名册覆盖
        mig_with_obj = wm.HomeworkAssignment(
            data_domain="homeroom",
            class_ref_id=v1_seed.h6_id,
            academic_year_id=v1_seed.ay_id,
            subject="历史",
            homework_type="带快照迁移",
            assigned_date=date(2025, 10, 14),
            batch_token="migration:h:obj-snapshot:hist-1",
            expected_members_json=json.dumps({"person_ids": [v1_seed.jia_h_id]}),
            status="active",
        )
        db.add_all([obj_batch, mig_with_obj])
        db.flush()
        db.add(
            wm.HomeworkSubmission(
                assignment_id=obj_batch.id,
                person_id=v1_seed.yi_h_id,
                submission_status="missing",
                evaluation="生物未交",
            )
        )
        db.commit()
    finally:
        db.close()

    # 1. 对象格式快照：应交 2 人 + 按甲分页前筛选命中 + 隐式已交展开一致
    bio_all = _payload(
        rich_mcp_client,
        "get_homework_dataset",
        {"subjects": ["生物"], "expand_implicit_submitted": True},
    )
    assert bio_all["total_assignments"] == 1
    bio_a = bio_all["assignments"][0]
    assert bio_a["expected_count"] == 2
    assert bio_a["expected_members"] == [v1_seed.jia_h_id, v1_seed.yi_h_id]
    assert bio_a["expected_members_source"] == "snapshot"
    bio_subs = {s["person_id"]: s for s in bio_all["submissions"]}
    assert bio_subs[v1_seed.jia_h_id]["submission_status"] == "submitted"
    assert bio_subs[v1_seed.jia_h_id]["is_implicit"] is True
    assert bio_subs[v1_seed.yi_h_id]["submission_status"] == "missing"

    bio_for_jia = _payload(
        rich_mcp_client,
        "get_homework_dataset",
        {"subjects": ["生物"], "person_ids": [v1_seed.jia_h_id], "limit": 1},
    )
    assert bio_for_jia["total_assignments"] == 1
    assert bio_for_jia["assignment_count"] == 1
    assert bio_for_jia["truncated"] is False

    # 丙不在对象快照中，按丙筛选返回 0 批次
    bio_for_bing = _payload(
        rich_mcp_client,
        "get_homework_dataset",
        {"subjects": ["生物"], "person_ids": [v1_seed.bing_h_id]},
    )
    assert bio_for_bing["total_assignments"] == 0
    assert bio_for_bing["assignment_count"] == 0

    # 2. 迁移批次有有效对象快照时优先使用快照（仅含甲，不回退扩展出乙/丙）
    hist_res = _payload(
        rich_mcp_client,
        "get_homework_dataset",
        {"subjects": ["历史"], "expand_implicit_submitted": True},
    )
    assert hist_res["assignment_count"] == 1
    ha = hist_res["assignments"][0]
    assert ha["expected_members_source"] == "snapshot"
    assert ha["expected_count"] == 1
    assert ha["expected_members"] == [v1_seed.jia_h_id]
    assert [s["person_id"] for s in hist_res["submissions"]] == [v1_seed.jia_h_id]

    # 按丙查询带有效快照的迁移批次不应误匹配
    hist_for_bing = _payload(
        rich_mcp_client,
        "get_homework_dataset",
        {"subjects": ["历史"], "person_ids": [v1_seed.bing_h_id]},
    )
    assert hist_for_bing["total_assignments"] == 0
    assert hist_for_bing["assignment_count"] == 0
