import type { GoalLineVersion, GoalMetric, GoalStudentLine } from './api-v1'

export interface GoalChartSeriesMeta {
  key: string
  label: string
  versionNo: number
  metric: GoalMetric
  lineValue: number
}

export interface GoalChartDataResult<TRow extends Record<string, unknown>> {
  rows: Array<TRow & Record<string, unknown>>
  series: GoalChartSeriesMeta[]
}

/**
 * 判断某个目标线版本的 metric 是否与当前趋势图纵轴指标一致。
 * 前端趋势图的百分比轴 metric 为 `grade_percentile`，对应目标线的 `percent_rank`。
 */
export function goalMetricMatchesAxis(
  goalMetric: GoalMetric | string | null | undefined,
  axisMetric: string | null | undefined,
): boolean {
  if (!goalMetric || !axisMetric) return false
  if (axisMetric === 'grade_percentile') return goalMetric === 'percent_rank'
  return goalMetric === axisMetric
}

/**
 * 按具体版本的指标与线值生成目标线名称，避免换指标后把旧版本标成最新版本的单位或线值。
 */
export function formatGoalVersionLabel(
  version: Pick<GoalLineVersion, 'subject' | 'metric' | 'line_value'>,
): string {
  const subjectPrefix = version.subject ? `${version.subject}` : ''
  if (version.metric === 'percent_rank') {
    return `${subjectPrefix}年级前${version.line_value}%`
  }
  if (version.metric === 'raw_score') {
    return `${subjectPrefix}原始分${version.line_value}分`
  }
  return `${subjectPrefix}等级分${version.line_value}分`
}

export function formatGoalChartSeriesLabel(
  version: Pick<GoalLineVersion, 'version_no' | 'subject' | 'metric' | 'line_value'>,
  hasMultipleVersions: boolean,
): string {
  const base = formatGoalVersionLabel(version)
  return hasMultipleVersions ? `目标线 v${version.version_no} ${base}` : `目标线 ${base}`
}

/**
 * 为趋势图叠加分段目标线：
 * 1. 始终以调用方传入的选中考试序列（`selectedMetricSeries ?? metricSeries`）为底表，
 *    保留所选学科、所选考次与去重标签；
 * 2. 按 `history` 中每个版本的 `metric` 匹配当前纵轴，仅叠加该版本在当前选中考次中
 *    实际参与判定（`state !== 'not_comparable'`）的场次，其余场次置 `null`；
 * 3. 每个版本按自身单位与线值生成系列名，杜绝跨指标污染纵轴。
 */
export function buildGoalChartData<TRow extends Record<string, unknown>>(
  baseRows: readonly TRow[] | null | undefined,
  lines: readonly GoalStudentLine[],
  axisMetric: string | null | undefined,
): GoalChartDataResult<TRow> {
  const rows = (baseRows ?? []).map((row) => ({ ...row }))
  if (rows.length === 0 || lines.length === 0 || !axisMetric) {
    return { rows, series: [] }
  }

  const series: GoalChartSeriesMeta[] = []
  for (const line of lines) {
    const ptsByExam = new Map(line.per_exam.map((p) => [p.exam_key, p]))
    const versionByNo = new Map<number, GoalLineVersion>()
    for (const h of line.history) {
      versionByNo.set(h.version_no, h)
    }
    if (!versionByNo.has(line.version_no)) {
      versionByNo.set(line.version_no, line.line)
    }

    // 仅收集当前选中考次里实际参与判定且 metric 匹配当前纵轴的版本
    const matchingVersions = new Set<number>()
    for (const row of rows) {
      const pt = ptsByExam.get(String(row.examKey ?? ''))
      if (!pt || pt.version_no == null || pt.state === 'not_comparable') continue
      const ver = versionByNo.get(pt.version_no)
      if (!ver || !goalMetricMatchesAxis(ver.metric, axisMetric)) continue
      matchingVersions.add(pt.version_no)
    }

    const sortedVersions = [...matchingVersions].sort((a, b) => a - b)
    const hasMultipleVersions = line.history.length > 1
    for (const v of sortedVersions) {
      const ver = versionByNo.get(v)
      if (!ver) continue
      const key = `goal_${line.lineage_key.slice(0, 8)}_v${v}`
      for (const row of rows) {
        const pt = ptsByExam.get(String(row.examKey ?? ''))
        ;(row as Record<string, unknown>)[key] =
          pt && pt.version_no === v && pt.state !== 'not_comparable'
            ? ver.line_value
            : null
      }
      series.push({
        key,
        label: formatGoalChartSeriesLabel(ver, hasMultipleVersions),
        versionNo: v,
        metric: ver.metric,
        lineValue: ver.line_value,
      })
    }
  }

  return { rows, series }
}

/**
 * 判断某个目标线点位是否为「孤立点」（当前场次有值，且左右相邻场次该版本均无值）。
 * Recharts 在 connectNulls=false 且 dot=false 时，孤立点仅输出 `Mx,yZ` 无可见线段，
 * 需要单独绘制短横线/圆点提示，同时保留跨缺口断线语义。
 */
export function isIsolatedGoalPoint(
  rows: readonly Record<string, unknown>[],
  index: number,
  seriesKey: string,
): boolean {
  if (index < 0 || index >= rows.length) return false
  const cur = rows[index]?.[seriesKey]
  if (cur == null) return false
  const prev = index > 0 ? rows[index - 1]?.[seriesKey] : null
  const next = index < rows.length - 1 ? rows[index + 1]?.[seriesKey] : null
  return prev == null && next == null
}

/**
 * 统一选取趋势图底表（优先使用联动筛选后的 selectedSeries，缺省回退全量 fallbackSeries）
 * 并叠加分段目标线。
 */
export function buildStudentGoalChartData<TRow extends Record<string, unknown>>(params: {
  selectedSeries: { chartRows: readonly TRow[] } | null | undefined
  fallbackSeries: { chartRows: readonly TRow[] } | null | undefined
  lines: readonly GoalStudentLine[]
  axisMetric: string | null | undefined
}): GoalChartDataResult<TRow> {
  const activeSeries = params.selectedSeries ?? params.fallbackSeries
  return buildGoalChartData(activeSeries?.chartRows, params.lines, params.axisMetric)
}

/**
 * 趋势图 Tooltip 格式化：区分成绩曲线与目标线系列名，避免两者都显示成绩指标名。
 */
export function formatTrendTooltipEntry(
  value: unknown,
  seriesName: unknown,
  fallbackMetricLabel: string,
  formatValue: (num: number) => string,
  dash = '—',
): [string, string] {
  const displayName =
    seriesName != null && String(seriesName).trim() !== ''
      ? String(seriesName)
      : fallbackMetricLabel
  const num = typeof value === 'number' ? value : Number(value)
  if (!Number.isFinite(num)) return [dash, displayName]
  return [formatValue(num), displayName]
}
