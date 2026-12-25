/**
 * 系统内试卷解析（D5 / #21）前端 API 客户端与纯函数。
 *
 * 与外部 AI 通道（D4 / paper-channel-api.ts）并列：
 * - 后端消费 C3（#16）的 paper_parse 用途绑定（须 image_verified=true）；
 * - 仅上传空白试卷（PDF 或按序图片）及选填独立答案/评分细则；
 * - 发送前必须经 prepare 拉取清单与 confirm_token 并由教师显式确认；
 * - 只输出 D1 候选并复用 D3 PaperItemReviewPanel 人工确认，绝不自动确认；
 * - 切换至外部 AI 通道绝不自动转发任何材料。
 */

import type { PaperDeidWarning, PaperTask, PaperTopicCatalogItem } from './paper-channel-api'

export type MaterialRole = 'paper' | 'answer' | 'rubric'
export type BlockType =
  | 'stem'
  | 'diagram'
  | 'answer_area'
  | 'embedded_answer'
  | 'solution'
  | 'rubric'
  | 'header_notes'
  | 'ignore'
export type RegionKey = 'full' | 'top' | 'bottom' | 'left' | 'right' | 'custom'
export type RunStatus = 'idle' | 'running' | 'succeeded' | 'failed' | 'cancelled'

export const ALLOWED_EXTENSIONS = ['.pdf', '.png', '.jpg', '.jpeg', '.webp']
export const ALLOWED_MIME_TYPES = new Set([
  'application/pdf',
  'image/png',
  'image/jpeg',
  'image/webp',
])
export const CLIENT_MAX_FILE_BYTES = 20 * 1024 * 1024

export const MATERIAL_ROLE_LABELS: Record<MaterialRole, string> = {
  paper: '空白试卷',
  answer: '独立参考答案',
  rubric: '独立评分细则',
}

export const BLOCK_TYPE_OPTIONS: Array<{ value: BlockType; label: string }> = [
  { value: 'stem', label: '题干' },
  { value: 'diagram', label: '图表/示意图' },
  { value: 'answer_area', label: '空白答题区' },
  { value: 'embedded_answer', label: '卷内答案' },
  { value: 'solution', label: '逐题解析' },
  { value: 'rubric', label: '评分细则' },
  { value: 'header_notes', label: '卷头/说明' },
  { value: 'ignore', label: '忽略区域' },
]

export const REGION_OPTIONS: Array<{ value: RegionKey; label: string }> = [
  { value: 'full', label: '整页' },
  { value: 'top', label: '上半部' },
  { value: 'bottom', label: '下半部' },
  { value: 'left', label: '左半部' },
  { value: 'right', label: '右半部' },
  { value: 'custom', label: '自定义区域' },
]

export const ANSWER_LAYOUT_LABELS: Record<string, string> = {
  embedded: '仅卷内答案（如卷末答案表 / 题后答案）',
  separate: '仅独立参考答案文件',
  both: '卷内与独立答案并存',
  none: '未发现标准答案',
  uncertain: '无法判断答案位置',
}

export const RUN_ERROR_HINTS: Record<string, string> = {
  timeout: '模型响应超时。可减少单次勾选页数或稍后重试；不会自动切换至其他服务。',
  rate_limited: '模型网关触发限流（429）。请稍后重试，或手动改用「外部 AI 解析」免密钥通道。',
  truncated: '模型输出疑似被长度上限截断。可拆分材料、取消无关页面后重新解析。',
  cancelled: '本次解析已取消，此前通过校验的有效候选与已确认数据未被修改。',
  invalid_json: '模型未返回合法的纯 UTF-8 JSON，请重试解析或检查模型结构化输出能力。',
  validation_failed: '模型输出未通过 D1 契约校验或答案来源安全复核，请查看下方具体错误路径后重试。',
  provider_error: '视觉模型调用失败，请检查模型配置、网络或配额；材料不会被转发到其他服务。',
}

export interface InAppModelStatus {
  purpose: string
  configured: boolean
  image_verified: boolean
  ready: boolean
  connection_id: number | null
  connection_name: string | null
  provider: string | null
  base_url_display: string
  model: string | null
  image_tested_at: string
  image_test_detail: string
  detail: string
}

export interface PageBlock {
  block_type: BlockType
  region: RegionKey
  region_label: string
  note: string
}

export interface MaterialFileInfo {
  file_index: number
  file_name: string
  material_role: MaterialRole
  file_kind: string
  byte_size: number
  page_count: number
  page_ids: string[]
  uploaded_at: string
}

export interface SessionPageInfo {
  page_id: string
  file_index: number
  file_name: string
  page_no: number
  order: number
  width: number
  height: number
  sha256: string
  byte_size: number
  material_role: MaterialRole
  included: boolean
  blocks: PageBlock[]
  image_url: string
}

export interface ParseIssue {
  code: string
  path: string
  message: string
}

export interface ParseRunState {
  status: RunStatus
  run_id: string | null
  started_at: string | null
  finished_at: string | null
  execution_mode: 'live_provider' | 'simulated' | null
  target_model: string | null
  error_code: string | null
  error_message: string | null
  retryable: boolean
  issues: ParseIssue[]
  summary: string
}

export interface EvidenceSummary {
  answer_layout: string | null
  answer_regions: string[]
  unmatched_questions: string[]
  warnings: string[]
  item_refs: Array<{
    item_id: string | null
    question_path: string | null
    question_ref: string | null
    points_ref: string | null
    answer_ref: string | null
    status: string | null
  }>
}

export interface LastValidCandidate {
  task_id: string
  payload: Record<string, unknown>
  summary: string
  verifiable_total: boolean
  verified_total: number | null
  evidence_summary: EvidenceSummary
  execution_mode: 'live_provider' | 'simulated' | null
  target_model: string | null
  saved_at: string
}

export interface InAppParseSession {
  session_id: string
  academic_year_id: number
  subject: string
  paper_version_id: number | null
  exam_name: string
  paper_label: string
  notes: string | null
  task: PaperTask
  catalog: PaperTopicCatalogItem[]
  deid_warnings: PaperDeidWarning[]
  files: MaterialFileInfo[]
  pages: SessionPageInfo[]
  included_page_count: number
  has_paper_page: boolean
  total_bytes: number
  limits: {
    max_file_bytes: number
    max_session_bytes: number
    max_files_per_session: number
    max_pages_per_file: number
    max_total_pages: number
  }
  confirm_token: string
  model_status: InAppModelStatus
  run: ParseRunState
  last_valid_result: LastValidCandidate | null
  created_at: string
  updated_at: string
}

export interface PreSendManifest {
  session_id: string
  confirm_token: string
  ready_to_send: boolean
  blockers: string[]
  target_service: InAppModelStatus
  deid_fields: {
    exam_name: string
    subject: string
    paper_label: string
    notes: string
    task_id: string
    items: Array<{
      item_id: string
      source_label: string
      hint?: string | null
      has_answer_column: boolean
    }>
    catalog_count: number
    catalog: PaperTopicCatalogItem[]
  }
  pages: Array<{
    page_id: string
    file_index: number
    file_name: string
    page_no: number
    order: number
    width: number
    height: number
    material_role: MaterialRole
    material_role_label: string
    blocks: PageBlock[]
  }>
  deid_warnings: PaperDeidWarning[]
  privacy_guarantees: string[]
}

export class PaperInAppError extends Error {
  status: number
  code: string

  constructor(status: number, code: string, message: string) {
    super(message)
    this.status = status
    this.code = code
  }
}

export function precheckMaterialFile(file: { name: string; size: number; type?: string }): string | null {
  if (!file.size || file.size <= 0) {
    return `文件「${file.name}」为空`
  }
  if (file.size > CLIENT_MAX_FILE_BYTES) {
    return `文件「${file.name}」超过 ${CLIENT_MAX_FILE_BYTES / (1024 * 1024)} MB 单文件上限`
  }
  const lower = file.name.toLowerCase()
  const extOk = ALLOWED_EXTENSIONS.some(ext => lower.endsWith(ext))
  const mimeOk = file.type ? ALLOWED_MIME_TYPES.has(file.type.toLowerCase()) : false
  if (!extOk && !mimeOk) {
    return `文件「${file.name}」格式不支持，仅接受 PDF、PNG、JPEG 或 WebP`
  }
  return null
}

async function inAppFetch<T>(path: string, init: RequestInit = {}): Promise<T> {
  const res = await fetch(`/api/v1/teaching/paper-parse${path}`, {
    ...init,
    headers: {
      Accept: 'application/json',
      ...(init.headers ?? {}),
    },
  })
  const text = await res.text()
  let payload: unknown = null
  try {
    payload = text ? JSON.parse(text) : null
  } catch {
    payload = null
  }
  if (!res.ok) {
    const obj = (payload && typeof payload === 'object' ? payload : {}) as {
      error?: string
      detail?: string
    }
    throw new PaperInAppError(
      res.status,
      obj.error ?? `http_${res.status}`,
      obj.detail ?? '请求失败，请稍后重试',
    )
  }
  return payload as T
}

export function fetchInAppModelStatus(academicYearId?: number | null): Promise<InAppModelStatus> {
  const q = academicYearId != null ? `?academic_year_id=${String(academicYearId)}` : ''
  return inAppFetch<InAppModelStatus>(`/model-status${q}`)
}

export function createInAppSession(body: {
  paper_version_id?: number | null
  exam_name?: string
  paper_label?: string
  notes?: string
  columns?: Array<{ item_id?: string; source_label: string; hint?: string; has_answer_column?: boolean }>
  catalog?: PaperTopicCatalogItem[]
  academic_year_id?: number | null
}): Promise<InAppParseSession> {
  return inAppFetch<InAppParseSession>('/sessions', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
}

export function fetchInAppSession(
  sessionId: string,
  academicYearId?: number | null,
): Promise<InAppParseSession> {
  const q = academicYearId != null ? `?academic_year_id=${String(academicYearId)}` : ''
  return inAppFetch<InAppParseSession>(`/sessions/${encodeURIComponent(sessionId)}${q}`)
}

export function uploadInAppMaterials(
  sessionId: string,
  materialRole: MaterialRole,
  files: File[],
  academicYearId?: number | null,
): Promise<InAppParseSession> {
  const form = new FormData()
  form.append('material_role', materialRole)
  if (academicYearId != null) {
    form.append('academic_year_id', String(academicYearId))
  }
  for (const file of files) {
    form.append('files', file, file.name)
  }
  return inAppFetch<InAppParseSession>(`/sessions/${encodeURIComponent(sessionId)}/materials`, {
    method: 'POST',
    body: form,
  })
}

export function deleteInAppMaterialFile(
  sessionId: string,
  fileIndex: number,
  academicYearId?: number | null,
): Promise<InAppParseSession> {
  const q = academicYearId != null ? `?academic_year_id=${String(academicYearId)}` : ''
  return inAppFetch<InAppParseSession>(
    `/sessions/${encodeURIComponent(sessionId)}/materials/${String(fileIndex)}${q}`,
    { method: 'DELETE' },
  )
}

export function updateInAppPages(
  sessionId: string,
  body: {
    academic_year_id?: number | null
    pages?: Array<{
      page_id: string
      material_role?: MaterialRole
      included?: boolean
      blocks?: PageBlock[]
    }>
    paper_label?: string
    notes?: string
    catalog?: PaperTopicCatalogItem[]
  },
): Promise<InAppParseSession> {
  return inAppFetch<InAppParseSession>(`/sessions/${encodeURIComponent(sessionId)}/pages`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
}

export function prepareInAppManifest(
  sessionId: string,
  academicYearId?: number | null,
): Promise<PreSendManifest> {
  return inAppFetch<PreSendManifest>(`/sessions/${encodeURIComponent(sessionId)}/prepare`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ academic_year_id: academicYearId ?? null }),
  })
}

export function runInAppParse(
  sessionId: string,
  body: {
    academic_year_id?: number | null
    confirmed: boolean
    confirm_token: string
    acknowledge_deid_warnings: boolean
  },
): Promise<InAppParseSession> {
  return inAppFetch<InAppParseSession>(`/sessions/${encodeURIComponent(sessionId)}/run`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
}

export function cancelInAppParse(
  sessionId: string,
  academicYearId?: number | null,
): Promise<InAppParseSession> {
  return inAppFetch<InAppParseSession>(`/sessions/${encodeURIComponent(sessionId)}/cancel`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ academic_year_id: academicYearId ?? null }),
  })
}

export function deleteInAppSession(
  sessionId: string,
  academicYearId?: number | null,
): Promise<{ deleted: boolean; session_id: string }> {
  const q = academicYearId != null ? `?academic_year_id=${String(academicYearId)}` : ''
  return inAppFetch<{ deleted: boolean; session_id: string }>(
    `/sessions/${encodeURIComponent(sessionId)}${q}`,
    { method: 'DELETE' },
  )
}
