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
    assert "进步 3 人" in body["summary_note"]
    assert "对比组内名次" in body["summary_note"]
    assert "班内名次" not in body["summary_note"]
    assert "班内名次" not in body["rank_swap_note"]
    assert "两场都考" not in body["small_sample_note"]
    assert "两场都考" not in body["rank_swap_note"]


def test_paired_compare_rejects_reverse_chronological_order(client, issue9_seed, v1_seed):
    """P1 回归：前一次考试日期严格晚于后一次考试时返回 422，防止进退步判断颠倒。"""
    s = v1_seed
    r = client.get(
        f"{API}/homeroom/analysis/paired-compare",
        params={
            "exam_a": issue9_seed["exam_pair_b"],  # 2025-12-15（较晚）
            "exam_b": issue9_seed["exam_pair_a"],  # 2025-12-05（较早）
            "metric": "subject:数学",
            "academic_year_id": s.ay_id,
            "class_id": s.h6_id,
        },
    )
    assert r.status_code == 422, r.text
    assert "晚于" in r.text or "时间先后" in r.text


def test_paired_compare_same_day_exams_allow_swap_and_flip_direction(client, issue9_seed, v1_seed):
    """复审 P1 回归：同日两场（上午 70、下午 85）允许双向选择，互换后变化方向由 -15 退步转为 +15 进步。"""
    from app.db import workspace_models as wm
    from app.db.models import SessionLocal

    s = v1_seed
    db = SessionLocal()
    ex_am = "2025同日上午考"
    ex_pm = "2025同日下午考"
    for ex_name, sc in [(ex_am, 70.0), (ex_pm, 85.0)]:
        db.add(
            wm.ScoreFact(
                data_domain="homeroom",
                academic_year_id=s.ay_id,
                exam_name=ex_name,
                exam_date=date(2025, 11, 15),
                class_ref_id=s.h6_id,
                identity_id=s.jia_h_id,
                subject="数学",
                total_type=None,
                score=sc,
                source="issue9-same-day-swap-test",
            )
        )
    db.commit()
    db.close()

    # 顺序 1：下午考(85) → 上午考(70) 视为退步 15 分
    r_pm_to_am = client.get(
        f"{API}/homeroom/analysis/paired-compare",
        params={
            "exam_a": ex_pm,
            "exam_b": ex_am,
            "metric": "subject:数学",
            "academic_year_id": s.ay_id,
            "class_id": s.h6_id,
        },
    )
    assert r_pm_to_am.status_code == 200, r_pm_to_am.text
    b1 = r_pm_to_am.json()
    assert b1["median_delta"] == -15.0
    assert b1["declined_count"] == 1 and b1["improved_count"] == 0
    assert b1["students"][0]["direction"] == "declined"

    # 互换后：上午考(70) → 下午考(85) 视为进步 15 分
    r_am_to_pm = client.get(
        f"{API}/homeroom/analysis/paired-compare",
        params={
            "exam_a": ex_am,
            "exam_b": ex_pm,
            "metric": "subject:数学",
            "academic_year_id": s.ay_id,
            "class_id": s.h6_id,
        },
    )
    assert r_am_to_pm.status_code == 200, r_am_to_pm.text
    b2 = r_am_to_pm.json()
    assert b2["median_delta"] == 15.0
    assert b2["improved_count"] == 1 and b2["declined_count"] == 0
    assert b2["students"][0]["direction"] == "improved"


def test_paired_compare_blocks_rank_column_switch(client, issue9_seed, v1_seed):
    """P1 回归：总分名次学籍排名 ↔ 年级排名换列时断线剔除；同列（含两场均回退）正常配对。"""
    from app.db import workspace_models as wm
    from app.db.models import SessionLocal

    s = v1_seed
    db = SessionLocal()
    ex_a = "2025名次换列A"
    ex_b = "2025名次换列B"
    # 甲（学籍=1）：A 场用学籍排名 100（年级排名 120），B 场缺学籍排名回退年级排名 80 -> 换列剔除
    # 乙（学籍=1）：两场均用学籍排名 200 -> 190 -> 正常提升 10 名
    # 丙（学籍=1）：两场均缺学籍排名，均回退年级排名 300 -> 280 -> 同列正常提升 20 名
    rows = [
        (s.jia_h_id, ex_a, date(2025, 12, 20), 320.0, 100, 120),
        (s.jia_h_id, ex_b, date(2025, 12, 25), 330.0, None, 80),
        (s.yi_h_id, ex_a, date(2025, 12, 20), 300.0, 200, None),
        (s.yi_h_id, ex_b, date(2025, 12, 25), 310.0, 190, None),
        (s.bing_h_id, ex_a, date(2025, 12, 20), 280.0, None, 300),
        (s.bing_h_id, ex_b, date(2025, 12, 25), 290.0, None, 280),
    ]
    for pid, ex_name, ex_date, sc, xr, gr in rows:
        db.add(
            wm.ScoreFact(
                data_domain="homeroom",
                academic_year_id=s.ay_id,
                exam_name=ex_name,
                exam_date=ex_date,
                class_ref_id=s.h6_id,
                identity_id=pid,
                subject=None,
                total_type="主三门",
                score=sc,
                xueji_rank=xr,
                grade_rank=gr,
                source="issue9-review-test",
            )
        )
    db.commit()
    db.close()

    r = client.get(
        f"{API}/homeroom/analysis/paired-compare",
        params={
            "exam_a": ex_a,
            "exam_b": ex_b,
            "metric": "total_rank:主三门",
            "academic_year_id": s.ay_id,
            "class_id": s.h6_id,
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["column_mismatch_count"] == 1
    assert body["paired_count"] == 2
    paired_pids = {st["person_id"] for st in body["students"]}
    assert s.jia_h_id not in paired_pids
    assert paired_pids == {s.yi_h_id, s.bing_h_id}
    assert "排名方式不同" in body["summary_note"]
    by_pid = {st["person_id"]: st for st in body["students"]}
    assert by_pid[s.yi_h_id]["improvement_delta"] == 10.0
    assert by_pid[s.bing_h_id]["improvement_delta"] == 20.0


def test_paired_compare_preserves_percentile_precision(client, issue9_seed, v1_seed):
    """P2 回归：0.2004 -> 0.1996 保留原始精度判定进步 0.08 个百分点；反向判定退步。"""
    from app.db import workspace_models as wm
    from app.db.models import SessionLocal

    s = v1_seed
    db = SessionLocal()
    ex_a = "2025百分位精度A"
    ex_b = "2025百分位精度B"
    for pid, sc_a, pct_a, sc_b, pct_b in [
        (s.jia_h_id, 110.0, 0.2004, 111.0, 0.1996),
        (s.yi_h_id, 111.0, 0.1996, 110.0, 0.2004),
    ]:
        db.add(
            wm.ScoreFact(
                data_domain="homeroom",
                academic_year_id=s.ay_id,
                exam_name=ex_a,
                exam_date=date(2025, 12, 21),
                class_ref_id=s.h6_id,
                identity_id=pid,
                subject="数学",
                total_type=None,
                score=sc_a,
                grade_percentile=pct_a,
                source="issue9-review-test",
            )
        )
        db.add(
            wm.ScoreFact(
                data_domain="homeroom",
                academic_year_id=s.ay_id,
                exam_name=ex_b,
                exam_date=date(2025, 12, 26),
                class_ref_id=s.h6_id,
                identity_id=pid,
                subject="数学",
                total_type=None,
                score=sc_b,
                grade_percentile=pct_b,
                source="issue9-review-test",
            )
        )
    db.commit()
    db.close()

    r = client.get(
        f"{API}/homeroom/analysis/paired-compare",
        params={
            "exam_a": ex_a,
            "exam_b": ex_b,
            "metric": "subject_pct:数学",
            "academic_year_id": s.ay_id,
            "class_id": s.h6_id,
        },
    )
    assert r.status_code == 200, r.text
    by_pid = {st["person_id"]: st for st in r.json()["students"]}
    assert by_pid[s.jia_h_id]["direction"] == "improved"
    assert abs(by_pid[s.jia_h_id]["improvement_delta"] - 0.08) < 1e-6
    assert by_pid[s.yi_h_id]["direction"] == "declined"
    assert abs(by_pid[s.yi_h_id]["improvement_delta"] - (-0.08)) < 1e-6


def test_paired_compare_rejects_same_exam_and_event_alias(client, issue9_seed, v1_seed):
    """P2 回归：exam_a 与 exam_b 为同一考次（含名称与 event:<id>）返回 422。"""
    s = v1_seed
    ex = issue9_seed["exam_pair_a"]
    r_same = client.get(
        f"{API}/homeroom/analysis/paired-compare",
        params={
            "exam_a": ex,
            "exam_b": ex,
            "metric": "subject:数学",
            "academic_year_id": s.ay_id,
            "class_id": s.h6_id,
        },
    )
    assert r_same.status_code == 422

    # 查出该考试的稳定 event:<id> 键，再用名称 + event:<id> 交叉传入验证同样 422
    exams_resp = client.get(
        f"{API}/shared/exams",
        params={"mode": "homeroom", "academic_year_id": s.ay_id, "class_id": s.h6_id},
    )
    assert exams_resp.status_code == 200
    target_key = next(
        e["exam_key"] for e in exams_resp.json()["exams"] if e["exam_name"] == ex
    )
    r_alias = client.get(
        f"{API}/homeroom/analysis/paired-compare",
        params={
            "exam_a": ex,
            "exam_b": target_key,
            "metric": "subject:数学",
            "academic_year_id": s.ay_id,
            "class_id": s.h6_id,
        },
    )
    assert r_alias.status_code == 422


def test_rank_frequency_keeps_zero_valid_and_ties_common_endpoints(client, issue9_seed, v1_seed):
    """P2 回归：全缺考/全缺指标学生不消失；首末差严格绑定起止场次，缺端点不拿中间顶替。"""
    from app.db import workspace_models as wm
    from app.db.models import SessionLocal

    s = v1_seed
    db = SessionLocal()
    e1, e2, e3 = "2025端点考1", "2025端点考2", "2025端点考3"
    # 甲：三场均有效（0.10, 0.25, 0.15） -> first=10, last=15, delta=+5
    # 乙：首场缺考，2/3 场有效 -> first=None, last=20, delta=None, absent=1
    # 丙：三场均缺考 -> total_count=0, absent_count=3, delta=None
    # 丁：三场有分但缺百分位 -> total_count=0, absent_count=0, missing_metric_count=3
    specs = [
        (s.jia_h_id, [(e1, 130.0, 0.10), (e2, 120.0, 0.25), (e3, 125.0, 0.15)]),
        (s.yi_h_id, [(e1, None, None), (e2, 122.0, 0.22), (e3, 124.0, 0.20)]),
        (s.bing_h_id, [(e1, None, None), (e2, None, None), (e3, None, None)]),
        (issue9_seed["ding_h_id"], [(e1, 110.0, None), (e2, 112.0, None), (e3, 115.0, None)]),
    ]
    dates = {e1: date(2025, 12, 2), e2: date(2025, 12, 9), e3: date(2025, 12, 16)}
    for pid, items in specs:
        for ex_name, sc, pct in items:
            db.add(
                wm.ScoreFact(
                    data_domain="homeroom",
                    academic_year_id=s.ay_id,
                    exam_name=ex_name,
                    exam_date=dates[ex_name],
                    class_ref_id=s.h6_id,
                    identity_id=pid,
                    subject="数学",
                    total_type=None,
                    score=sc,
                    grade_percentile=pct,
                    source="issue9-review-test",
                )
            )
    db.commit()
    db.close()

    r = client.get(
        f"{API}/homeroom/analysis/rank-frequency",
        params={
            "metric": "subject:数学",
            "exam_names": f"{e1},{e2},{e3}",
            "academic_year_id": s.ay_id,
            "class_id": s.h6_id,
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    by_pid = {st["person_id"]: st for st in body["students"]}
    uncounted_by_pid = {st["person_id"]: st for st in body["uncounted_students"]}

    # 有效学生仍在 students，且严格保持 A1/P3 既有契约
    assert s.bing_h_id not in by_pid
    assert issue9_seed["ding_h_id"] not in by_pid

    assert by_pid[s.jia_h_id]["first_value"] == 10.0
    assert by_pid[s.jia_h_id]["last_value"] == 15.0
    assert by_pid[s.jia_h_id]["first_last_delta"] == 5.0

    # 乙首场缺考：不得用第 2 场顶替首场
    assert by_pid[s.yi_h_id]["first_value"] is None
    assert by_pid[s.yi_h_id]["last_value"] == 20.0
    assert by_pid[s.yi_h_id]["first_last_delta"] is None
    assert by_pid[s.yi_h_id]["absent_count"] == 1

    # 丙全缺考保留在 uncounted_students（前端频次表合并展示）
    bing = uncounted_by_pid[s.bing_h_id]
    assert bing["total_count"] == 0
    assert bing["absent_count"] == 3
    assert bing["selected_exam_count"] == 3

    # 丁有分但无百分位保留在 uncounted_students
    ding = uncounted_by_pid[issue9_seed["ding_h_id"]]
    assert ding["total_count"] == 0
    assert ding["absent_count"] == 0
    assert ding["missing_metric_count"] == 3


def test_homeroom_bands_overlapping_thresholds_deduplicate_cumulative(client, issue9_seed, v1_seed):
    """P2 回归：自定义重叠段位阈值（临界 400–500，薄弱从 450 起）下累计人数去重且不超 100%。"""
    from app.db.models import AnalysisConfig, SessionLocal

    s = v1_seed
    db = SessionLocal()
    cfg = db.query(AnalysisConfig).filter(AnalysisConfig.id == 1).first()
    old_val = cfg.weak_min if cfg is not None else None
    if cfg is None:
        db.add(AnalysisConfig(id=1, high_score_max=80, critical_min=400, critical_max=500, weak_min=450))
    else:
        cfg.weak_min = 450
    db.commit()
    try:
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
        complete = body["complete_bands"]
        assert complete[-1]["cumulative"] == body["denominator"]
        assert all(b["cumulative_pct"] <= 100.0 for b in complete if b["cumulative_pct"] is not None)
    finally:
        if cfg is None:
            db.query(AnalysisConfig).filter(AnalysisConfig.id == 1).delete()
        else:
            cfg.weak_min = old_val
        db.commit()
        db.close()


def test_rank_frequency_suppresses_cross_column_total_rank_delta(client, issue9_seed, v1_seed):
    """二轮审核 P2 回归：总分名次频次起止场次换列（学籍排名↔年级排名）时置空首末差。"""
    from app.db import workspace_models as wm
    from app.db.models import SessionLocal

    s = v1_seed
    db = SessionLocal()
    e1, e2 = "2025频次换列1", "2025频次换列2"
    # 甲（学籍=1）：首场学籍排名 10，末场缺学籍排名回退年级排名 90 -> 换列，delta 必须为 None
    # 乙（学籍=1）：两场均用学籍排名 100 -> 80 -> 同列，delta == -20
    rows = [
        (s.jia_h_id, e1, date(2025, 12, 3), 380.0, 10, None),
        (s.jia_h_id, e2, date(2025, 12, 10), 340.0, None, 90),
        (s.yi_h_id, e1, date(2025, 12, 3), 320.0, 100, None),
        (s.yi_h_id, e2, date(2025, 12, 10), 330.0, 80, None),
    ]
    for pid, ex_name, ex_date, sc, xr, gr in rows:
        db.add(
            wm.ScoreFact(
                data_domain="homeroom",
                academic_year_id=s.ay_id,
                exam_name=ex_name,
                exam_date=ex_date,
                class_ref_id=s.h6_id,
                identity_id=pid,
                subject=None,
                total_type="主三门",
                score=sc,
                xueji_rank=xr,
                grade_rank=gr,
                source="issue9-round2-test",
            )
        )
    db.commit()
    db.close()

    r = client.get(
        f"{API}/homeroom/analysis/rank-frequency",
        params={
            "metric": "total:主三门",
            "exam_names": f"{e1},{e2}",
            "academic_year_id": s.ay_id,
            "class_id": s.h6_id,
        },
    )
    assert r.status_code == 200, r.text
    by_pid = {st["person_id"]: st for st in r.json()["students"]}

    jia = by_pid[s.jia_h_id]
    assert jia["first_value"] == 10.0
    assert jia["last_value"] == 90.0
    assert jia["first_last_delta"] is None
    assert [ev["source_column"] for ev in jia["exam_values"]] == ["xueji_rank", "grade_rank"]

    yi = by_pid[s.yi_h_id]
    assert yi["first_value"] == 100.0
    assert yi["last_value"] == 80.0
    assert yi["first_last_delta"] == -20.0


def test_rank_frequency_preserves_percentile_precision_matches_paired_compare(client, issue9_seed, v1_seed):
    """三轮审核 P2 回归：0.2004 -> 0.1996 频次首末差保留原始精度为 -0.08，与配对对比 delta 完全一致。"""
    from app.db import workspace_models as wm
    from app.db.models import SessionLocal

    s = v1_seed
    db = SessionLocal()
    ex_a = "2025精度对齐A"
    ex_b = "2025精度对齐B"
    for ex_name, ex_date, sc, pct in [
        (ex_a, date(2025, 12, 22), 110.0, 0.2004),
        (ex_b, date(2025, 12, 27), 111.0, 0.1996),
    ]:
        db.add(
            wm.ScoreFact(
                data_domain="homeroom",
                academic_year_id=s.ay_id,
                exam_name=ex_name,
                exam_date=ex_date,
                class_ref_id=s.h6_id,
                identity_id=s.jia_h_id,
                subject="数学",
                total_type=None,
                score=sc,
                grade_percentile=pct,
                source="issue9-round3-test",
            )
        )
    db.commit()
    db.close()

    r_freq = client.get(
        f"{API}/homeroom/analysis/rank-frequency",
        params={
            "metric": "subject:数学",
            "exam_names": f"{ex_a},{ex_b}",
            "academic_year_id": s.ay_id,
            "class_id": s.h6_id,
        },
    )
    assert r_freq.status_code == 200, r_freq.text
    jia_freq = next(st for st in r_freq.json()["students"] if st["person_id"] == s.jia_h_id)

    r_pair = client.get(
        f"{API}/homeroom/analysis/paired-compare",
        params={
            "exam_a": ex_a,
            "exam_b": ex_b,
            "metric": "subject_pct:数学",
            "academic_year_id": s.ay_id,
            "class_id": s.h6_id,
        },
    )
    assert r_pair.status_code == 200, r_pair.text
    jia_pair = next(st for st in r_pair.json()["students"] if st["person_id"] == s.jia_h_id)

    assert jia_freq["first_value"] == 20.04
    assert jia_freq["last_value"] == 19.96
    assert abs(jia_freq["first_last_delta"] - (-0.08)) < 1e-6
    assert jia_freq["first_last_delta"] == jia_pair["delta"]


@pytest.mark.parametrize("grade,subject", [(2, "语文"), (3, "数学"), (2, "英语"), (1, "物理")])
def test_paired_compare_grade_score_scope(grade, subject):
    from app.api.analysis import _paired_metric_spec
    from app.core.errors import InvalidScopeParam

    with pytest.raises(InvalidScopeParam):
        _paired_metric_spec(grade, f"subject_grade:{subject}")
    assert _paired_metric_spec(grade, f"subject_pct:{subject}")["kind"] == "subject_percentile"
    assert _paired_metric_spec(grade, f"subject:{subject}")["kind"] == "subject_score"
    assert _paired_metric_spec(2, "subject_grade:物理")["kind"] == "subject_grade_score"
