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
import type { ScoreBasisMode } from './scores-navigation'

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
  scoreBasis,
  onSelectStudent,
}: {
  exams: ExamSummary[]
  selectedExam: string | null
  scopeQ: AnalysisScopeQuery
  subjects: string[]
  totalTypes: string[]
  scoreBasis: ScoreBasisMode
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
    for (const subj of subjects) {
      if (scoreBasis === 'grade') {
        opts.push({ value: `subject_grade:${subj}`, label: `${subj}（等级分）` })
        opts.push({ value: `subject:${subj}`, label: `${subj}（原始分）` })
      } else {
        opts.push({ value: `subject:${subj}`, label: `${subj}（原始分）` })
        opts.push({ value: `subject_grade:${subj}`, label: `${subj}（等级分）` })
      }
      opts.push({ value: `subject_pct:${subj}`, label: `${subj}（年级前%）` })
    }
    if (opts.length === 0) {
      opts.push({ value: 'total:主三门', label: '主三门总分（分数）' })
    }
    return opts
  }, [subjects, totalTypes, scoreBasis])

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
      setError('基准场与目标场不能为同一场考试，请选择两场不同考次')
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
            班级两场配对对比
          </CardTitle>
          <CardDescription>
            至少导入两场考试后，可按同人交集比较两场绝对变化、分组中位变化与组内换位。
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
              班级两场配对对比（同人交集）
            </CardTitle>
            <CardDescription className="mt-1">
              仅使用两场均有效的同一学生计算，公开剔除人数与小样本限制；绝对提升与分组中位变化独立于组内换位。
            </CardDescription>
          </div>
          {data?.small_sample ? <Badge variant="warning">样本&lt;5（小样本）</Badge> : null}
        </div>
        <div className="flex flex-wrap items-end gap-3 print:hidden">
          <div className="space-y-1">
            <label className="text-xs font-medium text-slate-500">基准场（前）</label>
            <ExamSelect
              exams={examAOptions}
              value={examA}
              onChange={setExamA}
              ariaLabel="配对基准考试"
              className="h-8 w-[210px] max-w-full text-xs"
            />
          </div>
          <div className="space-y-1">
            <label className="text-xs font-medium text-slate-500">目标场（后）</label>
            <ExamSelect
              exams={examBOptions}
              value={examB}
              onChange={setExamB}
              ariaLabel="配对目标考试"
              className="h-8 w-[210px] max-w-full text-xs"
            />
          </div>
          <div className="space-y-1">
            <label className="text-xs font-medium text-slate-500">对比口径</label>
            <Select value={metric} onValueChange={setMetric}>
              <SelectTrigger className="h-8 w-[190px] text-xs" aria-label="配对对比口径">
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
            <span>配对对比暂不可用：{error}</span>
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

            {/* 摘要指标卡：同人配对数 / 剔除人数 / 整体中位变化 / 实际改善分布 */}
            <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
              <div className="rounded-lg border border-slate-200 bg-slate-50/70 p-3">
                <p className="text-xs text-slate-500">两场可比同人</p>
                <p className="mt-1 text-lg font-semibold tabular-nums text-slate-900">
                  {String(data.paired_count)} 人
                </p>
                <p className="mt-0.5 text-[11px] text-slate-400">
                  剔除 {String(data.excluded_count)} 人（仅前 {String(data.only_a_count)} / 仅后 {String(data.only_b_count)} / 均缺 {String(data.both_missing_count)}
                  {data.column_mismatch_count ? ` / 换列 ${String(data.column_mismatch_count)}` : ''}）
                </p>
              </div>
              <div className="rounded-lg border border-slate-200 bg-slate-50/70 p-3">
                <p className="text-xs text-slate-500">整体中位变化</p>
                <p className="mt-1 text-lg font-semibold tabular-nums text-slate-900">
                  {formatSignedDelta(data.median_delta, data.unit)}
                </p>
                <p className="mt-0.5 text-[11px] text-slate-400">
                  中位 {formatScore(data.median_a)} → {formatScore(data.median_b)}
                </p>
              </div>
              <div className="rounded-lg border border-slate-200 bg-slate-50/70 p-3">
                <p className="text-xs text-slate-500">绝对变化分布</p>
                <p className="mt-1 text-sm font-semibold tabular-nums text-slate-900">
                  <span className="text-emerald-700">升 {String(data.improved_count)}</span>
                  {' · '}
                  <span className="text-slate-500">平 {String(data.unchanged_count)}</span>
                  {' · '}
                  <span className="text-rose-700">降 {String(data.declined_count)}</span>
                </p>
                <p className="mt-0.5 text-[11px] text-slate-400">按实际{data.metric_label}变化判定</p>
              </div>
              <div className="rounded-lg border border-slate-200 bg-slate-50/70 p-3">
                <p className="text-xs text-slate-500">组内换位（单列）</p>
                <p className="mt-1 text-lg font-semibold tabular-nums text-slate-900">
                  {String(data.rank_swap_count)} 人
                </p>
                <p className="mt-0.5 text-[11px] text-slate-400">仅反映组内相对位次，不判无人改善</p>
              </div>
            </div>

            <p className="rounded-lg bg-slate-50 px-3 py-2 text-xs text-slate-600">{data.summary_note}</p>

            {/* 分组中位变化 */}
            {data.groups.length > 0 ? (
              <div className="space-y-2">
                <h4 className="flex items-center gap-1.5 text-xs font-semibold text-slate-700">
                  <TrendingUp className="h-3.5 w-3.5 text-brand-500" />
                  分组中位变化
                </h4>
                <div className="overflow-x-auto rounded-lg border border-slate-200">
                  <Table className="text-xs">
                    <TableHeader>
                      <TableRow className="bg-slate-50">
                        <TableHead>分组</TableHead>
                        <TableHead className="text-right">配对人数</TableHead>
                        <TableHead className="text-right">基准中位</TableHead>
                        <TableHead className="text-right">目标中位</TableHead>
                        <TableHead className="text-right">中位变化</TableHead>
                        <TableHead className="text-right">升 / 平 / 降</TableHead>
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

            {/* 组内换位单列 */}
            <div className="space-y-2 rounded-lg border border-slate-200 bg-slate-50/40 p-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h4 className="text-xs font-semibold text-slate-700">组内换位单列（相对位次）</h4>
                <span className="text-[11px] text-slate-500">{data.rank_swap_note}</span>
              </div>
              {data.rank_swaps.length === 0 ? (
                <p className="text-xs text-slate-500">
                  本次配对样本中无组内名次换位（例如全员同步提升或保持原相对顺序）；是否改善请以上方「整体中位变化」与「绝对变化分布」为准。
                </p>
              ) : (
                <div className="overflow-x-auto">
                  <Table className="text-xs">
                    <TableHeader>
                      <TableRow>
                        <TableHead>学生</TableHead>
                        <TableHead className="text-right">基准值</TableHead>
                        <TableHead className="text-right">目标值</TableHead>
                        <TableHead className="text-right">绝对变化</TableHead>
                        <TableHead className="text-right">组内名次</TableHead>
                        <TableHead className="text-right">组内换位</TableHead>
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
