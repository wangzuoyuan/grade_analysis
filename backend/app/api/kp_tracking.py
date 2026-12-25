"""Cross-exam knowledge point tracking & catalog API (D7 / #23).

所有端点均在教学工作台范围（_teaching_ctx）内执行，按当前学科与学年/教学班隔离权限：
- 目录与治理：/catalog、/catalog/{id}、/catalog/{id}/aliases、/catalog/merge、/catalog/{id}/revisions、/catalog/resolve
- 试卷考点确认：/papers/{paper_version_id}/links、/links/suggest、/links/confirm
- E3 (#26) 交接：/papers/{paper_version_id}/confirmed-kps
- 跨考试矩阵与证据下钻：/matrix/class、/matrix/student/{identity_id}、/evidence
"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.analysis import kp_tracking as svc
from app.api import current_teacher_id, domain_endpoint
from app.api.students_mgmt import _teaching_ctx
from app.db.models import get_db

router = APIRouter(prefix="/teaching/kp-tracking", tags=["kp-tracking"])


class CreateKpRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    canonical_name: str
    kp_code: Optional[str] = None
    domain: Optional[str] = None
    disambiguation_note: Optional[str] = None
    aliases: list[str] = Field(default_factory=list)
    allow_homonym: bool = False


class UpdateKpRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    canonical_name: Optional[str] = None
    domain: Optional[str] = None
    disambiguation_note: Optional[str] = None
    status: Optional[str] = None
    reason: Optional[str] = None


class AddAliasRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    alias_text: str
    source: str = "teacher"
    confirm_state: Optional[str] = None


class MergeKpRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_kp_id: int
    target_kp_id: int
    reason: Optional[str] = None


class ResolveKpRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    raw_text: str


class SuggestItemKpEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scoring_item_id: Optional[int] = None
    item_id: Optional[str] = None
    kp_id: int
    role: str = "primary"
    source: str = "model"
    raw_label: Optional[str] = None
    cognitive_action: Optional[str] = None
    difficulty_evidence: Optional[str] = None


class SuggestPaperItemKpsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    suggestions: list[SuggestItemKpEntry] = Field(default_factory=list)


class ConfirmItemKpEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scoring_item_id: Optional[int] = None
    item_id: Optional[str] = None
    primary_kp_id: Optional[int] = None
    clear_primary: bool = False
    secondary_kp_ids: Optional[list[int]] = None
    cognitive_action: Optional[str] = None
    difficulty_evidence: Optional[str] = None


class ConfirmPaperItemKpsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entries: list[ConfirmItemKpEntry] = Field(default_factory=list)


# ── 标准知识点目录与治理 ──


@router.get("/catalog")
@domain_endpoint
def get_kp_catalog(
    academic_year_id: Optional[int] = Query(default=None),
    subject: Optional[str] = Query(default=None),
    include_merged: bool = Query(default=False),
    q: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
):
    ctx = _teaching_ctx(db, academic_year_id=academic_year_id, subject=subject)
    return svc.list_catalog(db, ctx.subject, include_merged=include_merged, q=q)


@router.post("/catalog")
@domain_endpoint
def post_create_kp(
    body: CreateKpRequest,
    academic_year_id: Optional[int] = Query(default=None),
    subject: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
):
    ctx = _teaching_ctx(db, academic_year_id=academic_year_id, subject=subject)
    actor = current_teacher_id(db)
    return svc.create_kp(
        db,
        subject=ctx.subject,
        actor_teacher_id=actor,
        canonical_name=body.canonical_name,
        kp_code=body.kp_code,
        domain=body.domain,
        disambiguation_note=body.disambiguation_note,
        aliases=body.aliases,
        allow_homonym=body.allow_homonym,
    )


@router.patch("/catalog/{kp_id}")
@domain_endpoint
def patch_update_kp(
    kp_id: int,
    body: UpdateKpRequest,
    academic_year_id: Optional[int] = Query(default=None),
    subject: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
):
    ctx = _teaching_ctx(db, academic_year_id=academic_year_id, subject=subject)
    actor = current_teacher_id(db)
    return svc.update_kp(
        db,
        subject=ctx.subject,
        kp_id=kp_id,
        actor_teacher_id=actor,
        canonical_name=body.canonical_name,
        domain=body.domain,
        disambiguation_note=body.disambiguation_note,
        status=body.status,
        reason=body.reason,
        fields_set=set(body.model_fields_set),
    )


@router.post("/catalog/{kp_id}/aliases")
@domain_endpoint
def post_add_kp_alias(
    kp_id: int,
    body: AddAliasRequest,
    academic_year_id: Optional[int] = Query(default=None),
    subject: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
):
    ctx = _teaching_ctx(db, academic_year_id=academic_year_id, subject=subject)
    actor = current_teacher_id(db)
    return svc.add_alias(
        db,
        subject=ctx.subject,
        kp_id=kp_id,
        actor_teacher_id=actor,
        alias_text=body.alias_text,
        source=body.source,
        confirm_state=body.confirm_state,
    )


@router.post("/catalog/{kp_id}/aliases/{alias_id}/confirm")
@domain_endpoint
def post_confirm_kp_alias(
    kp_id: int,
    alias_id: int,
    academic_year_id: Optional[int] = Query(default=None),
    subject: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
):
    ctx = _teaching_ctx(db, academic_year_id=academic_year_id, subject=subject)
    actor = current_teacher_id(db)
    return svc.confirm_alias(db, ctx.subject, kp_id, alias_id, actor)


@router.delete("/catalog/{kp_id}/aliases/{alias_id}")
@domain_endpoint
def delete_kp_alias(
    kp_id: int,
    alias_id: int,
    academic_year_id: Optional[int] = Query(default=None),
    subject: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
):
    ctx = _teaching_ctx(db, academic_year_id=academic_year_id, subject=subject)
    actor = current_teacher_id(db)
    return svc.remove_alias(db, ctx.subject, kp_id, alias_id, actor)


@router.post("/catalog/merge")
@domain_endpoint
def post_merge_kp(
    body: MergeKpRequest,
    academic_year_id: Optional[int] = Query(default=None),
    subject: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
):
    ctx = _teaching_ctx(db, academic_year_id=academic_year_id, subject=subject)
    actor = current_teacher_id(db)
    return svc.merge_kp(
        db,
        subject=ctx.subject,
        source_kp_id=body.source_kp_id,
        target_kp_id=body.target_kp_id,
        actor_teacher_id=actor,
        reason=body.reason,
    )


@router.get("/catalog/{kp_id}/revisions")
@domain_endpoint
def get_kp_revisions(
    kp_id: int,
    academic_year_id: Optional[int] = Query(default=None),
    subject: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
):
    ctx = _teaching_ctx(db, academic_year_id=academic_year_id, subject=subject)
    return svc.list_kp_revisions(db, ctx.subject, kp_id)


@router.post("/catalog/resolve")
@domain_endpoint
def post_resolve_kp_text(
    body: ResolveKpRequest,
    academic_year_id: Optional[int] = Query(default=None),
    subject: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
):
    ctx = _teaching_ctx(db, academic_year_id=academic_year_id, subject=subject)
    return svc.resolve_kp_text(db, ctx.subject, body.raw_text)


# ── 试卷计分项 ↔ 标准知识点绑定与确认 ──


@router.get("/papers/{paper_version_id}/links")
@domain_endpoint
def get_paper_links(
    paper_version_id: int,
    academic_year_id: Optional[int] = Query(default=None),
    subject: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
):
    ctx = _teaching_ctx(db, academic_year_id=academic_year_id, subject=subject)
    return svc.get_paper_kp_links(db, ctx, paper_version_id)


@router.post("/papers/{paper_version_id}/links/suggest")
@domain_endpoint
def post_suggest_paper_links(
    paper_version_id: int,
    body: SuggestPaperItemKpsRequest,
    academic_year_id: Optional[int] = Query(default=None),
    subject: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
):
    ctx = _teaching_ctx(db, academic_year_id=academic_year_id, subject=subject)
    actor = current_teacher_id(db)
    return svc.suggest_paper_item_kps(
        db,
        ctx,
        paper_version_id,
        actor,
        [e.model_dump() for e in body.suggestions],
    )


@router.post("/papers/{paper_version_id}/links/confirm")
@domain_endpoint
def post_confirm_paper_links(
    paper_version_id: int,
    body: ConfirmPaperItemKpsRequest,
    academic_year_id: Optional[int] = Query(default=None),
    subject: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
):
    ctx = _teaching_ctx(db, academic_year_id=academic_year_id, subject=subject)
    actor = current_teacher_id(db)
    payloads = []
    for e in body.entries:
        d = e.model_dump(exclude_unset=True)
        payloads.append(d)
    return svc.confirm_paper_item_kps(db, ctx, paper_version_id, actor, payloads)


@router.get("/papers/{paper_version_id}/confirmed-kps")
@domain_endpoint
def get_paper_confirmed_kps(
    paper_version_id: int,
    academic_year_id: Optional[int] = Query(default=None),
    subject: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
):
    ctx = _teaching_ctx(db, academic_year_id=academic_year_id, subject=subject)
    return svc.get_confirmed_paper_kp_catalog(db, ctx, paper_version_id)


# ── 跨考试追踪矩阵 & 原卷/证据下钻 ──


@router.get("/matrix/class")
@domain_endpoint
def get_class_kp_matrix(
    academic_year_id: Optional[int] = Query(default=None),
    teaching_class_id: Optional[int] = Query(default=None),
    subject: Optional[str] = Query(default=None),
    only_tested: bool = Query(default=False),
    kp_id: Optional[int] = Query(default=None),
    search_tag: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
):
    ctx = _teaching_ctx(
        db,
        academic_year_id=academic_year_id,
        teaching_class_id=teaching_class_id,
        subject=subject,
    )
    return svc.build_kp_tracking_matrix(
        db,
        ctx,
        teaching_class_id=teaching_class_id,
        identity_id=None,
        only_tested=only_tested,
        kp_id=kp_id,
        search_tag=search_tag,
    )


@router.get("/matrix/student/{identity_id}")
@domain_endpoint
def get_student_kp_matrix(
    identity_id: int,
    academic_year_id: Optional[int] = Query(default=None),
    teaching_class_id: Optional[int] = Query(default=None),
    subject: Optional[str] = Query(default=None),
    only_tested: bool = Query(default=False),
    kp_id: Optional[int] = Query(default=None),
    search_tag: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
):
    ctx = _teaching_ctx(
        db,
        academic_year_id=academic_year_id,
        teaching_class_id=teaching_class_id,
        subject=subject,
    )
    return svc.build_kp_tracking_matrix(
        db,
        ctx,
        teaching_class_id=teaching_class_id,
        identity_id=identity_id,
        only_tested=only_tested,
        kp_id=kp_id,
        search_tag=search_tag,
    )


@router.get("/evidence")
@domain_endpoint
def get_kp_evidence(
    kp_id: int = Query(...),
    paper_version_id: int = Query(...),
    academic_year_id: Optional[int] = Query(default=None),
    teaching_class_id: Optional[int] = Query(default=None),
    subject: Optional[str] = Query(default=None),
    identity_id: Optional[int] = Query(default=None),
    db: Session = Depends(get_db),
):
    ctx = _teaching_ctx(
        db,
        academic_year_id=academic_year_id,
        teaching_class_id=teaching_class_id,
        subject=subject,
    )
    return svc.get_kp_cell_evidence(
        db,
        ctx,
        kp_id=kp_id,
        paper_version_id=paper_version_id,
        teaching_class_id=teaching_class_id,
        identity_id=identity_id,
    )
