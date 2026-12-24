"""P0-A1 统一分析口径回归测试。

覆盖三个维度（对照清单 docs/diagnosis-roadmap/p0-definitions.md）：
1. 共享定义单测——进退步/波动/偏科/段位/班内名次/分箱在新旧两条路径
   共用 backend/app/analysis/definitions.py 的同一实现；
2. 名次缺失语义——无真实学籍/年级名次时名次不可得（null），
   绝不按「百分位 × 人数」推算名次（rank-range 两路径 + 趋势点）；
3. 缺考处理——缺考不转 0、不残留上次百分位/名次、不伪造连续性。

样本全部为合成姓名（秦甲/秦乙/秦丙/秦丁/秦戊），不使用任何真实学生数据。
旧路径用例直接构造旧库 Exam/SubjectScore/TotalScore 行（fresh schema）。
"""

from datetime import date

import pytest

from .conftest import EXAM_E1, SUBJECT, TOTAL_TYPE_MAIN3


API = "/api/v1"


# ────────────────────────── 1. 共享定义单测 ──────────────────────────


def test_resolve_year_rank_priority_and_missing():
    from app.analysis.definitions import resolve_year_rank

    assert resolve_year_rank(12, 30) == 12  # 学籍名次优先
    assert resolve_year_rank(None, 30) == 30  # 缺学籍名次回退年级名次
    assert resolve_year_rank(None, None) is None  # 名次不可得
    assert resolve_year_rank(0, 30) == 30  # 非正值视为无效数据
    assert resolve_year_rank(-1, None) is None


def test_resolve_year_rank_xueji_column_selection():
    """2026-10-24 起按学籍代码选列：学籍=1 学籍排名优先（缺补年级排名）；
    学籍非 1 只认年级排名（借读生小圈子学籍排名绝不回退）；学籍未采集
    （None）维持学籍排名优先回退年级排名。"""
    from app.analysis.definitions import resolve_year_rank

    # 学籍=1：学籍排名优先
    assert resolve_year_rank(12, 30, xueji=1) == 12
    # 学籍=1 且学籍排名缺失：回退年级排名
    assert resolve_year_rank(None, 30, xueji=1) == 30
    # 学籍非 1（2/3/4）：只认年级排名，绝不取学籍排名
    assert resolve_year_rank(2, 30, xueji=2) == 30
    assert resolve_year_rank(3, None, xueji=3) is None
    assert resolve_year_rank(0, 30, xueji=4) == 30  # 无效学籍排名仍被跳过
    # 学籍未采集（None）：维持历史行为（学籍排名优先回退年级排名）
    assert resolve_year_rank(12, 30, xueji=None) == 12
    assert resolve_year_rank(None, 30, xueji=None) == 30


def test_progress_issue_thresholds():
    from app.analysis.definitions import ISSUE_PROGRESS, ISSUE_REGRESSION, progress_issue

    assert progress_issue(80) == ISSUE_PROGRESS  # 正数=名次数值变小=进步
    assert progress_issue(79) is None
    assert progress_issue(-80) == ISSUE_REGRESSION
    assert progress_issue(-79) is None
    assert progress_issue(None) is None  # 任一场名次缺失不判


def test_volatility_issue_range_and_min_points():
    from app.analysis.definitions import ISSUE_VOLATILE, volatility_issue

    # 3 场、极差恰 120 → 判波动
    assert volatility_issue([100, 220, 100]) == ISSUE_VOLATILE
    # 极差 119 → 不判（与新路径 focus 端点同一临界）
    assert volatility_issue([100, 219, 100]) is None
    # 不足 3 场不判，哪怕极差巨大
    assert volatility_issue([1, 999]) is None
    # None 名次（缺考场）不参与极差
    assert volatility_issue([100, None, 220, 100]) == ISSUE_VOLATILE
    assert volatility_issue([100, None, 100]) is None


def test_subject_weakness_threshold_and_missing():
    from app.analysis.definitions import subject_weakness_subjects

    pairs = [("物理", 0.55), ("化学", 0.40), ("生物", None)]
    # 主三门百分位 0.30：物理差 0.25 命中、化学差 0.10 不命中、生物缺失不判
    assert subject_weakness_subjects(pairs, 0.30) == ["物理"]
    # 恰好等于阈值 0.20 命中（>=）
    assert subject_weakness_subjects([("物理", 0.50)], 0.30) == ["物理"]
    assert subject_weakness_subjects([("物理", 0.49)], 0.30) == []
    # 主三门百分位缺失 → 全部不判（缺考不残留）
    assert subject_weakness_subjects(pairs, None) == []
    # 百分数形态（0–100）与 0–1 同一口径
    assert subject_weakness_subjects([("物理", 55)], 30) == ["物理"]


def test_band_flags_missing_rank_never_banded():
    from app.analysis.definitions import band_flags

    config = {"high_score_max": 80, "critical_min": 400, "critical_max": 500, "weak_min": 501}
    assert band_flags(None, config) == {
        "high_score": False,
        "critical": False,
        "weak": False,
    }
    assert band_flags(1, config)["high_score"] is True
    assert band_flags(400, config)["critical"] is True
    assert band_flags(501, config)["weak"] is True
    assert band_flags(9999, config)["weak"] is True


def test_min_ranks_ties_and_missing():
    from app.analysis.definitions import min_ranks

    pairs = [(1, 100.0), (2, 98.0), (3, 98.0), (4, 95.0), (5, None)]
    ranks = min_ranks(pairs)
    assert [ranks[1], ranks[2], ranks[3], ranks[4], ranks[5]] == [1, 2, 2, 4, None]


def test_bins_missing_values_never_binned():
    from app.analysis.definitions import grade_score_bin, percentile_bin, rank_bin

    assert percentile_bin(None) is None  # 缺考/缺失不入百分位箱
    assert percentile_bin(0.15) == "p0_20"
    assert percentile_bin(15) == "p0_20"  # 百分数形态归一
    assert rank_bin(None) is None
    assert rank_bin(0) is None
    assert rank_bin(41) == "r41_80"
    assert grade_score_bin(None) is None
    assert grade_score_bin(66) is None  # 非标准档位不入箱
    assert grade_score_bin(67) == "g67"


def test_metric_options_identical_between_paths():
    """排名指标选项：旧 /api 与新 /api/v1 必须同一份（共享定义）。"""
    from app.analysis.rank_metrics import rank_metric_options
    from app.api.analysis import _rank_metric_options

    for grade in (1, 2, 3):
        for mode in ("frequency", "range"):
            assert rank_metric_options(grade, mode) == _rank_metric_options(grade, mode)


def test_compute_student_trend_unified_criteria(db_session):
    """旧 chat 工具底层 compute_student_trend 与新路径 focus 同口径：
    相邻两场进退步（±80）、波动须有方向反转（极差 ≥120 且 ≥3 场，
    A5 / #7：单调下滑不再误报波动）、缺考场不入序列。"""
    from app.analysis.trends import compute_student_trend
    from app.db.models import Exam, TotalScore

    exam_ids = []
    for name in ("2026趋势一", "2026趋势二", "2026趋势三"):
        exam = Exam(name=name, grade=2, semester="上", exam_date="2026-04-01", exam_type="月考")
        db_session.add(exam)
        db_session.flush()
        exam_ids.append(exam.id)
    # 秦庚：相邻差 10、极差 80 → 正常波动（改动前「首末差 80」会误判明显进步）
    for exam_id, rank in zip(exam_ids, (100, 30, 20)):
        db_session.add(TotalScore(exam_id=exam_id, student_id="syn-trend-g",
                                  total_type=TOTAL_TYPE_MAIN3, total_score=240.0,
                                  xueji_rank=rank))
    # 秦辛：持平面后退 120、极差 120 —— 单调下滑只判退步，不判波动
    for exam_id, rank in zip(exam_ids, (100, 100, 220)):
        db_session.add(TotalScore(exam_id=exam_id, student_id="syn-trend-x",
                                  total_type=TOTAL_TYPE_MAIN3, total_score=200.0,
                                  xueji_rank=rank))
    # 秦癸：先退 120 再进 120 —— 真正的方向反转才是波动（波动优先于进退步）
    for exam_id, rank in zip(exam_ids, (100, 220, 100)):
        db_session.add(TotalScore(exam_id=exam_id, student_id="syn-trend-k",
                                  total_type=TOTAL_TYPE_MAIN3, total_score=210.0,
                                  xueji_rank=rank))
    # 秦壬：中间场缺考（无名次行）→ 不入序列，相邻两场 100→20 差 80 判进步
    for exam_id, rank in ((exam_ids[0], 100), (exam_ids[2], 20)):
        db_session.add(TotalScore(exam_id=exam_id, student_id="syn-trend-r",
                                  total_type=TOTAL_TYPE_MAIN3, total_score=230.0,
                                  xueji_rank=rank))
    db_session.commit()

    g = compute_student_trend("syn-trend-g", TOTAL_TYPE_MAIN3, exam_ids, db_session)
    assert g["trend_label"] == "正常波动"
    assert g["rank_change"] == 10
    assert g["volatility"] == 80

    x = compute_student_trend("syn-trend-x", TOTAL_TYPE_MAIN3, exam_ids, db_session)
    assert x["trend_label"] == "明显退步"  # 单调下滑：极差只描述跨度，不判波动
    assert x["rank_change"] == -120
    assert x["volatility"] == 120

    k = compute_student_trend("syn-trend-k", TOTAL_TYPE_MAIN3, exam_ids, db_session)
    assert k["trend_label"] == "波动较大"  # 方向反转 → 波动优先，不因进步 120 双重报进步

    r = compute_student_trend("syn-trend-r", TOTAL_TYPE_MAIN3, exam_ids, db_session)
    assert r["trend_label"] == "明显进步"
    assert [exam_id for exam_id, _rank in r["ranks"]] == [exam_ids[0], exam_ids[2]]


# ────────────────── 2. 新路径：名次缺失语义（rank-range） ──────────────────


def test_rank_range_subject_metric_filters_by_percentile(client, v1_seed, db_session):
    """单科 rank-range（2026-10-23 拍板：语数英与高一各科按年级前%筛选）：
    百分位落在区间 → 命中且 metric_value=前%；百分位缺失 → 不进名单，
    绝不按其他字段推算或反推名次。"""
    from app.db import workspace_models as wm

    def chinese_fact(person_id):
        return (
            db_session.query(wm.ScoreFact)
            .filter(
                wm.ScoreFact.data_domain == "homeroom",
                wm.ScoreFact.exam_name == EXAM_E1,
                wm.ScoreFact.identity_id == person_id,
                wm.ScoreFact.subject == "语文",
                wm.ScoreFact.total_type.is_(None),
            )
            .one()
        )

    # 甲 前8%、乙 前55%、丙 无百分位；均无真实名次（该口径不参与）
    fact_jia = chinese_fact(v1_seed.jia_h_id)
    fact_jia.grade_percentile = 0.08
    fact_yi = chinese_fact(v1_seed.yi_h_id)
    fact_yi.grade_percentile = 0.55
    fact_yi.grade_rank = None
    db_session.commit()

    params = {"academic_year_id": v1_seed.ay_id, "class_id": v1_seed.h6_id}
    response = client.get(
        f"{API}/homeroom/analysis/exams/{EXAM_E1}/rank-range",
        params={**params, "metric": "subject:语文", "rank_min": 0, "rank_max": 30},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    # 甲 前8% 在区间内；乙 前55% 超上限；丙 无百分位不进名单
    assert [row["person_id"] for row in body["students"]] == [v1_seed.jia_h_id]
    assert body["students"][0]["metric_value"] == 8.0
    assert body["students"][0]["year_rank"] is None
    assert "年级排名百分位（前%）" in body["metric_note"]

    # 放宽到 0–100 → 甲乙都进（丙仍不进），前%升序=从优到劣
    response = client.get(
        f"{API}/homeroom/analysis/exams/{EXAM_E1}/rank-range",
        params={**params, "metric": "subject:语文", "rank_min": 0, "rank_max": 100},
    )
    assert response.status_code == 200, response.text
    students = response.json()["students"]
    assert [row["person_id"] for row in students] == [v1_seed.jia_h_id, v1_seed.yi_h_id]
    assert [row["metric_value"] for row in students] == [8.0, 55.0]

    # 百分位区间越界（0–100 之外）→ 422
    for bad_min, bad_max in ((-1, 50), (0, 101), (60, 30)):
        response = client.get(
            f"{API}/homeroom/analysis/exams/{EXAM_E1}/rank-range",
            params={
                **params,
                "metric": "subject:语文",
                "rank_min": bad_min,
                "rank_max": bad_max,
            },
        )
        assert response.status_code == 422, (bad_min, bad_max, response.text)


def test_rank_range_grade_score_metric_filters_and_bounds(client, v1_seed, db_session):
    """选考 rank-range（2026-10-23 拍板：加三学科按等级分筛选）：等级分在
    40–70 区间内命中（高在前）；缺失不进名单；区间越界 422。"""
    from app.db import workspace_models as wm

    physics = {
        fact.identity_id: fact
        for fact in db_session.query(wm.ScoreFact)
        .filter(
            wm.ScoreFact.data_domain == "homeroom",
            wm.ScoreFact.exam_name == EXAM_E1,
            wm.ScoreFact.subject == "物理",
            wm.ScoreFact.total_type.is_(None),
        )
        .all()
    }
    physics[v1_seed.jia_h_id].grade_score = 70
    physics[v1_seed.yi_h_id].grade_score = 58
    physics[v1_seed.bing_h_id].grade_score = 40
    db_session.commit()

    params = {"academic_year_id": v1_seed.ay_id, "class_id": v1_seed.h6_id}
    response = client.get(
        f"{API}/homeroom/analysis/exams/{EXAM_E1}/rank-range",
        params={**params, "metric": "subject_grade:物理", "rank_min": 58, "rank_max": 70},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    # 甲 70、乙 58 命中且等级分高在前；丙 40 低于下限不进
    assert [row["person_id"] for row in body["students"]] == [
        v1_seed.jia_h_id,
        v1_seed.yi_h_id,
    ]
    assert [row["metric_value"] for row in body["students"]] == [70, 58]
    assert "等级分" in body["metric_note"]

    # 等级分区间越界（合法域 40–70）→ 422
    response = client.get(
        f"{API}/homeroom/analysis/exams/{EXAM_E1}/rank-range",
        params={**params, "metric": "subject_grade:物理", "rank_min": 39, "rank_max": 71},
    )
    assert response.status_code == 422, response.text


def test_rank_metric_options_grade_lists():
    """指标清单（2026-10-23 拍板）：range 与 frequency 同一份——高二/三
    range 也提供选考等级分指标；高一两模式都含九门总分。"""
    from app.analysis import definitions as defs

    for mode in ("frequency", "range"):
        options = defs.metric_options(2, mode)
        assert [row["value"] for row in options if row["kind"] == "subject_grade_score"] == [
            f"subject_grade:{subject}" for subject in defs.ELECTIVE_SUBJECTS
        ]
        assert [row["value"] for row in options if row["kind"] == "subject_percentile"] == [
            "subject:语文",
            "subject:数学",
            "subject:英语",
        ]
        assert [row["value"] for row in options if row["kind"] == "total_rank"] == [
            "total:主三门",
            "total:3+3",
        ]
        # range 模式现在可直接解析选考等级分指标（此前 ValueError）
        assert defs.metric_meta(2, "subject_grade:物理", mode)["kind"] == "subject_grade_score"

    for mode in ("frequency", "range"):
        assert [row["value"] for row in defs.metric_options(1, mode) if row["kind"] == "total_rank"] == [
            "total:主三门",
            "total:五门",
            "total:九门",
        ]
    # 高一单科指标仍是全科百分位口径
    grade1_subjects = [row for row in defs.metric_options(1, "range") if row["kind"] == "subject_percentile"]
    assert [row["value"].split(":", 1)[1] for row in grade1_subjects] == defs.ALL_SUBJECTS


def test_rank_range_total_metric_uses_real_rank_only(client, v1_seed, db_session):
    """总分 rank-range：学籍名次优先；无名次的学生即使百分位很高也不出现。"""
    from app.db import workspace_models as wm

    totals = {
        fact.identity_id: fact
        for fact in db_session.query(wm.ScoreFact)
        .filter(
            wm.ScoreFact.data_domain == "homeroom",
            wm.ScoreFact.exam_name == EXAM_E1,
            wm.ScoreFact.total_type == TOTAL_TYPE_MAIN3,
        )
        .all()
    }
    totals[v1_seed.jia_h_id].xueji_rank = 5
    totals[v1_seed.yi_h_id].grade_percentile = 0.95  # 高百分位、无名次
    totals[v1_seed.yi_h_id].grade_rank = None
    totals[v1_seed.bing_h_id].grade_rank = 8
    # 2026-10-20：总分排名区间只计学校明细表学籍=1（闵中学籍）学生
    for ident_id in (v1_seed.jia_h_id, v1_seed.bing_h_id):
        db_session.get(wm.WsStudentIdentity, ident_id).xueji = 1
    db_session.commit()

    response = client.get(
        f"{API}/homeroom/analysis/exams/{EXAM_E1}/rank-range",
        params={
            "academic_year_id": v1_seed.ay_id,
            "class_id": v1_seed.h6_id,
            "metric": f"total:{TOTAL_TYPE_MAIN3}",
            "rank_min": 1,
            "rank_max": 10,
        },
    )
    assert response.status_code == 200, response.text
    students = response.json()["students"]
    # 甲走学籍名次 5；丙走年级名次 8；乙只有百分位 → 名次不可得，不进名单
    assert [(row["person_id"], row["year_rank"]) for row in students] == [
        (v1_seed.jia_h_id, 5),
        (v1_seed.bing_h_id, 8),
    ]


# ────────────────── 3. 新路径：缺考不伪造连续性 ──────────────────


def test_trends_absent_exam_point_not_fabricated(client, v1_seed, db_session):
    """缺考（有行无分、无任何名次百分位）：趋势点如实陈列
    score=null / rank=null / rank_basis=null，绝不残留上一场的值。"""
    from app.db import workspace_models as wm

    db_session.add(
        wm.ScoreFact(
            data_domain="homeroom",
            academic_year_id=v1_seed.ay_id,
            exam_name="2025期末",
            exam_date=date(2025, 12, 20),
            class_ref_id=v1_seed.h6_id,
            identity_id=v1_seed.jia_h_id,
            subject="总分",
            total_type=TOTAL_TYPE_MAIN3,
            score=None,  # 缺考：NULL，绝不转 0
            xueji_rank=None,
            grade_rank=None,
            grade_percentile=None,
            source="synthetic-test",
        )
    )
    # 上一场（期中）给甲一个真实名次，确保「不残留」可断言
    main3 = (
        db_session.query(wm.ScoreFact)
        .filter(
            wm.ScoreFact.data_domain == "homeroom",
            wm.ScoreFact.exam_name == EXAM_E1,
            wm.ScoreFact.identity_id == v1_seed.jia_h_id,
            wm.ScoreFact.total_type == TOTAL_TYPE_MAIN3,
        )
        .one()
    )
    main3.xueji_rank = 12
    db_session.commit()

    response = client.get(
        f"{API}/homeroom/analysis/trends",
        params={"person_id": v1_seed.jia_h_id, "academic_year_id": v1_seed.ay_id, "class_id": v1_seed.h6_id},
    )
    assert response.status_code == 200, response.text
    year = next(
        y for y in response.json()["years"] if y["academic_year_id"] == v1_seed.ay_id
    )
    points = {p["exam_name"]: p for p in year["totals"][TOTAL_TYPE_MAIN3]}
    assert points[EXAM_E1]["rank"] == 12
    assert points[EXAM_E1]["rank_basis"] == "school"
    # 缺考场：分数与名次都如实缺失，rank_basis 为 null（不是 school）
    assert points["2025期末"]["score"] is None
    assert points["2025期末"]["rank"] is None
    assert points["2025期末"]["rank_basis"] is None


def test_rank_frequency_skips_missing_percentile(client, v1_seed, db_session):
    """百分位缺失（缺考形态）的行不入任何分箱，不残留、不按 0 落箱。"""
    from app.db import workspace_models as wm

    for person_id, percentile in (
        (v1_seed.jia_h_id, 0.15),
        (v1_seed.yi_h_id, 0.55),
        (v1_seed.bing_h_id, None),  # 丙：百分位缺失
    ):
        fact = (
            db_session.query(wm.ScoreFact)
            .filter(
                wm.ScoreFact.data_domain == "homeroom",
                wm.ScoreFact.exam_name == EXAM_E1,
                wm.ScoreFact.identity_id == person_id,
                wm.ScoreFact.subject == "语文",
                wm.ScoreFact.total_type.is_(None),
            )
            .one()
        )
        fact.grade_percentile = percentile
    db_session.commit()

    response = client.get(
        f"{API}/homeroom/analysis/rank-frequency",
        params={
            "academic_year_id": v1_seed.ay_id,
            "class_id": v1_seed.h6_id,
            "metric": "subject:语文",
            "exam_names": EXAM_E1,
        },
    )
    assert response.status_code == 200, response.text
    by_person = {row["person_id"]: row for row in response.json()["students"]}
    assert by_person[v1_seed.jia_h_id]["counts"]["p0_20"] == 1
    assert by_person[v1_seed.yi_h_id]["counts"]["p40_60"] == 1  # 0.55 ∈ (0.4, 0.6]
    assert by_person[v1_seed.jia_h_id]["counts"]["p80_100"] == 0
    # 丙缺失百分位：不入后20% 箱，也没有任何计数
    assert v1_seed.bing_h_id not in by_person


# ────────────────── 4. 旧路径：哨兵名次移除与缺名次不落段 ──────────────────


@pytest.fixture()
def old_exam(db_session):
    """旧库合成考试：秦戊（学籍名次 450，临界段）、秦丁（缺名次、偏科）。

    A5 / #7：相对弱科需同科多场可比——两人在更早一场「合成前测」有同样的
    物理偏科（连续 2 场），「严重偏科」才成立；秦单只在月考偏科（单场），
    不判严重偏科。"""
    from app.db.models import Exam, SubjectScore, TotalScore

    exam = Exam(name="2026合成月考", grade=1, semester="上", exam_date="2026-03-10", exam_type="月考")
    db_session.add(exam)
    earlier = Exam(name="2026合成前测", grade=1, semester="上", exam_date="2026-02-10", exam_type="月考")
    db_session.add(earlier)
    db_session.flush()

    def rows(exam_id, student_id, name, xueji_rank, grade_rank, weak):
        db_session.add(
            TotalScore(exam_id=exam_id, student_id=student_id, total_type=TOTAL_TYPE_MAIN3,
                       total_score=250.0 if xueji_rank else 180.0, grade_percentile=0.30,
                       xueji_rank=xueji_rank, grade_rank=grade_rank)
        )
        db_session.add(SubjectScore(exam_id=exam_id, student_id=student_id, class_num=6,
                                    name=name, subject=SUBJECT, raw_score=88.0 if weak else 81.0,
                                    grade_percentile=0.55 if weak else 0.35))

    # 秦戊：名次 450 → 临界段；物理百分位差 0.25 → 严重偏科（两场连续）
    rows(earlier.id, "syn-oldd-1", "秦戊", 460, None, True)
    rows(exam.id, "syn-oldd-1", "秦戊", 450, None, True)
    # 秦丁：完全无学籍/年级名次（缺考或未导入名次）；有百分位 → 只应报偏科
    rows(earlier.id, "syn-oldd-2", "秦丁", None, None, True)
    rows(exam.id, "syn-oldd-2", "秦丁", None, None, True)
    # 秦单：名次 200（不落段）；只有月考物理偏科（单场）→ 不入列
    rows(earlier.id, "syn-oldd-3", "秦单", 210, None, False)
    rows(exam.id, "syn-oldd-3", "秦单", 200, None, True)
    db_session.commit()
    return exam.id


def test_old_focus_list_missing_rank_never_weak_band(client, old_exam):
    """旧 /api/focus-list：缺名次学生不再按 9999 哨兵落入薄弱段；
    名次不可得 → xueji_rank=null，仅按偏科入列。单场偏科（秦单）不判严重偏科。"""
    response = client.get(f"/api/focus-list/{old_exam}")
    assert response.status_code == 200, response.text
    rows = {row["student_id"]: row for row in response.json()["focus_list"]}
    assert rows["syn-oldd-1"]["issues"] == ["临界段", f"严重偏科({SUBJECT})"]
    assert rows["syn-oldd-1"]["xueji_rank"] == 450
    # 关键回归：改动前 rank or 9999 → 薄弱段；现在名次不可得 → 不落段
    assert rows["syn-oldd-2"]["issues"] == [f"严重偏科({SUBJECT})"]
    assert rows["syn-oldd-2"]["xueji_rank"] is None
    # A5 / #7：单场差距 0.25 不构成「严重偏科」→ 无其他关注理由，不入列
    assert "syn-oldd-3" not in rows
    # 名次不可得者排在有名次者之后
    ids = [row["student_id"] for row in response.json()["focus_list"]]
    assert ids.index("syn-oldd-1") < ids.index("syn-oldd-2")


def test_old_focus_list_query_count_does_not_scale(client, db_session):
    """旧 /api/focus-list 的查询次数不随学生数、学科数、考试数增长（PR #32 审核
    修复）：本场各科成绩与偏科历史证据都按请求批量读取——此前按学生 × 学科 ×
    历史考试逐次查库，24 人 3 科 4 场会多出数百次查询。"""
    from sqlalchemy import event

    from app.db.models import Exam, SubjectScore, TotalScore, engine

    exam_ids = []
    for i in range(4):  # 同一年级 4 场；每个学生各科在每场都偏科 → 人人都是候选
        exam = Exam(name=f"合成批量考{i}", grade=1, semester="上",
                    exam_date=f"2026-0{i + 1}-10", exam_type="月考")
        db_session.add(exam)
        db_session.flush()
        exam_ids.append(exam.id)

    def seed_students(start, count):
        for n in range(start, start + count):
            sid = f"syn-batch-{n}"
            for exam_id in exam_ids:
                db_session.add(TotalScore(
                    exam_id=exam_id, student_id=sid, total_type=TOTAL_TYPE_MAIN3,
                    total_score=200.0, grade_percentile=0.30, xueji_rank=450))
                for subject in ("语文", "数学", "英语"):
                    db_session.add(SubjectScore(
                        exam_id=exam_id, student_id=sid, class_num=6,
                        name=f"合成批量{n}", subject=subject, raw_score=70.0,
                        grade_percentile=0.60))
        db_session.commit()

    def count_selects():
        statements = []

        def _record(conn, cursor, statement, parameters, context, executemany):
            statements.append(statement)

        event.listen(engine, "before_cursor_execute", _record)
        try:
            response = client.get(f"/api/focus-list/{exam_ids[-1]}")
        finally:
            event.remove(engine, "before_cursor_execute", _record)
        assert response.status_code == 200, response.text
        selects = [s for s in statements if s.lstrip().upper().startswith("SELECT")]
        return len(selects), response.json()["focus_list"]

    seed_students(0, 6)
    few, rows_few = count_selects()
    seed_students(6, 18)
    many, rows_many = count_selects()

    # 段位配置 1 + 本场总分 1 + 本场各科 1 + 历史证据 4（指定考试、同年级考试、总分、单科）
    assert few == 7
    assert many == few, "查询次数不得随学生数增长"
    assert len(rows_few) == 6 and len(rows_many) == 24
    assert all("临界段" in row["issues"] and "严重偏科(数学)" in row["issues"] for row in rows_many)


def test_old_rank_range_real_rank_only(client, old_exam):
    """旧 /api/rank-range：总分按真实名次筛选；单科旧库无名次列 →
    名单为空 + 说明文案（不按百分位推算）。"""
    response = client.get(
        f"/api/rank-range?exam_id={old_exam}&metric=total:{TOTAL_TYPE_MAIN3}&rank_min=1&rank_max=10"
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["rows"] == []  # 唯一名次 450 不在 1–10 区间

    response = client.get(
        f"/api/rank-range?exam_id={old_exam}&metric=total:{TOTAL_TYPE_MAIN3}&rank_min=400&rank_max=500"
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert [row["student_id"] for row in data["rows"]] == ["syn-oldd-1"]
    assert data["rows"][0]["year_rank"] == 450

    response = client.get(
        f"/api/rank-range?exam_id={old_exam}&metric=subject:{SUBJECT}&rank_min=1&rank_max=10"
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["rows"] == []  # 单科仅有百分位，名次不可得 → 不推算、不进名单
    assert "不按百分位推算名次" in data["metric_note"]


def test_old_band_trend_missing_rank_not_counted(client, old_exam):
    """旧 /api/band-trend：缺名次学生不落薄弱段（不按哨兵计数）。"""
    response = client.get("/api/band-trend?grade=1")
    assert response.status_code == 200, response.text
    series = {row["exam_id"]: row for row in response.json()["series"]}
    row = series[old_exam]
    assert row["high_score"] == 0
    assert row["critical"] == 1  # 秦戊 450
    assert row["weak"] == 0  # 秦丁缺名次：不计入薄弱段
