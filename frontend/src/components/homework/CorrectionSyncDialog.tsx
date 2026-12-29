'use client'

/**
 * 重新核分后的订正批次差异核对与确认同步弹窗（E2 / #25）。
 *
 * - 只读对比原布置快照与当前最新试卷核分结果（增删学生、增删题目、分值变化）；
 * - 教师明确点击「确认同步更新」才写入新快照版本；
 * - 明确提示：已交状态、存活题目的逐题改对状态以及全部历史版本均会保留。
 */

import { useEffect, useState } from 'react'
import { AlertCircle, CheckCircle2, Loader2 } from 'lucide-react'

import { apiErrorMessage } from '@/components/link/error-text'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import {
  homeworkCorrectionSyncConfirm,
  homeworkCorrectionSyncPreview,
  type HomeworkCorrectionSyncPreviewResponse,
  type HomeworkScopeQuery,
  type WorkspaceMode,
} from '@/lib/api-v1'
import { formatScoreNum } from '@/lib/item-stats-api'
import { homeworkStatusLabel } from './shared'

export function CorrectionSyncDialog({
  open,
  onOpenChange,
  assignmentId,
  mode,
  scopeQ,
  onSynced,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
  assignmentId: number | null
  mode: WorkspaceMode
  scopeQ: HomeworkScopeQuery
  onSynced?: () => void
}) {
  const [preview, setPreview] = useState<HomeworkCorrectionSyncPreviewResponse | null>(null)
  const [loading, setLoading] = useState(false)
  const [confirming, setConfirming] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [doneMsg, setDoneMsg] = useState<string | null>(null)

  useEffect(() => {
    if (!open || assignmentId == null) return
    let active = true
    setLoading(true)
    setError(null)
    setDoneMsg(null)
    setPreview(null)
    homeworkCorrectionSyncPreview(assignmentId, mode, scopeQ)
      .then((res) => {
        if (active) setPreview(res)
      })
      .catch((err) => {
        if (active) setError(apiErrorMessage(err))
      })
      .finally(() => {
        if (active) setLoading(false)
      })
    return () => {
      active = false
    }
  }, [open, assignmentId, mode, scopeQ])

  async function handleConfirm() {
    if (!preview || assignmentId == null || confirming) return
    setConfirming(true)
    setError(null)
    try {
      const res = await homeworkCorrectionSyncConfirm(assignmentId, mode, preview.token, scopeQ)
      setDoneMsg(
        `已更新订正题单（第 ${String(res.snapshot_version)} 版，对应试卷第 ${String(res.source_paper_revision)} 次核对），当前应交 ${String(res.expected_count)} 人。历史版本与已交状态已保留。`,
      )
      setPreview(null)
      onSynced?.()
    } catch (err) {
      setError(apiErrorMessage(err))
    } finally {
      setConfirming(false)
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[85vh] overflow-y-auto sm:max-w-2xl" data-testid="correction-sync-dialog">
        <DialogHeader>
          <DialogTitle>核对重新核分差异</DialogTitle>
          <DialogDescription>
            系统仅在教师确认后才更新订正题单。已交状态、已有逐题改对记录和历史记录均会完整保留。
          </DialogDescription>
        </DialogHeader>

        {loading ? (
          <div className="flex items-center justify-center gap-2 py-10 text-sm text-slate-500">
            <Loader2 className="h-4 w-4 animate-spin" />
            正在对比最新核分结果…
          </div>
        ) : null}

        {error ? (
          <div className="flex items-start gap-2 rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800">
            <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
            <span>{error}</span>
          </div>
        ) : null}

        {doneMsg ? (
          <div className="space-y-3">
            <div className="flex items-start gap-2 rounded-md border border-emerald-200 bg-emerald-50 px-3 py-3 text-xs text-emerald-900">
              <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-600" />
              <span>{doneMsg}</span>
            </div>
            <DialogFooter>
              <Button type="button" onClick={() => onOpenChange(false)}>
                关闭
              </Button>
            </DialogFooter>
          </div>
        ) : null}

        {preview ? (
          <div className="space-y-3 text-xs">
            <div className="flex flex-wrap items-center gap-2">
              <Badge variant="outline">
                当前第 {String(preview.from_snapshot_version)} 版（试卷第 {String(preview.from_paper_revision)} 次核对）
              </Badge>
              <span>→</span>
              <Badge variant="secondary">
                最新试卷第 {String(preview.to_paper_revision)} 次核对
              </Badge>
              {preview.fingerprint_changed ? (
                <Badge variant="outline" className="border-amber-300 bg-amber-50 text-amber-800">
                  得分数据已更新
                </Badge>
              ) : null}
            </div>

            {!preview.has_changes ? (
              <div className="rounded-md border border-slate-200 bg-slate-50 p-4 text-center text-slate-600">
                当前订正题单与最新核分结果一致，无需更新。
              </div>
            ) : (
              <div className="space-y-3">
                {preview.reconciled_units && preview.reconciled_units.length > 0 ? (
                  <div className="rounded-md border border-sky-200 bg-sky-50/60 p-2.5 text-sky-900">
                    <div className="font-medium">题组已自动对齐</div>
                    <ul className="mt-1 space-y-0.5 text-sky-800">
                      {preview.reconciled_units.map((ru) => (
                        <li key={ru.from_unit_id}>
                          {ru.reason}（{ru.from_unit_id} → {ru.to_unit_ids.join('、')}）
                        </li>
                      ))}
                    </ul>
                  </div>
                ) : null}
                {preview.dropped_unit_ids && preview.dropped_unit_ids.length > 0 ? (
                  <div className="rounded-md border border-amber-200 bg-amber-50/60 p-2.5 text-amber-900">
                    部分原选题目已不在最新试卷版本中，确认后将归档至历史：{preview.dropped_unit_ids.join('、')}
                  </div>
                ) : null}
                {preview.added_students.length > 0 ? (
                  <div className="rounded-md border border-emerald-200 bg-emerald-50/50 p-2.5">
                    <div className="font-medium text-emerald-900">
                      新增应交学生（{String(preview.added_students.length)} 人）
                    </div>
                    <ul className="mt-1 space-y-1 text-emerald-800">
                      {preview.added_students.map((st) => (
                        <li key={st.person_id}>
                          <span className="font-medium">{st.name ?? st.person_id}</span>：新增{' '}
                          {st.items.map((i) => i.label).join('、')}
                        </li>
                      ))}
                    </ul>
                  </div>
                ) : null}

                {preview.removed_students.length > 0 ? (
                  <div className="rounded-md border border-amber-200 bg-amber-50/60 p-2.5">
                    <div className="font-medium text-amber-900">
                      移出题单的学生（{String(preview.removed_students.length)} 人）
                    </div>
                    <ul className="mt-1 space-y-1 text-amber-800">
                      {preview.removed_students.map((st) => (
                        <li key={st.person_id}>
                          <span className="font-medium">{st.name ?? st.person_id}</span>
                          {' · '}原提交状态：{homeworkStatusLabel(st.current_submission_status)}
                          {st.will_preserve_submitted
                            ? '（已保留在应交名单与提交记录中，题目归档至历史）'
                            : '（未交且未编辑，将移出应交名单，题目归档至历史）'}
                        </li>
                      ))}
                    </ul>
                  </div>
                ) : null}

                {preview.student_diffs.length > 0 ? (
                  <div className="rounded-md border border-slate-200 bg-white p-2.5">
                    <div className="font-medium text-slate-800">
                      题目增删与分值变化（{String(preview.student_diffs.length)} 人）
                    </div>
                    <div className="mt-1.5 space-y-2">
                      {preview.student_diffs.map((d) => (
                        <div key={d.person_id} className="rounded border border-slate-100 bg-slate-50/70 p-2">
                          <div className="flex items-center justify-between font-medium text-slate-800">
                            <span>{d.name ?? d.person_id}</span>
                            <span className="text-[11px] font-normal text-slate-500">
                              提交：{homeworkStatusLabel(d.current_submission_status)}（保留）
                            </span>
                          </div>
                          {d.added_items.length > 0 ? (
                            <div className="mt-1 text-emerald-700">
                              ＋ 新增：{d.added_items.map((i) => `${i.label} (${formatScoreNum(i.score)}/${formatScoreNum(i.max_points)})`).join('、')}
                            </div>
                          ) : null}
                          {d.removed_items.length > 0 ? (
                            <div className="mt-1 text-amber-700">
                              － 移出（保留历史）：{d.removed_items.map((i) => i.label).join('、')}
                            </div>
                          ) : null}
                          {d.updated_items.length > 0 ? (
                            <div className="mt-1 text-sky-700">
                              ↻ 分值变化（保留改对态）：
                              {d.updated_items
                                .map(
                                  (i) =>
                                    `${i.label} ${formatScoreNum(i.before?.score)}→${formatScoreNum(i.after?.score)}`,
                                )
                                .join('、')}
                            </div>
                          ) : null}
                        </div>
                      ))}
                    </div>
                  </div>
                ) : null}
              </div>
            )}

            <DialogFooter>
              <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
                暂不更新
              </Button>
              {preview.has_changes ? (
                <Button
                  type="button"
                  disabled={confirming}
                  onClick={handleConfirm}
                  data-testid="correction-sync-confirm-btn"
                >
                  {confirming ? <Loader2 className="mr-1 h-3.5 w-3.5 animate-spin" /> : null}
                  确认同步更新
                </Button>
              ) : null}
            </DialogFooter>
          </div>
        ) : null}
      </DialogContent>
    </Dialog>
  )
}
