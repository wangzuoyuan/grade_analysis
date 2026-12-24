"""P2-C2 教师行动首页测试（契约 docs/diagnosis-roadmap/p2-contracts.md §3/§6）。

在 tests/v1/conftest.py 合成样本（v1_seed）之上 ORM 直种行动首页场景：
- 排序（A5 / #7 改造，取代旧的类型优先级排序）：按可查证证据——理由条数
  多者在前，再按最近名次变化幅度 |rank_change|；理由是事实句（一条下降
  事实 + 作业事实并列），不出现类型标签与「综合风险型」；
- 摘要同源：priority/types/sections 全部由 B1 class_features + B2
  classify_student 派生（与单生 features/types 端点逐字段一致），本模块
  断言理由中的数字 = B1 端点输出值（不另算第二口径）；
- follow_ups 统一查询（#6）：兼容仅旧文本提醒、仅结构化干预与两者并存，
  按记录 ID 去重并输出普通提醒/干预/子目标/实际人数计数单位；未设 review_date
  的空日期记录归入 undated_n，不再回落档案日期冒充到期；
- 缺失纪律：数据不足且无作业风险的学生不进优先关注（不凑数）；教学域
  无总分/名次 → 结构计数如实为 0；T8 无作业无档案 → 全零空态；
- 服务层学年错配 422；显式未知学年 404。
样本全部合成（秦庚/秦恒/秦辛/秦午/秦未/秦申 及 v1_seed 既有秦甲/秦乙/秦丙；
教学域沿用 甲·T/丁·T/戊·T/己·T）。
"""

import json
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

API = "/api/v1"

EXAM_MID = "2025期中"  # v1_seed 原有（2025-11-06）
EXAM_YIMO = "2026一模"  # 本模块补种（today-40）
EXAM_ERMO = "2026二模"  # 本模块补种（today-10）


@pytest.fixture(scope="module")
def p2c2_seed(v1_seed):
    """在 v1_seed 基础上补种行动首页场景（ORM 直种，不走导入链路）。

    班主任域 H6 新增六名合成学生，各自定向命中 B2 规则（阈值语义在 B2，
    本处只构造满足其输入的 B1 字段）：
    - 秦庚：薄弱段（560≥501）+ 作业风险（30 天缺交 3）→ 命中 ≥2 风险面
      （综合风险型次标签）；另 direction=退步/streak=1 → 短期下滑主类型。
      排序键 = 综合风险（最优先）。
    - 秦恒：名次 100→150→210 连退 2 次 → 持续下滑主类型（非临界段）。
    - 秦辛：临界段（460∈[400,500]）+ 退步、streak=1 → 短期下滑主类型 +
      临界下滑次标签；排序键 = 临界下滑。
    - 秦午：退步 streak=1（短期下滑主）+ 作业风险（30 天缺交 4）次标签；
      排序键 = 作业风险；evidence 2 条、|rank_change|=30。
    - 秦未：仅 1 场（insufficient_data）+ 作业风险次标签；排序键 = 作业
      风险；evidence 2 条、无名次变化（幅度 0）→ 同级排在秦午之后。
    - 秦申：120→70 进步（improving 样本）、高分段但稳定性数据不足 →
      无任何类型命中，不进优先关注。
    作业（H6 数学线，缺行=默认已交）：庚 d1..d3 缺、午 d1..d4 缺、
    未 d1..d3 缺，其余成员无例外行。
    档案：庚 d20 未关闭 + d40 已关闭；午 d0（今日）未关闭；未 d2 未关闭
    + d1 已关闭（本周已关闭不进 due_this_week）。
    """
    from app.db import workspace_models as wm
    from app.db.models import DiagnosisThresholdConfig, SessionLocal

    s = v1_seed
    db = SessionLocal()
    # 本模块的行动优先级样本按历史 20 名阈值设计，验证自定义值可贯穿 B1/B2/C2。
    db.add(DiagnosisThresholdConfig(id=1, direction_rank_change=20, streak_rank_change=20))
    db.flush()
    today = date.today()

    def d(days_ago: int) -> date:
        return today - timedelta(days=days_ago)

    def fact(domain, ay_id, cls_id, ident_id, exam, exam_date, subject=None,
             total_type=None, score=None, pct=None, xueji=None, grade_rank=None):
        f = wm.ScoreFact()
        f.data_domain = domain
        f.academic_year_id = ay_id
        f.exam_name = exam
        f.exam_date = exam_date
        f.class_ref_id = cls_id
        f.identity_id = ident_id
        f.subject = subject
        f.total_type = total_type
        f.score = score
        f.grade_percentile = pct
        f.xueji_rank = xueji
        f.grade_rank = grade_rank
        f.source = "p2-c2-test"
        db.add(f)
        return f

    def main3(ident, exam, exam_date, rank, pct):
        fact("homeroom", s.ay_id, s.h6_id, ident, exam, exam_date, None, "主三门",
             200.0, pct=pct, xueji=rank, grade_rank=rank + 5)

    def student(name, seat):
        ident = wm.WsStudentIdentity(data_domain="homeroom", display_name=name)
        db.add(ident)
        db.flush()
        db.add(wm.Enrollment(
            admin_class_id=s.h6_id, identity_id=ident.id, status="active",
            valid_from=date(2025, 9, 1), seat_no=seat,
        ))
        return ident.id

    geng = student("秦庚", 6)
    heng = student("秦恒", 7)
    xin = student("秦辛", 8)
    wu = student("秦午", 9)
    wei = student("秦未", 10)
    shen = student("秦申", 11)

    # 秦庚：薄弱段 + 作业风险 → 综合风险面 ×2；近期退步未成连击
    main3(geng, EXAM_YIMO, d(40), 520, 0.70)
    main3(geng, EXAM_ERMO, d(10), 560, 0.74)
    # 秦恒：连续退步 2 次（100→150→210）
    main3(heng, EXAM_MID, date(2025, 11, 6), 100, 0.10)
    main3(heng, EXAM_YIMO, d(40), 150, 0.16)
    main3(heng, EXAM_ERMO, d(10), 210, 0.22)
    # 秦辛：临界段 + 退步 streak=1 → 临界下滑次标签
    main3(xin, EXAM_MID, date(2025, 11, 6), 420, 0.62)
    main3(xin, EXAM_YIMO, d(40), 410, 0.60)
    main3(xin, EXAM_ERMO, d(10), 460, 0.66)
    # 秦午：短期下滑 + 作业风险（次标签，排序键）
    main3(wu, EXAM_MID, date(2025, 11, 6), 300, 0.48)
    main3(wu, EXAM_ERMO, d(10), 330, 0.52)
    # 秦未：insufficient（仅 1 场）+ 作业风险次标签
    main3(wei, EXAM_ERMO, d(10), 300, 0.48)
    # 秦申：进步 + 高分段（稳定性数据不足 → 无类型命中）
    main3(shen, EXAM_MID, date(2025, 11, 6), 120, 0.14)
    main3(shen, EXAM_ERMO, d(10), 70, 0.08)

    # ── 作业（H6 数学线）：缺行=默认已交 ──
    expected_h6 = list(s.h_person_ids) + [geng, heng, xin, wu, wei, shen]

    def assignment(on_date, token):
        db.add(wm.HomeworkAssignment(
            data_domain="homeroom", class_ref_id=s.h6_id, academic_year_id=s.ay_id,
            subject="数学", homework_type="练习册", assigned_date=on_date,
            batch_token=token, expected_members_json=json.dumps(expected_h6),
            status="active",
        ))

    for i in (1, 2, 3, 4):
        assignment(d(i), f"p2c2-m{i}")
    db.flush()
    rows = (
        db.query(wm.HomeworkAssignment)
        .filter(wm.HomeworkAssignment.batch_token.like("p2c2-m%"))
        .all()
    )
    by_day = {row.assigned_date: row for row in rows}
    for pid in (geng, wei):  # d1..d3 缺（d4 无行=默认已交 → 连缺 3 天）
        for i in (1, 2, 3):
            db.add(wm.HomeworkSubmission(
                assignment_id=by_day[d(i)].id, person_id=pid, submission_status="missing",
            ))
    for i in (1, 2, 3, 4):  # 午：d1..d4 连缺 4 天
        db.add(wm.HomeworkSubmission(
            assignment_id=by_day[d(i)].id, person_id=wu, submission_status="missing",
        ))

    # ── 档案（homeroom 域，follow_up 既有字段） ──
    def note(pid, on_date, category, content, follow_up=None, done=0):
        db.add(wm.WsStudentNote(
            data_domain="homeroom", person_id=pid, date=on_date,
            category=category, content=content, follow_up=follow_up,
            follow_up_done=done, source=None,
        ))

    note(geng, d(20), "谈话", "作业连续缺交，已谈", follow_up="每周检查作业本", done=0)
    note(geng, d(40), "家访", "暑期状态回访", follow_up="已电话确认", done=1)
    note(wu, d(0), "谈话", "今晨未交作业", follow_up="明早补交数学", done=0)
    note(wei, d(2), "谈话", "三科作业均拖欠", follow_up="本周补齐", done=0)
    note(wei, d(1), "谈话", "数学已补", follow_up="当日完成", done=1)

    # ── 教学（T6 物理）：甲·T 连缺 2 天 + 1 条本周未关闭跟进 ──
    expected_t6 = list(s.t6_person_ids)
    for i in (1, 2):
        db.add(wm.HomeworkAssignment(
            data_domain="teaching", class_ref_id=s.t6_id, academic_year_id=s.ay_id,
            subject="物理", homework_type="练习册", assigned_date=d(i),
            batch_token=f"p2c2-t6-p{i}", expected_members_json=json.dumps(expected_t6),
            status="active",
        ))
    db.flush()
    t6_rows = {
        row.batch_token: row
        for row in db.query(wm.HomeworkAssignment)
        .filter(wm.HomeworkAssignment.batch_token.like("p2c2-t6-p%"))
        .all()
    }
    for i in (1, 2):
        db.add(wm.HomeworkSubmission(
            assignment_id=t6_rows[f"p2c2-t6-p{i}"].id, person_id=s.jia_t_id,
            submission_status="missing",
        ))
    db.add(wm.WsStudentNote(
        data_domain="teaching", person_id=s.jia_t_id, date=d(3), category="谈话",
        content="物理作业连缺", follow_up="当面提醒", follow_up_done=0, source=None,
    ))

    db.commit()
    yield SimpleNamespace(
        seed=s,
        geng_id=geng,
        heng_id=heng,
        xin_id=xin,
        wu_id=wu,
        wei_id=wei,
        shen_id=shen,
        today=today,
    )
    db.close()


def _get(client, path, **params):
    return client.get(f"{API}{path}", params=params)


# ────────────── 响应形状与优先关注排序 ──────────────


def test_action_summary_shape_and_priority_order(client, p2c2_seed):
    """契约 §3 形状 + A5 / #7 排序：不再按类型优先级（综合风险 > … 已取消），
    改按可查证证据——理由条数多者在前、再按最近变化幅度、person_id 兜底。
    理由是事实句：一条下降事实 + 作业事实并列。"""
    s = p2c2_seed.seed
    resp = _get(client, "/homeroom/diagnosis/action-summary", academic_year_id=s.ay_id)
    assert resp.status_code == 200, resp.text
    body = resp.json()

    assert set(body) == {"calc_version", "as_of", "rules_version", "thresholds",
                         "priority_persons", "class_types", "sections"}
    assert body["calc_version"] == "p2-v1"
    assert body["rules_version"] == "facts-v1"
    assert body["thresholds"]["trend_streak_rank_change"] == 20  # 本模块配置的自定义连击阈值
    assert body["as_of"] == p2c2_seed.today.isoformat()
    assert set(body["sections"]) == {"trend_changes", "structure", "homework", "follow_ups"}

    persons = body["priority_persons"]
    # 秦庚(下降+作业×2, 幅度40) > 秦午(下降+作业×2, 30) > 秦未(作业×2, 0)
    # > 秦恒(持续下降, 60) > 秦辛(短期下降, 50)
    assert [p["person_id"] for p in persons] == [
        p2c2_seed.geng_id, p2c2_seed.wu_id, p2c2_seed.wei_id,
        p2c2_seed.heng_id, p2c2_seed.xin_id,
    ]
    for entry in persons:
        # name 为契约形状的追加键（前端「姓名+理由+直达学生页」所需）；
        # fact_codes / rules_version 为 A5 追加键（事实回看）
        assert set(entry) == {"person_id", "name", "reasons", "fact_codes", "evidence_ref"}
        assert entry["evidence_ref"] == {"types": True, "features": True}
        assert entry["reasons"], "每条优先关注必须有理由（可追溯）"
        assert all("型" not in reason for reason in entry["reasons"]), "理由是事实句，不是类型标签"

    by_id = {p["person_id"]: p for p in persons}
    assert by_id[p2c2_seed.geng_id]["name"] == "秦庚"
    assert by_id[p2c2_seed.geng_id]["reasons"] == [
        "最近一次相邻有效比较主三门名次下降 40 名（520→560）",
        "近 30 天缺交 3 次", "当前连续缺交 3 天",
    ]
    assert by_id[p2c2_seed.geng_id]["fact_codes"] == [
        "short_term_decline", "homework_missing_30d", "homework_streak",
    ]
    assert by_id[p2c2_seed.heng_id]["reasons"] == [
        "连续 2 场相邻考试主三门名次下降（100→150→210，每次下降 ≥20 名）",
    ]
    # 临界 + 下降：只有一条下降事实（位置事实不是优先关注理由）
    assert by_id[p2c2_seed.xin_id]["reasons"] == [
        "最近一次相邻有效比较主三门名次下降 50 名（410→460）",
    ]
    # 秦午：期中→二模之间隔着「一模」（本人整场无行）——相邻有效比较而非连续考试
    assert by_id[p2c2_seed.wu_id]["reasons"] == [
        "最近一次相邻有效比较主三门名次下降 30 名（300→330），"
        "其中 1 次之间隔着该生无有效名次的考试（缺考、未导入或名次不可得），不构成连续场次",
        "近 30 天缺交 4 次", "当前连续缺交 4 天",
    ]
    assert by_id[p2c2_seed.wei_id]["reasons"] == ["近 30 天缺交 3 次", "当前连续缺交 3 天"]
    # 数据不足且无作业事实的学生（秦甲/乙/丙/申）不进优先关注
    assert p2c2_seed.shen_id not in by_id
    assert s.jia_h_id not in by_id


def test_action_summary_sections(client, p2c2_seed):
    """四段摘要：趋势/结构/作业/待办（B1 输出的直接计数）。"""
    s = p2c2_seed.seed
    body = _get(client, "/homeroom/diagnosis/action-summary",
                academic_year_id=s.ay_id).json()
    sections = body["sections"]

    # 趋势：秦申 进步；庚/恒/辛/午 退步；甲乙丙/未 数据不足（不进桶）
    assert sections["trend_changes"] == {"improving_n": 1, "declining_n": 4}
    # 结构：最近一场段位——秦申 高分段(70)、秦辛 临界(460)、秦庚 薄弱(560)
    assert sections["structure"] == {
        "band_counts": {"high_score": 1, "critical": 1, "weak": 1}
    }
    # 作业：庚/午/未 三人命中作业风险型（B2 判定）；缺交合计 3+4+3
    assert sections["homework"] == {"risk_n": 3, "missing_30d_total": 10, "stats_excluded_n": 0}
    # 待办：未关闭 庚1+午1+未1=3（均为仅旧文本且未设 review_date 的空日期提醒，
    # 绝不回落档案日期伪造到期），已关闭两条计入 closed_n=2
    follow = sections["follow_ups"]
    assert follow["open_n"] == 3
    assert follow["closed_n"] == 2
    assert follow["total_n"] == 5
    assert follow["due_n"] == 0
    assert follow["undated_n"] == 3
    assert follow["due_this_week"] == 0
    assert follow["units"]["reminders"]["open_n"] == 3
    assert follow["units"]["interventions"]["open_n"] == 0
    assert follow["units"]["persons"]["open_n"] == 3


def test_action_summary_homogeneous_with_b1_b2(client, p2c2_seed):
    """同源红线：理由数字 = B1 单生 features 端点输出；事实 = B2 types 端点
    判定（摘要绝不另算第二口径）。"""
    s = p2c2_seed.seed
    body = _get(client, "/homeroom/diagnosis/action-summary",
                academic_year_id=s.ay_id).json()
    geng = next(
        p for p in body["priority_persons"] if p["person_id"] == p2c2_seed.geng_id
    )

    features = _get(client, "/homeroom/diagnosis/features",
                    person_id=p2c2_seed.geng_id, academic_year_id=s.ay_id).json()
    hw = features["indicators"]["homework_behavior"]
    assert hw["missing_30d"] == 3
    assert hw["current_streak_days"] == 3
    assert "近 30 天缺交 3 次" in geng["reasons"]
    assert "当前连续缺交 3 天" in geng["reasons"]
    # 薄弱段出自同一 features 输出（结构计数的依据）；它是位置事实，不是优先关注理由
    assert features["indicators"]["current_level"]["bands"]["weak"] is True
    assert "position_weak" not in geng["fact_codes"]

    types = _get(client, "/homeroom/diagnosis/types",
                 person_id=p2c2_seed.geng_id, academic_year_id=s.ay_id).json()
    class_types = {row["person_id"]: row["types"] for row in body["class_types"]}
    assert len(class_types) == len(body["class_types"])
    assert class_types[p2c2_seed.geng_id] == types
    # A5 / #7：薄弱段 + 短期下降 + 作业不再自动升级为「综合风险型」标签；
    # 位置、变化、作业是三条并列事实
    assert [f["code"] for f in types["facts"]] == [
        "position_weak", "short_term_decline", "homework_missing_30d", "homework_streak",
    ]
    assert "综合风险型" not in [types["main_type"], *types["secondary_tags"]]
    assert all("综合风险" not in reason for reason in geng["reasons"])
    assert types["rules_version"] == body["rules_version"]


# ────────────── 作用域隔离与空态 ──────────────


def test_teaching_domain_summary(client, p2c2_seed):
    """教学域：仅任教学科——无总分/名次 → 结构/趋势计数如实全 0 并标注
    not_computable（2026-10-18 修复 12.2：口径不适用 ≠ 「无人进退步/无临界」，
    额外携带 status/missing_reason 增量键）；作业风险与待办仍按本域口径
    输出（甲·T 连缺 2 天 + 本周未关闭跟进）。"""
    s = p2c2_seed.seed
    resp = _get(client, "/teaching/diagnosis/action-summary", academic_year_id=s.ay_id)
    assert resp.status_code == 200, resp.text
    body = resp.json()

    assert body["calc_version"] == "p2-v1"
    assert body["sections"]["structure"] == {
        "band_counts": {"high_score": 0, "critical": 0, "weak": 0},
        "status": "not_computable",
        "missing_reason": "teaching_no_total",
    }
    assert body["sections"]["trend_changes"] == {
        "improving_n": 0, "declining_n": 0,
        "status": "not_computable",
        "missing_reason": "teaching_no_total",
    }
    assert body["sections"]["homework"] == {"risk_n": 1, "missing_30d_total": 2, "stats_excluded_n": 0}
    t_follow = body["sections"]["follow_ups"]
    assert t_follow["open_n"] == 1
    assert t_follow["undated_n"] == 1
    assert t_follow["due_n"] == 0
    assert t_follow["due_this_week"] == 0
    assert t_follow["units"]["reminders"]["open_n"] == 1
    assert t_follow["units"]["persons"]["open_n"] == 1

    persons = body["priority_persons"]
    assert [p["person_id"] for p in persons] == [s.jia_t_id]
    assert persons[0]["name"] == "秦甲·T"
    assert persons[0]["reasons"] == ["当前连续缺交 2 天"]  # 30 天缺交 2 < 3 → 只报连缺
    assert persons[0]["fact_codes"] == ["homework_streak"]
    assert persons[0]["evidence_ref"] == {"types": True, "features": True}


def test_teaching_empty_scope_all_zero(client, p2c2_seed):
    """T8（戊·T/己·T）：无作业无档案无类型命中 → 优先关注空、四摘要全零
    （空态如实输出 0/空列表，不编造）；教学域结构/趋势另标注口径不可计算。"""
    s = p2c2_seed.seed
    resp = _get(client, "/teaching/diagnosis/action-summary",
                teaching_class_id=s.t8_id, academic_year_id=s.ay_id)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["priority_persons"] == []
    assert body["sections"]["trend_changes"] == {
        "improving_n": 0, "declining_n": 0,
        "status": "not_computable", "missing_reason": "teaching_no_total",
    }
    assert body["sections"]["structure"] == {
        "band_counts": {"high_score": 0, "critical": 0, "weak": 0},
        "status": "not_computable", "missing_reason": "teaching_no_total",
    }
    assert body["sections"]["homework"] == {
        "risk_n": 0, "missing_30d_total": 0, "stats_excluded_n": 0,
    }
    empty_follow = body["sections"]["follow_ups"]
    assert empty_follow["total_n"] == 0
    assert empty_follow["open_n"] == 0
    assert empty_follow["due_n"] == 0
    assert empty_follow["due_this_week"] == 0
    assert empty_follow["units"]["persons"]["open_n"] == 0


def test_scope_guards(client, p2c2_seed):
    """显式未知学年 404；服务层学年错配 422（InvalidScopeParam）。"""
    s = p2c2_seed.seed
    assert _get(client, "/homeroom/diagnosis/action-summary",
                academic_year_id=999999).status_code == 404
    assert _get(client, "/teaching/diagnosis/action-summary",
                academic_year_id=999999).status_code == 404

    from app.core.context import resolve_workspace_context
    from app.core.errors import InvalidScopeParam
    from app.db.models import SessionLocal
    from app.diagnosis.action import action_summary

    db = SessionLocal()
    try:
        ctx = resolve_workspace_context(db, 1, "homeroom", {"academic_year_id": s.ay_id})
        with pytest.raises(InvalidScopeParam):
            action_summary(db, ctx, 999999)
        # 服务函数与端点同源：同一 ctx 直调输出与 HTTP 响应逐字段一致
        http = _get(client, "/homeroom/diagnosis/action-summary",
                    academic_year_id=s.ay_id).json()
        assert action_summary(db, ctx, s.ay_id) == http
    finally:
        db.close()
