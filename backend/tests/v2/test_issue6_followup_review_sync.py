"""Issue #6 [A4] 统一到期复查和未关闭跟进查询的自动化回归测试。

使用完全独立的合成数据库与虚拟学生，逐条覆盖 Issue #6 全部验收条件：
1. 合成 6 条记录，其中 5 条已到期未关闭（3 条有结果、2 条暂不可评），1 条已关闭；
   验证首页 action-summary 与复查页 follow-ups?filter=due 返回完全一致的计数与同样 5 个 ID；
2. 计数单位与去重：普通提醒、干预记录、子目标与实际人数严格分开；
   单条记录多目标不放大记录总数，旧文本与结构化并存不双计，同人两条记录同时保留；
3. 日期边界、时区与独立回顾：今天、已逾期、未来 7 天（含边界第 7 天与第 8 天排除）、
   过去 7 天到期独立回顾（不与主排期重复合计）、空日期（绝不伪造到期）、时区切换；
4. 结案关闭、重新打开、部分子目标关闭后首页与复查页同步刷新；
5. 切换班级（教学班 T6/T8、行政班 H6/H9 隔离）与双域/跨学科严格隔离。
"""

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

API = "/api/v1"


@pytest.fixture
def issue6_world(isolated_module_schema):
    """每用例独立事务清空重种合成世界，确保用例间零污染。"""
    from app.db import workspace_models as wm
    from app.db.models import Base, HomeworkSetting, SessionLocal, Teacher, engine

    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)

    db = SessionLocal()
    today = date.today()
    db.merge(Teacher(id=1, name="合成测试教师", target_class_high1=6))
    db.merge(HomeworkSetting(key="active_grade", value="1"))

    ay = wm.AcademicYear(
        name="2026-2027",
        start_date=today - timedelta(days=120),
        end_date=today + timedelta(days=200),
    )
    db.add(ay)
    db.flush()

    h6 = wm.AdministrativeClass(academic_year_id=ay.id, grade=1, class_num=6, label="高一6班·合成")
    h9 = wm.AdministrativeClass(academic_year_id=ay.id, grade=1, class_num=9, label="高一9班·合成")
    t6 = wm.TeachingClass(academic_year_id=ay.id, grade=1, subject="物理", label="高一6班物理·合成")
    t8 = wm.TeachingClass(academic_year_id=ay.id, grade=1, subject="物理", label="高一8班物理·合成")
    db.add_all([h6, h9, t6, t8])
    db.flush()

    def make_h_student(name: str, seat: int, cls_obj=h6) -> int:
        ident = wm.WsStudentIdentity(data_domain="homeroom", display_name=name)
        db.add(ident)
        db.flush()
        db.add(
            wm.Enrollment(
                admin_class_id=cls_obj.id,
                identity_id=ident.id,
                status="active",
                valid_from=ay.start_date,
                seat_no=seat,
            )
        )
        return ident.id

    def make_t_student(name: str, cls_obj) -> int:
        ident = wm.WsStudentIdentity(data_domain="teaching", display_name=name)
        db.add(ident)
        db.flush()
        db.add(
            wm.TeachingClassMember(
                teaching_class_id=cls_obj.id,
                identity_id=ident.id,
                valid_from=ay.start_date,
            )
        )
        return ident.id

    s1 = make_h_student("合成甲", 1)
    s2 = make_h_student("合成乙", 2)
    s3 = make_h_student("合成丙", 3)
    s4 = make_h_student("合成丁", 4)
    s5 = make_h_student("合成戊", 5)
    s6 = make_h_student("合成己", 6)
    other_h9 = make_h_student("合成他班庚", 1, cls_obj=h9)

    t6_a = make_t_student("教学甲·T6", t6)
    t8_b = make_t_student("教学乙·T8", t8)

    exam_base_day = today - timedelta(days=30)
    exam_post_day = today - timedelta(days=5)

    def add_h_scores(pid: int, base_rank: int, post_rank: int | None, base_math: float, post_math: float | None):
        db.add(
            wm.ScoreFact(
                data_domain="homeroom",
                academic_year_id=ay.id,
                exam_name="合成基线考",
                exam_date=exam_base_day,
                class_ref_id=h6.id,
                identity_id=pid,
                total_type="主三门",
                score=240.0,
                xueji_rank=base_rank,
                grade_percentile=0.45,
                source="issue6-test",
            )
        )
        db.add(
            wm.ScoreFact(
                data_domain="homeroom",
                academic_year_id=ay.id,
                exam_name="合成基线考",
                exam_date=exam_base_day,
                class_ref_id=h6.id,
                identity_id=pid,
                subject="数学",
                score=78.0,
                grade_percentile=base_math,
                source="issue6-test",
            )
        )
        db.add(
            wm.ScoreFact(
                data_domain="homeroom",
                academic_year_id=ay.id,
                exam_name="合成复查考",
                exam_date=exam_post_day,
                class_ref_id=h6.id,
                identity_id=pid,
                total_type="主三门",
                score=260.0 if post_rank is not None else None,
                xueji_rank=post_rank,
                grade_percentile=0.35 if post_rank is not None else None,
                source="issue6-test",
            )
        )
        db.add(
            wm.ScoreFact(
                data_domain="homeroom",
                academic_year_id=ay.id,
                exam_name="合成复查考",
                exam_date=exam_post_day,
                class_ref_id=h6.id,
                identity_id=pid,
                subject="数学",
                score=86.0 if post_math is not None else None,
                grade_percentile=post_math,
                source="issue6-test",
            )
        )

    # s1/s2/s3/s6 有完整前后测成绩；s4 复查考缺考（score=None）；s5 无后续成绩（用于普通提醒）
    add_h_scores(s1, 220, 180, 0.60, 0.42)
    add_h_scores(s2, 260, 210, 0.65, 0.50)
    add_h_scores(s3, 300, 250, 0.70, 0.55)
    add_h_scores(s4, 280, None, 0.68, None)
    add_h_scores(s6, 150, 120, 0.30, 0.22)

    # 教学域 T6 / T8 物理成绩
    for cls_obj, pid, base_p, post_p in ((t6, t6_a, 0.55, 0.38), (t8, t8_b, 0.62, None)):
        db.add(
            wm.ScoreFact(
                data_domain="teaching",
                academic_year_id=ay.id,
                exam_name="教学基线考",
                exam_date=exam_base_day,
                class_ref_id=cls_obj.id,
                identity_id=pid,
                subject="物理",
                score=75.0,
                grade_percentile=base_p,
                source="issue6-test",
            )
        )
        db.add(
            wm.ScoreFact(
                data_domain="teaching",
                academic_year_id=ay.id,
                exam_name="教学复查考",
                exam_date=exam_post_day,
                class_ref_id=cls_obj.id,
                identity_id=pid,
                subject="物理",
                score=85.0 if post_p is not None else None,
                grade_percentile=post_p,
                source="issue6-test",
            )
        )

    db.commit()
    world = SimpleNamespace(
        db=db,
        today=today,
        ay_id=ay.id,
        h6_id=h6.id,
        h9_id=h9.id,
        t6_id=t6.id,
        t8_id=t8.id,
        s1=s1,
        s2=s2,
        s3=s3,
        s4=s4,
        s5=s5,
        s6=s6,
        other_h9=other_h9,
        t6_a=t6_a,
        t8_b=t8_b,
        exam_base_day=exam_base_day,
        exam_post_day=exam_post_day,
    )
    yield world
    db.close()


def test_six_records_five_due_three_ready_two_pending_homepage_matches_review_ids(
    client, issue6_world
):
    """验收项 1：合成 6 条记录，其中 5 条已到期未关闭（3 有结果、2 暂不可评），
    首页计数与复查页 ?filter=due 直达同样 5 个 ID（含仅结构化无 follow_up 文本）。"""
    from app.db import workspace_models as wm

    w = issue6_world
    db = w.db
    start_day = w.today - timedelta(days=20)
    base_rank = lambda val: {
        "metric": "total:主三门",
        "unit": "rank",
        "value": val,
        "exam_name": "合成基线考",
        "exam_date": w.exam_base_day.isoformat(),
        "source": "auto",
    }

    # 1) 仅结构化（follow_up=None，复现旧首页显示 0 条的核心 bug），逾期 2 天，有结果
    r1 = wm.WsStudentNote(
        data_domain="homeroom",
        person_id=w.s1,
        date=start_day,
        category="谈话",
        content="结构化跟进1",
        problem="主三门名次偏低",
        measures="错题面批",
        follow_up=None,
        follow_up_done=0,
        target_metric="total:主三门",
        baseline_value=base_rank(220),
        start_date=start_day,
        review_date=w.today - timedelta(days=2),
        status="open",
    )
    # 2) 仅结构化（follow_up=None），今天到期，有结果
    r2 = wm.WsStudentNote(
        data_domain="homeroom",
        person_id=w.s2,
        date=start_day,
        category="谈话",
        content="结构化跟进2",
        problem="数学偏科",
        measures="每日一题",
        follow_up=None,
        follow_up_done=0,
        target_metric="subject:数学",
        baseline_value={
            "metric": "subject:数学",
            "unit": "percentile",
            "value": 0.65,
            "exam_name": "合成基线考",
            "exam_date": w.exam_base_day.isoformat(),
            "source": "auto",
        },
        start_date=start_day,
        review_date=w.today,
        status="open",
    )
    # 3) 结构化 + 旧文本并存（hybrid），逾期 1 天，有结果（绝不双计）
    r3 = wm.WsStudentNote(
        data_domain="homeroom",
        person_id=w.s3,
        date=start_day,
        category="谈话",
        content="并存跟进3",
        problem="综合波动",
        measures="周测复盘",
        follow_up="复查：核对周测",
        follow_up_done=0,
        target_metric="total:主三门",
        baseline_value=base_rank(300),
        start_date=start_day,
        review_date=w.today - timedelta(days=1),
        status="open",
    )
    # 4) 仅结构化（follow_up=None），逾期 3 天，复查考缺考 → 暂不可评
    r4 = wm.WsStudentNote(
        data_domain="homeroom",
        person_id=w.s4,
        date=start_day,
        category="谈话",
        content="缺考待评4",
        problem="名次下滑",
        measures="考前辅导",
        follow_up=None,
        follow_up_done=0,
        target_metric="total:主三门",
        baseline_value=base_rank(280),
        start_date=start_day,
        review_date=w.today - timedelta(days=3),
        status="open",
    )
    # 5) 仅旧文本普通提醒（status=None），逾期 1 天 → 暂不可评（reminder_only）
    r5 = wm.WsStudentNote(
        data_domain="homeroom",
        person_id=w.s5,
        date=start_day,
        category="家长沟通",
        content="电话沟通提醒5",
        follow_up="提醒家长回访作业签字",
        follow_up_done=0,
        review_date=w.today - timedelta(days=1),
        status=None,
    )
    # 6) 已关闭结构化记录（即使 ORM 未同步 follow_up_done=0，也必须按 status=done 判为已关闭）
    r6 = wm.WsStudentNote(
        data_domain="homeroom",
        person_id=w.s6,
        date=start_day,
        category="谈话",
        content="已结案记录6",
        problem="阶段波动",
        measures="已恢复",
        follow_up=None,
        follow_up_done=0,
        target_metric="total:主三门",
        baseline_value=base_rank(150),
        start_date=start_day,
        review_date=w.today - timedelta(days=2),
        status="done",
    )
    db.add_all([r1, r2, r3, r4, r5, r6])
    db.commit()

    scope_params = {"academic_year_id": w.ay_id, "class_id": w.h6_id}
    home = client.get(f"{API}/homeroom/diagnosis/action-summary", params=scope_params)
    assert home.status_code == 200, home.text
    follow = home.json()["sections"]["follow_ups"]

    assert follow["total_n"] == 6
    assert follow["open_n"] == 5
    assert follow["closed_n"] == 1
    assert follow["due_n"] == 5
    assert follow["due_ready_n"] == 3
    assert follow["due_pending_n"] == 2
    assert follow["overdue_n"] == 4
    assert follow["today_n"] == 1
    assert follow["overdue_n"] + follow["today_n"] == follow["due_n"]
    assert follow["due_ready_n"] + follow["due_pending_n"] == follow["due_n"]

    # 复查页用同一筛选参数查询，ID 集合 100% 一致
    due_resp = client.get(
        f"{API}/homeroom/diagnosis/research/follow-ups",
        params={**scope_params, "filter": "due"},
    )
    assert due_resp.status_code == 200, due_resp.text
    due_body = due_resp.json()
    assert due_body["counts"] == {k: v for k, v in follow.items() if k not in ("units", "date_windows")}
    assert due_body["units"] == follow["units"]
    assert {r["id"] for r in due_body["records"]} == {r1.id, r2.id, r3.id, r4.id, r5.id}
    assert due_body["matched_n"] == 5

    ready_resp = client.get(
        f"{API}/homeroom/diagnosis/research/follow-ups",
        params={**scope_params, "filter": "due_ready"},
    ).json()
    assert {r["id"] for r in ready_resp["records"]} == {r1.id, r2.id, r3.id}

    pending_resp = client.get(
        f"{API}/homeroom/diagnosis/research/follow-ups",
        params={**scope_params, "filter": "due_pending"},
    ).json()
    assert {r["id"] for r in pending_resp["records"]} == {r4.id, r5.id}
    by_id = {r["id"]: r for r in pending_resp["records"]}
    assert by_id[r4.id]["contrast"]["reason"] == "no_comparable_exam"
    assert by_id[r5.id]["contrast"]["reason"] == "reminder_only"
    assert by_id[r5.id]["record_kind"] == "reminder"

    closed_resp = client.get(
        f"{API}/homeroom/diagnosis/research/follow-ups",
        params={**scope_params, "filter": "closed"},
    ).json()
    assert {r["id"] for r in closed_resp["records"]} == {r6.id}

    # B1 单生特征也识别仅结构化无旧文本干预
    feat = client.get(
        f"{API}/homeroom/diagnosis/features",
        params={"person_id": w.s1, "academic_year_id": w.ay_id},
    ).json()
    assert feat["indicators"]["teacher_attention"]["open_follow_ups"] == 1


def test_counting_units_dedup_multi_target_hybrid_and_same_person_two_records(
    client, issue6_world
):
    """验收项 2：一记录多目标不放大总数，旧文本与结构化并存不双计，同人两条记录同时保留，
    并严格排除普通观察记录和系统内部辅助行。"""
    from app.db import workspace_models as wm

    w = issue6_world
    db = w.db
    start_day = w.today - timedelta(days=20)

    # 同人 s1 的第 1 条记录：结构化 + 旧文本并存（hybrid）+ 3 个子目标（1 ready open、1 pending open、1 done）
    multi = wm.WsStudentNote(
        data_domain="homeroom",
        person_id=w.s1,
        date=start_day,
        category="谈话",
        content="多目标并存记录",
        problem="语数与总分联动下滑",
        measures="分科面批",
        follow_up="复查：多目标追踪",
        follow_up_done=0,
        target_metric="total:主三门",
        start_date=start_day,
        review_date=w.today,
        status="open",
    )
    multi.targets = [
        wm.WsInterventionTarget(
            metric="total:主三门",
            baseline_value={
                "metric": "total:主三门",
                "unit": "rank",
                "value": 220,
                "exam_name": "合成基线考",
                "exam_date": w.exam_base_day.isoformat(),
                "source": "auto",
            },
            status="open",
        ),
        wm.WsInterventionTarget(
            metric="subject:语文",
            baseline_value=None,  # 无基线 → pending
            status="open",
        ),
        wm.WsInterventionTarget(
            metric="subject:数学",
            baseline_value={
                "metric": "subject:数学",
                "unit": "percentile",
                "value": 0.60,
                "exam_name": "合成基线考",
                "exam_date": w.exam_base_day.isoformat(),
                "source": "auto",
            },
            status="done",
            closed_at=datetime.utcnow(),
        ),
    ]
    # 同人 s1 的第 2 条记录：仅旧文本普通提醒（应与第 1 条同时保留，实际人数仍为 1 人）
    reminder = wm.WsStudentNote(
        data_domain="homeroom",
        person_id=w.s1,
        date=start_day,
        category="家长沟通",
        content="同人第二条提醒",
        follow_up="周五电话确认作息",
        follow_up_done=0,
        review_date=w.today,
        status=None,
    )
    # 干扰项：普通观察记录（空白 follow_up，status=None）与系统内部行，一律不计
    plain_obs = wm.WsStudentNote(
        data_domain="homeroom",
        person_id=w.s2,
        date=w.today,
        category="观察",
        content="课堂表现积极",
        follow_up="   ",
        follow_up_done=0,
        status=None,
    )
    sys_note = wm.WsStudentNote(
        data_domain="homeroom",
        person_id=w.s2,
        date=w.today,
        category="观察",
        content="系统作业预警解除",
        follow_up="不应进入人工跟进",
        follow_up_done=0,
        status="open",
        source="warning_dismissal:quality:2026",
    )
    db.add_all([multi, reminder, plain_obs, sys_note])
    db.commit()

    params = {"academic_year_id": w.ay_id, "class_id": w.h6_id}
    home = client.get(f"{API}/homeroom/diagnosis/action-summary", params=params).json()
    rev = client.get(f"{API}/homeroom/diagnosis/research/follow-ups", params={**params, "filter": "open"}).json()
    follow = home["sections"]["follow_ups"]

    # 记录总数 = 2（multi 虽有 3 个子目标且带旧文本，只计 1 条；同人两条均保留）
    assert follow["total_n"] == 2
    assert follow["open_n"] == 2
    assert follow["due_n"] == 2
    assert follow["due_ready_n"] == 1
    assert follow["due_pending_n"] == 1
    assert {r["id"] for r in rev["records"]} == {multi.id, reminder.id}

    units = follow["units"]
    assert units["reminders"]["open_n"] == 1
    assert units["interventions"]["open_n"] == 1
    assert units["persons"]["open_n"] == 1  # 同人两条记录 → 实际人数 1 人
    assert units["targets"] == {
        "total_n": 3,
        "open_n": 2,
        "done_n": 1,
        "dismissed_n": 0,
        "ready_n": 1,
        "pending_n": 1,
    }
    multi_rec = next(r for r in rev["records"] if r["id"] == multi.id)
    assert multi_rec["source_mode"] == "hybrid"
    assert multi_rec["record_kind"] == "intervention"
    assert [t["status"] for t in multi_rec["targets"]] == ["open", "open", "done"]


def test_date_boundaries_empty_date_past_7d_standalone_and_timezone(issue6_world, monkeypatch):
    """验收项 3：覆盖今天、逾期、未来第 7 天边界与第 8 天、过去 7 天到期独立回顾、空日期与时区切换。"""
    from app.core.context import resolve_workspace_context
    from app.db import workspace_models as wm
    from app.diagnosis.action import action_summary
    from app.diagnosis.focus import follow_ups

    w = issue6_world
    db = w.db
    ref = date(2026, 10, 7)

    def seed_note(pid, review_day, label, *, legacy_only=False, note_date=date(2026, 9, 15)):
        n = wm.WsStudentNote(
            data_domain="homeroom",
            person_id=pid,
            date=note_date,
            category="谈话",
            content=label,
            problem=None if legacy_only else label,
            follow_up=label if legacy_only else None,
            follow_up_done=0,
            start_date=None if legacy_only else date(2026, 9, 15),
            review_date=review_day,
            status=None if legacy_only else "open",
        )
        db.add(n)
        db.flush()
        return n

    n_old_overdue = seed_note(w.s1, ref - timedelta(days=7), "8天前逾期(2026-09-30)")
    n_past7_edge = seed_note(w.s1, ref - timedelta(days=6), "过去7天边界(2026-10-01)")
    n_yesterday = seed_note(w.s2, ref - timedelta(days=1), "昨天逾期(2026-10-06)")
    n_today = seed_note(w.s3, ref, "今天到期(2026-10-07)")
    n_next1 = seed_note(w.s4, ref + timedelta(days=1), "明天(2026-10-08)")
    n_next7_edge = seed_note(w.s4, ref + timedelta(days=7), "未来第7天边界(2026-10-14)")
    n_next8_out = seed_note(w.s5, ref + timedelta(days=8), "未来第8天出窗(2026-10-15)")
    # 空日期记录的档案日故意设为 ref（今天），验证空 review_date 绝不回落档案日伪造到期
    n_undated_struct = seed_note(w.s5, None, "空日期结构化", note_date=ref)
    n_undated_legacy = seed_note(w.s6, None, "空日期旧文本", legacy_only=True, note_date=ref)
    db.commit()

    ctx = resolve_workspace_context(
        db, 1, "homeroom", {"academic_year_id": w.ay_id, "class_id": w.h6_id, "as_of": ref.isoformat()}
    )
    home = action_summary(db, ctx, w.ay_id)["sections"]["follow_ups"]
    all_rev = follow_ups(db, ctx)

    assert home["open_n"] == 9
    assert home["overdue_n"] == 3  # -7, -6, -1
    assert home["today_n"] == 1    # 0
    assert home["due_n"] == 4      # overdue + today
    assert home["next_7d_n"] == 2  # +1, +7（含第 7 天边界）
    assert home["later_n"] == 1    # +8（排除于未来 7 天）
    assert home["undated_n"] == 2  # 两条空日期，不进入任何到期桶
    assert home["past_7d_due_n"] == 3  # 独立回顾：[10-01, 10-07] = -6, -1, 0（不含 -7 与空日期）

    # 互斥主桶严格相加等于 open_n（过去 7 天到期绝不重复合计）
    assert (
        home["overdue_n"]
        + home["today_n"]
        + home["next_7d_n"]
        + home["later_n"]
        + home["undated_n"]
        == home["open_n"]
    )
    assert home["overdue_n"] + home["today_n"] == home["due_n"]
    assert all_rev["counts"]["past_7d_due_n"] == 3

    expected_by_filter = {
        "overdue": {n_old_overdue.id, n_past7_edge.id, n_yesterday.id},
        "today": {n_today.id},
        "due": {n_old_overdue.id, n_past7_edge.id, n_yesterday.id, n_today.id},
        "next_7d": {n_next1.id, n_next7_edge.id},
        "later": {n_next8_out.id},
        "undated": {n_undated_struct.id, n_undated_legacy.id},
        "past_7d_due": {n_past7_edge.id, n_yesterday.id, n_today.id},
    }
    for fkey, expected_ids in expected_by_filter.items():
        res = follow_ups(db, ctx, filter_key=fkey)
        assert {r["id"] for r in res["records"]} == expected_ids, f"filter={fkey} ID 不一致"

    # 时区边界验证：同一 UTC 时刻 2026-10-06T17:00:00Z
    # UTC 下为 2026-10-06（n_today 为 next_7d），Asia/Shanghai 下为 2026-10-07（n_today 为 today）
    utc_instant = datetime(2026, 10, 6, 17, 0, tzinfo=timezone.utc)
    monkeypatch.setenv("EXAM_TRACKER_TIMEZONE", "UTC")
    ctx_utc = resolve_workspace_context(
        db, 1, "homeroom", {"academic_year_id": w.ay_id, "class_id": w.h6_id, "as_of": utc_instant}
    )
    assert ctx_utc.as_of == date(2026, 10, 6)
    utc_home = action_summary(db, ctx_utc, w.ay_id)["sections"]["follow_ups"]
    utc_today = follow_ups(db, ctx_utc, filter_key="today")
    assert utc_home["today_n"] == 1
    assert {r["id"] for r in utc_today["records"]} == {n_yesterday.id}
    assert utc_home["date_windows"]["timezone"] == "UTC"

    monkeypatch.setenv("EXAM_TRACKER_TIMEZONE", "Asia/Shanghai")
    ctx_sh = resolve_workspace_context(
        db, 1, "homeroom", {"academic_year_id": w.ay_id, "class_id": w.h6_id, "as_of": utc_instant}
    )
    assert ctx_sh.as_of == date(2026, 10, 7)
    sh_home = action_summary(db, ctx_sh, w.ay_id)["sections"]["follow_ups"]
    sh_today = follow_ups(db, ctx_sh, filter_key="today")
    assert sh_home["today_n"] == 1
    assert {r["id"] for r in sh_today["records"]} == {n_today.id}
    assert sh_home["date_windows"]["timezone"] == "Asia/Shanghai"


def test_close_reopen_partial_target_and_class_switching_isolation(client, issue6_world):
    """验收项 3：关闭、重新打开、子目标部分关闭同步刷新；切换教学班与跨域隔离。"""
    from app.db import workspace_models as wm

    w = issue6_world
    db = w.db
    start_day = w.today - timedelta(days=20)

    # 通过真实 API 创建班主任多目标干预 + 普通提醒
    r_inter = client.post(
        f"{API}/homeroom/students/{w.s1}/notes",
        params={"academic_year_id": w.ay_id, "class_id": w.h6_id},
        json={
            "date": start_day.isoformat(),
            "category": "谈话",
            "content": "API创建多目标干预",
            "problem": "两科联动",
            "measures": "分层作业",
            "start_date": start_day.isoformat(),
            "review_date": w.today.isoformat(),
            "targets": [
                {"metric": "total:主三门"},
                {"metric": "subject:语文"},
            ],
        },
    )
    assert r_inter.status_code == 200, r_inter.text
    inter_id = r_inter.json()["id"]

    r_rem = wm.WsStudentNote(
        data_domain="homeroom",
        person_id=w.s2,
        date=start_day,
        category="谈话",
        content="旧文本跟进",
        follow_up="本周找家长沟通",
        follow_up_done=0,
        review_date=w.today,
        status=None,
    )
    # 非绑定行政班 H9 记录：绝不泄露到 H6
    r_h9 = wm.WsStudentNote(
        data_domain="homeroom",
        person_id=w.other_h9,
        date=start_day,
        category="谈话",
        content="他班干预",
        problem="H9问题",
        review_date=w.today,
        status="open",
    )
    # 教学班 T6（物理）与 T8（物理）各自记录 + T6 学生另一学科记录（数学，必须排除）
    r_t6 = wm.WsStudentNote(
        data_domain="teaching",
        person_id=w.t6_a,
        date=start_day,
        category="观察",
        content="T6物理跟进",
        problem="物理波动",
        subject_scope="物理",
        target_metric="subject:物理",
        baseline_value={
            "metric": "subject:物理",
            "unit": "percentile",
            "value": 0.55,
            "exam_name": "教学基线考",
            "exam_date": w.exam_base_day.isoformat(),
            "source": "auto",
        },
        start_date=start_day,
        review_date=w.today,
        status="open",
    )
    r_t6_other_subj = wm.WsStudentNote(
        data_domain="teaching",
        person_id=w.t6_a,
        date=start_day,
        category="观察",
        content="其他学科跟进",
        problem="数学波动",
        subject_scope="数学",
        review_date=w.today,
        status="open",
    )
    r_t8 = wm.WsStudentNote(
        data_domain="teaching",
        person_id=w.t8_b,
        date=start_day,
        category="观察",
        content="T8物理跟进",
        problem="T8待复查",
        subject_scope="物理",
        target_metric="subject:物理",
        baseline_value={
            "metric": "subject:物理",
            "unit": "percentile",
            "value": 0.62,
            "exam_name": "教学基线考",
            "exam_date": w.exam_base_day.isoformat(),
            "source": "auto",
        },
        start_date=start_day,
        review_date=w.today - timedelta(days=1),
        status="open",
    )
    db.add_all([r_rem, r_h9, r_t6, r_t6_other_subj, r_t8])
    db.commit()

    h_params = {"academic_year_id": w.ay_id, "class_id": w.h6_id}

    def h_counts():
        home_f = client.get(f"{API}/homeroom/diagnosis/action-summary", params=h_params).json()["sections"]["follow_ups"]
        rev_due = client.get(f"{API}/homeroom/diagnosis/research/follow-ups", params={**h_params, "filter": "due"}).json()
        return home_f, rev_due

    # 初始：2 条到期（inter ready + rem pending），H9 不泄露
    f0, d0 = h_counts()
    assert (f0["open_n"], f0["due_n"], f0["due_ready_n"], f0["due_pending_n"]) == (2, 2, 1, 1)
    assert {r["id"] for r in d0["records"]} == {inter_id, r_rem.id}

    # 关闭 multi 中已有结果的子目标 total:主三门，仅剩 pending 的 subject:语文 → 仍 2 条到期，但变为 0 ready / 2 pending
    p_part = client.patch(
        f"{API}/homeroom/notes/{inter_id}",
        params=h_params,
        json={"targets": [{"metric": "total:主三门", "status": "done"}, {"metric": "subject:语文", "status": "open"}]},
    )
    assert p_part.status_code == 200, p_part.text
    f1, d1 = h_counts()
    assert (f1["open_n"], f1["due_n"], f1["due_ready_n"], f1["due_pending_n"]) == (2, 2, 0, 2)
    assert f1["units"]["targets"]["done_n"] == 1 and f1["units"]["targets"]["open_n"] == 1
    assert {r["id"] for r in d1["records"]} == {inter_id, r_rem.id}

    # 整条结案关闭 inter → 首页与复查页同步降为 1 条
    p_close = client.patch(f"{API}/homeroom/notes/{inter_id}", params=h_params, json={"status": "done"})
    assert p_close.status_code == 200, p_close.text
    f2, d2 = h_counts()
    assert (f2["open_n"], f2["closed_n"], f2["due_n"]) == (1, 1, 1)
    assert {r["id"] for r in d2["records"]} == {r_rem.id}

    # 关闭旧文本提醒（follow_up_done=1）→ 归零且保持 reminder 身份
    p_rem_close = client.patch(f"{API}/homeroom/notes/{r_rem.id}", params=h_params, json={"follow_up_done": 1})
    assert p_rem_close.status_code == 200, p_rem_close.text
    f3, d3 = h_counts()
    assert (f3["open_n"], f3["closed_n"], f3["due_n"]) == (0, 2, 0)
    assert d3["records"] == []
    assert f3["units"]["reminders"]["closed_n"] == 1

    # 重新打开两条（status=open + follow_up_done=0）→ 首页与复查页同步恢复
    assert client.patch(f"{API}/homeroom/notes/{inter_id}", params=h_params, json={"status": "open"}).status_code == 200
    assert client.patch(f"{API}/homeroom/notes/{r_rem.id}", params=h_params, json={"follow_up_done": 0}).status_code == 200
    f4, d4 = h_counts()
    assert (f4["open_n"], f4["due_n"], f4["due_ready_n"], f4["due_pending_n"]) == (2, 2, 1, 1)
    assert {r["id"] for r in d4["records"]} == {inter_id, r_rem.id}

    # 切换教学班：T6 只见 r_t6（ready），T8 只见 r_t8（pending），全部教学班见两条（不含其他学科与班主任域）
    t6_home = client.get(
        f"{API}/teaching/diagnosis/action-summary",
        params={"academic_year_id": w.ay_id, "teaching_class_id": w.t6_id, "subject": "物理"},
    ).json()["sections"]["follow_ups"]
    t6_rev = client.get(
        f"{API}/teaching/diagnosis/research/follow-ups",
        params={"academic_year_id": w.ay_id, "teaching_class_id": w.t6_id, "subject": "物理", "filter": "due"},
    ).json()
    assert (t6_home["due_n"], t6_home["due_ready_n"], t6_home["due_pending_n"]) == (1, 1, 0)
    assert [r["id"] for r in t6_rev["records"]] == [r_t6.id]

    t8_home = client.get(
        f"{API}/teaching/diagnosis/action-summary",
        params={"academic_year_id": w.ay_id, "teaching_class_id": w.t8_id, "subject": "物理"},
    ).json()["sections"]["follow_ups"]
    t8_rev = client.get(
        f"{API}/teaching/diagnosis/research/follow-ups",
        params={"academic_year_id": w.ay_id, "teaching_class_id": w.t8_id, "subject": "物理", "filter": "due"},
    ).json()
    assert (t8_home["due_n"], t8_home["due_ready_n"], t8_home["due_pending_n"]) == (1, 0, 1)
    assert [r["id"] for r in t8_rev["records"]] == [r_t8.id]

    all_t_rev = client.get(
        f"{API}/teaching/diagnosis/research/follow-ups",
        params={"academic_year_id": w.ay_id, "subject": "物理", "filter": "due"},
    ).json()
    assert {r["id"] for r in all_t_rev["records"]} == {r_t6.id, r_t8.id}

    # 越界班级 H9 404，非法 filter 422
    assert client.get(
        f"{API}/homeroom/diagnosis/research/follow-ups",
        params={"academic_year_id": w.ay_id, "class_id": w.h9_id},
    ).status_code == 404
    assert client.get(
        f"{API}/homeroom/diagnosis/research/follow-ups",
        params={**h_params, "filter": "invalid_filter"},
    ).status_code == 422


def test_review_excludes_exams_after_as_of_and_keeps_exam_on_as_of(issue6_world):
    """P1 复审回归：到期复查不得提前使用参考日 as_of 之后的考试成绩或缺考记录；
    参考日当天（exam_date == as_of）的考试正常生效，首页与复查列表保持一致。"""
    from app.core.context import resolve_workspace_context
    from app.db import workspace_models as wm
    from app.diagnosis.action import action_summary
    from app.diagnosis.focus import follow_ups
    from app.diagnosis.review import review_contrast

    w = issue6_world
    db = w.db
    start_day = w.exam_post_day - timedelta(days=15)  # 早已创建的有效档案
    due_day = w.exam_post_day - timedelta(days=1)     # 复查考前一日到期（模拟 12/17 到期、12/18 复查考）

    # s1：基线 220 名，唯一复查考在 w.exam_post_day（180 名）
    n_ready_later = wm.WsStudentNote(
        data_domain="homeroom",
        person_id=w.s1,
        date=start_day,
        category="谈话",
        content="主三门跟进",
        problem="名次偏低",
        measures="错题面批",
        target_metric="total:主三门",
        baseline_value={
            "metric": "total:主三门",
            "unit": "rank",
            "value": 220,
            "exam_name": "合成基线考",
            "exam_date": w.exam_base_day.isoformat(),
            "source": "auto",
        },
        start_date=start_day,
        review_date=due_day,
        status="open",
    )
    # s4：基线 280 名，唯一复查考在 w.exam_post_day 缺考（score=None）
    n_absent_later = wm.WsStudentNote(
        data_domain="homeroom",
        person_id=w.s4,
        date=start_day,
        category="谈话",
        content="缺考场边界验证",
        problem="阶段下滑",
        measures="考前梳理",
        target_metric="total:主三门",
        baseline_value={
            "metric": "total:主三门",
            "unit": "rank",
            "value": 280,
            "exam_name": "合成基线考",
            "exam_date": w.exam_base_day.isoformat(),
            "source": "auto",
        },
        start_date=start_day,
        review_date=due_day,
        status="open",
    )
    db.add_all([n_ready_later, n_absent_later])
    db.commit()

    # 参考日 = due_day（复查考前 1 天）：未来考试不可提前可见
    ctx_before = resolve_workspace_context(
        db, 1, "homeroom", {"academic_year_id": w.ay_id, "class_id": w.h6_id, "as_of": due_day.isoformat()}
    )
    c1_before = review_contrast(db, ctx_before, n_ready_later)
    assert c1_before["status"] == "pending"
    assert c1_before["reason"] == "no_comparable_exam"
    assert c1_before["comparable_exams_n"] == 0
    assert "latest" not in c1_before

    c4_before = review_contrast(db, ctx_before, n_absent_later)
    assert c4_before["status"] == "pending"
    assert c4_before["reason"] == "no_comparable_exam"
    assert "合成复查考" not in c4_before["note"]  # 未来缺考场不得提前写入缺考提示

    home_before = action_summary(db, ctx_before, w.ay_id)["sections"]["follow_ups"]
    rev_before = follow_ups(db, ctx_before, filter_key="due")
    assert (home_before["due_n"], home_before["due_ready_n"], home_before["due_pending_n"]) == (2, 0, 2)
    assert (rev_before["counts"]["due_n"], rev_before["counts"]["due_ready_n"], rev_before["counts"]["due_pending_n"]) == (2, 0, 2)
    assert {r["id"] for r in rev_before["records"]} == {n_ready_later.id, n_absent_later.id}
    assert follow_ups(db, ctx_before, filter_key="due_ready")["records"] == []

    # 参考日 = w.exam_post_day（复查考当天）：当天考试保留，s1 变为 ready，s4 提示当天缺考场
    ctx_on = resolve_workspace_context(
        db, 1, "homeroom", {"academic_year_id": w.ay_id, "class_id": w.h6_id, "as_of": w.exam_post_day.isoformat()}
    )
    c1_on = review_contrast(db, ctx_on, n_ready_later)
    assert c1_on["status"] == "ready"
    assert c1_on["comparable_exams_n"] == 1
    assert c1_on["latest"]["exam_date"] == w.exam_post_day.isoformat()
    assert c1_on["change"]["value"] == -40.0

    c4_on = review_contrast(db, ctx_on, n_absent_later)
    assert c4_on["status"] == "pending"
    assert c4_on["reason"] == "no_comparable_exam"
    assert "合成复查考" in c4_on["note"]

    home_on = action_summary(db, ctx_on, w.ay_id)["sections"]["follow_ups"]
    rev_on_ready = follow_ups(db, ctx_on, filter_key="due_ready")
    rev_on_pending = follow_ups(db, ctx_on, filter_key="due_pending")
    assert (home_on["due_n"], home_on["due_ready_n"], home_on["due_pending_n"]) == (2, 1, 1)
    assert [r["id"] for r in rev_on_ready["records"]] == [n_ready_later.id]
    assert [r["id"] for r in rev_on_pending["records"]] == [n_absent_later.id]


def test_future_dated_notes_excluded_consistently_across_queries_and_features(issue6_world):
    """P2 复审回归：晚于参考日 as_of 的未来档案，在统一查询、首页、复查列表与学生特征中均不提前计入。"""
    from app.core.context import resolve_workspace_context
    from app.db import workspace_models as wm
    from app.diagnosis.action import action_summary
    from app.diagnosis.features import class_features, student_features
    from app.diagnosis.focus import follow_ups
    from app.diagnosis.interventions import query_follow_ups

    w = issue6_world
    db = w.db
    ref = w.today - timedelta(days=5)

    n_current = wm.WsStudentNote(
        data_domain="homeroom",
        person_id=w.s1,
        date=ref - timedelta(days=2),
        category="谈话",
        content="已生效跟进",
        problem="已生效问题",
        review_date=ref,
        status="open",
    )
    n_future = wm.WsStudentNote(
        data_domain="homeroom",
        person_id=w.s1,
        date=ref + timedelta(days=1),
        category="谈话",
        content="未来日期跟进",
        problem="未来生效问题",
        review_date=ref + timedelta(days=7),
        status="open",
    )
    db.add_all([n_current, n_future])
    db.commit()

    ctx_ref = resolve_workspace_context(
        db, 1, "homeroom", {"academic_year_id": w.ay_id, "class_id": w.h6_id, "as_of": ref.isoformat()}
    )
    assert [r["id"] for r in query_follow_ups(db, ctx_ref)["records"]] == [n_current.id]
    assert action_summary(db, ctx_ref, w.ay_id)["sections"]["follow_ups"]["open_n"] == 1
    assert follow_ups(db, ctx_ref)["counts"]["open_n"] == 1
    assert student_features(db, ctx_ref, w.s1, w.ay_id)["indicators"]["teacher_attention"]["open_follow_ups"] == 1
    cls_s1 = next(r for r in class_features(db, ctx_ref, w.ay_id)["students"] if r["person_id"] == w.s1)
    assert cls_s1["features"]["indicators"]["teacher_attention"]["open_follow_ups"] == 1

    # 推进至 ref + 1 天：未来记录生效，所有路径同步变为 2 条
    ctx_next = resolve_workspace_context(
        db, 1, "homeroom", {"academic_year_id": w.ay_id, "class_id": w.h6_id, "as_of": (ref + timedelta(days=1)).isoformat()}
    )
    assert {r["id"] for r in query_follow_ups(db, ctx_next)["records"]} == {n_current.id, n_future.id}
    assert action_summary(db, ctx_next, w.ay_id)["sections"]["follow_ups"]["open_n"] == 2
    assert student_features(db, ctx_next, w.s1, w.ay_id)["indicators"]["teacher_attention"]["open_follow_ups"] == 2
    cls_s1_next = next(r for r in class_features(db, ctx_next, w.ay_id)["students"] if r["person_id"] == w.s1)
    assert cls_s1_next["features"]["indicators"]["teacher_attention"]["open_follow_ups"] == 2


def test_teaching_attention_snapshot_scope_consistent_between_features_and_unified_query(issue6_world):
    """P2 复审回归：跨教学班/跨学年的 attention-v1 快照记录，在 query_follow_ups、
    action_summary、student_features 与 class_features 全部路径保持完全一致，
    覆盖异班、异学年、同班与无快照旧记录四种情况。"""
    from app.core.context import resolve_workspace_context
    from app.db import workspace_models as wm
    from app.diagnosis.action import action_summary
    from app.diagnosis.features import class_features, student_features
    from app.diagnosis.interventions import query_follow_ups

    w = issue6_world
    db = w.db
    note_day = w.today - timedelta(days=3)

    # 1) 异班快照（同学年、同科、class_ids=[T8]）：在 T6 查询时全部路径均应排除
    n_other_class = wm.WsStudentNote(
        data_domain="teaching",
        person_id=w.t6_a,
        date=note_day,
        category="观察",
        content="原T8班关注跟进",
        problem="原班波动",
        measures="原班辅导",
        subject_scope="物理",
        baseline_value={
            "source": "attention-v1",
            "academic_year_id": w.ay_id,
            "class_ids": [w.t8_id],
            "subject": "物理",
        },
        start_date=note_day,
        review_date=w.today,
        status="open",
    )
    # 2) 异学年快照（同班、同科、academic_year_id=其他学年）：全部路径均应排除
    n_other_year = wm.WsStudentNote(
        data_domain="teaching",
        person_id=w.t6_a,
        date=note_day,
        category="观察",
        content="异学年关注跟进",
        problem="异学年波动",
        measures="异学年辅导",
        subject_scope="物理",
        baseline_value={
            "source": "attention-v1",
            "academic_year_id": w.ay_id + 999,
            "class_ids": [w.t6_id],
            "subject": "物理",
        },
        start_date=note_day,
        review_date=w.today,
        status="open",
    )
    db.add_all([n_other_class, n_other_year])
    db.commit()

    ctx_t6 = resolve_workspace_context(
        db, 1, "teaching", {"academic_year_id": w.ay_id, "teaching_class_id": w.t6_id, "subject": "物理"}
    )
    # 仅有异班 + 异学年快照时：四条路径均为 0
    assert query_follow_ups(db, ctx_t6)["counts"]["open_n"] == 0
    assert action_summary(db, ctx_t6, w.ay_id)["sections"]["follow_ups"]["open_n"] == 0
    assert student_features(db, ctx_t6, w.t6_a, w.ay_id)["indicators"]["teacher_attention"]["open_follow_ups"] == 0
    cls_row_0 = next(r for r in class_features(db, ctx_t6, w.ay_id)["students"] if r["person_id"] == w.t6_a)
    assert cls_row_0["features"]["indicators"]["teacher_attention"]["open_follow_ups"] == 0

    # 3) 同班快照（同学年、同科、class_ids=[T6]）+ 4) 无快照旧文本记录：全部路径均计入（共 2 条）
    n_same_class = wm.WsStudentNote(
        data_domain="teaching",
        person_id=w.t6_a,
        date=note_day,
        category="观察",
        content="本班关注跟进",
        problem="T6物理波动",
        measures="面批实验题",
        subject_scope="物理",
        baseline_value={
            "source": "attention-v1",
            "academic_year_id": w.ay_id,
            "class_ids": [w.t6_id],
            "subject": "物理",
        },
        start_date=note_day,
        review_date=w.today,
        status="open",
    )
    n_legacy_no_snap = wm.WsStudentNote(
        data_domain="teaching",
        person_id=w.t6_a,
        date=note_day,
        category="谈话",
        content="无快照旧文本提醒",
        follow_up="检查物理错题本",
        follow_up_done=0,
        subject_scope="物理",
        baseline_value=None,
        review_date=w.today,
        status=None,
    )
    db.add_all([n_same_class, n_legacy_no_snap])
    db.commit()

    q_res = query_follow_ups(db, ctx_t6)
    assert q_res["counts"]["open_n"] == 2
    assert {r["id"] for r in q_res["records"]} == {n_same_class.id, n_legacy_no_snap.id}
    assert action_summary(db, ctx_t6, w.ay_id)["sections"]["follow_ups"]["open_n"] == 2
    assert student_features(db, ctx_t6, w.t6_a, w.ay_id)["indicators"]["teacher_attention"]["open_follow_ups"] == 2
    cls_row_2 = next(r for r in class_features(db, ctx_t6, w.ay_id)["students"] if r["person_id"] == w.t6_a)
    assert cls_row_2["features"]["indicators"]["teacher_attention"]["open_follow_ups"] == 2

