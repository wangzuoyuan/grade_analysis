'use client'

/**
 * B6 (#13) 教研页「预警有效性」面板：按规则和窗口展示已核查分母、有帮助
 * 占比、重复率、误报、补选、未提醒抽查、复查完成率与导入至首次响应耗时。
 *
 * 口径纪律（与后端 alert_effectiveness 同源）：
 * - 分母为零显示「暂无」；未核查不计入任何占比；
 * - 补选数绝不当作漏报率；漏报率只按已核查抽查样本计，样本量小只展示事实；
 * - 全部输出只陈述事实，不宣称干预因果效果（limitations 随响应展示）。
 */

import { useCallback, useEffect, useState } from 'react'

import {
  checkMissedAlertSample,
  fetchAlertEffectiveness,
  generateMissedAlertSamples,
  type AlertEffectivenessResponse,
  type MissedAlertSampleRow,
  type NoteScopeQuery,
  type WorkspaceMode,
} from '@/lib/api-v1'
import { subscribeAlertFeedbackChanged } from '@/lib/alert-feedback-sync'

const selectClass = 'h-9 w-full rounded-lg border border-slate-200 bg-white pl-2 text-sm text-slate-700'

function examValueKey(exam: { exam_name: string; exam_key?: string }): string {
  return exam.exam_key ?? exam.exam_name
}
function examDisplayLabel(exam: { exam_name: string; exam_date: string | null }): string {
  return exam.exam_date ? `${exam.exam_name}（${exam.exam_date}）` : exam.exam_name
}

function StatCard({ label, value, hint, testId }: { label: string; value: string; hint?: string; testId?: string }) {
  return (
    <div data-testid={testId} className="rounded-lg border border-slate-100 bg-white p-3">
      <p className="text-xs text-slate-500">{label}</p>
      <p className="mt-1 text-xl font-semibold text-slate-800">{value}</p>
      {hint ? <p className="mt-1 text-[11px] leading-4 text-slate-400">{hint}</p> : null}
    </div>
  )
}

const SAMPLE_STATUS_LABELS: Record<string, string> = {
  pending: '未核查',
  not_missing: '提醒合理缺失',
  missed: '系统漏报',
  skipped: '跳过',
}

export function AlertEffectiveness({ mode, scopeQ }: { mode: WorkspaceMode; scopeQ: NoteScopeQuery }) {
  const [data, setData] = useState<AlertEffectivenessResponse | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [examKey, setExamKey] = useState('')
  const [generating, setGenerating] = useState(false)
  const [sampleNote, setSampleNote] = useState<string | null>(null)

  const load = useCallback(
    (chosenExamKey: string) => {
      setData(null)
      setError(null)
      fetchAlertEffectiveness(mode, { ...scopeQ, exam_key: chosenExamKey || undefined })
        .then(setData)
        .catch((e) => setError(e instanceof Error ? e.message : '预警有效性统计加载失败'))
    },
    [mode, scopeQ],
  )

  useEffect(() => {
    load(examKey)
  }, [load, examKey])
  // 反馈提交/撤回后刷新统计（与队列同一广播；PR #38 审核）。
  useEffect(() => subscribeAlertFeedbackChanged(() => load(examKey)), [load, examKey])

  async function generateSamples() {
    setGenerating(true)
    setSampleNote(null)
    try {
      const result = await generateMissedAlertSamples(mode, scopeQ)
      setSampleNote(
        result.reused
          ? '已返回当日既有抽查批次（同一天不重复抽样）。'
          : `已生成 ${result.samples.length} 条抽查样本。${result.note ? ` ${result.note}` : ''}`,
      )
      load(examKey)
    } catch (e) {
      setSampleNote(e instanceof Error ? e.message : '抽查样本生成失败')
    } finally {
      setGenerating(false)
    }
  }

  async function checkSample(row: MissedAlertSampleRow, check: 'not_missing' | 'missed' | 'skipped') {
    try {
      await checkMissedAlertSample(mode, {
        person_id: row.person_id,
        batch_id: row.batch_id,
        check,
      }, scopeQ)
      load(examKey)
    } catch (e) {
      setSampleNote(e instanceof Error ? e.message : '核查保存失败')
    }
  }

  const sampling = data?.missed_alert_sampling

  return (
    <div data-testid="alert-effectiveness" className="space-y-5">
      {error ? (
        <div role="alert" className="rounded-lg bg-amber-50 p-4 text-sm text-amber-800">
          {error}
          <button type="button" onClick={() => load(examKey)} className="ml-3 underline">重试</button>
        </div>
      ) : null}
      {!error && !data ? <p role="status" className="py-6 text-sm text-slate-500">正在统计预警有效性…</p> : null}
      {data ? (
        <>
          <div className="flex flex-wrap items-end gap-3">
            <label className="w-64 space-y-1 text-xs text-slate-500">
              <span>窗口（起点考试，留空为本学年全部）</span>
              <select aria-label="统计窗口起点考试" className={selectClass} value={examKey} onChange={(e) => setExamKey(e.target.value)}>
                <option value="">本学年全部</option>
                {(data.exams ?? []).map((exam) => (
                  <option key={examValueKey(exam)} value={examValueKey(exam)}>
                    {examDisplayLabel(exam)}
                  </option>
                ))}
              </select>
            </label>
            <p className="text-xs leading-5 text-slate-500">{data.window_note}</p>
          </div>

          <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
            <StatCard testId="alert-coverage" label={`提醒覆盖（已核查/全部 · ${data.rules_version}）`} value={data.totals.coverage_text} hint="未核查不计入占比" />
            <StatCard testId="alert-helpful" label="有帮助占比（有帮助/已核查）" value={data.totals.helpful_text} hint="分母为零时显示暂无" />
            <StatCard testId="alert-review-completion" label="复查完成率（已结案目标/全部目标）" value={data.review_completion.completion_text} hint={`dismissed ${data.review_completion.dismissed_n} 单列 · 只说明已回看，不是干预效果`} />
            <StatCard testId="alert-lead-time" label="导入至首次响应耗时（中位数）" value={data.lead_time.median_hours != null ? `${data.lead_time.median_hours} 小时` : '暂无'} hint={`首次反馈/建档 · 样本 ${data.lead_time.samples_n} · 补录排除 ${data.lead_time.excluded_negative_n} · 缺导入时刻 ${data.lead_time.missing_import_time_n}`} />
          </div>

          <div className="overflow-x-auto">
            <table className="min-w-full text-sm" data-testid="alert-effectiveness-table">
              <thead>
                <tr className="border-b border-slate-200 text-left text-xs text-slate-500">
                  <th className="px-2 py-2">规则</th>
                  <th className="px-2 py-2">提醒数</th>
                  <th className="px-2 py-2">已核查（覆盖）</th>
                  <th className="px-2 py-2">有帮助</th>
                  <th className="px-2 py-2">重复率</th>
                  <th className="px-2 py-2">误报</th>
                  <th className="px-2 py-2">数据有误</th>
                </tr>
              </thead>
              <tbody>
                {data.rules.length === 0 ? (
                  <tr>
                    <td colSpan={7} className="px-2 py-6 text-center text-sm text-slate-400">
                      当前窗口暂无系统提醒（分母为零显示暂无）
                    </td>
                  </tr>
                ) : (
                  data.rules.map((rule) => (
                    <tr key={rule.rule_key} data-testid="alert-effectiveness-rule-row" className="border-b border-slate-100">
                      <td className="px-2 py-2">
                        <p className="font-medium text-slate-700">{rule.label}</p>
                        <p className="text-[11px] text-slate-400">{rule.kind}{rule.fact_code ? ` · ${rule.fact_code}` : ''} · {rule.rules_version ?? '—'}</p>
                      </td>
                      <td className="px-2 py-2 text-slate-700">{rule.total_alerts}</td>
                      <td className="px-2 py-2 text-slate-700">{rule.reviewed_n}（{rule.coverage_text}）</td>
                      <td className="px-2 py-2 text-slate-700">{rule.helpful_text}</td>
                      <td className="px-2 py-2 text-slate-700">{rule.duplicate_text}</td>
                      <td className="px-2 py-2 text-slate-700">{rule.false_positive_text}</td>
                      <td className="px-2 py-2 text-slate-700">{rule.bad_data_text}</td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>

          <div className="grid gap-3 lg:grid-cols-2">
            <div className="rounded-lg border border-slate-100 p-3" data-testid="alert-supplements">
              <p className="text-sm font-medium text-slate-700">教师补选</p>
              <p className="mt-1 text-lg font-semibold text-slate-800">
                {data.supplements.manual_add_total} 人次
                <span className="ml-2 text-sm font-normal text-slate-500">
                  原已提醒 {data.supplements.already_warned_n} · 系统未提醒 {data.supplements.not_already_warned_n}
                  {data.supplements.unknown_n > 0 ? ` · 旧数据未记录 ${data.supplements.unknown_n}` : ''}
                </span>
              </p>
              <p className="mt-1 text-[11px] leading-4 text-slate-400">{data.supplements.note}</p>
            </div>
            <div className="rounded-lg border border-slate-100 p-3" data-testid="alert-sampling">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <p className="text-sm font-medium text-slate-700">未提醒抽查</p>
                <button
                  type="button"
                  data-testid="generate-missed-samples"
                  disabled={generating}
                  onClick={() => void generateSamples()}
                  className="rounded-md border border-slate-200 px-2 py-1 text-xs text-slate-600 hover:border-brand-300 disabled:opacity-50"
                >
                  {generating ? '生成中…' : '生成/查看本批抽查样本'}
                </button>
              </div>
              <p className="mt-1 text-lg font-semibold text-slate-800">
                漏报 {sampling?.missed_ratio_text ?? '暂无'}
                <span className="ml-2 text-sm font-normal text-slate-500">
                  抽查 {sampling?.sampled_n ?? 0} · 已核查 {sampling?.checked_n ?? 0} · 未核查 {sampling?.pending_n ?? 0}
                </span>
              </p>
              {sampleNote ? <p role="status" className="mt-1 text-[11px] text-slate-500">{sampleNote}</p> : null}
              {sampling?.latest_samples?.length ? (
                <ul className="mt-2 space-y-1.5">
                  {sampling.latest_samples.map((sample) => (
                    <li key={sample.person_id} data-testid="missed-alert-sample-row" className="flex flex-wrap items-center gap-1.5 text-xs">
                      <span className="min-w-[5rem] font-medium text-slate-700">{sample.name ?? `学生 ${sample.person_id}`}</span>
                      <span className={`rounded px-1.5 py-0.5 ${sample.check_status === 'missed' ? 'bg-rose-50 text-rose-700' : sample.check_status === 'not_missing' ? 'bg-emerald-50 text-emerald-700' : sample.check_status === 'skipped' ? 'bg-slate-100 text-slate-500' : 'bg-amber-50 text-amber-700'}`}>
                        {SAMPLE_STATUS_LABELS[sample.check_status] ?? sample.check_status}
                      </span>
                      {sample.check_status === 'pending' ? (
                        <>
                          <button type="button" data-testid={`sample-missed-${sample.person_id}`} onClick={() => void checkSample(sample, 'missed')} className="rounded border border-rose-200 px-1.5 py-0.5 text-rose-700 hover:bg-rose-50">属漏报</button>
                          <button type="button" data-testid={`sample-not-missing-${sample.person_id}`} onClick={() => void checkSample(sample, 'not_missing')} className="rounded border border-emerald-200 px-1.5 py-0.5 text-emerald-700 hover:bg-emerald-50">合理缺失</button>
                          <button type="button" data-testid={`sample-skip-${sample.person_id}`} onClick={() => void checkSample(sample, 'skipped')} className="rounded border border-slate-200 px-1.5 py-0.5 text-slate-500 hover:bg-slate-50">跳过</button>
                        </>
                      ) : null}
                    </li>
                  ))}
                </ul>
              ) : null}
              <p className="mt-1 text-[11px] leading-4 text-slate-400">{sampling?.note ?? ''}</p>
            </div>
          </div>

          {data.historical_versions.length > 0 ? (
            <p className="text-xs text-slate-500" data-testid="alert-historical-versions">
              旧规则版本的反馈已保留：{data.historical_versions.map((v) => `${v.rules_version} ${v.feedback_n} 条`).join(' · ')}
            </p>
          ) : null}

          <div className="rounded-lg border border-slate-100 bg-slate-50/60 p-3">
            <p className="text-xs font-medium text-slate-500">口径与局限</p>
            <ul className="mt-1 space-y-1 text-[11px] leading-4 text-slate-500">
              {data.limitations.map((item, i) => (
                <li key={i}>· {item}</li>
              ))}
            </ul>
            <p className="mt-1 text-[11px] text-slate-400">口径版本 {data.calc_version} · 队列 {data.queue_calc_version} · 截至 {data.as_of}</p>
          </div>
        </>
      ) : null}
    </div>
  )
}
