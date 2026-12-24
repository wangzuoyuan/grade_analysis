"""旧库（Exam / SubjectScore / TotalScore）按场关注工具的多场证据。

A5（#7）：相对弱科需同科多场可比——单场只展示本场差距，不判「严重偏科」。
新工作台走 B1 ``_consecutive_weak_exams``；旧库按场工具（/api/focus-list、
旧 chat ``focus_list``）没有班级考试轴，这里按「同一年级、时间升序、截至
指定考试」取该生逐场的 (单科年级百分位, 主三门年级百分位)，复用共享定义
``trailing_weak_count`` 从指定考试向前数连续偏科场数。两侧只取年级百分位，
缺考/非法原始分行经 ``evaluate_fact_validity`` 屏蔽残留值，任一侧缺失即断。

读取方式（A5 / #7 审核修复）：每个请求 ``load_weakness_history`` **一次**
批量读完全部学生的历史证据，查询次数固定，不随学生数、学科数、考试数增长
——此前按学生 × 学科 × 历史考试逐次查库，50 人 3 科 20 场会多出数千次查询。
判定 ``WeaknessHistory.confirmed`` 在内存里完成，口径与逐场查询时完全一致。
"""

from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from app.analysis import definitions as defs
from app.analysis import validity as val

MAIN3 = "主三门"

# 批量读取时学生 IN 列表的分批长度：每条语句的绑定变量远低于 SQLite 上限，
# 年级人数再多也只按批查询，不回到逐人查询
STUDENT_CHUNK = 500

PairKey = Tuple[str, str]
PairRow = Tuple[int, Optional[float], Optional[float]]


class WeaknessHistory:
    """一批学生的偏科历史证据（同一年级、时间升序、截至指定考试含）。

    ``pairs[(student_id, subject)]`` 是该生该科逐场的
    ``(考试 id, 单科年级百分位, 主三门年级百分位)``，任一侧缺失为 None。
    只在内存里判定，不再访问数据库。"""

    def __init__(self, exam_id: Optional[int] = None, pairs: Optional[Dict[PairKey, List[PairRow]]] = None):
        self.exam_id = exam_id
        self.pairs: Dict[PairKey, List[PairRow]] = pairs or {}

    def consecutive(self, student_id: str, subject: str) -> int:
        """从指定考试向前数，同一年级内该学科连续偏科（差距 ≥ 阈值）的场数。"""
        pairs: List[Tuple[Optional[float], Optional[float]]] = []
        for exam_id, subject_pct, main_pct in self.pairs.get((student_id, subject)) or []:
            pairs.append((subject_pct, main_pct))
            if exam_id == self.exam_id:
                break
        return defs.trailing_weak_count(pairs)

    def confirmed(self, student_id: str, weak_subjects: Iterable[str]) -> List[str]:
        """同场偏科学科中，达到连续场数下限（IMBALANCE_MIN_CONSECUTIVE）的那些。"""
        from app.diagnosis.thresholds import IMBALANCE_MIN_CONSECUTIVE

        return [
            subject
            for subject in weak_subjects
            if self.consecutive(student_id, subject) >= IMBALANCE_MIN_CONSECUTIVE
        ]


def iter_student_chunks(values: Sequence[str], size: int = STUDENT_CHUNK) -> Iterable[Sequence[str]]:
    """按 ``STUDENT_CHUNK`` 分批，供旧库按场工具读取本场各科成绩时复用
    （同样不逐生查库）。"""
    for start in range(0, len(values), size):
        yield values[start : start + size]


def load_weakness_history(
    db, exam_id: int, candidates: Dict[str, Sequence[str]]
) -> WeaknessHistory:
    """一次批量读取 ``candidates = {student_id: [候选学科…]}`` 的偏科历史证据。

    查询次数固定：指定考试 1 次、同年级考试 1 次、主三门总分 ⌈人数/500⌉ 次、
    单科成绩 ⌈人数/500⌉ 次（50 人 3 科 20 场共 4 次，而不是数千次）。
    同一（考试、学生、口径/学科）有多行时取 id 最小的一行，与逐场 ``first()``
    的取法一致。"""
    from app.db.models import Exam, SubjectScore, TotalScore

    history = WeaknessHistory(exam_id=exam_id)
    exam = db.get(Exam, exam_id)
    if exam is None or not candidates:
        return history
    exams = (
        db.query(Exam)
        .filter(Exam.grade == exam.grade)
        .order_by(Exam.exam_date, Exam.id)
        .all()
    )
    # 截至指定考试（含）：与逐场循环在同一位置停下
    exam_ids: List[int] = []
    for item in exams:
        exam_ids.append(item.id)
        if item.id == exam_id:
            break
    if not exam_ids or exam_ids[-1] != exam_id:
        return history

    student_ids = list(candidates)
    subjects = sorted({subject for items in candidates.values() for subject in items})
    if not subjects:
        return history

    totals: Dict[Tuple[int, str], TotalScore] = {}
    for chunk in iter_student_chunks(student_ids):
        for row in (
            db.query(TotalScore)
            .filter(
                TotalScore.exam_id.in_(exam_ids),
                TotalScore.total_type == MAIN3,
                TotalScore.student_id.in_(chunk),
            )
            .order_by(TotalScore.id)
        ):
            totals.setdefault((row.exam_id, row.student_id), row)
    scores: Dict[Tuple[int, str, str], SubjectScore] = {}
    for chunk in iter_student_chunks(student_ids):
        for row in (
            db.query(SubjectScore)
            .filter(
                SubjectScore.exam_id.in_(exam_ids),
                SubjectScore.student_id.in_(chunk),
                SubjectScore.subject.in_(subjects),
            )
            .order_by(SubjectScore.id)
        ):
            scores.setdefault((row.exam_id, row.student_id, row.subject), row)

    for student_id, student_subjects in candidates.items():
        for subject in student_subjects:
            rows: List[PairRow] = []
            for exam_id in exam_ids:
                main = totals.get((exam_id, student_id))
                subj = scores.get((exam_id, student_id, subject))
                main_fv = val.evaluate_fact_validity(main, total_type=MAIN3) if main is not None else None
                subj_fv = val.evaluate_fact_validity(subj, subject=subject) if subj is not None else None
                rows.append(
                    (
                        exam_id,
                        subj_fv.grade_percentile if subj_fv is not None and subj_fv.is_valid else None,
                        main_fv.grade_percentile if main_fv is not None and main_fv.is_valid else None,
                    )
                )
            history.pairs[(student_id, subject)] = rows
    return history
