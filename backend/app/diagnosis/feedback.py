"""B6 (#13) 预警有效性反馈：轻量反馈、漏报抽查与教研统计。

口径红线（总计划 #2 / Issue #13）：
- 提醒实例按「规则版本 + 作用域 + 学生 + 触发事实」以 ``alert_key`` 稳定
  去重（键公式见 ``app.diagnosis.action._alert_key``）：同一考试重算不重复
  计数；规则变更产生新键、旧版本反馈按追加行原样保留；同人多规则各自成键、
  可分别反馈。
- 反馈（helpful/duplicate/false_positive/bad_data）与处置（defer/verify/
  跟进建档，另存于 ws_attention_queue_action / ws_student_note）是两个独立
  维度：提交反馈不改处置，登记处置不算反馈，统计时分别核对。
- 漏报只用「未提醒抽查样本」核查结果计（漏报数 / 已核查抽查数），绝不把
  补选总数当漏报率、绝不把未核查当误报；抽查样本量小只展示事实。
- 本模块全部输出只陈述事实与既定口径，绝不宣称相关性或复查后好转是干预
  因果效果。

路由形状（feedback_router.py）::

    POST /api/v1/{homeroom|teaching}/diagnosis/alert-feedback
    GET  /api/v1/{homeroom|teaching}/diagnosis/research/alert-effectiveness?exam_key=
    POST /api/v1/{homeroom|teaching}/diagnosis/research/missed-alert-samples
    POST /api/v1/{homeroom|teaching}/diagnosis/research/missed-alert-samples/check
"""

import hashlib
import json
import random
import statistics
from collections import Counter
from datetime import date, datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.api import _queries as q
from app.core.context import WorkspaceContext
from app.core.errors import InvalidScopeParam, ResourceOutOfScope
from app.db.workspace_models import (
    ScoreFact,
    WsAlertFeedback,
    WsAttentionQueueAction,
    WsMissedAlertSample,
    WsStudentNote,
)
from app.diagnosis import thresholds as th
from app.diagnosis.action import QUEUE_CALC_VERSION, attention_queue
from app.diagnosis.interventions import query_follow_ups

# 本模块口径版本（B6 反馈统计；规则版本一律随事实输出 th.RULES_VERSION）
CALC_VERSION = "b6-feedback-v1"

FEEDBACK_VALUES = ("helpful", "duplicate", "false_positive", "bad_data", "retracted")
ALERT_KINDS = ("score_decline", "homework_risk", "teaching_learning", "follow_up")
SAMPLE_CHECK_STATUSES = ("pending", "not_missing", "missed", "skipped")

# 每批未提醒抽查样本数（样本量小，只展示事实并注明）
SAMPLE_BATCH_SIZE = 5

FEEDBACK_LABELS = {
    "helpful": "有帮助",
    "duplicate": "重复",
    "false_positive": "误报",
    "bad_data": "数据有误",
    "retracted": "已撤回",
}


# ────────────────────────── 反馈提交（追加版本行） ──────────────────────────


class AlertFeedbackMeta(BaseModel):
    """首次反馈时携带的提醒实例元数据（前端从队列 source 原样回传）。"""

    model_config = ConfigDict(extra="forbid")
    alert_kind: Literal["score_decline", "homework_risk", "teaching_learning", "follow_up"]
    fact_code: Optional[str] = Field(default=None, max_length=64)
    record_id: Optional[int] = None
    exam_key: Optional[str] = Field(default=None, max_length=128)
    exam_name: Optional[str] = Field(default=None, max_length=128)
    rules_version: str = Field(min_length=1, max_length=32)
    evidence_snapshot: Optional[Dict[str, Any]] = None


class AlertFeedbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    person_id: int
    alert_key: str = Field(min_length=8, max_length=64)
    feedback: Literal["helpful", "duplicate", "false_positive", "bad_data", "retracted"]
    # None = 修改时沿用旧备注；"" = 清空备注
    comment: Optional[str] = Field(default=None, max_length=2000)
    alert_meta: Optional[AlertFeedbackMeta] = None


def _subject_key_of(ctx: WorkspaceContext) -> str:
    """SQLite UNIQUE 对 NULL 互不相等：班主任域冗余存 ''（先例 ScoreFact）。"""
    return ctx.subject if ctx.mode == "teaching" else ""


def _feedback_response(row: WsAlertFeedback, *, is_new: bool) -> dict:
    return {
        "ok": True,
        "id": row.id,
        "person_id": row.person_id,
        "alert_key": row.alert_key,
        "feedback": row.feedback,
        "feedback_label": FEEDBACK_LABELS.get(row.feedback, row.feedback),
        "comment": row.comment,
        "rules_version": row.rules_version,
        "version_no": row.version_no,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        "is_new": is_new,
    }


def _owned_alert_source(
    db: Session, ctx: WorkspaceContext, person_id: int, alert_key: str
) -> dict:
    """服务端核对「提醒实例归属」（审核 P2）：重算当前队列，确认该 alert_key
    确实是该学生本人、按当前规则版本与触发事实产生的提醒，并返回队列中的
    原始 source（用于元数据一致性校验）。学生或键任一不匹配 → 404。"""
    queue = attention_queue(db, ctx, ctx.academic_year_id)
    for item in queue.get("items") or []:
        if item.get("person_id") != person_id:
            continue
        for source in item.get("sources") or []:
            if source.get("alert_key") == alert_key:
                return source
    raise ResourceOutOfScope(
        "该提醒不属于此学生或已不在当前名单（请刷新队列后重试）",
        details={"person_id": person_id, "alert_key": alert_key[:12]},
    )


def _meta_matches_source(meta: AlertFeedbackMeta, source: dict) -> bool:
    """首次反馈的元数据必须与队列重算出的 source 一致（审核 P2：防止把
    别人/别的规则的提醒元数据挂到错配的键上）。"""
    return (
        meta.alert_kind == source.get("kind")
        and meta.fact_code == source.get("fact_code")
        and meta.exam_key == source.get("exam_key")
        and meta.exam_name == source.get("exam_name")
        and meta.rules_version == source.get("rules_version")
    )


def submit_alert_feedback(db: Session, ctx: WorkspaceContext, req: AlertFeedbackRequest) -> dict:
    """提交/修改单条提醒实例的反馈（追加式版本行，修改可追溯）。

    - 归属校验（审核 P2）：服务端重算队列，核对 alert_key 与学生、规则、
      触发事实的归属；错配一律 404/422，绝不按客户端自报落库；
    - 首次反馈必须附 alert_meta 且与队列 source 一致（元数据锁定首版，
      修改只改 feedback/comment，绝不让后续版本改写事实快照）；
    - 同值重复提交幂等返回（不追加版本行）；
    - 撤回（retracted）是独立版本行：旧版本仍在，统计按当前 active 版本计；
    - 处置维度（defer/verify/建档）完全独立，本函数不读写任何处置表。
    """
    if req.person_id not in ctx.member_person_ids:
        raise ResourceOutOfScope(
            "学生不在当前工作台名册范围内",
            details={"person_id": req.person_id},
        )
    # 归属与元数据一致性：首次与修改都按当前队列核对（错配/伪造 → 拒绝）
    source = _owned_alert_source(db, ctx, req.person_id, req.alert_key)
    if req.alert_meta is not None and not _meta_matches_source(req.alert_meta, source):
        raise InvalidScopeParam(
            "提醒元数据与当前队列不一致（请刷新队列后重试）",
            details={"param": "alert_meta"},
        )
    subject_key = _subject_key_of(ctx)
    current = (
        db.query(WsAlertFeedback)
        .filter(
            WsAlertFeedback.data_domain == ctx.data_domain,
            WsAlertFeedback.academic_year_id == ctx.academic_year_id,
            WsAlertFeedback.subject_key == subject_key,
            WsAlertFeedback.person_id == req.person_id,
            WsAlertFeedback.alert_key == req.alert_key,
            WsAlertFeedback.active == 1,
        )
        .one_or_none()
    )

    if current is None:
        if req.feedback == "retracted":
            raise InvalidScopeParam("该提醒尚无反馈可撤回", details={"param": "feedback"})
        meta = req.alert_meta
        if meta is None:
            raise InvalidScopeParam(
                "首次反馈须附提醒元数据 alert_meta（请刷新队列后重试）",
                details={"param": "alert_meta"},
            )
        if meta.alert_kind not in ALERT_KINDS:
            raise InvalidScopeParam(
                "unsupported alert_kind",
                details={"param": "alert_kind", "allowed": list(ALERT_KINDS)},
            )
        row = WsAlertFeedback(
            data_domain=ctx.data_domain,
            academic_year_id=ctx.academic_year_id,
            subject_scope=ctx.subject if ctx.mode == "teaching" else None,
            subject_key=subject_key,
            person_id=req.person_id,
            alert_key=req.alert_key,
            alert_kind=meta.alert_kind,
            fact_code=meta.fact_code,
            record_id=meta.record_id,
            exam_key=meta.exam_key,
            exam_name=meta.exam_name,
            rules_version=meta.rules_version,
            feedback=req.feedback,
            comment=(req.comment or "").strip() or None,
            evidence_snapshot=meta.evidence_snapshot,
            version_no=1,
            active=1,
        )
        db.add(row)
        db.commit()
        return _feedback_response(row, is_new=True)

    new_comment = req.comment.strip() if isinstance(req.comment, str) else None
    if req.feedback == current.feedback and (
        req.comment is None or new_comment == (current.comment or "")
    ):
        return _feedback_response(current, is_new=False)

    # 追加版本行：旧行只置 active=0（feedback 值一律不改写，修改可追溯）
    current.active = 0
    current.updated_at = datetime.utcnow()
    row = WsAlertFeedback(
        data_domain=current.data_domain,
        academic_year_id=current.academic_year_id,
        subject_scope=current.subject_scope,
        subject_key=current.subject_key,
        person_id=current.person_id,
        alert_key=current.alert_key,
        alert_kind=current.alert_kind,
        fact_code=current.fact_code,
        record_id=current.record_id,
        exam_key=current.exam_key,
        exam_name=current.exam_name,
        rules_version=current.rules_version,
        feedback=req.feedback,
        # None = 沿用；显式字符串（含 ""）= 覆盖（"" 清空）
        comment=new_comment if req.comment is not None else current.comment,
        evidence_snapshot=current.evidence_snapshot,
        version_no=current.version_no + 1,
        active=1,
    )
    db.add(row)
    db.commit()
    return _feedback_response(row, is_new=False)


# ────────────────────────── 未提醒抽查 ──────────────────────────


def _missed_sample_batch_id(ctx: WorkspaceContext) -> str:
    """批次 ID 由完整作用域（含班级）+ 日期派生（确定性，可复现）。

    班级进键（审核 P1）：同学年同学科的两个名册互不重叠的教学班各自成批，
    A 班的批次绝不会被 B 班复用或读到。"""
    payload = [
        ctx.data_domain,
        ctx.academic_year_id,
        _subject_key_of(ctx),
        sorted(ctx.class_ids),
        ctx.as_of.isoformat(),
    ]
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return "missed-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _missed_sample_payload(db: Session, ctx: WorkspaceContext, rows: List[WsMissedAlertSample]) -> List[dict]:
    names = q.names_for(db, sorted({r.person_id for r in rows}))
    return [
        {
            "person_id": r.person_id,
            "name": names.get(r.person_id),
            "batch_id": r.batch_id,
            "window_start": r.window_start.isoformat() if r.window_start else None,
            "window_end": r.window_end.isoformat() if r.window_end else None,
            "check_status": r.check_status,
            "comment": r.comment,
            "sampled_at": r.sampled_at.isoformat() if r.sampled_at else None,
        }
        for r in rows
    ]


def generate_missed_alert_samples(db: Session, ctx: WorkspaceContext) -> dict:
    """生成（或返回当日既有）未提醒抽查批次。

    候选 = 当前名册 − 当前系统提醒覆盖的学生。批次 ID 由完整作用域（含班级）
    + 日期派生：同日同班重复生成返回同一批次，不重复抽样；抽样用批次 ID 作
    确定性种子，同批次可复现。读取与写入都限定当前可见名册（审核 P1）：
    转班/离班学生的既有样本不再出现在当前班，也不可被当前班修改。
    """
    subject_key = _subject_key_of(ctx)
    roster_ids = sorted(set(ctx.member_person_ids))
    batch_id = _missed_sample_batch_id(ctx)
    existing = (
        db.query(WsMissedAlertSample)
        .filter(
            WsMissedAlertSample.data_domain == ctx.data_domain,
            WsMissedAlertSample.academic_year_id == ctx.academic_year_id,
            WsMissedAlertSample.subject_key == subject_key,
            WsMissedAlertSample.batch_id == batch_id,
            WsMissedAlertSample.person_id.in_(roster_ids),
        )
        .order_by(WsMissedAlertSample.id)
        .all()
    )
    if existing:
        return {
            "ok": True,
            "batch_id": batch_id,
            "reused": True,
            "samples": _missed_sample_payload(db, ctx, existing),
        }

    queue = attention_queue(db, ctx, ctx.academic_year_id)
    # 已被提醒的判定与 alert_effectiveness 同一实例口径（带 alert_key 的来源：
    # 系统预警 + 到期复查提醒）；表扬与手动补选不是预警，不构成「已覆盖」。
    system_covered = {
        item["person_id"]
        for item in queue.get("items") or []
        if any(s.get("alert_key") for s in item.get("sources") or [])
    }
    candidates = sorted(set(roster_ids) - system_covered)
    note_parts: List[str] = []
    if not candidates:
        note_parts.append("当前名册成员均已被系统提醒覆盖或名册为空，无可抽查样本")
        samples: List[WsMissedAlertSample] = []
    else:
        picked = random.Random(batch_id).sample(candidates, min(SAMPLE_BATCH_SIZE, len(candidates)))
        samples = []
        for pid in picked:
            samples.append(
                WsMissedAlertSample(
                    data_domain=ctx.data_domain,
                    academic_year_id=ctx.academic_year_id,
                    subject_scope=ctx.subject if ctx.mode == "teaching" else None,
                    subject_key=subject_key,
                    person_id=pid,
                    batch_id=batch_id,
                    window_start=None,
                    window_end=ctx.as_of,
                    check_status="pending",
                )
            )
        db.add_all(samples)
        db.commit()
        if len(candidates) < SAMPLE_BATCH_SIZE:
            note_parts.append(f"未提醒成员仅 {len(candidates)} 人，本批全量纳入")
    return {
        "ok": True,
        "batch_id": batch_id,
        "reused": False,
        "samples": _missed_sample_payload(db, ctx, samples),
        "note": "；".join(note_parts) if note_parts else None,
    }


class MissedAlertCheckRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    person_id: int
    batch_id: str = Field(min_length=1, max_length=64)
    check: Literal["not_missing", "missed", "skipped"]
    comment: Optional[str] = Field(default=None, max_length=2000)


def check_missed_alert_sample(db: Session, ctx: WorkspaceContext, req: MissedAlertCheckRequest) -> dict:
    """核查一条抽查样本：属漏报 / 提醒合理缺失 / 跳过。未核查一律 pending，
    不并入任何占比。样本必须属于当前可见名册（审核 P1：转班/其他班的既有
    样本不可被当前班读取或修改）。"""
    subject_key = _subject_key_of(ctx)
    if req.person_id not in set(ctx.member_person_ids):
        raise ResourceOutOfScope(
            "抽查样本不在当前作用域或批次不存在",
            details={"person_id": req.person_id, "batch_id": req.batch_id},
        )
    row = (
        db.query(WsMissedAlertSample)
        .filter(
            WsMissedAlertSample.data_domain == ctx.data_domain,
            WsMissedAlertSample.academic_year_id == ctx.academic_year_id,
            WsMissedAlertSample.subject_key == subject_key,
            WsMissedAlertSample.person_id == req.person_id,
            WsMissedAlertSample.batch_id == req.batch_id,
        )
        .one_or_none()
    )
    if row is None:
        raise ResourceOutOfScope(
            "抽查样本不在当前作用域或批次不存在",
            details={"person_id": req.person_id, "batch_id": req.batch_id},
        )
    row.check_status = req.check
    if req.comment is not None:
        row.comment = req.comment.strip() or None
    row.updated_at = datetime.utcnow()
    db.commit()
    return {
        "ok": True,
        "person_id": row.person_id,
        "batch_id": row.batch_id,
        "check_status": row.check_status,
        "comment": row.comment,
    }


# ────────────────────────── 教研统计 ──────────────────────────


def _manual_add_stats(db: Session, ctx: WorkspaceContext) -> dict:
    """教师补选统计：already_warned = 补选时刻系统是否也在提醒该生。

    严格限定当前可见名册（与 _active_queue_actions 同一防串班纪律）；
    旧数据（0025 之前）already_warned 为 NULL，单列 unknown 不估算。"""
    query = db.query(WsAttentionQueueAction).filter(
        WsAttentionQueueAction.data_domain == ctx.data_domain,
        WsAttentionQueueAction.academic_year_id == ctx.academic_year_id,
        WsAttentionQueueAction.action_type == "manual_add",
        WsAttentionQueueAction.active == 1,
        WsAttentionQueueAction.person_id.in_(sorted(set(ctx.member_person_ids))),
    )
    if ctx.mode == "teaching":
        query = query.filter(WsAttentionQueueAction.subject_scope == ctx.subject)
    else:
        query = query.filter(WsAttentionQueueAction.subject_scope.is_(None))
    rows = query.all()
    return {
        "manual_add_total": len(rows),
        "already_warned_n": sum(1 for r in rows if r.already_warned == 1),
        "not_already_warned_n": sum(1 for r in rows if r.already_warned == 0),
        "unknown_n": sum(1 for r in rows if r.already_warned is None),
        "note": (
            "补选=教师主动加入关注队列；「原已提醒」按补选时刻系统是否也在提醒该生记录"
            "（0025 之前的旧补选未记录、单列 unknown）。漏报率只按未提醒抽查样本计，"
            "绝不把补选总数当漏报率。"
        ),
    }


def _sampling_stats(db: Session, ctx: WorkspaceContext) -> dict:
    """未提醒抽查统计：漏报率 = 漏报数 / 已核查抽查数（checked=0 → 暂无）。

    只统计当前可见名册的样本（审核 P1：同学年同学科其他班的批次与转班、
    离班学生的历史样本不进当前班统计）。"""
    subject_key = _subject_key_of(ctx)
    rows = (
        db.query(WsMissedAlertSample)
        .filter(
            WsMissedAlertSample.data_domain == ctx.data_domain,
            WsMissedAlertSample.academic_year_id == ctx.academic_year_id,
            WsMissedAlertSample.subject_key == subject_key,
            WsMissedAlertSample.person_id.in_(sorted(set(ctx.member_person_ids))),
        )
        .order_by(WsMissedAlertSample.id)
        .all()
    )
    checked = [r for r in rows if r.check_status in ("missed", "not_missing")]
    missed = [r for r in rows if r.check_status == "missed"]
    latest_batch = rows[-1].batch_id if rows else None
    latest_rows = [r for r in rows if r.batch_id == latest_batch] if latest_batch else []
    return {
        "sampled_n": len(rows),
        "checked_n": len(checked),
        "missed_n": len(missed),
        "not_missing_n": sum(1 for r in checked if r.check_status == "not_missing"),
        "pending_n": sum(1 for r in rows if r.check_status == "pending"),
        "skipped_n": sum(1 for r in rows if r.check_status == "skipped"),
        "missed_ratio_text": f"{len(missed)}/{len(checked)}" if checked else "暂无",
        "missed_ratio": len(missed) / len(checked) if checked else None,
        "latest_batch_id": latest_batch,
        "latest_samples": _missed_sample_payload(db, ctx, latest_rows),
        "note": (
            "漏报率=漏报数/已核查抽查数；未核查样本不计入占比；抽查样本量小"
            f"（每批 ≤{SAMPLE_BATCH_SIZE}）只展示事实，不做总体推断。"
        ),
    }


def _review_completion_stats(db: Session, ctx: WorkspaceContext) -> dict:
    """复查完成率：已结案跟踪目标 / 全部跟踪目标（A4/C4 同一查询口径）。

    completed 的含义是「教师已对到期复查做出结论（含 dismissed）」，绝不
    作为干预有效性或因果效果——复查后好转只是事实，不宣称是措施效果。"""
    unified = query_follow_ups(db, ctx, as_of=ctx.as_of)
    targets = unified.get("units", {}).get("targets") or {}
    counts = unified.get("counts") or {}
    total = int(targets.get("total_n") or 0)
    done = int(targets.get("done_n") or 0)
    dismissed = int(targets.get("dismissed_n") or 0)
    open_n = int(targets.get("open_n") or 0)
    return {
        "targets_total_n": total,
        "done_n": done,
        "dismissed_n": dismissed,
        "open_n": open_n,
        "completion_text": f"{done}/{total}" if total else "暂无",
        "completion_ratio": done / total if total else None,
        "records_total_n": int(counts.get("total_n") or 0),
        "open_records_n": int(counts.get("open_n") or 0),
        "due_records_n": int(counts.get("due_n") or 0),
        "note": (
            "复查完成率=已结案跟踪目标/全部跟踪目标（与复查列表同一查询口径）；"
            "已忽略项单列，不计为已完成但仍计入总目标数；完成只说明教师已回看，绝不作为干预有效性"
            "或因果结论。"
        ),
    }


def _import_time_of_exam(db: Session, ctx: WorkspaceContext, exam_name: str) -> Optional[datetime]:
    """某场考试在该域成绩事实中的最早写入时刻（None=无事实/无时间戳）。"""
    if not exam_name:
        return None
    value = (
        db.query(func.min(ScoreFact.created_at))
        .filter(
            ScoreFact.data_domain == ctx.data_domain,
            ScoreFact.academic_year_id == ctx.academic_year_id,
            ScoreFact.exam_name == exam_name,
        )
        .scalar()
    )
    return value


def _lead_time_stats(db: Session, ctx: WorkspaceContext, feedback_rows: List[WsAlertFeedback]) -> dict:
    """导入至首次响应耗时：考试成绩最早入库 → 教师首次响应（反馈/建档）。

    响应样本两类：
    - 对带可读考试名的提醒提交了反馈：**按反馈历史追溯首次响应**（审核 P2：
      取同一提醒实例全部版本行的最早 created_at——修改、撤回都不改写首次
      时间，撤回的响应也仍是一次已发生的事实）；
    - 从关注名单建立跟进（ws_student_note.baseline_value.source='attention-v1'，
      取其快照证据里最后一场可读考试）。
    响应早于导入（补录历史考试）为负样本，排除并如实计数；导入时刻缺失
    单列 missing。耗时中位数只描述已观察样本，绝不外推为流程指标。"""
    samples: List[float] = []
    negative_n = 0
    missing_import_n = 0

    def _ingest(response_at: Optional[datetime], exam_name: Optional[str]) -> None:
        nonlocal negative_n, missing_import_n
        if response_at is None or not exam_name:
            return
        imported_at = _import_time_of_exam(db, ctx, exam_name)
        if imported_at is None:
            missing_import_n += 1
            return
        hours = (response_at - imported_at).total_seconds() / 3600
        if hours < 0:
            negative_n += 1
            return
        samples.append(hours)

    # 反馈历史按 (person_id, alert_key) 分组：最早 created_at = 首次响应，
    # exam_name 取该键最早版本（首版）的可读考试名。
    first_response: Dict[tuple, WsAlertFeedback] = {}
    for row in feedback_rows:
        group_key = (row.person_id, row.alert_key)
        held = first_response.get(group_key)
        if held is None:
            first_response[group_key] = row
        else:
            held_at = held.created_at or datetime.max
            row_at = row.created_at or datetime.max
            if (row_at, row.version_no) < (held_at, held.version_no):
                first_response[group_key] = row
    for first in first_response.values():
        _ingest(first.created_at, first.exam_name)

    notes = (
        db.query(WsStudentNote)
        .filter(
            WsStudentNote.data_domain == ctx.data_domain,
            WsStudentNote.person_id.in_(sorted(set(ctx.member_person_ids))),
            WsStudentNote.baseline_value.isnot(None),
        )
        .all()
    )
    for note in notes:
        baseline = note.baseline_value if isinstance(note.baseline_value, dict) else {}
        if baseline.get("source") != "attention-v1":
            continue
        if ctx.mode == "teaching" and (note.subject_scope or None) != ctx.subject:
            continue
        latest_exam = None
        for sig in reversed(baseline.get("signals") or []):
            evidence = sig.get("evidence") or []
            if evidence and evidence[-1].get("exam_name"):
                latest_exam = evidence[-1]["exam_name"]
                break
        _ingest(note.created_at, latest_exam)

    return {
        "samples_n": len(samples),
        "median_hours": round(statistics.median(samples), 1) if samples else None,
        "min_hours": round(min(samples), 1) if samples else None,
        "max_hours": round(max(samples), 1) if samples else None,
        "excluded_negative_n": negative_n,
        "missing_import_time_n": missing_import_n,
        "note": (
            "耗时=考试成绩最早入库到教师首次响应（反馈或从名单建档跟进）的小时数，"
            "取已观察样本的中位数；响应早于导入（补录历史考试）与导入时刻缺失的"
            "样本如实排除并计数，不外推、不进任何因果解释。"
        ),
    }


def alert_effectiveness(db: Session, ctx: WorkspaceContext, exam_key: Optional[str] = None) -> dict:
    """教研页预警有效性统计（按规则和窗口展示，只陈述事实与口径）。

    - 提醒实例集 = 当前队列（可选锚定考试）中带 alert_key 的系统提醒与到期
      复查提醒，键即稳定去重口径；手动补选与表扬不是系统预警，不进分母。
    - 已核查分母 = 有当前生效反馈（feedback != retracted）的实例数；未核查
      一律不进任何占比；分母为零显示「暂无」。
    - 规则版本变更后不在当前实例集中的旧反馈按版本单列（保留旧版本事实）。
    """
    queue = attention_queue(db, ctx, ctx.academic_year_id, exam_key=exam_key)
    # current_keys[key] = (person_id, source)：统计与读取一律按「学生 + 提醒键」
    # 联合匹配（审核 P2），拒绝错挂到他人名下的反馈行。
    current_keys: Dict[str, tuple] = {}
    groups: Dict[str, dict] = {}
    for item in queue.get("items") or []:
        pid = item.get("person_id")
        for s in item.get("sources") or []:
            key = s.get("alert_key")
            if not key:
                continue  # 手动补选 / 表扬 / 未到期跟进不是系统预警
            current_keys[key] = (pid, s)
            gk = f"{s['kind']}|{s.get('fact_code') or ''}"
            g = groups.setdefault(
                gk,
                {
                    "rule_key": gk,
                    "kind": s["kind"],
                    "fact_code": s.get("fact_code"),
                    "label": s.get("label") or s["kind"],
                    "rules_version": s.get("rules_version"),
                    "alert_pairs": [],
                },
            )
            if (pid, key) not in g["alert_pairs"]:
                g["alert_pairs"].append((pid, key))
    owned_pairs = {(pid, key) for key, (pid, _s) in current_keys.items()}

    subject_key = _subject_key_of(ctx)
    active_rows = (
        db.query(WsAlertFeedback)
        .filter(
            WsAlertFeedback.data_domain == ctx.data_domain,
            WsAlertFeedback.academic_year_id == ctx.academic_year_id,
            WsAlertFeedback.subject_key == subject_key,
            WsAlertFeedback.active == 1,
        )
        .all()
    )
    # lead_time 取反馈的全部版本行（含被修改/撤回的历史版本）：首次响应是
    # 已发生的事实，不随后续编辑改写（审核 P2）。
    all_rows = (
        db.query(WsAlertFeedback)
        .filter(
            WsAlertFeedback.data_domain == ctx.data_domain,
            WsAlertFeedback.academic_year_id == ctx.academic_year_id,
            WsAlertFeedback.subject_key == subject_key,
        )
        .all()
    )
    # retracted（撤回）= 当前无反馈：不算已核查，也不进任何占比
    fb_by_pair = {
        (r.person_id, r.alert_key): r
        for r in active_rows
        if r.feedback != "retracted" and (r.person_id, r.alert_key) in owned_pairs
    }
    historical = [
        r for r in active_rows
        if (r.person_id, r.alert_key) not in owned_pairs and r.feedback != "retracted"
    ]
    historical_versions = [
        {"rules_version": version, "feedback_n": count}
        for version, count in sorted(Counter(r.rules_version for r in historical).items())
    ]

    rule_groups: List[dict] = []
    for g in groups.values():
        pairs = g.pop("alert_pairs")
        total = len(pairs)
        reviewed_rows = [fb_by_pair[pair] for pair in pairs if pair in fb_by_pair]
        counts = Counter(r.feedback for r in reviewed_rows)
        reviewed = len(reviewed_rows)
        helpful = counts.get("helpful", 0)
        rule_groups.append(
            {
                "rule_key": g["rule_key"],
                "kind": g["kind"],
                "fact_code": g["fact_code"],
                "label": g["label"],
                "rules_version": g["rules_version"],
                "total_alerts": total,
                "reviewed_n": reviewed,
                "helpful_n": helpful,
                "duplicate_n": counts.get("duplicate", 0),
                "false_positive_n": counts.get("false_positive", 0),
                "bad_data_n": counts.get("bad_data", 0),
                "coverage_text": f"{reviewed}/{total}" if total else "暂无",
                "coverage_ratio": reviewed / total if total else None,
                "helpful_text": f"{helpful}/{reviewed}" if reviewed else "暂无",
                "helpful_ratio": helpful / reviewed if reviewed else None,
                "duplicate_text": f"{counts.get('duplicate', 0)}/{reviewed}" if reviewed else "暂无",
                "false_positive_text": (
                    f"{counts.get('false_positive', 0)}/{reviewed}" if reviewed else "暂无"
                ),
                "bad_data_text": f"{counts.get('bad_data', 0)}/{reviewed}" if reviewed else "暂无",
            }
        )
    rule_groups.sort(key=lambda g: (-g["total_alerts"], g["rule_key"]))

    total_alerts = len(current_keys)
    total_reviewed = 0
    total_helpful = 0
    for key, (pid, _s) in current_keys.items():
        row = fb_by_pair.get((pid, key))
        if row is not None:
            total_reviewed += 1
            if row.feedback == "helpful":
                total_helpful += 1

    return {
        "calc_version": CALC_VERSION,
        "queue_calc_version": QUEUE_CALC_VERSION,
        "mode": ctx.mode,
        "as_of": ctx.as_of.isoformat() if isinstance(ctx.as_of, date) else str(ctx.as_of),
        "academic_year_id": ctx.academic_year_id,
        "subject": ctx.subject if ctx.mode == "teaching" else None,
        "rules_version": th.RULES_VERSION,
        "anchor_exam": queue.get("anchor_exam"),
        "exams": queue.get("exams") or [],
        "window_note": (
            "提醒实例集=按当前数据重算的关注队列（规则版本 %s）；历史名单未持久化，"
            "旧规则版本的反馈按版本单列保留。未核查的提醒不计入任何占比。"
            % th.RULES_VERSION
        ),
        "totals": {
            "total_alerts": total_alerts,
            "reviewed_n": total_reviewed,
            "coverage_text": f"{total_reviewed}/{total_alerts}" if total_alerts else "暂无",
            "coverage_ratio": total_reviewed / total_alerts if total_alerts else None,
            "helpful_text": f"{total_helpful}/{total_reviewed}" if total_reviewed else "暂无",
            "helpful_ratio": total_helpful / total_reviewed if total_reviewed else None,
        },
        "rules": rule_groups,
        "supplements": _manual_add_stats(db, ctx),
        "missed_alert_sampling": _sampling_stats(db, ctx),
        "review_completion": _review_completion_stats(db, ctx),
        "lead_time": _lead_time_stats(db, ctx, all_rows),
        "historical_versions": historical_versions,
        "limitations": [
            "本页仅陈述客观数据统计，不代表某项措施直接带来提分；复查后好转、"
            "作业与成绩的关联均不构成因果结论。",
            "有帮助、误报等各项占比均以「已核查提醒」为基数；未核查不计入占比；"
            "无已核查记录时如实显示「暂无」。",
            "漏报率只按未提醒抽查样本计算，样本量较小时仅供参考。",
        ],
    }
