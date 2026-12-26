"""考后按需关联作业与知识点业务服务层（E3 / #26）。

核心约束：
- 对接 C1 批次（HomeworkAssignment / _visible_assignments / _assignment_status_counts）、
  C3 用途配置（homework_link 默认关闭，不回退 chat/.env）、D7 标准知识点目录与已确认考点；
- 平时保存日常作业零模型调用；未关联不影响任何提交率统计；
- 默认窗口：上次同科考试后到本场考试前；支持全学期（semester）与自选（custom）；
  截止日期未知单列，排除本场考后订正；优先复用明确题目与往期已确认考点 ID；
- 仅教师主动点击才调用 AI 批量建议（单次按批次调用，绝不逐生调用）；
  AI 只写入 confirm_state='suggested'，绝不替教师自动确认，绝不覆盖已确认关联；
- 侧栏支持确认、修改、忽略、撤销与本场排除（下次再考可复用或排除，不破坏历史场次）；
- 点题看批次：仅统计 confirmed 且未被本场排除的批次，同专题去重；
- 点学生：只返回该生实际应交考前练习批次与客观提交状态，附非推断声明，绝不推断错因或掌握度；
- 严禁新增作业种类或待复测任务。
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any, Optional, Sequence

from sqlalchemy.orm import Session

from app.analysis import kp_tracking as d7
from app.api import exam_events as events
from app.api import homework as hw
from app.core.context import WorkspaceContext, resolve_workspace_context
from app.core.errors import InvalidScopeParam, ResourceOutOfScope
from app.db.workspace_models import (
    AcademicYear,
    Enrollment,
    HomeworkAssignment,
    ScoreFact,
    TeachingClass,
    TeachingClassMember,
    TeachingExamScope,
    WsHomeworkKpLink,
    WsHomeworkKpLinkLog,
    WsHomeworkSemester,
    WsKnowledgePoint,
    WsKnowledgePointAlias,
    WsPaperClassImport,
    WsPaperHomeworkExclusion,
    WsPaperItemKpLink,
    WsPaperScoringItem,
    WsPaperVersion,
    WsStudentAlias,
    WsStudentIdentity,
)
from app.homework import correction as corr_svc
from app.homework import kp_link_ai as ai

VALID_WINDOW_MODES = ("since_last_exam", "semester", "custom")
_CORRECTION_SOURCES = frozenset({"correction", "paper_correction"})

STUDENT_HOMEWORK_DISCLAIMER = (
    "仅展示该生实际应交考前练习批次及客观提交状态；"
    "缺交不能推断该题做错，已交也不能推断已掌握。"
)
PAPER_HOMEWORK_DISCLAIMER = (
    "仅经人工确认的关联计入按题/按生回查；未关联不影响提交率统计，"
    "未确认、已忽略或已撤销项不计入。"
)


def _log_link_action(
    db: Session,
    *,
    assignment_id: int,
    kp_id: Optional[int],
    paper_version_id: Optional[int],
    action: str,
    actor_teacher_id: Optional[int],
    detail: dict[str, Any],
) -> None:
    db.add(
        WsHomeworkKpLinkLog(
            assignment_id=assignment_id,
            kp_id=kp_id,
            paper_version_id=paper_version_id,
            action=action,
            actor_teacher_id=actor_teacher_id,
            detail_json=detail,
        )
    )


def _parse_iso_date(value: Optional[str], param_name: str) -> Optional[date]:
    if value is None or not str(value).strip():
        return None
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError as exc:
        raise InvalidScopeParam(
            f"{param_name} 须为 YYYY-MM-DD 格式", details={"param": param_name}
        ) from exc


def _scoped_hw_context(
    db: Session,
    teacher_id: int,
    ctx: WorkspaceContext,
    pv: WsPaperVersion,
    teaching_class_id: Optional[int] = None,
) -> tuple[WorkspaceContext, list[int]]:
    """计算本场试卷在当前教师权限下的适用教学班与作业读取上下文。

    适用班 = 本卷已确认导入班 ∩ ctx.class_ids（本卷无导入时取 ctx.class_ids）；
    显式传入 teaching_class_id 时进一步收窄并校验在 ctx.class_ids 内。
    """
    allowed = list(ctx.class_ids or [])
    if teaching_class_id is not None:
        if teaching_class_id not in allowed:
            raise ResourceOutOfScope(
                "教学班不属于当前工作台范围",
                details={"teaching_class_id": teaching_class_id},
            )
        applicable = [teaching_class_id]
    else:
        imported_ids = [
            row[0]
            for row in db.query(WsPaperClassImport.teaching_class_id)
            .filter(
                WsPaperClassImport.paper_version_id == pv.id,
                WsPaperClassImport.status == "confirmed",
            )
            .distinct()
            .all()
        ]
        scoped_imported = [cid for cid in imported_ids if cid in allowed]
        applicable = scoped_imported if scoped_imported else allowed

    if not applicable:
        return ctx, []

    hw_ctx = resolve_workspace_context(
        db,
        teacher_id,
        "teaching",
        {
            "academic_year_id": ctx.academic_year_id,
            "teaching_class_id": applicable[0] if len(applicable) == 1 else list(applicable),
            "subject": pv.subject,
        },
    )
    return hw_ctx, applicable


def _semester_bounds_for_paper(
    db: Session,
    academic_year_id: int,
    exam_date: Optional[date],
) -> tuple[date, date]:
    """按试卷考试日期解析所属学期边界（避免第二学期激活后误把第二学期当成第一学期考前）。"""
    if exam_date is None:
        return hw._current_semester_bounds(db, academic_year_id)
    semesters = (
        db.query(WsHomeworkSemester)
        .filter(WsHomeworkSemester.academic_year_id == academic_year_id)
        .order_by(WsHomeworkSemester.start_date.asc(), WsHomeworkSemester.id.asc())
        .all()
    )
    for sem in semesters:
        if sem.start_date <= exam_date <= sem.end_date:
            return sem.start_date, sem.end_date
    prior = [sem for sem in semesters if sem.start_date <= exam_date]
    if prior:
        best = prior[-1]
        return best.start_date, best.end_date
    ay = db.get(AcademicYear, academic_year_id)
    if ay is not None:
        return ay.start_date, ay.end_date
    return hw._current_semester_bounds(db, academic_year_id)


def _find_prev_exam_date(
    db: Session,
    pv: WsPaperVersion,
    applicable_class_ids: Sequence[int],
) -> tuple[Optional[date], Optional[str]]:
    """查找同科同学年**适用班**中早于本场考试的最近一场考试日期与名称。"""
    if pv.exam_date is None:
        return None, None
    canon_cur_event = events.canonical_id(db, pv.exam_event_id) if pv.exam_event_id else None
    app_ids = set(applicable_class_ids)
    app_labels = {
        tc.label
        for tc in db.query(TeachingClass)
        .filter(TeachingClass.id.in_(list(app_ids)))
        .all()
        if tc.label
    } if app_ids else set()
    candidates: list[tuple[date, str]] = []

    # 1. WsPaperVersion（仅限适用班有已确认导入或存在 ScoreFact 的试卷）
    pv_ids_with_import: set[int] = set()
    sf_event_ids: set[int] = set()
    sf_teaching_exam_ids: set[int] = set()
    if app_ids:
        pv_ids_with_import = {
            r[0]
            for r in db.query(WsPaperClassImport.paper_version_id)
            .filter(
                WsPaperClassImport.teaching_class_id.in_(list(app_ids)),
                WsPaperClassImport.status == "confirmed",
            )
            .distinct()
            .all()
        }
        sf_meta_rows = (
            db.query(ScoreFact.exam_event_id, ScoreFact.teaching_exam_id)
            .filter(
                ScoreFact.data_domain == "teaching",
                ScoreFact.academic_year_id == pv.academic_year_id,
                ScoreFact.subject == pv.subject,
                ScoreFact.total_type.is_(None),
                ScoreFact.class_ref_id.in_(list(app_ids)),
            )
            .distinct()
            .all()
        )
        for ev_id, te_id in sf_meta_rows:
            if ev_id is not None:
                sf_event_ids.add(events.canonical_id(db, ev_id))
            if te_id is not None:
                sf_teaching_exam_ids.add(int(te_id))

    for other in (
        db.query(WsPaperVersion)
        .filter(
            WsPaperVersion.academic_year_id == pv.academic_year_id,
            WsPaperVersion.subject == pv.subject,
            WsPaperVersion.exam_date.isnot(None),
            WsPaperVersion.exam_date < pv.exam_date,
        )
        .all()
    ):
        if other.id == pv.id:
            continue
        other_canon = events.canonical_id(db, other.exam_event_id) if other.exam_event_id else None
        if canon_cur_event and other_canon == canon_cur_event:
            continue
        if app_ids:
            in_class = (other.id in pv_ids_with_import) or (
                other_canon is not None and other_canon in sf_event_ids
            )
            if not in_class:
                continue
        candidates.append((other.exam_date, other.exam_name))

    # 2. TeachingExamScope（仅限适用班命中的单科考试）
    for scope in (
        db.query(TeachingExamScope)
        .filter(
            TeachingExamScope.academic_year_id == pv.academic_year_id,
            TeachingExamScope.subject == pv.subject,
            TeachingExamScope.exam_date.isnot(None),
            TeachingExamScope.exam_date < pv.exam_date,
        )
        .all()
    ):
        scope_canon = events.canonical_id(db, scope.exam_event_id) if scope.exam_event_id else None
        if canon_cur_event and scope_canon == canon_cur_event:
            continue
        if app_ids:
            snap = scope.class_snapshot or []
            snap_hit = any(
                (isinstance(c, dict) and (
                    c.get("teaching_class_id") in app_ids
                    or (c.get("label") and c.get("label") in app_labels)
                ))
                or (isinstance(c, int) and c in app_ids)
                or (isinstance(c, str) and c in app_labels)
                for c in snap
            )
            in_class = (
                snap_hit
                or (scope.id in sf_teaching_exam_ids)
                or (scope_canon is not None and scope_canon in sf_event_ids)
            )
            if not in_class:
                continue
        candidates.append((scope.exam_date, scope.exam_name))

    # 3. ScoreFact（兜底：仅存在教学域成绩事实的上一场考试）
    if app_ids:
        sf_rows = (
            db.query(ScoreFact.exam_event_id, ScoreFact.exam_name, ScoreFact.exam_date)
            .filter(
                ScoreFact.data_domain == "teaching",
                ScoreFact.academic_year_id == pv.academic_year_id,
                ScoreFact.subject == pv.subject,
                ScoreFact.total_type.is_(None),
                ScoreFact.class_ref_id.in_(list(app_ids)),
                ScoreFact.exam_date.isnot(None),
                ScoreFact.exam_date < pv.exam_date,
            )
            .distinct()
            .all()
        )
        for ev_id, ev_name, ev_date in sf_rows:
            if canon_cur_event and ev_id:
                if events.canonical_id(db, ev_id) == canon_cur_event:
                    continue
            candidates.append((ev_date, ev_name))

    if not candidates:
        return None, None
    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return candidates[0]


def _compute_window(
    db: Session,
    pv: WsPaperVersion,
    applicable_class_ids: Sequence[int],
    window_mode: str,
    start_date_str: Optional[str],
    end_date_str: Optional[str],
) -> dict[str, Any]:
    if window_mode not in VALID_WINDOW_MODES:
        raise InvalidScopeParam(
            f"window_mode 仅支持 {', '.join(VALID_WINDOW_MODES)}",
            details={"param": "window_mode", "value": window_mode},
        )
    sem_start, sem_end = _semester_bounds_for_paper(db, pv.academic_year_id, pv.exam_date)
    prev_exam_date, prev_exam_name = _find_prev_exam_date(db, pv, applicable_class_ids)
    fallback_reason: Optional[str] = None

    if window_mode == "custom":
        sd = _parse_iso_date(start_date_str, "start_date")
        ed = _parse_iso_date(end_date_str, "end_date")
        if sd is None or ed is None:
            raise InvalidScopeParam("自选窗口须同时提供 start_date 与 end_date")
        if sd > ed:
            raise InvalidScopeParam("start_date 不能晚于 end_date")
        window_start, window_end = sd, ed
    elif window_mode == "semester":
        if pv.exam_date is not None:
            window_end = min(sem_end, pv.exam_date - timedelta(days=1))
            window_start = min(sem_start, window_end)
        else:
            window_start, window_end = sem_start, sem_end
            fallback_reason = "本场试卷未填写考试日期，已按当前学期范围展示。"
    else:  # since_last_exam (default)
        if pv.exam_date is None:
            window_start, window_end = sem_start, sem_end
            fallback_reason = "本场试卷未填写考试日期，已回落至当前学期范围。"
        else:
            window_end = pv.exam_date - timedelta(days=1)
            if prev_exam_date is not None:
                window_start = prev_exam_date + timedelta(days=1)
                if window_start > window_end:
                    # 连续两天考试等极端情形：仍保留合法边界并提示可切全学期
                    window_start = prev_exam_date
                    fallback_reason = "与上次同科考试日期相邻，窗口已缩窄，可切换「全学期」扩大查找。"
            else:
                window_start = sem_start
                if window_start > window_end:
                    window_start = window_end
                fallback_reason = "未找到更早的同科考试，起始日期已回落至当前学期开始。"

    return {
        "mode": window_mode,
        "start_date": window_start,
        "end_date": window_end,
        "semester_start": sem_start,
        "semester_end": sem_end,
        "prev_exam_date": prev_exam_date,
        "prev_exam_name": prev_exam_name,
        "fallback_reason": fallback_reason,
    }


def _is_current_paper_correction(
    db: Session,
    a: HomeworkAssignment,
    pv: WsPaperVersion,
    canon_cur_event: Optional[int],
) -> tuple[bool, Optional[str]]:
    """判定该作业批次是否属于本场考后订正（必须从考前练习候选中排除）。

    对齐 E2 (#25) 口径：仅明确标记为订正批次（source='correction'/'paper_correction'
    或 correction_mode 非空）才可能判定为订正；普通练习即使挂接 source_paper_version_id
    也不会被误判为本场考后订正。
    """
    is_corr = (
        corr_svc.is_correction_assignment(a)
        or (a.source or "") in _CORRECTION_SOURCES
    )
    if not is_corr:
        return False, None

    if a.source_paper_version_id is not None:
        if a.source_paper_version_id == pv.id:
            return True, "来源试卷指向本场试卷，属本场考后订正"
        other_pv = db.get(WsPaperVersion, a.source_paper_version_id)
        if other_pv is not None and canon_cur_event is not None and other_pv.exam_event_id:
            if events.canonical_id(db, other_pv.exam_event_id) == canon_cur_event:
                return True, "来源试卷与本场属同一考试事件，属本场考后订正"

    if corr_svc.is_post_exam_correction_for(
        db,
        a,
        exam_event_id=pv.exam_event_id,
        exam_name=pv.exam_name,
        exam_date=pv.exam_date,
    ):
        return True, "订正批次的关联考试与本场一致，属本场考后订正"

    if pv.exam_date is not None and a.assigned_date >= pv.exam_date:
        return True, "布置日期不早于本场考试的订正批次"
    return False, None


def _all_subject_kps_map(
    db: Session, subject: str
) -> tuple[dict[int, WsKnowledgePoint], dict[int, int], dict[int, list[str]]]:
    kps = (
        db.query(WsKnowledgePoint)
        .filter(WsKnowledgePoint.subject == subject)
        .all()
    )
    by_id = {k.id: k for k in kps}
    canon_map = {k.id: d7._resolve_canonical_kp_id(by_id, k.id) for k in kps}
    alias_rows = (
        db.query(WsKnowledgePointAlias)
        .filter(
            WsKnowledgePointAlias.subject == subject,
            WsKnowledgePointAlias.confirm_state == "confirmed",
        )
        .all()
    )
    aliases_by_kp: dict[int, list[str]] = defaultdict(list)
    for a in alias_rows:
        cid = canon_map.get(a.kp_id, a.kp_id)
        if a.alias_text not in aliases_by_kp[cid]:
            aliases_by_kp[cid].append(a.alias_text)
    return by_id, canon_map, aliases_by_kp


def _paper_confirmed_kps_info(
    db: Session,
    pv: WsPaperVersion,
    all_kps: dict[int, WsKnowledgePoint],
    canon_map: dict[int, int],
    aliases_by_kp: dict[int, list[str]],
) -> tuple[list[dict[str, Any]], dict[int, list[dict[str, Any]]]]:
    """返回 (本卷已确认考点汇总列表, {scoring_item_id: [已确认考点]})。"""
    items = (
        db.query(WsPaperScoringItem)
        .filter(WsPaperScoringItem.paper_version_id == pv.id)
        .order_by(WsPaperScoringItem.sort_order.asc(), WsPaperScoringItem.id.asc())
        .all()
    )
    items_by_id = {it.id: it for it in items}
    links = (
        db.query(WsPaperItemKpLink)
        .filter(
            WsPaperItemKpLink.paper_version_id == pv.id,
            WsPaperItemKpLink.confirm_state == "confirmed",
        )
        .order_by(WsPaperItemKpLink.role.asc(), WsPaperItemKpLink.id.asc())
        .all()
    )

    by_kp: dict[int, dict[str, Any]] = {}
    by_item: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for lk in links:
        it = items_by_id.get(lk.scoring_item_id)
        if it is None:
            continue
        cid = canon_map.get(lk.kp_id, lk.kp_id)
        kp = all_kps.get(cid)
        if kp is None or kp.status != "active":
            continue
        q_label = it.question_no or it.source_label
        if it.sub_no:
            q_label = f"{q_label}({it.sub_no})"
        if cid not in by_kp:
            by_kp[cid] = {
                "kp_id": kp.id,
                "kp_code": kp.kp_code,
                "canonical_name": kp.canonical_name,
                "domain": kp.domain,
                "disambiguation_note": kp.disambiguation_note,
                "aliases": aliases_by_kp.get(kp.id, []),
                "question_labels": [],
                "primary_questions": [],
                "secondary_questions": [],
                "scoring_item_ids": [],
            }
        if q_label not in by_kp[cid]["question_labels"]:
            by_kp[cid]["question_labels"].append(q_label)
        bucket = "primary_questions" if lk.role == "primary" else "secondary_questions"
        if q_label not in by_kp[cid][bucket]:
            by_kp[cid][bucket].append(q_label)
        if it.id not in by_kp[cid]["scoring_item_ids"]:
            by_kp[cid]["scoring_item_ids"].append(it.id)
        by_item[it.id].append(
            {
                "kp_id": kp.id,
                "kp_code": kp.kp_code,
                "canonical_name": kp.canonical_name,
                "domain": kp.domain,
                "role": lk.role,
            }
        )

    return list(by_kp.values()), by_item


def _build_paper_reuse_hints(
    db: Session,
    assignments: Sequence[HomeworkAssignment],
    current_pv_id: int,
    all_kps: dict[int, WsKnowledgePoint],
    canon_map: dict[int, int],
) -> dict[int, dict[str, Any]]:
    """对关联了**往期试卷**的批次，直接复用往期已确认考点（零模型调用）。"""
    ref_pv_ids = sorted(
        {
            a.source_paper_version_id
            for a in assignments
            if a.source_paper_version_id is not None and a.source_paper_version_id != current_pv_id
        }
    )
    if not ref_pv_ids:
        return {}
    ref_pvs = {
        p.id: p
        for p in db.query(WsPaperVersion).filter(WsPaperVersion.id.in_(ref_pv_ids)).all()
    }
    ref_items = {
        it.id: it
        for it in db.query(WsPaperScoringItem)
        .filter(WsPaperScoringItem.paper_version_id.in_(ref_pv_ids))
        .all()
    }
    ref_links = (
        db.query(WsPaperItemKpLink)
        .filter(
            WsPaperItemKpLink.paper_version_id.in_(ref_pv_ids),
            WsPaperItemKpLink.confirm_state == "confirmed",
        )
        .all()
    )
    kps_by_pv: dict[int, dict[int, dict[str, Any]]] = defaultdict(dict)
    for lk in ref_links:
        it = ref_items.get(lk.scoring_item_id)
        if it is None:
            continue
        cid = canon_map.get(lk.kp_id, lk.kp_id)
        kp = all_kps.get(cid)
        if kp is None or kp.status != "active":
            continue
        q_label = it.question_no or it.source_label
        if it.sub_no:
            q_label = f"{q_label}({it.sub_no})"
        bucket = kps_by_pv[lk.paper_version_id]
        if cid not in bucket:
            bucket[cid] = {
                "kp_id": kp.id,
                "kp_code": kp.kp_code,
                "canonical_name": kp.canonical_name,
                "domain": kp.domain,
                "question_labels": [],
            }
        if q_label not in bucket[cid]["question_labels"]:
            bucket[cid]["question_labels"].append(q_label)

    hints: dict[int, dict[str, Any]] = {}
    for a in assignments:
        pid = a.source_paper_version_id
        if pid is None or pid == current_pv_id:
            continue
        ref_pv = ref_pvs.get(pid)
        if ref_pv is None or ref_pv.subject != a.subject:
            continue
        hints[a.id] = {
            "paper_version_id": ref_pv.id,
            "exam_name": ref_pv.exam_name,
            "exam_date": ref_pv.exam_date.isoformat() if ref_pv.exam_date else None,
            "paper_variant": ref_pv.paper_variant,
            "confirmed_kps": list(kps_by_pv.get(ref_pv.id, {}).values()),
        }
    return hints


def _serialize_hw_kp_link(
    lk: WsHomeworkKpLink,
    all_kps: dict[int, WsKnowledgePoint],
    canon_map: dict[int, int],
    excl_keys: set[tuple[int, int]],
    current_pv_id: int,
) -> dict[str, Any]:
    cid = canon_map.get(lk.kp_id, lk.kp_id)
    kp = all_kps.get(cid) or all_kps.get(lk.kp_id)
    is_excluded = (lk.assignment_id, lk.kp_id) in excl_keys or (lk.assignment_id, cid) in excl_keys
    reused = bool(
        lk.confirm_state == "confirmed"
        and lk.suggested_for_paper_version_id is not None
        and lk.suggested_for_paper_version_id != current_pv_id
    )
    return {
        "link_id": lk.id,
        "assignment_id": lk.assignment_id,
        "kp_id": cid,
        "raw_kp_id": lk.kp_id,
        "kp_code": kp.kp_code if kp else "",
        "canonical_name": kp.canonical_name if kp else "",
        "domain": kp.domain if kp else None,
        "disambiguation_note": kp.disambiguation_note if kp else None,
        "confirm_state": lk.confirm_state,
        "source": lk.source,
        "suggested_for_paper_version_id": lk.suggested_for_paper_version_id,
        "evidence_excerpt": lk.evidence_excerpt,
        "reason": lk.reason,
        "matched_questions": list(lk.matched_questions_json or []),
        "material_excerpt": lk.material_excerpt,
        "reused_from_earlier_exam": reused,
        "excluded_for_this_paper": is_excluded,
        "counted_in_this_paper": bool(lk.confirm_state == "confirmed" and not is_excluded),
        "confirmed_at": lk.confirmed_at.isoformat() if lk.confirmed_at else None,
    }


def _collect_filtered_batches(
    db: Session,
    hw_ctx: WorkspaceContext,
    pv: WsPaperVersion,
    window: dict[str, Any],
) -> tuple[
    list[tuple[HomeworkAssignment, Optional[dict[int, int]]]],
    list[tuple[HomeworkAssignment, Optional[dict[int, int]]]],
    list[dict[str, Any]],
]:
    """过滤出 (有截止日候选批次, 截止未知单列批次, 被排除的本场考后订正)。"""
    canon_cur_event = events.canonical_id(db, pv.exam_event_id) if pv.exam_event_id else None
    ws, we = window["start_date"], window["end_date"]
    w_mode = window["mode"]

    candidate: list[tuple[HomeworkAssignment, Optional[dict[int, int]]]] = []
    unknown_due: list[tuple[HomeworkAssignment, Optional[dict[int, int]]]] = []
    excluded_corrections: list[dict[str, Any]] = []

    for a, mapping in hw._visible_assignments(db, hw_ctx, active_only=True):
        if a.subject != pv.subject or a.academic_year_id != pv.academic_year_id:
            continue
        is_corr, corr_reason = _is_current_paper_correction(db, a, pv, canon_cur_event)
        if is_corr:
            excluded_corrections.append(
                {
                    "assignment_id": a.id,
                    "content": hw._effective_content(a) or "无内容",
                    "assigned_date": a.assigned_date.isoformat(),
                    "due_date": a.due_date.isoformat() if a.due_date else None,
                    "source": a.source or "teacher",
                    "source_paper_version_id": a.source_paper_version_id,
                    "reason": corr_reason,
                }
            )
            continue

        if a.due_date is None:
            # 非自选模式下，明确在考试日及之后布置的批次不混入考前未知截止日列表
            if w_mode != "custom" and pv.exam_date is not None and a.assigned_date >= pv.exam_date:
                continue
            unknown_due.append((a, mapping))
        else:
            if ws <= a.due_date <= we:
                candidate.append((a, mapping))

    candidate.sort(key=lambda pair: (pair[0].due_date or pair[0].assigned_date, pair[0].id), reverse=True)
    unknown_due.sort(key=lambda pair: (pair[0].assigned_date, pair[0].id), reverse=True)
    return candidate, unknown_due, excluded_corrections


def _serialize_batch_entries(
    db: Session,
    hw_ctx: WorkspaceContext,
    pv: WsPaperVersion,
    entries: Sequence[tuple[HomeworkAssignment, Optional[dict[int, int]]]],
    all_kps: dict[int, WsKnowledgePoint],
    canon_map: dict[int, int],
    links_by_assignment: dict[int, list[WsHomeworkKpLink]],
    excl_keys: set[tuple[int, int]],
    reuse_hints: dict[int, dict[str, Any]],
) -> list[dict[str, Any]]:
    if not entries:
        return []
    day_flags_map = hw._day_exception_flags(db, hw_ctx, [a.assigned_date for a, _ in entries])
    subs_by_a = hw._submissions_by_assignment(db, [a.id for a, _ in entries])
    legacy_by_a = hw._legacy_expected_ids_batch(
        db, [a for a, _ in entries if not hw._parse_expected_ids(a.expected_members_json)]
    )

    out: list[dict[str, Any]] = []
    for a, mapping in entries:
        expected_reader = hw._projected_expected(db, a, mapping, legacy_by_a.get(a.id))
        _rids, _pairs, counts, _eff_s, _eff_e = hw._assignment_status_counts(
            db,
            a,
            mapping,
            day_flags=day_flags_map.get(a.assigned_date),
            prefetched_submissions=subs_by_a.get(a.id),
            prefetched_legacy=legacy_by_a.get(a.id),
        )
        rate, unavail = hw._rate_stats_of(
            len(expected_reader), counts["submitted"], counts["missing"], counts["excused"]
        )
        content_text = hw._effective_content(a)
        hint = reuse_hints.get(a.id)
        serialized_links = [
            _serialize_hw_kp_link(lk, all_kps, canon_map, excl_keys, pv.id)
            for lk in links_by_assignment.get(a.id, [])
        ]
        confirmed_count = sum(1 for lk in serialized_links if lk["counted_in_this_paper"])
        suggested_count = sum(1 for lk in serialized_links if lk["confirm_state"] == "suggested")
        out.append(
            {
                "assignment_id": a.id,
                "data_domain": a.data_domain,
                "subject": a.subject,
                "content": content_text,
                "assigned_date": a.assigned_date.isoformat(),
                "due_date": a.due_date.isoformat() if a.due_date else None,
                "due_unknown": a.due_date is None,
                "source": a.source or "teacher",
                "source_paper_version_id": a.source_paper_version_id,
                "bare_page_reference": (
                    ai.is_bare_page_reference(content_text)
                    and not bool(hint and hint.get("confirmed_kps"))
                ),
                "submission_stats": {
                    "expected_count": len(expected_reader),
                    "submitted": counts["submitted"],
                    "missing": counts["missing"],
                    "excused": counts["excused"],
                    "submission_rate": rate,
                    "rate_unavailable": unavail,
                },
                "links": serialized_links,
                "confirmed_link_count": confirmed_count,
                "suggested_link_count": suggested_count,
                "paper_reuse_hint": hint,
            }
        )
    return out


def list_paper_homework_workspace(
    db: Session,
    teacher_id: int,
    ctx: WorkspaceContext,
    paper_version_id: int,
    *,
    teaching_class_id: Optional[int] = None,
    window_mode: str = "since_last_exam",
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
) -> dict[str, Any]:
    """考前作业关联工作区主查询（纯本地读取，零模型调用）。"""
    pv = d7._load_paper_in_scope(db, ctx, paper_version_id)
    hw_ctx, applicable_class_ids = _scoped_hw_context(
        db, teacher_id, ctx, pv, teaching_class_id=teaching_class_id
    )
    window = _compute_window(db, pv, applicable_class_ids, window_mode, start_date, end_date)
    candidate_entries, unknown_due_entries, excluded_corrections = _collect_filtered_batches(
        db, hw_ctx, pv, window
    )

    all_kps, canon_map, aliases_by_kp = _all_subject_kps_map(db, pv.subject)
    confirmed_kps, _ = _paper_confirmed_kps_info(db, pv, all_kps, canon_map, aliases_by_kp)
    subject_catalog = d7.list_catalog(db, pv.subject, include_merged=False)["items"]

    all_entries = list(candidate_entries) + list(unknown_due_entries)
    all_aids = [a.id for a, _ in all_entries]
    links_by_a: dict[int, list[WsHomeworkKpLink]] = defaultdict(list)
    if all_aids:
        for lk in (
            db.query(WsHomeworkKpLink)
            .filter(WsHomeworkKpLink.assignment_id.in_(all_aids))
            .order_by(WsHomeworkKpLink.id.asc())
            .all()
        ):
            links_by_a[lk.assignment_id].append(lk)

    excl_keys = {
        (row.assignment_id, row.kp_id)
        for row in db.query(WsPaperHomeworkExclusion)
        .filter(WsPaperHomeworkExclusion.paper_version_id == pv.id)
        .all()
    }
    reuse_hints = _build_paper_reuse_hints(
        db, [a for a, _ in all_entries], pv.id, all_kps, canon_map
    )

    candidate_batches = _serialize_batch_entries(
        db, hw_ctx, pv, candidate_entries, all_kps, canon_map, links_by_a, excl_keys, reuse_hints
    )
    unknown_due_batches = _serialize_batch_entries(
        db, hw_ctx, pv, unknown_due_entries, all_kps, canon_map, links_by_a, excl_keys, reuse_hints
    )

    class_labels = {
        tc.id: tc.label
        for tc in db.query(TeachingClass)
        .filter(TeachingClass.id.in_(applicable_class_ids))
        .all()
    } if applicable_class_ids else {}

    # 供侧栏「按题看批次」选择题目
    paper_questions = []
    scoring_items = (
        db.query(WsPaperScoringItem)
        .filter(WsPaperScoringItem.paper_version_id == pv.id)
        .order_by(WsPaperScoringItem.sort_order.asc(), WsPaperScoringItem.id.asc())
        .all()
    )
    _, kps_by_item = _paper_confirmed_kps_info(db, pv, all_kps, canon_map, aliases_by_kp)
    for it in scoring_items:
        q_label = it.question_no or it.source_label
        if it.sub_no:
            q_label = f"{q_label}({it.sub_no})"
        paper_questions.append(
            {
                "scoring_item_id": it.id,
                "item_id": it.item_id,
                "question_label": q_label,
                "source_label": it.source_label,
                "confirmed_kps": kps_by_item.get(it.id, []),
            }
        )

    readiness = ai.get_homework_link_readiness(db).to_public_dict()

    return {
        "paper_version": {
            "id": pv.id,
            "exam_name": pv.exam_name,
            "exam_date": pv.exam_date.isoformat() if pv.exam_date else None,
            "paper_variant": pv.paper_variant,
            "subject": pv.subject,
        },
        "applicable_classes": [
            {"teaching_class_id": cid, "label": class_labels.get(cid, f"教学班#{cid}")}
            for cid in applicable_class_ids
        ],
        "window": {
            "mode": window["mode"],
            "start_date": window["start_date"].isoformat(),
            "end_date": window["end_date"].isoformat(),
            "semester_start": window["semester_start"].isoformat(),
            "semester_end": window["semester_end"].isoformat(),
            "prev_exam_date": window["prev_exam_date"].isoformat() if window["prev_exam_date"] else None,
            "prev_exam_name": window["prev_exam_name"],
            "fallback_reason": window["fallback_reason"],
        },
        "ai_readiness": readiness,
        "confirmed_kps": confirmed_kps,
        "catalog": subject_catalog,
        "has_confirmed_kps": len(confirmed_kps) > 0,
        "paper_questions": paper_questions,
        "candidate_batches": candidate_batches,
        "unknown_due_batches": unknown_due_batches,
        "excluded_corrections": excluded_corrections,
        "disclaimer": PAPER_HOMEWORK_DISCLAIMER,
    }


def _load_accessible_batch(
    db: Session,
    hw_ctx: WorkspaceContext,
    pv: WsPaperVersion,
    assignment_id: int,
) -> HomeworkAssignment:
    a, _mapping = hw._load_accessible_assignment(db, hw_ctx, assignment_id)
    if a.subject != pv.subject or a.academic_year_id != pv.academic_year_id or a.status != "active":
        raise ResourceOutOfScope(
            "作业批次不属于本场试卷的学科或已失效",
            details={"assignment_id": assignment_id},
        )
    return a


def _resolve_active_kp_in_subject(
    all_kps: dict[int, WsKnowledgePoint],
    canon_map: dict[int, int],
    kp_id: int,
) -> WsKnowledgePoint:
    if kp_id not in all_kps:
        raise ResourceOutOfScope(f"知识点 ID={kp_id} 不属于当前学科标准目录")
    cid = canon_map.get(kp_id, kp_id)
    kp = all_kps.get(cid)
    if kp is None or kp.status != "active":
        raise InvalidScopeParam("目标标准知识点未启用或已归档，不能关联")
    return kp


def create_manual_links(
    db: Session,
    teacher_id: int,
    ctx: WorkspaceContext,
    paper_version_id: int,
    *,
    assignment_id: int,
    kp_ids: Sequence[int],
    evidence_excerpt: Optional[str] = None,
    reason: Optional[str] = None,
    matched_questions: Optional[Sequence[str]] = None,
    teaching_class_id: Optional[int] = None,
) -> dict[str, Any]:
    """教师手工关联批次 ↔ 标准知识点（支持综合作业多考点，零模型调用）。"""
    pv = d7._load_paper_in_scope(db, ctx, paper_version_id)
    hw_ctx, _ = _scoped_hw_context(db, teacher_id, ctx, pv, teaching_class_id=teaching_class_id)
    a = _load_accessible_batch(db, hw_ctx, pv, assignment_id)

    if not kp_ids:
        raise InvalidScopeParam("请至少选择一个标准知识点")

    all_kps, canon_map, _ = _all_subject_kps_map(db, pv.subject)
    now = datetime.utcnow()
    clean_ev = (evidence_excerpt or "").strip()[:500] or None
    clean_reason = (reason or "").strip()[:500] or None
    clean_qs = [str(q).strip() for q in (matched_questions or []) if str(q).strip()][:30]

    saved: list[dict[str, Any]] = []
    seen: set[int] = set()
    for raw_kid in kp_ids:
        kp = _resolve_active_kp_in_subject(all_kps, canon_map, int(raw_kid))
        if kp.id in seen:
            continue
        seen.add(kp.id)

        existing = (
            db.query(WsHomeworkKpLink)
            .filter(
                WsHomeworkKpLink.assignment_id == a.id,
                WsHomeworkKpLink.kp_id == kp.id,
            )
            .one_or_none()
        )
        if existing is not None:
            existing.confirm_state = "confirmed"
            existing.source = "teacher"
            existing.suggested_for_paper_version_id = pv.id
            if clean_ev is not None:
                existing.evidence_excerpt = clean_ev
            if clean_reason is not None:
                existing.reason = clean_reason
            if clean_qs:
                existing.matched_questions_json = clean_qs
            existing.confirmed_by = teacher_id
            existing.confirmed_at = now
            existing.updated_at = now
            lk = existing
        else:
            lk = WsHomeworkKpLink(
                assignment_id=a.id,
                kp_id=kp.id,
                subject=pv.subject,
                confirm_state="confirmed",
                source="teacher",
                suggested_for_paper_version_id=pv.id,
                evidence_excerpt=clean_ev,
                reason=clean_reason,
                matched_questions_json=clean_qs or None,
                confirmed_by=teacher_id,
                confirmed_at=now,
            )
            db.add(lk)
            db.flush()

        _log_link_action(
            db,
            assignment_id=a.id,
            kp_id=kp.id,
            paper_version_id=pv.id,
            action="manual_confirm",
            actor_teacher_id=teacher_id,
            detail={"source": "teacher", "matched_questions": clean_qs},
        )
        saved.append(_serialize_hw_kp_link(lk, all_kps, canon_map, set(), pv.id))

    db.commit()
    return {"assignment_id": a.id, "saved_links": saved}


def reuse_paper_hints_for_batch(
    db: Session,
    teacher_id: int,
    ctx: WorkspaceContext,
    paper_version_id: int,
    *,
    assignment_id: int,
    kp_ids: Optional[Sequence[int]] = None,
    teaching_class_id: Optional[int] = None,
) -> dict[str, Any]:
    """把关联往期试卷的已确认考点直接确认为本批次关联（零模型调用）。"""
    pv = d7._load_paper_in_scope(db, ctx, paper_version_id)
    hw_ctx, _ = _scoped_hw_context(db, teacher_id, ctx, pv, teaching_class_id=teaching_class_id)
    a = _load_accessible_batch(db, hw_ctx, pv, assignment_id)

    all_kps, canon_map, _ = _all_subject_kps_map(db, pv.subject)
    hints = _build_paper_reuse_hints(db, [a], pv.id, all_kps, canon_map)
    hint = hints.get(a.id)
    if hint is None or not hint["confirmed_kps"]:
        raise InvalidScopeParam("该批次未关联含已确认考点的往期试卷")

    wanted = {canon_map.get(int(k), int(k)) for k in kp_ids} if kp_ids else None
    now = datetime.utcnow()
    saved: list[dict[str, Any]] = []
    for k in hint["confirmed_kps"]:
        kid = int(k["kp_id"])
        if wanted is not None and kid not in wanted:
            continue
        existing = (
            db.query(WsHomeworkKpLink)
            .filter(
                WsHomeworkKpLink.assignment_id == a.id,
                WsHomeworkKpLink.kp_id == kid,
            )
            .one_or_none()
        )
        qs = list(k.get("question_labels") or [])
        ev = f"复用往期试卷《{hint['exam_name']}》题 {', '.join(qs)}" if qs else f"复用往期试卷《{hint['exam_name']}》"
        if existing is not None:
            if existing.confirm_state == "confirmed":
                saved.append(_serialize_hw_kp_link(existing, all_kps, canon_map, set(), pv.id))
                continue
            existing.confirm_state = "confirmed"
            existing.source = "paper_reuse"
            existing.suggested_for_paper_version_id = hint["paper_version_id"]
            existing.evidence_excerpt = ev
            existing.reason = "来源试卷已确认考点直接复用"
            existing.matched_questions_json = qs or None
            existing.confirmed_by = teacher_id
            existing.confirmed_at = now
            existing.updated_at = now
            lk = existing
        else:
            lk = WsHomeworkKpLink(
                assignment_id=a.id,
                kp_id=kid,
                subject=pv.subject,
                confirm_state="confirmed",
                source="paper_reuse",
                suggested_for_paper_version_id=hint["paper_version_id"],
                evidence_excerpt=ev,
                reason="来源试卷已确认考点直接复用",
                matched_questions_json=qs or None,
                confirmed_by=teacher_id,
                confirmed_at=now,
            )
            db.add(lk)
            db.flush()

        _log_link_action(
            db,
            assignment_id=a.id,
            kp_id=kid,
            paper_version_id=pv.id,
            action="paper_reuse_confirm",
            actor_teacher_id=teacher_id,
            detail={"source_paper_version_id": hint["paper_version_id"], "questions": qs},
        )
        saved.append(_serialize_hw_kp_link(lk, all_kps, canon_map, set(), pv.id))

    db.commit()
    return {"assignment_id": a.id, "saved_links": saved}


def _collect_forbidden_student_identities(
    db: Session,
    applicable_class_ids: Sequence[int],
    *,
    batches: Sequence[HomeworkAssignment] = (),
    hw_ctx: Optional[WorkspaceContext] = None,
) -> tuple[set[str], set[str]]:
    """收集需要本地脱敏的学生姓名与短学号别名集合（含适用班、共享行政班及选中批次历史应交成员）。"""
    identity_ids: set[int] = set()
    if applicable_class_ids:
        identity_ids.update(
            r[0]
            for r in db.query(TeachingClassMember.identity_id)
            .filter(TeachingClassMember.teaching_class_id.in_(list(applicable_class_ids)))
            .distinct()
            .all()
        )

    admin_class_ids: set[int] = {
        a.class_ref_id for a in batches if a.data_domain == "homeroom" and a.class_ref_id
    }
    if hw_ctx is not None:
        for link in hw._homework_share_links(db, hw_ctx):
            if link.admin_class_id:
                admin_class_ids.add(link.admin_class_id)
    if admin_class_ids:
        identity_ids.update(
            r[0]
            for r in db.query(Enrollment.identity_id)
            .filter(Enrollment.admin_class_id.in_(list(admin_class_ids)))
            .distinct()
            .all()
        )

    # 覆盖选中批次历史应交成员（如已转出/退班学生）
    for a in batches:
        for raw_id in hw._parse_expected_ids(a.expected_members_json):
            try:
                identity_ids.add(int(raw_id))
            except (TypeError, ValueError):
                continue

    if not identity_ids:
        return set(), set()
    id_list = list(identity_ids)
    names = {
        r[0]
        for r in db.query(WsStudentIdentity.display_name)
        .filter(WsStudentIdentity.id.in_(id_list))
        .all()
        if r[0]
    }
    aliases = {
        str(r[0]).strip()
        for r in db.query(WsStudentAlias.alias_value)
        .filter(WsStudentAlias.identity_id.in_(id_list))
        .all()
        if r[0] and ai._is_propagatable_unlisted_id(str(r[0]))
    }
    return names, aliases


def _collect_forbidden_student_names(
    db: Session,
    applicable_class_ids: Sequence[int],
    *,
    batches: Sequence[HomeworkAssignment] = (),
    hw_ctx: Optional[WorkspaceContext] = None,
) -> set[str]:
    names, _aliases = _collect_forbidden_student_identities(
        db, applicable_class_ids, batches=batches, hw_ctx=hw_ctx
    )
    return names


def _prepare_ai_context(
    db: Session,
    teacher_id: int,
    ctx: WorkspaceContext,
    paper_version_id: int,
    *,
    assignment_ids: Sequence[int],
    materials_by_assignment: dict[int, str],
    teaching_class_id: Optional[int] = None,
    use_subject_catalog_fallback: bool = True,
    window_mode: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
) -> tuple[WsPaperVersion, dict[str, Any], dict[int, dict[str, Any]], dict[int, dict[str, Any]], dict[str, dict[str, Any]], dict[int, int], dict[int, WsKnowledgePoint]]:
    pv = d7._load_paper_in_scope(db, ctx, paper_version_id)
    hw_ctx, applicable_class_ids = _scoped_hw_context(
        db, teacher_id, ctx, pv, teaching_class_id=teaching_class_id
    )
    if not assignment_ids:
        raise InvalidScopeParam("请先选择至少一个待推荐的作业批次")

    allowed_window_aids: Optional[set[int]] = None
    if window_mode:
        window = _compute_window(db, pv, applicable_class_ids, window_mode, start_date, end_date)
        cand, unk, _ = _collect_filtered_batches(db, hw_ctx, pv, window)
        allowed_window_aids = {a.id for a, _ in cand} | {a.id for a, _ in unk}

    canon_cur_event = events.canonical_id(db, pv.exam_event_id) if pv.exam_event_id else None
    unique_aids = list(dict.fromkeys(int(aid) for aid in assignment_ids))
    batches: list[HomeworkAssignment] = []
    for aid in unique_aids:
        a = _load_accessible_batch(db, hw_ctx, pv, aid)
        is_corr, corr_reason = _is_current_paper_correction(db, a, pv, canon_cur_event)
        if is_corr:
            raise InvalidScopeParam(f"批次 #{aid}：{corr_reason}，不能作为考前作业参与推荐")
        if allowed_window_aids is not None and aid not in allowed_window_aids:
            raise InvalidScopeParam(
                f"批次 #{aid} 不在当前选定的时间窗口内，请重新勾选可见批次后再试",
                details={"assignment_id": aid, "window_mode": window_mode},
            )
        batches.append(a)

    all_kps, canon_map, aliases_by_kp = _all_subject_kps_map(db, pv.subject)
    confirmed_kps, _ = _paper_confirmed_kps_info(db, pv, all_kps, canon_map, aliases_by_kp)

    if confirmed_kps:
        catalog_items = confirmed_kps
        catalog_scope = "paper_confirmed"
    elif use_subject_catalog_fallback:
        raw_cat = d7.list_catalog(db, pv.subject, include_merged=False)["items"]
        catalog_items = [
            {
                "kp_id": item["id"],
                "kp_code": item["kp_code"],
                "canonical_name": item["canonical_name"],
                "domain": item.get("domain"),
                "disambiguation_note": item.get("disambiguation_note"),
                "aliases": [al["alias_text"] for al in (item.get("aliases") or []) if al.get("confirm_state") == "confirmed"],
                "question_labels": [],
            }
            for item in raw_cat
        ]
        catalog_scope = "subject_catalog"
    else:
        catalog_items = []
        catalog_scope = "paper_confirmed"

    reuse_hints = _build_paper_reuse_hints(db, batches, pv.id, all_kps, canon_map)
    forbidden_names, forbidden_ids = _collect_forbidden_student_identities(
        db, applicable_class_ids, batches=batches, hw_ctx=hw_ctx
    )

    batches_input = []
    for a in batches:
        batches_input.append(
            {
                "assignment_id": a.id,
                "content": hw._effective_content(a),
                "assigned_date": a.assigned_date.isoformat(),
                "due_date": a.due_date.isoformat() if a.due_date else None,
                "material_text": materials_by_assignment.get(a.id) or "",
                "linked_paper_hint": reuse_hints.get(a.id),
            }
        )

    preview = ai.build_ai_suggestion_preview(
        paper_version_id=pv.id,
        subject=pv.subject,
        batches_input=batches_input,
        candidate_catalog=catalog_items,
        catalog_scope=catalog_scope,
        forbidden_names=forbidden_names,
        forbidden_ids=forbidden_ids,
    )

    requested_batches = {
        b["assignment_id"]: b for b in preview["outbound_payload"]["batches"]
    }
    allowed_by_id = {int(k["kp_id"]): k for k in preview["outbound_payload"]["candidate_kps"]}
    allowed_by_code = {str(k["kp_code"]): k for k in preview["outbound_payload"]["candidate_kps"]}
    return pv, preview, requested_batches, allowed_by_id, allowed_by_code, canon_map, all_kps


def preview_ai_suggestions(
    db: Session,
    teacher_id: int,
    ctx: WorkspaceContext,
    paper_version_id: int,
    *,
    assignment_ids: Sequence[int],
    materials_by_assignment: Optional[dict[str, str]] = None,
    teaching_class_id: Optional[int] = None,
    use_subject_catalog_fallback: bool = True,
    window_mode: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
) -> dict[str, Any]:
    """生成 AI 批量建议脱敏预览（零模型调用）。"""
    mats = {int(k): str(v or "") for k, v in (materials_by_assignment or {}).items()}
    pv, preview, *_ = _prepare_ai_context(
        db,
        teacher_id,
        ctx,
        paper_version_id,
        assignment_ids=assignment_ids,
        materials_by_assignment=mats,
        teaching_class_id=teaching_class_id,
        use_subject_catalog_fallback=use_subject_catalog_fallback,
        window_mode=window_mode,
        start_date=start_date,
        end_date=end_date,
    )
    return {
        "paper_version_id": pv.id,
        "ai_readiness": ai.get_homework_link_readiness(db).to_public_dict(),
        **preview,
    }


def run_ai_batch_suggestions(
    db: Session,
    teacher_id: int,
    ctx: WorkspaceContext,
    paper_version_id: int,
    *,
    assignment_ids: Sequence[int],
    materials_by_assignment: Optional[dict[str, str]] = None,
    teaching_class_id: Optional[int] = None,
    use_subject_catalog_fallback: bool = True,
    window_mode: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
) -> dict[str, Any]:
    """仅教师主动点击时触发：单次按批次调用 homework_link 模型，结果仅存 suggested。"""
    readiness = ai.get_homework_link_readiness(db)
    if not readiness.configured or readiness.config is None:
        raise ai.HomeworkLinkAiError(
            "ai_purpose_not_configured",
            readiness.detail,
            status_code=400,
            retryable=False,
        )

    mats = {int(k): str(v or "") for k, v in (materials_by_assignment or {}).items()}
    pv, preview, requested_batches, allowed_by_id, allowed_by_code, canon_map, all_kps = (
        _prepare_ai_context(
            db,
            teacher_id,
            ctx,
            paper_version_id,
            assignment_ids=assignment_ids,
            materials_by_assignment=mats,
            teaching_class_id=teaching_class_id,
            use_subject_catalog_fallback=use_subject_catalog_fallback,
            window_mode=window_mode,
            start_date=start_date,
            end_date=end_date,
        )
    )
    if preview.get("blocked"):
        msgs = "；".join(b["message"] for b in preview.get("blocked_batches", []))
        raise ai.HomeworkLinkAiError(
            "prohibited_outbound_content",
            msgs or "检测到疑似学生成绩、收交明细或评价，已阻断出站。",
            status_code=422,
            retryable=False,
            details={"blocked_batches": preview.get("blocked_batches", [])},
        )
    if not allowed_by_id:
        raise InvalidScopeParam("当前没有可用的候选标准知识点目录，请先在 D7 知识点追踪中建目录或确认本卷考点")

    # 全部选中批次都属于“仅写页码且无材料”时，直接本地拦截，零模型调用
    non_bare = [b for b in requested_batches.values() if not b.get("insufficient_info")]
    if not non_bare:
        return {
            "paper_version_id": pv.id,
            "model_called": False,
            "suggested_created": 0,
            "skipped_confirmed": 0,
            "accepted_matches": [],
            "rejected_matches": [],
            "no_match_batches": [
                {
                    "assignment_id": aid,
                    "reason": "仅含页码且无补充材料，信息不足，已跳过模型调用且不强行匹配",
                }
                for aid in requested_batches
            ],
            "deid_warnings": preview["deid_warnings"],
            "payload_digest": preview["payload_digest"],
        }

    system_prompt = ai.build_homework_link_system_prompt()
    user_prompt = ai.build_homework_link_user_prompt(preview["outbound_payload"])
    raw_text = ai._invoke_homework_link_model(
        readiness.config, system_prompt, user_prompt
    )
    validated = ai.validate_ai_suggestions(
        raw_text=raw_text,
        requested_batches=requested_batches,
        allowed_kp_by_id=allowed_by_id,
        allowed_kp_by_code=allowed_by_code,
        canonical_resolver=canon_map,
    )

    created_links: list[dict[str, Any]] = []
    skipped_confirmed = 0
    for m in validated["accepted_matches"]:
        aid = int(m["assignment_id"])
        kid = int(m["kp_id"])
        existing = (
            db.query(WsHomeworkKpLink)
            .filter(
                WsHomeworkKpLink.assignment_id == aid,
                WsHomeworkKpLink.kp_id == kid,
            )
            .one_or_none()
        )
        if existing is not None and existing.confirm_state == "confirmed":
            skipped_confirmed += 1
            continue
        if existing is not None:
            existing.confirm_state = "suggested"
            existing.source = "ai"
            existing.suggested_for_paper_version_id = pv.id
            existing.evidence_excerpt = m["evidence_excerpt"]
            existing.reason = m["reason"]
            existing.matched_questions_json = m["matched_questions"] or None
            existing.material_excerpt = (m["material_excerpt"] or "")[:500] or None
            existing.updated_at = datetime.utcnow()
            lk = existing
        else:
            lk = WsHomeworkKpLink(
                assignment_id=aid,
                kp_id=kid,
                subject=pv.subject,
                confirm_state="suggested",
                source="ai",
                suggested_for_paper_version_id=pv.id,
                evidence_excerpt=m["evidence_excerpt"],
                reason=m["reason"],
                matched_questions_json=m["matched_questions"] or None,
                material_excerpt=(m["material_excerpt"] or "")[:500] or None,
            )
            db.add(lk)
            db.flush()

        _log_link_action(
            db,
            assignment_id=aid,
            kp_id=kid,
            paper_version_id=pv.id,
            action="ai_suggest",
            actor_teacher_id=teacher_id,
            detail={
                "model": readiness.model,
                "provider": readiness.provider,
                "payload_digest": preview["payload_digest"],
                "matched_questions": m["matched_questions"],
            },
        )
        created_links.append(_serialize_hw_kp_link(lk, all_kps, canon_map, set(), pv.id))

    db.commit()
    return {
        "paper_version_id": pv.id,
        "model_called": True,
        "suggested_created": len(created_links),
        "skipped_confirmed": skipped_confirmed,
        "accepted_matches": created_links,
        "rejected_matches": validated["rejected_matches"],
        "no_match_batches": validated["no_match_batches"],
        "deid_warnings": preview["deid_warnings"],
        "payload_digest": preview["payload_digest"],
    }


def _load_link_in_scope(
    db: Session,
    teacher_id: int,
    ctx: WorkspaceContext,
    link_id: int,
) -> tuple[WsHomeworkKpLink, HomeworkAssignment]:
    lk = db.get(WsHomeworkKpLink, link_id)
    if lk is None or lk.subject != ctx.subject:
        raise ResourceOutOfScope("关联记录不存在或不属于当前学科范围")
    a, _ = hw._load_accessible_assignment(db, ctx, lk.assignment_id)
    return lk, a


def transition_link_state(
    db: Session,
    teacher_id: int,
    ctx: WorkspaceContext,
    link_id: int,
    *,
    action: str,
    paper_version_id: Optional[int] = None,
) -> dict[str, Any]:
    """确认 / 忽略 / 撤销状态流转（全部写入审计日志）。"""
    lk, a = _load_link_in_scope(db, teacher_id, ctx, link_id)
    all_kps, canon_map, _ = _all_subject_kps_map(db, ctx.subject)
    now = datetime.utcnow()

    if action == "confirm":
        if lk.confirm_state == "confirmed":
            return _serialize_hw_kp_link(lk, all_kps, canon_map, set(), paper_version_id or lk.suggested_for_paper_version_id or 0)
        _resolve_active_kp_in_subject(all_kps, canon_map, lk.kp_id)
        lk.confirm_state = "confirmed"
        lk.confirmed_by = teacher_id
        lk.confirmed_at = now
        lk.updated_at = now
    elif action == "ignore":
        lk.confirm_state = "ignored"
        lk.updated_at = now
    elif action == "undo":
        prev = lk.confirm_state
        if prev == "confirmed":
            lk.confirm_state = "suggested" if lk.source in ("ai", "paper_reuse") else "revoked"
            lk.confirmed_by = None
            lk.confirmed_at = None
        elif prev == "ignored":
            lk.confirm_state = "suggested"
        elif prev == "revoked":
            lk.confirm_state = "confirmed"
            lk.confirmed_by = teacher_id
            lk.confirmed_at = now
        else:
            lk.confirm_state = "revoked"
        lk.updated_at = now
    else:
        raise InvalidScopeParam(f"未知操作：{action}")

    _log_link_action(
        db,
        assignment_id=a.id,
        kp_id=lk.kp_id,
        paper_version_id=paper_version_id or lk.suggested_for_paper_version_id,
        action=f"link_{action}",
        actor_teacher_id=teacher_id,
        detail={"new_state": lk.confirm_state, "source": lk.source},
    )
    db.commit()
    excl_keys: set[tuple[int, int]] = set()
    if paper_version_id:
        excl_keys = {
            (r.assignment_id, r.kp_id)
            for r in db.query(WsPaperHomeworkExclusion)
            .filter(
                WsPaperHomeworkExclusion.paper_version_id == paper_version_id,
                WsPaperHomeworkExclusion.assignment_id == a.id,
            )
            .all()
        }
    return _serialize_hw_kp_link(lk, all_kps, canon_map, excl_keys, paper_version_id or 0)


def update_link(
    db: Session,
    teacher_id: int,
    ctx: WorkspaceContext,
    link_id: int,
    *,
    kp_id: Optional[int] = None,
    evidence_excerpt: Optional[str] = None,
    reason: Optional[str] = None,
    matched_questions: Optional[Sequence[str]] = None,
    confirm_immediately: bool = False,
    paper_version_id: Optional[int] = None,
) -> dict[str, Any]:
    """修改关联的目标标准知识点/依据/对应考题；同批次同新考点冲突自动合并去重。"""
    lk, a = _load_link_in_scope(db, teacher_id, ctx, link_id)
    all_kps, canon_map, _ = _all_subject_kps_map(db, ctx.subject)
    now = datetime.utcnow()

    target_lk = lk
    if kp_id is not None:
        new_kp = _resolve_active_kp_in_subject(all_kps, canon_map, int(kp_id))
        if new_kp.id != lk.kp_id:
            dup = (
                db.query(WsHomeworkKpLink)
                .filter(
                    WsHomeworkKpLink.assignment_id == a.id,
                    WsHomeworkKpLink.kp_id == new_kp.id,
                )
                .one_or_none()
            )
            if dup is not None and dup.id != lk.id:
                # 合并去重：保留目标行，移除旧行
                dup.evidence_excerpt = (evidence_excerpt if evidence_excerpt is not None else lk.evidence_excerpt or dup.evidence_excerpt)
                dup.reason = (reason if reason is not None else lk.reason or dup.reason)
                if matched_questions is not None:
                    dup.matched_questions_json = [str(q).strip() for q in matched_questions if str(q).strip()][:30] or None
                if confirm_immediately:
                    dup.confirm_state = "confirmed"
                    dup.confirmed_by = teacher_id
                    dup.confirmed_at = now
                dup.updated_at = now
                old_kp_id = lk.kp_id
                db.delete(lk)
                target_lk = dup
                _log_link_action(
                    db,
                    assignment_id=a.id,
                    kp_id=new_kp.id,
                    paper_version_id=paper_version_id,
                    action="link_edit_merge",
                    actor_teacher_id=teacher_id,
                    detail={"merged_from_kp_id": old_kp_id, "to_kp_id": new_kp.id},
                )
            else:
                lk.kp_id = new_kp.id
                lk.source = "teacher"

    if evidence_excerpt is not None:
        target_lk.evidence_excerpt = str(evidence_excerpt).strip()[:500] or None
    if reason is not None:
        target_lk.reason = str(reason).strip()[:500] or None
    if matched_questions is not None:
        target_lk.matched_questions_json = [str(q).strip() for q in matched_questions if str(q).strip()][:30] or None
    if confirm_immediately:
        target_lk.confirm_state = "confirmed"
        target_lk.confirmed_by = teacher_id
        target_lk.confirmed_at = now
    target_lk.updated_at = now

    _log_link_action(
        db,
        assignment_id=a.id,
        kp_id=target_lk.kp_id,
        paper_version_id=paper_version_id or target_lk.suggested_for_paper_version_id,
        action="link_edit",
        actor_teacher_id=teacher_id,
        detail={"confirm_state": target_lk.confirm_state},
    )
    db.commit()
    return _serialize_hw_kp_link(target_lk, all_kps, canon_map, set(), paper_version_id or 0)


def set_paper_homework_exclusion(
    db: Session,
    teacher_id: int,
    ctx: WorkspaceContext,
    paper_version_id: int,
    *,
    assignment_id: int,
    kp_id: int,
    excluded: bool,
    reason: Optional[str] = None,
    teaching_class_id: Optional[int] = None,
) -> dict[str, Any]:
    """按本场试卷排除/恢复已确认的作业↔知识点关联（不影响历史场次）。"""
    pv = d7._load_paper_in_scope(db, ctx, paper_version_id)
    hw_ctx, _ = _scoped_hw_context(db, teacher_id, ctx, pv, teaching_class_id=teaching_class_id)
    a = _load_accessible_batch(db, hw_ctx, pv, assignment_id)
    all_kps, canon_map, _ = _all_subject_kps_map(db, pv.subject)
    canon_kp_id = canon_map.get(int(kp_id), int(kp_id))
    if canon_kp_id not in all_kps and int(kp_id) not in all_kps:
        raise ResourceOutOfScope("知识点不属于当前学科")

    equivalent_kp_ids = sorted(
        {raw_id for raw_id, c_id in canon_map.items() if c_id == canon_kp_id}
        | {canon_kp_id}
    )
    existing_rows = (
        db.query(WsPaperHomeworkExclusion)
        .filter(
            WsPaperHomeworkExclusion.paper_version_id == pv.id,
            WsPaperHomeworkExclusion.assignment_id == a.id,
            WsPaperHomeworkExclusion.kp_id.in_(equivalent_kp_ids),
        )
        .all()
    )
    if excluded:
        if not existing_rows:
            db.add(
                WsPaperHomeworkExclusion(
                    paper_version_id=pv.id,
                    assignment_id=a.id,
                    kp_id=canon_kp_id,
                    reason=(reason or "").strip()[:300] or None,
                    created_by=teacher_id,
                )
            )
        else:
            for row in existing_rows:
                row.reason = (reason or "").strip()[:300] or row.reason
    else:
        for row in existing_rows:
            db.delete(row)

    _log_link_action(
        db,
        assignment_id=a.id,
        kp_id=canon_kp_id,
        paper_version_id=pv.id,
        action="paper_exclude" if excluded else "paper_include",
        actor_teacher_id=teacher_id,
        detail={"excluded": excluded, "reason": (reason or "").strip() or None},
    )
    db.commit()
    return {
        "paper_version_id": pv.id,
        "assignment_id": a.id,
        "kp_id": canon_kp_id,
        "excluded": excluded,
    }


def _eligible_confirmed_batches_for_kps(
    db: Session,
    hw_ctx: WorkspaceContext,
    pv: WsPaperVersion,
    window: dict[str, Any],
    target_kp_ids: set[int],
    all_kps: dict[int, WsKnowledgePoint],
    canon_map: dict[int, int],
) -> tuple[list[dict[str, Any]], int]:
    """返回 (同专题去重后的已确认未排除批次, 未确认跳过计数)。"""
    if not target_kp_ids:
        return [], 0
    candidate_entries, unknown_due_entries, _ = _collect_filtered_batches(db, hw_ctx, pv, window)
    all_entries = list(candidate_entries) + list(unknown_due_entries)
    if not all_entries:
        return [], 0
    entry_by_id = {a.id: (a, mapping) for a, mapping in all_entries}
    all_aids = list(entry_by_id.keys())

    excl_keys = {
        (r.assignment_id, r.kp_id)
        for r in db.query(WsPaperHomeworkExclusion)
        .filter(
            WsPaperHomeworkExclusion.paper_version_id == pv.id,
            WsPaperHomeworkExclusion.assignment_id.in_(all_aids),
        )
        .all()
    }
    links = (
        db.query(WsHomeworkKpLink)
        .filter(WsHomeworkKpLink.assignment_id.in_(all_aids))
        .order_by(WsHomeworkKpLink.id.asc())
        .all()
    )

    unconfirmed_skipped = 0
    grouped_kps: dict[int, dict[int, dict[str, Any]]] = defaultdict(dict)
    for lk in links:
        cid = canon_map.get(lk.kp_id, lk.kp_id)
        if cid not in target_kp_ids:
            continue
        if lk.confirm_state != "confirmed":
            unconfirmed_skipped += 1
            continue
        if (lk.assignment_id, lk.kp_id) in excl_keys or (lk.assignment_id, cid) in excl_keys:
            continue
        kp = all_kps.get(cid)
        grouped_kps[lk.assignment_id][cid] = {
            "kp_id": cid,
            "kp_code": kp.kp_code if kp else "",
            "canonical_name": kp.canonical_name if kp else "",
            "domain": kp.domain if kp else None,
            "evidence_excerpt": lk.evidence_excerpt,
            "reason": lk.reason,
            "source": lk.source,
            "matched_questions": list(lk.matched_questions_json or []),
        }

    matched_entries = [entry_by_id[aid] for aid in grouped_kps.keys() if aid in entry_by_id]
    matched_entries.sort(
        key=lambda pair: (pair[0].due_date or pair[0].assigned_date, pair[0].id), reverse=True
    )
    if not matched_entries:
        return [], unconfirmed_skipped

    day_flags_map = hw._day_exception_flags(db, hw_ctx, [a.assigned_date for a, _ in matched_entries])
    subs_by_a = hw._submissions_by_assignment(db, [a.id for a, _ in matched_entries])
    legacy_by_a = hw._legacy_expected_ids_batch(
        db, [a for a, _ in matched_entries if not hw._parse_expected_ids(a.expected_members_json)]
    )

    out: list[dict[str, Any]] = []
    for a, mapping in matched_entries:
        expected_reader = hw._projected_expected(db, a, mapping, legacy_by_a.get(a.id))
        _rids, _pairs, counts, _eff_s, _eff_e = hw._assignment_status_counts(
            db,
            a,
            mapping,
            day_flags=day_flags_map.get(a.assigned_date),
            prefetched_submissions=subs_by_a.get(a.id),
            prefetched_legacy=legacy_by_a.get(a.id),
        )
        rate, unavail = hw._rate_stats_of(
            len(expected_reader), counts["submitted"], counts["missing"], counts["excused"]
        )
        out.append(
            {
                "assignment_id": a.id,
                "content": hw._effective_content(a),
                "assigned_date": a.assigned_date.isoformat(),
                "due_date": a.due_date.isoformat() if a.due_date else None,
                "due_unknown": a.due_date is None,
                "source": a.source or "teacher",
                "matched_kps": list(grouped_kps[a.id].values()),
                "submission_stats": {
                    "expected_count": len(expected_reader),
                    "submitted": counts["submitted"],
                    "missing": counts["missing"],
                    "excused": counts["excused"],
                    "submission_rate": rate,
                    "rate_unavailable": unavail,
                },
                "_assignment": a,
                "_mapping": mapping,
                "_day_flags": day_flags_map.get(a.assigned_date),
                "_prefetched_subs": subs_by_a.get(a.id),
                "_prefetched_legacy": legacy_by_a.get(a.id),
            }
        )
    return out, unconfirmed_skipped


def get_question_related_batches(
    db: Session,
    teacher_id: int,
    ctx: WorkspaceContext,
    paper_version_id: int,
    scoring_item_id: int,
    *,
    teaching_class_id: Optional[int] = None,
    window_mode: str = "since_last_exam",
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
) -> dict[str, Any]:
    """点题看批次：只返回本题已确认考点对应的、已确认且未本场排除的考前批次（同专题去重）。"""
    pv = d7._load_paper_in_scope(db, ctx, paper_version_id)
    it = db.get(WsPaperScoringItem, scoring_item_id)
    if it is None or it.paper_version_id != pv.id:
        raise ResourceOutOfScope("计分项不属于本场试卷")

    hw_ctx, applicable_class_ids = _scoped_hw_context(
        db, teacher_id, ctx, pv, teaching_class_id=teaching_class_id
    )
    window = _compute_window(db, pv, applicable_class_ids, window_mode, start_date, end_date)
    all_kps, canon_map, aliases_by_kp = _all_subject_kps_map(db, pv.subject)
    _, kps_by_item = _paper_confirmed_kps_info(db, pv, all_kps, canon_map, aliases_by_kp)
    item_kps = kps_by_item.get(it.id, [])
    target_kp_ids = {int(k["kp_id"]) for k in item_kps}

    q_label = it.question_no or it.source_label
    if it.sub_no:
        q_label = f"{q_label}({it.sub_no})"

    batches_raw, unconfirmed_skipped = _eligible_confirmed_batches_for_kps(
        db, hw_ctx, pv, window, target_kp_ids, all_kps, canon_map
    )
    batches = [
        {k: v for k, v in b.items() if not k.startswith("_")}
        for b in batches_raw
    ]

    return {
        "paper_version_id": pv.id,
        "scoring_item_id": it.id,
        "question_label": q_label,
        "source_label": it.source_label,
        "has_confirmed_kp": bool(item_kps),
        "confirmed_kps": item_kps,
        "window": {
            "mode": window["mode"],
            "start_date": window["start_date"].isoformat(),
            "end_date": window["end_date"].isoformat(),
        },
        "unconfirmed_skipped_count": unconfirmed_skipped,
        "batches": batches,
        "disclaimer": PAPER_HOMEWORK_DISCLAIMER,
    }


def get_student_related_homework_status(
    db: Session,
    teacher_id: int,
    ctx: WorkspaceContext,
    paper_version_id: int,
    identity_id: int,
    *,
    scoring_item_id: Optional[int] = None,
    teaching_class_id: Optional[int] = None,
    window_mode: str = "since_last_exam",
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
) -> dict[str, Any]:
    """点学生只看实际应交和客观提交状态（严禁推断错因或掌握度）。"""
    pv = d7._load_paper_in_scope(db, ctx, paper_version_id)
    hw_ctx, applicable_class_ids = _scoped_hw_context(
        db, teacher_id, ctx, pv, teaching_class_id=teaching_class_id
    )

    # 权限红线：严格校验该生属于适用教学班
    in_scope = (
        db.query(TeachingClassMember.id)
        .filter(
            TeachingClassMember.teaching_class_id.in_(applicable_class_ids),
            TeachingClassMember.identity_id == identity_id,
        )
        .first()
        if applicable_class_ids
        else None
    )
    if in_scope is None:
        raise ResourceOutOfScope(
            "学生不属于当前试卷适用教学班范围",
            details={"identity_id": identity_id},
        )
    identity = db.get(WsStudentIdentity, identity_id)
    window = _compute_window(db, pv, applicable_class_ids, window_mode, start_date, end_date)
    all_kps, canon_map, aliases_by_kp = _all_subject_kps_map(db, pv.subject)
    confirmed_kps, kps_by_item = _paper_confirmed_kps_info(db, pv, all_kps, canon_map, aliases_by_kp)

    if scoring_item_id is not None:
        it = db.get(WsPaperScoringItem, scoring_item_id)
        if it is None or it.paper_version_id != pv.id:
            raise ResourceOutOfScope("计分项不属于本场试卷")
        target_kp_ids = {int(k["kp_id"]) for k in kps_by_item.get(it.id, [])}
    else:
        target_kp_ids = {int(k["kp_id"]) for k in confirmed_kps}

    batches_raw, _ = _eligible_confirmed_batches_for_kps(
        db, hw_ctx, pv, window, target_kp_ids, all_kps, canon_map
    )

    expected_batches: list[dict[str, Any]] = []
    not_expected_count = 0
    for b in batches_raw:
        a: HomeworkAssignment = b["_assignment"]
        mapping: Optional[dict[int, int]] = b["_mapping"]
        prefetched_subs = b["_prefetched_subs"]
        prefetched_legacy = b["_prefetched_legacy"]
        day_flags = b["_day_flags"] or {}

        expected_reader = hw._projected_expected(db, a, mapping, prefetched_legacy)
        if identity_id not in expected_reader:
            not_expected_count += 1
            continue

        pairs = hw._projected_submissions(db, a, mapping, prefetched_subs)
        row_by_reader = {rid: s for s, rid in pairs}
        adjusted = hw._adjusted_submission(a, identity_id, row_by_reader.get(identity_id), day_flags.get(identity_id))
        status = hw._effective_status(adjusted)
        status_label = {"submitted": "已交", "missing": "缺交", "excused": "请假"}.get(status, status)

        expected_batches.append(
            {
                "assignment_id": a.id,
                "content": b["content"],
                "assigned_date": b["assigned_date"],
                "due_date": b["due_date"],
                "due_unknown": b["due_unknown"],
                "submission_status": status,
                "submission_status_label": status_label,
                "attendance_note": hw._attendance_of(adjusted.evaluation),
                "special_note": hw._special_note_of(adjusted.evaluation),
                "matched_kps": [
                    {
                        "kp_id": k["kp_id"],
                        "kp_code": k["kp_code"],
                        "canonical_name": k["canonical_name"],
                        "domain": k["domain"],
                    }
                    for k in b["matched_kps"]
                ],
            }
        )

    return {
        "paper_version_id": pv.id,
        "identity_id": identity_id,
        "student_name": identity.display_name if identity else f"学生#{identity_id}",
        "scoring_item_id": scoring_item_id,
        "window": {
            "mode": window["mode"],
            "start_date": window["start_date"].isoformat(),
            "end_date": window["end_date"].isoformat(),
        },
        "expected_batch_count": len(expected_batches),
        "not_expected_batch_count": not_expected_count,
        "batches": expected_batches,
        "disclaimer": STUDENT_HOMEWORK_DISCLAIMER,
    }
