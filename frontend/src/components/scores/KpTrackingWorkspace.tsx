'use client'

/**
 * 跨考试知识点追踪工作台（D7 / #23）。
 *
 * - 跨考次追踪矩阵：班级 / 个人切换，按日期展示全部考试并可切换「只看考到的场次」，
 *   严格区分未考查、尚未标注、缺考、未录、真实零分和满分未知，支持点击下钻原卷与上次可比证据；
 * - 标准知识点目录：稳定编号、标准名称、学科域/消歧说明、同义词别名、可追溯合并与修订历史；
 * - 试卷考点确认：每题至多一个已确认主考点参与汇总，辅助标签仅检索不计分，模型仅建议不自动确认。
 * - 不设置待复测模块，不自动创建任何待办或任务。
 */

import { useEffect, useMemo, useState } from 'react'
import {
  AlertCircle,
  ArrowLeft,
  BookOpen,
  CheckCircle2,
  GitMerge,
  History,
  Layers,
  Plus,
  Search,
  Tag,
  User,
  Users,
} from 'lucide-react'

import {
  addKpAlias,
  confirmKpAlias,
  confirmPaperKpLinks,
  createStandardKp,
  deleteKpAlias,
  fetchClassKpMatrix,
  fetchKpCatalog,
  fetchKpCellEvidence,
  fetchKpRevisions,
  fetchPaperKpLinks,
  fetchStudentKpMatrix,
  mergeStandardKp,
  type KpCellStatus,
  type KpEvidenceResponse,
  type KpMatrixCell,
  type KpMatrixResponse,
  type KpRevisionsResponse,
  type PaperKpLinksResponse,
  type StandardKpItem,
} from '@/lib/kp-tracking-api'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'

type WorkspaceTab = 'matrix' | 'catalog' | 'confirm'

function formatRate(rate: number | null): string {
  if (rate === null || rate === undefined) return '—'
  return `${(rate * 100).toFixed(1)}%`
}

function formatNum(v: number | null): string {
  if (v === null || v === undefined) return '—'
  return Number.isInteger(v) ? String(v) : v.toFixed(2).replace(/\.?0+$/, '')
}

function cellStatusStyle(status: KpCellStatus): string {
  switch (status) {
    case 'scored':
      return 'border-emerald-200 bg-emerald-50/70 text-emerald-900 hover:bg-emerald-100/70'
    case 'real_zero':
      return 'border-rose-300 bg-rose-50 text-rose-800 hover:bg-rose-100'
    case 'unknown_max':
      return 'border-indigo-200 bg-indigo-50/80 text-indigo-900 hover:bg-indigo-100/80'
    case 'absent':
      return 'border-orange-200 bg-orange-50/80 text-orange-800'
    case 'unrecorded':
      return 'border-slate-200 bg-slate-100/80 text-slate-600'
    case 'not_tested':
      return 'border-slate-200/70 bg-white text-slate-400'
    case 'unannotated':
      return 'border-dashed border-amber-300 bg-amber-50/60 text-amber-800'
  }
}

export function KpTrackingWorkspace({
  academicYearId,
  teachingClassId,
  subject = null,
  onBack,
}: {
  academicYearId: number | null
  teachingClassId: number | null
  subject?: string | null
  onBack: () => void
}) {
  const [activeTab, setActiveTab] = useState<WorkspaceTab>('matrix')

  // ── 矩阵状态 ──
  const [matrixMode, setMatrixMode] = useState<'class' | 'student'>('class')
  const [selectedStudentId, setSelectedStudentId] = useState<number | null>(null)
  const [onlyTested, setOnlyTested] = useState(false)
  const [searchTag, setSearchTag] = useState('')
  const [matrix, setMatrix] = useState<KpMatrixResponse | null>(null)
  const [loadingMatrix, setLoadingMatrix] = useState(false)
  const [matrixError, setMatrixError] = useState<string | null>(null)
  const [matrixNonce, setMatrixNonce] = useState(0)

  // ── 下钻证据状态 ──
  const [evidence, setEvidence] = useState<KpEvidenceResponse | null>(null)
  const [loadingEvidence, setLoadingEvidence] = useState(false)

  // ── 目录管理状态 ──
  const [catalog, setCatalog] = useState<StandardKpItem[]>([])
  const [includeMerged, setIncludeMerged] = useState(false)
  const [loadingCatalog, setLoadingCatalog] = useState(false)
  const [catalogError, setCatalogError] = useState<string | null>(null)
  const [catalogNotice, setCatalogNotice] = useState<string | null>(null)
  const [newName, setNewName] = useState('')
  const [newCode, setNewCode] = useState('')
  const [newDomain, setNewDomain] = useState('')
  const [newNote, setNewNote] = useState('')
  const [newAliases, setNewAliases] = useState('')
  const [allowHomonym, setAllowHomonym] = useState(false)
  const [aliasInputs, setAliasInputs] = useState<Record<number, string>>({})
  const [mergeSourceId, setMergeSourceId] = useState<string>('')
  const [mergeTargetId, setMergeTargetId] = useState<string>('')
  const [mergeReason, setMergeReason] = useState('')
  const [revisions, setRevisions] = useState<KpRevisionsResponse | null>(null)

  // ── 试卷考点确认状态 ──
  const [selectedPaperId, setSelectedPaperId] = useState<number | null>(null)
  const [paperLinks, setPaperLinks] = useState<PaperKpLinksResponse | null>(null)
  const [loadingPaperLinks, setLoadingPaperLinks] = useState(false)
  const [confirmBusy, setConfirmBusy] = useState(false)
  const [confirmNotice, setConfirmNotice] = useState<string | null>(null)
  const [itemDrafts, setItemDrafts] = useState<
    Record<
      number,
      {
        primary_kp_id: string
        secondary_kp_ids: number[]
        cognitive_action: string
        difficulty_evidence: string
      }
    >
  >({})

  // 加载矩阵
  useEffect(() => {
    let active = true
    setLoadingMatrix(true)
    setMatrixError(null)
    const req =
      matrixMode === 'student' && selectedStudentId != null
        ? fetchStudentKpMatrix(selectedStudentId, {
            academicYearId,
            teachingClassId,
            subject,
            onlyTested,
            searchTag: searchTag.trim() || undefined,
          })
        : fetchClassKpMatrix({
            academicYearId,
            teachingClassId,
            subject,
            onlyTested,
            searchTag: searchTag.trim() || undefined,
          })
    req
      .then((res) => {
        if (!active) return
        setMatrix(res)
        if (selectedStudentId == null && res.roster_students.length > 0) {
          setSelectedStudentId(res.roster_students[0].identity_id)
        }
        if (selectedPaperId == null) {
          const firstPaper = res.exams.find((e) => e.paper_version_id != null)
          if (firstPaper?.paper_version_id) {
            setSelectedPaperId(firstPaper.paper_version_id)
          }
        }
      })
      .catch((err: unknown) => {
        if (active) setMatrixError(err instanceof Error ? err.message : String(err))
      })
      .finally(() => {
        if (active) setLoadingMatrix(false)
      })
    return () => {
      active = false
    }
  }, [
    academicYearId,
    teachingClassId,
    subject,
    matrixMode,
    selectedStudentId,
    onlyTested,
    searchTag,
    matrixNonce,
  ])

  // 加载目录
  useEffect(() => {
    let active = true
    setLoadingCatalog(true)
    setCatalogError(null)
    fetchKpCatalog({ academicYearId, subject, includeMerged })
      .then((res) => {
        if (active) setCatalog(res.items)
      })
      .catch((err: unknown) => {
        if (active) setCatalogError(err instanceof Error ? err.message : String(err))
      })
      .finally(() => {
        if (active) setLoadingCatalog(false)
      })
    return () => {
      active = false
    }
  }, [academicYearId, subject, includeMerged, matrixNonce])

  // 加载试卷考点绑定（不依赖 matrixNonce，避免单行保存时重置其他行的未保存草稿）
  useEffect(() => {
    if (activeTab !== 'confirm' || selectedPaperId == null) return
    let active = true
    setLoadingPaperLinks(true)
    fetchPaperKpLinks(selectedPaperId, academicYearId, subject)
      .then((res) => {
        if (!active) return
        setPaperLinks(res)
        const nextDrafts: typeof itemDrafts = {}
        for (const it of res.items) {
          nextDrafts[it.scoring_item_id] = {
            primary_kp_id: it.confirmed_primary ? String(it.confirmed_primary.kp_id) : '',
            secondary_kp_ids: it.confirmed_secondaries.map((s) => s.kp_id),
            cognitive_action: it.confirmed_primary?.cognitive_action ?? '',
            difficulty_evidence: it.confirmed_primary?.difficulty_evidence ?? '',
          }
        }
        setItemDrafts(nextDrafts)
      })
      .catch((err: unknown) => {
        if (active) setCatalogError(err instanceof Error ? err.message : String(err))
      })
      .finally(() => {
        if (active) setLoadingPaperLinks(false)
      })
    return () => {
      active = false
    }
  }, [activeTab, selectedPaperId, academicYearId, subject])

  const activeCatalog = useMemo(
    () => catalog.filter((k) => k.status === 'active'),
    [catalog],
  )

  const paperOptions = useMemo(
    () => (matrix?.exams ?? []).filter((e) => e.paper_version_id != null),
    [matrix],
  )

  async function handleInspectCell(kpId: number, cell: KpMatrixCell) {
    if (!cell.paper_version_id || !cell.tested) return
    setLoadingEvidence(true)
    try {
      const res = await fetchKpCellEvidence({
        kpId,
        paperVersionId: cell.paper_version_id,
        academicYearId,
        teachingClassId,
        subject,
        identityId: matrixMode === 'student' ? selectedStudentId : null,
      })
      setEvidence(res)
    } catch (err) {
      setMatrixError(err instanceof Error ? err.message : String(err))
    } finally {
      setLoadingEvidence(false)
    }
  }

  async function handleCreateKp() {
    if (!newName.trim()) return
    setCatalogError(null)
    setCatalogNotice(null)
    try {
      const aliases = newAliases
        .split(/[,，、;；]/)
        .map((s) => s.trim())
        .filter(Boolean)
      const created = await createStandardKp(
        {
          canonical_name: newName.trim(),
          kp_code: newCode.trim() || null,
          domain: newDomain.trim() || null,
          disambiguation_note: newNote.trim() || null,
          aliases,
          allow_homonym: allowHomonym,
        },
        academicYearId,
        subject,
      )
      setNewName('')
      setNewCode('')
      setNewDomain('')
      setNewNote('')
      setNewAliases('')
      setAllowHomonym(false)
      setCatalogNotice(`已新建标准知识点 ${created.kp_code} · ${created.canonical_name}`)
      setMatrixNonce((n) => n + 1)
    } catch (err) {
      setCatalogError(err instanceof Error ? err.message : String(err))
    }
  }

  async function handleAddAlias(kpId: number) {
    const text = (aliasInputs[kpId] ?? '').trim()
    if (!text) return
    setCatalogError(null)
    try {
      await addKpAlias(kpId, text, academicYearId, subject)
      setAliasInputs((prev) => ({ ...prev, [kpId]: '' }))
      setCatalogNotice(`已添加别名「${text}」`)
      setMatrixNonce((n) => n + 1)
    } catch (err) {
      setCatalogError(err instanceof Error ? err.message : String(err))
    }
  }

  async function handleConfirmAlias(kpId: number, aliasId: number) {
    setCatalogError(null)
    try {
      await confirmKpAlias(kpId, aliasId, academicYearId, subject)
      setCatalogNotice('已人工确认该别名')
      setMatrixNonce((n) => n + 1)
    } catch (err) {
      setCatalogError(err instanceof Error ? err.message : String(err))
    }
  }

  async function handleDeleteAlias(kpId: number, aliasId: number) {
    setCatalogError(null)
    try {
      await deleteKpAlias(kpId, aliasId, academicYearId, subject)
      setMatrixNonce((n) => n + 1)
    } catch (err) {
      setCatalogError(err instanceof Error ? err.message : String(err))
    }
  }

  async function handleMergeKp() {
    if (!mergeSourceId || !mergeTargetId) return
    setCatalogError(null)
    setCatalogNotice(null)
    try {
      const res = await mergeStandardKp(
        {
          source_kp_id: Number(mergeSourceId),
          target_kp_id: Number(mergeTargetId),
          reason: mergeReason.trim() || undefined,
        },
        academicYearId,
        subject,
      )
      setMergeSourceId('')
      setMergeTargetId('')
      setMergeReason('')
      setCatalogNotice(
        `已合并至 ${res.target.kp_code} · ${res.target.canonical_name}（迁移 ${String(res.affected_item_count)} 道题目关联，历史修订已留痕）`,
      )
      setMatrixNonce((n) => n + 1)
    } catch (err) {
      setCatalogError(err instanceof Error ? err.message : String(err))
    }
  }

  async function handleLoadRevisions(kpId: number) {
    try {
      const res = await fetchKpRevisions(kpId, academicYearId, subject)
      setRevisions(res)
    } catch (err) {
      setCatalogError(err instanceof Error ? err.message : String(err))
    }
  }

  async function handleConfirmItemLink(scoringItemId: number) {
    if (selectedPaperId == null) return
    const draft = itemDrafts[scoringItemId]
    if (!draft) return
    setConfirmBusy(true)
    setConfirmNotice(null)
    setCatalogError(null)
    try {
      const res = await confirmPaperKpLinks(
        selectedPaperId,
        [
          {
            scoring_item_id: scoringItemId,
            primary_kp_id: draft.primary_kp_id ? Number(draft.primary_kp_id) : null,
            clear_primary: !draft.primary_kp_id,
            secondary_kp_ids: draft.secondary_kp_ids,
            cognitive_action: draft.cognitive_action.trim() || null,
            difficulty_evidence: draft.difficulty_evidence.trim() || null,
          },
        ],
        academicYearId,
        subject,
      )
      setPaperLinks(res.paper_links)
      const savedItem = res.paper_links.items.find((it) => it.scoring_item_id === scoringItemId)
      if (savedItem) {
        setItemDrafts((prev) => ({
          ...prev,
          [scoringItemId]: {
            primary_kp_id: savedItem.confirmed_primary
              ? String(savedItem.confirmed_primary.kp_id)
              : '',
            secondary_kp_ids: savedItem.confirmed_secondaries.map((s) => s.kp_id),
            cognitive_action: savedItem.confirmed_primary?.cognitive_action ?? '',
            difficulty_evidence: savedItem.confirmed_primary?.difficulty_evidence ?? '',
          },
        }))
      }
      setConfirmNotice('已人工确认本题标准考点关联')
      setMatrixNonce((n) => n + 1)
    } catch (err) {
      setCatalogError(err instanceof Error ? err.message : String(err))
    } finally {
      setConfirmBusy(false)
    }
  }

  return (
    <div className="space-y-6" data-slot="kp-tracking-workspace">
      {/* 顶部返回与页头 */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <Button variant="outline" size="sm" onClick={onBack}>
            <ArrowLeft className="h-4 w-4" />
            返回成绩分析
          </Button>
          <div>
            <h1 className="text-xl font-semibold tracking-tight text-slate-900">
              跨考试知识点追踪
            </h1>
            <p className="text-xs text-slate-500">
              {matrix?.subject ? `${matrix.subject} · ` : ''}
              用已确认的标准主考点串联不同试卷，按实际考查日期回看历次表现
            </p>
          </div>
        </div>
        <div className="inline-flex rounded-md border border-slate-200 bg-slate-50 p-0.5" role="tablist">
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === 'matrix'}
            onClick={() => setActiveTab('matrix')}
            className={`inline-flex items-center gap-1.5 rounded px-3 py-1.5 text-xs font-medium transition ${
              activeTab === 'matrix'
                ? 'bg-white text-slate-900 shadow-sm'
                : 'text-slate-600 hover:text-slate-900'
            }`}
          >
            <Layers className="h-3.5 w-3.5" />
            跨考次矩阵
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === 'catalog'}
            onClick={() => setActiveTab('catalog')}
            className={`inline-flex items-center gap-1.5 rounded px-3 py-1.5 text-xs font-medium transition ${
              activeTab === 'catalog'
                ? 'bg-white text-slate-900 shadow-sm'
                : 'text-slate-600 hover:text-slate-900'
            }`}
          >
            <BookOpen className="h-3.5 w-3.5" />
            标准知识点目录
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === 'confirm'}
            onClick={() => setActiveTab('confirm')}
            className={`inline-flex items-center gap-1.5 rounded px-3 py-1.5 text-xs font-medium transition ${
              activeTab === 'confirm'
                ? 'bg-white text-slate-900 shadow-sm'
                : 'text-slate-600 hover:text-slate-900'
            }`}
          >
            <CheckCircle2 className="h-3.5 w-3.5" />
            试卷考点确认
          </button>
        </div>
      </div>

      {/* 口径声明 */}
      <div className="rounded-md border border-slate-200 bg-slate-50/80 px-3 py-2 text-xs text-slate-600">
        {matrix?.disclaimer ??
          '仅基于经人工确认的标准主考点与核实计分事实回看历次考查证据；辅助标签仅用于检索不计入汇总，未考查与缺口不记零分、不自动生成待办或待复测任务。'}
      </div>

      {matrixError || catalogError ? (
        <div className="flex items-center gap-2 rounded-md border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-700">
          <AlertCircle className="h-4 w-4 shrink-0" />
          <span>{matrixError || catalogError}</span>
        </div>
      ) : null}

      {catalogNotice || confirmNotice ? (
        <div className="flex items-center gap-2 rounded-md border border-emerald-200 bg-emerald-50 px-3 py-2 text-sm text-emerald-800">
          <CheckCircle2 className="h-4 w-4 shrink-0" />
          <span>{catalogNotice || confirmNotice}</span>
        </div>
      ) : null}

      {/* ───────── Tab 1: 跨考次追踪矩阵 ───────── */}
      {activeTab === 'matrix' ? (
        <div className="space-y-4">
          <Card>
            <CardContent className="flex flex-wrap items-center justify-between gap-3 py-3">
              <div className="flex flex-wrap items-center gap-2">
                <div className="inline-flex rounded-md border border-slate-200 bg-slate-50 p-0.5">
                  <button
                    type="button"
                    onClick={() => {
                      setMatrixMode('class')
                      setEvidence(null)
                    }}
                    className={`inline-flex items-center gap-1 rounded px-2.5 py-1 text-xs font-medium ${
                      matrixMode === 'class' ? 'bg-white text-slate-900 shadow-sm' : 'text-slate-600'
                    }`}
                  >
                    <Users className="h-3.5 w-3.5" />
                    班级矩阵
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setMatrixMode('student')
                      setEvidence(null)
                    }}
                    className={`inline-flex items-center gap-1 rounded px-2.5 py-1 text-xs font-medium ${
                      matrixMode === 'student' ? 'bg-white text-slate-900 shadow-sm' : 'text-slate-600'
                    }`}
                  >
                    <User className="h-3.5 w-3.5" />
                    个人矩阵
                  </button>
                </div>

                {matrixMode === 'student' ? (
                  <select
                    aria-label="选择学生"
                    value={selectedStudentId != null ? String(selectedStudentId) : ''}
                    onChange={(e) => {
                      setSelectedStudentId(e.target.value ? Number(e.target.value) : null)
                      setEvidence(null)
                    }}
                    className="rounded-md border border-slate-200 bg-white pl-2.5 py-1 text-xs text-slate-800"
                  >
                    {(matrix?.roster_students ?? []).map((st) => (
                      <option key={st.identity_id} value={String(st.identity_id)}>
                        {st.display_name}
                      </option>
                    ))}
                  </select>
                ) : null}

                <label className="inline-flex cursor-pointer items-center gap-1.5 rounded-md border border-slate-200 bg-white px-2.5 py-1 text-xs text-slate-700">
                  <input
                    type="checkbox"
                    checked={onlyTested}
                    onChange={(e) => setOnlyTested(e.target.checked)}
                    className="rounded border-slate-300"
                  />
                  只看考到的场次
                </label>
              </div>

              <div className="relative min-w-[240px]">
                <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-400" />
                <input
                  type="text"
                  value={searchTag}
                  onChange={(e) => setSearchTag(e.target.value)}
                  placeholder="检索标准名、编号、别名或辅助标签…"
                  className="w-full rounded-md border border-slate-200 bg-white py-1 pl-8 pr-3 text-xs text-slate-800"
                />
              </div>
            </CardContent>
          </Card>

          {/* 状态图例 */}
          <div className="flex flex-wrap items-center gap-2 text-[11px] text-slate-600">
            <span className="font-medium text-slate-700">状态区分：</span>
            <span className="rounded border border-emerald-200 bg-emerald-50 px-2 py-0.5 text-emerald-900">
              实考得分
            </span>
            <span className="rounded border border-rose-300 bg-rose-50 px-2 py-0.5 font-medium text-rose-800">
              真实零分（实考 0 分）
            </span>
            <span className="rounded border border-indigo-200 bg-indigo-50 px-2 py-0.5 text-indigo-900">
              满分未知（不算得分率）
            </span>
            <span className="rounded border border-orange-200 bg-orange-50 px-2 py-0.5 text-orange-800">
              缺考
            </span>
            <span className="rounded border border-slate-200 bg-slate-100 px-2 py-0.5 text-slate-600">
              未录
            </span>
            <span className="rounded border border-slate-200 bg-white px-2 py-0.5 text-slate-500">
              未考查（标注完整）
            </span>
            <span className="rounded border border-dashed border-amber-300 bg-amber-50 px-2 py-0.5 text-amber-800">
              尚未标注（不可判未考查）
            </span>
          </div>

          <Card>
            <CardHeader className="pb-2">
              <CardTitle className="text-base">
                {matrixMode === 'student' && matrix?.student
                  ? `${matrix.student.display_name} · 历次知识点考查矩阵`
                  : '班级历次知识点考查矩阵'}
              </CardTitle>
              <CardDescription>
                {loadingMatrix
                  ? '正在加载跨考试矩阵…'
                  : `共 ${String(matrix?.rows.length ?? 0)} 个标准知识点 × ${String(matrix?.exams.length ?? 0)} 场考试（按日期升序，点击已考查单元格查看原卷题目与历次对比）`}
              </CardDescription>
            </CardHeader>
            <CardContent>
              {matrix && matrix.rows.length > 0 && matrix.exams.length > 0 ? (
                <div className="overflow-x-auto rounded-md border border-slate-200">
                  <Table>
                    <TableHeader>
                      <TableRow>
                        <TableHead className="sticky left-0 z-10 min-w-[200px] whitespace-nowrap bg-slate-50">
                          标准知识点（稳定编号）
                        </TableHead>
                        {matrix.exams.map((ex) => (
                          <TableHead key={ex.col_key} className="min-w-[165px] whitespace-nowrap bg-slate-50">
                            <div className="font-medium text-slate-900">{ex.exam_label}</div>
                            <div className="mt-0.5 flex items-center gap-1.5 text-[11px] font-normal text-slate-500">
                              <span>{ex.exam_date ?? '日期未录'}</span>
                              <Badge
                                variant={ex.annotation_complete ? 'outline' : 'secondary'}
                                className="h-4 px-1 text-[10px]"
                              >
                                {ex.annotation_complete ? '标注完整' : '标注未完'}
                              </Badge>
                            </div>
                          </TableHead>
                        ))}
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {matrix.rows.map((row) => (
                        <TableRow key={row.kp_id}>
                          <TableCell className="sticky left-0 z-10 bg-white align-top">
                            <div className="font-medium text-slate-900">{row.canonical_name}</div>
                            <div className="mt-0.5 flex flex-wrap items-center gap-1 text-[11px] text-slate-500">
                              <span className="font-mono">{row.kp_code}</span>
                              {row.domain ? (
                                <Badge variant="outline" className="h-4 px-1 text-[10px]">
                                  {row.domain}
                                </Badge>
                              ) : null}
                              <span>考到 {String(row.tested_exam_count)} 场</span>
                            </div>
                            {row.matched_via_secondary ? (
                              <div className="mt-1">
                                <Badge variant="secondary" className="text-[10px]">
                                  辅助标签命中（仅检索不计分）
                                </Badge>
                              </div>
                            ) : null}
                          </TableCell>
                          {row.cells.map((cell) => {
                            const clickable = cell.tested && cell.paper_version_id != null
                            return (
                              <TableCell key={cell.col_key} className="align-top p-2">
                                <button
                                  type="button"
                                  disabled={!clickable}
                                  onClick={() => handleInspectCell(row.kp_id, cell)}
                                  title={cell.status_detail ?? cell.status_label}
                                  className={`w-full rounded-md border p-2 text-left text-xs transition ${cellStatusStyle(
                                    cell.status,
                                  )} ${clickable ? 'cursor-pointer' : 'cursor-default'}`}
                                >
                                  <div className="flex items-center justify-between gap-1">
                                    <span className="font-semibold">
                                      {cell.status === 'scored'
                                        ? formatRate(cell.score_rate)
                                        : cell.status_label}
                                    </span>
                                    {cell.tested ? (
                                      <span className="text-[10px] opacity-80">
                                        {String(cell.item_count)} 题
                                      </span>
                                    ) : null}
                                  </div>

                                  {cell.tested ? (
                                    <div className="mt-1 space-y-0.5 text-[11px]">
                                      <div>
                                        {matrixMode === 'class' ? '有效总分' : '实得'}{' '}
                                        {formatNum(cell.actual_score)}
                                        {(cell.effective_max_points ?? cell.max_points) != null
                                          ? ` / ${formatNum(cell.effective_max_points ?? cell.max_points)}`
                                          : ' / 满分未知'}
                                      </div>
                                      {matrixMode === 'class' && cell.paper_max_points != null ? (
                                        <div
                                          className={`text-[10px] ${
                                            cell.partial_unrecorded
                                              ? 'font-medium text-amber-800'
                                              : 'opacity-80'
                                          }`}
                                        >
                                          卷面满分 {formatNum(cell.paper_max_points)}
                                          {cell.partial_unrecorded
                                            ? ` · 含 ${String(cell.unrecorded_item_count ?? 0)} 题未录`
                                            : ''}
                                        </div>
                                      ) : cell.partial_unrecorded ||
                                        (cell.paper_max_points != null &&
                                          cell.effective_max_points != null &&
                                          cell.paper_max_points !== cell.effective_max_points) ? (
                                        <div className="text-[10px] font-medium text-amber-800">
                                          卷面满分 {formatNum(cell.paper_max_points ?? null)} · 含{' '}
                                          {String(cell.unrecorded_item_count ?? 0)} 题未录
                                        </div>
                                      ) : null}
                                      <div className="opacity-80">
                                        有效 {String(cell.valid_count)} 人
                                        {cell.question_types.length > 0
                                          ? ` · ${cell.question_types.join('/')}`
                                          : ''}
                                      </div>
                                      {cell.comparison ? (
                                        <div className="pt-0.5 text-[10px] opacity-90">
                                          {cell.comparison.status === 'single_occurrence'
                                            ? '仅一次考查'
                                            : cell.comparison.status === 'different_requirement'
                                              ? `要求不同·仅并排（距上次${
                                                  cell.comparison.interval_days != null
                                                    ? `${String(cell.comparison.interval_days)}天`
                                                    : '—'
                                                }）`
                                              : cell.comparison.status === 'comparable' &&
                                                  cell.comparison.rate_delta != null
                                                ? `较上次 ${
                                                    cell.comparison.rate_delta >= 0 ? '+' : ''
                                                  }${(cell.comparison.rate_delta * 100).toFixed(1)}pp（${
                                                    cell.comparison.interval_days != null
                                                      ? `${String(cell.comparison.interval_days)}天`
                                                      : ''
                                                  }）`
                                                : cell.comparison.label}
                                        </div>
                                      ) : null}
                                    </div>
                                  ) : (
                                    <div className="mt-1 text-[10px] opacity-80">
                                      {cell.status === 'unannotated' ? '标注未完' : '本场未考'}
                                    </div>
                                  )}
                                </button>
                              </TableCell>
                            )
                          })}
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                </div>
              ) : (
                <div className="rounded-md border border-dashed border-slate-200 p-6 text-center text-xs text-slate-500">
                  {loadingMatrix
                    ? '正在加载…'
                    : '暂无可展示的标准知识点或考试记录。可先在「标准知识点目录」建档并在「试卷考点确认」中人工确认主考点。'}
                </div>
              )}
            </CardContent>
          </Card>

          {/* 下钻原卷与上次可比证据面板 */}
          {loadingEvidence ? (
            <Card>
              <CardContent className="py-4 text-xs text-slate-500">正在加载原卷题目与历次对比…</CardContent>
            </Card>
          ) : evidence ? (
            <Card className="border-sky-200 bg-sky-50/20" data-slot="kp-evidence-panel">
              <CardHeader className="pb-2">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <CardTitle className="text-base">
                    原卷题目与历次对比 · {evidence.kp.canonical_name}（{evidence.kp.kp_code}）
                  </CardTitle>
                  <Button size="sm" variant="ghost" onClick={() => setEvidence(null)}>
                    关闭详情
                  </Button>
                </div>
                <CardDescription>
                  当前场次：{evidence.current.exam_label}（{evidence.current.exam_date ?? '日期未录'}）
                  {evidence.student ? ` · 学生：${evidence.student.display_name}` : ' · 班级汇总'}
                </CardDescription>
              </CardHeader>
              <CardContent className="space-y-4">
                {/* 上次实际考查对照卡片 */}
                {evidence.current.comparison ? (
                  <div className="rounded-md border border-slate-200 bg-white p-3 text-xs">
                    <div className="font-semibold text-slate-900">
                      跨场回看结论：{evidence.current.comparison.label}
                    </div>
                    {evidence.current.comparison.prev_exam_name ? (
                      <div className="mt-2 grid gap-2 sm:grid-cols-2">
                        <div className="rounded border border-slate-100 bg-slate-50 p-2">
                          <div className="font-medium text-slate-700">上次实际考查</div>
                          <div className="mt-1 space-y-0.5 text-slate-600">
                            <div>
                              考试：{evidence.current.comparison.prev_exam_name}（
                              {evidence.current.comparison.prev_actual_date ?? '日期未录'}）
                            </div>
                            <div>
                              间隔：
                              {evidence.current.comparison.interval_days != null
                                ? `${String(evidence.current.comparison.interval_days)} 天`
                                : '—'}
                              {evidence.current.comparison.interval_exams != null
                                ? ` · 中间跨越 ${String(evidence.current.comparison.interval_exams)} 场未考/缺口`
                                : ''}
                            </div>
                            <div>
                              题型/动作：
                              {(evidence.current.comparison.prev_question_types ?? []).join('/') || '未标'} ·{' '}
                              {(evidence.current.comparison.prev_cognitive_actions ?? []).join('/') || '未标'}
                            </div>
                            <div>
                              {evidence.mode === 'class' ? '有效总得分/有效总满分：' : '实得/有效满分：'}
                              {formatNum(evidence.current.comparison.prev_actual_score ?? null)} /{' '}
                              {formatNum(
                                evidence.current.comparison.prev_effective_max_points ??
                                  evidence.current.comparison.prev_max_points ??
                                  null,
                              )}
                              （得分率 {formatRate(evidence.current.comparison.prev_score_rate)}，有效{' '}
                              {String(evidence.current.comparison.prev_valid_count ?? 0)} 人
                              {evidence.mode !== 'class' &&
                              (evidence.current.comparison.prev_partial_unrecorded ||
                                (evidence.current.comparison.prev_paper_max_points != null &&
                                  evidence.current.comparison.prev_effective_max_points != null &&
                                  evidence.current.comparison.prev_paper_max_points !==
                                    evidence.current.comparison.prev_effective_max_points))
                                ? `，卷面满分 ${formatNum(evidence.current.comparison.prev_paper_max_points ?? null)}，含 ${String(evidence.current.comparison.prev_unrecorded_item_count ?? 0)} 题未录`
                                : ''}
                              ）
                            </div>
                            {evidence.mode === 'class' ? (
                              <div className="text-[11px] text-slate-500">
                                {evidence.current.comparison.prev_paper_max_points != null
                                  ? `卷面满分：${formatNum(evidence.current.comparison.prev_paper_max_points)}`
                                  : '卷面满分：未知'}
                                {evidence.current.comparison.prev_partial_unrecorded
                                  ? ` · 含 ${String(evidence.current.comparison.prev_unrecorded_item_count ?? 0)} 题未录`
                                  : ''}
                                {evidence.current.comparison.prev_item_avg_score_sum != null
                                  ? ` · 各题均分之和：${formatNum(evidence.current.comparison.prev_item_avg_score_sum)}`
                                  : ''}
                              </div>
                            ) : null}
                          </div>
                        </div>
                        <div className="rounded border border-sky-100 bg-sky-50/40 p-2">
                          <div className="font-medium text-slate-700">本次考查</div>
                          <div className="mt-1 space-y-0.5 text-slate-600">
                            <div>
                              考试：{evidence.current.exam_label}（
                              {evidence.current.exam_date ?? '日期未录'}）
                            </div>
                            <div>
                              题型/动作：{evidence.current.question_types.join('/') || '未标'} ·{' '}
                              {evidence.current.cognitive_actions.join('/') || '未标'}
                            </div>
                            <div>
                              难度说明：{evidence.current.difficulty_evidences.join('；') || '未标'}
                            </div>
                            <div>
                              {evidence.mode === 'class' ? '有效总得分/有效总满分：' : '实得/有效满分：'}
                              {formatNum(evidence.current.actual_score)} /{' '}
                              {formatNum(
                                evidence.current.effective_max_points ?? evidence.current.max_points,
                              )}
                              （得分率 {formatRate(evidence.current.score_rate)}，有效{' '}
                              {String(evidence.current.valid_count)} 人
                              {evidence.mode !== 'class' &&
                              (evidence.current.partial_unrecorded ||
                                (evidence.current.paper_max_points != null &&
                                  evidence.current.effective_max_points != null &&
                                  evidence.current.paper_max_points !==
                                    evidence.current.effective_max_points))
                                ? `，卷面满分 ${formatNum(evidence.current.paper_max_points ?? null)}，含 ${String(evidence.current.unrecorded_item_count ?? 0)} 题未录`
                                : ''}
                              ）
                            </div>
                            {evidence.mode === 'class' ? (
                              <div className="text-[11px] text-slate-500">
                                {evidence.current.paper_max_points != null
                                  ? `卷面满分：${formatNum(evidence.current.paper_max_points)}`
                                  : '卷面满分：未知'}
                                {evidence.current.partial_unrecorded
                                  ? ` · 含 ${String(evidence.current.unrecorded_item_count ?? 0)} 题未录`
                                  : ''}
                                {evidence.current.item_avg_score_sum != null
                                  ? ` · 各题均分之和：${formatNum(evidence.current.item_avg_score_sum)}`
                                  : ''}
                              </div>
                            ) : null}
                          </div>
                        </div>
                      </div>
                    ) : (
                      <div className="mt-1 text-slate-600">
                        本场为该标准知识点的首次考查记录，仅展示当次原卷题目与得分情况（不构造趋势、不自动创建任务）。
                      </div>
                    )}
                  </div>
                ) : null}

                {/* 本场原卷逐题明细 */}
                <div className="overflow-x-auto rounded-md border border-slate-200 bg-white">
                  <Table>
                    <TableHeader>
                      <TableRow>
                        <TableHead className="whitespace-nowrap">题号 / 原卷位置</TableHead>
                        <TableHead className="whitespace-nowrap">题型 / 考查方式</TableHead>
                        <TableHead className="whitespace-nowrap">难度说明</TableHead>
                        <TableHead className="whitespace-nowrap">实得分</TableHead>
                        <TableHead className="whitespace-nowrap">满分与出处</TableHead>
                        <TableHead className="whitespace-nowrap">有效人数</TableHead>
                        {evidence.mode === 'student' ? (
                          <TableHead className="whitespace-nowrap">学生作答</TableHead>
                        ) : null}
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {evidence.current.items.map((it) => (
                        <TableRow key={it.scoring_item_id}>
                          <TableCell className="text-xs font-medium">
                            <div>
                              {it.question_no
                                ? `第 ${it.question_no}${it.sub_no ? `(${it.sub_no})` : ''} 题`
                                : it.source_label}
                            </div>
                            <div className="text-[11px] font-normal text-slate-500">
                              {it.paper_path ?? it.source_label}
                            </div>
                          </TableCell>
                          <TableCell className="text-xs">
                            <div>{it.question_type ?? '—'}</div>
                            <div className="text-[11px] text-slate-500">{it.cognitive_action ?? '—'}</div>
                          </TableCell>
                          <TableCell className="text-xs text-slate-600">
                            {it.difficulty_evidence ?? '—'}
                          </TableCell>
                          <TableCell className="text-xs font-medium">
                            {formatNum(it.actual_score)}
                          </TableCell>
                          <TableCell className="text-xs">
                            <div>{it.max_confirmed ? formatNum(it.max_points) : '满分未知'}</div>
                            <div className="text-[11px] text-slate-500">
                              {it.max_points_source ?? 'unknown'}
                              {it.max_points_evidence ? ` · ${it.max_points_evidence}` : ''}
                            </div>
                          </TableCell>
                          <TableCell className="text-xs">{String(it.valid_count)}</TableCell>
                          {evidence.mode === 'student' ? (
                            <TableCell className="text-xs">{it.student_raw_answer ?? '—'}</TableCell>
                          ) : null}
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                </div>
              </CardContent>
            </Card>
          ) : null}
        </div>
      ) : null}

      {/* ───────── Tab 2: 标准知识点目录与别名治理 ───────── */}
      {activeTab === 'catalog' ? (
        <div className="space-y-4">
          <Card>
            <CardHeader className="pb-2">
              <CardTitle className="text-base">新增标准知识点</CardTitle>
              <CardDescription>
                维护稳定编号、标准名称、同义词别名与重名异义消歧说明；修改或合并均保留修订记录。
              </CardDescription>
            </CardHeader>
            <CardContent className="space-y-3">
              <div className="grid gap-2 sm:grid-cols-3">
                <input
                  type="text"
                  value={newName}
                  onChange={(e) => setNewName(e.target.value)}
                  placeholder="标准名称（必填，如：动量守恒）"
                  className="rounded-md border border-slate-200 px-2.5 py-1.5 text-xs"
                />
                <input
                  type="text"
                  value={newCode}
                  onChange={(e) => setNewCode(e.target.value)}
                  placeholder="稳定编号（留空自动生成，如 KP-PHY-0001）"
                  className="rounded-md border border-slate-200 px-2.5 py-1.5 text-xs"
                />
                <input
                  type="text"
                  value={newDomain}
                  onChange={(e) => setNewDomain(e.target.value)}
                  placeholder="学科域/模块（如：力学、电磁学）"
                  className="rounded-md border border-slate-200 px-2.5 py-1.5 text-xs"
                />
              </div>
              <div className="grid gap-2 sm:grid-cols-2">
                <input
                  type="text"
                  value={newAliases}
                  onChange={(e) => setNewAliases(e.target.value)}
                  placeholder="同义词别名（逗号分隔，如：动量守恒定律, 系统动量守恒）"
                  className="rounded-md border border-slate-200 px-2.5 py-1.5 text-xs"
                />
                <input
                  type="text"
                  value={newNote}
                  onChange={(e) => setNewNote(e.target.value)}
                  placeholder="重名异义消歧说明（可选）"
                  className="rounded-md border border-slate-200 px-2.5 py-1.5 text-xs"
                />
              </div>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <label className="inline-flex items-center gap-1.5 text-xs text-slate-600">
                  <input
                    type="checkbox"
                    checked={allowHomonym}
                    onChange={(e) => setAllowHomonym(e.target.checked)}
                  />
                  允许重名异义（与已有同名知识点区分不同含义）
                </label>
                <Button size="sm" onClick={handleCreateKp} disabled={!newName.trim()}>
                  <Plus className="h-3.5 w-3.5" />
                  新建标准知识点
                </Button>
              </div>
            </CardContent>
          </Card>

          <Card>
            <CardHeader className="pb-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <CardTitle className="text-base">标准知识点列表</CardTitle>
                <label className="inline-flex items-center gap-1.5 text-xs text-slate-600">
                  <input
                    type="checkbox"
                    checked={includeMerged}
                    onChange={(e) => setIncludeMerged(e.target.checked)}
                  />
                  显示已合并/归档条目
                </label>
              </div>
            </CardHeader>
            <CardContent className="space-y-4">
              {loadingCatalog ? (
                <div className="text-xs text-slate-500">正在加载目录…</div>
              ) : (
                <div className="overflow-x-auto rounded-md border border-slate-200">
                  <Table>
                    <TableHeader>
                      <TableRow>
                        <TableHead className="whitespace-nowrap">稳定编号</TableHead>
                        <TableHead className="whitespace-nowrap">标准名称 / 消歧说明</TableHead>
                        <TableHead className="whitespace-nowrap">别名（同义词）</TableHead>
                        <TableHead className="whitespace-nowrap">状态 / 操作</TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {catalog.map((kp) => (
                        <TableRow key={kp.id}>
                          <TableCell className="whitespace-nowrap font-mono text-xs">{kp.kp_code}</TableCell>
                          <TableCell className="text-xs">
                            <div className="font-medium text-slate-900">
                              {kp.canonical_name}
                              {kp.domain ? (
                                <Badge variant="outline" className="ml-1.5 text-[10px]">
                                  {kp.domain}
                                </Badge>
                              ) : null}
                            </div>
                            {kp.disambiguation_note ? (
                              <div className="mt-0.5 text-[11px] text-slate-500">
                                {kp.disambiguation_note}
                              </div>
                            ) : null}
                          </TableCell>
                          <TableCell className="text-xs">
                            <div className="flex flex-wrap gap-1">
                              {kp.aliases.map((a) => (
                                <span
                                  key={a.id}
                                  className="inline-flex items-center gap-1 rounded border border-slate-200 bg-slate-50 px-1.5 py-0.5 text-[11px]"
                                >
                                  <Tag className="h-2.5 w-2.5 text-slate-400" />
                                  {a.alias_text}
                                  {a.confirm_state === 'suggested' ? (
                                    <button
                                      type="button"
                                      onClick={() => handleConfirmAlias(kp.id, a.id)}
                                      className="text-sky-600 underline"
                                    >
                                      确认
                                    </button>
                                  ) : null}
                                  <button
                                    type="button"
                                    onClick={() => handleDeleteAlias(kp.id, a.id)}
                                    className="text-slate-400 hover:text-rose-600"
                                    aria-label={`删除别名 ${a.alias_text}`}
                                  >
                                    ×
                                  </button>
                                </span>
                              ))}
                            </div>
                            {kp.status === 'active' ? (
                              <div className="mt-1.5 flex items-center gap-1">
                                <input
                                  type="text"
                                  value={aliasInputs[kp.id] ?? ''}
                                  onChange={(e) =>
                                    setAliasInputs((prev) => ({ ...prev, [kp.id]: e.target.value }))
                                  }
                                  placeholder="添加别名…"
                                  className="w-32 rounded border border-slate-200 px-1.5 py-0.5 text-[11px]"
                                />
                                <Button
                                  size="sm"
                                  variant="outline"
                                  className="h-6 px-2 text-[11px]"
                                  onClick={() => handleAddAlias(kp.id)}
                                >
                                  添加
                                </Button>
                              </div>
                            ) : null}
                          </TableCell>
                          <TableCell className="text-xs">
                            <div className="flex items-center gap-2">
                              <Badge
                                variant={kp.status === 'active' ? 'outline' : 'secondary'}
                                className="whitespace-nowrap"
                              >
                                {kp.status === 'active'
                                  ? `启用 v${String(kp.revision_no)}`
                                  : kp.status === 'merged'
                                    ? `已合并→${kp.merged_into_code ?? ''}`
                                    : '已归档'}
                              </Badge>
                              <Button
                                size="sm"
                                variant="ghost"
                                className="h-6 px-2 text-[11px]"
                                onClick={() => handleLoadRevisions(kp.id)}
                              >
                                <History className="mr-1 h-3 w-3" />
                                修订记录
                              </Button>
                            </div>
                          </TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                </div>
              )}

              {/* 合并重复知识点 */}
              <div className="rounded-md border border-slate-200 bg-slate-50/70 p-3">
                <div className="flex items-center gap-1.5 text-xs font-semibold text-slate-800">
                  <GitMerge className="h-3.5 w-3.5" />
                  合并重复知识点（保留稳定编号指向与历史修订日志）
                </div>
                <div className="mt-2 flex flex-wrap items-center gap-2">
                  <select
                    aria-label="源知识点"
                    value={mergeSourceId}
                    onChange={(e) => setMergeSourceId(e.target.value)}
                    className="rounded border border-slate-200 bg-white pl-2 py-1 text-xs"
                  >
                    <option value="">选择源知识点（将被合并）</option>
                    {activeCatalog.map((k) => (
                      <option key={k.id} value={String(k.id)}>
                        {k.kp_code} · {k.canonical_name}
                      </option>
                    ))}
                  </select>
                  <span className="text-xs text-slate-500">→ 合并至 →</span>
                  <select
                    aria-label="目标知识点"
                    value={mergeTargetId}
                    onChange={(e) => setMergeTargetId(e.target.value)}
                    className="rounded border border-slate-200 bg-white pl-2 py-1 text-xs"
                  >
                    <option value="">选择目标标准知识点</option>
                    {activeCatalog.map((k) => (
                      <option key={k.id} value={String(k.id)}>
                        {k.kp_code} · {k.canonical_name}
                      </option>
                    ))}
                  </select>
                  <input
                    type="text"
                    value={mergeReason}
                    onChange={(e) => setMergeReason(e.target.value)}
                    placeholder="合并原因（可选）"
                    className="rounded border border-slate-200 bg-white pl-2 py-1 text-xs"
                  />
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={!mergeSourceId || !mergeTargetId || mergeSourceId === mergeTargetId}
                    onClick={handleMergeKp}
                  >
                    确认合并
                  </Button>
                </div>
              </div>

              {revisions ? (
                <div className="rounded-md border border-slate-200 bg-white p-3 text-xs">
                  <div className="flex items-center justify-between">
                    <span className="font-semibold">
                      修订历史 · {revisions.kp_code} {revisions.canonical_name}
                    </span>
                    <Button size="sm" variant="ghost" onClick={() => setRevisions(null)}>
                      关闭
                    </Button>
                  </div>
                  <div className="mt-2 space-y-1">
                    {revisions.revisions.map((r) => (
                      <div key={r.id} className="rounded border border-slate-100 bg-slate-50 p-1.5">
                        <span className="font-medium">{r.action}</span> ·{' '}
                        <span className="text-slate-500">{r.created_at ?? ''}</span>
                        <div className="mt-0.5 font-mono text-[11px] text-slate-600">
                          {JSON.stringify(r.detail)}
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              ) : null}
            </CardContent>
          </Card>
        </div>
      ) : null}

      {/* ───────── Tab 3: 试卷考点人工确认 ───────── */}
      {activeTab === 'confirm' ? (
        <Card>
          <CardHeader className="pb-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <CardTitle className="text-base">试卷计分项 ↔ 标准考点人工确认</CardTitle>
                <CardDescription>
                  每题至多确认 1 个主考点参与跨考次汇总；辅助标签仅用于检索，不计入得分。模型建议必须人工确认后才生效。
                </CardDescription>
              </div>
              <select
                aria-label="选择试卷版本"
                value={selectedPaperId != null ? String(selectedPaperId) : ''}
                onChange={(e) => setSelectedPaperId(e.target.value ? Number(e.target.value) : null)}
                className="rounded-md border border-slate-200 bg-white pl-2.5 py-1.5 text-xs"
              >
                {paperOptions.map((ex) => (
                  <option key={ex.col_key} value={String(ex.paper_version_id)}>
                    {ex.exam_label}（{ex.exam_date ?? '日期未录'}）
                  </option>
                ))}
              </select>
            </div>
          </CardHeader>
          <CardContent>
            {loadingPaperLinks ? (
              <div className="text-xs text-slate-500">正在加载本卷题目…</div>
            ) : paperLinks ? (
              <div className="space-y-3">
                <div className="flex items-center gap-2 text-xs text-slate-600">
                  <Badge variant={paperLinks.annotation_complete ? 'outline' : 'secondary'}>
                    {paperLinks.annotation_complete ? '本卷主考点标注完整' : '本卷主考点尚未标完'}
                  </Badge>
                  <span>
                    已确认主考点 {String(paperLinks.confirmed_primary_count)} /{' '}
                    {String(paperLinks.non_excluded_item_count)} 题
                  </span>
                </div>
                <div className="overflow-x-auto rounded-md border border-slate-200">
                  <Table>
                    <TableHeader>
                      <TableRow>
                        <TableHead className="whitespace-nowrap">题号 / 原列</TableHead>
                        <TableHead className="whitespace-nowrap">D3 原文本 / 建议</TableHead>
                        <TableHead className="whitespace-nowrap">主考点（计分唯一）</TableHead>
                        <TableHead className="whitespace-nowrap">考查方式 / 难度说明</TableHead>
                        <TableHead className="whitespace-nowrap">操作</TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {paperLinks.items.map((it) => {
                        const draft = itemDrafts[it.scoring_item_id] ?? {
                          primary_kp_id: '',
                          secondary_kp_ids: [],
                          cognitive_action: '',
                          difficulty_evidence: '',
                        }
                        return (
                          <TableRow key={it.scoring_item_id}>
                            <TableCell className="text-xs font-medium">
                              <div>
                                {it.question_no
                                  ? `第 ${it.question_no}${it.sub_no ? `(${it.sub_no})` : ''} 题`
                                  : it.source_label}
                              </div>
                              <div className="text-[11px] font-normal text-slate-500">
                                {it.question_type ?? '未标题型'} · 满分{' '}
                                {it.max_points != null ? String(it.max_points) : '未知'}
                              </div>
                            </TableCell>
                            <TableCell className="text-xs">
                              <div>{it.d3_primary_kp ?? '—'}</div>
                              {it.suggested_primaries.length > 0 ? (
                                <div className="mt-0.5 text-[11px] text-amber-700">
                                  待确认建议：
                                  {it.suggested_primaries.map((s) => s.canonical_name).join('、')}
                                </div>
                              ) : null}
                            </TableCell>
                            <TableCell className="text-xs">
                              <select
                                aria-label={`主考点 ${it.source_label}`}
                                value={draft.primary_kp_id}
                                onChange={(e) =>
                                  setItemDrafts((prev) => ({
                                    ...prev,
                                    [it.scoring_item_id]: {
                                      ...draft,
                                      primary_kp_id: e.target.value,
                                    },
                                  }))
                                }
                                className="w-44 rounded border border-slate-200 bg-white pl-2 py-1 text-xs"
                              >
                                <option value="">未确认主考点</option>
                                {activeCatalog.map((k) => (
                                  <option key={k.id} value={String(k.id)}>
                                    {k.kp_code} · {k.canonical_name}
                                    {k.domain ? `（${k.domain}）` : ''}
                                  </option>
                                ))}
                              </select>
                            </TableCell>
                            <TableCell className="space-y-1 text-xs">
                              <input
                                type="text"
                                value={draft.cognitive_action}
                                onChange={(e) =>
                                  setItemDrafts((prev) => ({
                                    ...prev,
                                    [it.scoring_item_id]: {
                                      ...draft,
                                      cognitive_action: e.target.value,
                                    },
                                  }))
                                }
                                placeholder="考查方式（如：综合计算）"
                                className="w-40 rounded border border-slate-200 px-2 py-1 text-xs"
                              />
                              <input
                                type="text"
                                value={draft.difficulty_evidence}
                                onChange={(e) =>
                                  setItemDrafts((prev) => ({
                                    ...prev,
                                    [it.scoring_item_id]: {
                                      ...draft,
                                      difficulty_evidence: e.target.value,
                                    },
                                  }))
                                }
                                placeholder="难度说明（如：压轴/中档）"
                                className="w-40 rounded border border-slate-200 px-2 py-1 text-xs"
                              />
                            </TableCell>
                            <TableCell className="text-xs">
                              <Button
                                size="sm"
                                variant="outline"
                                disabled={confirmBusy}
                                onClick={() => handleConfirmItemLink(it.scoring_item_id)}
                              >
                                确认保存
                              </Button>
                            </TableCell>
                          </TableRow>
                        )
                      })}
                    </TableBody>
                  </Table>
                </div>
              </div>
            ) : (
              <div className="text-xs text-slate-500">当前学年尚无可确认的试卷版本。</div>
            )}
          </CardContent>
        </Card>
      ) : null}
    </div>
  )
}
