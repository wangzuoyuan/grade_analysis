'use client'

/**
 * 教学平台官方质量分析与任教班样本对比组件（Issue #5 / A3）。
 *
 * 口径与红线：
 * 1. 严格分开行政班（administrative）、教学班（teaching）与任教班样本估算（estimated），
 *    绝不跨班类合并总人数或总体均分（防同人重叠）。
 * 2. 基准均分优先同范围官方汇总，其次在覆盖充分且无重复人群时按同科实考人数加权；
 *    缺人数时明确标「各班均分的平均」，绝不标「年级均分」。
 * 3. 分开同层次班型、不同卷别、组内排名与页面排序；表头列明来源、分母、覆盖、样本不足与筛选条件。
 * 4. 有效 0 分班不被丢弃（仅缺值或实考 0 人班排除）；自算样本显示中位数与中间 50% 区间（列明算法）。
 * 5. 按真实满分绘图（150 分卷均分 120 不截顶），满分不明用纯数值；极值、标准差与官方原表细项默认折叠；
 *    学校切线标明来源，人数可追溯到对应范围，CSV 导出与页面一致。
 */

import { isBaseSubject } from '@/lib/comparable-series'
import { Fragment, useMemo, useState } from 'react'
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
import { ArrowDown, ArrowUp, Download } from 'lucide-react'
import type { PlatformAggregateRow, PlatformCompare } from '@/lib/api-v1'
import {
  buildCsvContent,
  computeReferenceMean,
  deriveGroupRanks,
  diffColumnLabel,
  distinctFullScores,
  fullScoreTicks,
  isParticipatingClass,
  QUANTILE_METHOD_LABEL,
  resolveFullScorePlot,
  SMALL_SAMPLE_THRESHOLD,
  triggerCsvDownload,
  type ReferenceMeanResult,
} from '@/lib/class-compare'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { cn } from '@/lib/utils'
import { bandBarColor } from './band-colors'
import { qualityNumber, qualityPercent } from '@/lib/teaching-score-display'

const GRADE_BANDS = ['A+', 'A', 'B+', 'B', 'B-', 'C+', 'C', 'C-', 'D+', 'D', 'E']
const RAW_BAR_COLOR = '#1f7fd6'
const GRADE_BAR_COLOR = '#94a3b8'
const ALL_FILTER = '__all__'

type ClassRow = PlatformCompare['classes'][number]
type Basis = 'raw' | 'grade'
type PageSortKey = 'natural' | 'avg_desc' | 'diff_desc' | 'rank_asc'

const PAGE_SORT_LABELS: Record<PageSortKey, string> = {
  natural: '班级自然序',
  avg_desc: '均分降序',
  diff_desc: '较基准差降序',
  rank_asc: '组内排名升序',
}

export const byClassName = (a: ClassRow, b: ClassRow) =>
  a.class_label.localeCompare(b.class_label, 'zh-CN', { numeric: true }) ||
  a.id.localeCompare(b.id)

function actualCountOf(c: ClassRow): number | null {
  if (c.actual_count !== undefined) return c.actual_count
  if (c.source === 'official') return c.metrics.actual_count ?? null
  return c.sample_count > 0 ? c.sample_count : null
}

function expectedCountOf(c: ClassRow): number | null {
  if (c.expected_count !== undefined) return c.expected_count
  if (c.source === 'official') return c.metrics.expected_count ?? null
  return c.sample_stats?.expected_count ?? null
}

function valueOf(c: ClassRow, basis: Basis): number | null {
  if (basis === 'grade') return c.source === 'official' ? (c.metrics.grade_avg ?? c.grade_avg ?? null) : null
  return c.source === 'official' ? (c.metrics.raw_avg ?? c.raw_avg ?? null) : (c.raw_avg ?? null)
}

function paperTypeOf(c: ClassRow): string | null {
  return (c.paper_type ?? c.metrics.paper_type ?? null) || null
}

function fullScoreOf(rows: ClassRow[], data: PlatformCompare, basis: Basis): number | null {
  if (basis === 'grade') return data.exam.grade_full_score ?? 70
  const fromRows = Array.from(
    new Set(
      rows
        .map((c) => c.full_score ?? c.metrics.full_score ?? null)
        .filter((v): v is number => typeof v === 'number' && Number.isFinite(v) && v > 0),
    ),
  )
  if (fromRows.length === 1) return fromRows[0]
  if (fromRows.length > 1) return null
  return data.exam.full_score ?? null
}

interface ComputedRow {
  cls: ClassRow
  value: number | null
  actualCount: number | null
  expectedCount: number | null
  diff: number | null
  groupRank: number | null
  smallSample: boolean
  mine: boolean
}

export function buildTeachingCompareCsv(params: {
  examName: string
  grade: number
  subject: string
  sectionTitle: string
  sourceLabel: string
  basis: Basis
  classTypeFilter: string
  paperTypeFilter: string
  pageSort: PageSortKey
  reference: ReferenceMeanResult | null
  blockedReason: string | null
  cutlineSource: string
  rows: ComputedRow[]
  isEstimated: boolean
}): string {
  const {
    examName,
    grade,
    subject,
    sectionTitle,
    sourceLabel,
    basis,
    classTypeFilter,
    paperTypeFilter,
    pageSort,
    reference,
    blockedReason,
    cutlineSource,
    rows,
    isEstimated,
  } = params
  const gradeLabel = grade === 1 ? '高一' : grade === 2 ? '高二' : '高三'
  const basisLabel = basis === 'raw' ? '原始分' : '等级分'
  const denomText =
    reference == null
      ? '—'
      : reference.denominatorType === 'examinees'
        ? `实考 ${String(reference.denominator ?? '—')} 人`
        : reference.denominatorType === 'classes'
          ? `${String(reference.denominator ?? '—')} 班（缺实考人数）`
          : reference.denominator != null
            ? `官方汇总 ${String(reference.denominator)} 人`
            : '官方汇总'

  const metaRows: Array<Array<string | number | null>> = [
    ['板块', sectionTitle, '来源', sourceLabel],
    ['考试', examName, '年级学科', `${gradeLabel} ${subject}`, '口径', basisLabel],
    [
      '筛选班型',
      classTypeFilter === ALL_FILTER ? '全部' : classTypeFilter,
      '筛选卷别',
      paperTypeFilter === ALL_FILTER ? '全部' : paperTypeFilter,
      '页面排序',
      `${PAGE_SORT_LABELS[pageSort]}（仅改变顺序，不改变排名）`,
    ],
    [
      '参考基准',
      reference?.label ?? blockedReason ?? '不可合并',
      '基准值',
      reference ? reference.value.toFixed(2) : '—',
      '分母',
      denomText,
    ],
    ['切线来源', cutlineSource],
  ]

  const diffHead = diffColumnLabel(reference)
  const headers = [
    '班级',
    '班类',
    '班型',
    '任课教师',
    '应考人数',
    '实考人数',
    `${basisLabel}均分`,
    ...(isEstimated ? ['中位数', '中间50%下界(P25)', '中间50%上界(P75)'] : []),
    diffHead,
    isEstimated ? '任教班样本内排名（系统计算）' : '组内排名（系统计算）',
    '来源',
  ]

  const dataRows = rows.map((r) => [
    r.cls.class_label,
    r.cls.class_kind === 'administrative' ? '行政班' : '教学班',
    r.cls.class_type ?? '',
    r.cls.teacher_name ?? '',
    r.expectedCount ?? '',
    r.actualCount ?? '',
    r.value != null ? r.value.toFixed(2) : '',
    ...(isEstimated
      ? [
          r.cls.sample_stats?.median != null ? r.cls.sample_stats.median.toFixed(2) : '',
          r.cls.sample_stats?.q1 != null ? r.cls.sample_stats.q1.toFixed(2) : '',
          r.cls.sample_stats?.q3 != null ? r.cls.sample_stats.q3.toFixed(2) : '',
        ]
      : []),
    r.diff != null ? (r.diff >= 0 ? `+${r.diff.toFixed(2)}` : r.diff.toFixed(2)) : '',
    r.groupRank ?? '',
    r.cls.source === 'official' ? '官方质量表' : '任教班样本自算',
  ])

  return buildCsvContent(metaRows, headers, dataRows)
}

/** 等级（高一为分数段）人数堆叠条：严格限于单一班类内展示，绝不跨行政班/教学班合并人数。 */
function BandBars({
  labels,
  rows,
  reference,
  allowTotalRow,
  cutlineSource,
}: {
  labels: string[]
  rows: ClassRow[]
  reference: ReferenceMeanResult | null
  allowTotalRow: boolean
  cutlineSource: string
}) {
  const [hoverBand, setHoverBand] = useState<number | null>(null)
  const bars = rows
    .map((c) => {
      const counts = labels.map((label) => c.metrics.bands?.find((b) => b.label === label)?.count ?? 0)
      return {
        key: c.id,
        label: c.class_label,
        avg: c.metrics.raw_avg ?? c.raw_avg,
        actualCount: actualCountOf(c),
        counts,
        total: counts.reduce((s, n) => s + n, 0),
      }
    })
    .filter((b) => b.total > 0)
  if (!labels.length || !bars.length) return null

  const totals = labels.map((_, i) => bars.reduce((s, b) => s + b.counts[i], 0))
  const grand = totals.reduce((s, n) => s + n, 0)
  const showTotal = allowTotalRow && bars.length > 1 && grand > 0
  const rowsOut = showTotal
    ? [
        ...bars,
        {
          key: '__total__',
          label: '本组合计',
          avg: reference?.value ?? null,
          actualCount: reference?.denominatorType === 'examinees' ? reference.denominator : null,
          counts: totals,
          total: grand,
        },
      ]
    : bars
  const visible = labels
    .map((label, i) => ({ label, i }))
    .filter((x) => rowsOut.some((b) => b.counts[x.i] > 0))

  return (
    <div className="space-y-2 rounded-lg border border-slate-100 p-3">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <p className="text-xs font-medium text-slate-700">学校原表分段人数（{cutlineSource}）</p>
        <p className="text-[11px] text-slate-400">
          各班人数对应原表{showTotal ? '；合计行仅统计无重复学生的班级' : '；各班可能有重复学生，暂不合并合计'}
        </p>
      </div>
      <TooltipProvider delayDuration={150}>
        <div className="space-y-2" onMouseLeave={() => setHoverBand(null)}>
          {rowsOut.map((b) => (
            <div key={b.key} className="flex items-center gap-3">
              <span
                className="w-36 shrink-0 truncate text-xs text-slate-500"
                title={`${b.label}（共 ${String(b.total)} 人）`}
              >
                {b.label} <span className="text-slate-400">{String(b.total)} 人</span>
              </span>
              <div className="flex h-4 flex-1 overflow-hidden rounded-full bg-slate-100 [&>*+*]:border-l [&>*+*]:border-white/90">
                {visible.map(({ i }) =>
                  b.counts[i] > 0 ? (
                    <Tooltip key={i}>
                      <TooltipTrigger asChild>
                        <div
                          className={cn(
                            'h-full cursor-default transition-opacity',
                            hoverBand != null && hoverBand !== i && 'opacity-25',
                            hoverBand === i && 'ring-1 ring-inset ring-slate-900/50',
                          )}
                          onMouseEnter={() => setHoverBand(i)}
                          style={{
                            width: `${String((b.counts[i] / b.total) * 100)}%`,
                            background: bandBarColor(i, labels.length),
                          }}
                        />
                      </TooltipTrigger>
                      <TooltipContent sideOffset={6}>
                        <span className="font-medium">{labels[i]}</span>
                        <span className="ml-2 text-slate-500">
                          {String(b.counts[i])} 人 · {((b.counts[i] / b.total) * 100).toFixed(1)}%
                        </span>
                      </TooltipContent>
                    </Tooltip>
                  ) : null,
                )}
              </div>
              <span className="w-28 shrink-0 text-right text-xs tabular-nums text-slate-500">
                {b.key === '__total__'
                  ? reference == null
                    ? '—'
                    : reference.method === 'unweighted_class_mean'
                      ? `班均平均 ${qualityNumber(reference.value)}`
                      : `均 ${qualityNumber(reference.value)}`
                  : `均 ${qualityNumber(b.avg)}`}
              </span>
            </div>
          ))}
        </div>
        <div className="mt-2 flex flex-wrap gap-x-3 gap-y-1 text-[10px] text-slate-500">
          {visible.map(({ label, i }) => (
            <span key={label} className="inline-flex items-center gap-1">
              <span
                className="inline-block h-2 w-2 rounded-sm"
                style={{ background: bandBarColor(i, labels.length) }}
              />
              {label}
            </span>
          ))}
        </div>
      </TooltipProvider>
    </div>
  )
}

/** 各班均分可视化：按真实满分绘图（150 分卷均分 120 不截顶），满分不明退回纯数值。 */
function ClassAvgVisual({
  rows,
  basis,
  fullScore,
  sectionLabel,
}: {
  rows: ComputedRow[]
  basis: Basis
  fullScore: number | null
  sectionLabel: string
}) {
  const plot = resolveFullScorePlot(
    rows.map((r) => r.value),
    fullScore,
  )
  const barColor = basis === 'raw' ? RAW_BAR_COLOR : GRADE_BAR_COLOR
  const basisName = basis === 'raw' ? '原始分均分' : '等级分均分'

  if (!rows.some((r) => r.value != null)) return null

  const chartData = rows.map((r) => ({
    classLabel: r.cls.class_label,
    mine: r.mine,
    value: r.value,
  }))

  return (
    <div className="rounded-lg border border-slate-100 p-3">
      <div className="mb-2 flex flex-wrap items-baseline justify-between gap-2">
        <p className="text-sm font-medium text-slate-700">
          {sectionLabel} · {basisName}对比
        </p>
        <div className="flex flex-wrap items-center gap-2 text-xs text-slate-400">
          <span>深色为我教的班级，浅色为其他班级</span>
          <Badge variant="outline" className="text-[10px]">
            {plot.mode === 'bar' ? `真实满分 ${String(plot.fullScore)} 分` : '满分不明 · 按数值展示'}
          </Badge>
        </div>
      </div>
      {plot.mode === 'bar' && plot.fullScore != null ? (
        <div className="h-64">
          <ResponsiveContainer width="100%" height="100%">
            <BarChart data={chartData} margin={{ top: 8, right: 16, left: 0, bottom: 8 }}>
              <CartesianGrid strokeDasharray="3 3" stroke="#dcecf8" vertical={false} />
              <XAxis
                dataKey="classLabel"
                interval={0}
                angle={-20}
                textAnchor="end"
                tick={{ fill: '#58789b', fontSize: 12 }}
                tickLine={false}
                axisLine={{ stroke: '#cbe2f5' }}
              />
              <YAxis
                domain={[0, plot.fullScore]}
                ticks={fullScoreTicks(plot.fullScore)}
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
                  typeof v === 'number' ? `${v.toFixed(1)} / ${String(plot.fullScore)}` : v
                }
              />
              <Bar dataKey="value" name={basisName} fill={barColor} maxBarSize={26} radius={[3, 3, 0, 0]}>
                {chartData.map((d, i) => (
                  <Cell key={i} fillOpacity={d.mine ? 0.9 : 0.35} />
                ))}
              </Bar>
            </BarChart>
          </ResponsiveContainer>
        </div>
      ) : (
        <div className="space-y-2" aria-label="各班均分数值对照">
          <p className="text-[11px] text-slate-500">{plot.reason}</p>
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-4">
            {rows.map((r) => (
              <div
                key={r.cls.id}
                className={cn(
                  'rounded-lg border px-3 py-2 text-xs',
                  r.mine ? 'border-brand-300 bg-brand-50/60' : 'border-slate-200 bg-slate-50/40',
                )}
              >
                <div className="flex items-center justify-between gap-1">
                  <span className="truncate font-medium text-slate-800" title={r.cls.class_label}>
                    {r.cls.class_label}
                    {r.mine ? '（我教）' : ''}
                  </span>
                  {r.groupRank != null ? (
                    <span className="text-[11px] text-slate-500">#{String(r.groupRank)}</span>
                  ) : null}
                </div>
                <div className="mt-1 text-lg font-semibold tabular-nums text-slate-900">
                  {qualityNumber(r.value)}
                </div>
                <div className="mt-0.5 flex items-center justify-between text-[11px] text-slate-500">
                  <span>
                    {r.actualCount != null ? `实考 ${String(r.actualCount)} 人` : '实考 —'}
                  </span>
                  <span>
                    {r.diff == null ? '差 —' : `${r.diff >= 0 ? '+' : ''}${r.diff.toFixed(1)}`}
                  </span>
                </div>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  )
}

function CompareSectionCard({
  data,
  grade,
  sectionTitle,
  sourceLabel,
  classKind,
  allKindRows,
  sectionRows,
  aggregates,
  isEstimated,
  hasPopulationOverlap,
}: {
  data: PlatformCompare
  grade: number
  sectionTitle: string
  sourceLabel: string
  classKind: 'administrative' | 'teaching'
  allKindRows: ClassRow[]
  sectionRows: ClassRow[]
  aggregates: PlatformAggregateRow[]
  isEstimated: boolean
  hasPopulationOverlap: boolean
}) {
  const [basis, setBasis] = useState<Basis>('raw')
  const [classTypeFilter, setClassTypeFilter] = useState<string>(ALL_FILTER)
  const [paperTypeFilter, setPaperTypeFilter] = useState<string>(ALL_FILTER)
  const [pageSort, setPageSort] = useState<PageSortKey>('natural')

  const rawOnly = grade === 1 || isBaseSubject(data.exam.subject)
  const activeBasis: Basis = rawOnly || isEstimated ? 'raw' : basis
  const classTypes = useMemo(
    () => Array.from(new Set(sectionRows.map((c) => c.class_type).filter((x): x is string => Boolean(x)))),
    [sectionRows],
  )
  const paperTypes = useMemo(
    () => Array.from(new Set(sectionRows.map(paperTypeOf).filter((x): x is string => Boolean(x)))).sort(),
    [sectionRows],
  )
  const activeClassType =
    classTypeFilter === ALL_FILTER || classTypes.includes(classTypeFilter) ? classTypeFilter : ALL_FILTER
  const activePaperType =
    paperTypeFilter === ALL_FILTER || paperTypes.includes(paperTypeFilter) ? paperTypeFilter : ALL_FILTER

  const filteredRows = useMemo(
    () =>
      sectionRows
        .filter((c) => {
          if (activeClassType !== ALL_FILTER && c.class_type !== activeClassType) return false
          if (activePaperType !== ALL_FILTER && paperTypeOf(c) !== activePaperType) return false
          return true
        })
        .sort(byClassName),
    [sectionRows, activeClassType, activePaperType],
  )

  // 同班型分开计算组内排名（绝不因页面排序改变排名值，且不丢弃有效 0 分班；原始分满分冲突时停用跨满分排名）
  const rankMap = useMemo(() => {
    const map = new Map<string, number | null>()
    const byBucket = new Map<string, ClassRow[]>()
    for (const c of filteredRows) {
      const bucketKey = `${c.class_type ?? ''}::${paperTypeOf(c) ?? ''}`
      const list = byBucket.get(bucketKey) ?? []
      list.push(c)
      byBucket.set(bucketKey, list)
    }
    for (const bucket of byBucket.values()) {
      if (
        activeBasis === 'raw' &&
        distinctFullScores(bucket.map((c) => ({ fullScore: c.full_score }))).length > 1
      ) {
        for (const c of bucket) map.set(c.id, null)
        continue
      }
      const groupRanks = deriveGroupRanks(
        bucket.map((c) => ({
          id: c.id,
          value: valueOf(c, activeBasis),
          actualCount: actualCountOf(c),
        })),
      )
      for (const c of bucket) map.set(c.id, groupRanks.get(c.id) ?? null)
    }
    return map
  }, [filteredRows, activeBasis])

  const hasFullScoreConflict = useMemo(
    () =>
      activeBasis === 'raw' &&
      distinctFullScores(filteredRows.map((c) => ({ fullScore: c.full_score }))).length > 1,
    [filteredRows, activeBasis],
  )

  // 当同一班类存在多个班型且选「全部」时，仅当班型单一或有同范围官方汇总时计算统一基准，否则按班型提示
  const hasMultipleClassTypesSelected =
    activeClassType === ALL_FILTER && classTypes.length > 1

  const referenceEval = useMemo(() => {
    const expectedTotal =
      activeClassType === ALL_FILTER && activePaperType === ALL_FILTER
        ? allKindRows.length
        : filteredRows.length
    const isAdminOfficial = classKind === 'administrative' && !isEstimated
    const allowWeighted = isEstimated ? !hasPopulationOverlap : isAdminOfficial
    const mappedAggs = aggregates.map((a) => ({
      label: a.label,
      class_kind: a.class_kind,
      coverage: a.coverage,
      coverage_verified: a.coverage_verified,
      value: activeBasis === 'raw' ? a.metrics?.raw_avg : a.metrics?.grade_avg,
      actual_count: a.metrics?.actual_count,
    }))
    return computeReferenceMean(
      filteredRows.map((c) => {
        const bands = c.metrics.bands ?? []
        const actual = actualCountOf(c)
        const bandSumOk =
          bands.length > 0 &&
          bands.every((b) => b.count != null) &&
          actual != null &&
          bands.reduce((s, b) => s + (b.count ?? 0), 0) === actual
        return {
          id: c.id,
          label: c.class_label,
          value: valueOf(c, activeBasis),
          actualCount: actual,
          expectedCount: expectedCountOf(c),
          source: c.source,
          classKind: c.class_kind,
          classType: c.class_type,
          paperType: paperTypeOf(c),
          fullScore: activeBasis === 'raw' ? c.full_score : null,
          bandCountsComplete: bandSumOk,
        }
      }),
      {
        aggregates: mappedAggs,
        expectedTotalClasses: expectedTotal,
        hasPopulationOverlap,
        allowWeightedWithoutAggregate: allowWeighted,
        requireBandSumMatch: activeBasis === 'grade',
        checkFullScoreConflict: activeBasis === 'raw',
        isFullGradeScope:
          !isEstimated &&
          !hasFullScoreConflict &&
          activeClassType === ALL_FILTER &&
          activePaperType === ALL_FILTER &&
          filteredRows.length === allKindRows.length,
        scopeLabel:
          activeClassType !== ALL_FILTER
            ? activeClassType
            : classKind === 'administrative'
              ? '行政班'
              : '教学班',
      },
    )
  }, [
    filteredRows,
    allKindRows.length,
    activeBasis,
    activeClassType,
    activePaperType,
    aggregates,
    classKind,
    isEstimated,
    hasPopulationOverlap,
    hasFullScoreConflict,
  ])

  const reference = referenceEval.reference
  const diffHead = diffColumnLabel(reference)

  const computedRows = useMemo<ComputedRow[]>(() => {
    const base = filteredRows.map((cls) => {
      const val = valueOf(cls, activeBasis)
      const actualCount = actualCountOf(cls)
      const expectedCount = expectedCountOf(cls)
      const participating = isParticipatingClass(val, actualCount)
      return {
        cls,
        value: val,
        actualCount,
        expectedCount,
        diff: participating && reference != null ? (val as number) - reference.value : null,
        groupRank: rankMap.get(cls.id) ?? null,
        smallSample:
          Boolean(cls.small_sample) ||
          (actualCount != null && actualCount > 0 && actualCount < SMALL_SAMPLE_THRESHOLD),
        mine: cls.is_managed ?? cls.managed_class_id != null,
      }
    })
    return [...base].sort((a, b) => {
      if (pageSort === 'avg_desc') {
        if (a.value == null && b.value == null) return byClassName(a.cls, b.cls)
        if (a.value == null) return 1
        if (b.value == null) return -1
        return b.value - a.value || byClassName(a.cls, b.cls)
      }
      if (pageSort === 'diff_desc') {
        if (a.diff == null && b.diff == null) return byClassName(a.cls, b.cls)
        if (a.diff == null) return 1
        if (b.diff == null) return -1
        return b.diff - a.diff || byClassName(a.cls, b.cls)
      }
      if (pageSort === 'rank_asc') {
        if (a.groupRank == null && b.groupRank == null) return byClassName(a.cls, b.cls)
        if (a.groupRank == null) return 1
        if (b.groupRank == null) return -1
        return a.groupRank - b.groupRank || byClassName(a.cls, b.cls)
      }
      return byClassName(a.cls, b.cls)
    })
  }, [filteredRows, activeBasis, reference, rankMap, pageSort])

  const fullScore = useMemo(
    () => fullScoreOf(filteredRows, data, activeBasis),
    [filteredRows, data, activeBasis],
  )
  const bands = useMemo(
    () =>
      rawOnly
        ? Array.from(new Set(filteredRows.flatMap((c) => (c.metrics.bands ?? []).map((b) => b.label))))
        : GRADE_BANDS,
    [filteredRows, rawOnly],
  )
  const cutlineSource =
    data.metadata.cutline_source ??
    (rawOnly ? '按学校质量分析表分数段（原表）' : '按学校质量分析表 11 档等级（A+ 至 E，原表）')

  const hasSmallSample = computedRows.some((r) => r.smallSample) || Boolean(reference?.smallSample)
  const totalActual = computedRows.every((r) => r.actualCount != null)
    ? computedRows.reduce((s, r) => s + (r.actualCount ?? 0), 0)
    : null
  const totalExpected = computedRows.every((r) => r.expectedCount != null)
    ? computedRows.reduce((s, r) => s + (r.expectedCount ?? 0), 0)
    : null

  const handleExport = () => {
    const csv = buildTeachingCompareCsv({
      examName: data.exam.exam_name,
      grade,
      subject: data.exam.subject,
      sectionTitle,
      sourceLabel,
      basis: activeBasis,
      classTypeFilter: activeClassType,
      paperTypeFilter: activePaperType,
      pageSort,
      reference,
      blockedReason: referenceEval.blockedReason,
      cutlineSource: isEstimated ? '无学校切线（仅任教班明细自算）' : cutlineSource,
      rows: computedRows,
      isEstimated,
    })
    triggerCsvDownload(`${data.exam.exam_name}-${sectionTitle}.csv`, csv)
  }

  return (
    <Card className="min-w-0">
      <CardHeader className="space-y-3">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <CardTitle className="flex flex-wrap items-center gap-2">
              <span>{sectionTitle}</span>
              <Badge variant={isEstimated ? 'outline' : 'secondary'}>
                {isEstimated ? '任教班自算 · 非全级' : '官方质量表'}
              </Badge>
              {hasSmallSample ? <Badge variant="warning">样本不足</Badge> : null}
            </CardTitle>
            <CardDescription className="mt-1">
              来源：{sourceLabel} · 覆盖 {String(filteredRows.length)} / {String(allKindRows.length)} 班
              {totalActual != null
                ? ` · 实考合计 ${String(totalActual)} 人${totalExpected != null ? ` / 应考 ${String(totalExpected)} 人` : ''}（可追溯至下表各班）`
                : ' · 实考人数存在缺失'}
            </CardDescription>
          </div>
          <div className="flex flex-wrap items-center gap-2 print:hidden">
            {!isEstimated && !rawOnly ? (
              <div className="inline-flex rounded-md border border-slate-200 bg-white p-0.5 text-xs">
                <button
                  type="button"
                  onClick={() => setBasis('raw')}
                  className={cn(
                    'rounded px-2.5 py-1 transition-colors',
                    activeBasis === 'raw' ? 'bg-brand-600 text-white' : 'text-slate-600 hover:bg-slate-50',
                  )}
                >
                  原始分
                </button>
                <button
                  type="button"
                  onClick={() => setBasis('grade')}
                  className={cn(
                    'rounded px-2.5 py-1 transition-colors',
                    activeBasis === 'grade' ? 'bg-brand-600 text-white' : 'text-slate-600 hover:bg-slate-50',
                  )}
                >
                  等级分
                </button>
              </div>
            ) : null}
            <Button variant="outline" size="sm" onClick={handleExport}>
              <Download className="h-3.5 w-3.5" />
              导出 CSV
            </Button>
          </div>
        </div>

        {/* 筛选条件 + 页面排序（与组内排名严格分离） */}
        <div className="flex flex-wrap items-center gap-2 rounded-lg border border-slate-200/80 bg-slate-50/70 px-3 py-2 text-xs text-slate-600">
          {classTypes.length > 1 ? (
            <label className="inline-flex items-center gap-1.5">
              <span className="text-slate-500">班型</span>
              <select
                aria-label={`${sectionTitle}班型筛选`}
                value={activeClassType}
                onChange={(e) => setClassTypeFilter(e.target.value)}
                className="rounded border border-slate-200 bg-white py-1 pl-2 text-xs"
              >
                <option value={ALL_FILTER}>全部班型（{String(classTypes.length)}类）</option>
                {classTypes.map((ct) => (
                  <option key={ct} value={ct}>
                    {ct}
                  </option>
                ))}
              </select>
            </label>
          ) : null}
          {paperTypes.length > 1 ? (
            <label className="inline-flex items-center gap-1.5">
              <span className="text-slate-500">卷别</span>
              <select
                aria-label={`${sectionTitle}卷别筛选`}
                value={activePaperType}
                onChange={(e) => setPaperTypeFilter(e.target.value)}
                className="rounded border border-slate-200 bg-white py-1 pl-2 text-xs"
              >
                <option value={ALL_FILTER}>全部卷别</option>
                {paperTypes.map((pt) => (
                  <option key={pt} value={pt}>
                    {pt}
                  </option>
                ))}
              </select>
            </label>
          ) : null}
          <label className="inline-flex items-center gap-1.5">
            <span className="text-slate-500">页面排序</span>
            <select
              aria-label={`${sectionTitle}页面排序`}
              value={pageSort}
              onChange={(e) => setPageSort(e.target.value as PageSortKey)}
              className="rounded border border-slate-200 bg-white py-1 pl-2 text-xs"
            >
              <option value="natural">班级自然序</option>
              <option value="avg_desc">均分降序</option>
              <option value="diff_desc">较基准差降序</option>
              <option value="rank_asc">组内排名升序</option>
            </select>
          </label>
          <span className="text-[11px] text-slate-400">
            排序仅改显示顺序，不改变组内排名
          </span>
        </div>

        {/* 参考基准与分母说明 */}
        <div className="space-y-1 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs">
          <div className="flex flex-wrap items-center gap-2">
            {reference ? (
              <>
                <Badge variant={reference.canClaimGrade ? 'secondary' : 'outline'}>
                  {reference.label}：{reference.value.toFixed(2)}
                </Badge>
                <span className="text-slate-500">
                  汇总范围：
                  {reference.denominatorType === 'examinees'
                    ? `实考 ${String(reference.denominator ?? '—')} 人`
                    : reference.denominatorType === 'classes'
                      ? `${String(reference.denominator ?? '—')} 个有效班（缺人数，非年级加权均分）`
                      : reference.denominator != null
                        ? `官方汇总 ${String(reference.denominator)} 人`
                        : '同范围官方汇总'}
                </span>
                {reference.aggregateLabel ? (
                  <span className="text-slate-400">（汇总行：{reference.aggregateLabel}）</span>
                ) : null}
              </>
            ) : (
              <span className="text-amber-700">
                暂不合并计算总体均分：{referenceEval.blockedReason ?? '缺少同范围官方汇总，或各班可能存在重复学生'}
              </span>
            )}
          </div>
          {hasMultipleClassTypesSelected ? (
            <p className="text-[11px] text-slate-500">
              当前包含多个班型（{classTypes.join('、')}），组内排名已按同层次班型各自计算；可按上方班型筛选单独查看同层次均差。
            </p>
          ) : null}
          {(() => {
            const extraWarnings = reference
              ? referenceEval.warnings
              : referenceEval.warnings.filter((w) => w !== referenceEval.blockedReason)
            return extraWarnings.length > 0 ? (
              <p className="text-[11px] text-amber-700">{extraWarnings.join('；')}</p>
            ) : null
          })()}
        </div>
      </CardHeader>

      <CardContent className="space-y-4">
        <ClassAvgVisual
          rows={computedRows}
          basis={activeBasis}
          fullScore={fullScore}
          sectionLabel={sectionTitle}
        />

        {!isEstimated ? (
          <BandBars
            labels={bands}
            rows={filteredRows}
            reference={activeBasis === 'raw' ? reference : null}
            allowTotalRow={
              (classKind === 'administrative' || reference?.method === 'matching_aggregate') &&
              paperTypes.length <= 1 &&
              !hasFullScoreConflict
            }
            cutlineSource={cutlineSource}
          />
        ) : null}

        {/* 主对比表：聚焦人数、均分、（自算中位数/IQR）、均差、组内排名 */}
        <div className="overflow-x-auto rounded-lg border border-slate-200">
          <Table className="whitespace-nowrap text-xs" aria-label={`${sectionTitle}对比表`}>
            <TableHeader>
              <TableRow className="bg-slate-50">
                <TableHead>班级</TableHead>
                {classTypes.length > 0 ? <TableHead>班型</TableHead> : null}
                {paperTypes.length > 0 ? <TableHead>卷别</TableHead> : null}
                <TableHead>任课教师</TableHead>
                <TableHead className="text-right">实考 / 应考</TableHead>
                <TableHead className="text-right">
                  {activeBasis === 'raw' ? '原始均分' : '等级均分'}
                </TableHead>
                {isEstimated ? (
                  <>
                    <TableHead className="text-right">中位数</TableHead>
                    <TableHead className="text-right" title="第 25 至第 75 百分位区间">
                      中间 50%
                    </TableHead>
                  </>
                ) : null}
                <TableHead className="text-right">{diffHead}</TableHead>
                <TableHead className="text-right">
                  {isEstimated ? '任教班内排名' : '组内排名（系统计算）'}
                </TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {computedRows.map((r) => {
                const positive = r.diff != null && r.diff >= 0
                const stats = r.cls.sample_stats
                return (
                  <TableRow key={r.cls.id} className={cn(r.mine && 'bg-brand-50/40')}>
                    <TableCell className="font-medium">
                      <span>{r.cls.class_label}</span>
                      {r.mine ? (
                        <Badge variant="secondary" className="ml-1.5 bg-brand-50 text-[10px] text-brand-700">
                          我教
                        </Badge>
                      ) : null}
                      {r.smallSample ? (
                        <Badge variant="warning" className="ml-1.5 text-[10px]">
                          样本&lt;5
                        </Badge>
                      ) : null}
                    </TableCell>
                    {classTypes.length > 0 ? <TableCell>{r.cls.class_type ?? '—'}</TableCell> : null}
                    {paperTypes.length > 0 ? <TableCell>{paperTypeOf(r.cls) ?? '—'}</TableCell> : null}
                    <TableCell>{r.cls.teacher_name ?? '—'}</TableCell>
                    <TableCell className="text-right tabular-nums">
                      {qualityNumber(r.actualCount, 0)} / {qualityNumber(r.expectedCount, 0)}
                    </TableCell>
                    <TableCell className="text-right tabular-nums font-medium">
                      {qualityNumber(r.value)}
                    </TableCell>
                    {isEstimated ? (
                      <>
                        <TableCell className="text-right tabular-nums">
                          {qualityNumber(stats?.median)}
                        </TableCell>
                        <TableCell className="text-right tabular-nums">
                          {stats?.q1 != null && stats?.q3 != null
                            ? `${qualityNumber(stats.q1)}–${qualityNumber(stats.q3)}`
                            : '—'}
                        </TableCell>
                      </>
                    ) : null}
                    <TableCell
                      className={cn(
                        'text-right tabular-nums font-medium',
                        r.diff == null
                          ? 'text-slate-400'
                          : positive
                            ? 'text-success-500'
                            : 'text-danger-500',
                      )}
                    >
                      {r.diff == null ? (
                        '—'
                      ) : (
                        <span className="inline-flex items-center justify-end">
                          {positive ? (
                            <ArrowUp className="mr-0.5 h-3 w-3" />
                          ) : (
                            <ArrowDown className="mr-0.5 h-3 w-3" />
                          )}
                          {Math.abs(r.diff).toFixed(2)}
                        </span>
                      )}
                    </TableCell>
                    <TableCell className="text-right tabular-nums text-slate-600">
                      {r.groupRank != null ? `#${String(r.groupRank)}` : '—'}
                    </TableCell>
                  </TableRow>
                )
              })}
            </TableBody>
          </Table>
        </div>

        {isEstimated ? (
          <p className="text-[11px] text-slate-500">
            分位数算法：{data.metadata.quantile_method_label ?? QUANTILE_METHOD_LABEL}；本卡仅统计本人任教班样本，不冒充官方全级均分。
          </p>
        ) : null}

        {/* 极值、标准差与学校原表细项默认折叠 */}
        <details className="rounded-lg border border-slate-200 bg-slate-50/40 p-3">
          <summary className="cursor-pointer select-none text-xs font-medium text-slate-700">
            {isEstimated
              ? `展开极值与标准差（${String(computedRows.length)} 个任教班）`
              : `展开极值、标准差与官方原表细项（${String(filteredRows.length)} 个班级）`}
          </summary>
          <div className="mt-3 overflow-x-auto rounded border border-slate-200 bg-white">
            {isEstimated ? (
              <Table className="whitespace-nowrap text-xs" aria-label="任教班样本极值与标准差">
                <TableHeader>
                  <TableRow className="bg-slate-50">
                    <TableHead>班级</TableHead>
                    <TableHead className="text-right">实考</TableHead>
                    <TableHead className="text-right">缺考</TableHead>
                    <TableHead className="text-right">最高分</TableHead>
                    <TableHead className="text-right">最低分</TableHead>
                    <TableHead className="text-right">标准差</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {computedRows.map((r) => (
                    <TableRow key={r.cls.id}>
                      <TableCell className="font-medium">{r.cls.class_label}</TableCell>
                      <TableCell className="text-right tabular-nums">{qualityNumber(r.actualCount, 0)}</TableCell>
                      <TableCell className="text-right tabular-nums">{qualityNumber(r.cls.sample_stats?.missing_count, 0)}</TableCell>
                      <TableCell className="text-right tabular-nums">{qualityNumber(r.cls.sample_stats?.max)}</TableCell>
                      <TableCell className="text-right tabular-nums">{qualityNumber(r.cls.sample_stats?.min)}</TableCell>
                      <TableCell className="text-right tabular-nums">{qualityNumber(r.cls.sample_stats?.stddev)}</TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            ) : (
              <Table className="whitespace-nowrap text-xs" aria-label="质量分析表">
                <TableHeader>
                  <TableRow className="bg-slate-50">
                    <TableHead rowSpan={2}>班级</TableHead>
                    <TableHead rowSpan={2}>任课教师</TableHead>
                    <TableHead colSpan={2} className="text-center">人数</TableHead>
                    <TableHead colSpan={rawOnly ? 1 : 2} className="text-center">平均分</TableHead>
                    <TableHead rowSpan={2} className="text-right">标准差</TableHead>
                    {rawOnly &&
                      ['单科总分', '最高分', '最低分'].map((label) => (
                        <TableHead key={label} rowSpan={2} className="text-right">
                          {label}
                        </TableHead>
                      ))}
                    {bands.length > 0 && (
                      <TableHead colSpan={bands.length * 2} className="text-center">
                        {rawOnly ? '分数段人数及比率（按学校原表）' : '等级人数及比率（按学校原表）'}
                      </TableHead>
                    )}
                  </TableRow>
                  <TableRow className="bg-slate-50">
                    <TableHead className="text-right">应考</TableHead>
                    <TableHead className="text-right">实考</TableHead>
                    <TableHead className="text-right">原始</TableHead>
                    {!rawOnly && <TableHead className="text-right">等级</TableHead>}
                    {bands.map((label) => (
                      <Fragment key={label}>
                        <TableHead className="text-right">{label}</TableHead>
                        <TableHead className="text-right">比率</TableHead>
                      </Fragment>
                    ))}
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {filteredRows.map((c) => (
                    <TableRow key={c.id}>
                      <TableCell className="font-medium">
                        {c.class_label}
                        <span className="ml-1.5 text-[10px] text-slate-400">
                          {c.class_kind === 'administrative' ? '行政班' : '教学班'}
                        </span>
                      </TableCell>
                      <TableCell>{c.teacher_name ?? '—'}</TableCell>
                      <TableCell className="text-right tabular-nums">
                        {qualityNumber(c.metrics.expected_count, 0)}
                      </TableCell>
                      <TableCell className="text-right tabular-nums">
                        {qualityNumber(c.metrics.actual_count, 0)}
                      </TableCell>
                      <TableCell className="text-right tabular-nums">
                        {qualityNumber(c.metrics.raw_avg)}
                      </TableCell>
                      {!rawOnly && (
                        <TableCell className="text-right tabular-nums">
                          {qualityNumber(c.metrics.grade_avg)}
                        </TableCell>
                      )}
                      <TableCell
                        className="text-right tabular-nums"
                        title={
                          c.metrics.stddev_basis === 'unspecified'
                            ? '官方未注明原始分/等级分口径'
                            : '原始分标准差'
                        }
                      >
                        {qualityNumber(c.metrics.stddev)}
                      </TableCell>
                      {rawOnly &&
                        [c.metrics.score_sum, c.metrics.max_score, c.metrics.min_score].map(
                          (v, i) => (
                            <TableCell key={i} className="text-right tabular-nums">
                              {qualityNumber(v)}
                            </TableCell>
                          ),
                        )}
                      {bands.map((label) => {
                        const band = c.metrics.bands?.find((b) => b.label === label)
                        return (
                          <Fragment key={label}>
                            <TableCell className="text-right tabular-nums">
                              {qualityNumber(band?.count, 0)}
                            </TableCell>
                            <TableCell className="text-right tabular-nums">
                              {qualityPercent(band?.ratio)}
                            </TableCell>
                          </Fragment>
                        )
                      })}
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            )}
          </div>
          {!isEstimated && filteredRows.some((c) => c.metrics.stddev_basis === 'unspecified') ? (
            <p className="mt-2 text-[11px] text-slate-500">
              注：官方标准差未注明原始分还是等级分，按原表值展示；比率沿用学校原表数值。
            </p>
          ) : null}
        </details>
      </CardContent>
    </Card>
  )
}

export function TeachingQualityTables({ data, grade }: { data: PlatformCompare; grade: number }) {
  const adminAll = useMemo(
    () => data.classes.filter((c) => c.class_kind === 'administrative'),
    [data.classes],
  )
  const teachingAll = useMemo(
    () => data.classes.filter((c) => c.class_kind === 'teaching'),
    [data.classes],
  )

  const adminOfficial = useMemo(
    () => adminAll.filter((c) => c.source === 'official').sort(byClassName),
    [adminAll],
  )
  const teachingOfficial = useMemo(
    () => teachingAll.filter((c) => c.source === 'official').sort(byClassName),
    [teachingAll],
  )
  const teachingEstimated = useMemo(
    () => teachingAll.filter((c) => c.source === 'estimated').sort(byClassName),
    [teachingAll],
  )

  const adminAggs = useMemo(
    () =>
      (data.aggregates ?? data.groups?.find((g) => g.class_kind === 'administrative')?.aggregates ?? []).filter(
        (a) => !a.class_kind || a.class_kind === 'administrative',
      ),
    [data.aggregates, data.groups],
  )
  const teachingAggs = useMemo(
    () =>
      (data.aggregates ?? data.groups?.find((g) => g.class_kind === 'teaching')?.aggregates ?? []).filter(
        (a) => !a.class_kind || a.class_kind === 'teaching',
      ),
    [data.aggregates, data.groups],
  )
  const teachingOverlap = Boolean(
    data.groups?.find((g) => g.class_kind === 'teaching')?.has_population_overlap,
  )

  const hasBothKinds = adminOfficial.length > 0 && (teachingOfficial.length > 0 || teachingEstimated.length > 0)
  const hasAnySection =
    adminOfficial.length > 0 || teachingOfficial.length > 0 || teachingEstimated.length > 0

  if (!hasAnySection) {
    return (
      <Card>
        <CardHeader>
          <CardTitle>班级质量分析</CardTitle>
        </CardHeader>
        <CardContent>
          <p className="py-6 text-sm text-slate-500">本场尚未导入官方质量表或任教班学生成绩。</p>
        </CardContent>
      </Card>
    )
  }

  return (
    <div className="space-y-5">
      {hasBothKinds ? (
        <div
          role="note"
          className="rounded-lg border border-amber-200 bg-amber-50/70 px-4 py-2.5 text-xs text-amber-800"
        >
          行政班与教学班包含同一批学生（同人重叠），已分开展示并各自独立计算均值、人数与排名，不合并冒充全级汇总。
        </div>
      ) : null}

      {adminOfficial.length > 0 ? (
        <CompareSectionCard
          data={data}
          grade={grade}
          sectionTitle="行政班官方质量对比"
          sourceLabel="官方质量分析表（行政班）"
          classKind="administrative"
          allKindRows={adminAll}
          sectionRows={adminOfficial}
          aggregates={adminAggs}
          isEstimated={false}
          hasPopulationOverlap={false}
        />
      ) : null}

      {teachingOfficial.length > 0 ? (
        <CompareSectionCard
          data={data}
          grade={grade}
          sectionTitle="教学班官方质量对比"
          sourceLabel="官方质量分析表（教学班）"
          classKind="teaching"
          allKindRows={teachingAll}
          sectionRows={teachingOfficial}
          aggregates={teachingAggs}
          isEstimated={false}
          hasPopulationOverlap={false}
        />
      ) : null}

      {teachingEstimated.length > 0 ? (
        <CompareSectionCard
          data={data}
          grade={grade}
          sectionTitle="任教班自算对比（非全级）"
          sourceLabel="仅根据本人任教班成绩计算（不含年级其他班）"
          classKind="teaching"
          allKindRows={teachingEstimated}
          sectionRows={teachingEstimated}
          aggregates={[]}
          isEstimated={true}
          hasPopulationOverlap={teachingOverlap}
        />
      ) : null}
    </div>
  )
}
