/**
 * Pure helpers for B3 (#10) unified attention queue (shared by homeroom & teaching).
 */
import type {
  AttentionQueueBucketKey,
  AttentionQueueItem,
  AttentionQueueResponse,
  TargetOutcomeStatus,
} from './api-v1'

export type AttentionQueueFilter = 'all' | AttentionQueueBucketKey | 'deferred'
export type AttentionOriginFilter = 'all' | 'system' | 'manual'

export const ATTENTION_QUEUE_BUCKETS: ReadonlyArray<{
  key: AttentionQueueBucketKey
  label: string
  shortHint: string
  tone: 'emerald' | 'amber' | 'sky' | 'violet'
}> = [
  {
    key: 'due_ready',
    label: '到期有结果',
    shortHint: '已到复查日且有新可比考试',
    tone: 'emerald',
  },
  {
    key: 'due_pending',
    label: '到期待数据',
    shortHint: '已到复查日但待补录或登记课堂证据',
    tone: 'amber',
  },
  {
    key: 'new_check',
    label: '新增核查',
    shortHint: '新近下降、作业异常或教师手动补选',
    tone: 'sky',
  },
  {
    key: 'praise_worthy',
    label: '值得表扬',
    shortHint: '近期进步明显或已记录表扬',
    tone: 'violet',
  },
]

export function filterAttentionQueueItems(
  items: AttentionQueueItem[],
  bucket: AttentionQueueFilter,
  originFilter: AttentionOriginFilter = 'all',
): AttentionQueueItem[] {
  return items.filter((item) => {
    if (originFilter === 'manual' && !item.is_manual_added) return false
    if (originFilter === 'system' && item.origin === 'manual') return false
    if (bucket === 'all') {
      return item.buckets.length > 0 || item.follow_up_summary.open_record_count > 0
    }
    if (bucket === 'deferred') {
      return item.manual_queue_state?.state === 'deferred'
    }
    return item.buckets.includes(bucket)
  })
}

export function formatOriginBadge(item: AttentionQueueItem): {
  label: string
  toneClass: string
} {
  if (item.origin === 'manual') {
    return {
      label: '教师手动补选',
      toneClass: 'bg-indigo-50 text-indigo-700 border-indigo-200',
    }
  }
  if (item.origin === 'both') {
    return {
      label: '系统推荐 + 手动补选',
      toneClass: 'bg-purple-50 text-purple-700 border-purple-200',
    }
  }
  return {
    label: '系统推荐',
    toneClass: 'bg-slate-100 text-slate-600 border-slate-200',
  }
}

export function outcomeStatusLabel(status?: TargetOutcomeStatus | string | null): string {
  switch (status) {
    case 'improved':
      return '已有改善'
    case 'unchanged':
      return '基本持平'
    case 'worsened':
      return '仍有退步'
    case 'classroom_observed':
      return '课堂证据已登记'
    case 'pending':
      return '继续观察'
    default:
      return '未标结果'
  }
}

export interface TargetReviewDraftInput {
  metric: string
  status: 'open' | 'done' | 'dismissed'
  outcome_status: TargetOutcomeStatus | ''
  result_note: string
  classroom_evidence: string
  original: {
    status: 'open' | 'done' | 'dismissed'
    outcome_status: TargetOutcomeStatus | ''
    result_note: string
    classroom_evidence: string
    evidence_date: string | null
  }
}

/**
 * Pick a default intervention metric strictly from the backend-provided catalog.
 * Returns null when the catalog is empty (never invents an unsupported metric).
 */
export function selectDefaultTargetMetric(
  options: Array<{ value: string; label: string }>,
  mode: 'homeroom' | 'teaching',
  subject?: string | null,
): string | null {
  if (!options.length) return null
  const values = new Set(options.map((o) => o.value))
  if (mode === 'teaching' && subject) {
    const gradeMetric = `subject_grade:${subject}`
    if (values.has(gradeMetric)) return gradeMetric
    const pctMetric = `subject:${subject}`
    if (values.has(pctMetric)) return pctMetric
  }
  if (mode === 'homeroom' && values.has('total:主三门')) {
    return 'total:主三门'
  }
  return options[0].value
}

/**
 * Build PATCH payload for multi-target review while preserving untouched historical evidence_date.
 * - All targets and their statuses are preserved.
 * - Only targets whose result_note / classroom_evidence actually changed receive a new evidence_date.
 * - Targets with no evidence never get today's date auto-filled.
 */
export function buildTargetReviewPatch(
  drafts: TargetReviewDraftInput[],
  todayIso: string,
): Array<{
  metric: string
  status: 'open' | 'done' | 'dismissed'
  outcome_status?: TargetOutcomeStatus | null
  result_note?: string | null
  classroom_evidence?: string | null
  evidence_date?: string | null
}> {
  return drafts.map((d) => {
    const cleanNote = d.result_note.trim()
    const cleanEv = d.classroom_evidence.trim()
    const origNote = d.original.result_note.trim()
    const origEv = d.original.classroom_evidence.trim()
    const noteChanged = cleanNote !== origNote
    const evChanged = cleanEv !== origEv
    const outcomeChanged = d.outcome_status !== d.original.outcome_status

    const patch: {
      metric: string
      status: 'open' | 'done' | 'dismissed'
      outcome_status?: TargetOutcomeStatus | null
      result_note?: string | null
      classroom_evidence?: string | null
      evidence_date?: string | null
    } = {
      metric: d.metric,
      status: d.status,
    }
    if (outcomeChanged) {
      patch.outcome_status = d.outcome_status ? d.outcome_status : null
    }
    if (noteChanged) {
      patch.result_note = cleanNote || null
    }
    if (evChanged) {
      patch.classroom_evidence = cleanEv || null
    }
    if (noteChanged || evChanged) {
      if (cleanNote || cleanEv) {
        patch.evidence_date = todayIso
      } else {
        patch.evidence_date = null
      }
    }
    return patch
  })
}

export function reconcileQueueCounts(queue: AttentionQueueResponse): {
  ok: boolean
  mismatches: string[]
} {
  const mismatches: string[] = []
  const uniquePersons = new Set(queue.items.map((it) => it.person_id))
  if (uniquePersons.size !== queue.items.length) {
    mismatches.push('items contain duplicate person_id rows')
  }
  for (const { key } of ATTENTION_QUEUE_BUCKETS) {
    const expectedPersons = queue.items.filter((it) => it.buckets.includes(key)).length
    if (queue.buckets[key].person_count !== expectedPersons) {
      mismatches.push(
        `bucket ${key} person_count=${queue.buckets[key].person_count} != filtered=${expectedPersons}`,
      )
    }
  }
  const sumOpen = queue.items.reduce((acc, it) => acc + it.follow_up_summary.open_record_count, 0)
  if (sumOpen !== queue.totals.open_follow_up_records) {
    mismatches.push(
      `open_follow_up_records=${queue.totals.open_follow_up_records} != sum=${sumOpen}`,
    )
  }
  return { ok: mismatches.length === 0, mismatches }
}
