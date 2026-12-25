'use client'
import {useEffect, useMemo, useRef, useState} from 'react'
import {usePathname, useRouter, useSearchParams} from 'next/navigation'
import {FlaskConical, AlertTriangle} from 'lucide-react'
import {useWorkspace} from '@/lib/workspace'
import {
  parseFollowUpFilter,
  parsePositiveInt,
  resolveHomeroomUrlScope,
  type FollowUpFilterKey,
} from '@/lib/follow-up-sync'
import {Card, CardContent, CardDescription, CardHeader, CardTitle} from '@/components/ui/card'
import {FocusResults} from './FocusResults'
import {FollowUpReview} from './FollowUpReview'
import {AlertEffectiveness} from './AlertEffectiveness'
import {CorrelationCard} from '@/components/homework/CorrelationCard'
import {ClassCorrelationCard} from '@/components/homework/ClassCorrelationCard'
import {homeworkDomainNote, homeworkScopeQuery} from '@/components/homework/shared'
import {
  COHORTS_ENDPOINT,
  OUTCOME_ENDPOINT,
  TEACHING_COHORTS_ENDPOINT,
  TEACHING_OUTCOME_ENDPOINT,
  researchGet,
  type FocusCohorts,
  type FocusOutcome,
} from './focus-api'

// 关注问题的展示名：11 个历史类型名只作筛选的兼容口径（A5 / #7），优先用后端
// cohorts 给的 type_label（事实口径名称），拿不到时用本地兜底文案。
const PROBLEM_LABELS: Record<string,string> = {
  明显偏科型: '相对偏弱', 持续下滑型: '持续下降', 短期下滑型: '短期下降', 临界下滑型: '临界段 + 下降',
  稳定临界型: '临界段 + 稳定', 临界上升型: '临界段 + 进步', 作业风险型: '作业异常', 综合风险型: '多项风险（历史口径）',
  持续进步型: '持续进步', 稳定优秀型: '高分段 + 稳定', 高位波动型: '高分段 + 波动',
}
export function problemLabel(problem: string, cohorts: FocusCohorts['cohorts']): string {
  return cohorts.find(c => c.type_name === problem)?.type_label ?? PROBLEM_LABELS[problem] ?? problem
}
const TEACHING_PROBLEM_LABELS: Record<string, string> = {
  持续下滑: '持续下滑',
  明显下滑: '明显下滑',
  作业风险型: '作业缺交',
  持续需要支持: '持续需要支持',
}
const selectClass = 'h-10 w-full rounded-lg border border-slate-200 bg-white pl-3 text-sm text-slate-700'
export function defaultMetric(problem: string, data: FocusCohorts): string {
  if (problem === '明显偏科型') return 'problem:imbalance'
  if (problem === '作业风险型') return 'problem:homework'
  return data.metric_options.find(m => m.value === 'total:主三门')?.value ?? data.metric_options[0]?.value ?? ''
}
function examValueKey(exam: { exam_name: string; exam_key?: string }): string {
  return exam.exam_key ?? exam.exam_name
}
function examDisplayLabel(exam: { exam_name: string; exam_date: string | null }): string {
  return exam.exam_date ? `${exam.exam_name}（${exam.exam_date}）` : exam.exam_name
}
export function LimitationBanner() {
  return <div data-testid="research-limitations" className="flex items-center gap-2 rounded-lg border border-amber-200 bg-amber-50/70 px-3 py-2 text-xs leading-5 text-amber-800">
    <AlertTriangle className="h-4 w-4 shrink-0"/>前后变化用于回看与跟进，不能证明某项措施有效或无效。
  </div>
}
export function ResearchView() {
  const router = useRouter()
  const pathname = usePathname()
  const searchParams = useSearchParams()
  const {mode, filter, setFilter, scope, scopeError, generation} = useWorkspace()
  const urlTab = searchParams.get('tab') === 'reviews' ? 'reviews' : searchParams.get('tab') === 'alerts' ? 'alerts' : searchParams.get('tab') === 'correlation' ? 'correlation' : 'focus'
  const urlFilter = parseFollowUpFilter(searchParams.get('filter'), 'actionable')
  const urlAcademicYearId = parsePositiveInt(searchParams.get('academic_year_id'))
  const urlClassId = parsePositiveInt(searchParams.get('class_id'))
  const resolvedUrlScope = useMemo(
    () => resolveHomeroomUrlScope(filter, urlAcademicYearId, urlClassId),
    [filter.academic_year_id, filter.class_id, filter.term_id, urlAcademicYearId, urlClassId],
  )
  const academicYearId = resolvedUrlScope.academic_year_id
  const classId = resolvedUrlScope.class_id
  const teachingClassId = typeof filter.teaching_class_id === 'number' ? filter.teaching_class_id : undefined
  const teachingSubject = scope?.subject ?? undefined
  const scopeQ = useMemo(
    () =>
      mode === 'teaching'
        ? { academic_year_id: academicYearId, teaching_class_id: teachingClassId, subject: teachingSubject }
        : { academic_year_id: academicYearId, class_id: classId },
    [mode, academicYearId, classId, teachingClassId, teachingSubject],
  )
  const problemLabels = mode === 'teaching' ? TEACHING_PROBLEM_LABELS : PROBLEM_LABELS
  const cohortsEndpoint = mode === 'teaching' ? TEACHING_COHORTS_ENDPOINT : COHORTS_ENDPOINT
  const outcomeEndpoint = mode === 'teaching' ? TEACHING_OUTCOME_ENDPOINT : OUTCOME_ENDPOINT
  const lastSyncedUrlScopeRef = useRef<string>('')
  useEffect(() => {
    if (mode !== 'homeroom') return
    if (urlAcademicYearId === undefined && urlClassId === undefined) return
    const key = `${urlAcademicYearId ?? ''}:${urlClassId ?? ''}`
    if (lastSyncedUrlScopeRef.current === key) return
    if (resolvedUrlScope.filterPatch) {
      setFilter(resolvedUrlScope.filterPatch)
    } else {
      lastSyncedUrlScopeRef.current = key
    }
  }, [mode, urlAcademicYearId, urlClassId, resolvedUrlScope.filterPatch, setFilter])
  const [tab, setTab] = useState<'focus'|'reviews'|'alerts'|'correlation'>(urlTab)
  useEffect(() => {
    setTab(urlTab)
  }, [urlTab])
  function selectTab(next: 'focus' | 'reviews' | 'alerts' | 'correlation') {
    setTab(next)
    const params = new URLSearchParams(searchParams.toString())
    if (next === 'reviews') {
      params.set('tab', 'reviews')
      if (!params.get('filter')) params.set('filter', urlFilter)
    } else if (next === 'alerts' || next === 'correlation') {
      params.set('tab', next)
      params.delete('filter')
    } else {
      params.delete('tab')
      params.delete('filter')
    }
    const qs = params.toString()
    router.replace(qs ? `${pathname}?${qs}` : pathname, {scroll: false})
  }
  function updateReviewFilter(nextFilter: FollowUpFilterKey) {
    const params = new URLSearchParams(searchParams.toString())
    params.set('tab', 'reviews')
    params.set('filter', nextFilter)
    if (typeof academicYearId === 'number') params.set('academic_year_id', String(academicYearId))
    if (typeof classId === 'number') params.set('class_id', String(classId))
    router.replace(`${pathname}?${params.toString()}`, {scroll: false})
  }
  const [data, setData] = useState<FocusCohorts | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [basis, setBasis] = useState('exam_anchor')
  const [problem, setProblem] = useState(mode === 'teaching' ? '明显下滑' : '明显偏科型')
  const [fromExam, setFromExam] = useState('')
  const [toExam, setToExam] = useState('')
  const [metric, setMetric] = useState('problem:imbalance')
  const [outcome, setOutcome] = useState<FocusOutcome | null>(null)
  const [outcomeError, setOutcomeError] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)
  const [reload, setReload] = useState(0)
  const seq = useRef(0)
  const outcomeReqRef = useRef(0)
  const abortOutcome = useRef<AbortController | null>(null)
  function resetOutcome() {
    outcomeReqRef.current += 1
    abortOutcome.current?.abort()
    setOutcome(null); setOutcomeError(null); setLoading(false)
  }
  useEffect(() => {
    const current = ++seq.current
    const abort = new AbortController()
    setData(null); setError(null); resetOutcome()
    if (!scopeQ || !scope || scopeError) return
    researchGet<FocusCohorts>(cohortsEndpoint, scopeQ, abort.signal).then(result => {
      if (current !== seq.current) return
      setData(result)
      const exams = result.exams
      const endKey = exams[0] ? examValueKey(exams[0]) : ''
      const defaultProb = mode === 'teaching' ? '明显下滑' : '明显偏科型'
      // B3 (#10): 默认按起点考试固定名单；无历史日期可用时才回退当前名单。
      const historicalAny = result.cohorts.find(
        c => (c.exam_key ?? c.exam_name) !== endKey && c.membership_basis === 'exam_anchor' && c.student_count > 0,
      )
      const firstHistoricalExam = exams.find((e, i) => i > 0 && e.historical_available)
      const selected = historicalAny ?? result.cohorts.find(c => c.membership_basis === 'current_time_point' && c.student_count > 0)
      const nextProblem = selected?.type_name ?? defaultProb
      const useAnchor = Boolean(historicalAny || firstHistoricalExam)
      setBasis(useAnchor ? 'exam_anchor' : 'current_time_point')
      setProblem(nextProblem)
      const fallbackStart = firstHistoricalExam ?? exams[exams.length - 1]
      setFromExam(historicalAny?.exam_key ?? historicalAny?.exam_name ?? (fallbackStart ? examValueKey(fallbackStart) : ''))
      setToExam(endKey); setMetric(defaultMetric(nextProblem,result))
    }).catch(reason => {if (!abort.signal.aborted && current === seq.current) setError(reason instanceof Error ? reason.message : '关注名单加载失败')})
    return () => {seq.current += 1; abort.abort(); outcomeReqRef.current += 1; abortOutcome.current?.abort()}
  }, [mode, cohortsEndpoint, scopeQ, Boolean(scope), Boolean(scopeError), generation, reload])

  const matchedCohort = data?.cohorts.find(
    c =>
      c.type_name === problem &&
      c.membership_basis === basis &&
      (basis !== 'exam_anchor' || (c.exam_key ?? c.exam_name) === fromExam || c.exam_name === fromExam),
  )
  const cohort =
    matchedCohort?.cohort ??
    (basis === 'exam_anchor' ? `focus:${problem}@${fromExam}` : `current-focus:${problem}`)
  const selected = matchedCohort
  const fromIndex = data?.exams.findIndex(e => examValueKey(e) === fromExam || e.exam_name === fromExam) ?? -1
  const laterExams = data?.exams.slice(0,Math.max(0,fromIndex)) ?? []
  const historicalPossible = data?.exams.some((e,i) => e.historical_available && i > 0) ?? false
  const canRun = Boolean(selected && fromExam && toExam && metric && laterExams.some(e => examValueKey(e) === toExam || e.exam_name === toExam) && !loading)
  const metricOptions = data ? [
    ...(problem === '明显偏科型' ? [{value:'problem:imbalance',label:'原薄弱学科与短板差距'}] : []),
    ...(problem === '作业风险型' ? [{value:'problem:homework',label:'两时点近 30 天作业事实'}] : []),
    ...data.metric_options,
  ] : []
  async function runOutcome() {
    if (!scopeQ || !canRun) return
    const current = ++outcomeReqRef.current
    const abort = new AbortController(); abortOutcome.current?.abort(); abortOutcome.current = abort
    setLoading(true); setOutcomeError(null); setOutcome(null)
    try {
      const result = await researchGet<FocusOutcome>(outcomeEndpoint, {...scopeQ, cohort, from_exam:fromExam, to_exam:toExam, metric}, abort.signal)
      if (current === outcomeReqRef.current) setOutcome(result)
    } catch (reason) {if (!abort.signal.aborted && current === outcomeReqRef.current) setOutcomeError(reason instanceof Error ? reason.message : '回看加载失败')}
    finally {if (current === outcomeReqRef.current) setLoading(false)}
  }
  return <Card>
    <CardHeader><CardTitle className="flex items-center gap-2"><FlaskConical className="h-5 w-5 text-brand-600"/>关注学生回看</CardTitle><CardDescription>原来的问题有没有改善，哪些学生还需要继续跟进</CardDescription></CardHeader>
    <CardContent className="space-y-5">
      <div role="tablist" aria-label="回看方式" className="flex gap-1 rounded-lg bg-slate-100 p-1" onKeyDown={event => {
        if (!['ArrowLeft','ArrowRight','Home','End'].includes(event.key)) return
        event.preventDefault()
        const order: Array<'focus'|'reviews'|'alerts'|'correlation'> = ['focus','reviews','alerts','correlation']
        const idx = order.indexOf(tab)
        const next = event.key === 'Home' ? order[0] : event.key === 'End' ? order[order.length-1] : order[(idx + (event.key === 'ArrowRight' ? 1 : order.length - 1)) % order.length]
        selectTab(next)
        document.getElementById(`research-tab-${next}`)?.focus()
      }}>
        {([['focus','问题学生回看'],['reviews','已建档跟进复查'],['alerts','预警有效性'],['correlation','作业相关分析']] as const).map(([value,label]) => <button key={value} id={`research-tab-${value}`} role="tab" type="button" tabIndex={tab === value ? 0 : -1} aria-selected={tab === value} aria-controls={`research-panel-${value}`} onClick={() => selectTab(value)} className={`flex-1 rounded-md px-3 py-2 text-sm font-medium ${tab === value ? 'bg-white text-brand-700 shadow-sm' : 'text-slate-500'}`}>{label}</button>)}
      </div>
      <LimitationBanner/>
      {scopeError && <p role="alert" className="text-sm text-amber-800">当前班级范围不可用，请先核对工作台设置。</p>}
      <div id="research-panel-focus" role="tabpanel" aria-labelledby="research-tab-focus" hidden={tab !== 'focus'} className="space-y-5">
        {error ? <div role="alert" className="rounded-lg bg-amber-50 p-4 text-sm text-amber-800">{error}<button type="button" onClick={() => setReload(r => r+1)} className="ml-3 underline">重试</button></div> : !data ? <p role="status" className="py-6 text-sm text-slate-500">正在读取关注名单…</p> : data.exams.length < 2 ? <p className="rounded-lg bg-slate-50 p-6 text-sm text-slate-500">至少需要两场考试才能回看前后变化。可以先查看已建档跟进复查。</p> : <>
          <div className="flex flex-wrap gap-2" aria-label="选人时点">{[['exam_anchor','当时的问题学生'],['current_time_point','现在的问题学生']].map(([value,label]) => <button key={value} type="button" disabled={value === 'exam_anchor' && !historicalPossible} aria-pressed={basis === value} onClick={() => {
            resetOutcome(); setBasis(value)
            if (value === 'exam_anchor' && !data.exams.find(e => examValueKey(e) === fromExam)?.historical_available) {
              const start = data.exams.find((e,i) => e.historical_available && i > 0)!
              setFromExam(examValueKey(start)); setToExam(examValueKey(data.exams[0]))
            }
          }} className={`rounded-full px-3 py-1.5 text-xs disabled:opacity-40 ${basis === value ? 'bg-brand-600 text-white' : 'bg-slate-100 text-slate-600'}`}>{label}</button>)}</div>
          <p className="text-xs leading-5 text-slate-500">{basis === 'exam_anchor' ? '按起点考试判定并固定名单，后续改善者仍保留；按历史类型兼容口径选人，学生的任一历史类型命中即纳入（事实可并列）。' : '按当前问题选人，回看这批学生的历史走势；不代表他们当时已有该问题。'}{!historicalPossible && ' 历史日期不足，暂不能还原当时名单。'}</p>
          <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-4">
            <label className="space-y-1 text-xs text-slate-500"><span>关注问题</span><select aria-label="关注问题" className={selectClass} value={problem} onChange={e => {resetOutcome(); setProblem(e.target.value); setMetric(defaultMetric(e.target.value,data))}}>{Object.entries(problemLabels).map(([value,label]) => {
              const option = data.cohorts.find(c => c.type_name === value && c.membership_basis === basis && (basis !== 'exam_anchor' || (c.exam_key ?? c.exam_name) === fromExam || c.exam_name === fromExam))
              const display = mode === 'teaching' ? label : problemLabel(value, data.cohorts)
              return <option key={value} value={value}>{display}（{option?.student_count ?? 0} 人）</option>
            })}</select></label>
            <label className="space-y-1 text-xs text-slate-500"><span>从哪场考试看起</span><select aria-label="从哪场考试看起" className={selectClass} value={fromExam} onChange={e => {resetOutcome(); setFromExam(e.target.value); const idx=data.exams.findIndex(x => examValueKey(x) === e.target.value); if (!data.exams.slice(0,idx).some(x => examValueKey(x) === toExam)) setToExam(examValueKey(data.exams[0]))}}>{data.exams.filter((e,i) => i>0 && (basis !== 'exam_anchor' || e.historical_available)).map(e => <option key={examValueKey(e)} value={examValueKey(e)}>{examDisplayLabel(e)}</option>)}</select></label>
            <label className="space-y-1 text-xs text-slate-500"><span>回看到哪场考试</span><select aria-label="回看到哪场考试" className={selectClass} value={toExam} onChange={e => {resetOutcome(); setToExam(e.target.value)}}>{laterExams.map(e => <option key={examValueKey(e)} value={examValueKey(e)}>{examDisplayLabel(e)}</option>)}</select></label>
            <label className="space-y-1 text-xs text-slate-500"><span>观察指标</span><select aria-label="观察指标" className={selectClass} value={metric} onChange={e => {resetOutcome(); setMetric(e.target.value)}}>{metricOptions.map(m => <option key={m.value} value={m.value}>{m.label}</option>)}</select></label>
          </div>
          <div className="flex flex-wrap items-center gap-3"><button type="button" disabled={!canRun} onClick={runOutcome} className="rounded-lg bg-gradient-to-r from-[#1f7fd6] to-[#35b9e9] px-4 py-2 text-sm font-medium text-white disabled:opacity-40">{loading ? '正在回看…' : '查看前后变化'}</button><span className="text-xs text-slate-500">入选 {selected?.student_count ?? 0} 人 · 可查看每个人的入选依据与前后事实</span></div>
          {outcomeError && <p role="alert" className="rounded-lg bg-amber-50 p-3 text-sm text-amber-800">{outcomeError}</p>}
          {outcome ? <FocusResults outcome={outcome} mode={mode}/> : !loading && !outcomeError ? <p className="rounded-lg border border-dashed border-slate-200 py-8 text-center text-sm text-slate-400">选择关注问题，点击“查看前后变化”</p> : null}
        </>}
      </div>
      {tab === 'reviews' && scopeQ && scope && !scopeError && <div id="research-panel-reviews" role="tabpanel" aria-labelledby="research-tab-reviews"><FollowUpReview key={generation} mode={mode} scopeQ={scopeQ} initialFilter={urlFilter} onFilterChange={updateReviewFilter}/></div>}
      {tab === 'alerts' && scopeQ && scope && !scopeError && <div id="research-panel-alerts" role="tabpanel" aria-labelledby="research-tab-alerts"><AlertEffectiveness mode={mode} scopeQ={scopeQ}/></div>}
      {/* C2/#15：班级横向与个人纵向相关按需展开（切到本页签才挂载请求）。 */}
      {tab === 'correlation' && scopeQ && scope && !scopeError && <div id="research-panel-correlation" role="tabpanel" aria-labelledby="research-tab-correlation" className="space-y-6" data-testid="research-correlation-panel">
        <p className="text-xs leading-relaxed text-slate-500">这里集中放置统计关联类分析：相关系数只描述「同高同低」的共变，不能证明缺交导致成绩变化，也不据此建议增减作业量。日常成绩页与作业页仍保留逐场明细入口。</p>
        <ClassCorrelationCard mode={mode} scopeQ={scopeQ} scopeSubject={scope?.subject ?? null} examNames={(data?.exams ?? []).map(e => e.exam_name)} />
        <CorrelationCard mode={mode} scopeQ={homeworkScopeQuery(filter)} scopeSubject={scope?.subject ?? null} generation={generation} />
      </div>}
      <details className="rounded-lg border border-slate-100 px-3 py-2"><summary className="cursor-pointer text-xs text-slate-400">口径与版本</summary><div className="mt-2 space-y-1 text-xs leading-5 text-slate-500"><p>关注回看：{data?.calc_version ?? '—'} · 结果：{outcome?.calc_version ?? '—'} · 规则版本 {outcome?.rules_version_detail?.facts ?? data?.rules_version_detail?.facts ?? '—'}</p><p>沿用历史类型兼容口径选人（学生的任一历史类型命中即纳入，事实可并列；「多项风险（历史口径）」只作筛选，不作为学生标签）、成绩变化分解和逐条复查，按当前工作台及学年解析范围。缺考、缺科不转零。</p><p>旧历史记录可能只有月份日期；无法证明时点时只提供当前问题学生的历史走势。</p></div></details>
    </CardContent>
  </Card>
}
