"""考后按需关联作业与知识点 API（E3 / #26）。

所有端点均在教学工作台范围（_teaching_ctx）内执行，严格校验试卷、作业批次、
标准知识点目录与学生的学科/班级权限；HomeworkLinkAiError 统一转为契约错误 JSON。
"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.api import current_teacher_id, domain_endpoint
from app.api.students_mgmt import _teaching_ctx
from app.db.models import get_db
from app.homework import kp_link_ai as ai
from app.homework import kp_link_service as svc

router = APIRouter(prefix="/teaching/homework-links", tags=["homework-kp-links"])


class ManualLinkRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    assignment_id: int
    kp_ids: list[int] = Field(default_factory=list)
    evidence_excerpt: Optional[str] = None
    reason: Optional[str] = None
    matched_questions: list[str] = Field(default_factory=list)


class ReusePaperHintsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    assignment_id: int
    kp_ids: Optional[list[int]] = None


class AiBatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    assignment_ids: list[int] = Field(default_factory=list)
    materials_by_assignment: dict[str, str] = Field(default_factory=dict)
    use_subject_catalog_fallback: bool = True
    window_mode: Optional[str] = None
    start_date: Optional[str] = None
    end_date: Optional[str] = None


class LinkActionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    paper_version_id: Optional[int] = None


class LinkUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kp_id: Optional[int] = None
    evidence_excerpt: Optional[str] = None
    reason: Optional[str] = None
    matched_questions: Optional[list[str]] = None
    confirm_immediately: bool = False
    paper_version_id: Optional[int] = None


class PaperExclusionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    assignment_id: int
    kp_id: int
    excluded: bool = True
    reason: Optional[str] = None


def _ai_err_response(exc: ai.HomeworkLinkAiError) -> JSONResponse:
    return JSONResponse(
        {
            "error": exc.code,
            "detail": exc.message,
            "retryable": exc.retryable,
            **({"details": exc.details} if exc.details else {}),
        },
        status_code=exc.status_code,
    )


@router.get("/papers/{paper_version_id}")
@domain_endpoint
def get_paper_homework_workspace(
    paper_version_id: int,
    academic_year_id: Optional[int] = Query(default=None),
    teaching_class_id: Optional[int] = Query(default=None),
    subject: Optional[str] = Query(default=None),
    window_mode: str = Query(default="since_last_exam"),
    start_date: Optional[str] = Query(default=None),
    end_date: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
):
    ctx = _teaching_ctx(
        db,
        academic_year_id=academic_year_id,
        teaching_class_id=teaching_class_id,
        subject=subject,
    )
    teacher_id = current_teacher_id(db)
    return svc.list_paper_homework_workspace(
        db,
        teacher_id,
        ctx,
        paper_version_id,
        teaching_class_id=teaching_class_id,
        window_mode=window_mode,
        start_date=start_date,
        end_date=end_date,
    )


@router.post("/papers/{paper_version_id}/manual")
@domain_endpoint
def post_manual_links(
    paper_version_id: int,
    body: ManualLinkRequest,
    academic_year_id: Optional[int] = Query(default=None),
    teaching_class_id: Optional[int] = Query(default=None),
    subject: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
):
    ctx = _teaching_ctx(
        db,
        academic_year_id=academic_year_id,
        teaching_class_id=teaching_class_id,
        subject=subject,
    )
    teacher_id = current_teacher_id(db)
    return svc.create_manual_links(
        db,
        teacher_id,
        ctx,
        paper_version_id,
        assignment_id=body.assignment_id,
        kp_ids=body.kp_ids,
        evidence_excerpt=body.evidence_excerpt,
        reason=body.reason,
        matched_questions=body.matched_questions,
        teaching_class_id=teaching_class_id,
    )


@router.post("/papers/{paper_version_id}/reuse-paper-hints")
@domain_endpoint
def post_reuse_paper_hints(
    paper_version_id: int,
    body: ReusePaperHintsRequest,
    academic_year_id: Optional[int] = Query(default=None),
    teaching_class_id: Optional[int] = Query(default=None),
    subject: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
):
    ctx = _teaching_ctx(
        db,
        academic_year_id=academic_year_id,
        teaching_class_id=teaching_class_id,
        subject=subject,
    )
    teacher_id = current_teacher_id(db)
    return svc.reuse_paper_hints_for_batch(
        db,
        teacher_id,
        ctx,
        paper_version_id,
        assignment_id=body.assignment_id,
        kp_ids=body.kp_ids,
        teaching_class_id=teaching_class_id,
    )


@router.post("/papers/{paper_version_id}/ai-preview")
@domain_endpoint
def post_ai_preview(
    paper_version_id: int,
    body: AiBatchRequest,
    academic_year_id: Optional[int] = Query(default=None),
    teaching_class_id: Optional[int] = Query(default=None),
    subject: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
):
    ctx = _teaching_ctx(
        db,
        academic_year_id=academic_year_id,
        teaching_class_id=teaching_class_id,
        subject=subject,
    )
    teacher_id = current_teacher_id(db)
    return svc.preview_ai_suggestions(
        db,
        teacher_id,
        ctx,
        paper_version_id,
        assignment_ids=body.assignment_ids,
        materials_by_assignment=body.materials_by_assignment,
        teaching_class_id=teaching_class_id,
        use_subject_catalog_fallback=body.use_subject_catalog_fallback,
        window_mode=body.window_mode,
        start_date=body.start_date,
        end_date=body.end_date,
    )


@router.post("/papers/{paper_version_id}/ai-suggest")
@domain_endpoint
def post_ai_suggest(
    paper_version_id: int,
    body: AiBatchRequest,
    academic_year_id: Optional[int] = Query(default=None),
    teaching_class_id: Optional[int] = Query(default=None),
    subject: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
):
    ctx = _teaching_ctx(
        db,
        academic_year_id=academic_year_id,
        teaching_class_id=teaching_class_id,
        subject=subject,
    )
    teacher_id = current_teacher_id(db)
    try:
        return svc.run_ai_batch_suggestions(
            db,
            teacher_id,
            ctx,
            paper_version_id,
            assignment_ids=body.assignment_ids,
            materials_by_assignment=body.materials_by_assignment,
            teaching_class_id=teaching_class_id,
            use_subject_catalog_fallback=body.use_subject_catalog_fallback,
            window_mode=body.window_mode,
            start_date=body.start_date,
            end_date=body.end_date,
        )
    except ai.HomeworkLinkAiError as exc:
        return _ai_err_response(exc)


@router.post("/links/{link_id}/confirm")
@domain_endpoint
def post_confirm_link(
    link_id: int,
    body: Optional[LinkActionRequest] = None,
    academic_year_id: Optional[int] = Query(default=None),
    subject: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
):
    ctx = _teaching_ctx(db, academic_year_id=academic_year_id, subject=subject)
    teacher_id = current_teacher_id(db)
    return svc.transition_link_state(
        db,
        teacher_id,
        ctx,
        link_id,
        action="confirm",
        paper_version_id=body.paper_version_id if body else None,
    )


@router.patch("/links/{link_id}")
@domain_endpoint
def patch_link(
    link_id: int,
    body: LinkUpdateRequest,
    academic_year_id: Optional[int] = Query(default=None),
    subject: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
):
    ctx = _teaching_ctx(db, academic_year_id=academic_year_id, subject=subject)
    teacher_id = current_teacher_id(db)
    fields = body.model_dump(exclude_unset=True)
    return svc.update_link(
        db,
        teacher_id,
        ctx,
        link_id,
        kp_id=fields.get("kp_id"),
        evidence_excerpt=fields.get("evidence_excerpt"),
        reason=fields.get("reason"),
        matched_questions=fields.get("matched_questions"),
        confirm_immediately=bool(body.confirm_immediately),
        paper_version_id=body.paper_version_id,
    )


@router.post("/links/{link_id}/ignore")
@domain_endpoint
def post_ignore_link(
    link_id: int,
    body: Optional[LinkActionRequest] = None,
    academic_year_id: Optional[int] = Query(default=None),
    subject: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
):
    ctx = _teaching_ctx(db, academic_year_id=academic_year_id, subject=subject)
    teacher_id = current_teacher_id(db)
    return svc.transition_link_state(
        db,
        teacher_id,
        ctx,
        link_id,
        action="ignore",
        paper_version_id=body.paper_version_id if body else None,
    )


@router.post("/links/{link_id}/undo")
@domain_endpoint
def post_undo_link(
    link_id: int,
    body: Optional[LinkActionRequest] = None,
    academic_year_id: Optional[int] = Query(default=None),
    subject: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
):
    ctx = _teaching_ctx(db, academic_year_id=academic_year_id, subject=subject)
    teacher_id = current_teacher_id(db)
    return svc.transition_link_state(
        db,
        teacher_id,
        ctx,
        link_id,
        action="undo",
        paper_version_id=body.paper_version_id if body else None,
    )


@router.post("/papers/{paper_version_id}/exclusions")
@domain_endpoint
def post_paper_exclusion(
    paper_version_id: int,
    body: PaperExclusionRequest,
    academic_year_id: Optional[int] = Query(default=None),
    teaching_class_id: Optional[int] = Query(default=None),
    subject: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
):
    ctx = _teaching_ctx(
        db,
        academic_year_id=academic_year_id,
        teaching_class_id=teaching_class_id,
        subject=subject,
    )
    teacher_id = current_teacher_id(db)
    return svc.set_paper_homework_exclusion(
        db,
        teacher_id,
        ctx,
        paper_version_id,
        assignment_id=body.assignment_id,
        kp_id=body.kp_id,
        excluded=body.excluded,
        reason=body.reason,
        teaching_class_id=teaching_class_id,
    )


@router.get("/papers/{paper_version_id}/questions/{scoring_item_id}/batches")
@domain_endpoint
def get_question_batches(
    paper_version_id: int,
    scoring_item_id: int,
    academic_year_id: Optional[int] = Query(default=None),
    teaching_class_id: Optional[int] = Query(default=None),
    subject: Optional[str] = Query(default=None),
    window_mode: str = Query(default="since_last_exam"),
    start_date: Optional[str] = Query(default=None),
    end_date: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
):
    ctx = _teaching_ctx(
        db,
        academic_year_id=academic_year_id,
        teaching_class_id=teaching_class_id,
        subject=subject,
    )
    teacher_id = current_teacher_id(db)
    return svc.get_question_related_batches(
        db,
        teacher_id,
        ctx,
        paper_version_id,
        scoring_item_id,
        teaching_class_id=teaching_class_id,
        window_mode=window_mode,
        start_date=start_date,
        end_date=end_date,
    )


@router.get("/papers/{paper_version_id}/students/{identity_id}/status")
@domain_endpoint
def get_student_homework_status(
    paper_version_id: int,
    identity_id: int,
    scoring_item_id: Optional[int] = Query(default=None),
    academic_year_id: Optional[int] = Query(default=None),
    teaching_class_id: Optional[int] = Query(default=None),
    subject: Optional[str] = Query(default=None),
    window_mode: str = Query(default="since_last_exam"),
    start_date: Optional[str] = Query(default=None),
    end_date: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
):
    ctx = _teaching_ctx(
        db,
        academic_year_id=academic_year_id,
        teaching_class_id=teaching_class_id,
        subject=subject,
    )
    teacher_id = current_teacher_id(db)
    return svc.get_student_related_homework_status(
        db,
        teacher_id,
        ctx,
        paper_version_id,
        identity_id,
        scoring_item_id=scoring_item_id,
        teaching_class_id=teaching_class_id,
        window_mode=window_mode,
        start_date=start_date,
        end_date=end_date,
    )
