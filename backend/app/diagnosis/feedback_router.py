"""B6 (#13) 预警有效性反馈 HTTP 端点。

路由形状::

    POST /api/v1/{homeroom|teaching}/diagnosis/alert-feedback
    GET  /api/v1/{homeroom|teaching}/diagnosis/research/alert-effectiveness?exam_key=
    POST /api/v1/{homeroom|teaching}/diagnosis/research/missed-alert-samples
    POST /api/v1/{homeroom|teaching}/diagnosis/research/missed-alert-samples/check

计算全部委托 ``app.diagnosis.feedback`` 服务（本文件零业务逻辑）；作用域
解析与 research_router._resolve_ctx 同源（复制保形，见契约 §1 并行边界：
diagnosis 各 router 文件互不依赖）。错误契约沿用 app.api.domain_endpoint。
"""

from typing import Optional

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api import current_teacher_id, domain_endpoint
from app.api._queries import build_teaching_params, check_admin_class_exists
from app.core.context import resolve_workspace_context
from app.db.models import get_db
from app.diagnosis.feedback import (
    AlertFeedbackRequest,
    MissedAlertCheckRequest,
    alert_effectiveness,
    check_missed_alert_sample,
    generate_missed_alert_samples,
    submit_alert_feedback,
)

router = APIRouter(tags=["diagnosis-feedback"])


def _resolve_ctx(
    db: Session,
    teacher_id: int,
    mode: str,
    academic_year_id: Optional[int],
    class_id: Optional[int] = None,
    term_id: Optional[int] = None,
    teaching_class_id: Optional[int] = None,
    subject: Optional[str] = None,
):
    """与 research_router._resolve_ctx 同源的作用域解析（复制保形）。"""
    if mode == "homeroom":
        params: dict = {"academic_year_id": academic_year_id, "term_id": term_id}
        if class_id is not None:
            check_admin_class_exists(db, class_id)
            params["class_id"] = class_id
    else:
        params, _subject, _ids = build_teaching_params(
            db, academic_year_id, teaching_class_id, subject, term_id
        )
    return resolve_workspace_context(db, teacher_id, mode, params)


# ────────────────────────── homeroom 域 ──────────────────────────


@router.post("/homeroom/diagnosis/alert-feedback")
@domain_endpoint
def homeroom_alert_feedback(
    req: AlertFeedbackRequest,
    academic_year_id: Optional[int] = None,
    class_id: Optional[int] = None,
    term_id: Optional[int] = None,
    db: Session = Depends(get_db),
) -> dict:
    """班主任域：提交/修改单条提醒实例反馈（追加版本行，可追溯）。"""
    ctx = _resolve_ctx(db, current_teacher_id(db), "homeroom", academic_year_id, class_id=class_id, term_id=term_id)
    return submit_alert_feedback(db, ctx, req)


@router.get("/homeroom/diagnosis/research/alert-effectiveness")
@domain_endpoint
def homeroom_alert_effectiveness(
    academic_year_id: Optional[int] = None,
    class_id: Optional[int] = None,
    exam_key: Optional[str] = None,
    db: Session = Depends(get_db),
) -> dict:
    """班主任域教研统计：反馈覆盖与占比、补选、抽查、复查完成率与耗时。"""
    ctx = _resolve_ctx(db, current_teacher_id(db), "homeroom", academic_year_id, class_id=class_id)
    return alert_effectiveness(db, ctx, exam_key=exam_key)


@router.post("/homeroom/diagnosis/research/missed-alert-samples")
@domain_endpoint
def homeroom_missed_alert_samples(
    academic_year_id: Optional[int] = None,
    class_id: Optional[int] = None,
    db: Session = Depends(get_db),
) -> dict:
    """班主任域：生成（或返回当日既有）未提醒抽查批次。"""
    ctx = _resolve_ctx(db, current_teacher_id(db), "homeroom", academic_year_id, class_id=class_id)
    return generate_missed_alert_samples(db, ctx)


@router.post("/homeroom/diagnosis/research/missed-alert-samples/check")
@domain_endpoint
def homeroom_missed_alert_check(
    req: MissedAlertCheckRequest,
    academic_year_id: Optional[int] = None,
    class_id: Optional[int] = None,
    db: Session = Depends(get_db),
) -> dict:
    """班主任域：核查一条抽查样本（属漏报 / 合理缺失 / 跳过）。"""
    ctx = _resolve_ctx(db, current_teacher_id(db), "homeroom", academic_year_id, class_id=class_id)
    return check_missed_alert_sample(db, ctx, req)


# ────────────────────────── teaching 域 ──────────────────────────


@router.post("/teaching/diagnosis/alert-feedback")
@domain_endpoint
def teaching_alert_feedback(
    req: AlertFeedbackRequest,
    academic_year_id: Optional[int] = None,
    teaching_class_id: Optional[int] = None,
    subject: Optional[str] = None,
    term_id: Optional[int] = None,
    db: Session = Depends(get_db),
) -> dict:
    """教学域：提交/修改单条提醒实例反馈（仅任教学科口径）。"""
    ctx = _resolve_ctx(
        db, current_teacher_id(db), "teaching", academic_year_id,
        term_id=term_id, teaching_class_id=teaching_class_id, subject=subject,
    )
    return submit_alert_feedback(db, ctx, req)


@router.get("/teaching/diagnosis/research/alert-effectiveness")
@domain_endpoint
def teaching_alert_effectiveness(
    academic_year_id: Optional[int] = None,
    teaching_class_id: Optional[int] = None,
    subject: Optional[str] = None,
    exam_key: Optional[str] = None,
    db: Session = Depends(get_db),
) -> dict:
    """教学域教研统计（绝不跨域取数）。"""
    ctx = _resolve_ctx(
        db, current_teacher_id(db), "teaching", academic_year_id,
        teaching_class_id=teaching_class_id, subject=subject,
    )
    return alert_effectiveness(db, ctx, exam_key=exam_key)


@router.post("/teaching/diagnosis/research/missed-alert-samples")
@domain_endpoint
def teaching_missed_alert_samples(
    academic_year_id: Optional[int] = None,
    teaching_class_id: Optional[int] = None,
    subject: Optional[str] = None,
    db: Session = Depends(get_db),
) -> dict:
    """教学域：生成（或返回当日既有）未提醒抽查批次。"""
    ctx = _resolve_ctx(
        db, current_teacher_id(db), "teaching", academic_year_id,
        teaching_class_id=teaching_class_id, subject=subject,
    )
    return generate_missed_alert_samples(db, ctx)


@router.post("/teaching/diagnosis/research/missed-alert-samples/check")
@domain_endpoint
def teaching_missed_alert_check(
    req: MissedAlertCheckRequest,
    academic_year_id: Optional[int] = None,
    teaching_class_id: Optional[int] = None,
    subject: Optional[str] = None,
    db: Session = Depends(get_db),
) -> dict:
    """教学域：核查一条抽查样本。"""
    ctx = _resolve_ctx(
        db, current_teacher_id(db), "teaching", academic_year_id,
        teaching_class_id=teaching_class_id, subject=subject,
    )
    return check_missed_alert_sample(db, ctx, req)
