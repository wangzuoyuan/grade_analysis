"""A1 统一实考、缺考与有效成绩口径（唯一实现）。

供明细、分布、诊断、报告、导出与对话工具复用；保留底层 ScoreFact 原始来源值
不改写（原始只读 MCP 保持事实语义），在读取期统一完成：

1. 区分七类状态/事实：
   - 应考（counts_in_expected=True）：考试时点适用班级成员中，非已确认未选、非统计豁免者；
   - 实考有效（status="valid"）：原始分非空且 >= 0 且有限；
   - 真实零分（is_real_zero=True，仍属 status="valid"）：score == 0.0，进分母/均分/名次；
   - 缺考（status="absent"）：存在成绩行但 score 为空；行内残留的排名/百分位/等级分
     读取时一律屏蔽为 None，不进前%、频次、均分、分布与预警，但仍可查缺考；
   - 未选（status="not_selected"）：仅凭可靠选科名单（selected_person_ids /
     not_selected_person_ids）或明确导入未选标记（subject_selected=False /
     selection_status="not_selected"）确认未选，方扣减应考分母；高二/三选考科缺行
     若缺少选科依据，绝不猜测未选，标 selection_unconfirmed 并令应考数待核对；
   - 未导入（status="unimported"）：应考成员尚无该场/该科导入记录；
   - 统计豁免（status="stats_excluded"）：显式统计豁免成员，不计入聚合分母；
   - 无效原始分（status="invalid_score"）：负分/NaN/Inf 等非法值，读取时整行屏蔽；
   - 指标缺失（missing_metrics / METRIC_MISSING）：实考有效但所需衍生指标缺失或非法。

2. 统一分母与覆盖统计（build_coverage_summary / evaluate_exam_availability）：
   - 沿用 exam_event_id、根事件去重与 _queries.readable_facts 权限门，不自建第二套权限；
   - 教学侧按考试适用年级与考试时点成员（members_at）统计，其他年级教学班不计入应考；
   - 考试日期未知或存在未标年级的教学班导致无法确认应考人数时，expected_status 标
     "needs_check"（待核对），不编造分母。

3. 导入预览矛盾字段检测（inspect_import_row_contradictions）：
   - 识别缺考行附带残留百分位/等级分/排名，以及负分、越界百分位、非法排名、越界等级分，
     供两类导入预览（imports/preview 与 teaching/platform/imports/preview）共用提示。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import math
from typing import Any, Collection, Dict, Iterable, List, Optional, Sequence, Tuple

from sqlalchemy.orm import Session

from app.core.context import WorkspaceContext


# ── 状态与排除原因词表 ──
STATUS_VALID = "valid"
STATUS_ABSENT = "absent"
STATUS_NOT_SELECTED = "not_selected"
STATUS_UNIMPORTED = "unimported"
STATUS_STATS_EXCLUDED = "stats_excluded"
STATUS_INVALID_SCORE = "invalid_score"

METRIC_MISSING = "metric_missing"
METRIC_RANK_MISSING = "rank_missing"
METRIC_PERCENTILE_MISSING = "percentile_missing"
METRIC_GRADE_SCORE_MISSING = "grade_score_missing"

EXPECTED_STATUS_CONFIRMED = "confirmed"
EXPECTED_STATUS_NEEDS_CHECK = "needs_check"

_ELECTIVE_SET = frozenset(("物理", "化学", "生物", "政治", "历史", "地理"))
_GRADE_SCORE_VALUES = frozenset((70, 67, 64, 61, 58, 55, 52, 49, 46, 43, 40))

_FIELD_LABELS = {
    "score": "原始分",
    "grade_score": "等级分",
    "grade_percentile": "年级百分位",
    "xueji_rank": "学籍排名",
    "grade_rank": "年级排名",
}


# ────────────────────────── 字段级清洗与校验（纯函数） ──────────────────────────


def sanitize_raw_score(value: Any) -> Tuple[Optional[float], Optional[str]]:
    """原始分/总分清洗：None 保持 None（缺考）；有限且 >= 0（含 0.0）有效；
    布尔/非数值/NaN/Inf/负分视为无效并返回 (None, 'invalid_raw_score')。"""
    if value is None:
        return None, None
    if isinstance(value, bool):
        return None, "invalid_raw_score"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None, "invalid_raw_score"
    if not math.isfinite(number) or number < 0:
        return None, "invalid_raw_score"
    return number, None


def is_real_zero_score(value: Any) -> bool:
    """是否有效真实零分（0.0 有效，None/负分/非数值为 False）。"""
    cleaned, err = sanitize_raw_score(value)
    return err is None and cleaned == 0.0


def sanitize_percentile(value: Any) -> Tuple[Optional[float], Optional[str]]:
    """年级前百分位清洗（归一化至 0–1）：
    - None → (None, None)；
    - 0 <= v <= 1 → (v, None)；
    - 1 < v <= 100 → (v / 100, None)（兼容百分数刻度）；
    - 布尔/非数值/NaN/Inf/<0/>100 → (None, 'invalid_percentile')（绝不截断洗白）。"""
    if value is None:
        return None, None
    if isinstance(value, bool):
        return None, "invalid_percentile"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None, "invalid_percentile"
    if not math.isfinite(number) or number < 0 or number > 100:
        return None, "invalid_percentile"
    if number > 1:
        number /= 100.0
    return number, None


def sanitize_rank(value: Any) -> Tuple[Optional[int], Optional[str]]:
    """学籍/年级排名清洗：None → (None, None)；正整数 (>=1) 有效；
    布尔/非整数/<=0/NaN/Inf → (None, 'invalid_rank')。"""
    if value is None:
        return None, None
    if isinstance(value, bool):
        return None, "invalid_rank"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None, "invalid_rank"
    if not math.isfinite(number) or not number.is_integer() or int(number) < 1:
        return None, "invalid_rank"
    return int(number), None


def sanitize_grade_score(
    value: Any, *, strict_shanghai: bool = False
) -> Tuple[Optional[float], Optional[str]]:
    """等级分清洗：None → (None, None)；有限且 0 <= v <= 100 有效；
    strict_shanghai=True 时进一步要求四舍五入后落入 11 档标准等级分（40–70）。
    布尔/非数值/NaN/Inf/<0/>100 → (None, 'invalid_grade_score')。"""
    if value is None:
        return None, None
    if isinstance(value, bool):
        return None, "invalid_grade_score"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None, "invalid_grade_score"
    if not math.isfinite(number) or number < 0 or number > 100:
        return None, "invalid_grade_score"
    if strict_shanghai and int(round(number)) not in _GRADE_SCORE_VALUES:
        return None, "invalid_grade_score"
    return number, None


def _get_field(fact: Any, *names: str) -> Any:
    """兼容 ScoreFact / 旧 SubjectScore / TotalScore / dict 的字段读取。"""
    if fact is None:
        return None
    if isinstance(fact, dict):
        for name in names:
            if name in fact:
                return fact[name]
        return None
    for name in names:
        if hasattr(fact, name):
            return getattr(fact, name)
    return None


# ────────────────────────── 单行有效性判定（纯函数） ──────────────────────────


@dataclass(frozen=True)
class FactValidity:
    """单条（或缺失）成绩事实的读取期有效性裁决。保留原始来源值不修改。"""

    status: str
    is_valid: bool
    is_real_zero: bool
    is_absent: bool
    counts_in_expected: bool
    score: Optional[float]
    grade_score: Optional[float]
    grade_percentile: Optional[float]
    xueji_rank: Optional[int]
    grade_rank: Optional[int]
    year_rank: Optional[int]
    exclusion_reason: Optional[str]
    missing_metrics: Tuple[str, ...]
    masked_fields: Tuple[str, ...]
    invalid_fields: Tuple[str, ...]
    selection_unconfirmed: bool = False


def _has_explicit_not_selected_marker(fact: Any) -> bool:
    """识别成绩行上的显式「未选」导入标记（绝不凭空推断）。"""
    if fact is None:
        return False
    if _get_field(fact, "not_selected") is True:
        return True
    sel = _get_field(fact, "selection_status")
    if isinstance(sel, str) and sel.strip().lower() == STATUS_NOT_SELECTED:
        return True
    src = _get_field(fact, "source")
    if isinstance(src, str) and src.strip().lower() == STATUS_NOT_SELECTED:
        return True
    return False


def evaluate_fact_validity(
    fact: Any,
    *,
    xueji: Optional[int] = None,
    has_other_actual_in_exam: bool = False,
    grade: Optional[int] = None,
    subject: Optional[str] = None,
    total_type: Optional[str] = None,
    stats_excluded: bool = False,
    subject_selected: Optional[bool] = None,
) -> FactValidity:
    """判断单条成绩事实（或无行占位）的有效性并输出屏蔽后的可读指标值。

    保留原 fact 列值不动；当缺考（score=None）或原始分非法时，所有衍生指标
    （grade_score / grade_percentile / xueji_rank / grade_rank / year_rank）
    均返回 None，并在 masked_fields 列出被屏蔽的残留字段名。

    选考科「未选」裁决原则：
    - 仅当存在可靠选科依据（subject_selected=False，或行带显式未选标记）时
      判定为 status="not_selected" 且扣减应考分母；
    - 已知已选（subject_selected=True）但无成绩行 → status="unimported"，
      仍计入应考分母；
    - 高二/三选考科无行且缺少可靠选科依据（subject_selected=None）→ 不得凭
      「同场其他科有成绩」推断未选，标 status="unimported" 且
      selection_unconfirmed=True，由汇总层将应考数标为「待核对」。"""
    del has_other_actual_in_exam  # 保留参数签名兼容，不再凭同场他科有分推断未选
    if stats_excluded:
        return FactValidity(
            status=STATUS_STATS_EXCLUDED,
            is_valid=False,
            is_real_zero=False,
            is_absent=False,
            counts_in_expected=False,
            score=None,
            grade_score=None,
            grade_percentile=None,
            xueji_rank=None,
            grade_rank=None,
            year_rank=None,
            exclusion_reason=STATUS_STATS_EXCLUDED,
            missing_metrics=(),
            masked_fields=(),
            invalid_fields=(),
            selection_unconfirmed=False,
        )

    if _has_explicit_not_selected_marker(fact):
        masked = tuple(
            field_name
            for field_name in ("grade_score", "grade_percentile", "xueji_rank", "grade_rank")
            if _get_field(fact, field_name) is not None
        )
        return FactValidity(
            status=STATUS_NOT_SELECTED,
            is_valid=False,
            is_real_zero=False,
            is_absent=False,
            counts_in_expected=False,
            score=None,
            grade_score=None,
            grade_percentile=None,
            xueji_rank=None,
            grade_rank=None,
            year_rank=None,
            exclusion_reason=STATUS_NOT_SELECTED,
            missing_metrics=(),
            masked_fields=masked,
            invalid_fields=(),
            selection_unconfirmed=False,
        )

    if fact is None:
        if subject_selected is False:
            return FactValidity(
                status=STATUS_NOT_SELECTED,
                is_valid=False,
                is_real_zero=False,
                is_absent=False,
                counts_in_expected=False,
                score=None,
                grade_score=None,
                grade_percentile=None,
                xueji_rank=None,
                grade_rank=None,
                year_rank=None,
                exclusion_reason=STATUS_NOT_SELECTED,
                missing_metrics=(),
                masked_fields=(),
                invalid_fields=(),
                selection_unconfirmed=False,
            )
        is_unconfirmed_elective = (
            subject_selected is None
            and total_type is None
            and grade in (2, 3)
            and subject in _ELECTIVE_SET
        )
        return FactValidity(
            status=STATUS_UNIMPORTED,
            is_valid=False,
            is_real_zero=False,
            is_absent=False,
            counts_in_expected=not is_unconfirmed_elective,
            score=None,
            grade_score=None,
            grade_percentile=None,
            xueji_rank=None,
            grade_rank=None,
            year_rank=None,
            exclusion_reason="selection_unconfirmed" if is_unconfirmed_elective else STATUS_UNIMPORTED,
            missing_metrics=(),
            masked_fields=(),
            invalid_fields=(),
            selection_unconfirmed=is_unconfirmed_elective,
        )

    raw_score_val = _get_field(fact, "score", "raw_score", "total_score")
    raw_gs = _get_field(fact, "grade_score")
    raw_pct = _get_field(fact, "grade_percentile")
    raw_xr = _get_field(fact, "xueji_rank")
    raw_gr = _get_field(fact, "grade_rank")

    clean_score, score_err = sanitize_raw_score(raw_score_val)
    if clean_score is None:
        masked: List[str] = []
        for field_name, raw_val in (
            ("grade_score", raw_gs),
            ("grade_percentile", raw_pct),
            ("xueji_rank", raw_xr),
            ("grade_rank", raw_gr),
        ):
            if raw_val is not None:
                masked.append(field_name)
        if score_err is not None:
            return FactValidity(
                status=STATUS_INVALID_SCORE,
                is_valid=False,
                is_real_zero=False,
                is_absent=False,
                counts_in_expected=True,
                score=None,
                grade_score=None,
                grade_percentile=None,
                xueji_rank=None,
                grade_rank=None,
                year_rank=None,
                exclusion_reason=STATUS_INVALID_SCORE,
                missing_metrics=(),
                masked_fields=tuple(masked),
                invalid_fields=("score",),
            )
        return FactValidity(
            status=STATUS_ABSENT,
            is_valid=False,
            is_real_zero=False,
            is_absent=True,
            counts_in_expected=True,
            score=None,
            grade_score=None,
            grade_percentile=None,
            xueji_rank=None,
            grade_rank=None,
            year_rank=None,
            exclusion_reason=STATUS_ABSENT,
            missing_metrics=(),
            masked_fields=tuple(masked),
            invalid_fields=(),
        )

    from app.analysis.definitions import resolve_year_rank

    clean_gs, gs_err = sanitize_grade_score(raw_gs)
    clean_pct, pct_err = sanitize_percentile(raw_pct)
    clean_xr, xr_err = sanitize_rank(raw_xr)
    clean_gr, gr_err = sanitize_rank(raw_gr)
    year_rank = resolve_year_rank(clean_xr, clean_gr, xueji)

    invalid_fields: List[str] = []
    if gs_err is not None:
        invalid_fields.append("grade_score")
    if pct_err is not None:
        invalid_fields.append("grade_percentile")
    if xr_err is not None:
        invalid_fields.append("xueji_rank")
    if gr_err is not None:
        invalid_fields.append("grade_rank")

    missing_metrics: List[str] = []
    if clean_pct is None:
        missing_metrics.append("grade_percentile")
    if year_rank is None:
        missing_metrics.append("year_rank")
    if clean_gs is None:
        missing_metrics.append("grade_score")

    return FactValidity(
        status=STATUS_VALID,
        is_valid=True,
        is_real_zero=(clean_score == 0.0),
        is_absent=False,
        counts_in_expected=True,
        score=clean_score,
        grade_score=clean_gs,
        grade_percentile=clean_pct,
        xueji_rank=clean_xr,
        grade_rank=clean_gr,
        year_rank=year_rank,
        exclusion_reason=None,
        missing_metrics=tuple(missing_metrics),
        masked_fields=(),
        invalid_fields=tuple(invalid_fields),
    )


def evaluate_metric_validity(
    fact: Any,
    metric_kind: str,
    *,
    xueji: Optional[int] = None,
    has_other_actual_in_exam: bool = False,
    grade: Optional[int] = None,
    subject: Optional[str] = None,
    total_type: Optional[str] = None,
    stats_excluded: bool = False,
    subject_selected: Optional[bool] = None,
) -> Tuple[Optional[float], Optional[str], FactValidity]:
    """按目标指标口径返回 (有效指标值, 不可用原因, FactValidity)。

    metric_kind 支持：
    - "raw_score"：有效原始分/总分（含真实 0 分）；
    - "total_rank"：有效学籍/年级名次（resolve_year_rank，非实考屏蔽）；
    - "subject_percentile"：有效归一化年级前百分位（0–1，非实考/越界屏蔽）；
    - "subject_grade_score"：有效等级分（非实考/越界屏蔽）。"""
    fv = evaluate_fact_validity(
        fact,
        xueji=xueji,
        has_other_actual_in_exam=has_other_actual_in_exam,
        grade=grade,
        subject=subject,
        total_type=total_type,
        stats_excluded=stats_excluded,
        subject_selected=subject_selected,
    )
    if not fv.is_valid:
        return None, fv.exclusion_reason, fv
    if metric_kind == "raw_score":
        return fv.score, None, fv
    if metric_kind == "total_rank":
        if fv.year_rank is None:
            return None, METRIC_MISSING, fv
        return float(fv.year_rank), None, fv
    if metric_kind == "subject_percentile":
        if fv.grade_percentile is None:
            return None, METRIC_MISSING, fv
        return fv.grade_percentile, None, fv
    if metric_kind == "subject_grade_score":
        if fv.grade_score is None:
            return None, METRIC_MISSING, fv
        return fv.grade_score, None, fv
    raise ValueError(f"unsupported metric_kind: {metric_kind}")


# ────────────────────────── 导入预览矛盾字段检测 ──────────────────────────


def _format_raw_metric_value(field: str, value: Any) -> str:
    if field == "grade_percentile" and isinstance(value, (int, float)) and not isinstance(value, bool):
        if math.isfinite(value) and 0 <= value <= 1:
            return f"{round(value * 100, 2):g}%"
        return str(value)
    return str(value)


def inspect_import_row_contradictions(
    rows: Sequence[dict],
    *,
    subject_fallback: Optional[str] = None,
    existing_scores: Optional[Dict[str, Optional[float]]] = None,
    operation: str = "initial",
) -> Tuple[List[dict], List[str]]:
    """检测导入预览行中的矛盾与无效字段（不修改原始行值，保留来源语义）。

    检测项：
    1. 缺考行附带残留指标（score 为空但含 grade_score/grade_percentile/xueji_rank/grade_rank；
       supplement 模式下若目标库内已有有效原始分则属于正常补录、不报错，但目标库内为缺考仍告警）；
    2. 无效原始分（负分/非有限数）；
    3. 无效年级百分位（<0 或 >100 或非有限数）；
    4. 无效排名（<=0 或非整数）；
    5. 无效等级分（<0 或 >100 或非有限数）。

    返回 (结构化矛盾列表, 人读告警字符串列表)。"""
    contradictions: List[dict] = []
    absent_residual_examples: List[str] = []
    invalid_examples: Dict[str, List[str]] = {}

    for row in rows:
        alias = row.get("alias") or row.get("student_id") or ""
        name = row.get("name") or alias or "未知学生"
        target_label = row.get("total_type") or row.get("subject") or subject_fallback or "成绩"
        raw_score = row.get("score") if "score" in row else row.get("raw_score")

        # 补录模式下以目标库内原始分为准判断是否为缺考对象
        effective_base_score = raw_score
        if operation == "supplement" and raw_score is None and existing_scores is not None:
            if alias in existing_scores:
                effective_base_score = existing_scores[alias]
            else:
                # 补录找不到已有行会在其他校验报错，此处不再重复按缺考误报
                effective_base_score = 0.0

        clean_score, score_err = sanitize_raw_score(raw_score)
        if score_err is not None:
            contradictions.append(
                {
                    "alias": alias,
                    "name": name,
                    "subject": target_label,
                    "kind": "invalid_raw_score",
                    "field": "score",
                    "value": raw_score,
                    "message": f"{name}·{target_label} 原始分无效（{raw_score}），读取与统计时将屏蔽",
                }
            )
            invalid_examples.setdefault("score", []).append(f"{name}·{target_label}({raw_score})")

        residual_fields = []
        for field_name in ("grade_score", "grade_percentile", "xueji_rank", "grade_rank"):
            val = row.get(field_name)
            if val is None:
                continue
            if field_name == "grade_percentile":
                _, err = sanitize_percentile(val)
            elif field_name == "grade_score":
                _, err = sanitize_grade_score(val)
            else:
                _, err = sanitize_rank(val)
            if err is not None:
                contradictions.append(
                    {
                        "alias": alias,
                        "name": name,
                        "subject": target_label,
                        "kind": err,
                        "field": field_name,
                        "value": val,
                        "message": f"{name}·{target_label} {_FIELD_LABELS[field_name]}无效（{val}），读取与统计时将屏蔽",
                    }
                )
                invalid_examples.setdefault(field_name, []).append(f"{name}·{target_label}({val})")
            if effective_base_score is None or score_err is not None:
                residual_fields.append((field_name, val))

        if residual_fields:
            desc = "、".join(
                f"{_FIELD_LABELS[f]}={_format_raw_metric_value(f, v)}"
                for f, v in residual_fields
            )
            contradictions.append(
                {
                    "alias": alias,
                    "name": name,
                    "subject": target_label,
                    "kind": "absent_with_residual_metrics",
                    "fields": [f for f, _ in residual_fields],
                    "values": {f: v for f, v in residual_fields},
                    "message": f"{name}·{target_label} 原始分为空（缺考）却附带 {desc}；导入保留原值，统计与预警读取时将自动屏蔽",
                }
            )
            absent_residual_examples.append(f"{name}·{target_label}({desc})")

    warnings: List[str] = []
    if absent_residual_examples:
        sample = "、".join(absent_residual_examples[:3])
        suffix = " 等" if len(absent_residual_examples) > 3 else ""
        warnings.append(
            f"矛盾字段提示（缺考残留指标）：{len(absent_residual_examples)} 行原始分为空但附带排名/百分位/等级分"
            f"（如 {sample}{suffix}）；导入保留原始值，统计、分布与预警读取时将自动屏蔽残留值"
        )
    for field_name, items in invalid_examples.items():
        sample = "、".join(items[:3])
        suffix = " 等" if len(items) > 3 else ""
        warnings.append(
            f"矛盾字段提示（无效{_FIELD_LABELS[field_name]}）：{len(items)} 行取值非法"
            f"（如 {sample}{suffix}）；导入保留原始值，统计与预警读取时将自动屏蔽"
        )
    return contradictions, warnings


# ────────────────────────── 覆盖数与分母汇总 ──────────────────────────


def build_coverage_summary(
    validities: Iterable[FactValidity],
    *,
    metric_kind: Optional[str] = None,
    expected_status: str = EXPECTED_STATUS_CONFIRMED,
    expected_note: Optional[str] = None,
    other_grade_excluded_count: int = 0,
    taught_total_count: Optional[int] = None,
    scope_kind: str = "metric",
    scope_label: Optional[str] = None,
    unit: str = "人",
) -> dict:
    """从逐人 FactValidity 集合装配统一的覆盖数与排除原因摘要。"""
    items = list(validities)
    actual_count = 0
    real_zero_count = 0
    absent_count = 0
    not_selected_count = 0
    unimported_count = 0
    stats_excluded_count = 0
    invalid_score_count = 0
    metric_missing_count = 0
    masked_residual_count = 0
    selection_unconfirmed_count = 0
    expected_in_scope = 0

    for fv in items:
        if fv.counts_in_expected:
            expected_in_scope += 1
        if fv.masked_fields:
            masked_residual_count += 1
        if fv.selection_unconfirmed:
            selection_unconfirmed_count += 1
        if fv.status == STATUS_VALID:
            actual_count += 1
            if fv.is_real_zero:
                real_zero_count += 1
            if metric_kind == "total_rank" and fv.year_rank is None:
                metric_missing_count += 1
            elif metric_kind == "subject_percentile" and fv.grade_percentile is None:
                metric_missing_count += 1
            elif metric_kind == "subject_grade_score" and fv.grade_score is None:
                metric_missing_count += 1
        elif fv.status == STATUS_ABSENT:
            absent_count += 1
        elif fv.status == STATUS_NOT_SELECTED:
            not_selected_count += 1
        elif fv.status == STATUS_UNIMPORTED:
            unimported_count += 1
        elif fv.status == STATUS_STATS_EXCLUDED:
            stats_excluded_count += 1
        elif fv.status == STATUS_INVALID_SCORE:
            invalid_score_count += 1

    notes: List[str] = [expected_note] if expected_note else []
    final_expected_status = expected_status
    if selection_unconfirmed_count > 0:
        final_expected_status = EXPECTED_STATUS_NEEDS_CHECK
        subj_desc = f"「{scope_label}」" if scope_label else ""
        notes.append(
            f"高二/三选考科{subj_desc}缺少可靠选科名单或明确未选标记，无记录的 {selection_unconfirmed_count} 人无法区分未选与漏导，应考人数待核对"
        )

    excluded_reasons: Dict[str, int] = {}
    for reason, count in (
        (STATUS_ABSENT, absent_count),
        (STATUS_NOT_SELECTED, not_selected_count),
        (STATUS_UNIMPORTED, unimported_count),
        ("selection_unconfirmed", selection_unconfirmed_count),
        (STATUS_STATS_EXCLUDED, stats_excluded_count),
        (STATUS_INVALID_SCORE, invalid_score_count),
        (METRIC_MISSING, metric_missing_count),
    ):
        if count > 0:
            excluded_reasons[reason] = count

    expected_count: Optional[int] = (
        expected_in_scope if final_expected_status == EXPECTED_STATUS_CONFIRMED else None
    )
    return {
        "scope_kind": scope_kind,
        "scope_label": scope_label,
        "unit": unit,
        "expected_count": expected_count,
        "expected_status": final_expected_status,
        "expected_note": "；".join(dict.fromkeys(notes)) if notes else None,
        "actual_count": actual_count,
        "real_zero_count": real_zero_count,
        "absent_count": absent_count,
        "partial_absent_count": 0,
        "partial_unimported_count": 0,
        "not_selected_count": not_selected_count,
        "unimported_count": unimported_count,
        "stats_excluded_count": stats_excluded_count,
        "invalid_score_count": invalid_score_count,
        "metric_missing_count": metric_missing_count,
        "masked_residual_count": masked_residual_count,
        "distinct_actual_count": None,
        "excluded_reasons": excluded_reasons,
        "other_grade_excluded_count": other_grade_excluded_count,
        "taught_total_count": taught_total_count,
    }


def build_exam_overall_coverage(
    scope: "ExamApplicableScope",
    member_ids: Sequence[int],
    subject_avails: Dict[str, "ExamAvailability"],
    total_avails: Dict[str, "ExamAvailability"],
    *,
    stats_excluded_ids: Optional[Collection[int]] = None,
) -> dict:
    """整场考试按人汇总的覆盖摘要（与科目顺序完全无关）：

    - 至少一科（或任一总分口径）实考有效的学生计入 actual_count，绝不算整场缺考；
    - 在已实考学生中，若存在至少一科/总分缺考 → 单独计 partial_absent_count；
      若存在至少一科/总分非选考未导入 → 单独计 partial_unimported_count；
    - 零有效成绩且存在至少一科/总分缺考行 → 计全场缺考 absent_count；
    - 零有效成绩且仅有非法原始分 → 计 invalid_score_count；
    - 零有效成绩且全科无导入行 → 计 unimported_count（若整场仅有未确认选科的选考科，
      应考人数标待核对）。"""
    excluded_set = set(stats_excluded_ids or ())
    all_avails = [*subject_avails.values(), *total_avails.values()]
    expected_in_scope = 0
    actual_count = 0
    real_zero_count = 0
    absent_count = 0
    partial_absent_count = 0
    partial_unimported_count = 0
    unimported_count = 0
    stats_excluded_count = 0
    invalid_score_count = 0
    whole_selection_unconfirmed = 0

    for pid in member_ids:
        if pid in excluded_set:
            stats_excluded_count += 1
            continue
        fvs = [a.by_person[pid] for a in all_avails if pid in a.by_person]
        actual_fvs = [fv for fv in fvs if fv.is_valid]
        absent_fvs = [fv for fv in fvs if fv.status == STATUS_ABSENT]
        invalid_fvs = [fv for fv in fvs if fv.status == STATUS_INVALID_SCORE]
        # 仅将明确的未导入（不含未确认选科的高二/三选考科）记为部分缺项
        confirmed_unimported_fvs = [
            fv for fv in fvs if fv.status == STATUS_UNIMPORTED and not fv.selection_unconfirmed
        ]
        if actual_fvs:
            expected_in_scope += 1
            actual_count += 1
            if any(fv.is_real_zero for fv in actual_fvs):
                real_zero_count += 1
            if absent_fvs:
                partial_absent_count += 1
            if confirmed_unimported_fvs:
                partial_unimported_count += 1
        elif absent_fvs:
            expected_in_scope += 1
            absent_count += 1
        elif invalid_fvs:
            expected_in_scope += 1
            invalid_score_count += 1
        else:
            unimported_count += 1
            if fvs and all(fv.selection_unconfirmed for fv in fvs):
                whole_selection_unconfirmed += 1
            else:
                expected_in_scope += 1

    total_masked = sum(a.coverage.get("masked_residual_count", 0) for a in all_avails)
    notes: List[str] = [scope.expected_note] if scope.expected_note else []
    final_expected_status = scope.expected_status
    if whole_selection_unconfirmed > 0:
        final_expected_status = EXPECTED_STATUS_NEEDS_CHECK
        notes.append(
            f"整场仅含高二/三选考科且缺少可靠选科名单，无记录的 {whole_selection_unconfirmed} 人无法区分未选与漏导，应考人数待核对"
        )

    excluded_reasons: Dict[str, int] = {}
    for reason, count in (
        (STATUS_ABSENT, absent_count),
        ("partial_absent", partial_absent_count),
        ("partial_unimported", partial_unimported_count),
        (STATUS_UNIMPORTED, unimported_count),
        ("selection_unconfirmed", whole_selection_unconfirmed),
        (STATUS_STATS_EXCLUDED, stats_excluded_count),
        (STATUS_INVALID_SCORE, invalid_score_count),
    ):
        if count > 0:
            excluded_reasons[reason] = count

    expected_count: Optional[int] = (
        expected_in_scope if final_expected_status == EXPECTED_STATUS_CONFIRMED else None
    )
    return {
        "scope_kind": "exam",
        "scope_label": "整场（按人汇总）",
        "unit": "人",
        "expected_count": expected_count,
        "expected_status": final_expected_status,
        "expected_note": "；".join(dict.fromkeys(notes)) if notes else None,
        "actual_count": actual_count,
        "real_zero_count": real_zero_count,
        "absent_count": absent_count,
        "partial_absent_count": partial_absent_count,
        "partial_unimported_count": partial_unimported_count,
        "not_selected_count": 0,
        "unimported_count": unimported_count,
        "stats_excluded_count": stats_excluded_count,
        "invalid_score_count": invalid_score_count,
        "metric_missing_count": 0,
        "masked_residual_count": total_masked,
        "distinct_actual_count": None,
        "excluded_reasons": excluded_reasons,
        "other_grade_excluded_count": scope.other_grade_excluded_count,
        "taught_total_count": scope.taught_total_count,
    }


def merge_coverage_summaries(
    summaries: Sequence[dict],
    *,
    distinct_actual_count: Optional[int] = None,
    scope_label: Optional[str] = None,
) -> dict:
    """多场考试（如排名频次）的覆盖数合并摘要：累计指标明确以「人次」计，
    并可附 distinct_actual_count（去重实考人数）。"""
    if not summaries:
        return build_coverage_summary((), scope_kind="multi_exam", scope_label=scope_label, unit="人次")
    any_needs_check = any(s.get("expected_status") == EXPECTED_STATUS_NEEDS_CHECK for s in summaries)
    notes = [s["expected_note"] for s in summaries if s.get("expected_note")]
    expected_total = (
        None
        if any_needs_check or any(s.get("expected_count") is None for s in summaries)
        else sum(int(s["expected_count"]) for s in summaries)
    )
    excluded: Dict[str, int] = {}
    for s in summaries:
        for k, v in (s.get("excluded_reasons") or {}).items():
            if v:
                excluded[k] = excluded.get(k, 0) + int(v)
    return {
        "scope_kind": "multi_exam",
        "scope_label": scope_label,
        "unit": "人次",
        "expected_count": expected_total,
        "expected_status": EXPECTED_STATUS_NEEDS_CHECK if any_needs_check else EXPECTED_STATUS_CONFIRMED,
        "expected_note": "；".join(dict.fromkeys(notes)) if notes else None,
        "actual_count": sum(int(s.get("actual_count", 0)) for s in summaries),
        "real_zero_count": sum(int(s.get("real_zero_count", 0)) for s in summaries),
        "absent_count": sum(int(s.get("absent_count", 0)) for s in summaries),
        "partial_absent_count": sum(int(s.get("partial_absent_count", 0)) for s in summaries),
        "partial_unimported_count": sum(int(s.get("partial_unimported_count", 0)) for s in summaries),
        "not_selected_count": sum(int(s.get("not_selected_count", 0)) for s in summaries),
        "unimported_count": sum(int(s.get("unimported_count", 0)) for s in summaries),
        "stats_excluded_count": sum(int(s.get("stats_excluded_count", 0)) for s in summaries),
        "invalid_score_count": sum(int(s.get("invalid_score_count", 0)) for s in summaries),
        "metric_missing_count": sum(int(s.get("metric_missing_count", 0)) for s in summaries),
        "masked_residual_count": sum(int(s.get("masked_residual_count", 0)) for s in summaries),
        "distinct_actual_count": distinct_actual_count,
        "excluded_reasons": excluded,
        "other_grade_excluded_count": sum(int(s.get("other_grade_excluded_count", 0)) for s in summaries),
        "taught_total_count": (
            sum(int(s["taught_total_count"]) for s in summaries)
            if all(s.get("taught_total_count") is not None for s in summaries)
            else None
        ),
    }


# ────────────────────────── DB 级公共可用性接口 ──────────────────────────


@dataclass(frozen=True)
class ExamApplicableScope:
    """单场考试在当前权限范围内的适用班级、考试时点成员与去重可读事实。"""

    exam_key: str
    exam_label: str
    exam_grade: Optional[int]
    exam_dates: Tuple[date, ...]
    membership_basis: str
    applicable_class_ids: Tuple[int, ...]
    other_grade_class_ids: Tuple[int, ...]
    unknown_grade_class_ids: Tuple[int, ...]
    applicable_member_ids: Tuple[int, ...]
    taught_total_count: Optional[int]
    other_grade_excluded_count: int
    expected_status: str
    expected_note: Optional[str]
    entries: Tuple[Any, ...]


@dataclass(frozen=True)
class ExamAvailability:
    """按考试 × 学科（或总分口径） × 学生的可用性判定结果。"""

    scope: ExamApplicableScope
    subject: Optional[str]
    total_type: Optional[str]
    metric_kind: str
    by_person: Dict[int, FactValidity]
    metric_values: Dict[int, Optional[float]]
    entries_by_person: Dict[int, Any]
    coverage: dict


def _event_grade_from_selector_and_facts(
    db: Session,
    ctx: WorkspaceContext,
    exam_selector: str,
    facts: Sequence[Any],
    teaching_exam_id: Optional[int] = None,
) -> Tuple[Optional[int], bool]:
    """解析考试明确年级，返回 (grade | None, conflict)。
    优先级：规范根事件 grade / TeachingExamScope grade / 参与教学班一致年级。"""
    from app.api import exam_events as events
    from app.db.workspace_models import TeachingExamScope, WorkspaceExamEvent

    grades: set = set()
    if exam_selector and exam_selector.startswith("event:"):
        try:
            root_id = events.canonical_id(db, int(exam_selector[6:]))
            ev = db.get(WorkspaceExamEvent, root_id)
            if ev is not None and ev.grade in (1, 2, 3):
                grades.add(int(ev.grade))
        except Exception:
            pass
    for fact in facts:
        if fact.exam_event_id:
            ev = db.get(WorkspaceExamEvent, events.canonical_id(db, fact.exam_event_id))
            if ev is not None and ev.grade in (1, 2, 3):
                grades.add(int(ev.grade))
        if fact.teaching_exam_id:
            te = db.get(TeachingExamScope, fact.teaching_exam_id)
            if te is not None and te.grade in (1, 2, 3):
                grades.add(int(te.grade))
    if teaching_exam_id is not None:
        te = db.get(TeachingExamScope, teaching_exam_id)
        if te is not None and te.grade in (1, 2, 3):
            grades.add(int(te.grade))
    elif ctx.mode == "teaching" and not grades:
        # 仅当无事件/无事实年级时，查本学年同学科 TeachingExamScope
        te_query = events.filter_exam(
            db.query(TeachingExamScope).filter(
                TeachingExamScope.academic_year_id == ctx.academic_year_id,
                TeachingExamScope.subject == ctx.subject,
            ),
            db,
            TeachingExamScope,
            exam_selector,
        )
        for te in te_query.all():
            if te.grade in (1, 2, 3):
                grades.add(int(te.grade))
    if len(grades) > 1:
        return None, True
    return (next(iter(grades)) if grades else None), False


def _members_for_dates(
    db: Session, mode: str, class_ids: Sequence[int], dates: Sequence[date]
) -> Tuple[List[int], Dict[date, set]]:
    if not class_ids or not dates:
        return [], {}
    by_date: Dict[date, set] = {}
    all_ids: set = set()
    for d in sorted(set(dates)):
        ids = set(q_members_at(db, mode, class_ids, d))
        by_date[d] = ids
        all_ids.update(ids)
    return sorted(all_ids), by_date


def q_members_at(db: Session, mode: str, class_ids: Sequence[int], at_date: date) -> List[int]:
    from app.api import _queries as q

    return q.members_at(db, mode, class_ids, at_date)


def resolve_exam_applicable_scope(
    db: Session,
    ctx: WorkspaceContext,
    exam_selector: str,
    *,
    class_ids: Optional[Sequence[int]] = None,
    teaching_exam_id: Optional[int] = None,
) -> ExamApplicableScope:
    """沿用 exam_event_id、根事件去重和 readable_facts 权限，解析单场考试的
    适用班级、考试时点应考成员、排除原因与去重可读事实。

    - homeroom：当前绑定行政班 + 考试时点成员；
    - teaching：按考试适用年级过滤任教教学班，其他年级不计入应考；
      若存在未设置年级的教学班或考试日期/年级未知导致无法确认应考人数，
      标 expected_status="needs_check"（待核对）。"""
    from app.api import _queries as q
    from app.api import exam_events as events
    from app.db.workspace_models import AdministrativeClass, ScoreFact, TeachingClass, TeachingExamScope

    scope_class_ids = list(class_ids) if class_ids is not None else list(ctx.class_ids)
    canonical_sel = events.resolve_stable_exam_key(
        db, ctx, exam_selector, class_ids=scope_class_ids
    )
    label = q.exam_label(db, canonical_sel)

    # 收集当前授权范围内本场考试的本域事实（用于确定真实考试日期与参与班级）
    own_query = q.filter_exam(
        db.query(ScoreFact).filter(
            ScoreFact.data_domain == ctx.mode,
            ScoreFact.academic_year_id == ctx.academic_year_id,
        ),
        db,
        ScoreFact,
        canonical_sel,
    )
    if scope_class_ids:
        own_query = own_query.filter(ScoreFact.class_ref_id.in_(scope_class_ids))
    if ctx.mode == "teaching":
        own_query = own_query.filter(
            ScoreFact.subject == ctx.subject,
            ScoreFact.total_type.is_(None),
        )
    own_facts = own_query.all()

    exam_dates = sorted({f.exam_date for f in own_facts if f.exam_date is not None})
    if not exam_dates and ctx.mode == "teaching":
        te_rows = events.filter_exam(
            db.query(TeachingExamScope).filter(
                TeachingExamScope.academic_year_id == ctx.academic_year_id,
                TeachingExamScope.subject == ctx.subject,
            ),
            db,
            TeachingExamScope,
            canonical_sel,
        ).all()
        exam_dates = sorted({r.exam_date for r in te_rows if r.exam_date is not None})
    if not exam_dates:
        fallback_date = q.exam_date_for(db, ctx, canonical_sel)
        if fallback_date is not None:
            exam_dates = [fallback_date]

    # 考试维度端点按 F08 契约恒标 membership_basis="exam"；日期未知时通过
    # expected_status="needs_check" 显式标注应考人数待核对，不改变 F08 元数据口径。
    membership_basis = "exam"
    expected_status = EXPECTED_STATUS_CONFIRMED
    expected_notes: List[str] = []

    if ctx.mode == "homeroom":
        admin_cls = db.get(AdministrativeClass, scope_class_ids[0]) if scope_class_ids else None
        event_grade, _ = _event_grade_from_selector_and_facts(db, ctx, canonical_sel, own_facts)
        exam_grade = event_grade if event_grade in (1, 2, 3) else (int(admin_cls.grade) if admin_cls else None)
        if exam_dates:
            member_ids, members_by_date = _members_for_dates(db, "homeroom", scope_class_ids, exam_dates)
        else:
            member_ids = list(ctx.member_person_ids)
            members_by_date = {}
            expected_status = EXPECTED_STATUS_NEEDS_CHECK
            expected_notes.append("考试日期未知，无法确认考试时点名册，应考人数待核对")

        entries = q.readable_facts(
            db, ctx, canonical_sel, member_ids=member_ids, class_ids=scope_class_ids
        )
        if len(exam_dates) > 1 and members_by_date:
            # 多日归并事件：每条事实逐日校验当日在册，防考后入班串入
            fallback_set = set(member_ids)
            entries = [
                e
                for e in entries
                if e.person_id in members_by_date.get(e.fact.exam_date, fallback_set)
            ]
        return ExamApplicableScope(
            exam_key=canonical_sel,
            exam_label=label,
            exam_grade=exam_grade,
            exam_dates=tuple(exam_dates),
            membership_basis=membership_basis,
            applicable_class_ids=tuple(scope_class_ids),
            other_grade_class_ids=(),
            unknown_grade_class_ids=(),
            applicable_member_ids=tuple(member_ids),
            taught_total_count=None,
            other_grade_excluded_count=0,
            expected_status=expected_status,
            expected_note="；".join(expected_notes) if expected_notes else None,
            entries=tuple(entries),
        )

    # ── teaching 模式：按考试年级 + 考试时点成员 + 任教学科确定适用班级 ──
    tcs = {
        tc.id: tc
        for tc in db.query(TeachingClass).filter(TeachingClass.id.in_(scope_class_ids)).all()
    } if scope_class_ids else {}
    participating_class_ids = {f.class_ref_id for f in own_facts if f.class_ref_id in tcs}

    exam_grade, grade_conflict = _event_grade_from_selector_and_facts(
        db, ctx, canonical_sel, own_facts, teaching_exam_id=teaching_exam_id
    )
    if exam_grade is None and not grade_conflict and participating_class_ids:
        part_grades = {
            int(tcs[cid].grade)
            for cid in participating_class_ids
            if tcs[cid].grade in (1, 2, 3)
        }
        if len(part_grades) == 1:
            exam_grade = next(iter(part_grades))
        elif len(part_grades) > 1:
            grade_conflict = True

    applicable_cids: List[int] = []
    other_grade_cids: List[int] = []
    unknown_grade_cids: List[int] = []

    if grade_conflict:
        applicable_cids = list(scope_class_ids)
        expected_status = EXPECTED_STATUS_NEEDS_CHECK
        expected_notes.append("本场考试关联了多个年级，适用范围与应考人数待核对")
    elif exam_grade in (1, 2, 3):
        for cid in scope_class_ids:
            tc = tcs.get(cid)
            if tc is None:
                continue
            if tc.grade == exam_grade:
                applicable_cids.append(cid)
            elif tc.grade in (1, 2, 3):
                other_grade_cids.append(cid)
            else:
                # 教学班未设置年级：若已有本场成绩行则纳入并标待核对；若无行不冒充缺考，标待核对
                unknown_grade_cids.append(cid)
                if cid in participating_class_ids or len(scope_class_ids) == 1:
                    applicable_cids.append(cid)
        if unknown_grade_cids:
            # 仅当未标年级的班确实有成员时才影响应考数核对
            unk_members = (
                _members_for_dates(db, "teaching", unknown_grade_cids, exam_dates)[0]
                if exam_dates
                else q.members_at(db, "teaching", unknown_grade_cids, ctx.as_of)
            )
            if unk_members:
                expected_status = EXPECTED_STATUS_NEEDS_CHECK
                labels = "、".join(tcs[cid].label for cid in unknown_grade_cids if cid in tcs)
                expected_notes.append(f"教学班「{labels}」未设置年级，无法确认是否适用本场考试，应考人数待核对")
    else:
        # 考试年级未知（例如旧库无事件、无年级标签）：保留全部所选班兼容既有行为，
        # 当存在未导入班或尚无成绩时标「应考待核对」
        applicable_cids = list(scope_class_ids)
        unknown_grade_cids = [cid for cid in scope_class_ids if cid in tcs and tcs[cid].grade is None]
        non_empty_without_facts = []
        for cid in scope_class_ids:
            if cid in participating_class_ids:
                continue
            cid_members = (
                _members_for_dates(db, "teaching", [cid], exam_dates)[0]
                if exam_dates
                else q.members_at(db, "teaching", [cid], ctx.as_of)
            )
            if cid_members:
                non_empty_without_facts.append(cid)
        if not participating_class_ids or (len(scope_class_ids) > 1 and non_empty_without_facts):
            expected_status = EXPECTED_STATUS_NEEDS_CHECK
            expected_notes.append("本场考试及教学班未明确适用年级，未导入班级的应考人数待核对")

    if exam_dates:
        all_taught_members, _ = _members_for_dates(db, "teaching", scope_class_ids, exam_dates)
        member_ids, members_by_date = _members_for_dates(db, "teaching", applicable_cids, exam_dates)
    else:
        all_taught_members = (
            q.members_at(db, "teaching", scope_class_ids, ctx.as_of) if scope_class_ids else []
        )
        member_ids = (
            q.members_at(db, "teaching", applicable_cids, ctx.as_of) if applicable_cids else []
        )
        members_by_date = {}
        expected_status = EXPECTED_STATUS_NEEDS_CHECK
        expected_notes.append("考试日期未知，无法确认考试时点名册，应考人数待核对")

    other_grade_excluded_count = len(set(all_taught_members) - set(member_ids)) if other_grade_cids else 0
    if other_grade_cids and exam_dates:
        other_members, _ = _members_for_dates(db, "teaching", other_grade_cids, exam_dates)
        other_grade_excluded_count = len(set(other_members) - set(member_ids))
    elif other_grade_cids:
        other_members = q.members_at(db, "teaching", other_grade_cids, ctx.as_of)
        other_grade_excluded_count = len(set(other_members) - set(member_ids))

    entries = (
        q.readable_facts(
            db,
            ctx,
            canonical_sel,
            member_ids=member_ids,
            class_ids=applicable_cids,
            teaching_exam_id=teaching_exam_id,
        )
        if applicable_cids and member_ids
        else []
    )
    if len(exam_dates) > 1 and members_by_date:
        fallback_set = set(member_ids)
        entries = [
            e
            for e in entries
            if e.person_id in members_by_date.get(e.fact.exam_date, fallback_set)
        ]

    return ExamApplicableScope(
        exam_key=canonical_sel,
        exam_label=label,
        exam_grade=exam_grade,
        exam_dates=tuple(exam_dates),
        membership_basis=membership_basis,
        applicable_class_ids=tuple(applicable_cids),
        other_grade_class_ids=tuple(other_grade_cids),
        unknown_grade_class_ids=tuple(unknown_grade_cids),
        applicable_member_ids=tuple(member_ids),
        taught_total_count=len(all_taught_members),
        other_grade_excluded_count=other_grade_excluded_count,
        expected_status=expected_status,
        expected_note="；".join(dict.fromkeys(expected_notes)) if expected_notes else None,
        entries=tuple(entries),
    )


def evaluate_exam_availability(
    db: Session,
    ctx: WorkspaceContext,
    exam_selector: str,
    *,
    subject: Optional[str] = None,
    total_type: Optional[str] = None,
    metric_kind: str = "raw_score",
    class_ids: Optional[Sequence[int]] = None,
    stats_excluded_ids: Optional[Collection[int]] = None,
    selected_person_ids: Optional[Collection[int]] = None,
    not_selected_person_ids: Optional[Collection[int]] = None,
    teaching_exam_id: Optional[int] = None,
    scope: Optional[ExamApplicableScope] = None,
    xueji_map: Optional[Dict[int, Optional[int]]] = None,
) -> ExamAvailability:
    """按考试 × 学科（或总分口径） × 学生判断可用性的公共函数。

    供明细、分布、频次、区间、诊断与导出复用：
    - 保留底层 ScoreFact 原值不修改；
    - 屏蔽缺考残留值及非法原始分/排名/前百分比/等级分；
    - 选考科仅凭可靠选科名单（selected_person_ids / not_selected_person_ids）
      或明确未选标记确认「未选」，缺依据时标待核对；
    - 返回逐人 FactValidity、有效指标值与统一覆盖/排除原因摘要。"""
    from app.db.workspace_models import WsStudentIdentity

    resolved = scope or resolve_exam_applicable_scope(
        db,
        ctx,
        exam_selector,
        class_ids=class_ids,
        teaching_exam_id=teaching_exam_id,
    )
    if ctx.mode == "teaching":
        subject = ctx.subject
        total_type = None

    excluded_set = set(stats_excluded_ids or ())
    selected_set = set(selected_person_ids) if selected_person_ids is not None else None
    not_selected_set = set(not_selected_person_ids or ())
    if xueji_map is None:
        if resolved.applicable_member_ids:
            xueji_map = {
                row[0]: row[1]
                for row in db.query(WsStudentIdentity.id, WsStudentIdentity.xueji)
                .filter(WsStudentIdentity.id.in_(list(resolved.applicable_member_ids)))
                .all()
            }
        else:
            xueji_map = {}

    entries_by_person: Dict[int, Any] = {}
    for entry in resolved.entries:
        fact = entry.fact
        if total_type is not None:
            if fact.total_type == total_type:
                prev = entries_by_person.get(entry.person_id)
                if prev is None or fact.id > prev.fact.id:
                    entries_by_person[entry.person_id] = entry
        else:
            if fact.total_type is None and (subject is None or fact.subject == subject):
                prev = entries_by_person.get(entry.person_id)
                if prev is None or fact.id > prev.fact.id:
                    entries_by_person[entry.person_id] = entry

    by_person: Dict[int, FactValidity] = {}
    metric_values: Dict[int, Optional[float]] = {}
    for pid in resolved.applicable_member_ids:
        entry = entries_by_person.get(pid)
        fact = entry.fact if entry is not None else None
        if pid in not_selected_set:
            subj_selected: Optional[bool] = False
        elif selected_set is not None:
            subj_selected = pid in selected_set
        elif ctx.mode == "teaching":
            # 教学班名册即该学科可靠选课名单
            subj_selected = True
        else:
            subj_selected = None
        val, _reason, fv = evaluate_metric_validity(
            fact,
            metric_kind,
            xueji=xueji_map.get(pid),
            grade=resolved.exam_grade,
            subject=subject,
            total_type=total_type,
            stats_excluded=(pid in excluded_set),
            subject_selected=subj_selected,
        )
        by_person[pid] = fv
        metric_values[pid] = val

    scope_label = f"{total_type}总分" if total_type is not None else subject
    coverage = build_coverage_summary(
        by_person.values(),
        metric_kind=metric_kind,
        expected_status=resolved.expected_status,
        expected_note=resolved.expected_note,
        other_grade_excluded_count=resolved.other_grade_excluded_count,
        taught_total_count=resolved.taught_total_count,
        scope_kind="metric",
        scope_label=scope_label,
        unit="人",
    )
    return ExamAvailability(
        scope=resolved,
        subject=subject,
        total_type=total_type,
        metric_kind=metric_kind,
        by_person=by_person,
        metric_values=metric_values,
        entries_by_person=entries_by_person,
        coverage=coverage,
    )


def evaluate_student_exam_availability(
    db: Session,
    ctx: WorkspaceContext,
    exam_selector: str,
    person_id: int,
    *,
    subject: Optional[str] = None,
    total_type: Optional[str] = None,
    metric_kind: str = "raw_score",
    stats_excluded_ids: Optional[Collection[int]] = None,
    selected_person_ids: Optional[Collection[int]] = None,
    not_selected_person_ids: Optional[Collection[int]] = None,
) -> FactValidity:
    """按考试 × 学科 × 单个学生判断可用性的便捷公共入口。"""
    avail = evaluate_exam_availability(
        db,
        ctx,
        exam_selector,
        subject=subject,
        total_type=total_type,
        metric_kind=metric_kind,
        stats_excluded_ids=stats_excluded_ids,
        selected_person_ids=selected_person_ids,
        not_selected_person_ids=not_selected_person_ids,
    )
    if person_id in avail.by_person:
        return avail.by_person[person_id]
    if not_selected_person_ids is not None and person_id in not_selected_person_ids:
        subj_selected: Optional[bool] = False
    elif selected_person_ids is not None:
        subj_selected = person_id in selected_person_ids
    else:
        subj_selected = None
    return evaluate_fact_validity(
        None,
        grade=avail.scope.exam_grade,
        subject=subject,
        total_type=total_type,
        stats_excluded=(person_id in set(stats_excluded_ids or ())),
        subject_selected=subj_selected,
    )
