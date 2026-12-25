"""Local item-score statistics, refresh, export & student detail API (D6 / #22).

Endpoints (all under /api/v1/teaching/item-analysis):
- GET  /papers/{paper_version_id}/stats                 本地得分率、讲评表、同卷对照与矩阵
- POST /papers/{paper_version_id}/stats/refresh         强制本地重算（不调用任何 AI 模型）
- GET  /papers/{paper_version_id}/students/{identity_id} 个人逐题明细（交付 E1 / #24 与侧栏插槽）
- GET  /papers/{paper_version_id}/export                同口径 CSV 导出（lecture / matrix）
"""

from __future__ import annotations

from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.analysis.item_stats import (
    build_lecture_csv,
    build_matrix_csv,
    compute_paper_item_stats,
    filter_paper_stats,
    get_student_paper_detail,
    list_student_item_analysis_papers,
    preview_paper_loss_lists,
)
from app.api import domain_endpoint
from app.api.students_mgmt import _teaching_ctx
from app.core.errors import InvalidScopeParam, ResourceOutOfScope
from app.db.models import get_db
from app.db.workspace_models import WsPaperVersion

router = APIRouter(prefix="/teaching/item-analysis", tags=["item-analysis"])


def _teaching_ctx_for_paper(
    db: Session,
    paper_version_id: int,
    *,
    academic_year_id: Optional[int] = None,
    teaching_class_id: Optional[int] = None,
    subject: Optional[str] = None,
):
    """按试卷版本解析教学工作台上下文：支持同一学年多学科并存且严格守住作用域边界。

    - 若调用方显式传入 subject，按显式学科构建上下文（不匹配试卷学科时由下游 404 拒绝）；
    - 若未传 subject，则从目标试卷推导其学科（避免多学科同学年触发 422）；
    - 若目标试卷不存在或与显式 academic_year_id 不符，直接 404 ResourceOutOfScope。
    """
    explicit_subject = (subject or "").strip() or None
    if explicit_subject is None:
        pv = db.get(WsPaperVersion, paper_version_id)
        if pv is None:
            raise ResourceOutOfScope("试卷版本不存在或不在当前学年学科范围内")
        if academic_year_id is not None and pv.academic_year_id != academic_year_id:
            raise ResourceOutOfScope("试卷版本不存在或不在当前学年学科范围内")
        resolved_subject = pv.subject
    else:
        resolved_subject = explicit_subject
    return _teaching_ctx(
        db,
        academic_year_id,
        teaching_class_id,
        subject=resolved_subject,
    )


def _parse_int_list(raw: Optional[str], param_name: str) -> Optional[list[int]]:
    if raw is None or not raw.strip():
        return None
    out: list[int] = []
    for part in raw.split(","):
        tok = part.strip()
        if not tok:
            continue
        try:
            out.append(int(tok))
        except ValueError:
            raise InvalidScopeParam(f"{param_name} 参数无效：必须为整数 ID 列表") from None
    return out or None


def _parse_str_list(raw: Optional[str]) -> Optional[list[str]]:
    if raw is None or not raw.strip():
        return None
    out = [p.strip() for p in raw.split(",") if p.strip()]
    return out or None


def _csv_response(csv_text: str, filename_utf8: str) -> Response:
    ascii_fallback = "item-stats-export.csv"
    encoded = quote(filename_utf8, safe="")
    return Response(
        content=csv_text.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f"attachment; filename=\"{ascii_fallback}\"; filename*=UTF-8''{encoded}"
        },
    )


@router.get("/papers/{paper_version_id}/stats")
@domain_endpoint
def get_paper_item_stats(
    paper_version_id: int,
    academic_year_id: Optional[int] = Query(None),
    subject: Optional[str] = Query(None),
    teaching_class_ids: Optional[str] = Query(None),
    only_confirmed: bool = Query(False),
    refresh: bool = Query(False),
    db: Session = Depends(get_db),
):
    """查询单卷本地小题统计（默认命中有效缓存，过期或 refresh=true 时自动重算）。"""
    class_ids = _parse_int_list(teaching_class_ids, "teaching_class_ids")
    ctx = _teaching_ctx_for_paper(
        db, paper_version_id, academic_year_id=academic_year_id, subject=subject
    )
    return compute_paper_item_stats(
        db,
        ctx,
        paper_version_id,
        teaching_class_ids=class_ids,
        only_confirmed=only_confirmed,
        force_refresh=refresh,
    )


@router.post("/papers/{paper_version_id}/stats/refresh")
@domain_endpoint
def refresh_paper_item_stats(
    paper_version_id: int,
    academic_year_id: Optional[int] = Query(None),
    subject: Optional[str] = Query(None),
    teaching_class_ids: Optional[str] = Query(None),
    only_confirmed: bool = Query(False),
    db: Session = Depends(get_db),
):
    """强制本地重算单卷小题统计并刷新缓存（纯本地计算，绝不调用 AI 模型）。"""
    class_ids = _parse_int_list(teaching_class_ids, "teaching_class_ids")
    ctx = _teaching_ctx_for_paper(
        db, paper_version_id, academic_year_id=academic_year_id, subject=subject
    )
    return compute_paper_item_stats(
        db,
        ctx,
        paper_version_id,
        teaching_class_ids=class_ids,
        only_confirmed=only_confirmed,
        force_refresh=True,
    )


@router.get("/papers/{paper_version_id}/students/{identity_id}")
@domain_endpoint
def get_student_item_detail(
    paper_version_id: int,
    identity_id: int,
    academic_year_id: Optional[int] = Query(None),
    subject: Optional[str] = Query(None),
    teaching_class_id: Optional[int] = Query(None),
    db: Session = Depends(get_db),
):
    """个人逐题明细接口（供 D6 侧栏插槽与 E1 / #24 复用，严格校验权限与同卷边界）。"""
    ctx = _teaching_ctx_for_paper(
        db,
        paper_version_id,
        academic_year_id=academic_year_id,
        teaching_class_id=teaching_class_id,
        subject=subject,
    )
    return get_student_paper_detail(
        db,
        ctx,
        paper_version_id,
        identity_id,
        teaching_class_id=teaching_class_id,
    )


@router.get("/students/{identity_id}/papers")
@domain_endpoint
def get_student_item_analysis_papers(
    identity_id: int,
    academic_year_id: Optional[int] = Query(None),
    term_id: Optional[int] = Query(None),
    subject: Optional[str] = Query(None),
    teaching_class_id: Optional[int] = Query(None),
    db: Session = Depends(get_db),
):
    """查询学生在当前教学权限范围内的历次小题分析试卷清单（供学生档案复用 E1 个人题单）。"""
    ctx = _teaching_ctx(
        db,
        academic_year_id,
        teaching_class_id,
        term_id=term_id,
        subject=(subject or "").strip() or None,
    )
    return list_student_item_analysis_papers(
        db,
        ctx,
        identity_id,
        teaching_class_id=teaching_class_id,
    )


@router.get("/papers/{paper_version_id}/loss-list-preview")
@domain_endpoint
def get_paper_loss_list_preview(
    paper_version_id: int,
    academic_year_id: Optional[int] = Query(None),
    subject: Optional[str] = Query(None),
    teaching_class_ids: Optional[str] = Query(None),
    identity_ids: Optional[str] = Query(None),
    mode: str = Query("personal_loss"),
    unit_ids: Optional[str] = Query(None),
    include_zero_loss: bool = Query(False),
    expected_revision_counter: Optional[int] = Query(None),
    db: Session = Depends(get_db),
):
    """按试卷版本预览逐人失分题清单（E1 / #24 交付 E2 / #25 布置订正使用，只供有权限教师查看）。"""
    class_ids = _parse_int_list(teaching_class_ids, "teaching_class_ids")
    parsed_identity_ids = _parse_int_list(identity_ids, "identity_ids")
    parsed_unit_ids = _parse_str_list(unit_ids)
    ctx = _teaching_ctx_for_paper(
        db,
        paper_version_id,
        academic_year_id=academic_year_id,
        subject=subject,
    )
    return preview_paper_loss_lists(
        db,
        ctx,
        paper_version_id,
        teaching_class_ids=class_ids,
        identity_ids=parsed_identity_ids,
        mode=mode,
        unit_ids=parsed_unit_ids,
        include_zero_loss=include_zero_loss,
        expected_revision_counter=expected_revision_counter,
    )


@router.get("/papers/{paper_version_id}/export")
@domain_endpoint
def export_paper_item_stats(
    paper_version_id: int,
    kind: str = Query("lecture"),
    academic_year_id: Optional[int] = Query(None),
    subject: Optional[str] = Query(None),
    teaching_class_ids: Optional[str] = Query(None),
    unit_ids: Optional[str] = Query(None),
    rate_band: Optional[str] = Query(None),
    primary_kp: Optional[str] = Query(None),
    question_type: Optional[str] = Query(None),
    scoring_mode: Optional[str] = Query(None),
    only_confirmed: bool = Query(False),
    student_query: Optional[str] = Query(None),
    student_filter: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """按当前筛选口径导出讲评清单（lecture）或学生 × 题目矩阵（matrix）CSV。"""
    if kind not in ("lecture", "matrix"):
        raise InvalidScopeParam("kind 必须为 'lecture' 或 'matrix'")
    if rate_band and rate_band not in ("low", "medium", "high", "unknown"):
        raise InvalidScopeParam("rate_band 必须为 low / medium / high / unknown")
    if scoring_mode and scoring_mode not in ("regular", "optional", "bonus", "excluded"):
        raise InvalidScopeParam("scoring_mode 必须为 regular / optional / bonus / excluded")
    if student_filter and student_filter not in ("has_loss", "has_zero", "has_excluded", "full_only"):
        raise InvalidScopeParam("student_filter 必须为 has_loss / has_zero / has_excluded / full_only")

    class_ids = _parse_int_list(teaching_class_ids, "teaching_class_ids")
    ctx = _teaching_ctx_for_paper(
        db, paper_version_id, academic_year_id=academic_year_id, subject=subject
    )
    base_stats = compute_paper_item_stats(
        db,
        ctx,
        paper_version_id,
        teaching_class_ids=class_ids,
    )
    filtered = filter_paper_stats(
        base_stats,
        unit_ids=_parse_str_list(unit_ids),
        rate_band=rate_band,
        primary_kp=primary_kp,
        question_type=question_type,
        scoring_mode=scoring_mode,
        only_confirmed=only_confirmed,
        student_query=student_query,
        student_filter=student_filter,
    )
    pv = filtered.get("paper_version") or {}
    prefix = f"{pv.get('exam_name') or '考试'}-{pv.get('paper_variant') or 'main'}-v{pv.get('version_no', 1)}"
    if kind == "lecture":
        return _csv_response(build_lecture_csv(filtered), f"{prefix}-讲评清单.csv")
    return _csv_response(build_matrix_csv(filtered), f"{prefix}-学生题目矩阵.csv")
