"""订正批次核心业务逻辑（E2 / #25）。

职责：
1. 发现某教学班可用于布置订正的已导入试卷版本及既有订正批次；
2. 基于 E1 ``preview_paper_loss_lists`` 预览逐人题单快照并生成待确认 Token；
3. 原子确认订正批次（单批次多学生各自独立题单、幂等防重复、并发改分/转班拦截）；
4. 读取/更新单生逐题改对状态（与交作业状态 HomeworkSubmission 严格分离，绝不回写原成绩）；
5. 重新核分差异预览与教师确认同步（保留历史记录与已交状态，不静默变更）；
6. 考后订正判定（供考前作业统计/相关性窗口排除本场考后订正，E2 ↔ E3 约定来源字段）。
"""

from __future__ import annotations

import json
import secrets
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from sqlalchemy import or_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.analysis.item_stats import (
    compute_paper_item_stats,
    preview_paper_loss_lists,
)
from app.api import exam_events as events
from app.api.shared import _load_preview_batch
from app.core.context import WorkspaceContext
from app.core.errors import (
    DomainError,
    InvalidScopeParam,
    LinkVersionConflict,
    ResourceOutOfScope,
)
from app.db.workspace_models import (
    HomeworkAssignment,
    HomeworkSubmission,
    ImportBatch,
    TeachingClass,
    TeachingClassMember,
    WsHomeworkCorrectionItem,
    WsHomeworkCorrectionRevision,
    WsPaperClassImport,
    WsPaperVersion,
    WorkspaceExamEvent,
)

PREVIEW_TTL_MINUTES = 30
CORRECTION_KIND_PREVIEW = "homework_correction_preview"
CORRECTION_KIND_SYNC_PREVIEW = "homework_correction_sync_preview"
VALID_CORRECTION_MODES = ("personal_loss", "selected_units", "full_paper")
VALID_ITEM_STATUSES = ("pending", "corrected", "still_wrong")
VALID_INITIAL_STATUSES = ("missing", "submitted")


# ─────────────────────────── 考后订正判定（供考前作业窗口排除） ───────────────────────────


def is_correction_assignment(a: HomeworkAssignment) -> bool:
    """是否为订正批次（仅凭明确的 source='correction' 或 correction_mode 判定；
    普通练习即使关联 source_paper_version_id 也不视为订正）。"""
    return (
        (a.source or "") == "correction"
        or getattr(a, "correction_mode", None) is not None
    )


def _normalize_exam_selector(
    db: Session,
    exam_name: Optional[str],
    exam_event_id: Optional[int],
    exam_date: Optional[date],
) -> Tuple[Optional[int], Optional[str], Optional[date]]:
    """把 'event:<id>' / 'legacy:<name>|<date>' / 普通名称归一为 (canonical_event_id, name, date)。"""
    ev_id = exam_event_id
    name = (exam_name or "").strip() or None
    day = exam_date

    if name and name.startswith("event:"):
        try:
            raw_id = int(name[6:])
            ev_id = raw_id
            ev = db.get(WorkspaceExamEvent, events.canonical_id(db, raw_id))
            name = ev.exam_name if ev is not None else None
        except (TypeError, ValueError):
            name = None
    elif name and name.startswith("legacy:"):
        parts = name[7:].rsplit("|", 1)
        name = parts[0].strip() or None
        if len(parts) == 2 and parts[1].strip() and day is None:
            try:
                day = date.fromisoformat(parts[1].strip()[:10])
            except ValueError:
                pass

    if ev_id is not None:
        ev_id = events.canonical_id(db, int(ev_id))
        if name is None:
            ev = db.get(WorkspaceExamEvent, ev_id)
            if ev is not None:
                name = ev.exam_name

    return ev_id, name, day


def is_post_exam_correction_for(
    db: Session,
    assignment: HomeworkAssignment,
    *,
    exam_event_id: Optional[int] = None,
    exam_name: Optional[str] = None,
    exam_date: Optional[date] = None,
) -> bool:
    """判断某个作业批次是否为目标考试的「考后订正」批次。

    - 仅订正批次（source='correction' 或有明确 correction_mode）可能返回 True，
      普通练习即便挂接往期 source_paper_version_id 也不视为订正；
    - 优先按归并后的规范考试事件 ID（canonical_id）比对；
    - 否则按考试名称（source_exam_name）+ 兼容日期比对（任一缺日期视为名称匹配）。
    """
    if not is_correction_assignment(assignment):
        return False

    a_ev_id = getattr(assignment, "source_exam_event_id", None)
    a_name = (getattr(assignment, "source_exam_name", None) or "").strip() or None
    a_date = getattr(assignment, "source_exam_date", None)

    if a_ev_id is None and a_name is None:
        return False

    target_ev_id, target_name, target_date = _normalize_exam_selector(
        db, exam_name, exam_event_id, exam_date
    )

    if a_ev_id is not None and target_ev_id is not None:
        return events.canonical_id(db, int(a_ev_id)) == target_ev_id

    if a_name and target_name and a_name == target_name:
        if a_date is not None and target_date is not None:
            return a_date == target_date
        return True

    return False


def correction_exam_meta(db: Session, assignment: HomeworkAssignment) -> Optional[Dict[str, Any]]:
    """提取订正批次的考试关联元数据（供 student_homework 事件流缓存）。"""
    if not is_correction_assignment(assignment):
        return None
    a_ev_id = getattr(assignment, "source_exam_event_id", None)
    a_name = (getattr(assignment, "source_exam_name", None) or "").strip() or None
    a_date = getattr(assignment, "source_exam_date", None)
    if a_ev_id is None and a_name is None:
        return None
    return {
        "exam_event_id": events.canonical_id(db, int(a_ev_id)) if a_ev_id is not None else None,
        "exam_name": a_name,
        "exam_date": a_date,
    }


def matches_exam_meta(
    db: Session,
    meta: Optional[Dict[str, Any]],
    *,
    exam_key: Optional[str] = None,
    exam_name: Optional[str] = None,
    exam_date: Optional[date] = None,
) -> bool:
    """用缓存的 correction_exam_meta 与某场考试比对，避免循环中重复查库。"""
    if not meta:
        return False
    m_ev_id = meta.get("exam_event_id")
    m_name = meta.get("exam_name")
    m_date = meta.get("exam_date")

    t_ev_id: Optional[int] = None
    if exam_key and exam_key.startswith("event:"):
        try:
            t_ev_id = events.canonical_id(db, int(exam_key[6:]))
        except ValueError:
            t_ev_id = None

    if m_ev_id is not None and t_ev_id is not None:
        return int(m_ev_id) == int(t_ev_id)

    t_name = (exam_name or "").strip() or None
    if m_name and t_name and m_name == t_name:
        if m_date is not None and exam_date is not None:
            return m_date == exam_date
        return True

    return False


# ─────────────────────────── 权限与辅助工具 ───────────────────────────


def _require_owned_paper(
    db: Session,
    ctx: WorkspaceContext,
    paper_version_id: int,
    teaching_class_id: int,
) -> WsPaperVersion:
    """严格校验试卷版本归属当前教学工作台（同学年、同学科、该教学班有有效导入）。"""
    if ctx.mode != "teaching":
        raise ResourceOutOfScope("订正试卷关联仅限教学工作台使用")
    if teaching_class_id not in ctx.class_ids:
        raise ResourceOutOfScope("目标教学班不在当前工作台权限范围内")
    pv = db.get(WsPaperVersion, paper_version_id)
    if (
        pv is None
        or pv.status == "archived"
        or pv.academic_year_id != ctx.academic_year_id
        or pv.subject != ctx.subject
    ):
        raise ResourceOutOfScope("试卷版本不存在或不在当前学年学科范围内")
    active_imp = (
        db.query(WsPaperClassImport.id)
        .filter(
            WsPaperClassImport.paper_version_id == pv.id,
            WsPaperClassImport.teaching_class_id == teaching_class_id,
            WsPaperClassImport.status == "confirmed",
        )
        .first()
    )
    if active_imp is None:
        raise ResourceOutOfScope("当前教学班尚未导入该试卷版本的小题分")
    return pv


def _teaching_member_ids_on_date(
    db: Session,
    teaching_class_id: int,
    target_date: date,
) -> Set[int]:
    """查询某教学班在指定日期（如订正布置日）有效在班的学生身份集合。"""
    rows = (
        db.query(TeachingClassMember.identity_id)
        .filter(
            TeachingClassMember.teaching_class_id == teaching_class_id,
            TeachingClassMember.valid_from <= target_date,
            or_(
                TeachingClassMember.valid_to.is_(None),
                TeachingClassMember.valid_to >= target_date,
            ),
        )
        .all()
    )
    return {int(row[0]) for row in rows}


def _reconcile_selected_unit_ids(
    stats: Dict[str, Any],
    unit_ids: Optional[Sequence[str]],
) -> Tuple[List[str], List[Dict[str, Any]], List[str]]:
    """把订正快照保存的 selected_units 对齐到当前试卷修订版本的可用计分单元。

    典型场景：布置时某题组处于 group_whole（unit_id='group:<key>'），重新核分确认
    全部子题满分后，item_stats 切换为 children_confirmed 不再输出 group:<key>，
    此处自动展开为对应的有效子项 unit_id，避免同步预览永久 422。
    """
    if not unit_ids:
        return [], [], []
    units_list = list(stats.get("units") or [])
    units_by_id = {u["unit_id"]: u for u in units_list}
    groups_by_key = {g["group_key"]: g for g in (stats.get("groups") or []) if g.get("group_key")}

    resolved: List[str] = []
    seen: Set[str] = set()
    reconciled: List[Dict[str, Any]] = []
    dropped: List[str] = []

    for raw_uid in unit_ids:
        uid = (raw_uid or "").strip()
        if not uid:
            continue
        if uid in units_by_id:
            if uid not in seen:
                seen.add(uid)
                resolved.append(uid)
            continue
        if uid.startswith("group:"):
            gkey = uid[len("group:"):]
            grp = groups_by_key.get(gkey)
            if grp is not None:
                expanded = [
                    str(mid)
                    for mid in (grp.get("member_item_ids") or [])
                    if str(mid) in units_by_id
                    and units_by_id[str(mid)].get("scoring_mode") != "excluded"
                ]
                if expanded:
                    for mid in expanded:
                        if mid not in seen:
                            seen.add(mid)
                            resolved.append(mid)
                    reconciled.append(
                        {
                            "from_unit_id": uid,
                            "to_unit_ids": expanded,
                            "group_label": grp.get("group_label") or gkey,
                            "reason": f"题组「{grp.get('group_label') or gkey}」已切换为子项计分，自动展开为对应子题",
                        }
                    )
                    continue
        dropped.append(uid)

    return resolved, reconciled, dropped


def _existing_correction_batches_for(
    db: Session,
    teaching_class_id: int,
    paper_version_id: int,
) -> List[Dict[str, Any]]:
    rows = (
        db.query(HomeworkAssignment)
        .filter(
            HomeworkAssignment.data_domain == "teaching",
            HomeworkAssignment.class_ref_id == teaching_class_id,
            HomeworkAssignment.source_paper_version_id == paper_version_id,
            or_(
                HomeworkAssignment.source == "correction",
                HomeworkAssignment.correction_mode.isnot(None),
            ),
            HomeworkAssignment.status == "active",
        )
        .order_by(HomeworkAssignment.assigned_date.desc(), HomeworkAssignment.id.desc())
        .all()
    )
    return [
        {
            "assignment_id": r.id,
            "content": r.content or r.homework_type or "",
            "assigned_date": r.assigned_date.isoformat(),
            "correction_mode": r.correction_mode,
            "source_paper_revision": r.source_paper_revision,
            "revision": r.revision,
        }
        for r in rows
    ]


def _serialize_item_row(it: WsHomeworkCorrectionItem) -> Dict[str, Any]:
    return {
        "id": it.id,
        "unit_id": it.unit_id,
        "unit_kind": it.unit_kind,
        "item_id": it.item_id,
        "group_key": it.group_key,
        "label": it.label,
        "question_no": it.question_no,
        "sub_no": it.sub_no,
        "paper_path": it.paper_path,
        "page_label": it.page_label,
        "question_type": it.question_type,
        "scoring_mode": it.scoring_mode,
        "member_labels": list(it.member_labels_json or []),
        "score_snapshot": it.score_snapshot,
        "max_points_snapshot": it.max_points_snapshot,
        "loss_snapshot": it.loss_snapshot,
        "category_snapshot": it.category_snapshot,
        "status_snapshot": it.status_snapshot,
        "status_label_snapshot": it.status_label_snapshot,
        "raw_answer_snapshot": it.raw_answer_snapshot,
        "reference_answer_snapshot": it.reference_answer_snapshot,
        "primary_kp_snapshot": it.primary_kp_snapshot,
        "secondary_kps": list(it.secondary_kps_json or []),
        "max_points_source_snapshot": it.max_points_source_snapshot,
        "max_points_evidence_snapshot": it.max_points_evidence_snapshot,
        "source_paper_revision": it.source_paper_revision,
        "display_order": it.display_order,
        "is_active": bool(it.is_active),
        "removed_at_revision": it.removed_at_revision,
        "correction_status": it.correction_status,
        "correction_note": it.correction_note,
        "corrected_at": it.corrected_at.isoformat() if it.corrected_at else None,
    }


def _snapshot_fields_match(existing: WsHomeworkCorrectionItem, new_item: Dict[str, Any]) -> bool:
    """比较新旧题单快照的核心成绩/标签字段，判断是否有实际变化。"""
    def _num(v: Any) -> Optional[float]:
        return None if v is None else round(float(v), 4)

    return (
        _num(existing.score_snapshot) == _num(new_item.get("score"))
        and _num(existing.max_points_snapshot) == _num(new_item.get("max_points"))
        and _num(existing.loss_snapshot) == _num(new_item.get("loss"))
        and existing.category_snapshot == new_item.get("category")
        and existing.status_snapshot == new_item.get("status")
        and existing.label == new_item.get("label")
        and (existing.primary_kp_snapshot or None) == (new_item.get("primary_kp") or None)
        and (existing.raw_answer_snapshot or None) == (new_item.get("raw_answer") or None)
        and (existing.reference_answer_snapshot or None) == (new_item.get("reference_answer") or None)
    )


def _apply_snapshot_to_item(
    row: WsHomeworkCorrectionItem,
    it: Dict[str, Any],
    source_rev: int,
    display_order: int,
) -> None:
    """更新题单快照字段，严禁触碰 correction_status / correction_note / corrected_at。"""
    row.unit_kind = it.get("unit_kind") or "item"
    row.item_id = it.get("item_id")
    row.group_key = it.get("group_key")
    row.label = it["label"]
    row.question_no = it.get("question_no")
    row.sub_no = it.get("sub_no")
    row.paper_path = it.get("paper_path")
    row.page_label = it.get("page_label")
    row.question_type = it.get("question_type")
    row.scoring_mode = it.get("scoring_mode")
    row.member_labels_json = list(it.get("member_labels") or [])
    row.score_snapshot = it.get("score")
    row.max_points_snapshot = it.get("max_points")
    row.loss_snapshot = it.get("loss")
    row.category_snapshot = it.get("category")
    row.status_snapshot = it.get("status")
    row.status_label_snapshot = it.get("status_label")
    row.raw_answer_snapshot = it.get("raw_answer")
    row.reference_answer_snapshot = it.get("reference_answer")
    row.primary_kp_snapshot = it.get("primary_kp")
    row.secondary_kps_json = list(it.get("secondary_kps") or [])
    row.max_points_source_snapshot = it.get("max_points_source")
    row.max_points_evidence_snapshot = it.get("max_points_evidence")
    row.source_paper_revision = int(source_rev)
    row.display_order = int(display_order)


def _parse_expected_ids(raw: str) -> List[int]:
    try:
        data = json.loads(raw or "[]")
        return [int(x) for x in data]
    except (TypeError, ValueError):
        return []


def _latest_revision(db: Session, assignment_id: int) -> Optional[WsHomeworkCorrectionRevision]:
    return (
        db.query(WsHomeworkCorrectionRevision)
        .filter(WsHomeworkCorrectionRevision.assignment_id == assignment_id)
        .order_by(WsHomeworkCorrectionRevision.snapshot_version.desc())
        .first()
    )


def check_paper_regraded(
    db: Session,
    ctx: WorkspaceContext,
    a: HomeworkAssignment,
) -> bool:
    """检查关联试卷是否自上次布置/同步快照后发生了修订或重新导分（仅限归属教学班调用）。"""
    if (
        ctx.mode != "teaching"
        or a.data_domain != "teaching"
        or not is_correction_assignment(a)
        or a.correction_mode not in VALID_CORRECTION_MODES
        or a.source_paper_version_id is None
        or a.class_ref_id not in ctx.class_ids
    ):
        return False
    pv = db.get(WsPaperVersion, a.source_paper_version_id)
    if pv is None or pv.status == "archived":
        return False
    if int(pv.revision_counter or 1) != int(a.source_paper_revision or 0):
        return True
    if a.source_data_fingerprint:
        try:
            stats = compute_paper_item_stats(
                db,
                ctx,
                pv.id,
                teaching_class_ids=[a.class_ref_id],
            )
            cur_fp = (stats.get("cache") or {}).get("data_fingerprint")
            if cur_fp and cur_fp != a.source_data_fingerprint:
                return True
        except DomainError:
            return False
    return False


# ─────────────────────────── 1. 可用试卷列表 ───────────────────────────


def list_correction_papers(
    db: Session,
    ctx: WorkspaceContext,
    teaching_class_id: int,
) -> Dict[str, Any]:
    if ctx.mode != "teaching" or teaching_class_id not in ctx.class_ids:
        raise ResourceOutOfScope("目标教学班不在当前工作台权限范围内")
    cls = db.get(TeachingClass, teaching_class_id)
    if cls is None:
        raise ResourceOutOfScope("教学班不存在")

    imports = (
        db.query(WsPaperClassImport)
        .filter(
            WsPaperClassImport.teaching_class_id == teaching_class_id,
            WsPaperClassImport.status == "confirmed",
        )
        .all()
    )
    pv_ids = sorted({imp.paper_version_id for imp in imports})
    if not pv_ids:
        return {
            "teaching_class_id": teaching_class_id,
            "class_label": cls.label,
            "subject": ctx.subject,
            "papers": [],
        }

    pvs = (
        db.query(WsPaperVersion)
        .filter(
            WsPaperVersion.id.in_(pv_ids),
            WsPaperVersion.academic_year_id == ctx.academic_year_id,
            WsPaperVersion.subject == ctx.subject,
            WsPaperVersion.status != "archived",
        )
        .order_by(WsPaperVersion.exam_date.desc(), WsPaperVersion.id.desc())
        .all()
    )

    papers_out: List[Dict[str, Any]] = []
    for pv in pvs:
        stats = compute_paper_item_stats(
            db, ctx, pv.id, teaching_class_ids=[teaching_class_id]
        )
        units = [
            {
                "unit_id": u["unit_id"],
                "unit_kind": u["unit_kind"],
                "label": u["label"],
                "question_no": u.get("question_no"),
                "sub_no": u.get("sub_no"),
                "max_points": u.get("max_points"),
                "scoring_mode": u.get("scoring_mode"),
                "primary_kp": u.get("primary_kp"),
            }
            for u in (stats.get("units") or [])
            if u.get("scoring_mode") != "excluded"
        ]
        papers_out.append(
            {
                "id": pv.id,
                "exam_event_id": (
                    events.canonical_id(db, pv.exam_event_id)
                    if pv.exam_event_id is not None
                    else None
                ),
                "exam_name": pv.exam_name,
                "exam_date": pv.exam_date.isoformat() if pv.exam_date else None,
                "paper_variant": pv.paper_variant,
                "version_no": int(pv.version_no or 1),
                "revision_counter": int(pv.revision_counter or 1),
                "student_count": len((stats.get("matrix") or {}).get("students") or []),
                "units": units,
                "existing_correction_batches": _existing_correction_batches_for(
                    db, teaching_class_id, pv.id
                ),
            }
        )

    return {
        "teaching_class_id": teaching_class_id,
        "class_label": cls.label,
        "subject": ctx.subject,
        "papers": papers_out,
    }


# ─────────────────────────── 2. 布置订正预览 / 取消 / 确认 ───────────────────────────


def create_correction_preview(
    db: Session,
    ctx: WorkspaceContext,
    *,
    teaching_class_id: int,
    paper_version_id: int,
    correction_mode: str,
    unit_ids: Optional[Sequence[str]],
    identity_ids: Optional[Sequence[int]],
    include_zero_loss: bool,
    content: Optional[str],
    assigned_date: date,
    due_date: Optional[date],
    initial_status: str,
    expected_revision_counter: Optional[int],
    reject_cross_side_fn: Any,
    existing_same_day_fn: Any,
) -> Dict[str, Any]:
    if correction_mode not in VALID_CORRECTION_MODES:
        raise InvalidScopeParam(
            "correction_mode 必须为 personal_loss / selected_units / full_paper"
        )
    if initial_status not in VALID_INITIAL_STATUSES:
        raise InvalidScopeParam("initial_status 必须为 missing 或 submitted")
    if due_date is not None and due_date < assigned_date:
        raise InvalidScopeParam("截止日期不能早于布置日期")

    pv = _require_owned_paper(db, ctx, paper_version_id, teaching_class_id)
    current_rev = int(pv.revision_counter or 1)
    if expected_revision_counter is not None and int(expected_revision_counter) != current_rev:
        raise LinkVersionConflict(
            "试卷版本已发生修订，请重新加载题目后再预览",
            details={
                "paper_version_id": pv.id,
                "expected_revision_counter": expected_revision_counter,
                "current_revision_counter": current_rev,
            },
        )

    clean_unit_ids = (
        list(dict.fromkeys(u.strip() for u in (unit_ids or []) if u and u.strip()))
        if correction_mode == "selected_units"
        else None
    )
    clean_identity_ids = (
        list(dict.fromkeys(int(pid) for pid in identity_ids))
        if identity_ids is not None
        else None
    )
    if clean_identity_ids is not None and len(clean_identity_ids) == 0:
        raise InvalidScopeParam("请至少选择一名学生")

    preview = preview_paper_loss_lists(
        db,
        ctx,
        paper_version_id,
        teaching_class_ids=[teaching_class_id],
        identity_ids=clean_identity_ids,
        mode=correction_mode,
        unit_ids=clean_unit_ids,
        include_zero_loss=bool(include_zero_loss),
        expected_revision_counter=current_rev,
    )

    eff_content = (content or "").strip() or f"{pv.exam_name} 订正"
    # 与两域单账本规则保持一致（同日同科同内容冲突阻断）
    reject_cross_side_fn(db, ctx, ctx.subject, assigned_date, eff_content)
    existing_same_day = existing_same_day_fn(db, ctx, ctx.subject, assigned_date)
    existing_corr = _existing_correction_batches_for(db, teaching_class_id, pv.id)

    assigned_day_members = _teaching_member_ids_on_date(db, teaching_class_id, assigned_date)
    raw_assigned: List[Dict[str, Any]] = list(preview.get("students") or [])
    excluded_students: List[Dict[str, Any]] = list(preview.get("excluded_students") or [])
    assigned_students: List[Dict[str, Any]] = []
    for s in raw_assigned:
        pid = int(s["identity_id"])
        if pid not in assigned_day_members:
            excluded_students.append(
                {
                    "identity_id": pid,
                    "student_key": s.get("student_key") or f"c{teaching_class_id}:p{pid}",
                    "student_name": s.get("student_name") or "",
                    "student_id_text": s.get("student_id_text"),
                    "teaching_class_id": teaching_class_id,
                    "class_label": s.get("class_label") or "",
                    "exclude_reason": f"该生在订正布置日（{assigned_date.isoformat()}）已不在本教学班名册内，不进入应交名单",
                }
            )
            continue
        assigned_students.append(s)
    expected_member_ids = [int(s["identity_id"]) for s in assigned_students]
    total_item_count = sum(len(s.get("items") or []) for s in assigned_students)
    data_fingerprint = (preview.get("cache") or {}).get("data_fingerprint")

    warnings: List[str] = []
    if len(assigned_students) == 0:
        warnings.append("当前筛选条件下没有需要布置订正的应交学生，无法确认创建空批次。")
    if existing_corr:
        warnings.append(
            f"本班针对该试卷已有 {len(existing_corr)} 个订正批次，确认后将新建独立批次，不会覆盖或合并既有快照。"
        )
    if due_date is not None and due_date < assigned_date:
        warnings.append("截止日期早于布置日期。")

    token = secrets.token_urlsafe(24)
    expires_at = datetime.utcnow() + timedelta(minutes=PREVIEW_TTL_MINUTES)

    pv_info = preview["paper_version"]
    canonical_ev_id = (
        events.canonical_id(db, pv.exam_event_id)
        if pv.exam_event_id is not None
        else None
    )

    snapshot = {
        "kind": CORRECTION_KIND_PREVIEW,
        "mode": "teaching",
        "data_domain": "teaching",
        "class_ref_id": teaching_class_id,
        "academic_year_id": ctx.academic_year_id,
        "subject": ctx.subject,
        "content": eff_content,
        "source": "correction",
        "assigned_date": assigned_date.isoformat(),
        "due_date": due_date.isoformat() if due_date else None,
        "initial_status": initial_status,
        "correction_mode": correction_mode,
        "include_zero_loss": bool(include_zero_loss),
        "unit_ids": clean_unit_ids,
        "scope_mode": "subset" if clean_identity_ids is not None else "class",
        "scope_identity_ids": clean_identity_ids,
        "source_paper_version_id": pv.id,
        "source_exam_event_id": canonical_ev_id,
        "source_exam_name": pv.exam_name,
        "source_exam_date": pv.exam_date.isoformat() if pv.exam_date else None,
        "source_paper_revision": current_rev,
        "source_paper_version_no": int(pv.version_no or 1),
        "source_paper_variant": pv.paper_variant,
        "source_data_fingerprint": data_fingerprint,
        "ctx_class_ids": list(ctx.class_ids),
        "ctx_member_ids": list(ctx.member_person_ids),
        "assigned_day_member_ids": sorted(assigned_day_members),
        "ctx_subject": ctx.subject,
        "ctx_link_id": ctx.link_id,
        "ctx_link_version": ctx.link_version,
        "expected_member_ids": expected_member_ids,
        "students": assigned_students,
        "excluded_students": excluded_students,
    }

    db.add(
        ImportBatch(
            token=token,
            data_domain="teaching",
            scope_json=json.dumps(snapshot, ensure_ascii=False),
            content_digest=data_fingerprint,
            status="pending",
            expires_at=expires_at,
        )
    )
    db.commit()

    return {
        "token": token,
        "expires_at": expires_at.isoformat(),
        "can_confirm": len(assigned_students) > 0,
        "content": eff_content,
        "subject": ctx.subject,
        "teaching_class_id": teaching_class_id,
        "assigned_date": assigned_date.isoformat(),
        "due_date": due_date.isoformat() if due_date else None,
        "initial_status": initial_status,
        "correction_mode": correction_mode,
        "include_zero_loss": bool(include_zero_loss),
        "paper_version": pv_info,
        "data_fingerprint": data_fingerprint,
        "expected_student_count": len(assigned_students),
        "excluded_student_count": len(excluded_students),
        "total_item_count": total_item_count,
        "students": assigned_students,
        "excluded_students": excluded_students,
        "existing_batches": [
            {
                "assignment_id": a.id,
                "batch_token": a.batch_token,
                "revision": a.revision,
            }
            for a in existing_same_day
        ],
        "existing_correction_batches": existing_corr,
        "warnings": warnings,
    }


def cancel_correction_preview(
    db: Session,
    token: str,
    resolve_ctx_fn: Any,
) -> Dict[str, Any]:
    batch = db.query(ImportBatch).filter(ImportBatch.token == token).first()
    if batch is None:
        raise ResourceOutOfScope("未找到对应的订正预览凭据")
    snap = json.loads(batch.scope_json or "{}")
    if snap.get("kind") != CORRECTION_KIND_PREVIEW:
        raise LinkVersionConflict("凭据类型不匹配")

    resolve_ctx_fn(
        db,
        snap.get("academic_year_id"),
        snap.get("class_ref_id"),
        snap.get("subject"),
    )

    if batch.status == "confirmed":
        raise LinkVersionConflict("该订正批次已确认入库，无法取消预览")
    if batch.status == "cancelled":
        return {"success": True, "already_cancelled": True, "status": "cancelled"}

    batch.status = "cancelled"
    db.commit()
    return {"success": True, "already_cancelled": False, "status": "cancelled"}


def _confirm_response_of(
    db: Session,
    a: HomeworkAssignment,
    *,
    idempotent_replay: bool,
) -> Dict[str, Any]:
    subs = (
        db.query(HomeworkSubmission.submission_status)
        .filter(HomeworkSubmission.assignment_id == a.id)
        .all()
    )
    counts = {"submitted": 0, "missing": 0, "excused": 0}
    for (st,) in subs:
        if st in counts:
            counts[st] += 1
        else:
            counts["submitted"] += 1
    expected_ids = _parse_expected_ids(a.expected_members_json)
    total_items = (
        db.query(WsHomeworkCorrectionItem.id)
        .filter(
            WsHomeworkCorrectionItem.assignment_id == a.id,
            WsHomeworkCorrectionItem.is_active == 1,
        )
        .count()
    )
    rev = _latest_revision(db, a.id)
    return {
        "assignment_id": a.id,
        "batch_token": a.batch_token,
        "revision": a.revision,
        "snapshot_version": rev.snapshot_version if rev is not None else 1,
        "expected_count": len(expected_ids),
        "submitted": counts["submitted"],
        "missing": counts["missing"],
        "excused": counts["excused"],
        "total_item_count": total_items,
        "idempotent_replay": idempotent_replay,
    }


def confirm_correction_preview(
    db: Session,
    teacher_id: int,
    token: str,
    resolve_ctx_fn: Any,
    reject_cross_side_fn: Any,
) -> Dict[str, Any]:
    # 1. 幂等回放：已确认且批次已落地 → 验证权限后返回同一批次，绝不重复建批次
    existing_batch = db.query(ImportBatch).filter(ImportBatch.token == token).first()
    if existing_batch is not None and existing_batch.status == "confirmed":
        snap0 = json.loads(existing_batch.scope_json or "{}")
        if snap0.get("kind") == CORRECTION_KIND_PREVIEW:
            existing_a = (
                db.query(HomeworkAssignment)
                .filter(HomeworkAssignment.batch_token == token)
                .one_or_none()
            )
            if existing_a is not None:
                resolve_ctx_fn(
                    db,
                    snap0.get("academic_year_id"),
                    snap0.get("class_ref_id"),
                    snap0.get("subject"),
                )
                return _confirm_response_of(db, existing_a, idempotent_replay=True)

    if existing_batch is not None and existing_batch.status == "cancelled":
        raise LinkVersionConflict("该订正预览已取消，请重新预览后再确认")

    batch = _load_preview_batch(db, token)
    snapshot = json.loads(batch.scope_json or "{}")
    if snapshot.get("kind") != CORRECTION_KIND_PREVIEW:
        raise LinkVersionConflict("token 不是订正预览凭据", details={"token": token})

    expected_member_ids: List[int] = [int(x) for x in (snapshot.get("expected_member_ids") or [])]
    if not expected_member_ids:
        raise InvalidScopeParam("当前订正预览没有应交学生，无法确认创建空批次")

    # 2. 重新解析作用域并做漂移校验（拦截预览→确认期间的转班/变更）
    try:
        ctx = resolve_ctx_fn(
            db,
            snapshot["academic_year_id"],
            snapshot["class_ref_id"],
            snapshot["subject"],
        )
    except DomainError as exc:
        if isinstance(exc, LinkVersionConflict):
            raise
        raise LinkVersionConflict(
            f"预览范围已失效，请重新预览：{exc.message}", details=exc.details
        ) from exc

    drift: Dict[str, Any] = {}
    if ctx.academic_year_id != snapshot.get("academic_year_id"):
        drift["academic_year_id"] = [snapshot.get("academic_year_id"), ctx.academic_year_id]
    if list(ctx.class_ids) != list(snapshot.get("ctx_class_ids") or []):
        drift["class_ids"] = [snapshot.get("ctx_class_ids"), list(ctx.class_ids)]
    if sorted(ctx.member_person_ids) != sorted(snapshot.get("ctx_member_ids") or []):
        drift["member_person_ids"] = "班级成员已发生变化（如转班/退班）"
    if snapshot.get("assigned_day_member_ids") is not None:
        live_assigned_day_members = _teaching_member_ids_on_date(
            db, int(snapshot["class_ref_id"]), date.fromisoformat(snapshot["assigned_date"])
        )
        if sorted(live_assigned_day_members) != sorted(snapshot.get("assigned_day_member_ids") or []):
            drift["assigned_day_member_ids"] = "订正布置日的班级成员已发生变化（如转班/离班）"
    if (ctx.subject or None) != (snapshot.get("ctx_subject") or None):
        drift["subject"] = [snapshot.get("ctx_subject"), ctx.subject]
    if ctx.link_id != snapshot.get("ctx_link_id"):
        drift["link_id"] = [snapshot.get("ctx_link_id"), ctx.link_id]
    if ctx.link_version != snapshot.get("ctx_link_version"):
        drift["link_version"] = [snapshot.get("ctx_link_version"), ctx.link_version]
    if drift:
        raise LinkVersionConflict(
            "班级或成员范围已发生变化（如学生转班），请重新预览后再确认",
            details={"drift": drift},
        )

    # 3. 并发改分校验：revision_counter 或 data_fingerprint 任一变化即 409 拒绝
    pv_id = int(snapshot["source_paper_version_id"])
    class_ref_id = int(snapshot["class_ref_id"])
    pv = _require_owned_paper(db, ctx, pv_id, class_ref_id)
    live_rev = int(pv.revision_counter or 1)
    snap_rev = int(snapshot["source_paper_revision"])
    if live_rev != snap_rev:
        raise LinkVersionConflict(
            "试卷已重新核分或修订，请重新预览差异后再布置订正",
            details={"paper_revision": [snap_rev, live_rev]},
        )

    live_stats = compute_paper_item_stats(
        db, ctx, pv_id, teaching_class_ids=[class_ref_id]
    )
    live_fp = (live_stats.get("cache") or {}).get("data_fingerprint")
    snap_fp = snapshot.get("source_data_fingerprint")
    if snap_fp and live_fp and live_fp != snap_fp:
        raise LinkVersionConflict(
            "试卷小题得分已更新，请重新预览后再布置订正",
            details={"data_fingerprint_changed": True},
        )

    assigned_date = date.fromisoformat(snapshot["assigned_date"])
    due_date = date.fromisoformat(snapshot["due_date"]) if snapshot.get("due_date") else None
    reject_cross_side_fn(db, ctx, snapshot["subject"], assigned_date, snapshot.get("content"))

    # 4. 条件原子认领 token（防并发双击产生双批次）
    try:
        claimed = db.execute(
            update(ImportBatch)
            .where(ImportBatch.id == batch.id, ImportBatch.status == "pending")
            .values(status="confirmed")
        )
        if claimed.rowcount != 1:
            db.rollback()
            other = (
                db.query(HomeworkAssignment)
                .filter(HomeworkAssignment.batch_token == token)
                .one_or_none()
            )
            if other is not None:
                return _confirm_response_of(db, other, idempotent_replay=True)
            raise LinkVersionConflict("该预览凭据已被处理或取消，请重新预览")

        assignment = HomeworkAssignment(
            data_domain="teaching",
            class_ref_id=class_ref_id,
            academic_year_id=snapshot["academic_year_id"],
            subject=snapshot["subject"],
            homework_type=None,
            content=snapshot.get("content"),
            source="correction",
            assigned_date=assigned_date,
            due_date=due_date,
            batch_token=token,
            expected_members_json=json.dumps(expected_member_ids, ensure_ascii=False),
            revision=1,
            status="active",
            source_paper_version_id=pv_id,
            source_exam_event_id=snapshot.get("source_exam_event_id"),
            source_exam_name=snapshot.get("source_exam_name"),
            source_exam_date=(
                date.fromisoformat(snapshot["source_exam_date"])
                if snapshot.get("source_exam_date")
                else None
            ),
            correction_mode=snapshot.get("correction_mode"),
            source_paper_revision=snap_rev,
            source_paper_version_no=snapshot.get("source_paper_version_no"),
            source_paper_variant=snapshot.get("source_paper_variant"),
            source_data_fingerprint=snap_fp,
            source_unit_ids_json=(
                json.dumps(snapshot["unit_ids"], ensure_ascii=False)
                if snapshot.get("unit_ids") is not None
                else None
            ),
            source_include_zero_loss=1 if snapshot.get("include_zero_loss") else 0,
        )
        db.add(assignment)
        db.flush()

        now = datetime.utcnow()
        initial_status = snapshot.get("initial_status") or "missing"
        students_snap: List[Dict[str, Any]] = list(snapshot.get("students") or [])

        for pid in expected_member_ids:
            db.add(
                HomeworkSubmission(
                    assignment_id=assignment.id,
                    person_id=pid,
                    submission_status=initial_status,
                    evaluation=None,
                    submitted_at=now if initial_status == "submitted" else None,
                    revision=1,
                )
            )

        for s in students_snap:
            pid = int(s["identity_id"])
            for idx, it in enumerate(s.get("items") or []):
                row = WsHomeworkCorrectionItem(
                    assignment_id=assignment.id,
                    person_id=pid,
                    unit_id=it["unit_id"],
                    label=it["label"],
                    source_paper_revision=snap_rev,
                    is_active=1,
                    correction_status="pending",
                )
                _apply_snapshot_to_item(row, it, snap_rev, idx)
                db.add(row)

        db.add(
            WsHomeworkCorrectionRevision(
                assignment_id=assignment.id,
                snapshot_version=1,
                action="created",
                source_paper_version_id=pv_id,
                source_paper_revision=snap_rev,
                source_data_fingerprint=snap_fp,
                expected_members_json=json.dumps(expected_member_ids, ensure_ascii=False),
                diff_summary_json={
                    "added_students": len(expected_member_ids),
                    "total_items": sum(len(s.get("items") or []) for s in students_snap),
                },
                snapshot_payload_json={
                    "scope_mode": snapshot.get("scope_mode") or "class",
                    "scope_identity_ids": snapshot.get("scope_identity_ids"),
                    "correction_mode": snapshot.get("correction_mode"),
                    "unit_ids": snapshot.get("unit_ids"),
                    "include_zero_loss": bool(snapshot.get("include_zero_loss")),
                    "students": students_snap,
                    "excluded_students": snapshot.get("excluded_students") or [],
                },
                actor_teacher_id=teacher_id,
            )
        )
        db.commit()
    except IntegrityError:
        db.rollback()
        other = (
            db.query(HomeworkAssignment)
            .filter(HomeworkAssignment.batch_token == token)
            .one_or_none()
        )
        if other is not None:
            return _confirm_response_of(db, other, idempotent_replay=True)
        raise LinkVersionConflict("该订正批次正在提交或已存在，请刷新列表") from None
    except DomainError:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise

    return _confirm_response_of(db, assignment, idempotent_replay=False)


# ─────────────────────────── 3. 逐人题单快照查看与逐题改对 ───────────────────────────


def get_student_correction_items(
    db: Session,
    a: HomeworkAssignment,
    person_id: int,
    student_name: Optional[str],
    submission_status: Optional[str],
    evaluation: Optional[str],
    attendance: Optional[str],
    *,
    in_expected_members: Optional[bool] = None,
) -> Dict[str, Any]:
    expected_ids = set(_parse_expected_ids(a.expected_members_json))
    in_expected = (person_id in expected_ids) if in_expected_members is None else bool(in_expected_members)
    all_rows = (
        db.query(WsHomeworkCorrectionItem)
        .filter(
            WsHomeworkCorrectionItem.assignment_id == a.id,
            WsHomeworkCorrectionItem.person_id == person_id,
        )
        .order_by(WsHomeworkCorrectionItem.display_order.asc(), WsHomeworkCorrectionItem.id.asc())
        .all()
    )
    if not in_expected and not all_rows:
        raise ResourceOutOfScope("该学生不在此订正批次应交名单中")

    active_items = [_serialize_item_row(r) for r in all_rows if r.is_active == 1]
    removed_items = [_serialize_item_row(r) for r in all_rows if r.is_active == 0]
    corrected_count = sum(1 for r in all_rows if r.is_active == 1 and r.correction_status == "corrected")
    still_wrong_count = sum(1 for r in all_rows if r.is_active == 1 and r.correction_status == "still_wrong")
    pending_count = sum(1 for r in all_rows if r.is_active == 1 and r.correction_status == "pending")

    revs = (
        db.query(WsHomeworkCorrectionRevision)
        .filter(WsHomeworkCorrectionRevision.assignment_id == a.id)
        .order_by(WsHomeworkCorrectionRevision.snapshot_version.desc())
        .all()
    )

    removed_from_expected = not in_expected
    historical_submission_status: Optional[str] = None
    if removed_from_expected:
        # 学生已因重新核分移出应交名单：绝不把空提交行误算为默认已交，明确返回 removed 并附移出前历史状态
        for rev in revs:
            rem_meta = (rev.snapshot_payload_json or {}).get("removed_expected_students") or {}
            entry = rem_meta.get(str(person_id))
            if isinstance(entry, dict) and entry.get("previous_submission_status"):
                historical_submission_status = str(entry["previous_submission_status"])
                break
        if historical_submission_status is None:
            historical_submission_status = "missing"
        eff_submission_status = "removed"
        eff_evaluation = None
        eff_attendance = None
    else:
        eff_submission_status = submission_status or "submitted"
        eff_evaluation = evaluation
        eff_attendance = attendance

    return {
        "assignment_id": a.id,
        "assignment_revision": a.revision,
        "person_id": person_id,
        "name": student_name,
        "submission_status": eff_submission_status,
        "in_expected_members": in_expected,
        "removed_from_expected": removed_from_expected,
        "historical_submission_status": historical_submission_status,
        "evaluation": eff_evaluation,
        "attendance": eff_attendance,
        "content": a.content or a.homework_type or "",
        "assigned_date": a.assigned_date.isoformat(),
        "due_date": a.due_date.isoformat() if a.due_date else None,
        "source_paper_version_id": a.source_paper_version_id,
        "source_exam_name": a.source_exam_name,
        "source_exam_date": a.source_exam_date.isoformat() if a.source_exam_date else None,
        "correction_mode": a.correction_mode,
        "source_paper_version_no": a.source_paper_version_no,
        "source_paper_revision": a.source_paper_revision,
        "source_paper_variant": a.source_paper_variant,
        "snapshot_version": revs[0].snapshot_version if revs else 1,
        "active_count": len(active_items),
        "corrected_count": corrected_count,
        "still_wrong_count": still_wrong_count,
        "pending_count": pending_count,
        "removed_count": len(removed_items),
        "items": active_items,
        "removed_items": removed_items,
        "revision_history": [
            {
                "snapshot_version": r.snapshot_version,
                "action": r.action,
                "source_paper_revision": r.source_paper_revision,
                "diff_summary": r.diff_summary_json or {},
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in revs
        ],
    }


def patch_student_correction_items(
    db: Session,
    a: HomeworkAssignment,
    person_id: int,
    revision: int,
    updates: Sequence[Dict[str, Any]],
) -> Dict[str, Any]:
    """仅更新逐题改对状态与备注，严禁改变交作业状态、冻结分值快照或原考试成绩。"""
    if a.status != "active":
        raise LinkVersionConflict("该订正批次已失效")
    if revision != a.revision:
        raise LinkVersionConflict(
            "订正批次已被更新，请刷新后重试",
            details={"assignment_id": a.id, "current_revision": a.revision},
        )
    if not updates:
        raise InvalidScopeParam("请至少提供一道题目的改对状态")

    rows = (
        db.query(WsHomeworkCorrectionItem)
        .filter(
            WsHomeworkCorrectionItem.assignment_id == a.id,
            WsHomeworkCorrectionItem.person_id == person_id,
            WsHomeworkCorrectionItem.is_active == 1,
        )
        .all()
    )
    by_unit = {r.unit_id: r for r in rows}
    if not by_unit:
        raise ResourceOutOfScope("该学生在此批次中没有可更新的订正题目")

    now = datetime.utcnow()
    validated: List[Tuple[WsHomeworkCorrectionItem, str, bool, Optional[str]]] = []
    for u in updates:
        unit_id = (u.get("unit_id") or "").strip()
        status = (u.get("correction_status") or "").strip()
        if status not in VALID_ITEM_STATUSES:
            raise InvalidScopeParam(f"无效的改对状态：{status}")
        row = by_unit.get(unit_id)
        if row is None:
            raise InvalidScopeParam(f"题目不在该学生当前有效题单中：{unit_id}")
        has_note = "correction_note" in u
        note = ((u.get("correction_note") or "").strip() or None) if has_note else None
        validated.append((row, status, has_note, note))

    # 在同一事务内用数据库条件更新原子比较并递增 revision，杜绝并发 PATCH 互相覆盖
    next_revision = int(revision) + 1
    bumped = db.execute(
        update(HomeworkAssignment)
        .where(
            HomeworkAssignment.id == a.id,
            HomeworkAssignment.status == "active",
            HomeworkAssignment.revision == revision,
        )
        .values(revision=next_revision, updated_at=now)
    )
    if bumped.rowcount != 1:
        db.rollback()
        current = db.get(HomeworkAssignment, a.id)
        if current is None or current.status != "active":
            raise LinkVersionConflict("该订正批次已失效")
        raise LinkVersionConflict(
            "订正批次已被更新，请刷新后重试",
            details={"assignment_id": a.id, "current_revision": current.revision},
        )

    for row, status, has_note, note in validated:
        row.correction_status = status
        if has_note:
            row.correction_note = note
        if status == "corrected":
            row.corrected_at = now
        elif status == "pending":
            row.corrected_at = None
        row.updated_at = now

    db.commit()
    return {
        "assignment_id": a.id,
        "person_id": person_id,
        "revision": next_revision,
        "updated": len(validated),
    }


# ─────────────────────────── 4. 重新核分差异预览与确认同步 ───────────────────────────


def preview_correction_regrade_sync(
    db: Session,
    ctx: WorkspaceContext,
    a: HomeworkAssignment,
) -> Dict[str, Any]:
    if (
        not is_correction_assignment(a)
        or a.source_paper_version_id is None
        or a.correction_mode not in VALID_CORRECTION_MODES
    ):
        raise InvalidScopeParam("普通订正或非订正批次未关联试卷明细，不支持重新核分差异对比")

    pv = _require_owned_paper(db, ctx, a.source_paper_version_id, a.class_ref_id)
    latest_rev = _latest_revision(db, a.id)
    from_snapshot_version = latest_rev.snapshot_version if latest_rev is not None else 1
    payload = (latest_rev.snapshot_payload_json or {}) if latest_rev is not None else {}

    scope_mode = payload.get("scope_mode") or "class"
    raw_scope_ids = payload.get("scope_identity_ids")
    scope_identity_ids = (
        [int(x) for x in raw_scope_ids]
        if scope_mode == "subset" and isinstance(raw_scope_ids, list) and raw_scope_ids
        else None
    )
    unit_ids = None
    if a.source_unit_ids_json:
        try:
            parsed = json.loads(a.source_unit_ids_json)
            if isinstance(parsed, list):
                unit_ids = [str(u) for u in parsed]
        except ValueError:
            unit_ids = None

    live_stats = compute_paper_item_stats(
        db, ctx, pv.id, teaching_class_ids=[a.class_ref_id]
    )
    reconciled_units: List[Dict[str, Any]] = []
    dropped_unit_ids: List[str] = []
    effective_unit_ids = unit_ids
    if a.correction_mode == "selected_units":
        effective_unit_ids, reconciled_units, dropped_unit_ids = _reconcile_selected_unit_ids(
            live_stats, unit_ids
        )

    # subset 模式不直接把 scope_identity_ids 传给 preview_paper_loss_lists，
    # 避免原范围内个别学生转班/移出导入后触发 ResourceOutOfScope；改为拉取全班后
    # 仅保留仍在原范围内的学生，使转班者自然归入 removed_students。
    if a.correction_mode == "selected_units" and not effective_unit_ids:
        preview = {
            "paper_version": live_stats["paper_version"],
            "cache": live_stats.get("cache"),
            "students": [],
            "excluded_students": [],
        }
    else:
        preview = preview_paper_loss_lists(
            db,
            ctx,
            pv.id,
            teaching_class_ids=[a.class_ref_id],
            identity_ids=None,
            mode=a.correction_mode,
            unit_ids=effective_unit_ids if a.correction_mode == "selected_units" else None,
            include_zero_loss=bool(a.source_include_zero_loss),
        )

    expected_old_ids = _parse_expected_ids(a.expected_members_json)
    expected_old_set = set(expected_old_ids)
    subs = {
        r.person_id: r
        for r in db.query(HomeworkSubmission)
        .filter(HomeworkSubmission.assignment_id == a.id)
        .all()
    }
    active_items_rows = (
        db.query(WsHomeworkCorrectionItem)
        .filter(
            WsHomeworkCorrectionItem.assignment_id == a.id,
            WsHomeworkCorrectionItem.is_active == 1,
        )
        .order_by(WsHomeworkCorrectionItem.display_order.asc(), WsHomeworkCorrectionItem.id.asc())
        .all()
    )
    old_items_by_pid: Dict[int, Dict[str, WsHomeworkCorrectionItem]] = {}
    for row in active_items_rows:
        old_items_by_pid.setdefault(row.person_id, {})[row.unit_id] = row
    existing_student_ids = expected_old_set | set(old_items_by_pid.keys())

    assigned_day_members = _teaching_member_ids_on_date(db, a.class_ref_id, a.assigned_date)
    raw_students: List[Dict[str, Any]] = list(preview.get("students") or [])
    excluded_students: List[Dict[str, Any]] = list(preview.get("excluded_students") or [])
    if scope_identity_ids is not None:
        scope_id_set = set(scope_identity_ids)
        scoped_students = [
            s for s in raw_students
            if s.get("identity_id") is not None and int(s["identity_id"]) in scope_id_set
        ]
    else:
        scoped_students = raw_students

    # 对新增应交者严格校验订正布置日班籍：考试日在班、但布置日前已离班者绝不新增进应交名单
    new_students: List[Dict[str, Any]] = []
    for s in scoped_students:
        pid = int(s["identity_id"])
        if pid not in existing_student_ids and pid not in assigned_day_members:
            excluded_students.append(
                {
                    "identity_id": pid,
                    "student_key": s.get("student_key") or f"c{a.class_ref_id}:p{pid}",
                    "student_name": s.get("student_name") or "",
                    "student_id_text": s.get("student_id_text"),
                    "teaching_class_id": a.class_ref_id,
                    "class_label": s.get("class_label") or "",
                    "exclude_reason": f"该生在订正布置日（{a.assigned_date.isoformat()}）已不在本教学班名册内，不新增到应交名单",
                }
            )
            continue
        new_students.append(s)

    new_by_pid = {int(s["identity_id"]): s for s in new_students}
    to_paper_rev = int((preview.get("paper_version") or {}).get("revision_counter") or 1)
    to_fp = (preview.get("cache") or {}).get("data_fingerprint")

    all_pids = sorted(existing_student_ids | set(new_by_pid.keys()))
    from app.api import _queries as q

    names = q.names_for(db, all_pids)

    added_students: List[Dict[str, Any]] = []
    removed_students: List[Dict[str, Any]] = []
    student_diffs: List[Dict[str, Any]] = []

    for pid in all_pids:
        old_map = old_items_by_pid.get(pid, {})
        new_s = new_by_pid.get(pid)
        sub_row = subs.get(pid)
        sub_status = sub_row.submission_status if sub_row is not None else "missing"
        sub_edited = sub_row is not None and (
            sub_row.submission_status in ("submitted", "excused")
            or bool(sub_row.evaluation)
            or (sub_row.revision or 1) > 1
        )

        # 用现有应交名单与活跃题单共同判定存量学生，避免 include_zero_loss=true 的 0 题全对生被重复识别为新增
        if pid not in existing_student_ids and new_s is not None:
            added_students.append(
                {
                    "person_id": pid,
                    "name": new_s.get("student_name") or names.get(pid),
                    "item_count": len(new_s.get("items") or []),
                    "items": [
                        {
                            "unit_id": it["unit_id"],
                            "label": it["label"],
                            "score": it.get("score"),
                            "max_points": it.get("max_points"),
                            "loss": it.get("loss"),
                        }
                        for it in (new_s.get("items") or [])
                    ],
                }
            )
            continue

        if new_s is None and (
            pid in old_items_by_pid or (pid in expected_old_set and not sub_edited)
        ):
            removed_students.append(
                {
                    "person_id": pid,
                    "name": names.get(pid),
                    "current_submission_status": sub_status,
                    "will_preserve_submitted": sub_edited,
                    "removed_item_count": len(old_map),
                    "removed_items": [
                        {
                            "unit_id": r.unit_id,
                            "label": r.label,
                            "correction_status": r.correction_status,
                            "score_snapshot": r.score_snapshot,
                            "max_points_snapshot": r.max_points_snapshot,
                        }
                        for r in old_map.values()
                    ],
                }
            )
            continue

        if new_s is None:
            continue

        new_map = {it["unit_id"]: it for it in (new_s.get("items") or [])}
        added_items = []
        removed_items = []
        updated_items = []

        for uid, it in new_map.items():
            if uid not in old_map:
                added_items.append(
                    {
                        "unit_id": uid,
                        "label": it["label"],
                        "score": it.get("score"),
                        "max_points": it.get("max_points"),
                        "loss": it.get("loss"),
                    }
                )
            elif not _snapshot_fields_match(old_map[uid], it):
                old_r = old_map[uid]
                updated_items.append(
                    {
                        "unit_id": uid,
                        "label": it["label"],
                        "correction_status": old_r.correction_status,
                        "before": {
                            "score": old_r.score_snapshot,
                            "max_points": old_r.max_points_snapshot,
                            "loss": old_r.loss_snapshot,
                            "label": old_r.label,
                        },
                        "after": {
                            "score": it.get("score"),
                            "max_points": it.get("max_points"),
                            "loss": it.get("loss"),
                            "label": it["label"],
                        },
                    }
                )

        for uid, old_r in old_map.items():
            if uid not in new_map:
                removed_items.append(
                    {
                        "unit_id": uid,
                        "label": old_r.label,
                        "correction_status": old_r.correction_status,
                        "score_snapshot": old_r.score_snapshot,
                        "max_points_snapshot": old_r.max_points_snapshot,
                    }
                )

        if added_items or removed_items or updated_items:
            student_diffs.append(
                {
                    "person_id": pid,
                    "name": new_s.get("student_name") or names.get(pid),
                    "current_submission_status": sub_status,
                    "added_items": added_items,
                    "removed_items": removed_items,
                    "updated_items": updated_items,
                }
            )

    fingerprint_changed = bool(
        a.source_data_fingerprint and to_fp and a.source_data_fingerprint != to_fp
    )
    units_reconciled = bool(reconciled_units or dropped_unit_ids)
    has_changes = bool(
        added_students
        or removed_students
        or student_diffs
        or units_reconciled
        or int(a.source_paper_revision or 0) != to_paper_rev
        or fingerprint_changed
    )

    token = secrets.token_urlsafe(24)
    expires_at = datetime.utcnow() + timedelta(minutes=PREVIEW_TTL_MINUTES)

    sync_snapshot = {
        "kind": CORRECTION_KIND_SYNC_PREVIEW,
        "assignment_id": a.id,
        "class_ref_id": a.class_ref_id,
        "academic_year_id": a.academic_year_id,
        "subject": a.subject,
        "assigned_date": a.assigned_date.isoformat(),
        "assigned_day_member_ids": sorted(assigned_day_members),
        "ctx_member_ids": sorted(ctx.member_person_ids),
        "base_assignment_revision": a.revision,
        "from_snapshot_version": from_snapshot_version,
        "from_paper_revision": int(a.source_paper_revision or 0),
        "target_paper_revision": to_paper_rev,
        "target_data_fingerprint": to_fp,
        "scope_mode": scope_mode,
        "scope_identity_ids": scope_identity_ids,
        "correction_mode": a.correction_mode,
        "unit_ids": effective_unit_ids if a.correction_mode == "selected_units" else None,
        "reconciled_units": reconciled_units,
        "dropped_unit_ids": dropped_unit_ids,
        "include_zero_loss": bool(a.source_include_zero_loss),
        "students": new_students,
        "excluded_students": excluded_students,
        "diff_summary": {
            "added_students": len(added_students),
            "removed_students": len(removed_students),
            "modified_students": len(student_diffs),
        },
    }

    db.add(
        ImportBatch(
            token=token,
            data_domain="teaching",
            scope_json=json.dumps(sync_snapshot, ensure_ascii=False),
            content_digest=to_fp,
            status="pending",
            expires_at=expires_at,
        )
    )
    db.commit()

    return {
        "token": token,
        "expires_at": expires_at.isoformat(),
        "assignment_id": a.id,
        "has_changes": has_changes,
        "from_snapshot_version": from_snapshot_version,
        "from_paper_revision": int(a.source_paper_revision or 0),
        "to_paper_revision": to_paper_rev,
        "fingerprint_changed": fingerprint_changed,
        "reconciled_units": reconciled_units,
        "dropped_unit_ids": dropped_unit_ids,
        "added_students": added_students,
        "removed_students": removed_students,
        "student_diffs": student_diffs,
    }


def confirm_correction_regrade_sync(
    db: Session,
    ctx: WorkspaceContext,
    teacher_id: int,
    a: HomeworkAssignment,
    token: str,
) -> Dict[str, Any]:
    # 幂等回放
    existing_batch = db.query(ImportBatch).filter(ImportBatch.token == token).first()
    if existing_batch is not None and existing_batch.status == "confirmed":
        snap0 = json.loads(existing_batch.scope_json or "{}")
        if (
            snap0.get("kind") == CORRECTION_KIND_SYNC_PREVIEW
            and int(snap0.get("assignment_id") or -1) == a.id
        ):
            latest = _latest_revision(db, a.id)
            return {
                "assignment_id": a.id,
                "revision": a.revision,
                "snapshot_version": latest.snapshot_version if latest else 1,
                "source_paper_revision": int(a.source_paper_revision or 1),
                "expected_count": len(_parse_expected_ids(a.expected_members_json)),
                "idempotent_replay": True,
            }

    batch = _load_preview_batch(db, token)
    snap = json.loads(batch.scope_json or "{}")
    if (
        snap.get("kind") != CORRECTION_KIND_SYNC_PREVIEW
        or int(snap.get("assignment_id") or -1) != a.id
    ):
        raise LinkVersionConflict("同步预览凭据与当前订正批次不匹配")

    if a.revision != int(snap["base_assignment_revision"]):
        raise LinkVersionConflict(
            "订正批次在预览后已被修改，请重新核对差异后再确认同步",
            details={"current_revision": a.revision},
        )

    # 复核预览→确认期间班级成员变化（包括布置日班籍 valid_to 变更与当前在班成员漂移）
    live_assigned_day_members = _teaching_member_ids_on_date(db, a.class_ref_id, a.assigned_date)
    sync_drift: Dict[str, Any] = {}
    if snap.get("assigned_day_member_ids") is not None and sorted(live_assigned_day_members) != sorted(
        snap.get("assigned_day_member_ids") or []
    ):
        sync_drift["assigned_day_member_ids"] = "订正布置日的班级成员已发生变化（如学生转班/离班）"
    if snap.get("ctx_member_ids") is not None and sorted(ctx.member_person_ids) != sorted(
        snap.get("ctx_member_ids") or []
    ):
        sync_drift["member_person_ids"] = "当前班级成员已发生变化（如学生转班/离班）"
    if sync_drift:
        raise LinkVersionConflict(
            "班级成员在预览后已发生变化（如学生离班/转班），请重新核对差异后再同步",
            details={"drift": sync_drift},
        )

    pv = _require_owned_paper(db, ctx, a.source_paper_version_id, a.class_ref_id)
    live_rev = int(pv.revision_counter or 1)
    if live_rev != int(snap["target_paper_revision"]):
        raise LinkVersionConflict(
            "试卷在预览后再次发生了核分修订，请重新核对差异后再同步"
        )
    live_stats = compute_paper_item_stats(
        db, ctx, pv.id, teaching_class_ids=[a.class_ref_id]
    )
    live_fp = (live_stats.get("cache") or {}).get("data_fingerprint")
    if snap.get("target_data_fingerprint") and live_fp and live_fp != snap["target_data_fingerprint"]:
        raise LinkVersionConflict("试卷小题得分在预览后再次更新，请重新核对差异后再同步")

    old_expected = set(_parse_expected_ids(a.expected_members_json))
    new_students: List[Dict[str, Any]] = list(snap.get("students") or [])
    new_by_pid = {int(s["identity_id"]): s for s in new_students}
    newly_added_pids = set(new_by_pid.keys()) - old_expected
    invalid_added = sorted(pid for pid in newly_added_pids if pid not in live_assigned_day_members)
    if invalid_added:
        raise LinkVersionConflict(
            "新增应交学生在订正布置日已不在本教学班，请重新核对差异后再同步",
            details={"invalid_added_person_ids": invalid_added},
        )

    base_rev = int(snap["base_assignment_revision"])
    claimed = db.execute(
        update(ImportBatch)
        .where(ImportBatch.id == batch.id, ImportBatch.status == "pending")
        .values(status="confirmed")
    )
    if claimed.rowcount != 1:
        db.rollback()
        raise LinkVersionConflict("同步预览凭据已被处理，请刷新页面")

    now = datetime.utcnow()
    next_assignment_rev = base_rev + 1
    bumped = db.execute(
        update(HomeworkAssignment)
        .where(
            HomeworkAssignment.id == a.id,
            HomeworkAssignment.status == "active",
            HomeworkAssignment.revision == base_rev,
        )
        .values(revision=next_assignment_rev, updated_at=now)
    )
    if bumped.rowcount != 1:
        db.rollback()
        raise LinkVersionConflict("订正批次在同步确认期间已被并发修改，请重新核对差异")

    latest_rev = _latest_revision(db, a.id)
    new_snapshot_version = (latest_rev.snapshot_version if latest_rev else 1) + 1
    target_rev = int(snap["target_paper_revision"])
    target_fp = snap.get("target_data_fingerprint")

    subs_by_pid = {
        r.person_id: r
        for r in db.query(HomeworkSubmission)
        .filter(HomeworkSubmission.assignment_id == a.id)
        .all()
    }
    all_item_rows = (
        db.query(WsHomeworkCorrectionItem)
        .filter(WsHomeworkCorrectionItem.assignment_id == a.id)
        .all()
    )
    items_by_pid_unit: Dict[Tuple[int, str], WsHomeworkCorrectionItem] = {
        (r.person_id, r.unit_id): r for r in all_item_rows
    }

    new_expected: Set[int] = set(new_by_pid.keys())

    # 1. 处理已有题目行：保留历史与逐题改对状态
    for r in all_item_rows:
        target_s = new_by_pid.get(r.person_id)
        target_items_map = (
            {it["unit_id"]: it for it in (target_s.get("items") or [])}
            if target_s is not None
            else {}
        )
        if r.unit_id not in target_items_map:
            if r.is_active == 1:
                r.is_active = 0
                r.removed_at_revision = new_snapshot_version
                r.updated_at = now

    # 2. 更新/新增目标题单（存活项保留 correction_status / correction_note / corrected_at）
    for s in new_students:
        pid = int(s["identity_id"])
        for idx, it in enumerate(s.get("items") or []):
            key = (pid, it["unit_id"])
            existing_r = items_by_pid_unit.get(key)
            if existing_r is not None:
                _apply_snapshot_to_item(existing_r, it, target_rev, idx)
                existing_r.is_active = 1
                existing_r.removed_at_revision = None
                existing_r.updated_at = now
            else:
                new_r = WsHomeworkCorrectionItem(
                    assignment_id=a.id,
                    person_id=pid,
                    unit_id=it["unit_id"],
                    label=it["label"],
                    source_paper_revision=target_rev,
                    is_active=1,
                    correction_status="pending",
                )
                _apply_snapshot_to_item(new_r, it, target_rev, idx)
                db.add(new_r)

        # 新应交学生：若尚无提交行则补一条（已有提交行绝不覆盖）
        if pid not in subs_by_pid:
            db.add(
                HomeworkSubmission(
                    assignment_id=a.id,
                    person_id=pid,
                    submission_status="missing",
                    evaluation=None,
                    submitted_at=None,
                    revision=1,
                )
            )

    # 3. 退单学生处理：已交/请假/有评价或已编辑者必须保留在应交名单与提交行里；
    #    未交且未编辑者移出应交名单并删除提交行（绝不重新计入分母），同时在历史修订中另存移出前状态。
    prior_removed_meta: Dict[str, Any] = dict(
        ((latest_rev.snapshot_payload_json or {}).get("removed_expected_students") or {})
        if latest_rev is not None
        else {}
    )
    for pid in old_expected - set(new_by_pid.keys()):
        sub_r = subs_by_pid.get(pid)
        preserve = sub_r is not None and (
            sub_r.submission_status in ("submitted", "excused")
            or bool(sub_r.evaluation)
            or (sub_r.revision or 1) > 1
        )
        if preserve:
            new_expected.add(pid)
        else:
            prev_status = sub_r.submission_status if sub_r is not None else "missing"
            prior_removed_meta[str(pid)] = {
                "previous_submission_status": prev_status,
                "removed_at_revision": new_snapshot_version,
            }
            if sub_r is not None:
                # 未交且未编辑的学生从应交名单移出（题目历史仍保存在 ws_homework_correction_item is_active=0）
                db.delete(sub_r)

    # 若之前移出的学生本次重新进入应交名单，则清除其移出标记
    for pid in new_expected:
        prior_removed_meta.pop(str(pid), None)

    sorted_expected = sorted(new_expected)
    a.expected_members_json = json.dumps(sorted_expected, ensure_ascii=False)
    a.source_paper_revision = target_rev
    a.source_data_fingerprint = target_fp
    if a.correction_mode == "selected_units" and snap.get("unit_ids") is not None:
        a.source_unit_ids_json = json.dumps(snap["unit_ids"], ensure_ascii=False)
    a.revision = next_assignment_rev

    db.add(
        WsHomeworkCorrectionRevision(
            assignment_id=a.id,
            snapshot_version=new_snapshot_version,
            action="synced_regrade",
            source_paper_version_id=a.source_paper_version_id,
            source_paper_revision=target_rev,
            source_data_fingerprint=target_fp,
            expected_members_json=a.expected_members_json,
            diff_summary_json=snap.get("diff_summary") or {},
            snapshot_payload_json={
                "scope_mode": snap.get("scope_mode") or "class",
                "scope_identity_ids": snap.get("scope_identity_ids"),
                "correction_mode": a.correction_mode,
                "unit_ids": snap.get("unit_ids"),
                "include_zero_loss": bool(a.source_include_zero_loss),
                "students": new_students,
                "excluded_students": snap.get("excluded_students") or [],
                "removed_expected_students": prior_removed_meta,
            },
            actor_teacher_id=teacher_id,
        )
    )
    db.commit()

    return {
        "assignment_id": a.id,
        "revision": next_assignment_rev,
        "snapshot_version": new_snapshot_version,
        "source_paper_revision": target_rev,
        "expected_count": len(sorted_expected),
        "idempotent_replay": False,
    }
