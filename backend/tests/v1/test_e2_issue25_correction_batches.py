"""E2 (#25) 自动化测试：从试卷或个人错题布置订正、保存应交名单和逐人题单快照。

覆盖验收与回归：
1. 两人错题不同、一人全对：personal_loss 只产生 1 个批次、2 人应交，分别看到自己的冻结题单，
   全对学生默认排除并给出原因；full_paper 按实际范围选人（全班/子集）；selected_units 精准分配；
   无明细时普通订正（source='correction', correction_mode='manual'）仍可登记且无需种类/专题。
2. 取消预览（零写入 + confirm 409）、重复点击/超时重试幂等（仅 1 批次）、并发改分（revision_counter
   递增与原地 data_fingerprint 变化均 409 零写入）、转班（预览→确认间 409；确认后原班快照不受影响
   且新班 404）、撤销（无编辑干净删除且不动原成绩；已改对或改提交状态后 409 冲突清单）。
3. 提交状态（HomeworkSubmission）与逐题改对状态（WsHomeworkCorrectionItem.correction_status）
   严格分离，互不静默修改，且原考试成绩（WsPaperItemScore / ScoreFact）保持不变。
4. 重新核分差异预览与教师确认同步：确认前原快照不变；确认后递增 snapshot_version，保留历史
   移出题目（is_active=0）、存活题目的逐题改对状态与已交/请假/已编辑提交状态；支持 subset 成员
   转班后仍可安全预览同步差异。
5. 考后订正不混入本场考前作业（homework_correlation / diagnosis correlation / student_homework），
   但第一场考后订正在第二场考前窗口仍正常计入；他班、他科、跨域 homeroom 均无法读取题单（404）。
6. 旧库迁移与恢复：0031 → 0032 升级兼容旧 homework_type 与 C1 content 批次、重复升级幂等、
   SQLite 备份恢复完整性与 foreign_key_check、downgrade 0031 → upgrade head 可逆。

全部使用隔离临时 EXAM_TRACKER_DIR / EXAM_TRACKER_BACKUP_DIR 与 100% 合成数据。
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

from app.db.models import SessionLocal
from app.db.workspace_models import (
    AcademicYear,
    AdministrativeClass,
    Enrollment,
    HomeworkAssignment,
    HomeworkSubmission,
    HomeroomTeachingLink,
    LinkedStudent,
    ScoreFact,
    TeachingClass,
    TeachingClassMember,
    WorkspaceExamEvent,
    WsHomeworkCorrectionItem,
    WsHomeworkCorrectionRevision,
    WsPaperClassImport,
    WsPaperItemGroup,
    WsPaperItemScore,
    WsPaperScoringItem,
    WsPaperStudentResponse,
    WsPaperVersion,
    WsStudentAlias,
    WsStudentIdentity,
)

BACKEND_DIR = Path(__file__).resolve().parents[2]
API_HW = "/api/v1/homework"


def _seed_physics_env(db, *, tag="e2", extra_students=None):
    """创建隔离合成教学环境：高二物理1班（3人：张明/李华/王芳 + 可选额外学生）、
    高二物理2班（1人）、高二化学1班（1人）、高二1班行政班（与物理1班建立共享关联）。"""
    ay = AcademicYear(name=f"2026-2027-{tag}", start_date=date(2026, 9, 1), end_date=date(2027, 7, 1))
    db.add(ay)
    db.flush()

    ev1 = WorkspaceExamEvent(academic_year_id=ay.id, grade=2, exam_name="期中测试")
    ev2 = WorkspaceExamEvent(academic_year_id=ay.id, grade=2, exam_name="期末测试")
    db.add_all([ev1, ev2])
    db.flush()

    cls1 = TeachingClass(academic_year_id=ay.id, subject="物理", grade=2, label="高二物理1班")
    cls2 = TeachingClass(academic_year_id=ay.id, subject="物理", grade=2, label="高二物理2班")
    cls_chem = TeachingClass(academic_year_id=ay.id, subject="化学", grade=2, label="高二化学1班")
    adm = AdministrativeClass(academic_year_id=ay.id, grade=2, class_num=1, label="高二1班")
    db.add_all([cls1, cls2, cls_chem, adm])
    db.flush()

    def _add_t_student(cls, name, sid, exam_date=date(2026, 11, 10), score=80.0, ev=ev1):
        ident = WsStudentIdentity(data_domain="teaching", display_name=name)
        db.add(ident)
        db.flush()
        db.add(
            WsStudentAlias(
                identity_id=ident.id,
                alias_value=sid,
                data_domain="teaching",
                academic_year_id=ay.id,
                alias_scope=str(ay.id),
            )
        )
        db.add(
            TeachingClassMember(
                teaching_class_id=cls.id,
                identity_id=ident.id,
                valid_from=date(2026, 9, 1),
            )
        )
        db.add(
            ScoreFact(
                data_domain="teaching",
                academic_year_id=ay.id,
                subject=cls.subject,
                exam_event_id=ev.id,
                exam_name=ev.exam_name,
                exam_date=exam_date,
                class_ref_id=cls.id,
                identity_id=ident.id,
                score=score,
            )
        )
        return ident.id

    s_zhang = _add_t_student(cls1, "张明", "T001", score=60.0)
    s_li = _add_t_student(cls1, "李华", "T002", score=70.0)
    s_wang = _add_t_student(cls1, "王芳", "T003", score=100.0)
    extras = []
    for i, (nm, sid) in enumerate(extra_students or [], start=4):
        extras.append(_add_t_student(cls1, nm, sid, score=75.0 + i))

    s_other_cls = _add_t_student(cls2, "赵六", "T101", score=80.0)
    s_other_subj = _add_t_student(cls_chem, "孙七", "C001", score=85.0)

    # 行政班映射张明，测试跨域不能读订正题单
    h_zhang = WsStudentIdentity(data_domain="homeroom", display_name="张明")
    db.add(h_zhang)
    db.flush()
    db.add(
        WsStudentAlias(
            identity_id=h_zhang.id,
            alias_value="H001",
            data_domain="homeroom",
            academic_year_id=ay.id,
            alias_scope=str(ay.id),
        )
    )
    db.add(
        Enrollment(
            admin_class_id=adm.id,
            identity_id=h_zhang.id,
            valid_from=date(2026, 9, 1),
            status="active",
        )
    )
    link = HomeroomTeachingLink(
        academic_year_id=ay.id,
        admin_class_id=adm.id,
        teaching_class_id=cls1.id,
        subject="物理",
        valid_from=date(2026, 9, 1),
        share_categories="roster,current_subject_homework",
        status="active",
        version=1,
    )
    db.add(link)
    db.flush()
    db.add(
        LinkedStudent(
            link_id=link.id,
            homeroom_identity_id=h_zhang.id,
            teaching_identity_id=s_zhang,
            confirm_basis="manual_confirm:2026-09",
        )
    )
    db.commit()

    return {
        "ay_id": ay.id,
        "ev1_id": ev1.id,
        "ev2_id": ev2.id,
        "cls1_id": cls1.id,
        "cls2_id": cls2.id,
        "cls_chem_id": cls_chem.id,
        "adm_id": adm.id,
        "s_zhang": s_zhang,
        "s_li": s_li,
        "s_wang": s_wang,
        "extras": extras,
        "s_other_cls": s_other_cls,
        "s_other_subj": s_other_subj,
        "h_zhang": h_zhang.id,
    }


def _seed_paper(db, env, *, exam_date=date(2026, 11, 10), rev=1):
    """Q1(满分4), Q2(满分6), Q3(满分10)：
    - 张明：Q1=0(失4), Q2=6(满), Q3=6(失4) -> 错题 Q1, Q3
    - 李华：Q1=4(满), Q2=2(失4), Q3=10(满) -> 错题 Q2
    - 王芳：Q1=4(满), Q2=6(满), Q3=10(满) -> 全对（无失分）
    """
    pv = WsPaperVersion(
        academic_year_id=env["ay_id"],
        exam_event_id=env["ev1_id"],
        exam_name="期中测试",
        exam_date=exam_date,
        subject="物理",
        paper_variant="A卷",
        version_no=1,
        revision_counter=rev,
        status="confirmed",
    )
    db.add(pv)
    db.flush()

    ci = WsPaperClassImport(
        paper_version_id=pv.id,
        teaching_class_id=env["cls1_id"],
        academic_year_id=env["ay_id"],
        exam_event_id=env["ev1_id"],
        filename="synthetic_scores.xlsx",
        file_format="xlsx",
        content_digest="digest-v1",
        status="confirmed",
    )
    db.add(ci)
    db.flush()

    it1 = WsPaperScoringItem(
        paper_version_id=pv.id,
        item_id="q1",
        col_key="c1",
        source_col_index=1,
        source_label="第1题",
        question_no="1",
        max_points=4.0,
        max_points_source="paper_text",
        max_points_evidence="卷面第1页标注4分",
        paper_path="P1",
        reference_answer="B",
        primary_kp="牛顿第二定律",
        review_status="confirmed",
        scoring_mode="regular",
        sort_order=1,
    )
    it2 = WsPaperScoringItem(
        paper_version_id=pv.id,
        item_id="q2",
        col_key="c2",
        source_col_index=2,
        source_label="第2题",
        question_no="2",
        max_points=6.0,
        max_points_source="paper_text",
        max_points_evidence="卷面第1页标注6分",
        paper_path="P1",
        reference_answer="C",
        primary_kp="动能定理",
        review_status="confirmed",
        scoring_mode="regular",
        sort_order=2,
    )
    it3 = WsPaperScoringItem(
        paper_version_id=pv.id,
        item_id="q3",
        col_key="c3",
        source_col_index=3,
        source_label="第3题",
        question_no="3",
        max_points=10.0,
        max_points_source="teacher_manual",
        max_points_evidence="评分细则10分",
        paper_path="P2",
        reference_answer="v=2m/s",
        primary_kp="动量守恒",
        review_status="confirmed",
        scoring_mode="regular",
        sort_order=3,
    )
    db.add_all([it1, it2, it3])
    db.flush()

    score_map = {
        env["s_zhang"]: ("张明", "T001", [(it1, 0.0, "zero", "A"), (it2, 6.0, "scored", "C"), (it3, 6.0, "scored", "v=1m/s")]),
        env["s_li"]: ("李华", "T002", [(it1, 4.0, "scored", "B"), (it2, 2.0, "scored", "D"), (it3, 10.0, "scored", "v=2m/s")]),
        env["s_wang"]: ("王芳", "T003", [(it1, 4.0, "scored", "B"), (it2, 6.0, "scored", "C"), (it3, 10.0, "scored", "v=2m/s")]),
    }
    created_scores = {}
    for row_idx, (pid, (nm, sid, tuples)) in enumerate(score_map.items(), start=1):
        resp = WsPaperStudentResponse(
            paper_version_id=pv.id,
            class_import_id=ci.id,
            teaching_class_id=env["cls1_id"],
            identity_id=pid,
            row_index=row_idx,
            student_name=nm,
            student_id_text=sid,
            match_status="matched",
            row_status="committed",
            reported_total=sum(t[1] for t in tuples),
        )
        db.add(resp)
        db.flush()
        for it, sc, st, ans in tuples:
            row = WsPaperItemScore(
                paper_version_id=pv.id,
                response_id=resp.id,
                scoring_item_id=it.id,
                identity_id=pid,
                score=sc,
                score_status=st,
                raw_answer=ans,
                raw_score_text=str(int(sc)),
            )
            db.add(row)
            db.flush()
            created_scores[(pid, it.item_id)] = row.id

    db.commit()
    return {"pv_id": pv.id, "ci_id": ci.id, "items": {"q1": it1.id, "q2": it2.id, "q3": it3.id}, "scores": created_scores}


def test_personal_loss_single_batch_and_full_paper_and_manual(client):
    db = SessionLocal()
    try:
        env = _seed_physics_env(db, tag="t1")
        paper = _seed_paper(db, env)
    finally:
        db.close()

    # 1. 查询可关联试卷
    r_papers = client.get(
        f"{API_HW}/correction/papers",
        params={"teaching_class_id": env["cls1_id"], "academic_year_id": env["ay_id"], "subject": "物理"},
    )
    assert r_papers.status_code == 200, r_papers.text
    papers = r_papers.json()["papers"]
    assert len(papers) == 1
    assert papers[0]["id"] == paper["pv_id"]
    assert len(papers[0]["units"]) == 3

    # 2. personal_loss 预览：两人错题不同、王芳全对默认排除
    r_prev = client.post(
        f"{API_HW}/correction/preview",
        json={
            "teaching_class_id": env["cls1_id"],
            "academic_year_id": env["ay_id"],
            "subject": "物理",
            "paper_version_id": paper["pv_id"],
            "correction_mode": "personal_loss",
            "assigned_date": "2026-11-11",
        },
    )
    assert r_prev.status_code == 200, r_prev.text
    prev = r_prev.json()
    assert prev["can_confirm"] is True
    assert prev["expected_student_count"] == 2
    assert prev["excluded_student_count"] == 1
    assert prev["excluded_students"][0]["identity_id"] == env["s_wang"]
    by_pid = {s["identity_id"]: s for s in prev["students"]}
    assert [it["item_id"] for it in by_pid[env["s_zhang"]]["items"]] == ["q1", "q3"]
    assert [it["item_id"] for it in by_pid[env["s_li"]]["items"]] == ["q2"]

    # 确认创建：仅产生 1 个批次，2 名应交
    r_conf = client.post(f"{API_HW}/correction/confirm", json={"token": prev["token"]})
    assert r_conf.status_code == 200, r_conf.text
    conf = r_conf.json()
    assert conf["expected_count"] == 2
    assert conf["total_item_count"] == 3
    assert conf["idempotent_replay"] is False
    aid = conf["assignment_id"]

    # DB 核验：仅 1 个 HomeworkAssignment，homework_type 为 NULL，source='correction'
    db = SessionLocal()
    try:
        rows = db.query(HomeworkAssignment).filter(HomeworkAssignment.source == "correction").all()
        assert len(rows) == 1
        assert rows[0].homework_type is None
        assert rows[0].source_paper_version_id == paper["pv_id"]
        assert rows[0].correction_mode == "personal_loss"
    finally:
        db.close()

    # 分别查看各自题单；王芳（全对未应交）返回 404
    r_z = client.get(
        f"{API_HW}/assignments/{aid}/students/{env['s_zhang']}/correction-items",
        params={"mode": "teaching", "teaching_class_id": env["cls1_id"], "academic_year_id": env["ay_id"], "subject": "物理"},
    )
    assert r_z.status_code == 200, r_z.text
    assert [x["label"] for x in r_z.json()["items"]] == ["1", "3"] or len(r_z.json()["items"]) == 2
    assert r_z.json()["items"][0]["primary_kp_snapshot"] == "牛顿第二定律"
    assert r_z.json()["items"][0]["reference_answer_snapshot"] == "B"
    assert r_z.json()["items"][0]["raw_answer_snapshot"] == "A"

    r_l = client.get(
        f"{API_HW}/assignments/{aid}/students/{env['s_li']}/correction-items",
        params={"mode": "teaching", "teaching_class_id": env["cls1_id"], "academic_year_id": env["ay_id"], "subject": "物理"},
    )
    assert r_l.status_code == 200
    assert len(r_l.json()["items"]) == 1
    assert r_l.json()["items"][0]["primary_kp_snapshot"] == "动能定理"

    r_w = client.get(
        f"{API_HW}/assignments/{aid}/students/{env['s_wang']}/correction-items",
        params={"mode": "teaching", "teaching_class_id": env["cls1_id"], "academic_year_id": env["ay_id"], "subject": "物理"},
    )
    assert r_w.status_code == 404

    # 3. full_paper & selected_units 模式按实际范围选人
    r_sel = client.post(
        f"{API_HW}/correction/preview",
        json={
            "teaching_class_id": env["cls1_id"],
            "academic_year_id": env["ay_id"],
            "subject": "物理",
            "paper_version_id": paper["pv_id"],
            "correction_mode": "selected_units",
            "unit_ids": ["q1"],
            "content": "第1题专项订正",
            "assigned_date": "2026-11-12",
        },
    )
    assert r_sel.status_code == 200, r_sel.text
    assert r_sel.json()["expected_student_count"] == 3
    assert all([it["item_id"] for it in s["items"]] == ["q1"] for s in r_sel.json()["students"])

    r_full = client.post(
        f"{API_HW}/correction/preview",
        json={
            "teaching_class_id": env["cls1_id"],
            "academic_year_id": env["ay_id"],
            "subject": "物理",
            "paper_version_id": paper["pv_id"],
            "correction_mode": "full_paper",
            "content": "期中全卷订正",
            "assigned_date": "2026-11-12",
        },
    )
    assert r_full.status_code == 200, r_full.text
    assert r_full.json()["expected_student_count"] == 3
    assert all(s["item_count"] == 3 for s in r_full.json()["students"])

    r_sub = client.post(
        f"{API_HW}/correction/preview",
        json={
            "teaching_class_id": env["cls1_id"],
            "academic_year_id": env["ay_id"],
            "subject": "物理",
            "paper_version_id": paper["pv_id"],
            "correction_mode": "full_paper",
            "identity_ids": [env["s_wang"]],
            "content": "王芳全卷复核",
            "assigned_date": "2026-11-12",
        },
    )
    assert r_sub.status_code == 200, r_sub.text
    assert r_sub.json()["expected_student_count"] == 1
    assert r_sub.json()["students"][0]["identity_id"] == env["s_wang"]

    # 4. 无明细普通订正（manual）仍可登记，无需种类或专题
    r_man_prev = client.post(
        f"{API_HW}/preview",
        json={
            "mode": "teaching",
            "teaching_class_id": env["cls1_id"],
            "academic_year_id": env["ay_id"],
            "subject": "物理",
            "content": "随堂小测订正",
            "source": "correction",
            "correction_mode": "manual",
            "source_exam_name": "随堂小测",
            "source_exam_date": "2026-11-13",
            "assigned_date": "2026-11-14",
            "input": {"kind": "full", "exceptions": []},
        },
    )
    assert r_man_prev.status_code == 200, r_man_prev.text
    r_man_conf = client.post(f"{API_HW}/confirm", json={"token": r_man_prev.json()["token"]})
    assert r_man_conf.status_code == 200, r_man_conf.text
    man_aid = r_man_conf.json()["assignment_id"]
    db = SessionLocal()
    try:
        m = db.get(HomeworkAssignment, man_aid)
        assert m.source == "correction"
        assert m.correction_mode == "manual"
        assert m.source_paper_version_id is None
        assert m.homework_type is None
        assert m.source_exam_name == "随堂小测"
    finally:
        db.close()


def test_cancel_idempotency_concurrent_regrade_transfer_and_revoke(client):
    db = SessionLocal()
    try:
        env = _seed_physics_env(db, tag="t2")
        paper = _seed_paper(db, env)
    finally:
        db.close()

    # 1. 取消预览：零写入 + 确认被 409 拒绝
    p1 = client.post(
        f"{API_HW}/correction/preview",
        json={
            "teaching_class_id": env["cls1_id"],
            "academic_year_id": env["ay_id"],
            "subject": "物理",
            "paper_version_id": paper["pv_id"],
            "correction_mode": "personal_loss",
            "assigned_date": "2026-11-11",
        },
    ).json()
    rc = client.post(f"{API_HW}/correction/preview/{p1['token']}/cancel")
    assert rc.status_code == 200 and rc.json()["status"] == "cancelled"
    assert client.post(f"{API_HW}/correction/confirm", json={"token": p1["token"]}).status_code == 409
    db = SessionLocal()
    try:
        assert (
            db.query(HomeworkAssignment)
            .filter(HomeworkAssignment.class_ref_id == env["cls1_id"])
            .count()
            == 0
        )
    finally:
        db.close()

    # 2. 并发改分（原地改 WsPaperItemScore，不改 revision_counter）→ confirm 409 零写入
    p2 = client.post(
        f"{API_HW}/correction/preview",
        json={
            "teaching_class_id": env["cls1_id"],
            "academic_year_id": env["ay_id"],
            "subject": "物理",
            "paper_version_id": paper["pv_id"],
            "correction_mode": "personal_loss",
            "assigned_date": "2026-11-11",
        },
    ).json()
    db = SessionLocal()
    try:
        sc_row = db.get(WsPaperItemScore, paper["scores"][(env["s_zhang"], "q1")])
        sc_row.score = 4.0
        sc_row.score_status = "scored"
        db.commit()
    finally:
        db.close()
    assert client.post(f"{API_HW}/correction/confirm", json={"token": p2["token"]}).status_code == 409
    db = SessionLocal()
    try:
        assert (
            db.query(HomeworkAssignment)
            .filter(HomeworkAssignment.class_ref_id == env["cls1_id"])
            .count()
            == 0
        )
        # 还原得分
        sc_row = db.get(WsPaperItemScore, paper["scores"][(env["s_zhang"], "q1")])
        sc_row.score = 0.0
        sc_row.score_status = "zero"
        db.commit()
    finally:
        db.close()

    # 3. 并发修订 revision_counter → confirm 409 零写入
    p3 = client.post(
        f"{API_HW}/correction/preview",
        json={
            "teaching_class_id": env["cls1_id"],
            "academic_year_id": env["ay_id"],
            "subject": "物理",
            "paper_version_id": paper["pv_id"],
            "correction_mode": "personal_loss",
            "assigned_date": "2026-11-11",
        },
    ).json()
    db = SessionLocal()
    try:
        pv = db.get(WsPaperVersion, paper["pv_id"])
        pv.revision_counter = 2
        db.commit()
    finally:
        db.close()
    assert client.post(f"{API_HW}/correction/confirm", json={"token": p3["token"]}).status_code == 409

    # 4. 重复点击 / 超时重试：同 token 确认两次幂等返回同一批次
    p4 = client.post(
        f"{API_HW}/correction/preview",
        json={
            "teaching_class_id": env["cls1_id"],
            "academic_year_id": env["ay_id"],
            "subject": "物理",
            "paper_version_id": paper["pv_id"],
            "correction_mode": "personal_loss",
            "assigned_date": "2026-11-11",
        },
    ).json()
    c1 = client.post(f"{API_HW}/correction/confirm", json={"token": p4["token"]})
    c2 = client.post(f"{API_HW}/correction/confirm", json={"token": p4["token"]})
    assert c1.status_code == 200 and c2.status_code == 200
    assert c1.json()["assignment_id"] == c2.json()["assignment_id"]
    assert c1.json()["idempotent_replay"] is False
    assert c2.json()["idempotent_replay"] is True
    aid = c1.json()["assignment_id"]

    # 5. 撤销：未编辑干净批次可直接删除且原成绩不受影响
    r_del = client.delete(
        f"{API_HW}/assignments/{aid}",
        params={"mode": "teaching", "teaching_class_id": env["cls1_id"], "academic_year_id": env["ay_id"], "subject": "物理"},
    )
    assert r_del.status_code == 200, r_del.text
    db = SessionLocal()
    try:
        assert (
            db.query(HomeworkAssignment)
            .filter(HomeworkAssignment.id == aid)
            .count()
            == 0
        )
        assert (
            db.query(WsHomeworkCorrectionItem)
            .filter(WsHomeworkCorrectionItem.assignment_id == aid)
            .count()
            == 0
        )
        assert (
            db.query(WsHomeworkCorrectionRevision)
            .filter(WsHomeworkCorrectionRevision.assignment_id == aid)
            .count()
            == 0
        )
        assert db.get(WsPaperItemScore, paper["scores"][(env["s_zhang"], "q1")]).score == 0.0
    finally:
        db.close()

    # 6. 转班：预览→确认之间转班拦截 409
    p5 = client.post(
        f"{API_HW}/correction/preview",
        json={
            "teaching_class_id": env["cls1_id"],
            "academic_year_id": env["ay_id"],
            "subject": "物理",
            "paper_version_id": paper["pv_id"],
            "correction_mode": "personal_loss",
            "assigned_date": "2026-11-11",
        },
    ).json()
    db = SessionLocal()
    try:
        m_wang = (
            db.query(TeachingClassMember)
            .filter_by(teaching_class_id=env["cls1_id"], identity_id=env["s_wang"])
            .one()
        )
        m_wang.valid_to = date(2026, 11, 10)
        db.commit()
    finally:
        db.close()
    assert client.post(f"{API_HW}/correction/confirm", json={"token": p5["token"]}).status_code == 409


def test_separation_immutability_regrade_sync_and_cross_scope_isolation(client):
    db = SessionLocal()
    try:
        env = _seed_physics_env(db, tag="t3")
        paper = _seed_paper(db, env)
    finally:
        db.close()

    prev = client.post(
        f"{API_HW}/correction/preview",
        json={
            "teaching_class_id": env["cls1_id"],
            "academic_year_id": env["ay_id"],
            "subject": "物理",
            "paper_version_id": paper["pv_id"],
            "correction_mode": "personal_loss",
            "assigned_date": "2026-11-11",
        },
    ).json()
    aid = client.post(f"{API_HW}/correction/confirm", json={"token": prev["token"]}).json()["assignment_id"]

    # 1. 他班 / 他科 / 跨域 homeroom 均无法读取题单或同步
    assert (
        client.get(
            f"{API_HW}/assignments/{aid}/students/{env['s_zhang']}/correction-items",
            params={"mode": "teaching", "teaching_class_id": env["cls2_id"], "academic_year_id": env["ay_id"], "subject": "物理"},
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"{API_HW}/assignments/{aid}/students/{env['s_zhang']}/correction-items",
            params={"mode": "teaching", "teaching_class_id": env["cls_chem_id"], "academic_year_id": env["ay_id"], "subject": "化学"},
        ).status_code
        == 404
    )
    # 绑定当前测试行政班（否则 resolve_workspace_context 会报 409 未配置）
    from app.db.models import HomeworkSetting, Teacher
    db = SessionLocal()
    try:
        db.merge(HomeworkSetting(key="active_grade", value="2"))
        t = db.query(Teacher).first()
        t.target_class_high2 = 1
        db.commit()
    finally:
        db.close()
    r_hr_items = client.get(
        f"{API_HW}/assignments/{aid}/students/{env['h_zhang']}/correction-items",
        params={"mode": "homeroom", "class_id": env["adm_id"], "academic_year_id": env["ay_id"]},
    )
    assert r_hr_items.status_code == 404, r_hr_items.text
    assert (
        client.get(
            f"{API_HW}/correction/papers",
            params={"teaching_class_id": env["cls2_id"], "academic_year_id": env["ay_id"], "subject": "物理"},
        ).json()["papers"]
        == []
    )
    # 跨域 detail 不泄露 source_paper_version_id 与逐题进度
    r_hr_detail = client.get(
        f"{API_HW}/assignments/{aid}",
        params={"mode": "homeroom", "class_id": env["adm_id"], "academic_year_id": env["ay_id"]},
    )
    assert r_hr_detail.status_code == 200
    assert r_hr_detail.json()["source_paper_version_id"] is None
    assert r_hr_detail.json()["has_correction_items"] is False

    # 2. 提交与逐题改对严格分离，原考试成绩不动
    detail = client.get(
        f"{API_HW}/assignments/{aid}",
        params={"mode": "teaching", "teaching_class_id": env["cls1_id"], "academic_year_id": env["ay_id"], "subject": "物理"},
    ).json()
    # 先把张明与李华都标记为「已交」
    r_patch_sub = client.patch(
        f"{API_HW}/assignments/{aid}",
        params={"mode": "teaching", "teaching_class_id": env["cls1_id"], "academic_year_id": env["ay_id"], "subject": "物理"},
        json={
            "revision": detail["revision"],
            "rows": [
                {"person_id": env["s_zhang"], "status": "submitted"},
                {"person_id": env["s_li"], "status": "submitted"},
            ],
        },
    )
    assert r_patch_sub.status_code == 200, r_patch_sub.text

    z_items = client.get(
        f"{API_HW}/assignments/{aid}/students/{env['s_zhang']}/correction-items",
        params={"mode": "teaching", "teaching_class_id": env["cls1_id"], "academic_year_id": env["ay_id"], "subject": "物理"},
    ).json()
    assert z_items["submission_status"] == "submitted"
    assert all(it["correction_status"] == "pending" for it in z_items["items"])

    # 把张明 Q3 标为「已改对」，验证不改变提交状态和原分数
    q3_uid = next(it["unit_id"] for it in z_items["items"] if it["question_no"] == "3")
    r_patch_item = client.patch(
        f"{API_HW}/assignments/{aid}/students/{env['s_zhang']}/correction-items",
        params={"mode": "teaching", "teaching_class_id": env["cls1_id"], "academic_year_id": env["ay_id"], "subject": "物理"},
        json={
            "revision": z_items["assignment_revision"],
            "items": [{"unit_id": q3_uid, "correction_status": "corrected", "correction_note": "思路清晰"}],
        },
    )
    assert r_patch_item.status_code == 200, r_patch_item.text

    # 已编辑后撤销被 409 拦住
    assert (
        client.delete(
            f"{API_HW}/assignments/{aid}",
            params={"mode": "teaching", "teaching_class_id": env["cls1_id"], "academic_year_id": env["ay_id"], "subject": "物理"},
        ).status_code
        == 409
    )

    # 3. 重新核分：
    #    - 张明 Q1 改为满分 4（原失分题应移出，但 Q3 仍失分且保留 corrected）
    #    - 李华 Q2 改为满分 6（全对，但因李华已交，应保留在应交名单与已交状态！）
    #    - 王芳 Q1 改为 0 分（新增应交学生）
    db = SessionLocal()
    try:
        db.get(WsPaperItemScore, paper["scores"][(env["s_zhang"], "q1")]).score = 4.0
        db.get(WsPaperItemScore, paper["scores"][(env["s_zhang"], "q1")]).score_status = "scored"
        db.get(WsPaperItemScore, paper["scores"][(env["s_li"], "q2")]).score = 6.0
        db.get(WsPaperItemScore, paper["scores"][(env["s_wang"], "q1")]).score = 0.0
        db.get(WsPaperItemScore, paper["scores"][(env["s_wang"], "q1")]).score_status = "zero"
        pv = db.get(WsPaperVersion, paper["pv_id"])
        pv.revision_counter = 2
        db.commit()
    finally:
        db.close()

    # 确认同步前，原快照不变，但 detail 标记 paper_regraded=True
    d_before = client.get(
        f"{API_HW}/assignments/{aid}",
        params={"mode": "teaching", "teaching_class_id": env["cls1_id"], "academic_year_id": env["ay_id"], "subject": "物理"},
    ).json()
    assert d_before["paper_regraded"] is True
    z_before = client.get(
        f"{API_HW}/assignments/{aid}/students/{env['s_zhang']}/correction-items",
        params={"mode": "teaching", "teaching_class_id": env["cls1_id"], "academic_year_id": env["ay_id"], "subject": "物理"},
    ).json()
    assert len(z_before["items"]) == 2

    # 差异预览
    r_sp = client.post(
        f"{API_HW}/assignments/{aid}/correction-sync/preview",
        params={"mode": "teaching", "teaching_class_id": env["cls1_id"], "academic_year_id": env["ay_id"], "subject": "物理"},
    )
    assert r_sp.status_code == 200, r_sp.text
    sp = r_sp.json()
    assert sp["has_changes"] is True
    assert [x["person_id"] for x in sp["added_students"]] == [env["s_wang"]]
    assert [x["person_id"] for x in sp["removed_students"]] == [env["s_li"]]
    assert sp["removed_students"][0]["will_preserve_submitted"] is True
    assert len(sp["student_diffs"]) == 1
    assert sp["student_diffs"][0]["person_id"] == env["s_zhang"]
    assert len(sp["student_diffs"][0]["removed_items"]) == 1

    # 教师确认同步
    r_sc = client.post(
        f"{API_HW}/assignments/{aid}/correction-sync/confirm",
        params={"mode": "teaching", "teaching_class_id": env["cls1_id"], "academic_year_id": env["ay_id"], "subject": "物理"},
        json={"token": sp["token"]},
    )
    assert r_sc.status_code == 200, r_sc.text
    assert r_sc.json()["snapshot_version"] == 2
    assert r_sc.json()["expected_count"] == 3  # 张明 + 王芳 + 保留已交的李华

    # 张明：Q3 仍在且保留 corrected；Q1 移入 removed_items（is_active=0）
    z_after = client.get(
        f"{API_HW}/assignments/{aid}/students/{env['s_zhang']}/correction-items",
        params={"mode": "teaching", "teaching_class_id": env["cls1_id"], "academic_year_id": env["ay_id"], "subject": "物理"},
    ).json()
    assert z_after["snapshot_version"] == 2
    assert len(z_after["items"]) == 1
    assert z_after["items"][0]["correction_status"] == "corrected"
    assert len(z_after["removed_items"]) == 1
    assert z_after["removed_items"][0]["removed_at_revision"] == 2
    assert len(z_after["revision_history"]) == 2

    # 李华：仍保留已交状态，题目归档至历史
    l_after = client.get(
        f"{API_HW}/assignments/{aid}/students/{env['s_li']}/correction-items",
        params={"mode": "teaching", "teaching_class_id": env["cls1_id"], "academic_year_id": env["ay_id"], "subject": "物理"},
    ).json()
    assert l_after["submission_status"] == "submitted"
    assert len(l_after["items"]) == 0
    assert len(l_after["removed_items"]) == 1

    # 4. 确认后转班：张明从物理1班转到物理2班
    #    - 物理1班原批次快照与题单完整保留
    #    - 物理2班无权读取原批次或题单（404）
    db = SessionLocal()
    try:
        m_z = (
            db.query(TeachingClassMember)
            .filter_by(teaching_class_id=env["cls1_id"], identity_id=env["s_zhang"])
            .one()
        )
        m_z.valid_to = date(2026, 11, 12)
        db.add(
            TeachingClassMember(
                teaching_class_id=env["cls2_id"],
                identity_id=env["s_zhang"],
                valid_from=date(2026, 11, 13),
            )
        )
        db.commit()
    finally:
        db.close()
    assert (
        client.get(
            f"{API_HW}/assignments/{aid}/students/{env['s_zhang']}/correction-items",
            params={"mode": "teaching", "teaching_class_id": env["cls2_id"], "academic_year_id": env["ay_id"], "subject": "物理"},
        ).status_code
        == 404
    )
    z_still = client.get(
        f"{API_HW}/assignments/{aid}/students/{env['s_zhang']}/correction-items",
        params={"mode": "teaching", "teaching_class_id": env["cls1_id"], "academic_year_id": env["ay_id"], "subject": "物理"},
    )
    assert z_still.status_code == 200
    assert len(z_still.json()["items"]) == 1
    assert z_still.json()["items"][0]["correction_status"] == "corrected"

    # 5. subset 订正：学生转班（且已无当前班考试/名册记录）后仍可安全预览重新核分差异（不触发 404 ResourceOutOfScope）
    sub_prev = client.post(
        f"{API_HW}/correction/preview",
        json={
            "teaching_class_id": env["cls1_id"],
            "academic_year_id": env["ay_id"],
            "subject": "物理",
            "paper_version_id": paper["pv_id"],
            "correction_mode": "personal_loss",
            "identity_ids": [env["s_wang"]],
            "content": "王芳个人订正",
            "assigned_date": "2026-11-12",
        },
    )
    assert sub_prev.status_code == 200, sub_prev.text
    sub_aid = client.post(f"{API_HW}/correction/confirm", json={"token": sub_prev.json()["token"]}).json()["assignment_id"]
    db = SessionLocal()
    try:
        m_w = (
            db.query(TeachingClassMember)
            .filter_by(teaching_class_id=env["cls1_id"], identity_id=env["s_wang"])
            .one()
        )
        m_w.valid_to = date(2026, 11, 12)
        # 模拟考试后核分修正：王芳的 Q1 被改回满分（已无失分题）且已离班
        db.get(WsPaperItemScore, paper["scores"][(env["s_wang"], "q1")]).score = 4.0
        db.get(WsPaperItemScore, paper["scores"][(env["s_wang"], "q1")]).score_status = "scored"
        db.commit()
    finally:
        db.close()
    r_sub_sync = client.post(
        f"{API_HW}/assignments/{sub_aid}/correction-sync/preview",
        params={"mode": "teaching", "teaching_class_id": env["cls1_id"], "academic_year_id": env["ay_id"], "subject": "物理"},
    )
    assert r_sub_sync.status_code == 200, r_sub_sync.text
    assert [x["person_id"] for x in r_sub_sync.json()["removed_students"]] == [env["s_wang"]]


def test_post_exam_correction_excluded_from_pre_exam_homework(client):
    """考后订正不混入本场考前作业，但上一场订正在下一场考前窗口仍正常计入。"""
    db = SessionLocal()
    try:
        env = _seed_physics_env(db, tag="t4", extra_students=[("陈一", "T004"), ("周二", "T005")])
        paper = _seed_paper(db, env, exam_date=date(2026, 11, 10))
        # 为 5 人补充期末测试（2026-12-10）成绩
        for idx, pid in enumerate([env["s_zhang"], env["s_li"], env["s_wang"], *env["extras"]], start=1):
            db.add(
                ScoreFact(
                    data_domain="teaching",
                    academic_year_id=env["ay_id"],
                    subject="物理",
                    exam_event_id=env["ev2_id"],
                    exam_name="期末测试",
                    exam_date=date(2026, 12, 10),
                    class_ref_id=env["cls1_id"],
                    identity_id=pid,
                    score=60.0 + idx * 8.0,
                )
            )
        # 1) 考前普通作业（2026-11-05，全交）
        a_pre = HomeworkAssignment(
            data_domain="teaching",
            class_ref_id=env["cls1_id"],
            academic_year_id=env["ay_id"],
            subject="物理",
            content="考前练习",
            source="teacher",
            assigned_date=date(2026, 11, 5),
            batch_token="pre-exam-normal-1",
            expected_members_json=json.dumps([env["s_zhang"], env["s_li"], env["s_wang"], *env["extras"]]),
            revision=1,
            status="active",
        )
        # 2) 本场（期中测试）考后订正，故意填到考前日期 2026-11-08 模拟倒填/月精度窗口
        a_corr_backdated = HomeworkAssignment(
            data_domain="teaching",
            class_ref_id=env["cls1_id"],
            academic_year_id=env["ay_id"],
            subject="物理",
            content="期中测试 订正",
            source="correction",
            source_paper_version_id=paper["pv_id"],
            source_exam_event_id=env["ev1_id"],
            source_exam_name="期中测试",
            source_exam_date=date(2026, 11, 10),
            correction_mode="personal_loss",
            assigned_date=date(2026, 11, 8),
            batch_token="corr-midterm-backdated",
            expected_members_json=json.dumps([env["s_zhang"], env["s_li"]]),
            revision=1,
            status="active",
        )
        # 3) 正常考后（2026-11-12）布置的期中订正：不进期中考前，但应计入期末考前窗口
        a_corr_after = HomeworkAssignment(
            data_domain="teaching",
            class_ref_id=env["cls1_id"],
            academic_year_id=env["ay_id"],
            subject="物理",
            content="期中测试 考后订正",
            source="correction",
            source_paper_version_id=paper["pv_id"],
            source_exam_event_id=env["ev1_id"],
            source_exam_name="期中测试",
            source_exam_date=date(2026, 11, 10),
            correction_mode="personal_loss",
            assigned_date=date(2026, 11, 12),
            batch_token="corr-midterm-after",
            expected_members_json=json.dumps([env["s_zhang"], env["s_li"]]),
            revision=1,
            status="active",
        )
        db.add_all([a_pre, a_corr_backdated, a_corr_after])
        db.flush()
        # 该倒填订正标为缺交：如果误混入考前窗口，张明提交率会从 1.0 降为 0.5
        db.add(
            HomeworkSubmission(
                assignment_id=a_corr_backdated.id,
                person_id=env["s_zhang"],
                submission_status="missing",
            )
        )
        db.commit()
    finally:
        db.close()

    # 1) homework_correlation：张明在「期中测试」的提交率必须为 1.0（排除本场订正）
    r_hc = client.get(
        f"{API_HW}/correlation",
        params={
            "mode": "teaching",
            "teaching_class_id": env["cls1_id"],
            "academic_year_id": env["ay_id"],
            "subject": "物理",
            "exam_name": "期中测试",
        },
    )
    assert r_hc.status_code == 200, r_hc.text
    pairs_mid = {p["person_id"]: p["x"] for p in r_hc.json()["pairs"]}
    assert pairs_mid[env["s_zhang"]] == 1.0

    # 2) diagnosis/correlation：期中测试考前窗口排除本场订正 → 张明 x == 1.0
    r_dc = client.get(
        "/api/v1/teaching/diagnosis/correlation",
        params={
            "teaching_class_id": env["cls1_id"],
            "academic_year_id": env["ay_id"],
            "subject": "物理",
            "exam_name": "期中测试",
            "window_days": 14,
            "metric": "subject:物理",
        },
    )
    assert r_dc.status_code == 200, r_dc.text
    dc_pairs = {p["person_id"]: p["x"] for p in r_dc.json()["pairs"]}
    assert dc_pairs[env["s_zhang"]] == 1.0

    # 3) student_homework：期中测试排除本场订正（eligible=1）；期末测试包含上一场（期中）订正
    r_sh = client.get(
        "/api/v1/teaching/diagnosis/homework-students",
        params={
            "teaching_class_id": env["cls1_id"],
            "academic_year_id": env["ay_id"],
            "subject": "物理",
            "person_id": env["s_zhang"],
            "window_days": 30,
            "window_mode": "between_exams",
        },
    )
    assert r_sh.status_code == 200, r_sh.text
    timeline = {pt["exam_name"]: pt for pt in r_sh.json()["students"][0]["timeline"]}
    assert timeline["期中测试"]["homework"]["eligible"] == 1
    assert timeline["期中测试"]["homework"]["missing"] == 0
    assert timeline["期末测试"]["homework"]["eligible"] == 1
    assert timeline["期末测试"]["homework"]["submitted"] == 1


def test_migration_0031_to_0032_idempotent_backup_restore_and_downgrade():
    """旧库 0031 → 0032 升级兼容旧批次、幂等重跑、备份恢复完整性及可逆降级。"""
    def _alembic(data_dir: Path, *args: str):
        env = dict(os.environ)
        env["EXAM_TRACKER_DIR"] = str(data_dir)
        env["EXAM_TRACKER_BACKUP_DIR"] = str(data_dir / "backups")
        proc = subprocess.run(
            [sys.executable, "-m", "alembic", *args],
            cwd=BACKEND_DIR,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert proc.returncode == 0, f"alembic {args} failed:\n{proc.stdout}\n{proc.stderr}"

    with tempfile.TemporaryDirectory(prefix="exam-tracker-e2-mig-") as tmp:
        data_dir = Path(tmp) / "data"
        data_dir.mkdir(parents=True)
        db_path = data_dir / "db.sqlite"

        # 建到 0031，写入旧版 homework_assignment（含旧种类与 C1 内容两种）
        _alembic(data_dir, "upgrade", "0031")
        con = sqlite3.connect(str(db_path))
        try:
            con.execute("PRAGMA foreign_keys=ON")
            con.execute(
                "INSERT INTO academic_year (id, name, start_date, end_date) "
                "VALUES (1, '2026-2027', '2026-09-01', '2027-07-01')"
            )
            con.execute(
                "INSERT INTO homework_assignment "
                "(id, data_domain, class_ref_id, academic_year_id, subject, homework_type, content, source, "
                "assigned_date, batch_token, expected_members_json, revision, status) VALUES "
                "(1, 'teaching', 10, 1, '物理', '日常作业', NULL, 'teacher', '2026-10-01', 'legacy-1', '[]', 1, 'active'),"
                "(2, 'teaching', 10, 1, '物理', NULL, '练习册第42页', 'teacher', '2026-10-02', 'c1-1', '[]', 1, 'active')"
            )
            con.commit()
        finally:
            con.close()

        # 升级至 0032 + 重复执行幂等
        _alembic(data_dir, "upgrade", "head")
        _alembic(data_dir, "upgrade", "head")

        con = sqlite3.connect(str(db_path))
        try:
            rows = con.execute(
                "SELECT id, homework_type, content, source, source_paper_version_id, source_include_zero_loss "
                "FROM homework_assignment ORDER BY id"
            ).fetchall()
            assert rows == [
                (1, "日常作业", None, "teacher", None, 0),
                (2, None, "练习册第42页", "teacher", None, 0),
            ]
            assert con.execute("PRAGMA foreign_key_check").fetchall() == []
        finally:
            con.close()

        # 备份与恢复完整性
        bak_path = Path(tmp) / "db.backup.sqlite"
        shutil.copy2(db_path, bak_path)
        restore_path = Path(tmp) / "db.restored.sqlite"
        shutil.copy2(bak_path, restore_path)
        con = sqlite3.connect(str(restore_path))
        try:
            tables = {
                r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            assert "ws_homework_correction_item" in tables
            assert "ws_homework_correction_revision" in tables
            assert con.execute("PRAGMA foreign_key_check").fetchall() == []
        finally:
            con.close()

        # 可逆降级到 0031 再升回 head
        _alembic(data_dir, "downgrade", "0031")
        con = sqlite3.connect(str(db_path))
        try:
            tables = {
                r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            assert "ws_homework_correction_item" not in tables
            assert "ws_homework_correction_revision" not in tables
            cols = {r[1] for r in con.execute("PRAGMA table_info(homework_assignment)").fetchall()}
            assert "source_paper_version_id" not in cols
            assert con.execute("SELECT COUNT(*) FROM homework_assignment").fetchone()[0] == 2
            assert con.execute("PRAGMA foreign_key_check").fetchall() == []
        finally:
            con.close()

        _alembic(data_dir, "upgrade", "head")


# ─────────────────────────── PR #51 审核意见专项回归测试 ───────────────────────────


def test_review_p1_sync_rejects_departed_student_and_drift(client):
    """P1：核分同步对新增应交者校验订正布置日班籍，且预览→确认间离班返回 409。"""
    db = SessionLocal()
    try:
        env = _seed_physics_env(db, tag="rev_p1")
        paper = _seed_paper(db, env, exam_date=date(2026, 11, 10), rev=1)
    finally:
        db.close()

    # 11月15日布置个人失分订正：张明、李华应交（王芳全对排除）
    r_prev = client.post(
        f"{API_HW}/correction/preview",
        json={
            "teaching_class_id": env["cls1_id"],
            "academic_year_id": env["ay_id"],
            "subject": "物理",
            "paper_version_id": paper["pv_id"],
            "correction_mode": "personal_loss",
            "assigned_date": "2026-11-15",
            "initial_status": "missing",
        },
    )
    assert r_prev.status_code == 200, r_prev.text
    r_conf = client.post(
        f"{API_HW}/correction/confirm",
        json={"token": r_prev.json()["token"]},
    )
    assert r_conf.status_code == 200, r_conf.text
    aid = r_conf.json()["assignment_id"]
    assert r_conf.json()["expected_count"] == 2

    # 核分修订 r2：王芳 Q1 改为 0 分（失 4 分），进入 added_students
    db = SessionLocal()
    try:
        pv = db.get(WsPaperVersion, paper["pv_id"])
        pv.revision_counter = 2
        wang_q1 = db.get(WsPaperItemScore, paper["scores"][(env["s_wang"], "q1")])
        wang_q1.score = 0.0
        wang_q1.score_status = "zero"
        db.commit()
    finally:
        db.close()

    scope = {
        "mode": "teaching",
        "teaching_class_id": env["cls1_id"],
        "academic_year_id": env["ay_id"],
        "subject": "物理",
    }
    r_sp1 = client.post(f"{API_HW}/assignments/{aid}/correction-sync/preview", params=scope)
    assert r_sp1.status_code == 200, r_sp1.text
    sp1 = r_sp1.json()
    assert [s["person_id"] for s in sp1["added_students"]] == [env["s_wang"]]

    # 预览与确认之间，将王芳的原班成员 valid_to 改为 2026-11-12（早于布置日 11-15）
    db = SessionLocal()
    try:
        mem = (
            db.query(TeachingClassMember)
            .filter(
                TeachingClassMember.teaching_class_id == env["cls1_id"],
                TeachingClassMember.identity_id == env["s_wang"],
            )
            .one()
        )
        mem.valid_to = date(2026, 11, 12)
        db.commit()
    finally:
        db.close()

    # 使用过期预览确认 → 必须 409 拒绝，快照与应交名单不变
    r_sc1 = client.post(
        f"{API_HW}/assignments/{aid}/correction-sync/confirm",
        params=scope,
        json={"token": sp1["token"]},
    )
    assert r_sc1.status_code == 409, r_sc1.text

    r_det_after_reject = client.get(f"{API_HW}/assignments/{aid}", params=scope)
    assert r_det_after_reject.status_code == 200
    assert r_det_after_reject.json()["expected_count"] == 2
    assert r_det_after_reject.json()["snapshot_version"] == 1

    # 重新发起同步预览：王芳布置日已离班，绝不进入 added_students
    r_sp2 = client.post(f"{API_HW}/assignments/{aid}/correction-sync/preview", params=scope)
    assert r_sp2.status_code == 200, r_sp2.text
    sp2 = r_sp2.json()
    assert sp2["added_students"] == []

    # 确认同步成功，保留原 2 人与 snapshot_version=2
    r_sc2 = client.post(
        f"{API_HW}/assignments/{aid}/correction-sync/confirm",
        params=scope,
        json={"token": sp2["token"]},
    )
    assert r_sc2.status_code == 200, r_sc2.text
    assert r_sc2.json()["snapshot_version"] == 2
    assert r_sc2.json()["expected_count"] == 2

    # 相邻场景：首次布置预览也应排除布置日已离班学生（王芳）
    r_init_prev = client.post(
        f"{API_HW}/correction/preview",
        json={
            "teaching_class_id": env["cls1_id"],
            "academic_year_id": env["ay_id"],
            "subject": "物理",
            "paper_version_id": paper["pv_id"],
            "correction_mode": "personal_loss",
            "assigned_date": "2026-11-16",
            "initial_status": "missing",
            "content": "期中测试 二次订正",
        },
    )
    assert r_init_prev.status_code == 200, r_init_prev.text
    init_prev = r_init_prev.json()
    assert env["s_wang"] not in [s["identity_id"] for s in init_prev["students"]]
    assert any(
        ex["identity_id"] == env["s_wang"] and "2026-11-16" in ex["exclude_reason"]
        for ex in init_prev["excluded_students"]
    )
    # 首次预览→确认间若张明 valid_to 提前离班 → 确认必须 409
    db = SessionLocal()
    try:
        mem_z = (
            db.query(TeachingClassMember)
            .filter(
                TeachingClassMember.teaching_class_id == env["cls1_id"],
                TeachingClassMember.identity_id == env["s_zhang"],
            )
            .one()
        )
        mem_z.valid_to = date(2026, 11, 14)
        db.commit()
    finally:
        db.close()
    r_init_conf = client.post(
        f"{API_HW}/correction/confirm",
        json={"token": init_prev["token"]},
    )
    assert r_init_conf.status_code == 409, r_init_conf.text


def test_review_p2_removed_student_status_and_archived_history_access(client):
    """P2：核分移出后历史题单明确返回 removed + 历史状态；全部归档后仍保留 has_correction_items。"""
    db = SessionLocal()
    try:
        env = _seed_physics_env(db, tag="rev_p2")
        paper = _seed_paper(db, env, exam_date=date(2026, 11, 10), rev=1)
    finally:
        db.close()

    r_prev = client.post(
        f"{API_HW}/correction/preview",
        json={
            "teaching_class_id": env["cls1_id"],
            "academic_year_id": env["ay_id"],
            "subject": "物理",
            "paper_version_id": paper["pv_id"],
            "correction_mode": "personal_loss",
            "assigned_date": "2026-11-15",
            "initial_status": "missing",
        },
    )
    assert r_prev.status_code == 200
    r_conf = client.post(f"{API_HW}/correction/confirm", json={"token": r_prev.json()["token"]})
    assert r_conf.status_code == 200
    aid = r_conf.json()["assignment_id"]
    rev = r_conf.json()["revision"]

    scope = {
        "mode": "teaching",
        "teaching_class_id": env["cls1_id"],
        "academic_year_id": env["ay_id"],
        "subject": "物理",
    }

    # 张明改为 submitted，李华保留默认 missing 且不编辑
    r_patch_sub = client.patch(
        f"{API_HW}/assignments/{aid}",
        params=scope,
        json={"revision": rev, "rows": [{"person_id": env["s_zhang"], "status": "submitted"}]},
    )
    assert r_patch_sub.status_code == 200, r_patch_sub.text

    # 移出前统计与李华状态
    r_det0 = client.get(f"{API_HW}/assignments/{aid}", params=scope).json()
    assert r_det0["expected_count"] == 2
    assert r_det0["submitted"] == 1
    assert r_det0["missing"] == 1
    r_li0 = client.get(f"{API_HW}/assignments/{aid}/students/{env['s_li']}/correction-items", params=scope).json()
    assert r_li0["submission_status"] == "missing"

    # 核分 r2：李华 Q2 改为满分 6（全对，将被移出应交名单）
    db = SessionLocal()
    try:
        pv = db.get(WsPaperVersion, paper["pv_id"])
        pv.revision_counter = 2
        li_q2 = db.get(WsPaperItemScore, paper["scores"][(env["s_li"], "q2")])
        li_q2.score = 6.0
        li_q2.score_status = "scored"
        db.commit()
    finally:
        db.close()

    r_sp = client.post(f"{API_HW}/assignments/{aid}/correction-sync/preview", params=scope)
    assert r_sp.status_code == 200
    rem_li = [s for s in r_sp.json()["removed_students"] if s["person_id"] == env["s_li"]][0]
    assert rem_li["current_submission_status"] == "missing"
    assert rem_li["will_preserve_submitted"] is False

    r_sc = client.post(
        f"{API_HW}/assignments/{aid}/correction-sync/confirm",
        params=scope,
        json={"token": r_sp.json()["token"]},
    )
    assert r_sc.status_code == 200
    assert r_sc.json()["expected_count"] == 1

    # 移出后：李华历史题单返回 removed（绝不是 submitted）与 historical_submission_status='missing'
    r_li1 = client.get(f"{API_HW}/assignments/{aid}/students/{env['s_li']}/correction-items", params=scope)
    assert r_li1.status_code == 200, r_li1.text
    li1 = r_li1.json()
    assert li1["removed_count"] == 1
    assert li1["active_count"] == 0
    assert li1["submission_status"] == "removed"
    assert li1["in_expected_members"] is False
    assert li1["removed_from_expected"] is True
    assert li1["historical_submission_status"] == "missing"

    # 移出后统计：分母不包含李华
    r_det1 = client.get(f"{API_HW}/assignments/{aid}", params=scope).json()
    assert r_det1["expected_count"] == 1
    assert r_det1["submitted"] == 1
    assert r_det1["missing"] == 0
    assert r_det1["submission_rate"] == 1.0

    # 核分 r3：张明（已交）也全对 → 有效题目归零，但因已交仍保留在应交名单与历史题单中
    db = SessionLocal()
    try:
        pv = db.get(WsPaperVersion, paper["pv_id"])
        pv.revision_counter = 3
        z_q1 = db.get(WsPaperItemScore, paper["scores"][(env["s_zhang"], "q1")])
        z_q1.score = 4.0
        z_q1.score_status = "scored"
        z_q3 = db.get(WsPaperItemScore, paper["scores"][(env["s_zhang"], "q3")])
        z_q3.score = 10.0
        z_q3.score_status = "scored"
        db.commit()
    finally:
        db.close()

    r_sp2 = client.post(f"{API_HW}/assignments/{aid}/correction-sync/preview", params=scope)
    assert r_sp2.status_code == 200
    r_sc2 = client.post(
        f"{API_HW}/assignments/{aid}/correction-sync/confirm",
        params=scope,
        json={"token": r_sp2.json()["token"]},
    )
    assert r_sc2.status_code == 200

    # 全部有效题目归零后，detail 与 list 仍返回 has_correction_items=True
    r_det2 = client.get(f"{API_HW}/assignments/{aid}", params=scope).json()
    assert r_det2["has_correction_items"] is True
    assert r_det2["expected_count"] == 1
    r_list = client.get(f"{API_HW}/assignments", params=scope).json()
    row_item = [x for x in r_list["items"] if x["assignment_id"] == aid][0]
    assert row_item["has_correction_items"] is True

    # 张明历史题单仍可读（active=0, removed=2, submission_status='submitted'）
    r_zh = client.get(f"{API_HW}/assignments/{aid}/students/{env['s_zhang']}/correction-items", params=scope).json()
    assert r_zh["active_count"] == 0
    assert r_zh["removed_count"] == 2
    assert r_zh["submission_status"] == "submitted"

    # 再次同步预览不应再把张明重复列为 removed_students
    r_sp3 = client.post(f"{API_HW}/assignments/{aid}/correction-sync/preview", params=scope)
    assert r_sp3.status_code == 200
    assert r_sp3.json()["has_changes"] is False
    assert r_sp3.json()["removed_students"] == []
    assert r_sp3.json()["added_students"] == []


def test_review_plain_practice_with_source_paper_not_treated_as_correction(client):
    """两单集成：关联往期试卷的普通练习（source='teacher', correction_mode=None）不视为订正。"""
    from app.homework.correction import is_correction_assignment, is_post_exam_correction_for

    db = SessionLocal()
    try:
        env = _seed_physics_env(db, tag="rev_plain")
        paper = _seed_paper(db, env, exam_date=date(2026, 11, 10), rev=1)
        a_plain = HomeworkAssignment(
            data_domain="teaching",
            class_ref_id=env["cls1_id"],
            academic_year_id=env["ay_id"],
            subject="物理",
            content="期中同类题强化练习",
            source="teacher",
            source_paper_version_id=paper["pv_id"],
            source_exam_event_id=env["ev1_id"],
            source_exam_name="期中测试",
            source_exam_date=date(2026, 11, 10),
            correction_mode=None,
            assigned_date=date(2026, 11, 8),
            batch_token="plain-linked-paper",
            expected_members_json=json.dumps([env["s_zhang"], env["s_li"]]),
            revision=1,
            status="active",
        )
        db.add(a_plain)
        db.flush()
        db.add(
            HomeworkSubmission(
                assignment_id=a_plain.id,
                person_id=env["s_zhang"],
                submission_status="missing",
            )
        )
        # 试卷已升级修订号，普通练习也不应显示 paper_regraded
        pv = db.get(WsPaperVersion, paper["pv_id"])
        pv.revision_counter = 2
        db.commit()

        assert is_correction_assignment(a_plain) is False
        assert is_post_exam_correction_for(db, a_plain, exam_event_id=env["ev1_id"]) is False
        plain_id = a_plain.id
    finally:
        db.close()

    scope = {
        "mode": "teaching",
        "teaching_class_id": env["cls1_id"],
        "academic_year_id": env["ay_id"],
        "subject": "物理",
    }
    # 不出现在 existing_correction_batches
    r_papers = client.get(f"{API_HW}/correction/papers", params=scope)
    assert r_papers.status_code == 200
    assert r_papers.json()["papers"][0]["existing_correction_batches"] == []

    # 详情不提示 paper_regraded，同步预览拒绝（422）
    r_det = client.get(f"{API_HW}/assignments/{plain_id}", params=scope).json()
    assert r_det["paper_regraded"] is False
    assert r_det["has_correction_items"] is False
    r_sync = client.post(f"{API_HW}/assignments/{plain_id}/correction-sync/preview", params=scope)
    assert r_sync.status_code == 422

    # 考前作业相关性仍计入该普通练习（张明缺交 → x == 0.0）
    r_hc = client.get(f"{API_HW}/correlation", params={**scope, "exam_name": "期中测试"})
    assert r_hc.status_code == 200, r_hc.text
    pairs = {p["person_id"]: p["x"] for p in r_hc.json()["pairs"]}
    assert pairs[env["s_zhang"]] == 0.0


def test_review_patch_preserves_omitted_note_and_atomic_revision_conflict(client):
    """Codex [2]/[4]：PATCH 省略 correction_note 保留原备注；显式 null 清空；并发 revision 原子冲突 409。"""
    from app.core.errors import LinkVersionConflict
    from app.homework.correction import patch_student_correction_items

    db = SessionLocal()
    try:
        env = _seed_physics_env(db, tag="rev_patch")
        paper = _seed_paper(db, env)
    finally:
        db.close()

    r_prev = client.post(
        f"{API_HW}/correction/preview",
        json={
            "teaching_class_id": env["cls1_id"],
            "academic_year_id": env["ay_id"],
            "subject": "物理",
            "paper_version_id": paper["pv_id"],
            "correction_mode": "personal_loss",
            "assigned_date": "2026-11-15",
        },
    )
    r_conf = client.post(f"{API_HW}/correction/confirm", json={"token": r_prev.json()["token"]})
    aid = r_conf.json()["assignment_id"]
    rev = r_conf.json()["revision"]

    scope = {
        "mode": "teaching",
        "teaching_class_id": env["cls1_id"],
        "academic_year_id": env["ay_id"],
        "subject": "物理",
    }
    # 1. 写入初始备注
    r1 = client.patch(
        f"{API_HW}/assignments/{aid}/students/{env['s_zhang']}/correction-items",
        params=scope,
        json={
            "revision": rev,
            "items": [{"unit_id": "q1", "correction_status": "corrected", "correction_note": "画受力图"}],
        },
    )
    assert r1.status_code == 200, r1.text
    rev = r1.json()["revision"]

    # 2. 省略 correction_note → 原备注必须保留
    r2 = client.patch(
        f"{API_HW}/assignments/{aid}/students/{env['s_zhang']}/correction-items",
        params=scope,
        json={
            "revision": rev,
            "items": [{"unit_id": "q1", "correction_status": "still_wrong"}],
        },
    )
    assert r2.status_code == 200, r2.text
    rev = r2.json()["revision"]
    it_q1 = [
        it
        for it in client.get(
            f"{API_HW}/assignments/{aid}/students/{env['s_zhang']}/correction-items", params=scope
        ).json()["items"]
        if it["unit_id"] == "q1"
    ][0]
    assert it_q1["correction_status"] == "still_wrong"
    assert it_q1["correction_note"] == "画受力图"

    # 3. 显式传 null → 清空备注
    r3 = client.patch(
        f"{API_HW}/assignments/{aid}/students/{env['s_zhang']}/correction-items",
        params=scope,
        json={
            "revision": rev,
            "items": [{"unit_id": "q1", "correction_status": "corrected", "correction_note": None}],
        },
    )
    assert r3.status_code == 200, r3.text
    rev = r3.json()["revision"]
    it_q1_cleared = [
        it
        for it in client.get(
            f"{API_HW}/assignments/{aid}/students/{env['s_zhang']}/correction-items", params=scope
        ).json()["items"]
        if it["unit_id"] == "q1"
    ][0]
    assert it_q1_cleared["correction_note"] is None

    # 4. 两个独立 Session 模拟并发读取同一 revision，先后执行条件更新 → 后者必须抛 LinkVersionConflict
    db1 = SessionLocal()
    db2 = SessionLocal()
    try:
        a1 = db1.get(HomeworkAssignment, aid)
        a2 = db2.get(HomeworkAssignment, aid)
        assert a1.revision == rev and a2.revision == rev
        res1 = patch_student_correction_items(
            db1,
            a1,
            env["s_zhang"],
            rev,
            [{"unit_id": "q1", "correction_status": "still_wrong", "correction_note": "首写保留"}],
        )
        assert res1["revision"] == rev + 1
        try:
            patch_student_correction_items(
                db2,
                a2,
                env["s_zhang"],
                rev,
                [{"unit_id": "q1", "correction_status": "corrected", "correction_note": "并发覆盖"}],
            )
            raise AssertionError("stale concurrent PATCH must raise LinkVersionConflict")
        except LinkVersionConflict:
            pass
    finally:
        db1.close()
        db2.close()

    # 校验数据库仍保留首写内容
    it_final = [
        it
        for it in client.get(
            f"{API_HW}/assignments/{aid}/students/{env['s_zhang']}/correction-items", params=scope
        ).json()["items"]
        if it["unit_id"] == "q1"
    ][0]
    assert it_final["correction_status"] == "still_wrong"
    assert it_final["correction_note"] == "首写保留"


def test_review_include_zero_loss_sync_no_phantom_added_students(client):
    """Codex [5]：include_zero_loss=True 的 0 题全对生在无改动同步预览中不误报为 added_students。"""
    db = SessionLocal()
    try:
        env = _seed_physics_env(db, tag="rev_zero")
        paper = _seed_paper(db, env)
    finally:
        db.close()

    r_prev = client.post(
        f"{API_HW}/correction/preview",
        json={
            "teaching_class_id": env["cls1_id"],
            "academic_year_id": env["ay_id"],
            "subject": "物理",
            "paper_version_id": paper["pv_id"],
            "correction_mode": "personal_loss",
            "include_zero_loss": True,
            "assigned_date": "2026-11-15",
        },
    )
    assert r_prev.status_code == 200
    assert r_prev.json()["expected_student_count"] == 3
    r_conf = client.post(f"{API_HW}/correction/confirm", json={"token": r_prev.json()["token"]})
    assert r_conf.status_code == 200
    aid = r_conf.json()["assignment_id"]

    scope = {
        "mode": "teaching",
        "teaching_class_id": env["cls1_id"],
        "academic_year_id": env["ay_id"],
        "subject": "物理",
    }
    r_sp = client.post(f"{API_HW}/assignments/{aid}/correction-sync/preview", params=scope)
    assert r_sp.status_code == 200, r_sp.text
    sp = r_sp.json()
    assert sp["added_students"] == []
    assert sp["removed_students"] == []
    assert sp["student_diffs"] == []
    assert sp["has_changes"] is False


def test_review_selected_units_group_transition_reconciles_sync(client):
    """Codex [6]：selected_units 含 group:<key> 在子题满分全部确认后自动展开对齐，不报 422。"""
    db = SessionLocal()
    try:
        env = _seed_physics_env(db, tag="rev_grp")
        pv = WsPaperVersion(
            academic_year_id=env["ay_id"],
            exam_event_id=env["ev1_id"],
            exam_name="期中测试",
            exam_date=date(2026, 11, 10),
            subject="物理",
            paper_variant="A卷",
            version_no=1,
            revision_counter=1,
            status="confirmed",
        )
        db.add(pv)
        db.flush()
        ci = WsPaperClassImport(
            paper_version_id=pv.id,
            teaching_class_id=env["cls1_id"],
            academic_year_id=env["ay_id"],
            exam_event_id=env["ev1_id"],
            filename="group_scores.xlsx",
            file_format="xlsx",
            content_digest="grp-v1",
            status="confirmed",
        )
        db.add(ci)
        db.flush()
        it_a = WsPaperScoringItem(
            paper_version_id=pv.id,
            item_id="q18_1",
            col_key="c1",
            source_col_index=1,
            source_label="第18(1)题",
            question_no="18",
            sub_no="1",
            group_key="g18",
            group_label="第18题",
            max_points=None,
            max_points_source="unknown",
            review_status="review",
            scoring_mode="regular",
            sort_order=1,
        )
        it_b = WsPaperScoringItem(
            paper_version_id=pv.id,
            item_id="q18_2",
            col_key="c2",
            source_col_index=2,
            source_label="第18(2)题",
            question_no="18",
            sub_no="2",
            group_key="g18",
            group_label="第18题",
            max_points=None,
            max_points_source="unknown",
            review_status="review",
            scoring_mode="regular",
            sort_order=2,
        )
        db.add_all([it_a, it_b])
        db.flush()
        grp = WsPaperItemGroup(
            paper_version_id=pv.id,
            group_key="g18",
            group_label="第18题",
            max_points=8.0,
            max_points_source="paper_text",
            max_points_evidence="卷面标注8分",
            member_item_ids=["q18_1", "q18_2"],
            confirm_seq=1,
        )
        db.add(grp)
        for idx, (pid, nm, sid, sa, sb) in enumerate(
            [
                (env["s_zhang"], "张明", "T001", 2.0, 3.0),
                (env["s_li"], "李华", "T002", 3.0, 5.0),
            ],
            start=1,
        ):
            resp = WsPaperStudentResponse(
                paper_version_id=pv.id,
                class_import_id=ci.id,
                teaching_class_id=env["cls1_id"],
                identity_id=pid,
                row_index=idx,
                student_name=nm,
                student_id_text=sid,
                match_status="matched",
                row_status="committed",
                reported_total=sa + sb,
            )
            db.add(resp)
            db.flush()
            db.add_all([
                WsPaperItemScore(
                    paper_version_id=pv.id,
                    response_id=resp.id,
                    scoring_item_id=it_a.id,
                    identity_id=pid,
                    score=sa,
                    score_status="scored",
                    raw_score_text=str(int(sa)),
                ),
                WsPaperItemScore(
                    paper_version_id=pv.id,
                    response_id=resp.id,
                    scoring_item_id=it_b.id,
                    identity_id=pid,
                    score=sb,
                    score_status="scored",
                    raw_score_text=str(int(sb)),
                ),
            ])
        db.commit()
        pv_id, it_a_id, it_b_id = pv.id, it_a.id, it_b.id
    finally:
        db.close()

    # 1. 以 group:g18 布置 selected_units 订正
    r_prev = client.post(
        f"{API_HW}/correction/preview",
        json={
            "teaching_class_id": env["cls1_id"],
            "academic_year_id": env["ay_id"],
            "subject": "物理",
            "paper_version_id": pv_id,
            "correction_mode": "selected_units",
            "unit_ids": ["group:g18"],
            "assigned_date": "2026-11-15",
        },
    )
    assert r_prev.status_code == 200, r_prev.text
    r_conf = client.post(f"{API_HW}/correction/confirm", json={"token": r_prev.json()["token"]})
    assert r_conf.status_code == 200, r_conf.text
    aid = r_conf.json()["assignment_id"]

    # 2. 确认两个子题满分 3 和 5，item_stats 切换为 children_confirmed（不再输出 group:g18）
    db = SessionLocal()
    try:
        pv = db.get(WsPaperVersion, pv_id)
        pv.revision_counter = 2
        a_obj = db.get(WsPaperScoringItem, it_a_id)
        b_obj = db.get(WsPaperScoringItem, it_b_id)
        a_obj.max_points = 3.0
        a_obj.max_points_source = "teacher_manual"
        a_obj.review_status = "confirmed"
        b_obj.max_points = 5.0
        b_obj.max_points_source = "teacher_manual"
        b_obj.review_status = "confirmed"
        db.commit()
    finally:
        db.close()

    scope = {
        "mode": "teaching",
        "teaching_class_id": env["cls1_id"],
        "academic_year_id": env["ay_id"],
        "subject": "物理",
    }
    r_sp = client.post(f"{API_HW}/assignments/{aid}/correction-sync/preview", params=scope)
    assert r_sp.status_code == 200, r_sp.text
    sp = r_sp.json()
    assert sp["has_changes"] is True
    assert len(sp["reconciled_units"]) == 1
    assert sp["reconciled_units"][0]["from_unit_id"] == "group:g18"
    assert sp["reconciled_units"][0]["to_unit_ids"] == ["q18_1", "q18_2"]

    r_sc = client.post(
        f"{API_HW}/assignments/{aid}/correction-sync/confirm",
        params=scope,
        json={"token": sp["token"]},
    )
    assert r_sc.status_code == 200, r_sc.text
    assert r_sc.json()["snapshot_version"] == 2

    # 校验张明题单：group:g18 已归档，q18_1/q18_2 成为活跃题单
    r_zh = client.get(f"{API_HW}/assignments/{aid}/students/{env['s_zhang']}/correction-items", params=scope).json()
    assert [it["unit_id"] for it in r_zh["items"]] == ["q18_1", "q18_2"]
    assert [it["unit_id"] for it in r_zh["removed_items"]] == ["group:g18"]

    # 再次同步预览无报错且无多余差异
    r_sp2 = client.post(f"{API_HW}/assignments/{aid}/correction-sync/preview", params=scope)
    assert r_sp2.status_code == 200, r_sp2.text
    assert r_sp2.json()["has_changes"] is False


def test_review_r2_p2_removed_correction_students_all_and_partial_and_isolation(client):
    """二轮复审 P2：全部移出与部分移出均返回独立只读 removed_correction_students，且不污染分母与跨域。"""
    db = SessionLocal()
    try:
        env = _seed_physics_env(db, tag="rev_r2_p2")
        paper = _seed_paper(db, env, exam_date=date(2026, 11, 10), rev=1)
    finally:
        db.close()

    scope = {
        "mode": "teaching",
        "teaching_class_id": env["cls1_id"],
        "academic_year_id": env["ay_id"],
        "subject": "物理",
    }

    # ── 场景 1：仅给张明布置个人失分题，保持默认 missing，核分全对后确认同步（全部移出） ──
    r_prev_all = client.post(
        f"{API_HW}/correction/preview",
        json={
            "teaching_class_id": env["cls1_id"],
            "academic_year_id": env["ay_id"],
            "subject": "物理",
            "paper_version_id": paper["pv_id"],
            "correction_mode": "personal_loss",
            "identity_ids": [env["s_zhang"]],
            "assigned_date": "2026-11-15",
            "initial_status": "missing",
            "content": "期中测试 张明个人订正",
        },
    )
    assert r_prev_all.status_code == 200, r_prev_all.text
    r_conf_all = client.post(
        f"{API_HW}/correction/confirm", json={"token": r_prev_all.json()["token"]}
    )
    assert r_conf_all.status_code == 200, r_conf_all.text
    aid_all = r_conf_all.json()["assignment_id"]

    # ── 场景 2：再建一个全班批次（张明+李华），张明标 submitted，李华保持 missing（部分移出） ──
    r_prev_part = client.post(
        f"{API_HW}/correction/preview",
        json={
            "teaching_class_id": env["cls1_id"],
            "academic_year_id": env["ay_id"],
            "subject": "物理",
            "paper_version_id": paper["pv_id"],
            "correction_mode": "personal_loss",
            "assigned_date": "2026-11-16",
            "initial_status": "missing",
            "content": "期中测试 班级订正",
        },
    )
    assert r_prev_part.status_code == 200, r_prev_part.text
    r_conf_part = client.post(
        f"{API_HW}/correction/confirm", json={"token": r_prev_part.json()["token"]}
    )
    assert r_conf_part.status_code == 200, r_conf_part.text
    aid_part = r_conf_part.json()["assignment_id"]
    rev_part = r_conf_part.json()["revision"]

    r_mark_sub = client.patch(
        f"{API_HW}/assignments/{aid_part}",
        params=scope,
        json={"revision": rev_part, "rows": [{"person_id": env["s_zhang"], "status": "submitted"}]},
    )
    assert r_mark_sub.status_code == 200, r_mark_sub.text

    # 核分 r2：张明和李华全部改为满分（全部移出批次应交归零；部分移出批次李华移出、张明因已交保留）
    db = SessionLocal()
    try:
        pv = db.get(WsPaperVersion, paper["pv_id"])
        pv.revision_counter = 2
        for (pid, item_id, full_score) in [
            (env["s_zhang"], "q1", 4.0),
            (env["s_zhang"], "q3", 10.0),
            (env["s_li"], "q2", 6.0),
        ]:
            sc = db.get(WsPaperItemScore, paper["scores"][(pid, item_id)])
            sc.score = full_score
            sc.score_status = "scored"
        db.commit()
    finally:
        db.close()

    # 确认同步：全部移出批次
    r_sp_all = client.post(f"{API_HW}/assignments/{aid_all}/correction-sync/preview", params=scope)
    assert r_sp_all.status_code == 200, r_sp_all.text
    r_sc_all = client.post(
        f"{API_HW}/assignments/{aid_all}/correction-sync/confirm",
        params=scope,
        json={"token": r_sp_all.json()["token"]},
    )
    assert r_sc_all.status_code == 200, r_sc_all.text

    det_all = client.get(f"{API_HW}/assignments/{aid_all}", params=scope).json()
    assert det_all["expected_count"] == 0
    assert det_all["submitted"] == 0
    assert det_all["missing"] == 0
    assert det_all["rate_unavailable"] is True
    assert det_all["submissions"] == []
    assert det_all["has_correction_items"] is True
    assert det_all["removed_correction_students"] == [
        {
            "person_id": env["s_zhang"],
            "name": "张明",
            "removed_item_count": 2,
            "historical_submission_status": "missing",
            "removed_at_revision": 2,
        }
    ]

    r_zh_hist = client.get(
        f"{API_HW}/assignments/{aid_all}/students/{env['s_zhang']}/correction-items",
        params=scope,
    )
    assert r_zh_hist.status_code == 200
    assert r_zh_hist.json()["submission_status"] == "removed"
    assert r_zh_hist.json()["historical_submission_status"] == "missing"
    assert r_zh_hist.json()["removed_count"] == 2

    # 确认同步：部分移出批次
    r_sp_part = client.post(f"{API_HW}/assignments/{aid_part}/correction-sync/preview", params=scope)
    assert r_sp_part.status_code == 200, r_sp_part.text
    r_sc_part = client.post(
        f"{API_HW}/assignments/{aid_part}/correction-sync/confirm",
        params=scope,
        json={"token": r_sp_part.json()["token"]},
    )
    assert r_sc_part.status_code == 200, r_sc_part.text

    det_part = client.get(f"{API_HW}/assignments/{aid_part}", params=scope).json()
    assert det_part["expected_count"] == 1
    assert det_part["submitted"] == 1
    assert det_part["missing"] == 0
    assert det_part["submission_rate"] == 1.0
    assert [s["person_id"] for s in det_part["submissions"]] == [env["s_zhang"]]
    assert det_part["removed_correction_students"] == [
        {
            "person_id": env["s_li"],
            "name": "李华",
            "removed_item_count": 1,
            "historical_submission_status": "missing",
            "removed_at_revision": 2,
        }
    ]

    # ── 场景 3：跨域 homeroom 视角严禁泄露 removed_correction_students ──
    homeroom_scope = {
        "mode": "homeroom",
        "class_id": env["adm_id"],
        "academic_year_id": env["ay_id"],
    }
    r_hr_all = client.get(f"{API_HW}/assignments/{aid_all}", params=homeroom_scope)
    assert r_hr_all.status_code == 200, r_hr_all.text
    assert r_hr_all.json()["removed_correction_students"] == []
    assert r_hr_all.json()["has_correction_items"] is False

    r_hr_part = client.get(f"{API_HW}/assignments/{aid_part}", params=homeroom_scope)
    assert r_hr_part.status_code == 200, r_hr_part.text
    assert r_hr_part.json()["removed_correction_students"] == []
    assert r_hr_part.json()["has_correction_items"] is False
