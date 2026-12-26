"""P1 /api/v1 路由层。

由集成者在 ``app.main`` 挂载::

    from app.api import create_api_router
    app.include_router(create_api_router())

错误契约（docs/contracts/p1-api.md §0）：业务错误统一
``{"error": "<code>", "detail": ...}``；DomainError 由各路由函数经
``domain_endpoint`` 装饰器统一转 JSONResponse，FastAPI 不支持 router 级
exception_handler，故用装饰器封装（不能改 main.py 全局注册）。
"""

import functools
import inspect
from typing import Callable, TypeVar

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.core.errors import DomainError

T = TypeVar("T")


def domain_endpoint(func: Callable[..., T]) -> Callable[..., T]:
    """把 DomainError 转成契约错误 JSON 的轻量装饰器。

    DomainError.to_http() 返回 ``(status_code, payload)``；payload 形如
    ``{"error": code, "detail": ...}``。路由函数内正常 return 的值仍走
    FastAPI 的 response_model 校验/过滤。async 端点（multipart 外壳等）
    的异常在 await 时才抛出，必须同样包裹，否则绕过统一错误处理变 500。
    """

    if inspect.iscoroutinefunction(func):
        @functools.wraps(func)
        async def awrapper(*args, **kwargs):
            try:
                return await func(*args, **kwargs)
            except DomainError as exc:
                status_code, payload = exc.to_http()
                return JSONResponse(payload, status_code=status_code)
        return awrapper

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except DomainError as exc:
            status_code, payload = exc.to_http()
            return JSONResponse(payload, status_code=status_code)

    return wrapper


def current_teacher_id(db: Session) -> int:
    """单教师应用：取（必要时延迟创建，与 /api/teacher 行为一致）首位教师。

    工作台是否"已配置"由教师绑定/教学班数据决定，由
    resolve_workspace_context 判定；这里只保证 teacher_id 存在。
    """
    from app.db.models import Teacher

    teacher = db.query(Teacher).first()
    if teacher is None:
        teacher = Teacher()
        db.add(teacher)
        db.commit()
        db.refresh(teacher)
    return teacher.id


def create_api_router() -> APIRouter:
    """构建 /api/v1 总路由（前缀唯一来源）。

    students_mgmt / homework 是集成者预建的 P4/P5 骨架（空路由），
    由对应子代理填充实现；挂载点统一在此维护，避免并行改本文件。
    """
    from app.api import analysis as analysis_module
    from app.api import teaching_platform
    from app.api import exam_management
    from app.api import teaching_class_management
    from app.diagnosis import attention_router
    from app.api import chat as chat_module
    from app.api import ai_models  # C3 #16：AI 模型连接管理与按用途选取（仅追加本行 include）
    from app.api import homework as homework_module
    from app.api import imports as imports_module
    from app.api import scores, shared, students, students_mgmt
    from app.diagnosis import router as diagnosis_router_module
    from app.diagnosis import changes_router  # P1-B3 变化分解
    from app.diagnosis import types_router  # P1-B2 类型引擎（仅追加本行 include）
    from app.diagnosis import correlation_router  # P2-C1 作业×成绩相关性（仅追加本行 include）
    from app.diagnosis import action_router  # P2-C2 行动首页（仅追加本行 include）
    from app.diagnosis import report_router  # P2-C3 诊断版学生报告（仅追加本行 include）
    from app.diagnosis import review_router  # P2-C4 干预复查对照（仅追加本行 include）
    from app.diagnosis import research_router  # P3-D1 教研统计（仅追加本行 include）
    from app.diagnosis import goals_router  # B4 目标线（#11，仅追加本行 include）
    from app.diagnosis import feedback_router  # B6 预警有效性反馈（#13，仅追加本行 include）
    from app.api import item_analysis  # D2 小题分动态导入与按卷存储（#18）
    from app.api import item_confirmation  # D3 题目核对确认/修订（#19）
    from app.api import paper_channel  # D4 外部 AI 通道（#20，仅追加本行 include）
    from app.api import paper_inapp  # D5 系统内解析（#21，仅追加本行 include）
    from app.api import item_stats  # D6 本地小题得分率统计、讲评表与矩阵（#22，仅追加本行 include）
    from app.api import kp_tracking  # D7 跨考试知识点追踪与标准目录（#23，仅追加本行 include）
    from app.api import homework_kp_links  # E3 考后按需关联作业与知识点（#26，仅追加本行 include）

    router = APIRouter(prefix="/api/v1")
    router.include_router(shared.router)
    router.include_router(students.router)
    router.include_router(scores.router)
    router.include_router(imports_module.router)
    router.include_router(analysis_module.router)
    router.include_router(teaching_platform.router)
    router.include_router(exam_management.router)
    router.include_router(teaching_class_management.router)
    router.include_router(attention_router.router)
    router.include_router(students_mgmt.router)
    router.include_router(homework_module.router)
    router.include_router(chat_module.router)
    router.include_router(ai_models.router)
    router.include_router(diagnosis_router_module.router)
    router.include_router(changes_router.router)
    router.include_router(types_router.router)
    router.include_router(correlation_router.router)
    router.include_router(action_router.router)
    router.include_router(report_router.router)
    router.include_router(review_router.router)
    router.include_router(research_router.router)
    router.include_router(goals_router.router)
    router.include_router(feedback_router.router)
    router.include_router(item_analysis.router)
    router.include_router(item_confirmation.router)
    router.include_router(paper_channel.router)
    router.include_router(paper_inapp.router)
    router.include_router(item_stats.router)
    router.include_router(kp_tracking.router)
    router.include_router(homework_kp_links.router)
    return router
