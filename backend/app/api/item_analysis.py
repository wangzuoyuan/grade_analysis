"""Per-paper dynamic item-score import & overview API (D2 / #18).

Endpoints (all under /api/v1/teaching/item-analysis):
- POST /preview: upload .xls/.xlsx, dynamically parse multi-row headers, match roster,
  reconcile totals, and return preview + confirmation token.
- POST /confirm: atomically commit previewed import (with anti-double-confirm lock & rollback).
- GET /overview: read paper versions, class imports, per-item real-score stats & answer
  distributions (works even without a parsed paper / max_points), and held rows.
- POST /imports/{import_id}/revert: revert a class import so it can be re-imported cleanly.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
from collections import Counter
from datetime import date, datetime, timedelta
from typing import Any, Optional

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile
from pydantic import BaseModel, ConfigDict
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.api import domain_endpoint
from app.api import exam_events as events
from app.api.shared import _load_preview_batch
from app.api.students_mgmt import _teaching_ctx
from app.core.errors import InvalidScopeParam, LinkVersionConflict, ResourceOutOfScope
from app.db.models import get_db
from app.db.workspace_models import (
    ImportBatch,
    ScoreFact,
    TeachingClass,
    TeachingClassMember,
    WorkspaceExamEvent,
    WsPaperClassImport,
    WsPaperItemGroup,
    WsPaperItemScore,
    WsPaperRevisionLog,
    WsPaperScoringItem,
    WsPaperSourceColumn,
    WsPaperStudentResponse,
    WsPaperVersion,
    WsStudentAlias,
    WsStudentIdentity,
)
from app.ingest.item_scores import ParsedItemSheet, parse_item_score_sheet
from app.paths import DATA_DIR

router = APIRouter(prefix="/teaching/item-analysis", tags=["item-analysis"])


class ItemImportConfirmReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str


def _assert_paper_version_matches_exam(
    db: Session,
    pv: WsPaperVersion,
    event_id: Optional[int],
    exam_name: str,
    exam_date: Optional[date],
) -> None:
    """复用目标试卷版本必须属于本次所选考试（服务端校验，不信任前端下拉）。

    有考试根事件：两侧都按归并后的根事件比较；旧考试（无事件）：卷版本也须无事件，
    且考试名称与日期逐一相同。任一不符一律拒绝，避免撤销另一场考试的成绩。
    """
    if event_id is not None:
        if pv.exam_event_id is None or events.canonical_id(db, pv.exam_event_id) != events.canonical_id(db, event_id):
            raise InvalidScopeParam("要复用的试卷版本不属于当前所选考试，请重新选择复用目标")
        return
    if pv.exam_event_id is not None or pv.exam_name != exam_name or pv.exam_date != exam_date:
        raise InvalidScopeParam("要复用的试卷版本不属于当前所选考试（名称或日期不符），请重新选择复用目标")


def _resolve_exam_selector(
    db: Session,
    ctx: Any,
    exam_key: str,
) -> tuple[Optional[int], str, Optional[date]]:
    """Resolve exam_key ('event:<id>', 'legacy:<name>|<date>', or raw exam_name) to (event_id, exam_name, exam_date)."""
    key = (exam_key or "").strip()
    if not key:
        raise InvalidScopeParam("请先选择一场考试")

    if key.startswith("event:"):
        try:
            raw_id = int(key[6:])
        except ValueError:
            raise InvalidScopeParam("无效的考试标识") from None
        root_id = events.canonical_id(db, raw_id)
        ev = db.get(WorkspaceExamEvent, root_id)
        if ev is None or ev.academic_year_id != ctx.academic_year_id:
            raise ResourceOutOfScope("所选考试不属于当前学年工作台范围")
        ids = events.event_ids(db, root_id)
        fact = (
            db.query(ScoreFact)
            .filter(
                ScoreFact.data_domain == "teaching",
                ScoreFact.academic_year_id == ctx.academic_year_id,
                ScoreFact.subject == ctx.subject,
                ScoreFact.exam_event_id.in_(ids),
            )
            .order_by(ScoreFact.exam_date.desc())
            .first()
        )
        return root_id, ev.exam_name, (fact.exam_date if fact else None)

    if key.startswith("legacy:"):
        name, day_str = key[7:].rsplit("|", 1)
        ex_date = None
        if day_str:
            try:
                ex_date = date.fromisoformat(day_str[:10])
            except ValueError:
                ex_date = None
        return None, name, ex_date

    # Raw exam name fallback
    fact = (
        db.query(ScoreFact)
        .filter(
            ScoreFact.data_domain == "teaching",
            ScoreFact.academic_year_id == ctx.academic_year_id,
            ScoreFact.subject == ctx.subject,
            ScoreFact.exam_name == key,
        )
        .order_by(ScoreFact.exam_date.desc())
        .first()
    )
    if fact and fact.exam_event_id:
        root_id = events.canonical_id(db, fact.exam_event_id)
        ev = db.get(WorkspaceExamEvent, root_id)
        return root_id, (ev.exam_name if ev else key), fact.exam_date
    return None, key, (fact.exam_date if fact else None)


def _load_class_roster_at_date(
    db: Session,
    academic_year_id: int,
    teaching_class_id: int,
    exam_date: Optional[date],
) -> tuple[dict[str, int], dict[str, list[int]], dict[int, str]]:
    """Return (alias_to_identity, name_to_identities, identity_to_name) for class members active at exam_date."""
    q = db.query(TeachingClassMember).filter(
        TeachingClassMember.teaching_class_id == teaching_class_id
    )
    members = q.all()
    if exam_date is not None:
        # 考试时点过滤无条件生效：没有任何覆盖考试日期的成员期时保留空名册，
        # 让期外学生保持 unmatched，而不是回退到全部历史成员误匹配（#39 复审）
        members = [
            m for m in members
            if (m.valid_from is None or m.valid_from <= exam_date)
            and (m.valid_to is None or m.valid_to >= exam_date)
        ]

    id_set = {m.identity_id for m in members}
    if not id_set:
        return {}, {}, {}

    identities = (
        db.query(WsStudentIdentity)
        .filter(
            WsStudentIdentity.id.in_(id_set),
            WsStudentIdentity.data_domain == "teaching",
        )
        .all()
    )
    identity_to_name: dict[int, str] = {}
    name_to_ids: dict[str, list[int]] = {}
    for ident in identities:
        nm = (ident.display_name or "").strip()
        identity_to_name[ident.id] = nm
        if nm:
            name_to_ids.setdefault(nm, []).append(ident.id)

    aliases = (
        db.query(WsStudentAlias)
        .filter(
            WsStudentAlias.identity_id.in_(id_set),
            WsStudentAlias.data_domain == "teaching",
        )
        .all()
    )
    alias_to_id: dict[str, int] = {}
    for al in aliases:
        # Prefer aliases in the same academic year
        if al.academic_year_id in (None, academic_year_id):
            val = (al.alias_value or "").strip()
            if val:
                alias_to_id[val] = al.identity_id

    return alias_to_id, name_to_ids, identity_to_name


def _match_students(
    parsed: ParsedItemSheet,
    alias_to_id: dict[str, int],
    name_to_ids: dict[str, list[int]],
    identity_to_name: dict[int, str],
) -> list[dict[str, Any]]:
    """Match parsed student rows against class roster and determine match_status & row_status."""
    sid_counts = Counter(
        s.student_id_text for s in parsed.students if s.student_id_text
    )
    results: list[dict[str, Any]] = []
    for s in parsed.students:
        notes: list[str] = []
        identity_id: Optional[int] = None
        match_status = "unmatched"

        sid = s.student_id_text
        sname = s.student_name

        if sid and sid_counts[sid] > 1:
            match_status = "conflict"
            notes.append(f"文件内学号「{sid}」重复出现")
        elif sid and sid in alias_to_id:
            cand_id = alias_to_id[sid]
            roster_name = identity_to_name.get(cand_id, "")
            if sname and roster_name and sname != roster_name:
                match_status = "conflict"
                notes.append(f"学号「{sid}」对应名册姓名「{roster_name}」，与表中「{sname}」冲突")
            else:
                identity_id = cand_id
                match_status = "absent" if s.is_absent else "matched"
        elif sname and sname in name_to_ids:
            cands = name_to_ids[sname]
            if len(cands) == 1:
                if sid:
                    # Has a student ID that wasn't in alias table -> still flag unmatched/conflict if different
                    identity_id = cands[0]
                    match_status = "absent" if s.is_absent else "matched"
                    notes.append(f"按姓名匹配名册（学号「{sid}」未在名册别名中登记）")
                else:
                    identity_id = cands[0]
                    match_status = "absent" if s.is_absent else "matched"
            else:
                match_status = "duplicate_name"
                notes.append(f"班内存在 {len(cands)} 名同名学生「{sname}」，请补充学号区分")
        else:
            match_status = "unmatched"
            notes.append("未在当前考试时点的教学班名册中找到该学生")

        if s.has_rounding_diff and s.total_diff is not None:
            notes.append(f"总分存在舍入差异（计分列之和 {s.computed_total:g} vs 报表总分 {s.reported_total:g}，差 {s.total_diff:+g}）")
        if s.total_mismatch and s.total_diff is not None:
            notes.append(f"总分核对冲突（计分列之和 {s.computed_total:g} vs 报表总分 {s.reported_total:g}，差 {s.total_diff:+g}）")
        notes.extend(s.group_mismatches)

        held = (
            match_status in ("conflict", "duplicate_name", "unmatched")
            or s.total_mismatch
            or bool(s.group_mismatches)
        )
        row_status = "held" if held else "committed"

        results.append(
            {
                "row_index": s.row_index,
                "student_id_text": sid,
                "student_name": sname,
                "identity_id": identity_id,
                "match_status": match_status,
                "row_status": row_status,
                "is_absent": s.is_absent,
                "reported_total": s.reported_total,
                "computed_total": s.computed_total,
                "total_diff": s.total_diff,
                "has_rounding_diff": s.has_rounding_diff,
                "check_notes": notes,
                "item_values": {
                    iid: {
                        "score": val[0],
                        "score_status": val[1],
                        "raw_answer": val[2],
                        "raw_score_text": val[3],
                    }
                    for iid, val in s.item_values.items()
                },
            }
        )

    # 同一学生多行都会解析到同一身份（如一行有学号、一行只有姓名且姓名在
    # 班内唯一）：文件内学号重复检测只看非空学号，覆盖不到这条路径。提交前
    # 按解析出的 identity_id 二次查重，重复组的全部行暂缓，避免同一人的
    # 成绩与作答被双重聚合（#39 复审）。
    resolved_counts: Counter[int] = Counter(
        r["identity_id"] for r in results if r["identity_id"] is not None
    )
    for r in results:
        if r["identity_id"] is not None and resolved_counts[r["identity_id"]] > 1:
            r["row_status"] = "held"
            r["check_notes"].append(
                "文件内存在多行解析到同一学生，相关行已全部暂缓，请删除重复行后重新预览"
            )
    return results


def _compute_reuse_mapping(
    parsed: ParsedItemSheet,
    target_items: list[WsPaperScoringItem],
    manual_mapping: Optional[dict[str, str]] = None,
) -> dict[str, Any]:
    """Map parsed items' source_col_index -> existing WsPaperScoringItem.item_id.

    人工指定（manual_mapping）是显式意图：列号不存在、目标计分项不存在或
    多列指向同一计分项（破坏一一对应）一律抛 InvalidScopeParam，绝不静默
    回退到自动匹配。``complete`` 标记源侧是否全部映射；confirm 侧还会
    基于缓存 payload 做权威校验，未全部映射一律阻断确认。
    """
    manual = manual_mapping or {}
    by_label: dict[str, list[WsPaperScoringItem]] = {}
    by_qno: dict[tuple[Optional[str], Optional[str]], list[WsPaperScoringItem]] = {}
    valid_target_ids = {t.item_id for t in target_items}
    source_col_strs = {str(it.source_col_index) for it in parsed.items}

    for col_str, tid in manual.items():
        if col_str not in source_col_strs:
            raise InvalidScopeParam(f"复用映射无效：列号 {col_str} 不存在于上传文件中")
        if tid not in valid_target_ids:
            raise InvalidScopeParam(
                f"复用映射无效：列 {col_str} 指向的计分项不存在于要复用的试卷版本"
            )
    if len(set(manual.values())) != len(manual):
        raise InvalidScopeParam("复用映射无效：多个列被指定到同一计分项，破坏一一对应")

    for t in target_items:
        by_label.setdefault(t.source_label.strip(), []).append(t)
        if t.question_no:
            by_qno.setdefault((t.question_no, t.sub_no), []).append(t)

    used_targets: set[str] = set()
    mapping: dict[str, Optional[str]] = {}  # parsed item_id -> target item_id
    col_mapping: dict[str, Optional[str]] = {}  # str(source_col_index) -> target item_id

    for it in parsed.items:
        col_str = str(it.source_col_index)
        if col_str in manual:
            tid = manual[col_str]
            if tid in used_targets:
                raise InvalidScopeParam(
                    f"复用映射冲突：列 {col_str} 指向的计分项已被其他列占用"
                )
            mapping[it.item_id] = tid
            col_mapping[col_str] = tid
            used_targets.add(tid)
            continue

        chosen: Optional[str] = None
        for cand in by_label.get(it.source_label.strip(), []):
            if cand.item_id not in used_targets:
                chosen = cand.item_id
                break
        if chosen is None and it.question_no:
            for cand in by_qno.get((it.question_no, it.sub_no), []):
                if cand.item_id not in used_targets:
                    chosen = cand.item_id
                    break
        mapping[it.item_id] = chosen
        col_mapping[col_str] = chosen
        if chosen:
            used_targets.add(chosen)

    unmapped_source = [it.item_id for it in parsed.items if not mapping.get(it.item_id)]
    unmapped_target = [t.item_id for t in target_items if t.item_id not in used_targets]
    return {
        "item_to_target": mapping,
        "col_to_target": col_mapping,
        "mapped_count": len(used_targets),
        "unmapped_source_items": unmapped_source,
        "unmapped_target_items": unmapped_target,
        "complete": not unmapped_source,
    }


def _preview_cache_path(token: str) -> str:
    raw_dir = os.path.join(DATA_DIR, "raw")
    os.makedirs(raw_dir, exist_ok=True)
    return os.path.join(raw_dir, f"item_preview_{token}.json")


@router.post("/preview")
@domain_endpoint
async def preview_item_import(
    file: UploadFile = File(...),
    exam_key: str = Form(...),
    teaching_class_id: int = Form(...),
    academic_year_id: Optional[int] = Form(None),
    paper_variant: str = Form("main"),
    reuse_paper_version_id: Optional[int] = Form(None),
    column_overrides_json: Optional[str] = Form(None),
    reuse_mapping_json: Optional[str] = Form(None),
    db: Session = Depends(get_db),
):
    ctx = _teaching_ctx(db, academic_year_id, teaching_class_id)
    if teaching_class_id not in ctx.class_ids:
        raise ResourceOutOfScope("所选教学班不在当前工作台权限范围内")

    event_id, exam_name, exam_date = _resolve_exam_selector(db, ctx, exam_key)
    variant = (paper_variant or "main").strip() or "main"

    col_overrides: Optional[dict[int, dict[str, Any]]] = None
    if column_overrides_json:
        try:
            raw_ov = json.loads(column_overrides_json)
            if isinstance(raw_ov, dict):
                col_overrides = {int(k): v for k, v in raw_ov.items() if isinstance(v, dict)}
        except (ValueError, TypeError):
            raise InvalidScopeParam("列角色覆盖参数格式无效") from None

    manual_reuse: Optional[dict[str, str]] = None
    if reuse_mapping_json:
        try:
            raw_rm = json.loads(reuse_mapping_json)
            if isinstance(raw_rm, dict):
                manual_reuse = {str(k): str(v) for k, v in raw_rm.items() if v}
        except (ValueError, TypeError):
            raise InvalidScopeParam("复用列映射参数格式无效") from None

    content = await file.read()
    filename = os.path.basename(file.filename or "item_scores.xlsx")
    parsed = parse_item_score_sheet(content, filename, column_overrides=col_overrides)

    alias_to_id, name_to_ids, identity_to_name = _load_class_roster_at_date(
        db, ctx.academic_year_id, teaching_class_id, exam_date
    )
    matched_students = _match_students(parsed, alias_to_id, name_to_ids, identity_to_name)

    reuse_info = None
    if reuse_paper_version_id is not None:
        target_pv = db.get(WsPaperVersion, reuse_paper_version_id)
        if (
            target_pv is None
            or target_pv.academic_year_id != ctx.academic_year_id
            or target_pv.subject != ctx.subject
        ):
            raise ResourceOutOfScope("要复用的试卷版本不存在或不属于当前学科范围")
        _assert_paper_version_matches_exam(db, target_pv, event_id, exam_name, exam_date)
        target_items = (
            db.query(WsPaperScoringItem)
            .filter(WsPaperScoringItem.paper_version_id == target_pv.id)
            .order_by(WsPaperScoringItem.sort_order)
            .all()
        )
        reuse_info = _compute_reuse_mapping(parsed, target_items, manual_reuse)

    warnings = list(parsed.warnings)
    if not parsed.items:
        warnings.append("未识别到任何计分项（可能仅含总分列或全部计分列被忽略），确认入库将被拒绝")
        if reuse_info is not None:
            reuse_info["complete"] = False
    else:
        mapped_item_ids = (
            {iid for iid, tid in (reuse_info.get("item_to_target") or {}).items() if tid}
            if reuse_info is not None
            else {it.item_id for it in parsed.items}
        )
        committed_matched = [
            s
            for s in matched_students
            if s["match_status"] == "matched" and s["row_status"] == "committed"
        ]
        if committed_matched and not any(
            iid in mapped_item_ids
            and iv.get("score_status") in ("scored", "zero")
            and iv.get("score") is not None
            for s in committed_matched
            for iid, iv in (s.get("item_values") or {}).items()
        ):
            warnings.append(
                "已匹配的可提交学生行中未检测到任何有效小题分（全为空白或非法值），复用确认将被拒绝"
            )

    summary = {
        "total_rows": len(matched_students),
        "matched_count": sum(1 for s in matched_students if s["match_status"] == "matched"),
        "absent_count": sum(1 for s in matched_students if s["match_status"] == "absent"),
        "held_count": sum(1 for s in matched_students if s["row_status"] == "held"),
        "conflict_count": sum(1 for s in matched_students if s["match_status"] == "conflict"),
        "duplicate_name_count": sum(1 for s in matched_students if s["match_status"] == "duplicate_name"),
        "unmatched_count": sum(1 for s in matched_students if s["match_status"] == "unmatched"),
        "rounding_diff_count": sum(1 for s in matched_students if s["has_rounding_diff"]),
        "item_count": len(parsed.items),
        "paired_count": sum(1 for it in parsed.items if it.has_answer_col),
        "score_only_count": sum(1 for it in parsed.items if not it.has_answer_col),
        "group_count": len(parsed.groups),
    }

    digest = hashlib.sha256(content).hexdigest()
    token = secrets.token_hex(24)
    expires = datetime.utcnow() + timedelta(minutes=30)

    payload = {
        "academic_year_id": ctx.academic_year_id,
        "subject": ctx.subject,
        "teaching_class_id": teaching_class_id,
        "exam_event_id": event_id,
        "exam_name": exam_name,
        "exam_date": exam_date.isoformat() if exam_date else None,
        "paper_variant": variant,
        "reuse_paper_version_id": reuse_paper_version_id,
        "filename": filename,
        "file_format": parsed.file_format,
        "sheet_name": parsed.sheet_name,
        "content_digest": digest,
        "columns": [
            {
                "col_index": c.col_index,
                "col_letter": c.col_letter,
                "header_row_start": c.header_row_start,
                "header_row_end": c.header_row_end,
                "header_top": c.header_top,
                "header_bottom": c.header_bottom,
                "raw_header": c.raw_header,
                "col_role": c.col_role,
                "override_role": c.override_role,
                "paired_col_index": c.paired_col_index,
                "group_key": c.group_key,
                "group_label": c.group_label,
                "is_optional": c.is_optional,
            }
            for c in parsed.columns
        ],
        "items": [
            {
                "item_id": it.item_id,
                "col_key": it.col_key,
                "source_col_index": it.source_col_index,
                "answer_col_index": it.answer_col_index,
                "source_label": it.source_label,
                "question_no": it.question_no,
                "sub_no": it.sub_no,
                "group_key": it.group_key,
                "group_label": it.group_label,
                "has_answer_col": it.has_answer_col,
                "is_optional": it.is_optional,
                "max_points": None,
                "sort_order": it.sort_order,
            }
            for it in parsed.items
        ],
        "groups": [
            {
                "group_key": g.group_key,
                "group_label": g.group_label,
                "parent_header": g.parent_header,
                "member_item_ids": g.member_item_ids,
                "source_col_index": g.source_col_index,
                "is_mixed": g.is_mixed,
            }
            for g in parsed.groups
        ],
        "reuse_info": reuse_info,
        "summary": summary,
        "students": matched_students,
        "warnings": warnings,
    }

    cache_path = _preview_cache_path(token)
    with open(cache_path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False)

    scope_meta = {
        "kind": "item_score_import",
        "academic_year_id": ctx.academic_year_id,
        "subject": ctx.subject,
        "teaching_class_id": teaching_class_id,
        "exam_event_id": event_id,
        "exam_name": exam_name,
        "paper_variant": variant,
        "cache_path": cache_path,
    }
    db.add(
        ImportBatch(
            token=token,
            data_domain="teaching",
            status="pending",
            scope_json=json.dumps(scope_meta, ensure_ascii=False),
            content_digest=digest,
            expires_at=expires,
        )
    )
    db.commit()

    return {
        "token": token,
        "expires_at": expires.isoformat(),
        "exam_name": exam_name,
        "paper_variant": variant,
        "filename": filename,
        "file_format": parsed.file_format,
        "sheet_name": parsed.sheet_name,
        "summary": summary,
        "columns": payload["columns"],
        "items": payload["items"],
        "groups": payload["groups"],
        "reuse_info": reuse_info,
        "warnings": warnings,
        "students": [
            {k: v for k, v in s.items() if k != "item_values"}
            for s in matched_students
        ],
    }


@router.post("/confirm")
@domain_endpoint
def confirm_item_import(req: ItemImportConfirmReq, db: Session = Depends(get_db)):
    batch = _load_preview_batch(db, req.token)
    meta = json.loads(batch.scope_json or "{}")
    if meta.get("kind") != "item_score_import" or batch.data_domain != "teaching":
        raise LinkVersionConflict("该导入凭据不属于小题分导入，请重新预览")

    cache_path = meta.get("cache_path")
    if not cache_path or not os.path.isfile(cache_path):
        raise LinkVersionConflict("预览缓存已失效，请重新上传预览")

    try:
        locked = db.execute(
            update(ImportBatch)
            .where(ImportBatch.id == batch.id, ImportBatch.status == "pending")
            .values(status="applying")
        )
        if locked.rowcount != 1:
            raise LinkVersionConflict("该导入凭据已被使用，请勿重复确认")
        db.expire_all()

        with open(cache_path, "r", encoding="utf-8") as fh:
            payload = json.load(fh)

        ctx = _teaching_ctx(db, payload["academic_year_id"], payload["teaching_class_id"])
        if payload["teaching_class_id"] not in ctx.class_ids:
            raise ResourceOutOfScope("教学班权限已变化，无法确认导入")

        if not payload.get("items"):
            raise InvalidScopeParam(
                "当前预览未包含任何计分项（可能仅含总分列或全部计分列被忽略），已阻止确认入库"
            )

        reuse_pv_id = payload.get("reuse_paper_version_id")
        item_id_to_db_id: dict[str, int] = {}

        if reuse_pv_id is not None:
            pv = db.get(WsPaperVersion, reuse_pv_id)
            if pv is None or pv.academic_year_id != ctx.academic_year_id or pv.subject != ctx.subject:
                raise ResourceOutOfScope("要复用的试卷版本不存在或权限不符")
            _assert_paper_version_matches_exam(
                db,
                pv,
                payload.get("exam_event_id"),
                payload["exam_name"],
                date.fromisoformat(payload["exam_date"]) if payload.get("exam_date") else None,
            )
            existing_items = (
                db.query(WsPaperScoringItem)
                .filter(WsPaperScoringItem.paper_version_id == pv.id)
                .all()
            )
            target_by_item_id = {it.item_id: it.id for it in existing_items}
            reuse_map = (payload.get("reuse_info") or {}).get("item_to_target") or {}
            # 权威校验（不信任预览端预计算值，缓存可能过期/被改）：源侧列必须
            # 全部映射到存在且唯一的计分项。任何未映射列都会在下方被静默跳过、
            # 且同班同卷旧导入会先被撤销删除——零匹配/部分匹配必须在此阻断，
            # 防止无效复用覆盖有效成绩（#18 审核 P1）。
            source_ids = [it["item_id"] for it in payload["items"]]
            unmapped = [iid for iid in source_ids if not reuse_map.get(iid)]
            if unmapped:
                raise InvalidScopeParam(
                    f"复用映射不完整（{len(unmapped)}/{len(source_ids)} 列未映射到已有计分项），"
                    "已阻止确认：请人工指定列映射后重新预览，或改用全新试卷版本导入"
                )
            target_refs = []
            for iid in source_ids:
                tid = reuse_map[iid]
                if tid not in target_by_item_id:
                    raise InvalidScopeParam(
                        "复用映射指向的计分项在试卷版本中不存在，已阻止确认，请重新预览"
                    )
                target_refs.append(tid)
            if len(set(target_refs)) != len(target_refs):
                raise InvalidScopeParam(
                    "复用映射存在多个列指向同一计分项，已阻止确认"
                )
            item_id_to_db_id = {
                iid: target_by_item_id[reuse_map[iid]] for iid in source_ids
            }
            # 撤销同班旧导入前的学生可用性校验：题目全映射但文件里没有任何
            # 可入库的学生行（如学号全是陌生号/名册错位），确认只会清空同班
            # 旧成绩——零匹配学生时阻断替换（#39 复审 P1）。
            matched_rows = [
                s
                for s in payload["students"]
                if s["match_status"] == "matched" and s["row_status"] == "committed"
            ]
            if not matched_rows:
                raise InvalidScopeParam(
                    "复用导入预览中没有任何可匹配的学生行（matched 且未暂缓），"
                    "已阻止确认：请核对文件中的学号/姓名与班级名册，避免清空同班已有成绩"
                )
            has_valid_score = any(
                src_iid in item_id_to_db_id
                and iv.get("score_status") in ("scored", "zero")
                and iv.get("score") is not None
                for s in matched_rows
                for src_iid, iv in (s.get("item_values") or {}).items()
            )
            if not has_valid_score:
                raise InvalidScopeParam(
                    "已匹配的可提交学生行中不包含任何有效小题分（全为空白或非法值），"
                    "已阻止确认：请核对小题分列内容，避免清空同班已有成绩"
                )
            action_name = "annotation_reused"
        else:
            ex_date = date.fromisoformat(payload["exam_date"]) if payload.get("exam_date") else None
            ver_q = db.query(WsPaperVersion).filter(
                WsPaperVersion.academic_year_id == ctx.academic_year_id,
                WsPaperVersion.subject == ctx.subject,
                WsPaperVersion.exam_event_id == payload["exam_event_id"],
                WsPaperVersion.exam_name == payload["exam_name"],
                WsPaperVersion.paper_variant == payload["paper_variant"],
            )
            # 同名 legacy 考试按考试日期区分场次，版本去重不得跨日期归并
            # （与 overview 的日期过滤一致，#39 复审）
            if ex_date is not None:
                ver_q = ver_q.filter(WsPaperVersion.exam_date == ex_date)
            else:
                ver_q = ver_q.filter(WsPaperVersion.exam_date.is_(None))
            existing_ver = ver_q.order_by(WsPaperVersion.version_no.desc()).first()
            next_ver = (existing_ver.version_no + 1) if existing_ver else 1
            pv = WsPaperVersion(
                academic_year_id=ctx.academic_year_id,
                exam_event_id=payload["exam_event_id"],
                exam_name=payload["exam_name"],
                exam_date=ex_date,
                subject=ctx.subject,
                paper_variant=payload["paper_variant"],
                version_no=next_ver,
                status="draft",
                source_label=payload["filename"],
            )
            db.add(pv)
            db.flush()

            for c in payload["columns"]:
                db.add(
                    WsPaperSourceColumn(
                        paper_version_id=pv.id,
                        sheet_name=payload["sheet_name"],
                        col_index=c["col_index"],
                        col_letter=c["col_letter"],
                        header_row_start=c["header_row_start"],
                        header_row_end=c["header_row_end"],
                        header_top=c["header_top"],
                        header_bottom=c["header_bottom"],
                        raw_header=c["raw_header"],
                        col_role=c["col_role"],
                        override_role=c.get("override_role"),
                        paired_col_index=c.get("paired_col_index"),
                        group_key=c.get("group_key"),
                    )
                )

            for it in payload["items"]:
                row = WsPaperScoringItem(
                    paper_version_id=pv.id,
                    item_id=it["item_id"],
                    col_key=it["col_key"],
                    source_col_index=it["source_col_index"],
                    answer_col_index=it.get("answer_col_index"),
                    source_label=it["source_label"],
                    question_no=it.get("question_no"),
                    sub_no=it.get("sub_no"),
                    group_key=it.get("group_key"),
                    group_label=it.get("group_label"),
                    has_answer_col=1 if it.get("has_answer_col") else 0,
                    is_optional=1 if it.get("is_optional") else 0,
                    # D3 (#19) 特殊计分：选做列 scoring_mode 与 is_optional 联动
                    scoring_mode="optional" if it.get("is_optional") else "regular",
                    max_points=None,  # Never guess max_points from observed max!
                    max_points_source="unknown",
                    review_status="draft",
                    sort_order=it["sort_order"],
                )
                db.add(row)
                db.flush()
                item_id_to_db_id[it["item_id"]] = row.id

            for g in payload["groups"]:
                db.add(
                    WsPaperItemGroup(
                        paper_version_id=pv.id,
                        group_key=g["group_key"],
                        group_label=g["group_label"],
                        parent_header=g.get("parent_header"),
                        max_points=None,
                        member_item_ids=g["member_item_ids"],
                        source_col_index=g.get("source_col_index"),
                        is_mixed=1 if g.get("is_mixed") else 0,
                    )
                )
            action_name = "import_confirmed"

        # Mark any previous active class import for the same paper_version & class as reverted
        prev_imports = (
            db.query(WsPaperClassImport)
            .filter(
                WsPaperClassImport.paper_version_id == pv.id,
                WsPaperClassImport.teaching_class_id == payload["teaching_class_id"],
                WsPaperClassImport.status == "confirmed",
            )
            .all()
        )
        for pi in prev_imports:
            pi.status = "reverted"
            pi.reverted_at = datetime.utcnow()
            db.query(WsPaperStudentResponse).filter(
                WsPaperStudentResponse.class_import_id == pi.id
            ).delete(synchronize_session=False)

        cls_import = WsPaperClassImport(
            paper_version_id=pv.id,
            academic_year_id=ctx.academic_year_id,
            exam_event_id=payload["exam_event_id"],
            teaching_class_id=payload["teaching_class_id"],
            filename=payload["filename"],
            file_format=payload["file_format"],
            content_digest=payload["content_digest"],
            status="confirmed",
            column_mapping_json=(payload.get("reuse_info") or {}).get("col_to_target"),
            summary_json=payload["summary"],
        )
        db.add(cls_import)
        db.flush()

        for s in payload["students"]:
            resp = WsPaperStudentResponse(
                class_import_id=cls_import.id,
                paper_version_id=pv.id,
                teaching_class_id=payload["teaching_class_id"],
                identity_id=s["identity_id"],
                row_index=s["row_index"],
                student_id_text=s["student_id_text"],
                student_name=s["student_name"],
                match_status=s["match_status"],
                row_status=s["row_status"],
                reported_total=s["reported_total"],
                computed_total=s["computed_total"],
                total_diff=s["total_diff"],
                has_rounding_diff=1 if s["has_rounding_diff"] else 0,
                check_notes=s["check_notes"],
            )
            db.add(resp)
            db.flush()

            for src_iid, iv in s["item_values"].items():
                db_item_id = item_id_to_db_id.get(src_iid)
                if db_item_id is None:
                    continue
                db.add(
                    WsPaperItemScore(
                        response_id=resp.id,
                        paper_version_id=pv.id,
                        scoring_item_id=db_item_id,
                        identity_id=s["identity_id"],
                        score=iv["score"],
                        score_status=iv["score_status"],
                        raw_answer=iv["raw_answer"],
                        raw_score_text=iv["raw_score_text"],
                    )
                )

        db.add(
            WsPaperRevisionLog(
                paper_version_id=pv.id,
                action=action_name,
                actor_teacher_id=ctx.teacher_id,
                detail_json={
                    "class_import_id": cls_import.id,
                    "teaching_class_id": payload["teaching_class_id"],
                    "filename": payload["filename"],
                    "summary": payload["summary"],
                },
            )
        )

        # 成绩提交入库后置统计脏标记（D6 / #22），驱动缓存自动重算（不改 revision_counter 以免影响 D2/D3 既有断言）
        pv.stats_stale = 1

        db.get(ImportBatch, batch.id).status = "confirmed"
        db.commit()

        try:
            os.unlink(cache_path)
        except OSError:
            pass

        return {
            "success": True,
            "paper_version_id": pv.id,
            "class_import_id": cls_import.id,
            "summary": payload["summary"],
        }
    except Exception:
        db.rollback()
        raise


@router.get("/overview")
@domain_endpoint
def get_item_analysis_overview(
    exam_key: str = Query(...),
    academic_year_id: Optional[int] = Query(None),
    teaching_class_id: Optional[int] = Query(None),
    paper_version_id: Optional[int] = Query(None),
    confirmed_only: bool = Query(False),
    db: Session = Depends(get_db),
):
    """小题概览。``confirmed_only=true`` 为正式统计口径（#19/D3）：只输出
    review_status=confirmed 的计分项——未确认项不能进入正式统计。"""
    ctx = _teaching_ctx(db, academic_year_id, teaching_class_id)
    event_id, exam_name, exam_date = _resolve_exam_selector(db, ctx, exam_key)

    pv_q = db.query(WsPaperVersion).filter(
        WsPaperVersion.academic_year_id == ctx.academic_year_id,
        WsPaperVersion.subject == ctx.subject,
    )
    if event_id is not None:
        pv_q = pv_q.filter(WsPaperVersion.exam_event_id.in_(events.event_ids(db, event_id)))
    else:
        # legacy 同名考试按日期区分场次（对齐 exam_events.filter_exam 的
        # 谓词）：不带日期的 legacy 键只看 exam_date 为空的版本（#39 复审）
        pv_q = pv_q.filter(
            WsPaperVersion.exam_event_id.is_(None),
            WsPaperVersion.exam_name == exam_name,
        )
        if exam_date is not None:
            pv_q = pv_q.filter(WsPaperVersion.exam_date == exam_date)
        else:
            pv_q = pv_q.filter(WsPaperVersion.exam_date.is_(None))
    versions = pv_q.order_by(WsPaperVersion.id.desc()).all()

    class_labels = {
        c.id: c.label
        for c in db.query(TeachingClass).filter(TeachingClass.id.in_(ctx.class_ids)).all()
    }

    selected_pv: Optional[WsPaperVersion] = None
    if paper_version_id is not None:
        selected_pv = next((v for v in versions if v.id == paper_version_id), None)
        if selected_pv is None:
            raise ResourceOutOfScope("所选试卷版本不在当前考试与学科范围内")
    elif versions:
        selected_pv = versions[0]

    version_list = [
        {
            "id": v.id,
            "paper_variant": v.paper_variant,
            "version_no": v.version_no,
            "status": v.status,
            "paper_max": v.paper_max,
            "source_label": v.source_label,
            "created_at": v.created_at.isoformat() if v.created_at else None,
        }
        for v in versions
    ]

    if selected_pv is None:
        return {
            "exam_name": exam_name,
            "paper_versions": [],
            "selected_paper_version": None,
            "class_imports": [],
            "items": [],
            "groups": [],
            "held_rows": [],
        }

    imports_q = db.query(WsPaperClassImport).filter(
        WsPaperClassImport.paper_version_id == selected_pv.id,
        WsPaperClassImport.teaching_class_id.in_(ctx.class_ids),
    )
    class_imports = imports_q.order_by(WsPaperClassImport.id.desc()).all()
    active_import_ids = [ci.id for ci in class_imports if ci.status == "confirmed"]

    scoring_items = (
        db.query(WsPaperScoringItem)
        .filter(WsPaperScoringItem.paper_version_id == selected_pv.id)
        .order_by(WsPaperScoringItem.sort_order)
        .all()
    )
    groups = (
        db.query(WsPaperItemGroup)
        .filter(WsPaperItemGroup.paper_version_id == selected_pv.id)
        .order_by(WsPaperItemGroup.id)
        .all()
    )

    # Load responses & item scores for active imports in scope
    responses = (
        db.query(WsPaperStudentResponse)
        .filter(WsPaperStudentResponse.class_import_id.in_(active_import_ids))
        .all()
        if active_import_ids
        else []
    )
    committed_resp_ids = {r.id for r in responses if r.row_status == "committed"}
    held_rows = [
        {
            "id": r.id,
            "teaching_class_id": r.teaching_class_id,
            "class_label": class_labels.get(r.teaching_class_id, str(r.teaching_class_id)),
            "row_index": r.row_index,
            "student_id_text": r.student_id_text,
            "student_name": r.student_name,
            "match_status": r.match_status,
            "reported_total": r.reported_total,
            "computed_total": r.computed_total,
            "total_diff": r.total_diff,
            "check_notes": r.check_notes or [],
        }
        for r in responses
        if r.row_status == "held"
    ]

    scores_by_item: dict[int, list[WsPaperItemScore]] = {}
    if committed_resp_ids:
        all_scores = (
            db.query(WsPaperItemScore)
            .filter(
                WsPaperItemScore.paper_version_id == selected_pv.id,
                WsPaperItemScore.response_id.in_(committed_resp_ids),
            )
            .all()
        )
        for sc in all_scores:
            scores_by_item.setdefault(sc.scoring_item_id, []).append(sc)

    item_summaries = []
    for it in scoring_items:
        if confirmed_only and it.review_status != "confirmed":
            continue
        sc_rows = scores_by_item.get(it.id, [])
        valid_nums = [r.score for r in sc_rows if r.score is not None and r.score_status in ("scored", "zero")]
        zero_cnt = sum(1 for r in sc_rows if r.score_status == "zero")
        absent_cnt = sum(1 for r in sc_rows if r.score_status == "absent")
        blank_cnt = sum(1 for r in sc_rows if r.score_status in ("blank", "optional_unselected"))
        ans_dist = Counter(
            r.raw_answer.strip()
            for r in sc_rows
            if r.raw_answer and r.score_status not in ("absent",)
        )
        item_summaries.append(
            {
                "id": it.id,
                "item_id": it.item_id,
                "col_key": it.col_key,
                "source_label": it.source_label,
                "question_no": it.question_no,
                "sub_no": it.sub_no,
                "group_key": it.group_key,
                "group_label": it.group_label,
                "has_answer_col": bool(it.has_answer_col),
                "is_optional": bool(it.is_optional),
                "max_points": it.max_points,
                "max_points_source": it.max_points_source,
                "review_status": it.review_status,
                "scoring_mode": getattr(it, "scoring_mode", None) or "regular",
                "question_type": getattr(it, "question_type", None),
                "reference_answer": getattr(it, "reference_answer", None),
                "primary_kp": getattr(it, "primary_kp", None),
                "secondary_kps": getattr(it, "secondary_kps", None) or [],
                "confirm_seq": getattr(it, "confirm_seq", None) or 0,
                "valid_count": len(valid_nums),
                "zero_count": zero_cnt,
                "absent_count": absent_cnt,
                "blank_count": blank_cnt,
                "avg_score": round(sum(valid_nums) / len(valid_nums), 2) if valid_nums else None,
                "max_observed": max(valid_nums) if valid_nums else None,
                "min_observed": min(valid_nums) if valid_nums else None,
                "answer_distribution": dict(sorted(ans_dist.items())) if ans_dist else {},
            }
        )

    return {
        "exam_name": exam_name,
        "paper_versions": version_list,
        "selected_paper_version": next(v for v in version_list if v["id"] == selected_pv.id),
        "class_imports": [
            {
                "id": ci.id,
                "teaching_class_id": ci.teaching_class_id,
                "class_label": class_labels.get(ci.teaching_class_id, str(ci.teaching_class_id)),
                "filename": ci.filename,
                "file_format": ci.file_format,
                "status": ci.status,
                "summary": ci.summary_json or {},
                "created_at": ci.created_at.isoformat() if ci.created_at else None,
            }
            for ci in class_imports
        ],
        "items": item_summaries,
        "groups": [
            {
                "group_key": g.group_key,
                "group_label": g.group_label,
                "member_item_ids": g.member_item_ids,
                "is_mixed": bool(g.is_mixed),
            }
            for g in groups
        ],
        "held_rows": held_rows,
    }


@router.post("/imports/{import_id}/revert")
@domain_endpoint
def revert_class_import(
    import_id: int,
    academic_year_id: Optional[int] = Query(None),
    db: Session = Depends(get_db),
):
    ci = db.get(WsPaperClassImport, import_id)
    if ci is None:
        raise ResourceOutOfScope("未找到对应的小题导入记录")
    ctx = _teaching_ctx(db, academic_year_id or ci.academic_year_id, ci.teaching_class_id)
    if ci.teaching_class_id not in ctx.class_ids:
        raise ResourceOutOfScope("无权限撤销其他工作台或班级的小题导入")
    if ci.status == "reverted":
        return {"success": True, "already_reverted": True, "import_id": ci.id}

    ci.status = "reverted"
    ci.reverted_at = datetime.utcnow()
    pv = db.get(WsPaperVersion, ci.paper_version_id)
    if pv is not None:
        pv.stats_stale = 1
    db.query(WsPaperStudentResponse).filter(
        WsPaperStudentResponse.class_import_id == ci.id
    ).delete(synchronize_session=False)
    db.add(
        WsPaperRevisionLog(
            paper_version_id=ci.paper_version_id,
            action="reverted",
            actor_teacher_id=ctx.teacher_id,
            detail_json={
                "class_import_id": ci.id,
                "teaching_class_id": ci.teaching_class_id,
                "filename": ci.filename,
            },
        )
    )
    db.commit()
    return {"success": True, "already_reverted": False, "import_id": ci.id}
