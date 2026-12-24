'use client'

import { Suspense, useEffect, useMemo, useState, type MouseEvent } from 'react'
import Link from 'next/link'
import { useParams, useSearchParams } from 'next/navigation'
import { ChevronLeft, Printer } from 'lucide-react'

import {
  fetchParentStudentReport, type NoteScopeQuery, type ParentStudentReport, type WorkspaceMode,
} from '@/lib/api-v1'
import { parsePositiveInt } from '@/lib/follow-up-sync'
import {
  profileScope, readStudentReportAnchor, studentProfileHref, studentReportHref,
  takeParentPreview, type ParentPreviewNavigation,
} from '@/lib/student-profile'
import { useWorkspace } from '@/lib/workspace'
import { analysisScopeQuery, formatScore } from '@/components/scores/shared'
import { Button } from '@/components/ui/button'
import { DiagnosisReportView } from './DiagnosisReport'

function ParentPreview({ mode, personId, scope, print }: {
  mode: WorkspaceMode
  personId: number
  scope: NoteScopeQuery
  print: React.ReactNode
}) {
  const [report, setReport] = useState<ParentStudentReport | null>(null)
  const [failed, setFailed] = useState(false)
  const [retry, setRetry] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    setFailed(false)
    fetchParentStudentReport(mode, personId, scope, controller.signal)
      .then((data) => { if (!controller.signal.aborted) setReport(data) })
      .catch(() => { if (!controller.signal.aborted) setFailed(true) })
    return () => controller.abort()
  }, [mode, personId, scope, retry])

  if (failed) return (
    <p role="alert" className="py-4 text-sm text-slate-700">
      无法加载家长预览，请核对学生及当前工作台范围。
      <Button type="button" size="sm" variant="outline" className="ml-2" onClick={() => setRetry((value) => value + 1)}>重试</Button>
    </p>
  )
  if (!report) return <p role="status" className="py-4 text-sm">正在加载家长预览…</p>

  return (
    <article className="space-y-5 bg-white p-4 sm:p-6 print:p-0" aria-labelledby="parent-report-title">
      <div className="flex flex-wrap items-start justify-between gap-3 border-b pb-4">
        <div>
          <h1 id="parent-report-title" className="text-xl font-bold">学习情况 · 家长预览</h1>
          <p className="mt-1 text-sm text-slate-700">{report.name ?? '学生'} · 数据截至 {report.as_of}</p>
        </div>
        {print}
      </div>
      <section>
        <h2 className="font-semibold">近期考试</h2>
        {report.exams.length === 0 ? <p className="mt-2 text-sm text-slate-700">暂无可展示的考试记录</p> : (
          <table className="mt-2 w-full border-collapse text-left text-sm">
            <thead><tr className="border-b text-slate-700">
              <th scope="col" className="px-1 py-2">考次</th>
              <th scope="col" className="px-1 py-2">学科</th>
              <th scope="col" className="px-1 py-2">原始分</th>
              <th scope="col" className="px-1 py-2">等级分</th>
            </tr></thead>
            {report.exams.map((exam, index) => (
              <tbody key={index} className="border-b">
                {exam.subjects.map((row, rowIndex) => (
                  <tr key={row.subject}>
                    {rowIndex === 0 && (
                      <th scope="rowgroup" rowSpan={exam.subjects.length} className="px-1 py-1 align-top font-medium">
                        {exam.date ?? `近期第 ${index + 1} 场`}
                      </th>
                    )}
                    <th scope="row" className="px-1 py-1 font-medium">{row.subject}</th>
                    <td className="px-1 py-1 tabular-nums">{row.recorded ? formatScore(row.score) : '无有效成绩'}</td>
                    <td className="px-1 py-1 tabular-nums">{formatScore(row.grade_score)}</td>
                  </tr>
                ))}
              </tbody>
            ))}
          </table>
        )}
      </section>
      <section>
        <h2 className="font-semibold">作业收交</h2>
        <p className="mt-1 text-sm text-slate-700">
          {report.homework.recorded_batches > 0
            ? `近 ${report.homework.days} 天有 ${report.homework.recorded_batches} 批收交记录，其中 ${report.homework.missing_batches} 批有缺交记录。`
            : `近 ${report.homework.days} 天暂无可展示的作业收交记录。`}
        </p>
      </section>
      {report.suggestions.length > 0 && (
        <section>
          <h2 className="font-semibold">接下来可以做什么</h2>
          <ul className="mt-1 list-disc space-y-1 pl-5 text-sm text-slate-700">
            {report.suggestions.map((tip) => <li key={tip}>{tip}</li>)}
          </ul>
        </section>
      )}
    </article>
  )
}

function ReportPage({ mode }: { mode: WorkspaceMode }) {
  const params = useParams<{ id: string }>()
  const search = useSearchParams()
  const { filter, mode: activeMode, switching } = useWorkspace()
  const scope = useMemo(() => profileScope(mode, analysisScopeQuery(filter), search), [mode, filter, search])
  const personId = parsePositiveInt(params.id)
  const teacher = search.get('audience') === 'teacher'
  const parentHref = personId ? studentReportHref(mode, personId, scope) : null
  const [previewNavigation, setPreviewNavigation] = useState<ParentPreviewNavigation | null>(null)

  useEffect(() => {
    function restorePreviewNavigation() {
      if (teacher || !parentHref) {
        setPreviewNavigation(null)
        return
      }
      const pending = takeParentPreview(parentHref)
      if (pending) {
        window.history.replaceState({ ...window.history.state, studentReportPreview: pending }, '')
      }
      const entry = window.history.state?.studentReportPreview as ParentPreviewNavigation | undefined
      setPreviewNavigation(entry?.href === parentHref ? entry : null)
    }
    restorePreviewNavigation()
    window.addEventListener('popstate', restorePreviewNavigation)
    return () => window.removeEventListener('popstate', restorePreviewNavigation)
  }, [teacher, parentHref, search])

  const anchor = teacher ? readStudentReportAnchor(search)
    : previewNavigation?.href === parentHref ? previewNavigation.anchor : undefined
  const examKey = teacher ? anchor?.examName ?? null : null
  const backHref = personId
    ? studentProfileHref(mode, personId, scope, anchor?.sourceExamKey)
    : mode === 'homeroom' ? '/homeroom/profile' : '/student?ws=teaching'

  function openParentPreview(event: MouseEvent<HTMLAnchorElement>) {
    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
    if (!teacher) {
      event.preventDefault()
      return
    }
    if (!parentHref || !anchor || (!anchor.examName && !anchor.sourceExamKey)) return
    event.preventDefault()
    // 考次只进入当前浏览历史条目，家长预览可刷新，地址、请求与打印保持干净。
    const entry = { href: parentHref, anchor }
    window.history.pushState({ studentReportPreview: entry }, '', parentHref)
    setPreviewNavigation(entry)
  }

  const print = (
    <Button type="button" size="sm" className="print:hidden" onClick={() => window.print()}>
      <Printer className="h-4 w-4" aria-hidden="true" />
      打印 / 存为 PDF
    </Button>
  )
  const dataKey = JSON.stringify([mode, personId, scope, examKey])
  if (activeMode !== mode) {
    return <p className="p-4 text-sm">请从对应的工作台打开报告。 <Link className="text-brand-700 underline" href={backHref}>前往学生档案</Link></p>
  }
  return (
    <div className="mx-auto max-w-4xl space-y-4 text-slate-900 print:space-y-0">
      <nav className="flex flex-wrap items-center justify-between gap-2 print:hidden" aria-label="报告预览">
        <Link href={backHref} prefetch={false} className="inline-flex items-center rounded px-2 py-2 text-sm text-slate-700 hover:underline focus-visible:outline">
          <ChevronLeft className="h-4 w-4" aria-hidden="true" /> 返回学生档案
        </Link>
        {personId && parentHref && (
          <div className="flex flex-wrap gap-2">
            <Button asChild size="sm" variant={teacher ? 'outline' : 'default'}>
              <Link href={parentHref} onClick={openParentPreview} aria-current={teacher ? undefined : 'page'}>家长预览</Link>
            </Button>
            <Button asChild size="sm" variant={teacher ? 'default' : 'outline'}>
              <Link href={studentReportHref(mode, personId, scope, 'teacher', anchor)} prefetch={false} aria-current={teacher ? 'page' : undefined}>教师报告</Link>
            </Button>
          </div>
        )}
      </nav>
      {!personId ? <p role="alert" className="p-4">学生编号无效</p>
        : switching ? <p role="status" className="p-4">正在切换工作台范围…</p>
          : teacher ? <DiagnosisReportView key={dataKey} mode={mode} personId={personId} scope={scope} examKey={examKey} print={print} />
            : <ParentPreview key={dataKey} mode={mode} personId={personId} scope={scope} print={print} />}
    </div>
  )
}

export function StudentReportView({ mode }: { mode: WorkspaceMode }) {
  return <Suspense fallback={<p role="status" className="p-4">正在加载报告…</p>}><ReportPage mode={mode} /></Suspense>
}
