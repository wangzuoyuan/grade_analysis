'use client'

/**
 * 班主任工作台「班级对比」页（Issue #5 / A3；契约 p3-imports-analysis.md §2.1）。
 *
 * 口径与边界：
 * 1. 数据只读官方导入的行政班班级均分表（homeroom 域），不与教学班混并，不用本班
 *    明细反推全年级数据。
 * 2. 基准均分优先同范围官方汇总，其次在覆盖充分且无重复人群时按同科实考人数加权；
 *    只知班均值（缺人数）时明确标「各班均分的平均」，绝不标成「年级均分」。
 * 3. 有效 0 分班不被丢弃：仅缺值（null）或实考人数为 0 的班不计入均分、均差与排名。
 * 4. 分开同层次班型（平行班/实验班等）、官方校名次（原表）、班型内排名（系统计算）
 *    与页面排序；表头列明来源、分母、覆盖、样本不足与筛选条件。
 * 5. 按真实满分绘图，满分不明或超满分时退回纯数值展示（不按 100 分假设截顶）；
 *    极值、班均标准差和原表总分细项默认折叠；CSV 导出与页面一致。
 */

import { useEffect, useMemo, useRef, useState } from 'react'
import {
  BarChart,
  Bar,
  Cell,
  XAxis,
  YAxis,
  Tooltip as RTooltip,
  CartesianGrid,
  ResponsiveContainer,
} from 'recharts'
import {
  AlertCircle,
  ArrowDown,
  ArrowUp,
  ChevronDown,
  ChevronUp,
  ChevronsUpDown,
  ClipboardList,
  Download,
  FileSpreadsheet,
} from 'lucide-react'
import { useSearchParams } from 'next/navigation'

import {
  fetchHomeroomClassAverages,
  listExams,
  type ExamSummary,
  type HomeroomClassAveragesResponse,
  type HomeroomClassAverageRow,
} from '@/lib/api-v1'
import { apiErrorMessage } from '@/components/link/error-text'
import { useWorkspace } from '@/lib/workspace'
import { formatClassLabel } from '@/lib/labels'
import {
  buildCsvContent,
  computeDistributionStats,
  computeReferenceMean,
  deriveGroupRanks,
  diffColumnLabel,
  fullScoreTicks,
  isParticipatingClass,
  resolveFullScorePlot,
  SMALL_SAMPLE_THRESHOLD,
  triggerCsvDownload,
  type ReferenceMeanResult,
} from '@/lib/class-compare'
import { ExamSelect } from '@/components/scores/ExamSelect'
import { ScoreYearPicker } from '@/components/scores/ScoreYearPicker'
import { analysisScopeQuery, formatScore, sortExamsDesc } from '@/components/scores/shared'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from '@/components/ui/card'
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
import { cn } from '@/lib/utils'

const CURRENT_BAR_COLOR = '#8f7be0'
const OTHER_BAR_COLOR = '#94a3b8'
const TOTAL_PREFIX = '__total__'
const ALL_CLASS_TYPES = '__all_types__'
const ALL_PAPER_TYPES = '__all_papers__'

function isTotalMetric(value: string): boolean {
  return value.startsWith(TOTAL_PREFIX)
}

function metricKey(value: string): string {
  return isTotalMetric(value) ? value.slice(TOTAL_PREFIX.length) : value
}

function metricValueOf(row: HomeroomClassAverageRow, value: string): number | null {
  const key = metricKey(value)
  return isTotalMetric(value) ? (row.totals[key]?.均分 ?? null) : (row.subjects[key] ?? null)
}

function metricCountOf(row: HomeroomClassAverageRow, value: string): number | null {
  const key = metricKey(value)
  return isTotalMetric(value)
    ? (row.total_counts?.[key] ?? null)
    : (row.subject_counts?.[key] ?? null)
}

function resolveHomeroomFullScore(
  averages: HomeroomClassAveragesResponse | null,
  activeMetric: string | null,
): number | null {
  if (!averages || !activeMetric) return null
  if (averages.full_scores && activeMetric in averages.full_scores) {
    return averages.full_scores[activeMetric] ?? null
  }
  const key = metricKey(activeMetric)
  if (!isTotalMetric(activeMetric) && key.endsWith('_等级')) return 70
  if (isTotalMetric(activeMetric) && key === '+3') return 210
  return null
}

/** 单科组内名次（按同班型分组计算，同分同名次 1,2,2,4）：
 *  保留有效 0 分班；仅缺值（null）或显式实考 0 人班不参与排名。 */
export function deriveSubjectRanks(
  rows: HomeroomClassAverageRow[],
  metric: string,
): Map<number, number | null> {
  const ranks = new Map<number, number | null>()
  const byType = new Map<string, HomeroomClassAverageRow[]>()
  for (const row of rows) {
    const typeKey = row.class_type ?? '未分类'
    const list = byType.get(typeKey) ?? []
    list.push(row)
    byType.set(typeKey, list)
  }
  for (const groupRows of byType.values()) {
    const groupRanks = deriveGroupRanks(
      groupRows.map((row) => ({
        id: String(row.class_num),
        value: row.subjects[metric] ?? null,
        actualCount: row.subject_counts?.[metric] ?? null,
      })),
    )
    for (const row of groupRows) {
      ranks.set(row.class_num, groupRanks.get(String(row.class_num)) ?? null)
    }
  }
  return ranks
}

interface CompareRow {
  row: HomeroomClassAverageRow
  classType: string
  value: number | null
  actualCount: number | null
  diff: number | null
  computedRank: number | null
  officialRank: number | null
  isCurrent: boolean
  smallSample: boolean
}

interface ClassTypeCompareGroup {
  classType: string
  rows: CompareRow[]
  reference: ReferenceMeanResult | null
  warnings: string[]
  blockedReason: string | null
  dispersion: {
    max: number | null
    min: number | null
    range: number | null
    stddev: number | null
    validCount: number
  }
}

type SortKey = 'class_num' | 'value' | 'diff' | 'computedRank' | 'officialRank'
type SortDir = 'asc' | 'desc'

const SORT_LABELS: Record<SortKey, string> = {
  class_num: '班级号',
  value: '均分',
  diff: '较基准差',
  computedRank: '班型内排名',
  officialRank: '官方校名次',
}

export function buildHomeroomCompareCsv(params: {
  examName: string
  gradeLabel: string
  metricLabel: string
  classTypeFilterLabel: string
  paperFilterLabel: string
  sortLabel: string
  groups: ClassTypeCompareGroup[]
  hasHeadcounts: boolean
  hasOfficialRanks: boolean
  sourceLabel: string
}): string {
  const {
    examName,
    gradeLabel,
    metricLabel,
    classTypeFilterLabel,
    paperFilterLabel,
    sortLabel,
    groups,
    hasHeadcounts,
    hasOfficialRanks,
    sourceLabel,
  } = params
  const metaRows: Array<Array<string | number | null>> = [
    ['数据来源', sourceLabel],
    ['考试', examName, '年级', gradeLabel, '统计口径', metricLabel],
    ['筛选班型', classTypeFilterLabel, '筛选卷别', paperFilterLabel, '页面排序', `${sortLabel}（仅改变展示顺序，不改变排名值）`],
    ['排名说明', '班型内排名=系统按同班型均分降序计算（同分同名次）；官方校名次=学校原表校名次'],
  ]
  const diffHeader =
    groups.length === 1 ? diffColumnLabel(groups[0].reference) : '较同班型基准差'
  const headers = [
    '班级类型',
    '班级',
    '班主任',
    ...(hasHeadcounts ? ['同科实考人数'] : []),
    '均分',
    diffHeader,
    '班型内排名（系统计算）',
    ...(hasOfficialRanks ? ['官方校名次（原表）'] : []),
    '参考基准口径',
    '参考基准值',
    '分母',
  ]
  const dataRows: Array<Array<string | number | null>> = []
  for (const group of groups) {
    const ref = group.reference
    const denomText =
      ref == null
        ? '—'
        : ref.denominatorType === 'examinees'
          ? `实考 ${String(ref.denominator ?? '—')} 人`
          : ref.denominatorType === 'classes'
            ? `${String(ref.denominator ?? '—')} 班`
            : ref.denominator != null
              ? `实考 ${String(ref.denominator)} 人`
              : '官方汇总'
    for (const entry of group.rows) {
      dataRows.push([
        entry.classType,
        `${String(entry.row.class_num)}班`,
        entry.row.teacher_name ?? '',
        ...(hasHeadcounts ? [entry.actualCount ?? ''] : []),
        entry.value != null ? entry.value.toFixed(1) : '',
        entry.diff != null ? (entry.diff >= 0 ? `+${entry.diff.toFixed(1)}` : entry.diff.toFixed(1)) : '',
        entry.computedRank ?? '',
        ...(hasOfficialRanks ? [entry.officialRank ?? ''] : []),
        ref?.label ?? group.blockedReason ?? '不可计算',
        ref ? ref.value.toFixed(2) : '',
        denomText,
      ])
    }
  }
  return buildCsvContent(metaRows, headers, dataRows)
}

export function HomeroomCompare() {
  const { filter, generation, switching } = useWorkspace()
  const searchParams = useSearchParams()
  const requestedExam = searchParams.get('exam')

  const [exams, setExams] = useState<ExamSummary[] | null>(null)
  const [examsError, setExamsError] = useState<string | null>(null)
  const [examNonce, setExamNonce] = useState(0)
  const [selectedExam, setSelectedExam] = useState<string | null>(null)

  const [averages, setAverages] = useState<HomeroomClassAveragesResponse | null>(null)
  const [dataError, setDataError] = useState<string | null>(null)

  const [metric, setMetric] = useState<string | null>(null)
  const [selectedClassType, setSelectedClassType] = useState<string | null>(null)
  const [selectedPaperType, setSelectedPaperType] = useState<string>(ALL_PAPER_TYPES)

  const [sortKey, setSortKey] = useState<SortKey>('class_num')
  const [sortDir, setSortDir] = useState<SortDir>('asc')

  const examsReqRef = useRef(0)
  const dataReqRef = useRef(0)

  const scopeQ = useMemo(() => analysisScopeQuery(filter), [filter])

  useEffect(() => {
    const req = ++examsReqRef.current
    setExams(null)
    setExamsError(null)
    setSelectedExam(null)
    listExams('homeroom', scopeQ)
      .then((r) => {
        if (req !== examsReqRef.current) return
        const sorted = sortExamsDesc(r.exams ?? [])
        setExams(sorted)
        if (sorted.length > 0) {
          setSelectedExam(
            (sorted.find((exam) => (exam.exam_key ?? exam.exam_name) === requestedExam || exam.exam_name === requestedExam)
              ?.exam_key ?? sorted[0].exam_key ?? sorted[0].exam_name),
          )
        }
      })
      .catch((err: unknown) => {
        if (req !== examsReqRef.current) return
        setExams([])
        setExamsError(apiErrorMessage(err))
      })
  }, [scopeQ, generation, examNonce, requestedExam])

  const selectedExamLabel =
    exams?.find((exam) => (exam.exam_key ?? exam.exam_name) === selectedExam)?.exam_name ?? selectedExam

  useEffect(() => {
    if (selectedExam == null) return
    const req = ++dataReqRef.current
    setAverages(null)
    setDataError(null)
    fetchHomeroomClassAverages(selectedExam, scopeQ)
      .then((result) => {
        if (req !== dataReqRef.current) return
        setAverages(result)
      })
      .catch((err: unknown) => {
        if (req !== dataReqRef.current) return
        setAverages(null)
        setDataError(apiErrorMessage(err))
      })
  }, [selectedExam, scopeQ])

  const metricOptions = useMemo(() => {
    const opts: Array<{ value: string; label: string }> = []
    for (const t of averages?.total_types ?? []) {
      opts.push({ value: `${TOTAL_PREFIX}${t}`, label: t })
    }
    for (const s of averages?.subjects ?? []) {
      opts.push({ value: s, label: `${s} 均分` })
    }
    return opts
  }, [averages])

  const defaultMetric = useMemo(() => {
    const totals = averages?.total_types ?? []
    const preferred = totals.includes('主三门') ? '主三门' : totals[0]
    if (preferred != null) return `${TOTAL_PREFIX}${preferred}`
    return averages?.subjects?.[0] ?? null
  }, [averages])

  const activeMetric = metricOptions.some((o) => o.value === metric)
    ? (metric as string)
    : defaultMetric
  const activeMetricLabel =
    metricOptions.find((o) => o.value === activeMetric)?.label ?? '均分'

  const currentClassNum = averages?.current_class_num ?? null

  // 同层次班型列表（默认聚焦本班所属班型，避免平行班与实验班混算）
  const classTypes = useMemo(() => {
    const seen = new Set<string>()
    const list: string[] = []
    for (const row of averages?.rows ?? []) {
      const label = row.class_type ?? '未分类'
      if (!seen.has(label)) {
        seen.add(label)
        list.push(label)
      }
    }
    return list
  }, [averages])

  const defaultClassType = useMemo(() => {
    if (classTypes.length <= 1) return classTypes[0] ?? ALL_CLASS_TYPES
    const currentRow = averages?.rows.find((r) => r.class_num === currentClassNum)
    if (currentRow) return currentRow.class_type ?? '未分类'
    return ALL_CLASS_TYPES
  }, [averages, classTypes, currentClassNum])

  const activeClassType =
    selectedClassType != null &&
    (selectedClassType === ALL_CLASS_TYPES || classTypes.includes(selectedClassType))
      ? selectedClassType
      : defaultClassType

  const paperTypes = useMemo(() => {
    const set = new Set<string>()
    for (const row of averages?.rows ?? []) {
      const pt = (row.paper_type ?? '').trim()
      if (pt) set.add(pt)
    }
    return Array.from(set).sort()
  }, [averages])

  const activePaperType =
    selectedPaperType === ALL_PAPER_TYPES || paperTypes.includes(selectedPaperType)
      ? selectedPaperType
      : ALL_PAPER_TYPES

  // 按筛选条件切分同层次班型组（绝不跨班型混算参考基准）
  const compareGroups = useMemo<ClassTypeCompareGroup[]>(() => {
    if (averages == null || activeMetric == null) return []
    const key = metricKey(activeMetric)
    const isTotal = isTotalMetric(activeMetric)
    const filteredRows = averages.rows.filter((row) => {
      const ct = row.class_type ?? '未分类'
      if (activeClassType !== ALL_CLASS_TYPES && ct !== activeClassType) return false
      if (activePaperType !== ALL_PAPER_TYPES && (row.paper_type ?? '').trim() !== activePaperType) {
        return false
      }
      return true
    })

    const subjectRanks = isTotal ? null : deriveSubjectRanks(filteredRows, key)
    const grouped = new Map<string, HomeroomClassAverageRow[]>()
    for (const row of filteredRows) {
      const ct = row.class_type ?? '未分类'
      const list = grouped.get(ct) ?? []
      list.push(row)
      grouped.set(ct, list)
    }

    const totalGroupsInExam = classTypes.length
    const result: ClassTypeCompareGroup[] = []
    for (const [classType, groupRows] of grouped.entries()) {
      const evalRes = computeReferenceMean(
        groupRows.map((row) => ({
          id: `administrative:${String(row.class_num)}`,
          label: `${String(row.class_num)}班`,
          value: metricValueOf(row, activeMetric),
          actualCount: metricCountOf(row, activeMetric),
          source: 'official',
          classKind: 'administrative',
          classType,
          paperType: row.paper_type ?? null,
        })),
        {
          expectedTotalClasses: groupRows.length,
          allowWeightedWithoutAggregate: true,
          isFullGradeScope: totalGroupsInExam === 1 && activePaperType === ALL_PAPER_TYPES,
          scopeLabel: totalGroupsInExam > 1 ? classType : null,
        },
      )

      const refVal = evalRes.reference?.value ?? null
      const rows: CompareRow[] = groupRows.map((row) => {
        const value = metricValueOf(row, activeMetric)
        const actualCount = metricCountOf(row, activeMetric)
        const participating = isParticipatingClass(value, actualCount)
        const computedRank = isTotal
          ? (row.total_ranks[key] ?? null)
          : (subjectRanks?.get(row.class_num) ?? null)
        const officialRank = isTotal ? (row.official_total_ranks?.[key] ?? null) : null
        return {
          row,
          classType,
          value,
          actualCount,
          diff: participating && refVal != null ? (value as number) - refVal : null,
          computedRank,
          officialRank,
          isCurrent: currentClassNum != null && row.class_num === currentClassNum,
          smallSample: actualCount != null && actualCount > 0 && actualCount < SMALL_SAMPLE_THRESHOLD,
        }
      })

      const dist = computeDistributionStats(
        rows
          .filter((r) => isParticipatingClass(r.value, r.actualCount))
          .map((r) => r.value),
      )

      const dir = sortDir === 'asc' ? 1 : -1
      const sortedRows = [...rows].sort((a, b) => {
        const va = sortKey === 'class_num' ? a.row.class_num : a[sortKey]
        const vb = sortKey === 'class_num' ? b.row.class_num : b[sortKey]
        if (va == null && vb == null) return a.row.class_num - b.row.class_num
        if (va == null) return 1
        if (vb == null) return -1
        if (va !== vb) return (va - vb) * dir
        return a.row.class_num - b.row.class_num
      })

      result.push({
        classType,
        rows: sortedRows,
        reference: evalRes.reference,
        warnings: evalRes.warnings,
        blockedReason: evalRes.blockedReason,
        dispersion: {
          max: dist.max,
          min: dist.min,
          range: dist.max != null && dist.min != null ? Math.round((dist.max - dist.min) * 100) / 100 : null,
          stddev: dist.stddev,
          validCount: dist.validCount,
        },
      })
    }
    return result
  }, [averages, activeMetric, activeClassType, activePaperType, classTypes.length, currentClassNum, sortKey, sortDir])

  const allVisibleRows = useMemo(
    () => compareGroups.flatMap((g) => g.rows),
    [compareGroups],
  )
  const hasHeadcounts = useMemo(
    () => allVisibleRows.some((r) => r.actualCount != null),
    [allVisibleRows],
  )
  const hasOfficialRanks = useMemo(
    () => allVisibleRows.some((r) => r.officialRank != null),
    [allVisibleRows],
  )
  const hasSmallSample = useMemo(
    () =>
      allVisibleRows.some((r) => r.smallSample) ||
      compareGroups.some((g) => g.reference?.smallSample),
    [allVisibleRows, compareGroups],
  )

  const fullScore = useMemo(
    () => resolveHomeroomFullScore(averages, activeMetric),
    [averages, activeMetric],
  )
  const plotResolution = useMemo(
    () => resolveFullScorePlot(allVisibleRows.map((r) => r.value), fullScore),
    [allVisibleRows, fullScore],
  )

  const onSort = (key: SortKey) => {
    if (sortKey === key) {
      setSortDir((d) => (d === 'asc' ? 'desc' : 'asc'))
    } else {
      setSortKey(key)
      setSortDir(key === 'class_num' || key === 'computedRank' || key === 'officialRank' ? 'asc' : 'desc')
    }
  }

  const sortIcon = (key: SortKey) => {
    if (sortKey !== key) return <ChevronsUpDown className="ml-1 h-3.5 w-3.5 opacity-50" />
    return sortDir === 'asc' ? (
      <ChevronUp className="ml-1 h-3.5 w-3.5" />
    ) : (
      <ChevronDown className="ml-1 h-3.5 w-3.5" />
    )
  }

  const sortDescription = `${SORT_LABELS[sortKey]}${sortDir === 'asc' ? '升序' : '降序'}`
  const activeClassTypeLabel =
    activeClassType === ALL_CLASS_TYPES ? '全部班型（分班型独立汇总）' : activeClassType
  const activePaperTypeLabel =
    activePaperType === ALL_PAPER_TYPES ? '全部卷别' : activePaperType
  const gradeLabel =
    averages?.grade === 1 ? '高一' : averages?.grade === 2 ? '高二' : averages?.grade === 3 ? '高三' : '—'

  const handleExportCsv = () => {
    if (!averages || compareGroups.length === 0) return
    const csv = buildHomeroomCompareCsv({
      examName: selectedExamLabel ?? averages.exam_name,
      gradeLabel,
      metricLabel: activeMetricLabel,
      classTypeFilterLabel: activeClassTypeLabel,
      paperFilterLabel: activePaperTypeLabel,
      sortLabel: sortDescription,
      groups: compareGroups,
      hasHeadcounts,
      hasOfficialRanks,
      sourceLabel: averages.source_metadata?.data_source ?? '官方班级均分表（行政班）',
    })
    triggerCsvDownload(`${selectedExamLabel ?? averages.exam_name}-班级对比-${activeMetricLabel}.csv`, csv)
  }

  const loadingExams = exams == null && examsError == null
  const isLoading = averages == null && dataError == null

  const activeTotalKey = activeMetric && isTotalMetric(activeMetric) ? metricKey(activeMetric) : null
  const hasRawTotalDetails = useMemo(() => {
    if (!activeTotalKey) return false
    return allVisibleRows.some((entry) => {
      const pack = entry.row.totals[activeTotalKey]
      return (
        pack != null &&
        (pack.及格率 != null || pack.高分率 != null || pack.低分率 != null || pack.标准差 != null)
      )
    })
  }, [allVisibleRows, activeTotalKey])

  return (
    <div className="space-y-6">
      {/* ---------- 顶部标题 ---------- */}
      <div className="flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-slate-900">班级对比</h1>
          <p className="mt-1 text-sm text-slate-500">
            行政班官方班级均分对比（同层次班型分开统计，不与教学班混并）
            {switching ? ' · 正在切换…' : ''}
          </p>
        </div>
        <div className="flex items-center gap-2 print:hidden">
          {averages && compareGroups.length > 0 ? (
            <Button variant="outline" size="sm" onClick={handleExportCsv}>
              <Download className="h-4 w-4" />
              导出当前对比
            </Button>
          ) : null}
          <Button
            variant="outline"
            size="sm"
            onClick={() => setExamNonce((n) => n + 1)}
            disabled={loadingExams}
          >
            <ClipboardList className="h-4 w-4" />
            刷新考试
          </Button>
        </div>
      </div>

      {/* ---------- 筛选栏（不参与打印，U01） ---------- */}
      <Card className="print:hidden">
        <CardContent className="flex flex-wrap items-end gap-3 py-4 sm:gap-4">
          <ScoreYearPicker />
          <div className="space-y-1">
            <label className="text-xs font-medium text-slate-500">考试</label>
            <ExamSelect
              exams={exams ?? []}
              value={selectedExam}
              onChange={setSelectedExam}
              loading={loadingExams}
            />
          </div>
          {metricOptions.length > 0 ? (
            <div className="space-y-1">
              <label className="text-xs font-medium text-slate-500">统计口径</label>
              <Select value={activeMetric ?? ''} onValueChange={setMetric}>
                <SelectTrigger className="h-8 w-[170px] text-xs" aria-label="统计口径">
                  <SelectValue placeholder="选择口径" />
                </SelectTrigger>
                <SelectContent>
                  {metricOptions.map((o) => (
                    <SelectItem key={o.value} value={o.value}>
                      {o.label}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          ) : null}
          {classTypes.length > 1 ? (
            <div className="space-y-1">
              <label className="text-xs font-medium text-slate-500">班型（同层次）</label>
              <Select value={activeClassType} onValueChange={setSelectedClassType}>
                <SelectTrigger className="h-8 w-[190px] text-xs" aria-label="班型筛选">
                  <SelectValue placeholder="选择班型" />
                </SelectTrigger>
                <SelectContent>
                  {classTypes.map((ct) => (
                    <SelectItem key={ct} value={ct}>
                      仅看 {ct}
                    </SelectItem>
                  ))}
                  <SelectItem value={ALL_CLASS_TYPES}>全部班型（分班型独立汇总）</SelectItem>
                </SelectContent>
              </Select>
            </div>
          ) : null}
          {paperTypes.length > 1 ? (
            <div className="space-y-1">
              <label className="text-xs font-medium text-slate-500">卷别</label>
              <Select value={activePaperType} onValueChange={setSelectedPaperType}>
                <SelectTrigger className="h-8 w-[150px] text-xs" aria-label="卷别筛选">
                  <SelectValue placeholder="选择卷别" />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value={ALL_PAPER_TYPES}>全部卷别</SelectItem>
                  {paperTypes.map((pt) => (
                    <SelectItem key={pt} value={pt}>
                      {pt}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          ) : null}
          {currentClassNum != null ? (
            <div className="ml-auto flex items-center gap-2">
              <span className="text-xs text-slate-500">本班</span>
              <Badge
                variant="secondary"
                className="bg-brand-50 text-brand-700 hover:bg-brand-50"
              >
                {formatClassLabel(averages?.grade, currentClassNum) ?? `${currentClassNum}班`}
              </Badge>
            </div>
          ) : null}
        </CardContent>
      </Card>

      {examsError ? (
        <Card>
          <CardContent className="flex flex-col items-center justify-center gap-3 py-8 text-center">
            <AlertCircle className="h-8 w-8 text-amber-400" />
            <p className="text-sm text-slate-600">{examsError}</p>
            <Button variant="outline" size="sm" onClick={() => setExamNonce((n) => n + 1)}>
              重试
            </Button>
          </CardContent>
        </Card>
      ) : exams != null && exams.length === 0 ? (
        <Card>
          <CardContent className="flex flex-col items-center justify-center gap-2 py-10 text-center">
            <ClipboardList className="h-8 w-8 text-slate-300" />
            <p className="text-sm text-slate-600">当前范围暂无已导入考试</p>
            <p className="text-xs text-slate-400">
              可切换上方学年查看历史考试，或到「数据上传」同时导入
              「学生成绩明细表」和「班级均分表」后在此对比行政班。
            </p>
          </CardContent>
        </Card>
      ) : dataError ? (
        <Card>
          <CardContent className="flex flex-col items-center justify-center gap-3 py-8 text-center">
            <AlertCircle className="h-8 w-8 text-amber-400" />
            <p className="text-sm text-slate-600">{dataError}</p>
            <Button variant="outline" size="sm" onClick={() => setExamNonce((n) => n + 1)}>
              重试
            </Button>
          </CardContent>
        </Card>
      ) : isLoading ? (
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-5">
          <Card className="lg:col-span-3">
            <CardContent className="py-6">
              <Skeleton className="h-[380px] w-full" />
            </CardContent>
          </Card>
          <Card className="lg:col-span-2">
            <CardContent className="space-y-2 py-6">
              {Array.from({ length: 6 }).map((_, i) => (
                <Skeleton key={i} className="h-10 w-full" />
              ))}
            </CardContent>
          </Card>
        </div>
      ) : averages != null && averages.rows.length === 0 ? (
        <Card>
          <CardContent className="py-10 text-center">
            <FileSpreadsheet className="mx-auto h-9 w-9 text-slate-300" />
            <p className="mt-3 text-sm font-medium text-slate-700">该考试未导入班级均分表</p>
            <p className="mt-1 text-xs text-slate-400">
              在数据上传中同时选择「学生成绩明细表」和「班级均分表」，确认后这里会显示行政班对比。
            </p>
          </CardContent>
        </Card>
      ) : (
        <div className="space-y-5">
          {/* ---------- 表头口径元数据条：来源 / 分母 / 覆盖 / 样本不足 / 筛选条件 ---------- */}
          <Card className="border-slate-200/90 bg-slate-50/70">
            <CardContent className="space-y-2 py-3.5 text-xs text-slate-600">
              <div className="flex flex-wrap items-center gap-2">
                <Badge variant="secondary">
                  来源：{averages?.source_metadata?.data_source ?? '官方班级均分表（行政班）'}
                </Badge>
                <Badge variant="outline">
                  覆盖：{String(allVisibleRows.filter((r) => isParticipatingClass(r.value, r.actualCount)).length)} / {String(allVisibleRows.length)} 班
                </Badge>
                <Badge variant="outline">
                  绘图：{plotResolution.mode === 'bar' ? `真实满分 ${String(plotResolution.fullScore)} 分` : '满分不明 · 按数值展示'}
                </Badge>
                {hasSmallSample ? (
                  <Badge variant="warning">样本不足</Badge>
                ) : null}
                <span className="ml-auto text-[11px] text-slate-500">
                  页面排序：{sortDescription}（仅改展示顺序，不改变排名值）
                </span>
              </div>
              <div className="flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-slate-500">
                <span>
                  筛选条件：{selectedExamLabel} · {gradeLabel}行政班 · 班型：{activeClassTypeLabel}
                  {paperTypes.length > 1 ? ` · 卷别：${activePaperTypeLabel}` : ''} · 口径：{activeMetricLabel}
                </span>
                <span>
                  排名来源：班型内排名由系统按同班型均分降序计算（同分同名次）
                  {hasOfficialRanks ? '；官方校名次来自导入原表' : ''}。
                </span>
                <span>数值 0 按有效 0 分保留，仅空值或实考 0 人班不参与均分与排名。</span>
              </div>
            </CardContent>
          </Card>

          {/* ---------- 分班型独立对比区 ---------- */}
          {compareGroups.map((group) => {
            const ref = group.reference
            const diffHeadLabel = diffColumnLabel(ref)
            const chartData = group.rows.map((c) => ({
              classLabel: `${String(c.row.class_num)}班`,
              value: c.value,
              isCurrent: c.isCurrent,
            }))
            return (
              <div key={group.classType} className="space-y-4">
                {/* 组级参考基准与警告 */}
                <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-200 bg-white px-4 py-2.5 text-xs">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-semibold text-slate-800">{group.classType}</span>
                    {ref ? (
                      <>
                        <Badge variant={ref.canClaimGrade ? 'secondary' : 'outline'}>
                          {ref.label}：{ref.value.toFixed(2)}
                        </Badge>
                        <span className="text-slate-500">
                          分母：
                          {ref.denominatorType === 'examinees'
                            ? `实考 ${String(ref.denominator ?? '—')} 人`
                            : ref.denominatorType === 'classes'
                              ? `${String(ref.denominator ?? '—')} 个有效班（缺实考人数，非年级加权均分）`
                              : ref.denominator != null
                                ? `官方汇总 ${String(ref.denominator)} 人`
                                : '官方汇总行'}
                        </span>
                      </>
                    ) : (
                      <span className="text-amber-700">
                        {group.blockedReason ?? '暂无可用参考基准均分'}
                      </span>
                    )}
                  </div>
                  {(() => {
                    const extraWarnings = ref
                      ? group.warnings
                      : group.warnings.filter((w) => w !== group.blockedReason)
                    return extraWarnings.length > 0 ? (
                      <span className="text-[11px] text-amber-700">
                        {extraWarnings.join('；')}
                      </span>
                    ) : null
                  })()}
                </div>

                <div className="grid grid-cols-1 gap-6 xl:grid-cols-12">
                  {/* 左：按真实满分绘图；满分不明用数值 */}
                  <Card className={plotResolution.mode === 'bar' ? 'xl:col-span-6' : 'xl:col-span-5'}>
                    <CardHeader className="flex-row items-center justify-between space-y-0 pb-2">
                      <div>
                        <CardTitle className="text-base font-semibold text-slate-800">
                          {group.classType} · 各班{activeMetricLabel}
                        </CardTitle>
                        <CardDescription>
                          {selectedExamLabel} · {plotResolution.reason}
                        </CardDescription>
                      </div>
                      <Badge variant="secondary" className="shrink-0 text-[10px]">
                        {plotResolution.mode === 'bar'
                          ? `满分 ${String(plotResolution.fullScore)}`
                          : '按数值展示'}
                      </Badge>
                    </CardHeader>
                    <CardContent>
                      {group.rows.length === 0 ? (
                        <p className="py-12 text-center text-sm text-slate-500">
                          当前筛选下暂无班级均分数据
                        </p>
                      ) : plotResolution.mode === 'bar' && plotResolution.fullScore != null ? (
                        <ResponsiveContainer width="100%" height={360}>
                          <BarChart data={chartData} margin={{ top: 8, right: 16, left: 0, bottom: 8 }}>
                            <CartesianGrid strokeDasharray="3 3" stroke="#dcecf8" vertical={false} />
                            <XAxis
                              dataKey="classLabel"
                              tick={{ fill: '#58789b', fontSize: 12 }}
                              tickLine={false}
                              axisLine={{ stroke: '#cbe2f5' }}
                            />
                            <YAxis
                              domain={[0, plotResolution.fullScore]}
                              ticks={fullScoreTicks(plotResolution.fullScore)}
                              tick={{ fill: '#58789b', fontSize: 12 }}
                              tickLine={false}
                              axisLine={{ stroke: '#cbe2f5' }}
                            />
                            <RTooltip
                              cursor={{ fill: 'rgba(148, 163, 184, 0.08)' }}
                              contentStyle={{
                                borderRadius: 8,
                                border: '1px solid #dcecf8',
                                fontSize: 12,
                                boxShadow: '0 4px 12px rgba(15, 23, 42, 0.08)',
                              }}
                              formatter={(v: number | string) =>
                                typeof v === 'number'
                                  ? `${v.toFixed(1)} / ${String(plotResolution.fullScore)}`
                                  : v
                              }
                            />
                            <Bar
                              dataKey="value"
                              name={activeMetricLabel}
                              fill={CURRENT_BAR_COLOR}
                              radius={[4, 4, 0, 0]}
                              maxBarSize={28}
                            >
                              {chartData.map((entry, idx) => (
                                <Cell
                                  key={idx}
                                  fill={entry.isCurrent ? CURRENT_BAR_COLOR : OTHER_BAR_COLOR}
                                  fillOpacity={entry.isCurrent ? 0.9 : 0.35}
                                />
                              ))}
                            </Bar>
                          </BarChart>
                        </ResponsiveContainer>
                      ) : (
                        /* 满分不明或存在超满分值：退回纯数值展示，不按 100 分假设截顶 */
                        <div className="space-y-2" aria-label="各班数值对比">
                          <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
                            {group.rows.map((entry) => (
                              <div
                                key={entry.row.class_num}
                                className={cn(
                                  'rounded-lg border px-3 py-2.5 text-xs',
                                  entry.isCurrent
                                    ? 'border-brand-300 bg-brand-50/70'
                                    : 'border-slate-200 bg-slate-50/40',
                                )}
                              >
                                <div className="flex items-center justify-between gap-1">
                                  <span className="font-medium text-slate-800">
                                    {String(entry.row.class_num)}班
                                    {entry.isCurrent ? '（本班）' : ''}
                                  </span>
                                  {entry.computedRank != null ? (
                                    <span className="text-[11px] text-slate-500">
                                      班型#{String(entry.computedRank)}
                                    </span>
                                  ) : null}
                                </div>
                                <div className="mt-1 text-lg font-semibold tabular-nums text-slate-900">
                                  {entry.value != null ? entry.value.toFixed(1) : '—'}
                                </div>
                                <div className="mt-0.5 flex items-center justify-between text-[11px] text-slate-500">
                                  <span>
                                    {entry.diff == null
                                      ? '差值 —'
                                      : `${entry.diff >= 0 ? '+' : ''}${entry.diff.toFixed(1)}`}
                                  </span>
                                  {entry.actualCount != null ? (
                                    <span>实考 {String(entry.actualCount)} 人</span>
                                  ) : null}
                                </div>
                              </div>
                            ))}
                          </div>
                        </div>
                      )}
                    </CardContent>
                  </Card>

                  {/* 右：排名与均差表 */}
                  <Card className={plotResolution.mode === 'bar' ? 'xl:col-span-6' : 'xl:col-span-7'}>
                    <CardHeader className="pb-2">
                      <CardTitle className="text-base font-semibold text-slate-800">
                        {group.classType} · 排名与均差
                      </CardTitle>
                      <CardDescription>
                        班型内排名由系统按同班型均分计算（同分同名次）
                        {hasOfficialRanks ? '，官方校名次另列来自学校原表' : ''}；点击表头仅切换页面排序。
                      </CardDescription>
                    </CardHeader>
                    <CardContent className="space-y-3">
                      <div className="overflow-x-auto rounded-lg border border-slate-200">
                        <Table className="text-xs">
                          <TableHeader>
                            <TableRow className="bg-slate-50 hover:bg-slate-50">
                              <SortableHead
                                label="班级"
                                active={sortKey === 'class_num'}
                                dir={sortDir}
                                onClick={() => onSort('class_num')}
                                icon={sortIcon('class_num')}
                              />
                              {hasHeadcounts ? (
                                <TableHead className="whitespace-nowrap px-2.5 text-right text-slate-600">实考</TableHead>
                              ) : null}
                              <SortableHead
                                label="均分"
                                active={sortKey === 'value'}
                                dir={sortDir}
                                onClick={() => onSort('value')}
                                icon={sortIcon('value')}
                                align="right"
                              />
                              <SortableHead
                                label={diffHeadLabel}
                                active={sortKey === 'diff'}
                                dir={sortDir}
                                onClick={() => onSort('diff')}
                                icon={sortIcon('diff')}
                                align="right"
                              />
                              <SortableHead
                                label="班型内排名"
                                active={sortKey === 'computedRank'}
                                dir={sortDir}
                                onClick={() => onSort('computedRank')}
                                icon={sortIcon('computedRank')}
                                align="right"
                              />
                              {hasOfficialRanks ? (
                                <SortableHead
                                  label="官方校名次"
                                  active={sortKey === 'officialRank'}
                                  dir={sortDir}
                                  onClick={() => onSort('officialRank')}
                                  icon={sortIcon('officialRank')}
                                  align="right"
                                />
                              ) : null}
                            </TableRow>
                          </TableHeader>
                          <TableBody>
                            {group.rows.map((entry) => {
                              const positive = entry.diff != null && entry.diff >= 0
                              return (
                                <TableRow
                                  key={String(entry.row.class_num)}
                                  className={cn(
                                    'transition-colors',
                                    entry.isCurrent &&
                                      'border-l-[3px] border-[#1f7fd6] bg-brand-50/60',
                                  )}
                                >
                                  <TableCell className="whitespace-nowrap px-2.5 font-medium text-slate-800">
                                    <div className="flex items-center gap-1.5">
                                      <span>{String(entry.row.class_num)}班</span>
                                      {entry.isCurrent ? (
                                        <Badge
                                          variant="secondary"
                                          className="bg-brand-50 text-[10px] text-brand-700 hover:bg-brand-50"
                                        >
                                          本班
                                        </Badge>
                                      ) : null}
                                      {entry.smallSample ? (
                                        <Badge variant="warning" className="text-[10px]">
                                          样本&lt;5
                                        </Badge>
                                      ) : null}
                                    </div>
                                  </TableCell>
                                  {hasHeadcounts ? (
                                    <TableCell className="whitespace-nowrap px-2.5 text-right tabular-nums text-slate-600">
                                      {entry.actualCount != null ? String(entry.actualCount) : '—'}
                                    </TableCell>
                                  ) : null}
                                  <TableCell className="whitespace-nowrap px-2.5 text-right tabular-nums text-slate-800">
                                    {entry.value != null ? entry.value.toFixed(1) : '—'}
                                  </TableCell>
                                  <TableCell
                                    className={cn(
                                      'whitespace-nowrap px-2.5 text-right tabular-nums font-medium',
                                      entry.diff == null
                                        ? 'text-slate-400'
                                        : positive
                                          ? 'text-success-500'
                                          : 'text-danger-500',
                                    )}
                                  >
                                    {entry.diff == null ? (
                                      '—'
                                    ) : (
                                      <span className="inline-flex items-center justify-end">
                                        {positive ? (
                                          <ArrowUp className="mr-0.5 h-3.5 w-3.5" />
                                        ) : (
                                          <ArrowDown className="mr-0.5 h-3.5 w-3.5" />
                                        )}
                                        {Math.abs(entry.diff).toFixed(1)}
                                      </span>
                                    )}
                                  </TableCell>
                                  <TableCell
                                    className="whitespace-nowrap px-2.5 text-right tabular-nums text-slate-600"
                                    title="系统按同班型均分计算（同分同名次）"
                                  >
                                    {entry.computedRank != null ? `#${String(entry.computedRank)}` : '—'}
                                  </TableCell>
                                  {hasOfficialRanks ? (
                                    <TableCell
                                      className="whitespace-nowrap px-2.5 text-right tabular-nums text-slate-600"
                                      title="学校原表校名次"
                                    >
                                      {entry.officialRank != null ? `#${String(entry.officialRank)}` : '—'}
                                    </TableCell>
                                  ) : null}
                                </TableRow>
                              )
                            })}
                          </TableBody>
                        </Table>
                      </div>

                      {/* 极值、标准差与原表细项默认折叠 */}
                      <details className="rounded-lg border border-slate-200 bg-slate-50/50 px-3 py-2 text-xs text-slate-600">
                        <summary className="cursor-pointer select-none font-medium text-slate-700">
                          展开极值、班均标准差与原表细项
                        </summary>
                        <div className="mt-2.5 space-y-2.5">
                          <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
                            <div>
                              <span className="text-slate-400">最高班均分：</span>
                              <span className="font-medium tabular-nums">
                                {formatScore(group.dispersion.max)}
                              </span>
                            </div>
                            <div>
                              <span className="text-slate-400">最低班均分：</span>
                              <span className="font-medium tabular-nums">
                                {formatScore(group.dispersion.min)}
                              </span>
                            </div>
                            <div>
                              <span className="text-slate-400">班均极差：</span>
                              <span className="font-medium tabular-nums">
                                {formatScore(group.dispersion.range)}
                              </span>
                            </div>
                            <div>
                              <span className="text-slate-400">班均标准差 σ：</span>
                              <span className="font-medium tabular-nums">
                                {formatScore(group.dispersion.stddev)}
                              </span>
                            </div>
                          </div>
                          <p className="text-[11px] text-slate-400">
                            以上极值与标准差基于当前班型内 {String(group.dispersion.validCount)} 个有效班的班级均分计算，非学生个体分布标准差。
                          </p>
                          {hasRawTotalDetails && activeTotalKey ? (
                            <div className="space-y-1.5">
                              <p className="text-[11px] font-medium text-slate-600">
                                学校原表细项（{averages?.source_metadata?.cutline_source ?? '原表及格率/高分率/低分率按学校切线定义'}）
                              </p>
                              <div className="overflow-x-auto rounded border border-slate-200 bg-white">
                                <Table className="text-xs">
                                  <TableHeader>
                                    <TableRow className="bg-slate-50">
                                      <TableHead>班级</TableHead>
                                      <TableHead className="text-right">及格率</TableHead>
                                      <TableHead className="text-right">高分率</TableHead>
                                      <TableHead className="text-right">低分率</TableHead>
                                      <TableHead className="text-right">原表标准差</TableHead>
                                    </TableRow>
                                  </TableHeader>
                                  <TableBody>
                                    {group.rows.map((entry) => {
                                      const pack = entry.row.totals[activeTotalKey]
                                      return (
                                        <TableRow key={entry.row.class_num}>
                                          <TableCell>{String(entry.row.class_num)}班</TableCell>
                                          <TableCell className="text-right tabular-nums">
                                            {pack?.及格率 != null ? `${String(pack.及格率)}%` : '—'}
                                          </TableCell>
                                          <TableCell className="text-right tabular-nums">
                                            {pack?.高分率 != null ? `${String(pack.高分率)}%` : '—'}
                                          </TableCell>
                                          <TableCell className="text-right tabular-nums">
                                            {pack?.低分率 != null ? `${String(pack.低分率)}%` : '—'}
                                          </TableCell>
                                          <TableCell className="text-right tabular-nums">
                                            {formatScore(pack?.标准差)}
                                          </TableCell>
                                        </TableRow>
                                      )
                                    })}
                                  </TableBody>
                                </Table>
                              </div>
                            </div>
                          ) : null}
                        </div>
                      </details>
                    </CardContent>
                  </Card>
                </div>
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}

interface SortableHeadProps {
  label: string
  active: boolean
  dir: SortDir
  onClick: () => void
  icon: React.ReactNode
  align?: 'left' | 'right'
}

function SortableHead({ label, onClick, icon, align = 'left' }: SortableHeadProps) {
  return (
    <TableHead
      className={cn(
        'cursor-pointer select-none whitespace-nowrap px-2.5 text-slate-600 hover:text-slate-900',
        align === 'right' && 'text-right',
      )}
      onClick={onClick}
    >
      <span className={cn('inline-flex items-center', align === 'right' && 'justify-end')}>
        {label}
        {icon}
      </span>
    </TableHead>
  )
}
