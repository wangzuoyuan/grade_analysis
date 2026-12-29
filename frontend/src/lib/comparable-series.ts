/**
 * A2 统一可比指标、可比标识、排名溯源与序列比较工具（前端唯一实现）。
 *
 * 供班主任/教学首页看板（WorkspaceDataDashboard）、教学学生档案/打印页
 * （student/[id]）、班主任学生档案（HomeroomProfileView）以及后续历次矩阵
 * （#8）与目标线（#11）共用：
 *
 * 1. 按学年、年级、学科、选科制度、参照群体、总分种类、指标与单位生成
 *    可比标识（comparableKey），支持显式选取并按范围记忆指标；
 * 2. 高一全科与高二/三语数英支持年级前百分比，高二/三选科支持等级与等级分，
 *    原始分另列；主三门、五门、九门、3+3、+3 严格分开，绝不混连；
 * 3. 缺指标或换口径断线并给出原因，绝不跨缺口计算相邻变化；
 * 4. 首页卡片、折线、学生档案、变化前三科共用同一比较函数与序列规则：
 *    前百分比与等级分分榜，持平标「持平」绝不写下降，不从等级分反推名次；
 * 5. 排名注明实际列、分母、学籍回退与同分规则（1、2、2、4），+3 缺排名时留空。
 */

import type {
  ExamSummary,
  HomeroomStatsResponse,
  TeachingStatsResponse,
} from './api-v1'
import { percentileTrendValue } from './teaching-score-display'

export const BASE_SUBJECTS = ['语文', '数学', '英语'] as const
export const ELECTIVE_SUBJECTS = ['物理', '化学', '生物', '政治', '历史', '地理'] as const
export const CANONICAL_SUBJECT_ORDER = [...BASE_SUBJECTS, ...ELECTIVE_SUBJECTS] as const

export const GRADE_SCORE_LABELS: Readonly<Record<number, string>> = {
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

export const RANKLESS_TOTAL_TYPES = new Set<string>(['+3'])
export const RANK_COLUMN_LABELS: Readonly<Record<string, string>> = {
  xueji_rank: '学籍排名',
  grade_rank: '年级排名',
}
export const TIE_RULE_MIN_RANK = '同分同名次（1、2、2、4）'
export const NO_GRADE_RANK_INFERENCE_NOTE = '不从等级分反推名次'

export const TOTAL_TYPE_DISPLAY_LABELS: Readonly<Record<string, string>> = {
  '+3': '+3总分（等级和）',
  主三门: '主三门总分',
  '3+3': '3+3总分',
  五门: '五门总分',
  九门: '九门总分',
}

export type ComparableUnit =
  | 'percent_rank'
  | 'grade_score'
  | 'raw_score'
  | 'total_avg'
  | 'total_score'
  | 'rank'

export type ComparableMetricKind =
  | 'grade_percentile'
  | 'grade_score'
  | 'raw_score'
  | 'year_rank'
  | 'scope_rank'
  | 'total_avg'
  | 'subject_avg'
  | 'subject_grade_avg'
  | 'subject_percentile_avg'

export interface ComparableDescriptor {
  academicYearId?: number | string | null
  grade?: number | null
  subject?: string | null
  selectionRegime?: string | null
  referenceGroup: string
  totalType?: string | null
  metric: ComparableMetricKind
  unit?: ComparableUnit
}

export interface ComparableMetricOption {
  id: string
  metric: ComparableMetricKind
  label: string
  shortLabel: string
  unit: ComparableUnit
  unitLabel: string
  smallerIsBetter: boolean
  subject?: string | null
  totalType?: string | null
  yAxisDomain: [number | 'auto', number | 'auto']
  yAxisReversed: boolean
  yAxisTicks?: number[]
  description: string
}

export interface ComparableDelta {
  comparable: boolean
  value: number | null
  unit: ComparableUnit | 'percentile_points'
  direction: 'improved' | 'declined' | 'flat' | null
  directionLabel: string | null
  text: string
  reason: string | null
}

export interface RankMeta {
  rank: number | null
  column: 'xueji_rank' | 'grade_rank' | 'score' | null
  columnLabel: string | null
  denominator: number | null
  populationLabel: string
  xuejiRule: string
  fallbackUsed: boolean
  tieRule: string
  missingReason: string | null
}

export interface ComparableSeriesPoint<TMeta = Record<string, unknown>> {
  examKey: string
  examName: string
  examDate: string | null
  dateLabel: string
  value: number | null
  displayValue: string
  comparableKey: string
  missingReason: string | null
  segmentIndex: number | null
  breakBefore: boolean
  breakReason: string | null
  adjacentDelta: ComparableDelta | null
  meta: TMeta
}

export interface ComparableBreakNotice {
  index: number
  examName: string
  kind: 'missing_metric' | 'comparable_break'
  reason: string
}

export interface ComparableSeries<TMeta = Record<string, unknown>> {
  option: ComparableMetricOption
  scopeKey: string
  points: Array<ComparableSeriesPoint<TMeta>>
  /** 供 Recharts 绘图：按段拆出 seg_0/seg_1/... 确保换口径时即使两点都非空也物理断线。 */
  chartRows: Array<Record<string, string | number | null | undefined>>
  segmentKeys: string[]
  validCount: number
  gapCount: number
  breakNotices: ComparableBreakNotice[]
  latestPoint: ComparableSeriesPoint<TMeta> | null
  latestAdjacentDelta: ComparableDelta | null
}

export interface StorageLike {
  getItem(key: string): string | null
  setItem(key: string, value: string): void
}

const PREF_STORAGE_PREFIX = 'comparable-metric-pref:v1:'

const METRIC_DEFAULT_UNIT: Readonly<Record<ComparableMetricKind, ComparableUnit>> = {
  grade_percentile: 'percent_rank',
  subject_percentile_avg: 'percent_rank',
  grade_score: 'grade_score',
  subject_grade_avg: 'grade_score',
  raw_score: 'raw_score',
  subject_avg: 'raw_score',
  total_avg: 'total_avg',
  year_rank: 'rank',
  scope_rank: 'rank',
}

function cleanNum(value: unknown): number | null {
  if (typeof value !== 'number' || !Number.isFinite(value)) return null
  return value
}

export function formatCleanNumber(value: number, digits = 1): string {
  const factor = 10 ** digits
  const rounded = Math.round(value * factor) / factor
  const normalized = Math.abs(rounded) < 1e-9 ? 0 : rounded
  if (Number.isInteger(normalized)) return String(normalized)
  return normalized.toFixed(digits).replace(/\.?0+$/, '')
}

export function gradeLabelOf(gradeScore: number | null | undefined): string | null {
  const n = cleanNum(gradeScore)
  if (n == null) return null
  const rounded = Math.round(n)
  if (Math.abs(n - rounded) > 1e-6) return null
  return GRADE_SCORE_LABELS[rounded] ?? null
}

export function totalTypeDisplayLabel(totalType: string): string {
  return TOTAL_TYPE_DISPLAY_LABELS[totalType] ?? totalType
}

export function isBaseSubject(subject: string | null | undefined): boolean {
  return subject != null && (BASE_SUBJECTS as readonly string[]).includes(subject)
}

export function isElectiveSubject(subject: string | null | undefined): boolean {
  return subject != null && (ELECTIVE_SUBJECTS as readonly string[]).includes(subject)
}

export function selectionRegimeOf(
  grade: number | null | undefined,
  subject?: string | null,
  totalType?: string | null,
): string {
  if (totalType) return `total:${totalType}`
  if (grade === 1) return 'grade1_all'
  if (grade === 2 || grade === 3) {
    if (isBaseSubject(subject)) return 'senior_core'
    if (isElectiveSubject(subject)) return 'senior_elective'
    return 'senior_subject'
  }
  if (isBaseSubject(subject)) return 'core_subject'
  if (isElectiveSubject(subject)) return 'elective_subject'
  return 'general_subject'
}

export function buildComparableKey(desc: ComparableDescriptor): string {
  const regime = desc.selectionRegime ?? selectionRegimeOf(desc.grade, desc.subject, desc.totalType)
  const unit = desc.unit ?? METRIC_DEFAULT_UNIT[desc.metric]
  return [
    `ay=${desc.academicYearId != null && desc.academicYearId !== '' ? String(desc.academicYearId) : 'none'}`,
    `g=${desc.grade != null ? String(desc.grade) : 'unknown'}`,
    `regime=${regime}`,
    `sub=${desc.subject ?? '-'}`,
    `total=${desc.totalType ?? '-'}`,
    `ref=${desc.referenceGroup || 'unspecified'}`,
    `metric=${desc.metric}`,
    `unit=${unit}`,
  ].join('|')
}

export function parseComparableKey(key: string | null | undefined): Record<string, string> {
  if (!key) return {}
  const out: Record<string, string> = {}
  for (const part of key.split('|')) {
    const idx = part.indexOf('=')
    if (idx > 0) out[part.slice(0, idx)] = part.slice(idx + 1)
  }
  return out
}

export function explainComparableMismatch(
  fromKey: string | null | undefined,
  toKey: string | null | undefined,
): string | null {
  if (!fromKey || !toKey || fromKey === toKey) return null
  const a = parseComparableKey(fromKey)
  const b = parseComparableKey(toKey)
  const reasons: string[] = []
  if (a.ay !== b.ay) reasons.push('跨学年不连续比较')
  if (a.g !== b.g) reasons.push('年级变化')
  if (a.total !== b.total) reasons.push(`总分种类不同（${a.total ?? '-'} → ${b.total ?? '-'}）`)
  if (a.sub !== b.sub) reasons.push(`学科不同（${a.sub ?? '-'} → ${b.sub ?? '-'}）`)
  if (a.regime !== b.regime) reasons.push('选科制度/评价标准变化')
  if (a.ref !== b.ref) {
    const refA = a.ref ?? ''
    const refB = b.ref ?? ''
    if (refA.startsWith('school_rank:') && refB.startsWith('school_rank:')) {
      const colA = refA.slice('school_rank:'.length)
      const colB = refB.slice('school_rank:'.length)
      const labelA = RANK_COLUMN_LABELS[colA] ?? colA
      const labelB = RANK_COLUMN_LABELS[colB] ?? colB
      reasons.push(`排名取值列切换（${labelA} → ${labelB}），参照群体不同`)
    } else if (refA.includes('::pop=') && refB.includes('::pop=')) {
      const popA = refA.split('::pop=')[1]
      const popB = refB.split('::pop=')[1]
      if (popA !== popB) {
        reasons.push(`参照群体变化（${popA} → ${popB}）`)
      } else {
        reasons.push('参照群体或筛选范围变化')
      }
    } else {
      reasons.push('参照群体或筛选范围变化')
    }
  }
  if (a.metric !== b.metric || a.unit !== b.unit) reasons.push('指标或单位不同')
  return reasons.length > 0 ? reasons.join('；') : '口径标识不一致'
}

export function buildScopePreferenceKey(scope: {
  mode: string
  surface: string
  academicYearId?: number | string | null
  grade?: number | null
  subject?: string | null
  selectionRegime?: string | null
  referenceGroup: string
}): string {
  const regime = scope.selectionRegime ?? selectionRegimeOf(scope.grade, scope.subject)
  return [
    scope.mode,
    scope.surface,
    `ay=${scope.academicYearId ?? 'none'}`,
    `g=${scope.grade ?? 'unknown'}`,
    `regime=${regime}`,
    `sub=${scope.subject ?? '-'}`,
    `ref=${scope.referenceGroup || 'unspecified'}`,
  ].join('|')
}

function defaultStorage(): StorageLike | null {
  if (typeof window === 'undefined') return null
  try {
    return window.localStorage
  } catch {
    return null
  }
}

export function loadRememberedMetric(
  scopeKey: string,
  allowedIds: ReadonlyArray<string>,
  storage?: StorageLike | null,
): string | null {
  const store = storage === undefined ? defaultStorage() : storage
  if (!store || allowedIds.length === 0) return null
  try {
    const saved = store.getItem(`${PREF_STORAGE_PREFIX}${scopeKey}`)
    return saved != null && allowedIds.includes(saved) ? saved : null
  } catch {
    return null
  }
}

export function saveRememberedMetric(
  scopeKey: string,
  metricId: string,
  storage?: StorageLike | null,
): void {
  const store = storage === undefined ? defaultStorage() : storage
  if (!store) return
  try {
    store.setItem(`${PREF_STORAGE_PREFIX}${scopeKey}`, metricId)
  } catch {
    // 隐私模式或配额不足时静默降级为会话内状态
  }
}

/* ------------------------------------------------------------------ */
/* 排名与溯源规则（1、2、2、4 并列 + 学籍回退 + +3 留空）               */
/* ------------------------------------------------------------------ */

/** 同分同名次（min-rank：1、2、2、4）；空分不参与排名，绝不从等级分反推名次。 */
export function minRanks<TId extends string | number>(
  entries: ReadonlyArray<{ id: TId; score: number | null | undefined }>,
): Map<string, number | null> {
  const validScores = entries
    .map((e) => cleanNum(e.score))
    .filter((v): v is number => v !== null)
  const out = new Map<string, number | null>()
  for (const entry of entries) {
    const score = cleanNum(entry.score)
    if (score === null) {
      out.set(String(entry.id), null)
    } else {
      let higher = 0
      for (const other of validScores) {
        if (other > score) higher += 1
      }
      out.set(String(entry.id), 1 + higher)
    }
  }
  return out
}

export function resolveYearRankDetail(input: {
  xuejiRank?: number | null
  gradeRank?: number | null
  xueji?: number | null
  totalType?: string | null
  denominator?: number | null
}): RankMeta {
  const validXueji =
    input.xuejiRank != null && Number.isFinite(input.xuejiRank) && Math.trunc(input.xuejiRank) >= 1
      ? Math.trunc(input.xuejiRank)
      : null
  const validGrade =
    input.gradeRank != null && Number.isFinite(input.gradeRank) && Math.trunc(input.gradeRank) >= 1
      ? Math.trunc(input.gradeRank)
      : null

  if (input.totalType && RANKLESS_TOTAL_TYPES.has(input.totalType) && validXueji == null && validGrade == null) {
    return {
      rank: null,
      column: null,
      columnLabel: null,
      denominator: input.denominator ?? null,
      populationLabel: '全年级',
      xuejiRule: '+3总分为选科等级分之和，无年级排名（不从等级分反推名次）',
      fallbackUsed: false,
      tieRule: NO_GRADE_RANK_INFERENCE_NOTE,
      missingReason: '+3总分无年级排名（不从等级分反推名次）',
    }
  }

  if (input.xueji != null && Math.trunc(input.xueji) !== 1) {
    return {
      rank: validGrade,
      column: validGrade != null ? 'grade_rank' : null,
      columnLabel: validGrade != null ? '年级排名' : null,
      denominator: input.denominator ?? null,
      populationLabel: '全年级',
      xuejiRule: '学籍非1：只取年级排名列（不回退学籍排名）',
      fallbackUsed: false,
      tieRule: `来源校名次列；${NO_GRADE_RANK_INFERENCE_NOTE}`,
      missingReason: validGrade != null ? null : '学籍非1且年级排名列缺失（不回退学籍排名）',
    }
  }

  const isXueji1 = input.xueji != null && Math.trunc(input.xueji) === 1
  if (validXueji != null) {
    return {
      rank: validXueji,
      column: 'xueji_rank',
      columnLabel: '学籍排名',
      denominator: input.denominator ?? null,
      populationLabel: '全年级',
      xuejiRule: isXueji1 ? '学籍=1：优先取学籍排名列' : '学籍未采集：默认优先取学籍排名列',
      fallbackUsed: false,
      tieRule: `来源校名次列；${NO_GRADE_RANK_INFERENCE_NOTE}`,
      missingReason: null,
    }
  }
  if (validGrade != null) {
    return {
      rank: validGrade,
      column: 'grade_rank',
      columnLabel: '年级排名',
      denominator: input.denominator ?? null,
      populationLabel: '全年级',
      xuejiRule: isXueji1
        ? '学籍=1：学籍排名列缺失，已回退年级排名列'
        : '学籍未采集：学籍排名列缺失，已回退年级排名列',
      fallbackUsed: true,
      tieRule: `来源校名次列；${NO_GRADE_RANK_INFERENCE_NOTE}`,
      missingReason: null,
    }
  }
  return {
    rank: null,
    column: null,
    columnLabel: null,
    denominator: input.denominator ?? null,
    populationLabel: '全年级',
    xuejiRule: isXueji1
      ? '学籍=1：优先学籍排名列，缺时回退年级排名列'
      : '学籍未采集：默认优先学籍排名列，缺时回退年级排名列',
    fallbackUsed: false,
    tieRule: `来源校名次列；${NO_GRADE_RANK_INFERENCE_NOTE}`,
    missingReason: '学籍排名列与年级排名列均缺失',
  }
}

export function buildScopeRankMeta(input: {
  rank: number | null
  denominator: number | null
  populationLabel: string
  missingReason?: string | null
}): RankMeta {
  return {
    rank: input.rank,
    column: 'score',
    columnLabel: '原始分',
    denominator: input.denominator,
    populationLabel: input.populationLabel,
    xuejiRule: '范围名次不涉及学籍回退',
    fallbackUsed: false,
    tieRule: TIE_RULE_MIN_RANK,
    missingReason: input.rank != null ? null : (input.missingReason ?? '缺考或无原始分，名次留空'),
  }
}

export function formatRankProvenance(meta: RankMeta): string {
  const parts: string[] = []
  if (meta.columnLabel) parts.push(`实际列：${meta.columnLabel}`)
  if (meta.populationLabel) parts.push(`群体：${meta.populationLabel}`)
  if (meta.denominator != null && meta.denominator > 0) parts.push(`分母 ${meta.denominator} 人`)
  if (meta.xuejiRule) parts.push(meta.xuejiRule)
  if (meta.tieRule) parts.push(meta.tieRule)
  return parts.join(' · ')
}

/** 比较两次考试的校名次详情：取值列（学籍排名 vs 年级排名）切换时拒算变化并说明原因。 */
export function compareYearRankDetails(
  fromDetail: {
    rank?: number | null
    column?: string | null
    columnLabel?: string | null
    missingReason?: string | null
  } | null | undefined,
  toDetail: {
    rank?: number | null
    column?: string | null
    columnLabel?: string | null
    missingReason?: string | null
  } | null | undefined,
): ComparableDelta {
  const fromRank = cleanNum(fromDetail?.rank)
  const toRank = cleanNum(toDetail?.rank)
  const fromCol = fromDetail?.column ?? null
  const toCol = toDetail?.column ?? null
  if (fromRank !== null && toRank !== null && fromCol && toCol && fromCol !== toCol) {
    const fromLabel = fromDetail?.columnLabel ?? RANK_COLUMN_LABELS[fromCol] ?? fromCol
    const toLabel = toDetail?.columnLabel ?? RANK_COLUMN_LABELS[toCol] ?? toCol
    return {
      comparable: false,
      value: null,
      unit: 'rank',
      direction: null,
      directionLabel: null,
      text: '—',
      reason: `排名取值列切换（${fromLabel} → ${toLabel}），参照群体不同，不计算名次变化`,
    }
  }
  return compareComparableValues(
    { value: fromRank, missingReason: fromDetail?.missingReason ?? null },
    { value: toRank, missingReason: toDetail?.missingReason ?? null },
    'rank',
  )
}

/* ------------------------------------------------------------------ */
/* 稳定考试键与同名异日展示消歧（防同名考试合并覆盖）                   */
/* ------------------------------------------------------------------ */

/** 为任意考试条目生成稳定键：优先 event:/legacy: 键，绝不退化为裸 exam_name。 */
export function stableExamKey(exam: {
  exam_key?: string | null
  exam_name: string
  exam_date?: string | null
}): string {
  const raw = exam.exam_key?.trim()
  if (raw && (raw.startsWith('event:') || raw.startsWith('legacy:') || raw !== exam.exam_name)) {
    return raw
  }
  return `legacy:${exam.exam_name}|${exam.exam_date ?? ''}`
}

/** 当多场考试共享同一 exam_name 时，附带日期或序号生成不冲突的展示标签（供折线/雷达 X 轴使用）。 */
export function disambiguateExamLabels<
  T extends { exam_key: string; exam_name: string; exam_date: string | null },
>(rows: ReadonlyArray<T>): Array<T & { exam_label: string }> {
  const nameCount = new Map<string, number>()
  for (const r of rows) {
    nameCount.set(r.exam_name, (nameCount.get(r.exam_name) ?? 0) + 1)
  }
  const seen = new Map<string, number>()
  return rows.map((r) => {
    if ((nameCount.get(r.exam_name) ?? 0) <= 1) {
      return { ...r, exam_label: r.exam_name }
    }
    const dateTag = r.exam_date ? r.exam_date.slice(5, 10) : null
    const base = dateTag ? `${r.exam_name} (${dateTag})` : r.exam_name
    const count = (seen.get(base) ?? 0) + 1
    seen.set(base, count)
    const label = !dateTag || count > 1 ? `${base} #${count}` : base
    return { ...r, exam_label: label }
  })
}

export interface HomeroomExamMatrixRow {
  exam_key: string
  exam_name: string
  exam_label: string
  exam_date: string | null
  grade: number | null
  subjects: Record<string, { score: number | null; grade_score: number | null; percentile: number | null }>
  totals: Record<
    string,
    {
      score: number | null
      rank: number | null
      percentile: number | null
      rank_column?: string | null
      rank_fallback_used?: boolean | null
      rank_rule?: string | null
    }
  >
}

export interface HomeroomRankBreakNotice {
  totalType: string
  examKey: string
  examName: string
  reason: string
}

export interface HomeroomTotalRankChartModel {
  rows: Array<Record<string, string | number | null | undefined>>
  segmentKeysByTotal: Record<string, string[]>
  breakNotices: HomeroomRankBreakNotice[]
  columnLabelByRowTotal: Record<string, Record<string, string | null>>
}

function reportPct100(v: number | null | undefined): number | null {
  return cleanNum(v) !== null ? Math.round(v! * 10000) / 100 : null
}

/** 按稳定 exam_key 汇总班主任学生报告历次矩阵，同名不同事件/不同日期严格分列不互盖。 */
export function buildHomeroomExamMatrix(report: {
  subjects?: ReadonlyArray<{
    subject: string
    exams: ReadonlyArray<{
      exam_key?: string | null
      exam_name: string
      exam_date?: string | null
      grade?: number | null
      score: number | null
      grade_score?: number | null
      grade_percentile?: number | null
    }>
  }>
  totals?: ReadonlyArray<{
    total_type: string
    exams: ReadonlyArray<{
      exam_key?: string | null
      exam_name: string
      exam_date?: string | null
      grade?: number | null
      score: number | null
      rank?: number | null
      grade_percentile?: number | null
      rank_column?: string | null
      rank_fallback_used?: boolean | null
      rank_rule?: string | null
    }>
  }>
} | null | undefined): HomeroomExamMatrixRow[] {
  if (!report) return []
  const examMap = new Map<string, Omit<HomeroomExamMatrixRow, 'exam_label'>>()

  const rowOf = (
    examKey: string,
    examName: string,
    examDate: string | null,
    grade: number | null,
  ): Omit<HomeroomExamMatrixRow, 'exam_label'> => {
    let row = examMap.get(examKey)
    if (!row) {
      row = {
        exam_key: examKey,
        exam_name: examName,
        exam_date: examDate ?? null,
        grade: grade ?? null,
        subjects: {},
        totals: {},
      }
      examMap.set(examKey, row)
    }
    if (!row.exam_date && examDate) row.exam_date = examDate
    if (row.grade == null && grade != null) row.grade = grade
    return row
  }

  for (const t of report.totals ?? []) {
    for (const e of t.exams) {
      const key = stableExamKey(e)
      rowOf(key, e.exam_name, e.exam_date ?? null, e.grade ?? null).totals[t.total_type] = {
        score: e.score,
        rank: e.rank ?? null,
        percentile: reportPct100(e.grade_percentile),
        rank_column: e.rank_column ?? null,
        rank_fallback_used: e.rank_fallback_used ?? null,
        rank_rule: e.rank_rule ?? null,
      }
    }
  }

  for (const sub of report.subjects ?? []) {
    for (const e of sub.exams) {
      const key = stableExamKey(e)
      rowOf(key, e.exam_name, e.exam_date ?? null, e.grade ?? null).subjects[sub.subject] = {
        score: e.score,
        grade_score: e.grade_score ?? null,
        percentile: reportPct100(e.grade_percentile),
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
}

/** 为图B（总分校名次走势）按 rank_column 分段建图：学籍排名 ↔ 年级排名切换时物理断线并输出说明。 */
export function buildHomeroomTotalRankChart(
  examMatrix: ReadonlyArray<HomeroomExamMatrixRow>,
  rankTotalTypes: ReadonlyArray<string>,
  ctx: { academicYearId?: number | null; grade?: number | null } = {},
): HomeroomTotalRankChartModel {
  const rows: Array<Record<string, string | number | null | undefined>> = examMatrix.map((row) => ({
    exam_key: row.exam_key,
    exam_name: row.exam_label,
  }))
  const segmentKeysByTotal: Record<string, string[]> = {}
  const breakNotices: HomeroomRankBreakNotice[] = []
  const columnLabelByRowTotal: Record<string, Record<string, string | null>> = {}

  for (const row of examMatrix) {
    columnLabelByRowTotal[row.exam_label] = {}
  }

  for (const totalType of rankTotalTypes) {
    const option: ComparableMetricOption = {
      id: `year_rank:${totalType}`,
      metric: 'year_rank',
      label: `${totalTypeDisplayLabel(totalType)}校名次`,
      shortLabel: totalTypeDisplayLabel(totalType),
      unit: 'rank',
      unitLabel: '名',
      smallerIsBetter: true,
      totalType,
      yAxisDomain: ['auto', 'auto'],
      yAxisReversed: true,
      description: '总分校名次走势（取值列在学籍排名与年级排名间切换时自动断线）',
    }
    const rawPoints = examMatrix.map((row) => {
      const cell = row.totals[totalType]
      const col = cell?.rank_column ?? null
      columnLabelByRowTotal[row.exam_label][totalType] = col ? (RANK_COLUMN_LABELS[col] ?? col) : null
      const refGroup = col ? `school_rank:${col}` : 'school_rank:unspecified'
      const comparableKey = buildComparableKey({
        academicYearId: ctx.academicYearId ?? null,
        grade: row.grade ?? ctx.grade ?? null,
        totalType,
        referenceGroup: refGroup,
        metric: 'year_rank',
        unit: 'rank',
      })
      return {
        examKey: row.exam_key,
        examName: row.exam_label,
        examDate: row.exam_date,
        dateLabel: row.exam_label,
        value: cell?.rank ?? null,
        comparableKey,
        missingReason: cell?.rank == null ? `本场缺少${totalTypeDisplayLabel(totalType)}校名次` : null,
        meta: { rankColumn: col },
      }
    })

    const series = buildComparableSeries(option, `homeroom-profile-rank:${totalType}`, rawPoints)
    const segKeys = series.segmentKeys.map((seg) => `__rank__${totalType}__${seg}`)
    segmentKeysByTotal[totalType] = segKeys
    for (let idx = 0; idx < examMatrix.length; idx += 1) {
      for (let sIdx = 0; sIdx < series.segmentKeys.length; sIdx += 1) {
        rows[idx][segKeys[sIdx]] = series.chartRows[idx][series.segmentKeys[sIdx]] ?? null
      }
    }
    for (const notice of series.breakNotices) {
      if (notice.kind === 'comparable_break') {
        const pt = series.points[notice.index]
        breakNotices.push({
          totalType,
          examKey: pt?.examKey ?? '',
          examName: notice.examName,
          reason: notice.reason,
        })
      }
    }
  }

  return { rows, segmentKeysByTotal, breakNotices, columnLabelByRowTotal }
}

/* ------------------------------------------------------------------ */
/* 同口径比较函数（趋势、历次矩阵 #8、目标线 #11 共用）                 */
/* ------------------------------------------------------------------ */

export function compareComparableValues(
  fromPoint: { value: number | null | undefined; comparableKey?: string | null; missingReason?: string | null },
  toPoint: { value: number | null | undefined; comparableKey?: string | null; missingReason?: string | null },
  unit: ComparableUnit,
): ComparableDelta {
  const mismatch = explainComparableMismatch(fromPoint.comparableKey, toPoint.comparableKey)
  if (mismatch != null) {
    return {
      comparable: false,
      value: null,
      unit,
      direction: null,
      directionLabel: null,
      text: '—',
      reason: mismatch,
    }
  }

  const vFrom = cleanNum(fromPoint.value)
  const vTo = cleanNum(toPoint.value)
  if (vFrom === null || vTo === null) {
    const reasons: string[] = []
    if (vFrom === null) reasons.push(fromPoint.missingReason || '上一场指标缺失')
    if (vTo === null) reasons.push(toPoint.missingReason || '本场指标缺失')
    return {
      comparable: false,
      value: null,
      unit,
      direction: null,
      directionLabel: null,
      text: '—',
      reason: reasons.join('；'),
    }
  }

  if (unit === 'percent_rank') {
    // 输入为 0–100 百分数（如前 34% → 前 41%），差值单位 = 百分点
    const diff = Math.round((vTo - vFrom) * 10) / 10
    if (Math.abs(diff) < 1e-9) {
      return {
        comparable: true,
        value: 0,
        unit: 'percentile_points',
        direction: 'flat',
        directionLabel: '持平',
        text: '持平',
        reason: null,
      }
    }
    if (diff < 0) {
      return {
        comparable: true,
        value: diff,
        unit: 'percentile_points',
        direction: 'improved',
        directionLabel: '相对位置上升',
        text: `前进 ${formatCleanNumber(Math.abs(diff))} 个百分点`,
        reason: null,
      }
    }
    return {
      comparable: true,
      value: diff,
      unit: 'percentile_points',
      direction: 'declined',
      directionLabel: '相对位置下降',
      text: `后退 ${formatCleanNumber(Math.abs(diff))} 个百分点`,
      reason: null,
    }
  }

  if (unit === 'rank') {
    const diff = Math.round(vTo) - Math.round(vFrom)
    if (diff === 0) {
      return {
        comparable: true,
        value: 0,
        unit: 'rank',
        direction: 'flat',
        directionLabel: '持平',
        text: '持平',
        reason: null,
      }
    }
    if (diff < 0) {
      return {
        comparable: true,
        value: diff,
        unit: 'rank',
        direction: 'improved',
        directionLabel: '相对位置上升',
        text: `前进 ${Math.abs(diff)} 名`,
        reason: null,
      }
    }
    return {
      comparable: true,
      value: diff,
      unit: 'rank',
      direction: 'declined',
      directionLabel: '相对位置下降',
      text: `后退 ${Math.abs(diff)} 名`,
      reason: null,
    }
  }

  const diff = Math.round((vTo - vFrom) * 10) / 10
  const prefix = unit === 'grade_score' ? '等级分' : '分数'
  if (Math.abs(diff) < 1e-9) {
    return {
      comparable: true,
      value: 0,
      unit,
      direction: 'flat',
      directionLabel: '持平',
      text: '持平',
      reason: null,
    }
  }
  if (diff > 0) {
    return {
      comparable: true,
      value: diff,
      unit,
      direction: 'improved',
      directionLabel: `${prefix}上升`,
      text: `+${formatCleanNumber(diff)} 分`,
      reason: null,
    }
  }
  return {
    comparable: true,
    value: diff,
    unit,
    direction: 'declined',
    directionLabel: `${prefix}下降`,
    text: `-${formatCleanNumber(Math.abs(diff))} 分`,
    reason: null,
  }
}

/** 供目标线（#11）复用的同口径达标比较函数：跨口径直接拒算。 */
export function compareToTarget(
  point: { value: number | null | undefined; comparableKey: string },
  target: { value: number; comparableKey: string },
  unit: ComparableUnit,
): ComparableDelta & { met: boolean | null } {
  const cmp = compareComparableValues(target, point, unit)
  if (!cmp.comparable) return { ...cmp, met: null }
  const smallerIsBetter = unit === 'percent_rank' || unit === 'rank'
  const v = cleanNum(point.value)!
  const met = smallerIsBetter ? v <= target.value : v >= target.value
  return { ...cmp, met }
}

export interface SplitMoverEntry {
  subject: string
  metric: 'grade_percentile' | 'grade_score'
  change: number
  absChange: number
  direction: string
  changeText: string
}

/** 前百分比与等级分变化前三科分榜（与后端 split_top_movers 同口径，持平不写下降）。 */
export function splitTopMovers(
  subjects: ReadonlyArray<{
    subject: string
    percentile_change?: number | null
    grade_score_change?: number | null
  }>,
  topN = 3,
): {
  grade_percentile: SplitMoverEntry[]
  grade_score: SplitMoverEntry[]
} {
  const pct = subjects
    .filter((s): s is { subject: string; percentile_change: number } => cleanNum(s.percentile_change) !== null)
    .sort((a, b) => Math.abs(b.percentile_change) - Math.abs(a.percentile_change) || a.subject.localeCompare(b.subject, 'zh-CN'))
    .slice(0, topN)
    .map((s) => {
      const c = compareComparableValues({ value: 0 }, { value: s.percentile_change }, 'percent_rank')
      return {
        subject: s.subject,
        metric: 'grade_percentile' as const,
        change: s.percentile_change,
        absChange: Math.abs(s.percentile_change),
        direction: c.directionLabel ?? '持平',
        changeText: c.text,
      }
    })

  const grade = subjects
    .filter((s): s is { subject: string; grade_score_change: number } => cleanNum(s.grade_score_change) !== null)
    .sort((a, b) => Math.abs(b.grade_score_change) - Math.abs(a.grade_score_change) || a.subject.localeCompare(b.subject, 'zh-CN'))
    .slice(0, topN)
    .map((s) => {
      const c = compareComparableValues({ value: 0 }, { value: s.grade_score_change }, 'grade_score')
      return {
        subject: s.subject,
        metric: 'grade_score' as const,
        change: s.grade_score_change,
        absChange: Math.abs(s.grade_score_change),
        direction: c.directionLabel ?? '持平',
        changeText: c.text,
      }
    })

  return { grade_percentile: pct, grade_score: grade }
}

/* ------------------------------------------------------------------ */
/* 通用可比序列构建器（缺指标断线 + 换口径断线 + 严禁跨缺口相邻变化）    */
/* ------------------------------------------------------------------ */

export function formatMetricValue(
  value: number | null,
  unit: ComparableUnit,
  extra?: { gradeLabel?: string | null },
): string {
  if (value == null) return '—'
  if (unit === 'percent_rank') return `前 ${formatCleanNumber(value, 2)}%`
  if (unit === 'grade_score') {
    const label = extra?.gradeLabel ?? gradeLabelOf(value)
    return label ? `${formatCleanNumber(value)}（${label}）` : `${formatCleanNumber(value)} 分`
  }
  if (unit === 'rank') return `第 ${Math.round(value)} 名`
  return `${formatCleanNumber(value, 2)} 分`
}

export interface RawSeriesPointInput<TMeta> {
  examKey: string
  examName: string
  examDate: string | null
  dateLabel?: string
  value: number | null
  comparableKey: string
  missingReason?: string | null
  gradeLabel?: string | null
  meta: TMeta
}

export function buildComparableSeries<TMeta>(
  option: ComparableMetricOption,
  scopeKey: string,
  rawPoints: ReadonlyArray<RawSeriesPointInput<TMeta>>,
): ComparableSeries<TMeta> {
  const points: Array<ComparableSeriesPoint<TMeta>> = []
  const breakNotices: ComparableBreakNotice[] = []
  let segmentCount = 0
  let currentSegment = -1

  for (let i = 0; i < rawPoints.length; i += 1) {
    const raw = rawPoints[i]
    const val = cleanNum(raw.value)
    const missingReason = val === null ? (raw.missingReason || `该场缺少${option.label}`) : null
    let breakBefore = false
    let breakReason: string | null = null
    let adjacentDelta: ComparableDelta | null = null

    if (i > 0) {
      const prev = points[i - 1]
      const mismatch = explainComparableMismatch(prev.comparableKey, raw.comparableKey)
      if (mismatch != null) {
        breakBefore = true
        breakReason = mismatch
      } else if (prev.value == null) {
        breakBefore = true
        breakReason = `上一场（${prev.examName}）${prev.missingReason ?? '缺指标'}，不跨缺口计算相邻变化`
      } else if (val == null) {
        breakBefore = true
        breakReason = missingReason
      }

      adjacentDelta = compareComparableValues(
        {
          value: prev.value,
          comparableKey: prev.comparableKey,
          missingReason:
            prev.value == null
              ? `上一场（${prev.examName}）${prev.missingReason ?? '缺指标'}，不跨缺口计算相邻变化`
              : null,
        },
        {
          value: val,
          comparableKey: raw.comparableKey,
          missingReason,
        },
        option.unit,
      )
    }

    let segmentIndex: number | null = null
    if (val === null) {
      breakNotices.push({
        index: i,
        examName: raw.examName,
        kind: 'missing_metric',
        reason: missingReason!,
      })
    } else {
      if (currentSegment < 0 || breakBefore) {
        currentSegment = segmentCount
        segmentCount += 1
        if (breakBefore && breakReason) {
          breakNotices.push({
            index: i,
            examName: raw.examName,
            kind: 'comparable_break',
            reason: breakReason,
          })
        }
      }
      segmentIndex = currentSegment
    }

    points.push({
      examKey: raw.examKey,
      examName: raw.examName,
      examDate: raw.examDate,
      dateLabel: raw.dateLabel ?? (raw.examDate ? raw.examDate.slice(5, 10) : '日期未知'),
      value: val,
      displayValue: formatMetricValue(val, option.unit, { gradeLabel: raw.gradeLabel }),
      comparableKey: raw.comparableKey,
      missingReason,
      segmentIndex,
      breakBefore,
      breakReason,
      adjacentDelta,
      meta: raw.meta,
    })
  }

  const segmentKeys = Array.from({ length: Math.max(1, segmentCount) }, (_, idx) => `seg_${idx}`)
  const chartRows = points.map((p, idx) => {
    const row: Record<string, string | number | null | undefined> = {
      index: idx,
      exam: p.examName,
      examKey: p.examKey,
      date: p.dateLabel,
      value: p.value,
      displayValue: p.displayValue,
      missingReason: p.missingReason,
      breakReason: p.breakReason,
    }
    for (const segKey of segmentKeys) {
      row[segKey] = null
    }
    if (p.segmentIndex != null) {
      row[`seg_${p.segmentIndex}`] = p.value
    }
    return row
  })

  const validCount = points.filter((p) => p.value != null).length
  const latestPoint = points.length > 0 ? points[points.length - 1] : null

  return {
    option,
    scopeKey,
    points,
    chartRows,
    segmentKeys,
    validCount,
    gapCount: points.length - validCount,
    breakNotices,
    latestPoint,
    latestAdjacentDelta: latestPoint?.adjacentDelta ?? null,
  }
}

/* ------------------------------------------------------------------ */
/* 教学学生档案（student/[id]）可比选项与序列构建                       */
/* ------------------------------------------------------------------ */

export interface TeachingArchiveExamInput {
  examKey: string
  examName: string
  examDate: string | null
  academicYearId?: number | null
  grade?: number | null
  subject: string
  score: number | null
  gradeScore: number | null
  gradeLabel?: string | null
  gradePercentile: number | null
  xuejiRank?: number | null
  rank: number | null
  rankDenominator?: number | null
  rankRule?: string | null
  populationKey?: string | null
  applicableClassIds?: number[] | null
  populationLabel?: string | null
  classLabel: string | null
  sourceDomain: string
}

/** 统一构造教学域适用班级集合的可比参照群体键（优先稳定 population_key / 排序后的班级集合）。 */
function resolveTeachingPopulationRef(
  fallbackRef: string,
  input: {
    populationKey?: string | null
    applicableClassIds?: ReadonlyArray<number> | null
    populationLabel?: string | null
    fallbackLabel?: string | null
  },
): string {
  const explicitKey =
    input.populationKey?.trim() ||
    (input.applicableClassIds && input.applicableClassIds.length > 0
      ? `teaching_classes:${[...input.applicableClassIds].sort((a, b) => a - b).join(',')}`
      : null)
  const baseRef = explicitKey ?? fallbackRef
  const label = (input.populationLabel ?? input.fallbackLabel)?.trim()
  return label ? `${baseRef}::pop=${label.replace(/\|/g, '/')}` : baseRef
}

export function buildTeachingStudentMetricOptions(
  points: ReadonlyArray<TeachingArchiveExamInput>,
  ctx: { grade?: number | null; subject?: string | null },
): ComparableMetricOption[] {
  const subject = ctx.subject ?? points[0]?.subject ?? null
  const knownGrades = Array.from(
    new Set(
      [ctx.grade, ...points.map((p) => p.grade)].filter(
        (g): g is number => g === 1 || g === 2 || g === 3,
      ),
    ),
  )
  const grade = knownGrades.length === 1 ? knownGrades[0] : (ctx.grade ?? null)
  const regime = selectionRegimeOf(grade, subject)
  const hasGradeScore = points.some((p) => p.score != null && cleanNum(p.gradeScore) !== null)
  const hasPercentile = points.some((p) => percentileTrendValue({ score: p.score, grade_percentile: p.gradePercentile }) !== null)

  const percentileOpt: ComparableMetricOption = {
    id: 'grade_percentile',
    metric: 'grade_percentile',
    label: '年级前百分比',
    shortLabel: '年级前%',
    unit: 'percent_rank',
    unitLabel: '前%',
    smallerIsBetter: true,
    subject,
    yAxisDomain: [0, 100],
    yAxisReversed: true,
    yAxisTicks: [0, 25, 50, 75, 100],
    description: '来源年级前百分比（0% 在顶部，越小越靠前）；缺指标或缺考处断线，不混用原始分。',
  }
  const gradeScoreOpt: ComparableMetricOption = {
    id: 'grade_score',
    metric: 'grade_score',
    label: '等级分（含等级）',
    shortLabel: '等级分',
    unit: 'grade_score',
    unitLabel: '分',
    smallerIsBetter: false,
    subject,
    yAxisDomain: [40, 70],
    yAxisReversed: false,
    yAxisTicks: [40, 46, 52, 58, 64, 70],
    description: '选科赋分等级与等级分（40–70，E–A+）；缺等级分处留空断线，绝不拿原始分补位、不反推名次。',
  }
  const rawScoreOpt: ComparableMetricOption = {
    id: 'raw_score',
    metric: 'raw_score',
    label: '原始分',
    shortLabel: '原始分',
    unit: 'raw_score',
    unitLabel: '分',
    smallerIsBetter: false,
    subject,
    yAxisDomain: ['auto', 'auto'],
    yAxisReversed: false,
    description: '卷面原始分（另列查看，不与等级分或年级前百分比混在同一序列）。',
  }

  if (regime === 'grade1_all' || regime === 'senior_core' || regime === 'core_subject') {
    return [percentileOpt, rawScoreOpt]
  }
  if (regime === 'senior_elective') {
    return hasPercentile ? [gradeScoreOpt, rawScoreOpt, percentileOpt] : [gradeScoreOpt, rawScoreOpt]
  }
  // 年级未知时依据实际已导入字段排序，保证各指标独立成列
  const options: ComparableMetricOption[] = []
  const preferGrade = hasGradeScore && isElectiveSubject(subject)
  if (preferGrade) {
    options.push(gradeScoreOpt)
    if (hasPercentile) options.push(percentileOpt)
    options.push(rawScoreOpt)
  } else {
    if (hasPercentile || !hasGradeScore) options.push(percentileOpt)
    if (hasGradeScore) options.push(gradeScoreOpt)
    options.push(rawScoreOpt)
  }
  return options
}

export function buildTeachingStudentSeries(
  points: ReadonlyArray<TeachingArchiveExamInput>,
  selectedOption: ComparableMetricOption,
  ctx: {
    academicYearId?: number | null
    grade?: number | null
    subject?: string | null
    referenceGroup: string
    populationLabel: string
  },
): ComparableSeries<TeachingArchiveExamInput> {
  const scopeKey = buildScopePreferenceKey({
    mode: 'teaching',
    surface: 'student-archive',
    academicYearId: ctx.academicYearId,
    grade: ctx.grade,
    subject: ctx.subject ?? points[0]?.subject ?? null,
    referenceGroup: ctx.referenceGroup,
  })

  const rawPoints: Array<RawSeriesPointInput<TeachingArchiveExamInput>> = points.map((p) => {
    const pointGrade = p.grade ?? ctx.grade ?? null
    const pointYear = p.academicYearId ?? ctx.academicYearId ?? null
    const refGroup =
      selectedOption.metric === 'grade_percentile' || selectedOption.metric === 'grade_score'
        ? `school_grade:${pointGrade ?? 'unknown'}`
        : ctx.referenceGroup
    const comparableKey = buildComparableKey({
      academicYearId: pointYear,
      grade: pointGrade,
      subject: p.subject,
      referenceGroup: refGroup,
      metric: selectedOption.metric,
      unit: selectedOption.unit,
    })

    let value: number | null = null
    let missingReason: string | null = null
    const hasRaw = cleanNum(p.score) !== null

    if (!hasRaw) {
      missingReason = '该场缺考（原始分为空）'
    } else if (selectedOption.metric === 'grade_percentile') {
      value = percentileTrendValue({ score: p.score, grade_percentile: p.gradePercentile })
      if (value === null) {
        missingReason = `该场缺年级前百分比（保留原始分 ${formatCleanNumber(p.score!)}），不混用原始分`
      }
    } else if (selectedOption.metric === 'grade_score') {
      value = cleanNum(p.gradeScore)
      if (value === null) {
        missingReason = `该场缺等级分（保留原始分 ${formatCleanNumber(p.score!)}），不混用原始分`
      }
    } else if (selectedOption.metric === 'raw_score') {
      value = cleanNum(p.score)
    }

    return {
      examKey: p.examKey,
      examName: p.examName,
      examDate: p.examDate,
      dateLabel: p.examName,
      value,
      comparableKey,
      missingReason,
      gradeLabel: p.gradeLabel ?? gradeLabelOf(p.gradeScore),
      meta: p,
    }
  })

  return buildComparableSeries(selectedOption, scopeKey, rawPoints)
}

export function buildTeachingStudentRankSeries(
  points: ReadonlyArray<TeachingArchiveExamInput>,
  ctx: {
    academicYearId?: number | null
    grade?: number | null
    subject?: string | null
    referenceGroup: string
    populationLabel: string
  },
): ComparableSeries<{ exam: TeachingArchiveExamInput; rankMeta: RankMeta }> {
  const option: ComparableMetricOption = {
    id: 'scope_rank',
    metric: 'scope_rank',
    label: `${ctx.populationLabel}排名`,
    shortLabel: '范围内名次',
    unit: 'rank',
    unitLabel: '名',
    smallerIsBetter: true,
    subject: ctx.subject ?? points[0]?.subject ?? null,
    yAxisDomain: ['auto', 'auto'],
    yAxisReversed: true,
    description: `按原始分在${ctx.populationLabel}内排序（${TIE_RULE_MIN_RANK}，${NO_GRADE_RANK_INFERENCE_NOTE}）。`,
  }
  const scopeKey = buildScopePreferenceKey({
    mode: 'teaching',
    surface: 'student-archive-rank',
    academicYearId: ctx.academicYearId,
    grade: ctx.grade,
    subject: ctx.subject ?? points[0]?.subject ?? null,
    referenceGroup: ctx.referenceGroup,
  })

  const rawPoints = points.map((p) => {
    const pointGrade = p.grade ?? ctx.grade ?? null
    const pointYear = p.academicYearId ?? ctx.academicYearId ?? null
    const pop = p.populationLabel ?? ctx.populationLabel
    const refGroup = resolveTeachingPopulationRef(ctx.referenceGroup, {
      populationKey: p.populationKey,
      applicableClassIds: p.applicableClassIds,
      populationLabel: p.populationLabel,
      fallbackLabel: ctx.populationLabel,
    })
    const comparableKey = buildComparableKey({
      academicYearId: pointYear,
      grade: pointGrade,
      subject: p.subject,
      referenceGroup: refGroup,
      metric: 'scope_rank',
      unit: 'rank',
    })
    const rankVal = p.score != null ? cleanNum(p.rank) : null
    const rankMeta = buildScopeRankMeta({
      rank: rankVal,
      denominator: p.rankDenominator ?? null,
      populationLabel: pop,
      missingReason: p.score == null ? '该场缺考，无名次' : '该场无范围排名',
    })
    return {
      examKey: p.examKey,
      examName: p.examName,
      examDate: p.examDate,
      dateLabel: p.examName,
      value: rankVal,
      comparableKey,
      missingReason: rankMeta.missingReason,
      meta: { exam: p, rankMeta },
    }
  })

  return buildComparableSeries(option, scopeKey, rawPoints)
}

export interface TeachingReportEndpointSummary {
  label: string
  fromExamName: string
  toExamName: string
  fromText: string
  toText: string
  fromValue: number
  toValue: number
  fromPopulation: string | null
  toPopulation: string | null
  fromDenominator: number | null
  toDenominator: number | null
  fromComparableKey: string
  toComparableKey: string
  delta: ComparableDelta
}

export interface TeachingStudentReportSummaries {
  metricSeries: ComparableSeries<TeachingArchiveExamInput> | null
  rankSeries: ComparableSeries<{ exam: TeachingArchiveExamInput; rankMeta: RankMeta }>
  metricSummary: TeachingReportEndpointSummary | null
  rankSummary: TeachingReportEndpointSummary | null
}

function formatRankWithDenominator(rank: number, denominator: number | null): string {
  const base = `第 ${Math.round(rank)} 名`
  return denominator != null && denominator > 0 ? `${base}（${Math.round(rank)} / ${denominator}）` : base
}

/**
 * 教学学生打印报告（student/[id]/report）与档案（student/[id]）同源汇总：
 * 直接复用 buildTeachingStudentSeries 与 buildTeachingStudentRankSeries 生成的
 * comparableKey 比较首末有效点；群体或年级不一致时保留两边原值与原因，绝不输出进退。
 */
export function buildTeachingStudentReportSummary(
  points: ReadonlyArray<TeachingArchiveExamInput>,
  ctx: {
    academicYearId?: number | null
    grade?: number | null
    subject?: string | null
    referenceGroup: string
    populationLabel: string
  },
): TeachingStudentReportSummaries {
  const subjectName = ctx.subject ?? points[0]?.subject ?? null
  const knownGrades = Array.from(
    new Set(
      points
        .map((p) => p.grade)
        .filter((g): g is number => g === 1 || g === 2 || g === 3),
    ),
  )
  const resolvedGrade =
    ctx.grade === 1 || ctx.grade === 2 || ctx.grade === 3
      ? ctx.grade
      : knownGrades.length === 1
        ? knownGrades[0]
        : null

  const options = buildTeachingStudentMetricOptions(points, {
    grade: resolvedGrade,
    subject: subjectName,
  })
  const defaultOpt = options[0] ?? null
  const metricSeries = defaultOpt
    ? buildTeachingStudentSeries(points, defaultOpt, {
        academicYearId: ctx.academicYearId ?? null,
        grade: resolvedGrade,
        subject: subjectName,
        referenceGroup: ctx.referenceGroup,
        populationLabel: ctx.populationLabel,
      })
    : null

  let metricSummary: TeachingReportEndpointSummary | null = null
  if (metricSeries) {
    const validMetricPoints = metricSeries.points.filter((pt) => pt.value != null)
    if (validMetricPoints.length >= 2) {
      const firstPt = validMetricPoints[0]
      const lastPt = validMetricPoints[validMetricPoints.length - 1]
      const delta = compareComparableValues(
        { value: firstPt.value, comparableKey: firstPt.comparableKey },
        { value: lastPt.value, comparableKey: lastPt.comparableKey },
        metricSeries.option.unit,
      )
      metricSummary = {
        label: metricSeries.option.label,
        fromExamName: firstPt.examName,
        toExamName: lastPt.examName,
        fromText: firstPt.displayValue,
        toText: lastPt.displayValue,
        fromValue: firstPt.value!,
        toValue: lastPt.value!,
        fromPopulation: firstPt.meta.populationLabel ?? null,
        toPopulation: lastPt.meta.populationLabel ?? null,
        fromDenominator: firstPt.meta.rankDenominator ?? null,
        toDenominator: lastPt.meta.rankDenominator ?? null,
        fromComparableKey: firstPt.comparableKey,
        toComparableKey: lastPt.comparableKey,
        delta,
      }
    }
  }

  const rankSeries = buildTeachingStudentRankSeries(points, {
    academicYearId: ctx.academicYearId ?? null,
    grade: resolvedGrade,
    subject: subjectName,
    referenceGroup: ctx.referenceGroup,
    populationLabel: ctx.populationLabel,
  })

  let rankSummary: TeachingReportEndpointSummary | null = null
  const validRankPoints = rankSeries.points.filter((pt) => pt.value != null)
  if (validRankPoints.length >= 2) {
    const firstRank = validRankPoints[0]
    const lastRank = validRankPoints[validRankPoints.length - 1]
    const delta = compareComparableValues(
      { value: firstRank.value, comparableKey: firstRank.comparableKey },
      { value: lastRank.value, comparableKey: lastRank.comparableKey },
      'rank',
    )
    rankSummary = {
      label: rankSeries.option.label,
      fromExamName: firstRank.examName,
      toExamName: lastRank.examName,
      fromText: formatRankWithDenominator(firstRank.value!, firstRank.meta.rankMeta.denominator),
      toText: formatRankWithDenominator(lastRank.value!, lastRank.meta.rankMeta.denominator),
      fromValue: firstRank.value!,
      toValue: lastRank.value!,
      fromPopulation: firstRank.meta.rankMeta.populationLabel ?? null,
      toPopulation: lastRank.meta.rankMeta.populationLabel ?? null,
      fromDenominator: firstRank.meta.rankMeta.denominator ?? null,
      toDenominator: lastRank.meta.rankMeta.denominator ?? null,
      fromComparableKey: firstRank.comparableKey,
      toComparableKey: lastRank.comparableKey,
      delta,
    }
  }

  return { metricSeries, rankSeries, metricSummary, rankSummary }
}

/* ------------------------------------------------------------------ */
/* 首页看板（WorkspaceDataDashboard）可比选项与序列构建                 */
/* ------------------------------------------------------------------ */

export interface HomeroomDashboardPointMeta {
  exam: ExamSummary
  stats: HomeroomStatsResponse | null
  validCount: number
  rankMin: number | null
  rankMax: number | null
  rankCount: number
  rankRule: string | null
  availableTotalTypes: string[]
  availableSubjects: string[]
}

export interface TeachingDashboardPointMeta {
  exam: ExamSummary
  stats: TeachingStatsResponse | null
  validCount: number
  missingCount: number
  rankMin: number | null
  rankMax: number | null
  rankDenominator: number
  rankRule: string | null
  populationLabel: string | null
}

function examKeyOfSummary(exam: ExamSummary): string {
  return stableExamKey(exam)
}

function shortExamDate(date: string | null): string {
  return date ? date.slice(5, 10) : '日期未知'
}

export function buildHomeroomDashboardOptions(
  historyStats: ReadonlyArray<HomeroomStatsResponse | null>,
): { options: ComparableMetricOption[]; defaultOptionId: string | null } {
  const totalOrder: string[] = []
  const subjectOrder: string[] = []
  const rankCapableTotals = new Set<string>()

  // 最新一场优先定序，再补齐其余历史场次，保证全部总分种类各自独立成项
  const orderedStats = [...historyStats].reverse()
  for (const stats of orderedStats) {
    if (!stats) continue
    for (const t of stats.totals ?? []) {
      if (!totalOrder.includes(t.total_type)) totalOrder.push(t.total_type)
      if (t.rank_min != null || !RANKLESS_TOTAL_TYPES.has(t.total_type)) {
        if (t.rank_min != null) rankCapableTotals.add(t.total_type)
      }
    }
    for (const s of stats.subjects ?? []) {
      if (!subjectOrder.includes(s.subject)) subjectOrder.push(s.subject)
    }
  }

  const options: ComparableMetricOption[] = []
  for (const totalType of totalOrder) {
    const display = totalTypeDisplayLabel(totalType)
    options.push({
      id: `total:${totalType}`,
      metric: 'total_avg',
      label: `${display}均分`,
      shortLabel: display,
      unit: 'total_avg',
      unitLabel: '分',
      smallerIsBetter: false,
      totalType,
      yAxisDomain: ['auto', 'auto'],
      yAxisReversed: false,
      description: RANKLESS_TOTAL_TYPES.has(totalType)
        ? `${display}口径（选科等级分之和，无年级排名，绝不与主三门/单科混连）`
        : `${display}口径（仅统计含该总分口径的场次，缺该口径场次断线）`,
    })
  }
  for (const subject of subjectOrder) {
    options.push({
      id: `subject:${subject}`,
      metric: 'subject_avg',
      label: `单科 · ${subject}原始分均分`,
      shortLabel: `${subject}均分`,
      unit: 'raw_score',
      unitLabel: '分',
      smallerIsBetter: false,
      subject,
      yAxisDomain: ['auto', 'auto'],
      yAxisReversed: false,
      description: `单科 ${subject} 原始分均分（与总分口径严格分开，不跨口径连线）`,
    })
  }

  // 默认首选最新一场第一个有名次的总分口径（如主三门/3+3，避免落到无排名的 +3）
  const latest = historyStats.length > 0 ? historyStats[historyStats.length - 1] : null
  const latestTotals = latest?.totals ?? []
  const defaultTotal =
    latestTotals.find((t) => t.rank_min != null) ??
    latestTotals.find((t) => !RANKLESS_TOTAL_TYPES.has(t.total_type)) ??
    latestTotals[0] ??
    null
  let defaultOptionId: string | null = null
  if (defaultTotal) {
    defaultOptionId = `total:${defaultTotal.total_type}`
  } else {
    const anyRankedTotal = totalOrder.find((tt) => rankCapableTotals.has(tt))
    defaultOptionId = anyRankedTotal
      ? `total:${anyRankedTotal}`
      : (options[0]?.id ?? null)
  }

  return { options, defaultOptionId }
}

export function buildHomeroomDashboardSeries(
  exams: ReadonlyArray<ExamSummary>,
  historyStats: ReadonlyArray<HomeroomStatsResponse | null>,
  selectedOption: ComparableMetricOption,
  ctx: { academicYearId?: number | null; classId?: number | null; grade?: number | null },
): ComparableSeries<HomeroomDashboardPointMeta> {
  const refGroup = `admin_class:${ctx.classId ?? 'bound'}`
  const scopeKey = buildScopePreferenceKey({
    mode: 'homeroom',
    surface: 'dashboard-trend',
    academicYearId: ctx.academicYearId,
    grade: ctx.grade,
    subject: selectedOption.subject,
    selectionRegime: selectedOption.totalType ? `total:${selectedOption.totalType}` : undefined,
    referenceGroup: refGroup,
  })

  const rawPoints: Array<RawSeriesPointInput<HomeroomDashboardPointMeta>> = exams.map((exam, index) => {
    const stats = historyStats[index] ?? null
    const examYear = stats?.metadata?.scope?.academic_year_id ?? ctx.academicYearId ?? null
    const examClass = stats?.metadata?.scope?.class_id ?? ctx.classId ?? null
    const examGrade = stats?.grade ?? ctx.grade ?? null
    const pointRef = `admin_class:${examClass ?? 'bound'}`

    const comparableKey = buildComparableKey({
      academicYearId: examYear,
      grade: examGrade,
      subject: selectedOption.subject ?? null,
      totalType: selectedOption.totalType ?? null,
      referenceGroup: pointRef,
      metric: selectedOption.metric,
      unit: selectedOption.unit,
    })

    const availableTotalTypes = (stats?.totals ?? []).map((t) => t.total_type)
    const availableSubjects = (stats?.subjects ?? []).map((s) => s.subject)

    let value: number | null = null
    let missingReason: string | null = null
    let validCount = 0
    let rankMin: number | null = null
    let rankMax: number | null = null
    let rankCount = 0
    let rankRule: string | null = null

    if (!stats) {
      missingReason = '该场统计加载失败或暂无数据'
    } else if (selectedOption.totalType != null) {
      const hit = (stats.totals ?? []).find((t) => t.total_type === selectedOption.totalType)
      if (!hit || cleanNum(hit.avg) === null) {
        if (availableTotalTypes.length > 0) {
          missingReason = `本场缺少「${selectedOption.totalType}」总分（仅有 ${availableTotalTypes.join('、')}），不跨口径连线`
        } else if (availableSubjects.length > 0) {
          missingReason = `本场缺少「${selectedOption.totalType}」总分（仅有单科成绩），不混入单科均分`
        } else {
          missingReason = `本场无「${selectedOption.totalType}」总分数据`
        }
      } else {
        value = cleanNum(hit.avg)
        validCount = hit.valid_count
        rankMin = hit.rank_min ?? null
        rankMax = hit.rank_max ?? null
        rankCount = hit.rank_count ?? 0
        rankRule =
          hit.rank_rule ??
          (RANKLESS_TOTAL_TYPES.has(hit.total_type) && rankMin == null
            ? '+3总分为选科等级分之和，无年级排名（不从等级分反推名次）'
            : '学籍=1优先学籍排名（缺时回退年级排名）；学籍非1只取年级排名')
      }
    } else if (selectedOption.subject != null) {
      const hit = (stats.subjects ?? []).find((s) => s.subject === selectedOption.subject)
      if (!hit || cleanNum(hit.avg) === null) {
        missingReason = `本场缺少「${selectedOption.subject}」有效原始分`
      } else {
        value = cleanNum(hit.avg)
        validCount = hit.valid_count
        rankRule = '单科原始分均分不含总分年级名次'
      }
    }

    return {
      examKey: examKeyOfSummary(exam),
      examName: exam.exam_name,
      examDate: exam.exam_date,
      dateLabel: shortExamDate(exam.exam_date),
      value,
      comparableKey,
      missingReason,
      meta: {
        exam,
        stats,
        validCount,
        rankMin,
        rankMax,
        rankCount,
        rankRule,
        availableTotalTypes,
        availableSubjects,
      },
    }
  })

  return buildComparableSeries(selectedOption, scopeKey, rawPoints)
}

export function buildTeachingDashboardOptions(
  historyStats: ReadonlyArray<TeachingStatsResponse | null>,
): { options: ComparableMetricOption[]; defaultOptionId: string | null } {
  const nonNull = historyStats.filter((s): s is TeachingStatsResponse => s != null)
  const subject = nonNull[nonNull.length - 1]?.subject ?? nonNull[0]?.subject ?? '任教学科'
  const grades = Array.from(
    new Set(nonNull.map((s) => s.grade).filter((g): g is number => g === 1 || g === 2 || g === 3)),
  )
  const grade = grades.length === 1 ? grades[0] : null
  const regime = selectionRegimeOf(grade, subject)
  const hasGradeAvg = nonNull.some((s) => cleanNum(s.grade_score_avg) !== null)
  const hasPctAvg = nonNull.some((s) => cleanNum(s.percentile_avg) !== null)

  const gradeOpt: ComparableMetricOption = {
    id: 'subject_grade_avg',
    metric: 'subject_grade_avg',
    label: `${subject}等级分均分`,
    shortLabel: '等级分均分',
    unit: 'grade_score',
    unitLabel: '分',
    smallerIsBetter: false,
    subject,
    yAxisDomain: [40, 70],
    yAxisReversed: false,
    yAxisTicks: [40, 46, 52, 58, 64, 70],
    description: '选科等级分均分（40–70）；缺等级分的场次断线留空，不混用原始分。',
  }
  const rawOpt: ComparableMetricOption = {
    id: 'subject_avg',
    metric: 'subject_avg',
    label: `${subject}原始分均分`,
    shortLabel: '原始分均分',
    unit: 'raw_score',
    unitLabel: '分',
    smallerIsBetter: false,
    subject,
    yAxisDomain: ['auto', 'auto'],
    yAxisReversed: false,
    description: '卷面原始分均分（另列查看，不与等级分或年级前百分比混连）。',
  }
  const pctOpt: ComparableMetricOption = {
    id: 'subject_percentile_avg',
    metric: 'subject_percentile_avg',
    label: `${subject}年级前%均值`,
    shortLabel: '年级前%均值',
    unit: 'percent_rank',
    unitLabel: '前%',
    smallerIsBetter: true,
    subject,
    yAxisDomain: [0, 100],
    yAxisReversed: true,
    yAxisTicks: [0, 25, 50, 75, 100],
    description: '班内有效学生年级前%均值（0% 在顶部，越小越靠前）；未导入前%的场次断线。',
  }

  if (regime === 'senior_elective') {
    const options = hasPctAvg ? [gradeOpt, rawOpt, pctOpt] : [gradeOpt, rawOpt]
    return { options, defaultOptionId: hasGradeAvg ? gradeOpt.id : rawOpt.id }
  }
  if (regime === 'grade1_all' || regime === 'senior_core' || regime === 'core_subject') {
    const options = hasPctAvg ? [pctOpt, rawOpt] : [rawOpt, pctOpt]
    return { options, defaultOptionId: hasPctAvg ? pctOpt.id : rawOpt.id }
  }

  const options: ComparableMetricOption[] = []
  if (hasGradeAvg) options.push(gradeOpt)
  if (hasPctAvg) options.push(pctOpt)
  options.push(rawOpt)
  const defaultOptionId =
    hasGradeAvg && isElectiveSubject(subject)
      ? gradeOpt.id
      : hasPctAvg
        ? pctOpt.id
        : rawOpt.id
  return { options, defaultOptionId }
}

export function buildTeachingDashboardSeries(
  exams: ReadonlyArray<ExamSummary>,
  historyStats: ReadonlyArray<TeachingStatsResponse | null>,
  selectedOption: ComparableMetricOption,
  ctx: {
    academicYearId?: number | null
    teachingClassId?: number | 'all' | null
    subject?: string | null
    grade?: number | null
  },
): ComparableSeries<TeachingDashboardPointMeta> {
  const refGroup =
    typeof ctx.teachingClassId === 'number'
      ? `teaching_class:${ctx.teachingClassId}`
      : 'teaching_class:all'
  const scopeKey = buildScopePreferenceKey({
    mode: 'teaching',
    surface: 'dashboard-trend',
    academicYearId: ctx.academicYearId,
    grade: ctx.grade,
    subject: ctx.subject ?? selectedOption.subject,
    referenceGroup: refGroup,
  })

  const rawPoints: Array<RawSeriesPointInput<TeachingDashboardPointMeta>> = exams.map((exam, index) => {
    const stats = historyStats[index] ?? null
    const examYear = stats?.metadata?.scope?.academic_year_id ?? ctx.academicYearId ?? null
    const examClass = stats?.metadata?.scope?.teaching_class_id
    const fallbackRef = examClass != null ? `teaching_class:${examClass}` : refGroup
    const pointRef = resolveTeachingPopulationRef(fallbackRef, {
      populationKey: stats?.population_key,
      applicableClassIds: stats?.applicable_class_ids,
      populationLabel: stats?.population_label,
    })
    const examGrade = stats?.grade ?? ctx.grade ?? null
    const subject = stats?.subject ?? ctx.subject ?? selectedOption.subject ?? null

    const comparableKey = buildComparableKey({
      academicYearId: examYear,
      grade: examGrade,
      subject,
      referenceGroup: pointRef,
      metric: selectedOption.metric,
      unit: selectedOption.unit,
    })

    let value: number | null = null
    let missingReason: string | null = null
    let validCount = 0

    if (!stats) {
      missingReason = '该场统计加载失败或暂无数据'
    } else if (selectedOption.metric === 'subject_grade_avg') {
      value = cleanNum(stats.grade_score_avg)
      validCount = stats.grade_score_valid_count ?? 0
      if (value === null) {
        missingReason =
          stats.avg != null
            ? `本场缺少等级分（保留原始分均分 ${formatCleanNumber(stats.avg, 2)}），不混入原始分`
            : '本场缺少有效等级分'
      }
    } else if (selectedOption.metric === 'subject_percentile_avg') {
      value = cleanNum(stats.percentile_avg)
      validCount = stats.percentile_valid_count ?? 0
      if (value === null) {
        missingReason =
          stats.avg != null
            ? `本场缺少年级前%（保留原始分均分 ${formatCleanNumber(stats.avg, 2)}），不混入原始分`
            : '本场缺少年级前%'
      }
    } else {
      value = cleanNum(stats.avg)
      validCount = stats.valid_count ?? 0
      if (value === null) missingReason = '本场缺少有效原始分'
    }

    return {
      examKey: examKeyOfSummary(exam),
      examName: exam.exam_name,
      examDate: exam.exam_date,
      dateLabel: shortExamDate(exam.exam_date),
      value,
      comparableKey,
      missingReason,
      meta: {
        exam,
        stats,
        validCount,
        missingCount: stats?.missing_count ?? 0,
        rankMin: stats?.rank_min ?? null,
        rankMax: stats?.rank_max ?? null,
        rankDenominator: stats?.rank_denominator ?? stats?.valid_count ?? 0,
        rankRule:
          stats?.rank_rule ??
          `按原始分计算范围内名次，${TIE_RULE_MIN_RANK}，${NO_GRADE_RANK_INFERENCE_NOTE}`,
        populationLabel: stats?.population_label ?? null,
      },
    }
  })

  return buildComparableSeries(selectedOption, scopeKey, rawPoints)
}

/**
 * 班主任首页「年级名次范围」卡片副文案：
 * `rank_count` 仅统计本班有名次人数，绝不冒充年级/学籍排名分母，且缺失时不回退 `valid_count`。
 */
export function formatHomeroomRankRangeNote(
  activeMetricOption: Pick<ComparableMetricOption, 'subject' | 'totalType'> | null | undefined,
  homeroomTotal:
    | {
        total_type: string
        rank_min?: number | null
        rank_max?: number | null
        rank_count?: number | null
        rank_rule?: string | null
      }
    | null
    | undefined,
): string {
  if (activeMetricOption?.subject != null) {
    return '单科原始分均分不含总分年级名次'
  }
  if (
    activeMetricOption?.totalType &&
    RANKLESS_TOTAL_TYPES.has(activeMetricOption.totalType) &&
    homeroomTotal?.rank_min == null
  ) {
    return `+3 无年级排名（${NO_GRADE_RANK_INFERENCE_NOTE}）`
  }
  if (homeroomTotal?.rank_min != null && homeroomTotal?.rank_max != null) {
    const rankedCount =
      typeof homeroomTotal.rank_count === 'number' && homeroomTotal.rank_count > 0
        ? homeroomTotal.rank_count
        : null
    const countPrefix = rankedCount != null ? `本班有名次 ${rankedCount} 人 · ` : ''
    return `口径：${homeroomTotal.total_type}（${countPrefix}学籍=1取学籍排名/缺回退年级排名，非1仅年级排名；${NO_GRADE_RANK_INFERENCE_NOTE}）`
  }
  return homeroomTotal?.rank_rule ?? '最近一次考试无可用校名次'
}
