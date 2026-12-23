"""P2-C2 教师行动首页摘要服务（契约 docs/diagnosis-roadmap/p2-contracts.md §3）。

服务签名::

    def action_summary(db, scope, academic_year_id: int) -> dict

**同源红线**：摘要全部从 B1 ``class_features`` + B2 ``classify_student``
生成——本模块只做「读字段 + 排序 + 计数 + 装配」，绝不另算任何第二口径：
- 优先关注 = B2 ``classify_student(B1 单生 features)`` 输出的事实（与
  单生 types 端点、B4 班级路径同法：``classify_student(row["features"])``）；
- 趋势/结构/作业计数 = B1 features 输出字段的直接聚合（direction_recent、
  bands、homework_behavior.missing_30d、teacher_attention.open_follow_ups）；
- 作业异常人数 = B2 判出作业事实（近 30 天缺交 / 当前连缺达到阈值）的人数，
  阈值决策在 B2，本模块不重写阈值判断；
- 待办 follow_ups 只读既有 ``ws_student_note`` 的 follow_up/follow_up_done/
  review_date/date 字段（**不依赖 C4 其余新列**）：open_n = Σ B1 每生
  teacher_attention.open_follow_ups；due_this_week = 未关闭跟进中
  「计划复查日（review_date，缺省回落档案日期）」落在「本周」的条数。
  「本周」沿用项目既有约定（analysis.py weekly-focus：today-6 天起、含当日，
  P1 §0.7 自然日回溯窗口）。
- 作业统计豁免（ADR-023，与作业预警同一名单）：豁免学生的**作业类事实**
  被抑制（不以缺交/连缺理由进优先关注、不计入作业摘要 risk_n /
  missing_30d_total）；考试类事实（持续下降等）不受影响；个人档案与
  相关性分析保留完整数据的既有规则不受影响。豁免人数在
  sections.homework.stats_excluded_n 如实展示。

优先关注（A5 / #7 改造）：理由 = 事实句——一条下降事实（持续或短期）与
作业事实并列；位置、跨度、相对弱科不是优先关注理由（仅凭单次位置或极差
不升级）。**不再按类型优先级排序**（旧「综合风险 > 持续下滑 > 临界下滑 >
作业风险 > 短期下滑」与自动综合风险升级已取消），只按可查证证据排序：
理由条数多者在前，再按最近一次主三门名次变化幅度 |rank_change| 大者在前
（无变化按 0），最后 person_id 兜底。

输出：``calc_version="p2-v1"``、``as_of``、``rules_version`` / ``thresholds``
（当前规则版本与阈值快照，供回看与反馈）、``priority_persons``（每条
person_id/name/reasons/fact_codes/evidence_ref）、``class_types``、
``sections``（trend_changes / structure / homework / follow_ups）。

缺失纪律：零数据/数据不足的学生不进优先关注（无理由不编造）；教学域无
总分/名次 → 结构计数如实为 0；任何计数都是「如实统计 B1 输出」，缺输入
按缺失（不计入对应桶），绝不转 0 冒充有数据——计数类字段本身非 0 即有据。
本模块输出不构成因果判断，也不预测成绩（作业事实=已观察异常的描述）。
"""

from datetime import date
from typing import List

from sqlalchemy.orm import Session

from app.analysis.config import get_band_config
from app.core.context import WorkspaceContext, today_in_timezone
from app.core.errors import InvalidScopeParam
from app.diagnosis import thresholds as th
from app.diagnosis import types as diagnosis_types
from app.diagnosis.features import class_features
from app.diagnosis.interventions import query_follow_ups
from app.diagnosis.types import classify_student

# 本波口径版本（契约 p2-contracts.md 开头：「本波版本号 p2-v1」）
CALC_VERSION = "p2-v1"

# 优先关注的理由 = 下降事实（持续/短期）+ 作业事实；位置/跨度/相对弱科只是事实，不是优先理由
PRIORITY_FACT_CODES = tuple(diagnosis_types.DECLINE_FACT_CODES + diagnosis_types.HOMEWORK_FACT_CODES)

# 「本周」窗口（天）：沿用 analysis.py weekly-focus 的既有约定
# （week_start = today - timedelta(days=6)，自然日回溯、含当日，§0.7）。
DUE_THIS_WEEK_DAYS = 7


def _homework_suppressed_features(features: dict) -> dict:
    """豁免学生（ADR-023）的作业特征按「不参与统计」呈现。

    教师已明确将该生移出作业统计（与作业预警同一名单）：作业类字段按
    零值/无数据呈现——这是教师决定的口径，不是数据伪造；B2 分类据此
    不再命中作业风险（主类型或次标签）。考试类指标（趋势/段位/偏科）
    不受影响：豁免针对作业统计，不隐藏考试类关注信号。"""
    indicators = dict(features.get("indicators") or {})
    homework = dict(indicators.get("homework_behavior") or {})
    homework.update(
        {
            "missing_7d": 0,
            "missing_30d": 0,
            "current_streak_days": 0,
            "trend": "无数据",
            "forgot_30d": 0,
            "negative_notes_30d": 0,
            "missing_by_subject": {},
        }
    )
    indicators["homework_behavior"] = homework
    return {**features, "indicators": indicators}


def _as_context(scope) -> WorkspaceContext:
    """服务层接受 WorkspaceContext 或 chat_tools.resolve_scope_snapshot 的
    快照 dict（同源机制的两种载体），统一还原为不可变上下文——与
    changes.py 的双载体先例一致。"""
    if isinstance(scope, WorkspaceContext):
        return scope
    if isinstance(scope, dict):
        as_of = scope.get("as_of")
        if isinstance(as_of, str):
            resolved_as_of = date.fromisoformat(as_of)
        elif isinstance(as_of, date):
            resolved_as_of = as_of
        else:
            resolved_as_of = today_in_timezone()
        return WorkspaceContext(
            teacher_id=int(scope.get("teacher_id") or 0),
            mode=scope["mode"],
            data_domain=scope.get("data_domain") or scope["mode"],
            academic_year_id=scope.get("academic_year_id"),
            class_ids=tuple(scope.get("class_ids") or ()),
            subject=scope.get("subject"),
            link_id=scope.get("link_id"),
            link_version=scope.get("link_version"),
            member_person_ids=tuple(scope.get("member_person_ids") or ()),
            as_of=resolved_as_of,
        )
    raise InvalidScopeParam(
        "scope must be a WorkspaceContext or a resolved scope snapshot dict",
        details={"param": "scope"},
    )


# ────────────────────────── 优先关注（事实并列 + 证据排序） ──────────────────────────


def _priority_facts(types: dict) -> List[dict]:
    """B2 判定里构成优先关注理由的事实：下降事实与作业事实（位置/跨度/
    相对弱科不在此列——仅凭单次位置或极差不升级为优先关注）。"""
    return [
        fact for fact in (types.get("facts") or [])
        if fact.get("code") in PRIORITY_FACT_CODES
    ]


def _recent_rank_magnitude(features: dict) -> int:
    """最近一次主三门名次变化幅度 |rank_change|（本次−上次，B1 输出）；
    缺失按 0（无幅度证据），仅用于同级排序，不参与任何判定。"""
    last_change = (((features.get("indicators") or {}).get("trend")) or {}).get("last_change") or {}
    rank_change = last_change.get("rank_change")
    if rank_change is None:
        return 0
    try:
        return abs(int(rank_change))
    except (TypeError, ValueError):
        return 0


def _priority_persons(cls: dict, excluded_ids: set) -> List[dict]:
    """从 B1 class_features 每生行 + B2 classify 结果装配优先关注列表。

    理由 = 事实句（一条下降事实 + 作业事实并列，不带类型标签）。排序不按
    类型优先级：理由条数多者在前、再按最近变化幅度、person_id 兜底。

    作业统计豁免学生（ADR-023，与作业预警同一名单）：作业类事实被抑制
    （不再以缺交/连缺理由进关注清单）；考试类事实（持续下降等）保留。"""
    entries = []
    for row in cls.get("students") or []:
        features = row.get("features")
        if not isinstance(features, dict):
            continue  # 无 features 的行不编造（缺失纪律）
        if row.get("person_id") in excluded_ids:
            features = _homework_suppressed_features(features)
        facts = _priority_facts(classify_student(features))
        if not facts:
            continue  # 无优先关注理由 → 不进列表（不凑数）
        sort_key = (
            -len(facts),
            -_recent_rank_magnitude(features),
            row.get("person_id") or 0,
        )
        entries.append((sort_key, row, facts))
    entries.sort(key=lambda item: item[0])
    return [
        {
            "person_id": row.get("person_id"),
            "name": row.get("name"),  # 追加键（B1 class_features 同源名单）
            "reasons": [fact["detail"] for fact in facts],
            "fact_codes": [fact["code"] for fact in facts],
            "evidence_ref": {"types": True, "features": True},  # 详情走既有端点
        }
        for _key, row, facts in entries
    ]


# ────────────────────────── sections 四摘要 ──────────────────────────


def _trend_changes(cls: dict, teaching: bool = False) -> dict:
    """趋势摘要：近方向进步/退步人数（B1 trend.direction_recent 直接计数；
    「持平/数据不足」不属于任一桶，如实不计）。

    教学域（12.2）：trend 恒 not_computable（teaching_no_total，教学域只存
    任教学科无总分名次序列），0 不是「无人进退步」——额外标注不可计算，
    计数字段保持既有形状与数值（前端兼容，仅增量键）。"""
    improving = declining = 0
    for row in cls.get("students") or []:
        features = row.get("features")
        if not isinstance(features, dict):
            continue
        direction = (((features.get("indicators") or {}).get("trend")) or {}).get("direction_recent")
        if direction == "进步":
            improving += 1
        elif direction == "退步":
            declining += 1
    payload = {"improving_n": improving, "declining_n": declining}
    if teaching:
        payload["status"] = "not_computable"
        payload["missing_reason"] = "teaching_no_total"
    return payload


def _structure(cls: dict, teaching: bool = False) -> dict:
    """结构摘要：最近一场段位人数（B1 current_level.bands 布尔直接计数；
    名次不可得的学生三段全 False → 不进任何桶，如实不估算）。

    教学域（12.2）：段位依赖主三门名次（teaching_no_total），三段 0 是
    口径不适用而非「无临界/薄弱」——额外标注不可计算。"""
    counts = {"high_score": 0, "critical": 0, "weak": 0}
    for row in cls.get("students") or []:
        features = row.get("features")
        if not isinstance(features, dict):
            continue
        bands = (((features.get("indicators") or {}).get("current_level")) or {}).get("bands") or {}
        for key in counts:
            if bands.get(key):
                counts[key] += 1
    payload = {"band_counts": counts}
    if teaching:
        payload["status"] = "not_computable"
        payload["missing_reason"] = "teaching_no_total"
    return payload


def _homework(cls: dict, excluded_ids: set) -> dict:
    """作业摘要：risk_n = B2 判出作业事实（近 30 天缺交或当前连缺达到阈值）
    的人数；missing_30d_total = Σ B1 homework_behavior.missing_30d（无作业
    记录=0，B1 对无批次学生如实输出 0，不进分母纪律此处不适用——这是计数
    直加）。作业统计豁免学生（ADR-023）两处计数均不计入（与作业预警同一
    名单），stats_excluded_n 如实展示豁免人数。"""
    risk_n = 0
    missing_total = 0
    for row in cls.get("students") or []:
        features = row.get("features")
        if not isinstance(features, dict):
            continue
        if row.get("person_id") in excluded_ids:
            continue
        if any(
            fact.get("code") in diagnosis_types.HOMEWORK_FACT_CODES
            for fact in classify_student(features).get("facts") or []
        ):
            risk_n += 1
        missing_30d = (((features.get("indicators") or {}).get("homework_behavior")) or {}).get(
            "missing_30d"
        )
        if missing_30d is not None:
            missing_total += int(missing_30d)
    return {
        "risk_n": risk_n,
        "missing_30d_total": missing_total,
        "stats_excluded_n": len(excluded_ids),
    }


def _follow_ups(db: Session, ctx: WorkspaceContext, cls: dict, as_of: date) -> dict:
    """待办摘要（与复查列表共用 interventions.query_follow_ups 唯一查询）。

    统一兼容仅旧文本提醒、仅结构化干预与两者并存，按记录 ID 去重，
    保留子目标状态与实际人数单位，并按统一日期边界区分已逾期、今天、
    未来 7 天（过去 7 天到期只作独立回顾计数，绝不重复合计）。
    """
    del cls  # 计数完全由统一查询生成，避免首页与复查页出现第二口径
    unified = query_follow_ups(db, ctx, as_of=as_of)
    return {
        **unified["counts"],
        "units": unified["units"],
        "date_windows": unified["date_windows"],
    }


# ────────────────────────── 服务入口 ──────────────────────────


def action_summary(db: Session, scope, academic_year_id: int) -> dict:
    """教师行动首页摘要（契约 p2-contracts.md §3 响应形状的唯一实现）。"""
    ctx = _as_context(scope)
    if academic_year_id != ctx.academic_year_id:
        raise InvalidScopeParam(
            "academic_year_id does not match the resolved scope",
            details={
                "academic_year_id": academic_year_id,
                "scope_academic_year_id": ctx.academic_year_id,
            },
        )
    cls = class_features(db, ctx, academic_year_id)  # B1：唯一特征来源
    from app.api.homework import _stats_excluded_ids

    excluded_ids = _stats_excluded_ids(db, ctx.data_domain, ctx.class_ids)  # ADR-023
    teaching = ctx.data_domain == "teaching" or ctx.mode == "teaching"
    as_of = ctx.as_of
    band_config = get_band_config(db)
    return {
        "calc_version": CALC_VERSION,
        "as_of": as_of.isoformat() if isinstance(as_of, date) else as_of,
        # A5 / #7：规则版本与阈值随输出（供回看与反馈）
        "rules_version": diagnosis_types.RULES_VERSION,
        "thresholds": th.rule_thresholds(band_config, th.get_trend_thresholds(db)),
        "priority_persons": _priority_persons(cls, excluded_ids),
        # 首页类型分布复用本次 B1 结果；保持 B2 原始判定（事实 + 兼容投影），
        # 与单生类型端点、AI 工具同参同果。
        "class_types": [
            {"person_id": row["person_id"], "types": classify_student(row["features"])}
            for row in cls["students"]
        ],
        "sections": {
            "trend_changes": _trend_changes(cls, teaching),
            "structure": _structure(cls, teaching),
            "homework": _homework(cls, excluded_ids),
            "follow_ups": _follow_ups(db, ctx, cls, as_of),
        },
    }
