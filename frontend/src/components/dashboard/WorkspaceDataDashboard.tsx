'use client'

import Link from 'next/link'
import { useRouter } from 'next/navigation'
import { useEffect, useMemo, useRef, useState } from 'react'
import {
  AlertCircle,
  ArrowRight,
  BookOpenCheck,
  CalendarDays,
  CheckCircle2,
  ClipboardCheck,
  FileSpreadsheet,
  RefreshCw,
  TrendingUp,
  UserRoundSearch,
  Users,
} from 'lucide-react'
import {
  Bar,
  BarChart,
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'

import {
  fetchHomeroomStats,
  fetchHomeroomFocus,
  fetchTeachingClassCompare,
  fetchTeachingStats,
  homeworkDashboard,
  homeworkCurrentSemester,
  homeworkWarnings,
  listExams,
  patchFollowUp,
  patchNote,
  type ExamSummary,
  type HomeroomStatsResponse,
  type TeachingClassCompareItem,
  type TeachingStatsResponse,
  type WorkspaceMode,
  type CurrentSemester,
} from '@/lib/api-v1'
import {
  buildHomeroomDashboardOptions,
  buildHomeroomDashboardSeries,
  buildScopePreferenceKey,
  buildTeachingDashboardOptions,
  buildTeachingDashboardSeries,
  formatMetricValue,
  loadRememberedMetric,
  NO_GRADE_RANK_INFERENCE_NOTE,
  RANKLESS_TOTAL_TYPES,
  saveRememberedMetric,
  TIE_RULE_MIN_RANK,
  type ComparableMetricOption,
  type ComparableSeries,
  type HomeroomDashboardPointMeta,
  type TeachingDashboardPointMeta,
} from '@/lib/comparable-series'
import {
  notifyFollowUpChanged,
  subscribeFollowUpChanged,
  type FollowUpFilterKey,
  type FollowUpSectionSummary,
} from '@/lib/follow-up-sync'
import {
  TEACHING_FOLLOW_UPS_ENDPOINT,
  researchGet,
  type FollowUpRecord,
  type FollowUps,
} from '@/components/research/focus-api'
import { useWorkspace } from '@/lib/workspace'
import { analysisScopeQuery, formatScore, sortExamsDesc } from '@/components/scores/shared'
import { homeworkScopeQuery } from '@/components/homework/shared'
import { ClassScopePicker } from '@/components/ClassScopePicker'
import WeeklyFocusCard from '@/components/WeeklyFocusCard'
import { TeachingAttention } from './TeachingAttention'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { MoreToggle } from '@/components/ui/more-toggle'
import { CardFoldToggle, useCardFold } from '@/components/dashboard/card-fold'
import { Skeleton } from '@/components/ui/skeleton'

interface TrendDatum {
  /** 展示用考试名（tooltip/单点文案）。 */
  exam: string
  /** 定位键（exam_key ?? exam_name）：点击趋势点跳成绩页用它，同名不同场可区分。 */
  examKey: string
  date: string
  value: number | null
  displayValue?: string
  missingReason?: string | null
  breakReason?: string | null
}

/** 考试定位键：exam_key（"event:N" 稳定编号）优先，legacy 数据回退 exam_name；
 * 后端 filter_exam 两种口径都认。 */
function examKeyOf(exam: ExamSummary): string {
  return exam.exam_key ?? exam.exam_name
}

function ClickableTrendDot({
  cx,
  cy,
  payload,
  value,
  onOpen,
}: {
  cx?: number
  cy?: number
  payload?: TrendDatum
  value?: number | null
  onOpen: (exam: string) => void
}) {
  if (cx == null || cy == null || value == null || payload?.examKey == null) return <g />
  return (
    <circle
      cx={cx}
      cy={cy}
      r={5}
      fill="#fff"
      stroke="#1f7fd6"
      strokeWidth={2}
      className="cursor-pointer"
      role="button"
      aria-label={`查看${payload.exam}`}
      onClick={() => onOpen(payload.examKey)}
    />
  )
}

interface FocusStudent {
  id: string
  name: string
  value: string
  reason: string
}

interface DashboardData {
  exams: ExamSummary[]
  recentExams: ExamSummary[]
  latestHomeroom: HomeroomStatsResponse | null
  latestTeaching: TeachingStatsResponse | null
  historyHomeroom: Array<HomeroomStatsResponse | null>
  historyTeaching: Array<TeachingStatsResponse | null>
  focus: FocusStudent[]
  compare: TeachingClassCompareItem[]
  homework: Array<{ label: string; assignments: number }>
  warnings: Array<{
    id: string
    name: string
    kind: 'missing' | 'quality' | 'forgot'
    summary: string
    missing: number
    streak: number | null
    streakBasis: string
    streakLabel: string | null
  }>
  warningTotal: number
}

const EMPTY_DATA: DashboardData = {
  exams: [],
  recentExams: [],
  latestHomeroom: null,
  latestTeaching: null,
  historyHomeroom: [],
  historyTeaching: [],
  focus: [],
  compare: [],
  homework: [],
  warnings: [],
  warningTotal: 0,
}

function examIsInSemester(examDate: string | null, semester: CurrentSemester): boolean {
  if (!examDate) return false
  const start = examDate.length === 7 ? `${examDate}-01` : examDate.slice(0, 10)
  const end = examDate.length === 7 ? `${examDate}-31` : examDate.slice(0, 10)
  return end >= semester.start_date && start <= semester.end_date
}

function MetricCard({
  label,
  value,
  note,
  icon: Icon,
  tone = 'blue',
  href,
}: {
  label: string
  value: string
  note: string
  icon: typeof Users
  tone?: 'blue' | 'cyan' | 'amber' | 'green'
  href?: string
}) {
  const tones = {
    blue: 'from-[#1f7fd6] to-[#155ca8]',
    cyan: 'from-[#22b7d9] to-[#1687bb]',
    amber: 'from-[#f0a83a] to-[#d7791f]',
    green: 'from-[#39a97b] to-[#21845f]',
  }
  const cardContent = (
    <Card className={`relative overflow-hidden ${href ? 'transition-all duration-200 hover:-translate-y-0.5 hover:shadow-md cursor-pointer border-slate-300/80 group' : ''}`}>
      <div className={`absolute inset-x-0 top-0 h-1 bg-gradient-to-r ${tones[tone]}`} />
      <CardContent className="py-5">
        <div className="flex items-center justify-between gap-3">
          <div className="text-sm font-medium text-slate-500 group-hover:text-slate-700">{label}</div>
          <span className="grid h-8 w-8 place-items-center rounded-lg bg-slate-50 text-brand-600 group-hover:bg-brand-50">
            <Icon className="h-4 w-4" />
          </span>
        </div>
        <div className="mt-2 text-3xl font-semibold tracking-tight text-slate-900 tabular-nums">{value}</div>
        <p className="mt-1 text-xs text-slate-400">{note}</p>
      </CardContent>
    </Card>
  )
  if (href) {
    return (
      <Link href={href} className="block focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-500 rounded-xl">
        {cardContent}
      </Link>
    )
  }
  return cardContent
}

function TeachingFollowUpSummary({
  scopeQuery,
  reloadToken,
}: {
  scopeQuery: { academic_year_id?: number; teaching_class_id?: number; subject?: string }
  reloadToken: number
}) {
  const [follow, setFollow] = useState<FollowUpSectionSummary | null>(null)
  const [asOf, setAsOf] = useState<string>('')
  const [activeFilter, setActiveFilter] = useState<FollowUpFilterKey | null>(null)
  const [listData, setListData] = useState<FollowUps | null>(null)
  const [listLoading, setListLoading] = useState(false)
  const [listError, setListError] = useState<string | null>(null)
  const [listRetry, setListRetry] = useState(0)
  const [actionError, setActionError] = useState<string | null>(null)
  const [busyId, setBusyId] = useState<number | null>(null)
  const [syncNonce, setSyncNonce] = useState(0)
  const listSeqRef = useRef(0)

  useEffect(() => subscribeFollowUpChanged(() => setSyncNonce((n) => n + 1)), [])

  useEffect(() => {
    let cancelled = false
    const params = new URLSearchParams()
    if (typeof scopeQuery.academic_year_id === 'number') {
      params.set('academic_year_id', String(scopeQuery.academic_year_id))
    }
    if (typeof scopeQuery.teaching_class_id === 'number') {
      params.set('teaching_class_id', String(scopeQuery.teaching_class_id))
    }
    if (scopeQuery.subject) {
      params.set('subject', scopeQuery.subject)
    }
    fetch(`/api/v1/teaching/diagnosis/action-summary?${params.toString()}`, {
      cache: 'no-store',
      headers: { Accept: 'application/json' },
    })
      .then((res) => (res.ok ? res.json() : null))
      .then((body) => {
        if (cancelled || !body?.sections?.follow_ups) return
        setFollow(body.sections.follow_ups as FollowUpSectionSummary)
        setAsOf(typeof body.as_of === 'string' ? body.as_of : '')
      })
      .catch(() => {
        if (!cancelled) setFollow(null)
      })
    return () => {
      cancelled = true
    }
  }, [scopeQuery.academic_year_id, scopeQuery.teaching_class_id, scopeQuery.subject, reloadToken, syncNonce])

  useEffect(() => {
    if (!activeFilter) {
      listSeqRef.current += 1
      setListData(null)
      setListError(null)
      setListLoading(false)
      return
    }
    const seq = ++listSeqRef.current
    const abort = new AbortController()
    setListData(null)
    setListError(null)
    setListLoading(true)
    researchGet<FollowUps>(
      TEACHING_FOLLOW_UPS_ENDPOINT,
      { ...scopeQuery, filter: activeFilter },
      abort.signal,
    )
      .then((res) => {
        if (seq !== listSeqRef.current) return
        setListData(res)
        setListError(null)
        setListLoading(false)
      })
      .catch((err: unknown) => {
        if (abort.signal.aborted || seq !== listSeqRef.current) return
        setListData(null)
        setListError(err instanceof Error ? err.message : '复查明细加载失败，请重试')
        setListLoading(false)
      })
    return () => {
      listSeqRef.current += 1
      abort.abort()
    }
  }, [
    activeFilter,
    scopeQuery.academic_year_id,
    scopeQuery.teaching_class_id,
    scopeQuery.subject,
    reloadToken,
    syncNonce,
    listRetry,
  ])

  async function toggleStatus(record: FollowUpRecord) {
    if (busyId != null) return
    const isOpen = record.record_status === 'open'
    setBusyId(record.id)
    setActionError(null)
    try {
      if (record.record_kind === 'reminder') {
        await patchNote('teaching', record.id, { follow_up_done: isOpen ? 1 : 0 }, scopeQuery)
      } else {
        await patchFollowUp('teaching', record.id, { status: isOpen ? 'done' : 'open' }, scopeQuery)
      }
      notifyFollowUpChanged()
    } catch (err: unknown) {
      setActionError(err instanceof Error ? err.message : '状态更新失败，请重试')
    } finally {
      setBusyId(null)
    }
  }

  if (!follow) return null

  const buttons: Array<[FollowUpFilterKey, string, number, string]> = [
    ['due', '到期未关闭', follow.due_n, 'bg-amber-100 text-amber-900'],
    ['due_ready', '已有新结果', follow.due_ready_n, 'bg-emerald-100 text-emerald-800'],
    ['due_pending', '暂不可评', follow.due_pending_n, 'bg-slate-200/80 text-slate-700'],
    ['overdue', '已逾期', follow.overdue_n, 'border border-rose-200 bg-white text-rose-700'],
    ['today', '今天', follow.today_n, 'border border-amber-200 bg-white text-amber-800'],
    ['next_7d', '未来 7 天', follow.next_7d_n, 'border border-sky-200 bg-white text-brand-700'],
    ['open', '全部未关闭', follow.open_n, 'border border-slate-200 bg-white text-slate-700'],
  ]

  return (
    <Card data-testid="teaching-followup-summary">
      <CardContent className="space-y-2.5 py-4">
        <div className="flex flex-wrap items-center gap-1.5 text-xs">
          <span className="font-medium text-slate-700">到期复查与跟进：</span>
          {buttons.map(([key, label, count, toneClass]) => (
            <button
              key={key}
              type="button"
              data-testid={`teaching-followup-pill-${key}`}
              aria-pressed={activeFilter === key}
              onClick={() => setActiveFilter((prev) => (prev === key ? null : key))}
              className={`rounded-full px-2.5 py-1 font-medium transition-opacity ${toneClass} ${activeFilter === key ? 'ring-2 ring-brand-500' : 'hover:opacity-85'}`}
            >
              {label} {count}
            </button>
          ))}
          {follow.undated_n > 0 ? (
            <button
              type="button"
              data-testid="teaching-followup-pill-undated"
              aria-pressed={activeFilter === 'undated'}
              onClick={() => setActiveFilter((prev) => (prev === 'undated' ? null : 'undated'))}
              className={`rounded-full border border-slate-200 bg-white px-2.5 py-1 text-slate-500 ${activeFilter === 'undated' ? 'ring-2 ring-brand-500' : ''}`}
            >
              未设复查日 {follow.undated_n}
            </button>
          ) : null}
          <span className="text-slate-300">|</span>
          <button
            type="button"
            data-testid="teaching-followup-pill-past_7d_due"
            aria-pressed={activeFilter === 'past_7d_due'}
            onClick={() => setActiveFilter((prev) => (prev === 'past_7d_due' ? null : 'past_7d_due'))}
            className={`rounded-full border border-dashed border-slate-300 bg-white px-2.5 py-1 text-slate-600 ${activeFilter === 'past_7d_due' ? 'ring-2 ring-brand-500' : ''}`}
          >
            独立回顾·过去 7 天到期 {follow.past_7d_due_n}
          </button>
        </div>
        {follow.units ? (
          <p className="text-[11px] text-slate-500">
            按记录 ID 去重：普通提醒 {follow.units.reminders.open_n} 条 · 干预 {follow.units.interventions.open_n} 条 · 子目标 {follow.units.targets.open_n}/{follow.units.targets.total_n} 项 · 涉及 {follow.units.persons.open_n} 人{asOf ? ` · 截至 ${asOf}` : ''}
          </p>
        ) : null}
        {activeFilter ? (
          <div data-testid="teaching-followup-drawer" className="rounded-lg border border-slate-100 bg-slate-50/70 p-3">
            {actionError ? (
              <p role="alert" className="mb-2 text-xs text-rose-700">{actionError}</p>
            ) : null}
            {listLoading ? (
              <p className="text-xs text-slate-500">正在加载复查明细…</p>
            ) : listError ? (
              <div role="alert" className="flex items-center justify-between gap-2 text-xs text-amber-800">
                <span>{listError}</span>
                <button
                  type="button"
                  onClick={() => setListRetry((n) => n + 1)}
                  className="shrink-0 underline hover:text-amber-950"
                >
                  重试
                </button>
              </div>
            ) : !listData || listData.records.length === 0 ? (
              <p className="text-xs text-slate-500">当前筛选下暂无跟进记录。</p>
            ) : (
              <ul className="divide-y divide-slate-200/70 text-xs">
                {listData.records.map((record) => (
                  <li key={record.id} data-record-id={record.id} className="flex flex-wrap items-center justify-between gap-2 py-2">
                    <div className="min-w-0 space-y-0.5">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <Link href={`/student/${record.person_id}?ws=teaching`} className="font-semibold text-brand-700 hover:underline">
                          {record.name ?? `学生 ${record.person_id}`}
                        </Link>
                        <span className="rounded bg-white px-1.5 py-0.5 text-[10px] text-slate-600">
                          {record.record_kind === 'reminder' ? '普通提醒' : '干预记录'}
                        </span>
                        <span className="text-slate-400">#{record.id}</span>
                        <span className="text-slate-500">复查：{record.review_date || '未设定'}</span>
                        <span className="text-slate-500">{record.contrast.status === 'ready' ? '已有新结果' : '暂不可评'}</span>
                      </div>
                      <p className="truncate text-slate-600">{record.problem || record.measures || record.follow_up || record.content}</p>
                    </div>
                    {record.in_current_roster ? (
                      <button
                        type="button"
                        disabled={busyId === record.id}
                        onClick={() => void toggleStatus(record)}
                        className="rounded border border-slate-200 bg-white px-2 py-1 text-xs text-slate-700 hover:bg-slate-100 disabled:opacity-50"
                      >
                        {busyId === record.id ? '处理中…' : record.record_status === 'open' ? '结案关闭' : '重新打开'}
                      </button>
                    ) : null}
                  </li>
                ))}
              </ul>
            )}
          </div>
        ) : null}
      </CardContent>
    </Card>
  )
}

export function WorkspaceDataDashboard({ mode }: { mode: WorkspaceMode }) {
  const router = useRouter()
  const { filter, setFilter, scope, scopeError, scopeLoading, generation, switching } = useWorkspace()
  const [data, setData] = useState<DashboardData | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [nonce, setNonce] = useState(0)
  const [currentSemester, setCurrentSemester] = useState<CurrentSemester | null>(null)
  const [selectedMetricId, setSelectedMetricId] = useState<string | null>(null)
  const requestRef = useRef(0)
  const lastPrefScopeRef = useRef<string | null>(null)
  // 列表折叠状态：空态视图与主视图是两个条件分支，状态统一提升到本组件顶层（hooks 规则），
  // 收起默认条数由渲染层控制（重点关注 6/3 条、需关注学生 8 人），数据层保留全量。
  const [warningsEmptyExpanded, setWarningsEmptyExpanded] = useState(false)
  const [warningsExpanded, setWarningsExpanded] = useState(false)
  const [focusExpanded, setFocusExpanded] = useState(false)
  // 卡片级折叠（本地记忆）：空态/常态两个分支的「重点关注」是同一逻辑卡，共用一键
  const trendFold = useCardFold(`${mode}:trend`)
  const subjectFold = useCardFold(`${mode}:subject-latest`)
  const focusFold = useCardFold(`${mode}:focus-students`)
  const warningsFold = useCardFold(`${mode}:homework-warnings`)

  useEffect(() => subscribeFollowUpChanged(() => setNonce((value) => value + 1)), [])

  useEffect(() => {
    homeworkCurrentSemester()
      .then((semester) => {
        setCurrentSemester(semester)
        if (filter.academic_year_id !== semester.academic_year_id) {
          setFilter({
            academic_year_id: semester.academic_year_id,
            term_id: undefined,
            ...(mode === 'teaching'
              ? { teaching_class_id: 'all' as const }
              : { class_id: undefined }),
          })
        }
      })
      .catch((reason: unknown) => {
        setError(reason instanceof Error ? reason.message : '当前学期加载失败')
      })
  }, [mode, nonce, filter.academic_year_id, setFilter])

  const analysisQ = useMemo(() => {
    const q = analysisScopeQuery(filter)
    if (!currentSemester) return q
    const sameYear = filter.academic_year_id === currentSemester.academic_year_id
    return {
      ...q,
      academic_year_id: currentSemester.academic_year_id,
      term_id: undefined,
      class_id: sameYear ? q.class_id : undefined,
      teaching_class_id: sameYear ? q.teaching_class_id : undefined,
    }
  }, [filter, currentSemester])
  const homeworkQ = useMemo(() => {
    const q = homeworkScopeQuery(filter)
    if (!currentSemester) return q
    const sameYear = filter.academic_year_id === currentSemester.academic_year_id
    return {
      ...q,
      academic_year_id: currentSemester.academic_year_id,
      class_id: sameYear ? q.class_id : undefined,
      teaching_class_id: sameYear ? q.teaching_class_id : undefined,
    }
  }, [filter, currentSemester])

  useEffect(() => {
    const request = ++requestRef.current
    if (!currentSemester) return
    const semester = currentSemester
    setData(null)
    setError(null)

    async function load() {
      // 成绩与作业是两个独立证据源：当前学年没有考试时也必须加载作业，
      // 不能让考试空态吞掉已经迁移的缺交历史。
      const [examResult, hw, warning] = await Promise.all([
        listExams(mode, analysisQ),
        homeworkDashboard(mode, homeworkQ, 'month').catch(() => ({ groups: [] })),
        homeworkWarnings(mode, { ...homeworkQ, min_missing: 1, min_streak: 2 }).catch(() => ({ students: [], quality: [], forgot: [] })),
      ])
      if (request !== requestRef.current) return
      const exams = sortExamsDesc(examResult.exams ?? []).filter((exam) => examIsInSemester(exam.exam_date, semester))
      const homeworkData = (hw.groups ?? []).map((group) => ({
        label: group.label.slice(0, 7),
        assignments: group.assignments,
      }))
      // 数据层保留全量；渲染层按「重点关注卡」的默认条数折叠展示
      const warningData = (warning.students ?? []).map((student) => ({
        id: String(student.person_id),
        name: student.name ?? '未命名学生',
        kind: 'missing' as const,
        summary: `累计缺交 ${String(student.missing_count)} 次 · 连续 ${String(student.current_streak ?? 0)} 次`,
        missing: student.missing_count,
        streak: student.current_streak,
        streakBasis: student.streak_basis,
        streakLabel: student.streak_subject ?? student.streak_homework_type ?? null,
      }))
      const qualityWarnings = (warning.quality ?? []).map((student) => ({
        id: `quality:${String(student.person_id)}`,
        name: student.name ?? '未命名学生',
        kind: 'quality' as const,
        summary: `连续负面评价 ${String(student.count)} 次`,
        missing: 0, streak: null, streakBasis: 'quality', streakLabel: null,
      }))
      const forgotWarnings = (warning.forgot ?? []).map((student) => ({
        id: `forgot:${String(student.person_id)}`,
        name: student.name ?? '未命名学生',
        kind: 'forgot' as const,
        summary: `忘带 ${String(student.count)} 次`,
        missing: 0, streak: null, streakBasis: 'forgot', streakLabel: null,
      }))
      const allWarnings = [...warningData, ...qualityWarnings, ...forgotWarnings]

      if (exams.length === 0) {
        setData({
          ...EMPTY_DATA,
          exams: [],
          homework: homeworkData,
          warnings: allWarnings,
          warningTotal: allWarnings.length,
        })
        return
      }

      const latest = exams[0]
      const recent = exams.slice(0, 7).reverse()
      const [latestStats, latestFocus, compare, ...historyStats] = await Promise.all([
        mode === 'homeroom'
          ? fetchHomeroomStats(examKeyOf(latest), analysisQ)
          : fetchTeachingStats(examKeyOf(latest), analysisQ),
        mode === 'homeroom'
          ? fetchHomeroomFocus(examKeyOf(latest), analysisQ).catch(() => null)
          : Promise.resolve(null),
        mode === 'teaching'
          ? fetchTeachingClassCompare(examKeyOf(latest), analysisQ).catch(() => ({ classes: [] }))
          : Promise.resolve({ classes: [] }),
        ...recent.map((exam) =>
          mode === 'homeroom'
            ? fetchHomeroomStats(examKeyOf(exam), analysisQ).catch(() => null)
            : fetchTeachingStats(examKeyOf(exam), analysisQ).catch(() => null),
        ),
      ])
      if (request !== requestRef.current) return

      let focus: FocusStudent[] = []
      if (mode === 'homeroom') {
        // 数据层保留全量；渲染层统一按前 8 人折叠展示
        focus = (latestFocus?.students ?? []).map((student) => ({
          id: String(student.person_id),
          name: student.name ?? '未命名学生',
          value: student.xueji_rank == null ? '—' : `第 ${String(student.xueji_rank)} 名`,
          reason: student.issues.join('、'),
        }))
      }

      const historyHomeroom =
        mode === 'homeroom'
          ? historyStats.map((s) => (s && 'totals' in s ? s : null))
          : []
      const historyTeaching =
        mode === 'teaching'
          ? historyStats.map((s) => (s && 'subject' in s ? s : null))
          : []

      setData({
        exams,
        recentExams: recent,
        latestHomeroom: mode === 'homeroom' && 'totals' in latestStats ? latestStats : null,
        latestTeaching: mode === 'teaching' && 'subject' in latestStats ? latestStats : null,
        historyHomeroom,
        historyTeaching,
        focus,
        compare: compare.classes ?? [],
        homework: homeworkData,
        warnings: allWarnings,
        warningTotal: allWarnings.length,
      })
    }

    load().catch((reason: unknown) => {
      if (request !== requestRef.current) return
      setData(null)
      setError(reason instanceof Error ? reason.message : '数据看板加载失败')
    })
    return () => {
      requestRef.current += 1
    }
  }, [mode, analysisQ, homeworkQ, generation, nonce, currentSemester])

  // A2：按年级、学科、选科制度、参照群体与总分种类生成显式可比选项，并按当前范围记忆所选指标
  const metricCatalog = useMemo(() => {
    if (!data || data.recentExams.length === 0) {
      return { options: [] as ComparableMetricOption[], defaultOptionId: null as string | null }
    }
    return mode === 'homeroom'
      ? buildHomeroomDashboardOptions(data.historyHomeroom)
      : buildTeachingDashboardOptions(data.historyTeaching)
  }, [data, mode])

  const scopePreferenceKey = useMemo(() => {
    const grade =
      mode === 'homeroom'
        ? (data?.latestHomeroom?.grade ?? null)
        : (data?.latestTeaching?.grade ?? null)
    const subject = mode === 'teaching' ? (data?.latestTeaching?.subject ?? scope?.subject ?? null) : null
    const refGroup =
      mode === 'homeroom'
        ? `admin_class:${analysisQ.class_id ?? data?.latestHomeroom?.metadata?.scope?.class_id ?? 'bound'}`
        : `teaching_class:${analysisQ.teaching_class_id ?? 'all'}`
    return buildScopePreferenceKey({
      mode,
      surface: 'dashboard-trend',
      academicYearId: analysisQ.academic_year_id ?? currentSemester?.academic_year_id ?? null,
      grade,
      subject,
      referenceGroup: refGroup,
    })
  }, [mode, analysisQ, currentSemester, data, scope?.subject])

  useEffect(() => {
    if (metricCatalog.options.length === 0) {
      setSelectedMetricId(null)
      lastPrefScopeRef.current = scopePreferenceKey
      return
    }
    const allowedIds = metricCatalog.options.map((o) => o.id)
    const remembered = loadRememberedMetric(scopePreferenceKey, allowedIds)
    const scopeChanged = lastPrefScopeRef.current !== scopePreferenceKey
    lastPrefScopeRef.current = scopePreferenceKey
    setSelectedMetricId((prev) => {
      if (remembered) return remembered
      if (!scopeChanged && prev && allowedIds.includes(prev)) return prev
      return metricCatalog.defaultOptionId ?? allowedIds[0]
    })
  }, [scopePreferenceKey, metricCatalog])

  const activeMetricOption = useMemo<ComparableMetricOption | null>(() => {
    if (metricCatalog.options.length === 0) return null
    return (
      metricCatalog.options.find((o) => o.id === selectedMetricId) ??
      metricCatalog.options.find((o) => o.id === metricCatalog.defaultOptionId) ??
      metricCatalog.options[0]
    )
  }, [metricCatalog, selectedMetricId])

  const handleSelectMetric = (metricId: string) => {
    setSelectedMetricId(metricId)
    saveRememberedMetric(scopePreferenceKey, metricId)
  }

  // A2：首页卡片与折线严格共用同一条可比序列，缺指标或换口径断线并给出原因
  const homeroomSeries = useMemo<ComparableSeries<HomeroomDashboardPointMeta> | null>(() => {
    if (mode !== 'homeroom' || !data || !activeMetricOption || data.recentExams.length === 0) return null
    return buildHomeroomDashboardSeries(data.recentExams, data.historyHomeroom, activeMetricOption, {
      academicYearId: analysisQ.academic_year_id ?? currentSemester?.academic_year_id ?? null,
      classId: analysisQ.class_id ?? data.latestHomeroom?.metadata?.scope?.class_id ?? null,
      grade: data.latestHomeroom?.grade ?? null,
    })
  }, [mode, data, activeMetricOption, analysisQ, currentSemester])

  const teachingSeries = useMemo<ComparableSeries<TeachingDashboardPointMeta> | null>(() => {
    if (mode !== 'teaching' || !data || !activeMetricOption || data.recentExams.length === 0) return null
    return buildTeachingDashboardSeries(data.recentExams, data.historyTeaching, activeMetricOption, {
      academicYearId: analysisQ.academic_year_id ?? currentSemester?.academic_year_id ?? null,
      teachingClassId: typeof analysisQ.teaching_class_id === 'number' ? analysisQ.teaching_class_id : 'all',
      subject: data.latestTeaching?.subject ?? scope?.subject ?? null,
      grade: data.latestTeaching?.grade ?? null,
    })
  }, [mode, data, activeMetricOption, analysisQ, currentSemester, scope?.subject])

  const activeSeries = mode === 'homeroom' ? homeroomSeries : teachingSeries

  const latest = data?.exams[0] ?? null
  // 名次范围口径（2026-10-22 修复「年级名次范围恒显 —」）：默认首选第一个有名次
  // 的总分口径（如主三门/3+3）；当用户显式切换指标时，KPI 与折线共用所选口径，
  // 若选中 +3 等无名次口径或单科口径则名次范围留空并注明原因（绝不反推名次）。
  const totals = data?.latestHomeroom?.totals ?? []
  const defaultHomeroomTotal = totals.find((t) => t.rank_min != null) ?? totals[0] ?? null
  const homeroomTotal =
    activeMetricOption?.totalType != null
      ? (totals.find((t) => t.total_type === activeMetricOption.totalType) ?? null)
      : activeMetricOption?.subject != null
        ? null
        : defaultHomeroomTotal
  const teachingStats = data?.latestTeaching ?? null
  const subjectRows = data?.latestHomeroom?.subjects ?? []
  const loading = data == null && error == null
  const empty = data != null && data.exams.length === 0
  const title = mode === 'homeroom' ? '班主任数据看板' : '教学数据看板'
  const scoreHref = `/${mode}/scores`
  const openExam = (exam: string) => router.push(`${scoreHref}?exam=${encodeURIComponent(exam)}`)
  const comparableTrend = activeSeries?.points.filter((item) => item.value != null) ?? []
  const homeworkAssignmentCount = data?.homework.reduce((sum, item) => sum + item.assignments, 0) ?? 0

  // 趋势与卡片共用的最新点与相邻变化说明
  const latestPoint = activeSeries?.latestPoint ?? null
  const latestDelta = activeSeries?.latestAdjacentDelta ?? null
  const latestMetricDisplay =
    latestPoint != null && latestPoint.value != null && activeMetricOption
      ? formatMetricValue(latestPoint.value, activeMetricOption.unit)
      : '—'
  const latestMetricNote = useMemo(() => {
    if (!activeSeries || !activeMetricOption) {
      return mode === 'homeroom'
        ? `有效 ${String(homeroomTotal?.valid_count ?? 0)} 人`
        : `${teachingStats?.score_basis === 'grade' ? '等级分' : '原始分'}口径`
    }
    if (!latestPoint || latestPoint.value == null) {
      return latestPoint?.missingReason ?? `最近考试缺少${activeMetricOption.label}`
    }
    const validCount =
      mode === 'homeroom'
        ? (homeroomSeries?.latestPoint?.meta.validCount ?? homeroomTotal?.valid_count ?? 0)
        : (teachingSeries?.latestPoint?.meta.validCount ?? teachingStats?.valid_count ?? 0)
    const parts = [`有效 ${String(validCount)} 人`, `${activeMetricOption.unitLabel}口径`]
    if (latestDelta?.comparable) {
      parts.push(`较上场 ${latestDelta.text}`)
    } else if (latestDelta?.reason) {
      parts.push('较上场不可比（缺口或换口径）')
    }
    return parts.join(' · ')
  }, [activeSeries, activeMetricOption, latestPoint, latestDelta, mode, homeroomSeries, homeroomTotal, teachingSeries, teachingStats])

  const homeroomRankNote = useMemo(() => {
    if (activeMetricOption?.subject != null) {
      return '单科原始分均分不含总分年级名次'
    }
    if (activeMetricOption?.totalType && RANKLESS_TOTAL_TYPES.has(activeMetricOption.totalType) && homeroomTotal?.rank_min == null) {
      return `+3 无年级排名（${NO_GRADE_RANK_INFERENCE_NOTE}）`
    }
    if (homeroomTotal?.rank_min != null && homeroomTotal?.rank_max != null) {
      const cnt = homeroomTotal.rank_count ?? homeroomTotal.valid_count
      return `口径：${homeroomTotal.total_type}（分母 ${cnt} 人 · 学籍=1取学籍排名/缺回退年级排名，非1仅年级排名；${NO_GRADE_RANK_INFERENCE_NOTE}）`
    }
    return homeroomTotal?.rank_rule ?? '最近一次考试无可用校名次'
  }, [activeMetricOption, homeroomTotal])

  const chartData = useMemo(() => {
    if (!activeSeries) return []
    return activeSeries.chartRows.map((row, idx) => {
      const p = activeSeries.points[idx]
      const exam = p.meta.exam
      return { ...row, exam: exam.exam_name, examKey: examKeyOf(exam) }
    })
  }, [activeSeries])

  return (
    <div className="space-y-6">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-slate-900">{title}</h1>
          <p className="mt-1 text-sm text-slate-500">
            {mode === 'homeroom'
              ? '从成绩趋势、学科表现与作业预警掌握本班重点'
              : '对比任教班级，跟进物理成绩与作业风险'}
            {switching ? ' · 正在切换…' : ''}
          </p>
        </div>
        <Button
          variant="outline"
          size="sm"
          onClick={() => {
            setNonce((value) => value + 1)
            notifyFollowUpChanged()
          }}
          disabled={loading}
        >
          <RefreshCw className="h-4 w-4" /> 刷新数据
        </Button>
      </div>

      <Card className="print:hidden">
        <CardContent className="flex flex-col gap-3 py-4 sm:flex-row sm:items-end">
          {mode === 'teaching' ? (
            <div className="space-y-1">
              <label className="text-xs font-medium text-slate-500">教学班</label>
              <ClassScopePicker />
            </div>
          ) : null}
          <div className="pb-1 text-xs text-slate-500">
            {scopeLoading && !data
              ? '正在解析范围…'
              : `${currentSemester?.academic_year_name ?? '—'} · ${currentSemester?.name ?? '当前学期'} · 当前范围 ${String(scope?.cohort_size ?? data?.latestHomeroom?.cohort_size ?? data?.latestTeaching?.cohort_size ?? '—')} 人`}
          </div>
        </CardContent>
      </Card>

      {mode === 'teaching' && currentSemester && !scopeError ? (
        <TeachingFollowUpSummary
          scopeQuery={{
            academic_year_id: analysisQ.academic_year_id,
            teaching_class_id: typeof analysisQ.teaching_class_id === 'number' ? analysisQ.teaching_class_id : undefined,
            subject: scope?.subject ?? undefined,
          }}
          reloadToken={generation + nonce}
        />
      ) : null}

      {mode === 'teaching' && currentSemester && !scopeLoading && !scopeError ? (
        <TeachingAttention
          key={JSON.stringify([analysisQ, generation, nonce])}
          scopeQuery={{ academic_year_id: analysisQ.academic_year_id,
            teaching_class_id: typeof analysisQ.teaching_class_id === 'number' ? analysisQ.teaching_class_id : undefined }}
        />
      ) : null}

      {scopeError && data == null ? (
        <Card><CardContent className="flex items-center gap-3 py-8 text-sm text-amber-700"><AlertCircle className="h-5 w-5" />{scopeError.detail || '当前工作台范围不可用'}</CardContent></Card>
      ) : error ? (
        <Card><CardContent className="flex items-center justify-between gap-3 py-8 text-sm text-amber-700"><span className="flex items-center gap-2"><AlertCircle className="h-5 w-5" />{error}</span><Button variant="outline" size="sm" onClick={() => setNonce((v) => v + 1)}>重试</Button></CardContent></Card>
      ) : loading ? (
        <div className="grid gap-4 md:grid-cols-4">{Array.from({ length: 4 }).map((_, index) => <Skeleton key={index} className="h-32" />)}</div>
      ) : empty ? (
        <>
          <Card>
            <CardContent className="flex flex-col items-center justify-center gap-3 py-8 text-center">
              <CalendarDays className="h-10 w-10 text-slate-300" />
              <div><p className="font-medium text-slate-700">当前学期还没有考试数据</p><p className="mt-1 text-sm text-slate-400">成绩为空不影响下方作业与缺交历史展示。</p></div>
              <div className="flex flex-wrap justify-center gap-2">
                <Button asChild variant="outline"><Link href="/upload">上传成绩</Link></Button>
              </div>
            </CardContent>
          </Card>
          {mode === 'homeroom' ? (
            <WeeklyFocusCard scopeQuery={analysisQ} />
          ) : null}
          {mode === 'homeroom' ? <Card>
              <CardHeader className="flex-row items-start justify-between space-y-0"><div><CardTitle>重点关注</CardTitle><CardDescription>缺交、负面评价与忘带汇总，没有考试也会显示</CardDescription></div><div className="flex items-center gap-1"><Button asChild variant="ghost" size="sm"><Link href={`/${mode}/homework?tab=warnings`}>查看明细 <ArrowRight className="h-4 w-4" /></Link></Button><CardFoldToggle folded={warningsFold.folded} onToggle={warningsFold.toggle} /></div></CardHeader>
              {warningsFold.folded ? null : (
            <CardContent>
              {homeworkAssignmentCount > 0 ? <div className="h-32"><ResponsiveContainer width="100%" height="100%"><BarChart data={data.homework}><CartesianGrid strokeDasharray="3 3" stroke="#eef4f8" vertical={false} /><XAxis dataKey="label" tick={{ fontSize: 10, fill: '#7890a8' }} /><YAxis allowDecimals={false} tick={{ fontSize: 10, fill: '#7890a8' }} /><Tooltip /><Bar dataKey="assignments" name="作业批次" fill="#35b9e9" radius={[4, 4, 0, 0]} /></BarChart></ResponsiveContainer></div> : <div className="flex h-20 items-center justify-center text-sm text-slate-400">暂无可统计的作业批次</div>}
              <ul className="mt-3 space-y-2">{(warningsEmptyExpanded ? data.warnings : data.warnings.slice(0, 6)).map((student) => <li key={student.id} className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-amber-50 px-3 py-2 text-xs"><span className="font-medium text-amber-900">{student.name}</span><span className="text-amber-700">{student.summary}</span></li>)}</ul>
              <MoreToggle hiddenCount={data.warnings.length - 6} unit="条" expanded={warningsEmptyExpanded} onToggle={() => setWarningsEmptyExpanded((v) => !v)} />
              {data.warnings.length === 0 ? <div className="mt-3 flex items-center gap-2 rounded-lg bg-emerald-50 px-3 py-2 text-xs text-emerald-700"><CheckCircle2 className="h-4 w-4" />当前筛选下暂无重点作业预警</div> : null}
            </CardContent>
              )}
          </Card> : null}
        </>
      ) : data ? (
        <>
          <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
            <MetricCard label="最近考试" value={latest?.exam_name ?? '—'} note={latest?.exam_date ? latest.exam_date.slice(0, 10) : '日期未知'} icon={BookOpenCheck} />
            {mode === 'homeroom' ? (
              <MetricCard
                label={activeMetricOption?.label ?? homeroomTotal?.total_type ?? '综合均分'}
                value={latestMetricDisplay}
                note={latestMetricNote}
                icon={TrendingUp}
                tone="cyan"
              />
            ) : (
              <MetricCard
                label={activeMetricOption?.label ?? `${teachingStats?.subject ?? '任教学科'}均分`}
                value={latestMetricDisplay}
                note={latestMetricNote}
                icon={TrendingUp}
                tone="cyan"
              />
            )}
            {mode === 'homeroom' ? (
              <MetricCard
                label="年级名次范围"
                value={
                  homeroomTotal?.rank_min != null && homeroomTotal?.rank_max != null
                    ? `${homeroomTotal.rank_min}–${homeroomTotal.rank_max}`
                    : '—'
                }
                note={homeroomRankNote}
                icon={FileSpreadsheet}
                tone="green"
              />
            ) : (
              <MetricCard
                label="有效 / 缺考"
                value={`${String(teachingStats?.valid_count ?? 0)} / ${String(teachingStats?.missing_count ?? 0)}`}
                note={
                  teachingStats?.coverage?.expected_status === 'needs_check'
                    ? `应考待核对 · ${teachingStats?.population_label ?? '按已导入口径'} · ${TIE_RULE_MIN_RANK}`
                    : (teachingStats?.coverage?.other_grade_excluded_count ?? 0) > 0
                      ? `本场适用 ${String(teachingStats?.cohort_size ?? 0)} 人（已排除他年级 ${String(teachingStats?.coverage?.other_grade_excluded_count ?? 0)} 人）· ${TIE_RULE_MIN_RANK}`
                      : `${teachingStats?.population_label ?? '当前范围'} · ${TIE_RULE_MIN_RANK}`
                }
                icon={Users}
                tone="green"
              />
            )}
            <MetricCard
              label="作业预警"
              value={`${String(data.warningTotal)} 项`}
              note="缺交、负面评价和忘带独立统计"
              icon={ClipboardCheck}
              tone={data.warningTotal ? 'amber' : 'green'}
              href={`/${mode}/homework?tab=warnings`}
            />
          </div>

          {mode === 'homeroom' ? (
            <WeeklyFocusCard scopeQuery={analysisQ} />
          ) : null}

          <div className="grid gap-4 xl:grid-cols-[1.45fr_1fr]">
            <Card>
              <CardHeader className="flex-row items-start justify-between gap-3 space-y-0">
                <div className="space-y-1">
                  <CardTitle className="flex flex-wrap items-center gap-2">
                    <span>成绩趋势</span>
                    {activeMetricOption ? (
                      <Badge variant="secondary" className="text-[11px] font-normal">
                        {activeMetricOption.label}
                      </Badge>
                    ) : null}
                  </CardTitle>
                  <CardDescription>
                    {activeMetricOption
                      ? `${activeMetricOption.description} 点击数据点查看该次考试`
                      : mode === 'homeroom'
                        ? '各次考试同口径均分，点击数据点查看该次考试'
                        : `各次${teachingStats?.subject ?? '任教学科'}同口径均分，点击数据点查看该次考试`}
                  </CardDescription>
                </div>
                <CardFoldToggle folded={trendFold.folded} onToggle={trendFold.toggle} />
              </CardHeader>
              {trendFold.folded ? null : (
              <CardContent className="space-y-3">
                {metricCatalog.options.length > 1 ? (
                  <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label="选择可比趋势指标">
                    <span className="text-xs text-slate-500">指标口径：</span>
                    {metricCatalog.options.map((opt) => {
                      const active = activeMetricOption?.id === opt.id
                      return (
                        <button
                          key={opt.id}
                          type="button"
                          aria-pressed={active}
                          onClick={() => handleSelectMetric(opt.id)}
                          className={`rounded-md border px-2.5 py-1 text-xs transition-colors ${
                            active
                              ? 'border-brand-500 bg-brand-50 font-medium text-brand-700'
                              : 'border-slate-200 bg-white text-slate-600 hover:bg-slate-50'
                          }`}
                        >
                          {opt.shortLabel}
                        </button>
                      )
                    })}
                  </div>
                ) : null}

                <div className="h-60">
                  {comparableTrend.length >= 2 && activeSeries && activeMetricOption ? (
                    <ResponsiveContainer width="100%" height="100%">
                      <LineChart
                        data={chartData}
                        margin={{ left: -12, right: 12, top: 8, bottom: 4 }}
                        onClick={(state) => {
                          const exam = state?.activePayload?.[0]?.payload?.examKey
                          if (exam) openExam(String(exam))
                        }}
                      >
                        <CartesianGrid strokeDasharray="3 3" stroke="#e8f1f8" />
                        <XAxis dataKey="date" tick={{ fontSize: 11, fill: '#7890a8' }} />
                        <YAxis
                          tick={{ fontSize: 11, fill: '#7890a8' }}
                          domain={activeMetricOption.yAxisDomain}
                          reversed={activeMetricOption.yAxisReversed}
                          ticks={activeMetricOption.yAxisTicks}
                          tickFormatter={(v: number) =>
                            activeMetricOption.unit === 'percent_rank' ? `前${v}%` : String(v)
                          }
                        />
                        <Tooltip
                          formatter={(value) => {
                            const num = typeof value === 'number' ? value : Number(value)
                            if (!Number.isFinite(num)) return ['—', activeMetricOption.label]
                            return [
                              formatMetricValue(num, activeMetricOption.unit),
                              activeMetricOption.label,
                            ]
                          }}
                          labelFormatter={(_, payload) => payload?.[0]?.payload?.exam ?? ''}
                        />
                        {activeSeries.segmentKeys.map((segKey) => (
                          <Line
                            key={segKey}
                            type="monotone"
                            dataKey={segKey}
                            name={activeMetricOption.label}
                            stroke="#1f7fd6"
                            strokeWidth={3}
                            dot={(props) => {
                              const { key, ...dotProps } = props as typeof props & { key?: string | number }
                              return <ClickableTrendDot key={key} {...dotProps} onOpen={openExam} />
                            }}
                            activeDot={{ r: 7, cursor: 'pointer' }}
                            connectNulls={false}
                            isAnimationActive={false}
                          />
                        ))}
                      </LineChart>
                    </ResponsiveContainer>
                  ) : (
                    <div className="flex h-full flex-col items-center justify-center text-center">
                      <TrendingUp className="h-8 w-8 text-slate-300" />
                      <p className="mt-3 text-sm font-medium text-slate-600">
                        {comparableTrend.length === 1
                          ? `仅 1 场考试有可比「${activeMetricOption?.shortLabel ?? '指标'}」`
                          : `暂无可比「${activeMetricOption?.shortLabel ?? '指标'}」`}
                      </p>
                      <p className="mt-1 text-xs text-slate-400">
                        {comparableTrend.length === 1
                          ? `${comparableTrend[0].examName}：${comparableTrend[0].displayValue}，尚不足以形成趋势（不同口径不混连）`
                          : '缺指标场次保持留空断线，不跨口径或按 0 分绘制'}
                      </p>
                    </div>
                  )}
                </div>

                {activeSeries && activeSeries.breakNotices.length > 0 ? (
                  <div className="rounded-lg border border-amber-200/80 bg-amber-50/70 px-3 py-2 text-xs text-amber-800">
                    <p className="font-medium">断线与缺口说明（共 {activeSeries.breakNotices.length} 处，绝不跨口径连线或跨缺口算变化）：</p>
                    <ul className="mt-1 space-y-0.5 text-[11px] text-amber-700">
                      {activeSeries.breakNotices.slice(0, 4).map((notice, idx) => (
                        <li key={`${notice.examName}-${idx}`}>
                          · {notice.examName}：{notice.reason}
                        </li>
                      ))}
                    </ul>
                  </div>
                ) : null}
              </CardContent>
              )}
            </Card>

            <Card>
              <CardHeader className="flex-row items-start justify-between space-y-0"><div><CardTitle>{mode === 'homeroom' ? '最近一次学科表现' : '教学班对比'}</CardTitle><CardDescription>{mode === 'homeroom' ? '学科均分横向对照' : '班级样本均分，不冒充官方年级排名'}</CardDescription></div><CardFoldToggle folded={subjectFold.folded} onToggle={subjectFold.toggle} /></CardHeader>
              {subjectFold.folded ? null : (
              <CardContent className="space-y-3">
                {(mode === 'homeroom' ? subjectRows.map((row) => ({ label: row.subject, value: row.avg, count: row.valid_count })) : data.compare.map((row) => ({ label: row.class_label, value: row.subject_avg, count: row.member_count }))).map((row) => (
                  <div key={row.label} className="grid grid-cols-[5rem_1fr_3rem] items-center gap-2 text-xs"><span className="truncate text-slate-600" title={row.label}>{row.label}</span><div className="h-2.5 overflow-hidden rounded-full bg-slate-100"><div className="h-full rounded-full bg-gradient-to-r from-[#35b9e9] to-[#1f7fd6]" style={{ width: `${String(Math.max(0, Math.min(100, row.value ?? 0)))}%` }} /></div><span className="text-right tabular-nums text-slate-600">{formatScore(row.value)}</span></div>
                ))}
                {(mode === 'homeroom' ? subjectRows : data.compare).length === 0 ? <p className="py-8 text-center text-sm text-slate-400">暂无可对比数据</p> : null}
              </CardContent>
              )}
            </Card>
          </div>

          {mode === 'homeroom' ? <div className="grid gap-4 xl:grid-cols-2">
            <Card>
              <CardHeader className="flex-row items-start justify-between space-y-0"><div><CardTitle>需关注学生</CardTitle><CardDescription>{mode === 'homeroom' ? '进退步、波动、名次段、偏科与稳定优秀综合标注' : '根据最近考试排序，供教师进一步核查'}</CardDescription></div><div className="flex items-center gap-1"><Button asChild variant="ghost" size="sm"><Link href={scoreHref}>查看成绩 <ArrowRight className="h-4 w-4" /></Link></Button><CardFoldToggle folded={focusFold.folded} onToggle={focusFold.toggle} /></div></CardHeader>
              {focusFold.folded ? null : (
              <CardContent><ul className="divide-y divide-slate-100">{(focusExpanded ? data.focus : data.focus.slice(0, 8)).map((student) => <li key={student.id} className="flex items-center gap-3 py-2.5"><span className="grid h-8 w-8 place-items-center rounded-full bg-slate-50 text-brand-600"><UserRoundSearch className="h-4 w-4" /></span><div className="min-w-0 flex-1"><p className="truncate text-sm font-medium text-slate-700">{student.name}</p><p className="text-xs text-slate-400">{student.reason}</p></div><span className="text-sm font-semibold tabular-nums text-slate-700">{student.value}</span></li>)}</ul><MoreToggle hiddenCount={data.focus.length - 8} unit="人" expanded={focusExpanded} onToggle={() => setFocusExpanded((v) => !v)} />{data.focus.length === 0 ? <p className="py-8 text-center text-sm text-slate-400">暂无可分析的学生成绩</p> : null}</CardContent>
              )}
            </Card>

            <Card>
              <CardHeader className="flex-row items-start justify-between space-y-0"><div><CardTitle>重点关注</CardTitle><CardDescription>缺交、负面评价与忘带汇总，没有考试也会显示</CardDescription></div><div className="flex items-center gap-1"><Button asChild variant="ghost" size="sm"><Link href={`/${mode}/homework?tab=warnings`}>查看明细 <ArrowRight className="h-4 w-4" /></Link></Button><CardFoldToggle folded={warningsFold.folded} onToggle={warningsFold.toggle} /></div></CardHeader>
              {warningsFold.folded ? null : (
              <CardContent>
                {homeworkAssignmentCount > 0 ? <div className="h-32"><ResponsiveContainer width="100%" height="100%"><BarChart data={data.homework}><CartesianGrid strokeDasharray="3 3" stroke="#eef4f8" vertical={false} /><XAxis dataKey="label" tick={{ fontSize: 10, fill: '#7890a8' }} /><YAxis allowDecimals={false} tick={{ fontSize: 10, fill: '#7890a8' }} /><Tooltip /><Bar dataKey="assignments" name="作业批次" fill="#35b9e9" radius={[4, 4, 0, 0]} /></BarChart></ResponsiveContainer></div> : <div className="flex h-24 flex-col items-center justify-center text-center"><p className="text-sm text-slate-500">暂无可统计的作业批次</p><p className="mt-1 text-xs text-slate-400">可从作业看板开始录入。</p></div>}
                <ul className="mt-3 space-y-2">{(warningsExpanded ? data.warnings : data.warnings.slice(0, 3)).map((student) => <li key={student.id} className="flex items-center justify-between rounded-lg bg-amber-50 px-3 py-2 text-xs"><span className="font-medium text-amber-900">{student.name}</span><span className="text-amber-700">{student.summary}</span></li>)}</ul>
                <MoreToggle hiddenCount={data.warnings.length - 3} unit="条" expanded={warningsExpanded} onToggle={() => setWarningsExpanded((v) => !v)} />
                {data.warnings.length === 0 ? <div className="mt-3 flex items-center gap-2 rounded-lg bg-emerald-50 px-3 py-2 text-xs text-emerald-700"><CheckCircle2 className="h-4 w-4" />当前筛选下暂无重点作业预警</div> : null}
              </CardContent>
              )}
            </Card>
          </div> : null}
        </>
      ) : null}
    </div>
  )
}
