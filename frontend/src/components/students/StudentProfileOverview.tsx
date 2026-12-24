'use client'

import { useEffect, useRef, useState, type ReactNode } from 'react'
import Link from 'next/link'
import { ChevronDown, FileText, Monitor } from 'lucide-react'

import {
  fetchStudentProfileAttention,
  type NoteScopeQuery,
  type StudentProfileAttention,
  type WorkspaceMode,
} from '@/lib/api-v1'
import { CANONICAL_SUBJECT_ORDER } from '@/lib/comparable-series'
import { buildMultiExamMatrix, type MultiExamRecord } from '@/lib/multi-exam-comparison'
import { subscribeFollowUpChanged } from '@/lib/follow-up-sync'
import { stageParentPreview, studentReportHref } from '@/lib/student-profile'
import { formatScore } from '@/components/scores/shared'
import { Button } from '@/components/ui/button'

type ProfileScope = {
  mode: WorkspaceMode
  personId: number | string
  scope: NoteScopeQuery
}

function reportAnchorForExam(exams: MultiExamRecord[], examKey?: string | null) {
  if (!examKey) return undefined
  return {
    examName: exams.some((exam) => exam.exam_key === examKey) ? examKey : null,
    sourceExamKey: examKey,
  }
}

export function ProfileActions({ mode, personId, scope, onPresent, exams, examKey }: ProfileScope & {
  onPresent: () => void
  exams: MultiExamRecord[]
  examKey?: string
}) {
  const href = studentReportHref(mode, personId, scope)
  const anchor = reportAnchorForExam(exams, examKey)
  return (
    <div className="flex flex-wrap gap-2">
      <Button variant="outline" size="sm" asChild>
        <Link href={href} onClick={(event) => {
          if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
          stageParentPreview(href, anchor)
        }}>
          <FileText aria-hidden="true" className="h-4 w-4" />
          报告与打印
        </Link>
      </Button>
      <Button id="profile-presentation-button" type="button" variant="outline" size="sm" onClick={onPresent}>
        <Monitor aria-hidden="true" className="h-4 w-4" />
        投屏
      </Button>
    </div>
  )
}

export function ProfileSection({ section, children }: {
  section: '成绩' | '作业' | '记录'
  children: ReactNode
}) {
  const [opened, setOpened] = useState(false)
  const id = { 成绩: 'profile-scores', 作业: 'profile-homework', 记录: 'profile-records' }[section]
  return (
    <details id={id} className="group scroll-mt-24 rounded-xl border bg-white"
      onToggle={(event) => { if (event.currentTarget.open) setOpened(true) }}>
      <summary className="flex min-h-12 cursor-pointer list-none items-center justify-between rounded-xl px-4 py-3 text-base font-semibold text-slate-900 focus-visible:outline focus-visible:outline-2 focus-visible:outline-inset focus-visible:outline-brand-600">
        {section}
        <ChevronDown className="h-4 w-4 group-open:rotate-180" aria-hidden="true" />
      </summary>
      {opened && <div className="min-w-0 space-y-4 p-3 pt-1 sm:p-4">{children}</div>}
    </details>
  )
}

function openSection(id: string) {
  const panel = document.getElementById(id)
  if (panel instanceof HTMLDetailsElement) panel.open = true
}

export function ProfileAttention({ mode, personId, scope, exams, examKey }: ProfileScope & {
  exams: MultiExamRecord[]
  examKey?: string
}) {
  const [result, setResult] = useState<StudentProfileAttention | null>(null)
  const [failed, setFailed] = useState(false)
  const [retry, setRetry] = useState(0)
  useEffect(() => subscribeFollowUpChanged(() => setRetry((value) => value + 1)), [])
  useEffect(() => {
    const controller = new AbortController()
    setResult(null)
    setFailed(false)
    fetchStudentProfileAttention(mode, Number(personId), scope, controller.signal, examKey)
      .then((data) => { if (!controller.signal.aborted) setResult(data) })
      .catch(() => { if (!controller.signal.aborted) setFailed(true) })
    return () => controller.abort()
  }, [mode, personId, scope, examKey, retry])

  const evidenceAnchor = reportAnchorForExam(exams, result?.anchor_exam?.exam_key)
  const sourceSection = {
    score_decline: 'profile-scores',
    teaching_learning: 'profile-scores',
    homework_risk: 'profile-homework',
    follow_up: 'profile-records',
    praise: 'profile-records',
    manual: 'profile-records',
  } as const

  return (
    <section className="rounded-xl border bg-white p-4" aria-label="待办与入选依据">
      <h2 className="text-base font-semibold text-slate-900">待办与入选依据</h2>
      {failed ? (
        <p role="alert" className="mt-2 text-sm text-slate-700">
          关注依据加载失败。 <Button size="sm" variant="outline" onClick={() => setRetry((value) => value + 1)}>重试</Button>
        </p>
      ) : !result ? (
        <p role="status" className="mt-2 text-sm text-slate-700">正在读取关注依据…</p>
      ) : (
        <div className="mt-2 space-y-3 text-sm text-slate-700">
          <p className="font-medium text-slate-900">{result.next_step ?? '当前没有关注待办'}</p>
          {result.follow_up_summary && result.follow_up_summary.open_record_count > 0 && (
            <p>
              <a href="#profile-records" onClick={() => openSection('profile-records')} className="font-medium text-brand-700 underline">
                {result.follow_up_summary.open_record_count} 条未关闭跟进
              </a>
              {' · '}{result.follow_up_summary.due_record_count} 条到期
            </p>
          )}
          <p>
            <span className="font-medium">上次措施</span>
            {' · '}{result.last_measure ? `${result.last_measure.date} · ${result.last_measure.text}` : '暂无记录'}
          </p>
          {result.sources.length > 0 && (
            <details>
              <summary className="w-fit cursor-pointer rounded font-medium text-brand-700 focus-visible:outline">
                展开 {result.sources.length} 条入选依据
              </summary>
              {result.anchor_exam && <p className="mt-2">依据考次 · {result.anchor_exam.exam_name}</p>}
              <ul className="mt-2 space-y-2">
                {result.sources.map((source, index) => {
                  const id = sourceSection[source.kind]
                  return (
                    <li key={index} className="border-l-2 border-slate-200 pl-2">
                      <a href={`#${id}`} onClick={() => openSection(id)} className="font-medium text-brand-700 underline">
                        {source.label}
                      </a>
                      {' · '}{source.origin === 'manual' ? '教师记录' : '规则提示'}
                      <p className="break-words">{source.detail}</p>
                    </li>
                  )
                })}
              </ul>
              <Link className="mt-2 inline-block font-medium text-brand-700 underline"
                href={studentReportHref(mode, personId, scope, 'teacher', evidenceAnchor)}>
                查看教师报告与证据
              </Link>
            </details>
          )}
        </div>
      )}
    </section>
  )
}

export function RecentProfileExams({ mode, exams, subjects, academicYearId }: {
  mode: WorkspaceMode
  exams: MultiExamRecord[]
  subjects: string[]
  academicYearId?: number | null
}) {
  const recent = exams.slice(-3)
  const rows = buildMultiExamMatrix({ mode, allExams: exams, selectedExams: recent, subjects, academicYearId })
  return (
    <section className="min-w-0 rounded-xl border bg-white p-4" aria-labelledby="profile-recent-title">
      <h2 id="profile-recent-title" className="text-base font-semibold text-slate-900">最近三场表现</h2>
      {rows.length === 0 || recent.length === 0 ? (
        <p className="mt-2 text-sm text-slate-700">当前范围暂无成绩记录</p>
      ) : (
        <div className="mt-2 overflow-x-auto rounded focus-visible:outline focus-visible:outline-2"
          role="region" aria-label="最近三场成绩表" tabIndex={0}>
          <table className="w-full text-left text-sm">
            <thead><tr className="border-b text-slate-700">
              <th scope="col" className="p-2">学科 / 口径</th>
              {recent.map((exam) => <th scope="col" key={exam.exam_key} className="p-2 font-medium">{exam.exam_label}</th>)}
            </tr></thead>
            <tbody>
              {rows.map((row) => (
                <tr key={row.rowKey} className="border-b last:border-0">
                  <th scope="row" className="whitespace-nowrap p-2 font-medium text-slate-800">
                    {row.label}<span className="ml-1 text-xs text-slate-600">{row.unitBadge}</span>
                  </th>
                  {row.cells.map((cell) => {
                    const value = row.primaryUnit === 'grade_score' ? cell.gradeScoreText
                      : row.primaryUnit === 'percent_rank' ? cell.percentileText : cell.rawScoreText
                    const label = value ?? cell.missingReason ?? '缺原始分'
                    return (
                      <td key={cell.examKey} className="p-2 tabular-nums">
                        <Link className="rounded text-brand-700 underline-offset-2 hover:underline focus-visible:outline"
                          href={cell.href} aria-label={`${cell.examLabel}，${row.label}，${label}，查看原考次`}>
                          {label}
                        </Link>
                      </td>
                    )
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  )
}

export function ProfilePresentation({ exams, subjects, onExit }: {
  exams: MultiExamRecord[]
  subjects: string[]
  onExit: () => void
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const element = dialog.current
    element?.showModal()
    return () => element?.close()
  }, [])
  function exitPresentation() {
    onExit()
    requestAnimationFrame(() => document.getElementById('profile-presentation-button')?.focus())
  }
  const recent = exams.slice(-3)
  const publicSubjects = CANONICAL_SUBJECT_ORDER.filter((subject) => subjects.includes(subject))
  return (
    <dialog ref={dialog} onCancel={(event) => event.preventDefault()} aria-labelledby="profile-presentation-title"
      className="m-0 h-dvh max-h-none w-screen max-w-none overflow-auto bg-slate-50 p-4 text-slate-900 sm:p-8 print:static print:h-auto print:w-auto"
      data-profile-presentation>
      <div className="mx-auto max-w-4xl space-y-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h1 id="profile-presentation-title" className="text-2xl font-semibold">学生档案 · 投屏</h1>
          <Button autoFocus type="button" variant="outline" className="print:hidden" onClick={exitPresentation}>退出投屏</Button>
        </div>
        <section className="rounded-xl border bg-white p-4">
          <h2 className="font-semibold">最近三场原始分</h2>
          {recent.length === 0 || publicSubjects.length === 0 ? (
            <p className="mt-2 text-sm text-slate-700">当前范围暂无成绩记录</p>
          ) : (
            <div className="overflow-x-auto focus-visible:outline" role="region" aria-label="投屏成绩表" tabIndex={0}>
              <table className="mt-3 w-full text-left">
                <thead><tr className="border-b text-slate-700">
                  <th scope="col" className="p-2">学科</th>
                  {recent.map((_, index) => <th scope="col" className="p-2" key={index}>第 {index + 1} 场</th>)}
                </tr></thead>
                <tbody>
                  {publicSubjects.map((subject) => (
                    <tr className="border-b last:border-0" key={subject}>
                      <th scope="row" className="p-2">{subject}</th>
                      {recent.map((exam, index) => <td className="p-2 tabular-nums" key={index}>{formatScore(exam.subjects[subject]?.score)}</td>)}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      </div>
    </dialog>
  )
}
