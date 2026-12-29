"""/api/v1 分析端点（契约 docs/contracts/p3-imports-analysis.md §2，已冻结）。

读取 ScoreFact 做班内统计；作用域解析/metadata/空态沿用 P1 既有规则：
- 统一可读事实口径（v2.1/F09）：全部端点经 _queries.readable_facts 取数
  （两域隔离后仅本域事实），不得自建第二套投影/过滤逻辑。
- 考试维度成员口径（v2.1/F08）：exams/{exam_name}/stats|students、bands、
  class-compare 按考试发生时名册（members_at）解析成员；metadata 注明
  membership_basis="exam"。教师可访问历史班的校验仍由 ctx（绑定/任课）
  完成；dashboard/看板/预警类沿用查询时点（membership_basis="current"）。
- homeroom：resolve_workspace_context(绑定班)；全科与总分本域已有
  （两域隔离后不再并入任教学科投影）。
- teaching：build_teaching_params（teaching_class_id 缺省=全部所教班并集）；
  成员事实 = teaching 域该班行。
- teaching score-bands（2026-10-18）：官方《分数段分析》表同构的本班
  口径——当前范围每教学班一列 + 合并列，左闭右开 10 分段（5/20 可选）
  的本段/累计/累计比例 + 人数/最值/均分/σ；不做年级/官方口径。
- 计量红线（§2.3）：缺考 NULL 不进均分/名次分母、单独 missing_count、
  绝不转 0；同分同名次（min-rank，1,2,2,4）且只在班内成员计算；
  valid_count < 5 → small_sample；未知字段缺省不编造；空成员 200 空态。
- bands（v2.1/F10）：AnalysisConfig 的 400/500 是年级名次阈值；仅总分
  行有合法年级名次时计算，否则返回 409，绝不做分数镜像比较。
- 越界：域内（同 data_domain+学年）完全不存在该考试 → 404
  resource_out_of_scope；存在但本班无行 → 200 空态，绝不回退全年级。
"""

import logging
from collections import defaultdict
from datetime import date, timedelta
from typing import Any, Dict, List, Optional, Sequence, Tuple

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api import _queries as q
from app.api import current_teacher_id, domain_endpoint
from app.api.analysis_schemas import (
    AnalysisMetadata,
    BandEntry,
    BandsResponse,
    ClassCompareEntry,
    ClassCompareResponse,
    FocusBandConfig,
    HomeroomAnalysisStudent,
    HomeroomClassAverageRow,
    HomeroomClassAveragesResponse,
    HomeroomExamStatsResponse,
    HomeroomExamStudentsResponse,
    HomeroomFocusResponse,
    HomeroomFocusStudent,
    HomeroomRankFrequencyBin,
    HomeroomRankFrequencyExam,
    HomeroomRankFrequencyExamValue,
    HomeroomRankFrequencyResponse,
    HomeroomRankFrequencyStudent,
    HomeroomRankBandClass,
    HomeroomRankBandsResponse,
    HomeroomRankDistributionResponse,
    HomeroomRankDistributionSeries,
    HomeroomRankMetric,
    HomeroomRankMetricsResponse,
    HomeroomRankRangeResponse,
    HomeroomRankRangeStudent,
    HomeroomSubjectStat,
    HomeroomTotalStat,
    HomeroomWeeklyFocusResponse,
    PairedCompareGroupSummary,
    PairedCompareResponse,
    PairedCompareStudent,
    ScoreCoverage,
    WeeklyFocusStudent,
    TeachingAnalysisStudent,
    TeachingExamStatsResponse,
    TeachingExamStudentsResponse,
    TeachingScoreBand,
    TeachingScoreBandClass,
    TeachingScoreBandsResponse,
    TrendExamPoint,
    TrendYearGroup,
    TrendsResponse,
)
from app.api.students import _metadata
from app.core.context import WorkspaceContext, resolve_workspace_context
from app.core.errors import DomainError, InvalidScopeParam, ResourceOutOfScope
from app.db.models import get_db
from app.db.workspace_models import (
    AcademicYear,
    AdministrativeClass,
    HomeroomTeachingLink,
    HomeworkAssignment,
    HomeworkSubmission,
    ScoreFact,
    WsStudentNote,
    WsStudentIdentity,
    TeachingClass,
    TeachingExamScope,
    WorkspaceExamEvent,
    WorkspaceClassAverage,
    WorkspaceRankBand,
)
from app.analysis import class_compare_stats as ccs
from app.analysis import comparable as cmp
from app.analysis import definitions as defs
from app.analysis import validity as val
from app.analysis.config import (
    PROGRESS_RANK_THRESHOLD,
    SUBJECT_WEAKNESS_PCT_DIFF,
    VOLATILITY_MIN_SWING_RANK,
    VOLATILITY_RANK_THRESHOLD,
    get_band_config,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["analysis"])

# P0-A1：学科/分箱常量与概念判定统一来自 app.analysis.definitions；
# 下方保留旧名字的薄委托，供测试与本模块既有调用点使用。
BASE_SUBJECTS = defs.BASE_SUBJECTS
ELECTIVE_SUBJECTS = defs.ELECTIVE_SUBJECTS
ALL_SUBJECTS = defs.ALL_SUBJECTS
PERCENTILE_BINS = defs.PERCENTILE_BINS
GRADE_SCORE_VALUES = defs.GRADE_SCORE_VALUES
GRADE_SCORE_SEPARATOR_AFTER = defs.GRADE_SCORE_SEPARATOR_AFTER


class BandsNotComputable(DomainError):
    """段位分布不可计算（契约 §2.1 v2.1/F10）：段位阈值口径为年级名次，
    当前范围没有名次事实时返回 409 invalid_scope_param
    （特例覆盖 InvalidScopeParam 的通用 422 映射）。"""

    status_code = 409
    code = "invalid_scope_param"


# ────────────────────────────── 公共计量 ──────────────────────────────


def _analysis_metadata(
    ctx: WorkspaceContext,
    membership_basis: str,
    teaching_class_id: Optional[int] = None,
    fact_revisions=(),
) -> AnalysisMetadata:
    """分析端点元数据：在公共 Metadata 上补 membership_basis（契约 §1.4.1
    v2.1：考试维度=exam，看板/查询时点=current）。"""
    base = _metadata(ctx, teaching_class_id=teaching_class_id, fact_revisions=fact_revisions)
    return AnalysisMetadata(**base.model_dump(), membership_basis=membership_basis)


def _exam_member_ids(db: Session, ctx: WorkspaceContext, exam_name: str) -> List[int]:
    """考试维度成员口径（F08）：按该场考试 exam_date 时点解析本班成员；
    考试日期未知（事实均无日期）→ 回退查询时点成员。教师可访问历史班
    的校验仍由 ctx（绑定/任课）完成，这里只做成员时点解析。"""
    exam_date = q.exam_date_for(db, ctx, exam_name)
    if exam_date is None:
        return list(ctx.member_person_ids)
    return q.members_at(db, ctx.mode, ctx.class_ids, exam_date)


def _xueji_map(db: Session, member_ids) -> Dict[int, Optional[int]]:
    """成员的学籍代码（identity.xueji，随每次明细表导入按文件值覆盖更新）。

    2026-10-24 起名次解析按学籍代码选列（学籍=1 取学籍排名、已知非 1
    只认年级排名、未采集维持学籍排名优先）——本表供 resolve_year_rank
    第三参使用。库中无行的成员不在返回里（视同未采集 None）。"""
    ids = list(dict.fromkeys(member_ids))
    if not ids:
        return {}
    rows = (
        db.query(WsStudentIdentity.id, WsStudentIdentity.xueji)
        .filter(WsStudentIdentity.id.in_(ids))
        .all()
    )
    return {row[0]: row[1] for row in rows}


def _grade_score_of(fact) -> Optional[float]:
    """契约 §1.3 的 grade_score 列由并行波次（迁移 0004）落地；
    列未就绪时缺省 None，不编造。"""
    return getattr(fact, "grade_score", None)


def _avg(values: List[float]) -> Optional[float]:
    """均分：NULL 不进分母（调用方已过滤）；无可计值 → None。
    统一 round(2)，保证同组分数在两域端点读到完全一致的值（E01）。"""
    if not values:
        return None
    return round(sum(values) / len(values), 2)


def _exam_exists_in_domain(
    db: Session, data_domain: str, academic_year_id: int, exam_name: str
) -> bool:
    """该域该学年是否存在该考试（不限班级）：完全不存在 → 调用方 404；
    存在但本班无行由调用方按 200 空态处理。
    homeroom 域 2026-10-23 起对齐 exam_events 可见性（成绩事实之外，
    班级均分表/名次段表导入也算该考试存在）：纯导入考试此前被误判
    「考试不存在」404，AI 工具的精确名解析走同一扇门、同样被拒。"""
    if (
        q.filter_exam(db.query(ScoreFact.id), db, ScoreFact, exam_name)
        .filter(
            ScoreFact.data_domain == data_domain,
            ScoreFact.academic_year_id == academic_year_id,
        )
        .limit(1)
        .first()
        is not None
    ):
        return True
    if data_domain != "homeroom":
        return False
    for model in (WorkspaceClassAverage, WorkspaceRankBand):
        if (
            q.filter_exam(db.query(model.id), db, model, exam_name)
            .filter(
                model.data_domain == "homeroom",
                model.academic_year_id == academic_year_id,
            )
            .limit(1)
            .first()
            is not None
        ):
            return True
    return False


def _exam_exists_for_teaching(
    db: Session, academic_year_id: int, exam_name: str
) -> bool:
    """teaching 端点的考试存在性（2026-10 两域成绩不互通后放宽保留）：
    任一域存在该考试即不算越界 404（本班无行 → 200 空态），目录
    （/shared/exams）仍只列本域事件。"""
    return _exam_exists_in_domain(
        db, "teaching", academic_year_id, exam_name
    ) or _exam_exists_in_domain(db, "homeroom", academic_year_id, exam_name)


def _exam_exists_for_homeroom(db: Session, ctx, exam_name: str) -> bool:
    """homeroom 端点的考试存在性：任一域存在该考试即不算越界 404
    （本班无行 → 200 空态）。2026-10 两域成绩不互通后不再投影对侧
    成绩，此处仅维持存在性语义（目录只列本域事件）。"""
    if _exam_exists_in_domain(db, "homeroom", ctx.academic_year_id, exam_name):
        return True
    if ctx.link_id is None:
        return False
    return _exam_exists_in_domain(db, "teaching", ctx.academic_year_id, exam_name)


def _class_labels(db: Session, class_ids) -> Dict[int, str]:
    rows = (
        db.query(TeachingClass.id, TeachingClass.label)
        .filter(TeachingClass.id.in_(list(class_ids)))
        .all()
    )
    return {row[0]: row[1] for row in rows}


def _teaching_member_rows(
    db: Session,
    ctx: WorkspaceContext,
    class_ids,
    subject: str,
    exam_name: Optional[str],
    member_ids: Optional[Sequence[int]] = None,
) -> List[Tuple[int, Optional[float], Optional[float], str, Optional[str]]]:
    """教学班成员事实（stats/students/class-compare 共用口径）：
    teaching 域指定班行，统一走 readable_facts（F09；两域隔离后仅本域
    事实）。member_ids 缺省查询时点成员；考试维度端点传考试时点成员
    （F08）。

    返回 [(person_id, score, grade_score, source_domain, class_label)]，
    person_id 为 teaching 域身份。空成员 → 空列表（合法空态）。"""
    if member_ids is None:
        member_ids = ctx.member_person_ids
    labels = _class_labels(db, class_ids)
    return [(e.person_id, e.fact.score, _grade_score_of(e.fact), e.source_domain,
             labels.get(e.class_ref_id)) for e in _teaching_member_entries(
                 db, ctx, class_ids, exam_name, member_ids)]


def _teaching_member_entries(db, ctx, class_ids, exam_name, member_ids):
    # 与统计/分数段相同的作用域及考试时点成员门，保留完整事实供明细透传。
    return q.readable_facts(db, ctx, exam_name, member_ids=member_ids, class_ids=class_ids)


def _teaching_exam_grade(db, entries, class_ids):
    from app.api import exam_events as events
    grades = set()
    for event_id in {e.fact.exam_event_id for e in entries if e.fact.exam_event_id}:
        event = db.get(WorkspaceExamEvent, events.canonical_id(db, event_id))
        if event and event.grade in (1, 2, 3):
            grades.add(event.grade)
    for exam_id in {e.fact.teaching_exam_id for e in entries if e.fact.teaching_exam_id}:
        exam = db.get(TeachingExamScope, exam_id)
        if exam and exam.grade in (1, 2, 3):
            grades.add(exam.grade)
    if not grades:
        grades = {g for (g,) in db.query(TeachingClass.grade).filter(
            TeachingClass.id.in_(class_ids)).all() if g in (1, 2, 3)}
    return next(iter(grades)) if len(grades) == 1 else None


def _exam_grade_of_facts(db: Session, facts) -> Optional[int]:
    """列序年级（2026-10-22 拍板的学科/总分规范列序）：取事实关联的考试
    事件 grade（归并到 canonical 根）；事实无事件（legacy）、事件无年级或
    同场年级混杂 → None（order_totals 回退既有字母序）。"""
    from app.api import exam_events as events

    grades = set()
    for fact in facts:
        if fact.exam_event_id:
            event = db.get(WorkspaceExamEvent, events.canonical_id(db, fact.exam_event_id))
            if event is not None and event.grade in (1, 2, 3):
                grades.add(event.grade)
    return next(iter(grades)) if len(grades) == 1 else None


def _resolve_homeroom_ctx(db: Session, teacher_id: int, academic_year_id, class_id, term_id):
    """homeroom 分析端点的作用域解析（与 students.py 画像同模式：
    class_id 可选，缺省取教师绑定班；非绑定班 404）。"""
    if class_id is not None:
        q.check_admin_class_exists(db, class_id)
    return resolve_workspace_context(
        db,
        teacher_id,
        "homeroom",
        {"academic_year_id": academic_year_id, "term_id": term_id, "class_id": class_id},
    )


def _homeroom_grade(db: Session, ctx: WorkspaceContext) -> int:
    row = (
        db.query(AdministrativeClass.grade)
        .filter(AdministrativeClass.id.in_(list(ctx.class_ids)))
        .first()
    )
    if row is None:
        raise ResourceOutOfScope("homeroom class not found")
    return int(row[0])


def _rank_map(pairs: List[Tuple[int, Optional[float]]]) -> Dict[int, Optional[int]]:
    """班内（成员集内）名次：共享定义 min_ranks 的薄委托
    （同分同名次 1,2,2,4；NULL 不参与名次；只对传入成员计算）。"""
    return defs.min_ranks(pairs)


def _rank_metric_options(grade: int, mode: str) -> List[dict]:
    """排名指标选项：共享定义（与旧 /api/rank-metrics 同一口径）。"""
    return defs.metric_options(grade, mode)


def _rank_metric_meta(grade: int, metric: str, mode: str) -> dict:
    try:
        return defs.metric_meta(grade, metric, mode)
    except ValueError:
        raise InvalidScopeParam(
            "unsupported rank metric for grade", details={"metric": metric, "grade": grade}
        )


def _normalized_percentile(value: Optional[float]) -> Optional[float]:
    """百分位归一化：共享定义薄委托。"""
    return defs.normalized_percentile(value)


def _percentile_bin(value: Optional[float]) -> Optional[str]:
    """年级百分位五等分箱：共享定义薄委托（缺失 → None，不落箱）。"""
    return defs.percentile_bin(value)


def _rank_bin(rank: Optional[int]) -> Optional[str]:
    """名次 40 名一档分箱：共享定义薄委托（缺失 → None）。"""
    return defs.rank_bin(rank)


def _rank_bin_label(key: str) -> str:
    """名次分箱展示文案：共享定义薄委托。"""
    return defs.rank_bin_label(key)


def _distribution_total_types(grade: int) -> Tuple[str, ...]:
    """名次分布图例口径：共享定义薄委托。"""
    return defs.distribution_total_types(grade)


# ────────────────────── homeroom：单场统计（§2.1） ──────────────────────


@router.get(
    "/homeroom/analysis/exams/{exam_name}/stats",
    response_model=HomeroomExamStatsResponse,
)
@domain_endpoint
def homeroom_exam_stats(
    exam_name: str,
    academic_year_id: Optional[int] = None,
    class_id: Optional[int] = None,
    term_id: Optional[int] = None,
    db: Session = Depends(get_db),
) -> HomeroomExamStatsResponse:
    teacher_id = current_teacher_id(db)
    ctx = _resolve_homeroom_ctx(db, teacher_id, academic_year_id, class_id, term_id)
    if not _exam_exists_for_homeroom(db, ctx, exam_name):
        raise ResourceOutOfScope(
            "exam not found in homeroom domain", details={"exam_name": exam_name}
        )
    # A1 统一口径：沿用 exam_event_id、根事件去重、readable_facts 权限与
    # F08 考试时点成员；屏蔽缺考残留值及非法原始分/名次/百分位。
    scope = val.resolve_exam_applicable_scope(db, ctx, exam_name)
    member_ids = list(scope.applicable_member_ids)
    entries = list(scope.entries)
    facts = [e.fact for e in entries]
    # 2026-10-22 列序拍板：学科/总分按规范序输出（年级取该考试事件的
    # grade；事件年级不可得 → 总分回退字母序）。
    exam_grade = _exam_grade_of_facts(db, facts)
    by_subject: Dict[str, List] = {}
    by_total: Dict[str, List] = {}
    for f in facts:
        if f.total_type is None:
            by_subject.setdefault(f.subject, []).append(f)
        else:
            by_total.setdefault(f.total_type, []).append(f)

    subjects = []
    totals = []
    subject_avails = {}
    total_avails = {}
    small_sample = False
    xueji_map = _xueji_map(db, member_ids)
    for subject in defs.order_subjects(by_subject):
        avail = val.evaluate_exam_availability(
            db,
            ctx,
            exam_name,
            subject=subject,
            metric_kind="raw_score",
            scope=scope,
            xueji_map=xueji_map,
        )
        subject_avails[subject] = avail
        valid = [fv.score for fv in avail.by_person.values() if fv.is_valid and fv.score is not None]
        valid_grade_scores = [
            float(fv.grade_score)
            for fv in avail.by_person.values()
            if fv.is_valid and fv.grade_score is not None
        ]
        valid_percentiles = [
            round(fv.grade_percentile * 100, 2)
            for fv in avail.by_person.values()
            if fv.is_valid and fv.grade_percentile is not None
        ]
        dist = ccs.compute_distribution_stats(valid)
        if len(valid) < 5:
            small_sample = True
        subjects.append(
            HomeroomSubjectStat(
                subject=subject,
                avg=_avg(valid),
                max=max(valid) if valid else None,
                min=min(valid) if valid else None,
                median=dist["median"],
                q1=dist["q1"],
                q3=dist["q3"],
                stddev=dist["stddev"],
                full_score=None,
                small_sample=len(valid) < 5,
                quantile_method=ccs.QUANTILE_METHOD if valid else None,
                valid_count=len(valid),
                missing_count=avail.coverage["absent_count"],
                score_basis="raw",
                grade_score_avg=_avg(valid_grade_scores),
                grade_score_valid_count=len(valid_grade_scores),
                percentile_avg=_avg(valid_percentiles),
                percentile_valid_count=len(valid_percentiles),
                coverage=ScoreCoverage(**avail.coverage),
            )
        )
    for total_type in defs.order_totals(by_total, exam_grade):
        avail = val.evaluate_exam_availability(
            db,
            ctx,
            exam_name,
            total_type=total_type,
            metric_kind="total_rank",
            scope=scope,
            xueji_map=xueji_map,
        )
        total_avails[total_type] = avail
        valid = [fv.score for fv in avail.by_person.values() if fv.is_valid and fv.score is not None]
        dist = ccs.compute_distribution_stats(valid)
        if len(valid) < 5:
            small_sample = True
        ranks = [
            fv.year_rank
            for fv in avail.by_person.values()
            if fv.is_valid and fv.year_rank is not None
        ]
        rank_rule = (
            "+3总分为选科等级分之和，无年级排名（不从等级分反推名次）"
            if total_type in cmp.RANKLESS_TOTAL_TYPES and not ranks
            else "学籍=1优先学籍排名（缺时回退年级排名）；学籍非1只取年级排名；不从等级分反推名次"
        )
        cov_model = ScoreCoverage(**avail.coverage)
        totals.append(
            HomeroomTotalStat(
                total_type=total_type,
                avg=_avg(valid),
                max=max(valid) if valid else None,
                min=min(valid) if valid else None,
                median=dist["median"],
                q1=dist["q1"],
                q3=dist["q3"],
                stddev=dist["stddev"],
                full_score=210.0 if total_type == "+3" else None,
                small_sample=len(valid) < 5,
                quantile_method=ccs.QUANTILE_METHOD if valid else None,
                valid_count=len(valid),
                rank_min=min(ranks) if ranks else None,
                rank_max=max(ranks) if ranks else None,
                rank_count=len(ranks),
                rank_rule=rank_rule,
                coverage=cov_model,
            )
        )
    resolved_grade = exam_grade
    if resolved_grade is None and ctx.class_ids:
        admin_cls = db.get(AdministrativeClass, ctx.class_ids[0])
        if admin_cls is not None and admin_cls.grade in (1, 2, 3):
            resolved_grade = int(admin_cls.grade)
    overall_coverage = ScoreCoverage(
        **val.build_exam_overall_coverage(scope, member_ids, subject_avails, total_avails)
    )
    return HomeroomExamStatsResponse(
        metadata=_analysis_metadata(
            ctx,
            scope.membership_basis,
            fact_revisions=[f.data_revision for f in facts],
        ),
        grade=resolved_grade,
        subjects=subjects,
        totals=totals,
        cohort_size=len(member_ids),
        small_sample=small_sample,
        coverage=overall_coverage,
    )


@router.get(
    "/homeroom/analysis/exams/{exam_name}/class-averages",
    response_model=HomeroomClassAveragesResponse,
)
@domain_endpoint
def homeroom_class_averages(
    exam_name: str,
    academic_year_id: Optional[int] = None,
    class_id: Optional[int] = None,
    term_id: Optional[int] = None,
    db: Session = Depends(get_db),
) -> HomeroomClassAveragesResponse:
    """读取随考试导入的全年级班级均分表，不用本班学生成绩反推。"""
    ctx = _resolve_homeroom_ctx(
        db, current_teacher_id(db), academic_year_id, class_id, term_id
    )
    admin_class = db.get(AdministrativeClass, ctx.class_ids[0])
    records = (
        q.filter_exam(db.query(WorkspaceClassAverage), db, WorkspaceClassAverage, exam_name)
        .filter(
            WorkspaceClassAverage.data_domain == "homeroom",
            WorkspaceClassAverage.academic_year_id == ctx.academic_year_id,
            WorkspaceClassAverage.grade == admin_class.grade,
        )
        .all()
    )

    # Identical aggregate sources survive a metadata merge but count once.
    unique_records = {}
    for record in sorted(records, key=lambda r: r.id):
        old = unique_records.get(record.class_num)
        if old is not None and (old.subject_averages != record.subject_averages or old.total_averages != record.total_averages):
            raise InvalidScopeParam("同场班级均分来源存在差异，请先核对来源")
        unique_records[record.class_num] = record
    records = list(unique_records.values())
    subject_keys = {
        key for record in records for key in (record.subject_averages or {}).keys()
    }
    total_keys = {
        key for record in records for key in (record.total_averages or {}).keys()
    }
    preferred_subjects = ALL_SUBJECTS + [
        f"{subject}_{suffix}"
        for subject in ELECTIVE_SUBJECTS
        for suffix in ("原始", "等级")
    ]
    subjects = [key for key in preferred_subjects if key in subject_keys]
    subjects.extend(sorted(subject_keys - set(subjects)))
    preferred_totals = ["主三门", "五门", "九门", "+3", "3+3"]
    total_types = [key for key in preferred_totals if key in total_keys]
    total_types.extend(sorted(total_keys - set(total_types)))

    def _avg_of(record: WorkspaceClassAverage, total_type: str) -> Optional[float]:
        """口径均分：新格式（指标包）取 均分 键，旧格式裸数值即均分。"""
        entry = (record.total_averages or {}).get(total_type)
        if entry is None:
            return None
        if isinstance(entry, dict):
            return entry.get("均分")
        return float(entry)

    def _normalize_total_entry(value) -> Optional[dict]:
        """下发口径指标包（均分/及格率/高分率/低分率/标准差）。

        旧数据裸数值归一化为 {均分: v}；文件自带的校名次仅入库备查、
        不下发（用户口径：展示应用计算的班型内排名）。"""
        if value is None:
            return None
        if isinstance(value, dict):
            payload = {
                key: value[key]
                for key in ("均分", "及格率", "高分率", "低分率", "标准差")
                if key in value
            }
            return payload or None
        return {"均分": value}

    def _official_rank_of(record: WorkspaceClassAverage, total_type: str, key: str) -> Optional[int]:
        entry = (record.total_averages or {}).get(total_type)
        if not isinstance(entry, dict):
            return None
        raw_rank = entry.get(key)
        if raw_rank is None or isinstance(raw_rank, bool):
            return None
        try:
            rank_int = int(round(float(raw_rank)))
            return rank_int if rank_int >= 1 else None
        except (TypeError, ValueError):
            return None

    def _total_count_of(record: WorkspaceClassAverage, total_type: str) -> Optional[int]:
        entry = (record.total_averages or {}).get(total_type)
        if not isinstance(entry, dict):
            return None
        raw_count = entry.get("实考人数")
        if raw_count is None or isinstance(raw_count, bool):
            return None
        try:
            count_int = int(round(float(raw_count)))
            return count_int if count_int >= 0 else None
        except (TypeError, ValueError):
            return None

    # 排名按班级类型分组（平行班/实验班各自 1..n，同分同名次）；
    # 实考 0 人班不参与排名；有效 0 分班不被丢弃。仅当整组缺人数且全列皆为 0/None
    # （旧均分表空口径占位）时排名置 None，不编造并列第一。
    ranks_by_total: Dict[str, Dict[int, Optional[int]]] = {}
    type_groups: Dict[str, list] = {}
    for record in records:
        type_groups.setdefault(record.class_type or "未分类", []).append(record)
    for total_type in total_types:
        ranks_by_total[total_type] = {}
        for group_records in type_groups.values():
            raw_pairs = [
                (r.id, _avg_of(r, total_type), _total_count_of(r, total_type))
                for r in group_records
            ]
            has_known_examinees = any(cnt is not None and cnt > 0 for _, _, cnt in raw_pairs)
            has_positive = any(val is not None and val > 0 for _, val, _ in raw_pairs)
            if not has_known_examinees and not has_positive:
                for record_id, _, _ in raw_pairs:
                    ranks_by_total[total_type][record_id] = None
            else:
                pairs = [
                    (record_id, val if ccs.is_participating_class(val, cnt) else None)
                    for record_id, val, cnt in raw_pairs
                ]
                ranks_by_total[total_type].update(_rank_map(pairs))
    class_type_order = {"平行班": 0, "平行": 0, "实验班": 1, "实验": 1}
    records.sort(
        key=lambda record: (
            class_type_order.get(record.class_type or "", 9),
            record.class_type or "",
            record.class_num,
        )
    )
    class_types = list(dict.fromkeys(record.class_type or "未分类" for record in records))
    full_scores: Dict[str, Optional[float]] = {}
    for s_key in subjects:
        full_scores[s_key] = 70.0 if s_key.endswith("_等级") else None
    for t_key in total_types:
        full_scores[f"__total__{t_key}"] = 210.0 if t_key == "+3" else None
    rows_out = [
        HomeroomClassAverageRow(
            class_type=record.class_type,
            class_num=record.class_num,
            teacher_name=record.teacher_name,
            subjects={key: (record.subject_averages or {}).get(key) for key in subjects},
            totals={
                key: _normalize_total_entry((record.total_averages or {}).get(key))
                for key in total_types
            },
            total_ranks={
                key: ranks_by_total[key].get(record.id) for key in total_types
            },
            official_total_ranks={
                key: _official_rank_of(record, key, "校名次") for key in total_types
            },
            official_class_ranks={
                key: _official_rank_of(record, key, "班名次") for key in total_types
            },
            total_counts={
                key: _total_count_of(record, key)
                for key in total_types
                if _total_count_of(record, key) is not None
            },
        )
        for record in records
    ]
    has_headcounts = any(bool(r.subject_counts) or bool(r.total_counts) for r in rows_out)
    has_official_ranks = any(
        any(v is not None for v in r.official_total_ranks.values()) for r in rows_out
    )
    return HomeroomClassAveragesResponse(
        metadata=_analysis_metadata(
            ctx,
            "exam",
            fact_revisions=[record.data_revision for record in records],
        ),
        exam_name=q.exam_label(db, exam_name),
        grade=admin_class.grade,
        subjects=subjects,
        total_types=total_types,
        class_types=class_types,
        full_scores=full_scores,
        source_metadata={
            "data_source": "官方班级均分表（行政班）",
            "class_kind": "administrative",
            "has_headcounts": has_headcounts,
            "has_official_ranks": has_official_ranks,
            "denominator_note": (
                "包含同科实考人数时按实考人数加权"
                if has_headcounts
                else "原表不含各班各科实考人数，聚合均分仅可标为“各班均分的平均”，不冒充全年级加权均分"
            ),
            "rank_sources": {
                "total_ranks": "系统按同班型均分降序计算（同分同名次）",
                "official_total_ranks": "学校原表校名次（原表提供时单独列示）",
                "subject_ranks": "系统按同班型单科均分降序计算（同分同名次）",
            },
            "cutline_source": "原表总分及格率、高分率、低分率沿用学校原表标准",
        },
        current_class_num=admin_class.class_num,
        rows=rows_out,
    )


# ────────────────────── homeroom：单场学生表（§2.1） ──────────────────────


@router.get(
    "/homeroom/analysis/exams/{exam_name}/students",
    response_model=HomeroomExamStudentsResponse,
)
@domain_endpoint
def homeroom_exam_students(
    exam_name: str,
    academic_year_id: Optional[int] = None,
    class_id: Optional[int] = None,
    term_id: Optional[int] = None,
    db: Session = Depends(get_db),
) -> HomeroomExamStudentsResponse:
    teacher_id = current_teacher_id(db)
    ctx = _resolve_homeroom_ctx(db, teacher_id, academic_year_id, class_id, term_id)
    if not _exam_exists_for_homeroom(db, ctx, exam_name):
        raise ResourceOutOfScope(
            "exam not found in homeroom domain", details={"exam_name": exam_name}
        )
    # A1 统一口径：按考试时点成员 + readable_facts 权限取数，经有效性公共函数
    # 屏蔽缺考/非法行的残留百分位、等级分与排名，同时透出 statuses 供查缺考/未选。
    scope = val.resolve_exam_applicable_scope(db, ctx, exam_name)
    member_ids = list(scope.applicable_member_ids)
    entries = list(scope.entries)
    # 空态：该场本班无任何可读行 → students=[]（契约 §2.1/任务书）
    if not entries:
        empty_cov = val.build_coverage_summary(
            (val.evaluate_fact_validity(None, grade=scope.exam_grade) for _ in member_ids),
            expected_status=scope.expected_status,
            expected_note=scope.expected_note,
        )
        return HomeroomExamStudentsResponse(
            metadata=_analysis_metadata(ctx, scope.membership_basis),
            students=[],
            coverage=ScoreCoverage(**empty_cov),
        )

    # 2026-10-22 列序拍板：scores/grade_scores/percentiles/totals/ranks 的
    # 键序按规范序输出（学科语数英+六选科；总分按事件年级的口径序）。
    subject_keys = defs.order_subjects(
        {e.fact.subject for e in entries if e.fact.total_type is None}
    )
    total_keys = defs.order_totals(
        {e.fact.total_type for e in entries if e.fact.total_type is not None},
        _exam_grade_of_facts(db, [e.fact for e in entries]),
    )
    xueji_map = _xueji_map(db, member_ids)
    by_person: Dict[int, Dict[str, Optional[float]]] = defaultdict(dict)
    totals_by_person: Dict[int, Dict[str, Optional[float]]] = defaultdict(dict)
    grade_scores_by_person: Dict[int, Dict[str, Optional[float]]] = defaultdict(dict)
    percentiles_by_person: Dict[int, Dict[str, Optional[float]]] = defaultdict(dict)
    ranks_by_person: Dict[int, Dict[str, Optional[int]]] = defaultdict(dict)
    statuses_by_person: Dict[int, Dict[str, str]] = defaultdict(dict)

    subject_avails = {}
    for subject in subject_keys:
        avail = val.evaluate_exam_availability(
            db, ctx, exam_name, subject=subject, metric_kind="raw_score",
            scope=scope, xueji_map=xueji_map,
        )
        subject_avails[subject] = avail
        for pid, fv in avail.by_person.items():
            by_person[pid][subject] = fv.score
            grade_scores_by_person[pid][subject] = fv.grade_score
            percentiles_by_person[pid][subject] = fv.grade_percentile
            statuses_by_person[pid][subject] = fv.status

    total_avails = {}
    for total_type in total_keys:
        avail = val.evaluate_exam_availability(
            db, ctx, exam_name, total_type=total_type, metric_kind="total_rank",
            scope=scope, xueji_map=xueji_map,
        )
        total_avails[total_type] = avail
        for pid, fv in avail.by_person.items():
            totals_by_person[pid][total_type] = fv.score
            percentiles_by_person[pid][total_type] = fv.grade_percentile
            ranks_by_person[pid][total_type] = fv.year_rank
            statuses_by_person[pid][total_type] = fv.status

    alias_map = q.aliases_for(db, member_ids, "homeroom", ctx.academic_year_id)
    name_map = q.names_for(db, member_ids)
    admin_class = db.get(AdministrativeClass, ctx.class_ids[0])
    admin_class_num = admin_class.class_num if admin_class is not None else None
    students = []
    for person_id in member_ids:
        entry = HomeroomAnalysisStudent(
            person_id=person_id,
            name=name_map.get(person_id),
            alias=alias_map.get(person_id),
            xueji=xueji_map.get(person_id),
            class_num=admin_class_num,
            scores={
                subject: by_person.get(person_id, {}).get(subject)
                for subject in subject_keys
            },
            grade_scores={
                subject: grade_scores_by_person.get(person_id, {}).get(subject)
                for subject in subject_keys
            },
            percentiles={
                key: percentiles_by_person.get(person_id, {}).get(key)
                for key in [*subject_keys, *total_keys]
            },
            totals={
                total_type: totals_by_person.get(person_id, {}).get(total_type)
                for total_type in total_keys
            },
            ranks={
                total_type: ranks_by_person.get(person_id, {}).get(total_type)
                for total_type in total_keys
            },
            statuses={
                key: statuses_by_person.get(person_id, {}).get(key, val.STATUS_UNIMPORTED)
                for key in [*subject_keys, *total_keys]
            },
        )
        students.append(entry)

    # 整场覆盖摘要：按人汇总全科/总分有效事实（与科目列顺序无关，至少一科实考者不计全场缺考）
    summary_cov = val.build_exam_overall_coverage(
        scope, member_ids, subject_avails, total_avails
    )

    return HomeroomExamStudentsResponse(
        metadata=_analysis_metadata(
            ctx,
            scope.membership_basis,
            fact_revisions=[e.fact.data_revision for e in entries],
        ),
        students=students,
        coverage=ScoreCoverage(**summary_cov),
    )


@router.get(
    "/homeroom/analysis/rank-metrics",
    response_model=HomeroomRankMetricsResponse,
)
@domain_endpoint
def homeroom_rank_metrics(
    mode: str = "frequency",
    academic_year_id: Optional[int] = None,
    class_id: Optional[int] = None,
    term_id: Optional[int] = None,
    db: Session = Depends(get_db),
) -> HomeroomRankMetricsResponse:
    if mode not in {"frequency", "range"}:
        raise InvalidScopeParam("mode must be frequency or range", details={"mode": mode})
    ctx = _resolve_homeroom_ctx(
        db, current_teacher_id(db), academic_year_id, class_id, term_id
    )
    grade = _homeroom_grade(db, ctx)
    return HomeroomRankMetricsResponse(
        metadata=_analysis_metadata(ctx, "current"),
        grade=grade,
        metrics=[HomeroomRankMetric(**row) for row in _rank_metric_options(grade, mode)],
    )


@router.get(
    "/homeroom/analysis/rank-frequency",
    response_model=HomeroomRankFrequencyResponse,
)
@domain_endpoint
def homeroom_rank_frequency(
    metric: str,
    exam_names: str,
    academic_year_id: Optional[int] = None,
    class_id: Optional[int] = None,
    term_id: Optional[int] = None,
    db: Session = Depends(get_db),
) -> HomeroomRankFrequencyResponse:
    ctx = _resolve_homeroom_ctx(
        db, current_teacher_id(db), academic_year_id, class_id, term_id
    )
    grade = _homeroom_grade(db, ctx)
    meta = _rank_metric_meta(grade, metric, "frequency")
    selected_names = list(dict.fromkeys(name.strip() for name in exam_names.split(",") if name.strip()))
    if not selected_names:
        raise InvalidScopeParam("at least one exam is required")

    if meta["kind"] == "subject_grade_score":
        bins = [
            HomeroomRankFrequencyBin(
                key=f"g{score}",
                label=f"{score}分",
                separator_after=score in GRADE_SCORE_SEPARATOR_AFTER,
            )
            for score in GRADE_SCORE_VALUES
        ]
    elif meta["kind"] == "subject_percentile":
        bins = [
            HomeroomRankFrequencyBin(key=key, label=label)
            for key, label, _lower, _upper in PERCENTILE_BINS
        ]
    else:
        bins = []

    rows: Dict[int, Dict[str, int]] = defaultdict(lambda: defaultdict(int))
    person_ids = set()
    revisions = []
    exam_rows = []
    rank_keys = set()
    coverages = []
    distinct_valid_pids = set()
    absent_counts: Dict[int, int] = defaultdict(int)
    missing_metric_counts: Dict[int, int] = defaultdict(int)
    per_exam_records: Dict[int, List[HomeroomRankFrequencyExamValue]] = defaultdict(list)
    raw_endpoint_values: Dict[Tuple[str, int], float] = {}
    exam_snapshots: List[Tuple[str, str, Optional[str], Any]] = []
    from app.api import exam_events as events

    # 先在当前授权范围内把唯一当前名、已归并旧名与 event:<id> 解析到同一稳定根键再去重，
    # 同名异日等歧义名称由 resolve_stable_exam_key 立即拒绝。
    canonical_selected = list(
        dict.fromkeys(
            events.resolve_stable_exam_key(db, ctx, name) for name in selected_names
        )
    )
    for exam_name in canonical_selected:
        if not _exam_exists_for_homeroom(db, ctx, exam_name):
            raise ResourceOutOfScope(
                "exam not found in homeroom domain", details={"exam_name": exam_name}
            )
        avail = val.evaluate_exam_availability(
            db,
            ctx,
            exam_name,
            subject=None if meta["kind"] == "total_rank" else meta["key"],
            total_type=meta["key"] if meta["kind"] == "total_rank" else None,
            metric_kind=meta["kind"],
        )
        coverages.append(avail.coverage)
        entries = list(avail.scope.entries)
        exam_date_str = next(
            (q.display_exam_date(entry.fact) for entry in entries if q.display_exam_date(entry.fact)),
            None,
        )
        exam_rows.append(
            HomeroomRankFrequencyExam(
                exam_name=avail.scope.exam_label,
                exam_date=exam_date_str,
            )
        )
        exam_snapshots.append((exam_name, avail.scope.exam_label, exam_date_str, avail))

    # 按时间升序排列考试快照，确保矩阵、散点、首末差按真实考次先后计算
    exam_snapshots.sort(key=lambda item: (item[2] is not None, item[2] or "", item[1]))

    for exam_key, exam_label, exam_date_str, avail in exam_snapshots:
        exam_xueji_map = (
            _xueji_map(db, list(avail.by_person.keys()))
            if meta["kind"] == "total_rank"
            else {}
        )
        for pid, fv in avail.by_person.items():
            if not fv.is_valid:
                # A1：缺考/非法原始分残留值绝不进频次分箱；记录缺考次数供多场频次展示
                if fv.is_absent:
                    absent_counts[pid] += 1
                    per_exam_records[pid].append(
                        HomeroomRankFrequencyExamValue(
                            exam_key=exam_key,
                            exam_name=exam_label,
                            exam_date=exam_date_str,
                            value=None,
                            score=None,
                            bin_key=None,
                            status="absent",
                        )
                    )
                else:
                    missing_metric_counts[pid] += 1
                    per_exam_records[pid].append(
                        HomeroomRankFrequencyExamValue(
                            exam_key=exam_key,
                            exam_name=exam_label,
                            exam_date=exam_date_str,
                            value=None,
                            score=fv.score,
                            bin_key=None,
                            status="missing_metric",
                        )
                    )
                continue
            distinct_valid_pids.add(pid)
            key = None
            metric_val: Optional[float] = None
            src_col: Optional[str] = None
            if meta["kind"] == "total_rank":
                key = _rank_bin(fv.year_rank)
                metric_val, src_col = _extract_paired_entry(
                    fv, "total_rank", exam_xueji_map.get(pid)
                )
                if key:
                    rank_keys.add(key)
            elif meta["kind"] == "subject_percentile":
                key = _percentile_bin(fv.grade_percentile)
                if fv.grade_percentile is not None:
                    raw_pct_val = float(fv.grade_percentile) * 100.0
                    raw_endpoint_values[(exam_key, pid)] = raw_pct_val
                    metric_val = round(raw_pct_val, 2)
                else:
                    metric_val = None
                src_col = "grade_percentile" if metric_val is not None else None
            elif meta["kind"] == "subject_grade_score":
                key = defs.grade_score_bin(fv.grade_score)
                metric_val = float(fv.grade_score) if fv.grade_score is not None else None
                if metric_val is not None:
                    raw_endpoint_values[(exam_key, pid)] = metric_val
                src_col = "grade_score" if metric_val is not None else None
            if meta["kind"] == "total_rank" and metric_val is not None:
                raw_endpoint_values[(exam_key, pid)] = metric_val
            if key is None:
                missing_metric_counts[pid] += 1
                per_exam_records[pid].append(
                    HomeroomRankFrequencyExamValue(
                        exam_key=exam_key,
                        exam_name=exam_label,
                        exam_date=exam_date_str,
                        value=metric_val,
                        score=fv.score,
                        bin_key=None,
                        source_column=src_col,
                        status="missing_metric",
                    )
                )
                continue
            rows[pid][key] += 1
            person_ids.add(pid)
            per_exam_records[pid].append(
                HomeroomRankFrequencyExamValue(
                    exam_key=exam_key,
                    exam_name=exam_label,
                    exam_date=exam_date_str,
                    value=metric_val,
                    score=fv.score,
                    bin_key=key,
                    source_column=src_col,
                    status="valid",
                )
            )
            entry = avail.entries_by_person.get(pid)
            if entry is not None:
                revisions.append(entry.fact.data_revision)

    if meta["kind"] == "total_rank":
        bins = [
            HomeroomRankFrequencyBin(key=key, label=_rank_bin_label(key))
            for key in sorted(rank_keys, key=lambda value: int(value.split("_")[0][1:]))
        ]
    all_person_ids = sorted(set(rows.keys()) | set(per_exam_records.keys()))
    names = q.names_for(db, all_person_ids)
    aliases = q.aliases_for(db, all_person_ids, "homeroom", ctx.academic_year_id)
    selected_exam_count = len(exam_snapshots)
    first_exam_key = exam_snapshots[0][0] if selected_exam_count >= 2 else None
    last_exam_key = exam_snapshots[-1][0] if selected_exam_count >= 2 else None
    students = []
    uncounted_students = []
    for person_id in all_person_ids:
        counts = rows.get(person_id, {})
        records = per_exam_records.get(person_id, [])
        # 首末差严格绑定所选考次的共同起止场次；任一端点缺考/缺指标或总分名次换列时留空
        first_rec = next((r for r in records if r.exam_key == first_exam_key), None) if first_exam_key is not None else None
        last_rec = next((r for r in records if r.exam_key == last_exam_key), None) if last_exam_key is not None else None
        first_val = (
            first_rec.value
            if first_rec is not None and first_rec.status == "valid" and first_rec.value is not None
            else None
        )
        last_val = (
            last_rec.value
            if last_rec is not None and last_rec.status == "valid" and last_rec.value is not None
            else None
        )
        same_source_col = (
            first_rec is not None
            and last_rec is not None
            and (
                meta["kind"] != "total_rank"
                or (
                    first_rec.source_column is not None
                    and first_rec.source_column == last_rec.source_column
                )
            )
        )
        raw_first = (
            raw_endpoint_values.get((first_exam_key, person_id))
            if first_exam_key is not None and first_rec is not None and first_rec.status == "valid"
            else None
        )
        raw_last = (
            raw_endpoint_values.get((last_exam_key, person_id))
            if last_exam_key is not None and last_rec is not None and last_rec.status == "valid"
            else None
        )
        first_last_delta = (
            round(raw_last - raw_first, 4)
            if raw_first is not None and raw_last is not None and same_source_col
            else None
        )
        row_obj = HomeroomRankFrequencyStudent(
            person_id=person_id,
            name=names.get(person_id),
            alias=aliases.get(person_id),
            counts={bin_row.key: counts.get(bin_row.key, 0) for bin_row in bins},
            total_count=sum(counts.values()),
            absent_count=absent_counts.get(person_id, 0),
            missing_metric_count=missing_metric_counts.get(person_id, 0),
            selected_exam_count=selected_exam_count,
            first_value=first_val,
            last_value=last_val,
            first_last_delta=first_last_delta,
            exam_values=records,
        )
        if person_id in rows:
            students.append(row_obj)
        else:
            uncounted_students.append(row_obj)
    students.sort(
        key=lambda student: (
            -sum((index + 1) * student.counts.get(bin_row.key, 0) for index, bin_row in enumerate(bins)),
            student.name or "",
        )
    )
    uncounted_students.sort(key=lambda student: (student.name or "", student.person_id))
    exam_rows.sort(key=lambda exam: (exam.exam_date is not None, exam.exam_date or "", exam.exam_name))
    return HomeroomRankFrequencyResponse(
        metadata=_analysis_metadata(ctx, "exam", fact_revisions=revisions),
        metric=metric,
        metric_label=meta["label"],
        metric_kind=meta["kind"],
        exams=exam_rows,
        bins=bins,
        students=students,
        uncounted_students=uncounted_students,
        metric_note=(
            "单科按年级百分位五等分；选考科目按精确等级分统计；"
            "总分按名次每40名一档统计——学籍=1（闵中学籍）取学籍排名、"
            "学籍非1只取年级排名、学籍未采集取学籍排名；缺考及名次缺失不计数。"
        ),
        coverage=ScoreCoverage(
            **val.merge_coverage_summaries(
                coverages,
                distinct_actual_count=len(distinct_valid_pids),
                scope_label=meta["label"],
            )
        ),
    )


# 排名区间筛选的口径说明（metric_note）随指标类型下发：总分=名次、
# 单科=年级前%、选考=等级分；总分文案保留「学籍=1」锚点（AI 覆盖契约
# 测试依赖该词）。
_RANK_RANGE_NOTES = {
    "total_rank": (
        "总分按名次筛选（学籍=1（闵中学籍）取学籍排名、缺时用年级排名补；"
        "学籍非1只取年级排名；学籍未采集取学籍排名）；名次不可得的学生"
        "不进名单（不按百分位推算名次）。"
    ),
    "subject_percentile": (
        "单科按年级排名百分位（前%）筛选，数值越小越靠前；"
        "百分位缺失的学生不进名单；统计全部学生。"
    ),
    "subject_grade_score": (
        "选考科目按等级分（40–70）筛选，数值越大越靠前；"
        "等级分缺失的学生不进名单；统计全部学生。"
    ),
}


@router.get(
    "/homeroom/analysis/exams/{exam_name}/rank-range",
    response_model=HomeroomRankRangeResponse,
)
@domain_endpoint
def homeroom_rank_range(
    exam_name: str,
    metric: str,
    rank_min: int = 1,
    rank_max: int = 100,
    academic_year_id: Optional[int] = None,
    class_id: Optional[int] = None,
    term_id: Optional[int] = None,
    db: Session = Depends(get_db),
) -> HomeroomRankRangeResponse:
    ctx = _resolve_homeroom_ctx(
        db, current_teacher_id(db), academic_year_id, class_id, term_id
    )
    if not _exam_exists_for_homeroom(db, ctx, exam_name):
        raise ResourceOutOfScope(
            "exam not found in homeroom domain", details={"exam_name": exam_name}
        )
    meta = _rank_metric_meta(_homeroom_grade(db, ctx), metric, "range")
    # 区间单位随指标口径（2026-10-23 用户拍板）：总分=名次（≥1）、单科
    # 百分位=年级前%（0–100）、选考=等级分（40–70）；越界或下界大于上界
    # 均 422。
    if meta["kind"] == "total_rank":
        bounds_valid = rank_min >= 1 and rank_max >= rank_min
    elif meta["kind"] == "subject_percentile":
        bounds_valid = 0 <= rank_min <= rank_max <= 100
    else:
        grade_lo = min(defs.GRADE_SCORE_VALUES)
        grade_hi = max(defs.GRADE_SCORE_VALUES)
        bounds_valid = grade_lo <= rank_min <= rank_max <= grade_hi
    if not bounds_valid:
        raise InvalidScopeParam(
            "invalid rank range", details={"rank_min": rank_min, "rank_max": rank_max}
        )
    avail = val.evaluate_exam_availability(
        db,
        ctx,
        exam_name,
        subject=None if meta["kind"] == "total_rank" else meta["key"],
        total_type=meta["key"] if meta["kind"] == "total_rank" else None,
        metric_kind=meta["kind"],
    )
    member_ids = list(avail.scope.applicable_member_ids)
    entries = list(avail.scope.entries)
    matched = []
    scores = []
    for pid, fv in avail.by_person.items():
        if not fv.is_valid:
            continue  # A1：缺考/非法原始分残留百分位、名次、等级分一律不进区间名单
        scores.append((pid, fv.score))
        if meta["kind"] == "total_rank":
            if fv.year_rank is not None and rank_min <= fv.year_rank <= rank_max:
                matched.append((pid, fv.score, fv.year_rank, fv.year_rank))
        elif meta["kind"] == "subject_percentile":
            pct = round(fv.grade_percentile * 100, 1) if fv.grade_percentile is not None else None
            if pct is not None and rank_min <= pct <= rank_max:
                matched.append((pid, fv.score, fv.year_rank, pct))
        else:
            if fv.grade_score is not None and rank_min <= fv.grade_score <= rank_max:
                matched.append(
                    (pid, fv.score, fv.year_rank, int(round(fv.grade_score)))
                )
    class_ranks = _rank_map(scores)
    names = q.names_for(db, member_ids)
    aliases = q.aliases_for(db, member_ids, "homeroom", ctx.academic_year_id)
    students = [
        HomeroomRankRangeStudent(
            person_id=person_id,
            name=names.get(person_id),
            alias=aliases.get(person_id),
            score=score,
            class_rank=class_ranks.get(person_id),
            year_rank=year_rank,
            metric_value=metric_value,
        )
        for person_id, score, year_rank, metric_value in matched
    ]
    if meta["kind"] == "subject_percentile":
        # 前%越小越靠前，升序=从优到劣
        students.sort(
            key=lambda student: (
                student.metric_value if student.metric_value is not None else 10**9,
                student.name or "",
            )
        )
    elif meta["kind"] == "subject_grade_score":
        # 等级分越大越靠前，降序=从优到劣
        students.sort(
            key=lambda student: (-(student.metric_value or 0), student.name or "")
        )
    else:
        students.sort(key=lambda student: (student.year_rank or 10**9, student.name or ""))
    return HomeroomRankRangeResponse(
        metadata=_analysis_metadata(
            ctx, avail.scope.membership_basis, fact_revisions=[entry.fact.data_revision for entry in entries]
        ),
        exam_name=avail.scope.exam_label,
        metric=metric,
        metric_label=meta["label"],
        metric_kind=meta["kind"],
        rank_min=rank_min,
        rank_max=rank_max,
        students=students,
        metric_note=_RANK_RANGE_NOTES[meta["kind"]],
        coverage=ScoreCoverage(**avail.coverage),
    )


@router.get(
    "/homeroom/analysis/exams/{exam_name}/rank-distribution",
    response_model=HomeroomRankDistributionResponse,
)
@domain_endpoint
def homeroom_rank_distribution(
    exam_name: str,
    academic_year_id: Optional[int] = None,
    class_id: Optional[int] = None,
    term_id: Optional[int] = None,
    db: Session = Depends(get_db),
) -> HomeroomRankDistributionResponse:
    ctx = _resolve_homeroom_ctx(
        db, current_teacher_id(db), academic_year_id, class_id, term_id
    )
    if not _exam_exists_for_homeroom(db, ctx, exam_name):
        raise ResourceOutOfScope(
            "exam not found in homeroom domain", details={"exam_name": exam_name}
        )
    grade = _homeroom_grade(db, ctx)
    total_types = _distribution_total_types(grade)
    scope = val.resolve_exam_applicable_scope(db, ctx, exam_name)
    member_ids = list(scope.applicable_member_ids)
    entries = list(scope.entries)
    xueji_map = _xueji_map(db, member_ids)
    counts = {total_type: defaultdict(int) for total_type in total_types}
    students_by_bin: Dict[str, Dict[str, List[int]]] = {
        total_type: defaultdict(list) for total_type in total_types
    }
    coverage_by_total: Dict[str, ScoreCoverage] = {}
    max_rank = 0
    for total_type in total_types:
        avail = val.evaluate_exam_availability(
            db,
            ctx,
            exam_name,
            total_type=total_type,
            metric_kind="total_rank",
            scope=scope,
            xueji_map=xueji_map,
        )
        coverage_by_total[total_type] = ScoreCoverage(**avail.coverage)
        for pid, fv in avail.by_person.items():
            if not fv.is_valid or fv.year_rank is None:
                continue  # A1：缺考/非法总分残留名次绝不进名次分布
            key = _rank_bin(fv.year_rank)
            if key is None:
                continue
            counts[total_type][key] += 1
            students_by_bin[total_type][key].append(pid)
            max_rank = max(max_rank, int(fv.year_rank))
    bin_rows = []
    if max_rank > 0:
        for start in range(1, ((max_rank - 1) // 40 + 1) * 40 + 1, 40):
            key = f"r{start}_{start + 39}"
            bin_rows.append(HomeroomRankFrequencyBin(key=key, label=f"{start}–{start + 39}名"))
    return HomeroomRankDistributionResponse(
        metadata=_analysis_metadata(
            ctx, scope.membership_basis, fact_revisions=[entry.fact.data_revision for entry in entries]
        ),
        exam_name=scope.exam_label,
        grade=grade,
        bins=bin_rows,
        series=[
            HomeroomRankDistributionSeries(
                total_type=total_type,
                counts={bin_row.key: counts[total_type].get(bin_row.key, 0) for bin_row in bin_rows},
                students_by_bin={
                    bin_row.key: students_by_bin[total_type].get(bin_row.key, [])
                    for bin_row in bin_rows
                },
            )
            for total_type in total_types
        ],
        metric_note="按名次每40名一档——学籍=1（闵中学籍）取学籍排名、学籍非1取年级排名、学籍未采集取学籍排名；缺考与缺少名次的总分口径保留图例但不生成柱子。",
        coverage_by_total=coverage_by_total,
    )


@router.get(
    "/homeroom/analysis/exams/{exam_name}/focus",
    response_model=HomeroomFocusResponse,
)
@domain_endpoint
def homeroom_exam_focus(
    exam_name: str,
    academic_year_id: Optional[int] = None,
    class_id: Optional[int] = None,
    term_id: Optional[int] = None,
    db: Session = Depends(get_db),
) -> HomeroomFocusResponse:
    """恢复旧班主任版完整重点关注：主三门学籍名次判定进退步、
    波动、临界/薄弱与稳定优秀；单科百分位判定严重偏科。"""
    teacher_id = current_teacher_id(db)
    ctx = _resolve_homeroom_ctx(db, teacher_id, academic_year_id, class_id, term_id)
    if not _exam_exists_for_homeroom(db, ctx, exam_name):
        raise ResourceOutOfScope(
            "exam not found in homeroom domain", details={"exam_name": exam_name}
        )

    scope = val.resolve_exam_applicable_scope(db, ctx, exam_name)
    member_ids = list(scope.applicable_member_ids)
    entries = list(scope.entries)
    history_entries = q.readable_facts(db, ctx, None, member_ids=member_ids)
    xueji_map = _xueji_map(db, member_ids)
    main3_avail = val.evaluate_exam_availability(
        db,
        ctx,
        exam_name,
        total_type="主三门",
        metric_kind="total_rank",
        scope=scope,
        xueji_map=xueji_map,
    )
    facts_by_person: Dict[int, List[ScoreFact]] = {}
    for entry in entries:
        facts_by_person.setdefault(entry.person_id, []).append(entry.fact)

    band = get_band_config(db)
    # A5 / #7：相对弱科需同科多场可比（连续 ≥ IMBALANCE_MIN_CONSECUTIVE 场），
    # 单场只展示本场差距、不判「严重偏科」；名次选列窗口与诊断趋势同一
    from app.diagnosis.thresholds import EVIDENCE_WINDOW_N, IMBALANCE_MIN_CONSECUTIVE, RULES_VERSION

    names = q.names_for(db, member_ids)
    aliases = q.aliases_for(db, member_ids, "homeroom", ctx.academic_year_id)
    roots = q.canonical_map(db, ctx.academic_year_id)
    target_key = scope.exam_key
    focus: List[HomeroomFocusStudent] = []

    def _history_key(fact: ScoreFact) -> str:
        return q.fact_key(db, fact, roots)

    def _bucket_date(bucket: dict) -> Optional[str]:
        shown = [q.display_exam_date(f) for f in (bucket["main3"], *bucket["subjects"].values()) if f is not None]
        return max((d for d in shown if d is not None), default=None)

    for person_id in member_ids:
        facts = facts_by_person.get(person_id, [])
        total = next((f for f in facts if f.total_type == "主三门"), None)
        if total is None:
            continue
        person_xueji = xueji_map.get(person_id)
        total_fv = val.evaluate_fact_validity(
            total, xueji=person_xueji, grade=scope.exam_grade, total_type="主三门"
        )
        # A1 统一口径：主三门缺考/原始分非法 → 屏蔽残留名次与百分位，不触发任何关注提醒
        if not total_fv.is_valid:
            continue
        rank = total_fv.year_rank
        issues: List[str] = []

        # 本人逐场历史（主三门 + 单科），按统一时间线排序
        history: Dict[str, dict] = {}
        for entry in history_entries:
            if entry.person_id != person_id:
                continue
            fact = entry.fact
            bucket = history.setdefault(_history_key(fact), {"main3": None, "subjects": {}})
            if fact.total_type == "主三门":
                bucket["main3"] = fact
            elif fact.subject and fact.total_type is None:
                bucket["subjects"].setdefault(fact.subject, fact)
        ordered_history = sorted(
            history,
            key=lambda key: (
                _bucket_date(history[key]) is not None,
                _bucket_date(history[key]) or "",
                key,
            ),
        )
        selected_index = next(
            (
                i
                for i, key in enumerate(ordered_history)
                if key == target_key or key == exam_name
                or any(f.exam_name == exam_name for f in (history[key]["main3"], *history[key]["subjects"].values()) if f is not None)
            ),
            None,
        )
        selected_key = ordered_history[selected_index] if selected_index is not None else None
        if selected_index is not None:
            ordered_history = ordered_history[: selected_index + 1]

        def _valid_percentile(fact: Optional[ScoreFact], **kwargs) -> Optional[float]:
            # 缺考/非法原始分/名次缺失的场次不进序列：不转 0、不取残留值
            fv = val.evaluate_fact_validity(fact, **kwargs) if fact is not None else None
            return fv.grade_percentile if fv is not None and fv.is_valid else None

        # 缺考/非法原始分的场次不进名次序列：不转 0、不取残留值。进比较之前
        # 先锁定同一排名列（A5 / #7 审核修复）：学籍排名与年级排名参照群体
        # 不同，逐场解析的值不跨列相减。选列窗口与诊断趋势同一（最近
        # EVIDENCE_WINDOW_N 个有效点，第三轮审核 P1）——同一学生同一场在诊断
        # 与重点关注必须同一列、同一方向；「较上次」取锁定序列末两段，极差、
        # 波动、稳定优秀与场数覆盖全年（锁定列后按 sequence 单独扩展）
        rank_history = []
        for key in ordered_history:
            main3_fact = history[key]["main3"]
            hist_fv = (
                val.evaluate_fact_validity(main3_fact, xueji=person_xueji, total_type="主三门")
                if main3_fact is not None
                else None
            )
            if hist_fv is not None and hist_fv.is_valid:
                rank_history.append((key, hist_fv.xueji_rank, hist_fv.grade_rank))
        locked = defs.lock_rank_column(
            rank_history, xueji=person_xueji, window_n=EVIDENCE_WINDOW_N
        )
        full_points = locked["sequence"]
        full_ranks = [rank for _key, rank in full_points]
        # 「较上次」只在锁定序列的末点就是本场时计算（序列内任意两点同列，可比）；
        # 不足 2 个可比点时没有首末差，不输出极差（单点的「极差 0」没有意义）
        on_current_exam = bool(full_points) and full_points[-1][0] == selected_key
        previous_rank = full_ranks[-2] if on_current_exam and len(full_ranks) >= 2 else None
        rank_change = previous_rank - full_ranks[-1] if previous_rank is not None else None
        rank_range = max(full_ranks) - min(full_ranks) if len(full_ranks) >= 2 else None
        rank_column = locked["column"]
        rank_switched = (
            rank_column is not None and rank_column != defs.year_rank_columns(person_xueji)[0]
        )
        rank_note = (
            f"按{locked['label']}列比较"
            if locked["label"] and (rank_switched or locked["excluded"])
            else None
        )

        # 进退步/波动/段位判定：统一走 app.analysis.definitions（波动/稳定优秀
        # 沿用锁定列的全年序列，阈值口径不变）
        change_issue = defs.progress_issue(rank_change)
        if change_issue is not None:
            issues.append(change_issue)
        # 极差只描述跨度：有方向反转才判波动（340→260→180 单调改善不判）
        if defs.volatility_issue(full_ranks) is not None:
            issues.append(defs.ISSUE_VOLATILE)
        issues.extend(defs.band_issues(rank, band))

        # 单科缺考/非法行屏蔽残留百分位；同场其他实考学科不受影响
        valid_subject_pcts = []
        for f in facts:
            if f.subject and f.total_type is None:
                sfv = val.evaluate_fact_validity(
                    f, xueji=person_xueji, grade=scope.exam_grade, subject=f.subject
                )
                if sfv.is_valid and sfv.grade_percentile is not None:
                    valid_subject_pcts.append((f.subject, sfv.grade_percentile))
        same_exam_weak = defs.subject_weakness_subjects(
            valid_subject_pcts,
            total_fv.grade_percentile,
        )
        # 严重偏科需同科多场可比：从本场向前数，连续 IMBALANCE_MIN_CONSECUTIVE 场
        # 差距均达阈值才判；两侧只取年级百分位（等级分不与百分位相减）
        weak_subjects: List[str] = []
        for subject in same_exam_weak:
            pairs = []
            for key in ordered_history:
                bucket = history[key]
                pairs.append(
                    (
                        _valid_percentile(bucket["subjects"].get(subject), xueji=person_xueji, grade=scope.exam_grade, subject=subject),
                        _valid_percentile(bucket["main3"], xueji=person_xueji, total_type="主三门"),
                    )
                )
            if defs.trailing_weak_count(pairs) >= IMBALANCE_MIN_CONSECUTIVE:
                weak_subjects.append(subject)
        issues.extend(f"严重偏科（{subject}）" for subject in weak_subjects)
        # 稳定优秀：高分段 且有效名次点 ≥ 3 且无大幅跨度——单场只显示本场位置
        stable_issue = defs.stable_high_issue(full_ranks, band)
        if stable_issue is not None:
            issues.append(stable_issue)
        if issues:
            focus.append(
                HomeroomFocusStudent(
                    person_id=person_id,
                    name=names.get(person_id),
                    alias=aliases.get(person_id),
                    total_score=total_fv.score,
                    xueji_rank=rank,
                    issues=issues,
                    weak_subjects=weak_subjects,
                    previous_rank=previous_rank,
                    rank_change=rank_change,
                    rank_range=rank_range,
                    exam_count=len(full_ranks),
                    # 进退步/极差实际取值的名次列（与诊断趋势同一锁定规则）
                    rank_column=rank_column,
                    rank_note=rank_note,
                )
            )

    focus.sort(
        key=lambda row: (
            row.xueji_rank is None,
            row.xueji_rank if row.xueji_rank is not None else 999999,
            row.name or "",
        )
    )
    return HomeroomFocusResponse(
        metadata=_analysis_metadata(
            ctx,
            scope.membership_basis,
            fact_revisions=[entry.fact.data_revision for entry in entries],
        ),
        exam_name=scope.exam_label,
        rules_version=RULES_VERSION,
        config=FocusBandConfig(
            high_score_max=band["high_score_max"],
            critical_min=band["critical_min"],
            critical_max=band["critical_max"],
            weak_min=band["weak_min"],
            subject_weakness_diff=SUBJECT_WEAKNESS_PCT_DIFF,
            progress_rank_threshold=PROGRESS_RANK_THRESHOLD,
            volatility_rank_threshold=VOLATILITY_RANK_THRESHOLD,
            volatility_min_swing=VOLATILITY_MIN_SWING_RANK,
            stable_min_points=3,
            imbalance_min_consecutive=IMBALANCE_MIN_CONSECUTIVE,
        ),
        students=focus,
        coverage=ScoreCoverage(**main3_avail.coverage),
    )


# ────────────────────── homeroom：跨学年趋势（§2.1，E03） ──────────────────────


@router.get("/homeroom/analysis/trends", response_model=TrendsResponse)
@domain_endpoint
def homeroom_trends(
    person_id: int,
    academic_year_id: Optional[int] = None,
    class_id: Optional[int] = None,
    term_id: Optional[int] = None,
    db: Session = Depends(get_db),
) -> TrendsResponse:
    """跨学年分段趋势（E03）：person 必须在当前 homeroom 作用域；
    读取该人 H 域事实（2026-10 用户裁决：两域成绩不互通，不再并入
    teaching 投影行），按学年分组输出。响应结构按学年分组即阻断跨年
    连算，不输出任何跨学年同比字段。"""
    teacher_id = current_teacher_id(db)
    ctx = _resolve_homeroom_ctx(db, teacher_id, academic_year_id, class_id, term_id)
    if person_id not in ctx.member_person_ids:
        raise ResourceOutOfScope(
            "person not in current homeroom scope", details={"person_id": person_id}
        )

    # 按人取 H 域全部学年事实（个人成绩史；identity 唯一锁定本人，无他人数据）；
    # 按学年解析根事件去重（已归并事件不重计，同名异日考试分开），且按 A1 屏蔽
    # 缺考/非法行的残留名次、百分位与等级分。
    raw_facts = (
        db.query(ScoreFact)
        .filter(
            ScoreFact.data_domain == "homeroom",
            ScoreFact.identity_id == person_id,
        )
        .all()
    )
    roots_by_year = {
        ay_id: q.canonical_map(db, ay_id)
        for ay_id in {f.academic_year_id for f in raw_facts}
    }
    deduped_facts: Dict[tuple, Tuple[str, ScoreFact]] = {}
    for f in sorted(raw_facts, key=lambda row: -row.id):
        key = q.fact_key(db, f, roots_by_year.get(f.academic_year_id))
        dedup_key = (f.academic_year_id, f.subject or "", f.total_type or "", key)
        if dedup_key not in deduped_facts:
            deduped_facts[dedup_key] = (key, f)

    identity = db.get(WsStudentIdentity, person_id)
    person_xueji = identity.xueji if identity is not None else None

    def _point(key: str, f: ScoreFact) -> TrendExamPoint:
        fv = val.evaluate_fact_validity(
            f,
            xueji=person_xueji,
            subject=f.subject,
            total_type=f.total_type,
        )
        # 来源年级百分位（0–1）的百分数表示（0–100）；缺考/非法已由 fv 屏蔽为 None
        percentile = round(fv.grade_percentile * 100, 2) if fv.grade_percentile is not None else None
        if f.total_type is not None:
            rank = fv.year_rank
            rank_basis = "school" if rank is not None else None
        else:
            rank = percentile
            rank_basis = "grade_percentile" if rank is not None else None
        return TrendExamPoint(
            exam_name=q.exam_label(db, key) if f.exam_event_id else f.exam_name,
            exam_date=q.display_exam_date(f),
            score=fv.score,
            grade_score=fv.grade_score,
            rank=rank,
            rank_basis=rank_basis,
            percentile=percentile,
        )

    ordered_items = sorted(
        deduped_facts.values(),
        key=lambda item: (
            q.display_exam_date(item[1]) is None,
            q.display_exam_date(item[1]) or "",
            item[0],
            item[1].id,
        ),
    )
    years_raw: Dict[int, dict] = {}
    for key, f in ordered_items:
        group = years_raw.setdefault(f.academic_year_id, {"subjects": {}, "totals": {}})
        if f.total_type is None:
            group["subjects"].setdefault(f.subject, []).append(_point(key, f))
        else:
            group["totals"].setdefault(f.total_type, []).append(_point(key, f))

    ay_rows = (
        db.query(AcademicYear)
        .filter(AcademicYear.id.in_(list(years_raw)))
        .order_by(AcademicYear.start_date.asc(), AcademicYear.id.asc())
        .all()
    )
    years = [
        TrendYearGroup(
            academic_year_id=ay.id,
            academic_year_name=ay.name,
            subjects=years_raw[ay.id]["subjects"],
            totals=years_raw[ay.id]["totals"],
        )
        for ay in ay_rows
    ]
    return TrendsResponse(
        person_id=person_id,
        name=q.names_for(db, [person_id]).get(person_id),
        years=years,
    )


# ────────────────────── homeroom：名次段分布（读导入名次段表） ──────────────────────


@router.get(
    "/homeroom/analysis/exams/{exam_name}/rank-bands",
    response_model=HomeroomRankBandsResponse,
)
@domain_endpoint
def homeroom_rank_bands(
    exam_name: str,
    total_type: Optional[str] = None,
    academic_year_id: Optional[int] = None,
    class_id: Optional[int] = None,
    term_id: Optional[int] = None,
    db: Session = Depends(get_db),
) -> HomeroomRankBandsResponse:
    """段位分布：读取随考试导入的名次段表（3+3总分/主三门两口径）。

    数据只来自 workspace_rank_band（homeroom 域/同学年/同年级），不从学生
    名次现算、不跨工作台取数；无导入数据时 classes 为空列表（前端呈现
    上传引导空态，绝不回退到全年级或编造分段）。"""
    ctx = _resolve_homeroom_ctx(
        db, current_teacher_id(db), academic_year_id, class_id, term_id
    )
    admin_class = db.get(AdministrativeClass, ctx.class_ids[0])
    records = (
        q.filter_exam(db.query(WorkspaceRankBand), db, WorkspaceRankBand, exam_name)
        .filter(
            WorkspaceRankBand.data_domain == "homeroom",
            WorkspaceRankBand.academic_year_id == ctx.academic_year_id,
            WorkspaceRankBand.grade == admin_class.grade,
        )
        .all()
    )
    unique_records = {}
    for record in sorted(records, key=lambda r: r.id):
        unique_records[(record.total_type, record.class_num)] = record

    available_total_types: List[str] = []
    for tt, _ in unique_records:
        if tt not in available_total_types:
            available_total_types.append(tt)
    preferred = ["3+3", "主三门", "五门", "九门", "+3"]
    available_total_types.sort(
        key=lambda tt: (preferred.index(tt) if tt in preferred else 99, tt)
    )
    chosen = total_type if total_type in available_total_types else (
        available_total_types[0] if available_total_types else None
    )

    classes = [
        HomeroomRankBandClass(
            class_num=record.class_num,
            teacher_name=record.teacher_name,
            total=sum(int(band.get("count") or 0) for band in record.bands or []),
            bands=list(record.bands or []),
        )
        for (tt, _), record in sorted(
            unique_records.items(), key=lambda kv: (kv[0][1], kv[1].id)
        )
        if tt == chosen
    ]
    grade_bands: List[dict] = []
    if classes:
        band_count = max(len(c.bands) for c in classes)
        for idx in range(band_count):
            label = None
            count = 0
            for c in classes:
                if idx < len(c.bands):
                    band = c.bands[idx]
                    label = band.get("label")
                    count += int(band.get("count") or 0)
            if label is not None:
                grade_bands.append({"label": label, "count": count})

    return HomeroomRankBandsResponse(
        metadata=_analysis_metadata(ctx, "exam"),
        exam_name=q.exam_label(db, exam_name),
        grade=admin_class.grade,
        total_type=chosen,
        available_total_types=available_total_types,
        current_class_num=admin_class.class_num,
        classes=classes,
        grade_bands=grade_bands,
    )


# ────────────────────── homeroom：段位分布（§2.1，v2.1/F10） ──────────────────────


@router.get("/homeroom/analysis/bands", response_model=BandsResponse)
@domain_endpoint
def homeroom_bands(
    exam_name: str,
    subject: Optional[str] = None,
    metric: str = "score",
    academic_year_id: Optional[int] = None,
    class_id: Optional[int] = None,
    term_id: Optional[int] = None,
    db: Session = Depends(get_db),
) -> BandsResponse:
    """段位分布（v2.1/F10）：段位阈值口径为年级名次（AnalysisConfig 的
    400/500 是名次阈值）。旧班主任总分事实带学籍/年级名次时按名次计算；
    单科或当前范围没有名次事实时返回 409，绝不把名次阈值当分数比较。"""
    if metric not in ("score", "total"):
        raise InvalidScopeParam(
            "metric must be 'score' or 'total'", details={"param": "metric"}
        )
    if subject is None or not subject.strip():
        raise InvalidScopeParam(
            "subject is required (score 模式为学科名，total 模式为 total_type)",
            details={"param": "subject"},
        )
    subject = subject.strip()
    teacher_id = current_teacher_id(db)
    ctx = _resolve_homeroom_ctx(db, teacher_id, academic_year_id, class_id, term_id)
    if not _exam_exists_for_homeroom(db, ctx, exam_name):
        raise ResourceOutOfScope(
            "exam not found in homeroom domain", details={"exam_name": exam_name}
        )
    if metric != "total":
        raise BandsNotComputable(
            "段位按年级名次划分，当前范围暂无名次数据，无法计算"
        )

    avail = val.evaluate_exam_availability(
        db,
        ctx,
        exam_name,
        total_type=subject,
        metric_kind="total_rank",
    )
    entries = list(avail.scope.entries)
    ranked = [
        (pid, fv.year_rank)
        for pid, fv in avail.by_person.items()
        if fv.is_valid and fv.year_rank is not None
    ]
    if not ranked:
        raise BandsNotComputable(
            "段位按年级名次划分，当前范围暂无名次数据，无法计算"
        )

    config = get_band_config(db)
    flags_by_person = {
        person_id: defs.band_flags(rank, config) for person_id, rank in ranked
    }
    high_max = int(config["high_score_max"])
    crit_min = int(config["critical_min"])
    crit_max = int(config["critical_max"])
    weak_min = int(config["weak_min"])
    definitions = [
        (f"高分段（1–{high_max}名）", "high_score", 1, high_max),
        (f"临界段（{crit_min}–{crit_max}名）", "critical", crit_min, crit_max),
        (f"薄弱段（{weak_min}名起）", "weak", weak_min, None),
    ]
    all_member_ids = list(avail.scope.applicable_member_ids)
    ranked_id_set = {person_id for person_id, _rank in ranked}
    unranked_ids = [pid for pid in all_member_ids if pid not in ranked_id_set]
    names = q.names_for(db, all_member_ids)

    def _entry_for(
        label: str,
        members: List[Tuple[int, int]],
        *,
        kind: str,
        r_min: Optional[int],
        r_max: Optional[int],
        cumulative: Optional[int] = None,
        denominator: int = 0,
    ) -> BandEntry:
        sorted_m = sorted(members, key=lambda item: item[1])
        return BandEntry(
            label=label,
            count=len(sorted_m),
            students=[pid for pid, _r in sorted_m],
            names=[n for n in (names.get(pid) for pid, _r in sorted_m) if n],
            kind=kind,
            rank_min=r_min,
            rank_max=r_max,
            cumulative=cumulative,
            cumulative_pct=(
                round(cumulative / denominator * 100, 1)
                if cumulative is not None and denominator > 0
                else None
            ),
        )

    denom = len(ranked)
    bands: List[BandEntry] = []
    for label, key, r_min, r_max in definitions:
        members = [
            (person_id, rank)
            for person_id, rank in ranked
            if flags_by_person[person_id][key]
        ]
        bands.append(
            _entry_for(label, members, kind=key, r_min=r_min, r_max=r_max, denominator=denom)
        )

    # Issue #9：完整覆盖有名次区间（补齐 81–399 等未被三段覆盖的区间，并附累计人数与占比）
    complete_specs: List[Tuple[str, str, int, Optional[int]]] = [
        (f"高分段（1–{high_max}名）", "high_score", 1, high_max),
    ]
    if crit_min > high_max + 1:
        complete_specs.append(
            (f"其他有名次（{high_max + 1}–{crit_min - 1}名）", "gap", high_max + 1, crit_min - 1)
        )
    complete_specs.append(
        (f"临界段（{crit_min}–{crit_max}名）", "critical", crit_min, crit_max)
    )
    if weak_min > crit_max + 1:
        complete_specs.append(
            (f"其他有名次（{crit_max + 1}–{weak_min - 1}名）", "gap", crit_max + 1, weak_min - 1)
        )
    complete_specs.append((f"薄弱段（{weak_min}名起）", "weak", weak_min, None))

    # 累计人数按唯一 student person_id 去重，确保自定义重叠阈值下不会重复计数或超过 100%
    complete_bands: List[BandEntry] = []
    seen_cum_pids: set[int] = set()
    for label, kind, r_min, r_max in complete_specs:
        members = [
            (pid, r)
            for pid, r in ranked
            if r >= r_min and (r_max is None or r <= r_max)
        ]
        seen_cum_pids.update(pid for pid, _r in members)
        complete_bands.append(
            _entry_for(
                label,
                members,
                kind=kind,
                r_min=r_min,
                r_max=r_max,
                cumulative=len(seen_cum_pids),
                denominator=denom,
            )
        )

    other_ranked_members = [
        (pid, r)
        for pid, r in ranked
        if not any(flags_by_person[pid].values())
    ]
    other_ranked = _entry_for(
        f"其他有名次（{high_max + 1}–{crit_min - 1}名）"
        if crit_min > high_max + 1
        else "其他有名次",
        other_ranked_members,
        kind="gap",
        r_min=high_max + 1 if crit_min > high_max + 1 else None,
        r_max=crit_min - 1 if crit_min > high_max + 1 else None,
        denominator=denom,
    )

    unranked = BandEntry(
        label="无名次（缺考或名次缺失）",
        count=len(unranked_ids),
        students=unranked_ids,
        names=[n for n in (names.get(pid) for pid in unranked_ids) if n],
        kind="unranked",
    )

    return BandsResponse(
        metadata=_analysis_metadata(
            ctx,
            avail.scope.membership_basis,
            fact_revisions=[entry.fact.data_revision for entry in entries],
        ),
        total_type=subject,
        bands=bands,
        complete_bands=complete_bands,
        other_ranked=other_ranked,
        unranked=unranked,
        denominator=denom,
        cohort_size=len(all_member_ids),
        coverage=ScoreCoverage(**avail.coverage),
    )


# ────────────────────── homeroom：班级两场配对对比（Issue #9） ──────────────────────


def _paired_metric_spec(grade: int, metric: str) -> Dict[str, Any]:
    """解析班级配对对比指标：
    - total:<total_type>（原始总分，越高越好）
    - total_rank:<total_type>（年级/学籍名次，越小越好）
    - subject:<subject>（单科原始分，越高越好）
    - subject_grade:<subject>（选科等级分，越高越好）
    - subject_pct:<subject>（单科年级前%，越小越好）
    """
    raw = (metric or "").strip()
    if ":" not in raw:
        raise InvalidScopeParam("metric format invalid", details={"metric": metric})
    prefix, key = raw.split(":", 1)
    key = key.strip()
    if not key:
        raise InvalidScopeParam("metric key is required", details={"metric": metric})
    if prefix == "total":
        return {
            "kind": "total_score",
            "key": key,
            "label": f"{key}总分",
            "higher_is_better": True,
            "unit": "分",
            "avail_subject": None,
            "avail_total": key,
            "avail_metric_kind": "raw_score",
        }
    if prefix == "total_rank":
        return {
            "kind": "total_rank",
            "key": key,
            "label": f"{key}总分名次",
            "higher_is_better": False,
            "unit": "名",
            "avail_subject": None,
            "avail_total": key,
            "avail_metric_kind": "total_rank",
        }
    if prefix == "subject":
        return {
            "kind": "subject_score",
            "key": key,
            "label": f"{key}原始分",
            "higher_is_better": True,
            "unit": "分",
            "avail_subject": key,
            "avail_total": None,
            "avail_metric_kind": "raw_score",
        }
    if prefix == "subject_grade":
        if grade not in (2, 3) or key not in ELECTIVE_SUBJECTS:
            raise InvalidScopeParam("仅高二、高三选考科目支持等级分", details={"metric": metric})
        return {
            "kind": "subject_grade_score",
            "key": key,
            "label": f"{key}等级分",
            "higher_is_better": True,
            "unit": "分",
            "avail_subject": key,
            "avail_total": None,
            "avail_metric_kind": "subject_grade_score",
        }
    if prefix == "subject_pct":
        return {
            "kind": "subject_percentile",
            "key": key,
            "label": f"{key}年级前%",
            "higher_is_better": False,
            "unit": "%",
            "avail_subject": key,
            "avail_total": None,
            "avail_metric_kind": "subject_percentile",
        }
    raise InvalidScopeParam("unsupported paired compare metric", details={"metric": metric})


def _extract_paired_entry(
    fv: val.FactValidity,
    kind: str,
    xueji: Optional[int] = None,
) -> Tuple[Optional[float], Optional[str]]:
    """提取 (原始精度值, 来源列名)。

    - 单科百分位保留原始精度（grade_percentile * 100），避免提前舍入把真实变化算成持平；
    - 总分名次区分 xueji_rank 与 grade_rank，供调用方阻断跨列比较（对齐 A2 换列断线规则）。"""
    if not fv.is_valid:
        return None, None
    if kind in ("total_score", "subject_score"):
        return (float(fv.score), "score") if fv.score is not None else (None, None)
    if kind == "total_rank":
        if fv.year_rank is None:
            return None, None
        if xueji is not None and int(xueji) != 1:
            if fv.grade_rank is not None:
                return float(fv.grade_rank), "grade_rank"
            return None, None
        if fv.xueji_rank is not None and fv.xueji_rank == fv.year_rank:
            return float(fv.xueji_rank), "xueji_rank"
        if fv.grade_rank is not None and fv.grade_rank == fv.year_rank:
            return float(fv.grade_rank), "grade_rank"
        return float(fv.year_rank), "year_rank"
    if kind == "subject_grade_score":
        return (float(fv.grade_score), "grade_score") if fv.grade_score is not None else (None, None)
    if kind == "subject_percentile":
        return (
            (float(fv.grade_percentile) * 100.0, "grade_percentile")
            if fv.grade_percentile is not None
            else (None, None)
        )
    return None, None


def _round_paired_value(value: Optional[float], kind: str) -> Optional[float]:
    if value is None:
        return None
    if kind == "subject_percentile":
        return round(float(value), 2)
    return round(float(value), 2)


def _group_ranks(pairs: Sequence[Tuple[int, float]], higher_is_better: bool) -> Dict[int, int]:
    ordered = sorted(
        pairs,
        key=lambda item: (-item[1] if higher_is_better else item[1], item[0]),
    )
    ranks: Dict[int, int] = {}
    last_val: Optional[float] = None
    last_rank = 0
    for idx, (pid, value) in enumerate(ordered, start=1):
        if last_val is None or value != last_val:
            last_rank = idx
            last_val = value
        ranks[pid] = last_rank
    return ranks


@router.get(
    "/homeroom/analysis/paired-compare",
    response_model=PairedCompareResponse,
)
@domain_endpoint
def homeroom_paired_compare(
    exam_a: str,
    exam_b: str,
    metric: str = "total:主三门",
    academic_year_id: Optional[int] = None,
    class_id: Optional[int] = None,
    term_id: Optional[int] = None,
    db: Session = Depends(get_db),
) -> PairedCompareResponse:
    """班级两场配对对比（Issue #9）：
    - 解析稳定考次键后拒绝同一场考试（含考试名与 event:<id> 指向同一场）；
    - 仅取两场均存在有效且同列口径可比值的同一学生交集（总分名次禁止学籍排名↔年级排名跨列比较）；
    - 保留原始精度完成排序、差值与方向判定，再格式化展示；
    - 公布剔除人数（仅A场/仅B场/两场均缺/名次换列）与小样本限制（<5）；
    - 按真实分数/指标变化计算整体与分组中位变化，组内换位单列，
      绝不因组内名次未动而误判无人改善。"""
    from app.api import exam_events as events

    teacher_id = current_teacher_id(db)
    ctx = _resolve_homeroom_ctx(db, teacher_id, academic_year_id, class_id, term_id)
    for ex in (exam_a, exam_b):
        if not _exam_exists_for_homeroom(db, ctx, ex):
            raise ResourceOutOfScope(
                "exam not found in homeroom domain", details={"exam_name": ex}
            )
    key_a = events.resolve_stable_exam_key(db, ctx, exam_a)
    key_b = events.resolve_stable_exam_key(db, ctx, exam_b)
    if key_a == key_b:
        raise InvalidScopeParam(
            "前一次和后一次不能为同一场考试，请选择两场不同考试进行对比",
            details={"exam_a": exam_a, "exam_b": exam_b, "exam_key": key_a},
        )
    spec = _paired_metric_spec(_homeroom_grade(db, ctx), metric)
    avail_a = val.evaluate_exam_availability(
        db,
        ctx,
        key_a,
        subject=spec["avail_subject"],
        total_type=spec["avail_total"],
        metric_kind=spec["avail_metric_kind"],
    )
    avail_b = val.evaluate_exam_availability(
        db,
        ctx,
        key_b,
        subject=spec["avail_subject"],
        total_type=spec["avail_total"],
        metric_kind=spec["avail_metric_kind"],
    )
    dates_a = avail_a.scope.exam_dates
    dates_b = avail_b.scope.exam_dates
    if dates_a and dates_b and min(dates_a) > max(dates_b):
        raise InvalidScopeParam(
            "前一次考试日期晚于后一次考试，请按时间先后顺序选择（前一次早于后一次）",
            details={
                "exam_a": exam_a,
                "exam_b": exam_b,
                "exam_a_date": min(dates_a).isoformat(),
                "exam_b_date": max(dates_b).isoformat(),
            },
        )
    union_ids = sorted(
        set(avail_a.scope.applicable_member_ids) | set(avail_b.scope.applicable_member_ids)
    )
    xueji_map = _xueji_map(db, union_ids)
    vals_a: Dict[int, float] = {}
    vals_b: Dict[int, float] = {}
    src_a: Dict[int, str] = {}
    src_b: Dict[int, str] = {}
    for pid in union_ids:
        fv_a = avail_a.by_person.get(pid)
        fv_b = avail_b.by_person.get(pid)
        px = xueji_map.get(pid)
        va, sa = _extract_paired_entry(fv_a, spec["kind"], px) if fv_a is not None else (None, None)
        vb, sb = _extract_paired_entry(fv_b, spec["kind"], px) if fv_b is not None else (None, None)
        if va is not None and sa is not None:
            vals_a[pid] = va
            src_a[pid] = sa
        if vb is not None and sb is not None:
            vals_b[pid] = vb
            src_b[pid] = sb

    both_present_ids = [pid for pid in union_ids if pid in vals_a and pid in vals_b]
    column_mismatch_ids = [pid for pid in both_present_ids if src_a[pid] != src_b[pid]]
    paired_ids = [pid for pid in both_present_ids if src_a[pid] == src_b[pid]]
    only_a_count = sum(1 for pid in union_ids if pid in vals_a and pid not in vals_b)
    only_b_count = sum(1 for pid in union_ids if pid not in vals_a and pid in vals_b)
    both_missing_count = sum(1 for pid in union_ids if pid not in vals_a and pid not in vals_b)
    column_mismatch_count = len(column_mismatch_ids)
    excluded_count = only_a_count + only_b_count + both_missing_count + column_mismatch_count

    higher_is_better: bool = spec["higher_is_better"]
    ranks_a = _group_ranks([(pid, vals_a[pid]) for pid in paired_ids], higher_is_better)
    ranks_b = _group_ranks([(pid, vals_b[pid]) for pid in paired_ids], higher_is_better)

    # 按基线（exam_a）原始精度从优到劣分三组（人数 ≥ 6 时分高/中/后三段；否则整组展示）
    ordered_by_a = sorted(
        paired_ids,
        key=lambda pid: (-vals_a[pid] if higher_is_better else vals_a[pid], pid),
    )
    tier_by_pid: Dict[int, str] = {}
    if len(ordered_by_a) >= 6:
        n = len(ordered_by_a)
        cut1 = n // 3
        cut2 = (2 * n) // 3
        for idx, pid in enumerate(ordered_by_a):
            if idx < cut1:
                tier_by_pid[pid] = "high"
            elif idx < cut2:
                tier_by_pid[pid] = "mid"
            else:
                tier_by_pid[pid] = "low"
    else:
        for pid in ordered_by_a:
            tier_by_pid[pid] = "all"

    names = q.names_for(db, paired_ids)
    aliases = q.aliases_for(db, paired_ids, "homeroom", ctx.academic_year_id)
    students: List[PairedCompareStudent] = []
    raw_by_pid: Dict[int, Tuple[float, float, float]] = {}
    for pid in ordered_by_a:
        va_raw = vals_a[pid]
        vb_raw = vals_b[pid]
        delta_raw = vb_raw - va_raw
        imp_raw = delta_raw if higher_is_better else (va_raw - vb_raw)
        if imp_raw > 1e-12:
            direction = "improved"
        elif imp_raw < -1e-12:
            direction = "declined"
        else:
            direction = "unchanged"
        ra = ranks_a[pid]
        rb = ranks_b[pid]
        raw_by_pid[pid] = (va_raw, vb_raw, delta_raw)
        students.append(
            PairedCompareStudent(
                person_id=pid,
                name=names.get(pid),
                alias=aliases.get(pid),
                value_a=_round_paired_value(va_raw, spec["kind"]) or 0.0,
                value_b=_round_paired_value(vb_raw, spec["kind"]) or 0.0,
                delta=round(delta_raw, 4) if spec["kind"] == "subject_percentile" else round(delta_raw, 2),
                improvement_delta=round(imp_raw, 4) if spec["kind"] == "subject_percentile" else round(imp_raw, 2),
                direction=direction,
                group_rank_a=ra,
                group_rank_b=rb,
                group_rank_change=ra - rb,
                tier=tier_by_pid[pid],
            )
        )

    def _raw_median(values: Sequence[float]) -> Optional[float]:
        if not values:
            return None
        s_vals = sorted(values)
        n_vals = len(s_vals)
        mid = n_vals // 2
        if n_vals % 2 == 1:
            return s_vals[mid]
        return (s_vals[mid - 1] + s_vals[mid]) / 2.0

    def _fmt_median(values: Sequence[float], *, is_delta: bool = False) -> Optional[float]:
        med = _raw_median(values)
        if med is None:
            return None
        return round(med, 4) if (spec["kind"] == "subject_percentile" and is_delta) else round(med, 2)

    tier_defs = (
        [("high", "前 1/3（靠前）"), ("mid", "中间 1/3（中等）"), ("low", "后 1/3（靠后）")]
        if len(ordered_by_a) >= 6
        else [("all", "全部对比学生")]
    )
    groups: List[PairedCompareGroupSummary] = []
    for tier_key, tier_label in tier_defs:
        subset = [s for s in students if s.tier == tier_key]
        if not subset:
            continue
        groups.append(
            PairedCompareGroupSummary(
                tier=tier_key,
                label=tier_label,
                count=len(subset),
                median_a=_fmt_median([raw_by_pid[s.person_id][0] for s in subset]),
                median_b=_fmt_median([raw_by_pid[s.person_id][1] for s in subset]),
                median_delta=_fmt_median([raw_by_pid[s.person_id][2] for s in subset], is_delta=True),
                improved_count=sum(1 for s in subset if s.direction == "improved"),
                unchanged_count=sum(1 for s in subset if s.direction == "unchanged"),
                declined_count=sum(1 for s in subset if s.direction == "declined"),
            )
        )

    improved_count = sum(1 for s in students if s.direction == "improved")
    unchanged_count = sum(1 for s in students if s.direction == "unchanged")
    declined_count = sum(1 for s in students if s.direction == "declined")
    rank_swaps = sorted(
        [s for s in students if s.group_rank_change != 0],
        key=lambda s: (-abs(s.group_rank_change), s.name or ""),
    )
    median_a = _fmt_median([raw_by_pid[s.person_id][0] for s in students])
    median_b = _fmt_median([raw_by_pid[s.person_id][1] for s in students])
    median_delta = _fmt_median([raw_by_pid[s.person_id][2] for s in students], is_delta=True)
    small_sample = len(students) < 5
    small_sample_note = (
        "两场均有该项有效成绩的学生不足 5 人，个人成绩变化的中位数与各段结果仅供参考。"
        if small_sample
        else None
    )
    if not students:
        if column_mismatch_count > 0:
            summary_note = (
                f"两场考试有 {column_mismatch_count} 人因排名方式不同（学籍排名 ↔ 年级排名）暂不直接对比，"
                "当前无可对比学生。"
            )
        else:
            summary_note = "两场考试在该指标下没有同时有有效成绩的学生，无法对比变化。"
    else:
        sign = "+" if (median_delta or 0) > 0 else ""
        mismatch_note = (
            f"（含排名方式不同未计入 {column_mismatch_count} 人）"
            if column_mismatch_count > 0
            else ""
        )
        summary_note = (
            f"参与对比 {len(students)} 人（未计入 {excluded_count} 人{mismatch_note}），"
            f"个人成绩变化中位数 {sign}{median_delta}{spec['unit']}，"
            f"进步 {improved_count} 人、持平 {unchanged_count} 人、退步 {declined_count} 人；"
            f"对比组内名次变动 {len(rank_swaps)} 人（仅在参与对比学生内部排序，仅供参考，实际进退步以成绩变化为准）。"
        )

    revisions = [
        e.fact.data_revision for e in (*avail_a.scope.entries, *avail_b.scope.entries)
    ]
    return PairedCompareResponse(
        metadata=_analysis_metadata(ctx, "exam", fact_revisions=revisions),
        exam_a=avail_a.scope.exam_label,
        exam_b=avail_b.scope.exam_label,
        metric=metric,
        metric_label=spec["label"],
        metric_kind=spec["kind"],
        higher_is_better=higher_is_better,
        unit=spec["unit"],
        paired_count=len(students),
        excluded_count=excluded_count,
        only_a_count=only_a_count,
        only_b_count=only_b_count,
        both_missing_count=both_missing_count,
        column_mismatch_count=column_mismatch_count,
        small_sample=small_sample,
        small_sample_note=small_sample_note,
        median_a=median_a,
        median_b=median_b,
        median_delta=median_delta,
        improved_count=improved_count,
        unchanged_count=unchanged_count,
        declined_count=declined_count,
        rank_swap_count=len(rank_swaps),
        groups=groups,
        students=students,
        rank_swaps=rank_swaps,
        summary_note=summary_note,
    )


def _teaching_exam_full_score(
    db: Session, academic_year_id: int, subject: str, exam_name: str
) -> Optional[float]:
    """若同场教学平台官方质量表有显式且一致的满分元数据，返回该满分；否则 None。"""
    from app.db.workspace_models import TeachingClassQuality

    scopes = (
        q.filter_exam(db.query(TeachingExamScope), db, TeachingExamScope, exam_name)
        .filter(
            TeachingExamScope.academic_year_id == academic_year_id,
            TeachingExamScope.subject == subject,
        )
        .all()
    )
    if not scopes:
        return None
    scope_ids = [s.id for s in scopes]
    qualities = (
        db.query(TeachingClassQuality)
        .filter(TeachingClassQuality.exam_id.in_(scope_ids))
        .all()
    )
    values = sorted(
        {
            float(row.metrics["full_score"])
            for row in qualities
            if isinstance(row.metrics, dict)
            and row.metrics.get("full_score") is not None
            and float(row.metrics["full_score"]) > 0
        }
    )
    return values[0] if len(values) == 1 else None


# ────────────────────── teaching：单场统计（§2.2） ──────────────────────


@router.get(
    "/teaching/analysis/exams/{exam_name}/stats",
    response_model=TeachingExamStatsResponse,
)
@domain_endpoint
def teaching_exam_stats(
    exam_name: str,
    teaching_class_id: Optional[int] = None,
    academic_year_id: Optional[int] = None,
    term_id: Optional[int] = None,
    db: Session = Depends(get_db),
) -> TeachingExamStatsResponse:
    teacher_id = current_teacher_id(db)
    params, subject, class_ids = q.build_teaching_params(
        db, academic_year_id, teaching_class_id, None, term_id
    )
    ctx = resolve_workspace_context(db, teacher_id, "teaching", params)
    if not _exam_exists_for_teaching(db, ctx.academic_year_id, exam_name):
        raise ResourceOutOfScope(
            "exam not found in teaching domain", details={"exam_name": exam_name}
        )
    avail = val.evaluate_exam_availability(
        db,
        ctx,
        exam_name,
        subject=subject,
        metric_kind="raw_score",
        class_ids=class_ids,
    )
    entries = list(avail.scope.entries)
    applicable_class_ids = sorted(set(avail.scope.applicable_class_ids or class_ids))
    population_key = (
        f"teaching_classes:{','.join(str(cid) for cid in applicable_class_ids)}"
        if applicable_class_ids
        else "teaching_classes:none"
    )
    labels = _class_labels(db, applicable_class_ids)
    population_label = (
        labels.get(class_ids[0], f"教学班 #{class_ids[0]}")
        if teaching_class_id is not None and class_ids
        else f"全部所教班（{len(applicable_class_ids)} 个班）"
    )
    valid = [fv.score for fv in avail.by_person.values() if fv.is_valid and fv.score is not None]
    valid_grade_scores = [
        float(fv.grade_score)
        for fv in avail.by_person.values()
        if fv.is_valid and fv.grade_score is not None
    ]
    valid_percentiles = [
        round(fv.grade_percentile * 100, 2)
        for fv in avail.by_person.values()
        if fv.is_valid and fv.grade_percentile is not None
    ]
    dist = ccs.compute_distribution_stats(valid)
    rank_values = [
        rank
        for rank in _rank_map(
            [(pid, fv.score if fv.is_valid else None) for pid, fv in avail.by_person.items()]
        ).values()
        if rank is not None
    ]
    rank_meta = cmp.build_scope_rank_meta(
        population_label=population_label, denominator=len(valid)
    )
    return TeachingExamStatsResponse(
        metadata=_analysis_metadata(
            ctx,
            avail.scope.membership_basis,
            teaching_class_id=class_ids[0] if teaching_class_id is not None else None,
            fact_revisions=[e.fact.data_revision for e in entries],
        ),
        subject=subject,
        grade=(
            avail.scope.exam_grade
            if avail.scope.exam_grade is not None
            else _teaching_exam_grade(db, entries, class_ids)
        ),
        avg=_avg(valid),
        max=max(valid) if valid else None,
        min=min(valid) if valid else None,
        median=dist["median"],
        q1=dist["q1"],
        q3=dist["q3"],
        stddev=dist["stddev"],
        full_score=_teaching_exam_full_score(db, ctx.academic_year_id, subject, exam_name),
        quantile_method=ccs.QUANTILE_METHOD if valid else None,
        valid_count=avail.coverage["actual_count"],
        missing_count=avail.coverage["absent_count"],
        rank_min=min(rank_values) if rank_values else None,
        rank_max=max(rank_values) if rank_values else None,
        rank_denominator=len(valid),
        rank_rule=rank_meta["note"],
        population_key=population_key,
        applicable_class_ids=applicable_class_ids,
        population_label=population_label,
        grade_score_avg=_avg(valid_grade_scores),
        grade_score_valid_count=len(valid_grade_scores),
        percentile_avg=_avg(valid_percentiles),
        percentile_valid_count=len(valid_percentiles),
        score_basis="raw",
        cohort_size=len(avail.scope.applicable_member_ids),
        small_sample=len(valid) < 5,
        coverage=ScoreCoverage(**avail.coverage),
    )


# ────────────────────── teaching：单场学生表（§2.2） ──────────────────────


@router.get(
    "/teaching/analysis/exams/{exam_name}/students",
    response_model=TeachingExamStudentsResponse,
)
@domain_endpoint
def teaching_exam_students(
    exam_name: str,
    teaching_class_id: Optional[int] = None,
    academic_year_id: Optional[int] = None,
    term_id: Optional[int] = None,
    db: Session = Depends(get_db),
) -> TeachingExamStudentsResponse:
    teacher_id = current_teacher_id(db)
    params, subject, class_ids = q.build_teaching_params(
        db, academic_year_id, teaching_class_id, None, term_id
    )
    ctx = resolve_workspace_context(db, teacher_id, "teaching", params)
    if not _exam_exists_for_teaching(db, ctx.academic_year_id, exam_name):
        raise ResourceOutOfScope(
            "exam not found in teaching domain", details={"exam_name": exam_name}
        )
    avail = val.evaluate_exam_availability(
        db,
        ctx,
        exam_name,
        subject=subject,
        metric_kind="raw_score",
        class_ids=class_ids,
    )
    entries = list(avail.scope.entries)
    validities = {
        e.person_id: avail.by_person.get(e.person_id)
        or val.evaluate_fact_validity(e.fact, grade=avail.scope.exam_grade, subject=subject)
        for e in entries
    }
    ranks = _rank_map([(e.person_id, validities[e.person_id].score) for e in entries])
    name_map = q.names_for(db, [e.person_id for e in entries])
    labels = _class_labels(db, avail.scope.applicable_class_ids or class_ids)
    from app.ingest.teaching_platform import GRADE_LABELS
    students = []
    for e in entries:
        fv = validities[e.person_id]
        students.append(
            TeachingAnalysisStudent(
                person_id=e.person_id,
                name=name_map.get(e.person_id),
                class_label=labels.get(e.class_ref_id),
                score=fv.score,
                grade_score=fv.grade_score,
                grade_label=GRADE_LABELS.get(fv.grade_score),
                xueji_rank=fv.xueji_rank,
                grade_percentile=fv.grade_percentile,
                rank=ranks[e.person_id],
                source_domain=e.source_domain,
            )
        )
    students.sort(key=lambda s: (s.rank is None, s.rank or 0, s.person_id))
    applicable_class_ids = sorted(set(avail.scope.applicable_class_ids or class_ids))
    population_key = (
        f"teaching_classes:{','.join(str(cid) for cid in applicable_class_ids)}"
        if applicable_class_ids
        else "teaching_classes:none"
    )
    population_label = (
        labels.get(class_ids[0], f"教学班 #{class_ids[0]}")
        if teaching_class_id is not None and class_ids
        else f"全部所教班（{len(applicable_class_ids)} 个班）"
    )
    rank_denominator = sum(1 for e in entries if validities[e.person_id].is_valid)
    rank_meta = cmp.build_scope_rank_meta(
        population_label=population_label, denominator=rank_denominator
    )
    return TeachingExamStudentsResponse(
        metadata=_analysis_metadata(
            ctx,
            avail.scope.membership_basis,
            teaching_class_id=class_ids[0] if teaching_class_id is not None else None,
            fact_revisions=[e.fact.data_revision for e in entries],
        ),
        grade=(
            avail.scope.exam_grade
            if avail.scope.exam_grade is not None
            else _teaching_exam_grade(db, entries, class_ids)
        ),
        population_key=population_key,
        applicable_class_ids=applicable_class_ids,
        population_label=population_label,
        rank_denominator=rank_denominator,
        rank_rule=rank_meta["note"],
        students=students,
        coverage=ScoreCoverage(**avail.coverage),
    )


# ────────────────────── teaching：分数段分析（§2.2，官方分数段表同构） ──────────────────────


SCORE_BAND_WIDTHS = (5, 10, 20)


def _score_band_edges(width: int, ceiling: float = 100.0) -> List[float]:
    """分数段下界序列（降序）：按实际满分 ceiling 适配 5/10/20 分段。
    顶段下界 = 严格小于 ceiling 的最大 width 整数倍
    （100 分卷 10 分段 → [90,+∞)；150 分卷 10 分段 → [140,+∞)，20 分段 → [140,+∞)），
    依次降至 0（[0,width) 为底段），边界值不漏不重。"""
    ceil_int = max(int(ceiling), width)
    top = ceil_int - width if ceil_int % width == 0 else (ceil_int // width) * width
    return [float(top - width * i) for i in range(top // width + 1)]


def _resolve_score_band_ceiling(
    full_score: Optional[float],
    max_observed: Optional[float],
    width: int,
) -> float:
    """按显式满分与实测最高分决定分数段上界：
    - 有显式满分（如 150/120/100）时以满分为基准，若有实测分高于满分则向上取 width 整倍数；
    - 无显式满分时：实测最高分 > 100 按 150（或更高 width 整倍数），否则维持 100。"""
    if full_score is not None and full_score > 0:
        base = float(full_score)
        if max_observed is not None and max_observed > base:
            return float(((int(max_observed) // width) + 1) * width)
        return base
    if max_observed is not None and max_observed > 100.0:
        if max_observed <= 150.0:
            return 150.0
        return float(((int(max_observed) // width) + 1) * width)
    return 100.0


def _score_band_class(
    teaching_class_id: Optional[int],
    class_label: str,
    validities: Sequence[val.FactValidity],
    width: int,
    coverage: Optional[dict] = None,
    *,
    ceiling: float = 100.0,
    person_validities: Optional[Dict[int, val.FactValidity]] = None,
) -> TeachingScoreBandClass:
    """单列（一个教学班或当前范围合并）的分数段统计。段口左闭右开：
    顶段左闭（如 100 分卷 90 入 [90,+∞)、150 分卷 140/150 入 [140,+∞)），
    其余按 floor 下界归段（89.5 入 [80,90)、0 入 [0,10)，E02）；
    累计自高分段向下；σ 为总体标准差；缺考/非法原始分不计入任何段与计量，
    缺考单独计 missing_count。"""
    edges = _score_band_edges(width, ceiling)
    idx_of = {edge: i for i, edge in enumerate(edges)}
    if person_validities is not None:
        valid_pairs = [
            (pid, fv.score)
            for pid, fv in person_validities.items()
            if fv.is_valid and fv.score is not None
        ]
        absent_count = sum(1 for fv in person_validities.values() if fv.is_absent)
    else:
        valid_pairs = [
            (None, fv.score)
            for fv in validities
            if fv.is_valid and fv.score is not None
        ]
        absent_count = sum(1 for fv in validities if fv.is_absent)
    valid = [score for _, score in valid_pairs]
    counts = [0] * len(edges)
    band_students: List[List[int]] = [[] for _ in edges]
    for pid, score in valid_pairs:
        if score >= edges[0]:
            counts[0] += 1
            if pid is not None:
                band_students[0].append(pid)
        else:
            b_idx = idx_of[float(int(score // width)) * width]
            counts[b_idx] += 1
            if pid is not None:
                band_students[b_idx].append(pid)
    bands: List[TeachingScoreBand] = []
    cumulative = 0
    for i, edge in enumerate(edges):
        cumulative += counts[i]
        bands.append(
            TeachingScoreBand(
                low=edge,
                high=None if i == 0 else edges[i - 1],
                count=counts[i],
                cumulative=cumulative,
                cumulative_pct=(
                    round(cumulative / len(valid) * 100, 2) if valid else None
                ),
                students=band_students[i],
            )
        )
    dist = ccs.compute_distribution_stats(valid)
    stddev = None
    if valid:
        mean = sum(valid) / len(valid)
        stddev = round(
            (sum((s - mean) ** 2 for s in valid) / len(valid)) ** 0.5, 2
        )
    return TeachingScoreBandClass(
        teaching_class_id=teaching_class_id,
        class_label=class_label,
        valid_count=len(valid),
        missing_count=absent_count,
        max=max(valid) if valid else None,
        min=min(valid) if valid else None,
        avg=_avg(valid),
        median=dist["median"],
        q1=dist["q1"],
        q3=dist["q3"],
        stddev=stddev,
        quantile_method=ccs.QUANTILE_METHOD if valid else None,
        bands=bands,
        coverage=ScoreCoverage(**coverage) if coverage is not None else None,
    )


@router.get(
    "/teaching/analysis/exams/{exam_name}/score-bands",
    response_model=TeachingScoreBandsResponse,
)
@domain_endpoint
def teaching_exam_score_bands(
    exam_name: str,
    band_width: int = 10,
    teaching_class_id: Optional[int] = None,
    academic_year_id: Optional[int] = None,
    term_id: Optional[int] = None,
    db: Session = Depends(get_db),
) -> TeachingScoreBandsResponse:
    """分数段分析：当前范围每个适用教学班一列 + merged（当前范围合并）
    一列，本段/累计/累计比例与 人数/最高/最低/均分/σ。成员与计量口径
    统一走 A1 可用性口径（排除其他年级教学班、屏蔽非法原始分），并按
    实际满分适配 5/10/20 分段（Issue #9）。"""
    if band_width not in SCORE_BAND_WIDTHS:
        raise InvalidScopeParam(
            f"band_width must be one of {SCORE_BAND_WIDTHS}",
            details={"param": "band_width"},
        )
    teacher_id = current_teacher_id(db)
    params, subject, class_ids = q.build_teaching_params(
        db, academic_year_id, teaching_class_id, None, term_id
    )
    ctx = resolve_workspace_context(db, teacher_id, "teaching", params)
    if not _exam_exists_for_teaching(db, ctx.academic_year_id, exam_name):
        raise ResourceOutOfScope(
            "exam not found in teaching domain", details={"exam_name": exam_name}
        )
    merged_avail = val.evaluate_exam_availability(
        db,
        ctx,
        exam_name,
        subject=subject,
        metric_kind="raw_score",
        class_ids=class_ids,
    )
    full_score = _teaching_exam_full_score(db, ctx.academic_year_id, subject, exam_name)
    valid_merged_scores = [
        fv.score
        for fv in merged_avail.by_person.values()
        if fv.is_valid and fv.score is not None
    ]
    max_observed = max(valid_merged_scores) if valid_merged_scores else None
    band_ceiling = _resolve_score_band_ceiling(full_score, max_observed, band_width)

    applicable_ids = list(merged_avail.scope.applicable_class_ids)
    labels = _class_labels(db, applicable_ids)
    classes: List[TeachingScoreBandClass] = []
    small_sample = False
    for tc_id in applicable_ids:
        cls_avail = val.evaluate_exam_availability(
            db,
            ctx,
            exam_name,
            subject=subject,
            metric_kind="raw_score",
            class_ids=[tc_id],
        )
        entry = _score_band_class(
            tc_id,
            labels.get(tc_id, ""),
            list(cls_avail.by_person.values()),
            band_width,
            coverage=cls_avail.coverage,
            ceiling=band_ceiling,
            person_validities=cls_avail.by_person,
        )
        if entry.valid_count < 5:
            small_sample = True
        classes.append(entry)
    merged = _score_band_class(
        None,
        "当前范围合并",
        list(merged_avail.by_person.values()),
        band_width,
        coverage=merged_avail.coverage,
        ceiling=band_ceiling,
        person_validities=merged_avail.by_person,
    )
    if merged.valid_count < 5:
        small_sample = True
    return TeachingScoreBandsResponse(
        metadata=_analysis_metadata(
            ctx,
            merged_avail.scope.membership_basis,
            teaching_class_id=class_ids[0] if teaching_class_id is not None else None,
            fact_revisions=[e.fact.data_revision for e in merged_avail.scope.entries],
        ),
        subject=subject,
        band_width=band_width,
        full_score=full_score,
        band_ceiling=band_ceiling,
        score_basis="raw",
        classes=classes,
        merged=merged,
        small_sample=small_sample,
        coverage=ScoreCoverage(**merged_avail.coverage),
    )


# ────────────────────── teaching：班级对比（§2.2，E04） ──────────────────────


def _build_teaching_class_compare(
    db: Session,
    ctx: WorkspaceContext,
    class_ids: Sequence[int],
    subject: str,
    exam_name: str,
) -> ClassCompareResponse:
    """教学班样本对比公共装配（HTTP 端点与 AI 工具共用，确保逐字段一致）。

    - 本班样本均分恒标 estimated（绝不冒充全级或官方口径）；
    - 检测跨班同人重叠：若同一学生在多个教学班均有成绩，阻断合并加权；
    - 自算分布附中位数、P25–P75、最值、标准差与算法标注；
    - 实考人数与应考人数（考试当日名册）可追溯。"""
    if not _exam_exists_for_teaching(db, ctx.academic_year_id, exam_name):
        raise ResourceOutOfScope(
            "exam not found in teaching domain", details={"exam_name": exam_name}
        )
    # A1 统一口径：排除非本场适用年级教学班，按有效原始分统计实考与缺考
    scope = val.resolve_exam_applicable_scope(db, ctx, exam_name, class_ids=class_ids)
    applicable_ids = list(scope.applicable_class_ids)
    labels = _class_labels(db, applicable_ids)
    full_score = _teaching_exam_full_score(db, ctx.academic_year_id, subject, exam_name)

    classes = []
    small_sample = False
    seen_valid_persons = set()
    has_overlap = False
    unique_scores: Dict[int, float] = {}
    ref_inputs = []
    expected_counts: List[Optional[int]] = []
    for tc_id in applicable_ids:
        cls_avail = val.evaluate_exam_availability(
            db,
            ctx,
            exam_name,
            subject=subject,
            metric_kind="raw_score",
            class_ids=[tc_id],
        )
        raw_expected = cls_avail.coverage.get("expected_count")
        expected_count = int(raw_expected) if raw_expected is not None else None
        raw_absent = cls_avail.coverage.get("absent_count")
        missing_count = int(raw_absent) if raw_absent is not None else 0
        expected_counts.append(expected_count)
        valid_pairs = [
            (pid, fv.score)
            for pid, fv in cls_avail.by_person.items()
            if fv.is_valid and fv.score is not None
        ]
        valid = [score for _, score in valid_pairs]
        for pid, score in valid_pairs:
            if pid in seen_valid_persons:
                has_overlap = True
            seen_valid_persons.add(pid)
            unique_scores.setdefault(pid, score)
        dist = ccs.compute_distribution_stats(valid)
        cls_small = len(valid) < 5
        if cls_small:
            small_sample = True
        label = labels.get(tc_id, "")
        entry = ClassCompareEntry(
            teaching_class_id=tc_id,
            class_label=label,
            member_count=len(valid),
            expected_count=expected_count,
            missing_count=missing_count,
            subject_avg=_avg(valid),
            median=dist["median"],
            q1=dist["q1"],
            q3=dist["q3"],
            max=dist["max"],
            min=dist["min"],
            stddev=dist["stddev"],
            small_sample=cls_small,
            full_score=full_score,
            quantile_method=ccs.QUANTILE_METHOD if valid else None,
            score_basis="raw",
            source="estimated",
        )
        classes.append(entry)
        ref_inputs.append(
            {
                "id": f"teaching:{tc_id}",
                "class_label": label,
                "value": entry.subject_avg,
                "actual_count": entry.member_count,
                "source": "estimated",
                "class_kind": "teaching",
            }
        )

    ref, warnings = ccs.compute_reference_mean(
        ref_inputs,
        value_field="value",
        expected_total_classes=len(classes),
        has_population_overlap=has_overlap,
        allow_weighted_without_aggregate=not has_overlap,
        is_full_grade_scope=False,
    )
    total_expected = (
        sum(c for c in expected_counts if c is not None)
        if expected_counts and all(c is not None for c in expected_counts)
        else None
    )
    sample_summary = None
    if ref is not None:
        merged_dist = ccs.compute_distribution_stats(unique_scores.values())
        sample_summary = {
            **ref,
            "total_expected_count": total_expected,
            "median": merged_dist["median"],
            "q1": merged_dist["q1"],
            "q3": merged_dist["q3"],
            "quantile_method": ccs.QUANTILE_METHOD,
            "quantile_method_label": ccs.QUANTILE_METHOD_LABEL,
        }
    return ClassCompareResponse(
        classes=classes,
        small_sample=small_sample,
        has_population_overlap=has_overlap,
        sample_summary=sample_summary,
        warnings=warnings,
    )


@router.get("/teaching/analysis/class-compare", response_model=ClassCompareResponse)
@domain_endpoint
def teaching_class_compare(
    exam_name: str,
    academic_year_id: Optional[int] = None,
    term_id: Optional[int] = None,
    db: Session = Depends(get_db),
) -> ClassCompareResponse:
    """本班样本均分恒标 estimated（E04）：官方班均表未入库前不提供
    official，绝不拿班内样本冒充年级/官方口径。member_count 为该班
    参与该场考试的有效成员数（非 NULL 且合法原始分），非本场适用年级
    的教学班不计入应考。"""
    teacher_id = current_teacher_id(db)
    params, subject, class_ids = q.build_teaching_params(
        db, academic_year_id, None, None, term_id
    )
    ctx = resolve_workspace_context(db, teacher_id, "teaching", params)
    return _build_teaching_class_compare(db, ctx, class_ids, subject, exam_name)


@router.get(
    "/homeroom/analysis/weekly-focus",
    response_model=HomeroomWeeklyFocusResponse,
)
@domain_endpoint
def homeroom_weekly_focus(
    academic_year_id: Optional[int] = None,
    class_id: Optional[int] = None,
    term_id: Optional[int] = None,
    db: Session = Depends(get_db),
) -> HomeroomWeeklyFocusResponse:
    """班主任工作台本周关注名单（四维信号加权驱动）：
    1. 连续缺交预警（streak >= 2，权重 3 或 2）；
    2. 本周缺交激增（近 7 天缺交 >= 3 次且 >= 2 倍周均，权重 2）；
    3. 最近一次考试关注（临界段、薄弱段、严重偏科，权重 1）；
    4. 谈话跟进待办（未完成跟进事项，权重 2）。
    主要由缺交与待办信号驱动，无新考试也每天实时更新。
    """
    from app.api.homework import _is_pure_missing, _stats_excluded_ids, homework_warnings

    teacher_id = current_teacher_id(db)
    ctx = _resolve_homeroom_ctx(db, teacher_id, academic_year_id, class_id, term_id)
    class_id_val = ctx.class_ids[0]
    member_ids = list(ctx.member_person_ids)
    names = q.names_for(db, member_ids)

    today = date.today()
    week_start = today - timedelta(days=6)
    week_start_str = week_start.isoformat()
    today_str = today.isoformat()

    reasons_by_person: Dict[int, List[Dict[str, any]]] = defaultdict(list)

    def add_signal(pid: int, tag: str, weight: int):
        if pid in ctx.member_person_ids:
            reasons_by_person[pid].append({"tag": tag, "weight": weight})

    # ① 连续缺交预警
    try:
        hw_warn = homework_warnings(
            mode="homeroom",
            class_id=class_id_val,
            academic_year_id=ctx.academic_year_id,
            min_missing=1,
            min_streak=2,
            db=db,
        )
        for s in hw_warn.students:
            streak = s.current_streak or 0
            if streak >= 2:
                weight = 3 if streak >= 3 else 2
                subj = s.streak_subject or s.streak_homework_type or "作业"
                add_signal(s.person_id, f"连续缺交{streak}次（{subj}）", weight)
    except Exception:
        logger.exception("weekly-focus 连续缺交信号计算失败")

    # ② 本周缺交激增：只有纯缺交计入——考勤批次、迟到/没来、忘带行
    # 均不算缺交（与 homework_warnings 的 _is_pure_missing 同口径）。
    try:
        excluded_ids = _stats_excluded_ids(db, "homeroom", ctx.class_ids)
        submissions = (
            db.query(HomeworkSubmission, HomeworkAssignment)
            .join(HomeworkAssignment, HomeworkSubmission.assignment_id == HomeworkAssignment.id)
            .filter(
                HomeworkAssignment.data_domain == "homeroom",
                HomeworkAssignment.class_ref_id == class_id_val,
                HomeworkAssignment.academic_year_id == ctx.academic_year_id,
                HomeworkAssignment.status == "active",
                HomeworkAssignment.subject != "考勤",
                HomeworkSubmission.person_id.in_(member_ids),
                HomeworkSubmission.submission_status == "missing",
            )
            .all()
        )
        total_misses_by_pid: Dict[int, int] = defaultdict(int)
        week_misses_by_pid: Dict[int, int] = defaultdict(int)
        all_dates: List[date] = []
        for sub, assign in submissions:
            if sub.person_id in excluded_ids or not _is_pure_missing(sub):
                continue
            total_misses_by_pid[sub.person_id] += 1
            all_dates.append(assign.assigned_date)
            if week_start <= assign.assigned_date <= today:
                week_misses_by_pid[sub.person_id] += 1

        if all_dates:
            min_d = min(all_dates)
            max_d = max(today, max(all_dates))
            weeks_elapsed = max(1.0, (max_d - min_d).days / 7.0)
            for pid, wk in week_misses_by_pid.items():
                avg = total_misses_by_pid[pid] / weeks_elapsed
                if wk >= 3 and wk >= 2 * max(avg, 0.5):
                    add_signal(pid, f"本周缺交激增（{wk}次）", 2)
    except Exception:
        logger.exception("weekly-focus 本周缺交激增信号计算失败")

    # ③ 最近一次考试临界/薄弱/偏科（按规范事件键定位，避免同名异日考试冲突）
    try:
        latest_exam_fact = (
            db.query(ScoreFact)
            .filter(
                ScoreFact.data_domain == "homeroom",
                ScoreFact.academic_year_id == ctx.academic_year_id,
                ScoreFact.class_ref_id == class_id_val,
            )
            .order_by(ScoreFact.exam_date.desc(), ScoreFact.id.desc())
            .first()
        )
        if latest_exam_fact is not None and latest_exam_fact.exam_name:
            selector = (
                q.fact_key(db, latest_exam_fact)
                if latest_exam_fact.exam_event_id
                else latest_exam_fact.exam_name
            )
            focus_res = homeroom_exam_focus(
                exam_name=selector,
                academic_year_id=ctx.academic_year_id,
                class_id=class_id_val,
                term_id=term_id,
                db=db,
            )
            # 无考试是正常空态，其他缺交与谈话信号仍继续汇总。
            for fs in focus_res.students:
                if fs.issues:
                    for issue in fs.issues:
                        add_signal(fs.person_id, issue, 1)
    except Exception:
        logger.exception("weekly-focus 最近考试关注信号计算失败")

    # ④ 谈话跟进待办
    try:
        from app.api.students_mgmt import _human_notes_filter
        from sqlalchemy import or_

        notes = (
            db.query(WsStudentNote)
            .filter(
                WsStudentNote.data_domain == "homeroom",
                WsStudentNote.person_id.in_(member_ids),
                WsStudentNote.follow_up.isnot(None),
                WsStudentNote.follow_up != "",
                or_(
                    WsStudentNote.follow_up_done == False,
                    WsStudentNote.follow_up_done.is_(None),
                ),
                _human_notes_filter(),
            )
            .all()
        )
        for note in notes:
            add_signal(note.person_id, f"谈话跟进待办：{note.follow_up}", 2)
    except Exception:
        logger.exception("weekly-focus 谈话跟进待办信号计算失败")

    out_students: List[WeeklyFocusStudent] = []
    for pid, items in reasons_by_person.items():
        total_score = sum(i["weight"] for i in items)
        sorted_items = sorted(items, key=lambda x: -x["weight"])
        seen_tags = set()
        unique_tags = []
        for it in sorted_items:
            t = it["tag"]
            if t not in seen_tags:
                seen_tags.add(t)
                unique_tags.append(t)
        out_students.append(
            WeeklyFocusStudent(
                student_id=str(pid),
                name=names.get(pid, f"学生{pid}"),
                score=total_score,
                reasons=unique_tags,
            )
        )

    out_students.sort(key=lambda s: s.score, reverse=True)

    return HomeroomWeeklyFocusResponse(
        metadata=_analysis_metadata(ctx, "current"),
        class_id=class_id_val,
        week={"start": week_start_str, "end": today_str},
        students=out_students,
        total_count=len(out_students),
        note="合并连续缺交预警、本周缺交激增、最近考试临界/薄弱/偏科、谈话跟进待办。由缺交和待办信号驱动，无新考试也每天更新。",
    )
