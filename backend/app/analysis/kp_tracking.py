"""Cross-exam knowledge point catalog, confirmation & tracking engine (D7 / #23).

纯本地核算与标准知识点追踪引擎（绝不调用任何 AI / LLM / 外部网络服务，不自动创建待办或待复测任务）：
- 标准知识点目录：稳定编号（kp_code）、标准名称、学科域与消歧说明（支持同义词与重名异义）；
- 模型只提建议（confirm_state='suggested'），人工确认（confirm_state='confirmed'）后才参与统计；
- 每道计分项至多一个已确认主考点（primary）参与分数与满分汇总，辅助标签（secondary）仅检索不计分；
- 严格区分 7 种单元格状态：
  scored（实考得分）/ real_zero（真实零分）/ unknown_max（满分未知）/
  absent（缺考）/ unrecorded（未录）/ not_tested（未考查）/ unannotated（尚未标注）；
  标注不完整绝不直接判为未考查，未考查绝不记为 0，仅题号相同绝不跨卷关联；
- 跨场回看上次实际考查日期、间隔天数/场次、题型、考查动作、难度证据、题量、实得分、对应满分与有效人数；
  仅一次考查仅展示当次证据；不同要求仅并排对照不强算涨跌；缺口不连成连续趋势；
- 向 E3（#26）提供稳定目录及本卷已确认考点与题号。
"""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import date, datetime
from typing import Any, Optional, Sequence

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.analysis.validity import is_real_zero_score, sanitize_raw_score
from app.api import exam_events as events
from app.core.errors import InvalidScopeParam, ResourceOutOfScope
from app.db.workspace_models import (
    ScoreFact,
    TeachingClass,
    TeachingClassMember,
    WorkspaceExamEvent,
    WsKnowledgePoint,
    WsKnowledgePointAlias,
    WsKnowledgePointRevisionLog,
    WsPaperClassImport,
    WsPaperItemKpLink,
    WsPaperItemScore,
    WsPaperScoringItem,
    WsPaperStudentResponse,
    WsPaperVersion,
    WsStudentIdentity,
)

_FLOAT_TOL = 1e-6

# ── 状态词表（严格区分未考查、尚未标注、缺考、未录、真实零分、满分未知） ──
STATUS_SCORED = "scored"
STATUS_REAL_ZERO = "real_zero"
STATUS_UNKNOWN_MAX = "unknown_max"
STATUS_ABSENT = "absent"
STATUS_UNRECORDED = "unrecorded"
STATUS_NOT_TESTED = "not_tested"
STATUS_UNANNOTATED = "unannotated"

CELL_STATUS_LABELS = {
    STATUS_SCORED: "实考得分",
    STATUS_REAL_ZERO: "真实零分",
    STATUS_UNKNOWN_MAX: "满分未知",
    STATUS_ABSENT: "缺考",
    STATUS_UNRECORDED: "未录",
    STATUS_NOT_TESTED: "未考查",
    STATUS_UNANNOTATED: "尚未标注",
}

COMPARISON_SINGLE = "single_occurrence"
COMPARISON_COMPARABLE = "comparable"
COMPARISON_DIFFERENT_REQ = "different_requirement"
COMPARISON_INSUFFICIENT_SCORE = "insufficient_score_evidence"

COMPARISON_LABELS = {
    COMPARISON_SINGLE: "仅一次考查，展示当次题目与得分",
    COMPARISON_COMPARABLE: "要求可比，已对照上次实际考查",
    COMPARISON_DIFFERENT_REQ: "考查要求不同，仅并排对照",
    COMPARISON_INSUFFICIENT_SCORE: "缺少可比得分率，仅并排对照",
}

SUBJECT_CODE_PREFIX = {
    "物理": "PHY",
    "数学": "MTH",
    "语文": "CHN",
    "英语": "ENG",
    "化学": "CHM",
    "生物": "BIO",
    "历史": "HIS",
    "地理": "GEO",
    "政治": "POL",
    "道德与法治": "POL",
    "信息科技": "ICT",
}

DISCLAIMER_KP_TRACKING = (
    "仅基于经人工确认的标准主考点与核实计分记录回看历次考查情况；"
    "辅助标签仅用于检索不计入汇总，未考查与缺口不记零分、不自动生成待办或待复测任务。"
)


def _round4(v: Optional[float]) -> Optional[float]:
    if v is None:
        return None
    return round(float(v), 4)


def normalize_kp_text(text: str) -> str:
    """规范化知识点名称/别名：去首尾空白、折叠全角/半角空格并转小写。"""
    cleaned = str(text or "").replace("\u3000", " ").strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned.lower()


def _clean_text(value: Optional[str], field_label: str, max_len: int = 128) -> Optional[str]:
    if value is None:
        return None
    s = str(value).strip()
    if not s:
        return None
    if len(s) > max_len:
        raise InvalidScopeParam(f"{field_label}长度不能超过 {max_len} 个字符")
    return s


def _log_kp_revision(
    db: Session,
    subject: str,
    kp_id: Optional[int],
    action: str,
    actor_teacher_id: Optional[int],
    detail: dict[str, Any],
) -> None:
    db.add(
        WsKnowledgePointRevisionLog(
            subject=subject,
            kp_id=kp_id,
            action=action,
            actor_teacher_id=actor_teacher_id,
            detail_json=detail,
        )
    )


def _generate_kp_code(db: Session, subject: str) -> str:
    prefix = SUBJECT_CODE_PREFIX.get(subject, "GEN")
    existing_codes = {
        r[0]
        for r in db.query(WsKnowledgePoint.kp_code)
        .filter(WsKnowledgePoint.subject == subject)
        .all()
    }
    seq = len(existing_codes) + 1
    while True:
        candidate = f"KP-{prefix}-{seq:04d}"
        if candidate not in existing_codes:
            return candidate
        seq += 1


def _resolve_canonical_kp_id(kp_by_id: dict[int, WsKnowledgePoint], kp_id: int) -> int:
    """沿 merged_into_id 链解析至最终标准知识点 ID（含防环保护）。"""
    cur = kp_id
    visited: set[int] = set()
    while cur in kp_by_id and cur not in visited:
        visited.add(cur)
        kp = kp_by_id[cur]
        if kp.status == "merged" and kp.merged_into_id and kp.merged_into_id in kp_by_id:
            cur = kp.merged_into_id
        else:
            break
    return cur


def _load_paper_in_scope(db: Session, ctx: Any, paper_version_id: int) -> WsPaperVersion:
    pv = db.get(WsPaperVersion, paper_version_id)
    if (
        pv is None
        or pv.academic_year_id != ctx.academic_year_id
        or pv.subject != ctx.subject
    ):
        raise ResourceOutOfScope("试卷版本不存在或不属于当前学科工作台范围")
    return pv


def _load_kp_in_subject(db: Session, subject: str, kp_id: int) -> WsKnowledgePoint:
    kp = db.get(WsKnowledgePoint, kp_id)
    if kp is None or kp.subject != subject:
        raise ResourceOutOfScope("知识点不存在或不属于当前学科目录")
    return kp


def _serialize_kp(
    kp: WsKnowledgePoint,
    aliases: list[WsKnowledgePointAlias],
    merged_into_code: Optional[str] = None,
) -> dict[str, Any]:
    return {
        "id": kp.id,
        "subject": kp.subject,
        "kp_code": kp.kp_code,
        "canonical_name": kp.canonical_name,
        "domain": kp.domain,
        "disambiguation_note": kp.disambiguation_note,
        "status": kp.status,
        "merged_into_id": kp.merged_into_id,
        "merged_into_code": merged_into_code,
        "revision_no": kp.revision_no,
        "aliases": [
            {
                "id": a.id,
                "alias_text": a.alias_text,
                "source": a.source,
                "confirm_state": a.confirm_state,
            }
            for a in aliases
        ],
        "updated_at": kp.updated_at.isoformat() if kp.updated_at else None,
    }


# ─────────────────────────────────────────────────────────────
# 1. 标准知识点目录、别名、消歧与合并（可追溯）
# ─────────────────────────────────────────────────────────────


def list_catalog(
    db: Session,
    subject: str,
    include_merged: bool = False,
    q: Optional[str] = None,
) -> dict[str, Any]:
    query = db.query(WsKnowledgePoint).filter(WsKnowledgePoint.subject == subject)
    if not include_merged:
        query = query.filter(WsKnowledgePoint.status == "active")
    kps = query.order_by(WsKnowledgePoint.kp_code.asc(), WsKnowledgePoint.id.asc()).all()

    all_codes = {
        r[0]: r[1]
        for r in db.query(WsKnowledgePoint.id, WsKnowledgePoint.kp_code)
        .filter(WsKnowledgePoint.subject == subject)
        .all()
    }
    alias_rows = (
        db.query(WsKnowledgePointAlias)
        .filter(WsKnowledgePointAlias.subject == subject)
        .order_by(WsKnowledgePointAlias.id.asc())
        .all()
    )
    aliases_by_kp: dict[int, list[WsKnowledgePointAlias]] = defaultdict(list)
    for a in alias_rows:
        aliases_by_kp[a.kp_id].append(a)

    norm_q = normalize_kp_text(q) if q and q.strip() else None
    items = []
    for kp in kps:
        kp_aliases = aliases_by_kp.get(kp.id, [])
        if norm_q:
            haystacks = [
                normalize_kp_text(kp.kp_code),
                normalize_kp_text(kp.canonical_name),
                normalize_kp_text(kp.domain or ""),
                normalize_kp_text(kp.disambiguation_note or ""),
                *(a.normalized_alias for a in kp_aliases),
            ]
            if not any(norm_q in h for h in haystacks):
                continue
        items.append(
            _serialize_kp(
                kp,
                kp_aliases,
                merged_into_code=all_codes.get(kp.merged_into_id) if kp.merged_into_id else None,
            )
        )

    return {
        "subject": subject,
        "total": len(items),
        "items": items,
    }


def create_kp(
    db: Session,
    subject: str,
    actor_teacher_id: Optional[int],
    canonical_name: str,
    kp_code: Optional[str] = None,
    domain: Optional[str] = None,
    disambiguation_note: Optional[str] = None,
    aliases: Optional[list[str]] = None,
    allow_homonym: bool = False,
) -> dict[str, Any]:
    name = _clean_text(canonical_name, "标准知识点名称", 128)
    if not name:
        raise InvalidScopeParam("标准知识点名称不能为空")
    clean_domain = _clean_text(domain, "学科域/模块", 64)
    clean_note = _clean_text(disambiguation_note, "消歧说明", 512)
    clean_code = _clean_text(kp_code, "稳定编号", 64)

    # 重名检查：同名有效知识点存在时，须明确提供不同学科域/消歧说明或显式 allow_homonym
    norm_name = normalize_kp_text(name)
    same_name = [
        k
        for k in db.query(WsKnowledgePoint)
        .filter(WsKnowledgePoint.subject == subject, WsKnowledgePoint.status == "active")
        .all()
        if normalize_kp_text(k.canonical_name) == norm_name
    ]
    if same_name and not allow_homonym:
        # 若提供了明确的 domain 或 disambiguation_note 且不与现有同名完全重复，仍允许建重名异义
        has_distinct_scope = bool(clean_domain or clean_note) and all(
            (normalize_kp_text(k.domain or "") != normalize_kp_text(clean_domain or ""))
            or (
                clean_note
                and normalize_kp_text(k.disambiguation_note or "") != normalize_kp_text(clean_note)
            )
            for k in same_name
        )
        if not has_distinct_scope:
            raise InvalidScopeParam(
                f"已存在同名标准知识点「{name}」；若为重名异义，请填写不同的学科域/消歧说明并开启重名异义确认",
                details={
                    "existing_kps": [
                        {"id": k.id, "kp_code": k.kp_code, "domain": k.domain} for k in same_name
                    ]
                },
            )

    if clean_code:
        dup_code = (
            db.query(WsKnowledgePoint)
            .filter(WsKnowledgePoint.subject == subject, WsKnowledgePoint.kp_code == clean_code)
            .first()
        )
        if dup_code is not None:
            raise InvalidScopeParam(f"稳定编号「{clean_code}」已被占用")
    else:
        clean_code = _generate_kp_code(db, subject)

    kp = WsKnowledgePoint(
        subject=subject,
        kp_code=clean_code,
        canonical_name=name,
        domain=clean_domain,
        disambiguation_note=clean_note,
        status="active",
        revision_no=1,
        created_by=actor_teacher_id,
    )
    db.add(kp)
    db.flush()

    added_aliases: list[WsKnowledgePointAlias] = []
    seen_norm: set[str] = set()
    for raw_alias in aliases or []:
        a_text = _clean_text(raw_alias, "别名", 128)
        if not a_text:
            continue
        a_norm = normalize_kp_text(a_text)
        if a_norm in seen_norm or a_norm == norm_name:
            continue
        seen_norm.add(a_norm)
        alias_row = WsKnowledgePointAlias(
            kp_id=kp.id,
            subject=subject,
            alias_text=a_text,
            normalized_alias=a_norm,
            source="teacher",
            confirm_state="confirmed",
            created_by=actor_teacher_id,
        )
        db.add(alias_row)
        added_aliases.append(alias_row)

    _log_kp_revision(
        db,
        subject=subject,
        kp_id=kp.id,
        action="create",
        actor_teacher_id=actor_teacher_id,
        detail={
            "kp_code": kp.kp_code,
            "canonical_name": kp.canonical_name,
            "domain": kp.domain,
            "disambiguation_note": kp.disambiguation_note,
            "aliases": [a.alias_text for a in added_aliases],
        },
    )
    db.commit()
    db.refresh(kp)
    for a in added_aliases:
        db.refresh(a)
    return _serialize_kp(kp, added_aliases)


def update_kp(
    db: Session,
    subject: str,
    kp_id: int,
    actor_teacher_id: Optional[int],
    canonical_name: Optional[str] = None,
    domain: Optional[str] = None,
    disambiguation_note: Optional[str] = None,
    status: Optional[str] = None,
    reason: Optional[str] = None,
    fields_set: Optional[set[str]] = None,
) -> dict[str, Any]:
    kp = _load_kp_in_subject(db, subject, kp_id)
    if kp.status == "merged":
        raise InvalidScopeParam("已合并的知识点不可直接修改，请编辑合并后的目标标准知识点")

    fset = fields_set or set()
    before = {
        "canonical_name": kp.canonical_name,
        "domain": kp.domain,
        "disambiguation_note": kp.disambiguation_note,
        "status": kp.status,
    }
    changed = False
    action = "update"

    if "canonical_name" in fset or canonical_name is not None:
        new_name = _clean_text(canonical_name, "标准知识点名称", 128)
        if not new_name:
            raise InvalidScopeParam("标准知识点名称不能为空")
        if new_name != kp.canonical_name:
            kp.canonical_name = new_name
            changed = True
            action = "rename"

    if "domain" in fset:
        new_domain = _clean_text(domain, "学科域/模块", 64)
        if new_domain != kp.domain:
            kp.domain = new_domain
            changed = True

    if "disambiguation_note" in fset:
        new_note = _clean_text(disambiguation_note, "消歧说明", 512)
        if new_note != kp.disambiguation_note:
            kp.disambiguation_note = new_note
            changed = True

    if "status" in fset and status is not None:
        if status not in ("active", "archived"):
            raise InvalidScopeParam("状态仅支持 active 或 archived（合并请使用专用合并接口）")
        if status != kp.status:
            kp.status = status
            changed = True
            if status == "archived":
                action = "archive"

    if changed:
        kp.revision_no = (kp.revision_no or 1) + 1
        kp.updated_at = datetime.utcnow()
        _log_kp_revision(
            db,
            subject=subject,
            kp_id=kp.id,
            action=action,
            actor_teacher_id=actor_teacher_id,
            detail={
                "kp_code": kp.kp_code,
                "before": before,
                "after": {
                    "canonical_name": kp.canonical_name,
                    "domain": kp.domain,
                    "disambiguation_note": kp.disambiguation_note,
                    "status": kp.status,
                },
                "reason": _clean_text(reason, "修订原因", 256),
            },
        )
        db.commit()
        db.refresh(kp)

    aliases = (
        db.query(WsKnowledgePointAlias)
        .filter(WsKnowledgePointAlias.kp_id == kp.id)
        .order_by(WsKnowledgePointAlias.id.asc())
        .all()
    )
    return _serialize_kp(kp, aliases)


def add_alias(
    db: Session,
    subject: str,
    kp_id: int,
    actor_teacher_id: Optional[int],
    alias_text: str,
    source: str = "teacher",
    confirm_state: Optional[str] = None,
) -> dict[str, Any]:
    kp = _load_kp_in_subject(db, subject, kp_id)
    if kp.status != "active":
        raise InvalidScopeParam("仅可为启用中的标准知识点添加别名")
    clean_alias = _clean_text(alias_text, "别名", 128)
    if not clean_alias:
        raise InvalidScopeParam("别名不能为空")
    if source not in ("teacher", "model_suggested"):
        raise InvalidScopeParam("别名来源仅支持 teacher 或 model_suggested")

    # 模型只能提建议，不能自动确认
    effective_state = "suggested" if source == "model_suggested" else (confirm_state or "confirmed")
    if effective_state not in ("suggested", "confirmed"):
        raise InvalidScopeParam("确认状态仅支持 suggested 或 confirmed")

    norm_alias = normalize_kp_text(clean_alias)
    existing = (
        db.query(WsKnowledgePointAlias)
        .filter(
            WsKnowledgePointAlias.kp_id == kp.id,
            WsKnowledgePointAlias.normalized_alias == norm_alias,
        )
        .first()
    )
    if existing is not None:
        raise InvalidScopeParam(f"该知识点已存在别名「{clean_alias}」")

    row = WsKnowledgePointAlias(
        kp_id=kp.id,
        subject=subject,
        alias_text=clean_alias,
        normalized_alias=norm_alias,
        source=source,
        confirm_state=effective_state,
        created_by=actor_teacher_id,
    )
    db.add(row)
    db.flush()
    _log_kp_revision(
        db,
        subject=subject,
        kp_id=kp.id,
        action="add_alias",
        actor_teacher_id=actor_teacher_id,
        detail={
            "alias_id": row.id,
            "alias_text": row.alias_text,
            "source": row.source,
            "confirm_state": row.confirm_state,
        },
    )
    db.commit()
    db.refresh(row)
    return {
        "id": row.id,
        "kp_id": row.kp_id,
        "alias_text": row.alias_text,
        "source": row.source,
        "confirm_state": row.confirm_state,
    }


def confirm_alias(
    db: Session,
    subject: str,
    kp_id: int,
    alias_id: int,
    actor_teacher_id: Optional[int],
) -> dict[str, Any]:
    _load_kp_in_subject(db, subject, kp_id)
    row = db.get(WsKnowledgePointAlias, alias_id)
    if row is None or row.kp_id != kp_id or row.subject != subject:
        raise ResourceOutOfScope("别名记录不存在")
    row.confirm_state = "confirmed"
    _log_kp_revision(
        db,
        subject=subject,
        kp_id=kp_id,
        action="confirm_alias",
        actor_teacher_id=actor_teacher_id,
        detail={"alias_id": row.id, "alias_text": row.alias_text},
    )
    db.commit()
    return {
        "id": row.id,
        "kp_id": row.kp_id,
        "alias_text": row.alias_text,
        "source": row.source,
        "confirm_state": row.confirm_state,
    }


def remove_alias(
    db: Session,
    subject: str,
    kp_id: int,
    alias_id: int,
    actor_teacher_id: Optional[int],
) -> dict[str, Any]:
    _load_kp_in_subject(db, subject, kp_id)
    row = db.get(WsKnowledgePointAlias, alias_id)
    if row is None or row.kp_id != kp_id or row.subject != subject:
        raise ResourceOutOfScope("别名记录不存在")
    alias_text = row.alias_text
    db.delete(row)
    _log_kp_revision(
        db,
        subject=subject,
        kp_id=kp_id,
        action="remove_alias",
        actor_teacher_id=actor_teacher_id,
        detail={"alias_id": alias_id, "alias_text": alias_text},
    )
    db.commit()
    return {"ok": True, "removed_alias_id": alias_id}


def merge_kp(
    db: Session,
    subject: str,
    source_kp_id: int,
    target_kp_id: int,
    actor_teacher_id: Optional[int],
    reason: Optional[str] = None,
) -> dict[str, Any]:
    if source_kp_id == target_kp_id:
        raise InvalidScopeParam("源知识点与目标知识点不能相同")
    source = _load_kp_in_subject(db, subject, source_kp_id)
    target = _load_kp_in_subject(db, subject, target_kp_id)
    if source.status != "active":
        raise InvalidScopeParam("源知识点不是启用状态，无法合并")
    if target.status != "active":
        raise InvalidScopeParam("目标知识点不是启用状态，无法合并")

    # 1. 保留源标准名与已确认别名为目标别名（避免同义词检索断裂）
    target_norm_names = {normalize_kp_text(target.canonical_name)}
    for a in db.query(WsKnowledgePointAlias).filter(WsKnowledgePointAlias.kp_id == target.id).all():
        target_norm_names.add(a.normalized_alias)

    migrated_aliases: list[str] = []
    source_aliases = (
        db.query(WsKnowledgePointAlias).filter(WsKnowledgePointAlias.kp_id == source.id).all()
    )
    candidates = [(source.canonical_name, "confirmed")] + [
        (a.alias_text, a.confirm_state) for a in source_aliases
    ]
    for a_text, a_state in candidates:
        a_norm = normalize_kp_text(a_text)
        if a_norm in target_norm_names:
            continue
        target_norm_names.add(a_norm)
        db.add(
            WsKnowledgePointAlias(
                kp_id=target.id,
                subject=subject,
                alias_text=a_text,
                normalized_alias=a_norm,
                source="merge",
                confirm_state=a_state,
                created_by=actor_teacher_id,
            )
        )
        migrated_aliases.append(a_text)

    # 2. 迁移试卷题目关联（若目标已在同一计分项+角色存在关联，优先保留 confirmed）
    source_links = (
        db.query(WsPaperItemKpLink).filter(WsPaperItemKpLink.kp_id == source.id).all()
    )
    migrated_link_items: list[int] = []
    for link in source_links:
        migrated_link_items.append(link.scoring_item_id)
        conflict = (
            db.query(WsPaperItemKpLink)
            .filter(
                WsPaperItemKpLink.scoring_item_id == link.scoring_item_id,
                WsPaperItemKpLink.kp_id == target.id,
                WsPaperItemKpLink.role == link.role,
            )
            .first()
        )
        if conflict is not None:
            if link.confirm_state == "confirmed" and conflict.confirm_state != "confirmed":
                conflict.confirm_state = "confirmed"
                conflict.confirmed_by = link.confirmed_by
                conflict.confirmed_at = link.confirmed_at
                conflict.source = link.source
                conflict.raw_label = link.raw_label
                conflict.cognitive_action = link.cognitive_action
                conflict.difficulty_evidence = link.difficulty_evidence
                conflict.updated_at = datetime.utcnow()
            elif link.confirm_state == "confirmed" and conflict.confirm_state == "confirmed":
                if not conflict.cognitive_action and link.cognitive_action:
                    conflict.cognitive_action = link.cognitive_action
                if not conflict.difficulty_evidence and link.difficulty_evidence:
                    conflict.difficulty_evidence = link.difficulty_evidence
                if not conflict.raw_label and link.raw_label:
                    conflict.raw_label = link.raw_label
                conflict.updated_at = datetime.utcnow()
            db.delete(link)
        else:
            # 若同题已有其他 confirmed primary（目标或其他），避免重复主考点
            if link.role == "primary" and link.confirm_state == "confirmed":
                other_primary = (
                    db.query(WsPaperItemKpLink)
                    .filter(
                        WsPaperItemKpLink.scoring_item_id == link.scoring_item_id,
                        WsPaperItemKpLink.role == "primary",
                        WsPaperItemKpLink.confirm_state == "confirmed",
                        WsPaperItemKpLink.id != link.id,
                    )
                    .first()
                )
                if other_primary is not None:
                    db.delete(link)
                    continue
            link.kp_id = target.id
            link.updated_at = datetime.utcnow()

    # 3. 标记源知识点已合并，保留稳定编号与指向（可追溯）
    source.status = "merged"
    source.merged_into_id = target.id
    source.revision_no = (source.revision_no or 1) + 1
    source.updated_at = datetime.utcnow()
    target.revision_no = (target.revision_no or 1) + 1
    target.updated_at = datetime.utcnow()

    detail = {
        "source_kp_id": source.id,
        "source_kp_code": source.kp_code,
        "source_canonical_name": source.canonical_name,
        "target_kp_id": target.id,
        "target_kp_code": target.kp_code,
        "target_canonical_name": target.canonical_name,
        "migrated_aliases": migrated_aliases,
        "affected_scoring_item_ids": sorted(set(migrated_link_items)),
        "reason": _clean_text(reason, "合并原因", 256),
    }
    _log_kp_revision(db, subject, source.id, "merge", actor_teacher_id, detail)
    _log_kp_revision(db, subject, target.id, "merge", actor_teacher_id, detail)

    db.commit()
    db.refresh(target)
    target_aliases = (
        db.query(WsKnowledgePointAlias)
        .filter(WsKnowledgePointAlias.kp_id == target.id)
        .order_by(WsKnowledgePointAlias.id.asc())
        .all()
    )
    return {
        "merged": True,
        "source_kp_id": source.id,
        "source_kp_code": source.kp_code,
        "target": _serialize_kp(target, target_aliases),
        "migrated_aliases": migrated_aliases,
        "affected_item_count": len(set(migrated_link_items)),
    }


def list_kp_revisions(db: Session, subject: str, kp_id: int) -> dict[str, Any]:
    kp = _load_kp_in_subject(db, subject, kp_id)
    logs = (
        db.query(WsKnowledgePointRevisionLog)
        .filter(
            WsKnowledgePointRevisionLog.subject == subject,
            WsKnowledgePointRevisionLog.kp_id == kp.id,
        )
        .order_by(WsKnowledgePointRevisionLog.id.desc())
        .all()
    )
    return {
        "kp_id": kp.id,
        "kp_code": kp.kp_code,
        "canonical_name": kp.canonical_name,
        "revisions": [
            {
                "id": log.id,
                "action": log.action,
                "actor_teacher_id": log.actor_teacher_id,
                "detail": log.detail_json or {},
                "created_at": log.created_at.isoformat() if log.created_at else None,
            }
            for log in logs
        ],
    }


def resolve_kp_text(db: Session, subject: str, raw_text: str) -> dict[str, Any]:
    """把原始知识点文本解析为标准知识点候选（仅参考已确认别名，重名异义返回 ambiguous）。"""
    clean = _clean_text(raw_text, "知识点文本", 128)
    if not clean:
        return {"raw_text": raw_text, "match_status": "unmatched", "candidates": []}

    norm = normalize_kp_text(clean)
    active_kps = (
        db.query(WsKnowledgePoint)
        .filter(WsKnowledgePoint.subject == subject, WsKnowledgePoint.status == "active")
        .order_by(WsKnowledgePoint.kp_code.asc())
        .all()
    )
    kp_by_id = {k.id: k for k in active_kps}

    # 1. 稳定编号精确命中（唯一）
    code_hits = [k for k in active_kps if normalize_kp_text(k.kp_code) == norm]
    if len(code_hits) == 1:
        k = code_hits[0]
        return {
            "raw_text": clean,
            "match_status": "exact_code",
            "candidates": [
                {
                    "kp_id": k.id,
                    "kp_code": k.kp_code,
                    "canonical_name": k.canonical_name,
                    "domain": k.domain,
                    "disambiguation_note": k.disambiguation_note,
                    "matched_by": "kp_code",
                }
            ],
        }

    # 2. 标准名 + 已确认别名匹配（支持检测重名异义！）
    matched: dict[int, str] = {}
    for k in active_kps:
        if normalize_kp_text(k.canonical_name) == norm:
            matched[k.id] = "canonical_name"

    confirmed_aliases = (
        db.query(WsKnowledgePointAlias)
        .filter(
            WsKnowledgePointAlias.subject == subject,
            WsKnowledgePointAlias.normalized_alias == norm,
            WsKnowledgePointAlias.confirm_state == "confirmed",
        )
        .all()
    )
    for a in confirmed_aliases:
        if a.kp_id in kp_by_id and a.kp_id not in matched:
            matched[a.kp_id] = f"alias:{a.alias_text}"

    candidates = [
        {
            "kp_id": kp_by_id[kid].id,
            "kp_code": kp_by_id[kid].kp_code,
            "canonical_name": kp_by_id[kid].canonical_name,
            "domain": kp_by_id[kid].domain,
            "disambiguation_note": kp_by_id[kid].disambiguation_note,
            "matched_by": matched_by,
        }
        for kid, matched_by in matched.items()
    ]

    if len(candidates) == 0:
        return {"raw_text": clean, "match_status": "unmatched", "candidates": []}
    if len(candidates) > 1:
        return {"raw_text": clean, "match_status": "ambiguous", "candidates": candidates}
    only = candidates[0]
    status = "exact_name" if only["matched_by"] == "canonical_name" else "alias"
    return {"raw_text": clean, "match_status": status, "candidates": candidates}


# ─────────────────────────────────────────────────────────────
# 2. 试卷计分项 ↔ 标准知识点绑定与人工确认（模型仅建议）
# ─────────────────────────────────────────────────────────────


def get_paper_kp_links(db: Session, ctx: Any, paper_version_id: int) -> dict[str, Any]:
    pv = _load_paper_in_scope(db, ctx, paper_version_id)
    items = (
        db.query(WsPaperScoringItem)
        .filter(WsPaperScoringItem.paper_version_id == pv.id)
        .order_by(WsPaperScoringItem.sort_order.asc(), WsPaperScoringItem.id.asc())
        .all()
    )
    links = (
        db.query(WsPaperItemKpLink)
        .filter(WsPaperItemKpLink.paper_version_id == pv.id)
        .order_by(WsPaperItemKpLink.id.asc())
        .all()
    )
    all_kps = {
        k.id: k
        for k in db.query(WsKnowledgePoint)
        .filter(WsKnowledgePoint.subject == ctx.subject)
        .all()
    }
    links_by_item: dict[int, list[WsPaperItemKpLink]] = defaultdict(list)
    for lk in links:
        links_by_item[lk.scoring_item_id].append(lk)

    out_items = []
    confirmed_primary_count = 0
    non_excluded_count = 0
    for it in items:
        is_excluded = (it.scoring_mode or "regular") == "excluded"
        if not is_excluded:
            non_excluded_count += 1
        it_links = links_by_item.get(it.id, [])
        confirmed_primary = None
        suggested_primaries = []
        confirmed_secondaries = []
        suggested_secondaries = []
        for lk in it_links:
            canon_id = _resolve_canonical_kp_id(all_kps, lk.kp_id)
            kp_obj = all_kps.get(canon_id)
            if kp_obj is None:
                continue
            entry = {
                "link_id": lk.id,
                "kp_id": kp_obj.id,
                "kp_code": kp_obj.kp_code,
                "canonical_name": kp_obj.canonical_name,
                "domain": kp_obj.domain,
                "role": lk.role,
                "confirm_state": lk.confirm_state,
                "source": lk.source,
                "raw_label": lk.raw_label,
                "cognitive_action": lk.cognitive_action,
                "difficulty_evidence": lk.difficulty_evidence,
            }
            if lk.role == "primary":
                if lk.confirm_state == "confirmed":
                    confirmed_primary = entry
                else:
                    suggested_primaries.append(entry)
            else:
                if lk.confirm_state == "confirmed":
                    confirmed_secondaries.append(entry)
                else:
                    suggested_secondaries.append(entry)

        if not is_excluded and confirmed_primary is not None:
            confirmed_primary_count += 1

        # 基于 D3 原文本提供解析提示（绝不自动确认）
        d3_resolution = resolve_kp_text(db, ctx.subject, it.primary_kp) if it.primary_kp else None

        out_items.append(
            {
                "scoring_item_id": it.id,
                "item_id": it.item_id,
                "source_label": it.source_label,
                "question_no": it.question_no,
                "sub_no": it.sub_no,
                "paper_path": it.paper_path,
                "question_type": it.question_type,
                "scoring_mode": it.scoring_mode or "regular",
                "max_points": it.max_points,
                "max_points_source": it.max_points_source,
                "review_status": it.review_status,
                "d3_primary_kp": it.primary_kp,
                "d3_secondary_kps": it.secondary_kps or [],
                "d3_resolution_hint": d3_resolution,
                "confirmed_primary": confirmed_primary,
                "suggested_primaries": suggested_primaries,
                "confirmed_secondaries": confirmed_secondaries,
                "suggested_secondaries": suggested_secondaries,
            }
        )

    annotation_complete = non_excluded_count > 0 and confirmed_primary_count == non_excluded_count
    return {
        "paper_version_id": pv.id,
        "exam_name": pv.exam_name,
        "exam_date": pv.exam_date.isoformat() if pv.exam_date else None,
        "paper_variant": pv.paper_variant,
        "subject": pv.subject,
        "annotation_complete": annotation_complete,
        "confirmed_primary_count": confirmed_primary_count,
        "non_excluded_item_count": non_excluded_count,
        "items": out_items,
    }


def suggest_paper_item_kps(
    db: Session,
    ctx: Any,
    paper_version_id: int,
    actor_teacher_id: Optional[int],
    suggestions: list[dict[str, Any]],
) -> dict[str, Any]:
    """写入模型/系统建议的考点关联（一律 confirm_state='suggested'，绝不自动确认）。"""
    pv = _load_paper_in_scope(db, ctx, paper_version_id)
    items_by_id = {
        it.id: it
        for it in db.query(WsPaperScoringItem)
        .filter(WsPaperScoringItem.paper_version_id == pv.id)
        .all()
    }
    items_by_key = {it.item_id: it for it in items_by_id.values()}

    created = 0
    skipped = 0
    for s in suggestions:
        it = items_by_id.get(s.get("scoring_item_id")) or items_by_key.get(s.get("item_id"))
        if it is None:
            skipped += 1
            continue
        kp_id = s.get("kp_id")
        kp = _load_kp_in_subject(db, ctx.subject, int(kp_id))
        if kp.status == "merged" and kp.merged_into_id:
            kp = _load_kp_in_subject(db, ctx.subject, kp.merged_into_id)
        if kp.status != "active":
            skipped += 1
            continue

        role = s.get("role", "primary")
        if role not in ("primary", "secondary"):
            raise InvalidScopeParam("role 必须是 primary 或 secondary")

        existing = (
            db.query(WsPaperItemKpLink)
            .filter(
                WsPaperItemKpLink.scoring_item_id == it.id,
                WsPaperItemKpLink.kp_id == kp.id,
                WsPaperItemKpLink.role == role,
            )
            .first()
        )
        if existing is not None:
            # 绝不降级或覆盖已人工确认的记录
            skipped += 1
            continue

        db.add(
            WsPaperItemKpLink(
                paper_version_id=pv.id,
                scoring_item_id=it.id,
                kp_id=kp.id,
                role=role,
                confirm_state="suggested",
                source=s.get("source") or "model",
                raw_label=_clean_text(s.get("raw_label"), "原始建议文本", 128),
                cognitive_action=_clean_text(s.get("cognitive_action"), "考查动作", 64),
                difficulty_evidence=_clean_text(s.get("difficulty_evidence"), "难度证据", 512),
            )
        )
        created += 1

    if created > 0:
        _log_kp_revision(
            db,
            subject=ctx.subject,
            kp_id=None,
            action="suggest_item_kp",
            actor_teacher_id=actor_teacher_id,
            detail={"paper_version_id": pv.id, "created": created, "skipped": skipped},
        )
        db.commit()

    return {"paper_version_id": pv.id, "suggested_created": created, "skipped": skipped}


def confirm_paper_item_kps(
    db: Session,
    ctx: Any,
    paper_version_id: int,
    actor_teacher_id: Optional[int],
    entries: list[dict[str, Any]],
) -> dict[str, Any]:
    """教师人工确认试卷计分项的标准主考点与辅助标签。

    硬约束：
    - 每道计分项至多保留一个 confirmed primary；重新确认新主考点时替换旧主考点并写审计日志；
    - 辅助标签（secondary）去重且不能与主考点重复，仅检索不参与汇总；
    - 仅接受当前学科下 active（或已合并自动解析至目标）的标准知识点。
    """
    pv = _load_paper_in_scope(db, ctx, paper_version_id)
    items_by_id = {
        it.id: it
        for it in db.query(WsPaperScoringItem)
        .filter(WsPaperScoringItem.paper_version_id == pv.id)
        .all()
    }
    items_by_key = {it.item_id: it for it in items_by_id.values()}
    all_kps = {
        k.id: k
        for k in db.query(WsKnowledgePoint)
        .filter(WsKnowledgePoint.subject == ctx.subject)
        .all()
    }

    now = datetime.utcnow()
    confirmed_items = 0
    for entry in entries:
        it = items_by_id.get(entry.get("scoring_item_id")) or items_by_key.get(entry.get("item_id"))
        if it is None:
            raise ResourceOutOfScope(
                f"计分项不存在于本卷：{entry.get('scoring_item_id') or entry.get('item_id')}"
            )

        clear_primary = bool(entry.get("clear_primary"))
        primary_kp_id = entry.get("primary_kp_id")
        secondary_kp_ids = entry.get("secondary_kp_ids")
        cognitive_action = entry.get("cognitive_action")
        difficulty_evidence = entry.get("difficulty_evidence")
        has_cog = "cognitive_action" in entry
        has_diff = "difficulty_evidence" in entry

        clean_cog = _clean_text(cognitive_action, "考查动作", 64) if has_cog else None
        clean_diff = _clean_text(difficulty_evidence, "难度证据", 512) if has_diff else None

        resolved_primary_id: Optional[int] = None
        if clear_primary:
            old_primaries = (
                db.query(WsPaperItemKpLink)
                .filter(
                    WsPaperItemKpLink.scoring_item_id == it.id,
                    WsPaperItemKpLink.role == "primary",
                )
                .all()
            )
            for lk in old_primaries:
                db.delete(lk)
        elif primary_kp_id is not None:
            raw_pid = int(primary_kp_id)
            if raw_pid not in all_kps:
                raise ResourceOutOfScope(f"主考点 ID={raw_pid} 不属于当前学科目录")
            canon_pid = _resolve_canonical_kp_id(all_kps, raw_pid)
            target_kp = all_kps[canon_pid]
            if target_kp.status != "active":
                raise InvalidScopeParam(f"标准知识点「{target_kp.canonical_name}」未启用，不能绑定")
            resolved_primary_id = target_kp.id

            # 移除该题所有其他 primary 关联，确保每项至多一个主考点
            existing_primaries = (
                db.query(WsPaperItemKpLink)
                .filter(
                    WsPaperItemKpLink.scoring_item_id == it.id,
                    WsPaperItemKpLink.role == "primary",
                )
                .all()
            )
            matched_link = None
            for lk in existing_primaries:
                if lk.kp_id == resolved_primary_id:
                    matched_link = lk
                else:
                    db.delete(lk)
            db.flush()

            if matched_link is not None:
                matched_link.confirm_state = "confirmed"
                matched_link.source = "teacher"
                matched_link.confirmed_by = actor_teacher_id
                matched_link.confirmed_at = now
                matched_link.updated_at = now
                if has_cog:
                    matched_link.cognitive_action = clean_cog
                if has_diff:
                    matched_link.difficulty_evidence = clean_diff
            else:
                db.add(
                    WsPaperItemKpLink(
                        paper_version_id=pv.id,
                        scoring_item_id=it.id,
                        kp_id=resolved_primary_id,
                        role="primary",
                        confirm_state="confirmed",
                        source="teacher",
                        raw_label=it.primary_kp,
                        cognitive_action=clean_cog,
                        difficulty_evidence=clean_diff,
                        confirmed_by=actor_teacher_id,
                        confirmed_at=now,
                    )
                )

            # 同步 D3 展示字段 primary_kp（便于核对页可见）
            it.primary_kp = target_kp.canonical_name
        else:
            # 未传 primary_kp_id 但更新了考查动作/难度证据时，更新已有 confirmed primary
            if has_cog or has_diff:
                existing_cp = (
                    db.query(WsPaperItemKpLink)
                    .filter(
                        WsPaperItemKpLink.scoring_item_id == it.id,
                        WsPaperItemKpLink.role == "primary",
                        WsPaperItemKpLink.confirm_state == "confirmed",
                    )
                    .first()
                )
                if existing_cp is not None:
                    resolved_primary_id = existing_cp.kp_id
                    if has_cog:
                        existing_cp.cognitive_action = clean_cog
                    if has_diff:
                        existing_cp.difficulty_evidence = clean_diff
                    existing_cp.updated_at = now

        if secondary_kp_ids is not None:
            # 替换已确认的辅助标签集合（辅助标签绝不参与计分汇总）
            sec_ids: list[int] = []
            for raw_sid in secondary_kp_ids:
                sid = int(raw_sid)
                if sid not in all_kps:
                    raise ResourceOutOfScope(f"辅助知识点 ID={sid} 不属于当前学科目录")
                canon_sid = _resolve_canonical_kp_id(all_kps, sid)
                if all_kps[canon_sid].status != "active":
                    raise InvalidScopeParam("未启用的标准知识点不能设为辅助标签")
                if canon_sid == resolved_primary_id:
                    continue
                if canon_sid not in sec_ids:
                    sec_ids.append(canon_sid)

            old_secs = (
                db.query(WsPaperItemKpLink)
                .filter(
                    WsPaperItemKpLink.scoring_item_id == it.id,
                    WsPaperItemKpLink.role == "secondary",
                )
                .all()
            )
            old_by_kp = {lk.kp_id: lk for lk in old_secs}
            for old_kp_id, lk in old_by_kp.items():
                if old_kp_id not in sec_ids:
                    db.delete(lk)
            db.flush()

            sec_names: list[str] = []
            for sid in sec_ids:
                sec_names.append(all_kps[sid].canonical_name)
                if sid in old_by_kp:
                    lk = old_by_kp[sid]
                    lk.confirm_state = "confirmed"
                    lk.source = "teacher"
                    lk.confirmed_by = actor_teacher_id
                    lk.confirmed_at = now
                    lk.updated_at = now
                else:
                    db.add(
                        WsPaperItemKpLink(
                            paper_version_id=pv.id,
                            scoring_item_id=it.id,
                            kp_id=sid,
                            role="secondary",
                            confirm_state="confirmed",
                            source="teacher",
                            confirmed_by=actor_teacher_id,
                            confirmed_at=now,
                        )
                    )
            it.secondary_kps = sec_names or None

        _log_kp_revision(
            db,
            subject=ctx.subject,
            kp_id=resolved_primary_id,
            action="confirm_item_kp",
            actor_teacher_id=actor_teacher_id,
            detail={
                "paper_version_id": pv.id,
                "scoring_item_id": it.id,
                "item_id": it.item_id,
                "primary_kp_id": resolved_primary_id,
                "secondary_kp_ids": secondary_kp_ids,
                "cognitive_action": clean_cog if has_cog else None,
                "difficulty_evidence": clean_diff if has_diff else None,
            },
        )
        confirmed_items += 1

    db.commit()
    return {
        "paper_version_id": pv.id,
        "confirmed_items": confirmed_items,
        "paper_links": get_paper_kp_links(db, ctx, pv.id),
    }


def get_confirmed_paper_kp_catalog(
    db: Session,
    ctx: Any,
    paper_version_id: int,
) -> dict[str, Any]:
    """E3 (#26) 交接接口：返回当前学科稳定标准目录及本卷已确认的考点与题号。"""
    pv = _load_paper_in_scope(db, ctx, paper_version_id)
    catalog = list_catalog(db, ctx.subject, include_merged=False)

    items = (
        db.query(WsPaperScoringItem)
        .filter(WsPaperScoringItem.paper_version_id == pv.id)
        .order_by(WsPaperScoringItem.sort_order.asc(), WsPaperScoringItem.id.asc())
        .all()
    )
    items_by_id = {it.id: it for it in items}
    all_kps = {
        k.id: k
        for k in db.query(WsKnowledgePoint)
        .filter(WsKnowledgePoint.subject == ctx.subject)
        .all()
    }
    confirmed_links = (
        db.query(WsPaperItemKpLink)
        .filter(
            WsPaperItemKpLink.paper_version_id == pv.id,
            WsPaperItemKpLink.confirm_state == "confirmed",
        )
        .order_by(WsPaperItemKpLink.id.asc())
        .all()
    )

    confirmed_items = []
    by_kp: dict[int, dict[str, Any]] = {}
    for lk in confirmed_links:
        it = items_by_id.get(lk.scoring_item_id)
        if it is None:
            continue
        canon_id = _resolve_canonical_kp_id(all_kps, lk.kp_id)
        kp = all_kps.get(canon_id)
        if kp is None or kp.status != "active":
            continue
        q_label = it.question_no or it.source_label
        if it.sub_no:
            q_label = f"{q_label}({it.sub_no})"
        confirmed_items.append(
            {
                "scoring_item_id": it.id,
                "item_id": it.item_id,
                "question_no": it.question_no,
                "sub_no": it.sub_no,
                "question_label": q_label,
                "source_label": it.source_label,
                "kp_id": kp.id,
                "kp_code": kp.kp_code,
                "canonical_name": kp.canonical_name,
                "domain": kp.domain,
                "role": lk.role,
            }
        )
        if kp.id not in by_kp:
            by_kp[kp.id] = {
                "kp_id": kp.id,
                "kp_code": kp.kp_code,
                "canonical_name": kp.canonical_name,
                "domain": kp.domain,
                "primary_questions": [],
                "secondary_questions": [],
            }
        bucket = "primary_questions" if lk.role == "primary" else "secondary_questions"
        if q_label not in by_kp[kp.id][bucket]:
            by_kp[kp.id][bucket].append(q_label)

    return {
        "paper_version_id": pv.id,
        "exam_name": pv.exam_name,
        "exam_date": pv.exam_date.isoformat() if pv.exam_date else None,
        "paper_variant": pv.paper_variant,
        "subject": pv.subject,
        "catalog": catalog["items"],
        "confirmed_kps": list(by_kp.values()),
        "confirmed_item_links": confirmed_items,
    }


# ─────────────────────────────────────────────────────────────
# 3. 跨考试知识点追踪矩阵 & 原卷/上次可比证据下钻
# ─────────────────────────────────────────────────────────────


def _is_item_max_confirmed(item: WsPaperScoringItem) -> bool:
    return (
        item.review_status == "confirmed"
        and item.max_points is not None
        and float(item.max_points) > 0.0
        and (item.max_points_source or "unknown") != "unknown"
    )


def _selected_class_ids(ctx: Any, teaching_class_id: Optional[int]) -> list[int]:
    allowed = list(getattr(ctx, "class_ids", None) or [])
    if teaching_class_id is None:
        return allowed
    if teaching_class_id not in allowed:
        raise ResourceOutOfScope("教学班不属于当前工作台范围")
    return [teaching_class_id]


def _roster_identities_for_classes(
    db: Session,
    class_ids: Sequence[int],
    as_of: Optional[date] = None,
) -> dict[int, WsStudentIdentity]:
    if not class_ids:
        return {}
    q = db.query(TeachingClassMember.identity_id).filter(
        TeachingClassMember.teaching_class_id.in_(list(class_ids))
    )
    if as_of is not None:
        q = q.filter(
            TeachingClassMember.valid_from <= as_of,
            or_(TeachingClassMember.valid_to.is_(None), TeachingClassMember.valid_to >= as_of),
        )
    ids = {r[0] for r in q.all()}
    if not ids:
        # 回退到不限日期的名册（与导入期名册兼容）
        ids = {
            r[0]
            for r in db.query(TeachingClassMember.identity_id)
            .filter(TeachingClassMember.teaching_class_id.in_(list(class_ids)))
            .all()
        }
    if not ids:
        return {}
    rows = db.query(WsStudentIdentity).filter(WsStudentIdentity.id.in_(list(ids))).all()
    return {r.id: r for r in rows}


def _legacy_exam_key(
    exam_name: str,
    exam_date: Optional[date],
    source_exam_date: Optional[str] = None,
) -> tuple[str, str]:
    date_part = exam_date.isoformat() if exam_date is not None else (source_exam_date or "").strip()
    return (exam_name, date_part)


def _score_fact_absent_ids(
    db: Session,
    academic_year_id: int,
    subject: str,
    class_ids: Sequence[int],
    exam_event_id: Optional[int],
    exam_name: str,
    exam_date: Optional[date] = None,
) -> set[int]:
    if not class_ids:
        return set()
    q = db.query(ScoreFact.identity_id).filter(
        ScoreFact.data_domain == "teaching",
        ScoreFact.academic_year_id == academic_year_id,
        ScoreFact.subject == subject,
        ScoreFact.total_type.is_(None),
        ScoreFact.class_ref_id.in_(list(class_ids)),
        ScoreFact.score.is_(None),
    )
    if exam_event_id is not None:
        q = q.filter(ScoreFact.exam_event_id.in_(events.event_ids(db, exam_event_id)))
    else:
        q = q.filter(
            ScoreFact.exam_event_id.is_(None),
            ScoreFact.exam_name == exam_name,
        )
        if exam_date is not None:
            q = q.filter(ScoreFact.exam_date == exam_date)
        else:
            q = q.filter(ScoreFact.exam_date.is_(None))
    return {r[0] for r in q.all()}


def _build_exam_timeline(
    db: Session,
    ctx: Any,
    class_ids: Sequence[int],
) -> list[dict[str, Any]]:
    """按日期构建当前学年+学科的全部考试列（含尚未建卷/尚未标注的考试，合并事件与同名旧考试分别去重）。"""
    pvs = (
        db.query(WsPaperVersion)
        .filter(
            WsPaperVersion.academic_year_id == ctx.academic_year_id,
            WsPaperVersion.subject == ctx.subject,
            WsPaperVersion.status != "archived",
        )
        .all()
    )
    covered_event_ids = {
        events.canonical_id(db, pv.exam_event_id)
        for pv in pvs
        if pv.exam_event_id is not None
    }
    covered_legacy_keys = {
        _legacy_exam_key(pv.exam_name, pv.exam_date)
        for pv in pvs
        if pv.exam_event_id is None
    }
    # 亦纳入挂有事件但可能与无事件旧记录同日同名的试卷键，避免同场重复列
    covered_legacy_keys.update(
        _legacy_exam_key(pv.exam_name, pv.exam_date)
        for pv in pvs
    )

    columns: list[dict[str, Any]] = []
    for pv in pvs:
        label = pv.exam_name
        if pv.paper_variant and pv.paper_variant != "main":
            label = f"{pv.exam_name}（{pv.paper_variant}卷）"
        columns.append(
            {
                "col_key": f"pv:{pv.id}",
                "paper_version_id": pv.id,
                "exam_event_id": pv.exam_event_id,
                "exam_name": pv.exam_name,
                "exam_label": label,
                "paper_variant": pv.paper_variant,
                "exam_date": pv.exam_date,
                "paper_version": pv,
            }
        )

    # 补充尚无试卷版本的考试事件（归为 unannotated，绝不判未考查；合并事件按根事件去重，旧记录按名称+日期去重）
    if class_ids:
        sf_rows = (
            db.query(
                ScoreFact.exam_event_id,
                ScoreFact.exam_name,
                ScoreFact.exam_date,
                ScoreFact.source_exam_date,
            )
            .filter(
                ScoreFact.data_domain == "teaching",
                ScoreFact.academic_year_id == ctx.academic_year_id,
                ScoreFact.subject == ctx.subject,
                ScoreFact.total_type.is_(None),
                ScoreFact.class_ref_id.in_(list(class_ids)),
            )
            .distinct()
            .all()
        )
        seen_unpapered: set[tuple[str, ...]] = set()
        for ev_id, ev_name, ev_date, src_date in sf_rows:
            if ev_id is not None:
                canon_ev_id = events.canonical_id(db, ev_id)
                if canon_ev_id in covered_event_ids:
                    continue
                key = ("ev", str(canon_ev_id))
                if key in seen_unpapered:
                    continue
                seen_unpapered.add(key)
                root_ev = db.get(WorkspaceExamEvent, canon_ev_id)
                root_name = root_ev.exam_name if root_ev is not None else ev_name
                columns.append(
                    {
                        "col_key": f"ev:{canon_ev_id}",
                        "paper_version_id": None,
                        "exam_event_id": canon_ev_id,
                        "exam_name": root_name,
                        "exam_label": root_name,
                        "paper_variant": None,
                        "exam_date": ev_date,
                        "paper_version": None,
                    }
                )
            else:
                lkey = _legacy_exam_key(ev_name, ev_date, src_date)
                if lkey in covered_legacy_keys:
                    continue
                key = ("legacy", lkey[0], lkey[1])
                if key in seen_unpapered:
                    continue
                seen_unpapered.add(key)
                columns.append(
                    {
                        "col_key": f"legacy:{lkey[0]}|{lkey[1]}",
                        "paper_version_id": None,
                        "exam_event_id": None,
                        "exam_name": ev_name,
                        "exam_label": ev_name,
                        "paper_variant": None,
                        "exam_date": ev_date,
                        "paper_version": None,
                    }
                )

    def _sort_key(c: dict[str, Any]):
        d = c["exam_date"]
        return (
            0 if d is not None else 1,
            d or date(9999, 12, 31),
            c["exam_event_id"] or 0,
            c["paper_version_id"] or 0,
            c["exam_name"],
        )

    columns.sort(key=_sort_key)
    return columns


def _evaluate_student_item_score(
    resp: Optional[WsPaperStudentResponse],
    item_score: Optional[WsPaperItemScore],
    is_sf_absent: bool,
    max_confirmed: Optional[float] = None,
) -> tuple[str, Optional[float], Optional[str]]:
    """返回 (cell_state, valid_score, raw_answer)：
    cell_state in ('valid', 'absent', 'unrecorded', 'pending_verification')。

    口径与 D6 item_stats._evaluate_raw_item_cell 对齐：
    - 仅在无小题响应（resp is None）时回退使用总分 ScoreFact 缺考；
    - 实得分超过已确认满分或无效/暂缓行归为 pending_verification，不计入分子与分母。
    """
    if resp is None:
        if is_sf_absent:
            return ("absent", None, None)
        return ("unrecorded", None, None)
    if resp.row_status != "committed":
        return ("pending_verification", None, item_score.raw_answer if item_score else None)
    if resp.match_status == "absent":
        return ("absent", None, item_score.raw_answer if item_score else None)
    if item_score is None:
        return ("unrecorded", None, None)
    if item_score.score_status == "absent":
        return ("absent", None, item_score.raw_answer)
    if item_score.score_status in ("blank", "optional_unselected"):
        return ("unrecorded", None, item_score.raw_answer)
    if item_score.score_status == "invalid":
        return ("pending_verification", None, item_score.raw_answer)

    cleaned, err = sanitize_raw_score(item_score.score)
    if err is not None or cleaned is None:
        return ("pending_verification", None, item_score.raw_answer)
    if max_confirmed is not None and cleaned > max_confirmed + _FLOAT_TOL:
        return ("pending_verification", None, item_score.raw_answer)
    if item_score.score_status == "zero" or is_real_zero_score(cleaned):
        return ("valid", 0.0, item_score.raw_answer)
    return ("valid", float(cleaned), item_score.raw_answer)


def _evaluate_paper_context(
    db: Session,
    ctx: Any,
    pv: WsPaperVersion,
    class_ids: Sequence[int],
    all_kps: dict[int, WsKnowledgePoint],
    target_identity_id: Optional[int] = None,
) -> dict[str, Any]:
    """预加载单卷的计分项、已确认主/辅考点、标注完整性与作答数据。"""
    items = (
        db.query(WsPaperScoringItem)
        .filter(WsPaperScoringItem.paper_version_id == pv.id)
        .order_by(WsPaperScoringItem.sort_order.asc(), WsPaperScoringItem.id.asc())
        .all()
    )
    items_by_id = {it.id: it for it in items}

    confirmed_links = (
        db.query(WsPaperItemKpLink)
        .filter(
            WsPaperItemKpLink.paper_version_id == pv.id,
            WsPaperItemKpLink.confirm_state == "confirmed",
        )
        .all()
    )

    primary_by_kp: dict[int, list[tuple[WsPaperScoringItem, WsPaperItemKpLink]]] = defaultdict(list)
    secondary_by_kp: dict[int, list[WsPaperScoringItem]] = defaultdict(list)
    confirmed_primary_item_ids: set[int] = set()

    for lk in confirmed_links:
        it = items_by_id.get(lk.scoring_item_id)
        if it is None:
            continue
        if (it.scoring_mode or "regular") == "excluded":
            continue
        canon_kp_id = _resolve_canonical_kp_id(all_kps, lk.kp_id)
        if lk.role == "primary":
            # 防重计：每个 scoring_item_id 至多进入一个主考点一次
            if it.id in confirmed_primary_item_ids:
                continue
            confirmed_primary_item_ids.add(it.id)
            primary_by_kp[canon_kp_id].append((it, lk))
        else:
            secondary_by_kp[canon_kp_id].append(it)

    non_excluded_items = [it for it in items if (it.scoring_mode or "regular") != "excluded"]
    unannotated_item_count = sum(
        1 for it in non_excluded_items if it.id not in confirmed_primary_item_ids
    )
    annotation_complete = len(non_excluded_items) > 0 and unannotated_item_count == 0

    # 加载当前班级范围已确认的导入记录与作答
    class_imports = (
        db.query(WsPaperClassImport)
        .filter(
            WsPaperClassImport.paper_version_id == pv.id,
            WsPaperClassImport.teaching_class_id.in_(list(class_ids)) if class_ids else False,
            WsPaperClassImport.status == "confirmed",
        )
        .all()
    )
    import_ids = [ci.id for ci in class_imports]

    responses_by_identity: dict[int, WsPaperStudentResponse] = {}
    if import_ids:
        rq = db.query(WsPaperStudentResponse).filter(
            WsPaperStudentResponse.class_import_id.in_(import_ids),
            WsPaperStudentResponse.identity_id.isnot(None),
        )
        if target_identity_id is not None:
            rq = rq.filter(WsPaperStudentResponse.identity_id == target_identity_id)
        for r in rq.all():
            if r.identity_id is not None:
                responses_by_identity[r.identity_id] = r

    item_scores_by_resp_item: dict[tuple[int, int], WsPaperItemScore] = {}
    if responses_by_identity:
        resp_ids = [r.id for r in responses_by_identity.values()]
        for sc in (
            db.query(WsPaperItemScore)
            .filter(WsPaperItemScore.response_id.in_(resp_ids))
            .all()
        ):
            item_scores_by_resp_item[(sc.response_id, sc.scoring_item_id)] = sc

    roster = _roster_identities_for_classes(db, class_ids, as_of=pv.exam_date)
    if target_identity_id is not None:
        student_ids = [target_identity_id]
    else:
        student_ids = sorted(set(roster.keys()) | set(responses_by_identity.keys()))

    sf_absent_ids = _score_fact_absent_ids(
        db,
        ctx.academic_year_id,
        ctx.subject,
        class_ids,
        pv.exam_event_id,
        pv.exam_name,
        exam_date=pv.exam_date,
    )

    return {
        "paper_version": pv,
        "annotation_complete": annotation_complete,
        "unannotated_item_count": unannotated_item_count,
        "non_excluded_item_count": len(non_excluded_items),
        "has_imports": len(import_ids) > 0,
        "primary_by_kp": primary_by_kp,
        "secondary_by_kp": secondary_by_kp,
        "responses_by_identity": responses_by_identity,
        "item_scores_by_resp_item": item_scores_by_resp_item,
        "student_ids": student_ids,
        "sf_absent_ids": sf_absent_ids,
    }


def _compute_cell(
    col: dict[str, Any],
    pctx: Optional[dict[str, Any]],
    kp_id: int,
    target_identity_id: Optional[int] = None,
) -> dict[str, Any]:
    base = {
        "col_key": col["col_key"],
        "paper_version_id": col["paper_version_id"],
        "exam_event_id": col["exam_event_id"],
        "exam_name": col["exam_name"],
        "exam_label": col["exam_label"],
        "paper_variant": col["paper_variant"],
        "exam_date": col["exam_date"].isoformat() if col["exam_date"] else None,
        "tested": False,
        "status": STATUS_UNANNOTATED,
        "status_label": CELL_STATUS_LABELS[STATUS_UNANNOTATED],
        "status_detail": None,
        "item_count": 0,
        "question_types": [],
        "cognitive_actions": [],
        "difficulty_evidences": [],
        "actual_score": None,
        "item_avg_score_sum": None,
        "max_points": None,
        "paper_max_points": None,
        "effective_max_points": None,
        "score_rate": None,
        "valid_count": 0,
        "absent_count": 0,
        "unrecorded_count": 0,
        "unrecorded_item_count": 0,
        "partial_unrecorded": False,
        "secondary_hit_count": 0,
        "items": [],
        "comparison": None,
    }

    if pctx is None:
        base["status_detail"] = "该场考试尚未建卷或尚未标注知识点，不能判为未考查"
        return base

    sec_items = pctx["secondary_by_kp"].get(kp_id, [])
    base["secondary_hit_count"] = len(sec_items)

    matched_pairs: list[tuple[WsPaperScoringItem, WsPaperItemKpLink]] = pctx["primary_by_kp"].get(
        kp_id, []
    )
    if not matched_pairs:
        if pctx["annotation_complete"]:
            base["status"] = STATUS_NOT_TESTED
            base["status_label"] = CELL_STATUS_LABELS[STATUS_NOT_TESTED]
            base["status_detail"] = "本卷已完成全部主考点确认，未考查此知识点"
        else:
            base["status"] = STATUS_UNANNOTATED
            base["status_label"] = CELL_STATUS_LABELS[STATUS_UNANNOTATED]
            base["status_detail"] = (
                f"本卷尚有 {pctx['unannotated_item_count']} 题未完成主考点人工确认，不能判为未考查"
                if pctx["non_excluded_item_count"] > 0
                else "本卷尚未建立计分项或尚未标注知识点，不能判为未考查"
            )
        return base

    # 本场实际考查了该主考点！
    base["tested"] = True
    base["item_count"] = len(matched_pairs)

    q_types: list[str] = []
    cog_actions: list[str] = []
    diff_evidences: list[str] = []
    all_max_known = True
    total_item_max = 0.0

    item_details: list[dict[str, Any]] = []
    # 班级模式按 (student, item) 聚合；个人模式针对 target_identity_id 聚合
    student_ids = pctx["student_ids"]
    responses = pctx["responses_by_identity"]
    item_scores = pctx["item_scores_by_resp_item"]
    sf_absent_ids = pctx["sf_absent_ids"]

    total_valid_score_sum = 0.0
    total_valid_max_sum = 0.0
    regular_valid_score_sum = 0.0
    effective_max_sum = 0.0
    effective_max_complete = True
    non_bonus_count = 0
    bonus_only = True
    regular_unrecorded_item_count = 0
    regular_pending_item_count = 0
    bonus_unrecorded_item_count = 0
    bonus_pending_item_count = 0

    regular_valid_student_set: set[int] = set()
    regular_absent_student_set: set[int] = set()
    regular_unrecorded_student_set: set[int] = set()
    regular_pending_student_set: set[int] = set()
    bonus_valid_student_set: set[int] = set()
    bonus_absent_student_set: set[int] = set()
    bonus_unrecorded_student_set: set[int] = set()
    bonus_pending_student_set: set[int] = set()

    for it, lk in matched_pairs:
        if it.question_type and it.question_type not in q_types:
            q_types.append(it.question_type)
        if lk.cognitive_action and lk.cognitive_action not in cog_actions:
            cog_actions.append(lk.cognitive_action)
        if lk.difficulty_evidence and lk.difficulty_evidence not in diff_evidences:
            diff_evidences.append(lk.difficulty_evidence)

        is_bonus = (it.scoring_mode or "regular") == "bonus"
        max_ok = _is_item_max_confirmed(it)
        confirmed_max_val = float(it.max_points) if max_ok else None
        if not is_bonus:
            bonus_only = False
            non_bonus_count += 1
            if max_ok:
                total_item_max += float(it.max_points)
            else:
                all_max_known = False

        it_valid_scores: list[float] = []
        it_absent = 0
        it_unrecorded = 0
        it_pending = 0
        student_raw_answer: Optional[str] = None
        student_item_state: Optional[str] = None

        for sid in student_ids:
            resp = responses.get(sid)
            sc = item_scores.get((resp.id, it.id)) if resp is not None else None
            st, val, raw_ans = _evaluate_student_item_score(
                resp,
                sc,
                sid in sf_absent_ids,
                max_confirmed=confirmed_max_val,
            )
            if target_identity_id is not None and sid == target_identity_id:
                student_raw_answer = raw_ans
                student_item_state = st
            if st == "valid" and val is not None:
                it_valid_scores.append(val)
                total_valid_score_sum += val
                if is_bonus:
                    bonus_valid_student_set.add(sid)
                else:
                    regular_valid_student_set.add(sid)
                    regular_valid_score_sum += val
                    if max_ok:
                        total_valid_max_sum += float(it.max_points)
            elif st == "absent":
                it_absent += 1
                if is_bonus:
                    bonus_absent_student_set.add(sid)
                else:
                    regular_absent_student_set.add(sid)
            elif st == "pending_verification":
                it_pending += 1
                it_unrecorded += 1
                if is_bonus:
                    bonus_pending_student_set.add(sid)
                    bonus_unrecorded_student_set.add(sid)
                else:
                    regular_pending_student_set.add(sid)
                    regular_unrecorded_student_set.add(sid)
            else:
                it_unrecorded += 1
                if is_bonus:
                    bonus_unrecorded_student_set.add(sid)
                else:
                    regular_unrecorded_student_set.add(sid)

        it_valid_n = len(it_valid_scores)
        if not is_bonus:
            if it_unrecorded > 0:
                regular_unrecorded_item_count += 1
            if it_pending > 0:
                regular_pending_item_count += 1
            if it_valid_n > 0:
                if max_ok:
                    effective_max_sum += float(it.max_points)
                else:
                    effective_max_complete = False
        else:
            if it_unrecorded > 0:
                bonus_unrecorded_item_count += 1
            if it_pending > 0:
                bonus_pending_item_count += 1

        it_avg = _round4(sum(it_valid_scores) / it_valid_n) if it_valid_n > 0 else None
        it_rate = (
            _round4(it_avg / float(it.max_points))
            if (not is_bonus and it_avg is not None and max_ok and float(it.max_points) > 0)
            else None
        )
        item_details.append(
            {
                "scoring_item_id": it.id,
                "item_id": it.item_id,
                "question_no": it.question_no,
                "sub_no": it.sub_no,
                "source_label": it.source_label,
                "paper_path": it.paper_path,
                "question_type": it.question_type,
                "cognitive_action": lk.cognitive_action,
                "difficulty_evidence": lk.difficulty_evidence,
                "scoring_mode": it.scoring_mode or "regular",
                "max_points": float(it.max_points) if (not is_bonus and max_ok) else None,
                "max_points_source": it.max_points_source,
                "max_points_evidence": it.max_points_evidence,
                "max_confirmed": max_ok,
                "confirm_seq": it.confirm_seq,
                "actual_score": it_avg,
                "valid_count": it_valid_n,
                "absent_count": it_absent,
                "unrecorded_count": it_unrecorded,
                "pending_verification_count": it_pending,
                "score_rate": it_rate,
                "student_raw_answer": student_raw_answer,
                "student_item_state": student_item_state,
            }
        )

    base["question_types"] = q_types
    base["cognitive_actions"] = cog_actions
    base["difficulty_evidences"] = diff_evidences
    base["items"] = item_details

    active_valid_set = bonus_valid_student_set if bonus_only else regular_valid_student_set
    active_absent_set = bonus_absent_student_set if bonus_only else regular_absent_student_set
    active_unrecorded_set = bonus_unrecorded_student_set if bonus_only else regular_unrecorded_student_set
    active_pending_set = bonus_pending_student_set if bonus_only else regular_pending_student_set
    unrec_item_count = bonus_unrecorded_item_count if bonus_only else regular_unrecorded_item_count
    pending_item_count = bonus_pending_item_count if bonus_only else regular_pending_item_count

    paper_max_points = _round4(total_item_max) if (not bonus_only and all_max_known) else None
    effective_max_points = (
        _round4(total_valid_max_sum)
        if (not bonus_only and len(active_valid_set) > 0 and effective_max_complete)
        else None
    )

    base["valid_count"] = len(active_valid_set)
    base["absent_count"] = len(active_absent_set)
    base["unrecorded_count"] = len(active_unrecorded_set | active_pending_set)
    base["unrecorded_item_count"] = unrec_item_count
    base["paper_max_points"] = paper_max_points
    base["effective_max_points"] = effective_max_points
    base["max_points"] = effective_max_points if len(active_valid_set) > 0 else paper_max_points
    base["partial_unrecorded"] = bool(
        not bonus_only and len(active_valid_set) > 0 and unrec_item_count > 0
    )

    def _partial_detail() -> Optional[str]:
        if not base["partial_unrecorded"]:
            return None
        max_label = "有效满分" if target_identity_id is not None else "有效总满分"
        if effective_max_points is not None and paper_max_points is not None:
            return (
                f"含 {unrec_item_count} 题存在未录/待核分"
                f"（已按{max_label} {effective_max_points:g} 核算，卷面满分 {paper_max_points:g}）"
            )
        return f"含 {unrec_item_count} 题存在未录/待核分，已按有实得分题项核算"

    if target_identity_id is not None:
        # 个人口径
        if base["valid_count"] == 0:
            if base["absent_count"] > 0 and base["unrecorded_count"] == 0:
                base["status"] = STATUS_ABSENT
                base["status_label"] = CELL_STATUS_LABELS[STATUS_ABSENT]
                base["status_detail"] = "本场考查了该知识点，该生缺考"
            elif len(active_pending_set) > 0 or pending_item_count > 0:
                base["status"] = STATUS_UNRECORDED
                base["status_label"] = CELL_STATUS_LABELS[STATUS_UNRECORDED]
                base["status_detail"] = "存在超满分或待核分记录，已排除出得分率统计"
            else:
                base["status"] = STATUS_UNRECORDED
                base["status_label"] = CELL_STATUS_LABELS[STATUS_UNRECORDED]
                base["status_detail"] = (
                    "本场尚未导入该班小题分" if not pctx["has_imports"] else "该生本题实得分未录入/暂缓"
                )
            return base

        actual_score = _round4(total_valid_score_sum if bonus_only else regular_valid_score_sum)
        base["actual_score"] = actual_score
        if bonus_only:
            base["status"] = STATUS_UNKNOWN_MAX
            base["status_label"] = CELL_STATUS_LABELS[STATUS_UNKNOWN_MAX]
            base["status_detail"] = "仅含加分题（不计入常规有效总满分统计）"
            return base
        if not effective_max_complete:
            base["status"] = STATUS_UNKNOWN_MAX
            base["status_label"] = CELL_STATUS_LABELS[STATUS_UNKNOWN_MAX]
            base["status_detail"] = "存在未确认或未知满分的计分项，仅展示实得分，不计算得分率"
            return base

        rate = (
            _round4(regular_valid_score_sum / total_valid_max_sum)
            if total_valid_max_sum > 0
            else None
        )
        base["score_rate"] = rate
        if non_bonus_count > 0 and abs(regular_valid_score_sum) <= _FLOAT_TOL:
            base["status"] = STATUS_REAL_ZERO
            base["status_label"] = CELL_STATUS_LABELS[STATUS_REAL_ZERO]
            base["status_detail"] = _partial_detail() or "实考得 0 分（真实零分，非未考查）"
        else:
            base["status"] = STATUS_SCORED
            base["status_label"] = CELL_STATUS_LABELS[STATUS_SCORED]
            if base["partial_unrecorded"]:
                base["status_detail"] = _partial_detail()
        return base

    # 班级口径：实得分与有效总满分严格按所有有效作答加权聚合（与 score_rate 1:1 对齐）；
    # 各题均分之和单独放在 item_avg_score_sum，卷面满分单独放在 paper_max_points，绝不混用。
    if base["valid_count"] == 0:
        if base["absent_count"] > 0 and base["unrecorded_count"] == 0:
            base["status"] = STATUS_ABSENT
            base["status_label"] = CELL_STATUS_LABELS[STATUS_ABSENT]
            base["status_detail"] = "本场考查了该知识点，但范围内实考人数为 0（均为缺考）"
        elif len(active_pending_set) > 0 or pending_item_count > 0:
            base["status"] = STATUS_UNRECORDED
            base["status_label"] = CELL_STATUS_LABELS[STATUS_UNRECORDED]
            base["status_detail"] = "存在超满分或待核分记录，已排除出得分率与分母"
        else:
            base["status"] = STATUS_UNRECORDED
            base["status_label"] = CELL_STATUS_LABELS[STATUS_UNRECORDED]
            base["status_detail"] = (
                "本场尚未导入小题分表" if not pctx["has_imports"] else "本场该考点暂无有效录入分数"
            )
        return base

    avg_score_sum = sum(
        float(d["actual_score"])
        for d in item_details
        if d["actual_score"] is not None and (bonus_only or d["scoring_mode"] != "bonus")
    )
    base["item_avg_score_sum"] = _round4(avg_score_sum)
    base["actual_score"] = _round4(
        total_valid_score_sum if bonus_only else regular_valid_score_sum
    )

    if bonus_only:
        base["status"] = STATUS_UNKNOWN_MAX
        base["status_label"] = CELL_STATUS_LABELS[STATUS_UNKNOWN_MAX]
        base["status_detail"] = "仅含加分题（不计入常规有效总满分统计）"
        return base
    if not effective_max_complete:
        base["status"] = STATUS_UNKNOWN_MAX
        base["status_label"] = CELL_STATUS_LABELS[STATUS_UNKNOWN_MAX]
        base["status_detail"] = "存在未确认或未知满分的计分项，仅展示有效总得分与有效人数，不计算得分率"
        return base

    rate = (
        _round4(regular_valid_score_sum / total_valid_max_sum)
        if total_valid_max_sum > 0
        else None
    )
    base["score_rate"] = rate
    if non_bonus_count > 0 and abs(regular_valid_score_sum) <= _FLOAT_TOL:
        base["status"] = STATUS_REAL_ZERO
        base["status_label"] = CELL_STATUS_LABELS[STATUS_REAL_ZERO]
        base["status_detail"] = _partial_detail() or "全员实考得 0 分（真实零分，非未考查）"
    else:
        base["status"] = STATUS_SCORED
        base["status_label"] = CELL_STATUS_LABELS[STATUS_SCORED]
        if base["partial_unrecorded"]:
            base["status_detail"] = _partial_detail()
    return base


def _attach_comparisons(cells: list[dict[str, Any]], all_columns: list[dict[str, Any]]) -> None:
    """为每个已考查单元格回看上次实际考查日期、间隔与要求可比性（缺口不连线，不同要求仅并排）。"""
    col_index_by_key = {c["col_key"]: idx for idx, c in enumerate(all_columns)}
    prev_tested: Optional[dict[str, Any]] = None
    prev_col_idx: Optional[int] = None

    for cell in cells:
        if not cell["tested"]:
            continue
        curr_idx = col_index_by_key.get(cell["col_key"], 0)
        if prev_tested is None:
            cell["comparison"] = {
                "status": COMPARISON_SINGLE,
                "label": COMPARISON_LABELS[COMPARISON_SINGLE],
                "requirement_comparable": None,
                "prev_actual_date": None,
                "prev_exam_name": None,
                "prev_paper_version_id": None,
                "interval_days": None,
                "interval_exams": None,
                "prev_question_types": [],
                "prev_cognitive_actions": [],
                "prev_score_rate": None,
                "rate_delta": None,
            }
        else:
            curr_date = date.fromisoformat(cell["exam_date"]) if cell["exam_date"] else None
            prev_date = (
                date.fromisoformat(prev_tested["exam_date"]) if prev_tested["exam_date"] else None
            )
            interval_days = (curr_date - prev_date).days if (curr_date and prev_date) else None
            interval_exams = (curr_idx - prev_col_idx - 1) if prev_col_idx is not None else None

            # 要求可比性判定：若两场均标注了题型或考查动作且集合不同 → 不同要求仅并排
            curr_qt = set(cell["question_types"])
            prev_qt = set(prev_tested["question_types"])
            curr_ca = set(cell["cognitive_actions"])
            prev_ca = set(prev_tested["cognitive_actions"])
            qt_mismatch = bool(curr_qt and prev_qt and curr_qt != prev_qt)
            ca_mismatch = bool(curr_ca and prev_ca and curr_ca != prev_ca)

            if qt_mismatch or ca_mismatch:
                comp_status = COMPARISON_DIFFERENT_REQ
                req_comparable = False
                rate_delta = None
            elif cell["score_rate"] is None or prev_tested["score_rate"] is None:
                comp_status = COMPARISON_INSUFFICIENT_SCORE
                req_comparable = True
                rate_delta = None
            else:
                comp_status = COMPARISON_COMPARABLE
                req_comparable = True
                rate_delta = _round4(cell["score_rate"] - prev_tested["score_rate"])

            cell["comparison"] = {
                "status": comp_status,
                "label": COMPARISON_LABELS[comp_status],
                "requirement_comparable": req_comparable,
                "prev_actual_date": prev_tested["exam_date"],
                "prev_exam_name": prev_tested["exam_name"],
                "prev_paper_version_id": prev_tested["paper_version_id"],
                "interval_days": interval_days,
                "interval_exams": interval_exams,
                "prev_question_types": prev_tested["question_types"],
                "prev_cognitive_actions": prev_tested["cognitive_actions"],
                "prev_difficulty_evidences": prev_tested["difficulty_evidences"],
                "prev_actual_score": prev_tested["actual_score"],
                "prev_item_avg_score_sum": prev_tested["item_avg_score_sum"],
                "prev_max_points": prev_tested["max_points"],
                "prev_paper_max_points": prev_tested["paper_max_points"],
                "prev_effective_max_points": prev_tested["effective_max_points"],
                "prev_partial_unrecorded": prev_tested["partial_unrecorded"],
                "prev_unrecorded_item_count": prev_tested["unrecorded_item_count"],
                "prev_score_rate": prev_tested["score_rate"],
                "prev_valid_count": prev_tested["valid_count"],
                "rate_delta": rate_delta,
            }

        prev_tested = cell
        prev_col_idx = curr_idx


def build_kp_tracking_matrix(
    db: Session,
    ctx: Any,
    teaching_class_id: Optional[int] = None,
    identity_id: Optional[int] = None,
    only_tested: bool = False,
    kp_id: Optional[int] = None,
    search_tag: Optional[str] = None,
) -> dict[str, Any]:
    """构建班级或个人跨考试知识点追踪矩阵。"""
    class_ids = _selected_class_ids(ctx, teaching_class_id)

    student_info = None
    if identity_id is not None:
        roster = _roster_identities_for_classes(db, class_ids)
        ident = roster.get(identity_id)
        if ident is None:
            raise ResourceOutOfScope("学生不存在或不属于当前教学班范围")
        student_info = {
            "identity_id": ident.id,
            "display_name": ident.display_name or f"学生#{ident.id}",
        }

    all_kps_list = (
        db.query(WsKnowledgePoint)
        .filter(WsKnowledgePoint.subject == ctx.subject)
        .order_by(WsKnowledgePoint.kp_code.asc(), WsKnowledgePoint.id.asc())
        .all()
    )
    all_kps = {k.id: k for k in all_kps_list}
    active_kps = [k for k in all_kps_list if k.status == "active"]

    alias_rows = (
        db.query(WsKnowledgePointAlias)
        .filter(
            WsKnowledgePointAlias.subject == ctx.subject,
            WsKnowledgePointAlias.confirm_state == "confirmed",
        )
        .all()
    )
    aliases_by_kp: dict[int, list[str]] = defaultdict(list)
    for a in alias_rows:
        aliases_by_kp[a.kp_id].append(a.alias_text)

    if kp_id is not None:
        if kp_id not in all_kps:
            raise ResourceOutOfScope("知识点不存在或不属于当前学科目录")
        canon_id = _resolve_canonical_kp_id(all_kps, kp_id)
        active_kps = [k for k in active_kps if k.id == canon_id]

    columns = _build_exam_timeline(db, ctx, class_ids)
    paper_contexts: dict[str, Optional[dict[str, Any]]] = {}
    for col in columns:
        pv = col["paper_version"]
        paper_contexts[col["col_key"]] = (
            _evaluate_paper_context(
                db,
                ctx,
                pv,
                class_ids,
                all_kps,
                target_identity_id=identity_id,
            )
            if pv is not None
            else None
        )

    # 若传了 search_tag：同时检索主考点名称/编号/别名，以及被标为辅助标签的题目所属主考点
    norm_search = normalize_kp_text(search_tag) if search_tag and search_tag.strip() else None
    secondary_tag_kp_ids: set[int] = set()
    secondary_parent_kp_ids: set[int] = set()
    if norm_search:
        for k in active_kps:
            hay = [
                normalize_kp_text(k.kp_code),
                normalize_kp_text(k.canonical_name),
                normalize_kp_text(k.domain or ""),
                *(normalize_kp_text(a) for a in aliases_by_kp.get(k.id, [])),
            ]
            if any(norm_search in h for h in hay):
                secondary_tag_kp_ids.add(k.id)
        # 查找把命中知识点作为辅助标签的题目，标出检索命中但不重复计分
        for pctx in paper_contexts.values():
            if pctx is None:
                continue
            for sec_kp_id, sec_items in pctx["secondary_by_kp"].items():
                if sec_kp_id in secondary_tag_kp_ids and sec_items:
                    sec_item_ids = {it.id for it in sec_items}
                    for prim_kp_id, prim_pairs in pctx["primary_by_kp"].items():
                        if any(it.id in sec_item_ids for it, _ in prim_pairs):
                            secondary_parent_kp_ids.add(prim_kp_id)

    rows = []
    for k in active_kps:
        matched_direct = (not norm_search) or (k.id in secondary_tag_kp_ids)
        matched_via_secondary = bool(norm_search and (k.id in secondary_parent_kp_ids) and not matched_direct)
        if norm_search and not (matched_direct or matched_via_secondary):
            continue

        cells = [
            _compute_cell(col, paper_contexts[col["col_key"]], k.id, target_identity_id=identity_id)
            for col in columns
        ]
        _attach_comparisons(cells, columns)

        tested_cells = [c for c in cells if c["tested"]]
        latest_tested = tested_cells[-1] if tested_cells else None
        rows.append(
            {
                "kp_id": k.id,
                "kp_code": k.kp_code,
                "canonical_name": k.canonical_name,
                "domain": k.domain,
                "disambiguation_note": k.disambiguation_note,
                "aliases": aliases_by_kp.get(k.id, []),
                "matched_via_secondary": matched_via_secondary,
                "tested_exam_count": len(tested_cells),
                "total_exam_count": len(columns),
                "latest_tested": latest_tested,
                "cells": cells,
            }
        )

    # 切换「只看考到的场次」：过滤列为至少有一个展示知识点被考查到的场次
    if only_tested:
        tested_col_keys = {
            c["col_key"]
            for r in rows
            for c in r["cells"]
            if c["tested"]
        }
        visible_columns = [c for c in columns if c["col_key"] in tested_col_keys]
        for r in rows:
            r["cells"] = [c for c in r["cells"] if c["col_key"] in tested_col_keys]
    else:
        visible_columns = columns

    class_labels = [
        {"id": tc.id, "label": tc.label}
        for tc in db.query(TeachingClass)
        .filter(TeachingClass.id.in_(list(class_ids)) if class_ids else False)
        .order_by(TeachingClass.sort_order.asc(), TeachingClass.id.asc())
        .all()
    ]
    roster_students = [
        {"identity_id": sid, "display_name": ident.display_name or f"学生#{sid}"}
        for sid, ident in sorted(
            _roster_identities_for_classes(db, class_ids).items(),
            key=lambda kv: (kv[1].display_name or "", kv[0]),
        )
    ]

    return {
        "mode": "student" if identity_id is not None else "class",
        "academic_year_id": ctx.academic_year_id,
        "subject": ctx.subject,
        "selected_classes": class_labels,
        "student": student_info,
        "roster_students": roster_students,
        "only_tested": bool(only_tested),
        "disclaimer": DISCLAIMER_KP_TRACKING,
        "exams": [
            {
                "col_key": c["col_key"],
                "paper_version_id": c["paper_version_id"],
                "exam_event_id": c["exam_event_id"],
                "exam_name": c["exam_name"],
                "exam_label": c["exam_label"],
                "paper_variant": c["paper_variant"],
                "exam_date": c["exam_date"].isoformat() if c["exam_date"] else None,
                "annotation_complete": (
                    paper_contexts[c["col_key"]]["annotation_complete"]
                    if paper_contexts[c["col_key"]] is not None
                    else False
                ),
            }
            for c in visible_columns
        ],
        "rows": rows,
    }


def get_kp_cell_evidence(
    db: Session,
    ctx: Any,
    kp_id: int,
    paper_version_id: int,
    teaching_class_id: Optional[int] = None,
    identity_id: Optional[int] = None,
) -> dict[str, Any]:
    """下钻查看某个标准知识点在某场原卷上的完整证据与上次可比考查证据。"""
    _load_paper_in_scope(db, ctx, paper_version_id)
    matrix = build_kp_tracking_matrix(
        db,
        ctx,
        teaching_class_id=teaching_class_id,
        identity_id=identity_id,
        only_tested=False,
        kp_id=kp_id,
    )
    if not matrix["rows"]:
        raise ResourceOutOfScope("知识点不存在或未启用")
    row = matrix["rows"][0]
    target_cell = next(
        (c for c in row["cells"] if c["paper_version_id"] == paper_version_id),
        None,
    )
    if target_cell is None:
        raise ResourceOutOfScope("该试卷版本不在当前跟踪时间线中")

    prev_cell = None
    if target_cell.get("comparison") and target_cell["comparison"].get("prev_paper_version_id"):
        prev_pv_id = target_cell["comparison"]["prev_paper_version_id"]
        prev_cell = next(
            (c for c in row["cells"] if c["paper_version_id"] == prev_pv_id),
            None,
        )

    return {
        "mode": matrix["mode"],
        "subject": matrix["subject"],
        "student": matrix["student"],
        "kp": {
            "kp_id": row["kp_id"],
            "kp_code": row["kp_code"],
            "canonical_name": row["canonical_name"],
            "domain": row["domain"],
            "disambiguation_note": row["disambiguation_note"],
            "aliases": row["aliases"],
        },
        "current": target_cell,
        "previous_comparable": prev_cell,
        "disclaimer": DISCLAIMER_KP_TRACKING,
    }
