'use client'

import Link from 'next/link'
import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react'
import {
  Award,
  CalendarCheck,
  CheckCircle2,
  ClipboardPlus,
  Clock,
  Eye,
  PlusCircle,
  RefreshCw,
  RotateCcw,
  UserPlus,
} from 'lucide-react'

import {
  ApiV1Error,
  createFollowUp,
  fetchAttentionQueue,
  fetchClasses,
  fetchInterventionMetrics,
  fetchSharedConfig,
  fetchStudents,
  patchFollowUp,
  postAttentionQueueAction,
  type AttentionQueueFollowUpItem,
  type AttentionQueueItem,
  type AttentionQueueResponse,
  type InterventionTarget,
  type NoteScopeQuery,
  type TargetOutcomeStatus,
  type WorkspaceMode,
} from '@/lib/api-v1'
import {
  ATTENTION_QUEUE_BUCKETS,
  buildTargetReviewPatch,
  filterAttentionQueueItems,
  formatOriginBadge,
  outcomeStatusLabel,
  selectDefaultTargetMetric,
  type AttentionOriginFilter,
  type AttentionQueueFilter,
  type TargetReviewDraftInput,
} from '@/lib/attention-queue'
import { localTodayIso, notifyFollowUpChanged, subscribeFollowUpChanged } from '@/lib/follow-up-sync'
import { buildTargetPayload, metricUnit, type TargetDraft } from '@/components/student/intervention-targets'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { MoreToggle } from '@/components/ui/more-toggle'
import { CardFoldToggle, useCardFold } from './card-fold'

const fieldClass = 'w-full rounded-md border border-slate-200 bg-white p-2 text-sm'
const selectFieldClass = 'w-full rounded-md border border-slate-200 bg-white py-2 pl-3 text-sm'

const BUCKET_STYLES: Record<'emerald' | 'amber' | 'sky' | 'violet', { active: string; idle: string }> = {
  emerald: {
    active: 'border-emerald-500 bg-emerald-50/80 ring-1 ring-emerald-500',
    idle: 'border-emerald-100 bg-white hover:border-emerald-300',
  },
  amber: {
    active: 'border-amber-500 bg-amber-50/80 ring-1 ring-amber-500',
    idle: 'border-amber-100 bg-white hover:border-amber-300',
  },
  sky: {
    active: 'border-sky-500 bg-sky-50/80 ring-1 ring-sky-500',
    idle: 'border-sky-100 bg-white hover:border-sky-300',
  },
  violet: {
    active: 'border-violet-500 bg-violet-50/80 ring-1 ring-violet-500',
    idle: 'border-violet-100 bg-white hover:border-violet-300',
  },
}

const OUTCOME_OPTIONS: Array<{ value: TargetOutcomeStatus | ''; label: string }> = [
  { value: '', label: '未标结果' },
  { value: 'classroom_observed', label: '课堂证据已登记（无新考试）' },
  { value: 'improved', label: '已有改善' },
  { value: 'unchanged', label: '基本持平' },
  { value: 'worsened', label: '仍有退步' },
  { value: 'pending', label: '继续观察' },
]

function studentLink(mode: WorkspaceMode, personId: number, scopeQ: NoteScopeQuery): string {
  if (mode === 'teaching') {
    return `/student/${encodeURIComponent(String(personId))}?ws=teaching`
  }
  const params = new URLSearchParams({ person_id: String(personId) })
  if (typeof scopeQ.academic_year_id === 'number') {
    params.set('academic_year_id', String(scopeQ.academic_year_id))
  }
  if (typeof scopeQ.class_id === 'number') {
    params.set('class_id', String(scopeQ.class_id))
  }
  return `/homeroom/profile?${params.toString()}`
}

function reviewPageHref(mode: WorkspaceMode, scopeQ: NoteScopeQuery): string {
  const params = new URLSearchParams()
  if (typeof scopeQ.academic_year_id === 'number') {
    params.set('academic_year_id', String(scopeQ.academic_year_id))
  }
  if (mode === 'homeroom' && typeof scopeQ.class_id === 'number') {
    params.set('class_id', String(scopeQ.class_id))
  }
  if (mode === 'teaching' && typeof scopeQ.teaching_class_id === 'number') {
    params.set('teaching_class_id', String(scopeQ.teaching_class_id))
  }
  if (mode === 'teaching' && scopeQ.subject) {
    params.set('subject', scopeQ.subject)
  }
  const qs = params.toString()
  return qs ? `/${mode}/research?${qs}` : `/${mode}/research`
}

function metricDisplayLabel(
  metric: string,
  options: Array<{ value: string; label: string }>,
): string {
  const found = options.find((o) => o.value === metric)
  if (found) return found.label
  if (metric.startsWith('total:')) return `${metric.slice(6)}总分名次`
  if (metric.startsWith('subject_grade:')) return `${metric.slice(14)}等级分`
  if (metric.startsWith('subject:')) return `${metric.slice(8)}（年级前百分位）`
  return metric
}

type ModalMode =
  | { kind: 'followup'; item: AttentionQueueItem }
  | { kind: 'review_targets'; item: AttentionQueueItem; record: AttentionQueueFollowUpItem }
  | { kind: 'defer'; item: AttentionQueueItem }
  | { kind: 'verify'; item: AttentionQueueItem }
  | { kind: 'praise'; item: AttentionQueueItem }
  | { kind: 'manual_add' }

interface TargetReviewDraft {
  metric: string
  status: 'open' | 'done' | 'dismissed'
  outcome_status: TargetOutcomeStatus | ''
  result_note: string
  classroom_evidence: string
}

export interface UnifiedAttentionQueueProps {
  mode: WorkspaceMode
  scopeQuery: NoteScopeQuery
  /** B6 (#13) feedback slot: renders lightweight warning effectiveness feedback per queue item. */
  renderFeedbackSlot?: (item: AttentionQueueItem) => ReactNode
  headerExtra?: ReactNode
}

export function UnifiedAttentionQueue({
  mode,
  scopeQuery,
  renderFeedbackSlot,
  headerExtra,
}: UnifiedAttentionQueueProps) {
  const fold = useCardFold(`${mode}:unified-attention-queue`)
  const [queue, setQueue] = useState<AttentionQueueResponse | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [selectedExamKey, setSelectedExamKey] = useState<string>('')
  const [activeBucket, setActiveBucket] = useState<AttentionQueueFilter>('all')
  const [originFilter, setOriginFilter] = useState<AttentionOriginFilter>('all')
  const [expanded, setExpanded] = useState(false)
  const [syncNonce, setSyncNonce] = useState(0)

  const [metricOptions, setMetricOptions] = useState<Array<{ value: string; label: string; kind: string }>>([])
  const [metricsLoading, setMetricsLoading] = useState(false)
  const [metricsError, setMetricsError] = useState<string | null>(null)
  const [roster, setRoster] = useState<Array<{ person_id: number; name: string | null }>>([])
  const [rosterLoading, setRosterLoading] = useState(false)
  const [rosterError, setRosterError] = useState<string | null>(null)

  const [modal, setModal] = useState<ModalMode | null>(null)
  const [saving, setSaving] = useState(false)
  const [modalError, setModalError] = useState<string | null>(null)
  const [duplicateWarning, setDuplicateWarning] = useState(false)

  // Follow-up form state
  const [fuProblem, setFuProblem] = useState('')
  const [fuMeasures, setFuMeasures] = useState('')
  const [fuStartDate, setFuStartDate] = useState(localTodayIso())
  const [fuReviewDate, setFuReviewDate] = useState(localTodayIso(14))
  const [fuTargets, setFuTargets] = useState<TargetDraft[]>([])

  // Per-target review / classroom evidence state
  const [targetDrafts, setTargetDrafts] = useState<TargetReviewDraftInput[]>([])

  // Defer / verify / praise / manual_add form state
  const [actionReason, setActionReason] = useState('')
  const [deferUntil, setDeferUntil] = useState(localTodayIso(7))
  const [manualPersonId, setManualPersonId] = useState<string>('')

  const stableScope = useMemo<NoteScopeQuery>(
    () => ({
      academic_year_id: scopeQuery.academic_year_id,
      term_id: scopeQuery.term_id,
      class_id: scopeQuery.class_id,
      teaching_class_id: scopeQuery.teaching_class_id,
      subject: scopeQuery.subject,
    }),
    [
      scopeQuery.academic_year_id,
      scopeQuery.term_id,
      scopeQuery.class_id,
      scopeQuery.teaching_class_id,
      scopeQuery.subject,
    ],
  )

  useEffect(() => subscribeFollowUpChanged(() => setSyncNonce((n) => n + 1)), [])

  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    setError(null)
    fetchAttentionQueue(
      mode,
      { ...stableScope, exam_key: selectedExamKey || undefined },
      controller.signal,
    )
      .then((res) => {
        setQueue(res)
        setLoading(false)
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted) return
        setError(err instanceof Error ? err.message : '关注队列加载失败')
        setLoading(false)
      })
    return () => controller.abort()
  }, [mode, stableScope, selectedExamKey, syncNonce])

  const loadMetricsCatalog = useCallback(async () => {
    setMetricsLoading(true)
    setMetricsError(null)
    try {
      const metricsRes = await fetchInterventionMetrics(mode, stableScope)
      const options = metricsRes.options ?? []
      setMetricOptions(options)
      return options
    } catch (err: unknown) {
      setMetricOptions([])
      setMetricsError(err instanceof Error ? err.message : '指标目录加载失败，请重试')
      return []
    } finally {
      setMetricsLoading(false)
    }
  }, [mode, stableScope])

  const loadRosterCatalog = useCallback(async () => {
    setRosterLoading(true)
    setRosterError(null)
    try {
      let ayId = stableScope.academic_year_id
      if (typeof ayId !== 'number') {
        const cfg = await fetchSharedConfig()
        ayId = cfg.current_academic_year?.id
      }
      if (typeof ayId !== 'number') {
        setRoster([])
        setRosterError('未找到当前学年，请先在顶部选择学年。')
        return
      }
      if (mode === 'homeroom') {
        let classId = stableScope.class_id
        if (typeof classId !== 'number') {
          const catalog = await fetchClasses(ayId)
          classId = catalog.homeroom?.class_id
        }
        if (typeof classId !== 'number') {
          setRoster([])
          setRosterError('未能解析当前绑定班级，请先在顶部选择班级后再手动补选。')
          return
        }
        const studentsRes = await fetchStudents('homeroom', {
          academic_year_id: ayId,
          class_id: classId,
        })
        setRoster(
          (studentsRes.students ?? []).map((s: { person_id: number | string; name?: string | null }) => ({
            person_id: Number(s.person_id),
            name: s.name ?? null,
          })),
        )
      } else {
        let targetClassIds: number[] = []
        if (typeof stableScope.teaching_class_id === 'number') {
          targetClassIds = [stableScope.teaching_class_id]
        } else {
          const catalog = await fetchClasses(ayId)
          targetClassIds = (catalog.teaching ?? [])
            .filter((tc) => !stableScope.subject || tc.subject === stableScope.subject)
            .map((tc) => tc.class_id)
        }
        if (targetClassIds.length === 0) {
          setRoster([])
          setRosterError('当前没有可选教学班，请先在顶部选择教学班。')
          return
        }
        const responses = await Promise.all(
          targetClassIds.map((tcId) =>
            fetchStudents('teaching', {
              academic_year_id: ayId,
              teaching_class_id: tcId,
            }),
          ),
        )
        const dedup = new Map<number, { person_id: number; name: string | null }>()
        for (const res of responses) {
          for (const s of res.students ?? []) {
            const pid = Number(s.person_id)
            if (!dedup.has(pid)) {
              dedup.set(pid, { person_id: pid, name: s.name ?? null })
            }
          }
        }
        setRoster(Array.from(dedup.values()))
      }
    } catch (err: unknown) {
      setRoster([])
      setRosterError(err instanceof Error ? err.message : '学生名册加载失败，请重试')
    } finally {
      setRosterLoading(false)
    }
  }, [mode, stableScope])

  const filteredItems = useMemo(
    () => (queue ? filterAttentionQueueItems(queue.items, activeBucket, originFilter) : []),
    [queue, activeBucket, originFilter],
  )

  function openFollowUpModal(item: AttentionQueueItem) {
    const defaultProblem = item.sources.map((s) => s.detail).slice(0, 2).join('；') || '重点跟进'
    setFuProblem(defaultProblem)
    setFuMeasures('')
    setFuStartDate(queue?.as_of ?? localTodayIso())
    setFuReviewDate(localTodayIso(14))
    setFuTargets([])
    setDuplicateWarning(false)
    setModalError(null)
    setModal({ kind: 'followup', item })
    void loadMetricsCatalog().then((options) => {
      const defaultMetric = selectDefaultTargetMetric(options, mode, stableScope.subject)
      setFuTargets(defaultMetric ? [{ metric: defaultMetric, baseline: '' }] : [])
    })
  }

  function openTargetReviewModal(item: AttentionQueueItem, record: AttentionQueueFollowUpItem) {
    void loadMetricsCatalog()
    const targets = record.targets?.length ? record.targets : []
    setTargetDrafts(
      targets.map((t) => ({
        metric: t.metric,
        status: t.status,
        outcome_status: (t.outcome_status ?? '') as TargetOutcomeStatus | '',
        result_note: t.result_note ?? '',
        classroom_evidence: t.classroom_evidence ?? '',
        original: {
          status: t.status,
          outcome_status: (t.outcome_status ?? '') as TargetOutcomeStatus | '',
          result_note: t.result_note ?? '',
          classroom_evidence: t.classroom_evidence ?? '',
          evidence_date: t.evidence_date ?? null,
        },
      })),
    )
    setModalError(null)
    setModal({ kind: 'review_targets', item, record })
  }

  function openActionModal(kind: 'defer' | 'verify' | 'praise', item: AttentionQueueItem) {
    setActionReason('')
    setDeferUntil(localTodayIso(7))
    setModalError(null)
    setModal({ kind, item })
  }

  function openManualAddModal() {
    setManualPersonId('')
    setActionReason('')
    setModalError(null)
    setModal({ kind: 'manual_add' })
    void loadRosterCatalog()
  }

  async function submitFollowUp(force = false) {
    if (!modal || modal.kind !== 'followup' || saving) return
    const validMetrics = new Set(metricOptions.map((o) => o.value))
    const filteredTargets = fuTargets.filter((t) => validMetrics.has(t.metric))
    if (!fuProblem.trim() || filteredTargets.length === 0) {
      setModalError('请填写关注问题并至少选择一个当前学段有效的目标指标')
      return
    }
    if (filteredTargets.length !== fuTargets.length) {
      setFuTargets(filteredTargets)
      setModalError('部分目标指标不适用于当前学段，已自动移除，请核对后再提交')
      return
    }
    setSaving(true)
    setModalError(null)
    try {
      await createFollowUp(
        mode,
        modal.item.person_id,
        {
          date: queue?.as_of ?? localTodayIso(),
          category: '谈话',
          content: fuProblem.trim(),
          problem: fuProblem.trim(),
          subject_scope: mode === 'teaching' ? stableScope.subject ?? null : null,
          measures: fuMeasures.trim() || null,
          start_date: fuStartDate || null,
          review_date: fuReviewDate || null,
          follow_up: fuReviewDate ? `复查：${fuReviewDate}` : null,
          targets: buildTargetPayload(filteredTargets),
          force,
        },
        stableScope,
      )
      notifyFollowUpChanged()
      setModal(null)
      setDuplicateWarning(false)
    } catch (err: unknown) {
      if (err instanceof ApiV1Error && err.code === 'duplicate_follow_up') {
        setDuplicateWarning(true)
        setModalError('该生已有同科进行中的跟进，确认知情后可继续新建。')
      } else {
        setModalError(err instanceof Error ? err.message : '跟进创建失败')
      }
    } finally {
      setSaving(false)
    }
  }

  async function submitTargetReview() {
    if (!modal || modal.kind !== 'review_targets' || saving) return
    setSaving(true)
    setModalError(null)
    try {
      const payloadTargets: InterventionTarget[] = buildTargetReviewPatch(
        targetDrafts,
        queue?.as_of ?? localTodayIso(),
      )
      await patchFollowUp(
        mode,
        modal.record.id,
        { targets: payloadTargets },
        stableScope,
      )
      notifyFollowUpChanged()
      setModal(null)
    } catch (err: unknown) {
      setModalError(err instanceof Error ? err.message : '目标复查保存失败')
    } finally {
      setSaving(false)
    }
  }

  async function submitQueueAction() {
    if (!modal || saving) return
    setSaving(true)
    setModalError(null)
    try {
      if (modal.kind === 'manual_add') {
        const pid = Number(manualPersonId)
        if (!Number.isFinite(pid) || pid <= 0) {
          setModalError('请选择要手动补选的学生')
          setSaving(false)
          return
        }
        await postAttentionQueueAction(
          mode,
          {
            person_id: pid,
            action_type: 'manual_add',
            reason: actionReason.trim() || '教师手动补选加入关注队列',
          },
          stableScope,
        )
      } else if (modal.kind === 'defer' || modal.kind === 'verify' || modal.kind === 'praise') {
        await postAttentionQueueAction(
          mode,
          {
            person_id: modal.item.person_id,
            action_type: modal.kind,
            reason: actionReason.trim() || null,
            defer_until: modal.kind === 'defer' ? deferUntil : null,
            evidence_key: modal.item.evidence_key,
          },
          stableScope,
        )
      }
      notifyFollowUpChanged()
      setModal(null)
    } catch (err: unknown) {
      setModalError(err instanceof Error ? err.message : '操作保存失败')
    } finally {
      setSaving(false)
    }
  }

  async function clearQueueState(personId: number) {
    if (saving) return
    setSaving(true)
    try {
      await postAttentionQueueAction(
        mode,
        { person_id: personId, action_type: 'clear' },
        stableScope,
      )
      notifyFollowUpChanged()
    } finally {
      setSaving(false)
    }
  }

  return (
    <Card data-testid="unified-attention-queue" data-workspace-mode={mode}>
      <CardHeader className="gap-3 sm:flex-row sm:items-start sm:justify-between">
        <div>
          <CardTitle className="flex flex-wrap items-center gap-2">
            <span>统一关注队列 · 证据与跟进</span>
            <Badge variant="secondary" className="text-[11px] font-normal">
              {mode === 'homeroom' ? '班主任工作台' : '教学工作台'}
            </Badge>
          </CardTitle>
          <CardDescription className="mt-1">
            从考试出发，3 步完成「找学生 → 核对证据 → 打开跟进/复查」；按人合并全部来源，严格区分人数与记录数
            {queue?.as_of ? ` · 截至 ${queue.as_of}` : ''}
          </CardDescription>
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          {headerExtra}
          <Button
            type="button"
            size="sm"
            variant="outline"
            data-testid="queue-manual-add-btn"
            onClick={openManualAddModal}
          >
            <UserPlus className="mr-1 h-3.5 w-3.5" />
            手动补选
          </Button>
          <Link
            href={reviewPageHref(mode, stableScope)}
            data-testid="queue-fixed-review-link"
            className="inline-flex h-8 items-center rounded-md border border-sky-200 bg-sky-50/70 px-2.5 text-xs font-medium text-brand-700 hover:bg-sky-100/70"
          >
            固定起点复查 →
          </Link>
          <CardFoldToggle folded={fold.folded} onToggle={fold.toggle} />
        </div>
      </CardHeader>

      {fold.folded ? null : (
        <CardContent className="space-y-4">
          {error ? (
            <div role="alert" className="flex items-center justify-between rounded-lg bg-amber-50 p-3 text-sm text-amber-800">
              <span>{error}</span>
              <Button size="sm" variant="outline" onClick={() => setSyncNonce((n) => n + 1)}>
                <RefreshCw className="mr-1 h-3.5 w-3.5" /> 重试
              </Button>
            </div>
          ) : loading && !queue ? (
            <p className="py-4 text-sm text-slate-500">正在汇总关注队列与复查证据…</p>
          ) : !queue ? null : (
            <>
              {/* Step 1: 从某次考试出发 + 四大可点击桶（区分人数与记录数） */}
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-slate-50 px-3 py-2 text-xs">
                <label className="flex flex-wrap items-center gap-2 text-slate-600">
                  <span className="font-medium">起点考试视角：</span>
                  <select
                    aria-label="选择关注起点考试"
                    data-testid="queue-exam-select"
                    value={selectedExamKey}
                    onChange={(e) => {
                      setSelectedExamKey(e.target.value)
                      setExpanded(false)
                    }}
                    className="h-8 rounded-md border border-slate-200 bg-white pl-2 text-xs text-slate-700"
                  >
                    <option value="">最新状态（全部可读考试）</option>
                    {queue.exams.map((ex) => (
                      <option key={ex.exam_key} value={ex.exam_key}>
                        {ex.exam_name}
                        {ex.exam_date ? `（${ex.exam_date}）` : ''}
                      </option>
                    ))}
                  </select>
                </label>
                <div className="flex flex-wrap items-center gap-3 text-slate-500">
                  <span>队列合计：{queue.totals.person_count} 人 / {queue.totals.record_count} 条来源</span>
                  <span>未关闭跟进：{queue.totals.open_follow_up_records} 条（到期 {queue.totals.due_follow_up_records} 条）</span>
                  {queue.totals.manual_person_count > 0 ? (
                    <span className="text-indigo-700">手动补选：{queue.totals.manual_person_count} 人</span>
                  ) : null}
                </div>
              </div>

              <div className="grid grid-cols-2 gap-3 lg:grid-cols-4" aria-label="关注队列分类卡片">
                {ATTENTION_QUEUE_BUCKETS.map((bucket) => {
                  const stat = queue.buckets[bucket.key]
                  const selected = activeBucket === bucket.key
                  const style = BUCKET_STYLES[bucket.tone]
                  return (
                    <button
                      key={bucket.key}
                      type="button"
                      data-testid={`queue-bucket-${bucket.key}`}
                      aria-pressed={selected}
                      onClick={() => {
                        setActiveBucket((prev) => (prev === bucket.key ? 'all' : bucket.key))
                        setExpanded(false)
                      }}
                      className={`rounded-xl border px-3.5 py-3 text-left transition-colors ${selected ? style.active : style.idle}`}
                    >
                      <div className="text-xs font-medium text-slate-600">{bucket.label}</div>
                      <div className="mt-1 flex items-baseline gap-2">
                        <span className="text-2xl font-semibold tabular-nums text-slate-900">
                          {stat.person_count}
                          <span className="ml-0.5 text-xs font-normal text-slate-500">人</span>
                        </span>
                        <span className="text-xs text-slate-500 tabular-nums">
                          {stat.record_count} 条记录
                        </span>
                      </div>
                      <p className="mt-1 text-[11px] text-slate-400">{bucket.shortHint}</p>
                    </button>
                  )
                })}
              </div>

              {/* 筛选辅助栏：全部 / 仅手动补选 / 已暂缓 */}
              <div className="flex flex-wrap items-center gap-1.5 text-xs">
                <Button
                  size="sm"
                  variant={activeBucket === 'all' ? 'default' : 'outline'}
                  onClick={() => {
                    setActiveBucket('all')
                    setExpanded(false)
                  }}
                >
                  全部关注（{queue.totals.person_count} 人）
                </Button>
                {queue.totals.deferred_person_count > 0 ? (
                  <Button
                    size="sm"
                    variant={activeBucket === 'deferred' ? 'default' : 'outline'}
                    onClick={() => {
                      setActiveBucket('deferred')
                      setExpanded(false)
                    }}
                  >
                    已暂缓（{queue.totals.deferred_person_count} 人）
                  </Button>
                ) : null}
                <span className="mx-1 text-slate-300">|</span>
                {(
                  [
                    ['all', '全部来源'],
                    ['system', '系统推荐'],
                    ['manual', '教师手动补选'],
                  ] as const
                ).map(([key, label]) => (
                  <button
                    key={key}
                    type="button"
                    data-testid={`queue-origin-${key}`}
                    aria-pressed={originFilter === key}
                    onClick={() => setOriginFilter(key)}
                    className={`rounded-full px-2.5 py-1 text-xs ${originFilter === key ? 'bg-slate-800 text-white' : 'bg-slate-100 text-slate-600 hover:bg-slate-200/70'}`}
                  >
                    {label}
                  </button>
                ))}
              </div>

              {/* Step 2 & 3: 按人合并队列行 */}
              {filteredItems.length === 0 ? (
                <p className="rounded-lg border border-dashed border-slate-200 bg-slate-50/70 px-4 py-6 text-center text-sm text-slate-500">
                  当前筛选条件下暂无学生。可切换顶部卡片、选择其他考试，或点击「手动补选」添加学生。
                </p>
              ) : (
                <ul className="divide-y divide-slate-100">
                  {(expanded ? filteredItems : filteredItems.slice(0, 6)).map((item) => {
                    const originMeta = formatOriginBadge(item)
                    return (
                      <li
                        key={item.person_id}
                        data-testid="unified-queue-row"
                        data-person-id={item.person_id}
                        className="space-y-2.5 py-3.5"
                      >
                        <div className="flex flex-wrap items-start justify-between gap-2">
                          <div className="flex flex-wrap items-center gap-2">
                            <Link
                              href={studentLink(mode, item.person_id, stableScope)}
                              className="text-sm font-semibold text-slate-900 hover:text-brand-600 hover:underline"
                            >
                              {item.name ?? `学生 ${item.person_id}`}
                            </Link>
                            <span className={`rounded border px-1.5 py-0.5 text-[11px] font-medium ${originMeta.toneClass}`}>
                              {originMeta.label}
                            </span>
                            {item.buckets.map((b) => {
                              const meta = ATTENTION_QUEUE_BUCKETS.find((x) => x.key === b)
                              return meta ? (
                                <Badge key={b} variant="secondary" className="text-[11px]">
                                  {meta.label}
                                </Badge>
                              ) : null
                            })}
                            {item.manual_queue_state?.state === 'deferred' ? (
                              <Badge variant="outline" className="border-amber-300 text-[11px] text-amber-800">
                                暂缓至 {item.manual_queue_state.defer_until ?? '—'}
                              </Badge>
                            ) : null}
                            {!item.in_current_roster ? (
                              <Badge variant="outline" className="text-[11px] text-slate-500">
                                已离班
                              </Badge>
                            ) : null}
                          </div>
                          <div className="text-xs text-slate-500">
                            {item.sources.length} 条来源 · {item.follow_up_summary.open_record_count} 条未关闭跟进
                          </div>
                        </div>

                        {/* 核心五要素：变化窗口、作业事实、来源、上次措施、下一步 */}
                        <div className="grid gap-1.5 text-xs text-slate-600 sm:grid-cols-2">
                          <p>
                            <span className="font-medium text-slate-700">变化窗口：</span>
                            {item.change_window.summary}
                          </p>
                          <p>
                            <span className="font-medium text-slate-700">作业事实：</span>
                            {item.homework_facts.summary}
                          </p>
                          <p>
                            <span className="font-medium text-slate-700">上次措施：</span>
                            {item.last_measures ?? '暂无历史措施'}
                          </p>
                          <p>
                            <span className="font-medium text-slate-700">下一步：</span>
                            <span className="text-brand-700">{item.next_step}</span>
                          </p>
                        </div>

                        {/* 全部来源标签 */}
                        <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                          <span className="text-slate-400">全部来源：</span>
                          {item.sources.map((src, idx) => (
                            <span
                              key={`${src.kind}-${src.record_id ?? idx}`}
                              className="rounded bg-slate-100 px-2 py-0.5 text-slate-700"
                              title={src.detail}
                            >
                              {src.label}：{src.detail}
                            </span>
                          ))}
                        </div>

                        {/* 核对证据折叠区 */}
                        <details className="rounded-lg border border-slate-100 bg-slate-50/60 px-3 py-2 text-xs">
                          <summary className="cursor-pointer font-medium text-brand-700">
                            <Eye className="mr-1 inline h-3.5 w-3.5" />
                            核对证据与跟进明细（{item.follow_up_summary.records.length} 条进行中）
                          </summary>
                          <div className="mt-2 space-y-2">
                            {item.follow_up_summary.records.length === 0 ? (
                              <p className="text-slate-500">暂无进行中的跟进记录，可直接点击下方「建立跟进」。</p>
                            ) : (
                              item.follow_up_summary.records.map((rec) => (
                                <div key={rec.id} className="space-y-1.5 rounded-md border border-slate-200 bg-white p-2.5">
                                  <div className="flex flex-wrap items-center justify-between gap-2">
                                    <span className="font-medium text-slate-800">
                                      #{rec.id} · {rec.problem || '跟进事项'}
                                    </span>
                                    <span className="text-slate-500">
                                      复查日：{rec.review_date ?? '未设定'} · {rec.contrast.status === 'ready' ? '已有新结果' : '待补充数据'}
                                    </span>
                                  </div>
                                  {rec.measures ? <p className="text-slate-600">措施：{rec.measures}</p> : null}
                                  {rec.targets.length > 0 ? (
                                    <div className="space-y-1">
                                      {rec.targets.map((t) => (
                                        <div key={t.metric} className="flex flex-wrap items-center gap-2 rounded bg-slate-50 px-2 py-1">
                                          <span className="font-medium text-slate-700">
                                            {metricDisplayLabel(t.metric, metricOptions)}
                                          </span>
                                          <Badge variant="outline" className="text-[10px]">
                                            {t.status === 'open' ? '进行中' : t.status === 'done' ? '已结案' : '不再跟进'}
                                          </Badge>
                                          {t.outcome_status ? (
                                            <span className="text-brand-700">{outcomeStatusLabel(t.outcome_status)}</span>
                                          ) : null}
                                          {t.classroom_evidence ? (
                                            <span className="text-emerald-700">课堂证据：{t.classroom_evidence}</span>
                                          ) : null}
                                        </div>
                                      ))}
                                    </div>
                                  ) : null}
                                  {rec.contrast.status === 'pending' && rec.contrast.recommended_action ? (
                                    <p className="text-amber-700">
                                      建议动作：{rec.contrast.recommended_action.label}（{rec.contrast.recommended_action.detail}）
                                    </p>
                                  ) : null}
                                  {item.in_current_roster && rec.targets.length > 0 ? (
                                    <Button
                                      type="button"
                                      size="sm"
                                      variant="outline"
                                      data-testid={`queue-review-targets-${rec.id}`}
                                      onClick={() => openTargetReviewModal(item, rec)}
                                    >
                                      <CalendarCheck className="mr-1 h-3.5 w-3.5" />
                                      按目标记录结果 / 课堂证据
                                    </Button>
                                  ) : null}
                                </div>
                              ))
                            )}
                          </div>
                        </details>

                        {/* 快捷操作按钮行 + B6 反馈插槽 */}
                        <div className="flex flex-wrap items-center gap-1.5">
                          {item.in_current_roster ? (
                            <>
                              <Button
                                type="button"
                                size="sm"
                                variant="default"
                                data-testid={`queue-create-followup-${item.person_id}`}
                                onClick={() => openFollowUpModal(item)}
                              >
                                <ClipboardPlus className="mr-1 h-3.5 w-3.5" />
                                建立跟进
                              </Button>
                              <Button
                                type="button"
                                size="sm"
                                variant="outline"
                                data-testid={`queue-defer-${item.person_id}`}
                                onClick={() => openActionModal('defer', item)}
                              >
                                <Clock className="mr-1 h-3.5 w-3.5" />
                                暂缓
                              </Button>
                              <Button
                                type="button"
                                size="sm"
                                variant="outline"
                                data-testid={`queue-verify-${item.person_id}`}
                                onClick={() => openActionModal('verify', item)}
                              >
                                <CheckCircle2 className="mr-1 h-3.5 w-3.5" />
                                核实
                              </Button>
                              <Button
                                type="button"
                                size="sm"
                                variant="outline"
                                data-testid={`queue-praise-${item.person_id}`}
                                onClick={() => openActionModal('praise', item)}
                              >
                                <Award className="mr-1 h-3.5 w-3.5" />
                                记录表扬
                              </Button>
                              {item.manual_queue_state ? (
                                <Button
                                  type="button"
                                  size="sm"
                                  variant="ghost"
                                  disabled={saving}
                                  onClick={() => void clearQueueState(item.person_id)}
                                >
                                  <RotateCcw className="mr-1 h-3.5 w-3.5" />
                                  撤销状态
                                </Button>
                              ) : null}
                            </>
                          ) : null}
                          <div
                            data-feedback-slot={item.person_id}
                            data-feedback-origin={item.feedback_slot.origin}
                            className="ml-auto flex items-center gap-1"
                          >
                            {renderFeedbackSlot ? renderFeedbackSlot(item) : null}
                          </div>
                        </div>
                      </li>
                    )
                  })}
                </ul>
              )}
              {filteredItems.length > 6 ? (
                <MoreToggle
                  expanded={expanded}
                  hiddenCount={filteredItems.length - 6}
                  unit="人"
                  onToggle={() => setExpanded((v) => !v)}
                />
              ) : null}
            </>
          )}
        </CardContent>
      )}

      {/* 统一交互弹窗：建立多目标跟进 / 按目标记录结果与课堂证据 / 暂缓 / 核实 / 表扬 / 手动补选 */}
      <Dialog open={modal != null} onOpenChange={(open) => { if (!open && !saving) setModal(null) }}>
        <DialogContent className="max-h-[90vh] w-[calc(100%-2rem)] max-w-xl overflow-y-auto">
          {modal?.kind === 'followup' ? (
            <>
              <DialogHeader>
                <DialogTitle>建立跟进 · {modal.item.name ?? `学生 ${modal.item.person_id}`}</DialogTitle>
                <DialogDescription>
                  记录问题、措施、开始日、计划复查日与多个独立跟踪目标；每个目标保留各自基线并可独立结案。
                </DialogDescription>
              </DialogHeader>
              {modalError ? <p role="alert" className="text-sm text-rose-700">{modalError}</p> : null}
              <form
                className="space-y-3"
                onSubmit={(e) => {
                  e.preventDefault()
                  void submitFollowUp(false)
                }}
              >
                <label className="block space-y-1 text-sm">
                  <span>关注问题（必填）</span>
                  <Input required value={fuProblem} onChange={(e) => setFuProblem(e.target.value)} />
                </label>
                <label className="block space-y-1 text-sm">
                  <span>干预措施</span>
                  <textarea
                    className={fieldClass}
                    rows={3}
                    value={fuMeasures}
                    onChange={(e) => setFuMeasures(e.target.value)}
                    placeholder="例如：每周两次错题面批，核对作业订正"
                  />
                </label>
                <div className="grid grid-cols-2 gap-3">
                  <label className="block space-y-1 text-sm">
                    <span>开始日期</span>
                    <Input type="date" required value={fuStartDate} onChange={(e) => setFuStartDate(e.target.value)} />
                  </label>
                  <label className="block space-y-1 text-sm">
                    <span>计划复查日</span>
                    <Input type="date" value={fuReviewDate} onChange={(e) => setFuReviewDate(e.target.value)} />
                  </label>
                </div>
                <fieldset className="rounded-md border border-slate-200 p-3">
                  <legend className="px-1 text-xs font-medium text-slate-700">目标指标（可多选，各自独立复查与完成）</legend>
                  {metricsLoading ? (
                    <p className="text-xs text-slate-500">正在加载当前学段可用指标…</p>
                  ) : metricsError ? (
                    <div role="alert" className="flex items-center justify-between gap-2 text-xs text-rose-700">
                      <span>{metricsError}</span>
                      <Button type="button" size="sm" variant="outline" onClick={() => void loadMetricsCatalog()}>
                        重试
                      </Button>
                    </div>
                  ) : metricOptions.length === 0 ? (
                    <p className="text-xs text-slate-500">当前学段暂无可用目标指标。</p>
                  ) : (
                    <div className="grid grid-cols-2 gap-2 text-xs">
                      {metricOptions.map((opt) => {
                        const checked = fuTargets.some((t) => t.metric === opt.value)
                        return (
                          <label key={opt.value} className="flex items-center gap-1.5">
                            <input
                              type="checkbox"
                              checked={checked}
                              onChange={() =>
                                setFuTargets((prev) =>
                                  checked
                                    ? prev.filter((t) => t.metric !== opt.value)
                                    : [...prev, { metric: opt.value, baseline: '' }],
                                )
                              }
                            />
                            <span>{opt.label}</span>
                          </label>
                        )
                      })}
                    </div>
                  )}
                </fieldset>
                {fuTargets.length > 0 ? (
                  <div className="space-y-2">
                    {fuTargets.map((t) => (
                      <label key={t.metric} className="block rounded bg-slate-50 p-2 text-xs">
                        <span className="font-medium">{metricDisplayLabel(t.metric, metricOptions)} · 基线（留空自动捕获）</span>
                        <Input
                          className="mt-1 h-8 text-xs"
                          value={t.baseline}
                          placeholder={
                            metricUnit(t.metric) === 'percentile'
                              ? '按百分数填，如 40 表示前 40%'
                              : '数值，留空则自动取开始日前最近一次可比成绩'
                          }
                          onChange={(e) =>
                            setFuTargets((prev) =>
                              prev.map((row) => (row.metric === t.metric ? { ...row, baseline: e.target.value } : row)),
                            )
                          }
                        />
                      </label>
                    ))}
                  </div>
                ) : null}
                <div className="flex justify-end gap-2">
                  {duplicateWarning ? (
                    <Button type="button" variant="outline" disabled={saving} onClick={() => void submitFollowUp(true)}>
                      确认知情，仍要创建
                    </Button>
                  ) : null}
                  <Button type="submit" disabled={saving || !fuProblem.trim() || fuTargets.length === 0}>
                    {saving ? '保存中…' : '保存跟进'}
                  </Button>
                </div>
              </form>
            </>
          ) : modal?.kind === 'review_targets' ? (
            <>
              <DialogHeader>
                <DialogTitle>按目标复查与课堂证据 · {modal.item.name}</DialogTitle>
                <DialogDescription>
                  可分别记录每个目标的观察结果与课堂证据（无新考试也能登记）；结案状态与是否改善相互独立。
                </DialogDescription>
              </DialogHeader>
              {modalError ? <p role="alert" className="text-sm text-rose-700">{modalError}</p> : null}
              <form
                className="space-y-3"
                onSubmit={(e) => {
                  e.preventDefault()
                  void submitTargetReview()
                }}
              >
                {targetDrafts.map((draft, idx) => (
                  <div key={draft.metric} className="space-y-2 rounded-lg border border-slate-200 p-3 text-xs">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="font-semibold text-slate-800">
                        {metricDisplayLabel(draft.metric, metricOptions)}
                      </span>
                      <div className="flex items-center gap-2">
                        <label className="flex items-center gap-1">
                          <span>结案状态：</span>
                          <select
                            value={draft.status}
                            onChange={(e) =>
                              setTargetDrafts((prev) =>
                                prev.map((r, i) =>
                                  i === idx ? { ...r, status: e.target.value as 'open' | 'done' | 'dismissed' } : r,
                                ),
                              )
                            }
                            className="rounded border border-slate-200 bg-white py-1 pl-2"
                          >
                            <option value="open">进行中</option>
                            <option value="done">已完成结案</option>
                            <option value="dismissed">不再跟进</option>
                          </select>
                        </label>
                        <label className="flex items-center gap-1">
                          <span>事实结果：</span>
                          <select
                            value={draft.outcome_status}
                            onChange={(e) =>
                              setTargetDrafts((prev) =>
                                prev.map((r, i) =>
                                  i === idx ? { ...r, outcome_status: e.target.value as TargetOutcomeStatus | '' } : r,
                                ),
                              )
                            }
                            className="rounded border border-slate-200 bg-white py-1 pl-2"
                          >
                            {OUTCOME_OPTIONS.map((opt) => (
                              <option key={opt.value} value={opt.value}>
                                {opt.label}
                              </option>
                            ))}
                          </select>
                        </label>
                      </div>
                    </div>
                    <label className="block space-y-1">
                      <span>课堂证据（无新考试也可填写）</span>
                      <textarea
                        className={fieldClass}
                        rows={2}
                        value={draft.classroom_evidence}
                        placeholder="例如：本周两次小测与课堂板演均独立完成，基础题失误明显减少"
                        onChange={(e) =>
                          setTargetDrafts((prev) =>
                            prev.map((r, i) => (i === idx ? { ...r, classroom_evidence: e.target.value } : r)),
                          )
                        }
                      />
                    </label>
                    <label className="block space-y-1">
                      <span>目标复查记录</span>
                      <Input
                        value={draft.result_note}
                        placeholder="本次复查结论或后续安排"
                        onChange={(e) =>
                          setTargetDrafts((prev) =>
                            prev.map((r, i) => (i === idx ? { ...r, result_note: e.target.value } : r)),
                          )
                        }
                      />
                    </label>
                  </div>
                ))}
                <div className="flex justify-end">
                  <Button type="submit" disabled={saving}>
                    {saving ? '保存中…' : '保存目标复查'}
                  </Button>
                </div>
              </form>
            </>
          ) : modal?.kind === 'manual_add' ? (
            <>
              <DialogHeader>
                <DialogTitle>手动补选学生加入关注队列</DialogTitle>
                <DialogDescription>
                  手动补选的学生会明确标注「教师手动补选」，与系统推荐区分展示。
                </DialogDescription>
              </DialogHeader>
              {modalError ? <p role="alert" className="text-sm text-rose-700">{modalError}</p> : null}
              <form
                className="space-y-3"
                onSubmit={(e) => {
                  e.preventDefault()
                  void submitQueueAction()
                }}
              >
                <label className="block space-y-1 text-sm">
                  <span>选择学生</span>
                  {rosterLoading ? (
                    <p className="rounded-md border border-slate-200 bg-slate-50 px-3 py-2 text-xs text-slate-500">
                      正在加载当前范围学生名册…
                    </p>
                  ) : rosterError ? (
                    <div role="alert" className="flex items-center justify-between gap-2 rounded-md border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700">
                      <span>{rosterError}</span>
                      <Button type="button" size="sm" variant="outline" onClick={() => void loadRosterCatalog()}>
                        重试
                      </Button>
                    </div>
                  ) : roster.length === 0 ? (
                    <p className="rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800">
                      当前范围内暂无可选学生，请先核对班级名册。
                    </p>
                  ) : (
                    <select
                      required
                      value={manualPersonId}
                      onChange={(e) => setManualPersonId(e.target.value)}
                      className={selectFieldClass}
                    >
                      <option value="">请选择本班学生…</option>
                      {roster.map((s) => (
                        <option key={s.person_id} value={String(s.person_id)}>
                          {s.name ?? `学生 ${s.person_id}`}
                        </option>
                      ))}
                    </select>
                  )}
                </label>
                <label className="block space-y-1 text-sm">
                  <span>补选原因</span>
                  <textarea
                    className={fieldClass}
                    rows={3}
                    value={actionReason}
                    onChange={(e) => setActionReason(e.target.value)}
                    placeholder="例如：近期课堂注意力分散，需提前关注"
                  />
                </label>
                <div className="flex justify-end">
                  <Button type="submit" disabled={saving || !manualPersonId}>
                    <PlusCircle className="mr-1 h-4 w-4" />
                    {saving ? '提交中…' : '加入关注队列'}
                  </Button>
                </div>
              </form>
            </>
          ) : modal ? (
            <>
              <DialogHeader>
                <DialogTitle>
                  {modal.kind === 'defer'
                    ? '暂缓关注'
                    : modal.kind === 'verify'
                      ? '核实并移出新增核查'
                      : '记录表扬'}{' '}
                  · {modal.item.name}
                </DialogTitle>
                <DialogDescription>
                  {modal.kind === 'defer'
                    ? '设定暂缓截止日期，到期后若仍有异常将重新提醒；不影响已建档的到期复查。'
                    : modal.kind === 'verify'
                      ? '记录核实说明，将当前新增核查标记为已核实。'
                      : '将同时写入学生档案（奖惩记录）并在「值得表扬」中呈现。'}
                </DialogDescription>
              </DialogHeader>
              {modalError ? <p role="alert" className="text-sm text-rose-700">{modalError}</p> : null}
              <form
                className="space-y-3"
                onSubmit={(e) => {
                  e.preventDefault()
                  void submitQueueAction()
                }}
              >
                {modal.kind === 'defer' ? (
                  <label className="block space-y-1 text-sm">
                    <span>暂缓至</span>
                    <Input
                      type="date"
                      required
                      min={queue?.as_of ?? localTodayIso()}
                      value={deferUntil}
                      onChange={(e) => setDeferUntil(e.target.value)}
                    />
                  </label>
                ) : null}
                <label className="block space-y-1 text-sm">
                  <span>{modal.kind === 'praise' ? '表扬内容' : '说明'}</span>
                  <textarea
                    className={fieldClass}
                    rows={3}
                    required={modal.kind === 'praise'}
                    value={actionReason}
                    onChange={(e) => setActionReason(e.target.value)}
                    placeholder={
                      modal.kind === 'praise'
                        ? '例如：连续两场进步显著，课堂积极参与'
                        : '选填核实或暂缓原因'
                    }
                  />
                </label>
                <div className="flex justify-end">
                  <Button type="submit" disabled={saving}>
                    {saving ? '保存中…' : '确认保存'}
                  </Button>
                </div>
              </form>
            </>
          ) : null}
        </DialogContent>
      </Dialog>
    </Card>
  )
}
