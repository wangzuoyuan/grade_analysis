"""/api/v1 作业批次生命周期（P5，契约 docs/contracts/p5-homework.md）。

本模块骨架由集成者预建（含挂载），P5-BE 子代理在此填充实现：
- §1 录入 preview/confirm（full/names/detailed 三模式 + 全交展开 + 例外）
- §1.3 编辑/撤销（revision 乐观锁 + 撤销冲突）
- §2 读取/看板（含 rate_unavailable 标注）
- §3 预警时间轴（事件口径 streak，默认已交打断）
- §4 相关性（Pearson 两域口径）
- §5 学期管理（ws_homework_semester）

核心语义（契约 §0，违反即返工）：
- #14（2026-12-24）起作业按**内容**录入（content，可空长文本）：同日同科
  多份作业 = 多个 assignment（不同 batch_token，用批次 ID 区别），绝不合并；
  作业种类（homework_type）废弃——请求里作 content 的兼容别名，历史批次的
  旧分类仅在缺 content 时作历史说明（_effective_content 统一读取口径），
  面向教师的种类选择、自动分类与按种类筛选统计一律取消。
- 应交分母 = assignment.expected_members_json 确认时快照，不是当天人数；
  快照为空 → rate 为 null 且 rate_unavailable=true，绝不推断其余全交。
- 采用例外登记：应交名单中没有缺交/请假记录的人默认已交；旧 unknown
  兼容读取为已交，不再作为面向老师的业务状态。
- 双向共享：assignment 归属一域（data_domain + class_ref_id），对侧经
  active link + 有效期 + LinkedStudent 交集 + share_categories 含
  current_subject_homework 才可读/写同一事实；跨域读一律经投影映射
  person_id（复用 _queries 的 eligible_linked_pairs 门），绝不绕过门自写
  SQL 读对侧；其他教学班（如 T8）永不可见。
- v2（G01/G02/G03，契约 §0）：跨域共享按 assignment.assigned_date 逐批次
  过事件时点门（link 事件时点有效期 + share_history_from 下限 + 双侧成员
  覆盖 assigned_date 的交集），查询时点有效不等于历史批次放行；跨域可写
  集 = 事件时点授权成员 ∩ 批次 expected_members_json 快照；跨域撤销只作
  用于共享成员事实，整批撤销仅源域可发起。
- 全部写路径两段式（preview token → confirm，R4 语义）+ 单事务；同
  token 重试幂等返回既有结果；绝不物理删 assignment/submission 行。
"""

import json
import math
import secrets
from datetime import date, datetime, timedelta
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api import _queries as q
from app.api import current_teacher_id, domain_endpoint
from app.api import exam_events as events
from app.api.homework_schemas import (
    HomeworkAssignmentDetail,
    HomeworkAssignmentListResponse,
    HomeworkAssignmentListItem,
    HomeworkConfirmRequest,
    HomeworkConfirmResponse,
    HomeworkCorrectionConfirmRequest,
    HomeworkCorrectionItemsPatchRequest,
    HomeworkCorrectionPreviewRequest,
    HomeworkCorrectionSyncConfirmRequest,
    HomeworkCorrelationPair,
    HomeworkCorrelationResponse,
    CurrentSemesterResponse,
    HomeworkDashboardGroup,
    HomeworkDashboardResponse,
    HomeworkDeleteResponse,
    HomeworkExistingBatch,
    HomeworkConflictBatch,
    HomeworkConflictBrief,
    HomeworkConflictDay,
    HomeworkPatchRequest,
    HomeworkPatchResponse,
    HomeworkPersonBrief,
    HomeworkPreviewAssignment,
    HomeworkPreviewRequest,
    HomeworkPreviewResponse,
    HomeworkRecentMissing,
    HomeworkRemovedCorrectionStudent,
    HomeworkSemesterCurrentResponse,
    HomeworkSemesterEntry,
    HomeworkSemesterRestoreResponse,
    HomeworkSemestersResponse,
    HomeworkStatsExclusionEntry,
    HomeworkStatsExclusionResponse,
    HomeworkStatsExclusionSetRequest,
    HomeworkStudentEvent,
    HomeworkStudentResponse,
    HomeworkStudentStreaks,
    HomeworkSubmissionBrief,
    HomeworkSubmissionOut,
    HomeworkWindowStats,
    HomeworkWarningStudent,
    HomeworkAuxWarningStudent,
    HomeworkWarningsResponse,
    HomeworkWarningDismissRequest,
    HomeworkWarningDismissResponse,
    SemesterCreateRequest,
    SemesterUpdateRequest,
)
from app.api.shared import _load_preview_batch
from app.api.students import _metadata
from app.core.context import VALID_MODES, WorkspaceContext, resolve_workspace_context
from app.core.errors import (
    DomainError,
    InvalidScopeParam,
    LinkVersionConflict,
    ResourceOutOfScope,
    WorkspaceNotConfigured,
)
from app.db.models import get_db
from app.db.workspace_models import (
    AcademicYear,
    AdministrativeClass,
    Enrollment,
    HomeworkAssignment,
    HomeworkStatsExclusion,
    HomeworkSubmission,
    HomeroomTeachingLink,
    ImportBatch,
    TeachingClass,
    TeachingClassMember,
    WsHomeworkCorrectionItem,
    WsHomeworkCorrectionRevision,
    WsPaperVersion,
    WsStudentNote,
    WsHomeworkSemester,
)
from app.homework import correction as corr_svc
from app.homework.correction import is_post_exam_correction_for  # noqa: F401

router = APIRouter(tags=["homework"])

# 数据库仍兼容历史 unknown；所有业务读取会把它归一为 submitted。
_VALID_STATUSES = ("submitted", "missing", "excused", "unknown")
_PUBLIC_STATUSES = ("submitted", "missing", "excused")
_VALID_INPUT_KINDS = ("full", "names", "detailed", "submitted_only")
_ATTENDANCE_WORDS = ("没来", "迟到", "早退", "旷课", "缺课", "缺席")
_FORGOT_WORDS = ("忘带", "没带", "未带")
_NEGATIVE_EVALUATIONS = (
    "不合格", "不认真", "马虎", "潦草", "敷衍", "不工整", "退步",
    "差劲", "作业乱", "作业没做", "错误率高",
)
# 单字「差」不做子串匹配（"误差分析""差错订正"等作业名含差字）：
# 仅整段就是「差」，或「差」后紧跟冒号/逗号（全角或半角）引出细节时
# 才认定为负面评价；「差距很大」「差错订正，…」等差字藏词内的不算。
_POOR_MARKERS = ("差：", "差:", "差，", "差,")
# 撤销冲突判定的时间容差：同事务内 confirm 写入的行 updated_at 会比
# assignment.created_at 晚微小量，不视为"后续编辑"；真正的编辑另由
# submission.revision > 1 精确刻画。
_REVOKE_EDIT_TOLERANCE = timedelta(seconds=1)
DEFAULT_TOTAL_TYPE = "主三门"


# ────────────────────────────── 通用小工具 ──────────────────────────────


def _parse_date(value: Optional[str], name: str, required: bool = False) -> Optional[date]:
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise InvalidScopeParam(f"{name} is required", details={"param": name})
        return None
    try:
        return date.fromisoformat(value.strip())
    except ValueError as exc:
        raise InvalidScopeParam(
            f"{name} must be an ISO date (YYYY-MM-DD)", details={"param": name}
        ) from exc


def _non_empty(value: Optional[str], name: str) -> str:
    text = (value or "").strip()
    if not text:
        raise InvalidScopeParam(
            f"{name} must be a non-empty string", details={"param": name}
        )
    return text


def _effective_content(a) -> str:
    """批次内容统一读取口径（#14，2026-12-24）：新 content 字段优先；
    缺 content 的历史批次回退旧 homework_type 列——旧分类仅在缺少内容时
    作历史说明。返回 strip 后文本（可为空串 = 无内容批次）。响应里
    homework_type 字段恒取本值（兼容旧客户端），筛选参数同样按它匹配。"""
    return ((getattr(a, "content", None) or "") or (a.homework_type or "")).strip()


def _content_of_request(req_content: Optional[str], legacy_type: Optional[str]) -> Optional[str]:
    """请求内容解析：content 优先，homework_type 为废弃别名；都缺/全空白
    → None（无内容批次合法，班主任侧常只登记收交）。"""
    text = (req_content if req_content is not None else legacy_type) or ""
    text = text.strip()
    return text or None


def _parse_expected_ids(raw: str) -> List[int]:
    """expected_members_json → 发起域 person_id 列表。兼容 R10 时期的
    裸数组与可能的对象封装（{"person_ids": [...]}）。"""
    try:
        data = json.loads(raw or "[]")
    except ValueError:
        return []
    if isinstance(data, dict):
        data = data.get("person_ids") or []
    if not isinstance(data, list):
        return []
    return [int(pid) for pid in data]


def _min_rank_desc(values_by_key: Dict[int, float]) -> Dict[int, int]:
    """同分同名次（min-rank，1,2,2,4）：名次 = 1 + 严格更高值人数。
    与 analysis 的 _rank_map 同规则但独立实现（任务书要求不 import，
    避免跨模块耦合）；值越大名次越小（分数/总分的自然口径）。"""
    vals = list(values_by_key.values())
    return {
        key: 1 + sum(1 for other in vals if other > value)
        for key, value in values_by_key.items()
    }


def _pearson(xs: List[float], ys: List[float]) -> Optional[float]:
    """样本 Pearson 相关系数；零方差 → None（调用方转 caveat）。"""
    n = len(xs)
    if n < 2:
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    vx = sum((x - mx) ** 2 for x in xs)
    vy = sum((y - my) ** 2 for y in ys)
    if vx == 0 or vy == 0:
        return None
    return cov / math.sqrt(vx * vy)


def _streaks_of(statuses: Sequence[str]) -> Tuple[Optional[int], str, int]:
    """按 assigned_date 升序的事件状态序列 → (current_missing_streak,
    streak_basis, longest_missing_streak)。

    - current：从最新事件往前数连续 missing，遇 submitted 停；
      excused 跳过（既不计缺交，也不打断）。
    - longest：excused 跳过，submitted 中断连续段。历史 unknown 在进入
      本函数前已按新的例外登记口径归一为 submitted。"""
    current: Optional[int] = 0
    basis = "events"
    for status in reversed(list(statuses)):
        if status == "missing":
            current = (current or 0) + 1
        elif status in ("attendance", "excused"):
            continue
        else:  # submitted 打断
            break
    longest = 0
    run = 0
    for status in statuses:
        if status == "missing":
            run += 1
            longest = max(longest, run)
        elif status in ("attendance", "excused"):
            continue
        else:
            run = 0
    return current, basis, longest


def _attendance_of(evaluation: Optional[str]) -> Optional[str]:
    """出勤与作业收交正交：保留老师原始表述，不借此推断已交/缺交。"""
    text = (evaluation or "").strip()
    if not text:
        return None
    for part in text.split("｜"):
        if any(word in part for word in _ATTENDANCE_WORDS):
            return part.strip()
    return None


def _forgot_of(evaluation: Optional[str]) -> Optional[str]:
    """从作业行中识别明确的忘带记录；普通谈话备注不走此入口。"""
    text = (evaluation or "").strip()
    if text and any(word in text for word in _FORGOT_WORDS):
        return text
    return None


def _special_note_of(evaluation: Optional[str]) -> Optional[str]:
    """提取忘带等特殊情况事实，避免塞入质量评价列。"""
    text = (evaluation or "").strip()
    if not text:
        return None
    for part in text.split("｜"):
        part_clean = part.strip()
        if any(word in part_clean for word in _FORGOT_WORDS):
            return part_clean
    return None


def _sync_forgot_note(
    db: Session,
    assignment: HomeworkAssignment,
    person_id: int,
    evaluation: Optional[str],
) -> None:
    """把日常作业录入中的忘带与迟到/没来出勤异常同步为可追溯的独立预警事实。
    清除作业行上的忘带时保留一条已清除标记，避免物理删除审计事实。
    """
    source = f"homework:{assignment.id}"
    note = (
        db.query(WsStudentNote)
        .filter(
            WsStudentNote.data_domain == assignment.data_domain,
            WsStudentNote.person_id == person_id,
            WsStudentNote.source == source,
        )
        .one_or_none()
    )
    forgot = _forgot_of(evaluation)
    att = _attendance_of(evaluation)
    tag = None
    if forgot:
        tag = f"[忘带] {forgot}"
    elif att:
        tag = f"[{att}] {assignment.subject}"

    if tag:
        if note is None:
            db.add(WsStudentNote(
                data_domain=assignment.data_domain,
                person_id=person_id,
                date=assignment.assigned_date,
                category="其他",
                content=tag,
                source=source,
            ))
        else:
            note.date = assignment.assigned_date
            note.content = tag
    elif note is not None:
        note.content = "[作业记录已清除]"


def _is_pure_missing(submission: HomeworkSubmission) -> bool:
    """是否计入连续缺交统计：只有纯缺交才计入连续缺交。
    迟到、没来等出勤异常与忘带/没带，均不计入连续缺交统计。
    """
    if _effective_status(submission) != "missing":
        return False
    if _attendance_of(submission.evaluation):
        return False
    if _forgot_of(submission.evaluation):
        return False
    return True


def _streak_status(submission: HomeworkSubmission) -> str:
    """为 _streaks_of 映射状态：迟到/没来/忘带映射为 'attendance' 跳过（不累加，不打断）。"""
    eff = _effective_status(submission)
    if eff == "missing":
        if _attendance_of(submission.evaluation) or _forgot_of(submission.evaluation):
            return "attendance"
        return "missing"
    return eff


# 连续缺交统一按天口径（预警端点与画像端点共用，单一实现）：
# - 连缺线：班主任 = 学科维（2026-10-24 起跨域合并——同一学科班主任班与
#   关联教学班的批次合成一条线，events 与批次轴取并集）；教学 = 单线
#   （不分作业种类、不分域）。合并前两域各算各的「两本账」，学生走班
#   全交仍背着行政班的连缺；轴 = 合并线范围内全部批次的 assigned_date
#   全集，保持按班分界，B 班的收交日不得重置 A 班学生的连击。
# - 天判定：任一行 missing → 该天计 1（同日多种作业缺只算 1 天）；否则任一行
#   submitted（含合成的默认已交）→ 清零停止；当天只有 attendance/excused → 跳过；
#   当天该生无任何行：当天批次全部是 legacy（无应交快照）→ 跳过（无法核实），
#   否则（有新批次）→ 默认已交、清零停止。
# - 跨域冲突（2026-10-24 引入、2026-10-25 收紧配对口径）：同一天、**同作业
#   种类**跨域一侧 missing、另一侧 submitted 才算两本账打架（同一份作业两边
#   记岔了）→ 该天按已交处理（打断连缺），日期收进 conflicts 返回供展示
#   「两侧登记不一致，请核实」；种类只在一侧存在 = 同日两份不同作业（如
#   班主任侧《日常作业》+ 教学侧《周末卷订正》，同日两份作业的真实案例（匿名）），缺交照实
#   计数、不判冲突（录入阻断同步只拦同种类）。当天既有冲突对又有未被解释
#   的真实缺交 → 按缺交处理、不列冲突日（真实缺交优先如实计数；冲突对两行
#   保留在明细中人工核对）。同域内同天混合（卷一已交+卷二缺交）不算冲突，
#   维持 missing。
LineKey = Tuple[str, int, Optional[str]]


def _day_conflict_pair(
    rows: Dict[Tuple[str, str], List[str]],
) -> Tuple[bool, bool]:
    """一天内按（域, 批次内容）分组的状态表 → (是否有跨域冲突对,
    是否有未被冲突对解释的真实缺交)。

    #14（2026-12-24）起配对键 = **批次内容**（_effective_content，缺内容
    与旧种类批次各自归一）：只有**同内容**跨域一侧 missing、另一侧
    submitted 才是两本账打架（同一份作业两边记岔了）；内容不同 = 同日
    两份不同作业，其缺交是真实缺交（原按作业种类配对，种类字段废弃后
    语义平移到内容）。两侧都无内容也视为同一份作业候选（与 v1.2 域级
    配对口径一致，冲突日仅提示人工核实、缺交不进计数）。_day_merged_statuses
    与 _legacy_homeroom_streak 共用，单一实现。"""
    has_pair = False
    has_unexplained = False
    for (domain, content_key), sts in rows.items():
        if "missing" not in sts:
            continue
        counterpart = any(
            "submitted" in other_sts
            for (other_domain, other_content), other_sts in rows.items()
            if other_domain != domain and other_content == content_key
        )
        if counterpart:
            has_pair = True
        else:
            has_unexplained = True
    return has_pair, has_unexplained


def _day_merged_statuses(
    rows_by_date: Dict[date, Dict[Tuple[str, str], List[str]]],
    day_is_legacy: Dict[date, List[bool]],
) -> Tuple[List[str], List[date]]:
    """把某条连缺线内该生的逐行状态按 assigned_date 合并成天状态序列
    （喂给 _streaks_of；跳过的天不出现 = 既不累加也不打断）。

    rows_by_date 按（域, 批次内容）分组：{date: {(data_domain, content_key):
    [状态]}}，供跨域冲突判定——同内容一侧 missing + 另一侧 submitted → 全部
    缺交都被冲突对解释时该天记已交并列入 conflict_days；仍有未被解释的缺交
    （同日另一份作业真缺）→ 该天记 missing、不列冲突日。"""
    statuses: List[str] = []
    conflict_days: List[date] = []
    for day in sorted(day_is_legacy):
        rows = rows_by_date.get(day) or {}
        if not rows:
            if day_is_legacy[day] and all(day_is_legacy[day]):
                continue  # 当天只有 legacy 批次，无法核实，跳过
            statuses.append("submitted")  # 有新批次而无例外行 → 默认已交
            continue
        flat = [status for sts in rows.values() for status in sts]
        if "missing" in flat:
            # 2026-10-25 起（域, 内容）配对（#14 前按种类）：全部缺交都被同
            # 内容跨域已交解释 → 两本账打架，按已交处理交给人工核实；仍有
            # 未被解释的缺交（同日另一份作业真缺）→ 按缺交如实计数
            has_pair, has_unexplained = _day_conflict_pair(rows)
            if has_unexplained:
                statuses.append("missing")
            else:
                statuses.append("submitted")
                if has_pair:
                    conflict_days.append(day)
        elif "submitted" in flat:
            statuses.append("submitted")
    return statuses, conflict_days


def _streak_line_of(
    line_events: Sequence[Tuple[HomeworkAssignment, HomeworkSubmission]],
    line_axis: Sequence[HomeworkAssignment],
    legacy_ids: Set[int],
) -> Tuple[int, str, int, List[date]]:
    """一条连缺线的按天 (current, basis, longest, conflict_days)。basis 恒
    'events'（按天序列走 _streaks_of；legacy 日期轴另有 _legacy_homeroom_streak）。"""
    rows_by_date: Dict[date, Dict[Tuple[str, str], List[str]]] = {}
    for a, s in line_events:
        rows_by_date.setdefault(a.assigned_date, {}).setdefault(
            (a.data_domain, _effective_content(a)), []
        ).append(_streak_status(s))
    day_is_legacy: Dict[date, List[bool]] = {}
    for a in line_axis:
        day_is_legacy.setdefault(a.assigned_date, []).append(a.id in legacy_ids)
    statuses, conflict_days = _day_merged_statuses(rows_by_date, day_is_legacy)
    current, basis, longest = _streaks_of(statuses)
    return current, basis, longest, conflict_days


def _legacy_homeroom_streak(
    line_events: Sequence[Tuple[HomeworkAssignment, HomeworkSubmission]],
    line_axis: Sequence[HomeworkAssignment],
) -> Tuple[int, str, List[date]]:
    """旧班主任迁移数据（仅缺交历史、无应交快照）按学科班的日期轴连缺：
    该生日无缺交（含全交台账日、migration-only 日）即结束连续段，但保留
    已从最新日数出的连缺值。返回 (current, basis='legacy_events',
    conflict_days)——2026-10-24 跨域合并后轴含教学域批次：同日**同种类**
    一侧缺、另一侧交 = 冲突日，按已交处理（break）并单列日期（与
    _day_merged_statuses 同口径，配对逻辑共用 _day_conflict_pair；不同种类
    = 两份不同作业，缺交照实计数）；legacy 轴只算 current，longest 恒 0
    不变。"""
    own_by_date: Dict[date, Dict[Tuple[str, str], List[str]]] = {}
    for a, s in line_events:
        own_by_date.setdefault(a.assigned_date, {}).setdefault(
            (a.data_domain, _effective_content(a)), []
        ).append(_streak_status(s))
    rows_by_date: Dict[date, List[HomeworkAssignment]] = {}
    for a in line_axis:
        rows_by_date.setdefault(a.assigned_date, []).append(a)
    # 先全轴扫出冲突日（同种类一侧缺、另一侧交且无未被解释的真实缺交）
    # ——展示层要完整清单，不能只记连缺循环 break 前遇到的那一个；
    # 连缺循环里冲突日按已交处理（break）
    conflict_day_set: Set[date] = set()
    for day, by_group in own_by_date.items():
        has_pair, has_unexplained = _day_conflict_pair(by_group)
        if has_pair and not has_unexplained:
            conflict_day_set.add(day)
    current = 0
    for event_date in reversed(sorted(rows_by_date)):
        if event_date in conflict_day_set:
            # 跨域冲突日：另一侧明确已交 → 结束连续段（保留已数值）
            break
        statuses = [
            status
            for sts in own_by_date.get(event_date, {}).values()
            for status in sts
        ]
        if "missing" in statuses:
            current += 1
        elif any(status in ("attendance", "excused") for status in statuses):
            continue
        else:
            # 该生日已交（无论新台账全交日还是 migration:h 收交日）→ 连续段
            # 在此结束，保留已数值、不清零——清零会把「最近一次缺交」也抹掉，
            # 令整卡连续缺交预警配合 min_streak 过滤后显示为空。
            break
    return current, "legacy_events", sorted(conflict_day_set)


def _streak_lines_of(
    mode: str,
    events: Sequence[Tuple[HomeworkAssignment, HomeworkSubmission]],
    line_axis_map: Dict[LineKey, List[HomeworkAssignment]],
    legacy_ids: Set[int],
) -> Tuple[
    List[Tuple[Optional[int], str, int, Optional[str], date, int]],
    List[Tuple[date, Optional[str]]],
]:
    """某人全部事件逐连缺线计算 (current, basis, longest, 维度, 最后事件日,
    纯缺交数) + 冲突日列表 [(日期, 学科维)]。

    2026-10-24 跨域合并：先把事件按细粒度（域, 班, 学科）分组（与
    line_axis_map 同键），再按线维（班主任=学科、教学=单线）合并跨域线
    ——events 与批次轴取并集（轴按 assignment_id 去重），一条线内做
    天级冲突判定。homework_warnings 与 homework_student 共用，保证口径
    一致。legacy 分支：合并轴含本域 legacy 批次时仍走班级级日期轴
    （legacy 只存在于班主任域，合并语义不受影响）。"""
    grouped: Dict[LineKey, List[Tuple[HomeworkAssignment, HomeworkSubmission]]] = {}
    for a, s in events:
        dimension = a.subject if mode == "homeroom" else None
        grouped.setdefault((a.data_domain, a.class_ref_id, dimension), []).append((a, s))
    merged: Dict[Optional[str], Dict[str, list]] = {}
    for key, line_events in grouped.items():
        bucket = merged.setdefault(key[2], {"events": [], "axis": []})
        bucket["events"].extend(line_events)
        bucket["axis"].extend(line_axis_map.get(key, []))
    lines: List[Tuple[Optional[int], str, int, Optional[str], date, int]] = []
    conflicts: List[Tuple[date, Optional[str]]] = []
    for dimension, bucket in merged.items():
        line_axis: List[HomeworkAssignment] = []
        seen_axis: Set[int] = set()
        for a in bucket["axis"]:
            if a.id not in seen_axis:
                seen_axis.add(a.id)
                line_axis.append(a)
        if mode == "homeroom" and any(a.id in legacy_ids for a in line_axis):
            current, basis, conflict_days = _legacy_homeroom_streak(
                bucket["events"], line_axis
            )
            longest = 0
            conflicts.extend((day, dimension) for day in conflict_days)
        else:
            current, basis, longest, conflict_days = _streak_line_of(
                bucket["events"], line_axis, legacy_ids
            )
            conflicts.extend((day, dimension) for day in conflict_days)
        last_date = max(a.assigned_date for a, _s in bucket["events"])
        missing_in_line = sum(1 for _a, s in bucket["events"] if _is_pure_missing(s))
        lines.append((current, basis, longest, dimension, last_date, missing_in_line))
    return lines, conflicts


def _normalized_row_semantics(
    status: str, evaluation: Optional[str], attendance: Optional[str]
) -> Tuple[str, Optional[str]]:
    """出勤文本与质量评价共存于原评价字段，API 分列返回。"""
    evaluation_text = (evaluation or "").strip()
    attendance_text = (attendance or "").strip()
    if attendance_text:
        if not any(word in attendance_text for word in _ATTENDANCE_WORDS):
            raise InvalidScopeParam(
                "attendance must describe 没来/迟到/早退/旷课/缺课/缺席",
                details={"attendance": attendance_text},
            )
        stored = "｜".join(part for part in (attendance_text, evaluation_text) if part)
        return "submitted" if status == "unknown" else status, stored
    if _attendance_of(evaluation_text):
        return "submitted" if status == "unknown" else status, evaluation_text
    return ("submitted" if status == "unknown" else status), evaluation_text or None


def _effective_status(submission: HomeworkSubmission) -> str:
    return "submitted" if submission.submission_status == "unknown" else submission.submission_status


def _evaluation_tone(value: Optional[str]) -> str:
    """按「｜」分段判定评价倾向；出勤/忘带片段由 _quality_text 剥离口径另行处理。"""
    text = (value or "").strip()
    if not text:
        return "neutral"
    for part in text.split("｜"):
        part = part.strip()
        if not part:
            continue
        if part == "差" or part.startswith(_POOR_MARKERS):
            return "negative"
        if any(word in part for word in _NEGATIVE_EVALUATIONS):
            return "negative"
    return "neutral"


def _quality_text(value: Optional[str]) -> str:
    """从兼容存储字段中剔除出勤与忘带等非评价片段，只返回纯作业质量评价。"""
    return "｜".join(
        part.strip()
        for part in (value or "").split("｜")
        if (
            part.strip()
            and not any(word in part for word in _ATTENDANCE_WORDS)
            and not any(word in part for word in _FORGOT_WORDS)
        )
    )


# ────────────────────────────── 作用域与跨域门 ──────────────────────────────


def _resolve_hw_scope(
    db: Session,
    teacher_id: int,
    mode: Optional[str],
    academic_year_id: Optional[int],
    class_id: Optional[int],
    teaching_class_id: Optional[int],
    subject: Optional[str] = None,
) -> WorkspaceContext:
    """读端点统一作用域解析：homeroom 缺省教师绑定班（显式非绑定班 404）；
    teaching 走 build_teaching_params（teaching_class_id 缺省 = 全部所教班
    并集）。mode 缺失/非法 → 422。"""
    if mode is None or mode not in VALID_MODES:
        raise InvalidScopeParam(
            "mode must be 'homeroom' or 'teaching'", details={"param": "mode"}
        )
    if mode == "homeroom":
        params: dict = {"academic_year_id": academic_year_id}
        if class_id is not None:
            q.check_admin_class_exists(db, class_id)
            params["class_id"] = class_id
        return resolve_workspace_context(db, teacher_id, "homeroom", params)
    params, _subject, _ids = q.build_teaching_params(
        db, academic_year_id, teaching_class_id, subject
    )
    return resolve_workspace_context(db, teacher_id, "teaching", params)


def _link_valid_at(link: HomeroomTeachingLink, as_of: date) -> bool:
    return link.valid_from <= as_of and (
        link.valid_to is None or link.valid_to >= as_of
    )


def _links_for_ctx(db: Session, ctx: WorkspaceContext) -> List[HomeroomTeachingLink]:
    """当前作用域可经其跨域读作业的 active link（已含查询时点有效期）。"""
    links: List[HomeroomTeachingLink] = []
    if ctx.mode == "homeroom":
        if ctx.link_id is not None:
            link = db.get(HomeroomTeachingLink, ctx.link_id)
            if (
                link is not None
                and link.status == "active"
                and _link_valid_at(link, ctx.as_of)
            ):
                links.append(link)
    else:
        seen: Set[int] = set()
        for tc_id in ctx.class_ids:
            link = q.active_link_for_teaching_class(
                db, tc_id, ctx.academic_year_id, ctx.as_of
            )
            if link is not None and link.id not in seen:
                seen.add(link.id)
                links.append(link)
    return links


def _homework_share_links(db: Session, ctx: WorkspaceContext) -> List[HomeroomTeachingLink]:
    """作业类共享的候选 link：link active + 查询时点有效期 + share_categories
    含 current_subject_homework。

    这里只回答"此刻是否存在关联"；具体批次能否跨域可见/可写由
    _event_time_mapping 按 assigned_date 逐批次裁决（G01：查询时点
    关联有效绝不等于历史批次放行）。"""
    links: List[HomeroomTeachingLink] = []
    for link in _links_for_ctx(db, ctx):
        if "current_subject_homework" in q.share_categories_of(link):
            links.append(link)
    return links


def _cross_side_batches_same_day(
    db: Session,
    ctx: WorkspaceContext,
    subject: str,
    assigned_date: date,
) -> List[Tuple[str, str, HomeworkAssignment]]:
    """关联对侧班同日同学科的全部 active 批次 → [(对侧班标签, 侧名, 批次)]。

    2026-10-24 两域单账本口径的事实查询（#14 起阻断与提示都基于内容比较，
    本函数只负责按「link active + 共享作业 + link.subject == 录入学科 +
    对侧班 + 同日 + active」收集，不做 _event_time_mapping 逐批次门——
    录入判定要的是「对侧已记这笔作业」这一事实，与成员交集时点无关）。"""
    other_domain = "teaching" if ctx.mode == "homeroom" else "homeroom"
    hits: List[Tuple[str, str, HomeworkAssignment]] = []
    for link in _homework_share_links(db, ctx):
        if link.subject != subject:
            continue
        other_class = (
            link.teaching_class_id if ctx.mode == "homeroom" else link.admin_class_id
        )
        if ctx.mode == "homeroom":
            tc = db.get(TeachingClass, other_class)
            other_label = tc.label if tc is not None and tc.label else f"教学班#{other_class}"
            side = "教学侧"
        else:
            ac = db.get(AdministrativeClass, other_class)
            if ac is not None:
                grade_name = {1: "高一", 2: "高二", 3: "高三"}.get(ac.grade, f"{ac.grade}年级")
                # 生产行政班 label 多为空（展示名由年级+班号推导）
                other_label = ac.label or f"{grade_name}{ac.class_num}班"
            else:
                other_label = f"班级#{other_class}"
            side = "班主任侧"
        rows = (
            db.query(HomeworkAssignment)
            .filter(
                HomeworkAssignment.data_domain == other_domain,
                HomeworkAssignment.class_ref_id == other_class,
                HomeworkAssignment.academic_year_id == ctx.academic_year_id,
                HomeworkAssignment.subject == subject,
                HomeworkAssignment.assigned_date == assigned_date,
                HomeworkAssignment.status == "active",
            )
            .all()
        )
        hits.extend((other_label, side, a) for a in rows)
    return hits


def _same_content_batches(
    all_hits: Sequence[Tuple[str, str, HomeworkAssignment]],
    content: Optional[str],
) -> List[Tuple[str, str, HomeworkAssignment]]:
    """从同日同学科批次里筛出**同内容**的（#14 起的"同一份作业"判定，
    原按作业种类比较，种类字段废弃后语义平移到 _effective_content：strip
    后精确相等，两侧都无内容也视为同一份候选）。"""
    wanted = (content or "").strip()
    return [
        (label, side, a) for label, side, a in all_hits
        if _effective_content(a) == wanted
    ]


def _cross_side_same_day_batches(
    db: Session,
    ctx: WorkspaceContext,
    subject: str,
    assigned_date: date,
    content: Optional[str],
) -> List[Tuple[str, str, HomeworkAssignment]]:
    """关联对侧班同日同学科**同内容**的 active 批次
    → [(对侧班标签, 侧名, 批次)]（录入阻断依据）。

    2026-10-24 两域单账本口径的录入阻断依据：同一学科当天已在对侧
    （班主任行政班 / 教学走班）登过**同一份作业**，本侧再录就会形成两本账
    （连缺分线各算、缺交互相投影）。原以作业种类为"同一份作业"的判定键，
    #14（2026-12-24）种类废弃后改按**批次内容**（_effective_content，
    兼容历史种类值）——同内容 → 阻断；内容不同（含一侧无内容）= 两份不同
    作业，放行（preview 另给 warnings 提示人工判断）。"""
    return _same_content_batches(
        _cross_side_batches_same_day(db, ctx, subject, assigned_date), content
    )


def _cross_side_same_day_notice(
    db: Session,
    ctx: WorkspaceContext,
    subject: str,
    assigned_date: date,
    content: Optional[str],
) -> Optional[str]:
    """对侧同日同学科存在**内容不同**的批次 → preview warnings 提示文案
    （不阻断：内容不同视为两份不同作业；是否同一份作业由教师自行判断，
    到对侧批次编辑登记）。同内容批次由 _reject_cross_side_conflict 阻断，
    不进入本提示。"""
    all_hits = _cross_side_batches_same_day(db, ctx, subject, assigned_date)
    same = _same_content_batches(all_hits, content)
    others = [hit for hit in all_hits if hit not in same]
    if not others:
        return None
    _, side, first = others[0]
    names = "、".join(
        f"《{_effective_content(a) or '无内容'}》" for _l, _s, a in others[:3]
    )
    suffix = "等" if len(others) > 3 else ""
    return (
        f"{side}关联班级当天同学科已有 {len(others)} 个不同内容的批次 {names}{suffix}："
        "若与本次是同一份作业，请直接到对侧批次编辑登记（两侧共享同一批学生记录）；"
        "确为新的一份作业可继续确认"
    )


def _reject_cross_side_conflict(
    db: Session,
    ctx: WorkspaceContext,
    subject: str,
    assigned_date: date,
    content: Optional[str],
) -> None:
    """录入阻断（2026-10-24 拍板；#14 起判定键从作业种类平移到批次内容）：
    对侧同日同学科**同内容**已有 active 批次 → 422（同一份作业，应到对侧
    编辑登记）；内容不同 = 两份不同作业，放行（warnings 另提示）。

    preview 被拒拿不到 token，confirm 自然无法提交；confirm 侧在漂移
    校验后再查一次，关掉「preview 后对侧才录」的 TTL 竞态。改既有批次
    （补例外/修订）不走本门。"""
    hits = _cross_side_same_day_batches(
        db, ctx, subject, assigned_date, content
    )
    if not hits:
        return
    other_label, side, first = hits[0]
    names = "、".join(
        f"《{_effective_content(a) or '无内容'}》" for _l, _s, a in hits[:3]
    )
    suffix = "等" if len(hits) > 3 else ""
    raise InvalidScopeParam(
        f"{side}关联班级 {other_label} 当天已录同学科同内容批次 {names}{suffix}，"
        "应为同一份作业，请直接到对侧批次编辑登记（两侧共享同一批学生记录）；"
        "如当天确有两份不同作业，请修改作业内容后重录",
        details={
            "param": "assigned_date",
            "conflict_subject": subject,
            "conflict_side": side,
            "conflict_batches": [
                {
                    "assignment_id": a.id,
                    "homework_type": _effective_content(a),
                    "content": a.content,
                    "assigned_date": a.assigned_date.isoformat(),
                    "side": s,
                    "class_label": l,
                }
                for l, s, a in hits
            ],
        },
    )


def _event_time_mapping(
    db: Session, link: HomeroomTeachingLink, ctx: WorkspaceContext, a: HomeworkAssignment
) -> Optional[Dict[int, int]]:
    """G01 事件时点门（契约 §0 v2）：单批次按 assigned_date 核验。

    - link 在事件时点仍处有效期（[valid_from, valid_to]）；
    - assigned_date >= max(valid_from, share_history_from ?? valid_from)
      （share_history_from 收紧后，更早的历史批次对侧立即不可见）；
    - share_categories 含 current_subject_homework；
    - 双侧成员有效期覆盖 assigned_date（eligible_linked_pairs 事件时点
      交集，历史 status 不参与——G07 口径）。
    全部通过 → {发起域 person_id → 读域 person_id}（仅事件时点授权成员）；
    任一不满足 → None（该批次对侧不可见、不可写）。"""
    if not _link_valid_at(link, a.assigned_date):
        return None
    if a.assigned_date < q.share_history_floor(link):
        return None
    if "current_subject_homework" not in q.share_categories_of(link):
        return None
    pairs = q.eligible_linked_pairs(db, link, a.assigned_date, require_active_status=False)
    if ctx.mode == "homeroom":
        return {t: h for h, t in pairs.items()}
    return dict(pairs)


def _visible_assignments(
    db: Session, ctx: WorkspaceContext, active_only: bool = False
) -> List[Tuple[HomeworkAssignment, Optional[Dict[int, int]]]]:
    """当前作用域可见的作业批次 [(assignment, 发起域→读域映射|None)]。

    直读：同 data_domain + class_ref_id ∈ ctx.class_ids + 当学年。
    跨域：经 _homework_share_links 门，且 assignment.class_ref_id == 对侧
    班、subject == link.subject（任教学科外的作业绝不互见）、当学年，
    再逐批次过 _event_time_mapping 事件时点门（G01）。
    映射 None 表示直读（person_id 无需换算）。"""
    items: Dict[int, Tuple[HomeworkAssignment, Optional[Dict[int, int]]]] = {}
    direct = db.query(HomeworkAssignment).filter(
        HomeworkAssignment.data_domain == ctx.data_domain,
        HomeworkAssignment.class_ref_id.in_(list(ctx.class_ids)),
        HomeworkAssignment.academic_year_id == ctx.academic_year_id,
    )
    if active_only:
        direct = direct.filter(HomeworkAssignment.status == "active")
    for a in direct.all():
        items[a.id] = (a, None)
    other_domain = "teaching" if ctx.mode == "homeroom" else "homeroom"
    for link in _homework_share_links(db, ctx):
        other_class = (
            link.teaching_class_id if ctx.mode == "homeroom" else link.admin_class_id
        )
        rows = db.query(HomeworkAssignment).filter(
            HomeworkAssignment.data_domain == other_domain,
            HomeworkAssignment.class_ref_id == other_class,
            HomeworkAssignment.academic_year_id == ctx.academic_year_id,
            HomeworkAssignment.subject == link.subject,
        )
        if active_only:
            rows = rows.filter(HomeworkAssignment.status == "active")
        for a in rows.all():
            if a.id in items:
                continue
            mapping = _event_time_mapping(db, link, ctx, a)
            if mapping is None:
                continue
            items[a.id] = (a, mapping)
    return list(items.values())


def _load_accessible_assignment(
    db: Session, ctx: WorkspaceContext, assignment_id: int
) -> Tuple[HomeworkAssignment, Optional[Dict[int, int]]]:
    """单批次读/写的访问解析：直读本域班；跨域经共享门（含 subject 匹配）
    加 assigned_date 事件时点门（G01）。不可见一律 404（不向探测性请求
    泄露其他班资源存在性）。"""
    a = db.get(HomeworkAssignment, assignment_id)
    if a is None:
        raise ResourceOutOfScope(
            "assignment not found", details={"assignment_id": assignment_id}
        )
    if a.data_domain == ctx.data_domain:
        if (
            a.academic_year_id == ctx.academic_year_id
            and a.class_ref_id in ctx.class_ids
        ):
            return a, None
        raise ResourceOutOfScope(
            "assignment not in current workspace scope",
            details={"assignment_id": assignment_id},
        )
    other_domain = "teaching" if ctx.mode == "homeroom" else "homeroom"
    if a.data_domain == other_domain:
        for link in _homework_share_links(db, ctx):
            other_class = (
                link.teaching_class_id
                if ctx.mode == "homeroom"
                else link.admin_class_id
            )
            if (
                a.class_ref_id == other_class
                and a.subject == link.subject
                and a.academic_year_id == ctx.academic_year_id
            ):
                mapping = _event_time_mapping(db, link, ctx, a)
                if mapping is not None:
                    return a, mapping
    raise ResourceOutOfScope(
        "assignment not in current workspace scope",
        details={"assignment_id": assignment_id},
    )


def _projected_submissions(
    db: Session, a: HomeworkAssignment, mapping: Optional[Dict[int, int]],
    prefetched: Optional[List[HomeworkSubmission]] = None,
) -> List[Tuple[HomeworkSubmission, int]]:
    """批次的逐人行投影为读域视角 [(submission, 读域 person_id)]。
    跨域时只保留 LinkedStudent 交集内的行（其余成员是对方域私有名册）。
    prefetched（2026-11-09 审查 P2-3 列表端点批量预取）：非 None 时直接
    使用预取行、不再按批查询（[] 表示该批次确无逐人行）；None 走原单批
    查询——详情/看板/预警/诊断等既有调用方行为不变。"""
    if prefetched is None:
        subs = (
            db.query(HomeworkSubmission)
            .filter(HomeworkSubmission.assignment_id == a.id)
            .all()
        )
    else:
        subs = prefetched
    if mapping is None:
        return [(s, s.person_id) for s in subs]
    return [(s, mapping[s.person_id]) for s in subs if s.person_id in mapping]


# IN 预取分片上限：SQLite 宿主参数上限（999）的保守值；页大小超限时
# 仍按片批量查询，远少于每批一查。
_PREFETCH_CHUNK = 500


def _submissions_by_assignment(
    db: Session, assignment_ids: Sequence[int]
) -> Dict[int, List[HomeworkSubmission]]:
    """多批次逐人行一次 IN 预取，按 assignment_id 分组（N+1 消除）。

    每个请求的 id 都有条目（无行批次为空列表），调用方用 .get(a.id)
    即可区分「未预取」（None → 回退单批查询）与「预取为空」（[]）。
    组内行序与 _projected_submissions 的单批查询一致：
    homework_submission 的 assignment_id 索引下，等值与 IN 查询同按
    (assignment_id, rowid) 序返回；且 uq_homework_submission 保证
    同人同批次唯一，下游对行序不敏感。"""
    grouped: Dict[int, List[HomeworkSubmission]] = {
        aid: [] for aid in assignment_ids
    }
    ids = list(assignment_ids)
    for start in range(0, len(ids), _PREFETCH_CHUNK):
        chunk = ids[start : start + _PREFETCH_CHUNK]
        rows = db.query(HomeworkSubmission).filter(
            HomeworkSubmission.assignment_id.in_(chunk)
        ).all()
        for s in rows:
            grouped.setdefault(s.assignment_id, []).append(s)
    return grouped


def _legacy_expected_ids(db: Session, a: HomeworkAssignment) -> List[int]:
    """旧迁移批次没有快照时，只按原班级与事件日的有效成员补读写投影。"""
    if a.data_domain == "homeroom":
        rows = db.query(Enrollment.identity_id).filter(
            Enrollment.admin_class_id == a.class_ref_id,
            Enrollment.valid_from <= a.assigned_date,
            (Enrollment.valid_to.is_(None)) | (Enrollment.valid_to >= a.assigned_date),
        ).all()
    else:
        rows = db.query(TeachingClassMember.identity_id).filter(
            TeachingClassMember.teaching_class_id == a.class_ref_id,
            TeachingClassMember.valid_from <= a.assigned_date,
            (TeachingClassMember.valid_to.is_(None)) | (TeachingClassMember.valid_to >= a.assigned_date),
        ).all()
    return sorted({row[0] for row in rows})


def _legacy_expected_ids_batch(
    db: Session, assignments: Sequence[HomeworkAssignment]
) -> Dict[int, List[int]]:
    """migration 批次名单批量恢复（列表端点 N+1 消除）。

    与 _legacy_expected_ids 逐批查询等价：按域一次取页内 [min_date,
    max_date] 区间的超集（class IN + valid_from <= max_date + valid_to
    为空或 >= min_date），Python 侧再按各批次 assigned_date 施加与单批
    查询完全相同的过滤——任一单批查询能命中的成员行必然落入该超集，
    故结果逐批一致（sorted 去重口径同）。只处理 batch_token 以
    migration: 开头的批次；每个传入的 migration 批次都有条目（可为
    空列表），非 migration 批次无条目（.get → None → 走快照分支）。"""
    result: Dict[int, List[int]] = {}
    homeroom_as = [
        a for a in assignments
        if a.batch_token.startswith("migration:") and a.data_domain == "homeroom"
    ]
    teaching_as = [
        a for a in assignments
        if a.batch_token.startswith("migration:") and a.data_domain == "teaching"
    ]
    for batches, model, class_col in (
        (homeroom_as, Enrollment, Enrollment.admin_class_id),
        (teaching_as, TeachingClassMember, TeachingClassMember.teaching_class_id),
    ):
        if not batches:
            continue
        min_d = min(a.assigned_date for a in batches)
        max_d = max(a.assigned_date for a in batches)
        rows = db.query(
            model.identity_id, class_col, model.valid_from, model.valid_to,
        ).filter(
            class_col.in_(sorted({a.class_ref_id for a in batches})),
            model.valid_from <= max_d,
            (model.valid_to.is_(None)) | (model.valid_to >= min_d),
        ).all()
        for a in batches:
            result[a.id] = sorted({
                row[0] for row in rows
                if row[1] == a.class_ref_id
                and row[2] <= a.assigned_date
                and (row[3] is None or row[3] >= a.assigned_date)
            })
    return result


def _effective_expected_ids(
    db: Session, a: HomeworkAssignment,
    prefetched_legacy: Optional[List[int]] = None,
) -> List[int]:
    """返回可用于业务统计的应交名单。

    新批次使用确认时快照；旧迁移批次的源系统只保存例外，因此按原班级、
    原日期的有效成员恢复名单。恢复只发生在原范围内，不扩大跨域权限。
    prefetched_legacy（2026-11-09 审查 P2-3）：migration 批次经
    _legacy_expected_ids_batch 批量恢复的名单；非 None 时直接使用、
    不再按批查询，None 走原逐批恢复（其他调用方不变）。
    """
    expected = _parse_expected_ids(a.expected_members_json)
    if not expected and a.batch_token.startswith("migration:"):
        if prefetched_legacy is not None:
            expected = prefetched_legacy
        else:
            expected = _legacy_expected_ids(db, a)
    return expected


def _projected_expected(
    db: Session, a: HomeworkAssignment, mapping: Optional[Dict[int, int]],
    prefetched_legacy: Optional[List[int]] = None,
) -> List[int]:
    expected = _effective_expected_ids(db, a, prefetched_legacy)
    if mapping is None:
        return expected
    return [mapping[pid] for pid in expected if pid in mapping]


def _assignment_status_counts(
    db: Session, a: HomeworkAssignment, mapping: Optional[Dict[int, int]],
    skip_reader_ids: Optional[Set[int]] = None,
    day_flags: Optional[Dict[int, Dict[str, object]]] = None,
    prefetched_submissions: Optional[List[HomeworkSubmission]] = None,
    prefetched_legacy: Optional[List[int]] = None,
) -> Tuple[List[int], List[Tuple[HomeworkSubmission, int]], Dict[str, int],
           Dict[int, str], Dict[int, Optional[str]]]:
    """按例外登记口径统计批次。

    应交名单里没有逐人行的人默认已交；旧 unknown 也归为已交。显式缺交和
    请假覆盖默认值。极少数历史快照外的保留行继续计入，避免丢失旧例外。
    skip_reader_ids（ADR-023 统计排除）只影响聚合计数：这些读域 id 的
    应交与逐人行都不计入，行本身仍然保留。
    day_flags（2026-10-26 按天映射）：该批次日期上同天其他批次登记的
    请假/出勤异常，按人修正有效状态；返回值附带逐人有效状态与评价表，
    供列表项 id 数组与详情行共用同一口径。
    prefetched_submissions / prefetched_legacy（2026-11-09 审查 P2-3）：
    列表端点批量预取的逐人行与 migration 名单，非 None 时透传给
    _projected_submissions / _projected_expected 免按批查询；缺省 None
    保持原逐批行为（详情/看板等调用方不变）。"""
    expected_reader = _projected_expected(db, a, mapping, prefetched_legacy)
    pairs = _projected_submissions(db, a, mapping, prefetched_submissions)
    row_by_reader = {rid: s for s, rid in pairs}
    reader_ids = sorted(set(expected_reader) | set(row_by_reader))
    if skip_reader_ids:
        reader_ids = [rid for rid in reader_ids if rid not in skip_reader_ids]
    counts = {key: 0 for key in _PUBLIC_STATUSES}
    eff_status: Dict[int, str] = {}
    eff_eval: Dict[int, Optional[str]] = {}
    for rid in reader_ids:
        adjusted = _adjusted_submission(
            a, rid, row_by_reader.get(rid), (day_flags or {}).get(rid)
        )
        status = _effective_status(adjusted)
        if status not in counts:
            status = "submitted"
        counts[status] += 1
        eff_status[rid] = status
        eff_eval[rid] = adjusted.evaluation
    return reader_ids, pairs, counts, eff_status, eff_eval


def _stats_excluded_ids(
    db: Session, data_domain: str, class_ref_ids: Sequence[int]
) -> Set[int]:
    """班级维度（ADR-023）被排除作业统计的写域身份集合；行存在即排除。"""
    if not class_ref_ids:
        return set()
    rows = db.query(HomeworkStatsExclusion.identity_id).filter(
        HomeworkStatsExclusion.data_domain == data_domain,
        HomeworkStatsExclusion.class_ref_id.in_(list(class_ref_ids)),
    ).all()
    return {row[0] for row in rows}


def _excluded_readers_of(
    db: Session, a: HomeworkAssignment, mapping: Optional[Dict[int, int]]
) -> Set[int]:
    """某批次在当前读域视角下被排除的 reader id 集合。

    排除按批次归属班（写域）登记；跨域读时经 mapping 投影回读域 id。
    未映射到的排除身份（不在交集内）本就不可见，无需处理。"""
    source_excluded = _stats_excluded_ids(db, a.data_domain, [a.class_ref_id])
    if not source_excluded:
        return set()
    if mapping is None:
        return source_excluded
    return {mapping[pid] for pid in source_excluded if pid in mapping}


def _rate_stats_of(
    expected_count: int,
    submitted: int,
    missing: int,
    excused: int,
) -> Tuple[Optional[float], bool]:
    """分母 = 快照人数 − excused；快照为空（或扣完）→ rate null +
    rate_unavailable（仅缺交历史不推断全交，契约 §0）。"""
    denom = expected_count - excused
    if expected_count == 0 or denom <= 0:
        return None, True
    return round(submitted / denom, 4), False


# ────────────────────────────── 请假/出勤异常按天映射（2026-10-26，2026-10-27 跨学科扩展） ──────────────────────────────
# 用户拍板：当天任何可见批次上登记的请假（excused）与出勤异常（迟到/没来等，
# 含考勤批次的缺勤行）是该生当天的出勤事实，自动映射到当天其他可见批次——
# 请假 → 该生当天非考勤批次一律按请假（无条件覆盖：请假了就不可能有已交，
# full 台账展开的已交行同样翻转；老师认为确已交付应修正请假记录本身）；
# 出勤异常 → 该生行补注出勤文本（2026-11-05 起不限缺交行：缺交行维持缺交
# 计数、连缺跳过，与同批次缺交+迟到既有口径一致；已交行保持已交仅挂注记，
# 收交状态与提交率不翻转——迟到但补交了作业仍算已交）。优先级：
# 请假 > 出勤异常 > 原状态。
# 可见范围 = 当前工作台视角（本域班 + 经作业共享门的关联班批次、仅事件
# 时点授权成员），已删除批次不存在、撤销（存量）批次不参与。读取即映射、
# 零数据迁移，历史记录同样生效；考勤批次是出勤事实本身，只作映射来源、
# 不作映射目标。
# **2026-10-27 跨学科扩展（用户拍板：其他学科老师用系统不该被冤枉）**：
# 跨域事实采集不再限定 link.subject——对侧关联班**任意学科**批次上登记的
# 请假/出勤异常（尤其考勤批次）都按 link 成员交集映射到本侧（班主任记考勤
# 请假 → 教学侧物理批次同样显示请假；反向同理）。仍然只摘取出勤事实本身
# （excused 状态/出勤词/考勤缺勤行），对侧其他学科的作业内容、名单、计数
# 一律不外泄；共享关闭（share_categories 不含 current_subject_homework）
# 时依旧不跨域。


def _day_exception_flags(
    db: Session, ctx: WorkspaceContext, dates: Iterable[date]
) -> Dict[date, Dict[int, Dict[str, object]]]:
    """聚合当前可见批次在给定日期集合上的请假/出勤异常事实：
    {date: {reader_person_id: {"excused": bool, "attendance_text": str|None}}}。

    跨域源 = 对侧关联班**任意学科**的 active 批次（2026-10-27 起不限
    link.subject：班主任考勤/数学上记的请假，教学侧物理同样映射），但只
    摘取出勤事实本身，作业内容/名单/计数不外泄。"""
    wanted = sorted({d for d in dates if d is not None})
    day_flags: Dict[date, Dict[int, Dict[str, object]]] = {}
    if not wanted or not ctx.class_ids:
        return day_flags
    sources: List[Tuple[HomeworkAssignment, Optional[Dict[int, int]]]] = []
    direct = db.query(HomeworkAssignment).filter(
        HomeworkAssignment.data_domain == ctx.data_domain,
        HomeworkAssignment.class_ref_id.in_(list(ctx.class_ids)),
        HomeworkAssignment.assigned_date.in_(wanted),
        HomeworkAssignment.status == "active",
    )
    if ctx.mode == "teaching":
        direct = direct.filter(HomeworkAssignment.subject == ctx.subject)
    sources.extend((a, None) for a in direct.all())
    other_domain = "teaching" if ctx.mode == "homeroom" else "homeroom"
    for link in _homework_share_links(db, ctx):
        other_class = (
            link.teaching_class_id if ctx.mode == "homeroom" else link.admin_class_id
        )
        # 2026-10-27 起不限学科：请假/出勤是出勤事实，不是作业数据；
        # 下方逐行只摘 excused/出勤词/考勤缺勤行，其余行一律不读不外泄。
        cross = db.query(HomeworkAssignment).filter(
            HomeworkAssignment.data_domain == other_domain,
            HomeworkAssignment.class_ref_id == other_class,
            HomeworkAssignment.assigned_date.in_(wanted),
            HomeworkAssignment.status == "active",
        ).all()
        for a in cross:
            mapping = _event_time_mapping(db, link, ctx, a)
            if mapping is not None:
                sources.append((a, mapping))
    for a, mapping in sources:
        for s, rid in _projected_submissions(db, a, mapping):
            raw = _effective_status(s)
            att = _attendance_of(s.evaluation) or (
                a.subject == "考勤" and raw == "missing"
            )
            if raw != "excused" and not att:
                continue
            flags = day_flags.setdefault(a.assigned_date, {}).setdefault(
                rid, {"excused": False, "attendance_text": None}
            )
            if raw == "excused":
                flags["excused"] = True
            if att and not flags["attendance_text"]:
                # 考勤批次缺勤行可能没有文本；回退词必须含出勤关键词，
                # 否则下游 _attendance_of/_streak_status 识别不出。
                flags["attendance_text"] = _attendance_of(s.evaluation) or "缺席"
    return day_flags


def _adjusted_submission(
    a: HomeworkAssignment,
    rid: int,
    row: Optional[HomeworkSubmission],
    flags: Optional[Dict[str, object]],
) -> HomeworkSubmission:
    """按天映射修正一行（row=None 时为应打名单里的合成默认行）。
    返回临时对象，绝不写库；flags 为空或考勤批次时原样返回。"""
    if row is not None and not flags:
        return row
    raw_status = _effective_status(row) if row is not None else "submitted"
    raw_eval = row.evaluation if row is not None else None
    if not flags or a.subject == "考勤":
        return row or HomeworkSubmission(
            assignment_id=a.id, person_id=rid, submission_status="submitted"
        )
    if flags.get("excused"):
        return HomeworkSubmission(
            assignment_id=a.id, person_id=rid, submission_status="excused"
        )
    att_text = flags.get("attendance_text")
    # 2026-11-05 扩展（用户拍板）：出勤异常注记不再限于缺交行——已交行同样
    # 挂注记，收交状态原样保留（迟到但补交了作业仍算已交，提交率分母分子
    # 均不变）；缺交行维持缺交；行上已有出勤词不重复追加。
    if att_text and not _attendance_of(raw_eval):
        return HomeworkSubmission(
            assignment_id=a.id,
            person_id=rid,
            submission_status=raw_status,
            evaluation="｜".join(part for part in (raw_eval, att_text) if part),
        )
    return row or HomeworkSubmission(
        assignment_id=a.id, person_id=rid, submission_status="submitted"
    )


def _current_semester_bounds(db: Session, academic_year_id: int) -> Tuple[date, date]:
    ay = db.get(AcademicYear, academic_year_id)
    if ay is None:
        raise ResourceOutOfScope("academic year not found", details={"academic_year_id": academic_year_id})
    semester = db.query(WsHomeworkSemester).filter(
        WsHomeworkSemester.academic_year_id == academic_year_id,
        WsHomeworkSemester.is_current == 1,
    ).order_by(WsHomeworkSemester.id.desc()).first()
    return (semester.start_date, semester.end_date) if semester is not None else (ay.start_date, ay.end_date)


# ────────────────────────────── §1.1 preview ──────────────────────────────


def _resolve_roster_ref(
    roster: List[dict],
    person_id: Optional[int],
    name_or_alias: Optional[str],
) -> dict:
    """在应交成员快照内解析一个人：person_id 直接命中；学号（alias）精确
    命中优先消歧；姓名唯一命中；同班同名多解 → 422 列候选（契约 §1.1）。"""
    if person_id is not None:
        for item in roster:
            if item["person_id"] == person_id:
                return item
        raise InvalidScopeParam(
            "person not in expected members of this class",
            details={"person_id": person_id},
        )
    ref = (name_or_alias or "").strip()
    if not ref:
        raise InvalidScopeParam(
            "each row needs person_id or name_or_alias", details={"param": "rows"}
        )
    by_alias = [item for item in roster if item.get("alias") and item["alias"] == ref]
    if len(by_alias) == 1:
        return by_alias[0]
    if len(by_alias) > 1:
        raise InvalidScopeParam(
            "alias is ambiguous in this class",
            details={
                "name_or_alias": ref,
                "candidates": [
                    {"person_id": i["person_id"], "name": i["name"], "alias": i.get("alias")}
                    for i in by_alias
                ],
            },
        )
    by_name = [item for item in roster if (item.get("name") or "") == ref]
    if len(by_name) == 1:
        return by_name[0]
    if len(by_name) > 1:
        # H01 红线：同班同名必须 422 列候选，绝不静默取第一个
        raise InvalidScopeParam(
            "姓名歧义：班内存在多名同名学生，请用学号或 person_id 消歧",
            details={
                "name_or_alias": ref,
                "candidates": [
                    {"person_id": i["person_id"], "name": i["name"], "alias": i.get("alias")}
                    for i in by_name
                ],
            },
        )
    raise InvalidScopeParam(
        "name not found in current roster", details={"name_or_alias": ref}
    )


def _merge_resolved_rows(
    resolved: List[Tuple[int, str, Optional[str]]]
) -> Dict[int, Tuple[str, Optional[str]]]:
    """同人多行合并：完全相同去重；两种状态（或评价）矛盾 → 422
    （H01：请求内同人两行不同状态拒绝）。"""
    merged: Dict[int, Tuple[str, Optional[str]]] = {}
    for pid, status, evaluation in resolved:
        prev = merged.get(pid)
        if prev is not None and prev != (status, evaluation):
            raise InvalidScopeParam(
                "同人同批存在两种矛盾状态，请检查录入行",
                details={"person_id": pid},
            )
        merged.setdefault(pid, (status, evaluation))
    return merged


def _validate_status(status: str) -> str:
    if status not in _VALID_STATUSES:
        raise InvalidScopeParam(
            "status must be one of submitted/missing/excused",
            details={"status": status},
        )
    # 兼容旧草稿或旧客户端；新界面不再提供 unknown。
    return "submitted" if status == "unknown" else status


def _preview_target_teaching_class(
    db: Session, teaching_class_id: Optional[int], academic_year_id: Optional[int], subject: str
) -> int:
    """写入路径的 teaching 目标班：缺省仅当该学年该学科只有一个教学班时
    自动命中，多班必须显式（422）——绝不往"全部所教班并集"写批次。"""
    if teaching_class_id is not None:
        return teaching_class_id
    ay = q.resolve_year(db, academic_year_id)
    resolved = q.teaching_subject_for_year(db, ay.id, subject)
    ids = q.teaching_class_ids_for_subject(db, ay.id, resolved)
    if len(ids) != 1:
        raise InvalidScopeParam(
            "teaching_class_id is required when multiple teaching classes exist",
            details={"param": "teaching_class_id", "teaching_class_ids": ids},
        )
    return ids[0]


@router.post("/homework/preview", response_model=HomeworkPreviewResponse)
@domain_endpoint
def homework_preview(req: HomeworkPreviewRequest, db: Session = Depends(get_db)):
    """零写入解析（仅 import_batch 台账行）：三模式展开 + 成员快照 +
    existing_batches 提示；token 化后由 confirm 单事务落地。"""
    teacher_id = current_teacher_id(db)
    if req.mode not in VALID_MODES:
        raise InvalidScopeParam(
            "mode must be 'homeroom' or 'teaching'", details={"param": "mode"}
        )
    subject = _non_empty(req.subject, "subject")
    # #14（2026-12-24）：content 为正式字段，homework_type 废弃为兼容别名；
    # 都缺 → 无内容批次（合法，如班主任侧只登记收交）
    content = _content_of_request(req.content, req.homework_type)
    source = (req.source or "").strip() or "teacher"
    if len(source) > 32:
        raise InvalidScopeParam(
            "source must be at most 32 characters", details={"param": "source"}
        )
    assigned_date = _parse_date(req.assigned_date, "assigned_date", required=True)
    due_date = _parse_date(req.due_date, "due_date")
    # E2 / #25：普通订正（无小题明细）可选关联考试元数据
    corr_mode = (req.correction_mode or "").strip() or None
    if corr_mode is not None and corr_mode != "manual":
        raise InvalidScopeParam(
            "普通作业录入仅支持 correction_mode='manual'，试卷关联订正请使用 /homework/correction/preview",
            details={"param": "correction_mode"},
        )
    source_exam_date = _parse_date(req.source_exam_date, "source_exam_date")
    source_exam_name = (req.source_exam_name or "").strip() or None
    if source_exam_name and len(source_exam_name) > 128:
        raise InvalidScopeParam("source_exam_name must be at most 128 characters")
    spec = req.input
    if spec.kind not in _VALID_INPUT_KINDS:
        raise InvalidScopeParam(
            "input.kind must be full/names/detailed/submitted_only", details={"kind": spec.kind}
        )

    if req.mode == "homeroom":
        params: dict = {"academic_year_id": req.academic_year_id}
        if req.class_id is not None:
            q.check_admin_class_exists(db, req.class_id)
            params["class_id"] = req.class_id
        ctx = resolve_workspace_context(db, teacher_id, "homeroom", params)
        target_class = ctx.class_ids[0]
        roster = q.homeroom_roster(db, target_class, ctx.as_of)
    else:
        target_class = _preview_target_teaching_class(
            db, req.teaching_class_id, req.academic_year_id, subject
        )
        teach_params, _s, _ids = q.build_teaching_params(
            db, req.academic_year_id, target_class, subject
        )
        ctx = resolve_workspace_context(db, teacher_id, "teaching", teach_params)
        roster = q.teaching_roster(db, [target_class], ctx.as_of)

    source_exam_event_id: Optional[int] = None
    if req.source_exam_event_id is not None:
        from app.db.workspace_models import WorkspaceExamEvent

        canon_ev_id = events.canonical_id(db, int(req.source_exam_event_id))
        ev = db.get(WorkspaceExamEvent, canon_ev_id)
        if ev is None or ev.academic_year_id != ctx.academic_year_id:
            raise ResourceOutOfScope(
                "关联考试事件不在当前学年范围内",
                details={"source_exam_event_id": req.source_exam_event_id},
            )
        source_exam_event_id = canon_ev_id
        if source_exam_name is None:
            source_exam_name = ev.exam_name

    # E2/E3 约定：校验来源试卷版本 ID（零 AI 调用；存在且属于当前学年，
    # 教学模式下须匹配当前学科，防跨科/跨学年挂载）
    source_paper_version_id: Optional[int] = None
    if req.source_paper_version_id is not None:
        pv = db.get(WsPaperVersion, int(req.source_paper_version_id))
        if (
            pv is None
            or pv.academic_year_id != ctx.academic_year_id
            or (ctx.mode == "teaching" and pv.subject != ctx.subject)
            or pv.subject != subject
        ):
            raise ResourceOutOfScope(
                "source paper version not found in current workspace scope",
                details={"source_paper_version_id": req.source_paper_version_id},
            )
        source_paper_version_id = pv.id

    # 2026-10-24 两域单账本：对侧关联班同日同学科**同内容**已有批次 → 422
    # 阻断（#14 起判定键从作业种类平移到内容；不同内容=两份作业放行），
    # 先于解析与快照写入（fail fast；改既有批次不走本门）。
    _reject_cross_side_conflict(db, ctx, subject, assigned_date, content)

    # 三模式解析（先解析全批次再应用例外，行顺序不影响结果）
    resolved: List[Tuple[int, str, Optional[str]]] = []
    if spec.kind == "full":
        # 全交台账：快照全员 submitted；例外在合并后的覆盖层上应用
        # （同名多人仍先经冲突检查，再整体覆盖全量行——契约 §1.1）
        merged = {item["person_id"]: ("submitted", None) for item in roster}
        exception_rows: List[Tuple[int, str, Optional[str]]] = []
        for exc in spec.exceptions or []:
            status = _validate_status(exc.status)
            status, evaluation = _normalized_row_semantics(status, exc.evaluation, exc.attendance)
            item = _resolve_roster_ref(roster, exc.person_id, exc.name_or_alias)
            exception_rows.append((item["person_id"], status, evaluation))
        merged.update(_merge_resolved_rows(exception_rows))
    elif spec.kind == "submitted_only":
        # 已交台账（反向）：快照全员 missing；列出的行覆盖（裸姓名=已交，
        # 可带状态如请假/忘带）。与 full 互为镜像——适用于只记谁交了的场景。
        if not spec.exceptions:
            raise InvalidScopeParam(
                "input.exceptions must not be empty for kind=submitted_only",
                details={"param": "input.exceptions"},
            )
        merged = {item["person_id"]: ("missing", None) for item in roster}
        override_rows: List[Tuple[int, str, Optional[str]]] = []
        for exc in spec.exceptions or []:
            status = _validate_status(exc.status)
            status, evaluation = _normalized_row_semantics(status, exc.evaluation, exc.attendance)
            item = _resolve_roster_ref(roster, exc.person_id, exc.name_or_alias)
            override_rows.append((item["person_id"], status, evaluation))
        merged.update(_merge_resolved_rows(override_rows))
    elif spec.kind == "names":
        names = [n.strip() for n in (spec.names or []) if n and n.strip()]
        if not names:
            raise InvalidScopeParam(
                "input.names must not be empty for kind=names",
                details={"param": "input.names"},
            )
        # 交名单：列出的学生记已交，其余应交成员记缺交（与 submitted_only
        # 同口径；历史行为"其余不写行→默认已交"已于 2026-10-20 修正）
        merged = {item["person_id"]: ("missing", None) for item in roster}
        for name in names:
            item = _resolve_roster_ref(roster, None, name)
            resolved.append((item["person_id"], "submitted", None))
        merged.update(_merge_resolved_rows(resolved))
    else:  # detailed
        if not spec.rows:
            raise InvalidScopeParam(
                "input.rows must not be empty for kind=detailed",
                details={"param": "input.rows"},
            )
        for row in spec.rows:
            status = _validate_status(row.status)
            status, evaluation = _normalized_row_semantics(status, row.evaluation, row.attendance)
            item = _resolve_roster_ref(roster, row.person_id, row.name_or_alias)
            resolved.append((item["person_id"], status, evaluation))
        merged = _merge_resolved_rows(resolved)

    existing = (
        db.query(HomeworkAssignment)
        .filter(
            HomeworkAssignment.data_domain == ctx.data_domain,
            HomeworkAssignment.class_ref_id == target_class,
            HomeworkAssignment.academic_year_id == ctx.academic_year_id,
            HomeworkAssignment.subject == subject,
            HomeworkAssignment.assigned_date == assigned_date,
            HomeworkAssignment.status == "active",
        )
        .all()
    )
    warnings: List[str] = []
    if existing:
        warnings.append(
            f"同日同科已有 {len(existing)} 个 active 批次（{'、'.join((_effective_content(a) or '无内容') for a in existing[:3])}）："
            "可编辑既有批次，确认后将新建独立批次（同日多份作业靠批次 ID 区别，不自动叠加）"
        )
    # 对侧同日同学科存在不同内容批次 → 提示教师自行判断（同内容已被上方阻断）
    cross_notice = _cross_side_same_day_notice(db, ctx, subject, assigned_date, content)
    if cross_notice:
        warnings.append(cross_notice)
    if due_date is not None and due_date < assigned_date:
        warnings.append("due_date 早于 assigned_date，请核对")

    expected_ids = [item["person_id"] for item in roster]
    name_map = {item["person_id"]: item["name"] for item in roster}
    ordered_ids = [pid for pid in expected_ids if pid in merged]
    # 按天映射（仅展示装饰，零写入）：当天其他批次已登记的请假/出勤异常
    # 在预览里按读侧同一口径显示，确认后读取仍会映射，口径一致
    preview_flags = _day_exception_flags(db, ctx, [assigned_date]).get(assigned_date, {})
    preview_rows = {
        pid: _adjusted_submission(
            HomeworkAssignment(
                data_domain=ctx.data_domain,
                subject=subject,
                assigned_date=assigned_date,
            ),
            pid,
            HomeworkSubmission(
                person_id=pid,
                submission_status=merged[pid][0],
                evaluation=merged[pid][1],
            ),
            preview_flags.get(pid),
        )
        for pid in ordered_ids
    }
    if any(
        (preview_flags.get(pid) or {}).get("excused")
        or (preview_flags.get(pid) or {}).get("attendance_text")
        for pid in ordered_ids
    ):
        warnings.append(
            "当天其他批次已登记的请假/出勤异常将自动映射到本批次显示（映射只改展示口径，不在本批次写行）"
        )
    token = secrets.token_hex(16)
    expires_at = datetime.utcnow() + timedelta(minutes=q.PREVIEW_TTL_MINUTES)
    snapshot = {
        "kind": "homework_preview",
        "mode": ctx.mode,
        "data_domain": ctx.data_domain,
        "academic_year_id": ctx.academic_year_id,
        "class_ref_id": target_class,
        "subject": subject,
        # #14 起 snapshot 只存 content（homework_type 请求字段已并入其中）
        "content": content,
        "source": source,
        "source_exam_event_id": source_exam_event_id,
        "source_exam_name": source_exam_name,
        "source_exam_date": source_exam_date.isoformat() if source_exam_date else None,
        "correction_mode": corr_mode,
        "source_paper_version_id": source_paper_version_id,
        "assigned_date": assigned_date.isoformat(),
        "due_date": due_date.isoformat() if due_date else None,
        "expected_member_ids": expected_ids,
        "submissions": [
            [pid, merged[pid][0], merged[pid][1]] for pid in ordered_ids
        ],
        "ctx_class_ids": list(ctx.class_ids),
        "ctx_member_ids": list(ctx.member_person_ids),
        "ctx_subject": ctx.subject,
        "ctx_link_id": ctx.link_id,
        "ctx_link_version": ctx.link_version,
        "as_of": ctx.as_of.isoformat(),
    }
    db.add(
        ImportBatch(
            token=token,
            data_domain=ctx.data_domain,
            scope_json=json.dumps(snapshot, ensure_ascii=False),
            status="pending",
            expires_at=expires_at,
        )
    )
    db.commit()
    return HomeworkPreviewResponse(
        token=token,
        expires_at=expires_at.isoformat(),
        assignment=HomeworkPreviewAssignment(
            subject=subject,
            # homework_type 兼容保留：值 = content（新批次）
            homework_type=content or "",
            content=content,
            assigned_date=assigned_date.isoformat(),
            due_date=due_date.isoformat() if due_date else None,
            source=source,
            source_paper_version_id=source_paper_version_id,
            expected_members=[
                HomeworkPersonBrief(person_id=pid, name=name_map.get(pid))
                for pid in expected_ids
            ],
            submissions=[
                HomeworkSubmissionBrief(
                    person_id=pid,
                    name=name_map.get(pid),
                    status=_effective_status(preview_rows[pid]),
                    evaluation=_quality_text(preview_rows[pid].evaluation) or None,
                    attendance=_attendance_of(preview_rows[pid].evaluation),
                    special_note=_special_note_of(preview_rows[pid].evaluation),
                    quality_negative=_evaluation_tone(preview_rows[pid].evaluation) == "negative",
                )
                for pid in ordered_ids
            ],
            warnings=warnings,
        ),
        existing_batches=[
            HomeworkExistingBatch(
                assignment_id=a.id, batch_token=a.batch_token, revision=a.revision
            )
            for a in existing
        ],
    )


# ────────────────────────────── §1.2 confirm ──────────────────────────────


def _assignment_counts(
    db: Session,
    a: HomeworkAssignment,
    ctx: Optional[WorkspaceContext] = None,
) -> HomeworkConfirmResponse:
    """confirm/patch 的响应统计；ctx 在场时按天映射修正（与读侧同口径，
    当天已登记的请假/出勤异常直接反映在确认回执里）。"""
    day_flags = (
        _day_exception_flags(db, ctx, [a.assigned_date]).get(a.assigned_date)
        if ctx is not None
        else None
    )
    _reader_ids, _pairs, counts, _eff_s, _eff_e = _assignment_status_counts(
        db, a, None, day_flags=day_flags
    )
    return HomeworkConfirmResponse(
        assignment_id=a.id,
        revision=a.revision,
        submitted=counts["submitted"],
        missing=counts["missing"],
        excused=counts["excused"],
    )


@router.post("/homework/confirm", response_model=HomeworkConfirmResponse)
@domain_endpoint
def homework_confirm(req: HomeworkConfirmRequest, db: Session = Depends(get_db)):
    """token 单次消费 + 漂移校验 + 单事务写入；同 token 重试幂等返回既有
    批次统计（不新增，契约 §1.2 / H02）。"""
    teacher_id = current_teacher_id(db)

    # 幂等路径先行：batch 已 confirmed 的作业预览 → 返回既有批次统计
    existing_batch = (
        db.query(ImportBatch).filter(ImportBatch.token == req.token).first()
    )
    if existing_batch is not None and existing_batch.status == "confirmed":
        snap0 = json.loads(existing_batch.scope_json or "{}")
        if snap0.get("kind") == "homework_preview":
            a = (
                db.query(HomeworkAssignment)
                .filter(HomeworkAssignment.batch_token == req.token)
                .one_or_none()
            )
            if a is not None:
                ctx0 = _resolve_hw_scope(
                    db, teacher_id, snap0.get("mode"),
                    snap0.get("academic_year_id"),
                    snap0.get("class_ref_id") if snap0.get("mode") == "homeroom" else None,
                    snap0.get("class_ref_id") if snap0.get("mode") == "teaching" else None,
                    snap0.get("subject") if snap0.get("mode") == "teaching" else None,
                )
                return _assignment_counts(db, a, ctx0)
        # confirmed 但不是作业预览/批次丢失 → 走下方统一 409（已消费）

    batch = _load_preview_batch(db, req.token)
    snapshot = json.loads(batch.scope_json or "{}")
    if snapshot.get("kind") != "homework_preview":
        raise LinkVersionConflict(
            "token is not a homework preview", details={"token": req.token}
        )

    try:
        if snapshot["mode"] == "homeroom":
            ctx = resolve_workspace_context(
                db,
                teacher_id,
                "homeroom",
                {
                    "academic_year_id": snapshot["academic_year_id"],
                    "class_id": snapshot["class_ref_id"],
                },
            )
        else:
            params, _s, _ids = q.build_teaching_params(
                db,
                snapshot["academic_year_id"],
                snapshot["class_ref_id"],
                snapshot["subject"],
            )
            ctx = resolve_workspace_context(db, teacher_id, "teaching", params)
    except DomainError as exc:
        if isinstance(exc, LinkVersionConflict):
            raise
        # 范围已无法解析（学年/班级/学科配置变化）→ 统一 409
        raise LinkVersionConflict(
            f"preview scope no longer valid: {exc.message}", details=exc.details
        ) from exc

    # 漂移校验（R4）：班级/学年/学科/关联/成员集合任一变化 → 409 零写入
    drift: dict = {}
    if ctx.academic_year_id != snapshot.get("academic_year_id"):
        drift["academic_year_id"] = [
            snapshot.get("academic_year_id"), ctx.academic_year_id,
        ]
    if list(ctx.class_ids) != list(snapshot.get("ctx_class_ids") or []):
        drift["class_ids"] = [snapshot.get("ctx_class_ids"), list(ctx.class_ids)]
    if list(ctx.member_person_ids) != list(snapshot.get("ctx_member_ids") or []):
        drift["member_person_ids"] = [
            snapshot.get("ctx_member_ids"), list(ctx.member_person_ids),
        ]
    if (ctx.subject or None) != (snapshot.get("ctx_subject") or None):
        drift["subject"] = [snapshot.get("ctx_subject"), ctx.subject]
    if ctx.link_id != snapshot.get("ctx_link_id"):
        drift["link_id"] = [snapshot.get("ctx_link_id"), ctx.link_id]
    if ctx.link_version != snapshot.get("ctx_link_version"):
        drift["link_version"] = [snapshot.get("ctx_link_version"), ctx.link_version]
    if drift:
        raise LinkVersionConflict(
            "preview scope changed", details={"drift": drift}
        )

    # 2026-10-24 两域单账本：preview 之后对侧才录了同日同学科同内容批次 →
    # 拒绝（关掉 preview TTL 竞态，零写入；口径同 _reject_cross_side_conflict，
    # #14 起判定键从作业种类平移到内容，不同内容放行）。
    _reject_cross_side_conflict(
        db,
        ctx,
        snapshot["subject"],
        date.fromisoformat(snapshot["assigned_date"]),
        snapshot.get("content"),
    )

    # 单事务写入（任一步失败全量回滚，batch 保持 pending 可重试）
    try:
        assignment = HomeworkAssignment(
            data_domain=snapshot["data_domain"],
            class_ref_id=snapshot["class_ref_id"],
            academic_year_id=snapshot["academic_year_id"],
            subject=snapshot["subject"],
            # #14 起 content 承载作业内容；homework_type 停止新写入（历史
            # 批次旧分类保留原值，缺 content 时作历史说明）。snapshot 兜底
            # 读旧键：升级窗口内 pending 的旧版预览 token 确认时内容不丢
            homework_type=None,
            content=snapshot.get("content") or snapshot.get("homework_type"),
            source=snapshot.get("source") or "teacher",
            source_exam_event_id=snapshot.get("source_exam_event_id"),
            source_exam_name=snapshot.get("source_exam_name"),
            source_exam_date=(
                date.fromisoformat(snapshot["source_exam_date"])
                if snapshot.get("source_exam_date")
                else None
            ),
            correction_mode=snapshot.get("correction_mode"),
            source_paper_version_id=snapshot.get("source_paper_version_id"),
            assigned_date=date.fromisoformat(snapshot["assigned_date"]),
            due_date=(
                date.fromisoformat(snapshot["due_date"])
                if snapshot.get("due_date")
                else None
            ),
            batch_token=batch.token,
            expected_members_json=json.dumps(
                snapshot["expected_member_ids"], ensure_ascii=False
            ),
            revision=1,
            status="active",
        )
        db.add(assignment)
        db.flush()
        now = datetime.utcnow()
        for pid, status, evaluation in snapshot["submissions"]:
            db.add(
                HomeworkSubmission(
                    assignment_id=assignment.id,
                    person_id=pid,
                    submission_status=status,
                    evaluation=evaluation,
                    submitted_at=now if status == "submitted" else None,
                )
            )
            _sync_forgot_note(db, assignment, pid, evaluation)
        batch.status = "confirmed"
        db.commit()
    except DomainError:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise
    return _assignment_counts(db, assignment, ctx)


# ────────────────────────────── §1.3 详情 / 编辑 / 撤销 ──────────────────────────────


def _resolve_universe(
    db: Session, person_ids: Sequence[int], data_domain: str
) -> List[dict]:
    """构造与 homeroom_roster/teaching_roster 同形的解析表
    [{person_id, name, alias}]，供 PATCH 行的 person_id/学号/姓名消歧。"""
    ids = sorted(set(person_ids))
    names = q.names_for(db, ids)
    aliases = q.aliases_for(db, ids, data_domain)
    return [
        {"person_id": pid, "name": names.get(pid), "alias": aliases.get(pid)}
        for pid in ids
    ]


@router.get(
    "/homework/assignments/{assignment_id}", response_model=HomeworkAssignmentDetail
)
@domain_endpoint
def homework_assignment_detail(
    assignment_id: int,
    mode: Optional[str] = None,
    class_id: Optional[int] = None,
    teaching_class_id: Optional[int] = None,
    academic_year_id: Optional[int] = None,
    subject: Optional[str] = None,
    db: Session = Depends(get_db),
):
    teacher_id = current_teacher_id(db)
    ctx = _resolve_hw_scope(
        db, teacher_id, mode, academic_year_id, class_id, teaching_class_id, subject
    )
    a, mapping = _load_accessible_assignment(db, ctx, assignment_id)
    expected_reader = _projected_expected(db, a, mapping)
    editable_init = _parse_expected_ids(a.expected_members_json)
    if not editable_init and a.batch_token.startswith("migration:"):
        editable_init = _legacy_expected_ids(db, a)
    editable_reader = (
        editable_init if mapping is None
        else [mapping[pid] for pid in editable_init if pid in mapping]
    )
    day_flags = _day_exception_flags(db, ctx, [a.assigned_date]).get(a.assigned_date)
    counted_ids, pairs, counts, eff_status, eff_eval = _assignment_status_counts(
        db, a, mapping, day_flags=day_flags
    )
    reader_ids = sorted(set(editable_reader) | set(counted_ids))
    names = q.names_for(db, reader_ids)
    pair_by_reader = {
        rid: _adjusted_submission(a, rid, s, (day_flags or {}).get(rid))
        for s, rid in pairs
    }
    def _row_submission(rid: int) -> HomeworkSubmission:
        # 应打名单里无行的人 = 合成默认行；映射后可能是 excused
        if rid in pair_by_reader:
            return pair_by_reader[rid]
        return _adjusted_submission(
            a, rid, None, (day_flags or {}).get(rid)
        )
    rate, unavailable = _rate_stats_of(
        len(expected_reader),
        counts["submitted"],
        counts["missing"],
        counts["excused"],
    )
    # E2 / #25：仅归属教学班（mapping is None）展示逐题改对进度与重新核分提示，绝不跨域泄露
    has_corr_items = False
    snapshot_version: Optional[int] = None
    paper_regraded = False
    corr_counts_by_pid: Dict[int, Dict[str, int]] = {}
    removed_corr_students: List[HomeworkRemovedCorrectionStudent] = []
    if mapping is None:
        corr_rows = (
            db.query(
                WsHomeworkCorrectionItem.person_id,
                WsHomeworkCorrectionItem.correction_status,
                WsHomeworkCorrectionItem.is_active,
                WsHomeworkCorrectionItem.removed_at_revision,
            )
            .filter(WsHomeworkCorrectionItem.assignment_id == a.id)
            .all()
        )
        reader_id_set = set(reader_ids)
        removed_agg: Dict[int, Dict[str, Optional[int]]] = {}
        for c_pid, c_status, c_active, c_removed_rev in corr_rows:
            pid_int = int(c_pid)
            if c_active == 1:
                bucket = corr_counts_by_pid.setdefault(
                    pid_int, {"total": 0, "corrected": 0, "still_wrong": 0}
                )
                bucket["total"] += 1
                if c_status == "corrected":
                    bucket["corrected"] += 1
                elif c_status == "still_wrong":
                    bucket["still_wrong"] += 1
            if pid_int not in reader_id_set:
                rb = removed_agg.setdefault(
                    pid_int, {"count": 0, "removed_at_revision": None}
                )
                if c_active == 0:
                    rb["count"] = (rb["count"] or 0) + 1
                if c_removed_rev is not None:
                    rev_int = int(c_removed_rev)
                    prev_rev = rb["removed_at_revision"]
                    if prev_rev is None or rev_int > prev_rev:
                        rb["removed_at_revision"] = rev_int
        latest_rev = (
            db.query(WsHomeworkCorrectionRevision.snapshot_version)
            .filter(WsHomeworkCorrectionRevision.assignment_id == a.id)
            .order_by(WsHomeworkCorrectionRevision.snapshot_version.desc())
            .first()
        )
        if latest_rev is not None:
            snapshot_version = int(latest_rev[0])
        if removed_agg:
            removed_pids = sorted(removed_agg.keys())
            removed_names = q.names_for(db, removed_pids)
            rev_payloads = (
                db.query(WsHomeworkCorrectionRevision.snapshot_payload_json)
                .filter(WsHomeworkCorrectionRevision.assignment_id == a.id)
                .order_by(WsHomeworkCorrectionRevision.snapshot_version.desc())
                .all()
            )
            hist_status_by_pid: Dict[int, str] = {}
            hist_rev_by_pid: Dict[int, int] = {}
            for (payload_json,) in rev_payloads:
                rem_meta = (payload_json or {}).get("removed_expected_students") or {}
                for pid_int in removed_pids:
                    if pid_int in hist_status_by_pid:
                        continue
                    entry = rem_meta.get(str(pid_int))
                    if isinstance(entry, dict):
                        if entry.get("previous_submission_status"):
                            hist_status_by_pid[pid_int] = str(entry["previous_submission_status"])
                        if entry.get("removed_at_revision") is not None:
                            hist_rev_by_pid[pid_int] = int(entry["removed_at_revision"])
            for pid_int in removed_pids:
                rb = removed_agg[pid_int]
                removed_corr_students.append(
                    HomeworkRemovedCorrectionStudent(
                        person_id=pid_int,
                        name=removed_names.get(pid_int),
                        removed_item_count=int(rb["count"] or 0),
                        historical_submission_status=hist_status_by_pid.get(pid_int, "missing"),
                        removed_at_revision=hist_rev_by_pid.get(pid_int, rb["removed_at_revision"]),
                    )
                )
        # 归档题单与快照修订历史同样允许打开学生题单侧栏查看，不因有效题目归零而锁死历史入口
        has_corr_items = bool(corr_rows) or (latest_rev is not None)
        if (
            corr_svc.is_correction_assignment(a)
            and a.correction_mode in corr_svc.VALID_CORRECTION_MODES
            and a.source_paper_version_id is not None
            and ctx.mode == "teaching"
        ):
            paper_regraded = corr_svc.check_paper_regraded(db, ctx, a)

    return HomeworkAssignmentDetail(
        metadata=_metadata(ctx),
        assignment_id=a.id,
        data_domain=a.data_domain,
        academic_year_id=a.academic_year_id,
        subject=a.subject,
        # homework_type 兼容保留：值 = content 或旧种类（历史说明）
        homework_type=_effective_content(a),
        content=a.content,
        assigned_date=a.assigned_date.isoformat(),
        due_date=a.due_date.isoformat() if a.due_date else None,
        revision=a.revision,
        status=a.status,
        source=a.source,
        source_paper_version_id=a.source_paper_version_id if mapping is None else None,
        source_exam_event_id=a.source_exam_event_id,
        source_exam_name=a.source_exam_name,
        source_exam_date=a.source_exam_date.isoformat() if a.source_exam_date else None,
        correction_mode=a.correction_mode,
        source_paper_version_no=a.source_paper_version_no if mapping is None else None,
        source_paper_revision=a.source_paper_revision if mapping is None else None,
        source_paper_variant=a.source_paper_variant if mapping is None else None,
        has_correction_items=has_corr_items,
        snapshot_version=snapshot_version,
        paper_regraded=paper_regraded,
        expected_count=len(expected_reader),
        submitted=counts["submitted"],
        missing=counts["missing"],
        excused=counts["excused"],
        submission_rate=rate,
        rate_unavailable=unavailable,
        expected_members=[
            HomeworkPersonBrief(person_id=pid, name=names.get(pid))
            for pid in expected_reader
        ],
        submissions=[
            HomeworkSubmissionOut(
                person_id=rid,
                name=names.get(rid),
                status=_effective_status(_row_submission(rid)),
                evaluation=(
                    _quality_text(_row_submission(rid).evaluation) or None
                ),
                attendance=_attendance_of(_row_submission(rid).evaluation),
                special_note=_special_note_of(_row_submission(rid).evaluation),
                quality_negative=(
                    _evaluation_tone(_row_submission(rid).evaluation) == "negative"
                ),
                correction_item_count=(
                    corr_counts_by_pid[rid]["total"] if rid in corr_counts_by_pid else None
                ),
                correction_corrected_count=(
                    corr_counts_by_pid[rid]["corrected"] if rid in corr_counts_by_pid else None
                ),
                correction_still_wrong_count=(
                    corr_counts_by_pid[rid]["still_wrong"] if rid in corr_counts_by_pid else None
                ),
            )
            for rid in reader_ids
        ],
        removed_correction_students=removed_corr_students,
    )


@router.patch(
    "/homework/assignments/{assignment_id}", response_model=HomeworkPatchResponse
)
@domain_endpoint
def homework_assignment_patch(
    assignment_id: int,
    req: HomeworkPatchRequest,
    mode: Optional[str] = None,
    class_id: Optional[int] = None,
    teaching_class_id: Optional[int] = None,
    academic_year_id: Optional[int] = None,
    subject: Optional[str] = None,
    db: Session = Depends(get_db),
):
    """逐行 upsert（唯一键 assignment_id+person_id）；revision 乐观锁
    （旧版 409）；跨域写经共享门映射回发起域 person_id（H04 同一事实）。"""
    teacher_id = current_teacher_id(db)
    ctx = _resolve_hw_scope(
        db, teacher_id, mode, academic_year_id, class_id, teaching_class_id, subject
    )
    a, mapping = _load_accessible_assignment(db, ctx, assignment_id)
    if a.status != "active":
        raise LinkVersionConflict(
            "assignment is revoked", details={"assignment_id": a.id}
        )
    if req.revision != a.revision:
        raise LinkVersionConflict(
            "revision conflict: assignment was modified",
            details={"assignment_id": a.id, "current_revision": a.revision},
        )
    due_date = _parse_date(req.due_date, "due_date") if req.due_date is not None else None
    assigned_date = (
        _parse_date(req.assigned_date, "assigned_date")
        if req.assigned_date is not None
        else None
    )
    # #14 起批次内容字段 = content；homework_type 为废弃别名（旧客户端）。
    # 两者任一在场即修改内容；显式空串 = 清除内容（无内容批次合法）
    has_type = req.content is not None or req.homework_type is not None
    new_content = (
        (req.content if req.content is not None else req.homework_type) or ""
    ).strip() or None
    has_subject = req.subject is not None
    has_rows = req.rows is not None
    if (
        not has_rows
        and req.due_date is None
        and req.assigned_date is None
        and not has_type
        and not has_subject
    ):
        raise InvalidScopeParam(
            "nothing to update: provide rows, due_date, assigned_date, content, and/or subject",
            details={"param": "rows"},
        )

    updated = 0
    if has_rows:
        expected_init = _parse_expected_ids(a.expected_members_json)
        if not expected_init and a.batch_token.startswith("migration:"):
            expected_init = _legacy_expected_ids(db, a)
        if mapping is None:
            reader_to_init = {pid: pid for pid in expected_init}
        else:
            # G03：跨域可写集 = 事件时点授权成员 ∩ 该批次应交快照；
            # 快照外的人不在解析表内，行解析即 422（零写入）——状态
            # upsert 不得暗中扩人，分母与提交率因此不会被改写。
            reader_to_init = {
                mapping[pid]: pid for pid in expected_init if pid in mapping
            }
        universe = _resolve_universe(
            db, reader_to_init.keys(), ctx.data_domain
        )
        resolved: List[Tuple[int, str, Optional[str]]] = []
        for row in req.rows or []:
            status = _validate_status(row.status)
            status, evaluation = _normalized_row_semantics(status, row.evaluation, row.attendance)
            item = _resolve_roster_ref(universe, row.person_id, row.name_or_alias)
            resolved.append(
                (reader_to_init[item["person_id"]], status, evaluation)
            )
        merged = _merge_resolved_rows(resolved)
        try:
            for pid, (status, evaluation) in merged.items():
                existing = (
                    db.query(HomeworkSubmission)
                    .filter(
                        HomeworkSubmission.assignment_id == a.id,
                        HomeworkSubmission.person_id == pid,
                    )
                    .one_or_none()
                )
                if existing is None:
                    db.add(
                        HomeworkSubmission(
                            assignment_id=a.id,
                            person_id=pid,
                            submission_status=status,
                            evaluation=evaluation,
                            submitted_at=(
                                datetime.utcnow() if status == "submitted" else None
                            ),
                        )
                    )
                else:
                    existing.submission_status = status
                    existing.evaluation = evaluation
                    existing.revision = (existing.revision or 1) + 1
                    if status == "submitted" and existing.submitted_at is None:
                        existing.submitted_at = datetime.utcnow()
                _sync_forgot_note(db, a, pid, evaluation)
                updated += 1
        except DomainError:
            db.rollback()
            raise
    if req.due_date is not None:
        a.due_date = due_date
    if assigned_date is not None:
        a.assigned_date = assigned_date
    if has_type:
        # #14 起写 content（可清空为无内容批次）；homework_type 列不再回写，
        # 历史种类值原样保留（读取口径 _effective_content 自动切换到 content）
        a.content = new_content
    if has_subject:
        new_sub = (req.subject or "").strip()
        if not new_sub:
            raise InvalidScopeParam(
                "subject cannot be empty", details={"param": "subject"}
            )
        if ctx.data_domain == "teaching" and new_sub != (ctx.subject or "").strip():
            # 教学域批次学科只能保持当前任教学科：ctx.subject 由
            # resolve_workspace_context 经 build_teaching_params 解析并校验
            # 过与教学班一致，是本工作台唯一授权学科（mode 不是权限凭证）。
            # 换学科需先在教学班配置侧调整，不通过批次 PATCH 越权改写。
            raise InvalidScopeParam(
                f"subject {new_sub} is not authorized for current teacher",
                details={"param": "subject", "authorized_subject": ctx.subject},
            )
        a.subject = new_sub
    a.revision = (a.revision or 1) + 1
    db.commit()
    return HomeworkPatchResponse(
        assignment_id=a.id, revision=a.revision, updated=updated
    )


def _revoke_conflicts(
    db: Session, a: HomeworkAssignment, subs: List[Tuple[HomeworkSubmission, int]]
) -> List[dict]:
    """批次撤销的后续编辑冲突清单（契约 §1.3）：行状态/评价在批次创建后
    被改过（submission.revision > 1，或 updated_at 晚于同事务写入容差），
    或者订正批次存在后续逐题改对/核分同步记录。"""
    conflicts: List[dict] = []
    seen_pids: Set[int] = set()
    for s, rid in subs:
        edited_after_create = (s.revision or 1) > 1 or (
            s.updated_at is not None
            and a.created_at is not None
            and s.updated_at > a.created_at + _REVOKE_EDIT_TOLERANCE
        )
        if edited_after_create:
            seen_pids.add(rid)
            conflicts.append(
                {
                    "person_id": rid,
                    "name": q.names_for(db, [rid]).get(rid),
                    "submission_status": s.submission_status,
                    "updated_at": s.updated_at.isoformat() if s.updated_at else None,
                }
            )
    corr_edited = (
        db.query(WsHomeworkCorrectionItem)
        .filter(
            WsHomeworkCorrectionItem.assignment_id == a.id,
            (WsHomeworkCorrectionItem.correction_status != "pending")
            | WsHomeworkCorrectionItem.correction_note.isnot(None),
        )
        .all()
    )
    if corr_edited:
        extra_pids = sorted({int(r.person_id) for r in corr_edited if int(r.person_id) not in seen_pids})
        extra_names = q.names_for(db, extra_pids) if extra_pids else {}
        for pid in extra_pids:
            seen_pids.add(pid)
            sample = next(r for r in corr_edited if int(r.person_id) == pid)
            conflicts.append(
                {
                    "person_id": pid,
                    "name": extra_names.get(pid),
                    "submission_status": f"correction:{sample.correction_status}",
                    "updated_at": sample.updated_at.isoformat() if sample.updated_at else None,
                }
            )
    synced_rev = (
        db.query(WsHomeworkCorrectionRevision.snapshot_version)
        .filter(
            WsHomeworkCorrectionRevision.assignment_id == a.id,
            WsHomeworkCorrectionRevision.snapshot_version > 1,
        )
        .first()
    )
    if synced_rev is not None and not conflicts:
        conflicts.append(
            {
                "person_id": 0,
                "name": "订正快照已确认同步",
                "submission_status": f"snapshot_v{synced_rev[0]}",
                "updated_at": None,
            }
        )
    return conflicts


@router.delete(
    "/homework/assignments/{assignment_id}", response_model=HomeworkDeleteResponse
)
@domain_endpoint
def homework_assignment_delete(
    assignment_id: int,
    mode: Optional[str] = None,
    class_id: Optional[int] = None,
    teaching_class_id: Optional[int] = None,
    academic_year_id: Optional[int] = None,
    subject: Optional[str] = None,
    db: Session = Depends(get_db),
):
    """物理删除（2026-10-26 用户拍板：删除即删，不留撤销记录）：逐人行、
    批次本身与其衍生的忘带/出勤溯源笔记（source=homework:{id}）一并删除；
    其上有晚于批次创建的评价/状态编辑 → 409 列冲突清单（防误删护栏与原
    撤销一致）。指标自然重算；同日同科同种类重录不再被存量记录挡住。

    G02 跨域边界不变：跨域请求只允许删除共享成员批次——批次内存在
    本工作台无权管理的成员（快照内、事件时点授权交集外的源域独有成员，
    或快照外的越界行）→ 整批删除 409，且错误只说明原因，绝不列源域
    私有学生姓名；全部成员均为共享且无冲突时才允许删除。整批（含非
    共享成员）的依赖检查由源域 DELETE 承担。"""
    teacher_id = current_teacher_id(db)
    ctx = _resolve_hw_scope(
        db, teacher_id, mode, academic_year_id, class_id, teaching_class_id, subject
    )
    a, mapping = _load_accessible_assignment(db, ctx, assignment_id)
    if mapping is not None:
        # 跨域：先核验无权管理的成员（含快照外越界行），命中即整批拒绝
        expected_init = set(_parse_expected_ids(a.expected_members_json))
        if not expected_init and a.batch_token.startswith("migration:"):
            expected_init = set(_legacy_expected_ids(db, a))
        all_rows = (
            db.query(HomeworkSubmission.person_id)
            .filter(HomeworkSubmission.assignment_id == a.id)
            .all()
        )
        managed = expected_init | {row[0] for row in all_rows}
        if any(pid not in mapping for pid in managed):
            raise LinkVersionConflict(
                "该批次含本工作台无权管理的成员，跨域删除被拒绝"
                "（整批删除仅数据归属域可发起）",
                details={"assignment_id": a.id},
            )
        conflicts = _revoke_conflicts(
            db, a, _projected_submissions(db, a, mapping)
        )
    else:
        # 源域：全批次（含全部成员）依赖检查
        conflicts = _revoke_conflicts(db, a, _projected_submissions(db, a, None))
    if conflicts:
        raise LinkVersionConflict(
            "批次存在后续评价编辑，删除被拒绝（请先确认冲突清单）",
            details={"assignment_id": a.id, "conflicts": conflicts},
        )
    revision = a.revision
    db.query(WsHomeworkCorrectionItem).filter(
        WsHomeworkCorrectionItem.assignment_id == a.id
    ).delete(synchronize_session=False)
    db.query(WsHomeworkCorrectionRevision).filter(
        WsHomeworkCorrectionRevision.assignment_id == a.id
    ).delete(synchronize_session=False)
    db.query(HomeworkSubmission).filter(
        HomeworkSubmission.assignment_id == a.id
    ).delete(synchronize_session=False)
    db.query(WsStudentNote).filter(
        WsStudentNote.source == f"homework:{a.id}"
    ).delete(synchronize_session=False)
    db.delete(a)
    db.commit()
    return HomeworkDeleteResponse(
        success=True, assignment_id=a.id, status="deleted", revision=revision
    )


# ────────────────────────────── §2 列表 / 看板 / 学生事件流 ──────────────────────────────


def _list_item_of(
    db: Session, a: HomeworkAssignment, mapping: Optional[Dict[int, int]],
    day_flags: Optional[Dict[int, Dict[str, object]]] = None,
    prefetched_submissions: Optional[List[HomeworkSubmission]] = None,
    prefetched_legacy: Optional[List[int]] = None,
    prefetched_has_corr: Optional[bool] = None,
) -> HomeworkAssignmentListItem:
    expected_reader = _projected_expected(db, a, mapping, prefetched_legacy)
    _reader_ids, pairs, counts, eff_status, eff_eval = _assignment_status_counts(
        db, a, mapping, day_flags=day_flags,
        prefetched_submissions=prefetched_submissions,
        prefetched_legacy=prefetched_legacy,
    )
    rate, unavailable = _rate_stats_of(
        len(expected_reader),
        counts["submitted"],
        counts["missing"],
        counts["excused"],
    )
    excused_ids = [rid for rid, s in eff_status.items() if s == "excused"]
    missing_ids = [
        rid for rid, s in eff_status.items()
        if s == "missing" and a.subject != "考勤"
    ]
    attendance_ids = [
        rid for rid in eff_status
        if _attendance_of(eff_eval.get(rid))
        or (a.subject == "考勤" and eff_status[rid] == "missing")
    ]
    negative_ids = [
        rid for rid in eff_status
        if _evaluation_tone(eff_eval.get(rid)) == "negative"
    ]
    # 忘带名单与既有 4 类例外 ID 同一套 reader id 映射；仅作标注，不改任何计数口径
    forgot_ids = [rid for rid in eff_status if _forgot_of(eff_eval.get(rid))]
    has_corr = False
    if mapping is None:
        if prefetched_has_corr is not None:
            has_corr = bool(prefetched_has_corr)
        elif corr_svc.is_correction_assignment(a):
            has_corr = (
                db.query(WsHomeworkCorrectionItem.id)
                .filter(WsHomeworkCorrectionItem.assignment_id == a.id)
                .first()
                is not None
                or db.query(WsHomeworkCorrectionRevision.id)
                .filter(WsHomeworkCorrectionRevision.assignment_id == a.id)
                .first()
                is not None
            )
    return HomeworkAssignmentListItem(
        assignment_id=a.id,
        data_domain=a.data_domain,
        subject=a.subject,
        # homework_type 兼容保留：值 = content 或旧种类（历史说明）
        homework_type=_effective_content(a),
        content=a.content,
        assigned_date=a.assigned_date.isoformat(),
        due_date=a.due_date.isoformat() if a.due_date else None,
        revision=a.revision,
        status=a.status,
        attendance_count=len(attendance_ids),
        negative_count=len(negative_ids),
        expected_count=len(expected_reader),
        submitted=counts["submitted"],
        missing=counts["missing"],
        excused=counts["excused"],
        excused_ids=excused_ids,
        missing_ids=missing_ids,
        attendance_ids=attendance_ids,
        negative_ids=negative_ids,
        forgot_ids=forgot_ids,
        submission_rate=rate,
        rate_unavailable=unavailable,
        source=a.source,
        source_paper_version_id=a.source_paper_version_id if mapping is None else None,
        source_exam_event_id=a.source_exam_event_id,
        source_exam_name=a.source_exam_name,
        source_exam_date=a.source_exam_date.isoformat() if a.source_exam_date else None,
        correction_mode=a.correction_mode,
        source_paper_version_no=a.source_paper_version_no if mapping is None else None,
        source_paper_revision=a.source_paper_revision if mapping is None else None,
        source_paper_variant=a.source_paper_variant if mapping is None else None,
        has_correction_items=has_corr,
    )


@router.get("/homework/assignments", response_model=HomeworkAssignmentListResponse)
@domain_endpoint
def homework_assignments_list(
    mode: Optional[str] = None,
    class_id: Optional[int] = None,
    teaching_class_id: Optional[int] = None,
    academic_year_id: Optional[int] = None,
    subject: Optional[str] = None,
    homework_type: Optional[str] = None,
    from_date: Optional[str] = None,
    to_date: Optional[str] = None,
    limit: int = 100,
    offset: int = 0,
    db: Session = Depends(get_db),
):
    """分页列表（assigned_date 降序）：直读本域班 + 经共享门的对侧投影；
    含计数与 submission_rate（快照为空 → rate null + rate_unavailable）。
    2026-10-26 起只返回 active 批次：删除即物理删除，列表不再出现撤销
    记录（存量 revoked 行保留在库但不再下发）。"""
    if limit < 1 or offset < 0:
        raise InvalidScopeParam(
            "limit must be >= 1 and offset >= 0",
            details={"param": "limit"},
        )
    teacher_id = current_teacher_id(db)
    ctx = _resolve_hw_scope(
        db, teacher_id, mode, academic_year_id, class_id, teaching_class_id, subject
    )
    date_from = _parse_date(from_date, "from_date")
    date_to = _parse_date(to_date, "to_date")
    subject_f = (subject or "").strip() or None
    # #14 起筛选参数 homework_type 按"批次内容"匹配（_effective_content：
    # content 优先、历史种类回退），按种类筛选统计已取消
    type_f = (homework_type or "").strip() or None

    entries = []
    for a, mapping in _visible_assignments(db, ctx, active_only=True):
        if subject_f is not None and a.subject != subject_f:
            continue
        if type_f is not None and _effective_content(a) != type_f:
            continue
        if date_from is not None and a.assigned_date < date_from:
            continue
        if date_to is not None and a.assigned_date > date_to:
            continue
        entries.append((a, mapping))
    entries.sort(key=lambda item: (item[0].assigned_date, item[0].id), reverse=True)
    total = len(entries)
    page = entries[offset : offset + limit]
    day_flags = _day_exception_flags(db, ctx, [a.assigned_date for a, _m in page])
    # N+1 消除（2026-11-09 审查 P2-3）：对分页后的批次集合一次 IN 预取
    # 逐人行，migration 空快照批次再按域一次预取 legacy 名单，行装配
    # 路径（_list_item_of → _projected_submissions/_projected_expected）
    # 零每批查询；_day_exception_flags 本身是页内日期范围的批次+逐行
    # 查询，保持原样（口径共用，见 2026-10-26 按天映射）。预取结果对
    # 页内每个批次必有条目（空行批次为 []），.get(a.id) 为 None 仅可能
    # 出现在预取被禁用的测试回退路径，届时自动回退原逐批查询。
    subs_by_assignment = _submissions_by_assignment(db, [a.id for a, _m in page])
    legacy_by_assignment = _legacy_expected_ids_batch(db, [
        a for a, _m in page if not _parse_expected_ids(a.expected_members_json)
    ])
    owned_corr_ids = [a.id for a, m in page if m is None]
    corr_present_set: Set[int] = set()
    if owned_corr_ids:
        corr_present_set = {
            int(row[0])
            for row in db.query(WsHomeworkCorrectionItem.assignment_id)
            .filter(WsHomeworkCorrectionItem.assignment_id.in_(owned_corr_ids))
            .distinct()
            .all()
        } | {
            int(row[0])
            for row in db.query(WsHomeworkCorrectionRevision.assignment_id)
            .filter(WsHomeworkCorrectionRevision.assignment_id.in_(owned_corr_ids))
            .distinct()
            .all()
        }
    return HomeworkAssignmentListResponse(
        metadata=_metadata(ctx),
        total=total,
        items=[
            _list_item_of(
                db, a, mapping, day_flags.get(a.assigned_date),
                prefetched_submissions=subs_by_assignment.get(a.id),
                prefetched_legacy=legacy_by_assignment.get(a.id),
                prefetched_has_corr=(a.id in corr_present_set) if mapping is None else False,
            )
            for a, mapping in page
        ],
    )


@router.get("/homework/dashboard", response_model=HomeworkDashboardResponse)
@domain_endpoint
def homework_dashboard(
    mode: Optional[str] = None,
    class_id: Optional[int] = None,
    teaching_class_id: Optional[int] = None,
    academic_year_id: Optional[int] = None,
    subject: Optional[str] = None,
    homework_type: Optional[str] = None,
    group_by: Optional[str] = None,
    db: Session = Depends(get_db),
):
    """按期聚合（day=布置日，week=ISO 周一，month=月首）；rate 仅计有可靠分母的批次，
    组内全部无分母 → rate null + rate_unavailable。"""
    if group_by not in ("day", "week", "month"):
        raise InvalidScopeParam(
            "group_by must be 'day', 'week' or 'month'", details={"param": "group_by"}
        )
    teacher_id = current_teacher_id(db)
    ctx = _resolve_hw_scope(
        db, teacher_id, mode, academic_year_id, class_id, teaching_class_id, subject
    )
    subject_f = (subject or "").strip() or None
    type_f = (homework_type or "").strip() or None
    period_start, period_end = _current_semester_bounds(db, ctx.academic_year_id)

    def _label(d: date) -> str:
        if group_by == "day":
            return d.isoformat()
        if group_by == "week":
            monday = d - timedelta(days=d.weekday())
            return monday.isoformat()
        return d.replace(day=1).isoformat()

    groups: Dict[str, dict] = {}
    visible = []
    for a, mapping in _visible_assignments(db, ctx, active_only=True):
        if a.assigned_date < period_start or a.assigned_date > period_end:
            continue
        if subject_f is not None and a.subject != subject_f:
            continue
        if type_f is not None and _effective_content(a) != type_f:
            continue
        visible.append((a, mapping))
    day_flags = _day_exception_flags(db, ctx, [a.assigned_date for a, _m in visible])
    for a, mapping in visible:
        # ADR-023：被排除学生的应交与逐人行都不计入看板聚合
        skip_ids = _excluded_readers_of(db, a, mapping)
        expected_reader = [
            pid for pid in _projected_expected(db, a, mapping) if pid not in skip_ids
        ]
        _reader_ids, pairs, counts, _eff_s, _eff_e = _assignment_status_counts(
            db, a, mapping, skip_reader_ids=skip_ids,
            day_flags=day_flags.get(a.assigned_date),
        )
        neg_count = sum(
            1 for s, rid in pairs
            if rid not in skip_ids and _evaluation_tone(s.evaluation) == "negative"
        )
        denom = len(expected_reader) - counts["excused"]
        bucket = groups.setdefault(
            _label(a.assigned_date),
            {"assignments": 0, "submitted": 0, "missing": 0, "excused": 0,
             "negative_count": 0,
             "expected": 0, "rate_sub": 0, "rate_denom": 0,
             "computable": 0},
        )
        bucket["assignments"] += 1
        bucket["negative_count"] += neg_count
        for key in _PUBLIC_STATUSES:
            bucket[key] += counts[key]
        # expected_count = 组内各批次应交快照人数的真实合计（v2 契约债务：
        # 不再恒 0；快照为空的批次自然贡献 0，rate_unavailable 语义不变）
        bucket["expected"] += len(expected_reader)
        if expected_reader and denom > 0:
            bucket["computable"] += 1
            bucket["rate_denom"] += denom
            bucket["rate_sub"] += counts["submitted"]
    result = []
    for label in sorted(groups):
        b = groups[label]
        if b["computable"] == 0 or b["rate_denom"] <= 0:
            rate, unavailable = None, True
        else:
            rate, unavailable = round(b["rate_sub"] / b["rate_denom"], 4), False
        result.append(
            HomeworkDashboardGroup(
                label=label,
                assignments=b["assignments"],
                expected_count=b["expected"],
                submitted=b["submitted"],
                missing=b["missing"],
                excused=b["excused"],
                negative_count=b.get("negative_count", 0),
                submission_rate=rate,
                rate_unavailable=unavailable,
            )
        )
    return HomeworkDashboardResponse(
        metadata=_metadata(ctx),
        group_by=group_by,
        basis="day",
        groups=result,
    )


def _person_events(
    db: Session,
    ctx: WorkspaceContext,
    person_id: int,
    academic_year_id: Optional[int] = None,
    all_history: bool = False,
) -> Tuple[List[Tuple[HomeworkAssignment, HomeworkSubmission]], Dict[LineKey, List[HomeworkAssignment]]]:
    """该生（读域 person_id）的作业事件（active 批次，assigned_date 升序）
    及连缺线批次轴。

    - 直读：若显式指定 academic_year_id（且 not all_history）则严格过滤该学年；
      未指定学年或 all_history=True 时查全部学年（H05 跨学年跟人）。
      没有例外行时合成 submitted 事件，使后续全交批次能正确中断连续缺交。
    - 跨域：经共享门取关联班、link.subject 的批次，逐批次过
      _event_time_mapping 事件时点门（G01：作业后入班者看不到入班前
      批次的记录），person 经映射换算。
    - 连缺线轴：与事件同一可见性口径，收齐每条线（班主任 =（域, 班, 学科），
      教学 =（域, 班））范围内全部 active 批次（含该生无行的默认已交日），
      供 _streak_lines_of 按天判定使用。"""
    events: List[Tuple[HomeworkAssignment, HomeworkSubmission]] = []
    line_axis_map: Dict[LineKey, List[HomeworkAssignment]] = {}
    target_ay_id = None if all_history else academic_year_id
    direct_query = db.query(HomeworkAssignment).filter(
        HomeworkAssignment.data_domain == ctx.data_domain,
        HomeworkAssignment.status == "active",
    )
    if target_ay_id is not None:
        direct_query = direct_query.filter(
            HomeworkAssignment.academic_year_id == target_ay_id
        )
    direct_assignments = direct_query.all()
    if ctx.mode == "teaching":
        direct_assignments = [a for a in direct_assignments if a.subject == ctx.subject]
    for a in direct_assignments:
        line_axis_map.setdefault(_line_key_of(ctx.mode, a), []).append(a)
        row = db.query(HomeworkSubmission).filter(
            HomeworkSubmission.assignment_id == a.id,
            HomeworkSubmission.person_id == person_id,
        ).one_or_none()
        if row is None and person_id not in _effective_expected_ids(db, a):
            continue
        events.append((a, row or HomeworkSubmission(
            assignment_id=a.id,
            person_id=person_id,
            submission_status="submitted",
        )))
    other_domain = "teaching" if ctx.mode == "homeroom" else "homeroom"
    for link in _homework_share_links(db, ctx):
        other_class = (
            link.teaching_class_id if ctx.mode == "homeroom" else link.admin_class_id
        )
        cross_query = (
            db.query(HomeworkAssignment)
            .filter(
                HomeworkAssignment.data_domain == other_domain,
                HomeworkAssignment.class_ref_id == other_class,
                HomeworkAssignment.subject == link.subject,
                HomeworkAssignment.status == "active",
            )
        )
        if target_ay_id is not None:
            cross_query = cross_query.filter(
                HomeworkAssignment.academic_year_id == target_ay_id
            )
        cross = cross_query.all()
        for a in cross:
            mapping = _event_time_mapping(db, link, ctx, a)
            if mapping is None:
                continue
            line_axis_map.setdefault(_line_key_of(ctx.mode, a), []).append(a)
            init_id = {v: k for k, v in mapping.items()}.get(person_id)
            if init_id is None:
                continue
            row = db.query(HomeworkSubmission).filter(
                HomeworkSubmission.assignment_id == a.id,
                HomeworkSubmission.person_id == init_id,
            ).one_or_none()
            if row is None and init_id not in _effective_expected_ids(db, a):
                continue
            events.append((a, row or HomeworkSubmission(
                assignment_id=a.id,
                person_id=init_id,
                submission_status="submitted",
            )))
    events.sort(key=lambda item: (item[0].assigned_date, item[0].id))
    # 按天映射：该生当天其他批次登记的请假/出勤异常修正本行展示口径
    day_flags = _day_exception_flags(db, ctx, {a.assigned_date for a, _s in events})
    events = [
        (a, _adjusted_submission(
            a, person_id, s, day_flags.get(a.assigned_date, {}).get(person_id)
        ))
        for a, s in events
    ]
    return events, line_axis_map


def _person_events_for_members(
    db: Session,
    ctx: WorkspaceContext,
    person_ids: Sequence[int],
    academic_year_id: int,
) -> Dict[int, Tuple[List[Tuple[HomeworkAssignment, HomeworkSubmission]], Dict[LineKey, List[HomeworkAssignment]]]]:
    """B1 整班读取作业事件；口径沿用 _person_events，请求内共用批次与例外行。

    每个批次的应交名单只解析一次，旧迁移批次的事件日成员也只恢复一次。
    跨域映射仍经 G01 事件时点门，并按 link+日期复用同日结果。
    """
    ids = set(person_ids) & set(ctx.member_person_ids)
    result = {pid: ([], {}) for pid in ids}
    if not ids or not ctx.class_ids:
        return result

    direct_query = db.query(HomeworkAssignment).filter(
        HomeworkAssignment.data_domain == ctx.data_domain,
        HomeworkAssignment.class_ref_id.in_(list(ctx.class_ids)),
        HomeworkAssignment.academic_year_id == academic_year_id,
        HomeworkAssignment.status == "active",
    )
    if ctx.mode == "teaching":
        direct_query = direct_query.filter(HomeworkAssignment.subject == ctx.subject)
    direct = direct_query.all()

    cross: List[Tuple[HomeworkAssignment, Dict[int, int]]] = []
    other_domain = "teaching" if ctx.mode == "homeroom" else "homeroom"
    for link in _homework_share_links(db, ctx):
        other_class = link.teaching_class_id if ctx.mode == "homeroom" else link.admin_class_id
        assignments = db.query(HomeworkAssignment).filter(
            HomeworkAssignment.data_domain == other_domain,
            HomeworkAssignment.class_ref_id == other_class,
            HomeworkAssignment.academic_year_id == academic_year_id,
            HomeworkAssignment.subject == link.subject,
            HomeworkAssignment.status == "active",
        ).all()
        mapping_by_date: Dict[date, Optional[Dict[int, int]]] = {}
        for a in assignments:
            if a.assigned_date not in mapping_by_date:
                mapping_by_date[a.assigned_date] = _event_time_mapping(db, link, ctx, a)
            mapping = mapping_by_date[a.assigned_date]
            if mapping is not None:
                cross.append((a, mapping))

    assignment_ids = [a.id for a in direct] + [a.id for a, _ in cross]
    rows_by_assignment: Dict[int, Dict[int, HomeworkSubmission]] = {}
    # SQLite 的 IN 参数有上限；批次规模增长时仍保持查询数随批次数线性增长。
    for start in range(0, len(assignment_ids), 400):
        rows = db.query(HomeworkSubmission).filter(
            HomeworkSubmission.assignment_id.in_(assignment_ids[start:start + 400])
        ).all()
        for row in rows:
            rows_by_assignment.setdefault(row.assignment_id, {})[row.person_id] = row

    expected_by_assignment = {
        a.id: set(_effective_expected_ids(db, a))
        for a in [*direct, *(a for a, _ in cross)]
    }
    for a in direct:
        key = _line_key_of(ctx.mode, a)
        rows = rows_by_assignment.get(a.id, {})
        for pid in ids:
            events, axis = result[pid]
            axis.setdefault(key, []).append(a)
            row = rows.get(pid)
            if row is not None or pid in expected_by_assignment[a.id]:
                events.append((a, row or HomeworkSubmission(
                    assignment_id=a.id, person_id=pid, submission_status="submitted",
                )))

    for a, mapping in cross:
        key = _line_key_of(ctx.mode, a)
        rows = rows_by_assignment.get(a.id, {})
        expected = expected_by_assignment[a.id]
        # 发起域 ID → 读域 ID；未在事件日交集中的学生不能得到该批次事件。
        for source_id, reader_id in mapping.items():
            if reader_id not in ids:
                continue
            events, axis = result[reader_id]
            axis.setdefault(key, []).append(a)
            row = rows.get(source_id)
            if row is not None or source_id in expected:
                events.append((a, row or HomeworkSubmission(
                    assignment_id=a.id, person_id=source_id, submission_status="submitted",
                )))

    for events, _axis in result.values():
        events.sort(key=lambda item: (item[0].assigned_date, item[0].id))
    # 按天映射：每个学生当天其他批次登记的请假/出勤异常修正本行展示口径
    # （flags 以读域 person_id 为键；跨域行保留原 source person_id 不受影响）
    all_dates = {
        a.assigned_date
        for events, _axis in result.values()
        for a, _s in events
    }
    day_flags = _day_exception_flags(db, ctx, all_dates)
    for pid, (events, axis) in result.items():
        result[pid] = (
            [
                (a, _adjusted_submission(
                    a, pid, s, day_flags.get(a.assigned_date, {}).get(pid)
                ))
                for a, s in events
            ],
            axis,
        )
    return result


def _line_key_of(mode: str, a: HomeworkAssignment) -> LineKey:
    """批次所属连缺线的键：班主任按学科分线，教学按班单线（不分种类）。"""
    return (a.data_domain, a.class_ref_id, a.subject if mode == "homeroom" else None)


@router.get("/homework/students/{person_id}", response_model=HomeworkStudentResponse)
@domain_endpoint
def homework_student(
    person_id: int,
    mode: Optional[str] = None,
    class_id: Optional[int] = None,
    teaching_class_id: Optional[int] = None,
    academic_year_id: Optional[int] = None,
    all_history: bool = False,
    db: Session = Depends(get_db),
):
    """学生维度事件流 + streaks（画像页消费）。person 不在当前作用域名册
    → 404；无缺交/请假例外的应交批次按已交事件返回。显式指定 academic_year_id 时
    过滤该学年，未指定或 all_history=True 时返回全部历史学年。

    streaks 与 homework_warnings 完全同一套算法（_streak_lines_of）：
    班主任按学科分线（按天）取最大 current；教学按天单线（不分作业种类）；
    longest 取各线最大；basis 取胜出线的 basis。"""
    teacher_id = current_teacher_id(db)
    ctx = _resolve_hw_scope(
        db, teacher_id, mode, academic_year_id, class_id, teaching_class_id
    )
    if person_id not in ctx.member_person_ids:
        raise ResourceOutOfScope(
            "person not in current workspace scope", details={"person_id": person_id}
        )
    events, line_axis_map = _person_events(
        db, ctx, person_id, academic_year_id=academic_year_id, all_history=all_history
    )
    # 考勤批次不参与连缺统计（事件列表照常返回供档案展示）
    streak_events = [(a, s) for a, s in events if a.subject != "考勤"]
    legacy_ids = {
        a.id
        for axis in line_axis_map.values()
        for a in axis
        if not _parse_expected_ids(a.expected_members_json)
    }
    lines, line_conflicts = _streak_lines_of(ctx.mode, streak_events, line_axis_map, legacy_ids)
    if lines:
        winner = max(lines, key=lambda t: (t[0] or 0, t[2], t[4]))
        current, basis = winner[0], winner[1]
        longest = max(t[2] for t in lines)
    else:
        current, basis, longest = 0, "events", 0
    # 冲突日明细（两侧同日同学科登记打架）：按天列出两侧批次与状态，
    # 供档案卡提示核实；教学线维度为 None → 取该天事件的实际学科
    conflict_dims: Dict[date, Optional[str]] = dict(line_conflicts)
    conflicts: List[HomeworkConflictDay] = []
    for day in sorted(conflict_dims, reverse=True):
        day_events = [
            (a, s) for a, s in events
            if a.assigned_date == day
            and (conflict_dims[day] is None or a.subject == conflict_dims[day])
        ]
        if not day_events:
            continue
        conflicts.append(
            HomeworkConflictDay(
                date=day.isoformat(),
                subject=conflict_dims[day] or day_events[0][0].subject,
                batches=[
                    HomeworkConflictBatch(
                        assignment_id=a.id,
                        homework_type=_effective_content(a),
                        content=a.content,
                        data_domain=a.data_domain,
                        status=_effective_status(s),
                    )
                    for a, s in day_events
                ],
            )
        )
    return HomeworkStudentResponse(
        metadata=_metadata(ctx),
        person_id=person_id,
        name=q.names_for(db, [person_id]).get(person_id),
        events=[
            HomeworkStudentEvent(
                assignment_id=a.id,
                assigned_date=a.assigned_date.isoformat(),
                subject=a.subject,
                homework_type=_effective_content(a),
                content=a.content,
                status=_effective_status(s),
                evaluation=s.evaluation,
                data_domain=a.data_domain,
            )
            for a, s in events
        ],
        streaks=HomeworkStudentStreaks(
            current_missing_streak=current,
            streak_basis=basis,
            longest_missing_streak=longest,
        ),
        conflicts=conflicts,
    )


# ────────────────────────────── §3 预警时间轴 ──────────────────────────────


def _window_stats_of(
    evs: List[Tuple[HomeworkAssignment, HomeworkSubmission]],
    missing_events: List[Tuple[HomeworkAssignment, HomeworkSubmission]],
    start: date,
    end: date,
    days: int,
) -> HomeworkWindowStats:
    """C2/#15：窗口 ``[start, end]``（含头含尾）内按批统计缺交。

    - 机会数（分母）与提交率分母同一口径：应交且未豁免——请假、忘带、
      出勤异常行不计入分子分母；冲突日批次按已交处理，仍计一次机会；
    - 缺交数沿用冲突日剔除后的纯缺交行（与 missing_count 同口径）；
    - 机会数为 0 = 窗口内无应交登记（无登记），缺交率返回 null，
      绝不当作全交（空周不作全交）。"""
    opportunities = 0
    last_date: Optional[date] = None
    for a, s in evs:
        if not (start <= a.assigned_date <= end):
            continue
        if _effective_status(s) == "excused":
            continue
        if _attendance_of(s.evaluation) or _forgot_of(s.evaluation):
            continue
        opportunities += 1
        if last_date is None or a.assigned_date > last_date:
            last_date = a.assigned_date
    missing_n = sum(1 for a, _s in missing_events if start <= a.assigned_date <= end)
    return HomeworkWindowStats(
        days=days,
        missing_count=missing_n,
        opportunities=opportunities,
        missing_rate=round(missing_n / opportunities, 4) if opportunities else None,
        last_record_date=last_date.isoformat() if last_date else None,
        registered=opportunities > 0,
    )


WINDOW_NOTE = (
    "近 7/30 天窗口以最新作业批次日期为基准回溯（含当日）；缺交按批计，"
    "每份应交作业算一次机会；请假、忘带、出勤异常不计入缺交次数与机会数。"
    "机会数为 0 表示窗口内没有应交批次登记（无登记），不当作全交；"
    "缺交率 = 缺交批次 / 机会批次。次数与比例并列展示：次数增多时比例可能降低。"
)


@router.get("/homework/warnings", response_model=HomeworkWarningsResponse)
@domain_endpoint
def homework_warnings(
    mode: Optional[str] = None,
    class_id: Optional[int] = None,
    teaching_class_id: Optional[int] = None,
    academic_year_id: Optional[int] = None,
    subject: Optional[str] = None,
    homework_type: Optional[str] = None,
    min_missing: int = 2,
    min_streak: Optional[int] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    db: Session = Depends(get_db),
):
    """按人聚合缺交（事件维度，basis='events'）：missing_count /
    current_streak / 最近 5 条缺交。无缺交/请假例外的应交批次按已交，
    因而会中断此前的连续缺交。

    连续口径按天（与画像端点共用 _streak_lines_of，单一实现）：同日多批次
    先合并成天——任一缺交该天计 1、默认/显式已交清零停止、请假与出勤异常
    跳过；班主任按（域, 班, 学科）分线取最大 current，教学按（域, 班）单线
    （不分作业种类，streak_homework_type 恒 None）。2026-10-25 起冲突日按
    （域, 作业种类）配对：同日同学科**同种类**一侧缺交一侧已交才算冲突
    （不同种类=两份不同作业，缺交照实计数）。迁移的仅缺交历史批次
    没有 expected_members 快照时，班主任线按旧版保留下来的班级级日期轴
    计算并返回 basis='legacy_events'；教学线按天轴统一处理（当天仅 legacy
    批次无法核实 → 跳过）。本端点不计算 submission_rate。

    C2/#15：每个学生并列近 7/30 天缺交次数、机会数、缺交率与最近记录日期
    （按批口径，窗口以最新批次日期为基准回溯；无登记与零缺交分开，
    机会数为 0 的窗口不当作全交，见 WINDOW_NOTE 与 _window_stats_of）。
    """
    if min_missing < 1:
        raise InvalidScopeParam(
            "min_missing must be >= 1", details={"param": "min_missing"}
        )
    if min_streak is not None and min_streak < 1:
        raise InvalidScopeParam(
            "min_streak must be >= 1", details={"param": "min_streak"}
        )
    teacher_id = current_teacher_id(db)
    ctx = _resolve_hw_scope(
        db, teacher_id, mode, academic_year_id, class_id, teaching_class_id, subject
    )
    subject_f = (subject or "").strip() or None
    type_f = (homework_type or "").strip() or None
    default_start, default_end = _current_semester_bounds(db, ctx.academic_year_id)
    period_start = _parse_date(date_from, "date_from") or default_start
    period_end = _parse_date(date_to, "date_to") or default_end
    if period_start > period_end:
        raise InvalidScopeParam("date_from must not be after date_to", details={"date_from": date_from, "date_to": date_to})

    events_by_person: Dict[int, List[Tuple[HomeworkAssignment, HomeworkSubmission]]] = {}
    visible_rows: List[
        Tuple[HomeworkAssignment, List[Tuple[HomeworkSubmission, int]]]
    ] = []
    for a, mapping in _visible_assignments(db, ctx, active_only=True):
        if a.subject == "考勤":
            continue
        if a.assigned_date < period_start or a.assigned_date > period_end:
            continue
        if subject_f is not None and a.subject != subject_f:
            continue
        if type_f is not None and _effective_content(a) != type_f:
            continue
        projected_rows = _projected_submissions(db, a, mapping)
        row_by_reader = {rid: s for s, rid in projected_rows}
        expected_reader = _projected_expected(db, a, mapping)
        # ADR-023：排除学生的行不进入预警事件流与排行/连续轴，其他学生的
        # 连续判定不受其缺交日期影响（老版 respect_excluded 同口径）
        skip_ids = _excluded_readers_of(db, a, mapping)
        projected = list(projected_rows)
        for rid in expected_reader:
            if rid not in row_by_reader:
                projected.append((HomeworkSubmission(
                    assignment_id=a.id,
                    person_id=rid,
                    submission_status="submitted",
                ), rid))
        if skip_ids:
            projected = [(s, rid) for s, rid in projected if rid not in skip_ids]
        visible_rows.append((a, projected))
        for s, rid in projected:
            events_by_person.setdefault(rid, []).append((a, s))

    # 按天映射（2026-10-26）：当天其他批次（含本循环跳过的考勤批次）登记的
    # 请假/出勤异常，修正每人的行口径——请假行改 excused、其余行补注出勤
    # （2026-11-05 起已交行也标注，收交状态不翻转）。
    day_flags = _day_exception_flags(
        db, ctx, {a.assigned_date for a, _projected in visible_rows}
    )
    for rid, evs in events_by_person.items():
        events_by_person[rid] = [
            (a, _adjusted_submission(
                a, rid, s, day_flags.get(a.assigned_date, {}).get(rid)
            ))
            for a, s in evs
        ]

    # 连缺线批次轴与快照解析预计算（原实现把两件事放在「每学生 × 每维度」
    # 循环里，对同一 expected_members_json 反复 json.loads，班额大时是数万次
    # 重复解析）：每条连缺线的批次轴只收集一次，legacy 快照只解析一次。
    # 连缺线：班主任 =（域, 班, 学科）；教学 =（域, 班）按天单线，不分作业种类。
    line_axis_map: Dict[LineKey, List[HomeworkAssignment]] = {}
    legacy_assignment_ids: Set[int] = set()
    for a, _projected in visible_rows:
        line_axis_map.setdefault(_line_key_of(mode, a), []).append(a)
        if not _parse_expected_ids(a.expected_members_json):
            legacy_assignment_ids.add(a.id)

    students: List[HomeworkWarningStudent] = []
    # ADR-023：本域作用域班级中被排除统计的学生不进入任何预警清单
    # （缺交排行、负面评价、忘带）；其个人明细与相关性另走独立端点保留。
    scope_excluded = _stats_excluded_ids(db, ctx.data_domain, ctx.class_ids)
    roster_ids = sorted(
        (set(ctx.member_person_ids) | set(events_by_person.keys())) - scope_excluded
    )
    names = q.names_for(db, roster_ids)

    # 预警时间基准：以当前作业最新日期为时间轴基准点，无作业时以今日为准
    anchor_date = max((a.assigned_date for a, _ in visible_rows), default=date.today())

    # 人工解除记录（连续负面评价等）
    dismiss_notes = db.query(WsStudentNote).filter(
        WsStudentNote.data_domain == ctx.data_domain,
        WsStudentNote.person_id.in_(roster_ids),
        WsStudentNote.source.like("warning_dismissal:quality%"),
    ).all()
    dismissed_dates: Dict[int, date] = {}
    for note in dismiss_notes:
        if note.person_id not in dismissed_dates or note.date > dismissed_dates[note.person_id]:
            dismissed_dates[note.person_id] = note.date

    # 负面评价是与收交状态正交的独立预警。只沿本人“已交且有评价”
    # 的记录倒序判定；正面/中性评价打断，无评价不充当中性。
    # 退出机制：支持人工跟进解除。生效日及之前的历史负面不再计入连续段；
    # 若后续产生新负面且连续达到下限，则重新激活报警。
    quality: List[HomeworkAuxWarningStudent] = []
    for pid in roster_ids:
        cutoff = dismissed_dates.get(pid)
        evaluated = [
            (a, s)
            for a, s in sorted(
                events_by_person.get(pid, []),
                key=lambda item: (item[0].assigned_date, item[0].id),
            )
            if _effective_status(s) == "submitted"
            and _quality_text(s.evaluation)
            and (cutoff is None or a.assigned_date > cutoff)
        ]
        streak: List[Tuple[HomeworkAssignment, HomeworkSubmission]] = []
        for a, s in reversed(evaluated):
            if _evaluation_tone(s.evaluation) == "negative":
                streak.append((a, s))
            else:
                break
        if len(streak) >= 2:
            chronological = list(reversed(streak))
            quality.append(
                HomeworkAuxWarningStudent(
                    person_id=pid,
                    name=names.get(pid),
                    count=len(streak),
                    dates=[a.assigned_date.isoformat() for a, _s in chronological],
                    details=[_quality_text(s.evaluation) for _a, s in chronological],
                )
            )
    quality.sort(key=lambda item: (-item.count, item.name or "", item.person_id))

    # 忘带与出勤预警（忘带、没带、迟到、没来等）：
    # 来自旧特殊记录投影或日常作业行的明确录入，不与连续缺交/评价混算；
    # 自动冲刷：采用近 30 天滑动窗口（基于 anchor_date），30 天前的记录自然沉淀；支持人工解除。
    dismiss_forgot_notes = db.query(WsStudentNote).filter(
        WsStudentNote.data_domain == ctx.data_domain,
        WsStudentNote.person_id.in_(roster_ids),
        (
            WsStudentNote.source.like("warning_dismissal:forgot%")
            | WsStudentNote.source.like("warning_dismissal:attendance%")
        ),
    ).all()
    dismissed_forgot_dates: Dict[int, date] = {}
    for note in dismiss_forgot_notes:
        if note.person_id not in dismissed_forgot_dates or note.date > dismissed_forgot_dates[note.person_id]:
            dismissed_forgot_dates[note.person_id] = note.date

    forgot: List[HomeworkAuxWarningStudent] = []
    if roster_ids:
        visible_assignment_ids = {a.id for a, _projected in visible_rows}
        forgot_by_person: Dict[int, List[WsStudentNote]] = {}
        window_start = max(period_start, anchor_date - timedelta(days=30))
        for note in db.query(WsStudentNote).filter(
            WsStudentNote.data_domain == ctx.data_domain,
            WsStudentNote.person_id.in_(roster_ids),
            WsStudentNote.date >= window_start,
            WsStudentNote.date <= period_end,
            (
                WsStudentNote.source.like("migration:%")
                | WsStudentNote.source.like("homework:%")
            ),
        ).all():
            if note.source and note.source.startswith("homework:"):
                try:
                    if int(note.source.split(":", 1)[1]) not in visible_assignment_ids:
                        continue
                except ValueError:
                    continue
            if note.person_id in dismissed_forgot_dates and note.date <= dismissed_forgot_dates[note.person_id]:
                continue
            raw = f"{note.category or ''} {note.content or ''}"
            if note.content.startswith("[") and any(
                word in raw for word in ("忘带", "没带", "未带", "迟到", "没来", "早退", "旷课", "缺课", "缺席")
            ):
                forgot_by_person.setdefault(note.person_id, []).append(note)
        for pid, notes in forgot_by_person.items():
            if len(notes) < 3:
                continue
            ordered = sorted(notes, key=lambda note: (note.date, note.id))
            forgot.append(
                HomeworkAuxWarningStudent(
                    person_id=pid,
                    name=names.get(pid),
                    count=len(ordered),
                    dates=[note.date.isoformat() for note in ordered],
                    details=[note.content for note in ordered],
                )
            )
        forgot.sort(key=lambda item: (-item.count, item.name or "", item.person_id))
    for pid in roster_ids:
        evs = sorted(
            events_by_person.get(pid, []),
            key=lambda item: (item[0].assigned_date, item[0].id),
        )
        # 迟到、没来、忘带不计入连续缺交统计
        missing_events = [
            (a, s) for a, s in evs if _is_pure_missing(s)
        ]

        # 连续缺交按天口径（与画像端点共用 _streak_lines_of，单一实现）：
        # 2026-10-24 起跨域合并——班主任按学科、教学按单线，两侧批次同一
        # 条线；2026-10-25 起同日**同作业种类**一侧缺交另一侧已交 = 冲突日
        # （不同种类=两份不同作业，缺交照实计数），按已交处理并单列提示核实。
        # “全部所教班”只汇总结果，连续轴仍以实际归属班为边界；否则 B 班
        # 某日的事件会错误中断 A 班学生的连击。
        lines, line_conflicts = _streak_lines_of(mode, evs, line_axis_map, legacy_assignment_ids)
        conflict_dims: Dict[date, Optional[str]] = dict(line_conflicts)
        # 冲突日的缺交行不进计数与最近缺交证据（另一侧明确已交，不冤枉；
        # 录入阻断已挡新增，存量经 conflicts 提示人工修正）
        missing_events = [
            (a, s) for a, s in missing_events
            if not (
                a.assigned_date in conflict_dims
                and conflict_dims[a.assigned_date] in (None, a.subject)
            )
        ]
        if len(missing_events) < min_missing:
            continue

        # 优先展示最长的当前连续段（平手依次看最后事件日、纯缺交数、维度名）。
        reliable = [item for item in lines if item[0] is not None]
        if reliable:
            current, basis, _longest, streak_dimension, _last_date, _count = max(
                reliable,
                key=lambda item: (item[0] or 0, item[4], item[5], item[3] or ""),
            )
        else:
            current, basis, _longest, streak_dimension, _last_date, _count = max(
                lines,
                key=lambda item: (item[4], item[5], item[3] or ""),
            )
        if min_streak is not None and (current is None or current < min_streak):
            continue
        # C2/#15：近 7/30 天次数、机会数、比例与最近记录日期并列（按批口径；
        # 与全期 missing_count 同一套豁免与冲突日口径，见 _window_stats_of）。
        recent_7d = _window_stats_of(
            evs, missing_events,
            anchor_date - timedelta(days=6), anchor_date, 7,
        )
        recent_30d = _window_stats_of(
            evs, missing_events,
            anchor_date - timedelta(days=29), anchor_date, 30,
        )
        recent = [
            HomeworkRecentMissing(
                assignment_id=a.id,
                assigned_date=a.assigned_date.isoformat(),
                subject=a.subject,
                homework_type=_effective_content(a),
                content=a.content,
            )
            for a, _s in sorted(
                missing_events,
                key=lambda item: (item[0].assigned_date, item[0].id),
                reverse=True,
            )[:5]
        ]
        students.append(
            HomeworkWarningStudent(
                person_id=pid,
                name=names.get(pid),
                missing_count=len(missing_events),
                current_streak=current,
                streak_basis=basis,
                streak_subject=streak_dimension if mode == "homeroom" else None,
                # 教学改为按天单线后不再按作业种类标注维度
                streak_homework_type=None,
                recent_missing=recent,
                recent_7d=recent_7d,
                recent_30d=recent_30d,
                conflicts=[
                    HomeworkConflictBrief(
                        date=day.isoformat(),
                        subject=conflict_dims[day]
                        or next(
                            (a.subject for a, _s in evs if a.assigned_date == day),
                            "",
                        ),
                    )
                    for day in sorted(conflict_dims, reverse=True)
                ],
            )
        )
    students.sort(
        key=lambda s: (-s.missing_count, s.current_streak is None, -(s.current_streak or 0), s.person_id)
    )
    return HomeworkWarningsResponse(
        metadata=_metadata(ctx),
        basis="events",
        min_missing=min_missing,
        min_streak=min_streak,
        students=students,
        quality=quality,
        forgot=forgot,
        window_note=WINDOW_NOTE,
    )


@router.post("/homework/warnings/dismiss", response_model=HomeworkWarningDismissResponse)
@domain_endpoint
def dismiss_homework_warning(
    payload: HomeworkWarningDismissRequest,
    db: Session = Depends(get_db),
):
    """人工解除作业预警（当前主要支持 quality 连续负面评价）。
    写入 WsStudentNote，记录跟进日志并作为该生历史负面评价的截止点。
    """
    teacher_id = current_teacher_id(db)
    ctx = _resolve_hw_scope(
        db,
        teacher_id,
        payload.mode,
        payload.academic_year_id,
        payload.class_id,
        payload.teaching_class_id,
        payload.subject,
    )
    if payload.dismiss_date:
        d_date = _parse_date(payload.dismiss_date, "dismiss_date") or date.today()
    else:
        d_date = date.today()

    target_pid = payload.person_id
    if target_pid not in ctx.member_person_ids:
        existing_event = db.query(HomeworkSubmission).filter(
            HomeworkSubmission.person_id == target_pid
        ).first()
        if not existing_event:
            raise ResourceOutOfScope(
                "Student not found in current scope",
                details={"person_id": target_pid},
            )

    class_ref = ctx.class_ids[0] if ctx.class_ids else 0
    note = WsStudentNote(
        data_domain=ctx.data_domain,
        person_id=target_pid,
        date=d_date,
        category="谈话",
        content=f"[预警解除] {payload.warning_kind} 预警已跟进处理",
        source=f"warning_dismissal:{payload.warning_kind}:{class_ref}",
    )
    db.add(note)
    db.commit()
    return HomeworkWarningDismissResponse(
        ok=True,
        person_id=target_pid,
        warning_kind=payload.warning_kind,
        dismissed_date=d_date.isoformat(),
    )


# ────────────────────────────── §3.1 统计排除（ADR-023） ──────────────────────────────


def _exclusion_target_class(
    db: Session, teacher_id: int, mode: Optional[str],
    academic_year_id: Optional[int], class_id: Optional[int],
    teaching_class_id: Optional[int],
) -> Tuple[WorkspaceContext, int]:
    """解析排除管理的目标班：homeroom=当前绑定行政班；teaching=显式教学班
    （并集作用域无法定位单班名册，必须先选班）。"""
    if mode == "teaching" and teaching_class_id is None:
        raise InvalidScopeParam(
            "teaching_class_id is required to manage stats exclusion",
            details={"param": "teaching_class_id"},
        )
    ctx = _resolve_hw_scope(
        db, teacher_id, mode, academic_year_id, class_id, teaching_class_id
    )
    if mode == "teaching":
        if teaching_class_id not in ctx.class_ids:
            raise ResourceOutOfScope(
                "teaching class not in this workspace scope",
                details={"teaching_class_id": teaching_class_id},
            )
        return ctx, teaching_class_id
    return ctx, ctx.class_ids[0]


def _stats_exclusion_payload(
    db: Session, ctx: WorkspaceContext, target_class: int
) -> HomeworkStatsExclusionResponse:
    if ctx.mode == "homeroom":
        roster = q.homeroom_roster(db, target_class, ctx.as_of, ctx.academic_year_id)
    else:
        roster = q.teaching_roster(db, [target_class], ctx.as_of, ctx.academic_year_id)
    excluded = _stats_excluded_ids(db, ctx.data_domain, [target_class])
    return HomeworkStatsExclusionResponse(
        metadata=_metadata(ctx),
        data_domain=ctx.data_domain,
        class_ref_id=target_class,
        entries=[
            HomeworkStatsExclusionEntry(
                person_id=item["person_id"],
                name=item["name"],
                alias=item.get("alias"),
                excluded=item["person_id"] in excluded,
            )
            for item in roster
        ],
    )


@router.get("/homework/stats-exclusion", response_model=HomeworkStatsExclusionResponse)
@domain_endpoint
def homework_stats_exclusion_list(
    mode: Optional[str] = None,
    class_id: Optional[int] = None,
    teaching_class_id: Optional[int] = None,
    academic_year_id: Optional[int] = None,
    db: Session = Depends(get_db),
):
    """当前班名册与排除状态（ADR-023）：排除=缺交不计入看板/排行/预警；
    相关性与个人明细保留。"""
    teacher_id = current_teacher_id(db)
    ctx, target_class = _exclusion_target_class(
        db, teacher_id, mode, academic_year_id, class_id, teaching_class_id
    )
    return _stats_exclusion_payload(db, ctx, target_class)


@router.put("/homework/stats-exclusion", response_model=HomeworkStatsExclusionResponse)
@domain_endpoint
def homework_stats_exclusion_set(
    req: HomeworkStatsExclusionSetRequest, db: Session = Depends(get_db)
):
    """开/关一个学生的统计排除（幂等；关闭=删除排除行，业务记录永不删除）。"""
    teacher_id = current_teacher_id(db)
    ctx, target_class = _exclusion_target_class(
        db, teacher_id, req.mode, req.academic_year_id, req.class_id,
        req.teaching_class_id,
    )
    if ctx.mode == "homeroom":
        roster = q.homeroom_roster(db, target_class, ctx.as_of, ctx.academic_year_id)
    else:
        roster = q.teaching_roster(db, [target_class], ctx.as_of, ctx.academic_year_id)
    if not any(item["person_id"] == req.person_id for item in roster):
        raise InvalidScopeParam(
            "person not in current roster of this class",
            details={"person_id": req.person_id},
        )
    if req.excluded:
        exists = (
            db.query(HomeworkStatsExclusion)
            .filter(
                HomeworkStatsExclusion.data_domain == ctx.data_domain,
                HomeworkStatsExclusion.class_ref_id == target_class,
                HomeworkStatsExclusion.identity_id == req.person_id,
            )
            .first()
        )
        if exists is None:
            db.add(HomeworkStatsExclusion(
                data_domain=ctx.data_domain,
                class_ref_id=target_class,
                identity_id=req.person_id,
            ))
    else:
        db.query(HomeworkStatsExclusion).filter(
            HomeworkStatsExclusion.data_domain == ctx.data_domain,
            HomeworkStatsExclusion.class_ref_id == target_class,
            HomeworkStatsExclusion.identity_id == req.person_id,
        ).delete(synchronize_session=False)
    db.commit()
    return _stats_exclusion_payload(db, ctx, target_class)


# ────────────────────────────── §4 相关性 ──────────────────────────────


def _exam_exists_in_domain(
    db: Session, data_domain: str, academic_year_id: int, exam_name: str
) -> bool:
    from app.db.workspace_models import ScoreFact

    return (
        db.query(ScoreFact.id)
        .filter(
            ScoreFact.data_domain == data_domain,
            ScoreFact.academic_year_id == academic_year_id,
            q.exam_predicate(db, ScoreFact, exam_name),
        )
        .limit(1)
        .first()
        is not None
    )


def _submission_rates_by_person(
    db: Session,
    ctx: WorkspaceContext,
    subject: str,
    homework_type: Optional[str],
    *,
    exclude_exam_name: Optional[str] = None,
) -> Tuple[Dict[int, float], int]:
    """X = 每人提交率：只计该人在应交快照内、未 excused 的批次；应交快照
    为空（分母不可用）的批次整批剔除并计数（响应 caveats 注明）。
    #14 起 homework_type 参数按"批次内容"匹配（_effective_content）。
    #25 (E2) 起排除本场考试关联的考后订正批次（不混入考前作业）。"""
    contrib: Dict[int, List[int]] = {}
    excluded = 0
    batch_list = []
    for a, mapping in _visible_assignments(db, ctx, active_only=True):
        if a.subject != subject:
            continue
        if homework_type is not None and _effective_content(a) != homework_type:
            continue
        if exclude_exam_name and is_post_exam_correction_for(
            db, a, exam_name=exclude_exam_name
        ):
            continue
        batch_list.append((a, mapping))
    day_flags = _day_exception_flags(db, ctx, [a.assigned_date for a, _m in batch_list])
    for a, mapping in batch_list:
        expected_init = set(_parse_expected_ids(a.expected_members_json))
        if not expected_init:
            excluded += 1
            continue
        pairs = _projected_submissions(db, a, mapping)
        row_by_reader = {rid: s for s, rid in pairs}
        expected_reader = _projected_expected(db, a, mapping)
        for rid in expected_reader:
            adjusted = _adjusted_submission(
                a, rid, row_by_reader.get(rid),
                day_flags.get(a.assigned_date, {}).get(rid),
            )
            status = _effective_status(adjusted)
            if status == "excused":
                continue
            contrib.setdefault(rid, []).append(1 if status == "submitted" else 0)
    return {
        pid: sum(vals) / len(vals) for pid, vals in contrib.items() if vals
    }, excluded


@router.get("/homework/correlation", response_model=HomeworkCorrelationResponse)
@domain_endpoint
def homework_correlation(
    mode: Optional[str] = None,
    class_id: Optional[int] = None,
    teaching_class_id: Optional[int] = None,
    academic_year_id: Optional[int] = None,
    subject: Optional[str] = None,
    homework_type: Optional[str] = None,
    exam_name: Optional[str] = None,
    total_type: str = DEFAULT_TOTAL_TYPE,
    db: Session = Depends(get_db),
):
    """成绩 × 作业提交率 Pearson 相关（描述统计，绝不表述为因果）。

    - homeroom：Y = 指定 total_type 总分（homeroom 域该考试该人的值）
      降序名次；X = 作业提交率（subject 按参数过滤）。
    - teaching：Y = 该科单科本班名次（min-rank 同分同名次，独立实现不
      import analysis）；X 同上。
    成绩侧（G08，契约 §4 v2）一律经 q.readable_facts 统一可读事实入口：
    含经五条件门的对侧投影行与冲突保留规则；teaching 分支不得直连本域
    facts，否则 H-only 投影样本会丢失（pairs 假性为空、n=0）。"""
    teacher_id = current_teacher_id(db)
    subject = _non_empty(subject, "subject")
    exam = _non_empty(exam_name, "exam_name")
    ctx = _resolve_hw_scope(
        db, teacher_id, mode, academic_year_id, class_id, teaching_class_id,
        subject if mode == "teaching" else None,
    )

    y_by_person: Dict[int, float] = {}
    if ctx.mode == "homeroom":
        if not _exam_exists_in_domain(db, "homeroom", ctx.academic_year_id, exam):
            raise ResourceOutOfScope(
                "exam not found in homeroom domain", details={"exam_name": exam}
            )
        entries = q.readable_facts(db, ctx, exam_name=exam)
        y_by_person = {
            e.person_id: float(e.fact.score)
            for e in entries
            if e.fact.total_type == total_type and e.fact.score is not None
        }
    else:
        if not (
            _exam_exists_in_domain(db, "teaching", ctx.academic_year_id, exam)
            or _exam_exists_in_domain(db, "homeroom", ctx.academic_year_id, exam)
        ):
            raise ResourceOutOfScope(
                "exam not found in teaching domain", details={"exam_name": exam}
            )
        subject_scope = ctx.subject or subject
        entries = q.readable_facts(db, ctx, exam_name=exam)
        y_by_person = {
            e.person_id: float(e.fact.score)
            for e in entries
            if e.fact.total_type is None
            and e.fact.subject == subject_scope
            and e.fact.score is not None
        }
    y_ranks = _min_rank_desc(y_by_person)

    x_by_person, excluded = _submission_rates_by_person(
        db,
        ctx,
        subject,
        (homework_type or "").strip() or None,
        exclude_exam_name=exam,
    )
    caveats: List[str] = []
    if excluded:
        caveats.append(
            f"{excluded} 个作业批次因应交快照为空（分母不可用）被剔除，未计入提交率"
        )

    pairs_raw = sorted(
        (
            (pid, x_by_person[pid], y_ranks[pid])
            for pid in ctx.member_person_ids
            if pid in x_by_person and pid in y_ranks
        ),
        key=lambda item: (item[2], item[0]),
    )
    names = q.names_for(db, [pid for pid, _x, _y in pairs_raw])
    n = len(pairs_raw)
    r: Optional[float] = None
    direction: Optional[str] = None
    if n < 5:
        caveats.append(f"配对样本数 n={n} < 5，r 不可计算")
    else:
        r = _pearson([x for _p, x, _y in pairs_raw], [y for _p, _x, y in pairs_raw])
        if r is None:
            caveats.append("提交率或名次零方差，r 不可计算")
        else:
            r = round(r, 4)
            # Y 是名次（越小越好）：提交率越高、名次数值越小（名次越好）
            # → submit_up_rank_up；反之 submit_up_rank_down。
            if r < 0:
                direction = "submit_up_rank_up"
            elif r > 0:
                direction = "submit_up_rank_down"
            else:
                caveats.append("提交率与名次无线性相关")
    caveats.append("相关性仅描述统计关联，不构成因果结论")
    return HomeworkCorrelationResponse(
        metadata=_metadata(ctx),
        pairs=[
            HomeworkCorrelationPair(
                person_id=pid, name=names.get(pid), x=round(x, 4), y=float(y)
            )
            for pid, x, y in pairs_raw
        ],
        n=n,
        r=r,
        direction=direction,
        caveats=caveats,
    )


# ────────────────────────────── §5 学期管理（H06） ──────────────────────────────


def _semester_entry(row: WsHomeworkSemester) -> HomeworkSemesterEntry:
    return HomeworkSemesterEntry(
        id=row.id,
        name=row.name,
        start_date=row.start_date.isoformat(),
        end_date=row.end_date.isoformat(),
        is_current=bool(row.is_current),
        mode=row.mode,
    )


def _derived_semester_entries(ay: AcademicYear) -> List[HomeworkSemesterEntry]:
    """无表数据时按学年日期二分推导上下学期（auto 模式，id=null）。"""
    total_days = (ay.end_date - ay.start_date).days
    mid = ay.start_date + timedelta(days=total_days // 2)
    today = date.today()
    entries = []
    for name, start, end in (
        ("上学期", ay.start_date, mid),
        ("下学期", mid + timedelta(days=1), ay.end_date),
    ):
        entries.append(
            HomeworkSemesterEntry(
                id=None,
                name=name,
                start_date=start.isoformat(),
                end_date=end.isoformat(),
                is_current=start <= today <= end,
                mode="auto",
            )
        )
    return entries


@router.get("/homework/current-semester", response_model=CurrentSemesterResponse)
@domain_endpoint
def get_current_semester(db: Session = Depends(get_db)):
    """Return the single application-wide current semester.

    An explicitly selected semester wins.  Before the user creates manual
    rows, fall back to the automatically derived semester for today's academic
    year (or the newest academic year when today is outside every configured
    year).
    """
    row = (
        db.query(WsHomeworkSemester)
        .filter(WsHomeworkSemester.is_current == 1)
        .order_by(WsHomeworkSemester.id.desc())
        .first()
    )
    if row is not None:
        ay = db.get(AcademicYear, row.academic_year_id)
        return CurrentSemesterResponse(
            id=row.id,
            academic_year_id=ay.id,
            academic_year_name=ay.name,
            name=row.name,
            start_date=row.start_date.isoformat(),
            end_date=row.end_date.isoformat(),
            mode=row.mode,
        )

    today = date.today()
    ay = (
        db.query(AcademicYear)
        .filter(AcademicYear.start_date <= today, AcademicYear.end_date >= today)
        .order_by(AcademicYear.start_date.desc(), AcademicYear.id.desc())
        .first()
        or db.query(AcademicYear)
        .order_by(AcademicYear.start_date.desc(), AcademicYear.id.desc())
        .first()
    )
    if ay is None:
        raise WorkspaceNotConfigured("no academic year configured")
    entries = _derived_semester_entries(ay)
    selected = next((item for item in entries if item.is_current), entries[0])
    return CurrentSemesterResponse(
        id=None,
        academic_year_id=ay.id,
        academic_year_name=ay.name,
        name=selected.name,
        start_date=selected.start_date,
        end_date=selected.end_date,
        mode="auto",
    )


def _check_semester_conflicts(
    db: Session,
    academic_year_id: int,
    name: str,
    start: date,
    end: date,
    exclude_id: Optional[int] = None,
) -> None:
    """同学年重名 / 日期重叠 → 422（H06：绝不 500，唯一键冲突先在应用层拒）。"""
    query = db.query(WsHomeworkSemester).filter(
        WsHomeworkSemester.academic_year_id == academic_year_id
    )
    if exclude_id is not None:
        query = query.filter(WsHomeworkSemester.id != exclude_id)
    for row in query.all():
        if row.name == name:
            raise InvalidScopeParam(
                "同学年下已存在同名学期", details={"name": name, "existing_id": row.id}
            )
        if start <= row.end_date and end >= row.start_date:
            raise InvalidScopeParam(
                "学期日期与既有学期重叠",
                details={
                    "existing_id": row.id,
                    "existing_name": row.name,
                    "existing_start": row.start_date.isoformat(),
                    "existing_end": row.end_date.isoformat(),
                },
            )


@router.get("/homework/semesters", response_model=HomeworkSemestersResponse)
@domain_endpoint
def list_homework_semesters(
    academic_year_id: Optional[int] = None, db: Session = Depends(get_db)
):
    """auto：该学年无表数据时按日期二分推导（id=null）；有手工/落库行则
    返回实际值（auto=false）。"""
    ay = q.resolve_year(db, academic_year_id)
    rows = (
        db.query(WsHomeworkSemester)
        .filter(WsHomeworkSemester.academic_year_id == ay.id)
        .order_by(WsHomeworkSemester.start_date.asc(), WsHomeworkSemester.id.asc())
        .all()
    )
    if not rows:
        return HomeworkSemestersResponse(
            academic_year_id=ay.id,
            academic_year_name=ay.name,
            auto=True,
            semesters=_derived_semester_entries(ay),
        )
    return HomeworkSemestersResponse(
        academic_year_id=ay.id,
        academic_year_name=ay.name,
        auto=False,
        semesters=[_semester_entry(row) for row in rows],
    )


@router.post("/homework/semesters", response_model=HomeworkSemestersResponse)
@domain_endpoint
def create_homework_semester(req: SemesterCreateRequest, db: Session = Depends(get_db)):
    ay = db.get(AcademicYear, req.academic_year_id)
    if ay is None:
        raise ResourceOutOfScope(
            "academic year not found",
            details={"academic_year_id": req.academic_year_id},
        )
    name = _non_empty(req.name, "name")
    start = _parse_date(req.start_date, "start_date", required=True)
    end = _parse_date(req.end_date, "end_date", required=True)
    if start > end:
        raise InvalidScopeParam(
            "start_date must not be after end_date", details={"param": "start_date"}
        )
    _check_semester_conflicts(db, ay.id, name, start, end)
    row = WsHomeworkSemester(
        academic_year_id=ay.id,
        name=name,
        start_date=start,
        end_date=end,
        is_current=0,
        mode="manual",
    )
    db.add(row)
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise InvalidScopeParam(
            "学期保存失败（同学年重名或数据冲突）", details={"name": name}
        )
    return HomeworkSemestersResponse(
        academic_year_id=ay.id,
        academic_year_name=ay.name,
        auto=False,
        semesters=[_semester_entry(row)],
    )


@router.put(
    "/homework/semesters/{semester_id}", response_model=HomeworkSemestersResponse
)
@domain_endpoint
def update_homework_semester(
    semester_id: int, req: SemesterUpdateRequest, db: Session = Depends(get_db)
):
    """手工改日期/名称；改过即 mode='manual'（保留可经 restore-auto 回自动）。"""
    row = db.get(WsHomeworkSemester, semester_id)
    if row is None:
        raise ResourceOutOfScope("semester not found", details={"id": semester_id})
    ay = db.get(AcademicYear, row.academic_year_id)
    name = _non_empty(req.name, "name") if req.name is not None else row.name
    start = (
        _parse_date(req.start_date, "start_date", required=True)
        if req.start_date is not None
        else row.start_date
    )
    end = (
        _parse_date(req.end_date, "end_date", required=True)
        if req.end_date is not None
        else row.end_date
    )
    if start > end:
        raise InvalidScopeParam(
            "start_date must not be after end_date", details={"param": "start_date"}
        )
    _check_semester_conflicts(
        db, row.academic_year_id, name, start, end, exclude_id=row.id
    )
    row.name = name
    row.start_date = start
    row.end_date = end
    row.mode = "manual"
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise InvalidScopeParam(
            "学期保存失败（同学年重名或数据冲突）", details={"id": semester_id}
        )
    return HomeworkSemestersResponse(
        academic_year_id=ay.id,
        academic_year_name=ay.name,
        auto=False,
        semesters=[_semester_entry(row)],
    )


@router.post(
    "/homework/semesters/{semester_id}/restore-auto",
    response_model=HomeworkSemesterRestoreResponse,
)
@domain_endpoint
def restore_semester_auto(semester_id: int, db: Session = Depends(get_db)):
    """回自动模式：丢弃手工日期（删手工行），响应操作前后对比（任务书
    简化口径：直接返回 before/after 对象）。"""
    row = db.get(WsHomeworkSemester, semester_id)
    if row is None:
        raise ResourceOutOfScope("semester not found", details={"id": semester_id})
    ay = db.get(AcademicYear, row.academic_year_id)
    before = _semester_entry(row)
    db.delete(row)
    db.commit()
    return HomeworkSemesterRestoreResponse(
        restored=True,
        before=before,
        after=_derived_semester_entries(ay),
    )


@router.put(
    "/homework/semesters/{semester_id}/current",
    response_model=HomeworkSemesterCurrentResponse,
)
@domain_endpoint
def set_current_semester(semester_id: int, db: Session = Depends(get_db)):
    """设当前学期：切换时旧 current 清零；重复设同一条 → 422（不 500）。"""
    row = db.get(WsHomeworkSemester, semester_id)
    if row is None:
        raise ResourceOutOfScope("semester not found", details={"id": semester_id})
    if row.is_current:
        raise InvalidScopeParam(
            "该学期已是当前学期，请勿重复设置",
            details={"id": row.id, "name": row.name},
        )
    # “当前学期”是整个应用的唯一当前范围，不是每个学年各自一条。
    for other in db.query(WsHomeworkSemester).all():
        other.is_current = 0
    row.is_current = 1
    db.commit()
    return HomeworkSemesterCurrentResponse(
        id=row.id, academic_year_id=row.academic_year_id, is_current=True
    )


# ────────────────────────────── §6 试卷订正与逐人题单快照（E2 / #25） ──────────────────────────────


def _resolve_correction_teaching_ctx(
    db: Session,
    academic_year_id: Optional[int],
    teaching_class_id: Optional[int],
    subject: Optional[str] = None,
) -> WorkspaceContext:
    """严格按教学班解析订正操作上下文，禁止无教学班/跨域回退。"""
    if teaching_class_id is None:
        raise InvalidScopeParam("请先选择具体的教学班")
    cls = db.get(TeachingClass, teaching_class_id)
    if cls is None:
        raise ResourceOutOfScope("教学班不存在或不在当前权限范围内")
    if academic_year_id is not None and cls.academic_year_id != academic_year_id:
        raise ResourceOutOfScope("教学班不属于当前所选学年")
    explicit_subject = (subject or "").strip() or None
    if explicit_subject is not None and cls.subject != explicit_subject:
        raise ResourceOutOfScope("教学班学科与请求学科不匹配")
    teacher_id = current_teacher_id(db)
    params, _s, _ids = q.build_teaching_params(
        db, cls.academic_year_id, cls.id, cls.subject
    )
    return resolve_workspace_context(db, teacher_id, "teaching", params)


def _load_owned_correction_assignment(
    db: Session,
    ctx: WorkspaceContext,
    assignment_id: int,
) -> HomeworkAssignment:
    """严守本班本科隔离：跨域投影、他班、他科一律 404，绝不泄露订正题单。"""
    a, mapping = _load_accessible_assignment(db, ctx, assignment_id)
    if (
        mapping is not None
        or a.data_domain != ctx.data_domain
        or a.class_ref_id not in ctx.class_ids
        or (ctx.mode == "teaching" and a.subject != ctx.subject)
    ):
        raise ResourceOutOfScope(
            "无权限读取或修改该订正批次题单",
            details={"assignment_id": assignment_id},
        )
    return a


def _existing_same_day_batches(
    db: Session,
    ctx: WorkspaceContext,
    subject: str,
    assigned_date: date,
) -> List[HomeworkAssignment]:
    return [
        a
        for a, _m in _visible_assignments(db, ctx, active_only=True)
        if a.subject == subject and a.assigned_date == assigned_date
    ]


@router.get("/homework/correction/papers")
@domain_endpoint
def homework_correction_papers(
    teaching_class_id: int = Query(...),
    academic_year_id: Optional[int] = Query(None),
    subject: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """列出当前教学班可用于布置订正的已导入试卷版本及既有订正批次。"""
    ctx = _resolve_correction_teaching_ctx(
        db, academic_year_id, teaching_class_id, subject
    )
    return corr_svc.list_correction_papers(db, ctx, teaching_class_id)


@router.post("/homework/correction/preview")
@domain_endpoint
def homework_correction_preview(
    req: HomeworkCorrectionPreviewRequest,
    db: Session = Depends(get_db),
):
    """从试卷或个人错题预览订正批次（零写入），返回逐人题单快照与排除原因。"""
    ctx = _resolve_correction_teaching_ctx(
        db, req.academic_year_id, req.teaching_class_id, req.subject
    )
    assigned_date = _parse_date(req.assigned_date, "assigned_date", required=True)
    due_date = _parse_date(req.due_date, "due_date")
    return corr_svc.create_correction_preview(
        db,
        ctx,
        teaching_class_id=req.teaching_class_id,
        paper_version_id=req.paper_version_id,
        correction_mode=req.correction_mode,
        unit_ids=req.unit_ids,
        identity_ids=req.identity_ids,
        include_zero_loss=bool(req.include_zero_loss),
        content=req.content,
        assigned_date=assigned_date,
        due_date=due_date,
        initial_status=(req.initial_status or "missing").strip(),
        expected_revision_counter=req.expected_revision_counter,
        reject_cross_side_fn=_reject_cross_side_conflict,
        existing_same_day_fn=_existing_same_day_batches,
    )


@router.post("/homework/correction/preview/{token}/cancel")
@domain_endpoint
def homework_correction_cancel_preview(
    token: str,
    db: Session = Depends(get_db),
):
    """取消未确认的订正预览凭据（零写入 homework 表，幂等）。"""
    return corr_svc.cancel_correction_preview(
        db, token, _resolve_correction_teaching_ctx
    )


@router.post("/homework/correction/confirm")
@domain_endpoint
def homework_correction_confirm(
    req: HomeworkCorrectionConfirmRequest,
    db: Session = Depends(get_db),
):
    """确认创建唯一订正批次，原子保存应交名单和逐人题单快照（幂等防重复/并发改分/转班）。"""
    teacher_id = current_teacher_id(db)
    return corr_svc.confirm_correction_preview(
        db,
        teacher_id,
        req.token,
        _resolve_correction_teaching_ctx,
        _reject_cross_side_conflict,
    )


@router.get("/homework/assignments/{assignment_id}/students/{person_id}/correction-items")
@domain_endpoint
def homework_student_correction_items_get(
    assignment_id: int,
    person_id: int,
    mode: Optional[str] = Query(None),
    class_id: Optional[int] = Query(None),
    teaching_class_id: Optional[int] = Query(None),
    academic_year_id: Optional[int] = Query(None),
    subject: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """查看某学生在指定订正批次中的冻结题单与独立逐题改对状态（严守本班本科权限）。"""
    teacher_id = current_teacher_id(db)
    ctx = _resolve_hw_scope(
        db, teacher_id, mode, academic_year_id, class_id, teaching_class_id, subject
    )
    a = _load_owned_correction_assignment(db, ctx, assignment_id)
    expected_ids = set(_parse_expected_ids(a.expected_members_json))
    in_expected = person_id in expected_ids
    sub_row = (
        db.query(HomeworkSubmission)
        .filter(
            HomeworkSubmission.assignment_id == a.id,
            HomeworkSubmission.person_id == person_id,
        )
        .one_or_none()
    )
    student_name = q.names_for(db, [person_id]).get(person_id)
    if in_expected or sub_row is not None:
        day_flags = _day_exception_flags(db, ctx, [a.assigned_date]).get(a.assigned_date)
        adjusted = _adjusted_submission(
            a, person_id, sub_row, (day_flags or {}).get(person_id)
        )
        sub_status = _effective_status(adjusted)
        sub_eval = _quality_text(adjusted.evaluation) or None
        sub_att = _attendance_of(adjusted.evaluation)
    else:
        sub_status = "removed"
        sub_eval = None
        sub_att = None
    return corr_svc.get_student_correction_items(
        db,
        a,
        person_id,
        student_name,
        sub_status,
        sub_eval,
        sub_att,
        in_expected_members=in_expected,
    )


@router.patch("/homework/assignments/{assignment_id}/students/{person_id}/correction-items")
@domain_endpoint
def homework_student_correction_items_patch(
    assignment_id: int,
    person_id: int,
    req: HomeworkCorrectionItemsPatchRequest,
    mode: Optional[str] = Query(None),
    class_id: Optional[int] = Query(None),
    teaching_class_id: Optional[int] = Query(None),
    academic_year_id: Optional[int] = Query(None),
    subject: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """更新某学生的逐题改对状态与备注（与交作业状态严格分离，绝不回写原成绩）。"""
    teacher_id = current_teacher_id(db)
    ctx = _resolve_hw_scope(
        db, teacher_id, mode, academic_year_id, class_id, teaching_class_id, subject
    )
    a = _load_owned_correction_assignment(db, ctx, assignment_id)
    return corr_svc.patch_student_correction_items(
        db,
        a,
        person_id,
        req.revision,
        [item.model_dump(exclude_unset=True) for item in req.items],
    )


@router.post("/homework/assignments/{assignment_id}/correction-sync/preview")
@domain_endpoint
def homework_correction_sync_preview(
    assignment_id: int,
    mode: Optional[str] = Query(None),
    class_id: Optional[int] = Query(None),
    teaching_class_id: Optional[int] = Query(None),
    academic_year_id: Optional[int] = Query(None),
    subject: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """重新核分后对比当前订正批次的增删与得分差异（零写入，需教师确认才同步）。"""
    teacher_id = current_teacher_id(db)
    ctx = _resolve_hw_scope(
        db, teacher_id, mode, academic_year_id, class_id, teaching_class_id, subject
    )
    a = _load_owned_correction_assignment(db, ctx, assignment_id)
    return corr_svc.preview_correction_regrade_sync(db, ctx, a)


@router.post("/homework/assignments/{assignment_id}/correction-sync/confirm")
@domain_endpoint
def homework_correction_sync_confirm(
    assignment_id: int,
    req: HomeworkCorrectionSyncConfirmRequest,
    mode: Optional[str] = Query(None),
    class_id: Optional[int] = Query(None),
    teaching_class_id: Optional[int] = Query(None),
    academic_year_id: Optional[int] = Query(None),
    subject: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """教师确认后同步重新核分差异，保留历史记录与已交状态。"""
    teacher_id = current_teacher_id(db)
    ctx = _resolve_hw_scope(
        db, teacher_id, mode, academic_year_id, class_id, teaching_class_id, subject
    )
    a = _load_owned_correction_assignment(db, ctx, assignment_id)
    return corr_svc.confirm_correction_regrade_sync(db, ctx, teacher_id, a, req.token)
