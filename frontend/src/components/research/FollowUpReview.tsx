'use client'
import {useEffect, useRef, useState} from 'react'
import Link from 'next/link'
import {patchFollowUp, patchNote, type WorkspaceMode} from '@/lib/api-v1'
import {outcomeStatusLabel} from '@/lib/attention-queue'
import {
  notifyFollowUpChanged,
  subscribeFollowUpChanged,
  type FollowUpFilterKey,
} from '@/lib/follow-up-sync'
import {Table, TableBody, TableCell, TableHead, TableHeader, TableRow} from '@/components/ui/table'
import {FOLLOW_UPS_ENDPOINT, TEACHING_FOLLOW_UPS_ENDPOINT, researchGet, formatValue, formatChange, profileHref, type FollowUps, type ScopeQuery, type FollowUpRecord} from './focus-api'

const pendingLabels: Record<string, string> = {
  no_target_metric: '未设定复查目标，请在学生档案中补充。',
  reminder_only: '普通提醒（未绑定成绩指标），请按跟进事项核对处理。',
  no_baseline: '缺少起始成绩，请在学生档案中核对或补填。',
  baseline_incomparable: '起始成绩与目标指标类型不一致，请核对后再复查。',
  no_comparable_exam: '开始跟进之后尚无可比考试，或相关学科缺考／缺指标。',
  not_due_yet: '尚未到复查日，也没有新的可比考试。',
  transferred_out: '已离班，保留跟进记录供查阅。',
  unsupported_metric: '原目标不适用于当前学段，请在学生档案中核对。',
}

const scheduleBadgeMeta: Record<string, {label: string; className: string}> = {
  overdue: {label: '已逾期', className: 'bg-rose-50 text-rose-700 border-rose-200'},
  today: {label: '今天到期', className: 'bg-amber-50 text-amber-800 border-amber-200'},
  next_7d: {label: '未来 7 天', className: 'bg-sky-50 text-brand-700 border-sky-200'},
  later: {label: '7 天之后', className: 'bg-slate-50 text-slate-600 border-slate-200'},
  undated: {label: '未设复查日', className: 'bg-slate-50 text-slate-500 border-slate-200'},
}

function ReviewValues({record}: {record: FollowUpRecord}) {
  const c = record.contrast
  if (c.results?.length) return <div className="space-y-3">{c.results.map(result => <div key={result.metric} className="border-b border-slate-100 pb-2 last:border-0">
    <p className="mb-1 text-xs font-medium">
      {result.metric?.replace('subject_grade:', '').replace('subject:', '').replace('total:', '')} · {result.target_status === 'open' ? '进行中' : result.target_status === 'done' ? '已关闭' : '不再跟进'}
      {result.outcome_status ? ` · ${outcomeStatusLabel(result.outcome_status)}` : ''}
    </p>
    {result.classroom_evidence ? <p className="mb-1 text-xs text-emerald-700">课堂表现：{result.classroom_evidence}</p> : null}
    {result.result_note ? <p className="mb-1 text-xs text-slate-600">复查记录：{result.result_note}</p> : null}
    <ReviewValues record={{...record, contrast: {...result, results: undefined, note: result.note ?? ''}}}/>
  </div>)}</div>
  if (c.status !== 'ready') return <div>
    <span className="rounded bg-slate-100 px-2 py-1 text-xs text-slate-600">暂不可评价</span>
    <p className="mt-2 max-w-sm text-xs leading-5 text-slate-500">{pendingLabels[c.reason ?? ''] ?? '暂无足够对比数据，请查看学生档案中的复查详情。'}</p>
  </div>
  const factor = c.unit === 'percentile' ? 100 : 1
  return <div className="space-y-2">
    <p className="font-medium">{formatValue(c.baseline!.value * factor, c.unit!)} → {formatValue(c.latest!.value * factor, c.unit!)}</p>
    <p className="text-xs text-slate-500">起始：{c.baseline!.exam_name ?? '教师手填'} · {c.baseline!.exam_date ?? '未填写日期'}</p>
    <p className="text-xs text-slate-500">新结果：{c.latest!.exam_name} · {c.latest!.exam_date}</p>
    <p className="text-xs font-medium text-brand-700">{formatChange(c.change!.value * factor, c.unit!)}</p>
  </div>
}
export function FollowUpReview({
  mode = 'homeroom',
  scopeQ,
  initialFilter = 'actionable',
  onFilterChange,
}: {
  mode?: WorkspaceMode
  scopeQ: ScopeQuery
  initialFilter?: FollowUpFilterKey
  onFilterChange?: (next: FollowUpFilterKey) => void
}) {
  const [data, setData] = useState<FollowUps | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [actionError, setActionError] = useState<string | null>(null)
  const [busyId, setBusyId] = useState<number | null>(null)
  const [filter, setFilter] = useState<FollowUpFilterKey>(initialFilter)
  const [reload, setReload] = useState(0)
  const seq = useRef(0)

  useEffect(() => {
    setFilter(initialFilter)
  }, [initialFilter])

  useEffect(() => {
    return subscribeFollowUpChanged(() => {
      setReload((r) => r + 1)
    })
  }, [])

  function changeFilter(next: FollowUpFilterKey) {
    setFilter(next)
    onFilterChange?.(next)
  }

  useEffect(() => {
    const current = ++seq.current
    const abort = new AbortController()
    setData(null); setError(null)
    const req = mode === 'teaching'
      ? researchGet<FollowUps>(TEACHING_FOLLOW_UPS_ENDPOINT, {...scopeQ, filter}, abort.signal)
      : researchGet<FollowUps>(FOLLOW_UPS_ENDPOINT, {...scopeQ, filter}, abort.signal)
    req.then(result => {
      if (current === seq.current) setData(result)
    }).catch(reason => {
      if (!abort.signal.aborted && current === seq.current) setError(reason instanceof Error ? reason.message : '复查加载失败')
    })
    return () => {seq.current += 1; abort.abort()}
  }, [filter, scopeQ.academic_year_id, scopeQ.class_id, reload, mode, scopeQ.teaching_class_id, scopeQ.subject])

  async function toggleRecordStatus(record: FollowUpRecord) {
    if (busyId != null) return
    const isOpen = record.record_status === 'open'
    setBusyId(record.id)
    setActionError(null)
    try {
      if (record.record_kind === 'reminder') {
        await patchNote(mode, record.id, {follow_up_done: isOpen ? 1 : 0}, scopeQ)
      } else {
        await patchFollowUp(mode, record.id, {status: isOpen ? 'done' : 'open'}, scopeQ)
      }
      notifyFollowUpChanged()
      setReload((r) => r + 1)
    } catch (err) {
      setActionError(err instanceof Error ? err.message : '状态更新失败，请重试')
    } finally {
      setBusyId(null)
    }
  }

  const counts = data?.counts
  const records = data?.records ?? []
  const dueCount = counts?.due_n ?? data?.summary.due_n ?? 0
  const dueReadyCount = counts?.due_ready_n ?? 0
  const duePendingCount = counts?.due_pending_n ?? 0
  const openCount = counts?.open_n ?? (data ? data.summary.ready_n + data.summary.pending_n : 0)

  const primaryFilters: Array<[FollowUpFilterKey, string, number | undefined]> = [
    ['due', '到期未关闭', dueCount],
    ['due_ready', '到期·已有新结果', dueReadyCount],
    ['due_pending', '到期·暂不可评', duePendingCount],
    ['overdue', '已逾期', counts?.overdue_n],
    ['today', '今天到期', counts?.today_n],
    ['next_7d', '未来 7 天', counts?.next_7d_n],
    ['undated', '未设复查日', counts?.undated_n],
    ['actionable', '到期／有新结果', counts?.actionable_n],
    ['open', '全部未关闭', openCount],
    ['closed', '已关闭', counts?.closed_n],
    ['all', '全部记录', counts?.total_n ?? data?.summary.total_n],
  ]

  return <div className="space-y-4" data-testid="follow-up-review">
    <p className="text-sm leading-6 text-slate-500">每条跟进共用开始日期，各跟踪目标分别与各自的起始成绩对比；普通提醒与跟进记录不重复计数，是否已关闭和成绩是否变化分开显示。</p>
    {actionError ? <div role="alert" className="rounded-lg bg-rose-50 px-3 py-2 text-xs text-rose-700">{actionError}</div> : null}
    {error ? <div role="alert" className="rounded-lg bg-amber-50 p-4 text-sm text-amber-800">{error}<button onClick={() => setReload(r => r + 1)} className="ml-3 underline">重试</button></div> : !data ? <p role="status" className="py-6 text-sm text-slate-500">正在读取跟进记录…</p> : <>
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        {([
          ['due', '到期未关闭', dueCount],
          ['due_ready', '到期·已有新结果', dueReadyCount],
          ['due_pending', '到期·暂不可评', duePendingCount],
          ['open', '全部未关闭', openCount],
        ] as Array<[FollowUpFilterKey, string, number]>).map(([key, label, value]) => (
          <button
            key={key}
            type="button"
            data-testid={`review-kpi-${key}`}
            onClick={() => changeFilter(key)}
            aria-pressed={filter === key}
            className={`rounded-xl border px-4 py-3 text-left transition-colors ${filter === key ? 'border-brand-500 bg-sky-50/70' : 'border-slate-100 hover:border-slate-200 hover:bg-slate-50/60'}`}
          >
            <p className="text-xs text-slate-500">{label}</p>
            <p className="mt-1 text-2xl font-semibold tabular-nums">{value}<span className="ml-1 text-xs font-normal text-slate-500">条</span></p>
          </button>
        ))}
      </div>
      {data.units ? (
        <div data-testid="review-units-bar" className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded-lg bg-slate-50 px-3 py-2 text-xs text-slate-600">
          <span>统计明细（不重复计数）：普通提醒 {data.units.reminders.open_n}/{data.units.reminders.total_n} 条</span>
          <span>· 干预记录 {data.units.interventions.open_n}/{data.units.interventions.total_n} 条</span>
          <span>· 子目标 {data.units.targets.open_n}/{data.units.targets.total_n} 项</span>
          <span>· 涉及 {data.units.persons.open_n} 人</span>
          <span className="ml-auto text-slate-400">参考日 {data.as_of}{data.timezone ? `（${data.timezone}）` : ''}</span>
        </div>
      ) : null}
      <div className="flex flex-wrap items-center gap-2" aria-label="跟进记录筛选">
        {primaryFilters.map(([value, label, count]) => (
          <button
            key={value}
            type="button"
            data-testid={`review-filter-${value}`}
            onClick={() => changeFilter(value)}
            aria-pressed={filter === value}
            className={`rounded-full px-3 py-1.5 text-xs ${filter === value ? 'bg-brand-600 text-white' : 'bg-slate-100 text-slate-600 hover:bg-slate-200/70'}`}
          >
            {label}{typeof count === 'number' ? ` ${count}` : ''}
          </button>
        ))}
        <span className="mx-1 text-xs text-slate-300">|</span>
        <button
          type="button"
          data-testid="review-filter-past_7d_due"
          onClick={() => changeFilter('past_7d_due')}
          aria-pressed={filter === 'past_7d_due'}
          title="独立回顾筛选（过去 7 天内到期的未关闭记录，不与已逾期/今天/未来 7 天重复合计）"
          className={`rounded-full border border-dashed px-3 py-1.5 text-xs ${filter === 'past_7d_due' ? 'border-brand-600 bg-brand-600 text-white' : 'border-slate-300 bg-white text-slate-600 hover:bg-slate-50'}`}
        >
          独立回顾·过去 7 天到期{typeof counts?.past_7d_due_n === 'number' ? ` ${counts.past_7d_due_n}` : ''}
        </button>
        <button type="button" onClick={() => setReload(r => r + 1)} className="ml-auto text-xs text-brand-700 hover:underline">刷新复查结果</button>
      </div>
      {records.length === 0 ? <div className="rounded-lg border border-dashed border-sky-200 bg-sky-50/50 p-6 text-sm text-slate-500">{(counts?.total_n ?? data.summary.total_n) === 0 ? '暂无已建档的跟进。可以在学生档案中记录问题、措施和复查目标。' : '当前筛选下暂无记录，可查看全部未关闭或全部记录。'}<Link href={scopeQ.academic_year_id || scopeQ.class_id ? `/homeroom/profile?${new URLSearchParams({...(scopeQ.academic_year_id ? {academic_year_id: String(scopeQ.academic_year_id)} : {}), ...(scopeQ.class_id ? {class_id: String(scopeQ.class_id)} : {})}).toString()}` : '/homeroom/profile'} className="mt-3 block text-brand-700 hover:underline">前往学生档案</Link></div> : <Table>
        <TableHeader><TableRow><TableHead>学生与关注问题</TableHead><TableHead>措施与时间</TableHead><TableHead>目标与最新变化</TableHead><TableHead>记录状态</TableHead><TableHead>操作</TableHead></TableRow></TableHeader>
        <TableBody>{records.map(record => {
          const scheduleMeta = scheduleBadgeMeta[record.schedule_bucket ?? (record.due ? 'overdue' : 'undated')]
          return <TableRow key={record.id} data-testid="review-record-row" data-record-id={record.id}>
          <TableCell className="min-w-[130px] align-top">
            <div className="flex flex-wrap items-center gap-1.5">
              {record.in_current_roster ? <Link href={mode === 'teaching' ? profileHref(record.person_id, scopeQ, mode) : profileHref(record.person_id, scopeQ)} className="font-semibold text-brand-700 hover:underline">{record.name ?? `学生 ${record.person_id}`}</Link> : <span className="font-semibold text-slate-600">{record.name ?? `学生 ${record.person_id}`}</span>}
              <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] text-slate-600">{record.record_kind === 'reminder' ? '普通提醒' : '干预记录'}</span>
            </div>
            <p className="mt-1 text-xs text-slate-500">{record.problem || record.follow_up || record.content || '未填写关注问题'}</p>
            <p className="mt-2 text-xs text-slate-400">{record.subject || '未限定学科'} · #{record.id}</p>
          </TableCell>
          <TableCell className="min-w-[145px] align-top">
            <p className="text-sm">{record.measures || record.follow_up || '未填写措施'}</p>
            <p className="mt-2 text-xs text-slate-500">开始：{record.start_date}</p>
            <p className="mt-1 flex flex-wrap items-center gap-1.5 text-xs text-slate-500">
              <span>复查：{record.review_date || '未设定'}</span>
              {record.record_status === 'open' && scheduleMeta ? (
                <span className={`rounded border px-1.5 py-0.5 text-[10px] font-medium ${scheduleMeta.className}`}>{scheduleMeta.label}</span>
              ) : null}
            </p>
          </TableCell>
          <TableCell className="min-w-[190px] align-top"><p className="mb-2 text-xs text-slate-500">{record.targets?.length ? `${record.targets.filter(t => t.status !== 'open').length}/${record.targets.length} 项已结束` : record.metric_label}</p><ReviewValues record={record}/></TableCell>
          <TableCell className="min-w-[110px] align-top"><span className="rounded bg-slate-100 px-2 py-1 text-xs text-slate-600">{record.record_status === 'open' ? '跟进中' : record.record_status === 'done' ? '教师已关闭' : '教师已取消'}</span>{record.record_status === 'open' && record.due && <p className="mt-2 text-xs font-medium text-amber-700">{record.due_today ? '今天到期复查' : '已到计划复查日'}</p>}<p className="mt-2 text-xs text-slate-500">{record.contrast.status === 'ready' ? '已有最新对比' : (record.contrast.reason === 'not_due_yet' || record.contrast.reason === 'no_comparable_exam') ? '等待新考试或课堂表现' : '暂无法对比'}</p></TableCell>
          <TableCell className="min-w-[100px] align-top space-y-2">
            {record.in_current_roster ? (
              <button
                type="button"
                data-testid={`review-toggle-status-${record.id}`}
                disabled={busyId === record.id}
                onClick={() => void toggleRecordStatus(record)}
                className="block rounded-md border border-slate-200 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
              >
                {busyId === record.id ? '处理中…' : record.record_status === 'open' ? '结案关闭' : '重新打开'}
              </button>
            ) : null}
            {record.in_current_roster ? <Link href={mode === 'teaching' ? profileHref(record.person_id, scopeQ, mode) : profileHref(record.person_id, scopeQ)} className="block text-xs font-medium text-brand-700 hover:underline">查看／记录观察</Link> : <span className="text-xs text-slate-500">已离班，保留记录</span>}
          </TableCell>
        </TableRow>})}</TableBody>
      </Table>}
      <p className="text-xs leading-5 text-slate-400">“到期”与“有可比结果”可能重叠，按记录计数，不按人数；“过去 7 天到期”仅作独立回顾筛选，不与已逾期、今天、未来 7 天重复合计。系统提供事实对照，由教师判断是否继续跟进。</p>
    </>}
  </div>
}
