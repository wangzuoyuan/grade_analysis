"""A2 统一可比指标、可比标识、排名溯源与序列比较公共模块。

本模块为趋势折线、首页卡片、学生档案、变化分解前三科（changes.py）以及
后续历次矩阵（#8）与目标线（#11）提供唯一的可比性判定与比较函数：

1. 可比标识（comparable_key）：按学年、年级、学科、选科制度、参照群体、
   总分种类、指标与单位生成稳定标识；任一维度变化即视为换口径，断线并
   说明原因，不产生虚假变化。
2. 指标与分口纪律：
   - 高一全科与高二/三语数英支持年级前百分比（0–100，越小越靠前）；
   - 高二/三选科支持等级与等级分（40–70，A+–E）；
   - 原始分另列，绝不与等级分或前百分比混在同一序列；
   - 主三门、五门、九门、3+3、+3 总分各自独立，绝不混连或回退单科均分。
3. 排名溯源纪律：
   - 校/年级名次复用 definitions.resolve_year_rank，明确记录实际取值列
     （xueji_rank / grade_rank）、学籍回退规则、有效分母与同分规则；
   - 班内/范围内名次复用 definitions.min_ranks（同分同名次 1、2、2、4）；
   - +3 总分为选科等级分之和，无年级排名，缺失时留空，绝不从等级分反推名次。
4. 序列与变化纪律：
   - 缺指标或换口径必须断线并输出原因，且绝不跨缺口计算相邻变化；
   - 前百分比与等级分的变化前三科分榜计算，持平标「持平」，绝不写「下降」；
   - 前 34% 到前 41% 输出「后退 7 个百分点」（delta = +7.0 百分点）。
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

from app.analysis import definitions as defs

BASE_SUBJECTS = tuple(defs.BASE_SUBJECTS)
ELECTIVE_SUBJECTS = tuple(defs.ELECTIVE_SUBJECTS)
ALL_SUBJECTS = tuple(defs.ALL_SUBJECTS)

# 选考等级分 → 等级映射（与 app.ingest.teaching_platform.GRADE_LABELS 同源）
GRADE_SCORE_LABELS: Dict[int, str] = {
    70: "A+",
    67: "A",
    64: "B+",
    61: "B",
    58: "B-",
    55: "C+",
    52: "C",
    49: "C-",
    46: "D+",
    43: "D",
    40: "E",
}

# 无年级排名的总分口径（+3 为选科等级分之和，绝不从等级分反推名次）
RANKLESS_TOTAL_TYPES = frozenset({"+3"})

# 校名次取值列中文映射（不同列对应不同参照群体：学籍群体 vs 全年级群体）
RANK_COLUMN_LABELS: Dict[str, str] = {
    "xueji_rank": "学籍排名",
    "grade_rank": "年级排名",
}

# 同分同名次（min-rank）规则文案
TIE_RULE_MIN_RANK = "同分同名次（1、2、2、4）"
NO_GRADE_RANK_INFERENCE_NOTE = "不从等级分反推名次"

UNIT_META: Dict[str, Dict[str, Any]] = {
    "percent_rank": {"label": "年级前%", "suffix": "%", "smaller_is_better": True},
    "percentile": {"label": "年级前%", "suffix": "%", "smaller_is_better": True},
    "grade_score": {"label": "等级分", "suffix": "分", "smaller_is_better": False},
    "raw_score": {"label": "原始分", "suffix": "分", "smaller_is_better": False},
    "total_avg": {"label": "总分均分", "suffix": "分", "smaller_is_better": False},
    "total_score": {"label": "总分", "suffix": "分", "smaller_is_better": False},
    "rank": {"label": "名次", "suffix": "名", "smaller_is_better": True},
}

METRIC_DEFAULT_UNIT: Dict[str, str] = {
    "grade_percentile": "percent_rank",
    "subject_percentile_avg": "percent_rank",
    "grade_score": "grade_score",
    "subject_grade_avg": "grade_score",
    "raw_score": "raw_score",
    "subject_avg": "raw_score",
    "total_score": "total_score",
    "total_avg": "total_avg",
    "year_rank": "rank",
    "scope_rank": "rank",
}


def _clean_number(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num):
        return None
    return num


def format_number(value: float, digits: int = 1) -> str:
    """数值格式化：整数去 .0，小数保留指定位数并去尾随零。"""
    rounded = round(float(value), digits)
    if abs(rounded) < 10 ** (-(digits + 1)):
        rounded = 0.0
    if float(rounded).is_integer():
        return str(int(rounded))
    return f"{rounded:.{digits}f}".rstrip("0").rstrip(".")


def grade_label_of(grade_score: Any) -> Optional[str]:
    """等级分 → 等级（A+–E）；缺值或非标准分值返回 None，绝不推算名次。"""
    num = _clean_number(grade_score)
    if num is None:
        return None
    rounded = int(round(num))
    if abs(num - rounded) > 1e-6:
        return None
    return GRADE_SCORE_LABELS.get(rounded)


def selection_regime_of(
    grade: Optional[int],
    subject: Optional[str] = None,
    total_type: Optional[str] = None,
) -> str:
    """按年级、学科与总分种类判定选科制度标识。"""
    if total_type:
        return f"total:{total_type}"
    if grade == 1:
        return "grade1_all"
    if grade in (2, 3):
        if subject in BASE_SUBJECTS:
            return "senior_core"
        if subject in ELECTIVE_SUBJECTS:
            return "senior_elective"
        return "senior_subject"
    if subject in BASE_SUBJECTS:
        return "core_subject"
    if subject in ELECTIVE_SUBJECTS:
        return "elective_subject"
    return "general_subject"


def comparable_key(
    *,
    academic_year_id: Optional[int],
    grade: Optional[int],
    reference_group: str,
    metric: str,
    subject: Optional[str] = None,
    total_type: Optional[str] = None,
    selection_regime: Optional[str] = None,
    unit: Optional[str] = None,
) -> str:
    """生成跨场次/跨视图共享的可比标识字符串。"""
    regime = selection_regime or selection_regime_of(grade, subject, total_type)
    resolved_unit = unit or METRIC_DEFAULT_UNIT.get(metric, "raw_score")
    parts = (
        f"ay={academic_year_id if academic_year_id is not None else 'none'}",
        f"g={grade if grade is not None else 'unknown'}",
        f"regime={regime}",
        f"sub={subject or '-'}",
        f"total={total_type or '-'}",
        f"ref={reference_group or 'unspecified'}",
        f"metric={metric}",
        f"unit={resolved_unit}",
    )
    return "|".join(parts)


def parse_comparable_key(key: Optional[str]) -> Dict[str, str]:
    if not key:
        return {}
    parsed: Dict[str, str] = {}
    for segment in str(key).split("|"):
        if "=" in segment:
            k, v = segment.split("=", 1)
            parsed[k] = v
    return parsed


def explain_comparable_mismatch(
    from_key: Optional[str], to_key: Optional[str]
) -> Optional[str]:
    """比较两个可比标识；相同返回 None，不同返回具体断线/不可比原因。"""
    if not from_key or not to_key or from_key == to_key:
        return None
    a = parse_comparable_key(from_key)
    b = parse_comparable_key(to_key)
    reasons: List[str] = []
    if a.get("ay") != b.get("ay"):
        reasons.append("跨学年不连续比较")
    if a.get("g") != b.get("g"):
        reasons.append("年级变化")
    if a.get("total") != b.get("total"):
        reasons.append(f"总分种类不同（{a.get('total')} → {b.get('total')}）")
    if a.get("sub") != b.get("sub"):
        reasons.append(f"学科不同（{a.get('sub')} → {b.get('sub')}）")
    if a.get("regime") != b.get("regime"):
        reasons.append("选科制度/评价标准变化")
    if a.get("ref") != b.get("ref"):
        ref_a = a.get("ref") or ""
        ref_b = b.get("ref") or ""
        if ref_a.startswith("school_rank:") and ref_b.startswith("school_rank:"):
            col_a = ref_a.split(":", 1)[1]
            col_b = ref_b.split(":", 1)[1]
            label_a = RANK_COLUMN_LABELS.get(col_a, col_a)
            label_b = RANK_COLUMN_LABELS.get(col_b, col_b)
            reasons.append(f"排名取值列切换（{label_a} → {label_b}），参照群体不同")
        else:
            reasons.append("参照群体或筛选范围变化")
    if a.get("metric") != b.get("metric") or a.get("unit") != b.get("unit"):
        reasons.append("指标或单位不同")
    if not reasons:
        reasons.append("口径标识不一致")
    return "；".join(reasons)


def allowed_subject_metrics(
    grade: Optional[int],
    subject: Optional[str],
    *,
    has_percentile: bool = False,
    has_grade_score: bool = False,
) -> List[Dict[str, Any]]:
    """按年级与选科制度列出单科允许的显式可比指标（原始分始终另列）。"""
    regime = selection_regime_of(grade, subject)
    options: List[Dict[str, Any]] = []
    if regime in ("grade1_all", "senior_core", "core_subject"):
        options.append(
            {
                "id": "grade_percentile",
                "label": "年级前百分比",
                "unit": "percent_rank",
                "unit_label": "前%",
                "smaller_is_better": True,
                "default": True,
            }
        )
        options.append(
            {
                "id": "raw_score",
                "label": "原始分",
                "unit": "raw_score",
                "unit_label": "分",
                "smaller_is_better": False,
                "default": False,
            }
        )
        return options

    if regime == "senior_elective":
        options.append(
            {
                "id": "grade_score",
                "label": "等级分",
                "unit": "grade_score",
                "unit_label": "分",
                "smaller_is_better": False,
                "default": True,
            }
        )
        options.append(
            {
                "id": "raw_score",
                "label": "原始分",
                "unit": "raw_score",
                "unit_label": "分",
                "smaller_is_better": False,
                "default": False,
            }
        )
        if has_percentile:
            options.append(
                {
                    "id": "grade_percentile",
                    "label": "年级前百分比",
                    "unit": "percent_rank",
                    "unit_label": "前%",
                    "smaller_is_better": True,
                    "default": False,
                }
            )
        return options

    # 年级未知时按实际采集指标分列，绝不混用
    prefer_grade = has_grade_score and (subject in ELECTIVE_SUBJECTS)
    if has_grade_score:
        options.append(
            {
                "id": "grade_score",
                "label": "等级分",
                "unit": "grade_score",
                "unit_label": "分",
                "smaller_is_better": False,
                "default": prefer_grade,
            }
        )
    if has_percentile or not has_grade_score:
        options.append(
            {
                "id": "grade_percentile",
                "label": "年级前百分比",
                "unit": "percent_rank",
                "unit_label": "前%",
                "smaller_is_better": True,
                "default": not prefer_grade,
            }
        )
    options.append(
        {
            "id": "raw_score",
            "label": "原始分",
            "unit": "raw_score",
            "unit_label": "分",
            "smaller_is_better": False,
            "default": False,
        }
    )
    return options


def resolve_year_rank_detail(
    xueji_rank: Optional[int],
    grade_rank: Optional[int],
    xueji: Optional[int] = None,
    *,
    total_type: Optional[str] = None,
    denominator: Optional[int] = None,
) -> Dict[str, Any]:
    """年级/学籍名次解析（含实际取值列、分母、学籍回退与同分规则说明）。

    严格复用 definitions.resolve_year_rank 口径；对 +3 等无排名总分口径
    缺失时明确留空，绝不从等级分反推名次。
    """
    rank = defs.resolve_year_rank(xueji_rank, grade_rank, xueji)
    if total_type in RANKLESS_TOTAL_TYPES and rank is None:
        return {
            "rank": None,
            "column": None,
            "column_label": None,
            "basis": None,
            "denominator": denominator,
            "xueji_code": xueji,
            "xueji_rule": "+3总分为选科等级分之和，无年级排名（不从等级分反推名次）",
            "fallback_used": False,
            "tie_rule": NO_GRADE_RANK_INFERENCE_NOTE,
            "missing_reason": "+3总分无年级排名（不从等级分反推名次）",
        }

    valid_xueji = xueji_rank is not None and int(xueji_rank) >= 1
    valid_grade = grade_rank is not None and int(grade_rank) >= 1

    if xueji is not None and int(xueji) != 1:
        column = "grade_rank" if valid_grade else None
        column_label = "年级排名" if column else None
        fallback_used = False
        xueji_rule = "学籍非1：只取年级排名列（不回退学籍排名）"
        missing_reason = (
            None if rank is not None else "学籍非1且年级排名列缺失（不回退学籍排名）"
        )
    elif xueji is not None and int(xueji) == 1:
        if valid_xueji:
            column = "xueji_rank"
            column_label = "学籍排名"
            fallback_used = False
            xueji_rule = "学籍=1：优先取学籍排名列"
        elif valid_grade:
            column = "grade_rank"
            column_label = "年级排名"
            fallback_used = True
            xueji_rule = "学籍=1：学籍排名列缺失，已回退年级排名列"
        else:
            column = None
            column_label = None
            fallback_used = False
            xueji_rule = "学籍=1：优先学籍排名列，缺时回退年级排名列"
        missing_reason = None if rank is not None else "学籍排名列与年级排名列均缺失"
    else:
        if valid_xueji:
            column = "xueji_rank"
            column_label = "学籍排名"
            fallback_used = False
            xueji_rule = "学籍未采集：默认优先取学籍排名列"
        elif valid_grade:
            column = "grade_rank"
            column_label = "年级排名"
            fallback_used = True
            xueji_rule = "学籍未采集：学籍排名列缺失，已回退年级排名列"
        else:
            column = None
            column_label = None
            fallback_used = False
            xueji_rule = "学籍未采集：默认优先学籍排名列，缺时回退年级排名列"
        missing_reason = None if rank is not None else "学籍排名列与年级排名列均缺失"

    return {
        "rank": rank,
        "column": column,
        "column_label": column_label,
        "basis": "school" if rank is not None else None,
        "denominator": denominator,
        "xueji_code": xueji,
        "xueji_rule": xueji_rule,
        "fallback_used": fallback_used,
        "tie_rule": f"来源校名次列；{NO_GRADE_RANK_INFERENCE_NOTE}",
        "missing_reason": missing_reason,
    }


def build_scope_rank_meta(
    *,
    population_label: str,
    denominator: int,
    rank_column: str = "score",
    rank_column_label: str = "原始分",
) -> Dict[str, Any]:
    """班内/所选教学班范围名次的口径元信息（复用 definitions.min_ranks）。"""
    return {
        "column": rank_column,
        "column_label": rank_column_label,
        "population_label": population_label,
        "denominator": int(denominator),
        "xueji_rule": "范围名次不涉及学籍回退",
        "fallback_used": False,
        "tie_rule": TIE_RULE_MIN_RANK,
        "note": (
            f"按{rank_column_label}列在{population_label}内排序，"
            f"有效分母 {int(denominator)} 人，{TIE_RULE_MIN_RANK}，{NO_GRADE_RANK_INFERENCE_NOTE}"
        ),
    }


def compare_year_rank_details(
    from_detail: Optional[Dict[str, Any]],
    to_detail: Optional[Dict[str, Any]],
    *,
    from_key: Optional[str] = None,
    to_key: Optional[str] = None,
) -> Dict[str, Any]:
    """比较两次考试的校名次详情（resolve_year_rank_detail 输出）。

    只有实际取值列（xueji_rank / grade_rank）一致时才允许做名次相减；
    当取值列在学籍排名与年级排名之间切换时，参照群体不同，不计算名次变化并
    说明原因，同时由调用方保留两侧原始 rank 与 rank_meta。
    """
    mismatch = explain_comparable_mismatch(from_key, to_key)
    if mismatch is not None:
        return {
            "comparable": False,
            "delta": None,
            "unit": "rank",
            "direction": None,
            "direction_label": None,
            "text": "—",
            "reason": mismatch,
        }

    from_rank = from_detail.get("rank") if from_detail else None
    to_rank = to_detail.get("rank") if to_detail else None
    from_col = from_detail.get("column") if from_detail else None
    to_col = to_detail.get("column") if to_detail else None
    if (
        from_rank is not None
        and to_rank is not None
        and from_col is not None
        and to_col is not None
        and from_col != to_col
    ):
        from_label = (
            from_detail.get("column_label")
            or RANK_COLUMN_LABELS.get(from_col, str(from_col))
        )
        to_label = (
            to_detail.get("column_label")
            or RANK_COLUMN_LABELS.get(to_col, str(to_col))
        )
        return {
            "comparable": False,
            "delta": None,
            "unit": "rank",
            "direction": None,
            "direction_label": None,
            "text": "—",
            "reason": f"排名取值列切换（{from_label} → {to_label}），参照群体不同，不计算名次变化",
        }

    return compare_comparable_values(
        from_rank,
        to_rank,
        unit="rank",
        from_key=from_key,
        to_key=to_key,
        from_missing_reason=(from_detail or {}).get("missing_reason"),
        to_missing_reason=(to_detail or {}).get("missing_reason"),
    )


def compare_comparable_values(
    from_value: Any,
    to_value: Any,
    *,
    unit: str,
    from_key: Optional[str] = None,
    to_key: Optional[str] = None,
    from_missing_reason: Optional[str] = None,
    to_missing_reason: Optional[str] = None,
) -> Dict[str, Any]:
    """比较两个同口径值，返回统一结构的变化结果。

    - 若可比标识不同，拒绝计算变化并说明原因；
    - 若任一侧缺值，返回 comparable=False；
    - 持平返回 direction="flat" / direction_label="持平" / text="持平"，
      绝不将持平写作「下降」或「后退」；
    - unit="percentile"（0–1 输入）或 "percent_rank"（0–100 输入）：
      前 34% 到前 41% → delta=+7.0，direction="declined"，text="后退 7 个百分点"。
    """
    mismatch = explain_comparable_mismatch(from_key, to_key)
    if mismatch is not None:
        return {
            "comparable": False,
            "delta": None,
            "unit": unit,
            "direction": None,
            "direction_label": None,
            "text": "—",
            "reason": mismatch,
        }

    v_from = _clean_number(from_value)
    v_to = _clean_number(to_value)
    if v_from is None or v_to is None:
        reasons = []
        if v_from is None:
            reasons.append(from_missing_reason or "上次指标缺失")
        if v_to is None:
            reasons.append(to_missing_reason or "本次指标缺失")
        return {
            "comparable": False,
            "delta": None,
            "unit": unit,
            "direction": None,
            "direction_label": None,
            "text": "—",
            "reason": "；".join(reasons),
        }

    if unit in ("percentile", "percent_rank"):
        # percentile 为 0–1 小数，percent_rank 为 0–100 百分数；差值统一输出百分点
        scale = 100.0 if unit == "percentile" else 1.0
        delta = round((v_to - v_from) * scale, 1)
        if abs(delta) < 1e-9:
            return {
                "comparable": True,
                "delta": 0.0,
                "unit": "percentile_points",
                "direction": "flat",
                "direction_label": "持平",
                "text": "持平",
                "reason": None,
            }
        if delta < 0:
            return {
                "comparable": True,
                "delta": delta,
                "unit": "percentile_points",
                "direction": "improved",
                "direction_label": "相对位置上升",
                "text": f"前进 {format_number(abs(delta))} 个百分点",
                "reason": None,
            }
        return {
            "comparable": True,
            "delta": delta,
            "unit": "percentile_points",
            "direction": "declined",
            "direction_label": "相对位置下降",
            "text": f"后退 {format_number(abs(delta))} 个百分点",
            "reason": None,
        }

    if unit == "rank":
        delta_int = int(round(v_to)) - int(round(v_from))
        if delta_int == 0:
            return {
                "comparable": True,
                "delta": 0,
                "unit": "rank",
                "direction": "flat",
                "direction_label": "持平",
                "text": "持平",
                "reason": None,
            }
        if delta_int < 0:
            return {
                "comparable": True,
                "delta": delta_int,
                "unit": "rank",
                "direction": "improved",
                "direction_label": "相对位置上升",
                "text": f"前进 {abs(delta_int)} 名",
                "reason": None,
            }
        return {
            "comparable": True,
            "delta": delta_int,
            "unit": "rank",
            "direction": "declined",
            "direction_label": "相对位置下降",
            "text": f"后退 {abs(delta_int)} 名",
            "reason": None,
        }

    # 分数类：grade_score / raw_score / total_score / total_avg（正值 = 提高）
    delta = round(v_to - v_from, 1)
    prefix = "等级分" if unit == "grade_score" else "分数"
    if abs(delta) < 1e-9:
        return {
            "comparable": True,
            "delta": 0.0,
            "unit": unit,
            "direction": "flat",
            "direction_label": "持平",
            "text": "持平",
            "reason": None,
        }
    if delta > 0:
        return {
            "comparable": True,
            "delta": delta,
            "unit": unit,
            "direction": "improved",
            "direction_label": f"{prefix}上升",
            "text": f"提高 {format_number(abs(delta))} 分",
            "reason": None,
        }
    return {
        "comparable": True,
        "delta": delta,
        "unit": unit,
        "direction": "declined",
        "direction_label": f"{prefix}下降",
        "text": f"下降 {format_number(abs(delta))} 分",
        "reason": None,
    }


def compare_to_target(
    value: Any,
    target_value: Any,
    *,
    unit: str,
    value_key: Optional[str] = None,
    target_key: Optional[str] = None,
) -> Dict[str, Any]:
    """供目标线（#11）复用的同口径达标比较函数：跨口径直接拒算。"""
    comparison = compare_comparable_values(
        target_value, value, unit=unit, from_key=target_key, to_key=value_key
    )
    if not comparison["comparable"]:
        return {**comparison, "met": None}
    smaller_is_better = bool(UNIT_META.get(unit, {}).get("smaller_is_better", False))
    v = _clean_number(value)
    t = _clean_number(target_value)
    assert v is not None and t is not None
    met = v <= t if smaller_is_better else v >= t
    return {**comparison, "met": met}


def build_comparable_series(
    points: Sequence[Dict[str, Any]], *, unit: str
) -> Dict[str, Any]:
    """构建带断线原因与严格相邻变化的可比序列（供趋势、矩阵、目标线复用）。

    每个输入点需含 value / comparable_key，可选 exam_key / exam_name /
    exam_date / missing_reason。绝不跨缺口（i-1 为空）或跨可比标识计算
    相邻变化。
    """
    out_points: List[Dict[str, Any]] = []
    segments: List[List[int]] = []
    break_reasons: List[Dict[str, Any]] = []
    segment_index = -1

    for idx, raw in enumerate(points):
        val = _clean_number(raw.get("value"))
        key = raw.get("comparable_key")
        missing_reason = raw.get("missing_reason")
        if val is None and not missing_reason:
            missing_reason = "该场指标缺失"

        break_before = False
        break_reason: Optional[str] = None
        adjacent_delta: Optional[Dict[str, Any]] = None

        if idx > 0:
            prev = out_points[idx - 1]
            mismatch = explain_comparable_mismatch(prev.get("comparable_key"), key)
            if mismatch is not None:
                break_before = True
                break_reason = mismatch
            elif prev.get("value") is None:
                break_before = True
                prev_label = prev.get("exam_name") or "上一场"
                break_reason = f"上一场（{prev_label}）{prev.get('missing_reason') or '指标缺失'}，不跨缺口计算相邻变化"
            elif val is None:
                break_before = True
                break_reason = missing_reason

            adjacent_delta = compare_comparable_values(
                prev.get("value"),
                val,
                unit=unit,
                from_key=prev.get("comparable_key"),
                to_key=key,
                from_missing_reason=(
                    f"上一场（{prev.get('exam_name') or '上一场'}）{prev.get('missing_reason') or '指标缺失'}，不跨缺口计算相邻变化"
                    if prev.get("value") is None
                    else None
                ),
                to_missing_reason=missing_reason if val is None else None,
            )

        if val is None:
            point_segment = None
            break_reasons.append(
                {
                    "index": idx,
                    "exam_name": raw.get("exam_name"),
                    "kind": "missing_metric",
                    "reason": missing_reason,
                }
            )
        else:
            if segment_index < 0 or break_before:
                segment_index += 1
                segments.append([])
                if break_before and break_reason:
                    break_reasons.append(
                        {
                            "index": idx,
                            "exam_name": raw.get("exam_name"),
                            "kind": "comparable_break",
                            "reason": break_reason,
                        }
                    )
            segments[segment_index].append(idx)
            point_segment = segment_index

        out_points.append(
            {
                **raw,
                "value": val,
                "missing_reason": missing_reason if val is None else None,
                "segment_index": point_segment,
                "break_before": break_before,
                "break_reason": break_reason,
                "adjacent_delta": adjacent_delta,
            }
        )

    valid_count = sum(1 for p in out_points if p["value"] is not None)
    return {
        "unit": unit,
        "points": out_points,
        "segments": segments,
        "valid_count": valid_count,
        "gap_count": len(out_points) - valid_count,
        "break_reasons": break_reasons,
    }


def split_top_movers(
    subject_items: Sequence[Dict[str, Any]], *, top_n: int = 3
) -> Dict[str, List[Dict[str, Any]]]:
    """变化前三科分榜：前百分比与等级分严格分开排序，持平标「持平」绝不写下降。"""
    pct_candidates = [
        item for item in subject_items if item.get("percentile_change") is not None
    ]
    pct_candidates.sort(
        key=lambda item: (-abs(float(item["percentile_change"])), item["subject"])
    )
    percentile_movers: List[Dict[str, Any]] = []
    for item in pct_candidates[:top_n]:
        change = float(item["percentile_change"])
        cmp_res = compare_comparable_values(0.0, change, unit="percent_rank")
        percentile_movers.append(
            {
                "subject": item["subject"],
                "metric": "grade_percentile",
                "unit": "percentile_points",
                "percentile_change": change,
                "change": change,
                "abs_change": abs(change),
                "direction": cmp_res["direction_label"],
                "change_text": cmp_res["text"],
            }
        )

    grade_candidates = [
        item for item in subject_items if item.get("grade_score_change") is not None
    ]
    grade_candidates.sort(
        key=lambda item: (-abs(float(item["grade_score_change"])), item["subject"])
    )
    grade_movers: List[Dict[str, Any]] = []
    for item in grade_candidates[:top_n]:
        change = float(item["grade_score_change"])
        cmp_res = compare_comparable_values(0.0, change, unit="grade_score")
        grade_movers.append(
            {
                "subject": item["subject"],
                "metric": "grade_score",
                "unit": "grade_score",
                "grade_score_change": change,
                "change": change,
                "abs_change": abs(change),
                "direction": cmp_res["direction_label"],
                "change_text": cmp_res["text"],
            }
        )

    return {
        "grade_percentile": percentile_movers,
        "grade_score": grade_movers,
    }
