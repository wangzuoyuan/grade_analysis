'use client'

/**
 * 考后按需关联作业与知识点侧栏（E3 / #26）。
 *
 * - 窗口默认「上次同科考后~本场考前」，支持切换「全学期」与「自选日期」；
 * - 截止日期未知的作业单独分区展示，明确排除本场考后订正；
 * - 未启用 AI 仍可全程手工关联标准知识点（支持综合作业多考点与往期试卷复用）；
 * - 仅教师主动点击才可预览脱敏载荷并发起 AI 批量建议（绝不发送姓名、学号、成绩、收交明细和评价）；
 * - 支持确认、修改、忽略、撤销及按本场试卷排除/恢复复用；
 * - 按题看批次（同专题去重，未确认不计入）；按学生只看实际应交和客观提交状态，附非推断声明。
 * - 不新增分类或自动待办。
 */

import { useEffect, useMemo, useState } from 'react'
import {
  AlertCircle,
  Ban,
  BookOpen,
  Check,
  CheckCircle2,
  Edit3,
  Eye,
  Link2,
  Loader2,
  RotateCcw,
  ShieldCheck,
  Sparkles,
  User,
  X,
} from 'lucide-react'

import { apiErrorMessage } from '@/components/link/error-text'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from '@/components/ui/sheet'
import {
  confirmHomeworkKpLink,
  fetchHomeworkKpWorkspace,
  fetchQuestionRelatedBatches,
  fetchStudentHomeworkStatus,
  ignoreHomeworkKpLink,
  previewAiHomeworkLinks,
  reusePaperHints,
  runAiHomeworkLinkSuggest,
  saveManualHomeworkLinks,
  setPaperHomeworkExclusion,
  undoHomeworkKpLink,
  updateHomeworkKpLink,
  type AiPreviewResponse,
  type AiSuggestResponse,
  type CatalogKpOption,
  type HomeworkBatchEntry,
  type HomeworkKpLinkItem,
  type HomeworkKpWorkspaceResponse,
  type QuestionRelatedBatchesResponse,
  type StudentHomeworkStatusResponse,
  type WindowMode,
} from '@/lib/homework-kp-link-api'

type DrawerTab = 'manage' | 'question' | 'student'

export interface HomeworkKpLinkDrawerProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  paperVersionId: number
  academicYearId?: number | null
  teachingClassId?: number | null
  subject?: string | null
  initialTab?: DrawerTab
  initialScoringItemId?: number | null
  initialStudentId?: number | null
  studentOptions?: Array<{ identity_id: number; student_name: string; class_label: string }>
}

function formatRate(rate: number | null, unavailable: boolean): string {
  if (unavailable || rate == null) return '暂无'
  return `${(rate * 100).toFixed(1)}%`
}

function kpOptionLabel(kp: {
  kp_code: string
  canonical_name: string
  domain: string | null
  disambiguation_note: string | null
}): string {
  const meta = [kp.domain, kp.disambiguation_note].filter(Boolean).join(' · ')
  return meta ? `${kp.kp_code} · ${kp.canonical_name}（${meta}）` : `${kp.kp_code} · ${kp.canonical_name}`
}

function stateBadgeInfo(lk: HomeworkKpLinkItem): { label: string; className: string } {
  if (lk.confirm_state === 'confirmed' && lk.excluded_for_this_paper) {
    return { label: '本场已排除', className: 'border-slate-300 bg-slate-100 text-slate-600' }
  }
  switch (lk.confirm_state) {
    case 'confirmed':
      return {
        label: lk.reused_from_earlier_exam ? '已确认（复用）' : '已确认',
        className: 'border-emerald-200 bg-emerald-50 text-emerald-700',
      }
    case 'suggested':
      return { label: '待确认·不计入', className: 'border-amber-200 bg-amber-50 text-amber-800' }
    case 'ignored':
      return { label: '已忽略·不计入', className: 'border-slate-200 bg-slate-50 text-slate-500' }
    case 'revoked':
      return { label: '已撤销·不计入', className: 'border-rose-200 bg-rose-50 text-rose-700' }
  }
}

function sourceLabel(source: HomeworkKpLinkItem['source']): string {
  if (source === 'ai') return 'AI 建议'
  if (source === 'paper_reuse') return '原卷复用'
  return '教师手工'
}

export function HomeworkKpLinkDrawer({
  open,
  onOpenChange,
  paperVersionId,
  academicYearId,
  teachingClassId,
  subject,
  initialTab = 'manage',
  initialScoringItemId = null,
  initialStudentId = null,
  studentOptions = [],
}: HomeworkKpLinkDrawerProps) {
  const [activeTab, setActiveTab] = useState<DrawerTab>(initialTab)
  const [windowMode, setWindowMode] = useState<WindowMode>('since_last_exam')
  const [customStart, setCustomStart] = useState('')
  const [customEnd, setCustomEnd] = useState('')
  const [appliedCustom, setAppliedCustom] = useState<{ start: string; end: string } | null>(null)

  const [workspace, setWorkspace] = useState<HomeworkKpWorkspaceResponse | null>(null)
  const [loading, setLoading] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [nonce, setNonce] = useState(0)

  // 手工关联表单
  const [manualAssignmentId, setManualAssignmentId] = useState<number | null>(null)
  const [manualKpIds, setManualKpIds] = useState<number[]>([])
  const [manualReason, setManualReason] = useState('')

  // AI 批量建议
  const [selectedBatchIds, setSelectedBatchIds] = useState<number[]>([])
  const [materials, setMaterials] = useState<Record<string, string>>({})
  const [aiPreview, setAiPreview] = useState<AiPreviewResponse | null>(null)
  const [aiResult, setAiResult] = useState<AiSuggestResponse | null>(null)

  // 修改单条关联
  const [editingLink, setEditingLink] = useState<HomeworkKpLinkItem | null>(null)
  const [editKpId, setEditKpId] = useState<string>('')
  const [editReason, setEditReason] = useState('')
  const [editEvidence, setEditEvidence] = useState('')

  // 按题看批次
  const [selectedQuestionId, setSelectedQuestionId] = useState<number | null>(initialScoringItemId)
  const [questionRes, setQuestionRes] = useState<QuestionRelatedBatchesResponse | null>(null)
  const [loadingQuestion, setLoadingQuestion] = useState(false)

  // 按学生看应交与提交状态
  const [selectedStudentId, setSelectedStudentId] = useState<number | null>(initialStudentId)
  const [studentRes, setStudentRes] = useState<StudentHomeworkStatusResponse | null>(null)
  const [loadingStudent, setLoadingStudent] = useState(false)

  useEffect(() => {
    if (!open) return
    setActiveTab(initialTab)
    if (initialScoringItemId != null) setSelectedQuestionId(initialScoringItemId)
    if (initialStudentId != null) setSelectedStudentId(initialStudentId)
    setSelectedBatchIds([])
    setAiPreview(null)
    setAiResult(null)
    setError(null)
    setNotice(null)
  }, [open, initialTab, initialScoringItemId, initialStudentId, paperVersionId, teachingClassId])

  useEffect(() => {
    if (!open) return
    if (windowMode === 'custom' && (!appliedCustom?.start || !appliedCustom?.end)) return
    let active = true
    setLoading(true)
    setError(null)
    setAiPreview(null)
    setAiResult(null)
    fetchHomeworkKpWorkspace({
      paperVersionId,
      academicYearId,
      teachingClassId,
      subject,
      windowMode,
      startDate: windowMode === 'custom' ? appliedCustom?.start : undefined,
      endDate: windowMode === 'custom' ? appliedCustom?.end : undefined,
    })
      .then((res) => {
        if (!active) return
        setWorkspace(res)
        // 兜底：与新窗口可见批次集合取交集，防止任何隐藏批次留在待发送列表中
        const visibleIds = new Set([
          ...res.candidate_batches.map((b) => b.assignment_id),
          ...res.unknown_due_batches.map((b) => b.assignment_id),
        ])
        setSelectedBatchIds((prev) => prev.filter((id) => visibleIds.has(id)))
        if (!customStart) setCustomStart(res.window.start_date)
        if (!customEnd) setCustomEnd(res.window.end_date)
        if (selectedQuestionId == null && res.paper_questions.length > 0) {
          setSelectedQuestionId(res.paper_questions[0].scoring_item_id)
        }
        if (selectedStudentId == null && studentOptions.length > 0) {
          setSelectedStudentId(studentOptions[0].identity_id)
        }
      })
      .catch((err) => {
        if (active) setError(apiErrorMessage(err))
      })
      .finally(() => {
        if (active) setLoading(false)
      })
    return () => {
      active = false
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, paperVersionId, academicYearId, teachingClassId, subject, windowMode, appliedCustom, nonce])

  useEffect(() => {
    if (!open || activeTab !== 'question' || selectedQuestionId == null) return
    if (windowMode === 'custom' && (!appliedCustom?.start || !appliedCustom?.end)) return
    let active = true
    setLoadingQuestion(true)
    fetchQuestionRelatedBatches({
      paperVersionId,
      scoringItemId: selectedQuestionId,
      academicYearId,
      teachingClassId,
      subject,
      windowMode,
      startDate: windowMode === 'custom' ? appliedCustom?.start : undefined,
      endDate: windowMode === 'custom' ? appliedCustom?.end : undefined,
    })
      .then((res) => {
        if (active) setQuestionRes(res)
      })
      .catch((err) => {
        if (active) {
          setQuestionRes(null)
          setError(apiErrorMessage(err))
        }
      })
      .finally(() => {
        if (active) setLoadingQuestion(false)
      })
    return () => {
      active = false
    }
  }, [open, activeTab, selectedQuestionId, paperVersionId, academicYearId, teachingClassId, subject, windowMode, appliedCustom, nonce])

  useEffect(() => {
    if (!open || activeTab !== 'student' || selectedStudentId == null) return
    if (windowMode === 'custom' && (!appliedCustom?.start || !appliedCustom?.end)) return
    let active = true
    setLoadingStudent(true)
    fetchStudentHomeworkStatus({
      paperVersionId,
      identityId: selectedStudentId,
      academicYearId,
      teachingClassId,
      subject,
      windowMode,
      startDate: windowMode === 'custom' ? appliedCustom?.start : undefined,
      endDate: windowMode === 'custom' ? appliedCustom?.end : undefined,
    })
      .then((res) => {
        if (active) setStudentRes(res)
      })
      .catch((err) => {
        if (active) {
          setStudentRes(null)
          setError(apiErrorMessage(err))
        }
      })
      .finally(() => {
        if (active) setLoadingStudent(false)
      })
    return () => {
      active = false
    }
  }, [open, activeTab, selectedStudentId, paperVersionId, academicYearId, teachingClassId, subject, windowMode, appliedCustom, nonce])

  const kpOptions: CatalogKpOption[] = useMemo(() => {
    return workspace?.catalog ?? []
  }, [workspace])

  function toggleBatchSelected(aid: number) {
    setSelectedBatchIds((prev) =>
      prev.includes(aid) ? prev.filter((id) => id !== aid) : [...prev, aid],
    )
    setAiPreview(null)
  }

  function toggleManualKp(kid: number) {
    setManualKpIds((prev) =>
      prev.includes(kid) ? prev.filter((id) => id !== kid) : [...prev, kid],
    )
  }

  async function handleSaveManual(assignmentId: number) {
    if (manualKpIds.length === 0) {
      setError('请至少选择一个标准知识点。')
      return
    }
    setBusy(true)
    setError(null)
    setNotice(null)
    try {
      const res = await saveManualHomeworkLinks({
        paperVersionId,
        assignmentId,
        kpIds: manualKpIds,
        reason: manualReason || '教师手工关联',
        academicYearId,
        teachingClassId,
        subject,
      })
      setNotice(`已确认关联 ${String(res.saved_links.length)} 个标准知识点。`)
      setManualAssignmentId(null)
      setManualKpIds([])
      setManualReason('')
      setNonce((n) => n + 1)
    } catch (err) {
      setError(apiErrorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  async function handleReuseHint(assignmentId: number) {
    setBusy(true)
    setError(null)
    setNotice(null)
    try {
      const res = await reusePaperHints({
        paperVersionId,
        assignmentId,
        academicYearId,
        teachingClassId,
        subject,
      })
      setNotice(`已直接复用往期试卷的 ${String(res.saved_links.length)} 个已确认考点（零模型调用）。`)
      setNonce((n) => n + 1)
    } catch (err) {
      setError(apiErrorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  async function handleAiPreview() {
    if (selectedBatchIds.length === 0) {
      setError('请先勾选至少一个待推荐的考前作业批次。')
      return
    }
    setBusy(true)
    setError(null)
    setNotice(null)
    try {
      const matPayload: Record<string, string> = {}
      for (const aid of selectedBatchIds) {
        if (materials[String(aid)]?.trim()) {
          matPayload[String(aid)] = materials[String(aid)].trim()
        }
      }
      const res = await previewAiHomeworkLinks({
        paperVersionId,
        assignmentIds: selectedBatchIds,
        materialsByAssignment: matPayload,
        academicYearId,
        teachingClassId,
        subject,
        windowMode,
        startDate: windowMode === 'custom' ? appliedCustom?.start : undefined,
        endDate: windowMode === 'custom' ? appliedCustom?.end : undefined,
      })
      setAiPreview(res)
      setAiResult(null)
    } catch (err) {
      setError(apiErrorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  async function handleRunAiSuggest() {
    if (selectedBatchIds.length === 0 || aiPreview?.blocked) {
      setError(aiPreview?.blocked ? '检测到疑似学生成绩、收交明细或评价，请先删改后再发起推荐。' : '请先勾选至少一个待推荐的考前作业批次。')
      return
    }
    setBusy(true)
    setError(null)
    setNotice(null)
    try {
      const matPayload: Record<string, string> = {}
      for (const aid of selectedBatchIds) {
        if (materials[String(aid)]?.trim()) {
          matPayload[String(aid)] = materials[String(aid)].trim()
        }
      }
      const res = await runAiHomeworkLinkSuggest({
        paperVersionId,
        assignmentIds: selectedBatchIds,
        materialsByAssignment: matPayload,
        academicYearId,
        teachingClassId,
        subject,
        windowMode,
        startDate: windowMode === 'custom' ? appliedCustom?.start : undefined,
        endDate: windowMode === 'custom' ? appliedCustom?.end : undefined,
      })
      setAiResult(res)
      setNotice(
        res.model_called
          ? `已完成一次按批次推荐：新增/更新 ${String(res.suggested_created)} 条待确认建议，拦截 ${String(res.rejected_matches.length)} 条无效建议，无匹配 ${String(res.no_match_batches.length)} 批。请人工确认后方可计入。`
          : '选中批次均仅含页码且无补充材料，已跳过模型调用且不强行匹配。',
      )
      setNonce((n) => n + 1)
    } catch (err) {
      setError(apiErrorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  async function handleLinkAction(
    linkId: number,
    action: 'confirm' | 'ignore' | 'undo',
  ) {
    setBusy(true)
    setError(null)
    setNotice(null)
    try {
      if (action === 'confirm') {
        await confirmHomeworkKpLink({ linkId, paperVersionId, academicYearId, subject })
        setNotice('已确认该关联。')
      } else if (action === 'ignore') {
        await ignoreHomeworkKpLink({ linkId, paperVersionId, academicYearId, subject })
        setNotice('已忽略该建议（不计入，可随时撤销）。')
      } else {
        await undoHomeworkKpLink({ linkId, paperVersionId, academicYearId, subject })
        setNotice('已撤销上次状态变更。')
      }
      setNonce((n) => n + 1)
    } catch (err) {
      setError(apiErrorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  async function handleSaveEdit() {
    if (!editingLink) return
    setBusy(true)
    setError(null)
    try {
      await updateHomeworkKpLink({
        linkId: editingLink.link_id,
        paperVersionId,
        kpId: editKpId ? Number(editKpId) : undefined,
        evidenceExcerpt: editEvidence,
        reason: editReason,
        confirmImmediately: true,
        academicYearId,
        subject,
      })
      setEditingLink(null)
      setNotice('已修改并确认关联。')
      setNonce((n) => n + 1)
    } catch (err) {
      setError(apiErrorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  async function handleToggleExclude(lk: HomeworkKpLinkItem) {
    setBusy(true)
    setError(null)
    try {
      await setPaperHomeworkExclusion({
        paperVersionId,
        assignmentId: lk.assignment_id,
        kpId: lk.kp_id,
        excluded: !lk.excluded_for_this_paper,
        reason: !lk.excluded_for_this_paper ? '教师在本场考试排除复用' : undefined,
        academicYearId,
        teachingClassId,
        subject,
      })
      setNotice(!lk.excluded_for_this_paper ? '已在本场排除该关联（不影响历史考试）。' : '已恢复本场复用。')
      setNonce((n) => n + 1)
    } catch (err) {
      setError(apiErrorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  function renderBatchCard(batch: HomeworkBatchEntry) {
    const selected = selectedBatchIds.includes(batch.assignment_id)
    const manualOpen = manualAssignmentId === batch.assignment_id
    const stats = batch.submission_stats
    return (
      <div
        key={batch.assignment_id}
        data-testid={`hw-batch-card-${String(batch.assignment_id)}`}
        className="rounded-md border border-slate-200 bg-white p-3 text-xs"
      >
        <div className="flex flex-wrap items-start justify-between gap-2">
          <label className="flex min-w-0 cursor-pointer items-start gap-2">
            <input
              type="checkbox"
              checked={selected}
              onChange={() => toggleBatchSelected(batch.assignment_id)}
              className="mt-0.5"
            />
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="font-medium text-slate-900">
                  {batch.content || '（无内容批次）'}
                </span>
                <Badge variant="outline" className="text-[10px] font-normal">
                  批次 #{String(batch.assignment_id)}
                </Badge>
                {batch.due_unknown ? (
                  <Badge variant="warning" className="text-[10px]">
                    截止日期未知
                  </Badge>
                ) : null}
                {batch.bare_page_reference ? (
                  <Badge variant="secondary" className="text-[10px]">
                    仅含页码·建议补材料
                  </Badge>
                ) : null}
              </div>
              <div className="mt-0.5 flex flex-wrap gap-x-3 text-[11px] text-slate-500">
                <span>布置：{batch.assigned_date}</span>
                <span>截止：{batch.due_date ?? '未知'}</span>
                <span>
                  收交：{String(stats.submitted)}/{String(stats.expected_count)}
                  （缺 {String(stats.missing)} / 请假 {String(stats.excused)} · {formatRate(stats.submission_rate, stats.rate_unavailable)}）
                </span>
              </div>
            </div>
          </label>
          <div className="flex flex-wrap items-center gap-1.5">
            {batch.paper_reuse_hint && batch.paper_reuse_hint.confirmed_kps.length > 0 ? (
              <Button
                size="sm"
                variant="outline"
                className="h-6 px-2 text-[11px]"
                disabled={busy}
                onClick={() => handleReuseHint(batch.assignment_id)}
                data-testid={`reuse-hint-btn-${String(batch.assignment_id)}`}
              >
                <Link2 className="mr-1 h-3 w-3" />
                复用原卷考点
              </Button>
            ) : null}
            <Button
              size="sm"
              variant="outline"
              className="h-6 px-2 text-[11px]"
              onClick={() => {
                if (manualOpen) {
                  setManualAssignmentId(null)
                } else {
                  setManualAssignmentId(batch.assignment_id)
                  setManualKpIds([])
                  setManualReason('')
                }
              }}
              data-testid={`manual-link-btn-${String(batch.assignment_id)}`}
            >
              手工关联
            </Button>
          </div>
        </div>

        {/* 关联往期试卷提示 */}
        {batch.paper_reuse_hint ? (
          <div className="mt-2 rounded bg-sky-50/70 px-2.5 py-1.5 text-[11px] text-sky-800">
            已关联往期试卷：{batch.paper_reuse_hint.exam_name}
            {batch.paper_reuse_hint.confirmed_kps.length > 0
              ? `（含 ${String(batch.paper_reuse_hint.confirmed_kps.length)} 个已确认考点：${batch.paper_reuse_hint.confirmed_kps.map((k) => `${k.kp_code} ${k.canonical_name}`).join('、')}）`
              : '（该卷暂未确认考点）'}
          </div>
        ) : null}

        {/* 可选补充脱敏材料（仅选中推荐时展开） */}
        {selected ? (
          <div className="mt-2">
            <textarea
              rows={2}
              placeholder="可选：粘贴本批练习的脱敏题干/目录材料（严禁粘贴学生姓名、成绩或评价）…"
              value={materials[String(batch.assignment_id)] ?? ''}
              onChange={(e) => {
                const v = e.target.value
                setMaterials((prev) => ({ ...prev, [String(batch.assignment_id)]: v }))
                setAiPreview(null)
              }}
              className="w-full rounded border border-slate-200 bg-slate-50 px-2 py-1 text-[11px]"
            />
          </div>
        ) : null}

        {/* 手工选择标准考点表单 */}
        {manualOpen ? (
          <div className="mt-2 space-y-2 rounded border border-slate-200 bg-slate-50 p-2.5">
            <div className="text-[11px] font-medium text-slate-700">
              选择标准知识点（可多选，支持综合作业多考点）：
            </div>
            {kpOptions.length === 0 ? (
              <div className="text-[11px] text-slate-500">
                当前学科暂无启用的标准知识点目录，请先前往「知识点追踪」建立目录。
              </div>
            ) : (
              <div className="max-h-36 space-y-1 overflow-y-auto rounded border border-slate-200 bg-white p-2">
                {kpOptions.map((kp) => (
                  <label key={kp.id} className="flex cursor-pointer items-center gap-1.5 text-[11px]">
                    <input
                      type="checkbox"
                      checked={manualKpIds.includes(kp.id)}
                      onChange={() => toggleManualKp(kp.id)}
                    />
                    <span>{kpOptionLabel(kp)}</span>
                  </label>
                ))}
              </div>
            )}
            <input
              type="text"
              placeholder="关联说明（可选）"
              value={manualReason}
              onChange={(e) => setManualReason(e.target.value)}
              className="w-full rounded border border-slate-200 bg-white px-2 py-1 text-[11px]"
            />
            <div className="flex justify-end gap-1.5">
              <Button size="sm" variant="ghost" className="h-6 px-2 text-[11px]" onClick={() => setManualAssignmentId(null)}>
                取消
              </Button>
              <Button
                size="sm"
                className="h-6 px-2 text-[11px]"
                disabled={busy || manualKpIds.length === 0}
                onClick={() => handleSaveManual(batch.assignment_id)}
              >
                确认保存
              </Button>
            </div>
          </div>
        ) : null}

        {/* 已有关联列表 */}
        {batch.links.length > 0 ? (
          <div className="mt-2.5 space-y-1.5 border-t border-slate-100 pt-2">
            {batch.links.map((lk) => {
              const sb = stateBadgeInfo(lk)
              return (
                <div
                  key={lk.link_id}
                  data-testid={`hw-link-row-${String(lk.link_id)}`}
                  className="rounded border border-slate-100 bg-slate-50/70 px-2.5 py-2"
                >
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <div className="min-w-0 space-y-0.5">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="font-medium text-slate-900">
                          {kpOptionLabel({
                            kp_code: lk.kp_code,
                            canonical_name: lk.canonical_name,
                            domain: lk.domain,
                            disambiguation_note: lk.disambiguation_note,
                          })}
                        </span>
                        <span className={`inline-flex rounded-full border px-1.5 py-0.5 text-[10px] ${sb.className}`}>
                          {sb.label}
                        </span>
                        <Badge variant="outline" className="text-[10px] font-normal">
                          {sourceLabel(lk.source)}
                        </Badge>
                      </div>
                      {lk.evidence_excerpt ? (
                        <div className="text-[11px] text-slate-600">依据原文：{lk.evidence_excerpt}</div>
                      ) : null}
                      {lk.matched_questions.length > 0 ? (
                        <div className="text-[11px] text-slate-600">
                          对应考题：{lk.matched_questions.join('、')}
                        </div>
                      ) : null}
                      {lk.reason ? (
                        <div className="text-[11px] text-slate-500">理由：{lk.reason}</div>
                      ) : null}
                    </div>
                    <div className="flex flex-wrap items-center gap-1">
                      {lk.confirm_state === 'suggested' ? (
                        <>
                          <Button
                            size="sm"
                            variant="default"
                            className="h-6 px-2 text-[10px]"
                            disabled={busy}
                            onClick={() => handleLinkAction(lk.link_id, 'confirm')}
                          >
                            <Check className="mr-0.5 h-3 w-3" />
                            确认
                          </Button>
                          <Button
                            size="sm"
                            variant="outline"
                            className="h-6 px-2 text-[10px]"
                            disabled={busy}
                            onClick={() => handleLinkAction(lk.link_id, 'ignore')}
                          >
                            忽略
                          </Button>
                        </>
                      ) : null}
                      <Button
                        size="sm"
                        variant="outline"
                        className="h-6 px-2 text-[10px]"
                        disabled={busy}
                        onClick={() => {
                          setEditingLink(lk)
                          setEditKpId(String(lk.kp_id))
                          setEditEvidence(lk.evidence_excerpt ?? '')
                          setEditReason(lk.reason ?? '')
                        }}
                      >
                        <Edit3 className="mr-0.5 h-3 w-3" />
                        修改
                      </Button>
                      {lk.confirm_state === 'confirmed' ? (
                        <Button
                          size="sm"
                          variant="outline"
                          className="h-6 px-2 text-[10px]"
                          disabled={busy}
                          onClick={() => handleToggleExclude(lk)}
                        >
                          <Ban className="mr-0.5 h-3 w-3" />
                          {lk.excluded_for_this_paper ? '恢复复用' : '本场排除'}
                        </Button>
                      ) : null}
                      <Button
                        size="sm"
                        variant="ghost"
                        className="h-6 px-2 text-[10px] text-slate-600"
                        disabled={busy}
                        onClick={() => handleLinkAction(lk.link_id, 'undo')}
                      >
                        <RotateCcw className="mr-0.5 h-3 w-3" />
                        撤销
                      </Button>
                    </div>
                  </div>
                </div>
              )
            })}
          </div>
        ) : null}
      </div>
    )
  }

  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent
        side="right"
        className="flex w-full flex-col overflow-hidden p-0 sm:max-w-3xl"
        data-slot="homework-kp-link-drawer"
      >
        <SheetHeader className="border-b border-slate-200 px-6 py-4 pr-12 text-left">
          <SheetTitle className="flex items-center gap-2 text-base font-semibold text-slate-900">
            <BookOpen className="h-4 w-4 text-sky-700" />
            <span>考前作业与知识点关联</span>
            {workspace ? (
              <Badge variant="outline" className="text-[11px] font-normal">
                {workspace.paper_version.exam_name} · {workspace.paper_version.subject}
              </Badge>
            ) : null}
          </SheetTitle>
          <SheetDescription className="text-xs text-slate-500">
            平时仅记作业内容，考后按需查找关联。未启用 AI 可手工关联，未关联不影响提交统计。
          </SheetDescription>
        </SheetHeader>

        {/* 窗口控制栏 */}
        <div className="space-y-2 border-b border-slate-200 bg-slate-50 px-6 py-3 text-xs">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="font-medium text-slate-700">时间窗口：</span>
            {([
              ['since_last_exam', '上次同科考后~本场考前'],
              ['semester', '全学期'],
              ['custom', '自选日期'],
            ] as Array<[WindowMode, string]>).map(([m, label]) => (
              <button
                key={m}
                type="button"
                onClick={() => {
                  setWindowMode(m)
                  setSelectedBatchIds([])
                  setAiPreview(null)
                  setAiResult(null)
                }}
                data-testid={`window-mode-${m}`}
                className={`rounded-full border px-2.5 py-0.5 text-[11px] transition ${
                  windowMode === m
                    ? 'border-slate-900 bg-slate-900 text-white'
                    : 'border-slate-200 bg-white text-slate-600 hover:bg-slate-100'
                }`}
              >
                {label}
              </button>
            ))}
            {workspace ? (
              <span className="ml-auto tabular-nums text-[11px] text-slate-500">
                {workspace.window.start_date} ~ {workspace.window.end_date}
              </span>
            ) : null}
          </div>

          {windowMode === 'custom' ? (
            <div className="flex flex-wrap items-center gap-2">
              <input
                type="date"
                aria-label="自定义开始日期"
                value={customStart}
                onChange={(e) => setCustomStart(e.target.value)}
                className="rounded border border-slate-200 bg-white px-2 py-1 text-[11px]"
              />
              <span>至</span>
              <input
                type="date"
                aria-label="自定义结束日期"
                value={customEnd}
                onChange={(e) => setCustomEnd(e.target.value)}
                className="rounded border border-slate-200 bg-white px-2 py-1 text-[11px]"
              />
              <Button
                size="sm"
                variant="outline"
                className="h-6 px-2 text-[11px]"
                onClick={() => {
                  if (customStart && customEnd) {
                    setSelectedBatchIds([])
                    setAiPreview(null)
                    setAiResult(null)
                    setAppliedCustom({ start: customStart, end: customEnd })
                  }
                }}
              >
                应用窗口
              </Button>
            </div>
          ) : null}

          {workspace?.window.fallback_reason ? (
            <div className="text-[11px] text-amber-700">{workspace.window.fallback_reason}</div>
          ) : null}
          {workspace && workspace.excluded_corrections.length > 0 ? (
            <div className="text-[11px] text-slate-500">
              已自动排除 {String(workspace.excluded_corrections.length)} 个本场考后订正批次（不混入考前练习）。
            </div>
          ) : null}

          {/* 标签切换 */}
          <div className="flex items-center gap-1.5 pt-1">
            <button
              type="button"
              onClick={() => setActiveTab('manage')}
              className={`rounded-md px-2.5 py-1 text-[11px] font-medium ${
                activeTab === 'manage' ? 'bg-slate-900 text-white' : 'text-slate-600 hover:bg-slate-200/60'
              }`}
            >
              关联管理（手工 / AI 建议）
            </button>
            <button
              type="button"
              onClick={() => setActiveTab('question')}
              className={`rounded-md px-2.5 py-1 text-[11px] font-medium ${
                activeTab === 'question' ? 'bg-slate-900 text-white' : 'text-slate-600 hover:bg-slate-200/60'
              }`}
            >
              按题看批次
            </button>
            <button
              type="button"
              onClick={() => setActiveTab('student')}
              className={`inline-flex items-center gap-1 rounded-md px-2.5 py-1 text-[11px] font-medium ${
                activeTab === 'student' ? 'bg-slate-900 text-white' : 'text-slate-600 hover:bg-slate-200/60'
              }`}
            >
              <User className="h-3 w-3" />
              按学生看提交状态
            </button>
          </div>
        </div>

        {/* 主内容区 */}
        <div className="flex-1 space-y-4 overflow-y-auto px-6 py-4 text-xs">
          {error ? (
            <div className="flex items-center gap-2 rounded-md border border-rose-200 bg-rose-50 px-3 py-2 text-rose-700">
              <AlertCircle className="h-4 w-4 shrink-0" />
              <span>{error}</span>
            </div>
          ) : null}
          {notice ? (
            <div className="flex items-center gap-2 rounded-md border border-emerald-200 bg-emerald-50 px-3 py-2 text-emerald-700">
              <CheckCircle2 className="h-4 w-4 shrink-0" />
              <span>{notice}</span>
            </div>
          ) : null}

          {loading && !workspace ? (
            <div className="flex items-center justify-center gap-2 py-12 text-slate-500">
              <Loader2 className="h-4 w-4 animate-spin" />
              正在加载考前作业与知识点目录…
            </div>
          ) : null}

          {/* ── 标签 1：关联管理 ── */}
          {activeTab === 'manage' && workspace ? (
            <div className="space-y-4">
              {/* AI 批量建议条（仅教师主动点击） */}
              <div className="rounded-md border border-slate-200 bg-slate-50/80 p-3 space-y-2.5">
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div className="space-y-0.5">
                    <div className="flex items-center gap-1.5 font-medium text-slate-800">
                      <Sparkles className="h-3.5 w-3.5 text-sky-600" />
                      <span>AI 按批次推荐（可选，仅主动点击触发）</span>
                      <Badge variant={workspace.ai_readiness.configured ? 'outline' : 'secondary'} className="text-[10px]">
                        {workspace.ai_readiness.configured ? '已配置' : '未启用 AI'}
                      </Badge>
                    </div>
                    <div className="text-[11px] text-slate-500">{workspace.ai_readiness.detail}</div>
                  </div>
                  <div className="flex flex-wrap items-center gap-1.5">
                    <Button
                      size="sm"
                      variant="outline"
                      className="h-7 px-2.5 text-[11px]"
                      disabled={busy || loading || selectedBatchIds.length === 0}
                      onClick={handleAiPreview}
                      data-testid="ai-preview-btn"
                    >
                      <Eye className="mr-1 h-3 w-3" />
                      预览脱敏载荷 ({String(selectedBatchIds.length)})
                    </Button>
                    <Button
                      size="sm"
                      className="h-7 px-2.5 text-[11px]"
                      disabled={
                        busy ||
                        loading ||
                        selectedBatchIds.length === 0 ||
                        !workspace.ai_readiness.configured ||
                        Boolean(aiPreview?.blocked)
                      }
                      onClick={handleRunAiSuggest}
                      data-testid="ai-suggest-btn"
                    >
                      <Sparkles className="mr-1 h-3 w-3" />
                      发起 AI 批量建议
                    </Button>
                  </div>
                </div>

                <div className="flex items-center gap-1.5 text-[11px] text-slate-600">
                  <ShieldCheck className="h-3.5 w-3.5 text-emerald-600 shrink-0" />
                  <span>严禁发送学生姓名、学号、成绩、收交明细和评价；仅从本学科标准目录选取。</span>
                </div>

                {!workspace.has_confirmed_kps ? (
                  <div className="rounded border border-amber-200 bg-amber-50 px-2.5 py-1.5 text-[11px] text-amber-800">
                    本场试卷暂未确认专题考点；若已建立学科标准知识点目录，可手工关联或基于学科目录发起建议。
                  </div>
                ) : null}

                {/* 脱敏载荷预览区 */}
                {aiPreview ? (
                  <div
                    className="space-y-2 rounded border border-sky-200 bg-white p-2.5"
                    data-testid="ai-preview-box"
                  >
                    <div className="flex items-center justify-between">
                      <span className="font-medium text-sky-900">
                        脱敏载荷预览（摘要 {aiPreview.payload_digest} · {String(aiPreview.batch_count)} 批 · {String(aiPreview.candidate_kp_count)} 个候选考点）
                      </span>
                      <button
                        type="button"
                        className="text-slate-400 hover:text-slate-700"
                        onClick={() => setAiPreview(null)}
                      >
                        <X className="h-3.5 w-3.5" />
                      </button>
                    </div>
                    {aiPreview.blocked && aiPreview.blocked_batches && aiPreview.blocked_batches.length > 0 ? (
                      <div
                        className="space-y-1 rounded border border-rose-200 bg-rose-50 px-2.5 py-2 text-[11px] text-rose-800"
                        data-testid="ai-preview-blocked"
                      >
                        <div className="font-medium">已阻断出站：检测到疑似学生成绩、收交明细或教师评价</div>
                        {aiPreview.blocked_batches.map((b, idx) => (
                          <div key={idx}>{b.message}</div>
                        ))}
                      </div>
                    ) : null}
                    {aiPreview.deid_warnings.length > 0 ? (
                      <div className="rounded bg-amber-50 px-2 py-1 text-[11px] text-amber-800">
                        {aiPreview.deid_warnings.join('；')}
                      </div>
                    ) : null}
                    <pre className="max-h-48 overflow-auto rounded bg-slate-900 p-2 text-[10px] text-slate-100">
                      {JSON.stringify(aiPreview.outbound_payload, null, 2)}
                    </pre>
                  </div>
                ) : null}

                {/* 拦截与无匹配反馈 */}
                {aiResult && (aiResult.rejected_matches.length > 0 || aiResult.no_match_batches.length > 0) ? (
                  <div className="space-y-1 rounded border border-slate-200 bg-white p-2 text-[11px] text-slate-600">
                    {aiResult.rejected_matches.map((rm, idx) => (
                      <div key={idx} className="text-rose-700">
                        已拦截批次 #{String(rm.assignment_id)} → {String(rm.kp_code ?? rm.kp_id ?? '未知')}：{rm.reason}
                      </div>
                    ))}
                    {aiResult.no_match_batches.map((nm) => (
                      <div key={nm.assignment_id}>
                        批次 #{String(nm.assignment_id)} 无匹配：{nm.reason}
                      </div>
                    ))}
                  </div>
                ) : null}
              </div>

              {/* 编辑单条关联弹窗区 */}
              {editingLink ? (
                <div className="space-y-2 rounded-md border border-sky-300 bg-sky-50/50 p-3">
                  <div className="flex items-center justify-between font-medium text-slate-800">
                    <span>修改关联（批次 #{String(editingLink.assignment_id)}）</span>
                    <button type="button" onClick={() => setEditingLink(null)}>
                      <X className="h-3.5 w-3.5" />
                    </button>
                  </div>
                  <select
                    aria-label="修改目标标准知识点"
                    value={editKpId}
                    onChange={(e) => setEditKpId(e.target.value)}
                    className="w-full rounded border border-slate-200 bg-white pl-2 py-1 text-xs"
                  >
                    {kpOptions.map((kp) => (
                      <option key={kp.id} value={String(kp.id)}>
                        {kpOptionLabel(kp)}
                      </option>
                    ))}
                  </select>
                  <input
                    type="text"
                    placeholder="依据原文摘录"
                    value={editEvidence}
                    onChange={(e) => setEditEvidence(e.target.value)}
                    className="w-full rounded border border-slate-200 bg-white px-2 py-1 text-xs"
                  />
                  <input
                    type="text"
                    placeholder="关联理由"
                    value={editReason}
                    onChange={(e) => setEditReason(e.target.value)}
                    className="w-full rounded border border-slate-200 bg-white px-2 py-1 text-xs"
                  />
                  <div className="flex justify-end gap-1.5">
                    <Button size="sm" variant="ghost" className="h-6 px-2 text-[11px]" onClick={() => setEditingLink(null)}>
                      取消
                    </Button>
                    <Button size="sm" className="h-6 px-2 text-[11px]" disabled={busy} onClick={handleSaveEdit}>
                      保存并确认
                    </Button>
                  </div>
                </div>
              ) : null}

              {/* 窗口内有截止日期的候选批次 */}
              <div className="space-y-2">
                <div className="flex items-center justify-between">
                  <h3 className="font-semibold text-slate-800">
                    窗口内考前作业批次 ({String(workspace.candidate_batches.length)})
                  </h3>
                </div>
                {workspace.candidate_batches.length === 0 ? (
                  <div className="rounded-md border border-dashed border-slate-200 px-4 py-6 text-center text-slate-500">
                    当前时间窗口内暂无符合条件的考前作业批次，可切换「全学期」或「自选日期」。
                  </div>
                ) : (
                  <div className="space-y-2">
                    {workspace.candidate_batches.map((b) => renderBatchCard(b))}
                  </div>
                )}
              </div>

              {/* 截止日期未知独立分区 */}
              {workspace.unknown_due_batches.length > 0 ? (
                <div className="space-y-2 pt-2" data-testid="unknown-due-section">
                  <h3 className="flex items-center gap-1.5 font-semibold text-amber-800">
                    <span>截止日期未知（单独列出 · {String(workspace.unknown_due_batches.length)} 批）</span>
                  </h3>
                  <p className="text-[11px] text-slate-500">
                    以下批次未填写截止日期，不混入按截止日期筛选的窗口列表；可按需手工核实或关联。
                  </p>
                  <div className="space-y-2">
                    {workspace.unknown_due_batches.map((b) => renderBatchCard(b))}
                  </div>
                </div>
              ) : null}

              <div className="text-[11px] text-slate-400">{workspace.disclaimer}</div>
            </div>
          ) : null}

          {/* ── 标签 2：按题看批次 ── */}
          {activeTab === 'question' && workspace ? (
            <div className="space-y-3">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-medium text-slate-700">选择试题：</span>
                <select
                  aria-label="选择试题查看相关批次"
                  value={selectedQuestionId ?? ''}
                  onChange={(e) => setSelectedQuestionId(e.target.value ? Number(e.target.value) : null)}
                  className="min-w-[200px] rounded border border-slate-200 bg-white pl-2 py-1 text-xs"
                >
                  {workspace.paper_questions.map((q) => (
                    <option key={q.scoring_item_id} value={String(q.scoring_item_id)}>
                      {q.question_label} · {q.source_label}
                      {q.confirmed_kps.length > 0 ? `（${q.confirmed_kps.map((k) => k.canonical_name).join('/')}）` : '（未标考点）'}
                    </option>
                  ))}
                </select>
              </div>

              {loadingQuestion ? (
                <div className="flex items-center gap-2 py-6 text-slate-500">
                  <Loader2 className="h-4 w-4 animate-spin" />
                  正在查询本题关联批次…
                </div>
              ) : questionRes ? (
                <div className="space-y-2.5" data-testid="question-related-batches">
                  {!questionRes.has_confirmed_kp ? (
                    <div className="rounded-md border border-dashed border-amber-200 bg-amber-50 px-4 py-6 text-center text-amber-800">
                      本题尚无已确认的标准考点，无法按专题匹配考前练习。
                    </div>
                  ) : (
                    <>
                      <div className="text-[11px] text-slate-600">
                        已确认考点：
                        {questionRes.confirmed_kps.map((k) => `${k.kp_code} ${k.canonical_name}`).join('、')}
                        {questionRes.unconfirmed_skipped_count > 0
                          ? `（另有 ${String(questionRes.unconfirmed_skipped_count)} 条未确认/已忽略建议未计入）`
                          : ''}
                      </div>
                      {questionRes.batches.length === 0 ? (
                        <div className="rounded-md border border-dashed border-slate-200 px-4 py-6 text-center text-slate-500">
                          当前窗口内暂无已确认关联的考前练习批次（同专题已去重，未确认不计入）。
                        </div>
                      ) : (
                        questionRes.batches.map((b) => (
                          <div key={b.assignment_id} className="rounded-md border border-slate-200 bg-white p-3 space-y-1">
                            <div className="flex flex-wrap items-center justify-between gap-2">
                              <span className="font-medium text-slate-900">
                                {b.content || `批次 #${String(b.assignment_id)}`}
                              </span>
                              <span className="tabular-nums text-[11px] text-slate-500">
                                布置 {b.assigned_date} · 截止 {b.due_date ?? '未知'}
                              </span>
                            </div>
                            <div className="text-[11px] text-slate-600">
                              收交统计：{String(b.submission_stats.submitted)}/{String(b.submission_stats.expected_count)}
                              （缺 {String(b.submission_stats.missing)} / 请假 {String(b.submission_stats.excused)} · {formatRate(b.submission_stats.submission_rate, b.submission_stats.rate_unavailable)}）
                            </div>
                            <div className="flex flex-wrap gap-1">
                              {b.matched_kps.map((k) => (
                                <Badge key={k.kp_id} variant="outline" className="text-[10px]">
                                  {k.kp_code} {k.canonical_name}
                                </Badge>
                              ))}
                            </div>
                          </div>
                        ))
                      )}
                    </>
                  )}
                  <div className="text-[11px] text-slate-400">{questionRes.disclaimer}</div>
                </div>
              ) : null}
            </div>
          ) : null}

          {/* ── 标签 3：按学生看应交与提交状态 ── */}
          {activeTab === 'student' && workspace ? (
            <div className="space-y-3">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-medium text-slate-700">选择学生：</span>
                <select
                  aria-label="选择学生查看应交批次"
                  value={selectedStudentId ?? ''}
                  onChange={(e) => setSelectedStudentId(e.target.value ? Number(e.target.value) : null)}
                  className="min-w-[200px] rounded border border-slate-200 bg-white pl-2 py-1 text-xs"
                >
                  {studentOptions.map((s) => (
                    <option key={s.identity_id} value={String(s.identity_id)}>
                      {s.student_name}（{s.class_label}）
                    </option>
                  ))}
                </select>
              </div>

              {loadingStudent ? (
                <div className="flex items-center gap-2 py-6 text-slate-500">
                  <Loader2 className="h-4 w-4 animate-spin" />
                  正在查询实际应交批次…
                </div>
              ) : studentRes ? (
                <div className="space-y-2.5" data-testid="student-related-homework-status">
                  <div className="rounded-md border border-slate-200 bg-slate-50 px-3 py-2 text-[11px] text-slate-700">
                    {studentRes.disclaimer}
                  </div>
                  <div className="text-[11px] text-slate-500">
                    实际应交：{String(studentRes.expected_batch_count)} 批
                    {studentRes.not_expected_batch_count > 0
                      ? `（另有 ${String(studentRes.not_expected_batch_count)} 批不在该生应交名单内，未列出）`
                      : ''}
                  </div>
                  {studentRes.batches.length === 0 ? (
                    <div className="rounded-md border border-dashed border-slate-200 px-4 py-6 text-center text-slate-500">
                      当前窗口内无该生实际应交的已确认考前练习批次。
                    </div>
                  ) : (
                    studentRes.batches.map((b) => (
                      <div key={b.assignment_id} className="rounded-md border border-slate-200 bg-white p-3 space-y-1">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <span className="font-medium text-slate-900">
                            {b.content || `批次 #${String(b.assignment_id)}`}
                          </span>
                          <Badge
                            variant={
                              b.submission_status === 'missing'
                                ? 'destructive'
                                : b.submission_status === 'excused'
                                  ? 'warning'
                                  : 'outline'
                            }
                            className="text-[10px]"
                          >
                            {b.submission_status_label}
                          </Badge>
                        </div>
                        <div className="text-[11px] text-slate-500">
                          布置 {b.assigned_date} · 截止 {b.due_date ?? '未知'}
                          {b.attendance_note ? ` · 出勤：${b.attendance_note}` : ''}
                          {b.special_note ? ` · ${b.special_note}` : ''}
                        </div>
                        <div className="flex flex-wrap gap-1">
                          {b.matched_kps.map((k) => (
                            <Badge key={k.kp_id} variant="outline" className="text-[10px]">
                              {k.kp_code} {k.canonical_name}
                            </Badge>
                          ))}
                        </div>
                      </div>
                    ))
                  )}
                </div>
              ) : null}
            </div>
          ) : null}
        </div>
      </SheetContent>
    </Sheet>
  )
}
