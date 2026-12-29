'use client'

/**
 * 班主任学生档案全景组件。
 *
 * 核心功能：
 * 1. 按当前绑定的行政班加载学生名册，支持顶部即时搜索与快速切换学生（URL ?person_id= 同步）；
 * 2. 学生基本资料卡（姓名、当前学号、座号、状态、学号演进历史）；
 * 3. 核心 KPI（最新总分、历次考试、成长记录条数）；
 * 4. 历次成绩雷达卡（每场考试一个多边形重叠，轴值统一 0-100 位次分，2026-10-25）；
 * 5. 历次走势卡（图A1 语数英/全科·年级前% + 图A2 加三·等级分（标准不同分图），
 *    图B 总分·校名次；图例按钮点选筛选）；
 * 6. 历次各科成绩明细表（多总分口径列 + 校名次小字 + 选修等级分小字；缺考严格显示「—」不转 0）；
 * 7. 班主任专属成长档案（谈话/家访/沟通，支持即时记录与跟进）；
 * 8. 个人作业与成绩分析（全科并列卡，StudentHomeworkSubjectsCard，homeroom 域）；
 * 9. 作业缺交记录卡片（HomeworkCard，homeroom 域；默认展开近 14 天异常，更早折叠）；
 * 10. 快捷打印家长会一页纸报告入口。
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import Link from 'next/link'
import { useRouter, useSearchParams } from 'next/navigation'
import {
  AlertCircle,
  ArrowDownRight,
  ArrowUpRight,
  ChevronLeft,
  ChevronRight,
  FileText,
  LineChart as LineChartIcon,
  Minus,
  NotebookPen,
  Radar as RadarIcon,
  Search,
  User,
  Users,
} from 'lucide-react'
import {
  LineChart,
  Line,
  ResponsiveContainer,
  Tooltip as RTooltip,
  XAxis as RXAxis,
  YAxis as RYAxis,
} from 'recharts'

import {
  fetchClasses,
  homeworkSemesters,
  fetchSharedConfig,
  fetchStudents,
  getStudentReport,
  listTerms,
  type StudentReportResponse,
  type WorkspaceStudent,
} from '@/lib/api-v1'
import {
  buildHomeroomTotalRankChart,
  compareComparableValues,
  disambiguateExamLabels,
  gradeLabelOf,
  NO_GRADE_RANK_INFERENCE_NOTE,
  RANKLESS_TOTAL_TYPES,
  stableExamKey,
  type HomeroomExamMatrixRow,
} from '@/lib/comparable-series'
import { apiErrorMessage } from '@/components/link/error-text'
import { useWorkspace, WorkspaceSwitcher } from '@/lib/workspace'
import { updateProfileTermQuery } from '@/lib/student-profile'
import { parsePositiveInt, resolveHomeroomUrlScope } from '@/lib/follow-up-sync'
import { displayStudentId } from '@/lib/student-id'
import { analysisScopeQuery } from '@/components/scores/shared'
import { Avatar, AvatarFallback } from '@/components/ui/avatar'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Skeleton } from '@/components/ui/skeleton'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import HomeworkCard from '@/components/HomeworkCard'
import StudentHomeworkSubjectsCard from '@/components/students/StudentHomeworkSubjectsCard'
import {
  resolveRadarSubjectStandards,
  StudentScoreRadar,
  totalTypeLabel,
  type RadarExamRow,
} from '@/components/students/StudentScoreRadar'
import {
  MultiExamComparisonView,
  useMultiExamComparisonState,
} from '@/components/students/MultiExamComparisonView'
import {
  buildHomeroomSubjectTrendChart,
  syncHiddenSubjectsOnFocusChange,
  type MultiExamRecord,
  type TermWindow,
} from '@/lib/multi-exam-comparison'
import StudentNotes from '@/components/StudentNotes'
import InterventionCard from '@/components/student/InterventionCard'
import { DiagnosisCard } from '@/components/student/DiagnosisCard'
import { ProfileActions, ProfileAttention, ProfilePresentation, ProfileSection, RecentProfileExams } from './StudentProfileOverview'
import { cn } from '@/lib/utils'

const DASH = '—'

/** 图B 名次走势不参与的无名次总分口径（+3=等级分之和，与雷达总分轴/段位口径一致）。 */
const PROFILE_RANKLESS_TOTALS = RANKLESS_TOTAL_TYPES

function fmtDate(v: string | null | undefined): string {
  return v ? v.slice(0, 10) : DASH
}

function fmtScore(v: number | null | undefined): string {
  if (v == null) return DASH
  return Number.isInteger(v) ? String(v) : v.toFixed(1)
}

/** KPI「最新考试总分」较上一场同口径的涨跌徽标：复用共享比较函数，任一侧缺失不显示，持平标「持平」。 */
function KpiDiffBadge({ latest, prev }: { latest: number | null; prev: number | null | undefined }) {
  const cmp = compareComparableValues({ value: prev }, { value: latest }, 'raw_score')
  if (!cmp.comparable || cmp.value == null) return null
  return (
    <span
      className={cn(
        'inline-flex items-center text-xs font-medium',
        cmp.direction === 'improved'
          ? 'text-success-600'
          : cmp.direction === 'declined'
            ? 'text-danger-600'
            : 'text-slate-500',
      )}
    >
      {cmp.direction === 'improved' ? (
        <ArrowUpRight className="h-3 w-3" />
      ) : cmp.direction === 'declined' ? (
        <ArrowDownRight className="h-3 w-3" />
      ) : (
        <Minus className="h-3 w-3" />
      )}
      {cmp.direction === 'flat' ? '持平' : cmp.value > 0 ? `+${cmp.value.toFixed(1)}` : cmp.value.toFixed(1)}
    </span>
  )
}

function nameInitial(name: string | null): string {
  if (!name) return '?'
  return name.trim().charAt(0)
}

function statusLabel(s: string | null): string {
  if (s == null || s === 'active' || s === '') return '在班'
  if (s === 'transferred') return '已转出'
  if (s === 'graduated') return '已毕业'
  return s
}

/** 报告响应的 grade_percentile 为 0–1，统一转百分数（0–100，两位小数）。 */
function reportPercentile(v: number | null | undefined): number | null {
  return v != null ? Math.round(v * 10000) / 100 : null
}

/** 历次考试明细行：以稳定 exam_key 为主键，各科×全部总分口径（含名次实际取值列与回退说明）。 */
type ExamMatrixRow = HomeroomExamMatrixRow

/** 走势折线分类色板（学科与总分口径共用，按键在全序列中的位置取色，切换显隐不漂移）。 */
const TREND_LINE_COLORS = [
  '#2563eb',
  '#dc2626',
  '#16a34a',
  '#9333ea',
  '#ea580c',
  '#0891b2',
  '#65a30d',
  '#db2777',
  '#475569',
]

function trendLineColor(keys: string[], key: string): string {
  return TREND_LINE_COLORS[keys.indexOf(key) % TREND_LINE_COLORS.length]
}

export function HomeroomProfileView() {
  const router = useRouter()
  const searchParams = useSearchParams()
  const { filter, setFilter, scope, scopeError, generation, switching, mode } = useWorkspace()
  const urlAcademicYearId = parsePositiveInt(searchParams.get('academic_year_id'))
  const urlClassId = parsePositiveInt(searchParams.get('class_id'))
  const urlTermId = parsePositiveInt(searchParams.get('term_id'))
  const requestedPerson = searchParams.get('person_id') || searchParams.get('student_id')
  const attentionExam = searchParams.get('exam_key') ?? undefined
  const resolvedUrlScope = useMemo(
    () => resolveHomeroomUrlScope(filter, urlAcademicYearId, urlClassId),
    [filter.academic_year_id, filter.class_id, filter.term_id, urlAcademicYearId, urlClassId],
  )
  const lastSyncedUrlScopeRef = useRef<string>('')
  useEffect(() => {
    if (mode !== 'homeroom') return
    if (urlAcademicYearId === undefined && urlClassId === undefined) return
    const key = `${urlAcademicYearId ?? ''}:${urlClassId ?? ''}`
    if (lastSyncedUrlScopeRef.current === key) return
    if (resolvedUrlScope.filterPatch) {
      setFilter(resolvedUrlScope.filterPatch)
    } else {
      lastSyncedUrlScopeRef.current = key
    }
  }, [mode, urlAcademicYearId, urlClassId, resolvedUrlScope.filterPatch, setFilter])
  const scopeQ = useMemo(() => {
    const base = analysisScopeQuery(filter)
    return {
      ...base,
      academic_year_id: resolvedUrlScope.academic_year_id,
      class_id: resolvedUrlScope.class_id,
      term_id: urlTermId ?? resolvedUrlScope.term_id,
    }
  }, [filter, resolvedUrlScope, urlTermId])

  // 名册状态
  const [students, setStudents] = useState<WorkspaceStudent[] | null>(null)
  const [rosterError, setRosterError] = useState<string | null>(null)

  // 选中的学生
  const [selectedPersonId, setSelectedPersonId] = useState<string | null>(() => {
    return requestedPerson
  })
  const [searchKw, setSearchKw] = useState('')

  // 档案详情数据
  const [loadedReport, setReport] = useState<{ key: string; data: StudentReportResponse } | null>(null)
  const [presenting, setPresenting] = useState(false)
  const [retryReport, setRetryReport] = useState(0)
  const reportKey = JSON.stringify([selectedPersonId, scopeQ, generation])
  const report = loadedReport?.key === reportKey ? loadedReport.data : null
  const [reportLoading, setReportLoading] = useState(false)
  const [reportError, setReportError] = useState<string | null>(null)

  // 学年学期列表（用于落实「全学期」与「全学年」边界）
  const [terms, setTerms] = useState<TermWindow[]>([])
  const [localTermId, setLocalTermId] = useState<string | null>(null)

  const rosterReqRef = useRef(0)
  const reportReqRef = useRef(0)

  // 1. 加载当前行政班学生名册
  const loadRoster = useCallback(() => {
    const req = ++rosterReqRef.current
    setStudents(null)
    setRosterError(null)

    if (mode !== 'homeroom') return
    if (scopeError != null) {
      setStudents([])
      setRosterError(`工作台范围解析失败：${apiErrorMessage(scopeError)}`)
      return
    }
    if (scope == null) return

    const resolveRoster = async () => {
      let academicYearId = scopeQ.academic_year_id
      if (academicYearId === undefined) {
        const config = await fetchSharedConfig()
        academicYearId = config.current_academic_year?.id
      }
      if (academicYearId === undefined) {
        throw new Error('未配置当前学年，无法确定行政班名册范围')
      }
      const catalog = await fetchClasses(academicYearId)
      if (catalog.homeroom == null) {
        throw new Error(`学年 ${catalog.academic_year_name} 未找到本人绑定的行政班`)
      }
      return fetchStudents('homeroom', {
        ...scopeQ,
        academic_year_id: academicYearId,
        class_id: catalog.homeroom.class_id,
      })
    }

    void resolveRoster()
      .then((r) => {
        if (req !== rosterReqRef.current) return
        const list = r.students ?? []
        setStudents(list)
        setSelectedPersonId((prev) => {
          if (requestedPerson) return requestedPerson
          if (prev && list.some((student) => String(student.person_id) === prev)) return prev
          const activeFirst = list.find((s) => s.status === 'active' || !s.status)
          return activeFirst ? String(activeFirst.person_id) : (list[0] ? String(list[0].person_id) : null)
        })
      })
      .catch((err: unknown) => {
        if (req !== rosterReqRef.current) return
        setStudents([])
        setRosterError(apiErrorMessage(err))
      })
  }, [mode, scope, scopeError, scopeQ, requestedPerson])

  useEffect(() => {
    loadRoster()
  }, [loadRoster, generation])

  useEffect(() => {
    if (requestedPerson) setSelectedPersonId(requestedPerson)
  }, [requestedPerson])

  // 选人时替换 URL 参数
  const selectStudent = useCallback(
    (id: string) => {
      setSelectedPersonId(id)
      const url = new URL(window.location.href)
      url.searchParams.set('person_id', id)
      url.searchParams.delete('student_id')
      window.history.replaceState(null, '', url.toString())
    },
    [],
  )

  // 2. 加载选中学生的档案数据
  // 学年口径与名册/诊断卡同源：优先用户所选学年 scopeQ.academic_year_id（loadRoster
  // 解析行政班用的同一来源）；未选学年时不传参数，由后端按默认学年解析——否则后端
  // 取最新学年，历史学年的成绩事实会整页查空（A2 修复）。
  useEffect(() => {
    if (mode !== 'homeroom' || !selectedPersonId) {
      setReport(null)
      return
    }
    const req = ++reportReqRef.current
    setReportLoading(true)
    setReportError(null)

    if (!parsePositiveInt(selectedPersonId)) {
      setReportError('学生编号无效')
      setReportLoading(false)
      return
    }
    getStudentReport(Number(selectedPersonId), scopeQ.academic_year_id, scopeQ.term_id, scopeQ.class_id)
      .then((data) => {
        if (req !== reportReqRef.current) return
        setReport({ key: reportKey, data })
        setReportLoading(false)
      })
      .catch((err: unknown) => {
        if (req !== reportReqRef.current) return
        setReport(null)
        setReportError(apiErrorMessage(err))
        setReportLoading(false)
      })
    return () => { reportReqRef.current += 1 }
  }, [mode, selectedPersonId, reportKey, retryReport, scopeQ.academic_year_id, scopeQ.term_id, scopeQ.class_id])

  const effectiveAcademicYearId =
    report?.metadata?.scope?.academic_year_id ?? scopeQ.academic_year_id ?? null

  // 加载当前学年学期目录（优先 /shared/terms；若为空则回退 /homework/semesters 非假期条目）
  useEffect(() => {
    if (effectiveAcademicYearId == null) {
      setTerms([])
      return
    }
    let cancelled = false
    listTerms(effectiveAcademicYearId)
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
          const hw = await homeworkSemesters(effectiveAcademicYearId)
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
  }, [effectiveAcademicYearId])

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
      if (updateProfileTermQuery(url.searchParams, scopeQ.term_id, termId)) {
        window.history.replaceState(null, '', url)
      }
      if (term == null) {
        setLocalTermId(null)
        if (filter.term_id !== undefined) setFilter({ term_id: undefined })
        return
      }
      if (term.is_shared_term && typeof term.id === 'number') {
        setLocalTermId(null)
        setFilter({ term_id: term.id })
      } else {
        setLocalTermId(nextLocalTermId)
        if (filter.term_id !== undefined) setFilter({ term_id: undefined })
      }
    },
    [filter.term_id, localTermId, scopeQ.term_id, setFilter],
  )

  // 过滤后的学生列表（按拼音/姓名/学号）
  const filteredStudents = useMemo(() => {
    if (!students) return []
    const kw = searchKw.trim()
    if (!kw) return students
    return students.filter(
      (s) =>
        (s.name ?? '').includes(kw) ||
        (s.alias ?? '').includes(kw),
    )
  }, [students, searchKw])

  // 当前选中的学生对象
  const currentStudent = useMemo(() => {
    if (!students || !selectedPersonId) return null
    return students.find((s) => String(s.person_id) === selectedPersonId) ?? null
  }, [students, selectedPersonId])

  // 上一位 / 下一位
  const currentIndex = useMemo(() => {
    if (!students || !selectedPersonId) return -1
    return students.findIndex((s) => String(s.person_id) === selectedPersonId)
  }, [students, selectedPersonId])

  const goPrev = () => {
    if (currentIndex > 0 && students) {
      selectStudent(String(students[currentIndex - 1].person_id))
    }
  }

  const goNext = () => {
    if (students && currentIndex >= 0 && currentIndex < students.length - 1) {
      selectStudent(String(students[currentIndex + 1].person_id))
    }
  }

  // 历次考试明细整合：按稳定 exam_key 分组（同名不同事件/不同日期严格不覆盖），
  // 各科（原始分+选修等级分）× 全部总分口径（分数+校名次+实际取值列），不再只取 totals[0]
  const examMatrix = useMemo<ExamMatrixRow[]>(() => {
    if (!report) return []
    const examMap = new Map<string, Omit<ExamMatrixRow, 'exam_label'>>()

    const rowOf = (
      exam_key: string,
      exam_name: string,
      exam_date: string | null,
      grade: number | null,
    ): Omit<ExamMatrixRow, 'exam_label'> => {
      let row = examMap.get(exam_key)
      if (!row) {
        row = { exam_key, exam_name, exam_date: exam_date ?? null, grade: grade ?? null, subjects: {}, totals: {} }
        examMap.set(exam_key, row)
      }
      if (!row.exam_date && exam_date) row.exam_date = exam_date
      if (row.grade == null && grade != null) row.grade = grade
      return row
    }

    // 填充全部总分口径（列顺序由 totalTypes 按 report.totals 顺序另行渲染）
    for (const t of report.totals ?? []) {
      for (const e of t.exams) {
        rowOf(stableExamKey(e), e.exam_name, e.exam_date ?? null, e.grade ?? null).totals[t.total_type] = {
          score: e.score,
          rank: e.rank ?? null,
          percentile: reportPercentile(e.grade_percentile),
          rank_column: e.rank_column ?? null,
          rank_fallback_used: e.rank_fallback_used ?? null,
          rank_rule: e.rank_rule ?? null,
        }
      }
    }

    // 填充各科成绩（原始分 + 选修等级分）
    for (const sub of report.subjects ?? []) {
      for (const e of sub.exams) {
        rowOf(stableExamKey(e), e.exam_name, e.exam_date ?? null, e.grade ?? null).subjects[sub.subject] = {
          score: e.score,
          grade_score: e.grade_score ?? null,
          percentile: reportPercentile(e.grade_percentile),
        }
      }
    }

    const list = Array.from(examMap.values())
    list.sort(
      (a, b) =>
        (a.exam_date ?? '').localeCompare(b.exam_date ?? '') ||
        a.exam_name.localeCompare(b.exam_name) ||
        a.exam_key.localeCompare(b.exam_key),
    )
    return disambiguateExamLabels(list)
  }, [report])

  // 全部出现的学科名（顺序即后端规范学科序：语数英→物化生政史地）
  const allSubjects = useMemo(() => {
    if (!report?.subjects) return []
    return report.subjects.map((s) => s.subject)
  }, [report])

  // 总分口径列表（顺序即后端规范序，数组顺序即展示顺序）
  const totalTypes = useMemo(() => (report?.totals ?? []).map((t) => t.total_type), [report])

  // 走势图例筛选：默认全显，按钮点选切换；切换学生后复位
  const [hiddenSubjects, setHiddenSubjects] = useState<Set<string>>(new Set())
  const [hiddenTotals, setHiddenTotals] = useState<Set<string>>(new Set())
  const [soloSubjectMode, setSoloSubjectMode] = useState(false)

  useEffect(() => {
    setHiddenSubjects(new Set())
    setHiddenTotals(new Set())
    setSoloSubjectMode(false)
  }, [selectedPersonId])

  const toggleSubject = useCallback((subject: string) => {
    setSoloSubjectMode(false)
    setHiddenSubjects((prev) => {
      const next = new Set(prev)
      if (next.has(subject)) next.delete(subject)
      else next.add(subject)
      return next
    })
  }, [])

  const toggleTotal = useCallback((totalType: string) => {
    setHiddenTotals((prev) => {
      const next = new Set(prev)
      if (next.has(totalType)) next.delete(totalType)
      else next.add(totalType)
      return next
    })
  }, [])

  // B1 (#8)：多场对比共享状态（默认近 5 场，支持近 3/5/全学期/自选多场，sessionStorage 持久化返回保留）
  const multiExamRecords = useMemo<MultiExamRecord[]>(
    () =>
      examMatrix.map((row) => ({
        exam_key: row.exam_key,
        exam_name: row.exam_name,
        exam_label: row.exam_label,
        exam_date: row.exam_date,
        grade: row.grade,
        subjects: Object.fromEntries(
          Object.entries(row.subjects).map(([s, c]) => [
            s,
            {
              present: true,
              score: c.score,
              grade_score: c.grade_score,
              percentile: c.percentile,
            },
          ]),
        ),
        totals: Object.fromEntries(
          Object.entries(row.totals).map(([t, c]) => [
            t,
            {
              present: true,
              score: c.score,
              rank: c.rank,
              percentile: c.percentile,
              rank_column: c.rank_column,
              rank_fallback_used: c.rank_fallback_used,
              rank_rule: c.rank_rule,
            },
          ]),
        ),
      })),
    [examMatrix],
  )

  const comparisonState = useMultiExamComparisonState({
    mode: 'homeroom',
    personId: selectedPersonId ?? 'none',
    academicYearId: effectiveAcademicYearId,
    activeTerm,
    exams: multiExamRecords,
    subjects: allSubjects,
  })

  // 点击矩阵新学科时同步趋势图例：单科模式跟随切换，多科模式若目标科已隐藏则恢复显示并保留其余选择
  const handleFocusSubject = useCallback(
    (subject: string | null) => {
      comparisonState.setFocusedSubject(subject)
      setHiddenSubjects((prev) =>
        syncHiddenSubjectsOnFocusChange({
          allSubjects,
          prevHidden: prev,
          soloMode: soloSubjectMode,
          nextFocused: subject,
        }),
      )
    },
    [comparisonState.setFocusedSubject, allSubjects, soloSubjectMode],
  )

  const syncedComparisonState = useMemo(
    () => ({
      ...comparisonState,
      setFocusedSubject: handleFocusSubject,
    }),
    [comparisonState, handleFocusSubject],
  )

  // 三视图统一按共享考试选择过滤（严格保持时间顺序）
  const selectedExamMatrix = useMemo(() => {
    const keySet = new Set(comparisonState.selectedExamKeys)
    return examMatrix.filter((row) => keySet.has(row.exam_key))
  }, [examMatrix, comparisonState.selectedExamKeys])

  // 图A 学科按标准分组（2026-10-25 用户拍板）：任一考试有等级分 → 等级分组（加三），
  // 否则 → 年级前%组（语数英/高一全科）；两组都非空时刻度不同分图展示，数据驱动不依赖年级配置
  const gradeSubjects = useMemo(
    () => allSubjects.filter((s) => examMatrix.some((r) => r.subjects[s]?.grade_score != null)),
    [allSubjects, examMatrix],
  )
  const percentileSubjects = useMemo(
    () => allSubjects.filter((s) => !gradeSubjects.includes(s)),
    [allSubjects, gradeSubjects],
  )

  // 图A1 数据：按可比键（含年级）分段建图，跨年级保留两点但物理断线
  const percentileTrendChart = useMemo(
    () =>
      buildHomeroomSubjectTrendChart(selectedExamMatrix, percentileSubjects, 'percent_rank', {
        academicYearId: effectiveAcademicYearId,
      }),
    [selectedExamMatrix, percentileSubjects, effectiveAcademicYearId],
  )

  // 图A2 数据：加三等级分（40–70），按可比键（含年级）分段建图，跨年级保留两点但物理断线
  const gradeTrendChart = useMemo(
    () =>
      buildHomeroomSubjectTrendChart(selectedExamMatrix, gradeSubjects, 'grade_score', {
        academicYearId: effectiveAcademicYearId,
      }),
    [selectedExamMatrix, gradeSubjects, effectiveAcademicYearId],
  )

  // 图B 数据：按 rank_column 分段建图（学籍排名 ↔ 年级排名切换时物理断线并说明；+3 无名次不参与）
  const rankTotalTypes = useMemo(
    () => totalTypes.filter((t) => !PROFILE_RANKLESS_TOTALS.has(t)),
    [totalTypes],
  )
  const totalRankChart = useMemo(
    () =>
      buildHomeroomTotalRankChart(selectedExamMatrix, rankTotalTypes, {
        academicYearId: report?.metadata?.scope?.academic_year_id ?? scopeQ.academic_year_id ?? null,
      }),
    [selectedExamMatrix, rankTotalTypes, report?.metadata?.scope?.academic_year_id, scopeQ.academic_year_id],
  )

  // 雷达学科轴口径基于完整 examMatrix 计算，避免筛选子集时从等级分跳变为前百分比
  const allRadarStandards = useMemo(
    () =>
      resolveRadarSubjectStandards(
        examMatrix.map((row) => ({
          exam_key: row.exam_key,
          exam_name: row.exam_label,
          exam_date: row.exam_date,
          subjects: Object.fromEntries(
            Object.entries(row.subjects).map(([s, c]) => [s, { percentile: c.percentile, grade_score: c.grade_score }]),
          ),
          totals: Object.fromEntries(
            Object.entries(row.totals).map(([t, c]) => [t, { percentile: c.percentile, rank: c.rank }]),
          ),
        })),
      ),
    [examMatrix],
  )

  // 雷达数据行（组装见 StudentScoreRadar 的 RadarExamRow 契约，键用稳定 exam_key）
  const radarRows = useMemo<RadarExamRow[]>(
    () =>
      selectedExamMatrix.map((row) => ({
        exam_key: row.exam_key,
        exam_name: row.exam_label,
        exam_date: row.exam_date,
        subjects: Object.fromEntries(
          Object.entries(row.subjects).map(([s, c]) => [s, { percentile: c.percentile, grade_score: c.grade_score }]),
        ),
        totals: Object.fromEntries(
          Object.entries(row.totals).map(([t, c]) => [t, { percentile: c.percentile, rank: c.rank }]),
        ),
      })),
    [selectedExamMatrix],
  )

  const soloFocusedSubject = useCallback(() => {
    const target = comparisonState.focusedSubject
    if (!target) return
    const others = allSubjects.filter((s) => s !== target)
    const alreadySolo =
      soloSubjectMode ||
      (others.length > 0 && others.every((s) => hiddenSubjects.has(s)) && !hiddenSubjects.has(target))
    if (alreadySolo) {
      setSoloSubjectMode(false)
      setHiddenSubjects(new Set())
    } else {
      setSoloSubjectMode(true)
      setHiddenSubjects(new Set(others))
    }
  }, [allSubjects, comparisonState.focusedSubject, hiddenSubjects, soloSubjectMode])

  const visiblePercentileSubjects = percentileSubjects.filter((s) => !hiddenSubjects.has(s))
  const visibleGradeSubjects = gradeSubjects.filter((s) => !hiddenSubjects.has(s))
  const visibleRankTotals = rankTotalTypes.filter((t) => !hiddenTotals.has(t))
  const visibleRankBreakNotices = useMemo(
    () => totalRankChart.breakNotices.filter((n) => !hiddenTotals.has(n.totalType)),
    [totalRankChart.breakNotices, hiddenTotals],
  )

  // KPI「最新考试总分」取数与历次考试记录同源：examMatrix 末行=最新一场（各口径同场可比），
  // 倒数第二行=上一场（同口径涨跌对比）；某口径该场缺失显示「—」，不回退到更早一场。
  const latestExamRow = examMatrix.length > 0 ? examMatrix[examMatrix.length - 1] : null
  const prevExamRow = examMatrix.length > 1 ? examMatrix[examMatrix.length - 2] : null

  // 门禁：若当前处于 teaching 工作台，引导切换
  if (mode === 'teaching') {
    return (
      <div className="space-y-6">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-slate-900">学生档案</h1>
          <p className="mt-1 text-sm text-slate-500">按行政班全科组织，属班主任工作台</p>
        </div>
        <Card>
          <CardContent className="flex flex-col items-center justify-center gap-3 py-10 text-center">
            <Users className="h-8 w-8 text-slate-300" />
            <p className="text-sm text-slate-600">
              全科与成长档案属班主任工作台；教学工作台请在「学生档案」查看任教学科学生。
            </p>
            <Button asChild>
              <Link href="/student">进入教学学生档案</Link>
            </Button>
            <WorkspaceSwitcher />
          </CardContent>
        </Card>
      </div>
    )
  }

  if (presenting) {
    return <ProfilePresentation exams={report ? comparisonState.allExamsChronological : []}
      subjects={allSubjects} onExit={() => setPresenting(false)} />
  }

  return (
    <div className="space-y-4 print:hidden">
      {/* 顶部标题与操作栏 */}
      <div className="flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-slate-900">学生档案</h1>
          {switching && <p role="status" className="text-sm text-slate-700">正在切换工作台范围…</p>}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {report && selectedPersonId && (
            <ProfileActions mode="homeroom" personId={selectedPersonId} scope={scopeQ}
              exams={multiExamRecords} examKey={attentionExam} onPresent={() => setPresenting(true)} />
          )}
          <Button variant="outline" size="sm" asChild>
            <Link href="/homeroom/students">
              <FileText className="h-4 w-4" aria-hidden="true" />
              学生信息
            </Link>
          </Button>
        </div>
      </div>

      {/* 学生切换与筛选栏 */}
      <Card>
        <CardContent className="flex flex-col gap-3 p-4 sm:flex-row sm:items-center sm:justify-between">
          <div className="flex flex-1 flex-col gap-2 sm:flex-row sm:items-center">
            <div className="relative w-full sm:w-56">
              <Search className="absolute left-2.5 top-2.5 h-4 w-4 text-slate-600" />
              <Input
                aria-label="搜索学生姓名或学号"
                placeholder="搜索学生姓名 / 学号"
                value={searchKw}
                onChange={(e) => setSearchKw(e.target.value)}
                className="h-9 pl-9 text-xs"
              />
            </div>
            <div className="w-full sm:w-60">
              <Select
                value={selectedPersonId ?? undefined}
                onValueChange={selectStudent}
                disabled={!students || students.length === 0}
              >
                <SelectTrigger className="h-9 text-xs" aria-label="选择学生">
                  <SelectValue placeholder={students ? '选择学生' : '加载名册中…'} />
                </SelectTrigger>
                <SelectContent className="max-h-72">
                  {filteredStudents.map((s) => (
                    <SelectItem key={String(s.person_id)} value={String(s.person_id)}>
                      {s.name ?? '（未命名）'} {s.alias ? `(${s.alias})` : ''}{' '}
                      {s.status && s.status !== 'active' ? `[${statusLabel(s.status)}]` : ''}
                    </SelectItem>
                  ))}
                  {filteredStudents.length === 0 && (
                    <div className="p-2 text-center text-xs text-slate-600">无匹配学生</div>
                  )}
                </SelectContent>
              </Select>
            </div>
          </div>

          <div className="flex items-center justify-end gap-1.5 text-xs text-slate-500">
            <span>
              共 {students?.length ?? 0} 人
              {currentIndex >= 0 ? ` (第 ${currentIndex + 1} 位)` : ''}
            </span>
            <Button
              variant="ghost"
              size="sm"
              className="h-8 px-2"
              onClick={goPrev}
              disabled={currentIndex <= 0}
              aria-label="上一位学生"
            >
              <ChevronLeft className="h-4 w-4" />
            </Button>
            <Button
              variant="ghost"
              size="sm"
              className="h-8 px-2"
              onClick={goNext}
              disabled={!students || currentIndex >= students.length - 1}
              aria-label="下一位学生"
            >
              <ChevronRight className="h-4 w-4" />
            </Button>
          </div>
        </CardContent>
      </Card>

      {/* 异常或空状态 */}
      {rosterError ? (
        <Card>
          <CardContent className="flex flex-col items-center justify-center gap-3 py-10 text-center">
            <AlertCircle className="h-8 w-8 text-amber-400" />
            <p className="text-sm text-slate-600">{rosterError}</p>
            <Button variant="outline" size="sm" onClick={loadRoster}>
              重试
            </Button>
          </CardContent>
        </Card>
      ) : !selectedPersonId ? (
        <Card>
          <CardContent className="flex flex-col items-center justify-center gap-2 py-12 text-center">
            <User className="h-10 w-10 text-slate-300" />
            <p className="text-base font-medium text-slate-700">请选择学生查看档案</p>
            <p className="text-xs text-slate-600">可在上方选择器中快速切换或按姓名查找行政班学生。</p>
          </CardContent>
        </Card>
      ) : reportLoading && !report ? (
        <div className="space-y-4">
          <Skeleton className="h-24 w-full" />
          <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
            <Skeleton className="h-20 w-full" />
            <Skeleton className="h-20 w-full" />
            <Skeleton className="h-20 w-full" />
          </div>
          <Skeleton className="h-64 w-full" />
        </div>
      ) : reportError ? (
        <Card>
          <CardContent className="flex flex-col items-center justify-center gap-3 py-10 text-center">
            <AlertCircle className="h-8 w-8 text-amber-400" />
            <p className="text-sm text-slate-600">{reportError}</p>
            <Button
              variant="outline"
              size="sm"
              onClick={() => setRetryReport((value) => value + 1)}
            >
              重试
            </Button>
          </CardContent>
        </Card>
      ) : report ? (
        <>
          {/* 学生基本信息卡 */}
          <Card>
            <CardContent className="flex flex-col gap-4 p-6 sm:flex-row sm:items-center sm:justify-between">
              <div className="flex items-center gap-4">
                <Avatar className="h-16 w-16 border border-brand-200 bg-brand-50 text-xl font-bold text-brand-700">
                  <AvatarFallback className="bg-brand-50 text-brand-700">
                    {nameInitial(report.person.name)}
                  </AvatarFallback>
                </Avatar>
                <div>
                  <div className="flex items-center gap-2">
                    <h2 className="text-xl font-bold text-slate-900">
                      {report.person.name ?? '（未命名）'}
                    </h2>
                    {currentStudent?.status && currentStudent.status !== 'active' ? (
                      <Badge variant="secondary">{statusLabel(currentStudent.status)}</Badge>
                    ) : (
                      <Badge variant="success">在班</Badge>
                    )}
                  </div>
                  <div className="mt-1 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-slate-500">
                    {/* 座号即学号：alias 缺时用座号值顶上，同一概念不重复显示 */}
                    <span>学号：<strong className="font-mono text-slate-700">{report.roster.alias ?? currentStudent?.alias ?? (report.roster.seat_no != null ? String(report.roster.seat_no) : DASH)}</strong></span>
                    {report.roster.class_label && (
                      <span>班级：<strong className="text-slate-700">{report.roster.class_label}</strong></span>
                    )}
                    {report.roster.academic_year_name && (
                      <span>学年：<strong className="text-slate-700">{report.roster.academic_year_name}</strong></span>
                    )}
                  </div>
                  {report.person.aliases && report.person.aliases.length > 1 && (
                    <div className="mt-1 text-[11px] text-slate-600">
                      学号演进历史：
                      {report.person.aliases
                        .map(
                          (a) =>
                            `${displayStudentId(a.alias_value)} (${fmtDate(a.valid_from)} ~ ${
                              a.valid_to ? fmtDate(a.valid_to) : '至今'
                            })`,
                        )
                        .join('、')}
                    </div>
                  )}
                </div>
              </div>

            </CardContent>
          </Card>

          <div className="grid gap-4 lg:grid-cols-[minmax(0,2fr)_minmax(18rem,1fr)]">
            <div className="lg:order-2">
              <ProfileAttention key={reportKey} mode="homeroom" personId={selectedPersonId} scope={scopeQ} exams={multiExamRecords} examKey={attentionExam} />
            </div>
            <RecentProfileExams mode="homeroom" exams={comparisonState.allExamsChronological}
              subjects={allSubjects} academicYearId={effectiveAcademicYearId} />
          </div>
          <ProfileSection section="成绩">
          {/* 核心学情 KPI */}
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
            <Card>
              <CardContent className="space-y-1.5 py-5">
                <div className="text-xs font-medium text-slate-500">最新考试总分</div>
                {latestExamRow && totalTypes.length > 0 ? (
                  <>
                    {totalTypes.map((t) => {
                      const cell = latestExamRow.totals[t]
                      return (
                        <div key={t} className="flex items-baseline justify-between gap-2">
                          <span className="text-xs text-slate-500">{totalTypeLabel(t)}</span>
                          <span className="flex items-baseline gap-1.5 whitespace-nowrap">
                            <span className="text-lg font-bold tabular-nums tracking-tight text-slate-900">
                              {cell?.score != null ? fmtScore(cell.score) : DASH}
                            </span>
                            <KpiDiffBadge latest={cell?.score ?? null} prev={prevExamRow?.totals[t]?.score} />
                            {cell?.rank != null ? (
                              <span className="text-[11px] text-slate-600" title={cell.rank_rule ?? undefined}>· 第{cell.rank}名</span>
                            ) : PROFILE_RANKLESS_TOTALS.has(t) ? (
                              <span className="text-[11px] text-slate-600" title={cell?.rank_rule ?? '+3总分无年级排名（不从等级分反推名次）'}>· 无排名</span>
                            ) : null}
                          </span>
                        </div>
                      )
                    })}
                    <div className="text-[11px] text-slate-600">
                      考试：{latestExamRow.exam_label}；『第N名』为校名次（学籍=1优先学籍排名、非1取年级排名；+3 无排名，{NO_GRADE_RANK_INFERENCE_NOTE}）
                    </div>
                  </>
                ) : (
                  <>
                    <div className="text-2xl font-bold tracking-tight text-slate-900">{DASH}</div>
                    <div className="text-[11px] text-slate-600">暂无总分记录</div>
                  </>
                )}
              </CardContent>
            </Card>

            <Card>
              <CardContent className="space-y-1 py-5">
                <div className="text-xs font-medium text-slate-500">历次考试记录</div>
                <div className="text-2xl font-bold tracking-tight text-slate-900">
                  {examMatrix.length} <span className="text-xs font-normal text-slate-500">场</span>
                </div>
                <div className="text-[11px] text-slate-600">
                  涵盖 {allSubjects.length} 门学科的历次成绩
                </div>
              </CardContent>
            </Card>

            <Card>
              <CardContent className="space-y-1 py-5">
                <div className="text-xs font-medium text-slate-500">班主任成长记录</div>
                <div className="text-2xl font-bold tracking-tight text-slate-900">
                  {report.notes_summary.count}{' '}
                  <span className="text-xs font-normal text-slate-500">条</span>
                </div>
                <div className="text-[11px] text-slate-600">谈话、家访与观察跟进记录</div>
              </CardContent>
            </Card>
          </div>

          {/* P1-B4 诊断卡：主类型+次标签+证据+六类指标摘要（同一数据源：B1/B2 诊断端点） */}
          <DiagnosisCard
            mode="homeroom"
            personId={Number(selectedPersonId)}
            academicYearId={scopeQ.academic_year_id}
          />

          {/* B1 (#8) 联动多场考试对比：共享考试选择 + 历次矩阵 + 雷达图 + 单科趋势 */}
          {(examMatrix.length > 0 || activeTerm != null) && (
            <MultiExamComparisonView
              mode="homeroom"
              personId={selectedPersonId}
              academicYearId={effectiveAcademicYearId}
              exams={multiExamRecords}
              subjects={allSubjects}
              totalTypes={totalTypes}
              terms={terms}
              activeTerm={activeTerm}
              onSelectTerm={handleSelectTerm}
              state={syncedComparisonState}
              renderRadarSlot={(ctx) => (
                <Card>
                  <CardHeader>
                    <CardTitle className="flex items-center gap-2 text-base">
                      <RadarIcon className="h-4 w-4" />
                      历次成绩雷达
                    </CardTitle>
                    <CardDescription>
                      每场考试一个多边形重叠对比（当前同步 {selectedExamMatrix.length} 场），各科坐标已换算到 0–100 便于同图对比（仅为绘图位置，不代表年级中位；鼠标悬停可看实际分数、等级与名次）：语数英/高一全科按年级前%、加三按等级分、总分轴按年级百分位定位。支持多场叠加、并排对照、突出单场与触摸读数。
                    </CardDescription>
                  </CardHeader>
                  <CardContent>
                    <StudentScoreRadar
                      rows={radarRows}
                      subjectStandards={allRadarStandards}
                      displayMode={ctx.radarMode}
                      onDisplayModeChange={ctx.setRadarMode}
                      highlightedExamKey={ctx.highlightedExamKey}
                      onHighlightExamChange={ctx.setHighlightedExamKey}
                      focusedAxis={ctx.focusedSubject}
                      onAxisSelect={(axisKey) => ctx.setFocusedSubject(axisKey)}
                    />
                  </CardContent>
                </Card>
              )}
              renderTrendSlot={() => (
                <Card>
                  <CardHeader>
                    <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
                      <div>
                        <CardTitle className="flex flex-wrap items-center gap-2 text-base">
                          <LineChartIcon className="h-4 w-4" />
                          历次走势
                          {comparisonState.focusedSubject && (
                            <Badge variant="outline" className="text-xs font-normal text-brand-700 border-brand-200 bg-brand-50/50">
                              联动学科：{comparisonState.focusedSubject}
                            </Badge>
                          )}
                        </CardTitle>
                        <CardDescription className="mt-1">
                          当前与矩阵/雷达同步展示 {selectedExamMatrix.length} 场（按时间有序）。图A 各科走势：语数英/高一全科按年级前%（越小越靠前），加三按等级分（40–70），标准不同分图展示；图B 总分按校名次（+3 无名次不参与）。点击图例按钮可筛选科目或总分类型，缺考处不连线。
                        </CardDescription>
                      </div>
                      {comparisonState.focusedSubject && allSubjects.length > 1 && (
                        <Button
                          type="button"
                          variant="outline"
                          size="sm"
                          className="h-7 shrink-0 text-xs"
                          onClick={soloFocusedSubject}
                        >
                          {soloSubjectMode ||
                          (allSubjects.filter((s) => s !== comparisonState.focusedSubject).every((s) => hiddenSubjects.has(s)) &&
                            !hiddenSubjects.has(comparisonState.focusedSubject))
                            ? '恢复全科显示'
                            : `仅看「${comparisonState.focusedSubject}」`}
                        </Button>
                      )}
                    </div>
                  </CardHeader>
                  <CardContent>
              {/* 2026-10-25 用户反馈：三图一行排布节约纵向空间（窄屏自动回落单列） */}
              <div className="grid gap-4 xl:grid-cols-3">
                {percentileSubjects.length > 0 && (
                  <div>
                    <div className="mb-1.5 text-xs font-medium text-slate-600">图A1 · 各科年级前%走势</div>
                    <div className="mb-2 flex flex-wrap gap-1.5">
                      {percentileSubjects.map((sub) => {
                        const active = !hiddenSubjects.has(sub)
                        const isFocused = comparisonState.focusedSubject === sub
                        return (
                          <button
                            key={sub}
                            type="button"
                            onClick={() => toggleSubject(sub)}
                            aria-pressed={active}
                            className={`inline-flex items-center gap-1 rounded-md border px-2 py-0.5 text-xs transition-colors ${
                              isFocused && active
                                ? 'border-brand-500 bg-brand-50 font-medium text-brand-700 shadow-sm'
                                : active
                                  ? 'border-slate-300 bg-white text-slate-700 shadow-sm'
                                  : 'border-slate-200 bg-slate-50 text-slate-600'
                            }`}
                          >
                            <span
                              className="h-2 w-2 rounded-full"
                              style={{ backgroundColor: trendLineColor(allSubjects, sub) }}
                            />
                            {sub}
                          </button>
                        )
                      })}
                    </div>
                    {visiblePercentileSubjects.length === 0 ? (
                      <div className="flex h-44 items-center justify-center text-xs text-slate-600">
                        已隐藏全部学科，点击上方图例按钮恢复显示
                      </div>
                    ) : (
                      <div className="h-48 w-full">
                        <ResponsiveContainer width="100%" height="100%">
                          <LineChart data={percentileTrendChart.rows} margin={{ top: 10, right: 20, left: 0, bottom: 12 }}>
                            <RXAxis
                              dataKey="exam_name"
                              tick={{ fontSize: 11, fill: '#64748b' }}
                              interval={0}
                              angle={-15}
                              textAnchor="end"
                              height={45}
                            />
                            <RYAxis
                              reversed
                              domain={[0, 100]}
                              allowDecimals
                              tick={{ fontSize: 11, fill: '#64748b' }}
                              tickFormatter={(v: number) => `前${v}%`}
                            />
                            <RTooltip
                              formatter={(val: unknown, name: unknown) => [
                                val == null ? DASH : `前 ${Number(val)}%（越小越靠前）`,
                                String(name),
                              ]}
                              labelFormatter={(label) => `考试：${label}`}
                            />
                            {visiblePercentileSubjects.map((sub) => (
                              (percentileTrendChart.segmentKeysBySubject[sub] ?? []).map((segKey, segIdx) => (
                                <Line
                                  key={segKey}
                                  type="monotone"
                                  dataKey={segKey}
                                  name={sub}
                                  legendType={segIdx === 0 ? 'line' : 'none'}
                                  stroke={trendLineColor(allSubjects, sub)}
                                  strokeWidth={comparisonState.focusedSubject === sub ? 3 : 2}
                                  dot={{ r: comparisonState.focusedSubject === sub ? 4 : 3 }}
                                  connectNulls={false}
                                  isAnimationActive={false}
                                />
                              ))
                            ))}
                          </LineChart>
                        </ResponsiveContainer>
                      </div>
                    )}
                  </div>
                )}

                {gradeSubjects.length > 0 && (
                  <div>
                    <div className="mb-1.5 text-xs font-medium text-slate-600">图A2 · 加三等级分走势</div>
                    <div className="mb-2 flex flex-wrap gap-1.5">
                      {gradeSubjects.map((sub) => {
                        const active = !hiddenSubjects.has(sub)
                        const isFocused = comparisonState.focusedSubject === sub
                        return (
                          <button
                            key={sub}
                            type="button"
                            onClick={() => toggleSubject(sub)}
                            aria-pressed={active}
                            className={`inline-flex items-center gap-1 rounded-md border px-2 py-0.5 text-xs transition-colors ${
                              isFocused && active
                                ? 'border-brand-500 bg-brand-50 font-medium text-brand-700 shadow-sm'
                                : active
                                  ? 'border-slate-300 bg-white text-slate-700 shadow-sm'
                                  : 'border-slate-200 bg-slate-50 text-slate-600'
                            }`}
                          >
                            <span
                              className="h-2 w-2 rounded-full"
                              style={{ backgroundColor: trendLineColor(allSubjects, sub) }}
                            />
                            {sub}
                          </button>
                        )
                      })}
                    </div>
                    {visibleGradeSubjects.length === 0 ? (
                      <div className="flex h-44 items-center justify-center text-xs text-slate-600">
                        已隐藏全部学科，点击上方图例按钮恢复显示
                      </div>
                    ) : (
                      <div className="h-48 w-full">
                        <ResponsiveContainer width="100%" height="100%">
                          <LineChart data={gradeTrendChart.rows} margin={{ top: 10, right: 20, left: 0, bottom: 12 }}>
                            <RXAxis
                              dataKey="exam_name"
                              tick={{ fontSize: 11, fill: '#64748b' }}
                              interval={0}
                              angle={-15}
                              textAnchor="end"
                              height={45}
                            />
                            <RYAxis domain={[40, 70]} allowDecimals={false} tick={{ fontSize: 11, fill: '#64748b' }} />
                            <RTooltip
                              formatter={(val: unknown, name: unknown) => [
                                val == null ? DASH : `等级分 ${fmtScore(Number(val))}`,
                                String(name),
                              ]}
                              labelFormatter={(label) => `考试：${label}`}
                            />
                            {visibleGradeSubjects.map((sub) => (
                              (gradeTrendChart.segmentKeysBySubject[sub] ?? []).map((segKey, segIdx) => (
                                <Line
                                  key={segKey}
                                  type="monotone"
                                  dataKey={segKey}
                                  name={sub}
                                  legendType={segIdx === 0 ? 'line' : 'none'}
                                  stroke={trendLineColor(allSubjects, sub)}
                                  strokeWidth={comparisonState.focusedSubject === sub ? 3 : 2}
                                  dot={{ r: comparisonState.focusedSubject === sub ? 4 : 3 }}
                                  connectNulls={false}
                                  isAnimationActive={false}
                                />
                              ))
                            ))}
                          </LineChart>
                        </ResponsiveContainer>
                      </div>
                    )}
                  </div>
                )}

                {rankTotalTypes.length > 0 && (
                  <div>
                    <div className="mb-1.5 text-xs font-medium text-slate-600">图B · 总分校名次走势</div>
                    <div className="mb-2 flex flex-wrap gap-1.5">
                      {rankTotalTypes.map((t) => {
                        const active = !hiddenTotals.has(t)
                        return (
                          <button
                            key={t}
                            type="button"
                            onClick={() => toggleTotal(t)}
                            aria-pressed={active}
                            className={`inline-flex items-center gap-1 rounded-md border px-2 py-0.5 text-xs transition-colors ${
                              active
                                ? 'border-slate-300 bg-white text-slate-700 shadow-sm'
                                : 'border-slate-200 bg-slate-50 text-slate-600'
                            }`}
                          >
                            <span
                              className="h-2 w-2 rounded-full"
                              style={{ backgroundColor: trendLineColor(totalTypes, t) }}
                            />
                            {totalTypeLabel(t)}
                          </button>
                        )
                      })}
                    </div>
                    {visibleRankTotals.length === 0 ? (
                      <div className="flex h-44 items-center justify-center text-xs text-slate-600">
                        已隐藏全部总分类型，点击上方图例按钮恢复显示
                      </div>
                    ) : (
                      <div className="space-y-2">
                        <div className="h-48 w-full">
                          <ResponsiveContainer width="100%" height="100%">
                            <LineChart data={totalRankChart.rows} margin={{ top: 10, right: 20, left: 0, bottom: 12 }}>
                              <RXAxis
                                dataKey="exam_name"
                                tick={{ fontSize: 11, fill: '#64748b' }}
                                interval={0}
                                angle={-15}
                                textAnchor="end"
                                height={45}
                              />
                              <RYAxis reversed allowDecimals={false} domain={['auto', 'auto']} tick={{ fontSize: 11, fill: '#64748b' }} />
                              <RTooltip
                                formatter={(val: unknown, name: unknown, item: { dataKey?: unknown; payload?: { exam_name?: string } }) => {
                                  if (val == null) return [DASH, String(name)]
                                  const rawKey = typeof item?.dataKey === 'string' ? item.dataKey : ''
                                  const totalMatch = rawKey.match(/^__rank__(.+?)__seg_\d+$/)
                                  const rowLabel = item?.payload?.exam_name ?? ''
                                  const colLabel =
                                    totalMatch && rowLabel
                                      ? totalRankChart.columnLabelByRowTotal[rowLabel]?.[totalMatch[1]]
                                      : null
                                  const baseText = `第 ${Number(val)} 名`
                                  return [colLabel ? `${baseText}（${colLabel}）` : baseText, String(name)]
                                }}
                                labelFormatter={(label) => `考试：${label}`}
                              />
                              {visibleRankTotals.map((t) => (
                                (totalRankChart.segmentKeysByTotal[t] ?? []).map((segKey, segIdx) => (
                                  <Line
                                    key={segKey}
                                    type="monotone"
                                    dataKey={segKey}
                                    name={totalTypeLabel(t)}
                                    legendType={segIdx === 0 ? 'line' : 'none'}
                                    stroke={trendLineColor(totalTypes, t)}
                                    strokeWidth={2.5}
                                    dot={{ r: 3 }}
                                    connectNulls={false}
                                    isAnimationActive={false}
                                  />
                                ))
                              ))}
                            </LineChart>
                          </ResponsiveContainer>
                        </div>
                        {visibleRankBreakNotices.length > 0 && (
                          <div className="rounded-md border border-amber-200 bg-amber-50/70 px-2.5 py-1.5 text-[11px] text-amber-800">
                            <span className="font-medium">排名方式变化说明（不同排名不直接连线）：</span>
                            {visibleRankBreakNotices
                              .map((n) => `${totalTypeLabel(n.totalType)}·${n.examName}（${n.reason}）`)
                              .join('；')}
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                )}
              </div>
                  </CardContent>
                </Card>
              )}
            />
          )}

          {/* 历次考试成绩全科明细表：各科（原始分+选修等级分小字）× 各总分口径（分数+校名次小字） */}
          <Card>
            <CardHeader>
              <CardTitle className="text-base">历次考试各科明细</CardTitle>
              <CardDescription>
                缺考严格显示为「—」，不折算为 0；选修科在原始分旁以小字标注等级分，总分列附校名次。
              </CardDescription>
            </CardHeader>
            <CardContent>
              {examMatrix.length === 0 ? (
                <div className="py-8 text-center text-sm text-slate-600">暂无成绩数据</div>
              ) : (
                <div className="overflow-x-auto">
                  <Table>
                    <TableHeader>
                      <TableRow>
                        <TableHead className="whitespace-nowrap text-xs">考试名称</TableHead>
                        <TableHead className="whitespace-nowrap text-xs">考试日期</TableHead>
                        {allSubjects.map((sub) => (
                          <TableHead key={sub} className="whitespace-nowrap text-right text-xs">
                            {sub}
                          </TableHead>
                        ))}
                        {totalTypes.map((t) => (
                          <TableHead key={t} className="whitespace-nowrap text-right text-xs">
                            {totalTypeLabel(t)}
                          </TableHead>
                        ))}
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {examMatrix.map((row) => (
                        <TableRow key={row.exam_key}>
                          <TableCell className="whitespace-nowrap font-medium text-slate-800">
                            {row.exam_name}
                          </TableCell>
                          <TableCell className="whitespace-nowrap text-xs text-slate-500">
                            {fmtDate(row.exam_date)}
                          </TableCell>
                          {allSubjects.map((sub) => {
                            const cell = row.subjects[sub]
                            return (
                              <TableCell key={sub} className="whitespace-nowrap text-right tabular-nums text-slate-700">
                                {cell ? (
                                  <>
                                    {fmtScore(cell.score)}
                                    {cell.grade_score != null && (
                                      <span className="ml-0.5 text-[10px] text-slate-600">
                                        等{fmtScore(cell.grade_score)}
                                        {gradeLabelOf(cell.grade_score) ? `(${gradeLabelOf(cell.grade_score)})` : ''}
                                      </span>
                                    )}
                                  </>
                                ) : (
                                  DASH
                                )}
                              </TableCell>
                            )
                          })}
                          {totalTypes.map((t) => {
                            const cell = row.totals[t]
                            return (
                              <TableCell
                                key={t}
                                className="whitespace-nowrap text-right font-semibold tabular-nums text-slate-900"
                              >
                                {cell ? (
                                  <>
                                    {fmtScore(cell.score)}
                                    {cell.rank != null && (
                                      <span className="ml-0.5 text-xs text-slate-600"> · 第{cell.rank}名</span>
                                    )}
                                  </>
                                ) : (
                                  DASH
                                )}
                              </TableCell>
                            )
                          })}
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                  <p className="mt-2 text-[11px] leading-relaxed text-slate-600">
                    +3总分为选修三门等级分之和（学校导出口径），与各科原始分列不直接相加；总分行的『第N名』为校名次。
                  </p>
                </div>
              )}
            </CardContent>
          </Card>

          </ProfileSection>
          <ProfileSection section="作业">
          {/* 个人作业与成绩分析（全科并列卡，班主任域专用，挂作业缺交卡上方） */}
          <StudentHomeworkSubjectsCard
            personId={Number(selectedPersonId)}
            academicYearId={scopeQ.academic_year_id}
          />

          {/* 作业缺交记录组件 */}
          <HomeworkCard
            mode="homeroom"
            personId={Number(selectedPersonId)}
            scopeQ={scopeQ}
          />

          </ProfileSection>
          <ProfileSection section="记录">
          {/* 班主任专属成长档案（谈话/家访/沟通管理） */}
          <StudentNotes
            mode="homeroom"
            personId={Number(selectedPersonId)}
            scopeQ={scopeQ}
          />

          {/* P2-C4 干预卡：轻量干预建档/复查对照/关闭（防重复录入提示） */}
          <InterventionCard
            mode="homeroom"
            personId={Number(selectedPersonId)}
            scopeQ={scopeQ}
          />
          </ProfileSection>
        </>
      ) : null}
    </div>
  )
}
