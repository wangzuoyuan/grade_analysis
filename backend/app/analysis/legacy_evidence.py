"""旧库（Exam / SubjectScore / TotalScore）按场关注工具的多场证据。

A5（#7）：相对弱科需同科多场可比——单场只展示本场差距，不判「严重偏科」。
新工作台走 B1 ``_consecutive_weak_exams``；旧库按场工具（/api/focus-list、
旧 chat ``focus_list``）没有班级考试轴，这里按「同一年级、时间升序、截至
指定考试」取该生逐场的 (单科年级百分位, 主三门年级百分位)，复用共享定义
``trailing_weak_count`` 从指定考试向前数连续偏科场数。两侧只取年级百分位，
缺考/非法原始分行经 ``evaluate_fact_validity`` 屏蔽残留值，任一侧缺失即断。
"""

from app.analysis import definitions as defs
from app.analysis import validity as val

MAIN3 = "主三门"


def consecutive_weak_exams(db, exam_id: int, student_id: str, subject: str) -> int:
    """从指定考试向前数，同一年级内该学科连续偏科（差距 ≥ 阈值）的场数。"""
    from app.db.models import Exam, SubjectScore, TotalScore

    exam = db.get(Exam, exam_id)
    if exam is None:
        return 0
    exams = (
        db.query(Exam)
        .filter(Exam.grade == exam.grade)
        .order_by(Exam.exam_date, Exam.id)
        .all()
    )
    pairs = []
    for item in exams:
        main = (
            db.query(TotalScore)
            .filter(
                TotalScore.exam_id == item.id,
                TotalScore.student_id == student_id,
                TotalScore.total_type == MAIN3,
            )
            .first()
        )
        subj = (
            db.query(SubjectScore)
            .filter(
                SubjectScore.exam_id == item.id,
                SubjectScore.student_id == student_id,
                SubjectScore.subject == subject,
            )
            .first()
        )
        main_fv = val.evaluate_fact_validity(main, total_type=MAIN3) if main is not None else None
        subj_fv = val.evaluate_fact_validity(subj, subject=subject) if subj is not None else None
        pairs.append(
            (
                subj_fv.grade_percentile if subj_fv is not None and subj_fv.is_valid else None,
                main_fv.grade_percentile if main_fv is not None and main_fv.is_valid else None,
            )
        )
        if item.id == exam_id:
            break
    return defs.trailing_weak_count(pairs)


def confirmed_weak_subjects(db, exam_id: int, student_id: str, weak_subjects) -> list:
    """同场偏科学科中，达到连续场数下限（IMBALANCE_MIN_CONSECUTIVE）的那些。"""
    from app.diagnosis.thresholds import IMBALANCE_MIN_CONSECUTIVE

    return [
        subject
        for subject in weak_subjects
        if consecutive_weak_exams(db, exam_id, student_id, subject) >= IMBALANCE_MIN_CONSECUTIVE
    ]
