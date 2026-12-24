'use client'

/**
 * C2/#15：班级横向「考前提交率 × 成绩」分层相关卡（教研详情页专用）。
 *
 * 消费 GET /api/v1/{domain}/diagnosis/correlation（P2-C1）：
 * - 分层 = 该场学校段位（高分/临界/薄弱）+ 全班，每层 n<8 / 零方差 /
 *   分母未知占比>50% 时不输出系数（层内分组与不可算原因如实展示）；
 * - 只描述统计共变：不输出各科「缺交拖成绩」排名，不构成因果结论，
 *   也不据此给作业布置剂量建议（观察性限制随响应 note 展示）。
 */

import { useEffect, useState } from 'react'
import { AlertCircle, RefreshCw } from 'lucide-react'
import {
  diagnosisCorrelation,
  type DiagnosisCorrelationResponse,
  type HomeworkScopeQuery,
  type WorkspaceMode,
} from '@/lib/api-v1'
import { apiErrorMessage } from '@/components/link/error-text'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { Skeleton } from '@/components/ui/skeleton'

const selectClass = 'h-9 w-full min-w-0 rounded-md border border-slate-200 bg-white py-1 pl-2 text-sm'
const LAYER_ORDER = ['all', 'high_score', 'critical', 'weak'] as const

function layerReason(reason: string | null): string {
  const labels: Record<string, string> = {
    n_too_small: '覆盖分层配对少于 8 对，不输出系数',
    zero_variance: '提交率或成绩零方差，不输出系数',
    denominator_unknown_over_half: '分母未知学生过半，不输出系数',
    band_unavailable: '教学域无总分行，段位层不可用',
    exam_date_missing: '考试日期缺失，整体不可计算',
    no_valid_exam_score: '该场无有效成绩，整体不可计算',
  }
  return reason ? labels[reason] ?? reason : '已配对'
}

export function ClassCorrelationCard({ mode, scopeQ, scopeSubject, examNames }: {
  mode: WorkspaceMode
  scopeQ: HomeworkScopeQuery
  scopeSubject: string | null
  /** 教研页可读考试清单（名称，倒序），供选择锚点考试。 */
  examNames: string[]
}) {
  const teaching = mode === 'teaching'
  const [exam, setExam] = useState(examNames[0] ?? '')
  const [windowDays, setWindowDays] = useState<14 | 30>(14)
  const [nonce, setNonce] = useState(0)
  const [data, setData] = useState<DiagnosisCorrelationResponse | null>(null)
  const [error, setError] = useState<string | null>(null)

  // 考试清单由教研页异步加载：首次渲染可能还没有数据，列表到达后回填默认选中。
  useEffect(() => {
    if (!exam && examNames.length > 0) setExam(examNames[0])
  }, [exam, examNames])

  useEffect(() => {
    let cancelled = false
    setData(null)
    setError(null)
    if (!exam) return
    diagnosisCorrelation(mode, {
      ...scopeQ,
      exam_name: exam,
      window_days: windowDays,
      subject: teaching ? undefined : scopeSubject ?? undefined,
    }).then(result => { if (!cancelled) setData(result) })
      .catch((err: unknown) => { if (!cancelled) setError(apiErrorMessage(err)) })
    return () => { cancelled = true }
  }, [mode, scopeQ, exam, windowDays, nonce, scopeSubject, teaching])

  return <Card className="min-w-0" data-testid="class-correlation-card">
    <CardHeader>
      <CardTitle>班级提交率 × 成绩（分层对照）</CardTitle>
      <CardDescription>同一场考试里，考前提交率较高的学生成绩是否也较高。分层展示，配对少于 8 对的层不输出系数；这只是统计共变，不表示缺交拖了成绩，也不据此增减作业。</CardDescription>
    </CardHeader>
    <CardContent className="space-y-4">
      <div className="grid items-end gap-3 sm:grid-cols-2 xl:grid-cols-[2fr_1fr_auto]">
        <label className="min-w-0 space-y-1 text-xs text-slate-600"><span>考试</span>
          <select aria-label="班级相关考试" value={exam} onChange={e => setExam(e.target.value)} className={selectClass}>
            {examNames.map(name => <option key={name} value={name}>{name}</option>)}
          </select>
        </label>
        <label className="min-w-0 space-y-1 text-xs text-slate-600"><span>考前窗口</span>
          <select aria-label="班级相关窗口" value={windowDays} onChange={e => setWindowDays(Number(e.target.value) as 14 | 30)} className={selectClass}>
            <option value={14}>考前14天</option>
            <option value={30}>考前30天</option>
          </select>
        </label>
        <Button variant="outline" disabled={!exam} onClick={() => setNonce(n => n + 1)}><RefreshCw className="mr-1 h-4 w-4" />重新计算</Button>
      </div>
      {error && <div role="alert" className="flex items-start gap-2 rounded-lg bg-rose-50 p-3 text-sm text-rose-700"><AlertCircle className="mt-0.5 h-4 w-4 shrink-0" /><span>{error}</span></div>}
      {!data && !error && exam && <div role="status" aria-label="正在计算班级相关"><Skeleton className="h-32 w-full" /></div>}
      {data && <>
        <div className="grid gap-2 sm:grid-cols-2 xl:grid-cols-4">
          {LAYER_ORDER.filter(key => data.layers[key]).map(key => {
            const layer = data.layers[key]
            return <div key={key} className={`min-w-0 rounded-lg border p-3 ${layer.status === 'ok' ? 'border-sky-100 bg-sky-50/40' : 'border-slate-100 bg-slate-50'}`}>
              <h4 className="text-sm font-medium text-slate-700">{layer.label}</h4>
              <p className="mt-2 text-lg font-semibold tabular-nums text-slate-800">
                {layer.status === 'ok' && layer.r != null ? `r = ${layer.r.toFixed(3)}` : '不可计算'}
              </p>
              <p className="mt-1 text-xs text-slate-500">{layer.status === 'ok' && layer.rho != null ? `Spearman ρ = ${layer.rho.toFixed(3)} · ` : ''}配对 {String(layer.n)} 对</p>
              {layer.status !== 'ok' && layer.reason && <p className="mt-2 text-xs text-amber-700">{layerReason(layer.reason)}</p>}
            </div>
          })}
        </div>
        {data.status === 'not_computable' && data.missing_reason && <p className="rounded-lg bg-amber-50 p-3 text-sm text-amber-800">{layerReason(data.missing_reason)}</p>}
        <p className="text-xs leading-relaxed text-slate-500">
          {data.exam_date ? `考试日期 ${data.exam_date} · ` : ''}窗口 {data.window_start ?? '—'} ～ {data.window_end ?? '—'} ·
          有成绩 {String(data.sample.exam_score_n)} 人，配对 {String(data.sample.paired_n)} 人
          {data.sample.excluded_batches_denominator_unknown > 0 ? `，${String(data.sample.excluded_batches_denominator_unknown)} 个批次因应交快照为空整批剔除` : ''}。
          层内分组按该场学校段位；r/ρ 为正表示提交率越高成绩越高。{data.note}
        </p>
      </>}
      {!exam && <p className="text-sm text-slate-500">当前范围没有可读考试。</p>}
    </CardContent>
  </Card>
}
