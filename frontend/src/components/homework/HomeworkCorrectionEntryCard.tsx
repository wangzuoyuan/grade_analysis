'use client'

/**
 * 教学工作台作业录入页签内的「试卷订正 / 关联试卷」面板（E2 / #25）。
 *
 * - 支持两种无种类/无专题的订正录入方式：
 *   1. 关联已导入试卷：支持 personal_loss（个人失分题）/ selected_units（指定题）/ full_paper（全卷），
 *      提交前预览批次内容、来源版本、应交名单、每人题目和排除原因，确认后仅创建一个批次；
 *   2. 普通订正（无小题明细）：复用普通 homeworkPreview / homeworkConfirm，
 *      持久化 source='correction'、correction_mode='manual' 与可选关联考试名称/日期。
 */

import { useEffect, useRef, useState } from 'react'
import { AlertCircle, CheckCircle2, Loader2, RefreshCw } from 'lucide-react'

import { apiErrorMessage } from '@/components/link/error-text'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import {
  ApiV1Error,
  homeworkConfirm,
  homeworkCorrectionCancelPreview,
  homeworkCorrectionConfirm,
  homeworkCorrectionPapers,
  homeworkCorrectionPreview,
  homeworkPreview,
  type HomeworkConfirmResponse,
  type HomeworkCorrectionConfirmResponse,
  type HomeworkCorrectionMode,
  type HomeworkCorrectionPaperSummary,
  type HomeworkCorrectionPreviewResponse,
  type HomeworkPreviewResponse,
} from '@/lib/api-v1'
import { formatScoreNum } from '@/lib/item-stats-api'

function todayISO(): string {
  const now = new Date()
  const local = new Date(now.getTime() - now.getTimezoneOffset() * 60_000)
  return local.toISOString().slice(0, 10)
}

const MODE_OPTIONS: Array<{ value: HomeworkCorrectionMode; label: string }> = [
  { value: 'personal_loss', label: '个人失分题' },
  { value: 'selected_units', label: '指定题目' },
  { value: 'full_paper', label: '全卷题目' },
]

export function HomeworkCorrectionEntryCard({
  mode,
  scopeSubject,
  teachingClassId,
  academicYearId,
  onConfirmed,
}: {
  mode: 'paper' | 'manual'
  scopeSubject: string | null
  teachingClassId?: number
  academicYearId?: number
  onConfirmed: () => void
}) {
  // ── 关联试卷状态 ──
  const [papers, setPapers] = useState<HomeworkCorrectionPaperSummary[]>([])
  const [loadingPapers, setLoadingPapers] = useState(false)
  const [selectedPaperId, setSelectedPaperId] = useState<number | null>(null)
  const [corrMode, setCorrMode] = useState<HomeworkCorrectionMode>('personal_loss')
  const [selectedUnitIds, setSelectedUnitIds] = useState<string[]>([])
  const [includeZeroLoss, setIncludeZeroLoss] = useState(false)
  const [initialStatus, setInitialStatus] = useState<'missing' | 'submitted'>('missing')

  // ── 共用元数据（无需种类或专题） ──
  const [content, setContent] = useState('')
  const [assignedDate, setAssignedDate] = useState(todayISO)
  const [dueDate, setDueDate] = useState('')

  // ── 普通订正（无小题明细）状态（绑定表单签名与请求序号，防迟到确认覆盖新表单） ──
  const [manualExamName, setManualExamName] = useState('')
  const [manualExamDate, setManualExamDate] = useState('')
  const [manualPreviewState, setManualPreviewState] = useState<{
    preview: HomeworkPreviewResponse
    formKey: string
  } | null>(null)
  const [manualResult, setManualResult] = useState<HomeworkConfirmResponse | null>(null)

  // ── 试卷订正预览/确认（绑定表单签名与请求序号，防慢响应错绑） ──
  const [paperPreviewState, setPaperPreviewState] = useState<{
    preview: HomeworkCorrectionPreviewResponse
    formKey: string
  } | null>(null)
  const [paperResult, setPaperResult] = useState<HomeworkCorrectionConfirmResponse | null>(null)
  const [previewing, setPreviewing] = useState(false)
  const [confirming, setConfirming] = useState(false)
  const busy = previewing || confirming
  const [error, setError] = useState<string | null>(null)
  const paperReqSeqRef = useRef(0)
  const paperConfirmSeqRef = useRef(0)
  const submittedPaperTokensRef = useRef<Set<string>>(new Set())
  const manualReqSeqRef = useRef(0)
  const manualConfirmSeqRef = useRef(0)
  const activePaperPreviewRef = useRef<{
    preview: HomeworkCorrectionPreviewResponse
    formKey: string
  } | null>(null)
  const activeManualPreviewRef = useRef<{
    preview: HomeworkPreviewResponse
    formKey: string
  } | null>(null)

  const effectiveIncludeZeroLoss = corrMode === 'personal_loss' ? includeZeroLoss : false

  const currentPaperFormKey = JSON.stringify({
    mode,
    teachingClassId: typeof teachingClassId === 'number' ? teachingClassId : null,
    academicYearId: typeof academicYearId === 'number' ? academicYearId : null,
    subject: scopeSubject ?? null,
    paperVersionId: selectedPaperId,
    corrMode,
    unitIds: corrMode === 'selected_units' ? [...new Set(selectedUnitIds)].sort() : [],
    includeZeroLoss: effectiveIncludeZeroLoss,
    content: content.trim(),
    assignedDate,
    dueDate,
    initialStatus,
  })
  const currentPaperFormKeyRef = useRef(currentPaperFormKey)
  currentPaperFormKeyRef.current = currentPaperFormKey

  const currentManualFormKey = JSON.stringify({
    mode,
    teachingClassId: typeof teachingClassId === 'number' ? teachingClassId : null,
    academicYearId: typeof academicYearId === 'number' ? academicYearId : null,
    subject: scopeSubject ?? null,
    manualExamName: manualExamName.trim(),
    manualExamDate,
    content: content.trim(),
    assignedDate,
    dueDate,
  })
  const currentManualFormKeyRef = useRef(currentManualFormKey)
  currentManualFormKeyRef.current = currentManualFormKey

  function invalidatePaperPreview() {
    paperReqSeqRef.current += 1
    paperConfirmSeqRef.current += 1
    const active = activePaperPreviewRef.current
    activePaperPreviewRef.current = null
    setPaperPreviewState(null)
    setPreviewing(false)
    setConfirming(false)
    if (active && !submittedPaperTokensRef.current.has(active.preview.token)) {
      void homeworkCorrectionCancelPreview(active.preview.token).catch(() => undefined)
    }
  }

  function invalidateManualPreview() {
    manualReqSeqRef.current += 1
    manualConfirmSeqRef.current += 1
    activeManualPreviewRef.current = null
    setManualPreviewState(null)
    setPreviewing(false)
    setConfirming(false)
  }

  useEffect(() => {
    setError(null)
    paperConfirmSeqRef.current += 1
    manualConfirmSeqRef.current += 1
    invalidatePaperPreview()
    invalidateManualPreview()
    setPaperResult(null)
    setManualResult(null)
  }, [mode, teachingClassId, academicYearId])

  useEffect(() => {
    return () => {
      paperReqSeqRef.current += 1
      paperConfirmSeqRef.current += 1
      manualReqSeqRef.current += 1
      manualConfirmSeqRef.current += 1
      activeManualPreviewRef.current = null
      const active = activePaperPreviewRef.current
      activePaperPreviewRef.current = null
      if (active && !submittedPaperTokensRef.current.has(active.preview.token)) {
        void homeworkCorrectionCancelPreview(active.preview.token).catch(() => undefined)
      }
    }
  }, [])

  useEffect(() => {
    if (mode !== 'paper' || typeof teachingClassId !== 'number') {
      setPapers([])
      setSelectedPaperId(null)
      return
    }
    let active = true
    setLoadingPapers(true)
    setError(null)
    homeworkCorrectionPapers({
      teaching_class_id: teachingClassId,
      ...(typeof academicYearId === 'number' ? { academic_year_id: academicYearId } : {}),
      ...(scopeSubject ? { subject: scopeSubject } : {}),
    })
      .then((res) => {
        if (!active) return
        setPapers(res.papers)
        setSelectedPaperId((prev) =>
          prev != null && res.papers.some((p) => p.id === prev) ? prev : res.papers[0]?.id ?? null,
        )
      })
      .catch((err) => {
        if (active) {
          setPapers([])
          setSelectedPaperId(null)
          setError(apiErrorMessage(err))
        }
      })
      .finally(() => {
        if (active) setLoadingPapers(false)
      })
    return () => {
      active = false
    }
  }, [mode, teachingClassId, academicYearId, scopeSubject])

  const activePaper = papers.find((p) => p.id === selectedPaperId) ?? null
  const isPaperPreviewMatched = Boolean(
    paperPreviewState != null &&
      paperPreviewState.formKey === currentPaperFormKey &&
      paperPreviewState.preview.teaching_class_id === teachingClassId &&
      paperPreviewState.preview.paper_version.id === selectedPaperId &&
      paperPreviewState.preview.assigned_date === assignedDate &&
      (paperPreviewState.preview.due_date ?? '') === dueDate &&
      paperPreviewState.preview.initial_status === initialStatus &&
      paperPreviewState.preview.correction_mode === corrMode &&
      Boolean(paperPreviewState.preview.include_zero_loss) === effectiveIncludeZeroLoss,
  )
  const paperPreview = isPaperPreviewMatched && paperPreviewState ? paperPreviewState.preview : null
  const isManualPreviewMatched = Boolean(
    manualPreviewState != null && manualPreviewState.formKey === currentManualFormKey,
  )
  const manualPreview =
    isManualPreviewMatched && manualPreviewState ? manualPreviewState.preview : null

  async function handleCancelPaperPreview() {
    invalidatePaperPreview()
  }

  async function handlePaperPreview() {
    if (typeof teachingClassId !== 'number') {
      setError('请先在页面上方选择一个具体教学班')
      return
    }
    if (!activePaper) {
      setError('当前教学班暂无已导入小题分的试卷版本，可改用「普通订正（无小题明细）」')
      return
    }
    if (corrMode === 'selected_units' && selectedUnitIds.length === 0) {
      setError('请至少选择一道要订正的题目')
      return
    }
    invalidatePaperPreview()
    const reqSeq = paperReqSeqRef.current
    const reqFormKey = currentPaperFormKeyRef.current
    setPreviewing(true)
    setError(null)
    setPaperResult(null)
    try {
      const resp = await homeworkCorrectionPreview({
        teaching_class_id: teachingClassId,
        ...(typeof academicYearId === 'number' ? { academic_year_id: academicYearId } : {}),
        ...(scopeSubject ? { subject: scopeSubject } : {}),
        paper_version_id: activePaper.id,
        correction_mode: corrMode,
        ...(corrMode === 'selected_units' ? { unit_ids: selectedUnitIds } : {}),
        include_zero_loss: effectiveIncludeZeroLoss,
        content: content.trim() || `${activePaper.exam_name} 订正`,
        assigned_date: assignedDate,
        ...(dueDate ? { due_date: dueDate } : {}),
        initial_status: initialStatus,
        expected_revision_counter: activePaper.revision_counter,
      })
      if (
        paperReqSeqRef.current !== reqSeq ||
        currentPaperFormKeyRef.current !== reqFormKey
      ) {
        void homeworkCorrectionCancelPreview(resp.token).catch(() => undefined)
        return
      }
      const bound = { preview: resp, formKey: reqFormKey }
      activePaperPreviewRef.current = bound
      setPaperPreviewState(bound)
    } catch (err) {
      if (paperReqSeqRef.current === reqSeq && currentPaperFormKeyRef.current === reqFormKey) {
        setError(apiErrorMessage(err))
      }
    } finally {
      if (paperReqSeqRef.current === reqSeq && currentPaperFormKeyRef.current === reqFormKey) {
        setPreviewing(false)
      }
    }
  }

  async function handlePaperConfirm() {
    const active = activePaperPreviewRef.current
    if (
      !isPaperPreviewMatched ||
      !paperPreview ||
      !active ||
      active.formKey !== currentPaperFormKeyRef.current ||
      !paperPreview.can_confirm ||
      previewing ||
      confirming
    ) {
      if (active && active.formKey !== currentPaperFormKeyRef.current) {
        invalidatePaperPreview()
      }
      return
    }
    const tok = paperPreview.token
    const reqConfirmSeq = ++paperConfirmSeqRef.current
    const reqFormKey = currentPaperFormKeyRef.current
    const isSamePaperConfirm = () =>
      paperConfirmSeqRef.current === reqConfirmSeq &&
      currentPaperFormKeyRef.current === reqFormKey
    submittedPaperTokensRef.current.add(tok)
    setConfirming(true)
    setError(null)
    try {
      const res = await homeworkCorrectionConfirm(tok)
      onConfirmed()
      if (!isSamePaperConfirm()) return
      activePaperPreviewRef.current = null
      setPaperPreviewState(null)
      setPaperResult(res)
    } catch (err) {
      if (!isSamePaperConfirm()) return
      if (err instanceof ApiV1Error && err.status === 409) {
        activePaperPreviewRef.current = null
        setPaperPreviewState(null)
      }
      setError(
        err instanceof ApiV1Error && err.status === 409
          ? '试卷已重新核分、班级成员变动或预览已失效，请重新预览后再确认。'
          : apiErrorMessage(err),
      )
    } finally {
      if (isSamePaperConfirm()) {
        setConfirming(false)
      }
    }
  }

  async function handleManualPreview() {
    if (typeof teachingClassId !== 'number') {
      setError('请先在页面上方选择一个具体教学班')
      return
    }
    if (!scopeSubject) {
      setError('当前学科尚未解析完成')
      return
    }
    const effContent =
      content.trim() || (manualExamName.trim() ? `${manualExamName.trim()} 订正` : '试卷订正')
    invalidateManualPreview()
    const reqSeq = manualReqSeqRef.current
    const reqFormKey = currentManualFormKeyRef.current
    setPreviewing(true)
    setError(null)
    setManualResult(null)
    try {
      const resp = await homeworkPreview({
        mode: 'teaching',
        ...(typeof academicYearId === 'number' ? { academic_year_id: academicYearId } : {}),
        teaching_class_id: teachingClassId,
        subject: scopeSubject,
        content: effContent,
        source: 'correction',
        correction_mode: 'manual',
        ...(manualExamName.trim() ? { source_exam_name: manualExamName.trim() } : {}),
        ...(manualExamDate ? { source_exam_date: manualExamDate } : {}),
        assigned_date: assignedDate,
        ...(dueDate ? { due_date: dueDate } : {}),
        input: { kind: 'full', exceptions: [] },
      })
      if (
        manualReqSeqRef.current !== reqSeq ||
        currentManualFormKeyRef.current !== reqFormKey
      ) {
        return
      }
      const bound = { preview: resp, formKey: reqFormKey }
      activeManualPreviewRef.current = bound
      setManualPreviewState(bound)
    } catch (err) {
      if (
        manualReqSeqRef.current === reqSeq &&
        currentManualFormKeyRef.current === reqFormKey
      ) {
        setError(apiErrorMessage(err))
      }
    } finally {
      if (
        manualReqSeqRef.current === reqSeq &&
        currentManualFormKeyRef.current === reqFormKey
      ) {
        setPreviewing(false)
      }
    }
  }

  async function handleManualConfirm() {
    const active = activeManualPreviewRef.current
    if (
      !isManualPreviewMatched ||
      !manualPreview ||
      !active ||
      active.formKey !== currentManualFormKeyRef.current ||
      previewing ||
      confirming
    ) {
      if (active && active.formKey !== currentManualFormKeyRef.current) {
        invalidateManualPreview()
      }
      return
    }
    const tok = manualPreview.token
    const reqConfirmSeq = ++manualConfirmSeqRef.current
    const reqFormKey = currentManualFormKeyRef.current
    const isSameManualConfirm = () =>
      manualConfirmSeqRef.current === reqConfirmSeq &&
      currentManualFormKeyRef.current === reqFormKey
    setConfirming(true)
    setError(null)
    try {
      const res = await homeworkConfirm(tok)
      onConfirmed()
      if (!isSameManualConfirm()) return
      activeManualPreviewRef.current = null
      setManualPreviewState(null)
      setManualResult(res)
    } catch (err) {
      if (!isSameManualConfirm()) return
      setError(apiErrorMessage(err))
    } finally {
      if (isSameManualConfirm()) {
        setConfirming(false)
      }
    }
  }

  if (mode === 'manual') {
    return (
      <Card data-testid="homework-manual-correction-card">
        <CardHeader>
          <CardTitle>普通订正（无小题明细）</CardTitle>
          <CardDescription>
            没有导入小题分明细时，仍可登记订正批次（无需填写作业种类或专题）；填好关联考试后不会混入该场考前作业统计。
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          {error ? (
            <div className="flex items-start gap-2 rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800">
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
              <span>{error}</span>
            </div>
          ) : null}
          {manualResult ? (
            <div className="flex items-start gap-2 rounded-md border border-emerald-200 bg-emerald-50 px-3 py-3 text-xs text-emerald-900">
              <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-600" />
              <span>
                普通订正批次 #{String(manualResult.assignment_id)} 已登记（应交已默认全交，可在「作业记录」中按需标记缺交）。
              </span>
            </div>
          ) : null}

          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <div className="space-y-1">
              <label className="text-xs font-medium text-slate-500" htmlFor="manual-corr-exam">
                关联考试名称（可选）
              </label>
              <Input
                id="manual-corr-exam"
                value={manualExamName}
                onChange={(e) => {
                  invalidateManualPreview()
                  setManualExamName(e.target.value)
                }}
                placeholder="如 期中测试"
              />
            </div>
            <div className="space-y-1">
              <label className="text-xs font-medium text-slate-500" htmlFor="manual-corr-exam-date">
                考试日期（可选）
              </label>
              <Input
                id="manual-corr-exam-date"
                type="date"
                value={manualExamDate}
                onChange={(e) => {
                  invalidateManualPreview()
                  setManualExamDate(e.target.value)
                }}
              />
            </div>
            <div className="space-y-1">
              <label className="text-xs font-medium text-slate-500" htmlFor="manual-corr-content">
                订正内容（可选）
              </label>
              <Input
                id="manual-corr-content"
                value={content}
                onChange={(e) => {
                  invalidateManualPreview()
                  setContent(e.target.value)
                }}
                placeholder="如 期中试卷订正"
              />
            </div>
            <div className="space-y-1">
              <label className="text-xs font-medium text-slate-500" htmlFor="manual-corr-date">
                布置日期
              </label>
              <Input
                id="manual-corr-date"
                type="date"
                value={assignedDate}
                onChange={(e) => {
                  invalidateManualPreview()
                  setAssignedDate(e.target.value)
                }}
              />
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {!manualPreview ? (
              <Button
                type="button"
                disabled={busy || typeof teachingClassId !== 'number'}
                onClick={handleManualPreview}
                data-testid="hw-entry-manual-preview-btn"
              >
                {busy ? <Loader2 className="mr-1 h-4 w-4 animate-spin" /> : null}
                预览普通订正批次
              </Button>
            ) : (
              <>
                <span className="text-xs text-slate-600">
                  将创建 1 个普通订正批次，应交 {String(manualPreview.assignment.expected_members.length)} 人。
                </span>
                <Button
                  type="button"
                  disabled={!isManualPreviewMatched || busy}
                  onClick={handleManualConfirm}
                  data-testid="hw-entry-manual-confirm-btn"
                >
                  {busy ? <Loader2 className="mr-1 h-4 w-4 animate-spin" /> : null}
                  确认创建
                </Button>
                <Button type="button" variant="outline" onClick={invalidateManualPreview}>
                  取消
                </Button>
              </>
            )}
          </div>
        </CardContent>
      </Card>
    )
  }

  return (
    <Card data-testid="homework-paper-correction-card">
      <CardHeader>
        <CardTitle>关联试卷布置订正</CardTitle>
        <CardDescription>
          按所选试卷版本生成唯一订正批次，保存应交名单和每位学生的订正题单；无需填写作业种类或专题。
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        {error ? (
          <div className="flex items-start gap-2 rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800">
            <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
            <span>{error}</span>
          </div>
        ) : null}

        {paperResult ? (
          <div className="flex items-start gap-2 rounded-md border border-emerald-200 bg-emerald-50 px-3 py-3 text-xs text-emerald-900">
            <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-600" />
            <span>
              订正批次 #{String(paperResult.assignment_id)} 已创建，应交 {String(paperResult.expected_count)} 人 · 共 {String(paperResult.total_item_count)} 条个人订正题单。
            </span>
          </div>
        ) : null}

        {loadingPapers ? (
          <div className="flex items-center gap-2 text-xs text-slate-500">
            <Loader2 className="h-4 w-4 animate-spin" />
            正在读取当前教学班可关联试卷…
          </div>
        ) : papers.length === 0 ? (
          <p className="rounded-md border border-dashed border-slate-200 bg-slate-50 px-4 py-6 text-center text-xs text-slate-500">
            {typeof teachingClassId !== 'number'
              ? '请先在页面上方选择一个具体教学班。'
              : '当前教学班尚无已导入小题分的试卷版本，可切换至「普通订正（无小题明细）」。'}
          </p>
        ) : (
          <>
            <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
              <div className="space-y-1 sm:col-span-2">
                <label className="text-xs font-medium text-slate-500" htmlFor="hw-corr-paper">
                  关联试卷版本
                </label>
                <select
                  id="hw-corr-paper"
                  value={selectedPaperId ?? ''}
                  onChange={(e) => {
                    invalidatePaperPreview()
                    setSelectedPaperId(e.target.value ? Number(e.target.value) : null)
                    setSelectedUnitIds([])
                  }}
                  className="h-9 w-full rounded-md border border-slate-200 bg-white pl-2.5 text-sm"
                >
                  {papers.map((p) => (
                    <option key={p.id} value={p.id}>
                      {p.exam_name} · {p.paper_variant}（v{p.version_no}·r{p.revision_counter} · {p.student_count}人）
                    </option>
                  ))}
                </select>
              </div>
              <div className="space-y-1">
                <label className="text-xs font-medium text-slate-500" htmlFor="hw-corr-content">
                  订正内容（可选）
                </label>
                <Input
                  id="hw-corr-content"
                  value={content}
                  onChange={(e) => {
                    invalidatePaperPreview()
                    setContent(e.target.value)
                  }}
                  placeholder={activePaper ? `${activePaper.exam_name} 订正` : '订正内容'}
                />
              </div>
              <div className="space-y-1">
                <label className="text-xs font-medium text-slate-500" htmlFor="hw-corr-date">
                  布置日期
                </label>
                <Input
                  id="hw-corr-date"
                  type="date"
                  value={assignedDate}
                  onChange={(e) => {
                    invalidatePaperPreview()
                    setAssignedDate(e.target.value)
                  }}
                />
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              {MODE_OPTIONS.map((opt) => (
                <button
                  key={opt.value}
                  type="button"
                  onClick={() => {
                    invalidatePaperPreview()
                    setCorrMode(opt.value)
                  }}
                  className={`rounded-md border px-3 py-1.5 text-xs font-medium transition ${
                    corrMode === opt.value
                      ? 'border-sky-600 bg-sky-600 text-white'
                      : 'border-slate-200 bg-white text-slate-700 hover:bg-slate-50'
                  }`}
                >
                  {opt.label}
                </button>
              ))}
              <select
                aria-label="初始收交状态"
                value={initialStatus}
                onChange={(e) => {
                  invalidatePaperPreview()
                  setInitialStatus(e.target.value as 'missing' | 'submitted')
                }}
                className="ml-auto rounded border border-slate-200 bg-white pl-2 py-1 text-xs"
              >
                <option value="missing">初始待交</option>
                <option value="submitted">初始已交</option>
              </select>
              <Input
                type="date"
                aria-label="截止日期（可选）"
                className="h-8 w-40 text-xs"
                value={dueDate}
                onChange={(e) => {
                  invalidatePaperPreview()
                  setDueDate(e.target.value)
                }}
              />
            </div>

            {corrMode === 'personal_loss' ? (
              <label className="flex items-center gap-2 text-xs text-slate-600">
                <input
                  type="checkbox"
                  checked={includeZeroLoss}
                  onChange={(e) => {
                    invalidatePaperPreview()
                    setIncludeZeroLoss(e.target.checked)
                  }}
                />
                包含无失分题学生（默认排除全对、缺考或暂不可判断者）
              </label>
            ) : null}

            {corrMode === 'selected_units' && activePaper ? (
              <div className="flex flex-wrap gap-1.5 rounded border border-slate-200 bg-slate-50 p-2">
                {activePaper.units.map((u) => {
                  const active = selectedUnitIds.includes(u.unit_id)
                  return (
                    <button
                      key={u.unit_id}
                      type="button"
                      onClick={() => {
                        invalidatePaperPreview()
                        setSelectedUnitIds((prev) =>
                          prev.includes(u.unit_id) ? prev.filter((id) => id !== u.unit_id) : [...prev, u.unit_id],
                        )
                      }}
                      className={`rounded border px-2 py-0.5 text-xs ${
                        active
                          ? 'border-sky-500 bg-sky-50 font-medium text-sky-800'
                          : 'border-slate-200 bg-white text-slate-600'
                      }`}
                    >
                      {u.label}
                      {u.max_points != null ? ` /${formatScoreNum(u.max_points)}` : ''}
                    </button>
                  )
                })}
              </div>
            ) : null}

            {!paperPreview ? (
              <Button
                type="button"
                disabled={busy || !activePaper}
                onClick={handlePaperPreview}
                data-testid="hw-entry-corr-preview-btn"
              >
                {busy ? <Loader2 className="mr-1 h-4 w-4 animate-spin" /> : null}
                预览订正名单与题单
              </Button>
            ) : (
              <div className="space-y-3 rounded-lg border border-sky-200 bg-sky-50/40 p-3 text-xs">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="font-semibold text-slate-900">{paperPreview.content}</span>
                  <div className="flex flex-wrap gap-1.5">
                    <Badge variant="outline">
                      v{String(paperPreview.paper_version.version_no)}·r{String(paperPreview.paper_version.revision_counter)}
                    </Badge>
                    <Badge variant="secondary">应交 {String(paperPreview.expected_student_count)} 人</Badge>
                    <Badge variant="outline">排除 {String(paperPreview.excluded_student_count)} 人</Badge>
                  </div>
                </div>
                {paperPreview.warnings.map((w, i) => (
                  <div key={i} className="rounded border border-amber-200 bg-amber-50 px-2.5 py-1.5 text-amber-800">
                    {w}
                  </div>
                ))}
                <div className="max-h-52 space-y-1.5 overflow-y-auto rounded border border-slate-200 bg-white p-2">
                  {paperPreview.students.map((s) => (
                    <div key={String(s.identity_id)} className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 pb-1 last:border-b-0 last:pb-0">
                      <span className="font-medium text-slate-800">{s.student_name}</span>
                      <span className="text-slate-600">
                        {s.items.map((it) => `${it.label}(${it.status === 'valid' ? formatScoreNum(it.score) : it.status_label}/${formatScoreNum(it.max_points)})`).join('、')}
                      </span>
                    </div>
                  ))}
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <Button
                    type="button"
                    disabled={!isPaperPreviewMatched || !paperPreview.can_confirm || busy}
                    onClick={handlePaperConfirm}
                    data-testid="hw-entry-corr-confirm-btn"
                  >
                    {busy ? <Loader2 className="mr-1 h-4 w-4 animate-spin" /> : null}
                    确认创建唯一订正批次
                  </Button>
                  <Button type="button" variant="outline" size="sm" onClick={handlePaperPreview} disabled={busy}>
                    <RefreshCw className="mr-1 h-3.5 w-3.5" />
                    重新预览
                  </Button>
                  <Button type="button" variant="outline" size="sm" onClick={handleCancelPaperPreview} disabled={busy}>
                    取消
                  </Button>
                </div>
              </div>
            )}
          </>
        )}
      </CardContent>
    </Card>
  )
}
