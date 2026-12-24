/**
 * B1 (#8) 多场考试联动对比纯逻辑模块（无 React 依赖，供矩阵、雷达与单科趋势共用）。
 *
 * 职责：
 * 1. 统一的考试选择与时间排序（默认近 5 场，支持近 3 场、近 5 场、全学期、自选多场）；
 * 2. 返回页面保留选择（sessionStorage 持久化，按工作台/学生/学年隔离）；
 * 3. 构建学科行 × 考试时间列的历次矩阵，分开显示等级分档位与年级前百分比，
 *    复用 A2 compareComparableValues 计算严格相邻变化，区分缺考与未录入；
 * 4. 生成单元格回原考次链接（班主任 /homeroom/scores?exam=...、任课 /teaching/scores?exam=...）。
 */

import {
  CANONICAL_SUBJECT_ORDER,
  RANKLESS_TOTAL_TYPES,
  buildComparableKey,
  compareComparableValues,
  formatCleanNumber,
  gradeLabelOf,
  totalTypeDisplayLabel,
  type ComparableDelta,
  type ComparableMetricKind,
  type StorageLike,
} from './comparable-series'

export type ExamSelectionPreset = 'recent_3' | 'recent_5' | 'all' | 'custom'
export type RadarDisplayMode = 'overlay' | 'side_by_side'

export interface TermWindow {
  id: number | string
  name: string
  start_date: string
  end_date: string
  /** 是否对应后端 /shared/terms 中的真实 term_id（支持直接作为 scope term_id 透传）。 */
  is_shared_term?: boolean
}

export interface MultiExamSubjectCell {
  /** 该场考试是否包含该学科记录（false=未录入/未考；true 且分数均空=缺考）。 */
  present: boolean
  score: number | null
  grade_score: number | null
  grade_label?: string | null
  /** 年级前百分比（0–100，越小越靠前）。 */
  percentile: number | null
  rank?: number | null
  rank_denominator?: number | null
}

export interface MultiExamTotalCell {
  present: boolean
  score: number | null
  rank: number | null
  percentile: number | null
  rank_column?: string | null
  rank_fallback_used?: boolean | null
  rank_rule?: string | null
}

export interface MultiExamRecord {
  exam_key: string
  exam_name: string
  exam_label: string
  exam_date: string | null
  grade?: number | null
  subjects: Record<string, MultiExamSubjectCell>
  totals: Record<string, MultiExamTotalCell>
}

export interface PersistedMultiExamSelection {
  preset: ExamSelectionPreset
  customExamKeys: string[]
  focusedRowKey: string | null
  radarMode: RadarDisplayMode
  highlightedExamKey: string | null
}

export type MatrixRowKind = 'subject' | 'total'
export type MatrixPrimaryUnit = 'grade_score' | 'percent_rank' | 'raw_score'

export interface MatrixCellView {
  examKey: string
  examLabel: string
  examDate: string | null
  href: string
  present: boolean
  isAbsent: boolean
  /** 原始分展示文本（如 "88"），缺分时为 null。 */
  rawScoreText: string | null
  /** 等级分展示文本（如 "55 等级分"），与前百分比分开。 */
  gradeScoreText: string | null
  /** 等级分档位（如 "C+"），与前百分比分开。 */
  gradeTierLabel: string | null
  /** 年级前百分比展示文本（如 "前 12.5%"），与等级分档位分开。 */
  percentileText: string | null
  /** 名次文本（总分校名次或任课范围名次，+3 无排名时为 "无排名"）。 */
  rankText: string | null
  /** 缺失原因（缺考 / 未录入 / 缺等级分 / 缺年级前%），完整时为 null。 */
  missingReason: string | null
  /** 与所选范围内前一场考试的相邻变化（首场为 null；前一场缺同口径时 comparable=false）。 */
  adjacentDelta: ComparableDelta | null
}

export interface MatrixRowView {
  rowKey: string
  kind: MatrixRowKind
  subject?: string
  totalType?: string
  label: string
  unitBadge: string
  primaryUnit: MatrixPrimaryUnit
  cells: MatrixCellView[]
}

const SELECTION_STORAGE_PREFIX = 'multi-exam-comparison:v1:'

export const DEFAULT_MULTI_EXAM_SELECTION: PersistedMultiExamSelection = {
  preset: 'recent_5',
  customExamKeys: [],
  focusedRowKey: null,
  radarMode: 'overlay',
  highlightedExamKey: null,
}

function defaultSessionStorage(): StorageLike | null {
  if (typeof window === 'undefined') return null
  try {
    return window.sessionStorage
  } catch {
    return null
  }
}

export function buildMultiExamStorageKey(scope: {
  mode: 'homeroom' | 'teaching'
  personId: string | number
  academicYearId?: number | string | null
  termId?: number | string | null
}): string {
  return `${SELECTION_STORAGE_PREFIX}${scope.mode}:${String(scope.personId)}:ay=${scope.academicYearId ?? 'default'}:term=${scope.termId ?? 'all'}`
}

export function loadMultiExamSelection(
  storageKey: string,
  storage?: StorageLike | null,
): PersistedMultiExamSelection | null {
  const store = storage === undefined ? defaultSessionStorage() : storage
  if (!store) return null
  try {
    const raw = store.getItem(storageKey)
    if (!raw) return null
    const parsed = JSON.parse(raw) as Partial<PersistedMultiExamSelection>
    const preset: ExamSelectionPreset =
      parsed.preset === 'recent_3' ||
      parsed.preset === 'recent_5' ||
      parsed.preset === 'all' ||
      parsed.preset === 'custom'
        ? parsed.preset
        : 'recent_5'
    const customExamKeys = Array.isArray(parsed.customExamKeys)
      ? parsed.customExamKeys.filter((k): k is string => typeof k === 'string')
      : []
    const focusedRowKey = typeof parsed.focusedRowKey === 'string' ? parsed.focusedRowKey : null
    const radarMode: RadarDisplayMode =
      parsed.radarMode === 'side_by_side' ? 'side_by_side' : 'overlay'
    const highlightedExamKey =
      typeof parsed.highlightedExamKey === 'string' ? parsed.highlightedExamKey : null
    return {
      preset,
      customExamKeys,
      focusedRowKey,
      radarMode,
      highlightedExamKey,
    }
  } catch {
    return null
  }
}

export function saveMultiExamSelection(
  storageKey: string,
  state: PersistedMultiExamSelection,
  storage?: StorageLike | null,
): void {
  const store = storage === undefined ? defaultSessionStorage() : storage
  if (!store) return
  try {
    store.setItem(storageKey, JSON.stringify(state))
  } catch {
    // 隐私模式或存储受限时降级为内存态
  }
}

/** 按所选学期日期窗口过滤考试（未选学期时返回全学年；支持 YYYY-MM-DD 与 YYYY-MM）。 */
export function filterExamsByTerm<T extends Pick<MultiExamRecord, 'exam_date'>>(
  exams: ReadonlyArray<T>,
  term: TermWindow | null | undefined,
): T[] {
  if (!term) return [...exams]
  const startDay = term.start_date.slice(0, 10)
  const endDay = term.end_date.slice(0, 10)
  const startMonth = startDay.slice(0, 7)
  const endMonth = endDay.slice(0, 7)
  return exams.filter((exam) => {
    const raw = exam.exam_date?.trim()
    if (!raw) return false
    if (raw.length >= 10) {
      const day = raw.slice(0, 10)
      return day >= startDay && day <= endDay
    }
    if (raw.length >= 7) {
      const ym = raw.slice(0, 7)
      return ym >= startMonth && ym <= endMonth
    }
    return false
  })
}

/** 全部范围预设文案：选定具体学期时显示「全学期」，未选学期时明确显示「全学年」。 */
export function allRangePresetLabel(activeTerm: TermWindow | null | undefined): string {
  return activeTerm ? '全学期' : '全学年'
}

/**
 * 班主任趋势图例与矩阵点击学科联动同步：
 * - 单科模式（soloMode=true）：点击新学科后，唯一可见曲线立即跟随切换至新学科；
 * - 多科模式（soloMode=false）：点击已隐藏学科时恢复该科显示，其余图例显隐保持不变。
 */
export function syncHiddenSubjectsOnFocusChange(params: {
  allSubjects: ReadonlyArray<string>
  prevHidden: ReadonlySet<string>
  soloMode: boolean
  nextFocused: string | null
}): Set<string> {
  const { allSubjects, prevHidden, soloMode, nextFocused } = params
  if (!nextFocused) return new Set(prevHidden)
  if (soloMode) {
    return new Set(allSubjects.filter((s) => s !== nextFocused))
  }
  if (prevHidden.has(nextFocused)) {
    const next = new Set(prevHidden)
    next.delete(nextFocused)
    return next
  }
  return new Set(prevHidden)
}

/** 严格按考试日期升序、名称升序、exam_key 升序排列。 */
export function sortExamsChronologically<T extends Pick<MultiExamRecord, 'exam_date' | 'exam_name' | 'exam_key'>>(
  exams: ReadonlyArray<T>,
): T[] {
  return [...exams].sort(
    (a, b) =>
      (a.exam_date ?? '').localeCompare(b.exam_date ?? '') ||
      a.exam_name.localeCompare(b.exam_name) ||
      a.exam_key.localeCompare(b.exam_key),
  )
}

/** 根据预设或自选键解析最终选中的考试键（始终按时间顺序输出）。 */
export function resolveSelectedExamKeys(
  examsChronological: ReadonlyArray<Pick<MultiExamRecord, 'exam_key'>>,
  preset: ExamSelectionPreset,
  customExamKeys: ReadonlyArray<string>,
): string[] {
  const allKeys = examsChronological.map((e) => e.exam_key)
  if (allKeys.length === 0) return []
  if (preset === 'recent_3') return allKeys.slice(-3)
  if (preset === 'recent_5') return allKeys.slice(-5)
  if (preset === 'all') return allKeys
  const customSet = new Set(customExamKeys)
  const validOrdered = allKeys.filter((k) => customSet.has(k))
  return validOrdered.length > 0 ? validOrdered : allKeys.slice(-5)
}

/** 按选中的 exam_key 过滤考试并保证时间有序（三视图唯一数据源）。 */
export function filterSelectedExams<T extends Pick<MultiExamRecord, 'exam_key' | 'exam_date' | 'exam_name'>>(
  exams: ReadonlyArray<T>,
  preset: ExamSelectionPreset,
  customExamKeys: ReadonlyArray<string>,
): T[] {
  const sorted = sortExamsChronologically(exams)
  const selectedKeySet = new Set(resolveSelectedExamKeys(sorted, preset, customExamKeys))
  return sorted.filter((e) => selectedKeySet.has(e.exam_key))
}

/** 切换单场考试勾选态（自动进入自选模式；至少保留 1 场避免三视图全空）。 */
export function toggleCustomExamKey(
  examsChronological: ReadonlyArray<Pick<MultiExamRecord, 'exam_key'>>,
  currentSelectedKeys: ReadonlyArray<string>,
  targetKey: string,
): string[] {
  const currentSet = new Set(currentSelectedKeys)
  if (currentSet.has(targetKey)) {
    if (currentSet.size <= 1) return [...currentSelectedKeys]
    currentSet.delete(targetKey)
  } else {
    currentSet.add(targetKey)
  }
  return examsChronological.map((e) => e.exam_key).filter((k) => currentSet.has(k))
}

/** 生成点击单元格回原考次的链接。 */
export function buildExamDetailHref(
  mode: 'homeroom' | 'teaching',
  examKey: string,
  options?: { academicYearId?: number | null },
): string {
  const base = mode === 'homeroom' ? '/homeroom/scores' : '/teaching/scores'
  const params = new URLSearchParams()
  params.set('exam', examKey)
  if (mode === 'homeroom' && options?.academicYearId != null) {
    params.set('academic_year_id', String(options.academicYearId))
  }
  return `${base}?${params.toString()}`
}

/** 规范学科顺序排序（语数英→物化生政史地→其余按中文序）。 */
export function orderSubjectsCanonically(subjects: ReadonlyArray<string>): string[] {
  const unique = Array.from(new Set(subjects))
  const order = CANONICAL_SUBJECT_ORDER as readonly string[]
  return unique.sort((a, b) => {
    const ia = order.indexOf(a)
    const ib = order.indexOf(b)
    if (ia !== -1 || ib !== -1) {
      return (ia === -1 ? order.length : ia) - (ib === -1 ? order.length : ib)
    }
    return a.localeCompare(b, 'zh')
  })
}

/** 判断学科行主可比单位（基于全部考试数据判定，避免子集切换导致单位跳变）。 */
export function resolveSubjectPrimaryUnit(
  allExams: ReadonlyArray<MultiExamRecord>,
  subject: string,
): MatrixPrimaryUnit {
  if (allExams.some((e) => e.subjects[subject]?.grade_score != null)) return 'grade_score'
  if (allExams.some((e) => e.subjects[subject]?.percentile != null)) return 'percent_rank'
  return 'raw_score'
}

function primaryUnitBadge(unit: MatrixPrimaryUnit): string {
  if (unit === 'grade_score') return '等级分'
  if (unit === 'percent_rank') return '年级前%'
  return '原始分'
}

/**
 * 构建历次考试矩阵（学科行 × 考试时间列）。
 * - 原值分开显示原始分、等级分档位与年级前百分比；
 * - 相邻变化严格复用 A2 compareComparableValues，只比较当前所选序列中的相邻两场，不跨缺口计算；
 * - 明确区分缺考（记录存在但无有效分）与未录入（该场无该科记录）。
 */
export function buildMultiExamMatrix(params: {
  mode: 'homeroom' | 'teaching'
  allExams: ReadonlyArray<MultiExamRecord>
  selectedExams: ReadonlyArray<MultiExamRecord>
  subjects: ReadonlyArray<string>
  totalTypes?: ReadonlyArray<string>
  academicYearId?: number | null
}): MatrixRowView[] {
  const { mode, allExams, selectedExams, subjects, totalTypes = [], academicYearId } = params
  const orderedSubjects = orderSubjectsCanonically(subjects)
  const rows: MatrixRowView[] = []

  for (const subject of orderedSubjects) {
    const primaryUnit = resolveSubjectPrimaryUnit(allExams, subject)
    const cells: MatrixCellView[] = selectedExams.map((exam, idx) => {
      const cell = exam.subjects[subject]
      const present = Boolean(cell?.present)
      const hasAnyValue =
        present &&
        (cell.score != null ||
          cell.grade_score != null ||
          cell.percentile != null ||
          cell.rank != null)
      const isAbsent = present && !hasAnyValue

      const rawScoreText = cell?.score != null ? formatCleanNumber(cell.score, 1) : null
      const gradeTierLabel =
        cell?.grade_score != null ? (cell.grade_label ?? gradeLabelOf(cell.grade_score)) : null
      const gradeScoreText =
        cell?.grade_score != null ? `${formatCleanNumber(cell.grade_score, 1)} 等级分` : null
      const percentileText =
        cell?.percentile != null ? `前 ${formatCleanNumber(cell.percentile, 2)}%` : null
      const rankText =
        cell?.rank != null
          ? `第 ${cell.rank}${cell.rank_denominator ? `/${cell.rank_denominator}` : ''} 名`
          : null

      let missingReason: string | null = null
      if (!present) {
        missingReason = '未录入'
      } else if (isAbsent) {
        missingReason = '缺考'
      } else if (primaryUnit === 'grade_score' && cell.grade_score == null) {
        missingReason = '缺等级分'
      } else if (primaryUnit === 'percent_rank' && cell.percentile == null) {
        missingReason = '缺年级前%'
      }

      let adjacentDelta: ComparableDelta | null = null
      if (idx > 0) {
        const prevExam = selectedExams[idx - 1]
        const prevCell = prevExam.subjects[subject]
        const prevVal =
          primaryUnit === 'grade_score'
            ? prevCell?.grade_score ?? null
            : primaryUnit === 'percent_rank'
              ? prevCell?.percentile ?? null
              : prevCell?.score ?? null
        const currVal =
          primaryUnit === 'grade_score'
            ? cell?.grade_score ?? null
            : primaryUnit === 'percent_rank'
              ? cell?.percentile ?? null
              : cell?.score ?? null
        const metricKind: ComparableMetricKind =
          primaryUnit === 'grade_score'
            ? 'grade_score'
            : primaryUnit === 'percent_rank'
              ? 'grade_percentile'
              : 'raw_score'
        const prevKey = buildComparableKey({
          academicYearId,
          grade: prevExam.grade ?? null,
          subject,
          referenceGroup:
            mode === 'homeroom'
              ? `school_grade:${prevExam.grade ?? 'unknown'}`
              : `teaching_grade:${prevExam.grade ?? 'unknown'}`,
          metric: metricKind,
          unit: primaryUnit,
        })
        const currKey = buildComparableKey({
          academicYearId,
          grade: exam.grade ?? null,
          subject,
          referenceGroup:
            mode === 'homeroom'
              ? `school_grade:${exam.grade ?? 'unknown'}`
              : `teaching_grade:${exam.grade ?? 'unknown'}`,
          metric: metricKind,
          unit: primaryUnit,
        })
        adjacentDelta = compareComparableValues(
          { value: prevVal, comparableKey: prevKey },
          { value: currVal, comparableKey: currKey },
          primaryUnit,
        )
      }

      return {
        examKey: exam.exam_key,
        examLabel: exam.exam_label,
        examDate: exam.exam_date,
        href: buildExamDetailHref(mode, exam.exam_key, { academicYearId }),
        present,
        isAbsent,
        rawScoreText,
        gradeScoreText,
        gradeTierLabel,
        percentileText,
        rankText,
        missingReason,
        adjacentDelta,
      }
    })

    rows.push({
      rowKey: `subject:${subject}`,
      kind: 'subject',
      subject,
      label: subject,
      unitBadge: primaryUnitBadge(primaryUnit),
      primaryUnit,
      cells,
    })
  }

  for (const totalType of totalTypes) {
    const isRankless = RANKLESS_TOTAL_TYPES.has(totalType)
    const cells: MatrixCellView[] = selectedExams.map((exam, idx) => {
      const cell = exam.totals[totalType]
      const present = Boolean(cell?.present)
      const hasAnyValue =
        present && (cell.score != null || cell.rank != null || cell.percentile != null)
      const isAbsent = present && !hasAnyValue

      const rawScoreText = cell?.score != null ? formatCleanNumber(cell.score, 1) : null
      const percentileText =
        cell?.percentile != null ? `前 ${formatCleanNumber(cell.percentile, 2)}%` : null
      const rankText =
        cell?.rank != null
          ? `第 ${cell.rank} 名`
          : present && !isAbsent && isRankless
            ? '无排名'
            : null

      let missingReason: string | null = null
      if (!present) {
        missingReason = '未录入'
      } else if (isAbsent) {
        missingReason = '缺考'
      }

      let adjacentDelta: ComparableDelta | null = null
      if (idx > 0) {
        const prevExam = selectedExams[idx - 1]
        const prevCell = prevExam.totals[totalType]
        const prevKey = buildComparableKey({
          academicYearId,
          grade: prevExam.grade ?? null,
          totalType,
          referenceGroup: `school_grade:${prevExam.grade ?? 'unknown'}`,
          metric: 'raw_score',
          unit: 'raw_score',
        })
        const currKey = buildComparableKey({
          academicYearId,
          grade: exam.grade ?? null,
          totalType,
          referenceGroup: `school_grade:${exam.grade ?? 'unknown'}`,
          metric: 'raw_score',
          unit: 'raw_score',
        })
        adjacentDelta = compareComparableValues(
          { value: prevCell?.score ?? null, comparableKey: prevKey },
          { value: cell?.score ?? null, comparableKey: currKey },
          'raw_score',
        )
      }

      return {
        examKey: exam.exam_key,
        examLabel: exam.exam_label,
        examDate: exam.exam_date,
        href: buildExamDetailHref(mode, exam.exam_key, { academicYearId }),
        present,
        isAbsent,
        rawScoreText,
        gradeScoreText: null,
        gradeTierLabel: null,
        percentileText,
        rankText,
        missingReason,
        adjacentDelta,
      }
    })

    rows.push({
      rowKey: `total:${totalType}`,
      kind: 'total',
      totalType,
      label: totalTypeDisplayLabel(totalType),
      unitBadge: isRankless ? '等级和' : '总分/校名次',
      primaryUnit: 'raw_score',
      cells,
    })
  }

  return rows
}

export interface HomeroomSubjectTrendChart {
  rows: Array<Record<string, string | number | null>>
  segmentKeysBySubject: Record<string, string[]>
}

/**
 * 班主任学科走势按可比键分段建图（图A1 年级前% / 图A2 等级分共用）：
 * 与矩阵保持同一可比键（含学年与年级），跨年级时拆分为不同 segmentKey，
 * 保留两个有效数据点但物理断开连线（connectNulls=false 无法断开两个相邻非空值）。
 */
export function buildHomeroomSubjectTrendChart(
  selectedExams: ReadonlyArray<{
    exam_key: string
    exam_label: string
    grade?: number | null
    subjects: Record<string, { percentile?: number | null; grade_score?: number | null } | undefined>
  }>,
  subjects: ReadonlyArray<string>,
  unit: 'percent_rank' | 'grade_score',
  options?: { academicYearId?: number | null },
): HomeroomSubjectTrendChart {
  const rows: Array<Record<string, string | number | null>> = selectedExams.map((row) => ({
    exam_key: row.exam_key,
    exam_name: row.exam_label,
  }))
  const segmentKeysBySubject: Record<string, string[]> = {}
  const metric: ComparableMetricKind = unit === 'grade_score' ? 'grade_score' : 'grade_percentile'

  for (const sub of subjects) {
    let segIdx = 0
    let prevKey: string | null = null
    const usedSegs = new Set<string>()

    selectedExams.forEach((exam, idx) => {
      const cell = exam.subjects[sub]
      const val = unit === 'grade_score' ? cell?.grade_score ?? null : cell?.percentile ?? null
      const key = buildComparableKey({
        academicYearId: options?.academicYearId ?? null,
        grade: exam.grade ?? null,
        subject: sub,
        referenceGroup: `school_grade:${exam.grade ?? 'unknown'}`,
        metric,
        unit,
      })
      if (val != null) {
        if (prevKey != null && prevKey !== key) {
          segIdx += 1
        }
        const segKey = `__sub__${sub}__seg_${segIdx}`
        rows[idx][segKey] = val
        usedSegs.add(segKey)
        prevKey = key
      }
    })

    const segKeys = Array.from(usedSegs)
    if (segKeys.length === 0) {
      segKeys.push(`__sub__${sub}__seg_0`)
    }
    for (const segKey of segKeys) {
      for (const row of rows) {
        if (!(segKey in row)) row[segKey] = null
      }
    }
    segmentKeysBySubject[sub] = segKeys
  }

  return { rows, segmentKeysBySubject }
}
