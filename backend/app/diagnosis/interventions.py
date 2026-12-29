"""Metric persistence, status aggregation, and unified follow-up/review queries.

Callers resolve the workspace scope first. Both homepage action summary and
review lists share ``query_follow_ups`` so counts, date boundaries, timezone,
deduplication (by record ID), and counting units stay strictly identical.
"""
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Set, Tuple

from sqlalchemy import and_, func, or_
from sqlalchemy.orm import Session, selectinload

from app.core.context import WorkspaceContext, resolve_timezone, today_in_timezone
from app.core.errors import InvalidScopeParam
from app.db.workspace_models import (
    AcademicYear,
    Enrollment,
    TeachingClassMember,
    WsInterventionTarget,
    WsStudentNote,
)

# ── 统一口径常量 ──
INTERVENTION_STATUSES = ("open", "done", "dismissed")
TARGET_OUTCOME_STATUSES = ("improved", "unchanged", "worsened", "classroom_observed", "pending")
NEXT_7D_DAYS = 7


def recommended_action_for_reason(
    reason: Optional[str],
    mode: str = "homeroom",
    *,
    allow_classroom_evidence: bool = True,
) -> Optional[Dict[str, str]]:
    """将不可比/待数据原因映射为明确操作提示（补录、等待、查登记、核对名册、登记课堂证据）。"""
    if not reason:
        return None
    code = str(reason).strip()
    if code in (
        "absent",
        "no_total_row",
        "no_subject_row",
        "rank_missing",
        "percentile_missing",
        "grade_score_missing",
        "invalid_score",
        "exact_date_missing",
        "no_exams",
    ) or any(k in code for k in ("缺考", "缺科", "缺指标", "缺少百分位", "缺少名次")):
        return {
            "action": "backfill",
            "label": "补录成绩",
            "detail": "存在缺考、缺科或缺失指标，可补录/核对原始成绩表。",
            "href": f"/upload?ws={mode}",
        }
    if code in ("no_comparable_exam", "not_due_yet", "one_exam"):
        if allow_classroom_evidence and code == "no_comparable_exam":
            return {
                "action": "record_classroom_evidence",
                "label": "等待新考试／登记课堂表现",
                "detail": "尚无新可比考试，可等待下次考试，或先登记课堂表现记录。",
                "href": "",
            }
        return {
            "action": "wait",
            "label": "等待新考试",
            "detail": "尚未到新考试节点，继续观察并等待下次可比考试。",
            "href": "",
        }
    if code in (
        "homework_incomparable",
        "no_baseline",
        "baseline_incomparable",
        "no_target_metric",
        "unsupported_metric",
        "reminder_only",
    ):
        return {
            "action": "check_record",
            "label": "查登记",
            "detail": "请核对起始参考值、目标指标或作业/跟进登记记录。",
            "href": f"/{mode}/homework" if code == "homework_incomparable" else "",
        }
    if code == "transferred_out":
        return {
            "action": "check_roster",
            "label": "核对名册",
            "detail": "该生已离班，保留历史跟进记录供查阅。",
            "href": f"/{mode}/members" if mode == "teaching" else "/homeroom/students",
        }
    return {
        "action": "check_record",
        "label": "查登记",
        "detail": "请结合学生档案核对原始数据与跟进记录。",
        "href": "",
    }
PAST_7D_DAYS = 7  # P1 §0.7 自然日回溯窗口（含当日）：[as_of - 6d, as_of]

FOLLOW_UP_FILTERS = (
    "all",
    "open",
    "closed",
    "due",
    "due_ready",
    "due_pending",
    "overdue",
    "today",
    "next_7d",
    "later",
    "undated",
    "past_7d_due",
    "ready",
    "pending",
    "actionable",
)
FOLLOW_UP_KINDS = ("all", "reminder", "intervention")


# ────────────────────────── 时区与日期边界 ──────────────────────────


def resolve_as_of(
    ctx: Any,
    as_of: Optional[date | datetime | str] = None,
    tz_name: Optional[str] = None,
) -> Tuple[date, str]:
    """解析统一参考日期与时区标识，供首页、复查列表和对照服务共同调用。"""
    _, tz_label = resolve_timezone(tz_name)
    if as_of is not None:
        if isinstance(as_of, datetime):
            return today_in_timezone(tz_name, now=as_of), tz_label
        if isinstance(as_of, date):
            return as_of, tz_label
        if isinstance(as_of, str):
            text = as_of.strip()
            try:
                return date.fromisoformat(text), tz_label
            except ValueError:
                pass
            try:
                parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
                return today_in_timezone(tz_name, now=parsed), tz_label
            except ValueError as exc:
                raise InvalidScopeParam(
                    "as_of must be an ISO date (YYYY-MM-DD)",
                    details={"param": "as_of"},
                ) from exc
        raise InvalidScopeParam(
            "as_of must be an ISO date (YYYY-MM-DD)",
            details={"param": "as_of"},
        )
    ctx_as_of = getattr(ctx, "as_of", None)
    if isinstance(ctx_as_of, datetime):
        return today_in_timezone(tz_name, now=ctx_as_of), tz_label
    if isinstance(ctx_as_of, date):
        return ctx_as_of, tz_label
    return today_in_timezone(tz_name), tz_label


def review_date_windows(as_of: date, tz_label: str) -> Dict[str, Any]:
    """显式输出各日期桶的精确边界，确保前后端口径透明无歧义。"""
    return {
        "as_of": as_of.isoformat(),
        "timezone": tz_label,
        "overdue_before": as_of.isoformat(),
        "today": as_of.isoformat(),
        "next_7d": {
            "start": (as_of + timedelta(days=1)).isoformat(),
            "end": (as_of + timedelta(days=NEXT_7D_DAYS)).isoformat(),
        },
        "past_7d_due": {
            "start": (as_of - timedelta(days=PAST_7D_DAYS - 1)).isoformat(),
            "end": as_of.isoformat(),
        },
    }


def classify_review_schedule(review_date: Optional[date], as_of: date) -> Dict[str, Any]:
    """按统一日期边界分类复查排期。

    主桶互斥且完备（任意未关闭记录恰好落入其一，不重不漏）：
    - ``overdue``：review_date < as_of（已逾期）
    - ``today``：review_date == as_of（今天到期）
    - ``next_7d``：as_of < review_date <= as_of + 7 天（未来 7 天，含第 7 天边界）
    - ``later``：review_date > as_of + 7 天
    - ``undated``：review_date 为空（绝不回落档案日期伪造到期）

    派生标记：
    - ``due``：review_date 非空且 <= as_of（等价于 overdue ∪ today）
    - ``past_7d_due``：独立回顾筛选 [as_of - 6 天, as_of]（不与主桶相加，避免重复合计）
    """
    if review_date is None:
        return {
            "schedule_bucket": "undated",
            "due": False,
            "overdue": False,
            "due_today": False,
            "upcoming_7d": False,
            "past_7d_due": False,
            "days_until_due": None,
        }
    delta = (review_date - as_of).days
    if delta < 0:
        bucket = "overdue"
    elif delta == 0:
        bucket = "today"
    elif delta <= NEXT_7D_DAYS:
        bucket = "next_7d"
    else:
        bucket = "later"
    past_start = as_of - timedelta(days=PAST_7D_DAYS - 1)
    return {
        "schedule_bucket": bucket,
        "due": delta <= 0,
        "overdue": delta < 0,
        "due_today": delta == 0,
        "upcoming_7d": 1 <= delta <= NEXT_7D_DAYS,
        "past_7d_due": past_start <= review_date <= as_of,
        "days_until_due": delta,
    }


# ────────────────────────── 记录分类与兼容口径 ──────────────────────────


def is_structured_intervention(note: WsStudentNote) -> bool:
    """结构化干预：status ∈ (open, done, dismissed) 或挂载了子目标行。"""
    return (note.status in INTERVENTION_STATUSES) or bool(note.targets)


def has_legacy_follow_up_text(note: WsStudentNote) -> bool:
    """旧文本跟进提醒：follow_up 非空白。"""
    return bool((note.follow_up or "").strip())


def is_follow_up_note(note: WsStudentNote) -> bool:
    """任一形态（仅旧文本、仅结构化、两者并存）均为有效跟进记录。"""
    return is_structured_intervention(note) or has_legacy_follow_up_text(note)


def follow_up_record_kind(note: WsStudentNote) -> Optional[str]:
    """单条记录唯一归类（按记录 ID 去重，两者并存归为干预，不双计）。"""
    if is_structured_intervention(note):
        return "intervention"
    if has_legacy_follow_up_text(note):
        return "reminder"
    return None


def follow_up_source_mode(note: WsStudentNote) -> Optional[str]:
    """区分仅旧文本（legacy_text）、仅结构化（structured）与两者并存（hybrid）。"""
    structured = is_structured_intervention(note)
    legacy = has_legacy_follow_up_text(note)
    if structured and legacy:
        return "hybrid"
    if structured:
        return "structured"
    if legacy:
        return "legacy_text"
    return None


def follow_up_record_status(note: WsStudentNote) -> Optional[str]:
    """记录级状态（open/done/dismissed），兼容旧文本与结构化记录。"""
    if note.status in INTERVENTION_STATUSES:
        return note.status
    if note.targets:
        statuses = [t.status for t in note.targets]
        return "open" if "open" in statuses else "done" if "done" in statuses else "dismissed"
    if has_legacy_follow_up_text(note):
        return "done" if (note.follow_up_done or 0) else "open"
    return None


def is_follow_up_open(note: WsStudentNote) -> bool:
    return follow_up_record_status(note) == "open"


# ────────────────────────── 统一作用域查询与计数 ──────────────────────────


def class_history_person_ids(
    db: Session, ctx: WorkspaceContext, candidates: Set[int]
) -> Set[int]:
    """候选人中属于本班本学年合法历史成员者（有效期与本学年重叠）。"""
    if not candidates or not ctx.class_ids or ctx.academic_year_id is None:
        return set()
    year = db.get(AcademicYear, ctx.academic_year_id)
    if year is None:
        return set()
    if ctx.mode == "homeroom":
        rows = (
            db.query(Enrollment.identity_id)
            .filter(
                Enrollment.admin_class_id.in_(list(ctx.class_ids)),
                Enrollment.identity_id.in_(sorted(candidates)),
                Enrollment.valid_from <= year.end_date,
                or_(
                    Enrollment.valid_to.is_(None),
                    Enrollment.valid_to >= year.start_date,
                ),
            )
            .distinct()
            .all()
        )
    else:
        rows = (
            db.query(TeachingClassMember.identity_id)
            .filter(
                TeachingClassMember.teaching_class_id.in_(list(ctx.class_ids)),
                TeachingClassMember.identity_id.in_(sorted(candidates)),
                TeachingClassMember.valid_from <= year.end_date,
                or_(
                    TeachingClassMember.valid_to.is_(None),
                    TeachingClassMember.valid_to >= year.start_date,
                ),
            )
            .distinct()
            .all()
        )
    return {row[0] for row in rows}


def follow_up_note_in_scope(
    note: WsStudentNote,
    ctx: Any,
    *,
    as_of: Optional[date] = None,
) -> bool:
    """单条跟进/干预记录是否落入当前工作台作用域（单生特征、整班批量特征与统一复查查询共用）。

    纯内存判定、零额外查库，确保单人/整班/首页/复查列表口径严格一致：
    - 必须为有效跟进/干预记录（仅旧文本、仅结构化或两者并存）；
    - 记录日期不得晚于参考日 as_of（排除未来日期档案）；
    - 若携带 attention-v1 快照：
      * academic_year_id（非空时）必须与当前学年一致；
      * class_ids（非空时）必须与当前班级集合有交集；
    - 教学域排除明确归属其他学科（note.subject_scope != ctx.subject）的记录。
    """
    if not is_follow_up_note(note):
        return False
    ref_date = as_of if as_of is not None else getattr(ctx, "as_of", None)
    if ref_date is not None and note.date is not None and note.date > ref_date:
        return False
    snapshot = note.baseline_value if isinstance(note.baseline_value, dict) else None
    if snapshot and snapshot.get("source") == "attention-v1":
        ctx_ay = getattr(ctx, "academic_year_id", None)
        snap_ay = snapshot.get("academic_year_id")
        if snap_ay is not None and ctx_ay is not None and snap_ay != ctx_ay:
            return False
        snap_classes = snapshot.get("class_ids") or []
        ctx_classes = getattr(ctx, "class_ids", ()) or ()
        if snap_classes and ctx_classes and not set(snap_classes).intersection(ctx_classes):
            return False
    mode = getattr(ctx, "mode", None) or getattr(ctx, "data_domain", None)
    ctx_subject = getattr(ctx, "subject", None)
    if (
        mode == "teaching"
        and note.subject_scope
        and ctx_subject
        and note.subject_scope != ctx_subject
    ):
        return False
    return True


def scoped_follow_up_notes(
    db: Session,
    ctx: WorkspaceContext,
    *,
    as_of: Optional[date] = None,
) -> List[WsStudentNote]:
    """统一作用域内的全部跟进/干预记录（按记录 ID 去重，兼容旧文本+结构化）。

    约束（与 N01 域隔离、班级边界、参考日及教学学科边界严格一致）：
    - 仅本域（data_domain == ctx.data_domain）且排除系统内部辅助行；
    - 人 ∈ 本班当前在册成员 ∪ 本班学年内合法历史成员（空范围绝不放宽）；
    - 经共用 ``follow_up_note_in_scope`` 统一校验参考日（排除未来日期档案）、
      attention-v1 快照学年/班级交集及教学域学科边界；
    - 仅以 note.id 去重：多目标不放大行数，旧文本与结构化并存不双计，同人多条全部保留。
    """
    if not ctx.class_ids and not ctx.member_person_ids:
        return []
    from app.api.students_mgmt import _human_notes_filter

    ref_date = as_of if as_of is not None else getattr(ctx, "as_of", None)

    rows = (
        db.query(WsStudentNote)
        .options(selectinload(WsStudentNote.targets))
        .filter(
            WsStudentNote.data_domain == ctx.data_domain,
            _human_notes_filter(),
            or_(
                WsStudentNote.status.in_(INTERVENTION_STATUSES),
                and_(
                    WsStudentNote.follow_up.isnot(None),
                    func.trim(WsStudentNote.follow_up) != "",
                ),
                WsStudentNote.targets.any(),
            ),
        )
        .order_by(WsStudentNote.date.asc(), WsStudentNote.id.asc())
        .all()
    )
    member_set = set(ctx.member_person_ids)
    candidates = {note.person_id for note in rows} - member_set
    qualified = member_set | class_history_person_ids(db, ctx, candidates)

    result: List[WsStudentNote] = []
    seen_ids: Set[int] = set()
    for note in rows:
        if note.id in seen_ids:
            continue
        if note.person_id not in qualified:
            continue
        if not follow_up_note_in_scope(note, ctx, as_of=ref_date):
            continue
        seen_ids.add(note.id)
        result.append(note)
    return result


def matches_follow_up_filter(
    record: Dict[str, Any],
    filter_key: str = "all",
    kind: str = "all",
) -> bool:
    """单条标准化跟进记录是否命中指定筛选参数（计数与列表共用唯一谓词）。"""
    if kind != "all" and record.get("record_kind") != kind:
        return False
    is_open = bool(record.get("is_open"))
    status = (record.get("contrast") or {}).get("status")
    bucket = record.get("schedule_bucket")
    if filter_key == "all":
        return True
    if filter_key == "open":
        return is_open
    if filter_key == "closed":
        return not is_open
    if filter_key == "due":
        return is_open and bool(record.get("due"))
    if filter_key == "due_ready":
        return is_open and bool(record.get("due")) and status == "ready"
    if filter_key == "due_pending":
        return is_open and bool(record.get("due")) and status == "pending"
    if filter_key == "overdue":
        return is_open and bucket == "overdue"
    if filter_key == "today":
        return is_open and bucket == "today"
    if filter_key == "next_7d":
        return is_open and bucket == "next_7d"
    if filter_key == "later":
        return is_open and bucket == "later"
    if filter_key == "undated":
        return is_open and bucket == "undated"
    if filter_key == "past_7d_due":
        return is_open and bool(record.get("past_7d_due"))
    if filter_key == "ready":
        return is_open and status == "ready"
    if filter_key == "pending":
        return is_open and status == "pending"
    if filter_key == "actionable":
        return is_open and (bool(record.get("due")) or status == "ready")
    raise InvalidScopeParam(
        "unsupported follow-up filter",
        details={"param": "filter", "filter": filter_key, "allowed": list(FOLLOW_UP_FILTERS)},
    )


def _record_bucket_counts(records: List[Dict[str, Any]]) -> Dict[str, int]:
    total_n = len(records)
    open_n = sum(1 for r in records if r["is_open"])
    closed_n = total_n - open_n
    due_n = sum(1 for r in records if r["is_open"] and r["due"])
    overdue_n = sum(1 for r in records if r["is_open"] and r["schedule_bucket"] == "overdue")
    today_n = sum(1 for r in records if r["is_open"] and r["schedule_bucket"] == "today")
    next_7d_n = sum(1 for r in records if r["is_open"] and r["schedule_bucket"] == "next_7d")
    later_n = sum(1 for r in records if r["is_open"] and r["schedule_bucket"] == "later")
    undated_n = sum(1 for r in records if r["is_open"] and r["schedule_bucket"] == "undated")
    past_7d_due_n = sum(1 for r in records if r["is_open"] and r["past_7d_due"])
    ready_n = sum(1 for r in records if r["is_open"] and r["contrast"]["status"] == "ready")
    pending_n = sum(1 for r in records if r["is_open"] and r["contrast"]["status"] == "pending")
    due_ready_n = sum(
        1 for r in records if r["is_open"] and r["due"] and r["contrast"]["status"] == "ready"
    )
    due_pending_n = sum(
        1 for r in records if r["is_open"] and r["due"] and r["contrast"]["status"] == "pending"
    )
    actionable_n = sum(
        1 for r in records if r["is_open"] and (r["due"] or r["contrast"]["status"] == "ready")
    )
    return {
        "total_n": total_n,
        "open_n": open_n,
        "closed_n": closed_n,
        "due_n": due_n,
        "overdue_n": overdue_n,
        "today_n": today_n,
        "next_7d_n": next_7d_n,
        "later_n": later_n,
        "undated_n": undated_n,
        "past_7d_due_n": past_7d_due_n,
        "ready_n": ready_n,
        "pending_n": pending_n,
        "due_ready_n": due_ready_n,
        "due_pending_n": due_pending_n,
        "actionable_n": actionable_n,
        # 兼容旧键：今天 + 未来 7 天到期（与已逾期不重叠，不再把过去 7 天重复计入）
        "due_this_week": today_n + next_7d_n,
    }


def _target_unit_counts(records: List[Dict[str, Any]]) -> Dict[str, int]:
    total_n = open_n = done_n = dismissed_n = ready_n = pending_n = 0
    for r in records:
        targets = r.get("targets") or []
        results_by_metric = {
            item.get("metric"): item
            for item in ((r.get("contrast") or {}).get("results") or [])
            if isinstance(item, dict) and item.get("metric")
        }
        for target in targets:
            total_n += 1
            t_status = target.get("status")
            if t_status == "open":
                open_n += 1
                res = results_by_metric.get(target.get("metric"))
                if res and res.get("status") == "ready":
                    ready_n += 1
                else:
                    pending_n += 1
            elif t_status == "done":
                done_n += 1
            elif t_status == "dismissed":
                dismissed_n += 1
    return {
        "total_n": total_n,
        "open_n": open_n,
        "done_n": done_n,
        "dismissed_n": dismissed_n,
        "ready_n": ready_n,
        "pending_n": pending_n,
    }


def _person_unit_counts(records: List[Dict[str, Any]]) -> Dict[str, int]:
    def distinct(predicate) -> int:
        return len({r["person_id"] for r in records if predicate(r)})

    return {
        "total_n": distinct(lambda _r: True),
        "open_n": distinct(lambda r: r["is_open"]),
        "closed_n": distinct(lambda r: not r["is_open"]),
        "due_n": distinct(lambda r: r["is_open"] and r["due"]),
        "due_ready_n": distinct(
            lambda r: r["is_open"] and r["due"] and r["contrast"]["status"] == "ready"
        ),
        "due_pending_n": distinct(
            lambda r: r["is_open"] and r["due"] and r["contrast"]["status"] == "pending"
        ),
        "overdue_n": distinct(lambda r: r["is_open"] and r["schedule_bucket"] == "overdue"),
        "today_n": distinct(lambda r: r["is_open"] and r["schedule_bucket"] == "today"),
        "next_7d_n": distinct(lambda r: r["is_open"] and r["schedule_bucket"] == "next_7d"),
        "undated_n": distinct(lambda r: r["is_open"] and r["schedule_bucket"] == "undated"),
        "past_7d_due_n": distinct(lambda r: r["is_open"] and r["past_7d_due"]),
    }


def query_follow_ups(
    db: Session,
    ctx: WorkspaceContext,
    *,
    as_of: Optional[date | datetime | str] = None,
    tz_name: Optional[str] = None,
    filter_key: str = "all",
    kind: str = "all",
) -> Dict[str, Any]:
    """首页计数与复查列表的唯一共同查询入口。

    - 同时覆盖仅旧文本提醒、仅结构化干预与两者并存记录；
    - 以记录 ID 去重，保留子目标明细与状态，不因多目标放大记录总数；
    - 统一日期边界、时区和班级/学科作用域，保证首页各数字与复查页筛选结果 1:1 对齐。
    """
    if filter_key not in FOLLOW_UP_FILTERS:
        raise InvalidScopeParam(
            "unsupported follow-up filter",
            details={"param": "filter", "filter": filter_key, "allowed": list(FOLLOW_UP_FILTERS)},
        )
    if kind not in FOLLOW_UP_KINDS:
        raise InvalidScopeParam(
            "unsupported follow-up kind",
            details={"param": "kind", "kind": kind, "allowed": list(FOLLOW_UP_KINDS)},
        )

    from app.api import _queries as q
    from app.diagnosis.research import _metric_options
    from app.diagnosis.review import review_contrast

    ref_date, tz_label = resolve_as_of(ctx, as_of=as_of, tz_name=tz_name)
    notes = scoped_follow_up_notes(db, ctx, as_of=ref_date)
    names = q.names_for(db, [n.person_id for n in notes])
    options = {m["value"]: m["label"] for m in _metric_options(db, ctx)}
    members = set(ctx.member_person_ids)

    all_records: List[Dict[str, Any]] = []
    for note in notes:
        record_kind = follow_up_record_kind(note)
        source_mode = follow_up_source_mode(note)
        record_status = follow_up_record_status(note) or "open"
        is_open = record_status == "open"
        schedule = classify_review_schedule(note.review_date, ref_date)
        in_roster = note.person_id in members
        if not in_roster:
            contrast = {
                "status": "pending",
                "reason": "transferred_out",
                "note": "已离班，本页不跨当前名册读取后续成绩",
                "recommended_action": recommended_action_for_reason(
                    "transferred_out", ctx.mode, allow_classroom_evidence=False
                ),
            }
        else:
            try:
                contrast = review_contrast(db, ctx, note, as_of=ref_date)
            except InvalidScopeParam:
                contrast = {
                    "status": "pending",
                    "reason": "unsupported_metric",
                    "note": "目标指标不适用于当前学段，请在学生档案核对",
                    "recommended_action": recommended_action_for_reason(
                        "unsupported_metric", ctx.mode
                    ),
                }
        if contrast.get("status") == "pending" and "recommended_action" not in contrast:
            contrast["recommended_action"] = recommended_action_for_reason(
                contrast.get("reason"), ctx.mode
            )
        targets = target_items(note)
        classroom_evidence_n = sum(
            1 for t in targets if (t.get("classroom_evidence") or "").strip()
        )
        priority = (
            4
            if not is_open
            else 0
            if schedule["overdue"]
            else 1
            if schedule["due_today"]
            else 2
            if contrast["status"] == "ready"
            else 3
        )
        all_records.append(
            {
                "id": note.id,
                "person_id": note.person_id,
                "name": names.get(note.person_id),
                "in_current_roster": in_roster,
                "record_kind": record_kind,
                "source_mode": source_mode,
                "problem": note.problem,
                "measures": note.measures,
                "follow_up": note.follow_up,
                "content": note.content,
                "subject": note.subject_scope,
                "start_date": (note.start_date or note.date).isoformat(),
                "review_date": note.review_date.isoformat() if note.review_date else None,
                "record_status": record_status,
                "is_open": is_open,
                "due": schedule["due"],
                "overdue": schedule["overdue"],
                "due_today": schedule["due_today"],
                "upcoming_7d": schedule["upcoming_7d"],
                "past_7d_due": schedule["past_7d_due"],
                "schedule_bucket": schedule["schedule_bucket"],
                "days_until_due": schedule["days_until_due"],
                "metric": note.target_metric,
                "targets": targets,
                "classroom_evidence_n": classroom_evidence_n,
                "target_summary": contrast.get("target_summary"),
                "metric_label": (
                    "普通跟进提醒（无成绩指标）"
                    if record_kind == "reminder"
                    else options.get(note.target_metric, "未设定或不适用的目标指标")
                ),
                "contrast": contrast,
                "priority": priority,
            }
        )

    all_records.sort(key=lambda r: (r["priority"], r["review_date"] or "9999", r["id"]))
    counts = _record_bucket_counts(all_records)
    reminders = [r for r in all_records if r["record_kind"] == "reminder"]
    interventions = [r for r in all_records if r["record_kind"] == "intervention"]
    units = {
        "reminders": _record_bucket_counts(reminders),
        "interventions": _record_bucket_counts(interventions),
        "targets": _target_unit_counts(all_records),
        "persons": _person_unit_counts(all_records),
    }
    matched = [r for r in all_records if matches_follow_up_filter(r, filter_key, kind)]
    return {
        "as_of": ref_date.isoformat(),
        "timezone": tz_label,
        "active_filter": filter_key,
        "active_kind": kind,
        "matched_n": len(matched),
        "records": matched,
        "summary": {
            "total_n": counts["total_n"],
            "due_n": counts["due_n"],
            "ready_n": counts["ready_n"],
            "pending_n": counts["pending_n"],
        },
        "counts": counts,
        "units": units,
        "date_windows": review_date_windows(ref_date, tz_label),
    }


def target_items(note):
    rows = list(note.targets)
    if rows:
        return [
            dict(
                metric=t.metric,
                baseline_value=t.baseline_value,
                status=t.status,
                closed_at=t.closed_at.isoformat() if t.closed_at else None,
                result_note=getattr(t, "result_note", None),
                classroom_evidence=getattr(t, "classroom_evidence", None),
                evidence_date=(
                    t.evidence_date.isoformat()
                    if getattr(t, "evidence_date", None)
                    else None
                ),
                outcome_status=getattr(t, "outcome_status", None),
            )
            for t in rows
        ]
    if note.status and note.target_metric:
        return [
            dict(
                metric=note.target_metric,
                baseline_value=note.baseline_value,
                status=note.status,
                closed_at=None,
                result_note=None,
                classroom_evidence=None,
                evidence_date=None,
                outcome_status=None,
            )
        ]
    return []


def check_input(req):
    fields = req.model_fields_set
    if 'targets' in fields and {'target_metric', 'baseline_value'} & fields:
        raise InvalidScopeParam('targets cannot be combined with legacy metric fields', details={'param': 'targets'})
    if 'targets' in fields and not req.targets:
        raise InvalidScopeParam('至少选择一个目标指标', details={'param': 'targets'})


def options_for(db, ctx):
    from app.analysis.definitions import metric_options
    from app.rollover.service import get_active_grade
    grade = ctx.grade if ctx.grade is not None else int(get_active_grade(db))
    options = metric_options(grade)
    if ctx.mode == 'teaching':
        options = [m for m in options if m['value'] in (f'subject:{ctx.subject}', f'subject_grade:{ctx.subject}')]
    return options


def ensure_legacy_target(note):
    if not note.targets and note.status and note.target_metric:
        note.targets.append(WsInterventionTarget(metric=note.target_metric,
            baseline_value=note.baseline_value, status=note.status))


def aggregate(note):
    if not note.targets:
        return
    statuses = [t.status for t in note.targets]
    note.status = 'open' if 'open' in statuses else 'done' if 'done' in statuses else 'dismissed'
    note.follow_up_done = 0 if note.status == 'open' else 1
    # Legacy fields remain the first metric's projection, never overwrite
    # attention / goal-line snapshots（B4 #11：goal-line-v1 快照记录原版本线
    # 定义与历次距离，被数值基线覆盖会让复查失去追溯依据、绕过重复检查）。
    first = note.targets[0]
    note.target_metric = first.metric
    if (note.baseline_value or {}).get("source") not in ("attention-v1", "goal-line-v1"):
        note.baseline_value = first.baseline_value
    note.updated_at = datetime.utcnow()


def apply_targets(db, ctx, note, inputs, anchor_changed=False):
    from app.api.students_mgmt import _validate_manual_baseline
    from app.diagnosis.review import capture_baseline, _is_strictly_before, _numeric_baseline_value, metric_meta_or_422, unit_of_metric
    import math
    ensure_legacy_target(note)
    existing = {t.metric: t for t in note.targets}
    allowed = {o['value'] for o in options_for(db, ctx)}
    seen = set()
    for item in inputs:
        metric = item.metric.strip()
        if metric in seen or not metric:
            raise InvalidScopeParam('目标指标不可重复或为空', details={'param': 'targets'})
        seen.add(metric)
        old = existing.get(metric)
        # Historical unsupported metrics can be retained/closed, but cannot expand read access.
        if metric not in allowed and (old is None or (item.status == 'open' and old.status != 'open')):
            raise InvalidScopeParam('目标指标不适用于当前学段或任教学科', details={'param': 'targets', 'metric': metric})
        row = old or WsInterventionTarget(metric=metric, status='open')
        if old is None:
            note.targets.append(row)
        if 'baseline_value' in item.model_fields_set and item.baseline_value is not None:
            _validate_manual_baseline(db, ctx, item.baseline_value, metric)
            baseline = dict(item.baseline_value)
            unit = unit_of_metric(metric_meta_or_422(db, ctx, metric))
            numeric = _numeric_baseline_value(baseline, unit)
            if numeric is None or not math.isfinite(numeric):
                raise InvalidScopeParam('起始参考值或单位与目标指标不一致', details={'param': 'targets'})
            if baseline.get('metric', metric) != metric:
                raise InvalidScopeParam('起始参考值与目标指标不一致', details={'param': 'targets'})
            baseline.update(metric=metric, source='teacher')
            row.baseline_value = baseline
        elif old is None or ('baseline_value' in item.model_fields_set and item.baseline_value is None) or (
            anchor_changed and (row.baseline_value or {}).get('source') != 'teacher'
            and not _is_strictly_before(row.baseline_value or {}, note.start_date or note.date)
        ):
            row.baseline_value = capture_baseline(db, ctx, note.person_id, metric, anchor=note.start_date or note.date)
        if row.status != item.status or (item.status != 'open' and row.closed_at is None):
            row.closed_at = None if item.status == 'open' else datetime.utcnow()
        row.status = item.status
        # B3 (#10): per-target result, classroom evidence & outcome_status (independent of close status)
        evidence_updated = False
        if 'result_note' in item.model_fields_set:
            text = (item.result_note or '').strip()
            new_note = text or None
            if new_note != row.result_note and new_note is not None:
                evidence_updated = True
            row.result_note = new_note
        if 'classroom_evidence' in item.model_fields_set:
            text = (item.classroom_evidence or '').strip()
            new_ev = text or None
            if new_ev != row.classroom_evidence and new_ev is not None:
                evidence_updated = True
            row.classroom_evidence = new_ev
        if 'evidence_date' in item.model_fields_set:
            raw_date = (item.evidence_date or '').strip()
            if raw_date:
                try:
                    row.evidence_date = date.fromisoformat(raw_date)
                except ValueError as exc:
                    raise InvalidScopeParam(
                        'evidence_date must be YYYY-MM-DD',
                        details={'param': 'targets', 'metric': metric, 'evidence_date': raw_date},
                    ) from exc
            else:
                row.evidence_date = None
        if 'outcome_status' in item.model_fields_set:
            if item.outcome_status is not None and item.outcome_status not in TARGET_OUTCOME_STATUSES:
                raise InvalidScopeParam(
                    'invalid outcome_status',
                    details={'param': 'targets', 'metric': metric, 'outcome_status': item.outcome_status},
                )
            row.outcome_status = item.outcome_status
        if evidence_updated and 'evidence_date' not in item.model_fields_set and row.evidence_date is None:
            row.evidence_date = getattr(ctx, 'as_of', None) or today_in_timezone()
    for metric, row in existing.items():
        if metric not in seen and row.status == 'open':
            row.status, row.closed_at = 'dismissed', datetime.utcnow()
    aggregate(note)


def sync_legacy_edit(note, req, db=None, ctx=None):
    """Keep pre-existing whole-note close/edit clients working."""
    fields = req.model_fields_set
    ensure_legacy_target(note)
    if not note.targets:
        return
    if 'target_metric' in fields or 'baseline_value' in fields or 'start_date' in fields or 'date' in fields:
        first = note.targets[0]
        if note.target_metric is None:
            for row in note.targets:
                if row.status == 'open':
                    row.status, row.closed_at = 'dismissed', datetime.utcnow()
            # Explicit legacy clearing still preserves the metric history.
        else:
            first.metric = note.target_metric
            if (note.baseline_value or {}).get('source') not in ('attention-v1', 'goal-line-v1'):
                first.baseline_value = note.baseline_value
    if db is not None and ({'start_date', 'date'} & fields):
        from app.diagnosis.review import capture_baseline, _is_strictly_before
        for row in note.targets:
            baseline = row.baseline_value or {}
            if baseline.get('source') != 'teacher' and not _is_strictly_before(baseline, note.start_date or note.date):
                row.baseline_value = capture_baseline(db, ctx, note.person_id, row.metric, anchor=note.start_date or note.date)
    if 'status' in fields or 'follow_up_done' in fields:
        state = note.status
        for row in note.targets:
            if state == 'open' or row.status == 'open':
                row.status = state
                row.closed_at = None if state == 'open' else datetime.utcnow()
    aggregate(note)
