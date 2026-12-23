'use client'

/**
 * 工作台首页「均分对照 / 教学班对比」卡片（Issue #5 / A3）。
 *
 * 与 A2（#4 趋势区）严格解耦，仅负责首页右侧均分对照区：
 * 1. 班主任模式：保留各科原始均分并列查数，绝不新增跨学科强弱推断。
 * 2. 教学模式：明确标明「仅任教班样本，非全级」，同人重叠时不合并均分。
 * 3. 自算分布展示中位数及中间 50% 区间（P25–P75），列明算法（R-7 线性插值）；
 *    极值（最高/最低）与标准差默认折叠。
 * 4. 彻底移除 `Math.min(100, value)` 截顶：按真实满分绘图（150 分卷均分 120 占比 80% 不截顶），
 *    满分不明或超满分时退回纯数值展示。
 */

import type {
  HomeroomSubjectStat,
  TeachingClassCompareItem,
  TeachingClassCompareResponse,
  WorkspaceMode,
} from '@/lib/api-v1'
import {
  proportionalBarWidthPct,
  QUANTILE_METHOD_LABEL,
  SMALL_SAMPLE_THRESHOLD,
} from '@/lib/class-compare'
import { formatScore } from '@/components/scores/shared'
import { CardFoldToggle } from '@/components/dashboard/card-fold'
import { Badge } from '@/components/ui/badge'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'

export interface DashboardCompareCardProps {
  mode: WorkspaceMode
  examName: string | null
  cohortSize: number | null
  subjectRows: HomeroomSubjectStat[]
  compareResponse: TeachingClassCompareResponse | null
  folded: boolean
  onToggleFold: () => void
}

interface CompareDisplayRow {
  key: string
  label: string
  value: number | null
  fullScore: number | null
  validCount: number
  expectedCount: number | null
  missingCount: number
  median: number | null
  q1: number | null
  q3: number | null
  max: number | null
  min: number | null
  stddev: number | null
  smallSample: boolean
}

function homeroomRowsOf(rows: HomeroomSubjectStat[]): CompareDisplayRow[] {
  return rows.map((row) => ({
    key: row.subject,
    label: row.subject,
    value: row.avg,
    fullScore: row.full_score ?? null,
    validCount: row.valid_count,
    expectedCount: null,
    missingCount: row.missing_count,
    median: row.median ?? null,
    q1: row.q1 ?? null,
    q3: row.q3 ?? null,
    max: row.max,
    min: row.min,
    stddev: row.stddev ?? null,
    smallSample: Boolean(row.small_sample) || row.valid_count < SMALL_SAMPLE_THRESHOLD,
  }))
}

function teachingRowsOf(rows: TeachingClassCompareItem[]): CompareDisplayRow[] {
  return rows.map((row) => ({
    key: String(row.teaching_class_id),
    label: row.class_label,
    value: row.subject_avg,
    fullScore: row.full_score ?? null,
    validCount: row.member_count,
    expectedCount: row.expected_count ?? null,
    missingCount: row.missing_count ?? 0,
    median: row.median ?? null,
    q1: row.q1 ?? null,
    q3: row.q3 ?? null,
    max: row.max ?? null,
    min: row.min ?? null,
    stddev: row.stddev ?? null,
    smallSample: Boolean(row.small_sample) || row.member_count < SMALL_SAMPLE_THRESHOLD,
  }))
}

export function DashboardCompareCard({
  mode,
  examName,
  cohortSize,
  subjectRows,
  compareResponse,
  folded,
  onToggleFold,
}: DashboardCompareCardProps) {
  const rows =
    mode === 'homeroom'
      ? homeroomRowsOf(subjectRows)
      : teachingRowsOf(compareResponse?.classes ?? [])
  const sampleSummary = mode === 'teaching' ? (compareResponse?.sample_summary ?? null) : null
  const compareWarnings = mode === 'teaching' ? (compareResponse?.warnings ?? []) : []
  const hasOverlap = mode === 'teaching' && Boolean(compareResponse?.has_population_overlap)
  const hasSmallSample =
    rows.some((r) => r.smallSample && r.validCount > 0) ||
    Boolean(mode === 'teaching' && compareResponse?.small_sample)

  const anyKnownFullScore = rows.some((r) => proportionalBarWidthPct(r.value, r.fullScore) != null)
  const anyNumericOnly = rows.some(
    (r) => r.value != null && proportionalBarWidthPct(r.value, r.fullScore) == null,
  )

  return (
    <Card>
      <CardHeader className="flex-row items-start justify-between space-y-0">
        <div className="min-w-0 space-y-1">
          <CardTitle className="flex flex-wrap items-center gap-2">
            <span>{mode === 'homeroom' ? '最近一次学科表现' : '教学班对比'}</span>
            <Badge variant="outline" className="text-[10px]">
              {mode === 'homeroom' ? '本班明细自算' : '仅任教班样本 · 非全级'}
            </Badge>
            {hasSmallSample ? (
              <Badge variant="warning" className="text-[10px]">
                样本不足
              </Badge>
            ) : null}
          </CardTitle>
          <CardDescription>
            {mode === 'homeroom'
              ? `各科原始均分并列查数（不做跨学科强弱推断）${examName ? ` · ${examName}` : ''}${cohortSize != null ? ` · 范围 ${String(cohortSize)} 人` : ''}`
              : `任教班样本均分，不冒充官方年级排名${examName ? ` · ${examName}` : ''} · 覆盖 ${String(rows.length)} 个任教班`}
          </CardDescription>
        </div>
        <CardFoldToggle folded={folded} onToggle={onToggleFold} />
      </CardHeader>

      {folded ? null : (
        <CardContent className="space-y-3">
          {/* 教学模式样本汇总与重叠提示 */}
          {mode === 'teaching' && (sampleSummary || hasOverlap || compareWarnings.length > 0) ? (
            <div className="rounded-lg border border-slate-200 bg-slate-50/70 px-3 py-2 text-[11px] text-slate-600">
              {hasOverlap ? (
                <p className="text-amber-700">
                  检测到同人重叠（同一学生跨多个任教班），不合并计算总体均分。
                </p>
              ) : sampleSummary ? (
                <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                  <span className="font-medium text-slate-700">
                    {sampleSummary.label ?? '任教班样本加权均分（非全级）'}：
                    {formatScore(sampleSummary.value)}
                  </span>
                  <span>
                    分母：实考 {String(sampleSummary.denominator ?? '—')} 人
                    {sampleSummary.total_expected_count != null
                      ? ` / 应考 ${String(sampleSummary.total_expected_count)} 人`
                      : ''}
                  </span>
                  {sampleSummary.median != null ? (
                    <span>
                      中位数 {formatScore(sampleSummary.median)}
                      {sampleSummary.q1 != null && sampleSummary.q3 != null
                        ? ` · 中间50% ${formatScore(sampleSummary.q1)}–${formatScore(sampleSummary.q3)}`
                        : ''}
                    </span>
                  ) : null}
                </div>
              ) : null}
              {compareWarnings.length > 0 && !hasOverlap ? (
                <p className="mt-1 text-amber-700">{compareWarnings.join('；')}</p>
              ) : null}
            </div>
          ) : null}

          {rows.length === 0 ? (
            <p className="py-8 text-center text-sm text-slate-400">暂无可对比数据</p>
          ) : (
            <div className="space-y-2.5">
              {rows.map((row) => {
                const widthPct = proportionalBarWidthPct(row.value, row.fullScore)
                const hasIqr = row.q1 != null && row.q3 != null
                return (
                  <div
                    key={row.key}
                    className="rounded-lg border border-slate-100 bg-slate-50/40 px-3 py-2 text-xs"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex min-w-0 items-center gap-1.5">
                        <span className="truncate font-medium text-slate-700" title={row.label}>
                          {row.label}
                        </span>
                        <span className="text-[11px] text-slate-400 tabular-nums">
                          实考 {String(row.validCount)}
                          {row.expectedCount != null ? `/${String(row.expectedCount)}` : ''} 人
                        </span>
                        {row.smallSample && row.validCount > 0 ? (
                          <Badge variant="warning" className="px-1.5 py-0 text-[10px]">
                            样本&lt;5
                          </Badge>
                        ) : null}
                      </div>
                      <div className="flex items-baseline gap-1.5 tabular-nums">
                        <span className="text-sm font-semibold text-slate-900">
                          {formatScore(row.value)}
                        </span>
                        {row.fullScore != null && widthPct != null ? (
                          <span className="text-[10px] text-slate-400">
                            / {String(row.fullScore)}
                          </span>
                        ) : row.value != null ? (
                          <span className="text-[10px] text-slate-400">满分不明·仅数值</span>
                        ) : null}
                      </div>
                    </div>

                    {/* 仅当真实满分明确且值未超满分时按 value / fullScore 绘制比例条（150 分卷 120 → 80% 不截顶） */}
                    {widthPct != null ? (
                      <div
                        className="mt-1.5 h-2 overflow-hidden rounded-full bg-slate-100"
                        aria-label={`${row.label}按满分${String(row.fullScore)}绘图`}
                      >
                        <div
                          className="h-full rounded-full bg-gradient-to-r from-[#35b9e9] to-[#1f7fd6]"
                          style={{ width: `${String(widthPct)}%` }}
                        />
                      </div>
                    ) : null}

                    {/* 自算分布中位数与中间 50% 区间 */}
                    {row.median != null ? (
                      <div className="mt-1 flex flex-wrap gap-x-3 gap-y-0.5 text-[11px] text-slate-500 tabular-nums">
                        <span>中位数 {formatScore(row.median)}</span>
                        <span>
                          中间 50%：{hasIqr ? `${formatScore(row.q1)}–${formatScore(row.q3)}` : '—（样本<4）'}
                        </span>
                      </div>
                    ) : null}
                  </div>
                )
              })}

              {/* 绘图口径提示 */}
              {anyNumericOnly ? (
                <p className="text-[11px] text-slate-400">
                  {anyKnownFullScore
                    ? '已标明满分的科目/班级按真实满分比例绘图，满分不明项仅以数值展示（不按 100 分截顶）。'
                    : '未标明真实满分，全部按原始数值展示（不按 100 分假设绘图或截顶）。'}
                </p>
              ) : null}

              {/* 极值、标准差与分位数算法默认折叠 */}
              <details className="rounded-lg border border-slate-200/80 bg-slate-50/50 px-3 py-2 text-[11px] text-slate-600">
                <summary className="cursor-pointer select-none font-medium text-slate-700">
                  展开极值、标准差与算法说明
                </summary>
                <div className="mt-2 space-y-1.5">
                  {rows.map((row) => (
                    <div
                      key={row.key}
                      className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 pb-1 last:border-b-0 last:pb-0 tabular-nums"
                    >
                      <span className="font-medium text-slate-700">{row.label}</span>
                      <span className="text-slate-500">
                        最高 {formatScore(row.max)} · 最低 {formatScore(row.min)} · σ{' '}
                        {formatScore(row.stddev)} · 缺考 {String(row.missingCount)} 人
                      </span>
                    </div>
                  ))}
                  <p className="pt-1 text-[10px] leading-relaxed text-slate-400">
                    分位数算法：{QUANTILE_METHOD_LABEL}；标准差为总体标准差（σ）。
                    {mode === 'homeroom'
                      ? '各科满分与难度不同，仅并列查数，不作跨学科强弱推断。'
                      : '仅反映本人任教班样本，不代表全年级官方分布。'}
                  </p>
                </div>
              </details>
            </div>
          )}
        </CardContent>
      )}
    </Card>
  )
}
