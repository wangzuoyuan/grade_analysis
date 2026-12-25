'use client'

import { useEffect, useRef, useState } from 'react'
import { AlertCircle, ArrowLeft, CheckCircle2, ClipboardList, ExternalLink, FileSpreadsheet, RotateCcw, Upload } from 'lucide-react'

import {
  addManualItem,
  confirmItemScoreImport,
  confirmPaperGroups,
  confirmPaperItems,
  confirmPaperMax,
  confirmWholePaper,
  createPaperManually,
  fetchItemAnalysisOverview,
  fetchPaperReview,
  previewItemScoreImport,
  revertItemClassImport,
  unconfirmPaper,
  type ConfirmResponse,
  type ItemConfirmEntryPayload,
  type ItemImportPreviewResponse,
  type ItemOverviewResponse,
  type PaperReviewResponse,
  type PointsSource,
} from '@/lib/item-analysis-api'
import { apiErrorMessage } from '@/components/link/error-text'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { PaperItemReviewPanel } from '@/components/scores/PaperItemReviewPanel'
import { ItemStatsWorkspace } from '@/components/scores/ItemStatsWorkspace'

const ROLE_OPTIONS: Array<{ value: string; label: string }> = [
  { value: 'item_score', label: '计分项（得分）' },
  { value: 'item_answer', label: '作答列' },
  { value: 'group_subtotal', label: '题组汇总' },
  { value: 'section_total', label: '分卷合计' },
  { value: 'total_score', label: '全卷总分' },
  { value: 'student_id', label: '学号' },
  { value: 'student_name', label: '姓名' },
  { value: 'class_name', label: '班级' },
  { value: 'ignored', label: '忽略' },
]

export interface TeachingClassOption {
  id: number
  label: string
}

interface PreviewScope {
  examKey: string
  academicYearId: number | null
  teachingClassId: number
  paperVariant: string
  reuseVersionId: string
  columnOverridesKey: string
}

function serializeColumnOverrides(overrides: Record<number, { col_role?: string }>): string {
  const keys = Object.keys(overrides)
    .map((k) => Number(k))
    .filter((k) => Number.isFinite(k) && overrides[k]?.col_role)
    .sort((a, b) => a - b)
  return JSON.stringify(keys.map((k) => [k, overrides[k].col_role]))
}

export function TeachingItemAnalysisPanel({
  examKey,
  examLabel,
  academicYearId,
  classes,
  defaultClassId,
  onBack,
}: {
  examKey: string
  examLabel: string
  academicYearId: number | null
  classes: TeachingClassOption[]
  defaultClassId: number | null
  onBack: () => void
}) {
  const [selectedClassId, setSelectedClassId] = useState<number | null>(
    defaultClassId ?? classes[0]?.id ?? null,
  )
  const [paperVariant, setPaperVariant] = useState('main')
  const [reuseVersionId, setReuseVersionId] = useState<string>('')
  const [file, setFile] = useState<File | null>(null)
  const [columnOverrides, setColumnOverrides] = useState<Record<number, { col_role?: string }>>({})

  const [overview, setOverview] = useState<ItemOverviewResponse | null>(null)
  const [loadingOverview, setLoadingOverview] = useState(false)
  const [overviewVersionId, setOverviewVersionId] = useState<string>('')
  const [preview, setPreview] = useState<ItemImportPreviewResponse | null>(null)
  const [previewScope, setPreviewScope] = useState<PreviewScope | null>(null)
  const [previewing, setPreviewing] = useState(false)
  const [actionBusy, setActionBusy] = useState(false)
  const busy = previewing || actionBusy
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [nonce, setNonce] = useState(0)
  // D3 (#19)：题目核对与人工录入
  const [showReview, setShowReview] = useState(false)
  const [review, setReview] = useState<PaperReviewResponse | null>(null)
  const [reviewBusy, setReviewBusy] = useState(false)
  const [reviewError, setReviewError] = useState<string | null>(null)
  const [manualLabels, setManualLabels] = useState('')
  const [manualVariant, setManualVariant] = useState('main')

  // 用户显式切换过教学班后，父组件异步到达的默认班不再覆盖该选择
  // （多班教师必须能在面板内切换导入/查看班级，#39 复审）
  const userPickedClassRef = useRef(false)
  // 预览请求序号与当前作用域引用：切换班级/卷别/复用目标时立即作废旧预览
  // 并丢弃在途迟到响应，避免用上一班凭据确认入库（#39 复审 P1）
  const previewReqIdRef = useRef(0)
  const selectedClassIdRef = useRef<number | null>(selectedClassId)
  selectedClassIdRef.current = selectedClassId
  const prevScopeKeyRef = useRef(`${examKey}::${String(academicYearId)}::${String(selectedClassId)}`)

  function invalidatePreview() {
    previewReqIdRef.current += 1
    setPreview(null)
    setPreviewScope(null)
    setPreviewing(false)
  }

  useEffect(() => {
    if (userPickedClassRef.current) return
    if (defaultClassId != null) {
      setSelectedClassId(defaultClassId)
    } else if (selectedClassId == null && classes.length > 0) {
      setSelectedClassId(classes[0].id)
    }
  }, [defaultClassId, classes, selectedClassId])

  useEffect(() => {
    const nextScopeKey = `${examKey}::${String(academicYearId)}::${String(selectedClassId)}`
    if (prevScopeKeyRef.current !== nextScopeKey) {
      prevScopeKeyRef.current = nextScopeKey
      selectedClassIdRef.current = selectedClassId
      invalidatePreview()
    }
  }, [examKey, academicYearId, selectedClassId])

  useEffect(() => {
    let active = true
    setLoadingOverview(true)
    setError(null)
    fetchItemAnalysisOverview({
      examKey,
      academicYearId,
      teachingClassId: selectedClassId,
      paperVersionId: overviewVersionId ? Number(overviewVersionId) : null,
    })
      .then((res) => {
        if (active) setOverview(res)
      })
      .catch((err) => {
        if (active) setError(apiErrorMessage(err))
      })
      .finally(() => {
        if (active) setLoadingOverview(false)
      })
    return () => {
      active = false
    }
  }, [examKey, academicYearId, selectedClassId, overviewVersionId, nonce])

  const normalizedVariant = paperVariant.trim() || 'main'
  const currentOverridesKey = serializeColumnOverrides(columnOverrides)
  const previewMatchesBaseScope =
    preview != null &&
    previewScope != null &&
    selectedClassId != null &&
    previewScope.teachingClassId === selectedClassId &&
    previewScope.examKey === examKey &&
    previewScope.academicYearId === academicYearId &&
    previewScope.paperVariant === normalizedVariant &&
    previewScope.reuseVersionId === reuseVersionId
  const previewMatchesCurrent =
    previewMatchesBaseScope &&
    previewScope != null &&
    previewScope.columnOverridesKey === currentOverridesKey

  async function runPreview(nextOverrides?: Record<number, { col_role?: string }>) {
    if (!file || selectedClassId == null) return
    const effectiveOverrides = nextOverrides ?? columnOverrides
    const reqId = ++previewReqIdRef.current
    const capturedScope: PreviewScope = {
      examKey,
      academicYearId,
      teachingClassId: selectedClassId,
      paperVariant: paperVariant.trim() || 'main',
      reuseVersionId,
      columnOverridesKey: serializeColumnOverrides(effectiveOverrides),
    }
    setPreviewing(true)
    setError(null)
    setNotice(null)
    try {
      const res = await previewItemScoreImport({
        file,
        examKey: capturedScope.examKey,
        teachingClassId: capturedScope.teachingClassId,
        academicYearId: capturedScope.academicYearId,
        paperVariant: capturedScope.paperVariant,
        reusePaperVersionId: capturedScope.reuseVersionId ? Number(capturedScope.reuseVersionId) : null,
        columnOverrides: effectiveOverrides,
      })
      if (previewReqIdRef.current !== reqId) return
      setPreview(res)
      setPreviewScope(capturedScope)
    } catch (err) {
      if (previewReqIdRef.current !== reqId) return
      setError(apiErrorMessage(err))
    } finally {
      if (previewReqIdRef.current === reqId) {
        setPreviewing(false)
      }
    }
  }

  async function handleConfirm() {
    if (
      !preview ||
      !previewScope ||
      !previewMatchesCurrent ||
      selectedClassIdRef.current !== previewScope.teachingClassId
    ) {
      invalidatePreview()
      setError('当前班级或导入参数已变更，旧预览凭据已失效，请重新解析并预览。')
      return
    }
    setActionBusy(true)
    setError(null)
    try {
      const res = await confirmItemScoreImport(preview.token)
      invalidatePreview()
      setFile(null)
      setColumnOverrides({})
      setNotice(
        `已确认导入 ${String(res.summary.item_count)} 个计分项（匹配 ${String(res.summary.matched_count)} 人，缺考 ${String(res.summary.absent_count)} 人，暂缓 ${String(res.summary.held_count)} 人）。`,
      )
      setNonce((n) => n + 1)
    } catch (err) {
      setError(apiErrorMessage(err))
    } finally {
      setActionBusy(false)
    }
  }

  async function handleRevert(importId: number) {
    setActionBusy(true)
    setError(null)
    try {
      await revertItemClassImport(importId, academicYearId)
      setNotice('已撤销该班小题导入，可重新上传导入。')
      setNonce((n) => n + 1)
    } catch (err) {
      setError(apiErrorMessage(err))
    } finally {
      setActionBusy(false)
    }
  }

  // ── D3 (#19) 题目核对与人工录入 ──

  async function loadReview(paperVersionId: number) {
    setReviewBusy(true)
    setReviewError(null)
    try {
      const res = await fetchPaperReview({
        paperVersionId,
        academicYearId,
        teachingClassId: selectedClassId,
      })
      setReview(res)
    } catch (err) {
      setReviewError(apiErrorMessage(err))
    } finally {
      setReviewBusy(false)
    }
  }

  function openReview() {
    const pv = overview?.selected_paper_version
    if (!pv) return
    setShowReview(true)
    loadReview(pv.id)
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
    if (!review) throw new Error('核对数据已失效，请刷新')
    const res = await confirmPaperItems({
      paperVersionId: review.paper_version.id,
      baseRevision: review.paper_version.revision_counter,
      requestId: payload.requestId,
      onlyConfident: payload.onlyConfident,
      scope: payload.scope,
      defaults: payload.defaults,
      items: payload.items,
    })
    if ((res.confirmed_count ?? 0) > 0) {
      setNonce((n) => n + 1)
    }
    return toConfirmResults(res)
  }

  async function handleConfirmGroup(payload: {
    groupKey: string
    maxPoints: number
    source: PointsSource
    evidence: string
    requestId: string
  }) {
    if (!review) throw new Error('核对数据已失效，请刷新')
    const res = await confirmPaperGroups({
      paperVersionId: review.paper_version.id,
      baseRevision: review.paper_version.revision_counter,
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
    const rejected = (res.results ?? []).find((r) => r.status === 'rejected')
    if (rejected) return { ok: false, message: rejected.message }
    setNonce((n) => n + 1)
    return { ok: true, message: '题组满分已确认（子项齐全时合计必须相等）。' }
  }

  async function handleConfirmPaperMax(payload: {
    paperMax: number
    source: PointsSource
    evidence: string
    requestId: string
  }) {
    if (!review) throw new Error('核对数据已失效，请刷新')
    const res = await confirmPaperMax({
      paperVersionId: review.paper_version.id,
      baseRevision: review.paper_version.revision_counter,
      requestId: payload.requestId,
      paperMax: payload.paperMax,
      source: payload.source,
      evidence: payload.evidence || null,
    })
    if (!res.success) return { ok: false, message: res.message }
    setNonce((n) => n + 1)
    return {
      ok: true,
      message: res.verifiable ? '全卷总分已确认（可核对一致）。' : `全卷总分已确认（${res.skip_reason ?? '未核对'}）。`,
    }
  }

  async function handleConfirmPaper() {
    if (!review) throw new Error('核对数据已失效，请刷新')
    const res = await confirmWholePaper({
      paperVersionId: review.paper_version.id,
      baseRevision: review.paper_version.revision_counter,
    })
    if (!res.success) {
      const problems = (res.problems ?? []).map((p) => p.detail ?? p.message).filter(Boolean)
      throw new Error(problems.length > 0 ? problems.join('；') : (res.message ?? '整卷确认未通过'))
    }
    setNonce((n) => n + 1)
    return {
      ok: true,
      message: res.warning ? `整卷已确认。${res.warning}` : '整卷已确认（服务端复核通过）。',
    }
  }

  async function handleUnconfirm(payload: { itemIds: string[]; requestId: string }) {
    if (!review) throw new Error('核对数据已失效，请刷新')
    const res = await unconfirmPaper({
      paperVersionId: review.paper_version.id,
      baseRevision: review.paper_version.revision_counter,
      requestId: payload.requestId,
      itemIds: payload.itemIds,
    })
    setNonce((n) => n + 1)
    return { ok: true, message: '已撤销确认：值保留可修改，整卷确认口径同步失效，统计刷新已通知。' }
  }

  async function handleCreatePaper() {
    const labels = manualLabels
      .split('\n')
      .map((line) => line.trim())
      .filter(Boolean)
    if (labels.length === 0 || selectedClassId == null) {
      setError('先建卷需要至少一个题项（每行：标签|题号|组名，题号/组名可省略）')
      return
    }
    setActionBusy(true)
    setError(null)
    try {
      const items = labels.map((line) => {
        const [source_label, question_no, group_key, group_label] = line.split('|').map((s) => s.trim())
        return {
          source_label,
          question_no: question_no || null,
          group_key: group_key || null,
          group_label: group_label || null,
        }
      })
      const res = await createPaperManually({
        examKey,
        teachingClassId: selectedClassId,
        academicYearId,
        paperVariant: manualVariant.trim() || 'main',
        items,
      })
      setManualLabels('')
      setNotice(`已创建试卷草稿 v${String(res.version_no)}（${String(res.item_count)} 项），可在成绩导入时复用该卷绑定成绩。`)
      setShowReview(true)
      await loadReview(res.paper_version_id)
      setNonce((n) => n + 1)
    } catch (err) {
      setError(apiErrorMessage(err))
    } finally {
      setActionBusy(false)
    }
  }

  return (
    <div className="space-y-6" data-testid="teaching-item-analysis-panel">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-slate-900">
            小题分析 · {examLabel}
          </h1>
          <p className="mt-1 text-sm text-slate-500">
            支持 .xls / .xlsx 动态多行表头与混合阅卷列导入，先预览核对再确认入库；未配置试卷满分时仍可查看实得分与作答分布。
          </p>
        </div>
        <Button variant="outline" size="sm" onClick={onBack}>
          <ArrowLeft className="h-4 w-4" />
          返回成绩分析
        </Button>
      </div>

      {error ? (
        <div className="flex items-center gap-2 rounded-md border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-700">
          <AlertCircle className="h-4 w-4 shrink-0" />
          <span>{error}</span>
        </div>
      ) : null}

      {notice ? (
        <div className="flex items-center gap-2 rounded-md border border-emerald-200 bg-emerald-50 px-3 py-2 text-sm text-emerald-700">
          <CheckCircle2 className="h-4 w-4 shrink-0" />
          <span>{notice}</span>
        </div>
      ) : null}

      {/* 上传与预览控制卡 */}
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-base">
            <FileSpreadsheet className="h-4 w-4 text-brand-600" />
            导入小题分表（XLS / XLSX）
          </CardTitle>
          <CardDescription>
            学号按文本保留前导零；系统自动识别合并表头、得分/作答对与题组汇总，绝不从最高分猜测满分。
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-4">
            <label className="space-y-1 text-xs">
              <span className="font-medium text-slate-600">教学班</span>
              <select
                aria-label="小题导入教学班"
                value={selectedClassId != null ? String(selectedClassId) : ''}
                onChange={(e) => {
                  const nextClassId = Number(e.target.value)
                  userPickedClassRef.current = true
                  selectedClassIdRef.current = nextClassId
                  setSelectedClassId(nextClassId)
                  invalidatePreview()
                }}
                className="w-full rounded-md border border-slate-200 bg-white pl-2.5 py-1.5 text-sm"
              >
                {classes.map((c) => (
                  <option key={c.id} value={String(c.id)}>
                    {c.label}
                  </option>
                ))}
              </select>
            </label>

            <label className="space-y-1 text-xs">
              <span className="font-medium text-slate-600">卷别</span>
              <input
                aria-label="卷别"
                value={paperVariant}
                onChange={(e) => {
                  setPaperVariant(e.target.value)
                  // 预览凭据绑定生成时的参数：卷别/复用目标变化后旧预览不再
                  // 代表表单当前状态，必须重新解析预览才能确认（#39 复审）
                  invalidatePreview()
                }}
                placeholder="main / A卷 / B卷"
                className="w-full rounded-md border border-slate-200 bg-white pl-2.5 py-1.5 text-sm"
              />
            </label>

            <label className="space-y-1 text-xs">
              <span className="font-medium text-slate-600">复用同卷标注（可选）</span>
              <select
                aria-label="复用同卷标注"
                value={reuseVersionId}
                onChange={(e) => {
                  setReuseVersionId(e.target.value)
                  // 切换复用目标后旧预览仍指向原版本，确认会按原版本落库；
                  // 清空预览强制重新解析（#39 复审）
                  invalidatePreview()
                }}
                className="w-full rounded-md border border-slate-200 bg-white pl-2.5 py-1.5 text-sm"
              >
                <option value="">新建试卷版本</option>
                {(overview?.paper_versions ?? []).map((v) => (
                  <option key={v.id} value={String(v.id)}>
                    {v.paper_variant} · v{String(v.version_no)} ({v.source_label ?? '草稿'})
                  </option>
                ))}
              </select>
            </label>

            <label className="space-y-1 text-xs">
              <span className="font-medium text-slate-600">小题分表格</span>
              <input
                aria-label="选择小题分表格"
                type="file"
                accept=".xlsx,.xls"
                onChange={(e) => {
                  setFile(e.target.files?.[0] ?? null)
                  invalidatePreview()
                  setColumnOverrides({})
                }}
                className="block w-full text-xs text-slate-600 file:mr-2 file:rounded file:border-0 file:bg-slate-100 file:px-2.5 file:py-1.5 file:text-xs file:font-medium"
              />
            </label>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <Button
              size="sm"
              disabled={!file || selectedClassId == null || busy}
              onClick={() => runPreview()}
            >
              <Upload className="h-4 w-4" />
              {busy ? '解析中…' : '解析并预览'}
            </Button>
            {previewMatchesBaseScope ? (
              <Button size="sm" variant="default" disabled={busy || !previewMatchesCurrent} onClick={handleConfirm}>
                <CheckCircle2 className="h-4 w-4" />
                确认入库
              </Button>
            ) : null}
          </div>
        </CardContent>
      </Card>

      {/* 预览结果：摘要、列角色人工纠正、逐人核对 */}
      {previewMatchesBaseScope && preview ? (
        <Card>
          <CardHeader>
            <CardTitle className="text-base">
              导入预览 · {preview.filename} ({preview.file_format.toUpperCase()})
            </CardTitle>
            <CardDescription>
              共识别 {String(preview.summary.item_count)} 个计分项（{String(preview.summary.paired_count)} 对得分/作答，{String(preview.summary.score_only_count)} 列仅得分，{String(preview.summary.group_count)} 个题组）；匹配 {String(preview.summary.matched_count)} 人，缺考 {String(preview.summary.absent_count)} 人，暂缓 {String(preview.summary.held_count)} 人。
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-4">
            {preview.reuse_info && !preview.reuse_info.complete ? (
              <div className="flex items-start gap-2 rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-sm text-amber-700" data-testid="reuse-mapping-incomplete-warning">
                <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
                <span>
                  复用映射不完整：{String(preview.reuse_info.unmapped_source_items.length)} / {String(preview.summary.item_count)} 列未映射到已有计分项，确认将被拒绝。请在下方核对列角色后重新上传预览，或改用全新试卷版本导入。
                </span>
              </div>
            ) : null}
            <div className="overflow-x-auto rounded-md border border-slate-200">
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>列</TableHead>
                    <TableHead>原始表头</TableHead>
                    <TableHead>所属题组</TableHead>
                    <TableHead>识别角色（可人工纠正）</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {preview.columns.slice(0, 30).map((col) => (
                    <TableRow key={col.col_index}>
                      <TableCell className="font-mono text-xs">{col.col_letter}</TableCell>
                      <TableCell className="text-xs">{col.raw_header}</TableCell>
                      <TableCell className="text-xs text-slate-500">{col.group_label ?? '—'}</TableCell>
                      <TableCell>
                        <select
                          aria-label={`列 ${col.col_letter} 角色`}
                          value={columnOverrides[col.col_index]?.col_role ?? col.col_role}
                          onChange={(e) => {
                            const next = {
                              ...columnOverrides,
                              [col.col_index]: { col_role: e.target.value },
                            }
                            setColumnOverrides(next)
                            runPreview(next)
                          }}
                          className="rounded border border-slate-200 bg-white pl-2 py-1 text-xs"
                        >
                          {ROLE_OPTIONS.map((opt) => (
                            <option key={opt.value} value={opt.value}>
                              {opt.label}
                            </option>
                          ))}
                        </select>
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </div>

            <div className="overflow-x-auto rounded-md border border-slate-200">
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>行</TableHead>
                    <TableHead>学号（文本）</TableHead>
                    <TableHead>姓名</TableHead>
                    <TableHead>状态</TableHead>
                    <TableHead>报表总分</TableHead>
                    <TableHead>计分列之和</TableHead>
                    <TableHead>核对说明</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {preview.students.slice(0, 20).map((s) => (
                    <TableRow key={s.row_index}>
                      <TableCell className="text-xs">{String(s.row_index)}</TableCell>
                      <TableCell className="font-mono text-xs">{s.student_id_text ?? '—'}</TableCell>
                      <TableCell className="text-xs">{s.student_name ?? '—'}</TableCell>
                      <TableCell>
                        <Badge variant={s.row_status === 'held' ? 'warning' : 'outline'}>
                          {s.match_status} / {s.row_status}
                        </Badge>
                      </TableCell>
                      <TableCell className="text-xs">{s.reported_total ?? '—'}</TableCell>
                      <TableCell className="text-xs">{s.computed_total ?? '—'}</TableCell>
                      <TableCell className="text-xs text-slate-500">
                        {s.check_notes.length > 0 ? s.check_notes.join('；') : '通过'}
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </div>
          </CardContent>
        </Card>
      ) : null}

      {/* D3 (#19)：先建卷标注（无成绩文件），后续导入复用绑定成绩 */}
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-base">
            <ClipboardList className="h-4 w-4 text-brand-600" />
            先建卷标注（无成绩文件）
          </CardTitle>
          <CardDescription>
            不用 AI 也能完成录入：每行一个题项，格式「标签|题号|组名|组显示名」（题号/组名可省略）。
            同组名自动聚合成题组（如整题 8 分、两问无明细）；创建后在成绩导入时选择「复用同卷标注」绑定成绩。
          </CardDescription>
        </CardHeader>
        <CardContent className="flex flex-wrap items-end gap-3">
          <label className="space-y-1 text-xs">
            <span className="font-medium text-slate-600">卷别</span>
            <input
              aria-label="先建卷卷别"
              value={manualVariant}
              onChange={(e) => setManualVariant(e.target.value)}
              className="w-24 rounded-md border border-slate-200 bg-white px-2 py-1.5 text-sm"
            />
          </label>
          <label className="grow space-y-1 text-xs">
            <span className="font-medium text-slate-600">题项清单（每行一个）</span>
            <textarea
              aria-label="先建卷题项清单"
              value={manualLabels}
              onChange={(e) => setManualLabels(e.target.value)}
              rows={3}
              placeholder={'第1题|1\n第2题|2\n第8题(1)|8|g8|第8题\n第8题(2)|8|g8'}
              className="w-full rounded-md border border-slate-200 bg-white px-2 py-1.5 font-mono text-xs"
            />
          </label>
          <Button size="sm" variant="outline" disabled={busy || selectedClassId == null} onClick={handleCreatePaper}>
            创建试卷草稿
          </Button>
        </CardContent>
      </Card>

      {/* D3 (#19)：题目核对与人工录入（共用核对页） */}
      {overview?.selected_paper_version ? (
        <div className="flex flex-wrap items-center justify-between gap-2">
          <p className="text-sm text-slate-500">
            当前试卷 v{String(overview.selected_paper_version.version_no)}（{overview.selected_paper_version.status === 'confirmed' ? '整卷已确认' : '草稿'}），
            未确认项不能进入正式统计；满分、题号映射与考点在核对页人工确认后方可进入。
          </p>
          <div className="flex flex-wrap items-center gap-2">
            <Button size="sm" variant="default" onClick={openReview} data-slot="teaching-item-review-entry">
              <ClipboardList className="h-4 w-4" />
              题目核对与人工录入
            </Button>
            <a
              href={`/teaching/paper-parse?paper_version_id=${String(overview.selected_paper_version.id)}&exam_key=${encodeURIComponent(examKey)}${academicYearId != null ? `&academic_year_id=${String(academicYearId)}` : ''}`}
              data-slot="teaching-external-ai-entry"
              className="inline-flex h-8 items-center gap-1.5 rounded-md border border-slate-200 bg-white px-3 text-xs font-medium text-slate-700 hover:bg-slate-50"
            >
              <ExternalLink className="h-3.5 w-3.5" />
              外部 AI 解析
            </a>
            <a
              href={`/teaching/paper-parse?mode=inapp&paper_version_id=${String(overview.selected_paper_version.id)}&exam_key=${encodeURIComponent(examKey)}${academicYearId != null ? `&academic_year_id=${String(academicYearId)}` : ''}`}
              data-slot="teaching-inapp-parse-entry"
              className="inline-flex h-8 items-center gap-1.5 rounded-md border border-sky-200 bg-sky-50 px-3 text-xs font-medium text-sky-700 hover:bg-sky-100"
            >
              <FileSpreadsheet className="h-3.5 w-3.5" />
              系统内解析
            </a>
          </div>
        </div>
      ) : null}

      {showReview && review ? (
        <PaperItemReviewPanel
          review={review}
          busy={reviewBusy}
          onReload={() => {
            loadReview(review.paper_version.id)
            setNonce((n) => n + 1)
          }}
          onConfirmItems={handleConfirmItems}
          onConfirmGroup={handleConfirmGroup}
          onConfirmPaperMax={handleConfirmPaperMax}
          onConfirmPaper={handleConfirmPaper}
          onUnconfirm={handleUnconfirm}
        />
      ) : null}
      {showReview && reviewError ? (
        <div className="flex items-center gap-2 rounded-md border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-700">
          <AlertCircle className="h-4 w-4 shrink-0" />
          <span>{reviewError}</span>
        </div>
      ) : null}

      {/* 已入库概览：实得分与作答分布（无试卷也可用） */}
      <Card>
        <CardHeader>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <CardTitle className="text-base">已导入小题概览（实得分与作答分布）</CardTitle>
            {overview && overview.paper_versions.length > 1 ? (
              <select
                aria-label="查看试卷版本"
                value={overviewVersionId}
                onChange={(e) => setOverviewVersionId(e.target.value)}
                className="rounded border border-slate-200 bg-white pl-2 py-1 text-xs"
              >
                {overview.paper_versions.map((v) => (
                  <option key={v.id} value={String(v.id)}>
                    {v.paper_variant} · v{String(v.version_no)}
                  </option>
                ))}
              </select>
            ) : null}
          </div>
          <CardDescription>
            {loadingOverview
              ? '正在加载…'
              : overview?.selected_paper_version
                ? `当前卷别：${overview.selected_paper_version.paper_variant} · v${String(overview.selected_paper_version.version_no)}（${overview.selected_paper_version.status === 'confirmed' ? '整卷已确认' : '草稿：满分、题号映射与考点待核对页人工确认'}）`
                : '当前考试尚未导入小题分表。'}
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          {overview && overview.class_imports.length > 0 ? (
            <div className="flex flex-wrap items-center gap-2">
              {overview.class_imports.map((ci) => (
                <div
                  key={ci.id}
                  className="flex items-center gap-2 rounded-md border border-slate-200 bg-slate-50 px-2.5 py-1.5 text-xs"
                >
                  <span className="font-medium text-slate-700">{ci.class_label}</span>
                  <span className="text-slate-500">{ci.filename}</span>
                  <Badge variant={ci.status === 'confirmed' ? 'outline' : 'secondary'}>
                    {ci.status === 'confirmed' ? '已确认' : '已撤销'}
                  </Badge>
                  {ci.status === 'confirmed' ? (
                    <Button
                      size="sm"
                      variant="ghost"
                      className="h-6 px-1.5 text-xs text-rose-600"
                      disabled={busy}
                      onClick={() => handleRevert(ci.id)}
                    >
                      <RotateCcw className="mr-1 h-3 w-3" />
                      撤销重导
                    </Button>
                  ) : null}
                </div>
              ))}
            </div>
          ) : null}

          {overview && overview.items.length > 0 ? (
            <div className="overflow-x-auto rounded-md border border-slate-200">
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>题项</TableHead>
                    <TableHead>题组</TableHead>
                    <TableHead>实考/零分/缺考</TableHead>
                    <TableHead>实得均分</TableHead>
                    <TableHead>最高 / 最低</TableHead>
                    <TableHead>作答分布</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {overview.items.map((it) => (
                    <TableRow key={it.item_id}>
                      <TableCell className="text-xs font-medium">{it.source_label}</TableCell>
                      <TableCell className="text-xs text-slate-500">{it.group_label ?? '—'}</TableCell>
                      <TableCell className="text-xs">
                        {String(it.valid_count)} / {String(it.zero_count)} / {String(it.absent_count)}
                      </TableCell>
                      <TableCell className="text-xs">
                        {it.avg_score != null ? it.avg_score.toFixed(2) : '—'}
                      </TableCell>
                      <TableCell className="text-xs">
                        {it.max_observed != null ? `${String(it.max_observed)} / ${String(it.min_observed)}` : '—'}
                      </TableCell>
                      <TableCell className="text-xs text-slate-600">
                        {Object.keys(it.answer_distribution).length > 0
                          ? Object.entries(it.answer_distribution)
                              .map(([k, v]) => `${k}:${String(v)}`)
                              .join(' ')
                          : '—'}
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </div>
          ) : null}
        </CardContent>
      </Card>

      {/* D6 (#22) 本地小题得分率计算、讲评表与学生 × 题目矩阵 */}
      {overview?.selected_paper_version ? (
        <ItemStatsWorkspace
          paperVersionId={overview.selected_paper_version.id}
          academicYearId={academicYearId}
          refreshNonce={nonce}
        />
      ) : null}
    </div>
  )
}
