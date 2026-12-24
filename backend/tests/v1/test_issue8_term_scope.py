"""PR #33 P2 回归测试：同一学年上下学期各 2 场考试，按 term_id 过滤班主任报告与任课学生画像。"""

from datetime import date
from fastapi.testclient import TestClient

from app.db.models import HomeworkSetting, SessionLocal, Teacher
from app.db import workspace_models as wm
from app.main import app


def test_student_report_and_teaching_profile_filter_by_term_id():
    with SessionLocal() as db:
        db.merge(
            Teacher(
                id=1,
                name="学期测试教师",
                school="合成中学",
                target_class_high2=3,
            )
        )
        db.merge(HomeworkSetting(key="active_grade", value="2"))

        ay = wm.AcademicYear(
            name="2026-2027-term-test",
            start_date=date(2026, 8, 20),
            end_date=date(2027, 7, 31),
        )
        db.add(ay)
        db.flush()

        t1 = wm.Term(
            academic_year_id=ay.id,
            name="第一学期",
            start_date=date(2026, 8, 20),
            end_date=date(2027, 1, 31),
        )
        t2 = wm.Term(
            academic_year_id=ay.id,
            name="第二学期",
            start_date=date(2027, 2, 15),
            end_date=date(2027, 7, 15),
        )
        db.add_all([t1, t2])
        db.flush()

        admin_cls = wm.AdministrativeClass(
            academic_year_id=ay.id, grade=2, class_num=3, label="高二3班"
        )
        teach_cls = wm.TeachingClass(
            academic_year_id=ay.id, subject="物理", grade=2, label="高二物理3班"
        )
        db.add_all([admin_cls, teach_cls])
        db.flush()

        hr_p = wm.WsStudentIdentity(data_domain="homeroom", display_name="示例上学期甲")
        tc_p = wm.WsStudentIdentity(data_domain="teaching", display_name="示例下学期乙")
        db.add_all([hr_p, tc_p])
        db.flush()

        db.add(
            wm.Enrollment(
                admin_class_id=admin_cls.id,
                identity_id=hr_p.id,
                valid_from=date(2026, 8, 20),
                seat_no=1,
                status="active",
            )
        )
        db.add(
            wm.TeachingClassMember(
                teaching_class_id=teach_cls.id,
                identity_id=tc_p.id,
                valid_from=date(2026, 8, 20),
            )
        )

        exams = [
            ("上学期期中", date(2026, 11, 10), 78.0, 55.0),
            ("上学期期末", date(2027, 1, 15), 82.0, 61.0),
            ("下学期期中", date(2027, 4, 20), 85.0, 64.0),
            ("下学期期末", date(2027, 6, 25), 89.0, 67.0),
        ]
        for ename, edate, score, gscore in exams:
            db.add(
                wm.ScoreFact(
                    data_domain="homeroom",
                    academic_year_id=ay.id,
                    class_ref_id=admin_cls.id,
                    identity_id=hr_p.id,
                    exam_name=ename,
                    exam_date=edate,
                    subject="物理",
                    score=score,
                    grade_score=gscore,
                    source="issue8-term-test",
                )
            )
            db.add(
                wm.ScoreFact(
                    data_domain="teaching",
                    academic_year_id=ay.id,
                    class_ref_id=teach_cls.id,
                    identity_id=tc_p.id,
                    exam_name=ename,
                    exam_date=edate,
                    subject="物理",
                    score=score,
                    grade_score=gscore,
                    source="issue8-term-test",
                )
            )
        db.commit()

        ay_id, t1_id, t2_id = ay.id, t1.id, t2.id
        admin_cls_id, teach_cls_id = admin_cls.id, teach_cls.id
        hr_id, tc_id = hr_p.id, tc_p.id

    client = TestClient(app)

    # 班主任视角：不传 term_id 返回全学年 4 场；传 term_id=t1 / t2 各返回对应 2 场
    r_all = client.get(
        f"/api/v1/homeroom/students/{hr_id}/report",
        params={"academic_year_id": ay_id, "class_id": admin_cls_id},
    )
    assert r_all.status_code == 200
    assert [e["exam_name"] for e in r_all.json()["subjects"][0]["exams"]] == [
        "上学期期中",
        "上学期期末",
        "下学期期中",
        "下学期期末",
    ]

    r_t1 = client.get(
        f"/api/v1/homeroom/students/{hr_id}/report",
        params={"academic_year_id": ay_id, "class_id": admin_cls_id, "term_id": t1_id},
    )
    assert r_t1.status_code == 200
    assert [e["exam_name"] for e in r_t1.json()["subjects"][0]["exams"]] == [
        "上学期期中",
        "上学期期末",
    ]

    r_t2 = client.get(
        f"/api/v1/homeroom/students/{hr_id}/report",
        params={"academic_year_id": ay_id, "class_id": admin_cls_id, "term_id": t2_id},
    )
    assert r_t2.status_code == 200
    assert [e["exam_name"] for e in r_t2.json()["subjects"][0]["exams"]] == [
        "下学期期中",
        "下学期期末",
    ]

    # 任课视角：不传 term_id 返回 4 场；传 term_id=t1 / t2 各返回对应 2 场
    t_all = client.get(
        f"/api/v1/teaching/students/{tc_id}",
        params={"academic_year_id": ay_id, "teaching_class_id": teach_cls_id},
    )
    assert t_all.status_code == 200
    assert [e["exam_name"] for e in t_all.json()["subjects"][0]["exams"]] == [
        "上学期期中",
        "上学期期末",
        "下学期期中",
        "下学期期末",
    ]

    t_t1 = client.get(
        f"/api/v1/teaching/students/{tc_id}",
        params={
            "academic_year_id": ay_id,
            "teaching_class_id": teach_cls_id,
            "term_id": t1_id,
        },
    )
    assert t_t1.status_code == 200
    assert [e["exam_name"] for e in t_t1.json()["subjects"][0]["exams"]] == [
        "上学期期中",
        "上学期期末",
    ]

    t_t2 = client.get(
        f"/api/v1/teaching/students/{tc_id}",
        params={
            "academic_year_id": ay_id,
            "teaching_class_id": teach_cls_id,
            "term_id": t2_id,
        },
    )
    assert t_t2.status_code == 200
    assert [e["exam_name"] for e in t_t2.json()["subjects"][0]["exams"]] == [
        "下学期期中",
        "下学期期末",
    ]
