"""Shared statistical helpers for class comparison (Issue #5 / A3).

Provides one canonical implementation for:
1. Self-computed distribution quantiles (median, Q1/Q3 middle 50% range,
   population stddev, min/max) with explicit algorithm metadata.
2. Class-average reference mean resolution:
   - Priority 1: matching same-scope verified official aggregate;
   - Priority 2: same-subject real examinee weighted mean when coverage is
     sufficient, no population overlap exists, and paper types are uniform;
   - Priority 3: unweighted mean of class means when headcounts are absent,
     explicitly labeled "各班均分的平均" and NEVER claiming grade mean.
3. Valid 0-score class preservation:
   - score/avg == 0 with actual_count > 0 (or unknown count, not marked
     unselected) is NEVER discarded;
   - only NULL/missing values or explicit actual_count == 0 (0 examinees)
     are excluded from averages, diffs, and ranks.
4. Homogeneous grouping & guardrails:
   - administrative vs teaching classes never merged;
   - mixed paper types never merged into a single grade average;
   - incomplete official coverage or sample-only (estimated) classes never
     claim full-grade average.
"""

from __future__ import annotations

import math
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

QUANTILE_METHOD = "linear_r7"
QUANTILE_METHOD_LABEL = (
    "线性插值（Hyndman-Fan Type 7 / Excel PERCENTILE.INC），"
    "中位数需有效人数≥1，中间 50% 区间（P25–P75）需有效人数≥4"
)
SMALL_SAMPLE_THRESHOLD = 5
IQR_MIN_COUNT = 4


def _round_clean(value: float, digits: int = 4) -> float:
    rounded = round(float(value), digits)
    return 0.0 if rounded == 0 else rounded


def linear_quantile(sorted_values: Sequence[float], p: float) -> Optional[float]:
    """Hyndman-Fan Type 7 (linear interpolation, Excel PERCENTILE.INC)."""
    n = len(sorted_values)
    if n == 0:
        return None
    if n == 1:
        return round(float(sorted_values[0]), 2)
    h = (n - 1) * p
    lo = math.floor(h)
    hi = math.ceil(h)
    frac = h - lo
    val = float(sorted_values[lo]) + frac * (float(sorted_values[hi]) - float(sorted_values[lo]))
    return round(val, 2)


def compute_distribution_stats(values: Iterable[Optional[float]]) -> Dict[str, Any]:
    """Self-computed score distribution stats from individual student scores.

    NULL values are excluded; 0.0 is ALWAYS preserved as a valid score.
    """
    valid = sorted(
        float(v)
        for v in values
        if v is not None and not isinstance(v, bool) and math.isfinite(float(v))
    )
    n = len(valid)
    if n == 0:
        return {
            "valid_count": 0,
            "avg": None,
            "median": None,
            "q1": None,
            "q3": None,
            "max": None,
            "min": None,
            "stddev": None,
            "small_sample": True,
            "quantile_method": QUANTILE_METHOD,
        }
    mean = sum(valid) / n
    stddev = (sum((x - mean) ** 2 for x in valid) / n) ** 0.5
    return {
        "valid_count": n,
        "avg": round(mean, 2),
        "median": linear_quantile(valid, 0.5),
        "q1": linear_quantile(valid, 0.25) if n >= IQR_MIN_COUNT else None,
        "q3": linear_quantile(valid, 0.75) if n >= IQR_MIN_COUNT else None,
        "max": round(valid[-1], 2),
        "min": round(valid[0], 2),
        "stddev": round(stddev, 2),
        "small_sample": n < SMALL_SAMPLE_THRESHOLD,
        "quantile_method": QUANTILE_METHOD,
    }


def is_participating_class(
    value: Optional[float],
    actual_count: Optional[int],
    *,
    unselected: bool = False,
) -> bool:
    """Whether a class entry participates in average/rank/diff.

    - NULL value -> excluded.
    - explicit actual_count <= 0 or unselected=True -> excluded (0 examinees).
    - value == 0.0 with actual_count > 0 or unknown count -> INCLUDED (valid 0).
    """
    if unselected or value is None or isinstance(value, bool):
        return False
    if not math.isfinite(float(value)):
        return False
    if actual_count is not None and int(actual_count) <= 0:
        return False
    return True


def min_ranks_for_classes(
    items: Sequence[Tuple[str, Optional[float], Optional[int]]],
    *,
    unselected_keys: Optional[set] = None,
) -> Dict[str, Optional[int]]:
    """Compute min-rank (1,2,2,4) descending over participating classes.

    Valid 0-score classes participate; NULL or actual_count == 0 do not.
    """
    unselected = unselected_keys or set()
    participating = [
        (key, float(val))
        for key, val, count in items
        if key not in unselected and is_participating_class(val, count)
    ]
    scores = [val for _, val in participating]
    rank_by_key: Dict[str, Optional[int]] = {key: None for key, _, _ in items}
    for key, val in participating:
        rank_by_key[key] = 1 + sum(1 for other in scores if other > val)
    return rank_by_key


def distinct_full_scores(classes: Sequence[Dict[str, Any]]) -> List[float]:
    """Return sorted distinct positive known full_score values across classes."""
    vals = set()
    for c in classes:
        fs = c.get("full_score")
        if fs is None or isinstance(fs, bool):
            continue
        try:
            f = float(fs)
        except (TypeError, ValueError):
            continue
        if math.isfinite(f) and f > 0:
            vals.add(f)
    return sorted(vals)


def format_full_score_conflict_warning(full_scores: Sequence[float]) -> str:
    labels = " / ".join(
        f"{int(v) if float(v).is_integer() else v:g} 分" for v in full_scores
    )
    return f"存在不同满分卷（{labels}），不可跨满分合并计算总体原始分均分、均差或排名"


def compute_reference_mean(
    classes: Sequence[Dict[str, Any]],
    *,
    value_field: str = "value",
    aggregates: Sequence[Dict[str, Any]] = (),
    aggregate_metric_field: Optional[str] = None,
    expected_total_classes: Optional[int] = None,
    has_population_overlap: bool = False,
    allow_weighted_without_aggregate: bool = True,
    require_band_sum_match: bool = False,
    is_full_grade_scope: bool = True,
    scope_label: Optional[str] = None,
    check_full_score_conflict: bool = True,
) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    """Resolve the reference mean for a comparison group following Issue #5 rules.

    Each item in `classes` may contain:
      - id / key: str
      - value (or `value_field`): float | None
      - actual_count: int | None
      - source: 'official' | 'estimated' | 'unavailable'
      - class_kind: 'administrative' | 'teaching'
      - class_type: str | None
      - paper_type: str | None
      - unselected: bool (optional)
      - bands: list[dict] (optional, checked when require_band_sum_match=True)

    Returns (reference_dict | None, warnings).
    """
    warnings: List[str] = []
    if not classes:
        return None, warnings

    kinds = {c.get("class_kind") for c in classes if c.get("class_kind")}
    if len(kinds) > 1:
        warnings.append("行政班与教学班人群存在重叠，不可合并冒充全级均分")
        return None, warnings

    paper_types = sorted({str(c["paper_type"]).strip() for c in classes if c.get("paper_type")})
    if len(paper_types) > 1:
        warnings.append(
            f"包含不同卷别（{' / '.join(paper_types)}），不可合并冒充全级均分，请按卷别筛选后对比"
        )
        return None, warnings

    if check_full_score_conflict:
        known_full_scores = distinct_full_scores(classes)
        if len(known_full_scores) > 1:
            warnings.append(format_full_score_conflict_warning(known_full_scores))
            return None, warnings

    if has_population_overlap:
        warnings.append("检测到同人重叠（同一学生跨多个班级），不可合并冒充全级均分")
        return None, warnings

    sources = {c.get("source") or "official" for c in classes}
    non_unavailable_sources = sources - {"unavailable"}
    if len(non_unavailable_sources) > 1:
        warnings.append("官方班级表与自算样本来源混杂，不可合并计算总体均分")
        return None, warnings

    effective_source = next(iter(non_unavailable_sources), "unavailable")
    is_sample_only = effective_source != "official"
    if is_sample_only:
        is_full_grade_scope = False

    participating = [
        c
        for c in classes
        if is_participating_class(
            c.get(value_field),
            c.get("actual_count"),
            unselected=bool(c.get("unselected")),
        )
    ]
    if not participating:
        return None, warnings

    total_classes = expected_total_classes if expected_total_classes is not None else len(classes)
    # Classes with explicit actual_count == 0 (0 examinees) are legitimately
    # covered even though they have 0 weight; missing-value or unavailable
    # classes represent incomplete coverage.
    covered_classes = [
        c
        for c in classes
        if c.get("source") != "unavailable"
        and (
            is_participating_class(
                c.get(value_field),
                c.get("actual_count"),
                unselected=bool(c.get("unselected")),
            )
            or (c.get("actual_count") is not None and int(c["actual_count"]) == 0)
        )
    ]
    coverage_complete = (
        len(covered_classes) >= total_classes
        and len(covered_classes) == len(classes)
        and effective_source == "official"
    )
    if not coverage_complete and effective_source == "official":
        warnings.append(
            f"官方班级覆盖不全（已覆盖 {len(covered_classes)}/{total_classes} 班），不冒充全级均分"
        )

    class_keys = sorted(str(c.get("id") or c.get("key") or c.get("class_label")) for c in classes)
    key_set = set(class_keys)
    only_kind = next(iter(kinds), None)
    small_sample_classes = [
        str(c.get("class_label") or c.get("id") or "")
        for c in participating
        if c.get("actual_count") is not None and 0 < int(c["actual_count"]) < SMALL_SAMPLE_THRESHOLD
    ]

    # Priority 1: matching same-scope verified official aggregate
    if effective_source == "official" and aggregates:
        metric_key = aggregate_metric_field or value_field
        matches = [
            a
            for a in aggregates
            if a.get("coverage_verified")
            and set(a.get("coverage") or []) == key_set
            and (only_kind is None or a.get("class_kind") in (None, only_kind))
            and (a.get("metrics") or {}).get(metric_key) is not None
        ]
        agg_values = {float(a["metrics"][metric_key]) for a in matches}
        if len(agg_values) > 1:
            warnings.append("同范围官方汇总行均分不一致，总体与均差暂不可用")
            return None, warnings
        if len(agg_values) == 1:
            agg = matches[0]
            agg_val = next(iter(agg_values))
            agg_count = (agg.get("metrics") or {}).get("actual_count")
            can_claim_grade = bool(
                is_full_grade_scope and coverage_complete and not is_sample_only
            )
            prefix = f"{scope_label}" if scope_label else ("全级" if can_claim_grade else "同范围")
            label = f"{prefix}官方汇总均分"
            return (
                {
                    "value": _round_clean(agg_val, 4),
                    "source": "official",
                    "method": "matching_aggregate",
                    "label": label,
                    "can_claim_grade": can_claim_grade,
                    "denominator": int(round(agg_count)) if agg_count is not None else None,
                    "denominator_type": "examinees" if agg_count is not None else "official_summary",
                    "class_keys": class_keys,
                    "covered_class_count": len(covered_classes),
                    "participating_class_count": len(participating),
                    "total_class_count": total_classes,
                    "coverage_complete": coverage_complete,
                    "small_sample": bool(small_sample_classes)
                    or (agg_count is not None and agg_count < SMALL_SAMPLE_THRESHOLD),
                    "aggregate_label": agg.get("label"),
                },
                warnings,
            )

    # Priority 2: weighted by same-subject real examinee count (actual_count)
    all_have_counts = all(
        c.get("actual_count") is not None and int(c["actual_count"]) > 0 for c in participating
    )
    band_ok = True
    if require_band_sum_match:
        band_ok = all(
            c.get("bands")
            and all(b.get("count") is not None for b in c["bands"])
            and sum(int(b.get("count") or 0) for b in c["bands"]) == int(c["actual_count"])
            for c in participating
            if c.get("actual_count") is not None
        )

    if all_have_counts and allow_weighted_without_aggregate and band_ok:
        total_examinees = sum(int(c["actual_count"]) for c in participating)
        if total_examinees > 0:
            weighted = (
                sum(float(c[value_field]) * int(c["actual_count"]) for c in participating)
                / total_examinees
            )
            can_claim_grade = bool(
                is_full_grade_scope
                and coverage_complete
                and not is_sample_only
                and not has_population_overlap
                and len(paper_types) <= 1
            )
            if is_sample_only:
                label = "任教班样本加权均分（仅任教班，非全级）"
            elif not coverage_complete:
                label = "已覆盖班级加权均分（覆盖不全，非全级）"
            elif scope_label:
                label = f"{scope_label}实考人数加权均分"
            else:
                label = "实考人数加权均分"
            return (
                {
                    "value": _round_clean(weighted, 4),
                    "source": effective_source,
                    "method": "weighted_classes",
                    "label": label,
                    "can_claim_grade": can_claim_grade,
                    "denominator": total_examinees,
                    "denominator_type": "examinees",
                    "class_keys": class_keys,
                    "covered_class_count": len(covered_classes),
                    "participating_class_count": len(participating),
                    "total_class_count": total_classes,
                    "coverage_complete": coverage_complete,
                    "small_sample": bool(small_sample_classes)
                    or total_examinees < SMALL_SAMPLE_THRESHOLD,
                },
                warnings,
            )

    if not allow_weighted_without_aggregate:
        warnings.append("暂不合并计算总体均分：教学班缺少同范围官方汇总，且各班可能存在重复学生")
        return None, warnings

    if require_band_sum_match and all_have_counts and not band_ok:
        warnings.append("等级人数合计与实考人数不符，等级分总体均分不可加权合并")
        return None, warnings

    # Priority 3: only class means known (missing headcounts) -> unweighted mean,
    # explicitly labeled "各班均分的平均" and NEVER claiming grade mean.
    unweighted = sum(float(c[value_field]) for c in participating) / len(participating)
    label = (
        f"{scope_label}各班均分的平均"
        if scope_label
        else ("任教班样本各班均分的平均（非全级）" if is_sample_only else "各班均分的平均")
    )
    warnings.append("缺少同科实考人数，仅展示“各班均分的平均”（非实考人数加权年级均分）")
    return (
        {
            "value": _round_clean(unweighted, 4),
            "source": effective_source,
            "method": "unweighted_class_mean",
            "label": label,
            "can_claim_grade": False,
            "denominator": len(participating),
            "denominator_type": "classes",
            "class_keys": class_keys,
            "covered_class_count": len(covered_classes),
            "participating_class_count": len(participating),
            "total_class_count": total_classes,
            "coverage_complete": coverage_complete,
            "small_sample": bool(small_sample_classes) or len(participating) < 2,
        },
        warnings,
    )
