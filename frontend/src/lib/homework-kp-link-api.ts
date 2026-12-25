/**
 * 考后按需关联作业与知识点 API 客户端（E3 / #26）。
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

export type WindowMode = 'since_last_exam' | 'semester' | 'custom'
export type LinkConfirmState = 'suggested' | 'confirmed' | 'ignored' | 'revoked'
export type LinkSource = 'teacher' | 'ai' | 'paper_reuse'

export interface AiReadinessInfo {
  purpose: string
  configured: boolean
  connection_id: number | null
  connection_name: string | null
  provider: string | null
  model: string | null
  detail: string
}

export interface SubmissionStatsInfo {
  expected_count: number
  submitted: number
  missing: number
  excused: number
  submission_rate: number | null
  rate_unavailable: boolean
}

export interface HomeworkKpLinkItem {
  link_id: number
  assignment_id: number
  kp_id: number
  raw_kp_id: number
  kp_code: string
  canonical_name: string
  domain: string | null
  disambiguation_note: string | null
  confirm_state: LinkConfirmState
  source: LinkSource
  suggested_for_paper_version_id: number | null
  evidence_excerpt: string | null
  reason: string | null
  matched_questions: string[]
  material_excerpt: string | null
  reused_from_earlier_exam: boolean
  excluded_for_this_paper: boolean
  counted_in_this_paper: boolean
  confirmed_at: string | null
}

export interface PaperReuseHint {
  paper_version_id: number
  exam_name: string
  exam_date: string | null
  paper_variant: string
  confirmed_kps: Array<{
    kp_id: number
    kp_code: string
    canonical_name: string
    domain: string | null
    question_labels: string[]
  }>
}

export interface HomeworkBatchEntry {
  assignment_id: number
  data_domain: string
  subject: string
  content: string
  assigned_date: string
  due_date: string | null
  due_unknown: boolean
  source: string
  source_paper_version_id: number | null
  bare_page_reference: boolean
  submission_stats: SubmissionStatsInfo
  links: HomeworkKpLinkItem[]
  confirmed_link_count: number
  suggested_link_count: number
  paper_reuse_hint: PaperReuseHint | null
}

export interface ExcludedCorrectionEntry {
  assignment_id: number
  content: string
  assigned_date: string
  due_date: string | null
  source: string
  source_paper_version_id: number | null
  reason: string | null
}

export interface ConfirmedKpOption {
  kp_id: number
  kp_code: string
  canonical_name: string
  domain: string | null
  disambiguation_note: string | null
  aliases: string[]
  question_labels: string[]
  primary_questions: string[]
  secondary_questions: string[]
  scoring_item_ids: number[]
}

export interface CatalogKpOption {
  id: number
  subject: string
  kp_code: string
  canonical_name: string
  domain: string | null
  disambiguation_note: string | null
  status: string
}

export interface PaperQuestionOption {
  scoring_item_id: number
  item_id: string
  question_label: string
  source_label: string
  confirmed_kps: Array<{
    kp_id: number
    kp_code: string
    canonical_name: string
    domain: string | null
    role: string
  }>
}

export interface HomeworkKpWorkspaceResponse {
  paper_version: {
    id: number
    exam_name: string
    exam_date: string | null
    paper_variant: string
    subject: string
  }
  applicable_classes: Array<{ teaching_class_id: number; label: string }>
  window: {
    mode: WindowMode
    start_date: string
    end_date: string
    semester_start: string
    semester_end: string
    prev_exam_date: string | null
    prev_exam_name: string | null
    fallback_reason: string | null
  }
  ai_readiness: AiReadinessInfo
  confirmed_kps: ConfirmedKpOption[]
  catalog: CatalogKpOption[]
  has_confirmed_kps: boolean
  paper_questions: PaperQuestionOption[]
  candidate_batches: HomeworkBatchEntry[]
  unknown_due_batches: HomeworkBatchEntry[]
  excluded_corrections: ExcludedCorrectionEntry[]
  disclaimer: string
}

export interface AiPreviewResponse {
  paper_version_id: number
  ai_readiness: AiReadinessInfo
  payload_digest: string
  outbound_payload: Record<string, unknown>
  batch_count: number
  candidate_kp_count: number
  catalog_scope: string
  deid_warnings: string[]
  blocked?: boolean
  blocked_batches?: Array<{
    assignment_id: number
    field: string
    categories: string[]
    message: string
  }>
  privacy_guarantee: string[]
}

export interface AiSuggestResponse {
  paper_version_id: number
  model_called: boolean
  suggested_created: number
  skipped_confirmed: number
  accepted_matches: HomeworkKpLinkItem[]
  rejected_matches: Array<{
    assignment_id: number | string | null
    kp_id: number | string | null
    kp_code: string | null
    reason: string
  }>
  no_match_batches: Array<{
    assignment_id: number
    reason: string
  }>
  deid_warnings: string[]
  payload_digest: string
}

export interface QuestionRelatedBatchesResponse {
  paper_version_id: number
  scoring_item_id: number
  question_label: string
  source_label: string
  has_confirmed_kp: boolean
  confirmed_kps: Array<{
    kp_id: number
    kp_code: string
    canonical_name: string
    domain: string | null
    role: string
  }>
  window: { mode: WindowMode; start_date: string; end_date: string }
  unconfirmed_skipped_count: number
  batches: Array<{
    assignment_id: number
    content: string
    assigned_date: string
    due_date: string | null
    due_unknown: boolean
    source: string
    matched_kps: Array<{
      kp_id: number
      kp_code: string
      canonical_name: string
      domain: string | null
      evidence_excerpt: string | null
      reason: string | null
      source: string
      matched_questions: string[]
    }>
    submission_stats: SubmissionStatsInfo
  }>
  disclaimer: string
}

export interface StudentHomeworkStatusResponse {
  paper_version_id: number
  identity_id: number
  student_name: string
  scoring_item_id: number | null
  window: { mode: WindowMode; start_date: string; end_date: string }
  expected_batch_count: number
  not_expected_batch_count: number
  batches: Array<{
    assignment_id: number
    content: string
    assigned_date: string
    due_date: string | null
    due_unknown: boolean
    submission_status: 'submitted' | 'missing' | 'excused'
    submission_status_label: string
    attendance_note: string | null
    special_note: string | null
    matched_kps: Array<{
      kp_id: number
      kp_code: string
      canonical_name: string
      domain: string | null
    }>
  }>
  disclaimer: string
}

function buildQuery(params: Record<string, string | number | null | undefined>): string {
  const qs = new URLSearchParams()
  for (const [k, v] of Object.entries(params)) {
    if (v !== null && v !== undefined && String(v).trim() !== '') {
      qs.set(k, String(v))
    }
  }
  const s = qs.toString()
  return s ? `?${s}` : ''
}

export function fetchHomeworkKpWorkspace(params: {
  paperVersionId: number
  academicYearId?: number | null
  teachingClassId?: number | null
  subject?: string | null
  windowMode?: WindowMode
  startDate?: string
  endDate?: string
}): Promise<HomeworkKpWorkspaceResponse> {
  const q = buildQuery({
    academic_year_id: params.academicYearId,
    teaching_class_id: params.teachingClassId,
    subject: params.subject,
    window_mode: params.windowMode ?? 'since_last_exam',
    start_date: params.startDate,
    end_date: params.endDate,
  })
  return apiFetch(`/teaching/homework-links/papers/${String(params.paperVersionId)}${q}`)
}

export function saveManualHomeworkLinks(params: {
  paperVersionId: number
  assignmentId: number
  kpIds: number[]
  evidenceExcerpt?: string
  reason?: string
  matchedQuestions?: string[]
  academicYearId?: number | null
  teachingClassId?: number | null
  subject?: string | null
}): Promise<{ assignment_id: number; saved_links: HomeworkKpLinkItem[] }> {
  const q = buildQuery({
    academic_year_id: params.academicYearId,
    teaching_class_id: params.teachingClassId,
    subject: params.subject,
  })
  return apiFetch(`/teaching/homework-links/papers/${String(params.paperVersionId)}/manual${q}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      assignment_id: params.assignmentId,
      kp_ids: params.kpIds,
      evidence_excerpt: params.evidenceExcerpt || null,
      reason: params.reason || null,
      matched_questions: params.matchedQuestions ?? [],
    }),
  })
}

export function reusePaperHints(params: {
  paperVersionId: number
  assignmentId: number
  kpIds?: number[]
  academicYearId?: number | null
  teachingClassId?: number | null
  subject?: string | null
}): Promise<{ assignment_id: number; saved_links: HomeworkKpLinkItem[] }> {
  const q = buildQuery({
    academic_year_id: params.academicYearId,
    teaching_class_id: params.teachingClassId,
    subject: params.subject,
  })
  return apiFetch(
    `/teaching/homework-links/papers/${String(params.paperVersionId)}/reuse-paper-hints${q}`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        assignment_id: params.assignmentId,
        kp_ids: params.kpIds ?? null,
      }),
    },
  )
}

export function previewAiHomeworkLinks(params: {
  paperVersionId: number
  assignmentIds: number[]
  materialsByAssignment: Record<string, string>
  academicYearId?: number | null
  teachingClassId?: number | null
  subject?: string | null
  windowMode?: WindowMode
  startDate?: string
  endDate?: string
}): Promise<AiPreviewResponse> {
  const q = buildQuery({
    academic_year_id: params.academicYearId,
    teaching_class_id: params.teachingClassId,
    subject: params.subject,
  })
  return apiFetch(`/teaching/homework-links/papers/${String(params.paperVersionId)}/ai-preview${q}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      assignment_ids: params.assignmentIds,
      materials_by_assignment: params.materialsByAssignment,
      use_subject_catalog_fallback: true,
      window_mode: params.windowMode ?? null,
      start_date: params.startDate ?? null,
      end_date: params.endDate ?? null,
    }),
  })
}

export function runAiHomeworkLinkSuggest(params: {
  paperVersionId: number
  assignmentIds: number[]
  materialsByAssignment: Record<string, string>
  academicYearId?: number | null
  teachingClassId?: number | null
  subject?: string | null
  windowMode?: WindowMode
  startDate?: string
  endDate?: string
}): Promise<AiSuggestResponse> {
  const q = buildQuery({
    academic_year_id: params.academicYearId,
    teaching_class_id: params.teachingClassId,
    subject: params.subject,
  })
  return apiFetch(`/teaching/homework-links/papers/${String(params.paperVersionId)}/ai-suggest${q}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      assignment_ids: params.assignmentIds,
      materials_by_assignment: params.materialsByAssignment,
      use_subject_catalog_fallback: true,
      window_mode: params.windowMode ?? null,
      start_date: params.startDate ?? null,
      end_date: params.endDate ?? null,
    }),
  })
}

export function confirmHomeworkKpLink(params: {
  linkId: number
  paperVersionId: number
  academicYearId?: number | null
  subject?: string | null
}): Promise<HomeworkKpLinkItem> {
  const q = buildQuery({
    academic_year_id: params.academicYearId,
    subject: params.subject,
  })
  return apiFetch(`/teaching/homework-links/links/${String(params.linkId)}/confirm${q}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ paper_version_id: params.paperVersionId }),
  })
}

export function ignoreHomeworkKpLink(params: {
  linkId: number
  paperVersionId: number
  academicYearId?: number | null
  subject?: string | null
}): Promise<HomeworkKpLinkItem> {
  const q = buildQuery({
    academic_year_id: params.academicYearId,
    subject: params.subject,
  })
  return apiFetch(`/teaching/homework-links/links/${String(params.linkId)}/ignore${q}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ paper_version_id: params.paperVersionId }),
  })
}

export function undoHomeworkKpLink(params: {
  linkId: number
  paperVersionId: number
  academicYearId?: number | null
  subject?: string | null
}): Promise<HomeworkKpLinkItem> {
  const q = buildQuery({
    academic_year_id: params.academicYearId,
    subject: params.subject,
  })
  return apiFetch(`/teaching/homework-links/links/${String(params.linkId)}/undo${q}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ paper_version_id: params.paperVersionId }),
  })
}

export function updateHomeworkKpLink(params: {
  linkId: number
  paperVersionId: number
  kpId?: number
  evidenceExcerpt?: string
  reason?: string
  confirmImmediately?: boolean
  academicYearId?: number | null
  subject?: string | null
}): Promise<HomeworkKpLinkItem> {
  const q = buildQuery({
    academic_year_id: params.academicYearId,
    subject: params.subject,
  })
  return apiFetch(`/teaching/homework-links/links/${String(params.linkId)}${q}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      kp_id: params.kpId,
      evidence_excerpt: params.evidenceExcerpt,
      reason: params.reason,
      confirm_immediately: Boolean(params.confirmImmediately),
      paper_version_id: params.paperVersionId,
    }),
  })
}

export function setPaperHomeworkExclusion(params: {
  paperVersionId: number
  assignmentId: number
  kpId: number
  excluded: boolean
  reason?: string
  academicYearId?: number | null
  teachingClassId?: number | null
  subject?: string | null
}): Promise<{ paper_version_id: number; assignment_id: number; kp_id: number; excluded: boolean }> {
  const q = buildQuery({
    academic_year_id: params.academicYearId,
    teaching_class_id: params.teachingClassId,
    subject: params.subject,
  })
  return apiFetch(`/teaching/homework-links/papers/${String(params.paperVersionId)}/exclusions${q}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      assignment_id: params.assignmentId,
      kp_id: params.kpId,
      excluded: params.excluded,
      reason: params.reason || null,
    }),
  })
}

export function fetchQuestionRelatedBatches(params: {
  paperVersionId: number
  scoringItemId: number
  academicYearId?: number | null
  teachingClassId?: number | null
  subject?: string | null
  windowMode?: WindowMode
  startDate?: string
  endDate?: string
}): Promise<QuestionRelatedBatchesResponse> {
  const q = buildQuery({
    academic_year_id: params.academicYearId,
    teaching_class_id: params.teachingClassId,
    subject: params.subject,
    window_mode: params.windowMode ?? 'since_last_exam',
    start_date: params.startDate,
    end_date: params.endDate,
  })
  return apiFetch(
    `/teaching/homework-links/papers/${String(params.paperVersionId)}/questions/${String(params.scoringItemId)}/batches${q}`,
  )
}

export function fetchStudentHomeworkStatus(params: {
  paperVersionId: number
  identityId: number
  scoringItemId?: number | null
  academicYearId?: number | null
  teachingClassId?: number | null
  subject?: string | null
  windowMode?: WindowMode
  startDate?: string
  endDate?: string
}): Promise<StudentHomeworkStatusResponse> {
  const q = buildQuery({
    scoring_item_id: params.scoringItemId,
    academic_year_id: params.academicYearId,
    teaching_class_id: params.teachingClassId,
    subject: params.subject,
    window_mode: params.windowMode ?? 'since_last_exam',
    start_date: params.startDate,
    end_date: params.endDate,
  })
  return apiFetch(
    `/teaching/homework-links/papers/${String(params.paperVersionId)}/students/${String(params.identityId)}/status${q}`,
  )
}
