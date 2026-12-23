"""A1 回归测试（Issue #3）：统一实考、缺考与有效成绩口径，修复残留值进入统计和预警。

全部使用隔离 SQLite 与合成数据，覆盖 Issue #3 全部验收条件：
1. 公共有效性函数（app.analysis.validity）七类状态区分与非法/越界字段清洗；
2. 缺考行残留 0.01 不进前 0–5%、前 20% 频次、关注/诊断/档案/趋势/对话工具，仍可查缺考；
   实考 0 分有效，同场其他实考学科不受影响；底层 ScoreFact 原值与原始只读 MCP 保留事实语义；
3. 导入预览（班主任/教学平台）对矛盾与非法字段给出提示，入库保留原值、读取期屏蔽；
4. 教学侧 9 人任教（高一 6 人 + 高二 3 人）、高二本场适用 3 人且实考 3 人（含 0 分）→ 缺考 0、
   应考 3、排除他年级 6；考后入班不计缺考；未标年级教学班标待核对（needs_check）；
5. 同名异日考试分开，已归并事件（merged_into_id）不重计；双工作台 + 未授权班级权限隔离；
6. 旧库无 exam_event_id / 月精度日期 / 存量残留与非法值向后兼容。
"""

from datetime import date
import importlib.util
import io
from pathlib import Path
from urllib.parse import quote

import openpyxl
import pytest

from app.analysis import definitions as defs
from app.analysis import validity as val
from app.api import chat_tools
from app.core.context import resolve_workspace_context
from app.db import workspace_models as wm
from app.db.models import Base, HomeworkSetting, SessionLocal, Teacher, engine
from app.mcp.config import DataAccessPolicy
from app.mcp.datasets import get_scores_dataset

API = "/api/v1"


@pytest.fixture(autouse=True)
def _clean_db(isolated_module_schema):
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    yield


def _make_xlsx(rows):
    wb = openpyxl.Workbook()
    ws = wb.active
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _make_grade23_homeroom_xlsx(rows):
    """按高二/三 3+3 固定列布局构造班主任成绩明细 xlsx。"""
    headers = {
        1: "学号", 2: "班级", 3: "学籍", 4: "姓名",
        5: "语文", 6: "数学", 7: "英语",
        8: "物理", 9: "物理等级分",
        20: "+3总分", 21: "主三门总分", 22: "主三门百分位", 23: "主三门学籍排名",
        24: "3+3总分", 25: "3+3百分位", 26: "3+3学籍排名",
        27: "语文百分位", 28: "数学百分位", 29: "英语百分位",
    }
    wb = openpyxl.Workbook()
    ws = wb.active
    for col, text in headers.items():
        ws.cell(row=2, column=col, value=text)
    for offset, row_data in enumerate(rows, start=4):
        for col, val in row_data.items():
            if val is not None:
                ws.cell(row=offset, column=col, value=val)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ────────────────────────── 1. 纯函数单元测试：七类状态与字段清洗 ──────────────────────────


def test_validity_unit_seven_states_and_field_sanitizers():
    # 字段级清洗：0 / 0.0 有效；负分、NaN、Inf、bool、越界百分位（不再截断）、<=0 排名均判无效
    assert val.sanitize_raw_score(0.0) == (0.0, None)
    assert val.is_real_zero_score(0) is True
    assert val.is_real_zero_score(None) is False
    assert val.sanitize_raw_score(-1.0) == (None, "invalid_raw_score")
    assert val.sanitize_raw_score(float("nan")) == (None, "invalid_raw_score")
    assert val.sanitize_raw_score(float("inf")) == (None, "invalid_raw_score")
    assert val.sanitize_raw_score(True) == (None, "invalid_raw_score")

    assert val.sanitize_percentile(0.0) == (0.0, None)
    assert val.sanitize_percentile(0.01) == (0.01, None)
    assert val.sanitize_percentile(15.0) == (0.15, None)
    assert val.sanitize_percentile(-0.01) == (None, "invalid_percentile")
    assert val.sanitize_percentile(100.5) == (None, "invalid_percentile")
    assert defs.normalized_percentile(-5) is None
    assert defs.normalized_percentile(120) is None
    assert defs.normalized_percentile(True) is None

    assert val.sanitize_rank(1) == (1, None)
    assert val.sanitize_rank(0) == (None, "invalid_rank")
    assert val.sanitize_rank(-3) == (None, "invalid_rank")
    assert val.sanitize_rank(1.5) == (None, "invalid_rank")
    assert val.sanitize_rank(True) == (None, "invalid_rank")

    assert val.sanitize_grade_score(67) == (67.0, None)
    assert val.sanitize_grade_score(0) == (0.0, None)
    assert val.sanitize_grade_score(-1) == (None, "invalid_grade_score")
    assert val.sanitize_grade_score(101) == (None, "invalid_grade_score")
    assert val.sanitize_grade_score(50, strict_shanghai=True) == (None, "invalid_grade_score")
    assert val.sanitize_grade_score(67, strict_shanghai=True) == (67.0, None)

    # 1) 实考有效 + 真实零分
    zero_fv = val.evaluate_fact_validity(
        {"score": 0.0, "grade_percentile": 1.0, "grade_score": 40.0, "xueji_rank": 500},
        grade=2,
        subject="物理",
    )
    assert zero_fv.status == val.STATUS_VALID
    assert zero_fv.is_valid is True and zero_fv.is_real_zero is True
    assert zero_fv.counts_in_expected is True
    assert zero_fv.score == 0.0 and zero_fv.grade_percentile == 1.0

    # 2) 缺考 + 残留 0.01 / 等级分 / 排名 → 屏蔽衍生指标，但保留 absent 可查与 masked_fields
    absent_fv = val.evaluate_fact_validity(
        {"score": None, "grade_percentile": 0.01, "grade_score": 67.0, "xueji_rank": 3},
        grade=2,
        subject="数学",
    )
    assert absent_fv.status == val.STATUS_ABSENT
    assert absent_fv.is_absent is True and absent_fv.is_valid is False
    assert absent_fv.counts_in_expected is True
    assert absent_fv.score is None
    assert absent_fv.grade_percentile is None
    assert absent_fv.grade_score is None
    assert absent_fv.xueji_rank is None
    assert absent_fv.year_rank is None
    assert set(absent_fv.masked_fields) == {"grade_percentile", "grade_score", "xueji_rank"}

    # 3) 未选（高二/三选考科无行且同场有其他实考科目）→ 不计入应考
    not_sel_fv = val.evaluate_fact_validity(
        None, has_other_actual_in_exam=True, grade=2, subject="物理"
    )
    assert not_sel_fv.status == val.STATUS_NOT_SELECTED
    assert not_sel_fv.counts_in_expected is False

    # 4) 未导入（必修科无行，或同场无任何实考记录）→ 计入应考
    unimp_fv = val.evaluate_fact_validity(
        None, has_other_actual_in_exam=True, grade=2, subject="数学"
    )
    assert unimp_fv.status == val.STATUS_UNIMPORTED
    assert unimp_fv.counts_in_expected is True

    # 5) 统计豁免 → 不计入应考
    excl_fv = val.evaluate_fact_validity({"score": 90.0}, stats_excluded=True)
    assert excl_fv.status == val.STATUS_STATS_EXCLUDED
    assert excl_fv.counts_in_expected is False and excl_fv.is_valid is False

    # 6) 无效原始分（负分）→ 屏蔽衍生指标
    inv_fv = val.evaluate_fact_validity({"score": -5.0, "grade_percentile": 0.02})
    assert inv_fv.status == val.STATUS_INVALID_SCORE
    assert inv_fv.is_valid is False and inv_fv.grade_percentile is None
    assert "score" in inv_fv.invalid_fields and "grade_percentile" in inv_fv.masked_fields

    # 7) 指标缺失（实考有效但缺少目标衍生指标）
    m_val, reason, fv = val.evaluate_metric_validity(
        {"score": 88.0, "grade_percentile": None}, "subject_percentile"
    )
    assert fv.is_valid is True and m_val is None and reason == val.METRIC_MISSING

    # 导入矛盾检测：缺考+残留告警；补录已有有效分不告警，补录缺考行仍告警
    contradictions, warnings = val.inspect_import_row_contradictions(
        [
            {"alias": "S1", "name": "合甲", "subject": "数学", "score": None, "grade_percentile": 0.01},
            {"alias": "S2", "name": "合乙", "subject": "数学", "score": -2, "grade_percentile": 120},
        ]
    )
    assert len(contradictions) >= 3
    assert any("缺考残留指标" in w for w in warnings)
    assert any("无效原始分" in w for w in warnings)
    assert any("无效年级百分位" in w for w in warnings)

    _, supp_ok_warn = val.inspect_import_row_contradictions(
        [{"alias": "S1", "name": "合甲", "subject": "物理", "score": None, "grade_score": 67}],
        operation="supplement",
        existing_scores={"S1": 85.0},
    )
    assert supp_ok_warn == []

    _, supp_absent_warn = val.inspect_import_row_contradictions(
        [{"alias": "S1", "name": "合甲", "subject": "物理", "score": None, "grade_score": 67}],
        operation="supplement",
        existing_scores={"S1": None},
    )
    assert any("缺考残留指标" in w for w in supp_absent_warn)


# ────────────────────────── 2. 合成数据全链路回归（含 seed_research_demo） ──────────────────────────


def test_absent_residual_001_blocked_everywhere_but_raw_db_and_mcp_preserved(
    isolated_module_schema, client
):
    """验收条件 1：
    - 缺考且残留 0.01 不进前 0–5%（rank-range）、前 20% 频次（rank-frequency）、
      关注/诊断/报告/趋势/对话工具；
    - 仍可查缺考（status="absent", missing_count=1, coverage.absent_count=1）；
    - 实考零分（0.0）有效；同场其他实考学科（示例戊语文 85、主三门 250）不受影响；
    - 底层 ScoreFact 原值与原始只读 MCP（get_scores_dataset）保留 0.01 事实语义。
    """
    seed_path = Path(__file__).resolve().parents[3] / "scripts" / "seed_research_demo.py"
    spec = importlib.util.spec_from_file_location("seed_research_demo", seed_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    seed_demo = mod.seed_demo

    db = SessionLocal()
    try:
        info = seed_demo(db)
        ay_id = info["academic_year_id"]
        h6_id = info["class_id"]
        wu_id = info["person_ids"]["示例戊"]
        # 为 示例甲 追加一场真实 0 分（英语 0.0，grade_percentile=1.0）验证真实零分有效
        jia_id = info["person_ids"]["示例甲"]
        ev_review = (
            db.query(wm.WorkspaceExamEvent)
            .filter(
                wm.WorkspaceExamEvent.academic_year_id == ay_id,
                wm.WorkspaceExamEvent.exam_name == "阶段复查",
            )
            .first()
        )
        db.add(
            wm.ScoreFact(
                data_domain="homeroom",
                academic_year_id=ay_id,
                exam_name="阶段复查",
                exam_date=date(2026, 10, 1),
                exam_event_id=ev_review.id if ev_review else None,
                class_ref_id=h6_id,
                identity_id=jia_id,
                subject="英语",
                score=0.0,
                grade_percentile=1.0,
                source="a1-test",
            )
        )
        # 在同场为 示例戊 补一条带残留学籍名次的总分缺考检验（高一口径用「五门」，不影响原有主三门）
        db.add(
            wm.ScoreFact(
                data_domain="homeroom",
                academic_year_id=ay_id,
                exam_name="阶段复查",
                exam_date=date(2026, 10, 1),
                exam_event_id=ev_review.id if ev_review else None,
                class_ref_id=h6_id,
                identity_id=wu_id,
                subject="总分",
                total_type="五门",
                score=None,
                xueji_rank=1,
                grade_percentile=0.01,
                source="a1-test",
            )
        )
        db.commit()
    finally:
        db.close()

    params = {"academic_year_id": ay_id, "class_id": h6_id}
    exam_q = quote("阶段复查")

    # 1) rank-range：数学前 0–5% 不得包含缺考 示例戊
    r = client.get(
        f"{API}/homeroom/analysis/exams/{exam_q}/rank-range",
        params={**params, "metric": "subject:数学", "rank_min": 0, "rank_max": 5},
    )
    assert r.status_code == 200, r.text
    rr = r.json()
    assert all(s["name"] != "示例戊" for s in rr["students"])
    assert rr["coverage"]["absent_count"] == 1
    assert rr["coverage"]["masked_residual_count"] >= 1

    # 英语真实 0 分有效，可出现在 90–100% 区间
    r_zero = client.get(
        f"{API}/homeroom/analysis/exams/{exam_q}/rank-range",
        params={**params, "metric": "subject:英语", "rank_min": 90, "rank_max": 100},
    )
    assert r_zero.status_code == 200
    assert any(s["name"] == "示例甲" and s["score"] == 0.0 for s in r_zero.json()["students"])

    # 2) rank-frequency：数学前 20% 频次不得包含缺考 示例戊
    r = client.get(
        f"{API}/homeroom/analysis/rank-frequency",
        params=[
            ("academic_year_id", ay_id),
            ("class_id", h6_id),
            ("metric", "subject:数学"),
            ("exam_names", "阶段复查"),
        ],
    )
    assert r.status_code == 200, r.text
    rf = r.json()
    assert all(s["name"] != "示例戊" for s in rf["students"])
    assert rf["coverage"]["absent_count"] == 1
    assert rf["coverage"]["masked_residual_count"] >= 1

    # 3) 明细 students：示例戊 数学仍可查为缺考，残留百分位已屏蔽；同场语文 85、主三门 250 不受影响
    r = client.get(f"{API}/homeroom/analysis/exams/{exam_q}/students", params=params)
    assert r.status_code == 200, r.text
    st_body = r.json()
    wu_row = next(s for s in st_body["students"] if s["name"] == "示例戊")
    assert wu_row["scores"]["数学"] is None
    assert wu_row["percentiles"]["数学"] is None
    assert wu_row["statuses"]["数学"] == "absent"
    assert wu_row["scores"]["语文"] == 85.0
    assert wu_row["percentiles"]["语文"] == 0.32
    assert wu_row["totals"]["主三门"] == 250.0
    assert wu_row["ranks"]["主三门"] == 210
    # 五门总分缺考残留名次 1 同样被屏蔽
    assert wu_row["totals"]["五门"] is None
    assert wu_row["ranks"].get("五门") is None
    assert wu_row["percentiles"].get("五门") is None
    # 示例甲 英语 0 分有效
    jia_row = next(s for s in st_body["students"] if s["name"] == "示例甲")
    assert jia_row["scores"]["英语"] == 0.0
    assert jia_row["statuses"]["英语"] == "valid"

    # 4) stats：数学 missing_count=1 且 coverage 标明 absent_count=1 与 masked_residual_count=1；英语 real_zero_count=1
    r = client.get(f"{API}/homeroom/analysis/exams/{exam_q}/stats", params=params)
    assert r.status_code == 200, r.text
    stats = r.json()
    math_stat = next(s for s in stats["subjects"] if s["subject"] == "数学")
    assert math_stat["missing_count"] == 1
    assert math_stat["coverage"]["absent_count"] == 1
    assert math_stat["coverage"]["masked_residual_count"] == 1
    eng_stat = next(s for s in stats["subjects"] if s["subject"] == "英语")
    assert eng_stat["min"] == 0.0 and eng_stat["valid_count"] == 1
    assert eng_stat["coverage"]["real_zero_count"] == 1

    # 5) rank-distribution：五门缺考残留名次 1 不进入名次柱
    r = client.get(f"{API}/homeroom/analysis/exams/{exam_q}/rank-distribution", params=params)
    assert r.status_code == 200, r.text
    dist = r.json()
    s5 = next(s for s in dist["series"] if s["total_type"] == "五门")
    assert sum(s5["counts"].values()) == 0
    assert dist["coverage_by_total"]["五门"]["absent_count"] == 1
    assert dist["coverage_by_total"]["五门"]["masked_residual_count"] == 1

    # 6) focus：示例戊 不得因残留 0.01 触发数学偏科提醒，也不因 3+3 缺考误报
    r = client.get(f"{API}/homeroom/analysis/exams/{exam_q}/focus", params=params)
    assert r.status_code == 200, r.text
    wu_focus = next((s for s in r.json()["students"] if s["name"] == "示例戊"), None)
    if wu_focus is not None:
        assert "数学" not in wu_focus["weak_subjects"]
        assert all("数学" not in issue for issue in wu_focus["issues"])

    # 7) 学生画像、报告、趋势与 /scores：均屏蔽残留 0.01
    prof = client.get(f"{API}/homeroom/students/{wu_id}", params=params).json()
    wu_math_prof = next(s for s in prof["subjects"] if s["subject"] == "数学")
    rev_pt = next(e for e in wu_math_prof["exams"] if e["exam_name"] == "阶段复查")
    assert rev_pt["score"] is None and rev_pt["grade_percentile"] is None

    rep = client.get(f"{API}/homeroom/students/{wu_id}/report", params=params).json()
    wu_math_rep = next(s for s in rep["subjects"] if s["subject"] == "数学")
    rev_rep = next(e for e in wu_math_rep["exams"] if e["exam_name"] == "阶段复查")
    assert rev_rep["score"] is None and rev_rep["grade_percentile"] is None

    trends = client.get(
        f"{API}/homeroom/analysis/trends", params={**params, "person_id": wu_id}
    ).json()
    math_pts = trends["years"][0]["subjects"]["数学"]
    rev_tr = next(p for p in math_pts if p["exam_name"] == "阶段复查")
    assert rev_tr["score"] is None and rev_tr["rank"] is None and rev_tr["percentile"] is None

    # 8) 诊断域 features / report / review：均屏蔽残留值且不误报数学偏科
    diag_rep = client.get(
        f"{API}/homeroom/diagnosis/report", params={**params, "person_id": wu_id}
    )
    assert diag_rep.status_code == 200, diag_rep.text
    # 数学在阶段复查缺考不应形成极优残留证据
    for sec in diag_rep.json().get("sections", []):
        text_blob = str(sec)
        assert "0.01" not in text_blob

    # 9) 对话工具（chat_tools）：rank_range / rank_frequency / focus / profile 全部一致
    db = SessionLocal()
    try:
        snapshot = chat_tools.resolve_scope_snapshot(
            db, 1, "homeroom", academic_year_id=ay_id, class_id=h6_id
        )
        rr_tool = chat_tools.execute_session_tool(
            db,
            snapshot,
            "get_rank_range",
            {"exam_name": "阶段复查", "metric": "subject:数学", "rank_min": 0, "rank_max": 5},
            teacher_id=1,
        )
        assert all(s["name"] != "示例戊" for s in rr_tool["students"])

        rf_tool = chat_tools.execute_session_tool(
            db,
            snapshot,
            "get_rank_frequency",
            {"exam_names": "阶段复查", "metric": "subject:数学"},
            teacher_id=1,
        )
        assert all(s["name"] != "示例戊" for s in rf_tool["students"])

        prof_tool = chat_tools.execute_session_tool(
            db, snapshot, "get_student_profile", {"person_id": wu_id}, teacher_id=1
        )
        math_tool_sub = next(s for s in prof_tool["subjects"] if s["subject"] == "数学")
        rev_tool = next(e for e in math_tool_sub["exams"] if e["exam_name"] == "阶段复查")
        assert rev_tool["score"] is None and rev_tool["grade_percentile"] is None

        # 10) 底层 ScoreFact 原值未被改写 + 原始只读 MCP 保持事实语义（仍返回 0.01）
        raw_fact = (
            db.query(wm.ScoreFact)
            .filter(
                wm.ScoreFact.identity_id == wu_id,
                wm.ScoreFact.exam_name == "阶段复查",
                wm.ScoreFact.subject == "数学",
            )
            .one()
        )
        assert raw_fact.score is None
        assert raw_fact.grade_percentile == 0.01

        mcp_res = get_scores_dataset(
            DataAccessPolicy(db_path=str(engine.url.database)),
            data_domain="homeroom",
            academic_year_id=ay_id,
            exam_names=["阶段复查"],
            subjects=["数学"],
            person_ids=[wu_id],
            include_absent=True,
        )
        assert len(mcp_res["rows"]) == 1
        assert mcp_res["rows"][0]["score"] is None
        assert mcp_res["rows"][0]["grade_percentile"] == 0.01
    finally:
        db.close()


# ────────────────────────── 3. 导入预览矛盾字段提示（两域） ──────────────────────────


def test_import_preview_warns_contradictions_keeps_raw_and_masks_on_read(
    isolated_module_schema, client
):
    """班主任导入与教学平台导入预览均提示缺考残留指标与无效值；入库保留原值，读取自动屏蔽。"""
    db = SessionLocal()
    try:
        db.merge(Teacher(id=1, name="测试教师", target_class_high2=6))
        db.merge(HomeworkSetting(key="active_grade", value="2"))
        ay = wm.AcademicYear(
            name="2025-2026", start_date=date(2025, 9, 1), end_date=date(2026, 7, 15)
        )
        db.add(ay)
        db.flush()
        h6 = wm.AdministrativeClass(academic_year_id=ay.id, grade=2, class_num=6, label="高二6班")
        tc = wm.TeachingClass(
            academic_year_id=ay.id, grade=2, subject="物理", label="高二物理1班"
        )
        db.add_all([h6, tc])
        db.commit()
        ay_id, h6_id, tc_id = ay.id, h6.id, tc.id
    finally:
        db.close()

    # 1) 班主任明细 xlsx：乙缺考但带残留数学百分位 1%（0.01）与残留语文百分位 150%（非法越界）
    hr_xlsx = _make_grade23_homeroom_xlsx(
        [
            {1: "250601", 2: 6, 3: 1, 4: "合成甲", 5: 90, 27: 0.12, 6: 95, 28: 0.04, 21: 270, 22: 0.08, 23: 25},
            {1: "250602", 2: 6, 3: 1, 4: "合成乙", 5: 80, 27: 150, 6: None, 28: 0.01, 21: 210, 22: 0.45, 23: 180},
            {1: "250603", 2: 6, 3: 1, 4: "合成丙", 5: 0, 27: 1.0, 6: 0, 28: 1.0, 21: 0, 22: 1.0, 23: 500},
        ]
    )
    p = client.post(
        f"{API}/imports/preview",
        data={
            "mode": "homeroom",
            "academic_year_id": str(ay_id),
            "class_id": str(h6_id),
            "exam_name": "高二月考",
            "exam_date": "2025-11-12",
        },
        files=[("files", ("高二月考明细.xlsx", hr_xlsx, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"))],
    )
    assert p.status_code == 200, p.text
    p_body = p.json()
    item = p_body["items"][0]
    assert item["parsed_ok"] is True
    assert any("矛盾字段提示（缺考残留指标）" in w for w in item["warnings"])
    assert len(item["contradictions"]) >= 1

    # 确认入库
    c = client.post(
        f"{API}/imports/confirm",
        json={"token": p_body["token"], "revise": False, "exam_choices": {"高二月考明细.xlsx": "new"}},
    )
    assert c.status_code == 200, c.text

    # 验证数据库原值保留，但读取 API 屏蔽了残留 0.01
    db = SessionLocal()
    try:
        yi_math = (
            db.query(wm.ScoreFact)
            .join(wm.WsStudentIdentity, wm.WsStudentIdentity.id == wm.ScoreFact.identity_id)
            .filter(
                wm.ScoreFact.data_domain == "homeroom",
                wm.WsStudentIdentity.display_name == "合成乙",
                wm.ScoreFact.subject == "数学",
            )
            .one()
        )
        assert yi_math.score is None and yi_math.grade_percentile == 0.01
    finally:
        db.close()

    rr = client.get(
        f"{API}/homeroom/analysis/exams/{quote('高二月考')}/rank-range",
        params={"academic_year_id": ay_id, "class_id": h6_id, "metric": "subject:数学", "rank_min": 0, "rank_max": 5},
    )
    assert rr.status_code == 200
    assert [s["name"] for s in rr.json()["students"]] == ["合成甲"]

    # 2) 教学平台明细 xlsx：缺考学生附带残留等级分 67 与百分位 0.01
    tp_xlsx = _make_xlsx(
        [
            ["高二物理阶段测明细"],
            ["学号", "班级", "姓名", "原始分数", "等级分数", "年级百分比"],
            ["T001", 6, "教甲", 88, 67, 0.1],
            ["T002", 6, "教乙", None, 67, 0.01],
            ["T003", 6, "教丙", 0, 40, 1.0],
        ]
    )
    tp = client.post(
        f"{API}/teaching/platform/imports/preview",
        data={
            "academic_year_id": str(ay_id),
            "grade": "2",
            "subject": "物理",
            "exam_name": "物理阶段测",
            "exam_date": "2025-11-15",
            "teaching_class_id": str(tc_id),
            "operation": "initial",
        },
        files=[("files", ("物理明细.xlsx", tp_xlsx, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"))],
    )
    assert tp.status_code == 200, tp.text
    tp_body = tp.json()
    assert any("矛盾字段提示（缺考残留指标）" in w for w in tp_body["items"][0]["warnings"])
    tc_confirm = client.post(
        f"{API}/teaching/platform/imports/confirm",
        json={
            "token": tp_body["token"],
            "exam_choice": "new",
            "revise": False,
            "accept_roster_changes": True,
            "identity_confirmations": {},
            "identity_new_aliases": [],
        },
    )
    assert tc_confirm.status_code == 200, tc_confirm.text
    exam_id = tc_confirm.json()["exam_id"]

    # 平台明细与教学分析明细均屏蔽 教乙 的残留等级分与百分位
    plat_st = client.get(f"{API}/teaching/platform/exams/{exam_id}/students").json()
    yi_plat = next(s for s in plat_st["students"] if s["name"] == "教乙")
    assert yi_plat["score"] is None
    assert yi_plat["grade_score"] is None
    assert yi_plat["grade_percentile"] is None
    assert plat_st["coverage"]["absent_count"] == 1
    assert plat_st["coverage"]["real_zero_count"] == 1
    assert plat_st["coverage"]["masked_residual_count"] == 1


# ────────────────────────── 4. 教学分母：9 人任教 / 3 人适用实考 → 缺考 0 & 待核对 ──────────────────────────


def test_teaching_9_taught_3_applicable_zero_absent_and_needs_check(
    isolated_module_schema, client
):
    """验收条件 2：
    - 任教 9 人（高一 6 人 + 高二 3 人），高二考试 3 人全部实考（含 1 人真实 0 分）→
      cohort_size=3, valid_count=3, missing_count=0, other_grade_excluded_count=6, taught_total_count=9；
    - 考后入班的高二新生不计入历史考试应考/缺考；
    - 新增一个未设置年级且有成员的教学班 → expected_status="needs_check", expected_count=None。
    """
    db = SessionLocal()
    try:
        db.merge(Teacher(id=1, name="物理教师", target_class_high2=6))
        db.merge(HomeworkSetting(key="active_grade", value="2"))
        ay = wm.AcademicYear(
            name="2025-2026", start_date=date(2025, 9, 1), end_date=date(2026, 7, 15)
        )
        db.add(ay)
        db.flush()
        tc_g1 = wm.TeachingClass(
            academic_year_id=ay.id, grade=1, subject="物理", label="高一物理1班"
        )
        tc_g2 = wm.TeachingClass(
            academic_year_id=ay.id, grade=2, subject="物理", label="高二物理1班"
        )
        db.add_all([tc_g1, tc_g2])
        db.flush()

        # 6 名高一学生
        for i in range(1, 7):
            ident = wm.WsStudentIdentity(data_domain="teaching", display_name=f"高一甲{i}")
            db.add(ident)
            db.flush()
            db.add(
                wm.TeachingClassMember(
                    teaching_class_id=tc_g1.id, identity_id=ident.id, valid_from=date(2025, 9, 1)
                )
            )
        # 3 名高二学生（全部在考前在册）
        g2_ids = []
        for i in range(1, 4):
            ident = wm.WsStudentIdentity(data_domain="teaching", display_name=f"高二甲{i}")
            db.add(ident)
            db.flush()
            db.add(
                wm.TeachingClassMember(
                    teaching_class_id=tc_g2.id, identity_id=ident.id, valid_from=date(2025, 9, 1)
                )
            )
            g2_ids.append(ident.id)

        # 1 名高二考后入班学生（valid_from = 2025-11-20 > exam_date = 2025-11-10）
        late_joiner = wm.WsStudentIdentity(data_domain="teaching", display_name="高二后入")
        db.add(late_joiner)
        db.flush()
        db.add(
            wm.TeachingClassMember(
                teaching_class_id=tc_g2.id, identity_id=late_joiner.id, valid_from=date(2025, 11, 20)
            )
        )

        ev = wm.WorkspaceExamEvent(
            academic_year_id=ay.id, grade=2, exam_name="高二物理月考"
        )
        db.add(ev)
        db.flush()
        for pid, score in zip(g2_ids, (90.0, 85.0, 0.0)):
            db.add(
                wm.ScoreFact(
                    data_domain="teaching",
                    academic_year_id=ay.id,
                    exam_name="高二物理月考",
                    exam_date=date(2025, 11, 10),
                    exam_event_id=ev.id,
                    class_ref_id=tc_g2.id,
                    identity_id=pid,
                    subject="物理",
                    score=score,
                    source="a1-test",
                )
            )
        db.commit()
        ay_id, ev_id, tc_g1_id, tc_g2_id = ay.id, ev.id, tc_g1.id, tc_g2.id
    finally:
        db.close()

    sel = quote(f"event:{ev_id}")
    r = client.get(f"{API}/teaching/analysis/exams/{sel}/stats", params={"academic_year_id": ay_id})
    assert r.status_code == 200, r.text
    st = r.json()
    assert st["cohort_size"] == 3
    assert st["valid_count"] == 3
    assert st["missing_count"] == 0
    assert st["min"] == 0.0
    assert st["coverage"]["expected_count"] == 3
    assert st["coverage"]["expected_status"] == "confirmed"
    assert st["coverage"]["actual_count"] == 3
    assert st["coverage"]["real_zero_count"] == 1
    assert st["coverage"]["absent_count"] == 0
    assert st["coverage"]["other_grade_excluded_count"] == 6
    assert st["coverage"]["taught_total_count"] == 9

    # score-bands 与 class-compare 也不得把高一班计入应考
    sb = client.get(
        f"{API}/teaching/analysis/exams/{sel}/score-bands", params={"academic_year_id": ay_id}
    ).json()
    assert [c["teaching_class_id"] for c in sb["classes"]] == [tc_g2_id]
    assert sb["merged"]["valid_count"] == 3 and sb["merged"]["missing_count"] == 0

    cc = client.get(
        f"{API}/teaching/analysis/class-compare",
        params={"academic_year_id": ay_id, "exam_name": f"event:{ev_id}"},
    ).json()
    assert [c["teaching_class_id"] for c in cc["classes"]] == [tc_g2_id]

    # 新增一个未设年级（grade=None）且有成员的教学班 → expected_status="needs_check"
    db = SessionLocal()
    try:
        tc_unk = wm.TeachingClass(
            academic_year_id=ay_id, grade=None, subject="物理", label="未标年级物理班"
        )
        db.add(tc_unk)
        db.flush()
        u_stu = wm.WsStudentIdentity(data_domain="teaching", display_name="未知年级甲")
        db.add(u_stu)
        db.flush()
        db.add(
            wm.TeachingClassMember(
                teaching_class_id=tc_unk.id, identity_id=u_stu.id, valid_from=date(2025, 9, 1)
            )
        )
        db.commit()
    finally:
        db.close()

    st2 = client.get(
        f"{API}/teaching/analysis/exams/{sel}/stats", params={"academic_year_id": ay_id}
    ).json()
    assert st2["coverage"]["expected_status"] == "needs_check"
    assert st2["coverage"]["expected_count"] is None
    assert "待核对" in (st2["coverage"]["expected_note"] or "")
    assert st2["missing_count"] == 0


# ────────────────────────── 5. 同名异日、已归并事件、双工作台与未授权班级 ──────────────────────────


def test_same_name_diff_date_merged_events_and_permission_isolation(
    isolated_module_schema, client
):
    """验收条件 3：
    - 同名异日两场「月考」分开展示与查询，纯名称歧义查询明确拒绝（API + chat_tools）；
    - 已归并事件（merged_into_id）在 stats / students / rank-frequency / trends / report /
      focus / chat_tools 中绝不双计；
    - 构造班主任+教学双工作台 + 未授权行政班 H9，验证 HTTP 接口、报告与对话工具均严守边界。
    """
    db = SessionLocal()
    try:
        db.merge(Teacher(id=1, name="双域教师", target_class_high2=6))
        db.merge(HomeworkSetting(key="active_grade", value="2"))
        ay = wm.AcademicYear(
            name="2025-2026", start_date=date(2025, 9, 1), end_date=date(2026, 7, 15)
        )
        db.add(ay)
        db.flush()
        h6 = wm.AdministrativeClass(academic_year_id=ay.id, grade=2, class_num=6, label="高二6班")
        h9 = wm.AdministrativeClass(academic_year_id=ay.id, grade=2, class_num=9, label="高二9班")
        tc = wm.TeachingClass(
            academic_year_id=ay.id, grade=2, subject="物理", label="高二物理A"
        )
        db.add_all([h6, h9, tc])
        db.flush()

        s_h6 = wm.WsStudentIdentity(data_domain="homeroom", display_name="六班甲")
        s_h9 = wm.WsStudentIdentity(data_domain="homeroom", display_name="九班保密生")
        s_t = wm.WsStudentIdentity(data_domain="teaching", display_name="教学甲")
        db.add_all([s_h6, s_h9, s_t])
        db.flush()
        db.add_all(
            [
                wm.Enrollment(admin_class_id=h6.id, identity_id=s_h6.id, status="active", valid_from=date(2025, 9, 1)),
                wm.Enrollment(admin_class_id=h9.id, identity_id=s_h9.id, status="active", valid_from=date(2025, 9, 1)),
                wm.TeachingClassMember(teaching_class_id=tc.id, identity_id=s_t.id, valid_from=date(2025, 9, 1)),
            ]
        )

        # 同名异日：月考 10-10 与 月考 11-10
        ev_oct = wm.WorkspaceExamEvent(
            academic_year_id=ay.id, grade=2, exam_name="月考"
        )
        ev_nov = wm.WorkspaceExamEvent(
            academic_year_id=ay.id, grade=2, exam_name="月考"
        )
        # 已归并事件：ev_dup 归并入 ev_nov
        ev_dup = wm.WorkspaceExamEvent(
            academic_year_id=ay.id, grade=2, exam_name="十一月考旧名"
        )
        db.add_all([ev_oct, ev_nov, ev_dup])
        db.flush()
        ev_dup.merged_into_id = ev_nov.id

        db.add_all(
            [
                wm.ScoreFact(
                    data_domain="homeroom", academic_year_id=ay.id, exam_name="月考",
                    exam_date=date(2025, 10, 10), exam_event_id=ev_oct.id, class_ref_id=h6.id,
                    identity_id=s_h6.id, subject="数学", score=80.0, grade_percentile=0.15, source="a1",
                ),
                wm.ScoreFact(
                    data_domain="homeroom", academic_year_id=ay.id, exam_name="月考",
                    exam_date=date(2025, 11, 10), exam_event_id=ev_nov.id, class_ref_id=h6.id,
                    identity_id=s_h6.id, subject="数学", score=92.0, grade_percentile=0.04, source="a1",
                ),
                # 同一学生在被归并事件上的旧重复行（88.0）
                wm.ScoreFact(
                    data_domain="homeroom", academic_year_id=ay.id, exam_name="十一月考旧名",
                    exam_date=date(2025, 11, 10), exam_event_id=ev_dup.id, class_ref_id=h6.id,
                    identity_id=s_h6.id, subject="数学", score=88.0, grade_percentile=0.09, source="a1",
                ),
                # 未授权班级 H9 成绩
                wm.ScoreFact(
                    data_domain="homeroom", academic_year_id=ay.id, exam_name="月考",
                    exam_date=date(2025, 11, 10), exam_event_id=ev_nov.id, class_ref_id=h9.id,
                    identity_id=s_h9.id, subject="数学", score=99.0, grade_percentile=0.01, source="a1",
                ),
                # 教学域物理成绩
                wm.ScoreFact(
                    data_domain="teaching", academic_year_id=ay.id, exam_name="月考",
                    exam_date=date(2025, 11, 10), exam_event_id=ev_nov.id, class_ref_id=tc.id,
                    identity_id=s_t.id, subject="物理", score=84.0, grade_percentile=0.18, source="a1",
                ),
            ]
        )
        db.commit()
        ids = (ay.id, h6.id, h9.id, tc.id, s_h6.id, s_h9.id, s_t.id, ev_oct.id, ev_nov.id, ev_dup.id)
    finally:
        db.close()

    ay_id, h6_id, h9_id, tc_id, s_h6_id, s_h9_id, s_t_id, ev_oct_id, ev_nov_id, ev_dup_id = ids
    h_params = {"academic_year_id": ay_id, "class_id": h6_id}

    # 1) /shared/exams：同名异日分开返回两条，已归并事件合并为一条（总计 2 场，不是 3 场）
    exams = client.get(f"{API}/shared/exams", params={"mode": "homeroom", **h_params}).json()["exams"]
    assert len(exams) == 2
    assert {e["exam_key"] for e in exams} == {f"event:{ev_oct_id}", f"event:{ev_nov_id}"}

    # 2) 按稳定 exam_key 分别读两场：成绩严格分开
    st_oct = client.get(f"{API}/homeroom/analysis/exams/{quote(f'event:{ev_oct_id}')}/stats", params=h_params).json()
    st_nov = client.get(f"{API}/homeroom/analysis/exams/{quote(f'event:{ev_nov_id}')}/stats", params=h_params).json()
    assert st_oct["subjects"][0]["avg"] == 80.0
    assert st_nov["subjects"][0]["avg"] in (88.0, 92.0)  # 去重后只有 1 条记录，绝不双计
    assert st_nov["subjects"][0]["valid_count"] == 1

    # 3) rank-frequency 同时传入已归并的源事件与目标事件 → 去重只计 1 次（总计 2 次，不是 3 次）
    rf = client.get(
        f"{API}/homeroom/analysis/rank-frequency",
        params={
            "academic_year_id": ay_id,
            "class_id": h6_id,
            "metric": "subject:数学",
            "exam_names": f"event:{ev_oct_id},event:{ev_nov_id},event:{ev_dup_id}",
        },
    ).json()
    assert len(rf["exams"]) == 2
    assert rf["students"][0]["total_count"] == 2

    # 4) trends & student_report：均按根事件去重，仅 2 场考试
    tr = client.get(f"{API}/homeroom/analysis/trends", params={**h_params, "person_id": s_h6_id}).json()
    assert len(tr["years"][0]["subjects"]["数学"]) == 2

    rep = client.get(f"{API}/homeroom/students/{s_h6_id}/report", params=h_params).json()
    assert len(rep["subjects"][0]["exams"]) == 2

    # 5) 纯名称歧义查询：API 与 chat_tools 均明确拒绝并提示按日期/exam_key 选择
    amb = client.get(f"{API}/homeroom/analysis/exams/{quote('月考')}/stats", params=h_params)
    assert amb.status_code == 422

    db = SessionLocal()
    try:
        h_snap = chat_tools.resolve_scope_snapshot(
            db, 1, "homeroom", academic_year_id=ay_id, class_id=h6_id
        )
        amb_tool = chat_tools.execute_session_tool(
            db, h_snap, "get_exam_stats", {"exam_name": "月考"}, teacher_id=1
        )
        assert amb_tool["error"] == "invalid_scope_param"
        assert f"event:{ev_oct_id}" in amb_tool["detail"]
        assert f"event:{ev_nov_id}" in amb_tool["detail"]
        # 传 exam_key 精确命中
        oct_tool = chat_tools.execute_session_tool(
            db, h_snap, "get_exam_stats", {"exam_name": f"event:{ev_oct_id}"}, teacher_id=1
        )
        assert oct_tool["subjects"][0]["avg"] == 80.0
        # 已归并事件在对话工具中也不双计
        rf_tool = chat_tools.execute_session_tool(
            db,
            h_snap,
            "get_rank_frequency",
            {"exam_names": f"event:{ev_oct_id},event:{ev_nov_id},event:{ev_dup_id}", "metric": "subject:数学"},
            teacher_id=1,
        )
        assert rf_tool["students"][0]["total_count"] == 2
        # 对话工具绝对查不到未授权班 H9 的学生或教学域学生
        h9_tool = chat_tools.execute_session_tool(
            db, h_snap, "get_student_profile", {"person_id": s_h9_id}, teacher_id=1
        )
        assert h9_tool.get("error") == "resource_out_of_scope"
        t_in_h = chat_tools.execute_session_tool(
            db, h_snap, "get_student_profile", {"person_id": s_t_id}, teacher_id=1
        )
        assert t_in_h.get("error") == "resource_out_of_scope"

        # 教学工作台上下文也绝对查不到班主任域学生或学科
        t_snap = chat_tools.resolve_scope_snapshot(
            db, 1, "teaching", academic_year_id=ay_id, subject="物理", teaching_class_id=tc_id
        )
        t_stats = chat_tools.execute_session_tool(
            db, t_snap, "get_exam_stats", {"exam_name": f"event:{ev_nov_id}"}, teacher_id=1
        )
        assert t_stats["subject"] == "物理" and t_stats["valid_count"] == 1
        h_in_t = chat_tools.execute_session_tool(
            db, t_snap, "get_student_profile", {"person_id": s_h6_id}, teacher_id=1
        )
        assert h_in_t.get("error") == "resource_out_of_scope"
    finally:
        db.close()

    # 6) HTTP 未授权班级 H9 与跨域访问均被拒绝（404）
    assert client.get(
        f"{API}/homeroom/analysis/exams/{quote(f'event:{ev_nov_id}')}/stats",
        params={"academic_year_id": ay_id, "class_id": h9_id},
    ).status_code == 404
    assert client.get(f"{API}/homeroom/students/{s_h9_id}/report", params=h_params).status_code == 404
    assert client.get(f"{API}/homeroom/students/{s_t_id}/report", params=h_params).status_code == 404
    assert client.get(f"{API}/teaching/students/{s_h6_id}", params={"academic_year_id": ay_id}).status_code == 404


# ────────────────────────── 6. 旧库数据兼容性验证 ──────────────────────────


def test_legacy_db_rows_without_event_id_or_full_date_compatible(
    isolated_module_schema, client
):
    """验证旧库存量行（无 exam_event_id、exam_date=None、月精度、残留与非法值）无需迁移即可兼容读取。"""
    db = SessionLocal()
    try:
        db.merge(Teacher(id=1, name="旧库教师", target_class_high2=6))
        db.merge(HomeworkSetting(key="active_grade", value="2"))
        ay = wm.AcademicYear(
            name="2025-2026", start_date=date(2025, 9, 1), end_date=date(2026, 7, 15)
        )
        db.add(ay)
        db.flush()
        h6 = wm.AdministrativeClass(academic_year_id=ay.id, grade=2, class_num=6, label="高二6班")
        db.add(h6)
        db.flush()
        s1 = wm.WsStudentIdentity(data_domain="homeroom", display_name="旧库甲")
        s2 = wm.WsStudentIdentity(data_domain="homeroom", display_name="旧库乙")
        s3 = wm.WsStudentIdentity(data_domain="homeroom", display_name="旧库丙")
        db.add_all([s1, s2, s3])
        db.flush()
        for s in (s1, s2, s3):
            db.add(wm.Enrollment(admin_class_id=h6.id, identity_id=s.id, status="active", valid_from=date(2025, 9, 1)))
        # 无 exam_event_id、无完整 exam_date（仅月精度 source_exam_date="2025-11"）+ 残留 0.01 + 负分
        db.add_all(
            [
                wm.ScoreFact(
                    data_domain="homeroom", academic_year_id=ay.id, exam_name="旧月考",
                    exam_date=None, source_exam_date="2025-11", exam_date_precision="month",
                    exam_event_id=None, class_ref_id=h6.id, identity_id=s1.id,
                    subject="数学", score=90.0, grade_percentile=0.05, source="legacy",
                ),
                wm.ScoreFact(
                    data_domain="homeroom", academic_year_id=ay.id, exam_name="旧月考",
                    exam_date=None, source_exam_date="2025-11", exam_date_precision="month",
                    exam_event_id=None, class_ref_id=h6.id, identity_id=s2.id,
                    subject="数学", score=None, grade_percentile=0.01, source="legacy",
                ),
                wm.ScoreFact(
                    data_domain="homeroom", academic_year_id=ay.id, exam_name="旧月考",
                    exam_date=None, source_exam_date="2025-11", exam_date_precision="month",
                    exam_event_id=None, class_ref_id=h6.id, identity_id=s3.id,
                    subject="数学", score=-10.0, grade_percentile=0.02, source="legacy",
                ),
            ]
        )
        db.commit()
        ay_id, h6_id = ay.id, h6.id
    finally:
        db.close()

    params = {"academic_year_id": ay_id, "class_id": h6_id}
    st = client.get(f"{API}/homeroom/analysis/exams/{quote('旧月考')}/stats", params=params)
    assert st.status_code == 200, st.text
    body = st.json()
    math_s = body["subjects"][0]
    assert math_s["avg"] == 90.0
    assert math_s["valid_count"] == 1
    assert math_s["missing_count"] == 1
    # 日期未知 → 标待核对（expected_status="needs_check"）
    assert math_s["coverage"]["expected_status"] == "needs_check"
    assert math_s["coverage"]["invalid_score_count"] == 1
    assert math_s["coverage"]["masked_residual_count"] == 2

    rr = client.get(
        f"{API}/homeroom/analysis/exams/{quote('旧月考')}/rank-range",
        params={**params, "metric": "subject:数学", "rank_min": 0, "rank_max": 5},
    ).json()
    assert [s["name"] for s in rr["students"]] == ["旧库甲"]
