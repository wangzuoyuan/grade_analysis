/**
 * 外部 AI 通道（D4 / #20）前端客户端与本地纯函数。
 *
 * 事实源：docs/contracts/paper-parsing-v1.md §3/§5/§6；后端
 * backend/app/api/paper_channel.py。通道全程不调用后端模型：生成提示词
 * 只做脱敏核查与任务组装，回填只做限大小 → 严格解析 → 共享校验预览；
 * 未确认不写任何正式数据，确认动作待 #19 核对页。
 */

export const MAX_RESPONSE_BYTES = 2_000_000
export const MAX_COLUMNS = 500
export const MAX_CATALOG = 200
export const MAX_COLUMN_LABEL_LEN = 120
export const MAX_HINT_LEN = 120

export interface PaperChannelIssue {
  code: string
  path: string
  message: string
}

export interface PaperDeidWarning {
  path: string
  reason: string
}

export interface PaperTaskItem {
  item_id: string
  source_label: string
  hint?: string
  has_answer_column: boolean
}

export interface PaperTask {
  task_id: string
  notes?: string | null
  items: PaperTaskItem[]
}

export interface PaperTopicCatalogItem {
  name: string
  topic_id?: string | null
}

export interface PaperPromptResponse {
  task: PaperTask
  prompt: string
  warnings: PaperDeidWarning[]
  item_count: number
  prompt_chars: number
}

export interface PaperPreviewResponse {
  ok: boolean
  task_id: string | null
  issues: PaperChannelIssue[]
  summary: string
  verifiable_total: boolean
  verified_total: number | null
  payload: Record<string, unknown> | null
}

export interface PaperPromptRequest {
  exam_name?: string
  subject?: string
  paper_label: string
  notes?: string
  columns: Array<{ item_id?: string; source_label: string; hint?: string; has_answer_column?: boolean }>
  catalog?: PaperTopicCatalogItem[]
  academic_year_id?: number
}

export class PaperChannelError extends Error {
  status: number
  code: string

  constructor(status: number, code: string, message: string) {
    super(message)
    this.status = status
    this.code = code
  }
}

async function apiFetch<T>(path: string, body: unknown): Promise<T> {
  const res = await fetch(`/api/v1/teaching/paper-channel${path}`, {
    method: 'POST',
    headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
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
    throw new PaperChannelError(
      res.status,
      obj.error ?? `http_${res.status}`,
      obj.detail ?? '请求失败，请稍后重试',
    )
  }
  return payload as T
}

export function generatePaperPrompt(req: PaperPromptRequest): Promise<PaperPromptResponse> {
  return apiFetch<PaperPromptResponse>('/prompt', req)
}

export function previewPaperResult(task: PaperTask, responseText: string): Promise<PaperPreviewResponse> {
  return apiFetch<PaperPreviewResponse>('/preview', { task, response_text: responseText })
}

/**
 * 把教师粘贴的表头文本拆成计分列（纯函数，供 UI 与测试共用）。
 * 每行一列；行内可用「列名|定位提示」或 Tab 分隔提示。重名列允许，
 * 按不同 item_id 处理。超出上限的行报告在 errors 里，不静默丢弃。
 */
export function parseColumnsText(text: string): {
  columns: Array<{ source_label: string; hint?: string }>
  errors: string[]
} {
  const columns: Array<{ source_label: string; hint?: string }> = []
  const errors: string[] = []
  for (const rawLine of text.split(/\r?\n/)) {
    const line = rawLine.trim()
    if (!line) continue
    const sep = line.indexOf('|') >= 0 ? '|' : '\t'
    const parts = line.split(sep).map(p => p.trim())
    const label = parts[0]
    const hint = parts.length > 1 && parts[1] ? parts[1] : undefined
    if (!label) {
      errors.push(`有一行缺少列名：${line}`)
      continue
    }
    if (label.length > MAX_COLUMN_LABEL_LEN) {
      errors.push(`列名超过 ${MAX_COLUMN_LABEL_LEN} 字：${label.slice(0, 30)}…`)
      continue
    }
    if (hint && hint.length > MAX_HINT_LEN) {
      errors.push(`定位提示超过 ${MAX_HINT_LEN} 字：${hint.slice(0, 30)}…`)
      continue
    }
    columns.push(hint ? { source_label: label, hint } : { source_label: label })
    if (columns.length > MAX_COLUMNS) {
      errors.push(`计分列最多 ${MAX_COLUMNS} 列，已忽略多余行`)
      columns.pop()
      break
    }
  }
  return { columns, errors }
}

/**
 * 把教师粘贴的考点目录拆成条目（纯函数）：每行「编号 名称」或「名称」。
 */
export function parseCatalogText(text: string): PaperTopicCatalogItem[] {
  const items: PaperTopicCatalogItem[] = []
  for (const rawLine of text.split(/\r?\n/)) {
    const line = rawLine.trim()
    if (!line) continue
    const match = line.match(/^([^\s]+)\s+(.+)$/)
    if (match && /^[\w\-·、/]+$/.test(match[1])) {
      items.push({ topic_id: match[1], name: match[2].trim() })
    } else {
      items.push({ name: line })
    }
    if (items.length >= MAX_CATALOG) break
  }
  return items
}

/** 下载兜底：剪贴板失败或教师需要文件时，把文本保存为 UTF-8 文件。 */
export function downloadTextFile(filename: string, text: string): void {
  const blob = new Blob([text], { type: 'text/plain;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  document.body.appendChild(a)
  a.click()
  a.remove()
  URL.revokeObjectURL(url)
}

/** 校验错误的逐类重试办法（界面固定文案，覆盖契约 §6 高频错误码）。 */
export const ISSUE_RETRY_HINTS: Record<string, string> = {
  invalid_json:
    '响应疑似被截断或混入了说明文字。请让 AI 重新输出完整纯 JSON（不加 Markdown 围栏与前后缀），再整段粘贴或上传。',
  duplicate_json_key:
    'JSON 出现重复字段名。请让 AI 重新生成，或手动删除重复字段后重新提交。',
  invalid_constant: '出现 NaN / Infinity 等非法数值。缺失值必须写 null，不要用 0 或文字代替。',
  schema_invalid:
    '结构不符合契约：附加字段、枚举外取值、缺满分证据、伪造确认状态等都会被拒绝。按各行 path 提示修正后重新提交。',
  task_invalid: '任务载荷不合法。请回到第一步重新生成提示词，并用新提示词发起解析。',
  task_id_mismatch:
    '任务号与本场不一致：若本场曾重新生成提示词（如新增考次、换卷重排），旧返回已过期，请用最新提示词让 AI 重新解析。',
  item_missing: '返回缺少任务计分项。请让 AI 对每个 item_id 恰好输出一次，补全后重新提交完整 JSON。',
  item_extra: '返回包含任务之外的计分项，疑似错卷或旧版任务。请用最新提示词重新解析。',
  duplicate_item_id: '同一计分项出现多次。请让 AI 每项只输出一次，删除重复行后重新提交。',
  source_label_mismatch: '原表列名被改动。请让 AI 原样保留 source_label，不得改写或翻译列名。',
  group_unknown_item: '分组引用了不存在的计分项。请核对 item_ids 后重新提交。',
  group_overlap: '两个分组覆盖了同一计分项。请保留一层互不重叠的分组后重新提交。',
  group_points_conflict: '组满分与小问满分冲突。请核对卷面分值：组内齐全时合计必须等于组满分。',
  total_mismatch: '分项及分组合计与卷面总分不一致。请核对分值出处后重新提交。',
}

const VALID_POINTS_SOURCES = new Set(['official', 'rubric', 'paper', 'shared_rule', 'teacher'])
const VALID_SCORING_MODES = new Set(['regular', 'optional', 'bonus', 'excluded'])

export const REVIEW_FIELD_LIMITS = {
  max_points_evidence: 512,
  paper_path: 128,
  question_type: 64,
  reference_answer: 512,
  answer_evidence: 512,
  primary_kp: 128,
} as const

export interface ExistingReviewItemRef {
  item_id: string
  source_label: string
}

export interface CandidateMismatchedItem {
  item_id: string
  expected_label: string
  actual_label: string
}

export interface CandidateOversizedField {
  item_id: string
  field: keyof typeof REVIEW_FIELD_LIMITS
  length: number
  limit: number
}

export interface CandidateReviewDraftItem {
  max_points?: string
  max_points_source?: 'official' | 'rubric' | 'paper' | 'shared_rule' | 'teacher'
  max_points_evidence?: string
  paper_path?: string
  question_type?: string
  reference_answer?: string
  answer_evidence?: string
  primary_kp?: string
  secondary_kps?: string[]
  scoring_mode?: 'regular' | 'optional' | 'bonus' | 'excluded'
}

export interface CandidateReviewDraft {
  edits: Record<string, CandidateReviewDraftItem>
  paperMax: {
    paperMax: string
    source: 'official' | 'rubric' | 'paper' | 'shared_rule' | 'teacher'
    evidence: string
  } | null
  matchedItemIds: string[]
  unmatchedItemIds: string[]
  mismatchedItems: CandidateMismatchedItem[]
  oversizedFields: CandidateOversizedField[]
}

function asNonEmptyString(val: unknown): string | undefined {
  if (typeof val !== 'string') return undefined
  const s = val.trim()
  return s ? s : undefined
}

/**
 * 严格 UTF-8 解码（fatal: true）：遇到非法字节直接抛错，避免 File.text() 静默替换成 U+FFFD。
 */
export function decodeStrictUtf8(buffer: ArrayBuffer | Uint8Array): string {
  const bytes = buffer instanceof Uint8Array ? buffer : new Uint8Array(buffer)
  return new TextDecoder('utf-8', { fatal: true }).decode(bytes)
}

/**
 * 校验任务项与目标试卷计分项是否严格一一对应（item_id 与 source_label 均须一致）。
 */
export function isTaskAlignedWithPaper(
  task: PaperTask | null | undefined,
  existingItems: ExistingReviewItemRef[],
): boolean {
  if (!task || !Array.isArray(task.items) || task.items.length === 0) return false
  const byId = new Map<string, string>()
  for (const it of existingItems) {
    byId.set(it.item_id, it.source_label.trim())
  }
  if (byId.size !== task.items.length) return false
  for (const it of task.items) {
    const expected = byId.get(it.item_id)
    if (expected === undefined || expected !== it.source_label.trim()) {
      return false
    }
  }
  return true
}

/**
 * 把外部 AI 校验通过的净化载荷映射为 D3 共用核对页的预填草稿（纯函数）。
 *
 * - 必须同时校验 item_id 与 source_label 一致：缺失 item_id 进 unmatchedItemIds，
 *   source_label 不一致进 mismatchedItems 并拒绝带入，防止跨卷或重排错位；
 * - 缺失满分保持 undefined（绝不填 0 或从最高分倒推）；
 * - scoring_mode="unknown" 不覆盖原项，防止向 D3 确认接口发送非法枚举；
 * - 超长文本（如 reference_answer > 512 字）保留原文绝不静默截断，并记入
 *   oversizedFields 提示教师修正；
 * - 不写入正式数据，最终由教师在核对页人工确认。
 */
export function buildCandidateReviewDraft(
  existingItems: ExistingReviewItemRef[],
  payload: Record<string, unknown> | null,
): CandidateReviewDraft {
  const existingById = new Map<string, string>()
  for (const it of existingItems) {
    existingById.set(it.item_id, it.source_label.trim())
  }

  const edits: Record<string, CandidateReviewDraftItem> = {}
  const matchedItemIds: string[] = []
  const unmatchedItemIds: string[] = []
  const mismatchedItems: CandidateMismatchedItem[] = []
  const oversizedFields: CandidateOversizedField[] = []

  const rawItems = Array.isArray(payload?.['items'])
    ? (payload?.['items'] as Array<Record<string, unknown>>)
    : []

  for (const row of rawItems) {
    if (!row || typeof row !== 'object') continue
    const itemId = asNonEmptyString(row['item_id'])
    if (!itemId) continue
    const expectedLabel = existingById.get(itemId)
    if (expectedLabel === undefined) {
      unmatchedItemIds.push(itemId)
      continue
    }
    const actualLabel = asNonEmptyString(row['source_label']) ?? ''
    if (actualLabel !== expectedLabel) {
      mismatchedItems.push({
        item_id: itemId,
        expected_label: expectedLabel,
        actual_label: actualLabel,
      })
      continue
    }

    const recordLimit = (field: keyof typeof REVIEW_FIELD_LIMITS, text: string) => {
      const limit = REVIEW_FIELD_LIMITS[field]
      if (text.length > limit) {
        oversizedFields.push({ item_id: itemId, field, length: text.length, limit })
      }
    }

    const draft: CandidateReviewDraftItem = {}
    const maxPts = row['max_points']
    if (typeof maxPts === 'number' && Number.isFinite(maxPts) && maxPts > 0) {
      draft.max_points = String(maxPts)
    }
    const ptsSrc = asNonEmptyString(row['points_source'])
    if (ptsSrc && VALID_POINTS_SOURCES.has(ptsSrc)) {
      draft.max_points_source = ptsSrc as CandidateReviewDraftItem['max_points_source']
    }
    const ptsRef = asNonEmptyString(row['points_ref'])
    const ptsEv = asNonEmptyString(row['points_evidence'])
    const combinedEvidence = [ptsRef, ptsEv].filter(Boolean).join(' · ')
    if (combinedEvidence) {
      recordLimit('max_points_evidence', combinedEvidence)
      draft.max_points_evidence = combinedEvidence
    }
    const qPath = asNonEmptyString(row['question_path'])
    if (qPath) {
      recordLimit('paper_path', qPath)
      draft.paper_path = qPath
    }
    const kind = asNonEmptyString(row['kind'])
    if (kind) {
      recordLimit('question_type', kind)
      draft.question_type = kind
    }
    const refAns = asNonEmptyString(row['reference_answer'])
    if (refAns) {
      recordLimit('reference_answer', refAns)
      draft.reference_answer = refAns
    }
    const ansRef = asNonEmptyString(row['answer_ref'])
    if (ansRef) {
      recordLimit('answer_evidence', ansRef)
      draft.answer_evidence = ansRef
    }
    const primaryTopic = asNonEmptyString(row['primary_topic'])
    if (primaryTopic) {
      recordLimit('primary_kp', primaryTopic)
      draft.primary_kp = primaryTopic
    }
    if (Array.isArray(row['secondary_topics'])) {
      const secs = (row['secondary_topics'] as unknown[])
        .map(asNonEmptyString)
        .filter((s): s is string => Boolean(s))
      if (secs.length > 0) draft.secondary_kps = secs
    }
    const mode = asNonEmptyString(row['scoring_mode'])
    if (mode && VALID_SCORING_MODES.has(mode)) {
      draft.scoring_mode = mode as CandidateReviewDraftItem['scoring_mode']
    }
    if (Object.keys(draft).length > 0) {
      edits[itemId] = draft
      matchedItemIds.push(itemId)
    }
  }

  let paperMax: CandidateReviewDraft['paperMax'] = null
  const rawPaperMax = payload?.['paper_max']
  if (typeof rawPaperMax === 'number' && Number.isFinite(rawPaperMax) && rawPaperMax > 0) {
    paperMax = {
      paperMax: String(rawPaperMax),
      source: 'paper',
      evidence: asNonEmptyString(payload?.['paper_max_ref']) ?? '',
    }
  }

  return { edits, paperMax, matchedItemIds, unmatchedItemIds, mismatchedItems, oversizedFields }
}
