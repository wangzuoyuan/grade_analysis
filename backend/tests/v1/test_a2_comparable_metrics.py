"""Issue #4 [A2] 可比指标、断线规则、排名溯源与变化前三科分榜回归测试。

全部使用独立临时数据库与合成学生/考试数据，覆盖 Issue #4 全部验收条件：
1. 高二物理五场等级分显示五点；去掉第二场等级分但保留原始分，第二场留空
   且不跨缺口计算相邻变化；
2. 主三门 250、+3 165、仅单科均分 80 不连成一条线；跨学年、换排名人群和
   改变筛选范围不产生虚假变化；
3. 前 34% 到前 41% 显示「后退 7 个百分点」；1、2、2、4 并列正确；+3 缺排名
   时留空且不从等级分反推名次；
4. 前百分比与等级分变化前三科分榜，持平标「持平」绝不写下降；
5. 排名元信息注明实际列、分母、学籍回退与同分规则；越权访问仍 404。
"""

from datetime import date
from types import SimpleNamespace

import pytest

from app.analysis import comparable as cmp
from app.analysis import definitions as defs

API = "/api/v1"


# ────────────────────────── 纯函数与可比序列单测 ──────────────────────────


def test_comparable_key_and_mismatch_reasons():
    k1 = cmp.comparable_key(
        academic_year_id=1,
        grade=2,
        subject="物理",
        reference_group="teaching_class:10",
        metric="grade_score",
    )
    k_year = cmp.comparable_key(
        academic_year_id=2,
        grade=2,
        subject="物理",
        reference_group="teaching_class:10",
        metric="grade_score",
    )
    k_ref = cmp.comparable_key(
        academic_year_id=1,
        grade=2,
        subject="物理",
        reference_group="teaching_class:all",
        metric="grade_score",
    )
    k_raw = cmp.comparable_key(
        academic_year_id=1,
        grade=2,
        subject="物理",
        reference_group="teaching_class:10",
        metric="raw_score",
    )
    k_total_main3 = cmp.comparable_key(
        academic_year_id=1,
        grade=2,
        total_type="主三门",
        reference_group="admin_class:6",
        metric="total_avg",
    )
    k_total_plus3 = cmp.comparable_key(
        academic_year_id=1,
        grade=2,
        total_type="+3",
        reference_group="admin_class:6",
        metric="total_avg",
    )

    assert cmp.explain_comparable_mismatch(k1, k1) is None
    assert "跨学年" in cmp.explain_comparable_mismatch(k1, k_year)
    assert "排名范围" in cmp.explain_comparable_mismatch(k1, k_ref)
    assert "指标或单位不同" in cmp.explain_comparable_mismatch(k1, k_raw)
    assert "总分种类不同" in cmp.explain_comparable_mismatch(k_total_main3, k_total_plus3)


def test_percentile_34_to_41_and_flat_never_declined():
    """验收 3：前 34% 到前 41% 显示后退 7 个百分点；持平不写下降。"""
    res = cmp.compare_comparable_values(0.34, 0.41, unit="percentile")
    assert res["comparable"] is True
    assert res["delta"] == 7.0
    assert res["direction"] == "declined"
    assert res["direction_label"] == "相对位置下降"
    assert res["text"] == "后退 7 个百分点"

    res_pct100 = cmp.compare_comparable_values(34.0, 41.0, unit="percent_rank")
    assert res_pct100["delta"] == 7.0
    assert res_pct100["text"] == "后退 7 个百分点"

    res_up = cmp.compare_comparable_values(0.41, 0.34, unit="percentile")
    assert res_up["delta"] == -7.0
    assert res_up["direction"] == "improved"
    assert res_up["text"] == "前进 7 个百分点"

    for unit, val in (("percentile", 0.45), ("grade_score", 64.0), ("rank", 120), ("raw_score", 88.0)):
        flat = cmp.compare_comparable_values(val, val, unit=unit)
        assert flat["comparable"] is True
        assert flat["direction"] == "flat"
        assert flat["direction_label"] == "持平"
        assert flat["text"] == "持平"
        assert "下降" not in flat["direction_label"]


def test_senior_physics_five_grade_scores_and_gap_no_cross_delta():
    """验收 1：高二物理 5 场等级分 5 点；去掉第 2 场等级分保留原始分，
    第 2 场留空且不跨缺口计算相邻变化。"""
    key = cmp.comparable_key(
        academic_year_id=1,
        grade=2,
        subject="物理",
        reference_group="school_grade:2",
        metric="grade_score",
    )
    five = [
        {"exam_key": f"e{i}", "exam_name": f"第{i}次考", "value": g, "comparable_key": key}
        for i, g in enumerate([64, 61, 58, 67, 70], start=1)
    ]
    full_series = cmp.build_comparable_series(five, unit="grade_score")
    assert full_series["valid_count"] == 5
    assert full_series["gap_count"] == 0
    assert len(full_series["segments"]) == 1
    assert full_series["points"][2]["adjacent_delta"]["delta"] == -3.0

    # 去掉第二场等级分，保留原始分（由调用方标明缺失原因）
    with_gap = list(five)
    with_gap[1] = {
        "exam_key": "e2",
        "exam_name": "第2次考",
        "value": None,
        "comparable_key": key,
        "missing_reason": "该场缺等级分（保留原始分 85），不混入原始分",
    }
    gap_series = cmp.build_comparable_series(with_gap, unit="grade_score")
    assert gap_series["valid_count"] == 4
    assert gap_series["gap_count"] == 1
    assert gap_series["segments"] == [[0], [2, 3, 4]]
    assert gap_series["points"][1]["value"] is None
    assert "保留原始分 85" in gap_series["points"][1]["missing_reason"]
    # 第 2 场与第 3 场的相邻变化均不可比（绝不跨缺口拿第 3 场减第 1 场）
    assert gap_series["points"][1]["adjacent_delta"]["comparable"] is False
    assert gap_series["points"][2]["adjacent_delta"]["comparable"] is False
    assert gap_series["points"][2]["adjacent_delta"]["delta"] is None
    assert "不跨缺口" in gap_series["points"][2]["adjacent_delta"]["reason"]
    # 缺口之后的第 3→4 场正常相邻可比
    assert gap_series["points"][3]["adjacent_delta"]["comparable"] is True
    assert gap_series["points"][3]["adjacent_delta"]["delta"] == 9.0


def test_cross_year_population_and_total_type_break_without_false_change():
    """验收 2：主三门 250 / +3 165 / 单科 80 不连成一线；跨学年与换群体断线不产生虚假变化。"""
    k_main3 = cmp.comparable_key(
        academic_year_id=1, grade=2, total_type="主三门", reference_group="admin_class:6", metric="total_avg"
    )
    k_plus3 = cmp.comparable_key(
        academic_year_id=1, grade=2, total_type="+3", reference_group="admin_class:6", metric="total_avg"
    )
    k_subj = cmp.comparable_key(
        academic_year_id=1, grade=2, subject="语文", reference_group="admin_class:6", metric="subject_avg"
    )
    mixed = cmp.build_comparable_series(
        [
            {"exam_name": "考1", "value": 250.0, "comparable_key": k_main3},
            {"exam_name": "考2", "value": 165.0, "comparable_key": k_plus3},
            {"exam_name": "考3", "value": 80.0, "comparable_key": k_subj},
        ],
        unit="total_avg",
    )
    assert len(mixed["segments"]) == 3
    assert mixed["points"][1]["break_before"] is True
    assert mixed["points"][1]["adjacent_delta"]["comparable"] is False
    assert mixed["points"][2]["break_before"] is True
    assert mixed["points"][2]["adjacent_delta"]["comparable"] is False

    # 跨学年 & 换排名人群
    k_y1 = cmp.comparable_key(
        academic_year_id=1, grade=1, subject="物理", reference_group="teaching_class:1", metric="scope_rank"
    )
    k_y2 = cmp.comparable_key(
        academic_year_id=2, grade=2, subject="物理", reference_group="teaching_class:1", metric="scope_rank"
    )
    k_pop = cmp.comparable_key(
        academic_year_id=2, grade=2, subject="物理", reference_group="teaching_class:all", metric="scope_rank"
    )
    cross = cmp.build_comparable_series(
        [
            {"exam_name": "高一期末", "value": 5, "comparable_key": k_y1},
            {"exam_name": "高二期中", "value": 3, "comparable_key": k_y2},
            {"exam_name": "高二期末", "value": 12, "comparable_key": k_pop},
        ],
        unit="rank",
    )
    assert cross["segments"] == [[0], [1], [2]]
    assert cross["points"][1]["adjacent_delta"]["comparable"] is False
    assert "跨学年" in cross["points"][1]["adjacent_delta"]["reason"]
    assert cross["points"][2]["adjacent_delta"]["comparable"] is False
    assert "排名范围" in cross["points"][2]["adjacent_delta"]["reason"]


def test_rank_provenance_xueji_fallback_tie_1224_and_plus3_blank():
    """验收 3：1、2、2、4 并列正确；学籍回退与实际列注明；+3 缺排名留空。"""
    ranks = defs.min_ranks([(1, 95.0), (2, 88.0), (3, 88.0), (4, 80.0), (5, None)])
    assert ranks == {1: 1, 2: 2, 3: 2, 4: 4, 5: None}

    # 学籍=1 优先学籍排名，缺时回退年级排名
    r_xj1 = cmp.resolve_year_rank_detail(15, 22, xueji=1, total_type="主三门", denominator=40)
    assert r_xj1["rank"] == 15 and r_xj1["column"] == "xueji_rank" and r_xj1["fallback_used"] is False
    r_xj1_fb = cmp.resolve_year_rank_detail(None, 22, xueji=1, total_type="主三门", denominator=40)
    assert r_xj1_fb["rank"] == 22 and r_xj1_fb["column"] == "grade_rank" and r_xj1_fb["fallback_used"] is True

    # 学籍非 1 只认年级排名，不回退学籍排名
    r_xj2 = cmp.resolve_year_rank_detail(3, None, xueji=2, total_type="主三门")
    assert r_xj2["rank"] is None and r_xj2["column"] is None and r_xj2["fallback_used"] is False
    assert "不回退" in r_xj2["xueji_rule"]

    # +3 缺排名时留空，不从等级分反推
    r_plus3 = cmp.resolve_year_rank_detail(None, None, xueji=1, total_type="+3")
    assert r_plus3["rank"] is None
    assert "不从等级分反推名次" in r_plus3["missing_reason"]


def test_compare_to_target_guards_comparable_key():
    key_pct = cmp.comparable_key(
        academic_year_id=1, grade=1, subject="语文", reference_group="school_grade:1", metric="grade_percentile"
    )
    key_grade = cmp.comparable_key(
        academic_year_id=1, grade=2, subject="物理", reference_group="school_grade:2", metric="grade_score"
    )
    hit = cmp.compare_to_target(25.0, 30.0, unit="percent_rank", value_key=key_pct, target_key=key_pct)
    assert hit["comparable"] is True and hit["met"] is True
    mismatch = cmp.compare_to_target(67.0, 30.0, unit="percent_rank", value_key=key_grade, target_key=key_pct)
    assert mismatch["comparable"] is False and mismatch["met"] is None


def test_allowed_subject_metrics_by_grade_and_regime():
    g1_phy = cmp.allowed_subject_metrics(1, "物理")
    assert [m["id"] for m in g1_phy] == ["grade_percentile", "raw_score"]
    g2_chn = cmp.allowed_subject_metrics(2, "语文")
    assert [m["id"] for m in g2_chn] == ["grade_percentile", "raw_score"]
    g2_phy = cmp.allowed_subject_metrics(2, "物理")
    assert [m["id"] for m in g2_phy] == ["grade_score", "raw_score"]


# ────────────────────────── API 集成回归测试 ──────────────────────────


@pytest.fixture(scope="module")
def a2_seed(v1_seed):
    """在 v1_seed 基础上种高二物理五场（含第 2 场缺等级分）、分口径总分三场、
    同分并列（1、2、2、4）、前 34%→前 41%、持平科目与 +3 无排名总分。"""
    from app.db import workspace_models as wm
    from app.db.models import SessionLocal

    s = v1_seed
    db = SessionLocal()
    try:
        # 同分并列测试用教学班补充一名学生（T6 原有甲T/乙T/丁T，再加戊T，共 4 人）
        wu_t = wm.WsStudentIdentity(data_domain="teaching", display_name="秦戊T")
        db.add(wu_t)
        db.flush()
        db.add(
            wm.TeachingClassMember(
                teaching_class_id=s.t6_id,
                identity_id=wu_t.id,
                valid_from=date(2025, 9, 1),
                source="a2-test",
            )
        )
        # 设定 T6 年级为高二，确保高二物理规则触发
        t6 = db.get(wm.TeachingClass, s.t6_id)
        t6.grade = 2

        # 设定甲学籍=1，乙学籍=2（测试学籍回退规则）
        jia_h = db.get(wm.WsStudentIdentity, s.jia_h_id)
        yi_h = db.get(wm.WsStudentIdentity, s.yi_h_id)
        jia_h.xueji = 1
        yi_h.xueji = 2

        def make_event(name, grade=2):
            ev = wm.WorkspaceExamEvent(academic_year_id=s.ay_id, grade=grade, exam_name=name)
            db.add(ev)
            db.flush()
            return ev

        # ── 1) 教学域：高二物理五场（第 2 场去掉等级分但保留原始分 85；第 1 场构造 1、2、2、4 并列）──
        phy_exams = [
            ("A2物理第1考", date(2025, 10, 10), 88.0, 64.0),
            ("A2物理第2考", date(2025, 10, 25), 85.0, None),   # 去掉等级分，保留原始分
            ("A2物理第3考", date(2025, 11, 10), 82.0, 58.0),
            ("A2物理第4考", date(2025, 11, 25), 90.0, 67.0),
            ("A2物理第5考", date(2025, 12, 10), 92.0, 70.0),
        ]
        phy_keys = []
        for idx, (ename, edate, jia_raw, jia_grade) in enumerate(phy_exams):
            ev = make_event(ename, grade=2)
            phy_keys.append(f"event:{ev.id}")
            # 第 1 场：95, 88, 88, 80 → min-rank 1, 2, 2, 4
            if idx == 0:
                rows = [
                    (s.jia_t_id, 95.0, 70.0),
                    (s.yi_t_id, 88.0, 64.0),
                    (s.ding_t_id, 88.0, 64.0),
                    (wu_t.id, 80.0, 58.0),
                ]
            else:
                rows = [
                    (s.jia_t_id, jia_raw, jia_grade),
                    (s.yi_t_id, 80.0, None if jia_grade is None else 58.0),
                    (s.ding_t_id, 76.0, None if jia_grade is None else 55.0),
                    (wu_t.id, 72.0, None if jia_grade is None else 52.0),
                ]
            for pid, raw_val, gs_val in rows:
                db.add(
                    wm.ScoreFact(
                        data_domain="teaching",
                        academic_year_id=s.ay_id,
                        exam_name=ename,
                        exam_date=edate,
                        exam_event_id=ev.id,
                        class_ref_id=s.t6_id,
                        identity_id=pid,
                        subject="物理",
                        total_type=None,
                        score=raw_val,
                        grade_score=gs_val,
                        source="a2-test",
                    )
                )

        # ── 2) 班主任域：三场不同口径（主三门 250 / 仅 +3 165 / 仅单科均分 80）──
        ev_m3 = make_event("A2仅主三门考", grade=2)
        ev_p3 = make_event("A2仅加三考", grade=2)
        ev_sub = make_event("A2仅单科考", grade=2)
        for pid, xj_r, gr_r in ((s.jia_h_id, None, 48), (s.yi_h_id, 5, 110)):
            db.add(
                wm.ScoreFact(
                    data_domain="homeroom",
                    academic_year_id=s.ay_id,
                    exam_name=ev_m3.exam_name,
                    exam_date=date(2025, 10, 15),
                    exam_event_id=ev_m3.id,
                    class_ref_id=s.h6_id,
                    identity_id=pid,
                    subject=None,
                    total_type="主三门",
                    score=250.0,
                    xueji_rank=xj_r,
                    grade_rank=gr_r,
                    source="a2-test",
                )
            )
            db.add(
                wm.ScoreFact(
                    data_domain="homeroom",
                    academic_year_id=s.ay_id,
                    exam_name=ev_p3.exam_name,
                    exam_date=date(2025, 11, 1),
                    exam_event_id=ev_p3.id,
                    class_ref_id=s.h6_id,
                    identity_id=pid,
                    subject=None,
                    total_type="+3",
                    score=165.0,
                    xueji_rank=None,
                    grade_rank=None,
                    source="a2-test",
                )
            )
            db.add(
                wm.ScoreFact(
                    data_domain="homeroom",
                    academic_year_id=s.ay_id,
                    exam_name=ev_sub.exam_name,
                    exam_date=date(2025, 11, 15),
                    exam_event_id=ev_sub.id,
                    class_ref_id=s.h6_id,
                    identity_id=pid,
                    subject="语文",
                    total_type=None,
                    score=80.0,
                    grade_percentile=0.34,
                    source="a2-test",
                )
            )

        # ── 3) 班主任变化分解：前 34% → 前 41%（后退 7 个百分点）、持平、选科纯等级分、+3 无排名 ──
        ev_c1 = make_event("A2变化考1", grade=2)
        ev_c2 = make_event("A2变化考2", grade=2)
        change_facts = [
            # 语文：前 34% → 前 41%（后退 7 个百分点）
            (ev_c1, date(2026, 1, 10), "语文", None, 108.0, 0.34, None, None, None),
            (ev_c2, date(2026, 2, 10), "语文", None, 102.0, 0.41, None, None, None),
            # 数学：前 20% → 前 20%（持平，绝不写下降）
            (ev_c1, date(2026, 1, 10), "数学", None, 120.0, 0.20, None, None, None),
            (ev_c2, date(2026, 2, 10), "数学", None, 120.0, 0.20, None, None, None),
            # 物理：选科仅有等级分（61 → 67，+6 分），无年级百分位
            (ev_c1, date(2026, 1, 10), "物理", None, 80.0, None, 61.0, None, None),
            (ev_c2, date(2026, 2, 10), "物理", None, 89.0, None, 67.0, None, None),
            # 化学：选科等级分持平（58 → 58）
            (ev_c1, date(2026, 1, 10), "化学", None, 75.0, None, 58.0, None, None),
            (ev_c2, date(2026, 2, 10), "化学", None, 76.0, None, 58.0, None, None),
            # 主三门：学籍=1 考 1 缺学籍名次回退年级名次 60 → 考 2 学籍名次 52
            (ev_c1, date(2026, 1, 10), None, "主三门", 320.0, 0.25, None, None, 60),
            (ev_c2, date(2026, 2, 10), None, "主三门", 328.0, 0.22, None, 52, 55),
            # +3：无名次，留空且说明原因
            (ev_c1, date(2026, 1, 10), None, "+3", 174.0, None, None, None, None),
            (ev_c2, date(2026, 2, 10), None, "+3", 180.0, None, None, None, None),
        ]
        for ev, edate, subj, tt, sc, pct, gs, xjr, grr in change_facts:
            db.add(
                wm.ScoreFact(
                    data_domain="homeroom",
                    academic_year_id=s.ay_id,
                    exam_name=ev.exam_name,
                    exam_date=edate,
                    exam_event_id=ev.id,
                    class_ref_id=s.h6_id,
                    identity_id=s.jia_h_id,
                    subject=subj,
                    total_type=tt,
                    score=sc,
                    grade_percentile=pct,
                    grade_score=gs,
                    xueji_rank=xjr,
                    grade_rank=grr,
                    source="a2-test",
                )
            )

        db.commit()
        payload = SimpleNamespace(
            ay_id=s.ay_id,
            h6_id=s.h6_id,
            t6_id=s.t6_id,
            jia_h_id=s.jia_h_id,
            yi_h_id=s.yi_h_id,
            jia_t_id=s.jia_t_id,
            yi_t_id=s.yi_t_id,
            ding_t_id=s.ding_t_id,
            wu_t_id=wu_t.id,
            phy_keys=phy_keys,
            ev_m3_key=f"event:{ev_m3.id}",
            ev_p3_key=f"event:{ev_p3.id}",
            ev_sub_key=f"event:{ev_sub.id}",
            ev_c1_key=f"event:{ev_c1.id}",
            ev_c2_key=f"event:{ev_c2.id}",
        )
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
    yield payload


def test_api_teaching_stats_and_students_tie_1224_and_gap(client, a2_seed):
    """教学分析端点：第 1 场 1、2、2、4 并列正确且带分母/规则说明；第 2 场缺等级分时
    grade_score_avg 为 None 而原始分 avg 保留 78.25。"""
    r_students = client.get(
        f"{API}/teaching/analysis/exams/{a2_seed.phy_keys[0]}/students",
        params={"teaching_class_id": a2_seed.t6_id, "academic_year_id": a2_seed.ay_id},
    )
    assert r_students.status_code == 200, r_students.text
    body = r_students.json()
    assert body["grade"] == 2
    assert body["rank_denominator"] == 4
    assert "1、2、2、4" in body["rank_rule"]
    assert "不从等级分反推名次" in body["rank_rule"]
    ranks_by_pid = {row["person_id"]: row["rank"] for row in body["students"]}
    assert ranks_by_pid == {
        a2_seed.jia_t_id: 1,
        a2_seed.yi_t_id: 2,
        a2_seed.ding_t_id: 2,
        a2_seed.wu_t_id: 4,
    }

    # 第 2 场去掉等级分保留原始分：grade_score_avg 必须为 None，原始分 avg 仍保留
    r_stats_gap = client.get(
        f"{API}/teaching/analysis/exams/{a2_seed.phy_keys[1]}/stats",
        params={"teaching_class_id": a2_seed.t6_id, "academic_year_id": a2_seed.ay_id},
    )
    assert r_stats_gap.status_code == 200, r_stats_gap.text
    gap_body = r_stats_gap.json()
    assert gap_body["grade"] == 2
    assert gap_body["avg"] is not None
    assert gap_body["grade_score_avg"] is None
    assert gap_body["grade_score_valid_count"] == 0
    assert gap_body["rank_denominator"] == 4

    # 第 5 场有等级分：grade_score_avg 正常输出，与原始分 avg 严格分列
    r_stats_ok = client.get(
        f"{API}/teaching/analysis/exams/{a2_seed.phy_keys[4]}/stats",
        params={"teaching_class_id": a2_seed.t6_id, "academic_year_id": a2_seed.ay_id},
    )
    assert r_stats_ok.status_code == 200
    ok_body = r_stats_ok.json()
    assert ok_body["grade_score_avg"] == 58.75
    assert ok_body["grade_score_valid_count"] == 4
    assert ok_body["avg"] != ok_body["grade_score_avg"]


def test_api_teaching_profile_preserves_grade_label_and_gap(client, a2_seed):
    """教学学生画像：返回 exam_key、grade、grade_label，第 2 场 grade_score=None 保留 score=85。"""
    r = client.get(
        f"{API}/teaching/students/{a2_seed.jia_t_id}",
        params={"teaching_class_id": a2_seed.t6_id, "academic_year_id": a2_seed.ay_id},
    )
    assert r.status_code == 200, r.text
    exams = {e["exam_name"]: e for e in r.json()["subjects"][0]["exams"]}
    assert exams["A2物理第1考"]["grade"] == 2
    assert exams["A2物理第1考"]["grade_score"] == 70.0
    assert exams["A2物理第1考"]["grade_label"] == "A+"
    assert exams["A2物理第1考"]["exam_key"] == a2_seed.phy_keys[0]
    assert exams["A2物理第2考"]["score"] == 85.0
    assert exams["A2物理第2考"]["grade_score"] is None
    assert exams["A2物理第2考"]["grade_label"] is None


def test_api_homeroom_stats_separates_totals_and_marks_plus3_rankless(client, a2_seed):
    """班主任统计端点：主三门 250 / +3 165 / 仅单科 80 严格分场分口径，+3 名次留空并注明原因。"""
    r_m3 = client.get(
        f"{API}/homeroom/analysis/exams/{a2_seed.ev_m3_key}/stats",
        params={"academic_year_id": a2_seed.ay_id},
    )
    assert r_m3.status_code == 200
    m3 = r_m3.json()
    assert m3["grade"] == 2
    assert m3["totals"][0]["total_type"] == "主三门"
    assert m3["totals"][0]["avg"] == 250.0
    assert m3["totals"][0]["rank_min"] == 48 and m3["totals"][0]["rank_max"] == 110
    assert m3["totals"][0]["rank_count"] == 2

    r_p3 = client.get(
        f"{API}/homeroom/analysis/exams/{a2_seed.ev_p3_key}/stats",
        params={"academic_year_id": a2_seed.ay_id},
    )
    assert r_p3.status_code == 200
    p3 = r_p3.json()
    assert p3["totals"][0]["total_type"] == "+3"
    assert p3["totals"][0]["avg"] == 165.0
    assert p3["totals"][0]["rank_min"] is None and p3["totals"][0]["rank_max"] is None
    assert "不从等级分反推名次" in p3["totals"][0]["rank_rule"]

    r_sub = client.get(
        f"{API}/homeroom/analysis/exams/{a2_seed.ev_sub_key}/stats",
        params={"academic_year_id": a2_seed.ay_id},
    )
    assert r_sub.status_code == 200
    sub = r_sub.json()
    assert sub["totals"] == []
    assert sub["subjects"][0]["subject"] == "语文"
    assert sub["subjects"][0]["avg"] == 80.0


def test_api_changes_split_boards_flat_not_declined_and_rank_meta(client, a2_seed):
    """changes API：前 34%→前 41% 后退 7 个百分点；前百分比与等级分分榜；
    持平标「持平」绝不写下降；学籍回退列与 +3 缺排名留空正确输出。"""
    r = client.get(
        f"{API}/homeroom/diagnosis/changes/student",
        params={
            "person_id": a2_seed.jia_h_id,
            "from_exam": "A2变化考1",
            "to_exam": "A2变化考2",
            "academic_year_id": a2_seed.ay_id,
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    by_subj = {item["subject"]: item for item in body["subjects"]}

    # 语文：前 34% → 前 41% = 后退 7 个百分点
    assert by_subj["语文"]["percentile_change"] == 7.0
    assert by_subj["语文"]["percentile_change_text"] == "后退 7 个百分点"
    assert by_subj["语文"]["percentile_direction"] == "相对位置下降"

    # 数学：前 20% → 前 20% = 持平（绝不写下降）
    assert by_subj["数学"]["percentile_change"] == 0.0
    assert by_subj["数学"]["percentile_direction"] == "持平"
    assert by_subj["数学"]["percentile_change_text"] == "持平"

    # 物理：选科等级分 61(B) → 67(A)，无年级百分位
    assert by_subj["物理"]["from"]["grade_label"] == "B"
    assert by_subj["物理"]["to"]["grade_label"] == "A"
    assert by_subj["物理"]["grade_score_change"] == 6.0
    assert by_subj["物理"]["grade_score_change_text"] == "提高 6 分"
    assert by_subj["物理"]["percentile_change"] is None

    # 变化前三科分榜：前百分比榜仅含 语文/数学（数学为「持平」），等级分榜仅含 物理/化学（化学为「持平」）
    pct_board = body["percentile_top_movers"]
    grade_board = body["grade_score_top_movers"]
    assert body["top_movers"] == pct_board
    assert [(m["subject"], m["percentile_change"], m["direction"]) for m in pct_board] == [
        ("语文", 7.0, "相对位置下降"),
        ("数学", 0.0, "持平"),
    ]
    assert [(m["subject"], m["grade_score_change"], m["direction"]) for m in grade_board] == [
        ("物理", 6.0, "等级分上升"),
        ("化学", 0.0, "持平"),
    ]
    # 分榜隔离：纯等级分科目绝不混入百分位榜，纯百分位科目绝不混入等级分榜
    assert all(m["subject"] not in ("物理", "化学") for m in pct_board)
    assert all(m["subject"] not in ("语文", "数学") for m in grade_board)

    # 主三门名次溯源：考 1 学籍=1 缺学籍名次回退年级名次 60，考 2 取学籍名次 52；
    # 两侧实际取值列切换（grade_rank → xueji_rank），参照群体不同：
    # 必须保留两边原始 rank 与 rank_meta，rank_change/direction/text 置空并说明原因。
    main3 = body["main3"]
    assert main3["from"]["rank"] == 60
    assert main3["from"]["rank_meta"]["column"] == "grade_rank"
    assert main3["from"]["rank_meta"]["fallback_used"] is True
    assert main3["to"]["rank"] == 52
    assert main3["to"]["rank_meta"]["column"] == "xueji_rank"
    assert main3["to"]["rank_meta"]["fallback_used"] is False
    assert main3["rank_change"] is None
    assert main3["rank_direction"] is None
    assert main3["rank_change_text"] is None
    assert "两次排名方式不同" in main3["missing_reason"]
    assert "年级排名 → 学籍排名" in main3["missing_reason"]

    # 严格遵守变化分解禁因果词红线
    blob = str(body)
    for banned in ("因为", "由于", "导致", "归因", "原因归"):
        assert banned not in blob

    # +3 缺排名留空
    plus3 = next(t for t in body["totals"] if t["total_type"] == "+3")
    assert plus3["from"]["rank"] is None and plus3["to"]["rank"] is None
    assert plus3["rank_change"] is None
    assert "不从等级分反推名次" in plus3["missing_reason"]


def test_rank_column_switch_guard_bidirectional_and_same_column():
    """审核 P1 #1：学籍排名与年级排名双向切换均不计算名次变化，同列正常计算。"""
    from app.diagnosis.changes import _total_change

    def make_fact(score, xueji_rank, grade_rank):
        return SimpleNamespace(
            score=score,
            xueji_rank=xueji_rank,
            grade_rank=grade_rank,
            grade_score=None,
            grade_percentile=None,
            subject=None,
            total_type="主三门",
        )

    # 复现用例：xueji=1，考1 有学籍名次 10/年级名次 20，考2 缺学籍名次仅年级名次 20
    # 实际年级名次未变，绝不能输出「后退 10 名」
    sw_forward = _total_change(
        make_fact(250.0, 10, 20),
        make_fact(250.0, None, 20),
        "homeroom",
        "主三门",
        xueji=1,
    )
    assert sw_forward["from"]["rank"] == 10
    assert sw_forward["from"]["rank_meta"]["column"] == "xueji_rank"
    assert sw_forward["to"]["rank"] == 20
    assert sw_forward["to"]["rank_meta"]["column"] == "grade_rank"
    assert sw_forward["rank_change"] is None
    assert sw_forward["rank_direction"] is None
    assert sw_forward["rank_change_text"] is None
    assert "学籍排名 → 年级排名" in sw_forward["missing_reason"]

    # 反向切换：grade_rank → xueji_rank
    sw_reverse = _total_change(
        make_fact(250.0, None, 20),
        make_fact(250.0, 10, 20),
        "homeroom",
        "主三门",
        xueji=1,
    )
    assert sw_reverse["from"]["rank"] == 20
    assert sw_reverse["from"]["rank_meta"]["column"] == "grade_rank"
    assert sw_reverse["to"]["rank"] == 10
    assert sw_reverse["to"]["rank_meta"]["column"] == "xueji_rank"
    assert sw_reverse["rank_change"] is None
    assert sw_reverse["rank_direction"] is None
    assert sw_reverse["rank_change_text"] is None
    assert "年级排名 → 学籍排名" in sw_reverse["missing_reason"]

    # 同列正常计算：xueji_rank → xueji_rank
    same_xj = _total_change(
        make_fact(250.0, 10, 20),
        make_fact(260.0, 8, 16),
        "homeroom",
        "主三门",
        xueji=1,
    )
    assert same_xj["rank_change"] == -2
    assert same_xj["rank_change_text"] == "前进 2 名"
    assert same_xj["missing_reason"] is None

    # 同列回退正常计算：grade_rank → grade_rank
    same_gr = _total_change(
        make_fact(250.0, None, 20),
        make_fact(245.0, None, 25),
        "homeroom",
        "主三门",
        xueji=1,
    )
    assert same_gr["rank_change"] == 5
    assert same_gr["rank_change_text"] == "后退 5 名"
    assert same_gr["missing_reason"] is None


def test_class_group_skips_rank_column_switch_pairs():
    """班级分组名次统计：跳过前后取值列切换的学生，保留同列学生。"""
    from app.diagnosis.changes import _build_group

    from_records = {
        1: {"score": 250.0, "percentile": 0.45, "rank": 10, "rank_column": "xueji_rank", "grade_score": None},
        2: {"score": 240.0, "percentile": 0.48, "rank": 30, "rank_column": "xueji_rank", "grade_score": None},
        3: {"score": 230.0, "percentile": 0.50, "rank": 50, "rank_column": "xueji_rank", "grade_score": None},
    }
    to_records = {
        # 学生 1 发生列切换（xueji_rank → grade_rank），不计入名次变化
        1: {"score": 250.0, "percentile": 0.45, "rank": 20, "rank_column": "grade_rank", "grade_score": None},
        2: {"score": 250.0, "percentile": 0.40, "rank": 25, "rank_column": "xueji_rank", "grade_score": None},
        3: {"score": 235.0, "percentile": 0.48, "rank": 50, "rank_column": "xueji_rank", "grade_score": None},
    }
    grp = _build_group(
        "p40_60",
        "40%-60%",
        [1, 2, 3],
        from_records,
        to_records,
        data_domain="homeroom",
        rank_basis="year_rank",
    )
    assert grp["n"] == 3
    assert grp["total_change_avg"] == 5.0  # (0 + 10 + 5) / 3
    rk = grp["rank_change"]
    assert rk["counted_n"] == 2
    assert rk["improved_n"] == 1 and rk["unchanged_n"] == 1 and rk["declined_n"] == 0
    assert rk["excluded_column_mismatch_n"] == 1
    assert rk["excluded_column_mismatch_person_ids"] == [1]

    # 全部发生列切换时：counted_n=0 且输出明确原因
    all_switched = _build_group(
        "p40_60",
        "40%-60%",
        [1, 2, 3],
        from_records,
        {
            1: {"score": 250.0, "percentile": 0.45, "rank": 20, "rank_column": "grade_rank", "grade_score": None},
            2: {"score": 250.0, "percentile": 0.40, "rank": 35, "rank_column": "grade_rank", "grade_score": None},
            3: {"score": 235.0, "percentile": 0.48, "rank": 60, "rank_column": "grade_rank", "grade_score": None},
        },
        data_domain="homeroom",
        rank_basis="year_rank",
    )
    assert all_switched["rank_change"]["counted_n"] == 0
    assert all_switched["rank_change"]["excluded_column_mismatch_n"] == 3
    assert "取值列切换" in all_switched["rank_change"]["missing_reason"]


def test_api_report_exposes_rank_column_and_scope_isolation(client, a2_seed):
    """学生报告端点带实际排名列与回退标识，且越界学生仍 404。"""
    r_ok = client.get(
        f"{API}/homeroom/students/{a2_seed.jia_h_id}/report",
        params={"academic_year_id": a2_seed.ay_id},
    )
    assert r_ok.status_code == 200
    totals = {t["total_type"]: t["exams"] for t in r_ok.json()["totals"]}
    m3_exam = next(e for e in totals["主三门"] if e["exam_name"] == "A2仅主三门考")
    assert m3_exam["rank"] == 48
    assert m3_exam["rank_column"] == "grade_rank"
    assert m3_exam["rank_fallback_used"] is True
    p3_exam = next(e for e in totals["+3"] if e["exam_name"] == "A2仅加三考")
    assert p3_exam["rank"] is None
    assert "不从等级分反推名次" in p3_exam["rank_rule"]

    # 权限隔离：教学域学生不可经班主任端点读取
    r_denied = client.get(
        f"{API}/homeroom/students/{a2_seed.jia_t_id}/report",
        params={"academic_year_id": a2_seed.ay_id},
    )
    assert r_denied.status_code == 404


def test_api_same_name_exams_emit_distinct_stable_exam_keys(client, a2_seed):
    """审核 P1 #2：同名不同事件/不同日期的考试在画像与报告端点均返回独立稳定 exam_key，
    绝不退化为裸 exam_name 导致前端覆盖合并。"""
    from app.db import workspace_models as wm
    from app.db.models import SessionLocal

    db = SessionLocal()
    try:
        ev1 = wm.WorkspaceExamEvent(academic_year_id=a2_seed.ay_id, grade=2, exam_name="A2同名月考")
        ev2 = wm.WorkspaceExamEvent(academic_year_id=a2_seed.ay_id, grade=2, exam_name="A2同名月考")
        db.add_all([ev1, ev2])
        db.flush()
        ev1_id, ev2_id = ev1.id, ev2.id

        # 两场同名事件考 + 一场同名旧库无事件考：三场均名为「A2同名月考」，
        # 且仅第 1 场事件考有语文，三场各自应返回独立稳定 exam_key
        db.add_all(
            [
                wm.ScoreFact(
                    data_domain="homeroom",
                    academic_year_id=a2_seed.ay_id,
                    exam_name="A2同名月考",
                    exam_date=date(2025, 8, 20),
                    exam_event_id=None,
                    class_ref_id=a2_seed.h6_id,
                    identity_id=a2_seed.jia_h_id,
                    subject=None,
                    total_type="主三门",
                    score=240.0,
                    xueji_rank=18,
                    source="a2-same-name-legacy",
                ),
                wm.ScoreFact(
                    data_domain="homeroom",
                    academic_year_id=a2_seed.ay_id,
                    exam_name="A2同名月考",
                    exam_date=date(2025, 9, 1),
                    exam_event_id=ev1_id,
                    class_ref_id=a2_seed.h6_id,
                    identity_id=a2_seed.jia_h_id,
                    subject=None,
                    total_type="主三门",
                    score=250.0,
                    xueji_rank=10,
                    source="a2-same-name",
                ),
                wm.ScoreFact(
                    data_domain="homeroom",
                    academic_year_id=a2_seed.ay_id,
                    exam_name="A2同名月考",
                    exam_date=date(2025, 9, 1),
                    exam_event_id=ev1_id,
                    class_ref_id=a2_seed.h6_id,
                    identity_id=a2_seed.jia_h_id,
                    subject="语文",
                    total_type=None,
                    score=90.0,
                    grade_percentile=0.20,
                    source="a2-same-name",
                ),
                wm.ScoreFact(
                    data_domain="homeroom",
                    academic_year_id=a2_seed.ay_id,
                    exam_name="A2同名月考",
                    exam_date=date(2025, 10, 1),
                    exam_event_id=ev2_id,
                    class_ref_id=a2_seed.h6_id,
                    identity_id=a2_seed.jia_h_id,
                    subject=None,
                    total_type="主三门",
                    score=265.0,
                    xueji_rank=6,
                    source="a2-same-name",
                ),
                # 教学域两场同名事件考同样独立输出稳定 exam_key
                wm.ScoreFact(
                    data_domain="teaching",
                    academic_year_id=a2_seed.ay_id,
                    exam_name="A2同名月考",
                    exam_date=date(2025, 9, 1),
                    exam_event_id=ev1_id,
                    class_ref_id=a2_seed.t6_id,
                    identity_id=a2_seed.jia_t_id,
                    subject="物理",
                    total_type=None,
                    score=84.0,
                    grade_score=61.0,
                    source="a2-same-name",
                ),
                wm.ScoreFact(
                    data_domain="teaching",
                    academic_year_id=a2_seed.ay_id,
                    exam_name="A2同名月考",
                    exam_date=date(2025, 10, 1),
                    exam_event_id=ev2_id,
                    class_ref_id=a2_seed.t6_id,
                    identity_id=a2_seed.jia_t_id,
                    subject="物理",
                    total_type=None,
                    score=91.0,
                    grade_score=67.0,
                    source="a2-same-name",
                ),
            ]
        )
        db.commit()
    finally:
        db.close()

    r = client.get(
        f"{API}/homeroom/students/{a2_seed.jia_h_id}/report",
        params={"academic_year_id": a2_seed.ay_id},
    )
    assert r.status_code == 200, r.text
    totals = {t["total_type"]: t["exams"] for t in r.json()["totals"]}
    same_rows = [e for e in totals["主三门"] if e["exam_name"] == "A2同名月考"]
    assert [(e["exam_key"], e["exam_date"], e["score"]) for e in same_rows] == [
        ("legacy:A2同名月考|2025-08-20", "2025-08-20", 240.0),
        (f"event:{ev1_id}", "2025-09-01", 250.0),
        (f"event:{ev2_id}", "2025-10-01", 265.0),
    ]

    r_tp = client.get(
        f"{API}/teaching/students/{a2_seed.jia_t_id}",
        params={"teaching_class_id": a2_seed.t6_id, "academic_year_id": a2_seed.ay_id},
    )
    assert r_tp.status_code == 200, r_tp.text
    same_tp = [e for e in r_tp.json()["subjects"][0]["exams"] if e["exam_name"] == "A2同名月考"]
    assert [(e["exam_key"], e["exam_date"], e["score"]) for e in same_tp] == [
        (f"event:{ev1_id}", "2025-09-01", 84.0),
        (f"event:{ev2_id}", "2025-10-01", 91.0),
    ]


def test_api_a1_a2_integration_shields_absent_residuals(client, a2_seed):
    """集成 #3 (A1) + #4 (A2)：缺考行（score=None）残留的等级分/百分位/名次在统计、
    画像、报告与变化分解端点全部屏蔽，不污染均分、名次范围或变化量。"""
    from app.db import workspace_models as wm
    from app.db.models import SessionLocal

    db = SessionLocal()
    try:
        ev_h = wm.WorkspaceExamEvent(academic_year_id=a2_seed.ay_id, grade=2, exam_name="A2缺考残留班主任考")
        ev_t = wm.WorkspaceExamEvent(academic_year_id=a2_seed.ay_id, grade=2, exam_name="A2缺考残留教学考")
        db.add_all([ev_h, ev_t])
        db.flush()
        ev_h_id, ev_t_id = ev_h.id, ev_t.id

        # 班主任域：甲实考，乙缺考但库内残留极值（等级分 70、前 1%、名次 1）
        db.add_all(
            [
                wm.ScoreFact(
                    data_domain="homeroom",
                    academic_year_id=a2_seed.ay_id,
                    exam_name=ev_h.exam_name,
                    exam_date=date(2026, 3, 1),
                    exam_event_id=ev_h_id,
                    class_ref_id=a2_seed.h6_id,
                    identity_id=a2_seed.jia_h_id,
                    subject="物理",
                    total_type=None,
                    score=80.0,
                    grade_score=58.0,
                    grade_percentile=0.40,
                    source="a2-a1-integration",
                ),
                wm.ScoreFact(
                    data_domain="homeroom",
                    academic_year_id=a2_seed.ay_id,
                    exam_name=ev_h.exam_name,
                    exam_date=date(2026, 3, 1),
                    exam_event_id=ev_h_id,
                    class_ref_id=a2_seed.h6_id,
                    identity_id=a2_seed.yi_h_id,
                    subject="物理",
                    total_type=None,
                    score=None,
                    grade_score=70.0,
                    grade_percentile=0.01,
                    source="a2-a1-integration",
                ),
                wm.ScoreFact(
                    data_domain="homeroom",
                    academic_year_id=a2_seed.ay_id,
                    exam_name=ev_h.exam_name,
                    exam_date=date(2026, 3, 1),
                    exam_event_id=ev_h_id,
                    class_ref_id=a2_seed.h6_id,
                    identity_id=a2_seed.jia_h_id,
                    subject=None,
                    total_type="主三门",
                    score=260.0,
                    xueji_rank=50,
                    grade_rank=60,
                    source="a2-a1-integration",
                ),
                wm.ScoreFact(
                    data_domain="homeroom",
                    academic_year_id=a2_seed.ay_id,
                    exam_name=ev_h.exam_name,
                    exam_date=date(2026, 3, 1),
                    exam_event_id=ev_h_id,
                    class_ref_id=a2_seed.h6_id,
                    identity_id=a2_seed.yi_h_id,
                    subject=None,
                    total_type="主三门",
                    score=None,
                    xueji_rank=1,
                    grade_rank=1,
                    source="a2-a1-integration",
                ),
                # 教学域：甲T 实考，乙T 缺考但残留等级分 70 与前 1%
                wm.ScoreFact(
                    data_domain="teaching",
                    academic_year_id=a2_seed.ay_id,
                    exam_name=ev_t.exam_name,
                    exam_date=date(2026, 3, 2),
                    exam_event_id=ev_t_id,
                    class_ref_id=a2_seed.t6_id,
                    identity_id=a2_seed.jia_t_id,
                    subject="物理",
                    total_type=None,
                    score=84.0,
                    grade_score=61.0,
                    grade_percentile=0.35,
                    source="a2-a1-integration",
                ),
                wm.ScoreFact(
                    data_domain="teaching",
                    academic_year_id=a2_seed.ay_id,
                    exam_name=ev_t.exam_name,
                    exam_date=date(2026, 3, 2),
                    exam_event_id=ev_t_id,
                    class_ref_id=a2_seed.t6_id,
                    identity_id=a2_seed.yi_t_id,
                    subject="物理",
                    total_type=None,
                    score=None,
                    grade_score=70.0,
                    grade_percentile=0.01,
                    xueji_rank=1,
                    source="a2-a1-integration",
                ),
            ]
        )
        db.commit()
    finally:
        db.close()

    # 1) 班主任统计：不计乙缺考残留值
    r_hs = client.get(
        f"{API}/homeroom/analysis/exams/event:{ev_h_id}/stats",
        params={"academic_year_id": a2_seed.ay_id},
    )
    assert r_hs.status_code == 200, r_hs.text
    hs = r_hs.json()
    phy_stat = next(s for s in hs["subjects"] if s["subject"] == "物理")
    assert phy_stat["valid_count"] == 1
    assert phy_stat["grade_score_avg"] == 58.0
    assert phy_stat["grade_score_valid_count"] == 1
    assert phy_stat["percentile_avg"] == 40.0
    assert phy_stat["percentile_valid_count"] == 1
    assert phy_stat["coverage"]["masked_residual_count"] == 1
    m3_stat = next(t for t in hs["totals"] if t["total_type"] == "主三门")
    assert m3_stat["rank_min"] == 50 and m3_stat["rank_max"] == 50 and m3_stat["rank_count"] == 1

    # 2) 教学统计：不计乙T 缺考残留值，rank_denominator 仅计实考 1 人
    r_ts = client.get(
        f"{API}/teaching/analysis/exams/event:{ev_t_id}/stats",
        params={"teaching_class_id": a2_seed.t6_id, "academic_year_id": a2_seed.ay_id},
    )
    assert r_ts.status_code == 200, r_ts.text
    ts_body = r_ts.json()
    assert ts_body["valid_count"] == 1
    assert ts_body["missing_count"] == 1
    assert ts_body["grade_score_avg"] == 61.0
    assert ts_body["grade_score_valid_count"] == 1
    assert ts_body["percentile_avg"] == 35.0
    assert ts_body["percentile_valid_count"] == 1
    assert ts_body["rank_denominator"] == 1
    assert ts_body["coverage"]["masked_residual_count"] == 1

    # 3) 学生报告 & 教学画像：缺考条目的残留 grade_score / grade_label / percentile / rank 全屏蔽为 None
    r_rep = client.get(
        f"{API}/homeroom/students/{a2_seed.yi_h_id}/report",
        params={"academic_year_id": a2_seed.ay_id},
    )
    assert r_rep.status_code == 200
    yi_phy = next(
        e
        for s in r_rep.json()["subjects"]
        if s["subject"] == "物理"
        for e in s["exams"]
        if e["exam_key"] == f"event:{ev_h_id}"
    )
    assert yi_phy["score"] is None and yi_phy["grade_score"] is None
    assert yi_phy["grade_label"] is None and yi_phy["grade_percentile"] is None
    yi_m3 = next(
        e
        for t in r_rep.json()["totals"]
        if t["total_type"] == "主三门"
        for e in t["exams"]
        if e["exam_key"] == f"event:{ev_h_id}"
    )
    assert yi_m3["score"] is None and yi_m3["rank"] is None
    assert yi_m3["rank_column"] is None and yi_m3["rank_rule"] is None

    r_tp = client.get(
        f"{API}/teaching/students/{a2_seed.yi_t_id}",
        params={"teaching_class_id": a2_seed.t6_id, "academic_year_id": a2_seed.ay_id},
    )
    assert r_tp.status_code == 200
    yit_exam = next(
        e for e in r_tp.json()["subjects"][0]["exams"] if e["exam_key"] == f"event:{ev_t_id}"
    )
    assert yit_exam["score"] is None and yit_exam["grade_score"] is None
    assert yit_exam["grade_label"] is None and yit_exam["grade_percentile"] is None
    assert yit_exam["xueji_rank"] is None

    # 4) 变化分解：缺考行残留值不进变化计算
    r_chg = client.get(
        f"{API}/homeroom/diagnosis/changes/student",
        params={
            "person_id": a2_seed.yi_h_id,
            "from_exam": a2_seed.ev_m3_key,
            "to_exam": f"event:{ev_h_id}",
            "academic_year_id": a2_seed.ay_id,
        },
    )
    assert r_chg.status_code == 200, r_chg.text
    chg_body = r_chg.json()
    assert chg_body["main3"]["to"]["score"] is None
    assert chg_body["main3"]["to"]["rank"] is None
    assert chg_body["main3"]["rank_change"] is None
    assert "缺考" in chg_body["main3"]["missing_reason"]


def test_api_teaching_stats_exposes_stable_applicable_population_key(client, a2_seed):
    """复审补充：教学 stats/students 返回每场实际适用班级集合的稳定 population_key 与 applicable_class_ids，
    同一学年同学科下 1 班 → 2 班时两场标识不同，供首页趋势断线。"""
    from app.db import workspace_models as wm
    from app.db.models import SessionLocal

    db = SessionLocal()
    try:
        # 新建一个未标年级的高二同科物理班，仅参加第 2 场考试
        t_extra = wm.TeachingClass(
            academic_year_id=a2_seed.ay_id,
            grade=None,
            subject="物理",
            label="物理拓展班",
        )
        db.add(t_extra)
        db.flush()
        extra_stu = wm.WsStudentIdentity(data_domain="teaching", display_name="秦拓展T")
        db.add(extra_stu)
        db.flush()
        db.add(
            wm.TeachingClassMember(
                teaching_class_id=t_extra.id,
                identity_id=extra_stu.id,
                valid_from=date(2025, 9, 1),
                source="a2-pop-test",
            )
        )
        ev1 = wm.WorkspaceExamEvent(academic_year_id=a2_seed.ay_id, grade=2, exam_name="A2群体考1")
        ev2 = wm.WorkspaceExamEvent(academic_year_id=a2_seed.ay_id, grade=2, exam_name="A2群体考2")
        db.add_all([ev1, ev2])
        db.flush()
        ev1_id, ev2_id, t_extra_id = ev1.id, ev2.id, t_extra.id

        # 考1：仅 t6 参加；考2：t6 与 t_extra 共同参加
        db.add_all(
            [
                wm.ScoreFact(
                    data_domain="teaching",
                    academic_year_id=a2_seed.ay_id,
                    exam_name=ev1.exam_name,
                    exam_date=date(2026, 4, 1),
                    exam_event_id=ev1_id,
                    class_ref_id=a2_seed.t6_id,
                    identity_id=a2_seed.jia_t_id,
                    subject="物理",
                    total_type=None,
                    score=80.0,
                    source="a2-pop-test",
                ),
                wm.ScoreFact(
                    data_domain="teaching",
                    academic_year_id=a2_seed.ay_id,
                    exam_name=ev2.exam_name,
                    exam_date=date(2026, 4, 15),
                    exam_event_id=ev2_id,
                    class_ref_id=a2_seed.t6_id,
                    identity_id=a2_seed.jia_t_id,
                    subject="物理",
                    total_type=None,
                    score=90.0,
                    source="a2-pop-test",
                ),
                wm.ScoreFact(
                    data_domain="teaching",
                    academic_year_id=a2_seed.ay_id,
                    exam_name=ev2.exam_name,
                    exam_date=date(2026, 4, 15),
                    exam_event_id=ev2_id,
                    class_ref_id=t_extra_id,
                    identity_id=extra_stu.id,
                    subject="物理",
                    total_type=None,
                    score=90.0,
                    source="a2-pop-test",
                ),
            ]
        )
        db.commit()
    finally:
        db.close()

    r1 = client.get(
        f"{API}/teaching/analysis/exams/event:{ev1_id}/stats",
        params={"academic_year_id": a2_seed.ay_id},
    )
    r2 = client.get(
        f"{API}/teaching/analysis/exams/event:{ev2_id}/stats",
        params={"academic_year_id": a2_seed.ay_id},
    )
    assert r1.status_code == 200 and r2.status_code == 200
    b1, b2 = r1.json(), r2.json()
    assert b1["applicable_class_ids"] == [a2_seed.t6_id]
    assert b1["population_key"] == f"teaching_classes:{a2_seed.t6_id}"
    expected_both = sorted([a2_seed.t6_id, t_extra_id])
    assert b2["applicable_class_ids"] == expected_both
    assert b2["population_key"] == f"teaching_classes:{','.join(str(x) for x in expected_both)}"
    assert b1["population_key"] != b2["population_key"]

    r2_stu = client.get(
        f"{API}/teaching/analysis/exams/event:{ev2_id}/students",
        params={"academic_year_id": a2_seed.ay_id},
    )
    assert r2_stu.status_code == 200
    assert r2_stu.json()["population_key"] == b2["population_key"]
    assert r2_stu.json()["applicable_class_ids"] == expected_both
