"""Local item-score statistics, caching, filtering, export & personal detail (D6 / #22).

纯本地核算引擎（绝不调用任何 AI / LLM / 外部网络服务）：
- 严格限定单个 ``paper_version_id`` 与当前教学工作台权限范围，禁止跨卷混算；
- 复用 D2/D3 存储结构（``WsPaperVersion`` / ``WsPaperScoringItem`` / ``WsPaperItemGroup`` /
  ``WsPaperClassImport`` / ``WsPaperStudentResponse`` / ``WsPaperItemScore``）与 A1
  有效性判断（``sanitize_raw_score`` / ``is_real_zero_score``）；
- 区分缺考（absent）、未录（unrecorded）、不适用选做（optional_unselected）、
  待核分（pending_verification）四类排除并给出明确原因；实考零分（0.0）计入分母；
- 仅已确认且有明确来源（非 unknown）的满分才参与得分率与失分计算；未知满分可查实得分
  与作答分布，但不算得分率、不算失分；
- 题组防重计：子项满分均已确认时仅计子项（整题 8 + 子项 3+5 合计严格为 8，绝非 16）；
  仅知整组满分时按整组计分单位计算、未知子项留空，且缺任一子项实得分时整组排除、绝不当零；
- 特殊计分：``regular`` 常规计入、``optional`` 仅计已选作答者有效满分、``bonus`` 单列不入
  常规分母、``excluded`` 不计入得分率与失分；
- 讲评表、班级同卷对照、学生 × 题目矩阵、筛选与 CSV 导出共享同一份 (student, unit) 计算口径；
- 仅呈现客观得分、满分、失分与作答事实，绝不从失分推断学生错因。
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
from collections import Counter
from datetime import date, datetime
from typing import Any, Optional, Sequence

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.analysis.validity import is_real_zero_score, sanitize_raw_score
from app.api import exam_events as events
from app.core.errors import InvalidScopeParam, ResourceOutOfScope
from app.db.workspace_models import (
    ScoreFact,
    TeachingClass,
    TeachingClassMember,
    WsPaperClassImport,
    WsPaperItemGroup,
    WsPaperItemScore,
    WsPaperScoringItem,
    WsPaperStatsCache,
    WsPaperStudentResponse,
    WsPaperVersion,
    WsStudentIdentity,
)

_FLOAT_TOL = 1e-6

# ── 状态词表 ──
CELL_VALID = "valid"
CELL_ABSENT = "absent"
CELL_UNRECORDED = "unrecorded"
CELL_OPTIONAL_UNSELECTED = "optional_unselected"
CELL_PENDING_VERIFICATION = "pending_verification"

CELL_STATUS_LABELS = {
    CELL_VALID: "实考",
    CELL_ABSENT: "缺考",
    CELL_UNRECORDED: "未录",
    CELL_OPTIONAL_UNSELECTED: "未选做",
    CELL_PENDING_VERIFICATION: "待核分",
}

RATE_STATUS_READY = "ready"
RATE_STATUS_NO_VALID_DENOM = "no_valid_denominator"
RATE_STATUS_UNCONFIRMED = "unconfirmed"
RATE_STATUS_UNKNOWN_MAX = "unknown_max"
RATE_STATUS_GROUP_ONLY = "group_only"
RATE_STATUS_EXCLUDED_MODE = "excluded_mode"

RATE_STATUS_LABELS = {
    RATE_STATUS_READY: "可计算",
    RATE_STATUS_NO_VALID_DENOM: "暂无有效作答",
    RATE_STATUS_UNCONFIRMED: "未确认",
    RATE_STATUS_UNKNOWN_MAX: "满分未知",
    RATE_STATUS_GROUP_ONLY: "仅知整题满分",
    RATE_STATUS_EXCLUDED_MODE: "不计分",
}

POINTS_SOURCE_LABELS = {
    "official": "官方满分字段",
    "rubric": "评分细则",
    "paper": "卷面",
    "shared_rule": "统一说明",
    "teacher": "教师核实",
    "unknown": "未知",
}

SCORING_MODE_LABELS = {
    "regular": "必做",
    "optional": "选做",
    "bonus": "加分",
    "excluded": "不计分",
}

DISCLAIMER_OBJECTIVE_ONLY = "仅呈现经核实的客观得分、分值出处与作答情况，不根据失分推断具体错因。"


def _round4(v: Optional[float]) -> Optional[float]:
    if v is None:
        return None
    return round(float(v), 4)


def _num_eq(a: float, b: float) -> bool:
    return abs(float(a) - float(b)) <= _FLOAT_TOL


def _extract_page_label(paper_path: Optional[str]) -> Optional[str]:
    """从 paper_path 中提取可用页码提示（如 'p2/Q12' → 'p2'，'第3页-16' → '第3页'）。"""
    if not paper_path:
        return None
    text = str(paper_path).strip()
    if not text:
        return None
    import re

    m = re.search(r"(第\s*\d+\s*页|[pP]\s*\d+(?:\s*[-~]\s*\d+)?)", text)
    if m:
        return m.group(1).replace(" ", "")
    return None


def _is_item_max_confirmed(item: WsPaperScoringItem) -> bool:
    if item.review_status != "confirmed":
        return False
    if item.max_points is None:
        return False
    cleaned, err = sanitize_raw_score(item.max_points)
    if err is not None or cleaned is None or cleaned <= 0:
        return False
    if (item.max_points_source or "unknown") == "unknown":
        return False
    return True


def _is_group_max_confirmed(group: WsPaperItemGroup) -> bool:
    if (group.confirm_seq or 0) <= 0:
        return False
    if group.max_points is None:
        return False
    cleaned, err = sanitize_raw_score(group.max_points)
    if err is not None or cleaned is None or cleaned <= 0:
        return False
    if (group.max_points_source or "unknown") == "unknown":
        return False
    return True


def _is_item_optional(item: WsPaperScoringItem) -> bool:
    mode = (getattr(item, "scoring_mode", None) or "regular").strip()
    return mode == "optional" or bool(item.is_optional)


def _effective_scoring_mode(item: WsPaperScoringItem) -> str:
    mode = (getattr(item, "scoring_mode", None) or "regular").strip()
    if mode not in ("regular", "optional", "bonus", "excluded"):
        mode = "regular"
    if mode == "regular" and bool(item.is_optional):
        return "optional"
    return mode


def _load_paper_in_scope(db: Session, ctx: Any, paper_version_id: int) -> WsPaperVersion:
    pv = db.get(WsPaperVersion, paper_version_id)
    if (
        pv is None
        or pv.academic_year_id != ctx.academic_year_id
        or pv.subject != ctx.subject
    ):
        raise ResourceOutOfScope("试卷版本不存在或不在当前学年学科范围内")
    return pv


def _normalize_scope_key(selected_class_ids: Sequence[int]) -> str:
    uniq = sorted({int(cid) for cid in selected_class_ids})
    if not uniq:
        return "classes:none"
    return "classes:" + ",".join(str(cid) for cid in uniq)


def _roster_members_for_classes(
    db: Session,
    class_ids: Sequence[int],
    exam_date: Optional[date],
) -> tuple[dict[int, list[int]], str]:
    """返回 ({class_id: [identity_id, ...]}, expected_status)。"""
    if not class_ids:
        return {}, "confirmed"
    rows = (
        db.query(TeachingClassMember)
        .filter(TeachingClassMember.teaching_class_id.in_(list(class_ids)))
        .order_by(TeachingClassMember.teaching_class_id, TeachingClassMember.identity_id)
        .all()
    )
    by_class: dict[int, set[int]] = {int(cid): set() for cid in class_ids}
    if exam_date is not None:
        expected_status = "confirmed"
        for m in rows:
            if (m.valid_from is None or m.valid_from <= exam_date) and (
                m.valid_to is None or m.valid_to >= exam_date
            ):
                by_class.setdefault(int(m.teaching_class_id), set()).add(int(m.identity_id))
    else:
        expected_status = "needs_check"
        for m in rows:
            by_class.setdefault(int(m.teaching_class_id), set()).add(int(m.identity_id))
    return {cid: sorted(ids) for cid, ids in by_class.items()}, expected_status


def _score_fact_absent_ids(
    db: Session,
    pv: WsPaperVersion,
    class_ids: Sequence[int],
    identity_ids: Sequence[int],
) -> set[int]:
    """若名册学生在本卷无响应行，检查 A1 ScoreFact 是否明确记录为缺考（score is NULL）。"""
    if not class_ids or not identity_ids:
        return set()
    q = db.query(ScoreFact).filter(
        ScoreFact.data_domain == "teaching",
        ScoreFact.academic_year_id == pv.academic_year_id,
        ScoreFact.subject == pv.subject,
        ScoreFact.total_type.is_(None),
        ScoreFact.class_ref_id.in_(list(class_ids)),
        ScoreFact.identity_id.in_(list(identity_ids)),
    )
    if pv.exam_event_id is not None:
        q = q.filter(ScoreFact.exam_event_id.in_(events.event_ids(db, pv.exam_event_id)))
    else:
        q = q.filter(
            ScoreFact.exam_event_id.is_(None),
            ScoreFact.exam_name == pv.exam_name,
        )
        if pv.exam_date is not None:
            q = q.filter(ScoreFact.exam_date == pv.exam_date)
        else:
            q = q.filter(ScoreFact.exam_date.is_(None))
    # 与 _queries._deduplicate_entries / validity.py 同口径：合并事件下按 identity_id
    # 取最高 ScoreFact.id 作为权威记录，避免旧事件 NULL 覆盖新事件有效实考分
    latest_by_person: dict[int, ScoreFact] = {}
    for sf in q.all():
        pid = int(sf.identity_id)
        prev = latest_by_person.get(pid)
        if prev is None or int(sf.id) > int(prev.id):
            latest_by_person[pid] = sf

    absent_ids: set[int] = set()
    for pid, sf in latest_by_person.items():
        cleaned, err = sanitize_raw_score(sf.score)
        if err is None and cleaned is None:
            absent_ids.add(pid)
    return absent_ids


def _compute_data_fingerprint(
    db: Session,
    pv: WsPaperVersion,
    class_imports: Sequence[WsPaperClassImport],
    items: Sequence[WsPaperScoringItem],
    groups: Sequence[WsPaperItemGroup],
    roster_by_class: dict[int, list[int]],
    absent_fact_ids: set[int],
) -> str:
    """生成稳定内容指纹，纳入逐条响应与小题得分/状态/作答/归属，识别原地等总分改分。"""
    import_ids = sorted(ci.id for ci in class_imports)
    resp_rows = (
        db.query(
            WsPaperStudentResponse.id,
            WsPaperStudentResponse.class_import_id,
            WsPaperStudentResponse.teaching_class_id,
            WsPaperStudentResponse.identity_id,
            WsPaperStudentResponse.match_status,
            WsPaperStudentResponse.row_status,
            WsPaperStudentResponse.student_name,
            WsPaperStudentResponse.student_id_text,
            WsPaperStudentResponse.reported_total,
            WsPaperStudentResponse.check_notes,
        )
        .filter(
            WsPaperStudentResponse.paper_version_id == pv.id,
            WsPaperStudentResponse.class_import_id.in_(import_ids),
        )
        .order_by(WsPaperStudentResponse.id)
        .all()
        if import_ids
        else []
    )
    resp_ids = [int(r[0]) for r in resp_rows]
    score_rows = (
        db.query(
            WsPaperItemScore.id,
            WsPaperItemScore.response_id,
            WsPaperItemScore.scoring_item_id,
            WsPaperItemScore.identity_id,
            WsPaperItemScore.score,
            WsPaperItemScore.score_status,
            WsPaperItemScore.raw_answer,
            WsPaperItemScore.raw_score_text,
        )
        .filter(
            WsPaperItemScore.paper_version_id == pv.id,
            WsPaperItemScore.response_id.in_(resp_ids),
        )
        .order_by(WsPaperItemScore.id)
        .all()
        if resp_ids
        else []
    )
    payload = {
        "pv": [
            pv.id,
            pv.status,
            pv.revision_counter,
            pv.paper_max,
            pv.paper_max_source,
            pv.exam_date.isoformat() if pv.exam_date else None,
        ],
        "imports": [
            [ci.id, ci.teaching_class_id, ci.status, ci.content_digest]
            for ci in sorted(class_imports, key=lambda x: x.id)
        ],
        "items": [
            [
                it.id,
                it.item_id,
                it.source_label,
                it.question_no,
                it.sub_no,
                it.group_key,
                it.group_label,
                bool(it.is_optional),
                _effective_scoring_mode(it),
                it.max_points,
                it.max_points_source,
                it.max_points_evidence,
                it.question_type,
                it.reference_answer,
                it.paper_path,
                it.primary_kp,
                it.secondary_kps or [],
                it.review_status,
                it.confirm_seq,
                it.sort_order,
            ]
            for it in sorted(items, key=lambda x: (x.sort_order, x.id))
        ],
        "groups": [
            [
                g.id,
                g.group_key,
                g.group_label,
                g.max_points,
                g.max_points_source,
                g.max_points_evidence,
                list(g.member_item_ids or []),
                bool(g.is_mixed),
                g.confirm_seq,
            ]
            for g in sorted(groups, key=lambda x: x.id)
        ],
        "responses": [
            [
                int(r[0]),
                int(r[1]),
                int(r[2]),
                int(r[3]) if r[3] is not None else None,
                r[4],
                r[5],
                r[6],
                r[7],
                round(float(r[8]), 6) if r[8] is not None else None,
                r[9] if isinstance(r[9], list) else None,
            ]
            for r in resp_rows
        ],
        "scores": [
            [
                int(s[0]),
                int(s[1]),
                int(s[2]),
                int(s[3]) if s[3] is not None else None,
                round(float(s[4]), 6) if s[4] is not None else None,
                s[5],
                s[6],
                s[7],
            ]
            for s in score_rows
        ],
        "roster": {str(k): v for k, v in sorted(roster_by_class.items())},
        "absent_facts": sorted(absent_fact_ids),
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _evaluate_raw_item_cell(
    item: WsPaperScoringItem,
    max_confirmed: Optional[float],
    resp: Optional[WsPaperStudentResponse],
    score_row: Optional[WsPaperItemScore],
    is_fact_absent: bool,
) -> dict[str, Any]:
    """评估单人在单个原始计分项上的客观状态（不猜 0、不臆断错因）。"""
    opt = _is_item_optional(item)

    if resp is None:
        if is_fact_absent:
            return {
                "status": CELL_ABSENT,
                "score": None,
                "raw_answer": None,
                "raw_score_text": None,
                "reason": "考试成绩记录为缺考，不计入统计",
            }
        return {
            "status": CELL_UNRECORDED,
            "score": None,
            "raw_answer": None,
            "raw_score_text": None,
            "reason": "名册内学生在当前试卷版本未录入成绩，不按零分计入",
        }

    if resp.row_status == "held":
        notes = resp.check_notes if isinstance(resp.check_notes, list) else []
        detail = "；".join(str(n) for n in notes if n) or "导入核对暂缓行"
        return {
            "status": CELL_PENDING_VERIFICATION,
            "score": None,
            "raw_answer": score_row.raw_answer if score_row else None,
            "raw_score_text": score_row.raw_score_text if score_row else None,
            "reason": f"待核分（待核对记录：{detail}），不计入统计",
        }

    if resp.match_status == "absent":
        return {
            "status": CELL_ABSENT,
            "score": None,
            "raw_answer": score_row.raw_answer if score_row else None,
            "raw_score_text": score_row.raw_score_text if score_row else None,
            "reason": "缺考，不计入统计",
        }

    if score_row is None:
        if opt:
            return {
                "status": CELL_OPTIONAL_UNSELECTED,
                "score": None,
                "raw_answer": None,
                "raw_score_text": None,
                "reason": "不适用选做题（未作答记录），不计入统计",
            }
        return {
            "status": CELL_UNRECORDED,
            "score": None,
            "raw_answer": None,
            "raw_score_text": None,
            "reason": "该题未录入实得分，不按零分计入",
        }

    st = score_row.score_status
    raw_ans = score_row.raw_answer.strip() if isinstance(score_row.raw_answer, str) and score_row.raw_answer.strip() else None
    raw_txt = score_row.raw_score_text

    if st == "absent":
        return {
            "status": CELL_ABSENT,
            "score": None,
            "raw_answer": raw_ans,
            "raw_score_text": raw_txt,
            "reason": "缺考，不计入统计",
        }

    if st == "optional_unselected":
        return {
            "status": CELL_OPTIONAL_UNSELECTED,
            "score": None,
            "raw_answer": raw_ans,
            "raw_score_text": raw_txt,
            "reason": "不适用选做题（未选作），不计入统计",
        }

    if st == "blank":
        if opt:
            return {
                "status": CELL_OPTIONAL_UNSELECTED,
                "score": None,
                "raw_answer": raw_ans,
                "raw_score_text": raw_txt,
                "reason": "选做题未填得分，按不适用选做排除",
            }
        return {
            "status": CELL_UNRECORDED,
            "score": None,
            "raw_answer": raw_ans,
            "raw_score_text": raw_txt,
            "reason": "得分单元格为空（未录），不按零分计入",
        }

    if st == "invalid":
        return {
            "status": CELL_PENDING_VERIFICATION,
            "score": None,
            "raw_answer": raw_ans,
            "raw_score_text": raw_txt,
            "reason": f"待核分（无法识别的原始分值「{raw_txt or ''}」），不计入统计",
        }

    # scored / zero -> 经 A1 sanitize_raw_score 复核
    cleaned, err = sanitize_raw_score(score_row.score)
    if err is not None or cleaned is None:
        return {
            "status": CELL_PENDING_VERIFICATION,
            "score": None,
            "raw_answer": raw_ans,
            "raw_score_text": raw_txt,
            "reason": f"待核分（无效分值：{raw_txt or score_row.score}），不计入统计",
        }

    if max_confirmed is not None and cleaned > max_confirmed + _FLOAT_TOL:
        return {
            "status": CELL_PENDING_VERIFICATION,
            "score": cleaned,
            "raw_answer": raw_ans,
            "raw_score_text": raw_txt,
            "reason": f"待核分（实得分 {cleaned:g} 超过已确认满分 {max_confirmed:g}），不计入统计",
        }

    return {
        "status": CELL_VALID,
        "score": round(cleaned, 4),
        "raw_answer": raw_ans,
        "raw_score_text": raw_txt,
        "reason": "实考 0 分（已计入统计）" if is_real_zero_score(cleaned) else None,
    }


def _evaluate_group_whole_cell(
    group: WsPaperItemGroup,
    group_max: float,
    member_items: Sequence[WsPaperScoringItem],
    member_evals: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    """整组计分单位逐人评估：只有全部成员子项均为 valid 且合计不超组满分才计入。

    只要缺任一子项实得分，一律排除，绝不把缺失子项当零分补齐。
    """
    if not member_evals:
        return {
            "status": CELL_UNRECORDED,
            "score": None,
            "raw_answer": None,
            "raw_score_text": None,
            "reason": "题组无成员计分项，不计入统计",
        }

    statuses = [ev["status"] for ev in member_evals]
    if all(s == CELL_ABSENT for s in statuses):
        return {
            "status": CELL_ABSENT,
            "score": None,
            "raw_answer": None,
            "raw_score_text": None,
            "reason": "整组缺考，不计入统计",
        }
    if all(s == CELL_OPTIONAL_UNSELECTED for s in statuses):
        return {
            "status": CELL_OPTIONAL_UNSELECTED,
            "score": None,
            "raw_answer": None,
            "raw_score_text": None,
            "reason": "整组未选做，不计入统计",
        }
    if any(s == CELL_PENDING_VERIFICATION for s in statuses):
        bad_labels = [
            it.source_label
            for it, ev in zip(member_items, member_evals)
            if ev["status"] == CELL_PENDING_VERIFICATION
        ]
        return {
            "status": CELL_PENDING_VERIFICATION,
            "score": None,
            "raw_answer": None,
            "raw_score_text": None,
            "reason": f"待核分（子项待核：{', '.join(bad_labels)}），不计入统计",
        }

    missing_labels = [
        it.source_label
        for it, ev in zip(member_items, member_evals)
        if ev["status"] != CELL_VALID
    ]
    if missing_labels:
        return {
            "status": CELL_UNRECORDED,
            "score": None,
            "raw_answer": None,
            "raw_score_text": None,
            "reason": f"缺少子项实得分（{', '.join(missing_labels)}），未按 0 分补齐，不计入统计",
        }

    total_score = round(sum(float(ev["score"]) for ev in member_evals), 4)
    if total_score < -_FLOAT_TOL or total_score > group_max + _FLOAT_TOL:
        return {
            "status": CELL_PENDING_VERIFICATION,
            "score": total_score,
            "raw_answer": None,
            "raw_score_text": None,
            "reason": f"待核分（组内实得分合计 {total_score:g} 超出已确认组满分 {group_max:g}），不计入统计",
        }

    return {
        "status": CELL_VALID,
        "score": total_score,
        "raw_answer": None,
        "raw_score_text": None,
        "reason": "实考 0 分（已计入统计）" if is_real_zero_score(total_score) else None,
    }


def _classify_cell(
    ev: dict[str, Any],
    max_points: Optional[float],
    unit_kind: str,
    rate_status: str,
    *,
    counted_in_total: bool = True,
) -> tuple[str, Optional[float], bool]:
    """返回 (category, loss, is_lost)。category: zero|partial|group_loss|full|indeterminable

    不计入常规总分分母的项（如 bonus 加分题、已按整组计入的拆分子项）统一归入
    ``indeterminable`` 且 ``is_lost=False``，保证个人抽屉顶部「失分题数」与分类标签
    「零分 + 部分得分 + 整组失分」严格 1:1 对齐。
    """
    if not counted_in_total:
        return "indeterminable", None, False
    if ev["status"] != CELL_VALID or ev["score"] is None:
        return "indeterminable", None, False
    if rate_status != RATE_STATUS_READY or max_points is None:
        return "indeterminable", None, False

    score = float(ev["score"])
    if _num_eq(score, max_points):
        return "full", 0.0, False
    loss = round(max_points - score, 4)
    if unit_kind == "group_whole":
        return "group_loss", loss, True
    if is_real_zero_score(score):
        return "zero", loss, True
    return "partial", loss, True


def _build_unit_stats(
    unit_meta: dict[str, Any],
    student_entries: Sequence[dict[str, Any]],
    cell_evals: dict[str, dict[str, Any]],
    *,
    raw_answers_for_dist: Sequence[tuple[str, str]],
) -> dict[str, Any]:
    """按给定的学生集合汇总单个计分单位的分子/分母/排除计数与作答分布。"""
    uid = unit_meta["unit_id"]
    max_pts: Optional[float] = unit_meta["max_points"]
    rate_status: str = unit_meta["rate_status"]
    can_calc_rate = rate_status == RATE_STATUS_READY and max_pts is not None

    valid_scores: list[float] = []
    zero_cnt = 0
    partial_cnt = 0
    full_cnt = 0
    absent_cnt = 0
    unrecorded_cnt = 0
    optional_unselected_cnt = 0
    pending_cnt = 0
    excluded_reasons: Counter[str] = Counter()

    for s in student_entries:
        ev = cell_evals.get(s["student_key"])
        if ev is None:
            unrecorded_cnt += 1
            continue
        st = ev["status"]
        if st == CELL_VALID and ev["score"] is not None:
            sc = float(ev["score"])
            valid_scores.append(sc)
            if is_real_zero_score(sc):
                zero_cnt += 1
            elif can_calc_rate and max_pts is not None:
                if _num_eq(sc, max_pts):
                    full_cnt += 1
                else:
                    partial_cnt += 1
        elif st == CELL_ABSENT:
            absent_cnt += 1
            excluded_reasons[ev.get("reason") or "缺考"] += 1
        elif st == CELL_UNRECORDED:
            unrecorded_cnt += 1
            excluded_reasons[ev.get("reason") or "未录"] += 1
        elif st == CELL_OPTIONAL_UNSELECTED:
            optional_unselected_cnt += 1
            excluded_reasons[ev.get("reason") or "不适用选做"] += 1
        elif st == CELL_PENDING_VERIFICATION:
            pending_cnt += 1
            excluded_reasons[ev.get("reason") or "待核分"] += 1

    valid_count = len(valid_scores)
    real_score_sum = round(sum(valid_scores), 4) if valid_scores else 0.0
    avg_score = round(real_score_sum / valid_count, 2) if valid_count > 0 else None
    max_observed = max(valid_scores) if valid_scores else None
    min_observed = min(valid_scores) if valid_scores else None

    if can_calc_rate and max_pts is not None:
        if valid_count > 0:
            max_denominator = round(max_pts * valid_count, 4)
            score_rate = _round4(real_score_sum / max_denominator)
            total_loss = round(max_denominator - real_score_sum, 4)
            lost_student_count = zero_cnt + partial_cnt
            eff_rate_status = RATE_STATUS_READY
            eff_rate_reason = None
        else:
            max_denominator = None
            score_rate = None
            total_loss = None
            lost_student_count = None
            eff_rate_status = RATE_STATUS_NO_VALID_DENOM
            eff_rate_reason = "无有效作答样本，得分率暂无"
    else:
        max_denominator = None
        score_rate = None
        total_loss = None
        lost_student_count = None
        eff_rate_status = rate_status
        eff_rate_reason = unit_meta.get("rate_reason")

    # 可用作答分布（仅非缺考且有原始作答字符串）
    ref_ans = (unit_meta.get("reference_answer") or "").strip()
    ans_counter: Counter[str] = Counter()
    for ans_txt, st in raw_answers_for_dist:
        if ans_txt and st != CELL_ABSENT:
            ans_counter[ans_txt] += 1
    ans_total = sum(ans_counter.values())
    answer_dist = [
        {
            "answer": ans,
            "count": cnt,
            "ratio": _round4(cnt / ans_total) if ans_total > 0 else 0.0,
            "is_reference": bool(ref_ans and ans == ref_ans),
        }
        for ans, cnt in sorted(ans_counter.items(), key=lambda kv: (-kv[1], kv[0]))
    ]

    expected_count = len(student_entries)
    coverage_ratio = _round4(valid_count / expected_count) if expected_count > 0 else None

    out = dict(unit_meta)
    out.update(
        {
            "rate_status": eff_rate_status,
            "rate_reason": eff_rate_reason,
            "expected_count": expected_count,
            "valid_count": valid_count,
            "coverage_ratio": coverage_ratio,
            "real_score_sum": real_score_sum if valid_count > 0 else None,
            "max_denominator": max_denominator,
            "score_rate": score_rate,
            "total_loss": total_loss,
            "avg_score": avg_score,
            "max_observed": max_observed,
            "min_observed": min_observed,
            "zero_count": zero_cnt,
            "partial_count": partial_cnt if (can_calc_rate and valid_count > 0) else (0 if can_calc_rate else None),
            "full_count": full_cnt if (can_calc_rate and valid_count > 0) else (0 if can_calc_rate else None),
            "lost_student_count": lost_student_count,
            "absent_count": absent_cnt,
            "unrecorded_count": unrecorded_cnt,
            "optional_unselected_count": optional_unselected_cnt,
            "pending_verification_count": pending_cnt,
            "excluded_reasons": [
                {"reason": r, "count": c}
                for r, c in excluded_reasons.most_common()
            ],
            "answer_distribution": answer_dist,
        }
    )
    return out


def _aggregate_summary(
    units: Sequence[dict[str, Any]],
    students: Sequence[dict[str, Any]],
    *,
    expected_status: str,
    bonus_units: Optional[Sequence[dict[str, Any]]] = None,
) -> dict[str, Any]:
    """统一加权汇总：严格按 counted_in_total 且 rate_status==ready 的 (student, unit) 聚合。"""
    counted_units = [
        u for u in units if u["counted_in_total"] and u["rate_status"] == RATE_STATUS_READY
    ]
    total_numerator = round(sum(float(u["real_score_sum"] or 0.0) for u in counted_units), 4)
    total_denominator = round(sum(float(u["max_denominator"] or 0.0) for u in counted_units), 4)
    weighted_rate = (
        _round4(total_numerator / total_denominator) if total_denominator > 0 else None
    )
    total_loss = (
        round(total_denominator - total_numerator, 4) if total_denominator > 0 else None
    )
    effective_paper_max = round(
        sum(float(u["max_points"]) for u in units if u["counted_in_total"] and u["max_points"] is not None),
        4,
    ) if any(u["counted_in_total"] and u["max_points"] is not None for u in units) else None

    if bonus_units is None:
        bonus_units = [u for u in units if u.get("scoring_mode") == "bonus"]
    bonus_ready = [u for u in bonus_units if u["rate_status"] == RATE_STATUS_READY]
    bonus_num = round(sum(float(u["real_score_sum"] or 0.0) for u in bonus_ready), 4)
    bonus_den = round(sum(float(u["max_denominator"] or 0.0) for u in bonus_ready), 4)

    return {
        "expected_status": expected_status,
        "student_count": len(students),
        "unit_count": len(units),
        "counted_unit_count": len(counted_units),
        "effective_paper_max": effective_paper_max,
        "total_numerator": total_numerator if total_denominator > 0 else None,
        "total_denominator": total_denominator if total_denominator > 0 else None,
        "weighted_score_rate": weighted_rate,
        "total_loss": total_loss,
        "valid_cell_count": sum(int(u["valid_count"]) for u in counted_units),
        "zero_cell_count": sum(int(u["zero_count"]) for u in counted_units),
        "absent_cell_count": sum(int(u["absent_count"]) for u in units),
        "unrecorded_cell_count": sum(int(u["unrecorded_count"]) for u in units),
        "optional_unselected_cell_count": sum(int(u["optional_unselected_count"]) for u in units),
        "pending_verification_cell_count": sum(int(u["pending_verification_count"]) for u in units),
        "unknown_max_unit_count": sum(
            1 for u in units if u["rate_status"] in (RATE_STATUS_UNKNOWN_MAX, RATE_STATUS_UNCONFIRMED)
        ),
        "group_whole_unit_count": sum(1 for u in units if u["unit_kind"] == "group_whole"),
        "bonus_summary": {
            "unit_count": len(bonus_units),
            "total_numerator": bonus_num if bonus_den > 0 else None,
            "total_denominator": bonus_den if bonus_den > 0 else None,
            "weighted_score_rate": _round4(bonus_num / bonus_den) if bonus_den > 0 else None,
        },
        "disclaimer": DISCLAIMER_OBJECTIVE_ONLY,
    }


def _recompute_student_rows(
    students: Sequence[dict[str, Any]],
    units: Sequence[dict[str, Any]],
    matrix_cells: dict[str, dict[str, dict[str, Any]]],
) -> list[dict[str, Any]]:
    """根据当前可见 units 与 matrix_cells 重算逐人汇总，保证与顶部/讲评表恒等。"""
    unit_by_id = {u["unit_id"]: u for u in units}
    out_rows: list[dict[str, Any]] = []
    for s in students:
        skey = s["student_key"]
        cells = matrix_cells.get(skey, {})
        valid_score_sum = 0.0
        effective_max_sum = 0.0
        loss_sum = 0.0
        valid_unit_count = 0
        lost_unit_count = 0
        zero_unit_count = 0
        absent_unit_count = 0
        unrecorded_unit_count = 0
        optional_unselected_count = 0
        pending_count = 0
        indeterminable_count = 0

        for uid, u in unit_by_id.items():
            c = cells.get(uid)
            if c is None:
                unrecorded_unit_count += 1
                continue
            st = c["status"]
            if st == CELL_ABSENT:
                absent_unit_count += 1
            elif st == CELL_UNRECORDED:
                unrecorded_unit_count += 1
            elif st == CELL_OPTIONAL_UNSELECTED:
                optional_unselected_count += 1
            elif st == CELL_PENDING_VERIFICATION:
                pending_count += 1

            if u["counted_in_total"] and u["rate_status"] == RATE_STATUS_READY and u["max_points"] is not None:
                if st == CELL_VALID and c["score"] is not None:
                    sc = float(c["score"])
                    mp = float(u["max_points"])
                    valid_score_sum += sc
                    effective_max_sum += mp
                    valid_unit_count += 1
                    if is_real_zero_score(sc):
                        zero_unit_count += 1
                    if sc < mp - _FLOAT_TOL:
                        lost_unit_count += 1
                        loss_sum += mp - sc
                else:
                    indeterminable_count += 1

        row = dict(s)
        row.update(
            {
                "valid_unit_count": valid_unit_count,
                "valid_score_sum": round(valid_score_sum, 4) if valid_unit_count > 0 else None,
                "effective_max_sum": round(effective_max_sum, 4) if effective_max_sum > 0 else None,
                "score_rate": _round4(valid_score_sum / effective_max_sum) if effective_max_sum > 0 else None,
                "loss_sum": round(loss_sum, 4) if effective_max_sum > 0 else None,
                "lost_unit_count": lost_unit_count,
                "zero_unit_count": zero_unit_count,
                "absent_unit_count": absent_unit_count,
                "unrecorded_unit_count": unrecorded_unit_count,
                "optional_unselected_count": optional_unselected_count,
                "pending_verification_count": pending_count,
                "indeterminable_count": indeterminable_count,
                "cells": {uid: cells[uid] for uid in unit_by_id if uid in cells},
            }
        )
        out_rows.append(row)
    return out_rows


def _build_class_comparison(
    class_entries: Sequence[dict[str, Any]],
    students: Sequence[dict[str, Any]],
    units: Sequence[dict[str, Any]],
    matrix_cells: dict[str, dict[str, dict[str, Any]]],
) -> list[dict[str, Any]]:
    """按同卷教学班生成对照行，分子/分母与讲评表、矩阵严格一致。"""
    counted_units = [
        u for u in units if u["counted_in_total"] and u["rate_status"] == RATE_STATUS_READY
    ]
    rows: list[dict[str, Any]] = []
    for ce in class_entries:
        cid = int(ce["teaching_class_id"])
        cls_students = [s for s in students if s["teaching_class_id"] == cid]
        unit_rates: dict[str, dict[str, Any]] = {}
        cls_num = 0.0
        cls_den = 0.0
        cls_valid_cells = 0
        cls_absent_cells = 0
        cls_unrecorded_cells = 0
        cls_pending_cells = 0
        cls_zero_cells = 0

        for u in units:
            uid = u["unit_id"]
            v_sum = 0.0
            v_cnt = 0
            for s in cls_students:
                c = matrix_cells.get(s["student_key"], {}).get(uid)
                if not c:
                    continue
                st = c["status"]
                if st == CELL_VALID and c["score"] is not None:
                    v_sum += float(c["score"])
                    v_cnt += 1
                    if is_real_zero_score(c["score"]):
                        cls_zero_cells += 1
                elif st == CELL_ABSENT:
                    cls_absent_cells += 1
                elif st == CELL_UNRECORDED:
                    cls_unrecorded_cells += 1
                elif st == CELL_PENDING_VERIFICATION:
                    cls_pending_cells += 1

            if u["rate_status"] == RATE_STATUS_READY and u["max_points"] is not None and v_cnt > 0:
                u_den = round(float(u["max_points"]) * v_cnt, 4)
                u_num = round(v_sum, 4)
                u_rate = _round4(u_num / u_den)
                if u["counted_in_total"]:
                    cls_num += u_num
                    cls_den += u_den
                    cls_valid_cells += v_cnt
            else:
                u_den = None
                u_num = round(v_sum, 4) if v_cnt > 0 else None
                u_rate = None
            unit_rates[uid] = {
                "valid_count": v_cnt,
                "numerator": u_num,
                "denominator": u_den,
                "score_rate": u_rate,
            }

        cls_student_valid = sum(1 for s in cls_students if (s.get("valid_unit_count") or 0) > 0)
        rows.append(
            {
                "teaching_class_id": cid,
                "class_label": ce["class_label"],
                "filename": ce.get("filename"),
                "imported_at": ce.get("imported_at"),
                "expected_count": len(cls_students),
                "active_student_count": cls_student_valid,
                "valid_cell_count": cls_valid_cells,
                "zero_cell_count": cls_zero_cells,
                "absent_cell_count": cls_absent_cells,
                "unrecorded_cell_count": cls_unrecorded_cells,
                "pending_verification_count": cls_pending_cells,
                "numerator": round(cls_num, 4) if cls_den > 0 else None,
                "denominator": round(cls_den, 4) if cls_den > 0 else None,
                "weighted_score_rate": _round4(cls_num / cls_den) if cls_den > 0 else None,
                "total_loss": round(cls_den - cls_num, 4) if cls_den > 0 else None,
                "unit_rates": unit_rates,
            }
        )
    return rows


def _compute_stats_payload(
    db: Session,
    ctx: Any,
    pv: WsPaperVersion,
    *,
    available_imports: Sequence[WsPaperClassImport],
    selected_class_ids: Sequence[int],
    unimported_requested_class_ids: Sequence[int],
) -> tuple[dict[str, Any], str]:
    """核心纯本地计算（返回 (payload, fingerprint)）。"""
    selected_set = {int(cid) for cid in selected_class_ids}
    active_imports = [ci for ci in available_imports if int(ci.teaching_class_id) in selected_set]
    active_class_ids = sorted({int(ci.teaching_class_id) for ci in active_imports})
    class_labels = {
        int(c.id): c.label
        for c in db.query(TeachingClass)
        .filter(TeachingClass.id.in_(sorted({int(ci.teaching_class_id) for ci in available_imports} | set(unimported_requested_class_ids))))
        .all()
    } if (available_imports or unimported_requested_class_ids) else {}

    items = (
        db.query(WsPaperScoringItem)
        .filter(WsPaperScoringItem.paper_version_id == pv.id)
        .order_by(WsPaperScoringItem.sort_order, WsPaperScoringItem.id)
        .all()
    )
    groups = (
        db.query(WsPaperItemGroup)
        .filter(WsPaperItemGroup.paper_version_id == pv.id)
        .order_by(WsPaperItemGroup.id)
        .all()
    )
    roster_by_class, expected_status = _roster_members_for_classes(
        db, active_class_ids, pv.exam_date
    )

    all_roster_ids = sorted({pid for ids in roster_by_class.values() for pid in ids})
    absent_fact_ids = _score_fact_absent_ids(db, pv, active_class_ids, all_roster_ids)
    fingerprint = _compute_data_fingerprint(
        db, pv, active_imports, items, groups, roster_by_class, absent_fact_ids
    )

    # 加载本卷已确认导入的所有响应与小题分
    import_ids = [ci.id for ci in active_imports]
    responses: list[WsPaperStudentResponse] = (
        db.query(WsPaperStudentResponse)
        .filter(
            WsPaperStudentResponse.paper_version_id == pv.id,
            WsPaperStudentResponse.class_import_id.in_(import_ids),
        )
        .order_by(WsPaperStudentResponse.teaching_class_id, WsPaperStudentResponse.row_index, WsPaperStudentResponse.id)
        .all()
        if import_ids
        else []
    )
    resp_ids = [r.id for r in responses]
    item_scores: list[WsPaperItemScore] = (
        db.query(WsPaperItemScore)
        .filter(
            WsPaperItemScore.paper_version_id == pv.id,
            WsPaperItemScore.response_id.in_(resp_ids),
        )
        .all()
        if resp_ids
        else []
    )
    scores_by_resp_item: dict[tuple[int, int], WsPaperItemScore] = {
        (sc.response_id, sc.scoring_item_id): sc for sc in item_scores
    }

    # 身份显示名
    all_identity_ids = sorted(
        set(all_roster_ids) | {int(r.identity_id) for r in responses if r.identity_id is not None}
    )
    identity_names: dict[int, str] = {}
    if all_identity_ids:
        for ident in (
            db.query(WsStudentIdentity)
            .filter(
                WsStudentIdentity.id.in_(all_identity_ids),
                WsStudentIdentity.data_domain == "teaching",
            )
            .all()
        ):
            identity_names[int(ident.id)] = (ident.display_name or "").strip()

    # 构建学生行（名册内未导入 + 导入内已匹配/缺考 + 导入内暂缓无身份行）
    resp_by_cls_identity: dict[tuple[int, int], WsPaperStudentResponse] = {}
    held_unmatched_resps: list[WsPaperStudentResponse] = []
    for r in responses:
        if r.identity_id is not None:
            resp_by_cls_identity[(int(r.teaching_class_id), int(r.identity_id))] = r
        else:
            held_unmatched_resps.append(r)

    student_entries: list[dict[str, Any]] = []
    resp_by_student_key: dict[str, Optional[WsPaperStudentResponse]] = {}
    for cid in active_class_ids:
        c_label = class_labels.get(cid, str(cid))
        seen_ids: set[int] = set()
        for pid in roster_by_class.get(cid, []):
            seen_ids.add(pid)
            r = resp_by_cls_identity.get((cid, pid))
            skey = f"c{cid}:p{pid}"
            resp_by_student_key[skey] = r
            student_entries.append(
                {
                    "student_key": skey,
                    "identity_id": pid,
                    "teaching_class_id": cid,
                    "class_label": c_label,
                    "student_name": (r.student_name if r and r.student_name else None)
                    or identity_names.get(pid)
                    or f"学生#{pid}",
                    "student_id_text": r.student_id_text if r else None,
                    "match_status": r.match_status if r else ("absent" if pid in absent_fact_ids else "unrecorded"),
                    "row_status": r.row_status if r else "unrecorded",
                    "in_roster": True,
                    "is_held": bool(r and r.row_status == "held"),
                    "check_notes": (r.check_notes if r and isinstance(r.check_notes, list) else []),
                    "reported_total": r.reported_total if r else None,
                }
            )
        # 响应中带有 identity_id 但不在考试时点名册（例如转出或暂缓行）
        for (rcid, pid), r in sorted(resp_by_cls_identity.items()):
            if rcid != cid or pid in seen_ids:
                continue
            skey = f"c{cid}:p{pid}"
            resp_by_student_key[skey] = r
            student_entries.append(
                {
                    "student_key": skey,
                    "identity_id": pid,
                    "teaching_class_id": cid,
                    "class_label": c_label,
                    "student_name": r.student_name or identity_names.get(pid) or f"学生#{pid}",
                    "student_id_text": r.student_id_text,
                    "match_status": r.match_status,
                    "row_status": r.row_status,
                    "in_roster": False,
                    "is_held": r.row_status == "held",
                    "check_notes": r.check_notes if isinstance(r.check_notes, list) else [],
                    "reported_total": r.reported_total,
                }
            )
        # 无 identity_id 的暂缓行（如未匹配/重名冲突）
        for r in held_unmatched_resps:
            if int(r.teaching_class_id) != cid:
                continue
            skey = f"c{cid}:r{r.id}"
            resp_by_student_key[skey] = r
            student_entries.append(
                {
                    "student_key": skey,
                    "identity_id": None,
                    "teaching_class_id": cid,
                    "class_label": c_label,
                    "student_name": r.student_name or f"未匹配行#{r.row_index}",
                    "student_id_text": r.student_id_text,
                    "match_status": r.match_status,
                    "row_status": r.row_status,
                    "in_roster": False,
                    "is_held": True,
                    "check_notes": r.check_notes if isinstance(r.check_notes, list) else [],
                    "reported_total": r.reported_total,
                }
            )

    # ── 先评估所有原始计分项的逐人状态（后续整组直接复用，绝不重计）──
    items_by_item_id: dict[str, WsPaperScoringItem] = {it.item_id: it for it in items}
    item_confirmed_max: dict[str, Optional[float]] = {
        it.item_id: (float(it.max_points) if _is_item_max_confirmed(it) else None)
        for it in items
    }
    raw_evals_by_item_id: dict[str, dict[str, dict[str, Any]]] = {}
    for it in items:
        cmax = item_confirmed_max[it.item_id]
        ev_map: dict[str, dict[str, Any]] = {}
        for s in student_entries:
            skey = s["student_key"]
            r = resp_by_student_key[skey]
            sc = scores_by_resp_item.get((r.id, it.id)) if r is not None else None
            pid = s["identity_id"]
            ev_map[skey] = _evaluate_raw_item_cell(
                it,
                cmax,
                r,
                sc,
                is_fact_absent=(pid is not None and pid in absent_fact_ids and r is None),
            )
        raw_evals_by_item_id[it.item_id] = ev_map

    # ── 题组防重计分类（Case A / B / C）──
    covered_item_ids: set[str] = set()
    group_whole_units_by_anchor: dict[str, list[dict[str, Any]]] = {}
    items_suppressed_by_group: dict[str, tuple[str, str]] = {}  # item_id -> (group_key, group_label)
    group_summaries: list[dict[str, Any]] = []

    for g in groups:
        member_ids = [mid for mid in (g.member_item_ids or []) if mid in items_by_item_id]
        member_items = [items_by_item_id[mid] for mid in member_ids]
        g_confirmed = _is_group_max_confirmed(g)
        all_children_confirmed = bool(member_ids) and all(
            item_confirmed_max[mid] is not None for mid in member_ids
        )
        some_children_confirmed = any(item_confirmed_max[mid] is not None for mid in member_ids)

        g_counted = False
        if g_confirmed and all_children_confirmed:
            # Case A: 整题与全部子项满分均已确认 → 仅计子项，整组只做参考（绝不把 8 和 3+5 算成 16）
            agg_mode = "children_confirmed"
            agg_note = "所有子项满分均已确认，统计仅计各子项，整组不重复计入有效总满分。"
        elif g_confirmed and member_ids and not all_children_confirmed:
            # Case B: 只知整组满分（或子项部分未知）→ 仅当成员计分模式单一时按整组计入，
            # 混合计分模式（如 bonus+excluded 或 regular+bonus）无法确定常规有效分母，留空不计入
            agg_mode = "group_whole"
            first_it = member_items[0]
            g_max = float(g.max_points)
            group_unit_id = f"group:{g.group_key}"
            member_modes = {_effective_scoring_mode(mi) for mi in member_items}
            if member_modes == {"excluded"}:
                g_mode = "excluded"
                g_rate_status = RATE_STATUS_EXCLUDED_MODE
                g_rate_reason = "该题组全部子项均设为不计分"
                g_counted = False
                agg_note = "题组全部子项均设为不计分，不计入得分率与失分。"
            elif member_modes == {"bonus"}:
                g_mode = "bonus"
                g_rate_status = RATE_STATUS_READY
                g_rate_reason = None
                g_counted = False
                agg_note = "整组为加分题，单独展示，不计入常规有效总满分统计。"
            elif member_modes == {"optional"}:
                g_mode = "optional"
                g_rate_status = RATE_STATUS_READY
                g_rate_reason = None
                g_counted = True
                agg_note = "仅整组满分已确认（选做题组），按实际选作且子项齐全者计入，未知子项留空。"
            elif member_modes == {"regular"}:
                g_mode = "regular"
                g_rate_status = RATE_STATUS_READY
                g_rate_reason = None
                g_counted = True
                agg_note = "仅整组满分已确认（子项满分未齐全），合计按整组计入；未知子项留空且缺任一子项实得分时整组排除。"
            else:
                mode_labels_txt = "/".join(
                    SCORING_MODE_LABELS.get(m, m) for m in sorted(member_modes)
                )
                g_mode = "excluded" if member_modes <= {"bonus", "excluded"} else "regular"
                g_rate_status = (
                    RATE_STATUS_EXCLUDED_MODE
                    if member_modes <= {"bonus", "excluded"}
                    else RATE_STATUS_UNKNOWN_MAX
                )
                g_rate_reason = (
                    f"题组包含混合计分方式（{mode_labels_txt}）且子项满分未齐全，"
                    "无法确定常规有效总满分，不计入常规得分率与失分"
                )
                g_counted = False
                agg_note = g_rate_reason

            g_evals: dict[str, dict[str, Any]] = {}
            for s in student_entries:
                skey = s["student_key"]
                m_evals = [raw_evals_by_item_id[mid][skey] for mid in member_ids]
                g_evals[skey] = _evaluate_group_whole_cell(g, g_max, member_items, m_evals)

            # 组内所有成员标记已覆盖防重计
            for mid in member_ids:
                covered_item_ids.add(mid)
                items_suppressed_by_group[mid] = (g.group_key, g.group_label)

            p_paths = [mi.paper_path for mi in member_items if mi.paper_path]
            p_path = p_paths[0] if p_paths else None
            g_meta = {
                "unit_id": group_unit_id,
                "unit_kind": "group_whole",
                "scoring_item_id": None,
                "item_id": None,
                "group_key": g.group_key,
                "group_label": g.group_label,
                "member_item_ids": member_ids,
                "member_labels": [mi.source_label for mi in member_items],
                "label": g.group_label,
                "question_no": first_it.question_no,
                "sub_no": None,
                "paper_path": p_path,
                "page_label": _extract_page_label(p_path),
                "question_type": first_it.question_type,
                "scoring_mode": g_mode,
                "scoring_mode_label": SCORING_MODE_LABELS.get(g_mode, g_mode),
                "review_status": "confirmed",
                "max_points": g_max,
                "max_points_source": g.max_points_source,
                "max_points_source_label": POINTS_SOURCE_LABELS.get(g.max_points_source or "unknown", "未知"),
                "max_points_evidence": g.max_points_evidence,
                "reference_answer": None,
                "primary_kp": first_it.primary_kp,
                "secondary_kps": list(first_it.secondary_kps or []),
                "counted_in_total": g_counted,
                "rate_status": g_rate_status,
                "rate_reason": g_rate_reason,
                "confirm_seq": int(g.confirm_seq or 0),
                "has_answer_col": False,
            }
            group_whole_units_by_anchor.setdefault(member_ids[0], []).append(
                {"meta": g_meta, "evals": g_evals}
            )
        else:
            agg_mode = "children_partial" if some_children_confirmed else "unconfirmed"
            agg_note = (
                "组满分未确认，仅已确认满分的子项各自计入。"
                if some_children_confirmed
                else "组满分与子项满分均未确认，暂不计入得分率与失分。"
            )

        group_summaries.append(
            {
                "group_key": g.group_key,
                "group_label": g.group_label,
                "max_points": float(g.max_points) if g_confirmed else None,
                "max_points_source": g.max_points_source,
                "max_points_evidence": g.max_points_evidence,
                "member_item_ids": member_ids,
                "member_labels": [mi.source_label for mi in member_items],
                "member_confirmed_max_sum": round(
                    sum(item_confirmed_max[mid] for mid in member_ids if item_confirmed_max[mid] is not None), 4
                )
                if some_children_confirmed
                else None,
                "is_mixed": bool(g.is_mixed),
                "aggregation_mode": agg_mode,
                "aggregation_note": agg_note,
                "counted_in_total": g_counted,
            }
        )

    # ── 按卷序组装所有讲评与矩阵单元（group_whole 放在首子项前，子项紧随其后留空）──
    unit_stats_list: list[dict[str, Any]] = []
    matrix_cells: dict[str, dict[str, dict[str, Any]]] = {
        s["student_key"]: {} for s in student_entries
    }

    for it in items:
        # 若该子项是某整组单位的锚点，先输出整组单位
        for g_entry in group_whole_units_by_anchor.get(it.item_id, []):
            g_meta = g_entry["meta"]
            g_evals = g_entry["evals"]
            g_stat = _build_unit_stats(
                g_meta, student_entries, g_evals, raw_answers_for_dist=()
            )
            unit_stats_list.append(g_stat)
            for s in student_entries:
                skey = s["student_key"]
                ev = g_evals[skey]
                cat, loss, is_lost = _classify_cell(
                    ev,
                    g_meta["max_points"],
                    "group_whole",
                    g_stat["rate_status"],
                    counted_in_total=g_meta["counted_in_total"],
                )
                matrix_cells[skey][g_meta["unit_id"]] = {
                    "status": ev["status"],
                    "status_label": CELL_STATUS_LABELS.get(ev["status"], ev["status"]),
                    "score": ev["score"],
                    "raw_answer": None,
                    "category": cat,
                    "loss": loss,
                    "is_lost": is_lost,
                    "reason": ev["reason"],
                }

        mode = _effective_scoring_mode(it)
        cmax = item_confirmed_max[it.item_id]
        suppressed_info = items_suppressed_by_group.get(it.item_id)

        if suppressed_info is not None:
            # 属于整组计分单位：绝不重复计入满分分母；未知满分留空
            counted = False
            if mode == "excluded":
                rate_status = RATE_STATUS_EXCLUDED_MODE
                rate_reason = "设为不计分"
            elif cmax is not None:
                # 部分子项已确认满分：允许单看子项得分率，但 counted_in_total=False 防重计
                rate_status = RATE_STATUS_READY
                rate_reason = None
            else:
                rate_status = RATE_STATUS_GROUP_ONLY
                rate_reason = f"仅知整题「{suppressed_info[1]}」满分，子项满分未确认，得分率留空（已按整组计入）"
        elif mode == "excluded":
            counted = False
            rate_status = RATE_STATUS_EXCLUDED_MODE
            rate_reason = "该题设为不计分，不计入得分率与失分"
        elif it.review_status != "confirmed":
            counted = False
            rate_status = RATE_STATUS_UNCONFIRMED
            rate_reason = "尚未确认分值出处，未确认项不进入正式得分率与失分"
        elif cmax is None:
            counted = False
            rate_status = RATE_STATUS_UNKNOWN_MAX
            rate_reason = "满分未知或缺少来源依据，可查实得分与作答分布，不算得分率与失分"
        elif mode == "bonus":
            counted = False
            rate_status = RATE_STATUS_READY
            rate_reason = None
        else:
            counted = True
            rate_status = RATE_STATUS_READY
            rate_reason = None

        ev_map = raw_evals_by_item_id[it.item_id]
        raw_ans_pairs = [
            (ev_map[s["student_key"]]["raw_answer"], ev_map[s["student_key"]]["status"])
            for s in student_entries
            if ev_map[s["student_key"]]["raw_answer"]
        ]
        meta = {
            "unit_id": it.item_id,
            "unit_kind": "item",
            "scoring_item_id": it.id,
            "item_id": it.item_id,
            "group_key": it.group_key,
            "group_label": it.group_label,
            "member_item_ids": [],
            "member_labels": [],
            "label": it.source_label,
            "question_no": it.question_no,
            "sub_no": it.sub_no,
            "paper_path": it.paper_path,
            "page_label": _extract_page_label(it.paper_path),
            "question_type": it.question_type,
            "scoring_mode": mode,
            "scoring_mode_label": SCORING_MODE_LABELS.get(mode, mode),
            "review_status": it.review_status,
            "max_points": cmax,
            "max_points_source": it.max_points_source if cmax is not None else "unknown",
            "max_points_source_label": POINTS_SOURCE_LABELS.get(
                it.max_points_source if cmax is not None else "unknown", "未知"
            ),
            "max_points_evidence": it.max_points_evidence if cmax is not None else None,
            "reference_answer": it.reference_answer,
            "primary_kp": it.primary_kp,
            "secondary_kps": list(it.secondary_kps or []),
            "counted_in_total": counted,
            "rate_status": rate_status,
            "rate_reason": rate_reason,
            "confirm_seq": int(it.confirm_seq or 0),
            "has_answer_col": bool(it.has_answer_col),
        }
        u_stat = _build_unit_stats(
            meta, student_entries, ev_map, raw_answers_for_dist=raw_ans_pairs
        )
        unit_stats_list.append(u_stat)
        for s in student_entries:
            skey = s["student_key"]
            ev = ev_map[skey]
            cat, loss, is_lost = _classify_cell(
                ev,
                cmax,
                "item",
                u_stat["rate_status"],
                counted_in_total=counted,
            )
            matrix_cells[skey][meta["unit_id"]] = {
                "status": ev["status"],
                "status_label": CELL_STATUS_LABELS.get(ev["status"], ev["status"]),
                "score": ev["score"],
                "raw_answer": ev["raw_answer"],
                "category": cat,
                "loss": loss,
                "is_lost": is_lost,
                "reason": ev["reason"],
            }

    matrix_rows = _recompute_student_rows(student_entries, unit_stats_list, matrix_cells)
    available_class_entries = [
        {
            "teaching_class_id": int(ci.teaching_class_id),
            "class_label": class_labels.get(int(ci.teaching_class_id), str(ci.teaching_class_id)),
            "class_import_id": ci.id,
            "filename": ci.filename,
            "imported_at": ci.created_at.isoformat() if ci.created_at else None,
        }
        for ci in available_imports
    ]
    selected_class_entries = [
        ce for ce in available_class_entries if ce["teaching_class_id"] in selected_set
    ]
    class_comparison = _build_class_comparison(
        selected_class_entries, matrix_rows, unit_stats_list, matrix_cells
    )
    summary = _aggregate_summary(
        unit_stats_list, matrix_rows, expected_status=expected_status
    )

    # 筛选枚举项
    primary_kps = sorted({u["primary_kp"] for u in unit_stats_list if u.get("primary_kp")})
    question_types = sorted({u["question_type"] for u in unit_stats_list if u.get("question_type")})

    payload = {
        "paper_version": {
            "id": pv.id,
            "exam_event_id": pv.exam_event_id,
            "exam_name": pv.exam_name,
            "exam_date": pv.exam_date.isoformat() if pv.exam_date else None,
            "subject": pv.subject,
            "paper_variant": pv.paper_variant,
            "version_no": pv.version_no,
            "status": pv.status,
            "paper_max": pv.paper_max,
            "paper_max_source": pv.paper_max_source,
            "revision_counter": int(pv.revision_counter or 1),
            "stats_stale": False,
        },
        "available_classes": available_class_entries,
        "selected_class_ids": active_class_ids,
        "unimported_requested_class_ids": sorted(int(cid) for cid in unimported_requested_class_ids),
        "unimported_requested_class_labels": [
            class_labels.get(int(cid), str(cid))
            for cid in sorted(int(cid) for cid in unimported_requested_class_ids)
        ],
        "filter_options": {
            "primary_kps": primary_kps,
            "question_types": question_types,
            "scoring_modes": ["regular", "optional", "bonus", "excluded"],
        },
        "summary": summary,
        "units": unit_stats_list,
        "groups": group_summaries,
        "class_comparison": class_comparison,
        "matrix": {
            "unit_ids": [u["unit_id"] for u in unit_stats_list],
            "students": matrix_rows,
        },
        "disclaimer": DISCLAIMER_OBJECTIVE_ONLY,
    }
    return payload, fingerprint


def compute_paper_item_stats(
    db: Session,
    ctx: Any,
    paper_version_id: int,
    *,
    teaching_class_ids: Optional[Sequence[int]] = None,
    only_confirmed: bool = False,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """读取或本地重算单卷小题得分率统计（带版本+内容指纹持久化缓存）。"""
    pv = _load_paper_in_scope(db, ctx, paper_version_id)

    # 校验传入班级权限（越权一律 404，绝不静默跳过）
    requested_ids: Optional[list[int]] = None
    if teaching_class_ids is not None:
        requested_ids = sorted({int(cid) for cid in teaching_class_ids})
        for cid in requested_ids:
            if cid not in ctx.class_ids:
                raise ResourceOutOfScope(f"无权访问教学班 #{cid} 的小题统计")

    # 仅取当前权限内、当前 paper_version_id 的已确认导入（禁止跨卷）
    available_imports = (
        db.query(WsPaperClassImport)
        .filter(
            WsPaperClassImport.paper_version_id == pv.id,
            WsPaperClassImport.status == "confirmed",
            WsPaperClassImport.teaching_class_id.in_(list(ctx.class_ids)) if ctx.class_ids else False,
        )
        .order_by(WsPaperClassImport.teaching_class_id, WsPaperClassImport.id.desc())
        .all()
    )
    # 按班去重保留最新 confirmed 导入
    dedup_imports: list[WsPaperClassImport] = []
    seen_cls: set[int] = set()
    for ci in available_imports:
        cid = int(ci.teaching_class_id)
        if cid not in seen_cls:
            seen_cls.add(cid)
            dedup_imports.append(ci)
    dedup_imports.sort(key=lambda c: int(c.teaching_class_id))

    imported_class_set = {int(ci.teaching_class_id) for ci in dedup_imports}
    if requested_ids is not None:
        selected_class_ids = [cid for cid in requested_ids if cid in imported_class_set]
        unimported_requested = [cid for cid in requested_ids if cid not in imported_class_set]
    else:
        selected_class_ids = sorted(imported_class_set)
        unimported_requested = []

    scope_key = _normalize_scope_key(selected_class_ids)
    # 先计算当前指纹（轻量级），保证任何底层得分/名册/分值变更都能立即命中失效
    active_imports = [ci for ci in dedup_imports if int(ci.teaching_class_id) in set(selected_class_ids)]
    items = (
        db.query(WsPaperScoringItem)
        .filter(WsPaperScoringItem.paper_version_id == pv.id)
        .order_by(WsPaperScoringItem.sort_order, WsPaperScoringItem.id)
        .all()
    )
    groups = (
        db.query(WsPaperItemGroup)
        .filter(WsPaperItemGroup.paper_version_id == pv.id)
        .order_by(WsPaperItemGroup.id)
        .all()
    )
    roster_by_class, _ = _roster_members_for_classes(db, selected_class_ids, pv.exam_date)
    all_roster_ids = sorted({pid for ids in roster_by_class.values() for pid in ids})
    absent_fact_ids = _score_fact_absent_ids(db, pv, selected_class_ids, all_roster_ids)
    current_fp = _compute_data_fingerprint(
        db, pv, active_imports, items, groups, roster_by_class, absent_fact_ids
    )

    cache_row = (
        db.query(WsPaperStatsCache)
        .filter(
            WsPaperStatsCache.paper_version_id == pv.id,
            WsPaperStatsCache.scope_key == scope_key,
        )
        .first()
    )
    was_stale = bool(pv.stats_stale)
    cache_hit = (
        not force_refresh
        and not was_stale
        and cache_row is not None
        and int(cache_row.revision_counter) == int(pv.revision_counter or 1)
        and cache_row.data_fingerprint == current_fp
    )

    if cache_hit and cache_row is not None and isinstance(cache_row.payload_json, dict):
        result = json.loads(json.dumps(cache_row.payload_json))
        # 根据当前请求参数同步重建未导入班级 ID 与标签，绝不复用上次请求残留
        sorted_unimported = sorted(int(cid) for cid in unimported_requested)
        if sorted_unimported:
            unimp_label_map = {
                int(c.id): c.label
                for c in db.query(TeachingClass)
                .filter(TeachingClass.id.in_(sorted_unimported))
                .all()
            }
        else:
            unimp_label_map = {}
        result["unimported_requested_class_ids"] = sorted_unimported
        result["unimported_requested_class_labels"] = [
            unimp_label_map.get(cid, str(cid)) for cid in sorted_unimported
        ]
        result["cache"] = {
            "hit": True,
            "scope_key": scope_key,
            "revision_counter": int(cache_row.revision_counter),
            "data_fingerprint": cache_row.data_fingerprint,
            "computed_at": cache_row.computed_at.isoformat() if cache_row.computed_at else None,
            "stats_stale_cleared": False,
        }
    else:
        payload, fp = _compute_stats_payload(
            db,
            ctx,
            pv,
            available_imports=dedup_imports,
            selected_class_ids=selected_class_ids,
            unimported_requested_class_ids=unimported_requested,
        )
        now = datetime.utcnow()
        cleared_stale = False
        if was_stale or force_refresh:
            # 清除该卷下其他 scope_key 的旧缓存，防止任何作用域读到过期数据
            db.query(WsPaperStatsCache).filter(
                WsPaperStatsCache.paper_version_id == pv.id,
                WsPaperStatsCache.scope_key != scope_key,
            ).delete(synchronize_session=False)
            if was_stale:
                pv.stats_stale = 0
                cleared_stale = True

        if cache_row is None:
            cache_row = WsPaperStatsCache(
                paper_version_id=pv.id,
                scope_key=scope_key,
                revision_counter=int(pv.revision_counter or 1),
                data_fingerprint=fp,
                payload_json=payload,
                computed_at=now,
            )
            db.add(cache_row)
        else:
            cache_row.revision_counter = int(pv.revision_counter or 1)
            cache_row.data_fingerprint = fp
            cache_row.payload_json = payload
            cache_row.computed_at = now
        db.commit()
        result = json.loads(json.dumps(payload))
        result["cache"] = {
            "hit": False,
            "scope_key": scope_key,
            "revision_counter": int(pv.revision_counter or 1),
            "data_fingerprint": fp,
            "computed_at": now.isoformat(),
            "stats_stale_cleared": cleared_stale,
        }

    if only_confirmed:
        result = filter_paper_stats(result, only_confirmed=True)
    return result


def filter_paper_stats(
    stats: dict[str, Any],
    *,
    unit_ids: Optional[Sequence[str]] = None,
    rate_band: Optional[str] = None,
    primary_kp: Optional[str] = None,
    question_type: Optional[str] = None,
    scoring_mode: Optional[str] = None,
    only_confirmed: bool = False,
    student_query: Optional[str] = None,
    student_filter: Optional[str] = None,
) -> dict[str, Any]:
    """联动筛选并基于 (filtered_students × filtered_units) 严格重算分子/分母/汇总。"""
    all_units: list[dict[str, Any]] = list(stats.get("units") or [])
    all_students: list[dict[str, Any]] = list((stats.get("matrix") or {}).get("students") or [])

    unit_id_set = {u.strip() for u in unit_ids if u and u.strip()} if unit_ids else None
    kp_clean = (primary_kp or "").strip() or None
    qtype_clean = (question_type or "").strip() or None
    mode_clean = (scoring_mode or "").strip() or None
    band_clean = (rate_band or "").strip() or None
    query_clean = (student_query or "").strip().lower() or None
    sfilter_clean = (student_filter or "").strip() or None

    # 1. 先按题级属性筛选单位
    kept_units: list[dict[str, Any]] = []
    for u in all_units:
        if unit_id_set is not None and u["unit_id"] not in unit_id_set:
            continue
        if only_confirmed and u.get("review_status") != "confirmed":
            continue
        if kp_clean and (u.get("primary_kp") or "") != kp_clean:
            continue
        if qtype_clean and (u.get("question_type") or "") != qtype_clean:
            continue
        if mode_clean and (u.get("scoring_mode") or "") != mode_clean:
            continue
        if band_clean:
            r = u.get("score_rate")
            if band_clean == "unknown":
                if r is not None:
                    continue
            elif band_clean == "low":
                if r is None or r >= 0.6:
                    continue
            elif band_clean == "medium":
                if r is None or r < 0.6 or r >= 0.8:
                    continue
            elif band_clean == "high":
                if r is None or r < 0.8:
                    continue
        kept_units.append(u)

    # 2. 提取 cell map 并按学生筛选（基于当前 kept_units）
    matrix_cells: dict[str, dict[str, dict[str, Any]]] = {
        s["student_key"]: dict(s.get("cells") or {}) for s in all_students
    }
    base_students = _recompute_student_rows(all_students, kept_units, matrix_cells)

    kept_students: list[dict[str, Any]] = []
    for s in base_students:
        if query_clean:
            hay = f"{s.get('student_name') or ''} {s.get('student_id_text') or ''} {s.get('class_label') or ''}".lower()
            if query_clean not in hay:
                continue
        if sfilter_clean == "has_loss":
            if (s.get("lost_unit_count") or 0) <= 0:
                continue
        elif sfilter_clean == "has_zero":
            if (s.get("zero_unit_count") or 0) <= 0:
                continue
        elif sfilter_clean == "has_excluded":
            excl_sum = (
                (s.get("absent_unit_count") or 0)
                + (s.get("unrecorded_unit_count") or 0)
                + (s.get("optional_unselected_count") or 0)
                + (s.get("pending_verification_count") or 0)
            )
            if excl_sum <= 0:
                continue
        elif sfilter_clean == "full_only":
            if (s.get("valid_unit_count") or 0) <= 0 or (s.get("lost_unit_count") or 0) > 0:
                continue
        kept_students.append(s)

    # 3. 基于 kept_students × kept_units 重算每题、班级对照与顶部 summary
    recomputed_units: list[dict[str, Any]] = []
    for u in kept_units:
        uid = u["unit_id"]
        ev_map: dict[str, dict[str, Any]] = {}
        raw_ans_pairs: list[tuple[str, str]] = []
        for s in kept_students:
            skey = s["student_key"]
            c = matrix_cells.get(skey, {}).get(uid)
            if c is None:
                continue
            ev_map[skey] = {
                "status": c["status"],
                "score": c["score"],
                "raw_answer": c.get("raw_answer"),
                "reason": c.get("reason"),
            }
            if c.get("raw_answer"):
                raw_ans_pairs.append((c["raw_answer"], c["status"]))
        recomputed_units.append(
            _build_unit_stats(u, kept_students, ev_map, raw_answers_for_dist=raw_ans_pairs)
        )

    recomputed_students = _recompute_student_rows(kept_students, recomputed_units, matrix_cells)
    selected_cls_ids = set(stats.get("selected_class_ids") or [])
    class_entries = [
        ce for ce in (stats.get("available_classes") or [])
        if int(ce["teaching_class_id"]) in selected_cls_ids
    ]
    class_comparison = _build_class_comparison(
        class_entries, recomputed_students, recomputed_units, matrix_cells
    )
    summary = _aggregate_summary(
        recomputed_units,
        recomputed_students,
        expected_status=(stats.get("summary") or {}).get("expected_status", "confirmed"),
    )

    out = dict(stats)
    out["summary"] = summary
    out["units"] = recomputed_units
    out["class_comparison"] = class_comparison
    out["matrix"] = {
        "unit_ids": [u["unit_id"] for u in recomputed_units],
        "students": recomputed_students,
    }
    return out


def get_student_paper_detail(
    db: Session,
    ctx: Any,
    paper_version_id: int,
    identity_id: int,
    *,
    teaching_class_id: Optional[int] = None,
) -> dict[str, Any]:
    """个人逐题明细查询接口（交接给 E1 / #24 与 D6 侧栏插槽）。

    与班级矩阵和讲评表共享同一套 ``compute_paper_item_stats`` 核算结果及
    ``revision_counter``，确保口径完全一致；严禁越权查询其他班/跨学年学生，
    严禁从失分推断学生错因。
    """
    class_ids = [teaching_class_id] if teaching_class_id is not None else None
    stats = compute_paper_item_stats(
        db, ctx, paper_version_id, teaching_class_ids=class_ids
    )
    students = (stats.get("matrix") or {}).get("students") or []
    target = next(
        (s for s in students if s.get("identity_id") is not None and int(s["identity_id"]) == int(identity_id)),
        None,
    )
    if target is None:
        raise ResourceOutOfScope("未在当前试卷版本与权限范围内找到该学生记录")

    # 省略 teaching_class_id 且同卷导入了多班时，按学生所在教学班重取单班统计，
    # 确保 class_score_rate / class_avg_score 严格对齐 student.class_label（与显式传参完全一致）
    target_class_id = int(target["teaching_class_id"])
    if teaching_class_id is None and stats.get("selected_class_ids") != [target_class_id]:
        stats = compute_paper_item_stats(
            db, ctx, paper_version_id, teaching_class_ids=[target_class_id]
        )
        students = (stats.get("matrix") or {}).get("students") or []
        target = next(
            (
                s
                for s in students
                if s.get("identity_id") is not None
                and int(s["identity_id"]) == int(identity_id)
            ),
            None,
        )
        if target is None:
            raise ResourceOutOfScope("未在当前试卷版本与权限范围内找到该学生记录")

    cells = target.get("cells") or {}

    items_out: list[dict[str, Any]] = []
    for u in stats.get("units") or []:
        uid = u["unit_id"]
        c = cells.get(uid) or {}
        cat = c.get("category", "indeterminable")
        status_reason = c.get("reason")
        if u.get("scoring_mode") == "bonus" and not u.get("counted_in_total"):
            bonus_note = "加分题（不计入常规有效总满分与失分汇总）"
            status_reason = f"{status_reason}；{bonus_note}" if status_reason else bonus_note
        items_out.append(
            {
                "unit_id": uid,
                "unit_kind": u["unit_kind"],
                "item_id": u.get("item_id"),
                "group_key": u.get("group_key"),
                "member_labels": list(u.get("member_labels") or []),
                "label": u["label"],
                "question_no": u.get("question_no"),
                "sub_no": u.get("sub_no"),
                "paper_path": u.get("paper_path"),
                "page_label": u.get("page_label"),
                "question_type": u.get("question_type"),
                "review_status": u.get("review_status"),
                "scoring_mode": u.get("scoring_mode"),
                "scoring_mode_label": u.get("scoring_mode_label"),
                "counted_in_total": bool(u.get("counted_in_total")),
                "rate_status": u.get("rate_status"),
                "rate_reason": u.get("rate_reason"),
                "status": c.get("status", CELL_UNRECORDED),
                "status_label": c.get("status_label", "未录"),
                "status_reason": status_reason,
                "category": cat,
                "score": c.get("score"),
                "max_points": u.get("max_points"),
                "loss": c.get("loss"),
                "is_lost": bool(c.get("is_lost")),
                "raw_answer": c.get("raw_answer"),
                "reference_answer": u.get("reference_answer"),
                "primary_kp": u.get("primary_kp"),
                "secondary_kps": u.get("secondary_kps") or [],
                "max_points_source": u.get("max_points_source"),
                "max_points_source_label": u.get("max_points_source_label"),
                "max_points_evidence": u.get("max_points_evidence"),
                "class_score_rate": u.get("score_rate"),
                "class_avg_score": u.get("avg_score"),
            }
        )

    counted_items = [x for x in items_out if x["counted_in_total"] and x["rate_status"] == RATE_STATUS_READY]
    loss_items = [x for x in items_out if x["is_lost"]]
    return {
        "paper_version": stats["paper_version"],
        "cache": stats.get("cache"),
        "student": {
            "identity_id": target["identity_id"],
            "teaching_class_id": target["teaching_class_id"],
            "class_label": target["class_label"],
            "student_name": target["student_name"],
            "student_id_text": target.get("student_id_text"),
            "match_status": target.get("match_status"),
            "row_status": target.get("row_status"),
            "is_held": bool(target.get("is_held")),
            "check_notes": target.get("check_notes") or [],
        },
        "summary": {
            "valid_unit_count": target.get("valid_unit_count", 0),
            "valid_score_sum": target.get("valid_score_sum"),
            "effective_max_sum": target.get("effective_max_sum"),
            "score_rate": target.get("score_rate"),
            "loss_sum": target.get("loss_sum"),
            "lost_unit_count": target.get("lost_unit_count", 0),
            "zero_unit_count": sum(1 for x in counted_items if x["category"] == "zero"),
            "partial_unit_count": sum(1 for x in counted_items if x["category"] == "partial"),
            "group_loss_unit_count": sum(1 for x in counted_items if x["category"] == "group_loss"),
            "full_unit_count": sum(1 for x in counted_items if x["category"] == "full"),
            "indeterminable_count": sum(1 for x in counted_items if x["category"] == "indeterminable"),
            "all_indeterminable_count": sum(1 for x in items_out if x["category"] == "indeterminable"),
        },
        "loss_items": loss_items,
        "items": items_out,
        "disclaimer": DISCLAIMER_OBJECTIVE_ONLY,
    }


def _paper_exam_key(db: Session, pv: WsPaperVersion) -> str:
    if pv.exam_event_id is not None:
        return f"event:{events.canonical_id(db, int(pv.exam_event_id))}"
    date_part = pv.exam_date.isoformat() if pv.exam_date else ""
    return f"legacy:{pv.exam_name}|{date_part}"


def list_student_item_analysis_papers(
    db: Session,
    ctx: Any,
    identity_id: int,
    *,
    teaching_class_id: Optional[int] = None,
) -> dict[str, Any]:
    """列出某学生在当前教学权限范围内具备小题分析明细的历次试卷版本（E1 / #24 档案复用）。

    - 严格校验 identity_id 属于当前学年、学科及教学班权限，防止跨学年同名学生或越权读取；
    - 每场试卷的汇总直接复用 ``get_student_paper_detail``（与班级矩阵共享同一 D6 核算与修订版本）。
    """
    scoped_class_ids = list(ctx.class_ids)
    if teaching_class_id is not None:
        if teaching_class_id not in ctx.class_ids:
            raise ResourceOutOfScope(f"无权访问教学班 #{teaching_class_id} 的学生小题记录")
        scoped_class_ids = [int(teaching_class_id)]

    if not scoped_class_ids:
        raise ResourceOutOfScope("当前教学范围无可用班级")

    # 校验该学生是否属于当前教学权限（名册成员或本学年该学科已确认导入的匹配学生）
    in_ctx_members = int(identity_id) in set(int(pid) for pid in (ctx.member_person_ids or []))
    in_class_enrollment = (
        db.query(TeachingClassMember.id)
        .filter(
            TeachingClassMember.teaching_class_id.in_(scoped_class_ids),
            TeachingClassMember.identity_id == int(identity_id),
        )
        .first()
        is not None
    )
    if not in_ctx_members and not in_class_enrollment:
        raise ResourceOutOfScope("学生不在当前学年学科与权限范围内")

    # 仅查找当前学年、当前学科下，在权限班级中有已确认导入的试卷版本
    confirmed_pv_ids = [
        int(row[0])
        for row in (
            db.query(WsPaperClassImport.paper_version_id)
            .join(WsPaperVersion, WsPaperVersion.id == WsPaperClassImport.paper_version_id)
            .filter(
                WsPaperClassImport.status == "confirmed",
                WsPaperClassImport.teaching_class_id.in_(scoped_class_ids),
                WsPaperVersion.academic_year_id == ctx.academic_year_id,
                WsPaperVersion.subject == ctx.subject,
            )
            .distinct()
            .all()
        )
    ]
    if not confirmed_pv_ids:
        return {
            "identity_id": int(identity_id),
            "academic_year_id": ctx.academic_year_id,
            "subject": ctx.subject,
            "papers": [],
            "disclaimer": DISCLAIMER_OBJECTIVE_ONLY,
        }

    pvs = (
        db.query(WsPaperVersion)
        .filter(WsPaperVersion.id.in_(confirmed_pv_ids))
        .order_by(WsPaperVersion.exam_date.desc(), WsPaperVersion.id.desc())
        .all()
    )

    papers_out: list[dict[str, Any]] = []
    for pv in pvs:
        try:
            detail = get_student_paper_detail(
                db,
                ctx,
                pv.id,
                int(identity_id),
                teaching_class_id=teaching_class_id,
            )
        except ResourceOutOfScope:
            continue
        papers_out.append(
            {
                "exam_key": _paper_exam_key(db, pv),
                "paper_version": detail["paper_version"],
                "student": detail["student"],
                "summary": detail["summary"],
                "loss_count": detail["summary"]["lost_unit_count"],
                "loss_sum": detail["summary"]["loss_sum"],
            }
        )

    return {
        "identity_id": int(identity_id),
        "academic_year_id": ctx.academic_year_id,
        "subject": ctx.subject,
        "papers": papers_out,
        "disclaimer": DISCLAIMER_OBJECTIVE_ONLY,
    }


def preview_paper_loss_lists(
    db: Session,
    ctx: Any,
    paper_version_id: int,
    *,
    teaching_class_ids: Optional[Sequence[int]] = None,
    identity_ids: Optional[Sequence[int]] = None,
    mode: str = "personal_loss",
    unit_ids: Optional[Sequence[str]] = None,
    include_zero_loss: bool = False,
    expected_revision_counter: Optional[int] = None,
) -> dict[str, Any]:
    """按试卷修订版本预览逐人题单（E1 / #24 交付给 E2 / #25 布置订正使用）。

    - 与 D6 ``compute_paper_item_stats`` 完全共用同一套核算与修订版本，严禁自行重算或跨卷；
    - ``personal_loss`` 模式默认排除无失分题者（如全对、缺考、未录、仅未知满分）并给出客观排除原因；
    - 只供有权限教师查看，不建立学生账号、不自动发送给学生、不臆断错因。
    """
    if mode not in ("personal_loss", "selected_units", "full_paper"):
        raise InvalidScopeParam("mode 必须为 personal_loss / selected_units / full_paper")

    stats = compute_paper_item_stats(
        db,
        ctx,
        paper_version_id,
        teaching_class_ids=teaching_class_ids,
    )
    pv_info = stats["paper_version"]
    current_rev = int(pv_info.get("revision_counter") or 1)
    rev_matched = expected_revision_counter is None or int(expected_revision_counter) == current_rev

    units: list[dict[str, Any]] = list(stats.get("units") or [])
    units_by_id = {u["unit_id"]: u for u in units}

    requested_unit_ids: list[str] = []
    if mode == "selected_units":
        # 按首次出现顺序去重，防止重复传入 unit_ids 导致订正快照重复展开
        requested_unit_ids = list(
            dict.fromkeys(uid.strip() for uid in (unit_ids or []) if uid and uid.strip())
        )
        if not requested_unit_ids:
            raise InvalidScopeParam("selected_units 模式必须指定至少一个 unit_ids")
        missing_uids = [uid for uid in requested_unit_ids if uid not in units_by_id]
        if missing_uids:
            raise InvalidScopeParam(f"指定题目不在当前试卷版本中：{', '.join(missing_uids)}")

    all_students: list[dict[str, Any]] = list((stats.get("matrix") or {}).get("students") or [])
    if identity_ids is not None:
        req_id_list = [int(pid) for pid in identity_ids]
        available_id_set = {
            int(s["identity_id"]) for s in all_students if s.get("identity_id") is not None
        }
        missing_pids = [pid for pid in req_id_list if pid not in available_id_set]
        if missing_pids:
            raise ResourceOutOfScope(
                f"部分学生不在当前试卷版本或权限范围内：{', '.join(str(p) for p in missing_pids)}"
            )
        req_id_set = set(req_id_list)
        candidate_students = [
            s for s in all_students
            if s.get("identity_id") is not None and int(s["identity_id"]) in req_id_set
        ]
    else:
        candidate_students = all_students

    # 整卷收录与失分/得分率计算资格解耦：保留未知满分、未确认、选做与加分题，
    # 仅跳过不计分（excluded）项及已被整组单位（group_whole）覆盖的子项以防重计。
    covered_by_group_whole: set[str] = set()
    for u in units:
        if u.get("unit_kind") == "group_whole":
            for mid in u.get("member_item_ids") or []:
                covered_by_group_whole.add(str(mid))

    full_paper_units = [
        u
        for u in units
        if u.get("scoring_mode") != "excluded"
        and not (
            u.get("unit_kind") == "item"
            and u.get("item_id") is not None
            and str(u.get("item_id")) in covered_by_group_whole
        )
    ]

    def _snapshot_item(u: dict[str, Any], c: dict[str, Any]) -> dict[str, Any]:
        return {
            "unit_id": u["unit_id"],
            "unit_kind": u["unit_kind"],
            "item_id": u.get("item_id"),
            "group_key": u.get("group_key"),
            "member_labels": list(u.get("member_labels") or []),
            "label": u["label"],
            "question_no": u.get("question_no"),
            "sub_no": u.get("sub_no"),
            "paper_path": u.get("paper_path"),
            "page_label": u.get("page_label"),
            "question_type": u.get("question_type"),
            "scoring_mode": u.get("scoring_mode"),
            "rate_status": u.get("rate_status"),
            "rate_reason": u.get("rate_reason"),
            "category": c.get("category", "indeterminable"),
            "status": c.get("status", CELL_UNRECORDED),
            "status_label": c.get("status_label", "未录"),
            "score": c.get("score"),
            "max_points": u.get("max_points"),
            "loss": c.get("loss"),
            "is_lost": bool(c.get("is_lost")),
            "raw_answer": c.get("raw_answer"),
            "reference_answer": u.get("reference_answer"),
            "primary_kp": u.get("primary_kp"),
            "secondary_kps": list(u.get("secondary_kps") or []),
            "max_points_source": u.get("max_points_source"),
            "max_points_evidence": u.get("max_points_evidence"),
        }

    assigned: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []

    for s in candidate_students:
        pid = s.get("identity_id")
        if pid is None:
            excluded.append(
                {
                    "identity_id": None,
                    "student_key": s["student_key"],
                    "student_name": s["student_name"],
                    "student_id_text": s.get("student_id_text"),
                    "teaching_class_id": s["teaching_class_id"],
                    "class_label": s["class_label"],
                    "exclude_reason": "未匹配名册身份（暂缓核对），不进入正式题单",
                }
            )
            continue

        if s.get("is_held"):
            excluded.append(
                {
                    "identity_id": int(pid),
                    "student_key": s["student_key"],
                    "student_name": s["student_name"],
                    "student_id_text": s.get("student_id_text"),
                    "teaching_class_id": s["teaching_class_id"],
                    "class_label": s["class_label"],
                    "exclude_reason": "该行处于导入暂缓待核状态，不进入正式题单",
                }
            )
            continue

        cells = s.get("cells") or {}
        if mode == "personal_loss":
            selected_units_for_student = [
                u for u in units if bool((cells.get(u["unit_id"]) or {}).get("is_lost"))
            ]
        elif mode == "selected_units":
            selected_units_for_student = [units_by_id[uid] for uid in requested_unit_ids]
        else:
            selected_units_for_student = full_paper_units

        item_snapshots = [
            _snapshot_item(u, cells.get(u["unit_id"]) or {})
            for u in selected_units_for_student
        ]

        if mode == "personal_loss" and not item_snapshots and not include_zero_loss:
            valid_cnt = int(s.get("valid_unit_count") or 0)
            reason = (
                "本卷已核实题目全对，无失分题"
                if valid_cnt > 0
                else "本卷暂无可判定失分题（缺考、未录、未选做或满分未知）"
            )
            excluded.append(
                {
                    "identity_id": int(pid),
                    "student_key": s["student_key"],
                    "student_name": s["student_name"],
                    "student_id_text": s.get("student_id_text"),
                    "teaching_class_id": s["teaching_class_id"],
                    "class_label": s["class_label"],
                    "exclude_reason": reason,
                }
            )
            continue

        loss_total = round(
            sum(float(x["loss"]) for x in item_snapshots if x.get("is_lost") and x.get("loss") is not None),
            4,
        )
        assigned.append(
            {
                "identity_id": int(pid),
                "student_key": s["student_key"],
                "student_name": s["student_name"],
                "student_id_text": s.get("student_id_text"),
                "teaching_class_id": s["teaching_class_id"],
                "class_label": s["class_label"],
                "item_count": len(item_snapshots),
                "lost_unit_count": int(s.get("lost_unit_count") or 0),
                "loss_sum": loss_total if mode == "personal_loss" else s.get("loss_sum"),
                "items": item_snapshots,
            }
        )

    return {
        "paper_version": pv_info,
        "cache": stats.get("cache"),
        "revision_check": {
            "expected_revision_counter": expected_revision_counter,
            "current_revision_counter": current_rev,
            "matched": rev_matched,
        },
        "mode": mode,
        "include_zero_loss": bool(include_zero_loss),
        "selected_class_ids": stats.get("selected_class_ids") or [],
        "total_candidate_students": len(candidate_students),
        "assigned_student_count": len(assigned),
        "excluded_student_count": len(excluded),
        "students": assigned,
        "excluded_students": excluded,
        "disclaimer": DISCLAIMER_OBJECTIVE_ONLY,
    }


def _fmt_pct(rate: Optional[float]) -> str:
    if rate is None:
        return "暂无"
    return f"{round(rate * 100, 2):g}%"


def _fmt_num(val: Optional[float]) -> str:
    if val is None:
        return ""
    if float(val).is_integer():
        return str(int(val))
    return f"{float(val):g}"


def build_lecture_csv(stats: dict[str, Any]) -> str:
    """导出讲评清单 CSV（UTF-8 BOM 由调用方或此处附加；分子分母与页面严格对齐）。"""
    buf = io.StringIO()
    w = csv.writer(buf)
    pv = stats.get("paper_version") or {}
    sm = stats.get("summary") or {}
    w.writerow(["考试", pv.get("exam_name") or "", "学科", pv.get("subject") or "", "卷别", pv.get("paper_variant") or "", "版本", f"v{pv.get('version_no', 1)} · r{pv.get('revision_counter', 1)}"])
    w.writerow([
        "当前筛选汇总",
        f"人数={sm.get('student_count', 0)}",
        f"计入总分题项={sm.get('counted_unit_count', 0)}",
        f"总实得={_fmt_num(sm.get('total_numerator'))}",
        f"有效总满分={_fmt_num(sm.get('total_denominator'))}",
        f"加权得分率={_fmt_pct(sm.get('weighted_score_rate'))}",
        f"总失分={_fmt_num(sm.get('total_loss'))}",
    ])
    w.writerow([])
    w.writerow([
        "题目", "类型", "卷面位置", "页码", "计分方式", "计入总分", "题型", "主考点",
        "已确认满分", "满分来源", "满分出处", "得分率", "状态说明",
        "实得分合计", "有效总满分（满分×有效人数）", "有效人数", "总失分", "实得均分",
        "零分人数", "部分得分人数", "满分人数",
        "缺考人数", "未录人数", "未选做人数", "待核分人数", "排除原因明细",
        "参考答案", "作答分布",
    ])
    for u in stats.get("units") or []:
        dist_txt = " ".join(
            f"{d['answer']}:{d['count']}({round((d.get('ratio') or 0) * 100, 1):g}%)"
            for d in (u.get("answer_distribution") or [])
        )
        excl_txt = "；".join(
            f"{e['reason']}({e['count']})" for e in (u.get("excluded_reasons") or [])
        )
        w.writerow([
            u.get("label") or "",
            "整组" if u.get("unit_kind") == "group_whole" else "计分项",
            u.get("paper_path") or "",
            u.get("page_label") or "",
            u.get("scoring_mode_label") or "",
            "是" if u.get("counted_in_total") else "否",
            u.get("question_type") or "",
            u.get("primary_kp") or "",
            _fmt_num(u.get("max_points")),
            u.get("max_points_source_label") or "",
            u.get("max_points_evidence") or "",
            _fmt_pct(u.get("score_rate")),
            u.get("rate_reason") or RATE_STATUS_LABELS.get(u.get("rate_status", ""), ""),
            _fmt_num(u.get("real_score_sum")),
            _fmt_num(u.get("max_denominator")),
            u.get("valid_count", 0),
            _fmt_num(u.get("total_loss")),
            _fmt_num(u.get("avg_score")),
            u.get("zero_count", 0),
            "" if u.get("partial_count") is None else u.get("partial_count"),
            "" if u.get("full_count") is None else u.get("full_count"),
            u.get("absent_count", 0),
            u.get("unrecorded_count", 0),
            u.get("optional_unselected_count", 0),
            u.get("pending_verification_count", 0),
            excl_txt,
            u.get("reference_answer") or "",
            dist_txt,
        ])
    w.writerow([])
    w.writerow([
        "加权合计（仅计入总分且可计算项）", "", "", "", "", "", "", "",
        _fmt_num(sm.get("effective_paper_max")), "", "",
        _fmt_pct(sm.get("weighted_score_rate")), "",
        _fmt_num(sm.get("total_numerator")),
        _fmt_num(sm.get("total_denominator")),
        sm.get("valid_cell_count", 0),
        _fmt_num(sm.get("total_loss")),
        "", sm.get("zero_cell_count", 0), "", "",
        sm.get("absent_cell_count", 0),
        sm.get("unrecorded_cell_count", 0),
        sm.get("optional_unselected_cell_count", 0),
        sm.get("pending_verification_cell_count", 0),
        "", "", "",
    ])
    return "\uFEFF" + buf.getvalue()


def build_matrix_csv(stats: dict[str, Any]) -> str:
    """导出学生 × 题目矩阵 CSV（真实零分导出 '0'，排除态导出明确中文标签绝不转 0）。"""
    buf = io.StringIO()
    w = csv.writer(buf)
    pv = stats.get("paper_version") or {}
    sm = stats.get("summary") or {}
    units = stats.get("units") or []
    students = (stats.get("matrix") or {}).get("students") or []

    w.writerow(["考试", pv.get("exam_name") or "", "学科", pv.get("subject") or "", "卷别", pv.get("paper_variant") or "", "版本", f"v{pv.get('version_no', 1)} · r{pv.get('revision_counter', 1)}"])
    w.writerow([
        "当前筛选汇总",
        f"人数={sm.get('student_count', 0)}",
        f"总实得={_fmt_num(sm.get('total_numerator'))}",
        f"有效总满分={_fmt_num(sm.get('total_denominator'))}",
        f"加权得分率={_fmt_pct(sm.get('weighted_score_rate'))}",
        f"总失分={_fmt_num(sm.get('total_loss'))}",
    ])
    w.writerow([])

    header = ["学号", "姓名", "教学班", "有效实得", "有效满分", "个人得分率", "失分题数", "总失分"]
    for u in units:
        mp = f"/{_fmt_num(u.get('max_points'))}" if u.get("max_points") is not None else "/未知"
        tag = "[整组]" if u.get("unit_kind") == "group_whole" else ""
        header.append(f"{tag}{u.get('label') or ''}{mp}")
    w.writerow(header)

    for s in students:
        cells = s.get("cells") or {}
        row = [
            s.get("student_id_text") or "",
            s.get("student_name") or "",
            s.get("class_label") or "",
            _fmt_num(s.get("valid_score_sum")),
            _fmt_num(s.get("effective_max_sum")),
            _fmt_pct(s.get("score_rate")),
            s.get("lost_unit_count", 0),
            _fmt_num(s.get("loss_sum")),
        ]
        for u in units:
            c = cells.get(u["unit_id"])
            if not c:
                row.append("未录")
            elif c["status"] == CELL_VALID and c["score"] is not None:
                row.append("0" if is_real_zero_score(c["score"]) else _fmt_num(c["score"]))
            else:
                row.append(c.get("status_label") or CELL_STATUS_LABELS.get(c["status"], c["status"]))
        w.writerow(row)

    # 底部与讲评表严格对齐的汇总行
    denom_row = ["", "有效人数 / 有效总满分", "", "", _fmt_num(sm.get("total_denominator")), "", "", ""]
    num_row = ["", "实得分合计", "", _fmt_num(sm.get("total_numerator")), "", "", "", _fmt_num(sm.get("total_loss"))]
    rate_row = ["", "得分率", "", "", "", _fmt_pct(sm.get("weighted_score_rate")), "", ""]
    for u in units:
        denom_row.append(f"{u.get('valid_count', 0)} / {_fmt_num(u.get('max_denominator')) or '暂无'}")
        num_row.append(_fmt_num(u.get("real_score_sum")) or "—")
        rate_row.append(_fmt_pct(u.get("score_rate")))
    w.writerow(denom_row)
    w.writerow(num_row)
    w.writerow(rate_row)
    return "\uFEFF" + buf.getvalue()
