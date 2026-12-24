"""Issue #10 (B3) 综合验收测试：统一两侧关注队列、多目标独立完成与课堂证据、固定起点复查、旧库迁移恢复。

全部使用独立临时目录与合成数据，覆盖：
1. 同人同时下降、作业异常、有两条跟进只占一行，全部来源可见，卡片/筛选列表/记录数可核对；
2. 暂缓、核实、手动补选（区分系统推荐）、记录表扬，以及班主任/教学双域隔离与越界 404；
3. 一个干预含两个目标独立完成、无新考试登记课堂证据、结案独立于改善、未考试/离班/已恢复/重新打开；
4. 班主任与教学两侧固定起点复查：默认固定起点、固定两场表头、保留已改善者、标出不可比原因与动作；
5. 旧库（0022）升级到 0023、幂等重复升级、降级回滚到 0022 与备份恢复。
"""

import os
import shutil
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest


@pytest.fixture()
def b3_env(tmp_path, monkeypatch):
    """隔离 EXAM_TRACKER_DIR / BACKUP_DIR，创建班主任 + 教学双域合成数据。"""
    data_dir = tmp_path / "data"
    backup_dir = tmp_path / "backups"
    data_dir.mkdir()
    backup_dir.mkdir()
    monkeypatch.setenv("EXAM_TRACKER_DIR", str(data_dir))
    monkeypatch.setenv("EXAM_TRACKER_BACKUP_DIR", str(backup_dir))

    # Reload db engine for isolated tmp DB
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    import app.db.models as db_models
    from app.db.schema import ensure_app_schema

    db_path = data_dir / "exam_tracker.db"
    engine = create_engine(
        f"sqlite:///{db_path}",
        connect_args={"check_same_thread": False},
    )
    monkeypatch.setattr(db_models, "engine", engine)
    monkeypatch.setattr(db_models, "SessionLocal", sessionmaker(autocommit=False, autoflush=False, bind=engine))
    ensure_app_schema()

    from fastapi.testclient import TestClient
    from app.main import app
    from app.db.models import HomeworkSetting, Teacher
    from app.db.workspace_models import (
        AcademicYear,
        AdministrativeClass,
        Enrollment,
        HomeworkAssignment,
        HomeworkSubmission,
        ScoreFact,
        TeachingClass,
        TeachingClassMember,
        TeachingExamScope,
        WsStudentAlias,
        WsStudentIdentity,
    )

    today = date.today()
    ay_start = today - timedelta(days=120)
    ay_end = today + timedelta(days=120)

    db = db_models.SessionLocal()
    try:
        db.merge(Teacher(id=1, name="合成教师", target_class_high1=1))
        db.merge(HomeworkSetting(key="active_grade", value="1"))
        db.flush()

        ay = AcademicYear(
            name="2026-2027合成学年",
            start_date=ay_start,
            end_date=ay_end,
        )
        db.add(ay)
        db.flush()

        h_cls = AdministrativeClass(
            academic_year_id=ay.id,
            grade=1,
            class_num=1,
            label="高一(1)班",
        )
        t_cls = TeachingClass(
            academic_year_id=ay.id,
            grade=1,
            subject="物理",
            label="高一物理1班",
        )
        db.add_all([h_cls, t_cls])
        db.flush()

        # Homeroom students:
        # s_multi: 持续下滑 + 作业异常 + 两条跟进(1 due_ready, 1 due_pending)
        # s_recover: 期中下滑，期末恢复（用于固定起点复查保留已改善者）
        # s_manual: 无系统异常，用于教师手动补选
        # s_absent: 期末缺考（不可比 -> 补录动作）
        # s_left: 已离班（保留历史跟进）
        # s_noexam: 无考试（未考试场景）
        h_names = {
            "multi": "合成甲",
            "recover": "合成乙",
            "manual": "合成丙",
            "absent": "合成丁",
            "left": "合成戊",
            "noexam": "合成己",
        }
        h_ids = {}
        for idx, (k, name) in enumerate(h_names.items(), start=1):
            ident = WsStudentIdentity(data_domain="homeroom", display_name=name)
            db.add(ident)
            db.flush()
            h_ids[k] = ident.id
            db.add(
                WsStudentAlias(
                    identity_id=ident.id,
                    data_domain="homeroom",
                    academic_year_id=ay.id,
                    alias_value=f"26010{idx}",
                    valid_from=ay_start,
                )
            )
            db.add(
                Enrollment(
                    admin_class_id=h_cls.id,
                    identity_id=ident.id,
                    valid_from=ay_start,
                    valid_to=(today - timedelta(days=5)) if k == "left" else None,
                    status="left" if k == "left" else "active",
                )
            )

        # Teaching students: t_drop (物理明显下滑 + 作业异常), t_improve (物理显著进步), t_manual (手动补选)
        t_names = {"drop": "教学甲", "improve": "教学乙", "manual": "教学丙", "absent": "教学丁"}
        t_ids = {}
        for idx, (k, name) in enumerate(t_names.items(), start=1):
            ident = WsStudentIdentity(data_domain="teaching", display_name=name)
            db.add(ident)
            db.flush()
            t_ids[k] = ident.id
            db.add(
                WsStudentAlias(
                    identity_id=ident.id,
                    data_domain="teaching",
                    academic_year_id=ay.id,
                    alias_value=f"T0{idx}",
                    valid_from=ay_start,
                )
            )
            db.add(
                TeachingClassMember(
                    teaching_class_id=t_cls.id,
                    identity_id=ident.id,
                    valid_from=ay_start,
                )
            )

        d1 = today - timedelta(days=60)
        d2 = today - timedelta(days=30)
        d3 = today - timedelta(days=3)

        def add_h_score(pid, exam_name, exam_date, rank, math_pct, raw_score=260.0):
            db.add(
                ScoreFact(
                    data_domain="homeroom",
                    academic_year_id=ay.id,
                    exam_name=exam_name,
                    exam_date=exam_date,
                    class_ref_id=h_cls.id,
                    identity_id=pid,
                    total_type="主三门",
                    score=raw_score,
                    xueji_rank=rank,
                    grade_rank=rank,
                    grade_percentile=round(rank / 500.0, 4) if rank is not None else None,
                    source="synthetic",
                )
            )
            db.add(
                ScoreFact(
                    data_domain="homeroom",
                    academic_year_id=ay.id,
                    exam_name=exam_name,
                    exam_date=exam_date,
                    class_ref_id=h_cls.id,
                    identity_id=pid,
                    subject="数学",
                    score=85.0 if math_pct is not None else None,
                    grade_percentile=math_pct,
                    source="synthetic",
                )
            )

        # s_multi: 持续下滑 100 -> 180 -> 260
        add_h_score(h_ids["multi"], "月考一", d1, 100, 0.20)
        add_h_score(h_ids["multi"], "期中", d2, 180, 0.36)
        add_h_score(h_ids["multi"], "期末", d3, 260, 0.52)

        # s_recover: 期中下滑 120 -> 220，期末恢复到 110
        add_h_score(h_ids["recover"], "月考一", d1, 120, 0.24)
        add_h_score(h_ids["recover"], "期中", d2, 220, 0.44)
        add_h_score(h_ids["recover"], "期末", d3, 110, 0.22)

        # s_manual: 平稳 150 -> 150 -> 150
        add_h_score(h_ids["manual"], "月考一", d1, 150, 0.30)
        add_h_score(h_ids["manual"], "期中", d2, 150, 0.30)
        add_h_score(h_ids["manual"], "期末", d3, 150, 0.30)

        # s_absent: 月考一 100 -> 期中 200（下滑入选）-> 期末缺考
        add_h_score(h_ids["absent"], "月考一", d1, 100, 0.20)
        add_h_score(h_ids["absent"], "期中", d2, 200, 0.40)
        add_h_score(h_ids["absent"], "期末", d3, None, None, raw_score=None)

        # Homeroom homework anomaly for s_multi (3 consecutive days missing -> 作业风险型)
        import json

        expected_h = json.dumps([h_ids["multi"], h_ids["recover"], h_ids["manual"]])
        for offset in (4, 3, 2, 1):
            asg = HomeworkAssignment(
                data_domain="homeroom",
                class_ref_id=h_cls.id,
                academic_year_id=ay.id,
                subject="数学",
                homework_type="每日作业",
                assigned_date=today - timedelta(days=offset),
                batch_token=f"b3-h-hw-{offset}",
                expected_members_json=expected_h,
                status="active",
            )
            db.add(asg)
            db.flush()
            db.add(
                HomeworkSubmission(
                    assignment_id=asg.id,
                    person_id=h_ids["multi"],
                    submission_status="missing",
                )
            )

        # Teaching scores (Grade 1 physics -> grade_percentile)
        t_exams = {}
        for ex_name, ex_date in (("月考一", d1), ("期中", d2), ("期末", d3)):
            tes = TeachingExamScope(
                academic_year_id=ay.id,
                grade=1,
                subject="物理",
                exam_name=ex_name,
                exam_date=ex_date,
            )
            db.add(tes)
            db.flush()
            t_exams[ex_name] = tes.id

        def add_t_score(pid, exam_name, exam_date, pct, raw=80.0):
            db.add(
                ScoreFact(
                    data_domain="teaching",
                    academic_year_id=ay.id,
                    exam_name=exam_name,
                    exam_date=exam_date,
                    class_ref_id=t_cls.id,
                    teaching_exam_id=t_exams[exam_name],
                    identity_id=pid,
                    subject="物理",
                    score=raw,
                    grade_percentile=pct,
                    source="synthetic",
                )
            )

        # t_drop: 0.20 -> 0.40 (drops 20 pct at 期中) -> 0.25 (recovers at 期末!)
        add_t_score(t_ids["drop"], "月考一", d1, 0.20, 88.0)
        add_t_score(t_ids["drop"], "期中", d2, 0.40, 72.0)
        add_t_score(t_ids["drop"], "期末", d3, 0.25, 85.0)
        # t_improve: 0.50 -> 0.30 -> 0.15 (显著进步)
        add_t_score(t_ids["improve"], "月考一", d1, 0.50, 68.0)
        add_t_score(t_ids["improve"], "期中", d2, 0.30, 80.0)
        add_t_score(t_ids["improve"], "期末", d3, 0.15, 92.0)
        # t_manual: steady 0.30 -> 0.30 -> 0.30
        add_t_score(t_ids["manual"], "月考一", d1, 0.30, 80.0)
        add_t_score(t_ids["manual"], "期中", d2, 0.30, 80.0)
        add_t_score(t_ids["manual"], "期末", d3, 0.30, 80.0)
        # t_absent: 0.20 -> 0.40 (drops at 期中) -> 期末缺考
        add_t_score(t_ids["absent"], "月考一", d1, 0.20, 88.0)
        add_t_score(t_ids["absent"], "期中", d2, 0.40, 72.0)
        add_t_score(t_ids["absent"], "期末", d3, None, None)

        ay_id = ay.id
        h_cls_id = h_cls.id
        t_cls_id = t_cls.id
        db.commit()
    finally:
        db.close()

    client = TestClient(app)
    return {
        "client": client,
        "ay_id": ay_id,
        "h_cls_id": h_cls_id,
        "t_cls_id": t_cls_id,
        "h_ids": h_ids,
        "t_ids": t_ids,
        "today": today,
        "d1": d1,
        "d2": d2,
        "d3": d3,
        "db_path": db_path,
        "tmp_path": tmp_path,
    }


def test_per_person_merge_reconciliation_and_manual_vs_system(b3_env):
    """验收 1：同人同时下降、作业异常、有两条跟进只占一行；卡片、筛选列表与记录数可核对；手动补选区分于系统推荐。"""
    client = b3_env["client"]
    ay_id = b3_env["ay_id"]
    h_cls_id = b3_env["h_cls_id"]
    h_ids = b3_env["h_ids"]
    today = b3_env["today"]
    d2 = b3_env["d2"]

    # 给 s_multi 建两条到期跟进：
    # 1) 开始日早于期末 -> due_ready（已有期末新结果）
    r1 = client.post(
        f"/api/v1/homeroom/students/{h_ids['multi']}/notes",
        params={"academic_year_id": ay_id, "class_id": h_cls_id},
        json={
            "date": (d2 + timedelta(days=1)).isoformat(),
            "category": "谈话",
            "content": "期中后谈话",
            "problem": "持续下滑跟进1",
            "measures": "每周一次错题面批",
            "start_date": (d2 + timedelta(days=1)).isoformat(),
            "review_date": today.isoformat(),
            "targets": [{"metric": "total:主三门", "status": "open"}],
        },
    )
    assert r1.status_code == 200, r1.text

    # 2) 第二条跟进开始日在今日（之后尚无新考）-> due_pending
    r2 = client.post(
        f"/api/v1/homeroom/students/{h_ids['multi']}/notes",
        params={"academic_year_id": ay_id, "class_id": h_cls_id},
        json={
            "date": today.isoformat(),
            "category": "观察",
            "content": "作业缺交专项跟进",
            "problem": "作业异常跟进2",
            "measures": "每日放学前核对作业本",
            "start_date": today.isoformat(),
            "review_date": today.isoformat(),
            "targets": [{"metric": "subject:数学", "status": "open"}],
            "force": True,
        },
    )
    assert r2.status_code == 200, r2.text

    # 教师手动补选 s_manual（无系统推荐信号）
    m_res = client.post(
        "/api/v1/homeroom/diagnosis/attention-queue/actions",
        params={"academic_year_id": ay_id, "class_id": h_cls_id},
        json={
            "person_id": h_ids["manual"],
            "action_type": "manual_add",
            "reason": "课堂走神，教师主动加入观察",
        },
    )
    assert m_res.status_code == 200, m_res.text

    q_res = client.get(
        "/api/v1/homeroom/diagnosis/attention-queue",
        params={"academic_year_id": ay_id, "class_id": h_cls_id},
    )
    assert q_res.status_code == 200, q_res.text
    queue = q_res.json()

    # 同人只占一行
    person_ids = [it["person_id"] for it in queue["items"]]
    assert len(person_ids) == len(set(person_ids))

    multi_row = next(it for it in queue["items"] if it["person_id"] == h_ids["multi"])
    source_kinds = {s["kind"] for s in multi_row["sources"]}
    assert "score_decline" in source_kinds
    assert "homework_risk" in source_kinds
    assert "follow_up" in source_kinds
    assert multi_row["follow_up_summary"]["open_record_count"] == 2
    assert multi_row["follow_up_summary"]["due_ready_count"] == 1
    assert multi_row["follow_up_summary"]["due_pending_count"] == 1
    assert "due_ready" in multi_row["buckets"]
    assert "due_pending" in multi_row["buckets"]
    assert "new_check" in multi_row["buckets"]
    assert multi_row["last_measures"] in ("每日放学前核对作业本", "每周一次错题面批")
    assert multi_row["change_window"]["summary"]
    assert multi_row["homework_facts"]["missing_30d"] >= 3
    assert multi_row["feedback_slot"]["subject_type"] == "attention_queue_item"

    # 手动补选学生与系统推荐学生可明确区分
    manual_row = next(it for it in queue["items"] if it["person_id"] == h_ids["manual"])
    assert manual_row["origin"] == "manual"
    assert manual_row["is_manual_added"] is True
    assert "new_check" in manual_row["buckets"]
    assert multi_row["origin"] == "system"
    assert multi_row["is_manual_added"] is False

    # 卡片计数与统一复查列表 1:1 可核对
    fu_res = client.get(
        "/api/v1/homeroom/diagnosis/research/follow-ups",
        params={"academic_year_id": ay_id, "class_id": h_cls_id, "filter": "all"},
    )
    assert fu_res.status_code == 200
    fu_counts = fu_res.json()["counts"]
    assert queue["buckets"]["due_ready"]["record_count"] == fu_counts["due_ready_n"]
    assert queue["buckets"]["due_pending"]["record_count"] == fu_counts["due_pending_n"]
    assert queue["totals"]["open_follow_up_records"] == fu_counts["open_n"]
    for bkey in ("due_ready", "due_pending", "new_check", "praise_worthy"):
        filtered = [it for it in queue["items"] if bkey in it["buckets"]]
        assert queue["buckets"][bkey]["person_count"] == len(filtered)


def test_queue_actions_defer_verify_praise_and_domain_isolation(b3_env):
    """暂缓、核实、表扬及班主任/教学域隔离与越界 404。"""
    client = b3_env["client"]
    ay_id = b3_env["ay_id"]
    h_cls_id = b3_env["h_cls_id"]
    t_cls_id = b3_env["t_cls_id"]
    h_ids = b3_env["h_ids"]
    t_ids = b3_env["t_ids"]
    today = b3_env["today"]

    # 越界：用教学学生 ID 调用班主任队列动作 -> 404
    bad = client.post(
        "/api/v1/homeroom/diagnosis/attention-queue/actions",
        params={"academic_year_id": ay_id, "class_id": h_cls_id},
        json={"person_id": t_ids["drop"], "action_type": "manual_add"},
    )
    assert bad.status_code == 404

    # 暂缓 s_multi -> 从 new_check 移出，计入 deferred_person_count
    d_res = client.post(
        "/api/v1/homeroom/diagnosis/attention-queue/actions",
        params={"academic_year_id": ay_id, "class_id": h_cls_id},
        json={
            "person_id": h_ids["multi"],
            "action_type": "defer",
            "defer_until": (today + timedelta(days=5)).isoformat(),
            "reason": "家长约在下周沟通",
        },
    )
    assert d_res.status_code == 200
    q1 = client.get(
        "/api/v1/homeroom/diagnosis/attention-queue",
        params={"academic_year_id": ay_id, "class_id": h_cls_id},
    ).json()
    m1 = next(it for it in q1["items"] if it["person_id"] == h_ids["multi"])
    assert "new_check" not in m1["buckets"]
    assert m1["manual_queue_state"]["state"] == "deferred"
    assert q1["totals"]["deferred_person_count"] == 1

    # 记录表扬 -> 创建奖惩档案并进入 praise_worthy
    p_res = client.post(
        "/api/v1/homeroom/diagnosis/attention-queue/actions",
        params={"academic_year_id": ay_id, "class_id": h_cls_id},
        json={
            "person_id": h_ids["recover"],
            "action_type": "praise",
            "reason": "期末进步显著，课堂积极回答问题",
        },
    )
    assert p_res.status_code == 200
    assert p_res.json()["note_id"] is not None

    q2 = client.get(
        "/api/v1/homeroom/diagnosis/attention-queue",
        params={"academic_year_id": ay_id, "class_id": h_cls_id},
    ).json()
    rec_row = next(it for it in q2["items"] if it["person_id"] == h_ids["recover"])
    assert "praise_worthy" in rec_row["buckets"]
    assert rec_row["praise_records_count"] >= 1

    # 教学域核实 + 手动补选互不串域
    tm = client.post(
        "/api/v1/teaching/diagnosis/attention-queue/actions",
        params={"academic_year_id": ay_id, "teaching_class_id": t_cls_id, "subject": "物理"},
        json={"person_id": t_ids["manual"], "action_type": "manual_add", "reason": "实验课需辅导"},
    )
    assert tm.status_code == 200
    tq = client.get(
        "/api/v1/teaching/diagnosis/attention-queue",
        params={"academic_year_id": ay_id, "teaching_class_id": t_cls_id, "subject": "物理"},
    ).json()
    assert tq["mode"] == "teaching"
    assert any(it["person_id"] == t_ids["manual"] and it["origin"] == "manual" for it in tq["items"])
    assert any(it["person_id"] == t_ids["improve"] and "praise_worthy" in it["buckets"] for it in tq["items"])
    # 班主任学生绝不出现在教学队列
    assert all(it["person_id"] not in set(h_ids.values()) for it in tq["items"])


def test_multi_target_independent_close_classroom_evidence_and_edge_cases(b3_env):
    """验收 2：一个干预含两个目标独立完成；无新考试登记课堂证据；结案独立于改善；未考试/离班/重新打开全覆盖。"""
    client = b3_env["client"]
    ay_id = b3_env["ay_id"]
    h_cls_id = b3_env["h_cls_id"]
    h_ids = b3_env["h_ids"]
    today = b3_env["today"]

    # 1. 创建含两个目标的干预（s_noexam 无考试场景）
    create_res = client.post(
        f"/api/v1/homeroom/students/{h_ids['noexam']}/notes",
        params={"academic_year_id": ay_id, "class_id": h_cls_id},
        json={
            "date": today.isoformat(),
            "category": "谈话",
            "content": "新转入建立双目标干预",
            "problem": "主科基础待夯实",
            "measures": "每日基础题打卡",
            "start_date": today.isoformat(),
            "review_date": today.isoformat(),
            "targets": [
                {"metric": "total:主三门", "status": "open"},
                {"metric": "subject:数学", "status": "open"},
            ],
        },
    )
    assert create_res.status_code == 200, create_res.text
    note_id = create_res.json()["id"]

    # 2. 独立完成目标 1（即使 outcome_status='unchanged'，结案独立于改善），
    #    目标 2 在无新考试时登记课堂证据且保持 open
    patch1 = client.patch(
        f"/api/v1/homeroom/notes/{note_id}",
        params={"academic_year_id": ay_id, "class_id": h_cls_id},
        json={
            "targets": [
                {
                    "metric": "total:主三门",
                    "status": "done",
                    "outcome_status": "unchanged",
                    "result_note": "阶段性调整策略，本目标先结案",
                },
                {
                    "metric": "subject:数学",
                    "status": "open",
                    "outcome_status": "classroom_observed",
                    "classroom_evidence": "无新考试；本周两次课堂板演均独立正确完成",
                    "evidence_date": today.isoformat(),
                },
            ]
        },
    )
    assert patch1.status_code == 200, patch1.text
    body1 = patch1.json()
    assert body1["status"] == "open"  # 目标 2 仍 open，整条保持 open
    t_map = {t["metric"]: t for t in body1["targets"]}
    assert t_map["total:主三门"]["status"] == "done"
    assert t_map["total:主三门"]["outcome_status"] == "unchanged"
    assert t_map["subject:数学"]["status"] == "open"
    assert "课堂板演" in t_map["subject:数学"]["classroom_evidence"]

    # 复查对照应暴露课堂证据，且无考试目标给出 pending + recommended_action
    rc = client.get(
        "/api/v1/homeroom/diagnosis/review-contrast",
        params={"follow_up_id": note_id, "academic_year_id": ay_id, "class_id": h_cls_id},
    )
    assert rc.status_code == 200
    rc_body = rc.json()
    assert rc_body["target_summary"]["done_n"] == 1
    assert rc_body["target_summary"]["open_n"] == 1
    assert rc_body["target_summary"]["classroom_evidence_n"] == 1
    assert rc_body["status"] == "pending"
    assert rc_body["recommended_action"] is not None

    # 3. 全部关闭 -> 重新打开目标 1
    patch2 = client.patch(
        f"/api/v1/homeroom/notes/{note_id}",
        params={"academic_year_id": ay_id, "class_id": h_cls_id},
        json={
            "targets": [
                {"metric": "total:主三门", "status": "done"},
                {"metric": "subject:数学", "status": "done"},
            ]
        },
    )
    assert patch2.status_code == 200
    assert patch2.json()["status"] == "done"

    reopen = client.patch(
        f"/api/v1/homeroom/notes/{note_id}",
        params={"academic_year_id": ay_id, "class_id": h_cls_id},
        json={
            "targets": [
                {"metric": "total:主三门", "status": "open"},
                {"metric": "subject:数学", "status": "done"},
            ]
        },
    )
    assert reopen.status_code == 200
    assert reopen.json()["status"] == "open"
    r_map = {t["metric"]: t for t in reopen.json()["targets"]}
    assert r_map["total:主三门"]["status"] == "open"
    assert r_map["total:主三门"]["closed_at"] is None
    assert r_map["subject:数学"]["status"] == "done"

    # 4. 离班学生历史跟进：保留记录，标注 transferred_out + check_roster 动作
    from app.db.models import SessionLocal
    from app.db.workspace_models import WsStudentNote

    db = SessionLocal()
    try:
        left_note = WsStudentNote(
            data_domain="homeroom",
            person_id=h_ids["left"],
            date=today - timedelta(days=10),
            category="谈话",
            content="离班前跟进",
            problem="离班前下滑",
            measures="谈心",
            target_metric="total:主三门",
            start_date=today - timedelta(days=10),
            review_date=today,
            status="open",
            follow_up_done=0,
        )
        db.add(left_note)
        db.commit()
    finally:
        db.close()

    fu = client.get(
        "/api/v1/homeroom/diagnosis/research/follow-ups",
        params={"academic_year_id": ay_id, "class_id": h_cls_id, "filter": "all"},
    ).json()
    left_rec = next(r for r in fu["records"] if r["person_id"] == h_ids["left"])
    assert left_rec["in_current_roster"] is False
    assert left_rec["contrast"]["reason"] == "transferred_out"
    assert left_rec["contrast"]["recommended_action"]["action"] == "check_roster"


def test_fixed_anchor_review_both_domains_preserves_improved_and_actions(b3_env):
    """验收 3：班主任与教学两侧固定起点复查：固定两场表头、保留已改善者、标出不可比原因与补录/等待/查登记动作。"""
    client = b3_env["client"]
    ay_id = b3_env["ay_id"]
    h_cls_id = b3_env["h_cls_id"]
    t_cls_id = b3_env["t_cls_id"]
    h_ids = b3_env["h_ids"]
    t_ids = b3_env["t_ids"]

    # 班主任侧：固定起点 = 期中，终点 = 期末
    hc = client.get(
        "/api/v1/homeroom/diagnosis/research/focus/cohorts",
        params={"academic_year_id": ay_id, "class_id": h_cls_id},
    )
    assert hc.status_code == 200
    hc_body = hc.json()
    assert hc_body["default_membership_basis"] == "exam_anchor"

    ho = client.get(
        "/api/v1/homeroom/diagnosis/research/focus/outcome",
        params={
            "academic_year_id": ay_id,
            "class_id": h_cls_id,
            "cohort": "focus:短期下滑型@期中",
            "from_exam": "期中",
            "to_exam": "期末",
            "metric": "total:主三门",
        },
    )
    assert ho.status_code == 200, ho.text
    ho_body = ho.json()
    assert ho_body["membership_basis"] == "exam_anchor"
    assert "期中" in ho_body["fixed_headers"]["from_label"]
    assert "期末" in ho_body["fixed_headers"]["to_label"]
    # s_recover 在期中入选、期末已恢复 -> 必须保留在 students 中且 improved_preserved=True
    rec_stu = next(s for s in ho_body["students"] if s["person_id"] == h_ids["recover"])
    assert rec_stu["direction"] == "进步"
    assert rec_stu["improved_preserved"] is True
    assert ho_body["summary"]["improved_n"] >= 1
    # s_absent 在期末缺考 -> 在 excluded_students 中标出不可比原因与补录动作
    abs_stu = next(s for s in ho_body["excluded_students"] if s["person_id"] == h_ids["absent"])
    assert abs_stu["recommended_action"] is not None
    assert abs_stu["recommended_action"]["action"] == "backfill"

    # 教学侧：固定起点 = 期中，终点 = 期末（明显下滑）
    tc = client.get(
        "/api/v1/teaching/diagnosis/research/focus/cohorts",
        params={"academic_year_id": ay_id, "teaching_class_id": t_cls_id, "subject": "物理"},
    )
    assert tc.status_code == 200, tc.text
    assert tc.json()["mode"] == "teaching"
    assert tc.json()["default_membership_basis"] == "exam_anchor"
    assert all(m["value"].startswith("subject") for m in tc.json()["metric_options"])

    to = client.get(
        "/api/v1/teaching/diagnosis/research/focus/outcome",
        params={
            "academic_year_id": ay_id,
            "teaching_class_id": t_cls_id,
            "subject": "物理",
            "cohort": "focus:明显下滑@期中",
            "from_exam": "期中",
            "to_exam": "期末",
            "metric": "subject:物理",
        },
    )
    assert to.status_code == 200, to.text
    to_body = to.json()
    assert to_body["mode"] == "teaching"
    assert "期中" in to_body["fixed_headers"]["from_label"]
    assert "期末" in to_body["fixed_headers"]["to_label"]
    # t_drop 在期中下滑、期末恢复 -> 保留在固定起点名单中
    drop_stu = next(s for s in to_body["students"] if s["person_id"] == t_ids["drop"])
    assert drop_stu["improved_preserved"] is True
    # t_absent 期末缺考 -> 标出不可比原因与动作
    tabs_stu = next(s for s in to_body["excluded_students"] if s["person_id"] == t_ids["absent"])
    assert tabs_stu["recommended_action"] is not None


def test_migration_0022_to_0023_idempotent_downgrade_and_recovery(tmp_path):
    """验收（持久化）：旧库 0022 备份 -> 升级 0023 -> 旧数据完整 -> 幂等重跑 -> 降级 0022 -> 备份恢复。"""
    backend_root = Path(__file__).resolve().parents[2]
    data_dir = tmp_path / "mig_data"
    backup_dir = tmp_path / "mig_backup"
    data_dir.mkdir()
    backup_dir.mkdir()
    env = {
        **os.environ,
        "EXAM_TRACKER_DIR": str(data_dir),
        "EXAM_TRACKER_BACKUP_DIR": str(backup_dir),
    }

    script = f"""
import shutil
from datetime import date
from pathlib import Path
from alembic import command
from sqlalchemy import inspect, text
from app.db.models import engine
from app.db.schema import ALEMBIC_HEAD, _alembic_config

cfg = _alembic_config()
command.upgrade(cfg, '0022')
with engine.begin() as c:
    c.execute(text("INSERT INTO academic_year(id, name, start_date, end_date) VALUES (1, '2026学年', '2026-09-01', '2027-07-01')"))
    c.execute(text("INSERT INTO ws_student_identity(id, data_domain, display_name) VALUES (1, 'homeroom', '旧库学生')"))
    c.execute(text("INSERT INTO ws_student_note(id, data_domain, person_id, date, category, content, follow_up_done, status, target_metric) VALUES (1, 'homeroom', 1, '2026-10-01', '谈话', '旧干预', 0, 'open', 'total:主三门')"))
    c.execute(text("INSERT INTO ws_intervention_target(id, note_id, metric, status) VALUES (1, 1, 'total:主三门', 'open')"))

db_file = Path(engine.url.database)
backup_file = Path({str(backup_dir / "pre_0023.db")!r})
shutil.copy2(db_file, backup_file)

# 1. Upgrade 0022 -> head (0023)
command.upgrade(cfg, 'head')
# 2. Idempotent re-run
command.upgrade(cfg, 'head')

with engine.connect() as c:
    assert c.execute(text('SELECT version_num FROM alembic_version')).scalar() == ALEMBIC_HEAD == '0023'
    assert c.execute(text('PRAGMA foreign_key_check')).fetchall() == []
    insp = inspect(c)
    assert 'ws_attention_queue_action' in insp.get_table_names()
    cols = {{col['name'] for col in insp.get_columns('ws_intervention_target')}}
    assert {{'result_note', 'classroom_evidence', 'evidence_date', 'outcome_status'}}.issubset(cols)
    assert c.execute(text('SELECT metric, status, classroom_evidence FROM ws_intervention_target WHERE id=1')).one() == ('total:主三门', 'open', None)

# 3. Downgrade 0023 -> 0022
command.downgrade(cfg, '0022')
with engine.connect() as c:
    assert c.execute(text('SELECT version_num FROM alembic_version')).scalar() == '0022'
    assert c.execute(text('SELECT metric, status FROM ws_intervention_target WHERE id=1')).one() == ('total:主三门', 'open')

# 4. Restore from backup and re-upgrade
engine.dispose()
shutil.copy2(backup_file, db_file)
command.upgrade(cfg, 'head')
with engine.connect() as c:
    assert c.execute(text('SELECT version_num FROM alembic_version')).scalar() == '0023'
    assert c.execute(text('SELECT content FROM ws_student_note WHERE id=1')).scalar() == '旧干预'
"""
    res = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(backend_root),
        env=env,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stdout + res.stderr


def test_pr34_p1_cross_class_teaching_queue_actions_isolated(b3_env):
    """PR #34 P1 #1: 同学年同学科两个教学班的 manual_add / praise / defer 严禁串班泄露。"""
    from app.db.models import SessionLocal
    from app.db.workspace_models import TeachingClass, TeachingClassMember, WsStudentIdentity

    client = b3_env["client"]
    ay_id = b3_env["ay_id"]
    t_cls_1 = b3_env["t_cls_id"]
    t_ids = b3_env["t_ids"]
    today = b3_env["today"]

    db = SessionLocal()
    try:
        t_cls_2 = TeachingClass(academic_year_id=ay_id, grade=1, subject="物理", label="高一物理2班")
        db.add(t_cls_2)
        db.flush()
        other = WsStudentIdentity(data_domain="teaching", display_name="二班独有学生")
        db.add(other)
        db.flush()
        db.add(TeachingClassMember(teaching_class_id=t_cls_2.id, identity_id=other.id, valid_from=today - timedelta(days=90)))
        t_cls_2_id = t_cls_2.id
        other_id = other.id
        db.commit()
    finally:
        db.close()

    # 在一班给一班独有学生执行 manual_add / praise / defer
    for payload in (
        {"person_id": t_ids["manual"], "action_type": "manual_add", "reason": "一班补选"},
        {"person_id": t_ids["improve"], "action_type": "praise", "reason": "一班表扬"},
        {"person_id": t_ids["drop"], "action_type": "defer", "defer_until": (today + timedelta(days=5)).isoformat(), "reason": "一班暂缓"},
    ):
        res = client.post(
            "/api/v1/teaching/diagnosis/attention-queue/actions",
            params={"academic_year_id": ay_id, "teaching_class_id": t_cls_1, "subject": "物理"},
            json=payload,
        )
        assert res.status_code == 200, res.text

    # 按二班查询：不得出现一班独有学生的姓名、补选理由、表扬或暂缓
    q2 = client.get(
        "/api/v1/teaching/diagnosis/attention-queue",
        params={"academic_year_id": ay_id, "teaching_class_id": t_cls_2_id, "subject": "物理"},
    )
    assert q2.status_code == 200, q2.text
    body2 = q2.json()
    leaked_ids = {t_ids["manual"], t_ids["improve"], t_ids["drop"]}
    assert all(it["person_id"] not in leaked_ids for it in body2["items"])
    assert body2["totals"]["manual_person_count"] == 0
    assert body2["totals"]["deferred_person_count"] == 0
    assert other_id not in leaked_ids


def test_pr34_p1_teaching_queue_anchor_exam_and_same_name_exams(b3_env):
    """PR #34 P1 #2: 教学队列按期中 exam_key 回看时应检出当时的下滑，且支持同名不同场考试区分。"""
    from app.db.models import SessionLocal
    from app.db.workspace_models import ScoreFact, TeachingExamScope

    client = b3_env["client"]
    ay_id = b3_env["ay_id"]
    t_cls_id = b3_env["t_cls_id"]
    t_ids = b3_env["t_ids"]
    d2 = b3_env["d2"]

    tq_latest = client.get(
        "/api/v1/teaching/diagnosis/attention-queue",
        params={"academic_year_id": ay_id, "teaching_class_id": t_cls_id, "subject": "物理"},
    ).json()
    mid_exam = next(e for e in tq_latest["exams"] if e["exam_name"] == "期中")

    # 教学甲：月考一前20% -> 期中前40% -> 期末前25%。回看期中时必须在 new_check 中！
    tq_mid = client.get(
        "/api/v1/teaching/diagnosis/attention-queue",
        params={
            "academic_year_id": ay_id,
            "teaching_class_id": t_cls_id,
            "subject": "物理",
            "exam_key": mid_exam["exam_key"],
        },
    )
    assert tq_mid.status_code == 200, tq_mid.text
    mid_body = tq_mid.json()
    assert mid_body["anchor_exam"]["exam_key"] == mid_exam["exam_key"]
    drop_row = next((it for it in mid_body["items"] if it["person_id"] == t_ids["drop"]), None)
    assert drop_row is not None
    assert "new_check" in drop_row["buckets"]
    assert "期中" in drop_row["change_window"]["summary"]

    # 新增同名不同日考试（两场都叫「周测」，各自绑定独立 WorkspaceExamEvent），按 unique exam_key 仍可精确区分
    from app.db.workspace_models import WorkspaceExamEvent

    db = SessionLocal()
    try:
        ev_a = WorkspaceExamEvent(academic_year_id=ay_id, grade=1, exam_name="周测")
        ev_b = WorkspaceExamEvent(academic_year_id=ay_id, grade=1, exam_name="周测")
        db.add_all([ev_a, ev_b])
        db.flush()
        e_a = TeachingExamScope(academic_year_id=ay_id, grade=1, subject="物理", exam_name="周测", exam_event_id=ev_a.id, exam_date=d2 + timedelta(days=5))
        e_b = TeachingExamScope(academic_year_id=ay_id, grade=1, subject="物理", exam_name="周测", exam_event_id=ev_b.id, exam_date=d2 + timedelta(days=12))
        db.add_all([e_a, e_b])
        db.flush()
        db.add(ScoreFact(data_domain="teaching", academic_year_id=ay_id, exam_name="周测", exam_event_id=ev_a.id, exam_date=e_a.exam_date, class_ref_id=t_cls_id, teaching_exam_id=e_a.id, identity_id=t_ids["drop"], subject="物理", score=60.0, grade_percentile=0.65, source="synthetic"))
        db.add(ScoreFact(data_domain="teaching", academic_year_id=ay_id, exam_name="周测", exam_event_id=ev_b.id, exam_date=e_b.exam_date, class_ref_id=t_cls_id, teaching_exam_id=e_b.id, identity_id=t_ids["drop"], subject="物理", score=92.0, grade_percentile=0.15, source="synthetic"))
        db.commit()
    finally:
        db.close()

    tq_after = client.get(
        "/api/v1/teaching/diagnosis/attention-queue",
        params={"academic_year_id": ay_id, "teaching_class_id": t_cls_id, "subject": "物理"},
    ).json()
    same_names = [e for e in tq_after["exams"] if e["exam_name"] == "周测"]
    assert len(same_names) == 2
    assert same_names[0]["exam_key"] != same_names[1]["exam_key"]
    older_key = min(same_names, key=lambda e: e["exam_date"])["exam_key"]
    tq_older = client.get(
        "/api/v1/teaching/diagnosis/attention-queue",
        params={"academic_year_id": ay_id, "teaching_class_id": t_cls_id, "subject": "物理", "exam_key": older_key},
    )
    assert tq_older.status_code == 200, tq_older.text
    older_drop = next(it for it in tq_older.json()["items"] if it["person_id"] == t_ids["drop"])
    assert "new_check" in older_drop["buckets"]


def test_pr34_p1_verify_ends_manual_add_and_reenters_on_new_evidence(b3_env):
    """PR #34 P1 #3: manual_add -> verify 移出 new_check；系统异常 verify 后仅抑制相同 evidence_key，新异常重新入列。"""
    from app.db.models import SessionLocal
    from app.db.workspace_models import ScoreFact

    client = b3_env["client"]
    ay_id = b3_env["ay_id"]
    h_cls_id = b3_env["h_cls_id"]
    t_cls_id = b3_env["t_cls_id"]
    h_ids = b3_env["h_ids"]
    t_ids = b3_env["t_ids"]

    # 1) manual_add -> verify 应移出 new_check
    assert client.post(
        "/api/v1/homeroom/diagnosis/attention-queue/actions",
        params={"academic_year_id": ay_id, "class_id": h_cls_id},
        json={"person_id": h_ids["manual"], "action_type": "manual_add", "reason": "临时补选"},
    ).status_code == 200
    assert client.post(
        "/api/v1/homeroom/diagnosis/attention-queue/actions",
        params={"academic_year_id": ay_id, "class_id": h_cls_id},
        json={"person_id": h_ids["manual"], "action_type": "verify", "reason": "已核实无需继续关注"},
    ).status_code == 200
    hq = client.get("/api/v1/homeroom/diagnosis/attention-queue", params={"academic_year_id": ay_id, "class_id": h_cls_id}).json()
    m_row = next((it for it in hq["items"] if it["person_id"] == h_ids["manual"]), None)
    assert m_row is None or "new_check" not in m_row["buckets"]

    # 2) 班主任系统异常 verify -> 相同证据隐藏 -> 成绩更正恶化 -> 重新入列
    multi_before = next(it for it in hq["items"] if it["person_id"] == h_ids["multi"])
    assert multi_before["evidence_key"]
    assert client.post(
        "/api/v1/homeroom/diagnosis/attention-queue/actions",
        params={"academic_year_id": ay_id, "class_id": h_cls_id},
        json={"person_id": h_ids["multi"], "action_type": "verify", "reason": "已核实", "evidence_key": multi_before["evidence_key"]},
    ).status_code == 200
    hq_verified = client.get("/api/v1/homeroom/diagnosis/attention-queue", params={"academic_year_id": ay_id, "class_id": h_cls_id}).json()
    multi_ver = next((it for it in hq_verified["items"] if it["person_id"] == h_ids["multi"]), None)
    assert multi_ver is None or "new_check" not in multi_ver["buckets"]

    db = SessionLocal()
    try:
        sf = db.query(ScoreFact).filter(
            ScoreFact.data_domain == "homeroom",
            ScoreFact.identity_id == h_ids["multi"],
            ScoreFact.exam_name == "期末",
            ScoreFact.total_type == "主三门",
        ).one()
        sf.xueji_rank = 420
        sf.grade_rank = 420
        sf.grade_percentile = 0.84
        db.commit()
    finally:
        db.close()

    hq_changed = client.get("/api/v1/homeroom/diagnosis/attention-queue", params={"academic_year_id": ay_id, "class_id": h_cls_id}).json()
    multi_new = next(it for it in hq_changed["items"] if it["person_id"] == h_ids["multi"])
    assert multi_new["evidence_key"] != multi_before["evidence_key"]
    assert "new_check" in multi_new["buckets"]

    # 3) 教学侧同理：verify 期中下滑 -> 更正恶化后重新入列
    tq_mid_before = client.get(
        "/api/v1/teaching/diagnosis/attention-queue",
        params={"academic_year_id": ay_id, "teaching_class_id": t_cls_id, "subject": "物理"},
    ).json()
    mid_key = next(e["exam_key"] for e in tq_mid_before["exams"] if e["exam_name"] == "期中")
    tq_m1 = client.get(
        "/api/v1/teaching/diagnosis/attention-queue",
        params={"academic_year_id": ay_id, "teaching_class_id": t_cls_id, "subject": "物理", "exam_key": mid_key},
    ).json()
    t_drop1 = next(it for it in tq_m1["items"] if it["person_id"] == t_ids["drop"])
    assert t_drop1["evidence_key"]
    assert client.post(
        "/api/v1/teaching/diagnosis/attention-queue/actions",
        params={"academic_year_id": ay_id, "teaching_class_id": t_cls_id, "subject": "物理"},
        json={"person_id": t_ids["drop"], "action_type": "verify", "reason": "核实期中", "evidence_key": t_drop1["evidence_key"]},
    ).status_code == 200
    tq_m2 = client.get(
        "/api/v1/teaching/diagnosis/attention-queue",
        params={"academic_year_id": ay_id, "teaching_class_id": t_cls_id, "subject": "物理", "exam_key": mid_key},
    ).json()
    t_drop2 = next((it for it in tq_m2["items"] if it["person_id"] == t_ids["drop"]), None)
    assert t_drop2 is None or "new_check" not in t_drop2["buckets"]

    db = SessionLocal()
    try:
        sf_t = db.query(ScoreFact).filter(
            ScoreFact.data_domain == "teaching",
            ScoreFact.identity_id == t_ids["drop"],
            ScoreFact.exam_name == "期中",
            ScoreFact.subject == "物理",
        ).one()
        sf_t.grade_percentile = 0.75
        sf_t.score = 45.0
        db.commit()
    finally:
        db.close()

    tq_m3 = client.get(
        "/api/v1/teaching/diagnosis/attention-queue",
        params={"academic_year_id": ay_id, "teaching_class_id": t_cls_id, "subject": "物理", "exam_key": mid_key},
    ).json()
    t_drop3 = next(it for it in tq_m3["items"] if it["person_id"] == t_ids["drop"])
    assert t_drop3["evidence_key"] != t_drop1["evidence_key"]
    assert "new_check" in t_drop3["buckets"]


def test_pr34_p1_cross_day_dual_target_preserves_historical_evidence_date(b3_env):
    """PR #34 P1 #5: 仅修改一个目标的结果/证据时，另一目标的历史 evidence_date 不得被覆盖。"""
    client = b3_env["client"]
    ay_id = b3_env["ay_id"]
    h_cls_id = b3_env["h_cls_id"]
    h_ids = b3_env["h_ids"]
    today = b3_env["today"]
    hist_date = (today - timedelta(days=30)).isoformat()

    created = client.post(
        f"/api/v1/homeroom/students/{h_ids['noexam']}/notes",
        params={"academic_year_id": ay_id, "class_id": h_cls_id},
        json={
            "date": hist_date,
            "category": "谈话",
            "content": "跨日双目标回归",
            "problem": "双目标问题",
            "start_date": hist_date,
            "review_date": today.isoformat(),
            "targets": [
                {"metric": "total:主三门", "status": "done", "classroom_evidence": "历史课堂证据", "evidence_date": hist_date},
                {"metric": "subject:数学", "status": "open"},
            ],
        },
    )
    assert created.status_code == 200, created.text
    note_id = created.json()["id"]

    # 仅更新数学目标（省略主三门的 evidence_date）
    patched = client.patch(
        f"/api/v1/homeroom/notes/{note_id}",
        params={"academic_year_id": ay_id, "class_id": h_cls_id},
        json={
            "targets": [
                {"metric": "total:主三门", "status": "done"},
                {"metric": "subject:数学", "status": "open", "result_note": "今日补写数学结果", "evidence_date": today.isoformat()},
            ]
        },
    )
    assert patched.status_code == 200, patched.text
    t_map = {t["metric"]: t for t in patched.json()["targets"]}
    assert t_map["total:主三门"]["evidence_date"] == hist_date
    assert t_map["total:主三门"]["classroom_evidence"] == "历史课堂证据"
    assert t_map["subject:数学"]["evidence_date"] == today.isoformat()
    assert t_map["subject:数学"]["result_note"] == "今日补写数学结果"
