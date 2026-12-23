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
from typing import Dict, List, Optional, Sequence, Tuple

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api import _queries as q
from app.api import current_teacher_id, domain_endpoint
from app.api.analysis_schemas import (
    AnalysisMetadata,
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
from app.analysis import definitions as defs
from app.analysis.config import (
    PROGRESS_RANK_THRESHOLD,
    SUBJECT_WEAKNESS_PCT_DIFF,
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
    # F08：按考试发生时名册解析成员（考后离班/入班不改写历史人群）；
    # F09：统一可读事实口径（本域事实 + 经门投影行；冲突保留本域值，
    # T-only 科目经投影进入 subjects）。
    member_ids = _exam_member_ids(db, ctx, exam_name)
    entries = q.readable_facts(db, ctx, exam_name, member_ids=member_ids)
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
    small_sample = False
    for subject in defs.order_subjects(by_subject):
        valid = [f.score for f in by_subject[subject] if f.score is not None]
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
                missing_count=len(by_subject[subject]) - len(valid),
                score_basis="raw",
            )
        )
    xueji_map = _xueji_map(db, [f.identity_id for f in facts])
    for total_type in defs.order_totals(by_total, exam_grade):
        valid = [f.score for f in by_total[total_type] if f.score is not None]
        dist = ccs.compute_distribution_stats(valid)
        if len(valid) < 5:
            small_sample = True
        ranks = [
            defs.resolve_year_rank(
                f.xueji_rank, f.grade_rank, xueji_map.get(f.identity_id)
            )
            for f in by_total[total_type]
            if f.score is not None
        ]
        ranks = [r for r in ranks if r is not None]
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
            )
        )
    return HomeroomExamStatsResponse(
        metadata=_analysis_metadata(
            ctx,
            "exam",
            fact_revisions=[f.data_revision for f in facts],
        ),
        subjects=subjects,
        totals=totals,
        cohort_size=len(member_ids),
        small_sample=small_sample,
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
            "cutline_source": "原表总分及格率/高分率/低分率按学校导入切线定义",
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
    # F08：行集合（成员）按考试发生时名册解析；姓名/别名仍是展示投影，
    # 不受成员时点影响。F09：事实走统一可读口径（冲突注记随本域行返回）。
    member_ids = _exam_member_ids(db, ctx, exam_name)
    entries = q.readable_facts(db, ctx, exam_name, member_ids=member_ids)
    # 空态：该场本班无任何可读行 → students=[]（契约 §2.1/任务书）
    if not entries:
        return HomeroomExamStudentsResponse(metadata=_analysis_metadata(ctx, "exam"), students=[])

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
    by_person: Dict[int, Dict[str, Optional[float]]] = {}
    totals_by_person: Dict[int, Dict[str, Optional[float]]] = {}
    grade_scores_by_person: Dict[int, Dict[str, Optional[float]]] = {}
    percentiles_by_person: Dict[int, Dict[str, Optional[float]]] = {}
    ranks_by_person: Dict[int, Dict[str, Optional[int]]] = {}
    for e in entries:
        if e.fact.total_type is None:
            by_person.setdefault(e.person_id, {})[e.fact.subject] = e.fact.score
            if e.fact.grade_score is not None:
                grade_scores_by_person.setdefault(e.person_id, {})[e.fact.subject] = e.fact.grade_score
            if e.fact.grade_percentile is not None:
                percentiles_by_person.setdefault(e.person_id, {})[e.fact.subject] = e.fact.grade_percentile
        else:
            totals_by_person.setdefault(e.person_id, {})[e.fact.total_type] = e.fact.score
            if e.fact.grade_percentile is not None:
                percentiles_by_person.setdefault(e.person_id, {})[e.fact.total_type] = e.fact.grade_percentile
            rank = defs.resolve_year_rank(
                e.fact.xueji_rank, e.fact.grade_rank, xueji_map.get(e.person_id)
            )
            if rank is not None:
                ranks_by_person.setdefault(e.person_id, {})[e.fact.total_type] = rank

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
        )
        students.append(entry)

    return HomeroomExamStudentsResponse(
        metadata=_analysis_metadata(
            ctx,
            "exam",
            fact_revisions=[e.fact.data_revision for e in entries],
        ),
        students=students,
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
    xueji_map: Dict[int, Optional[int]] = {}
    for exam_name in selected_names:
        if not _exam_exists_for_homeroom(db, ctx, exam_name):
            raise ResourceOutOfScope(
                "exam not found in homeroom domain", details={"exam_name": exam_name}
            )
        member_ids = _exam_member_ids(db, ctx, exam_name)
        entries = q.readable_facts(db, ctx, exam_name, member_ids=member_ids)
        xueji_map.update(_xueji_map(db, [e.person_id for e in entries]))
        exam_rows.append(
            HomeroomRankFrequencyExam(
                exam_name=q.exam_label(db, exam_name),
                exam_date=next(
                    (q.display_exam_date(entry.fact) for entry in entries if q.display_exam_date(entry.fact)),
                    None,
                ),
            )
        )
        for entry in entries:
            fact = entry.fact
            key = None
            if meta["kind"] == "total_rank" and fact.total_type == meta["key"]:
                rank = defs.resolve_year_rank(
                    fact.xueji_rank, fact.grade_rank, xueji_map.get(entry.person_id)
                )
                key = _rank_bin(rank)
                if key:
                    rank_keys.add(key)
            elif meta["kind"] == "subject_percentile" and fact.subject == meta["key"]:
                key = _percentile_bin(fact.grade_percentile)
            elif meta["kind"] == "subject_grade_score" and fact.subject == meta["key"]:
                grade_score = _grade_score_of(fact)
                rounded = int(round(grade_score)) if grade_score is not None else None
                key = f"g{rounded}" if rounded in GRADE_SCORE_VALUES else None
            if key is None:
                continue
            rows[entry.person_id][key] += 1
            person_ids.add(entry.person_id)
            revisions.append(fact.data_revision)

    if meta["kind"] == "total_rank":
        bins = [
            HomeroomRankFrequencyBin(key=key, label=_rank_bin_label(key))
            for key in sorted(rank_keys, key=lambda value: int(value.split("_")[0][1:]))
        ]
    names = q.names_for(db, person_ids)
    aliases = q.aliases_for(db, person_ids, "homeroom", ctx.academic_year_id)
    students = [
        HomeroomRankFrequencyStudent(
            person_id=person_id,
            name=names.get(person_id),
            alias=aliases.get(person_id),
            counts={bin_row.key: counts.get(bin_row.key, 0) for bin_row in bins},
            total_count=sum(counts.values()),
        )
        for person_id, counts in rows.items()
    ]
    students.sort(
        key=lambda student: (
            -sum((index + 1) * student.counts.get(bin_row.key, 0) for index, bin_row in enumerate(bins)),
            student.name or "",
        )
    )
    exam_rows.sort(key=lambda exam: (exam.exam_date is not None, exam.exam_date or "", exam.exam_name))
    return HomeroomRankFrequencyResponse(
        metadata=_analysis_metadata(ctx, "exam", fact_revisions=revisions),
        metric=metric,
        metric_label=meta["label"],
        metric_kind=meta["kind"],
        exams=exam_rows,
        bins=bins,
        students=students,
        metric_note=(
            "单科按年级百分位五等分；选考科目按精确等级分统计；"
            "总分按名次每40名一档统计——学籍=1（闵中学籍）取学籍排名、"
            "学籍非1只取年级排名、学籍未采集取学籍排名；名次缺失不计数。"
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
    member_ids = _exam_member_ids(db, ctx, exam_name)
    entries = q.readable_facts(db, ctx, exam_name, member_ids=member_ids)
    xueji_map = _xueji_map(db, member_ids)
    matched = []
    scores = []
    for entry in entries:
        fact = entry.fact
        if meta["kind"] == "total_rank":
            if fact.total_type != meta["key"]:
                continue
        else:
            if fact.subject != meta["key"]:
                continue
        # P0-A1 不编造原则（共享口径）：筛选依据值（名次/百分位/等级分）
        # 缺失即该生不进名单，绝不按其他字段推算。year_rank 对单科口径
        # 仅作展示（fact 带真实校名次时照填，可为 None）。
        year_rank = defs.resolve_year_rank(
            fact.xueji_rank, fact.grade_rank, xueji_map.get(entry.person_id)
        )
        scores.append((entry.person_id, fact.score))
        if meta["kind"] == "total_rank":
            if year_rank is not None and rank_min <= year_rank <= rank_max:
                matched.append((entry.person_id, fact.score, year_rank, year_rank))
        elif meta["kind"] == "subject_percentile":
            percentile = defs.normalized_percentile(fact.grade_percentile)
            pct = round(percentile * 100, 1) if percentile is not None else None
            if pct is not None and rank_min <= pct <= rank_max:
                matched.append((entry.person_id, fact.score, year_rank, pct))
        else:
            grade_score = _grade_score_of(fact)
            if grade_score is not None and rank_min <= grade_score <= rank_max:
                matched.append(
                    (entry.person_id, fact.score, year_rank, int(round(grade_score)))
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
            ctx, "exam", fact_revisions=[entry.fact.data_revision for entry in entries]
        ),
        exam_name=q.exam_label(db, exam_name),
        metric=metric,
        metric_label=meta["label"],
        metric_kind=meta["kind"],
        rank_min=rank_min,
        rank_max=rank_max,
        students=students,
        metric_note=_RANK_RANGE_NOTES[meta["kind"]],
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
    member_ids = _exam_member_ids(db, ctx, exam_name)
    entries = q.readable_facts(db, ctx, exam_name, member_ids=member_ids)
    xueji_map = _xueji_map(db, member_ids)
    counts = {total_type: defaultdict(int) for total_type in total_types}
    max_rank = 0
    for entry in entries:
        fact = entry.fact
        if fact.total_type not in counts:
            continue
        rank = defs.resolve_year_rank(
            fact.xueji_rank, fact.grade_rank, xueji_map.get(entry.person_id)
        )
        key = _rank_bin(rank)
        if key is None:
            continue
        counts[fact.total_type][key] += 1
        max_rank = max(max_rank, int(rank))
    bin_rows = []
    if max_rank > 0:
        for start in range(1, ((max_rank - 1) // 40 + 1) * 40 + 1, 40):
            key = f"r{start}_{start + 39}"
            bin_rows.append(HomeroomRankFrequencyBin(key=key, label=f"{start}–{start + 39}名"))
    return HomeroomRankDistributionResponse(
        metadata=_analysis_metadata(
            ctx, "exam", fact_revisions=[entry.fact.data_revision for entry in entries]
        ),
        exam_name=q.exam_label(db, exam_name),
        grade=grade,
        bins=bin_rows,
        series=[
            HomeroomRankDistributionSeries(
                total_type=total_type,
                counts={bin_row.key: counts[total_type].get(bin_row.key, 0) for bin_row in bin_rows},
            )
            for total_type in total_types
        ],
        metric_note="按名次每40名一档——学籍=1（闵中学籍）取学籍排名、学籍非1取年级排名、学籍未采集取学籍排名；缺少名次的总分口径保留图例但不生成柱子。",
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

    member_ids = _exam_member_ids(db, ctx, exam_name)
    entries = q.readable_facts(db, ctx, exam_name, member_ids=member_ids)
    history_entries = q.readable_facts(db, ctx, None, member_ids=member_ids)
    xueji_map = _xueji_map(db, member_ids)
    facts_by_person: Dict[int, List[ScoreFact]] = {}
    for entry in entries:
        facts_by_person.setdefault(entry.person_id, []).append(entry.fact)

    band = get_band_config(db)
    names = q.names_for(db, member_ids)
    aliases = q.aliases_for(db, member_ids, "homeroom", ctx.academic_year_id)
    focus: List[HomeroomFocusStudent] = []
    for person_id in member_ids:
        facts = facts_by_person.get(person_id, [])
        total = next((f for f in facts if f.total_type == "主三门"), None)
        if total is None:
            continue
        # P0-A1 共享口径（2026-10-24 起按学籍代码选列）：不可得 → None 不落段
        rank = defs.resolve_year_rank(
            total.xueji_rank, total.grade_rank, xueji_map.get(person_id)
        )
        issues: List[str] = []

        historical_totals = {
            q.fact_key(db, e.fact): e.fact
            for e in history_entries
            if e.person_id == person_id and e.fact.total_type == "主三门"
        }
        ordered_totals = sorted(
            historical_totals.values(),
            key=lambda fact: (
                q.display_exam_date(fact) is not None,
                q.display_exam_date(fact) or "",
                fact.exam_name,
            ),
        )
        selected_index = next(
            (i for i, fact in enumerate(ordered_totals) if fact.exam_name == exam_name or q.fact_key(db, fact) == exam_name),
            None,
        )
        if selected_index is not None:
            ordered_totals = ordered_totals[: selected_index + 1]
        # 名次缺失（缺考/未导入）的那一场不进名次序列：不转 0、不残留
        # 上次名次、不伪造连续性（共享口径与 trends 一致）
        ranks = [
            defs.resolve_year_rank(
                fact.xueji_rank, fact.grade_rank, xueji_map.get(person_id)
            )
            for fact in ordered_totals
        ]
        ranks = [value for value in ranks if value is not None]
        previous_rank = ranks[-2] if len(ranks) >= 2 else None
        rank_change = previous_rank - rank if previous_rank is not None and rank is not None else None
        rank_range = max(ranks) - min(ranks) if ranks else None

        # 进退步/波动/段位判定：统一走 app.analysis.definitions
        change_issue = defs.progress_issue(rank_change)
        if change_issue is not None:
            issues.append(change_issue)
        if defs.volatility_issue(ranks) is not None:
            issues.append(defs.ISSUE_VOLATILE)
        issues.extend(defs.band_issues(rank, band))

        weak_subjects: List[str] = defs.subject_weakness_subjects(
            [
                (f.subject, f.grade_percentile)
                for f in facts
                if f.subject and f.total_type is None
            ],
            total.grade_percentile,
        )
        issues.extend(f"严重偏科（{subject}）" for subject in weak_subjects)
        if (
            rank is not None
            and rank <= band["high_score_max"]
            and (rank_range is None or rank_range < VOLATILITY_RANK_THRESHOLD)
        ):
            issues.append("稳定优秀")
        if issues:
            focus.append(
                HomeroomFocusStudent(
                    person_id=person_id,
                    name=names.get(person_id),
                    alias=aliases.get(person_id),
                    total_score=total.score,
                    xueji_rank=rank,
                    issues=issues,
                    weak_subjects=weak_subjects,
                    previous_rank=previous_rank,
                    rank_change=rank_change,
                    rank_range=rank_range,
                    exam_count=len(ranks),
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
            "exam",
            fact_revisions=[entry.fact.data_revision for entry in entries],
        ),
        exam_name=q.exam_label(db, exam_name),
        config=FocusBandConfig(
            high_score_max=band["high_score_max"],
            critical_min=band["critical_min"],
            critical_max=band["critical_max"],
            weak_min=band["weak_min"],
            subject_weakness_diff=SUBJECT_WEAKNESS_PCT_DIFF,
            progress_rank_threshold=PROGRESS_RANK_THRESHOLD,
            volatility_rank_threshold=VOLATILITY_RANK_THRESHOLD,
        ),
        students=focus,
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

    # 按人取 H 域全部学年事实（个人成绩史；identity 唯一锁定本人，无他人数据）
    facts = (
        db.query(ScoreFact)
        .filter(
            ScoreFact.data_domain == "homeroom",
            ScoreFact.identity_id == person_id,
        )
        .all()
    )
    identity = db.get(WsStudentIdentity, person_id)
    person_xueji = identity.xueji if identity is not None else None

    def _point(f: ScoreFact) -> TrendExamPoint:
        # 来源年级百分位（0–1）的百分数表示（0–100），单科与总分统一下发
        # （2026-10-25 雷达图「总分」轴定位用）；缺失 → null，不用分数推算
        percentile_raw = defs.normalized_percentile(f.grade_percentile)
        percentile = round(percentile_raw * 100, 2) if percentile_raw is not None else None
        if f.total_type is not None:
            # 总分：有效名次（共享口径，按学籍代码选列）；缺失 → null
            rank = defs.resolve_year_rank(f.xueji_rank, f.grade_rank, person_xueji)
            rank_basis = "school" if rank is not None else None
        else:
            # 单科：rank 即百分位的百分数表示（0–100），明确标注 grade_percentile
            # 依据；缺失 → null，不残留上次百分位、不用分数推算（P0-A1 保留）
            rank = percentile
            rank_basis = "grade_percentile" if rank is not None else None
        return TrendExamPoint(
            exam_name=f.exam_name,
            exam_date=q.display_exam_date(f),
            score=f.score,
            grade_score=_grade_score_of(f),
            rank=rank,
            rank_basis=rank_basis,
            percentile=percentile,
        )

    years_raw: Dict[int, dict] = {}
    for f in facts:
        group = years_raw.setdefault(f.academic_year_id, {"subjects": {}, "totals": {}})
        if f.total_type is None:
            group["subjects"].setdefault(f.subject, []).append(_point(f))
        else:
            group["totals"].setdefault(f.total_type, []).append(_point(f))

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
            "段位阈值口径为年级名次，当前范围无名次数据，不可计算"
        )

    member_ids = _exam_member_ids(db, ctx, exam_name)
    entries = q.readable_facts(db, ctx, exam_name, member_ids=member_ids)
    xueji_map = _xueji_map(db, member_ids)
    ranked = []
    for entry in entries:
        fact = entry.fact
        if fact.total_type != subject:
            continue
        # 共享口径（2026-10-24 起按学籍代码选列）；缺名次不落段
        rank = defs.resolve_year_rank(
            fact.xueji_rank, fact.grade_rank, xueji_map.get(entry.person_id)
        )
        if rank is not None:
            ranked.append((entry.person_id, rank))
    if not ranked:
        raise BandsNotComputable(
            "段位阈值口径为年级名次，当前范围无名次数据，不可计算"
        )

    config = get_band_config(db)
    flags_by_person = {
        person_id: defs.band_flags(rank, config) for person_id, rank in ranked
    }
    definitions = [
        (f"高分段（1–{config['high_score_max']}名）", "high_score"),
        (
            f"临界段（{config['critical_min']}–{config['critical_max']}名）",
            "critical",
        ),
        (f"薄弱段（{config['weak_min']}名起）", "weak"),
    ]
    # 2026-10-23：每段附 names（按名次升序、与 students 一一对应），供前端悬浮展示名单
    names = q.names_for(db, [person_id for person_id, _rank in ranked])
    bands = []
    for label, key in definitions:
        members = sorted(
            (
                (person_id, rank)
                for person_id, rank in ranked
                if flags_by_person[person_id][key]
            ),
            key=lambda item: item[1],
        )
        bands.append(
            {
                "label": label,
                "count": len(members),
                "students": [person_id for person_id, _rank in members],
                "names": [
                    name
                    for name in (names.get(person_id) for person_id, _rank in members)
                    if name
                ],
            }
        )
    return BandsResponse(
        metadata=_analysis_metadata(
            ctx,
            "exam",
            fact_revisions=[entry.fact.data_revision for entry in entries],
        ),
        total_type=subject,
        bands=bands,
        denominator=len(ranked),
        cohort_size=len(member_ids),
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
    member_ids = _exam_member_ids(db, ctx, exam_name)
    rows = _teaching_member_rows(db, ctx, class_ids, subject, exam_name, member_ids)
    valid = [score for _, score, _, _, _ in rows if score is not None]
    dist = ccs.compute_distribution_stats(valid)
    rank_values = [
        rank
        for rank in _rank_map([(pid, score) for pid, score, _, _, _ in rows]).values()
        if rank is not None
    ]
    return TeachingExamStatsResponse(
        metadata=_analysis_metadata(
            ctx,
            "exam",
            teaching_class_id=class_ids[0] if teaching_class_id is not None else None,
        ),
        subject=subject,
        avg=_avg(valid),
        max=max(valid) if valid else None,
        min=min(valid) if valid else None,
        median=dist["median"],
        q1=dist["q1"],
        q3=dist["q3"],
        stddev=dist["stddev"],
        full_score=_teaching_exam_full_score(db, ctx.academic_year_id, subject, exam_name),
        quantile_method=ccs.QUANTILE_METHOD if valid else None,
        valid_count=len(valid),
        missing_count=len(rows) - len(valid),
        rank_min=min(rank_values) if rank_values else None,
        rank_max=max(rank_values) if rank_values else None,
        score_basis="raw",
        cohort_size=len(member_ids),
        small_sample=len(valid) < 5,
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
    member_ids = _exam_member_ids(db, ctx, exam_name)
    entries = _teaching_member_entries(db, ctx, class_ids, exam_name, member_ids)
    ranks = _rank_map([(e.person_id, e.fact.score) for e in entries])
    name_map = q.names_for(db, [e.person_id for e in entries])
    labels = _class_labels(db, class_ids)
    from app.ingest.teaching_platform import GRADE_LABELS
    students = [
        TeachingAnalysisStudent(
            person_id=e.person_id, name=name_map.get(e.person_id),
            class_label=labels.get(e.class_ref_id), score=e.fact.score,
            grade_score=_grade_score_of(e.fact), grade_label=GRADE_LABELS.get(e.fact.grade_score),
            xueji_rank=e.fact.xueji_rank, grade_percentile=e.fact.grade_percentile,
            rank=ranks[e.person_id], source_domain=e.source_domain,
        ) for e in entries
    ]
    students.sort(key=lambda s: (s.rank is None, s.rank or 0, s.person_id))
    return TeachingExamStudentsResponse(
        metadata=_analysis_metadata(
            ctx, "exam",
            teaching_class_id=class_ids[0] if teaching_class_id is not None else None,
        ),
        grade=_teaching_exam_grade(db, entries, class_ids), students=students,
    )


# ────────────────────── teaching：分数段分析（§2.2，官方分数段表同构） ──────────────────────


SCORE_BAND_WIDTHS = (5, 10, 20)


def _score_band_edges(width: int) -> List[float]:
    """分数段下界序列（降序）：顶段下界 = 严格小于满分 100 的最大 width
    整数倍（10 分段 → [90,+∞)，与官方《分数段分析》导出表同构），
    依次降至 0（[0,width) 为底段）。"""
    top = 100 - width if 100 % width == 0 else (100 // width) * width
    return [float(top - width * i) for i in range(top // width + 1)]


def _score_band_class(
    teaching_class_id: Optional[int],
    class_label: str,
    rows: List[Tuple[int, Optional[float], Optional[float], str, Optional[str]]],
    width: int,
) -> TeachingScoreBandClass:
    """单列（一个教学班或当前范围合并）的分数段统计。段口左闭右开：
    90 入顶段 [90,+∞)、89.5 入 [80,90)、0 入 [0,10)（0 分计入段与
    均分，E02）；累计自高分段向下；σ 为总体标准差；缺考（score NULL）
    不计入任何段与计量，单独 missing_count。"""
    edges = _score_band_edges(width)
    idx_of = {edge: i for i, edge in enumerate(edges)}
    valid = [score for _, score, _, _, _ in rows if score is not None]
    counts = [0] * len(edges)
    for score in valid:
        if score >= edges[0]:
            counts[0] += 1
        else:
            counts[idx_of[float(int(score // width)) * width]] += 1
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
        missing_count=len(rows) - len(valid),
        max=max(valid) if valid else None,
        min=min(valid) if valid else None,
        avg=_avg(valid),
        median=dist["median"],
        q1=dist["q1"],
        q3=dist["q3"],
        stddev=stddev,
        quantile_method=ccs.QUANTILE_METHOD if valid else None,
        bands=bands,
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
    """分数段分析：当前范围每个教学班一列 + merged（当前范围合并）
    一列，本段/累计/累计比例与 人数/最高/最低/均分/σ。成员与计量口径
    同 stats/students（F08 考试时点名册 + F09 readable_facts，含 H 域
    反向投影行）；仅本班口径，绝不提供年级/官方列（官方班级均分走
    班级对比页）。"""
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
    member_ids = _exam_member_ids(db, ctx, exam_name)
    labels = _class_labels(db, class_ids)
    classes: List[TeachingScoreBandClass] = []
    merged_rows: List[
        Tuple[int, Optional[float], Optional[float], str, Optional[str]]
    ] = []
    small_sample = False
    for tc_id in class_ids:
        rows = _teaching_member_rows(db, ctx, [tc_id], subject, exam_name, member_ids)
        entry = _score_band_class(tc_id, labels.get(tc_id, ""), rows, band_width)
        if entry.valid_count < 5:
            small_sample = True
        classes.append(entry)
        merged_rows.extend(rows)
    merged = _score_band_class(None, "当前范围合并", merged_rows, band_width)
    if merged.valid_count < 5:
        small_sample = True
    return TeachingScoreBandsResponse(
        metadata=_analysis_metadata(
            ctx,
            "exam",
            teaching_class_id=class_ids[0] if teaching_class_id is not None else None,
        ),
        subject=subject,
        band_width=band_width,
        score_basis="raw",
        classes=classes,
        merged=merged,
        small_sample=small_sample,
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
    exam_date = q.exam_date_for(db, ctx, exam_name)
    member_ids = _exam_member_ids(db, ctx, exam_name)
    labels = _class_labels(db, class_ids)
    full_score = _teaching_exam_full_score(db, ctx.academic_year_id, subject, exam_name)

    classes = []
    small_sample = False
    seen_valid_persons = set()
    has_overlap = False
    unique_scores: Dict[int, float] = {}
    ref_inputs = []
    total_expected = 0
    for tc_id in class_ids:
        rows = _teaching_member_rows(db, ctx, [tc_id], subject, exam_name, member_ids)
        class_members = (
            q.members_at(db, "teaching", [tc_id], exam_date)
            if exam_date is not None
            else q.members_at(db, "teaching", [tc_id], date.today())
        )
        expected_count = len(class_members)
        total_expected += expected_count
        valid_pairs = [(pid, score) for pid, score, _, _, _ in rows if score is not None]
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
            missing_count=len(rows) - len(valid),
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
    参与该场考试的有效成员数（非 NULL）。成员按考试时点名册解析
    （F08 考试维度口径；响应为契约冻结结构、无 metadata 键）。"""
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

    # ③ 最近一次考试临界/薄弱/偏科
    try:
        latest_exam_fact = (
            db.query(ScoreFact.exam_name)
            .filter(
                ScoreFact.data_domain == "homeroom",
                ScoreFact.academic_year_id == ctx.academic_year_id,
                ScoreFact.class_ref_id == class_id_val,
            )
            .order_by(ScoreFact.exam_date.desc(), ScoreFact.id.desc())
            .first()
        )
        if latest_exam_fact and latest_exam_fact[0]:
            exam_name = latest_exam_fact[0]
            focus_res = homeroom_exam_focus(
                exam_name=q.exam_label(db, exam_name),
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
