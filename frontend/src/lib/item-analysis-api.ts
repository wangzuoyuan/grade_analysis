/**
 * 小题分动态导入与按卷概览 API 客户端（D2 / #18）。
 */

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

export interface ItemColumnPreview {
  col_index: number
  col_letter: string
  header_row_start: number
  header_row_end: number
  header_top: string
  header_bottom: string
  raw_header: string
  col_role: string
  override_role: string | null
  paired_col_index: number | null
  group_key: string | null
  group_label: string | null
  is_optional: boolean
}

export interface ItemScoringPreview {
  item_id: string
  col_key: string
  source_col_index: number
  answer_col_index: number | null
  source_label: string
  question_no: string | null
  sub_no: string | null
  group_key: string | null
  group_label: string | null
  has_answer_col: boolean
  is_optional: boolean
  max_points: number | null
  sort_order: number
}

export interface ItemGroupPreview {
  group_key: string
  group_label: string
  parent_header?: string | null
  member_item_ids: string[]
  source_col_index?: number | null
  is_mixed: boolean
}

export interface ItemStudentPreview {
  row_index: number
  student_id_text: string | null
  student_name: string | null
  identity_id: number | null
  match_status: 'matched' | 'duplicate_name' | 'conflict' | 'unmatched' | 'absent'
  row_status: 'committed' | 'held'
  is_absent: boolean
  reported_total: number | null
  computed_total: number | null
  total_diff: number | null
  has_rounding_diff: boolean
  check_notes: string[]
}

export interface ItemImportSummary {
  total_rows: number
  matched_count: number
  absent_count: number
  held_count: number
  conflict_count: number
  duplicate_name_count: number
  unmatched_count: number
  rounding_diff_count: number
  item_count: number
  paired_count: number
  score_only_count: number
  group_count: number
}

export interface ItemImportPreviewResponse {
  token: string
  expires_at: string
  exam_name: string
  paper_variant: string
  filename: string
  file_format: string
  sheet_name: string
  summary: ItemImportSummary
  columns: ItemColumnPreview[]
  items: ItemScoringPreview[]
  groups: ItemGroupPreview[]
  reuse_info: {
    mapped_count: number
    unmapped_source_items: string[]
    unmapped_target_items: string[]
    col_to_target: Record<string, string | null>
    /** 源侧列是否全部映射；false 时确认将被拒绝（422），须人工指定映射后重预览 */
    complete: boolean
  } | null
  warnings: string[]
  students: ItemStudentPreview[]
}

export interface ItemOverviewItem {
  id: number
  item_id: string
  col_key: string
  source_label: string
  question_no: string | null
  sub_no: string | null
  group_key: string | null
  group_label: string | null
  has_answer_col: boolean
  is_optional: boolean
  max_points: number | null
  max_points_source: string
  valid_count: number
  zero_count: number
  absent_count: number
  blank_count: number
  avg_score: number | null
  max_observed: number | null
  min_observed: number | null
  answer_distribution: Record<string, number>
}

export interface ItemOverviewResponse {
  exam_name: string
  paper_versions: Array<{
    id: number
    paper_variant: string
    version_no: number
    status: string
    paper_max: number | null
    source_label: string | null
    created_at: string | null
  }>
  selected_paper_version: {
    id: number
    paper_variant: string
    version_no: number
    status: string
    paper_max: number | null
    source_label: string | null
    created_at: string | null
  } | null
  class_imports: Array<{
    id: number
    teaching_class_id: number
    class_label: string
    filename: string
    file_format: string
    status: 'confirmed' | 'reverted'
    summary: Partial<ItemImportSummary>
    created_at: string | null
  }>
  items: ItemOverviewItem[]
  groups: ItemGroupPreview[]
  held_rows: Array<{
    id: number
    teaching_class_id: number
    class_label: string
    row_index: number
    student_id_text: string | null
    student_name: string | null
    match_status: string
    reported_total: number | null
    computed_total: number | null
    total_diff: number | null
    check_notes: string[]
  }>
}

export async function previewItemScoreImport(params: {
  file: File
  examKey: string
  teachingClassId: number
  academicYearId?: number | null
  paperVariant?: string
  reusePaperVersionId?: number | null
  columnOverrides?: Record<number, { col_role?: string; is_optional?: boolean }>
}): Promise<ItemImportPreviewResponse> {
  const form = new FormData()
  form.append('file', params.file)
  form.append('exam_key', params.examKey)
  form.append('teaching_class_id', String(params.teachingClassId))
  if (params.academicYearId != null) {
    form.append('academic_year_id', String(params.academicYearId))
  }
  if (params.paperVariant) {
    form.append('paper_variant', params.paperVariant)
  }
  if (params.reusePaperVersionId != null) {
    form.append('reuse_paper_version_id', String(params.reusePaperVersionId))
  }
  if (params.columnOverrides && Object.keys(params.columnOverrides).length > 0) {
    form.append('column_overrides_json', JSON.stringify(params.columnOverrides))
  }
  return apiFetch<ItemImportPreviewResponse>('/teaching/item-analysis/preview', {
    method: 'POST',
    body: form,
  })
}

export async function confirmItemScoreImport(token: string): Promise<{
  success: boolean
  paper_version_id: number
  class_import_id: number
  summary: ItemImportSummary
}> {
  return apiFetch('/teaching/item-analysis/confirm', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ token }),
  })
}

export async function fetchItemAnalysisOverview(params: {
  examKey: string
  academicYearId?: number | null
  teachingClassId?: number | null
  paperVersionId?: number | null
}): Promise<ItemOverviewResponse> {
  const sp = new URLSearchParams({ exam_key: params.examKey })
  if (params.academicYearId != null) sp.set('academic_year_id', String(params.academicYearId))
  if (params.teachingClassId != null) sp.set('teaching_class_id', String(params.teachingClassId))
  if (params.paperVersionId != null) sp.set('paper_version_id', String(params.paperVersionId))
  return apiFetch<ItemOverviewResponse>(`/teaching/item-analysis/overview?${sp.toString()}`)
}

export async function revertItemClassImport(
  importId: number,
  academicYearId?: number | null,
): Promise<{ success: boolean; already_reverted: boolean; import_id: number }> {
  const q = academicYearId != null ? `?academic_year_id=${String(academicYearId)}` : ''
  return apiFetch(`/teaching/item-analysis/imports/${String(importId)}/revert${q}`, {
    method: 'POST',
  })
}

// ─────────────────────────────────────────────────────────────
// D3 (#19) 题目核对确认、修订与撤销
// ─────────────────────────────────────────────────────────────

export type PointsSource = 'official' | 'rubric' | 'paper' | 'shared_rule' | 'teacher'
export type ScoringMode = 'regular' | 'optional' | 'bonus' | 'excluded'
export type ItemReviewStatus = 'draft' | 'candidate' | 'review' | 'confirmed'

export interface ReviewConflict {
  kind: string
  item_id?: string
  group_key?: string
  message?: string
  detail?: string
  claimed_max?: number
  max_observed?: number | null
  over_max_count?: number
  negative_count?: number
  known_sum?: number
  group_max?: number
  computed_total?: number
  paper_max?: number
}

export interface PaperReviewItem {
  id: number
  item_id: string
  source_col_index: number
  col_key: string
  source_label: string
  question_no: string | null
  sub_no: string | null
  paper_path: string | null
  group_key: string | null
  group_label: string | null
  has_answer_col: boolean
  is_optional: boolean
  scoring_mode: ScoringMode
  max_points: number | null
  max_points_source: string | null
  max_points_evidence: string | null
  question_type: string | null
  reference_answer: string | null
  answer_evidence: string | null
  answer_source: string | null
  primary_kp: string | null
  secondary_kps: string[]
  review_status: ItemReviewStatus
  confirm_seq: number
  conflicts: ReviewConflict[]
  stats: {
    valid_count: number
    zero_count: number
    absent_count: number
    blank_count: number
    avg_score: number | null
    max_observed: number | null
    min_observed: number | null
  }
}

export interface PaperReviewGroup {
  group_key: string
  group_label: string
  max_points: number | null
  max_points_source: string | null
  max_points_evidence: string | null
  member_item_ids: string[]
  member_count: number
  member_known_count: number
  member_known_max_sum: number
  is_mixed: boolean
  source_col_index: number | null
  confirm_seq: number
  conflicts: ReviewConflict[]
}

export interface PaperReviewResponse {
  paper_version: {
    id: number
    version_no: number
    status: string
    paper_variant: string
    exam_name: string
    exam_event_id: number | null
    paper_max: number | null
    paper_max_source: string | null
    paper_max_evidence: string | null
    revision_counter: number
    stats_stale: boolean
    confirmed_at: string | null
    source_label: string | null
  }
  columns: Array<{
    col_index: number
    col_letter: string
    header_top: string | null
    header_bottom: string | null
    raw_header: string
    col_role: string
    override_role: string | null
    group_key: string | null
  }>
  items: PaperReviewItem[]
  groups: PaperReviewGroup[]
  conflicts: ReviewConflict[]
  summary: {
    total_items: number
    confirmed_items: number
    pending_items: number
    conflict_items: number
    verifiable_total: boolean
    computed_total: number | null
    paper_max_match: boolean | null
  }
}

export interface ItemConfirmEntryPayload {
  item_id: string
  max_points?: number | null
  max_points_source?: PointsSource
  max_points_evidence?: string | null
  paper_path?: string | null
  question_type?: string | null
  reference_answer?: string | null
  answer_evidence?: string | null
  answer_source?: PointsSource
  primary_kp?: string | null
  secondary_kps?: string[] | null
  scoring_mode?: ScoringMode
  is_optional?: boolean
}

export interface ItemConfirmResultRow {
  item_id: string
  status: 'confirmed' | 'rejected' | 'skipped'
  code?: string
  message?: string
  confirm_seq?: number
  was_revision?: boolean
  conflict?: ReviewConflict
}

export interface ConfirmResponse {
  success: boolean
  paper_version_id: number
  revision: number
  results?: ItemConfirmResultRow[]
  confirmed_count?: number
  rejected_count?: number
  stats_refresh_needed?: boolean
  revised_item_ids?: string[]
  problems?: ReviewConflict[]
  message?: string
  warning?: string | null
  status?: string
  /** paper-max 确认返回：是否完成分项核对与跳过原因（绝不硬凑全卷） */
  verifiable?: boolean
  computed_total?: number | null
  skip_reason?: string | null
}

export async function fetchPaperReview(params: {
  paperVersionId: number
  academicYearId?: number | null
  teachingClassId?: number | null
}): Promise<PaperReviewResponse> {
  const sp = new URLSearchParams()
  if (params.academicYearId != null) sp.set('academic_year_id', String(params.academicYearId))
  if (params.teachingClassId != null) sp.set('teaching_class_id', String(params.teachingClassId))
  return apiFetch<PaperReviewResponse>(
    `/teaching/item-analysis/papers/${String(params.paperVersionId)}/review?${sp.toString()}`,
  )
}

export async function confirmPaperItems(params: {
  paperVersionId: number
  baseRevision: number
  requestId?: string
  onlyConfident?: boolean
  scope?: { question_no_from: string; question_no_to: string }
  defaults?: Partial<ItemConfirmEntryPayload>
  items?: ItemConfirmEntryPayload[]
}): Promise<ConfirmResponse> {
  return apiFetch<ConfirmResponse>(
    `/teaching/item-analysis/papers/${String(params.paperVersionId)}/items/confirm`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        base_revision: params.baseRevision,
        request_id: params.requestId,
        only_confident: params.onlyConfident ?? false,
        scope: params.scope,
        defaults: params.defaults,
        items: params.items ?? [],
      }),
    },
  )
}

export async function confirmPaperGroups(params: {
  paperVersionId: number
  baseRevision: number
  requestId?: string
  groups: Array<{
    group_key: string
    max_points: number
    max_points_source: PointsSource
    max_points_evidence?: string | null
  }>
}): Promise<ConfirmResponse> {
  return apiFetch<ConfirmResponse>(
    `/teaching/item-analysis/papers/${String(params.paperVersionId)}/groups/confirm`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        base_revision: params.baseRevision,
        request_id: params.requestId,
        groups: params.groups,
      }),
    },
  )
}

export async function confirmPaperMax(params: {
  paperVersionId: number
  baseRevision: number
  requestId?: string
  paperMax: number
  source: PointsSource
  evidence?: string | null
}): Promise<ConfirmResponse> {
  return apiFetch<ConfirmResponse>(
    `/teaching/item-analysis/papers/${String(params.paperVersionId)}/paper-max/confirm`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        base_revision: params.baseRevision,
        request_id: params.requestId,
        paper_max: params.paperMax,
        source: params.source,
        evidence: params.evidence,
      }),
    },
  )
}

export async function confirmWholePaper(params: {
  paperVersionId: number
  baseRevision: number
  requestId?: string
}): Promise<ConfirmResponse> {
  return apiFetch<ConfirmResponse>(
    `/teaching/item-analysis/papers/${String(params.paperVersionId)}/confirm-paper`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        base_revision: params.baseRevision,
        request_id: params.requestId,
      }),
    },
  )
}

export async function unconfirmPaper(params: {
  paperVersionId: number
  baseRevision: number
  requestId?: string
  itemIds?: string[]
  paper?: boolean
  reason?: string
}): Promise<ConfirmResponse> {
  return apiFetch<ConfirmResponse>(
    `/teaching/item-analysis/papers/${String(params.paperVersionId)}/unconfirm`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        base_revision: params.baseRevision,
        request_id: params.requestId,
        item_ids: params.itemIds ?? [],
        paper: params.paper ?? false,
        reason: params.reason,
      }),
    },
  )
}

export async function addManualItem(params: {
  paperVersionId: number
  baseRevision: number
  requestId?: string
  item: {
    source_label: string
    question_no?: string | null
    sub_no?: string | null
    group_key?: string | null
    question_type?: string | null
    max_points?: number | null
    max_points_source?: PointsSource
    max_points_evidence?: string | null
    reference_answer?: string | null
    primary_kp?: string | null
    scoring_mode?: ScoringMode
  }
}): Promise<{ success: boolean; paper_version_id: number; revision: number; item_id: string }> {
  return apiFetch(
    `/teaching/item-analysis/papers/${String(params.paperVersionId)}/items/manual`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        base_revision: params.baseRevision,
        request_id: params.requestId,
        item: params.item,
      }),
    },
  )
}

export async function createPaperManually(params: {
  examKey: string
  teachingClassId: number
  academicYearId?: number | null
  paperVariant?: string
  items: Array<{
    source_label: string
    question_no?: string | null
    sub_no?: string | null
    group_key?: string | null
    group_label?: string | null
    question_type?: string | null
    max_points?: number | null
    max_points_source?: PointsSource
    reference_answer?: string | null
    primary_kp?: string | null
    scoring_mode?: ScoringMode
  }>
}): Promise<{
  success: boolean
  paper_version_id: number
  version_no: number
  revision_counter: number
  item_count: number
  exam_name: string
}> {
  return apiFetch('/teaching/item-analysis/papers/create', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      exam_key: params.examKey,
      teaching_class_id: params.teachingClassId,
      academic_year_id: params.academicYearId,
      paper_variant: params.paperVariant,
      items: params.items,
    }),
  })
}
