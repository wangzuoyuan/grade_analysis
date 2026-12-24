"""A5（#7）可查证事实口径回归：单场、单向改善、20 个百分点边界、缺考连续性、重复风险。

对应 Issue #7 三条验收：
1. 340→260→180 只判改善不判波动；单场第 50 只显示本场位置；300→缺考→200→140
   不写连续场次进步。
2. 数学相对主三门前百分比 70/50、60/40、50/30 三组恰差 20 个百分点判定一致，
   覆盖 19.99、20.00、20.01。
3. 临界且持续下滑只计一条下降事实，另有作业异常时并列展示；列表、报告、
   AI 消费端与旧筛选兼容。

PR #32 审核修复（文末各节）：名次比较锁定同一排名列、跨度复用百分点定点值、
连续事实只取连续后缀、重叠段位保留全部命中位置。

样本全部合成（秦A甲～秦A巳），ORM 直种，不走导入链路；数据目录由
tests/conftest.py 隔离（EXAM_TRACKER_DIR），不触碰任何真实数据。
"""

import json
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from app.db import workspace_models  # noqa: F401

API = "/api/v1"

E1, E2, E3, E4, E5, E6 = "A5一测", "A5二测", "A5三测", "A5四测", "A5五测", "A5六测"
DATES = {
    E1: "2026-03-10", E2: "2026-04-10", E3: "2026-05-10", E4: "2026-06-10", E5: "2026-07-10",
    E6: "2026-08-10",
}
MAIN3 = "主三门"

# 11 个历史类型名：旧筛选（focus:/type: 队列）必须继续接受
LEGACY_PROBLEMS = (
    "明显偏科型", "持续下滑型", "短期下滑型", "临界下滑型", "稳定临界型",
    "临界上升型", "作业风险型", "综合风险型", "持续进步型", "稳定优秀型", "高位波动型",
)


@pytest.fixture(scope="module")
def a5_seed(v1_seed):
    """在 v1_seed 之上补种 A5 场景（班主任域 H6，全部合成姓名）。

    - 秦A甲：名次 340→260→180（百分位 34%→26%→18%，单调改善、跨度 16pp）
    - 秦A乙：仅 1 场，第 50 名（高分段），数学 45% vs 主三门 10%
    - 秦A丙：300→缺考（登记行 score=NULL）→200→140
    - 秦A丁：300→[二测整场无本人行]→200（两次相邻有效比较之间隔着未导入考试）
    - 秦A戊：250→330→410→480（连续下滑，最近一场临界段）+ 近 3 天数学连缺
    - 秦A己：100→300→180（真实方向反转）
    - 秦A辛A/B/C：数学 70%/50%、60%/40%、50%/30% 对主三门，连续 2 场（恰差 20pp）
    - 秦A辛D/E：19.99pp、20.01pp 边界
    - 秦A辛F：70%/50% 仅 1 场（单场不判相对弱科）

    PR #32 审核修复的样本（两列名次分别给值）：
    - 秦A子：学籍=1；年级排名 450→440→430，学籍排名 310→空→空（正向切换）
    - 秦A丑：学籍=1；年级排名 600→590→580，学籍排名 空→空→480（反向切换）
    - 秦A寅：学籍=1；前三场只有学籍排名 210→290→370，最近一场只有年级排名 450
    - 秦A卯：500→缺考→400→300→200（跨缺考后有两段连续进步）
    - 秦A辰A/B/C：百分位跨度 0.5 / 1 / 1.01 个百分点
    - 秦A亥：学籍=2；学籍排名 210→290→370（小圈子名次）、年级排名 450→520→580
    - 秦A巳：250→330→410→480（第 480 名，用于段位阈值重叠）
    - 秦A午：100→缺考→300→180（恢复的前一段跨缺考，spans_gap 不得消失）
    - 秦A酉：学籍=1，六场有效；学籍排名 [空,350,290,230,170,70]、年级排名
      [300,320,340,360,380,480]（PR #32 第三轮审核 P1：超过窗口的两列反向样本，
      趋势与重点关注必须同一列、同一方向）
    """
    from app.db import workspace_models as wm
    from app.db.models import SessionLocal

    s = v1_seed
    db = SessionLocal()

    def student(name, seat, xueji=None):
        ident = wm.WsStudentIdentity(data_domain="homeroom", display_name=name, xueji=xueji)
        db.add(ident)
        db.flush()
        db.add(wm.Enrollment(
            admin_class_id=s.h6_id, identity_id=ident.id, status="active",
            valid_from=date(2025, 9, 1), seat_no=seat,
        ))
        return ident.id

    names = ["秦A甲", "秦A乙", "秦A丙", "秦A丁", "秦A戊", "秦A己",
             "秦A辛A", "秦A辛B", "秦A辛C", "秦A辛D", "秦A辛E", "秦A辛F",
             "秦A子", "秦A丑", "秦A寅", "秦A卯", "秦A辰A", "秦A辰B", "秦A辰C",
             "秦A亥", "秦A巳", "秦A午", "秦A酉"]
    xueji_of = {"秦A子": 1, "秦A丑": 1, "秦A寅": 1, "秦A亥": 2, "秦A酉": 1}
    ids = {name: student(name, 20 + i, xueji=xueji_of.get(name)) for i, name in enumerate(names)}

    def main3(pid, exam, rank, pct):
        db.add(wm.ScoreFact(
            data_domain="homeroom", academic_year_id=s.ay_id, exam_name=exam,
            exam_date=date.fromisoformat(DATES[exam]), class_ref_id=s.h6_id,
            identity_id=pid, subject=None, total_type=MAIN3,
            score=250.0 if rank is not None else None,  # None = 登记缺考
            xueji_rank=rank, grade_rank=rank, grade_percentile=pct, source="a5-test",
        ))

    def main3_columns(pid, exam, xueji_rank, grade_rank, pct):
        """两列名次分别给值（None = 该列缺失）。"""
        db.add(wm.ScoreFact(
            data_domain="homeroom", academic_year_id=s.ay_id, exam_name=exam,
            exam_date=date.fromisoformat(DATES[exam]), class_ref_id=s.h6_id,
            identity_id=pid, subject=None, total_type=MAIN3,
            score=250.0, xueji_rank=xueji_rank, grade_rank=grade_rank,
            grade_percentile=pct, source="a5-test",
        ))

    def math(pid, exam, pct):
        db.add(wm.ScoreFact(
            data_domain="homeroom", academic_year_id=s.ay_id, exam_name=exam,
            exam_date=date.fromisoformat(DATES[exam]), class_ref_id=s.h6_id,
            identity_id=pid, subject="数学", total_type=None, score=80.0,
            grade_percentile=pct, source="a5-test",
        ))

    for exam, rank, pct in ((E1, 340, 0.34), (E2, 260, 0.26), (E3, 180, 0.18)):
        main3(ids["秦A甲"], exam, rank, pct)
    main3(ids["秦A乙"], E4, 50, 0.10)
    math(ids["秦A乙"], E4, 0.45)
    for exam, rank, pct in ((E1, 300, 0.30), (E2, None, None), (E3, 200, 0.20), (E4, 140, 0.14)):
        main3(ids["秦A丙"], exam, rank, pct)
    for exam, rank, pct in ((E1, 300, 0.30), (E3, 200, 0.20)):
        main3(ids["秦A丁"], exam, rank, pct)
    for exam, rank, pct in ((E1, 250, 0.25), (E2, 330, 0.33), (E3, 410, 0.41), (E4, 480, 0.48)):
        main3(ids["秦A戊"], exam, rank, pct)
    for exam, rank, pct in ((E1, 100, 0.10), (E2, 300, 0.30), (E3, 180, 0.18)):
        main3(ids["秦A己"], exam, rank, pct)
    for name, subj_pct, base_pct in (
        ("秦A辛A", 0.70, 0.50), ("秦A辛B", 0.60, 0.40), ("秦A辛C", 0.50, 0.30),
        ("秦A辛D", 0.6999, 0.50), ("秦A辛E", 0.7001, 0.50),
    ):
        for exam in (E3, E4):
            main3(ids[name], exam, 200, base_pct)
            math(ids[name], exam, subj_pct)
    main3(ids["秦A辛F"], E4, 200, 0.50)
    math(ids["秦A辛F"], E4, 0.70)

    # PR #32 审核修复样本（见 fixture 文档）
    for exam, xueji_rank, grade_rank, pct in (
        (E1, 310, 450, 0.30), (E2, None, 440, 0.40), (E3, None, 430, 0.45),
    ):
        main3_columns(ids["秦A子"], exam, xueji_rank, grade_rank, pct)
    for exam, xueji_rank, grade_rank, pct in (
        (E1, None, 600, 0.60), (E2, None, 590, 0.50), (E3, 480, 580, 0.45),
    ):
        main3_columns(ids["秦A丑"], exam, xueji_rank, grade_rank, pct)
    for exam, xueji_rank, grade_rank, pct in (
        (E1, 210, None, 0.21), (E2, 290, None, 0.29), (E3, 370, None, 0.37), (E4, None, 450, 0.45),
    ):
        main3_columns(ids["秦A寅"], exam, xueji_rank, grade_rank, pct)
    for exam, rank, pct in ((E1, 500, 0.50), (E3, 400, 0.40), (E4, 300, 0.30), (E5, 200, 0.20)):
        main3(ids["秦A卯"], exam, rank, pct)
    main3(ids["秦A卯"], E2, None, None)  # 登记缺考
    for name, pcts in (
        ("秦A辰A", (0.5000, 0.5025, 0.5050)),
        ("秦A辰B", (0.5000, 0.5050, 0.5100)),
        ("秦A辰C", (0.5000, 0.5050, 0.5101)),
    ):
        for exam, pct in zip((E2, E3, E4), pcts):
            main3(ids[name], exam, 200, pct)
    for exam, xueji_rank, grade_rank, pct in (
        (E2, 210, 450, 0.45), (E3, 290, 520, 0.52), (E4, 370, 580, 0.58),
    ):
        main3_columns(ids["秦A亥"], exam, xueji_rank, grade_rank, pct)
    for exam, rank, pct in ((E1, 250, 0.25), (E2, 330, 0.33), (E3, 410, 0.41), (E4, 480, 0.48)):
        main3(ids["秦A巳"], exam, rank, pct)
    for exam, rank, pct in ((E1, 100, 0.10), (E3, 300, 0.30), (E4, 180, 0.18)):
        main3(ids["秦A午"], exam, rank, pct)
    main3(ids["秦A午"], E2, None, None)  # 登记缺考
    for exam, xueji_rank, grade_rank, pct in (
        (E1, None, 300, 0.30), (E2, 350, 320, 0.32), (E3, 290, 340, 0.34),
        (E4, 230, 360, 0.36), (E5, 170, 380, 0.38), (E6, 70, 480, 0.48),
    ):
        main3_columns(ids["秦A酉"], exam, xueji_rank, grade_rank, pct)

    # 作业（H6 数学线，缺行 = 默认已交）：戊近 3 天连续缺交
    today = date.today()
    expected = list(s.h_person_ids) + list(ids.values())
    for i in (1, 2, 3):
        db.add(wm.HomeworkAssignment(
            data_domain="homeroom", class_ref_id=s.h6_id, academic_year_id=s.ay_id,
            subject="数学", homework_type="练习册", assigned_date=today - timedelta(days=i),
            batch_token=f"a5-m{i}", expected_members_json=json.dumps(expected), status="active",
        ))
    db.flush()
    rows = db.query(wm.HomeworkAssignment).filter(
        wm.HomeworkAssignment.batch_token.like("a5-m%")).all()
    for row in rows:
        db.add(wm.HomeworkSubmission(
            assignment_id=row.id, person_id=ids["秦A戊"], submission_status="missing"))

    db.commit()
    yield SimpleNamespace(ids=ids, seed=s, h6_members=expected)
    db.close()


def _types(client, seed, name):
    resp = client.get(f"{API}/homeroom/diagnosis/types", params={
        "person_id": seed.ids[name], "academic_year_id": seed.seed.ay_id})
    assert resp.status_code == 200, resp.text
    return resp.json()


def _features(client, seed, name):
    resp = client.get(f"{API}/homeroom/diagnosis/features", params={
        "person_id": seed.ids[name], "academic_year_id": seed.seed.ay_id})
    assert resp.status_code == 200, resp.text
    return resp.json()


def _codes(body):
    return [fact["code"] for fact in body["facts"]]


def _fact(body, code):
    return next(fact for fact in body["facts"] if fact["code"] == code)


def _focus(client, seed, exam):
    resp = client.get(f"{API}/homeroom/analysis/exams/{exam}/focus", params={
        "academic_year_id": seed.seed.ay_id, "class_id": seed.seed.h6_id})
    assert resp.status_code == 200, resp.text
    return {row["person_id"]: row for row in resp.json()["students"]}


# ────────────── 验收 1：单向改善、单场、缺考连续性 ──────────────


def test_monotonic_improvement_is_not_volatility(client, a5_seed):
    """340→260→180：只判改善，不判波动（B1 稳定性、B2 事实、v1 重点关注三处一致）。"""
    features = _features(client, a5_seed, "秦A甲")["indicators"]
    stability = features["stability"]
    assert stability["value"] == 0.16
    assert stability["label"] == "单向变化"
    assert stability["reversal_count"] == 0
    assert stability["span_pct_point"] == 16.0
    assert features["trend"]["consecutive_streak"] == {"kind": "进步", "count": 2}

    body = _types(client, a5_seed, "秦A甲")
    assert _codes(body) == ["sustained_progress"]
    assert "连续 2 场" in _fact(body, "sustained_progress")["detail"]
    assert body["legacy_types"] == ["持续进步型"]
    assert "波动" not in json.dumps(body, ensure_ascii=False)

    focus = _focus(client, a5_seed, E3)
    assert focus[a5_seed.ids["秦A甲"]]["issues"] == ["明显进步"]


def test_single_exam_only_shows_position(client, a5_seed):
    """单场第 50：只显示本场位置，不判稳定、不判相对弱科。"""
    features = _features(client, a5_seed, "秦A乙")
    assert features["data_quality"]["valid_exam_count"] == 1
    assert features["indicators"]["stability"]["label"] == "数据不足"
    assert features["indicators"]["imbalance"]["severe"] == []
    # 单场差距照常展示（事实层），但不构成相对弱科
    assert features["indicators"]["imbalance"]["subjects"][0]["diff_pct_point"] == 35.0

    body = _types(client, a5_seed, "秦A乙")
    assert body["classification_status"] == "insufficient_data"
    assert _codes(body) == ["position_high"]
    assert body["main_type"] is None
    assert body["secondary_tags"] == []
    assert "稳定优秀型" not in body["legacy_types"]
    assert "明显偏科型" not in body["legacy_types"]

    # v1 重点关注：单场不再因「极差为 0」判稳定优秀，也不单场判严重偏科
    focus = _focus(client, a5_seed, E4)
    assert a5_seed.ids["秦A乙"] not in focus


def test_absent_exam_breaks_consecutive_but_keeps_adjacent_valid(client, a5_seed):
    """300→缺考→200→140：相邻有效比较连击仍为 2（兼容口径不变），连续考试
    连击只有 1——事实不写连续场次进步。"""
    trend = _features(client, a5_seed, "秦A丙")["indicators"]["trend"]
    assert trend["streak"] == {"kind": "进步", "count": 2}
    assert trend["consecutive_streak"] == {"kind": "进步", "count": 1}
    first, second = trend["adjacent_changes"]
    assert first["consecutive"] is False and len(first["gap_exams"]) == 1
    assert second["consecutive"] is True and second["gap_exams"] == []
    assert trend["gap_comparisons"] == 1
    assert trend["direction_spans_gap"] is True

    body = _types(client, a5_seed, "秦A丙")
    assert _codes(body) == ["progress"]
    detail = _fact(body, "progress")["detail"]
    assert "缺考" in detail  # 明确说明中间隔着无有效成绩的考试
    assert "不构成连续场次" in detail
    for banned in ("连续 2 场", "连续两场", "连续三场", "三场进步"):
        assert banned not in detail
    assert "持续进步型" not in body["legacy_types"]


def test_unimported_exam_also_breaks_consecutive(client, a5_seed):
    """两次有效成绩之间班级还考过别的试（本人整场无行 = 未导入/未参考）：
    同样是相邻有效比较而非连续考试，不伪造连续。"""
    trend = _features(client, a5_seed, "秦A丁")["indicators"]["trend"]
    assert trend["streak"] == {"kind": "进步", "count": 1}
    assert trend["consecutive_streak"] == {"kind": None, "count": 0}
    assert trend["adjacent_changes"][0]["consecutive"] is False


def test_true_reversal_is_still_volatile(client, a5_seed):
    """100→300→180 有方向反转（各段 ≥ 阈值）：这才是波动；最近一次由降转升 = 恢复。"""
    features = _features(client, a5_seed, "秦A己")["indicators"]
    assert features["stability"]["label"] == "中等波动"
    assert features["stability"]["reversal_count"] == 1

    body = _types(client, a5_seed, "秦A己")
    assert "volatile" in _codes(body)
    assert "recovery" in _codes(body)
    assert "高位波动型" not in body["legacy_types"]  # 第 180 名不在高分段：只是波动，不是「高位」波动
    # 恢复事实 = 前一次下降 + 最近一次进步两段：正文与证据同取两段（第三轮审核 P2）
    recovery = _fact(body, "recovery")
    assert recovery["detail"] == "由降转升：上一次下降 200 名后，最近一次进步 120 名（100→300→180）"
    assert recovery["evidence"]["ranks"] == [100, 300, 180]
    assert [(c["from_rank"], c["to_rank"]) for c in recovery["evidence"]["comparisons"]] == [(100, 300), (300, 180)]
    assert recovery["evidence"]["spans_gap"] is False

    focus = _focus(client, a5_seed, E3)
    assert "波动风险" in focus[a5_seed.ids["秦A己"]]["issues"]


def test_recovery_evidence_keeps_the_gap_before_the_turn(client, a5_seed):
    """100→缺考→300→180：恢复事实的两段证据都保留，前一段跨缺考的断点
    不得消失（spans_gap=true，正文注明隔着无有效名次的考试）。"""
    fact = _fact(_types(client, a5_seed, "秦A午"), "recovery")
    assert fact["detail"] == (
        "由降转升：上一次下降 200 名后，最近一次进步 120 名（100→300→180），"
        "其中 1 次之间隔着该生无有效名次的考试（缺考、未导入或名次不可得），不构成连续场次"
    )
    assert fact["evidence"]["ranks"] == [100, 300, 180]
    assert [c["consecutive"] for c in fact["evidence"]["comparisons"]] == [False, True]
    assert fact["evidence"]["spans_gap"] is True


# ────────────── PR #32 第三轮审核：选列窗口跨接口一致（P1） ──────────────


def test_rank_column_window_consistent_across_interfaces(client, a5_seed):
    """学籍=1，六场有效；学籍排名 [空,350,290,230,170,70]、年级排名
    [300,320,340,360,380,480]。按全年选列会锁年级（6 对 5）→ 末段 380→480
    「退步 100」；按趋势窗口（最近 5 点）两列都是 5 个有效点、并列取学籍 →
    末段 170→70「进步 100」。诊断与重点关注共用同一有窗口的选列结果，方向
    必须一致；data_quality 备注与证据短句同源；极差在锁定列上覆盖全年。"""
    # 趋势（B1 features）：窗口内两列 5=5 并列 → 学籍排名（优先序在前）
    trend = _features(client, a5_seed, "秦A酉")["indicators"]["trend"]
    assert trend["rank_column"] == "xueji_rank" and trend["rank_column_switched"] is False
    assert [(c["from_rank"], c["to_rank"], c["rank_column"]) for c in trend["adjacent_changes"]] == [
        (350, 290, "xueji_rank"), (290, 230, "xueji_rank"),
        (230, 170, "xueji_rank"), (170, 70, "xueji_rank"),
    ]
    assert trend["direction_recent"] == "进步" and trend["last_change"]["rank_change"] == -100
    # data_quality 备注与趋势同源（修复前备注声称按年级排名，与趋势相反）
    notes = _features(client, a5_seed, "秦A酉")["data_quality"]["notes"]
    assert any(
        "趋势按学籍排名列比较：A5一测 只有年级排名，参照群体不同，未参与名次比较" in note
        for note in notes
    )

    # 类型端点：四段变化都 ≥50 名 → 持续进步 4 场（锁定列学籍排名），正文
    # 不再出现重复的「排名排名」
    body = _types(client, a5_seed, "秦A酉")
    progress = _fact(body, "sustained_progress")
    assert progress["detail"] == (
        "连续 4 场相邻考试主三门名次进步（350→290→230→170→70，每次进步 ≥50 名），按学籍排名列比较"
    )
    assert "排名排名" not in json.dumps(body, ensure_ascii=False)
    assert body["evidence_counts"]["rank_column_note"] == (
        "趋势按学籍排名列比较（A5一测 只有年级排名，参照群体不同，未参与名次比较）"
    )
    # 位置事实：本场名次 70 取自学籍排名列
    high = _fact(body, "position_high")
    assert high["detail"] == "最近一场（A5六测）主三门学籍排名第 70 名，位于高分段（前 80 名）"
    assert high["evidence"]["rank_column"] == "xueji_rank"

    # 重点关注：与趋势同一列、同一方向（修复前按全年选列锁年级 →「明显退步」）
    row = _focus(client, a5_seed, E6)[a5_seed.ids["秦A酉"]]
    assert "明显进步" in row["issues"] and "明显退步" not in row["issues"]
    assert row["rank_change"] == 100  # 较前次前进 100 名（170→70）
    assert row["rank_range"] == 280  # 锁定列（学籍排名）全年极差 350−70
    assert row["exam_count"] == 5  # 学籍排名全年有效点（A5一测只有年级排名，不计入）
    assert row["rank_column"] == "xueji_rank" and row["rank_note"] == "按学籍排名列比较"


# ────────────── 验收 2：20 个百分点边界 ──────────────


@pytest.mark.parametrize("name", ["秦A辛A", "秦A辛B", "秦A辛C"])
def test_twenty_pp_gap_is_consistent(client, a5_seed, name):
    """70/50、60/40、50/30 三组恰差 20 个百分点 → 判定一致（旧实现前两组因浮点误差漏判）。"""
    features = _features(client, a5_seed, name)["indicators"]["imbalance"]
    assert features["basis"] == "grade_percentile"
    assert features["subjects"][0]["diff_pct_point"] == 20.0
    assert features["subjects"][0]["consecutive_exams"] == 2
    assert features["severe"] == ["数学"]

    body = _types(client, a5_seed, name)
    assert "relative_weakness" in _codes(body)
    assert "明显偏科型" in body["legacy_types"]
    assert "20" in _fact(body, "relative_weakness")["detail"]


@pytest.mark.parametrize(
    "name,expected_gap,weak",
    [("秦A辛D", 19.99, False), ("秦A辛A", 20.0, True), ("秦A辛E", 20.01, True)],
)
def test_twenty_pp_boundary_values(client, a5_seed, name, expected_gap, weak):
    features = _features(client, a5_seed, name)["indicators"]["imbalance"]
    assert features["subjects"][0]["diff_pct_point"] == expected_gap
    assert (features["severe"] == ["数学"]) is weak
    assert ("relative_weakness" in _codes(_types(client, a5_seed, name))) is weak


def test_relative_weakness_needs_multi_exam_comparability(client, a5_seed):
    """单场差距 20pp（秦A辛F）：只展示本场差距，不判相对弱科。"""
    features = _features(client, a5_seed, "秦A辛F")["indicators"]["imbalance"]
    assert features["subjects"][0]["diff_pct_point"] == 20.0
    assert features["subjects"][0]["consecutive_exams"] == 1
    assert features["severe"] == []
    assert "relative_weakness" not in _codes(_types(client, a5_seed, "秦A辛F"))


# ────────────── 验收 3：一条下降事实 + 作业并列 ──────────────


def test_critical_sustained_decline_is_one_fact_with_homework_in_parallel(client, a5_seed):
    body = _types(client, a5_seed, "秦A戊")
    assert _codes(body) == [
        "position_critical", "sustained_decline", "homework_missing_30d", "homework_streak",
    ]
    decline = [f for f in body["facts"] if f["kind"] == "change"]
    assert len(decline) == 1
    assert decline[0]["direction"] == "退步"
    positions = [f for f in body["facts"] if f["kind"] == "position"]
    assert [p["code"] for p in positions] == ["position_critical"]  # 临界是位置，单列
    # 历史类型投影：一条下降事实只留一个类型名，作业事实并列；综合风险不再自动升级
    assert body["main_type"] == "持续下滑型"
    assert body["secondary_tags"] == ["作业风险型"]
    assert "综合风险型" not in json.dumps(body["facts"], ensure_ascii=False)
    assert "综合风险型" not in body["secondary_tags"]
    # 旧筛选仍可按历史类型找到该生（临界 + 下降 → 临界下滑型；两维风险 → 综合风险型）
    assert {"持续下滑型", "临界下滑型", "作业风险型", "综合风险型"} <= set(body["legacy_types"])
    # 去重：同一学生同一事件同一指标同一窗口同一来源只有一条
    assert len({fact["key"] for fact in body["facts"]}) == len(body["facts"])
    # 规则版本与阈值随输出
    assert body["rules_version"] == "facts-v1"
    assert body["thresholds"]["imbalance_min_consecutive"] == 2
    assert decline[0]["thresholds"]["streak_rank_change"] == 50


def test_rules_version_thresholds_and_no_target_judgment(client, a5_seed):
    """暴露规则版本与阈值；未设个人目标不出现「达标」判定。"""
    for name in a5_seed.ids:
        body = _types(client, a5_seed, name)
        assert body["rules_version"] == "facts-v1"
        assert body["calc_version"] == "p1-v1"
        assert body["thresholds"]["trend_direction_rank_change"] == 80
        assert "达标" not in json.dumps(body, ensure_ascii=False)
        for fact in body["facts"]:
            assert fact["rules_version"] == "facts-v1"
            assert fact["key"] and fact["detail"] and fact["source"]


def test_action_summary_lists_facts_in_parallel(client, a5_seed):
    """行动首页优先关注：一条下降事实 + 作业事实并列，不按类型优先级排序、不出现综合风险。"""
    resp = client.get(f"{API}/homeroom/diagnosis/action-summary",
                      params={"academic_year_id": a5_seed.seed.ay_id})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["rules_version"] == "facts-v1"
    by_id = {row["person_id"]: row for row in body["priority_persons"]}
    reasons = by_id[a5_seed.ids["秦A戊"]]["reasons"]
    assert len([r for r in reasons if "下降" in r]) == 1
    assert "近 30 天缺交 3 次" in reasons
    assert "当前连续缺交 3 天" in reasons
    assert all("综合风险" not in r for r in reasons)
    assert all("型" not in r for r in reasons)  # 理由是事实句，不是类型标签
    # 单场学生与只有位置事实的学生不进优先关注
    assert a5_seed.ids["秦A乙"] not in by_id
    assert a5_seed.ids["秦A辛A"] not in by_id  # 相对弱科不是优先关注理由（与旧口径一致）
    # class_types 与 types 端点同源
    class_types = {row["person_id"]: row["types"] for row in body["class_types"]}
    assert class_types[a5_seed.ids["秦A戊"]] == _types(client, a5_seed, "秦A戊")


def test_report_uses_facts(client, a5_seed):
    resp = client.get(f"{API}/homeroom/diagnosis/report", params={
        "person_id": a5_seed.ids["秦A戊"], "academic_year_id": a5_seed.seed.ay_id})
    assert resp.status_code == 200, resp.text
    state = resp.json()["learning_state"]
    assert state["rules_version"] == "facts-v1"
    assert [f["code"] for f in state["facts"]] == _codes(_types(client, a5_seed, "秦A戊"))
    assert state["main_type"] == "持续下滑型"
    assert "综合风险型" not in state["secondary_tags"]
    texts = [item["text"] for item in resp.json()["suggestions"]["items"]]
    assert sum("退步方向" in t for t in texts) == 1
    assert all("综合风险" not in t for t in texts)


def test_ai_diagnosis_summary_exposes_facts(client, a5_seed, db_session):
    """AI 消费端（get_diagnosis_summary）与 types 端点同一份事实。"""
    from app.api.chat_tools import execute_session_tool, resolve_scope_snapshot

    db = db_session
    snapshot = resolve_scope_snapshot(
        db, 1, "homeroom", academic_year_id=a5_seed.seed.ay_id
    )
    pid = a5_seed.ids["秦A戊"]
    result = execute_session_tool(db, snapshot, "get_diagnosis_summary", {"person_id": pid})
    assert "error" not in result, result
    assert result["rules_version"] == "facts-v1"
    assert [f["code"] for f in result["types"]["facts"]] == _codes(_types(client, a5_seed, "秦A戊"))
    assert "综合风险型" not in result["types"]["secondary_tags"]
    # 班级汇总同样带事实与规则版本
    klass = execute_session_tool(db, snapshot, "get_diagnosis_summary", {})
    assert klass["rules_version"] == "facts-v1"
    assert all("facts" in row["types"] for row in klass["types_by_person"])


def test_old_type_filters_still_accepted(client, a5_seed):
    """旧筛选兼容：11 个历史类型名在关注回看与教研队列里都继续可用。"""
    cohorts = client.get(f"{API}/homeroom/diagnosis/research/focus/cohorts",
                         params={"academic_year_id": a5_seed.seed.ay_id})
    assert cohorts.status_code == 200, cohorts.text
    offered = {c["type_name"] for c in cohorts.json()["cohorts"]}
    assert set(LEGACY_PROBLEMS) <= offered

    for problem in LEGACY_PROBLEMS:
        resp = client.get(f"{API}/homeroom/diagnosis/research/focus/outcome", params={
            "cohort": f"focus:{problem}@{E4}", "from_exam": E4, "to_exam": E4,
            "academic_year_id": a5_seed.seed.ay_id, "metric": "total:主三门"})
        # 同一场作为起终点会被 422 拒绝，但绝不是「未知的关注问题」
        assert resp.status_code == 422, (problem, resp.text)
        assert "未知的关注问题" not in resp.text

    # 当前名单按历史类型筛选：临界 + 持续下降 → 临界下滑型；两维风险 → 综合风险型
    current = client.get(f"{API}/homeroom/diagnosis/research/focus/outcome", params={
        "cohort": f"current-focus:临界下滑型", "from_exam": E3, "to_exam": E4,
        "academic_year_id": a5_seed.seed.ay_id, "metric": "total:主三门"})
    assert current.status_code == 200, current.text
    wu = a5_seed.ids["秦A戊"]
    assert wu in {r["person_id"] for r in current.json()["students"]} | {
        r["person_id"] for r in current.json()["excluded_students"]}
    composite = client.get(f"{API}/homeroom/diagnosis/research/focus/outcome", params={
        "cohort": "current-focus:综合风险型", "from_exam": E3, "to_exam": E4,
        "academic_year_id": a5_seed.seed.ay_id, "metric": "total:主三门"})
    assert composite.status_code == 200, composite.text
    assert wu in {r["person_id"] for r in composite.json()["students"]} | {
        r["person_id"] for r in composite.json()["excluded_students"]}

    research = client.get(f"{API}/homeroom/diagnosis/research/cohorts",
                          params={"academic_year_id": a5_seed.seed.ay_id})
    assert research.status_code == 200, research.text
    listed = {c["cohort"] for c in research.json()["cohorts"]}
    assert f"type:持续下滑型@{E4}" in listed
    assert f"type:稳定优秀型@{E4}" not in listed  # 单场高分段不再判稳定优秀

    outcome = client.get(f"{API}/homeroom/diagnosis/research/outcome", params={
        "cohort": f"type:持续下滑型@{E4}", "from_exam": E3, "to_exam": E4,
        "academic_year_id": a5_seed.seed.ay_id, "metric": "total:主三门"})
    assert outcome.status_code == 200, outcome.text
    assert outcome.json()["status"] == "ok"  # 秦A戊在历史口径「持续下滑型」队列内

    # 历史口径「综合风险型」作为队列参数继续被接受（锚点时点无作业缺交 → 空聚合，不报错）
    legacy_composite = client.get(f"{API}/homeroom/diagnosis/research/outcome", params={
        "cohort": f"type:综合风险型@{E4}", "from_exam": E3, "to_exam": E4,
        "academic_year_id": a5_seed.seed.ay_id, "metric": "total:主三门"})
    assert legacy_composite.status_code == 200, legacy_composite.text
    assert legacy_composite.json()["status"] in ("ok", "empty")


# ────────────── 旧路径（chat 趋势工具底层）同一口径 ──────────────


def test_legacy_trend_label_no_longer_flags_monotonic_change(db_session):
    from app.analysis.trends import compute_student_trend
    from app.db.models import Exam, TotalScore

    exam_ids = []
    for name in ("A5趋势一", "A5趋势二", "A5趋势三"):
        exam = Exam(name=name, grade=2, semester="上", exam_date="2026-04-01", exam_type="月考")
        db_session.add(exam)
        db_session.flush()
        exam_ids.append(exam.id)
    for sid, ranks in (("syn-a5-up", (340, 260, 180)), ("syn-a5-rev", (100, 300, 180))):
        for exam_id, rank in zip(exam_ids, ranks):
            db_session.add(TotalScore(exam_id=exam_id, student_id=sid, total_type=MAIN3,
                                      total_score=240.0, xueji_rank=rank))
    db_session.commit()
    up = compute_student_trend("syn-a5-up", MAIN3, exam_ids, db_session)
    assert up["trend_label"] == "明显进步" and up["volatility"] == 160  # 极差仍如实给出
    rev = compute_student_trend("syn-a5-rev", MAIN3, exam_ids, db_session)
    assert rev["trend_label"] == "波动较大"


# ────────────── 旧数据兼容：已存跟进快照与关注回看规则版本 ──────────────

# main（PR #30，提交 aa300ae）在下面固定合成世界上算出的学习信号 key。已存
# 跟进快照（ws_student_note.baseline_value.signals[].key）靠它识别「已处理
# 证据」，本分支必须逐位一致，否则旧提醒会重新弹出。
MAIN_CONTINUOUS_DECLINE_KEY = "943e317d886628864229cf26142fb8d0ccd518ecbc9c50204fb51880923697fb"


def _frozen_attention_world(db):
    """固定日期的教学域合成世界：合成冻结学生甲连续两场等级分下降 6 分。"""
    from types import SimpleNamespace

    from app.core.context import WorkspaceContext
    from app.db import workspace_models as wm

    ay = wm.AcademicYear(name="A5冻结关注", start_date=date(2026, 1, 1), end_date=date(2026, 12, 31))
    db.add(ay)
    db.flush()
    cls = wm.TeachingClass(academic_year_id=ay.id, grade=2, subject="物理", label="A5冻结关注班")
    db.add(cls)
    db.flush()
    people = []
    for label in ("甲", "乙"):
        ident = wm.WsStudentIdentity(data_domain="teaching", display_name="合成冻结学生" + label)
        db.add(ident)
        db.flush()
        people.append(ident.id)
        db.add(wm.TeachingClassMember(
            teaching_class_id=cls.id, identity_id=ident.id, valid_from=ay.start_date))
    for i in range(3):
        day = date(2026, 3, 1 + 7 * i)
        exam = wm.TeachingExamScope(academic_year_id=ay.id, grade=2, subject="物理",
                                    exam_name=f"A5冻结测评{i}", exam_date=day)
        db.add(exam)
        db.flush()
        for j, pid in enumerate(people):
            db.add(wm.ScoreFact(
                data_domain="teaching", academic_year_id=ay.id, class_ref_id=cls.id,
                identity_id=pid, subject="物理", exam_name=exam.exam_name, exam_date=day,
                teaching_exam_id=exam.id, score=99 if j == 0 else 50,
                grade_score=(92 - i * 6) if j == 0 else 60,
                grade_percentile=(.10 + i * .06) if j == 0 else .5))
    db.commit()
    ctx = WorkspaceContext(
        teacher_id=1, mode="teaching", data_domain="teaching", academic_year_id=ay.id,
        class_ids=(cls.id,), member_person_ids=tuple(people), subject="物理",
        as_of=date(2026, 3, 20))
    return SimpleNamespace(ay=ay, cls=cls, pids=people, ctx=ctx)


def test_relative_weakness_fact_sentence(client, a5_seed):
    """相对弱科事实句：差距（百分点）+ 同场两侧百分位 + 连续场数，不与等级分相减。"""
    fact = _fact(_types(client, a5_seed, "秦A辛A"), "relative_weakness")
    assert fact["label"] == "相对偏弱"
    assert fact["detail"] == f"数学 相对主三门弱 20 个百分点（{E4}：前 70% vs 主三门 50%），最近连续 2 场"
    assert fact["evidence"]["basis"] == "grade_percentile"
    # 阈值与证据同为百分点口径（20 个百分点），不与 0–1 小数混用
    assert fact["evidence"]["diff_pct_point"] == 20.0
    assert fact["thresholds"] == {"diff_pct_point": 20.0, "min_consecutive": 2}
    assert fact["direction"] is None  # 位置类事实，方向单列在变化事实上


def test_old_attention_snapshot_still_recognized(db_session):
    """旧数据兼容：main 写下的跟进快照（signal key）仍被识别为已处理证据。

    本次无表结构/迁移变更；持久化交互只有 JSON 快照——key 公式不变、
    旧快照缺新增字段也能原样读出。"""
    from app.db import workspace_models as wm
    from app.diagnosis.attention import attention_summary

    w = _frozen_attention_world(db_session)
    before = attention_summary(db_session, w.ctx)
    assert before["rules_version"] == "facts-v1"
    jia = next(s for s in before["students"] if s["person_id"] == w.pids[0])
    learning = next(s for s in jia["signals"] if s["code"] == "continuous_decline")
    assert learning["key"] == MAIN_CONTINUOUS_DECLINE_KEY  # 与 main 逐位一致
    assert learning["rules_version"] == "facts-v1" and learning["source"] == "score_fact"
    # 定点整数比较后，文案与 severity 须还原到原值单位（92→86→80 累计 12，门槛 3）
    assert learning["detail"] == "连续两次下降，三场累计下降12个等级分"
    assert learning["severity"] == pytest.approx(4.0)
    assert learning["threshold"] == 3 and learning["evidence_count"] == 3

    # 模拟 main 写入的旧快照：只有旧字段，没有 rules_version/source 等新增键
    old_snapshot = {
        "source": "attention-v1", "academic_year_id": w.ay.id, "class_ids": [w.cls.id],
        "subject": "物理", "evidence_key": jia["evidence_key"],
        "signals": [{key: learning[key] for key in (
            "code", "category", "title", "detail", "evidence", "observed_on", "severity")} | {
            "key": MAIN_CONTINUOUS_DECLINE_KEY}],
        "attention": {"achievement": "80", "reasons": ["旧版依据"]},
    }
    db_session.add(wm.WsStudentNote(
        data_domain="teaching", person_id=w.pids[0], date=date(2026, 3, 20), category="观察",
        content="合成：旧版跟进", problem="合成：旧版跟进", subject_scope="物理",
        measures="每周面批", follow_up="每周面批", baseline_value=old_snapshot,
        start_date=date(2026, 3, 20), review_date=date(2026, 3, 27),
        status="open", follow_up_done=0))
    db_session.commit()

    after = attention_summary(db_session, w.ctx)
    jia = next(s for s in after["students"] if s["person_id"] == w.pids[0])
    assert all(s["code"] != "continuous_decline" for s in jia["signals"]), "旧快照里的学习信号不得重新弹出"
    assert jia["followups"] and jia["followups"][0]["baseline"] == old_snapshot["attention"]
    stored = db_session.query(wm.WsStudentNote).filter(
        wm.WsStudentNote.person_id == w.pids[0]).one()
    assert stored.baseline_value == old_snapshot  # 读取不改写旧快照


def test_focus_research_responses_expose_rules_version(client, a5_seed):
    """关注回看（focus cohorts/outcome）带规则版本与分层明细；历史类型筛选照常。"""
    params = {"academic_year_id": a5_seed.seed.ay_id}
    cohorts = client.get(f"{API}/homeroom/diagnosis/research/focus/cohorts", params=params)
    assert cohorts.status_code == 200, cohorts.text
    body = cohorts.json()
    assert body["rules_version"]  # 组合标注
    assert body["rules_version_detail"]["facts"] == "facts-v1"
    by_name = {c["type_name"]: c for c in body["cohorts"]
               if c["membership_basis"] == "current_time_point"}
    assert set(by_name) == set(LEGACY_PROBLEMS)  # 11 个历史类型名全部仍是可选项
    assert by_name["综合风险型"]["type_label"] == "多项风险（历史口径）"
    assert by_name["持续下滑型"]["type_label"] == "持续下降"

    outcome = client.get(f"{API}/homeroom/diagnosis/research/focus/outcome", params={
        **params, "cohort": "current-focus:持续下滑型",
        "from_exam": E3, "to_exam": E4, "metric": "total:主三门"})
    assert outcome.status_code == 200, outcome.text
    assert outcome.json()["rules_version_detail"]["facts"] == "facts-v1"


# ────────────── PR #32 审核修复：名次比较锁定同一排名列（P1） ──────────────


def test_rank_column_locked_when_xueji_rank_missing_later(client, a5_seed):
    """审核用例（正向切换）：学籍=1，年级排名 450→440→430，学籍排名 310→空→空。
    逐场解析的值曾是 310→440→430（310 取自学籍排名，其余取自年级排名），
    相减后把「年级排名每场前进 10 名」写成「近 2 次相邻有效比较主三门名次
    净下降 120 名」。现在进比较窗口前先锁定年级排名列，三场同列可比。"""
    features = _features(client, a5_seed, "秦A子")
    trend = features["indicators"]["trend"]
    assert trend["rank_column"] == "grade_rank"
    assert trend["rank_column_label"] == "年级排名"
    assert trend["rank_column_switched"] is True
    assert trend["rank_column_excluded"] == []
    assert [(c["from_rank"], c["to_rank"], c["rank_column"]) for c in trend["adjacent_changes"]] == [
        (450, 440, "grade_rank"), (440, 430, "grade_rank"),
    ]
    assert trend["direction_recent"] == "持平"
    assert trend["streak"] == {"kind": None, "count": 0}
    assert trend["last_change"]["rank_change"] == -10  # 导出口径：本次 − 上次，负 = 进步
    assert trend["last_change"]["rank_column"] == "grade_rank"
    # 位置是单场事实：最近一场缺学籍排名，按既定规则回退年级排名，并标明取值列
    assert features["indicators"]["current_level"]["main3"] == {
        "rank": 430, "percentile": 0.45, "basis": "school", "missing_reason": None,
        "rank_column": "grade_rank", "rank_column_label": "年级排名",
    }
    assert any("趋势按年级排名列比较" in note for note in features["data_quality"]["notes"])

    body = _types(client, a5_seed, "秦A子")
    assert [f for f in body["facts"] if f["kind"] == "change"] == []  # 不再写「净下降 120 名」
    assert "310" not in json.dumps(body["facts"], ensure_ascii=False)
    # 三场都在锁定列上（没有被排除的场次）：只说明按哪一列比较
    assert body["evidence_counts"]["rank_column_note"] == "趋势按年级排名列比较"

    row = _focus(client, a5_seed, E3)[a5_seed.ids["秦A子"]]
    assert "明显退步" not in row["issues"]
    assert row["rank_change"] == 10 and row["rank_column"] == "grade_rank"
    assert row["rank_note"] == "按年级排名列比较"


def test_rank_column_locked_when_xueji_rank_missing_earlier(client, a5_seed):
    """反向切换：学籍=1，年级排名 600→590→580，学籍排名 空→空→480。
    逐场解析的值曾是 600→590→480（最近一场取学籍排名），相减后写成
    「最近一次进步 110 名」。现在三场同按年级排名列比较；位置仍取学籍排名 480。"""
    features = _features(client, a5_seed, "秦A丑")
    trend = features["indicators"]["trend"]
    assert trend["rank_column"] == "grade_rank" and trend["rank_column_switched"] is True
    assert [(c["from_rank"], c["to_rank"]) for c in trend["adjacent_changes"]] == [(600, 590), (590, 580)]
    assert trend["direction_recent"] == "持平"
    main3 = features["indicators"]["current_level"]["main3"]
    assert (main3["rank"], main3["rank_column"], main3["rank_column_label"]) == (480, "xueji_rank", "学籍排名")

    body = _types(client, a5_seed, "秦A丑")
    assert [f for f in body["facts"] if f["kind"] == "change"] == []
    assert "进步 110 名" not in json.dumps(body["facts"], ensure_ascii=False)
    # 位置事实的取值列写进正文与证据（第三轮审核 P2）：本场名次取自学籍排名，
    # 不能写「年级名次第 480 名」误导参照群体
    critical = _fact(body, "position_critical")
    assert critical["detail"] == "最近一场（A5三测）主三门学籍排名第 480 名，位于临界段（第 400–500 名）"
    assert critical["evidence"]["rank_column"] == "xueji_rank"

    row = _focus(client, a5_seed, E3)[a5_seed.ids["秦A丑"]]
    assert "明显进步" not in row["issues"]
    assert row["rank_change"] == 10 and row["rank_column"] == "grade_rank"
    assert row["rank_note"] == "按年级排名列比较"


def test_rank_column_lock_excludes_other_column_only_exams(client, a5_seed):
    """前三场只有学籍排名（210→290→370），最近一场只有年级排名（450）：
    两列参照群体不同，不相减——不再写成「连续 3 场下降」；被排除的场次如实列出。"""
    features = _features(client, a5_seed, "秦A寅")
    trend = features["indicators"]["trend"]
    assert trend["rank_column"] == "grade_rank"
    assert trend["adjacent_changes"] == [] and trend["direction_recent"] == "数据不足"
    assert [item["exam_key"] for item in trend["rank_column_excluded"]] == [E1, E2, E3]
    assert {item["rank_column"] for item in trend["rank_column_excluded"]} == {"xueji_rank"}
    assert any(
        "只有学籍排名" in note and "未参与名次比较" in note
        for note in features["data_quality"]["notes"]
    )

    body = _types(client, a5_seed, "秦A寅")
    assert _codes(body) == ["position_critical"]
    assert body["evidence_counts"]["rank_column"] == "grade_rank"
    assert body["evidence_counts"]["rank_column_note"] == (
        f"趋势按年级排名列比较（{E1}、{E2}、{E3} 只有学籍排名，参照群体不同，未参与名次比较）"
    )
    summary = client.get(
        f"{API}/homeroom/diagnosis/action-summary",
        params={"academic_year_id": a5_seed.seed.ay_id},
    )
    assert a5_seed.ids["秦A寅"] not in {row["person_id"] for row in summary.json()["priority_persons"]}

    # v1 重点关注名单（本场落临界段入列）：只剩 1 个可比点——不写进退步、不写极差
    row = _focus(client, a5_seed, E4)[a5_seed.ids["秦A寅"]]
    assert "明显退步" not in row["issues"] and "明显进步" not in row["issues"]
    assert row["rank_change"] is None and row["rank_range"] is None
    assert row["exam_count"] == 1
    assert row["rank_column"] == "grade_rank" and row["rank_note"] == "按年级排名列比较"


def test_rank_column_keeps_preferred_column_when_both_present(client, a5_seed):
    """两列齐全时锁定该生默认优先列：学籍=1 或未采集取学籍排名；学籍非 1
    只认年级排名（小圈子学籍名次绝不参与）。默认优先列不加说明。"""
    # 秦A亥：学籍=2；学籍排名 210→290→370 是小圈子名次，年级排名 450→520→580 才可比
    trend = _features(client, a5_seed, "秦A亥")["indicators"]["trend"]
    assert trend["rank_column"] == "grade_rank" and trend["rank_column_switched"] is False
    assert trend["rank_column_excluded"] == []
    detail = _fact(_types(client, a5_seed, "秦A亥"), "sustained_decline")["detail"]
    assert detail == "连续 2 场相邻考试主三门名次下降（450→520→580，每次下降 ≥50 名）"
    # 既有样本两列同值、学籍未采集：维持学籍排名优先，事实不变
    jia = _features(client, a5_seed, "秦A甲")["indicators"]["trend"]
    assert jia["rank_column"] == "xueji_rank" and jia["rank_column_switched"] is False
    assert _codes(_types(client, a5_seed, "秦A甲")) == ["sustained_progress"]
    assert _types(client, a5_seed, "秦A甲")["evidence_counts"]["rank_column_note"] is None


# ────────────── PR #32 审核修复：跨度复用百分点定点值（P2） ──────────────


@pytest.mark.parametrize(
    "name,span,text",
    [
        ("秦A辰A", 0.5, "近 3 场主三门百分位跨度 0.5 个百分点（≤10）"),
        ("秦A辰B", 1.0, "近 3 场主三门百分位跨度 1 个百分点（≤10）"),
        ("秦A辰C", 1.01, "近 3 场主三门百分位跨度 1.01 个百分点（≤10）"),
    ],
)
def test_span_fact_uses_fixed_percentage_points(client, a5_seed, name, span, text):
    """跨度不超过 1 个百分点时，曾把 0–1 的跨度先 ×100 再定点化：0.5 被当成
    50% 的百分位、1 被当成 100%，事实文本写成「50 / 100 个百分点」。现在直接
    复用 B1 算好的 span_pct_point，证据与文本同为百分点。"""
    stability = _features(client, a5_seed, name)["indicators"]["stability"]
    assert stability["span_pct_point"] == span and stability["label"] == "稳定"
    fact = _fact(_types(client, a5_seed, name), "stable")
    assert fact["detail"] == f"最近一场（{E4}）{text}"
    assert fact["evidence"]["span_pct_point"] == span


# ────────────── PR #32 审核修复：连续事实只取连续后缀（P2） ──────────────


def test_sustained_fact_only_covers_the_consecutive_suffix(client, a5_seed):
    """500→缺考→400→300→200：连续考试连击只有后两段（400→300→200）。
    事实句、比较列表与名次路径都只取连续后缀——跨缺考的 500→400 不再混进
    「连续 N 场」的证据（相邻有效比较连击仍如实记 3）。"""
    trend = _features(client, a5_seed, "秦A卯")["indicators"]["trend"]
    assert trend["streak"] == {"kind": "进步", "count": 3}
    assert trend["consecutive_streak"] == {"kind": "进步", "count": 2}
    fact = _fact(_types(client, a5_seed, "秦A卯"), "sustained_progress")
    assert fact["detail"] == "连续 2 场相邻考试主三门名次进步（400→300→200，每次进步 ≥50 名）"
    evidence = fact["evidence"]
    assert evidence["ranks"] == [400, 300, 200]
    assert [(c["from_rank"], c["to_rank"]) for c in evidence["comparisons"]] == [(400, 300), (300, 200)]
    assert all(c["consecutive"] for c in evidence["comparisons"])
    assert evidence["spans_gap"] is False
    assert evidence["streak_adjacent_valid"] == 3 and evidence["consecutive_streak"] == 2


# ────────────── PR #32 审核修复：重叠段位不丢位置（P2） ──────────────


def test_overlapping_bands_keep_every_matched_position_unit():
    """段位阈值重叠（临界 400–500、薄弱 ≥450）：第 480 名同时命中两个段位。
    两条位置事实的事件、指标、窗口、来源完全相同——事实码进去重键后都保留；
    薄弱段位置仍是历史口径「综合风险型」的一个风险面。"""
    from app.diagnosis import types as diagnosis_types

    features = {
        "person_id": 7,
        "data_quality": {"valid_exam_count": 4, "notes": []},
        "indicators": {
            "current_level": {
                "exam_name": "合成四测", "exam_key": "合成四测",
                "main3": {
                    "rank": 480, "percentile": 0.48, "basis": "school", "missing_reason": None,
                    "rank_column": "xueji_rank", "rank_column_label": "学籍排名",
                },
                "subjects": [],
                "bands": {"high_score": False, "critical": True, "weak": True},
                "band_thresholds": {
                    "high_score_max": 80, "critical_min": 400, "critical_max": 500, "weak_min": 450,
                },
            },
            "trend": {
                "status": "ok", "adjacent_changes": [], "last_change": None,
                "streak": {"kind": None, "count": 0},
                "consecutive_streak": {"kind": None, "count": 0},
            },
            "stability": {"label": "数据不足"},
            "imbalance": {},
            "homework_behavior": {"missing_30d": 3, "current_streak_days": 0},
        },
    }
    body = diagnosis_types.classify_student(features)
    positions = [f for f in body["facts"] if f["kind"] == "position"]
    assert [f["code"] for f in positions] == ["position_critical", "position_weak"]
    assert [f["evidence"]["band"] for f in positions] == ["critical", "weak"]
    assert len({f["key"] for f in body["facts"]}) == len(body["facts"])
    assert "综合风险型" in body["legacy_types"]  # 薄弱段位置 + 作业事实 = 两个风险面
    assert "综合风险型" not in body["secondary_tags"]


def test_overlapping_bands_keep_every_matched_position(client, a5_seed, db_session):
    """端到端：AnalysisConfig 设成临界 400–500、薄弱 ≥450（既有配置允许重叠），
    第 480 名同时落两个段位；关注回看按「多项风险（历史口径）」仍能筛到该生。"""
    from app.db.models import AnalysisConfig

    db_session.add(AnalysisConfig(id=1, high_score_max=80, critical_min=400, critical_max=500, weak_min=450))
    db_session.commit()
    try:
        body = _types(client, a5_seed, "秦A巳")
        assert _codes(body) == ["position_critical", "position_weak", "sustained_decline"]
        assert {"临界下滑型", "综合风险型"} <= set(body["legacy_types"])
        outcome = client.get(f"{API}/homeroom/diagnosis/research/focus/outcome", params={
            "cohort": "current-focus:综合风险型", "from_exam": E3, "to_exam": E4,
            "academic_year_id": a5_seed.seed.ay_id, "metric": "total:主三门"})
        assert outcome.status_code == 200, outcome.text
        assert a5_seed.ids["秦A巳"] in {r["person_id"] for r in outcome.json()["students"]} | {
            r["person_id"] for r in outcome.json()["excluded_students"]}
    finally:
        db_session.query(AnalysisConfig).filter(AnalysisConfig.id == 1).delete()
        db_session.commit()
    # 恢复出厂段位（薄弱 ≥501）后薄弱段不再命中，位置事实只剩临界段
    assert _codes(_types(client, a5_seed, "秦A巳")) == ["position_critical", "sustained_decline"]
