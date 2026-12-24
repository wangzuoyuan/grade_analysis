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

import hashlib
import json
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.analysis.config import get_band_config
from app.api import _queries as q
from app.core.context import WorkspaceContext, today_in_timezone
from app.core.errors import InvalidScopeParam, ResourceOutOfScope
from app.db.workspace_models import WsAlertFeedback, WsAttentionQueueAction, WsStudentNote
from app.diagnosis import thresholds as th
from app.diagnosis import types as diagnosis_types
from app.diagnosis.features import class_features
from app.diagnosis.interventions import query_follow_ups
from app.diagnosis.types import classify_student

# 本波口径版本（契约 p2-contracts.md 开头：「本波版本号 p2-v1」）
CALC_VERSION = "p2-v1"
QUEUE_CALC_VERSION = "b3-queue-v1"
QUEUE_ACTION_TYPES = ("manual_add", "defer", "verify", "praise", "clear")
PRAISE_TYPES = ("持续进步型", "临界上升型", "稳定优秀型")

# 优先关注的理由 = 下降事实（持续/短期）+ 作业事实；位置/跨度/相对弱科只是事实，不是优先理由
PRIORITY_FACT_CODES = tuple(diagnosis_types.DECLINE_FACT_CODES + diagnosis_types.HOMEWORK_FACT_CODES)

# 「本周」窗口（天）：沿用 analysis.py weekly-focus 的既有约定
# （week_start = today - timedelta(days=6)，自然日回溯窗口，§0.7）。
DUE_THIS_WEEK_DAYS = 7


def _alert_key(
    *,
    mode: str,
    academic_year_id: int,
    subject_scope: Optional[str],
    person_id: int,
    kind: str,
    inner: str,
) -> str:
    """B6 (#13) 提醒实例稳定键：规则版本 + 作用域 + 学生 + 触发事实哈希。

    ``inner`` 传 B2 事实 ``fact.key`` / 教学信号 ``signal.key``（两者都已
    随证据事实稳定）或 follow_up 的记录 ID：同一考试重算事实不变 → key
    不变（不重复计数）；规则版本提升 → key 变化（旧版本反馈按旧版本保留）；
    同人多规则 → key 各自成键（可分别反馈）。班主任域 subject_scope 传
    None，教学域传任教学科，两侧键空间隔离。
    """
    payload = [th.RULES_VERSION, mode, academic_year_id, subject_scope or "", person_id, kind, inner]
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _feedback_by_alert_key(db: Session, ctx: WorkspaceContext, person_ids: List[int]) -> Dict[str, dict]:
    """读取当前作用域内、指定学生的当前生效反馈（active 版本行），按
    alert_key 映射。队列装配时回显到对应 source，前端一次加载即可见。"""
    if not person_ids:
        return {}
    subject_key = ctx.subject if ctx.mode == "teaching" else ""
    query = db.query(WsAlertFeedback).filter(
        WsAlertFeedback.data_domain == ctx.data_domain,
        WsAlertFeedback.academic_year_id == ctx.academic_year_id,
        WsAlertFeedback.subject_key == subject_key,
        WsAlertFeedback.active == 1,
        WsAlertFeedback.person_id.in_(sorted(set(person_ids))),
    )
    return {row.alert_key: row for row in query.all()}


def _source_feedback_payload(row) -> dict:
    """反馈行 → source.current_feedback 回显结构（feedback='retracted'
    表示教师已撤回，前端显示为无反馈）。"""
    value = None if row.feedback == "retracted" else row.feedback
    return {
        "feedback": value,
        "comment": row.comment,
        "version_no": row.version_no,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def _person_has_system_alert(db: Session, ctx: WorkspaceContext, pid: int, excluded_ids: set) -> bool:
    """手动补选时刻「该生此刻是否也在系统提醒名单内」（B6 already_warned）。

    与队列同一判定口径：班主任域 = B2 优先事实（下降 + 作业）非空；教学域
    = attention 信号含非复查类。仅用于补选时刻快照存档，绝不据此改判队列。"""
    if ctx.mode == "teaching":
        from app.diagnosis.attention import attention_summary

        att = attention_summary(db, ctx)
        for stu in att.get("students") or []:
            if stu.get("person_id") != pid:
                continue
            return any((s.get("category") or "") != "review" for s in stu.get("signals") or [])
        return False
    cls = class_features(db, ctx, ctx.academic_year_id)
    for row in cls.get("students") or []:
        if row.get("person_id") != pid:
            continue
        features = row.get("features")
        if not isinstance(features, dict):
            return False
        if pid in excluded_ids:
            features = _homework_suppressed_features(features)
        return bool(_priority_facts(classify_student(features)))
    return False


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


# ────────────────────────── B3 (#10) 统一两侧关注队列 ──────────────────────────


def _active_queue_actions(
    db: Session,
    ctx: WorkspaceContext,
    allowed_person_ids: Optional[set] = None,
) -> Dict[int, List[WsAttentionQueueAction]]:
    """读取当前域 + 当前学年（教学域含当前学科）且属于当前可见名册的有效队列动作。

    严格限定 ``person_id in allowed_person_ids``，避免同学年同学科多教学班之间
    通过 manual_add / praise / defer / verify 动作串班泄露姓名与理由。
    """
    if allowed_person_ids is not None and not allowed_person_ids:
        return {}
    query = db.query(WsAttentionQueueAction).filter(
        WsAttentionQueueAction.data_domain == ctx.data_domain,
        WsAttentionQueueAction.academic_year_id == ctx.academic_year_id,
        WsAttentionQueueAction.active == 1,
    )
    if allowed_person_ids is not None:
        query = query.filter(WsAttentionQueueAction.person_id.in_(sorted(allowed_person_ids)))
    if ctx.mode == "teaching":
        query = query.filter(WsAttentionQueueAction.subject_scope == ctx.subject)
    else:
        query = query.filter(WsAttentionQueueAction.subject_scope.is_(None))
    rows = query.order_by(WsAttentionQueueAction.updated_at.desc(), WsAttentionQueueAction.id.desc()).all()
    by_person: Dict[int, List[WsAttentionQueueAction]] = {}
    for row in rows:
        by_person.setdefault(row.person_id, []).append(row)
    return by_person


def _queue_evidence_key(
    *,
    mode: str,
    academic_year_id: int,
    person_id: int,
    system_sources: List[dict],
    change_window: dict,
    homework_facts: dict,
    evidence_facts: Optional[List[dict]] = None,
) -> str:
    """生成仅随实际证据事实变化的稳定哈希 key，用于核实（verify）后区分新旧异常。

    不依赖页面筛选方式（默认视图 vs 显式选择同一场考试的 exam_key 产生完全相同的 key）；
    同时包含实际参与比较的考试唯一键、日期、观测值和作业记录标识，确保下一次独立
    异常即便名字相同、幅度相同也会产生新的 key 并重新入列。
    """
    payload = {
        "mode": mode,
        "ay": academic_year_id,
        "pid": person_id,
        "sources": sorted(
            (
                {
                    "kind": s.get("kind"),
                    "label": s.get("label"),
                    "detail": s.get("detail"),
                }
                for s in system_sources
            ),
            key=lambda x: (str(x["kind"]), str(x["label"]), str(x["detail"])),
        ),
        "change_window": change_window,
        "homework_facts": homework_facts,
        "evidence_facts": evidence_facts or [],
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _homeroom_change_window(features: dict, summaries: Optional[List[dict]] = None) -> dict:
    trend = ((features.get("indicators") or {}).get("trend")) or {}
    last_change = trend.get("last_change") or {}
    streak = trend.get("streak") or {}
    direction = trend.get("direction_recent")
    from_exam = last_change.get("from") or last_change.get("from_exam")
    to_exam = last_change.get("to") or last_change.get("to_exam")
    from_key = last_change.get("from_exam_key")
    to_key = last_change.get("to_exam_key")
    rank_change = last_change.get("rank_change")
    by_key = {
        (e.get("exam_key") or e.get("exam_name")): e
        for e in (summaries or [])
    }

    def _label(name: Optional[str], key: Optional[str], need_date: bool) -> Optional[str]:
        if not name:
            return None
        if need_date and key and key in by_key and by_key[key].get("exam_date"):
            return f"{name}（{by_key[key]['exam_date']}）"
        return name

    parts: List[str] = []
    if from_exam and to_exam:
        same_name = from_exam == to_exam
        parts.append(
            f"{_label(from_exam, from_key, same_name)} → {_label(to_exam, to_key, same_name)}"
        )
    if rank_change is not None:
        val_int = int(rank_change)
        if val_int < 0:
            parts.append(f"名次前进 {abs(val_int)} 名")
        elif val_int > 0:
            parts.append(f"名次后退 {val_int} 名")
        else:
            parts.append("名次持平")
    elif direction and direction not in ("无数据", "数据不足"):
        parts.append(f"近方向{direction}")
    streak_count = streak.get("count")
    if streak_count is not None and int(streak_count) >= 2 and direction in ("进步", "退步"):
        parts.append(f"连续{direction} {int(streak_count)} 次")
    return {
        "from_exam": from_exam,
        "to_exam": to_exam,
        "from_exam_key": from_key,
        "to_exam_key": to_key,
        "direction": direction,
        "rank_change": rank_change,
        "streak_count": streak_count,
        "summary": " · ".join(parts) if parts else "暂无可比变化窗口",
    }


def _homework_facts_from_features(features: dict, suppressed: bool) -> dict:
    if suppressed:
        return {
            "missing_30d": 0,
            "current_streak_days": 0,
            "summary": "已移出作业统计（豁免）",
            "suppressed": True,
        }
    hw = ((features.get("indicators") or {}).get("homework_behavior")) or {}
    missing = int(hw.get("missing_30d") or 0)
    streak = int(hw.get("current_streak_days") or 0)
    parts: List[str] = []
    if missing > 0:
        parts.append(f"近 30 天缺交 {missing} 次")
    if streak > 0:
        parts.append(f"连续缺交 {streak} 天")
    return {
        "missing_30d": missing,
        "current_streak_days": streak,
        "summary": " · ".join(parts) if parts else "近 30 天无缺交异常",
        "suppressed": False,
    }


def _teaching_change_window(timeline: List[dict]) -> dict:
    valid = [p for p in (timeline or []) if p.get("achievement") is not None and not p.get("reason")]
    if len(valid) < 2:
        if len(valid) == 1:
            p = valid[0]
            return {
                "from_exam": None,
                "to_exam": p.get("exam_name"),
                "direction": None,
                "rank_change": None,
                "streak_count": None,
                "summary": f"仅 1 场可比考试（{p.get('exam_name')}）",
            }
        return {
            "from_exam": None,
            "to_exam": None,
            "direction": None,
            "rank_change": None,
            "streak_count": None,
            "summary": "暂无可比变化窗口",
        }
    prev_p, curr_p = valid[-2], valid[-1]
    diff = round(float(curr_p["achievement"]) - float(prev_p["achievement"]), 2)
    unit = "个百分点" if curr_p.get("basis") == "grade_percentile" else "个等级分"
    if diff > 0:
        direction = "进步"
        delta_text = f"提升 {abs(diff):g} {unit}"
    elif diff < 0:
        direction = "退步"
        delta_text = f"下降 {abs(diff):g} {unit}"
    else:
        direction = "持平"
        delta_text = "持平"
    return {
        "from_exam": prev_p.get("exam_name"),
        "to_exam": curr_p.get("exam_name"),
        "direction": direction,
        "rank_change": None,
        "streak_count": None,
        "summary": f"{prev_p.get('exam_name')} → {curr_p.get('exam_name')} · {delta_text}",
    }


def _build_next_step(buckets: List[str], follow_info: dict, origin: str) -> str:
    if "due_ready" in buckets:
        n = follow_info.get("due_ready_count", 0)
        return f"查看 {n} 条到期有结果复查，记录目标观察并决定是否结案"
    if "due_pending" in buckets:
        n = follow_info.get("due_pending_count", 0)
        return f"核对 {n} 条到期待数据复查：可补录成绩、等待新考或先登记课堂证据"
    if "new_check" in buckets:
        if origin == "manual":
            return "核对手动补选依据，补充跟进措施或计划复查日"
        return "核对变化与作业证据，决定建立跟进、暂缓或核实关闭"
    if "praise_worthy" in buckets:
        return "记录表扬并给予正向反馈"
    return "继续观察"


def _resolve_exam_anchor(summaries: List[dict], exam_key: Optional[str]) -> Optional[dict]:
    if not exam_key:
        return None
    matches = [
        e for e in summaries if e.get("exam_key") == exam_key or e.get("exam_name") == exam_key
    ]
    if len(matches) != 1:
        raise InvalidScopeParam(
            "所选考试不在当前范围内",
            details={"param": "exam_key", "exam_key": exam_key},
        )
    return matches[0]


def attention_queue(
    db: Session,
    scope,
    academic_year_id: int,
    *,
    exam_key: Optional[str] = None,
    _cls_cache: Optional[dict] = None,
    _excluded_ids: Optional[set] = None,
    _unified_follow_ups: Optional[dict] = None,
) -> dict:
    """B3 (#10) 班主任与教学工作台统一关注队列。

    - 四大可点击桶：due_ready（到期有结果）、due_pending（到期待数据）、
      new_check（新增核查）、praise_worthy（值得表扬）；
    - 按 person_id 合并来源：同人同时下降、作业异常、有多条跟进只占一行，
      完整保留全部来源与跟进记录；
    - 严格区分人数（person_count）与记录数（record_count），并与 A4 (#6)
      query_follow_ups 的到期计数 1:1 可核对；
    - 区分系统推荐（system）与教师手动补选（manual / both），并提供 B6 反馈插槽。
    """
    ctx = _as_context(scope)
    if academic_year_id != ctx.academic_year_id:
        raise InvalidScopeParam(
            "academic_year_id does not match the resolved scope",
            details={
                "academic_year_id": academic_year_id,
                "scope_academic_year_id": ctx.academic_year_id,
            },
        )
    as_of = ctx.as_of
    teaching = ctx.data_domain == "teaching" or ctx.mode == "teaching"
    summaries = q.readable_exam_summaries(db, ctx)
    anchor_entry = _resolve_exam_anchor(summaries, exam_key)
    anchor_exam_key = (
        (anchor_entry.get("exam_key") or anchor_entry["exam_name"]) if anchor_entry else None
    )
    anchor_exam_name = anchor_entry["exam_name"] if anchor_entry else None
    anchor_exam_date = anchor_entry.get("exam_date") if anchor_entry else None

    if _excluded_ids is None:
        from app.api.homework import _stats_excluded_ids

        excluded_ids = _stats_excluded_ids(db, ctx.data_domain, ctx.class_ids)
    else:
        excluded_ids = _excluded_ids

    unified = (
        _unified_follow_ups
        if _unified_follow_ups is not None
        else query_follow_ups(db, ctx, as_of=as_of)
    )
    all_follow_records: List[dict] = list(unified.get("records") or [])
    records_by_person: Dict[int, List[dict]] = {}
    for rec in all_follow_records:
        records_by_person.setdefault(rec["person_id"], []).append(rec)

    members_set = set(ctx.member_person_ids)
    # 队列动作（manual_add / praise / defer / verify）仅在当前可见名册内生效，
    # 严禁跨班泄露其他教学班学生的姓名与补选理由；离班历史跟进单独沿用 A4 授权范围。
    actions_by_person = _active_queue_actions(db, ctx, allowed_person_ids=members_set)

    # Collect per-person merged state
    merged: Dict[int, Dict[str, Any]] = {}

    def ensure_person(pid: int, name: Optional[str] = None) -> Dict[str, Any]:
        if pid not in merged:
            merged[pid] = {
                "person_id": pid,
                "name": name,
                "in_current_roster": pid in members_set,
                "sources": [],
                "system_check": False,
                "system_praise": False,
                "manual_add": False,
                "manual_praise": False,
                "praise_records_count": 0,
                "change_window": {
                    "from_exam": None,
                    "to_exam": None,
                    "direction": None,
                    "rank_change": None,
                    "streak_count": None,
                    "summary": "暂无可比变化窗口",
                },
                "homework_facts": {
                    "missing_30d": 0,
                    "current_streak_days": 0,
                    "summary": "近 30 天无缺交异常",
                    "suppressed": pid in excluded_ids,
                },
                "evidence_key": None,
            }
        elif name and not merged[pid]["name"]:
            merged[pid]["name"] = name
        return merged[pid]

    # 1. System signals by domain
    if not teaching:
        cls = (
            _cls_cache
            if (_cls_cache is not None and anchor_exam_key is None)
            else class_features(
                db, ctx, academic_year_id, anchor_exam=anchor_exam_key
            )
        )
        for row in cls.get("students") or []:
            pid = row.get("person_id")
            features = row.get("features")
            if pid is None or not isinstance(features, dict):
                continue
            suppressed = pid in excluded_ids
            effective_features = (
                _homework_suppressed_features(features) if suppressed else features
            )
            types = classify_student(effective_features)
            priority_facts = _priority_facts(types)
            hit_types = {types.get("main_type"), *(types.get("secondary_tags") or []), *(types.get("legacy_types") or [])}
            trend_dir = (((effective_features.get("indicators") or {}).get("trend")) or {}).get(
                "direction_recent"
            )
            has_praise = (
                any(t in PRAISE_TYPES for t in hit_types)
                or (trend_dir == "进步" and not priority_facts)
            )
            has_risk = bool(priority_facts)
            if not (has_risk or has_praise or pid in records_by_person or pid in actions_by_person):
                continue
            entry = ensure_person(pid, row.get("name"))
            entry["change_window"] = _homeroom_change_window(effective_features, summaries)
            entry["homework_facts"] = _homework_facts_from_features(
                effective_features, suppressed
            )
            if has_risk:
                entry["system_check"] = True
                for fact in priority_facts:
                    f_code = fact.get("code") or ""
                    is_hw = f_code.startswith("homework_")
                    fact_inner = str(fact.get("key") or f"{f_code}:{fact.get('detail') or ''}")
                    if is_hw:
                        # 作业事实没有事件锚（event=None，fact_key 不含日期与证据）：
                        # 同学年两次独立的缺交风波会复用同一 fact.key，旧反馈会被
                        # 错误回显到新风波上。加自然月锚区分作业状态周期：同月内
                        # 重算稳定（不重复计数），跨月视为新周期（旧反馈归档，
                        # 不回显、不进新周期占比）（PR #38 审核）。
                        fact_inner = f"{fact_inner}|hw:{as_of.strftime('%Y-%m')}"
                    entry["sources"].append(
                        {
                            "kind": "homework_risk" if is_hw else "score_decline",
                            "origin": "system",
                            "label": "作业异常" if is_hw else (fact.get("label") or "成绩下降"),
                            "detail": fact.get("detail") or fact.get("label") or f_code,
                            "record_id": None,
                            "bucket": "new_check",
                            # B6 (#13)：提醒实例稳定键与规则元数据（反馈按实例分别记录）
                            "alert_key": _alert_key(
                                mode=ctx.mode,
                                academic_year_id=academic_year_id,
                                subject_scope=None,
                                person_id=pid,
                                kind="fact",
                                inner=fact_inner,
                            ),
                            "fact_code": f_code,
                            # 成绩类事实 event 是考试唯一键（无事件表时为考试名、
                            # 有事件表时为 event:<id>）；可读考试名单独取变化窗口
                            # 的终点考试，lead_time 用它查 ScoreFact.exam_name，
                            # 绝不拿 event:<id> 冒充考试名（PR #38 审核）。
                            "exam_key": fact.get("event"),
                            "exam_name": None if is_hw else entry["change_window"].get("to_exam"),
                            "rules_version": th.RULES_VERSION,
                        }
                    )
            if has_praise:
                entry["system_praise"] = True
                praise_label = next(
                    (t for t in PRAISE_TYPES if t in hit_types), "近期进步"
                )
                entry["sources"].append(
                    {
                        "kind": "praise",
                        "origin": "system",
                        "label": praise_label,
                        "detail": f"{praise_label}（{entry['change_window']['summary']}）",
                        "record_id": None,
                        "bucket": "praise_worthy",
                    }
                )
            if has_risk:
                sys_risk_sources = [
                    s
                    for s in entry["sources"]
                    if s.get("origin") == "system" and s.get("bucket") == "new_check"
                ]
                indicators = effective_features.get("indicators") or {}
                trend_ind = indicators.get("trend") or {}
                hw_ind = indicators.get("homework_behavior") or {}
                homeroom_evidence_facts = [
                    {
                        "code": "trend",
                        "last_change": trend_ind.get("last_change"),
                        "streak": trend_ind.get("streak"),
                        "valid_exam_count": trend_ind.get("valid_exam_count"),
                    },
                    {
                        "code": "homework",
                        "missing_30d": hw_ind.get("missing_30d"),
                        "current_streak_days": hw_ind.get("current_streak_days"),
                        "missing_by_subject": hw_ind.get("missing_by_subject"),
                    },
                ]
                entry["evidence_key"] = _queue_evidence_key(
                    mode=ctx.mode,
                    academic_year_id=academic_year_id,
                    person_id=pid,
                    system_sources=sys_risk_sources,
                    change_window=entry["change_window"],
                    homework_facts=entry["homework_facts"],
                    evidence_facts=homeroom_evidence_facts,
                )
    else:
        from app.diagnosis.attention import attention_summary, slice_teaching_exams_to_anchor

        att = attention_summary(
            db,
            ctx,
            anchor_exam_key=anchor_exam_key,
            anchor_exam_name=anchor_exam_name,
            anchor_exam_date=anchor_exam_date,
        )
        for stu in att.get("students") or []:
            pid = stu["person_id"]
            entry = ensure_person(pid, stu.get("name"))
            entry["change_window"] = _teaching_change_window(stu.get("timeline") or [])
            hw_signals = [s for s in stu.get("signals") or [] if s.get("category") == "homework"]
            if hw_signals:
                entry["homework_facts"] = {
                    "missing_30d": sum(int(s.get("severity") or 0) for s in hw_signals if s.get("code") == "missing"),
                    "current_streak_days": max((int(s.get("severity") or 0) for s in hw_signals if s.get("code") == "missing"), default=0),
                    "summary": "；".join(s.get("detail") or s.get("title") or "" for s in hw_signals),
                    "suppressed": pid in excluded_ids,
                }
            teaching_evidence_facts = []
            for sig in stu.get("signals") or []:
                cat = sig.get("category")
                if cat == "review":
                    continue  # follow-ups merged cleanly from query_follow_ups below
                entry["system_check"] = True
                sig_evidence = sig.get("evidence") or []
                entry["sources"].append(
                    {
                        "kind": "homework_risk" if cat == "homework" else "teaching_learning",
                        "origin": "system",
                        "label": sig.get("title") or "教学关注",
                        "detail": sig.get("detail") or sig.get("title") or "",
                        "record_id": None,
                        "bucket": "new_check",
                        # B6 (#13)：提醒实例稳定键与规则元数据（反馈按实例分别记录）
                        "alert_key": _alert_key(
                            mode=ctx.mode,
                            academic_year_id=academic_year_id,
                            subject_scope=ctx.subject,
                            person_id=pid,
                            kind="signal",
                            inner=str(sig.get("key") or f"{sig.get('code')}:{sig.get('detail') or ''}"),
                        ),
                        "fact_code": sig.get("code"),
                        "exam_key": sig_evidence[-1].get("exam_key") if sig_evidence else None,
                        # 分组 exam_key 不是可读考试名；lead_time 取数用 exam_name
                        "exam_name": sig_evidence[-1].get("exam_name") if sig_evidence else None,
                        "rules_version": th.RULES_VERSION,
                    }
                )
                teaching_evidence_facts.append(
                    {
                        "code": sig.get("code"),
                        "key": sig.get("key"),
                        "evidence": sig.get("evidence"),
                    }
                )
            if entry["system_check"]:
                sys_risk_sources = [
                    s
                    for s in entry["sources"]
                    if s.get("origin") == "system" and s.get("bucket") == "new_check"
                ]
                teaching_evidence_facts.sort(
                    key=lambda x: (str(x.get("code")), str(x.get("key")))
                )
                entry["evidence_key"] = _queue_evidence_key(
                    mode=ctx.mode,
                    academic_year_id=academic_year_id,
                    person_id=pid,
                    system_sources=sys_risk_sources,
                    change_window=entry["change_window"],
                    homework_facts=entry["homework_facts"],
                    evidence_facts=teaching_evidence_facts,
                )
        # Teaching praise-worthy: check recent improvement on teaching subject (>=2 comparable exams)
        from app.diagnosis.student_homework import _catalog, _observation
        from collections import Counter

        _classes, t_exams = _catalog(db, ctx, ctx.subject)
        t_exams = [e for e in t_exams if e["date"] is None or e["date"] <= as_of]
        if anchor_exam_key or anchor_exam_name:
            t_exams, _matched_t_anchor = slice_teaching_exams_to_anchor(
                t_exams,
                anchor_exam_key=anchor_exam_key,
                anchor_exam_name=anchor_exam_name,
                anchor_exam_date=anchor_exam_date,
            )
        t_settings = att.get("settings") or {}
        pct_th = float(t_settings.get("percentile_drop") or 5)
        gs_th = float(t_settings.get("grade_score_drop") or 3)
        t_names = q.names_for(db, list(members_set))
        for pid in members_set:
            relevant = [e for e in t_exams if pid in e["members"]]
            if len(relevant) < 2:
                continue
            days = Counter(e["date"] for e in relevant if e["date"])
            pts = []
            for ex in relevant:
                ex["window_days"] = 14
                p = _observation(ex, pid, [], None, bool(ex["date"] and days[ex["date"]] > 1))
                reason = None if p["pair_reason"] == "insufficient_homework" else p["pair_reason"]
                if not reason and p["achievement"] is not None:
                    pts.append(p)
            if len(pts) < 2 or pts[-1]["grade"] != pts[-2]["grade"] or pts[-1].get("basis") != pts[-2].get("basis"):
                continue
            is_pct = pts[-1].get("basis") == "grade_percentile"
            gain = float(pts[-1]["achievement"]) - float(pts[-2]["achievement"])
            thresh = pct_th if is_pct else gs_th
            if gain + 1e-8 >= thresh:
                entry = ensure_person(pid, t_names.get(pid))
                unit = "个百分点" if is_pct else "个等级分"
                entry["change_window"] = _teaching_change_window(pts[-5:])
                entry["system_praise"] = True
                entry["sources"].append(
                    {
                        "kind": "praise",
                        "origin": "system",
                        "label": "学科显著进步",
                        "detail": f"{ctx.subject}较上次提升 {gain:g} {unit}（{pts[-2]['exam_name']} → {pts[-1]['exam_name']}）",
                        "record_id": None,
                        "bucket": "praise_worthy",
                    }
                )

    # 2. Merge follow-up records (strictly 1:1 with query_follow_ups!)
    missing_name_ids = [
        pid for pid in set(records_by_person) | set(actions_by_person) if pid not in merged
    ]
    extra_names = q.names_for(db, missing_name_ids) if missing_name_ids else {}
    for pid, recs in records_by_person.items():
        open_recs = [r for r in recs if r.get("is_open")]
        if not open_recs and pid not in merged and pid not in actions_by_person:
            continue
        entry = ensure_person(pid, recs[0].get("name") or extra_names.get(pid))
        for rec in open_recs:
            is_due = bool(rec.get("due"))
            c_status = (rec.get("contrast") or {}).get("status")
            bucket = (
                "due_ready"
                if (is_due and c_status == "ready")
                else "due_pending"
                if is_due
                else "follow_up"
            )
            label = (
                "到期有结果"
                if bucket == "due_ready"
                else "到期待数据"
                if bucket == "due_pending"
                else "跟进中"
            )
            detail_parts = [
                rec.get("problem") or rec.get("follow_up") or rec.get("content") or "跟进记录"
            ]
            if rec.get("review_date"):
                detail_parts.append(f"复查日 {rec['review_date']}")
            # B6 (#13)：到期复查提醒（due_ready/due_pending）也按提醒实例提供
            # 反馈键；未到期的「跟进中」只是教师建档回显，不算系统提醒。
            due_alert_key = (
                _alert_key(
                    mode=ctx.mode,
                    academic_year_id=academic_year_id,
                    subject_scope=ctx.subject if teaching else None,
                    person_id=pid,
                    kind="follow_up",
                    inner=str(rec["id"]),
                )
                if is_due
                else None
            )
            entry["sources"].append(
                {
                    "kind": "follow_up",
                    "origin": "manual",
                    "label": f"{label} #{rec['id']}",
                    "detail": " · ".join(detail_parts),
                    "record_id": rec["id"],
                    "bucket": bucket,
                    "alert_key": due_alert_key,
                    "fact_code": "review" if is_due else None,
                    "exam_key": None,
                    "exam_name": None,
                    "rules_version": th.RULES_VERSION if is_due else None,
                }
            )

    # 3. Merge teacher queue actions (manual_add, defer, verify, praise)
    deferred_person_count = 0
    manual_person_count = 0
    items: List[dict] = []

    for pid, acts in actions_by_person.items():
        if pid not in merged:
            ensure_person(pid, extra_names.get(pid))

    # B6 (#13)：按 alert_key 批量读取当前生效反馈，装配时回显到各 source。
    feedback_rows = _feedback_by_alert_key(db, ctx, list(merged.keys()))
    for pid, entry in merged.items():
        acts = actions_by_person.get(pid) or []
        defer_act = next(
            (
                a
                for a in acts
                if a.action_type == "defer"
                and (a.defer_until is None or a.defer_until >= as_of)
            ),
            None,
        )
        verify_acts = [a for a in acts if a.action_type == "verify"]
        manual_act = next((a for a in acts if a.action_type == "manual_add"), None)
        praise_acts = [a for a in acts if a.action_type == "praise"]

        if manual_act is not None:
            entry["manual_add"] = True
            entry["sources"].append(
                {
                    "kind": "manual",
                    "origin": "manual",
                    "label": "教师手动补选",
                    "detail": manual_act.reason or "教师手动加入关注队列",
                    "record_id": None,
                    "bucket": "new_check",
                }
            )
        if praise_acts:
            entry["manual_praise"] = True
            entry["praise_records_count"] = len(praise_acts)
            for pa in praise_acts:
                entry["sources"].append(
                    {
                        "kind": "praise",
                        "origin": "manual",
                        "label": "教师表扬",
                        "detail": pa.reason or "已记录表扬",
                        "record_id": None,
                        "bucket": "praise_worthy",
                    }
                )

        recs = records_by_person.get(pid) or []
        open_recs = [r for r in recs if r.get("is_open")]
        due_recs = [r for r in open_recs if r.get("due")]
        due_ready_recs = [
            r for r in due_recs if (r.get("contrast") or {}).get("status") == "ready"
        ]
        due_pending_recs = [
            r for r in due_recs if (r.get("contrast") or {}).get("status") != "ready"
        ]

        # Determine buckets
        buckets: List[str] = []
        if due_ready_recs:
            buckets.append("due_ready")
        if due_pending_recs:
            buckets.append("due_pending")

        # 核实（verify）按证据键保留历史记录，仅抑制与当前 evidence_key 精确匹配的证据；
        # 核实第二次异常不会撤销第一次核实，回看旧异常仍保持已核实，新异常自动重新入列。
        matched_verify = next(
            (
                a
                for a in verify_acts
                if (not entry["system_check"])
                or (bool(a.evidence_key) and a.evidence_key == entry["evidence_key"])
            ),
            None,
        )
        verify_matches_current = matched_verify is not None
        suppressed_new_check = defer_act is not None or (
            verify_matches_current and manual_act is None
        )
        if (entry["system_check"] or entry["manual_add"]) and not suppressed_new_check:
            buckets.append("new_check")

        if entry["system_praise"] or entry["manual_praise"]:
            buckets.append("praise_worthy")

        if defer_act is not None:
            deferred_person_count += 1

        # Skip people who have no active buckets AND no open follow-ups AND no active defer
        if not buckets and not open_recs and defer_act is None:
            continue

        # Determine origin: system vs manual vs both
        has_sys = any(s.get("origin") == "system" for s in entry["sources"])
        has_man = entry["manual_add"] or entry["manual_praise"] or bool(open_recs)
        if entry["manual_add"] and not has_sys:
            origin = "manual"
        elif entry["manual_add"] and has_sys:
            origin = "both"
        elif has_sys:
            origin = "system"
        else:
            origin = "manual"
        if entry["manual_add"]:
            manual_person_count += 1

        last_measures = next(
            (
                (r.get("measures") or r.get("follow_up"))
                for r in reversed(recs)
                if (r.get("measures") or r.get("follow_up"))
            ),
            None,
        )
        follow_info = {
            "open_record_count": len(open_recs),
            "due_record_count": len(due_recs),
            "due_ready_count": len(due_ready_recs),
            "due_pending_count": len(due_pending_recs),
            "records": [
                {
                    "id": r["id"],
                    "record_kind": r.get("record_kind"),
                    "record_status": r.get("record_status"),
                    "problem": r.get("problem"),
                    "measures": r.get("measures") or r.get("follow_up"),
                    "start_date": r.get("start_date"),
                    "review_date": r.get("review_date"),
                    "due": bool(r.get("due")),
                    "schedule_bucket": r.get("schedule_bucket"),
                    "targets": r.get("targets") or [],
                    "target_summary": r.get("target_summary"),
                    "contrast": r.get("contrast"),
                }
                for r in open_recs
            ],
        }
        manual_queue_state = None
        if defer_act is not None:
            manual_queue_state = {
                "state": "deferred",
                "defer_until": defer_act.defer_until.isoformat() if defer_act.defer_until else None,
                "reason": defer_act.reason,
                "updated_at": defer_act.updated_at.isoformat() if defer_act.updated_at else None,
            }
        elif matched_verify is not None:
            manual_queue_state = {
                "state": "verified",
                "defer_until": None,
                "reason": matched_verify.reason,
                "updated_at": matched_verify.updated_at.isoformat() if matched_verify.updated_at else None,
            }
        elif manual_act is not None:
            manual_queue_state = {
                "state": "manual",
                "defer_until": None,
                "reason": manual_act.reason,
                "updated_at": manual_act.updated_at.isoformat() if manual_act.updated_at else None,
            }

        source_kinds = sorted({s["kind"] for s in entry["sources"]})
        # B6 (#13)：把当前生效反馈回显到对应提醒实例（无反馈 → null）。
        # 按学生 + 提醒键联合匹配（PR #38 审核）：反馈行的 person_id 必须
        # 等于该行学生，错挂到他人名下的行一律不回显。
        for s in entry["sources"]:
            fb_row = feedback_rows.get(s.get("alert_key")) if s.get("alert_key") else None
            if fb_row is not None and fb_row.person_id != pid:
                fb_row = None
            s["current_feedback"] = _source_feedback_payload(fb_row) if fb_row is not None else None
        items.append(
            {
                "person_id": pid,
                "name": entry["name"],
                "in_current_roster": entry["in_current_roster"],
                "buckets": buckets,
                "origin": origin,
                "is_manual_added": entry["manual_add"],
                "manual_queue_state": manual_queue_state,
                "sources": entry["sources"],
                "change_window": entry["change_window"],
                "homework_facts": entry["homework_facts"],
                "follow_up_summary": follow_info,
                "last_measures": last_measures,
                "next_step": _build_next_step(buckets, follow_info, origin),
                "praise_records_count": entry["praise_records_count"],
                "evidence_key": entry["evidence_key"],
                "evidence_ref": {"types": not teaching, "features": True, "person_id": pid},
                # B6 (#13) 反馈插槽元数据：供轻量评价预警有效性直接挂载
                "feedback_slot": {
                    "subject_type": "attention_queue_item",
                    "mode": ctx.mode,
                    "person_id": pid,
                    "as_of": as_of.isoformat() if isinstance(as_of, date) else str(as_of),
                    "source_kinds": source_kinds,
                    "origin": origin,
                    "buckets": buckets,
                    "rules_version": th.RULES_VERSION,
                },
            }
        )

    def _item_sort_key(it: dict):
        b = it["buckets"]
        rank = (
            0
            if "due_ready" in b
            else 1
            if "due_pending" in b
            else 2
            if "new_check" in b
            else 3
            if "praise_worthy" in b
            else 4
        )
        return (rank, -len(it["sources"]), it["person_id"])

    items.sort(key=_item_sort_key)

    due_ready_persons = [it for it in items if "due_ready" in it["buckets"]]
    due_pending_persons = [it for it in items if "due_pending" in it["buckets"]]
    new_check_persons = [it for it in items if "new_check" in it["buckets"]]
    praise_persons = [it for it in items if "praise_worthy" in it["buckets"]]

    f_counts = unified.get("counts") or {}
    buckets_summary = {
        "due_ready": {
            "person_count": len(due_ready_persons),
            "record_count": int(f_counts.get("due_ready_n") or 0),
        },
        "due_pending": {
            "person_count": len(due_pending_persons),
            "record_count": int(f_counts.get("due_pending_n") or 0),
        },
        "new_check": {
            "person_count": len(new_check_persons),
            "record_count": sum(
                len([s for s in it["sources"] if s.get("bucket") == "new_check"])
                for it in new_check_persons
            ),
        },
        "praise_worthy": {
            "person_count": len(praise_persons),
            "record_count": sum(
                len([s for s in it["sources"] if s.get("bucket") == "praise_worthy"])
                for it in praise_persons
            ),
        },
    }

    return {
        "calc_version": QUEUE_CALC_VERSION,
        "mode": ctx.mode,
        "as_of": as_of.isoformat() if isinstance(as_of, date) else str(as_of),
        "anchor_exam": (
            {
                "exam_key": anchor_entry.get("exam_key") or anchor_entry["exam_name"],
                "exam_name": anchor_entry["exam_name"],
                "exam_date": anchor_entry.get("exam_date"),
            }
            if anchor_entry
            else None
        ),
        "exams": [
            {
                "exam_key": e.get("exam_key") or e["exam_name"],
                "exam_name": e["exam_name"],
                "exam_date": e.get("exam_date"),
            }
            for e in summaries
        ],
        "buckets": buckets_summary,
        "totals": {
            "person_count": len(items),
            "record_count": sum(len(it["sources"]) for it in items),
            "open_follow_up_records": int(f_counts.get("open_n") or 0),
            "due_follow_up_records": int(f_counts.get("due_n") or 0),
            "manual_person_count": manual_person_count,
            "deferred_person_count": deferred_person_count,
        },
        "items": items,
    }


def apply_queue_action(
    db: Session,
    scope,
    *,
    person_id: int,
    action_type: str,
    reason: Optional[str] = None,
    defer_until: Optional[str] = None,
    evidence_key: Optional[str] = None,
    clear_action_type: Optional[str] = None,
) -> dict:
    """持久化统一关注队列的教师处置：手动补选、暂缓、核实、记录表扬、清除状态。"""
    ctx = _as_context(scope)
    if action_type not in QUEUE_ACTION_TYPES:
        raise InvalidScopeParam(
            "unsupported queue action_type",
            details={"param": "action_type", "allowed": list(QUEUE_ACTION_TYPES)},
        )
    if person_id not in ctx.member_person_ids:
        raise ResourceOutOfScope(
            "学生不在当前工作台名册范围内",
            details={"person_id": person_id},
        )
    subject_scope = ctx.subject if ctx.mode == "teaching" else None
    as_of = ctx.as_of
    clean_reason = (reason or "").strip() or None

    base_q = db.query(WsAttentionQueueAction).filter(
        WsAttentionQueueAction.data_domain == ctx.data_domain,
        WsAttentionQueueAction.academic_year_id == ctx.academic_year_id,
        WsAttentionQueueAction.person_id == person_id,
        WsAttentionQueueAction.active == 1,
    )
    if ctx.mode == "teaching":
        base_q = base_q.filter(WsAttentionQueueAction.subject_scope == subject_scope)
    else:
        base_q = base_q.filter(WsAttentionQueueAction.subject_scope.is_(None))

    if action_type == "clear":
        target_types = (
            [clear_action_type]
            if clear_action_type in ("manual_add", "defer", "verify", "praise")
            else ["manual_add", "defer", "verify"]
        )
        cleared = 0
        for row in base_q.filter(WsAttentionQueueAction.action_type.in_(target_types)).all():
            row.active = 0
            row.updated_at = datetime.utcnow()
            cleared += 1
        db.commit()
        return {"ok": True, "action_type": "clear", "person_id": person_id, "cleared": cleared}

    parsed_defer: Optional[date] = None
    if action_type == "defer":
        if defer_until:
            try:
                parsed_defer = date.fromisoformat(defer_until.strip())
            except ValueError as exc:
                raise InvalidScopeParam(
                    "defer_until must be YYYY-MM-DD",
                    details={"param": "defer_until", "defer_until": defer_until},
                ) from exc
            if parsed_defer < as_of:
                raise InvalidScopeParam(
                    "暂缓日期不得早于今天",
                    details={"param": "defer_until", "defer_until": defer_until},
                )
        else:
            parsed_defer = as_of + timedelta(days=7)

    # Mutually exclusive queue state transitions:
    # - manual_add clears prior manual_add/defer so the student enters new_check immediately
    # - verify clears current manual_add/defer, and only deduplicates an existing verify for the
    #   SAME evidence_key (preserving historical verify records for other evidence_keys!)
    # - defer clears prior defer
    clean_ev_key = (evidence_key or "").strip() or None
    already_warned: Optional[int] = None
    if action_type == "manual_add":
        # B6 (#13)：补选时刻快照「系统此刻是否也在提醒该生」——漏报分析据此
        # 区分「补选且系统漏报」与「补选但系统本已提醒」，与未提醒抽查
        # （ws_missed_alert_sample）互相独立、分别核对。
        from app.api.homework import _stats_excluded_ids

        already_warned = (
            1
            if _person_has_system_alert(
                db, ctx, person_id, _stats_excluded_ids(db, ctx.data_domain, ctx.class_ids)
            )
            else 0
        )
        for row in base_q.filter(
            WsAttentionQueueAction.action_type.in_(("manual_add", "defer"))
        ).all():
            row.active = 0
            row.updated_at = datetime.utcnow()
    elif action_type == "verify":
        for row in base_q.filter(
            WsAttentionQueueAction.action_type.in_(("manual_add", "defer"))
        ).all():
            row.active = 0
            row.updated_at = datetime.utcnow()
        dup_verify_q = base_q.filter(WsAttentionQueueAction.action_type == "verify")
        if clean_ev_key is not None:
            dup_verify_q = dup_verify_q.filter(WsAttentionQueueAction.evidence_key == clean_ev_key)
        else:
            dup_verify_q = dup_verify_q.filter(WsAttentionQueueAction.evidence_key.is_(None))
        for row in dup_verify_q.all():
            row.active = 0
            row.updated_at = datetime.utcnow()
    elif action_type == "defer":
        for row in base_q.filter(
            WsAttentionQueueAction.action_type == "defer"
        ).all():
            row.active = 0
            row.updated_at = datetime.utcnow()

    created_note_id: Optional[int] = None
    if action_type == "praise":
        praise_text = clean_reason or "学习进步或课堂表现优秀，予以表扬"
        note = WsStudentNote(
            data_domain=ctx.data_domain,
            person_id=person_id,
            date=as_of,
            category="奖惩",
            content=praise_text,
            subject_scope=subject_scope,
            source="attention_praise",
            follow_up_done=0,
        )
        db.add(note)
        db.flush()
        created_note_id = note.id
        clean_reason = praise_text

    action_row = WsAttentionQueueAction(
        data_domain=ctx.data_domain,
        academic_year_id=ctx.academic_year_id,
        subject_scope=subject_scope,
        person_id=person_id,
        action_type=action_type,
        reason=clean_reason,
        defer_until=parsed_defer,
        evidence_key=(evidence_key or "").strip() or None,
        already_warned=already_warned,
        active=1,
    )
    db.add(action_row)
    db.commit()
    return {
        "ok": True,
        "id": action_row.id,
        "action_type": action_type,
        "person_id": person_id,
        "defer_until": parsed_defer.isoformat() if parsed_defer else None,
        "reason": clean_reason,
        "note_id": created_note_id,
        "already_warned": already_warned,
    }


# ────────────────────────── 服务入口 ──────────────────────────


def action_summary(db: Session, scope, academic_year_id: int) -> dict:
    """教师行动首页摘要（契约 p2-contracts.md §3 响应形状的唯一实现 + B3 统一队列）。"""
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
    unified = query_follow_ups(db, ctx, as_of=as_of)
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
            "follow_ups": {
                **unified["counts"],
                "units": unified["units"],
                "date_windows": unified["date_windows"],
            },
        },
    }
