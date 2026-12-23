"""/api/v1 学生端点：域隔离读 + 受控名册投影（契约 §1.3 + §1.4.1）。

- homeroom students：本班 enrollment 成员（姓名/座号按查询时点）；已
  配对成员附 linked_teaching_class_id。两域成绩隔离（2026-10 用户裁决）
  后不再提供 shared_subject_score/shared_conflict 共享分数字段。
- teaching students：本教学班成员；roster 已授权且查询时点双侧成员
  有效时，关联成员的 name/seat_no 从 H 名册投影（R2/R3）。
- 画像：homeroom 全科+总分，事实只取目标人（R1）；teaching 仅任教学科、
  无 totals；两域隔离后均只读本域事实（readable_facts，F09）；越界
  person → 404 resource_out_of_scope。
"""

from datetime import date
from typing import List, Optional

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api import _queries as q
from app.api import current_teacher_id, domain_endpoint
from app.api.exam_events import canonical_id
from app.analysis import comparable as cmp
from app.analysis.definitions import order_subjects, order_totals, resolve_year_rank
from app.analysis import validity as val
from app.api.schemas import (
    Metadata,
    PersonInfo,
    ProfileExam,
    ScopeInfo,
    StudentEntry,
    StudentProfileResponse,
    StudentsResponse,
    SubjectGroup,
    TeachingStudentProfileResponse,
    TotalGroup,
)
from app.core.context import WorkspaceContext, resolve_workspace_context
from app.core.errors import InvalidScopeParam, ResourceOutOfScope
from app.db.models import get_db
from app.db.workspace_models import (
    AdministrativeClass,
    TeachingClass,
    TeachingExamScope,
    WorkspaceExamEvent,
    WsStudentIdentity,
)

router = APIRouter(tags=["students"])


def _metadata(
    ctx: WorkspaceContext,
    teaching_class_id: Optional[int] = None,
    fact_revisions=(),
) -> Metadata:
    revisions = [ctx.link_version or 0]
    revisions.extend(int(rev or 0) for rev in fact_revisions)
    return Metadata(
        mode=ctx.mode,
        # 契约/测试口径：homeroom 响应 subject 恒为 null（任教学科只在
        # 关联与投影字段上体现）；teaching 为当前任教学科。
        subject=ctx.subject if ctx.mode == "teaching" else None,
        scope=ScopeInfo(
            academic_year_id=ctx.academic_year_id,
            term_id=ctx.term_id,
            class_id=ctx.class_ids[0] if ctx.mode == "homeroom" else None,
            teaching_class_id=teaching_class_id,
            link_id=ctx.link_id,
            link_version=ctx.link_version,
        ),
        cohort_size=len(ctx.member_person_ids),
        data_revision=max(revisions) if revisions else 0,
    )



# ────────────────────────────── 列表 ──────────────────────────────


@router.get("/homeroom/students", response_model=StudentsResponse)
@domain_endpoint
def homeroom_students(
    academic_year_id: Optional[int] = None,
    class_id: Optional[int] = None,
    term_id: Optional[int] = None,
    db: Session = Depends(get_db),
):
    teacher_id = current_teacher_id(db)
    if class_id is None:
        raise InvalidScopeParam(
            "class_id is required", details={"param": "class_id"}
        )
    q.check_admin_class_exists(db, class_id)
    ctx = resolve_workspace_context(
        db,
        teacher_id,
        "homeroom",
        {"academic_year_id": academic_year_id, "term_id": term_id, "class_id": class_id},
    )

    roster = q.homeroom_roster(
        db, ctx.class_ids[0], ctx.as_of, ctx.academic_year_id
    )
    linked_map = {}
    link = None
    if ctx.link_id is not None:
        from app.db.workspace_models import HomeroomTeachingLink

        link = db.get(HomeroomTeachingLink, ctx.link_id)
        linked_map = q.linked_map_for_link(db, link.id)

    students = []
    for item in roster:
        entry = StudentEntry(
            person_id=item["person_id"],
            name=item["name"],
            seat_no=item["seat_no"],
            alias=item["alias"],
            status=item["status"],
        )
        if link is not None and item["person_id"] in linked_map:
            entry.linked_teaching_class_id = link.teaching_class_id
        students.append(entry)

    return StudentsResponse(
        metadata=_metadata(ctx),
        students=students,
    )


@router.get("/teaching/students", response_model=StudentsResponse)
@domain_endpoint
def teaching_students(
    academic_year_id: Optional[int] = None,
    teaching_class_id: Optional[int] = None,
    term_id: Optional[int] = None,
    db: Session = Depends(get_db),
):
    teacher_id = current_teacher_id(db)
    if teaching_class_id is None:
        raise InvalidScopeParam(
            "teaching_class_id is required", details={"param": "teaching_class_id"}
        )
    params, _, class_ids = q.build_teaching_params(
        db, academic_year_id, teaching_class_id, None, term_id
    )
    ctx = resolve_workspace_context(db, teacher_id, "teaching", params)

    roster = q.teaching_roster(db, class_ids, ctx.as_of, ctx.academic_year_id)
    # 名册投影（name/seat）门（R3）：roster 已授权 + 查询时点双侧成员交集
    link = q.active_link_for_teaching_class(db, class_ids[0], ctx.academic_year_id, ctx.as_of)
    homeroom_projection = {}
    if link is not None and "roster" in q.share_categories_of(link):
        eligible = q.eligible_linked_pairs(db, link, ctx.as_of)
        if eligible:
            h_roster = {
                item["person_id"]: item
                for item in q.homeroom_roster(db, link.admin_class_id, ctx.as_of)
            }
            for h_id, t_id in eligible.items():
                h_item = h_roster.get(h_id)
                if h_item is not None:
                    homeroom_projection[t_id] = h_item

    students = []
    for item in roster:
        projected = homeroom_projection.get(item["person_id"])
        students.append(
            StudentEntry(
                person_id=item["person_id"],
                name=projected["name"] if projected else item["name"],
                seat_no=projected["seat_no"] if projected else item["seat_no"],
                alias=item["alias"],
                status=item["status"],
            )
        )
    return StudentsResponse(
        metadata=_metadata(ctx, teaching_class_id=class_ids[0]),
        students=students,
    )


# ────────────────────────────── 画像 ──────────────────────────────


def _fact_grade(db, fact, fallback_grade: Optional[int] = None) -> Optional[int]:
    if db is not None:
        if fact.exam_event_id:
            event = db.get(WorkspaceExamEvent, canonical_id(db, fact.exam_event_id))
            if event is not None and event.grade in (1, 2, 3):
                return int(event.grade)
        if getattr(fact, "teaching_exam_id", None):
            texam = db.get(TeachingExamScope, fact.teaching_exam_id)
            if texam is not None and texam.grade in (1, 2, 3):
                return int(texam.grade)
    return fallback_grade


def _exam_entry(
    fact,
    source_domain: str,
    db=None,
    rank: Optional[int] = None,
    xueji: Optional[int] = None,
    *,
    rank_detail: Optional[dict] = None,
    grade: Optional[int] = None,
) -> ProfileExam:
    if db is not None:
        exam_key = q.fact_key(db, fact)
    elif fact.exam_event_id:
        exam_key = f"event:{fact.exam_event_id}"
    else:
        exam_key = f"legacy:{fact.exam_name}|{q.display_exam_date(fact) or ''}"

    fv = val.evaluate_fact_validity(
        fact,
        xueji=xueji,
        subject=fact.subject,
        total_type=fact.total_type,
    )
    # A1 + A2 统一口径：缺考/非法原始分一律屏蔽残留指标与名次；
    # 实考总分行按清理后的学籍/年级名次解析实际列与回退说明。
    effective_detail = None
    if fv.is_valid and fact.total_type is not None:
        effective_detail = (
            rank_detail
            if rank_detail is not None
            else cmp.resolve_year_rank_detail(
                fv.xueji_rank, fv.grade_rank, xueji, total_type=fact.total_type
            )
        )
    effective_rank = (
        (rank if rank is not None else effective_detail["rank"])
        if effective_detail is not None
        else None
    )
    return ProfileExam(
        exam_name=q.exam_label(db, exam_key) if db is not None and fact.exam_event_id else fact.exam_name,
        exam_key=exam_key,
        exam_date=q.display_exam_date(fact),
        grade=grade,
        score=fv.score,
        grade_score=fv.grade_score,
        grade_label=cmp.grade_label_of(fv.grade_score) if fv.is_valid else None,
        grade_percentile=fv.grade_percentile,
        xueji_rank=fv.xueji_rank if fact.total_type is None and fv.is_valid else None,
        # 2026-10-22：总分行带校名次（学籍名次优先）；单科行恒 None；缺考/非法屏蔽。
        rank=effective_rank,
        rank_column=effective_detail.get("column") if effective_detail is not None else None,
        rank_fallback_used=effective_detail.get("fallback_used") if effective_detail is not None else None,
        rank_rule=effective_detail.get("xueji_rule") if effective_detail is not None else None,
        source_domain=source_domain,
    )


def _report_grade_of(db, facts) -> Optional[int]:
    """画像/报告的列序年级（2026-10-22 拍板）：该生有成绩事实的考试事件中，
    按考试日期倒序取第一个 grade 非 None 的年级（最新一场能定位年级的考试）。
    无关联事件（legacy 事实）或事件均无年级 → None，order_totals 回退字母序。
    与 students_mgmt.student_report 共用（导入自本模块），两处列序保持一致。"""
    dated = sorted(
        ((fact.exam_date, fact.exam_event_id) for fact in facts if fact.exam_event_id),
        key=lambda pair: pair[0] or date.min,  # 无日期兜底排最后
        reverse=True,  # 考试日期倒序：最新一场优先
    )
    seen_roots = set()
    for _exam_date, event_id in dated:
        root = canonical_id(db, event_id)
        if root in seen_roots:
            continue
        seen_roots.add(root)
        event = db.get(WorkspaceExamEvent, root)
        if event is not None and event.grade in (1, 2, 3):
            return event.grade
    return None


def _group_exams(facts, source_domain: str, db=None, fallback_grade: Optional[int] = None):
    grouped: dict = {}
    for fact in sorted(
        facts,
        key=lambda f: (q.display_exam_date(f) is None, q.display_exam_date(f) or "", f.id),
    ):
        grouped.setdefault(fact.subject, []).append(
            _exam_entry(
                fact,
                source_domain,
                db,
                grade=_fact_grade(db, fact, fallback_grade),
            )
        )
    return grouped


@router.get("/homeroom/students/{person_id}", response_model=StudentProfileResponse)
@domain_endpoint
def homeroom_student_profile(
    person_id: int,
    academic_year_id: Optional[int] = None,
    class_id: Optional[int] = None,
    term_id: Optional[int] = None,
    db: Session = Depends(get_db),
):
    teacher_id = current_teacher_id(db)
    if class_id is not None:
        q.check_admin_class_exists(db, class_id)
    ctx = resolve_workspace_context(
        db,
        teacher_id,
        "homeroom",
        {"academic_year_id": academic_year_id, "term_id": term_id, "class_id": class_id},
    )
    if person_id not in ctx.member_person_ids:
        raise ResourceOutOfScope(
            "person not in current homeroom scope", details={"person_id": person_id}
        )

    names = q.names_for(db, [person_id])
    # R1：画像事实只取目标人（统一可读事实口径 F09：仅本域事实；
    # 成员限定目标人，绝不混入他人成绩）
    entries = q.readable_facts(db, ctx, member_ids=[person_id])
    identity = db.get(WsStudentIdentity, person_id)
    person_xueji = identity.xueji if identity is not None else None

    subject_facts = [e.fact for e in entries if e.fact.total_type is None]
    total_facts = [e.fact for e in entries if e.fact.total_type is not None]

    admin_class = db.get(AdministrativeClass, ctx.class_ids[0]) if ctx.class_ids else None
    class_grade = int(admin_class.grade) if admin_class and admin_class.grade in (1, 2, 3) else None

    grouped: dict = {}
    for fact in sorted(
        subject_facts,
        key=lambda f: (q.display_exam_date(f) is None, q.display_exam_date(f) or "", f.id),
    ):
        grouped.setdefault(fact.subject, []).append(
            _exam_entry(fact, "homeroom", db, grade=_fact_grade(db, fact, class_grade))
        )

    totals_grouped: dict = {}
    for fact in sorted(
        total_facts,
        key=lambda f: (q.display_exam_date(f) is None, q.display_exam_date(f) or "", f.id),
    ):
        totals_grouped.setdefault(fact.total_type, []).append(
            # 总分行带名次与实际取值列/学籍回退说明（A1 缺考/非法屏蔽残留名次）
            _exam_entry(
                fact,
                "homeroom",
                db,
                xueji=person_xueji,
                grade=_fact_grade(db, fact, class_grade),
            )
        )
    # 2026-10-22 列序拍板：学科/总分按规范序输出。年级与
    # students_mgmt.student_report 同一逻辑（最新一场可定位年级的考试事件），
    # 画像页与打印页列序保持一致；年级不可得 → 总分回退字母序。
    report_grade = _report_grade_of(db, [e.fact for e in entries])
    subjects = [
        SubjectGroup(subject=subject, exams=grouped[subject])
        for subject in order_subjects(grouped)
    ]
    totals = [
        TotalGroup(total_type=total_type, exams=totals_grouped[total_type])
        for total_type in order_totals(totals_grouped, report_grade)
    ]
    return StudentProfileResponse(
        metadata=_metadata(ctx),
        person=PersonInfo(person_id=person_id, name=names.get(person_id), domain="homeroom"),
        subjects=subjects,
        totals=totals,
    )


@router.get("/teaching/students/{person_id}", response_model=TeachingStudentProfileResponse)
@domain_endpoint
def teaching_student_profile(
    person_id: int,
    academic_year_id: Optional[int] = None,
    teaching_class_id: Optional[int] = None,
    term_id: Optional[int] = None,
    db: Session = Depends(get_db),
):
    teacher_id = current_teacher_id(db)
    params, subject, class_ids = q.build_teaching_params(
        db, academic_year_id, teaching_class_id, None, term_id
    )
    ctx = resolve_workspace_context(db, teacher_id, "teaching", params)
    if person_id not in ctx.member_person_ids:
        raise ResourceOutOfScope(
            "person not in current teaching scope", details={"person_id": person_id}
        )

    names = q.names_for(db, [person_id])
    # 统一可读事实口径（F09）：两域隔离后仅 T 本域事实。
    entries = q.readable_facts(db, ctx, member_ids=[person_id])
    class_grades = {
        int(g)
        for (g,) in db.query(TeachingClass.grade)
        .filter(TeachingClass.id.in_(list(class_ids)))
        .all()
        if g in (1, 2, 3)
    }
    fallback_grade = next(iter(class_grades)) if len(class_grades) == 1 else None
    grouped = _group_exams([e.fact for e in entries], "teaching", db, fallback_grade=fallback_grade)
    subjects = [SubjectGroup(subject=s, exams=e) for s, e in grouped.items()]
    return TeachingStudentProfileResponse(
        metadata=_metadata(ctx, teaching_class_id=class_ids[0] if teaching_class_id is not None else None),
        person=PersonInfo(person_id=person_id, name=names.get(person_id), domain="teaching"),
        subjects=subjects,
    )
