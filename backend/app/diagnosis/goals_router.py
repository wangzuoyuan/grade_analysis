"""B4（#11）目标线 HTTP 端点。

路由形状（与 changes_router 同款双域前缀）::

    GET  /api/v1/{homeroom|teaching}/diagnosis/goals                    范围汇总（名单+对账）
    GET  /api/v1/{homeroom|teaching}/diagnosis/goals/student            单生逐场状态（档案叠加）
    POST /api/v1/{homeroom|teaching}/diagnosis/goals                    新建（新 lineage v1）
    PUT  /api/v1/{homeroom|teaching}/diagnosis/goals/{line_id}          修改（追加新版本）
    POST /api/v1/{homeroom|teaching}/diagnosis/goals/{line_id}/enabled  停用/启用（追加版本）
    GET  /api/v1/{homeroom|teaching}/diagnosis/goals/{line_id}/history  版本历史
    POST /api/v1/{homeroom|teaching}/diagnosis/goals/{person_id}/follow-ups  转跟进

字面路径（student）先于 {line_id} 声明，避免路径参数吞掉字面段。
错误契约沿用 app.api.domain_endpoint（DomainError → {"error","detail"}）。
"""

from typing import Optional

from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.api import current_teacher_id, domain_endpoint
from app.api._queries import build_teaching_params, check_admin_class_exists
from app.api.students_mgmt import _homeroom_ctx, _teaching_ctx
from app.core.context import resolve_workspace_context
from app.db.models import get_db
from app.diagnosis.goals import (
    GoalEnabledPayload,
    GoalFollowUpRequest,
    GoalLinePayload,
    create_goal_followup,
    create_goal_line,
    goal_line_history,
    goal_line_summary,
    list_goal_lines,
    set_goal_line_enabled,
    student_goal_lines,
    update_goal_line,
)

router = APIRouter(tags=["diagnosis-goals"])


# ────────────────────────────── homeroom 域 ──────────────────────────────


def _homeroom(db: Session, academic_year_id: Optional[int], class_id: Optional[int], term_id: Optional[int]):
    if class_id is not None:
        check_admin_class_exists(db, class_id)
    return resolve_workspace_context(
        db,
        current_teacher_id(db),
        "homeroom",
        {"academic_year_id": academic_year_id, "term_id": term_id, "class_id": class_id},
    )


def _teaching(db: Session, academic_year_id: Optional[int], teaching_class_id: Optional[int],
              subject: Optional[str], term_id: Optional[int]):
    params, _subject, _ids = build_teaching_params(
        db, academic_year_id, teaching_class_id, subject, term_id
    )
    return resolve_workspace_context(db, current_teacher_id(db), "teaching", params)


@router.get("/homeroom/diagnosis/goals")
@domain_endpoint
def homeroom_goal_summary(
    academic_year_id: Optional[int] = None,
    class_id: Optional[int] = None,
    term_id: Optional[int] = None,
    db: Session = Depends(get_db),
):
    """班主任域目标线汇总：各线名单分组、计数对账与历次离线距离。"""
    return goal_line_summary(db, _homeroom(db, academic_year_id, class_id, term_id))


@router.get("/homeroom/diagnosis/goals/list")
@domain_endpoint
def homeroom_goal_list(
    include_history: bool = False,
    academic_year_id: Optional[int] = None,
    class_id: Optional[int] = None,
    term_id: Optional[int] = None,
    db: Session = Depends(get_db),
):
    """班主任域目标线列表（管理卡用；include_history 附各版本全量字段）。"""
    return list_goal_lines(
        db, _homeroom(db, academic_year_id, class_id, term_id), include_history=include_history
    )


@router.get("/homeroom/diagnosis/goals/student")
@domain_endpoint
def homeroom_student_goals(
    person_id: int,
    academic_year_id: Optional[int] = None,
    class_id: Optional[int] = None,
    term_id: Optional[int] = None,
    db: Session = Depends(get_db),
):
    """班主任域单生目标线状态（学生档案叠加用）。"""
    return student_goal_lines(
        db, _homeroom(db, academic_year_id, class_id, term_id), person_id
    )


@router.post("/homeroom/diagnosis/goals")
@domain_endpoint
def homeroom_goal_create(
    req: GoalLinePayload,
    academic_year_id: Optional[int] = None,
    class_id: Optional[int] = None,
    term_id: Optional[int] = None,
    db: Session = Depends(get_db),
):
    """新建目标线（版本 1）。"""
    return create_goal_line(db, _homeroom(db, academic_year_id, class_id, term_id), req)


@router.put("/homeroom/diagnosis/goals/{line_id}")
@domain_endpoint
def homeroom_goal_update(
    line_id: int,
    req: GoalLinePayload,
    academic_year_id: Optional[int] = None,
    class_id: Optional[int] = None,
    term_id: Optional[int] = None,
    db: Session = Depends(get_db),
):
    """修改目标线：追加新版本，旧版本保留（历史复查可追溯）。"""
    return update_goal_line(db, _homeroom(db, academic_year_id, class_id, term_id), line_id, req)


@router.post("/homeroom/diagnosis/goals/{line_id}/enabled")
@domain_endpoint
def homeroom_goal_enabled(
    line_id: int,
    req: GoalEnabledPayload,
    academic_year_id: Optional[int] = None,
    class_id: Optional[int] = None,
    term_id: Optional[int] = None,
    db: Session = Depends(get_db),
):
    """停用/启用：追加仅翻转 enabled 的新版本，停用后不再产生临界标签。"""
    return set_goal_line_enabled(
        db, _homeroom(db, academic_year_id, class_id, term_id), line_id, req.enabled
    )


@router.get("/homeroom/diagnosis/goals/{line_id}/history")
@domain_endpoint
def homeroom_goal_history(
    line_id: int,
    academic_year_id: Optional[int] = None,
    class_id: Optional[int] = None,
    term_id: Optional[int] = None,
    db: Session = Depends(get_db),
):
    """目标线版本历史（复查可追溯原版本）。"""
    return goal_line_history(db, _homeroom(db, academic_year_id, class_id, term_id), line_id)


@router.post("/homeroom/diagnosis/goals/{person_id}/follow-ups")
@domain_endpoint
def homeroom_goal_followup(
    person_id: int,
    req: GoalFollowUpRequest,
    academic_year_id: Optional[int] = None,
    class_id: Optional[int] = None,
    term_id: Optional[int] = None,
    db: Session = Depends(get_db),
):
    """把名单中的学生转为跟进（写前重读成员 + BEGIN IMMEDIATE 防重复）。"""
    db.rollback()
    db.execute(text("BEGIN IMMEDIATE"))
    ctx = _homeroom(db, academic_year_id, class_id, term_id)
    return create_goal_followup(db, ctx, person_id, req)


# ────────────────────────────── teaching 域 ──────────────────────────────


@router.get("/teaching/diagnosis/goals")
@domain_endpoint
def teaching_goal_summary(
    academic_year_id: Optional[int] = None,
    teaching_class_id: Optional[int] = None,
    subject: Optional[str] = None,
    term_id: Optional[int] = None,
    db: Session = Depends(get_db),
):
    """教学域目标线汇总（仅任教学科口径；subject 透传 build_teaching_params）。"""
    return goal_line_summary(db, _teaching(db, academic_year_id, teaching_class_id, subject, term_id))


@router.get("/teaching/diagnosis/goals/list")
@domain_endpoint
def teaching_goal_list(
    include_history: bool = False,
    academic_year_id: Optional[int] = None,
    teaching_class_id: Optional[int] = None,
    subject: Optional[str] = None,
    term_id: Optional[int] = None,
    db: Session = Depends(get_db),
):
    """教学域目标线列表（管理卡用；include_history 附各版本全量字段）。"""
    return list_goal_lines(
        db, _teaching(db, academic_year_id, teaching_class_id, subject, term_id),
        include_history=include_history,
    )


@router.get("/teaching/diagnosis/goals/student")
@domain_endpoint
def teaching_student_goals(
    person_id: int,
    academic_year_id: Optional[int] = None,
    teaching_class_id: Optional[int] = None,
    subject: Optional[str] = None,
    term_id: Optional[int] = None,
    db: Session = Depends(get_db),
):
    """教学域单生目标线状态（学生档案叠加用）。"""
    return student_goal_lines(
        db, _teaching(db, academic_year_id, teaching_class_id, subject, term_id), person_id
    )


@router.post("/teaching/diagnosis/goals")
@domain_endpoint
def teaching_goal_create(
    req: GoalLinePayload,
    academic_year_id: Optional[int] = None,
    teaching_class_id: Optional[int] = None,
    subject: Optional[str] = None,
    term_id: Optional[int] = None,
    db: Session = Depends(get_db),
):
    """新建目标线（版本 1；科目固定为当前任教学科）。"""
    return create_goal_line(db, _teaching(db, academic_year_id, teaching_class_id, subject, term_id), req)


@router.put("/teaching/diagnosis/goals/{line_id}")
@domain_endpoint
def teaching_goal_update(
    line_id: int,
    req: GoalLinePayload,
    academic_year_id: Optional[int] = None,
    teaching_class_id: Optional[int] = None,
    subject: Optional[str] = None,
    term_id: Optional[int] = None,
    db: Session = Depends(get_db),
):
    """修改目标线：追加新版本，旧版本保留（历史复查可追溯）。"""
    return update_goal_line(
        db, _teaching(db, academic_year_id, teaching_class_id, subject, term_id), line_id, req
    )


@router.post("/teaching/diagnosis/goals/{line_id}/enabled")
@domain_endpoint
def teaching_goal_enabled(
    line_id: int,
    req: GoalEnabledPayload,
    academic_year_id: Optional[int] = None,
    teaching_class_id: Optional[int] = None,
    subject: Optional[str] = None,
    term_id: Optional[int] = None,
    db: Session = Depends(get_db),
):
    """停用/启用：追加仅翻转 enabled 的新版本，停用后不再产生临界标签。"""
    return set_goal_line_enabled(
        db, _teaching(db, academic_year_id, teaching_class_id, subject, term_id), line_id, req.enabled
    )


@router.get("/teaching/diagnosis/goals/{line_id}/history")
@domain_endpoint
def teaching_goal_history(
    line_id: int,
    academic_year_id: Optional[int] = None,
    teaching_class_id: Optional[int] = None,
    subject: Optional[str] = None,
    term_id: Optional[int] = None,
    db: Session = Depends(get_db),
):
    """目标线版本历史（复查可追溯原版本）。"""
    return goal_line_history(
        db, _teaching(db, academic_year_id, teaching_class_id, subject, term_id), line_id
    )


@router.post("/teaching/diagnosis/goals/{person_id}/follow-ups")
@domain_endpoint
def teaching_goal_followup(
    person_id: int,
    req: GoalFollowUpRequest,
    academic_year_id: Optional[int] = None,
    teaching_class_id: Optional[int] = None,
    subject: Optional[str] = None,
    term_id: Optional[int] = None,
    db: Session = Depends(get_db),
):
    """把名单中的学生转为跟进（写前重读成员 + BEGIN IMMEDIATE 防重复）。"""
    db.rollback()
    db.execute(text("BEGIN IMMEDIATE"))
    ctx = _teaching(db, academic_year_id, teaching_class_id, subject, term_id)
    return create_goal_followup(db, ctx, person_id, req)
