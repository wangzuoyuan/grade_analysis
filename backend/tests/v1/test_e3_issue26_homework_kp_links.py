"""E3 (#26) 考后按需关联作业与知识点：窗口过滤、脱敏 AI 批量建议、手工关联、
复用/本场排除、按题去重与按生实际应交、旧库 0031→0032 迁移与备份恢复验证。

全部使用独立临时 EXAM_TRACKER_DIR / EXAM_TRACKER_BACKUP_DIR 与合成数据。
"""

from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

from app.analysis import kp_tracking as d7
from app.api import current_teacher_id
from app.db.models import Base, Teacher
from app.db.schema import ALEMBIC_HEAD
from app.db.workspace_models import (
    AcademicYear,
    AdministrativeClass,
    Enrollment,
    HomeworkAssignment,
    HomeworkSubmission,
    HomeroomTeachingLink,
    LinkedStudent,
    TeachingClass,
    TeachingClassMember,
    WsAiModelConnection,
    WsAiPurposeBinding,
    WsHomeworkKpLink,
    WsHomeworkSemester,
    WsPaperClassImport,
    WsPaperItemKpLink,
    WsPaperScoringItem,
    WsPaperVersion,
    WsStudentIdentity,
)
from app.homework import kp_link_ai as ai
from app.homework import kp_link_service as svc


def _seed_env(db):
    """构造独立合成教学环境：物理两班 + 数学一班 + 班主任行政班（含跨域共享）+
    3 场物理试卷（10/10 上次考试、10/25 本场考试、11/10 下次考试）+ 标准知识点目录。"""
    # 清空上一用例残留，保证每用例独立合成数据
    for table in reversed(Base.metadata.sorted_tables):
        db.execute(table.delete())
    db.commit()

    teacher = db.query(Teacher).first()
    if teacher is None:
        teacher = Teacher(name="合成教师", target_class_high2=1)
        db.add(teacher)
        db.flush()

    ay = AcademicYear(name="2026-2027", start_date=date(2026, 9, 1), end_date=date(2027, 6, 30))
    db.add(ay)
    db.flush()

    sem = WsHomeworkSemester(
        academic_year_id=ay.id,
        name="第一学期",
        start_date=date(2026, 9, 1),
        end_date=date(2027, 1, 31),
        is_current=1,
        mode="manual",
    )
    db.add(sem)

    tc_phys_1 = TeachingClass(academic_year_id=ay.id, subject="物理", grade=2, label="高二物理1班", status="active")
    tc_phys_2 = TeachingClass(academic_year_id=ay.id, subject="物理", grade=2, label="高二物理2班", status="active")
    tc_math_1 = TeachingClass(academic_year_id=ay.id, subject="数学", grade=2, label="高二数学1班", status="active")
    admin_1 = AdministrativeClass(academic_year_id=ay.id, grade=2, class_num=1, label="高二1班")
    db.add_all([tc_phys_1, tc_phys_2, tc_math_1, admin_1])
    db.flush()

    # 学生：30 名测试学生（前 3 名用于精细核对，其余用于验证按批次而非逐生调用）
    students_p1 = []
    for i in range(1, 31):
        name = f"合成生{i:02d}"
        s = WsStudentIdentity(data_domain="teaching", display_name=name)
        db.add(s)
        db.flush()
        db.add(
            TeachingClassMember(
                teaching_class_id=tc_phys_1.id,
                identity_id=s.id,
                valid_from=date(2026, 9, 1),
                source="manual",
            )
        )
        students_p1.append(s)

    # 2 班学生（验证跨班越权 404）
    s_other = WsStudentIdentity(data_domain="teaching", display_name="他班测试生")
    db.add(s_other)
    db.flush()
    db.add(
        TeachingClassMember(
            teaching_class_id=tc_phys_2.id,
            identity_id=s_other.id,
            valid_from=date(2026, 9, 1),
            source="manual",
        )
    )

    # 班主任学生与关联共享（仅物理1班关联行政1班）
    h_s1 = WsStudentIdentity(data_domain="homeroom", display_name="行政生01")
    db.add(h_s1)
    db.flush()
    db.add(
        Enrollment(
            admin_class_id=admin_1.id,
            identity_id=h_s1.id,
            seat_no=1,
            status="active",
            valid_from=date(2026, 9, 1),
        )
    )
    link = HomeroomTeachingLink(
        admin_class_id=admin_1.id,
        teaching_class_id=tc_phys_1.id,
        academic_year_id=ay.id,
        subject="物理",
        valid_from=date(2026, 9, 1),
        share_categories="roster,current_subject_score,current_subject_homework",
        status="active",
        version=1,
    )
    db.add(link)
    db.flush()
    db.add(
        LinkedStudent(
            link_id=link.id,
            homeroom_identity_id=h_s1.id,
            teaching_identity_id=students_p1[0].id,
            confirm_basis="manual_confirm:2026-09",
        )
    )

    # 3 场物理试卷
    pv_prev = WsPaperVersion(
        academic_year_id=ay.id, exam_name="10月月考", exam_date=date(2026, 10, 10),
        subject="物理", paper_variant="main", version_no=1, status="confirmed",
    )
    pv_cur = WsPaperVersion(
        academic_year_id=ay.id, exam_name="期中考试", exam_date=date(2026, 10, 25),
        subject="物理", paper_variant="main", version_no=1, status="confirmed",
    )
    pv_next = WsPaperVersion(
        academic_year_id=ay.id, exam_name="11月月考", exam_date=date(2026, 11, 10),
        subject="物理", paper_variant="main", version_no=1, status="confirmed",
    )
    db.add_all([pv_prev, pv_cur, pv_next])
    db.flush()

    for pv in (pv_prev, pv_cur, pv_next):
        db.add(
            WsPaperClassImport(
                paper_version_id=pv.id,
                academic_year_id=ay.id,
                teaching_class_id=tc_phys_1.id,
                filename=f"{pv.exam_name}.xlsx",
                file_format="xlsx",
                content_digest=f"digest-{pv.id}",
                status="confirmed",
            )
        )

    # 计分项
    it_prev_1 = WsPaperScoringItem(
        paper_version_id=pv_prev.id, item_id="p_q1", col_key="c1", source_col_index=1,
        source_label="第1题", question_no="1", max_points=6.0, max_points_source="teacher",
        review_status="confirmed", sort_order=1,
    )
    it_cur_1 = WsPaperScoringItem(
        paper_version_id=pv_cur.id, item_id="q1", col_key="c1", source_col_index=1,
        source_label="第1题", question_no="1", max_points=6.0, max_points_source="teacher",
        review_status="confirmed", sort_order=1,
    )
    it_cur_2 = WsPaperScoringItem(
        paper_version_id=pv_cur.id, item_id="q2", col_key="c2", source_col_index=2,
        source_label="第2题", question_no="2", max_points=8.0, max_points_source="teacher",
        review_status="confirmed", sort_order=2,
    )
    it_cur_3 = WsPaperScoringItem(
        paper_version_id=pv_cur.id, item_id="q3", col_key="c3", source_col_index=3,
        source_label="第3题（未标考点）", question_no="3", max_points=4.0, max_points_source="teacher",
        review_status="confirmed", sort_order=3,
    )
    it_next_1 = WsPaperScoringItem(
        paper_version_id=pv_next.id, item_id="n_q1", col_key="c1", source_col_index=1,
        source_label="第1题", question_no="1", max_points=6.0, max_points_source="teacher",
        review_status="confirmed", sort_order=1,
    )
    db.add_all([it_prev_1, it_cur_1, it_cur_2, it_cur_3, it_next_1])
    db.flush()

    # 标准知识点目录（含同名不同章节）
    kp_momentum = d7.create_kp(
        db, subject="物理", actor_teacher_id=teacher.id,
        canonical_name="动量守恒定律", kp_code="PHY-MOM-01", domain="动量与冲量",
        aliases=["动量守恒", "碰撞守恒"],
    )["id"]
    kp_energy_mech = d7.create_kp(
        db, subject="物理", actor_teacher_id=teacher.id,
        canonical_name="守恒定律应用", kp_code="PHY-CON-MECH", domain="机械能",
        disambiguation_note="必修二机械能守恒章节",
    )["id"]
    kp_energy_elec = d7.create_kp(
        db, subject="物理", actor_teacher_id=teacher.id,
        canonical_name="守恒定律应用", kp_code="PHY-CON-ELEC", domain="静电场",
        disambiguation_note="必修三电荷与能量守恒章节",
        allow_homonym=True,
    )["id"]
    kp_math = d7.create_kp(
        db, subject="数学", actor_teacher_id=teacher.id,
        canonical_name="函数单调性", kp_code="MTH-FN-01", domain="函数",
    )["id"]

    # 往期试卷已确认考点
    db.add(
        WsPaperItemKpLink(
            paper_version_id=pv_prev.id, scoring_item_id=it_prev_1.id, kp_id=kp_momentum,
            role="primary", confirm_state="confirmed", source="teacher",
        )
    )
    # 本场试卷：题1 = 动量守恒定律；题2 = 守恒定律应用(机械能)；题3 无考点
    db.add_all([
        WsPaperItemKpLink(
            paper_version_id=pv_cur.id, scoring_item_id=it_cur_1.id, kp_id=kp_momentum,
            role="primary", confirm_state="confirmed", source="teacher",
        ),
        WsPaperItemKpLink(
            paper_version_id=pv_cur.id, scoring_item_id=it_cur_2.id, kp_id=kp_energy_mech,
            role="primary", confirm_state="confirmed", source="teacher",
        ),
        WsPaperItemKpLink(
            paper_version_id=pv_next.id, scoring_item_id=it_next_1.id, kp_id=kp_momentum,
            role="primary", confirm_state="confirmed", source="teacher",
        ),
    ])
    db.commit()

    return {
        "teacher": teacher,
        "ay": ay,
        "tc_phys_1": tc_phys_1,
        "tc_phys_2": tc_phys_2,
        "tc_math_1": tc_math_1,
        "students_p1": students_p1,
        "s_other": s_other,
        "pv_prev": pv_prev,
        "pv_cur": pv_cur,
        "pv_next": pv_next,
        "it_cur_1": it_cur_1,
        "it_cur_2": it_cur_2,
        "it_cur_3": it_cur_3,
        "kp_momentum": kp_momentum,
        "kp_energy_mech": kp_energy_mech,
        "kp_energy_elec": kp_energy_elec,
        "kp_math": kp_math,
    }


def _add_hw(
    db, *, ay_id, class_id, subject, content, assigned, due, expected_ids,
    token, source="teacher", source_paper_version_id=None, missing_ids=(), excused_ids=(),
    eval_by_pid=None, data_domain="teaching",
):
    a = HomeworkAssignment(
        data_domain=data_domain,
        class_ref_id=class_id,
        academic_year_id=ay_id,
        subject=subject,
        content=content,
        assigned_date=assigned,
        due_date=due,
        batch_token=token,
        expected_members_json=json.dumps(list(expected_ids)),
        revision=1,
        status="active",
        source=source,
        source_paper_version_id=source_paper_version_id,
    )
    db.add(a)
    db.flush()
    for pid in missing_ids:
        db.add(
            HomeworkSubmission(
                assignment_id=a.id, person_id=pid, submission_status="missing",
                evaluation=(eval_by_pid or {}).get(pid),
            )
        )
    for pid in excused_ids:
        db.add(
            HomeworkSubmission(
                assignment_id=a.id, person_id=pid, submission_status="excused",
                evaluation=(eval_by_pid or {}).get(pid),
            )
        )
    db.commit()
    return a


def _bind_homework_link_model(db, api_key="sk-test-fake-key-1234567890"):
    conn = WsAiModelConnection(
        name="合成作业关联模型",
        provider="openai",
        base_url="https://mock.local/v1",
        api_key=api_key,
        model="mock-gpt",
        enabled=1,
    )
    db.add(conn)
    db.flush()
    binding = db.get(WsAiPurposeBinding, "homework_link")
    if binding is None:
        db.add(WsAiPurposeBinding(purpose="homework_link", connection_id=conn.id))
    else:
        binding.connection_id = conn.id
    db.commit()
    return conn


def test_homework_save_zero_model_calls_and_source_paper_field(client, db_session, monkeypatch):
    """保存日常作业零模型调用、source_paper_version_id 透传与越权校验、未关联不影响提交统计。"""
    env = _seed_env(db_session)
    calls = []
    monkeypatch.setattr(ai, "_invoke_homework_link_model", lambda *a, **kw: calls.append((a, kw)) or "{}")

    # 正常创建普通作业（无 source_paper_version_id）
    prev = client.post(
        "/api/v1/homework/preview",
        json={
            "mode": "teaching",
            "academic_year_id": env["ay"].id,
            "teaching_class_id": env["tc_phys_1"].id,
            "subject": "物理",
            "content": "两车碰撞练习",
            "assigned_date": "2026-10-15",
            "due_date": "2026-10-18",
            "input": {"kind": "full", "exceptions": [{"person_id": env["students_p1"][0].id, "status": "missing"}]},
        },
    )
    assert prev.status_code == 200, prev.text
    conf = client.post("/api/v1/homework/confirm", json={"token": prev.json()["token"]})
    assert conf.status_code == 200, conf.text
    aid = conf.json()["assignment_id"]

    # 创建关联往期试卷的订正作业
    prev_paper = client.post(
        "/api/v1/homework/preview",
        json={
            "mode": "teaching",
            "academic_year_id": env["ay"].id,
            "teaching_class_id": env["tc_phys_1"].id,
            "subject": "物理",
            "content": "10月月考错题订正",
            "source": "correction",
            "source_paper_version_id": env["pv_prev"].id,
            "assigned_date": "2026-10-12",
            "due_date": "2026-10-14",
            "input": {"kind": "full", "exceptions": []},
        },
    )
    assert prev_paper.status_code == 200, prev_paper.text
    assert prev_paper.json()["assignment"]["source_paper_version_id"] == env["pv_prev"].id
    conf_p = client.post("/api/v1/homework/confirm", json={"token": prev_paper.json()["token"]})
    assert conf_p.status_code == 200, conf_p.text

    # 跨学科挂载 source_paper_version_id 必须 404
    bad = client.post(
        "/api/v1/homework/preview",
        json={
            "mode": "teaching",
            "academic_year_id": env["ay"].id,
            "teaching_class_id": env["tc_math_1"].id,
            "subject": "数学",
            "content": "跨科挂载测试",
            "source_paper_version_id": env["pv_prev"].id,
            "assigned_date": "2026-10-15",
            "input": {"kind": "full", "exceptions": []},
        },
    )
    assert bad.status_code == 404

    assert calls == [], "保存日常作业绝不能触发模型调用"

    # 未关联 vs 关联后提交率完全一致
    before_list = client.get(
        f"/api/v1/homework/assignments?mode=teaching&academic_year_id={env['ay'].id}&teaching_class_id={env['tc_phys_1'].id}&subject=物理"
    ).json()
    before_item = next(x for x in before_list["items"] if x["assignment_id"] == aid)
    assert before_item["missing"] == 1
    assert before_item["source"] == "teacher"
    assert before_item["source_paper_version_id"] is None

    m = client.post(
        f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/manual?academic_year_id={env['ay'].id}&teaching_class_id={env['tc_phys_1'].id}&subject=物理",
        json={"assignment_id": aid, "kp_ids": [env["kp_momentum"]]},
    )
    assert m.status_code == 200, m.text

    after_list = client.get(
        f"/api/v1/homework/assignments?mode=teaching&academic_year_id={env['ay'].id}&teaching_class_id={env['tc_phys_1'].id}&subject=物理"
    ).json()
    after_item = next(x for x in after_list["items"] if x["assignment_id"] == aid)
    assert after_item["submitted"] == before_item["submitted"]
    assert after_item["missing"] == before_item["missing"]
    assert after_item["submission_rate"] == before_item["submission_rate"]


def test_window_filters_unknown_due_and_exclude_current_correction(client, db_session):
    """默认窗口（上次考后~本场考前）、全学期（隔场考查）、自选、截止未知单列、排除本场考后订正、同科适用班过滤。"""
    env = _seed_env(db_session)
    pids = [s.id for s in env["students_p1"]]

    hw_early = _add_hw(
        db_session, ay_id=env["ay"].id, class_id=env["tc_phys_1"].id, subject="物理",
        content="隔场考查：动量基础练习", assigned=date(2026, 9, 20), due=date(2026, 9, 25),
        expected_ids=pids, token="t-early",
    )
    hw_in_window = _add_hw(
        db_session, ay_id=env["ay"].id, class_id=env["tc_phys_1"].id, subject="物理",
        content="两车碰撞练习", assigned=date(2026, 10, 14), due=date(2026, 10, 18),
        expected_ids=pids, token="t-in-win",
    )
    hw_prev_corr = _add_hw(
        db_session, ay_id=env["ay"].id, class_id=env["tc_phys_1"].id, subject="物理",
        content="10月月考订正", assigned=date(2026, 10, 11), due=date(2026, 10, 13),
        expected_ids=pids, token="t-prev-corr", source="correction",
        source_paper_version_id=env["pv_prev"].id,
    )
    hw_cur_corr = _add_hw(
        db_session, ay_id=env["ay"].id, class_id=env["tc_phys_1"].id, subject="物理",
        content="期中考试订正", assigned=date(2026, 10, 26), due=date(2026, 10, 28),
        expected_ids=pids, token="t-cur-corr", source="correction",
        source_paper_version_id=env["pv_cur"].id,
    )
    hw_unknown_due = _add_hw(
        db_session, ay_id=env["ay"].id, class_id=env["tc_phys_1"].id, subject="物理",
        content="练习册第 42 页", assigned=date(2026, 10, 16), due=None,
        expected_ids=pids, token="t-unk-due",
    )
    hw_other_class = _add_hw(
        db_session, ay_id=env["ay"].id, class_id=env["tc_phys_2"].id, subject="物理",
        content="二班专属作业", assigned=date(2026, 10, 15), due=date(2026, 10, 18),
        expected_ids=[env["s_other"].id], token="t-other-cls",
    )
    hw_math = _add_hw(
        db_session, ay_id=env["ay"].id, class_id=env["tc_math_1"].id, subject="数学",
        content="数学函数作业", assigned=date(2026, 10, 15), due=date(2026, 10, 18),
        expected_ids=pids[:5], token="t-math",
    )

    qs = f"academic_year_id={env['ay'].id}&teaching_class_id={env['tc_phys_1'].id}&subject=物理"
    res = client.get(f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}?{qs}").json()

    assert res["window"]["mode"] == "since_last_exam"
    assert res["window"]["start_date"] == "2026-10-11"
    assert res["window"]["end_date"] == "2026-10-24"
    assert res["window"]["prev_exam_name"] == "10月月考"

    cand_ids = {b["assignment_id"] for b in res["candidate_batches"]}
    unk_ids = {b["assignment_id"] for b in res["unknown_due_batches"]}
    excl_ids = {b["assignment_id"] for b in res["excluded_corrections"]}

    assert hw_in_window.id in cand_ids
    assert hw_prev_corr.id in cand_ids  # 往期试卷订正不排除且可复用
    assert hw_early.id not in cand_ids
    assert hw_cur_corr.id not in cand_ids
    assert hw_cur_corr.id in excl_ids
    assert hw_unknown_due.id in unk_ids
    assert hw_unknown_due.id not in cand_ids
    assert hw_other_class.id not in cand_ids
    assert hw_math.id not in cand_ids

    # 往期试卷订正带有 paper_reuse_hint，一键复用零模型调用
    prev_corr_entry = next(b for b in res["candidate_batches"] if b["assignment_id"] == hw_prev_corr.id)
    assert prev_corr_entry["paper_reuse_hint"]["paper_version_id"] == env["pv_prev"].id
    assert prev_corr_entry["paper_reuse_hint"]["confirmed_kps"][0]["kp_id"] == env["kp_momentum"]

    reuse_res = client.post(
        f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/reuse-paper-hints?{qs}",
        json={"assignment_id": hw_prev_corr.id},
    )
    assert reuse_res.status_code == 200, reuse_res.text
    assert reuse_res.json()["saved_links"][0]["source"] == "paper_reuse"
    assert reuse_res.json()["saved_links"][0]["confirm_state"] == "confirmed"

    # 全学期窗口：覆盖隔场考查的 9 月作业
    sem_res = client.get(
        f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}?{qs}&window_mode=semester"
    ).json()
    assert hw_early.id in {b["assignment_id"] for b in sem_res["candidate_batches"]}

    # 自选窗口
    custom_res = client.get(
        f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}?{qs}&window_mode=custom&start_date=2026-09-20&end_date=2026-09-30"
    ).json()
    assert {b["assignment_id"] for b in custom_res["candidate_batches"]} == {hw_early.id}


def test_ai_batch_privacy_bare_page_out_of_catalog_and_no_key(client, db_session, monkeypatch):
    """覆盖：无密钥降级、脱敏预览与出站载荷零学生信息、按批次单次调用、
    练习册第42页不强配、两车碰撞语义建议动量守恒、模型返回目录外 ID 拦截、同名不同章节精确区分。"""
    env = _seed_env(db_session)
    pids = [s.id for s in env["students_p1"]]

    hw_collision = _add_hw(
        db_session, ay_id=env["ay"].id, class_id=env["tc_phys_1"].id, subject="物理",
        content="两车碰撞练习（注意：合成生01 2026001 需重点督促）",
        assigned=date(2026, 10, 15), due=date(2026, 10, 18),
        expected_ids=pids, missing_ids=pids[:3],
        eval_by_pid={pids[0]: "评价非常差，态度敷衍"},
        token="t-col",
    )
    hw_bare_page = _add_hw(
        db_session, ay_id=env["ay"].id, class_id=env["tc_phys_1"].id, subject="物理",
        content="练习册第 42 页",
        assigned=date(2026, 10, 16), due=date(2026, 10, 19),
        expected_ids=pids, token="t-bare",
    )
    hw_combo = _add_hw(
        db_session, ay_id=env["ay"].id, class_id=env["tc_phys_1"].id, subject="物理",
        content="综合训练：弹性碰撞与机械能守恒",
        assigned=date(2026, 10, 17), due=date(2026, 10, 20),
        expected_ids=pids, token="t-combo",
    )
    qs = f"academic_year_id={env['ay'].id}&teaching_class_id={env['tc_phys_1'].id}&subject=物理"

    # 1. 无密钥/未绑定 homework_link：必须拒绝并提示可手工关联，绝不回退 chat/.env
    no_key_res = client.post(
        f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-suggest?{qs}",
        json={"assignment_ids": [hw_collision.id]},
    )
    assert no_key_res.status_code == 400
    assert no_key_res.json()["error"] == "ai_purpose_not_configured"

    # 2. 脱敏预览：绝不包含姓名/学号/收交/评价
    prev_res = client.post(
        f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-preview?{qs}",
        json={"assignment_ids": [hw_collision.id, hw_bare_page.id, hw_combo.id]},
    )
    assert prev_res.status_code == 200, prev_res.text
    prev_json = prev_res.json()
    serialized = json.dumps(prev_json["outbound_payload"], ensure_ascii=False)
    assert "合成生01" not in serialized
    assert "2026001" not in serialized
    assert "评价非常差" not in serialized
    assert "missing" not in serialized
    assert "两车碰撞练习" in serialized
    assert any("脱敏" in w for w in prev_json["deid_warnings"])

    # 3. 绑定模型，验证按批次单次调用 + 拦截目录外 ID + 拦截练习册第42页强配 + 同名异义区分
    _bind_homework_link_model(db_session)
    captured_calls = []

    def _fake_model(config, system_prompt, user_prompt, timeout=60.0):
        captured_calls.append((config, system_prompt, user_prompt))
        assert "合成生01" not in user_prompt
        assert "2026001" not in user_prompt
        assert "评价非常差" not in user_prompt
        assert "missing" not in user_prompt
        return json.dumps(
            {
                "results": [
                    {
                        "assignment_id": hw_collision.id,
                        "matches": [
                            {
                                "kp_id": env["kp_momentum"],
                                "kp_code": "PHY-MOM-01",
                                "evidence_excerpt": "两车碰撞练习",
                                "matched_questions": ["1"],
                                "reason": "两车碰撞问题属于动量守恒定律典型场景",
                            },
                            {
                                "kp_id": 999999,
                                "kp_code": "FAKE-999",
                                "evidence_excerpt": "编造ID",
                                "matched_questions": [],
                                "reason": "应被拦截",
                            },
                            {
                                "kp_id": env["kp_math"],
                                "kp_code": "MTH-FN-01",
                                "evidence_excerpt": "跨学科ID",
                                "matched_questions": [],
                                "reason": "应被拦截",
                            },
                        ],
                        "no_match_reason": None,
                    },
                    {
                        "assignment_id": hw_bare_page.id,
                        "matches": [
                            {
                                "kp_id": env["kp_momentum"],
                                "kp_code": "PHY-MOM-01",
                                "evidence_excerpt": "练习册第 42 页",
                                "matched_questions": ["1"],
                                "reason": "模型强配，必须被本地守门拦截",
                            }
                        ],
                        "no_match_reason": None,
                    },
                    {
                        "assignment_id": hw_combo.id,
                        "matches": [
                            {
                                "kp_id": env["kp_momentum"],
                                "kp_code": "PHY-MOM-01",
                                "evidence_excerpt": "弹性碰撞",
                                "matched_questions": ["1"],
                                "reason": "弹性碰撞涉及动量守恒",
                            },
                            {
                                "kp_id": env["kp_energy_mech"],
                                "kp_code": "PHY-CON-MECH",
                                "evidence_excerpt": "机械能守恒",
                                "matched_questions": ["2"],
                                "reason": "机械能章节的守恒定律应用",
                            },
                        ],
                        "no_match_reason": None,
                    },
                ]
            },
            ensure_ascii=False,
        )

    monkeypatch.setattr(ai, "_invoke_homework_link_model", _fake_model)

    sugg_res = client.post(
        f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-suggest?{qs}",
        json={"assignment_ids": [hw_collision.id, hw_bare_page.id, hw_combo.id]},
    )
    assert sugg_res.status_code == 200, sugg_res.text
    sugg = sugg_res.json()

    # 30 名学生 × 3 个批次：只发起 1 次模型调用
    assert len(captured_calls) == 1
    assert sugg["model_called"] is True
    assert sugg["suggested_created"] == 3
    assert len(sugg["rejected_matches"]) == 3  # 2 个目录外/跨学科 ID + 1 个空页码强配
    assert any(b["assignment_id"] == hw_bare_page.id for b in sugg["no_match_batches"])

    # 未确认建议不计入「按题看批次」
    q1_before = client.get(
        f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/questions/{env['it_cur_1'].id}/batches?{qs}"
    ).json()
    assert q1_before["batches"] == []
    assert q1_before["unconfirmed_skipped_count"] == 2

    # 仅补充材料后的练习册第42页允许调用模型
    only_bare = client.post(
        f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-suggest?{qs}",
        json={"assignment_ids": [hw_bare_page.id]},
    ).json()
    assert only_bare["model_called"] is False
    assert len(captured_calls) == 1

    # AI 建议confirm → undo（回到 suggested）及 ignore → undo（回到 suggested）
    first_ai = sugg["accepted_matches"][0]
    r_conf = client.post(f"/api/v1/teaching/homework-links/links/{first_ai['link_id']}/confirm?{qs}")
    assert r_conf.status_code == 200 and r_conf.json()["confirm_state"] == "confirmed"
    r_u_ai = client.post(f"/api/v1/teaching/homework-links/links/{first_ai['link_id']}/undo?{qs}")
    assert r_u_ai.status_code == 200 and r_u_ai.json()["confirm_state"] == "suggested"
    r_ign = client.post(f"/api/v1/teaching/homework-links/links/{first_ai['link_id']}/ignore?{qs}")
    assert r_ign.status_code == 200 and r_ign.json()["confirm_state"] == "ignored"
    r_u_ign = client.post(f"/api/v1/teaching/homework-links/links/{first_ai['link_id']}/undo?{qs}")
    assert r_u_ign.status_code == 200 and r_u_ign.json()["confirm_state"] == "suggested"

    # 补充脱敏材料后，练习册第 42 页允许调用模型并匹配动量守恒
    def _fake_model_with_mat(config, system_prompt, user_prompt, timeout=60.0):
        captured_calls.append((config, system_prompt, user_prompt))
        assert "滑块碰撞求共同速度" in user_prompt
        return json.dumps(
            {
                "results": [
                    {
                        "assignment_id": hw_bare_page.id,
                        "matches": [
                            {
                                "kp_id": env["kp_momentum"],
                                "kp_code": "PHY-MOM-01",
                                "evidence_excerpt": "滑块碰撞求共同速度",
                                "matched_questions": ["1"],
                                "reason": "补充材料描述了动量守恒碰撞情境",
                            }
                        ],
                        "no_match_reason": None,
                    }
                ]
            },
            ensure_ascii=False,
        )

    monkeypatch.setattr(ai, "_invoke_homework_link_model", _fake_model_with_mat)
    with_mat = client.post(
        f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-suggest?{qs}",
        json={
            "assignment_ids": [hw_bare_page.id],
            "materials_by_assignment": {str(hw_bare_page.id): "滑块碰撞求共同速度，忽略摩擦"},
        },
    )
    assert with_mat.status_code == 200, with_mat.text
    assert with_mat.json()["model_called"] is True
    assert with_mat.json()["suggested_created"] == 1
    assert len(captured_calls) == 2


def test_unannotated_paper_multiclass_and_cross_domain_shared_homework(client, db_session):
    """无专题试卷优雅降级（回落学科目录）、多班适用（teaching_class_id=None）与班主任跨域共享物理作业投影。"""
    env = _seed_env(db_session)
    # 建一张无任何已确认考点的试卷
    pv_blank = WsPaperVersion(
        academic_year_id=env["ay"].id, exam_name="随堂测验（未标专题）", exam_date=date(2026, 10, 22),
        subject="物理", paper_variant="main", version_no=1, status="draft",
    )
    db_session.add(pv_blank)
    db_session.flush()
    db_session.add(
        WsPaperClassImport(
            paper_version_id=pv_blank.id,
            academic_year_id=env["ay"].id,
            teaching_class_id=env["tc_phys_1"].id,
            filename="blank.xlsx",
            file_format="xlsx",
            content_digest="digest-blank",
            status="confirmed",
        )
    )
    # 班主任行政1班布置的物理作业（应经 HomeroomTeachingLink 投影可见）
    h_student = db_session.query(WsStudentIdentity).filter(WsStudentIdentity.data_domain == "homeroom").first()
    admin_1 = db_session.query(AdministrativeClass).filter(AdministrativeClass.academic_year_id == env["ay"].id).first()
    hw_hr_phys = _add_hw(
        db_session, ay_id=env["ay"].id, class_id=admin_1.id, subject="物理",
        content="班主任代收：动量专题作业", assigned=date(2026, 10, 14), due=date(2026, 10, 17),
        expected_ids=[h_student.id], token="t-hr-phys", data_domain="homeroom",
    )
    # 班主任行政1班布置的数学作业（不同科，绝不泄露）
    hw_hr_math = _add_hw(
        db_session, ay_id=env["ay"].id, class_id=admin_1.id, subject="数学",
        content="班主任代收：数学作业", assigned=date(2026, 10, 14), due=date(2026, 10, 17),
        expected_ids=[h_student.id], token="t-hr-math", data_domain="homeroom",
    )
    # 不传 teaching_class_id，验证多班默认上下文正常运行
    qs_no_cls = f"academic_year_id={env['ay'].id}&subject=物理"
    ws_r = client.get(f"/api/v1/teaching/homework-links/papers/{pv_blank.id}?{qs_no_cls}")
    assert ws_r.status_code == 200, ws_r.text
    ws = ws_r.json()
    assert ws["has_confirmed_kps"] is False
    cand_ids = {b["assignment_id"] for b in ws["candidate_batches"]}
    assert hw_hr_phys.id in cand_ids
    assert hw_hr_math.id not in cand_ids

    # 无专题试卷 AI 预览应回落学科目录
    prev_r = client.post(
        f"/api/v1/teaching/homework-links/papers/{pv_blank.id}/ai-preview?{qs_no_cls}",
        json={"assignment_ids": [hw_hr_phys.id]},
    )
    assert prev_r.status_code == 200, prev_r.text
    assert prev_r.json()["catalog_scope"] == "subject_catalog"
    assert prev_r.json()["candidate_kp_count"] >= 3

    # 无专题试卷手工关联仍然可用
    man_r = client.post(
        f"/api/v1/teaching/homework-links/papers/{pv_blank.id}/manual?{qs_no_cls}",
        json={"assignment_id": hw_hr_phys.id, "kp_ids": [env["kp_momentum"]]},
    )
    assert man_r.status_code == 200, man_r.text
    assert len(man_r.json()["saved_links"]) == 1


def test_lifecycle_dedup_reuse_exclude_and_student_status(client, db_session):
    """确认/修改(合并去重)/忽略/撤销、本场排除不影响历史、点题去重、点生仅实际应交与客观状态、越权404。"""
    env = _seed_env(db_session)
    pids = [s.id for s in env["students_p1"]]
    s1, s2 = pids[0], pids[1]

    # hw_a 只应交前 5 人（s1 缺交、s2 已交）；s6 不在应交名单
    hw_a = _add_hw(
        db_session, ay_id=env["ay"].id, class_id=env["tc_phys_1"].id, subject="物理",
        content="综合巩固练习（含动量与机械能）",
        assigned=date(2026, 10, 15), due=date(2026, 10, 18),
        expected_ids=pids[:5], missing_ids=[s1], token="t-a",
    )
    qs = f"academic_year_id={env['ay'].id}&teaching_class_id={env['tc_phys_1'].id}&subject=物理"

    # 手工关联多考点（综合作业多考点）
    res = client.post(
        f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/manual?{qs}",
        json={
            "assignment_id": hw_a.id,
            "kp_ids": [env["kp_momentum"], env["kp_energy_mech"]],
            "reason": "综合作业覆盖两道题",
        },
    )
    assert res.status_code == 200, res.text
    links = res.json()["saved_links"]
    assert len(links) == 2

    # 撤销 -> 恢复
    lk0 = links[0]
    r_u1 = client.post(f"/api/v1/teaching/homework-links/links/{lk0['link_id']}/undo?{qs}")
    assert r_u1.status_code == 200, r_u1.text
    u1 = r_u1.json()
    assert u1["confirm_state"] == "revoked"
    r_u2 = client.post(f"/api/v1/teaching/homework-links/links/{lk0['link_id']}/undo?{qs}")
    assert r_u2.status_code == 200, r_u2.text
    u2 = r_u2.json()
    assert u2["confirm_state"] == "confirmed"

    # 修改并切换为静电场同名异义考点
    r_edited = client.patch(
        f"/api/v1/teaching/homework-links/links/{links[1]['link_id']}?{qs}",
        json={"kp_id": env["kp_energy_elec"], "reason": "误配，改回静电场章节", "confirm_immediately": True},
    )
    assert r_edited.status_code == 200, r_edited.text
    edited = r_edited.json()
    assert edited["kp_id"] == env["kp_energy_elec"]
    assert edited["domain"] == "静电场"

    # 改回与 lk0 相同考点时自动合并去重
    r_merged = client.patch(
        f"/api/v1/teaching/homework-links/links/{links[1]['link_id']}?{qs}",
        json={"kp_id": env["kp_momentum"], "confirm_immediately": True},
    )
    assert r_merged.status_code == 200, r_merged.text
    merged = r_merged.json()
    assert merged["kp_id"] == env["kp_momentum"]
    remaining = db_session.query(WsHomeworkKpLink).filter(WsHomeworkKpLink.assignment_id == hw_a.id).all()
    assert len(remaining) == 1

    # 未标考点题（题3）优雅返回空
    r_q3 = client.get(
        f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/questions/{env['it_cur_3'].id}/batches?{qs}"
    )
    assert r_q3.status_code == 200, r_q3.text
    q3_res = r_q3.json()
    assert q3_res["has_confirmed_kp"] is False
    assert q3_res["batches"] == []

    # 题1 看到 hw_a（去重后 1 批）
    r_q1 = client.get(
        f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/questions/{env['it_cur_1'].id}/batches?{qs}"
    )
    assert r_q1.status_code == 200, r_q1.text
    q1_res = r_q1.json()
    assert len(q1_res["batches"]) == 1

    # 本场（10月期中）排除 hw_a，但不影响下次考试（11月月考）复用
    ex = client.post(
        f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/exclusions?{qs}",
        json={"assignment_id": hw_a.id, "kp_id": env["kp_momentum"], "excluded": True},
    )
    assert ex.status_code == 200, ex.text
    r_q1_excl = client.get(
        f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/questions/{env['it_cur_1'].id}/batches?{qs}"
    )
    assert r_q1_excl.status_code == 200, r_q1_excl.text
    assert r_q1_excl.json()["batches"] == []

    # 下次考试全学期窗口仍可复用该已确认关联
    r_next = client.get(
        f"/api/v1/teaching/homework-links/papers/{env['pv_next'].id}?{qs}&window_mode=semester"
    )
    assert r_next.status_code == 200, r_next.text
    next_hw = next(b for b in r_next.json()["candidate_batches"] if b["assignment_id"] == hw_a.id)
    assert next_hw["links"][0]["excluded_for_this_paper"] is False
    assert next_hw["links"][0]["counted_in_this_paper"] is True

    # 恢复本场排除后检查学生视图
    r_unexcl = client.post(
        f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/exclusions?{qs}",
        json={"assignment_id": hw_a.id, "kp_id": env["kp_momentum"], "excluded": False},
    )
    assert r_unexcl.status_code == 200, r_unexcl.text

    # s1 实际应交（缺交），s6 不在应交名单
    r_s1 = client.get(
        f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/students/{s1}/status?{qs}"
    )
    assert r_s1.status_code == 200, r_s1.text
    s1_res = r_s1.json()
    assert s1_res["expected_batch_count"] == 1
    assert s1_res["batches"][0]["submission_status"] == "missing"
    assert "缺交不能推断该题做错" in s1_res["disclaimer"]
    assert "error_cause" not in json.dumps(s1_res)

    r_s6 = client.get(
        f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/students/{pids[5]}/status?{qs}"
    )
    assert r_s6.status_code == 200, r_s6.text
    s6_res = r_s6.json()
    assert s6_res["expected_batch_count"] == 0
    assert s6_res["not_expected_batch_count"] == 1

    # 越权查他班学生 404
    bad_stu = client.get(
        f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/students/{env['s_other'].id}/status?{qs}"
    )
    assert bad_stu.status_code == 404


def test_alembic_0031_to_0032_upgrade_downgrade_and_backup_restore(tmp_path: Path):
    """验证 0031→0032 升级、旧数据兼容、重复 upgrade 幂等、WAL 备份恢复、downgrade 0031 再升级 0032。"""
    db_file = tmp_path / "legacy_0031.sqlite"
    backup_file = tmp_path / "backup_0032.sqlite"
    url = f"sqlite:///{db_file}"

    backend_dir = Path(__file__).resolve().parents[2]
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url)

    # 通过 env 覆盖应用 DATABASE_URL（alembic env.py 读取 app.db.models.engine）
    import app.db.models as models_mod
    orig_engine = models_mod.engine
    test_engine = create_engine(url, echo=False)
    models_mod.engine = test_engine
    try:
        # 1. 创建 0031 旧库（先 create_all 再删掉 0032 结构模拟 0031）
        Base.metadata.create_all(bind=test_engine)
        command.stamp(cfg, ALEMBIC_HEAD)
        command.downgrade(cfg, "0031")

        # 写入旧版作业与试卷数据
        with test_engine.begin() as conn:
            assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == "0031"
            conn.execute(
                text(
                    "INSERT INTO academic_year (id, name, start_date, end_date) "
                    "VALUES (1, '2026-2027', '2026-09-01', '2027-06-30')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO homework_assignment "
                    "(id, data_domain, class_ref_id, academic_year_id, subject, content, assigned_date, "
                    "batch_token, expected_members_json, revision, status, source) "
                    "VALUES (1, 'teaching', 1, 1, '物理', '旧版作业', '2026-10-10', 'tok-1', '[]', 1, 'active', 'teacher')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO ws_knowledge_point (id, subject, kp_code, canonical_name, status, revision_no) "
                    "VALUES (1, '物理', 'PHY-001', '牛顿第二定律', 'active', 1)"
                )
            )

        # 2. 升级 0031 → 0032 并校验旧数据完整保留
        command.upgrade(cfg, "head")
        command.upgrade(cfg, "head")  # 重复升级幂等
        with test_engine.connect() as conn:
            assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == "0032"
            tables = set(inspect(conn).get_table_names())
            assert {"ws_homework_kp_link", "ws_paper_homework_exclusion", "ws_homework_kp_link_log"}.issubset(tables)
            cols = {c["name"] for c in inspect(conn).get_columns("homework_assignment")}
            assert "source_paper_version_id" in cols
            row = conn.execute(text("SELECT content, source_paper_version_id FROM homework_assignment WHERE id=1")).first()
            assert row == ("旧版作业", None)

        # 3. 写入 0032 新数据并做 SQLite WAL 备份/恢复
        with test_engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO ws_homework_kp_link "
                    "(assignment_id, kp_id, subject, confirm_state, source) "
                    "VALUES (1, 1, '物理', 'confirmed', 'teacher')"
                )
            )
        src = sqlite3.connect(str(db_file))
        dst = sqlite3.connect(str(backup_file))
        src.backup(dst)
        dst.close()
        src.close()

        restored = sqlite3.connect(str(backup_file))
        assert restored.execute("SELECT COUNT(*) FROM ws_homework_kp_link").fetchone()[0] == 1
        assert restored.execute("SELECT content FROM homework_assignment WHERE id=1").fetchone()[0] == "旧版作业"
        restored.close()

        # 4. 降级 0031 → 再升级 0032 幂等
        command.downgrade(cfg, "0031")
        with test_engine.connect() as conn:
            assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == "0031"
            assert "ws_homework_kp_link" not in set(inspect(conn).get_table_names())
            cols = {c["name"] for c in inspect(conn).get_columns("homework_assignment")}
            assert "source_paper_version_id" not in cols
            assert conn.execute(text("SELECT content FROM homework_assignment WHERE id=1")).scalar() == "旧版作业"

        command.upgrade(cfg, "head")
        with test_engine.connect() as conn:
            assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == "0032"
    finally:
        models_mod.engine = orig_engine
        test_engine.dispose()
