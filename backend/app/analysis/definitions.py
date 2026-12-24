"""P0-A1 统一分析口径：新旧两条分析路径共用的概念定义（唯一实现）。

背景：项目存在两条分析路径——旧版 app/analysis/router.py + rank_metrics.py
（挂载 /api，见 app/main.py）与新版 app/api/analysis.py（/api/v1）。P0 要求
同一分析概念两处不得各算各的、输出冲突数值：判定逻辑一律收敛到本模块，
两条路径只做取数与展示。对照清单见 docs/diagnosis-roadmap/p0-definitions.md。

统一口径（阈值为 app/analysis/config.py 的出厂常量，段位阈值运行时读
AnalysisConfig）：

- 年级名次 resolve_year_rank：按学籍代码选列（2026-10-24）——学籍=1
  取学籍名次（缺时用年级名次补）；学籍为已知非 1 整数只认年级名次
  （旧表给借读类学生填的学籍名次是小圈子名次，绝不回退）；学籍未采集
  （None）维持学籍名次优先回退年级名次。两列皆缺 → None（名次不可得）。
  绝不以「百分位 × 人数」推算名次，也不允许 9999/999999 之类哨兵值
  冒充最弱名次。
- 名次比较锁定同一取值列 lock_rank_column：逐场解析的值可能一场取学籍
  排名、另一场取年级排名（参照群体不同），跨列相减会把进步写成下降。
  趋势/极差/波动等名次序列在进入比较窗口前先锁定一列（最近一场可用、
  窗口内有效点最多），只取同一列的值相减；锁定列缺失的场次不进序列。
- 进退步 progress_issue：名次差 = 上一次名次 − 本次名次（名次数值变小
  = 正数 = 进步）；≥ PROGRESS_RANK_THRESHOLD(80) 判「明显进步」，
  ≤ −PROGRESS_RANK_THRESHOLD 判「明显退步」。任一场名次缺失不判。
- 波动 volatility_issue：极差只描述跨度（A5 / #7）。最近 ≥ min_points(3) 场有效
  名次的极差（max − min）≥ VOLATILITY_RANK_THRESHOLD(120)，**且**相邻变化出现
  方向反转（一进一退，两段各 ≥ VOLATILITY_MIN_SWING_RANK(50) 名）才判
  「波动风险」。单调改善或单调下滑只判方向，不判波动；不足 3 场不判。
- 偏科 subject_weakness_subjects：单科年级百分位 − 主三门年级百分位
  ≥ SUBJECT_WEAKNESS_PCT_DIFF(0.20)。百分点一律先定点化（percentile_fixed）
  再比较，70/50、60/40、50/30 三组恰差 20 个百分点判定一致。任一侧百分位
  缺失不判（缺考不残留上次百分位）；两侧必须同为年级百分位，等级分不得
  与百分位相减。
- 稳定优秀 stable_high_issue：高分段 且 有效名次点 ≥ 3 场 且极差 < 120。
  单场或不足 3 场只显示本场位置，不判稳定。
- 段位 band_flags / band_issues：AnalysisConfig 的年级名次阈值
  （高分 1–high_score_max、临界 critical_min–critical_max、薄弱
  ≥ weak_min）。名次不可得时不落任何段——绝不把缺名次学生按哨兵名次
  落进薄弱段，也绝不把名次阈值当分数比较（v2.1/F10）。
- 分箱 percentile_bin / rank_bin / grade_score_bin：两条路径的排名频次
  统计共用同一分箱边界与 bin key；展示文案（label）允许按前端代次不同，
  但分箱数值必须一致。
- 班内名次 min_ranks：同分同名次（min-rank，1,2,2,4）；None 不参与名次，
  该 key 名次为 None。
- 名次区间筛选：只按真实名次（resolve_year_rank）过滤；名次不可得的
  学生不进结果，由 metric_note 明确标注缺失，不按百分位换算补位。
  （2026-10-24 起名次类统计不再按「学籍=1」过滤人口——有效名次本身
  已按学籍代码选列，学籍非 1 且无年级名次的学生自然不进名次统计。）

跨学年趋势：结构上按学年/年级分组陈列（新版 trends 端点按学年分组，
旧版画像按年级排序输出），不做任何跨学年连算的进退步/波动结论；
进退步与波动判定只在同一年度内的相邻考试间进行。
"""

import math
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from app.analysis.config import (
    PROGRESS_RANK_THRESHOLD,
    SUBJECT_WEAKNESS_PCT_DIFF,
    VOLATILITY_MIN_SWING_RANK,
    VOLATILITY_RANK_THRESHOLD,
)

# ── 学科与分箱常量（旧 rank_metrics 与新 api/analysis 共用同一份）──
BASE_SUBJECTS = ["语文", "数学", "英语"]
ELECTIVE_SUBJECTS = ["物理", "化学", "生物", "政治", "历史", "地理"]
ALL_SUBJECTS = BASE_SUBJECTS + ELECTIVE_SUBJECTS

PERCENTILE_BINS = [
    ("p0_20", "前20%", 0.0, 0.2),
    ("p20_40", "20%-40%", 0.2, 0.4),
    ("p40_60", "40%-60%", 0.4, 0.6),
    ("p60_80", "60%-80%", 0.6, 0.8),
    ("p80_100", "后20%", 0.8, 1.0),
]
GRADE_SCORE_VALUES = [70, 67, 64, 61, 58, 55, 52, 49, 46, 43, 40]
GRADE_SCORE_SEPARATOR_AFTER = {67, 58, 49, 43}
GRADE_SCORE_BINS = [
    (f"g{score}", f"{score}分", score, score in GRADE_SCORE_SEPARATOR_AFTER)
    for score in GRADE_SCORE_VALUES
]

# 每档名次宽度（排名频次/名次分布的 40 名一档）
RANK_BIN_WIDTH = 40

# 段位判定输出文案（重点关注 issues 与段位分布共用）
ISSUE_PROGRESS = "明显进步"
ISSUE_REGRESSION = "明显退步"
ISSUE_VOLATILE = "波动风险"
ISSUE_CRITICAL = "临界段"
ISSUE_WEAK = "薄弱段"
ISSUE_STABLE_EXCELLENT = "稳定优秀"


# ── 展示列序常量与排序助手（2026-10-22 用户拍板的列序规则）──
# 明细表 / 单场统计 / 学生档案的学科与总分列不再按字母序（旧 sorted()
# 会把「化学、历史、地理、政治、数学…」排前面），统一按本规范序输出：
# 学科 = 语文、数学、英语在前，六选科在后按 物理、化学、生物、政治、
# 历史、地理；总分 = 高一 主三门、五门、九门，高二/高三 +3、主三门、3+3。
CANONICAL_SUBJECT_ORDER = ["语文", "数学", "英语", "物理", "化学", "生物", "政治", "历史", "地理"]

_SUBJECT_ORDER_INDEX = {name: index for index, name in enumerate(CANONICAL_SUBJECT_ORDER)}

_GRADE_TOTAL_ORDER = {
    1: ("主三门", "五门", "九门"),
    2: ("+3", "主三门", "3+3"),
    3: ("+3", "主三门", "3+3"),
}


def order_subjects(names) -> List[str]:
    """学科展示列序（唯一口径，2026-10-22 拍板）：语数英在前、六选科
    在后按规范序排列；未知学科排在已知之后（按名称排序保证确定性）。"""
    items = list(names)
    seen = set(items)
    known = [name for name in CANONICAL_SUBJECT_ORDER if name in seen]
    unknown = sorted(name for name in items if name not in _SUBJECT_ORDER_INDEX)
    return known + unknown


def order_totals(names, grade) -> List[str]:
    """总分口径展示列序（唯一口径，2026-10-22 拍板）：grade==1 →
    主三门、五门、九门；grade in (2, 3) → +3、主三门、3+3；其他/None
    （年级未知，如 legacy 事实无考试事件）→ 保持既有 sorted() 字母序
    行为；未知口径排已知之后（按名称排序保证确定性）。"""
    items = list(names)
    preferred = _GRADE_TOTAL_ORDER.get(grade)
    if preferred is None:
        return sorted(items)
    seen = set(items)
    known = [name for name in preferred if name in seen]
    unknown = sorted(name for name in items if name not in set(preferred))
    return known + unknown


def normalized_percentile(value: Optional[float]) -> Optional[float]:
    """百分位归一化：0–1 原样返回，(1, 100] 按百分数 ÷100 成 0–1；
    负值、>100、NaN/Inf、布尔视为无效返回 None（绝不截断洗白成 0 或 1）。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number < 0 or number > 100:
        return None
    if number > 1:
        number /= 100
    return number


# ── A5（#7）定点精度、方向与多场证据：新旧两条路径共用的唯一实现 ──

# 百分位定点精度：0–1 口径保留 4 位小数，即精确到 0.01 个百分点。
PERCENTILE_FIXED_DECIMALS = 4
_PERCENTILE_FIXED_UNIT = Decimal(1).scaleb(-PERCENTILE_FIXED_DECIMALS)

DIRECTION_PROGRESS = "进步"
DIRECTION_DECLINE = "退步"


def percentile_fixed(value: Optional[float]) -> Optional[int]:
    """百分位定点化（唯一口径）：归一化到 0–1 后按 PERCENTILE_FIXED_DECIMALS
    四舍五入成整数，单位 = 0.01 个百分点（7000 = 年级前 70%）。百分位的
    比较与相减一律先用本函数，杜绝 0.7−0.5=0.1999… 这类浮点误差。
    缺失/非法 → None（不转 0）。"""
    percentile = normalized_percentile(value)
    if percentile is None:
        return None
    quantized = Decimal(repr(float(percentile))).quantize(
        _PERCENTILE_FIXED_UNIT, rounding=ROUND_HALF_UP
    )
    return int(quantized.scaleb(PERCENTILE_FIXED_DECIMALS))


def pct_point_diff(subject_percentile, base_percentile) -> Optional[float]:
    """单科百分位 − 基准百分位的百分点定点值（保留 2 位小数，正值 = 该科更弱）。

    两侧必须同为年级百分位——等级分不得与百分位相减，调用方只传
    grade_percentile。任一侧缺失 → None（缺考不残留）。"""
    subject_fixed = percentile_fixed(subject_percentile)
    base_fixed = percentile_fixed(base_percentile)
    if subject_fixed is None or base_fixed is None:
        return None
    return (subject_fixed - base_fixed) / 100


def change_direction(change: Optional[int], min_change: int) -> Optional[str]:
    """相邻变化的方向（唯一口径）：change = 上一次值 − 本次值（名次数值
    变小 = 正 = 进步）。|change| ≥ min_change 才构成「进步/退步」，否则
    None（未达阈值，不构成方向）。"""
    if change is None:
        return None
    if change >= min_change:
        return DIRECTION_PROGRESS
    if change <= -min_change:
        return DIRECTION_DECLINE
    return None


def reversal_count(changes: Sequence[Optional[int]], min_swing: int) -> int:
    """方向反转次数（唯一口径）：相邻两个变化一进一退，且两段幅度均
    ≥ min_swing，计 1 次。极差只描述跨度，是否「反复」由本函数给证据；
    单调改善或单调下滑恒为 0。"""
    count = 0
    for previous, current in zip(changes, changes[1:]):
        if not previous or not current:
            continue
        if previous * current < 0 and min(abs(previous), abs(current)) >= min_swing:
            count += 1
    return count


# ── 名次取值列（A5 / #7 审核修复：同一名次比较序列只锁定一列）──
# 学籍排名与年级排名的参照群体不同，跨列相减会把进步写成下降。列标识与
# 学籍档案趋势（#28 的 resolve_year_rank_detail）保持同一取值。
RANK_COLUMN_XUEJI = "xueji_rank"
RANK_COLUMN_GRADE = "grade_rank"
RANK_COLUMN_LABELS = {
    RANK_COLUMN_XUEJI: "学籍排名",
    RANK_COLUMN_GRADE: "年级排名",
}


def year_rank_columns(xueji: Optional[int] = None) -> Tuple[str, ...]:
    """名次取值列的优先序（``resolve_year_rank`` 的选列规则，唯一口径）：
    学籍为已知非 1 整数 → 只认年级排名；学籍=1 或未采集 → 学籍排名优先、
    年级排名补充。序首即该生默认优先列。"""
    if xueji is not None and int(xueji) != 1:
        return (RANK_COLUMN_GRADE,)
    return (RANK_COLUMN_XUEJI, RANK_COLUMN_GRADE)


def _clean_rank_candidate(candidate) -> Optional[int]:
    """名次候选值清洗：非正数、非整数、NaN/Inf 或布尔的非法值 → None。"""
    if candidate is None or isinstance(candidate, bool):
        return None
    try:
        num = float(candidate)
    except (TypeError, ValueError):
        return None
    if math.isfinite(num) and num.is_integer() and int(num) >= 1:
        return int(num)
    return None


def resolve_year_rank(
    xueji_rank: Optional[int],
    grade_rank: Optional[int],
    xueji: Optional[int] = None,
) -> Optional[int]:
    """年级名次解析（唯一口径，2026-10-24 起按学籍代码选列）：

    - 学籍=1（闵中）→ 学籍名次优先，缺时用年级名次补；
    - 学籍为已知非 1 整数（2/3/4 等借读类）→ 只认年级名次，绝不回退
      学籍名次（学校旧表给这类学生填的是小圈子名次，非全年级口径）；
    - 学籍未采集（None）→ 维持历史行为：学籍名次优先、缺则年级名次
      （未采集不倒退为空，重导填上学籍代码后自动按上两条归位）。

    候选值为非正数、非整数、NaN/Inf 或布尔的非法值跳过。两者皆缺返回 None
    （名次不可得）。调用方必须把 None 当「缺失」处理：不落段、不进名次区间、
    不参与进退步/波动，绝不编造名次。"""
    columns = year_rank_columns(xueji)
    for column in columns:
        rank = _clean_rank_candidate(
            xueji_rank if column == RANK_COLUMN_XUEJI else grade_rank
        )
        if rank is not None:
            return rank
    return None


def year_rank_column(
    xueji_rank: Optional[int],
    grade_rank: Optional[int],
    xueji: Optional[int] = None,
) -> Optional[str]:
    """``resolve_year_rank`` 实际取值的那一列（``xueji_rank`` / ``grade_rank``）；
    名次不可得 → None。两列都有值时返回优先序在前的列，与解析结果一致。"""
    for column in year_rank_columns(xueji):
        if _clean_rank_candidate(
            xueji_rank if column == RANK_COLUMN_XUEJI else grade_rank
        ) is not None:
            return column
    return None


def lock_rank_column(
    points: Sequence[Tuple[Any, Optional[int], Optional[int]]],
    xueji: Optional[int] = None,
    window_n: Optional[int] = None,
) -> Dict[str, Any]:
    """为同一名次比较序列锁定同一取值列（A5 / #7 审核修复）。

    ``resolve_year_rank`` 是逐场选列：某场缺学籍排名时用年级排名补。逐场
    解析的值放进同一个序列再相减，就会跨参照群体比较（学籍排名 310 对年级
    排名 440，进步被写成下降）。本函数在进入比较窗口**之前**锁定一列，窗口
    内所有点只取这一列，序列里任意两点都可比；方向、连续性、首末差与事实
    证据都基于这一份序列。

    ``points`` 按时间升序，每项 ``(考试键, 学籍排名, 年级排名)``，只放有有效
    成绩的考试（缺考/非法原始分的残留名次由调用方先行屏蔽）。选列规则：

    1. 锁定列必须是最近一个有效点上可用的列（「最近一场」一定在序列里）；
    2. 候选列中取窗口内有效点最多的一列（同样可比时保留更多证据）；
    3. 并列时按 ``year_rank_columns`` 的优先序（学籍=1 或未采集：学籍排名）。

    返回 ``{"column", "label", "points", "sequence", "excluded", "total_points",
    "usable_points"}``：``points`` 是锁定列的 ``(考试键, 名次)`` 序列（``window_n``
    给定时只保留最近 ``window_n`` 个点，供比较窗口使用）；``sequence`` 是锁定列
    的全年 ``(考试键, 名次)`` 序列（「锁定列后单独扩展历史」——极差、有效考试数
    等覆盖全年的统计量从这里取，列与窗口内一致）；``excluded`` 列出有另一列
    名次、但锁定列缺失而未进序列的考试 ``(考试键, 该场可用的另一列)``；
    ``usable_points`` 是任一可用列有名次的总场数。无可比点时 ``column`` 为 None。"""
    columns = year_rank_columns(xueji)
    usable: List[Tuple[Any, Dict[str, int]]] = []
    for key, xueji_rank, grade_rank in points:
        available: Dict[str, int] = {}
        for column in columns:
            rank = _clean_rank_candidate(
                xueji_rank if column == RANK_COLUMN_XUEJI else grade_rank
            )
            if rank is not None:
                available[column] = rank
        if available:
            usable.append((key, available))
    if not usable:
        return {
            "column": None, "label": None, "points": [], "sequence": [], "excluded": [],
            "total_points": 0, "usable_points": 0,
        }

    best_column, best_sequence, best_tail = None, [], []
    for column in (c for c in columns if c in usable[-1][1]):
        sequence = [(key, avail[column]) for key, avail in usable if column in avail]
        tail = sequence[-window_n:] if window_n else sequence
        if len(tail) > len(best_tail):
            best_column, best_sequence, best_tail = column, sequence, tail

    excluded = [
        (key, other)
        for key, avail in usable
        if best_column not in avail
        for other in columns
        if other in avail
    ]
    return {
        "column": best_column,
        "label": RANK_COLUMN_LABELS[best_column],
        "points": best_tail,
        "sequence": best_sequence,
        "excluded": excluded,
        "total_points": len(best_sequence),
        "usable_points": len(usable),
    }


def progress_issue(
    rank_change: Optional[int],
    threshold: int = PROGRESS_RANK_THRESHOLD,
) -> Optional[str]:
    """进退步判定（唯一口径）：rank_change = 上一次名次 − 本次名次，
    正数=进步。≥ threshold → 明显进步；≤ −threshold → 明显退步；
    其余（含 None，即任一场名次缺失）→ None 不判。"""
    if rank_change is None:
        return None
    if rank_change >= threshold:
        return ISSUE_PROGRESS
    if rank_change <= -threshold:
        return ISSUE_REGRESSION
    return None


def volatility_issue(
    ranks: Sequence[Optional[int]],
    threshold: int = VOLATILITY_RANK_THRESHOLD,
    min_points: int = 3,
    min_swing: int = VOLATILITY_MIN_SWING_RANK,
) -> Optional[str]:
    """波动判定（唯一口径，A5 / #7）：有效名次 ≥ min_points 且极差 ≥ threshold，
    且相邻变化出现方向反转（一进一退，两段各 ≥ min_swing）→ 波动风险。

    极差只描述跨度：340→260→180 这类单调改善、100→100→220 这类单调下滑
    只判方向，不判波动。None 名次不参与极差（缺考那一场不残留上次名次、
    不按 0 处理）；反转的相邻两段之间若有缺考场，仍是两次相邻有效比较的
    方向反转，证据如实保留。"""
    values = [int(rank) for rank in ranks if rank is not None]
    if len(values) < min_points:
        return None
    if max(values) - min(values) < threshold:
        return None
    changes = [values[i - 1] - values[i] for i in range(1, len(values))]
    if reversal_count(changes, min_swing) < 1:
        return None
    return ISSUE_VOLATILE


def stable_high_issue(
    ranks: Sequence[Optional[int]],
    config: Dict[str, int],
    threshold: int = VOLATILITY_RANK_THRESHOLD,
    min_points: int = 3,
) -> Optional[str]:
    """稳定优秀（唯一口径，A5 / #7）：最近一场在高分段、有效名次点 ≥ min_points
    且极差 < threshold 才判。单场或不足 3 场只显示本场位置，不判稳定——
    改动前单场极差恒为 0 会被误判「稳定优秀」。ranks 按时间升序、末位是
    最近一场；None（缺考/未导入名次）不参与。"""
    values = [int(rank) for rank in ranks if rank is not None]
    if not values or not band_flags(values[-1], config)["high_score"]:
        return None
    if len(values) < min_points:
        return None
    if max(values) - min(values) >= threshold:
        return None
    return ISSUE_STABLE_EXCELLENT


def subject_weakness_subjects(
    subject_percentiles: Iterable[Tuple[str, Optional[float]]],
    main_percentile: Optional[float],
    diff: float = SUBJECT_WEAKNESS_PCT_DIFF,
) -> List[str]:
    """同场偏科判定（唯一口径）：单科年级百分位 − 主三门年级百分位
    ≥ diff 的学科，按学科名排序。比较用定点整数：70/50、60/40、50/30
    三组恰差 20 个百分点判定一致（19.99 不判、20.00 判、20.01 判）。
    主三门百分位或该科百分位缺失不判；入参只允许年级百分位，等级分不得
    与百分位相减。"""
    base = percentile_fixed(main_percentile)
    if base is None:
        return []
    diff_fixed = percentile_fixed(diff)
    weak = []
    for subject, percentile in subject_percentiles:
        subject_pct = percentile_fixed(percentile)
        if subject_pct is None:
            continue
        if subject_pct - base >= diff_fixed:
            weak.append(subject)
    return sorted(set(weak))


def trailing_weak_count(
    pairs: Sequence[Tuple[Optional[float], Optional[float]]],
    diff: float = SUBJECT_WEAKNESS_PCT_DIFF,
) -> int:
    """从最后一场向前数的连续偏科场数（唯一口径，相对弱科的多场证据）。
    pairs 按时间升序，每项为同一场的 (单科年级百分位, 主三门年级百分位)；
    每场都用 subject_weakness_subjects 的定点比较，任一场任一侧缺失即断，
    绝不伪造连续。单场恒为 0 或 1，不足 IMBALANCE_MIN_CONSECUTIVE 场不判
    明显偏科。"""
    diff_fixed = percentile_fixed(diff)
    count = 0
    for subject_pct, main_pct in reversed(pairs):
        subject_fixed = percentile_fixed(subject_pct)
        main_fixed = percentile_fixed(main_pct)
        if subject_fixed is None or main_fixed is None:
            break
        if subject_fixed - main_fixed < diff_fixed:
            break
        count += 1
    return count


def band_flags(rank: Optional[int], config: Dict[str, int]) -> Dict[str, bool]:
    """段位判定（唯一口径）：返回 {high_score, critical, weak} 三个布尔。
    名次不可得（None）→ 三段全 False，绝不落段。"""
    if rank is None:
        return {"high_score": False, "critical": False, "weak": False}
    return {
        "high_score": 1 <= rank <= config["high_score_max"],
        "critical": config["critical_min"] <= rank <= config["critical_max"],
        "weak": rank >= config["weak_min"],
    }


def band_issues(rank: Optional[int], config: Dict[str, int]) -> List[str]:
    """段位判定输出的关注文案：临界段 / 薄弱段（关注名单语境没有
    「高分段」issue，高分且稳定才输出「稳定优秀」，由调用方组合）。"""
    flags = band_flags(rank, config)
    issues = []
    if flags["critical"]:
        issues.append(ISSUE_CRITICAL)
    if flags["weak"]:
        issues.append(ISSUE_WEAK)
    return issues


def min_ranks(pairs: Sequence[Tuple[int, Optional[float]]]) -> Dict[int, Optional[int]]:
    """班内（成员集内）名次（唯一口径）：同分同名次 min-rank（1,2,2,4），
    名次 = 1 + 严格更高分人数；None 不参与名次（该 key 的名次为 None）。
    只对传入的成员集合计算，绝不外扩到年级。"""
    scores = [s for _, s in pairs if s is not None]
    return {
        key: (None if s is None else 1 + sum(1 for other in scores if other > s))
        for key, s in pairs
    }


def rank_bucket_start(rank: int) -> int:
    """40 名一档的档位起点：第 1–40 名 → 1，第 41–80 名 → 41……"""
    return ((int(rank) - 1) // RANK_BIN_WIDTH) * RANK_BIN_WIDTH + 1


def rank_bin(rank: Optional[int]) -> Optional[str]:
    """名次分箱 bin key：r{start}_{end}（如 r1_40）。名次缺失/非法 → None。"""
    if rank is None or int(rank) < 1:
        return None
    start = rank_bucket_start(rank)
    return f"r{start}_{start + RANK_BIN_WIDTH - 1}"


def rank_bin_label(key: str) -> str:
    """名次分箱展示文案（新版 /api/v1 格式）。旧版前端沿用
    「{start}-{end}名次数」文案，属展示层兼容差异（分箱边界一致）。"""
    start, end = key.removeprefix("r").split("_")
    return f"{start}–{end}名"


def percentile_bin(value: Optional[float]) -> Optional[str]:
    """年级百分位五等分箱：p0_20 / p20_40 / p40_60 / p60_80 / p80_100。
    百分位缺失（含缺考）→ None，绝不残留上次百分位、不按 0 落箱。"""
    percentile = normalized_percentile(value)
    if percentile is None:
        return None
    for key, _label, lower, upper in PERCENTILE_BINS:
        if percentile <= upper and (percentile > lower or lower == 0):
            return key
    return PERCENTILE_BINS[-1][0]


def grade_score_bin(value: Optional[float]) -> Optional[str]:
    """选考科目精确等级分箱：g70/g67/…/g40。非标准档位值 → None。"""
    if value is None:
        return None
    score = int(round(float(value)))
    if score in GRADE_SCORE_VALUES:
        return f"g{score}"
    return None


def metric_options(grade: int, mode: str = "frequency") -> List[Dict[str, str]]:
    """排名指标选项（唯一口径）：单科按年级百分位、选考等级分、总分按
    学籍/年级名次。高一 全科 + 主三门/五门/九门；高二/三 语数英 + 选考
    等级分 + 主三门/3+3；frequency 与 range 同一份清单（mode 仅作
    API 兼容参数保留，不再分流任何选项）。"""
    options: List[Dict[str, str]] = []
    if grade == 1:
        options.extend(
            {"value": f"subject:{subject}", "label": subject, "kind": "subject_percentile"}
            for subject in ALL_SUBJECTS
        )
        options.extend(
            {"value": f"total:{total_type}", "label": f"{total_type}总分", "kind": "total_rank"}
            for total_type in ["主三门", "五门", "九门"]
        )
        return options

    options.extend(
        {"value": f"subject:{subject}", "label": subject, "kind": "subject_percentile"}
        for subject in BASE_SUBJECTS
    )
    options.extend(
        {"value": f"subject_grade:{subject}", "label": f"{subject}等级分", "kind": "subject_grade_score"}
        for subject in ELECTIVE_SUBJECTS
    )
    options.extend(
        {"value": f"total:{total_type}", "label": f"{total_type}总分", "kind": "total_rank"}
        for total_type in ["主三门", "3+3"]
    )
    return options


def metric_meta(grade: int, metric: str, mode: str = "frequency") -> Dict[str, str]:
    """指标元数据解析；不支持的指标抛 ValueError（旧路径转 400，
    新路径转 422 invalid_scope_param）。"""
    for option in metric_options(grade, mode):
        if option["value"] == metric:
            source, key = metric.split(":", 1)
            return {**option, "source": source, "key": key}
    raise ValueError("该年级不支持此排名指标")


def distribution_total_types(grade: int) -> Tuple[str, ...]:
    """名次分布图例的总分口径（唯一口径）：高一 主三门/五门/九门；
    高二/三 主三门/3+3。"""
    return ("主三门", "五门", "九门") if grade == 1 else ("主三门", "3+3")


# ── A1 统一有效成绩与覆盖口径（重导出自 app.analysis.validity，唯一实现）──
from app.analysis.validity import (  # noqa: E402, F401
    EXPECTED_STATUS_CONFIRMED,
    EXPECTED_STATUS_NEEDS_CHECK,
    METRIC_GRADE_SCORE_MISSING,
    METRIC_MISSING,
    METRIC_PERCENTILE_MISSING,
    METRIC_RANK_MISSING,
    STATUS_ABSENT,
    STATUS_INVALID_SCORE,
    STATUS_NOT_SELECTED,
    STATUS_STATS_EXCLUDED,
    STATUS_UNIMPORTED,
    STATUS_VALID,
    ExamApplicableScope,
    ExamAvailability,
    FactValidity,
    build_coverage_summary,
    build_exam_overall_coverage,
    evaluate_exam_availability,
    evaluate_fact_validity,
    evaluate_metric_validity,
    evaluate_student_exam_availability,
    inspect_import_row_contradictions,
    is_real_zero_score,
    merge_coverage_summaries,
    resolve_exam_applicable_scope,
    sanitize_grade_score,
    sanitize_percentile,
    sanitize_rank,
    sanitize_raw_score,
)
