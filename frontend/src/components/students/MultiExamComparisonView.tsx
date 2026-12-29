'use client'

/**
 * B1 (#8) 联动多场考试矩阵、雷达图与单科趋势独立嵌入视图。
 *
 * 设计要点：
 * - 单一考试选择（默认近 5 场，支持近 3 场、近 5 场、全学期、自选多场）同步驱动
 *   矩阵、雷达图与单科趋势三个视图，三视图范围完全一致且严格按考试时间有序；
 * - 矩阵按学科行、考试时间列，固定表头和科目首列，窄屏横向滚动，分开显示等级分档位
 *   与前百分比，展示原值、相邻变化与缺失原因（缺考/未录入）；点学科联动时间线，
 *   点单元格回到原考次；
 * - 雷达图复用 StudentScoreRadar（支持多场叠加、并排对照、突出单场、图例开关与触摸读数），
 *   映射刻度仅作绘图坐标，55 等级分仍提示为 55 等级分（C+）而非年级中位；
 * - 选择状态按工作台+学生+学年持久化至 sessionStorage，点击单元格进入原考次后返回仍保留选择；
 * - 作为可嵌入的独立视图交付，供班主任档案、任课档案及后续 B5 (#12) 布局直接复用。
 */

import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react'
import Link from 'next/link'
import {
  ArrowDownRight,
  ArrowUpRight,
  CalendarRange,
  ExternalLink,
  LineChart as LineChartIcon,
  Minus,
  Radar as RadarIcon,
  Table2,
} from 'lucide-react'
import {
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip as RTooltip,
  XAxis as RXAxis,
  YAxis as RYAxis,
} from 'recharts'

import {
  allRangePresetLabel,
  buildMultiExamMatrix,
  buildMultiExamStorageKey,
  DEFAULT_MULTI_EXAM_SELECTION,
  filterExamsByTerm,
  filterSelectedExams,
  loadMultiExamSelection,
  orderSubjectsCanonically,
  resolveSelectedExamKeys,
  resolveSubjectPrimaryUnit,
  saveMultiExamSelection,
  sortExamsChronologically,
  toggleCustomExamKey,
  type ExamSelectionPreset,
  type MatrixCellView,
  type MatrixRowView,
  type MultiExamRecord,
  type PersistedMultiExamSelection,
  type RadarDisplayMode,
  type TermWindow,
} from '@/lib/multi-exam-comparison'
import { formatCleanNumber, gradeLabelOf, type ComparableDelta } from '@/lib/comparable-series'
import {
  resolveRadarSubjectStandards,
  StudentScoreRadar,
  type RadarExamRow,
} from '@/components/students/StudentScoreRadar'
import { Badge } from '@/components/ui/badge'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { cn } from '@/lib/utils'

const DASH = '—'

const PRESET_OPTIONS: ReadonlyArray<{ id: ExamSelectionPreset; label: string }> = [
  { id: 'recent_3', label: '近 3 场' },
  { id: 'recent_5', label: '近 5 场' },
  { id: 'all', label: '全学期' },
  { id: 'custom', label: '自选多场' },
]

export interface MultiExamComparisonContext {
  allExamsChronological: MultiExamRecord[]
  selectedExams: MultiExamRecord[]
  selectedExamKeys: string[]
  preset: ExamSelectionPreset
  focusedSubject: string | null
  radarMode: RadarDisplayMode
  highlightedExamKey: string | null
  setPreset: (preset: ExamSelectionPreset) => void
  toggleExam: (examKey: string) => void
  setFocusedSubject: (subject: string | null) => void
  setRadarMode: (mode: RadarDisplayMode) => void
  setHighlightedExamKey: (examKey: string | null) => void
}

export function useMultiExamComparisonState(params: {
  mode: 'homeroom' | 'teaching'
  personId: string | number
  academicYearId?: number | null
  activeTerm?: TermWindow | null
  exams: ReadonlyArray<MultiExamRecord>
  subjects: ReadonlyArray<string>
}): MultiExamComparisonContext {
  const { mode, personId, academicYearId, activeTerm = null, exams, subjects } = params
  const storageKey = useMemo(
    () =>
      buildMultiExamStorageKey({
        mode,
        personId,
        academicYearId,
        termId: activeTerm?.id ?? null,
      }),
    [mode, personId, academicYearId, activeTerm?.id],
  )

  const [state, setState] = useState<PersistedMultiExamSelection>(() => {
    return loadMultiExamSelection(storageKey) ?? DEFAULT_MULTI_EXAM_SELECTION
  })

  // 切换学生、学年或学期时，恢复对应范围已保存的选择（无则回默认近 5 场）
  useEffect(() => {
    const saved = loadMultiExamSelection(storageKey)
    setState(saved ?? DEFAULT_MULTI_EXAM_SELECTION)
  }, [storageKey])

  const updateState = useCallback(
    (updater: (prev: PersistedMultiExamSelection) => PersistedMultiExamSelection) => {
      setState((prev) => {
        const next = updater(prev)
        saveMultiExamSelection(storageKey, next)
        return next
      })
    },
    [storageKey],
  )

  const allExamsChronological = useMemo(
    () => sortExamsChronologically(filterExamsByTerm(exams, activeTerm)),
    [exams, activeTerm],
  )
  const orderedSubjects = useMemo(() => orderSubjectsCanonically(subjects), [subjects])

  const selectedExamKeys = useMemo(
    () => resolveSelectedExamKeys(allExamsChronological, state.preset, state.customExamKeys),
    [allExamsChronological, state.preset, state.customExamKeys],
  )

  const selectedExams = useMemo(
    () => filterSelectedExams(allExamsChronological, state.preset, state.customExamKeys),
    [allExamsChronological, state.preset, state.customExamKeys],
  )

  const focusedSubject = useMemo(() => {
    if (state.focusedRowKey && state.focusedRowKey.startsWith('subject:')) {
      const sub = state.focusedRowKey.slice('subject:'.length)
      if (orderedSubjects.includes(sub)) return sub
    }
    return orderedSubjects[0] ?? null
  }, [state.focusedRowKey, orderedSubjects])

  const setPreset = useCallback(
    (preset: ExamSelectionPreset) => {
      updateState((prev) => {
        if (preset === 'custom') {
          const currentKeys = resolveSelectedExamKeys(
            allExamsChronological,
            prev.preset,
            prev.customExamKeys,
          )
          return { ...prev, preset: 'custom', customExamKeys: currentKeys }
        }
        return { ...prev, preset }
      })
    },
    [allExamsChronological, updateState],
  )

  const toggleExam = useCallback(
    (examKey: string) => {
      updateState((prev) => {
        const currentKeys = resolveSelectedExamKeys(
          allExamsChronological,
          prev.preset,
          prev.customExamKeys,
        )
        const nextKeys = toggleCustomExamKey(allExamsChronological, currentKeys, examKey)
        return {
          ...prev,
          preset: 'custom',
          customExamKeys: nextKeys,
        }
      })
    },
    [allExamsChronological, updateState],
  )

  const setFocusedSubject = useCallback(
    (subject: string | null) => {
      updateState((prev) => ({
        ...prev,
        focusedRowKey: subject ? `subject:${subject}` : null,
      }))
    },
    [updateState],
  )

  const setRadarMode = useCallback(
    (radarMode: RadarDisplayMode) => {
      updateState((prev) => ({ ...prev, radarMode }))
    },
    [updateState],
  )

  const setHighlightedExamKey = useCallback(
    (highlightedExamKey: string | null) => {
      updateState((prev) => ({ ...prev, highlightedExamKey }))
    },
    [updateState],
  )

  return {
    allExamsChronological,
    selectedExams,
    selectedExamKeys,
    preset: state.preset,
    focusedSubject,
    radarMode: state.radarMode,
    highlightedExamKey: state.highlightedExamKey,
    setPreset,
    toggleExam,
    setFocusedSubject,
    setRadarMode,
    setHighlightedExamKey,
  }
}

function MatrixDeltaBadge({ delta }: { delta: ComparableDelta | null }) {
  if (!delta) return null
  if (!delta.comparable) {
    return (
      <span
        className="text-[10px] text-slate-400"
        title={delta.reason ?? '前一场缺少对应成绩，不跨场次计算涨跌'}
      >
        不可比
      </span>
    )
  }
  if (delta.direction === 'flat') {
    return (
      <span className="inline-flex items-center gap-0.5 text-[10px] text-slate-500">
        <Minus className="h-2.5 w-2.5" aria-hidden="true" />
        持平
      </span>
    )
  }
  const improved = delta.direction === 'improved'
  const Icon = improved ? ArrowUpRight : ArrowDownRight
  return (
    <span
      className={cn(
        'inline-flex items-center gap-0.5 text-[10px] font-medium',
        improved ? 'text-success-600' : 'text-danger-600',
      )}
    >
      <Icon className="h-2.5 w-2.5" aria-hidden="true" />
      {delta.text}
    </span>
  )
}

function MatrixCellContent({ cell, row }: { cell: MatrixCellView; row: MatrixRowView }) {
  const hasNumeric =
    cell.rawScoreText != null ||
    cell.gradeScoreText != null ||
    cell.percentileText != null ||
    cell.rankText != null

  return (
    <Link
      href={cell.href}
      aria-label={`查看 ${cell.examLabel} ${row.label} 原考次`}
      title={`点击返回原考次：${cell.examLabel}${cell.examDate ? `（${cell.examDate.slice(0, 10)}）` : ''}`}
      className="group block min-w-[112px] rounded-md px-2 py-1.5 text-left transition-colors hover:bg-brand-50/70 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-400"
    >
      <div className="flex items-start justify-between gap-1">
        <div className="space-y-0.5">
          {hasNumeric ? (
            <>
              {cell.rawScoreText != null && (
                <div className="text-sm font-semibold tabular-nums text-slate-900">
                  {cell.rawScoreText}
                  <span className="ml-0.5 text-[10px] font-normal text-slate-400">分</span>
                </div>
              )}
              {/* 等级分档位与年级前百分比严格分开展示 */}
              {cell.gradeScoreText != null && (
                <div className="flex flex-wrap items-center gap-1 text-[11px] tabular-nums text-indigo-700">
                  <span>{cell.gradeScoreText}</span>
                  {cell.gradeTierLabel && (
                    <span className="rounded bg-indigo-50 px-1 py-0 text-[10px] font-medium text-indigo-700">
                      {cell.gradeTierLabel}
                    </span>
                  )}
                </div>
              )}
              {cell.percentileText != null && (
                <div className="text-[11px] tabular-nums text-sky-700">
                  {cell.percentileText}
                </div>
              )}
              {cell.rankText != null && (
                <div className="text-[11px] tabular-nums text-slate-500">{cell.rankText}</div>
              )}
              {cell.missingReason && (
                <div className="text-[10px] text-amber-600">{cell.missingReason}</div>
              )}
            </>
          ) : (
            <div className="text-xs font-medium text-slate-400">
              {cell.missingReason ?? DASH}
            </div>
          )}
        </div>
        <ExternalLink
          className="mt-0.5 h-3 w-3 shrink-0 text-slate-300 opacity-0 transition-opacity group-hover:opacity-100 group-focus-visible:opacity-100"
          aria-hidden="true"
        />
      </div>
      {cell.adjacentDelta && (
        <div className="mt-1 border-t border-slate-100 pt-0.5">
          <MatrixDeltaBadge delta={cell.adjacentDelta} />
        </div>
      )}
    </Link>
  )
}

/** 将 MultiExamRecord[] 转为 StudentScoreRadar 消费的 RadarExamRow[]。 */
export function toRadarExamRows(exams: ReadonlyArray<MultiExamRecord>): RadarExamRow[] {
  return exams.map((exam) => ({
    exam_key: exam.exam_key,
    exam_name: exam.exam_label,
    exam_date: exam.exam_date,
    subjects: Object.fromEntries(
      Object.entries(exam.subjects).map(([sub, cell]) => [
        sub,
        {
          percentile: cell.percentile,
          grade_score: cell.grade_score,
          missing_reason: !cell.present
            ? '未录入'
            : cell.score == null && cell.grade_score == null && cell.percentile == null
              ? '缺考'
              : null,
        },
      ]),
    ),
    totals: Object.fromEntries(
      Object.entries(exam.totals).map(([t, cell]) => [
        t,
        {
          percentile: cell.percentile,
          rank: cell.rank,
          missing_reason: !cell.present ? '未录入' : cell.score == null ? '缺考' : null,
        },
      ]),
    ),
  }))
}

/** 独立内置的单科趋势时间线（保留原始单位，缺考和未录入断线不画零点）。 */
function LinkedSingleSubjectTimeline({
  allExams,
  selectedExams,
  subjects,
  focusedSubject,
  onSelectSubject,
}: {
  allExams: ReadonlyArray<MultiExamRecord>
  selectedExams: ReadonlyArray<MultiExamRecord>
  subjects: ReadonlyArray<string>
  focusedSubject: string | null
  onSelectSubject: (subject: string) => void
}) {
  const orderedSubjects = useMemo(() => orderSubjectsCanonically(subjects), [subjects])
  const activeSubject =
    focusedSubject && orderedSubjects.includes(focusedSubject)
      ? focusedSubject
      : orderedSubjects[0] ?? null

  const primaryUnit = useMemo(
    () => (activeSubject ? resolveSubjectPrimaryUnit(allExams, activeSubject) : 'raw_score'),
    [allExams, activeSubject],
  )

  const chartData = useMemo(() => {
    if (!activeSubject) return []
    return selectedExams.map((exam) => {
      const cell = exam.subjects[activeSubject]
      const value =
        primaryUnit === 'grade_score'
          ? cell?.grade_score ?? null
          : primaryUnit === 'percent_rank'
            ? cell?.percentile ?? null
            : cell?.score ?? null
      return {
        exam_key: exam.exam_key,
        exam_label: exam.exam_label,
        exam_date: exam.exam_date,
        value,
        rawScore: cell?.score ?? null,
        gradeTier: cell?.grade_score != null ? (cell.grade_label ?? gradeLabelOf(cell.grade_score)) : null,
        missingReason: !cell?.present
          ? '未录入'
          : cell.score == null && cell.grade_score == null && cell.percentile == null
            ? '缺考'
            : value == null
              ? primaryUnit === 'grade_score'
                ? '缺等级分'
                : '缺年级前%'
              : null,
      }
    })
  }, [activeSubject, selectedExams, primaryUnit])

  const validCount = chartData.filter((d) => d.value != null).length

  if (!activeSubject) return null

  const unitLabel =
    primaryUnit === 'grade_score'
      ? '等级分（40–70）'
      : primaryUnit === 'percent_rank'
        ? '年级前%（越小越靠前）'
        : '原始分'

  return (
    <Card>
      <CardHeader className="space-y-2 pb-3">
        <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <CardTitle className="flex flex-wrap items-center gap-2 text-base">
              <LineChartIcon className="h-4 w-4 text-brand-600" aria-hidden="true" />
              <span>联动单科趋势 · {activeSubject}</span>
              <Badge variant="secondary" className="text-xs font-normal">
                {unitLabel}
              </Badge>
            </CardTitle>
            <CardDescription className="mt-1 text-xs">
              按时间顺序展示所选 {selectedExams.length} 场考试的「{activeSubject}」变化，保留原始单位；点击上方矩阵学科行可切换联动学科，缺考或未录入断线不画零点。
            </CardDescription>
          </div>
          {orderedSubjects.length > 1 && (
            <div className="flex flex-wrap items-center gap-1" role="group" aria-label="切换联动单科">
              {orderedSubjects.map((sub) => {
                const active = sub === activeSubject
                return (
                  <button
                    key={sub}
                    type="button"
                    aria-pressed={active}
                    onClick={() => onSelectSubject(sub)}
                    className={cn(
                      'rounded-md border px-2 py-0.5 text-xs transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-400',
                      active
                        ? 'border-brand-500 bg-brand-50 font-medium text-brand-700'
                        : 'border-slate-200 bg-white text-slate-600 hover:bg-slate-50',
                    )}
                  >
                    {sub}
                  </button>
                )
              })}
            </div>
          )}
        </div>
      </CardHeader>
      <CardContent>
        {validCount === 0 ? (
          <div className="flex h-40 items-center justify-center rounded-md border border-dashed border-slate-200 text-xs text-slate-400">
            所选考试中「{activeSubject}」暂无可绘制的{unitLabel}数据（缺考与未录入不画零点）
          </div>
        ) : (
          <div className="h-56 w-full">
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={chartData} margin={{ top: 10, right: 20, left: 4, bottom: 16 }}>
                <RXAxis
                  dataKey="exam_label"
                  tick={{ fontSize: 11, fill: '#64748b' }}
                  interval={0}
                  angle={-12}
                  textAnchor="end"
                  height={44}
                />
                {primaryUnit === 'percent_rank' ? (
                  <RYAxis
                    reversed
                    domain={[0, 100]}
                    ticks={[0, 25, 50, 75, 100]}
                    tick={{ fontSize: 11, fill: '#64748b' }}
                    tickFormatter={(v: number) => `前${v}%`}
                    width={52}
                  />
                ) : primaryUnit === 'grade_score' ? (
                  <RYAxis
                    domain={[40, 70]}
                    allowDecimals={false}
                    tick={{ fontSize: 11, fill: '#64748b' }}
                    width={44}
                  />
                ) : (
                  <RYAxis
                    domain={['auto', 'auto']}
                    tick={{ fontSize: 11, fill: '#64748b' }}
                    width={44}
                  />
                )}
                <RTooltip
                  labelFormatter={(label) => `考试：${String(label)}`}
                  formatter={(val: unknown, _name: unknown, item: { payload?: { rawScore?: number | null; gradeTier?: string | null; missingReason?: string | null } }) => {
                    const num = typeof val === 'number' ? val : Number(val)
                    if (!Number.isFinite(num)) {
                      return [item?.payload?.missingReason ?? DASH, activeSubject]
                    }
                    if (primaryUnit === 'grade_score') {
                      const tier = item?.payload?.gradeTier
                      const raw = item?.payload?.rawScore
                      const gradeText = `${formatCleanNumber(num, 1)} 等级分${tier ? `（${tier}）` : ''}`
                      return [raw != null ? `${gradeText} · 原始分 ${formatCleanNumber(raw, 1)}` : gradeText, activeSubject]
                    }
                    if (primaryUnit === 'percent_rank') {
                      const raw = item?.payload?.rawScore
                      const pctText = `前 ${formatCleanNumber(num, 2)}%`
                      return [raw != null ? `${pctText} · 原始分 ${formatCleanNumber(raw, 1)}` : pctText, activeSubject]
                    }
                    return [`${formatCleanNumber(num, 1)} 分`, activeSubject]
                  }}
                />
                <Line
                  type="monotone"
                  dataKey="value"
                  name={activeSubject}
                  stroke="#1f7fd6"
                  strokeWidth={2.25}
                  dot={{ r: 3.5 }}
                  connectNulls={false}
                  isAnimationActive={false}
                />
              </LineChart>
            </ResponsiveContainer>
          </div>
        )}
      </CardContent>
    </Card>
  )
}

export interface MultiExamComparisonViewProps {
  mode: 'homeroom' | 'teaching'
  personId: string | number
  academicYearId?: number | null
  exams: ReadonlyArray<MultiExamRecord>
  subjects: ReadonlyArray<string>
  totalTypes?: ReadonlyArray<string>
  /** 当前学年可选学期列表（用于切换学期并落实「全学期」边界）。 */
  terms?: ReadonlyArray<TermWindow>
  /** 当前生效的学期窗口；为 null/undefined 时表示未选学期（展示全学年）。 */
  activeTerm?: TermWindow | null
  /** 切换学期回调（null 表示全学年/不限学期）。 */
  onSelectTerm?: (term: TermWindow | null) => void
  /** 可选外部共享状态（供父页同步其他卡片）；不传时组件自管理并持久化到 sessionStorage。 */
  state?: MultiExamComparisonContext
  /** 可选雷达插槽（不传时渲染内置雷达卡）。 */
  renderRadarSlot?: (ctx: MultiExamComparisonContext) => ReactNode
  /** 可选趋势插槽（不传时渲染内置联动单科趋势卡）。 */
  renderTrendSlot?: (ctx: MultiExamComparisonContext) => ReactNode
  className?: string
}

export function MultiExamComparisonView({
  mode,
  personId,
  academicYearId,
  exams,
  subjects,
  totalTypes = [],
  terms = [],
  activeTerm = null,
  onSelectTerm,
  state: externalState,
  renderRadarSlot,
  renderTrendSlot,
  className,
}: MultiExamComparisonViewProps) {
  const internalState = useMultiExamComparisonState({
    mode,
    personId,
    academicYearId,
    activeTerm,
    exams,
    subjects,
  })
  const ctx = externalState ?? internalState

  const matrixRows = useMemo(
    () =>
      buildMultiExamMatrix({
        mode,
        allExams: ctx.allExamsChronological,
        selectedExams: ctx.selectedExams,
        subjects,
        totalTypes,
        academicYearId,
      }),
    [mode, ctx.allExamsChronological, ctx.selectedExams, subjects, totalTypes, academicYearId],
  )

  const allRadarStandards = useMemo(
    () => resolveRadarSubjectStandards(toRadarExamRows(exams)),
    [exams],
  )
  const radarRows = useMemo(() => toRadarExamRows(ctx.selectedExams), [ctx.selectedExams])
  const fullRangeLabel = allRangePresetLabel(activeTerm)

  if (exams.length === 0 && !activeTerm) {
    return null
  }

  return (
    <section className={cn('space-y-4', className)} aria-label="多场考试联动对比">
      {/* 共享考试选择条：一次选择驱动矩阵、雷达与单科趋势三视图 */}
      <Card>
        <CardHeader className="pb-3">
          <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
            <div>
              <CardTitle className="flex flex-wrap items-center gap-2 text-base">
                <CalendarRange className="h-4 w-4 text-brand-600" aria-hidden="true" />
                <span>多场考试选择</span>
                <Badge variant="secondary" className="text-xs font-normal tabular-nums">
                  已选 {ctx.selectedExams.length} / {ctx.allExamsChronological.length} 场
                </Badge>
                <Badge
                  variant="outline"
                  className={cn(
                    'text-xs font-normal',
                    activeTerm
                      ? 'border-brand-200 bg-brand-50/50 text-brand-700'
                      : 'border-slate-200 text-slate-500',
                  )}
                >
                  {activeTerm ? `学期：${activeTerm.name}` : '未选学期 · 全学年'}
                </Badge>
              </CardTitle>
              <CardDescription className="mt-1 text-xs">
                {activeTerm
                  ? `当前限定「${activeTerm.name}」（${activeTerm.start_date.slice(0, 10)} ~ ${activeTerm.end_date.slice(0, 10)}），`
                  : '当前未限定学期（展示本学年全部考次），'}
                一次选择同步联动下方「历次矩阵」「雷达图」与「单科趋势」，三视图保持相同考次且按考试时间有序；跳转原考次后返回自动保留当前选择。
              </CardDescription>
            </div>
            <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label="考试范围预设">
              {PRESET_OPTIONS.map((opt) => {
                const active = ctx.preset === opt.id
                const label = opt.id === 'all' ? fullRangeLabel : opt.label
                return (
                  <button
                    key={opt.id}
                    type="button"
                    aria-pressed={active}
                    onClick={() => ctx.setPreset(opt.id)}
                    className={cn(
                      'rounded-md border px-2.5 py-1 text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-400',
                      active
                        ? 'border-brand-500 bg-brand-50 text-brand-700'
                        : 'border-slate-200 bg-white text-slate-600 hover:bg-slate-50',
                    )}
                  >
                    {label}
                  </button>
                )
              })}
            </div>
          </div>
          {terms.length > 0 && onSelectTerm && (
            <div className="flex flex-wrap items-center gap-1.5 pt-1" role="group" aria-label="选择学期范围">
              <span className="text-[11px] font-medium text-slate-500">学期范围：</span>
              <button
                type="button"
                aria-pressed={activeTerm == null}
                onClick={() => onSelectTerm(null)}
                className={cn(
                  'rounded-md border px-2 py-0.5 text-[11px] transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-400',
                  activeTerm == null
                    ? 'border-brand-500 bg-brand-50 font-medium text-brand-700'
                    : 'border-slate-200 bg-white text-slate-600 hover:bg-slate-50',
                )}
              >
                全学年（不限学期）
              </button>
              {terms.map((term) => {
                const selected = activeTerm != null && String(activeTerm.id) === String(term.id)
                return (
                  <button
                    key={String(term.id)}
                    type="button"
                    aria-pressed={selected}
                    onClick={() => onSelectTerm(term)}
                    title={`${term.start_date.slice(0, 10)} ~ ${term.end_date.slice(0, 10)}`}
                    className={cn(
                      'rounded-md border px-2 py-0.5 text-[11px] transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-400',
                      selected
                        ? 'border-brand-500 bg-brand-50 font-medium text-brand-700'
                        : 'border-slate-200 bg-white text-slate-600 hover:bg-slate-50',
                    )}
                  >
                    {term.name}
                  </button>
                )
              })}
            </div>
          )}
        </CardHeader>
        <CardContent className="pt-0">
          {ctx.allExamsChronological.length === 0 ? (
            <div className="rounded-md border border-dashed border-slate-200 bg-slate-50/70 px-3 py-4 text-center text-xs text-slate-500">
              {activeTerm
                ? `当前学期「${activeTerm.name}」暂无考试记录，可切换其他学期或「全学年（不限学期）」查看。`
                : '当前范围暂无考试记录。'}
            </div>
          ) : (
            <div
              className="flex flex-wrap items-center gap-1.5"
              role="group"
              aria-label="自选考试场次"
            >
              {ctx.allExamsChronological.map((exam) => {
                const selected = ctx.selectedExamKeys.includes(exam.exam_key)
                const onlyOneLeft = selected && ctx.selectedExamKeys.length <= 1
                return (
                  <button
                    key={exam.exam_key}
                    type="button"
                    aria-pressed={selected}
                    disabled={onlyOneLeft}
                    onClick={() => ctx.toggleExam(exam.exam_key)}
                    title={
                      onlyOneLeft
                        ? '至少保留 1 场考试'
                        : `${selected ? '取消选择' : '选择'} ${exam.exam_label}${exam.exam_date ? `（${exam.exam_date.slice(0, 10)}）` : ''}`
                    }
                    className={cn(
                      'inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-400',
                      selected
                        ? 'border-brand-500 bg-brand-600 font-medium text-white hover:bg-brand-700'
                        : 'border-slate-200 bg-white text-slate-600 hover:border-brand-300 hover:bg-brand-50/50',
                      onlyOneLeft && 'cursor-not-allowed opacity-85',
                    )}
                  >
                    <span>{exam.exam_label}</span>
                    {exam.exam_date && (
                      <span className={cn('text-[10px] tabular-nums', selected ? 'text-brand-100' : 'text-slate-400')}>
                        {exam.exam_date.slice(5, 10)}
                      </span>
                    )}
                  </button>
                )
              })}
            </div>
          )}
        </CardContent>
      </Card>

      {ctx.allExamsChronological.length > 0 && (
        <>

      {/* 视图 1：历次考试矩阵（学科行 × 考试时间列，固定表头和科目，精确读数） */}
      <Card>
        <CardHeader className="pb-3">
          <CardTitle className="flex flex-wrap items-center gap-2 text-base">
            <Table2 className="h-4 w-4 text-brand-600" aria-hidden="true" />
            <span>历次考试矩阵</span>
            {ctx.focusedSubject && (
              <Badge variant="outline" className="text-xs font-normal text-brand-700 border-brand-200 bg-brand-50/50">
                当前联动学科：{ctx.focusedSubject}
              </Badge>
            )}
          </CardTitle>
          <CardDescription className="text-xs">
            按学科行、考试时间列展示原始单位（等级分档位与年级前%分开显示）、相邻场次变化与缺失原因；点击左侧学科名联动单科趋势，点击单元格回到原考次。
          </CardDescription>
        </CardHeader>
        <CardContent>
          <div
            className="max-h-[480px] overflow-auto rounded-lg border border-slate-200 focus-visible:outline focus-visible:outline-2 focus-visible:outline-brand-600"
            role="region"
            tabIndex={0}
            aria-label="历次考试矩阵滚动区"
          >
            <table className="w-full border-collapse text-xs">
              <thead>
                <tr className="border-b border-slate-200 bg-slate-50">
                  <th
                    scope="col"
                    className="sticky left-0 top-0 z-30 min-w-[128px] border-r border-slate-200 bg-slate-50 px-3 py-2.5 text-left font-semibold text-slate-700"
                  >
                    学科 / 指标
                  </th>
                  {ctx.selectedExams.map((exam) => (
                    <th
                      key={exam.exam_key}
                      scope="col"
                      className="sticky top-0 z-20 min-w-[124px] border-r border-slate-100 bg-slate-50 px-3 py-2 text-left font-semibold text-slate-700 last:border-r-0"
                    >
                      <div className="truncate text-slate-800">{exam.exam_label}</div>
                      <div className="mt-0.5 text-[10px] font-normal tabular-nums text-slate-400">
                        {exam.exam_date ? exam.exam_date.slice(0, 10) : '日期未知'}
                      </div>
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {matrixRows.map((row) => {
                  const isFocused = row.kind === 'subject' && row.subject === ctx.focusedSubject
                  return (
                    <tr
                      key={row.rowKey}
                      className={cn(
                        'border-b border-slate-100 last:border-b-0',
                        isFocused ? 'bg-brand-50/40' : 'bg-white hover:bg-slate-50/60',
                      )}
                    >
                      <th
                        scope="row"
                        className={cn(
                          'sticky left-0 z-10 border-r border-slate-200 px-2.5 py-2 text-left align-top font-medium',
                          isFocused ? 'bg-brand-50' : 'bg-white',
                        )}
                      >
                        {row.kind === 'subject' && row.subject ? (
                          <button
                            type="button"
                            aria-pressed={isFocused}
                            aria-label={`联动查看${row.label}单科趋势`}
                            onClick={() => ctx.setFocusedSubject(row.subject ?? null)}
                            className={cn(
                              'flex w-full flex-col items-start gap-0.5 rounded px-1.5 py-1 text-left transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-400',
                              isFocused
                                ? 'text-brand-800'
                                : 'text-slate-800 hover:bg-slate-100',
                            )}
                          >
                            <span className="flex items-center gap-1.5 font-semibold">
                              <span>{row.label}</span>
                              {isFocused && (
                                <span className="rounded bg-brand-600 px-1 py-0 text-[9px] font-normal text-white">
                                  联动中
                                </span>
                              )}
                            </span>
                            <span className="text-[10px] font-normal text-slate-400">
                              {row.unitBadge}
                            </span>
                          </button>
                        ) : (
                          <div className="flex flex-col items-start gap-0.5 px-1.5 py-1">
                            <span className="font-semibold text-slate-800">{row.label}</span>
                            <span className="text-[10px] font-normal text-slate-400">
                              {row.unitBadge}
                            </span>
                          </div>
                        )}
                      </th>
                      {row.cells.map((cell) => (
                        <td
                          key={cell.examKey}
                          className="border-r border-slate-100 p-1 align-top last:border-r-0"
                        >
                          <MatrixCellContent cell={cell} row={row} />
                        </td>
                      ))}
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
          <p className="mt-2 text-[11px] text-slate-400">
            相邻变化仅在当前所选考次的相邻两场间按同一指标计算，中间缺考或缺失成绩时不跨场次计算涨跌；窄屏可左右滑动查看全部考次。
          </p>
        </CardContent>
      </Card>

      {/* 视图 2：历次成绩雷达（保留多选，支持叠加/并排/突出/触摸原值读数） */}
      {renderRadarSlot ? (
        renderRadarSlot(ctx)
      ) : (
        <Card>
          <CardHeader className="pb-3">
            <CardTitle className="flex items-center gap-2 text-base">
              <RadarIcon className="h-4 w-4 text-brand-600" aria-hidden="true" />
              <span>历次成绩雷达</span>
            </CardTitle>
            <CardDescription className="text-xs">
              与矩阵共用同一考试范围（{ctx.selectedExams.length} 场）；支持多场叠加、并排对照、突出单场、图例开关及悬停/触摸查看真实单位。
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

      {/* 视图 3：单科趋势时间线（严格同步考试范围与矩阵选中的学科） */}
      {renderTrendSlot ? (
        renderTrendSlot(ctx)
      ) : (
        <LinkedSingleSubjectTimeline
          allExams={ctx.allExamsChronological}
          selectedExams={ctx.selectedExams}
          subjects={subjects}
          focusedSubject={ctx.focusedSubject}
          onSelectSubject={(sub) => ctx.setFocusedSubject(sub)}
        />
      )}
        </>
      )}
    </section>
  )
}
