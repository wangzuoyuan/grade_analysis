'use client'

/**
 * 订正批次单生冻结题单与逐题改对侧栏（E2 / #25）。
 *
 * - 从「作业记录」点击学生姓名打开；
 * - 顶部明确区分「作业提交状态（已交/缺交/请假）」与「逐题改对状态（待改对/已改对/仍错）」；
 * - 显示布置时冻结的原得分/满分/失分、本人作答、参考答案、页码、考点和来源试卷版本；
 * - 保存只更新逐题改对状态与备注，绝不修改提交状态或原考试成绩；
 * - 折叠区保留重新核分移出的历史题目与快照修订记录。
 */

import { useEffect, useRef, useState } from 'react'
import { AlertCircle, CheckCircle2, Loader2 } from 'lucide-react'

import { apiErrorMessage } from '@/components/link/error-text'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from '@/components/ui/sheet'
import {
  homeworkPatchStudentCorrectionItems,
  homeworkStudentCorrectionItems,
  type HomeworkCorrectionItemStatus,
  type HomeworkScopeQuery,
  type HomeworkStudentCorrectionItemsResponse,
  type WorkspaceMode,
} from '@/lib/api-v1'
import { formatScoreNum } from '@/lib/item-stats-api'
import { homeworkStatusLabel } from './shared'

const ITEM_STATUS_OPTIONS: Array<{ value: HomeworkCorrectionItemStatus; label: string; activeClass: string }> = [
  { value: 'pending', label: '待改对', activeClass: 'border-slate-500 bg-slate-700 text-white' },
  { value: 'corrected', label: '已改对', activeClass: 'border-emerald-600 bg-emerald-600 text-white' },
  { value: 'still_wrong', label: '仍错', activeClass: 'border-rose-600 bg-rose-600 text-white' },
]

function itemStatusText(status: HomeworkCorrectionItemStatus): string {
  return ITEM_STATUS_OPTIONS.find((o) => o.value === status)?.label ?? status
}

export function CorrectionStudentSheet({
  open,
  onOpenChange,
  assignmentId,
  personId,
  studentNameHint,
  mode,
  scopeQ,
  onUpdated,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
  assignmentId: number | null
  personId: number | null
  studentNameHint?: string | null
  mode: WorkspaceMode
  scopeQ: HomeworkScopeQuery
  onUpdated?: () => void
}) {
  const [data, setData] = useState<HomeworkStudentCorrectionItemsResponse | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const [savedNotice, setSavedNotice] = useState(false)
  const [drafts, setDrafts] = useState<
    Record<string, { status: HomeworkCorrectionItemStatus; note: string }>
  >({})
  const targetRef = useRef<{ assignmentId: number | null; personId: number | null }>({
    assignmentId,
    personId,
  })
  targetRef.current = { assignmentId, personId }

  useEffect(() => {
    if (!open || assignmentId == null || personId == null) {
      setData(null)
      setDrafts({})
      setError(null)
      setSavedNotice(false)
      setLoading(false)
      return
    }
    let active = true
    // 切换学生或重新打开时立即清空上一个学生的快照与草稿，防止加载期间串写到新学生
    setData(null)
    setDrafts({})
    setLoading(true)
    setError(null)
    setSavedNotice(false)
    homeworkStudentCorrectionItems(assignmentId, personId, mode, scopeQ)
      .then((res) => {
        if (!active) return
        setData(res)
        const initDrafts: Record<string, { status: HomeworkCorrectionItemStatus; note: string }> = {}
        for (const it of res.items) {
          initDrafts[it.unit_id] = {
            status: it.correction_status,
            note: it.correction_note ?? '',
          }
        }
        setDrafts(initDrafts)
      })
      .catch((err) => {
        if (active) {
          setData(null)
          setDrafts({})
          setError(apiErrorMessage(err))
        }
      })
      .finally(() => {
        if (active) setLoading(false)
      })
    return () => {
      active = false
    }
  }, [open, assignmentId, personId, mode, scopeQ])

  const isCurrentTargetLoaded = Boolean(
    !loading &&
      data != null &&
      assignmentId != null &&
      personId != null &&
      data.assignment_id === assignmentId &&
      data.person_id === personId,
  )

  const currentItems = isCurrentTargetLoaded && data ? data.items : []
  const dirtyItems = currentItems.filter((it) => {
    const d = drafts[it.unit_id]
    if (!d) return false
    return d.status !== it.correction_status || d.note.trim() !== (it.correction_note ?? '').trim()
  })

  async function handleSave() {
    if (
      !isCurrentTargetLoaded ||
      !data ||
      assignmentId == null ||
      personId == null ||
      dirtyItems.length === 0 ||
      saving
    ) {
      return
    }
    const reqAssignmentId = assignmentId
    const reqPersonId = personId
    setSaving(true)
    setError(null)
    setSavedNotice(false)
    try {
      await homeworkPatchStudentCorrectionItems(
        reqAssignmentId,
        reqPersonId,
        mode,
        {
          revision: data.assignment_revision,
          items: dirtyItems.map((it) => ({
            unit_id: it.unit_id,
            correction_status: drafts[it.unit_id].status,
            correction_note: drafts[it.unit_id].note.trim() || null,
          })),
        },
        scopeQ,
      )
      const fresh = await homeworkStudentCorrectionItems(reqAssignmentId, reqPersonId, mode, scopeQ)
      if (
        targetRef.current.assignmentId !== reqAssignmentId ||
        targetRef.current.personId !== reqPersonId
      ) {
        return
      }
      setData(fresh)
      const nextDrafts: Record<string, { status: HomeworkCorrectionItemStatus; note: string }> = {}
      for (const it of fresh.items) {
        nextDrafts[it.unit_id] = {
          status: it.correction_status,
          note: it.correction_note ?? '',
        }
      }
      setDrafts(nextDrafts)
      setSavedNotice(true)
      onUpdated?.()
    } catch (err) {
      if (
        targetRef.current.assignmentId === reqAssignmentId &&
        targetRef.current.personId === reqPersonId
      ) {
        setError(apiErrorMessage(err))
      }
    } finally {
      setSaving(false)
    }
  }

  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent
        className="flex w-full flex-col gap-0 p-0 sm:max-w-xl"
        data-testid="correction-student-sheet"
      >
        <SheetHeader className="border-b border-slate-200 px-6 py-4">
          <SheetTitle className="flex flex-wrap items-center gap-2 text-base">
            <span>{(isCurrentTargetLoaded ? data?.name : null) ?? studentNameHint ?? '学生'} · 个人订正题单</span>
            {isCurrentTargetLoaded && data ? (
              <Badge variant="outline" className="text-[11px] font-normal">
                第 {String(data.snapshot_version)} 版
                {data.source_paper_version_no != null && data.source_paper_revision != null
                  ? ` · 原卷 v${String(data.source_paper_version_no)}·r${String(data.source_paper_revision)}`
                  : ''}
              </Badge>
            ) : null}
          </SheetTitle>
          <SheetDescription className="text-xs">
            「作业提交状态」与「逐题改对状态」分别记录，互不自动覆盖，也不会改动原考试成绩。
          </SheetDescription>
        </SheetHeader>

        <div className="flex-1 space-y-4 overflow-y-auto px-6 py-4">
          {loading ? (
            <div className="flex items-center justify-center gap-2 py-12 text-sm text-slate-500">
              <Loader2 className="h-4 w-4 animate-spin" />
              正在加载个人订正题单…
            </div>
          ) : null}

          {error ? (
            <div className="flex items-start gap-2 rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800">
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
              <span>{error}</span>
            </div>
          ) : null}

          {savedNotice ? (
            <div className="flex items-center gap-1.5 rounded-md border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs text-emerald-800">
              <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-600" />
              逐题改对状态已保存（提交状态与原考试成绩未变）。
            </div>
          ) : null}

          {isCurrentTargetLoaded && data ? (
            <>
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-200 bg-slate-50 px-3 py-2.5 text-xs">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-slate-500">作业提交：</span>
                  <Badge
                    variant={data.removed_from_expected || data.submission_status === 'removed' ? 'outline' : 'secondary'}
                    data-testid="sheet-submission-status"
                  >
                    {homeworkStatusLabel(data.submission_status)}
                  </Badge>
                  {data.removed_from_expected || data.submission_status === 'removed' ? (
                    <span className="text-[11px] text-amber-700">
                      {data.historical_submission_status
                        ? `移出前：${homeworkStatusLabel(data.historical_submission_status)} · 不计入应交统计`
                        : '已不计入应交名单与提交率统计'}
                    </span>
                  ) : null}
                  {data.attendance ? <Badge variant="outline">{data.attendance}</Badge> : null}
                </div>
                <div className="flex flex-wrap items-center gap-2 tabular-nums">
                  <span className="text-emerald-700">已改对 {String(data.corrected_count)}</span>
                  <span className="text-rose-700">仍错 {String(data.still_wrong_count)}</span>
                  <span className="text-slate-600">待改对 {String(data.pending_count)}</span>
                </div>
              </div>

              <div className="space-y-2.5">
                {data.items.length === 0 ? (
                  <p className="py-6 text-center text-xs text-slate-500">
                    当前无有效订正题目（重新核分后已全部移出，可在下方历史区查看）。
                  </p>
                ) : (
                  data.items.map((it) => {
                    const draft = drafts[it.unit_id] ?? {
                      status: it.correction_status,
                      note: it.correction_note ?? '',
                    }
                    return (
                      <div
                        key={it.unit_id}
                        className="rounded-lg border border-slate-200 bg-white p-3 text-xs"
                        data-testid={`corr-item-card-${it.unit_id}`}
                      >
                        <div className="flex items-start justify-between gap-2">
                          <div>
                            <div className="flex flex-wrap items-center gap-1.5 font-medium text-slate-900">
                              <span>{it.label}</span>
                              {it.page_label ? (
                                <span className="text-[11px] font-normal text-slate-500">{it.page_label}</span>
                              ) : null}
                              {it.primary_kp_snapshot ? (
                                <Badge variant="outline" className="text-[10px] font-normal">
                                  {it.primary_kp_snapshot}
                                </Badge>
                              ) : null}
                            </div>
                            <div className="mt-1 flex flex-wrap gap-x-3 text-[11px] text-slate-500 tabular-nums">
                              <span>
                                布置时原分：{it.status_snapshot === 'valid' ? formatScoreNum(it.score_snapshot) : it.status_label_snapshot}
                                {' / '}
                                {it.max_points_snapshot != null ? formatScoreNum(it.max_points_snapshot) : '未知'}
                              </span>
                              {it.loss_snapshot != null && it.loss_snapshot > 0 ? (
                                <span className="text-rose-600">失 {formatScoreNum(it.loss_snapshot)} 分</span>
                              ) : null}
                              <span>来源修订 r{String(it.source_paper_revision)}</span>
                            </div>
                          </div>
                        </div>

                        {(it.raw_answer_snapshot || it.reference_answer_snapshot) ? (
                          <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 rounded bg-slate-50 px-2.5 py-1.5 text-[11px] text-slate-700">
                            <span>本人作答：{it.raw_answer_snapshot ?? '—'}</span>
                            <span>参考答案：{it.reference_answer_snapshot ?? '—'}</span>
                          </div>
                        ) : null}

                        <div className="mt-2.5 flex flex-wrap items-center justify-between gap-2">
                          <div className="flex gap-1.5" role="group" aria-label={`${it.label} 改对状态`}>
                            {ITEM_STATUS_OPTIONS.map((opt) => (
                              <button
                                key={opt.value}
                                type="button"
                                data-testid={`corr-item-status-${it.unit_id}-${opt.value}`}
                                onClick={() => {
                                  setSavedNotice(false)
                                  setDrafts((prev) => ({
                                    ...prev,
                                    [it.unit_id]: { ...draft, status: opt.value },
                                  }))
                                }}
                                className={`rounded border px-2 py-1 text-[11px] font-medium transition ${
                                  draft.status === opt.value
                                    ? opt.activeClass
                                    : 'border-slate-200 bg-white text-slate-600 hover:bg-slate-50'
                                }`}
                              >
                                {opt.label}
                              </button>
                            ))}
                          </div>
                          <Input
                            className="h-7 w-44 text-[11px]"
                            placeholder="批改备注（可选）"
                            value={draft.note}
                            onChange={(e) => {
                              setSavedNotice(false)
                              setDrafts((prev) => ({
                                ...prev,
                                [it.unit_id]: { ...draft, note: e.target.value },
                              }))
                            }}
                          />
                        </div>
                      </div>
                    )
                  })
                )}
              </div>

              {(data.removed_items.length > 0 || data.revision_history.length > 0) ? (
                <details className="rounded-lg border border-slate-200 bg-slate-50/70 p-3 text-xs">
                  <summary className="cursor-pointer font-medium text-slate-700">
                    历史记录（移出题目 {String(data.removed_items.length)} · 调整记录 {String(data.revision_history.length)} 次）
                  </summary>
                  <div className="mt-2 space-y-2">
                    {data.removed_items.length > 0 ? (
                      <div className="space-y-1">
                        <div className="text-[11px] font-medium text-slate-600">重新核分后移出的题目：</div>
                        {data.removed_items.map((rm) => (
                          <div key={rm.unit_id} className="rounded border border-slate-200 bg-white px-2.5 py-1.5 text-[11px] text-slate-600">
                            <span className="font-medium text-slate-800">{rm.label}</span>
                            {' · '}原分 {formatScoreNum(rm.score_snapshot)}/{formatScoreNum(rm.max_points_snapshot)}
                            {' · '}原改对态：{itemStatusText(rm.correction_status)}
                            {rm.removed_at_revision != null ? ` · 于第 ${String(rm.removed_at_revision)} 版移出` : ''}
                          </div>
                        ))}
                      </div>
                    ) : null}
                    <div className="space-y-1">
                      <div className="text-[11px] font-medium text-slate-600">题单调整记录：</div>
                      {data.revision_history.map((rev) => (
                        <div key={rev.snapshot_version} className="text-[11px] text-slate-500">
                          第 {String(rev.snapshot_version)} 版（{rev.action === 'created' ? '首次布置' : '核分同步'}）
                          · 试卷第 {String(rev.source_paper_revision)} 次核对
                          {rev.created_at ? ` · ${rev.created_at.slice(0, 16).replace('T', ' ')}` : ''}
                        </div>
                      ))}
                    </div>
                  </div>
                </details>
              ) : null}
            </>
          ) : null}
        </div>

        {isCurrentTargetLoaded && data && data.items.length > 0 ? (
          <div className="flex items-center justify-between border-t border-slate-200 bg-slate-50 px-6 py-3">
            <span className="text-xs text-slate-500">
              {dirtyItems.length > 0 ? `已修改 ${String(dirtyItems.length)} 道题` : '未改动'}
            </span>
            <Button
              type="button"
              size="sm"
              disabled={!isCurrentTargetLoaded || dirtyItems.length === 0 || saving}
              onClick={handleSave}
              data-testid="corr-item-save-btn"
            >
              {saving ? <Loader2 className="mr-1 h-3.5 w-3.5 animate-spin" /> : null}
              保存逐题改对状态
            </Button>
          </div>
        ) : null}
      </SheetContent>
    </Sheet>
  )
}
