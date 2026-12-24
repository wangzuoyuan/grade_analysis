"""P2-C3 诊断版学生报告端点（契约 docs/diagnosis-roadmap/p2-contracts.md §4）。

路由形状::

    GET /api/v1/homeroom/diagnosis/report?person_id=&academic_year_id=&exam_name=
    GET /api/v1/teaching/diagnosis/report?person_id=&academic_year_id=&exam_name=

- 报告全部内容在 ``app.diagnosis.report.student_report`` 生成（B1/B2 同源，
  三层分节标注 + 1–3 条建议）；本路由只做作用域解析与转发，绝不内嵌
  第二套口径。
- 作用域与既有 v1 路由同源：homeroom 走 resolve_workspace_context
  （class_id 缺省教师绑定班，显式非绑定班 404）；teaching 走
  build_teaching_params（仅任教学科，绝不跨域取数）。person 不在当期
  名册 → 404 resource_out_of_scope；exam_name 在该生可读事实中不存在
  → 422 invalid_scope_param。
- 教师对建议的编辑只存在于前端本地（不入库），本路由无任何写入端点。
"""

from typing import Literal, Optional

from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from app.api import current_teacher_id, domain_endpoint
from app.api._queries import build_teaching_params, check_admin_class_exists
from app.api.students_mgmt import _homeroom_ctx, _teaching_ctx
from app.core.context import resolve_workspace_context
from app.db.models import get_db
from app.diagnosis.action import attention_queue
from app.diagnosis.interventions import query_follow_ups
from app.diagnosis.report import ParentReport, parent_report, require_report_member, student_report

router = APIRouter(tags=["diagnosis-report"])


@router.get("/homeroom/diagnosis/report")
@domain_endpoint
def homeroom_diagnosis_report(
    person_id: int,
    academic_year_id: Optional[int] = None,
    exam_name: Optional[str] = None,
    class_id: Optional[int] = None,
    term_id: Optional[int] = None,
    db: Session = Depends(get_db),
) -> dict:
    """班主任域诊断版学生报告（本班全科+总分口径，绝不跨域取数）。"""
    teacher_id = current_teacher_id(db)
    if class_id is not None:
        check_admin_class_exists(db, class_id)
    ctx = resolve_workspace_context(
        db,
        teacher_id,
        "homeroom",
        {"academic_year_id": academic_year_id, "term_id": term_id, "class_id": class_id},
    )
    return student_report(db, ctx, person_id, ctx.academic_year_id, exam_name)


@router.get("/teaching/diagnosis/report")
@domain_endpoint
def teaching_diagnosis_report(
    person_id: int,
    academic_year_id: Optional[int] = None,
    exam_name: Optional[str] = None,
    teaching_class_id: Optional[int] = None,
    term_id: Optional[int] = None,
    subject: Optional[str] = None,
    db: Session = Depends(get_db),
) -> dict:
    """教学域诊断版学生报告（仅任教学科口径；总体类指标缺失时如实输出）。"""
    teacher_id = current_teacher_id(db)
    params, _subject, _class_ids = build_teaching_params(
        db, academic_year_id, teaching_class_id, subject, term_id
    )
    ctx = resolve_workspace_context(db, teacher_id, "teaching", params)
    return student_report(db, ctx, person_id, ctx.academic_year_id, exam_name)


def _profile_report_context(
    db: Session, mode: Literal["homeroom", "teaching"], academic_year_id: int | None,
    term_id: int | None, class_id: int | None, teaching_class_id: int | None,
    subject: str | None,
):
    if mode == "homeroom":
        if class_id is not None:
            check_admin_class_exists(db, class_id)
        return _homeroom_ctx(db, academic_year_id, class_id, term_id)
    return _teaching_ctx(db, academic_year_id, teaching_class_id, term_id, subject)


@router.get("/{mode}/diagnosis/parent-report", response_model=ParentReport)
@domain_endpoint
def student_parent_report(
    response: Response,
    mode: Literal["homeroom", "teaching"],
    person_id: int,
    academic_year_id: int | None = None,
    term_id: int | None = None,
    class_id: int | None = None,
    teaching_class_id: int | None = None,
    subject: str | None = None,
    db: Session = Depends(get_db),
) -> ParentReport:
    """沿用工作台权限的家长预览，只返回服务端允许公开的个人字段。"""
    ctx = _profile_report_context(
        db, mode, academic_year_id, term_id, class_id, teaching_class_id, subject
    )
    response.headers["Cache-Control"] = "private, no-store"
    return parent_report(db, ctx, person_id)


@router.get("/{mode}/diagnosis/profile-attention")
@domain_endpoint
def student_profile_attention(
    response: Response,
    mode: Literal["homeroom", "teaching"],
    person_id: int,
    academic_year_id: int | None = None,
    term_id: int | None = None,
    class_id: int | None = None,
    teaching_class_id: int | None = None,
    subject: str | None = None,
    exam_key: str | None = None,
    db: Session = Depends(get_db),
) -> dict:
    """复用 B3 队列依据和复查口径，档案只取所选学生一行。"""
    ctx = _profile_report_context(
        db, mode, academic_year_id, term_id, class_id, teaching_class_id, subject
    )
    require_report_member(ctx, person_id)
    response.headers["Cache-Control"] = "private, no-store"
    follow_ups = query_follow_ups(db, ctx)
    queue = attention_queue(
        db, ctx, ctx.academic_year_id, exam_key=exam_key, _unified_follow_ups=follow_ups
    )
    item = next((row for row in queue["items"] if row["person_id"] == person_id), None)
    latest = max(
        (row for row in follow_ups["records"]
         if row["person_id"] == person_id and (row["measures"] or row["follow_up"])),
        key=lambda row: (row["start_date"], row["id"]),
        default=None,
    )
    return {
        "anchor_exam": queue["anchor_exam"],
        "sources": item["sources"] if item else [],
        "follow_up_summary": item["follow_up_summary"] if item else None,
        "next_step": item["next_step"] if item else None,
        "last_measure": (
            {"text": latest["measures"] or latest["follow_up"], "date": latest["start_date"]}
            if latest else None
        ),
    }
