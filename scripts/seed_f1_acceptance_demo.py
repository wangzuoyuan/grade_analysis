"""F1 (#27) 跨模块验收合成数据种子脚本（100% 虚构数据，零 AI 密钥）。

用途：为本地浏览器端到端验收（scripts/verify_f1_acceptance.cjs）构建独立双工作台演示库，
覆盖两条完整教师路径：
- 路径 1（班主任 + 教学）：选考试 → 核对变化（多场矩阵/雷达/可选目标线）→ 关注队列/跟进
  → 固定起点复查 → 预警反馈 → 学生档案（教师报告 / 家长预览 / 投屏隐私 / 打印）
- 路径 2（教学物理，零 AI 模型配置）：动态小题分 → 手工/外部/系统内解析入口 → 确认 → 讲评表
  & 学生 × 题目矩阵 → 个人失分题清单 → 冻结订正批次 → 跨考次考点回看（含未考查 vs 零分）
  → 考后按需作业–知识点关联

安全约束：
- 必须显式设置 EXAM_TRACKER_DIR 与 EXAM_TRACKER_BACKUP_DIR，且位于本工作树 .test-data/ 下；
- 拒绝覆盖已存在的 db.sqlite；不读取或复制任何生产数据或真实学生信息。
"""

from __future__ import annotations

import json
import os
import sys
from datetime import date, datetime, timedelta
from pathlib import Path


def seed_f1_demo(db) -> dict:
    from app.db import workspace_models as wm
    from app.db.models import HomeworkSetting, Teacher

    db.merge(
        Teacher(
            id=1,
            name="演示教师（F1合成验收）",
            school="合成实验高中",
            target_class_high2=6,
        )
    )
    db.merge(HomeworkSetting(key="active_grade", value="2"))

    # 双学年：历史学年 + 当前学年
    ay_prev = wm.AcademicYear(
        name="2024-2025", start_date=date(2024, 9, 1), end_date=date(2025, 7, 15)
    )
    ay = wm.AcademicYear(
        name="2025-2026", start_date=date(2025, 9, 1), end_date=date(2026, 7, 15)
    )
    db.add_all([ay_prev, ay])
    db.flush()

    term1 = wm.Term(
        academic_year_id=ay.id,
        name="第一学期",
        start_date=date(2025, 9, 1),
        end_date=date(2026, 1, 31),
    )
    hw_sem = wm.WsHomeworkSemester(
        academic_year_id=ay.id,
        name="第一学期",
        start_date=date(2025, 9, 1),
        end_date=date(2026, 1, 31),
        is_current=1,
        mode="manual",
    )
    db.add_all([term1, hw_sem])

    # 行政班 H6（绑定）↔ 教学班 T6（物理）；未关联教学班 T8（同名碰撞）
    h6 = wm.AdministrativeClass(
        academic_year_id=ay.id, grade=2, class_num=6, label="高二6班（合成）"
    )
    t6 = wm.TeachingClass(
        academic_year_id=ay.id,
        subject="物理",
        grade=2,
        label="高二物理6班（合成）",
        status="active",
    )
    t8 = wm.TeachingClass(
        academic_year_id=ay.id,
        subject="物理",
        grade=2,
        label="高二物理8班（未关联）",
        status="active",
    )
    db.add_all([h6, t6, t8])
    db.flush()

    specs = [
        ("演示甲", "2025H6-01", "2025T6-01", [92, 86, 62], [110, 175, 340], [0.18, 0.28, 0.56]),
        ("演示乙", "2025H6-02", "2025T6-02", [78, 0, 82], [220, 490, 205], [0.36, 0.82, 0.34]),
        ("演示丙", "2025H6-03", "2025T6-03", [70, 74, None], [310, 285, None], [0.51, 0.47, None]),
        ("演示丁", "2025H6-04", "2025T6-04", [88, 90, 91], [140, 125, 118], [0.22, 0.20, 0.19]),
        ("演示戊", "2025H6-05", "2025T6-05", [64, 60, 68], [390, 410, 355], [0.64, 0.68, 0.58]),
        ("演示己", "2025H6-06", "2025T6-06", [80, 84, 86], [200, 180, 165], [0.33, 0.30, 0.27]),
    ]

    h_ids: dict[str, int] = {}
    t_ids: dict[str, int] = {}
    for seat, (name, h_alias, t_alias, _, _, _) in enumerate(specs, 1):
        ih = wm.WsStudentIdentity(data_domain="homeroom", display_name=name)
        it = wm.WsStudentIdentity(data_domain="teaching", display_name=name)
        db.add_all([ih, it])
        db.flush()
        h_ids[name] = ih.id
        t_ids[name] = it.id
        db.add(
            wm.WsStudentAlias(
                identity_id=ih.id,
                data_domain="homeroom",
                academic_year_id=ay.id,
                alias_value=h_alias,
                alias_scope=str(ay.id),
                source="f1-demo",
            )
        )
        db.add(
            wm.WsStudentAlias(
                identity_id=it.id,
                data_domain="teaching",
                academic_year_id=ay.id,
                alias_value=t_alias,
                alias_scope=str(ay.id),
                source="f1-demo",
            )
        )
        db.add(
            wm.Enrollment(
                admin_class_id=h6.id,
                identity_id=ih.id,
                valid_from=date(2025, 9, 1),
                seat_no=seat,
                status="active",
            )
        )
        db.add(
            wm.TeachingClassMember(
                teaching_class_id=t6.id,
                identity_id=it.id,
                valid_from=date(2025, 9, 1),
                source="f1-demo",
            )
        )

    # T8 未关联同名碰撞学生
    collide_t8 = wm.WsStudentIdentity(data_domain="teaching", display_name="演示甲")
    db.add(collide_t8)
    db.flush()
    db.add(
        wm.WsStudentAlias(
            identity_id=collide_t8.id,
            data_domain="teaching",
            academic_year_id=ay.id,
            alias_value="2025T8-01",
            alias_scope=str(ay.id),
            source="f1-demo",
        )
    )
    db.add(
        wm.TeachingClassMember(
            teaching_class_id=t8.id,
            identity_id=collide_t8.id,
            valid_from=date(2025, 9, 1),
            source="f1-demo",
        )
    )

    # 显式关联 H6 ↔ T6
    link = wm.HomeroomTeachingLink(
        admin_class_id=h6.id,
        teaching_class_id=t6.id,
        academic_year_id=ay.id,
        subject="物理",
        share_categories=json.dumps(
            ["current_subject_scores", "current_subject_homework", "roster_identity"]
        ),
        valid_from=date(2025, 9, 1),
        share_history_from=date(2025, 9, 1),
        status="active",
        version=1,
    )
    db.add(link)
    db.flush()
    for name in h_ids:
        db.add(
            wm.LinkedStudent(
                link_id=link.id,
                homeroom_identity_id=h_ids[name],
                teaching_identity_id=t_ids[name],
                confirm_basis="f1-demo",
            )
        )

    # 同名异日两场月考 + 一场期中
    ev1 = wm.WorkspaceExamEvent(academic_year_id=ay.id, grade=2, exam_name="月考", data_revision=1)
    ev2 = wm.WorkspaceExamEvent(academic_year_id=ay.id, grade=2, exam_name="月考", data_revision=1)
    ev3 = wm.WorkspaceExamEvent(academic_year_id=ay.id, grade=2, exam_name="期中", data_revision=1)
    db.add_all([ev1, ev2, ev3])
    db.flush()
    exams = [
        ("月考", date(2025, 9, 20), ev1.id),
        ("月考", date(2025, 10, 20), ev2.id),
        ("期中", date(2025, 11, 20), ev3.id),
    ]

    for name, _, _, phy_scores, ranks, pcts in specs:
        for i, (ename, edate, ev_id) in enumerate(exams):
            ps = phy_scores[i]
            rk = ranks[i]
            pt = pcts[i]
            common_h = dict(
                data_domain="homeroom",
                academic_year_id=ay.id,
                class_ref_id=h6.id,
                identity_id=h_ids[name],
                exam_name=ename,
                exam_date=edate,
                exam_event_id=ev_id,
                source="f1-demo",
            )
            db.add(
                wm.ScoreFact(
                    **common_h,
                    total_type="主三门",
                    score=(250.0 - (rk or 0) * 0.15) if rk is not None else None,
                    xueji_rank=rk,
                    grade_percentile=(pt if rk is not None else 0.01),
                )
            )
            db.add(
                wm.ScoreFact(
                    **common_h,
                    subject="物理",
                    score=float(ps) if ps is not None else None,
                    grade_score=float(ps) if ps is not None else 99.0,
                    grade_percentile=(pt if ps is not None else 0.01),
                )
            )
            db.add(
                wm.ScoreFact(
                    **common_h,
                    subject="语文",
                    score=84.0,
                    grade_percentile=0.40,
                )
            )
            db.add(
                wm.ScoreFact(
                    **common_h,
                    subject="数学",
                    score=88.0 if name != "演示甲" or i < 2 else 66.0,
                    grade_percentile=0.35 if name != "演示甲" or i < 2 else 0.72,
                )
            )
            db.add(
                wm.ScoreFact(
                    data_domain="teaching",
                    academic_year_id=ay.id,
                    class_ref_id=t6.id,
                    identity_id=t_ids[name],
                    exam_name=ename,
                    exam_date=edate,
                    exam_event_id=ev_id,
                    subject="物理",
                    score=float(ps) if ps is not None else None,
                    grade_score=float(ps) if ps is not None else 99.0,
                    grade_percentile=(pt if ps is not None else 0.01),
                    source="f1-demo",
                )
            )

    # T8 碰撞生独立成绩
    for ename, edate, ev_id in exams:
        db.add(
            wm.ScoreFact(
                data_domain="teaching",
                academic_year_id=ay.id,
                class_ref_id=t8.id,
                identity_id=collide_t8.id,
                exam_name=ename,
                exam_date=edate,
                exam_event_id=ev_id,
                subject="物理",
                score=58.0,
                grade_score=58.0,
                source="f1-demo",
            )
        )

    # 可选目标线（班主任：年级前40%；教学：等级分65）
    db.add(
        wm.WsGoalLine(
            lineage_key="f1-demo-goal-h",
            version_no=1,
            data_domain="homeroom",
            academic_year_id=ay.id,
            subject=None,
            metric="percent_rank",
            line_value=40.0,
            band_width=3.0,
            direction="lower_better",
            source="teacher",
            source_note="合成目标线：主三门前40%",
            enabled=1,
        )
    )
    db.add(
        wm.WsGoalLine(
            lineage_key="f1-demo-goal-t",
            version_no=1,
            data_domain="teaching",
            academic_year_id=ay.id,
            subject="物理",
            metric="grade_score",
            line_value=75.0,
            band_width=3.0,
            direction="higher_better",
            source="teacher",
            source_note="合成目标线：物理等级分75",
            enabled=1,
        )
    )

    # 班主任跟进笔记（含私密内容 + 固定起点复查）
    note_open = wm.WsStudentNote(
        data_domain="homeroom",
        person_id=h_ids["演示甲"],
        date=date(2025, 10, 22),
        category="谈话",
        content="虚拟私密谈话：用于验收投屏脱敏与教学域隔离",
        problem="期中前物理与数学下滑",
        measures="每周错题复述与受力分析面批",
        subject_scope="物理",
        target_metric="total:主三门",
        baseline_value={
            "metric": "total:主三门",
            "unit": "rank",
            "value": 175,
            "exam_name": "月考",
            "exam_date": "2025-10-20",
            "source": "auto",
        },
        start_date=date(2025, 10, 22),
        review_date=date(2025, 11, 25),
        status="open",
        follow_up_done=0,
        source="f1-demo",
    )
    db.add(note_open)
    db.flush()
    db.add(
        wm.WsInterventionTarget(
            note_id=note_open.id,
            metric="total:主三门",
            baseline_value=note_open.baseline_value,
            status="open",
        )
    )

    # 旧版 homework_type 批次 + C1 content 批次
    expected_t6 = json.dumps(list(t_ids.values()))
    legacy_hw = wm.HomeworkAssignment(
        data_domain="teaching",
        academic_year_id=ay.id,
        class_ref_id=t6.id,
        subject="物理",
        homework_type="旧版校本作业（兼容样本）",
        content=None,
        source="teacher",
        assigned_date=date(2025, 9, 15),
        due_date=date(2025, 9, 17),
        batch_token="f1-demo-legacy-hw",
        expected_members_json=expected_t6,
        revision=1,
        status="active",
    )
    c1_hw = wm.HomeworkAssignment(
        data_domain="teaching",
        academic_year_id=ay.id,
        class_ref_id=t6.id,
        subject="物理",
        homework_type=None,
        content="牛顿运动定律练习册第18-20页",
        source="teacher",
        assigned_date=date(2025, 11, 10),
        due_date=date(2025, 11, 12),
        batch_token="f1-demo-c1-hw",
        expected_members_json=expected_t6,
        revision=1,
        status="active",
    )
    db.add_all([legacy_hw, c1_hw])
    db.flush()
    db.add(
        wm.HomeworkSubmission(
            assignment_id=c1_hw.id,
            person_id=t_ids["演示甲"],
            submission_status="missing",
            revision=1,
        )
    )

    # 标准知识点目录（含未考查的「电磁感应」）
    kp_newton = wm.WsKnowledgePoint(
        subject="物理",
        kp_code="KP-PHY-0001",
        canonical_name="牛顿运动定律",
        domain="力学",
        status="active",
        revision_no=1,
    )
    kp_kinetic = wm.WsKnowledgePoint(
        subject="物理",
        kp_code="KP-PHY-0002",
        canonical_name="动能定理",
        domain="力学",
        status="active",
        revision_no=1,
    )
    kp_em = wm.WsKnowledgePoint(
        subject="物理",
        kp_code="KP-PHY-0003",
        canonical_name="电磁感应（待考查）",
        domain="电磁学",
        status="active",
        revision_no=1,
    )
    db.add_all([kp_newton, kp_kinetic, kp_em])
    db.flush()

    # 两场已导入确认的物理试卷（月考1 2025-09-20、期中 2025-11-20），无任何 AI 模型配置
    def _build_confirmed_paper(ev_id: int, ename: str, edate: date, variant: str, score_table: dict):
        pv = wm.WsPaperVersion(
            academic_year_id=ay.id,
            exam_event_id=ev_id,
            subject="物理",
            exam_name=ename,
            exam_date=edate,
            paper_variant=variant,
            version_no=1,
            paper_max=10.0,
            paper_max_source="paper",
            paper_max_evidence="p1:header 卷首满分10分",
            status="confirmed",
            revision_counter=2,
            stats_stale=0,
            confirmed_at=datetime.utcnow(),
        )
        db.add(pv)
        db.flush()
        imp = wm.WsPaperClassImport(
            paper_version_id=pv.id,
            academic_year_id=ay.id,
            exam_event_id=ev_id,
            teaching_class_id=t6.id,
            filename=f"{variant}.xlsx",
            file_format="xlsx",
            content_digest=f"f1-demo-{variant}-{ev_id}",
            status="confirmed",
        )
        db.add(imp)
        db.flush()
        si1 = wm.WsPaperScoringItem(
            paper_version_id=pv.id,
            item_id="I001",
            col_key="col_2",
            source_label="第1题",
            source_col_index=2,
            question_no="1",
            paper_path="第1题",
            question_type="单选",
            max_points=4.0,
            max_points_source="paper",
            max_points_evidence="p1:L1 每题4分",
            reference_answer="B",
            primary_kp="牛顿运动定律",
            scoring_mode="regular",
            review_status="confirmed",
        )
        si2 = wm.WsPaperScoringItem(
            paper_version_id=pv.id,
            item_id="I002",
            col_key="col_3",
            source_label="第2题",
            source_col_index=3,
            question_no="2",
            paper_path="第2题",
            question_type="计算",
            max_points=6.0,
            max_points_source="rubric",
            max_points_evidence="p2:L5 满分6分",
            reference_answer="W=ΔEk",
            primary_kp="动能定理",
            scoring_mode="regular",
            review_status="confirmed",
        )
        db.add_all([si1, si2])
        db.flush()
        db.add_all(
            [
                wm.WsPaperItemKpLink(
                    paper_version_id=pv.id,
                    scoring_item_id=si1.id,
                    kp_id=kp_newton.id,
                    role="primary",
                    source="teacher",
                    confirm_state="confirmed",
                ),
                wm.WsPaperItemKpLink(
                    paper_version_id=pv.id,
                    scoring_item_id=si2.id,
                    kp_id=kp_kinetic.id,
                    role="primary",
                    source="teacher",
                    confirm_state="confirmed",
                ),
            ]
        )
        for sname, (v1, v2) in score_table.items():
            tid = t_ids[sname]
            resp = wm.WsPaperStudentResponse(
                class_import_id=imp.id,
                paper_version_id=pv.id,
                teaching_class_id=t6.id,
                identity_id=tid,
                student_name=sname,
                student_id_text=dict((r[0], r[2]) for r in specs)[sname],
                match_status="matched",
                row_status="committed",
                row_index=list(score_table.keys()).index(sname) + 1,
            )
            db.add(resp)
            db.flush()
            for si, val in ((si1, v1), (si2, v2)):
                st = "absent" if val is None else ("zero" if val == 0 else "scored")
                db.add(
                    wm.WsPaperItemScore(
                        response_id=resp.id,
                        paper_version_id=pv.id,
                        scoring_item_id=si.id,
                        identity_id=tid,
                        score=(float(val) if val is not None else None),
                        score_status=st,
                    )
                )
        return pv, si1, si2

    pv1, pv1_si1, pv1_si2 = _build_confirmed_paper(
        ev1.id,
        "月考",
        date(2025, 9, 20),
        "A卷",
        {
            "演示甲": (4, 6),
            "演示乙": (0, 2),
            "演示丙": (None, 4),
            "演示丁": (4, 5),
            "演示戊": (0, 0),
            "演示己": (4, 3),
        },
    )
    pv3, pv3_si1, pv3_si2 = _build_confirmed_paper(
        ev3.id,
        "期中",
        date(2025, 11, 20),
        "主卷",
        {
            "演示甲": (2, 1),
            "演示乙": (4, 4),
            "演示丙": (None, None),
            "演示丁": (4, 6),
            "演示戊": (0, 2),
            "演示己": (4, 5),
        },
    )

    # 冻结订正批次（基于期中试卷，演示甲与演示戊应交）
    corr_hw = wm.HomeworkAssignment(
        data_domain="teaching",
        academic_year_id=ay.id,
        class_ref_id=t6.id,
        subject="物理",
        homework_type=None,
        content="期中物理错题个人订正（冻结题单）",
        source="correction",
        correction_mode="personal_loss",
        source_paper_version_id=pv3.id,
        source_exam_event_id=ev3.id,
        source_exam_name="期中",
        source_exam_date=date(2025, 11, 20),
        source_paper_version_no=1,
        source_paper_revision=2,
        source_paper_variant="主卷",
        assigned_date=date(2025, 11, 22),
        due_date=date(2025, 11, 24),
        batch_token="f1-demo-correction-hw",
        expected_members_json=json.dumps([t_ids["演示甲"], t_ids["演示戊"]]),
        revision=1,
        status="active",
    )
    db.add(corr_hw)
    db.flush()
    for sname, sc1, sc2 in [("演示甲", 2.0, 1.0), ("演示戊", 0.0, 2.0)]:
        tid = t_ids[sname]
        for si, sc, maxp, kp_name, status in [
            (pv3_si1, sc1, 4.0, "牛顿运动定律", "corrected" if sname == "演示甲" else "pending"),
            (pv3_si2, sc2, 6.0, "动能定理", "pending"),
        ]:
            db.add(
                wm.WsHomeworkCorrectionItem(
                    assignment_id=corr_hw.id,
                    person_id=tid,
                    unit_id=f"item:{si.item_id}",
                    unit_kind="item",
                    item_id=si.item_id,
                    label=si.source_label,
                    question_no=si.question_no,
                    paper_path=si.paper_path,
                    score_snapshot=sc,
                    max_points_snapshot=maxp,
                    loss_snapshot=maxp - sc,
                    primary_kp_snapshot=kp_name,
                    source_paper_revision=2,
                    correction_status=status,
                    is_active=1,
                )
            )
    db.add(
        wm.WsHomeworkCorrectionRevision(
            assignment_id=corr_hw.id,
            snapshot_version=1,
            action="created",
            source_paper_version_id=pv3.id,
            source_paper_revision=2,
            expected_members_json=json.dumps([t_ids["演示甲"], t_ids["演示戊"]]),
            diff_summary_json={"student_count": 2, "item_count": 4},
            snapshot_payload_json={
                "scope_mode": "class",
                "scope_identity_ids": [],
                "students": [],
            },
            actor_teacher_id=1,
        )
    )

    # 考后按需作业–知识点关联（旧作业 → 牛顿运动定律）
    db.add(
        wm.WsHomeworkKpLink(
            assignment_id=legacy_hw.id,
            kp_id=kp_newton.id,
            subject="物理",
            confirm_state="confirmed",
            source="teacher",
            reason="考前受力分析覆盖牛顿运动定律",
            confirmed_by=1,
            confirmed_at=datetime.utcnow(),
        )
    )

    db.commit()
    return {
        "academic_year_id": ay.id,
        "homeroom_class_id": h6.id,
        "teaching_class_id": t6.id,
        "person_ids_homeroom": h_ids,
        "person_ids_teaching": t_ids,
        "paper_version_ids": [pv1.id, pv3.id],
        "correction_assignment_id": corr_hw.id,
        "kp_ids": {
            "newton": kp_newton.id,
            "kinetic": kp_kinetic.id,
            "em": kp_em.id,
        },
        "ai_connections": 0,
    }


def main():
    root = Path(__file__).resolve().parents[1]
    data = os.environ.get("EXAM_TRACKER_DIR")
    backup = os.environ.get("EXAM_TRACKER_BACKUP_DIR")
    if not data or not backup:
        raise SystemExit("必须显式设置 EXAM_TRACKER_DIR 和 EXAM_TRACKER_BACKUP_DIR")
    for p in (Path(data).resolve(), Path(backup).resolve()):
        if not p.is_relative_to(root / ".test-data"):
            raise SystemExit("F1 合成演示只允许使用本工作树 .test-data 下的目录")
        p.mkdir(parents=True, exist_ok=True)
    if (Path(data) / "db.sqlite").exists():
        raise SystemExit("拒绝覆盖已存在的 db.sqlite，请使用全新的隔离目录")

    sys.path.insert(0, str(root / "backend"))
    from app.db.schema import ensure_app_schema

    ensure_app_schema()
    from app.db.models import SessionLocal

    with SessionLocal() as db:
        meta = seed_f1_demo(db)
    print(json.dumps(meta, ensure_ascii=False))


if __name__ == "__main__":
    main()
