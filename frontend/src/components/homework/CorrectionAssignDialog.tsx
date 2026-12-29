'use client'

/**
 * 从试卷或个人错题布置订正的预览与确认弹窗（E2 / #25）。
 *
 * - 支持三种模式：personal_loss（个人失分题，默认排除无失分题者）、selected_units（指定题）、full_paper（全卷）；
 * - 无需填写作业种类或专题，仅保存作业内容、应交名单和逐人题单快照；
 * - 两段式：先 preview（零写入）展示批次内容、来源版本、应交名单、每人题目与排除原因，教师确认后才创建**唯一**一个批次；
 * - 取消时会作废未确认的预览 token；确认按钮防止重复点击，遇 409（并发改分/转班/过期）引导重新预览。
 */

import { useEffect, useMemo, useRef, useState } from 'react'
import { AlertCircle, CheckCircle2, Loader2, RefreshCw } from 'lucide-react'

import { apiErrorMessage } from '@/components/link/error-text'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import {
  ApiV1Error,
  homeworkCorrectionCancelPreview,
  homeworkCorrectionConfirm,
  homeworkCorrectionPapers,
  homeworkCorrectionPreview,
  type HomeworkCorrectionConfirmResponse,
  type HomeworkCorrectionMode,
  type HomeworkCorrectionPreviewResponse,
} from '@/lib/api-v1'
import { formatScoreNum } from '@/lib/item-stats-api'

export interface CorrectionAssignClassOption {
  teaching_class_id: number
  class_label: string
}

export interface CorrectionAssignUnitOption {
  unit_id: string
  label: string
  max_points: number | null
  scoring_mode?: string | null
}

export interface CorrectionAssignDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  paperVersionId: number | null
  examName: string
  paperVariant?: string | null
  versionNo?: number | null
  revisionCounter?: number | null
  academicYearId?: number | null
  subject?: string | null
  availableClasses: CorrectionAssignClassOption[]
  defaultTeachingClassId?: number | null
  availableUnits: CorrectionAssignUnitOption[]
  defaultUnitIds?: string[]
  /** 限定为部分学生（如个人明细抽屉/学生档案入口）；为空则按所选教学班全班范围 */
  presetIdentityIds?: number[]
  presetStudentLabel?: string | null
  defaultMode?: HomeworkCorrectionMode
  onCreated?: (res: HomeworkCorrectionConfirmResponse) => void
}

const MODE_LABELS: Record<HomeworkCorrectionMode, string> = {
  personal_loss: '个人失分题',
  selected_units: '指定题目',
  full_paper: '全卷题目',
}

function todayISO(): string {
  const now = new Date()
  const local = new Date(now.getTime() - now.getTimezoneOffset() * 60_000)
  return local.toISOString().slice(0, 10)
}

interface BoundCorrectionPreview {
  preview: HomeworkCorrectionPreviewResponse
  formKey: string
  sessionSeq: number
}

function buildCorrectionPreviewFormKey(input: {
  paperVersionId: number | null
  academicYearId?: number | null
  subject?: string | null
  selectedClassId: number | null
  correctionMode: HomeworkCorrectionMode
  selectedUnitIds: string[]
  presetIdentityIds?: number[]
  includeZeroLoss: boolean
  content: string
  examName: string
  assignedDate: string
  dueDate: string
  initialStatus: 'missing' | 'submitted'
  revisionCounter?: number | null
}): string {
  const normUnits =
    input.correctionMode === 'selected_units'
      ? [...new Set(input.selectedUnitIds)].sort()
      : []
  const normIds =
    input.presetIdentityIds && input.presetIdentityIds.length > 0
      ? [...new Set(input.presetIdentityIds)].sort((a, b) => a - b)
      : []
  return JSON.stringify({
    paperVersionId: input.paperVersionId,
    academicYearId: typeof input.academicYearId === 'number' ? input.academicYearId : null,
    subject: input.subject ?? null,
    selectedClassId: input.selectedClassId,
    correctionMode: input.correctionMode,
    unitIds: normUnits,
    identityIds: normIds,
    includeZeroLoss: input.correctionMode === 'personal_loss' ? input.includeZeroLoss : false,
    content: input.content.trim() || `${input.examName} 订正`,
    assignedDate: input.assignedDate,
    dueDate: input.dueDate,
    initialStatus: input.initialStatus,
    revisionCounter: typeof input.revisionCounter === 'number' ? input.revisionCounter : null,
  })
}

export function CorrectionAssignDialog({
  open,
  onOpenChange,
  paperVersionId,
  examName,
  paperVariant,
  versionNo,
  revisionCounter,
  academicYearId,
  subject,
  availableClasses,
  defaultTeachingClassId,
  availableUnits,
  defaultUnitIds,
  presetIdentityIds,
  presetStudentLabel,
  defaultMode = 'personal_loss',
  onCreated,
}: CorrectionAssignDialogProps) {
  const [selectedClassId, setSelectedClassId] = useState<number | null>(null)
  const [correctionMode, setCorrectionMode] = useState<HomeworkCorrectionMode>(defaultMode)
  const [selectedUnitIds, setSelectedUnitIds] = useState<string[]>([])
  const [includeZeroLoss, setIncludeZeroLoss] = useState(false)
  const [content, setContent] = useState('')
  const [assignedDate, setAssignedDate] = useState(todayISO)
  const [dueDate, setDueDate] = useState('')
  const [initialStatus, setInitialStatus] = useState<'missing' | 'submitted'>('missing')

  const [previewState, setPreviewState] = useState<BoundCorrectionPreview | null>(null)
  const [previewing, setPreviewing] = useState(false)
  const [confirming, setConfirming] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [result, setResult] = useState<HomeworkCorrectionConfirmResponse | null>(null)
  const [fetchedUnits, setFetchedUnits] = useState<CorrectionAssignUnitOption[]>([])
  const confirmingRef = useRef(false)
  const sessionSeqRef = useRef(0)
  const previewReqSeqRef = useRef(0)
  const confirmReqSeqRef = useRef(0)
  const submittedTokensRef = useRef<Set<string>>(new Set())
  const activePreviewRef = useRef<BoundCorrectionPreview | null>(null)
  const openRef = useRef(open)
  openRef.current = open

  // 单一来源：仅个人失分题模式生效，防止勾选后切至全卷/指定题目时请求与校验不一致
  const effectiveIncludeZeroLoss = correctionMode === 'personal_loss' ? includeZeroLoss : false

  const currentFormKey = buildCorrectionPreviewFormKey({
    paperVersionId,
    academicYearId,
    subject,
    selectedClassId,
    correctionMode,
    selectedUnitIds,
    presetIdentityIds,
    includeZeroLoss: effectiveIncludeZeroLoss,
    content,
    examName,
    assignedDate,
    dueDate,
    initialStatus,
    revisionCounter,
  })
  const currentFormKeyRef = useRef(currentFormKey)
  currentFormKeyRef.current = currentFormKey

  const assignableUnits = useMemo(() => {
    const src = availableUnits.length > 0 ? availableUnits : fetchedUnits
    return src.filter((u) => u.scoring_mode !== 'excluded')
  }, [availableUnits, fetchedUnits])

  async function cancelActivePreview(tok: string | null) {
    if (!tok) return
    try {
      await homeworkCorrectionCancelPreview(tok)
    } catch {
      // 取消是尽力而为的清理，关闭窗口不阻塞用户
    }
  }

  function invalidatePreview() {
    previewReqSeqRef.current += 1
    confirmReqSeqRef.current += 1
    setPreviewing(false)
    setConfirming(false)
    confirmingRef.current = false
    const active = activePreviewRef.current
    activePreviewRef.current = null
    setPreviewState(null)
    if (active && !submittedTokensRef.current.has(active.preview.token)) {
      void cancelActivePreview(active.preview.token)
    }
  }

  useEffect(() => {
    if (!open || availableUnits.length > 0 || paperVersionId == null || selectedClassId == null) {
      if (availableUnits.length > 0) setFetchedUnits([])
      return
    }
    let active = true
    homeworkCorrectionPapers({
      teaching_class_id: selectedClassId,
      ...(typeof academicYearId === 'number' ? { academic_year_id: academicYearId } : {}),
      ...(subject ? { subject } : {}),
    })
      .then((res) => {
        if (!active) return
        const found = res.papers.find((p) => p.id === paperVersionId)
        setFetchedUnits(
          found
            ? found.units.map((u) => ({
                unit_id: u.unit_id,
                label: u.label,
                max_points: u.max_points,
                scoring_mode: u.scoring_mode,
              }))
            : [],
        )
      })
      .catch(() => {
        if (active) setFetchedUnits([])
      })
    return () => {
      active = false
    }
  }, [open, availableUnits.length, paperVersionId, selectedClassId, academicYearId, subject])

  useEffect(() => {
    sessionSeqRef.current += 1
    confirmReqSeqRef.current += 1
    invalidatePreview()
    setConfirming(false)
    confirmingRef.current = false
    if (!open) return
    const initClass =
      defaultTeachingClassId ??
      (availableClasses.length === 1 ? availableClasses[0].teaching_class_id : availableClasses[0]?.teaching_class_id ?? null)
    setSelectedClassId(initClass)
    setCorrectionMode(defaultMode)
    setSelectedUnitIds(defaultUnitIds && defaultUnitIds.length > 0 ? defaultUnitIds : [])
    setIncludeZeroLoss(false)
    setContent(`${examName} 订正`)
    setAssignedDate(todayISO())
    setDueDate('')
    setInitialStatus('missing')
    setError(null)
    setResult(null)
  }, [open, defaultTeachingClassId, availableClasses, defaultMode, defaultUnitIds, examName])

  useEffect(() => {
    return () => {
      sessionSeqRef.current += 1
      previewReqSeqRef.current += 1
      confirmReqSeqRef.current += 1
      const active = activePreviewRef.current
      activePreviewRef.current = null
      if (active && !submittedTokensRef.current.has(active.preview.token)) {
        void cancelActivePreview(active.preview.token)
      }
    }
  }, [])

  function handleOpenChange(nextOpen: boolean) {
    if (!nextOpen) {
      sessionSeqRef.current += 1
      confirmReqSeqRef.current += 1
      invalidatePreview()
      setConfirming(false)
      confirmingRef.current = false
    }
    onOpenChange(nextOpen)
  }

  function toggleUnit(unitId: string) {
    invalidatePreview()
    setSelectedUnitIds((prev) =>
      prev.includes(unitId) ? prev.filter((id) => id !== unitId) : [...prev, unitId],
    )
  }

  const isPreviewMatched = Boolean(
    open &&
      !previewing &&
      previewState != null &&
      previewState.sessionSeq === sessionSeqRef.current &&
      previewState.formKey === currentFormKey &&
      previewState.preview.teaching_class_id === selectedClassId &&
      previewState.preview.assigned_date === assignedDate &&
      (previewState.preview.due_date ?? '') === dueDate &&
      previewState.preview.initial_status === initialStatus &&
      previewState.preview.correction_mode === correctionMode &&
      Boolean(previewState.preview.include_zero_loss) === effectiveIncludeZeroLoss,
  )
  const preview = isPreviewMatched && previewState ? previewState.preview : null

  async function handlePreview() {
    if (paperVersionId == null) return
    if (selectedClassId == null) {
      setError('请先选择目标教学班')
      return
    }
    if (correctionMode === 'selected_units' && selectedUnitIds.length === 0) {
      setError('请至少选择一道要订正的题目')
      return
    }
    if (!assignedDate) {
      setError('请选择布置日期')
      return
    }
    invalidatePreview()
    const reqSeq = previewReqSeqRef.current
    const reqSessionSeq = sessionSeqRef.current
    const reqFormKey = currentFormKeyRef.current
    setPreviewing(true)
    setError(null)
    setResult(null)
    try {
      const resp = await homeworkCorrectionPreview({
        teaching_class_id: selectedClassId,
        ...(typeof academicYearId === 'number' ? { academic_year_id: academicYearId } : {}),
        ...(subject ? { subject } : {}),
        paper_version_id: paperVersionId,
        correction_mode: correctionMode,
        ...(correctionMode === 'selected_units' ? { unit_ids: selectedUnitIds } : {}),
        ...(presetIdentityIds && presetIdentityIds.length > 0
          ? { identity_ids: presetIdentityIds }
          : {}),
        include_zero_loss: effectiveIncludeZeroLoss,
        content: content.trim() || `${examName} 订正`,
        assigned_date: assignedDate,
        ...(dueDate ? { due_date: dueDate } : {}),
        initial_status: initialStatus,
        ...(typeof revisionCounter === 'number' ? { expected_revision_counter: revisionCounter } : {}),
      })
      if (
        !openRef.current ||
        sessionSeqRef.current !== reqSessionSeq ||
        previewReqSeqRef.current !== reqSeq ||
        currentFormKeyRef.current !== reqFormKey
      ) {
        void cancelActivePreview(resp.token)
        return
      }
      const bound: BoundCorrectionPreview = {
        preview: resp,
        formKey: reqFormKey,
        sessionSeq: reqSessionSeq,
      }
      activePreviewRef.current = bound
      setPreviewState(bound)
    } catch (err) {
      if (
        !openRef.current ||
        sessionSeqRef.current !== reqSessionSeq ||
        previewReqSeqRef.current !== reqSeq
      ) {
        return
      }
      if (err instanceof ApiV1Error && err.status === 409) {
        setError('试卷已重新核分或版本发生变化，请刷新页面后重新预览')
      } else {
        setError(apiErrorMessage(err))
      }
    } finally {
      if (
        openRef.current &&
        sessionSeqRef.current === reqSessionSeq &&
        previewReqSeqRef.current === reqSeq
      ) {
        setPreviewing(false)
      }
    }
  }

  async function handleConfirm() {
    const active = activePreviewRef.current
    if (
      !openRef.current ||
      !isPreviewMatched ||
      !preview ||
      !active ||
      active.sessionSeq !== sessionSeqRef.current ||
      active.formKey !== currentFormKeyRef.current ||
      active.preview.token !== preview.token ||
      !preview.can_confirm ||
      confirmingRef.current
    ) {
      if (active && (active.sessionSeq !== sessionSeqRef.current || active.formKey !== currentFormKeyRef.current)) {
        invalidatePreview()
      }
      return
    }
    const tokenToConfirm = preview.token
    const reqConfirmSeq = ++confirmReqSeqRef.current
    const reqSessionSeq = sessionSeqRef.current
    const reqFormKey = currentFormKeyRef.current
    const isSameConfirmSession = () =>
      openRef.current &&
      sessionSeqRef.current === reqSessionSeq &&
      confirmReqSeqRef.current === reqConfirmSeq &&
      currentFormKeyRef.current === reqFormKey
    submittedTokensRef.current.add(tokenToConfirm)
    confirmingRef.current = true
    setConfirming(true)
    setError(null)
    try {
      const res = await homeworkCorrectionConfirm(tokenToConfirm)
      onCreated?.(res)
      if (!isSameConfirmSession()) {
        return
      }
      activePreviewRef.current = null
      setPreviewState(null)
      setResult(res)
    } catch (err) {
      if (!isSameConfirmSession()) {
        return
      }
      if (err instanceof ApiV1Error && err.status === 409) {
        activePreviewRef.current = null
        setPreviewState(null)
        setError('试卷已改分、班级成员变动（如转班）或预览已失效，请重新预览后再确认。')
      } else {
        setError(apiErrorMessage(err))
      }
    } finally {
      if (isSameConfirmSession()) {
        setConfirming(false)
        confirmingRef.current = false
      }
    }
  }

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-3xl" data-testid="correction-assign-dialog">
        <DialogHeader>
          <DialogTitle className="flex flex-wrap items-center gap-2">
            <span>布置订正</span>
            <Badge variant="outline" className="text-xs font-normal">
              {examName}
              {paperVariant ? ` · ${paperVariant}` : ''}
              {versionNo != null && revisionCounter != null ? ` · v${String(versionNo)}·r${String(revisionCounter)}` : ''}
            </Badge>
          </DialogTitle>
          <DialogDescription>
            一场考试仅创建一个订正批次，每位学生保存自己布置时的个人订正题单、分值与原卷版本记录。无需填写作业种类或专题。
          </DialogDescription>
        </DialogHeader>

        {result ? (
          <div className="space-y-3 rounded-lg border border-emerald-200 bg-emerald-50 p-4 text-sm text-emerald-900" data-testid="correction-assign-success">
            <div className="flex items-start gap-2 font-medium">
              <CheckCircle2 className="mt-0.5 h-5 w-5 shrink-0 text-emerald-600" />
              <div>
                <p>
                  订正批次 #{String(result.assignment_id)} 已创建
                  {result.idempotent_replay ? '（已存在相同订正批次，未重复创建）' : ''}
                </p>
                <p className="mt-1 text-xs font-normal text-emerald-800">
                  应交 {String(result.expected_count)} 人 · 共生成 {String(result.total_item_count)} 条个人订正题目（第 {String(result.snapshot_version)} 版）
                </p>
                <p className="mt-1 text-xs font-normal text-emerald-700">
                  原考试成绩不会被订正状态静默改动；可前往「教学 → 作业跟进 → 作业记录」点姓名查看并逐题改对。
                </p>
              </div>
            </div>
            <DialogFooter>
              <Button type="button" onClick={() => onOpenChange(false)}>
                完成
              </Button>
            </DialogFooter>
          </div>
        ) : (
          <div className="space-y-4">
            {error ? (
              <div className="flex items-start gap-2 rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800">
                <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
                <span>{error}</span>
              </div>
            ) : null}

            {/* 配置区 */}
            <div className="grid gap-3 rounded-lg border border-slate-200 bg-slate-50/60 p-3 sm:grid-cols-2">
              <div className="space-y-1">
                <label className="text-xs font-medium text-slate-600" htmlFor="corr-class">
                  目标教学班
                </label>
                <select
                  id="corr-class"
                  value={selectedClassId ?? ''}
                  onChange={(e) => {
                    invalidatePreview()
                    setSelectedClassId(e.target.value ? Number(e.target.value) : null)
                  }}
                  className="h-9 w-full rounded-md border border-slate-200 bg-white pl-2.5 text-sm"
                >
                  {availableClasses.map((c) => (
                    <option key={c.teaching_class_id} value={c.teaching_class_id}>
                      {c.class_label}
                    </option>
                  ))}
                </select>
                {presetStudentLabel ? (
                  <p className="text-[11px] text-sky-700">当前仅面向：{presetStudentLabel}</p>
                ) : null}
              </div>

              <div className="space-y-1">
                <label className="text-xs font-medium text-slate-600" htmlFor="corr-content">
                  作业内容（可空，默认考试名+订正）
                </label>
                <Input
                  id="corr-content"
                  value={content}
                  onChange={(e) => {
                    invalidatePreview()
                    setContent(e.target.value)
                  }}
                  placeholder={`${examName} 订正`}
                />
              </div>

              <div className="space-y-1">
                <label className="text-xs font-medium text-slate-600" htmlFor="corr-assigned-date">
                  布置日期
                </label>
                <Input
                  id="corr-assigned-date"
                  type="date"
                  value={assignedDate}
                  onChange={(e) => {
                    invalidatePreview()
                    setAssignedDate(e.target.value)
                  }}
                />
              </div>

              <div className="space-y-1">
                <label className="text-xs font-medium text-slate-600" htmlFor="corr-due-date">
                  截止日期（可选）
                </label>
                <Input
                  id="corr-due-date"
                  type="date"
                  value={dueDate}
                  onChange={(e) => {
                    invalidatePreview()
                    setDueDate(e.target.value)
                  }}
                />
              </div>

              <div className="space-y-1 sm:col-span-2">
                <span className="text-xs font-medium text-slate-600">题单范围</span>
                <div className="flex flex-wrap gap-2">
                  {(Object.keys(MODE_LABELS) as HomeworkCorrectionMode[]).map((m) => (
                    <button
                      key={m}
                      type="button"
                      data-testid={`corr-mode-${m}`}
                      onClick={() => {
                        invalidatePreview()
                        setCorrectionMode(m)
                      }}
                      className={`rounded-md border px-3 py-1.5 text-xs font-medium transition ${
                        correctionMode === m
                          ? 'border-sky-600 bg-sky-600 text-white'
                          : 'border-slate-200 bg-white text-slate-700 hover:bg-slate-100'
                      }`}
                    >
                      {MODE_LABELS[m]}
                    </button>
                  ))}
                  <div className="ml-auto flex items-center gap-2 text-xs text-slate-600">
                    <span>初始收交状态：</span>
                    <select
                      aria-label="初始收交状态"
                      value={initialStatus}
                      onChange={(e) => {
                        invalidatePreview()
                        setInitialStatus(e.target.value as 'missing' | 'submitted')
                      }}
                      className="rounded border border-slate-200 bg-white pl-2 py-1 text-xs"
                    >
                      <option value="missing">待交（未交）</option>
                      <option value="submitted">已交</option>
                    </select>
                  </div>
                </div>
              </div>

              {correctionMode === 'personal_loss' ? (
                <label className="flex items-center gap-2 text-xs text-slate-600 sm:col-span-2">
                  <input
                    type="checkbox"
                    checked={includeZeroLoss}
                    onChange={(e) => {
                      invalidatePreview()
                      setIncludeZeroLoss(e.target.checked)
                    }}
                  />
                  包含无失分题学生（默认关闭：全对、缺考或暂不可判断者不进入应交名单）
                </label>
              ) : null}

              {correctionMode === 'selected_units' ? (
                <div className="space-y-1.5 sm:col-span-2">
                  <div className="flex items-center justify-between text-xs text-slate-600">
                    <span>选择要订正的题目（已选 {String(selectedUnitIds.length)} 道）</span>
                    <div className="flex gap-2">
                      <button
                        type="button"
                        className="text-sky-700 hover:underline"
                        onClick={() => {
                          invalidatePreview()
                          setSelectedUnitIds(assignableUnits.map((u) => u.unit_id))
                        }}
                      >
                        全选
                      </button>
                      <button
                        type="button"
                        className="text-slate-500 hover:underline"
                        onClick={() => {
                          invalidatePreview()
                          setSelectedUnitIds([])
                        }}
                      >
                        清空
                      </button>
                    </div>
                  </div>
                  <div className="flex max-h-36 flex-wrap gap-1.5 overflow-y-auto rounded border border-slate-200 bg-white p-2">
                    {assignableUnits.map((u) => {
                      const active = selectedUnitIds.includes(u.unit_id)
                      return (
                        <button
                          key={u.unit_id}
                          type="button"
                          onClick={() => toggleUnit(u.unit_id)}
                          className={`rounded border px-2 py-0.5 text-xs ${
                            active
                              ? 'border-sky-500 bg-sky-50 font-medium text-sky-800'
                              : 'border-slate-200 bg-slate-50 text-slate-600 hover:bg-slate-100'
                          }`}
                        >
                          {u.label}
                          {u.max_points != null ? ` /${formatScoreNum(u.max_points)}` : ''}
                        </button>
                      )
                    })}
                  </div>
                </div>
              ) : null}
            </div>

            {!preview ? (
              <div className="flex justify-end gap-2">
                <Button type="button" variant="outline" onClick={() => handleOpenChange(false)}>
                  取消
                </Button>
                <Button
                  type="button"
                  disabled={previewing || confirming || selectedClassId == null}
                  onClick={handlePreview}
                  data-testid="correction-preview-btn"
                >
                  {previewing ? <Loader2 className="mr-1 h-4 w-4 animate-spin" /> : null}
                  预览订正名单与题单
                </Button>
              </div>
            ) : (
              <div className="space-y-3 rounded-lg border border-sky-200 bg-sky-50/40 p-3" data-testid="correction-preview-panel">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="text-sm font-semibold text-slate-900">
                    预览：{preview.content}
                  </div>
                  <div className="flex flex-wrap items-center gap-1.5 text-xs">
                    <Badge variant="outline">
                      来源 {preview.paper_version.paper_variant} · v{String(preview.paper_version.version_no)}·r{String(preview.paper_version.revision_counter)}
                    </Badge>
                    <Badge variant="secondary">
                      应交 {String(preview.expected_student_count)} 人
                    </Badge>
                    <Badge variant="outline">
                      排除 {String(preview.excluded_student_count)} 人
                    </Badge>
                    <Badge variant="outline">
                      合计 {String(preview.total_item_count)} 题次
                    </Badge>
                  </div>
                </div>

                {preview.warnings.map((w, i) => (
                  <div
                    key={i}
                    className="rounded border border-amber-200 bg-amber-50 px-2.5 py-1.5 text-xs text-amber-800"
                  >
                    {w}
                  </div>
                ))}

                <div className="max-h-60 space-y-2 overflow-y-auto rounded-md border border-slate-200 bg-white p-2.5">
                  <div className="text-xs font-medium text-slate-700">应交名单及逐人冻结题单</div>
                  {preview.students.length === 0 ? (
                    <p className="py-4 text-center text-xs text-slate-500">当前无应交学生。</p>
                  ) : (
                    preview.students.map((s) => (
                      <div
                        key={String(s.identity_id)}
                        className="rounded border border-slate-200 bg-slate-50/50 p-2 text-xs"
                        data-testid={`corr-preview-student-${String(s.identity_id)}`}
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2 font-medium text-slate-800">
                          <span>
                            {s.student_name}
                            {s.student_id_text ? (
                              <span className="ml-1 font-normal text-slate-500">({s.student_id_text})</span>
                            ) : null}
                          </span>
                          <span className="tabular-nums text-rose-700">
                            {String(s.item_count)} 题
                            {s.loss_sum != null ? ` · 失 ${formatScoreNum(s.loss_sum)} 分` : ''}
                          </span>
                        </div>
                        <div className="mt-1.5 flex flex-wrap gap-1.5">
                          {s.items.map((it) => (
                            <span
                              key={it.unit_id}
                              className="inline-flex items-center gap-1 rounded border border-slate-200 bg-white px-2 py-0.5 text-[11px] text-slate-700"
                            >
                              <span className="font-medium">{it.label}</span>
                              <span className="tabular-nums text-slate-500">
                                {it.status === 'valid' ? formatScoreNum(it.score) : it.status_label}/
                                {it.max_points != null ? formatScoreNum(it.max_points) : '未知'}
                              </span>
                            </span>
                          ))}
                        </div>
                      </div>
                    ))
                  )}
                </div>

                {preview.excluded_students.length > 0 ? (
                  <div className="rounded-md border border-slate-200 bg-white p-2.5 text-xs">
                    <div className="font-medium text-slate-600">
                      已排除学生（{String(preview.excluded_students.length)} 人，不计入应交名单）
                    </div>
                    <ul className="mt-1 space-y-0.5 text-[11px] text-slate-500">
                      {preview.excluded_students.map((ex) => (
                        <li key={ex.student_key}>
                          <span className="font-medium text-slate-700">{ex.student_name}</span>：{ex.exclude_reason}
                        </li>
                      ))}
                    </ul>
                  </div>
                ) : null}

                <DialogFooter className="flex flex-wrap items-center justify-between gap-2">
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    disabled={previewing || confirming}
                    onClick={handlePreview}
                  >
                    <RefreshCw className="mr-1 h-3.5 w-3.5" />
                    重新预览
                  </Button>
                  <div className="flex gap-2">
                    <Button
                      type="button"
                      variant="outline"
                      disabled={confirming}
                      onClick={() => handleOpenChange(false)}
                    >
                      取消
                    </Button>
                    <Button
                      type="button"
                      disabled={!isPreviewMatched || !preview.can_confirm || confirming || previewing}
                      onClick={handleConfirm}
                      data-testid="correction-confirm-btn"
                    >
                      {confirming ? <Loader2 className="mr-1 h-4 w-4 animate-spin" /> : null}
                      确认创建唯一订正批次
                    </Button>
                  </div>
                </DialogFooter>
              </div>
            )}
          </div>
        )}
      </DialogContent>
    </Dialog>
  )
}
