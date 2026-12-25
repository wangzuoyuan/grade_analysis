'use client'

/**
 * 外部 AI 通道（D4 / #20）：按本场生成完整提示词并回填解析结果预览。
 *
 * 与「系统内解析」并列：应用不需要任何模型密钥、全程不调用后端模型，
 * 断网也能生成提示词与回填校验。教师用本地成绩表的表头（不含学生行）
 * 生成任务，提示词可预览、复制（失败自动走下载）、下载；AI 返回的
 * JSON 支持粘贴或 UTF-8 文件导入，先限大小、解析和校验再展示预览。
 * 未确认不写正式数据；上次校验通过的结果在本场任务内持续保留。
 * 确认动作由 #19 核对页负责（D2 持久化上线后接线）。
 */

import { useEffect, useMemo, useRef, useState } from 'react'
import { AlertTriangle, CheckCircle2, ClipboardList, Copy, Download, Link2, Loader2, Upload } from 'lucide-react'

import { listManagedExams, type ManagedExam } from '@/lib/api-v1'
import {
  confirmPaperGroups,
  confirmPaperItems,
  confirmPaperMax,
  confirmWholePaper,
  fetchItemAnalysisOverview,
  fetchPaperReview,
  unconfirmPaper,
  type ConfirmResponse,
  type ItemConfirmEntryPayload,
  type PaperReviewResponse,
  type PointsSource,
} from '@/lib/item-analysis-api'
import {
  ISSUE_RETRY_HINTS,
  MAX_RESPONSE_BYTES,
  PaperChannelError,
  buildCandidateReviewDraft,
  decodeStrictUtf8,
  downloadTextFile,
  generatePaperPrompt,
  isTaskAlignedWithPaper,
  parseCatalogText,
  parseColumnsText,
  previewPaperResult,
  type PaperPreviewResponse,
  type PaperPromptResponse,
} from '@/lib/paper-channel-api'
import { useWorkspace } from '@/lib/workspace'
import { PaperItemReviewPanel } from '@/components/scores/PaperItemReviewPanel'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'

const LAST_RESULT_KEY = 'paper-channel-last-result:'
const ACTIVE_TASK_KEY = 'paper-channel-active-task:'

interface LastValidResult {
  task_id: string
  paper_version_id: number | null
  payload: Record<string, unknown> | null
  summary: string
  verifiable_total: boolean
  verified_total: number | null
  saved_at: string
}

interface ActiveTaskRecord {
  paper_version_id: number | null
  gen: PaperPromptResponse
  saved_at: string
}

function taskScopeKey(paperVersionId: number | null): string {
  return paperVersionId != null ? `paper:${String(paperVersionId)}` : 'offline'
}

function loadActiveTask(paperVersionId: number | null): ActiveTaskRecord | null {
  try {
    const raw = window.localStorage.getItem(ACTIVE_TASK_KEY + taskScopeKey(paperVersionId))
    if (!raw) return null
    const parsed = JSON.parse(raw) as ActiveTaskRecord
    if (!parsed || !parsed.gen?.task?.task_id) return null
    return (parsed.paper_version_id ?? null) === paperVersionId ? parsed : null
  } catch {
    return null
  }
}

function saveActiveTask(paperVersionId: number | null, gen: PaperPromptResponse): void {
  try {
    const record: ActiveTaskRecord = {
      paper_version_id: paperVersionId,
      gen,
      saved_at: new Date().toISOString(),
    }
    window.localStorage.setItem(ACTIVE_TASK_KEY + taskScopeKey(paperVersionId), JSON.stringify(record))
  } catch {
    // 本地持久化失败不阻塞提示词展示
  }
}

function loadLastResult(taskId: string, paperVersionId: number | null): LastValidResult | null {
  try {
    const raw = window.localStorage.getItem(LAST_RESULT_KEY + taskId)
    if (!raw) return null
    const parsed = JSON.parse(raw) as LastValidResult
    if (!parsed || parsed.task_id !== taskId) return null
    if ((parsed.paper_version_id ?? null) !== paperVersionId) return null
    if (parsed.payload && parsed.payload['task_id'] !== taskId) return null
    return parsed
  } catch {
    return null
  }
}

function saveLastResult(result: LastValidResult): void {
  try {
    window.localStorage.setItem(LAST_RESULT_KEY + result.task_id, JSON.stringify(result))
  } catch {
    // 本地保留失败不阻塞预览展示（例如隐私模式），仅跳过持久化
  }
}

function fieldText(row: Record<string, unknown>, key: string): string {
  const value = row[key]
  if (value == null) return '—'
  return String(value)
}

function pointsText(row: Record<string, unknown>): string {
  const value = row['max_points']
  if (value == null) return '未知'
  return String(value)
}

function statusBadge(status: string) {
  if (status === 'candidate') {
    return <Badge variant="success">candidate</Badge>
  }
  if (status === 'review') {
    return <Badge variant="warning">review</Badge>
  }
  return <Badge variant="outline">{status || '—'}</Badge>
}

export function ExternalAiParsePanel() {
  const { filter, scope } = useWorkspace()
  const [urlAcademicYearId, setUrlAcademicYearId] = useState<number | null>(null)
  const academicYearId = filter.academic_year_id ?? urlAcademicYearId
  const subject = scope?.subject ?? null

  // 关联 D2/D3 试卷版本（可选：无卷时也可离线手工粘贴表头）
  const [linkedPaperVersionId, setLinkedPaperVersionId] = useState<number | null>(null)
  const [linkedExamKey, setLinkedExamKey] = useState<string>('')
  const [availableVersions, setAvailableVersions] = useState<
    Array<{ id: number; paper_variant: string; version_no: number; status: string }>
  >([])
  const [linkedReview, setLinkedReview] = useState<PaperReviewResponse | null>(null)
  const [linkedLoading, setLinkedLoading] = useState(false)
  const [linkedError, setLinkedError] = useState<string | null>(null)
  const [showReviewPanel, setShowReviewPanel] = useState(false)
  const [reviewKey, setReviewKey] = useState(0)

  // 第一步：生成提示词
  const [exams, setExams] = useState<ManagedExam[]>([])
  const [examName, setExamName] = useState('')
  const [paperLabel, setPaperLabel] = useState('正卷')
  const [notes, setNotes] = useState('')
  const [columnsText, setColumnsText] = useState('')
  const [catalogText, setCatalogText] = useState('')
  const [genBusy, setGenBusy] = useState(false)
  const [genError, setGenError] = useState<string | null>(null)
  const [gen, setGen] = useState<PaperPromptResponse | null>(null)
  // 任务来源试卷版本：null 表示离线手工表头任务，禁止跨卷或离线→关联卷复用
  const [genPaperVersionId, setGenPaperVersionId] = useState<number | null>(null)
  const [copyFailed, setCopyFailed] = useState(false)

  // 请求序号与活跃作用域引用：切卷 / 改表单 / 换任务 / 改文本 / 换文件时递增，
  // 丢弃所有在途迟到的加载、生成、文件读取与校验响应。
  const linkedReqIdRef = useRef(0)
  const genReqIdRef = useRef(0)
  const fileReqIdRef = useRef(0)
  const previewReqIdRef = useRef(0)
  const activePaperVersionIdRef = useRef<number | null>(null)
  const activeTaskIdRef = useRef<string | null>(null)
  const responseTextRef = useRef('')
  const [urlReady, setUrlReady] = useState(false)

  // 第二步：回填解析结果
  const [responseText, setResponseText] = useState('')
  const [responseFileName, setResponseFileName] = useState<string | null>(null)
  const [fileError, setFileError] = useState<string | null>(null)
  const [previewBusy, setPreviewBusy] = useState(false)
  const [previewError, setPreviewError] = useState<string | null>(null)
  const [preview, setPreview] = useState<PaperPreviewResponse | null>(null)
  const [lastValid, setLastValid] = useState<LastValidResult | null>(null)

  /** 作废当前任务内在途校验并清除「本次校验」提示，保留已通过的历史结果 lastValid。 */
  function invalidateCurrentPreview() {
    previewReqIdRef.current += 1
    setPreviewBusy(false)
    setPreview(null)
    setPreviewError(null)
  }

  /** 作废第一步在途生成请求（如生成期间修改表单），保留已生效的任务与候选。 */
  function invalidateInFlightGenerate() {
    genReqIdRef.current += 1
    setGenBusy(false)
    setGenError(null)
  }

  function resetCandidateState() {
    fileReqIdRef.current += 1
    responseTextRef.current = ''
    invalidateCurrentPreview()
    setLastValid(null)
    setShowReviewPanel(false)
    setResponseText('')
    setResponseFileName(null)
    setFileError(null)
    setReviewKey(k => k + 1)
  }

  function resetTaskAndCandidateState() {
    invalidateInFlightGenerate()
    activeTaskIdRef.current = null
    setGen(null)
    setGenPaperVersionId(null)
    setCopyFailed(false)
    resetCandidateState()
  }

  // 从 URL 读取 paper_version_id / exam_key / academic_year_id（从小题分析页跳转带入）
  useEffect(() => {
    if (typeof window === 'undefined') return
    const sp = new URLSearchParams(window.location.search)
    const pvRaw = sp.get('paper_version_id')
    const pvNum = pvRaw ? Number(pvRaw) : NaN
    if (Number.isFinite(pvNum) && pvNum > 0) {
      setLinkedPaperVersionId(pvNum)
    }
    const ek = sp.get('exam_key')
    if (ek) setLinkedExamKey(ek)
    const ayRaw = sp.get('academic_year_id')
    const ayNum = ayRaw ? Number(ayRaw) : NaN
    if (Number.isFinite(ayNum) && ayNum > 0) {
      setUrlAcademicYearId(ayNum)
    }
    setUrlReady(true)
  }, [])

  useEffect(() => {
    let active = true
    if (academicYearId == null) {
      setExams([])
      return
    }
    listManagedExams('teaching', { academic_year_id: academicYearId })
      .then(res => {
        if (!active) return
        setExams(subject ? res.exams.filter(e => e.subject === subject) : res.exams)
      })
      .catch(() => {
        // 考试清单仅作建议（datalist），失败不阻塞手工输入
        if (active) setExams([])
      })
    return () => {
      active = false
    }
  }, [academicYearId, subject])

  // 当选择/带入某场考试时，拉取该考次下已建的试卷版本供按卷关联
  useEffect(() => {
    const matchedExam =
      exams.find(e => e.key === linkedExamKey) ??
      (examName.trim() ? exams.find(e => e.exam_name === examName.trim()) : undefined)
    const targetKey = linkedExamKey || matchedExam?.key || ''
    if (!targetKey) {
      setAvailableVersions([])
      return
    }
    let active = true
    fetchItemAnalysisOverview({ examKey: targetKey, academicYearId })
      .then(res => {
        if (!active) return
        setAvailableVersions(res.paper_versions ?? [])
      })
      .catch(() => {
        if (active) setAvailableVersions([])
      })
    return () => {
      active = false
    }
  }, [exams, examName, linkedExamKey, academicYearId])

  async function loadLinkedReview(paperVersionId: number, syncForm: boolean) {
    const reqId = ++linkedReqIdRef.current
    setLinkedLoading(true)
    setLinkedError(null)
    try {
      const res = await fetchPaperReview({ paperVersionId, academicYearId })
      if (reqId !== linkedReqIdRef.current) return
      setLinkedReview(res)
      if (syncForm) {
        setExamName(res.paper_version.exam_name)
        setPaperLabel(res.paper_version.paper_variant)
        const lines = res.items.map(it =>
          it.question_no ? `${it.source_label}|第${it.question_no}题${it.sub_no ? `(${it.sub_no})` : ''}` : it.source_label,
        )
        setColumnsText(lines.join('\n'))
        // 仅恢复同卷且题项 (item_id, source_label) 完全对齐的活跃任务与上次通过结果
        const saved = loadActiveTask(paperVersionId)
        if (saved && isTaskAlignedWithPaper(saved.gen.task, res.items)) {
          activeTaskIdRef.current = saved.gen.task.task_id
          setGen(saved.gen)
          setGenPaperVersionId(paperVersionId)
          setLastValid(loadLastResult(saved.gen.task.task_id, paperVersionId))
        }
      }
    } catch (err) {
      if (reqId !== linkedReqIdRef.current) return
      setLinkedReview(null)
      setLinkedError(err instanceof Error ? err.message : '加载试卷版本失败')
    } finally {
      if (reqId === linkedReqIdRef.current) {
        setLinkedLoading(false)
      }
    }
  }

  // 切换关联卷或解除关联：立即作废旧任务、预览、上次结果与核对草稿，并丢弃在途响应
  useEffect(() => {
    if (!urlReady) return
    activePaperVersionIdRef.current = linkedPaperVersionId
    linkedReqIdRef.current += 1
    setLinkedLoading(false)
    setLinkedError(null)
    setLinkedReview(null)
    resetTaskAndCandidateState()

    if (linkedPaperVersionId == null) {
      const savedOffline = loadActiveTask(null)
      if (savedOffline) {
        activeTaskIdRef.current = savedOffline.gen.task.task_id
        setGen(savedOffline.gen)
        setGenPaperVersionId(null)
        setLastValid(loadLastResult(savedOffline.gen.task.task_id, null))
      }
      return
    }
    loadLinkedReview(linkedPaperVersionId, true)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [urlReady, linkedPaperVersionId, academicYearId])

  const columnPreview = useMemo(() => parseColumnsText(columnsText), [columnsText])
  const catalogItems = useMemo(() => parseCatalogText(catalogText), [catalogText])

  async function handleGenerate() {
    setGenError(null)
    if (
      linkedPaperVersionId != null &&
      (linkedLoading || !linkedReview || linkedReview.paper_version.id !== linkedPaperVersionId)
    ) {
      setGenError('关联试卷版本正在加载，请稍候再生成提示词')
      return
    }
    const originPaperVersionId = linkedReview ? linkedReview.paper_version.id : null
    // 关联试卷版本时锁定使用该卷真实计分项（item_id + source_label），
    // 禁止通过可编辑文本按下标盲目分配旧 ID。
    const requestColumns = linkedReview
      ? linkedReview.items.map(it => ({
          item_id: it.item_id,
          source_label: it.source_label,
          hint: it.question_no ? `第${it.question_no}题${it.sub_no ? `(${it.sub_no})` : ''}` : undefined,
          has_answer_column: it.has_answer_col,
        }))
      : columnPreview.columns
    if (requestColumns.length === 0) {
      setGenError('请先粘贴成绩表的计分列表头（只复制表头行，不要带学生数据行）')
      return
    }
    const reqId = ++genReqIdRef.current
    setGenBusy(true)
    try {
      const res = await generatePaperPrompt({
        exam_name: examName.trim() || undefined,
        subject: subject ?? undefined,
        paper_label: paperLabel.trim(),
        notes: notes.trim() || undefined,
        columns: requestColumns,
        catalog: catalogItems.length > 0 ? catalogItems : undefined,
        academic_year_id: academicYearId ?? undefined,
      })
      if (reqId !== genReqIdRef.current || originPaperVersionId !== activePaperVersionIdRef.current) {
        return
      }
      activeTaskIdRef.current = res.task.task_id
      setGen(res)
      setGenPaperVersionId(originPaperVersionId)
      setCopyFailed(false)
      saveActiveTask(originPaperVersionId, res)
      // 同一试卷也可以生成新任务，旧任务的校验和文件读取不能回填新任务。
      resetCandidateState()
    } catch (err) {
      if (reqId !== genReqIdRef.current) return
      setGenError(err instanceof PaperChannelError ? err.message : '生成失败，请稍后重试')
    } finally {
      if (reqId === genReqIdRef.current) {
        setGenBusy(false)
      }
    }
  }

  async function handleCopyPrompt() {
    if (!gen) return
    try {
      await navigator.clipboard.writeText(gen.prompt)
      setCopyFailed(false)
    } catch {
      // 剪贴板失败（无权限/非安全上下文等）：明确提示并自动走下载路径
      setCopyFailed(true)
      downloadTextFile(`提示词-${gen.task.task_id}.txt`, gen.prompt)
    }
  }

  function handleDownloadPrompt() {
    if (!gen) return
    downloadTextFile(`提示词-${gen.task.task_id}.txt`, gen.prompt)
  }

  function handleResponseTextChange(nextText: string) {
    fileReqIdRef.current += 1
    // 同一任务内粘贴/编辑 JSON：作废在途校验、复位 busy、清除本次提示，保留上次通过结果
    invalidateCurrentPreview()
    responseTextRef.current = nextText
    setResponseText(nextText)
    setResponseFileName(null)
    setFileError(null)
  }

  function handleFile(file: File | null) {
    setFileError(null)
    if (!file) return
    const reqId = ++fileReqIdRef.current
    if (file.size > MAX_RESPONSE_BYTES) {
      setFileError(`文件超过 ${Math.round(MAX_RESPONSE_BYTES / 10000) / 100}MB 上限，请确认是纯 JSON 解析结果`)
      return
    }
    const capturedTaskId = activeTaskIdRef.current
    const capturedPaperVersionId = activePaperVersionIdRef.current
    // 替换文件时同步作废在途校验与本次提示，历史通过结果仍以「上次结果」保留
    invalidateCurrentPreview()
    file
      .arrayBuffer()
      .then(buf => {
        if (
          reqId !== fileReqIdRef.current ||
          capturedTaskId !== activeTaskIdRef.current ||
          capturedPaperVersionId !== activePaperVersionIdRef.current
        ) {
          return
        }
        const text = decodeStrictUtf8(buf)
        invalidateCurrentPreview()
        responseTextRef.current = text
        setResponseText(text)
        setResponseFileName(file.name)
      })
      .catch(() => {
        if (reqId !== fileReqIdRef.current) return
        setFileError('文件读取失败，请确认是 UTF-8 编码的文本文件（检测到非法 UTF-8 字节）')
      })
  }

  async function handlePreview() {
    if (!gen) return
    setPreviewError(null)
    if (!responseText.trim()) {
      setPreviewError('请先粘贴外部 AI 返回的 JSON，或选择 UTF-8 文件导入')
      return
    }
    const reqId = ++previewReqIdRef.current
    const activeTask = gen.task
    const originPaperVersionId = genPaperVersionId
    const submittedText = responseText
    setPreviewBusy(true)
    try {
      const res = await previewPaperResult(activeTask, submittedText)
      if (
        reqId !== previewReqIdRef.current ||
        activeTask.task_id !== activeTaskIdRef.current ||
        originPaperVersionId !== activePaperVersionIdRef.current ||
        submittedText !== responseTextRef.current
      ) {
        return
      }
      if (res.ok && (res.task_id !== activeTask.task_id || res.payload?.['task_id'] !== activeTask.task_id)) {
        setPreviewError('校验结果与当前任务不一致，请重新校验')
        return
      }
      setPreview(res)
      if (res.ok && res.payload) {
        const record: LastValidResult = {
          task_id: activeTask.task_id,
          paper_version_id: originPaperVersionId,
          payload: res.payload,
          summary: res.summary,
          verifiable_total: res.verifiable_total,
          verified_total: res.verified_total,
          saved_at: new Date().toISOString(),
        }
        setLastValid(record)
        saveLastResult(record)
        if (linkedReview && originPaperVersionId === linkedReview.paper_version.id) {
          setReviewKey(k => k + 1)
        }
      }
      // 校验失败时不覆盖 lastValid：上次校验通过的结果继续保留在下方
    } catch (err) {
      if (
        reqId !== previewReqIdRef.current ||
        activeTask.task_id !== activeTaskIdRef.current ||
        originPaperVersionId !== activePaperVersionIdRef.current ||
        submittedText !== responseTextRef.current
      ) {
        return
      }
      setPreviewError(err instanceof PaperChannelError ? err.message : '校验请求失败，请稍后重试')
    } finally {
      if (reqId === previewReqIdRef.current && activeTask.task_id === activeTaskIdRef.current) {
        setPreviewBusy(false)
      }
    }
  }

  function toConfirmResults(res: ConfirmResponse): { confirmed: number; rejected: number; messages: string[] } {
    const messages: string[] = []
    for (const r of res.results ?? []) {
      if (r.status === 'rejected' && r.message) messages.push(`${r.item_id}：${r.message}`)
    }
    if (res.message) messages.push(res.message)
    return {
      confirmed: res.confirmed_count ?? 0,
      rejected: res.rejected_count ?? 0,
      messages,
    }
  }

  async function handleConfirmItems(payload: {
    items: ItemConfirmEntryPayload[]
    onlyConfident: boolean
    requestId: string
    scope?: { question_no_from: string; question_no_to: string }
    defaults?: Partial<Omit<ItemConfirmEntryPayload, 'item_id'>>
  }) {
    if (!linkedReview || !taskBoundToLinkedPaper) {
      throw new Error('当前候选结果未绑定到此试卷版本，请重新为本卷生成提示词并校验')
    }
    const res = await confirmPaperItems({
      paperVersionId: linkedReview.paper_version.id,
      baseRevision: linkedReview.paper_version.revision_counter,
      requestId: payload.requestId,
      onlyConfident: payload.onlyConfident,
      scope: payload.scope,
      defaults: payload.defaults,
      items: payload.items,
    })
    return toConfirmResults(res)
  }

  async function handleConfirmGroup(payload: {
    groupKey: string
    maxPoints: number
    source: PointsSource
    evidence: string
    requestId: string
  }) {
    if (!linkedReview || !taskBoundToLinkedPaper) {
      throw new Error('当前候选结果未绑定到此试卷版本')
    }
    const res = await confirmPaperGroups({
      paperVersionId: linkedReview.paper_version.id,
      baseRevision: linkedReview.paper_version.revision_counter,
      requestId: payload.requestId,
      groups: [
        {
          group_key: payload.groupKey,
          max_points: payload.maxPoints,
          max_points_source: payload.source,
          max_points_evidence: payload.evidence || null,
        },
      ],
    })
    const rejected = (res.results ?? []).find(r => r.status === 'rejected')
    if (rejected) return { ok: false, message: rejected.message }
    return { ok: true, message: '题组满分已确认。' }
  }

  async function handleConfirmPaperMax(payload: {
    paperMax: number
    source: PointsSource
    evidence: string
    requestId: string
  }) {
    if (!linkedReview || !taskBoundToLinkedPaper) {
      throw new Error('当前候选结果未绑定到此试卷版本')
    }
    const res = await confirmPaperMax({
      paperVersionId: linkedReview.paper_version.id,
      baseRevision: linkedReview.paper_version.revision_counter,
      requestId: payload.requestId,
      paperMax: payload.paperMax,
      source: payload.source,
      evidence: payload.evidence || null,
    })
    if (!res.success) return { ok: false, message: res.message }
    return {
      ok: true,
      message: res.verifiable ? '全卷总分已确认（可核对一致）。' : `全卷总分已确认（${res.skip_reason ?? '未核对'}）。`,
    }
  }

  async function handleConfirmPaper(payload: { requestId: string }) {
    if (!linkedReview || !taskBoundToLinkedPaper) {
      throw new Error('当前候选结果未绑定到此试卷版本')
    }
    const res = await confirmWholePaper({
      paperVersionId: linkedReview.paper_version.id,
      baseRevision: linkedReview.paper_version.revision_counter,
      requestId: payload.requestId,
    })
    if (!res.success) {
      const problems = (res.problems ?? []).map(p => p.detail ?? p.message).filter(Boolean)
      throw new Error(problems.length > 0 ? problems.join('；') : (res.message ?? '整卷确认未通过'))
    }
    return {
      ok: true,
      message: res.warning ? `整卷已确认。${res.warning}` : '整卷已确认（服务端复核通过）。',
    }
  }

  async function handleUnconfirm(payload: { itemIds: string[]; requestId: string }) {
    if (!linkedReview) throw new Error('未关联试卷版本')
    await unconfirmPaper({
      paperVersionId: linkedReview.paper_version.id,
      baseRevision: linkedReview.paper_version.revision_counter,
      requestId: payload.requestId,
      itemIds: payload.itemIds,
    })
    return { ok: true, message: '已撤销确认：值保留可修改，整卷确认口径同步失效。' }
  }

  const activeTaskId = gen?.task.task_id ?? null

  const currentPreviewValid =
    activeTaskId != null &&
    preview?.ok === true &&
    preview.payload != null &&
    preview.task_id === activeTaskId &&
    preview.payload['task_id'] === activeTaskId

  const currentLastValidMatches =
    activeTaskId != null &&
    lastValid != null &&
    lastValid.task_id === activeTaskId &&
    lastValid.paper_version_id === genPaperVersionId &&
    lastValid.payload != null &&
    lastValid.payload['task_id'] === activeTaskId

  const shownItemsSource: { payload: Record<string, unknown> | null; label: string } =
    currentPreviewValid && preview?.payload
      ? { payload: preview.payload, label: '本次校验通过的解析结果（未写入正式数据）' }
      : currentLastValidMatches && lastValid
        ? { payload: lastValid.payload, label: '上次校验通过的结果（本场保留，未写入正式数据）' }
        : { payload: null, label: '' }

  const taskBoundToLinkedPaper =
    linkedReview != null &&
    gen != null &&
    genPaperVersionId === linkedReview.paper_version.id &&
    isTaskAlignedWithPaper(gen.task, linkedReview.items)

  const candidateDraft = useMemo(() => {
    if (
      !linkedReview ||
      !taskBoundToLinkedPaper ||
      !shownItemsSource.payload ||
      shownItemsSource.payload['task_id'] !== activeTaskId
    ) {
      return null
    }
    return buildCandidateReviewDraft(
      linkedReview.items.map(it => ({ item_id: it.item_id, source_label: it.source_label })),
      shownItemsSource.payload,
    )
  }, [linkedReview, taskBoundToLinkedPaper, shownItemsSource.payload, activeTaskId])

  const shownItems = Array.isArray(shownItemsSource.payload?.['items'])
    ? (shownItemsSource.payload?.['items'] as Array<Record<string, unknown>>)
    : null

  return (
    <div className="space-y-4" data-testid="external-ai-parse-panel">
      <Card>
        <CardHeader>
          <CardTitle>试卷解析 · 外部 AI 通道</CardTitle>
          <CardDescription>
            使用你自己的外部 AI 与本地成绩表完成逐卷解析：应用不需要任何模型密钥，全程不调用后端模型，断网也能生成提示词与回填校验。
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-2 text-sm leading-relaxed text-slate-600">
          <p>
            1. 从本地成绩表只复制<b>表头行</b>（计分列名，不要带学生数据行）粘贴到下方，生成本场专用提示词；系统自动脱敏并核查异常表头。
          </p>
          <p>
            2. 把提示词全文与<b>空白试卷</b>一起发给你的外部 AI：参考答案可以附在卷内（如卷末答案区），独立评分细则可选提供；无需上传原卷到本应用。
          </p>
          <p>
            3. 把 AI 返回的<b>完整纯 JSON</b> 保存下来（不要加 Markdown 围栏），粘贴或以 UTF-8 文件导入回填；校验通过仅生成预览，
            <b>不写入正式数据</b>，关联试卷版本后可直接进入共用题目核对页由教师逐项确认。
          </p>
          <div className="flex flex-wrap items-center gap-2 pt-1 text-xs" data-testid="linked-paper-bar">
            <Link2 className="h-3.5 w-3.5 text-slate-400" />
            <span className="font-medium text-slate-600">关联试卷版本（可选）：</span>
            {availableVersions.length > 0 ? (
              <select
                aria-label="关联试卷版本"
                value={linkedPaperVersionId != null ? String(linkedPaperVersionId) : ''}
                onChange={e => {
                  const v = e.target.value ? Number(e.target.value) : null
                  setLinkedPaperVersionId(v)
                }}
                className="rounded border border-slate-200 bg-white pl-2 py-1 text-xs"
              >
                <option value="">不关联（仅离线生成与预览）</option>
                {availableVersions.map(v => (
                  <option key={v.id} value={String(v.id)}>
                    {v.paper_variant} · v{String(v.version_no)}（{v.status === 'confirmed' ? '已确认' : '草稿'}）
                  </option>
                ))}
              </select>
            ) : null}
            {linkedReview ? (
              <Badge variant="outline">
                已关联：{linkedReview.paper_version.exam_name} · {linkedReview.paper_version.paper_variant} v
                {String(linkedReview.paper_version.version_no)}（{String(linkedReview.items.length)} 项）
              </Badge>
            ) : linkedLoading ? (
              <span className="text-slate-400">正在加载试卷计分列…</span>
            ) : (
              <span className="text-slate-400">未关联（可直接手工粘贴表头，断网可用）</span>
            )}
            {linkedReview ? (
              <Button
                size="sm"
                variant="ghost"
                className="h-6 px-2 text-xs"
                onClick={() => setLinkedPaperVersionId(null)}
              >
                解除关联
              </Button>
            ) : null}
            {linkedError ? <span className="text-danger-500">{linkedError}</span> : null}
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>第一步 · 生成本场提示词</CardTitle>
          <CardDescription>
            任务只包含卷别、任务号与去身份计分列；学生姓名、学号、分数、作答、备注、密钥不得进入任务，异常表头会先核查提示。
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-3">
          <div className="grid gap-3 md:grid-cols-3">
            <label className="text-sm">
              <span className="mb-1 block font-medium">本场考试{subject ? `（${subject}）` : ''}</span>
              <input
                className="w-full rounded-md border border-slate-200 px-2 py-1.5 text-sm"
                list="paper-channel-exam-options"
                value={examName}
                onChange={e => {
                  invalidateInFlightGenerate()
                  setExamName(e.target.value)
                }}
                placeholder="选择或输入考试名称"
              />
              <datalist id="paper-channel-exam-options">
                {exams.map(e => (
                  <option key={e.key} value={e.exam_name} />
                ))}
              </datalist>
            </label>
            <label className="text-sm">
              <span className="mb-1 block font-medium">卷别</span>
              <input
                className="w-full rounded-md border border-slate-200 px-2 py-1.5 text-sm"
                value={paperLabel}
                onChange={e => {
                  invalidateInFlightGenerate()
                  setPaperLabel(e.target.value)
                }}
                placeholder="正卷 / A卷 / 重排版次"
              />
            </label>
            <label className="text-sm">
              <span className="mb-1 block font-medium">本卷特别说明（可选）</span>
              <input
                className="w-full rounded-md border border-slate-200 px-2 py-1.5 text-sm"
                value={notes}
                onChange={e => {
                  invalidateInFlightGenerate()
                  setNotes(e.target.value)
                }}
                placeholder="如：第5题为选做题"
              />
            </label>
          </div>
          <label className="block text-sm">
            <span className="mb-1 block font-medium">
              {linkedReview
                ? '计分列表头（已锁定为关联试卷的计分列，确保题项编号与核对页严格对应；如需手工改表头请先解除关联）'
                : '计分列表头（从成绩表表头行复制；每行一列，可用「列名|定位提示」；重名列允许，按不同计分项处理）'}
            </span>
            <textarea
              className={`h-32 w-full rounded-md border border-slate-200 px-2 py-1.5 font-mono text-sm ${linkedReview ? 'bg-slate-50 text-slate-600' : ''}`}
              value={columnsText}
              readOnly={Boolean(linkedReview)}
              onChange={e => {
                if (linkedReview) return
                invalidateInFlightGenerate()
                setColumnsText(e.target.value)
              }}
              placeholder={'第1题\n第2题(1)|大题2第1小问\n第2题(2)'}
            />
            <span className="text-xs text-slate-400">
              {linkedReview
                ? `已锁定关联卷 ${String(linkedReview.items.length)} 列`
                : `已识别 ${String(columnPreview.columns.length)} 列${columnPreview.errors.length > 0 ? `，${String(columnPreview.errors.length)} 行有问题` : ''}`}
            </span>
          </label>
          {columnPreview.errors.length > 0 && (
            <ul className="list-disc space-y-0.5 rounded-md bg-danger-50 px-4 py-2 text-xs text-danger-500">
              {columnPreview.errors.map((err, i) => (
                <li key={i}>{err}</li>
              ))}
            </ul>
          )}
          <label className="block text-sm">
            <span className="mb-1 block font-medium">
              标准考点目录（可选；每行「编号 名称」或「名称」，提供后 AI 会优先选用已有编号）
            </span>
            <textarea
              className="h-20 w-full rounded-md border border-slate-200 px-2 py-1.5 font-mono text-sm"
              value={catalogText}
              onChange={e => {
                invalidateInFlightGenerate()
                setCatalogText(e.target.value)
              }}
              placeholder={'M1-1 平抛运动\nM2-1 动量守恒定律'}
            />
          </label>
          <div className="flex items-center gap-3">
            <Button
              onClick={handleGenerate}
              disabled={genBusy || (linkedPaperVersionId != null && (linkedLoading || !linkedReview))}
              data-testid="generate-prompt"
            >
              {genBusy ? <Loader2 className="h-4 w-4 animate-spin" /> : null}
              生成提示词
            </Button>
            {gen && (
              <span className="text-xs text-slate-500" data-testid="task-meta">
                任务号 {gen.task.task_id} · {gen.item_count} 项 · {gen.prompt_chars} 字
              </span>
            )}
          </div>
          {genError && (
            <p className="rounded-md bg-danger-50 px-3 py-2 text-sm text-danger-500" data-testid="gen-error">
              {genError}
            </p>
          )}
          {gen && gen.warnings.length > 0 && (
            <div className="rounded-md bg-warning-50 px-3 py-2 text-sm text-warning-500" data-testid="deid-warnings">
              <p className="flex items-center gap-1 font-medium">
                <AlertTriangle className="h-4 w-4" /> 脱敏核查发现 {gen.warnings.length} 处异常表头，请先核查再使用：
              </p>
              <ul className="mt-1 list-disc space-y-0.5 pl-5 text-xs">
                {gen.warnings.map((w, i) => (
                  <li key={i}>
                    <code>{w.path}</code>：{w.reason}
                  </li>
                ))}
              </ul>
            </div>
          )}
          {gen && (
            <div className="space-y-2" data-testid="prompt-output">
              <pre className="max-h-72 overflow-auto rounded-md bg-slate-50 p-3 text-xs leading-relaxed whitespace-pre-wrap">
                {gen.prompt}
              </pre>
              <div className="flex flex-wrap items-center gap-2">
                <Button variant="outline" onClick={handleCopyPrompt} data-testid="copy-prompt">
                  <Copy className="h-4 w-4" /> 复制提示词
                </Button>
                <Button variant="outline" onClick={handleDownloadPrompt} data-testid="download-prompt">
                  <Download className="h-4 w-4" /> 下载提示词（.txt）
                </Button>
                {copyFailed && (
                  <span className="text-xs text-warning-500">
                    剪贴板不可用，已自动下载提示词文件，请把文件内容发给外部 AI。
                  </span>
                )}
              </div>
            </div>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>第二步 · 回填解析结果</CardTitle>
          <CardDescription>
            支持粘贴或上传 UTF-8 文件（≤2MB）：先限大小、解析和校验，再进入核对确认；未确认不写正式数据。
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-3">
          <textarea
            className="h-40 w-full rounded-md border border-slate-200 px-2 py-1.5 font-mono text-sm"
            value={responseText}
            onChange={e => handleResponseTextChange(e.target.value)}
            placeholder="把外部 AI 返回的完整 JSON 粘贴到这里"
            data-testid="response-input"
          />
          <div className="flex flex-wrap items-center gap-2 text-xs text-slate-500">
            <label className="inline-flex cursor-pointer items-center gap-1 rounded-md border border-slate-200 px-2 py-1 hover:bg-slate-50">
              <Upload className="h-3.5 w-3.5" /> 选择 UTF-8 文件（.json / .txt）
              <input
                type="file"
                accept=".json,.txt,.md,text/plain,application/json"
                className="hidden"
                onChange={e => handleFile(e.target.files?.[0] ?? null)}
                data-testid="response-file"
              />
            </label>
            {responseFileName && <span>已导入文件：{responseFileName}</span>}
          </div>
          {fileError && <p className="text-sm text-danger-500">{fileError}</p>}
          <Button onClick={handlePreview} disabled={previewBusy || !gen} data-testid="validate-response">
            {previewBusy ? <Loader2 className="h-4 w-4 animate-spin" /> : null}
            校验回填
          </Button>
          {!gen && <p className="text-xs text-slate-400">请先在上方生成本场提示词（校验需要任务号）。</p>}
          {previewError && (
            <p className="rounded-md bg-danger-50 px-3 py-2 text-sm text-danger-500" data-testid="preview-error">
              {previewError}
            </p>
          )}

          {preview && (
            <div className="space-y-2" data-testid="preview-result">
              {preview.ok ? (
                <p className="flex items-center gap-1 rounded-md bg-success-50 px-3 py-2 text-sm text-success-500">
                  <CheckCircle2 className="h-4 w-4" /> 校验通过，已生成本场预览（未写入正式数据）。
                </p>
              ) : (
                <div className="rounded-md bg-danger-50 px-3 py-2" data-testid="preview-issues">
                  <p className="text-sm font-medium text-danger-500">
                    校验未通过，共 {preview.issues.length} 处问题；修正后可直接再次提交，不影响已保留的结果。
                  </p>
                  <ul className="mt-1 space-y-1 text-xs text-danger-500">
                    {preview.issues.map((issue, i) => (
                      <li key={i}>
                        <Badge variant="destructive">{issue.code}</Badge>{' '}
                        <code>{issue.path}</code> {issue.message}
                        {ISSUE_RETRY_HINTS[issue.code] && (
                          <span className="mt-0.5 block text-slate-500">重试办法：{ISSUE_RETRY_HINTS[issue.code]}</span>
                        )}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
              <pre className="max-h-40 overflow-auto rounded-md bg-slate-50 p-3 text-xs whitespace-pre-wrap">
                {preview.summary}
              </pre>
              {preview.verifiable_total && preview.verified_total != null && (
                <p className="text-xs text-slate-500">全卷总分核对一致：{preview.verified_total} 分。</p>
              )}
            </div>
          )}

          {shownItems && shownItems.length > 0 && (
            <div className="space-y-3" data-testid="items-preview">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <p className="text-xs font-medium text-slate-500">{shownItemsSource.label}</p>
                {linkedReview && candidateDraft ? (
                  <Button
                    size="sm"
                    variant="default"
                    data-testid="open-d3-review"
                    onClick={() => setShowReviewPanel(prev => !prev)}
                  >
                    <ClipboardList className="h-4 w-4" />
                    {showReviewPanel
                      ? '收起题目核对页'
                      : `进入题目核对页确认（已匹配 ${String(candidateDraft.matchedItemIds.length)} 项）`}
                  </Button>
                ) : (
                  <span className="text-xs text-slate-400">
                    在上方关联已有试卷版本（或从小题分析页进入），即可将候选结果直接带入共用题目核对页确认。
                  </span>
                )}
              </div>
              {linkedReview && candidateDraft && candidateDraft.mismatchedItems.length > 0 && (
                <p className="rounded-md bg-danger-50 px-3 py-1.5 text-xs text-danger-500" data-testid="mismatched-items-warning">
                  有 {candidateDraft.mismatchedItems.length} 项原表列名与当前试卷不一致，已禁止带入核对草稿：
                  {candidateDraft.mismatchedItems
                    .map(m => `${m.item_id}（卷内「${m.expected_label}」≠ 候选「${m.actual_label || '空'}」）`)
                    .join('；')}
                  。
                </p>
              )}
              {linkedReview && candidateDraft && candidateDraft.unmatchedItemIds.length > 0 && (
                <p className="rounded-md bg-warning-50 px-3 py-1.5 text-xs text-warning-500">
                  有 {candidateDraft.unmatchedItemIds.length} 项（{candidateDraft.unmatchedItemIds.join('、')}）未在当前试卷版本中匹配，不会带入核对页；请核对是否选对了试卷版本。
                </p>
              )}
              {linkedReview && candidateDraft && candidateDraft.oversizedFields.length > 0 && (
                <div className="rounded-md bg-warning-50 px-3 py-2 text-xs text-warning-500" data-testid="oversized-fields-warning">
                  <p className="font-medium">
                    以下候选字段超出核对页字数上限（已保留原文、未截断，请在核对页修正后再确认）：
                  </p>
                  <ul className="mt-1 list-disc space-y-0.5 pl-4">
                    {candidateDraft.oversizedFields.map((f, idx) => (
                      <li key={idx}>
                        <code>{f.item_id}.{f.field}</code>：当前 {f.length} 字，上限 {f.limit} 字
                      </li>
                    ))}
                  </ul>
                </div>
              )}
              <div className="max-h-80 overflow-auto rounded-md border border-slate-200">
                <table className="w-full text-left text-xs">
                  <thead className="bg-slate-50 text-slate-500">
                    <tr>
                      <th className="px-2 py-1.5">计分项</th>
                      <th className="px-2 py-1.5">原列名</th>
                      <th className="px-2 py-1.5">卷面题号</th>
                      <th className="px-2 py-1.5">满分</th>
                      <th className="px-2 py-1.5">参考答案</th>
                      <th className="px-2 py-1.5">主考点</th>
                      <th className="px-2 py-1.5">证据位置（文件 · 页码）</th>
                      <th className="px-2 py-1.5">状态</th>
                      <th className="px-2 py-1.5">AI 问题</th>
                    </tr>
                  </thead>
                  <tbody>
                    {shownItems.map((row, i) => (
                      <tr key={i} className="border-t border-slate-100">
                        <td className="px-2 py-1.5 font-mono">{fieldText(row, 'item_id')}</td>
                        <td className="px-2 py-1.5">{fieldText(row, 'source_label')}</td>
                        <td className="px-2 py-1.5">{fieldText(row, 'question_path')}</td>
                        <td className="px-2 py-1.5">{pointsText(row)}</td>
                        <td className="px-2 py-1.5">{fieldText(row, 'reference_answer')}</td>
                        <td className="px-2 py-1.5">{fieldText(row, 'primary_topic')}</td>
                        <td className="px-2 py-1.5 text-slate-500">
                          {fieldText(row, 'question_ref')}
                          {row['answer_ref'] != null ? `；答案：${fieldText(row, 'answer_ref')}` : ''}
                        </td>
                        <td className="px-2 py-1.5">{statusBadge(fieldText(row, 'status'))}</td>
                        <td className="px-2 py-1.5 text-warning-500">
                          {Array.isArray(row['issues']) && row['issues'].length > 0
                            ? (row['issues'] as string[]).join('；')
                            : '—'}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </CardContent>
      </Card>

      {showReviewPanel && linkedReview && candidateDraft && (
        <div data-testid="external-ai-d3-review">
          <PaperItemReviewPanel
            review={linkedReview}
            busy={linkedLoading}
            initialEdits={candidateDraft.edits}
            initialEditsKey={`${String(linkedReview.paper_version.id)}-${gen?.task.task_id ?? 'none'}-${String(reviewKey)}`}
            initialPaperMax={candidateDraft.paperMax}
            onReload={() => loadLinkedReview(linkedReview.paper_version.id, false)}
            onConfirmItems={handleConfirmItems}
            onConfirmGroup={handleConfirmGroup}
            onConfirmPaperMax={handleConfirmPaperMax}
            onConfirmPaper={handleConfirmPaper}
            onUnconfirm={handleUnconfirm}
          />
        </div>
      )}
    </div>
  )
}
