'use client'

import { useMemo, useState } from 'react'
import {
  PolarAngleAxis,
  PolarGrid,
  PolarRadiusAxis,
  Radar,
  RadarChart,
  ResponsiveContainer,
  Tooltip,
} from 'recharts'
import { cn } from '@/lib/utils'

/**
 * 学生历次成绩雷达（2026-10-25 用户拍板 + B1 #8 联动增强）：
 * - 支持多场叠加、并排对照、突出单场、图例开关，以及悬停和触摸查看真实单位；
 * - 轴值统一换算 0–100「位次分」（仅为绘图坐标，不代表年级中位；禁止按面积下综合能力结论）：
 *   年级前% 轴 = 100 − 前%，等级分轴 =（等级分 − 40）÷ 30 × 100（等级分制 40–70）；
 * - 55 等级分映射绘图坐标 50 时，提示仍为 55 等级分（C+），绝不称为年级中位；
 * - 缺考和未录入返回 null（connectNulls={false}），绝不画零点；
 * - 「总分」轴：位置按总分行年级百分位换算（与学科轴同刻度），悬浮显示第 N 名；
 *   所有有年级百分位的总分口径都作轴，+3（等级和）无名次不进；
 * - 轴数 > 9 拆两张（高一九门场景）：主科雷达 = 语数英 + 总分，选科雷达 = 其余学科；
 *   轴数 ≤ 9（高二/三 6 学科 + 总分）一张。全部数据驱动，不依赖年级配置。
 */

export const GRADE_SCORE_MIN = 40
export const GRADE_SCORE_MAX = 70

const GRADE_SCORE_TIERS: Readonly<Record<number, string>> = {
  70: 'A+',
  67: 'A',
  64: 'B+',
  61: 'B',
  58: 'B-',
  55: 'C+',
  52: 'C',
  49: 'C-',
  46: 'D+',
  43: 'D',
  40: 'E',
}

function gradeTierOf(g: number | null | undefined): string | null {
  if (g == null || !Number.isFinite(g)) return null
  const rounded = Math.round(g)
  if (Math.abs(g - rounded) > 1e-6) return null
  return GRADE_SCORE_TIERS[rounded] ?? null
}

/** 年级前% → 绘图坐标（0–100，越小越靠前 → 越外越好）。 */
export function percentileToRadarScore(p: number): number {
  return 100 - p
}

/** 等级分（40–70）→ 绘图坐标（0–100 线性映射，仅为绘图坐标，非年级中位）。 */
export function gradeScoreToRadarScore(g: number): number {
  return ((g - GRADE_SCORE_MIN) / (GRADE_SCORE_MAX - GRADE_SCORE_MIN)) * 100
}

/** 规范学科序（后端 CANONICAL_SUBJECT_ORDER 同序；未知学科按字母序追加）。 */
const SUBJECT_ORDER = ['语文', '数学', '英语', '物理', '化学', '生物', '政治', '历史', '地理']
const CORE_SUBJECTS = ['语文', '数学', '英语']

/** 总分轴口径排序（+3 为等级分之和、无名次数据，不进雷达）；
 *  2026-10-25 用户反馈「少了三门总分」——所有有年级百分位的总分口径都作轴，不再只选一个。 */
const TOTAL_PRIORITY = ['3+3', '九门', '主三门', '五门']
const RADAR_EXCLUDED_TOTALS = new Set(['+3'])

/** 轴数上限：超过拆「主科雷达 + 选科雷达」两张。
 *  高二/三 = 6 学科 + 2 总分（3+3/三门）= 8 轴一张不拆；
 *  高一 = 9 学科 + 3 总分 = 12 轴拆两张（主科=语数英+全部总分轴，选科=其余学科）。 */
const RADAR_MAX_AXES = 9

/** 总分口径列头映射：学校导出口径名 → 展示名（未映射口径原样展示）。 */
export const TOTAL_TYPE_LABELS: Record<string, string> = {
  '+3': '+3总分（等级和）',
  '主三门': '三门总分',
  '3+3': '3+3总分',
  '五门': '五门总分',
  '九门': '九门总分',
}

export function totalTypeLabel(t: string): string {
  return TOTAL_TYPE_LABELS[t] ?? t
}

/** 一场考试的雷达数据行（与数据源解耦，两个调用方各自组装）。 */
export interface RadarSubjectCell {
  /** 来源年级百分位的百分数（0–100，越小越靠前）；缺失 null 不推算。 */
  percentile: number | null
  grade_score: number | null
  /** 可选：标记该科是否属于缺考（记录存在但分数为空）或未录入。 */
  missing_reason?: string | null
}
export interface RadarTotalCell {
  /** 来源年级百分位的百分数（0–100）；总分轴定位用。 */
  percentile: number | null
  /** 校名次（总分行才有）；悬浮显示「第 N 名」。 */
  rank: number | null
  missing_reason?: string | null
}
export interface RadarExamRow {
  /** 同场考试去重键（exam_name|date），作 recharts dataKey。 */
  exam_key: string
  exam_name: string
  exam_date: string | null
  subjects: Record<string, RadarSubjectCell>
  totals: Record<string, RadarTotalCell>
}

export type RadarDisplayMode = 'overlay' | 'side_by_side'

type AxisStandard = 'percentile' | 'grade' | 'total'

export interface AxisDef {
  /** recharts dataKey / 显示名。 */
  key: string
  standard: AxisStandard
  /** 总分轴的原始口径名（row.totals 的键；key 是展示名不能直接查）。 */
  totalType?: string
  /** 轴上任何考试有值（否则整轴无顶点，不画）。 */
  hasValue: boolean
}

export interface RadarAxisReadout {
  axisKey: string
  standard: AxisStandard
  /** 真实单位原值文案（55 等级分仍提示为 55 等级分，不称为年级中位）。 */
  rawLabel: string
  /** 等级分档位（与前百分比分开）。 */
  gradeTier: string | null
  /** 绘图坐标（0–100），缺失时为 null（不画零点）。 */
  plotCoord: number | null
  isMissing: boolean
}

const RADAR_COLORS = [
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

function radarColor(index: number): string {
  return RADAR_COLORS[index % RADAR_COLORS.length]
}

/** 学科轴标准按数据判定：任一考试有等级分 → 等级分轴；否则前%轴。 */
function subjectStandard(rowCells: Array<RadarSubjectCell | undefined>): AxisStandard {
  return rowCells.some((c) => c?.grade_score != null) ? 'grade' : 'percentile'
}

/** 从完整考试集合预计算各学科轴口径，避免筛选子集时轴单位跳变。 */
export function resolveRadarSubjectStandards(
  allRows: ReadonlyArray<RadarExamRow>,
): Record<string, 'grade' | 'percentile'> {
  const subjects = new Set<string>()
  for (const row of allRows) {
    for (const sub of Object.keys(row.subjects)) subjects.add(sub)
  }
  const out: Record<string, 'grade' | 'percentile'> = {}
  for (const sub of subjects) {
    out[sub] = allRows.some((r) => r.subjects[sub]?.grade_score != null)
      ? 'grade'
      : 'percentile'
  }
  return out
}

/** 悬浮原值文案（不造数：缺前%/等级分/名次一律「—」或缺失原因）。 */
export function axisRawLabel(axis: AxisDef, row: RadarExamRow): string {
  if (axis.standard === 'total') {
    const cell = axis.totalType != null ? row.totals[axis.totalType] : row.totals[axis.key]
    if (!cell) return '未录入'
    if (cell.rank != null) return `第 ${cell.rank} 名`
    if (cell.percentile != null) return `前 ${cell.percentile}%`
    return cell.missing_reason ?? '—'
  }
  const cell = row.subjects[axis.key]
  if (!cell) return '未录入'
  if (axis.standard === 'grade') {
    if (cell.grade_score == null) return cell.missing_reason ?? '—'
    const tier = gradeTierOf(cell.grade_score)
    return tier ? `等级分 ${cell.grade_score}（${tier}）` : `等级分 ${cell.grade_score}`
  }
  return cell.percentile != null ? `前 ${cell.percentile}%` : (cell.missing_reason ?? '—')
}

export function radarValue(axis: AxisDef, row: RadarExamRow): number | null {
  if (axis.standard === 'total') {
    const cell = axis.totalType != null ? row.totals[axis.totalType] : row.totals[axis.key]
    const p = cell?.percentile
    return p != null ? percentileToRadarScore(p) : null
  }
  const cell = row.subjects[axis.key]
  if (!cell) return null
  if (axis.standard === 'grade') {
    return cell.grade_score != null ? gradeScoreToRadarScore(cell.grade_score) : null
  }
  return cell.percentile != null ? percentileToRadarScore(cell.percentile) : null
}

/** 构建单轴真实单位读数（供悬浮 Tooltip 与触摸读数区复用）。 */
export function buildAxisReadout(axis: AxisDef, row: RadarExamRow): RadarAxisReadout {
  const coord = radarValue(axis, row)
  const cell = axis.standard === 'total' ? null : row.subjects[axis.key]
  const gradeTier = axis.standard === 'grade' ? gradeTierOf(cell?.grade_score) : null
  return {
    axisKey: axis.key,
    standard: axis.standard,
    rawLabel: axisRawLabel(axis, row),
    gradeTier,
    plotCoord: coord != null ? Math.round(coord * 10) / 10 : null,
    isMissing: coord == null,
  }
}

export interface RadarTooltipEntry {
  examKey: string
  examName: string
  examDate: string | null
  color: string
  isHighlighted: boolean
  readout: RadarAxisReadout
}

/**
 * 构建悬浮提示条目（按当前悬停轴列出所有可见考次的名称与原值，标明突出场次）：
 * 解决多场叠加时只读 payload[0] 导致悬停第二场却误显示第一场成绩的问题。
 */
export function buildRadarTooltipEntries(params: {
  hoveredAxisKey: string | null
  payloadDataKeys?: ReadonlyArray<string>
  rows: ReadonlyArray<RadarExamRow>
  axes: ReadonlyArray<AxisDef>
  highlightedExamKey?: string | null
  hiddenExams?: ReadonlySet<string>
}): { axis: AxisDef | null; entries: RadarTooltipEntry[] } {
  const { hoveredAxisKey, payloadDataKeys, rows, axes, highlightedExamKey, hiddenExams } = params
  const axis = hoveredAxisKey ? axes.find((a) => a.key === hoveredAxisKey) ?? null : null
  if (!axis) return { axis: null, entries: [] }

  const payloadSet =
    payloadDataKeys && payloadDataKeys.length > 0 ? new Set(payloadDataKeys) : null

  const entries: RadarTooltipEntry[] = []
  rows.forEach((row, index) => {
    if (hiddenExams?.has(row.exam_key)) return
    if (payloadSet && !payloadSet.has(row.exam_key)) return
    entries.push({
      examKey: row.exam_key,
      examName: row.exam_name,
      examDate: row.exam_date,
      color: radarColor(index),
      isHighlighted: highlightedExamKey != null && highlightedExamKey === row.exam_key,
      readout: buildAxisReadout(axis, row),
    })
  })

  // 突出场次置顶，便于多场叠加悬停时一眼定位突出考次
  entries.sort((a, b) => Number(b.isHighlighted) - Number(a.isHighlighted))
  return { axis, entries }
}

/** 自定义悬浮：按当前悬停轴列出所有可见考次的名称与真实单位原值，并标明突出场次。 */
export function RadarTooltipContent({
  active,
  payload,
  label,
  rows,
  axes,
  highlightedExamKey,
  hiddenExams,
}: {
  active?: boolean
  payload?: Array<{ dataKey?: string | number; payload?: { axis?: string } }>
  label?: string | number
  rows: RadarExamRow[]
  axes: AxisDef[]
  highlightedExamKey?: string | null
  hiddenExams?: ReadonlySet<string>
}) {
  if (!active || !payload?.length) return null
  const hoveredAxisKey =
    (label != null && String(label) !== '' ? String(label) : null) ??
    (payload[0]?.payload?.axis ? String(payload[0].payload.axis) : null)
  const payloadDataKeys = payload
    .map((p) => (p.dataKey != null ? String(p.dataKey) : ''))
    .filter((k) => k !== '')

  const { axis, entries } = buildRadarTooltipEntries({
    hoveredAxisKey,
    payloadDataKeys,
    rows,
    axes,
    highlightedExamKey,
    hiddenExams,
  })

  if (!axis || entries.length === 0) return null

  return (
    <div className="min-w-[210px] rounded-md border border-slate-200 bg-white/95 px-3 py-2 text-xs shadow-sm">
      <p className="mb-1.5 flex items-center justify-between gap-2 font-semibold text-slate-800">
        <span>{axis.key}</span>
        <span className="text-[10px] font-normal text-slate-400">
          {entries.length > 1 ? `可见 ${entries.length} 场` : '单场读数'}
        </span>
      </p>
      <ul className="space-y-1">
        {entries.map((entry) => (
          <li
            key={entry.examKey}
            className={cn(
              'flex items-center justify-between gap-3 rounded px-1.5 py-0.5',
              entry.isHighlighted && 'bg-brand-50/90 ring-1 ring-brand-200',
            )}
          >
            <span className="flex items-center gap-1.5 text-slate-600">
              <span
                aria-hidden="true"
                className="h-2 w-2 shrink-0 rounded-full"
                style={{ backgroundColor: entry.color }}
              />
              <span className={cn(entry.isHighlighted && 'font-semibold text-brand-800')}>
                {entry.examName}
              </span>
              {entry.isHighlighted && (
                <span className="rounded bg-brand-600 px-1 py-0 text-[9px] font-medium text-white">
                  已突出
                </span>
              )}
            </span>
            <span className={cn('font-medium tabular-nums text-slate-800', entry.readout.isMissing && 'text-slate-400')}>
              {entry.readout.rawLabel}
              {entry.readout.plotCoord != null && (
                <span className="ml-1 text-[10px] font-normal text-slate-400">
                  (坐标 {entry.readout.plotCoord})
                </span>
              )}
            </span>
          </li>
        ))}
      </ul>
      <p className="mt-1.5 border-t border-slate-100 pt-1 text-[10px] text-slate-400">
        坐标仅用于同图绘图，不代表年级中位；请以原值单位为准。
      </p>
    </div>
  )
}

interface RadarGroup {
  caption: string | null
  axes: AxisDef[]
}

export function StudentScoreRadar({
  rows,
  className,
  groupClassName,
  displayMode: controlledDisplayMode,
  onDisplayModeChange,
  highlightedExamKey: controlledHighlightedExamKey,
  onHighlightExamChange,
  focusedAxis,
  onAxisSelect,
  subjectStandards,
}: {
  rows: RadarExamRow[]
  className?: string
  /** 每张雷达分组容器的附加 class（明细表展开区传 max-w 限宽，两张雷达相邻紧凑；档案页不传随卡片宽）。 */
  groupClassName?: string
  /** 显示模式：多场叠加 / 并排对照（可选受控）。 */
  displayMode?: RadarDisplayMode
  onDisplayModeChange?: (mode: RadarDisplayMode) => void
  /** 突出显示的单场 exam_key（可选受控）。 */
  highlightedExamKey?: string | null
  onHighlightExamChange?: (examKey: string | null) => void
  /** 当前联动聚焦的学科/轴名（用于触摸读数区高亮）。 */
  focusedAxis?: string | null
  /** 点击读数区某学科时通知外部联动时间线。 */
  onAxisSelect?: (axisKey: string) => void
  /** 由完整考试集合预计算的学科轴标准；筛选子集时保持轴单位不跳变。 */
  subjectStandards?: Record<string, 'grade' | 'percentile'>
}) {
  const [hiddenExams, setHiddenExams] = useState<Set<string>>(() => new Set())
  const [internalDisplayMode, setInternalDisplayMode] = useState<RadarDisplayMode>('overlay')
  const [internalHighlightedKey, setInternalHighlightedKey] = useState<string | null>(null)
  const [inspectedExamKey, setInspectedExamKey] = useState<string | null>(null)

  const displayMode = controlledDisplayMode ?? internalDisplayMode
  const setDisplayMode = (mode: RadarDisplayMode) => {
    if (controlledDisplayMode === undefined) setInternalDisplayMode(mode)
    onDisplayModeChange?.(mode)
  }

  const rawHighlightedKey =
    controlledHighlightedExamKey !== undefined ? controlledHighlightedExamKey : internalHighlightedKey
  const highlightedExamKey =
    rawHighlightedKey != null && rows.some((r) => r.exam_key === rawHighlightedKey && !hiddenExams.has(r.exam_key))
      ? rawHighlightedKey
      : null
  const toggleHighlightExam = (key: string) => {
    const next = highlightedExamKey === key ? null : key
    if (controlledHighlightedExamKey === undefined) setInternalHighlightedKey(next)
    onHighlightExamChange?.(next)
    if (next != null) setInspectedExamKey(next)
  }

  const { axes, totalLabels, groups } = useMemo(() => {
    // 学科轴：规范序 ∩ 出现过的学科，任一考试有值才成轴
    const present = SUBJECT_ORDER.filter((sub) =>
      rows.some((r) => r.subjects[sub] != null),
    )
    const extras = Array.from(
      new Set(
        rows.flatMap((r) => Object.keys(r.subjects)).filter((s) => !SUBJECT_ORDER.includes(s)),
      ),
    ).sort((a, b) => a.localeCompare(b, 'zh'))
    const subjectAxes: AxisDef[] = [...present, ...extras].map((sub) => {
      const standard =
        subjectStandards?.[sub] ?? subjectStandard(rows.map((r) => r.subjects[sub]))
      const probe: AxisDef = { key: sub, standard, hasValue: true }
      return { key: sub, standard, hasValue: rows.some((r) => radarValue(probe, r) != null) }
    })

    // 总分轴：全部有年级百分位的口径都作轴（2026-10-25 用户反馈补三门总分；排除 +3），按优先级排序
    const totalCandidates = Array.from(new Set(rows.flatMap((r) => Object.keys(r.totals))))
      .filter((t) => !RADAR_EXCLUDED_TOTALS.has(t))
      .sort((a, b) => {
        const ia = TOTAL_PRIORITY.indexOf(a)
        const ib = TOTAL_PRIORITY.indexOf(b)
        return (ia === -1 ? TOTAL_PRIORITY.length : ia) - (ib === -1 ? TOTAL_PRIORITY.length : ib) || a.localeCompare(b, 'zh')
      })
    const totalAxes: AxisDef[] = totalCandidates
      .filter((t) => rows.some((r) => r.totals[t]?.percentile != null))
      .map((t) => ({ key: totalTypeLabel(t), standard: 'total' as const, totalType: t, hasValue: true }))

    const allAxes = [...subjectAxes.filter((a) => a.hasValue), ...totalAxes]

    // 轴数 > 上限（高一九门+三总分场景）：主科雷达 = 语数英 + 全部总分轴，选科雷达 = 其余学科
    let radarGroups: RadarGroup[]
    if (allAxes.length > RADAR_MAX_AXES) {
      const coreKeys = new Set<string>(CORE_SUBJECTS)
      const coreAxes = allAxes.filter((a) => coreKeys.has(a.key) || a.standard === 'total')
      const restAxes = allAxes.filter((a) => !coreKeys.has(a.key) && a.standard !== 'total')
      radarGroups =
        restAxes.length > 0
          ? [
              { caption: '主科雷达（语数英 + 总分）', axes: coreAxes },
              { caption: '选科雷达', axes: restAxes },
            ]
          : [{ caption: null, axes: coreAxes }]
    } else {
      radarGroups = [{ caption: null, axes: allAxes }]
    }
    return { axes: allAxes, totalLabels: totalAxes.map((a) => a.key), groups: radarGroups }
  }, [rows, subjectStandards])

  const toggleExam = (key: string) => {
    setHiddenExams((current) => {
      const next = new Set(current)
      if (next.has(key)) next.delete(key)
      else next.add(key)
      return next
    })
  }

  const visibleRows = useMemo(
    () => rows.filter((r) => !hiddenExams.has(r.exam_key)),
    [rows, hiddenExams],
  )

  const activeInspectedRow = useMemo(() => {
    if (visibleRows.length === 0) return null
    if (inspectedExamKey) {
      const found = visibleRows.find((r) => r.exam_key === inspectedExamKey)
      if (found) return found
    }
    if (highlightedExamKey) {
      const found = visibleRows.find((r) => r.exam_key === highlightedExamKey)
      if (found) return found
    }
    return visibleRows[visibleRows.length - 1]
  }, [visibleRows, inspectedExamKey, highlightedExamKey])

  if (rows.length === 0 || axes.length === 0) {
    return (
      <div className={cn('flex h-40 items-center justify-center text-xs text-slate-400', className)}>
        该生本段暂无可画雷达的成绩数据（需年级前%、等级分或总分百分位）
      </div>
    )
  }

  return (
    <div className={cn('space-y-3', className)}>
      {/* 顶部控制栏：模式切换（叠加/并排） + 考试图例开关 + 突出单场 */}
      <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
        {rows.length > 1 ? (
          <div className="inline-flex items-center gap-1 self-start rounded-md border border-slate-200 bg-slate-50 p-0.5" role="group" aria-label="雷达显示模式">
            <button
              type="button"
              aria-pressed={displayMode === 'overlay'}
              onClick={() => setDisplayMode('overlay')}
              className={cn(
                'whitespace-nowrap rounded px-2 py-1 text-[11px] font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-300',
                displayMode === 'overlay'
                  ? 'bg-white text-brand-700 shadow-sm'
                  : 'text-slate-600 hover:text-slate-900',
              )}
            >
              多场叠加
            </button>
            <button
              type="button"
              aria-pressed={displayMode === 'side_by_side'}
              onClick={() => setDisplayMode('side_by_side')}
              className={cn(
                'whitespace-nowrap rounded px-2 py-1 text-[11px] font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-300',
                displayMode === 'side_by_side'
                  ? 'bg-white text-brand-700 shadow-sm'
                  : 'text-slate-600 hover:text-slate-900',
              )}
            >
              并排对照
            </button>
          </div>
        ) : (
          <div />
        )}

        <div className="flex min-h-8 flex-wrap items-center gap-1.5" aria-label="雷达考试选择">
          {rows.map((row, index) => {
            const hidden = hiddenExams.has(row.exam_key)
            const highlighted = highlightedExamKey === row.exam_key
            const color = radarColor(index)
            return (
              <div
                key={row.exam_key}
                className={cn(
                  'inline-flex items-center rounded-md border text-[11px] transition-colors',
                  highlighted
                    ? 'border-brand-400 bg-brand-50/70'
                    : 'border-slate-200/80 bg-white',
                )}
              >
                <button
                  type="button"
                  aria-pressed={!hidden}
                  aria-label={`${hidden ? '显示' : '隐藏'}${row.exam_name}雷达`}
                  onClick={() => toggleExam(row.exam_key)}
                  title={row.exam_date ? `${row.exam_name}（${row.exam_date}）` : row.exam_name}
                  className={cn(
                    'inline-flex items-center gap-1.5 rounded-l-md px-2 py-1 font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-300',
                    hidden ? 'text-slate-400 line-through hover:bg-slate-100' : 'text-slate-600 hover:bg-brand-50',
                  )}
                >
                  <span
                    aria-hidden="true"
                    className={cn('h-2 w-2 rounded-full transition-opacity', hidden && 'opacity-30')}
                    style={{ backgroundColor: color }}
                  />
                  {row.exam_name}
                </button>
                {rows.length > 1 && displayMode === 'overlay' && !hidden && (
                  <button
                    type="button"
                    aria-pressed={highlighted}
                    aria-label={`${highlighted ? '取消突出' : '突出'}${row.exam_name}雷达`}
                    onClick={() => toggleHighlightExam(row.exam_key)}
                    className={cn(
                      'border-l border-slate-200/80 px-1.5 py-1 text-[10px] transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-300',
                      highlighted
                        ? 'font-semibold text-brand-700'
                        : 'text-slate-400 hover:bg-slate-50 hover:text-slate-700',
                    )}
                    title={highlighted ? '点击取消突出' : '突出该场考试'}
                  >
                    {highlighted ? '已突出' : '突出'}
                  </button>
                )}
              </div>
            )
          })}
        </div>
      </div>

      {visibleRows.length === 0 ? (
        <div className="flex h-40 items-center justify-center rounded-md border border-dashed border-slate-200 text-xs text-slate-400">
          已隐藏全部场次，点击上方图例按钮恢复显示
        </div>
      ) : displayMode === 'side_by_side' && visibleRows.length > 1 ? (
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3" aria-label="雷达并排对照">
          {visibleRows.map((row) => {
            const colorIndex = rows.findIndex((r) => r.exam_key === row.exam_key)
            const color = radarColor(colorIndex >= 0 ? colorIndex : 0)
            return (
              <div
                key={row.exam_key}
                className="rounded-lg border border-slate-200 bg-white p-3 space-y-2"
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5 min-w-0">
                    <span className="h-2.5 w-2.5 shrink-0 rounded-full" style={{ backgroundColor: color }} />
                    <span className="truncate text-xs font-semibold text-slate-800">{row.exam_name}</span>
                  </div>
                  {row.exam_date && (
                    <span className="shrink-0 text-[10px] text-slate-400">{row.exam_date.slice(0, 10)}</span>
                  )}
                </div>
                {groups.map((group) => {
                  const data = group.axes.map((axis) => ({
                    axis: axis.key,
                    [row.exam_key]: radarValue(axis, row),
                  }))
                  return (
                    <div key={group.caption ?? 'all'} className="space-y-1">
                      {group.caption && (
                        <p className="text-center text-[11px] font-medium text-slate-500">{group.caption}</p>
                      )}
                      <div className="h-56 w-full">
                        <ResponsiveContainer width="100%" height="100%">
                          <RadarChart data={data} outerRadius="70%" innerRadius="8%">
                            <PolarGrid stroke="#dbe7f3" />
                            <PolarAngleAxis dataKey="axis" tick={{ fontSize: 10, fill: '#475569' }} />
                            <PolarRadiusAxis
                              angle={90}
                              domain={[0, 100]}
                              tick={{ fontSize: 8, fill: '#94a3b8' }}
                              tickFormatter={(v: number) => `${v}`}
                              axisLine={false}
                            />
                            <Tooltip
                              content={
                                <RadarTooltipContent
                                  rows={[row]}
                                  axes={group.axes}
                                  highlightedExamKey={row.exam_key}
                                  hiddenExams={hiddenExams}
                                />
                              }
                              isAnimationActive={false}
                            />
                            <Radar
                              name={row.exam_name}
                              dataKey={row.exam_key}
                              stroke={color}
                              fill={color}
                              fillOpacity={0.16}
                              strokeWidth={2}
                              dot={{ r: 2.5, strokeWidth: 1 }}
                              connectNulls={false}
                              isAnimationActive={false}
                            />
                          </RadarChart>
                        </ResponsiveContainer>
                      </div>
                    </div>
                  )
                })}
              </div>
            )
          })}
        </div>
      ) : (
        <div className={cn('grid gap-5', groups.length > 1 && 'xl:grid-cols-2')}>
          {groups.map((group) => {
            const data = group.axes.map((axis) => {
              const item: Record<string, string | number | null> = { axis: axis.key }
              for (const row of rows) item[row.exam_key] = radarValue(axis, row)
              return item
            })
            return (
              <div key={group.caption ?? 'all'} className={cn('space-y-1', groupClassName)}>
                {group.caption && <p className="text-center text-xs font-medium text-slate-600">{group.caption}</p>}
                <div className="h-72 w-full">
                  <ResponsiveContainer width="100%" height="100%">
                    <RadarChart data={data} outerRadius="72%" innerRadius="8%">
                      <PolarGrid stroke="#dbe7f3" />
                      <PolarAngleAxis dataKey="axis" tick={{ fontSize: 11, fill: '#475569' }} />
                      <PolarRadiusAxis
                        angle={90}
                        domain={[0, 100]}
                        tick={{ fontSize: 9, fill: '#94a3b8' }}
                        tickFormatter={(v: number) => `${v}`}
                        axisLine={false}
                      />
                      <Tooltip
                        content={
                          <RadarTooltipContent
                            rows={rows}
                            axes={group.axes}
                            highlightedExamKey={highlightedExamKey}
                            hiddenExams={hiddenExams}
                          />
                        }
                        isAnimationActive={false}
                      />
                      {rows.map((row, index) => {
                        const color = radarColor(index)
                        const isHighlighted = highlightedExamKey === row.exam_key
                        const isDimmed = highlightedExamKey != null && !isHighlighted
                        return (
                          <Radar
                            key={row.exam_key}
                            name={row.exam_name}
                            dataKey={row.exam_key}
                            stroke={color}
                            strokeOpacity={isDimmed ? 0.25 : 1}
                            fill={color}
                            fillOpacity={isHighlighted ? 0.22 : isDimmed ? 0.03 : 0.1}
                            strokeWidth={isHighlighted ? 3 : isDimmed ? 1.25 : 2}
                            dot={{ r: isHighlighted ? 3 : 2, strokeWidth: 1 }}
                            connectNulls={false}
                            isAnimationActive={false}
                            hide={hiddenExams.has(row.exam_key)}
                          />
                        )
                      })}
                    </RadarChart>
                  </ResponsiveContainer>
                </div>
              </div>
            )
          })}
        </div>
      )}

      {/* 触摸 / 键盘原值读数面板（解决手机端无悬停，确保 55 等级分仍提示为 55 等级分而非年级中位） */}
      {activeInspectedRow && (
        <div
          className="rounded-lg border border-slate-200/80 bg-slate-50/70 px-3 py-2.5 text-xs"
          aria-label="雷达原值读数"
        >
          <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
            <span className="font-medium text-slate-700">
              点击/触摸查看原值读数：
              <span className="text-brand-700">{activeInspectedRow.exam_name}</span>
              {activeInspectedRow.exam_date ? `（${activeInspectedRow.exam_date.slice(0, 10)}）` : ''}
            </span>
            {visibleRows.length > 1 && (
              <div className="flex flex-wrap items-center gap-1" role="group" aria-label="切换原值读数场次">
                {visibleRows.map((r) => {
                  const active = r.exam_key === activeInspectedRow.exam_key
                  return (
                    <button
                      key={r.exam_key}
                      type="button"
                      aria-pressed={active}
                      onClick={() => setInspectedExamKey(r.exam_key)}
                      className={cn(
                        'rounded px-2 py-0.5 text-[11px] transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-300',
                        active
                          ? 'bg-brand-600 font-medium text-white'
                          : 'bg-white text-slate-600 hover:bg-slate-100',
                      )}
                    >
                      {r.exam_name}
                    </button>
                  )
                })}
              </div>
            )}
          </div>
          <div className="grid grid-cols-2 gap-1.5 sm:grid-cols-3 lg:grid-cols-4">
            {axes.map((axis) => {
              const readout = buildAxisReadout(axis, activeInspectedRow)
              const isFocused = focusedAxis != null && focusedAxis === axis.key
              const selectable = onAxisSelect != null && axis.standard !== 'total'
              return (
                <button
                  key={axis.key}
                  type="button"
                  disabled={!selectable}
                  onClick={() => selectable && onAxisSelect(axis.key)}
                  className={cn(
                    'flex items-center justify-between gap-2 rounded border px-2 py-1 text-left transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-300',
                    isFocused
                      ? 'border-brand-400 bg-brand-50 text-brand-800'
                      : 'border-slate-200/80 bg-white text-slate-700',
                    selectable ? 'cursor-pointer hover:border-brand-300' : 'cursor-default',
                  )}
                >
                  <span className="truncate text-[11px] text-slate-500">{axis.key}</span>
                  <span className={cn('shrink-0 text-[11px] font-medium tabular-nums', readout.isMissing && 'text-slate-400')}>
                    {readout.rawLabel}
                  </span>
                </button>
              )
            })}
          </div>
        </div>
      )}

      <p className="text-[10px] leading-relaxed text-slate-400">
        各科坐标已换算到 0–100 便于同图对比（仅为绘图位置，不代表年级中位，也不能按多边形面积评价综合能力）：年级前% 轴 = 100 − 前%，等级分轴 =（等级分 − 40）÷ 30 × 100（如 55 等级分映射坐标 50，原值仍为 55 等级分 C+）
        {totalLabels.length > 0 ? `；总分轴为${totalLabels.join('、')}，悬停显示第 N 名` : ''}。缺考和未录入处不画零点。
      </p>
    </div>
  )
}
