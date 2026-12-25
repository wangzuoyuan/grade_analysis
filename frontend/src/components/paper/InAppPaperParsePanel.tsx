'use client'

/**
 * 系统内试卷解析（D5 / #21）工作台面板。
 *
 * - 与「外部 AI 解析」（D4）并列；切回外部路径绝不自动转发任何材料或提示词。
 * - 严格消费 C3（#16）的 paper_parse 用途绑定（须 image_verified=true）。
 * - 接收 PDF 或按序图片（空白卷必填；独立参考答案、评分细则选填），
 *   本地转图逐页预览，支持重排、勾选参与解析、以及逐页手改内容块范围。
 * - 发送前必须展示接收服务、模型、页面清单与去身份字段，经教师显式确认后才发送。
 * - 支持取消、失败重试、清理临时材料；只输出 D1 候选并复用 D3 PaperItemReviewPanel
 *   由教师人工确认，绝不自动确认或覆盖已确认结果。
 */

import { useEffect, useMemo, useRef, useState } from 'react'
import Link from 'next/link'
import {
  AlertTriangle,
  ArrowDown,
  ArrowUp,
  CheckCircle2,
  ClipboardList,
  ExternalLink,
  FileImage,
  FileText,
  Link2,
  Loader2,
  Plus,
  RefreshCw,
  ShieldCheck,
  Trash2,
  Upload,
  XCircle,
} from 'lucide-react'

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
  buildCandidateReviewDraft,
  isTaskAlignedWithPaper,
  parseCatalogText,
  parseColumnsText,
} from '@/lib/paper-channel-api'
import {
  ANSWER_LAYOUT_LABELS,
  BLOCK_TYPE_OPTIONS,
  MATERIAL_ROLE_LABELS,
  PaperInAppError,
  REGION_OPTIONS,
  RUN_ERROR_HINTS,
  cancelInAppParse,
  createInAppSession,
  deleteInAppMaterialFile,
  deleteInAppSession,
  fetchInAppModelStatus,
  fetchInAppSession,
  precheckMaterialFile,
  prepareInAppManifest,
  runInAppParse,
  updateInAppPages,
  uploadInAppMaterials,
  type BlockType,
  type InAppModelStatus,
  type InAppParseSession,
  type MaterialRole,
  type PageBlock,
  type PreSendManifest,
  type RegionKey,
  type SessionPageInfo,
} from '@/lib/paper-inapp-api'
import { useWorkspace } from '@/lib/workspace'
import { PaperItemReviewPanel } from '@/components/scores/PaperItemReviewPanel'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'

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

export interface InAppPaperParsePanelProps {
  onSwitchToExternal?: () => void
}

export function InAppPaperParsePanel({ onSwitchToExternal }: InAppPaperParsePanelProps) {
  const { filter, scope } = useWorkspace()
  const [urlAcademicYearId, setUrlAcademicYearId] = useState<number | null>(null)
  const academicYearId = filter.academic_year_id ?? urlAcademicYearId
  const subject = scope?.subject ?? null

  const [urlReady, setUrlReady] = useState(false)
  const [linkedPaperVersionId, setLinkedPaperVersionId] = useState<number | null>(null)
  const [linkedExamKey, setLinkedExamKey] = useState('')
  const [exams, setExams] = useState<ManagedExam[]>([])
  const [availableVersions, setAvailableVersions] = useState<
    Array<{ id: number; paper_variant: string; version_no: number; status: string }>
  >([])
  const [linkedReview, setLinkedReview] = useState<PaperReviewResponse | null>(null)
  const [linkedLoading, setLinkedLoading] = useState(false)
  const [linkedError, setLinkedError] = useState<string | null>(null)

  const [modelStatus, setModelStatus] = useState<InAppModelStatus | null>(null)
  const [modelError, setModelError] = useState<string | null>(null)

  // Step 1 表单（未关联试卷时手工输入）
  const [examName, setExamName] = useState('')
  const [paperLabel, setPaperLabel] = useState('正卷')
  const [notes, setNotes] = useState('')
  const [columnsText, setColumnsText] = useState('')
  const [catalogText, setCatalogText] = useState('')

  // 解析会话与页面草稿
  const [session, setSession] = useState<InAppParseSession | null>(null)
  const [pageDrafts, setPageDrafts] = useState<SessionPageInfo[]>([])
  const [pagesDirty, setPagesDirty] = useState(false)
  const [busy, setBusy] = useState(false)
  const [uploadRoleBusy, setUploadRoleBusy] = useState<MaterialRole | null>(null)
  const [errorMsg, setErrorMsg] = useState<string | null>(null)
  const [infoMsg, setInfoMsg] = useState<string | null>(null)

  // 发送前核对清单与确认门
  const [manifest, setManifest] = useState<PreSendManifest | null>(null)
  const [sendConfirmed, setSendConfirmed] = useState(false)
  const [deidAck, setDeidAck] = useState(false)

  // D3 共用核对页
  const [showReviewPanel, setShowReviewPanel] = useState(false)
  const [reviewKey, setReviewKey] = useState(0)

  const linkedReqIdRef = useRef(0)
  const sessionReqIdRef = useRef(0)
  const activePaperVersionIdRef = useRef<number | null>(null)
  const activeSessionIdRef = useRef<string | null>(null)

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

  function syncSession(next: InAppParseSession | null, { resetDrafts = true } = {}) {
    activeSessionIdRef.current = next?.session_id ?? null
    setSession(next)
    if (next?.model_status) {
      setModelStatus(next.model_status)
    }
    if (resetDrafts) {
      setPageDrafts(next?.pages ?? [])
      setPagesDirty(false)
    }
  }

  function resetManifest() {
    setManifest(null)
    setSendConfirmed(false)
    setDeidAck(false)
  }

  async function refreshModelStatus() {
    try {
      setModelError(null)
      const st = await fetchInAppModelStatus(academicYearId)
      setModelStatus(st)
    } catch (err) {
      setModelError(err instanceof Error ? err.message : '读取模型状态失败')
    }
  }

  useEffect(() => {
    if (!urlReady) return
    refreshModelStatus()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [urlReady, academicYearId])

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
        if (active) setExams([])
      })
    return () => {
      active = false
    }
  }, [academicYearId, subject])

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
      if (reqId !== linkedReqIdRef.current || paperVersionId !== activePaperVersionIdRef.current) {
        return
      }
      setLinkedReview(res)
      if (syncForm) {
        setExamName(res.paper_version.exam_name)
        setPaperLabel(res.paper_version.paper_variant)
        const lines = res.items.map(it =>
          it.question_no
            ? `${it.source_label}|第${it.question_no}题${it.sub_no ? `(${it.sub_no})` : ''}`
            : it.source_label,
        )
        setColumnsText(lines.join('\n'))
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

  useEffect(() => {
    if (!urlReady) return
    activePaperVersionIdRef.current = linkedPaperVersionId
    linkedReqIdRef.current += 1
    sessionReqIdRef.current += 1
    setLinkedLoading(false)
    setLinkedError(null)
    setLinkedReview(null)
    setBusy(false)
    setUploadRoleBusy(null)
    syncSession(null)
    resetManifest()
    setShowReviewPanel(false)
    setErrorMsg(null)
    setInfoMsg(null)
    if (linkedPaperVersionId != null) {
      loadLinkedReview(linkedPaperVersionId, true)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [urlReady, linkedPaperVersionId, academicYearId])

  // 运行中轮询（切卷/卸挂/终止自动停）
  useEffect(() => {
    if (!session || session.run.status !== 'running') return
    const sid = session.session_id
    let cancelled = false
    const timer = window.setInterval(async () => {
      try {
        const next = await fetchInAppSession(sid, academicYearId)
        if (cancelled || activeSessionIdRef.current !== sid) return
        syncSession(next, { resetDrafts: !pagesDirty })
        if (next.run.status === 'succeeded') {
          setInfoMsg('视觉模型解析完成，已通过 D1 契约校验（尚未写入正式数据，请核对后人工确认）。')
          setReviewKey(k => k + 1)
        } else if (next.run.status === 'failed') {
          setErrorMsg(next.run.error_message || '解析失败，已保留上次有效候选结果。')
        } else if (next.run.status === 'cancelled') {
          setInfoMsg('解析已取消，已保留上次有效候选结果。')
        }
      } catch {
        // 单次轮询网络抖动不打断展示
      }
    }, 1000)
    return () => {
      cancelled = true
      window.clearInterval(timer)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [session?.session_id, session?.run.status, academicYearId, pagesDirty])

  const columnPreview = useMemo(() => parseColumnsText(columnsText), [columnsText])
  const catalogItems = useMemo(() => parseCatalogText(catalogText), [catalogText])

  async function handleCreateSession() {
    setErrorMsg(null)
    setInfoMsg(null)
    if (
      linkedPaperVersionId != null &&
      (linkedLoading || !linkedReview || linkedReview.paper_version.id !== linkedPaperVersionId)
    ) {
      setErrorMsg('关联试卷版本正在加载，请稍候再创建解析会话')
      return
    }
    if (linkedReview == null && columnPreview.columns.length === 0) {
      setErrorMsg('请先关联试卷版本，或粘贴去身份的计分列表头（只复制表头行）')
      return
    }
    const reqId = ++sessionReqIdRef.current
    const originPvId = linkedReview?.paper_version.id ?? null
    setBusy(true)
    try {
      const next = await createInAppSession({
        paper_version_id: originPvId,
        exam_name: examName.trim() || undefined,
        paper_label: paperLabel.trim() || undefined,
        notes: notes.trim() || undefined,
        columns: originPvId == null ? columnPreview.columns : undefined,
        catalog: catalogItems.length > 0 ? catalogItems : undefined,
        academic_year_id: academicYearId ?? undefined,
      })
      if (reqId !== sessionReqIdRef.current || originPvId !== activePaperVersionIdRef.current) {
        return
      }
      syncSession(next)
      resetManifest()
      setShowReviewPanel(false)
      setInfoMsg('解析会话已创建。请上传空白试卷 PDF 或按序图片（独立参考答案与评分细则选填）。')
    } catch (err) {
      if (reqId !== sessionReqIdRef.current) return
      setErrorMsg(err instanceof PaperInAppError ? err.message : '创建会话失败')
    } finally {
      if (reqId === sessionReqIdRef.current) setBusy(false)
    }
  }

  async function handleUpload(role: MaterialRole, fileList: FileList | null) {
    if (!session || !fileList || fileList.length === 0) return
    setErrorMsg(null)
    setInfoMsg(null)
    const files = Array.from(fileList)
    for (const f of files) {
      const problem = precheckMaterialFile(f)
      if (problem) {
        setErrorMsg(problem)
        return
      }
    }
    const sid = session.session_id
    setUploadRoleBusy(role)
    try {
      const next = await uploadInAppMaterials(sid, role, files, academicYearId)
      if (activeSessionIdRef.current !== sid) return
      syncSession(next)
      resetManifest()
      setInfoMsg(`已添加「${MATERIAL_ROLE_LABELS[role]}」材料，当前共 ${String(next.pages.length)} 页。`)
    } catch (err) {
      setErrorMsg(err instanceof PaperInAppError ? err.message : '上传材料失败')
    } finally {
      setUploadRoleBusy(null)
    }
  }

  async function handleRemoveFile(fileIndex: number) {
    if (!session) return
    setErrorMsg(null)
    setInfoMsg(null)
    const sid = session.session_id
    setBusy(true)
    try {
      const next = await deleteInAppMaterialFile(sid, fileIndex, academicYearId)
      if (activeSessionIdRef.current !== sid) return
      syncSession(next)
      resetManifest()
      setInfoMsg('已移除该材料文件及其转图页面。')
    } catch (err) {
      setErrorMsg(err instanceof PaperInAppError ? err.message : '移除材料失败')
    } finally {
      setBusy(false)
    }
  }

  function mutatePage(pageId: string, updater: (p: SessionPageInfo) => SessionPageInfo) {
    setPageDrafts(prev => prev.map(p => (p.page_id === pageId ? updater(p) : p)))
    setPagesDirty(true)
    resetManifest()
  }

  function movePage(index: number, delta: number) {
    setPageDrafts(prev => {
      const target = index + delta
      if (target < 0 || target >= prev.length) return prev
      const copy = [...prev]
      const [item] = copy.splice(index, 1)
      copy.splice(target, 0, item)
      return copy.map((p, idx) => ({ ...p, order: idx + 1 }))
    })
    setPagesDirty(true)
    resetManifest()
  }

  function updateBlock(pageId: string, blockIdx: number, patch: Partial<PageBlock>) {
    mutatePage(pageId, p => ({
      ...p,
      blocks: p.blocks.map((b, i) => (i === blockIdx ? { ...b, ...patch } : b)),
    }))
  }

  function addBlock(pageId: string) {
    mutatePage(pageId, p => ({
      ...p,
      blocks: [
        ...p.blocks,
        { block_type: 'embedded_answer', region: 'bottom', region_label: '', note: '' },
      ],
    }))
  }

  function removeBlock(pageId: string, blockIdx: number) {
    mutatePage(pageId, p => ({
      ...p,
      blocks: p.blocks.length > 1 ? p.blocks.filter((_, i) => i !== blockIdx) : p.blocks,
    }))
  }

  async function handleSavePages() {
    if (!session) return
    setErrorMsg(null)
    setInfoMsg(null)
    const sid = session.session_id
    setBusy(true)
    try {
      const next = await updateInAppPages(sid, {
        academic_year_id: academicYearId,
        pages: pageDrafts.map(p => ({
          page_id: p.page_id,
          material_role: p.material_role,
          included: p.included,
          blocks: p.blocks,
        })),
      })
      if (activeSessionIdRef.current !== sid) return
      syncSession(next)
      resetManifest()
      setInfoMsg('页序与内容块范围标注已保存。请重新生成发送前核对清单后再发起解析。')
    } catch (err) {
      setErrorMsg(err instanceof PaperInAppError ? err.message : '保存页面标注失败')
    } finally {
      setBusy(false)
    }
  }

  async function handlePrepareManifest() {
    if (!session) return
    if (pagesDirty) {
      setErrorMsg('页面范围或页序有未保存修改，请先点击「保存范围标注」再生成核对清单')
      return
    }
    setErrorMsg(null)
    setInfoMsg(null)
    const sid = session.session_id
    setBusy(true)
    try {
      const m = await prepareInAppManifest(sid, academicYearId)
      if (activeSessionIdRef.current !== sid) return
      setManifest(m)
      setModelStatus(m.target_service)
      setSendConfirmed(false)
      setDeidAck(false)
    } catch (err) {
      setErrorMsg(err instanceof PaperInAppError ? err.message : '生成发送前核对清单失败')
    } finally {
      setBusy(false)
    }
  }

  async function handleRunParse() {
    if (!session || !manifest) return
    setErrorMsg(null)
    setInfoMsg(null)
    const sid = session.session_id
    setBusy(true)
    try {
      const next = await runInAppParse(sid, {
        academic_year_id: academicYearId,
        confirmed: sendConfirmed,
        confirm_token: manifest.confirm_token,
        acknowledge_deid_warnings: manifest.deid_warnings.length === 0 ? true : deidAck,
      })
      if (activeSessionIdRef.current !== sid) return
      syncSession(next)
      if (next.run.status === 'succeeded') {
        setInfoMsg('视觉模型解析完成，已通过 D1 契约校验（尚未写入正式数据）。')
        setReviewKey(k => k + 1)
      }
    } catch (err) {
      setErrorMsg(err instanceof PaperInAppError ? err.message : '发起解析失败')
    } finally {
      setBusy(false)
    }
  }

  async function handleCancelRun() {
    if (!session) return
    setErrorMsg(null)
    const sid = session.session_id
    setBusy(true)
    try {
      const next = await cancelInAppParse(sid, academicYearId)
      if (activeSessionIdRef.current !== sid) return
      syncSession(next, { resetDrafts: !pagesDirty })
      setInfoMsg('已请求取消解析任务，原有候选结果与已确认数据保持不变。')
    } catch (err) {
      setErrorMsg(err instanceof PaperInAppError ? err.message : '取消解析失败')
    } finally {
      setBusy(false)
    }
  }

  async function handleCleanupSession() {
    if (!session) return
    setErrorMsg(null)
    setInfoMsg(null)
    const sid = session.session_id
    setBusy(true)
    try {
      await deleteInAppSession(sid, academicYearId)
      if (activeSessionIdRef.current !== sid) return
      syncSession(null)
      resetManifest()
      setShowReviewPanel(false)
      setInfoMsg('临时上传材料与本地转图文件已彻底清理。')
    } catch (err) {
      setErrorMsg(err instanceof PaperInAppError ? err.message : '清理临时材料失败')
    } finally {
      setBusy(false)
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

  const lastValid = session?.last_valid_result ?? null
  const taskBoundToLinkedPaper =
    linkedReview != null &&
    session != null &&
    session.paper_version_id === linkedReview.paper_version.id &&
    isTaskAlignedWithPaper(session.task, linkedReview.items)

  const candidateDraft = useMemo(() => {
    if (!linkedReview || !taskBoundToLinkedPaper || !lastValid?.payload) {
      return null
    }
    return buildCandidateReviewDraft(
      linkedReview.items.map(it => ({ item_id: it.item_id, source_label: it.source_label })),
      lastValid.payload,
    )
  }, [linkedReview, taskBoundToLinkedPaper, lastValid])

  const shownItems = Array.isArray(lastValid?.payload?.['items'])
    ? (lastValid?.payload?.['items'] as Array<Record<string, unknown>>)
    : null

  async function handleConfirmItems(payload: {
    items: ItemConfirmEntryPayload[]
    onlyConfident: boolean
    requestId: string
    scope?: { question_no_from: string; question_no_to: string }
    defaults?: Partial<Omit<ItemConfirmEntryPayload, 'item_id'>>
  }) {
    if (!linkedReview || !taskBoundToLinkedPaper) {
      throw new Error('当前候选结果未绑定到此试卷版本')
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
    if (!linkedReview || !taskBoundToLinkedPaper) throw new Error('未绑定试卷版本')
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
    if (!linkedReview || !taskBoundToLinkedPaper) throw new Error('未绑定试卷版本')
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
    if (!linkedReview || !taskBoundToLinkedPaper) throw new Error('未绑定试卷版本')
    const res = await confirmWholePaper({
      paperVersionId: linkedReview.paper_version.id,
      baseRevision: linkedReview.paper_version.revision_counter,
      requestId: payload.requestId,
    })
    if (!res.success) {
      const problems = (res.problems ?? []).map(p => p.detail ?? p.message).filter(Boolean)
      throw new Error(problems.length > 0 ? problems.join('；') : (res.message ?? '整卷确认未通过'))
    }
    return { ok: true, message: res.warning ? `整卷已确认。${res.warning}` : '整卷已确认（服务端复核通过）。' }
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

  const isRunning = session?.run.status === 'running'
  const canClickSend =
    Boolean(manifest?.ready_to_send) &&
    sendConfirmed &&
    !pagesDirty &&
    !busy &&
    !isRunning &&
    ((manifest?.deid_warnings.length ?? 0) === 0 || deidAck)

  return (
    <div className="space-y-4" data-testid="inapp-paper-parse-panel">
      {/* 模型就绪与图像能力门 */}
      <Card>
        <CardHeader>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <CardTitle>试卷解析 · 系统内解析</CardTitle>
              <CardDescription>
                在应用内上传空白试卷（PDF 或按序图片），独立参考答案与评分细则均选填。后端仅调用你在「设置 → AI 模型管理」指定且已验证可读图的解析模型，只输出 D1 候选交给 D3 人工确认。
              </CardDescription>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <Button size="sm" variant="outline" onClick={refreshModelStatus} disabled={busy}>
                <RefreshCw className="h-3.5 w-3.5" />
                刷新模型状态
              </Button>
              <Button
                size="sm"
                variant="ghost"
                data-testid="switch-to-external-btn"
                onClick={() => {
                  if (onSwitchToExternal) {
                    onSwitchToExternal()
                  } else if (typeof window !== 'undefined') {
                    window.dispatchEvent(new CustomEvent('paper-parse:switch-mode', { detail: 'external' }))
                  }
                }}
              >
                <ExternalLink className="h-3.5 w-3.5" />
                改用外部 AI（不转发材料）
              </Button>
            </div>
          </div>
        </CardHeader>
        <CardContent className="space-y-2 text-sm">
          <div
            className={`flex flex-wrap items-center justify-between gap-2 rounded-md border px-3 py-2 text-xs ${
              modelStatus?.ready
                ? 'border-emerald-200 bg-emerald-50 text-emerald-800'
                : 'border-amber-200 bg-amber-50 text-amber-800'
            }`}
            data-testid="inapp-model-status-banner"
          >
            <div className="space-y-0.5">
              <div className="flex flex-wrap items-center gap-2 font-medium">
                {modelStatus?.ready ? (
                  <CheckCircle2 className="h-4 w-4 text-emerald-600" />
                ) : (
                  <AlertTriangle className="h-4 w-4 text-amber-600" />
                )}
                <span>
                  {modelStatus?.ready
                    ? `已就绪：${modelStatus.connection_name || modelStatus.provider} / ${modelStatus.model}`
                    : modelStatus?.configured
                      ? `未通过读图验证：${modelStatus.connection_name || modelStatus.provider} / ${modelStatus.model}`
                      : '尚未绑定「试卷解析」模型（不会自动回退对话模型）'}
                </span>
                {modelStatus ? (
                  <Badge variant={modelStatus.image_verified ? 'success' : 'warning'}>
                    {modelStatus.image_verified ? '图像能力已实测' : '图像未验证'}
                  </Badge>
                ) : null}
              </div>
              <p className="text-[11px] opacity-90">
                {modelError ?? modelStatus?.detail ?? '正在检查 C3「试卷解析」用途绑定…'}
                {modelStatus?.base_url_display ? ` · 服务地址：${modelStatus.base_url_display}` : ''}
              </p>
            </div>
            {!modelStatus?.ready ? (
              <Link
                href="/settings"
                className="inline-flex shrink-0 items-center rounded-md border border-amber-300 bg-white px-2.5 py-1 text-xs font-medium text-amber-800 hover:bg-amber-100"
              >
                前往 AI 模型设置
              </Link>
            ) : null}
          </div>

          <div className="flex flex-wrap items-center gap-2 pt-1 text-xs" data-testid="inapp-linked-paper-bar">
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
                <option value="">不关联（手工粘贴表头预览）</option>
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
              <span className="text-slate-400">未关联（可直接手工粘贴去身份表头创建会话）</span>
            )}
            {linkedReview ? (
              <Button size="sm" variant="ghost" className="h-6 px-2 text-xs" onClick={() => setLinkedPaperVersionId(null)}>
                解除关联
              </Button>
            ) : null}
            {linkedError ? <span className="text-rose-600">{linkedError}</span> : null}
          </div>
        </CardContent>
      </Card>

      {errorMsg ? (
        <div
          className="flex items-start gap-2 rounded-md border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700"
          data-testid="inapp-error-alert"
        >
          <XCircle className="mt-0.5 h-4 w-4 shrink-0" />
          <div className="space-y-1">
            <p>{errorMsg}</p>
            {session?.run.error_code && RUN_ERROR_HINTS[session.run.error_code] ? (
              <p className="text-rose-600/90">{RUN_ERROR_HINTS[session.run.error_code]}</p>
            ) : null}
          </div>
        </div>
      ) : null}

      {infoMsg ? (
        <div
          className="flex items-center gap-2 rounded-md border border-sky-200 bg-sky-50 px-3 py-2 text-xs text-sky-800"
          data-testid="inapp-info-alert"
        >
          <CheckCircle2 className="h-4 w-4 shrink-0 text-sky-600" />
          <span>{infoMsg}</span>
        </div>
      ) : null}

      {/* 第一步：确认去身份表头并创建临时解析会话 */}
      <Card>
        <CardHeader>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <CardTitle>第一步 · 准备去身份计分表头</CardTitle>
              <CardDescription>
                只发送经核对的卷别、表头和可选标准考点目录，绝不包含学生姓名、学号、分数、作答或备注。
              </CardDescription>
            </div>
            {session ? (
              <Button
                size="sm"
                variant="outline"
                className="text-rose-600 hover:bg-rose-50"
                data-testid="cleanup-session-btn"
                onClick={handleCleanupSession}
                disabled={busy}
              >
                <Trash2 className="h-3.5 w-3.5" />
                清理临时材料
              </Button>
            ) : null}
          </div>
        </CardHeader>
        <CardContent className="space-y-3">
          <div className="grid gap-3 md:grid-cols-3">
            <label className="text-sm">
              <span className="mb-1 block font-medium">本场考试{subject ? `（${subject}）` : ''}</span>
              <input
                className="w-full rounded-md border border-slate-200 px-2 py-1.5 text-sm"
                list="inapp-paper-exam-options"
                value={examName}
                disabled={linkedReview != null || session != null}
                onChange={e => setExamName(e.target.value)}
                placeholder="选择或输入考试名称"
              />
              <datalist id="inapp-paper-exam-options">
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
                disabled={session != null}
                onChange={e => setPaperLabel(e.target.value)}
                placeholder="正卷 / A卷 / B卷"
              />
            </label>
            <label className="text-sm">
              <span className="mb-1 block font-medium">本卷备注（选填）</span>
              <input
                className="w-full rounded-md border border-slate-200 px-2 py-1.5 text-sm"
                value={notes}
                disabled={session != null}
                onChange={e => setNotes(e.target.value)}
                placeholder="如：末页下半部附答案表"
              />
            </label>
          </div>
          <div className="grid gap-3 md:grid-cols-2">
            <label className="text-sm">
              <span className="mb-1 block font-medium">
                去身份计分表头（{linkedReview ? '已锁定关联卷真实计分项' : '每行一列，可用 | 附定位提示'}）
              </span>
              <textarea
                rows={4}
                className="w-full rounded-md border border-slate-200 px-2 py-1.5 font-mono text-xs"
                value={columnsText}
                readOnly={linkedReview != null || session != null}
                onChange={e => setColumnsText(e.target.value)}
                placeholder={'1|第1题\n21|第21题'}
              />
            </label>
            <label className="text-sm">
              <span className="mb-1 block font-medium">标准考点目录（选填，每行「名称|编号」）</span>
              <textarea
                rows={4}
                className="w-full rounded-md border border-slate-200 px-2 py-1.5 font-mono text-xs"
                value={catalogText}
                readOnly={session != null}
                onChange={e => setCatalogText(e.target.value)}
                placeholder={'平抛运动|KP01\n动量守恒定律|KP02'}
              />
            </label>
          </div>
          {!session ? (
            <div className="flex flex-wrap items-center gap-2">
              <Button
                onClick={handleCreateSession}
                disabled={busy || (linkedPaperVersionId != null && linkedLoading)}
                data-testid="create-inapp-session-btn"
              >
                {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <FileText className="h-4 w-4" />}
                创建解析会话
              </Button>
              {columnPreview.errors.length > 0 ? (
                <span className="text-xs text-rose-600">{columnPreview.errors[0]}</span>
              ) : null}
            </div>
          ) : (
            <div className="flex flex-wrap items-center gap-2 text-xs text-slate-600" data-testid="inapp-session-meta">
              <Badge variant="outline">会话：{session.session_id.slice(0, 8)}…</Badge>
              <Badge variant="outline">任务号：{session.task.task_id}</Badge>
              <Badge variant="outline">计分项：{String(session.task.items.length)} 项</Badge>
              <Badge variant="outline">材料页：{String(session.pages.length)} 页（已勾选 {String(session.included_page_count)} 页）</Badge>
            </div>
          )}
        </CardContent>
      </Card>

      {/* 第二步：上传材料与逐页预览 / 手改范围 */}
      {session ? (
        <Card>
          <CardHeader>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <CardTitle>第二步 · 上传空白材料与逐页范围标注</CardTitle>
                <CardDescription>
                  支持 PDF（本地自动转图）或按序 PNG / JPEG / WebP。可区分题干、图表、空白答题区、卷内答案、逐题解析与评分细则；例如末页上半部标「第21题题干」、下半部标「答案表」。
                </CardDescription>
              </div>
              {pagesDirty ? (
                <Button size="sm" onClick={handleSavePages} disabled={busy || isRunning} data-testid="save-pages-btn">
                  保存范围标注
                </Button>
              ) : null}
            </div>
          </CardHeader>
          <CardContent className="space-y-4">
            <div className="grid gap-3 md:grid-cols-3">
              {(['paper', 'answer', 'rubric'] as MaterialRole[]).map(role => (
                <label
                  key={role}
                  className="flex cursor-pointer flex-col items-start gap-1 rounded-md border border-dashed border-slate-300 bg-slate-50/70 p-3 text-xs hover:border-sky-400 hover:bg-sky-50/40"
                  data-testid={`upload-slot-${role}`}
                >
                  <div className="flex w-full items-center justify-between font-medium text-slate-700">
                    <span className="flex items-center gap-1.5">
                      {uploadRoleBusy === role ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin text-sky-600" />
                      ) : (
                        <Upload className="h-3.5 w-3.5 text-sky-600" />
                      )}
                      {MATERIAL_ROLE_LABELS[role]}
                    </span>
                    <Badge variant={role === 'paper' ? 'default' : 'outline'}>
                      {role === 'paper' ? '必填' : '选填'}
                    </Badge>
                  </div>
                  <span className="text-[11px] text-slate-500">
                    点击选择 PDF / PNG / JPEG / WebP（可多选，单文件 ≤ 20MB）
                  </span>
                  <input
                    type="file"
                    className="sr-only"
                    multiple
                    accept=".pdf,image/png,image/jpeg,image/webp"
                    disabled={isRunning || uploadRoleBusy != null}
                    onChange={e => {
                      const fl = e.target.files
                      void handleUpload(role, fl)
                      e.target.value = ''
                    }}
                  />
                </label>
              ))}
            </div>

            {session.files.length > 0 ? (
              <div className="flex flex-wrap gap-2 text-xs">
                {session.files.map(f => (
                  <div
                    key={f.file_index}
                    className="inline-flex items-center gap-1.5 rounded border border-slate-200 bg-white px-2.5 py-1"
                  >
                    <FileImage className="h-3.5 w-3.5 text-slate-400" />
                    <span className="font-medium">文件{String(f.file_index)}</span>
                    <span className="max-w-44 truncate text-slate-600" title={f.file_name}>
                      {f.file_name}
                    </span>
                    <Badge variant="outline">{MATERIAL_ROLE_LABELS[f.material_role]}</Badge>
                    <span className="text-slate-400">{String(f.page_count)} 页</span>
                    <button
                      type="button"
                      aria-label={`移除文件${String(f.file_index)}`}
                      disabled={isRunning || busy}
                      onClick={() => handleRemoveFile(f.file_index)}
                      className="ml-1 text-slate-400 hover:text-rose-600"
                    >
                      <Trash2 className="h-3 w-3" />
                    </button>
                  </div>
                ))}
              </div>
            ) : null}

            {pageDrafts.length > 0 ? (
              <div className="space-y-3" data-testid="page-preview-list">
                {pageDrafts.map((p, idx) => (
                  <div
                    key={p.page_id}
                    className={`grid gap-3 rounded-md border p-3 md:grid-cols-[200px_1fr] ${
                      p.included ? 'border-slate-200 bg-white' : 'border-slate-200 bg-slate-50 opacity-70'
                    }`}
                    data-testid={`page-card-${p.page_id}`}
                  >
                    <div className="space-y-1.5">
                      <img
                        src={p.image_url}
                        alt={`文件${String(p.file_index)} 第${String(p.page_no)}页`}
                        className="max-h-56 w-full rounded border border-slate-200 bg-slate-100 object-contain"
                      />
                      <div className="flex items-center justify-between text-[11px] text-slate-500">
                        <span>
                          文件{String(p.file_index)} · 第{String(p.page_no)}页
                        </span>
                        <span>
                          {String(p.width)}×{String(p.height)}
                        </span>
                      </div>
                    </div>
                    <div className="space-y-2 text-xs">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex flex-wrap items-center gap-2">
                          <label className="inline-flex items-center gap-1 font-medium">
                            <input
                              type="checkbox"
                              checked={p.included}
                              disabled={isRunning}
                              onChange={e => mutatePage(p.page_id, cur => ({ ...cur, included: e.target.checked }))}
                            />
                            发送此页
                          </label>
                          <select
                            aria-label={`材料角色 ${p.page_id}`}
                            value={p.material_role}
                            disabled={isRunning}
                            onChange={e =>
                              mutatePage(p.page_id, cur => ({
                                ...cur,
                                material_role: e.target.value as MaterialRole,
                              }))
                            }
                            className="rounded border border-slate-200 bg-white pl-2 py-0.5 text-xs"
                          >
                            <option value="paper">空白试卷</option>
                            <option value="answer">独立参考答案</option>
                            <option value="rubric">独立评分细则</option>
                          </select>
                        </div>
                        <div className="flex items-center gap-1">
                          <Button
                            size="sm"
                            variant="ghost"
                            className="h-6 px-1.5"
                            disabled={idx === 0 || isRunning}
                            aria-label={`上移 ${p.page_id}`}
                            onClick={() => movePage(idx, -1)}
                          >
                            <ArrowUp className="h-3.5 w-3.5" />
                          </Button>
                          <Button
                            size="sm"
                            variant="ghost"
                            className="h-6 px-1.5"
                            disabled={idx === pageDrafts.length - 1 || isRunning}
                            aria-label={`下移 ${p.page_id}`}
                            onClick={() => movePage(idx, 1)}
                          >
                            <ArrowDown className="h-3.5 w-3.5" />
                          </Button>
                        </div>
                      </div>

                      <div className="space-y-1.5">
                        <div className="flex items-center justify-between text-[11px] text-slate-500">
                          <span>内容块与区域范围标注（辅助区分混排题干/卷末答案/细则）</span>
                          <Button
                            size="sm"
                            variant="ghost"
                            className="h-6 px-1.5 text-xs text-sky-700"
                            disabled={isRunning}
                            onClick={() => addBlock(p.page_id)}
                            data-testid={`add-block-${p.page_id}`}
                          >
                            <Plus className="h-3 w-3" />
                            添加区域
                          </Button>
                        </div>
                        {p.blocks.map((blk, bi) => (
                          <div key={bi} className="flex flex-wrap items-center gap-1.5 rounded bg-slate-50 p-1.5">
                            <select
                              aria-label={`区域位置 ${p.page_id} ${String(bi)}`}
                              value={blk.region}
                              disabled={isRunning}
                              onChange={e => updateBlock(p.page_id, bi, { region: e.target.value as RegionKey })}
                              className="rounded border border-slate-200 bg-white pl-1.5 py-0.5 text-xs"
                            >
                              {REGION_OPTIONS.map(o => (
                                <option key={o.value} value={o.value}>
                                  {o.label}
                                </option>
                              ))}
                            </select>
                            <select
                              aria-label={`内容块类型 ${p.page_id} ${String(bi)}`}
                              value={blk.block_type}
                              disabled={isRunning}
                              onChange={e => updateBlock(p.page_id, bi, { block_type: e.target.value as BlockType })}
                              className="rounded border border-slate-200 bg-white pl-1.5 py-0.5 text-xs"
                            >
                              {BLOCK_TYPE_OPTIONS.map(o => (
                                <option key={o.value} value={o.value}>
                                  {o.label}
                                </option>
                              ))}
                            </select>
                            <input
                              aria-label={`区域说明 ${p.page_id} ${String(bi)}`}
                              value={blk.region_label}
                              disabled={isRunning}
                              onChange={e => updateBlock(p.page_id, bi, { region_label: e.target.value })}
                              placeholder="如：第21题 / 答案表"
                              className="w-36 rounded border border-slate-200 bg-white px-1.5 py-0.5 text-xs"
                            />
                            <input
                              aria-label={`备注 ${p.page_id} ${String(bi)}`}
                              value={blk.note}
                              disabled={isRunning}
                              onChange={e => updateBlock(p.page_id, bi, { note: e.target.value })}
                              placeholder="补充备注（选填）"
                              className="min-w-32 flex-1 rounded border border-slate-200 bg-white px-1.5 py-0.5 text-xs"
                            />
                            {p.blocks.length > 1 ? (
                              <button
                                type="button"
                                aria-label={`删除区域 ${p.page_id} ${String(bi)}`}
                                disabled={isRunning}
                                onClick={() => removeBlock(p.page_id, bi)}
                                className="text-slate-400 hover:text-rose-600"
                              >
                                <Trash2 className="h-3.5 w-3.5" />
                              </button>
                            ) : null}
                          </div>
                        ))}
                      </div>
                    </div>
                  </div>
                ))}
              </div>
            ) : (
              <p className="py-4 text-center text-xs text-slate-400">
                尚未上传材料页面。请至少上传 1 份空白试卷 PDF 或图片。
              </p>
            )}
          </CardContent>
        </Card>
      ) : null}

      {/* 第三步：发送前核对清单、显式确认与执行控制 */}
      {session ? (
        <Card>
          <CardHeader>
            <CardTitle>第三步 · 发送前核对确认与执行</CardTitle>
            <CardDescription>
              只有在你检查并确认接收服务、模型、页面清单与去身份字段后，后端才会将空白材料发送给指定模型。
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-3">
            <div className="flex flex-wrap items-center gap-2">
              <Button
                variant="outline"
                onClick={handlePrepareManifest}
                disabled={busy || isRunning || session.pages.length === 0}
                data-testid="prepare-manifest-btn"
              >
                <ShieldCheck className="h-4 w-4" />
                生成发送前核对清单
              </Button>
              {isRunning ? (
                <Button variant="outline" className="text-rose-600" onClick={handleCancelRun} data-testid="cancel-run-btn">
                  <XCircle className="h-4 w-4" />
                  取消解析
                </Button>
              ) : null}
              {session.run.status === 'failed' || session.run.status === 'cancelled' ? (
                <Badge variant="warning">
                  上次状态：{session.run.status === 'cancelled' ? '已取消' : `失败（${session.run.error_code ?? 'error'}）`}
                </Badge>
              ) : session.run.status === 'running' ? (
                <Badge variant="default" className="gap-1">
                  <Loader2 className="h-3 w-3 animate-spin" />
                  正在识别试卷页面…
                </Badge>
              ) : session.run.status === 'succeeded' ? (
                <Badge variant="success">最近一次解析成功</Badge>
              ) : null}
            </div>

            {manifest ? (
              <div
                className="space-y-3 rounded-md border border-slate-200 bg-slate-50/70 p-3 text-xs"
                data-testid="presend-manifest"
              >
                <div className="grid gap-2 md:grid-cols-2">
                  <div>
                    <p className="font-semibold text-slate-700">接收服务与模型</p>
                    <p className="text-slate-600">
                      {manifest.target_service.connection_name || '未绑定'} · {manifest.target_service.provider || '—'} ·{' '}
                      {manifest.target_service.model || '—'}
                    </p>
                    <p className="text-slate-500">地址：{manifest.target_service.base_url_display}</p>
                    <p className="text-slate-500">
                      图像能力：{manifest.target_service.image_verified ? '已实测通过' : '未验证'}
                      {manifest.target_service.image_tested_at ? `（${manifest.target_service.image_tested_at.slice(0, 19)}）` : ''}
                    </p>
                  </div>
                  <div>
                    <p className="font-semibold text-slate-700">待发送去身份字段</p>
                    <p className="text-slate-600">
                      考试：{manifest.deid_fields.exam_name || '—'} · 学科：{manifest.deid_fields.subject} · 卷别：
                      {manifest.deid_fields.paper_label}
                    </p>
                    <p className="text-slate-500">
                      计分表头：{String(manifest.deid_fields.items.length)} 项 · 考点目录：
                      {String(manifest.deid_fields.catalog_count)} 条 · 待发送页面：{String(manifest.pages.length)} 页
                    </p>
                    <p className="text-slate-400">确认令牌：{manifest.confirm_token}</p>
                  </div>
                </div>

                {manifest.blockers.length > 0 ? (
                  <div className="rounded border border-amber-200 bg-amber-50 p-2 text-amber-800">
                    <p className="font-medium">当前无法发送：</p>
                    <ul className="list-disc pl-4">
                      {manifest.blockers.map((b, i) => (
                        <li key={i}>{b}</li>
                      ))}
                    </ul>
                  </div>
                ) : null}

                {manifest.deid_warnings.length > 0 ? (
                  <div className="rounded border border-rose-200 bg-rose-50 p-2 text-rose-800" data-testid="manifest-deid-warnings">
                    <p className="font-medium">检测到 {String(manifest.deid_warnings.length)} 条疑似敏感或异常字段，请先核查：</p>
                    <ul className="list-disc pl-4">
                      {manifest.deid_warnings.map((w, i) => (
                        <li key={i}>
                          <code className="text-[11px]">{w.path}</code>：{w.reason}
                        </li>
                      ))}
                    </ul>
                    <label className="mt-2 inline-flex items-center gap-1.5 font-medium">
                      <input type="checkbox" checked={deidAck} onChange={e => setDeidAck(e.target.checked)} />
                      我已逐项核查，确认上述字段不含真实学生信息或密钥
                    </label>
                  </div>
                ) : null}

                <ul className="space-y-0.5 text-[11px] text-slate-600">
                  {manifest.privacy_guarantees.map((g, i) => (
                    <li key={i}>• {g}</li>
                  ))}
                </ul>

                <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-200 pt-2">
                  <label className="inline-flex items-center gap-2 font-medium text-slate-800">
                    <input
                      type="checkbox"
                      checked={sendConfirmed}
                      disabled={!manifest.ready_to_send}
                      onChange={e => setSendConfirmed(e.target.checked)}
                      data-testid="confirm-send-checkbox"
                    />
                    我已核对接收服务、页面与去身份字段，同意发送空白材料解析
                  </label>
                  <Button
                    onClick={handleRunParse}
                    disabled={!canClickSend}
                    data-testid="run-inapp-parse-btn"
                  >
                    {isRunning ? <Loader2 className="h-4 w-4 animate-spin" /> : <CheckCircle2 className="h-4 w-4" />}
                    {session.run.status === 'failed' || session.run.status === 'cancelled'
                      ? '确认重试解析'
                      : '确认发送并解析'}
                  </Button>
                </div>
              </div>
            ) : null}

            {session.run.issues && session.run.issues.length > 0 ? (
              <div className="rounded border border-rose-200 bg-rose-50 p-3 text-xs text-rose-800" data-testid="run-issues-box">
                <p className="font-medium">最近一次输出未通过校验（共 {String(session.run.issues.length)} 条问题）：</p>
                <ul className="mt-1 list-disc space-y-0.5 pl-4">
                  {session.run.issues.map((it, i) => (
                    <li key={i}>
                      <code>{it.path}</code> [{it.code}]：{it.message}
                    </li>
                  ))}
                </ul>
              </div>
            ) : null}
          </CardContent>
        </Card>
      ) : null}

      {/* 第四步：候选预览与 D3 共用核对页 */}
      {lastValid && shownItems ? (
        <Card data-testid="inapp-candidate-preview">
          <CardHeader>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <CardTitle>候选解析结果（未写入正式数据）</CardTitle>
                <CardDescription>
                  来源模型：{lastValid.target_model || '—'} ·{' '}
                  {lastValid.execution_mode === 'simulated' ? '模拟调用验证结果' : '真实读图模型返回'} · 答案位置：
                  {ANSWER_LAYOUT_LABELS[lastValid.evidence_summary.answer_layout ?? ''] ??
                    lastValid.evidence_summary.answer_layout ??
                    '—'}
                </CardDescription>
              </div>
              <Badge variant={lastValid.execution_mode === 'simulated' ? 'warning' : 'outline'}>
                {lastValid.execution_mode === 'simulated' ? '模拟调用' : '待人工确认'}
              </Badge>
            </div>
          </CardHeader>
          <CardContent className="space-y-3 text-xs">
            <p className="whitespace-pre-line rounded bg-slate-50 px-3 py-2 text-slate-700">{lastValid.summary}</p>
            {lastValid.evidence_summary.answer_regions.length > 0 ? (
              <p className="text-slate-600">
                <b>识别到的答案区域：</b>
                {lastValid.evidence_summary.answer_regions.join('；')}
              </p>
            ) : null}
            {lastValid.evidence_summary.warnings.length > 0 ? (
              <div className="rounded border border-amber-200 bg-amber-50 px-3 py-2 text-amber-800">
                <b>核对提示：</b>
                {lastValid.evidence_summary.warnings.join('；')}
              </div>
            ) : null}

            <div className="overflow-x-auto rounded border border-slate-200">
              <table className="w-full border-collapse text-left text-xs">
                <thead className="bg-slate-50 text-slate-600">
                  <tr>
                    <th className="px-2 py-1.5">ID</th>
                    <th className="px-2 py-1.5">原表头</th>
                    <th className="px-2 py-1.5">卷面题号 / 证据</th>
                    <th className="px-2 py-1.5">满分 / 依据</th>
                    <th className="px-2 py-1.5">参考答案 / 位置</th>
                    <th className="px-2 py-1.5">主考点</th>
                    <th className="px-2 py-1.5">状态 / 问题</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {shownItems.map((row, idx) => (
                    <tr key={idx}>
                      <td className="px-2 py-1.5 font-mono">{fieldText(row, 'item_id')}</td>
                      <td className="px-2 py-1.5">{fieldText(row, 'source_label')}</td>
                      <td className="px-2 py-1.5">
                        <div>{fieldText(row, 'question_path')}</div>
                        <div className="text-[11px] text-slate-400">{fieldText(row, 'question_ref')}</div>
                      </td>
                      <td className="px-2 py-1.5">
                        <div>{pointsText(row)}</div>
                        <div className="text-[11px] text-slate-400">{fieldText(row, 'points_ref')}</div>
                      </td>
                      <td className="px-2 py-1.5">
                        <div>{fieldText(row, 'reference_answer')}</div>
                        <div className="text-[11px] text-slate-400">{fieldText(row, 'answer_ref')}</div>
                      </td>
                      <td className="px-2 py-1.5">{fieldText(row, 'primary_topic')}</td>
                      <td className="px-2 py-1.5">
                        <div>{statusBadge(String(row['status'] ?? ''))}</div>
                        {Array.isArray(row['issues']) && row['issues'].length > 0 ? (
                          <div className="mt-0.5 text-[11px] text-amber-700">
                            {(row['issues'] as string[]).join('；')}
                          </div>
                        ) : null}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            {linkedReview && taskBoundToLinkedPaper ? (
              <div className="flex flex-wrap items-center justify-between gap-2 rounded border border-sky-200 bg-sky-50/70 px-3 py-2">
                <span className="text-sky-900">
                  已对齐试卷版本「{linkedReview.paper_version.paper_variant} v
                  {String(linkedReview.paper_version.version_no)}」，可带入 D3 共用核对页由教师逐项确认（不会自动确认）。
                </span>
                <Button
                  size="sm"
                  onClick={() => setShowReviewPanel(v => !v)}
                  data-testid="open-inapp-d3-review-btn"
                >
                  <ClipboardList className="h-4 w-4" />
                  {showReviewPanel ? '收起题目核对页' : '进入共用题目核对页'}
                </Button>
              </div>
            ) : null}
          </CardContent>
        </Card>
      ) : null}

      {showReviewPanel && linkedReview && taskBoundToLinkedPaper ? (
        <PaperItemReviewPanel
          key={`${String(linkedReview.paper_version.id)}:${String(reviewKey)}`}
          review={linkedReview}
          initialEdits={candidateDraft?.edits}
          initialEditsKey={`${session?.session_id ?? ''}:${lastValid?.saved_at ?? ''}`}
          initialPaperMax={candidateDraft?.paperMax ?? null}
          onReload={() => {
            if (linkedPaperVersionId != null) {
              void loadLinkedReview(linkedPaperVersionId, false)
            }
          }}
          onConfirmItems={handleConfirmItems}
          onConfirmGroup={handleConfirmGroup}
          onConfirmPaperMax={handleConfirmPaperMax}
          onConfirmPaper={handleConfirmPaper}
          onUnconfirm={handleUnconfirm}
        />
      ) : null}
    </div>
  )
}
