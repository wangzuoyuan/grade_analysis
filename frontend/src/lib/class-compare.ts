/**
 * 班级均分对比、分母口径、分位数与满分绘图公共模块（Issue #5 / A3）。
 *
 * 与后端 `backend/app/analysis/class_compare_stats.py` 保持完全同口径：
 * 1. 优先同范围官方汇总，其次在覆盖充分且无重复人群时按同科实考人数加权，
 *    只知班均值时明确标「各班均分的平均」，绝不标「年级均分」。
 * 2. 有效 0 分班不被丢弃：仅 null/缺值 或 实考人数 === 0（或显式未选）不参与。
 * 3. 行政班与教学班、不同卷别、同人重叠、官方覆盖不全、仅任教班样本均不冒充全级。
 * 4. 自算分布中位数与中间 50% 区间（P25–P75）采用 Hyndman-Fan Type 7 线性插值。
 * 5. 按真实满分绘图（150 分卷均分 120 占比 80% 不截顶）；满分不明或超满分时退回纯数值。
 */

export const QUANTILE_METHOD = 'linear_r7'
export const QUANTILE_METHOD_LABEL =
  '线性插值（Hyndman-Fan Type 7 / Excel PERCENTILE.INC），中位数需有效人数≥1，中间 50% 区间（P25–P75）需有效人数≥4'
export const SMALL_SAMPLE_THRESHOLD = 5
export const IQR_MIN_COUNT = 4

export type ReferenceMethod =
  | 'matching_aggregate'
  | 'weighted_classes'
  | 'unweighted_class_mean'

export interface ReferenceAggregateInput {
  label?: string | null
  class_kind?: string | null
  coverage?: string[]
  coverage_verified?: boolean
  value?: number | null
  actual_count?: number | null
}

export interface ClassAverageItemInput {
  id: string
  label: string
  value: number | null
  actualCount?: number | null
  expectedCount?: number | null
  source?: 'official' | 'estimated' | 'unavailable' | string
  classKind?: 'administrative' | 'teaching' | string
  classType?: string | null
  paperType?: string | null
  fullScore?: number | null
  unselected?: boolean
  bandCountsComplete?: boolean
}

export interface ReferenceMeanResult {
  value: number
  source: string
  method: ReferenceMethod
  label: string
  canClaimGrade: boolean
  denominator: number | null
  denominatorType: 'examinees' | 'classes' | 'official_summary'
  coveredClassCount: number
  participatingClassCount: number
  totalClassCount: number
  coverageComplete: boolean
  smallSample: boolean
  aggregateLabel?: string | null
}

export interface ReferenceMeanEvaluation {
  reference: ReferenceMeanResult | null
  warnings: string[]
  blockedReason: string | null
}

export interface ComputeReferenceOptions {
  aggregates?: ReferenceAggregateInput[]
  expectedTotalClasses?: number
  hasPopulationOverlap?: boolean
  allowWeightedWithoutAggregate?: boolean
  requireBandSumMatch?: boolean
  isFullGradeScope?: boolean
  scopeLabel?: string | null
  checkFullScoreConflict?: boolean
}

export function distinctFullScores(
  classes: ReadonlyArray<{ fullScore?: number | null }>,
): number[] {
  const vals = new Set<number>()
  for (const c of classes) {
    const fs = c.fullScore
    if (fs != null && Number.isFinite(fs) && fs > 0) {
      vals.add(fs)
    }
  }
  return Array.from(vals).sort((a, b) => a - b)
}

export function formatFullScoreConflictWarning(fullScores: ReadonlyArray<number>): string {
  const labels = fullScores.map((v) => `${String(v)} 分`).join(' / ')
  return `存在不同满分卷（${labels}），不可跨满分合并计算总体原始分均分、均差或排名`
}

function roundClean(value: number, digits = 4): number {
  const factor = 10 ** digits
  const rounded = Math.round(value * factor) / factor
  return Object.is(rounded, -0) ? 0 : rounded
}

export function isParticipatingClass(
  value: number | null | undefined,
  actualCount?: number | null,
  unselected = false,
): boolean {
  if (unselected || value == null || !Number.isFinite(value)) return false
  if (actualCount != null && actualCount <= 0) return false
  return true
}

/** 组内排名（降序、同分同名次 1,2,2,4）：保留有效 0 分班，排除缺值与实考 0 人班。 */
export function deriveGroupRanks(
  items: Array<{ id: string; value: number | null; actualCount?: number | null; unselected?: boolean }>,
): Map<string, number | null> {
  const participating = items.filter((item) =>
    isParticipatingClass(item.value, item.actualCount, item.unselected),
  )
  const sorted = [...participating].sort((a, b) => (b.value as number) - (a.value as number))
  const ranks = new Map<string, number | null>()
  for (const item of items) ranks.set(item.id, null)

  let lastValue: number | null = null
  let lastRank = 0
  sorted.forEach((item, index) => {
    const val = item.value as number
    const rank = lastValue !== null && val === lastValue ? lastRank : index + 1
    lastValue = val
    lastRank = rank
    ranks.set(item.id, rank)
  })
  return ranks
}

/** 分位数（Hyndman-Fan Type 7 / Excel PERCENTILE.INC）。 */
export function linearQuantile(sortedValues: number[], p: number): number | null {
  const n = sortedValues.length
  if (n === 0) return null
  if (n === 1) return Math.round(sortedValues[0] * 100) / 100
  const h = (n - 1) * p
  const lo = Math.floor(h)
  const hi = Math.ceil(h)
  const frac = h - lo
  const val = sortedValues[lo] + frac * (sortedValues[hi] - sortedValues[lo])
  return Math.round(val * 100) / 100
}

export interface DistributionSummary {
  validCount: number
  avg: number | null
  median: number | null
  q1: number | null
  q3: number | null
  max: number | null
  min: number | null
  stddev: number | null
  smallSample: boolean
  quantileMethod: string
}

export function computeDistributionStats(values: Array<number | null | undefined>): DistributionSummary {
  const valid = values
    .filter((v): v is number => typeof v === 'number' && Number.isFinite(v))
    .sort((a, b) => a - b)
  const n = valid.length
  if (n === 0) {
    return {
      validCount: 0,
      avg: null,
      median: null,
      q1: null,
      q3: null,
      max: null,
      min: null,
      stddev: null,
      smallSample: true,
      quantileMethod: QUANTILE_METHOD,
    }
  }
  const mean = valid.reduce((sum, x) => sum + x, 0) / n
  const stddev = Math.sqrt(valid.reduce((sum, x) => sum + (x - mean) ** 2, 0) / n)
  return {
    validCount: n,
    avg: Math.round(mean * 100) / 100,
    median: linearQuantile(valid, 0.5),
    q1: n >= IQR_MIN_COUNT ? linearQuantile(valid, 0.25) : null,
    q3: n >= IQR_MIN_COUNT ? linearQuantile(valid, 0.75) : null,
    max: Math.round(valid[n - 1] * 100) / 100,
    min: Math.round(valid[0] * 100) / 100,
    stddev: Math.round(stddev * 100) / 100,
    smallSample: n < SMALL_SAMPLE_THRESHOLD,
    quantileMethod: QUANTILE_METHOD,
  }
}

/** 计算参考基准均分（同范围官方汇总 > 实考人数加权 > 各班均分的平均）。 */
export function computeReferenceMean(
  classes: ClassAverageItemInput[],
  options: ComputeReferenceOptions = {},
): ReferenceMeanEvaluation {
  const warnings: string[] = []
  if (classes.length === 0) {
    return { reference: null, warnings, blockedReason: null }
  }

  const kinds = new Set(classes.map((c) => c.classKind).filter(Boolean))
  if (kinds.size > 1) {
    const msg = '行政班与教学班人群存在重叠，不可合并冒充全级均分'
    return { reference: null, warnings: [msg], blockedReason: msg }
  }

  const paperTypes = Array.from(
    new Set(classes.map((c) => (c.paperType ?? '').trim()).filter(Boolean)),
  ).sort()
  if (paperTypes.length > 1) {
    const msg = `包含不同卷别（${paperTypes.join(' / ')}），不可合并冒充全级均分，请按卷别筛选后对比`
    return { reference: null, warnings: [msg], blockedReason: msg }
  }

  if (options.checkFullScoreConflict !== false) {
    const knownFullScores = distinctFullScores(classes)
    if (knownFullScores.length > 1) {
      const msg = formatFullScoreConflictWarning(knownFullScores)
      return { reference: null, warnings: [msg], blockedReason: msg }
    }
  }

  if (options.hasPopulationOverlap) {
    const msg = '检测到同人重叠（同一学生跨多个班级），不可合并冒充全级均分'
    return { reference: null, warnings: [msg], blockedReason: msg }
  }

  const sources = new Set(classes.map((c) => c.source ?? 'official'))
  sources.delete('unavailable')
  if (sources.size > 1) {
    const msg = '官方班级表与自算样本来源混杂，不可合并计算总体均分'
    return { reference: null, warnings: [msg], blockedReason: msg }
  }

  const effectiveSource = sources.values().next().value ?? 'unavailable'
  const isSampleOnly = effectiveSource !== 'official'
  const isFullGradeScope = isSampleOnly ? false : (options.isFullGradeScope ?? true)

  const participating = classes.filter((c) =>
    isParticipatingClass(c.value, c.actualCount, c.unselected),
  )
  if (participating.length === 0) {
    return { reference: null, warnings, blockedReason: null }
  }

  const totalClasses = options.expectedTotalClasses ?? classes.length
  const coveredClasses = classes.filter(
    (c) =>
      (c.source ?? 'official') !== 'unavailable' &&
      (isParticipatingClass(c.value, c.actualCount, c.unselected) ||
        (c.actualCount != null && c.actualCount === 0)),
  )
  const coverageComplete =
    coveredClasses.length >= totalClasses &&
    coveredClasses.length === classes.length &&
    effectiveSource === 'official'

  if (!coverageComplete && effectiveSource === 'official') {
    warnings.push(
      `官方班级覆盖不全（已覆盖 ${String(coveredClasses.length)}/${String(totalClasses)} 班），不冒充全级均分`,
    )
  }

  const keySet = new Set(classes.map((c) => c.id))
  const onlyKind = kinds.size === 1 ? Array.from(kinds)[0] : null
  const hasSmallSampleClass = participating.some(
    (c) => c.actualCount != null && c.actualCount > 0 && c.actualCount < SMALL_SAMPLE_THRESHOLD,
  )

  // 1. 优先同范围官方汇总
  const aggregates = options.aggregates ?? []
  if (effectiveSource === 'official' && aggregates.length > 0) {
    const matches = aggregates.filter((a) => {
      if (!a.coverage_verified || a.value == null) return false
      if (onlyKind && a.class_kind && a.class_kind !== onlyKind) return false
      const cov = a.coverage ?? []
      return cov.length === keySet.size && cov.every((k) => keySet.has(k))
    })
    const uniqueVals = new Set(matches.map((a) => a.value as number))
    if (uniqueVals.size > 1) {
      const msg = '同范围官方汇总行均分不一致，总体与均差暂不可用'
      warnings.push(msg)
      return { reference: null, warnings, blockedReason: msg }
    }
    if (uniqueVals.size === 1) {
      const agg = matches[0]
      const aggVal = uniqueVals.values().next().value as number
      const canClaimGrade = isFullGradeScope && coverageComplete && !isSampleOnly
      const prefix = options.scopeLabel ?? (canClaimGrade ? '全级' : '同范围')
      return {
        reference: {
          value: roundClean(aggVal, 4),
          source: 'official',
          method: 'matching_aggregate',
          label: `${prefix}官方汇总均分`,
          canClaimGrade,
          denominator: agg.actual_count != null ? Math.round(agg.actual_count) : null,
          denominatorType: agg.actual_count != null ? 'examinees' : 'official_summary',
          coveredClassCount: coveredClasses.length,
          participatingClassCount: participating.length,
          totalClassCount: totalClasses,
          coverageComplete,
          smallSample:
            hasSmallSampleClass ||
            (agg.actual_count != null && agg.actual_count < SMALL_SAMPLE_THRESHOLD),
          aggregateLabel: agg.label ?? null,
        },
        warnings,
        blockedReason: null,
      }
    }
  }

  // 2. 按同科实考人数加权
  const allowWeighted = options.allowWeightedWithoutAggregate ?? true
  const allHaveCounts = participating.every(
    (c) => c.actualCount != null && Number.isFinite(c.actualCount) && c.actualCount > 0,
  )
  const bandOk =
    !options.requireBandSumMatch ||
    participating.every((c) => c.bandCountsComplete !== false)

  if (allHaveCounts && allowWeighted && bandOk) {
    const totalExaminees = participating.reduce((sum, c) => sum + (c.actualCount as number), 0)
    if (totalExaminees > 0) {
      const weighted =
        participating.reduce(
          (sum, c) => sum + (c.value as number) * (c.actualCount as number),
          0,
        ) / totalExaminees
      const canClaimGrade =
        isFullGradeScope && coverageComplete && !isSampleOnly && paperTypes.length <= 1
      let label: string
      if (isSampleOnly) {
        label = '任教班样本加权均分（仅任教班，非全级）'
      } else if (!coverageComplete) {
        label = '已覆盖班级加权均分（覆盖不全，非全级）'
      } else if (options.scopeLabel) {
        label = `${options.scopeLabel}实考人数加权均分`
      } else {
        label = '实考人数加权均分'
      }
      return {
        reference: {
          value: roundClean(weighted, 4),
          source: effectiveSource,
          method: 'weighted_classes',
          label,
          canClaimGrade,
          denominator: totalExaminees,
          denominatorType: 'examinees',
          coveredClassCount: coveredClasses.length,
          participatingClassCount: participating.length,
          totalClassCount: totalClasses,
          coverageComplete,
          smallSample: hasSmallSampleClass || totalExaminees < SMALL_SAMPLE_THRESHOLD,
        },
        warnings,
        blockedReason: null,
      }
    }
  }

  if (!allowWeighted) {
    const msg = '教学班无同范围官方汇总且未证实人群互斥，不直接合并计算总体均分'
    warnings.push(msg)
    return { reference: null, warnings, blockedReason: msg }
  }

  if (options.requireBandSumMatch && allHaveCounts && !bandOk) {
    const msg = '等级人数合计与实考人数不符，等级分总体均分不可加权合并'
    warnings.push(msg)
    return { reference: null, warnings, blockedReason: msg }
  }

  // 3. 缺人数 → 各班均分的平均（绝不标年级均分）
  const unweighted =
    participating.reduce((sum, c) => sum + (c.value as number), 0) / participating.length
  const label = options.scopeLabel
    ? `${options.scopeLabel}各班均分的平均`
    : isSampleOnly
      ? '任教班样本各班均分的平均（非全级）'
      : '各班均分的平均'
  warnings.push('缺少同科实考人数，仅展示“各班均分的平均”（非实考人数加权年级均分）')
  return {
    reference: {
      value: roundClean(unweighted, 4),
      source: effectiveSource,
      method: 'unweighted_class_mean',
      label,
      canClaimGrade: false,
      denominator: participating.length,
      denominatorType: 'classes',
      coveredClassCount: coveredClasses.length,
      participatingClassCount: participating.length,
      totalClassCount: totalClasses,
      coverageComplete,
      smallSample: hasSmallSampleClass || participating.length < 2,
    },
    warnings,
    blockedReason: null,
  }
}

/** 均差列标题：根据参考基准算法明确标明口径，绝不把等权平均标成「较年级均差」。 */
export function diffColumnLabel(ref: ReferenceMeanResult | null): string {
  if (!ref) return '较基准差'
  if (ref.method === 'matching_aggregate') {
    return ref.canClaimGrade ? '较官方年级均差' : '较官方汇总差'
  }
  if (ref.method === 'weighted_classes') {
    return ref.canClaimGrade ? '较实考加权均差' : '较同组加权均差'
  }
  return '较各班均分平均差'
}

/**
 * 满分绘图刻度解析（Issue #5 Step 3 & 验收 2）：
 * - 已知真实满分且所有待绘数值 <= fullScore → 返回 bar 模式（按 value / fullScore 绘图，150 分卷 120 不截顶）；
 * - 满分不明（null/<=0）或存在数值超过标注满分 → 返回 numeric 模式（满分不明用数值，绝不按 100 截顶）。
 */
export interface BarPlotResolution {
  mode: 'bar' | 'numeric'
  fullScore: number | null
  reason: string
}

export function resolveFullScorePlot(
  values: Array<number | null | undefined>,
  fullScore: number | null | undefined,
): BarPlotResolution {
  const nums = values.filter((v): v is number => typeof v === 'number' && Number.isFinite(v))
  if (fullScore == null || !Number.isFinite(fullScore) || fullScore <= 0) {
    return {
      mode: 'numeric',
      fullScore: null,
      reason: '满分不明，按数值展示（不按 100 分假设绘图）',
    }
  }
  if (nums.some((v) => v > fullScore)) {
    return {
      mode: 'numeric',
      fullScore: null,
      reason: `存在超过标注满分（${String(fullScore)}）的数值，已改按数值展示`,
    }
  }
  return {
    mode: 'bar',
    fullScore,
    reason: `按真实满分 ${String(fullScore)} 分绘图`,
  }
}

/** 为按真实满分绘制的纵轴生成均匀可读刻度（如 150 → [0, 30, 60, 90, 120, 150]）。 */
export function fullScoreTicks(fullScore: number): number[] {
  if (!Number.isFinite(fullScore) || fullScore <= 0) return [0]
  const exactSteps = [25, 30, 20, 50, 100, 150, 10, 15, 60, 75, 90, 120, 200]
  for (const step of exactSteps) {
    const n = fullScore / step
    if (Number.isInteger(n) && n >= 3 && n <= 6) {
      return Array.from({ length: n + 1 }, (_, i) => i * step)
    }
  }
  const orderedSteps = [10, 15, 20, 25, 30, 50, 60, 75, 90, 100, 120, 150, 200]
  const step = orderedSteps.find((s) => fullScore / s <= 6) ?? Math.ceil(fullScore / 5)
  const ticks: number[] = []
  for (let v = 0; v < fullScore; v += step) {
    if (fullScore - v < step * 0.35) break
    ticks.push(v)
  }
  ticks.push(fullScore)
  return ticks
}

/** 单条水平条宽度百分比：仅当满分明确且值未超过满分时返回 0–100%，否则返回 null（改用纯数值）。 */
export function proportionalBarWidthPct(
  value: number | null | undefined,
  fullScore: number | null | undefined,
): number | null {
  if (value == null || !Number.isFinite(value) || value < 0) return null
  if (fullScore == null || !Number.isFinite(fullScore) || fullScore <= 0) return null
  if (value > fullScore) return null
  return roundClean((value / fullScore) * 100, 2)
}

/** 通用 CSV 序列化（与页面展示完全一致的导出工具）。 */
export function buildCsvContent(
  metaRows: Array<Array<string | number | null | undefined>>,
  headers: string[],
  dataRows: Array<Array<string | number | null | undefined>>,
): string {
  const escapeCell = (value: string | number | null | undefined): string => {
    const text = value == null ? '' : String(value)
    return `"${text.replaceAll('"', '""')}"`
  }
  const lines = [...metaRows, headers, ...dataRows].map((row) =>
    row.map(escapeCell).join(','),
  )
  return `\uFEFF${lines.join('\n')}`
}

export function triggerCsvDownload(filename: string, csvWithBom: string): void {
  const url = URL.createObjectURL(new Blob([csvWithBom], { type: 'text/csv;charset=utf-8' }))
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = filename
  anchor.click()
  URL.revokeObjectURL(url)
}
