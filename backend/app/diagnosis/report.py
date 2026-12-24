"""P2-C3 诊断版学生报告服务（契约 docs/diagnosis-roadmap/p2-contracts.md §4）。

服务签名::

    student_report(db, scope, person_id: int, academic_year_id: int,
                   exam_name: Optional[str] = None) -> dict

HTTP：``GET /api/v1/{homeroom|teaching}/diagnosis/report?person_id=&academic_year_id=&exam_name=<可选，缺省最近一场>``

口径红线（契约 §4 + P1 §0，违反即返工）：
- 计算同源：学习状态一律出自 B1 ``app.diagnosis.features.student_features``
  与 B2 ``app.diagnosis.types.classify_student``（六类指标与类型判定的唯一
  实现），本模块不另算第二口径；显式锚定非最近一场考试时，各科百分位与
  偏科仍复用同一批共享定义（``definitions.normalized_percentile`` /
  ``subject_weakness_subjects``）与 B1 的分组/连缺辅助函数。
- 三层分节标注：事实（fact）＝可直接读出的数据；规则判断（rule_judgment）
  ＝由共享口径与阈值规则生成；建议（suggestion）＝由证据生成的「值得关注
  事项」。每节携带 ``layer`` 字段，``layer_legend`` 给出图例。
- 建议纪律：1–3 条、每条以「值得关注：」开头、由 B2 evidence 与 B1 特征值
  生成并附 ``based_on``（可追溯）；绝不表述为因果或提分保证（措辞黑名单
  由测试把守）；``generated: true``；教师编辑仅在前端本地（``edit_scope:
  "frontend_local_only"``），后端不提供任何建议写入路径。
- 缺失纪律：缺考不转 0、不进分母、不残留；任何指标缺输入 → null/[] +
  ``missing_reason``（沿用 B1 词表），数据不足态原样透传。
- 双工作台范围与 P1 一致：homeroom=本班全科+总分；teaching=仅任教学科，
  无总分行时总体类指标如实 not_computable，绝不跨域取数。档案摘录遵守
  N01 域隔离（只读本域）+ ``_human_notes_filter``（排除系统辅助行）。
- 家长预览有独立的允许公开字段，仅读本人的学习过程事实。

``exam_name`` 语义：仅重新锚定 ``subject_performance``（各科百分位与偏科）；
学习状态（B1/B2 学年口径）与作业行为（7/30 天窗口，锚定 scope.as_of）不受
影响。显式考试在该生可读事实中不存在 → 422 invalid_scope_param。
"""

from datetime import timedelta
from typing import Dict, List, Literal, Optional, Tuple

from pydantic import BaseModel, ConfigDict

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.analysis import definitions as defs
from app.analysis import validity as val
from app.api import _queries as q
from app.api.homework import DEFAULT_TOTAL_TYPE, _is_pure_missing, _person_events
from app.core.errors import InvalidScopeParam, ResourceOutOfScope
from app.db.workspace_models import WsStudentNote
from app.diagnosis import thresholds as th
from app.diagnosis import types as diagnosis_types
from app.diagnosis.features import (
    MAIN3_ABSENT,
    NO_EXAM_DATA,
    NO_MAIN3_PERCENTILE,
    NO_MAIN3_ROW,
    _ScopeShim,
    _consecutive_weak_exams,
    _group_exams,
    _ordered_exam_names,
    resolve_exam_key,
    student_features,
)
from app.diagnosis.thresholds import TEACHING_NO_TOTAL
from app.diagnosis.types import classify_student

# 本波口径版本（契约 p2 §0：本波版本号 p2-v1；B1/B2 数据自身仍携带 p1-v1）
CALC_VERSION = "p2-v1"

# 档案「观察/谈话」类摘录范围（契约 §4「档案中『观察/谈话』类摘录」）：
# notes/router.py CATEGORIES 中点名的两类；家访/家长沟通/奖惩等其他类别不进摘录。
OBSERVATION_CATEGORIES = ("谈话", "观察")
OBSERVATION_LIMIT = 10  # 摘录条数上限（超出 truncated=true，total 仍如实）

LAYER_LEGEND: Dict[str, str] = {
    "fact": "事实：来自可读事实的直接数据（各科百分位、作业窗口计数、档案摘录）；缺考/缺失如实标注，不转 0",
    "rule_judgment": "规则判断：由共享口径与阈值规则（app/analysis/definitions + diagnosis 阈值）生成，非直接事实",
    "suggestion": "建议：由证据生成的值得关注事项（generated=true），仅供参考；不构成因果结论或提分保证",
}

SUGGESTION_DISCLAIMER = (
    "以下建议由数据与规则自动生成（generated=true），仅供参考，"
    "不构成因果结论或提分保证；教师编辑仅保存在前端本地，不入库。"
)

SUGGESTION_EDIT_SCOPE = "frontend_local_only"


# ────────────────────────────── 服务入口 ──────────────────────────────


def student_report(
    db: Session,
    scope,
    person_id: int,
    academic_year_id: int,
    exam_name: Optional[str] = None,
) -> dict:
    """诊断版学生报告：四节 + 建议（契约 §4 的唯一实现）。"""
    if isinstance(scope, dict):
        scope = _ScopeShim(scope)
    # B1 唯一口径（含学年校验 422 与越界 person 404）；B2 唯一口径
    features = student_features(db, scope, person_id, academic_year_id)
    types = classify_student(features)

    anchor, anchor_label, exams, ordered, anchor_source = _resolve_anchor(
        db, scope, person_id, exam_name
    )
    teaching = (getattr(scope, "data_domain", None) or getattr(scope, "mode", None)) == "teaching"

    return {
        "person_id": person_id,
        "name": q.names_for(db, [person_id]).get(person_id),
        "academic_year_id": scope.academic_year_id,
        "scope_mode": scope.mode,
        "data_domain": scope.data_domain,
        "calc_version": CALC_VERSION,
        "as_of": scope.as_of.isoformat(),
        # 展示字段一律人类可读考试名（修复 3：绝不出 event:123 内部编号）；
        # 稳定定位键另附 exam_key（无事件事实 exam_key==exam_name）。
        "exam_name": anchor_label,
        "exam_key": anchor,
        "exam_name_source": anchor_source,
        "layer_legend": LAYER_LEGEND,
        "evidence": _report_evidence(scope, exams, ordered, anchor),
        "learning_state": _learning_state(features, types),
        "subject_performance": _subject_performance(features, exams, ordered, anchor, teaching),
        "behavior": _behavior(features),
        "teacher_observations": _teacher_observations(db, scope, person_id),
        "suggestions": _suggestions_section(features, types),
        "data_quality": features["data_quality"],
    }


def _report_evidence(scope, exams, ordered, anchor) -> dict:
    """引用可读事实，样本数是本人的有效记录数，不能用作年级排名分母。"""
    citations = []
    for key in reversed(ordered):
        bucket = exams[key]
        rows = []
        for column, facts in (("subject", bucket["subjects"]), ("total_type", bucket["totals"])):
            for label, fact in facts.items():
                if not label:
                    continue
                value = val.evaluate_fact_validity(fact, **{column: label})
                rows.append({
                    "label": label,
                    "kind": column,
                    "score": value.score,
                    "grade_score": value.grade_score,
                    "source": fact.source,
                })
        citations.append({
            "exam_key": key,
            "exam_name": bucket["exam_name"],
            "exam_date": bucket["display_date"],
            "valid_rows": sum(row["score"] is not None for row in rows),
            "total_rows": len(rows),
            "rows": rows,
        })
    return {
        "scope": {
            "academic_year_id": scope.academic_year_id,
            "term_id": getattr(scope, "term_id", None),
            "subject": getattr(scope, "subject", None),
        },
        "exams": citations,
        "check_questions": [
            ("所选考次的原始分、等级分和缺考登记是否与原表一致？"
             if anchor else "当前范围内是否已有成绩，所选学年、学期和班级是否正确？"),
            "核对参照群体与分母，再解释变化。有没有缺失或口径不同的场次？",
            "下次复查要用哪次考试、作业收交或课堂记录核对措施？",
        ],
    }


class ParentScore(BaseModel):
    model_config = ConfigDict(extra="forbid")

    subject: str
    score: float | None
    grade_score: float | None
    recorded: bool


class ParentExam(BaseModel):
    model_config = ConfigDict(extra="forbid")

    date: str | None
    subjects: list[ParentScore]


class ParentHomework(BaseModel):
    model_config = ConfigDict(extra="forbid")

    days: int
    recorded_batches: int
    missing_batches: int


class ParentReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    audience: Literal["parent"] = "parent"
    name: str | None
    as_of: str
    exams: list[ParentExam]
    homework: ParentHomework
    suggestions: list[str]


def parent_report(db: Session, scope, person_id: int) -> ParentReport:
    """家长预览允许公开的个人事实和固定建议。教师诊断、档案及自由文本不参与装配。"""
    require_report_member(scope, person_id)
    exams = _group_exams(q.readable_facts(db, scope, member_ids=[person_id]), db)
    public_exams = []
    for key in reversed(_ordered_exam_names(exams)):
        exam = exams[key]
        subjects = []
        for subject in defs.CANONICAL_SUBJECT_ORDER:
            fact = exam["subjects"].get(subject)
            if fact is not None:
                score = val.evaluate_fact_validity(fact, subject=subject)
                subjects.append(ParentScore(
                    subject=subject, score=score.score, grade_score=score.grade_score,
                    recorded=score.is_valid,
                ))
        if subjects:
            public_exams.append(ParentExam(date=exam["display_date"], subjects=subjects))
        if len(public_exams) == 3:
            break

    days = th.HOMEWORK_WINDOW_30D
    start = scope.as_of - timedelta(days=days - 1)
    events, _ = _person_events(
        db, scope, person_id, academic_year_id=scope.academic_year_id, all_history=False
    )
    batches = [
        submission for batch, submission in events
        if batch.data_domain == scope.data_domain
        and batch.class_ref_id in scope.class_ids
        and batch.subject in defs.CANONICAL_SUBJECT_ORDER
        and start <= batch.assigned_date <= scope.as_of
    ]
    missing = sum(_is_pure_missing(submission) for submission in batches)
    suggestions = []
    if any(row.recorded for exam in public_exams for row in exam.subjects):
        suggestions.append("选一道近期做错的题，写出错因与订正步骤，一周后再做一次。")
    if missing:
        suggestions.append("和孩子一起核对近期作业，列出补交顺序并约定完成时间。")
    return ParentReport(
        name=q.names_for(db, [person_id]).get(person_id),
        as_of=scope.as_of.isoformat(),
        exams=public_exams,
        homework=ParentHomework(days=days, recorded_batches=len(batches), missing_batches=missing),
        suggestions=suggestions,
    )


def require_report_member(scope, person_id: int) -> None:
    if person_id not in scope.member_person_ids:
        raise ResourceOutOfScope("person not in current scope", details={"person_id": person_id})


# ────────────────────────────── 锚定考试 ──────────────────────────────


def _resolve_anchor(
    db: Session,
    scope,
    person_id: int,
    exam_name: Optional[str],
) -> Tuple[Optional[str], Optional[str], Dict[str, dict], List[str], str]:
    """解析 subject_performance 的锚定考试（缺省=最近一场有数据考试）。

    返回 (anchor_key, anchor_label, exams, ordered, source)；anchor_key 是
    ``_group_exams`` 分组 key（event:N / 无事件=考试名，入参传 key 或唯一
    考试名均解析到同一 bucket，修复 3），anchor_label 为人类可读考试名。
    exams/ordered 与 B1 特征层同源（readable_facts → _group_exams →
    _ordered_exam_names）。"""
    entries = q.readable_facts(db, scope, member_ids=[person_id])
    exams = _group_exams(entries, db)
    ordered = _ordered_exam_names(exams)
    if exam_name is None or exam_name == "":
        latest = ordered[-1] if ordered else None
        label = exams[latest]["exam_name"] if latest is not None else None
        return latest, label, exams, ordered, "default_latest"
    resolved = resolve_exam_key(exams, exam_name)
    if resolved is None:
        raise InvalidScopeParam(
            "exam_name not found in the student's readable exams",
            details={
                "exam_name": exam_name,
                # 双标清单（修复 3）：同名多场时只有 exam_key 能唯一定位
                "available_exams": [
                    f"{exams[key].get('exam_name', key)} ({key})" for key in ordered
                ],
            },
        )
    return resolved, exams[resolved].get("exam_name", resolved), exams, ordered, "explicit"


# ────────────────────────────── 节 1：学习状态（规则判断层） ──────────────────────────────


def _learning_state(features: dict, types: dict) -> dict:
    """事实 + 趋势 + 稳定性摘要：B2 判定与 B1 指标原样透传（同源唯一口径）。

    A5 / #7：``facts`` 是唯一判定输出（位置/变化/跨度/相对弱科/作业并列），
    ``rules_version`` / ``thresholds`` 随输出；``main_type`` / ``secondary_tags``
    只是给旧客户端的兼容投影。"""
    indicators = features["indicators"]
    current_level = indicators["current_level"]
    return {
        "layer": "rule_judgment",
        "summary_source": "B1 student_features + B2 classify_student（同源唯一口径）",
        "rules_version": types["rules_version"],
        "facts": types["facts"],
        "legacy_types": types["legacy_types"],
        "main_type": types["main_type"],
        "secondary_tags": types["secondary_tags"],
        "classification_status": types["classification_status"],
        "evidence": types["evidence"],
        "thresholds": types["thresholds"],
        "latest_exam_name": current_level.get("exam_name"),
        "latest_exam_key": current_level.get("exam_key"),
        "latest_exam_as_of": current_level.get("as_of"),
        "main3": current_level.get("main3"),
        "bands": current_level.get("bands"),
        "trend": indicators["trend"],
        "stability": indicators["stability"],
    }


# ────────────────────────────── 节 2：各科表现（事实层 + 偏科规则标注） ──────────────────────────────


def _subject_performance(
    features: dict,
    exams: Dict[str, dict],
    ordered: List[str],
    anchor: Optional[str],
    teaching: bool = False,
) -> dict:
    """各科百分位与偏科（anchor 为分组 key；输出人类可读名 + exam_key）。

    锚定=最近一场时直接复用 B1 current_level.subjects 与 imbalance（逐字段
    同源）；锚定=更早一场时按同一批共享定义重建（normalized_percentile /
    subject_weakness_subjects / B1 连续偏科辅助），偏科基准=该场主三门百分位。"""
    latest = ordered[-1] if ordered else None
    if anchor is None:
        return {
            "layer": "fact",
            "exam_name": None,
            "exam_key": None,
            "subjects": [],
            "imbalance": _imbalance_payload("not_computable", NO_EXAM_DATA),
        }
    if anchor == latest:
        current_level = features["indicators"]["current_level"]
        return {
            "layer": "fact",
            "exam_name": current_level.get("exam_name", exams[anchor].get("exam_name", anchor)),
            "exam_key": anchor,
            "subjects": current_level["subjects"],
            "imbalance": _imbalance_payload(
                features["indicators"]["imbalance"]["status"],
                features["indicators"]["imbalance"]["missing_reason"],
                features["indicators"]["imbalance"]["subjects"],
                features["indicators"]["imbalance"]["severe"],
            ),
        }
    bucket = exams[anchor]
    subjects = []
    for subject, fact in sorted(bucket["subjects"].items()):
        if not subject:
            continue
        sfv = val.evaluate_fact_validity(fact, subject=subject)
        if not sfv.is_valid:
            # 缺考/非法原始分科目：行保留、值一律 null（残留百分位/等级分绝不取）
            subjects.append({"subject": subject, "percentile": None, "grade_score": None})
            continue
        subjects.append(
            {
                "subject": subject,
                "percentile": round(sfv.grade_percentile, 4) if sfv.grade_percentile is not None else None,
                "grade_score": sfv.grade_score,
            }
        )
    ordered_upto = ordered[: ordered.index(anchor) + 1]
    return {
        "layer": "fact",
        "exam_name": bucket.get("exam_name", anchor),
        "exam_key": anchor,
        "subjects": subjects,
        "imbalance": _imbalance_for_anchor(exams, ordered_upto, bucket, teaching),
    }


def _imbalance_for_anchor(
    exams: Dict[str, dict], ordered_upto: List[str], bucket: dict, teaching: bool = False
) -> dict:
    """锚定考试的偏科：与 B1 _imbalance_indicator 同一口径（共享定义 +
    连续场数从锚定场向前数，任一侧缺失即断）。"""
    main3_row = bucket["totals"].get(DEFAULT_TOTAL_TYPE)
    if main3_row is None:
        return _imbalance_payload(
            "not_computable", TEACHING_NO_TOTAL if teaching else NO_MAIN3_ROW
        )
    main3_fv = val.evaluate_fact_validity(main3_row, total_type=DEFAULT_TOTAL_TYPE)
    if not main3_fv.is_valid:
        reason = val.STATUS_INVALID_SCORE if main3_fv.status == val.STATUS_INVALID_SCORE else MAIN3_ABSENT
        return _imbalance_payload("not_computable", reason)
    base = main3_fv.grade_percentile
    if base is None:
        return _imbalance_payload("not_computable", NO_MAIN3_PERCENTILE)
    subjects = []
    for subject, fact in sorted(bucket["subjects"].items()):
        if not subject:
            continue
        sfv = val.evaluate_fact_validity(fact, subject=subject)
        if not sfv.is_valid or sfv.grade_percentile is None:
            continue  # 缺考/非法原始分/无有效百分位：该科本场不可比，不判不残留
        percentile = sfv.grade_percentile
        consecutive = _consecutive_weak_exams(exams, ordered_upto, subject, percentile, base)
        subjects.append(
            {
                "subject": subject,
                # 百分点定点值（与 B1 同一口径：70/50、60/40、50/30 恰差 20 判定一致）
                "diff_pct_point": defs.pct_point_diff(percentile, base),
                "consecutive_exams": consecutive,
            }
        )
    severe = sorted(
        entry["subject"]
        for entry in subjects
        if entry["consecutive_exams"] >= th.IMBALANCE_MIN_CONSECUTIVE
    )
    return _imbalance_payload("ok", None, subjects, severe)


def _imbalance_payload(
    status: str,
    reason: Optional[str],
    subjects: Optional[list] = None,
    severe: Optional[list] = None,
) -> dict:
    """偏科子块（嵌套规则判断层标注：偏科=规则判断，各科百分位本身=事实）。"""
    return {
        "layer": "rule_judgment",
        "status": status,
        "missing_reason": reason,
        "subjects": subjects or [],
        "severe": severe or [],
    }


# ────────────────────────────── 节 3：作业行为（事实层） ──────────────────────────────


def _behavior(features: dict) -> dict:
    """作业行为窗口数据：B1 homework_behavior 原样透传 + 窗口说明。"""
    homework = features["indicators"]["homework_behavior"]
    return {
        "layer": "fact",
        "window_note": (
            f"近 {th.HOMEWORK_WINDOW_7D}/{th.HOMEWORK_WINDOW_30D} 天按自然日回溯、"
            "窗口边界含当日；例外登记（忘带/请假/出勤）不计缺交；"
            "无有效批次时只给计数特征"
        ),
        **homework,
    }


# ────────────────────────────── 节 4：教师观察摘录（事实层） ──────────────────────────────


def _teacher_observations(db: Session, scope, person_id: int) -> dict:
    """档案「观察/谈话」类摘录：N01 域隔离（只读本域）+ 排除系统辅助行。"""
    from app.api.students_mgmt import _human_notes_filter

    query = db.query(WsStudentNote).filter(
        WsStudentNote.data_domain == scope.data_domain,
        WsStudentNote.person_id == person_id,
        WsStudentNote.category.in_(OBSERVATION_CATEGORIES),
        _human_notes_filter(),
    )
    if scope.mode == "teaching" and scope.subject:
        query = query.filter(or_(
            WsStudentNote.subject_scope.is_(None),
            WsStudentNote.subject_scope == "",
            WsStudentNote.subject_scope == scope.subject,
        ))
    rows = query.order_by(WsStudentNote.date.desc(), WsStudentNote.id.desc()).all()
    items = [
        {
            "id": note.id,
            "date": note.date.isoformat(),
            "category": note.category,
            "content": note.content,
        }
        for note in rows[:OBSERVATION_LIMIT]
    ]
    return {
        "layer": "fact",
        "visible_domain": scope.data_domain,
        "categories": list(OBSERVATION_CATEGORIES),
        "limit": OBSERVATION_LIMIT,
        "total": len(rows),
        "truncated": len(rows) > OBSERVATION_LIMIT,
        "items": items,
    }


# ────────────────────────────── 节 5：建议（建议层，generated） ──────────────────────────────


def _item(index: int, text: str, based_on: List[str]) -> dict:
    return {"id": f"sug-{index}", "text": text, "based_on": based_on}


def _int(value) -> Optional[int]:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _generate_suggestions(features: dict, types: dict) -> List[dict]:
    """由 B2 事实与 B1 特征值生成 1–3 条「值得关注事项」。

    A5 / #7：触发器读 ``types["facts"]``——一条下降事实只出一条建议，作业、
    相对弱科、波动各自并列，不再因「综合风险」重复。按固定顺序截取前 3 条；
    全部未命中时给观察性兜底条，保证 1–3 条。措辞纪律：每条以「值得关注：」
    开头，只描述已观察到的事实并给观察性建议，绝不出现因果或提分保证表述
    （测试把守）。based_on：优先引用兼容投影里的历史类型名，否则引用事实
    标签（可追溯，不引入第二口径）。"""
    indicators = features["indicators"]
    trend = indicators.get("trend") or {}
    bands = (indicators.get("current_level") or {}).get("bands") or {}
    facts = types.get("facts") or []
    shown_types = [types.get("main_type"), *(types.get("secondary_tags") or [])]
    candidates: List[dict] = []

    def by(code: str) -> List[dict]:
        return [fact for fact in facts if fact.get("code") == code]

    def any_of(codes) -> List[dict]:
        return [fact for fact in facts if fact.get("code") in codes]

    def ref(legacy_name: str, fallback: str) -> List[str]:
        return [legacy_name] if legacy_name in shown_types else [fallback]

    # 1) 下降事实（持续或短期，只有一条）
    declines = any_of(diagnosis_types.DECLINE_FACT_CODES)
    if declines:
        detail = declines[0]["detail"]
        last = trend.get("last_change") or {}
        rank_change = _int(last.get("rank_change"))
        if last.get("from") and last.get("to") and rank_change is not None and "名次变化" not in detail:
            detail += (
                f"；最近一次 {last['from']}→{last['to']} 名次变化 {rank_change:+d} 名"
                "（负值=名次提升）"
            )
        legacy = next(
            (name for name in ("持续下滑型", "短期下滑型") if name in shown_types), None
        )
        candidates.append(
            (
                f"值得关注：最近几场考试主三门名次呈退步方向（{detail}）；"
                "建议结合课堂表现与作业情况了解具体情况",
                [legacy] if legacy else [declines[0]["label"]],
            )
        )

    # 2) 作业事实（缺交计数/连缺天数达到 B2 同一阈值）：事实层各自并列，
    #    建议层合并为一条，免得挤占 1–3 条的上限
    homework_facts = by(diagnosis_types.FACT_HOMEWORK_MISSING) + by(diagnosis_types.FACT_HOMEWORK_STREAK)
    if homework_facts:
        candidates.append(
            (
                f"值得关注：作业{'、'.join(fact['detail'] for fact in homework_facts)}"
                "（近 7/30 天作业窗口数据）；建议关注近期的作业完成情况",
                ref("作业风险型", "作业缺交/连缺"),
            )
        )

    # 3) 相对弱科（同科连续多场、两侧同为年级百分位）
    weaknesses = by(diagnosis_types.FACT_RELATIVE_WEAKNESS)
    if weaknesses:
        detail = "；".join(fact["detail"] for fact in weaknesses)
        candidates.append(
            (
                f"值得关注：{detail}；建议关注对应学科的学习状态",
                ref("明显偏科型", "相对偏弱"),
            )
        )

    # 4) 方向反转（极差只描述跨度，只有反转证据才是波动）
    volatile = by(diagnosis_types.FACT_VOLATILE)
    if volatile:
        candidates.append(
            (
                f"值得关注：{volatile[0]['detail']}；建议持续观察稳定性",
                ref("高位波动型", "成绩稳定性"),
            )
        )

    # 5) 位置（临界/薄弱是最近一场的位置，不是风险升级）
    positions = by(diagnosis_types.FACT_POSITION_CRITICAL) + by(diagnosis_types.FACT_POSITION_WEAK)
    if positions:
        band_label = positions[0]["label"]
        candidates.append(
            (
                f"值得关注：最近一场处于{band_label}（学校段位口径）；建议保持关注",
                ["学段位置（临界/薄弱）"],
            )
        )

    # 6) 数据不足（B2 insufficient_data 门）
    if types.get("classification_status") == "insufficient_data":
        valid_n = (features.get("data_quality") or {}).get("valid_exam_count")
        shown = valid_n if valid_n is not None else "未知"
        candidates.append(
            (
                f"值得关注：有效考试数据不足 2 场（现有 {shown} 场），"
                "趋势/稳定性/相对弱科不判；建议待后续考试数据补全后再评估",
                ["有效考试场数"],
            )
        )

    # 7) 兜底：无风险类事实时给观察性条目（保证 1–3 条）
    if not candidates:
        main_type = types.get("main_type")
        if main_type:
            candidates.append(
                (
                    f"值得关注：暂无退步、作业异常或波动类事实（兼容类型：{main_type}）；"
                    "建议保持常规观察节奏",
                    [main_type],
                )
            )
        else:
            candidates.append(
                (
                    "值得关注：暂无退步、作业异常或波动类事实；建议保持常规观察节奏",
                    ["classification_status"],
                )
            )

    return [
        _item(index, text, based_on)
        for index, (text, based_on) in enumerate(candidates[:3], start=1)
    ]


def _suggestions_section(features: dict, types: dict) -> dict:
    return {
        "layer": "suggestion",
        "generated": True,
        "edit_scope": SUGGESTION_EDIT_SCOPE,
        "disclaimer": SUGGESTION_DISCLAIMER,
        "items": _generate_suggestions(features, types),
    }
