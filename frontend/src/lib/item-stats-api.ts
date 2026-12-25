/**
 * 本地小题得分率统计、班级讲评表、学生 × 题目矩阵与个人逐题明细 API 客户端（D6 / #22）。
 *
 * 与后端 backend/app/analysis/item_stats.py 保持同一口径：
 * - 单题分母 = 满分 × 有效人数，多题加权分母 = 有效满分之和；
 * - 缺考、未录、不适用选做、待核分分别排除并保留原因，实考零分计入分母；
 * - 未确认项、未知满分项不算得分率与失分，整组已确认而子项未知时按整组计入防重计；
 * - 前端联动筛选 applyItemStatsFilters 与后端 filter_paper_stats/导出完全一致。
 */

export type ItemCellStatus =
  | 'valid'
  | 'absent'
  | 'unrecorded'
  | 'optional_unselected'
  | 'pending_verification'

export type ItemRateStatus =
  | 'ready'
  | 'no_valid_denominator'
  | 'unconfirmed'
  | 'unknown_max'
  | 'group_only'
  | 'excluded_mode'

export type ItemScoringMode = 'regular' | 'optional' | 'bonus' | 'excluded'

export type ItemDetailCategory =
  | 'zero'
  | 'partial'
  | 'group_loss'
  | 'full'
  | 'indeterminable'

export interface ItemStatsAnswerDistEntry {
  answer: string
  count: number
  ratio: number
  is_reference: boolean
}

export interface ItemStatsExcludedReason {
  reason: string
  count: number
}

export interface ItemStatsUnit {
  unit_id: string
  unit_kind: 'item' | 'group_whole'
  scoring_item_id: number | null
  item_id: string | null
  group_key: string | null
  group_label: string | null
  member_item_ids: string[]
  member_labels: string[]
  label: string
  question_no: string | null
  sub_no: string | null
  paper_path: string | null
  page_label: string | null
  question_type: string | null
  scoring_mode: ItemScoringMode
  scoring_mode_label: string
  review_status: string
  max_points: number | null
  max_points_source: string
  max_points_source_label: string
  max_points_evidence: string | null
  reference_answer: string | null
  primary_kp: string | null
  secondary_kps: string[]
  counted_in_total: boolean
  rate_status: ItemRateStatus
  rate_reason: string | null
  confirm_seq: number
  has_answer_col: boolean
  expected_count: number
  valid_count: number
  coverage_ratio: number | null
  real_score_sum: number | null
  max_denominator: number | null
  score_rate: number | null
  total_loss: number | null
  avg_score: number | null
  max_observed: number | null
  min_observed: number | null
  zero_count: number
  partial_count: number | null
  full_count: number | null
  lost_student_count: number | null
  absent_count: number
  unrecorded_count: number
  optional_unselected_count: number
  pending_verification_count: number
  excluded_reasons: ItemStatsExcludedReason[]
  answer_distribution: ItemStatsAnswerDistEntry[]
}

export interface ItemStatsGroupSummary {
  group_key: string
  group_label: string
  max_points: number | null
  max_points_source: string | null
  max_points_evidence: string | null
  member_item_ids: string[]
  member_labels: string[]
  member_confirmed_max_sum: number | null
  is_mixed: boolean
  aggregation_mode: 'children_confirmed' | 'group_whole' | 'children_partial' | 'unconfirmed'
  aggregation_note: string
  counted_in_total: boolean
}

export interface ItemStatsCell {
  status: ItemCellStatus
  status_label: string
  score: number | null
  raw_answer: string | null
  category: ItemDetailCategory
  loss: number | null
  is_lost: boolean
  reason: string | null
}

export interface ItemStatsStudentRow {
  student_key: string
  identity_id: number | null
  teaching_class_id: number
  class_label: string
  student_name: string
  student_id_text: string | null
  match_status: string
  row_status: string
  in_roster: boolean
  is_held: boolean
  check_notes: string[]
  reported_total: number | null
  valid_unit_count: number
  valid_score_sum: number | null
  effective_max_sum: number | null
  score_rate: number | null
  loss_sum: number | null
  lost_unit_count: number
  zero_unit_count: number
  absent_unit_count: number
  unrecorded_unit_count: number
  optional_unselected_count: number
  pending_verification_count: number
  indeterminable_count: number
  cells: Record<string, ItemStatsCell>
}

export interface ItemStatsClassOption {
  teaching_class_id: number
  class_label: string
  class_import_id: number
  filename: string
  imported_at: string | null
}

export interface ItemStatsClassComparisonRow {
  teaching_class_id: number
  class_label: string
  filename: string | null
  imported_at: string | null
  expected_count: number
  active_student_count: number
  valid_cell_count: number
  zero_cell_count: number
  absent_cell_count: number
  unrecorded_cell_count: number
  pending_verification_count: number
  numerator: number | null
  denominator: number | null
  weighted_score_rate: number | null
  total_loss: number | null
  unit_rates: Record<
    string,
    {
      valid_count: number
      numerator: number | null
      denominator: number | null
      score_rate: number | null
    }
  >
}

export interface ItemStatsSummary {
  expected_status: string
  student_count: number
  unit_count: number
  counted_unit_count: number
  effective_paper_max: number | null
  total_numerator: number | null
  total_denominator: number | null
  weighted_score_rate: number | null
  total_loss: number | null
  valid_cell_count: number
  zero_cell_count: number
  absent_cell_count: number
  unrecorded_cell_count: number
  optional_unselected_cell_count: number
  pending_verification_cell_count: number
  unknown_max_unit_count: number
  group_whole_unit_count: number
  bonus_summary: {
    unit_count: number
    total_numerator: number | null
    total_denominator: number | null
    weighted_score_rate: number | null
  }
  disclaimer: string
}

export interface PaperItemStatsResponse {
  paper_version: {
    id: number
    exam_event_id: number | null
    exam_name: string
    exam_date: string | null
    subject: string
    paper_variant: string
    version_no: number
    status: string
    paper_max: number | null
    paper_max_source: string | null
    revision_counter: number
    stats_stale: boolean
  }
  cache: {
    hit: boolean
    scope_key: string
    revision_counter: number
    computed_at: string | null
    stats_stale_cleared: boolean
  }
  available_classes: ItemStatsClassOption[]
  selected_class_ids: number[]
  unimported_requested_class_ids: number[]
  unimported_requested_class_labels: string[]
  filter_options: {
    primary_kps: string[]
    question_types: string[]
    scoring_modes: ItemScoringMode[]
  }
  summary: ItemStatsSummary
  units: ItemStatsUnit[]
  groups: ItemStatsGroupSummary[]
  class_comparison: ItemStatsClassComparisonRow[]
  matrix: {
    unit_ids: string[]
    students: ItemStatsStudentRow[]
  }
  disclaimer: string
}

export interface StudentPaperDetailItem {
  unit_id: string
  unit_kind: 'item' | 'group_whole'
  item_id: string | null
  group_key: string | null
  member_labels?: string[]
  label: string
  question_no: string | null
  sub_no: string | null
  paper_path: string | null
  page_label: string | null
  question_type?: string | null
  review_status?: string | null
  scoring_mode: ItemScoringMode
  scoring_mode_label: string
  counted_in_total: boolean
  rate_status: ItemRateStatus
  rate_reason: string | null
  status: ItemCellStatus
  status_label: string
  status_reason: string | null
  category: ItemDetailCategory
  score: number | null
  max_points: number | null
  loss: number | null
  is_lost: boolean
  raw_answer: string | null
  reference_answer: string | null
  primary_kp: string | null
  secondary_kps: string[]
  max_points_source: string | null
  max_points_source_label: string | null
  max_points_evidence: string | null
  class_score_rate: number | null
  class_avg_score: number | null
}

export interface StudentPaperDetailResponse {
  paper_version: PaperItemStatsResponse['paper_version']
  cache: PaperItemStatsResponse['cache']
  student: {
    identity_id: number
    teaching_class_id: number
    class_label: string
    student_name: string
    student_id_text: string | null
    match_status: string
    row_status: string
    is_held: boolean
    check_notes: string[]
  }
  summary: {
    valid_unit_count: number
    valid_score_sum: number | null
    effective_max_sum: number | null
    score_rate: number | null
    loss_sum: number | null
    lost_unit_count: number
    zero_unit_count: number
    partial_unit_count: number
    group_loss_unit_count: number
    full_unit_count: number
    indeterminable_count: number
    all_indeterminable_count?: number
  }
  loss_items?: StudentPaperDetailItem[]
  items: StudentPaperDetailItem[]
  disclaimer: string
}

export interface StudentItemAnalysisPaperEntry {
  exam_key: string
  paper_version: PaperItemStatsResponse['paper_version']
  student: StudentPaperDetailResponse['student']
  summary: StudentPaperDetailResponse['summary']
  loss_count: number
  loss_sum: number | null
}

export interface StudentItemAnalysisPapersResponse {
  identity_id: number
  academic_year_id: number
  subject: string
  papers: StudentItemAnalysisPaperEntry[]
  disclaimer: string
}

export interface PaperLossListPreviewItem {
  unit_id: string
  unit_kind: 'item' | 'group_whole'
  item_id: string | null
  group_key: string | null
  member_labels: string[]
  label: string
  question_no: string | null
  sub_no: string | null
  paper_path: string | null
  page_label: string | null
  question_type: string | null
  scoring_mode: ItemScoringMode
  rate_status?: ItemRateStatus
  rate_reason?: string | null
  category: ItemDetailCategory
  status: ItemCellStatus
  status_label: string
  score: number | null
  max_points: number | null
  loss: number | null
  is_lost: boolean
  raw_answer: string | null
  reference_answer: string | null
  primary_kp: string | null
  secondary_kps: string[]
  max_points_source: string | null
  max_points_evidence: string | null
}

export interface PaperLossListPreviewStudent {
  identity_id: number
  student_key: string
  student_name: string
  student_id_text: string | null
  teaching_class_id: number
  class_label: string
  item_count: number
  lost_unit_count: number
  loss_sum: number | null
  items: PaperLossListPreviewItem[]
}

export interface PaperLossListExcludedStudent {
  identity_id: number | null
  student_key: string
  student_name: string
  student_id_text: string | null
  teaching_class_id: number
  class_label: string
  exclude_reason: string
}

export interface PaperLossListPreviewResponse {
  paper_version: PaperItemStatsResponse['paper_version']
  cache: PaperItemStatsResponse['cache']
  revision_check: {
    expected_revision_counter: number | null
    current_revision_counter: number
    matched: boolean
  }
  mode: 'personal_loss' | 'selected_units' | 'full_paper'
  include_zero_loss: boolean
  selected_class_ids: number[]
  total_candidate_students: number
  assigned_student_count: number
  excluded_student_count: number
  students: PaperLossListPreviewStudent[]
  excluded_students: PaperLossListExcludedStudent[]
  disclaimer: string
}

export interface ItemStatsFilters {
  teachingClassIds: number[]
  unitIds: string[]
  rateBand: '' | 'low' | 'medium' | 'high' | 'unknown'
  primaryKp: string
  questionType: string
  scoringMode: '' | ItemScoringMode
  onlyConfirmed: boolean
  studentQuery: string
  studentFilter: '' | 'has_loss' | 'has_zero' | 'has_excluded' | 'full_only'
}

export const EMPTY_ITEM_STATS_FILTERS: ItemStatsFilters = {
  teachingClassIds: [],
  unitIds: [],
  rateBand: '',
  primaryKp: '',
  questionType: '',
  scoringMode: '',
  onlyConfirmed: false,
  studentQuery: '',
  studentFilter: '',
}

const FLOAT_TOL = 1e-6

function round4(value: number): number {
  return Math.round(value * 10000) / 10000
}

function isRealZero(value: number | null | undefined): boolean {
  return typeof value === 'number' && Number.isFinite(value) && Math.abs(value) <= FLOAT_TOL
}

function numEq(a: number, b: number): boolean {
  return Math.abs(a - b) <= FLOAT_TOL
}

export function formatScoreRate(rate: number | null | undefined): string {
  if (rate == null || !Number.isFinite(rate)) return '暂无'
  return `${String(Math.round(rate * 10000) / 100)}%`
}

export function formatScoreNum(val: number | null | undefined): string {
  if (val == null || !Number.isFinite(val)) return '—'
  if (Number.isInteger(val)) return String(val)
  return String(Math.round(val * 1000) / 1000)
}

async function apiFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`/api/v1${path}`, {
    credentials: 'include',
    ...init,
  })
  const text = await res.text()
  let body: unknown = null
  try {
    body = text ? JSON.parse(text) : null
  } catch {
    body = text
  }
  if (!res.ok) {
    const errObj = (body && typeof body === 'object' ? body : {}) as {
      error?: string
      detail?: string
    }
    throw new Error(errObj.detail || errObj.error || `请求失败 (${String(res.status)})`)
  }
  return body as T
}

export async function fetchPaperItemStats(params: {
  paperVersionId: number
  academicYearId?: number | null
  subject?: string | null
  teachingClassIds?: number[]
  onlyConfirmed?: boolean
  refresh?: boolean
}): Promise<PaperItemStatsResponse> {
  const q = new URLSearchParams()
  if (params.academicYearId != null) q.set('academic_year_id', String(params.academicYearId))
  if (params.subject) q.set('subject', params.subject)
  if (params.teachingClassIds && params.teachingClassIds.length > 0) {
    q.set('teaching_class_ids', params.teachingClassIds.join(','))
  }
  if (params.onlyConfirmed) q.set('only_confirmed', 'true')
  if (params.refresh) q.set('refresh', 'true')
  const qs = q.toString()
  return apiFetch<PaperItemStatsResponse>(
    `/teaching/item-analysis/papers/${String(params.paperVersionId)}/stats${qs ? `?${qs}` : ''}`,
  )
}

export async function refreshPaperItemStats(params: {
  paperVersionId: number
  academicYearId?: number | null
  subject?: string | null
  teachingClassIds?: number[]
  onlyConfirmed?: boolean
}): Promise<PaperItemStatsResponse> {
  const q = new URLSearchParams()
  if (params.academicYearId != null) q.set('academic_year_id', String(params.academicYearId))
  if (params.subject) q.set('subject', params.subject)
  if (params.teachingClassIds && params.teachingClassIds.length > 0) {
    q.set('teaching_class_ids', params.teachingClassIds.join(','))
  }
  if (params.onlyConfirmed) q.set('only_confirmed', 'true')
  const qs = q.toString()
  return apiFetch<PaperItemStatsResponse>(
    `/teaching/item-analysis/papers/${String(params.paperVersionId)}/stats/refresh${qs ? `?${qs}` : ''}`,
    { method: 'POST' },
  )
}

export async function fetchStudentPaperDetail(params: {
  paperVersionId: number
  identityId: number
  academicYearId?: number | null
  subject?: string | null
  teachingClassId?: number | null
}): Promise<StudentPaperDetailResponse> {
  const q = new URLSearchParams()
  if (params.academicYearId != null) q.set('academic_year_id', String(params.academicYearId))
  if (params.subject) q.set('subject', params.subject)
  if (params.teachingClassId != null) q.set('teaching_class_id', String(params.teachingClassId))
  const qs = q.toString()
  return apiFetch<StudentPaperDetailResponse>(
    `/teaching/item-analysis/papers/${String(params.paperVersionId)}/students/${String(params.identityId)}${qs ? `?${qs}` : ''}`,
  )
}

export async function fetchStudentItemAnalysisPapers(params: {
  identityId: number
  academicYearId?: number | null
  termId?: number | null
  subject?: string | null
  teachingClassId?: number | null
}): Promise<StudentItemAnalysisPapersResponse> {
  const q = new URLSearchParams()
  if (params.academicYearId != null) q.set('academic_year_id', String(params.academicYearId))
  if (params.termId != null) q.set('term_id', String(params.termId))
  if (params.subject) q.set('subject', params.subject)
  if (params.teachingClassId != null) q.set('teaching_class_id', String(params.teachingClassId))
  const qs = q.toString()
  return apiFetch<StudentItemAnalysisPapersResponse>(
    `/teaching/item-analysis/students/${String(params.identityId)}/papers${qs ? `?${qs}` : ''}`,
  )
}

export async function fetchPaperLossListPreview(params: {
  paperVersionId: number
  academicYearId?: number | null
  subject?: string | null
  teachingClassIds?: number[]
  identityIds?: number[]
  mode?: 'personal_loss' | 'selected_units' | 'full_paper'
  unitIds?: string[]
  includeZeroLoss?: boolean
  expectedRevisionCounter?: number | null
}): Promise<PaperLossListPreviewResponse> {
  const q = new URLSearchParams()
  if (params.academicYearId != null) q.set('academic_year_id', String(params.academicYearId))
  if (params.subject) q.set('subject', params.subject)
  if (params.teachingClassIds && params.teachingClassIds.length > 0) {
    q.set('teaching_class_ids', params.teachingClassIds.join(','))
  }
  if (params.identityIds && params.identityIds.length > 0) {
    q.set('identity_ids', params.identityIds.join(','))
  }
  if (params.mode) q.set('mode', params.mode)
  if (params.unitIds && params.unitIds.length > 0) q.set('unit_ids', params.unitIds.join(','))
  if (params.includeZeroLoss) q.set('include_zero_loss', 'true')
  if (params.expectedRevisionCounter != null) {
    q.set('expected_revision_counter', String(params.expectedRevisionCounter))
  }
  const qs = q.toString()
  return apiFetch<PaperLossListPreviewResponse>(
    `/teaching/item-analysis/papers/${String(params.paperVersionId)}/loss-list-preview${qs ? `?${qs}` : ''}`,
  )
}

/**
 * 将学生档案中的考试行与小题分析试卷清单对齐：
 * 优先按稳定 exam_key 精确匹配，回退按 (examName, examDate, subject) 匹配。
 */
export function matchStudentPapersToExam(
  papers: ReadonlyArray<StudentItemAnalysisPaperEntry>,
  exam: {
    examKey: string
    examName: string
    examDate?: string | null
    subject?: string | null
  },
): StudentItemAnalysisPaperEntry[] {
  const byKey = papers.filter((p) => {
    if (p.exam_key !== exam.examKey) return false
    if (exam.subject && p.paper_version.subject !== exam.subject) return false
    return true
  })
  if (byKey.length > 0) return byKey
  return papers.filter((p) => {
    if (p.paper_version.exam_name !== exam.examName) return false
    if (exam.subject && p.paper_version.subject !== exam.subject) return false
    if (exam.examDate && p.paper_version.exam_date && p.paper_version.exam_date !== exam.examDate) {
      return false
    }
    return true
  })
}

export function buildPaperItemExportUrl(params: {
  paperVersionId: number
  kind: 'lecture' | 'matrix'
  academicYearId?: number | null
  subject?: string | null
  filters: ItemStatsFilters
}): string {
  const q = new URLSearchParams()
  q.set('kind', params.kind)
  if (params.academicYearId != null) q.set('academic_year_id', String(params.academicYearId))
  if (params.subject) q.set('subject', params.subject)
  if (params.filters.teachingClassIds.length > 0) {
    q.set('teaching_class_ids', params.filters.teachingClassIds.join(','))
  }
  if (params.filters.unitIds.length > 0) q.set('unit_ids', params.filters.unitIds.join(','))
  if (params.filters.rateBand) q.set('rate_band', params.filters.rateBand)
  if (params.filters.primaryKp) q.set('primary_kp', params.filters.primaryKp)
  if (params.filters.questionType) q.set('question_type', params.filters.questionType)
  if (params.filters.scoringMode) q.set('scoring_mode', params.filters.scoringMode)
  if (params.filters.onlyConfirmed) q.set('only_confirmed', 'true')
  if (params.filters.studentQuery.trim()) q.set('student_query', params.filters.studentQuery.trim())
  if (params.filters.studentFilter) q.set('student_filter', params.filters.studentFilter)
  return `/api/v1/teaching/item-analysis/papers/${String(params.paperVersionId)}/export?${q.toString()}`
}

export function triggerPaperItemExport(params: {
  paperVersionId: number
  kind: 'lecture' | 'matrix'
  academicYearId?: number | null
  filters: ItemStatsFilters
}): void {
  const url = buildPaperItemExportUrl(params)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = params.kind === 'lecture' ? 'lecture.csv' : 'matrix.csv'
  document.body.appendChild(anchor)
  anchor.click()
  anchor.remove()
}

function recomputeStudentRow(
  student: ItemStatsStudentRow,
  units: ItemStatsUnit[],
): ItemStatsStudentRow {
  let validScoreSum = 0
  let effectiveMaxSum = 0
  let lossSum = 0
  let validUnitCount = 0
  let lostUnitCount = 0
  let zeroUnitCount = 0
  let absentUnitCount = 0
  let unrecordedUnitCount = 0
  let optionalUnselectedCount = 0
  let pendingCount = 0
  let indeterminableCount = 0
  const nextCells: Record<string, ItemStatsCell> = {}

  for (const u of units) {
    const c = student.cells[u.unit_id]
    if (c) nextCells[u.unit_id] = c
    if (!c) {
      unrecordedUnitCount += 1
      continue
    }
    if (c.status === 'absent') absentUnitCount += 1
    else if (c.status === 'unrecorded') unrecordedUnitCount += 1
    else if (c.status === 'optional_unselected') optionalUnselectedCount += 1
    else if (c.status === 'pending_verification') pendingCount += 1

    const readyCounted =
      u.counted_in_total && u.rate_status === 'ready' && u.max_points != null
    if (readyCounted) {
      if (c.status === 'valid' && c.score != null) {
        validScoreSum += c.score
        effectiveMaxSum += u.max_points!
        validUnitCount += 1
        if (isRealZero(c.score)) zeroUnitCount += 1
        if (c.score < u.max_points! - FLOAT_TOL) {
          lostUnitCount += 1
          lossSum += u.max_points! - c.score
        }
      } else {
        indeterminableCount += 1
      }
    }
  }

  return {
    ...student,
    valid_unit_count: validUnitCount,
    valid_score_sum: validUnitCount > 0 ? round4(validScoreSum) : null,
    effective_max_sum: effectiveMaxSum > 0 ? round4(effectiveMaxSum) : null,
    score_rate: effectiveMaxSum > 0 ? round4(validScoreSum / effectiveMaxSum) : null,
    loss_sum: effectiveMaxSum > 0 ? round4(lossSum) : null,
    lost_unit_count: lostUnitCount,
    zero_unit_count: zeroUnitCount,
    absent_unit_count: absentUnitCount,
    unrecorded_unit_count: unrecordedUnitCount,
    optional_unselected_count: optionalUnselectedCount,
    pending_verification_count: pendingCount,
    indeterminable_count: indeterminableCount,
    cells: nextCells,
  }
}

function recomputeUnitRow(unit: ItemStatsUnit, students: ItemStatsStudentRow[]): ItemStatsUnit {
  const canCalcRate =
    unit.max_points != null &&
    unit.rate_status !== 'unconfirmed' &&
    unit.rate_status !== 'unknown_max' &&
    unit.rate_status !== 'group_only' &&
    unit.rate_status !== 'excluded_mode'

  let validCount = 0
  let realScoreSum = 0
  let zeroCount = 0
  let partialCount = 0
  let fullCount = 0
  let absentCount = 0
  let unrecordedCount = 0
  let optionalUnselectedCount = 0
  let pendingCount = 0
  let minObserved: number | null = null
  let maxObserved: number | null = null
  const reasonMap = new Map<string, number>()
  const ansMap = new Map<string, number>()

  for (const s of students) {
    const c = s.cells[unit.unit_id]
    if (!c) {
      unrecordedCount += 1
      continue
    }
    if (c.raw_answer && c.status !== 'absent') {
      ansMap.set(c.raw_answer, (ansMap.get(c.raw_answer) ?? 0) + 1)
    }
    if (c.status === 'valid' && c.score != null) {
      validCount += 1
      realScoreSum += c.score
      if (minObserved == null || c.score < minObserved) minObserved = c.score
      if (maxObserved == null || c.score > maxObserved) maxObserved = c.score
      if (isRealZero(c.score)) zeroCount += 1
      else if (canCalcRate && unit.max_points != null) {
        if (numEq(c.score, unit.max_points)) fullCount += 1
        else partialCount += 1
      }
    } else if (c.status === 'absent') {
      absentCount += 1
      const r = c.reason || '缺考'
      reasonMap.set(r, (reasonMap.get(r) ?? 0) + 1)
    } else if (c.status === 'unrecorded') {
      unrecordedCount += 1
      const r = c.reason || '未录'
      reasonMap.set(r, (reasonMap.get(r) ?? 0) + 1)
    } else if (c.status === 'optional_unselected') {
      optionalUnselectedCount += 1
      const r = c.reason || '不适用选做'
      reasonMap.set(r, (reasonMap.get(r) ?? 0) + 1)
    } else if (c.status === 'pending_verification') {
      pendingCount += 1
      const r = c.reason || '待核分'
      reasonMap.set(r, (reasonMap.get(r) ?? 0) + 1)
    }
  }

  let effRateStatus: ItemRateStatus = unit.rate_status
  let effRateReason: string | null = unit.rate_reason
  let maxDenominator: number | null = null
  let scoreRate: number | null = null
  let totalLoss: number | null = null
  let lostStudentCount: number | null = null

  if (canCalcRate && unit.max_points != null) {
    if (validCount > 0) {
      maxDenominator = round4(unit.max_points * validCount)
      scoreRate = round4(realScoreSum / maxDenominator)
      totalLoss = round4(maxDenominator - realScoreSum)
      lostStudentCount = zeroCount + partialCount
      effRateStatus = 'ready'
      effRateReason = null
    } else {
      effRateStatus = 'no_valid_denominator'
      effRateReason = '无有效作答样本，分母为 0，得分率暂无'
    }
  }

  const refAns = (unit.reference_answer || '').trim()
  const ansTotal = Array.from(ansMap.values()).reduce((a, b) => a + b, 0)
  const answerDistribution = Array.from(ansMap.entries())
    .sort((a, b) => (b[1] !== a[1] ? b[1] - a[1] : a[0].localeCompare(b[0])))
    .map(([answer, count]) => ({
      answer,
      count,
      ratio: ansTotal > 0 ? round4(count / ansTotal) : 0,
      is_reference: Boolean(refAns && answer === refAns),
    }))

  const excludedReasons = Array.from(reasonMap.entries())
    .sort((a, b) => b[1] - a[1])
    .map(([reason, count]) => ({ reason, count }))

  return {
    ...unit,
    rate_status: effRateStatus,
    rate_reason: effRateReason,
    expected_count: students.length,
    valid_count: validCount,
    coverage_ratio: students.length > 0 ? round4(validCount / students.length) : null,
    real_score_sum: validCount > 0 ? round4(realScoreSum) : null,
    max_denominator: maxDenominator,
    score_rate: scoreRate,
    total_loss: totalLoss,
    avg_score: validCount > 0 ? Math.round((realScoreSum / validCount) * 100) / 100 : null,
    max_observed: maxObserved,
    min_observed: minObserved,
    zero_count: zeroCount,
    partial_count: canCalcRate ? partialCount : null,
    full_count: canCalcRate ? fullCount : null,
    lost_student_count: lostStudentCount,
    absent_count: absentCount,
    unrecorded_count: unrecordedCount,
    optional_unselected_count: optionalUnselectedCount,
    pending_verification_count: pendingCount,
    excluded_reasons: excludedReasons,
    answer_distribution: answerDistribution,
  }
}

/**
 * 与后端 filter_paper_stats 完全同口径的纯前端联动筛选：
 * 讲评表、学生 × 题目矩阵、班级同卷对照与顶部 KPI 严格基于同一批 (students × units) 重算。
 */
export function applyItemStatsFilters(
  stats: PaperItemStatsResponse,
  filters: ItemStatsFilters,
): PaperItemStatsResponse {
  const unitSet = filters.unitIds.length > 0 ? new Set(filters.unitIds) : null
  const classSet = filters.teachingClassIds.length > 0 ? new Set(filters.teachingClassIds) : null
  const query = filters.studentQuery.trim().toLowerCase()

  // 与后端导出一致：先按教学班范围收敛学生并重算单题得分率，再按得分率分段筛选
  const classScopedStudents = stats.matrix.students.filter(
    (s) => !classSet || classSet.has(s.teaching_class_id),
  )
  const classScopedUnits = classSet
    ? stats.units.map((u) => recomputeUnitRow(u, classScopedStudents))
    : stats.units

  const keptUnits = classScopedUnits.filter((u) => {
    if (unitSet && !unitSet.has(u.unit_id)) return false
    if (filters.onlyConfirmed && u.review_status !== 'confirmed') return false
    if (filters.primaryKp && (u.primary_kp || '') !== filters.primaryKp) return false
    if (filters.questionType && (u.question_type || '') !== filters.questionType) return false
    if (filters.scoringMode && u.scoring_mode !== filters.scoringMode) return false
    if (filters.rateBand) {
      const r = u.score_rate
      if (filters.rateBand === 'unknown' && r != null) return false
      if (filters.rateBand === 'low' && (r == null || r >= 0.6)) return false
      if (filters.rateBand === 'medium' && (r == null || r < 0.6 || r >= 0.8)) return false
      if (filters.rateBand === 'high' && (r == null || r < 0.8)) return false
    }
    return true
  })

  const baseStudents = classScopedStudents.map((s) => recomputeStudentRow(s, keptUnits))

  const keptStudents = baseStudents.filter((s) => {
    if (query) {
      const hay = `${s.student_name} ${s.student_id_text ?? ''} ${s.class_label}`.toLowerCase()
      if (!hay.includes(query)) return false
    }
    if (filters.studentFilter === 'has_loss' && s.lost_unit_count <= 0) return false
    if (filters.studentFilter === 'has_zero' && s.zero_unit_count <= 0) return false
    if (filters.studentFilter === 'has_excluded') {
      const excl =
        s.absent_unit_count +
        s.unrecorded_unit_count +
        s.optional_unselected_count +
        s.pending_verification_count
      if (excl <= 0) return false
    }
    if (filters.studentFilter === 'full_only') {
      if (s.valid_unit_count <= 0 || s.lost_unit_count > 0) return false
    }
    return true
  })

  const recomputedUnits = keptUnits.map((u) => recomputeUnitRow(u, keptStudents))
  const recomputedStudents = keptStudents.map((s) => recomputeStudentRow(s, recomputedUnits))

  const countedUnits = recomputedUnits.filter((u) => u.counted_in_total && u.rate_status === 'ready')
  const totalNumerator = countedUnits.reduce((acc, u) => acc + (u.real_score_sum ?? 0), 0)
  const totalDenominator = countedUnits.reduce((acc, u) => acc + (u.max_denominator ?? 0), 0)
  const hasEffectiveMax = recomputedUnits.some((u) => u.counted_in_total && u.max_points != null)
  const effectivePaperMax = hasEffectiveMax
    ? round4(
        recomputedUnits
          .filter((u) => u.counted_in_total && u.max_points != null)
          .reduce((acc, u) => acc + (u.max_points ?? 0), 0),
      )
    : null

  const bonusUnits = recomputedUnits.filter((u) => u.scoring_mode === 'bonus')
  const bonusReady = bonusUnits.filter((u) => u.rate_status === 'ready')
  const bonusNum = bonusReady.reduce((acc, u) => acc + (u.real_score_sum ?? 0), 0)
  const bonusDen = bonusReady.reduce((acc, u) => acc + (u.max_denominator ?? 0), 0)

  const summary: ItemStatsSummary = {
    expected_status: stats.summary.expected_status,
    student_count: recomputedStudents.length,
    unit_count: recomputedUnits.length,
    counted_unit_count: countedUnits.length,
    effective_paper_max: effectivePaperMax,
    total_numerator: totalDenominator > 0 ? round4(totalNumerator) : null,
    total_denominator: totalDenominator > 0 ? round4(totalDenominator) : null,
    weighted_score_rate: totalDenominator > 0 ? round4(totalNumerator / totalDenominator) : null,
    total_loss: totalDenominator > 0 ? round4(totalDenominator - totalNumerator) : null,
    valid_cell_count: countedUnits.reduce((acc, u) => acc + u.valid_count, 0),
    zero_cell_count: countedUnits.reduce((acc, u) => acc + u.zero_count, 0),
    absent_cell_count: recomputedUnits.reduce((acc, u) => acc + u.absent_count, 0),
    unrecorded_cell_count: recomputedUnits.reduce((acc, u) => acc + u.unrecorded_count, 0),
    optional_unselected_cell_count: recomputedUnits.reduce((acc, u) => acc + u.optional_unselected_count, 0),
    pending_verification_cell_count: recomputedUnits.reduce((acc, u) => acc + u.pending_verification_count, 0),
    unknown_max_unit_count: recomputedUnits.filter(
      (u) => u.rate_status === 'unknown_max' || u.rate_status === 'unconfirmed',
    ).length,
    group_whole_unit_count: recomputedUnits.filter((u) => u.unit_kind === 'group_whole').length,
    bonus_summary: {
      unit_count: bonusUnits.length,
      total_numerator: bonusDen > 0 ? round4(bonusNum) : null,
      total_denominator: bonusDen > 0 ? round4(bonusDen) : null,
      weighted_score_rate: bonusDen > 0 ? round4(bonusNum / bonusDen) : null,
    },
    disclaimer: stats.disclaimer,
  }

  const visibleClassIds = new Set(stats.selected_class_ids)
  const classComparison: ItemStatsClassComparisonRow[] = stats.available_classes
    .filter((ce) => visibleClassIds.has(ce.teaching_class_id) && (!classSet || classSet.has(ce.teaching_class_id)))
    .map((ce) => {
      const clsStudents = recomputedStudents.filter((s) => s.teaching_class_id === ce.teaching_class_id)
      const unitRates: ItemStatsClassComparisonRow['unit_rates'] = {}
      let clsNum = 0
      let clsDen = 0
      let clsValidCells = 0
      let clsAbsent = 0
      let clsUnrec = 0
      let clsPending = 0
      let clsZero = 0
      for (const u of recomputedUnits) {
        let vSum = 0
        let vCnt = 0
        for (const s of clsStudents) {
          const c = s.cells[u.unit_id]
          if (!c) continue
          if (c.status === 'valid' && c.score != null) {
            vSum += c.score
            vCnt += 1
            if (isRealZero(c.score)) clsZero += 1
          } else if (c.status === 'absent') clsAbsent += 1
          else if (c.status === 'unrecorded') clsUnrec += 1
          else if (c.status === 'pending_verification') clsPending += 1
        }
        const canRate = u.rate_status === 'ready' && u.max_points != null && vCnt > 0
        const uDen = canRate ? round4(u.max_points! * vCnt) : null
        const uNum = vCnt > 0 ? round4(vSum) : null
        const uRate = canRate && uDen != null && uDen > 0 ? round4(vSum / uDen) : null
        if (canRate && u.counted_in_total && uDen != null) {
          clsNum += vSum
          clsDen += uDen
          clsValidCells += vCnt
        }
        unitRates[u.unit_id] = {
          valid_count: vCnt,
          numerator: uNum,
          denominator: uDen,
          score_rate: uRate,
        }
      }
      return {
        teaching_class_id: ce.teaching_class_id,
        class_label: ce.class_label,
        filename: ce.filename,
        imported_at: ce.imported_at,
        expected_count: clsStudents.length,
        active_student_count: clsStudents.filter((s) => s.valid_unit_count > 0).length,
        valid_cell_count: clsValidCells,
        zero_cell_count: clsZero,
        absent_cell_count: clsAbsent,
        unrecorded_cell_count: clsUnrec,
        pending_verification_count: clsPending,
        numerator: clsDen > 0 ? round4(clsNum) : null,
        denominator: clsDen > 0 ? round4(clsDen) : null,
        weighted_score_rate: clsDen > 0 ? round4(clsNum / clsDen) : null,
        total_loss: clsDen > 0 ? round4(clsDen - clsNum) : null,
        unit_rates: unitRates,
      }
    })

  return {
    ...stats,
    summary,
    units: recomputedUnits,
    class_comparison: classComparison,
    matrix: {
      unit_ids: recomputedUnits.map((u) => u.unit_id),
      students: recomputedStudents,
    },
  }
}
