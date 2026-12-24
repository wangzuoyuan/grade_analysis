"""P1-B1 诊断特征层（六类指标）服务实现（契约 docs/diagnosis-roadmap/p1-contracts.md §2）。

服务签名（冻结，B2/B3/B4 依赖）::

    student_features(db, scope, person_id: int, academic_year_id: int) -> dict
    class_features(db, scope, academic_year_id: int) -> dict   # 每生 features 列表 + 班级级汇总

``scope`` 是已解析的 WorkspaceContext（app.core.context，与 chat_tools 的
resolve_scope_snapshot 同源机制）；``academic_year_id`` 必须与 scope 解析出的
学年一致（作用域已钉死学年，跨年取数按 422 拒绝）。

口径红线（契约 §0，违反即返工）：
- 成绩取数一律走 ``_queries.readable_facts`` 统一可读事实口径（v2.1/F09）：
  班主任域=本班全科+总分（含经五条件门的教学投影行）；教学域=仅任教学科、
  绝无总分行。缺总体指标输出 ``status: "not_computable"`` + ``missing_reason``，
  绝不跨域取数（教学域绝不借读行政班总分）。
- 缺失纪律：缺考不转 0、不进分母、不残留上次值、不伪造连续。名次解析
  ``definitions.resolve_year_rank``、段位 ``definitions.band_flags``、偏科
  ``definitions.subject_weakness_subjects``、百分位归一化
  ``definitions.normalized_percentile`` 全部复用共享定义，本模块不重新实现。
- 作业行为复用 app/api/homework.py 的事件读取与按天连缺算法
  （整班 ``_person_events_for_members``、单生 ``_person_events`` 与共用
  ``_streak_lines_of`` 等），班主任按学科分线、教学按班单线；无有效批次
  时 trend="无数据"，只给计数特征。
- 教师关注读 ws_student_note（N01 域隔离：只读本域；_human_notes_filter
  排除作业考勤/预警解除/迁移等系统辅助行），空数据如实输出 null。
- 时间窗口（7/30 天）按自然日回溯、窗口边界含当日（§0.7），锚点为
  scope.as_of。

输出形状：§2 JSONC 逐字段实现；每个指标对象额外携带
``status``（"ok" | "not_computable"）与 ``missing_reason``（§0.2 的
not_computable 机制的落地字段），missing_reason 取值：
  no_exam_data / no_main3_row / rank_missing / percentile_missing /
  no_main3_percentile（服务层学年错配另有 422，不进 JSON）；
  teaching_no_total（2026-10-18 修复 12.2：教学域只存任教学科、无总分
  口径，总分依赖指标结构性不可算——与「数据没导」的 no_main3_row 区分，
  B2 类型引擎据此把总分依赖的学生类型标 not_computable）。

考试标识契约（2026-10-18 修复 3，docs/contracts/exam-events.md「读取」）：
分组 key 即 exam_key（事件=event:<id>；无事件=考试名）；对外 exam_name
字段一律人类可读名，另附 exam_key；入参（exam_name/anchor_exam 等）双收
key 与唯一考试名（``resolve_exam_key`` 唯一归一），同名多场必须用 key；
时间线截断先归一到 key 再比较，锚点本身保留。
"""

from collections import defaultdict
from datetime import date, timedelta
from typing import Dict, List, Optional, Sequence, Tuple

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.analysis import definitions as defs
from app.analysis import validity as val
from app.analysis.config import get_band_config
from app.api import _queries as q
from app.api.homework import (
    DEFAULT_TOTAL_TYPE,
    _effective_status,
    _evaluation_tone,
    _forgot_of,
    _is_pure_missing,
    _line_key_of,
    _parse_expected_ids,
    _person_events,
    _person_events_for_members,
    _streak_lines_of,
)
from app.core.context import WorkspaceContext
from app.core.errors import InvalidScopeParam, ResourceOutOfScope
from app.db.workspace_models import ScoreFact, WsStudentIdentity, WsStudentNote
from app.diagnosis import thresholds as th

# 教师关注「接触类」档案分类（notes/router.py CATEGORIES 的接触子集；
# 观察/奖惩/其他不构成 last_contact.kind）。
CONTACT_CATEGORIES = ("谈话", "家访", "家长沟通")

# main3 缺失原因（missing_reason 词表，契约 §2 实现要点）
NO_EXAM_DATA = "no_exam_data"
NO_MAIN3_ROW = "no_main3_row"
RANK_MISSING = "rank_missing"
PERCENTILE_MISSING = "percentile_missing"
NO_MAIN3_PERCENTILE = "no_main3_percentile"
MAIN3_ABSENT = "main3_absent"  # 有总分行但 score=NULL（登记缺考；行内残留指标绝不取用）




class _ScopeShim:
    """resolve_scope_snapshot 快照 dict 的属性访问适配。

    与 changes.py 的双载体先例一致：服务函数同时接受 WorkspaceContext
    与 chat 工具链的快照 dict（键同源），内部一律按属性访问。"""

    def __init__(self, snapshot: dict):
        self._data = snapshot

    def __getattr__(self, name: str):
        try:
            value = self._data[name]
        except KeyError as exc:
            raise AttributeError(name) from exc
        if name == "as_of" and isinstance(value, str):
            from datetime import date as _date
            return _date.fromisoformat(value)
        return value


# ────────────────────────────── 服务入口（签名冻结） ──────────────────────────────


def student_features(db: Session, scope, person_id: int, academic_year_id: int) -> dict:
    if isinstance(scope, dict):
        scope = _ScopeShim(scope)
    """单生六类指标（契约 §2 返回 JSON 的唯一实现，B2/B3/B4 同源）。"""
    _check_year(scope, academic_year_id)
    if person_id not in scope.member_person_ids:
        raise ResourceOutOfScope(
            "person not in current scope", details={"person_id": person_id}
        )
    return _compute_student(db, scope, person_id, get_band_config(db), th.get_trend_thresholds(db))


def _parse_anchor_date(anchor_date_str):
    """锚点日期字符串 → date；月精度/缺失 → None（该锚点整组回退当前时点）。"""
    if isinstance(anchor_date_str, str):
        try:
            return date.fromisoformat(anchor_date_str)
        except ValueError:
            return None
    return None


def class_features(db: Session, scope, academic_year_id: int, anchor_exam: Optional[str] = None) -> dict:
    """班级特征（单锚点或当前时点）；多锚点批量请用 class_features_at_anchors。"""
    payloads = class_features_at_anchors(
        db, scope, academic_year_id, [anchor_exam] if anchor_exam else []
    )
    return payloads[anchor_exam]


def class_features_at_anchors(
    db: Session, scope, academic_year_id: int, anchor_exams: Optional[List[str]] = None
) -> Dict[Optional[str], dict]:
    """班级特征 · 多锚点一次取数装配（P3 队列清单性能路径）。

    返回 {锚点考试名（或 None=当前时点）: class_features 载荷}。锚点语义
    （契约 p3 §2.1）：考试时间线截断至该场（含），作业/教师关注窗口锚定
    该场考试日期；日期月精度/缺失 → **整组回退当前时点**（成绩不截断、
    行为窗口用 scope.as_of，绝不混合两种时点），timepoint_basis 如实标注
    current_time_point。每生基础数据只取一次，锚点间只做截断与窗口过滤。
    成员为当前名册。
    """
    if isinstance(scope, dict):
        scope = _ScopeShim(scope)
    _check_year(scope, academic_year_id)
    band_config = get_band_config(db)
    trend_thresholds = th.get_trend_thresholds(db)
    anchors: List[Optional[str]] = list(anchor_exams or [])
    if None in anchors:
        raise InvalidScopeParam(
            "anchor_exams must be non-empty exam names",
            details={"param": "anchor_exams"},
        )
    anchor_dates: Dict[str, dict] = {}
    if anchors:
        summaries = q.readable_exam_summaries(db, scope)  # 一次解析全部锚点日期
        by_name = {e.get("exam_key", e["exam_name"]): e["exam_date"] for e in summaries}
        labels = {e.get("exam_key", e["exam_name"]): e["exam_name"] for e in summaries}
        keys = {
            e.get("exam_key", e["exam_name"]): output_exam_key(
                e.get("exam_key", e["exam_name"]), e["exam_name"]
            )
            for e in summaries
        }
        for e in summaries:
            if sum(other["exam_name"] == e["exam_name"] for other in summaries) == 1:
                by_name[e["exam_name"]] = e["exam_date"]
                labels[e["exam_name"]] = e["exam_name"]
                keys[e["exam_name"]] = output_exam_key(
                    e.get("exam_key", e["exam_name"]), e["exam_name"]
                )
        for name in anchors:
            if name not in by_name:
                raise ResourceOutOfScope(
                    "anchor exam not found in current scope",
                    details={
                        "exam_name": name,
                        "data_domain": scope.data_domain,
                        # 双标清单（修复 3）：同名多场时只有 exam_key 能唯一定位
                        "available_exams": [
                            f"{e['exam_name']} ({output_exam_key(e.get('exam_key', e['exam_name']), e['exam_name'])})"
                            for e in summaries
                        ],
                    },
                )
            date_str = by_name[name]  # None=无日期；"YYYY-MM"=月精度
            anchor_dates[name] = {
                "exam_name": labels.get(name, name),
                "exam_key": keys.get(name, name),
                "date_str": date_str,
                "date": _parse_anchor_date(date_str),
            }

    members = sorted(scope.member_person_ids)
    names = q.names_for(db, members)
    buckets: Dict[Optional[str], dict] = {
        name: {"students": [], "type_inputs": []} for name in ([*anchors, None] if anchors else [None])
    }
    # 月精度/缺失日期的锚点：整组回退当前时点（成绩时间线不截断、作业/
    # 关注窗口用 scope.as_of），与 None 桶完全同参——绝不混合「历史成绩 +
    # 当前行为」两种时点。直接复用 None 桶装配，不重复计算。
    unresolved = {name for name, info in anchor_dates.items() if info["date"] is None}
    compute_buckets = [name for name in buckets if name not in unresolved]
    bases = _fetch_class_bases(db, scope, members)
    for person_id in members:
        base = bases[person_id]  # 班内及锚点间共用（一次取数）
        for anchor in compute_buckets:
            info = anchor_dates.get(anchor) if anchor is not None else None
            anchor_date = info["date"] if info else None
            anchor_key = (
                (True, info["date_str"] or "", anchor)
                if info is not None and info["date_str"] is not None
                else None
            )
            features = _compute_student(
                db,
                scope,
                person_id,
                band_config,
                trend_thresholds,
                anchor_exam=anchor,
                anchor_key=anchor_key,
                anchor_date=anchor_date,
                base=base,
            )
            buckets[anchor]["students"].append(
                {"person_id": person_id, "name": names.get(person_id), "features": features}
            )
            ind = features["indicators"]
            buckets[anchor]["type_inputs"].append(
                {
                    "person_id": person_id,
                    "valid_exam_count": features["data_quality"]["valid_exam_count"],
                    "bands": ind["current_level"]["bands"],
                    "stability_label": ind["stability"]["label"],
                    "stability_reversal_count": ind["stability"]["reversal_count"],
                    "stability_valid_points": ind["stability"]["valid_points"],
                    "direction_recent": ind["trend"]["direction_recent"],
                    "streak_kind": ind["trend"]["streak"]["kind"],
                    "streak_count": ind["trend"]["streak"]["count"],
                    "consecutive_streak_kind": ind["trend"]["consecutive_streak"]["kind"],
                    "consecutive_streak_count": ind["trend"]["consecutive_streak"]["count"],
                    "imbalance_severe": ind["imbalance"]["severe"],
                    "homework_missing_30d": ind["homework_behavior"]["missing_30d"],
                    "homework_current_streak_days": ind["homework_behavior"]["current_streak_days"],
                }
            )

    for name in unresolved:
        buckets[name] = buckets[None]  # 整组当前时点（同参复用，见上方注释）

    missing_stats = _class_missing_stats(db, scope)  # 锚点无关，一次计算共用

    def _payload(anchor: Optional[str], bucket: dict) -> dict:
        anchor_payload = (
            {
                "exam_name": anchor_dates[anchor].get("exam_name", anchor),
                "exam_key": anchor_dates[anchor].get("exam_key", anchor),
                "exam_date": anchor_dates[anchor]["date_str"],
                "date_resolved": anchor_dates[anchor]["date"] is not None,
                "timepoint_basis": (
                    "exam_anchor" if anchor_dates[anchor]["date"] is not None else "current_time_point"
                ),
            }
            if anchor is not None
            else None
        )
        return {
            "academic_year_id": academic_year_id,
            "calc_version": th.CALC_VERSION,
            "scope_mode": scope.mode,
            "anchor": anchor_payload,
            "student_count": len(members),
            "students": bucket["students"],
            "class_summary": {
                "type_inputs": bucket["type_inputs"],
                "missing_stats": missing_stats,
            },
        }

    return {anchor: _payload(anchor, bucket) for anchor, bucket in buckets.items()}


def _check_year(scope: WorkspaceContext, academic_year_id: int) -> None:
    if academic_year_id != scope.academic_year_id:
        raise InvalidScopeParam(
            "academic_year_id does not match the resolved scope",
            details={
                "academic_year_id": academic_year_id,
                "scope_academic_year_id": scope.academic_year_id,
            },
        )


# ────────────────────────────── 单生计算 ──────────────────────────────


def _exam_sort_key(exams: Dict[str, dict], name: str):
    """与 _ordered_exam_names 完全一致的排序键（锚点截断按同一比较口径）。"""
    display = exams[name]["display_date"]
    return (display is not None, display or "", name)


def resolve_exam_key(exams: Dict[str, dict], given: Optional[str]) -> Optional[str]:
    """入参考试标识（exam_key 或考试名）→ ``_group_exams`` 分组 key。

    契约（docs/contracts/exam-events.md「读取」）：选择器优先传稳定
    exam_key，界面显示名称和日期；旧名称调用保留兼容，同名多场必须用
    key 定位。分组 key 空间：事件事实 ``event:<root_id>``；无事件事实的
    key 就是考试名本身（兼容 ``legacy:名称|日期`` 形式，取名称段）。
    考试名仅在该生可读考试中唯一时可用于定位；无法唯一定位 → None。"""
    if not given:
        return None
    if given in exams:
        return given
    label = given
    if given.startswith("legacy:"):
        # readable_exam_summaries 的 legacy 键与 B1 分组键（名称）不同源，取名称段归一
        label = given[len("legacy:"):].rsplit("|", 1)[0]
    matches = [key for key, bucket in exams.items() if bucket.get("exam_name") == label]
    return matches[0] if len(matches) == 1 else None


def output_exam_key(summary_key: str, exam_name: str) -> str:
    """对外输出的 exam_key 统一到 B1 分组键空间：``readable_exam_summaries``
    的 legacy 键（``legacy:名称|日期``）归一为考试名（契约：无事件事实
    exam_key==exam_name），事件键 ``event:<id>`` 原样保留。"""
    if str(summary_key).startswith("legacy:"):
        return exam_name
    return summary_key


def _truncate_at_anchor(
    exams: Dict[str, dict], ordered: List[str], anchor_exam: str, anchor_key
) -> List[str]:
    """时间线截断至锚点考试（含该场）：该生有锚点行 → 按位置截断（最稳，
    锚点先用 resolve_exam_key 归一到分组 key，名称/key 入参同一 bucket）；
    没有锚点行（缺考/未导入）→ 按锚点排序键比较截断，只保留不晚于锚点的
    场次。比较只用 (有日期, 日期) 前两元——第三元在 key 与考试名混用时会
    退化成无效字典序（'1'<'e' 曾把锚点考试本身误截断，2026-10-18 审查
    修复 3），同日期无法证明更晚时保守保留。"""
    resolved = resolve_exam_key(exams, anchor_exam)
    if resolved is not None:
        return ordered[: ordered.index(resolved) + 1]
    if anchor_key is None:
        return ordered
    anchor_prefix = (bool(anchor_key[0]), anchor_key[1] or "")
    return [
        name for name in ordered if _exam_sort_key(exams, name)[:2] <= anchor_prefix
    ]


def _scope_axis(entries, db) -> Tuple[Dict[int, set], Dict[str, Optional[str]]]:
    """范围考试轴（A5 / #7 连续性判断的依据）：全部可读事实按班级归并的
    考试 key 集合，以及各考试的展示日期（取最大）。

    只用于回答「两次相邻有效比较之间，同一班级是否还考过别的试」：中间
    还有考试（该生缺考、未导入或名次无效）就不算「连续考试」。键空间与
    ``_group_exams`` 完全一致（事件 ``event:<id>``，无事件 = 考试名）。"""
    by_class: Dict[int, set] = defaultdict(set)
    dates: Dict[str, Optional[str]] = {}
    for entry in entries:
        fact = entry.fact
        key = q.fact_key(db, fact) if fact.exam_event_id else fact.exam_name
        by_class[entry.class_ref_id].add(key)
        shown = q.display_exam_date(fact)
        if shown is not None and (dates.get(key) is None or shown > dates[key]):
            dates[key] = shown
    return by_class, dates


def _student_axis(own_classes, axis_by_class, axis_dates) -> List[str]:
    """该生考试轴：其所在班级的全部考试 key，按与 ``_ordered_exam_names``
    相同的比较口径排序（有日期在前按日期升序，无日期视为更早，key 兜底）。"""
    keys: set = set()
    for class_ref_id in own_classes:
        keys |= axis_by_class.get(class_ref_id, set())
    return sorted(
        keys,
        key=lambda key: (
            axis_dates.get(key) is not None, axis_dates.get(key) or "", key
        ),
    )


def _exams_between(axis: List[str], from_key: str, to_key: str) -> List[str]:
    """考试轴上严格位于两场之间的考试 key（时间线序）。任一端不在轴上
    （理论上不发生：学生自身行必在其班级考试轴内）→ 视为无证据，返回空。"""
    try:
        start, end = axis.index(from_key), axis.index(to_key)
    except ValueError:
        return []
    return axis[start + 1 : end]


def _fetch_student_base(db: Session, scope: WorkspaceContext, person_id: int):
    """单生基础数据（成绩分组 + 考试轴 + 作业事件轴 + 档案行）。

    锚点间完全共用、只在截断/窗口过滤上分叉——多锚点重算（P3 队列清单）
    一次取数多次装配，避免「每生 × 每场」重复查询。范围全部可读事实
    只读一次：本人行用于装配，全部行用于构建班级考试轴（与整班路径
    ``_fetch_class_bases`` 同一轴，保证单生与整班结果逐字段一致）。"""
    entries_all = q.readable_facts(db, scope)
    entries = [entry for entry in entries_all if entry.person_id == person_id]
    exams = _group_exams(entries, db)
    ordered = _ordered_exam_names(exams)
    events, line_axis_map = _person_events(
        db, scope, person_id, academic_year_id=scope.academic_year_id, all_history=False
    )
    from sqlalchemy.orm import selectinload

    from app.api.students_mgmt import _human_notes_filter

    note_rows = (
        db.query(WsStudentNote)
        .options(selectinload(WsStudentNote.targets))
        .filter(
            WsStudentNote.data_domain == scope.data_domain,
            WsStudentNote.person_id == person_id,
            _human_notes_filter(),
        )
        .all()
    )
    axis = _student_axis(
        {entry.class_ref_id for entry in entries}, *_scope_axis(entries_all, db)
    )
    return exams, ordered, events, line_axis_map, note_rows, axis


def _fetch_class_bases(db: Session, scope: WorkspaceContext, members: List[int]):
    """整班基础事实一次读取，按人装配成 _compute_student 的原有入参。"""
    if not members:
        return {}
    facts_by_person = defaultdict(list)
    entries_all = q.readable_facts(db, scope, member_ids=members)
    for entry in entries_all:
        facts_by_person[entry.person_id].append(entry)
    events_by_person = _person_events_for_members(db, scope, members, scope.academic_year_id)
    axis_by_class, axis_dates = _scope_axis(entries_all, db)

    from sqlalchemy.orm import selectinload

    from app.api.students_mgmt import _human_notes_filter

    notes_by_person = defaultdict(list)
    for start in range(0, len(members), 400):
        notes = (
            db.query(WsStudentNote)
            .options(selectinload(WsStudentNote.targets))
            .filter(
                WsStudentNote.data_domain == scope.data_domain,
                WsStudentNote.person_id.in_(members[start:start + 400]),
                _human_notes_filter(),
            )
            .all()
        )
        for note in notes:
            notes_by_person[note.person_id].append(note)

    bases = {}
    for pid in members:
        own = facts_by_person[pid]
        exams = _group_exams(own, db)
        events, line_axis = events_by_person[pid]
        axis = _student_axis({entry.class_ref_id for entry in own}, axis_by_class, axis_dates)
        bases[pid] = (
            exams, _ordered_exam_names(exams), events, line_axis, notes_by_person[pid], axis
        )
    return bases


def _is_teaching_scope(scope) -> bool:
    """教学域判定（WorkspaceContext 与 chat 快照 dict 双载体兼容）。"""
    domain = getattr(scope, "data_domain", None) or getattr(scope, "mode", None)
    return domain == "teaching"


def _exam_has_valid_score(bucket: dict) -> bool:
    """该场是否提供任何有效成绩证据（有效原始分，含真实零分，屏蔽缺考与非法原始分）。

    2026-10-18 审查修复 12.1 + A1 统一口径：全缺考或仅非法原始分不算有效考试。"""
    for fact in bucket["subjects"].values():
        if fact is not None and val.evaluate_fact_validity(fact, subject=fact.subject).is_valid:
            return True
    for fact in bucket["totals"].values():
        if fact is not None and val.evaluate_fact_validity(fact, total_type=fact.total_type).is_valid:
            return True
    return False


def _compute_student(
    db: Session,
    scope: WorkspaceContext,
    person_id: int,
    band_config: dict,
    trend_thresholds: Optional[dict] = None,
    anchor_exam: Optional[str] = None,
    anchor_key=None,
    anchor_date: Optional[date] = None,
    base=None,
) -> dict:
    as_of = anchor_date if anchor_date is not None else scope.as_of
    if base is None:
        base = _fetch_student_base(db, scope, person_id)
    exams, full_ordered, events, line_axis_map, note_rows, axis = base
    ordered = full_ordered
    if anchor_exam is not None:
        ordered = _truncate_at_anchor(exams, full_ordered, anchor_exam, anchor_key)

    teaching = _is_teaching_scope(scope)
    # 2026-10-24 起名次按学籍代码选列（学籍=1 学籍排名优先、非 1 只认
    # 年级排名、未采集维持学籍排名优先）
    identity = db.get(WsStudentIdentity, person_id)
    person_xueji = identity.xueji if identity is not None else None
    current_level, notes = _current_level_indicator(exams, ordered, band_config, teaching, person_xueji)
    trend = _trend_indicator(
        exams, ordered, trend_thresholds, teaching, person_xueji, axis=axis
    )
    stability = _stability_indicator(exams, ordered, teaching)
    imbalance = _imbalance_indicator(exams, ordered, teaching)
    homework = _homework_from(scope.mode, events, line_axis_map, as_of)
    attention = _attention_from(note_rows, as_of, scope=scope)
    notes.extend(_data_quality_notes(exams, ordered, teaching, person_xueji))

    # 12.1：只计有有效成绩证据的考试（全缺考/仅登记行不算，绝不充当
    # 「有效考试 ≥2 场」的分类证据）。
    valid_exam_count = sum(1 for name in ordered if _exam_has_valid_score(exams[name]))
    if valid_exam_count < len(ordered):
        notes.append(
            f"{len(ordered) - valid_exam_count} 场考试只有缺考登记（score 为空），"
            "未计入有效考试数（缺考不转 0）"
        )
    return {
        "person_id": person_id,
        "academic_year_id": scope.academic_year_id,
        "calc_version": th.CALC_VERSION,
        "indicators": {
            "current_level": current_level,
            "trend": trend,
            "stability": stability,
            "imbalance": imbalance,
            "homework_behavior": homework,
            "teacher_attention": attention,
        },
        "data_quality": {"valid_exam_count": valid_exam_count, "notes": notes},
    }


def _group_exams(entries, db=None) -> Dict[str, dict]:
    """可读事实行 → {exam_key: {"exam_name", "display_date", "subjects", "totals"}}。

    分组 key 即对外 exam_key（修复 3 的键空间）：事件事实 ``event:<root_id>``；
    无事件事实 key=考试名本身。``exam_name`` 恒为人类可读考试名
    （``exam_label``），展示一律用它、定位/比较一律用 key。
    每生每场每口径至多一行（readable_facts 已按本域优先消解冲突）。"""
    exams: Dict[str, dict] = {}
    for entry in entries:
        fact = entry.fact
        bucket = exams.setdefault(
            q.fact_key(db, fact) if db is not None and fact.exam_event_id else fact.exam_name,
            {"exam_name": q.exam_label(db, q.fact_key(db, fact)) if db is not None and fact.exam_event_id else fact.exam_name, "display_date": None, "subjects": {}, "totals": {}},
        )
        shown = q.display_exam_date(fact)
        if shown is not None and (
            bucket["display_date"] is None or shown > bucket["display_date"]
        ):
            bucket["display_date"] = shown
        if fact.total_type is None:
            bucket["subjects"].setdefault(fact.subject, fact)
        else:
            bucket["totals"].setdefault(fact.total_type, fact)
    return exams


def _ordered_exam_names(exams: Dict[str, dict]) -> List[str]:
    """学年内考试时间线：有日期在前按日期升序，无确切日期视为更早
    （与共享 latest_fact 的「无日期不冒充最新」语义一致），同名兜底按名称。"""
    return sorted(
        exams,
        key=lambda name: (
            exams[name]["display_date"] is not None,
            exams[name]["display_date"] or "",
            name,
        ),
    )


def _not_computable(reason: str) -> Tuple[str, str]:
    return "not_computable", reason


# ── 指标 1：当前水平 ──


def _current_level_indicator(
    exams: Dict[str, dict], ordered: List[str], band_config: dict, teaching: bool = False,
    xueji: Optional[int] = None,
):
    notes: List[str] = []
    # 段位阈值随指标输出（A5 / #7）：事实引擎据此解释位置事实，三处消费端同源
    band_thresholds = {
        key: band_config.get(key)
        for key in ("high_score_max", "critical_min", "critical_max", "weak_min")
    }
    if not ordered:
        return (
            {
                "status": "not_computable",
                "missing_reason": NO_EXAM_DATA,
                "exam_name": None,
                "exam_key": None,
                "as_of": None,
                "main3": {
                    "rank": None,
                    "percentile": None,
                    "basis": None,
                    "missing_reason": NO_EXAM_DATA,
                    "rank_column": None,
                    "rank_column_label": None,
                },
                "subjects": [],
                "bands": defs.band_flags(None, band_config),
                "band_thresholds": band_thresholds,
            },
            notes,
        )
    latest = ordered[-1]
    bucket = exams[latest]
    main3_row = bucket["totals"].get(DEFAULT_TOTAL_TYPE)
    main3_fv = (
        val.evaluate_fact_validity(main3_row, xueji=xueji, total_type=DEFAULT_TOTAL_TYPE)
        if main3_row is not None
        else None
    )
    absent = main3_fv is not None and not main3_fv.is_valid
    # A1 缺考与非法原始分纪律：非实考行残留名次/百分位绝不取用
    rank = main3_fv.year_rank if main3_fv is not None and main3_fv.is_valid else None
    percentile = main3_fv.grade_percentile if main3_fv is not None and main3_fv.is_valid else None
    if main3_row is None:
        # 教学域（12.2）：无总分不是「数据没导」而是口径不适用——用专属
        # missing_reason 区分，绝不暗示老师去补总分（教学域只存任教学科）。
        missing_reason = th.TEACHING_NO_TOTAL if teaching else NO_MAIN3_ROW
    elif absent:
        missing_reason = (
            val.STATUS_INVALID_SCORE
            if main3_fv.status == val.STATUS_INVALID_SCORE
            else MAIN3_ABSENT
        )
        notes.append("最近一场主三门缺考或原始分无效，名次/百分位不取残留值")
    elif rank is None:
        missing_reason = RANK_MISSING
        notes.append("最近一场主三门名次不可得（缺考或未导入），未落段")
    elif percentile is None:
        missing_reason = PERCENTILE_MISSING
    else:
        missing_reason = None
    # 实际取值列（A5 / #7 审核修复）：学籍=1 或未采集时学籍排名优先、缺则
    # 年级排名——位置是单场事实不涉及相减，但取自哪一列须如实标明
    rank_column = (
        defs.year_rank_column(main3_fv.xueji_rank, main3_fv.grade_rank, xueji)
        if main3_fv is not None and main3_fv.is_valid
        else None
    )
    subjects = []
    for subject, fact in sorted(bucket["subjects"].items()):
        if not subject:
            continue
        sfv = val.evaluate_fact_validity(fact, xueji=xueji, subject=subject)
        if not sfv.is_valid:
            # 缺考/非法原始分科目：行保留、值一律 null（残留百分位/等级分绝不取）
            subjects.append(
                {"subject": subject, "percentile": None, "grade_score": None}
            )
            continue
        subjects.append(
            {
                "subject": subject,
                "percentile": round(sfv.grade_percentile, 4) if sfv.grade_percentile is not None else None,
                "grade_score": sfv.grade_score,
            }
        )
    return (
        {
            "status": "ok",
            "missing_reason": None,
            "exam_name": bucket.get("exam_name", latest),
            "exam_key": latest,
            "as_of": bucket["display_date"],
            "main3": {
                "rank": rank,
                "percentile": round(percentile, 4) if percentile is not None else None,
                "basis": "school" if (rank is not None or percentile is not None) else None,
                "missing_reason": missing_reason,
                "rank_column": rank_column,
                "rank_column_label": defs.RANK_COLUMN_LABELS.get(rank_column),
            },
            "subjects": subjects,
            "bands": defs.band_flags(rank, band_config),
            "band_thresholds": band_thresholds,
        },
        notes,
    )


# ── 指标 2：趋势（学年内，主三门名次序列） ──


def _rank_history(
    exams: Dict[str, dict], ordered: List[str], xueji: Optional[int] = None
) -> List[Tuple[str, Optional[int], Optional[int]]]:
    """逐场有效成绩的两列名次 ``(考试键, 学籍排名, 年级排名)``：缺考/非法
    原始分（残留名次不取）/无总分行的场次不进序列（不转 0、不残留）。
    某列缺失记 None——一场取学籍排名、另一场取年级排名时参照群体不同，
    是否可比交由共享口径 ``defs.lock_rank_column`` 裁决，这里不相减。"""
    history = []
    for name in ordered:
        row = exams[name]["totals"].get(DEFAULT_TOTAL_TYPE)
        if row is None:
            continue
        fv = val.evaluate_fact_validity(row, xueji=xueji, total_type=DEFAULT_TOTAL_TYPE)
        if not fv.is_valid:
            continue
        history.append((name, fv.xueji_rank, fv.grade_rank))
    return history


def _locked_rank_points(
    exams: Dict[str, dict],
    ordered: List[str],
    xueji: Optional[int] = None,
    window_n: Optional[int] = th.EVIDENCE_WINDOW_N,
) -> dict:
    """名次比较序列（A5 / #7 审核修复）：进比较窗口**之前**先锁定同一排名列
    （``defs.lock_rank_column``），窗口内所有点只取这一列。返回
    ``{column, label, points, excluded, total_points, usable_points, switched}``：
    ``points`` 是锁定列的 ``(考试键, 名次)``；``excluded`` 是只有另一列名次、
    未进序列的考试；``switched`` 表示锁定的不是该生默认优先列。"""
    locked = defs.lock_rank_column(
        _rank_history(exams, ordered, xueji), xueji, window_n=window_n
    )
    column = locked["column"]
    return {
        **locked,
        "switched": column is not None and column != defs.year_rank_columns(xueji)[0],
    }


def _comparison_evidence(
    exams: Dict[str, dict],
    points: List[Tuple[str, int]],
    axis: List[str],
    streak_min: int,
    column: Optional[str] = None,
) -> List[dict]:
    """统一比较窗口内逐次「相邻有效比较」的证据（A5 / #7）。

    每次比较记录起止考试（展示名 + 稳定 key）、名次、变化量（导出口径
    本次 − 上次，负 = 名次数值变小 = 进步）、方向，以及是否「连续考试」：
    ``consecutive=False`` 表示两次有效成绩之间，班级考试轴上还考过别的试
    （该生缺考、未导入或名次无效）——它是相邻有效比较，但不是连续考试，
    缺考据此断开连续性。``points`` 已由 ``_locked_rank_points`` 锁定同一
    排名列，``rank_column`` 标明本次比较实际取值的那一列。"""
    evidence = []
    for (from_key, from_rank), (to_key, to_rank) in zip(points, points[1:]):
        gap = _exams_between(axis, from_key, to_key)
        progress = from_rank - to_rank  # 正 = 进步（共享口径）
        evidence.append(
            {
                "from": exams[from_key].get("exam_name", from_key),
                "to": exams[to_key].get("exam_name", to_key),
                "from_exam_key": from_key,
                "to_exam_key": to_key,
                "from_rank": from_rank,
                "to_rank": to_rank,
                "rank_change": -progress,
                "direction": defs.change_direction(progress, streak_min),
                "consecutive": not gap,
                "gap_exams": gap,
                "rank_column": column,
            }
        )
    return evidence


def _run_of(comparisons: List[dict], kind: Optional[str], consecutive_only: bool) -> int:
    """尾部连续同向比较的次数。``consecutive_only`` 时，跨缺考（非连续
    考试）的比较既不计入、也打断连续性：300→缺考→200→140 的相邻有效
    比较连击为 2，连续考试连击只有 1。"""
    if kind is None:
        return 0
    count = 0
    for item in reversed(comparisons):
        if item["direction"] != kind:
            break
        if consecutive_only and not item["consecutive"]:
            break
        count += 1
    return count


def _rank_column_fields(locked: dict, exams: Optional[Dict[str, dict]] = None) -> dict:
    """趋势取值列的说明字段（A5 / #7 审核修复）：锁定列、中文名、被排除的
    场次（只有另一列名次，参照群体不同未参与）、是否偏离默认优先列。"""
    return {
        "rank_column": locked.get("column"),
        "rank_column_label": locked.get("label"),
        "rank_column_switched": bool(locked.get("switched")),
        "rank_column_excluded": [
            {
                "exam_key": key,
                "exam_name": (exams or {}).get(key, {}).get("exam_name", key),
                "rank_column": other,
            }
            for key, other in locked.get("excluded") or []
        ],
    }


def _trend_empty_payload(reason: str, direction_min: int, streak_min: int) -> dict:
    return {
        "status": "not_computable",
        "missing_reason": reason,
        "last_change": None,
        "direction_recent": "数据不足",
        "streak": {"kind": None, "count": 0},
        "consecutive_streak": {"kind": None, "count": 0},
        "adjacent_changes": [],
        "long_term": "数据不足",
        "valid_exam_count": 0,
        "valid_points": 0,
        "comparison_count": 0,
        "gap_comparisons": 0,
        "direction_spans_gap": False,
        "window_n": th.EVIDENCE_WINDOW_N,
        "direction_threshold": direction_min,
        "streak_threshold": streak_min,
        "rank_column": None,
        "rank_column_label": None,
        "rank_column_switched": False,
        "rank_column_excluded": [],
    }


def _trend_indicator(
    exams: Dict[str, dict],
    ordered: List[str],
    thresholds: Optional[dict] = None,
    teaching: bool = False,
    xueji: Optional[int] = None,
    axis: Optional[List[str]] = None,
) -> dict:
    """趋势指标（学年内，主三门名次序列）。

    A5 / #7 统一口径：比较窗口 = 最近 ``EVIDENCE_WINDOW_N`` 个有效名次点
    （至多 4 次相邻有效比较）；方向统一为「名次数值变小 = 进步」。

    - **先锁列再比较**（审核修复）：进窗口之前锁定同一排名列
      （``_locked_rank_points``），学籍排名与年级排名参照群体不同，绝不
      跨列相减；方向、连续性、首末差与证据都用这一份序列，``rank_column``
      标明实际取值列，``rank_column_excluded`` 列出因只有另一列名次而未
      进序列的考试；
    - ``streak``：相邻有效比较的尾部连击（兼容字段，语义不变——缺考场不进
      名次序列，跨缺考的两次进步仍计 2 次）；
    - ``consecutive_streak``：连续考试的尾部连击——只数班级考试轴上相邻、
      中间没有缺考/未导入/名次无效的比较。300→缺考→200→140 的相邻有效
      比较连击是 2，连续考试连击只有 1，不构成「连续场次进步」；
    - ``adjacent_changes``：窗口内逐次比较的证据（含是否连续考试）。
    ``axis`` 缺省时以该生自身考试时间线为轴（只识别有缺考登记行的断点）。"""
    thresholds = thresholds or {
        "direction_rank_change": th.TREND_DIRECTION_MIN_CHANGE,
        "streak_rank_change": th.TREND_STREAK_MIN_CHANGE,
    }
    direction_min = thresholds["direction_rank_change"]
    streak_min = thresholds["streak_rank_change"]
    has_main3_rows = any(
        exams[name]["totals"].get(DEFAULT_TOTAL_TYPE) is not None for name in ordered
    )
    if not has_main3_rows:
        # 教学域（12.2）：无总分行是口径不适用，不是数据缺失
        return _trend_empty_payload(
            th.TEACHING_NO_TOTAL if teaching else NO_MAIN3_ROW, direction_min, streak_min
        )
    if axis is None:
        axis = list(ordered)
    locked = _locked_rank_points(exams, ordered, xueji)
    points = locked["points"]
    column = locked["column"]
    comparisons = _comparison_evidence(exams, points, axis, streak_min, column=column)
    # 名次差 = 上一次名次 − 本次名次（共享口径：正数 = 进步）——仅供方向/
    # 连击/长期计算；导出字段 rank_change 按路线图全局规则取反（本次−上次，
    # 负值 = 名次数值变小 = 相对位置上升）。
    # 方向与连击历来按「相邻有效比较」计算（缺考场不进名次序列，不残留）
    window_changes = [
        item["from_rank"] - item["to_rank"] for item in comparisons
    ]
    streak_kind, streak_count = _streak_of(window_changes, streak_min)
    consecutive_count = _run_of(comparisons, streak_kind, consecutive_only=True)
    last_change = None
    if comparisons:
        # 展示字段一律人类可读考试名（2026-10-18 审查修复 3：ordered 的
        # 元素是分组 key（如 event:123），绝不外泄）；稳定 key 另附字段。
        # 形状保持不变（是否连续考试、隔着哪些考试见 adjacent_changes 末项）。
        latest = comparisons[-1]
        last_change = {
            "from": latest["from"],
            "to": latest["to"],
            "from_exam_key": latest["from_exam_key"],
            "to_exam_key": latest["to_exam_key"],
            "rank_change": latest["rank_change"],
            "rank_column": column,
        }
    direction_changes = window_changes[-th.TREND_DIRECTION_RECENT_N :]
    direction_used = comparisons[-th.TREND_DIRECTION_RECENT_N :]
    if direction_changes:
        net = sum(direction_changes)
        if net >= direction_min:
            direction = "进步"
        elif net <= -direction_min:
            direction = "退步"
        else:
            direction = "持平"
    else:
        direction = "数据不足"
    if len(points) >= 2:
        span = points[-1][1] - points[0][1]  # 末 − 首；负 = 名次变小 = 上升
        if span <= -direction_min:
            long_term = "上升"
        elif span >= direction_min:
            long_term = "下降"
        else:
            long_term = "平稳"
    else:
        long_term = "数据不足"
    return {
        "status": "ok",
        "missing_reason": None,
        "last_change": last_change,
        "direction_recent": direction,
        "streak": {"kind": streak_kind, "count": streak_count},
        "consecutive_streak": {
            "kind": streak_kind if consecutive_count else None,
            "count": consecutive_count,
        },
        "adjacent_changes": comparisons,
        "long_term": long_term,
        # 有效考试数 = 锁定列全年有效点数（被排除在序列外的场次不计）
        "valid_exam_count": locked["total_points"],
        "valid_points": len(points),
        "comparison_count": len(comparisons),
        "gap_comparisons": sum(1 for item in comparisons if not item["consecutive"]),
        "direction_spans_gap": any(not item["consecutive"] for item in direction_used),
        "window_n": th.EVIDENCE_WINDOW_N,
        "direction_threshold": direction_min,
        "streak_threshold": streak_min,
        **_rank_column_fields(locked, exams),
    }


def _streak_of(changes: List[int], min_change: Optional[int] = None) -> Tuple[Optional[str], int]:
    """尾部连续同向变化的（kind, count）；单次变化 < streak threshold
    不构成方向、中断连续。"""
    if min_change is None:
        min_change = th.TREND_STREAK_MIN_CHANGE
    if not changes:
        return None, 0

    def _direction(change: int) -> Optional[str]:
        if change >= min_change:
            return "进步"
        if change <= -min_change:
            return "退步"
        return None

    kind = _direction(changes[-1])
    if kind is None:
        return None, 0
    count = 1
    for change in reversed(changes[:-1]):
        if _direction(change) != kind:
            break
        count += 1
    return kind, count


# ── 指标 3：稳定性（主三门百分位极差 = 跨度；波动须有方向反转证据） ──


def _main3_percentile_points(exams: Dict[str, dict], ordered: List[str]) -> List[Tuple[str, int]]:
    """有效主三门百分位点（定点整数，单位 0.01 个百分点）；缺考/非法原始分
    （残留百分位不取）/无百分位的那一场不进序列。"""
    points = []
    for name in ordered:
        row = exams[name]["totals"].get(DEFAULT_TOTAL_TYPE)
        if row is None:
            continue
        fv = val.evaluate_fact_validity(row, total_type=DEFAULT_TOTAL_TYPE)
        if fv.is_valid and fv.grade_percentile is not None:
            points.append((name, defs.percentile_fixed(fv.grade_percentile)))
    return points


def _stability_indicator(
    exams: Dict[str, dict], ordered: List[str], teaching: bool = False
) -> dict:
    """稳定性（A5 / #7）：极差只描述跨度，不再单凭极差判「波动」。

    窗口 = 最近 ``STABILITY_WINDOW_N`` 个有效百分位点；有效点不足
    ``STABILITY_MIN_POINTS`` → 数据不足。跨度 >0.10 时只有出现方向反转
    （相邻两段各 ≥ ``VOLATILITY_MIN_SWING_PCT``）才判「中等波动/高波动」，
    否则是「单向变化」——340→260→180 这类单调改善只判改善，不判波动。"""
    has_main3_rows = any(
        exams[name]["totals"].get(DEFAULT_TOTAL_TYPE) is not None for name in ordered
    )
    if not has_main3_rows:
        status, reason = _not_computable(
            th.TEACHING_NO_TOTAL if teaching else NO_MAIN3_ROW
        )
        return _stability_payload(status, reason, None, "数据不足", exams)
    points = _main3_percentile_points(exams, ordered)
    if not points:
        status, reason = _not_computable(PERCENTILE_MISSING)
        return _stability_payload(status, reason, None, "数据不足", exams)
    window = points[-th.STABILITY_WINDOW_N :]
    if len(window) < th.STABILITY_MIN_POINTS:
        # 有效样本 < min_points：波动结论不稳定，如实输出「数据不足」
        return _stability_payload("ok", None, None, "数据不足", exams, window)
    values = [value for _key, value in window]
    unit = 10 ** defs.PERCENTILE_FIXED_DECIMALS
    value = (max(values) - min(values)) / unit
    reversals = th.percentile_reversals(values)
    return _stability_payload(
        "ok", None, value, th.stability_label(value, reversals), exams, window, reversals
    )


def _stability_payload(
    status: str,
    reason: Optional[str],
    value: Optional[float],
    label: str,
    exams: Optional[Dict[str, dict]] = None,
    points: Sequence[Tuple[str, int]] = (),
    reversal_count: int = 0,
) -> dict:
    unit = 10 ** defs.PERCENTILE_FIXED_DECIMALS
    return {
        "status": status,
        "missing_reason": reason,
        "window_n": th.STABILITY_WINDOW_N,
        "statistic": th.STABILITY_STATISTIC,
        "value": value,
        "label": label,
        "min_points": th.STABILITY_MIN_POINTS,
        # A5 / #7：跨度（百分点）与方向反转证据随输出，供回看与反馈
        "span_pct_point": (round(value * unit) / (unit // 100)) if value is not None else None,
        "reversal_count": reversal_count,
        "valid_points": len(points),
        "min_swing_pct": th.VOLATILITY_MIN_SWING_PCT,
        "points": [
            {
                "exam_key": key,
                "exam_name": (exams or {}).get(key, {}).get("exam_name", key),
                "percentile": fixed / unit,
            }
            for key, fixed in points
        ],
    }


# ── 指标 4：偏科（同场可比，复用 subject_weakness_subjects 口径） ──


def _imbalance_indicator(
    exams: Dict[str, dict], ordered: List[str], teaching: bool = False
) -> dict:
    if not ordered:
        return _imbalance_payload(
            "not_computable", th.TEACHING_NO_TOTAL if teaching else NO_MAIN3_ROW, [], []
        )
    latest = ordered[-1]
    bucket = exams[latest]
    main3_row = bucket["totals"].get(DEFAULT_TOTAL_TYPE)
    if main3_row is None:
        # 教学域（12.2）：偏科基准依赖主三门百分位，口径不适用
        return _imbalance_payload(
            "not_computable", th.TEACHING_NO_TOTAL if teaching else NO_MAIN3_ROW, [], []
        )
    main3_fv = val.evaluate_fact_validity(main3_row, total_type=DEFAULT_TOTAL_TYPE)
    if not main3_fv.is_valid:
        reason = val.STATUS_INVALID_SCORE if main3_fv.status == val.STATUS_INVALID_SCORE else MAIN3_ABSENT
        return _imbalance_payload("not_computable", reason, [], [])
    base = main3_fv.grade_percentile
    if base is None:
        return _imbalance_payload("not_computable", NO_MAIN3_PERCENTILE, [], [])
    subjects = []
    for subject, fact in sorted(bucket["subjects"].items()):
        if not subject:
            continue
        sfv = val.evaluate_fact_validity(fact, subject=subject)
        if not sfv.is_valid or sfv.grade_percentile is None:
            continue  # 缺考/非法原始分/无有效百分位：该科本场不可比，不判不残留
        # 相对弱科只在「年级百分位 − 年级百分位」之间计算：选考等级分
        # （grade_score）绝不与百分位相减——只有等级分的科目本场不可比。
        diff_pct_point = defs.pct_point_diff(sfv.grade_percentile, base)
        consecutive = _consecutive_weak_exams(
            exams, ordered, subject, sfv.grade_percentile, base
        )
        subjects.append(
            {
                "subject": subject,
                "diff_pct_point": diff_pct_point,
                "consecutive_exams": consecutive,
            }
        )
    severe = sorted(
        entry["subject"]
        for entry in subjects
        if entry["consecutive_exams"] >= th.IMBALANCE_MIN_CONSECUTIVE
    )
    return _imbalance_payload("ok", None, subjects, severe)


def _weak_pairs(
    exams: Dict[str, dict], ordered: List[str], subject: str
) -> List[Tuple[Optional[float], Optional[float]]]:
    """该科逐场的 (单科年级百分位, 主三门年级百分位)，时间升序；任一侧
    缺失（缺考/非法原始分/未导入）该场记 (None, None)。两侧只取年级百分位。"""
    pairs: List[Tuple[Optional[float], Optional[float]]] = []
    for name in ordered:
        main_row = exams[name]["totals"].get(DEFAULT_TOTAL_TYPE)
        subject_row = exams[name]["subjects"].get(subject)
        main_fv = (
            val.evaluate_fact_validity(main_row, total_type=DEFAULT_TOTAL_TYPE)
            if main_row is not None
            else None
        )
        subj_fv = (
            val.evaluate_fact_validity(subject_row, subject=subject)
            if subject_row is not None
            else None
        )
        pairs.append(
            (
                subj_fv.grade_percentile if subj_fv is not None and subj_fv.is_valid else None,
                main_fv.grade_percentile if main_fv is not None and main_fv.is_valid else None,
            )
        )
    return pairs


def _consecutive_weak_exams(
    exams: Dict[str, dict],
    ordered: List[str],
    subject: str,
    latest_subject_pct: float,
    latest_main_pct: float,
) -> int:
    """从最近一场向前数的连续偏科场数——相对弱科的多场可比证据（A5 / #7）。

    判定复用共享定义 ``trailing_weak_count``（定点比较，≥ SUBJECT_WEAKNESS_PCT_DIFF）；
    任一侧百分位缺失（缺考/未导入/非法原始分）即断——绝不伪造连续。单场
    恒为 1，不足 IMBALANCE_MIN_CONSECUTIVE 场不构成明显偏科。"""
    pairs = _weak_pairs(exams, ordered, subject)
    if not pairs:
        return 0
    pairs[-1] = (latest_subject_pct, latest_main_pct)  # 锚定场以入参为准
    return defs.trailing_weak_count(pairs)


def _imbalance_payload(status: str, reason: Optional[str], subjects: list, severe: list) -> dict:
    return {
        "status": status,
        "missing_reason": reason,
        "subjects": subjects,
        "severe": severe,
        # A5 / #7：口径与阈值随输出——两侧同为年级百分位，多场可比才判
        "basis": "grade_percentile",
        "diff_threshold_pct": round(defs.SUBJECT_WEAKNESS_PCT_DIFF * 100, 2),
        "min_consecutive": th.IMBALANCE_MIN_CONSECUTIVE,
    }


# ── 指标 5：作业行为（复用既有作业查询与按天连缺算法） ──


def _window_start(as_of: date, days: int) -> date:
    """自然日回溯 days 天、边界含当日 → 窗口起点。"""
    return as_of - timedelta(days=days - 1)


def _homework_from(mode: str, events, line_axis_map, as_of: date) -> dict:
    """作业行为指标（纯装配：吃 _fetch_student_base 的共用事件轴）。"""
    # as_of 时点纪律：晚于 as_of 的批次（预录的未来作业）不参与任何统计，
    # 考试锚点重算（P3）据此回看历史时点；考勤批次不参与缺交统计
    # （与 homework_student / homework_warnings 同口径）。
    events = [(a, s) for a, s in events if a.assigned_date <= as_of]
    line_axis_map = {
        key: [a for a in axis if a.assigned_date <= as_of]
        for key, axis in line_axis_map.items()
    }
    streak_events = [(a, s) for a, s in events if a.subject != "考勤"]
    legacy_ids = {
        a.id
        for axis in line_axis_map.values()
        for a in axis
        if not _parse_expected_ids(a.expected_members_json)
    }
    # 2026-10-24 起 _streak_lines_of 跨域合并线并返回 (lines, conflicts)；
    # 特征指标只吃连缺天数，冲突日已在天级判定中按已交处理
    lines, _conflicts = _streak_lines_of(mode, streak_events, line_axis_map, legacy_ids)
    current_streak_days = max((line[0] or 0) for line in lines) if lines else 0

    start7 = _window_start(as_of, th.HOMEWORK_WINDOW_7D)
    start30 = _window_start(as_of, th.HOMEWORK_WINDOW_30D)
    prev7_start, prev7_end = _window_start(as_of, 14), as_of - timedelta(days=th.HOMEWORK_WINDOW_7D)

    win30 = [(a, s) for a, s in streak_events if start30 <= a.assigned_date <= as_of]
    win7 = [(a, s) for a, s in win30 if a.assigned_date >= start7]
    prev7 = [
        (a, s)
        for a, s in streak_events
        if prev7_start <= a.assigned_date <= prev7_end
    ]
    missing_7d = sum(1 for _a, s in win7 if _is_pure_missing(s))
    missing_30d = sum(1 for _a, s in win30 if _is_pure_missing(s))
    missing_by_subject: Dict[str, int] = defaultdict(int)
    for a, s in win30:
        if _is_pure_missing(s):
            missing_by_subject[a.subject] += 1
    forgot_30d = sum(1 for _a, s in win30 if _forgot_of(s.evaluation))
    negative_notes_30d = sum(
        1
        for _a, s in win30
        if _effective_status(s) == "submitted" and _evaluation_tone(s.evaluation) == "negative"
    )

    # trend：近 7 天 vs 前 7 天（天 8–14）纯缺交次数；本生连缺线范围内
    # 近 14 天无任何收交批次 → 无数据（不拿 0 冒充持平）。
    own_line_keys = {_line_key_of(mode, a) for a, _s in streak_events}
    batch_dates = {a.assigned_date for a, _s in streak_events}
    batch_dates |= {
        a.assigned_date
        for key, axis in line_axis_map.items()
        if key in own_line_keys
        for a in axis
    }
    if not any(prev7_start <= d <= as_of for d in batch_dates):
        trend = "无数据"
    else:
        prev_missing = sum(1 for _a, s in prev7 if _is_pure_missing(s))
        if missing_7d > prev_missing:
            trend = "恶化"
        elif missing_7d < prev_missing:
            trend = "改善"
        else:
            trend = "持平"
    return {
        "status": "ok",
        "missing_reason": None,
        "missing_7d": missing_7d,
        "missing_30d": missing_30d,
        "current_streak_days": current_streak_days,
        "trend": trend,
        "forgot_30d": forgot_30d,
        "negative_notes_30d": negative_notes_30d,
        "missing_by_subject": dict(sorted(missing_by_subject.items())),
    }


# ── 指标 6：教师关注（follow_up / note，域内） ──


def _attention_from(
    note_rows,
    as_of: date,
    *,
    scope: Optional[WorkspaceContext] = None,
    subject: Optional[str] = None,
) -> dict:
    """教师关注指标（纯装配：吃 _fetch_student_base / _fetch_class_bases 的共用档案行）。
    as_of 时点纪律：晚于 as_of 的档案不参与（P3 锚点回看）。
    跟进作用域与口径复用 interventions.follow_up_note_in_scope（覆盖仅旧文本、
    仅结构化、两者并存、attention-v1 快照学年/班级交集与教学域学科隔离，
    单人与整班批量路径零额外查库）。"""
    from types import SimpleNamespace

    from app.diagnosis.interventions import (
        follow_up_note_in_scope,
        follow_up_record_status,
        is_follow_up_open,
    )

    rows = [note for note in note_rows if note.date <= as_of]
    contacts = [note for note in rows if note.category in CONTACT_CATEGORIES]
    if contacts:
        last = max(contacts, key=lambda note: (note.date, note.id))
        last_contact = {"kind": last.category, "days_ago": (as_of - last.date).days}
    else:
        last_contact = {"kind": None, "days_ago": None}
    start30 = _window_start(as_of, th.HOMEWORK_WINDOW_30D)

    effective_scope = scope or SimpleNamespace(
        mode="teaching" if subject else "homeroom",
        data_domain="teaching" if subject else "homeroom",
        subject=subject,
        academic_year_id=None,
        class_ids=(),
        as_of=as_of,
    )

    seen_ids = set()
    open_follow_ups = 0
    done_follow_ups_30d = 0
    for note in rows:
        if note.id is not None and note.id in seen_ids:
            continue
        if not follow_up_note_in_scope(note, effective_scope, as_of=as_of):
            continue
        if note.id is not None:
            seen_ids.add(note.id)
        if is_follow_up_open(note):
            open_follow_ups += 1
        elif follow_up_record_status(note) == "done" and start30 <= note.date <= as_of:
            done_follow_ups_30d += 1
    return {
        "status": "ok",
        "missing_reason": None,
        "last_contact": last_contact,
        "open_follow_ups": open_follow_ups,
        "done_follow_ups_30d": done_follow_ups_30d,
    }


# ── data_quality 备注 ──


def _data_quality_notes(
    exams: Dict[str, dict], ordered: List[str], teaching: bool = False,
    xueji: Optional[int] = None,
) -> List[str]:
    notes: List[str] = []
    if ordered and exams[ordered[-1]]["display_date"] is None:
        notes.append("最近一场有数据考试缺少确切日期，时间线按考试名兜底排序")
    main3_row_exams = sum(
        1 for name in ordered if exams[name]["totals"].get(DEFAULT_TOTAL_TYPE) is not None
    )
    # A5 / #7 审核修复：趋势先锁定同一排名列再比较；只有另一列名次的场次
    # 不进序列，原因如实写进备注。锁列窗口与趋势同一（最近 5 个有效点）——
    # 备注与趋势同源，不得各选各的列（第三轮审核 P1）
    locked = defs.lock_rank_column(
        _rank_history(exams, ordered, xueji), xueji, window_n=th.EVIDENCE_WINDOW_N
    )
    if main3_row_exams > locked["usable_points"]:
        notes.append("部分考试主三门名次缺失（缺考或未导入），未计入趋势名次序列")
    if locked["excluded"]:
        names = "、".join(exams[key].get("exam_name", key) for key, _other in locked["excluded"])
        others = "、".join(sorted({defs.RANK_COLUMN_LABELS[other] for _key, other in locked["excluded"]}))
        notes.append(
            f"趋势按{locked['label']}列比较：{names} 只有{others}，参照群体不同，未参与名次比较"
        )
    elif locked["column"] is not None and locked["column"] != defs.year_rank_columns(xueji)[0]:
        notes.append(
            f"趋势按{locked['label']}列比较（学籍排名列不全；学籍排名与年级排名参照群体不同，不混比）"
        )
    if teaching:
        # 12.2：教学域只存任教学科，无总分口径——总体类指标结构性不可算，
        # 明确标注而非笼统的「无总分行」（绝不跨域借读总分）。
        notes.append("教学域只存任教学科，无总分口径，段位/趋势/稳定性/偏科类指标不可计算（不跨域取数）")
    elif main3_row_exams == 0:
        notes.append("范围内无主三门总分行，总体类指标按缺失输出（不跨域取数）")
    return notes


# ────────────────────────────── 班级级汇总 ──────────────────────────────


def _class_missing_stats(db: Session, scope: WorkspaceContext) -> dict:
    """缺失统计（F08 考试维度成员口径）：
    - missing_by_subject：考试时点成员中该科无任何行的人数（未导入/未参考）；
    - absent_by_subject：该科 score 为 NULL 的登记缺考行数（缺考不转 0）；
    - missing_main3（仅班主任域）：无主三门总分行的人数。
    考试名发现 = 本域本班事实的去重考试 ∪ 成员可读事实中的考试（含投影行）。"""
    roots = q.canonical_map(db, scope.academic_year_id)
    own = db.query(ScoreFact).filter(ScoreFact.data_domain == scope.data_domain,
        ScoreFact.academic_year_id == scope.academic_year_id, ScoreFact.class_ref_id.in_(list(scope.class_ids))).all()
    entries_all = q.readable_facts(db, scope)
    facts = [*own, *[e.fact for e in entries_all]]
    labels = {
        (q.fact_key(db, f, roots) if f.exam_event_id else f.exam_name): (
            q.exam_label(db, q.fact_key(db, f, roots)) if f.exam_event_id else f.exam_name
        )
        for f in facts
    }
    exam_names = set(labels)

    exams = []
    for name in sorted(exam_names):
        applicable = val.resolve_exam_applicable_scope(db, scope, name)
        members = list(applicable.applicable_member_ids)
        exam_date = max(applicable.exam_dates) if applicable.exam_dates else None
        entries = list(applicable.entries)
        subject_have: Dict[str, set] = defaultdict(set)
        subject_absent: Dict[str, int] = defaultdict(int)
        main3_have: set = set()
        for entry in entries:
            fact = entry.fact
            if fact.total_type is None:
                if fact.subject:
                    subject_have[fact.subject].add(entry.person_id)
                    fv = val.evaluate_fact_validity(fact, grade=applicable.exam_grade, subject=fact.subject)
                    if fv.is_absent:
                        subject_absent[fact.subject] += 1
            elif fact.total_type == DEFAULT_TOTAL_TYPE:
                main3_have.add(entry.person_id)
        exam_stat = {
            "exam_name": labels.get(name, name),
            "exam_date": exam_date.isoformat() if exam_date is not None else None,
            "members_at": len(members),
            "expected_status": applicable.expected_status,
            "other_grade_excluded_count": applicable.other_grade_excluded_count,
            "missing_by_subject": {
                subject: sum(1 for pid in members if pid not in subject_have.get(subject, ()))
                for subject in sorted(subject_have)
            },
            "absent_by_subject": dict(sorted(subject_absent.items())),
        }
        if scope.mode == "homeroom":
            exam_stat["missing_main3"] = sum(1 for pid in members if pid not in main3_have)
        exams.append(exam_stat)

    touched = {e.person_id for e in entries_all}
    return {
        "exams": exams,
        "students_without_exam_data": [pid for pid in sorted(scope.member_person_ids) if pid not in touched],
    }
