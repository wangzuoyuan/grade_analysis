'use client'

/**
 * 个人逐题失分明细侧栏插槽（D6 / #22 交付给 E1 / #24 复用）。
 *
 * - 根节点声明 data-slot="student-item-detail-slot"，供班级矩阵与后续 E1/学生档案复用；
 * - 仅呈现经核实的客观得分、满分、失分、页码、已确认考点、本人作答、参考答案与排除原因；
 * - 严禁根据失分直接推断学生错因；
 * - 对无 identity_id 的暂缓行（held）提供客观核对提示，不静默报错。
 */

import { useEffect, useRef, useState, type ReactNode } from 'react'
import { AlertCircle, ArrowUpRight, Loader2 } from 'lucide-react'

import { apiErrorMessage } from '@/components/link/error-text'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from '@/components/ui/sheet'
import {
  fetchStudentPaperDetail,
  formatScoreNum,
  formatScoreRate,
  type ItemDetailCategory,
  type StudentPaperDetailResponse,
} from '@/lib/item-stats-api'
import {
  fetchStudentHomeworkStatus,
  type StudentHomeworkStatusResponse,
} from '@/lib/homework-kp-link-api'

export type StudentDetailCategoryFilter = 'lost' | 'all' | ItemDetailCategory

export interface StudentItemDetailSlotProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  paperVersionId: number | null
  identityId: number | null
  studentNameHint?: string | null
  classLabelHint?: string | null
  heldNotes?: string[]
  academicYearId?: number | null
  subject?: string | null
  teachingClassId?: number | null
  /** 默认进入的分类标签（默认 'lost' 聚焦个人失分题清单，可切全部/各类明细）。 */
  defaultCategory?: StudentDetailCategoryFilter
  /** 上层重新核分或刷新时递增，保证打开中的侧栏立即同步最新修订版本。 */
  refreshKey?: number
  /** 通知宿主跳回/高亮讲评表与矩阵中的对应题目（返回保留原筛选）。 */
  onJumpToUnit?: (unitId: string) => void
  /** 预留给 E2 (#25) 注入「布置订正」等扩展动作插槽。 */
  renderFooterActions?: (detail: StudentPaperDetailResponse) => ReactNode
}

const CATEGORY_TABS: Array<{ key: StudentDetailCategoryFilter; label: string }> = [
  { key: 'lost', label: '失分题' },
  { key: 'all', label: '全部' },
  { key: 'zero', label: '零分' },
  { key: 'partial', label: '部分得分' },
  { key: 'group_loss', label: '整组失分' },
  { key: 'full', label: '满分' },
  { key: 'indeterminable', label: '不可判断' },
]

const CATEGORY_BADGE: Record<
  ItemDetailCategory,
  { label: string; className: string }
> = {
  zero: { label: '零分', className: 'border-rose-200 bg-rose-50 text-rose-700' },
  partial: { label: '部分得分', className: 'border-amber-200 bg-amber-50 text-amber-700' },
  group_loss: { label: '整组失分', className: 'border-orange-200 bg-orange-50 text-orange-700' },
  full: { label: '满分', className: 'border-emerald-200 bg-emerald-50 text-emerald-700' },
  indeterminable: { label: '不可判断', className: 'border-slate-200 bg-slate-50 text-slate-600' },
}

export function StudentItemDetailDrawer({
  open,
  onOpenChange,
  paperVersionId,
  identityId,
  studentNameHint,
  classLabelHint,
  heldNotes,
  academicYearId,
  subject,
  teachingClassId,
  defaultCategory = 'lost',
  refreshKey = 0,
  onJumpToUnit,
  renderFooterActions,
}: StudentItemDetailSlotProps) {
  const [detail, setDetail] = useState<StudentPaperDetailResponse | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [categoryFilter, setCategoryFilter] = useState<StudentDetailCategoryFilter>(defaultCategory)
  // E3 (#26) 按需查看该生实际应交考前练习批次（仅客观提交状态，不推断错因）
  const [hwStatusOpen, setHwStatusOpen] = useState(false)
  const [hwStatusLoading, setHwStatusLoading] = useState(false)
  const [hwStatusError, setHwStatusError] = useState<string | null>(null)
  const [hwStatusData, setHwStatusData] = useState<StudentHomeworkStatusResponse | null>(null)
  const hwStatusReqIdRef = useRef(0)

  useEffect(() => {
    if (!open) return
    setCategoryFilter(defaultCategory)
    hwStatusReqIdRef.current += 1
    setHwStatusOpen(false)
    setHwStatusLoading(false)
    setHwStatusData(null)
    setHwStatusError(null)
    if (paperVersionId == null || identityId == null) {
      setDetail(null)
      setError(null)
      setLoading(false)
      return
    }
    let active = true
    setLoading(true)
    setError(null)
    fetchStudentPaperDetail({
      paperVersionId,
      identityId,
      academicYearId,
      subject,
      teachingClassId,
    })
      .then((res) => {
        if (active) setDetail(res)
      })
      .catch((err) => {
        if (active) {
          setDetail(null)
          setError(apiErrorMessage(err))
        }
      })
      .finally(() => {
        if (active) setLoading(false)
      })
    return () => {
      active = false
      hwStatusReqIdRef.current += 1
    }
  }, [open, paperVersionId, identityId, academicYearId, subject, teachingClassId, defaultCategory, refreshKey])

  const visibleItems = (detail?.items ?? []).filter((item) => {
    if (categoryFilter === 'all') return true
    if (categoryFilter === 'lost') return item.is_lost
    return item.category === categoryFilter
  })

  async function handleToggleHwStatus() {
    if (hwStatusOpen) {
      setHwStatusOpen(false)
      return
    }
    setHwStatusOpen(true)
    if (paperVersionId == null || identityId == null || hwStatusData) return
    const reqId = ++hwStatusReqIdRef.current
    setHwStatusLoading(true)
    setHwStatusError(null)
    try {
      const res = await fetchStudentHomeworkStatus({
        paperVersionId,
        identityId,
        academicYearId,
        subject,
        teachingClassId,
      })
      if (hwStatusReqIdRef.current !== reqId) return
      setHwStatusData(res)
    } catch (err) {
      if (hwStatusReqIdRef.current !== reqId) return
      setHwStatusError(apiErrorMessage(err))
    } finally {
      if (hwStatusReqIdRef.current === reqId) {
        setHwStatusLoading(false)
      }
    }
  }

  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent
        side="right"
        className="flex w-full flex-col overflow-hidden p-0 sm:max-w-xl"
        data-slot="student-item-detail-slot"
      >
        <SheetHeader className="border-b border-slate-200 px-6 py-4 pr-12 text-left">
          <SheetTitle className="text-base font-semibold text-slate-900">
            {detail?.student.student_name ?? studentNameHint ?? '学生逐题明细'}
            {detail?.student.class_label ?? classLabelHint ? (
              <span className="ml-2 text-xs font-normal text-slate-500">
                {detail?.student.class_label ?? classLabelHint}
              </span>
            ) : null}
          </SheetTitle>
          <SheetDescription className="flex flex-wrap items-center gap-1.5 text-xs text-slate-500">
            {detail ? (
              <>
                <span>
                  {detail.paper_version.exam_name} · {detail.paper_version.paper_variant}
                </span>
                <span
                  className="inline-flex items-center rounded-md border border-slate-200 px-2.5 py-0.5 text-[10px] font-normal text-slate-900"
                  data-testid="student-detail-revision"
                >
                  v{String(detail.paper_version.version_no)} · r{String(detail.paper_version.revision_counter)}
                </span>
              </>
            ) : (
              '仅呈现经核实的客观得分与作答事实，不根据失分推断错因。'
            )}
          </SheetDescription>
        </SheetHeader>

        <div className="flex-1 space-y-4 overflow-y-auto px-6 py-4">
          {identityId == null ? (
            <div className="rounded-md border border-amber-200 bg-amber-50 p-3 text-xs text-amber-800">
              <div className="font-medium">该行尚未匹配名册身份（暂缓核对）</div>
              <p className="mt-1 text-amber-700">
                为防止同名/错人误归属，暂缓行不生成跨页个人清单，也不计入正式得分率分母。
              </p>
              {heldNotes && heldNotes.length > 0 ? (
                <ul className="mt-2 list-inside list-disc space-y-0.5 text-amber-700">
                  {heldNotes.map((n, idx) => (
                    <li key={idx}>{n}</li>
                  ))}
                </ul>
              ) : null}
            </div>
          ) : loading ? (
            <div className="flex items-center justify-center gap-2 py-12 text-sm text-slate-500">
              <Loader2 className="h-4 w-4 animate-spin" />
              正在加载个人逐题明细…
            </div>
          ) : error ? (
            <div className="flex items-start gap-2 rounded-md border border-rose-200 bg-rose-50 p-3 text-xs text-rose-700">
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
              <span>{error}</span>
            </div>
          ) : detail ? (
            <>
              <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
                <div className="rounded-md border border-slate-200 bg-slate-50 p-2.5">
                  <div className="text-[11px] text-slate-500">有效实得 / 满分</div>
                  <div className="mt-0.5 text-sm font-semibold tabular-nums text-slate-900">
                    {formatScoreNum(detail.summary.valid_score_sum)} / {formatScoreNum(detail.summary.effective_max_sum)}
                  </div>
                </div>
                <div className="rounded-md border border-slate-200 bg-slate-50 p-2.5">
                  <div className="text-[11px] text-slate-500">个人得分率</div>
                  <div className="mt-0.5 text-sm font-semibold tabular-nums text-slate-900">
                    {formatScoreRate(detail.summary.score_rate)}
                  </div>
                </div>
                <div className="rounded-md border border-slate-200 bg-slate-50 p-2.5">
                  <div className="text-[11px] text-slate-500">失分题数</div>
                  <div className="mt-0.5 text-sm font-semibold tabular-nums text-rose-600">
                    {String(detail.summary.lost_unit_count)} 题
                  </div>
                </div>
                <div className="rounded-md border border-slate-200 bg-slate-50 p-2.5">
                  <div className="text-[11px] text-slate-500">累计失分</div>
                  <div className="mt-0.5 text-sm font-semibold tabular-nums text-rose-600">
                    {formatScoreNum(detail.summary.loss_sum)}
                  </div>
                </div>
              </div>

              <div className="rounded-md border border-slate-200 bg-slate-50/70 px-3 py-2 text-[11px] text-slate-600">
                {detail.disclaimer}
              </div>

              <div className="flex flex-wrap gap-1.5">
                {CATEGORY_TABS.map((tab) => {
                  const count =
                    tab.key === 'all'
                      ? detail.items.length
                      : tab.key === 'lost'
                        ? detail.items.filter((x) => x.is_lost).length
                        : detail.items.filter((x) => x.category === tab.key).length
                  const active = categoryFilter === tab.key
                  return (
                    <button
                      key={tab.key}
                      type="button"
                      data-testid={`student-detail-tab-${tab.key}`}
                      onClick={() => setCategoryFilter(tab.key)}
                      className={`rounded-full border px-2.5 py-1 text-xs transition ${
                        active
                          ? 'border-slate-900 bg-slate-900 text-white'
                          : 'border-slate-200 bg-white text-slate-600 hover:bg-slate-50'
                      }`}
                    >
                      {tab.label} ({String(count)})
                    </button>
                  )
                })}
              </div>

              <div className="space-y-2.5">
                {visibleItems.length === 0 ? (
                  <div
                    className="rounded-md border border-dashed border-slate-200 px-4 py-8 text-center text-xs text-slate-500"
                    data-testid="student-detail-empty"
                  >
                    {categoryFilter === 'lost' ? (
                      detail.summary.valid_unit_count > 0 ? (
                        <span>
                          本卷已核实计分题全部满分，暂无失分题。可切换「全部」或「满分」查看逐题得分。
                        </span>
                      ) : (
                        <span>
                          本卷暂无可判定的失分题（可能为缺考、未录、未选做或满分未知）。可切换「全部」或「不可判断」查看具体排除原因。
                        </span>
                      )
                    ) : (
                      <span>当前筛选分类下暂无题目。</span>
                    )}
                  </div>
                ) : (
                  visibleItems.map((it) => {
                    const badge = CATEGORY_BADGE[it.category]
                    const questionNoText = it.question_no
                      ? `${it.question_no}${it.sub_no ? `(${it.sub_no})` : ''}`
                      : null
                    const kpList = [it.primary_kp, ...(it.secondary_kps ?? [])].filter(Boolean) as string[]
                    return (
                      <div
                        key={it.unit_id}
                        data-testid={`student-detail-item-${it.unit_id}`}
                        className="rounded-md border border-slate-200 bg-white p-3 text-xs"
                      >
                        <div className="flex flex-wrap items-start justify-between gap-2">
                          <div className="min-w-0">
                            <div className="flex flex-wrap items-center gap-1.5">
                              <span className="font-medium text-slate-900">{it.label}</span>
                              {questionNoText && questionNoText !== it.label ? (
                                <span className="text-[11px] text-slate-500">
                                  题号 {questionNoText}
                                </span>
                              ) : null}
                              {it.unit_kind === 'group_whole' ? (
                                <Badge variant="secondary" className="text-[10px]">
                                  整组
                                </Badge>
                              ) : null}
                              {it.scoring_mode !== 'regular' ? (
                                <Badge variant="outline" className="text-[10px]">
                                  {it.scoring_mode_label}
                                </Badge>
                              ) : null}
                              <span
                                className={`inline-flex rounded-full border px-1.5 py-0.5 text-[10px] font-medium ${badge.className}`}
                              >
                                {badge.label}
                              </span>
                            </div>
                            <div className="mt-1 flex flex-wrap gap-x-3 gap-y-0.5 text-[11px] text-slate-500">
                              {it.page_label ? (
                                <span>页码：{it.page_label}</span>
                              ) : it.paper_path ? (
                                <span>卷面：{it.paper_path}</span>
                              ) : null}
                              {it.page_label && it.paper_path && it.paper_path !== it.page_label ? (
                                <span>位置：{it.paper_path}</span>
                              ) : null}
                              <span>
                                考点：{kpList.length > 0 ? kpList.join(' / ') : '未标考点'}
                              </span>
                              {it.class_score_rate != null ? (
                                <span>班级得分率：{formatScoreRate(it.class_score_rate)}</span>
                              ) : null}
                            </div>
                            {it.unit_kind === 'group_whole' ? (
                              <div className="mt-1 text-[11px] text-slate-500">
                                {it.member_labels && it.member_labels.length > 0
                                  ? `含子项：${it.member_labels.join('、')} · `
                                  : ''}
                                仅按已确认整组满分计入一次，不拆分推断各分问错因
                              </div>
                            ) : null}
                          </div>
                          <div className="text-right tabular-nums">
                            <div className="font-semibold text-slate-900">
                              {it.status === 'valid' ? formatScoreNum(it.score) : it.status_label}
                              <span className="text-slate-400">
                                {' '}
                                / {it.max_points != null ? formatScoreNum(it.max_points) : '未知'}
                              </span>
                            </div>
                            {it.is_lost && it.loss != null ? (
                              <div className="text-[11px] text-rose-600">
                                失 {formatScoreNum(it.loss)} 分
                              </div>
                            ) : null}
                          </div>
                        </div>

                        {(it.raw_answer || it.reference_answer) ? (
                          <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 rounded bg-slate-50 px-2.5 py-1.5 text-[11px] text-slate-700">
                            <span>本人作答：{it.raw_answer ?? '—'}</span>
                            <span>参考答案：{it.reference_answer ?? '—'}</span>
                          </div>
                        ) : null}

                        {it.status_reason || it.rate_reason ? (
                          <div className="mt-1.5 text-[11px] text-slate-500">
                            {it.status_reason ?? it.rate_reason}
                          </div>
                        ) : null}

                        {it.max_points_evidence || it.max_points_source_label ? (
                          <div className="mt-1 text-[11px] text-slate-400">
                            分值依据：{it.max_points_source_label ?? '未知'}
                            {it.max_points_evidence ? ` · ${it.max_points_evidence}` : ''}
                          </div>
                        ) : null}

                        {onJumpToUnit ? (
                          <div className="mt-2 flex justify-end">
                            <Button
                              size="sm"
                              variant="ghost"
                              className="h-6 px-2 text-[11px] text-slate-600"
                              onClick={() => {
                                onJumpToUnit(it.unit_id)
                                onOpenChange(false)
                              }}
                            >
                              跳回该题
                              <ArrowUpRight className="ml-0.5 h-3 w-3" />
                            </Button>
                          </div>
                        ) : null}
                      </div>
                    )
                  })
                )}
              </div>

              {/* E3 (#26)：按需展开考前相关练习（仅实际应交与客观提交状态） */}
              {paperVersionId != null && identityId != null ? (
                <div
                  className="mt-4 rounded-md border border-slate-200 bg-slate-50/70 p-3 text-xs"
                  data-slot="student-drawer-homework-status"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-medium text-slate-800">
                      考前相关练习（仅实际应交与提交状态）
                    </span>
                    <Button
                      size="sm"
                      variant="outline"
                      className="h-6 px-2 text-[11px]"
                      onClick={handleToggleHwStatus}
                      data-testid="student-drawer-hw-toggle"
                    >
                      {hwStatusOpen ? '收起' : '查看应交批次'}
                    </Button>
                  </div>
                  {hwStatusOpen ? (
                    <div className="mt-2 space-y-2">
                      {hwStatusLoading ? (
                        <div className="flex items-center gap-1.5 text-[11px] text-slate-500">
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                          正在加载实际应交批次…
                        </div>
                      ) : hwStatusError ? (
                        <div className="text-[11px] text-rose-700">{hwStatusError}</div>
                      ) : hwStatusData ? (
                        <>
                          <div className="rounded bg-white px-2 py-1.5 text-[11px] text-slate-600">
                            {hwStatusData.disclaimer}
                          </div>
                          {hwStatusData.batches.length === 0 ? (
                            <div className="text-[11px] text-slate-500">
                              当前窗口内无该生实际应交的已确认考前练习批次。
                            </div>
                          ) : (
                            hwStatusData.batches.map((b) => (
                              <div
                                key={b.assignment_id}
                                className="rounded border border-slate-200 bg-white px-2.5 py-2 text-[11px]"
                              >
                                <div className="flex items-center justify-between gap-2">
                                  <span className="font-medium text-slate-900">
                                    {b.content || `批次 #${String(b.assignment_id)}`}
                                  </span>
                                  <Badge
                                    variant={
                                      b.submission_status === 'missing'
                                        ? 'destructive'
                                        : b.submission_status === 'excused'
                                          ? 'warning'
                                          : 'outline'
                                    }
                                    className="text-[10px]"
                                  >
                                    {b.submission_status_label}
                                  </Badge>
                                </div>
                                <div className="mt-0.5 text-slate-500">
                                  布置 {b.assigned_date} · 截止 {b.due_date ?? '未知'}
                                  {b.attendance_note ? ` · 出勤：${b.attendance_note}` : ''}
                                </div>
                              </div>
                            ))
                          )}
                        </>
                      ) : null}
                    </div>
                  ) : null}
                </div>
              ) : null}
            </>
          ) : null}
        </div>

        {detail && renderFooterActions ? (
          <div className="border-t border-slate-200 bg-slate-50 px-6 py-3">
            {renderFooterActions(detail)}
          </div>
        ) : null}
      </SheetContent>
    </Sheet>
  )
}
