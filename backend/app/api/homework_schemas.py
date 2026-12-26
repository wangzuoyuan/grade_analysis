"""P5 作业端点的请求/响应模型（契约 docs/contracts/p5-homework.md）。

独立成文件（不放 schemas.py）：P5 与 P4 波次并行，schemas.py 由其他
负责人持有，避免同文件冲突。请求字段一律用窄类型（str/int）+ 端点内
手工解析校验，保证业务错误统一走 DomainError 契约错误体
（{"error": "invalid_scope_param", ...}），而不是 FastAPI 默认 422 形态。
"""

from typing import List, Optional

from pydantic import BaseModel, Field

from app.api.schemas import Metadata


# ────────────────────────────── 请求（§1.1 / §1.3 / §5） ──────────────────────────────


class HomeworkRowInput(BaseModel):
    """逐人行：person_id 与 name_or_alias 二选一（都给时 person_id 优先）。"""

    person_id: Optional[int] = None
    name_or_alias: Optional[str] = None
    status: str
    evaluation: Optional[str] = None
    attendance: Optional[str] = None


class HomeworkInputSpec(BaseModel):
    """三模式录入：full（全交台账+例外）/ names（名单）/ detailed（逐行）。"""

    kind: str
    names: Optional[List[str]] = None
    rows: Optional[List[HomeworkRowInput]] = None
    all_submitted: Optional[bool] = None
    exceptions: Optional[List[HomeworkRowInput]] = None


class HomeworkPreviewRequest(BaseModel):
    """#14（2026-12-24）起按**内容**录入：content 为新字段（可空，长文本）；
    homework_type 废弃为兼容别名——旧客户端只传 homework_type 时服务端把它
    映射为 content 存储。两者都缺 = 无内容批次（如只登记收交）。"""

    mode: str
    class_id: Optional[int] = None
    teaching_class_id: Optional[int] = None
    academic_year_id: Optional[int] = None
    subject: str
    content: Optional[str] = None
    homework_type: Optional[str] = None
    assigned_date: str
    due_date: Optional[str] = None
    # 批次来源（UI 不采集；E2 订正布置等后续来源按此扩展，默认 teacher）
    source: Optional[str] = None
    # E2 / #25：普通订正（无小题明细）可选关联考试元数据
    source_exam_event_id: Optional[int] = None
    source_exam_name: Optional[str] = None
    source_exam_date: Optional[str] = None
    correction_mode: Optional[str] = None
    # 来源试卷版本 ID（E2/E3 约定，已由 0032 建列）：可空，写入时校验同作用域存在
    source_paper_version_id: Optional[int] = None
    input: HomeworkInputSpec


class HomeworkConfirmRequest(BaseModel):
    token: str


class HomeworkPatchRequest(BaseModel):
    revision: int
    rows: Optional[List[HomeworkRowInput]] = None
    due_date: Optional[str] = None
    assigned_date: Optional[str] = None
    content: Optional[str] = None
    homework_type: Optional[str] = None
    subject: Optional[str] = None


class SemesterCreateRequest(BaseModel):
    academic_year_id: int
    name: str
    start_date: str
    end_date: str


class SemesterUpdateRequest(BaseModel):
    name: Optional[str] = None
    start_date: Optional[str] = None
    end_date: Optional[str] = None


# ────────────────────────────── 录入响应（§1.1 / §1.2） ──────────────────────────────


class HomeworkPersonBrief(BaseModel):
    person_id: int
    name: Optional[str] = None


class HomeworkSubmissionBrief(HomeworkPersonBrief):
    status: str
    evaluation: Optional[str] = None
    attendance: Optional[str] = None
    special_note: Optional[str] = None
    quality_negative: bool = False


class HomeworkExistingBatch(BaseModel):
    assignment_id: int
    batch_token: str
    revision: int


class HomeworkPreviewAssignment(BaseModel):
    subject: str
    # homework_type 兼容保留（值 = content 或旧种类）；新消费方读 content
    homework_type: str
    content: Optional[str] = None
    assigned_date: str
    due_date: Optional[str] = None
    source: str = "teacher"
    source_paper_version_id: Optional[int] = None
    expected_members: List[HomeworkPersonBrief]
    submissions: List[HomeworkSubmissionBrief]
    warnings: List[str]


class HomeworkPreviewResponse(BaseModel):
    token: str
    expires_at: str
    assignment: HomeworkPreviewAssignment
    existing_batches: List[HomeworkExistingBatch]


class HomeworkConfirmResponse(BaseModel):
    assignment_id: int
    revision: int
    submitted: int
    missing: int
    excused: int


# ────────────────────────────── 详情 / 列表 / 看板（§1.3 / §2） ──────────────────────────────


class HomeworkRateStats(BaseModel):
    """逐批次的计数与提交率；分母 = 快照人数 − excused，快照为空 →
    rate 为 null 且 rate_unavailable=True（H03：仅缺交历史不推断全交）。"""

    expected_count: int
    submitted: int
    missing: int
    excused: int
    submission_rate: Optional[float] = None
    rate_unavailable: bool = False


class HomeworkAssignmentListItem(HomeworkRateStats):
    assignment_id: int
    data_domain: str
    subject: str
    # homework_type 兼容保留（值 = content 或旧种类，恒非空）；新消费方读 content
    homework_type: str
    content: Optional[str] = None
    assigned_date: str
    due_date: Optional[str] = None
    revision: int
    status: str
    attendance_count: int = 0
    negative_count: int = 0
    excused_ids: Optional[List[int]] = None
    missing_ids: Optional[List[int]] = None
    attendance_ids: Optional[List[int]] = None
    negative_ids: Optional[List[int]] = None
    # 忘带学生名单（evaluation 含忘带词）；忘带是缺交的子集，绝不改变 missing 计数口径
    forgot_ids: Optional[List[int]] = None
    # E2 / #25 来源试卷与订正快照元数据（普通作业为空）
    source: Optional[str] = None
    source_paper_version_id: Optional[int] = None
    source_exam_event_id: Optional[int] = None
    source_exam_name: Optional[str] = None
    source_exam_date: Optional[str] = None
    correction_mode: Optional[str] = None
    source_paper_version_no: Optional[int] = None
    source_paper_revision: Optional[int] = None
    source_paper_variant: Optional[str] = None
    has_correction_items: bool = False


class HomeworkAssignmentListResponse(BaseModel):
    metadata: Metadata
    total: int
    items: List[HomeworkAssignmentListItem]


class HomeworkSubmissionOut(HomeworkSubmissionBrief):
    # 仅归属教学班查看订正批次时返回（跨域不泄露私有小题题单进度）
    correction_item_count: Optional[int] = None
    correction_corrected_count: Optional[int] = None
    correction_still_wrong_count: Optional[int] = None


class HomeworkRemovedCorrectionStudent(BaseModel):
    """已因重新核分移出应交名单、仅保留历史题单的只读学生条目（E2 / #25）。"""
    person_id: int
    name: Optional[str] = None
    removed_item_count: int = 0
    historical_submission_status: Optional[str] = None
    removed_at_revision: Optional[int] = None


class HomeworkAssignmentDetail(HomeworkRateStats):
    metadata: Metadata
    assignment_id: int
    data_domain: str
    academic_year_id: int
    subject: str
    # homework_type 兼容保留（值 = content 或旧种类，恒非空）；新消费方读 content
    homework_type: str
    content: Optional[str] = None
    assigned_date: str
    due_date: Optional[str] = None
    revision: int
    status: str
    # E2 / #25 来源试卷与订正快照元数据
    source: Optional[str] = None
    source_paper_version_id: Optional[int] = None
    source_exam_event_id: Optional[int] = None
    source_exam_name: Optional[str] = None
    source_exam_date: Optional[str] = None
    correction_mode: Optional[str] = None
    source_paper_version_no: Optional[int] = None
    source_paper_revision: Optional[int] = None
    source_paper_variant: Optional[str] = None
    has_correction_items: bool = False
    snapshot_version: Optional[int] = None
    paper_regraded: bool = False
    expected_members: List[HomeworkPersonBrief]
    submissions: List[HomeworkSubmissionOut]
    removed_correction_students: List[HomeworkRemovedCorrectionStudent] = []


class HomeworkPatchResponse(BaseModel):
    assignment_id: int
    revision: int
    updated: int


class HomeworkDeleteResponse(BaseModel):
    success: bool
    assignment_id: int
    status: str
    revision: int


class HomeworkDashboardGroup(HomeworkRateStats):
    label: str
    assignments: int
    negative_count: int = 0


class HomeworkDashboardResponse(BaseModel):
    metadata: Metadata
    group_by: str
    basis: str
    groups: List[HomeworkDashboardGroup]


# ────────────────────────────── 学生事件流 / 预警（§2 / §3） ──────────────────────────────


class HomeworkStudentEvent(BaseModel):
    assignment_id: int
    assigned_date: str
    subject: str
    # homework_type 兼容保留（值 = content 或旧种类，恒非空）；新消费方读 content
    homework_type: str
    content: Optional[str] = None
    status: str
    evaluation: Optional[str] = None
    # 批次归属域（2026-10-24 单账本口径）：与当前工作台域不同 = 跨域共享
    # 行（教学端读到的班主任域批次 / 反之），前端据此标「班主任侧/教学侧」
    data_domain: Optional[str] = None


class HomeworkConflictBatch(BaseModel):
    """冲突日里同一学科同一天的两侧批次（一行一个域）。"""

    assignment_id: int
    # homework_type 兼容保留（值 = content 或旧种类）；新消费方读 content
    homework_type: str
    content: Optional[str] = None
    data_domain: str
    status: str


class HomeworkConflictDay(BaseModel):
    """2026-10-24 跨域冲突日：同一天一侧缺交、另一侧已交。连缺按已交
    处理、缺交行不进计数，该天单列提示人工核实修正其中一侧。"""

    date: str
    subject: str
    batches: List[HomeworkConflictBatch]


class HomeworkConflictBrief(BaseModel):
    date: str
    subject: str


class HomeworkStudentStreaks(BaseModel):
    current_missing_streak: Optional[int] = None
    streak_basis: str = "events"
    longest_missing_streak: int = 0


class HomeworkStudentResponse(BaseModel):
    metadata: Metadata
    person_id: int
    name: Optional[str] = None
    events: List[HomeworkStudentEvent]
    streaks: HomeworkStudentStreaks
    conflicts: List[HomeworkConflictDay] = Field(default_factory=list)


class HomeworkRecentMissing(BaseModel):
    assignment_id: int
    assigned_date: str
    subject: str
    # homework_type 兼容保留（值 = content 或旧种类）；新消费方读 content
    homework_type: str
    content: Optional[str] = None


class HomeworkWindowStats(BaseModel):
    """近 N 天窗口统计（C2/#15：次数与率并列，机会数即分母）。

    - 缺交按批计（每份应交作业一次机会），缺交率 = 缺交批次 / 机会批次；
    - 机会数只含应交且未豁免（请假、忘带、出勤异常不计分子分母）的批次；
    - 无登记（opportunities=0）与零缺交（opportunities>0 且缺交=0）分开：
      无登记时 missing_rate 为 null，绝不当作全交；
    - last_record_date 为窗口内该生最近一次有批次登记的日期（无登记为 null）。
    """

    days: int
    missing_count: int
    opportunities: int
    missing_rate: Optional[float] = None
    last_record_date: Optional[str] = None
    registered: bool = False


class HomeworkWarningStudent(BaseModel):
    person_id: int
    name: Optional[str] = None
    missing_count: int
    current_streak: Optional[int] = None
    streak_basis: str = "events"
    streak_subject: Optional[str] = None
    streak_homework_type: Optional[str] = None
    recent_missing: List[HomeworkRecentMissing]
    # 2026-10-24：冲突日（一侧缺交另一侧已交）已按已交处理，此处单列
    conflicts: List[HomeworkConflictBrief] = Field(default_factory=list)
    # C2/#15：近 7/30 天次数、机会数、比例与最近记录日期并列（按批口径；
    # 次数增多可能率在降低，两者都展示防止只看次数误读）。
    recent_7d: Optional[HomeworkWindowStats] = None
    recent_30d: Optional[HomeworkWindowStats] = None


class HomeworkAuxWarningStudent(BaseModel):
    person_id: int
    name: Optional[str] = None
    count: int
    dates: List[str]
    details: List[str] = Field(default_factory=list)


class HomeworkWarningsResponse(BaseModel):
    metadata: Metadata
    basis: str
    min_missing: int
    min_streak: Optional[int] = None
    students: List[HomeworkWarningStudent]
    quality: List[HomeworkAuxWarningStudent] = Field(default_factory=list)
    forgot: List[HomeworkAuxWarningStudent] = Field(default_factory=list)
    # C2/#15：窗口统计口径说明（窗口按批计、以最新批次日期为基准、
    # 无登记与零缺交分开、空周不作全交）。
    window_note: str = ""


class HomeworkWarningDismissRequest(BaseModel):
    mode: Optional[str] = None
    academic_year_id: Optional[int] = None
    class_id: Optional[int] = None
    teaching_class_id: Optional[int] = None
    subject: Optional[str] = None
    person_id: int
    warning_kind: str = "quality"
    dismiss_date: Optional[str] = None


class HomeworkWarningDismissResponse(BaseModel):
    ok: bool = True
    person_id: int
    warning_kind: str
    dismissed_date: str


# ────────────────────────────── 相关性（§4） ──────────────────────────────


class HomeworkCorrelationPair(BaseModel):
    person_id: int
    name: Optional[str] = None
    x: float
    y: float


class HomeworkCorrelationResponse(BaseModel):
    metadata: Metadata
    pairs: List[HomeworkCorrelationPair]
    n: int
    r: Optional[float] = None
    direction: Optional[str] = None
    caveats: List[str]


# ────────────────────────────── 学期（§5） ──────────────────────────────


class HomeworkSemesterEntry(BaseModel):
    id: Optional[int] = None
    name: str
    start_date: str
    end_date: str
    is_current: bool
    mode: str


class HomeworkSemestersResponse(BaseModel):
    academic_year_id: int
    academic_year_name: str
    auto: bool
    semesters: List[HomeworkSemesterEntry]


class HomeworkSemesterRestoreResponse(BaseModel):
    restored: bool
    before: HomeworkSemesterEntry
    after: List[HomeworkSemesterEntry]


class HomeworkSemesterCurrentResponse(BaseModel):
    id: int
    academic_year_id: int
    is_current: bool


class CurrentSemesterResponse(BaseModel):
    id: Optional[int] = None
    academic_year_id: int
    academic_year_name: str
    name: str
    start_date: str
    end_date: str
    mode: str


# ────────────────────────────── 统计排除（ADR-023） ──────────────────────────────


class HomeworkStatsExclusionEntry(BaseModel):
    """名册条目 + 当前排除状态；行存在即排除。"""

    person_id: int
    name: Optional[str] = None
    alias: Optional[str] = None
    excluded: bool


class HomeworkStatsExclusionResponse(BaseModel):
    metadata: Metadata
    data_domain: str
    class_ref_id: int
    entries: List[HomeworkStatsExclusionEntry]


class HomeworkStatsExclusionSetRequest(BaseModel):
    """PUT /homework/stats-exclusion：开关一个学生的统计排除。

    teaching 必须显式 teaching_class_id（并集作用域无法定位单班名册）；
    person 必须在该班当前名册内，杜绝任意 id 写入。
    """

    mode: str
    academic_year_id: Optional[int] = None
    class_id: Optional[int] = None
    teaching_class_id: Optional[int] = None
    person_id: int
    excluded: bool


# ────────────────────────────── E2 / #25 订正批次与逐人题单快照 ──────────────────────────────


class HomeworkCorrectionPreviewRequest(BaseModel):
    teaching_class_id: int
    academic_year_id: Optional[int] = None
    subject: Optional[str] = None
    paper_version_id: int
    correction_mode: str = "personal_loss"
    unit_ids: Optional[List[str]] = None
    identity_ids: Optional[List[int]] = None
    include_zero_loss: bool = False
    content: Optional[str] = None
    assigned_date: str
    due_date: Optional[str] = None
    initial_status: str = "missing"
    expected_revision_counter: Optional[int] = None


class HomeworkCorrectionConfirmRequest(BaseModel):
    token: str


class HomeworkCorrectionItemUpdate(BaseModel):
    unit_id: str
    correction_status: str
    correction_note: Optional[str] = None


class HomeworkCorrectionItemsPatchRequest(BaseModel):
    revision: int
    items: List[HomeworkCorrectionItemUpdate]


class HomeworkCorrectionSyncConfirmRequest(BaseModel):
    token: str
