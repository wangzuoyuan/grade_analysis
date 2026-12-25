"""Item confirmation, revision & shared review API (D3 / #19).

Builds on D2 (#18) per-paper storage and the D1 (#17) paper-parsing v1 contract.
本模块持有教师「最终校验与确认」职责（契约 §9）：

- POST /papers/create                       先建卷标注（无成绩文件），后续导入复用绑定成绩
- GET  /papers/{id}/review                  共用核对页数据（#20/#21 候选预览复用同一结构）
- POST /papers/{id}/items/confirm           单项 / 批量 / 按题号范围批量确认（含例外单改）
- POST /papers/{id}/groups/confirm          只知题组总分的组满分确认
- POST /papers/{id}/paper-max/confirm       全卷总分确认（附来源与证据）
- POST /papers/{id}/confirm-paper           整卷确认：服务端按当前版本复核
- POST /papers/{id}/unconfirm               撤销已确认项 / 整卷确认
- POST /papers/{id}/items/manual            手工补录计分项（无原列，逐人分数留空）

红线（契约 §0 / 子单验收）：
- 绝不从最高分、平均拆分或总分倒推满分；缺失满分保持 null（「两个未知」）。
- 校验失败的项保留原值（rejected），其余项照常确认；不硬凑全卷。
- 每个原分只计一次：汇总列不在计分项集合，组间成员不得重叠。
- 未确认项不能进入正式统计：overview confirmed_only=true 只输出 confirmed 项。
- 错版本（base_revision）、并发修改（revision_counter 条件更新）与重复提交
  （request_id 查重）均有保护。
- 知识点/答案等字段缺省提交不清空旧值（旧数据不静默覆盖）。

落库模型：所有确认端点先对整批载荷做纯校验（不动任何行），再统一落库；
版本推进用 ``UPDATE ... WHERE revision_counter = base_revision`` 条件更新
（与 D2 confirm 的 ImportBatch 状态锁同一模式），并发写只有一个能成功。
"""

from __future__ import annotations

import math
from datetime import datetime
from typing import Any, Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, field_validator
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.api import domain_endpoint
from app.api.item_analysis import _resolve_exam_selector
from app.api.students_mgmt import _teaching_ctx
from app.core.errors import InvalidScopeParam, LinkVersionConflict, ResourceOutOfScope
from app.db.models import get_db
from app.db.workspace_models import (
    WsPaperItemGroup,
    WsPaperItemScore,
    WsPaperRevisionLog,
    WsPaperScoringItem,
    WsPaperSourceColumn,
    WsPaperStudentResponse,
    WsPaperVersion,
)
from app.paper_parsing import new_item_id as contract_new_item_id

router = APIRouter(prefix="/teaching/item-analysis", tags=["item-analysis"])

# 分值/总分来源枚举：对齐契约 points_source + 教师核实（teacher）
POINTS_SOURCE_ENUM = ("official", "rubric", "paper", "shared_rule", "teacher")
# 特殊计分模式：regular 必做 / optional 选做 / bonus 加分 / excluded 不计分
SCORING_MODE_ENUM = ("regular", "optional", "bonus", "excluded")
_FLOAT_TOL = 1e-6


def _num_eq(a: float, b: float) -> bool:
    return abs(a - b) <= _FLOAT_TOL


def _validate_positive_points(value: Any, label: str) -> float:
    """满分/总分必须是正的有限数：拒绝 0、负数、NaN/Infinity（零分冒充未知也不行）。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InvalidScopeParam(f"{label}必须是数字")
    v = float(value)
    if not math.isfinite(v):
        raise InvalidScopeParam(f"{label}必须为有限数字（拒绝 NaN/Infinity）")
    if v <= 0:
        raise InvalidScopeParam(f"{label}必须为正数（拒绝负分与零满分）")
    return v


def _clean_optional_text(value: Any, label: str, max_len: int = 512) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str):
        raise InvalidScopeParam(f"{label}必须是字符串")
    v = value.strip()
    if not v:
        return None
    if len(v) > max_len:
        raise InvalidScopeParam(f"{label}长度超过限制（{max_len}）")
    return v


def _validate_source(value: Any, label: str) -> Optional[str]:
    v = _clean_optional_text(value, label, max_len=32)
    if v is None:
        return None
    if v not in POINTS_SOURCE_ENUM:
        raise InvalidScopeParam(
            f"{label}必须是 {'/'.join(POINTS_SOURCE_ENUM)} 之一",
            details={"allowed": list(POINTS_SOURCE_ENUM)},
        )
    return v


def _load_paper_in_scope(db: Session, ctx: Any, paper_version_id: int) -> WsPaperVersion:
    """试卷版本必须属于当前学年工作台 + 当前学科，否则一律 404（不泄露存在性）。"""
    pv = db.get(WsPaperVersion, paper_version_id)
    if (
        pv is None
        or pv.academic_year_id != ctx.academic_year_id
        or pv.subject != ctx.subject
    ):
        raise ResourceOutOfScope("试卷版本不存在或不属于当前学科工作台范围")
    return pv


def _check_base_revision(pv: WsPaperVersion, base_revision: Any) -> None:
    """乐观锁（第一道）：核对页基于 revision_counter=N 编辑，提交时必须仍是 N。"""
    if base_revision is None:
        raise InvalidScopeParam("缺少 base_revision（请刷新核对页后重试）")
    if isinstance(base_revision, bool) or not isinstance(base_revision, int) or base_revision < 1:
        raise InvalidScopeParam("base_revision 无效")
    if base_revision != pv.revision_counter:
        raise LinkVersionConflict(
            "试卷已被修改（版本过期），请刷新核对页后基于最新版本重试",
            details={"base_revision": base_revision, "current_revision": pv.revision_counter},
        )


def _bump_revision(
    db: Session, pv: WsPaperVersion, base_revision: int, *, stats_stale: bool
) -> None:
    """乐观锁（第二道，串行化并发写）：条件 UPDATE 推进修订计数器。

    两个并发请求即使都通过了第一道校验，也只有一个能把
    ``revision_counter`` 从 base_revision 推进到 base_revision+1，
    另一个条件不命中直接失败回滚（与 D2 confirm 的状态锁同一模式）。
    """
    current_stale = 1 if stats_stale else (pv.stats_stale or 0)
    locked = db.execute(
        update(WsPaperVersion)
        .where(
            WsPaperVersion.id == pv.id,
            WsPaperVersion.revision_counter == base_revision,
        )
        .values(revision_counter=base_revision + 1, stats_stale=current_stale)
    )
    if locked.rowcount != 1:
        raise LinkVersionConflict(
            "试卷版本已被并发修改，请刷新核对页后重试",
            details={"base_revision": base_revision},
        )


def _check_request_id_once(db: Session, pv_id: int, request_id: Optional[str]) -> None:
    """重复提交保护：同一试卷版本内 request_id 只允许出现一次。"""
    rid = (request_id or "").strip()
    if not rid:
        return
    logs = (
        db.query(WsPaperRevisionLog)
        .filter(WsPaperRevisionLog.paper_version_id == pv_id)
        .all()
    )
    for lg in logs:
        dj = lg.detail_json if isinstance(lg.detail_json, dict) else {}
        if dj.get("request_id") == rid:
            raise LinkVersionConflict(
                "该请求已提交过（重复提交保护），请勿重复确认",
                details={"request_id": rid, "previous_action": lg.action},
            )


def _committed_scores(db: Session, pv_id: int) -> list[WsPaperItemScore]:
    """已提交（未 held）行的逐题实得分：确认满分时据此复核超满分冲突。"""
    resp_ids = [
        r.id
        for r in db.query(WsPaperStudentResponse)
        .filter(
            WsPaperStudentResponse.paper_version_id == pv_id,
            WsPaperStudentResponse.row_status == "committed",
        )
        .all()
    ]
    if not resp_ids:
        return []
    return (
        db.query(WsPaperItemScore)
        .filter(
            WsPaperItemScore.paper_version_id == pv_id,
            WsPaperItemScore.response_id.in_(resp_ids),
        )
        .all()
    )


def _score_conflict_for_item(
    scores: list[WsPaperItemScore], item_db_id: int, max_points: float
) -> Optional[dict[str, Any]]:
    """单项实得分复核：score>max 或 score<0 都是与候选满分的冲突，两处值保留由教师裁定。"""
    values = [
        s.score
        for s in scores
        if s.scoring_item_id == item_db_id
        and s.score is not None
        and s.score_status in ("scored", "zero")
    ]
    over = [v for v in values if v > max_points + _FLOAT_TOL]
    negative = [v for v in values if v < -_FLOAT_TOL]
    if over or negative:
        parts = [f"实得分与候选满分冲突：最高实得 {max(values):g}"]
        if over:
            parts.append(f"超满分 {len(over)} 人")
        if negative:
            parts.append(f"负分 {len(negative)} 人")
        return {
            "kind": "score_vs_max",
            "claimed_max": max_points,
            "max_observed": max(values) if values else None,
            "over_max_count": len(over),
            "negative_count": len(negative),
            "message": "，".join(parts) + "；请调整满分或先修正分数数据",
        }
    return None


def _group_member_check(
    group: WsPaperItemGroup,
    member_ids: list[str],
    effective_max: dict[str, Optional[float]],
) -> Optional[dict[str, Any]]:
    """组满分与子项满分核对：齐全必须相等；部分已知必须小于（绝不倒推缺失值）。

    ``effective_max`` 用「本轮新值 + 其他成员旧值」核对，支持一次批量补录
    组内多个子项（如 3、5 一次提交与组 8 核对）。
    """
    missing = [iid for iid in member_ids if iid not in effective_max]
    if missing:
        return {
            "kind": "group_unknown_item",
            "group_key": group.group_key,
            "detail": f"题组「{group.group_label}」引用了不存在的计分项：{', '.join(missing)}",
        }
    known = [effective_max[iid] for iid in member_ids if effective_max[iid] is not None]
    unknown_count = len(member_ids) - len(known)
    known_sum = round(sum(known), 6)
    if unknown_count == 0:
        if not known or not _num_eq(known_sum, float(group.max_points)):
            return {
                "kind": "group_points_conflict",
                "group_key": group.group_key,
                "known_sum": known_sum,
                "group_max": float(group.max_points),
                "detail": (
                    f"题组「{group.group_label}」子项满分合计 {known_sum:g} 与组满分 "
                    f"{group.max_points:g} 不一致；两处值均已保留，请教师裁定"
                ),
            }
    else:
        if known and known_sum >= float(group.max_points) - _FLOAT_TOL:
            return {
                "kind": "group_points_conflict",
                "group_key": group.group_key,
                "known_sum": known_sum,
                "group_max": float(group.max_points),
                "detail": (
                    f"题组「{group.group_label}」已知子项满分之和 {known_sum:g} 已不小于组满分 "
                    f"{group.max_points:g}，其余 {unknown_count} 个未知无法成立"
                ),
            }
    return None


def _score_conflict_for_group(
    scores: list[WsPaperItemScore],
    member_db_ids: set[int],
    group_max: float,
    group_label: str,
) -> Optional[dict[str, Any]]:
    """组满分与逐人实得分合计核对（committed 行；缺考/空白不计入）。"""
    per_resp: dict[int, float] = {}
    for s in scores:
        if (
            s.scoring_item_id in member_db_ids
            and s.score is not None
            and s.score_status in ("scored", "zero")
        ):
            per_resp[s.response_id] = per_resp.get(s.response_id, 0.0) + s.score
    over = {rid: v for rid, v in per_resp.items() if v > group_max + _FLOAT_TOL}
    if over:
        return {
            "kind": "score_vs_group_max",
            "group_key": group_label,
            "over_max_count": len(over),
            "max_observed_sum": max(over.values()),
            "message": (
                f"题组「{group_label}」满分 {group_max:g}：有 {len(over)} 名学生实得合计 "
                f"最高 {max(over.values()):g} 超过组满分；请调整满分或先修正分数数据"
            ),
        }
    return None


# ─────────────────────────────────────────────────────────────
# 请求模型
# ─────────────────────────────────────────────────────────────


class ItemConfirmEntry(BaseModel):
    """单项确认载荷：字段缺省=保留旧值（旧数据不静默覆盖）；显式 null=清空可空字段。

    max_points 显式 null 视为「不修改满分」（清空满分请走撤销），避免误清已确认值。
    """

    model_config = ConfigDict(extra="forbid")
    item_id: str
    max_points: Optional[float] = None
    max_points_source: Optional[str] = None
    max_points_evidence: Optional[str] = None
    paper_path: Optional[str] = None
    question_type: Optional[str] = None
    reference_answer: Optional[str] = None
    answer_evidence: Optional[str] = None
    answer_source: Optional[str] = None
    primary_kp: Optional[str] = None
    secondary_kps: Optional[list[str]] = None
    scoring_mode: Optional[str] = None
    is_optional: Optional[bool] = None


class ItemConfirmReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_revision: int
    request_id: Optional[str] = None
    only_confident: bool = False
    # 范围批量：question_no 数值在 [from, to] 内的项应用 defaults（可被 items 例外单改覆盖）
    scope: Optional[dict[str, Any]] = None
    defaults: Optional[dict[str, Any]] = None
    items: list[ItemConfirmEntry] = []


class GroupConfirmEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    group_key: str
    max_points: float
    max_points_source: str
    max_points_evidence: Optional[str] = None


class GroupConfirmReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_revision: int
    request_id: Optional[str] = None
    groups: list[GroupConfirmEntry] = []


class PaperMaxConfirmReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_revision: int
    request_id: Optional[str] = None
    paper_max: float
    source: str
    evidence: Optional[str] = None


class ConfirmPaperReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_revision: int
    request_id: Optional[str] = None


class UnconfirmReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_revision: int
    request_id: Optional[str] = None
    item_ids: list[str] = []
    paper: bool = False
    reason: Optional[str] = None


class ManualItemEntry(BaseModel):
    """手工计分项条目（先建卷 / 手工补录共用）。

    建卷时相同 group_key 的条目自动聚合成题组（如组「第3题」含两个分问）；
    手工补录时 group_key 必须指向已存在的组（成员追加，不重叠）。
    """

    model_config = ConfigDict(extra="forbid")
    source_label: str
    question_no: Optional[str] = None
    sub_no: Optional[str] = None
    group_key: Optional[str] = None
    group_label: Optional[str] = None
    question_type: Optional[str] = None
    max_points: Optional[float] = None
    max_points_source: Optional[str] = None
    max_points_evidence: Optional[str] = None
    reference_answer: Optional[str] = None
    answer_evidence: Optional[str] = None
    answer_source: Optional[str] = None
    primary_kp: Optional[str] = None
    secondary_kps: Optional[list[str]] = None
    scoring_mode: str = "regular"
    is_optional: Optional[bool] = None

    @field_validator("source_label")
    @classmethod
    def _label_required(cls, v: str) -> str:
        if not (v or "").strip():
            raise ValueError("source_label 不能为空")
        return v.strip()


class PaperCreateReq(BaseModel):
    """先建卷标注（开发步骤 1）：无成绩文件也可先确认分值/答案/考点，后续导入复用绑定成绩。"""

    model_config = ConfigDict(extra="forbid")
    exam_key: str
    teaching_class_id: int
    academic_year_id: Optional[int] = None
    paper_variant: str = "main"
    items: list[ManualItemEntry] = []


class ManualAddItemReq(BaseModel):
    """向已有试卷版本手工补录计分项（解析器漏列 / 整题拆分问）。"""

    model_config = ConfigDict(extra="forbid")
    base_revision: int
    request_id: Optional[str] = None
    item: ManualItemEntry


# ─────────────────────────────────────────────────────────────
# 字段解析（纯函数，不动行）
# ─────────────────────────────────────────────────────────────

_ITEM_CONFIRM_FIELDS = (
    "max_points",
    "max_points_source",
    "max_points_evidence",
    "paper_path",
    "question_type",
    "reference_answer",
    "answer_evidence",
    "answer_source",
    "primary_kp",
    "secondary_kps",
    "scoring_mode",
    "is_optional",
)


def _resolve_manual_entry(entry: ManualItemEntry) -> dict[str, Any]:
    """手工条目（建卷/补录）字段校验 → 数据库值（满分正数 + 来源枚举 + 文本清理）。"""
    label = f"计分项 {entry.source_label}"
    mp = _validate_positive_points(entry.max_points, f"{label} 满分") if entry.max_points is not None else None
    if mp is not None and entry.max_points_source is None:
        raise InvalidScopeParam(f"{label} 填写满分时必须提供 max_points_source")
    mode = entry.scoring_mode
    if mode not in SCORING_MODE_ENUM:
        raise InvalidScopeParam(f"{label} scoring_mode 必须是 {'/'.join(SCORING_MODE_ENUM)} 之一")
    if entry.is_optional and mode == "regular":
        mode = "optional"
    kps = None
    if entry.secondary_kps is not None:
        if len(entry.secondary_kps) > 20:
            raise InvalidScopeParam(f"{label} 辅助考点数量无效")
        kps = [
            kv
            for kv in (_clean_optional_text(x, f"{label} 辅助考点", 128) for x in entry.secondary_kps)
            if kv
        ] or None
    return {
        "max_points": mp,
        "max_points_source": (_validate_source(entry.max_points_source, f"{label} 满分来源") or "unknown"),
        "max_points_evidence": _clean_optional_text(entry.max_points_evidence, f"{label} 满分证据"),
        "question_type": _clean_optional_text(entry.question_type, f"{label} 题型", 32),
        "reference_answer": _clean_optional_text(entry.reference_answer, f"{label} 参考答案"),
        "answer_evidence": _clean_optional_text(entry.answer_evidence, f"{label} 答案证据"),
        "answer_source": _validate_source(entry.answer_source, f"{label} 答案来源"),
        "primary_kp": _clean_optional_text(entry.primary_kp, f"{label} 主考点", 128),
        "secondary_kps": kps,
        "scoring_mode": mode,
        "is_optional": 1 if entry.is_optional else 0,
    }


def _resolve_confirm_entry(
    it: WsPaperScoringItem, fields: dict[str, Any], fields_set: set[str]
) -> tuple[dict[str, Any], Optional[dict[str, Any]]]:
    """把单个确认载荷解析成 updates（旧值 + 显式覆盖）；返回 (updates, conflict)。

    字段缺省 = 保留旧值；显式 null = 清空（max_points 例外：显式 null = 不修改）。
    校验失败抛 InvalidScopeParam（由调用方转为该项 rejected）。
    """
    label = f"计分项 {it.item_id}"
    updates: dict[str, Any] = {}

    if "max_points" in fields_set and fields.get("max_points") is not None:
        mp = _validate_positive_points(fields["max_points"], f"{label} 满分")
        updates["max_points"] = mp
        if "max_points_source" in fields_set and fields.get("max_points_source") is not None:
            updates["max_points_source"] = _validate_source(
                fields["max_points_source"], f"{label} 满分来源"
            )
        elif (it.max_points_source or "unknown") in (None, "unknown"):
            raise InvalidScopeParam(f"{label} 确认满分时必须提供 max_points_source")
    if "max_points_source" in fields_set and "max_points_source" not in updates:
        updates["max_points_source"] = _validate_source(
            fields.get("max_points_source"), f"{label} 满分来源"
        )
    if "max_points_evidence" in fields_set:
        updates["max_points_evidence"] = _clean_optional_text(
            fields.get("max_points_evidence"), f"{label} 满分证据"
        )
    if "paper_path" in fields_set:
        updates["paper_path"] = _clean_optional_text(fields.get("paper_path"), f"{label} 卷面位置", 128)
    if "question_type" in fields_set:
        updates["question_type"] = _clean_optional_text(fields.get("question_type"), f"{label} 题型", 32)
    if "reference_answer" in fields_set:
        updates["reference_answer"] = _clean_optional_text(
            fields.get("reference_answer"), f"{label} 参考答案"
        )
    if "answer_evidence" in fields_set:
        updates["answer_evidence"] = _clean_optional_text(
            fields.get("answer_evidence"), f"{label} 答案证据"
        )
    if "answer_source" in fields_set:
        updates["answer_source"] = _validate_source(fields.get("answer_source"), f"{label} 答案来源")
    if "primary_kp" in fields_set:
        updates["primary_kp"] = _clean_optional_text(fields.get("primary_kp"), f"{label} 主考点", 128)
    if "secondary_kps" in fields_set:
        kps = fields.get("secondary_kps")
        if kps is None:
            updates["secondary_kps"] = None
        else:
            if not isinstance(kps, list) or len(kps) > 20:
                raise InvalidScopeParam(f"{label} 辅助考点数量无效")
            cleaned = [
                kv
                for kv in (_clean_optional_text(x, f"{label} 辅助考点", 128) for x in kps)
                if kv
            ]
            updates["secondary_kps"] = cleaned or None
    if "scoring_mode" in fields_set:
        mode = fields.get("scoring_mode")
        if mode is not None and mode not in SCORING_MODE_ENUM:
            raise InvalidScopeParam(f"{label} scoring_mode 必须是 {'/'.join(SCORING_MODE_ENUM)} 之一")
        updates["scoring_mode"] = mode or "regular"
    if "is_optional" in fields_set:
        updates["is_optional"] = 1 if fields.get("is_optional") else 0

    # is_optional 与 scoring_mode 联动（选做列不得停留在 regular）
    final_mode = updates.get("scoring_mode", it.scoring_mode or "regular")
    final_optional = updates.get("is_optional", it.is_optional)
    if final_optional and final_mode == "regular":
        updates["scoring_mode"] = "optional"
    return updates, None


def _snapshot_item(it: WsPaperScoringItem) -> dict[str, Any]:
    """确认前后的字段快照（修订日志保留来源与版本）。"""
    return {
        "max_points": it.max_points,
        "max_points_source": it.max_points_source,
        "max_points_evidence": it.max_points_evidence,
        "paper_path": it.paper_path,
        "question_type": it.question_type,
        "reference_answer": it.reference_answer,
        "answer_evidence": it.answer_evidence,
        "answer_source": it.answer_source,
        "primary_kp": it.primary_kp,
        "secondary_kps": it.secondary_kps,
        "scoring_mode": it.scoring_mode or "regular",
        "is_optional": bool(it.is_optional),
    }


# ─────────────────────────────────────────────────────────────
# 端点：先建卷
# ─────────────────────────────────────────────────────────────


@router.post("/papers/create")
@domain_endpoint
def create_paper_manually(req: PaperCreateReq, db: Session = Depends(get_db)):
    """先建卷标注（无成绩文件）：创建 draft 试卷版本与计分项，满分一律待核对页确认。

    教师随后在核对页逐项确认；成绩文件之后通过「复用同卷标注」导入绑定。
    """
    ctx = _teaching_ctx(db, req.academic_year_id, req.teaching_class_id)
    if req.teaching_class_id not in ctx.class_ids:
        raise ResourceOutOfScope("所选教学班不在当前工作台权限范围内")
    event_id, exam_name, exam_date = _resolve_exam_selector(db, ctx, req.exam_key)
    variant = (req.paper_variant or "main").strip() or "main"
    if not req.items:
        raise InvalidScopeParam("先建卷至少需要一个计分项（items 不得为空）")
    if len(req.items) > 500:
        raise InvalidScopeParam("单卷计分项数量超限（最多 500）")

    existing_ver = (
        db.query(WsPaperVersion)
        .filter(
            WsPaperVersion.academic_year_id == ctx.academic_year_id,
            WsPaperVersion.subject == ctx.subject,
            WsPaperVersion.exam_event_id == event_id,
            WsPaperVersion.exam_name == exam_name,
            WsPaperVersion.paper_variant == variant,
        )
        .order_by(WsPaperVersion.version_no.desc())
        .first()
    )
    next_ver = (existing_ver.version_no + 1) if existing_ver else 1
    pv = WsPaperVersion(
        academic_year_id=ctx.academic_year_id,
        exam_event_id=event_id,
        exam_name=exam_name,
        exam_date=exam_date,
        subject=ctx.subject,
        paper_variant=variant,
        version_no=next_ver,
        status="draft",
        source_label="manual",
    )
    db.add(pv)
    db.flush()

    taken_ids: set[str] = set()
    group_members: dict[str, list[str]] = {}
    group_labels: dict[str, str] = {}
    for seq, entry in enumerate(req.items, start=1):
        vals = _resolve_manual_entry(entry)
        gk = _clean_optional_text(entry.group_key, "题组", 64)
        gl = _clean_optional_text(entry.group_label, "题组名", 128)
        item_id = contract_new_item_id(seq)
        while item_id in taken_ids:
            seq += 1
            item_id = contract_new_item_id(seq)
        taken_ids.add(item_id)
        if gk:
            group_members.setdefault(gk, []).append(item_id)
            if gl:
                group_labels[gk] = gl
        db.add(
            WsPaperScoringItem(
                paper_version_id=pv.id,
                item_id=item_id,
                col_key=f"manual_{item_id}",
                source_col_index=-1,  # 手工项无原列
                source_label=entry.source_label,
                question_no=_clean_optional_text(entry.question_no, "题号", 32),
                sub_no=_clean_optional_text(entry.sub_no, "小题号", 32),
                group_key=gk,
                group_label=group_labels.get(gk) if gk else None,
                max_points=vals["max_points"],
                max_points_source=vals["max_points_source"],
                max_points_evidence=vals["max_points_evidence"],
                question_type=vals["question_type"],
                reference_answer=vals["reference_answer"],
                answer_evidence=vals["answer_evidence"],
                answer_source=vals["answer_source"],
                primary_kp=vals["primary_kp"],
                secondary_kps=vals["secondary_kps"],
                scoring_mode=vals["scoring_mode"],
                is_optional=vals["is_optional"],
                review_status="draft",
                sort_order=seq,
            )
        )

    # 建卷聚合建组（max_points 留空 →「只知题组总分」在核对页确认；成员天然不重叠）
    for gk, members in group_members.items():
        db.add(
            WsPaperItemGroup(
                paper_version_id=pv.id,
                group_key=gk,
                group_label=group_labels.get(gk) or gk,
                parent_header=None,
                max_points=None,
                member_item_ids=members,
                source_col_index=None,
                is_mixed=0,
            )
        )

    db.add(
        WsPaperRevisionLog(
            paper_version_id=pv.id,
            action="paper_created",
            actor_teacher_id=ctx.teacher_id,
            detail_json={
                "item_count": len(req.items),
                "exam_name": exam_name,
                "paper_variant": variant,
            },
        )
    )
    db.commit()
    return {
        "success": True,
        "paper_version_id": pv.id,
        "version_no": pv.version_no,
        "revision_counter": pv.revision_counter,
        "item_count": len(req.items),
        "exam_name": exam_name,
    }


# ─────────────────────────────────────────────────────────────
# 端点：共用核对页数据
# ─────────────────────────────────────────────────────────────


@router.get("/papers/{paper_version_id}/review")
@domain_endpoint
def get_paper_review(
    paper_version_id: int,
    academic_year_id: Optional[int] = Query(None),
    teaching_class_id: Optional[int] = Query(None),
    db: Session = Depends(get_db),
):
    """核对页数据（共用）：左侧原始表头/卷面位置，右侧满分、证据、题型、答案、考点与冲突原因。

    待核对优先排序；未确认项不能进入正式统计（正式口径见 overview confirmed_only）。
    """
    ctx = _teaching_ctx(db, academic_year_id, teaching_class_id)
    pv = _load_paper_in_scope(db, ctx, paper_version_id)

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
    columns = (
        db.query(WsPaperSourceColumn)
        .filter(WsPaperSourceColumn.paper_version_id == pv.id)
        .order_by(WsPaperSourceColumn.col_index)
        .all()
    )
    scores = _committed_scores(db, pv.id)
    scores_by_item: dict[int, list[WsPaperItemScore]] = {}
    for s in scores:
        scores_by_item.setdefault(s.scoring_item_id, []).append(s)

    items_by_item_id = {it.item_id: it for it in items}
    effective_max = {iid: (it.max_points if it.review_status == "confirmed" else it.max_points) for iid, it in items_by_item_id.items()}

    group_rows = []
    for g in groups:
        member_ids = list(g.member_item_ids or [])
        member_rows = [items_by_item_id.get(iid) for iid in member_ids]
        known_max_sum = round(
            sum(m.max_points for m in member_rows if m is not None and m.max_points is not None), 6
        )
        known_count = sum(1 for m in member_rows if m is not None and m.max_points is not None)
        total_members = sum(1 for m in member_rows if m is not None)
        conflict_list: list[dict[str, Any]] = []
        if g.max_points is not None:
            c = _group_member_check(g, member_ids, effective_max)
            if c:
                conflict_list.append(c)
            sc = _score_conflict_for_group(
                scores,
                {m.id for m in member_rows if m is not None},
                g.max_points,
                g.group_label,
            )
            if sc:
                conflict_list.append(sc)
        group_rows.append(
            {
                "group_key": g.group_key,
                "group_label": g.group_label,
                "max_points": g.max_points,
                "max_points_source": g.max_points_source,
                "max_points_evidence": g.max_points_evidence,
                "member_item_ids": member_ids,
                "member_count": total_members,
                "member_known_count": known_count,
                "member_known_max_sum": known_max_sum,
                "is_mixed": bool(g.is_mixed),
                "source_col_index": g.source_col_index,
                "confirm_seq": g.confirm_seq,
                "conflicts": conflict_list,
            }
        )

    item_rows = []
    conflicts: list[dict[str, Any]] = []
    for it in items:
        sc_rows = scores_by_item.get(it.id, [])
        valid_nums = [
            r.score for r in sc_rows if r.score is not None and r.score_status in ("scored", "zero")
        ]
        conflict_list: list[dict[str, Any]] = []
        stored = it.conflict_json if isinstance(it.conflict_json, list) else []
        conflict_list.extend(stored)
        if it.max_points is not None:
            c = _score_conflict_for_item(sc_rows, it.id, it.max_points)
            if c:
                conflict_list.append(c)
        if it.max_points is not None and (it.max_points_source or "unknown") == "unknown":
            conflict_list.append(
                {
                    "kind": "missing_source",
                    "message": "满分已填但缺少来源，确认时必须提供来源",
                }
            )
        for c in conflict_list:
            entry = dict(c)
            entry.setdefault("item_id", it.item_id)
            conflicts.append(entry)

        item_rows.append(
            {
                "id": it.id,
                "item_id": it.item_id,
                "source_col_index": it.source_col_index,
                "col_key": it.col_key,
                "source_label": it.source_label,
                "question_no": it.question_no,
                "sub_no": it.sub_no,
                "paper_path": it.paper_path,
                "group_key": it.group_key,
                "group_label": it.group_label,
                "has_answer_col": bool(it.has_answer_col),
                "is_optional": bool(it.is_optional),
                "scoring_mode": it.scoring_mode or "regular",
                "max_points": it.max_points,
                "max_points_source": it.max_points_source,
                "max_points_evidence": it.max_points_evidence,
                "question_type": it.question_type,
                "reference_answer": it.reference_answer,
                "answer_evidence": it.answer_evidence,
                "answer_source": it.answer_source,
                "primary_kp": it.primary_kp,
                "secondary_kps": it.secondary_kps or [],
                "review_status": it.review_status,
                "confirm_seq": it.confirm_seq,
                "conflicts": conflict_list,
                "stats": {
                    "valid_count": len(valid_nums),
                    "zero_count": sum(1 for r in sc_rows if r.score_status == "zero"),
                    "absent_count": sum(1 for r in sc_rows if r.score_status == "absent"),
                    "blank_count": sum(
                        1 for r in sc_rows if r.score_status in ("blank", "optional_unselected")
                    ),
                    "avg_score": round(sum(valid_nums) / len(valid_nums), 2) if valid_nums else None,
                    "max_observed": max(valid_nums) if valid_nums else None,
                    "min_observed": min(valid_nums) if valid_nums else None,
                },
            }
        )

    # 待核对优先：未确认在前，其次按题序
    item_rows.sort(key=lambda r: (0 if r["review_status"] != "confirmed" else 1, r["id"]))

    confirmed_count = sum(1 for r in item_rows if r["review_status"] == "confirmed")
    # 全卷合计核对（绝不硬凑）：仅当所有项均为必做且满分齐全时才可核对
    all_known = bool(item_rows) and all(r["max_points"] is not None for r in item_rows)
    all_regular = bool(item_rows) and all(
        r["scoring_mode"] == "regular" and not r["is_optional"] for r in item_rows
    )
    computed_total: Optional[float] = None
    verifiable_total = False
    if pv.paper_max is not None and all_known and all_regular:
        computed_total = round(sum(r["max_points"] for r in item_rows), 6)
        verifiable_total = True
        if not _num_eq(computed_total, pv.paper_max):
            conflicts.append(
                {
                    "kind": "total_mismatch",
                    "computed_total": computed_total,
                    "paper_max": pv.paper_max,
                    "detail": (
                        f"全卷总分不一致：分项合计 {computed_total:g} 与全卷总分 {pv.paper_max:g} 不同；"
                        "两处值均已保留，请教师裁定"
                    ),
                }
            )

    return {
        "paper_version": {
            "id": pv.id,
            "version_no": pv.version_no,
            "status": pv.status,
            "paper_variant": pv.paper_variant,
            "exam_name": pv.exam_name,
            "exam_event_id": pv.exam_event_id,
            "paper_max": pv.paper_max,
            "paper_max_source": pv.paper_max_source,
            "paper_max_evidence": pv.paper_max_evidence,
            "revision_counter": pv.revision_counter,
            "stats_stale": bool(pv.stats_stale),
            "confirmed_at": pv.confirmed_at.isoformat() if pv.confirmed_at else None,
            "source_label": pv.source_label,
        },
        "columns": [
            {
                "col_index": c.col_index,
                "col_letter": c.col_letter,
                "header_top": c.header_top,
                "header_bottom": c.header_bottom,
                "raw_header": c.raw_header,
                "col_role": c.col_role,
                "override_role": c.override_role,
                "group_key": c.group_key,
            }
            for c in columns
        ],
        "items": item_rows,
        "groups": group_rows,
        "conflicts": conflicts,
        "summary": {
            "total_items": len(item_rows),
            "confirmed_items": confirmed_count,
            "pending_items": len(item_rows) - confirmed_count,
            "conflict_items": sum(1 for r in item_rows if r["conflicts"]),
            "verifiable_total": verifiable_total,
            "computed_total": computed_total,
            "paper_max_match": (_num_eq(computed_total, pv.paper_max) if verifiable_total else None),
        },
    }


# ─────────────────────────────────────────────────────────────
# 端点：计分项确认（单项 / 批量 / 范围批量）
# ─────────────────────────────────────────────────────────────


def _resolve_scope_ids(
    items: list[WsPaperScoringItem], scope: Optional[dict[str, Any]]
) -> set[str]:
    """范围批量：question_no 可数值化且落在 [from, to] 的项（例外用 items 显式覆盖）。"""
    if not scope:
        return set()
    try:
        lo = int(str(scope.get("question_no_from")).strip())
        hi = int(str(scope.get("question_no_to")).strip())
    except (TypeError, ValueError, AttributeError):
        raise InvalidScopeParam("范围批量参数无效：question_no_from/to 必须是题号数字") from None
    if lo > hi:
        raise InvalidScopeParam("范围批量参数无效：起点题号大于终点题号")
    picked: set[str] = set()
    for it in items:
        if it.question_no is None:
            continue
        try:
            q = int(str(it.question_no).strip())
        except ValueError:
            continue
        if lo <= q <= hi:
            picked.add(it.item_id)
    return picked


@router.post("/papers/{paper_version_id}/items/confirm")
@domain_endpoint
def confirm_paper_items(
    paper_version_id: int, req: ItemConfirmReq, db: Session = Depends(get_db)
):
    """单项 / 批量 / 按题号范围批量确认（例外单改）。

    流程：先整批纯校验（满分正数、来源必填、组核对用「本轮新值+旧值」、
    实得分复核），失败的项保留原值（rejected；only_confident=true 时 skipped），
    通过的项统一落库并推进修订计数器。
    修订（已确认项再确认）保留来源与版本：旧值写入修订日志，stats_stale 置位。
    """
    ctx = _teaching_ctx(db, None, None)
    pv = _load_paper_in_scope(db, ctx, paper_version_id)
    _check_base_revision(pv, req.base_revision)
    _check_request_id_once(db, pv.id, req.request_id)
    if not req.items and not req.scope:
        raise InvalidScopeParam("确认载荷为空：请提供 items 或范围 scope")
    if req.defaults is not None and req.scope is None:
        raise InvalidScopeParam("defaults 必须与范围 scope 搭配使用")

    items = (
        db.query(WsPaperScoringItem)
        .filter(WsPaperScoringItem.paper_version_id == pv.id)
        .all()
    )
    items_by_item_id = {it.item_id: it for it in items}
    groups_by_key = {
        g.group_key: g
        for g in db.query(WsPaperItemGroup)
        .filter(WsPaperItemGroup.paper_version_id == pv.id)
        .all()
    }
    scores = _committed_scores(db, pv.id)

    explicit_ids = [e.item_id for e in req.items]
    unknown_ids = sorted({i for i in explicit_ids if i not in items_by_item_id})
    if unknown_ids:
        raise ResourceOutOfScope(f"计分项不存在：{', '.join(unknown_ids[:8])}")
    if len(set(explicit_ids)) != len(explicit_ids):
        raise InvalidScopeParam("items 中存在重复 item_id")

    scope_ids = _resolve_scope_ids(items, req.scope)
    scope_only = sorted(scope_ids - set(explicit_ids))

    # ── 阶段 1：整批纯校验（不动行）──
    # resolved: item_id -> (it, updates)；先 items 显式（优先），后 scope+defaults
    resolved: list[tuple[WsPaperScoringItem, dict[str, Any]]] = []
    results: list[dict[str, Any]] = []
    rejected_ids: set[str] = set()

    def _reject(item_id: str, code: str, message: str, conflict: Optional[dict[str, Any]] = None) -> None:
        rejected_ids.add(item_id)
        row: dict[str, Any] = {"item_id": item_id, "status": "rejected", "code": code, "message": message}
        if conflict is not None:
            row["conflict"] = conflict
        results.append(row)

    for entry in req.items:
        it = items_by_item_id[entry.item_id]
        try:
            updates, _ = _resolve_confirm_entry(it, entry.model_dump(), set(entry.model_fields_set))
        except InvalidScopeParam as exc:
            _reject(it.item_id, "invalid_value", exc.message)
            continue
        resolved.append((it, updates))

    if req.defaults and scope_only:
        allowed = set(_ITEM_CONFIRM_FIELDS)
        fields = {k: v for k, v in req.defaults.items() if k in allowed}
        for iid in scope_only:
            it = items_by_item_id[iid]
            try:
                updates, _ = _resolve_confirm_entry(it, fields, set(fields.keys()))
            except InvalidScopeParam as exc:
                _reject(iid, "invalid_value", exc.message)
                continue
            resolved.append((it, updates))

    # 组核对用「本轮新值 + 其他成员旧值」——支持一次批量补录组内多个子项
    updates_by_id = {it.item_id: ups for it, ups in resolved}
    effective_max: dict[str, Optional[float]] = {
        iid: (it.max_points if iid not in updates_by_id else updates_by_id[iid].get("max_points", it.max_points))
        for iid, it in items_by_item_id.items()
    }

    checked: list[tuple[WsPaperScoringItem, dict[str, Any]]] = []
    conflicts_to_mark: list[tuple[WsPaperScoringItem, dict[str, Any]]] = []
    for it, updates in resolved:
        new_max = updates.get("max_points", it.max_points)
        if new_max is not None:
            g = groups_by_key.get(it.group_key) if it.group_key else None
            if g is not None and g.max_points is not None:
                c = _group_member_check(g, list(g.member_item_ids or []), effective_max)
                if c:
                    _reject(it.item_id, c["kind"], c["detail"], c)
                    conflicts_to_mark.append((it, c))
                    continue
            sc = _score_conflict_for_item(scores, it.id, new_max)
            if sc:
                _reject(it.item_id, sc["kind"], sc["message"], sc)
                conflicts_to_mark.append((it, sc))
                continue
        checked.append((it, updates))

    skipped_rows = [
        {"item_id": r["item_id"], "status": "skipped", "code": r["code"], "message": r["message"]}
        for r in results
    ] if req.only_confident else []
    final_results: list[dict[str, Any]] = skipped_rows if req.only_confident else list(results)
    to_commit = [] if req.only_confident else checked
    to_mark = [] if req.only_confident else conflicts_to_mark

    # ── 阶段 2：统一落库 ──
    confirmed_any = False
    revised_any = False
    revised_item_ids: list[str] = []
    rid = (req.request_id or "").strip() or None
    try:
        # 拒绝项把冲突两处值持久化（未裁定冲突）：核对页持续展示
        # 「候选满分 vs 观察最高实得」，教师裁定后随下次成功确认清除。
        confirmed_ids = {it.item_id for it, _ in to_commit}
        for it, conflict in to_mark:
            if it.item_id in confirmed_ids:
                continue
            it.conflict_json = [dict(conflict, kind=conflict["kind"], message=conflict.get("message") or conflict.get("detail"))]

        for it, updates in to_commit:
            was_confirmed = it.review_status == "confirmed"
            old = _snapshot_item(it)
            for k, v in updates.items():
                setattr(it, k, v)
            it.review_status = "confirmed"
            it.confirm_seq = (it.confirm_seq or 0) + 1
            it.confirmed_by = ctx.teacher_id
            it.confirmed_at = datetime.utcnow()
            it.conflict_json = []  # 本次确认通过即视为对既有冲突的裁定
            db.add(
                WsPaperRevisionLog(
                    paper_version_id=pv.id,
                    action="item_revised" if was_confirmed else "item_confirmed",
                    actor_teacher_id=ctx.teacher_id,
                    detail_json={
                        "request_id": rid,
                        "item_id": it.item_id,
                        "confirm_seq": it.confirm_seq,
                        "old": old,
                        "new": _snapshot_item(it),
                    },
                )
            )
            confirmed_any = True
            if was_confirmed:
                revised_any = True
                revised_item_ids.append(it.item_id)
            if not req.only_confident:
                final_results.append(
                    {
                        "item_id": it.item_id,
                        "status": "confirmed",
                        "confirm_seq": it.confirm_seq,
                        "was_revision": was_confirmed,
                    }
                )
            else:
                final_results.append(
                    {
                        "item_id": it.item_id,
                        "status": "confirmed",
                        "confirm_seq": it.confirm_seq,
                        "was_revision": was_confirmed,
                    }
                )

        paper_unconfirmed = False
        paper_problems: list[dict[str, Any]] = []
        paper_recheck_warning: Optional[str] = None
        if confirmed_any:
            paper_unconfirmed, paper_problems, paper_recheck_warning = (
                _invalidate_paper_confirmation_if_broken(
                    db, pv, actor_teacher_id=ctx.teacher_id, request_id=rid
                )
            )

        if confirmed_any or to_mark:
            _bump_revision(
                db, pv, req.base_revision, stats_stale=revised_any or paper_unconfirmed
            )
            db.commit()
        else:
            db.rollback()
    except Exception:
        db.rollback()
        raise

    return {
        "success": True,
        "paper_version_id": pv.id,
        "revision": pv.revision_counter,
        "paper_status": pv.status,
        "paper_unconfirmed": paper_unconfirmed,
        "paper_recheck_warning": paper_recheck_warning,
        "paper_problems": paper_problems,
        "results": final_results,
        "confirmed_count": sum(1 for r in final_results if r["status"] == "confirmed"),
        "rejected_count": sum(1 for r in final_results if r["status"] == "rejected"),
        "stats_refresh_needed": revised_any or paper_unconfirmed,
        "revised_item_ids": revised_item_ids,
    }


# ─────────────────────────────────────────────────────────────
# 端点：组满分确认（只知题组总分）
# ─────────────────────────────────────────────────────────────


@router.post("/papers/{paper_version_id}/groups/confirm")
@domain_endpoint
def confirm_paper_groups(
    paper_version_id: int, req: GroupConfirmReq, db: Session = Depends(get_db)
):
    """确认题组满分（如整题 8 分、两问无明细 → 组 8 + 两个未知）。

    子项齐全时合计必须等于组满分；部分已知必须小于——绝不倒推缺失满分。
    """
    ctx = _teaching_ctx(db, None, None)
    pv = _load_paper_in_scope(db, ctx, paper_version_id)
    _check_base_revision(pv, req.base_revision)
    _check_request_id_once(db, pv.id, req.request_id)
    if not req.groups:
        raise InvalidScopeParam("确认载荷为空：请提供 groups")
    if len({e.group_key for e in req.groups}) != len(req.groups):
        raise InvalidScopeParam("groups 中存在重复 group_key")

    items_by_item_id = {
        it.item_id: it
        for it in db.query(WsPaperScoringItem)
        .filter(WsPaperScoringItem.paper_version_id == pv.id)
        .all()
    }
    groups_by_key = {
        g.group_key: g
        for g in db.query(WsPaperItemGroup)
        .filter(WsPaperItemGroup.paper_version_id == pv.id)
        .all()
    }
    scores = _committed_scores(db, pv.id)

    results: list[dict[str, Any]] = []
    checked: list[tuple[WsPaperItemGroup, float, str, Optional[str]]] = []
    for entry in req.groups:
        g = groups_by_key.get(entry.group_key)
        if g is None:
            raise ResourceOutOfScope(f"题组不存在：{entry.group_key}")
        gmax = _validate_positive_points(entry.max_points, f"题组 {g.group_label} 满分")
        src = _validate_source(entry.max_points_source, f"题组 {g.group_label} 满分来源")
        if src is None:
            raise InvalidScopeParam(f"题组 {g.group_label} 确认满分时必须提供 max_points_source")

        c = _group_member_check(
            g,
            list(g.member_item_ids or []),
            {iid: it.max_points for iid, it in items_by_item_id.items()},
        )
        if c:
            results.append(
                {"group_key": g.group_key, "status": "rejected", "code": c["kind"], "message": c["detail"], "conflict": c}
            )
            continue
        member_db_ids = {
            items_by_item_id[iid].id for iid in (g.member_item_ids or []) if iid in items_by_item_id
        }
        sc = _score_conflict_for_group(scores, member_db_ids, gmax, g.group_label)
        if sc:
            results.append(
                {"group_key": g.group_key, "status": "rejected", "code": sc["kind"], "message": sc["message"], "conflict": sc}
            )
            continue
        checked.append((g, gmax, src, entry.max_points_evidence))

    confirmed_any = False
    revised_any = False
    rid = (req.request_id or "").strip() or None
    try:
        for g, gmax, src, evidence in checked:
            was_confirmed = (g.confirm_seq or 0) > 0
            old = {
                "max_points": g.max_points,
                "max_points_source": g.max_points_source,
                "max_points_evidence": g.max_points_evidence,
            }
            g.max_points = gmax
            g.max_points_source = src
            g.max_points_evidence = _clean_optional_text(evidence, "组满分证据")
            g.confirm_seq = (g.confirm_seq or 0) + 1
            g.confirmed_by = ctx.teacher_id
            g.confirmed_at = datetime.utcnow()
            db.add(
                WsPaperRevisionLog(
                    paper_version_id=pv.id,
                    action="group_revised" if was_confirmed else "group_confirmed",
                    actor_teacher_id=ctx.teacher_id,
                    detail_json={
                        "request_id": rid,
                        "group_key": g.group_key,
                        "old": old,
                        "new": {
                            "max_points": g.max_points,
                            "max_points_source": g.max_points_source,
                            "max_points_evidence": g.max_points_evidence,
                        },
                    },
                )
            )
            confirmed_any = True
            revised_any = revised_any or was_confirmed
            results.append(
                {"group_key": g.group_key, "status": "confirmed", "confirm_seq": g.confirm_seq}
            )
        paper_unconfirmed = False
        paper_problems: list[dict[str, Any]] = []
        paper_recheck_warning: Optional[str] = None
        if confirmed_any:
            paper_unconfirmed, paper_problems, paper_recheck_warning = (
                _invalidate_paper_confirmation_if_broken(
                    db, pv, actor_teacher_id=ctx.teacher_id, request_id=rid
                )
            )
            _bump_revision(
                db, pv, req.base_revision, stats_stale=revised_any or paper_unconfirmed
            )
            db.commit()
        else:
            db.rollback()
    except Exception:
        db.rollback()
        raise

    return {
        "success": True,
        "paper_version_id": pv.id,
        "revision": pv.revision_counter,
        "paper_status": pv.status,
        "paper_unconfirmed": paper_unconfirmed,
        "paper_recheck_warning": paper_recheck_warning,
        "paper_problems": paper_problems,
        "results": results,
        "confirmed_count": sum(1 for r in results if r["status"] == "confirmed"),
        "rejected_count": sum(1 for r in results if r["status"] == "rejected"),
        "stats_refresh_needed": revised_any or paper_unconfirmed,
    }


# ─────────────────────────────────────────────────────────────
# 端点：全卷总分确认
# ─────────────────────────────────────────────────────────────


@router.post("/papers/{paper_version_id}/paper-max/confirm")
@domain_endpoint
def confirm_paper_max(
    paper_version_id: int, req: PaperMaxConfirmReq, db: Session = Depends(get_db)
):
    """确认全卷总分（附来源与证据）。可核对时不一致即拒绝（两处值保留由教师裁定）；
    不可核对不硬凑、说明原因后允许确认。"""
    ctx = _teaching_ctx(db, None, None)
    pv = _load_paper_in_scope(db, ctx, paper_version_id)
    _check_base_revision(pv, req.base_revision)
    _check_request_id_once(db, pv.id, req.request_id)
    pmax = _validate_positive_points(req.paper_max, "全卷总分")
    src = _validate_source(req.source, "全卷总分来源")
    if src is None:
        raise InvalidScopeParam("确认全卷总分时必须提供 source")

    items = db.query(WsPaperScoringItem).filter(WsPaperScoringItem.paper_version_id == pv.id).all()
    all_known = bool(items) and all(it.max_points is not None for it in items)
    all_regular = bool(items) and all(
        (it.scoring_mode or "regular") == "regular" and not it.is_optional for it in items
    )
    skip_reason: Optional[str] = None
    computed: Optional[float] = None
    if not items:
        skip_reason = "本卷尚无计分项"
    elif not all_regular:
        skip_reason = "存在选做/加分/不计分项，跳过全卷核对（不硬凑）"
    elif not all_known:
        skip_reason = "存在未知满分项，跳过全卷核对（绝不倒推缺失满分）"
    else:
        computed = round(sum(it.max_points for it in items), 6)
        if not _num_eq(computed, pmax):
            return {
                "success": False,
                "paper_version_id": pv.id,
                "status": "rejected",
                "code": "total_mismatch",
                "computed_total": computed,
                "paper_max": pmax,
                "message": (
                    f"全卷总分不一致：分项合计 {computed:g} 与全卷总分 {pmax:g} 不同；"
                    "两处值均已保留，请教师裁定"
                ),
            }

    was_confirmed = pv.paper_max is not None
    old = {
        "paper_max": pv.paper_max,
        "paper_max_source": pv.paper_max_source,
        "paper_max_evidence": pv.paper_max_evidence,
    }
    try:
        pv.paper_max = pmax
        pv.paper_max_source = src
        pv.paper_max_evidence = _clean_optional_text(req.evidence, "全卷总分证据")
        db.add(
            WsPaperRevisionLog(
                paper_version_id=pv.id,
                action="paper_max_revised" if was_confirmed else "paper_max_confirmed",
                actor_teacher_id=ctx.teacher_id,
                detail_json={
                    "request_id": (req.request_id or "").strip() or None,
                    "old": old,
                    "new": {
                        "paper_max": pv.paper_max,
                        "paper_max_source": pv.paper_max_source,
                        "paper_max_evidence": pv.paper_max_evidence,
                    },
                    "verifiable": computed is not None,
                    "skip_reason": skip_reason,
                },
            )
        )
        _bump_revision(db, pv, req.base_revision, stats_stale=was_confirmed)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {
        "success": True,
        "paper_version_id": pv.id,
        "status": "confirmed",
        "revision": pv.revision_counter,
        "verifiable": computed is not None,
        "computed_total": computed,
        "skip_reason": skip_reason,
        "stats_refresh_needed": was_confirmed,
    }


# ─────────────────────────────────────────────────────────────
# 端点：整卷确认（服务端按当前版本复核）
# ─────────────────────────────────────────────────────────────


def _evaluate_paper_confirmation(
    pv: WsPaperVersion,
    items: list[WsPaperScoringItem],
    groups: list[WsPaperItemGroup],
) -> tuple[list[dict[str, Any]], bool, Optional[float]]:
    """按当前版本复核整卷确认条件：每个原分只计一次、已知子项合计、分组覆盖、特殊计分与全卷总分。"""
    items_by_item_id = {it.item_id: it for it in items}
    problems: list[dict[str, Any]] = []

    # 1. 每个原分只计一次：组间成员不得重叠；汇总列不得同时是计分项
    seen_member: dict[str, str] = {}
    for g in groups:
        for iid in g.member_item_ids or []:
            if iid in seen_member:
                problems.append(
                    {
                        "code": "group_overlap",
                        "detail": (
                            f"计分项 {iid} 同时属于题组 {seen_member[iid]} 与 {g.group_key}，"
                            "每个原分只能计一次"
                        ),
                    }
                )
            seen_member[iid] = g.group_key
    item_col_indexes = {
        it.source_col_index
        for it in items
        if it.source_col_index is not None and it.source_col_index >= 0
    }
    for g in groups:
        if g.source_col_index is not None and g.source_col_index in item_col_indexes:
            problems.append(
                {
                    "code": "subtotal_counted_twice",
                    "detail": f"题组 {g.group_key} 的汇总列同时出现在计分项中，汇总与子项会重复计分",
                }
            )

    # 2. 已知子项合计 + 3. 分组覆盖
    effective_max = {iid: it.max_points for iid, it in items_by_item_id.items()}
    for g in groups:
        if g.max_points is not None:
            c = _group_member_check(g, list(g.member_item_ids or []), effective_max)
            if c:
                problems.append({"code": c["kind"], "detail": c["detail"]})

    # 4. 特殊计分：枚举在确认入口校验；此处核对 is_optional 与 scoring_mode 组合
    for it in items:
        mode = it.scoring_mode or "regular"
        if it.is_optional and mode == "regular":
            problems.append(
                {
                    "code": "scoring_mode_conflict",
                    "detail": f"计分项 {it.item_id} 标记选做但计分模式仍为 regular",
                }
            )

    # 5. 全卷总分（可核对时）
    all_known = bool(items) and all(it.max_points is not None for it in items)
    all_regular = bool(items) and all(
        (it.scoring_mode or "regular") == "regular" and not it.is_optional for it in items
    )
    verifiable = False
    computed: Optional[float] = None
    if pv.paper_max is not None and items and all_known and all_regular:
        computed = round(sum(it.max_points for it in items), 6)
        verifiable = True
        if not _num_eq(computed, pv.paper_max):
            problems.append(
                {
                    "code": "total_mismatch",
                    "detail": f"全卷总分不一致：分项合计 {computed:g} 与全卷总分 {pv.paper_max:g} 不同；请调整后重试",
                }
            )

    return problems, verifiable, computed


def _invalidate_paper_confirmation_if_broken(
    db: Session,
    pv: WsPaperVersion,
    *,
    actor_teacher_id: int,
    request_id: Optional[str],
) -> tuple[bool, list[dict[str, Any]], Optional[str]]:
    """若整卷原已确认，但在修订后破坏整卷确认条件，则自动撤销整卷确认并提示重新核对。"""
    if pv.status != "confirmed":
        return False, [], None
    db.flush()
    items = db.query(WsPaperScoringItem).filter(WsPaperScoringItem.paper_version_id == pv.id).all()
    groups = db.query(WsPaperItemGroup).filter(WsPaperItemGroup.paper_version_id == pv.id).all()
    problems, _, _ = _evaluate_paper_confirmation(pv, items, groups)
    if not problems:
        return False, [], None
    pv.status = "draft"
    pv.confirmed_at = None
    reason = "修订后破坏整卷确认条件，已自动撤销整卷确认，请处理问题后重新核对并确认整卷"
    db.add(
        WsPaperRevisionLog(
            paper_version_id=pv.id,
            action="paper_unconfirmed",
            actor_teacher_id=actor_teacher_id,
            detail_json={
                "request_id": request_id,
                "cascade": True,
                "reason": reason,
                "problems": problems,
            },
        )
    )
    return True, problems, reason


@router.post("/papers/{paper_version_id}/confirm-paper")
@domain_endpoint
def confirm_paper(paper_version_id: int, req: ConfirmPaperReq, db: Session = Depends(get_db)):
    """整卷确认：复核每个原分只计一次、已知子项合计、分组覆盖、特殊计分与全卷总分。

    未确认项不阻塞整卷确认，但不能进入正式统计（overview confirmed_only）。
    """
    ctx = _teaching_ctx(db, None, None)
    pv = _load_paper_in_scope(db, ctx, paper_version_id)
    _check_base_revision(pv, req.base_revision)
    _check_request_id_once(db, pv.id, req.request_id)

    items = db.query(WsPaperScoringItem).filter(WsPaperScoringItem.paper_version_id == pv.id).all()
    groups = db.query(WsPaperItemGroup).filter(WsPaperItemGroup.paper_version_id == pv.id).all()
    problems, verifiable, computed = _evaluate_paper_confirmation(pv, items, groups)

    confirmed_count = sum(1 for it in items if it.review_status == "confirmed")
    if problems:
        db.rollback()
        return {
            "success": False,
            "paper_version_id": pv.id,
            "status": "rejected",
            "problems": problems,
            "confirmed_items": confirmed_count,
            "message": "整卷确认未通过服务端复核，请按问题清单处理后重试",
        }
    if confirmed_count == 0:
        raise InvalidScopeParam("整卷确认前至少需要确认一个计分项")

    try:
        pv.status = "confirmed"
        pv.confirmed_at = datetime.utcnow()
        db.add(
            WsPaperRevisionLog(
                paper_version_id=pv.id,
                action="paper_confirmed",
                actor_teacher_id=ctx.teacher_id,
                detail_json={
                    "request_id": (req.request_id or "").strip() or None,
                    "confirmed_items": confirmed_count,
                    "pending_items": len(items) - confirmed_count,
                    "verifiable_total": verifiable,
                    "computed_total": computed,
                },
            )
        )
        _bump_revision(db, pv, req.base_revision, stats_stale=True)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {
        "success": True,
        "paper_version_id": pv.id,
        "status": "confirmed",
        "revision": pv.revision_counter,
        "confirmed_items": confirmed_count,
        "pending_items": len(items) - confirmed_count,
        "verifiable_total": verifiable,
        "computed_total": computed,
        "warning": (
            f"仍有 {len(items) - confirmed_count} 个未确认项，未确认项不能进入正式统计"
            if confirmed_count < len(items)
            else None
        ),
    }


# ─────────────────────────────────────────────────────────────
# 端点：撤销
# ─────────────────────────────────────────────────────────────


@router.post("/papers/{paper_version_id}/unconfirm")
@domain_endpoint
def unconfirm_paper(paper_version_id: int, req: UnconfirmReq, db: Session = Depends(get_db)):
    """撤销已确认项（回 draft，值保留供再次确认）或整卷确认。

    撤销已确认数据会改变统计可见集合：stats_stale 置位通知统计刷新。
    """
    ctx = _teaching_ctx(db, None, None)
    pv = _load_paper_in_scope(db, ctx, paper_version_id)
    _check_base_revision(pv, req.base_revision)
    _check_request_id_once(db, pv.id, req.request_id)
    if not req.paper and not req.item_ids:
        raise InvalidScopeParam("撤销载荷为空：请提供 item_ids 或 paper=true")

    rid = (req.request_id or "").strip() or None
    reason = _clean_optional_text(req.reason, "撤销原因")
    stats_stale = False
    unconfirmed_ids: list[str] = []

    try:
        if req.item_ids:
            items = (
                db.query(WsPaperScoringItem)
                .filter(WsPaperScoringItem.paper_version_id == pv.id)
                .all()
            )
            by_id = {it.item_id: it for it in items}
            unknown = sorted({i for i in req.item_ids if i not in by_id})
            if unknown:
                raise ResourceOutOfScope(f"计分项不存在：{', '.join(unknown[:8])}")
            for iid in dict.fromkeys(req.item_ids):
                it = by_id[iid]
                if it.review_status == "confirmed":
                    it.review_status = "draft"
                    it.confirmed_by = None
                    it.confirmed_at = None
                    unconfirmed_ids.append(iid)
                    stats_stale = True
            if stats_stale:
                db.add(
                    WsPaperRevisionLog(
                        paper_version_id=pv.id,
                        action="item_unconfirmed",
                        actor_teacher_id=ctx.teacher_id,
                        detail_json={"request_id": rid, "item_ids": unconfirmed_ids, "reason": reason},
                    )
                )

        if req.paper:
            if pv.status == "confirmed":
                pv.status = "draft"
                pv.confirmed_at = None
                stats_stale = True
                db.add(
                    WsPaperRevisionLog(
                        paper_version_id=pv.id,
                        action="paper_unconfirmed",
                        actor_teacher_id=ctx.teacher_id,
                        detail_json={"request_id": rid, "reason": reason},
                    )
                )
        elif stats_stale and pv.status == "confirmed":
            # 撤销已确认项使整卷确认口径失效：整卷回 draft
            pv.status = "draft"
            pv.confirmed_at = None
            db.add(
                WsPaperRevisionLog(
                    paper_version_id=pv.id,
                    action="paper_unconfirmed",
                    actor_teacher_id=ctx.teacher_id,
                    detail_json={
                        "request_id": rid,
                        "cascade": True,
                        "reason": "撤销已确认项后整卷确认口径失效",
                    },
                )
            )

        if not stats_stale:
            db.rollback()
            return {
                "success": True,
                "paper_version_id": pv.id,
                "revision": pv.revision_counter,
                "unconfirmed_item_ids": [],
                "paper_status": pv.status,
                "message": "没有已确认的目标需要撤销",
            }
        _bump_revision(db, pv, req.base_revision, stats_stale=True)
        db.commit()
    except Exception:
        db.rollback()
        raise

    return {
        "success": True,
        "paper_version_id": pv.id,
        "revision": pv.revision_counter,
        "unconfirmed_item_ids": unconfirmed_ids,
        "paper_status": pv.status,
        "stats_refresh_needed": True,
    }


# ─────────────────────────────────────────────────────────────
# 端点：手工补录计分项
# ─────────────────────────────────────────────────────────────


def _create_manual_item_row(
    db: Session, pv: WsPaperVersion, entry: ManualItemEntry, *, existing_ids: set[str]
) -> WsPaperScoringItem:
    """手工项落库：无原列（source_col_index=-1）、col_key/manual_ 序号、逐人分数留空。

    带 group_key 时追加为已有组成员（组间成员天然不重叠，保证「每个原分只计一次」）。
    """
    vals = _resolve_manual_entry(entry)
    seq = 1
    item_id = f"manual_{seq:03d}"
    while item_id in existing_ids:
        seq += 1
        item_id = f"manual_{seq:03d}"
    max_sort = (
        db.query(WsPaperScoringItem.sort_order)
        .filter(WsPaperScoringItem.paper_version_id == pv.id)
        .order_by(WsPaperScoringItem.sort_order.desc())
        .first()
    )
    group_label: Optional[str] = None
    if entry.group_key:
        g = (
            db.query(WsPaperItemGroup)
            .filter(
                WsPaperItemGroup.paper_version_id == pv.id,
                WsPaperItemGroup.group_key == entry.group_key,
            )
            .first()
        )
        if g is None:
            raise ResourceOutOfScope(f"题组不存在：{entry.group_key}")
        group_label = g.group_label
        members = list(g.member_item_ids or [])
        if item_id not in members:
            members.append(item_id)
            g.member_item_ids = members
    row = WsPaperScoringItem(
        paper_version_id=pv.id,
        item_id=item_id,
        col_key=f"manual_{item_id}",
        source_col_index=-1,
        source_label=entry.source_label.strip(),
        question_no=_clean_optional_text(entry.question_no, "题号", 32),
        sub_no=_clean_optional_text(entry.sub_no, "小题号", 32),
        group_key=_clean_optional_text(entry.group_key, "题组", 64),
        group_label=group_label,
        max_points=vals["max_points"],
        max_points_source=vals["max_points_source"],
        max_points_evidence=vals["max_points_evidence"],
        question_type=vals["question_type"],
        reference_answer=vals["reference_answer"],
        answer_evidence=vals["answer_evidence"],
        answer_source=vals["answer_source"],
        primary_kp=vals["primary_kp"],
        secondary_kps=vals["secondary_kps"],
        scoring_mode=vals["scoring_mode"],
        is_optional=vals["is_optional"],
        review_status="draft",
        sort_order=(max_sort[0] + 1) if max_sort else 1,
    )
    db.add(row)
    return row


@router.post("/papers/{paper_version_id}/items/manual")
@domain_endpoint
def add_manual_item(
    paper_version_id: int, req: ManualAddItemReq, db: Session = Depends(get_db)
):
    """手工补录计分项（如整题拆两问的子问、解析器漏识别的列）。

    手工项无原列，逐人分数留空；补录满分同样在核对页走确认核对。
    """
    ctx = _teaching_ctx(db, None, None)
    pv = _load_paper_in_scope(db, ctx, paper_version_id)
    _check_base_revision(pv, req.base_revision)
    _check_request_id_once(db, pv.id, req.request_id)

    existing_ids = set(
        r[0]
        for r in db.query(WsPaperScoringItem.item_id)
        .filter(WsPaperScoringItem.paper_version_id == pv.id)
        .all()
    )
    rid = (req.request_id or "").strip() or None
    try:
        row = _create_manual_item_row(db, pv, req.item, existing_ids=existing_ids)
        db.flush()
        db.add(
            WsPaperRevisionLog(
                paper_version_id=pv.id,
                action="item_manual_added",
                actor_teacher_id=ctx.teacher_id,
                detail_json={
                    "request_id": rid,
                    "item_id": row.item_id,
                    "source_label": row.source_label,
                    "group_key": row.group_key,
                },
            )
        )
        paper_unconfirmed, paper_problems, paper_recheck_warning = (
            _invalidate_paper_confirmation_if_broken(
                db, pv, actor_teacher_id=ctx.teacher_id, request_id=rid
            )
        )
        _bump_revision(db, pv, req.base_revision, stats_stale=paper_unconfirmed)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {
        "success": True,
        "paper_version_id": pv.id,
        "revision": pv.revision_counter,
        "paper_status": pv.status,
        "paper_unconfirmed": paper_unconfirmed,
        "paper_recheck_warning": paper_recheck_warning,
        "paper_problems": paper_problems,
        "item_id": row.item_id,
        "review_status": row.review_status,
    }
