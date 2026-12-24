'use client'

/**
 * P2-C2 教师行动首页卡（契约 docs/diagnosis-roadmap/p2-contracts.md §3）。
 *
 * 同源：全部数据 = GET /api/v1/homeroom/diagnosis/action-summary（后端从
 * B1 class_features + B2 classify_student 生成，前端绝不复算任何指标、
 * 类型或排序——只做契约 JSON 形状的展示）。
 *
 * 版式（契约 §3）：优先关注列表置顶（姓名 + 理由 + 直达学生页），随后
 * 趋势 / 结构 / 作业 / 待办四段摘要。
 *
 * 缺失纪律（契约 §0.3 / P1 §0）：数据缺失态（端点未部署/请求失败/范围无
 * 学生）如实显示，绝不伪造空分布或 0 填充；优先关注为空时如实说明
 * 「当前无对应类型学生」。待办 due_this_week 按计划复查日（review_date
 * 缺省回落档案日期，2026-09-29 起生效）落在近 7 天窗口的未关闭跟进计数
 * （后端 action.py 同一口径注释）。
 */

import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from 'react'
import Link from 'next/link'
import { CardFoldToggle, useCardFold } from '@/components/dashboard/card-fold'
import { MoreToggle } from '@/components/ui/more-toggle'
import {
  Activity,
  AlertTriangle,
  ClipboardList,
  LayoutDashboard,
  ListChecks,
  TrendingUp,
} from 'lucide-react'

import type { WorkspaceMode } from '@/lib/api-v1'
import {
  buildHomeroomReviewHref,
  subscribeFollowUpChanged,
  type FollowUpSectionSummary,
} from '@/lib/follow-up-sync'
import { useWorkspace } from '@/lib/workspace'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Skeleton } from '@/components/ui/skeleton'
import type { DiagnosisTypes } from '@/components/student/DiagnosisCard'

/* ------------------------------------------------------------------ */
/* 契约 §3 JSON 形状                                                    */
/* ------------------------------------------------------------------ */

/** GET /api/v1/homeroom/diagnosis/action-summary 的响应（契约 §3 + Issue #6 统一跟进摘要）。 */
export interface ActionSummary {
  calc_version: string
  /** A5 / #7：事实规则版本（优先关注按事实选人，与类型口径版本分开） */
  rules_version?: string
  /** 当前生效的规则阈值快照（随摘要输出，供查证） */
  thresholds?: Record<string, unknown>
  as_of: string
  priority_persons: Array<{
    person_id: number
    /** 契约形状的追加键：B1 class_features 同源名单，供「姓名+理由」展示。 */
    name: string | null
    /** 理由=事实句逐条并列（一条下降事实 + 作业事实），与 fact_codes 同序。 */
    reasons: string[]
    fact_codes?: string[]
    evidence_ref: { types: boolean; features: boolean }
  }>
  class_types?: Array<{ person_id: number; types: DiagnosisTypes }>
  sections: {
    trend_changes: { improving_n: number; declining_n: number }
    structure: { band_counts: { high_score: number; critical: number; weak: number } }
    homework: { risk_n: number; missing_30d_total: number }
    follow_ups: FollowUpSectionSummary
  }
}

export const ACTION_SUMMARY_ENDPOINT = '/api/v1/homeroom/diagnosis/action-summary'

interface SharedActionSummary {
  summary: ActionSummary | null
  loading: boolean
  error: string | null
}

const ActionSummaryContext = createContext<SharedActionSummary | null>(null)

export function useSharedActionSummary(): SharedActionSummary {
  const value = useContext(ActionSummaryContext)
  if (!value) throw new Error('首页诊断卡必须位于行动摘要数据容器内')
  return value
}

/** 取数助手（同源唯一入口；失败抛错由调用方如实显示缺失态）。 */
export async function fetchActionSummary(
  q: { academic_year_id?: number; class_id?: number } = {},
  signal?: AbortSignal,
): Promise<ActionSummary> {
  const params = new URLSearchParams()
  if (typeof q.academic_year_id === 'number') params.set('academic_year_id', String(q.academic_year_id))
  if (typeof q.class_id === 'number') params.set('class_id', String(q.class_id))
  const res = await fetch(`${ACTION_SUMMARY_ENDPOINT}?${params.toString()}`, {
    headers: { Accept: 'application/json' },
    cache: 'no-store',
    signal,
  })
  const body = (await res.json().catch(() => null)) as Record<string, unknown> | null
  if (!res.ok) {
    throw new Error(
      typeof body?.detail === 'string' ? body.detail : `行动摘要请求失败（HTTP ${res.status}）`,
    )
  }
  return body as unknown as ActionSummary
}

export function HomeroomActionSummaryProvider({ children }: { children: ReactNode }) {
  const { mode, filter, scope, scopeLoading, scopeError, generation } = useWorkspace()
  const [summary, setSummary] = useState<ActionSummary | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [loadedKey, setLoadedKey] = useState<string | null>(null)
  const [syncNonce, setSyncNonce] = useState(0)
  const reqRef = useRef(0)
  const requestKey = `${mode}:${filter.academic_year_id ?? ''}:${filter.class_id ?? ''}:${generation}:${syncNonce}:${scope?.as_of ?? ''}:${scope?.member_person_ids.join(',') ?? ''}`

  useEffect(() => {
    return subscribeFollowUpChanged(() => {
      setSyncNonce((n) => n + 1)
    })
  }, [])

  useEffect(() => {
    if (mode !== 'homeroom') return
    const req = ++reqRef.current
    setLoading(true)
    setError(null)
    setSummary(null)
    setLoadedKey(null)
    if (!scope || scopeLoading) {
      if (scopeError) {
        setError(scopeError.message)
        setLoadedKey(requestKey)
        setLoading(false)
      }
      return () => { reqRef.current += 1 }
    }
    const q: { academic_year_id?: number; class_id?: number } = {}
    if (typeof filter.academic_year_id === 'number') q.academic_year_id = filter.academic_year_id
    if (typeof filter.class_id === 'number') q.class_id = filter.class_id
    const controller = new AbortController()
    fetchActionSummary(q, controller.signal)
      .then((data) => {
        if (req !== reqRef.current) return
        setSummary(data)
        setLoadedKey(requestKey)
        setLoading(false)
      })
      .catch((reason: unknown) => {
        if (req !== reqRef.current) return
        setError(reason instanceof Error ? reason.message : '行动摘要加载失败')
        setLoadedKey(requestKey)
        setLoading(false)
      })
    return () => {
      controller.abort()
      reqRef.current += 1
    }
  }, [mode, filter.academic_year_id, filter.class_id, scope, scopeLoading, scopeError, generation, requestKey])

  return (
    <ActionSummaryContext.Provider value={{
      summary: loadedKey === requestKey ? summary : null,
      loading: loading || loadedKey !== requestKey,
      error: loadedKey === requestKey ? error : null,
    }}>
      {children}
    </ActionSummaryContext.Provider>
  )
}

/* ------------------------------------------------------------------ */
/* 四段摘要行（纯函数，输入=契约 §3 sections，便于契约测试直测）        */
/* ------------------------------------------------------------------ */

export interface ActionSectionRow {
  key: 'trend_changes' | 'structure' | 'homework' | 'follow_ups'
  label: string
  value: string
  /** 摘要卡点击直达目标（2026-10-22 需求①）：页面路径带 ?tab= 或本页锚点。 */
  href: string
}

const DASH = '—'

/** 四段摘要卡的跳转目标：趋势→成绩页「重点关注」标签；结构→成绩页「段位分布」
 * 标签；作业→作业跟进「作业管理」标签；待办→关注回看「已建档跟进复查」并带统一筛选参数。 */
const ACTION_SECTION_HREFS: Record<ActionSectionRow['key'], string> = {
  trend_changes: '/homeroom/scores?tab=focus',
  structure: '/homeroom/scores?tab=duanwei',
  homework: '/homeroom/homework?tab=overview',
  follow_ups: '/homeroom/research?tab=reviews&filter=due',
}

export function actionSectionRows(
  sections: ActionSummary['sections'] | null,
  scope: { academic_year_id?: number; class_id?: number } = {},
): ActionSectionRow[] {
  if (!sections) {
    return (
      [
        ['trend_changes', '趋势'],
        ['structure', '结构'],
        ['homework', '作业'],
        ['follow_ups', '待办'],
      ] as Array<[ActionSectionRow['key'], string]>
    ).map(([key, label]) => ({ key, label, value: DASH, href: '#' }))
  }
  const trend = sections.trend_changes
  const bands = sections.structure.band_counts
  const homework = sections.homework
  const follow = sections.follow_ups
  const dueCount = follow.due_n ?? follow.due_this_week
  return [
    {
      key: 'trend_changes',
      label: '趋势',
      href: ACTION_SECTION_HREFS.trend_changes,
      value: `进步 ${trend.improving_n} 人 · 退步 ${trend.declining_n} 人（近方向）`,
    },
    {
      key: 'structure',
      label: '结构',
      href: ACTION_SECTION_HREFS.structure,
      value: `高分段 ${bands.high_score} · 临界 ${bands.critical} · 薄弱 ${bands.weak}`,
    },
    {
      key: 'homework',
      label: '作业',
      href: ACTION_SECTION_HREFS.homework,
      value: `作业风险 ${homework.risk_n} 人 · 30 天缺交合计 ${homework.missing_30d_total} 次`,
    },
    {
      key: 'follow_ups',
      label: '待办',
      href: buildHomeroomReviewHref('due', scope),
      value: `未关闭跟进 ${follow.open_n} 条 · 到期未关闭 ${dueCount} 条`,
    },
  ]
}

/* ------------------------------------------------------------------ */
/* 首页行动卡                                                          */
/* ------------------------------------------------------------------ */

function ActionSummarySkeleton() {
  return (
    <Card>
      <CardHeader>
        <Skeleton className="h-5 w-44" />
        <Skeleton className="h-3 w-72" />
      </CardHeader>
      <CardContent className="space-y-3">
        <Skeleton className="h-10 w-full" />
        <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
          {Array.from({ length: 4 }).map((_, i) => (
            <Skeleton key={i} className="h-16 w-full" />
          ))}
        </div>
      </CardContent>
    </Card>
  )
}

export function HomeroomActionSummaryCard() {
  const { mode, filter, scope } = useWorkspace()
  const { summary, loading, error } = useSharedActionSummary()

  const scopeQ = {
    academic_year_id: typeof filter.academic_year_id === 'number' ? filter.academic_year_id : undefined,
    class_id: typeof filter.class_id === 'number' ? filter.class_id : undefined,
  }
  const rows = actionSectionRows(summary?.sections ?? null, scopeQ)
  const follow = summary?.sections.follow_ups ?? null
  const priority = summary?.priority_persons ?? []
  const cohortSize = scope?.member_person_ids?.length ?? 0
  // 卡片级折叠（状态本地记忆）；优先关注列表默认 4 条，超出走 MoreToggle
  const { folded, toggle } = useCardFold('homeroom:action-summary')
  const [priorityExpanded, setPriorityExpanded] = useState(false)

  if (mode !== 'homeroom') return null

  return (
    <Card>
      <CardHeader className="flex-row items-start justify-between space-y-0">
        <div>
          <CardTitle className="flex items-center gap-2">
            <LayoutDashboard className="h-4 w-4 text-brand-600" />
            行动首页 · 优先关注与摘要
          </CardTitle>
          <CardDescription
            title={
              summary?.rules_version
                ? `规则版本 ${summary.rules_version} · 口径版本 ${summary.calc_version}`
                : summary?.calc_version
                  ? `口径版本 ${summary.calc_version}`
                  : undefined
            }
          >
            优先关注 + 趋势/结构/作业/待办摘要（与学生页诊断卡、AI 助手同一数据源）
            {summary?.as_of ? ` · 截至 ${summary.as_of}` : ''}
          </CardDescription>
        </div>
        <CardFoldToggle folded={folded} onToggle={toggle} />
      </CardHeader>
      {folded ? null : (
      <CardContent className="space-y-4">
        {loading ? (
          <ActionSummarySkeleton />
        ) : error || !summary ? (
          /* 数据缺失态如实显示：端点未部署/请求失败，不伪造任何摘要 */
          <div className="flex flex-col items-start gap-1.5 rounded-lg border border-dashed border-slate-200 bg-slate-50 px-4 py-6">
            <span className="inline-flex items-center gap-1.5 text-sm text-slate-600">
              <AlertTriangle className="h-4 w-4" />
              行动摘要暂不可用（数据缺失）
            </span>
            {error && <span className="text-xs text-slate-400">{error}</span>}
            <span className="text-xs text-slate-400">
              行动摘要端点（/diagnosis/action-summary）尚未部署或当前范围暂无数据；不做估算填充。
            </span>
          </div>
        ) : cohortSize === 0 ? (
          <div className="flex flex-col items-center justify-center rounded-lg border border-dashed border-slate-200 bg-slate-50 px-4 py-8 text-center">
            <p className="text-sm text-slate-500">当前范围暂无学生，无法生成行动摘要</p>
            <p className="mt-1 text-xs text-slate-400">数据缺失态如实显示，不做任何估算。</p>
          </div>
        ) : (
          <>
            {/* 优先关注（置顶）：姓名 + 理由 + 直达学生页 */}
            <div>
              <div className="mb-1.5 flex items-center gap-1.5 text-xs font-medium text-slate-500">
                <ListChecks className="h-3.5 w-3.5" />
                优先关注（{priority.length} 人）
              </div>
              {priority.length === 0 ? (
                <div className="rounded-lg bg-emerald-50 px-3 py-2 text-xs text-emerald-700">
                  当前无成绩下滑或作业缺交的学生
                </div>
              ) : (
                <ul className="space-y-1.5">
                  {(priorityExpanded ? priority : priority.slice(0, 4)).map((item) => (
                    <li
                      key={item.person_id}
                      className="flex flex-wrap items-baseline gap-x-2 gap-y-1 rounded-lg bg-amber-50 px-3 py-2 text-xs"
                    >
                      <Link
                        href={`/homeroom/students/${encodeURIComponent(String(item.person_id))}/report`}
                        className="font-medium text-amber-900 underline-offset-2 hover:underline"
                      >
                        {item.name ?? `学生 ${item.person_id}`}
                      </Link>
                      {/* 理由=事实句逐条并列（一条下降事实 + 作业事实），不带类型标签 */}
                      {item.reasons.length > 0 ? (
                        item.reasons.map((reason) => (
                          <span key={reason} className="text-amber-800">
                            {reason}
                          </span>
                        ))
                      ) : (
                        <span className="text-amber-800">暂无判定依据说明</span>
                      )}
                      <Link
                        href={`/homeroom/students/${encodeURIComponent(String(item.person_id))}/report`}
                        className="ml-auto inline-flex items-center gap-0.5 whitespace-nowrap text-[11px] text-amber-700 underline-offset-2 hover:underline"
                      >
                        查看档案
                      </Link>
                    </li>
                  ))}
                </ul>
              )}
              {priority.length > 4 ? (
                <MoreToggle
                  hiddenCount={priority.length - 4}
                  unit="人"
                  expanded={priorityExpanded}
                  onToggle={() => setPriorityExpanded((v) => !v)}
                />
              ) : null}
            </div>

            {/* 趋势 / 结构 / 作业 / 待办四段摘要（整卡可点击直达，文案口径冻结不变） */}
            <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
              {rows.map((row) => {
                const sectionBody = (
                  <>
                    <div className="flex items-center gap-1.5 text-xs font-medium text-slate-500">
                      {row.key === 'trend_changes' ? (
                        <TrendingUp className="h-3.5 w-3.5" />
                      ) : row.key === 'structure' ? (
                        <Activity className="h-3.5 w-3.5" />
                      ) : (
                        <ClipboardList className="h-3.5 w-3.5" />
                      )}
                      {row.label}
                    </div>
                    <div className="mt-1 text-sm font-medium text-slate-800" title={row.value}>
                      {row.value}
                    </div>
                  </>
                )
                // 待办是本页锚点：原生 <a> 同页滚动；其余走 next/link 客户端跳转。
                // 两种包裹className一致，悬浮反馈 hover:border-slate-200 hover:bg-slate-50。
                return row.href.startsWith('#') ? (
                  <a
                    key={row.key}
                    href={row.href}
                    className="block rounded-lg border border-slate-100 px-3 py-2.5 transition-colors hover:border-slate-200 hover:bg-slate-50"
                  >
                    {sectionBody}
                  </a>
                ) : (
                  <Link
                    key={row.key}
                    href={row.href}
                    className="block rounded-lg border border-slate-100 px-3 py-2.5 transition-colors hover:border-slate-200 hover:bg-slate-50"
                  >
                    {sectionBody}
                  </Link>
                )
              })}
            </div>

            {/* 统一复查直达条（首页各数字与复查页共用同一筛选与作用域参数） */}
            {follow ? (
              <div
                data-testid="homeroom-followup-links"
                className="space-y-2 rounded-lg border border-sky-100 bg-sky-50/40 px-3 py-2.5"
              >
                <div className="flex flex-wrap items-center gap-1.5 text-xs">
                  <span className="font-medium text-slate-600">复查直达：</span>
                  <Link
                    data-testid="home-followup-link-due"
                    href={buildHomeroomReviewHref('due', scopeQ)}
                    className="rounded-full bg-amber-100 px-2.5 py-1 font-medium text-amber-900 hover:bg-amber-200/80"
                  >
                    到期未关闭 {follow.due_n} 条
                  </Link>
                  <Link
                    data-testid="home-followup-link-due_ready"
                    href={buildHomeroomReviewHref('due_ready', scopeQ)}
                    className="rounded-full bg-emerald-100 px-2.5 py-1 font-medium text-emerald-800 hover:bg-emerald-200/80"
                  >
                    已有新结果 {follow.due_ready_n} 条
                  </Link>
                  <Link
                    data-testid="home-followup-link-due_pending"
                    href={buildHomeroomReviewHref('due_pending', scopeQ)}
                    className="rounded-full bg-slate-200/80 px-2.5 py-1 font-medium text-slate-700 hover:bg-slate-200"
                  >
                    暂不可评 {follow.due_pending_n} 条
                  </Link>
                  <span className="text-slate-300">|</span>
                  <Link
                    data-testid="home-followup-link-overdue"
                    href={buildHomeroomReviewHref('overdue', scopeQ)}
                    className="rounded-full border border-rose-200 bg-white px-2 py-0.5 text-rose-700 hover:bg-rose-50"
                  >
                    已逾期 {follow.overdue_n}
                  </Link>
                  <Link
                    data-testid="home-followup-link-today"
                    href={buildHomeroomReviewHref('today', scopeQ)}
                    className="rounded-full border border-amber-200 bg-white px-2 py-0.5 text-amber-800 hover:bg-amber-50"
                  >
                    今天 {follow.today_n}
                  </Link>
                  <Link
                    data-testid="home-followup-link-next_7d"
                    href={buildHomeroomReviewHref('next_7d', scopeQ)}
                    className="rounded-full border border-sky-200 bg-white px-2 py-0.5 text-brand-700 hover:bg-sky-50"
                  >
                    未来 7 天 {follow.next_7d_n}
                  </Link>
                  <Link
                    data-testid="home-followup-link-open"
                    href={buildHomeroomReviewHref('open', scopeQ)}
                    className="rounded-full border border-slate-200 bg-white px-2 py-0.5 text-slate-700 hover:bg-slate-50"
                  >
                    全部未关闭 {follow.open_n}
                  </Link>
                  {follow.undated_n > 0 ? (
                    <Link
                      data-testid="home-followup-link-undated"
                      href={buildHomeroomReviewHref('undated', scopeQ)}
                      className="rounded-full border border-slate-200 bg-white px-2 py-0.5 text-slate-500 hover:bg-slate-50"
                    >
                      未设复查日 {follow.undated_n}
                    </Link>
                  ) : null}
                  <span className="text-slate-300">|</span>
                  <Link
                    data-testid="home-followup-link-past_7d_due"
                    href={buildHomeroomReviewHref('past_7d_due', scopeQ)}
                    className="rounded-full border border-dashed border-slate-300 bg-white px-2 py-0.5 text-slate-600 hover:bg-slate-50"
                    title="独立回顾筛选（不与已逾期/今天/未来 7 天重复合计）"
                  >
                    独立回顾·过去 7 天到期 {follow.past_7d_due_n}
                  </Link>
                </div>
                {follow.units ? (
                  <p className="text-[11px] text-slate-500">
                    按记录 ID 去重：普通提醒 {follow.units.reminders.open_n} 条 · 干预记录 {follow.units.interventions.open_n} 条 · 进行中子目标 {follow.units.targets.open_n}/{follow.units.targets.total_n} 项 · 涉及 {follow.units.persons.open_n} 人（过去 7 天到期仅作独立回顾，不与主排期重复合计）。
                  </p>
                ) : null}
              </div>
            ) : null}

            <p className="text-[11px] text-slate-400">
              摘要与优先关注由班级诊断特征（B1）与可查证事实（B2）同源生成；优先关注＝有成绩下滑或作业缺交事实的学生，
              理由条数多的在前，不按类型排优先级，也不把多条事实合并成一个笼统的风险标签。待办与复查列表共用同一查询（按记录 ID 去重，兼容旧文本提醒与结构化干预）。
              相关性观察与风险标注不构成因果或提分保证。
              相关性观察与风险标注不构成因果或提分保证。
            </p>
          </>
        )}
      </CardContent>
      )}
    </Card>
  )
}
