'use client'

/**
 * 学生单科画像（教学工作台，P8-UXFIX 重接 v1 + A2 可比指标锁定）。
 *
 * 数据来自 /api/v1：teaching/students/{person_id}（画像）、
 * teaching/analysis/exams/{exam}/students（逐场名次/班级标签/年级/分母）、
 * homework/students/{person_id}（作业事件）、{mode}/students/{id}/notes（档案）。
 *
 * A2 可比口径：
 * - 按年级、学科、选科制度与参照群体生成可比标识并支持显式选取与本地记忆；
 * - 高一全科与高二/三语数英支持年级前百分比（0% 在顶部），高二/三选科支持
 *   等级与等级分（40–70），原始分另列；
 * - 缺指标或换口径留空断线并注明原因，严禁跨缺口计算相邻变化，绝不混用等级分
 *   与原始分、绝不从等级分反推名次；
 * - 排名注明实际列（原始分）、参照群体、有效分母与同分规则（1、2、2、4）。
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import Link from 'next/link'
import { useParams, useSearchParams } from 'next/navigation'
import {
  LineChart,
  Line,
  ResponsiveContainer,
  Tooltip as RTooltip,
  XAxis as RXAxis,
  YAxis as RYAxis,
} from 'recharts'
import {
  AlertTriangle,
  ArrowDownRight,
  ArrowUpRight,
  ChevronLeft,
  Hash,
  Minus,
  Target,
  TrendingUp,
} from 'lucide-react'

import {
  homeworkSemesters,
  fetchStudent,
  fetchStudentGoalLines,
  fetchTeachingStudents,
  listTerms,
  type GoalStudentResponse,
  type StudentProfile,
  type TeachingStudentsResponse,
} from '@/lib/api-v1'
import {
  buildStudentGoalChartData,
  formatTrendTooltipEntry,
  isIsolatedGoalPoint,
} from '@/lib/goal-chart'
import {
  buildScopePreferenceKey,
  buildTeachingStudentMetricOptions,
  buildTeachingStudentRankSeries,
  buildTeachingStudentSeries,
  disambiguateExamLabels,
  formatMetricValue,
  formatRankProvenance,
  gradeLabelOf,
  loadRememberedMetric,
  NO_GRADE_RANK_INFERENCE_NOTE,
  saveRememberedMetric,
  stableExamKey,
  TIE_RULE_MIN_RANK,
  type ComparableDelta,
  type ComparableMetricOption,
  type TeachingArchiveExamInput,
} from '@/lib/comparable-series'
import {
  MultiExamComparisonView,
  useMultiExamComparisonState,
} from '@/components/students/MultiExamComparisonView'
import {
  orderSubjectsCanonically,
  type MultiExamRecord,
  type TermWindow,
} from '@/lib/multi-exam-comparison'
import { ProfileActions, ProfileAttention, ProfilePresentation, ProfileSection, RecentProfileExams } from '@/components/students/StudentProfileOverview'
import { parsePositiveInt } from '@/lib/follow-up-sync'
import { profileScope, teachingProfileTermFilter, updateProfileTermQuery } from '@/lib/student-profile'
import { apiErrorMessage } from '@/components/link/error-text'
import { CorrectionAssignDialog } from '@/components/homework/CorrectionAssignDialog'
import { StudentItemDetailDrawer } from '@/components/scores/StudentItemDetailDrawer'
import {
  fetchStudentItemAnalysisPapers,
  formatScoreNum,
  matchStudentPapersToExam,
  type StudentItemAnalysisPaperEntry,
} from '@/lib/item-stats-api'
import { useWorkspace, WorkspaceSwitcher } from '@/lib/workspace'
import { analysisScopeQuery } from '@/components/scores/shared'
import HomeworkCard from '@/components/HomeworkCard'
import StudentNotes from '@/components/StudentNotes'
import InterventionCard from '@/components/student/InterventionCard'
import { cn } from '@/lib/utils'
import { Avatar, AvatarFallback } from '@/components/ui/avatar'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Skeleton } from '@/components/ui/skeleton'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'

const DASH = '—'

function formatScoreText(v: number | null | undefined): string {
  if (v == null) return DASH
  return Number.isInteger(v) ? String(v) : v.toFixed(1)
}

function nameInitial(name: string | null): string {
  if (!name) return '?'
  return name.trim().charAt(0)
}

function ComparableDeltaBadge({ delta }: { delta: ComparableDelta | null }) {
  if (delta == null || !delta.comparable) {
    return (
      <span className="text-xs text-slate-600" title={delta?.reason ?? undefined}>
        {DASH}
      </span>
    )
  }
  if (delta.direction === 'flat') {
    return (
      <span className="inline-flex items-center gap-1 text-sm text-slate-500">
        <Minus className="h-3.5 w-3.5" />
        持平
      </span>
    )
  }
  const improved = delta.direction === 'improved'
  const Icon = improved ? ArrowUpRight : ArrowDownRight
  const cls = improved ? 'text-success-500' : 'text-danger-500'
  return (
    <span className={cn('inline-flex items-center gap-1 text-sm font-medium', cls)}>
      <Icon className="h-3.5 w-3.5" />
      {delta.text}
    </span>
  )
}

function EmptyState({ title, hint }: { title: string; hint?: string }) {
  return (
    <div className="flex flex-col items-center justify-center rounded-lg border border-dashed border-slate-200 bg-slate-50 px-6 py-10 text-center">
      <p className="text-sm font-medium text-slate-600">{title}</p>
      {hint && <p className="mt-1 text-xs text-slate-600">{hint}</p>}
    </div>
  )
}

function StudentDetailSkeleton() {
  return (
    <div className="space-y-6">
      <Skeleton className="h-5 w-20" />
      <Card>
        <CardContent className="flex items-center gap-4 py-6">
          <Skeleton className="h-16 w-16 rounded-full" />
          <div className="flex-1 space-y-2">
            <Skeleton className="h-6 w-40" />
            <Skeleton className="h-4 w-56" />
          </div>
          <Skeleton className="h-7 w-24" />
        </CardContent>
      </Card>
      <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
        {[0, 1, 2].map((i) => (
          <Card key={i}>
            <CardContent className="space-y-3 py-6">
              <Skeleton className="h-4 w-24" />
              <Skeleton className="h-8 w-20" />
              <Skeleton className="h-3 w-16" />
            </CardContent>
          </Card>
        ))}
      </div>
      <Card>
        <CardHeader>
          <Skeleton className="h-5 w-48" />
        </CardHeader>
        <CardContent>
          <Skeleton className="h-64 w-full" />
        </CardContent>
      </Card>
    </div>
  )
}

interface ExamRankLookup {
  rank: number | null
  class_label: string | null
  grade: number | null
  grade_label: string | null
  rank_denominator: number | null
  rank_rule: string | null
  population_key: string | null
  applicable_class_ids: number[] | null
  population_label: string | null
}

export default function StudentPage() {
  const params = useParams<{ id: string }>()
  const search = useSearchParams()
  const personId = parsePositiveInt(params.id) ?? null
  const attentionExam = search.get('exam_key') ?? undefined
  const { filter, setFilter, generation, mode } = useWorkspace()
  const scopeQ = useMemo(() => profileScope('teaching', analysisScopeQuery(filter), search), [filter, search])
  const [presenting, setPresenting] = useState(false)
  const requestKey = JSON.stringify([personId, scopeQ, generation])
  const [loadedKey, setLoadedKey] = useState('')
  const [retry, setRetry] = useState(0)

  const [profile, setProfile] = useState<StudentProfile | null>(null)
  const [ranks, setRanks] = useState<Map<string, ExamRankLookup>>(new Map())
  const [goalLines, setGoalLines] = useState<GoalStudentResponse | null>(null)
  const [itemPapers, setItemPapers] = useState<StudentItemAnalysisPaperEntry[]>([])
  const [lossDrawerPaper, setLossDrawerPaper] = useState<StudentItemAnalysisPaperEntry | null>(null)
  const [lossDrawerOpen, setLossDrawerOpen] = useState(false)
  const [corrDialogOpen, setCorrDialogOpen] = useState(false)
  const [selectedMetricId, setSelectedMetricId] = useState<string | null>(null)
  const [terms, setTerms] = useState<TermWindow[]>([])
  const [localTermId, setLocalTermId] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  const reqRef = useRef(0)
  const lastPrefScopeRef = useRef<string | null>(null)

  useEffect(() => {
    // R03：班主任工作台不发任何教学域请求（页面显示指引卡）
    if (mode !== 'teaching') return
    if (personId == null) {
      setLoading(false)
      setError('学生编号无效')
      setLoadedKey(requestKey)
      return
    }
    const req = ++reqRef.current
    setLoading(true)
    setError(null)
    setProfile(null)
    setRanks(new Map())
    setGoalLines(null)
    setItemPapers([])
    setLossDrawerOpen(false)
    setLossDrawerPaper(null)
    fetchStudent('teaching', personId, scopeQ)
      .then(async (p) => {
        // 逐场名次：对画像里出现过的每场考试按教学分析口径取一次该场学生表（使用稳定 exam_key）
        const examKeys = Array.from(
          new Set(
            (p.subjects ?? []).flatMap((s) =>
              (s.exams ?? []).map((e) => stableExamKey(e)),
            ),
          ),
        )
        // B4（#11）目标线：可选叠加，无目标线时返回空 lines，不影响任何展示
        const goals = await fetchStudentGoalLines('teaching', personId, scopeQ).catch(() => null)
        // E1（#24）个人失分题清单：按当前学年/学科/教学班范围加载该生已有小题分析的试卷清单
        const resolvedYearId =
          p.metadata?.scope?.academic_year_id ??
          (typeof scopeQ.academic_year_id === 'number' ? scopeQ.academic_year_id : null)
        const resolvedClassId =
          typeof scopeQ.teaching_class_id === 'number'
            ? scopeQ.teaching_class_id
            : p.metadata?.scope?.teaching_class_id ?? null
        const resolvedSubject = p.metadata?.subject ?? null
        const resolvedTermId = typeof scopeQ.term_id === 'number' ? scopeQ.term_id : null
        const itemPapersRes = await fetchStudentItemAnalysisPapers({
          identityId: personId,
          academicYearId: resolvedYearId,
          termId: resolvedTermId,
          subject: resolvedSubject,
          teachingClassId: resolvedClassId,
        }).catch(() => null)
        const rows = await Promise.all(
          examKeys.map((name) =>
            fetchTeachingStudents(name, scopeQ)
              .then((r) => [name, r] as const)
              .catch(() => [name, null as TeachingStudentsResponse | null] as const),
          ),
        )
        return { p, rows, goals, itemPapersRes }
      })
      .then(({ p, rows, goals, itemPapersRes }) => {
        if (req !== reqRef.current) return
        const map = new Map<string, ExamRankLookup>()
        for (const [name, res] of rows) {
          const students = res?.students ?? []
          const row = students.find((s) => s.person_id === personId)
          const validCount =
            res?.rank_denominator ??
            students.filter((s) => s.score != null).length
          map.set(name, {
            rank: row?.rank ?? null,
            class_label: row?.class_label ?? null,
            grade: res?.grade ?? null,
            grade_label: row?.grade_label ?? null,
            rank_denominator: validCount > 0 ? validCount : null,
            rank_rule: res?.rank_rule ?? null,
            population_key: res?.population_key ?? null,
            applicable_class_ids: res?.applicable_class_ids ?? null,
            population_label: res?.population_label ?? null,
          })
        }
        setLoadedKey(requestKey)
        setProfile(p)
        setRanks(map)
        setGoalLines(goals)
        setItemPapers(itemPapersRes?.papers ?? [])
        setLoading(false)
      })
      .catch((err: unknown) => {
        if (req !== reqRef.current) return
        setError(apiErrorMessage(err))
        setLoadedKey(requestKey)
        setLoading(false)
      })
    return () => { reqRef.current += 1 }
  }, [mode, personId, requestKey, scopeQ, retry])

  const academicYearId =
    profile?.metadata?.scope?.academic_year_id ??
    (typeof scopeQ.academic_year_id === 'number' ? scopeQ.academic_year_id : null)

  // 加载当前学年学期目录（优先 /shared/terms；若为空则回退 /homework/semesters 非假期条目）
  useEffect(() => {
    if (academicYearId == null) {
      setTerms([])
      return
    }
    let cancelled = false
    listTerms(academicYearId)
      .then(async (res) => {
        if (cancelled) return
        if (res.terms && res.terms.length > 0) {
          setTerms(
            res.terms.map((t) => ({
              id: t.id,
              name: t.name,
              start_date: t.start_date,
              end_date: t.end_date,
              is_shared_term: true,
            })),
          )
          return
        }
        try {
          const hw = await homeworkSemesters(academicYearId)
          if (cancelled) return
          setTerms(
            (hw.semesters ?? [])
              .filter((s) => !/暑假|寒假|假期/.test(s.name))
              .map((s, idx) => ({
                id: s.id != null ? `hw:${s.id}` : `hw-auto:${idx}`,
                name: s.name,
                start_date: s.start_date,
                end_date: s.end_date,
                is_shared_term: false,
              })),
          )
        } catch {
          if (!cancelled) setTerms([])
        }
      })
      .catch(() => {
        if (!cancelled) setTerms([])
      })
    return () => {
      cancelled = true
    }
  }, [academicYearId])

  const activeTerm = useMemo<TermWindow | null>(() => {
    if (scopeQ.term_id != null) {
      const matched = terms.find((t) => t.is_shared_term && Number(t.id) === scopeQ.term_id)
      if (matched) return matched
    }
    if (localTermId != null) {
      return terms.find((t) => String(t.id) === localTermId) ?? null
    }
    return null
  }, [terms, scopeQ.term_id, localTermId])

  const handleSelectTerm = useCallback(
    (term: TermWindow | null) => {
      const termId = term?.is_shared_term && typeof term.id === 'number' ? term.id : undefined
      const nextLocalTermId = term && !term.is_shared_term ? String(term.id) : null
      if (termId === scopeQ.term_id && nextLocalTermId === localTermId) return
      const url = new URL(window.location.href)
      const hadUrlTerm = url.searchParams.has('term_id')
      if (updateProfileTermQuery(url.searchParams, scopeQ.term_id, termId)) {
        window.history.replaceState(null, '', url)
      }
      setLocalTermId(nextLocalTermId)
      if (termId !== scopeQ.term_id || hadUrlTerm) {
        setFilter(teachingProfileTermFilter(scopeQ, termId))
      }
    },
    [localTermId, scopeQ, setFilter],
  )
  const teachingClassId =
    typeof scopeQ.teaching_class_id === 'number'
      ? scopeQ.teaching_class_id
      : profile?.metadata?.scope?.teaching_class_id ?? null
  const referenceGroup =
    teachingClassId != null ? `teaching_class:${teachingClassId}` : 'teaching_class:all'

  const scoreTrend = useMemo<TeachingArchiveExamInput[]>(() => {
    const points: TeachingArchiveExamInput[] = []
    for (const group of profile?.subjects ?? []) {
      for (const e of group.exams ?? []) {
        const key = stableExamKey(e)
        const extra = ranks.get(key) ?? ranks.get(e.exam_name)
        points.push({
          examKey: key,
          examName: e.exam_name,
          examDate: e.exam_date,
          academicYearId,
          grade: e.grade ?? extra?.grade ?? null,
          subject: group.subject,
          score: e.score,
          gradeScore: e.grade_score ?? null,
          gradeLabel: e.grade_label ?? extra?.grade_label ?? gradeLabelOf(e.grade_score),
          gradePercentile: e.grade_percentile ?? null,
          xuejiRank: e.xueji_rank ?? null,
          rank: extra?.rank ?? null,
          rankDenominator: extra?.rank_denominator ?? null,
          rankRule: extra?.rank_rule ?? null,
          populationKey: extra?.population_key ?? null,
          applicableClassIds: extra?.applicable_class_ids ?? null,
          populationLabel: extra?.population_label ?? null,
          classLabel: extra?.class_label ?? null,
          sourceDomain: e.source_domain,
        })
      }
    }
    points.sort(
      (a, b) =>
        (a.examDate ?? '').localeCompare(b.examDate ?? '') ||
        a.examName.localeCompare(b.examName) ||
        a.examKey.localeCompare(b.examKey),
    )
    return points
  }, [profile, ranks, academicYearId])

  const subject = profile?.subjects?.[0]?.subject ?? profile?.metadata?.subject ?? null
  const inferredGrade = useMemo(() => {
    const grades = Array.from(
      new Set(scoreTrend.map((p) => p.grade).filter((g): g is number => g === 1 || g === 2 || g === 3)),
    )
    return grades.length === 1 ? grades[0] : null
  }, [scoreTrend])

  const populationLabel = useMemo(() => {
    const latestPop = [...scoreTrend].reverse().find((p) => p.populationLabel)?.populationLabel
    if (latestPop) return latestPop
    return teachingClassId != null ? '当前教学班' : '全部所教班'
  }, [scoreTrend, teachingClassId])

  const metricOptions = useMemo(
    () => buildTeachingStudentMetricOptions(scoreTrend, { grade: inferredGrade, subject }),
    [scoreTrend, inferredGrade, subject],
  )

  const scopePreferenceKey = useMemo(
    () =>
      buildScopePreferenceKey({
        mode: 'teaching',
        surface: 'student-archive',
        academicYearId,
        grade: inferredGrade,
        subject,
        referenceGroup,
      }),
    [academicYearId, inferredGrade, subject, referenceGroup],
  )

  useEffect(() => {
    if (metricOptions.length === 0) {
      setSelectedMetricId(null)
      lastPrefScopeRef.current = scopePreferenceKey
      return
    }
    const allowedIds = metricOptions.map((o) => o.id)
    const remembered = loadRememberedMetric(scopePreferenceKey, allowedIds)
    const scopeChanged = lastPrefScopeRef.current !== scopePreferenceKey
    lastPrefScopeRef.current = scopePreferenceKey
    setSelectedMetricId((prev) => {
      if (remembered) return remembered
      if (!scopeChanged && prev && allowedIds.includes(prev)) return prev
      return allowedIds[0]
    })
  }, [scopePreferenceKey, metricOptions])

  const activeMetricOption = useMemo<ComparableMetricOption | null>(() => {
    if (metricOptions.length === 0) return null
    return metricOptions.find((o) => o.id === selectedMetricId) ?? metricOptions[0]
  }, [metricOptions, selectedMetricId])

  const handleSelectMetric = (metricId: string) => {
    setSelectedMetricId(metricId)
    saveRememberedMetric(scopePreferenceKey, metricId)
  }

  const teachingSubjects = useMemo(
    () => orderSubjectsCanonically(scoreTrend.map((p) => p.subject)),
    [scoreTrend],
  )

  const multiExamRecords = useMemo<MultiExamRecord[]>(() => {
    const byExam = new Map<string, Omit<MultiExamRecord, 'exam_label'>>()
    for (const p of scoreTrend) {
      let rec = byExam.get(p.examKey)
      if (!rec) {
        rec = {
          exam_key: p.examKey,
          exam_name: p.examName,
          exam_date: p.examDate,
          grade: p.grade,
          subjects: {},
          totals: {},
        }
        byExam.set(p.examKey, rec)
      }
      const pct =
        p.gradePercentile != null
          ? Math.round((p.gradePercentile > 1 ? p.gradePercentile : p.gradePercentile * 100) * 100) / 100
          : null
      rec.subjects[p.subject] = {
        present: true,
        score: p.score,
        grade_score: p.gradeScore,
        grade_label: p.gradeLabel,
        percentile: pct,
        rank: p.rank,
        rank_denominator: p.rankDenominator,
      }
    }
    const list = Array.from(byExam.values())
    list.sort(
      (a, b) =>
        (a.exam_date ?? '').localeCompare(b.exam_date ?? '') ||
        a.exam_name.localeCompare(b.exam_name) ||
        a.exam_key.localeCompare(b.exam_key),
    )
    return disambiguateExamLabels(list)
  }, [scoreTrend])

  const comparisonState = useMultiExamComparisonState({
    mode: 'teaching',
    personId: personId ?? 'none',
    academicYearId,
    activeTerm,
    exams: multiExamRecords,
    subjects: teachingSubjects,
  })

  const selectedScoreTrend = useMemo(() => {
    const targetSubject =
      teachingSubjects.length > 1 && comparisonState.focusedSubject
        ? comparisonState.focusedSubject
        : subject
    const byExamAndSubject = new Map<string, TeachingArchiveExamInput>()
    for (const p of scoreTrend) {
      if (!targetSubject || p.subject === targetSubject) {
        byExamAndSubject.set(p.examKey, p)
      }
    }
    return comparisonState.selectedExams.map<TeachingArchiveExamInput>((exam) => {
      const existing = byExamAndSubject.get(exam.exam_key)
      if (existing) {
        return {
          ...existing,
          examName: exam.exam_label,
        }
      }
      return {
        examKey: exam.exam_key,
        examName: exam.exam_label,
        examDate: exam.exam_date,
        academicYearId,
        grade: exam.grade ?? inferredGrade,
        subject: targetSubject ?? subject ?? '',
        score: null,
        gradeScore: null,
        gradeLabel: null,
        gradePercentile: null,
        xuejiRank: null,
        rank: null,
        rankDenominator: null,
        rankRule: null,
        populationKey: null,
        applicableClassIds: null,
        populationLabel: null,
        classLabel: null,
        sourceDomain: 'teaching',
      }
    })
  }, [
    scoreTrend,
    comparisonState.selectedExams,
    comparisonState.focusedSubject,
    teachingSubjects.length,
    subject,
    academicYearId,
    inferredGrade,
  ])

  // A2：KPI 卡片、趋势折线与明细变化严格共用同一条可比序列，绝不混用等级分与原始分、绝不跨缺口算变化
  const metricSeries = useMemo(() => {
    if (!activeMetricOption) return null
    return buildTeachingStudentSeries(scoreTrend, activeMetricOption, {
      academicYearId,
      grade: inferredGrade,
      subject,
      referenceGroup,
      populationLabel,
    })
  }, [scoreTrend, activeMetricOption, academicYearId, inferredGrade, subject, referenceGroup, populationLabel])

  // B1 (#8)：单科趋势图与多场矩阵/雷达严格共享同一考试选择（时间有序）
  const selectedMetricSeries = useMemo(() => {
    if (!activeMetricOption) return null
    const trendSubject =
      teachingSubjects.length > 1 && comparisonState.focusedSubject
        ? comparisonState.focusedSubject
        : subject
    return buildTeachingStudentSeries(selectedScoreTrend, activeMetricOption, {
      academicYearId,
      grade: inferredGrade,
      subject: trendSubject,
      referenceGroup,
      populationLabel,
    })
  }, [
    selectedScoreTrend,
    activeMetricOption,
    academicYearId,
    inferredGrade,
    subject,
    teachingSubjects.length,
    comparisonState.focusedSubject,
    referenceGroup,
    populationLabel,
  ])

  const rankSeries = useMemo(
    () =>
      buildTeachingStudentRankSeries(scoreTrend, {
        academicYearId,
        grade: inferredGrade,
        subject,
        referenceGroup,
        populationLabel,
      }),
    [scoreTrend, academicYearId, inferredGrade, subject, referenceGroup, populationLabel],
  )

  // B4（#11）：可选目标线叠加。无目标线（或已停用）时为空数组，档案保持
  // 纯自然变化展示；启用线的逐场状态按 exam_key 对齐（前端 stableExamKey
  // 与后端 canonical fact key 是同一键空间：event:<root> / legacy:<名>|<日期>）。
  const goalOverlay = useMemo(() => {
    const lines = (goalLines?.lines ?? []).filter((l) => l.enabled && l.per_exam.length > 0)
    const byPoint = new Map<string, GoalStudentResponse['lines'][number]['per_exam'][number]>()
    for (const line of lines) {
      for (const p of line.per_exam) {
        byPoint.set(`${line.lineage_key}|${p.exam_key}`, p)
      }
    }
    return { lines, pointAt: (lineage: string, examKey: string) =>
      byPoint.get(`${lineage}|${examKey}`) ?? null }
  }, [goalLines])

  // 分段目标线数据：始终以所选考试序列（selectedMetricSeries ?? metricSeries）为底表，
  // 按每个历史版本的 metric 匹配当前纵轴，只在当前选中且可评估场次放线值，
  // 其余行 null（connectNulls=false → 各段横线按各自版本绘制，绝不把尚未生效/
  // 已换线/不同指标的配置画到错误的纵轴或未选中的考次上）。
  const goalChartData = useMemo(
    () =>
      buildStudentGoalChartData({
        selectedSeries: selectedMetricSeries,
        fallbackSeries: metricSeries,
        lines: goalOverlay.lines,
        axisMetric: activeMetricOption?.metric,
      }),
    [selectedMetricSeries, metricSeries, goalOverlay.lines, activeMetricOption?.metric],
  )

  if (mode === 'homeroom') {
    return (
      <div className="space-y-6">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-slate-900">学生画像</h1>
          <p className="mt-1 text-sm text-slate-500">按任教学科教学班组织，属教学工作台</p>
        </div>
        <Card>
          <CardContent className="flex flex-col items-center justify-center gap-3 py-10 text-center">
            <AlertTriangle className="h-8 w-8 text-slate-300" />
            <p className="text-sm text-slate-600">
              学生单科画像属教学工作台；班主任工作台请在「学生管理」查看行政班学生。
            </p>
            <Button asChild>
              <Link href="/homeroom/students">进入学生管理</Link>
            </Button>
            <WorkspaceSwitcher />
          </CardContent>
        </Card>
      </div>
    )
  }

  if (presenting) {
    return <ProfilePresentation exams={loadedKey === requestKey && !loading ? comparisonState.allExamsChronological : []}
      subjects={teachingSubjects} onExit={() => setPresenting(false)} />
  }
  if (loading || loadedKey !== requestKey) {
    return <StudentDetailSkeleton />
  }

  if (error || !profile) {
    return (
      <div className="space-y-6">
        <Link
          href="/student?ws=teaching"
          className="inline-flex items-center gap-1 text-sm text-slate-600 hover:text-slate-900"
        >
          <ChevronLeft className="h-4 w-4" />
          返回
        </Link>
        <Card>
          <CardContent className="py-10">
            <EmptyState
              title="加载学生数据失败"
              hint={error || '请稍后重试，或确认该学生是否在当前教学班范围内。'}
            />
            {personId != null && <Button type="button" variant="outline" size="sm" className="mt-3" onClick={() => setRetry((value) => value + 1)}>重试</Button>}
          </CardContent>
        </Card>
      </div>
    )
  }

  const name = profile.person?.name ?? null
  const latestExam = scoreTrend[scoreTrend.length - 1] ?? null
  const classHeaderText = latestExam?.classLabel ?? null
  const multiSubject = new Set(scoreTrend.map((p) => p.subject)).size > 1
  const latestMetricPoint = metricSeries?.latestPoint ?? null
  const latestMetricDelta = metricSeries?.latestAdjacentDelta ?? null
  const latestRankPoint = rankSeries.latestPoint
  const latestRankDelta = rankSeries.latestAdjacentDelta
  const latestRankMeta = latestRankPoint?.meta.rankMeta ?? null
  const hasTrendData = ((selectedMetricSeries ?? metricSeries)?.validCount ?? 0) > 0
  const isPercentileAxis = activeMetricOption?.unit === 'percent_rank'
  const showGradeColumn = inferredGrade !== 1 || scoreTrend.some((p) => p.gradeScore != null)
  const showPercentileColumn =
    inferredGrade === 1 || inferredGrade == null || scoreTrend.some((p) => p.gradePercentile != null)

  return (
    <div className="space-y-4 print:hidden">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <Link href="/student?ws=teaching" className="inline-flex items-center gap-1 rounded py-2 text-sm text-slate-700 hover:underline focus-visible:outline">
          <ChevronLeft className="h-4 w-4" aria-hidden="true" />
          查找学生
        </Link>
        {personId != null && (
          <ProfileActions mode="teaching" personId={personId} scope={scopeQ}
            exams={multiExamRecords} examKey={attentionExam} onPresent={() => setPresenting(true)} />
        )}
      </div>

      {/* 学生卡 */}
      <Card>
        <CardContent className="flex flex-col gap-4 py-6 md:flex-row md:items-center">
          <Avatar className="h-16 w-16">
            <AvatarFallback className="bg-brand-50 text-lg font-semibold text-brand-700">
              {nameInitial(name)}
            </AvatarFallback>
          </Avatar>
          <div className="flex-1 min-w-0">
            <h1 className="text-2xl font-semibold tracking-tight text-slate-900">
              {name || DASH}
            </h1>
            <p className="mt-1 text-sm text-slate-500">
              {classHeaderText ?? DASH}
              {inferredGrade ? ` · 高${inferredGrade === 1 ? '一' : inferredGrade === 2 ? '二' : '三'}` : ''}
            </p>
            {subject && (
              <p className="mt-0.5 text-xs text-brand-600">
                任教学科：{subject} · 排名范围：{populationLabel}
              </p>
            )}
          </div>
        </CardContent>
      </Card>

      <div className="grid gap-4 lg:grid-cols-[minmax(0,2fr)_minmax(18rem,1fr)]">
        <div className="lg:order-2">
          {personId != null && <ProfileAttention key={requestKey} mode="teaching" personId={personId} scope={scopeQ} exams={multiExamRecords} examKey={attentionExam} />}
        </div>
        <RecentProfileExams mode="teaching" exams={comparisonState.allExamsChronological} subjects={teachingSubjects} academicYearId={academicYearId} />
      </div>

      <ProfileSection section="成绩">
      {/* KPI 行（与下方趋势折线严格共用同一条可比序列） */}
      <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
        <Card>
          <CardContent className="py-5">
            <div className="flex items-center gap-2 text-sm text-slate-500">
              <Hash className="h-4 w-4" />
              最新{populationLabel}排名
            </div>
            <div className="mt-2 flex items-baseline gap-3">
              <span className="text-3xl font-semibold tabular-nums text-slate-900">
                {latestRankPoint?.value != null ? latestRankPoint.value : DASH}
              </span>
              <ComparableDeltaBadge delta={latestRankDelta} />
            </div>
            <p className="mt-1.5 text-[11px] text-slate-600">
              {latestRankMeta
                ? formatRankProvenance(latestRankMeta)
                : `实际列：原始分 · ${TIE_RULE_MIN_RANK} · ${NO_GRADE_RANK_INFERENCE_NOTE}`}
            </p>
          </CardContent>
        </Card>

        <Card>
          <CardContent className="py-5">
            <div className="flex items-center gap-2 text-sm text-slate-500">
              <TrendingUp className="h-4 w-4" />
              最新{activeMetricOption?.label ?? '可比指标'}
            </div>
            <div className="mt-2 flex items-baseline gap-3">
              <span className="text-3xl font-semibold tabular-nums text-slate-900">
                {latestMetricPoint?.value != null ? latestMetricPoint.displayValue : DASH}
              </span>
              <ComparableDeltaBadge delta={latestMetricDelta} />
            </div>
            <p className="mt-1.5 text-[11px] text-slate-600">
              {latestMetricPoint?.value == null
                ? (latestMetricPoint?.missingReason ?? '最近一场缺该项成绩，不改用其他指标替代')
                : latestMetricDelta && !latestMetricDelta.comparable && latestMetricDelta.reason
                  ? latestMetricDelta.reason
                  : `单位：${activeMetricOption?.unitLabel ?? '—'}（与下方趋势折线为同一指标）`}
            </p>
          </CardContent>
        </Card>

        <Card>
          <CardContent className="py-5">
            <div className="flex items-center gap-2 text-sm text-slate-500">
              <Badge variant="secondary" className="text-xs">
                最新分列
              </Badge>
              原始分 / 等级与等级分
            </div>
            <div className="mt-2 flex items-baseline gap-3">
              <span className="text-3xl font-semibold tabular-nums text-slate-900">
                {latestExam?.score != null ? formatScoreText(latestExam.score) : DASH}
              </span>
              <span className="text-sm text-slate-500">
                等级分{' '}
                {latestExam?.score != null && latestExam.gradeScore != null
                  ? `${formatScoreText(latestExam.gradeScore)}${latestExam.gradeLabel ? `（${latestExam.gradeLabel}）` : ''}`
                  : DASH}
              </span>
            </div>
            <p className="mt-1.5 text-[11px] text-slate-600">
              原始分与等级分分列保存，缺等级分时留空不混算
            </p>
          </CardContent>
        </Card>
      </div>

      {/* B4（#11）目标线（可选）：未设目标或已停用时整卡不渲染，档案保持纯自然变化 */}
      {goalOverlay.lines.length > 0 && (
        <Card>
          <CardHeader>
            <CardTitle className="flex flex-wrap items-center gap-2 text-base">
              <Target className="h-4 w-4 text-amber-500" aria-hidden="true" />
              目标线状态
            </CardTitle>
            <CardDescription className="text-xs">
              按同一目标线显示达标状态变化（达到或超过目标线即达标；接近达标范围见目标线设置）；
              缺考或无法比较的场次会如实标注，不会当作 0 分。目标线调整后会保留历史记录，方便后续复查。
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-3">
            {goalOverlay.lines.map((line) => {
              const lastEvaluable = [...line.per_exam]
                .reverse()
                .find((p) => p.state !== 'not_comparable')
              const stateColor =
                lastEvaluable?.state === 'met'
                  ? 'text-success-600'
                  : 'text-danger-600'
              const pending = line.judged_version_no != null
                && line.version_no !== line.judged_version_no
              return (
                <div key={line.lineage_key} className="rounded-lg border border-slate-200 px-3 py-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-sm font-medium text-slate-900">
                      {line.judged_label ?? line.line_label}
                    </span>
                    {line.judged_version_no != null ? (
                      <Badge variant="secondary" className="text-xs">
                        判定依据 v{line.judged_version_no}
                      </Badge>
                    ) : null}
                    {line.migration ? (
                      <Badge variant="secondary" className="text-xs">
                        {line.migration.label}
                        {line.migration.streak_n > 1 ? ` ${line.migration.streak_n} 场` : ''}
                      </Badge>
                    ) : null}
                    {line.history.length > 1 ? (
                      <Badge variant="outline" className="text-xs font-normal">共 {line.history.length} 版</Badge>
                    ) : null}
                    <span className={`text-sm ${stateColor}`}>
                      {lastEvaluable?.distance_text ?? lastEvaluable?.reason ?? DASH}
                    </span>
                  </div>
                  <p className="mt-1 text-xs text-slate-600">
                    {line.line.source === 'school' ? '学校公布' : '教师自定'}
                    {line.line.source_note ? ` · ${line.line.source_note}` : ''}
                    {' · 有效期 '}
                    {line.line.valid_from ?? '…'} ~ {line.line.valid_to ?? '…'}
                    {pending ? ` · 当前配置 v${line.version_no}（${line.line.metric === 'percent_rank' ? `年级前${line.line.line_value}%` : `${line.line.line_value} 分`}，${line.line.valid_from ?? '…'} 起生效，尚未参与任何判定）` : ''}
                  </p>
                </div>
              )
            })}
          </CardContent>
        </Card>
      )}


      {/* B1 (#8) 联动多场考试矩阵、雷达图与单科趋势（任课视角共享同一考试选择） */}
      {(multiExamRecords.length > 0 || activeTerm != null) && personId != null ? (
        <MultiExamComparisonView
          mode="teaching"
          personId={personId}
          academicYearId={academicYearId}
          exams={multiExamRecords}
          subjects={teachingSubjects}
          terms={terms}
          activeTerm={activeTerm}
          onSelectTerm={handleSelectTerm}
          state={comparisonState}
          renderTrendSlot={() => {
            const activeSeries = selectedMetricSeries ?? metricSeries
            const activeSubjectLabel =
              teachingSubjects.length > 1 && comparisonState.focusedSubject
                ? comparisonState.focusedSubject
                : subject
            return (
              <Card>
                <CardHeader className="space-y-2">
                  <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
                    <div>
                      <CardTitle className="flex flex-wrap items-center gap-2 text-base">
                        <span>{activeSubjectLabel ? `${activeSubjectLabel}` : '单科'}成绩趋势</span>
                        {activeMetricOption && (
                          <Badge variant="secondary" className="text-xs font-normal">
                            {activeMetricOption.label}
                          </Badge>
                        )}
                        <Badge variant="outline" className="text-xs font-normal text-slate-500">
                          同步 {comparisonState.selectedExams.length} 场
                        </Badge>
                      </CardTitle>
                      {activeMetricOption && (
                        <CardDescription className="mt-1 text-xs">
                          {activeMetricOption.description}
                        </CardDescription>
                      )}
                    </div>
                    {metricOptions.length > 1 && (
                      <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label="选择单科趋势指标">
                        {metricOptions.map((opt) => {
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
                    )}
                  </div>
                </CardHeader>
                <CardContent className="space-y-3">
                  {hasTrendData && activeSeries && activeMetricOption ? (
                    <>
                      <ResponsiveContainer width="100%" height={280}>
                        <LineChart data={goalChartData.rows} margin={{ top: 8, right: 16, bottom: 8, left: 8 }}>
                          <RXAxis dataKey="exam" tick={{ fontSize: 11 }} />
                          {isPercentileAxis ? (
                            <RYAxis domain={[0, 100]} reversed ticks={[0, 25, 50, 75, 100]} interval={0} tickFormatter={(v: number) => `${v}%`} tick={{ fontSize: 11 }} width={50} />
                          ) : (
                            <RYAxis
                              domain={activeMetricOption.yAxisDomain}
                              reversed={activeMetricOption.yAxisReversed}
                              ticks={activeMetricOption.yAxisTicks}
                              tick={{ fontSize: 11 }}
                              width={50}
                            />
                          )}
                          <RTooltip
                            contentStyle={{ fontSize: 12 }}
                            labelFormatter={(label) => String(label)}
                            formatter={(value, name) =>
                              formatTrendTooltipEntry(
                                value,
                                name,
                                activeMetricOption.label,
                                (num) => formatMetricValue(num, activeMetricOption.unit),
                                DASH,
                              )
                            }
                          />
                          {activeSeries.segmentKeys.map((segKey) => (
                            <Line
                              key={segKey}
                              type="monotone"
                              dataKey={segKey}
                              name={activeMetricOption.label}
                              connectNulls={false}
                              stroke="#1f7fd6"
                              strokeWidth={2}
                              dot={{ r: 3.5 }}
                              isAnimationActive={false}
                            />
                          ))}
                          {goalChartData.series.map((col) => (
                            <Line
                              key={col.key}
                              type="monotone"
                              dataKey={col.key}
                              name={col.label}
                              connectNulls={false}
                              stroke="#d97706"
                              strokeWidth={1.5}
                              strokeDasharray="6 4"
                              dot={(dotProps) => {
                                const { cx, cy, index, value, key } = dotProps as {
                                  cx?: number
                                  cy?: number
                                  index?: number
                                  value?: unknown
                                  key?: string | number
                                }
                                if (
                                  typeof cx !== 'number' ||
                                  typeof cy !== 'number' ||
                                  typeof index !== 'number' ||
                                  value == null ||
                                  !isIsolatedGoalPoint(goalChartData.rows, index, col.key)
                                ) {
                                  return <g key={key} />
                                }
                                return (
                                  <line
                                    key={key}
                                    x1={cx - 10}
                                    x2={cx + 10}
                                    y1={cy}
                                    y2={cy}
                                    stroke="#d97706"
                                    strokeWidth={2}
                                    data-goal-isolated-marker={col.key}
                                  />
                                )
                              }}
                              isAnimationActive={false}
                            />
                          ))}
                        </LineChart>
                      </ResponsiveContainer>

                      {activeSeries.breakNotices.length > 0 && (
                        <div className="rounded-lg border border-amber-200/80 bg-amber-50/70 px-3 py-2 text-xs text-amber-800">
                          <p className="font-medium">
                            未连线说明（共 {activeSeries.breakNotices.length} 处，缺考、缺少该项成绩或切换指标时不强行连线，也不跨缺口计算涨跌）：
                          </p>
                          <ul className="mt-1 space-y-0.5 text-[11px] text-amber-700">
                            {activeSeries.breakNotices.map((notice, idx) => (
                              <li key={`${notice.examName}-${idx}`}>
                                · {notice.examName}：{notice.reason}
                              </li>
                            ))}
                          </ul>
                        </div>
                      )}

                      <p className="text-xs text-slate-600">
                        {activeMetricOption.description} 切换指标后系统会按当前学段与学科范围自动记忆。
                      </p>
                    </>
                  ) : (
                    <EmptyState
                      title={`暂无「${activeMetricOption?.label ?? '该指标'}」趋势数据`}
                      hint={
                        metricOptions.length > 1
                          ? '当前所选指标在所选考试中均为空，可切换上方其他独立指标或扩大考试范围查看（不同指标绝不混连）。'
                          : '当前所选考试记录缺少该指标，请在成绩导入时上传对应列。'
                      }
                    />
                  )}
                </CardContent>
              </Card>
            )
          }}
        />
      ) : (
        <Card>
          <CardHeader>
            <CardTitle className="text-base">{subject ? `${subject}` : '单科'}成绩趋势</CardTitle>
          </CardHeader>
          <CardContent>
            <EmptyState title="暂无考试记录" hint="导入该生考试成绩后即可查看多场矩阵、雷达与单科趋势。" />
          </CardContent>
        </Card>
      )}

      {/* 历次考试明细（与趋势共用同一可比序列，展示严格相邻变化与排名口径） */}
      <Card>
        <CardHeader>
          <CardTitle className="text-base">
            历次{subject ?? ''}考试明细
          </CardTitle>
          <CardDescription className="text-xs">
            相邻变化按上方选定指标「{activeMetricOption?.label ?? '—'}」逐场计算，遇缺考、缺少该项成绩或切换指标时留空，不跨场次计算；范围内名次按原始分排序（{TIE_RULE_MIN_RANK}，{NO_GRADE_RANK_INFERENCE_NOTE}）。
          </CardDescription>
        </CardHeader>
        <CardContent>
          {metricSeries && metricSeries.points.length > 0 ? (
            <div className="overflow-x-auto">
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>考试</TableHead>
                    <TableHead>日期</TableHead>
                    {multiSubject && <TableHead>学科</TableHead>}
                    <TableHead className="text-right">原始分</TableHead>
                    {showGradeColumn && <TableHead className="text-right">等级 / 等级分</TableHead>}
                    {showPercentileColumn && <TableHead className="text-right">年级前%</TableHead>}
                    <TableHead className="text-right">相邻变化</TableHead>
                    {goalOverlay.lines.length > 0 && <TableHead>目标线</TableHead>}
                    <TableHead>教学班</TableHead>
                    <TableHead className="text-right">范围名次</TableHead>
                    <TableHead>失分题清单</TableHead>
                    <TableHead>来源</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {[...metricSeries.points].reverse().map((point, i) => {
                    const p = point.meta
                    const validScore = p.score != null
                    const rankPt = rankSeries.points.find((r) => r.examKey === point.examKey)
                    const denom = rankPt?.meta.rankMeta.denominator
                    const matchedPapers = matchStudentPapersToExam(itemPapers, {
                      examKey: point.examKey,
                      examName: p.examName,
                      examDate: p.examDate,
                      subject: p.subject,
                    })
                    return (
                      <TableRow key={`${point.examKey}-${p.subject}-${i}`} className="hover:bg-slate-50">
                        <TableCell className="font-medium">{p.examName}</TableCell>
                        <TableCell className="text-slate-500">{p.examDate || DASH}</TableCell>
                        {multiSubject && <TableCell className="text-slate-500">{p.subject}</TableCell>}
                        <TableCell className="text-right tabular-nums">{formatScoreText(p.score)}</TableCell>
                        {showGradeColumn && (
                          <TableCell className="text-right tabular-nums">
                            {validScore && p.gradeScore != null
                              ? `${formatScoreText(p.gradeScore)}${p.gradeLabel ? ` (${p.gradeLabel})` : ''}`
                              : DASH}
                          </TableCell>
                        )}
                        {showPercentileColumn && (
                          <TableCell className="text-right tabular-nums">
                            {validScore && p.gradePercentile != null
                              ? `前 ${Math.round((p.gradePercentile > 1 ? p.gradePercentile : p.gradePercentile * 100) * 100) / 100}%`
                              : DASH}
                          </TableCell>
                        )}
                        <TableCell className="text-right whitespace-nowrap">
                          {point.adjacentDelta ? (
                            <ComparableDeltaBadge delta={point.adjacentDelta} />
                          ) : (
                            <span className="text-xs text-slate-600">首场</span>
                          )}
                        </TableCell>
                        {goalOverlay.lines.length > 0 && (
                          <TableCell>
                            <span className="flex flex-col gap-0.5">
                              {goalOverlay.lines.map((line) => {
                                const gp = goalOverlay.pointAt(line.lineage_key, point.examKey)
                                const versionLabel =
                                  line.history.find((h) => h.version_no === gp?.version_no)
                                const label = versionLabel
                                  ? `${versionLabel.subject ?? ''}${versionLabel.metric === 'percent_rank' ? `年级前${versionLabel.line_value}%` : `${versionLabel.metric === 'grade_score' ? '等级分' : '原始分'}${versionLabel.line_value}`}`
                                  : (line.judged_label ?? line.line_label)
                                const cls =
                                  gp?.state === 'met'
                                    ? 'text-success-600'
                                    : gp?.state === 'not_comparable'
                                      ? 'text-slate-600'
                                      : 'text-danger-600'
                                return (
                                  <span key={line.lineage_key} className={`text-xs ${cls}`} title={gp?.reason ?? gp?.distance_text ?? ''}>
                                    {label}：{gp?.distance_text ?? gp?.reason ?? DASH}
                                  </span>
                                )
                              })}
                            </span>
                          </TableCell>
                        )}
                        <TableCell>
                          {p.classLabel ? (
                            <Badge variant="secondary">{p.classLabel}</Badge>
                          ) : (
                            <span className="text-slate-600">{DASH}</span>
                          )}
                        </TableCell>
                        <TableCell className="text-right tabular-nums">
                          {p.rank !== null
                            ? `${p.rank}${denom ? ` / ${denom}` : ''}`
                            : DASH}
                        </TableCell>
                        <TableCell className="whitespace-nowrap">
                          {matchedPapers.length > 0 ? (
                            <div className="flex flex-wrap gap-1.5">
                              {matchedPapers.map((entry) => {
                                const pv = entry.paper_version
                                const hasLoss = entry.loss_count > 0
                                const labelText = hasLoss
                                  ? `失分 ${String(entry.loss_count)} 题（-${formatScoreNum(entry.loss_sum)}分）`
                                  : entry.summary.valid_unit_count > 0
                                    ? '全对（0 失分）'
                                    : '查看小题明细'
                                return (
                                  <button
                                    key={pv.id}
                                    type="button"
                                    data-testid={`profile-loss-list-btn-${String(pv.id)}`}
                                    onClick={() => {
                                      setLossDrawerPaper(entry)
                                      setLossDrawerOpen(true)
                                    }}
                                    className={`inline-flex items-center gap-1 rounded border px-2 py-0.5 text-xs transition ${
                                      hasLoss
                                        ? 'border-rose-200 bg-rose-50 font-medium text-rose-700 hover:bg-rose-100'
                                        : 'border-slate-200 bg-white text-slate-700 hover:bg-slate-50'
                                    }`}
                                  >
                                    <span>{labelText}</span>
                                    <span className="text-[10px] text-slate-500">
                                      {matchedPapers.length > 1 ? `${pv.paper_variant} ` : ''}v{String(pv.version_no)}·r{String(pv.revision_counter)}
                                    </span>
                                  </button>
                                )
                              })}
                            </div>
                          ) : (
                            <span className="text-xs text-slate-400">{DASH}</span>
                          )}
                        </TableCell>
                        <TableCell>
                          {p.sourceDomain === 'homeroom' ? (
                            <Badge variant="outline">来自班主任同步</Badge>
                          ) : (
                            <Badge variant="secondary">教学工作台</Badge>
                          )}
                        </TableCell>
                      </TableRow>
                    )
                  })}
                </TableBody>
              </Table>
            </div>
          ) : (
            <EmptyState title="暂无考试记录" />
          )}
          {(() => {
            const matchedIds = new Set<number>()
            for (const point of metricSeries?.points ?? []) {
              for (const entry of matchStudentPapersToExam(itemPapers, {
                examKey: point.examKey,
                examName: point.meta.examName,
                examDate: point.meta.examDate,
                subject: point.meta.subject,
              })) {
                matchedIds.add(entry.paper_version.id)
              }
            }
            const extraPapers = itemPapers.filter((p) => {
              if (matchedIds.has(p.paper_version.id)) return false
              if (activeTerm) {
                const ed = p.paper_version.exam_date
                if (!ed) return false
                if (activeTerm.start_date && ed < activeTerm.start_date) return false
                if (activeTerm.end_date && ed > activeTerm.end_date) return false
              }
              return true
            })
            if (extraPapers.length === 0) return null
            return (
              <div className="mt-4 rounded-md border border-slate-200 bg-slate-50/70 p-3">
                <div className="text-xs font-medium text-slate-700">
                  其他已导入小题分析场次（点击查看个人失分题清单）
                </div>
                <div className="mt-2 flex flex-wrap gap-2">
                  {extraPapers.map((entry) => {
                    const pv = entry.paper_version
                    const hasLoss = entry.loss_count > 0
                    return (
                      <button
                        key={pv.id}
                        type="button"
                        data-testid={`profile-loss-list-btn-${String(pv.id)}`}
                        onClick={() => {
                          setLossDrawerPaper(entry)
                          setLossDrawerOpen(true)
                        }}
                        className={`inline-flex items-center gap-1.5 rounded border px-2.5 py-1 text-xs transition ${
                          hasLoss
                            ? 'border-rose-200 bg-rose-50 font-medium text-rose-700 hover:bg-rose-100'
                            : 'border-slate-200 bg-white text-slate-700 hover:bg-slate-100'
                        }`}
                      >
                        <span>{pv.exam_name}</span>
                        <span>
                          {hasLoss
                            ? `失分 ${String(entry.loss_count)} 题（-${formatScoreNum(entry.loss_sum)}分）`
                            : entry.summary.valid_unit_count > 0
                              ? '全对'
                              : '暂无有效分'}
                        </span>
                        <span className="text-[10px] text-slate-500">
                          v{String(pv.version_no)}·r{String(pv.revision_counter)}
                        </span>
                      </button>
                    )
                  })}
                </div>
              </div>
            )
          })()}
        </CardContent>
      </Card>
      </ProfileSection>
      <ProfileSection section="作业">
        {personId != null && <HomeworkCard mode="teaching" personId={personId} scopeQ={scopeQ} />}
      </ProfileSection>
      <ProfileSection section="记录">
        {personId != null && <StudentNotes mode="teaching" personId={personId} scopeQ={scopeQ} />}
        {personId != null && <InterventionCard mode="teaching" personId={personId} scopeQ={scopeQ} />}
      </ProfileSection>

      {/* E1 (#24) 与班级矩阵共用同一套个人失分题清单侧栏插槽 */}
      <StudentItemDetailDrawer
        open={lossDrawerOpen}
        onOpenChange={setLossDrawerOpen}
        paperVersionId={lossDrawerPaper?.paper_version.id ?? null}
        identityId={personId}
        studentNameHint={name || null}
        classLabelHint={lossDrawerPaper?.student.class_label ?? classHeaderText ?? null}
        academicYearId={academicYearId}
        subject={lossDrawerPaper?.paper_version.subject ?? subject}
        teachingClassId={lossDrawerPaper?.student.teaching_class_id ?? teachingClassId}
        renderFooterActions={(detail) =>
          personId != null && lossDrawerPaper != null ? (
            <div className="flex items-center justify-between gap-2">
              <span className="text-xs text-slate-500">
                共失分 {String(detail.summary.lost_unit_count)} 题
              </span>
              <Button
                size="sm"
                data-testid="profile-assign-correction-btn"
                onClick={() => {
                  setLossDrawerOpen(false)
                  setCorrDialogOpen(true)
                }}
              >
                为该生布置订正
              </Button>
            </div>
          ) : null
        }
      />
      {lossDrawerPaper && personId != null ? (
        <CorrectionAssignDialog
          open={corrDialogOpen}
          onOpenChange={setCorrDialogOpen}
          paperVersionId={lossDrawerPaper.paper_version.id}
          examName={lossDrawerPaper.paper_version.exam_name}
          paperVariant={lossDrawerPaper.paper_version.paper_variant}
          versionNo={lossDrawerPaper.paper_version.version_no}
          revisionCounter={lossDrawerPaper.paper_version.revision_counter}
          academicYearId={academicYearId}
          subject={lossDrawerPaper.paper_version.subject}
          availableClasses={[
            {
              teaching_class_id: lossDrawerPaper.student.teaching_class_id,
              class_label: lossDrawerPaper.student.class_label,
            },
          ]}
          defaultTeachingClassId={lossDrawerPaper.student.teaching_class_id}
          availableUnits={[]}
          presetIdentityIds={[personId]}
          presetStudentLabel={name || null}
          defaultMode="personal_loss"
        />
      ) : null}
    </div>
  )
}
