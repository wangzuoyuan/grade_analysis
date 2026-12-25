/**
 * 跨考试知识点追踪与标准目录 API 客户端（D7 / #23）。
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

export type KpCellStatus =
  | 'scored'
  | 'real_zero'
  | 'unknown_max'
  | 'absent'
  | 'unrecorded'
  | 'not_tested'
  | 'unannotated'

export type KpComparisonStatus =
  | 'single_occurrence'
  | 'comparable'
  | 'different_requirement'
  | 'insufficient_score_evidence'

export interface KpAliasEntry {
  id: number
  alias_text: string
  source: string
  confirm_state: 'suggested' | 'confirmed'
}

export interface StandardKpItem {
  id: number
  subject: string
  kp_code: string
  canonical_name: string
  domain: string | null
  disambiguation_note: string | null
  status: 'active' | 'merged' | 'archived'
  merged_into_id: number | null
  merged_into_code: string | null
  revision_no: number
  aliases: KpAliasEntry[]
  updated_at: string | null
}

export interface KpCatalogResponse {
  subject: string
  total: number
  items: StandardKpItem[]
}

export interface KpRevisionEntry {
  id: number
  action: string
  actor_teacher_id: number | null
  detail: Record<string, unknown>
  created_at: string | null
}

export interface KpRevisionsResponse {
  kp_id: number
  kp_code: string
  canonical_name: string
  revisions: KpRevisionEntry[]
}

export interface KpCellItemDetail {
  scoring_item_id: number
  item_id: string
  question_no: string | null
  sub_no: string | null
  source_label: string
  paper_path: string | null
  question_type: string | null
  cognitive_action: string | null
  difficulty_evidence: string | null
  scoring_mode: string
  max_points: number | null
  max_points_source: string | null
  max_points_evidence: string | null
  max_confirmed: boolean
  confirm_seq: number
  actual_score: number | null
  valid_count: number
  absent_count: number
  unrecorded_count: number
  score_rate: number | null
  student_raw_answer: string | null
  student_item_state: string | null
}

export interface KpCellComparison {
  status: KpComparisonStatus
  label: string
  requirement_comparable: boolean | null
  prev_actual_date: string | null
  prev_exam_name: string | null
  prev_paper_version_id: number | null
  interval_days: number | null
  interval_exams: number | null
  prev_question_types: string[]
  prev_cognitive_actions: string[]
  prev_difficulty_evidences?: string[]
  prev_actual_score?: number | null
  prev_item_avg_score_sum?: number | null
  prev_max_points?: number | null
  prev_paper_max_points?: number | null
  prev_effective_max_points?: number | null
  prev_partial_unrecorded?: boolean
  prev_unrecorded_item_count?: number
  prev_score_rate: number | null
  prev_valid_count?: number
  rate_delta: number | null
}

export interface KpMatrixCell {
  col_key: string
  paper_version_id: number | null
  exam_event_id: number | null
  exam_name: string
  exam_label: string
  paper_variant: string | null
  exam_date: string | null
  tested: boolean
  status: KpCellStatus
  status_label: string
  status_detail: string | null
  item_count: number
  question_types: string[]
  cognitive_actions: string[]
  difficulty_evidences: string[]
  actual_score: number | null
  item_avg_score_sum?: number | null
  max_points: number | null
  paper_max_points?: number | null
  effective_max_points?: number | null
  score_rate: number | null
  valid_count: number
  absent_count: number
  unrecorded_count: number
  unrecorded_item_count?: number
  partial_unrecorded?: boolean
  secondary_hit_count: number
  items: KpCellItemDetail[]
  comparison: KpCellComparison | null
}

export interface KpMatrixRow {
  kp_id: number
  kp_code: string
  canonical_name: string
  domain: string | null
  disambiguation_note: string | null
  aliases: string[]
  matched_via_secondary: boolean
  tested_exam_count: number
  total_exam_count: number
  latest_tested: KpMatrixCell | null
  cells: KpMatrixCell[]
}

export interface KpExamColumn {
  col_key: string
  paper_version_id: number | null
  exam_event_id: number | null
  exam_name: string
  exam_label: string
  paper_variant: string | null
  exam_date: string | null
  annotation_complete: boolean
}

export interface KpMatrixResponse {
  mode: 'class' | 'student'
  academic_year_id: number
  subject: string
  selected_classes: Array<{ id: number; label: string }>
  student: { identity_id: number; display_name: string } | null
  roster_students: Array<{ identity_id: number; display_name: string }>
  only_tested: boolean
  disclaimer: string
  exams: KpExamColumn[]
  rows: KpMatrixRow[]
}

export interface KpEvidenceResponse {
  mode: 'class' | 'student'
  subject: string
  student: { identity_id: number; display_name: string } | null
  kp: {
    kp_id: number
    kp_code: string
    canonical_name: string
    domain: string | null
    disambiguation_note: string | null
    aliases: string[]
  }
  current: KpMatrixCell
  previous_comparable: KpMatrixCell | null
  disclaimer: string
}

export interface PaperKpLinkSummary {
  link_id: number
  kp_id: number
  kp_code: string
  canonical_name: string
  domain: string | null
  role: 'primary' | 'secondary'
  confirm_state: 'suggested' | 'confirmed'
  source: string
  raw_label: string | null
  cognitive_action: string | null
  difficulty_evidence: string | null
}

export interface PaperItemLinkRow {
  scoring_item_id: number
  item_id: string
  source_label: string
  question_no: string | null
  sub_no: string | null
  paper_path: string | null
  question_type: string | null
  scoring_mode: string
  max_points: number | null
  max_points_source: string | null
  review_status: string
  d3_primary_kp: string | null
  d3_secondary_kps: string[]
  d3_resolution_hint: {
    raw_text: string
    match_status: string
    candidates: Array<{
      kp_id: number
      kp_code: string
      canonical_name: string
      domain: string | null
      disambiguation_note: string | null
      matched_by: string
    }>
  } | null
  confirmed_primary: PaperKpLinkSummary | null
  suggested_primaries: PaperKpLinkSummary[]
  confirmed_secondaries: PaperKpLinkSummary[]
  suggested_secondaries: PaperKpLinkSummary[]
}

export interface PaperKpLinksResponse {
  paper_version_id: number
  exam_name: string
  exam_date: string | null
  paper_variant: string
  subject: string
  annotation_complete: boolean
  confirmed_primary_count: number
  non_excluded_item_count: number
  items: PaperItemLinkRow[]
}

function buildQuery(params: Record<string, string | number | boolean | null | undefined>): string {
  const qs = new URLSearchParams()
  for (const [k, v] of Object.entries(params)) {
    if (v === null || v === undefined || v === '') continue
    qs.set(k, String(v))
  }
  const s = qs.toString()
  return s ? `?${s}` : ''
}

export function fetchKpCatalog(params: {
  academicYearId?: number | null
  subject?: string | null
  includeMerged?: boolean
  q?: string
}): Promise<KpCatalogResponse> {
  return apiFetch(
    `/teaching/kp-tracking/catalog${buildQuery({
      academic_year_id: params.academicYearId,
      subject: params.subject,
      include_merged: params.includeMerged ? 'true' : undefined,
      q: params.q,
    })}`,
  )
}

export function createStandardKp(
  payload: {
    canonical_name: string
    kp_code?: string | null
    domain?: string | null
    disambiguation_note?: string | null
    aliases?: string[]
    allow_homonym?: boolean
  },
  academicYearId?: number | null,
  subject?: string | null,
): Promise<StandardKpItem> {
  return apiFetch(
    `/teaching/kp-tracking/catalog${buildQuery({ academic_year_id: academicYearId, subject })}`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    },
  )
}

export function updateStandardKp(
  kpId: number,
  payload: {
    canonical_name?: string
    domain?: string | null
    disambiguation_note?: string | null
    status?: string
    reason?: string | null
  },
  academicYearId?: number | null,
  subject?: string | null,
): Promise<StandardKpItem> {
  return apiFetch(
    `/teaching/kp-tracking/catalog/${String(kpId)}${buildQuery({ academic_year_id: academicYearId, subject })}`,
    {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    },
  )
}

export function addKpAlias(
  kpId: number,
  aliasText: string,
  academicYearId?: number | null,
  subject?: string | null,
): Promise<KpAliasEntry> {
  return apiFetch(
    `/teaching/kp-tracking/catalog/${String(kpId)}/aliases${buildQuery({ academic_year_id: academicYearId, subject })}`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ alias_text: aliasText, source: 'teacher' }),
    },
  )
}

export function confirmKpAlias(
  kpId: number,
  aliasId: number,
  academicYearId?: number | null,
  subject?: string | null,
): Promise<KpAliasEntry> {
  return apiFetch(
    `/teaching/kp-tracking/catalog/${String(kpId)}/aliases/${String(aliasId)}/confirm${buildQuery({ academic_year_id: academicYearId, subject })}`,
    { method: 'POST' },
  )
}

export function deleteKpAlias(
  kpId: number,
  aliasId: number,
  academicYearId?: number | null,
  subject?: string | null,
): Promise<{ ok: boolean }> {
  return apiFetch(
    `/teaching/kp-tracking/catalog/${String(kpId)}/aliases/${String(aliasId)}${buildQuery({ academic_year_id: academicYearId, subject })}`,
    { method: 'DELETE' },
  )
}

export function mergeStandardKp(
  payload: { source_kp_id: number; target_kp_id: number; reason?: string },
  academicYearId?: number | null,
  subject?: string | null,
): Promise<{ merged: boolean; target: StandardKpItem; affected_item_count: number }> {
  return apiFetch(
    `/teaching/kp-tracking/catalog/merge${buildQuery({ academic_year_id: academicYearId, subject })}`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    },
  )
}

export function fetchKpRevisions(
  kpId: number,
  academicYearId?: number | null,
  subject?: string | null,
): Promise<KpRevisionsResponse> {
  return apiFetch(
    `/teaching/kp-tracking/catalog/${String(kpId)}/revisions${buildQuery({ academic_year_id: academicYearId, subject })}`,
  )
}

export function fetchClassKpMatrix(params: {
  academicYearId?: number | null
  teachingClassId?: number | null
  subject?: string | null
  onlyTested?: boolean
  kpId?: number | null
  searchTag?: string
}): Promise<KpMatrixResponse> {
  return apiFetch(
    `/teaching/kp-tracking/matrix/class${buildQuery({
      academic_year_id: params.academicYearId,
      teaching_class_id: params.teachingClassId,
      subject: params.subject,
      only_tested: params.onlyTested ? 'true' : undefined,
      kp_id: params.kpId,
      search_tag: params.searchTag,
    })}`,
  )
}

export function fetchStudentKpMatrix(
  identityId: number,
  params: {
    academicYearId?: number | null
    teachingClassId?: number | null
    subject?: string | null
    onlyTested?: boolean
    kpId?: number | null
    searchTag?: string
  },
): Promise<KpMatrixResponse> {
  return apiFetch(
    `/teaching/kp-tracking/matrix/student/${String(identityId)}${buildQuery({
      academic_year_id: params.academicYearId,
      teaching_class_id: params.teachingClassId,
      subject: params.subject,
      only_tested: params.onlyTested ? 'true' : undefined,
      kp_id: params.kpId,
      search_tag: params.searchTag,
    })}`,
  )
}

export function fetchKpCellEvidence(params: {
  kpId: number
  paperVersionId: number
  academicYearId?: number | null
  teachingClassId?: number | null
  subject?: string | null
  identityId?: number | null
}): Promise<KpEvidenceResponse> {
  return apiFetch(
    `/teaching/kp-tracking/evidence${buildQuery({
      kp_id: params.kpId,
      paper_version_id: params.paperVersionId,
      academic_year_id: params.academicYearId,
      teaching_class_id: params.teachingClassId,
      subject: params.subject,
      identity_id: params.identityId,
    })}`,
  )
}

export function fetchPaperKpLinks(
  paperVersionId: number,
  academicYearId?: number | null,
  subject?: string | null,
): Promise<PaperKpLinksResponse> {
  return apiFetch(
    `/teaching/kp-tracking/papers/${String(paperVersionId)}/links${buildQuery({ academic_year_id: academicYearId, subject })}`,
  )
}

export function confirmPaperKpLinks(
  paperVersionId: number,
  entries: Array<{
    scoring_item_id: number
    primary_kp_id?: number | null
    clear_primary?: boolean
    secondary_kp_ids?: number[]
    cognitive_action?: string | null
    difficulty_evidence?: string | null
  }>,
  academicYearId?: number | null,
  subject?: string | null,
): Promise<{ confirmed_items: number; paper_links: PaperKpLinksResponse }> {
  return apiFetch(
    `/teaching/kp-tracking/papers/${String(paperVersionId)}/links/confirm${buildQuery({ academic_year_id: academicYearId, subject })}`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ entries }),
    },
  )
}
