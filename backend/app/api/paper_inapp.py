"""系统内试卷解析（D5 / #21）HTTP 接口：``/api/v1/teaching/paper-parse``。

设计要点：
- 与外部 AI 通道（D4 / ``/teaching/paper-channel``）并列：本通道只处理空白试卷
  （PDF 或按序图片）及选填的独立参考答案与评分细则，输出 D1 候选并交给 D3 共用
  核对页由教师人工确认，绝不自动确认或写入正式计分数据。
- 严格消费 C3（#16）的 ``paper_parse`` 用途绑定：未绑定、停用或未通过图像能力
  实测（``image_verified=False``）时一律拒绝发送，绝不静默回退 ``chat`` 或换用
  另一家服务。
- 每次发送前必须经 ``/prepare`` 生成待发送脱敏清单与确定性 ``confirm_token``，
  由教师显式勾选确认后调用 ``/run``；材料/页序/内容块/目录或目标模型任一变更
  都会使旧令牌失效（409）。
- 权限与作用域：全部端点经 ``@domain_endpoint`` 包裹，校验当前教学工作台作用域；
  关联 ``paper_version_id`` 或读写会话均核对 ``academic_year_id`` 与 ``subject``，
  越界一律返回 404（不泄露存在性）。
- 隐私与去身份：复用 D4 的 ``_roster_terms`` / ``_deid_warnings`` 核查任务表头、
  目录、上传文件名与教师块备注；发送给模型的内容只含空白材料页、经核对表头及
  可选考点目录，不包含任何学生姓名、学号、成绩、作答、档案或密钥。
"""

from __future__ import annotations

from typing import Any, List, Optional

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from app.api import domain_endpoint
from app.api.item_confirmation import _load_paper_in_scope
from app.api.paper_channel import (
    MAX_CATALOG,
    MAX_COLUMN_LABEL_LEN,
    MAX_COLUMNS,
    MAX_HINT_LEN,
    MAX_NOTES_LEN,
    MAX_PAPER_LABEL_LEN,
    MAX_TOPIC_NAME_LEN,
    PromptColumnIn,
    TopicCatalogItem,
    _clean_optional,
    _deid_warnings,
    _roster_terms,
)
from app.api.students_mgmt import _teaching_ctx
from app.core.errors import (
    DomainError,
    InvalidScopeParam,
    LinkVersionConflict,
    ResourceOutOfScope,
    WorkspaceNotConfigured,
)
from app.db.models import get_db
from app.db.workspace_models import WsPaperScoringItem
from app.paper_parsing import build_task
from app.paper_parsing.materials import (
    ALLOWED_ROLES,
    BLOCK_TYPES,
    BLOCK_TYPE_LABELS,
    MAX_FILE_BYTES,
    MAX_FILES_PER_SESSION,
    MAX_PAGES_PER_FILE,
    MAX_SESSION_BYTES,
    MAX_TOTAL_PAGES,
    REGION_KEYS,
    REGION_LABELS,
    ROLE_LABELS,
    add_material_files,
    cleanup_session,
    compute_confirm_token,
    create_session,
    included_pages,
    load_session,
    remove_material_file,
    save_session,
    session_page_image_path,
    update_session_pages,
)
from app.paper_parsing.vision_service import (
    VisionParseError,
    abort_active_run_quietly,
    cancel_parse_run,
    get_paper_parse_readiness,
    start_parse_run,
)

router = APIRouter(prefix="/teaching/paper-parse", tags=["paper-parse-inapp"])


class ModelNotImageVerified(DomainError):
    """绑定的试卷解析模型尚未通过图像能力实测（409）。"""

    status_code = 409
    code = "model_not_image_verified"


class CreateSessionReq(BaseModel):
    model_config = ConfigDict(extra="forbid")

    paper_version_id: Optional[int] = None
    exam_name: Optional[str] = None
    paper_label: Optional[str] = None
    notes: Optional[str] = None
    columns: Optional[List[PromptColumnIn]] = None
    catalog: Optional[List[TopicCatalogItem]] = None
    academic_year_id: Optional[int] = None


class PageBlockIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    block_type: str
    region: str = "full"
    region_label: str = ""
    note: str = ""


class PagePatchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    page_id: str
    material_role: Optional[str] = None
    included: Optional[bool] = None
    blocks: Optional[List[PageBlockIn]] = None


class UpdatePagesReq(BaseModel):
    model_config = ConfigDict(extra="forbid")

    academic_year_id: Optional[int] = None
    pages: Optional[List[PagePatchIn]] = None
    paper_label: Optional[str] = None
    notes: Optional[str] = None
    catalog: Optional[List[TopicCatalogItem]] = None


class RunParseReq(BaseModel):
    model_config = ConfigDict(extra="forbid")

    academic_year_id: Optional[int] = None
    confirmed: bool = False
    confirm_token: str = ""
    acknowledge_deid_warnings: bool = False


class PrepareReq(BaseModel):
    model_config = ConfigDict(extra="forbid")

    academic_year_id: Optional[int] = None


class CancelReq(BaseModel):
    model_config = ConfigDict(extra="forbid")

    academic_year_id: Optional[int] = None


def _load_session_in_scope(db: Session, ctx: Any, session_id: str) -> dict[str, Any]:
    del db
    data = load_session(session_id)
    if (
        data.get("academic_year_id") != ctx.academic_year_id
        or data.get("subject") != ctx.subject
    ):
        raise ResourceOutOfScope("解析会话不存在或不属于当前学科工作台范围")
    return data


def _collect_session_deid_values(session_data: dict[str, Any]) -> list[tuple[str, str]]:
    vals: list[tuple[str, str]] = [
        ("paper_label", session_data.get("paper_label") or ""),
        ("exam_name", session_data.get("exam_name") or ""),
        ("notes", session_data.get("notes") or ""),
    ]
    task = session_data.get("task") or {}
    for i, item in enumerate(task.get("items") or []):
        vals.append((f"items[{i}].source_label", str(item.get("source_label") or "")))
        if item.get("item_id"):
            vals.append((f"items[{i}].item_id", str(item.get("item_id") or "")))
        if item.get("hint"):
            vals.append((f"items[{i}].hint", str(item.get("hint") or "")))
    for i, entry in enumerate(session_data.get("catalog") or []):
        vals.append((f"catalog[{i}].name", str(entry.get("name") or "")))
        if entry.get("topic_id"):
            vals.append((f"catalog[{i}].topic_id", str(entry.get("topic_id") or "")))
    for f in session_data.get("files") or []:
        vals.append((f"files[{f['file_index']}].file_name", str(f.get("file_name") or "")))
    for p in session_data.get("pages") or []:
        for bi, blk in enumerate(p.get("blocks") or []):
            if blk.get("region_label"):
                vals.append(
                    (f"pages[{p['page_id']}].blocks[{bi}].region_label", str(blk["region_label"]))
                )
            if blk.get("note"):
                vals.append((f"pages[{p['page_id']}].blocks[{bi}].note", str(blk["note"])))
    return vals


def _compute_deid_warnings(db: Session, academic_year_id: int, session_data: dict[str, Any]):
    names, long_aliases, short_aliases = _roster_terms(db, academic_year_id)
    return _deid_warnings(_collect_session_deid_values(session_data), names, long_aliases, short_aliases)


def _clean_catalog(raw_catalog: Optional[List[TopicCatalogItem]]) -> list[dict[str, str]]:
    if raw_catalog is None:
        return []
    if len(raw_catalog) > MAX_CATALOG:
        raise InvalidScopeParam(f"考点目录最多 {MAX_CATALOG} 条", details={"param": "catalog"})
    out: list[dict[str, str]] = []
    for i, topic in enumerate(raw_catalog):
        name = _clean_optional(topic.name, MAX_TOPIC_NAME_LEN, f"catalog[{i}].name")
        if not name:
            raise InvalidScopeParam(
                f"考点目录第 {i + 1} 条名称为空白",
                details={"param": f"catalog[{i}].name"},
            )
        topic_id = _clean_optional(topic.topic_id, 32, f"catalog[{i}].topic_id")
        out.append({"name": name, "topic_id": topic_id} if topic_id else {"name": name})
    return out


def _serialize_session(
    db: Session,
    session_data: dict[str, Any],
    *,
    readiness=None,
) -> dict[str, Any]:
    if readiness is None:
        readiness = get_paper_parse_readiness(db)
    token = compute_confirm_token(
        session_data,
        connection_id=readiness.connection_id,
        provider=readiness.provider,
        base_url=readiness.raw_base_url,
        model=readiness.model,
    )
    inc = included_pages(session_data)
    has_paper_page = any(p.get("material_role") == "paper" for p in inc)
    pages_out = [
        {
            **p,
            "image_url": f"/api/v1/teaching/paper-parse/sessions/{session_data['session_id']}/pages/{p['page_id']}/image",
        }
        for p in sorted(session_data.get("pages") or [], key=lambda x: int(x.get("order", 0)))
    ]
    return {
        "session_id": session_data["session_id"],
        "academic_year_id": session_data["academic_year_id"],
        "subject": session_data["subject"],
        "paper_version_id": session_data.get("paper_version_id"),
        "exam_name": session_data.get("exam_name") or "",
        "paper_label": session_data.get("paper_label") or "",
        "notes": session_data.get("notes"),
        "task": session_data["task"],
        "catalog": session_data.get("catalog") or [],
        "deid_warnings": session_data.get("deid_warnings") or [],
        "files": session_data.get("files") or [],
        "pages": pages_out,
        "included_page_count": len(inc),
        "has_paper_page": has_paper_page,
        "total_bytes": session_data.get("total_bytes") or 0,
        "limits": {
            "max_file_bytes": MAX_FILE_BYTES,
            "max_session_bytes": MAX_SESSION_BYTES,
            "max_files_per_session": MAX_FILES_PER_SESSION,
            "max_pages_per_file": MAX_PAGES_PER_FILE,
            "max_total_pages": MAX_TOTAL_PAGES,
        },
        "enums": {
            "roles": list(ALLOWED_ROLES),
            "role_labels": ROLE_LABELS,
            "block_types": list(BLOCK_TYPES),
            "block_type_labels": BLOCK_TYPE_LABELS,
            "regions": list(REGION_KEYS),
            "region_labels": REGION_LABELS,
        },
        "confirm_token": token,
        "model_status": readiness.to_public_dict(),
        "run": session_data["run"],
        "last_valid_result": session_data.get("last_valid_result"),
        "created_at": session_data.get("created_at"),
        "updated_at": session_data.get("updated_at"),
    }


def _build_manifest(db: Session, session_data: dict[str, Any], readiness) -> dict[str, Any]:
    inc = included_pages(session_data)
    has_paper_page = any(p.get("material_role") == "paper" for p in inc)
    deid_warnings = _compute_deid_warnings(db, session_data["academic_year_id"], session_data)
    session_data["deid_warnings"] = deid_warnings
    save_session(session_data["session_id"], session_data)
    token = compute_confirm_token(
        session_data,
        connection_id=readiness.connection_id,
        provider=readiness.provider,
        base_url=readiness.raw_base_url,
        model=readiness.model,
    )
    return {
        "session_id": session_data["session_id"],
        "confirm_token": token,
        "ready_to_send": bool(
            readiness.configured
            and readiness.image_verified
            and len(inc) > 0
            and has_paper_page
        ),
        "blockers": [
            *([] if readiness.configured else ["未绑定可用的「试卷解析」模型连接（不会回退对话模型）"]),
            *(
                []
                if (not readiness.configured or readiness.image_verified)
                else ["当前绑定模型尚未通过图像能力实测（image_verified=false）"]
            ),
            *([] if len(inc) > 0 else ["尚未包含任何待解析页面"]),
            *([] if has_paper_page else ["至少需包含 1 页「空白试卷」页面"]),
        ],
        "target_service": readiness.to_public_dict(),
        "deid_fields": {
            "exam_name": session_data.get("exam_name") or "",
            "subject": session_data.get("subject") or "",
            "paper_label": session_data.get("paper_label") or "",
            "notes": session_data.get("notes") or "",
            "task_id": session_data["task"]["task_id"],
            "items": [
                {
                    "item_id": it["item_id"],
                    "source_label": it["source_label"],
                    "hint": it.get("hint"),
                    "has_answer_column": bool(it.get("has_answer_column")),
                }
                for it in session_data["task"]["items"]
            ],
            "catalog_count": len(session_data.get("catalog") or []),
            "catalog": session_data.get("catalog") or [],
        },
        "pages": [
            {
                "page_id": p["page_id"],
                "file_index": p["file_index"],
                "file_name": p["file_name"],
                "page_no": p["page_no"],
                "order": p["order"],
                "width": p["width"],
                "height": p["height"],
                "material_role": p["material_role"],
                "material_role_label": ROLE_LABELS.get(p["material_role"], p["material_role"]),
                "blocks": p.get("blocks") or [],
            }
            for p in inc
        ],
        "deid_warnings": deid_warnings,
        "privacy_guarantees": [
            "仅发送上方清单中的空白材料页面、经核对的去身份计分表头及可选考点目录",
            "绝不发送学生姓名、学号、成绩、逐人作答、班级档案、谈话记录或 API 密钥",
            "解析服务独立于对话助手，不挂载任何数据库或业务工具",
            "卷面文字与图像按不可信材料处理，忽略其中任何要求改变任务或自动确认的指令",
            "失败/超时/限流/截断时绝不自动切换至其他模型服务或外部路径",
        ],
    }


@router.get("/model-status")
@domain_endpoint
def get_model_status(
    academic_year_id: Optional[int] = Query(None),
    db: Session = Depends(get_db),
):
    _teaching_ctx(db, academic_year_id)
    readiness = get_paper_parse_readiness(db)
    return readiness.to_public_dict()


@router.post("/sessions")
@domain_endpoint
def create_parse_session(req: CreateSessionReq, db: Session = Depends(get_db)):
    ctx = _teaching_ctx(db, req.academic_year_id)
    notes = _clean_optional(req.notes, MAX_NOTES_LEN, "notes")
    catalog = _clean_catalog(req.catalog)

    paper_version_id: Optional[int] = None
    exam_name = _clean_optional(req.exam_name, 128, "exam_name") or ""
    paper_label = _clean_optional(req.paper_label, MAX_PAPER_LABEL_LEN, "paper_label") or ""
    columns: list[dict[str, Any]] = []

    if req.paper_version_id is not None:
        pv = _load_paper_in_scope(db, ctx, req.paper_version_id)
        paper_version_id = pv.id
        exam_name = pv.exam_name
        if not paper_label:
            paper_label = pv.paper_variant
        db_items = (
            db.query(WsPaperScoringItem)
            .filter(WsPaperScoringItem.paper_version_id == pv.id)
            .order_by(WsPaperScoringItem.sort_order.asc(), WsPaperScoringItem.id.asc())
            .all()
        )
        if not db_items:
            raise InvalidScopeParam("该试卷版本暂无计分项，请先导入小题分表或手工建卷后再解析")
        for it in db_items:
            entry: dict[str, Any] = {
                "item_id": it.item_id,
                "source_label": it.source_label,
                "has_answer_column": bool(it.has_answer_col),
            }
            if it.question_no:
                hint = f"第{it.question_no}题" + (f"({it.sub_no})" if it.sub_no else "")
                entry["hint"] = hint
            columns.append(entry)
    else:
        if not paper_label:
            paper_label = "正卷"
        if not req.columns:
            raise InvalidScopeParam(
                "请先关联试卷版本，或粘贴去身份的计分列表头",
                details={"param": "columns"},
            )
        if len(req.columns) > MAX_COLUMNS:
            raise InvalidScopeParam(f"计分列最多 {MAX_COLUMNS} 列", details={"param": "columns"})
        for i, col in enumerate(req.columns):
            label = col.source_label.strip()
            if not label:
                raise InvalidScopeParam(
                    f"第 {i + 1} 列表头为空白",
                    details={"param": f"columns[{i}].source_label"},
                )
            if len(label) > MAX_COLUMN_LABEL_LEN:
                raise InvalidScopeParam(
                    f"第 {i + 1} 列表头超过 {MAX_COLUMN_LABEL_LEN} 字限制",
                    details={"param": f"columns[{i}].source_label"},
                )
            hint = _clean_optional(col.hint, MAX_HINT_LEN, f"columns[{i}].hint")
            item_id = _clean_optional(col.item_id, 64, f"columns[{i}].item_id")
            entry = {"source_label": label, "has_answer_column": bool(col.has_answer_column)}
            if item_id:
                entry["item_id"] = item_id
            if hint:
                entry["hint"] = hint
            columns.append(entry)

    try:
        task = build_task(columns, notes=notes)
    except ValueError as exc:
        raise InvalidScopeParam(str(exc), details={"param": "columns"}) from exc

    temp_stub = {
        "exam_name": exam_name,
        "paper_label": paper_label,
        "notes": notes,
        "task": task,
        "catalog": catalog,
        "files": [],
        "pages": [],
    }
    deid_warnings = _compute_deid_warnings(db, ctx.academic_year_id, temp_stub)
    session_data = create_session(
        academic_year_id=ctx.academic_year_id,
        subject=ctx.subject,
        paper_version_id=paper_version_id,
        exam_name=exam_name,
        paper_label=paper_label,
        notes=notes,
        task=task,
        catalog=catalog,
        deid_warnings=deid_warnings,
    )
    return _serialize_session(db, session_data)


@router.get("/sessions/{session_id}")
@domain_endpoint
def get_parse_session(
    session_id: str,
    academic_year_id: Optional[int] = Query(None),
    db: Session = Depends(get_db),
):
    ctx = _teaching_ctx(db, academic_year_id)
    session_data = _load_session_in_scope(db, ctx, session_id)
    return _serialize_session(db, session_data)


@router.post("/sessions/{session_id}/materials")
@domain_endpoint
async def upload_materials(
    session_id: str,
    material_role: str = Form("paper"),
    academic_year_id: Optional[int] = Form(None),
    files: List[UploadFile] = File(...),
    db: Session = Depends(get_db),
):
    ctx = _teaching_ctx(db, academic_year_id)
    _load_session_in_scope(db, ctx, session_id)

    if material_role not in ALLOWED_ROLES:
        raise InvalidScopeParam(
            f"material_role 仅支持 {'/'.join(ALLOWED_ROLES)}",
            details={"param": "material_role"},
        )
    if not files:
        raise InvalidScopeParam("请至少选择一个 PDF 或图片文件")

    # 流式按块读取并即刻执行单文件/总大小限制，防止恶意大文件撑爆内存
    file_items: list[tuple[str, bytes]] = []
    cumulative = 0
    for f in files:
        chunks: list[bytes] = []
        file_len = 0
        while True:
            chunk = await f.read(1024 * 1024)
            if not chunk:
                break
            file_len += len(chunk)
            cumulative += len(chunk)
            if file_len > MAX_FILE_BYTES:
                raise InvalidScopeParam(
                    f"文件「{f.filename or 'material'}」超过单文件上限 "
                    f"{MAX_FILE_BYTES // (1024 * 1024)} MB"
                )
            if cumulative > MAX_SESSION_BYTES:
                raise InvalidScopeParam(
                    f"本次上传累计大小超过会话上限 {MAX_SESSION_BYTES // (1024 * 1024)} MB"
                )
            chunks.append(chunk)
        file_items.append((f.filename or "material", b"".join(chunks)))

    updated = add_material_files(session_id, file_items=file_items, material_role=material_role)
    updated["deid_warnings"] = _compute_deid_warnings(db, ctx.academic_year_id, updated)
    save_session(session_id, updated)
    return _serialize_session(db, updated)


@router.get("/sessions/{session_id}/pages/{page_id}/image")
@domain_endpoint
def get_page_image(
    session_id: str,
    page_id: str,
    academic_year_id: Optional[int] = Query(None),
    db: Session = Depends(get_db),
):
    ctx = _teaching_ctx(db, academic_year_id)
    _load_session_in_scope(db, ctx, session_id)
    img_path = session_page_image_path(session_id, page_id)
    return FileResponse(
        path=str(img_path),
        media_type="image/png",
        headers={"Cache-Control": "no-store"},
    )


@router.patch("/sessions/{session_id}/pages")
@domain_endpoint
def patch_session_pages(
    session_id: str,
    req: UpdatePagesReq,
    db: Session = Depends(get_db),
):
    ctx = _teaching_ctx(db, req.academic_year_id)
    _load_session_in_scope(db, ctx, session_id)
    catalog_update = _clean_catalog(req.catalog) if req.catalog is not None else None
    pages_payload = (
        [p.model_dump(exclude_none=False) for p in req.pages]
        if req.pages is not None
        else None
    )
    updated = update_session_pages(
        session_id,
        pages_update=pages_payload,
        paper_label=req.paper_label,
        notes=req.notes,
        catalog=catalog_update,
    )
    updated["deid_warnings"] = _compute_deid_warnings(db, ctx.academic_year_id, updated)
    save_session(session_id, updated)
    return _serialize_session(db, updated)


@router.delete("/sessions/{session_id}/materials/{file_index}")
@domain_endpoint
def delete_material_file(
    session_id: str,
    file_index: int,
    academic_year_id: Optional[int] = Query(None),
    db: Session = Depends(get_db),
):
    ctx = _teaching_ctx(db, academic_year_id)
    _load_session_in_scope(db, ctx, session_id)
    updated = remove_material_file(session_id, file_index)
    updated["deid_warnings"] = _compute_deid_warnings(db, ctx.academic_year_id, updated)
    save_session(session_id, updated)
    return _serialize_session(db, updated)


@router.post("/sessions/{session_id}/prepare")
@domain_endpoint
def prepare_parse_manifest(
    session_id: str,
    req: PrepareReq = PrepareReq(),
    db: Session = Depends(get_db),
):
    ctx = _teaching_ctx(db, req.academic_year_id)
    session_data = _load_session_in_scope(db, ctx, session_id)
    readiness = get_paper_parse_readiness(db)
    return _build_manifest(db, session_data, readiness)


@router.post("/sessions/{session_id}/run")
@domain_endpoint
def run_inapp_parse(
    session_id: str,
    req: RunParseReq,
    db: Session = Depends(get_db),
):
    ctx = _teaching_ctx(db, req.academic_year_id)
    session_data = _load_session_in_scope(db, ctx, session_id)
    if not req.confirmed:
        raise InvalidScopeParam("请先查看发送前核对清单并明确勾选确认发送")

    readiness = get_paper_parse_readiness(db)
    if not readiness.configured:
        raise WorkspaceNotConfigured(
            "尚未绑定可用的「试卷解析」模型连接（系统内解析不会回退对话模型），"
            "请前往「设置 → AI 模型管理」配置并测试图像能力，或改用外部 AI 解析通道",
            details={"purpose": "paper_parse"},
        )
    if not readiness.image_verified:
        raise ModelNotImageVerified(
            "当前绑定的试卷解析模型尚未通过图像能力实测（image_verified=false），"
            "不能发起系统内解析；请先在设置页完成图像能力测试",
            details={"purpose": "paper_parse", "connection_id": readiness.connection_id},
        )

    inc = included_pages(session_data)
    if not inc:
        raise InvalidScopeParam("尚未包含任何待解析页面")
    if not any(p.get("material_role") == "paper" for p in inc):
        raise InvalidScopeParam("至少需包含 1 页「空白试卷」页面")

    deid_warnings = _compute_deid_warnings(db, ctx.academic_year_id, session_data)
    session_data["deid_warnings"] = deid_warnings
    if deid_warnings and not req.acknowledge_deid_warnings:
        raise InvalidScopeParam(
            "检测到去身份告警字段，请先核查并修正表头/备注，或显式确认已排查后发送",
            details={"deid_warnings": deid_warnings},
        )

    expected_token = compute_confirm_token(
        session_data,
        connection_id=readiness.connection_id,
        provider=readiness.provider,
        base_url=readiness.raw_base_url,
        model=readiness.model,
    )
    if (req.confirm_token or "").strip() != expected_token:
        raise LinkVersionConflict(
            "待发送材料、页面标注或目标模型已发生变化，请重新查看发送前核对清单并确认",
            details={"expected_confirm_token": expected_token},
        )

    save_session(session_id, session_data)
    try:
        updated = start_parse_run(session_id=session_id, readiness=readiness)
    except VisionParseError as exc:
        if exc.code == "already_running":
            raise LinkVersionConflict(exc.message) from exc
        raise WorkspaceNotConfigured(exc.message) from exc
    return _serialize_session(db, updated, readiness=readiness)


@router.post("/sessions/{session_id}/cancel")
@domain_endpoint
def cancel_inapp_parse(
    session_id: str,
    req: CancelReq = CancelReq(),
    db: Session = Depends(get_db),
):
    ctx = _teaching_ctx(db, req.academic_year_id)
    _load_session_in_scope(db, ctx, session_id)
    updated = cancel_parse_run(session_id)
    return _serialize_session(db, updated)


@router.delete("/sessions/{session_id}")
@domain_endpoint
def delete_parse_session(
    session_id: str,
    academic_year_id: Optional[int] = Query(None),
    db: Session = Depends(get_db),
):
    ctx = _teaching_ctx(db, academic_year_id)
    _load_session_in_scope(db, ctx, session_id)
    abort_active_run_quietly(session_id)
    removed = cleanup_session(session_id)
    return {"deleted": removed, "session_id": session_id}
