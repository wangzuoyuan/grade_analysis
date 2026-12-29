import type { GoalMetric } from './api-v1'
import { isElectiveSubject } from './comparable-series'

type GoalFields = {
  metric: GoalMetric
  line_value: string
  band_width: string
  subject: string
  grade: string
}

export function allowsGradeScore(form: GoalFields, teachingSubject?: string | null) {
  return form.grade !== '1' && isElectiveSubject(teachingSubject?.trim() || form.subject.trim())
}

// 线值与临界带都带单位，切换指标时不能沿用旧数值。
export function goalMetricFields<T extends GoalFields>(
  form: T, teachingSubject?: string | null, requested: GoalMetric = form.metric,
) {
  const metric = requested === 'grade_score' && !allowsGradeScore(form, teachingSubject)
    ? 'percent_rank' : requested
  return metric === form.metric ? form : { ...form, metric, line_value: '', band_width: '' }
}

export function thresholdError(form: GoalFields, teachingSubject?: string | null) {
  if (form.metric === 'grade_score' && !allowsGradeScore(form, teachingSubject)) {
    return '当前科目或年级不支持等级分，请重新选择指标并填写线值'
  }
  if (!form.line_value.trim()) return '请填写目标线值'
  const value = Number(form.line_value)
  if (!Number.isFinite(value) || value < 0) return '线值须为非负数字'
  if (form.metric === 'percent_rank' && value > 100) return '前百分比线值须在 0–100 之间'
  return null
}
