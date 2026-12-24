'use client'

/**
 * B6 (#13) 预警有效性反馈插槽：挂载在 B3 统一关注队列每行的
 * renderFeedbackSlot（data-feedback-slot 容器内）。
 *
 * - 只对带 alert_key 的提醒实例（系统预警 + 到期复查提醒）提供反馈；
 *   手动补选、表扬与未到期跟进不是系统预警，不渲染。
 * - 反馈可跳过：默认只显示一枚紧凑按钮，点开才展开逐条反馈 chips；
 *   再点当前值 = 撤回（retracted 独立版本行，旧版本保留可追溯）。
 * - 首次反馈从队列 source 构造 alert_meta（元数据锁定首版）；当前生效
 *   反馈由队列 source.current_feedback 回显，提交后本地即时更新。
 */

import { useEffect, useMemo, useState } from 'react'
import { MessageSquarePlus } from 'lucide-react'

import { postAlertFeedback, type AttentionQueueItem, type AttentionQueueSource, type NoteScopeQuery, type WorkspaceMode } from '@/lib/api-v1'
import {
  ALERT_FEEDBACK_OPTIONS,
  alertFeedbackLabel,
  buildAlertFeedbackMeta,
  feedbackableSources,
  nextFeedbackOnClick,
  type AlertFeedbackValue,
} from '@/lib/attention-queue'
import { notifyAlertFeedbackChanged, subscribeAlertFeedbackChanged } from '@/lib/alert-feedback-sync'

const FEEDBACK_ACTIVE_CLASS: Record<string, string> = {
  helpful: 'border-emerald-500 bg-emerald-50 text-emerald-800',
  duplicate: 'border-amber-500 bg-amber-50 text-amber-800',
  false_positive: 'border-rose-500 bg-rose-50 text-rose-800',
  bad_data: 'border-sky-500 bg-sky-50 text-sky-800',
  retracted: 'border-slate-300 bg-slate-50 text-slate-500',
}

export interface AlertFeedbackSlotProps {
  mode: WorkspaceMode
  scopeQuery: NoteScopeQuery
  item: AttentionQueueItem
}

export function AlertFeedbackSlot({ mode, scopeQuery, item }: AlertFeedbackSlotProps) {
  const sources = useMemo(() => feedbackableSources(item), [item])
  const [open, setOpen] = useState(false)
  const [savingKey, setSavingKey] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  // alert_key → 本地覆盖（null = 已撤回；undefined = 未提交过，读队列回显）。
  // 本地覆盖只在「提交成功 → 队列重取完成」之间生效；父队列刷新广播到达后
  // 一律清空，以服务端回显为准（PR #38 审核：筛选切换/卸载重建不得让已保存
  // 的反馈消失或回退）。
  const [local, setLocal] = useState<Record<string, AlertFeedbackValue | null>>({})
  useEffect(
    () =>
      subscribeAlertFeedbackChanged(() => {
        setLocal({})
        setError(null)
      }),
    [],
  )

  if (sources.length === 0) return null

  const currentOf = (source: AttentionQueueSource): AlertFeedbackValue | null => {
    const override = local[source.alert_key as string]
    if (override !== undefined) return override
    return source.current_feedback?.feedback ?? null
  }
  const answered = sources.filter((s) => currentOf(s) !== null).length

  async function submit(source: AttentionQueueSource, value: AlertFeedbackValue) {
    const alertKey = source.alert_key as string
    setSavingKey(alertKey)
    setError(null)
    try {
      await postAlertFeedback(
        mode,
        {
          person_id: item.person_id,
          alert_key: alertKey,
          feedback: value,
          alert_meta: buildAlertFeedbackMeta(source),
        },
        scopeQuery,
      )
      setLocal((prev) => ({ ...prev, [alertKey]: value === 'retracted' ? null : value }))
      // 通知父队列与教研统计重新拉取（PR #38 审核：保存结果不能只留在插槽本地）。
      notifyAlertFeedbackChanged()
    } catch (e) {
      setError(e instanceof Error ? e.message : '反馈保存失败，请重试')
    } finally {
      setSavingKey(null)
    }
  }

  return (
    <div data-testid={`alert-feedback-${item.person_id}`} className="flex flex-col items-end gap-1">
      <button
        type="button"
        data-testid={`alert-feedback-toggle-${item.person_id}`}
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
        className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-white px-2 py-1 text-[11px] text-slate-600 hover:border-brand-300"
        title="反馈可跳过：标记有帮助、重复、误报或数据有误；再点当前标记可撤回"
      >
        <MessageSquarePlus className="h-3.5 w-3.5" />
        反馈{answered > 0 ? ` ${answered}/${sources.length}` : ''}
      </button>
      {open ? (
        <div className="w-full max-w-sm space-y-1.5 rounded-lg border border-slate-200 bg-slate-50/80 p-2">
          <p className="text-[11px] text-slate-500">该提醒有帮助吗？可跳过；重复点击当前标记可撤回。</p>
          {sources.map((source) => {
            const current = currentOf(source)
            return (
              <div key={source.alert_key} className="flex flex-wrap items-center gap-1">
                <span className="max-w-[9rem] truncate text-[11px] font-medium text-slate-700" title={source.detail}>
                  {source.label}
                </span>
                {ALERT_FEEDBACK_OPTIONS.map((option) => {
                  const active = current === option.value
                  return (
                    <button
                      key={option.value}
                      type="button"
                      data-testid={`alert-feedback-${option.value}-${item.person_id}`}
                      disabled={savingKey === source.alert_key}
                      aria-pressed={active}
                      onClick={() => void submit(source, nextFeedbackOnClick(current, option.value))}
                      className={`rounded border px-1.5 py-0.5 text-[11px] transition ${
                        active
                          ? FEEDBACK_ACTIVE_CLASS[option.value]
                          : 'border-slate-200 bg-white text-slate-600 hover:border-slate-400'
                      } disabled:opacity-50`}
                    >
                      {option.label}
                    </button>
                  )
                })}
                {current ? (
                  <span className="text-[10px] text-slate-400">
                    {alertFeedbackLabel(current)}
                    {source.current_feedback?.updated_at ? ` · ${source.current_feedback.updated_at.slice(0, 10)}` : ''}
                  </span>
                ) : null}
              </div>
            )
          })}
          {error ? (
            <p role="alert" className="text-[11px] text-red-700">
              {error}
            </p>
          ) : null}
        </div>
      ) : null}
    </div>
  )
}
