"""Issue #5 (A3) 验收与回归测试：
1. 10 人均分 90 和 40 人均分 70 得到 74；缺人数时展示 80 且不标年级均分；有效 0 分班不被丢弃。
2. 优先同范围官方汇总；官方覆盖不全、同人重叠、仅任教班样本、不同卷别均不冒充全级。
3. 150 分卷均分 120 不截顶，解析满分元数据并原样保留；满分不明返回 None。
4. 自算分布中位数与中间 50% 区间（P25–P75），列明算法（linear_r7）；n<4 不造四分位区间。
5. 各类排名（系统班型内排名 vs 原表校名次）与学校切线标明来源，人数可追溯到对应范围，AI 工具与 HTTP 端点同源同果。
"""

from datetime import date
from io import BytesIO
from urllib.parse import quote
import itertools

import pytest
from openpyxl import Workbook

from app.analysis import class_compare_stats as ccs
from app.db.models import Base, SessionLocal, Teacher, engine
from app.db.workspace_models import (
    AcademicYear,
    AdministrativeClass,
    Enrollment,
    ScoreFact,
    TeachingClass,
    TeachingClassMember,
    TeachingClassQuality,
    TeachingExamScope,
    WorkspaceClassAverage,
    WsStudentIdentity,
)
from app.ingest.teaching_platform import GRADE_LABELS, parse as parse_platform

PLATFORM_API = "/api/v1/teaching/platform"
V1_API = "/api/v1"
_counter = itertools.count(1)


def _xlsx(rows, merges=()):
    wb = Workbook()
    ws = wb.active
    for row in rows:
        ws.append(row)
    for area in merges:
        ws.merge_cells(area)
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _make_quality_xlsx(
    *,
    grade=1,
    kind="administrative",
    class_rows=(),
    extra_summary_rows=(),
    include_paper=False,
    include_full_score=False,
    band_upper=100,
):
    prefix = ["班级类型"] if kind == "administrative" else []
    top = prefix + ["班级", "任课教师" if kind == "administrative" else "任教老师"]
    sub = list(top)
    if include_paper:
        top.append("卷别")
        sub.append("卷别")
    if include_full_score:
        top.append("满分")
        sub.append("满分")
    count_start = len(top) + 1
    top += ["人数", None]
    sub += ["应考", "实考"]
    if grade == 1:
        top += ["总分", "平均分", "标准差", "最高分", "最低分"]
        sub += ["总分", "平均分", "标准差", "最高分", "最低分"]
        bands = [
            f"优秀人数（{band_upper}-85）",
            "良好人数（84-75）",
            "合格人数（74-60）",
            "低分人数（40分以下）",
        ]
    else:
        avg_start = len(top) + 1
        top += ["平均分", None, "标准差"]
        sub += ["原始", "等级", "标准差"]
        bands = list(GRADE_LABELS.values())
    for b in bands:
        top += [b if grade == 1 else "等级人数及比率", None]
        sub += ["人数" if grade == 1 else b, "比率"]
    rows = [top, sub]
    for item in class_rows:
        row = ([item.get("class_type", "平行班")] if kind == "administrative" else []) + [
            item["label"],
            item.get("teacher"),
        ]
        if include_paper:
            row.append(item.get("paper_type"))
        if include_full_score:
            row.append(item.get("full_score"))
        expected = item.get("expected_count", item.get("actual_count"))
        actual = item.get("actual_count")
        avg = item.get("raw_avg")
        row += [expected, actual]
        if grade == 1:
            score_sum = avg * actual if avg is not None and actual is not None else None
            row += [
                score_sum,
                avg,
                item.get("stddev", 8),
                item.get("max_score", avg),
                item.get("min_score", avg),
            ]
        else:
            row += [avg, item.get("grade_avg", 55), item.get("stddev", 8)]
        for b in bands:
            cnt = item.get("band_count", actual or 0) if b == bands[0] else 0
            row += [cnt, 1 if b == bands[0] and cnt else 0]
        rows.append(row)
    for summary in extra_summary_rows:
        rows.append(summary)
    from openpyxl.utils import get_column_letter as col

    merges = [f"{col(count_start)}1:{col(count_start + 1)}1"]
    if grade != 1:
        merges.append(f"{col(avg_start)}1:{col(avg_start + 1)}1")
    return _xlsx(rows, merges)


# ────────────────────── 1. 纯算法单元测试（核心数学与边界） ──────────────────────


def test_weighted_unweighted_and_valid_zero_rules():
    # 验收 1a：10 人均分 90 + 40 人均分 70 = 74
    ref, warnings = ccs.compute_reference_mean(
        [
            {"id": "administrative:1", "class_label": "1班", "value": 90.0, "actual_count": 10, "source": "official", "class_kind": "administrative"},
            {"id": "administrative:2", "class_label": "2班", "value": 70.0, "actual_count": 40, "source": "official", "class_kind": "administrative"},
        ]
    )
    assert ref is not None
    assert ref["value"] == 74.0
    assert ref["method"] == "weighted_classes"
    assert ref["denominator"] == 50
    assert ref["denominator_type"] == "examinees"
    assert ref["can_claim_grade"] is True
    assert warnings == []

    # 验收 1b：缺人数时展示 80，且不标年级均分，明确标「各班均分的平均」
    ref_no_cnt, w_no_cnt = ccs.compute_reference_mean(
        [
            {"id": "administrative:1", "class_label": "1班", "value": 90.0, "actual_count": None, "source": "official", "class_kind": "administrative"},
            {"id": "administrative:2", "class_label": "2班", "value": 70.0, "actual_count": None, "source": "official", "class_kind": "administrative"},
        ]
    )
    assert ref_no_cnt is not None
    assert ref_no_cnt["value"] == 80.0
    assert ref_no_cnt["method"] == "unweighted_class_mean"
    assert ref_no_cnt["can_claim_grade"] is False
    assert "各班均分的平均" in ref_no_cnt["label"]
    assert "年级均分" not in ref_no_cnt["label"]
    assert ref_no_cnt["denominator"] == 2
    assert ref_no_cnt["denominator_type"] == "classes"
    assert any("各班均分的平均" in m for m in w_no_cnt)

    # 验收 1c：有效 0 分班（10 人均分 0）不被丢弃 → (900 + 2800 + 0) / 60 = 61.6667
    ref_zero, _ = ccs.compute_reference_mean(
        [
            {"id": "administrative:1", "class_label": "1班", "value": 90.0, "actual_count": 10, "source": "official", "class_kind": "administrative"},
            {"id": "administrative:2", "class_label": "2班", "value": 70.0, "actual_count": 40, "source": "official", "class_kind": "administrative"},
            {"id": "administrative:3", "class_label": "3班", "value": 0.0, "actual_count": 10, "source": "official", "class_kind": "administrative"},
        ]
    )
    assert ref_zero["value"] == pytest.approx(61.6667, abs=1e-4)
    assert ref_zero["denominator"] == 60
    assert ref_zero["participating_class_count"] == 3

    # 缺人数时有效 0 分班同样不被丢弃 → (90 + 70 + 0) / 3 = 53.3333
    ref_zero_no_cnt, _ = ccs.compute_reference_mean(
        [
            {"id": "administrative:1", "class_label": "1班", "value": 90.0, "actual_count": None, "source": "official", "class_kind": "administrative"},
            {"id": "administrative:2", "class_label": "2班", "value": 70.0, "actual_count": None, "source": "official", "class_kind": "administrative"},
            {"id": "administrative:3", "class_label": "3班", "value": 0.0, "actual_count": None, "source": "official", "class_kind": "administrative"},
        ]
    )
    assert ref_zero_no_cnt["value"] == pytest.approx(53.3333, abs=1e-4)
    assert ref_zero_no_cnt["participating_class_count"] == 3

    # 显式实考 0 人班（actual_count=0）不参与加权和排名
    ref_empty_cls, _ = ccs.compute_reference_mean(
        [
            {"id": "administrative:1", "class_label": "1班", "value": 90.0, "actual_count": 10, "source": "official", "class_kind": "administrative"},
            {"id": "administrative:2", "class_label": "2班", "value": 70.0, "actual_count": 40, "source": "official", "class_kind": "administrative"},
            {"id": "administrative:3", "class_label": "3班", "value": 0.0, "actual_count": 0, "source": "official", "class_kind": "administrative"},
        ]
    )
    assert ref_empty_cls["value"] == 74.0
    assert ref_empty_cls["denominator"] == 50
    ranks = ccs.min_ranks_for_classes([("1", 90.0, 10), ("2", 0.0, 10), ("3", 0.0, 0), ("4", None, 10)])
    assert ranks == {"1": 1, "2": 2, "3": None, "4": None}


def test_guardrails_incomplete_overlap_sample_and_mixed_papers():
    # 官方覆盖不全不冒充全级
    ref_partial, w_partial = ccs.compute_reference_mean(
        [
            {"id": "administrative:1", "class_label": "1班", "value": 90.0, "actual_count": 10, "source": "official", "class_kind": "administrative"},
            {"id": "administrative:2", "class_label": "2班", "value": None, "actual_count": None, "source": "unavailable", "class_kind": "administrative"},
        ],
        expected_total_classes=2,
    )
    assert ref_partial["can_claim_grade"] is False
    assert ref_partial["coverage_complete"] is False
    assert "覆盖不全" in ref_partial["label"]
    assert any("覆盖不全" in m for m in w_partial)

    # 同人重叠（行政班 + 教学班混合，或显式重叠标志）阻断合并
    ref_mix, w_mix = ccs.compute_reference_mean(
        [
            {"id": "administrative:1", "class_label": "1班", "value": 90.0, "actual_count": 10, "source": "official", "class_kind": "administrative"},
            {"id": "teaching:A", "class_label": "物理A", "value": 70.0, "actual_count": 40, "source": "official", "class_kind": "teaching"},
        ]
    )
    assert ref_mix is None
    assert any("重叠" in m for m in w_mix)

    ref_overlap, w_overlap = ccs.compute_reference_mean(
        [
            {"id": "teaching:A", "class_label": "物理A", "value": 90.0, "actual_count": 10, "source": "estimated", "class_kind": "teaching"},
            {"id": "teaching:B", "class_label": "物理B", "value": 70.0, "actual_count": 40, "source": "estimated", "class_kind": "teaching"},
        ],
        has_population_overlap=True,
    )
    assert ref_overlap is None
    assert any("同人重叠" in m for m in w_overlap)

    # 仅任教班样本（estimated）不冒充全级
    ref_sample, _ = ccs.compute_reference_mean(
        [
            {"id": "teaching:A", "class_label": "物理A", "value": 90.0, "actual_count": 10, "source": "estimated", "class_kind": "teaching"},
            {"id": "teaching:B", "class_label": "物理B", "value": 70.0, "actual_count": 40, "source": "estimated", "class_kind": "teaching"},
        ]
    )
    assert ref_sample["value"] == 74.0
    assert ref_sample["can_claim_grade"] is False
    assert "非全级" in ref_sample["label"]

    # 不同卷别（A卷 vs B卷）阻断合并
    ref_paper, w_paper = ccs.compute_reference_mean(
        [
            {"id": "administrative:1", "class_label": "1班", "value": 90.0, "actual_count": 10, "source": "official", "class_kind": "administrative", "paper_type": "A卷"},
            {"id": "administrative:2", "class_label": "2班", "value": 70.0, "actual_count": 40, "source": "official", "class_kind": "administrative", "paper_type": "B卷"},
        ]
    )
    assert ref_paper is None
    assert any("不同卷别" in m for m in w_paper)


def test_distribution_quantiles_r7_and_small_n():
    # [60, 70, 80, 90] -> R-7: Q1=67.5, Median=75.0, Q3=82.5
    d4 = ccs.compute_distribution_stats([90, 60, None, 80, 70])
    assert d4["valid_count"] == 4
    assert d4["avg"] == 75.0
    assert d4["median"] == 75.0
    assert d4["q1"] == 67.5 and d4["q3"] == 82.5
    assert d4["quantile_method"] == "linear_r7"
    assert d4["small_sample"] is True

    # n < 4 -> 中位数有效，中间 50% 区间置 None
    d3 = ccs.compute_distribution_stats([0.0, 50.0, 100.0])
    assert d3["valid_count"] == 3
    assert d3["min"] == 0.0 and d3["median"] == 50.0
    assert d3["q1"] is None and d3["q3"] is None


# ────────────────────── 2. 教学平台 HTTP API 集成验收 ──────────────────────


@pytest.fixture
def platform_env(client):
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    n = next(_counter)
    db = SessionLocal()
    db.merge(Teacher(id=1, name="合成教师"))
    ay = AcademicYear(name=f"Issue5合成学年{n}", start_date=date(2030, 9, 1), end_date=date(2031, 8, 31))
    db.add(ay)
    db.flush()
    tc1 = TeachingClass(academic_year_id=ay.id, subject="物理", grade=1, label="物理1班")
    tc2 = TeachingClass(academic_year_id=ay.id, subject="物理", grade=1, label="物理2班")
    db.add_all([tc1, tc2])
    db.commit()
    yield {"client": client, "db": db, "year": ay.id, "tc1": tc1.id, "tc2": tc2.id}
    db.close()


def _platform_import(env, files, *, grade=1, exam_name="合成期中"):
    form = {
        "academic_year_id": str(env["year"]),
        "grade": str(grade),
        "subject": "物理",
        "exam_name": exam_name,
        "exam_date": "2030-11-01",
        "operation": "initial",
    }
    r = env["client"].post(
        f"{PLATFORM_API}/imports/preview",
        data=form,
        files=[
            ("files", (name, data, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"))
            for name, data in files
        ],
    )
    assert r.status_code == 200, r.text
    token = r.json()["token"]
    c = env["client"].post(
        f"{PLATFORM_API}/imports/confirm",
        json={"token": token, "accept_roster_changes": True},
    )
    assert c.status_code == 200, c.text
    return c.json()["exam_id"]


def test_platform_weighted_74_valid_zero_and_150_full_score(platform_env):
    # 1) 10 人均分 90 + 40 人均分 70 = 74；150 分卷均分 120 不截顶
    xlsx_weighted = _make_quality_xlsx(
        grade=1,
        kind="administrative",
        class_rows=[
            {"label": "1", "class_type": "平行班", "actual_count": 10, "expected_count": 10, "raw_avg": 90.0},
            {"label": "2", "class_type": "平行班", "actual_count": 40, "expected_count": 40, "raw_avg": 70.0},
        ],
    )
    exam_id = _platform_import(platform_env, [("高一行政班质量.xlsx", xlsx_weighted)], exam_name="加权期中")
    body = platform_env["client"].get(f"{PLATFORM_API}/exams/{exam_id}/compare").json()
    assert body["overall"]["raw"]["value"] == 74.0
    assert body["overall"]["raw"]["method"] == "weighted_classes"
    assert body["overall"]["raw"]["denominator"] == 50
    by_label = {c["class_label"]: c for c in body["classes"]}
    assert by_label["1"]["raw_diff"] == 16.0 and by_label["2"]["raw_diff"] == -4.0
    assert by_label["1"]["raw_rank"] == 1 and by_label["2"]["raw_rank"] == 2

    # 2) 150 分卷均分 120 不截顶（从「优秀人数（150-85）」及满分列解析 full_score=150）
    xlsx_150 = _make_quality_xlsx(
        grade=1,
        kind="administrative",
        include_full_score=True,
        band_upper=150,
        class_rows=[
            {"label": "1", "class_type": "平行班", "actual_count": 20, "expected_count": 20, "raw_avg": 120.0, "max_score": 145.0, "full_score": 150},
            {"label": "2", "class_type": "平行班", "actual_count": 20, "expected_count": 20, "raw_avg": 0.0, "max_score": 0.0, "full_score": 150},
        ],
    )
    exam_150 = _platform_import(platform_env, [("高一行政班150分.xlsx", xlsx_150)], exam_name="150分期中")
    body150 = platform_env["client"].get(f"{PLATFORM_API}/exams/{exam_150}/compare").json()
    assert body150["exam"]["full_score"] == 150.0
    # 有效 0 分班（20 人 0 分）不被丢弃：(120*20 + 0*20)/40 = 60.0
    assert body150["overall"]["raw"]["value"] == 60.0
    assert body150["overall"]["raw"]["denominator"] == 40
    by_label150 = {c["class_label"]: c for c in body150["classes"]}
    assert by_label150["1"]["raw_avg"] == 120.0 and by_label150["1"]["raw_diff"] == 60.0
    assert by_label150["2"]["raw_avg"] == 0.0 and by_label150["2"]["raw_diff"] == -60.0
    assert by_label150["2"]["raw_rank"] == 2


def test_platform_missing_counts_and_mixed_papers_and_separate_groups(platform_env):
    # 1) 缺人数时展示 80（各班均分的平均）且不标年级均分
    xlsx_no_cnt = _make_quality_xlsx(
        grade=1,
        kind="administrative",
        class_rows=[
            {"label": "1", "class_type": "平行班", "actual_count": None, "expected_count": None, "raw_avg": 90.0},
            {"label": "2", "class_type": "平行班", "actual_count": None, "expected_count": None, "raw_avg": 70.0},
        ],
    )
    exam_no_cnt = _platform_import(platform_env, [("缺人数行政班.xlsx", xlsx_no_cnt)], exam_name="缺人数考")
    body = platform_env["client"].get(f"{PLATFORM_API}/exams/{exam_no_cnt}/compare").json()
    assert body["overall"]["raw"]["value"] == 80.0
    assert body["overall"]["raw"]["method"] == "unweighted_class_mean"
    assert body["overall"]["raw"]["can_claim_grade"] is False
    assert "各班均分的平均" in body["overall"]["raw"]["label"]

    # 2) 不同卷别（A卷 vs B卷）阻断合并冒充全级
    xlsx_papers = _make_quality_xlsx(
        grade=1,
        kind="administrative",
        include_paper=True,
        class_rows=[
            {"label": "1", "class_type": "平行班", "paper_type": "A卷", "actual_count": 20, "raw_avg": 90.0},
            {"label": "2", "class_type": "平行班", "paper_type": "B卷", "actual_count": 20, "raw_avg": 70.0},
        ],
    )
    exam_papers = _platform_import(platform_env, [("分卷行政班.xlsx", xlsx_papers)], exam_name="分卷考")
    body_p = platform_env["client"].get(f"{PLATFORM_API}/exams/{exam_papers}/compare").json()
    assert body_p["overall"]["raw"] is None
    assert body_p["exam"]["paper_types"] == ["A卷", "B卷"]
    assert any("不同卷别" in w for w in body_p["warnings"])

    # 3) 同时导入行政班和教学班：分开 groups，顶层 overall 为 None，行政班组内正常加权 74，教学班无汇总不冒充全级
    xlsx_admin = _make_quality_xlsx(
        grade=2,
        kind="administrative",
        class_rows=[
            {"label": "1", "class_type": "平行班", "actual_count": 10, "raw_avg": 90.0, "grade_avg": 64.0},
            {"label": "2", "class_type": "平行班", "actual_count": 40, "raw_avg": 70.0, "grade_avg": 58.0},
        ],
    )
    xlsx_teach = _make_quality_xlsx(
        grade=2,
        kind="teaching",
        class_rows=[
            {"label": "物理A", "actual_count": 25, "raw_avg": 75.0, "grade_avg": 61.0},
            {"label": "物理B", "actual_count": 25, "raw_avg": 73.0, "grade_avg": 58.0},
        ],
    )
    exam_both = _platform_import(
        platform_env,
        [("高二行政班质量.xlsx", xlsx_admin), ("高二教学班质量.xlsx", xlsx_teach)],
        grade=2,
        exam_name="双表期中",
    )
    body_b = platform_env["client"].get(f"{PLATFORM_API}/exams/{exam_both}/compare").json()
    assert body_b["overall"]["raw"] is None
    by_kind = {g["class_kind"]: g for g in body_b["groups"]}
    assert set(by_kind) == {"administrative", "teaching"}
    assert by_kind["administrative"]["overall"]["raw"]["value"] == 74.0
    assert by_kind["teaching"]["overall"]["raw"] is None
    assert any("行政班与教学班存在同人重叠" in w for w in body_b["warnings"])


# ────────────────────── 3. 班主任 & 教学分析端点集成验收 ──────────────────────


def test_homeroom_official_ranks_and_self_computed_quantiles(client, v1_seed):
    s = v1_seed
    db = SessionLocal()
    try:
        # 1) 写入带官方校名次与有效 0 分班的班级均分表
        for cnum, ctype, avg, off_rank in (
            (6, "平行班", 440.0, 2),
            (7, "平行班", 0.0, 5),  # 有效 0 分班不被丢弃
            (8, "实验班", 480.0, 1),
        ):
            db.add(
                WorkspaceClassAverage(
                    data_domain="homeroom",
                    academic_year_id=s.ay_id,
                    exam_name="Issue5均分考",
                    exam_date=date(2025, 12, 10),
                    grade=2,
                    class_type=ctype,
                    class_num=cnum,
                    teacher_name="合成师",
                    subject_averages={"语文": 120.0 if cnum != 7 else 0.0, "物理_等级": 61.0},
                    total_averages={"3+3": {"均分": avg, "校名次": off_rank}, "+3": {"均分": 180.0}},
                    source="issue5-test",
                )
            )
        # 2) 为教学班构造跨班同人重叠测试场景（同一学生在 T6 和 T8 均有成绩）
        db.add(
            TeachingClassMember(
                teaching_class_id=s.t8_id,
                identity_id=s.jia_t_id,
                valid_from=date(2025, 9, 1),
            )
        )
        db.add(
            ScoreFact(
                data_domain="teaching",
                academic_year_id=s.ay_id,
                exam_name="Issue5重叠考",
                exam_date=date(2025, 12, 12),
                class_ref_id=s.t6_id,
                identity_id=s.jia_t_id,
                subject="物理",
                score=120.0,
                source="issue5-test",
            )
        )
        db.add(
            ScoreFact(
                data_domain="teaching",
                academic_year_id=s.ay_id,
                exam_name="Issue5重叠考",
                exam_date=date(2025, 12, 12),
                class_ref_id=s.t8_id,
                identity_id=s.wu_t_id,
                subject="物理",
                score=80.0,
                source="issue5-test",
            )
        )
        db.commit()
    finally:
        db.close()

    # 检查班主任 class-averages：官方校名次与系统班型内排名分开，有效 0 分班保留排名
    r_avg = client.get(
        f"{V1_API}/homeroom/analysis/exams/{quote('Issue5均分考')}/class-averages",
        params={"academic_year_id": s.ay_id, "class_id": s.h6_id},
    )
    assert r_avg.status_code == 200, r_avg.text
    avg_body = r_avg.json()
    by_num = {row["class_num"]: row for row in avg_body["rows"]}
    assert by_num[6]["total_ranks"]["3+3"] == 1
    assert by_num[7]["total_ranks"]["3+3"] == 2  # 有效 0 分班不被丢弃
    assert by_num[8]["total_ranks"]["3+3"] == 1  # 实验班独立排名
    assert by_num[6]["official_total_ranks"]["3+3"] == 2
    assert by_num[8]["official_total_ranks"]["3+3"] == 1
    assert "校名次" not in by_num[6]["totals"]["3+3"]
    assert avg_body["full_scores"]["物理_等级"] == 70.0
    assert avg_body["full_scores"]["__total__+3"] == 210.0
    assert avg_body["full_scores"]["语文"] is None  # 未显式配置满分不猜测
    assert avg_body["source_metadata"]["has_official_ranks"] is True

    # 检查班主任 stats 自算中位数与算法标注
    from tests.v1.conftest import EXAM_E1

    r_hstats = client.get(
        f"{V1_API}/homeroom/analysis/exams/{quote(EXAM_E1)}/stats",
        params={"academic_year_id": s.ay_id, "class_id": s.h6_id},
    )
    assert r_hstats.status_code == 200
    hstats = r_hstats.json()
    assert hstats["subjects"][0]["median"] is not None
    assert hstats["subjects"][0]["quantile_method"] == "linear_r7"

    # 检查教学 class-compare：非重叠考试给出仅任教班样本加权均分且不冒充全级
    r_tcmp = client.get(
        f"{V1_API}/teaching/analysis/class-compare",
        params={"exam_name": EXAM_E1, "academic_year_id": s.ay_id},
    )
    assert r_tcmp.status_code == 200
    tcmp = r_tcmp.json()
    assert all(c["source"] == "estimated" for c in tcmp["classes"])
    assert tcmp["sample_summary"]["can_claim_grade"] is False
    assert "非全级" in tcmp["sample_summary"]["label"]
    # A1 统一口径：应考状态已确认的班返回具体 expected_count，待核对班（如空班/漏导）按 A1 规则留空
    assert any(c["expected_count"] is not None for c in tcmp["classes"])
    assert all(
        c["expected_count"] is None or c["expected_count"] >= c["member_count"]
        for c in tcmp["classes"]
    )


def test_full_score_conflict_without_paper_type_and_same_150_ok(platform_env):
    """PR #31 P1 回归：
    1) 卷别留空但甲班满分 100（10人均分90）、乙班满分 150（40人均分120）时，
       严禁跨满分输出全级均分 114、原始分排名或均差，并提示原因；
    2) 两班同为 150 分卷时，均分 120、加权 114 与排名/均差均正常展示。
    """
    client = platform_env["client"]

    # 1) 卷别为空、满分冲突（100 vs 150）
    wb_conflict = _make_quality_xlsx(
        grade=2,
        kind="administrative",
        include_full_score=True,
        class_rows=[
            {"label": "甲班", "class_type": "平行班", "teacher": "合成甲师", "expected_count": 10, "actual_count": 10, "raw_avg": 90.0, "grade_avg": 64.0, "full_score": 100.0},
            {"label": "乙班", "class_type": "平行班", "teacher": "合成乙师", "expected_count": 40, "actual_count": 40, "raw_avg": 120.0, "grade_avg": 67.0, "full_score": 150.0},
        ],
    )
    eid_conflict = _platform_import(
        platform_env, [("满分冲突.xlsx", wb_conflict)], grade=2, exam_name="PR31满分冲突考"
    )
    r_conflict = client.get(f"{PLATFORM_API}/exams/{eid_conflict}/compare")
    assert r_conflict.status_code == 200, r_conflict.text
    body = r_conflict.json()

    assert body["exam"]["full_score"] is None
    assert body["overall"]["raw"] is None
    assert body["groups"][0]["overall"]["raw"] is None
    assert body["groups"][0]["mixed_full_scores"] is True
    by_label = {c["class_label"]: c for c in body["classes"]}
    assert by_label["甲班"]["full_score"] == 100.0
    assert by_label["乙班"]["full_score"] == 150.0
    assert by_label["甲班"]["raw_rank"] is None
    assert by_label["乙班"]["raw_rank"] is None
    assert by_label["甲班"]["raw_diff"] is None
    assert by_label["乙班"]["raw_diff"] is None
    assert any("不同满分" in w and "100" in w and "150" in w for w in body["warnings"])
    assert any("不同满分" in w for w in body["groups"][0]["warnings"])

    # 2) 同为 150 分卷（卷别同样留空），均分 120 与加权 114、排名/均差正常展示
    wb_same_150 = _make_quality_xlsx(
        grade=2,
        kind="administrative",
        include_full_score=True,
        class_rows=[
            {"label": "甲班", "class_type": "平行班", "teacher": "合成甲师", "expected_count": 10, "actual_count": 10, "raw_avg": 90.0, "grade_avg": 64.0, "full_score": 150.0},
            {"label": "乙班", "class_type": "平行班", "teacher": "合成乙师", "expected_count": 40, "actual_count": 40, "raw_avg": 120.0, "grade_avg": 67.0, "full_score": 150.0},
        ],
    )
    eid_150 = _platform_import(
        platform_env, [("同为150.xlsx", wb_same_150)], grade=2, exam_name="PR31同为150分考"
    )
    r_150 = client.get(f"{PLATFORM_API}/exams/{eid_150}/compare")
    assert r_150.status_code == 200, r_150.text
    ok = r_150.json()

    assert ok["exam"]["full_score"] == 150.0
    assert ok["overall"]["raw"]["value"] == 114.0
    assert ok["overall"]["raw"]["can_claim_grade"] is True
    assert ok["groups"][0]["mixed_full_scores"] is False
    ok_by = {c["class_label"]: c for c in ok["classes"]}
    assert ok_by["乙班"]["raw_avg"] == 120.0
    assert ok_by["乙班"]["raw_rank"] == 1
    assert ok_by["甲班"]["raw_rank"] == 2
    assert ok_by["乙班"]["raw_diff"] == 6.0
    assert ok_by["甲班"]["raw_diff"] == -24.0


def test_estimated_overlap_before_dedup_and_invalid_score_not_absent(platform_env):
    """PR #31 P2 回归：
    1) 同一学生跨两个任教教学班时，须在跨班去重前检出同人重叠，阻断合并均分并置空合并人数；
    2) 含无效成绩（负分，status=invalid_score）与明确缺考（score=None，status=absent）时，
       sample_stats.missing_count 只计明确缺考，不把无效成绩虚增进缺考人数。
    """
    client = platform_env["client"]
    ay_id = platform_env["year"]
    tc1_id = platform_env["tc1"]
    tc2_id = platform_env["tc2"]
    db = SessionLocal()
    try:
        exam = TeachingExamScope(
            academic_year_id=ay_id,
            grade=1,
            subject="物理",
            exam_name="PR31样本重叠与无效分考",
            exam_date=date(2030, 11, 20),
            class_snapshot=[
                {"class_kind": "teaching", "class_label": "物理1班", "class_type": None, "teacher_name": "合成教师", "managed_class_id": tc1_id},
                {"class_kind": "teaching", "class_label": "物理2班", "class_type": None, "teacher_name": "合成教师", "managed_class_id": tc2_id},
            ],
            aggregates=[],
        )
        db.add(exam)
        db.flush()
        exam_id = exam.id

        # S_shared 同时在 tc1 和 tc2 名册且两班均有成绩
        s_shared = WsStudentIdentity(data_domain="teaching", display_name="合成重人")
        s_valid_1 = WsStudentIdentity(data_domain="teaching", display_name="合成实考甲")
        s_invalid_1 = WsStudentIdentity(data_domain="teaching", display_name="合成无效分")
        s_absent_1 = WsStudentIdentity(data_domain="teaching", display_name="合成真缺考")
        s_valid_2 = WsStudentIdentity(data_domain="teaching", display_name="合成实考乙")
        db.add_all([s_shared, s_valid_1, s_invalid_1, s_absent_1, s_valid_2])
        db.flush()

        for tc_id, ident in (
            (tc1_id, s_shared),
            (tc1_id, s_valid_1),
            (tc1_id, s_invalid_1),
            (tc1_id, s_absent_1),
            (tc2_id, s_shared),
            (tc2_id, s_valid_2),
        ):
            db.add(
                TeachingClassMember(
                    teaching_class_id=tc_id,
                    identity_id=ident.id,
                    valid_from=date(2030, 9, 1),
                )
            )

        for tc_id, ident, sc in (
            (tc1_id, s_shared, 90.0),
            (tc1_id, s_valid_1, 80.0),
            (tc1_id, s_invalid_1, -5.0),  # invalid_score，不能算缺考
            (tc1_id, s_absent_1, None),   # absent，算 1 人缺考
            (tc2_id, s_valid_2, 70.0),
        ):
            db.add(
                ScoreFact(
                    data_domain="teaching",
                    academic_year_id=ay_id,
                    exam_name="PR31样本重叠与无效分考",
                    exam_date=date(2030, 11, 20),
                    teaching_exam_id=exam_id,
                    class_ref_id=tc_id,
                    identity_id=ident.id,
                    subject="物理",
                    score=sc,
                    source="issue5-test",
                )
            )
        db.commit()
    finally:
        db.close()

    r = client.get(f"{PLATFORM_API}/exams/{exam_id}/compare")
    assert r.status_code == 200, r.text
    body = r.json()

    grp = body["groups"][0]
    assert grp["has_population_overlap"] is True
    assert grp["total_actual_count"] is None
    assert grp["total_expected_count"] is None
    assert grp["overall"]["raw"] is None
    assert body["overall"]["raw"] is None
    assert any("同人重叠" in w for w in body["warnings"])

    by_label = {c["class_label"]: c for c in body["classes"]}
    tc1_cls = by_label["物理1班"]
    assert tc1_cls["source"] == "estimated"
    assert tc1_cls["actual_count"] == 2
    assert tc1_cls["raw_avg"] == 85.0
    assert tc1_cls["sample_stats"]["missing_count"] == 1  # 仅 s_absent_1，不含 s_invalid_1
    assert tc1_cls["sample_stats"]["invalid_count"] == 1
