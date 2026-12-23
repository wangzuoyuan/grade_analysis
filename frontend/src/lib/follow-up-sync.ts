/**
 * 统一跟进/到期复查的筛选参数、本地日期工具与跨视图刷新同步（Issue #6）。
 *
 * - 本地自然日格式化（避免 toISOString() 在 UTC+8 凌晨 00:00–08:00 漂移到前一天）；
 * - 首页各数字链接与复查页共用同一套 filter 参数与 URL 生成函数；
 * - 结案/重新打开/新建/编辑后广播刷新事件并写入时间戳，确保首页与复查页同步刷新。
 */

export const FOLLOW_UP_FILTERS = [
  'all',
  'open',
  'closed',
  'due',
  'due_ready',
  'due_pending',
  'overdue',
  'today',
  'next_7d',
  'later',
  'undated',
  'past_7d_due',
  'ready',
  'pending',
  'actionable',
] as const

export type FollowUpFilterKey = (typeof FOLLOW_UP_FILTERS)[number]

export interface FollowUpCounts {
  total_n: number
  open_n: number
  closed_n: number
  due_n: number
  overdue_n: number
  today_n: number
  next_7d_n: number
  later_n: number
  undated_n: number
  past_7d_due_n: number
  ready_n: number
  pending_n: number
  due_ready_n: number
  due_pending_n: number
  actionable_n: number
  due_this_week: number
}

export interface FollowUpTargetUnits {
  total_n: number
  open_n: number
  done_n: number
  dismissed_n: number
  ready_n: number
  pending_n: number
}

export interface FollowUpPersonUnits {
  total_n: number
  open_n: number
  closed_n: number
  due_n: number
  due_ready_n: number
  due_pending_n: number
  overdue_n: number
  today_n: number
  next_7d_n: number
  undated_n: number
  past_7d_due_n: number
}

export interface FollowUpUnits {
  reminders: FollowUpCounts
  interventions: FollowUpCounts
  targets: FollowUpTargetUnits
  persons: FollowUpPersonUnits
}

export interface FollowUpDateWindows {
  as_of: string
  timezone: string
  overdue_before: string
  today: string
  next_7d: { start: string; end: string }
  past_7d_due: { start: string; end: string }
}

export interface FollowUpSectionSummary extends FollowUpCounts {
  units?: FollowUpUnits
  date_windows?: FollowUpDateWindows
}

/** 格式化本地自然日 YYYY-MM-DD（不使用 UTC toISOString）。 */
export function localTodayIso(offsetDays = 0): string {
  const d = new Date()
  d.setDate(d.getDate() + offsetDays)
  const y = d.getFullYear()
  const m = String(d.getMonth() + 1).padStart(2, '0')
  const day = String(d.getDate()).padStart(2, '0')
  return `${y}-${m}-${day}`
}

/** 校验 URL 或参数传入的正整数 ID，非法值返回 undefined。 */
export function parsePositiveInt(raw: string | null | undefined): number | undefined {
  if (!raw) return undefined
  const n = Number(raw)
  return Number.isInteger(n) && n > 0 ? n : undefined
}

export interface HomeroomScopeFilterInput {
  academic_year_id?: number
  class_id?: number
  term_id?: number
}

export interface HomeroomScopeFilterPatch {
  academic_year_id?: number
  class_id?: number | undefined
  term_id?: number | undefined
}

export interface ResolvedHomeroomUrlScope {
  academic_year_id?: number
  class_id?: number
  term_id?: number
  filterPatch: HomeroomScopeFilterPatch | null
}

/**
 * 统一解析班主任深链 URL 中的学年/班级范围（ResearchView 与 HomeroomProfileView 共用）。
 *
 * - 跨学年且 URL 省略 class_id：显式清空旧 class_id 与旧 term_id，交由新学年重新解析绑定班，
 *   避免将上学年的 class_id 带入新学年触发 404 resource_out_of_scope；
 * - 显式携带 academic_year_id 与 class_id：同时采用两者，跨学年时清理旧 term_id；
 * - 同学年且 URL 省略 class_id：保留当前工作台已解析的 class_id 与 term_id；
 * - URL 未指定学年与班级：原样沿用工作台 filter（filterPatch 为 null）。
 */
export function resolveHomeroomUrlScope(
  filter: HomeroomScopeFilterInput,
  urlAcademicYearId: number | undefined,
  urlClassId: number | undefined,
): ResolvedHomeroomUrlScope {
  if (urlAcademicYearId === undefined && urlClassId === undefined) {
    return {
      academic_year_id: filter.academic_year_id,
      class_id: filter.class_id,
      term_id: filter.term_id,
      filterPatch: null,
    }
  }

  const academicYearId = urlAcademicYearId ?? filter.academic_year_id
  const yearChanged =
    urlAcademicYearId !== undefined && filter.academic_year_id !== urlAcademicYearId

  const classId =
    urlClassId !== undefined
      ? urlClassId
      : yearChanged
        ? undefined
        : filter.class_id
  const termId = yearChanged ? undefined : filter.term_id

  const patch: HomeroomScopeFilterPatch = {}
  let changed = false

  if (academicYearId !== filter.academic_year_id) {
    patch.academic_year_id = academicYearId
    changed = true
  }
  if (classId !== filter.class_id) {
    patch.class_id = classId
    changed = true
  }
  if (termId !== filter.term_id) {
    patch.term_id = termId
    changed = true
  }

  return {
    academic_year_id: academicYearId,
    class_id: classId,
    term_id: termId,
    filterPatch: changed ? patch : null,
  }
}

/** 校验 URL 或参数传入的筛选键，非法值安全回退默认筛选。 */
export function parseFollowUpFilter(
  raw: string | null | undefined,
  fallback: FollowUpFilterKey = 'actionable',
): FollowUpFilterKey {
  if (!raw) return fallback
  return (FOLLOW_UP_FILTERS as readonly string[]).includes(raw)
    ? (raw as FollowUpFilterKey)
    : fallback
}

/** 首页与复查页共用的班主任复查链接构造（透传同一筛选与范围参数）。 */
export function buildHomeroomReviewHref(
  filter: FollowUpFilterKey,
  scope: { academic_year_id?: number; class_id?: number } = {},
): string {
  const params = new URLSearchParams({ tab: 'reviews', filter })
  if (typeof scope.academic_year_id === 'number') {
    params.set('academic_year_id', String(scope.academic_year_id))
  }
  if (typeof scope.class_id === 'number') {
    params.set('class_id', String(scope.class_id))
  }
  return `/homeroom/research?${params.toString()}`
}

export const FOLLOW_UP_SYNC_EVENT = 'grade-analysis:follow-up-changed'
export const FOLLOW_UP_SYNC_STORAGE_KEY = 'grade-analysis:follow-up-sync-ts'

let lastBroadcastStamp = ''

function readSyncStamp(): string {
  if (typeof window === 'undefined') return ''
  try {
    return window.localStorage.getItem(FOLLOW_UP_SYNC_STORAGE_KEY) || ''
  } catch {
    return lastBroadcastStamp
  }
}

/** 跟进/干预发生新建、编辑、结案或重新打开后调用，同步刷新首页与复查列表。 */
export function notifyFollowUpChanged(): void {
  if (typeof window === 'undefined') return
  const stamp = `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`
  lastBroadcastStamp = stamp
  try {
    window.localStorage.setItem(FOLLOW_UP_SYNC_STORAGE_KEY, stamp)
  } catch {
    // 隐私模式静默忽略
  }
  window.dispatchEvent(new CustomEvent(FOLLOW_UP_SYNC_EVENT, { detail: { stamp } }))
}

/** 订阅跟进状态变更（覆盖同页事件、跨标签页 storage 以及返回页面时的焦点恢复）。 */
export function subscribeFollowUpChanged(callback: () => void): () => void {
  if (typeof window === 'undefined') return () => {}
  let seenStamp = readSyncStamp()

  const triggerIfUpdated = () => {
    const latest = readSyncStamp()
    if (latest && latest !== seenStamp) {
      seenStamp = latest
      callback()
    }
  }

  const onEvent = () => {
    seenStamp = readSyncStamp() || lastBroadcastStamp
    callback()
  }

  const onStorage = (event: StorageEvent) => {
    if (event.key === FOLLOW_UP_SYNC_STORAGE_KEY) {
      triggerIfUpdated()
    }
  }

  const onVisibility = () => {
    if (document.visibilityState === 'visible') {
      triggerIfUpdated()
    }
  }

  window.addEventListener(FOLLOW_UP_SYNC_EVENT, onEvent)
  window.addEventListener('storage', onStorage)
  window.addEventListener('focus', triggerIfUpdated)
  document.addEventListener('visibilitychange', onVisibility)

  return () => {
    window.removeEventListener(FOLLOW_UP_SYNC_EVENT, onEvent)
    window.removeEventListener('storage', onStorage)
    window.removeEventListener('focus', triggerIfUpdated)
    document.removeEventListener('visibilitychange', onVisibility)
  }
}
