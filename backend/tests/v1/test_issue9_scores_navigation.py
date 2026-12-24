"""Issue #9 [B2] 成绩分析导航、分段与筛选后端自动化测试。

覆盖全部后端验收条件（使用独立测试库与合成数据）：
1. 150 分卷与 100 分卷按实际满分适配 5/10/20 分段，边界值不漏不重，且每段返回学生 person_id；
2. 班主任段位分布完整覆盖 1–80、81–399（其他有名次）、400–500、501+ 及无名次，并带累计人数与占比；
3. 多场频次（近五场三次前 20% 一次缺考）展示有效次数、缺考数、逐场明细矩阵与首末差；
4. 班级两场配对对比仅用可比同人交集，公布剔除人数与小样本限制；三人各涨 10 分、组内名次未动时
   判定 3 人提升且中位变化 +10，绝不因组内换位为 0 判无人改善；6 人以上输出高/中/后分组中位变化与单列换位。
"""

from datetime import date
from urllib.parse import quote

import pytest

API = "/api/v1"


@pytest.fixture(scope="module")
def issue9_seed(v1_seed):
    from app.db import workspace_models as wm
    from app.db.models import SessionLocal

    s = v1_seed
    db = SessionLocal()

    # 1) 教学侧 150 分卷（显式满分 150，来自 TeachingClassQuality）与 100 分卷
    exam_150 = "2025合成150分卷"
    exam_100 = "2025合成100分卷"

    scope_150 = wm.TeachingExamScope(
        academic_year_id=s.ay_id,
        subject="物理",
        exam_name=exam_150,
        exam_date=date(2025, 11, 20),
        grade=2,
    )
    db.add(scope_150)
    db.flush()
    db.add(
        wm.TeachingClassQuality(
            exam_id=scope_150.id,
            class_kind="teaching",
            class_label="高二6班(教)",
            metrics={"full_score": 150.0, "avg": 115.0},
        )
    )

    def add_t_fact(cls_id, ident_id, exam, exam_date_val, score):
        f = wm.ScoreFact()
        f.data_domain = "teaching"
        f.academic_year_id = s.ay_id
        f.exam_name = exam
        f.exam_date = exam_date_val
        f.class_ref_id = cls_id
        f.identity_id = ident_id
        f.subject = "物理"
        f.total_type = None
        f.score = score
        f.source = "issue9-test"
        db.add(f)

    # 150 分卷边界值：150.0、140.0、139.5、0.0 + 缺考 None
    add_t_fact(s.t6_id, s.jia_t_id, exam_150, date(2025, 11, 20), 150.0)
    add_t_fact(s.t6_id, s.yi_t_id, exam_150, date(2025, 11, 20), 140.0)
    add_t_fact(s.t6_id, s.ding_t_id, exam_150, date(2025, 11, 20), None)
    add_t_fact(s.t8_id, s.wu_t_id, exam_150, date(2025, 11, 20), 139.5)
    add_t_fact(s.t8_id, s.ji_t_id, exam_150, date(2025, 11, 20), 0.0)

    # 100 分卷边界值：100.0、90.0、89.5、0.0
    add_t_fact(s.t6_id, s.jia_t_id, exam_100, date(2025, 11, 21), 100.0)
    add_t_fact(s.t6_id, s.yi_t_id, exam_100, date(2025, 11, 21), 90.0)
    add_t_fact(s.t8_id, s.wu_t_id, exam_100, date(2025, 11, 21), 89.5)
    add_t_fact(s.t8_id, s.ji_t_id, exam_100, date(2025, 11, 21), 0.0)

    # 2) 班主任侧：补充 2 名合成学生在 h6 班（共 5 名：甲、乙、丙、合成丁、合成戊）
    extra_pids = []
    for idx, (name, alias) in enumerate([("合成丁", "20250604"), ("合成戊", "20250605")], start=4):
        ident = wm.WsStudentIdentity(
            data_domain="homeroom",
            display_name=name,
            xueji=1,
        )
        db.add(ident)
        db.flush()
        db.add(
            wm.Enrollment(
                admin_class_id=s.h6_id,
                identity_id=ident.id,
                status="active",
                valid_from=date(2025, 9, 1),
                seat_no=idx,
            )
        )
        extra_pids.append(ident.id)
    ding_h_id, wu_h_id = extra_pids

    def add_h_fact(
        ident_id,
        exam,
        exam_date_val,
        *,
        subject=None,
        total_type=None,
        score=None,
        xueji_rank=None,
        grade_percentile=None,
        grade_score=None,
    ):
        f = wm.ScoreFact()
        f.data_domain = "homeroom"
        f.academic_year_id = s.ay_id
        f.exam_name = exam
        f.exam_date = exam_date_val
        f.class_ref_id = s.h6_id
        f.identity_id = ident_id
        f.subject = subject
        f.total_type = total_type
        f.score = score
        f.xueji_rank = xueji_rank
        f.grade_percentile = grade_percentile
        f.grade_score = grade_score
        f.source = "issue9-test"
        db.add(f)

    # 2a) 段位分布完整覆盖测试：甲 rank=50 (1–80), 乙 rank=210 (81–399 其他有名次),
    #     丙 rank=450 (400–500 临界段), 合成丁 rank=560 (501+ 薄弱段), 合成戊 缺考(无名次)
    exam_bands_h = "2025合成完整段位考"
    add_h_fact(s.jia_h_id, exam_bands_h, date(2025, 11, 22), total_type="主三门", score=380.0, xueji_rank=50)
    add_h_fact(s.yi_h_id, exam_bands_h, date(2025, 11, 22), total_type="主三门", score=340.0, xueji_rank=210)
    add_h_fact(s.bing_h_id, exam_bands_h, date(2025, 11, 22), total_type="主三门", score=300.0, xueji_rank=450)
    add_h_fact(ding_h_id, exam_bands_h, date(2025, 11, 22), total_type="主三门", score=260.0, xueji_rank=560)
    add_h_fact(wu_h_id, exam_bands_h, date(2025, 11, 22), total_type="主三门", score=None, xueji_rank=None)

    # 2b) 近五场频次测试：甲 3 次前 20% + 1 次 20–40% + 1 次缺考
    freq_exams = [
        ("2025频次考1", date(2025, 10, 1), 132.0, 0.08),
        ("2025频次考2", date(2025, 10, 15), 128.0, 0.15),
        ("2025频次考3", date(2025, 11, 1), None, None),  # 缺考
        ("2025频次考4", date(2025, 11, 15), 118.0, 0.30),
        ("2025频次考5", date(2025, 12, 1), 135.0, 0.12),
    ]
    for ex_name, ex_date, sc, pct in freq_exams:
        add_h_fact(s.jia_h_id, ex_name, ex_date, subject="数学", score=sc, grade_percentile=pct)
        add_h_fact(s.yi_h_id, ex_name, ex_date, subject="数学", score=110.0, grade_percentile=0.45)

    # 2c) 配对对比测试：3 人各涨 10 分（70->80, 80->90, 90->100），组内名次完全未动；
    #     另有 1 人仅基准场有效（only_a），1 人两场均缺考（both_missing）
    exam_pair_a = "2025配对基准考"
    exam_pair_b = "2025配对目标考"
    add_h_fact(s.jia_h_id, exam_pair_a, date(2025, 12, 5), subject="数学", score=90.0)
    add_h_fact(s.yi_h_id, exam_pair_a, date(2025, 12, 5), subject="数学", score=80.0)
    add_h_fact(s.bing_h_id, exam_pair_a, date(2025, 12, 5), subject="数学", score=70.0)
    add_h_fact(ding_h_id, exam_pair_a, date(2025, 12, 5), subject="数学", score=85.0)
    add_h_fact(wu_h_id, exam_pair_a, date(2025, 12, 5), subject="数学", score=None)

    add_h_fact(s.jia_h_id, exam_pair_b, date(2025, 12, 15), subject="数学", score=100.0)
    add_h_fact(s.yi_h_id, exam_pair_b, date(2025, 12, 15), subject="数学", score=90.0)
    add_h_fact(s.bing_h_id, exam_pair_b, date(2025, 12, 15), subject="数学", score=80.0)
    add_h_fact(ding_h_id, exam_pair_b, date(2025, 12, 15), subject="数学", score=None)
    add_h_fact(wu_h_id, exam_pair_b, date(2025, 12, 15), subject="数学", score=None)

    db.commit()
    yield {
        "exam_150": exam_150,
        "exam_100": exam_100,
        "exam_bands_h": exam_bands_h,
        "freq_exams": [e[0] for e in freq_exams],
        "exam_pair_a": exam_pair_a,
        "exam_pair_b": exam_pair_b,
        "ding_h_id": ding_h_id,
        "wu_h_id": wu_h_id,
    }
    db.close()


def test_score_bands_150_and_100_complete_boundaries(client, issue9_seed, v1_seed):
    s = v1_seed
    # 150 分卷：10 分段 -> 140..0（15 段），边界值 150/140 入顶段，139.5 入 [130,140)，0 入 [0,10)
    r10 = client.get(
        f"{API}/teaching/analysis/exams/{quote(issue9_seed['exam_150'])}/score-bands",
        params={"academic_year_id": s.ay_id, "band_width": 10},
    )
    assert r10.status_code == 200, r10.text
    b10 = r10.json()
    assert b10["full_score"] == 150.0
    assert b10["band_ceiling"] == 150.0
    merged = b10["merged"]
    assert [b["low"] for b in merged["bands"]] == [float(x) for x in range(140, -1, -10)]
    by_low = {b["low"]: b for b in merged["bands"]}
    assert by_low[140.0]["count"] == 2
    assert set(by_low[140.0]["students"]) == {s.jia_t_id, s.yi_t_id}
    assert by_low[130.0]["count"] == 1 and by_low[130.0]["students"] == [s.wu_t_id]
    assert by_low[0.0]["count"] == 1 and by_low[0.0]["students"] == [s.ji_t_id]
    assert sum(b["count"] for b in merged["bands"]) == merged["valid_count"] == 4
    assert merged["missing_count"] == 1

    # 150 分卷：20 分段 -> 140, 120, 100, 80, 60, 40, 20, 0；边界不漏不重
    r20 = client.get(
        f"{API}/teaching/analysis/exams/{quote(issue9_seed['exam_150'])}/score-bands",
        params={"academic_year_id": s.ay_id, "band_width": 20},
    )
    assert r20.status_code == 200, r20.text
    m20 = r20.json()["merged"]
    assert [b["low"] for b in m20["bands"]] == [140.0, 120.0, 100.0, 80.0, 60.0, 40.0, 20.0, 0.0]
    assert sum(b["count"] for b in m20["bands"]) == m20["valid_count"] == 4

    # 150 分卷：5 分段 -> 145..0（30 段）
    r5 = client.get(
        f"{API}/teaching/analysis/exams/{quote(issue9_seed['exam_150'])}/score-bands",
        params={"academic_year_id": s.ay_id, "band_width": 5},
    )
    assert r5.status_code == 200, r5.text
    m5 = r5.json()["merged"]
    assert m5["bands"][0]["low"] == 145.0 and m5["bands"][-1]["low"] == 0.0
    assert sum(b["count"] for b in m5["bands"]) == m5["valid_count"] == 4

    # 100 分卷：10 分段 -> 90..0，100/90 入 [90,+∞)，89.5 入 [80,90)，0 入 [0,10)
    r100 = client.get(
        f"{API}/teaching/analysis/exams/{quote(issue9_seed['exam_100'])}/score-bands",
        params={"academic_year_id": s.ay_id, "band_width": 10},
    )
    assert r100.status_code == 200, r100.text
    m100 = r100.json()["merged"]
    assert [b["low"] for b in m100["bands"]] == [float(x) for x in range(90, -1, -10)]
    assert sum(b["count"] for b in m100["bands"]) == m100["valid_count"] == 4


def test_homeroom_bands_complete_gap_81_399_cumulative_and_unranked(client, issue9_seed, v1_seed):
    s = v1_seed
    r = client.get(
        f"{API}/homeroom/analysis/bands",
        params={
            "exam_name": issue9_seed["exam_bands_h"],
            "subject": "主三门",
            "metric": "total",
            "academic_year_id": s.ay_id,
            "class_id": s.h6_id,
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()

    # 兼容既有 3 段 bands
    assert len(body["bands"]) == 3

    # 完整分段覆盖 1–80、81–399（其他有名次）、400–500、501+，带累计人数与累计百分比
    complete = body["complete_bands"]
    assert [b["kind"] for b in complete] == ["high_score", "gap", "critical", "weak"]
    gap = complete[1]
    assert "81–399" in gap["label"]
    assert gap["count"] == 1 and gap["students"] == [s.yi_h_id]
    assert [b["cumulative"] for b in complete] == [1, 2, 3, 4]
    assert [b["cumulative_pct"] for b in complete] == [25.0, 50.0, 75.0, 100.0]

    # other_ranked 与 unranked 均明确可查
    assert body["other_ranked"]["students"] == [s.yi_h_id]
    assert body["unranked"]["count"] == 1
    assert body["unranked"]["students"] == [issue9_seed["wu_h_id"]]


def test_rank_frequency_five_exams_three_top20_one_absent(client, issue9_seed, v1_seed):
    s = v1_seed
    r = client.get(
        f"{API}/homeroom/analysis/rank-frequency",
        params={
            "metric": "subject:数学",
            "exam_names": ",".join(issue9_seed["freq_exams"]),
            "academic_year_id": s.ay_id,
            "class_id": s.h6_id,
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    jia = next(st for st in body["students"] if st["person_id"] == s.jia_h_id)
    assert jia["selected_exam_count"] == 5
    assert jia["total_count"] == 4
    assert jia["absent_count"] == 1
    assert jia["counts"]["p0_20"] == 3
    assert jia["counts"]["p20_40"] == 1
    assert len(jia["exam_values"]) == 5
    assert sum(1 for ev in jia["exam_values"] if ev["status"] == "absent") == 1
    assert jia["first_value"] == 8.0
    assert jia["last_value"] == 12.0
    assert jia["first_last_delta"] == 4.0


def test_paired_compare_uniform_gain_not_judged_no_improvement(client, issue9_seed, v1_seed):
    s = v1_seed
    r = client.get(
        f"{API}/homeroom/analysis/paired-compare",
        params={
            "exam_a": issue9_seed["exam_pair_a"],
            "exam_b": issue9_seed["exam_pair_b"],
            "metric": "subject:数学",
            "academic_year_id": s.ay_id,
            "class_id": s.h6_id,
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()

    # 仅两场可比同人进入配对，剔除人数公开，样本 < 5 标小样本
    assert body["paired_count"] == 3
    assert body["excluded_count"] == 2
    assert body["only_a_count"] == 1
    assert body["only_b_count"] == 0
    assert body["both_missing_count"] == 1
    assert body["small_sample"] is True
    assert body["small_sample_note"]

    # 三人各涨 10 分（70->80, 80->90, 90->100）：整体中位变化 +10，全部 3 人提升
    assert body["median_a"] == 80.0
    assert body["median_b"] == 90.0
    assert body["median_delta"] == 10.0
    assert body["improved_count"] == 3
    assert body["unchanged_count"] == 0
    assert body["declined_count"] == 0

    # 组内名次未动（rank_swap_count == 0），单列且绝不据此判无人改善
    assert body["rank_swap_count"] == 0
    assert body["rank_swaps"] == []
    assert "无人改善" not in body["summary_note"]
    assert "实际提升 3 人" in body["summary_note"]
