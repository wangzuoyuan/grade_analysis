"""UI 演示用合成种子数据（D3 / #19 截图专用）。

全部虚构：学年 2026-2027、高二物理演示班、演示学生 D001–D008，
不含任何真实学生记录。运行方式：

    EXAM_TRACKER_DIR=<临时目录> EXAM_TRACKER_BACKUP_DIR=<临时目录> \
        python scripts/seed_d3_demo.py
"""
from datetime import date

from app.db.models import SessionLocal
from app.db.workspace_models import (
    AcademicYear,
    ScoreFact,
    TeachingClass,
    TeachingClassMember,
    WorkspaceExamEvent,
    WsStudentAlias,
    WsStudentIdentity,
)

NAMES = ["演示甲", "演示乙", "演示丙", "演示丁", "演示戊", "演示己", "演示庚", "演示辛"]


def main() -> None:
    from app.db.schema import ensure_app_schema

    ensure_app_schema()
    db = SessionLocal()
    try:
        if db.query(AcademicYear).filter(AcademicYear.name == "2026-2027").first():
            print("seed already present")
            return
        ay = AcademicYear(name="2026-2027", start_date=date(2026, 9, 1), end_date=date(2027, 7, 1))
        db.add(ay)
        db.flush()
        cls = TeachingClass(academic_year_id=ay.id, subject="物理", grade=2, label="高二物理(演示班)")
        db.add(cls)
        db.flush()
        ev = WorkspaceExamEvent(academic_year_id=ay.id, grade=2, exam_name="高二期中物理(合成演示)")
        db.add(ev)
        db.flush()
        scores = [86, 74, 91, 65, 78, 88, 59, 92]
        for idx, name in enumerate(NAMES, start=1):
            ident = WsStudentIdentity(data_domain="teaching", display_name=name)
            db.add(ident)
            db.flush()
            db.add(
                WsStudentAlias(
                    identity_id=ident.id,
                    alias_value=f"D{idx:03d}",
                    data_domain="teaching",
                    academic_year_id=ay.id,
                    alias_scope=str(ay.id),
                )
            )
            db.add(TeachingClassMember(teaching_class_id=cls.id, identity_id=ident.id, valid_from=date(2026, 9, 1)))
            db.add(
                ScoreFact(
                    data_domain="teaching",
                    academic_year_id=ay.id,
                    subject="物理",
                    exam_event_id=ev.id,
                    exam_name=ev.exam_name,
                    exam_date=date(2026, 11, 20),
                    class_ref_id=cls.id,
                    identity_id=ident.id,
                    score=float(scores[idx - 1]),
                )
            )
        db.commit()
        print("seeded: class_id=%s event_id=%s" % (cls.id, ev.id))
    finally:
        db.close()


if __name__ == "__main__":
    main()
