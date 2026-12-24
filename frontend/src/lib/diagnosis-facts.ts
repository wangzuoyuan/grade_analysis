/**
 * 诊断事实展示层辅助（A5 / #7）。
 *
 * B2 事实引擎（GET /{域}/diagnosis/types、诊断报告 learning_state、行动摘要
 * class_types）的唯一判定输出是可并列的事实列表 ``facts``：位置、变化、
 * 跨度、相对弱科、作业五类事实按学生、事件、指标、窗口、来源去重后并列输出，
 * 不再强制唯一主类型，也不再把多条事实升级成「综合风险型」。
 *
 * 本模块只做展示映射（徽章色调、并列标签、阈值中文名、规则版本说明），
 * 不改动、不复算任何判定；机器码（code/kind/direction）来自后端契约，
 * 未知码走中性兜底并如实透出，绝不吞掉信息。
 */

export type DiagnosisFactTone = 'default' | 'secondary' | 'destructive' | 'success' | 'warning'

/** 单条可查证事实（契约 §3 facts[] 逐字段）。 */
export interface DiagnosisFact {
  /** 事实码（稳定键，如 sustained_decline / homework_missing_30d） */
  code: string
  /** 事实类别：position / change / span / relative / homework */
  kind: string
  label: string
  /** 事实句：引用具体 B1 输出值（名次、场次、百分点、阈值） */
  detail: string
  /** 变化事实的方向单列：进步 / 退步；其余事实为 null */
  direction: string | null
  metric: string
  event: string | null
  window: string
  source: string
  rules_version: string
  evidence: Record<string, unknown>
  thresholds: Record<string, unknown>
  /** 该事实对应的历史类型名（旧筛选兼容口径） */
  legacy_types: string[]
  /** 去重键（学生、事件、指标、窗口、事实来源） */
  key: string
}

/** 事实徽章色调（仅展示映射）：下降/薄弱/作业用暖色，进步用绿色，其余中性。 */
export function diagnosisFactTone(
  fact: Pick<DiagnosisFact, 'code' | 'kind' | 'direction'>,
): DiagnosisFactTone {
  switch (fact.kind) {
    case 'change':
      if (fact.direction === '退步') return fact.code === 'sustained_decline' ? 'destructive' : 'warning'
      return 'success'
    case 'position':
      if (fact.code === 'position_weak') return 'destructive'
      return fact.code === 'position_critical' ? 'warning' : 'default'
    case 'span':
      return fact.code === 'volatile' ? 'warning' : 'secondary'
    case 'relative':
    case 'homework':
      return 'warning'
    default:
      return 'secondary'
  }
}

/** 事实徽章文案：相对弱科带上学科名（同一生可有多科并列，徽章须可区分）。 */
export function diagnosisFactLabel(fact: Pick<DiagnosisFact, 'kind' | 'label' | 'evidence'>): string {
  const subject = fact.evidence?.subject
  return fact.kind === 'relative' && typeof subject === 'string' ? `${fact.label}·${subject}` : fact.label
}

/** 是否需留意的事实（分布条配色：下降/作业/薄弱/临界/偏弱/波动用暖色）。 */
export function diagnosisFactNeedsAttention(
  fact: Pick<DiagnosisFact, 'code' | 'kind' | 'direction'>,
): boolean {
  if (fact.kind === 'change') return fact.direction === '退步'
  return diagnosisFactTone(fact) === 'warning' || diagnosisFactTone(fact) === 'destructive'
}

/** 事实来源/窗口/指标的说明（title 提示，可查证）。 */
export function diagnosisFactSourceNote(fact: DiagnosisFact): string {
  return `来源 ${fact.source} · 窗口 ${fact.window} · 指标 ${fact.metric} · 规则 ${fact.rules_version}`
}

/** 阈值键 → 中文名（码表以后端 thresholds 快照为准，仅展示层翻译）。 */
export const DIAGNOSIS_THRESHOLD_LABELS: Record<string, string> = {
  trend_direction_rank_change: '进退步方向阈值',
  trend_streak_rank_change: '连续进退步每次至少',
  trend_direction_recent_n: '方向判定回看的相邻比较',
  evidence_window_n: '趋势/稳定性窗口',
  stability_window_n: '稳定性窗口',
  stability_min_points: '稳定性最少点数',
  stability_stable_max_range: '「稳定」百分位跨度不超过',
  stability_high_volatile_above: '「高波动」百分位跨度超过',
  volatility_min_reversals: '判「波动」所需方向反转',
  volatility_min_swing_pct: '反转的每一段至少',
  imbalance_min_consecutive: '相对偏弱需连续',
  homework_risk_30d: '作业缺交近 30 天至少',
  homework_risk_streak_days: '连续缺交至少',
}

/** 以百分点计的阈值键（后端存 0–1 小数，展示时 ×100）。 */
const PERCENT_POINT_KEYS = new Set([
  'stability_stable_max_range',
  'stability_high_volatile_above',
  'volatility_min_swing_pct',
])

/** 阈值键的单位后缀。 */
const THRESHOLD_UNITS: Record<string, string> = {
  trend_direction_rank_change: '名',
  trend_streak_rank_change: '名',
  trend_direction_recent_n: '次',
  evidence_window_n: '个有效点',
  stability_window_n: '场',
  stability_min_points: '个点',
  volatility_min_reversals: '次',
  imbalance_min_consecutive: '场',
  homework_risk_30d: '次',
  homework_risk_streak_days: '天',
}

/** 段位阈值（band 子对象）键 → 中文名。 */
const BAND_LABELS: Record<string, string> = {
  high_score_max: '高分段前',
  critical_min: '临界段起点',
  critical_max: '临界段终点',
  weak_min: '薄弱段起点',
}

export interface DiagnosisThresholdRow {
  key: string
  label: string
  value: string
}

function formatNumber(value: number): string {
  return Number.isInteger(value) ? String(value) : String(Number(value.toFixed(4)))
}

/**
 * 阈值快照 → 展示行（band 子对象拆成四个段位行）。未知键如实透出原始键名；
 * 非数值不编造单位，原样字符串化。
 */
export function diagnosisThresholdRows(
  thresholds: Record<string, unknown> | null | undefined,
): DiagnosisThresholdRow[] {
  if (!thresholds) return []
  const rows: DiagnosisThresholdRow[] = []
  for (const [key, raw] of Object.entries(thresholds)) {
    if (key === 'band' && raw && typeof raw === 'object') {
      for (const [bandKey, bandValue] of Object.entries(raw as Record<string, unknown>)) {
        rows.push({
          key: `band.${bandKey}`,
          label: BAND_LABELS[bandKey] ?? `band.${bandKey}`,
          value: bandValue == null ? '—' : `${formatNumber(Number(bandValue))} 名`,
        })
      }
      continue
    }
    if (typeof raw !== 'number' || !Number.isFinite(raw)) {
      rows.push({ key, label: DIAGNOSIS_THRESHOLD_LABELS[key] ?? key, value: raw == null ? '—' : String(raw) })
      continue
    }
    const unit = PERCENT_POINT_KEYS.has(key)
      ? '个百分点'
      : (THRESHOLD_UNITS[key] ?? '')
    const shown = PERCENT_POINT_KEYS.has(key) ? raw * 100 : raw
    rows.push({ key, label: DIAGNOSIS_THRESHOLD_LABELS[key] ?? key, value: `${formatNumber(shown)}${unit}` })
  }
  return rows
}

/** 阈值快照的一行文本（报告页脚、折叠说明等紧凑展示）。 */
export function diagnosisThresholdText(
  thresholds: Record<string, unknown> | null | undefined,
): string {
  return diagnosisThresholdRows(thresholds)
    .map((row) => `${row.label} ${row.value}`)
    .join('；')
}

/**
 * 证据计数的中文短句（有效点、相邻比较、隔断点比较等；缺键不编造）。
 * 「隔着无有效名次的考试」= 两次有效成绩之间该生还有一场没有可比名次
 * （缺考、未导入，或名次在另一列）；趋势锁定的是另一排名列时一并说明。
 */
export function diagnosisEvidenceCountText(
  counts: Record<string, unknown> | null | undefined,
): string {
  if (!counts) return ''
  const parts: string[] = []
  const take = (key: string, unit: string, label: string) => {
    const value = counts[key]
    if (typeof value === 'number' && Number.isFinite(value)) parts.push(`${label} ${value}${unit}`)
  }
  take('valid_exam_count', ' 场', '有效考试')
  take('trend_valid_points', ' 个', '趋势有效点')
  take('trend_comparison_count', ' 次', '相邻有效比较')
  take('trend_gap_comparisons', ' 次', '其中隔着无有效名次的考试')
  const streak = counts.consecutive_streak
  if (streak && typeof streak === 'object') {
    const { kind, count } = streak as { kind?: string | null; count?: number | null }
    if (kind && typeof count === 'number') parts.push(`连续考试${kind} ${count} 次`)
  }
  // 名次列说明优先后端整句（点名哪几场只有另一列名次、未参与比较）；旧载荷只有开关与列名
  const rankColumnNote = counts.rank_column_note
  if (typeof rankColumnNote === 'string' && rankColumnNote) {
    parts.push(rankColumnNote)
  } else if (counts.rank_column_switched === true && typeof counts.rank_column_label === 'string') {
    parts.push(`趋势按${counts.rank_column_label}列比较`)
  }
  take('stability_valid_points', ' 个', '稳定性有效点')
  take('stability_reversal_count', ' 次', '方向反转')
  return parts.join(' · ')
}
