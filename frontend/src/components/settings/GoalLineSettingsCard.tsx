'use client'

/**
 * 目标线设置卡（B4 / #11）。
 *
 * - 目标线按需启用：来源（学校公布 / 教师自定）、指标、好坏方向、适用科目与
 *   人群、学年、有效期、临界带全部随版本保存；修改/停用一律追加新版本，
 *   历史复查可追溯原版本（业务分段不自动升级成个人目标，两套存储互不相通）。
 * - 名单按同一条有效线输出：新进入 / 持续达到 / 恢复达标 / 刚跌出 / 持续未达 /
 *   基线未达 / 不可比；分组总数与适用人数可对账；可转跟进（快照记录原版本）。
 * - 未设目标或全部停用时本卡不产生任何达标/临界名单，成绩导入、趋势与跟进
 *   完全不受影响。
 */

import { allowsGradeScore, goalMetricFields, thresholdError } from '@/lib/goal-line-form'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  AlertCircle,
  ChevronDown,
  ChevronRight,
  History,
  Info,
  Pencil,
  Plus,
  RefreshCw,
  Target,
} from 'lucide-react'

import {
  createGoalFollowUp,
  createGoalLine,
  fetchClasses,
  fetchGoalLineHistory,
  fetchGoalSummary,
  setGoalLineEnabled,
  updateGoalLine,
  type ClassesCatalog,
  type GoalEvaluation,
  type GoalLineItem,
  type GoalLinePayload,
  type GoalLineVersion,
  type GoalMetric,
  type GoalRosterStudent,
  type GoalSource,
  type GoalSummary,
} from '@/lib/api-v1'
import { apiErrorMessage } from '@/components/link/error-text'
import { useWorkspace } from '@/lib/workspace'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { Skeleton } from '@/components/ui/skeleton'

const DASH = '—'

const METRIC_OPTIONS: Array<{ value: GoalMetric; label: string; unit: string; hint: string }> = [
  { value: 'grade_score', label: '等级分', unit: '分', hint: '越大越好（40–70，等于线算达标）' },
  { value: 'percent_rank', label: '年级前百分比', unit: '%', hint: '越小越靠前（前 61% 写 61，等于线算达标）' },
  { value: 'raw_score', label: '原始分', unit: '分', hint: '越大越好（等于线算达标）' },
]

const SOURCE_OPTIONS: Array<{ value: GoalSource; label: string }> = [
  { value: 'school', label: '学校公布' },
  { value: 'teacher', label: '教师自定' },
]

const GROUP_ORDER = [
  'newly_met', 'sustained_met', 'recovered', 'just_fell_out',
  'sustained_below', 'below_baseline', 'not_comparable',
] as const

/** 需要老师介入的分组才提供「转跟进」。 */
const FOLLOWUP_GROUPS = new Set<string>(['just_fell_out', 'sustained_below', 'below_baseline', 'not_comparable'])

const STATE_COLORS: Record<string, string> = {
  met: 'text-success-600',
  critical: 'text-amber-600',
  below: 'text-danger-600',
  not_comparable: 'text-slate-400',
}

interface GoalScope {
  academic_year_id?: number
  class_id?: number
  teaching_class_id?: number
  subject?: string
}

function metricMeta(metric: GoalMetric) {
  return METRIC_OPTIONS.find((o) => o.value === metric) ?? METRIC_OPTIONS[0]
}

function windowLabel(line: GoalLineVersion): string {
  if (!line.valid_from && !line.valid_to) return '不限'
  return `${line.valid_from ?? '…'} ~ ${line.valid_to ?? '…'}`
}

function lineTitle(line: GoalLineVersion): string {
  const meta = metricMeta(line.metric)
  const subject = line.subject ? `${line.subject}·` : ''
  const scope = line.source === 'school' ? '学校公布' : '教师自定'
  return `${scope} ${subject}${meta.label} ${line.line_value}（接近达标范围 ${line.band_width}）`
}

interface FormState {
  metric: GoalMetric
  line_value: string
  band_width: string
  source: GoalSource
  source_note: string
  subject: string
  grade: string
  class_ids: number[]
  valid_from: string
  valid_to: string
}

function emptyForm(): FormState {
  return {
    metric: 'grade_score',
    line_value: '',
    band_width: '0',
    source: 'teacher',
    source_note: '',
    subject: '',
    grade: '',
    class_ids: [],
    valid_from: '',
    valid_to: '',
  }
}

function formFromLine(line: GoalLineVersion): FormState {
  return {
    metric: line.metric,
    line_value: String(line.line_value),
    band_width: String(line.band_width),
    source: line.source,
    source_note: line.source_note ?? '',
    subject: line.subject ?? '',
    grade: line.grade != null ? String(line.grade) : '',
    class_ids: line.class_ids ?? [],
    valid_from: line.valid_from ?? '',
    valid_to: line.valid_to ?? '',
  }
}

export function GoalLineSettingsCard() {
  const { mode, filter, scope, generation } = useWorkspace()
  const scopeQ = useMemo<GoalScope>(() => {
    const q: GoalScope = {}
    if (typeof filter.academic_year_id === 'number') q.academic_year_id = filter.academic_year_id
    if (mode === 'homeroom' && typeof filter.class_id === 'number') q.class_id = filter.class_id
    if (mode === 'teaching' && typeof filter.teaching_class_id === 'number') {
      q.teaching_class_id = filter.teaching_class_id
    }
    if (mode === 'teaching' && scope?.subject) q.subject = scope.subject
    return q
  }, [mode, filter.academic_year_id, filter.class_id, filter.teaching_class_id, scope?.subject])

  const [summary, setSummary] = useState<GoalSummary | null>(null)
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [actionError, setActionError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const [editing, setEditing] = useState<{ mode: 'create' } | { mode: 'edit'; line: GoalLineItem } | null>(null)
  const [form, setForm] = useState<FormState>(emptyForm())
  const [classes, setClasses] = useState<ClassesCatalog | null>(null)

  const [expanded, setExpanded] = useState<string | null>(null)
  const [historyBy, setHistoryBy] = useState<Record<string, GoalLineVersion[]>>({})

  const [followup, setFollowup] = useState<{ lineage: string; student: GoalRosterStudent } | null>(null)
  const [followupMeasures, setFollowupMeasures] = useState('')
  const [followupDate, setFollowupDate] = useState('')

  // 请求代数守卫：切换班级/学年时旧请求若晚到，不得覆盖当前范围的数据
  //（响应一律比对最新请求代数，过期响应直接丢弃）。
  const reqIdRef = useRef(0)
  const reload = useCallback(() => {
    const reqId = ++reqIdRef.current
    setLoading(true)
    setLoadError(null)
    fetchGoalSummary(mode, scopeQ)
      .then((data) => {
        if (reqId !== reqIdRef.current) return
        setSummary(data)
        setActionError(null)
      })
      .catch((err: unknown) => {
        if (reqId !== reqIdRef.current) return
        setLoadError(apiErrorMessage(err))
      })
      .finally(() => {
        if (reqId !== reqIdRef.current) return
        setLoading(false)
      })
  }, [mode, scopeQ])

  useEffect(() => {
    reload()
  }, [reload, generation])

  useEffect(() => {
    if (typeof filter.academic_year_id !== 'number') {
      setClasses(null)
      return
    }
    let cancelled = false
    fetchClasses(filter.academic_year_id)
      .then((c) => {
        if (!cancelled) setClasses(c)
      })
      .catch(() => {
        if (!cancelled) setClasses(null)
      })
    return () => {
      cancelled = true
    }
  }, [filter.academic_year_id, mode])

  const classOptions = useMemo(() => {
    if (!classes) return []
    if (mode === 'homeroom') {
      return (classes.homeroom ? [classes.homeroom] : []).map((c) => ({ id: c.class_id, label: c.label }))
    }
    return classes.teaching.map((c) => ({ id: c.class_id, label: `${c.label}（${c.subject}）` }))
  }, [classes, mode])

  const teachingSubject = mode === 'teaching' ? scope?.subject : null
  const allowGradeScore = allowsGradeScore(form, teachingSubject)
  const metric = form.metric

  function startCreate() {
    setForm(goalMetricFields(emptyForm(), teachingSubject))
    setActionError(null)
    setNotice(null)
    setEditing({ mode: 'create' })
  }

  function startEdit(line: GoalLineItem) {
    setForm(goalMetricFields(formFromLine(line), teachingSubject))
    setActionError(null)
    setNotice(null)
    setEditing({ mode: 'edit', line })
  }

  function changeScope(next: FormState) {
    setForm(goalMetricFields(next, teachingSubject))
  }

  function validateForm(): GoalLinePayload | string {
    const error = thresholdError(form, teachingSubject)
    if (error) return error
    const value = Number(form.line_value)
    const band = Number(form.band_width || '0')
    if (!Number.isFinite(band) || band < 0) return '接近达标范围须为非负数字'
    if (form.valid_from && form.valid_to && form.valid_from > form.valid_to) {
      return '有效期开始不得晚于结束'
    }
    const grade = form.grade ? Number(form.grade) : null
    if (grade != null && ![1, 2, 3].includes(grade)) return '适用年级须为 1/2/3 或不限'
    // 教学域科目固定为当前任教学科；班主任域可选科目（空 = 主三门总分口径）
    const subject = mode === 'teaching' ? (scope?.subject ?? null) : (form.subject?.trim() || null)
    return {
      metric,
      line_value: value,
      band_width: band,
      source: form.source,
      source_note: form.source_note.trim() || null,
      subject,
      grade,
      class_ids: form.class_ids.length ? form.class_ids : null,
      valid_from: form.valid_from || null,
      valid_to: form.valid_to || null,
    }
  }

  async function saveForm() {
    const payload = validateForm()
    if (typeof payload === 'string') {
      setActionError(payload)
      return
    }
    setBusy(true)
    setActionError(null)
    try {
      if (editing?.mode === 'edit') {
        await updateGoalLine(mode, editing.line.id, scopeQ, payload)
        setNotice(`已保存修改（第 ${editing.line.version_no + 1} 次记录，历史记录保留可查）`)
      } else {
        await createGoalLine(mode, scopeQ, payload)
        setNotice('目标线已创建；名单与档案自本线生效期起显示达标变化')
      }
      setEditing(null)
      reload()
    } catch (err: unknown) {
      setActionError(apiErrorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  async function toggleEnabled(line: GoalLineItem, enabled: boolean) {
    if (!enabled) {
      const ok = window.confirm(
        `确认停用「${lineTitle(line)}」？停用后不再产生任何达标或接近达标标签，历史记录保留可查。`,
      )
      if (!ok) return
    }
    setBusy(true)
    setActionError(null)
    try {
      const updated = await setGoalLineEnabled(mode, line.id, scopeQ, enabled)
      setNotice(enabled ? '目标线已启用' : '目标线已停用，名单与档案不再产生临界标签')
      setExpanded(updated.lineage_key)
    } catch (err: unknown) {
      setActionError(apiErrorMessage(err))
    } finally {
      setBusy(false)
      reload()
    }
  }

  async function loadHistory(line: GoalLineItem) {
    try {
      const body = await fetchGoalLineHistory(mode, line.id, scopeQ)
      setHistoryBy((prev) => ({ ...prev, [body.lineage_key]: body.versions }))
    } catch (err: unknown) {
      setActionError(apiErrorMessage(err))
    }
  }

  async function submitFollowup() {
    if (!followup) return
    if (!followupMeasures.trim()) {
      setActionError('请填写跟进措施')
      return
    }
    if (!followupDate) {
      setActionError('请选择复查日期')
      return
    }
    setBusy(true)
    setActionError(null)
    try {
      const result = await createGoalFollowUp(mode, followup.student.person_id, scopeQ, {
        lineage_key: followup.lineage,
        evidence_key: followup.student.evidence_key,
        measures: followupMeasures.trim(),
        review_date: followupDate,
      })
      setNotice(`已转为跟进（记录 #${result.id}），已保留判定时的目标线和历次差距以便复查`)
      setFollowup(null)
      setFollowupMeasures('')
      setFollowupDate('')
    } catch (err: unknown) {
      setActionError(apiErrorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  const enabledEvaluations = (summary?.evaluations ?? []).filter((e) => e.enabled)
  const currentLines = summary?.lines ?? []

  return (
    <Card>
      <CardHeader className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <CardTitle className="flex items-center gap-2">
            <Target className="h-4 w-4 text-brand-500" aria-hidden="true" />
            目标线（可选）
          </CardTitle>
          <CardDescription>
            学校公布或教师自定的目标线：可随时启用或停用，修改后自动保留历史记录。
            未设目标时不产生任何达标名单，成绩导入、趋势与跟进不受影响；
            长期名次分段不会自动变成个人目标。
          </CardDescription>
        </div>
        <div className="flex items-center gap-2 print:hidden">
          <Button type="button" variant="outline" size="sm" onClick={startCreate}>
            <Plus className="h-4 w-4" /> 新建目标线
          </Button>
          <Button type="button" variant="ghost" size="icon" aria-label="刷新目标线" onClick={reload} disabled={busy}>
            <RefreshCw className={`h-4 w-4${loading ? ' animate-spin' : ''}`} />
          </Button>
        </div>
      </CardHeader>
      <CardContent className="space-y-4">
        {notice ? (
          <div role="status" className="rounded-lg border border-success-300 bg-success-50 px-3 py-2 text-sm text-success-600">
            {notice}
          </div>
        ) : null}
        {actionError ? (
          <div role="alert" className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-sm text-amber-800">
            <p className="flex items-start gap-2">
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
              {actionError}
            </p>
          </div>
        ) : null}

        {editing ? (
          <div className="rounded-lg border border-brand-200 bg-brand-50/40 px-3 py-3">
            <p className="text-xs font-medium text-slate-500">
              {editing.mode === 'create' ? '新建目标线' : `修改目标线（将记为第 ${editing.line.version_no + 1} 次记录，旧记录保留）`}
              {mode === 'teaching' && scope?.subject ? ` · 科目固定为当前任教学科：${scope.subject}` : ''}
            </p>
            {editing.mode === 'edit' && editing.line.metric !== metric && (
              <p role="status" className="mt-2 text-sm text-amber-800">
                {editing.line.metric === 'grade_score' && !allowGradeScore
                  ? '当前年级或科目不支持原来的等级分目标。'
                  : '目标指标已更改。'}
                请按{metricMeta(metric).label}重新填写线值。接近达标范围留空表示不设置。
              </p>
            )}
            <div className="mt-2 grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
              <label className="space-y-1 text-xs text-slate-600">
                指标
                <select
                  className="h-9 w-full rounded-md border border-slate-300 bg-white text-sm"
                  value={metric}
                  onChange={(e) => setForm(goalMetricFields(form, teachingSubject, e.target.value as GoalMetric))}
                >
                  {METRIC_OPTIONS.filter(o => allowGradeScore || o.value !== 'grade_score').map((o) => (
                    <option key={o.value} value={o.value}>{o.label}</option>
                  ))}
                </select>
                <span className="block text-[10px] text-slate-400">
                  {metricMeta(metric).hint}
                </span>
              </label>
              {mode === 'homeroom' ? (
                <label className="space-y-1 text-xs text-slate-600">
                  适用科目（留空表示主三门总分）
                  <Input className="h-9" value={form.subject} maxLength={32} placeholder="如：数学"
                    onChange={(e) => changeScope({ ...form, subject: e.target.value })} />
                </label>
              ) : null}
              <label className="space-y-1 text-xs text-slate-600">
                线值
                <Input type="number" step="0.01" min="0" className="h-9" required value={form.line_value}
                  onChange={(e) => setForm({ ...form, line_value: e.target.value })} />
              </label>
              <label className="space-y-1 text-xs text-slate-600">
                接近达标范围（同单位，0=不设）
                <Input type="number" step="0.01" min="0" className="h-9" value={form.band_width}
                  onChange={(e) => setForm({ ...form, band_width: e.target.value })} />
                <span className="block text-[10px] text-slate-400">未达标但距目标线不超过此范围，记为「接近达标」</span>
              </label>
              <label className="space-y-1 text-xs text-slate-600">
                来源
                <select
                  className="h-9 w-full rounded-md border border-slate-300 bg-white text-sm"
                  value={form.source}
                  onChange={(e) => setForm({ ...form, source: e.target.value as GoalSource })}
                >
                  {SOURCE_OPTIONS.map((o) => (
                    <option key={o.value} value={o.value}>{o.label}</option>
                  ))}
                </select>
              </label>
              <label className="space-y-1 text-xs text-slate-600">
                来源说明（如学校文件名）
                <Input className="h-9" value={form.source_note} maxLength={200}
                  onChange={(e) => setForm({ ...form, source_note: e.target.value })} />
              </label>
              <label className="space-y-1 text-xs text-slate-600">
                适用年级
                <select
                  className="h-9 w-full rounded-md border border-slate-300 bg-white text-sm"
                  value={form.grade}
                  onChange={(e) => changeScope({ ...form, grade: e.target.value })}
                >
                  <option value="">不限</option>
                  <option value="1">高一</option>
                  <option value="2">高二</option>
                  <option value="3">高三</option>
                </select>
              </label>
              <label className="space-y-1 text-xs text-slate-600">
                有效期起
                <Input type="date" className="h-9" value={form.valid_from}
                  onChange={(e) => setForm({ ...form, valid_from: e.target.value })} />
              </label>
              <label className="space-y-1 text-xs text-slate-600">
                有效期止
                <Input type="date" className="h-9" value={form.valid_to}
                  onChange={(e) => setForm({ ...form, valid_to: e.target.value })} />
              </label>
            </div>
            <div className="mt-2">
              <p className="text-xs text-slate-600">适用人群（不选 = 当前范围全部学生）</p>
              <div className="mt-1 flex flex-wrap gap-2">
                {classOptions.length === 0 ? (
                  <span className="text-xs text-slate-400">班级目录不可用，按当前范围全部学生生效</span>
                ) : (
                  classOptions.map((c) => {
                    const checked = form.class_ids.includes(c.id)
                    return (
                      <label key={c.id} className="flex items-center gap-1.5 rounded-md border border-slate-200 bg-white px-2 py-1 text-xs">
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={() => setForm({
                            ...form,
                            class_ids: checked
                              ? form.class_ids.filter((id) => id !== c.id)
                              : [...form.class_ids, c.id],
                          })}
                        />
                        {c.label}
                      </label>
                    )
                  })
                )}
              </div>
            </div>
            <div className="mt-3 flex gap-2">
              <Button type="button" size="sm" onClick={() => void saveForm()} disabled={busy || !form.line_value.trim()}>
                保存{editing.mode === 'edit' ? '修改' : ''}
              </Button>
              <Button type="button" variant="outline" size="sm" onClick={() => setEditing(null)} disabled={busy}>
                取消
              </Button>
            </div>
          </div>
        ) : null}

        {loading ? (
          <Skeleton className="h-24 w-full" />
        ) : loadError ? (
          <div className="flex flex-col items-center gap-3 py-6 text-center">
            <AlertCircle className="h-8 w-8 text-amber-400" />
            <p className="text-sm text-slate-600">{loadError}</p>
            <Button variant="outline" size="sm" onClick={reload}>重试</Button>
          </div>
        ) : (
          <>
            {currentLines.length === 0 ? (
              <div className="rounded-lg border border-dashed border-slate-200 px-3 py-6 text-center">
                <p className="text-sm text-slate-600">当前范围未设目标线：档案与趋势完整显示历次原值、近期水平、方向和反复。</p>
                <p className="mt-1 text-xs text-slate-400">需要跨线对比时再启用目标线；不要求每名学生设目标。</p>
              </div>
            ) : (
              <div className="space-y-2">
                {currentLines.map((line) => {
                  const evaluation = enabledEvaluations.find((e) => e.lineage_key === line.lineage_key)
                  const isOpen = expanded === line.lineage_key
                  return (
                    <div key={line.lineage_key} className="rounded-lg border border-slate-200">
                      <div className="flex flex-wrap items-center gap-2 px-3 py-2">
                        <button
                          type="button"
                          className="flex items-center gap-1 text-sm text-slate-600"
                          aria-expanded={isOpen}
                          onClick={() => {
                            const next = isOpen ? null : line.lineage_key
                            setExpanded(next)
                            if (next && !historyBy[line.lineage_key]) void loadHistory(line)
                          }}
                        >
                          {isOpen ? <ChevronDown className="h-4 w-4" /> : <ChevronRight className="h-4 w-4" />}
                          展开名单与历史
                        </button>
                        <span className="text-sm font-medium text-slate-900">{lineTitle(line)}</span>
                        <Badge variant={line.enabled ? 'secondary' : 'outline'}>
                          {line.enabled ? '启用中' : '已停用'}
                        </Badge>
                        <Badge variant="outline" className="text-xs font-normal">v{line.version_no}</Badge>
                        <span className="text-xs text-slate-400">有效期 {windowLabel(line)} · 第 {line.history_count ?? 1} 版历史</span>
                        <span className="flex-1" />
                        <div className="flex items-center gap-1 print:hidden">
                          <Button type="button" variant="outline" size="sm" onClick={() => startEdit(line)} disabled={busy || !line.enabled}>
                            <Pencil className="h-3.5 w-3.5" /> 修改
                          </Button>
                          <Button
                            type="button"
                            variant="outline"
                            size="sm"
                            onClick={() => void toggleEnabled(line, !line.enabled)}
                            disabled={busy}
                          >
                            {line.enabled ? '停用' : '启用'}
                          </Button>
                        </div>
                      </div>

                      {isOpen ? (
                        <div className="border-t border-slate-100 px-3 py-3">
                          {(historyBy[line.lineage_key] ?? []).length > 0 ? (
                            <div className="mb-3">
                              <p className="flex items-center gap-1 text-xs font-medium text-slate-500">
                                <History className="h-3.5 w-3.5" /> 修改历史（复查时可查看当时的目标线）
                              </p>
                              <ul className="mt-1 space-y-1">
                                {(historyBy[line.lineage_key] ?? []).map((v) => (
                                  <li key={v.id} className="rounded-md border border-slate-100 bg-slate-50 px-2 py-1 text-xs text-slate-600">
                                    v{v.version_no} · {metricMeta(v.metric).label} {v.line_value} · 接近达标范围 {v.band_width} · {v.source === 'school' ? '学校公布' : '教师自定'} · 有效期 {windowLabel(v)} · {v.enabled ? '启用' : '停用'} · {v.created_at?.slice(0, 19).replace('T', ' ') ?? DASH}
                                  </li>
                                ))}
                              </ul>
                            </div>
                          ) : (
                            <p className="mb-3 text-xs text-slate-400">历史版本加载中…</p>
                          )}

                          {evaluation ? (
                            <div className="space-y-3">
                              <div className="flex flex-wrap items-center gap-2 text-xs text-slate-500">
                                <Badge variant="secondary">适用人数 {evaluation.applicable_n}</Badge>
                                <Badge variant="outline">线内适用 {evaluation.population_n}</Badge>
                                {evaluation.excluded_population.n > 0 ? (
                                  <Badge variant="outline" className="text-amber-700">
                                    参照人群不符 {evaluation.excluded_population.n}
                                  </Badge>
                                ) : null}
                                <span className={evaluation.counts_total === evaluation.applicable_n ? '' : 'text-danger-600'}>
                                  分组合计 {evaluation.counts_total} {evaluation.counts_total === evaluation.applicable_n ? '= 适用人数，可对账' : '≠ 适用人数，请核对'}
                                </span>
                              </div>
                              {GROUP_ORDER.map((key) => {
                                const group = evaluation.groups[key]
                                if (!group || group.n === 0) return null
                                const actionable = FOLLOWUP_GROUPS.has(key)
                                return (
                                  <div key={key} className="rounded-lg border border-slate-100">
                                    <p className="px-2 py-1 text-xs font-medium text-slate-700">
                                      {group.label} · {group.n} 人
                                    </p>
                                    <ul className="divide-y divide-slate-50">
                                      {group.students.map((s) => (
                                        <li key={s.person_id} className="flex flex-wrap items-center gap-2 px-2 py-1.5 text-xs">
                                          <span className="font-medium text-slate-800">{s.name ?? DASH}</span>
                                          {s.alias ? <span className="text-slate-400">{s.alias}</span> : null}
                                          {s.migration ? (
                                            <Badge variant="secondary" className="text-[10px]">
                                              {s.migration.label}
                                              {s.migration.streak_n > 1 ? ` ${s.migration.streak_n} 场` : ''}
                                            </Badge>
                                          ) : null}
                                          {s.group_reason ? (
                                            <span className="text-slate-400">{s.group_reason}</span>
                                          ) : null}
                                          <span className="flex flex-wrap gap-1">
                                            {s.distances.slice(-4).map((p) => (
                                              <span
                                                key={`${s.person_id}-${p.exam_key}`}
                                                className={`rounded border border-slate-100 bg-slate-50 px-1.5 py-0.5 ${STATE_COLORS[p.state] ?? ''}`}
                                                title={p.reason ?? p.distance_text ?? ''}
                                              >
                                                {p.exam_name} {p.distance_text ?? p.reason ?? DASH}
                                              </span>
                                            ))}
                                          </span>
                                          <span className="flex-1" />
                                          {actionable ? (
                                            <Button
                                              type="button"
                                              variant="outline"
                                              size="sm"
                                              className="h-7 text-xs"
                                              onClick={() => {
                                                setFollowup({ lineage: evaluation.lineage_key, student: s })
                                                setFollowupMeasures('')
                                                const tomorrow = new Date()
                                                tomorrow.setDate(tomorrow.getDate() + 7)
                                                setFollowupDate(tomorrow.toISOString().slice(0, 10))
                                              }}
                                            >
                                              转跟进
                                            </Button>
                                          ) : null}
                                        </li>
                                      ))}
                                    </ul>
                                  </div>
                                )
                              })}
                            </div>
                          ) : (
                            <p className="text-xs text-slate-400">
                              本线已停用：不再产生达标名单；历史记录可在上方查看。
                            </p>
                          )}
                        </div>
                      ) : null}
                    </div>
                  )
                })}
              </div>
            )}

            {followup ? (
              <div className="rounded-lg border border-brand-200 bg-brand-50/40 px-3 py-3">
                <p className="text-xs font-medium text-slate-700">
                  转跟进：{followup.student.name ?? DASH}
                  {followup.student.migration ? `（${followup.student.migration.label}）` : ''}
                </p>
                <div className="mt-2 grid gap-3 sm:grid-cols-3">
                  <label className="space-y-1 text-xs text-slate-600 sm:col-span-2">
                    跟进措施
                    <Input className="h-9" value={followupMeasures} maxLength={2000}
                      onChange={(e) => setFollowupMeasures(e.target.value)} />
                  </label>
                  <label className="space-y-1 text-xs text-slate-600">
                    复查日期
                    <Input type="date" className="h-9" value={followupDate}
                      onChange={(e) => setFollowupDate(e.target.value)} />
                  </label>
                </div>
                <p className="mt-1 text-[10px] text-slate-400">
                  转跟进时会自动保留判定时的目标线和历次差距，方便后续复查。
                </p>
                <div className="mt-2 flex gap-2">
                  <Button type="button" size="sm" onClick={() => void submitFollowup()} disabled={busy}>确认转跟进</Button>
                  <Button type="button" variant="outline" size="sm" onClick={() => setFollowup(null)} disabled={busy}>取消</Button>
                </div>
              </div>
            ) : null}

            <div className="rounded-lg border border-dashed border-slate-200 px-3 py-3">
              <p className="flex items-start gap-2 text-xs text-slate-500">
                <Info className="mt-0.5 h-3.5 w-3.5 shrink-0 text-brand-500" aria-hidden="true" />
                {summary?.boundary_note ?? '规则：达到或超过目标线即算达标；未达标但差值在设定范围内的记为「接近达标」。'}
              </p>
            </div>
          </>
        )}
      </CardContent>
    </Card>
  )
}
