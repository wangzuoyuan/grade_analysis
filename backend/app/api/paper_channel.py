"""外部 AI 通道（D4 / #20）：按本场生成完整提示词与解析结果回填预览。

与「系统内解析」（#21）并列的教师自备外部 AI 路径：应用不需要任何模型
密钥，全程不调用后端模型，断网也能生成提示词与回填校验。

- ``POST /teaching/paper-channel/prompt``：按 D1 通用模板生成本场专用提示词。
  任务只含卷别、任务号与去身份计分列（原表头列名 + 定位提示）；学生姓名、
  学号、分数、作答、备注、密钥一律不得进入任务——生成前按本学年名册与
  关键字做脱敏核查，异常表头以 warnings 返回，由教师先核查再使用。
- ``POST /teaching/paper-channel/preview``：粘贴或上传的解析结果只做
  限大小 → 严格解析（拒绝重复键 / NaN / 非 UTF-8）→ 共享校验
  （``paper_parsing.validate_parsing_result``），逐条返回带路径的问题；
  校验通过也只返回按任务还原行序并白名单净化的预览载荷，不写任何正式
  数据。确认动作由 #19 核对页负责（D2 持久化上线后在此接线），本通道
  不产生、不修改任何确认状态。
"""

from __future__ import annotations

import json
import re
from decimal import Decimal
from typing import Any, List, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from app.api import domain_endpoint
from app.core.errors import InvalidScopeParam
from app.db.models import get_db
from app.paper_parsing import (
    build_prompt,
    build_task,
    load_json_document,
    normalize_result_fields,
    reorder_items_to_task,
    validate_parsing_result,
)

router = APIRouter(prefix="/teaching/paper-channel", tags=["paper-channel"])

# 输入上限：先限大小，再解析校验。响应文本按 UTF-8 字节数计。
MAX_COLUMNS = 500
MAX_CATALOG = 200
MAX_COLUMN_LABEL_LEN = 120
MAX_HINT_LEN = 120
MAX_NOTES_LEN = 500
MAX_PAPER_LABEL_LEN = 100
MAX_TOPIC_NAME_LEN = 60
MAX_RESPONSE_BYTES = 2_000_000
MAX_TASK_JSON_BYTES = 1_000_000

# 表头里出现即视为异常的关键字：学生身份、备注、密钥类（大小写不敏感）。
_DEID_KEYWORD_RULES = (
    ("疑似密钥或凭据字段", r"密码|密钥|token|api[_-]?key|secret"),
    ("疑似身份或备注字段", r"姓名|学号|备注"),
)


class PromptColumnIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_id: Optional[str] = None
    source_label: str
    hint: Optional[str] = None
    has_answer_column: bool = False


class TopicCatalogItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    topic_id: Optional[str] = None


class PaperPromptReq(BaseModel):
    model_config = ConfigDict(extra="forbid")

    exam_name: Optional[str] = None
    subject: Optional[str] = None
    paper_label: str
    notes: Optional[str] = None
    columns: List[PromptColumnIn]
    catalog: Optional[List[TopicCatalogItem]] = None
    academic_year_id: Optional[int] = None


class PaperPreviewReq(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task: Any
    response_text: str


def _clean_optional(value: Optional[str], limit: int, field: str) -> Optional[str]:
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    if len(text) > limit:
        raise InvalidScopeParam(f"{field} 超过 {limit} 字限制", details={"param": field})
    return text


def _roster_terms(db: Session, academic_year_id: Optional[int]):
    """本学年名册的姓名与学号集合，供脱敏核查。

    姓名取全部身份行的 display_name（两域共用同一张身份表）；学号按学年
    过滤（缺学年上下文时取全部），按长度拆分为：
    - long_aliases（>= 4 字）：包含匹配；
    - short_aliases（1~3 字）：完整字段精确匹配，避免短串在普通编号中误报。
    仅用于本地告警，不出库、不上传。
    """
    from app.db.workspace_models import WsStudentAlias, WsStudentIdentity

    names = sorted(
        {
            row[0].strip()
            for row in db.query(WsStudentIdentity.display_name)
            .filter(WsStudentIdentity.display_name.isnot(None))
            .all()
            if row[0] and len(row[0].strip()) >= 2
        }
    )
    alias_q = db.query(WsStudentAlias.alias_value)
    if academic_year_id is not None:
        alias_q = alias_q.filter(WsStudentAlias.academic_year_id == academic_year_id)
    raw_aliases = {row[0].strip() for row in alias_q.all() if row[0] and row[0].strip()}
    long_aliases = sorted(a for a in raw_aliases if len(a) >= 4)
    short_aliases = {a.lower(): a for a in sorted(raw_aliases) if len(a) < 4}
    return names, long_aliases, short_aliases


def _field_deid_warning(text: str, path: str, names, long_aliases, short_aliases):
    stripped = text.strip()
    if not stripped:
        return None
    lowered = stripped.lower()
    for reason, pattern in _DEID_KEYWORD_RULES:
        if re.search(pattern, lowered):
            return {"path": path, "reason": f"{reason}「{stripped}」，请先核查表头"}
    if re.fullmatch(r"\d+(?:\.\d+)?", stripped):
        return {"path": path, "reason": f"疑似分数或数据行而非表头「{stripped}」，请先核查"}
    for name in names:
        if name in stripped:
            return {"path": path, "reason": f"疑似包含学生姓名「{name}」，请先核查"}
    matched_short = short_aliases.get(lowered)
    if matched_short is not None:
        return {"path": path, "reason": f"疑似包含学号「{matched_short}」，请先核查"}
    for alias in long_aliases:
        if alias.lower() in lowered:
            return {"path": path, "reason": f"疑似包含学号「{alias}」，请先核查"}
    return None


def _deid_warnings(values, names, long_aliases, short_aliases):
    """对 (path, text) 序列逐项脱敏核查，命中即返回告警列表。"""
    out = []
    for path, text in values:
        warning = _field_deid_warning(text, path, names, long_aliases, short_aliases)
        if warning is not None:
            out.append(warning)
    return out


def _utf8_len(text: str) -> int:
    return len(text.encode("utf-8"))


@router.post("/prompt")
@domain_endpoint
def generate_paper_prompt(req: PaperPromptReq, db: Session = Depends(get_db)):
    paper_label = _clean_optional(req.paper_label, 100, "paper_label")
    if not paper_label:
        raise InvalidScopeParam("请填写卷别（如 正卷 / A卷）", details={"param": "paper_label"})
    exam_name = _clean_optional(req.exam_name, 128, "exam_name")
    subject = _clean_optional(req.subject, 32, "subject")
    notes = _clean_optional(req.notes, MAX_NOTES_LEN, "notes")
    if not req.columns:
        raise InvalidScopeParam("请先粘贴成绩表的计分列表头", details={"param": "columns"})
    if len(req.columns) > MAX_COLUMNS:
        raise InvalidScopeParam(f"计分列最多 {MAX_COLUMNS} 列", details={"param": "columns"})

    columns = []
    for i, col in enumerate(req.columns):
        label = col.source_label.strip()
        if not label:
            raise InvalidScopeParam(
                f"第 {i + 1} 列表头为空白", details={"param": f"columns[{i}].source_label"}
            )
        if len(label) > MAX_COLUMN_LABEL_LEN:
            raise InvalidScopeParam(
                f"第 {i + 1} 列表头超过 {MAX_COLUMN_LABEL_LEN} 字限制",
                details={"param": f"columns[{i}].source_label"},
            )
        hint = _clean_optional(col.hint, MAX_HINT_LEN, f"columns[{i}].hint")
        item_id = _clean_optional(col.item_id, 64, f"columns[{i}].item_id")
        entry = {"source_label": label, "has_answer_column": col.has_answer_column}
        if item_id:
            entry["item_id"] = item_id
        if hint:
            entry["hint"] = hint
        columns.append(entry)

    catalog = []
    if req.catalog is not None:
        if len(req.catalog) > MAX_CATALOG:
            raise InvalidScopeParam(
                f"考点目录最多 {MAX_CATALOG} 条", details={"param": "catalog"}
            )
        for i, topic in enumerate(req.catalog):
            name = _clean_optional(topic.name, MAX_TOPIC_NAME_LEN, f"catalog[{i}].name")
            if not name:
                raise InvalidScopeParam(
                    f"考点目录第 {i + 1} 条名称为空白",
                    details={"param": f"catalog[{i}].name"},
                )
            topic_id = _clean_optional(topic.topic_id, 32, f"catalog[{i}].topic_id")
            catalog.append({"name": name, "topic_id": topic_id} if topic_id else {"name": name})

    names, long_aliases, short_aliases = _roster_terms(db, req.academic_year_id)
    deid_values = [
        ("paper_label", paper_label),
        ("notes", notes or ""),
        ("exam_name", exam_name or ""),
        ("subject", subject or ""),
    ]
    deid_values += [
        (f"columns[{i}].source_label", col["source_label"]) for i, col in enumerate(columns)
    ]
    deid_values += [
        (f"columns[{i}].item_id", col["item_id"]) for i, col in enumerate(columns) if "item_id" in col
    ]
    deid_values += [
        (f"columns[{i}].hint", col["hint"]) for i, col in enumerate(columns) if "hint" in col
    ]
    deid_values += [(f"catalog[{i}].name", entry["name"]) for i, entry in enumerate(catalog)]
    deid_values += [
        (f"catalog[{i}].topic_id", entry["topic_id"])
        for i, entry in enumerate(catalog)
        if "topic_id" in entry
    ]
    warnings = _deid_warnings(deid_values, names, long_aliases, short_aliases)

    try:
        task = build_task(columns, notes=notes)
    except ValueError as exc:
        raise InvalidScopeParam(str(exc), details={"param": "columns"}) from exc
    prompt = build_prompt(
        task,
        exam_name=exam_name or "",
        subject=subject or "",
        paper_label=paper_label,
        catalog=catalog or None,
    )
    return {
        "task": task,
        "prompt": prompt,
        "warnings": warnings,
        "item_count": len(task["items"]),
        "prompt_chars": len(prompt),
    }


@router.post("/preview")
@domain_endpoint
def preview_paper_result(req: PaperPreviewReq, db: Session = Depends(get_db)):
    del db  # 回填校验不读库：断网 / 无密钥同样可用
    if _utf8_len(req.response_text) > MAX_RESPONSE_BYTES:
        raise InvalidScopeParam(
            "解析结果超过 200 万字节上限，请核对是否粘贴了非解析结果内容",
            details={"param": "response_text"},
        )
    task = req.task if isinstance(req.task, dict) else None
    if task is None:
        raise InvalidScopeParam("任务必须是 JSON 对象", details={"param": "task"})
    if _utf8_len(json.dumps(task, ensure_ascii=False)) > MAX_TASK_JSON_BYTES:
        raise InvalidScopeParam("任务载荷超过大小上限，请重新生成提示词", details={"param": "task"})

    payload, parse_issues = load_json_document(req.response_text)
    if parse_issues:
        # 文档层错误无法继续（契约 §6）：只返回解析层问题与重试指引。
        return {
            "ok": False,
            "task_id": task.get("task_id"),
            "issues": [
                {"code": i.code, "path": i.path, "message": i.message} for i in parse_issues
            ],
            "summary": "JSON 解析失败，未进入结构校验。请检查是否被截断、内容是否为纯 JSON。",
            "verifiable_total": False,
            "verified_total": None,
            "payload": None,
        }

    report = validate_parsing_result(task, payload)
    result_payload = None
    if report.ok:
        # 行序按任务还原 + 白名单净化：与 D2 持久化口径一致，杜绝附加字段。
        result_payload = normalize_result_fields(reorder_items_to_task(payload, task))
    return {
        "ok": report.ok,
        "task_id": task.get("task_id"),
        "issues": [
            {"code": i.code, "path": i.path, "message": i.message} for i in report.issues
        ],
        "summary": report.summary,
        "verifiable_total": report.verifiable_total,
        "verified_total": (
            float(report.verified_total)
            if isinstance(report.verified_total, Decimal)
            else None
        ),
        "payload": result_payload,
    }
