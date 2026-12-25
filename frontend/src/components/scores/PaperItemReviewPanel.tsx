'use client'

/**
 * 共用题目核对预览组件（D3 / #19）。
 *
 * 左侧列原始表头、卷面位置；右侧列满分、证据、题型、答案、主辅考点、冲突原因。
 * 待核对优先排序；支持行内修改、按题号范围批量确认、仅保存确定项、撤销已确认项。
 *
 * 数据通过 props 注入（PaperReviewResponse 形状），#20 外部 AI 通道与 #21 应用内
 * 解析的候选预览可复用同一组件展示候选，不绑定本页数据获取方式。确认动作由
 * onConfirmItems / onConfirmGroup / onConfirmPaperMax / onConfirmPaper / onUnconfirm
 * 回调上抛，由宿主决定调用哪个端点；候选模式（#20/#21）可只传 onConfirmItems。
 */

import { useEffect, useMemo, useState } from 'react'
import { AlertCircle, CheckCircle2, RotateCcw, ShieldCheck } from 'lucide-react'

import { apiErrorMessage } from '@/components/link/error-text'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import type {
  ItemConfirmEntryPayload,
  PaperReviewItem,
  PaperReviewResponse,
  PointsSource,
  ScoringMode,
} from '@/lib/item-analysis-api'

export const POINTS_SOURCE_OPTIONS: Array<{ value: PointsSource; label: string }> = [
  { value: 'official', label: '官方满分字段' },
  { value: 'rubric', label: '评分细则' },
  { value: 'paper', label: '卷面' },
  { value: 'shared_rule', label: '统一说明' },
  { value: 'teacher', label: '教师核实' },
]

export interface ItemDraftEdits {
  max_points?: string
  max_points_source?: PointsSource
  max_points_evidence?: string
  paper_path?: string
  question_type?: string
  reference_answer?: string
  answer_evidence?: string
  primary_kp?: string
  secondary_kps?: string[]
  scoring_mode?: ScoringMode
}

export interface PaperMaxDraft {
  paperMax: string
  source: PointsSource
  evidence: string
}

export interface PaperItemReviewPanelProps {
  review: PaperReviewResponse
  busy?: boolean
  /** 外部 AI 通道（#20）或应用内解析（#21）注入的候选预填项，由教师微调后确认。 */
  initialEdits?: Record<string, ItemDraftEdits>
  /** 候选预填版本号/任务号，仅在变化时应用 initialEdits / initialPaperMax。 */
  initialEditsKey?: string
  /** 外部 AI 通道候选全卷总分预填，仍须教师手动点击「确认总分」才提交。 */
  initialPaperMax?: PaperMaxDraft | null
  /** 生成防重复提交的 request_id；宿主可用 UUID，缺省用时间戳。 */
  newRequestId?: () => string
  onReload?: () => void
  onConfirmItems: (payload: {
    items: ItemConfirmEntryPayload[]
    onlyConfident: boolean
    requestId: string
    /** 范围批量（第 1–7 题每题 3 分）：与 items 二选一，宿主透传给 items/confirm。 */
    scope?: { question_no_from: string; question_no_to: string }
    defaults?: Partial<Omit<ItemConfirmEntryPayload, 'item_id'>>
  }) => Promise<{ confirmed: number; rejected: number; messages: string[] }>
  onConfirmGroup?: (payload: {
    groupKey: string
    maxPoints: number
    source: PointsSource
    evidence: string
    requestId: string
  }) => Promise<{ ok: boolean; message?: string }>
  onConfirmPaperMax?: (payload: {
    paperMax: number
    source: PointsSource
    evidence: string
    requestId: string
  }) => Promise<{ ok: boolean; message?: string }>
  onConfirmPaper?: (payload: { requestId: string }) => Promise<{ ok: boolean; message?: string }>
  onUnconfirm?: (payload: { itemIds: string[]; requestId: string }) => Promise<{ ok: boolean; message?: string }>
}

export function PaperItemReviewPanel({
  review,
  busy = false,
  initialEdits,
  initialEditsKey,
  initialPaperMax,
  newRequestId,
  onReload,
  onConfirmItems,
  onConfirmGroup,
  onConfirmPaperMax,
  onConfirmPaper,
  onUnconfirm,
}: PaperItemReviewPanelProps) {
  const [edits, setEdits] = useState<Record<string, ItemDraftEdits>>(() => initialEdits ?? {})
  const [rangeFrom, setRangeFrom] = useState('')
  const [rangeTo, setRangeTo] = useState('')
  const [rangePoints, setRangePoints] = useState('')
  const [rangeSource, setRangeSource] = useState<PointsSource>('teacher')
  const [rangeEvidence, setRangeEvidence] = useState('')
  const [onlyConfident, setOnlyConfident] = useState(false)
  const [paperMaxInput, setPaperMaxInput] = useState(() => initialPaperMax?.paperMax ?? '')
  const [paperMaxSource, setPaperMaxSource] = useState<PointsSource>(() => initialPaperMax?.source ?? 'official')
  const [paperMaxEvidence, setPaperMaxEvidence] = useState(() => initialPaperMax?.evidence ?? '')
  const [groupInputs, setGroupInputs] = useState<Record<string, { points: string; source: PointsSource }>>({})
  const [notice, setNotice] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (initialEditsKey === undefined) return
    setEdits(initialEdits ?? {})
    if (initialPaperMax) {
      setPaperMaxInput(initialPaperMax.paperMax)
      setPaperMaxSource(initialPaperMax.source)
      setPaperMaxEvidence(initialPaperMax.evidence)
    } else {
      setPaperMaxInput('')
      setPaperMaxSource('official')
      setPaperMaxEvidence('')
    }
    // 仅在候选批次键变化时刷新预填草稿，避免覆盖教师正在编辑的内容
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [initialEditsKey])

  const revision = review.paper_version.revision_counter
  const requestId = () =>
    newRequestId ? newRequestId() : `req-${String(Date.now())}-${Math.random().toString(36).slice(2, 8)}`

  // 待核对优先（服务端已按未确认在前排序，这里只做稳定透传）
  const items = useMemo(() => review.items, [review.items])
  const colLetters = useMemo(() => {
    const m = new Map<number, string>()
    for (const c of review.columns) m.set(c.col_index, c.col_letter)
    return m
  }, [review.columns])

  function volumeLabel(it: PaperReviewItem): string {
    if (it.paper_path) return it.paper_path
    if (it.source_col_index >= 0) {
      const letter = colLetters.get(it.source_col_index)
      return letter ? `原表列 ${letter}` : `第 ${it.source_col_index + 1} 列`
    }
    return '手工补录'
  }

  function updateEdit(itemId: string, patch: ItemDraftEdits) {
    setEdits((prev) => ({ ...prev, [itemId]: { ...prev[itemId], ...patch } }))
  }

  function entryFromRow(it: PaperReviewItem): ItemConfirmEntryPayload {
    const e = edits[it.item_id] ?? {}
    const entry: ItemConfirmEntryPayload = { item_id: it.item_id }
    if (e.max_points !== undefined && e.max_points.trim() !== '') {
      const num = Number(e.max_points)
      if (Number.isFinite(num)) entry.max_points = num
    }
    const src = e.max_points_source ?? (it.max_points_source && it.max_points_source !== 'unknown' ? (it.max_points_source as PointsSource) : undefined)
    if (src) entry.max_points_source = src
    if (e.max_points_evidence !== undefined) entry.max_points_evidence = e.max_points_evidence
    else if (it.max_points_evidence) entry.max_points_evidence = it.max_points_evidence
    if (e.paper_path !== undefined) entry.paper_path = e.paper_path
    else if (it.paper_path) entry.paper_path = it.paper_path
    if (e.question_type !== undefined) entry.question_type = e.question_type
    else if (it.question_type) entry.question_type = it.question_type
    if (e.reference_answer !== undefined) entry.reference_answer = e.reference_answer
    else if (it.reference_answer) entry.reference_answer = it.reference_answer
    if (e.answer_evidence !== undefined) entry.answer_evidence = e.answer_evidence
    else if (it.answer_evidence) entry.answer_evidence = it.answer_evidence
    if (e.primary_kp !== undefined) entry.primary_kp = e.primary_kp
    else if (it.primary_kp) entry.primary_kp = it.primary_kp
    if (e.secondary_kps !== undefined) entry.secondary_kps = e.secondary_kps
    else if (it.secondary_kps && it.secondary_kps.length > 0) entry.secondary_kps = it.secondary_kps
    entry.scoring_mode = e.scoring_mode ?? it.scoring_mode
    return entry
  }

  async function handleConfirmSelected() {
    setError(null)
    setNotice(null)
    const targets = items.filter((it) => edits[it.item_id])
    if (targets.length === 0) {
      setError('请先在行内修改要确认的字段（满分、依据、答案或考点）')
      return
    }
    try {
      const res = await onConfirmItems({
        items: targets.map(entryFromRow),
        onlyConfident,
        requestId: requestId(),
      })
      setEdits({})
      setNotice(
        `确认 ${String(res.confirmed)} 项${res.rejected ? `，拒绝 ${String(res.rejected)} 项（已保留原值）` : ''}。${res.messages.join('；')}`,
      )
      onReload?.()
    } catch (err) {
      setError(apiErrorMessage(err))
    }
  }

  async function handleRangeConfirm() {
    setError(null)
    setNotice(null)
    if (!rangeFrom.trim() || !rangeTo.trim() || !rangePoints.trim()) {
      setError('范围批量需要：起题号、止题号与每题分值')
      return
    }
    const points = Number(rangePoints)
    if (!Number.isFinite(points) || points <= 0) {
      setError('每题分值必须是正数（拒绝负分与零满分）')
      return
    }
    try {
      const res = await onConfirmItems({
        items: [],
        onlyConfident,
        requestId: requestId(),
        scope: { question_no_from: rangeFrom.trim(), question_no_to: rangeTo.trim() },
        defaults: {
          max_points: points,
          max_points_source: rangeSource,
          max_points_evidence: rangeEvidence || undefined,
        },
      })
      setNotice(
        `范围批量完成：确认 ${String(res.confirmed)} 项${res.rejected ? `，拒绝 ${String(res.rejected)} 项（已保留原值）` : ''}。${res.messages.join('；')}`,
      )
      onReload?.()
    } catch (err) {
      setError(apiErrorMessage(err))
    }
  }

  async function handleUnconfirm(itemId: string) {
    if (!onUnconfirm) return
    setError(null)
    setNotice(null)
    try {
      const res = await onUnconfirm({ itemIds: [itemId], requestId: requestId() })
      setNotice(res.message ?? '已撤销确认，值保留，可修改后再次确认。')
      onReload?.()
    } catch (err) {
      setError(apiErrorMessage(err))
    }
  }

  async function handleGroupConfirm(groupKey: string) {
    if (!onConfirmGroup) return
    const g = review.groups.find((x) => x.group_key === groupKey)
    if (!g) return
    const gi = groupInputs[groupKey] ?? {
      points: g.max_points != null ? String(g.max_points) : '',
      source: (g.max_points_source as PointsSource) ?? 'rubric',
    }
    const points = Number(gi.points)
    if (!Number.isFinite(points) || points <= 0) {
      setError(`题组「${g.group_label}」满分必须是正数（拒绝负分与零满分）`)
      return
    }
    setError(null)
    try {
      const res = await onConfirmGroup({
        groupKey,
        maxPoints: points,
        source: gi.source,
        evidence: '',
        requestId: requestId(),
      })
      setNotice(res.message ?? `题组「${g.group_label}」满分已确认。`)
      onReload?.()
    } catch (err) {
      setError(apiErrorMessage(err))
    }
  }

  async function handlePaperMax() {
    if (!onConfirmPaperMax) return
    const points = Number(paperMaxInput)
    if (!Number.isFinite(points) || points <= 0) {
      setError('全卷总分必须是正数（拒绝负分与零满分）')
      return
    }
    setError(null)
    try {
      const res = await onConfirmPaperMax({
        paperMax: points,
        source: paperMaxSource,
        evidence: paperMaxEvidence,
        requestId: requestId(),
      })
      setNotice(res.message ?? '全卷总分已确认。')
      setPaperMaxInput('')
      onReload?.()
    } catch (err) {
      setError(apiErrorMessage(err))
    }
  }

  async function handleConfirmPaper() {
    if (!onConfirmPaper) return
    setError(null)
    try {
      const res = await onConfirmPaper({ requestId: requestId() })
      setNotice(res.message ?? '整卷已确认（服务端复核通过）。')
      onReload?.()
    } catch (err) {
      setError(apiErrorMessage(err))
    }
  }

  return (
    <div className="space-y-4" data-testid="paper-item-review-panel">
      {error ? (
        <div className="flex items-center gap-2 rounded-md border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-700">
          <AlertCircle className="h-4 w-4 shrink-0" />
          <span>{error}</span>
        </div>
      ) : null}
      {notice ? (
        <div className="flex items-center gap-2 rounded-md border border-emerald-200 bg-emerald-50 px-3 py-2 text-sm text-emerald-700">
          <CheckCircle2 className="h-4 w-4 shrink-0" />
          <span>{notice}</span>
        </div>
      ) : null}

      {/* 顶部状态与整卷动作 */}
      <Card>
        <CardHeader>
          <CardTitle className="flex flex-wrap items-center gap-2 text-base">
            题目核对 · {review.paper_version.exam_name}（{review.paper_version.paper_variant} · v{review.paper_version.version_no}）
            <Badge variant={review.paper_version.status === 'confirmed' ? 'outline' : 'secondary'}>
              {review.paper_version.status === 'confirmed' ? '整卷已确认' : '草稿'}
            </Badge>
            {review.paper_version.stats_stale ? <Badge variant="warning">统计待刷新</Badge> : null}
          </CardTitle>
          <CardDescription>
            共 {review.summary.total_items} 项：已确认 {review.summary.confirmed_items}，待核对 {review.summary.pending_items}，含冲突 {review.summary.conflict_items}。
            未确认项不能进入正式统计；满分依据绝不取自最高分或合计倒推。
          </CardDescription>
        </CardHeader>
        <CardContent className="flex flex-wrap items-end gap-3">
          <label className="space-y-1 text-xs">
            <span className="font-medium text-slate-600">全卷总分</span>
            <input
              aria-label="全卷总分"
              value={paperMaxInput}
              onChange={(e) => setPaperMaxInput(e.target.value)}
              placeholder={review.paper_version.paper_max != null ? String(review.paper_version.paper_max) : '如 100'}
              className="w-24 rounded-md border border-slate-200 bg-white px-2 py-1.5 text-sm"
            />
          </label>
          <label className="space-y-1 text-xs">
            <span className="font-medium text-slate-600">依据</span>
            <select
              aria-label="全卷总分依据"
              value={paperMaxSource}
              onChange={(e) => setPaperMaxSource(e.target.value as PointsSource)}
              className="rounded-md border border-slate-200 bg-white pl-2.5 py-1.5 text-sm"
            >
              {POINTS_SOURCE_OPTIONS.map((o) => (
                <option key={o.value} value={o.value}>{o.label}</option>
              ))}
            </select>
          </label>
          <label className="space-y-1 text-xs">
            <span className="font-medium text-slate-600">证据位置</span>
            <input
              aria-label="全卷总分证据"
              value={paperMaxEvidence}
              onChange={(e) => setPaperMaxEvidence(e.target.value)}
              placeholder="如 卷面首行印制"
              className="w-40 rounded-md border border-slate-200 bg-white px-2 py-1.5 text-sm"
            />
          </label>
          <Button size="sm" variant="outline" disabled={busy || !onConfirmPaperMax} onClick={handlePaperMax}>
            确认总分
          </Button>
          <Button size="sm" variant="default" disabled={busy || !onConfirmPaper} onClick={handleConfirmPaper}>
            <ShieldCheck className="h-4 w-4" />
            整卷确认（服务端复核）
          </Button>
        </CardContent>
      </Card>

      {/* 范围批量确认 */}
      <Card>
        <CardHeader>
          <CardTitle className="text-base">按题号范围批量确认</CardTitle>
          <CardDescription>如第 1–7 题每题 3 分统一确认，例外题在下方行内单改。</CardDescription>
        </CardHeader>
        <CardContent className="flex flex-wrap items-end gap-3">
          <label className="space-y-1 text-xs">
            <span className="font-medium text-slate-600">起题号</span>
            <input aria-label="范围起题号" value={rangeFrom} onChange={(e) => setRangeFrom(e.target.value)} className="w-16 rounded-md border border-slate-200 bg-white px-2 py-1.5 text-sm" />
          </label>
          <label className="space-y-1 text-xs">
            <span className="font-medium text-slate-600">止题号</span>
            <input aria-label="范围止题号" value={rangeTo} onChange={(e) => setRangeTo(e.target.value)} className="w-16 rounded-md border border-slate-200 bg-white px-2 py-1.5 text-sm" />
          </label>
          <label className="space-y-1 text-xs">
            <span className="font-medium text-slate-600">每题分值</span>
            <input aria-label="范围每题分值" value={rangePoints} onChange={(e) => setRangePoints(e.target.value)} className="w-16 rounded-md border border-slate-200 bg-white px-2 py-1.5 text-sm" />
          </label>
          <label className="space-y-1 text-xs">
            <span className="font-medium text-slate-600">依据</span>
            <select aria-label="范围确认依据" value={rangeSource} onChange={(e) => setRangeSource(e.target.value as PointsSource)} className="rounded-md border border-slate-200 bg-white pl-2.5 py-1.5 text-sm">
              {POINTS_SOURCE_OPTIONS.map((o) => (
                <option key={o.value} value={o.value}>{o.label}</option>
              ))}
            </select>
          </label>
          <label className="space-y-1 text-xs">
            <span className="font-medium text-slate-600">统一说明/证据</span>
            <input aria-label="范围统一说明" value={rangeEvidence} onChange={(e) => setRangeEvidence(e.target.value)} placeholder="如 教研组统一说明" className="w-44 rounded-md border border-slate-200 bg-white px-2 py-1.5 text-sm" />
          </label>
          <label className="flex items-center gap-1.5 text-xs text-slate-600">
            <input type="checkbox" aria-label="仅保存确定项" checked={onlyConfident} onChange={(e) => setOnlyConfident(e.target.checked)} />
            仅保存确定项（冲突项跳过不保存）
          </label>
          <Button size="sm" variant="outline" disabled={busy} onClick={handleRangeConfirm}>
            范围批量确认
          </Button>
          <Button size="sm" disabled={busy || Object.keys(edits).length === 0} onClick={handleConfirmSelected}>
            确认行内修改（{Object.keys(edits).length} 项）
          </Button>
        </CardContent>
      </Card>

      {/* 题组（只知题组总分） */}
      {review.groups.length > 0 ? (
        <Card>
          <CardHeader>
            <CardTitle className="text-base">题组核对（整题/大题满分）</CardTitle>
            <CardDescription>整题 8 分、两问无明细时：确认组满分 8，两问保持未知；补录后按问统计。</CardDescription>
          </CardHeader>
          <CardContent>
            <div className="overflow-x-auto rounded-md border border-slate-200">
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>题组</TableHead>
                    <TableHead>组满分 / 依据</TableHead>
                    <TableHead>子项已知/总数</TableHead>
                    <TableHead>已知合计</TableHead>
                    <TableHead>冲突</TableHead>
                    <TableHead>确认满分</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {review.groups.map((g) => {
                    const gi = groupInputs[g.group_key] ?? {
                      points: g.max_points != null ? String(g.max_points) : '',
                      source: (g.max_points_source as PointsSource) ?? 'rubric',
                    }
                    return (
                      <TableRow key={g.group_key} data-testid={`review-group-${g.group_key}`}>
                        <TableCell className="text-xs font-medium">{g.group_label}</TableCell>
                        <TableCell className="text-xs">
                          {g.max_points != null ? `${String(g.max_points)}（${g.max_points_source ?? '—'}）` : '未知'}
                        </TableCell>
                        <TableCell className="text-xs">{`${String(g.member_known_count)}/${String(g.member_count)}`}</TableCell>
                        <TableCell className="text-xs">{g.member_known_max_sum ? String(g.member_known_max_sum) : '—'}</TableCell>
                        <TableCell className="max-w-52 text-xs text-rose-600">
                          {g.conflicts.length > 0 ? g.conflicts.map((c) => c.detail ?? c.message).join('；') : '—'}
                        </TableCell>
                        <TableCell>
                          {onConfirmGroup ? (
                            <div className="flex items-center gap-1">
                              <input
                                aria-label={`题组 ${g.group_label} 满分`}
                                value={gi.points}
                                onChange={(e) =>
                                  setGroupInputs((prev) => ({
                                    ...prev,
                                    [g.group_key]: { points: e.target.value, source: gi.source },
                                  }))
                                }
                                placeholder="如 8"
                                className="w-14 rounded border border-slate-200 bg-white px-1.5 py-1 text-xs"
                              />
                              <select
                                aria-label={`题组 ${g.group_label} 满分依据`}
                                value={gi.source}
                                onChange={(e) =>
                                  setGroupInputs((prev) => ({
                                    ...prev,
                                    [g.group_key]: { points: gi.points, source: e.target.value as PointsSource },
                                  }))
                                }
                                className="rounded border border-slate-200 bg-white pl-2 py-1 text-xs"
                              >
                                {POINTS_SOURCE_OPTIONS.map((o) => (
                                  <option key={o.value} value={o.value}>{o.label}</option>
                                ))}
                              </select>
                              <Button size="sm" variant="ghost" className="h-6 px-1.5 text-xs" disabled={busy} onClick={() => handleGroupConfirm(g.group_key)}>
                                {g.max_points != null ? '修订' : '确认'}
                              </Button>
                            </div>
                          ) : null}
                        </TableCell>
                      </TableRow>
                    )
                  })}
                </TableBody>
              </Table>
            </div>
          </CardContent>
        </Card>
      ) : null}

      {/* 核对明细：左原始表头/卷面位置，右满分证据题型答案考点冲突 */}
      <Card>
        <CardHeader>
          <CardTitle className="text-base">计分项核对明细（待核对优先）</CardTitle>
          <CardDescription>
            满分必须提供依据（官方满分字段/评分细则/卷面/统一说明/教师核实）；冲突保留两处值由教师裁定；无法确认只保留原值；答案与考点可空（无答案仍可确认分值与考点）。
          </CardDescription>
        </CardHeader>
        <CardContent>
          <div className="overflow-x-auto rounded-md border border-slate-200">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>状态</TableHead>
                  <TableHead>题项（原始表头/卷面位置）</TableHead>
                  <TableHead>满分 / 依据</TableHead>
                  <TableHead>题型 / 答案</TableHead>
                  <TableHead>主考点</TableHead>
                  <TableHead>实得分参考</TableHead>
                  <TableHead>冲突原因</TableHead>
                  <TableHead>操作</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {items.map((it) => {
                  const e = edits[it.item_id] ?? {}
                  const isConfirmed = it.review_status === 'confirmed'
                  return (
                    <TableRow key={it.item_id} data-testid={`review-item-${it.item_id}`}>
                      <TableCell>
                        <Badge variant={isConfirmed ? 'outline' : it.conflicts.length > 0 ? 'warning' : 'secondary'}>
                          {isConfirmed ? `已确认×${String(it.confirm_seq)}` : '待核对'}
                        </Badge>
                      </TableCell>
                      <TableCell className="text-xs">
                        <div className="font-medium text-slate-700">{it.source_label}</div>
                        <div className="text-slate-400">
                          {volumeLabel(it)}
                          {it.group_label ? ` · ${it.group_label}` : ''}
                        </div>
                      </TableCell>
                      <TableCell>
                        <div className="flex items-center gap-1">
                          <input
                            aria-label={`满分 ${it.item_id}`}
                            value={e.max_points ?? (it.max_points != null ? String(it.max_points) : '')}
                            onChange={(ev) => updateEdit(it.item_id, { max_points: ev.target.value })}
                            placeholder="未知"
                            className="w-14 rounded border border-slate-200 bg-white px-1.5 py-1 text-xs"
                          />
                          <select
                            aria-label={`满分依据 ${it.item_id}`}
                            value={e.max_points_source ?? (it.max_points_source && it.max_points_source !== 'unknown' ? it.max_points_source : '')}
                            onChange={(ev) => updateEdit(it.item_id, { max_points_source: (ev.target.value || undefined) as PointsSource | undefined })}
                            className="rounded border border-slate-200 bg-white pl-2 py-1 text-xs"
                          >
                            <option value="">依据…</option>
                            {POINTS_SOURCE_OPTIONS.map((o) => (
                              <option key={o.value} value={o.value}>{o.label}</option>
                            ))}
                          </select>
                        </div>
                        <input
                          aria-label={`满分证据 ${it.item_id}`}
                          value={e.max_points_evidence ?? it.max_points_evidence ?? ''}
                          onChange={(ev) => updateEdit(it.item_id, { max_points_evidence: ev.target.value })}
                          placeholder="证据位置（可空）"
                          className="mt-1 w-40 rounded border border-slate-200 bg-white px-1.5 py-1 text-xs"
                        />
                      </TableCell>
                      <TableCell>
                        <div className="flex items-center gap-1">
                          <input
                            aria-label={`题型 ${it.item_id}`}
                            value={e.question_type ?? it.question_type ?? ''}
                            onChange={(ev) => updateEdit(it.item_id, { question_type: ev.target.value })}
                            placeholder="题型"
                            className="w-14 rounded border border-slate-200 bg-white px-1.5 py-1 text-xs"
                          />
                          <input
                            aria-label={`参考答案 ${it.item_id}`}
                            value={e.reference_answer ?? it.reference_answer ?? ''}
                            onChange={(ev) => updateEdit(it.item_id, { reference_answer: ev.target.value })}
                            placeholder="答案可空"
                            className="w-16 rounded border border-slate-200 bg-white px-1.5 py-1 text-xs"
                          />
                        </div>
                      </TableCell>
                      <TableCell>
                        <input
                          aria-label={`主考点 ${it.item_id}`}
                          value={e.primary_kp ?? it.primary_kp ?? ''}
                          onChange={(ev) => updateEdit(it.item_id, { primary_kp: ev.target.value })}
                          placeholder="可空"
                          className="w-28 rounded border border-slate-200 bg-white px-1.5 py-1 text-xs"
                        />
                      </TableCell>
                      <TableCell className="text-xs text-slate-500">
                        {it.stats.valid_count > 0
                          ? `均 ${it.stats.avg_score != null ? String(it.stats.avg_score) : '—'} / 最高 ${it.stats.max_observed != null ? String(it.stats.max_observed) : '—'}（${String(it.stats.valid_count)} 人）`
                          : '无数据'}
                      </TableCell>
                      <TableCell className="max-w-52 text-xs text-rose-600">
                        {it.conflicts.length > 0
                          ? it.conflicts.map((c) => c.message ?? c.detail).filter(Boolean).join('；')
                          : '—'}
                      </TableCell>
                      <TableCell>
                        {isConfirmed && onUnconfirm ? (
                          <Button size="sm" variant="ghost" className="h-6 px-1.5 text-xs text-rose-600" disabled={busy} onClick={() => handleUnconfirm(it.item_id)}>
                            <RotateCcw className="mr-0.5 h-3 w-3" />
                            撤销
                          </Button>
                        ) : null}
                      </TableCell>
                    </TableRow>
                  )
                })}
              </TableBody>
            </Table>
          </div>
          {revision > 0 ? (
            <p className="mt-2 text-right text-xs text-slate-400">当前修订版本：r{String(revision)}（提交时校验，防止错版本与并发覆盖）</p>
          ) : null}
        </CardContent>
      </Card>
    </div>
  )
}
