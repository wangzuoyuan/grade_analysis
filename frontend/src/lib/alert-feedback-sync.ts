/**
 * B6 (#13) 预警反馈跨视图刷新同步。
 *
 * 反馈提交/撤回后广播刷新事件：关注队列父组件重新拉取（回显最新
 * current_feedback，避免插槽本地状态在筛选切换/卸载重建后与服务端脱节）、
 * 教研页预警有效性统计同步刷新。模式与 follow-up-sync 一致（同页事件 +
 * storage 跨标签），但事件独立：反馈变更不触发跟进列表重载，反之亦然。
 */

export const ALERT_FEEDBACK_SYNC_EVENT = 'grade-analysis:alert-feedback-changed'
export const ALERT_FEEDBACK_SYNC_STORAGE_KEY = 'grade-analysis:alert-feedback-sync-ts'

let lastBroadcastStamp = ''

function readSyncStamp(): string {
  if (typeof window === 'undefined') return ''
  try {
    return window.localStorage.getItem(ALERT_FEEDBACK_SYNC_STORAGE_KEY) || ''
  } catch {
    return lastBroadcastStamp
  }
}

/** 反馈提交（含撤回）成功后调用：父队列与教研统计据此重新拉取。 */
export function notifyAlertFeedbackChanged(): void {
  if (typeof window === 'undefined') return
  const stamp = `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`
  lastBroadcastStamp = stamp
  try {
    window.localStorage.setItem(ALERT_FEEDBACK_SYNC_STORAGE_KEY, stamp)
  } catch {
    // 隐私模式静默忽略
  }
  window.dispatchEvent(new CustomEvent(ALERT_FEEDBACK_SYNC_EVENT, { detail: { stamp } }))
}

/** 订阅反馈变更（同页事件、跨标签页 storage 以及返回页面时的焦点恢复）。 */
export function subscribeAlertFeedbackChanged(callback: () => void): () => void {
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
    if (event.key === ALERT_FEEDBACK_SYNC_STORAGE_KEY) {
      triggerIfUpdated()
    }
  }

  const onVisibility = () => {
    if (document.visibilityState === 'visible') {
      triggerIfUpdated()
    }
  }

  window.addEventListener(ALERT_FEEDBACK_SYNC_EVENT, onEvent)
  window.addEventListener('storage', onStorage)
  window.addEventListener('focus', triggerIfUpdated)
  document.addEventListener('visibilitychange', onVisibility)

  return () => {
    window.removeEventListener(ALERT_FEEDBACK_SYNC_EVENT, onEvent)
    window.removeEventListener('storage', onStorage)
    window.removeEventListener('focus', triggerIfUpdated)
    document.removeEventListener('visibilitychange', onVisibility)
  }
}
