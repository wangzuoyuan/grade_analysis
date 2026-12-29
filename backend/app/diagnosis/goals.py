"""B4（#11）可选目标线：保存、版本化与跨线迁移判定。

范围（Issue #11）：
- 未设目标时不产生任何达标/临界名单，成绩导入、趋势与跟进完全不受影响；
- 目标线按需启用：来源（学校公布/教师自定）、指标、好坏方向、适用科目与
  人群、学年、有效期、版本、临界带全部随版本保存；
- 按同一条有效线输出新进入、持续达到、恢复达标、刚跌出、持续未达与
  不可比，附历次离线距离与名单，可转跟进；
- 目标变化保留历史（追加式版本行，旧行一律不改写），停用后不再产生
  临界标签；历史复查可追溯原版本（转跟进快照记录 lineage_key+version_no）。

口径纪律（与 A1/A2/A5 同源，绝不另建第二套）：
- 取数只走 ``app.api._queries.readable_facts``（F09 统一可读事实），绝不
  自建投影/过滤；跨线比较只复用 ``app.analysis.comparable`` 的单位元数据
  （UNIT_META.smaller_is_better）与定点纪律（0.01 定点整数，同
  ``attention._fixed``——达标边界不受浮点误差影响）。
- 缺失纪律：缺考不转 0、不残留上次值；每场考试的指标只从该场自身事实行
  读取；行缺失/缺考/指标缺失/日期未知/人群不符/线停用或过期 → 该场
  not_comparable + 原因，绝不编造。
- 连续性纪律：迁移标签只沿「可评估场次」计算；缺考/不可比场次打断连续
  （与 A5「缺考不补连」同一纪律）。
- 业务分段（长期名次分段 AnalysisConfig、进退步阈值）与本模块完全独立，
  不自动升级成个人目标（#11「不建立第二套通用阈值存储」）。

版本模型（ws_goal_line 追加式版本行）：
- 每次创建/修改/停用追加一行（lineage_key 同、version_no 递增），「当前」
  = 同 lineage 的最大 version_no 行；enabled=0 表示已停用（仍有历史行）。
- 每场考试按考试日期取「该日期在有效期内、enabled=1、version_no 最大」
  的版本判定——换线前后各按当时有效的线取值，历史可追溯。
"""

import hashlib
import json
import uuid
from datetime import date
from typing import Dict, List, Optional, Sequence, Tuple

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.api import _queries as q
from app.analysis import comparable as cmp
from app.analysis import validity as val
from app.core.context import WorkspaceContext
from app.core.errors import InvalidScopeParam, LinkVersionConflict, ResourceOutOfScope
from app.db.workspace_models import WsGoalLine, WsStudentNote
from app.diagnosis import thresholds as th
from app.diagnosis.attention import FIXED_SCALE, _fixed

CALC_VERSION = "goal-line-v1"

# 名单分组（输出顺序固定；每组人数之和 == applicable_n，可对账）
GROUP_ORDER = (
    "newly_met",
    "sustained_met",
    "recovered",
    "just_fell_out",
    "sustained_below",
    "below_baseline",
    "not_comparable",
)
GROUP_LABELS = {
    "newly_met": th.GOAL_LABEL_NEWLY_MET,
    "sustained_met": th.GOAL_LABEL_SUSTAINED_MET,
    "recovered": th.GOAL_LABEL_RECOVERED,
    "just_fell_out": th.GOAL_LABEL_JUST_FELL_OUT,
    "sustained_below": th.GOAL_LABEL_SUSTAINED_BELOW,
    "below_baseline": "基线未达",
    "not_comparable": "不可比",
}
EVALUABLE_STATES = (th.GOAL_STATE_MET, th.GOAL_STATE_CRITICAL, th.GOAL_STATE_BELOW)
MAIN3_TOTAL_TYPE = "主三门"

# ── 不可比原因码（稳定标识，输出仍附人类可读 reason 文本） ─────────────
# 分组/统计一律按 code 匹配（人群不符的展示文本带括注，靠文本相等匹配会漏）。
GOAL_REASON_POPULATION = "population_mismatch"
GOAL_REASON_VALIDITY = "out_of_validity"
GOAL_REASON_DISABLED = "line_disabled"
GOAL_REASON_UNKNOWN_DATE = "unknown_exam_date"
GOAL_REASON_NO_ROW = "no_score_row"
GOAL_REASON_ABSENT = "absent"
GOAL_REASON_INVALID_SCORE = "invalid_score"
GOAL_REASON_METRIC_MISSING = "metric_missing"

GOAL_REASON_TEXT = {
    GOAL_REASON_POPULATION: "参照人群不符（考试时班级不在适用人群）",
    GOAL_REASON_VALIDITY: "不在目标线有效期内",
    GOAL_REASON_DISABLED: "目标线已停用",
    GOAL_REASON_UNKNOWN_DATE: "考试日期未知，无法核对目标线有效期",
    GOAL_REASON_NO_ROW: "无此成绩行",
    GOAL_REASON_ABSENT: "缺考",
    GOAL_REASON_INVALID_SCORE: "原始分无效",
    GOAL_REASON_METRIC_MISSING: "指标缺失",
}

# 缺指标文案按线指标区分（reason_code 仍是同一个 metric_missing）
_METRIC_MISSING_TEXT = {
    "grade_score": "等级分未导入",
    "percent_rank": "年级百分位未导入",
    "raw_score": "原始分缺失",
}

# 适用性阻断（按原因码）：最近一场命中这些原因 = 学生当前对这条线整体
# 不可比（人群/有效期变化），进「不可比」名单；其余原因（缺考、缺指标、
# 无行、日期未知）是数据缺口——分组回落到「最近一次可评估场次」的迁移
# 标签，缺口本身仍显示在历次离线距离里。（线停用不进评估，防御性保留。）
_APPLICABILITY_REASON_CODES = frozenset({
    GOAL_REASON_POPULATION,
    GOAL_REASON_VALIDITY,
    GOAL_REASON_DISABLED,
})

BOUNDARY_NOTE = (
    "边界规则：等于线即算达标；临界带=线内侧相邻带宽（等级分/原始分为 "
    "[线-带宽, 线)，前%为 (线, 线+带宽]），恰在带边算临界带内；达标带不含"
    "临界带。迁移标签只沿可评估场次计算，缺考/不可比打断连续。业务分段"
    "（长期名次分段等）不自动升级成个人目标。"
)

def _key(value) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode()
    ).hexdigest()


class GoalLinePayload(BaseModel):
    """创建/修改目标线（修改为全量字段、追加新版本）。方向（好坏方向）
    由指标单位元数据推导并冗余存档，不由客户端指定，避免与单位冲突。"""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    metric: str = Field(pattern="^(grade_score|percent_rank|raw_score)$")
    line_value: float = Field(ge=0, le=10000)
    band_width: float = Field(default=0, ge=0, le=10000)
    source: str = Field(default="teacher", pattern="^(school|teacher)$")
    source_note: Optional[str] = Field(default=None, max_length=200)
    subject: Optional[str] = Field(default=None, max_length=32)
    grade: Optional[int] = Field(default=None, ge=1, le=3)
    class_ids: Optional[List[int]] = None
    valid_from: Optional[date] = None
    valid_to: Optional[date] = None
    enabled: bool = True


class GoalEnabledPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


class GoalFollowUpRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lineage_key: str = Field(min_length=1, max_length=64)
    evidence_key: str = Field(min_length=1, max_length=64)
    measures: str = Field(min_length=1, max_length=2000)
    review_date: date


# ────────────────────────────── 单位与取值 ──────────────────────────────


def _direction_of(metric: str) -> str:
    return "lower_better" if cmp.UNIT_META[metric]["smaller_is_better"] else "higher_better"


def _validate_payload(ctx: WorkspaceContext, req: GoalLinePayload) -> None:
    unit_meta = cmp.UNIT_META.get(req.metric)
    if unit_meta is None:
        raise InvalidScopeParam("目标线指标不受支持", details={"param": "metric"})
    if req.metric == "percent_rank" and not (0 <= req.line_value <= 100):
        raise InvalidScopeParam("前百分比目标线取值须在 0–100 之间", details={"param": "line_value"})
    subject = ctx.subject if ctx.data_domain == "teaching" else req.subject
    if req.metric == "grade_score" and (subject not in cmp.ELECTIVE_SUBJECTS or req.grade == 1):
        raise InvalidScopeParam("等级分目标线仅适用于选考科目，高一不支持等级分", details={"param": "metric"})
    if req.metric == "grade_score" and not (0 <= req.line_value <= 100):
        raise InvalidScopeParam("等级分目标线取值须在 0–100 之间", details={"param": "line_value"})
    if req.valid_from is not None and req.valid_to is not None and req.valid_from > req.valid_to:
        raise InvalidScopeParam("有效期开始不得晚于结束", details={"param": "valid_from,valid_to"})
    if ctx.data_domain == "teaching":
        # 教学域只有任教学科事实：线的科目固定为当前任教学科（绝不跨域取数）
        if req.subject is not None and req.subject != ctx.subject:
            raise InvalidScopeParam(
                "教学域目标线科目须为当前任教学科", details={"param": "subject"}
            )
    else:
        if req.subject is not None and req.subject not in cmp.ALL_SUBJECTS:
            raise InvalidScopeParam("科目不在支持列表", details={"param": "subject"})
    if req.class_ids:
        outside = sorted(set(req.class_ids) - set(ctx.class_ids))
        if outside:
            raise ResourceOutOfScope(
                "适用人群班级不在当前工作台范围",
                details={"class_ids": outside},
            )


def _line_values(row: WsGoalLine) -> dict:
    return {
        "id": row.id,
        "lineage_key": row.lineage_key,
        "version_no": row.version_no,
        "data_domain": row.data_domain,
        "academic_year_id": row.academic_year_id,
        "subject": row.subject,
        "metric": row.metric,
        "line_value": row.line_value,
        "band_width": row.band_width,
        "direction": row.direction,
        "source": row.source,
        "source_note": row.source_note,
        "grade": row.grade,
        "class_ids": row.class_ids,
        "valid_from": row.valid_from.isoformat() if row.valid_from else None,
        "valid_to": row.valid_to.isoformat() if row.valid_to else None,
        "enabled": bool(row.enabled),
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


# ────────────────────────────── 版本与 CRUD ──────────────────────────────


def _scoped_rows(db: Session, ctx: WorkspaceContext) -> List[WsGoalLine]:
    query = db.query(WsGoalLine).filter(
        WsGoalLine.data_domain == ctx.data_domain,
    )
    if ctx.academic_year_id is not None:
        query = query.filter(WsGoalLine.academic_year_id == ctx.academic_year_id)
    else:
        query = query.filter(WsGoalLine.academic_year_id.is_(None))
    if ctx.data_domain == "teaching":
        query = query.filter(WsGoalLine.subject == ctx.subject)
    return query.order_by(WsGoalLine.lineage_key, WsGoalLine.version_no).all()


def _current_versions(rows: Sequence[WsGoalLine]) -> Dict[str, WsGoalLine]:
    """每个 lineage 的当前版本（version_no 最大的一行）。"""
    current: Dict[str, WsGoalLine] = {}
    for row in rows:
        current[row.lineage_key] = row  # 已按 version_no 升序，后写覆盖
    return current


def _history_of(rows: Sequence[WsGoalLine], lineage_key: str) -> List[dict]:
    return [_line_values(r) for r in rows if r.lineage_key == lineage_key]


def list_goal_lines(db: Session, ctx: WorkspaceContext, include_history: bool = False) -> dict:
    rows = _scoped_rows(db, ctx)
    current = _current_versions(rows)
    lines = []
    for lineage_key, row in current.items():
        item = _line_values(row)
        item["history_count"] = sum(1 for r in rows if r.lineage_key == lineage_key)
        if include_history:
            item["history"] = _history_of(rows, lineage_key)
        lines.append(item)
    lines.sort(key=lambda x: (not x["enabled"], x["metric"], -(x["line_value"] or 0)))
    return {
        "calc_version": CALC_VERSION,
        "rules_version": th.GOAL_RULES_VERSION,
        "data_domain": ctx.data_domain,
        "academic_year_id": ctx.academic_year_id,
        "subject": ctx.subject,
        "lines": lines,
        "boundary_note": BOUNDARY_NOTE,
    }


def _append_version(
    db: Session, ctx: WorkspaceContext, lineage_key: str, version_no: int, req: GoalLinePayload
) -> WsGoalLine:
    _validate_payload(ctx, req)
    subject = ctx.subject if ctx.data_domain == "teaching" else req.subject
    row = WsGoalLine(
        lineage_key=lineage_key,
        version_no=version_no,
        data_domain=ctx.data_domain,
        academic_year_id=ctx.academic_year_id,
        subject=subject,
        metric=req.metric,
        line_value=req.line_value,
        band_width=req.band_width,
        direction=_direction_of(req.metric),
        source=req.source,
        source_note=req.source_note,
        grade=req.grade,
        class_ids=list(req.class_ids) if req.class_ids else None,
        valid_from=req.valid_from,
        valid_to=req.valid_to,
        enabled=1 if req.enabled else 0,
        created_by=ctx.teacher_id,
    )
    db.add(row)
    return row


def create_goal_line(db: Session, ctx: WorkspaceContext, req: GoalLinePayload) -> dict:
    _validate_payload(ctx, req)
    lineage_key = uuid.uuid4().hex
    row = _append_version(db, ctx, lineage_key, 1, req)
    db.commit()
    return _line_values(row)


def _current_row_or_404(db: Session, ctx: WorkspaceContext, line_id: int) -> WsGoalLine:
    row = db.get(WsGoalLine, line_id)
    if row is None:
        raise ResourceOutOfScope("目标线不存在", details={"line_id": line_id})
    if row.data_domain != ctx.data_domain or (
        ctx.academic_year_id is not None and row.academic_year_id != ctx.academic_year_id
    ):
        raise ResourceOutOfScope("目标线不在当前工作台范围", details={"line_id": line_id})
    if ctx.data_domain == "teaching" and row.subject != ctx.subject:
        raise ResourceOutOfScope("目标线不在当前学科范围", details={"line_id": line_id})
    latest = (
        db.query(WsGoalLine)
        .filter(
            WsGoalLine.lineage_key == row.lineage_key,
            WsGoalLine.data_domain == ctx.data_domain,
        )
        .order_by(WsGoalLine.version_no.desc())
        .first()
    )
    if latest is not None and latest.id != row.id:
        raise InvalidScopeParam(
            "目标线已被更新，请刷新后基于最新版本操作",
            details={"line_id": line_id, "latest_version_id": latest.id},
        )
    return row


def update_goal_line(db: Session, ctx: WorkspaceContext, line_id: int, req: GoalLinePayload) -> dict:
    current = _current_row_or_404(db, ctx, line_id)
    row = _append_version(db, ctx, current.lineage_key, current.version_no + 1, req)
    db.commit()
    return _line_values(row)


def set_goal_line_enabled(
    db: Session, ctx: WorkspaceContext, line_id: int, enabled: bool
) -> dict:
    """停用/启用：追加仅翻转 enabled 的新版本（其余字段原样保留），
    停用后不再产生任何达标/临界标签，历史版本可追溯。"""
    current = _current_row_or_404(db, ctx, line_id)
    row = WsGoalLine(
        lineage_key=current.lineage_key,
        version_no=current.version_no + 1,
        data_domain=current.data_domain,
        academic_year_id=current.academic_year_id,
        subject=current.subject,
        metric=current.metric,
        line_value=current.line_value,
        band_width=current.band_width,
        direction=current.direction,
        source=current.source,
        source_note=current.source_note,
        grade=current.grade,
        class_ids=current.class_ids,
        valid_from=current.valid_from,
        valid_to=current.valid_to,
        enabled=1 if enabled else 0,
        created_by=ctx.teacher_id,
    )
    db.add(row)
    db.commit()
    return _line_values(row)


def goal_line_history(db: Session, ctx: WorkspaceContext, line_id: int) -> dict:
    row = db.get(WsGoalLine, line_id)
    if row is None:
        raise ResourceOutOfScope("目标线不存在", details={"line_id": line_id})
    if row.data_domain != ctx.data_domain or (
        ctx.academic_year_id is not None and row.academic_year_id != ctx.academic_year_id
    ):
        raise ResourceOutOfScope("目标线不在当前工作台范围", details={"line_id": line_id})
    return {
        "calc_version": CALC_VERSION,
        "lineage_key": row.lineage_key,
        "versions": _history_of(_scoped_rows(db, ctx), row.lineage_key),
        "boundary_note": BOUNDARY_NOTE,
    }


# ────────────────────────────── 评估 ──────────────────────────────


def _exam_axis(db: Session, entries) -> Dict[str, dict]:
    """范围考试轴：key → {exam_name, date}。键空间一律用 canonical fact key
    （事件事实 event:<root_id>；legacy 事实 legacy:<名>|<日期>——readable_facts
    刻意保留同名异日的旧考试为独立场次，用裸名当键会把它们折叠成一场、
    用一场的日期评估另一场的成绩）；日期=全场事实行最大 exam_date（与既有
    口径一致），未知日期保持 None（显式缺口）。"""
    axis: Dict[str, dict] = {}
    for entry in entries:
        fact = entry.fact
        key = q.fact_key(db, fact)
        name = q.exam_label(db, key)
        meta = axis.setdefault(key, {"exam_name": name, "date": fact.exam_date})
        if meta["date"] is None or (fact.exam_date is not None and fact.exam_date > meta["date"]):
            meta["date"] = fact.exam_date
    return axis


def _axis_sort_key(meta: dict) -> tuple:
    """未知日期视为更早（不冒充最新），其余按日期升序——与
    features._ordered_exam_names 同一纪律。"""
    d = meta["date"]
    return (0 if d is None else 1, d or date.min, meta["exam_name"])


def _fact_bucket(fact):
    return "totals" if fact.total_type is not None else "subjects"


def _row_for_line(bucket: dict, subject: Optional[str]):
    """线对应的单场事实行：subject=None → 主三门总分行（homeroom）；
    否则该科单科行。每生每场每口径至多一行（readable_facts 保证）。"""
    if subject is None:
        return bucket.get("totals", {}).get(MAIN3_TOTAL_TYPE)
    return bucket.get("subjects", {}).get(subject)


def _metric_value(fact, metric: str) -> Tuple[Optional[float], str]:
    """从 A1 统一口径的清洗值取指标（绝不读原始列：percent_rank 兼容
    库内百分数刻度——validity 已归一化至 0–1，读原始列会把 61 换算成
    6100）。返回 (值, 不可比原因码)；值 None 时原因码必非 None。"""
    fv = val.evaluate_fact_validity(fact, subject=fact.subject, total_type=fact.total_type)
    if fv.status == val.STATUS_INVALID_SCORE:
        return None, GOAL_REASON_INVALID_SCORE
    if not fv.is_valid:
        return None, GOAL_REASON_ABSENT
    if metric == "percent_rank":
        if fv.grade_percentile is None:
            return None, GOAL_REASON_METRIC_MISSING
        # 归一化 0–1 → 0–100「前 X%」（前端 percentileTrendValue 同一换算）
        return round(float(fv.grade_percentile) * 10000) / 100, GOAL_REASON_METRIC_MISSING
    if metric == "grade_score":
        if fv.grade_score is None:
            return None, GOAL_REASON_METRIC_MISSING
        return float(fv.grade_score), GOAL_REASON_METRIC_MISSING
    if fv.score is None:
        return None, GOAL_REASON_METRIC_MISSING
    return float(fv.score), GOAL_REASON_METRIC_MISSING


def _state_of(value: float, row: WsGoalLine) -> dict:
    """定点比较（0.01）：等于线即达标；临界带=线内侧相邻带宽。
    delta = 值 − 线（定点还原），正=高于线（分数）/落后（前%）。"""
    smaller_better = bool(cmp.UNIT_META[row.metric]["smaller_is_better"])
    v_f = _fixed(value)
    line_f = _fixed(row.line_value)
    band_f = _fixed(row.band_width or 0)
    delta = (v_f - line_f) / FIXED_SCALE
    if smaller_better:
        met = v_f <= line_f
        in_band = (not met) and v_f <= line_f + band_f
    else:
        met = v_f >= line_f
        in_band = (not met) and v_f >= line_f - band_f
    if met:
        state = th.GOAL_STATE_MET
        in_band = False
    else:
        state = th.GOAL_STATE_CRITICAL if in_band else th.GOAL_STATE_BELOW
    return {"state": state, "delta": round(delta, 2), "in_band": in_band}


def _display_value(value: float, metric: str) -> str:
    if metric == "percent_rank":
        return f"前 {value:g}%"
    if metric == "grade_score":
        return f"{value:g} 等级分"
    return f"{value:g} 分"


def _distance_text(delta: float, state: str, metric: str) -> str:
    unit = "个百分点" if metric == "percent_rank" else "分"
    smaller_better = bool(cmp.UNIT_META[metric]["smaller_is_better"])
    if state == th.GOAL_STATE_MET:
        if abs(delta) < 0.005:
            return "恰在线上"
        ahead = delta if smaller_better else -delta
        return f"比线靠前 {abs(ahead):g}{unit}"
    band = "（临界带内）" if state == th.GOAL_STATE_CRITICAL else ""
    return f"距线 {abs(delta):g}{unit}{band}"


def _line_label(row: WsGoalLine) -> str:
    subject = row.subject or ("总分" if row.data_domain == "homeroom" else "")
    if row.metric == "percent_rank":
        return f"{subject}年级前{row.line_value:g}%".strip()
    unit = "等级分" if row.metric == "grade_score" else "原始分"
    return f"{subject}{unit}{row.line_value:g}".strip()


def _version_for_exam(
    versions: Sequence[WsGoalLine], current: WsGoalLine, exam_date: Optional[date]
) -> Tuple[Optional[WsGoalLine], Optional[str]]:
    """按考试日期解析该场适用的版本：当前版本停用 → 整条线不评估；
    日期未知 → 不可比；无覆盖窗口的版本 → 有效期外。候选取 version_no
    最大者（换线后按新线判定，旧场次仍按旧线）。返回 (版本, 原因码)。"""
    if not current.enabled:
        return None, GOAL_REASON_DISABLED
    if exam_date is None:
        return None, GOAL_REASON_UNKNOWN_DATE
    candidates = [
        v
        for v in versions
        if v.enabled
        and (v.valid_from is None or v.valid_from <= exam_date)
        and (v.valid_to is None or exam_date <= v.valid_to)
    ]
    if not candidates:
        return None, GOAL_REASON_VALIDITY
    return max(candidates, key=lambda v: v.version_no), None


def _population_ok(row: WsGoalLine, fact) -> bool:
    """参照人群判定：考试事实行的 class_ref_id 是否属于线的适用班级
    （class_ids=None = 不限班）。转班/换班后旧线自动不再适用。"""
    if not row.class_ids:
        return True
    return fact.class_ref_id in set(row.class_ids)


def _membership_intervals(db: Session, ctx: WorkspaceContext) -> List[tuple]:
    """范围成员的 (pid, class_id, valid_from, valid_to) 区间清单
    （teaching=TeachingClassMember，homeroom=Enrollment），一次读取，
    供按考试日期判断「学生当时是否在该班名册」。"""
    ids = list(ctx.member_person_ids)
    if not ids or not ctx.class_ids:
        return []
    class_ids = list(ctx.class_ids)
    if ctx.mode == "teaching":
        from app.db.workspace_models import TeachingClassMember

        rows = (
            db.query(
                TeachingClassMember.identity_id,
                TeachingClassMember.teaching_class_id,
                TeachingClassMember.valid_from,
                TeachingClassMember.valid_to,
            )
            .filter(
                TeachingClassMember.identity_id.in_(ids),
                TeachingClassMember.teaching_class_id.in_(class_ids),
            )
            .all()
        )
    else:
        from app.db.workspace_models import Enrollment

        rows = (
            db.query(
                Enrollment.identity_id,
                Enrollment.admin_class_id,
                Enrollment.valid_from,
                Enrollment.valid_to,
            )
            .filter(
                Enrollment.identity_id.in_(ids),
                Enrollment.admin_class_id.in_(class_ids),
            )
            .all()
        )
    return [(r[0], r[1], r[2], r[3]) for r in rows]


def _pid_classes_at(intervals: Sequence[tuple], pid: int, day: date) -> set:
    """学生考试时点所属的范围班级（valid_from ≤ day ≤ valid_to/∞）。"""
    return {
        cid
        for (p, cid, vf, vt) in intervals
        if p == pid and vf is not None and vf <= day and (vt is None or vt >= day)
    }


def _migration_label(seq: List[dict]) -> Optional[dict]:
    """跨线迁移标签（只沿可评估场次；不可比场次经 ``gap_before`` 打断连续，
    中间隔着缺考等不可比场次的两点不算相邻连续）：
    - 达标且连续 ≥2 场 → 持续达到；首场/首次跨入 → 新进入；
      曾达标后跌出再回（含跨缺口回归）→ 恢复达标。
    - 未达且连续 ≥2 场 → 持续未达；前一场达标 → 刚跌出；
      首场未达 → None（基线未达，不编造迁移）。"""
    if not seq:
        return None
    last = seq[-1]["met"]
    streak = 0
    for point in reversed(seq):
        if point["met"] != last:
            break
        streak += 1
        if point.get("gap_before"):
            break  # 缺口打断连续：连续计数止于缺口后的第一个可评估点
    if last:
        if streak >= th.GOAL_MIGRATION_MIN_STREAK:
            return {"label": th.GOAL_LABEL_SUSTAINED_MET, "key": "sustained_met", "streak_n": streak}
        if len(seq) >= 2:
            ever_met = any(p["met"] for p in seq[:-1])
            if ever_met:
                return {"label": th.GOAL_LABEL_RECOVERED, "key": "recovered", "streak_n": 1}
        return {"label": th.GOAL_LABEL_NEWLY_MET, "key": "newly_met", "streak_n": 1}
    if streak >= th.GOAL_MIGRATION_MIN_STREAK:
        return {"label": th.GOAL_LABEL_SUSTAINED_BELOW, "key": "sustained_below", "streak_n": streak}
    if len(seq) >= 2 and seq[-2]["met"] and not seq[-1].get("gap_before"):
        return {"label": th.GOAL_LABEL_JUST_FELL_OUT, "key": "just_fell_out", "streak_n": 1}
    return None


def _evaluate_line_for_students(
    db: Session,
    ctx: WorkspaceContext,
    rows: Sequence[WsGoalLine],
    current: WsGoalLine,
    facts_by_person: Dict[int, Dict[str, dict]],
    axis: Dict[str, dict],
    ordered_keys: List[str],
    names: Dict[int, Optional[str]],
    aliases: Dict[int, str],
    exam_class_ids: Optional[Dict[str, set]] = None,
    membership_intervals: Optional[List[tuple]] = None,
) -> dict:
    """单条线 × 全部范围成员：逐场状态 + 迁移标签（分组见 _group_students）。

    迁移标签只沿可评估场次计算（缺考/不可比打断连续）；每生「最近一次
    有成绩行的考试」单独记录为 last_point，供分组判定适用性阻断。各组
    人数之和恒等于 applicable_n（范围内全部成员），可对账。

    完全无行点（应参加而缺行）：考试日期已知且不晚于 as_of、学生考试
    时点所在班级与该场有成绩行的班级有交集（= 学生当时在适用名册且应
    参加该场）→ 保留 `无此成绩行` 点位并打断连续；转入前的考试或其他
    班无关考试不产生点位。汇总与单生端点共用同一入参口径，保证一致。"""
    lineage_versions = [r for r in rows if r.lineage_key == current.lineage_key]
    exam_class_ids = exam_class_ids or {}
    membership_intervals = membership_intervals or []
    students: Dict[int, dict] = {}
    for pid in ctx.member_person_ids:
        buckets = facts_by_person.get(pid, {})
        points: List[dict] = []
        for key in ordered_keys:
            bucket = buckets.get(key)
            if bucket is not None:
                fact = _row_for_line(bucket, current.subject)
            else:
                # 完全无行：仅当学生「当时在适用名册且应参加该场」（考试
                # 时点所在班与有成绩行的班级有交集）才保留缺口点位打断
                # 连续；转入前或其他班无关考试不产生点位。
                meta = axis[key]
                day = meta["date"]
                if day is None or day > ctx.as_of or not exam_class_ids.get(key):
                    continue
                student_classes = _pid_classes_at(membership_intervals, pid, day)
                if not (student_classes & exam_class_ids[key]):
                    continue
                fact = None
            meta = axis[key]
            point = {
                "exam_key": key,
                "exam_name": meta["exam_name"],
                "exam_date": meta["date"].isoformat() if meta["date"] else None,
            }
            version, reason_code = _version_for_exam(lineage_versions, current, meta["date"])
            if version is None:
                points.append({**point, "state": th.GOAL_STATE_NOT_COMPARABLE,
                               "value": None, "delta": None, "in_band": False,
                               "distance_text": None,
                               "reason": GOAL_REASON_TEXT.get(reason_code, reason_code),
                               "reason_code": reason_code,
                               "version_no": None})
                continue
            if fact is None:
                points.append({**point, "state": th.GOAL_STATE_NOT_COMPARABLE,
                               "value": None, "delta": None, "in_band": False,
                               "distance_text": None,
                               "reason": GOAL_REASON_TEXT[GOAL_REASON_NO_ROW],
                               "reason_code": GOAL_REASON_NO_ROW,
                               "version_no": version.version_no})
                continue
            if not _population_ok(version, fact):
                points.append({**point, "state": th.GOAL_STATE_NOT_COMPARABLE,
                               "value": None, "delta": None, "in_band": False,
                               "distance_text": None,
                               "reason": GOAL_REASON_TEXT[GOAL_REASON_POPULATION],
                               "reason_code": GOAL_REASON_POPULATION,
                               "version_no": version.version_no})
                continue
            # 按该场解析出的版本取值与展示：换线改指标时，历史场次仍按
            # 当时有效的版本（指标/线值/带宽）判定，绝不拿当前指标读旧版本。
            value, missing_code = _metric_value(fact, version.metric)
            if value is None:
                reason_text = GOAL_REASON_TEXT.get(missing_code, missing_code)
                if missing_code == GOAL_REASON_METRIC_MISSING:
                    # 缺指标文案按线指标区分（等级分/前%/原始分未导入）
                    reason_text = _METRIC_MISSING_TEXT[version.metric]
                points.append({**point, "state": th.GOAL_STATE_NOT_COMPARABLE,
                               "value": None, "delta": None, "in_band": False,
                               "distance_text": None,
                               "reason": reason_text,
                               "reason_code": missing_code,
                               "version_no": version.version_no})
                continue
            state = _state_of(value, version)
            points.append({**point,
                           "state": state["state"],
                           "value": value,
                           "delta": state["delta"],
                           "in_band": state["in_band"],
                           "distance_text": _distance_text(state["delta"], state["state"], version.metric),
                           "reason": None,
                           "reason_code": None,
                           "version_no": version.version_no,
                           "display_value": _display_value(value, version.metric)})
        # 最近一次有成绩行的考试 = 最后一帧（axis 升序，缺行场次自然跳过）
        last_point = points[-1] if points else None
        # 迁移输入：可评估点 + 缺口标记（两点之间隔着「有效期内但不可得」的
        # 场次——缺考/缺指标/应参加而缺行/人群不符 → gap_before，连续性被打断）；
        # 线有效期外/日期未知的场次不参与时间定位，不打断连续；尾部缺口不影响
        # 「最近一次可评估」的回落。
        migration_input: List[dict] = []
        gap_since_last = False
        for p in points:
            if p["state"] in EVALUABLE_STATES:
                migration_input.append({"met": p["state"] == th.GOAL_STATE_MET,
                                        "gap_before": gap_since_last})
                gap_since_last = False
            elif p.get("version_no") is not None:
                gap_since_last = True
        migration = _migration_label(migration_input)
        students[pid] = {
            "person_id": pid,
            "name": names.get(pid),
            "alias": aliases.get(pid),
            "points": points,
            "migration": migration,
            "last_point": last_point,
            "evaluable_n": len(migration_input),
        }
    return {"students": students}


def _group_students(evaluation: dict) -> dict:
    """名单分组（以「最近一次可评估场次」的迁移标签为准）：

    - 最近一场因适用性变化（原因码 population_mismatch / out_of_validity /
      line_disabled）不可比 → not_comparable（当前对这条线整体不可比）；
    - 无任何可评估场次（全缺考/全无行/全缺指标）→ not_comparable；
    - 其余按迁移标签分组；最近一场的缺考等数据缺口不抹掉已有轨迹
      （缺口显示在历次离线距离中，连续性已被缺口打断）。"""
    groups = {key: [] for key in GROUP_ORDER}
    for pid, student in evaluation["students"].items():
        last = student["last_point"]
        if (last is not None and last["state"] == th.GOAL_STATE_NOT_COMPARABLE
                and last.get("reason_code") in _APPLICABILITY_REASON_CODES):
            groups["not_comparable"].append(
                {**student,
                 "group_reason": last["reason"],
                 "group_reason_code": last["reason_code"]}
            )
            continue
        if not student["evaluable_n"]:
            reason = (last or {}).get("reason") or "范围内无可评估的成绩行"
            code = (last or {}).get("reason_code") or GOAL_REASON_NO_ROW
            groups["not_comparable"].append(
                {**student, "group_reason": reason, "group_reason_code": code}
            )
            continue
        key = student["migration"]["key"] if student["migration"] else "below_baseline"
        groups[key].append(student)
    return groups


def _sort_students(students: List[dict]) -> List[dict]:
    return sorted(
        students,
        key=lambda s: q.roster_sid_sort_key(s.get("alias"), None, s.get("name"), s["person_id"]),
    )


def _student_public(student: dict) -> dict:
    """名单条目：附历次离线距离（含不可比场次及原因）。"""
    return {
        "person_id": student["person_id"],
        "name": student["name"],
        "alias": student["alias"],
        "migration": student["migration"],
        "group_reason": student.get("group_reason"),
        "distances": [
            {
                "exam_key": p["exam_key"],
                "exam_name": p["exam_name"],
                "exam_date": p["exam_date"],
                "state": p["state"],
                "in_band": p["in_band"],
                "value": p.get("value"),
                "display_value": p.get("display_value"),
                "delta": p["delta"],
                "distance_text": p["distance_text"],
                "reason": p["reason"],
                "reason_code": p.get("reason_code"),
                "version_no": p["version_no"],
            }
            for p in student["points"]
        ],
        "evidence_key": _key([
            student["person_id"],
            student["migration"],
            [(p["exam_key"], p["state"], p["delta"], p["version_no"]) for p in student["points"]],
        ]),
    }


def goal_line_summary(db: Session, ctx: WorkspaceContext) -> dict:
    """范围汇总：每条启用线输出名单分组、计数（与适用人数可对账）与
    历次离线距离；停用线只在 lines 中出现，不产生任何名单。"""
    rows = _scoped_rows(db, ctx)
    current_versions = _current_versions(rows)
    lines_payload = []
    for row in current_versions.values():
        item = _line_values(row)
        item["history_count"] = sum(1 for r in rows if r.lineage_key == row.lineage_key)
        lines_payload.append(item)
    lines_payload.sort(key=lambda x: (not x["enabled"], x["metric"], -(x["line_value"] or 0)))

    entries = q.readable_facts(db, ctx)
    axis = _exam_axis(db, entries)
    ordered_keys = sorted(axis, key=lambda k: _axis_sort_key(axis[k]))
    facts_by_person: Dict[int, Dict[str, dict]] = {}
    exam_class_ids: Dict[str, set] = {}
    for entry in entries:
        fact = entry.fact
        # 键空间与 _exam_axis 一致：一律 canonical fact key（legacy 同名异日
        # 保留为独立场次，绝不折叠）
        key = q.fact_key(db, fact)
        exam_class_ids.setdefault(key, set()).add(fact.class_ref_id)
        bucket = facts_by_person.setdefault(entry.person_id, {}).setdefault(key, {"subjects": {}, "totals": {}})
        bucket[_fact_bucket(fact)][fact.subject if fact.total_type is None else fact.total_type] = fact
    membership_intervals = _membership_intervals(db, ctx)

    ids = list(ctx.member_person_ids)
    names = q.names_for(db, ids)
    aliases = q.aliases_for(db, ids, ctx.data_domain, ctx.academic_year_id)

    evaluations = []
    for row in current_versions.values():
        # 停用线不产生任何名单/临界标签（#11：停用后不再产生临界标签），
        # 只保留在 lines 清单中供管理与追溯。
        if not row.enabled:
            continue
        evaluation = _evaluate_line_for_students(
            db, ctx, rows, row, facts_by_person, axis, ordered_keys, names, aliases,
            exam_class_ids=exam_class_ids, membership_intervals=membership_intervals,
        )
        groups = _group_students(evaluation)
        counts = {key: len(members) for key, members in groups.items()}
        # 人群口径：适用人数 = 线适用人群内的成员（人群不符者计入
        # not_comparable 并单列），分组总数与之可对账。
        mismatch_pids = sorted(
            s["person_id"]
            for s in groups["not_comparable"]
            if s.get("group_reason_code") == GOAL_REASON_POPULATION
        )
        evaluations.append({
            "lineage_key": row.lineage_key,
            "version_no": row.version_no,
            "enabled": bool(row.enabled),
            "line": _line_values(row),
            "line_label": _line_label(row),
            "applicable_n": len(ids),
            "population_n": len(ids) - len(mismatch_pids),
            "excluded_population": {"n": len(mismatch_pids), "person_ids": mismatch_pids},
            "counts": counts,
            "counts_total": sum(counts.values()),
            "groups": {
                key: {
                    "label": GROUP_LABELS[key],
                    "n": counts[key],
                    "students": [_student_public(s) for s in _sort_students(groups[key])],
                }
                for key in GROUP_ORDER
                if counts[key]
            },
        })

    return {
        "calc_version": CALC_VERSION,
        "rules_version": th.GOAL_RULES_VERSION,
        "as_of": ctx.as_of.isoformat(),
        "data_domain": ctx.data_domain,
        "academic_year_id": ctx.academic_year_id,
        "subject": ctx.subject,
        "exam_axis": [
            {"exam_key": key, "exam_name": axis[key]["exam_name"],
             "exam_date": axis[key]["date"].isoformat() if axis[key]["date"] else None}
            for key in ordered_keys
        ],
        "lines": lines_payload,
        "evaluations": evaluations,
        "boundary_note": BOUNDARY_NOTE,
        "note": "未设目标线或目标线停用时，本页不产生任何达标/临界名单；成绩导入、趋势与跟进不受影响。",
    }


def student_goal_lines(db: Session, ctx: WorkspaceContext, person_id: int) -> dict:
    """单生视角（学生档案叠加用）：各条适用线的逐场状态、离线距离与
    迁移标签；无适用线时返回空列表（档案保持纯自然变化展示）。"""
    if person_id not in set(ctx.member_person_ids):
        raise ResourceOutOfScope("学生不在当前范围", details={"person_id": person_id})
    rows = _scoped_rows(db, ctx)
    current_versions = _current_versions(rows)
    # 全域读取：考试轴/考试班级与汇总端点同一口径（保证「应参加而缺行」
    # 的缺口点位与名单分组一致），本人事实行单独装配。
    entries_all = q.readable_facts(db, ctx)
    axis = _exam_axis(db, entries_all)
    ordered_keys = sorted(axis, key=lambda k: _axis_sort_key(axis[k]))
    exam_class_ids: Dict[str, set] = {}
    for entry in entries_all:
        exam_class_ids.setdefault(q.fact_key(db, entry.fact), set()).add(entry.fact.class_ref_id)
    membership_intervals = _membership_intervals(db, ctx)
    buckets: Dict[str, dict] = {}
    for entry in entries_all:
        if entry.person_id != person_id:
            continue
        fact = entry.fact
        key = q.fact_key(db, fact)  # 与 _exam_axis 同一 canonical 键空间
        bucket = buckets.setdefault(key, {"subjects": {}, "totals": {}})
        bucket[_fact_bucket(fact)][fact.subject if fact.total_type is None else fact.total_type] = fact

    names = q.names_for(db, [person_id])
    aliases = q.aliases_for(db, [person_id], ctx.data_domain, ctx.academic_year_id)
    lines_out = []
    for row in current_versions.values():
        # 停用线不在档案产生任何临界标签（#11），仅启用线参与叠加展示
        if not row.enabled:
            continue
        evaluation = _evaluate_line_for_students(
            db, ctx, rows, row, {person_id: buckets}, axis, ordered_keys, names, aliases,
            exam_class_ids=exam_class_ids, membership_intervals=membership_intervals,
        )
        student = evaluation["students"][person_id]
        history = _history_of(rows, row.lineage_key)
        # 实际判定依据 = 最后一个可评估点位的版本（缺考/待生效的新版本
        # 绝不充当判定依据）；无任何可评估点时为 None。
        evaluable_points = [p for p in student["points"] if p["state"] in EVALUABLE_STATES]
        judged_version_no = evaluable_points[-1]["version_no"] if evaluable_points else None
        judged_row = next(
            (v for v in rows
             if v.lineage_key == row.lineage_key and v.version_no == judged_version_no),
            None,
        ) if judged_version_no is not None else None
        lines_out.append({
            "lineage_key": row.lineage_key,
            "version_no": row.version_no,
            "enabled": bool(row.enabled),
            "line": _line_values(row),
            "line_label": _line_label(row),
            "judged_version_no": judged_version_no,
            "judged_label": _line_label(judged_row) if judged_row is not None else None,
            "per_exam": student["points"],
            "migration": student["migration"],
            "last_state": (student["last_point"] or {}).get("state"),
            "last_reason": (student["last_point"] or {}).get("reason"),
            "history": history,
        })
    return {
        "calc_version": CALC_VERSION,
        "rules_version": th.GOAL_RULES_VERSION,
        "person_id": person_id,
        "data_domain": ctx.data_domain,
        "academic_year_id": ctx.academic_year_id,
        "subject": ctx.subject,
        "lines": lines_out,
        "boundary_note": BOUNDARY_NOTE,
    }


# ────────────────────────────── 转跟进 ──────────────────────────────


def create_goal_followup(
    db: Session, ctx: WorkspaceContext, person_id: int, req: GoalFollowUpRequest
) -> dict:
    """把目标线名单里的学生转为跟进（WsStudentNote，干预口径与 attention
    follow-up 一致）：快照按「最近一次实际参与判定的版本」记录线定义与
    历次离线距离——存在尚未生效的新版本时绝不把它写成历史判定依据，
    混合版本时保留各版定义（versions_used）；复查可追溯原版本。同一目标线
    同一学生已有未关闭跟进时拒绝重复。"""
    if person_id not in set(ctx.member_person_ids):
        raise ResourceOutOfScope("学生不在当前范围", details={"person_id": person_id})
    rows = _scoped_rows(db, ctx)
    current_versions = _current_versions(rows)
    row = current_versions.get(req.lineage_key)
    if row is None:
        raise ResourceOutOfScope("目标线不在当前范围", details={"lineage_key": req.lineage_key})
    summary = goal_line_summary(db, ctx)
    evaluation = next(
        (e for e in summary["evaluations"] if e["lineage_key"] == req.lineage_key), None
    )
    entry = None
    group_key = None
    if evaluation:
        for key, group in evaluation["groups"].items():
            match = next((s for s in group["students"] if s["person_id"] == person_id), None)
            if match is not None:
                entry, group_key = match, key
                break
    if entry is None or entry["evidence_key"] != req.evidence_key:
        raise LinkVersionConflict("关注依据已变化，请刷新名单后重新核对")
    open_existing = (
        db.query(WsStudentNote)
        .filter(
            WsStudentNote.data_domain == ctx.data_domain,
            WsStudentNote.person_id == person_id,
            WsStudentNote.status == "open",
        )
        .all()
    )
    for note in open_existing:
        baseline = note.baseline_value or {}
        if baseline.get("source") == "goal-line-v1" and baseline.get("lineage_key") == req.lineage_key:
            raise LinkVersionConflict("该生此目标线已有跟进中事项，请先处理原跟进")
    measures = req.measures.strip()
    if not measures:
        raise InvalidScopeParam("请填写跟进措施")
    if req.review_date < ctx.as_of:
        raise InvalidScopeParam("复查日不得早于今天")
    distances = entry.get("distances") or []
    # 快照顶层 = 最近一次「实际参与判定」的版本：只认 state ∈ 可评估状态
    # 的点位——缺考/缺指标等不可比点位即便带版本号（换线后缺考落在 v2
    # 窗口）也从未产出过任何判定，绑定为依据会把没判定过的线写成历史。
    # 从未可评估过的成员回退当前版本。最近一场不可比原因单独保留
    # （last_non_evaluable），供复查时对照「为什么最近一场没有判定」。
    judged_version_no = next(
        (p["version_no"] for p in reversed(distances)
         if p.get("state") in EVALUABLE_STATES and p.get("version_no") is not None),
        None,
    )
    if judged_version_no is not None:
        judged_row = next(
            (v for v in rows
             if v.lineage_key == req.lineage_key and v.version_no == judged_version_no),
            None,
        )
    else:
        judged_row = row
    label = _line_label(judged_row)
    migration = entry.get("migration") or {}
    last_evaluable = next(
        (p for p in reversed(distances) if p.get("state") in EVALUABLE_STATES),
        None,
    )
    last_text = (
        (last_evaluable.get("distance_text") or last_evaluable.get("reason"))
        if last_evaluable
        else None
    ) or entry.get("group_reason") or "暂无可评估成绩"
    last_non_evaluable = next(
        (p for p in reversed(distances) if p.get("state") not in EVALUABLE_STATES),
        None,
    )
    problem = (
        f"目标线（{label}）{migration.get('label', GROUP_LABELS.get(group_key, group_key))}"
        f"：最近一场 {last_text}"
    )
    # 混合版本：保留实际参与判定的版本定义（历史复查可追溯每一版）；
    # 缺考/缺指标等不可比点位即便带版本号也从未产出判定，不计入。
    used_version_nos = sorted({
        p["version_no"]
        for p in distances
        if p.get("state") in EVALUABLE_STATES and p.get("version_no") is not None
    })
    versions_used = [
        _line_values(v)
        for v in rows
        if v.lineage_key == req.lineage_key and v.version_no in used_version_nos
    ]
    snapshot = {
        "source": "goal-line-v1",
        "lineage_key": req.lineage_key,
        "version_no": judged_row.version_no,
        "line": _line_values(judged_row),
        "versions_used": versions_used,
        "migration": migration,
        "group": group_key,
        "evidence_key": req.evidence_key,
        "distances": distances,
        "last_non_evaluable": (
            {
                "exam_name": last_non_evaluable.get("exam_name"),
                "exam_date": last_non_evaluable.get("exam_date"),
                "state": last_non_evaluable.get("state"),
                "reason": last_non_evaluable.get("reason"),
                "reason_code": last_non_evaluable.get("reason_code"),
                "version_no": last_non_evaluable.get("version_no"),
            }
            if last_non_evaluable
            else None
        ),
        "academic_year_id": ctx.academic_year_id,
        "class_ids": list(ctx.class_ids),
        "subject": ctx.subject,
    }
    note = WsStudentNote(
        data_domain=ctx.data_domain,
        person_id=person_id,
        date=ctx.as_of,
        category="观察",
        content=problem,
        problem=problem,
        subject_scope=ctx.subject,
        measures=measures,
        follow_up=measures,
        baseline_value=snapshot,
        start_date=ctx.as_of,
        review_date=req.review_date,
        status="open",
        follow_up_done=0,
        source="goal-line",
    )
    db.add(note)
    db.commit()
    return {"id": note.id, "status": note.status, "lineage_key": req.lineage_key}
