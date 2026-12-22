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
        if mod == "app.main" or mod == "app.mcp_server" or mod.startswith("app.mcp."):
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
