"""P1 诊断阈值常量（契约 docs/diagnosis-roadmap/p1-contracts.md §4，B1 建、B2/B3 import）。

命名与默认值遵循契约 §4；改动阈值不改 calc_version（§0.5）。
B2（类型引擎）/B3（变化分解）一律从本模块 import，不得自带副本；
下方「B1 附加常量」是 §2 输出形状需要、但 §4 清单未列出的版本化标注，
随本模块一并发布，B2/B3 可直接复用。A5（#7）的规则版本、统一比较窗口与
波动证据常量见文末，随每条判定输出。
"""

from typing import Optional

# ── 契约 §4 常量 ──────────────────────────────────────────────

STABILITY_WINDOW_N = 5            # 稳定性窗口场次
STABILITY_MIN_POINTS = 3
STABILITY_RANGE_LABELS = ((0.10, "稳定"), (0.25, "中等波动"))  # 幅度分档：仅在有方向反转时用于「中等/高波动」
TREND_DIRECTION_MIN_CHANGE = 80   # 近三次净名次变化及回看展示默认阈值
TREND_STREAK_MIN_CHANGE = 50      # 连续进退步每一次的默认阈值
HOMEWORK_RISK_30D = 3             # 30 天缺交次数阈值
HOMEWORK_RISK_STREAK_DAYS = 2     # 当前连缺天数阈值
IMBALANCE_MIN_CONSECUTIVE = 2     # 偏科连续场数
CHANGE_DECOMPOSITION_TOP_N = 3    # B3 主要变化科目数
CLASS_GROUP_MIN_SIZE = 3          # B3 班级分组最小样本

# ── B1 附加常量（§2 输出形状的版本化标注，供 B2/B3 复用） ─────────

CALC_VERSION = "p1-v1"            # 所有诊断输出携带的口径版本（§0.5）
STABILITY_STATISTIC = "range"     # 稳定性统计量：主三门百分位极差（版本化）
TREND_DIRECTION_RECENT_N = 3      # direction_recent 回看的相邻变化次数（近 2-3 次）
HOMEWORK_WINDOW_7D = 7            # 作业行为近窗（天，含当日）
HOMEWORK_WINDOW_30D = 30          # 作业行为远窗（天，含当日）

# 教学域总分口径缺失的 missing_reason 专用词（2026-10-18 审查修复 12.2）：
# 教学域独立来源只存任教学科、绝无总分行，段位/趋势/稳定性/偏科等
# 总分依赖指标结构性不可算——用本词区分「数据没导」(no_main3_row) 与
# 「口径本来就不适用」(teaching_no_total)，B2 类型引擎据此把总分依赖的
# 学生类型标为不可计算。班主任域不使用本词（行为不变）。
TEACHING_NO_TOTAL = "teaching_no_total"

# ── A5（#7）可查证事实口径：规则版本、统一比较窗口与波动证据 ─────────
# 这些常量随每条判定输出（rules_version / thresholds / evidence），供教师
# 回看与反馈；改动任一阈值或规则须同步提升 RULES_VERSION。

RULES_VERSION = "facts-v1"            # 事实规则版本（与 calc_version 分开：口径形状不变，规则变则版本变）
EVIDENCE_WINDOW_N = 5                # 趋势/稳定性统一比较窗口：最近 5 个有效点（至多 4 次相邻有效比较）
VOLATILITY_MIN_REVERSALS = 1         # 判「波动」所需的方向反转次数；极差只描述跨度
VOLATILITY_MIN_SWING_PCT = 0.05      # 百分位反转的幅度证据：相邻两段各 ≥ 5 个百分点

STABILITY_LABEL_INSUFFICIENT = "数据不足"
STABILITY_LABEL_UNIDIRECTIONAL = "单向变化"
STABILITY_LABEL_HIGH_VOLATILE = "高波动"

# ── B4（#11）目标线口径：规则版本与跨线迁移窗口常量 ─────────────────
# 目标线（ws_goal_line）是独立存储，不进通用阈值表（AnalysisConfig /
# DiagnosisThresholdConfig）；业务分段不自动升级成个人目标。

GOAL_RULES_VERSION = "goal-v1"        # 目标线判定规则版本（随每次输出）
GOAL_MIGRATION_MIN_STREAK = 2         # 「持续达到/持续未达」所需连续场次
GOAL_LABEL_NEWLY_MET = "新进入"
GOAL_LABEL_SUSTAINED_MET = "持续达到"
GOAL_LABEL_RECOVERED = "恢复达标"
GOAL_LABEL_JUST_FELL_OUT = "刚掉出目标线"
GOAL_LABEL_SUSTAINED_BELOW = "连续未达标"
GOAL_STATE_MET = "met"                # 达标（等于线也算达标）
GOAL_STATE_CRITICAL = "critical"      # 临界带内未达
GOAL_STATE_BELOW = "below"            # 未达（临界带外）
GOAL_STATE_NOT_COMPARABLE = "not_comparable"


def get_trend_thresholds(db) -> dict:
    """读取全局自定义值；无行时使用出厂默认，始终以当前请求的会话读取。"""
    from app.db.models import DiagnosisThresholdConfig

    row = db.get(DiagnosisThresholdConfig, 1)
    defaults = {
        "direction_rank_change": TREND_DIRECTION_MIN_CHANGE,
        "streak_rank_change": TREND_STREAK_MIN_CHANGE,
    }
    values = defaults if row is None else {
        "direction_rank_change": row.direction_rank_change,
        "streak_rank_change": row.streak_rank_change,
    }
    return {**values, "defaults": defaults, "is_default": values == defaults}


def stability_label(range_value: float, reversal_count: int = 0) -> str:
    """主三门百分位极差 → 稳定性标签（§4 STABILITY_RANGE_LABELS 只提供幅度分档）。

    极差只描述跨度：跨度 ≤0.10 一律「稳定」；跨度 >0.10 时，只有出现方向
    反转（reversal_count ≥ VOLATILITY_MIN_REVERSALS）才按幅度分「中等波动」
    （≤0.25）与「高波动」（>0.25），否则是「单向变化」——单调改善或单调
    下滑不判波动（340→260→180 只判改善）。"""
    stable_upper, stable_label = STABILITY_RANGE_LABELS[0]
    if range_value <= stable_upper:
        return stable_label
    if reversal_count < VOLATILITY_MIN_REVERSALS:
        return STABILITY_LABEL_UNIDIRECTIONAL
    for upper, label in STABILITY_RANGE_LABELS:
        if range_value <= upper:
            return label
    return STABILITY_LABEL_HIGH_VOLATILE


def percentile_reversals(fixed_points) -> int:
    """百分位序列（定点整数、时间升序）相邻变化的方向反转次数。

    变化 = 上一次 − 本次，正数 = 前% 变小 = 改善；相邻两个变化一进一退
    且两段各 ≥ VOLATILITY_MIN_SWING_PCT 才计 1 次。"""
    from app.analysis.definitions import percentile_fixed, reversal_count

    changes = [fixed_points[i - 1] - fixed_points[i] for i in range(1, len(fixed_points))]
    return reversal_count(changes, percentile_fixed(VOLATILITY_MIN_SWING_PCT))


def rule_thresholds(band_config: Optional[dict] = None, trend: Optional[dict] = None) -> dict:
    """当前生效的规则阈值快照（随判定输出，供回看与反馈）。trend 为
    get_trend_thresholds 的返回值；缺省用出厂值。"""
    trend = trend or {}
    snapshot = {
        "trend_direction_rank_change": trend.get(
            "direction_rank_change", TREND_DIRECTION_MIN_CHANGE
        ),
        "trend_streak_rank_change": trend.get("streak_rank_change", TREND_STREAK_MIN_CHANGE),
        "trend_direction_recent_n": TREND_DIRECTION_RECENT_N,
        "evidence_window_n": EVIDENCE_WINDOW_N,
        "stability_window_n": STABILITY_WINDOW_N,
        "stability_min_points": STABILITY_MIN_POINTS,
        "stability_stable_max_range": STABILITY_RANGE_LABELS[0][0],
        "stability_high_volatile_above": STABILITY_RANGE_LABELS[-1][0],
        "volatility_min_reversals": VOLATILITY_MIN_REVERSALS,
        "volatility_min_swing_pct": VOLATILITY_MIN_SWING_PCT,
        "imbalance_min_consecutive": IMBALANCE_MIN_CONSECUTIVE,
        "homework_risk_30d": HOMEWORK_RISK_30D,
        "homework_risk_streak_days": HOMEWORK_RISK_STREAK_DAYS,
    }
    if band_config:
        snapshot["band"] = {
            key: band_config.get(key)
            for key in ("high_score_max", "critical_min", "critical_max", "weak_min")
        }
    return snapshot
