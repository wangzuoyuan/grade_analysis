'use client'

/**
 * D6 (#22) 本地小题得分率计算、班级同卷对照、讲评表与学生 × 题目矩阵工作台。
 *
 * - 纯本地计算结果展示与重算触发，不配置或调用任何 AI 模型；
 * - 班级同卷对照、讲评清单、学生 × 题目矩阵互相联动筛选，并与 CSV 导出严格共用同一分子/分母；
 * - 点击姓名或失分题数打开 StudentItemDetailDrawer（交付给 E1 / #24 的个人明细侧栏插槽）。
 */

import { useEffect, useMemo, useState } from 'react'
import {
  AlertCircle,
  ArrowDownUp,
  BookOpen,
  Download,
  Filter,
  Loader2,
  RefreshCw,
  X,
} from 'lucide-react'

import { apiErrorMessage } from '@/components/link/error-text'
import { CorrectionAssignDialog } from '@/components/homework/CorrectionAssignDialog'
import { HomeworkKpLinkDrawer } from '@/components/scores/HomeworkKpLinkDrawer'
import { StudentItemDetailDrawer } from '@/components/scores/StudentItemDetailDrawer'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import {
  EMPTY_ITEM_STATS_FILTERS,
  applyItemStatsFilters,
  fetchPaperItemStats,
  formatScoreNum,
  formatScoreRate,
  refreshPaperItemStats,
  triggerPaperItemExport,
  type ItemScoringMode,
  type ItemStatsCell,
  type ItemStatsFilters,
  type ItemStatsStudentRow,
  type ItemStatsUnit,
  type PaperItemStatsResponse,
} from '@/lib/item-stats-api'

type LectureSortKey = 'rate_asc' | 'order' | 'loss_desc'

function rateColorClass(rate: number | null): string {
  if (rate == null) return 'text-slate-400'
  if (rate < 0.6) return 'text-rose-600 font-semibold'
  if (rate < 0.8) return 'text-amber-600 font-medium'
  return 'text-emerald-700'
}

function matrixCellStyle(cell: ItemStatsCell | undefined, unit: ItemStatsUnit): string {
  if (!cell || cell.status === 'unrecorded') return 'bg-slate-50 text-slate-400'
  if (cell.status === 'absent') return 'bg-slate-100 text-slate-500'
  if (cell.status === 'optional_unselected') return 'bg-slate-50 text-slate-400 italic'
  if (cell.status === 'pending_verification') return 'bg-amber-50 text-amber-700'
  if (unit.rate_status !== 'ready' || unit.max_points == null) {
    return 'bg-white text-slate-700'
  }
  if (cell.category === 'zero') return 'bg-rose-100 text-rose-700 font-semibold'
  if (cell.category === 'partial' || cell.category === 'group_loss') {
    return 'bg-amber-50 text-amber-800'
  }
  if (cell.category === 'full') return 'bg-emerald-50/70 text-emerald-700'
  return 'bg-white text-slate-700'
}

function cellDisplayText(cell: ItemStatsCell | undefined): string {
  if (!cell) return '未录'
  if (cell.status === 'valid' && cell.score != null) {
    return formatScoreNum(cell.score)
  }
  return cell.status_label
}

function hasActiveFilters(filters: ItemStatsFilters): boolean {
  return Boolean(
    filters.teachingClassIds.length > 0 ||
      filters.unitIds.length > 0 ||
      filters.rateBand ||
      filters.primaryKp ||
      filters.questionType ||
      filters.scoringMode ||
      filters.onlyConfirmed ||
      filters.studentQuery.trim() ||
      filters.studentFilter,
  )
}

export interface ItemStatsWorkspaceProps {
  paperVersionId: number
  academicYearId?: number | null
  /** 上层 D2/D3 变更（导入/撤销/确认/修订）时递增，触发重新拉取本地统计。 */
  refreshNonce?: number
}

export function ItemStatsWorkspace({
  paperVersionId,
  academicYearId,
  refreshNonce = 0,
}: ItemStatsWorkspaceProps) {
  const [rawStats, setRawStats] = useState<PaperItemStatsResponse | null>(null)
  const [loading, setLoading] = useState(false)
  const [refreshing, setRefreshing] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [filters, setFilters] = useState<ItemStatsFilters>(EMPTY_ITEM_STATS_FILTERS)
  const [sortKey, setSortKey] = useState<LectureSortKey>('rate_asc')
  const [activeTab, setActiveTab] = useState<'lecture' | 'matrix' | 'classes'>('lecture')
  const [highlightedUnitId, setHighlightedUnitId] = useState<string | null>(null)

  const [drawerOpen, setDrawerOpen] = useState(false)
  const [drawerStudent, setDrawerStudent] = useState<ItemStatsStudentRow | null>(null)
  const [corrOpen, setCorrOpen] = useState(false)
  const [corrPresetIdentityIds, setCorrPresetIdentityIds] = useState<number[] | undefined>(undefined)
  const [corrPresetStudentLabel, setCorrPresetStudentLabel] = useState<string | null>(null)
  // E3 (#26) 考后按需关联作业与知识点侧栏
  const [hwLinkOpen, setHwLinkOpen] = useState(false)
  const [hwLinkTab, setHwLinkTab] = useState<'manage' | 'question' | 'student'>('manage')
  const [hwLinkQuestionId, setHwLinkQuestionId] = useState<number | null>(null)
  const [hwLinkStudentId, setHwLinkStudentId] = useState<number | null>(null)

  // 切卷时清空旧筛选与侧栏状态
  useEffect(() => {
    setFilters(EMPTY_ITEM_STATS_FILTERS)
    setHighlightedUnitId(null)
    setDrawerOpen(false)
    setDrawerStudent(null)
    setCorrOpen(false)
    setCorrPresetIdentityIds(undefined)
    setCorrPresetStudentLabel(null)
    setHwLinkOpen(false)
    setHwLinkQuestionId(null)
    setHwLinkStudentId(null)
  }, [paperVersionId])

  useEffect(() => {
    let active = true
    setLoading(true)
    setError(null)
    fetchPaperItemStats({
      paperVersionId,
      academicYearId,
    })
      .then((res) => {
        if (active) setRawStats(res)
      })
      .catch((err) => {
        if (active) {
          setRawStats(null)
          setError(apiErrorMessage(err))
        }
      })
      .finally(() => {
        if (active) setLoading(false)
      })
    return () => {
      active = false
    }
  }, [paperVersionId, academicYearId, refreshNonce])

  const filtered = useMemo(() => {
    if (!rawStats) return null
    return applyItemStatsFilters(rawStats, filters)
  }, [rawStats, filters])

  const sortedLectureUnits = useMemo(() => {
    if (!filtered) return []
    const list = [...filtered.units]
    if (sortKey === 'order') return list
    if (sortKey === 'loss_desc') {
      return list.sort((a, b) => {
        const la = a.total_loss ?? -1
        const lb = b.total_loss ?? -1
        return lb - la
      })
    }
    return list.sort((a, b) => {
      const ra = a.score_rate ?? 2
      const rb = b.score_rate ?? 2
      return ra - rb
    })
  }, [filtered, sortKey])

  async function handleLocalRefresh() {
    setRefreshing(true)
    setError(null)
    try {
      const res = await refreshPaperItemStats({
        paperVersionId,
        academicYearId,
      })
      setRawStats(res)
    } catch (err) {
      setError(apiErrorMessage(err))
    } finally {
      setRefreshing(false)
    }
  }

  function toggleClassFilter(classId: number) {
    setFilters((prev) => {
      const exists = prev.teachingClassIds.includes(classId)
      return {
        ...prev,
        teachingClassIds: exists
          ? prev.teachingClassIds.filter((id) => id !== classId)
          : [...prev.teachingClassIds, classId],
      }
    })
  }

  function toggleUnitFilter(unitId: string) {
    setFilters((prev) => {
      const exists = prev.unitIds.includes(unitId)
      return {
        ...prev,
        unitIds: exists
          ? prev.unitIds.filter((id) => id !== unitId)
          : [...prev.unitIds, unitId],
      }
    })
    setHighlightedUnitId(unitId)
  }

  function openStudentDrawer(row: ItemStatsStudentRow) {
    setDrawerStudent(row)
    setDrawerOpen(true)
  }

  function handleJumpToUnit(unitId: string) {
    setHighlightedUnitId(unitId)
    setActiveTab('lecture')
    if (typeof document !== 'undefined') {
      requestAnimationFrame(() => {
        const el = document.querySelector(`[data-unit-id="${CSS.escape(unitId)}"]`)
        if (el && typeof (el as HTMLElement).scrollIntoView === 'function') {
          ;(el as HTMLElement).scrollIntoView({ behavior: 'smooth', block: 'center' })
        }
      })
    }
  }

  function handleExport(kind: 'lecture' | 'matrix') {
    triggerPaperItemExport({
      paperVersionId,
      kind,
      academicYearId,
      filters,
    })
  }

  if (loading && !rawStats) {
    return (
      <Card data-testid="item-stats-workspace">
        <CardContent className="flex items-center justify-center gap-2 py-12 text-sm text-slate-500">
          <Loader2 className="h-4 w-4 animate-spin" />
          正在本地计算小题得分率…
        </CardContent>
      </Card>
    )
  }

  if (error && !rawStats) {
    return (
      <Card data-testid="item-stats-workspace">
        <CardContent className="flex items-center gap-2 py-6 text-sm text-rose-700">
          <AlertCircle className="h-4 w-4 shrink-0" />
          <span>{error}</span>
        </CardContent>
      </Card>
    )
  }

  if (!rawStats || !filtered) return null

  const { summary, paper_version: pv, cache } = filtered

  return (
    <div className="space-y-4" data-testid="item-stats-workspace">
      <Card>
        <CardHeader className="space-y-3">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <CardTitle className="flex flex-wrap items-center gap-2 text-base">
                <span>讲评分析与学生矩阵</span>
                <Badge variant="outline" className="text-[11px] font-normal">
                  {pv.paper_variant} · v{String(pv.version_no)} · r{String(pv.revision_counter)}
                </Badge>
                <Badge variant={cache.hit ? 'secondary' : 'outline'} className="text-[11px] font-normal">
                  {cache.hit ? '缓存命中' : '已本地重算'}
                </Badge>
                {pv.stats_stale ? (
                  <Badge variant="warning" className="text-[11px]">
                    待刷新
                  </Badge>
                ) : null}
              </CardTitle>
              <CardDescription className="mt-1 text-xs">
                纯本地计算（不调用模型）。单题得分率 = 实得分合计 ÷（满分 × 有效作答人数）；多题按有效总满分加权；缺考、未录、选做未选与待核分均不计入统计。
              </CardDescription>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <Button
                size="sm"
                variant="outline"
                onClick={() => {
                  setHwLinkTab('manage')
                  setHwLinkQuestionId(null)
                  setHwLinkStudentId(null)
                  setHwLinkOpen(true)
                }}
                data-slot="item-stats-homework-link-entry"
                data-testid="item-stats-hw-link-btn"
              >
                <BookOpen className="h-3.5 w-3.5" />
                关联考前作业
              </Button>
              <Button
                size="sm"
                variant="outline"
                disabled={refreshing}
                onClick={handleLocalRefresh}
                data-testid="item-stats-refresh-btn"
              >
                <RefreshCw className={`h-3.5 w-3.5 ${refreshing ? 'animate-spin' : ''}`} />
                本地重算
              </Button>
              <Button
                size="sm"
                variant="outline"
                onClick={() => handleExport('lecture')}
                data-testid="item-stats-export-lecture"
              >
                <Download className="h-3.5 w-3.5" />
                导出讲评表 CSV
              </Button>
              <Button
                size="sm"
                variant="outline"
                onClick={() => handleExport('matrix')}
                data-testid="item-stats-export-matrix"
              >
                <Download className="h-3.5 w-3.5" />
                导出矩阵 CSV
              </Button>
              {rawStats.available_classes.length > 0 ? (
                <Button
                  size="sm"
                  onClick={() => {
                    setCorrPresetIdentityIds(undefined)
                    setCorrPresetStudentLabel(null)
                    setCorrOpen(true)
                  }}
                  data-testid="matrix-assign-correction-btn"
                >
                  布置订正
                </Button>
              ) : null}
            </div>
          </div>

          {error ? (
            <div className="flex items-center gap-2 rounded-md border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700">
              <AlertCircle className="h-4 w-4 shrink-0" />
              <span>{error}</span>
            </div>
          ) : null}
        </CardHeader>
        <CardContent className="space-y-4">

          {rawStats.available_classes.length === 0 ? (
            <div className="rounded-md border border-dashed border-slate-200 bg-slate-50 px-4 py-6 text-center text-xs text-slate-500">
              当前试卷版本尚未绑定已确认的班级小题成绩导入；导入成绩后即可本地计算得分率、讲评表与学生 × 题目矩阵。
            </div>
          ) : (
            <>
              {/* 顶部 KPI 汇总条：分子/分母与讲评表、矩阵、导出严格恒等 */}
              <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-3 lg:grid-cols-6">
                <div className="rounded-md border border-slate-200 bg-slate-50 p-2.5">
                  <div className="text-[11px] text-slate-500">加权得分率</div>
                  <div
                    className={`mt-0.5 text-lg font-semibold tabular-nums ${rateColorClass(summary.weighted_score_rate)}`}
                    data-testid="item-stats-weighted-rate"
                  >
                    {formatScoreRate(summary.weighted_score_rate)}
                  </div>
                </div>
                <div className="rounded-md border border-slate-200 bg-slate-50 p-2.5">
                  <div className="text-[11px] text-slate-500">实得分合计 / 有效总满分</div>
                  <div
                    className="mt-0.5 text-sm font-semibold tabular-nums text-slate-900"
                    data-testid="item-stats-ratio"
                  >
                    {formatScoreNum(summary.total_numerator)} / {formatScoreNum(summary.total_denominator)}
                  </div>
                  <div className="text-[10px] text-slate-400">
                    计入总分 {String(summary.counted_unit_count)} 项 · 卷面满分 {formatScoreNum(summary.effective_paper_max)}
                  </div>
                </div>
                <div className="rounded-md border border-slate-200 bg-slate-50 p-2.5">
                  <div className="text-[11px] text-slate-500">累计失分</div>
                  <div className="mt-0.5 text-sm font-semibold tabular-nums text-rose-600">
                    {formatScoreNum(summary.total_loss)}
                  </div>
                  <div className="text-[10px] text-slate-400">
                    当前筛选 {String(summary.student_count)} 人
                  </div>
                </div>
                <div className="rounded-md border border-slate-200 bg-slate-50 p-2.5">
                  <div className="text-[11px] text-slate-500">有效作答 / 实考零分</div>
                  <div className="mt-0.5 text-sm font-semibold tabular-nums text-slate-900">
                    {String(summary.valid_cell_count)} / <span className="text-rose-600">{String(summary.zero_cell_count)}</span>
                  </div>
                  <div className="text-[10px] text-slate-400">0 分已计入统计</div>
                </div>
                <div className="rounded-md border border-slate-200 bg-slate-50 p-2.5">
                  <div className="text-[11px] text-slate-500">排除明细（格）</div>
                  <div className="mt-0.5 text-xs tabular-nums text-slate-700">
                    缺考 {String(summary.absent_cell_count)} · 未录 {String(summary.unrecorded_cell_count)}
                  </div>
                  <div className="text-[10px] tabular-nums text-slate-500">
                    未选 {String(summary.optional_unselected_cell_count)} · 待核 {String(summary.pending_verification_cell_count)}
                  </div>
                </div>
                <div className="rounded-md border border-slate-200 bg-slate-50 p-2.5">
                  <div className="text-[11px] text-slate-500">特殊计分提示</div>
                  <div className="mt-0.5 text-xs text-slate-700">
                    整组 {String(summary.group_whole_unit_count)} · 未知/未确认 {String(summary.unknown_max_unit_count)}
                  </div>
                  {summary.bonus_summary.unit_count > 0 ? (
                    <div className="text-[10px] text-slate-500">
                      加分题单列：{formatScoreRate(summary.bonus_summary.weighted_score_rate)}
                    </div>
                  ) : (
                    <div className="text-[10px] text-slate-400">防重计已启用</div>
                  )}
                </div>
              </div>

              {/* 题组防重计说明 */}
              {rawStats.groups.length > 0 ? (
                <div className="flex flex-wrap gap-2">
                  {rawStats.groups.map((g) => (
                    <div
                      key={g.group_key}
                      className="rounded border border-slate-200 bg-white px-2.5 py-1 text-[11px] text-slate-600"
                    >
                      <span className="font-medium text-slate-800">{g.group_label}</span>
                      {g.max_points != null ? `（${formatScoreNum(g.max_points)}分）` : ''}：{g.aggregation_note}
                    </div>
                  ))}
                </div>
              ) : null}

              {/* 联动筛选栏 */}
              <div className="rounded-md border border-slate-200 bg-slate-50/70 p-3">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="inline-flex items-center gap-1 text-xs font-medium text-slate-700">
                    <Filter className="h-3.5 w-3.5" />
                    联动筛选
                  </span>

                  {/* 班级筛选（仅限同卷已导入班） */}
                  {rawStats.available_classes.map((cls) => {
                    const active = filters.teachingClassIds.includes(cls.teaching_class_id)
                    return (
                      <button
                        key={cls.teaching_class_id}
                        type="button"
                        onClick={() => toggleClassFilter(cls.teaching_class_id)}
                        className={`rounded-full border px-2.5 py-0.5 text-xs transition ${
                          active
                            ? 'border-slate-900 bg-slate-900 text-white'
                            : 'border-slate-200 bg-white text-slate-600 hover:bg-slate-100'
                        }`}
                      >
                        {cls.class_label}
                      </button>
                    )
                  })}

                  <select
                    aria-label="按得分率分段筛选"
                    value={filters.rateBand}
                    onChange={(e) =>
                      setFilters((prev) => ({
                        ...prev,
                        rateBand: e.target.value as ItemStatsFilters['rateBand'],
                      }))
                    }
                    className="rounded border border-slate-200 bg-white pl-2 py-1 text-xs"
                  >
                    <option value="">全部得分率</option>
                    <option value="low">&lt; 60%（重点讲评）</option>
                    <option value="medium">60% – 80%</option>
                    <option value="high">≥ 80%</option>
                    <option value="unknown">暂无（未知/未确认/无样本）</option>
                  </select>

                  {rawStats.filter_options.primary_kps.length > 0 ? (
                    <select
                      aria-label="按主考点筛选"
                      value={filters.primaryKp}
                      onChange={(e) => setFilters((prev) => ({ ...prev, primaryKp: e.target.value }))}
                      className="rounded border border-slate-200 bg-white pl-2 py-1 text-xs"
                    >
                      <option value="">全部主考点</option>
                      {rawStats.filter_options.primary_kps.map((kp) => (
                        <option key={kp} value={kp}>
                          {kp}
                        </option>
                      ))}
                    </select>
                  ) : null}

                  {rawStats.filter_options.question_types.length > 0 ? (
                    <select
                      aria-label="按题型筛选"
                      value={filters.questionType}
                      onChange={(e) => setFilters((prev) => ({ ...prev, questionType: e.target.value }))}
                      className="rounded border border-slate-200 bg-white pl-2 py-1 text-xs"
                    >
                      <option value="">全部题型</option>
                      {rawStats.filter_options.question_types.map((qt) => (
                        <option key={qt} value={qt}>
                          {qt}
                        </option>
                      ))}
                    </select>
                  ) : null}

                  <select
                    aria-label="按计分方式筛选"
                    value={filters.scoringMode}
                    onChange={(e) =>
                      setFilters((prev) => ({
                        ...prev,
                        scoringMode: e.target.value as '' | ItemScoringMode,
                      }))
                    }
                    className="rounded border border-slate-200 bg-white pl-2 py-1 text-xs"
                  >
                    <option value="">全部计分方式</option>
                    <option value="regular">必做</option>
                    <option value="optional">选做</option>
                    <option value="bonus">加分</option>
                    <option value="excluded">不计分</option>
                  </select>

                  <select
                    aria-label="按学生状态筛选"
                    value={filters.studentFilter}
                    onChange={(e) =>
                      setFilters((prev) => ({
                        ...prev,
                        studentFilter: e.target.value as ItemStatsFilters['studentFilter'],
                      }))
                    }
                    className="rounded border border-slate-200 bg-white pl-2 py-1 text-xs"
                  >
                    <option value="">全部学生</option>
                    <option value="has_loss">有失分</option>
                    <option value="has_zero">含实考零分</option>
                    <option value="has_excluded">含排除项</option>
                    <option value="full_only">全对（已作答无失分）</option>
                  </select>

                  <input
                    type="text"
                    aria-label="搜索学生姓名或学号"
                    placeholder="搜姓名 / 学号…"
                    value={filters.studentQuery}
                    onChange={(e) => setFilters((prev) => ({ ...prev, studentQuery: e.target.value }))}
                    className="w-32 rounded border border-slate-200 bg-white px-2 py-1 text-xs"
                  />

                  <label className="inline-flex cursor-pointer items-center gap-1 text-xs text-slate-600">
                    <input
                      type="checkbox"
                      checked={filters.onlyConfirmed}
                      onChange={(e) =>
                        setFilters((prev) => ({ ...prev, onlyConfirmed: e.target.checked }))
                      }
                    />
                    仅已确认项
                  </label>

                  {hasActiveFilters(filters) ? (
                    <Button
                      size="sm"
                      variant="ghost"
                      className="h-6 px-2 text-xs text-slate-600"
                      onClick={() => {
                        setFilters(EMPTY_ITEM_STATS_FILTERS)
                        setHighlightedUnitId(null)
                      }}
                    >
                      <X className="mr-0.5 h-3 w-3" />
                      清除筛选
                    </Button>
                  ) : null}
                </div>
                {filters.unitIds.length > 0 ? (
                  <div className="mt-2 flex flex-wrap items-center gap-1.5 text-[11px] text-slate-600">
                    <span>已选题目：</span>
                    {filters.unitIds.map((uid) => {
                      const label = rawStats.units.find((u) => u.unit_id === uid)?.label ?? uid
                      return (
                        <button
                          key={uid}
                          type="button"
                          onClick={() => toggleUnitFilter(uid)}
                          className="inline-flex items-center gap-1 rounded border border-slate-300 bg-white px-1.5 py-0.5 text-[11px] text-slate-700"
                        >
                          {label}
                          <X className="h-2.5 w-2.5" />
                        </button>
                      )
                    })}
                  </div>
                ) : null}
              </div>

              {/* 视图切换 */}
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 pb-2">
                <div className="flex items-center gap-1.5">
                  <button
                    type="button"
                    onClick={() => setActiveTab('lecture')}
                    className={`rounded-md px-3 py-1.5 text-xs font-medium transition ${
                      activeTab === 'lecture'
                        ? 'bg-slate-900 text-white'
                        : 'text-slate-600 hover:bg-slate-100'
                    }`}
                  >
                    班级讲评清单 ({String(filtered.units.length)})
                  </button>
                  <button
                    type="button"
                    onClick={() => setActiveTab('matrix')}
                    className={`rounded-md px-3 py-1.5 text-xs font-medium transition ${
                      activeTab === 'matrix'
                        ? 'bg-slate-900 text-white'
                        : 'text-slate-600 hover:bg-slate-100'
                    }`}
                  >
                    学生 × 题目矩阵 ({String(filtered.matrix.students.length)} 人)
                  </button>
                  <button
                    type="button"
                    onClick={() => setActiveTab('classes')}
                    className={`rounded-md px-3 py-1.5 text-xs font-medium transition ${
                      activeTab === 'classes'
                        ? 'bg-slate-900 text-white'
                        : 'text-slate-600 hover:bg-slate-100'
                    }`}
                  >
                    班级同卷对照 ({String(filtered.class_comparison.length)} 班)
                  </button>
                </div>

                {activeTab === 'lecture' ? (
                  <div className="flex items-center gap-1.5 text-xs text-slate-500">
                    <ArrowDownUp className="h-3.5 w-3.5" />
                    <select
                      aria-label="讲评清单排序"
                      value={sortKey}
                      onChange={(e) => setSortKey(e.target.value as LectureSortKey)}
                      className="rounded border border-slate-200 bg-white pl-2 py-1 text-xs text-slate-700"
                    >
                      <option value="rate_asc">按得分率升序（先讲难/低分题）</option>
                      <option value="loss_desc">按总失分降序</option>
                      <option value="order">按卷面题序</option>
                    </select>
                  </div>
                ) : null}
              </div>

              {/* ── 视图 1：班级讲评清单 ── */}
              {activeTab === 'lecture' ? (
                <div className="overflow-x-auto rounded-md border border-slate-200">
                  <Table>
                    <TableHeader>
                      <TableRow>
                        <TableHead className="min-w-[180px] whitespace-nowrap">题目 / 页码</TableHead>
                        <TableHead className="whitespace-nowrap">满分 / 依据</TableHead>
                        <TableHead className="whitespace-nowrap">得分率（实得/有效满分）</TableHead>
                        <TableHead className="whitespace-nowrap">总失分</TableHead>
                        <TableHead className="whitespace-nowrap">零 / 部分 / 满</TableHead>
                        <TableHead className="min-w-[150px] whitespace-nowrap">排除（缺/未/选/核）</TableHead>
                        <TableHead className="min-w-[180px] whitespace-nowrap">作答分布 / 参考答案</TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {sortedLectureUnits.length === 0 ? (
                        <TableRow>
                          <TableCell colSpan={7} className="py-8 text-center text-xs text-slate-500">
                            当前筛选条件下无题目。
                          </TableCell>
                        </TableRow>
                      ) : (
                        sortedLectureUnits.map((u) => {
                          const isHighlighted = highlightedUnitId === u.unit_id
                          return (
                            <TableRow
                              key={u.unit_id}
                              data-unit-id={u.unit_id}
                              onClick={() => toggleUnitFilter(u.unit_id)}
                              className={`cursor-pointer hover:bg-slate-50 ${
                                isHighlighted ? 'bg-sky-50/70' : ''
                              }`}
                            >
                              <TableCell className="align-top text-xs">
                                <div className="flex flex-wrap items-center gap-1 font-medium text-slate-900">
                                  <span>{u.label}</span>
                                  {u.unit_kind === 'group_whole' ? (
                                    <Badge variant="secondary" className="text-[10px]">
                                      整组
                                    </Badge>
                                  ) : null}
                                  {u.scoring_mode !== 'regular' ? (
                                    <Badge variant="outline" className="text-[10px]">
                                      {u.scoring_mode_label}
                                    </Badge>
                                  ) : null}
                                  {!u.counted_in_total ? (
                                    <Badge variant="outline" className="text-[10px] text-slate-500">
                                      不入总分
                                    </Badge>
                                  ) : null}
                                </div>
                                <div className="mt-0.5 flex flex-wrap items-center gap-x-2 text-[11px] text-slate-500">
                                  {u.page_label || u.paper_path ? (
                                    <span>{u.paper_path ?? u.page_label}</span>
                                  ) : null}
                                  {u.primary_kp ? <span>考点：{u.primary_kp}</span> : null}
                                  {u.question_type ? <span>{u.question_type}</span> : null}
                                  {u.scoring_item_id != null ? (
                                    <button
                                      type="button"
                                      onClick={(e) => {
                                        e.stopPropagation()
                                        setHwLinkTab('question')
                                        setHwLinkQuestionId(u.scoring_item_id)
                                        setHwLinkOpen(true)
                                      }}
                                      className="rounded border border-sky-200 bg-sky-50 px-1.5 py-0 text-[10px] text-sky-700 hover:bg-sky-100"
                                      data-testid={`unit-hw-link-${u.unit_id}`}
                                    >
                                      相关练习
                                    </button>
                                  ) : null}
                                </div>
                              </TableCell>
                              <TableCell className="align-top whitespace-nowrap text-xs tabular-nums">
                                <div className="font-medium text-slate-800">
                                  {u.max_points != null ? formatScoreNum(u.max_points) : '未知'}
                                </div>
                                <div className="text-[10px] text-slate-400">
                                  {u.max_points_source_label}
                                </div>
                              </TableCell>
                              <TableCell className="align-top whitespace-nowrap text-xs tabular-nums">
                                <div className={rateColorClass(u.score_rate)}>
                                  {formatScoreRate(u.score_rate)}
                                </div>
                                {u.rate_status === 'ready' ? (
                                  <div className="text-[10px] text-slate-500">
                                    {formatScoreNum(u.real_score_sum)} / {formatScoreNum(u.max_denominator)}（{String(u.valid_count)}人）
                                  </div>
                                ) : (
                                  <div className="max-w-[200px] whitespace-normal text-[10px] text-slate-400">
                                    {u.rate_reason ?? '暂无'}
                                    {u.valid_count > 0 && u.avg_score != null
                                      ? ` · 均得 ${formatScoreNum(u.avg_score)}`
                                      : ''}
                                  </div>
                                )}
                              </TableCell>
                              <TableCell className="align-top whitespace-nowrap text-xs tabular-nums text-rose-600">
                                {u.total_loss != null ? formatScoreNum(u.total_loss) : '—'}
                              </TableCell>
                              <TableCell className="align-top whitespace-nowrap text-xs tabular-nums text-slate-700">
                                {String(u.zero_count)} / {u.partial_count != null ? String(u.partial_count) : '—'} / {u.full_count != null ? String(u.full_count) : '—'}
                              </TableCell>
                              <TableCell className="align-top text-xs tabular-nums text-slate-600">
                                <div className="whitespace-nowrap">
                                  {String(u.absent_count)} / {String(u.unrecorded_count)} / {String(u.optional_unselected_count)} / {String(u.pending_verification_count)}
                                </div>
                                {u.excluded_reasons.length > 0 ? (
                                  <div className="mt-0.5 max-w-[200px] text-[10px] text-slate-400">
                                    {u.excluded_reasons.slice(0, 2).map((e) => e.reason).join('；')}
                                  </div>
                                ) : null}
                              </TableCell>
                              <TableCell className="align-top text-[11px] text-slate-600">
                                {u.reference_answer ? (
                                  <div className="mb-0.5 text-slate-700">
                                    参考：{u.reference_answer}
                                  </div>
                                ) : null}
                                {u.answer_distribution.length > 0 ? (
                                  <div className="flex flex-wrap gap-1">
                                    {u.answer_distribution.slice(0, 6).map((d) => (
                                      <span
                                        key={d.answer}
                                        className={`rounded border px-1 py-0.5 text-[10px] tabular-nums ${
                                          d.is_reference
                                            ? 'border-emerald-200 bg-emerald-50 text-emerald-700'
                                            : 'border-slate-200 bg-slate-50 text-slate-600'
                                        }`}
                                      >
                                        {d.answer}:{String(d.count)}
                                      </span>
                                    ))}
                                  </div>
                                ) : (
                                  <span className="text-slate-400">—</span>
                                )}
                              </TableCell>
                            </TableRow>
                          )
                        })
                      )}
                    </TableBody>
                  </Table>
                </div>
              ) : null}

              {/* ── 视图 2：学生 × 题目矩阵 ── */}
              {activeTab === 'matrix' ? (
                <div className="overflow-x-auto rounded-md border border-slate-200">
                  <table className="min-w-full border-collapse text-xs">
                    <thead>
                      <tr className="border-b border-slate-200 bg-slate-50">
                        <th className="sticky left-0 z-10 min-w-[104px] border-r border-slate-200 bg-slate-50 px-2.5 py-2 text-left font-medium text-slate-700">
                          姓名
                        </th>
                        <th className="whitespace-nowrap px-2 py-2 text-left font-medium text-slate-600">
                          班级
                        </th>
                        <th className="whitespace-nowrap px-2 py-2 text-right font-medium text-slate-600">
                          实得/满分
                        </th>
                        <th className="whitespace-nowrap px-2 py-2 text-right font-medium text-slate-600">
                          得分率
                        </th>
                        <th className="whitespace-nowrap px-2 py-2 text-right font-medium text-slate-600">
                          失分题数
                        </th>
                        <th className="whitespace-nowrap border-r border-slate-200 px-2 py-2 text-right font-medium text-slate-600">
                          总失分
                        </th>
                        {filtered.units.map((u) => (
                          <th
                            key={u.unit_id}
                            onClick={() => toggleUnitFilter(u.unit_id)}
                            title={u.rate_reason ?? `${u.label}（点击筛选）`}
                            className={`cursor-pointer whitespace-nowrap px-2 py-2 text-center font-medium text-slate-700 hover:bg-slate-100 ${
                              highlightedUnitId === u.unit_id ? 'bg-sky-50' : ''
                            }`}
                          >
                            <div>{u.label}</div>
                            <div className="text-[10px] font-normal text-slate-400">
                              {u.max_points != null ? `/${formatScoreNum(u.max_points)}` : '/未知'}
                              {u.unit_kind === 'group_whole' ? ' 组' : ''}
                            </div>
                          </th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {filtered.matrix.students.length === 0 ? (
                        <tr>
                          <td
                            colSpan={6 + filtered.units.length}
                            className="py-8 text-center text-slate-500"
                          >
                            当前筛选条件下无学生记录。
                          </td>
                        </tr>
                      ) : (
                        filtered.matrix.students.map((s) => (
                          <tr
                            key={s.student_key}
                            className="border-b border-slate-100 hover:bg-slate-50/80"
                          >
                            <td className="sticky left-0 z-10 border-r border-slate-200 bg-white px-2.5 py-1.5">
                              <button
                                type="button"
                                onClick={() => openStudentDrawer(s)}
                                className="text-left font-medium text-sky-700 hover:underline"
                                data-testid={`matrix-student-${s.student_key}`}
                              >
                                {s.student_name}
                              </button>
                              {s.is_held ? (
                                <span className="ml-1 text-[10px] text-amber-600">暂缓</span>
                              ) : null}
                            </td>
                            <td className="whitespace-nowrap px-2 py-1.5 text-slate-500">
                              {s.class_label}
                            </td>
                            <td className="whitespace-nowrap px-2 py-1.5 text-right tabular-nums text-slate-700">
                              {formatScoreNum(s.valid_score_sum)} / {formatScoreNum(s.effective_max_sum)}
                            </td>
                            <td className={`whitespace-nowrap px-2 py-1.5 text-right tabular-nums ${rateColorClass(s.score_rate)}`}>
                              {formatScoreRate(s.score_rate)}
                            </td>
                            <td className="whitespace-nowrap px-2 py-1.5 text-right tabular-nums">
                              <button
                                type="button"
                                onClick={() => openStudentDrawer(s)}
                                className="font-medium text-rose-600 hover:underline"
                              >
                                {String(s.lost_unit_count)}
                              </button>
                            </td>
                            <td className="whitespace-nowrap border-r border-slate-200 px-2 py-1.5 text-right tabular-nums text-rose-600">
                              {formatScoreNum(s.loss_sum)}
                            </td>
                            {filtered.units.map((u) => {
                              const c = s.cells[u.unit_id]
                              return (
                                <td
                                  key={u.unit_id}
                                  title={c?.reason ?? undefined}
                                  className={`whitespace-nowrap px-2 py-1.5 text-center tabular-nums ${matrixCellStyle(c, u)}`}
                                >
                                  {cellDisplayText(c)}
                                </td>
                              )
                            })}
                          </tr>
                        ))
                      )}
                    </tbody>
                    <tfoot>
                      <tr className="border-t-2 border-slate-200 bg-slate-50 font-medium">
                        <td className="sticky left-0 z-10 border-r border-slate-200 bg-slate-50 px-2.5 py-2 text-slate-700">
                          得分率 / 实得与有效满分
                        </td>
                        <td />
                        <td className="whitespace-nowrap px-2 py-2 text-right tabular-nums text-slate-800">
                          {formatScoreNum(summary.total_numerator)} / {formatScoreNum(summary.total_denominator)}
                        </td>
                        <td className={`whitespace-nowrap px-2 py-2 text-right tabular-nums ${rateColorClass(summary.weighted_score_rate)}`}>
                          {formatScoreRate(summary.weighted_score_rate)}
                        </td>
                        <td />
                        <td className="whitespace-nowrap border-r border-slate-200 px-2 py-2 text-right tabular-nums text-rose-600">
                          {formatScoreNum(summary.total_loss)}
                        </td>
                        {filtered.units.map((u) => (
                          <td key={u.unit_id} className="whitespace-nowrap px-2 py-2 text-center tabular-nums">
                            <div className={rateColorClass(u.score_rate)}>
                              {formatScoreRate(u.score_rate)}
                            </div>
                            <div className="text-[10px] font-normal text-slate-500">
                              {u.rate_status === 'ready'
                                ? `${formatScoreNum(u.real_score_sum)}/${formatScoreNum(u.max_denominator)}`
                                : `${String(u.valid_count)}人`}
                            </div>
                          </td>
                        ))}
                      </tr>
                    </tfoot>
                  </table>
                </div>
              ) : null}

              {/* ── 视图 3：班级同卷对照 ── */}
              {activeTab === 'classes' ? (
                <div className="overflow-x-auto rounded-md border border-slate-200">
                  <Table>
                    <TableHeader>
                      <TableRow>
                        <TableHead className="whitespace-nowrap">教学班（同卷）</TableHead>
                        <TableHead className="whitespace-nowrap">人数 / 有效格</TableHead>
                        <TableHead className="whitespace-nowrap">加权得分率</TableHead>
                        <TableHead className="whitespace-nowrap">实得分合计 / 有效总满分</TableHead>
                        <TableHead className="whitespace-nowrap">总失分</TableHead>
                        <TableHead className="whitespace-nowrap">排除格（缺/未/核）</TableHead>
                        {filtered.units.slice(0, 12).map((u) => (
                          <TableHead key={u.unit_id} className="whitespace-nowrap text-center">
                            {u.label}
                          </TableHead>
                        ))}
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {filtered.class_comparison.map((row) => (
                        <TableRow
                          key={row.teaching_class_id}
                          onClick={() => toggleClassFilter(row.teaching_class_id)}
                          className="cursor-pointer hover:bg-slate-50"
                        >
                          <TableCell className="whitespace-nowrap text-xs font-medium text-slate-900">
                            {row.class_label}
                          </TableCell>
                          <TableCell className="whitespace-nowrap text-xs tabular-nums text-slate-600">
                            {String(row.expected_count)} / {String(row.valid_cell_count)}
                          </TableCell>
                          <TableCell className={`whitespace-nowrap text-xs tabular-nums ${rateColorClass(row.weighted_score_rate)}`}>
                            {formatScoreRate(row.weighted_score_rate)}
                          </TableCell>
                          <TableCell className="whitespace-nowrap text-xs tabular-nums text-slate-700">
                            {formatScoreNum(row.numerator)} / {formatScoreNum(row.denominator)}
                          </TableCell>
                          <TableCell className="whitespace-nowrap text-xs tabular-nums text-rose-600">
                            {formatScoreNum(row.total_loss)}
                          </TableCell>
                          <TableCell className="whitespace-nowrap text-xs tabular-nums text-slate-600">
                            {String(row.absent_cell_count)} / {String(row.unrecorded_cell_count)} / {String(row.pending_verification_count)}
                          </TableCell>
                          {filtered.units.slice(0, 12).map((u) => {
                            const ur = row.unit_rates[u.unit_id]
                            return (
                              <TableCell
                                key={u.unit_id}
                                className={`whitespace-nowrap text-center text-xs tabular-nums ${rateColorClass(ur?.score_rate ?? null)}`}
                              >
                                {formatScoreRate(ur?.score_rate ?? null)}
                              </TableCell>
                            )
                          })}
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                </div>
              ) : null}

              <div className="text-[11px] text-slate-400">{summary.disclaimer}</div>
            </>
          )}
        </CardContent>
      </Card>

      <StudentItemDetailDrawer
        open={drawerOpen}
        onOpenChange={setDrawerOpen}
        paperVersionId={paperVersionId}
        identityId={drawerStudent?.identity_id ?? null}
        studentNameHint={drawerStudent?.student_name ?? null}
        classLabelHint={drawerStudent?.class_label ?? null}
        heldNotes={drawerStudent?.check_notes}
        academicYearId={academicYearId}
        subject={pv.subject}
        teachingClassId={drawerStudent?.teaching_class_id ?? null}
        refreshKey={refreshNonce}
        onJumpToUnit={handleJumpToUnit}
        renderFooterActions={(detail) =>
          drawerStudent?.identity_id != null ? (
            <div className="flex items-center justify-between gap-2">
              <span className="text-xs text-slate-500">
                共失分 {String(detail.summary.lost_unit_count)} 题
              </span>
              <Button
                size="sm"
                data-testid="drawer-assign-correction-btn"
                onClick={() => {
                  setCorrPresetIdentityIds([drawerStudent.identity_id as number])
                  setCorrPresetStudentLabel(drawerStudent.student_name)
                  setDrawerOpen(false)
                  setCorrOpen(true)
                }}
              >
                为该生布置订正
              </Button>
            </div>
          ) : null
        }
      />

      <CorrectionAssignDialog
        open={corrOpen}
        onOpenChange={setCorrOpen}
        paperVersionId={paperVersionId}
        examName={pv.exam_name}
        paperVariant={pv.paper_variant}
        versionNo={pv.version_no}
        revisionCounter={pv.revision_counter}
        academicYearId={academicYearId}
        subject={pv.subject}
        availableClasses={rawStats.available_classes.map((c) => ({
          teaching_class_id: c.teaching_class_id,
          class_label: c.class_label,
        }))}
        defaultTeachingClassId={
          drawerStudent?.teaching_class_id ??
          (filters.teachingClassIds.length === 1 ? filters.teachingClassIds[0] : rawStats.available_classes[0]?.teaching_class_id ?? null)
        }
        availableUnits={rawStats.units.map((u) => ({
          unit_id: u.unit_id,
          label: u.label,
          max_points: u.max_points,
          scoring_mode: u.scoring_mode,
        }))}
        defaultUnitIds={filters.unitIds}
        presetIdentityIds={corrPresetIdentityIds}
        presetStudentLabel={corrPresetStudentLabel}
        defaultMode={filters.unitIds.length > 0 && !corrPresetIdentityIds ? 'selected_units' : 'personal_loss'}
      />

      <HomeworkKpLinkDrawer
        open={hwLinkOpen}
        onOpenChange={setHwLinkOpen}
        paperVersionId={paperVersionId}
        academicYearId={academicYearId}
        subject={pv.subject}
        teachingClassId={
          filters.teachingClassIds.length === 1 ? filters.teachingClassIds[0] : null
        }
        initialTab={hwLinkTab}
        initialScoringItemId={hwLinkQuestionId}
        initialStudentId={hwLinkStudentId}
        studentOptions={rawStats.matrix.students
          .filter((s): s is ItemStatsStudentRow & { identity_id: number } => s.identity_id != null)
          .map((s) => ({
            identity_id: s.identity_id,
            student_name: s.student_name,
            class_label: s.class_label,
          }))}
      />
    </div>
  )
}
