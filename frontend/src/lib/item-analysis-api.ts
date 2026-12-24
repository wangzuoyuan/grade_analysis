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
