/**
 * A1 成绩有效性展示与明细 CSV 导出工具（班主任与教学工作台共用）。
 *
 * 计量红线：
 * - 真实 0 分（score === 0）为有效值，原样导出为 "0"；
 * - 缺考（score == null）或无效负分（score < 0）一律导出空单元格 ""，绝不转 0；
 * - 防御性屏蔽缺考/无效行上可能残留的百分位、等级分或排名。
 */

import type {
  HomeroomStudentRow,
  ScoreCoverage,
  TeachingStudentRow,
} from './api-v1'
import { studentSubjectGroups, supportsGradeScore } from './homeroom-score-sort'
import { displayStudentId } from './student-id'

const RANK_CAPABLE_TOTALS = new Set<string>(['主三门', '3+3', '五门', '九门'])

function isValidScore(value: number | null | undefined): value is number {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0
}

function formatCsvNumber(value: number | null | undefined): string {
  if (typeof value !== 'number' || !Number.isFinite(value)) return ''
  return String(value)
}

function formatCsvPercentile(value: number | null | undefined): string {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < 0 || value > 1) return ''
  return `${String(Math.round(value * 10000) / 100)}%`
}

function csvCell(value: string | number | null | undefined): string {
  const text = value == null ? '' : String(value)
  return `"${text.replaceAll('"', '""')}"`
}

function serializeCsv(header: string[], rows: Array<Array<string | number | null | undefined>>): string {
  return [header, ...rows].map((row) => row.map(csvCell).join(',')).join('\n')
}

/** 将后端 ScoreCoverage 格式化为单行紧凑口径摘要；无覆盖数据时返回 null。
 *
 * - 单场整场按人汇总（scope_kind="exam"）：使用「人」，区分全场缺考与部分缺考/部分缺项；
 * - 单场单指标（scope_kind="metric"）：使用「人」，指明所选科目/总分口径；
 * - 多场累计（scope_kind="multi_exam" 或 unit="人次"）：使用「人次」并可附去重实考人数。 */
export function formatCoverageLine(coverage: ScoreCoverage | null | undefined): string | null {
  if (!coverage) return null
  const isMultiExam = coverage.scope_kind === 'multi_exam' || coverage.unit === '人次'
  const isWholeExam = coverage.scope_kind === 'exam'
  const unit = isMultiExam ? '人次' : (coverage.unit || '人')
  const parts: string[] = []

  if (coverage.expected_status === 'needs_check' || coverage.expected_count == null) {
    parts.push('应考待核对')
  } else {
    parts.push(`应考 ${String(coverage.expected_count)} ${unit}`)
  }

  const zeroPart = coverage.real_zero_count > 0 ? `（含 0 分 ${String(coverage.real_zero_count)} ${unit}）` : ''
  parts.push(`实考 ${String(coverage.actual_count)} ${unit}${zeroPart}`)

  if (isWholeExam) {
    parts.push(`全场缺考 ${String(coverage.absent_count)} ${unit}`)
    if ((coverage.partial_absent_count ?? 0) > 0) {
      parts.push(`部分缺考 ${String(coverage.partial_absent_count)} ${unit}`)
    }
    if ((coverage.partial_unimported_count ?? 0) > 0) {
      parts.push(`部分缺项/未导入 ${String(coverage.partial_unimported_count)} ${unit}`)
    }
  } else {
    parts.push(`缺考 ${String(coverage.absent_count)} ${unit}`)
  }

  if (coverage.not_selected_count > 0) parts.push(`已确认未选 ${String(coverage.not_selected_count)} ${unit}`)
  if (coverage.unimported_count > 0) parts.push(`未导入 ${String(coverage.unimported_count)} ${unit}`)
  if (coverage.stats_excluded_count > 0) parts.push(`统计豁免 ${String(coverage.stats_excluded_count)} ${unit}`)
  if (coverage.invalid_score_count > 0) parts.push(`无效原始分 ${String(coverage.invalid_score_count)} ${unit}`)
  if (coverage.metric_missing_count > 0) parts.push(`指标缺失 ${String(coverage.metric_missing_count)} ${unit}`)
  if (coverage.masked_residual_count > 0) parts.push(`已屏蔽残留指标 ${String(coverage.masked_residual_count)} 条`)
  if (isMultiExam && coverage.distinct_actual_count != null) {
    parts.push(`去重实考 ${String(coverage.distinct_actual_count)} 人`)
  }
  if (coverage.other_grade_excluded_count > 0 && coverage.taught_total_count != null) {
    parts.push(`任教 ${String(coverage.taught_total_count)} 人（已排除其他年级 ${String(coverage.other_grade_excluded_count)} 人）`)
  }

  let prefix = ''
  if (isMultiExam) {
    prefix = coverage.scope_label ? `多场累计（${coverage.scope_label} · 按人次）：` : '多场累计（按人次）：'
  } else if (isWholeExam) {
    prefix = `${coverage.scope_label || '整场（按人汇总）'}：`
  } else if (coverage.scope_label) {
    prefix = `${coverage.scope_label}：`
  }
  const summary = `${prefix}${parts.join(' · ')}`
  return coverage.expected_note ? `${summary}（${coverage.expected_note}）` : summary
}

/** 构造班主任学生成绩明细 CSV（不含 BOM；下载时由调用方加 \uFEFF）。 */
export function buildHomeroomStudentsCsv(
  students: HomeroomStudentRow[],
  subjectCols: string[],
  totalCols: string[],
  grade?: number | null,
): string {
  const groups = studentSubjectGroups(subjectCols, students, grade)
  const rankTotals = totalCols.filter((tt) => RANK_CAPABLE_TOTALS.has(tt))
  const plainTotals = totalCols.filter((tt) => !RANK_CAPABLE_TOTALS.has(tt))

  const header: string[] = ['学号', '班级', '学籍', '姓名']
  for (const g of groups) {
    if (g.paired) header.push(`${g.subject}原始分`, `${g.subject}等级分`)
    else header.push(`${g.subject}分数`, `${g.subject}百分位`)
  }
  for (const tt of plainTotals) header.push(`${tt}总分`)
  for (const tt of rankTotals) header.push(`${tt}总分`, `${tt}百分位`, `${tt}名次`)

  const rows = students.map((s) => {
    const cells: Array<string | number | null> = [
      displayStudentId(s.alias) || '',
      s.class_num != null ? String(s.class_num).padStart(2, '0') : '',
      s.xueji != null ? String(s.xueji) : '',
      s.name ?? '',
    ]
    for (const g of groups) {
      const raw = s.scores?.[g.subject]
      const valid = isValidScore(raw)
      if (g.paired) {
        cells.push(
          valid ? formatCsvNumber(raw) : '',
          valid ? formatCsvNumber(s.grade_scores?.[g.subject]) : '',
        )
      } else {
        cells.push(
          valid ? formatCsvNumber(raw) : '',
          valid ? formatCsvPercentile(s.percentiles?.[g.subject]) : '',
        )
      }
    }
    for (const tt of plainTotals) {
      const total = s.totals?.[tt]
      cells.push(isValidScore(total) ? formatCsvNumber(total) : '')
    }
    for (const tt of rankTotals) {
      const total = s.totals?.[tt]
      const valid = isValidScore(total)
      cells.push(
        valid ? formatCsvNumber(total) : '',
        valid ? formatCsvPercentile(s.percentiles?.[tt]) : '',
        valid && typeof s.ranks?.[tt] === 'number' && s.ranks[tt] > 0 ? String(s.ranks[tt]) : '',
      )
    }
    return cells
  })
  return serializeCsv(header, rows)
}

/** 构造教学学生成绩明细 CSV（不含 BOM；下载时由调用方加 \uFEFF）。 */
export function buildTeachingStudentsCsv(
  students: TeachingStudentRow[],
  subject: string,
  grade?: number | null,
): string {
  const showGradeScore = supportsGradeScore(subject, grade,
    grade == null && students.some((s) => s.grade_score != null))
  const showXuejiRank = grade === 1 || students.some((s) => s.xueji_rank != null)

  const header: string[] = ['姓名', '教学班', `${subject}原始分`]
  if (showGradeScore) header.push('等级分', '等级')
  if (showXuejiRank) header.push('学籍排名')
  header.push('年级前%', '当前范围名次', '出考状态')

  const rows = students.map((s) => {
    const valid = isValidScore(s.score)
    const cells: Array<string | number | null> = [
      s.name ?? '',
      s.class_label ?? '',
      valid ? formatCsvNumber(s.score) : '',
    ]
    if (showGradeScore) {
      cells.push(
        valid ? formatCsvNumber(s.grade_score) : '',
        valid ? (s.grade_label ?? '') : '',
      )
    }
    if (showXuejiRank) {
      cells.push(valid && typeof s.xueji_rank === 'number' && s.xueji_rank > 0 ? String(s.xueji_rank) : '')
    }
    cells.push(
      valid ? formatCsvPercentile(s.grade_percentile) : '',
      valid && typeof s.rank === 'number' && s.rank > 0 ? String(s.rank) : '',
      valid ? '实考' : '缺考',
    )
    return cells
  })
  return serializeCsv(header, rows)
}
