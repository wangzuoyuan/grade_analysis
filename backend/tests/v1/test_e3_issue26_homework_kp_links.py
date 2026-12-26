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


def test_alembic_0031_to_0033_upgrade_downgrade_and_backup_restore(tmp_path: Path):
    """验证 0031→0032→0033 连续升级、旧数据兼容、重复 upgrade 幂等、WAL 备份恢复、
    downgrade 0032 严格保留 E2 共享列与数据、再升级 0033。"""
    db_file = tmp_path / "legacy_0031.sqlite"
    backup_file = tmp_path / "backup_0033.sqlite"
    url = f"sqlite:///{db_file}"

    backend_dir = Path(__file__).resolve().parents[2]
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url)

    import app.db.models as models_mod
    orig_engine = models_mod.engine
    test_engine = create_engine(url, echo=False)
    models_mod.engine = test_engine
    try:
        # 1. 从 0031 旧库升级到 0032（E2）
        command.upgrade(cfg, "0031")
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
            conn.execute(
                text(
                    "INSERT INTO ws_paper_version "
                    "(id, academic_year_id, exam_name, subject, paper_variant, version_no, status, revision_counter, stats_stale) "
                    "VALUES (1, 1, '10月月考', '物理', 'main', 1, 'confirmed', 1, 0)"
                )
            )

        # 2. 0031 -> 0032，并写入 E2 订正批次（含 source_paper_version_id 与修正快照）
        command.upgrade(cfg, "0032")
        with test_engine.begin() as conn:
            assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == "0032"
            conn.execute(
                text(
                    "INSERT INTO homework_assignment "
                    "(id, data_domain, class_ref_id, academic_year_id, subject, content, assigned_date, "
                    "batch_token, expected_members_json, revision, status, source, source_paper_version_id, correction_mode) "
                    "VALUES (2, 'teaching', 1, 1, '物理', '10月月考订正', '2026-10-11', 'tok-2', '[]', 1, 'active', 'correction', 1, 'personal_loss')"
                )
            )

        # 3. 升级 0032 → 0033 并校验幂等与 E2/旧数据完整保留
        command.upgrade(cfg, "head")
        command.upgrade(cfg, "head")  # 重复升级幂等
        with test_engine.connect() as conn:
            assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == "0033"
            tables = set(inspect(conn).get_table_names())
            assert {
                "ws_homework_correction_item",
                "ws_homework_correction_revision",
                "ws_homework_kp_link",
                "ws_paper_homework_exclusion",
                "ws_homework_kp_link_log",
            }.issubset(tables)
            cols = {c["name"] for c in inspect(conn).get_columns("homework_assignment")}
            assert "source_paper_version_id" in cols
            row1 = conn.execute(text("SELECT content, source_paper_version_id FROM homework_assignment WHERE id=1")).first()
            row2 = conn.execute(text("SELECT content, source_paper_version_id, correction_mode FROM homework_assignment WHERE id=2")).first()
            assert row1 == ("旧版作业", None)
            assert row2 == ("10月月考订正", 1, "personal_loss")
            assert conn.execute(text("PRAGMA foreign_key_check")).fetchall() == []

        # 4. 写入 0033 新数据并做 SQLite WAL 备份/恢复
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
        assert restored.execute("SELECT source_paper_version_id FROM homework_assignment WHERE id=2").fetchone()[0] == 1
        assert restored.execute("PRAGMA foreign_key_check").fetchall() == []
        restored.close()

        # 5. 降级回 0032：仅删除 E3 三表，必须保留 source_paper_version_id 与 E2 表/数据
        command.downgrade(cfg, "0032")
        with test_engine.connect() as conn:
            assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == "0032"
            tables = set(inspect(conn).get_table_names())
            assert "ws_homework_kp_link" not in tables
            assert "ws_paper_homework_exclusion" not in tables
            assert "ws_homework_kp_link_log" not in tables
            assert "ws_homework_correction_item" in tables
            assert "ws_homework_correction_revision" in tables
            cols = {c["name"] for c in inspect(conn).get_columns("homework_assignment")}
            assert "source_paper_version_id" in cols
            row2 = conn.execute(text("SELECT content, source_paper_version_id, correction_mode FROM homework_assignment WHERE id=2")).first()
            assert row2 == ("10月月考订正", 1, "personal_loss")
            assert conn.execute(text("PRAGMA foreign_key_check")).fetchall() == []

        # 6. 再升级 0033 幂等
        command.upgrade(cfg, "head")
        with test_engine.connect() as conn:
            assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == "0033"
            assert conn.execute(text("PRAGMA foreign_key_check")).fetchall() == []
    finally:
        models_mod.engine = orig_engine
        test_engine.dispose()


# ─────────────────────────── PR #50 审核意见专项回归测试 ───────────────────────────


def test_review_p1_shared_homeroom_names_and_prohibited_records_blocked(client, db_session, monkeypatch):
    """P1：共享班主任域全部学生姓名（含未关联学生）必须脱敏；自由文本含成绩/收交/评价在预览和调用两端均阻断且 0 次模型调用。"""
    env = _seed_env(db_session)
    _bind_homework_link_model(db_session)

    admin_1 = db_session.query(AdministrativeClass).filter(AdministrativeClass.academic_year_id == env["ay"].id).first()
    h_linked = db_session.query(WsStudentIdentity).filter(WsStudentIdentity.data_domain == "homeroom").first()
    # 新增一个未关联到教学班的行政班学生（必须同样纳入脱敏集合）
    h_unlinked = WsStudentIdentity(data_domain="homeroom", display_name="行政独有甲")
    db_session.add(h_unlinked)
    db_session.flush()
    db_session.add(
        Enrollment(
            admin_class_id=admin_1.id, identity_id=h_unlinked.id,
            seat_no=2, status="active", valid_from=date(2026, 9, 1),
        )
    )
    hw_hr = _add_hw(
        db_session, ay_id=env["ay"].id, class_id=admin_1.id, subject="物理",
        content="动量练习（涉及 行政生01 与 行政独有甲）",
        assigned=date(2026, 10, 15), due=date(2026, 10, 18),
        expected_ids=[h_linked.id, h_unlinked.id], token="t-hr-deid", data_domain="homeroom",
    )
    hw_prohibited = _add_hw(
        db_session, ay_id=env["ay"].id, class_id=env["tc_phys_1"].id, subject="物理",
        content="两车碰撞练习，考试成绩82分，作业缺交，评价不合格",
        assigned=date(2026, 10, 16), due=date(2026, 10, 19),
        expected_ids=[s.id for s in env["students_p1"]], token="t-prohibited",
    )
    qs = f"academic_year_id={env['ay'].id}&teaching_class_id={env['tc_phys_1'].id}&subject=物理"

    # 1. 共享行政班异名关联生 + 未关联学生姓名均被脱敏
    prev_hr = client.post(
        f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-preview?{qs}",
        json={"assignment_ids": [hw_hr.id], "window_mode": "since_last_exam"},
    )
    assert prev_hr.status_code == 200, prev_hr.text
    ser_hr = json.dumps(prev_hr.json()["outbound_payload"], ensure_ascii=False)
    assert "行政生01" not in ser_hr
    assert "行政独有甲" not in ser_hr
    assert "动量练习" in ser_hr

    # 2. 正文含成绩、缺交、评价 → 预览阻断且不泄露原文；ai-suggest 返回 422 且 0 次模型调用
    calls = []
    monkeypatch.setattr(ai, "_invoke_homework_link_model", lambda *a, **kw: calls.append((a, kw)) or "{}")

    prev_bad = client.post(
        f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-preview?{qs}",
        json={"assignment_ids": [hw_prohibited.id]},
    )
    assert prev_bad.status_code == 200, prev_bad.text
    pb = prev_bad.json()
    assert pb["blocked"] is True
    ser_bad = json.dumps(pb["outbound_payload"], ensure_ascii=False)
    assert "考试成绩82分" not in ser_bad
    assert "缺交" not in ser_bad
    assert "评价不合格" not in ser_bad

    sugg_bad = client.post(
        f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-suggest?{qs}",
        json={"assignment_ids": [hw_prohibited.id]},
    )
    assert sugg_bad.status_code == 422, sugg_bad.text
    assert sugg_bad.json()["error"] == "prohibited_outbound_content"
    assert calls == []

    # 3. 补充材料含禁止记录同样阻断且 0 次模型调用
    sugg_bad_mat = client.post(
        f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-suggest?{qs}",
        json={
            "assignment_ids": [hw_hr.id],
            "materials_by_assignment": {str(hw_hr.id): "考试成绩82分，作业缺交，评价不合格"},
        },
    )
    assert sugg_bad_mat.status_code == 422, sugg_bad_mat.text
    assert calls == []


def test_review_p2_prev_exam_class_scope_and_semester_by_exam_date(client, db_session):
    """P2：他班更近考试不得缩窄本班默认窗口；第二学期激活后复盘第一学期试卷仍取第一学期且严格在考前。"""
    from app.db.workspace_models import TeachingExamScope

    env = _seed_env(db_session)
    pids = [s.id for s in env["students_p1"]]

    # 给二班加一场 10/20 的更近考试（WsPaperVersion + TeachingExamScope）
    pv_other_cls = WsPaperVersion(
        academic_year_id=env["ay"].id, exam_name="二班随堂测", exam_date=date(2026, 10, 20),
        subject="物理", paper_variant="main", version_no=1, status="confirmed",
    )
    db_session.add(pv_other_cls)
    db_session.flush()
    db_session.add(
        WsPaperClassImport(
            paper_version_id=pv_other_cls.id, academic_year_id=env["ay"].id,
            teaching_class_id=env["tc_phys_2"].id, filename="cls2.xlsx",
            file_format="xlsx", content_digest="cls2-d", status="confirmed",
        )
    )
    db_session.add(
        TeachingExamScope(
            academic_year_id=env["ay"].id, grade=2, subject="物理",
            exam_name="二班范围测验", exam_date=date(2026, 10, 21),
            class_snapshot=[{"teaching_class_id": env["tc_phys_2"].id, "label": "高二物理2班"}],
            aggregates=[],
        )
    )
    # 1班 10/14 作业（应仍在 10/11 ~ 10/24 默认窗口内）
    hw_cls1 = _add_hw(
        db_session, ay_id=env["ay"].id, class_id=env["tc_phys_1"].id, subject="物理",
        content="一班动量练习", assigned=date(2026, 10, 14), due=date(2026, 10, 16),
        expected_ids=pids, token="t-cls1-keep",
    )
    # 激活第二学期（2027-02-01 ~ 2027-06-30），再复盘第一学期 10/25 期中考试
    sem1 = db_session.query(WsHomeworkSemester).filter(WsHomeworkSemester.academic_year_id == env["ay"].id).first()
    sem1.is_current = 0
    db_session.add(
        WsHomeworkSemester(
            academic_year_id=env["ay"].id, name="第二学期",
            start_date=date(2027, 2, 1), end_date=date(2027, 6, 30),
            is_current=1, mode="manual",
        )
    )
    hw_sem2 = _add_hw(
        db_session, ay_id=env["ay"].id, class_id=env["tc_phys_1"].id, subject="物理",
        content="第二学期未来作业", assigned=date(2027, 3, 1), due=date(2027, 3, 5),
        expected_ids=pids, token="t-sem2-future",
    )
    db_session.commit()

    qs = f"academic_year_id={env['ay'].id}&teaching_class_id={env['tc_phys_1'].id}&subject=物理"
    res_def = client.get(f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}?{qs}").json()
    assert res_def["window"]["start_date"] == "2026-10-11"
    assert res_def["window"]["prev_exam_name"] == "10月月考"
    assert hw_cls1.id in {b["assignment_id"] for b in res_def["candidate_batches"]}

    res_sem = client.get(f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}?{qs}&window_mode=semester").json()
    assert res_sem["window"]["start_date"] == "2026-09-01"
    assert res_sem["window"]["end_date"] == "2026-10-24"
    cand_sem = {b["assignment_id"] for b in res_sem["candidate_batches"]}
    assert hw_cls1.id in cand_sem
    assert hw_sem2.id not in cand_sem


def test_review_p2_merged_kp_restore_empty_hint_window_guard_and_e2_correction(client, db_session, monkeypatch):
    """P2：合并 KP 后恢复排除生效；无已确认考点的往期试卷不绕过空页码守门；
    ai-suggest 拦截窗口外批次；普通练习挂接来源试卷不误判订正而 E2 订正正确排除。"""
    env = _seed_env(db_session)
    _bind_homework_link_model(db_session)
    pids = [s.id for s in env["students_p1"]]
    qs = f"academic_year_id={env['ay'].id}&teaching_class_id={env['tc_phys_1'].id}&subject=物理"

    # 1. 排除旧 KP -> merge_kp 到新 KP -> 用新 KP id 恢复复用必须成功删除旧排除行
    kp_old = d7.create_kp(
        db_session, subject="物理", actor_teacher_id=env["teacher"].id,
        canonical_name="动量定理旧名", kp_code="PHY-OLD-01", domain="动量与冲量",
    )["id"]
    hw_m = _add_hw(
        db_session, ay_id=env["ay"].id, class_id=env["tc_phys_1"].id, subject="物理",
        content="动量专项训练", assigned=date(2026, 10, 15), due=date(2026, 10, 18),
        expected_ids=pids, token="t-merge-excl",
    )
    client.post(
        f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/manual?{qs}",
        json={"assignment_id": hw_m.id, "kp_ids": [kp_old]},
    )
    client.post(
        f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/exclusions?{qs}",
        json={"assignment_id": hw_m.id, "kp_id": kp_old, "excluded": True},
    )
    d7.merge_kp(
        db_session, subject="物理", source_kp_id=kp_old,
        target_kp_id=env["kp_momentum"], actor_teacher_id=env["teacher"].id, reason="同义合并",
    )
    assert client.get(
        f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/questions/{env['it_cur_1'].id}/batches?{qs}"
    ).json()["batches"] == []

    r_restore = client.post(
        f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/exclusions?{qs}",
        json={"assignment_id": hw_m.id, "kp_id": env["kp_momentum"], "excluded": False},
    )
    assert r_restore.status_code == 200, r_restore.text
    assert len(client.get(
        f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/questions/{env['it_cur_1'].id}/batches?{qs}"
    ).json()["batches"]) == 1

    # 2. 空页码关联「无已确认考点」的往期试卷仍触发本地拦截，0 次模型调用
    pv_empty_ref = WsPaperVersion(
        academic_year_id=env["ay"].id, exam_name="无考点往期卷", exam_date=date(2026, 10, 5),
        subject="物理", paper_variant="main", version_no=1, status="draft",
    )
    db_session.add(pv_empty_ref)
    db_session.flush()
    hw_bare_empty_ref = _add_hw(
        db_session, ay_id=env["ay"].id, class_id=env["tc_phys_1"].id, subject="物理",
        content="练习册第 42 页", assigned=date(2026, 10, 15), due=date(2026, 10, 17),
        expected_ids=pids, token="t-bare-empty-ref", source="teacher",
        source_paper_version_id=pv_empty_ref.id,
    )
    calls = []
    monkeypatch.setattr(ai, "_invoke_homework_link_model", lambda *a, **kw: calls.append((a, kw)) or "{}")
    r_bare = client.post(
        f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-suggest?{qs}",
        json={"assignment_ids": [hw_bare_empty_ref.id], "window_mode": "since_last_exam"},
    )
    assert r_bare.status_code == 200, r_bare.text
    assert r_bare.json()["model_called"] is False
    assert calls == []

    # 3. 缩小时间窗口后传入窗口外旧批次 → 422 拦截且 0 次模型调用
    hw_early = _add_hw(
        db_session, ay_id=env["ay"].id, class_id=env["tc_phys_1"].id, subject="物理",
        content="九月旧练习：动量入门", assigned=date(2026, 9, 15), due=date(2026, 9, 20),
        expected_ids=pids, token="t-out-of-win",
    )
    r_out = client.post(
        f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-suggest?{qs}",
        json={"assignment_ids": [hw_early.id], "window_mode": "since_last_exam"},
    )
    assert r_out.status_code == 422, r_out.text
    assert calls == []

    # 4. 普通练习（source='teacher'）即使关联本场试卷也不误判订正；E2 订正（correction_mode 非空）正确排除
    hw_normal_ref = _add_hw(
        db_session, ay_id=env["ay"].id, class_id=env["tc_phys_1"].id, subject="物理",
        content="参考本卷同类题练习", assigned=date(2026, 10, 18), due=date(2026, 10, 20),
        expected_ids=pids, token="t-norm-ref", source="teacher",
        source_paper_version_id=env["pv_cur"].id,
    )
    hw_e2_corr = HomeworkAssignment(
        data_domain="teaching", class_ref_id=env["tc_phys_1"].id, academic_year_id=env["ay"].id,
        subject="物理", content="E2 个人失分订正", assigned_date=date(2026, 10, 26),
        due_date=date(2026, 10, 28), batch_token="t-e2-corr",
        expected_members_json=json.dumps(pids[:2]), revision=1, status="active",
        source="teacher", correction_mode="personal_loss", source_paper_version_id=env["pv_cur"].id,
    )
    db_session.add(hw_e2_corr)
    db_session.commit()

    ws = client.get(f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}?{qs}").json()
    cand_ids = {b["assignment_id"] for b in ws["candidate_batches"]}
    excl_ids = {b["assignment_id"] for b in ws["excluded_corrections"]}
    assert hw_normal_ref.id in cand_ids
    assert hw_normal_ref.id not in excl_ids
    assert hw_e2_corr.id in excl_ids
    assert hw_e2_corr.id not in cand_ids


def test_review_6511109566_p1_subject_score_submission_status_and_stem_control(
    client, db_session, monkeypatch
):
    """PR #50 Review #6511109566 P1 #1：
    拦截学科分数、个人已交状态与“脱敏身份+裸分”组合（正文与补充材料均阻断且 0 次模型调用），
    同时保留「本题满分6分」「第2题（8分）」「限时10分钟」等正常题干分值正例。"""
    env = _seed_env(db_session)
    _bind_homework_link_model(db_session)
    pids = [s.id for s in env["students_p1"]]
    qs = f"academic_year_id={env['ay'].id}&teaching_class_id={env['tc_phys_1'].id}&subject=物理"

    hw_repro = _add_hw(
        db_session, ay_id=env["ay"].id, class_id=env["tc_phys_1"].id, subject="物理",
        content="两车碰撞练习 合成生01：物理82分，作业已交",
        assigned=date(2026, 10, 15), due=date(2026, 10, 18),
        expected_ids=pids, token="t-r6511-repro",
    )
    hw_bare_score_with_name = _add_hw(
        db_session, ay_id=env["ay"].id, class_id=env["tc_phys_1"].id, subject="物理",
        content="两车碰撞练习 合成生01：82分",
        assigned=date(2026, 10, 15), due=date(2026, 10, 18),
        expected_ids=pids, token="t-r6511-bare",
    )
    hw_subject_score_only = _add_hw(
        db_session, ay_id=env["ay"].id, class_id=env["tc_phys_1"].id, subject="物理",
        content="两车碰撞练习 物理82分",
        assigned=date(2026, 10, 15), due=date(2026, 10, 18),
        expected_ids=pids, token="t-r6511-subj",
    )
    hw_submitted_with_name = _add_hw(
        db_session, ay_id=env["ay"].id, class_id=env["tc_phys_1"].id, subject="物理",
        content="两车碰撞练习 合成生01：已交",
        assigned=date(2026, 10, 15), due=date(2026, 10, 18),
        expected_ids=pids, token="t-r6511-sub",
    )
    hw_clean = _add_hw(
        db_session, ay_id=env["ay"].id, class_id=env["tc_phys_1"].id, subject="物理",
        content="两车碰撞练习，本题满分6分，第2题（8分），限时10分钟",
        assigned=date(2026, 10, 16), due=date(2026, 10, 19),
        expected_ids=pids, token="t-r6511-clean",
    )

    calls = []

    def _fake_model(config, system_prompt, user_prompt, timeout=60.0):
        calls.append(user_prompt)
        return json.dumps(
            {
                "results": [
                    {
                        "assignment_id": hw_clean.id,
                        "matches": [
                            {
                                "kp_id": env["kp_momentum"],
                                "kp_code": "PHY-MOM-01",
                                "evidence_excerpt": "两车碰撞练习",
                                "matched_questions": ["1"],
                                "reason": "碰撞情境对应动量守恒定律",
                            }
                        ],
                        "no_match_reason": None,
                    }
                ]
            },
            ensure_ascii=False,
        )

    monkeypatch.setattr(ai, "_invoke_homework_link_model", _fake_model)

    # 1. 正文四种违规形态均必须在预览和推荐两端阻断，0 次模型调用
    for hw_bad in (hw_repro, hw_bare_score_with_name, hw_subject_score_only, hw_submitted_with_name):
        prev_r = client.post(
            f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-preview?{qs}",
            json={"assignment_ids": [hw_bad.id]},
        )
        assert prev_r.status_code == 200, prev_r.text
        pb = prev_r.json()
        assert pb["blocked"] is True, f"应阻断批次: {hw_bad.content}"
        ser = json.dumps(pb["outbound_payload"], ensure_ascii=False)
        assert "物理82分" not in ser
        assert "作业已交" not in ser
        assert "合成生01" not in ser
        assert "82分" not in ser

        sugg_r = client.post(
            f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-suggest?{qs}",
            json={"assignment_ids": [hw_bad.id]},
        )
        assert sugg_r.status_code == 422, sugg_r.text
        assert sugg_r.json()["error"] == "prohibited_outbound_content"
    assert calls == []

    # 2. 相同违规文本放入补充材料（正文干净）同样阻断，0 次模型调用
    prev_mat = client.post(
        f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-preview?{qs}",
        json={
            "assignment_ids": [hw_clean.id],
            "materials_by_assignment": {str(hw_clean.id): "两车碰撞练习 合成生01：物理82分，作业已交"},
        },
    )
    assert prev_mat.status_code == 200, prev_mat.text
    assert prev_mat.json()["blocked"] is True
    ser_mat = json.dumps(prev_mat.json()["outbound_payload"], ensure_ascii=False)
    assert "物理82分" not in ser_mat
    assert "作业已交" not in ser_mat
    assert "合成生01" not in ser_mat

    sugg_mat = client.post(
        f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-suggest?{qs}",
        json={
            "assignment_ids": [hw_clean.id],
            "materials_by_assignment": {str(hw_clean.id): "两车碰撞练习 合成生01：物理82分，作业已交"},
        },
    )
    assert sugg_mat.status_code == 422, sugg_mat.text
    assert sugg_mat.json()["error"] == "prohibited_outbound_content"
    assert calls == []

    # 3. 正常题干分值正例对照：预览不阻断，推荐返回 200 且仅调用 1 次模型
    prev_ok = client.post(
        f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-preview?{qs}",
        json={
            "assignment_ids": [hw_clean.id],
            "materials_by_assignment": {str(hw_clean.id): "第1小问满分4分，每空2分，共6分"},
        },
    )
    assert prev_ok.status_code == 200, prev_ok.text
    assert prev_ok.json()["blocked"] is False

    sugg_ok = client.post(
        f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-suggest?{qs}",
        json={
            "assignment_ids": [hw_clean.id],
            "materials_by_assignment": {str(hw_clean.id): "第1小问满分4分，每空2分，共6分"},
        },
    )
    assert sugg_ok.status_code == 200, sugg_ok.text
    assert sugg_ok.json()["model_called"] is True
    assert len(calls) == 1


def test_review_6511109566_p1_exam_name_not_leaked_outbound(client, db_session, monkeypatch):
    """PR #50 Review #6511109566 P1 #2：
    当前试卷与关联往期试卷的 exam_name / paper_variant 含姓名、学号时，绝不进入 outbound_payload 或 user_prompt。"""
    env = _seed_env(db_session)
    _bind_homework_link_model(db_session)
    pids = [s.id for s in env["students_p1"]]

    env["pv_cur"].exam_name = "合成生01补测 2026001"
    env["pv_cur"].paper_variant = "合成生01专属"
    env["pv_prev"].exam_name = "合成生02重考 2026002"
    db_session.commit()

    hw_ref = _add_hw(
        db_session, ay_id=env["ay"].id, class_id=env["tc_phys_1"].id, subject="物理",
        content="动量守恒综合练习", assigned=date(2026, 10, 15), due=date(2026, 10, 18),
        expected_ids=pids, token="t-r6511-examname", source="correction",
        source_paper_version_id=env["pv_prev"].id,
    )
    qs = f"academic_year_id={env['ay'].id}&teaching_class_id={env['tc_phys_1'].id}&subject=物理"

    prev_r = client.post(
        f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-preview?{qs}",
        json={"assignment_ids": [hw_ref.id]},
    )
    assert prev_r.status_code == 200, prev_r.text
    pb = prev_r.json()
    assert pb["blocked"] is False

    outbound = pb["outbound_payload"]
    assert "exam_name" not in outbound["paper"]
    assert "paper_variant" not in outbound["paper"]
    batch_hint = outbound["batches"][0]["linked_paper_hint"]
    assert batch_hint is not None
    assert "exam_name" not in batch_hint
    assert batch_hint["paper_version_id"] == env["pv_prev"].id

    ser_outbound = json.dumps(outbound, ensure_ascii=False)
    for forbidden in ("合成生01", "2026001", "合成生02", "2026002", "补测", "重考"):
        assert forbidden not in ser_outbound, f"outbound_payload 泄露: {forbidden}"

    captured = []

    def _fake_model(config, system_prompt, user_prompt, timeout=60.0):
        captured.append((system_prompt, user_prompt))
        return json.dumps(
            {
                "results": [
                    {
                        "assignment_id": hw_ref.id,
                        "matches": [
                            {
                                "kp_id": env["kp_momentum"],
                                "kp_code": "PHY-MOM-01",
                                "evidence_excerpt": "动量守恒综合练习",
                                "matched_questions": ["1"],
                                "reason": "匹配动量守恒定律",
                            }
                        ],
                        "no_match_reason": None,
                    }
                ]
            },
            ensure_ascii=False,
        )

    monkeypatch.setattr(ai, "_invoke_homework_link_model", _fake_model)

    sugg_r = client.post(
        f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-suggest?{qs}",
        json={"assignment_ids": [hw_ref.id]},
    )
    assert sugg_r.status_code == 200, sugg_r.text
    assert len(captured) == 1
    _sys_prompt, user_prompt = captured[0]
    for forbidden in ("合成生01", "2026001", "合成生02", "2026002", "补测", "重考"):
        assert forbidden not in user_prompt, f"user_prompt 泄露: {forbidden}"


def test_review_6511109566_outbound_identity_leak_guard():
    """最终出站载荷兜底扫描：即使未来有字段绕过单字段脱敏，也必须在本地阻断。"""
    preview = ai.build_ai_suggestion_preview(
        paper_version_id=1,
        subject="物理",
        batches_input=[
            {
                "assignment_id": 10,
                "content": "两车碰撞练习",
                "assigned_date": "2026-10-15",
                "due_date": "2026-10-18",
                "material_text": "",
                "linked_paper_hint": None,
            }
        ],
        candidate_catalog=[
            {
                "kp_id": 1,
                "kp_code": "PHY-01",
                "canonical_name": "合成生01专项考点",
                "domain": "力学",
                "aliases": [],
                "question_labels": [],
            }
        ],
        catalog_scope="paper_confirmed",
        forbidden_names={"合成生01"},
    )
    assert preview["blocked"] is True
    assert any(b["field"] == "outbound_payload" for b in preview["blocked_batches"])


def test_review_302c00a_parenthesized_score_and_identity_with_full_score_stem(
    client, db_session, monkeypatch
):
    """PR #50 复审 302c00a：
    - P1：姓名后括号内的个人成绩（如「合成生01（82分）」/「合成生01(82分)」）在正文和补充材料均阻断且 0 次模型调用；
    - P2：身份脱敏与明确题干满分语境共存（如「合成生01：本题满分6分，第2题（8分）」）不误拦；
    - 混合边界：同时出现题干满分与裸分（如「合成生01：本题满分6分，82分」）仍阻断。"""
    env = _seed_env(db_session)
    _bind_homework_link_model(db_session)
    pids = [s.id for s in env["students_p1"]]
    qs = f"academic_year_id={env['ay'].id}&teaching_class_id={env['tc_phys_1'].id}&subject=物理"

    hw_paren_cn = _add_hw(
        db_session, ay_id=env["ay"].id, class_id=env["tc_phys_1"].id, subject="物理",
        content="两车碰撞练习 合成生01（82分）",
        assigned=date(2026, 10, 15), due=date(2026, 10, 18),
        expected_ids=pids, token="t-r302c-paren-cn",
    )
    hw_paren_en = _add_hw(
        db_session, ay_id=env["ay"].id, class_id=env["tc_phys_1"].id, subject="物理",
        content="两车碰撞练习 合成生01(82分)",
        assigned=date(2026, 10, 15), due=date(2026, 10, 18),
        expected_ids=pids, token="t-r302c-paren-en",
    )
    hw_clean = _add_hw(
        db_session, ay_id=env["ay"].id, class_id=env["tc_phys_1"].id, subject="物理",
        content="两车碰撞练习 合成生01：本题满分6分，第2题（8分），限时10分钟",
        assigned=date(2026, 10, 16), due=date(2026, 10, 19),
        expected_ids=pids, token="t-r302c-clean-id",
    )
    hw_mixed = _add_hw(
        db_session, ay_id=env["ay"].id, class_id=env["tc_phys_1"].id, subject="物理",
        content="两车碰撞练习 合成生01：本题满分6分，82分",
        assigned=date(2026, 10, 16), due=date(2026, 10, 19),
        expected_ids=pids, token="t-r302c-mixed",
    )

    calls = []

    def _fake_model(config, system_prompt, user_prompt, timeout=60.0):
        calls.append(user_prompt)
        return json.dumps(
            {
                "results": [
                    {
                        "assignment_id": hw_clean.id,
                        "matches": [
                            {
                                "kp_id": env["kp_momentum"],
                                "kp_code": "PHY-MOM-01",
                                "evidence_excerpt": "两车碰撞练习",
                                "matched_questions": ["1"],
                                "reason": "碰撞情境对应动量守恒定律",
                            }
                        ],
                        "no_match_reason": None,
                    }
                ]
            },
            ensure_ascii=False,
        )

    monkeypatch.setattr(ai, "_invoke_homework_link_model", _fake_model)

    # 1. P1 反例：正文中/英文括号个人成绩均阻断且 0 次模型调用
    for hw_bad in (hw_paren_cn, hw_paren_en):
        prev_r = client.post(
            f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-preview?{qs}",
            json={"assignment_ids": [hw_bad.id]},
        )
        assert prev_r.status_code == 200, prev_r.text
        pb = prev_r.json()
        assert pb["blocked"] is True, f"应阻断批次: {hw_bad.content}"
        ser = json.dumps(pb["outbound_payload"], ensure_ascii=False)
        assert "82分" not in ser
        assert "合成生01" not in ser

        sugg_r = client.post(
            f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-suggest?{qs}",
            json={"assignment_ids": [hw_bad.id]},
        )
        assert sugg_r.status_code == 422, sugg_r.text
        assert sugg_r.json()["error"] == "prohibited_outbound_content"
    assert calls == []

    # 2. P1 反例：补充材料中/英文括号个人成绩均阻断且 0 次模型调用
    for bad_mat in ("两车碰撞练习 合成生01（82分）", "两车碰撞练习 合成生01(82分)"):
        prev_mat = client.post(
            f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-preview?{qs}",
            json={
                "assignment_ids": [hw_clean.id],
                "materials_by_assignment": {str(hw_clean.id): bad_mat},
            },
        )
        assert prev_mat.status_code == 200, prev_mat.text
        pb_m = prev_mat.json()
        assert pb_m["blocked"] is True
        ser_m = json.dumps(pb_m["outbound_payload"], ensure_ascii=False)
        assert "82分" not in ser_m
        assert "合成生01" not in ser_m

        sugg_mat = client.post(
            f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-suggest?{qs}",
            json={
                "assignment_ids": [hw_clean.id],
                "materials_by_assignment": {str(hw_clean.id): bad_mat},
            },
        )
        assert sugg_mat.status_code == 422, sugg_mat.text
        assert sugg_mat.json()["error"] == "prohibited_outbound_content"
    assert calls == []

    # 3. 混合边界反例：题干满分与裸分共存仍阻断且 0 次模型调用
    prev_mix = client.post(
        f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-preview?{qs}",
        json={"assignment_ids": [hw_mixed.id]},
    )
    assert prev_mix.status_code == 200, prev_mix.text
    assert prev_mix.json()["blocked"] is True
    assert "82分" not in json.dumps(prev_mix.json()["outbound_payload"], ensure_ascii=False)
    sugg_mix = client.post(
        f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-suggest?{qs}",
        json={"assignment_ids": [hw_mixed.id]},
    )
    assert sugg_mix.status_code == 422, sugg_mix.text
    assert sugg_mix.json()["error"] == "prohibited_outbound_content"
    assert calls == []

    # 4. P2 正例：身份脱敏与明确题干满分/括号题分共存（真正进入裸分检测分支）不误拦
    clean_mat = "合成生02：第1小问满分4分，每空2分，（1）（3分），共6分"
    prev_ok = client.post(
        f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-preview?{qs}",
        json={
            "assignment_ids": [hw_clean.id],
            "materials_by_assignment": {str(hw_clean.id): clean_mat},
        },
    )
    assert prev_ok.status_code == 200, prev_ok.text
    assert prev_ok.json()["blocked"] is False
    ser_ok = json.dumps(prev_ok.json()["outbound_payload"], ensure_ascii=False)
    assert "合成生01" not in ser_ok
    assert "合成生02" not in ser_ok
    assert "本题满分6分" in ser_ok
    assert "第2题（8分）" in ser_ok

    sugg_ok = client.post(
        f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-suggest?{qs}",
        json={
            "assignment_ids": [hw_clean.id],
            "materials_by_assignment": {str(hw_clean.id): clean_mat},
        },
    )
    assert sugg_ok.status_code == 200, sugg_ok.text
    assert sugg_ok.json()["model_called"] is True
    assert len(calls) == 1
    assert "合成生01" not in calls[0]
    assert "合成生02" not in calls[0]
    assert "本题满分6分" in calls[0]


def test_review_62863ec_omitted_unit_multi_subject_and_table_scores(
    client, db_session, monkeypatch
):
    """PR #50 复审 62863ec：
    - P1：省略“分”字的多科/单科与表格粘贴成绩（逗号、空格、制表符、竖线表格）在正文和补充材料均阻断且 0 次模型调用；
    - 脱敏提示明确提醒教师人工核对删改；
    - 正例对照：「物理第82页」「数学第95页」「物理82页」「第2题（8分）」「物理必修2」与身份脱敏共存时不误拦。"""
    env = _seed_env(db_session)
    _bind_homework_link_model(db_session)
    pids = [s.id for s in env["students_p1"]]
    qs = f"academic_year_id={env['ay'].id}&teaching_class_id={env['tc_phys_1'].id}&subject=物理"

    bad_texts = [
        ("comma", "两车碰撞练习 合成生01：物理82，数学95"),
        ("space", "两车碰撞练习 合成生01：物理 82 数学 95"),
        ("tsv", "两车碰撞练习\n物理\t数学\n合成生01\t82\t95"),
        ("pipe", "两车碰撞练习\n| 姓名 | 班级 | 物理 | 数学 |\n| 合成生01 | 高二1班 | 82 | 95 |"),
        ("single", "两车碰撞练习 合成生01：物理82"),
    ]
    bad_hws = [
        _add_hw(
            db_session, ay_id=env["ay"].id, class_id=env["tc_phys_1"].id, subject="物理",
            content=text, assigned=date(2026, 10, 15), due=date(2026, 10, 18),
            expected_ids=pids, token=f"t-r62863-{key}",
        )
        for key, text in bad_texts
    ]
    hw_clean = _add_hw(
        db_session, ay_id=env["ay"].id, class_id=env["tc_phys_1"].id, subject="物理",
        content="两车碰撞练习 合成生01：物理第82页，数学第95页，第2题（8分），物理必修2",
        assigned=date(2026, 10, 16), due=date(2026, 10, 19),
        expected_ids=pids, token="t-r62863-clean",
    )

    calls = []

    def _fake_model(config, system_prompt, user_prompt, timeout=60.0):
        calls.append(user_prompt)
        return json.dumps(
            {
                "results": [
                    {
                        "assignment_id": hw_clean.id,
                        "matches": [
                            {
                                "kp_id": env["kp_momentum"],
                                "kp_code": "PHY-MOM-01",
                                "evidence_excerpt": "两车碰撞练习",
                                "matched_questions": ["1"],
                                "reason": "碰撞情境对应动量守恒定律",
                            }
                        ],
                        "no_match_reason": None,
                    }
                ]
            },
            ensure_ascii=False,
        )

    monkeypatch.setattr(ai, "_invoke_homework_link_model", _fake_model)

    # 1. P1 反例（正文）
    for (key, _text), hw_bad in zip(bad_texts, bad_hws):
        prev_r = client.post(
            f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-preview?{qs}",
            json={"assignment_ids": [hw_bad.id]},
        )
        assert prev_r.status_code == 200, prev_r.text
        pb = prev_r.json()
        assert pb["blocked"] is True, f"正文应阻断 ({key}): {_text}"
        ser = json.dumps(pb["outbound_payload"], ensure_ascii=False)
        assert "合成生01" not in ser
        assert "82" not in ser
        assert "95" not in ser

        sugg_r = client.post(
            f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-suggest?{qs}",
            json={"assignment_ids": [hw_bad.id]},
        )
        assert sugg_r.status_code == 422, sugg_r.text
        assert sugg_r.json()["error"] == "prohibited_outbound_content"
    assert calls == []

    # 2. P1 反例（补充材料）
    for key, text in bad_texts:
        prev_mat = client.post(
            f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-preview?{qs}",
            json={
                "assignment_ids": [hw_clean.id],
                "materials_by_assignment": {str(hw_clean.id): text},
            },
        )
        assert prev_mat.status_code == 200, prev_mat.text
        pb_m = prev_mat.json()
        assert pb_m["blocked"] is True, f"材料应阻断 ({key}): {text}"
        mat_payload = pb_m["outbound_payload"]["batches"][0]["material_text"]
        assert mat_payload is None

        sugg_mat = client.post(
            f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-suggest?{qs}",
            json={
                "assignment_ids": [hw_clean.id],
                "materials_by_assignment": {str(hw_clean.id): text},
            },
        )
        assert sugg_mat.status_code == 422, sugg_mat.text
        assert sugg_mat.json()["error"] == "prohibited_outbound_content"
    assert calls == []

    # 3. 正常题干正例对照（身份脱敏 + 页码/题分/教材册别共存，不误拦）
    clean_mat = "合成生02：物理82页，数学95页，本题满分6分，限时10分钟"
    prev_ok = client.post(
        f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-preview?{qs}",
        json={
            "assignment_ids": [hw_clean.id],
            "materials_by_assignment": {str(hw_clean.id): clean_mat},
        },
    )
    assert prev_ok.status_code == 200, prev_ok.text
    po = prev_ok.json()
    assert po["blocked"] is False
    assert any("人工核对删改" in w for w in po["deid_warnings"])
    ser_ok = json.dumps(po["outbound_payload"], ensure_ascii=False)
    assert "合成生01" not in ser_ok
    assert "合成生02" not in ser_ok
    assert "物理第82页" in ser_ok
    assert "第2题（8分）" in ser_ok

    sugg_ok = client.post(
        f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-suggest?{qs}",
        json={
            "assignment_ids": [hw_clean.id],
            "materials_by_assignment": {str(hw_clean.id): clean_mat},
        },
    )
    assert sugg_ok.status_code == 200, sugg_ok.text
    assert sugg_ok.json()["model_called"] is True
    assert len(calls) == 1
    assert "合成生01" not in calls[0]
    assert "合成生02" not in calls[0]
    assert "物理第82页" in calls[0]
    assert "第2题（8分）" in calls[0]


def test_review_b23fad4_two_column_score_tables_and_page_table_control(
    client, db_session, monkeypatch
):
    """PR #50 复审 b23fad4：
    - P1：从成绩表复制「姓名 + 成绩」两列、带学科的成绩列表、无表头/用途不明两列表以及显式姓名+成绩表头（即使不在花名册）
      在正文和补充材料均阻断，预览不含原始记录，ai-suggest 返回 422 且 0 次模型调用；
    - 正例对照：页码表（如「学科\\t页码\\t分值」「练习册\\t页码」）正常放行且保留表内容。"""
    env = _seed_env(db_session)
    _bind_homework_link_model(db_session)
    pids = [s.id for s in env["students_p1"]]
    qs = f"academic_year_id={env['ay'].id}&teaching_class_id={env['tc_phys_1'].id}&subject=物理"

    bad_cases = [
        ("tsv_score", "姓名\t成绩\n合成生01\t82\n合成生02\t95"),
        ("csv_score", "姓名,得分\n合成生01,82\n合成生02,95"),
        ("subj_score_tsv", "两车碰撞练习\n姓名\t物理成绩\n合成生01\t82\n合成生02\t95"),
        ("subj_score_md", "| 序号 | 姓名 | 物理得分 |\n| --- | --- | --- |\n| 1 | 合成生01 | 82 |"),
        ("no_header", "合成生01\t82\n合成生02\t95"),
        ("unknown_header", "姓名\t本次数值\n合成生01\t82\n合成生02\t95"),
        ("unlisted_names", "姓名\t成绩\n外班甲\t82\n外班乙\t95"),
    ]
    bad_hws = [
        _add_hw(
            db_session, ay_id=env["ay"].id, class_id=env["tc_phys_1"].id, subject="物理",
            content=text, assigned=date(2026, 10, 15), due=date(2026, 10, 18),
            expected_ids=pids, token=f"t-rb23fad4-{key}",
        )
        for key, text in bad_cases
    ]
    hw_page_table = _add_hw(
        db_session, ay_id=env["ay"].id, class_id=env["tc_phys_1"].id, subject="物理",
        content="两车碰撞练习\n学科\t页码\t分值\n物理\t82\t6\n数学\t95\t8",
        assigned=date(2026, 10, 16), due=date(2026, 10, 19),
        expected_ids=pids, token="t-rb23fad4-page-table",
    )

    calls = []

    def _fake_model(config, system_prompt, user_prompt, timeout=60.0):
        calls.append(user_prompt)
        return json.dumps(
            {
                "results": [
                    {
                        "assignment_id": hw_page_table.id,
                        "matches": [
                            {
                                "kp_id": env["kp_momentum"],
                                "kp_code": "PHY-MOM-01",
                                "evidence_excerpt": "两车碰撞练习",
                                "matched_questions": ["1"],
                                "reason": "碰撞情境对应动量守恒定律",
                            }
                        ],
                        "no_match_reason": None,
                    }
                ]
            },
            ensure_ascii=False,
        )

    monkeypatch.setattr(ai, "_invoke_homework_link_model", _fake_model)

    # 1. 正文路径：7 类表格均在预览与推荐两端阻断，0 次模型调用
    for (key, _text), hw_bad in zip(bad_cases, bad_hws):
        prev_r = client.post(
            f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-preview?{qs}",
            json={"assignment_ids": [hw_bad.id]},
        )
        assert prev_r.status_code == 200, prev_r.text
        pb = prev_r.json()
        assert pb["blocked"] is True, f"正文应阻断 ({key}): {_text}"
        ser = json.dumps(pb["outbound_payload"], ensure_ascii=False)
        for forbidden in ("82", "95", "合成生01", "合成生02", "外班甲"):
            assert forbidden not in ser, f"正文预览泄露 ({key}): {forbidden}"

        sugg_r = client.post(
            f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-suggest?{qs}",
            json={"assignment_ids": [hw_bad.id]},
        )
        assert sugg_r.status_code == 422, sugg_r.text
        assert sugg_r.json()["error"] == "prohibited_outbound_content"
    assert calls == []

    # 2. 补充材料路径：7 类表格均阻断，预览 material_text 为 None，0 次模型调用
    for key, text in bad_cases:
        prev_mat = client.post(
            f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-preview?{qs}",
            json={
                "assignment_ids": [hw_page_table.id],
                "materials_by_assignment": {str(hw_page_table.id): text},
            },
        )
        assert prev_mat.status_code == 200, prev_mat.text
        pb_m = prev_mat.json()
        assert pb_m["blocked"] is True, f"材料应阻断 ({key}): {text}"
        assert pb_m["outbound_payload"]["batches"][0]["material_text"] is None

        sugg_mat = client.post(
            f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-suggest?{qs}",
            json={
                "assignment_ids": [hw_page_table.id],
                "materials_by_assignment": {str(hw_page_table.id): text},
            },
        )
        assert sugg_mat.status_code == 422, sugg_mat.text
        assert sugg_mat.json()["error"] == "prohibited_outbound_content"
    assert calls == []

    # 3. 页码表正例对照：不误拦，保留表内容，仅调用 1 次模型
    page_mat = "练习册\t页码\n物理必修2\t82"
    prev_ok = client.post(
        f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-preview?{qs}",
        json={
            "assignment_ids": [hw_page_table.id],
            "materials_by_assignment": {str(hw_page_table.id): page_mat},
        },
    )
    assert prev_ok.status_code == 200, prev_ok.text
    assert prev_ok.json()["blocked"] is False

    sugg_ok = client.post(
        f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-suggest?{qs}",
        json={
            "assignment_ids": [hw_page_table.id],
            "materials_by_assignment": {str(hw_page_table.id): page_mat},
        },
    )
    assert sugg_ok.status_code == 200, sugg_ok.text
    assert sugg_ok.json()["model_called"] is True
    assert len(calls) == 1
    assert "页码" in calls[0]
    assert "物理\\t82\\t6" in calls[0] or "物理\t82\t6" in calls[0]


def test_review_686e1aa_safe_table_isolation_and_unlisted_identity_column(
    client, db_session, monkeypatch
):
    """PR #50 复审 686e1aa：
    - P1 #1：安全页码表仅豁免其自身行，绝不豁免同一字段中的其他成绩文本或其他表块（正文与补充材料均阻断且 0 次调用）；
    - P1 #2：明确标为姓名/学号等身份列的表格（含名册外姓名与短学号）统一自动遮盖并保留页码；
      畸形错位、单行转置、评价列、用途不明数值列以及身份列页码表后附多科成绩均本地阻断且 0 次调用。"""
    env = _seed_env(db_session)
    _bind_homework_link_model(db_session)
    pids = [s.id for s in env["students_p1"]]
    qs = f"academic_year_id={env['ay'].id}&teaching_class_id={env['tc_phys_1'].id}&subject=物理"

    # P1 #1 + P1 #2 阻断反例（正文与补充材料两条路径都测）
    blocked_cases = [
        ("safe_plus_multi_blank", "学科\t页码\n物理\t42\n\n物理82，数学95", ("82", "95")),
        ("safe_plus_score_adj", "学科\t页码\n物理\t42\n姓名\t成绩\n合成生01\t82", ("82", "合成生01")),
        ("safe_plus_score_blank", "学科\t页码\n物理\t42\n\n姓名\t成绩\n外班甲\t82", ("82", "外班甲")),
        ("safe_plus_multi_noblank", "学科\t页码\n物理\t42\n两车碰撞练习 物理82，数学95", ("82", "95")),
        ("malformed_cols", "姓名\t页码\n外班甲\t42\t88", ("外班甲", "88")),
        ("single_row_transposed", "姓名\t外班甲", ("外班甲",)),
        ("eval_col", "姓名\t评价\n外班甲\t优秀", ("外班甲", "优秀")),
        ("sub_col", "姓名\t提交状态\n外班甲\t未提交", ("外班甲", "未提交")),
        ("unknown_col_unlisted", "姓名\t本次数值\n外班甲\t82", ("外班甲", "82")),
        ("id_page_plus_multi", "姓名\t页码\n外班甲\t42\n\n物理82，数学95", ("外班甲", "82", "95")),
        ("id_page_with_paren_score", "姓名\t页码\n外班甲\t第42页（82分）", ("外班甲", "82分")),
        ("safe_plus_inline_name_bare_score", "学科\t页码\n物理\t42\n姓名：外班甲 82", ("外班甲", "82")),
        ("ragged_trailing_row", "姓名\t页码\n外班甲\t42\n外班乙", ("外班甲", "外班乙")),
        ("safe_plus_inline_id_score", "学科\t页码\n物理\t42\n学号：202601 82分", ("202601", "82分")),
    ]
    blocked_hws = [
        _add_hw(
            db_session, ay_id=env["ay"].id, class_id=env["tc_phys_1"].id, subject="物理",
            content=text, assigned=date(2026, 10, 15), due=date(2026, 10, 18),
            expected_ids=pids, token=f"t-r686e1aa-bad-{key}",
        )
        for key, text, _forb in blocked_cases
    ]

    # P1 #2 可靠脱敏放行正例：名册外姓名与短学号被自动遮盖，页码保留
    redacted_ok_cases = [
        ("tsv_name_page", "姓名\t页码\n外班甲\t42", ("外班甲",)),
        ("pipe_name_page", "| 姓名 | 页码 |\n| --- | --- |\n| 外班甲 | 42 |", ("外班甲",)),
        ("csv_name_page", "姓名,页码\n外班甲,42", ("外班甲",)),
        ("tsv_id_name_page", "学号\t姓名\t页码\n202601\t外班甲\t42", ("外班甲", "202601")),
    ]
    ok_hws = [
        _add_hw(
            db_session, ay_id=env["ay"].id, class_id=env["tc_phys_1"].id, subject="物理",
            content=text, assigned=date(2026, 10, 16), due=date(2026, 10, 19),
            expected_ids=pids, token=f"t-r686e1aa-ok-{key}",
        )
        for key, text, _forb in redacted_ok_cases
    ]
    hw_anchor = _add_hw(
        db_session, ay_id=env["ay"].id, class_id=env["tc_phys_1"].id, subject="物理",
        content="两车碰撞练习", assigned=date(2026, 10, 16), due=date(2026, 10, 19),
        expected_ids=pids, token="t-r686e1aa-anchor",
    )

    calls = []

    def _fake_model(config, system_prompt, user_prompt, timeout=60.0):
        calls.append(user_prompt)
        return json.dumps({"results": []}, ensure_ascii=False)

    monkeypatch.setattr(ai, "_invoke_homework_link_model", _fake_model)

    # 1. 所有阻断反例：正文路径
    for (key, text, forbidden_tokens), hw_bad in zip(blocked_cases, blocked_hws):
        prev_r = client.post(
            f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-preview?{qs}",
            json={"assignment_ids": [hw_bad.id]},
        )
        assert prev_r.status_code == 200, prev_r.text
        pb = prev_r.json()
        assert pb["blocked"] is True, f"正文应阻断 ({key}): {text!r}"
        ser = json.dumps(pb["outbound_payload"], ensure_ascii=False)
        for tok in forbidden_tokens:
            assert tok not in ser, f"正文预览泄露 ({key}): {tok}"

        sugg_r = client.post(
            f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-suggest?{qs}",
            json={"assignment_ids": [hw_bad.id]},
        )
        assert sugg_r.status_code == 422, f"正文应返回 422 ({key}): {sugg_r.text}"
        assert sugg_r.json()["error"] == "prohibited_outbound_content"
    assert calls == []

    # 2. 所有阻断反例：补充材料路径
    for key, text, forbidden_tokens in blocked_cases:
        prev_m = client.post(
            f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-preview?{qs}",
            json={
                "assignment_ids": [hw_anchor.id],
                "materials_by_assignment": {str(hw_anchor.id): text},
            },
        )
        assert prev_m.status_code == 200, prev_m.text
        pbm = prev_m.json()
        assert pbm["blocked"] is True, f"材料应阻断 ({key}): {text!r}"
        assert pbm["outbound_payload"]["batches"][0]["material_text"] is None

        sugg_m = client.post(
            f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-suggest?{qs}",
            json={
                "assignment_ids": [hw_anchor.id],
                "materials_by_assignment": {str(hw_anchor.id): text},
            },
        )
        assert sugg_m.status_code == 422, f"材料应返回 422 ({key}): {sugg_m.text}"
        assert sugg_m.json()["error"] == "prohibited_outbound_content"
    assert calls == []

    # 3. 身份列脱敏放行正例：正文路径 & 补充材料路径
    expected_calls = 0
    for (key, text, forbidden_tokens), hw_ok in zip(redacted_ok_cases, ok_hws):
        # 正文
        prev_ok = client.post(
            f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-preview?{qs}",
            json={"assignment_ids": [hw_ok.id]},
        )
        assert prev_ok.status_code == 200, prev_ok.text
        po = prev_ok.json()
        assert po["blocked"] is False, f"正文应放行脱敏身份列页码表 ({key}): {po}"
        assert any("脱敏" in w for w in po["deid_warnings"])
        ser_ok = json.dumps(po["outbound_payload"], ensure_ascii=False)
        for tok in forbidden_tokens:
            assert tok not in ser_ok, f"正文预览泄露身份 ({key}): {tok}"
        assert "页码" in ser_ok and "42" in ser_ok

        sugg_ok = client.post(
            f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-suggest?{qs}",
            json={"assignment_ids": [hw_ok.id]},
        )
        assert sugg_ok.status_code == 200, sugg_ok.text
        expected_calls += 1
        assert len(calls) == expected_calls
        for tok in forbidden_tokens:
            assert tok not in calls[-1], f"正文 prompt 泄露身份 ({key}): {tok}"
        assert "页码" in calls[-1] and "42" in calls[-1]

        # 补充材料
        prev_mok = client.post(
            f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-preview?{qs}",
            json={
                "assignment_ids": [hw_anchor.id],
                "materials_by_assignment": {str(hw_anchor.id): text},
            },
        )
        assert prev_mok.status_code == 200, prev_mok.text
        pom = prev_mok.json()
        assert pom["blocked"] is False, f"材料应放行脱敏身份列页码表 ({key}): {pom}"
        assert any("脱敏" in w for w in pom["deid_warnings"])
        ser_mok = json.dumps(pom["outbound_payload"], ensure_ascii=False)
        for tok in forbidden_tokens:
            assert tok not in ser_mok, f"材料预览泄露身份 ({key}): {tok}"
        assert "页码" in ser_mok and "42" in ser_mok

        sugg_mok = client.post(
            f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-suggest?{qs}",
            json={
                "assignment_ids": [hw_anchor.id],
                "materials_by_assignment": {str(hw_anchor.id): text},
            },
        )
        assert sugg_mok.status_code == 200, sugg_mok.text
        expected_calls += 1
        assert len(calls) == expected_calls
        for tok in forbidden_tokens:
            assert tok not in calls[-1], f"材料 prompt 泄露身份 ({key}): {tok}"
        assert "页码" in calls[-1] and "42" in calls[-1]

    # 4. 兜底防护单元测试：直接绕过单字段脱敏传入未遮盖身份列表格，也必须被阻断
    leak_preview = ai.build_ai_suggestion_preview(
        paper_version_id=1,
        subject="物理",
        batches_input=[
            {
                "assignment_id": 10,
                "content": "两车碰撞练习",
                "assigned_date": "2026-10-15",
                "due_date": "2026-10-18",
                "material_text": "",
                "linked_paper_hint": None,
            }
        ],
        candidate_catalog=[
            {
                "kp_id": 1,
                "kp_code": "PHY-01",
                "canonical_name": "姓名\t页码\n外班甲\t42",
                "domain": "力学",
                "aliases": [],
                "question_labels": [],
            }
        ],
        catalog_scope="paper_confirmed",
        forbidden_names=set(),
    )
    assert leak_preview["blocked"] is True
    assert any(b["field"] == "outbound_payload" for b in leak_preview["blocked_batches"])


def test_review_e644d0e_cell_level_safe_column_monotonicity(
    client, db_session, monkeypatch
):
    """PR #50 复审 e644d0e：
    - P1：安全列（页码/题号/分值）只豁免自身纯数值单元格，绝不掩盖同行备注列等自由文本中的个人成绩；
    - 单调性：加入、移除、调换安全列顺序，阻断结果完全一致（正文与补充材料均 blocked=true、422、0 次模型调用）；
    - 自审补强：无姓名列但有显式成绩列/多科列表、备注列含无单位小测/多裸分、页码单元格夹带自由文本均阻断；
    - 正常正例：安全列 + 正常题干备注 + 身份脱敏（含备注内重复出现名册外姓名同步遮盖）正常放行。"""
    env = _seed_env(db_session)
    _bind_homework_link_model(db_session)
    pids = [s.id for s in env["students_p1"]]
    qs = f"academic_year_id={env['ay'].id}&teaching_class_id={env['tc_phys_1'].id}&subject=物理"

    blocked_cases = [
        ("base_name_note", "姓名\t备注\n外班甲\t物理82，数学95", ("外班甲", "82", "95")),
        ("with_page_mid", "姓名\t页码\t备注\n外班甲\t42\t物理82，数学95", ("外班甲", "82", "95")),
        ("page_first", "页码\t姓名\t备注\n42\t外班甲\t物理82，数学95", ("外班甲", "82", "95")),
        ("page_last", "姓名\t备注\t页码\n外班甲\t物理82，数学95\t42", ("外班甲", "82", "95")),
        ("multi_safe_cols", "序号\t姓名\t页码\t题号\t备注\n1\t外班甲\t42\t3\t物理82，数学95", ("外班甲", "82", "95")),
        ("pipe_with_page", "| 姓名 | 页码 | 备注 |\n| --- | --- | --- |\n| 外班甲 | 42 | 物理82，数学95 |", ("外班甲", "82", "95")),
        ("single_subj_note", "姓名\t页码\t备注\n外班甲\t42\t物理82", ("外班甲", "82")),
        ("quiz_bare_note", "姓名\t页码\t备注\n外班甲\t42\t小测82", ("外班甲", "82")),
        ("multi_bare_note", "姓名\t页码\t备注\n外班甲\t42\t本次 82，95", ("外班甲", "82", "95")),
        ("no_name_explicit_score", "学科\t页码\t成绩\n物理\t42\t82", ("82",)),
        ("no_name_multi_subj", "物理\t数学\n82\t95", ("82", "95")),
        ("no_name_page_note", "页码\t备注\n42\t物理82，数学95", ("82", "95")),
        ("page_cell_free_text", "姓名\t页码\n外班甲\t42 物理82，数学95", ("外班甲", "82", "95")),
        ("page_cell_quiz_bare", "姓名\t页码\n外班甲\t42 本次 82，95", ("外班甲", "82", "95")),
        ("safe_noblank_4col_multi", "学科\t页码\n物理\t42\n物理\t82\t数学\t95", ("82", "95")),
        ("no_name_paren_score_col", "学科\t页码\t成绩（100分）\n物理\t42\t82", ("82",)),
        ("colon_header_name_score", "姓名：\t成绩：\n外班甲\t82", ("外班甲", "82")),
    ]
    blocked_hws = [
        _add_hw(
            db_session, ay_id=env["ay"].id, class_id=env["tc_phys_1"].id, subject="物理",
            content=text, assigned=date(2026, 10, 15), due=date(2026, 10, 18),
            expected_ids=pids, token=f"t-re644-bad-{key}",
        )
        for key, text, _forb in blocked_cases
    ]

    ok_cases = [
        (
            "name_page_stem_note",
            "姓名\t页码\t备注\n外班甲\t42\t两车碰撞练习，本题满分6分，第2题（8分）",
            ("外班甲",),
            ("42", "本题满分6分", "第2题（8分）"),
        ),
        (
            "dup_unlisted_name_in_note",
            "姓名\t页码\t题号\t备注\n外班甲\t42\t3\t请外班甲完成物理必修2第42页",
            ("外班甲",),
            ("42", "3", "物理必修2第42页"),
        ),
        (
            "subj_page_points_stem_note",
            "学科\t页码\t分值\t备注\n物理\t82\t6\t两车碰撞练习，第2题（8分）",
            (),
            ("82", "6", "第2题（8分）"),
        ),
    ]
    ok_hws = [
        _add_hw(
            db_session, ay_id=env["ay"].id, class_id=env["tc_phys_1"].id, subject="物理",
            content=text, assigned=date(2026, 10, 16), due=date(2026, 10, 19),
            expected_ids=pids, token=f"t-re644-ok-{key}",
        )
        for key, text, _forb, _keep in ok_cases
    ]
    hw_anchor = _add_hw(
        db_session, ay_id=env["ay"].id, class_id=env["tc_phys_1"].id, subject="物理",
        content="两车碰撞练习", assigned=date(2026, 10, 16), due=date(2026, 10, 19),
        expected_ids=pids, token="t-re644-anchor",
    )

    calls = []

    def _fake_model(config, system_prompt, user_prompt, timeout=60.0):
        calls.append(user_prompt)
        return json.dumps({"results": []}, ensure_ascii=False)

    monkeypatch.setattr(ai, "_invoke_homework_link_model", _fake_model)

    # 1. 所有阻断反例：正文路径
    for (key, text, forbidden_tokens), hw_bad in zip(blocked_cases, blocked_hws):
        prev_r = client.post(
            f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-preview?{qs}",
            json={"assignment_ids": [hw_bad.id]},
        )
        assert prev_r.status_code == 200, prev_r.text
        pb = prev_r.json()
        assert pb["blocked"] is True, f"正文应阻断 ({key}): {text!r}"
        ser = json.dumps(pb["outbound_payload"], ensure_ascii=False)
        for tok in forbidden_tokens:
            assert tok not in ser, f"正文预览泄露 ({key}): {tok}"

        sugg_r = client.post(
            f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-suggest?{qs}",
            json={"assignment_ids": [hw_bad.id]},
        )
        assert sugg_r.status_code == 422, f"正文应返回 422 ({key}): {sugg_r.text}"
        assert sugg_r.json()["error"] == "prohibited_outbound_content"
    assert calls == []

    # 2. 所有阻断反例：补充材料路径
    for key, text, _forbidden_tokens in blocked_cases:
        prev_m = client.post(
            f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-preview?{qs}",
            json={
                "assignment_ids": [hw_anchor.id],
                "materials_by_assignment": {str(hw_anchor.id): text},
            },
        )
        assert prev_m.status_code == 200, prev_m.text
        pbm = prev_m.json()
        assert pbm["blocked"] is True, f"材料应阻断 ({key}): {text!r}"
        assert pbm["outbound_payload"]["batches"][0]["material_text"] is None

        sugg_m = client.post(
            f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-suggest?{qs}",
            json={
                "assignment_ids": [hw_anchor.id],
                "materials_by_assignment": {str(hw_anchor.id): text},
            },
        )
        assert sugg_m.status_code == 422, f"材料应返回 422 ({key}): {sugg_m.text}"
        assert sugg_m.json()["error"] == "prohibited_outbound_content"
    assert calls == []

    # 3. 正例对照：正文路径 & 补充材料路径
    expected_calls = 0
    for (key, text, forbidden_tokens, must_keep), hw_ok in zip(ok_cases, ok_hws):
        for payload, mode in (
            ({"assignment_ids": [hw_ok.id]}, "content"),
            (
                {
                    "assignment_ids": [hw_anchor.id],
                    "materials_by_assignment": {str(hw_anchor.id): text},
                },
                "material",
            ),
        ):
            prev_ok = client.post(
                f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-preview?{qs}",
                json=payload,
            )
            assert prev_ok.status_code == 200, prev_ok.text
            po = prev_ok.json()
            assert po["blocked"] is False, f"{mode} 应放行 ({key}): {po}"
            ser_ok = json.dumps(po["outbound_payload"], ensure_ascii=False)
            for tok in forbidden_tokens:
                assert tok not in ser_ok, f"{mode} 预览泄露 ({key}): {tok}"
            for tok in must_keep:
                assert tok in ser_ok, f"{mode} 预览丢失 ({key}): {tok}"

            sugg_ok = client.post(
                f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-suggest?{qs}",
                json=payload,
            )
            assert sugg_ok.status_code == 200, sugg_ok.text
            expected_calls += 1
            assert len(calls) == expected_calls
            for tok in forbidden_tokens:
                assert tok not in calls[-1], f"{mode} prompt 泄露 ({key}): {tok}"
            for tok in must_keep:
                assert tok in calls[-1], f"{mode} prompt 丢失 ({key}): {tok}"


def test_review_e3e6920_request_wide_identity_propagation_and_short_ids(
    client, db_session, monkeypatch
):
    """PR #50 复审 e3e6920：
    - 同批次跨字段双向脱敏（正文表格→补充材料，及对调）；
    - 跨批次且交换批次顺序（[A, B] 与 [B, A]）；
    - 跨字段/跨批次发现名册外姓名后联动触发成绩阻断（422、0 次模型调用）；
    - 畸形被阻断批次中发现的姓名仍同步遮盖同请求其他批次预览；
    - 短学号跨字段/跨批次传播与 WsStudentAlias 数据库短学号脱敏及阻断。"""
    from app.db.workspace_models import WsStudentAlias

    env = _seed_env(db_session)
    _bind_homework_link_model(db_session)
    pids = [s.id for s in env["students_p1"]]
    qs = f"academic_year_id={env['ay'].id}&teaching_class_id={env['tc_phys_1'].id}&subject=物理"

    # 为合成生01添加 6 位短学号别名（低于原 7 位长数字正则阈值）
    db_session.add(
        WsStudentAlias(
            identity_id=pids[0],
            alias_value="202609",
            data_domain="teaching",
            alias_scope="none",
        )
    )
    db_session.commit()

    hw_table = _add_hw(
        db_session, ay_id=env["ay"].id, class_id=env["tc_phys_1"].id, subject="物理",
        content="两车碰撞练习\n姓名\t页码\n外班甲\t42",
        assigned=date(2026, 10, 15), due=date(2026, 10, 18),
        expected_ids=pids, token="t-re3e-table",
    )
    hw_plain = _add_hw(
        db_session, ay_id=env["ay"].id, class_id=env["tc_phys_1"].id, subject="物理",
        content="外班甲做碰撞题",
        assigned=date(2026, 10, 15), due=date(2026, 10, 18),
        expected_ids=pids, token="t-re3e-plain",
    )
    hw_score_unlisted = _add_hw(
        db_session, ay_id=env["ay"].id, class_id=env["tc_phys_1"].id, subject="物理",
        content="外班甲：物理82",
        assigned=date(2026, 10, 15), due=date(2026, 10, 18),
        expected_ids=pids, token="t-re3e-score-unlisted",
    )
    hw_malformed = _add_hw(
        db_session, ay_id=env["ay"].id, class_id=env["tc_phys_1"].id, subject="物理",
        content="姓名\t页码\n外班甲\t42\t88",
        assigned=date(2026, 10, 15), due=date(2026, 10, 18),
        expected_ids=pids, token="t-re3e-malformed",
    )
    hw_id_table = _add_hw(
        db_session, ay_id=env["ay"].id, class_id=env["tc_phys_1"].id, subject="物理",
        content="两车碰撞练习\n学号\t页码\n202601\t42",
        assigned=date(2026, 10, 16), due=date(2026, 10, 19),
        expected_ids=pids, token="t-re3e-id-table",
    )
    hw_id_plain = _add_hw(
        db_session, ay_id=env["ay"].id, class_id=env["tc_phys_1"].id, subject="物理",
        content="202601做碰撞题",
        assigned=date(2026, 10, 16), due=date(2026, 10, 19),
        expected_ids=pids, token="t-re3e-id-plain",
    )
    hw_alias_score = _add_hw(
        db_session, ay_id=env["ay"].id, class_id=env["tc_phys_1"].id, subject="物理",
        content="两车碰撞练习 202609：物理82",
        assigned=date(2026, 10, 16), due=date(2026, 10, 19),
        expected_ids=pids, token="t-re3e-alias-score",
    )
    hw_alias_ok = _add_hw(
        db_session, ay_id=env["ay"].id, class_id=env["tc_phys_1"].id, subject="物理",
        content="两车碰撞练习 202609 需复习",
        assigned=date(2026, 10, 16), due=date(2026, 10, 19),
        expected_ids=pids, token="t-re3e-alias-ok",
    )

    calls = []

    def _fake_model(config, system_prompt, user_prompt, timeout=60.0):
        calls.append(user_prompt)
        return json.dumps({"results": []}, ensure_ascii=False)

    monkeypatch.setattr(ai, "_invoke_homework_link_model", _fake_model)

    # 1. 同批次双向跨字段脱敏（正文表格→材料、材料表格→正文）
    cross_field_ok = [
        (
            "content_to_material",
            {
                "assignment_ids": [hw_table.id],
                "materials_by_assignment": {str(hw_table.id): "外班甲做碰撞题"},
            },
            ("外班甲",),
            ("页码", "42", "做碰撞题"),
        ),
        (
            "material_to_content",
            {
                "assignment_ids": [hw_plain.id],
                "materials_by_assignment": {str(hw_plain.id): "两车碰撞练习\n姓名\t页码\n外班甲\t42"},
            },
            ("外班甲",),
            ("页码", "42", "做碰撞题"),
        ),
        # 2. 跨批次且交换顺序 [A, B] 与 [B, A]
        (
            "cross_batch_AB",
            {"assignment_ids": [hw_table.id, hw_plain.id]},
            ("外班甲",),
            ("页码", "42", "做碰撞题"),
        ),
        (
            "cross_batch_BA",
            {"assignment_ids": [hw_plain.id, hw_table.id]},
            ("外班甲",),
            ("页码", "42", "做碰撞题"),
        ),
        # 3. 短学号跨字段/跨批次（正文→材料、材料→正文、数据库别名）
        (
            "short_id_content_to_mat",
            {
                "assignment_ids": [hw_id_table.id],
                "materials_by_assignment": {str(hw_id_table.id): "202601做碰撞题"},
            },
            ("202601",),
            ("页码", "42", "做碰撞题"),
        ),
        (
            "short_id_mat_to_content",
            {
                "assignment_ids": [hw_id_plain.id],
                "materials_by_assignment": {str(hw_id_plain.id): "两车碰撞练习\n学号\t页码\n202601\t42"},
            },
            ("202601",),
            ("页码", "42", "做碰撞题"),
        ),
        (
            "short_id_cross_batch_BA",
            {"assignment_ids": [hw_id_plain.id, hw_id_table.id]},
            ("202601",),
            ("页码", "42", "做碰撞题"),
        ),
        (
            "db_alias_redacted_ok",
            {"assignment_ids": [hw_alias_ok.id]},
            ("202609",),
            ("两车碰撞练习", "需复习"),
        ),
    ]
    expected_calls = 0
    for key, payload, forbidden_tokens, must_keep in cross_field_ok:
        prev_r = client.post(
            f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-preview?{qs}",
            json=payload,
        )
        assert prev_r.status_code == 200, prev_r.text
        pr = prev_r.json()
        assert pr["blocked"] is False, f"应放行 ({key}): {pr}"
        ser = json.dumps(pr["outbound_payload"], ensure_ascii=False)
        for tok in forbidden_tokens:
            assert tok not in ser, f"预览泄露 ({key}): {tok} in {ser}"
        for tok in must_keep:
            assert tok in ser, f"预览丢失 ({key}): {tok}"

        sugg_r = client.post(
            f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-suggest?{qs}",
            json=payload,
        )
        assert sugg_r.status_code == 200, f"应返回 200 ({key}): {sugg_r.text}"
        expected_calls += 1
        assert len(calls) == expected_calls
        for tok in forbidden_tokens:
            assert tok not in calls[-1], f"prompt 泄露 ({key}): {tok}"
        for tok in must_keep:
            assert tok in calls[-1], f"prompt 丢失 ({key}): {tok}"

    # 4. 跨字段/跨批次发现姓名或数据库短学号后联动阻断成绩（422、不新增模型调用）
    calls_before_blocked = len(calls)
    blocked_cross_cases = [
        (
            "cross_field_score_block",
            {
                "assignment_ids": [hw_table.id],
                "materials_by_assignment": {str(hw_table.id): "外班甲：物理82"},
            },
            ("外班甲", "82"),
        ),
        (
            "cross_batch_score_block_BA",
            {"assignment_ids": [hw_score_unlisted.id, hw_table.id]},
            ("外班甲", "82"),
        ),
        (
            "malformed_masks_other_batch_AB",
            {"assignment_ids": [hw_malformed.id, hw_plain.id]},
            ("外班甲", "88"),
        ),
        (
            "malformed_masks_other_batch_BA",
            {"assignment_ids": [hw_plain.id, hw_malformed.id]},
            ("外班甲", "88"),
        ),
        (
            "db_alias_blocks_score",
            {"assignment_ids": [hw_alias_score.id]},
            ("202609", "82"),
        ),
    ]
    for key, payload, forbidden_tokens in blocked_cross_cases:
        prev_b = client.post(
            f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-preview?{qs}",
            json=payload,
        )
        assert prev_b.status_code == 200, prev_b.text
        pb = prev_b.json()
        assert pb["blocked"] is True, f"应阻断 ({key}): {pb}"
        ser_b = json.dumps(pb["outbound_payload"], ensure_ascii=False)
        for tok in forbidden_tokens:
            assert tok not in ser_b, f"阻断预览泄露 ({key}): {tok} in {ser_b}"

        sugg_b = client.post(
            f"/api/v1/teaching/homework-links/papers/{env['pv_cur'].id}/ai-suggest?{qs}",
            json=payload,
        )
        assert sugg_b.status_code == 422, f"应返回 422 ({key}): {sugg_b.text}"
        assert sugg_b.json()["error"] == "prohibited_outbound_content"
    assert len(calls) == calls_before_blocked
