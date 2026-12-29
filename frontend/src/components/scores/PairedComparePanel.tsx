'use client'

/**
 * 班级两场配对对比面板（Issue #9）。
 *
 * 严格口径：
 * - 仅使用两场均有有效可比值的同一学生交集，公布剔除人数（仅基准场/仅目标场/两场均缺）；
 * - 样本 < 5 显示小样本限制提示；
 * - 按绝对值变化判定提升/持平/下降与分组中位变化，组内换位单列展示，
 *   绝不因组内名次未动而误判无人改善（例如全员同步提分时组内换位为 0）。
 */

import { useEffect, useMemo, useRef, useState } from 'react'
import { AlertCircle, ArrowLeftRight, TrendingUp } from 'lucide-react'

import {
  fetchHomeroomPairedCompare,
  type AnalysisScopeQuery,
  type ExamSummary,
  type PairedCompareResponse,
} from '@/lib/api-v1'
import { apiErrorMessage } from '@/components/link/error-text'
import { Badge } from '@/components/ui/badge'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Skeleton } from '@/components/ui/skeleton'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { cn } from '@/lib/utils'
import { ExamSelect } from './ExamSelect'
import { formatScore } from './shared'
import type { StudentSubjectGroup } from '@/lib/homeroom-score-sort'

export interface PairedMetricOption {
  value: string
  label: string
}

function formatSignedDelta(delta: number | null | undefined, unit: string): string {
  if (delta == null) return '—'
  const text = Number.isInteger(delta) ? String(delta) : delta.toFixed(1)
  return `${delta > 0 ? '+' : ''}${text}${unit}`
}

export function PairedComparePanel({
  exams,
  selectedExam,
  scopeQ,
  subjects,
  totalTypes,
  onSelectStudent,
}: {
  exams: ExamSummary[]
  selectedExam: string | null
  scopeQ: AnalysisScopeQuery
  subjects: StudentSubjectGroup[]
  totalTypes: string[]
  onSelectStudent?: (personId: string, targetExamKey?: string | null) => void
}) {
  const metricOptions = useMemo<PairedMetricOption[]>(() => {
    const opts: PairedMetricOption[] = []
    for (const tt of totalTypes) {
      opts.push({ value: `total:${tt}`, label: `${tt}总分（分数）` })
      if (tt !== '+3') {
        opts.push({ value: `total_rank:${tt}`, label: `${tt}总分（名次）` })
      }
    }
    for (const { subject, paired } of subjects) {
      opts.push({ value: `subject:${subject}`, label: `${subject}（原始分）` })
      if (paired) {
        opts.push({ value: `subject_grade:${subject}`, label: `${subject}（等级分）` })
      }
      opts.push({ value: `subject_pct:${subject}`, label: `${subject}（年级前%）` })
    }
    if (opts.length === 0) {
      opts.push({ value: 'total:主三门', label: '主三门总分（分数）' })
    }
    return opts
  }, [subjects, totalTypes])

  const defaultExamA = useMemo(() => {
    if (exams.length < 2) return null
    const idx = exams.findIndex((e) => (e.exam_key ?? e.exam_name) === selectedExam)
    if (idx >= 0 && idx + 1 < exams.length) {
      return exams[idx + 1].exam_key ?? exams[idx + 1].exam_name
    }
    const other = exams.find((e) => (e.exam_key ?? e.exam_name) !== selectedExam)
    return other ? (other.exam_key ?? other.exam_name) : null
  }, [exams, selectedExam])

  const [examA, setExamA] = useState<string | null>(defaultExamA)
  const [examB, setExamB] = useState<string | null>(selectedExam)
  const [metric, setMetric] = useState<string>(metricOptions[0]?.value ?? 'total:主三门')
  const [data, setData] = useState<PairedCompareResponse | null>(null)
  const [error, setError] = useState<string | null>(null)
  const reqRef = useRef(0)

  useEffect(() => {
    setExamB(selectedExam)
  }, [selectedExam])

  useEffect(() => {
    setExamA((curr) => {
      if (curr && exams.some((e) => (e.exam_key ?? e.exam_name) === curr) && curr !== examB) {
        return curr
      }
      return defaultExamA
    })
  }, [defaultExamA, exams, examB])

  useEffect(() => {
    if (!metricOptions.some((opt) => opt.value === metric)) {
      setMetric(metricOptions[0]?.value ?? 'total:主三门')
    }
  }, [metricOptions, metric])

  const examAOptions = useMemo(
    () => exams.filter((e) => (e.exam_key ?? e.exam_name) !== examB),
    [exams, examB],
  )
  const examBOptions = useMemo(
    () => exams.filter((e) => (e.exam_key ?? e.exam_name) !== examA),
    [exams, examA],
  )

  useEffect(() => {
    if (!examA || !examB || !metric) {
      setData(null)
      setError(null)
      return
    }
    if (examA === examB) {
      setData(null)
      setError('前一次和后一次不能选同一场考试，请选择两场不同考试')
      return
    }
    const req = ++reqRef.current
    setData(null)
    setError(null)
    fetchHomeroomPairedCompare(examA, examB, metric, scopeQ)
      .then((res) => {
        if (req !== reqRef.current) return
        setData(res)
      })
      .catch((err: unknown) => {
        if (req !== reqRef.current) return
        setData(null)
        setError(apiErrorMessage(err))
      })
  }, [examA, examB, metric, scopeQ])

  if (exams.length < 2) {
    return (
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-base">
            <ArrowLeftRight className="h-4 w-4 text-brand-500" />
            两次考试对比
          </CardTitle>
          <CardDescription>
            至少导入两场考试后，可比较两场都考的学生个人成绩变化的中位数、各段变化与班内名次变化。
          </CardDescription>
        </CardHeader>
      </Card>
    )
  }

  return (
    <Card>
      <CardHeader className="space-y-3">
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div>
            <CardTitle className="flex items-center gap-2 text-base">
              <ArrowLeftRight className="h-4 w-4 text-brand-500" />
              两次考试对比（仅比两场都考的学生）
            </CardTitle>
            <CardDescription className="mt-1">
              只比较两场都有有效成绩的同一批学生，缺考或只考一场的不计入；实际进退步与班内名次变化分开看。
            </CardDescription>
          </div>
          {data?.small_sample ? <Badge variant="warning">不足 5 人（仅供参考）</Badge> : null}
        </div>
        <div className="flex flex-wrap items-end gap-3 print:hidden">
          <div className="space-y-1">
            <label className="text-xs font-medium text-slate-500">前一次考试</label>
            <ExamSelect
              exams={examAOptions}
              value={examA}
              onChange={setExamA}
              ariaLabel="前一次考试"
              className="h-8 w-[210px] max-w-full text-xs"
            />
          </div>
          <div className="space-y-1">
            <label className="text-xs font-medium text-slate-500">后一次考试</label>
            <ExamSelect
              exams={examBOptions}
              value={examB}
              onChange={setExamB}
              ariaLabel="后一次考试"
              className="h-8 w-[210px] max-w-full text-xs"
            />
          </div>
          <div className="space-y-1">
            <label className="text-xs font-medium text-slate-500">对比指标</label>
            <Select value={metric} onValueChange={setMetric}>
              <SelectTrigger className="h-8 w-[190px] text-xs" aria-label="对比指标">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {metricOptions.map((opt) => (
                  <SelectItem key={opt.value} value={opt.value}>
                    {opt.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
        </div>
      </CardHeader>

      <CardContent className="space-y-5">
        {error ? (
          <div className="flex items-center gap-2 text-sm text-amber-700">
            <AlertCircle className="h-4 w-4 shrink-0" />
            <span>暂无法对比：{error}</span>
          </div>
        ) : data == null ? (
          <Skeleton className="h-32 w-full" />
        ) : (
          <>
            {data.small_sample_note ? (
              <div className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800">
                {data.small_sample_note}
              </div>
            ) : null}

            {/* 摘要指标卡：参与对比人数 / 个人成绩变化的中位数 / 进退步人数 / 班内名次变动 */}
            <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
              <div className="rounded-lg border border-slate-200 bg-slate-50/70 p-3">
                <p className="text-xs text-slate-500">参与对比人数</p>
                <p className="mt-1 text-lg font-semibold tabular-nums text-slate-900">
                  {String(data.paired_count)} 人
                </p>
                <p className="mt-0.5 text-[11px] text-slate-400">
                  未计入 {String(data.excluded_count)} 人（只考前一次 {String(data.only_a_count)} / 只考后一次 {String(data.only_b_count)} / 两场均缺 {String(data.both_missing_count)}
                  {data.column_mismatch_count ? ` / 排名方式不同 ${String(data.column_mismatch_count)}` : ''}）
                </p>
              </div>
              <div className="rounded-lg border border-slate-200 bg-slate-50/70 p-3">
                <p className="text-xs text-slate-500">个人成绩变化的中位数</p>
                <p className="mt-1 text-lg font-semibold tabular-nums text-slate-900">
                  {formatSignedDelta(data.median_delta, data.unit)}
                </p>
                <p className="mt-0.5 text-[11px] text-slate-400">
                  两次考试各自中位数 {formatScore(data.median_a)} → {formatScore(data.median_b)}
                </p>
              </div>
              <div className="rounded-lg border border-slate-200 bg-slate-50/70 p-3">
                <p className="text-xs text-slate-500">进退步人数</p>
                <p className="mt-1 text-sm font-semibold tabular-nums text-slate-900">
                  <span className="text-emerald-700">进步 {String(data.improved_count)}</span>
                  {' · '}
                  <span className="text-slate-500">持平 {String(data.unchanged_count)}</span>
                  {' · '}
                  <span className="text-rose-700">退步 {String(data.declined_count)}</span>
                </p>
                <p className="mt-0.5 text-[11px] text-slate-400">按实际{data.metric_label}变化判定</p>
              </div>
              <div className="rounded-lg border border-slate-200 bg-slate-50/70 p-3">
                <p className="text-xs text-slate-500">班内名次有变动</p>
                <p className="mt-1 text-lg font-semibold tabular-nums text-slate-900">
                  {String(data.rank_swap_count)} 人
                </p>
                <p className="mt-0.5 text-[11px] text-slate-400">只看班内排名升降，不代表成绩没进步</p>
              </div>
            </div>

            <p className="rounded-lg bg-slate-50 px-3 py-2 text-xs text-slate-600">{data.summary_note}</p>

            {/* 按前一次成绩分层变化 */}
            {data.groups.length > 0 ? (
              <div className="space-y-2">
                <h4 className="flex items-center gap-1.5 text-xs font-semibold text-slate-700">
                  <TrendingUp className="h-3.5 w-3.5 text-brand-500" />
                  按前一次成绩分层变化
                </h4>
                <div className="overflow-x-auto rounded-lg border border-slate-200">
                  <Table className="text-xs">
                    <TableHeader>
                      <TableRow className="bg-slate-50">
                        <TableHead>前一次分段</TableHead>
                        <TableHead className="text-right">人数</TableHead>
                        <TableHead className="text-right">前一次中位数</TableHead>
                        <TableHead className="text-right">后一次中位数</TableHead>
                        <TableHead className="text-right">个人变化中位数</TableHead>
                        <TableHead className="text-right">进步 / 持平 / 退步</TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {data.groups.map((g) => (
                        <TableRow key={g.tier}>
                          <TableCell className="font-medium">{g.label}</TableCell>
                          <TableCell className="text-right tabular-nums">{String(g.count)}</TableCell>
                          <TableCell className="text-right tabular-nums">{formatScore(g.median_a)}</TableCell>
                          <TableCell className="text-right tabular-nums">{formatScore(g.median_b)}</TableCell>
                          <TableCell className="text-right font-medium tabular-nums">
                            {formatSignedDelta(g.median_delta, data.unit)}
                          </TableCell>
                          <TableCell className="text-right tabular-nums">
                            {String(g.improved_count)} / {String(g.unchanged_count)} / {String(g.declined_count)}
                          </TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                </div>
              </div>
            ) : null}

            {/* 班内名次变化 */}
            <div className="space-y-2 rounded-lg border border-slate-200 bg-slate-50/40 p-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h4 className="text-xs font-semibold text-slate-700">班内名次变化</h4>
                <span className="text-[11px] text-slate-500">{data.rank_swap_note}</span>
              </div>
              {data.rank_swaps.length === 0 ? (
                <p className="text-xs text-slate-500">
                  这次班内排名顺序没有变化（例如全班同步进步）；实际进退步请看上方「个人成绩变化的中位数」和「进退步人数」。
                </p>
              ) : (
                <div className="overflow-x-auto">
                  <Table className="text-xs">
                    <TableHeader>
                      <TableRow>
                        <TableHead>学生</TableHead>
                        <TableHead className="text-right">前一次</TableHead>
                        <TableHead className="text-right">后一次</TableHead>
                        <TableHead className="text-right">成绩变化</TableHead>
                        <TableHead className="text-right">班内名次</TableHead>
                        <TableHead className="text-right">名次升降</TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {data.rank_swaps.map((s) => (
                        <TableRow key={String(s.person_id)}>
                          <TableCell className="font-medium">
                            {onSelectStudent ? (
                              <button
                                type="button"
                                className="text-brand-700 underline decoration-brand-200 underline-offset-4 hover:text-brand-900"
                                onClick={() => onSelectStudent(String(s.person_id), examB)}
                              >
                                {s.name ?? '（未命名）'}
                              </button>
                            ) : (
                              s.name ?? '（未命名）'
                            )}
                          </TableCell>
                          <TableCell className="text-right tabular-nums">{formatScore(s.value_a)}</TableCell>
                          <TableCell className="text-right tabular-nums">{formatScore(s.value_b)}</TableCell>
                          <TableCell className="text-right tabular-nums">{formatSignedDelta(s.delta, data.unit)}</TableCell>
                          <TableCell className="text-right tabular-nums">
                            {String(s.group_rank_a)} → {String(s.group_rank_b)}
                          </TableCell>
                          <TableCell
                            className={cn(
                              'text-right font-medium tabular-nums',
                              s.group_rank_change > 0 ? 'text-emerald-700' : 'text-rose-700',
                            )}
                          >
                            {s.group_rank_change > 0 ? `↑${String(s.group_rank_change)}` : `↓${String(Math.abs(s.group_rank_change))}`}
                          </TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                </div>
              )}
            </div>
          </>
        )}
      </CardContent>
    </Card>
  )
}
