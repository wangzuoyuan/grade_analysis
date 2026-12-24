"""A5（#7）可查证事实引擎测试（原 P1-B2 类型引擎，契约 §3 的 11 类标签
已还原为可并列的事实；历史类型名只作兼容投影与旧筛选口径）。

三层覆盖：
1. ``classify_student`` 纯函数单测——输入直接构造 B1 features 形状的 dict。
   覆盖：位置与变化分开列、一条下降事实、跨缺考不写连续、综合风险不再
   升级为标签、相对弱科多场证据、作业事实并列、去重键与规则版本、
   insufficient_data / not_computable 门、缺失字段纪律。
2. 阈值常量与契约 §4 同名同值；A5 新增的规则版本与窗口常量。
3. 端到端——ORM 直种合成数据走本任务的两个 types 端点，覆盖：名次类
   事实的现算链路、缺考（缺名次场不残留上次值）、缺科（偏科连续断链）、
   百分位方向与单位（百分数形态归一 + diff 正值=更弱）、同分同判、
   跨学年隔离、范围隔离（教学域不读全科/总分）、稀疏历史（<2 场 →
   insufficient_data，只显示本场位置）。

样本全部为合成姓名（秦一～秦十、复用 v1_seed 的秦甲/秦甲·T），
不使用任何真实学生数据。
"""

import json
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from .conftest import SUBJECT

API = "/api/v1"

# 本模块自建的考试（日期均在 v1_seed 的 2025期中(2025-11-06) 之后，
# 保证「最近一场」落在自建考试上）
EXAM_M1 = "2026年3月月考"
EXAM_M2 = "2026年4月月考"
EXAM_M3 = "2026年5月月考"
EXAM_M4 = "2026年6月月考"
EXAM_DATES = {
    EXAM_M1: "2026-03-10", EXAM_M2: "2026-04-10",
    EXAM_M3: "2026-05-10", EXAM_M4: "2026-06-10",
}
TOTAL_MAIN3 = "主三门"


# ────────────────────────── 1. classify_student 纯函数 ──────────────────────────

STREAK_MIN, DIRECTION_MIN = 50, 80


def _comparisons(ranks, gaps=()):
    """按名次序列构造 B1 新形状的 adjacent_changes（方向按 STREAK_MIN 判）。"""
    rows = []
    for index, (before, after) in enumerate(zip(ranks or (), (ranks or [])[1:])):
        progress = before - after  # 正 = 进步
        direction = (
            "进步" if progress >= STREAK_MIN
            else "退步" if progress <= -STREAK_MIN
            else None
        )
        rows.append(
            {
                "from": f"考{index + 1}", "to": f"考{index + 2}",
                "from_exam_key": f"e{index + 1}", "to_exam_key": f"e{index + 2}",
                "from_rank": before, "to_rank": after, "rank_change": after - before,
                "direction": direction, "consecutive": index not in gaps,
                "gap_exams": [f"gap{index}"] if index in gaps else [],
            }
        )
    return rows


def _trend(ranks, gaps=()):
    """由名次序列装配 B1 trend 指标（连击、连续考试连击、方向均按共享口径）；
    ``ranks`` 为 None 表示只有一场（无相邻比较）。"""
    rows = _comparisons(ranks, gaps)
    if not rows:
        return {
            "status": "ok", "last_change": None, "direction_recent": "数据不足",
            "streak": {"kind": None, "count": 0}, "consecutive_streak": {"kind": None, "count": 0},
            "adjacent_changes": [], "long_term": "数据不足", "valid_exam_count": len(ranks or ()),
            "valid_points": len(ranks or ()), "comparison_count": 0, "gap_comparisons": 0,
            "direction_spans_gap": False, "window_n": 5,
            "direction_threshold": DIRECTION_MIN, "streak_threshold": STREAK_MIN,
        }
    kind = rows[-1]["direction"] if rows else None
    adjacent = consecutive = 0
    for row in reversed(rows):
        if row["direction"] != kind:
            break
        adjacent += 1
    for row in reversed(rows):
        if row["direction"] != kind or not row["consecutive"]:
            break
        consecutive += 1
    changes = [row["from_rank"] - row["to_rank"] for row in rows]
    net = sum(changes[-3:])
    direction_recent = (
        "进步" if net >= DIRECTION_MIN else "退步" if net <= -DIRECTION_MIN else "持平"
    ) if changes else "数据不足"
    latest = rows[-1] if rows else None
    return {
        "status": "ok",
        "last_change": (
            {key: latest[key] for key in ("from", "to", "from_exam_key", "to_exam_key", "rank_change")}
            if latest else None
        ),
        "direction_recent": direction_recent,
        "streak": {"kind": kind, "count": adjacent},
        "consecutive_streak": {"kind": kind if consecutive else None, "count": consecutive},
        "adjacent_changes": rows,
        "long_term": "平稳",
        "valid_exam_count": len(ranks),
        "valid_points": len(ranks),
        "comparison_count": len(rows),
        "gap_comparisons": len(gaps),
        "direction_spans_gap": bool(gaps),
        "window_n": 5,
        "direction_threshold": DIRECTION_MIN,
        "streak_threshold": STREAK_MIN,
    }


def _features(ranks=None, gaps=(), **overrides):
    """构造 B1 形状的单生 features dict。``ranks`` 给出主三门名次序列
    （自动装配趋势）；其余用 ``a__b`` 路径覆盖。"""
    base = {
        "person_id": 9,
        "calc_version": "p1-v1",
        "indicators": {
            "current_level": {
                "exam_name": "期末",
                "exam_key": "期末",
                "as_of": "2026-05-01",
                "main3": {"rank": 200, "percentile": 0.30, "basis": "school", "missing_reason": None},
                "subjects": [],
                "bands": {"high_score": False, "critical": False, "weak": False},
                "band_thresholds": {"high_score_max": 80, "critical_min": 400, "critical_max": 500, "weak_min": 501},
            },
            "trend": _trend(ranks, gaps) if ranks else _trend(None),
            "stability": {
                "window_n": 5, "statistic": "range",
                "value": 0.02, "label": "数据不足", "min_points": 3, "valid_points": 1,
                "reversal_count": 0, "points": [],
            },
            "imbalance": {"subjects": [], "severe": [], "basis": "grade_percentile"},
            "homework_behavior": {
                "missing_7d": 0, "missing_30d": 0,
                "current_streak_days": 0, "trend": "持平",
                "forgot_30d": 0, "negative_notes_30d": 0,
                "missing_by_subject": {},
            },
            "teacher_attention": {
                "last_contact": {"kind": None, "days_ago": None},
                "open_follow_ups": 0, "done_follow_ups_30d": 0,
            },
        },
        "data_quality": {"valid_exam_count": len(ranks) if ranks else 3, "notes": []},
    }
    for path, value in overrides.items():
        target = base
        keys = path.split("__")
        for key in keys[:-1]:
            target = target[key]
        target[keys[-1]] = value
    return base


NO_BANDS = {"high_score": False, "critical": False, "weak": False}
HIGH = {"high_score": True, "critical": False, "weak": False}
CRITICAL = {"high_score": False, "critical": True, "weak": False}
WEAK = {"high_score": False, "critical": False, "weak": True}


def _stable(label="稳定"):
    return {"value": 0.02, "label": label, "valid_points": 4, "reversal_count": 0, "points": []}


def _volatile(label):
    return {"value": 0.28, "label": label, "valid_points": 4, "reversal_count": 1, "points": []}


def _codes(result):
    return [fact["code"] for fact in result["facts"]]


def _classify(features):
    from app.diagnosis.types import classify_student

    return classify_student(features)


def test_thresholds_match_contract_section4():
    """阈值常量与契约 §4 同名同值；A5 规则版本与窗口常量随事实输出。"""
    from app.diagnosis import types

    assert types.STABILITY_WINDOW_N == 5
    assert types.STABILITY_MIN_POINTS == 3
    assert types.STABILITY_RANGE_LABELS == ((0.10, "稳定"), (0.25, "中等波动"))
    assert types.TREND_DIRECTION_MIN_CHANGE == 80
    assert types.HOMEWORK_RISK_30D == 3
    assert types.HOMEWORK_RISK_STREAK_DAYS == 2
    assert types.IMBALANCE_MIN_CONSECUTIVE == 2
    assert types.CALC_VERSION == "p1-v1"
    assert types.RULES_VERSION == "facts-v1"
    assert types.th.EVIDENCE_WINDOW_N == 5
    assert set(types.LEGACY_TYPE_ORDER) == {
        "稳定优秀型", "高位波动型", "持续进步型", "短期下滑型", "持续下滑型",
        "稳定临界型", "临界上升型", "临界下滑型", "明显偏科型", "作业风险型", "综合风险型",
    }


def test_position_and_change_are_separate_facts_not_a_forced_main_type():
    """高分段 + 持续进步 + 稳定：三条事实并列（位置、变化、跨度），没有
    「首个命中为主类型」的强制唯一归类；兼容投影沿用历史展示序。"""
    result = _classify(_features(
        [300, 240, 180, 120],
        **{
            "indicators__current_level__bands": HIGH,
            "indicators__current_level__main3": {"rank": 60, "percentile": 0.06},
            "indicators__stability": _stable(),
        },
    ))
    assert _codes(result) == ["position_high", "sustained_progress", "stable"]
    assert result["classification_status"] == "classified"
    assert result["legacy_types"] == ["持续进步型", "稳定优秀型"]
    assert result["main_type"] == "持续进步型"
    assert result["secondary_tags"] == ["稳定优秀型"]
    position = result["facts"][0]
    assert position["kind"] == "position" and position["direction"] is None
    assert "第 60 名" in position["detail"] and "前 80 名" in position["detail"]
    change = result["facts"][1]
    assert change["kind"] == "change" and change["direction"] == "进步"
    assert "连续 3 场" in change["detail"] and "300→240→180→120" in change["detail"]


def test_critical_sustained_decline_is_one_decline_fact():
    """临界 + 持续下滑：只有一条下降事实；临界是位置事实单列；不再产出
    「临界下滑型」与「综合风险型」标签（旧实现给出 3 个标签）。"""
    result = _classify(_features(
        [100, 150, 420, 470],
        **{
            "indicators__current_level__bands": CRITICAL,
            "indicators__current_level__main3": {"rank": 470, "percentile": 0.60},
        },
    ))
    assert _codes(result) == ["position_critical", "sustained_decline"]
    assert [f for f in result["facts"] if f["kind"] == "change"] == [result["facts"][1]]
    assert result["facts"][1]["direction"] == "退步"
    assert result["main_type"] == "持续下滑型"
    assert result["secondary_tags"] == []
    # 历史筛选口径仍可按「临界下滑型」找到该生，但它不再成为显示标签
    assert result["legacy_types"] == ["持续下滑型", "临界下滑型"]
    assert "综合风险型" not in result["legacy_types"]


def test_short_term_decline_variants():
    """短期下降：单次显著下降、跨缺考的相邻有效连击、仅净变化达阈值——
    都只有一条下降事实，且不写「连续 N 场」。"""
    single = _classify(_features([300, 360]))
    assert _codes(single) == ["short_term_decline"]
    assert "下降 60 名（300→360）" in single["facts"][0]["detail"]

    across_gap = _classify(_features([300, 200, 140], gaps=(0,)))
    assert _codes(across_gap) == ["progress"]
    detail = across_gap["facts"][0]["detail"]
    assert "相邻 2 次有效比较" in detail and "不构成连续场次" in detail
    assert "连续 2 场" not in detail

    net_only = _classify(_features([200, 260, 300, 330]))
    assert _codes(net_only) == ["short_term_decline"]
    assert "净下降 130 名" in net_only["facts"][0]["detail"]


def test_recovery_is_a_turn_from_decline_to_progress():
    """100→300→180：最近一次由降转升 = 恢复事实（方向单列）。"""
    result = _classify(_features([100, 300, 180]))
    assert _codes(result) == ["recovery"]
    assert result["facts"][0]["direction"] == "进步"
    assert "由降转升" in result["facts"][0]["detail"]
    assert "下降 200 名" in result["facts"][0]["detail"] and "进步 120 名" in result["facts"][0]["detail"]


def test_composite_risk_is_no_longer_a_label():
    """薄弱段 + 作业事实：两条事实并列；不再自动升级「综合风险型」。"""
    result = _classify(_features(
        None,
        **{
            "indicators__current_level__bands": WEAK,
            "indicators__homework_behavior__missing_30d": 3,
            "indicators__homework_behavior__current_streak_days": 2,
        },
    ))
    assert _codes(result) == ["position_weak", "homework_missing_30d", "homework_streak"]
    assert result["main_type"] == "作业风险型"
    assert "综合风险型" not in [result["main_type"], *result["secondary_tags"]]
    # 历史筛选口径：两个风险面 → 旧「综合风险型」队列仍能选到该生
    assert result["legacy_types"] == ["综合风险型", "作业风险型"]


def test_stable_and_volatile_facts():
    """稳定 = 跨度事实；波动 = 有方向反转证据；高位/临界只是位置。"""
    high_stable = _classify(_features(
        [50, 48, 52, 50],
        **{"indicators__current_level__bands": HIGH, "indicators__stability": _stable()},
    ))
    assert _codes(high_stable) == ["position_high", "stable"]
    assert high_stable["legacy_types"] == ["稳定优秀型"]

    high_declining_stable = _classify(_features(
        [50, 48, 120],
        **{"indicators__current_level__bands": HIGH, "indicators__stability": _stable()},
    ))
    assert "稳定优秀型" not in high_declining_stable["legacy_types"]

    high_volatile = _classify(_features(
        [30, 30, 30],
        **{"indicators__current_level__bands": HIGH, "indicators__stability": _volatile("高波动")},
    ))
    assert _codes(high_volatile) == ["position_high", "volatile"]
    assert high_volatile["legacy_types"] == ["高位波动型"]

    # 临界 + 中等波动 + 无变化事实：不凑任何历史类型（classified、主类型 null）
    critical_moderate = _classify(_features(
        None,
        **{"indicators__current_level__bands": CRITICAL, "indicators__stability": _volatile("中等波动")},
    ))
    assert _codes(critical_moderate) == ["position_critical", "volatile"]
    assert critical_moderate["legacy_types"] == []
    assert critical_moderate["classification_status"] == "classified"
    assert critical_moderate["main_type"] is None


def test_critical_position_combines_with_direction_for_legacy_filter():
    """历史类型兼容口径：临界 + 进步 = 临界上升型；临界 + 稳定 = 稳定临界型。"""
    # 单次 +60 名 ≥ 50（默认连击阈值）才构成「进步」方向
    rising = _classify(_features([480, 420], **{"indicators__current_level__bands": CRITICAL}))
    assert _codes(rising) == ["position_critical", "progress"]
    assert rising["legacy_types"] == ["临界上升型"]
    assert rising["main_type"] == "临界上升型"  # 进步事实没有自己的类型名，保留组合名作兼容投影

    stable_critical = _classify(_features(
        None, **{"indicators__current_level__bands": CRITICAL, "indicators__stability": _stable()}
    ))
    assert stable_critical["legacy_types"] == ["稳定临界型"]


def test_relative_weakness_needs_multi_exam_comparability():
    """相对弱科：只采用同科连续 ≥2 场的 severe；单场（连续 1 场）不判。"""
    def imbalance(consecutive):
        return {
            "subjects": [{"subject": "英语", "diff_pct_point": 25.0, "consecutive_exams": consecutive}],
            "severe": ["英语"], "basis": "grade_percentile",
        }

    single = _classify(_features(None, **{"indicators__imbalance": imbalance(1)}))
    assert "relative_weakness" not in _codes(single)

    repeated = _classify(_features(None, **{"indicators__imbalance": imbalance(2)}))
    assert _codes(repeated) == ["relative_weakness"]
    fact = repeated["facts"][0]
    assert "英语" in fact["detail"] and "25" in fact["detail"] and "连续 2 场" in fact["detail"]
    assert fact["thresholds"] == {"diff_pct_point": 20.0, "min_consecutive": 2}
    assert repeated["legacy_types"] == ["明显偏科型"]

    # B1 未带 consecutive_exams 信息时信任 severe 本身（不因输出形状差异误杀）
    trust = _classify(_features(None, **{
        "indicators__imbalance": {"subjects": [], "severe": ["英语"], "basis": "grade_percentile"},
    }))
    assert "relative_weakness" in _codes(trust)


def test_homework_facts_thresholds_and_parallel():
    """作业事实：missing_30d≥3 或 current_streak_days≥2；与成绩事实并列；
    字段缺失（None）不判，不按 0 编造。"""
    hit = _classify(_features(
        [300, 240, 180],
        **{"indicators__homework_behavior__missing_30d": 5, "indicators__homework_behavior__current_streak_days": 3},
    ))
    assert _codes(hit) == ["sustained_progress", "homework_missing_30d", "homework_streak"]
    assert hit["facts"][1]["detail"] == "近 30 天缺交 5 次"
    assert hit["facts"][2]["detail"] == "当前连续缺交 3 天"
    assert hit["facts"][1]["thresholds"]["missing_30d"] == 3
    assert hit["main_type"] == "持续进步型"
    assert hit["secondary_tags"] == ["作业风险型"]

    below = _classify(_features(
        None, **{"indicators__homework_behavior__missing_30d": 2, "indicators__homework_behavior__current_streak_days": 1},
    ))
    assert _codes(below) == []

    missing = _classify(_features(
        None, **{"indicators__homework_behavior__missing_30d": None, "indicators__homework_behavior__current_streak_days": None},
    ))
    assert _codes(missing) == []


def test_dedupe_key_rules_version_and_thresholds():
    """去重：同一（学生、事件、指标、窗口、来源）只留一条，key 稳定；
    规则版本与阈值随输出。"""
    features = _features(
        [100, 150, 420],
        **{
            "indicators__current_level__bands": CRITICAL,
            "indicators__homework_behavior__missing_30d": 3,
        },
    )
    result = _classify(features)
    keys = [fact["key"] for fact in result["facts"]]
    assert len(keys) == len(set(keys))
    assert all(fact["rules_version"] == "facts-v1" for fact in result["facts"])
    assert result["rules_version"] == "facts-v1"
    assert result["thresholds"]["trend_streak_rank_change"] == 50
    assert result["thresholds"]["band"]["critical_min"] == 400
    assert result["evidence_counts"]["trend_comparison_count"] == 2
    # 同输入同 key（回看与反馈可引用）
    assert [_f["key"] for _f in _classify(features)["facts"]] == keys
    # 同一事件换学生 → key 不同（去重键含学生）
    features["person_id"] = 10
    assert [fact["key"] for fact in _classify(features)["facts"]] != keys


def test_insufficient_data_gate_shows_position_only():
    """valid_exam_count<2 → insufficient_data：不判变化/跨度/相对弱科；
    有本场名次时只显示本场位置；作业事实以次标签如实呈现。"""
    single = _classify(_features(
        None,
        **{
            "data_quality__valid_exam_count": 1,
            "indicators__trend__valid_exam_count": 1,
            "indicators__current_level__bands": HIGH,
            "indicators__stability": _stable(),
            "indicators__imbalance": {
                "subjects": [{"subject": "英语", "diff_pct_point": 25.0, "consecutive_exams": 1}],
                "severe": ["英语"], "basis": "grade_percentile",
            },
        },
    ))
    assert single["classification_status"] == "insufficient_data"
    assert _codes(single) == ["position_high"]
    assert single["main_type"] is None
    assert single["secondary_tags"] == []
    assert single["legacy_types"] == []  # 单场高分段不判稳定优秀型
    assert single["evidence"][-1]["type"] == "数据不足"
    assert "有效考试" in single["evidence"][-1]["basis"]

    with_homework = _classify(_features(
        None,
        **{
            "data_quality__valid_exam_count": 0,
            "indicators__homework_behavior__missing_30d": 4,
            "indicators__homework_behavior__current_streak_days": 2,
        },
    ))
    assert with_homework["classification_status"] == "insufficient_data"
    assert with_homework["main_type"] is None
    assert with_homework["secondary_tags"] == ["作业风险型"]
    assert with_homework["evidence"][0]["type"] == "作业风险型"

    # valid_exam_count 字段整体缺失 → 无法验证充分性 → insufficient_data
    features = _features(None)
    del features["data_quality"]["valid_exam_count"]
    result = _classify(features)
    assert result["classification_status"] == "insufficient_data"

    # 完全空 dict 也不抛异常，按数据不足处理
    result = _classify({})
    assert result["classification_status"] == "insufficient_data"
    assert result["main_type"] is None
    assert result["facts"] == []


def test_no_fact_hits_returns_classified_null_main():
    """中位稳定学生：无任何事实 → classified、主类型 null（不强行归类）。"""
    result = _classify(_features(None))
    assert result["classification_status"] == "classified"
    assert result["main_type"] is None
    assert result["secondary_tags"] == []
    assert result["evidence"] == []
    assert result["facts"] == []


def test_evidence_cites_concrete_field_values():
    """契约 §3「规则可解释」：每条 evidence 引用具体 B1 字段值。"""
    result = _classify(_features(
        [300, 240, 180],
        **{"indicators__homework_behavior__missing_30d": 5, "indicators__homework_behavior__current_streak_days": 3},
    ))
    assert result["person_id"] == 9
    assert result["calc_version"] == "p1-v1"
    main_ev = result["evidence"][0]
    assert main_ev["type"] == "持续进步型"
    assert "连续 2 场" in main_ev["basis"] and "进步" in main_ev["basis"]
    # 变化事实的证据里保留逐次比较的具体变化（本次−上次，负 = 进步）
    assert result["facts"][0]["evidence"]["comparisons"][-1]["rank_change"] == -60
    hw_ev = result["evidence"][1]
    assert hw_ev["type"] == "作业风险型"
    assert "缺交 5 次" in hw_ev["basis"]
    assert "连续缺交 3 天" in hw_ev["basis"]
    for item in result["evidence"]:
        assert item["type"] and item["basis"]


def test_no_target_means_no_achievement_judgment():
    """未设个人目标：事实里不出现任何「达标」判定。"""
    import json as _json

    result = _classify(_features([300, 240, 180]))
    assert "达标" not in _json.dumps(result, ensure_ascii=False)


# ────────────────────────── 3. 端到端（合成数据 + types 端点） ──────────────────────────


def _seed_homework(db, ay_id, *, domain, class_ref_id, subject, day, person_id):
    """直种一个作业批次 + 该生缺交例外行（expected_members 仅含该生）。"""
    from app.db.workspace_models import HomeworkAssignment, HomeworkSubmission

    assignment = HomeworkAssignment(
        data_domain=domain,
        class_ref_id=class_ref_id,
        academic_year_id=ay_id,
        subject=subject,
        homework_type="练习册",
        assigned_date=day,
        batch_token=f"b2-{domain}-{class_ref_id}-{subject}-{day.isoformat()}-{person_id}",
        expected_members_json=json.dumps([person_id]),
        status="active",
    )
    db.add(assignment)
    db.flush()
    db.add(
        HomeworkSubmission(
            assignment_id=assignment.id,
            person_id=person_id,
            submission_status="missing",
        )
    )


@pytest.fixture(scope="module")
def b2_seed(v1_seed):
    """在 v1_seed 之上补种 B2 类型场景（ORM 直种，全部合成姓名）。

    场景学生（homeroom 域 H6，主三门总分行带 grade_rank/grade_percentile；
    默认段位阈值：高分 1-80、临界 400-500、薄弱 501+）：
    - 秦一/秦七：名次 300→260→230→200（同分同判对）→ 持续进步型
    - 秦二：100→150→420 → 持续下滑型 + 临界下滑 + 综合风险次标签
    - 秦三：英语持续偏科（0.55 vs 0.30，3 场）→ 明显偏科型
    - 秦四：仅 1 场考试 + 近 3 天数学连缺 → insufficient_data + 作业风险次标签
    - 秦五：稳定优秀（名次 40、百分位用百分数形态 2.0/3.0/2.0 检验归一）
    - 秦六：高位波动（名次 30，百分位极差 0.28）
    - 秦八：稳定临界（450×3 持平）；秦九：临界上升（480→440）
    - 秦十：第 2 场总分缺考（score/rank/percentile 全 NULL）→ 短期下滑型
    - 跨学年：秦五在 2024-2025 学年的劣质百分位事实不得影响本学年判定
    - 跨域：秦甲（H 域 3 场临界稳定）↔ 秦甲·T（T 域物理 + T6 连缺）
    """
    from app.db import workspace_models as wm
    from app.db.models import DiagnosisThresholdConfig, SessionLocal

    s = v1_seed
    db = SessionLocal()
    # 既有合成样本按旧 20 名口径设计，保留为手动配置的回归验证。
    db.add(DiagnosisThresholdConfig(id=1, direction_rank_change=20, streak_rank_change=20))
    db.flush()

    ay2 = wm.AcademicYear(
        name="2024-2025", start_date=date(2024, 9, 1), end_date=date(2025, 7, 15)
    )
    db.add(ay2)
    db.flush()

    def enroll(ident, seat):
        db.add(
            wm.Enrollment(
                admin_class_id=s.h6_id,
                identity_id=ident.id,
                status="active",
                valid_from=date(2025, 9, 1),
                seat_no=seat,
            )
        )

    students = {}
    for idx, name in enumerate(
        ["秦一", "秦二", "秦三", "秦四", "秦五", "秦六", "秦七", "秦八", "秦九", "秦十"],
        start=1,
    ):
        ident = wm.WsStudentIdentity(data_domain="homeroom", display_name=name)
        db.add(ident)
        students[name] = ident
    db.flush()
    for idx, ident in enumerate(students.values(), start=1):
        enroll(ident, 10 + idx)

    def total_row(ident, exam, rank, percentile, score=500.0):
        """主三门总分行；缺考传 score=None 且 rank/percentile 均 None。"""
        db.add(
            wm.ScoreFact(
                data_domain="homeroom",
                academic_year_id=s.ay_id,
                exam_name=exam,
                exam_date=date.fromisoformat(EXAM_DATES[exam]),
                class_ref_id=s.h6_id,
                identity_id=ident.id,
                subject=None,
                total_type=TOTAL_MAIN3,
                score=score,
                xueji_rank=rank,
                grade_rank=rank,
                grade_percentile=percentile,
            )
        )

    def subject_row(ident, exam, subject, percentile, score=80.0):
        db.add(
            wm.ScoreFact(
                data_domain="homeroom",
                academic_year_id=s.ay_id,
                exam_name=exam,
                exam_date=date.fromisoformat(EXAM_DATES[exam]),
                class_ref_id=s.h6_id,
                identity_id=ident.id,
                subject=subject,
                total_type=None,
                score=score,
                grade_percentile=percentile,
            )
        )

    # 秦一/秦七：连续进步（每次变化 ≥20 名）；百分位稳定（极差 0.04）
    for name in ("秦一", "秦七"):
        for exam, rank, pct in (
            (EXAM_M1, 300, 0.50), (EXAM_M2, 260, 0.52),
            (EXAM_M3, 230, 0.48), (EXAM_M4, 200, 0.51),
        ):
            total_row(students[name], exam, rank, pct)

    # 跨学年隔离样本：秦五在旧学年的劣质百分位（若泄漏进本学年稳定性
    # 窗口，极差 0.88 → 高波动 → 主类型会变成高位波动型而非稳定优秀型）
    db.add(
        wm.ScoreFact(
            data_domain="homeroom",
            academic_year_id=ay2.id,
            exam_name="2024期末",
            exam_date=date(2025, 1, 10),
            class_ref_id=s.h6_id,  # 故意复用当期班 id：单独检验学年过滤
            identity_id=students["秦五"].id,
            subject=None,
            total_type=TOTAL_MAIN3,
            score=300.0,
            xueji_rank=50,
            grade_rank=50,
            grade_percentile=0.90,
        )
    )

    # 秦二：连续退步进临界段（420 落在默认临界段 400-500）
    for exam, rank, pct in ((EXAM_M1, 100, 0.10), (EXAM_M2, 150, 0.20), (EXAM_M3, 420, 0.60)):
        total_row(students["秦二"], exam, rank, pct)

    # 秦三：英语持续偏科（该科百分位 0.55 弱于主三门 0.30，连续 3 场）
    for exam in (EXAM_M1, EXAM_M2, EXAM_M3):
        total_row(students["秦三"], exam, 200, 0.30)
        subject_row(students["秦三"], exam, "英语", 0.55)

    # 秦四：仅 1 场考试（稀疏历史）+ 近 3 天数学连续缺交
    total_row(students["秦四"], EXAM_M4, 300, 0.50)
    today = date.today()
    for offset in (3, 2, 1):
        _seed_homework(
            db, s.ay_id, domain="homeroom", class_ref_id=s.h6_id, subject="数学",
            day=today - timedelta(days=offset),
            person_id=students["秦四"].id,
        )

    # 秦五：稳定优秀（名次 40 ≤ 高分段 80；百分位以百分数形态存储 2.0/3.0/2.0，
    # 归一后 0.02/0.03/0.02 → 极差 0.01 → 稳定；若单位处理错误则判高波动）
    for exam, rank, pct in ((EXAM_M1, 50, 2.0), (EXAM_M2, 45, 3.0), (EXAM_M3, 40, 2.0)):
        total_row(students["秦五"], exam, rank, pct)
        subject_row(students["秦五"], exam, "英语", 3.0)

    # 秦六：高位波动（名次 30 高分段；百分位极差 0.28 > 0.25 → 高波动）
    for exam, rank, pct in ((EXAM_M1, 30, 0.02), (EXAM_M2, 30, 0.30), (EXAM_M3, 30, 0.05)):
        total_row(students["秦六"], exam, rank, pct)

    # 秦八：临界稳定持平（450 ∈ 临界段 400-500）
    for exam, rank, pct in ((EXAM_M1, 450, 0.60), (EXAM_M2, 450, 0.61), (EXAM_M3, 450, 0.60)):
        total_row(students["秦八"], exam, rank, pct)

    # 秦九：临界上升（480→440 变化 40 ≥ 20；仅 2 场 → 稳定性数据不足）
    total_row(students["秦九"], EXAM_M2, 480, 0.70)
    total_row(students["秦九"], EXAM_M3, 440, 0.65)

    # 秦十：缺考样本——第 2 场总分缺考（score=NULL、名次/百分位 NULL，
    # 不转 0、不残留上次值）；名次 100→(缺考)→300 → 短期下滑
    total_row(students["秦十"], EXAM_M1, 100, 0.10)
    total_row(students["秦十"], EXAM_M2, None, None, score=None)
    total_row(students["秦十"], EXAM_M3, 300, 0.50)

    # 范围隔离样本：秦甲（v1_seed homeroom 身份）3 场临界稳定总分行——
    # 教学域端点（秦甲·T）绝不能据此判出临界类型
    for exam, rank, pct in ((EXAM_M1, 450, 0.60), (EXAM_M2, 450, 0.61), (EXAM_M3, 450, 0.60)):
        db.add(
            wm.ScoreFact(
                data_domain="homeroom",
                academic_year_id=s.ay_id,
                exam_name=exam,
                exam_date=date.fromisoformat(EXAM_DATES[exam]),
                class_ref_id=s.h6_id,
                identity_id=s.jia_h_id,
                subject=None,
                total_type=TOTAL_MAIN3,
                score=430.0,
                xueji_rank=rank,
                grade_rank=rank,
                grade_percentile=pct,
            )
        )

    # 教学域：秦甲·T 物理事实（2 场，凑足有效考试数）+ T6 近 3 天缺交
    for exam in (EXAM_M2, EXAM_M3):
        db.add(
            wm.ScoreFact(
                data_domain="teaching",
                academic_year_id=s.ay_id,
                exam_name=exam,
                exam_date=date.fromisoformat(EXAM_DATES[exam]),
                class_ref_id=s.t6_id,
                identity_id=s.jia_t_id,
                subject=SUBJECT,
                total_type=None,
                score=88.0,
            )
        )
    for offset in (3, 2, 1):
        _seed_homework(
            db, s.ay_id, domain="teaching", class_ref_id=s.t6_id, subject=SUBJECT,
            day=today - timedelta(days=offset),
            person_id=s.jia_t_id,
        )

    db.commit()
    yield SimpleNamespace(ay2_id=ay2.id, ids={name: ident.id for name, ident in students.items()})
    db.close()


def _types(client, mode, person_id, **params):
    resp = client.get(
        f"{API}/{mode}/diagnosis/types", params={"person_id": person_id, **params}
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["calc_version"] == "p1-v1"
    assert body["person_id"] == person_id
    return body


def _homeroom(client, ids, name):
    return _types(client, "homeroom", ids[name])


@pytest.mark.usefixtures("b2_seed")
class TestHomeroomTypesEndpoint:
    def test_progress_type_and_same_score_determinism(self, client, v1_seed, b2_seed):
        """连续进步 → 持续进步事实；同分同判：秦七与秦一同分同判。"""
        body = _homeroom(client, b2_seed.ids, "秦一")
        assert body["classification_status"] == "classified"
        # 持续进步事实 + 跨度事实（百分位 0.50/0.52/0.48/0.51 跨度 0.04 ≤ 0.10）并列
        assert [f["code"] for f in body["facts"]] == ["sustained_progress", "stable"]
        assert body["main_type"] == "持续进步型"
        main_ev = body["evidence"][0]
        assert "连续 3 场相邻考试" in main_ev["basis"]  # 300→260→230→200 三次 ≥20 名进步
        assert "300→260→230→200" in main_ev["basis"]
        change = body["facts"][0]
        assert change["evidence"]["consecutive_streak"] == 3
        assert change["evidence"]["comparisons"][-1]["rank_change"] == -30  # 230→200：负 = 相对位置上升
        assert _homeroom(client, b2_seed.ids, "秦七")["main_type"] == "持续进步型"

    def test_continuous_decline_with_critical(self, client, v1_seed, b2_seed):
        """临界 + 持续下滑：一条下降事实 + 临界位置事实，不再有综合风险标签。"""
        body = _homeroom(client, b2_seed.ids, "秦二")
        assert [f["code"] for f in body["facts"]] == ["position_critical", "sustained_decline"]
        assert body["main_type"] == "持续下滑型"
        assert body["secondary_tags"] == []
        assert "临界下滑型" in body["legacy_types"]  # 旧筛选仍可按历史类型选到

    def test_imbalance_fact(self, client, v1_seed, b2_seed):
        """英语连续 3 场偏科（0.55 vs 0.30，差 25 个百分点）→ 相对偏弱事实。"""
        body = _homeroom(client, b2_seed.ids, "秦三")
        # 跨度事实（百分位三场持平）与相对偏弱事实并列
        assert [f["code"] for f in body["facts"]] == ["stable", "relative_weakness"]
        assert body["main_type"] == "明显偏科型"
        assert "英语" in body["evidence"][0]["basis"]
        assert "连续 3 场" in body["evidence"][0]["basis"]
        weakness = next(f for f in body["facts"] if f["code"] == "relative_weakness")
        assert weakness["evidence"]["diff_pct_point"] == 25.0

    def test_insufficient_with_homework_risk_secondary(self, client, v1_seed, b2_seed):
        """稀疏历史（1 场）+ 连续缺交 → insufficient_data + 作业风险次标签。"""
        body = _homeroom(client, b2_seed.ids, "秦四")
        assert body["classification_status"] == "insufficient_data"
        assert body["main_type"] is None
        assert body["secondary_tags"] == ["作业风险型"]
        assert body["evidence"][0]["type"] == "作业风险型"
        assert "缺交 3 次" in body["evidence"][0]["basis"]
        assert body["evidence"][-1]["type"] == "数据不足"
        assert "有效考试" in body["evidence"][-1]["basis"]

    def test_high_band_and_critical_types(self, client, v1_seed, b2_seed):
        """兼容投影（历史类型名）：高分稳定 / 高位波动 / 临界稳定 / 临界上升。"""
        wu = _homeroom(client, b2_seed.ids, "秦五")
        assert [f["code"] for f in wu["facts"]] == ["position_high", "stable"]
        assert wu["main_type"] == "稳定优秀型"
        liu = _homeroom(client, b2_seed.ids, "秦六")
        assert [f["code"] for f in liu["facts"]] == ["position_high", "volatile"]
        assert liu["facts"][1]["evidence"]["label"] == "高波动"
        assert liu["main_type"] == "高位波动型"
        assert _homeroom(client, b2_seed.ids, "秦八")["main_type"] == "稳定临界型"
        jiu = _homeroom(client, b2_seed.ids, "秦九")
        assert [f["code"] for f in jiu["facts"]] == ["position_critical", "progress"]
        assert jiu["main_type"] == "临界上升型"

    def test_absent_exam_does_not_leave_stale_values(self, client, v1_seed, b2_seed):
        """缺考（总分 NULL）：不转 0、不残留名次/百分位——相邻有效比较
        100→300 判短期下降，事实句注明中间隔着该生无有效名次的考试；稳定性
        只剩 2 个有效点，绝不把缺考场凑成第 3 点。"""
        body = _homeroom(client, b2_seed.ids, "秦十")
        assert body["main_type"] == "短期下滑型"
        detail = body["facts"][0]["detail"]
        assert "下降 200 名（100→300）" in detail
        assert "隔着该生无有效名次的考试（缺考、未导入或名次不可得）" in detail

    def test_cross_year_facts_do_not_leak(self, client, v1_seed, b2_seed):
        """跨学年隔离：秦五旧学年（2024-2025）的劣质百分位若泄漏进本学年
        稳定性窗口（极差 0.88→高波动），主类型会错判为高位波动型。"""
        body = _homeroom(client, b2_seed.ids, "秦五")
        assert body["main_type"] == "稳定优秀型"
        assert all("波动" not in ev["type"] for ev in body["evidence"])

    def test_person_out_of_scope_404(self, client, v1_seed, b2_seed):
        """越界 person（不存在 / 教学域身份访问班主任端点）→ 404。"""
        resp = client.get(f"{API}/homeroom/diagnosis/types", params={"person_id": 999999})
        assert resp.status_code == 404
        resp = client.get(
            f"{API}/homeroom/diagnosis/types",
            params={"person_id": v1_seed.jia_t_id},  # 教学域身份不在本班名册
        )
        assert resp.status_code == 404


@pytest.mark.usefixtures("b2_seed")
class TestTeachingScopeIsolation:
    def test_teaching_domain_does_not_read_homeroom_totals(self, client, v1_seed, b2_seed):
        """教学域不读全科/总分：秦甲·T 的类型只能由教学域自身数据（物理
        事实 + T6 作业）判出作业风险，绝不能借秦甲在班主任域的临界段
        总分行判出临界类型（对照组：班主任域秦甲=稳定临界型）。"""
        homeroom_body = _types(client, "homeroom", v1_seed.jia_h_id)
        assert homeroom_body["main_type"] == "稳定临界型"

        teaching_body = _types(client, "teaching", v1_seed.jia_t_id)
        # 2026-10-18 修复 12.2：教学域只存任教学科、无总分口径 → 总分依赖的
        # 学生类型整体不可计算（not_computable）；作业风险仍按作业数据判定
        # （可为主类型）。班主任域不经过该门（对照组保持既有判定）。
        assert teaching_body["classification_status"] == "not_computable"
        # 教学域无总分行/名次 → 名次类类型全部不可判；作业风险来自 T6 批次
        assert teaching_body["main_type"] == "作业风险型"
        assert all(
            "临界" not in tag and "优秀" not in tag and "波动" not in tag
            for tag in [teaching_body["main_type"], *teaching_body["secondary_tags"]]
        )
        hw_ev = next(
            item for item in teaching_body["evidence"] if item["type"] == "作业风险型"
        )
        assert "缺交 3 次" in hw_ev["basis"]
        caliber_ev = next(
            item for item in teaching_body["evidence"] if item["type"] == "类型不可计算"
        )
        assert "教学域只存任教学科" in caliber_ev["basis"]

    def test_teaching_out_of_scope_person_404(self, client, v1_seed, b2_seed):
        """非教学班成员访问教学端点 → 404（绝不跨域取数）。"""
        resp = client.get(
            f"{API}/teaching/diagnosis/types",
            params={"person_id": v1_seed.jia_h_id + 100000},
        )
        assert resp.status_code == 404


class TestB1WiredFeatureSemantics:
    """types 端点接线 B1.student_features 后的口径细节（主控合并时改写）。"""

    @pytest.mark.usefixtures("b2_seed")
    def test_percentile_units_and_diff_direction(self, v1_seed, b2_seed):
        """百分位单位（百分数形态归一为 0-1）与 diff 方向（正值=该科弱于
        主三门——路线图公式「单科百分位减个人总体百分位」）。"""
        from app.db.models import SessionLocal
        from app.diagnosis.features import student_features
        from app.diagnosis.types_router import _resolve_ctx

        s = v1_seed
        db = SessionLocal()
        try:
            ctx = _resolve_ctx(db, 1, "homeroom", s.ay_id, class_id=s.h6_id)
            # 秦五：百分数形态 2.0/3.0/2.0 → 归一后极差 0.01 → 稳定
            feats = student_features(db, ctx, b2_seed.ids["秦五"], ctx.academic_year_id)
            stability = feats["indicators"]["stability"]
            assert stability["value"] == 0.01
            assert stability["label"] == "稳定"
            # 秦三：英语偏科 diff = (0.55 − 0.30)×100 = +25（正值=更弱）
            feats3 = student_features(db, ctx, b2_seed.ids["秦三"], ctx.academic_year_id)
            imbalance = feats3["indicators"]["imbalance"]
            assert [item["subject"] for item in imbalance["subjects"]] == ["英语"]
            assert imbalance["subjects"][0]["diff_pct_point"] == 25.0
            assert imbalance["subjects"][0]["consecutive_exams"] >= 1
            assert imbalance["severe"] == ["英语"]
        finally:
            db.close()
