"""A5（#7）可查证事实引擎——把 11 类标签还原为能查证的事实。

``classify_student(features)`` 是纯函数：输入 = B1 单生 features JSON
（契约 §2 形状，字段缺失按「缺输入」处理，绝不编造），输出 = 可并列的
**事实列表** + 历史类型的兼容投影。判定只做规则组合，不复算任何共享口径
——名次、窗口、方向、跨度、连续性、偏科差距全部由 B1 特征层与
``app.analysis.definitions`` 保证。

事实口径（规则版本 ``thresholds.RULES_VERSION``，随每条事实输出）：

- **位置**是位置，**变化**是变化，分开列：高分段 / 临界 / 薄弱是最近一场的
  位置事实；进步 / 短期下降 / 持续下降 / 恢复是变化事实。不再把
  「临界 + 下降」合成「临界下滑型」这类组合标签。
- **一条下降事实**：持续下降 = 连续考试的尾部连击 ≥ 2（``consecutive_streak``）；
  其余下降只出一条「短期下降」。同一次下降不会再同时产出「持续下滑」与
  「临界下滑」。
- **缺考断开连续性**：跨缺考 / 未导入的相邻有效比较不写「连续 N 场」，
  事实句明确说明中间隔着无有效成绩的考试（300→缺考→200→140 不写连续三场进步）。
- **极差只描述跨度**：只有 B1 稳定性标签给出方向反转证据（中等波动 / 高波动）
  才出「波动」事实；「稳定」是跨度 ≤ 阈值的事实。两者都不升级为风险。
- **相对弱科需多场可比**：只采用 B1 ``imbalance.severe``（同科连续 ≥2 场、
  两侧同为年级百分位）。单场只展示本场差距（特征层），不出事实。
- **作业事实**与成绩事实并列：近 30 天缺交、当前连缺各成一条，互不吞并。

去重：按（学生、事实码、事件、指标、窗口、事实来源）——同一元组只保留
一条，``key`` 是该元组的稳定摘要，供回看与反馈引用。事实码进键：段位
阈值重叠时同一场可同时命中两个段位，两条位置事实都要保留。

已取消的旧机制（#7）：自动综合风险升级（不再输出「综合风险型」标签）、
按类型优先级排序取「最高」、强制唯一主类型。历史类型名只作兼容：
``legacy_types`` 供旧筛选（关注回看 / 教研队列）继续按 11 个类型名选人；
``main_type`` / ``secondary_tags`` / ``evidence`` 是给旧客户端的兼容投影
（综合风险型不再出现，派生的重复类型不再重复成标签），新消费端一律读
``facts``。

教学域口径门（2026-10-18 审查修复 12.2）：features 标 ``teaching_no_total``
（教学独立来源只存任教学科、绝无总分行）→ ``classification_status =
"not_computable"``，总分依赖的事实不判；作业事实仍按作业数据如实判定。
班主任域不经过该门。
"""

import hashlib
import json
from typing import Any, List, Optional, Sequence

from app.analysis import definitions as defs
from app.diagnosis import thresholds as th

CALC_VERSION = th.CALC_VERSION
RULES_VERSION = th.RULES_VERSION

# 契约 §4 阈值常量的重导出（B2 建立以来的对外名字，其他模块/测试沿用；
# 唯一定义仍在 app/diagnosis/thresholds.py）
STABILITY_WINDOW_N = th.STABILITY_WINDOW_N
STABILITY_MIN_POINTS = th.STABILITY_MIN_POINTS
STABILITY_RANGE_LABELS = th.STABILITY_RANGE_LABELS
TREND_DIRECTION_MIN_CHANGE = th.TREND_DIRECTION_MIN_CHANGE
TREND_STREAK_MIN_CHANGE = th.TREND_STREAK_MIN_CHANGE
HOMEWORK_RISK_30D = th.HOMEWORK_RISK_30D
HOMEWORK_RISK_STREAK_DAYS = th.HOMEWORK_RISK_STREAK_DAYS
IMBALANCE_MIN_CONSECUTIVE = th.IMBALANCE_MIN_CONSECUTIVE
TEACHING_NO_TOTAL = th.TEACHING_NO_TOTAL

# 规则 3/5 的连击下限：连续考试连击 ≥2 才算「持续」
STREAK_TYPE_MIN_COUNT = 2

# 历史类型名（契约 §3；仅作兼容筛选与兼容投影，不再作为判定输出）
TYPE_STABLE_EXCELLENT = "稳定优秀型"
TYPE_HIGH_VOLATILE = "高位波动型"
TYPE_CONTINUOUS_PROGRESS = "持续进步型"
TYPE_SHORT_TERM_DECLINE = "短期下滑型"
TYPE_CONTINUOUS_DECLINE = "持续下滑型"
TYPE_STABLE_CRITICAL = "稳定临界型"
TYPE_CRITICAL_RISING = "临界上升型"
TYPE_CRITICAL_DECLINE = "临界下滑型"
TYPE_IMBALANCE = "明显偏科型"
TYPE_HOMEWORK_RISK = "作业风险型"
TYPE_COMPOSITE_RISK = "综合风险型"

# 历史类型的展示顺序（只决定兼容投影里谁排在前面，不代表优先级）
LEGACY_TYPE_ORDER = (
    TYPE_CONTINUOUS_PROGRESS,
    TYPE_SHORT_TERM_DECLINE,
    TYPE_CONTINUOUS_DECLINE,
    TYPE_STABLE_EXCELLENT,
    TYPE_HIGH_VOLATILE,
    TYPE_STABLE_CRITICAL,
    TYPE_CRITICAL_RISING,
    TYPE_CRITICAL_DECLINE,
    TYPE_IMBALANCE,
    TYPE_COMPOSITE_RISK,
    TYPE_HOMEWORK_RISK,
)

# 事实码（evidence 口径的稳定键；kind 供前端分组）
FACT_POSITION_HIGH = "position_high"
FACT_POSITION_CRITICAL = "position_critical"
FACT_POSITION_WEAK = "position_weak"
FACT_SUSTAINED_PROGRESS = "sustained_progress"
FACT_PROGRESS = "progress"
FACT_RECOVERY = "recovery"
FACT_SHORT_TERM_DECLINE = "short_term_decline"
FACT_SUSTAINED_DECLINE = "sustained_decline"
FACT_STABLE = "stable"
FACT_VOLATILE = "volatile"
FACT_RELATIVE_WEAKNESS = "relative_weakness"
FACT_HOMEWORK_MISSING = "homework_missing_30d"
FACT_HOMEWORK_STREAK = "homework_streak"

KIND_POSITION = "position"
KIND_CHANGE = "change"
KIND_SPAN = "span"
KIND_RELATIVE = "relative"
KIND_HOMEWORK = "homework"

SOURCE_SCORE = "score_fact"
SOURCE_HOMEWORK = "homework_fact"

METRIC_MAIN3_RANK = "total:主三门"
METRIC_MAIN3_PERCENTILE = "total:主三门#grade_percentile"

DIRECTION_PROGRESS = "进步"
DIRECTION_DECLINE = "退步"
DIRECTION_FLAT = "持平"
DIRECTION_INSUFFICIENT = "数据不足"

STABILITY_LABEL_STABLE = "稳定"
STABILITY_LABEL_HIGH_VOLATILE = "高波动"
STABILITY_LABEL_MODERATE_VOLATILE = "中等波动"

CHANGE_FACT_CODES = (
    FACT_SUSTAINED_PROGRESS,
    FACT_PROGRESS,
    FACT_RECOVERY,
    FACT_SHORT_TERM_DECLINE,
    FACT_SUSTAINED_DECLINE,
)
DECLINE_FACT_CODES = (FACT_SHORT_TERM_DECLINE, FACT_SUSTAINED_DECLINE)
IMPROVING_FACT_CODES = (FACT_SUSTAINED_PROGRESS, FACT_PROGRESS, FACT_RECOVERY)
HOMEWORK_FACT_CODES = (FACT_HOMEWORK_MISSING, FACT_HOMEWORK_STREAK)
# 历史口径「综合风险型」的风险面：{下降事实, 薄弱段位置, 相对弱科, 作业事实}
# 只用于旧筛选的成员判定，不再作为标签输出。
LEGACY_COMPOSITE_FACES = (
    DECLINE_FACT_CODES,
    (FACT_POSITION_WEAK,),
    (FACT_RELATIVE_WEAKNESS,),
    HOMEWORK_FACT_CODES,
)
# 单条事实直接对应的历史类型名（组合型如「临界下滑型」由位置 + 变化派生，
# 见 legacy_types_of；这里只列一一对应的部分）。
FACT_LEGACY_TYPES = {
    FACT_SUSTAINED_PROGRESS: (TYPE_CONTINUOUS_PROGRESS,),
    FACT_SHORT_TERM_DECLINE: (TYPE_SHORT_TERM_DECLINE,),
    FACT_SUSTAINED_DECLINE: (TYPE_CONTINUOUS_DECLINE,),
    FACT_RELATIVE_WEAKNESS: (TYPE_IMBALANCE,),
    FACT_HOMEWORK_MISSING: (TYPE_HOMEWORK_RISK,),
    FACT_HOMEWORK_STREAK: (TYPE_HOMEWORK_RISK,),
}
# 历史类型名 → 支撑它的事实码（兼容投影的依据句从这里取）
LEGACY_TYPE_FACT_CODES = {
    TYPE_CONTINUOUS_PROGRESS: (FACT_SUSTAINED_PROGRESS,),
    TYPE_SHORT_TERM_DECLINE: (FACT_SHORT_TERM_DECLINE,),
    TYPE_CONTINUOUS_DECLINE: (FACT_SUSTAINED_DECLINE,),
    TYPE_IMBALANCE: (FACT_RELATIVE_WEAKNESS,),
    TYPE_HOMEWORK_RISK: HOMEWORK_FACT_CODES,
    TYPE_CRITICAL_DECLINE: (FACT_POSITION_CRITICAL, *DECLINE_FACT_CODES),
    TYPE_CRITICAL_RISING: (FACT_POSITION_CRITICAL, *IMPROVING_FACT_CODES),
    TYPE_STABLE_CRITICAL: (FACT_POSITION_CRITICAL, FACT_STABLE),
    TYPE_STABLE_EXCELLENT: (FACT_POSITION_HIGH, FACT_STABLE),
    TYPE_HIGH_VOLATILE: (FACT_POSITION_HIGH, FACT_VOLATILE),
}


# ────────────────────────────── 小工具 ──────────────────────────────


def _indicators(features: Optional[dict]) -> dict:
    return (features or {}).get("indicators") or {}


def _count_of(*candidates: Any) -> Optional[int]:
    """取第一个可解析为非负整数的候选值；缺失/非法 → None（不编造）。"""
    for value in candidates:
        if value is None:
            continue
        try:
            number = int(value)
        except (TypeError, ValueError):
            continue
        if number >= 0:
            return number
    return None


def _number(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number


def _signed(value: int) -> str:
    return f"{value:+d}"


def _percent(value: Any) -> Optional[str]:
    """0–1（或百分数）百分位 → 定点百分数文案，如 ``70%``；缺失 → None。"""
    fixed = defs.percentile_fixed(value)
    return None if fixed is None else f"{fixed / 100:g}%"


def _valid_exam_count(features: dict) -> Optional[int]:
    """有效考试数：优先 data_quality.valid_exam_count，回退 trend 同名字段。"""
    trend = _indicators(features).get("trend") or {}
    data_quality = (features or {}).get("data_quality") or {}
    return _count_of(data_quality.get("valid_exam_count"), trend.get("valid_exam_count"))


def _total_caliber_unapplicable(indicators: dict) -> bool:
    """教学域总分口径缺失（2026-10-18 审查修复 12.2）：B1 特征层把教学域
    总分依赖指标标 ``teaching_no_total`` → 总分依赖的事实结构性不可判。
    此处只识别 B1 词表标记，绝不自行猜测域口径。"""
    trend = indicators.get("trend") or {}
    return trend.get("missing_reason") == th.TEACHING_NO_TOTAL


def _effective_severe(imbalance: dict) -> List[str]:
    """达到连续场数的相对弱科：``severe`` 中的学科且 ``consecutive_exams``
    ≥ IMBALANCE_MIN_CONSECUTIVE；B1 输出形状不带该信息时信任 severe 本身
    （不因输出形状差异误杀）。"""
    consecutive = {
        (entry or {}).get("subject"): (entry or {}).get("consecutive_exams")
        for entry in (imbalance.get("subjects") or [])
        if isinstance(entry, dict) and (entry or {}).get("subject") is not None
    }
    effective: List[str] = []
    for subject in imbalance.get("severe") or []:
        count = consecutive.get(subject)
        if count is None or (_count_of(count) or 0) >= th.IMBALANCE_MIN_CONSECUTIVE:
            if subject not in effective:
                effective.append(subject)
    return effective


def _homework_facts_input(homework: dict):
    missing_30d = _count_of(homework.get("missing_30d"))
    streak_days = _count_of(homework.get("current_streak_days"))
    return missing_30d, streak_days


def fact_key(person_id, code, event, metric, window, source) -> str:
    """去重键（学生、事实码、事件、指标、窗口、事实来源）的稳定摘要。

    事实码进键（A5 / #7 审核修复）：段位阈值重叠时同一场会同时命中两个段位
    （如临界 400–500、薄弱 ≥450，第 480 名），两条位置事实的事件、指标、
    窗口、来源完全相同——事实码不进键会被去重静默丢掉一个位置。"""
    payload = json.dumps(
        [person_id, code, event, metric, window, source],
        ensure_ascii=False, sort_keys=True, default=str,
    )
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def _fact(
    code: str,
    kind: str,
    label: str,
    detail: str,
    *,
    person_id=None,
    metric: str,
    event: Optional[str],
    window: str,
    source: str,
    direction: Optional[str] = None,
    evidence: Optional[dict] = None,
    thresholds: Optional[dict] = None,
) -> dict:
    return {
        "code": code,
        "kind": kind,
        "label": label,
        "detail": detail,
        "direction": direction,
        "metric": metric,
        "event": event,
        "window": window,
        "source": source,
        "rules_version": RULES_VERSION,
        "evidence": evidence or {},
        "thresholds": thresholds or {},
        "legacy_types": list(FACT_LEGACY_TYPES.get(code, ())),
        "key": fact_key(person_id, code, event, metric, window, source),
    }


def _dedupe(facts: List[dict]) -> List[dict]:
    """按（学生、事实码、事件、指标、窗口、来源）去重：同一元组只保留首条。"""
    seen: set = set()
    result = []
    for fact in facts:
        if fact["key"] in seen:
            continue
        seen.add(fact["key"])
        result.append(fact)
    return result


# ────────────────────────────── 各类事实 ──────────────────────────────


def _position_facts(current_level: dict, person_id) -> List[dict]:
    """位置事实：最近一场的名次段位。只要有本场名次就输出（含单场——
    「单场第 50 只显示本场位置」）；名次不可得时不落任何段。段位阈值取
    B1 ``current_level.band_thresholds``（B1 判段位时实际使用的配置）。"""
    bands = current_level.get("bands") or {}
    main3 = current_level.get("main3") or {}
    rank = _count_of(main3.get("rank"))
    if rank is None:
        return []
    event = current_level.get("exam_key") or current_level.get("exam_name")
    exam_name = current_level.get("exam_name") or event
    band_config = current_level.get("band_thresholds") or {}
    # 本场位置的取值列如实写进正文（第三轮审核 P2）：学籍排名与年级排名参照
    # 群体不同，写成「年级名次」会误导；旧数据没有列标识时写「主三门名次」
    column_label = main3.get("rank_column_label")
    rank_word = f"主三门{column_label}" if column_label else "主三门名次"
    where = f"最近一场（{exam_name}）{rank_word}第 {rank} 名" if exam_name else f"最近一场{rank_word}第 {rank} 名"

    def span(low: str, high: str) -> Optional[str]:
        if band_config.get(low) is None or band_config.get(high) is None:
            return None
        return f"第 {band_config[low]}–{band_config[high]} 名"

    specs = (
        ("high_score", FACT_POSITION_HIGH, "高分段", lambda: f"前 {band_config.get('high_score_max')} 名" if band_config.get("high_score_max") is not None else None),
        ("critical", FACT_POSITION_CRITICAL, "临界段", lambda: span("critical_min", "critical_max")),
        ("weak", FACT_POSITION_WEAK, "薄弱段", lambda: f"第 {band_config.get('weak_min')} 名及以后" if band_config.get("weak_min") is not None else None),
    )
    facts = []
    for flag, code, label, range_of in specs:
        if not bands.get(flag):
            continue
        position = f"，位于{label}（{range_of()}）" if range_of() else f"，位于{label}"
        facts.append(
            _fact(
                code, KIND_POSITION, label, where + position,
                person_id=person_id, metric=METRIC_MAIN3_RANK, event=event,
                window="latest_exam", source=SOURCE_SCORE,
                # 命中的段位与实际取值列随证据输出：阈值重叠时两个段位各成一条
                evidence={
                    "rank": rank, "exam_name": exam_name, "band": flag,
                    "rank_column": main3.get("rank_column"),
                },
                thresholds={"band": dict(band_config)} if band_config else {},
            )
        )
    return facts


def _rank_path(comparisons: Sequence[dict]) -> str:
    """一段比较经过的名次路径，如 ``250→330→410``。"""
    if not comparisons:
        return ""
    ranks = [comparisons[0]["from_rank"]] + [item["to_rank"] for item in comparisons]
    return "→".join(str(rank) for rank in ranks)


def _gap_note(comparisons: Sequence[dict]) -> str:
    """跨断点的说明：两次有效成绩之间该生还有一场没有有效名次（缺考、
    未导入，或名次在另一列、与本次比较不同列不可得）。"""
    gaps = sum(1 for item in comparisons if not item.get("consecutive", True))
    if not gaps:
        return ""
    return f"，其中 {gaps} 次之间隔着该生无有效名次的考试（缺考、未导入或名次不可得），不构成连续场次"


def _rank_column_note(trend: dict) -> str:
    """趋势取值列的说明（A5 / #7 审核修复）：比较锁定的不是该生默认优先列、
    或有场次因只有另一列名次而未参与时，写明比较用的是哪一列（label 本身
    以「排名」结尾，不再重复）。"""
    if not trend.get("rank_column_switched") and not trend.get("rank_column_excluded"):
        return ""
    return f"，按{trend.get('rank_column_label') or '同一'}列比较"


def _rank_column_evidence(trend: dict) -> dict:
    return {
        "rank_column": trend.get("rank_column"),
        "rank_column_label": trend.get("rank_column_label"),
        "rank_column_excluded": [
            item.get("exam_key") for item in trend.get("rank_column_excluded") or []
        ],
    }


def _rank_column_summary(trend: dict) -> Optional[str]:
    """证据短句里的取值列说明：有场次因只有另一列名次未参与时点名是哪几场，
    否则只在锁定的不是默认优先列时说明按哪一列比较；默认优先列返回 None。"""
    label = trend.get("rank_column_label")
    excluded = trend.get("rank_column_excluded") or []
    if not label:
        return None
    if excluded:
        names = "、".join(
            str(item.get("exam_name") or item.get("exam_key") or "") for item in excluded
        )
        others = "、".join(sorted({
            defs.RANK_COLUMN_LABELS.get(item.get("rank_column"), str(item.get("rank_column")))
            for item in excluded
        }))
        return f"趋势按{label}列比较（{names} 只有{others}，参照群体不同，未参与名次比较）"
    if trend.get("rank_column_switched"):
        return f"趋势按{label}列比较"
    return None


def _change_facts(trend: dict, person_id) -> List[dict]:
    """变化事实：同一（事件、指标、窗口、来源）至多一条——持续与短期互斥，
    进步与下降互斥；方向单列在 ``direction``。

    序列已由 B1 锁定同一排名列（学籍排名或年级排名，不跨列相减）；锁定的
    不是默认优先列、或有场次因只有另一列名次未参与时，事实句与证据写明
    比较用的是哪一列。"""
    if trend.get("status") != "ok":
        return []
    comparisons = trend.get("adjacent_changes") or []
    streak = trend.get("streak") or {}
    consecutive = trend.get("consecutive_streak") or {}
    kind = streak.get("kind")
    count = _count_of(streak.get("count")) or 0
    consecutive_count = _count_of(consecutive.get("count")) or 0
    direction_min = _count_of(trend.get("direction_threshold")) or th.TREND_DIRECTION_MIN_CHANGE
    streak_min = _count_of(trend.get("streak_threshold")) or th.TREND_STREAK_MIN_CHANGE
    latest = trend.get("last_change") or {}
    event = latest.get("to_exam_key") or latest.get("to")
    thresholds = {"streak_rank_change": streak_min, "direction_rank_change": direction_min}
    common = dict(
        person_id=person_id, metric=METRIC_MAIN3_RANK, event=event,
        window=f"recent_{th.EVIDENCE_WINDOW_N}_points", source=SOURCE_SCORE, thresholds=thresholds,
    )
    column_note = _rank_column_note(trend)

    def change_fact(code, label, detail, run, direction):
        evidence = {
            "ranks": [int(run[0]["from_rank"])] + [int(item["to_rank"]) for item in run] if run else [],
            "comparisons": [dict(item) for item in run],
            "streak_adjacent_valid": count,
            "consecutive_streak": consecutive_count,
            "spans_gap": any(not item.get("consecutive", True) for item in run),
            **_rank_column_evidence(trend),
        }
        return _fact(code, KIND_CHANGE, label, detail, direction=direction, evidence=evidence, **common)

    if comparisons and kind in (DIRECTION_DECLINE, DIRECTION_PROGRESS):
        run = comparisons[-count:] if count else comparisons[-1:]
        word = "下降" if kind == DIRECTION_DECLINE else "进步"
        sign = -1 if kind == DIRECTION_DECLINE else 1
        if consecutive_count >= STREAK_TYPE_MIN_COUNT:
            code = FACT_SUSTAINED_DECLINE if kind == DIRECTION_DECLINE else FACT_SUSTAINED_PROGRESS
            label = "持续下降" if kind == DIRECTION_DECLINE else "持续进步"
            # 连续事实只取连续后缀：跨缺考/未导入的那次相邻有效比较不属于
            # 「连续 N 场」，文本、比较列表与名次路径都只取连续的那几段
            run = comparisons[-consecutive_count:]
            detail = (
                f"连续 {consecutive_count} 场相邻考试主三门名次{word}"
                f"（{_rank_path(run)}，每次{word} ≥{streak_min} 名）" + column_note
            )
        elif count >= STREAK_TYPE_MIN_COUNT:
            # 相邻有效比较连击跨缺考/未导入：如实说明，不写「连续 N 场」
            code = FACT_SHORT_TERM_DECLINE if kind == DIRECTION_DECLINE else FACT_PROGRESS
            label = "短期下降" if kind == DIRECTION_DECLINE else "进步"
            detail = (
                f"相邻 {count} 次有效比较主三门名次均{word}（{_rank_path(run)}）"
                + _gap_note(run) + column_note
            )
        else:
            last = comparisons[-1]
            step = sign * (last["from_rank"] - last["to_rank"])
            previous = comparisons[-2] if len(comparisons) >= 2 else None
            if kind == DIRECTION_PROGRESS and previous is not None and previous.get("direction") == DIRECTION_DECLINE:
                code, label = FACT_RECOVERY, "恢复"
                # 恢复 = 前一次下降 + 最近一次进步两段：正文与证据都取两段，
                # spans_gap 据此计算（前一段跨缺考不消失，第三轮审核 P2）
                run = comparisons[-2:]
                drop = previous["to_rank"] - previous["from_rank"]  # 名次数值变大 = 下降幅度
                detail = (
                    f"由降转升：上一次下降 {drop} 名后，最近一次进步 {step} 名"
                    f"（{_rank_path(run)}）" + _gap_note(run) + column_note
                )
            else:
                code = FACT_SHORT_TERM_DECLINE if kind == DIRECTION_DECLINE else FACT_PROGRESS
                label = "短期下降" if kind == DIRECTION_DECLINE else "进步"
                detail = (
                    f"最近一次相邻有效比较主三门名次{word} {step} 名"
                    f"（{last['from_rank']}→{last['to_rank']}）"
                    + _gap_note(comparisons[-1:]) + column_note
                )
        return [change_fact(code, label, detail, run, kind)]

    # 尾部单次变化未达连击阈值，但近几次相邻有效比较的净变化达到方向阈值
    recent = comparisons[-th.TREND_DIRECTION_RECENT_N:]
    if not recent:
        return []
    net = sum(item["from_rank"] - item["to_rank"] for item in recent)  # 正 = 进步
    direction = defs.change_direction(net, direction_min)
    if direction is None:
        return []
    improving = direction == DIRECTION_PROGRESS
    code = FACT_PROGRESS if improving else FACT_SHORT_TERM_DECLINE
    label = "进步" if improving else "短期下降"
    word = "进步" if improving else "下降"
    detail = (
        f"近 {len(recent)} 次相邻有效比较主三门名次净{word} {abs(net)} 名"
        f"（{_rank_path(recent)}，方向阈值 ≥{direction_min} 名）" + column_note
    )
    return [change_fact(code, label, detail, recent, direction)]


def _span_facts(stability: dict, person_id) -> List[dict]:
    """跨度事实：极差只描述跨度；只有方向反转证据（中等/高波动）才是波动。"""
    label = stability.get("label")
    if label not in (STABILITY_LABEL_STABLE, STABILITY_LABEL_MODERATE_VOLATILE, STABILITY_LABEL_HIGH_VOLATILE):
        return []
    value = _number(stability.get("value"))
    if value is None:
        return []
    points = stability.get("points") or []
    event = points[-1].get("exam_key") if points else None
    exam_name = points[-1].get("exam_name") if points else None
    n = _count_of(stability.get("valid_points")) or len(points)
    # 直接复用 B1 算好的百分点定点值（span_pct_point，如 0.5 = 0.5 个百分点）。
    # 不能把 0–1 的跨度先 ×100 再交给 percentile_fixed：≤1 的值会被当成 0–1
    # 百分位再放大 100 倍（0.5 个百分点被写成 50）。
    span_pp = _number(stability.get("span_pct_point"))
    if span_pp is None:
        fixed = defs.percentile_fixed(value)
        span_pp = fixed / 100 if fixed is not None else value * 100
    span_text = f"{span_pp:g}"
    where = f"最近一场（{exam_name}）" if exam_name else ""
    base = f"近 {n} 场主三门百分位跨度 {span_text} 个百分点"
    common = dict(
        person_id=person_id, metric=METRIC_MAIN3_PERCENTILE, event=event,
        window=f"recent_{th.EVIDENCE_WINDOW_N}_points", source=SOURCE_SCORE,
    )
    if label == STABILITY_LABEL_STABLE:
        return [
            _fact(
                FACT_STABLE, KIND_SPAN, "稳定", f"{where}{base}（≤{th.STABILITY_RANGE_LABELS[0][0] * 100:g}）",
                evidence={"span_pct_point": span_pp,
                          "valid_points": n, "reversal_count": stability.get("reversal_count", 0)},
                thresholds={"stable_max_range": th.STABILITY_RANGE_LABELS[0][0]},
                **common,
            )
        ]
    reversals = _count_of(stability.get("reversal_count"))
    return [
        _fact(
            FACT_VOLATILE, KIND_SPAN, "波动",
            f"{where}{base}，出现 {reversals if reversals is not None else '方向'} 次方向反转（{label}）",
            evidence={"span_pct_point": span_pp,
                      "valid_points": n, "reversal_count": reversals, "label": label},
            thresholds={"min_reversals": th.VOLATILITY_MIN_REVERSALS,
                        "min_swing_pct": th.VOLATILITY_MIN_SWING_PCT,
                        "stable_max_range": th.STABILITY_RANGE_LABELS[0][0]},
            **common,
        )
    ]


def _relative_facts(imbalance: dict, current_level: dict, person_id) -> List[dict]:
    """相对弱科事实：只采用多场可比（同科连续 ≥2 场、两侧同为年级百分位）。"""
    severe = _effective_severe(imbalance)
    if not severe:
        return []
    rows = {
        (entry or {}).get("subject"): entry
        for entry in (imbalance.get("subjects") or [])
        if isinstance(entry, dict)
    }
    main_pct = (current_level.get("main3") or {}).get("percentile")
    subject_pcts = {
        entry.get("subject"): entry.get("percentile")
        for entry in (current_level.get("subjects") or [])
        if isinstance(entry, dict)
    }
    event = current_level.get("exam_key") or current_level.get("exam_name")
    exam_name = current_level.get("exam_name") or event
    diff_threshold = defs.percentile_fixed(
        imbalance.get("diff_threshold_pct", defs.SUBJECT_WEAKNESS_PCT_DIFF * 100)
    )
    facts = []
    for subject in severe:
        row = rows.get(subject) or {}
        gap = (
            defs.pct_point_diff(subject_pcts.get(subject), main_pct)
            if subject_pcts.get(subject) is not None and main_pct is not None
            else _number(row.get("diff_pct_point"))
        )
        consecutive = _count_of(row.get("consecutive_exams"))
        subject_text, main_text = _percent(subject_pcts.get(subject)), _percent(main_pct)
        head = (
            f"{subject} 相对主三门弱 {gap:g} 个百分点"
            if gap is not None
            else f"{subject} 相对主三门偏弱（差距不可得）"
        )
        if subject_text and main_text:
            where = f"{exam_name}：" if exam_name else ""
            head += f"（{where}前 {subject_text} vs 主三门 {main_text}）"
        # 例：数学 相对主三门弱 20 个百分点（合成四测：前 72% vs 主三门 52%），最近连续 2 场
        detail = head if consecutive is None else f"{head}，最近连续 {consecutive} 场"
        facts.append(
            _fact(
                FACT_RELATIVE_WEAKNESS, KIND_RELATIVE, "相对偏弱", detail,
                person_id=person_id, metric=f"subject:{subject}|total:主三门",
                event=event, window="consecutive_exams", source=SOURCE_SCORE,
                evidence={"subject": subject, "diff_pct_point": gap, "consecutive_exams": consecutive,
                          "subject_percentile": subject_pcts.get(subject), "main3_percentile": main_pct,
                          "basis": imbalance.get("basis", "grade_percentile")},
                thresholds={"diff_pct_point": (diff_threshold or 0) / 100,
                            "min_consecutive": th.IMBALANCE_MIN_CONSECUTIVE},
            )
        )
    return facts


def _homework_facts(homework: dict, person_id) -> List[dict]:
    """作业事实：描述已观察到的作业异常，不预测成绩；字段缺失不判、不按 0。"""
    missing_30d, streak_days = _homework_facts_input(homework)
    facts = []
    if missing_30d is not None and missing_30d >= th.HOMEWORK_RISK_30D:
        facts.append(
            _fact(
                FACT_HOMEWORK_MISSING, KIND_HOMEWORK, "作业缺交",
                f"近 30 天缺交 {missing_30d} 次",
                person_id=person_id, metric="homework:missing", event=None, window="30d",
                source=SOURCE_HOMEWORK,
                evidence={"missing_30d": missing_30d},
                thresholds={"missing_30d": th.HOMEWORK_RISK_30D, "window_days": th.HOMEWORK_WINDOW_30D},
            )
        )
    if streak_days is not None and streak_days >= th.HOMEWORK_RISK_STREAK_DAYS:
        facts.append(
            _fact(
                FACT_HOMEWORK_STREAK, KIND_HOMEWORK, "连续缺交",
                f"当前连续缺交 {streak_days} 天",
                person_id=person_id, metric="homework:streak", event=None, window="current_streak",
                source=SOURCE_HOMEWORK,
                evidence={"current_streak_days": streak_days},
                thresholds={"streak_days": th.HOMEWORK_RISK_STREAK_DAYS},
            )
        )
    return facts


# ────────────────────────────── 历史类型兼容 ──────────────────────────────


def legacy_types_of(facts: Sequence[dict]) -> List[str]:
    """事实 → 历史类型名（旧筛选兼容口径；顺序仅沿用历史展示序，不代表优先级）。

    「综合风险型」只在这里保留为筛选口径（≥2 个风险维度），不进入任何标签。"""
    codes = {fact["code"] for fact in facts}

    def has(*candidates: str) -> bool:
        return any(code in codes for code in candidates)

    names: set = set()
    declining = has(*DECLINE_FACT_CODES)
    improving = has(FACT_PROGRESS, FACT_RECOVERY, FACT_SUSTAINED_PROGRESS)
    homework = has(*HOMEWORK_FACT_CODES)
    if has(FACT_SUSTAINED_PROGRESS):
        names.add(TYPE_CONTINUOUS_PROGRESS)
    if has(FACT_SHORT_TERM_DECLINE):
        names.add(TYPE_SHORT_TERM_DECLINE)
    if has(FACT_SUSTAINED_DECLINE):
        names.add(TYPE_CONTINUOUS_DECLINE)
    if has(FACT_RELATIVE_WEAKNESS):
        names.add(TYPE_IMBALANCE)
    if homework:
        names.add(TYPE_HOMEWORK_RISK)
    if has(FACT_POSITION_CRITICAL):
        if declining:
            names.add(TYPE_CRITICAL_DECLINE)
        elif improving:
            names.add(TYPE_CRITICAL_RISING)
        elif has(FACT_STABLE):
            names.add(TYPE_STABLE_CRITICAL)
    if has(FACT_POSITION_HIGH):
        volatile_high = any(
            fact["code"] == FACT_VOLATILE
            and (fact.get("evidence") or {}).get("label") == STABILITY_LABEL_HIGH_VOLATILE
            for fact in facts
        )
        if volatile_high:
            names.add(TYPE_HIGH_VOLATILE)
        elif has(FACT_STABLE) and not declining and not has(FACT_RELATIVE_WEAKNESS):
            names.add(TYPE_STABLE_EXCELLENT)
    if sum(1 for group in LEGACY_COMPOSITE_FACES if has(*group)) >= 2:
        names.add(TYPE_COMPOSITE_RISK)
    return [name for name in LEGACY_TYPE_ORDER if name in names]


def _projected_types(legacy: Sequence[str]) -> List[str]:
    """兼容投影里实际显示的历史类型名：综合风险型不再出现；「临界下滑 /
    临界上升」是位置 + 变化的派生组合，对应变化事实已有类型名时不重复成标签。"""
    hidden = {TYPE_COMPOSITE_RISK}
    if TYPE_CONTINUOUS_DECLINE in legacy or TYPE_SHORT_TERM_DECLINE in legacy:
        hidden.add(TYPE_CRITICAL_DECLINE)
    if TYPE_CONTINUOUS_PROGRESS in legacy:
        hidden.add(TYPE_CRITICAL_RISING)
    return [name for name in legacy if name not in hidden]


def _basis_for(type_name: str, facts: Sequence[dict]) -> str:
    """历史类型名的可解释依据：支撑它的事实句（按事实输出顺序拼接）。"""
    codes = LEGACY_TYPE_FACT_CODES.get(type_name, ())
    details = [fact["detail"] for fact in facts if fact["code"] in codes]
    return "；".join(details) if details else type_name


def _legacy_evidence(shown: Sequence[str], facts: Sequence[dict]) -> List[dict]:
    return [{"type": name, "basis": _basis_for(name, facts)} for name in shown]


def _thresholds_snapshot(trend: dict, band_config: Optional[dict]) -> dict:
    trend_values = {}
    for key, field in (("direction_rank_change", "direction_threshold"), ("streak_rank_change", "streak_threshold")):
        value = _count_of(trend.get(field))
        if value is not None:
            trend_values[key] = value
    return th.rule_thresholds(band_config, trend_values)


def _evidence_counts(features: dict, trend: dict, stability: dict) -> dict:
    return {
        "valid_exam_count": _valid_exam_count(features),
        "trend_valid_points": _count_of(trend.get("valid_points"), trend.get("valid_exam_count")),
        "trend_comparison_count": _count_of(trend.get("comparison_count")),
        "trend_gap_comparisons": _count_of(trend.get("gap_comparisons")),
        "consecutive_streak": dict(trend.get("consecutive_streak") or {"kind": None, "count": 0}),
        "stability_valid_points": _count_of(stability.get("valid_points")),
        "stability_reversal_count": _count_of(stability.get("reversal_count")),
        # 趋势比较实际取值的名次列（学籍排名 / 年级排名）；偏离默认优先列时如实标明
        "rank_column": trend.get("rank_column"),
        "rank_column_label": trend.get("rank_column_label"),
        "rank_column_switched": bool(trend.get("rank_column_switched")),
        "rank_column_note": _rank_column_summary(trend),
    }


# ────────────────────────────── 服务入口 ──────────────────────────────


def classify_student(features: dict) -> dict:
    """按可查证事实判定（纯函数，输入 = B1 单生 features JSON；签名冻结，
    三处消费端——单生端点、班级汇总、AI 工具——同参同果）。

    返回：{person_id, calc_version, rules_version, facts, legacy_types,
    main_type, secondary_tags, evidence, classification_status, thresholds,
    evidence_counts}。``facts`` 是唯一判定输出，可并列；其余历史类型字段
    仅为兼容投影。每条事实都引用具体 B1 输出值（名次、场次、百分点、阈值），
    解释力来自数值，不依赖英文字段路径。"""
    indicators = _indicators(features)
    current_level = indicators.get("current_level") or {}
    trend = indicators.get("trend") or {}
    stability = indicators.get("stability") or {}
    imbalance = indicators.get("imbalance") or {}
    homework = indicators.get("homework_behavior") or {}
    person_id = (features or {}).get("person_id")

    valid_exam_count = _valid_exam_count(features)
    insufficient = valid_exam_count is None or valid_exam_count < 2

    facts: List[dict] = []
    # 位置事实只要本场有名次就输出（含单场：只显示本场位置）
    facts += _position_facts(current_level, person_id)
    if not insufficient:
        facts += _change_facts(trend, person_id)
        facts += _span_facts(stability, person_id)
        facts += _relative_facts(imbalance, current_level, person_id)
    # 作业事实不依赖考试数（规则 10：描述已观察到的作业异常），与成绩事实并列
    facts += _homework_facts(homework, person_id)
    facts = _dedupe(facts)

    legacy = legacy_types_of(facts)
    shown = _projected_types(legacy)
    # 作业事实在兼容投影里只对应「作业风险型」
    homework_shown = [name for name in shown if name == TYPE_HOMEWORK_RISK]

    if insufficient:
        # 有效考试 < 2：不判趋势/稳定性/相对弱科（位置事实照常给）；作业事实
        # 以次标签如实呈现（规则 10「仅次标签或数据充分可主」），主类型 null
        shown = homework_shown
        status = "insufficient_data"
    elif _total_caliber_unapplicable(indicators):
        shown = homework_shown
        status = "not_computable"
    else:
        status = "classified"
    evidence = _legacy_evidence(shown, facts)
    if status == "insufficient_data":
        shown_valid = valid_exam_count if valid_exam_count is not None else "未知"
        evidence.append(
            {
                "type": "数据不足",
                "basis": (
                    f"有效考试 {shown_valid} 场（不足 2 场），趋势/稳定性/相对弱科不判；"
                    "有本场名次时只显示本场位置"
                ),
            }
        )
        main_type, secondary_tags = None, list(shown)
    elif status == "not_computable":
        evidence.append(
            {
                "type": "类型不可计算",
                "basis": (
                    "教学域只存任教学科，无总分口径，段位/趋势/稳定性/偏科类"
                    "事实不可计算（不跨域取数）；作业事实仍按作业数据判定"
                ),
            }
        )
        main_type = TYPE_HOMEWORK_RISK if homework_shown else None
        secondary_tags = []
    else:
        main_type = shown[0] if shown else None
        secondary_tags = shown[1:]

    return {
        "person_id": person_id,
        "calc_version": CALC_VERSION,
        "rules_version": RULES_VERSION,
        "facts": facts,
        "legacy_types": legacy,
        "main_type": main_type,
        "secondary_tags": secondary_tags,
        "evidence": evidence,
        "classification_status": status,
        "thresholds": _thresholds_snapshot(
            trend, current_level.get("band_thresholds") or {}
        ),
        "evidence_counts": _evidence_counts(features or {}, trend, stability),
    }
