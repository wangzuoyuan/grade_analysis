/**
 * /api/v1 前端客户端（契约 v2 + P3 导入/分析扩展 + P4 学生管理扩展，2026-09-11）。
 *
 * 事实源：docs/contracts/p1-api.md §1/§3、docs/contracts/p3-imports-analysis.md §1/§2、
 * docs/contracts/p4-students.md §1-§4。
 * 导出清单与类型不得自行偏离契约；修改须先由集成者修订契约再同步本文件。
 * v2 增量：§1.2.1 学生配对、§1.2.2 share-scope（均为追加，不改既有导出）。
 * P3 增量：§1 导入（multipart preview + confirm/revise，替换 P1 骨架语义）、§1.4 考试清单、
 * §2 两域分析端点；P1 骨架的 importsPreview/importsConfirm（恒空清单）无人使用，按 P3 契约删除。
 * P4 增量：§1 学年管理、§2 名册/换届/打印、§3 教学班成员、§4 档案（全部 JSON，无 multipart）。
 *
 * 基础路径沿用既有页面的写法：相对路径 `/api/...`（本地 dev 由 next.config.js
 * rewrites 代理到后端，生产由反代按路径分流），因此这里同样使用相对 `/api/v1`。
 */

/** 工作台模式：班主任（行政班域）或教学（任教学科域）。 */
export type WorkspaceMode = 'homeroom' | 'teaching'

export interface ManagedExam {
  event_id?: number | null
  sources?: string[]
  conflicts?: Array<{person_id: number; name?: string | null; fact_id?: number | null; fields: Record<string, {own: number | null; other: number | null}>}>
  academic_year_id: number; platform_exam_id: number | null
  key: string; exam_name: string; grade: number | null; subject: string | null
  dates: string[]; classes: string[]; kind: 'native' | 'platform' | 'linked'; can_delete: boolean
  student_count: number; score_count: number; average_count: number; quality_count: number
  projected_students: number; source_label: string
}
export interface ExamDeletePreview {
  token: string; expires_at: string; exam: ManagedExam; pending_imports: number
}
export function listManagedExams(mode: WorkspaceMode, q: {academic_year_id?: number; class_id?: number; grade?: number}): Promise<{exams: ManagedExam[]}> {
  return request(withQuery(`/api/v1/${mode}/exams`, { ...q }))
}
export function previewExamDelete(mode: WorkspaceMode, body: {academic_year_id?: number; class_id?: number; exam_key: string}): Promise<ExamDeletePreview> {
  return request(`/api/v1/${mode}/exams/delete-preview`, { method: 'POST', body: JSON.stringify(body) })
}
export function confirmExamDelete(mode: WorkspaceMode, body: {token: string; confirm_name: string}): Promise<{success: boolean; exam: ManagedExam; invalidated_imports: number}> {
  return request(`/api/v1/${mode}/exams/delete-confirm`, { method: 'POST', body: JSON.stringify(body) })
}

/** 数据域（与后端 student_identity.data_domain 对应）。 */
export type DataDomain = 'homeroom' | 'teaching'

/** 成绩来源域：原始录入所在的工作台域。 */
export type SourceDomain = 'homeroom' | 'teaching'

/** 人员标识：域内身份主键（后端为整数，此处宽松以兼容迁移期投影）。 */
export type PersonId = number | string

/** 业务错误（后端统一 JSON {"error": code, "detail"?: ...}）。 */
export class ApiV1Error extends Error {
  /** HTTP 状态码；网络层失败时为 0。 */
  readonly status: number
  /** 业务错误码（workspace_not_configured / invalid_scope_param / resource_out_of_scope / link_version_conflict / …）。 */
  readonly code: string
  /** 后端可选的人类可读中文说明。 */
  readonly detail?: string
  /** 错误响应原文（P3 起携带）：imports/confirm 409 的 conflicts 列表等扩展字段从这里读。 */
  readonly body?: Record<string, unknown>

  constructor(status: number, code: string, detail?: string, body?: Record<string, unknown>) {
    super(detail || code)
    this.name = 'ApiV1Error'
    this.status = status
    this.code = code
    this.detail = detail
    this.body = body
  }
}

export interface PlatformBand { label: string; count: number | null; ratio: number | null }
export interface PlatformMetrics {
  expected_count?: number | null; actual_count?: number | null
  raw_avg?: number | null; grade_avg?: number | null; stddev?: number | null
  stddev_basis?: string; score_sum?: number | null; max_score?: number | null; min_score?: number | null
  chinese_avg?: number | null; math_avg?: number | null; english_avg?: number | null; main_three_avg?: number | null
  paper_type?: string | null; full_score?: number | null
  bands?: PlatformBand[]
}
export interface PlatformExam {
  id: number; exam_name: string; exam_date: string; grade: number; subject: string
  full_score?: number | null; grade_full_score?: number | null; paper_types?: string[]
}
export interface PlatformOverallEntry {
  value: number
  source: string
  method: string
  label?: string
  can_claim_grade?: boolean
  denominator?: number | null
  denominator_type?: 'examinees' | 'classes' | 'official_summary' | string
  class_keys?: string[]
  covered_class_count?: number
  participating_class_count?: number
  total_class_count?: number
  coverage_complete?: boolean
  small_sample?: boolean
  aggregate_label?: string | null
}
export interface PlatformSampleStats {
  valid_count: number
  missing_count?: number
  expected_count?: number | null
  avg: number | null
  median: number | null
  q1: number | null
  q3: number | null
  max: number | null
  min: number | null
  stddev: number | null
  small_sample?: boolean
  quantile_method?: string | null
}
export interface PlatformAggregateRow {
  label?: string | null
  class_kind?: string | null
  coverage?: string[]
  coverage_verified?: boolean
  metrics?: PlatformMetrics
  source?: Record<string, unknown>
}
export interface PlatformCompareGroup {
  class_kind: 'administrative' | 'teaching' | string
  class_kind_label: string
  class_types: string[]
  paper_types: string[]
  class_ids: string[]
  official_count: number
  estimated_count: number
  unavailable_count: number
  total_classes: number
  total_actual_count: number | null
  total_expected_count: number | null
  small_sample_classes: string[]
  coverage_complete: boolean
  has_population_overlap: boolean
  mixed_paper_types: boolean
  overall: Record<'raw' | 'grade', PlatformOverallEntry | null>
  by_class_type: Array<{
    class_type: string
    class_ids: string[]
    total_actual_count: number | null
    overall: Record<'raw' | 'grade', PlatformOverallEntry | null>
  }>
  aggregates: PlatformAggregateRow[]
  warnings: string[]
}
export interface PlatformChange { entity?: string; alias?: string; class_label?: string; file?: string; field?: string; existing?: unknown; incoming?: unknown; message?: string }
export interface PlatformPreview {
  exam_resolution?: ExamResolution
  token: string; scope: Record<string, string | number>
  items: Array<{ filename: string; parsed_ok: boolean; kind: string; row_count: number; message?: string
    class_kind?: 'teaching' | 'administrative'
    classes?: Array<{class_label: string}>; excluded?: Array<{class_label: string; reason: string}>; warnings?: string[] }>
  changes: PlatformChange[]; conflicts: PlatformChange[]; errors: PlatformChange[]
  roster_changes: Array<{action: string; class_kind: string; class_label: string}>
  new_students: Array<{alias: string; name: string}>
  identity_candidates: ImportIdentityCandidate[]
}
export interface PlatformStudent {
  person_id: number; name: string | null; class_label: string | null; score: number | null
  grade_score: number | null; grade_label: string | null; rank: number | null
  xueji_rank: number | null; grade_percentile: number | null; source_domain: string
}
export interface ScoreCoverage {
  scope_kind?: 'exam' | 'metric' | 'multi_exam' | null
  scope_label?: string | null
  unit?: string
  expected_count: number | null
  expected_status: 'confirmed' | 'needs_check'
  expected_note?: string | null
  actual_count: number
  real_zero_count: number
  absent_count: number
  partial_absent_count?: number
  partial_unimported_count?: number
  not_selected_count: number
  unimported_count: number
  stats_excluded_count: number
  invalid_score_count: number
  metric_missing_count: number
  masked_residual_count: number
  distinct_actual_count?: number | null
  excluded_reasons: Record<string, number>
  other_grade_excluded_count: number
  taught_total_count?: number | null
}
export interface PlatformCompare {
  exam: PlatformExam
  metadata: {
    data_revision: number
    mode?: string
    membership_basis?: string
    quantile_method?: string
    quantile_method_label?: string
    cutline_source?: string
    rank_source?: string
  }
  classes: Array<{
    id: string; class_kind: string; class_label: string; class_type: string | null
    teacher_name: string | null; source: string; metrics: PlatformMetrics; raw_avg: number | null; grade_avg: number | null
    actual_count?: number | null; expected_count?: number | null
    paper_type?: string | null; full_score?: number | null; small_sample?: boolean
    sample_stats?: PlatformSampleStats | null
    raw_rank?: number | null; grade_rank?: number | null
    raw_rank_source?: string | null; grade_rank_source?: string | null
    raw_diff?: number | null; grade_diff?: number | null; sample_count: number
    managed_class_id?: number | null
    /** 我教的班级（教学班 label 命中 或 行政班任课教师=当前教师；后端判定，柱状图高亮用）。 */
    is_managed?: boolean
  }>
  overall: Record<'raw' | 'grade', PlatformOverallEntry | null>
  groups?: PlatformCompareGroup[]
  aggregates?: PlatformAggregateRow[]
  warnings: string[]
}
export const platformPreview = (form: FormData): Promise<PlatformPreview> => requestMultipart('/api/v1/teaching/platform/imports/preview', form)
export const platformConfirm = (body: {token: string; exam_choice?: number | string; revise: boolean; accept_roster_changes: boolean; identity_confirmations: Record<string, number>; identity_new_aliases: string[]}): Promise<{exam_id: number; imported: number; revised: number; skipped: number; students_created: number}> => request('/api/v1/teaching/platform/imports/confirm', {method:'POST', body:JSON.stringify(body)})
export const platformExams = (year: number, grade: number, subject: string): Promise<{exams: PlatformExam[]}> => request(withQuery('/api/v1/teaching/platform/exams', {academic_year_id:year,grade,subject}))
export const platformCompare = (id: number): Promise<PlatformCompare> => request(`/api/v1/teaching/platform/exams/${id}/compare`)
export const platformStudents = (id: number, classId?: number): Promise<{students: PlatformStudent[]; coverage?: ScoreCoverage | null}> => request(withQuery(`/api/v1/teaching/platform/exams/${id}/students`, {teaching_class_id:classId}))

/* ------------------------------------------------------------------ */
/* §1.1 配置与范围                                                     */
/* ------------------------------------------------------------------ */

/** 班级关联摘要（HomeroomTeachingLink）。 */
export interface LinkSummary {
  id: number
  admin_class_id: number
  teaching_class_id: number
  academic_year_id: number
  /** 学年名称（如 2025-2026），仅作显示，不作 ID 传递。 */
  academic_year_name: string
  subject: string
  /** active / cancelled / …（契约未穷举，按字符串比较，页面判断 'active'）。 */
  status: string
  version: number
  valid_from: string | null
  valid_to: string | null
  /** 共享类别（契约 §1.2.2；后端可选返回，缺省按默认 roster,current_subject_score 展示）。 */
  share_categories?: string[]
  /** 显式历史授权日期（可早于 valid_from）；null = 不开放关联生效前历史。 */
  share_history_from?: string | null
}

export interface SharedConfig {
  teacher: { id: PersonId; name: string | null }
  homeroom: { configured: boolean; grade: number | null; class_num: number | null }
  teaching: { configured: boolean; subject: string | null }
  /** 服务端解析的最新学年（start_date 最大者）；无学年为 null。前端以此为默认学年，不从日期推导。 */
  current_academic_year: { id: number; name: string } | null
  links: LinkSummary[]
}

/** GET /api/v1/shared/classes：班级目录（契约补丁新增）。 */
export interface ClassesCatalogHomeroom {
  class_id: number
  grade: number
  class_num: number
  label: string
  /** 非空 = 本学年尚无本班，目录延续自更早学年（未换届自动延续）。 */
  carried_from_academic_year_id?: number | null
  carried_from_academic_year_name?: string | null
}

export interface ClassesCatalogTeaching {
  class_id: number
  grade?: number | null
  label: string
  subject: string
  status?: 'active' | 'inactive'
  carried_from_academic_year_id?: number | null
  carried_from_academic_year_name?: string | null
}

export interface TeachingClassManageResponse {
  classes: ClassesCatalogTeaching[]
}

export interface TeachingClassDeletePreview {
  token: string
  expires_at: string
  impact: {
    class_id: number
    label: string
    subject: string
    academic_year_id: number
    academic_year_name: string
    member_count: number
    membership_count: number
    score_count: number
    homework_count: number
    submission_count: number
    exclusion_count: number
    link_count: number
    pair_count: number
    invalidated_operations: number
    closed_sessions: number
    reference_count: number
  }
}

export function previewTeachingClassDelete(classId: number): Promise<TeachingClassDeletePreview> {
  return request<TeachingClassDeletePreview>(`${API_V1_BASE}/teaching/classes/${encodeURIComponent(String(classId))}/delete-preview`, { method: 'POST' })
}

export function confirmTeachingClassDelete(classId: number, req: { token: string; confirm_name: string }): Promise<TeachingClassManageResponse & { success: boolean; impact: TeachingClassDeletePreview['impact'] }> {
  return request<TeachingClassManageResponse & { success: boolean; impact: TeachingClassDeletePreview['impact'] }>(`${API_V1_BASE}/teaching/classes/${encodeURIComponent(String(classId))}/delete-confirm`, {
    method: 'POST', body: JSON.stringify(req),
  })
}

export function listManagedTeachingClasses(academicYearId?: number, subject?: string): Promise<TeachingClassManageResponse> {
  return request<TeachingClassManageResponse>(withQuery(`${API_V1_BASE}/teaching/classes`, {
    academic_year_id: academicYearId,
    subject,
  }))
}

export function createTeachingClass(req: { academic_year_id?: number; label: string; subject?: string }): Promise<TeachingClassManageResponse> {
  return request<TeachingClassManageResponse>(`${API_V1_BASE}/teaching/classes`, {
    method: 'POST', body: JSON.stringify(req),
  })
}

export function updateTeachingClass(classId: number, req: { label?: string; status?: 'active' | 'inactive' }): Promise<TeachingClassManageResponse> {
  return request<TeachingClassManageResponse>(`${API_V1_BASE}/teaching/classes/${encodeURIComponent(String(classId))}`, {
    method: 'PATCH', body: JSON.stringify(req),
  })
}

export interface ClassesCatalog {
  academic_year_id: number
  /** 学年名称（如 2025-2026），仅作显示。 */
  academic_year_name: string
  /** 该学年教师绑定的行政班；未绑定为 null。 */
  homeroom: ClassesCatalogHomeroom | null
  /** 该学年教师任教学科下的全部教学班（含未关联班，如 T8）。 */
  teaching: ClassesCatalogTeaching[]
}

/** GET /api/v1/shared/scope 的查询参数（缺省项由后端按当前时期/绑定解析）。 */
export interface ScopeQuery {
  mode: WorkspaceMode
  academic_year_id?: number
  term_id?: number
  /** homeroom：行政班；缺省为教师绑定的行政班。 */
  class_id?: number
  /** teaching：教学班；缺省表示“全部所教班”（同学年同学科成员并集）。 */
  teaching_class_id?: number
  subject?: string
}

/** GET /api/v1/shared/scope 的响应。空成员范围是合法空态（member_person_ids: []）。 */
export interface ScopeState {
  mode: WorkspaceMode
  data_domain: DataDomain
  subject: string | null
  member_person_ids: PersonId[]
  cohort_size: number
  link_id: number | null
  link_version: number | null
  as_of: string
  /** 未换届自动延续：当前作用域的班级实际延续自更早学年。 */
  carried_from_academic_year_id?: number | null
  carried_from_academic_year_name?: string | null
}

/* ------------------------------------------------------------------ */
/* §1.2 班级关联                                                       */
/* ------------------------------------------------------------------ */

/** 关联两端学生的简要身份（同名同号不自动配对）。 */
export interface StudentBrief {
  person_id: PersonId
  name: string | null
  alias: string | null
}

export interface RosterDiff {
  both: StudentBrief[]
  homeroom_only: StudentBrief[]
  teaching_only: StudentBrief[]
}

export interface LinkPreviewRequest {
  admin_class_id: number
  teaching_class_id: number
  academic_year_id: number
  subject: string
}

export interface LinkPreview {
  token: string
  expires_at: string
  roster_diff: RosterDiff
  warning: string | null
}

export interface LinkConfirm {
  link_id: number
  version: number
  linked_count: number
}

export interface LinkCancelResult {
  success: boolean
  status: string
}

/* ------------------------------------------------------------------ */
/* §1.2.1 学生配对（契约 v2 新增——R6）                                 */
/* ------------------------------------------------------------------ */

/** 既有配对（LinkedStudent）：双域身份均为显式 person_id，绝不按同名/同号推导。 */
export interface LinkPairEntry {
  linked_id: number
  homeroom_person_id: PersonId
  teaching_person_id: PersonId
  homeroom_name: string | null
  teaching_name: string | null
  confirm_basis: string | null
}

export interface LinkStudentsList {
  link_id: number
  pairs: LinkPairEntry[]
}

export interface LinkStudentsRequest {
  /** 一次 1..N 对，整批事务；契约禁止按同名/同号自动配对，只接受显式 person_id 对。 */
  pairs: Array<{ homeroom_person_id: PersonId; teaching_person_id: PersonId }>
  confirm_basis?: string
}

export interface LinkStudentsResult {
  created: number
  skipped: number
  pairs?: LinkPairEntry[]
}

/* ------------------------------------------------------------------ */
/* §1.2.2 共享范围（契约 v2 明确——R3）                                 */
/* ------------------------------------------------------------------ */

/** share_categories 仅识别 roster / current_subject_score / current_subject_homework；省略字段 = 不修改该项。 */
export interface LinkShareScopeRequest {
  share_categories?: string[]
  /** ISO 日期（YYYY-MM-DD）；传 null 表示清除历史授权。 */
  share_history_from?: string | null
}

export interface LinkShareScope {
  link_id: number
  version: number
  share_categories: string[]
  /** 显式历史授权日期（可早于 valid_from）；null = 不开放关联生效前历史。 */
  share_history_from: string | null
}

/* ------------------------------------------------------------------ */
/* §1.3 学生（域隔离读 + 关联投影）                                    */
/* ------------------------------------------------------------------ */

/** 所有 200 数据响应携带的元数据。 */
export interface ResponseMetadata {
  mode: WorkspaceMode
  subject: string | null
  scope: {
    academic_year_id?: number
    term_id?: number
    class_id?: number
    teaching_class_id?: number
    link_id?: number | null
    link_version?: number | null
  }
  cohort_size: number
  data_revision: number | string
}

export interface WorkspaceStudent {
  person_id: PersonId
  name: string | null
  seat_no: string | null
  alias: string | null
  status: string | null
  linked_teaching_class_id?: number | null
}

export interface StudentsQuery {
  academic_year_id?: number
  term_id?: number
  /** homeroom 模式使用。 */
  class_id?: number
  /** teaching 模式使用。 */
  teaching_class_id?: number
}

export interface StudentsResponse {
  metadata: ResponseMetadata
  students: WorkspaceStudent[]
}

export interface ProfileExam {
  exam_name: string
  exam_key?: string | null
  exam_date: string | null
  grade?: number | null
  /** 缺考为 null，不得转 0。 */
  score: number | null
  /** 后端画像条目携带的等级分（E03）；旧来源无等级分时为 null。 */
  grade_score?: number | null
  /** 选科等级（A+–E），绝不反推名次。 */
  grade_label?: string | null
  grade_percentile?: number | null
  xueji_rank?: number | null
  rank?: number | null
  rank_column?: string | null
  rank_fallback_used?: boolean | null
  rank_rule?: string | null
  source_domain: SourceDomain
}

export interface ProfileSubject {
  subject: string
  exams: ProfileExam[]
}

export interface ProfileTotal {
  total_type: string
  exams: ProfileExam[]
}

export interface StudentProfile {
  metadata: ResponseMetadata
  person: { person_id: PersonId; name: string | null; domain: DataDomain }
  subjects: ProfileSubject[]
  /** 仅 homeroom 可见总分；teaching 模式不返回。 */
  totals?: ProfileTotal[]
}

/* ------------------------------------------------------------------ */
/* §1.4 成绩查询                                                       */
/* ------------------------------------------------------------------ */

export interface ScoresQuery {
  mode: WorkspaceMode
  academic_year_id?: number
  exam_name?: string
}

export interface ScoreRow {
  person_id: PersonId
  name: string | null
  subject: string | null
  /** 缺考为 null，不得转 0。 */
  score: number | null
  total_type: string | null
  source_domain: SourceDomain
}

export interface ScoresResponse {
  metadata: ResponseMetadata
  rows: ScoreRow[]
}

/* ------------------------------------------------------------------ */
/* §1.5 导入（P3 契约 docs/contracts/p3-imports-analysis.md §1）        */
/* ------------------------------------------------------------------ */

/** preview 条目中未匹配到既有身份、确认时将新建的学生（契约 §1.1）。 */
export interface ImportPreviewNewStudent {
  name: string
  alias: string | null
}

/**
 * 历史学年 alias 命中的身份候选（契约 p3 §1.1 v2.1，F06）：
 * 历史命中绝不自动接续（无法区分同名新生/学号回收/跨届重号），确认前必须逐别名显式选择；
 * 选「新建学生」的别名不进 identity_confirmations，由后端按新学生建档。
 */
export interface ImportIdentityCandidate {
  /** 触发命中的学号（alias_value）。 */
  alias: string
  name: string
  /** 候选接续的历史身份 person_id。 */
  person_id: PersonId
  academic_year_id: number
  /** 学年名称（如 2024-2025），仅作展示，不作 ID 传递。 */
  academic_year_name: string
  /** 命中依据（如「学号+姓名」），仅作展示。 */
  basis: string
}

/** 文件识别类型（契约 §1.1：学生分数表 / 班级均分表 / 名次段表 / 未识别）。 */
export type ImportPreviewKind = 'student_scores' | 'class_averages' | 'rank_bands' | 'unknown'

/** preview 单文件解析结果；缺考计数等风险信息在 warnings（契约 §1.1）。 */
export interface ImportPreviewItem {
  exam_resolution?: ExamResolution
  filename: string
  kind: ImportPreviewKind
  parsed_ok: boolean
  message?: string
  exam_name: string
  exam_date: string | null
  subject?: string | null
  class_label?: string | null
  row_count: number
  known_students: number
  new_students: ImportPreviewNewStudent[]
  /** 历史学年命中候选（F06）：非空时确认前必须逐别名选择「接续」或「新建」。 */
  identity_candidates?: ImportIdentityCandidate[]
  warnings: string[]
  contradictions?: Array<Record<string, unknown>>
}

/** POST /api/v1/imports/preview（multipart）的响应：零业务写入，仅 import_batch 台账。 */
export interface ImportsPreviewResult {
  token: string
  expires_at: string
  mode: WorkspaceMode
  items: ImportPreviewItem[]
}

/** confirm 409 时随错误体返回的冲突条目（契约 §1.2：person/subject/exam/库内值/新值）。 */
export interface ImportConfirmConflict {
  kind?: 'student_scores' | 'class_averages' | 'rank_bands'
  person: string
  subject: string | null
  exam_name: string
  /** 库内已有分数；缺考为 null。 */
  existing_score: number | null
  /** 本次上传分数；缺考为 null。 */
  new_score: number | null
}

/** POST /api/v1/imports/confirm 的响应（契约 §1.2）。 */
export interface ImportsConfirmResult {
  imported: number
  skipped: number
  revised: number
  exams: Array<{ exam_name: string; exam_date: string | null }>
  students_created: number
  members_synced: number
}

/* ------------------------------------------------------------------ */
/* §1.4 考试清单 + §2 分析（P3 契约）                                  */
/* ------------------------------------------------------------------ */

/** 已导入考试摘要（GET /shared/exams，按考试日期降序）。 */
export interface ExamSummary {
  exam_key?: string
  exam_name: string
  exam_date: string | null
  row_count: number
  /** homeroom 为本班出现的学科并集；teaching 恒仅任教学科。 */
  subjects: string[]
}

/** 分析端点的作用域查询参数（从 useWorkspace 的 filter 映射，后端解析，空范围不退化）。 */
export interface AnalysisScopeQuery {
  academic_year_id?: number
  term_id?: number
  /** homeroom 使用。 */
  class_id?: number
  /** teaching 使用；缺省表示全部所教班并集。 */
  teaching_class_id?: number
}

/** 班主任单科统计（契约 §2.1 stats.subjects）。 */
export interface HomeroomSubjectStat {
  subject: string
  avg: number | null
  max: number | null
  min: number | null
  median?: number | null
  q1?: number | null
  q3?: number | null
  stddev?: number | null
  full_score?: number | null
  quantile_method?: string | null
  valid_count: number
  missing_count: number
  score_basis: string
  grade_score_avg?: number | null
  grade_score_valid_count?: number
  percentile_avg?: number | null
  percentile_valid_count?: number
  /** valid_count < 5 时后端标注（契约 §2.3）；前端同时按 valid_count 本地兜底。 */
  small_sample?: boolean
  coverage?: ScoreCoverage | null
}

export interface HomeroomTotalStat {
  total_type: string
  avg: number | null
  max: number | null
  min: number | null
  median?: number | null
  q1?: number | null
  q3?: number | null
  stddev?: number | null
  full_score?: number | null
  quantile_method?: string | null
  valid_count: number
  rank_min?: number | null
  rank_max?: number | null
  rank_count?: number
  rank_rule?: string | null
  small_sample?: boolean
  coverage?: ScoreCoverage | null
}

export interface WeeklyFocusStudent {
  student_id: string
  name: string
  score: number
  reasons: string[]
}

export interface HomeroomWeeklyFocusResponse {
  metadata: ResponseMetadata
  class_id: number
  week: { start: string; end: string }
  students: WeeklyFocusStudent[]
  total_count: number
  note: string
}

/** GET /api/v1/homeroom/analysis/exams/{exam_name}/stats 的响应。 */
export interface HomeroomStatsResponse {
  metadata: ResponseMetadata
  grade?: number | null
  subjects: HomeroomSubjectStat[]
  totals: HomeroomTotalStat[]
  cohort_size: number
  small_sample?: boolean
  coverage?: ScoreCoverage | null
}

/** 班级均分行（2026-10-19 表头按学校导出重制）：totals 为口径→指标包
 * （均分/及格率/高分率/低分率/标准差；旧数据仅 均分 键，无数据口径为 null）；
 * total_ranks 为班型内排名（平行班/实验班各自 1..n）。 */
export interface HomeroomClassAverageTotalEntry {
  均分?: number | null
  及格率?: number | null
  高分率?: number | null
  低分率?: number | null
  标准差?: number | null
}

export interface HomeroomClassAverageRow {
  class_type: string | null
  class_num: number
  teacher_name: string | null
  subjects: Record<string, number | null>
  totals: Record<string, HomeroomClassAverageTotalEntry | null>
  total_ranks: Record<string, number | null>
  official_total_ranks?: Record<string, number | null>
  official_class_ranks?: Record<string, number | null>
  subject_counts?: Record<string, number | null>
  total_counts?: Record<string, number | null>
  paper_type?: string | null
}

export interface HomeroomClassAveragesResponse {
  metadata: ResponseMetadata
  exam_name: string
  grade: number
  subjects: string[]
  total_types: string[]
  class_types?: string[]
  full_scores?: Record<string, number | null>
  source_metadata?: {
    data_source?: string
    class_kind?: string
    has_headcounts?: boolean
    has_official_ranks?: boolean
    denominator_note?: string
    rank_sources?: Record<string, string>
    cutline_source?: string
  }
  /** 当前班主任绑定行政班班号（班级对比页高亮本班；无绑定班为 null） */
  current_class_num?: number | null
  rows: HomeroomClassAverageRow[]
}

/** 名次段分布（2026-10-19）：读导入的名次段表（3+3总分/主三门两口径）。
 *  bands 为 {label, lo, hi, count}；无导入时 classes 为空数组。 */
export interface HomeroomRankBandItem {
  label: string
  lo: number | null
  hi: number | null
  count: number
}

export interface HomeroomRankBandClass {
  class_num: number
  teacher_name: string | null
  total: number
  bands: HomeroomRankBandItem[]
}

export interface HomeroomRankBandsResponse {
  metadata: ResponseMetadata
  exam_name: string
  grade: number | null
  total_type: string | null
  available_total_types: string[]
  current_class_num: number | null
  classes: HomeroomRankBandClass[]
  grade_bands: HomeroomRankBandItem[]
  source_label?: string
  cutline_source?: string
  population_scope?: string
}

/** 班主任学生行（契约 §2.1）；scores/totals 值缺考为 null，绝不转 0。
 *  2026-10-19 扩展：grade_scores 选科等级分、percentiles 百分位（学科+总分）、
 *  ranks 各总分口径名次（2026-10-24 起按学籍代码选列）、xueji 学籍代码、class_num 行政班号。 */
export interface HomeroomStudentRow {
  person_id: PersonId
  name: string | null
  alias: string | null
  xueji?: number | null
  class_num?: number | null
  scores: Record<string, number | null>
  grade_scores?: Record<string, number | null>
  percentiles?: Record<string, number | null>
  totals: Record<string, number | null>
  ranks?: Record<string, number | null>
  statuses?: Record<string, string>
}

/** GET /api/v1/homeroom/analysis/exams/{exam_name}/students 的响应。 */
export interface HomeroomStudentsResponse {
  metadata: ResponseMetadata
  students: HomeroomStudentRow[]
  coverage?: ScoreCoverage | null
}

export interface HomeroomFocusStudent {
  person_id: PersonId
  name: string | null
  alias: string | null
  total_score: number | null
  xueji_rank: number | null
  issues: string[]
  weak_subjects: string[]
  previous_rank: number | null
  rank_change: number | null
  rank_range: number | null
  exam_count: number
  /** 进退步与极差实际取值的名次列（xueji_rank / grade_rank）；比较前锁定同一列 */
  rank_column?: string | null
  /** 锁定的不是默认优先列时的说明，如「按年级排名列比较」 */
  rank_note?: string | null
}

export interface HomeroomFocusResponse {
  metadata: ResponseMetadata
  exam_name: string
  total_type: string
  basis: string
  /** A5 / #7：事实规则版本（与 calc_version 分开：口径形状不变，规则变则版本变） */
  rules_version?: string
  config: {
    high_score_max: number
    critical_min: number
    critical_max: number
    weak_min: number
    subject_weakness_diff: number
    progress_rank_threshold: number
    volatility_rank_threshold: number
    /** 判「波动」所需的相邻变化幅度（名次）：极差只描述跨度，须有方向反转 */
    volatility_min_swing?: number
    /** 稳定优秀所需的有效名次点数 */
    stable_min_points?: number
    /** 严重偏科所需的同科连续场数 */
    imbalance_min_consecutive?: number
  }
  students: HomeroomFocusStudent[]
  coverage?: ScoreCoverage | null
}

export interface HomeroomRankMetric {
  value: string
  label: string
  kind: 'subject_percentile' | 'subject_grade_score' | 'total_rank'
}

export interface HomeroomRankMetricsResponse {
  metadata: ResponseMetadata
  grade: number
  metrics: HomeroomRankMetric[]
}

export interface HomeroomRankFrequencyExamValue {
  exam_key: string
  exam_name: string
  exam_date: string | null
  value: number | null
  score: number | null
  bin_key: string | null
  source_column?: string | null
  status: 'valid' | 'absent' | 'missing_metric' | 'not_in_exam'
}

export interface HomeroomRankFrequencyResponse {
  metadata: ResponseMetadata
  metric: string
  metric_label: string
  metric_kind: string
  exams: Array<{ exam_name: string; exam_date: string | null }>
  bins: Array<{ key: string; label: string; separator_after: boolean }>
  students: Array<{
    person_id: PersonId
    name: string | null
    alias: string | null
    counts: Record<string, number>
    total_count: number
    absent_count?: number
    missing_metric_count?: number
    selected_exam_count?: number
    first_value?: number | null
    last_value?: number | null
    first_last_delta?: number | null
    exam_values?: HomeroomRankFrequencyExamValue[]
  }>
  uncounted_students?: HomeroomRankFrequencyResponse['students']
  metric_note: string
  coverage?: ScoreCoverage | null
}

export interface HomeroomRankRangeResponse {
  metadata: ResponseMetadata
  exam_name: string
  metric: string
  metric_label: string
  metric_kind: string
  rank_min: number
  rank_max: number
  students: Array<{
    person_id: PersonId
    name: string | null
    alias: string | null
    score: number | null
    class_rank: number | null
    year_rank: number | null
    // 筛选依据值，单位随 metric_kind：total_rank=名次、
    // subject_percentile=年级前%（0–100 一位小数）、subject_grade_score=等级分。
    metric_value?: number | null
  }>
  metric_note: string
  coverage?: ScoreCoverage | null
}

export interface HomeroomRankDistributionResponse {
  metadata: ResponseMetadata
  exam_name: string
  grade: number
  bins: Array<{ key: string; label: string }>
  series: Array<{
    total_type: string
    counts: Record<string, number>
    students_by_bin?: Record<string, PersonId[]>
  }>
  metric_note: string
  coverage_by_total?: Record<string, ScoreCoverage> | null
}

/** 段位查询（契约 §2.1 bands）：metric=score 时须带 subject（学科名）。 */
export interface HomeroomBandsQuery extends AnalysisScopeQuery {
  exam_name: string
  metric: 'score' | 'total'
  subject?: string
}

/** 单个段位；students 为该段位 person_id 清单。
 *  names 为段内学生姓名（按名次升序、与 students 一一对应）。
 *  Issue #9：新增 kind/rank_min/rank_max/cumulative/cumulative_pct 支持完整区间与累计。 */
export interface HomeroomBand {
  label: string
  count: number
  students: PersonId[]
  names?: string[]
  kind?: string | null
  rank_min?: number | null
  rank_max?: number | null
  cumulative?: number | null
  cumulative_pct?: number | null
}

/** GET /api/v1/homeroom/analysis/bands 的响应。 */
export interface HomeroomBandsResponse {
  bands: HomeroomBand[]
  complete_bands?: HomeroomBand[]
  other_ranked?: HomeroomBand | null
  unranked?: HomeroomBand | null
  total_type?: string | null
  denominator?: number | null
  cohort_size?: number | null
  coverage?: ScoreCoverage | null
}

export interface PairedCompareStudent {
  person_id: PersonId
  name: string | null
  alias: string | null
  value_a: number
  value_b: number
  delta: number
  improvement_delta: number
  direction: 'improved' | 'unchanged' | 'declined'
  group_rank_a: number
  group_rank_b: number
  group_rank_change: number
  tier: 'high' | 'mid' | 'low' | 'all'
}

export interface PairedCompareGroupSummary {
  tier: string
  label: string
  count: number
  median_a: number | null
  median_b: number | null
  median_delta: number | null
  improved_count: number
  unchanged_count: number
  declined_count: number
}

export interface PairedCompareResponse {
  metadata: ResponseMetadata
  exam_a: string
  exam_b: string
  metric: string
  metric_label: string
  metric_kind: string
  higher_is_better: boolean
  unit: string
  paired_count: number
  excluded_count: number
  only_a_count: number
  only_b_count: number
  both_missing_count: number
  column_mismatch_count?: number
  small_sample: boolean
  small_sample_note: string | null
  median_a: number | null
  median_b: number | null
  median_delta: number | null
  improved_count: number
  unchanged_count: number
  declined_count: number
  rank_swap_count: number
  rank_swap_note: string
  groups: PairedCompareGroupSummary[]
  students: PairedCompareStudent[]
  rank_swaps: PairedCompareStudent[]
  summary_note: string
}

/** 趋势单场数据点（契约 §2.1 trends；E03 等级分可选）。 */
export interface HomeroomTrendPoint {
  exam_name: string
  exam_date: string | null
  score: number | null
  grade_score?: number | null
  rank: number | null
  rank_basis: 'school' | 'grade_percentile' | null
  /** 来源 grade_percentile 的百分数（0–100），单科与总分统一下发（2026-10-25
   *  契约 v2.9）；雷达图「总分」轴定位用，缺失为 null 不推算。旧后端无此字段。 */
  percentile?: number | null
}

/** 一个学年的分段（结构上防止跨年连算，E03）。 */
export interface HomeroomTrendYear {
  academic_year_id: number
  academic_year_name: string
  subjects: Record<string, HomeroomTrendPoint[]>
  totals: Record<string, HomeroomTrendPoint[]>
}

/** GET /api/v1/homeroom/analysis/trends?person_id= 的响应（无 metadata，按学年分组）。 */
export interface HomeroomTrendsResponse {
  person_id: PersonId
  name: string | null
  years: HomeroomTrendYear[]
}

/** GET /api/v1/teaching/analysis/exams/{exam_name}/stats 的响应（契约 §2.2，单科）。 */
export interface TeachingStatsResponse {
  metadata: ResponseMetadata
  subject: string
  grade?: number | null
  avg: number | null
  max: number | null
  min: number | null
  median?: number | null
  q1?: number | null
  q3?: number | null
  stddev?: number | null
  full_score?: number | null
  quantile_method?: string | null
  valid_count: number
  missing_count: number
  /** 名次范围（本教学班内，min-rank）；不可计算时为 null（契约 §2.3 不编造）。 */
  rank_min: number | null
  rank_max: number | null
  rank_denominator?: number
  rank_rule?: string | null
  population_key?: string | null
  applicable_class_ids?: number[]
  population_label?: string | null
  grade_score_avg?: number | null
  grade_score_valid_count?: number
  percentile_avg?: number | null
  percentile_valid_count?: number
  score_basis: 'raw' | 'grade'
  cohort_size: number
  small_sample?: boolean
  coverage?: ScoreCoverage | null
}

/** 教学学生行（契约 §2.2）；rank 为当前所选管理班范围名次，score 缺考为 null。 */
export interface TeachingStudentRow {
  person_id: PersonId
  name: string | null
  class_label: string | null
  score: number | null
  grade_score?: number | null
  grade_label?: string | null
  xueji_rank?: number | null
  grade_percentile?: number | null
  /** 当前所选管理班范围的 min-rank，缺考无名次。 */
  rank: number | null
  source_domain: SourceDomain
}

/** GET /api/v1/teaching/analysis/exams/{exam_name}/students 的响应。 */
export interface TeachingStudentsResponse {
  metadata: ResponseMetadata
  grade?: number | null
  population_key?: string | null
  applicable_class_ids?: number[]
  population_label?: string | null
  rank_denominator?: number
  rank_rule?: string | null
  students: TeachingStudentRow[]
  coverage?: ScoreCoverage | null
}

/** 班级对比条目（契约 §2.2：本班样本均分恒标 estimated，绝不冒充官方口径）。 */
export interface TeachingClassCompareItem {
  teaching_class_id: number
  class_label: string
  member_count: number
  expected_count?: number | null
  missing_count?: number
  subject_avg: number | null
  median?: number | null
  q1?: number | null
  q3?: number | null
  max?: number | null
  min?: number | null
  stddev?: number | null
  small_sample?: boolean
  full_score?: number | null
  quantile_method?: string | null
  score_basis: 'raw' | 'grade'
  source: 'estimated'
}

/** GET /api/v1/teaching/analysis/class-compare 的响应。 */
export interface TeachingClassCompareResponse {
  classes: TeachingClassCompareItem[]
  /** 任一班有效样本 <5 时后端标注（契约 §2.3）。 */
  small_sample?: boolean
  has_population_overlap?: boolean
  sample_summary?: (PlatformOverallEntry & {
    total_expected_count?: number | null
    median?: number | null
    q1?: number | null
    q3?: number | null
    quantile_method?: string | null
    quantile_method_label?: string | null
  }) | null
  warnings?: string[]
}

/** 单个分数段（左闭右开，90 入顶段；顶段 high=null 表示 [low,+∞)）。 */
export interface TeachingScoreBand {
  low: number
  high: number | null
  count: number
  /** 自高分段向下累计人数。 */
  cumulative: number
  /** 累计比例（%）；valid_count=0 时为 null（不编造）。 */
  cumulative_pct: number | null
  /** 本段学生 person_id 清单（Issue #9：支持区间点击筛人）。 */
  students?: PersonId[]
}

/** 分数段分析的班级列；merged 合并列 teaching_class_id=null。stddev 为总体标准差 σ。 */
export interface TeachingScoreBandClass {
  teaching_class_id: number | null
  class_label: string
  valid_count: number
  missing_count: number
  max: number | null
  min: number | null
  avg: number | null
  median?: number | null
  q1?: number | null
  q3?: number | null
  stddev: number | null
  quantile_method?: string | null
  bands: TeachingScoreBand[]
  coverage?: ScoreCoverage | null
}

/** GET /api/v1/teaching/analysis/exams/{exam_name}/score-bands 的响应（本班口径）。 */
export interface TeachingScoreBandsResponse {
  metadata: ResponseMetadata
  subject: string
  band_width: number
  full_score?: number | null
  band_ceiling?: number
  score_basis: 'raw' | 'grade'
  classes: TeachingScoreBandClass[]
  merged: TeachingScoreBandClass
  small_sample?: boolean
  coverage?: ScoreCoverage | null
}

/* ------------------------------------------------------------------ */
/* 请求基础设施                                                        */
/* ------------------------------------------------------------------ */

const API_V1_BASE = '/api/v1'

export type QueryValue = string | number | boolean | undefined | null

export function withQuery(path: string, query: Record<string, QueryValue>): string {
  const params = new URLSearchParams()
  for (const [key, value] of Object.entries(query)) {
    if (value !== undefined && value !== null && value !== '') params.set(key, String(value))
  }
  const qs = params.toString()
  return qs ? `${path}?${qs}` : path
}

/** 401 全局通知（2026-11-09 P2 修复）：请求层遇 401 派发全局事件，AuthGate
 * 监听后重查登录状态并切回登录屏（保持当前 URL，登录后原地恢复）。
 * 60 秒节流：会话过期时在开页面会同时打出大量 401，事件风暴没有意义。 */
const AUTH_EXPIRED_EVENT = 'dsh:auth-expired'
const AUTH_EXPIRED_THROTTLE_MS = 60_000
let lastAuthExpiredAt = 0

function notifyAuthExpiredIf401(status: number): void {
  if (status !== 401 || typeof window === 'undefined') return
  const now = Date.now()
  if (now - lastAuthExpiredAt < AUTH_EXPIRED_THROTTLE_MS) return
  lastAuthExpiredAt = now
  window.dispatchEvent(new CustomEvent(AUTH_EXPIRED_EVENT))
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response
  try {
    res = await fetch(path, {
      ...init,
      headers: {
        Accept: 'application/json',
        ...(init?.body != null ? { 'Content-Type': 'application/json' } : {}),
        ...init?.headers,
      },
    })
  } catch {
    throw new ApiV1Error(0, 'network_error', '网络请求失败，请检查连接后重试')
  }
  if (!res.ok) {
    notifyAuthExpiredIf401(res.status)
    const body = (await res.json().catch(() => null)) as Record<string, unknown> | null
    throw new ApiV1Error(
      res.status,
      typeof body?.error === 'string' ? body.error : `http_${res.status}`,
      typeof body?.detail === 'string' ? body.detail : undefined,
      body ?? undefined,
    )
  }
  return (await res.json()) as T
}

/**
 * multipart 请求（imports/preview 专用）：不手工设 Content-Type，
 * boundary 必须由浏览器随 FormData 自动生成。
 */
async function requestMultipart<T>(path: string, form: FormData): Promise<T> {
  let res: Response
  try {
    res = await fetch(path, { method: 'POST', headers: { Accept: 'application/json' }, body: form })
  } catch {
    throw new ApiV1Error(0, 'network_error', '网络请求失败，请检查连接后重试')
  }
  if (!res.ok) {
    notifyAuthExpiredIf401(res.status)
    const body = (await res.json().catch(() => null)) as Record<string, unknown> | null
    throw new ApiV1Error(
      res.status,
      typeof body?.error === 'string' ? body.error : `http_${res.status}`,
      typeof body?.detail === 'string' ? body.detail : undefined,
      body ?? undefined,
    )
  }
  return (await res.json()) as T
}

/* ------------------------------------------------------------------ */
/* §3 冻结导出的函数                                                   */
/* ------------------------------------------------------------------ */

/** GET /api/v1/shared/config */
export function fetchSharedConfig(): Promise<SharedConfig> {
  return request<SharedConfig>(`${API_V1_BASE}/shared/config`)
}

/** GET /api/v1/shared/classes?academic_year_id=（班级目录：行政班绑定 + 任教学科全部教学班） */
export function fetchClasses(academicYearId: number): Promise<ClassesCatalog> {
  return request<ClassesCatalog>(
    withQuery(`${API_V1_BASE}/shared/classes`, { academic_year_id: academicYearId }),
  )
}

/** GET /api/v1/shared/scope */
export function fetchScope(q: ScopeQuery): Promise<ScopeState> {
  return request<ScopeState>(withQuery(`${API_V1_BASE}/shared/scope`, { ...q }))
}

/** GET /api/v1/shared/links?academic_year_id= */
export function listLinks(academicYearId?: number): Promise<{ links: LinkSummary[] }> {
  return request<{ links: LinkSummary[] }>(
    withQuery(`${API_V1_BASE}/shared/links`, { academic_year_id: academicYearId }),
  )
}

/** POST /api/v1/shared/links/preview（无任何写入） */
export function previewLink(req: LinkPreviewRequest): Promise<LinkPreview> {
  return request<LinkPreview>(`${API_V1_BASE}/shared/links/preview`, {
    method: 'POST',
    body: JSON.stringify(req),
  })
}

/** POST /api/v1/shared/links/confirm（token 过期/范围或版本变化 → link_version_conflict 409） */
export function confirmLink(token: string): Promise<LinkConfirm> {
  return request<LinkConfirm>(`${API_V1_BASE}/shared/links/confirm`, {
    method: 'POST',
    body: JSON.stringify({ token }),
  })
}

/** POST /api/v1/shared/links/{link_id}/cancel（取消即时生效，域内原生数据保留） */
export function cancelLink(id: number): Promise<LinkCancelResult> {
  return request<LinkCancelResult>(`${API_V1_BASE}/shared/links/${encodeURIComponent(id)}/cancel`, {
    method: 'POST',
  })
}

/** GET /api/v1/shared/links/{link_id}/students（契约 §1.2.1，v2） */
export function listLinkStudents(linkId: number): Promise<LinkStudentsList> {
  return request<LinkStudentsList>(`${API_V1_BASE}/shared/links/${encodeURIComponent(linkId)}/students`)
}

/** POST /api/v1/shared/links/{link_id}/students（整批事务；同名/同号绝不自动配对，只接受显式 person_id 对） */
export function createLinkStudents(linkId: number, req: LinkStudentsRequest): Promise<LinkStudentsResult> {
  return request<LinkStudentsResult>(`${API_V1_BASE}/shared/links/${encodeURIComponent(linkId)}/students`, {
    method: 'POST',
    body: JSON.stringify(req),
  })
}

/** DELETE /api/v1/shared/links/{link_id}/students/{linked_id}（撤销配对后即时停止该生跨域共享） */
export function deleteLinkStudent(linkId: number, linkedId: number): Promise<{ success: boolean }> {
  return request<{ success: boolean }>(
    `${API_V1_BASE}/shared/links/${encodeURIComponent(linkId)}/students/${encodeURIComponent(linkedId)}`,
    { method: 'DELETE' },
  )
}

/** POST /api/v1/shared/links/{link_id}/share-scope（契约 §1.2.2：仅 active link 可改；收紧即时生效） */
export function updateLinkShareScope(linkId: number, req: LinkShareScopeRequest): Promise<LinkShareScope> {
  return request<LinkShareScope>(`${API_V1_BASE}/shared/links/${encodeURIComponent(linkId)}/share-scope`, {
    method: 'POST',
    body: JSON.stringify(req),
  })
}

/** GET /api/v1/{mode}/students */
export function fetchStudents(mode: WorkspaceMode, q: StudentsQuery = {}): Promise<StudentsResponse> {
  return request<StudentsResponse>(withQuery(`${API_V1_BASE}/${mode}/students`, { ...q }))
}

/** 画像作用域查询（与检索一致：班级/学年由后端解析，越界 → 404）。 */
export interface StudentProfileQuery {
  academic_year_id?: number
  term_id?: number
  class_id?: number
  teaching_class_id?: number
}

/** GET /api/v1/{mode}/students/{person_id}（越界 → resource_out_of_scope 404） */
export function fetchStudent(
  mode: WorkspaceMode,
  personId: PersonId,
  q: StudentProfileQuery = {},
): Promise<StudentProfile> {
  return request<StudentProfile>(
    withQuery(`${API_V1_BASE}/${mode}/students/${encodeURIComponent(String(personId))}`, { ...q }),
  )
}

/** GET /api/v1/scores（teaching 模式仅任教学科，不含 total_type 行） */
export function fetchScores(q: ScoresQuery): Promise<ScoresResponse> {
  return request<ScoresResponse>(withQuery(`${API_V1_BASE}/scores`, { ...q }))
}

/* ------------------------------------------------------------------ */
/* P3 冻结导出的函数（契约 p3-imports-analysis.md §1/§2）              */
/* ------------------------------------------------------------------ */

/**
 * POST /api/v1/imports/preview（multipart/form-data，契约 p3 §1.1）。
 * 零业务写入；form 字段 mode/files(/academic_year_id/class_id/teaching_class_id…) 由页面组装。
 */
export function importsPreviewMultipart(form: FormData): Promise<ImportsPreviewResult> {
  return requestMultipart<ImportsPreviewResult>(`${API_V1_BASE}/imports/preview`, form)
}

/**
 * POST /api/v1/imports/confirm（契约 p3 §1.2）。
 * revise=false 遇不同值整批 409 + conflicts 零写入；revise=true 覆写并 data_revision+1。
 * identityConfirmations（F06）：alias_value → 接续的历史 person_id 显式确认映射；
 * 选「新建学生」的别名不进 map，由后端按新学生建档；存在历史命中未确认 → 409 + 候选清单。
 */
export function importsConfirmP3(
  token: string,
  revise = false,
  identityConfirmations?: Record<string, number>,
  identityNewAliases?: string[],
  examChoices?: Record<string, number | string>,
): Promise<ImportsConfirmResult> {
  return request<ImportsConfirmResult>(`${API_V1_BASE}/imports/confirm`, {
    method: 'POST',
    body: JSON.stringify({
      token,
      exam_choices: examChoices,
      revise,
      ...(identityConfirmations != null ? { identity_confirmations: identityConfirmations } : {}),
      ...(identityNewAliases != null && identityNewAliases.length > 0
        ? { identity_new_aliases: identityNewAliases }
        : {}),
    }),
  })
}

/**
 * 从 importsConfirmP3 的 409 错误读冲突列表（契约 §1.2）。
 * 形状不符/无条目返回 null，由页面回退到通用错误文案，不阻塞提示。
 */
export function readImportConflicts(err: unknown): ImportConfirmConflict[] | null {
  if (!(err instanceof ApiV1Error) || err.body == null) return null
  const raw: unknown = err.body.conflicts
  if (!Array.isArray(raw)) return null
  const list: ImportConfirmConflict[] = []
  for (const item of raw) {
    if (typeof item !== 'object' || item === null) continue
    const o = item as Record<string, unknown>
    if (typeof o.person !== 'string' || typeof o.exam_name !== 'string') continue
    list.push({
      kind:
        o.kind === 'class_averages'
          ? 'class_averages'
          : o.kind === 'rank_bands'
            ? 'rank_bands'
            : 'student_scores',
      person: o.person,
      subject: typeof o.subject === 'string' ? o.subject : null,
      exam_name: o.exam_name,
      existing_score: typeof o.existing_score === 'number' ? o.existing_score : null,
      new_score: typeof o.new_score === 'number' ? o.new_score : null,
    })
  }
  return list.length > 0 ? list : null
}

/**
 * 从 imports/confirm 的 409 错误体宽容读取身份候选清单（契约 §1.2 v2.1，F06：
 * 存在历史 alias 命中未确认 → 409 + candidates，零写入）。形状不符/无条目返回 null，
 * 由页面回退到通用错误文案；readImportConflicts 同款宽容模式。
 */
export function readImportIdentityCandidates(err: unknown): ImportIdentityCandidate[] | null {
  if (!(err instanceof ApiV1Error) || err.body == null) return null
  const raw: unknown = err.body.candidates
  if (!Array.isArray(raw)) return null
  const list: ImportIdentityCandidate[] = []
  for (const item of raw) {
    if (typeof item !== 'object' || item === null) continue
    const o = item as Record<string, unknown>
    if (typeof o.alias !== 'string' || o.alias === '') continue
    // 无 person_id 的候选无法作为接续选项（0/空串绝不能当 ID 提交），整条跳过
    if (typeof o.person_id !== 'number' && !(typeof o.person_id === 'string' && o.person_id !== '')) {
      continue
    }
    list.push({
      alias: o.alias,
      name: typeof o.name === 'string' ? o.name : '',
      person_id: o.person_id,
      academic_year_id: typeof o.academic_year_id === 'number' ? o.academic_year_id : 0,
      academic_year_name: typeof o.academic_year_name === 'string' ? o.academic_year_name : '',
      basis: typeof o.basis === 'string' ? o.basis : '',
    })
  }
  return list.length > 0 ? list : null
}

/** GET /api/v1/shared/exams（契约 p3 §1.4：该域该学年当前班级范围已导入考试，日期降序） */
export function listExams(
  mode: WorkspaceMode,
  q: AnalysisScopeQuery = {},
): Promise<{ exams: ExamSummary[] }> {
  return request<{ exams: ExamSummary[] }>(withQuery(`${API_V1_BASE}/shared/exams`, { mode, ...q }))
}

/** GET /api/v1/homeroom/analysis/exams/{exam_name}/stats（契约 p3 §2.1） */
export function fetchHomeroomStats(
  examName: string,
  q: AnalysisScopeQuery = {},
): Promise<HomeroomStatsResponse> {
  return request<HomeroomStatsResponse>(
    withQuery(`${API_V1_BASE}/homeroom/analysis/exams/${encodeURIComponent(examName)}/stats`, { ...q }),
  )
}

export function fetchHomeroomClassAverages(
  examName: string,
  q: AnalysisScopeQuery = {},
): Promise<HomeroomClassAveragesResponse> {
  return request<HomeroomClassAveragesResponse>(
    withQuery(
      `${API_V1_BASE}/homeroom/analysis/exams/${encodeURIComponent(examName)}/class-averages`,
      { ...q },
    ),
  )
}

/** GET /api/v1/homeroom/analysis/exams/{exam_name}/rank-bands（2026-10-19）：
 *  段位分布读导入的名次段表；total_type 缺省取第一个可用口径。 */
export function fetchHomeroomRankBands(
  examName: string,
  q: AnalysisScopeQuery = {},
  totalType?: string | null,
): Promise<HomeroomRankBandsResponse> {
  return request<HomeroomRankBandsResponse>(
    withQuery(
      `${API_V1_BASE}/homeroom/analysis/exams/${encodeURIComponent(examName)}/rank-bands`,
      { ...q, ...(totalType ? { total_type: totalType } : {}) },
    ),
  )
}

/** GET /api/v1/homeroom/analysis/exams/{exam_name}/students（契约 p3 §2.1） */
export function fetchHomeroomStudents(
  examName: string,
  q: AnalysisScopeQuery = {},
): Promise<HomeroomStudentsResponse> {
  return request<HomeroomStudentsResponse>(
    withQuery(`${API_V1_BASE}/homeroom/analysis/exams/${encodeURIComponent(examName)}/students`, { ...q }),
  )
}

export function fetchHomeroomFocus(
  examName: string,
  q: AnalysisScopeQuery = {},
): Promise<HomeroomFocusResponse> {
  return request<HomeroomFocusResponse>(
    withQuery(`${API_V1_BASE}/homeroom/analysis/exams/${encodeURIComponent(examName)}/focus`, { ...q }),
  )
}

/** GET /api/v1/homeroom/analysis/weekly-focus 班主任本周关注：连续缺交、本周激增、最近考试临界/偏科、谈话待办。 */
export function fetchHomeroomWeeklyFocus(
  q: AnalysisScopeQuery = {},
): Promise<HomeroomWeeklyFocusResponse> {
  return request<HomeroomWeeklyFocusResponse>(
    withQuery(`${API_V1_BASE}/homeroom/analysis/weekly-focus`, { ...q }),
  )
}

export function fetchHomeroomRankMetrics(
  mode: 'frequency' | 'range',
  q: AnalysisScopeQuery = {},
): Promise<HomeroomRankMetricsResponse> {
  return request<HomeroomRankMetricsResponse>(
    withQuery(`${API_V1_BASE}/homeroom/analysis/rank-metrics`, { mode, ...q }),
  )
}

export function fetchHomeroomRankFrequency(
  metric: string,
  examNames: string[],
  q: AnalysisScopeQuery = {},
): Promise<HomeroomRankFrequencyResponse> {
  return request<HomeroomRankFrequencyResponse>(
    withQuery(`${API_V1_BASE}/homeroom/analysis/rank-frequency`, {
      metric,
      exam_names: examNames.join(','),
      ...q,
    }),
  )
}

export function fetchHomeroomRankRange(
  examName: string,
  metric: string,
  rankMin: number,
  rankMax: number,
  q: AnalysisScopeQuery = {},
): Promise<HomeroomRankRangeResponse> {
  return request<HomeroomRankRangeResponse>(
    withQuery(
      `${API_V1_BASE}/homeroom/analysis/exams/${encodeURIComponent(examName)}/rank-range`,
      { metric, rank_min: rankMin, rank_max: rankMax, ...q },
    ),
  )
}

export function fetchHomeroomRankDistribution(
  examName: string,
  q: AnalysisScopeQuery = {},
): Promise<HomeroomRankDistributionResponse> {
  return request<HomeroomRankDistributionResponse>(
    withQuery(
      `${API_V1_BASE}/homeroom/analysis/exams/${encodeURIComponent(examName)}/rank-distribution`,
      { ...q },
    ),
  )
}

/** GET /api/v1/homeroom/analysis/bands（契约 p3 §2.1；阈值读既有 AnalysisConfig 口径） */
export function fetchHomeroomBands(q: HomeroomBandsQuery): Promise<HomeroomBandsResponse> {
  return request<HomeroomBandsResponse>(withQuery(`${API_V1_BASE}/homeroom/analysis/bands`, { ...q }))
}

/** GET /api/v1/homeroom/analysis/paired-compare（Issue #9：两场可比同人配对对比） */
export function fetchHomeroomPairedCompare(
  examA: string,
  examB: string,
  metric: string,
  q: AnalysisScopeQuery = {},
): Promise<PairedCompareResponse> {
  return request<PairedCompareResponse>(
    withQuery(`${API_V1_BASE}/homeroom/analysis/paired-compare`, {
      exam_a: examA,
      exam_b: examB,
      metric,
      ...q,
    }),
  )
}

/** GET /api/v1/homeroom/analysis/trends?person_id=（契约 p3 §2.1；按学年分组，不跨年连算） */
export function fetchHomeroomTrends(
  personId: PersonId,
  q: AnalysisScopeQuery = {},
): Promise<HomeroomTrendsResponse> {
  return request<HomeroomTrendsResponse>(
    withQuery(`${API_V1_BASE}/homeroom/analysis/trends`, { person_id: String(personId), ...q }),
  )
}

/** GET /api/v1/teaching/analysis/exams/{exam_name}/stats（契约 p3 §2.2，单科） */
export function fetchTeachingStats(
  examName: string,
  q: AnalysisScopeQuery = {},
): Promise<TeachingStatsResponse> {
  return request<TeachingStatsResponse>(
    withQuery(`${API_V1_BASE}/teaching/analysis/exams/${encodeURIComponent(examName)}/stats`, { ...q }),
  )
}

/** GET /api/v1/teaching/analysis/exams/{exam_name}/students（契约 p3 §2.2） */
export function fetchTeachingStudents(
  examName: string,
  q: AnalysisScopeQuery = {},
): Promise<TeachingStudentsResponse> {
  return request<TeachingStudentsResponse>(
    withQuery(`${API_V1_BASE}/teaching/analysis/exams/${encodeURIComponent(examName)}/students`, { ...q }),
  )
}

/** GET /api/v1/teaching/analysis/class-compare?exam_name=（契约 p3 §2.2；均分恒标 estimated） */
export function fetchTeachingClassCompare(
  examName: string,
  q: AnalysisScopeQuery = {},
): Promise<TeachingClassCompareResponse> {
  return request<TeachingClassCompareResponse>(
    withQuery(`${API_V1_BASE}/teaching/analysis/class-compare`, { exam_name: examName, ...q }),
  )
}

/** GET /api/v1/teaching/analysis/exams/{exam_name}/score-bands（本班口径，10 分段默认） */
export function fetchTeachingScoreBands(
  examName: string,
  q: AnalysisScopeQuery = {},
  bandWidth: number = 10,
): Promise<TeachingScoreBandsResponse> {
  return request<TeachingScoreBandsResponse>(
    withQuery(`${API_V1_BASE}/teaching/analysis/exams/${encodeURIComponent(examName)}/score-bands`, {
      ...q,
      band_width: bandWidth,
    }),
  )
}

/* ------------------------------------------------------------------ */
/* P4 冻结导出（契约 docs/contracts/p4-students.md §1-§4）              */
/* ------------------------------------------------------------------ */

/* ---- §1 学年管理（P1 遗留项补齐） ---- */

/** 学年条目（GET /shared/academic-years，start_date 降序）。 */
export interface AcademicYear {
  id: number
  name: string
  start_date: string
  end_date: string
}

export interface SharedTermItem {
  id: number
  academic_year_id: number
  name: string
  start_date: string
  end_date: string
}

/** GET /api/v1/shared/academic-years */
export function listAcademicYears(): Promise<{ years: AcademicYear[] }> {
  return request<{ years: AcademicYear[] }>(`${API_V1_BASE}/shared/academic-years`)
}

/** GET /api/v1/shared/terms?academic_year_id= */
export function listTerms(academicYearId: number): Promise<{ terms: SharedTermItem[] }> {
  return request<{ terms: SharedTermItem[] }>(
    withQuery(`${API_V1_BASE}/shared/terms`, { academic_year_id: academicYearId }),
  )
}

/** POST /api/v1/shared/academic-years 的请求体：重名 422；建年后不自动建班。 */
export interface AcademicYearCreateRequest {
  name: string
  start_date: string
  end_date: string
}

/** POST /api/v1/shared/academic-years */
export function createAcademicYear(req: AcademicYearCreateRequest): Promise<AcademicYear> {
  return request<AcademicYear>(`${API_V1_BASE}/shared/academic-years`, {
    method: 'POST',
    body: JSON.stringify(req),
  })
}

/* ---- §2.1 名册 CRUD（ws 域，作用域 = 绑定行政班 + 学年） ---- */

/** POST /api/v1/homeroom/students 的请求体：alias 同学年同域已属他人 → 422（列冲突人）。 */
export interface HomeroomStudentCreateRequest {
  name: string
  alias?: string
  seat_no?: string
  /** 入班/学籍生效日（ISO 日期，问题8）：缺省=今天（后端夹到学年内）；
   * 历史日期用于补录，越界返回可读 422。 */
  effective_on?: string
}

/** PATCH /api/v1/homeroom/students/{person_id} 的请求体：仅本班当期在班成员，越界 404。 */
export interface HomeroomStudentPatchRequest {
  name?: string
  seat_no?: string
}

/** 在班状态（Enrollment.status）；active 恢复需 valid_to 置空。 */
export type EnrollmentStatus = 'transferred' | 'graduated' | 'active'

/** POST /api/v1/homeroom/students/{person_id}/archive 的请求体：离班写 valid_to + status，绝不物理删。 */
export interface HomeroomArchiveRequest {
  status: EnrollmentStatus
  /** ISO 日期；status=active（恢复在班）时传 null 置空。 */
  valid_to: string | null
}

/**
 * P4 变更类端点的响应（契约未冻结字段；页面成功后一律重拉名册，
 * 不依赖响应体渲染，因此按宽松索引签名收窄、绝不使用 any）。
 */
export interface HomeroomMutationResult {
  [key: string]: unknown
}

/** 422 学号冲突时后端可选返回的冲突人条目（形状未冻结，前端宽容读取）。 */
export interface AliasConflictEntry {
  alias?: string | null
  name?: string | null
  [key: string]: unknown
}

/** POST /api/v1/homeroom/students：新建身份 + 本学年别名 + 在班 Enrollment（单事务）。 */
export function createHomeroomStudent(req: HomeroomStudentCreateRequest): Promise<HomeroomMutationResult> {
  return request<HomeroomMutationResult>(`${API_V1_BASE}/homeroom/students`, {
    method: 'POST',
    body: JSON.stringify(req),
  })
}

/** PATCH /api/v1/homeroom/students/{person_id}：仅改姓名/座号。 */
export function patchHomeroomStudent(
  personId: PersonId,
  req: HomeroomStudentPatchRequest,
): Promise<HomeroomMutationResult> {
  return request<HomeroomMutationResult>(
    `${API_V1_BASE}/homeroom/students/${encodeURIComponent(String(personId))}`,
    { method: 'PATCH', body: JSON.stringify(req) },
  )
}

/** POST /api/v1/homeroom/students/{person_id}/archive：离班/恢复（影响共享时即时生效）。 */
export function archiveHomeroomStudent(
  personId: PersonId,
  req: HomeroomArchiveRequest,
): Promise<HomeroomMutationResult> {
  return request<HomeroomMutationResult>(
    `${API_V1_BASE}/homeroom/students/${encodeURIComponent(String(personId))}/archive`,
    { method: 'POST', body: JSON.stringify(req) },
  )
}

/** POST /api/v1/homeroom/students/{person_id}/alias：追加新学号（换号接续，S08），旧 alias 保留。 */
export function addStudentAlias(
  personId: PersonId,
  req: { alias: string; valid_from: string },
): Promise<HomeroomMutationResult> {
  return request<HomeroomMutationResult>(
    `${API_V1_BASE}/homeroom/students/${encodeURIComponent(String(personId))}/alias`,
    { method: 'POST', body: JSON.stringify(req) },
  )
}

/** 别名历史条目（契约 §2.1 冻结字段）。 */
export interface StudentAliasEntry {
  id: number
  alias_value: string
  valid_from: string | null
  valid_to: string | null
}

/** GET /api/v1/homeroom/students/{person_id}/aliases */
export function listStudentAliases(personId: PersonId): Promise<{ aliases: StudentAliasEntry[] }> {
  return request<{ aliases: StudentAliasEntry[] }>(
    `${API_V1_BASE}/homeroom/students/${encodeURIComponent(String(personId))}/aliases`,
  )
}

/* ---- §2.2 换届（rollover，I01） ---- */

/** 换届预览里的学年引用。 */
export interface RolloverYearRef {
  id: number
  name: string
}

/** 换届预览单人条目：next_alias 仅是建议，确认时逐人可改。 */
export interface RolloverPreviewStudent {
  person_id: PersonId
  name: string | null
  current_alias: string | null
  next_alias?: string | null
  note?: string | null
  /** 教学班换届：来源教学班标签（班主任换届无此字段）。 */
  class_label?: string | null
}

/** GET /homeroom/rollover/preview 的响应（token 来自 preview，R4 同语义：pending/未过期/无成员漂移）。 */
export interface RolloverPreview {
  token: string
  from_year: RolloverYearRef
  to_year: RolloverYearRef
  students: RolloverPreviewStudent[]
}

/** POST /api/v1/homeroom/rollover 的请求体：aliases 为 person_id → 新学年学号。 */
export interface RolloverConfirmRequest {
  token: string
  aliases: Record<string, string>
}

/** POST /api/v1/homeroom/rollover 的响应（字段未冻结，宽松读取；页面展示主要来自请求数据）。 */
export interface RolloverConfirmResult {
  [key: string]: unknown
}

/** 撤销换届时的冲突学生：该生已有新数据（新 alias 上出现成绩/档案/作业行），跳过撤销、保留现状。 */
export interface RolloverUndoConflict {
  person_id?: PersonId
  name?: string | null
  current_alias?: string | null
  [key: string]: unknown
}

/** POST /homeroom/rollover/{token}/undo 的响应（字段未冻结，宽松读取）。 */
export interface RolloverUndoResult {
  [key: string]: unknown
}

/** GET /api/v1/homeroom/rollover/preview?from_academic_year_id=（无新学年 → 409 workspace_not_configured）。 */
export function rolloverPreview(fromAcademicYearId: number): Promise<RolloverPreview> {
  return request<RolloverPreview>(
    withQuery(`${API_V1_BASE}/homeroom/rollover/preview`, {
      from_academic_year_id: fromAcademicYearId,
    }),
  )
}

/** POST /api/v1/homeroom/rollover：单事务建新学年班级 + Enrollment + 新学段 alias；重复确认同 token 409。 */
export function rolloverConfirm(req: RolloverConfirmRequest): Promise<RolloverConfirmResult> {
  return request<RolloverConfirmResult>(`${API_V1_BASE}/homeroom/rollover`, {
    method: 'POST',
    body: JSON.stringify(req),
  })
}

/** POST /api/v1/homeroom/rollover/{token}/undo：快照回滚；conflicted 学生逐人保留现状，不静默覆盖。 */
export function rolloverUndo(token: string): Promise<RolloverUndoResult> {
  return request<RolloverUndoResult>(
    `${API_V1_BASE}/homeroom/rollover/${encodeURIComponent(token)}/undo`,
    { method: 'POST' },
  )
}

/* ---- §2.2 教学班换届（与班主任换届同语义，作用对象为教学班） ---- */

export interface TeachingRolloverClassResult {
  class_id: number
  label: string
  class_created: boolean
}

/** POST /api/v1/teaching/rollover 的响应（一次可升入多个教学班；字段未冻结，宽松读取）。 */
export interface TeachingRolloverConfirmResult {
  rolled_over?: number
  academic_year_id?: number
  classes?: TeachingRolloverClassResult[]
  [key: string]: unknown
}

/** GET /api/v1/teaching/rollover/preview?from_academic_year_id=（来源学年无教学班 → 409）。 */
export function teachingRolloverPreview(fromAcademicYearId: number): Promise<RolloverPreview> {
  return request<RolloverPreview>(
    withQuery(`${API_V1_BASE}/teaching/rollover/preview`, {
      from_academic_year_id: fromAcademicYearId,
    }),
  )
}

/** POST /api/v1/teaching/rollover：单事务建新学年教学班 + 成员有效期 + 教学域新学段 alias。 */
export function teachingRolloverConfirm(req: RolloverConfirmRequest): Promise<TeachingRolloverConfirmResult> {
  return request<TeachingRolloverConfirmResult>(`${API_V1_BASE}/teaching/rollover`, {
    method: 'POST',
    body: JSON.stringify(req),
  })
}

/** POST /api/v1/teaching/rollover/{token}/undo：快照回滚；conflicted 学生逐人保留现状。 */
export function teachingRolloverUndo(token: string): Promise<RolloverUndoResult> {
  return request<RolloverUndoResult>(
    `${API_V1_BASE}/teaching/rollover/${encodeURIComponent(token)}/undo`,
    { method: 'POST' },
  )
}

/** 从 422 学号冲突错误里宽容读取冲突人列表（形状不符返回 null，页面回退到 detail 文案）。 */
export function readAliasConflicts(err: unknown): AliasConflictEntry[] | null {
  if (!(err instanceof ApiV1Error) || err.body == null) return null
  const raw: unknown = err.body.conflicts
  if (!Array.isArray(raw)) return null
  const list: AliasConflictEntry[] = []
  for (const item of raw) {
    if (typeof item !== 'object' || item === null) continue
    list.push(item as AliasConflictEntry)
  }
  return list.length > 0 ? list : null
}

/* ---- §2.3 打印（学生画像 + 档案摘要） ---- */
/* 类型逐字段对齐 backend/app/api/students_mgmt.py 的 student_report 响应
 * （G05 教训：此前把 notes_summary={count,recent} 误声明成数组导致白屏，
 * 且 alias 位置读错。禁止用宽容索引签名掩盖联调差异。） */

/** 打印视图的成绩点（后端 ProfileExam）：缺考 score=null，展示层显示「—」不转 0。 */
export interface StudentReportExam {
  exam_name: string
  exam_key?: string | null
  exam_date?: string | null
  grade?: number | null
  score: number | null
  grade_score?: number | null
  grade_label?: string | null
  /** 来源保存的年级百分比（0–1）；后端 ProfileExam 已下发，前端按需使用。 */
  grade_percentile?: number | null
  xueji_rank?: number | null
  /** 名次（2026-10-24 起按学籍代码选列：学籍=1 取学籍排名、缺时补年级排名；学籍非1 只取年级排名；仅总分行有值）。 */
  rank?: number | null
  rank_column?: string | null
  rank_fallback_used?: boolean | null
  rank_rule?: string | null
  source_domain: 'homeroom' | 'teaching'
}

/** 打印视图单科历场成绩。 */
export interface StudentReportSubject {
  subject: string
  exams: StudentReportExam[]
}

/** 打印视图总分口径（仅班主任域可见）。 */
export interface StudentReportTotal {
  total_type: string
  exams: StudentReportExam[]
}

/** 别名（学号）史条目（后端 AliasItem）。 */
export interface StudentReportAlias {
  id: number
  alias_value: string
  valid_from: string | null
  valid_to: string | null
}

/** 当期名册位：座号/状态/当期学号 + 班级与学年展示名（打印抬头用）。 */
export interface StudentReportRoster {
  class_id: number
  seat_no: number | null
  status: string | null
  alias: string | null
  class_label?: string | null
  academic_year_name?: string | null
}

/** 档案摘要条目（后端 NoteItem，契约 §4：仅本域可见档案进入摘要）。 */
export interface StudentReportNote {
  id: number
  person_id: PersonId
  date: string
  category: string
  content: string
  follow_up: string | null
  follow_up_done: number
  created_at: string | null
}

/** GET /api/v1/homeroom/students/{person_id}/report 的响应（形状冻结）。 */
export interface StudentReportResponse {
  metadata: {
    mode: string
    subject?: string | null
    scope: {
      academic_year_id: number
      term_id: number | null
      class_id: number
      teaching_class_id: number | null
      link_id: number | null
      link_version: number | null
    }
    cohort_size: number
    data_revision: number
  }
  person: {
    person_id: PersonId
    name: string | null
    domain: string
    aliases: StudentReportAlias[]
  }
  roster: StudentReportRoster
  subjects: StudentReportSubject[]
  totals: StudentReportTotal[] | null
  notes_summary: { count: number; recent: StudentReportNote[] }
}

/**
 * GET /api/v1/homeroom/students/{person_id}/report（越界 → resource_out_of_scope 404）。
 * academicYearId 可选：不传由后端按最新学年解析；传入则拼 academic_year_id，
 * 供档案页与同页其余请求（名册/诊断卡等）保持同一学年口径，避免历史学年查空。
 */
export function getStudentReport(
  personId: PersonId,
  academicYearId?: number,
  termId?: number,
  classId?: number,
): Promise<StudentReportResponse> {
  return request<StudentReportResponse>(
    withQuery(`${API_V1_BASE}/homeroom/students/${encodeURIComponent(String(personId))}/report`, {
      academic_year_id: academicYearId,
      term_id: termId,
      class_id: classId,
    }),
  )
}

/* ---- §3 教学班成员管理（T 语义） ---- */

/** 教学班成员条目（契约 §3 冻结字段；valid_to 为 null 表示当期在班）。 */
export interface TeachingMember {
  person_id: PersonId
  name: string | null
  alias: string | null
  valid_from: string | null
  valid_to: string | null
  source: string | null
}

/**
 * GET /teaching/classes/{id}/members 的响应：契约允许「当期+历史分列（active/left）」
 * 或「扁平 members 数组（valid_to 判空）」两种形状，页面统一经 normalizeTeachingMembers 归一。
 */
export interface TeachingMembersResponse {
  members?: TeachingMember[]
  active?: TeachingMember[]
  left?: TeachingMember[]
  [key: string]: unknown
}

/** 归一为 { active, left }：优先显式分组，回退按 valid_to 判空拆分。 */
export function normalizeTeachingMembers(resp: TeachingMembersResponse): {
  active: TeachingMember[]
  left: TeachingMember[]
} {
  const asArray = (v: unknown): TeachingMember[] => (Array.isArray(v) ? (v as TeachingMember[]) : [])
  if (Array.isArray(resp.active) || Array.isArray(resp.left)) {
    return { active: asArray(resp.active), left: asArray(resp.left) }
  }
  const active: TeachingMember[] = []
  const left: TeachingMember[] = []
  for (const m of asArray(resp.members)) {
    if (m.valid_to == null) active.push(m)
    else left.push(m)
  }
  return { active, left }
}

/** GET /api/v1/teaching/classes/{teaching_class_id}/members */
export function listTeachingMembers(teachingClassId: number): Promise<TeachingMembersResponse> {
  return request<TeachingMembersResponse>(
    `${API_V1_BASE}/teaching/classes/${encodeURIComponent(String(teachingClassId))}/members`,
  )
}

/** POST /api/v1/teaching/classes/{teaching_class_id}/members：建 teaching 域 identity + member(source='manual')；关联班 409 引导。 */
export function addTeachingMember(
  teachingClassId: number,
  req: { name: string; alias?: string; effective_on?: string },
): Promise<HomeroomMutationResult> {
  return request<HomeroomMutationResult>(
    `${API_V1_BASE}/teaching/classes/${encodeURIComponent(String(teachingClassId))}/members`,
    { method: 'POST', body: JSON.stringify(req) },
  )
}

/** DELETE /api/v1/teaching/classes/{teaching_class_id}/members/{person_id}：写 valid_to（不物理删）。 */
export function removeTeachingMember(teachingClassId: number, personId: PersonId): Promise<HomeroomMutationResult> {
  return request<HomeroomMutationResult>(
    `${API_V1_BASE}/teaching/classes/${encodeURIComponent(String(teachingClassId))}/members/${encodeURIComponent(String(personId))}`,
    { method: 'DELETE' },
  )
}

/** 文本批量导入预览的单行解析结果（形状未冻结，宽容读取）。 */
export interface TeachingImportLine {
  raw?: string | null
  name?: string | null
  alias?: string | null
  /** match=匹配既有身份；new=确认时新建；invalid=无法解析。 */
  kind?: string | null
  [key: string]: unknown
}

/** POST /members/import 第一段（预览）的响应：import_batch token，R4 语义。 */
export interface TeachingImportPreview {
  token: string
  expires_at?: string | null
  lines?: TeachingImportLine[]
  new_students?: Array<{ name?: string | null; alias?: string | null }>
  [key: string]: unknown
}

/** POST /members/import 第二段（确认）的响应（字段未冻结，宽松读取）。 */
export interface TeachingImportResult {
  [key: string]: unknown
}

/** POST /api/v1/teaching/classes/{id}/members/import {text}：零写入预览，返回 token。 */
export function importTeachingMembersPreview(
  teachingClassId: number,
  text: string,
  effectiveOn?: string,
): Promise<TeachingImportPreview> {
  return request<TeachingImportPreview>(
    `${API_V1_BASE}/teaching/classes/${encodeURIComponent(String(teachingClassId))}/members/import`,
    { method: 'POST', body: JSON.stringify({ text, ...(effectiveOn ? { effective_on: effectiveOn } : {}) }) },
  )
}

/** POST /api/v1/teaching/classes/{id}/members/import {token}：按预览确认入库；
 * effective_on 必须与预览一致（漂移 409 重新预览）。 */
export function importTeachingMembersConfirm(
  teachingClassId: number,
  token: string,
  effectiveOn?: string,
): Promise<TeachingImportResult> {
  return request<TeachingImportResult>(
    `${API_V1_BASE}/teaching/classes/${encodeURIComponent(String(teachingClassId))}/members/import`,
    { method: 'POST', body: JSON.stringify({ token, ...(effectiveOn ? { effective_on: effectiveOn } : {}) }) },
  )
}

/** sync-from-homeroom 差异条目（形状未冻结，宽容读取）。 */
export interface TeachingSyncDiffEntry {
  name?: string | null
  alias?: string | null
  [key: string]: unknown
}

/** 未配对行政班学生的教学域候选身份（问题7；仅提示，教师显式确认）。 */
export interface TeachingSyncCandidate {
  person_id?: number
  name?: string | null
  alias?: string | null
  [key: string]: unknown
}

/** 「行政班在册、未配对」学生条目（问题7 死锁入口的预览清单）。 */
export interface TeachingSyncUnpairedEntry {
  homeroom_person_id?: number
  name?: string | null
  alias?: string | null
  candidates?: TeachingSyncCandidate[]
  [key: string]: unknown
}

/** sync-from-homeroom 预览的响应（字段未冻结，宽容读取）。 */
export interface TeachingSyncPreview {
  to_add?: TeachingSyncDiffEntry[]
  already_synced?: TeachingSyncDiffEntry[]
  /** 问题7：未配对行政班学生（含教学域候选清单）。 */
  unpaired?: TeachingSyncUnpairedEntry[]
  /** 本次预览解析到的生效日与学年合法范围（问题8：前端日期输入约束）。 */
  effective_on?: string | null
  valid_from?: string | null
  valid_to?: string | null
  [key: string]: unknown
}

/** sync-from-homeroom 确认的响应（字段未冻结，宽松读取）。 */
export interface TeachingSyncResult {
  [key: string]: unknown
}

/** 问题7：对未配对行政班学生的逐人显式决定（new/pair/skip）。 */
export interface TeachingSyncNewStudentDecision {
  homeroom_person_id: number
  action: 'new' | 'pair' | 'skip'
  teaching_person_id?: number
  effective_on?: string
}

/** POST /api/v1/teaching/classes/{id}/sync-from-homeroom（不带 confirm）：仅 active link 可用，差异预览先行。 */
export function syncFromHomeroomPreview(
  teachingClassId: number,
  effectiveOn?: string,
): Promise<TeachingSyncPreview> {
  return request<TeachingSyncPreview>(
    `${API_V1_BASE}/teaching/classes/${encodeURIComponent(String(teachingClassId))}/sync-from-homeroom`,
    {
      method: 'POST',
      body: JSON.stringify({ confirm: false, ...(effectiveOn ? { effective_on: effectiveOn } : {}) }),
    },
  )
}

/** POST /api/v1/teaching/classes/{id}/sync-from-homeroom {confirm:true}：按 LinkedStudent 交集同步
 * （source='link_projection'）；new_students 逐生显式决定入班+配对（问题7），effective_on 生效日（问题8）。 */
export function syncFromHomeroomConfirm(
  teachingClassId: number,
  opts?: {
    effective_on?: string
    new_students?: TeachingSyncNewStudentDecision[]
  },
): Promise<TeachingSyncResult> {
  return request<TeachingSyncResult>(
    `${API_V1_BASE}/teaching/classes/${encodeURIComponent(String(teachingClassId))}/sync-from-homeroom`,
    {
      method: 'POST',
      body: JSON.stringify({
        confirm: true,
        ...(opts?.effective_on ? { effective_on: opts.effective_on } : {}),
        ...(opts?.new_students ? { new_students: opts.new_students } : {}),
      }),
    },
  )
}

/* ---- §4 档案（notes，N01 隔离红线：默认按域隔离，绝不跨域读取） ---- */

/** 档案条目（契约 §4 冻结字段）。 */
export interface StudentNote {
  id: number
  data_domain: DataDomain
  person_id: PersonId
  date: string
  category: string
  content: string
  follow_up?: string | null
  follow_up_done?: number | boolean
  source?: string | null
  created_at?: string | null
  /* ── P2-C4 干预扩展（全可空；普通/旧档案一律 null） ── */
  problem?: string | null
  subject_scope?: string | null
  measures?: string | null
  targets?: InterventionTarget[] | null
  target_metric?: string | null
  baseline_value?: BaselineValue | null
  start_date?: string | null
  review_date?: string | null
  status?: 'open' | 'done' | 'dismissed' | null
}

export type TargetOutcomeStatus =
  | 'improved'
  | 'unchanged'
  | 'worsened'
  | 'classroom_observed'
  | 'pending'

export interface RecommendedAction {
  action: 'backfill' | 'wait' | 'check_record' | 'check_roster' | 'record_classroom_evidence'
  label: string
  detail: string
  href: string
}

export interface InterventionTarget {
  metric: string
  baseline_value?: BaselineValue | null
  status: 'open' | 'done' | 'dismissed'
  closed_at?: string | null
  result_note?: string | null
  classroom_evidence?: string | null
  evidence_date?: string | null
  outcome_status?: TargetOutcomeStatus | null
}

export function fetchInterventionMetrics(mode: WorkspaceMode, q: NoteScopeQuery = {}): Promise<{options: Array<{value: string; label: string; kind: string}>}> {
  return request(withQuery(`${API_V1_BASE}/${mode}/diagnosis/intervention-metrics`, {...q}))
}

/** 干预基线值+口径（后端 JSON 列；value 为指标数值，unit 见 ReviewContrast）。 */
export interface BaselineValue {
  metric?: string
  value?: number | string | null
  unit?: string | null
  exam_name?: string | null
  exam_date?: string | null
  captured_as_of?: string | null
  source?: 'auto' | 'teacher' | string | null
  [key: string]: unknown
}

/** 档案作用域查询（班级/学年由后端解析；缺省按当前默认作用域）。 */
export interface NoteScopeQuery {
  academic_year_id?: number
  term_id?: number
  class_id?: number
  teaching_class_id?: number
  subject?: string
}

/** GET /api/v1/{mode}/students/{person_id}/notes：person 须在该 mode 作用域，越界 404。 */
export function listStudentNotes(
  mode: WorkspaceMode,
  personId: PersonId,
  q: NoteScopeQuery = {},
): Promise<{ notes: StudentNote[] }> {
  return request<{ notes: StudentNote[] }>(
    withQuery(`${API_V1_BASE}/${mode}/students/${encodeURIComponent(String(personId))}/notes`, { ...q }),
  )
}

/** POST /api/v1/{mode}/students/{person_id}/notes。 */
export function createNote(
  mode: WorkspaceMode,
  personId: PersonId,
  req: { date: string; category: string; content: string; follow_up?: string | null },
  q: NoteScopeQuery = {},
): Promise<StudentNote> {
  return request<StudentNote>(
    withQuery(`${API_V1_BASE}/${mode}/students/${encodeURIComponent(String(personId))}/notes`, { ...q }),
    { method: 'POST', body: JSON.stringify(req) },
  )
}

/* ── P2-C4 轻量干预（契约 docs/diagnosis-roadmap/p2-contracts.md §5） ── */

/** 干预建档请求：出现任一干预字段即按干预建档（后端 status=open）。 */
export interface FollowUpCreateRequest {
  date: string
  category: string
  content: string
  follow_up?: string | null
  problem?: string | null
  subject_scope?: string | null
  measures?: string | null
  targets?: InterventionTarget[] | null
  target_metric?: string | null
  baseline_value?: BaselineValue | null
  start_date?: string | null
  review_date?: string | null
  /** 教师确认知情（同人同科已有未关闭干预时，不带此标记后端 409）。 */
  force?: boolean
}

/** POST 干预建档：同人同科未关闭干预 → 409 duplicate_follow_up（body.existing 携带明细）。 */
export function createFollowUp(
  mode: WorkspaceMode,
  personId: PersonId,
  req: FollowUpCreateRequest,
  q: NoteScopeQuery = {},
): Promise<StudentNote> {
  return request<StudentNote>(
    withQuery(`${API_V1_BASE}/${mode}/students/${encodeURIComponent(String(personId))}/notes`, { ...q }),
    { method: 'POST', body: JSON.stringify(req) },
  )
}

/** PATCH /api/v1/{mode}/notes/{note_id}（P2-C4：status 关闭路径 + 干预扩展列可编辑）。 */
export function patchFollowUp(
  mode: WorkspaceMode,
  noteId: number,
  req: {
    status?: 'open' | 'done' | 'dismissed'
    content?: string
    problem?: string | null
    subject_scope?: string | null
    measures?: string | null
    targets?: InterventionTarget[] | null
    target_metric?: string | null
    baseline_value?: BaselineValue | null
    start_date?: string | null
    review_date?: string | null
  },
  q: NoteScopeQuery = {},
): Promise<StudentNote> {
  return request<StudentNote>(withQuery(`${API_V1_BASE}/${mode}/notes/${encodeURIComponent(String(noteId))}`, { ...q }), {
    method: 'PATCH',
    body: JSON.stringify(req),
  })
}

export type AttentionScopeQuery = { academic_year_id?: number; teaching_class_id?: number; subject?: string }
export function fetchTeachingAttention(q: AttentionScopeQuery = {}): Promise<import('./attention').AttentionResponse> {
  return request(withQuery(`${API_V1_BASE}/teaching/diagnosis/attention`, q))
}
export function saveAttentionSettings(settings: import('./attention').AttentionSettings, q: AttentionScopeQuery) {
  return request(withQuery(`${API_V1_BASE}/teaching/diagnosis/attention/settings`, q), {
    method: 'PUT', body: JSON.stringify(settings),
  })
}
export function createAttentionFollowUp(personId: number, payload: { evidence_key: string; measures: string; review_date: string }, q: AttentionScopeQuery) {
  return request(withQuery(`${API_V1_BASE}/teaching/diagnosis/attention/${personId}/follow-ups`, q), {
    method: 'POST', body: JSON.stringify(payload),
  })
}
export function finishAttentionFollowUp(noteId: number, result: string, q: AttentionScopeQuery) {
  return request(withQuery(`${API_V1_BASE}/teaching/diagnosis/attention/follow-ups/${noteId}/finish`, q), {
    method: 'POST', body: JSON.stringify({ result }),
  })
}

/** 复查对照（契约 §5.2）：ready={baseline,latest,change,note}；pending+reason 绝不判定成败。 */
export interface ReviewContrast {
  results?: Array<
    ReviewContrast & {
      target_status: InterventionTarget['status']
      closed_at?: string | null
      result_note?: string | null
      classroom_evidence?: string | null
      evidence_date?: string | null
      outcome_status?: TargetOutcomeStatus | null
    }
  >
  target_summary?: {
    total_n: number
    open_n: number
    done_n?: number
    dismissed_n?: number
    ready_n: number
    pending_n: number
    classroom_evidence_n?: number
  }
  calc_version: string
  follow_up_id: number
  person_id: number
  as_of: string
  status: 'ready' | 'pending'
  metric?: string
  unit?: string
  baseline_source?: string | null
  comparable_exams_n?: number
  review: {
    start_date: string | null
    review_date: string | null
    due: boolean
    trigger?: 'new_comparable_exam' | 'both'
  }
  baseline?: { value: number; unit: string; exam_name: string | null; exam_date: string | null }
  latest?: { value: number; unit: string; exam_name: string | null; exam_date: string | null }
  change?: { value: number; smaller_is_better: boolean }
  reason?: string
  recommended_action?: RecommendedAction | null
  note?: string
}

export type AttentionQueueBucketKey =
  | 'due_ready'
  | 'due_pending'
  | 'new_check'
  | 'praise_worthy'

export interface AttentionQueueSource {
  kind: 'score_decline' | 'homework_risk' | 'follow_up' | 'praise' | 'manual' | 'teaching_learning'
  origin: 'system' | 'manual'
  label: string
  detail: string
  record_id: number | null
  bucket: string
  /** B6 (#13)：提醒实例稳定键（仅系统预警与到期复查提醒；补选/表扬/未到期跟进为 null） */
  alert_key?: string | null
  fact_code?: string | null
  exam_key?: string | null
  exam_name?: string | null
  rules_version?: string | null
  /** B6 (#13)：当前生效反馈回显（null=未反馈；feedback 'retracted' 已在后端转 null） */
  current_feedback?: {
    feedback: AlertFeedbackValue | null
    comment: string | null
    version_no: number
    updated_at: string | null
  } | null
}

export type AlertFeedbackValue =
  | 'helpful'
  | 'duplicate'
  | 'false_positive'
  | 'bad_data'
  | 'retracted'

export interface AlertFeedbackMetaPayload {
  alert_kind: 'score_decline' | 'homework_risk' | 'teaching_learning' | 'follow_up'
  fact_code?: string | null
  record_id?: number | null
  exam_key?: string | null
  exam_name?: string | null
  rules_version: string
  evidence_snapshot?: Record<string, unknown> | null
}

export interface AlertFeedbackResult {
  ok: boolean
  id: number
  person_id: number
  alert_key: string
  feedback: AlertFeedbackValue
  feedback_label: string
  comment: string | null
  rules_version: string
  version_no: number
  updated_at: string | null
  is_new: boolean
}

export interface AttentionQueueFollowUpItem {
  id: number
  record_kind?: 'intervention' | 'reminder'
  record_status: string
  problem: string | null
  measures: string | null
  start_date: string | null
  review_date: string | null
  due: boolean
  schedule_bucket?: string
  targets: InterventionTarget[]
  target_summary?: ReviewContrast['target_summary'] | null
  contrast: ReviewContrast
}

export interface AttentionQueueItem {
  person_id: number
  name: string | null
  in_current_roster: boolean
  buckets: AttentionQueueBucketKey[]
  origin: 'system' | 'manual' | 'both'
  is_manual_added: boolean
  manual_queue_state: {
    state: 'manual' | 'deferred' | 'verified'
    defer_until: string | null
    reason: string | null
    updated_at: string | null
  } | null
  sources: AttentionQueueSource[]
  change_window: {
    from_exam: string | null
    to_exam: string | null
    direction: string | null
    rank_change: number | null
    streak_count: number | null
    summary: string
  }
  homework_facts: {
    missing_30d: number
    current_streak_days: number
    summary: string
    suppressed: boolean
  }
  follow_up_summary: {
    open_record_count: number
    due_record_count: number
    due_ready_count: number
    due_pending_count: number
    records: AttentionQueueFollowUpItem[]
  }
  last_measures: string | null
  next_step: string
  praise_records_count: number
  evidence_key: string | null
  evidence_ref: { types: boolean; features: boolean; person_id: number }
  feedback_slot: {
    subject_type: 'attention_queue_item'
    mode: WorkspaceMode
    person_id: number
    as_of: string
    source_kinds: string[]
    origin: 'system' | 'manual' | 'both'
    buckets: AttentionQueueBucketKey[]
    rules_version?: string
  }
}

export interface AttentionQueueBucketCount {
  person_count: number
  record_count: number
}

export interface AttentionQueueResponse {
  calc_version: string
  mode: WorkspaceMode
  as_of: string
  anchor_exam: { exam_key: string; exam_name: string; exam_date: string | null } | null
  exams: Array<{ exam_key: string; exam_name: string; exam_date: string | null }>
  buckets: Record<AttentionQueueBucketKey, AttentionQueueBucketCount>
  totals: {
    person_count: number
    record_count: number
    open_follow_up_records: number
    due_follow_up_records: number
    manual_person_count: number
    deferred_person_count: number
  }
  items: AttentionQueueItem[]
}

export interface AttentionQueueActionPayload {
  person_id: number
  action_type: 'manual_add' | 'defer' | 'verify' | 'praise' | 'clear'
  reason?: string | null
  defer_until?: string | null
  evidence_key?: string | null
  clear_action_type?: 'manual_add' | 'defer' | 'verify' | 'praise'
}

export function fetchAttentionQueue(
  mode: WorkspaceMode,
  q: NoteScopeQuery & { exam_key?: string } = {},
  signal?: AbortSignal,
): Promise<AttentionQueueResponse> {
  return request<AttentionQueueResponse>(
    withQuery(`${API_V1_BASE}/${mode}/diagnosis/attention-queue`, { ...q }),
    { signal },
  )
}

export function postAttentionQueueAction(
  mode: WorkspaceMode,
  payload: AttentionQueueActionPayload,
  q: NoteScopeQuery = {},
): Promise<{
  ok: boolean
  id?: number
  action_type: string
  person_id: number
  defer_until?: string | null
  reason?: string | null
  note_id?: number | null
  cleared?: number
  already_warned?: number | null
}> {
  return request(withQuery(`${API_V1_BASE}/${mode}/diagnosis/attention-queue/actions`, { ...q }), {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

// ───────────── B6 (#13) 预警有效性反馈 ─────────────

/** POST /api/v1/{mode}/diagnosis/alert-feedback：提交/修改单条提醒实例反馈（追加版本行）。 */
export function postAlertFeedback(
  mode: WorkspaceMode,
  payload: {
    person_id: number
    alert_key: string
    feedback: AlertFeedbackValue
    comment?: string | null
    alert_meta?: AlertFeedbackMetaPayload
  },
  q: NoteScopeQuery = {},
): Promise<AlertFeedbackResult> {
  return request<AlertFeedbackResult>(withQuery(`${API_V1_BASE}/${mode}/diagnosis/alert-feedback`, { ...q }), {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export interface AlertEffectivenessRuleRow {
  rule_key: string
  kind: string
  fact_code: string | null
  label: string
  rules_version: string | null
  total_alerts: number
  reviewed_n: number
  helpful_n: number
  duplicate_n: number
  false_positive_n: number
  bad_data_n: number
  coverage_text: string
  coverage_ratio: number | null
  helpful_text: string
  helpful_ratio: number | null
  duplicate_text: string
  false_positive_text: string
  bad_data_text: string
}

export interface AlertEffectivenessResponse {
  calc_version: string
  queue_calc_version: string
  mode: WorkspaceMode
  as_of: string
  academic_year_id: number
  subject: string | null
  rules_version: string
  anchor_exam: { exam_key: string; exam_name: string; exam_date: string | null } | null
  exams: Array<{ exam_key: string; exam_name: string; exam_date: string | null }>
  window_note: string
  totals: {
    total_alerts: number
    reviewed_n: number
    coverage_text: string
    coverage_ratio: number | null
    helpful_text: string
    helpful_ratio: number | null
  }
  rules: AlertEffectivenessRuleRow[]
  supplements: {
    manual_add_total: number
    already_warned_n: number
    not_already_warned_n: number
    unknown_n: number
    note: string
  }
  missed_alert_sampling: {
    sampled_n: number
    checked_n: number
    missed_n: number
    not_missing_n: number
    pending_n: number
    skipped_n: number
    missed_ratio_text: string
    missed_ratio: number | null
    latest_batch_id: string | null
    latest_samples: MissedAlertSampleRow[]
    note: string
  }
  review_completion: {
    targets_total_n: number
    done_n: number
    dismissed_n: number
    open_n: number
    completion_text: string
    completion_ratio: number | null
    records_total_n: number
    open_records_n: number
    due_records_n: number
    note: string
  }
  lead_time: {
    samples_n: number
    median_hours: number | null
    min_hours: number | null
    max_hours: number | null
    excluded_negative_n: number
    missing_import_time_n: number
    note: string
  }
  historical_versions: Array<{ rules_version: string; feedback_n: number }>
  limitations: string[]
}

/** GET /api/v1/{mode}/diagnosis/research/alert-effectiveness：教研页预警有效性统计。 */
export function fetchAlertEffectiveness(
  mode: WorkspaceMode,
  q: NoteScopeQuery & { exam_key?: string } = {},
  signal?: AbortSignal,
): Promise<AlertEffectivenessResponse> {
  return request<AlertEffectivenessResponse>(
    withQuery(`${API_V1_BASE}/${mode}/diagnosis/research/alert-effectiveness`, { ...q }),
    { signal },
  )
}

export interface MissedAlertSampleRow {
  person_id: number
  name: string | null
  batch_id: string
  window_start: string | null
  window_end: string | null
  check_status: 'pending' | 'not_missing' | 'missed' | 'skipped'
  comment: string | null
  sampled_at: string | null
}

/** POST /api/v1/{mode}/diagnosis/research/missed-alert-samples：生成（或复用当日）抽查批次。 */
export function generateMissedAlertSamples(
  mode: WorkspaceMode,
  q: NoteScopeQuery = {},
): Promise<{ ok: boolean; batch_id: string; reused: boolean; samples: MissedAlertSampleRow[]; note?: string | null }> {
  return request(
    withQuery(`${API_V1_BASE}/${mode}/diagnosis/research/missed-alert-samples`, { ...q }),
    { method: 'POST', body: '{}' },
  )
}

/** POST .../missed-alert-samples/check：核查一条抽查样本。 */
export function checkMissedAlertSample(
  mode: WorkspaceMode,
  payload: { person_id: number; batch_id: string; check: 'not_missing' | 'missed' | 'skipped'; comment?: string | null },
  q: NoteScopeQuery = {},
): Promise<{ ok: boolean; person_id: number; batch_id: string; check_status: string; comment: string | null }> {
  return request(
    withQuery(`${API_V1_BASE}/${mode}/diagnosis/research/missed-alert-samples/check`, { ...q }),
    { method: 'POST', body: JSON.stringify(payload) },
  )
}

/**
 * GET /api/v1/{mode}/diagnosis/review-contrast?follow_up_id=
 * （P2-C4 契约 §5.2，本波口径 p2-v1）：
 * 到达 review_date 或 start_date 后有新可比考试才返回对照；
 * 缺考/无可比 → {status:"pending", reason}，绝不自动标成功/失败。
 */
export function fetchReviewContrast(
  mode: WorkspaceMode,
  followUpId: number,
  q: NoteScopeQuery = {},
): Promise<ReviewContrast> {
  return request<ReviewContrast>(
    withQuery(`${API_V1_BASE}/${mode}/diagnosis/review-contrast`, {
      follow_up_id: followUpId,
      ...q,
    }),
  )
}

/** PATCH /api/v1/{mode}/notes/{note_id}：note 必须属于当前 mode 域；follow_up_done 为 0/1。 */
export function patchNote(
  mode: WorkspaceMode,
  noteId: number,
  req: { date?: string; category?: string; content?: string; follow_up?: string | null; follow_up_done?: number },
  q: NoteScopeQuery = {},
): Promise<StudentNote> {
  return request<StudentNote>(withQuery(`${API_V1_BASE}/${mode}/notes/${encodeURIComponent(String(noteId))}`, { ...q }), {
    method: 'PATCH',
    body: JSON.stringify(req),
  })
}

/** DELETE /api/v1/{mode}/notes/{note_id}：note 必须属于当前 mode 域。 */
export function deleteNote(
  mode: WorkspaceMode,
  noteId: number,
  q: NoteScopeQuery = {},
): Promise<{ success: boolean }> {
  return request<{ success: boolean }>(
    withQuery(`${API_V1_BASE}/${mode}/notes/${encodeURIComponent(String(noteId))}`, { ...q }),
    { method: 'DELETE' },
  )
}

/* ------------------------------------------------------------------ */
/* P5 冻结导出（契约 docs/contracts/p5-homework.md §1-§5）              */
/* 字段名以 backend/app/api/homework_schemas.py 为唯一事实源。           */
/* ------------------------------------------------------------------ */

/** 交作业状态：默认已交，只登记缺交或请假例外。 */
export type HomeworkStatus = 'submitted' | 'missing' | 'excused'

/** 录入模式（契约 §1.1）：full=全交台账+例外 / names=交名单（列出的=已交，其余=缺交）/
 * detailed=逐行明细 / submitted_only=已交台账（full 的镜像：全员缺交底账+列出行覆盖）。 */
export type HomeworkInputKind = 'full' | 'names' | 'detailed' | 'submitted_only'

/** 作业端点共用作用域参数（mode 由函数首参显式携带——后端缺 mode 直接 422，绝不退化全年级）。 */
export interface HomeworkScopeQuery {
  academic_year_id?: number
  /** homeroom 模式使用；缺省 = 教师绑定班。 */
  class_id?: number
  /** teaching 模式使用；缺省 = 全部所教班并集（写入路径多班时后端 422 要求显式）。 */
  teaching_class_id?: number
}

/** 逐人行/例外行：person_id 与 name_or_alias 二选一（同班同名必须用学号或 person_id 消歧）。 */
export interface HomeworkRowInput {
  person_id?: PersonId
  name_or_alias?: string | null
  status: HomeworkStatus | string
  evaluation?: string | null
  attendance?: string | null
}

/** 三模式录入规格（契约 §1.1；full 的例外在全员展开后整体覆盖，行顺序不影响结果）。 */
export interface HomeworkInputSpec {
  kind: HomeworkInputKind | string
  names?: string[]
  rows?: HomeworkRowInput[]
  all_submitted?: boolean
  exceptions?: HomeworkRowInput[]
}

/** POST /homework/preview 的请求体（零写入解析）。
 * #14（2026-12-24）起按内容录入：content 可空（无内容批次合法）；
 * homework_type 为废弃兼容别名（旧客户端），服务端映射为 content。 */
export interface HomeworkPreviewRequest {
  mode: WorkspaceMode
  class_id?: number
  teaching_class_id?: number
  academic_year_id?: number
  subject: string
  content?: string
  /** @deprecated 作业种类已废弃；等效于 content 的兼容别名。 */
  homework_type?: string
  /** 批次来源（UI 不采集；默认 teacher）。 */
  source?: string
  /** E2 / #25：普通订正（无小题明细）可选关联考试元数据。 */
  source_exam_event_id?: number
  source_exam_name?: string
  source_exam_date?: string
  correction_mode?: 'manual'
  /** ISO 日期（YYYY-MM-DD）。 */
  assigned_date: string
  due_date?: string
  input: HomeworkInputSpec
}

export interface HomeworkPersonBrief {
  person_id: PersonId
  name: string | null
}

export interface HomeworkSubmissionBrief {
  person_id: PersonId
  name: string | null
  status: string
  evaluation?: string | null
  attendance?: string | null
  special_note?: string | null
  quality_negative?: boolean
}

/** 同日同科同种类已有批次（契约 §1.1 H02：提示「编辑既有或新建」，绝不自动叠加）。 */
export interface HomeworkExistingBatch {
  assignment_id: number
  batch_token: string
  revision: number
}

export interface HomeworkPreviewAssignment {
  subject: string
  /** @deprecated 兼容保留：值 = content 或旧种类（历史说明）；新消费方读 content。 */
  homework_type: string
  content?: string | null
  assigned_date: string
  due_date?: string | null
  expected_members: HomeworkPersonBrief[]
  submissions: HomeworkSubmissionBrief[]
  warnings: string[]
}

export interface HomeworkPreviewResponse {
  token: string
  expires_at: string
  assignment: HomeworkPreviewAssignment
  existing_batches: HomeworkExistingBatch[]
}

/** POST /homework/confirm 的响应（同 token 重试幂等返回既有批次统计）。 */
export interface HomeworkConfirmResponse {
  assignment_id: number
  revision: number
  submitted: number
  missing: number
  excused: number
}

/** PATCH /homework/assignments/{id} 的请求体（revision 乐观锁必带）。
 * #14 起内容写 content（显式空串 = 清除内容）；homework_type 为废弃别名。 */
export interface HomeworkPatchRequest {
  revision: number
  rows?: HomeworkRowInput[]
  due_date?: string | null
  content?: string
  /** @deprecated 作业种类已废弃；等效于 content 的兼容别名。 */
  homework_type?: string
  assigned_date?: string
  subject?: string
}

export interface HomeworkPatchResponse {
  assignment_id: number
  revision: number
  updated: number
}

export interface HomeworkDeleteResponse {
  success: boolean
  assignment_id: number
  status: string
  revision: number
}

/**
 * 计数与提交率（契约 §0 H03 红线）：分母 = 应交快照（确认时冻结）− excused；
 * 快照为空 → submission_rate 为 null 且 rate_unavailable=true，前端绝不显示百分比。
 */
export interface HomeworkRateStats {
  expected_count: number
  submitted: number
  missing: number
  excused: number
  submission_rate: number | null
  rate_unavailable: boolean
}

export interface HomeworkAssignmentListItem extends HomeworkRateStats {
  assignment_id: number
  data_domain: DataDomain
  subject: string
  /** @deprecated 兼容保留：值 = content 或旧种类（历史说明）；新消费方读 content。 */
  homework_type: string
  content?: string | null
  assigned_date: string
  due_date?: string | null
  revision: number
  status: string
  attendance_count: number
  negative_count: number
  excused_ids?: number[]
  missing_ids?: number[]
  attendance_ids?: number[]
  negative_ids?: number[]
  /** 忘带学生 id 列表（忘带是缺交子集，仅供筛选展示，不改 missing 计数） */
  forgot_ids?: number[] | null
  /** E2 / #25 来源试卷与订正快照元数据（普通作业为空） */
  source?: string | null
  source_paper_version_id?: number | null
  source_exam_event_id?: number | null
  source_exam_name?: string | null
  source_exam_date?: string | null
  correction_mode?: string | null
  source_paper_version_no?: number | null
  source_paper_revision?: number | null
  source_paper_variant?: string | null
  has_correction_items?: boolean
}

export interface HomeworkAssignmentListResponse {
  metadata: ResponseMetadata
  total: number
  items: HomeworkAssignmentListItem[]
}

export interface HomeworkSubmissionOut extends HomeworkSubmissionBrief {
  /** 仅归属教学班查看订正批次时返回 */
  correction_item_count?: number | null
  correction_corrected_count?: number | null
  correction_still_wrong_count?: number | null
}

export interface HomeworkRemovedCorrectionStudent {
  person_id: number
  name: string | null
  removed_item_count: number
  historical_submission_status: string | null
  removed_at_revision: number | null
}

export interface HomeworkAssignmentDetail extends HomeworkRateStats {
  metadata: ResponseMetadata
  assignment_id: number
  data_domain: DataDomain
  academic_year_id: number
  subject: string
  /** @deprecated 兼容保留：值 = content 或旧种类（历史说明）；新消费方读 content。 */
  homework_type: string
  content?: string | null
  assigned_date: string
  due_date?: string | null
  revision: number
  status: string
  /** E2 / #25 来源试卷与订正快照元数据 */
  source?: string | null
  source_paper_version_id?: number | null
  source_exam_event_id?: number | null
  source_exam_name?: string | null
  source_exam_date?: string | null
  correction_mode?: string | null
  source_paper_version_no?: number | null
  source_paper_revision?: number | null
  source_paper_variant?: string | null
  has_correction_items?: boolean
  snapshot_version?: number | null
  paper_regraded?: boolean
  expected_members: HomeworkPersonBrief[]
  submissions: HomeworkSubmissionOut[]
  removed_correction_students?: HomeworkRemovedCorrectionStudent[]
}

export interface HomeworkDashboardGroup extends HomeworkRateStats {
  /** 周聚合 = 该周周一 ISO 日期；月聚合 = 月首 ISO 日期。 */
  label: string
  assignments: number
  negative_count?: number
}


export interface HomeworkDashboardResponse {
  metadata: ResponseMetadata
  group_by: string
  /** 日维度聚合口径（后端固定 'day'；区别于预警的事件口径）。 */
  basis: string
  groups: HomeworkDashboardGroup[]
}

export interface HomeworkStudentEvent {
  assignment_id: number
  assigned_date: string
  subject: string
  /** @deprecated 兼容保留：值 = content 或旧种类（历史说明）；新消费方读 content。 */
  homework_type: string
  content?: string | null
  status: string
  evaluation?: string | null
  /** 批次归属域（'homeroom' | 'teaching'）；与当前工作台域不同 =
   * 跨域共享行（2026-10-24 单账本口径），前端标「班主任侧/教学侧」。 */
  data_domain?: string | null
}

/** 学生连续缺交；没有缺交/请假记录的批次按已交处理。 */
export interface HomeworkStudentStreaks {
  current_missing_streak: number | null
  streak_basis: string
  longest_missing_streak: number
}

/** 冲突日里同一天同学科的两侧批次（2026-10-24：一侧缺交另一侧已交，
 * 连缺按已交处理并单列提示人工核实）。 */
export interface HomeworkConflictBatch {
  assignment_id: number
  /** @deprecated 兼容保留：值 = content 或旧种类（历史说明）；新消费方读 content。 */
  homework_type: string
  content?: string | null
  data_domain: string
  status: string
}

export interface HomeworkConflictDay {
  date: string
  subject: string
  batches: HomeworkConflictBatch[]
}

export interface HomeworkStudentResponse {
  metadata: ResponseMetadata
  person_id: PersonId
  name: string | null
  events: HomeworkStudentEvent[]
  streaks: HomeworkStudentStreaks
  conflicts?: HomeworkConflictDay[]
}

export interface HomeworkRecentMissing {
  assignment_id: number
  assigned_date: string
  subject: string
  /** @deprecated 兼容保留：值 = content 或旧种类（历史说明）；新消费方读 content。 */
  homework_type: string
  content?: string | null
}

/** C2/#15：近 N 天窗口统计（按批口径；无登记与零缺交分开）。 */
export interface HomeworkWindowStats {
  days: number
  missing_count: number
  /** 应交且未豁免的批次数（分母）；0 = 窗口内无应交登记。 */
  opportunities: number
  /** 缺交率 = 缺交批次 / 机会批次；无登记（opportunities=0）时为 null。 */
  missing_rate: number | null
  /** 窗口内最近一次有应交批次的日期；无登记为 null。 */
  last_record_date: string | null
  registered: boolean
}

export interface HomeworkWarningStudent {
  person_id: PersonId
  name: string | null
  missing_count: number
  current_streak: number | null
  streak_basis: string
  /** 连续口径：班主任按学科、教学按作业种类分别计算。 */
  streak_subject?: string | null
  streak_homework_type?: string | null
  recent_missing: HomeworkRecentMissing[]
  /** 2026-10-24：两侧同日同学科登记打架的冲突日（已按已交处理）。 */
  conflicts?: { date: string; subject: string }[]
  /** C2/#15：近 7/30 天次数、机会数、比例与最近记录日期（按批，与全期口径一致）。 */
  recent_7d?: HomeworkWindowStats | null
  recent_30d?: HomeworkWindowStats | null
}

export interface HomeworkAuxWarningStudent {
  person_id: PersonId
  name: string | null
  count: number
  dates: string[]
  details: string[]
}

/** 预警响应（basis='events'：按收交事件逐次统计，非按日折算）。 */
export interface HomeworkWarningsResponse {
  metadata: ResponseMetadata
  basis: string
  min_missing: number
  min_streak?: number | null
  students: HomeworkWarningStudent[]
  quality: HomeworkAuxWarningStudent[]
  forgot: HomeworkAuxWarningStudent[]
  /** C2/#15：窗口统计口径说明（按批、无登记与零缺交分开）。 */
  window_note?: string
}

export interface HomeworkWarningDismissPayload {
  mode: WorkspaceMode
  academic_year_id?: number
  class_id?: number
  teaching_class_id?: number
  subject?: string
  person_id: PersonId
  warning_kind?: string
  dismiss_date?: string
}

export interface HomeworkWarningDismissResponse {
  ok: boolean
  person_id: PersonId
  warning_kind: string
  dismissed_date: string
}

export interface HomeworkCorrelationPair {
  person_id: PersonId
  name: string | null
  /** x = 作业提交率（0..1）。 */
  x: number
  /** y = 名次（数值越小名次越好）。 */
  y: number
}

export interface HomeworkCorrelationResponse {
  metadata: ResponseMetadata
  pairs: HomeworkCorrelationPair[]
  n: number
  /** n<5 或零方差 → null（不可计算），caveats 注明；绝不编造数值。 */
  r: number | null
  /** submit_up_rank_up / submit_up_rank_down；r 为 null 时为 null。 */
  direction: string | null
  caveats: string[]
}

// ────────────────────────── P2-C1 作业×成绩相关性（诊断） ──────────────────────────

export interface DiagnosisCorrelationLayer {
  key: string
  label: string
  /** 该层有成绩（可归段）的学生数。 */
  eligible_n: number
  /** 入样本配对数。 */
  n: number
  /** 有成绩但因作业分母不可得被排除的人数。 */
  excluded_no_homework: number
  /** excluded_no_homework / eligible_n；eligible_n=0 时为 null。 */
  denominator_unknown_share: number | null
  /** 不可计算层恒为 null（n<8 / 零方差 / 分母未知占比>50%），绝不编造。 */
  r: number | null
  rho: number | null
  status: 'ok' | 'not_computable'
  reason: string | null
}

export interface DiagnosisCorrelationPair {
  person_id: PersonId
  name: string | null
  /** x = 窗口内作业提交率（0..1，例外登记口径）。 */
  x: number
  /** y = metric 对应成绩分数（缺考不转 0，缺考者不入样本）。 */
  y: number
  /** 该场学校段位（high_score/critical/weak）；名次不可得为 null。 */
  band: string | null
}

export interface DiagnosisCorrelationResponse {
  calc_version: string
  metadata: ResponseMetadata
  exam_name: string
  exam_date: string | null
  window_days: number
  /** 窗口起止自然日：[window_start, window_end]（window_end=考试日−1）。 */
  window_start: string | null
  window_end: string | null
  metric: string
  metric_label: string
  metric_kind: string
  /** X 侧作业学科过滤；null = 作用域内全部作业。 */
  homework_subject: string | null
  status: 'ok' | 'not_computable'
  /** exam_date_missing / no_valid_exam_score（结构性不可算）。 */
  missing_reason: string | null
  /** 全班层配对数（与 pairs.length 一致）。 */
  n: number
  r: number | null
  rho: number | null
  /** submit_up_score_up / submit_up_score_down；r 为 null 时为 null。 */
  direction: string | null
  pairs: DiagnosisCorrelationPair[]
  /** all / high_score / critical / weak 四层（teaching 域段位层 band_unavailable）。 */
  layers: Record<string, DiagnosisCorrelationLayer>
  sample: {
    roster_n: number
    exam_score_n: number
    paired_n: number
    excluded_no_exam_score: number
    excluded_no_homework: number
    /** 应交快照为空被整批剔除的批次个数。 */
    excluded_batches_denominator_unknown: number
    layers: Record<string, Pick<DiagnosisCorrelationLayer, 'eligible_n' | 'n' | 'excluded_no_homework' | 'status' | 'reason'>>
  }
  caveats: string[]
  /** 方向与指标含义解释 + 「相关性不构成因果或提分保证」。 */
  note: string
}

export interface HomeworkSemesterEntry {
  /** auto 推导条目无 id（null）：只读展示，不可编辑/设当前。 */
  id: number | null
  name: string
  start_date: string
  end_date: string
  is_current: boolean
  /** auto = 按日期自动推导；manual = 手工维护。 */
  mode: string
}

export interface HomeworkSemestersResponse {
  academic_year_id: number
  academic_year_name: string
  /** true = 该学年无手工数据，列表为自动推导（条目 id=null）。 */
  auto: boolean
  semesters: HomeworkSemesterEntry[]
}

/** POST /semesters/{id}/restore-auto 的响应：丢弃手工日期前后的对比。 */
export interface HomeworkSemesterRestoreResponse {
  restored: boolean
  before: HomeworkSemesterEntry
  after: HomeworkSemesterEntry[]
}

export interface HomeworkSemesterCurrentResponse {
  id: number
  academic_year_id: number
  is_current: boolean
}

export interface CurrentSemester {
  id: number | null
  academic_year_id: number
  academic_year_name: string
  name: string
  start_date: string
  end_date: string
  mode: string
}

/** GET /api/v1/homework/current-semester: 全应用唯一的当前学期。 */
export function homeworkCurrentSemester(): Promise<CurrentSemester> {
  return request<CurrentSemester>(`${API_V1_BASE}/homework/current-semester`)
}

/** DELETE 409 冲突清单条目：该批次上有后续评价编辑的人。 */
export interface HomeworkRevokeConflict {
  person_id: PersonId
  name: string | null
  submission_status: string
  updated_at: string | null
}

/** preview 422（同班同名歧义）候选条目：用学号或 person_id 消歧。 */
export interface HomeworkAmbiguityCandidate {
  person_id: PersonId
  name: string | null
  alias: string | null
}

/** POST /api/v1/homework/preview（零写入解析，token 化；existing_batches 提示同日既有批次）。 */
export function homeworkPreview(req: HomeworkPreviewRequest): Promise<HomeworkPreviewResponse> {
  return request<HomeworkPreviewResponse>(`${API_V1_BASE}/homework/preview`, {
    method: 'POST',
    body: JSON.stringify(req),
  })
}

/** POST /api/v1/homework/confirm（token 单次消费 + 成员漂移校验；同 token 重试幂等）。 */
export function homeworkConfirm(token: string): Promise<HomeworkConfirmResponse> {
  return request<HomeworkConfirmResponse>(`${API_V1_BASE}/homework/confirm`, {
    method: 'POST',
    body: JSON.stringify({ token }),
  })
}

/** GET /api/v1/homework/assignments（assigned_date 降序分页；含 rate_unavailable 标注）。 */
export function homeworkAssignmentsList(
  mode: WorkspaceMode,
  q: HomeworkScopeQuery & {
    subject?: string
    homework_type?: string
    from_date?: string
    to_date?: string
    limit?: number
    offset?: number
  } = {},
): Promise<HomeworkAssignmentListResponse> {
  return request<HomeworkAssignmentListResponse>(
    withQuery(`${API_V1_BASE}/homework/assignments`, { mode, ...q }),
  )
}

/** GET /api/v1/homework/assignments/{id}（详情；跨域共享批次返回读域投影成员）。 */
export function homeworkAssignmentDetail(
  assignmentId: number,
  mode: WorkspaceMode,
  q: HomeworkScopeQuery = {},
): Promise<HomeworkAssignmentDetail> {
  return request<HomeworkAssignmentDetail>(
    withQuery(`${API_V1_BASE}/homework/assignments/${encodeURIComponent(String(assignmentId))}`, {
      mode,
      ...q,
    }),
  )
}

/** PATCH /api/v1/homework/assignments/{id}（逐行 upsert + revision 乐观锁；旧版 409）。 */
export function homeworkPatchAssignment(
  assignmentId: number,
  mode: WorkspaceMode,
  req: HomeworkPatchRequest,
  q: HomeworkScopeQuery = {},
): Promise<HomeworkPatchResponse> {
  return request<HomeworkPatchResponse>(
    withQuery(`${API_V1_BASE}/homework/assignments/${encodeURIComponent(String(assignmentId))}`, {
      mode,
      ...q,
    }),
    { method: 'PATCH', body: JSON.stringify(req) },
  )
}

/** DELETE /api/v1/homework/assignments/{id}（2026-10-26 起物理删除，不留撤销记录；有后续评价编辑 → 409 conflicts 清单）。 */
export function homeworkDeleteAssignment(
  assignmentId: number,
  mode: WorkspaceMode,
  q: HomeworkScopeQuery = {},
): Promise<HomeworkDeleteResponse> {
  return request<HomeworkDeleteResponse>(
    withQuery(`${API_V1_BASE}/homework/assignments/${encodeURIComponent(String(assignmentId))}`, {
      mode,
      ...q,
    }),
    { method: 'DELETE' },
  )
}

/** GET /api/v1/homework/dashboard（按日/周/月聚合；仅计有可靠分母的批次）。 */
export function homeworkDashboard(
  mode: WorkspaceMode,
  q: HomeworkScopeQuery & { subject?: string; homework_type?: string } = {},
  groupBy: 'day' | 'week' | 'month' = 'month',
): Promise<HomeworkDashboardResponse> {
  return request<HomeworkDashboardResponse>(
    withQuery(`${API_V1_BASE}/homework/dashboard`, { mode, group_by: groupBy, ...q }),
  )
}

/** GET /api/v1/homework/students/{person_id}（学生事件流 + streaks，画像页消费；越界 404）。 */
export function homeworkStudentEvents(
  personId: PersonId,
  mode: WorkspaceMode,
  q: HomeworkScopeQuery & { all_history?: boolean } = {},
): Promise<HomeworkStudentResponse> {
  return request<HomeworkStudentResponse>(
    withQuery(`${API_V1_BASE}/homework/students/${encodeURIComponent(String(personId))}`, {
      mode,
      ...q,
    }),
  )
}

/** GET /api/v1/homework/warnings（缺交预警时间轴，事件口径 basis='events'）。 */
export function homeworkWarnings(
  mode: WorkspaceMode,
  q: HomeworkScopeQuery & { min_missing?: number; min_streak?: number; subject?: string; homework_type?: string; date_from?: string; date_to?: string } = {},
): Promise<HomeworkWarningsResponse> {
  return request<HomeworkWarningsResponse>(withQuery(`${API_V1_BASE}/homework/warnings`, { mode, ...q }))
}

/** POST /api/v1/homework/warnings/dismiss（人工解除作业预警，记录跟进日志）。 */
export function dismissHomeworkWarning(
  payload: HomeworkWarningDismissPayload,
): Promise<HomeworkWarningDismissResponse> {
  return request<HomeworkWarningDismissResponse>(`${API_V1_BASE}/homework/warnings/dismiss`, {
    method: 'POST',
    body: JSON.stringify({
      ...payload,
      warning_kind: payload.warning_kind ?? 'quality',
    }),
  })
}

/** GET /api/v1/homework/correlation（成绩 × 作业 Pearson 描述统计；绝不表述为因果）。 */
export function homeworkCorrelation(
  mode: WorkspaceMode,
  q: HomeworkScopeQuery & {
    subject: string
    exam_name: string
    homework_type?: string
    /** 仅 homeroom 口径生效：Y = 指定 total_type 总分名次（默认主三门）。 */
    total_type?: string
  },
): Promise<HomeworkCorrelationResponse> {
  return request<HomeworkCorrelationResponse>(withQuery(`${API_V1_BASE}/homework/correlation`, { mode, ...q }))
}

/** Personal analysis: same student, subject, year and grade across exams. */
export function studentHomeworkAnalysis(
  mode: WorkspaceMode,
  q: HomeworkScopeQuery & { subject?: string; window_days: 14 | 30; grade?: number;
    person_id?: number; end_exam_name?: string; homework_type?: string;
    /** C2/#15：fixed（默认，考前 N 天）| between_exams（上一次考试次日至本次考试前）。 */
    window_mode?: 'fixed' | 'between_exams' },
): Promise<import('./student-homework').StudentHomeworkResponse> {
  return request(withQuery(`${API_V1_BASE}/${mode}/diagnosis/homework-students`, { ...q }))
}

/* ------------------------------------------------------------------ */
/* 个人作业与成绩分析（全科并列，学生档案页专用，2026-10-22）            */
/* ------------------------------------------------------------------ */

/** 逐场观察点：achievement 口径按学科分——语数英/高一=100×(1−百分位)（前%），
 *  六选科（高二/三）=等级分；submission_rate 为 0–1；window_start/window_end
 *  为该场提交率统计区间（含头不含尾）。 */
export interface HomeworkSubjectPoint {
  exam_key: string
  exam_name: string
  exam_date: string | null
  grade: number | null
  basis: 'grade_percentile' | 'grade_score' | null
  raw_score: number | null
  achievement: number | null
  percentile: number | null
  submission_rate: number | null
  submitted: number | null
  eligible: number | null
  pair_reason: string | null
  window_start: string | null
  window_end: string | null
}

export interface HomeworkSubjectSeries {
  subject: string
  /** 有效配对场数（pair_reason 为空）与全部考试场数。 */
  paired_n: number
  total_n: number
  timeline: HomeworkSubjectPoint[]
}

export interface StudentHomeworkSubjectsResponse {
  person_id: number
  name: string | null
  window_days: number
  /** 提交率窗口模式：between_exams（默认，两次考试之间）| fixed（考前 N 天）。 */
  window_mode: string
  /** 规范学科序（语数英在前），仅含有考试记录的学科。 */
  subjects: HomeworkSubjectSeries[]
  note: string
}

/** GET /api/v1/homeroom/diagnosis/homework-student-subjects（单生全科，一次请求）。 */
export function studentHomeworkSubjects(
  q: {
    person_id: number
    window_days?: 14 | 30
    window_mode?: 'fixed' | 'between_exams'
    academic_year_id?: string | number
  },
): Promise<StudentHomeworkSubjectsResponse> {
  return request(withQuery(`${API_V1_BASE}/homeroom/diagnosis/homework-student-subjects`, { ...q }))
}

/** Legacy cross-sectional class analysis, retained for existing consumers. */
export function diagnosisCorrelation(
  mode: WorkspaceMode,
  q: HomeworkScopeQuery & {
    exam_name: string
    /** 14 | 30（后端 422 白名单）。 */
    window_days: 14 | 30
    /** homeroom 缺省 total:主三门（与 AI 工具统一，2026-09-29）；teaching 恒钉任教学科。 */
    metric?: string
    /** X 侧作业学科过滤（teaching 恒钉任教学科，可不传）。 */
    subject?: string
    homework_type?: string
  },
): Promise<DiagnosisCorrelationResponse> {
  const domain = mode === 'teaching' ? 'teaching' : 'homeroom'
  return request<DiagnosisCorrelationResponse>(
    withQuery(`${API_V1_BASE}/${domain}/diagnosis/correlation`, { ...q }),
  )
}

/** GET /api/v1/homework/semesters（auto=true 时条目为按学年日期二分的推导值，id=null）。 */
export function homeworkSemesters(academicYearId?: number): Promise<HomeworkSemestersResponse> {
  return request<HomeworkSemestersResponse>(
    withQuery(`${API_V1_BASE}/homework/semesters`, { academic_year_id: academicYearId }),
  )
}

/** POST /api/v1/homework/semesters（同学年重名/日期重叠 → 422 中文 detail）。 */
export function homeworkCreateSemester(req: {
  academic_year_id: number
  name: string
  start_date: string
  end_date: string
}): Promise<HomeworkSemestersResponse> {
  return request<HomeworkSemestersResponse>(`${API_V1_BASE}/homework/semesters`, {
    method: 'POST',
    body: JSON.stringify(req),
  })
}

/** 统计排除名册条目（ADR-023）：excluded=缺交不计看板/排行/预警，明细保留。 */
export interface HomeworkStatsExclusionEntry {
  person_id: PersonId
  name: string | null
  alias: string | null
  excluded: boolean
}

export interface HomeworkStatsExclusionResponse {
  metadata: ResponseMetadata
  data_domain: string
  class_ref_id: number
  entries: HomeworkStatsExclusionEntry[]
}

/** GET /api/v1/homework/stats-exclusion（当前班名册与排除状态）。 */
export function homeworkStatsExclusion(
  mode: WorkspaceMode,
  q: HomeworkScopeQuery = {},
): Promise<HomeworkStatsExclusionResponse> {
  return request<HomeworkStatsExclusionResponse>(
    withQuery(`${API_V1_BASE}/homework/stats-exclusion`, { mode, ...q }),
  )
}

/** PUT /api/v1/homework/stats-exclusion（开/关一人；幂等，业务记录永不删除）。 */
export function homeworkStatsExclusionSet(req: {
  mode: WorkspaceMode
  academic_year_id?: number
  class_id?: number
  teaching_class_id?: number
  person_id: PersonId
  excluded: boolean
}): Promise<HomeworkStatsExclusionResponse> {
  return request<HomeworkStatsExclusionResponse>(`${API_V1_BASE}/homework/stats-exclusion`, {
    method: 'PUT',
    body: JSON.stringify(req),
  })
}

/** PUT /api/v1/homework/semesters/{id}（改过即转手工模式；可经 restore-auto 回自动）。 */
export function homeworkUpdateSemester(
  semesterId: number,
  req: { name?: string; start_date?: string; end_date?: string },
): Promise<HomeworkSemestersResponse> {
  return request<HomeworkSemestersResponse>(
    `${API_V1_BASE}/homework/semesters/${encodeURIComponent(String(semesterId))}`,
    { method: 'PUT', body: JSON.stringify(req) },
  )
}

/** POST /api/v1/homework/semesters/{id}/restore-auto（丢弃手工日期回自动推导）。 */
export function homeworkRestoreAutoSemester(semesterId: number): Promise<HomeworkSemesterRestoreResponse> {
  return request<HomeworkSemesterRestoreResponse>(
    `${API_V1_BASE}/homework/semesters/${encodeURIComponent(String(semesterId))}/restore-auto`,
    { method: 'POST' },
  )
}

/** PUT /api/v1/homework/semesters/{id}/current（重复设同一条 → 422，不 500）。 */
export function homeworkSetCurrentSemester(semesterId: number): Promise<HomeworkSemesterCurrentResponse> {
  return request<HomeworkSemesterCurrentResponse>(
    `${API_V1_BASE}/homework/semesters/${encodeURIComponent(String(semesterId))}/current`,
    { method: 'PUT' },
  )
}

/**
 * 从 DELETE 批次的 409 错误体读删除冲突清单（形状不符/无条目返回 null，
 * 由页面回退通用文案；readImportConflicts 同款宽容模式）。
 */
export function readHomeworkRevokeConflicts(err: unknown): HomeworkRevokeConflict[] | null {
  if (!(err instanceof ApiV1Error) || err.body == null) return null
  const raw: unknown = err.body.conflicts
  if (!Array.isArray(raw)) return null
  const list: HomeworkRevokeConflict[] = []
  for (const item of raw) {
    if (typeof item !== 'object' || item === null) continue
    const o = item as Record<string, unknown>
    if (typeof o.person_id !== 'number' && !(typeof o.person_id === 'string' && o.person_id !== '')) continue
    list.push({
      person_id: o.person_id,
      name: typeof o.name === 'string' ? o.name : null,
      submission_status: typeof o.submission_status === 'string' ? o.submission_status : '',
      updated_at: typeof o.updated_at === 'string' ? o.updated_at : null,
    })
  }
  return list.length > 0 ? list : null
}

/**
 * 从 preview 的 422 错误体宽容读取同名歧义候选清单（契约 §1.1：同班同名 → 422 列候选，
 * 学号优先消歧）。形状不符/无条目返回 null。
 */
export function readHomeworkAmbiguityCandidates(err: unknown): HomeworkAmbiguityCandidate[] | null {
  if (!(err instanceof ApiV1Error) || err.body == null) return null
  const raw: unknown = err.body.candidates
  if (!Array.isArray(raw)) return null
  const list: HomeworkAmbiguityCandidate[] = []
  for (const item of raw) {
    if (typeof item !== 'object' || item === null) continue
    const o = item as Record<string, unknown>
    if (typeof o.person_id !== 'number' && !(typeof o.person_id === 'string' && o.person_id !== '')) continue
    list.push({
      person_id: o.person_id,
      name: typeof o.name === 'string' ? o.name : null,
      alias: typeof o.alias === 'string' ? o.alias : null,
    })
  }
  return list.length > 0 ? list : null
}

/* ------------------------------------------------------------------ */
/* P6 冻结导出（契约 docs/contracts/p6-ai-mcp.md §1）                  */
/* ------------------------------------------------------------------ */

/**
 * POST /api/v1/chat/sessions 请求体：只携带 mode + 资源 ID（契约 §0 红线：
 * scope 由服务端重新解析冻结，绝不信任客户端提交的成员/学科清单）。
 * subject 缺省由服务端按教师任教配置推导；多学科教学时后端 422 要求显式。
 */
export interface ChatSessionCreateRequest {
  mode: WorkspaceMode
  academic_year_id?: number
  /** homeroom：行政班；缺省 = 教师绑定班（服务端解析）。 */
  class_id?: number
  /** teaching：教学班；缺省 = 全部所教班并集。 */
  teaching_class_id?: number
  /** teaching：任教学科；仅多学科教师需显式携带。 */
  subject?: string
}

/**
 * 会话作用域快照的对外投影（契约 §1）：含 cohort_size 人数摘要，**绝不含
 * member_person_ids 成员明单**——名单明细只能由模型经 search_students 等
 * 只读工具按需查询，接口层不泄露名单。
 */
export interface ChatScopeInfo {
  mode: WorkspaceMode
  data_domain: DataDomain
  academic_year_id?: number | null
  class_ids: number[]
  subject?: string | null
  link_id?: number | null
  link_version?: number | null
  /** 快照冻结时间（服务端生成；不参与漂移判定）。 */
  as_of: string
  cohort_size: number
}

export interface ChatSessionResponse {
  session_id: number
  scope: ChatScopeInfo
}

export interface ChatCloseResponse {
  session_id: number
  status: string
}

/** POST /api/v1/chat/sessions（无模型 Key → 409 workspace_not_configured，不半开） */
export function createChatSession(req: ChatSessionCreateRequest): Promise<ChatSessionResponse> {
  return request<ChatSessionResponse>(`${API_V1_BASE}/chat/sessions`, {
    method: 'POST',
    body: JSON.stringify(req),
  })
}

/** GET /api/v1/chat/sessions/{id}（快照核对用；对外投影不含成员明单） */
export function getChatSession(sessionId: number): Promise<ChatSessionResponse> {
  return request<ChatSessionResponse>(
    `${API_V1_BASE}/chat/sessions/${encodeURIComponent(String(sessionId))}`,
  )
}

/** POST /api/v1/chat/sessions/{id}/close（显式关闭；重复关闭幂等） */
export function closeChatSession(sessionId: number): Promise<ChatCloseResponse> {
  return request<ChatCloseResponse>(
    `${API_V1_BASE}/chat/sessions/${encodeURIComponent(String(sessionId))}/close`,
    { method: 'POST' },
  )
}

/* ------------------------------------------------------------------ */
/* Q10 跨域冲突规范值确认（契约 docs/contracts/p3-imports-analysis.md §1.6） */
/**
 * 会话历史消息条目（契约 §0.1 Q03：服务端 ChatMessage 持久化，刷新恢复以
 * 服务端为准；role 限用户/助手两态，工具事件不在对外投影内）。
 */
export interface ChatMessageItem {
  id: number
  role: 'user' | 'assistant'
  content: string
  created_at: string
}

/** GET /api/v1/chat/sessions/{id}/messages（服务端历史；范围漂移 → 409，历史保留只读禁复用） */
export function getChatMessages(sessionId: number): Promise<{ messages: ChatMessageItem[] }> {
  return request<{ messages: ChatMessageItem[] }>(
    `${API_V1_BASE}/chat/sessions/${encodeURIComponent(String(sessionId))}/messages`,
  )
}


export interface ExamResolution {
  candidates: Array<{id: number; exam_name: string; grade: number | null; dates: string[]; sources: string[]}>
  selected: number | null; requires_choice: boolean; message: string
}
export interface ExamMergePreview {
  token: string; source: ManagedExam; target: ManagedExam; message: string
  differences: Array<{person_id: number; name?: string | null; subject: string | null; fields: Record<string, {own: number | null; other: number | null}>}>
}
export function previewExamMerge(mode: WorkspaceMode, body: {academic_year_id?: number; class_id?: number; source_event_id: number; target_event_id: number}): Promise<ExamMergePreview> {
  return request(`/api/v1/${mode}/exams/merge-preview`, {method: 'POST', body: JSON.stringify(body)})
}
export function confirmExamMerge(mode: WorkspaceMode, body: {token: string; confirm_name: string; accept_conflicts: boolean}): Promise<{success: boolean; event_id: number}> {
  return request(`/api/v1/${mode}/exams/merge-confirm`, {method: 'POST', body: JSON.stringify(body)})
}

export interface MetricFillPreview {token: string; exam_name: string; source_domain: string; changes: Record<string, number>}
export function previewMetricFill(mode: WorkspaceMode, body: {academic_year_id?: number; class_id?: number; fact_id: number}): Promise<MetricFillPreview> {
  return request(`/api/v1/${mode}/exams/metric-fill-preview`, {method:'POST', body:JSON.stringify(body)})
}
export function confirmMetricFill(mode: WorkspaceMode, body: {token: string; confirm_name: string}): Promise<{success: boolean}> {
  return request(`/api/v1/${mode}/exams/metric-fill-confirm`, {method:'POST', body:JSON.stringify(body)})
}

// ───────────── B4 目标线（#11）：可选目标线与跨线迁移 ─────────────

export type GoalMetric = 'grade_score' | 'percent_rank' | 'raw_score'
export type GoalSource = 'school' | 'teacher'

/** 单个版本行（历史版本同形状；当前版本另带 history_count/history）。 */
export interface GoalLineVersion {
  id: number
  lineage_key: string
  version_no: number
  data_domain: WorkspaceMode
  academic_year_id: number | null
  subject: string | null
  metric: GoalMetric
  line_value: number
  band_width: number
  direction: 'higher_better' | 'lower_better'
  source: GoalSource
  source_note: string | null
  grade: number | null
  class_ids: number[] | null
  valid_from: string | null
  valid_to: string | null
  enabled: boolean
  created_at: string | null
}

export interface GoalLineItem extends GoalLineVersion {
  history_count?: number
  history?: GoalLineVersion[]
}

export interface GoalDistancePoint {
  exam_key: string
  exam_name: string
  exam_date: string | null
  state: 'met' | 'critical' | 'below' | 'not_comparable'
  in_band: boolean
  value: number | null
  display_value: string | null
  delta: number | null
  distance_text: string | null
  reason: string | null
  version_no: number | null
}

export interface GoalMigration {
  label: string
  key: 'newly_met' | 'sustained_met' | 'recovered' | 'just_fell_out' | 'sustained_below'
  streak_n: number
}

export interface GoalRosterStudent {
  person_id: number
  name: string | null
  alias: string | null
  migration: GoalMigration | null
  group_reason: string | null
  distances: GoalDistancePoint[]
  evidence_key: string
}

export interface GoalEvaluation {
  lineage_key: string
  version_no: number
  enabled: boolean
  line: GoalLineVersion
  line_label: string
  applicable_n: number
  population_n: number
  excluded_population: { n: number; person_ids: number[] }
  counts: Record<string, number>
  counts_total: number
  groups: Record<string, { label: string; n: number; students: GoalRosterStudent[] }>
}

export interface GoalSummary {
  calc_version: string
  rules_version: string
  as_of: string
  data_domain: WorkspaceMode
  academic_year_id: number | null
  subject: string | null
  exam_axis: Array<{ exam_key: string; exam_name: string; exam_date: string | null }>
  lines: GoalLineItem[]
  evaluations: GoalEvaluation[]
  boundary_note: string
  note: string
}

export interface GoalStudentLine {
  lineage_key: string
  version_no: number
  enabled: boolean
  line: GoalLineVersion
  line_label: string
  /** 实际判定依据：最后一个可评估点位的版本（缺考/待生效的新版本绝不充当依据）。 */
  judged_version_no: number | null
  judged_label: string | null
  per_exam: GoalDistancePoint[]
  migration: GoalMigration | null
  last_state: string | null
  last_reason: string | null
  history: GoalLineVersion[]
}

export interface GoalStudentResponse {
  calc_version: string
  person_id: number
  data_domain: WorkspaceMode
  academic_year_id: number | null
  subject: string | null
  lines: GoalStudentLine[]
  boundary_note: string
}

export interface GoalLinePayload {
  metric: GoalMetric
  line_value: number
  band_width: number
  source: GoalSource
  source_note?: string | null
  subject?: string | null
  grade?: number | null
  class_ids?: number[] | null
  valid_from?: string | null
  valid_to?: string | null
  enabled?: boolean
}

type GoalScopeQuery = Omit<ScopeQuery, 'mode'>

const goalScope = (mode: WorkspaceMode, q: GoalScopeQuery) =>
  withQuery(`/api/v1/${mode}/diagnosis/goals`, { ...q })

/** GET /{mode}/diagnosis/goals：范围汇总（名单分组 + 计数对账 + 历次距离）。 */
export function fetchGoalSummary(mode: WorkspaceMode, q: GoalScopeQuery): Promise<GoalSummary> {
  return request(goalScope(mode, q))
}

/** GET /{mode}/diagnosis/goals/list：管理卡列表（可附历史版本）。 */
export function fetchGoalLines(mode: WorkspaceMode, q: GoalScopeQuery, includeHistory = false): Promise<{ lines: GoalLineItem[]; boundary_note: string; rules_version: string; calc_version: string }> {
  return request(withQuery(`/api/v1/${mode}/diagnosis/goals/list`, { ...q, include_history: includeHistory }))
}

/** GET /{mode}/diagnosis/goals/student：单生逐场状态（档案叠加）。 */
export function fetchStudentGoalLines(mode: WorkspaceMode, personId: number, q: GoalScopeQuery): Promise<GoalStudentResponse> {
  return request(withQuery(`/api/v1/${mode}/diagnosis/goals/student`, { ...q, person_id: personId }))
}

/** POST /{mode}/diagnosis/goals：新建（版本 1）。 */
export function createGoalLine(mode: WorkspaceMode, q: GoalScopeQuery, body: GoalLinePayload): Promise<GoalLineVersion> {
  return request(goalScope(mode, q), { method: 'POST', body: JSON.stringify(body) })
}

/** PUT /{mode}/diagnosis/goals/{id}：修改（追加新版本，旧版本保留）。 */
export function updateGoalLine(mode: WorkspaceMode, lineId: number, q: GoalScopeQuery, body: GoalLinePayload): Promise<GoalLineVersion> {
  return request(withQuery(`/api/v1/${mode}/diagnosis/goals/${lineId}`, { ...q }), { method: 'PUT', body: JSON.stringify(body) })
}

/** POST /{mode}/diagnosis/goals/{id}/enabled：停用/启用（追加版本）。 */
export function setGoalLineEnabled(mode: WorkspaceMode, lineId: number, q: GoalScopeQuery, enabled: boolean): Promise<GoalLineVersion> {
  return request(withQuery(`/api/v1/${mode}/diagnosis/goals/${lineId}/enabled`, { ...q }), { method: 'POST', body: JSON.stringify({ enabled }) })
}

/** GET /{mode}/diagnosis/goals/{id}/history：版本历史。 */
export function fetchGoalLineHistory(mode: WorkspaceMode, lineId: number, q: GoalScopeQuery): Promise<{ lineage_key: string; versions: GoalLineVersion[]; boundary_note: string }> {
  return request(withQuery(`/api/v1/${mode}/diagnosis/goals/${lineId}/history`, { ...q }))
}

/** POST /{mode}/diagnosis/goals/{personId}/follow-ups：把名单中的学生转为跟进。 */
export function createGoalFollowUp(mode: WorkspaceMode, personId: number, q: GoalScopeQuery, body: { lineage_key: string; evidence_key: string; measures: string; review_date: string }): Promise<{ id: number; status: string; lineage_key: string }> {
  return request(withQuery(`/api/v1/${mode}/diagnosis/goals/${personId}/follow-ups`, { ...q }), { method: 'POST', body: JSON.stringify(body) })
}

export interface ParentStudentReport {
  audience: 'parent'
  name: string | null
  as_of: string
  exams: Array<{
    date: string | null
    subjects: Array<{ subject: string; score: number | null; grade_score: number | null; recorded: boolean }>
  }>
  homework: { days: number; recorded_batches: number; missing_batches: number }
  suggestions: string[]
}

export function fetchParentStudentReport(
  mode: WorkspaceMode, personId: number, scope: NoteScopeQuery, signal: AbortSignal,
): Promise<ParentStudentReport> {
  return request(withQuery(`${API_V1_BASE}/${mode}/diagnosis/parent-report`, {
    ...scope, person_id: personId,
  }), { signal, cache: 'no-store' })
}

export interface StudentProfileAttention {
  anchor_exam: AttentionQueueResponse['anchor_exam']
  sources: AttentionQueueSource[]
  follow_up_summary: AttentionQueueItem['follow_up_summary'] | null
  next_step: string | null
  last_measure: { text: string; date: string } | null
}

export function fetchStudentProfileAttention(
  mode: WorkspaceMode, personId: number, scope: NoteScopeQuery, signal: AbortSignal, examKey?: string,
): Promise<StudentProfileAttention> {
  return request(withQuery(`${API_V1_BASE}/${mode}/diagnosis/profile-attention`, {
    ...scope, person_id: personId, exam_key: examKey,
  }), { signal, cache: 'no-store' })
}

export function fetchTeacherStudentReport<T>(
  mode: WorkspaceMode, personId: number, scope: NoteScopeQuery, examKey: string | null, signal: AbortSignal,
): Promise<T> {
  return request(withQuery(`${API_V1_BASE}/${mode}/diagnosis/report`, {
    ...scope, person_id: personId, exam_name: examKey ?? undefined,
  }), { signal, cache: 'no-store' })
}

/* ------------------------------------------------------------------ */
/* E2 / #25 从试卷或个人错题布置订正、冻结题单快照与重新核分差异同步    */
/* ------------------------------------------------------------------ */

export type HomeworkCorrectionMode = 'personal_loss' | 'selected_units' | 'full_paper'
export type HomeworkCorrectionItemStatus = 'pending' | 'corrected' | 'still_wrong'

export interface HomeworkCorrectionPaperUnit {
  unit_id: string
  unit_kind: string
  label: string
  question_no: string | null
  sub_no: string | null
  max_points: number | null
  scoring_mode: string | null
  primary_kp: string | null
}

export interface HomeworkCorrectionExistingBatch {
  assignment_id: number
  content: string
  assigned_date: string
  correction_mode: string | null
  source_paper_revision: number | null
  revision: number
}

export interface HomeworkCorrectionPaperSummary {
  id: number
  exam_event_id: number | null
  exam_name: string
  exam_date: string | null
  paper_variant: string
  version_no: number
  revision_counter: number
  student_count: number
  units: HomeworkCorrectionPaperUnit[]
  existing_correction_batches: HomeworkCorrectionExistingBatch[]
}

export interface HomeworkCorrectionPapersResponse {
  teaching_class_id: number
  class_label: string
  subject: string
  papers: HomeworkCorrectionPaperSummary[]
}

export interface HomeworkCorrectionPreviewRequest {
  teaching_class_id: number
  academic_year_id?: number
  subject?: string
  paper_version_id: number
  correction_mode: HomeworkCorrectionMode
  unit_ids?: string[]
  identity_ids?: number[]
  include_zero_loss?: boolean
  content?: string
  assigned_date: string
  due_date?: string
  initial_status?: 'missing' | 'submitted'
  expected_revision_counter?: number
}

export interface HomeworkCorrectionPreviewItem {
  unit_id: string
  unit_kind: string
  item_id: string | null
  group_key: string | null
  member_labels: string[]
  label: string
  question_no: string | null
  sub_no: string | null
  paper_path: string | null
  page_label: string | null
  question_type: string | null
  scoring_mode: string | null
  category: string
  status: string
  status_label: string
  score: number | null
  max_points: number | null
  loss: number | null
  is_lost: boolean
  raw_answer: string | null
  reference_answer: string | null
  primary_kp: string | null
  secondary_kps: string[]
}

export interface HomeworkCorrectionPreviewStudent {
  identity_id: number
  student_key: string
  student_name: string
  student_id_text: string | null
  teaching_class_id: number
  class_label: string
  item_count: number
  lost_unit_count: number
  loss_sum: number | null
  items: HomeworkCorrectionPreviewItem[]
}

export interface HomeworkCorrectionExcludedStudent {
  identity_id: number | null
  student_key: string
  student_name: string
  student_id_text: string | null
  teaching_class_id: number
  class_label: string
  exclude_reason: string
}

export interface HomeworkCorrectionPreviewResponse {
  token: string
  expires_at: string
  can_confirm: boolean
  content: string
  subject: string
  teaching_class_id: number
  assigned_date: string
  due_date: string | null
  initial_status: 'missing' | 'submitted'
  correction_mode: HomeworkCorrectionMode
  include_zero_loss: boolean
  paper_version: {
    id: number
    exam_name: string
    exam_date: string | null
    paper_variant: string
    version_no: number
    revision_counter: number
  }
  data_fingerprint: string | null
  expected_student_count: number
  excluded_student_count: number
  total_item_count: number
  students: HomeworkCorrectionPreviewStudent[]
  excluded_students: HomeworkCorrectionExcludedStudent[]
  existing_batches: HomeworkExistingBatch[]
  existing_correction_batches: HomeworkCorrectionExistingBatch[]
  warnings: string[]
}

export interface HomeworkCorrectionConfirmResponse {
  assignment_id: number
  batch_token: string
  revision: number
  snapshot_version: number
  expected_count: number
  submitted: number
  missing: number
  excused: number
  total_item_count: number
  idempotent_replay: boolean
}

export interface HomeworkCorrectionItemRecord {
  id: number
  unit_id: string
  unit_kind: string
  label: string
  question_no: string | null
  sub_no: string | null
  paper_path: string | null
  page_label: string | null
  question_type: string | null
  scoring_mode: string | null
  member_labels: string[]
  score_snapshot: number | null
  max_points_snapshot: number | null
  loss_snapshot: number | null
  category_snapshot: string | null
  status_snapshot: string | null
  status_label_snapshot: string | null
  raw_answer_snapshot: string | null
  reference_answer_snapshot: string | null
  primary_kp_snapshot: string | null
  secondary_kps: string[]
  max_points_source_snapshot: string | null
  max_points_evidence_snapshot: string | null
  source_paper_revision: number
  is_active: boolean
  removed_at_revision: number | null
  correction_status: HomeworkCorrectionItemStatus
  correction_note: string | null
  corrected_at: string | null
}

export interface HomeworkCorrectionRevisionEntry {
  snapshot_version: number
  action: string
  source_paper_revision: number
  diff_summary: Record<string, unknown>
  created_at: string | null
}

export interface HomeworkStudentCorrectionItemsResponse {
  assignment_id: number
  assignment_revision: number
  person_id: number
  name: string | null
  submission_status: string
  in_expected_members?: boolean
  removed_from_expected?: boolean
  historical_submission_status?: string | null
  evaluation: string | null
  attendance: string | null
  content: string
  assigned_date: string
  due_date: string | null
  source_paper_version_id: number | null
  source_exam_name: string | null
  source_exam_date: string | null
  correction_mode: string | null
  source_paper_version_no: number | null
  source_paper_revision: number | null
  source_paper_variant: string | null
  snapshot_version: number
  active_count: number
  corrected_count: number
  still_wrong_count: number
  pending_count: number
  removed_count: number
  items: HomeworkCorrectionItemRecord[]
  removed_items: HomeworkCorrectionItemRecord[]
  revision_history: HomeworkCorrectionRevisionEntry[]
}

export interface HomeworkCorrectionSyncDiffItem {
  unit_id: string
  label: string
  score?: number | null
  max_points?: number | null
  loss?: number | null
  score_snapshot?: number | null
  max_points_snapshot?: number | null
  correction_status?: HomeworkCorrectionItemStatus
  before?: { score: number | null; max_points: number | null; loss: number | null; label: string }
  after?: { score: number | null; max_points: number | null; loss: number | null; label: string }
}

export interface HomeworkCorrectionSyncPreviewResponse {
  token: string
  expires_at: string
  assignment_id: number
  has_changes: boolean
  from_snapshot_version: number
  from_paper_revision: number
  to_paper_revision: number
  fingerprint_changed: boolean
  reconciled_units?: Array<{
    from_unit_id: string
    to_unit_ids: string[]
    group_label: string
    reason: string
  }>
  dropped_unit_ids?: string[]
  added_students: Array<{
    person_id: number
    name: string | null
    item_count: number
    items: HomeworkCorrectionSyncDiffItem[]
  }>
  removed_students: Array<{
    person_id: number
    name: string | null
    current_submission_status: string
    will_preserve_submitted: boolean
    removed_item_count: number
    removed_items: HomeworkCorrectionSyncDiffItem[]
  }>
  student_diffs: Array<{
    person_id: number
    name: string | null
    current_submission_status: string
    added_items: HomeworkCorrectionSyncDiffItem[]
    removed_items: HomeworkCorrectionSyncDiffItem[]
    updated_items: HomeworkCorrectionSyncDiffItem[]
  }>
}

export interface HomeworkCorrectionSyncConfirmResponse {
  assignment_id: number
  revision: number
  snapshot_version: number
  source_paper_revision: number
  expected_count: number
  idempotent_replay: boolean
}

export function homeworkCorrectionPapers(q: {
  teaching_class_id: number
  academic_year_id?: number
  subject?: string
}): Promise<HomeworkCorrectionPapersResponse> {
  return request<HomeworkCorrectionPapersResponse>(
    withQuery(`${API_V1_BASE}/homework/correction/papers`, q),
  )
}

export function homeworkCorrectionPreview(
  req: HomeworkCorrectionPreviewRequest,
): Promise<HomeworkCorrectionPreviewResponse> {
  return request<HomeworkCorrectionPreviewResponse>(
    `${API_V1_BASE}/homework/correction/preview`,
    { method: 'POST', body: JSON.stringify(req) },
  )
}

export function homeworkCorrectionCancelPreview(
  token: string,
): Promise<{ success: boolean; already_cancelled: boolean; status: string }> {
  return request(
    `${API_V1_BASE}/homework/correction/preview/${encodeURIComponent(token)}/cancel`,
    { method: 'POST' },
  )
}

export function homeworkCorrectionConfirm(
  token: string,
): Promise<HomeworkCorrectionConfirmResponse> {
  return request<HomeworkCorrectionConfirmResponse>(
    `${API_V1_BASE}/homework/correction/confirm`,
    { method: 'POST', body: JSON.stringify({ token }) },
  )
}

export function homeworkStudentCorrectionItems(
  assignmentId: number,
  personId: PersonId,
  mode: WorkspaceMode,
  scopeQ: HomeworkScopeQuery,
): Promise<HomeworkStudentCorrectionItemsResponse> {
  return request<HomeworkStudentCorrectionItemsResponse>(
    withQuery(
      `${API_V1_BASE}/homework/assignments/${assignmentId}/students/${encodeURIComponent(String(personId))}/correction-items`,
      { mode, ...scopeQ },
    ),
  )
}

export function homeworkPatchStudentCorrectionItems(
  assignmentId: number,
  personId: PersonId,
  mode: WorkspaceMode,
  payload: {
    revision: number
    items: Array<{
      unit_id: string
      correction_status: HomeworkCorrectionItemStatus
      correction_note?: string | null
    }>
  },
  scopeQ: HomeworkScopeQuery,
): Promise<{ assignment_id: number; person_id: number; revision: number; updated: number }> {
  return request(
    withQuery(
      `${API_V1_BASE}/homework/assignments/${assignmentId}/students/${encodeURIComponent(String(personId))}/correction-items`,
      { mode, ...scopeQ },
    ),
    { method: 'PATCH', body: JSON.stringify(payload) },
  )
}

export function homeworkCorrectionSyncPreview(
  assignmentId: number,
  mode: WorkspaceMode,
  scopeQ: HomeworkScopeQuery,
): Promise<HomeworkCorrectionSyncPreviewResponse> {
  return request<HomeworkCorrectionSyncPreviewResponse>(
    withQuery(
      `${API_V1_BASE}/homework/assignments/${assignmentId}/correction-sync/preview`,
      { mode, ...scopeQ },
    ),
    { method: 'POST' },
  )
}

export function homeworkCorrectionSyncConfirm(
  assignmentId: number,
  mode: WorkspaceMode,
  token: string,
  scopeQ: HomeworkScopeQuery,
): Promise<HomeworkCorrectionSyncConfirmResponse> {
  return request<HomeworkCorrectionSyncConfirmResponse>(
    withQuery(
      `${API_V1_BASE}/homework/assignments/${assignmentId}/correction-sync/confirm`,
      { mode, ...scopeQ },
    ),
    { method: 'POST', body: JSON.stringify({ token }) },
  )
}
