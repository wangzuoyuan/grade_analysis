'use client'

/**
 * P1-B4 纵向切片——诊断卡（三处同源）。
 *
 * 同一数据源 = B1/B2 诊断 HTTP 端点（契约 docs/diagnosis-roadmap/p1-contracts.md
 * §2/§3/§6）：前端绝不自行复算任何指标或类型，只做契约 JSON 形状的展示与聚合。
 *
 * - `DiagnosisCard`：学生页新卡（事实徽章 + 事实句证据 + 六类指标摘要）。
 *   A5 / #7：B2 的唯一判定输出是可并列的事实列表 `facts`（位置、变化、跨度、
 *   相对弱科、作业），逐条并列展示；不再强制唯一主类型，也不再把多条事实
 *   升级成「综合风险型」。`main_type/secondary_tags/evidence` 仅为旧客户端的
 *   兼容投影，本卡不再渲染（状态说明行除外）。
 * - `HomeroomDiagnosisOverviewCard`：班主任首页事实分布卡（班级事实分布
 *   top + 优先关注，优先关注直接读行动摘要的 `priority_persons`，排序由后端
 *   给出、前端不复算）；分布行可下钻到学生名单并链接其事实版报告页（A5），
 *   姓名取自本班名册端点、拿不到时如实兜底。
 *
 * 缺失纪律（契约 §0.3）：任何指标缺输入显示「—」并带 missing_reason
 * （机器码经 lib/diagnosis-labels 统一转中文展示）；
 * classification_status=insufficient_data 时如实显示「数据不足，不强行归类」；
 * 数据缺失态（端点未部署/请求失败）如实展示，绝不伪造空类型分布。
 */

import { useEffect, useMemo, useRef, useState } from 'react'
import Link from 'next/link'
import {
  Activity,
  BookOpenCheck,
  ChevronDown,
  ClipboardCheck,
  Gauge,
  HeartHandshake,
  Info,
  Scale,
  Stethoscope,
  TrendingUp,
} from 'lucide-react'

import {
  fetchClasses,
  fetchSharedConfig,
  fetchStudents,
  type PersonId,
  type StudentsQuery,
  type WorkspaceMode,
} from '@/lib/api-v1'
import { diagnosisMissingReasonLabel } from '@/lib/diagnosis-labels'
import {
  diagnosisEvidenceCountText,
  diagnosisFactLabel,
  diagnosisFactNeedsAttention,
  diagnosisFactSourceNote,
  diagnosisFactTone,
  diagnosisThresholdRows,
  type DiagnosisFact,
} from '@/lib/diagnosis-facts'
import { useWorkspace } from '@/lib/workspace'
import { CardFoldToggle, useCardFold } from '@/components/dashboard/card-fold'
import { Badge } from '@/components/ui/badge'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Skeleton } from '@/components/ui/skeleton'
import { cn } from '@/lib/utils'
import { useSharedActionSummary } from '@/app/homeroom/action-summary'

/* ------------------------------------------------------------------ */
/* 契约形状 mock 类型（docs/diagnosis-roadmap/p1-contracts.md §2/§3）  */
/* ------------------------------------------------------------------ */

/** GET /{域}/diagnosis/features 的单生六类指标（§2 JSON 形状）。 */
export interface DiagnosisFeatures {
  person_id: number
  calc_version: string
  indicators: {
    current_level: {
      exam_name: string | null
      as_of: string | null
      main3: {
        rank: number | null
        percentile: number | null
        basis: string | null
        missing_reason: string | null
      } | null
      subjects: Array<{ subject: string; percentile: number | null; grade_score: number | null }>
      bands: { high_score: boolean; critical: boolean; weak: boolean }
    }
    trend: {
      last_change: { from: string; to: string; rank_change: number } | null
      direction_recent: string
      streak: { kind: string | null; count: number }
      long_term: string
      valid_exam_count: number
    }
    stability: {
      window_n: number
      statistic: string
      value: number | null
      label: string
      min_points: number
    }
    imbalance: {
      subjects: Array<{ subject: string; diff_pct_point: number | null; consecutive_exams: number | null }>
      severe: string[]
    }
    homework_behavior: {
      missing_7d: number | null
      missing_30d: number | null
      current_streak_days: number | null
      trend: string
      forgot_30d: number | null
      negative_notes_30d: number | null
      missing_by_subject: Record<string, number>
    }
    teacher_attention: {
      last_contact: { kind: string | null; days_ago: number | null } | null
      open_follow_ups: number | null
      done_follow_ups_30d: number | null
    }
  }
  data_quality: { valid_exam_count: number; notes: string[] }
}

/** GET /{域}/diagnosis/types 的类型判定（§3 JSON 形状；A5 / #7：facts 为唯一判定输出）。 */
export interface DiagnosisTypes {
  person_id: number
  calc_version: string
  /** 事实规则版本（与 calc_version 分开：口径形状不变，规则变则版本变） */
  rules_version: string
  /** 唯一判定输出：可并列的可查证事实（位置/变化/跨度/相对弱科/作业）。 */
  facts: DiagnosisFact[]
  /** 历史类型名（旧筛选兼容口径，含综合风险型；只作筛选，不作标签）。 */
  legacy_types: string[]
  /** 兼容投影：事实对应的历史类型名（综合风险型不再出现、派生重复类型不重复）。 */
  main_type: string | null
  secondary_tags: string[]
  evidence: Array<{ type: string; basis: string }>
  classification_status: 'classified' | 'insufficient_data' | 'not_computable'
  /** 当前生效的规则阈值快照（随判定输出，供查证） */
  thresholds: Record<string, unknown>
  /** 有效证据数（有效点、相邻有效比较、隔着缺考的比较等） */
  evidence_counts: Record<string, unknown>
}

/* ------------------------------------------------------------------ */
/* 契约形状 fixture（驱动渲染逻辑；端点上线前后同一套代码路径）         */
/* ------------------------------------------------------------------ */

export const DIAGNOSIS_FEATURES_FIXTURE: DiagnosisFeatures = {
  person_id: 9,
  calc_version: 'p1-v1',
  indicators: {
    current_level: {
      exam_name: '2025期中',
      as_of: '2025-11-06',
      main3: { rank: 123, percentile: 0.21, basis: 'school', missing_reason: null },
      subjects: [{ subject: '语文', percentile: 0.34, grade_score: null }],
      bands: { high_score: false, critical: false, weak: false },
    },
    trend: {
      last_change: { from: '2025期初', to: '2025期中', rank_change: -12 },
      direction_recent: '进步',
      streak: { kind: '进步', count: 2 },
      long_term: '上升',
      valid_exam_count: 5,
    },
    stability: { window_n: 5, statistic: 'range', value: 0.18, label: '中等波动', min_points: 3 },
    imbalance: {
      subjects: [{ subject: '英语', diff_pct_point: -22.0, consecutive_exams: 3 }],
      severe: ['英语'],
    },
    homework_behavior: {
      missing_7d: 2,
      missing_30d: 5,
      current_streak_days: 3,
      trend: '恶化',
      forgot_30d: 1,
      negative_notes_30d: 0,
      missing_by_subject: { 数学: 3 },
    },
    teacher_attention: {
      last_contact: { kind: '谈话', days_ago: 12 },
      open_follow_ups: 1,
      done_follow_ups_30d: 2,
    },
  },
  data_quality: { valid_exam_count: 5, notes: [] },
}

export const DIAGNOSIS_TYPES_FIXTURE: DiagnosisTypes = {
  person_id: 9,
  calc_version: 'p1-v1',
  rules_version: 'facts-v1',
  facts: [
    {
      code: 'sustained_progress',
      kind: 'change',
      label: '持续进步',
      detail: '连续 2 场相邻考试主三门名次进步（135→123→110，每次进步 ≥50 名）',
      direction: '进步',
      metric: 'total:主三门',
      event: '2025期中',
      window: 'recent_5_points',
      source: 'score_fact',
      rules_version: 'facts-v1',
      evidence: { ranks: [135, 123, 110], consecutive_streak: 2 },
      thresholds: { streak_rank_change: 50, direction_rank_change: 80 },
      legacy_types: ['持续进步型'],
      key: 'a1b2c3d4e5f60701',
    },
    {
      code: 'relative_weakness',
      kind: 'relative',
      label: '相对偏弱',
      detail: '英语 相对主三门弱 22 个百分点，最近连续 3 场',
      direction: null,
      metric: 'subject:英语|total:主三门',
      event: '2025期中',
      window: 'consecutive_exams',
      source: 'score_fact',
      rules_version: 'facts-v1',
      evidence: { subject: '英语', diff_pct_point: 22, consecutive_exams: 3 },
      // 阈值与证据同为百分点口径（与后端一致）
      thresholds: { diff_pct_point: 20, min_consecutive: 2 },
      legacy_types: ['明显偏科型'],
      key: 'a1b2c3d4e5f60702',
    },
    {
      code: 'homework_missing_30d',
      kind: 'homework',
      label: '作业缺交',
      detail: '近 30 天缺交 5 次',
      direction: null,
      metric: 'homework:missing',
      event: null,
      window: '30d',
      source: 'homework_fact',
      rules_version: 'facts-v1',
      evidence: { missing_30d: 5 },
      thresholds: { missing_30d: 3, window_days: 30 },
      legacy_types: ['作业风险型'],
      key: 'a1b2c3d4e5f60703',
    },
  ],
  legacy_types: ['持续进步型', '明显偏科型', '作业风险型'],
  main_type: '持续进步型',
  secondary_tags: ['明显偏科型', '作业风险型'],
  evidence: [
    { type: '持续进步型', basis: '连续 2 场相邻考试主三门名次进步（135→123→110，每次进步 ≥50 名）' },
    { type: '明显偏科型', basis: '英语 相对主三门弱 22 个百分点，最近连续 3 场' },
    { type: '作业风险型', basis: '近 30 天缺交 5 次' },
  ],
  classification_status: 'classified',
  thresholds: {
    trend_direction_rank_change: 80,
    trend_streak_rank_change: 50,
    trend_direction_recent_n: 3,
    evidence_window_n: 5,
    stability_window_n: 5,
    stability_min_points: 3,
    stability_stable_max_range: 0.1,
    stability_high_volatile_above: 0.25,
    volatility_min_reversals: 1,
    volatility_min_swing_pct: 0.05,
    imbalance_min_consecutive: 2,
    homework_risk_30d: 3,
    homework_risk_streak_days: 2,
    band: { high_score_max: 120, critical_min: 431, critical_max: 480, weak_min: 481 },
  },
  evidence_counts: {
    valid_exam_count: 5,
    trend_valid_points: 5,
    trend_comparison_count: 4,
    trend_gap_comparisons: 0,
    consecutive_streak: { kind: '进步', count: 2 },
    stability_valid_points: 5,
    stability_reversal_count: 1,
  },
}

/** 单场数据：只显示本场位置（临界段），不判稳定/严重偏科；有效考试不足 2 场。 */
export const DIAGNOSIS_INSUFFICIENT_TYPES_FIXTURE: DiagnosisTypes = {
  person_id: 10,
  calc_version: 'p1-v1',
  rules_version: 'facts-v1',
  facts: [
    {
      code: 'position_critical',
      kind: 'position',
      label: '临界段',
      detail: '最近一场（2025期中）主三门年级名次第 450 名，位于临界段（第 431–480 名）',
      direction: null,
      metric: 'total:主三门',
      event: '2025期中',
      window: 'latest_exam',
      source: 'score_fact',
      rules_version: 'facts-v1',
      evidence: { rank: 450, exam_name: '2025期中' },
      thresholds: { band: { high_score_max: 120, critical_min: 431, critical_max: 480, weak_min: 481 } },
      legacy_types: [],
      key: 'b1b2c3d4e5f60701',
    },
  ],
  legacy_types: [],
  main_type: null,
  secondary_tags: [],
  evidence: [
    {
      type: '数据不足',
      basis: '有效考试 1 场（不足 2 场），趋势/稳定性/相对弱科不判；有本场名次时只显示本场位置',
    },
  ],
  classification_status: 'insufficient_data',
  thresholds: {},
  evidence_counts: { valid_exam_count: 1 },
}

/* ------------------------------------------------------------------ */
/* 纯渲染辅助（fixture 驱动；不触网、无副作用）                         */
/* ------------------------------------------------------------------ */

export const DIAGNOSIS_CALC_VERSION = 'p1-v1'

/** 状态说明行在兼容投影 evidence 里的类型名（数据不足 / 类型不可计算）。 */
const STATUS_NOTE_TYPES = new Set(['数据不足', '类型不可计算'])

const DASH = '—'

function formatPercent(v: number | null | undefined): string {
  if (v == null) return DASH
  return `${(Math.round(v * 1000) / 10).toFixed(1)}%`
}

function formatSigned(v: number | null | undefined): string {
  if (v == null) return DASH
  return v > 0 ? `+${v}` : String(v)
}

/** 状态说明行（数据不足 / 类型不可计算）：由后端 evidence 提供，本卡只挑出渲染。 */
export function diagnosisStatusNotes(types: DiagnosisTypes | null): Array<{ type: string; basis: string }> {
  return (types?.evidence ?? []).filter((item) => STATUS_NOTE_TYPES.has(item.type))
}

export interface DiagnosisIndicatorRow {
  key: 'current_level' | 'trend' | 'stability' | 'imbalance' | 'homework_behavior' | 'teacher_attention'
  label: string
  value: string
  /** 契约 §0.3：缺输入=缺失态，如实带原因显示。 */
  missing: boolean
}

/** 六类指标摘要行：纯函数，输入=B1 features 契约形状。 */
export function diagnosisIndicatorRows(features: DiagnosisFeatures | null): DiagnosisIndicatorRow[] {
  const ind = features?.indicators ?? null
  if (ind == null) {
    return (
      [
        ['current_level', '当前水平'],
        ['trend', '趋势'],
        ['stability', '稳定性'],
        ['imbalance', '偏科'],
        ['homework_behavior', '作业行为'],
        ['teacher_attention', '教师关注'],
      ] as Array<[DiagnosisIndicatorRow['key'], string]>
    ).map(([key, label]) => ({ key, label, value: DASH, missing: true }))
  }
  const main3 = ind.current_level?.main3 ?? null
  const currentLevel = main3
    ? [
        main3.rank != null ? `年级第 ${main3.rank} 名` : null,
        main3.percentile != null ? `百分位 ${formatPercent(main3.percentile)}` : null,
        // 机器码（如 no_main3_row）转中文短句，未知码带原始码兜底
        diagnosisMissingReasonLabel(main3.missing_reason),
      ]
        .filter(Boolean)
        .join(' · ') || DASH
    : ind.current_level?.main3 === null
      ? (ind.current_level?.exam_name ?? DASH)
      : DASH
  const currentMissing = !main3 || (main3.rank == null && main3.percentile == null)
  const trend = ind.trend
  const trendValue = trend
    ? [
        trend.direction_recent,
        trend.streak?.kind ? `连续${trend.streak.kind} ${trend.streak.count} 次` : null,
        trend.last_change?.rank_change != null
          ? `上场${formatSigned(trend.last_change.rank_change)} 名`
          : null,
      ]
        .filter(Boolean)
        .join(' · ')
    : DASH
  const stability = ind.stability
  const stabilityValue = stability
    ? `${stability.label}${
        stability.value != null ? `（极差 ${formatPercent(stability.value)}）` : ''
      }`
    : DASH
  const imbalance = ind.imbalance
  const imbalanceValue =
    imbalance && (imbalance.severe?.length || imbalance.subjects?.length)
      ? (imbalance.severe?.length
          ? imbalance.severe.join('、')
          : imbalance.subjects
              .map((s) => `${s.subject}（${formatSigned(s.diff_pct_point)} 个百分点）`)
              .join('、'))
      : '无'
  const hw = ind.homework_behavior
  const hwValue = hw
    ? [
        hw.missing_30d != null ? `近 30 天缺交 ${hw.missing_30d} 次` : null,
        hw.current_streak_days != null ? `连缺 ${hw.current_streak_days} 天` : null,
        hw.trend && hw.trend !== '无数据' ? hw.trend : null,
      ]
        .filter(Boolean)
        .join(' · ') || '无作业记录'
    : DASH
  const attention = ind.teacher_attention
  const attentionValue = attention
    ? [
        attention.last_contact?.kind
          ? `${attention.last_contact.kind}${attention.last_contact.days_ago != null ? `（${attention.last_contact.days_ago} 天前）` : ''}`
          : null,
        attention.open_follow_ups != null && attention.open_follow_ups > 0
          ? `待跟进 ${attention.open_follow_ups} 项`
          : null,
      ]
        .filter(Boolean)
        .join(' · ') || '暂无记录'
    : DASH
  return [
    { key: 'current_level', label: '当前水平', value: currentLevel, missing: currentMissing },
    {
      key: 'trend',
      label: '趋势',
      value: trendValue,
      missing: !trend || trend.direction_recent === '数据不足',
    },
    {
      key: 'stability',
      label: '稳定性',
      value: stabilityValue,
      missing: !stability || stability.label === '数据不足',
    },
    { key: 'imbalance', label: '偏科', value: imbalanceValue, missing: false },
    { key: 'homework_behavior', label: '作业行为', value: hwValue, missing: hw == null },
    { key: 'teacher_attention', label: '教师关注', value: attentionValue, missing: attention == null },
  ]
}

/** 数据不足桶（趋势/稳定性不可判的学生 + 单人请求失败占位）。 */
export const INSUFFICIENT_BUCKET_KEY = '__insufficient__'
/** 未触发任何诊断规则的学生（有效数据充分但无事实命中）。 */
const NO_FACT_BUCKET_KEY = '__no_fact__'

/** 事实分布桶键：同类别同文案的事实归一桶（两科相对偏弱只算「相对偏弱」一桶）。 */
function diagnosisFactBucketKey(fact: Pick<DiagnosisFact, 'kind' | 'label'>): string {
  return `${fact.kind}:${fact.label}`
}

export interface DiagnosisFactDistributionEntry {
  /** 事实桶键（kind:label）；数据不足 / 无事实命中用英文哨兵键，避免与事实文案冲突。 */
  key: string
  label: string
  count: number
  /** 需留意的事实（下降/作业/薄弱/临界/偏弱/波动）用暖色，其余冷色。 */
  attention: boolean
}

/** 一名学生的分布桶键集合（同一桶内多条事实只算 1 人；数据不足/无事实单列）。 */
function diagnosisBucketKeys(item: DiagnosisTypes | null): string[] {
  if (item == null) return [INSUFFICIENT_BUCKET_KEY] // 请求失败占位
  const keys = new Set<string>()
  // 数据不足（有效考试 < 2 场）：趋势/稳定性不可判，单列一行；本场位置、
  // 作业等已有的事实仍计入对应行（事实可并列）
  if (item.classification_status === 'insufficient_data') keys.add(INSUFFICIENT_BUCKET_KEY)
  for (const fact of item.facts ?? []) keys.add(diagnosisFactBucketKey(fact))
  return keys.size > 0 ? [...keys] : [NO_FACT_BUCKET_KEY]
}

/**
 * 班级事实分布：每生按其事实计入各桶（事实可并列——同一学生可出现在多行，
 * 各行人数不可相加）；数据不足、未触发任何规则的学生各单列一行。
 */
export function aggregateFactDistribution(
  typesList: ReadonlyArray<DiagnosisTypes | null>,
): DiagnosisFactDistributionEntry[] {
  const byKey = new Map<string, DiagnosisFactDistributionEntry>()
  for (const item of typesList) {
    for (const key of diagnosisBucketKeys(item)) {
      const existing = byKey.get(key)
      if (existing) {
        existing.count += 1
        continue
      }
      const fact = (item?.facts ?? []).find((candidate) => diagnosisFactBucketKey(candidate) === key)
      byKey.set(key, {
        key,
        label:
          key === INSUFFICIENT_BUCKET_KEY
            ? '数据不足'
            : key === NO_FACT_BUCKET_KEY
              ? '未触发任何诊断规则'
              : (fact?.label ?? key),
        count: 1,
        attention: fact ? diagnosisFactNeedsAttention(fact) : false,
      })
    }
  }
  // 事实行：人数降序 → 需留意的排前 → 文案序；数据不足 / 无事实两行固定置后
  return [...byKey.values()].sort((a, b) => {
    const tail = (key: string) => (key === INSUFFICIENT_BUCKET_KEY ? 2 : key === NO_FACT_BUCKET_KEY ? 1 : 0)
    return (
      tail(a.key) - tail(b.key) ||
      b.count - a.count ||
      Number(b.attention) - Number(a.attention) ||
      a.label.localeCompare(b.label, 'zh-CN')
    )
  })
}

/**
 * A5 分布下钻：按与 aggregateFactDistribution 相同的分桶键，返回每个桶的
 * 学生 person_id 列表。memberIds 与 typesList 按加载顺序一一对应（单人
 * 请求失败记 null 也保留占位，故数据不足桶可列出失败学生，与计数口径一致）。
 */
export function groupPersonIdsByBucket(
  memberIds: ReadonlyArray<PersonId>,
  typesList: ReadonlyArray<DiagnosisTypes | null>,
): Map<string, number[]> {
  const groups = new Map<string, number[]>()
  const n = Math.min(memberIds.length, typesList.length)
  for (let i = 0; i < n; i += 1) {
    const pid = Number(memberIds[i])
    if (!Number.isFinite(pid)) continue
    for (const key of diagnosisBucketKeys(typesList[i] ?? null)) {
      const bucket = groups.get(key)
      if (bucket) bucket.push(pid)
      else groups.set(key, [pid])
    }
  }
  return groups
}

/**
 * 名册 person_id → 姓名展示：名册缺失/无姓名时兜底「学生 {person_id}」，
 * 绝不编造姓名。
 */
export function rosterStudentName(
  names: ReadonlyMap<number, string> | null | undefined,
  personId: number,
): string {
  return names?.get(personId) ?? `学生 ${personId}`
}

/* ------------------------------------------------------------------ */
/* 同源取数：B1/B2 契约端点（与 AI 工具 get_diagnosis_summary 同一来源） */
/* ------------------------------------------------------------------ */

export type DiagnosisScopeQuery = { academic_year_id?: number }

function diagnosisQueryString(personId: number, q: DiagnosisScopeQuery): string {
  const params = new URLSearchParams()
  params.set('person_id', String(personId))
  if (typeof q.academic_year_id === 'number') params.set('academic_year_id', String(q.academic_year_id))
  return params.toString()
}

/** GET /api/v1/{域}/diagnosis/features（B1 特征层，单生）。 */
export async function fetchDiagnosisFeatures(
  mode: WorkspaceMode,
  personId: number,
  q: DiagnosisScopeQuery = {},
): Promise<DiagnosisFeatures> {
  const res = await fetch(`/api/v1/${mode}/diagnosis/features?${diagnosisQueryString(personId, q)}`, {
    headers: { Accept: 'application/json' },
  })
  const body = (await res.json().catch(() => null)) as Record<string, unknown> | null
  if (!res.ok) {
    throw new Error(
      typeof body?.detail === 'string' ? body.detail : `诊断特征请求失败（HTTP ${res.status}）`,
    )
  }
  return body as unknown as DiagnosisFeatures
}

/** GET /api/v1/{域}/diagnosis/types（B2 类型引擎，单生）。 */
export async function fetchDiagnosisTypes(
  mode: WorkspaceMode,
  personId: number,
  q: DiagnosisScopeQuery = {},
): Promise<DiagnosisTypes> {
  const res = await fetch(`/api/v1/${mode}/diagnosis/types?${diagnosisQueryString(personId, q)}`, {
    headers: { Accept: 'application/json' },
  })
  const body = (await res.json().catch(() => null)) as Record<string, unknown> | null
  if (!res.ok) {
    throw new Error(
      typeof body?.detail === 'string' ? body.detail : `诊断类型请求失败（HTTP ${res.status}）`,
    )
  }
  return body as unknown as DiagnosisTypes
}

/* ------------------------------------------------------------------ */
/* 学生页诊断卡                                                        */
/* ------------------------------------------------------------------ */

const INDICATOR_ICONS = {
  current_level: BookOpenCheck,
  trend: TrendingUp,
  stability: Gauge,
  imbalance: Scale,
  homework_behavior: ClipboardCheck,
  teacher_attention: HeartHandshake,
} as const

function DiagnosisCardSkeleton() {
  return (
    <Card>
      <CardHeader>
        <Skeleton className="h-5 w-40" />
        <Skeleton className="h-3 w-64" />
      </CardHeader>
      <CardContent className="space-y-3">
        <Skeleton className="h-8 w-56" />
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {Array.from({ length: 6 }).map((_, i) => (
            <Skeleton key={i} className="h-16 w-full" />
          ))}
        </div>
      </CardContent>
    </Card>
  )
}

export function DiagnosisCard({
  mode,
  personId,
  academicYearId,
}: {
  mode: WorkspaceMode
  personId: number
  /** 可选；缺省由后端按当前学年解析。 */
  academicYearId?: number
}) {
  const [features, setFeatures] = useState<DiagnosisFeatures | null>(null)
  const [types, setTypes] = useState<DiagnosisTypes | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const reqRef = useRef(0)

  useEffect(() => {
    const req = ++reqRef.current
    setLoading(true)
    setError(null)
    setFeatures(null)
    setTypes(null)
    const q: DiagnosisScopeQuery = {}
    if (typeof academicYearId === 'number') q.academic_year_id = academicYearId
    Promise.all([
      fetchDiagnosisFeatures(mode, personId, q),
      fetchDiagnosisTypes(mode, personId, q),
    ])
      .then(([f, t]) => {
        if (req !== reqRef.current) return
        setFeatures(f)
        setTypes(t)
        setLoading(false)
      })
      .catch((reason: unknown) => {
        if (req !== reqRef.current) return
        setError(reason instanceof Error ? reason.message : '诊断数据加载失败')
        setLoading(false)
      })
    return () => {
      reqRef.current += 1
    }
  }, [mode, personId, academicYearId])

  const rows = useMemo(() => diagnosisIndicatorRows(features), [features])

  if (loading) return <DiagnosisCardSkeleton />

  if (error || !types) {
    // 数据缺失态如实显示：端点未部署/无数据不伪造任何类型或指标
    return (
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-base">
            <Stethoscope className="h-4 w-4 text-brand-600" />
            学情诊断
          </CardTitle>
          <CardDescription>与 AI 助手同一数据源</CardDescription>
        </CardHeader>
        <CardContent>
          <div className="flex flex-col items-start gap-2 rounded-lg border border-dashed border-slate-200 bg-slate-50 px-4 py-6 text-sm text-slate-500">
            <span className="inline-flex items-center gap-1.5 text-slate-600">
              <Info className="h-4 w-4" />
              诊断数据暂不可用（数据缺失）
            </span>
            {error && <span className="text-xs text-slate-400">{error}</span>}
            <span className="text-xs text-slate-400">
              诊断端点（/diagnosis/features、/diagnosis/types）尚未部署或该生暂无有效数据。
            </span>
          </div>
        </CardContent>
      </Card>
    )
  }

  const insufficient = types.classification_status === 'insufficient_data'
  // 教学域无总分口径：总分依赖的事实不可计算（作业事实可单独成立）
  const notComputable = types.classification_status === 'not_computable'
  const validExamCount = features?.data_quality?.valid_exam_count ?? null
  // A5 / #7：事实可并列，逐条展示；不再压缩成唯一主类型 + 次标签
  const facts = types.facts ?? []
  const statusNotes = diagnosisStatusNotes(types)
  const thresholdRows = diagnosisThresholdRows(types.thresholds)
  const evidenceCountText = diagnosisEvidenceCountText(types.evidence_counts)

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex flex-wrap items-center gap-2 text-base">
          <Stethoscope className="h-4 w-4 text-brand-600" />
          学情诊断
          {insufficient ? <Badge variant="secondary">数据不足，不强行归类</Badge> : null}
          {notComputable ? <Badge variant="secondary">类型不可计算（教学域无总分口径）</Badge> : null}
          {facts.length === 0 && !insufficient && !notComputable ? (
            <Badge variant="secondary">未触发任何诊断规则</Badge>
          ) : null}
          {facts.map((fact) => (
            <Badge key={fact.key} variant={diagnosisFactTone(fact)}>
              {diagnosisFactLabel(fact)}
            </Badge>
          ))}
        </CardTitle>
        <CardDescription
          title={
            types.rules_version ? `规则版本 ${types.rules_version} · 口径版本 ${types.calc_version}` : undefined
          }
        >
          与诊断版学生报告、AI 助手同一数据源
          {validExamCount != null ? ` · 有效考试 ${validExamCount} 场` : ''}
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        {/* 事实（每条引用具体 B1 字段值，可并列；title 带来源/窗口/规则版本可查证） */}
        {facts.length > 0 ? (
          <ul className="space-y-1.5">
            {facts.map((fact) => (
              <li
                key={fact.key}
                className="flex flex-wrap items-baseline gap-x-2 rounded-lg bg-slate-50 px-3 py-2 text-xs"
                title={diagnosisFactSourceNote(fact)}
              >
                <Badge variant={diagnosisFactTone(fact)} className="text-[10px]">
                  {diagnosisFactLabel(fact)}
                </Badge>
                <span className="text-slate-600">{fact.detail}</span>
              </li>
            ))}
          </ul>
        ) : (
          <div className="rounded-lg border border-dashed border-slate-200 bg-slate-50 px-3 py-3 text-xs text-slate-400">
            {insufficient
              ? '有效考试不足 2 场（或关键指标缺失），不做趋势判定；下方指标缺输入处显示「—」。'
              : '暂无可引用的判定事实。'}
          </div>
        )}

        {/* 状态说明（数据不足 / 类型不可计算）：由后端给出，如实显示 */}
        {statusNotes.map((note) => (
          <p key={`${note.type}-${note.basis}`} className="text-xs text-slate-500">
            <span className="mr-1.5 font-medium text-slate-600">{note.type}</span>
            {note.basis}
          </p>
        ))}

        {/* 六类指标摘要（缺输入=「—」+原因，绝不转 0、不残留上次值） */}
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {rows.map((row) => {
            const Icon = INDICATOR_ICONS[row.key]
            return (
              <div key={row.key} className="rounded-lg border border-slate-100 px-3 py-2.5">
                <div className="flex items-center gap-1.5 text-xs font-medium text-slate-500">
                  <Icon className="h-3.5 w-3.5" />
                  {row.key === 'imbalance' ? (
                    // A6 偏科口径短句：title 提示（虚线下划线示意可悬停）
                    <span
                      className="cursor-help border-b border-dotted border-slate-300"
                      title="＝该科年级百分位 − 本人总分年级百分位（同场比较，单位百分点）"
                    >
                      {row.label}
                    </span>
                  ) : (
                    row.label
                  )}
                </div>
                <div
                  className={cn(
                    'mt-1 text-sm',
                    row.missing ? 'text-slate-400' : 'font-medium text-slate-800',
                  )}
                  title={row.value}
                >
                  {row.value}
                </div>
              </div>
            )
          })}
        </div>
        <p className="text-[11px] text-slate-400">
          百分位=年级相对位置（数值越小名次越靠前）；名次变化负值=名次提升；缺考/缺科不折算、不计入分母。
        </p>

        {/* 规则版本与阈值（A5 / #7：暴露规则版本、阈值与证据；折叠收纳，不占正文 */}
        <details className="rounded-lg border border-slate-100 px-3 py-2">
          <summary className="cursor-pointer text-xs text-slate-500">规则版本与阈值</summary>
          <div className="mt-2 space-y-1 text-xs leading-5 text-slate-500">
            <p>
              规则版本 {types.rules_version || DASH} · 口径版本 {types.calc_version || DASH}
              {evidenceCountText ? ` · 证据：${evidenceCountText}` : ''}
            </p>
            {thresholdRows.length > 0 ? (
              <p>{thresholdRows.map((row) => `${row.label} ${row.value}`).join('；')}</p>
            ) : (
              <p>当前生效阈值未随判定输出。</p>
            )}
            <p>
              极差只描述跨度：判「波动」须出现方向反转；相对弱科须同科连续多场可比；缺考/未导入的考试不构成连续场次。
            </p>
          </div>
        </details>
      </CardContent>
    </Card>
  )
}

/* ------------------------------------------------------------------ */
/* 班主任首页事实分布卡                                                */
/* ------------------------------------------------------------------ */

/** A5 下钻/优先关注共用的学生事实版报告页链接（班主任域，带 /report 后缀）。 */
function homeroomStudentReportHref(personId: number): string {
  return `/homeroom/students/${personId}/report`
}

function OverviewCardSkeleton() {
  return (
    <Card>
      <CardHeader>
        <Skeleton className="h-5 w-48" />
        <Skeleton className="h-3 w-72" />
      </CardHeader>
      <CardContent className="space-y-3">
        {Array.from({ length: 3 }).map((_, i) => (
          <Skeleton key={i} className="h-8 w-full" />
        ))}
      </CardContent>
    </Card>
  )
}

export function HomeroomDiagnosisOverviewCard() {
  const { mode, filter, scope, generation } = useWorkspace()
  const { summary, loading } = useSharedActionSummary()
  // A5 下钻：本班名册 person_id→姓名（拉一次并缓存；失败置空映射走编号兜底）
  const [rosterNames, setRosterNames] = useState<Map<number, string> | null>(null)
  const [rosterFailed, setRosterFailed] = useState(false)
  const rosterReqRef = useRef(0)
  // 展开态：已展开的事实桶键集合（数据不足/无事实桶用哨兵键）
  const [expandedBuckets, setExpandedBuckets] = useState<Set<string>>(() => new Set())
  // 卡片级折叠（本地记忆）：分布卡整体可收起，长页面自行取舍
  const { folded: overviewFolded, toggle: toggleOverviewFold } = useCardFold(
    'homeroom:diagnosis-overview',
  )

  useEffect(() => {
    if (mode !== 'homeroom') return
    const req = ++rosterReqRef.current
    setRosterNames(null)
    setRosterFailed(false)
    const rosterQ: StudentsQuery = {}
    if (typeof filter.academic_year_id === 'number') rosterQ.academic_year_id = filter.academic_year_id

    async function loadRoster() {
      // 名册解析与 HomeroomProfileView 一致：缺省学年经 shared/config 解析，
      // homeroom students 端点要求显式 class_id（学年/行政班均由后端解析越界）。
      let academicYearId = rosterQ.academic_year_id
      if (academicYearId === undefined) {
        const config = await fetchSharedConfig()
        academicYearId = config.current_academic_year?.id
      }
      if (academicYearId === undefined) throw new Error('未配置当前学年，无法确定行政班名册范围')
      const catalog = await fetchClasses(academicYearId)
      if (catalog.homeroom == null) throw new Error(`学年 ${catalog.academic_year_name} 未找到本人绑定的行政班`)
      return fetchStudents('homeroom', {
        ...rosterQ,
        academic_year_id: academicYearId,
        class_id: catalog.homeroom.class_id,
      })
    }

    void loadRoster()
      .then((r) => {
        if (req !== rosterReqRef.current) return
        const names = new Map<number, string>()
        for (const s of r.students ?? []) {
          if (s.name) names.set(Number(s.person_id), s.name)
        }
        setRosterNames(names)
      })
      .catch(() => {
        if (req !== rosterReqRef.current) return
        // 名册失败不阻塞分布卡：名单展示走「学生 {person_id}」兜底，绝不编造
        setRosterNames(new Map())
        setRosterFailed(true)
      })
    return () => {
      rosterReqRef.current += 1
    }
  }, [mode, filter.academic_year_id, filter.class_id, generation])

  // 与行动卡共用一次班级 B1/B2 响应，依名册 ID 对齐；缺行如实记为缺失。
  const typesList = useMemo(() => {
    if (!Array.isArray(summary?.class_types)) return null
    const byPerson = new Map(summary.class_types.map((row) => [row.person_id, row.types]))
    return (scope?.member_person_ids ?? []).map((pid) => byPerson.get(Number(pid)) ?? null)
  }, [summary, scope])
  const failed = typesList?.filter((item) => item === null).length ?? null

  const distribution = useMemo(() => aggregateFactDistribution(typesList ?? []), [typesList])
  // 优先关注：直接读行动摘要的 priority_persons（后端按「下降事实 + 作业事实」
  // 选人并排序，理由=事实句；前端不复算、不二次排序）
  const priority = summary?.priority_persons ?? []
  // A5 下钻：事实桶 → 学生 person_id 列表（与分布计数同一分桶口径）
  const bucketGroups = useMemo(
    () => groupPersonIdsByBucket(scope?.member_person_ids ?? [], typesList ?? []),
    [scope, typesList],
  )
  const cohortSize = scope?.member_person_ids?.length ?? 0

  const toggleExpandedBucket = (key: string) => {
    setExpandedBuckets((prev) => {
      const next = new Set(prev)
      if (next.has(key)) next.delete(key)
      else next.add(key)
      return next
    })
  }

  // 数据缺失态：全员失败（端点未部署/请求失败）→ 如实显示，绝不伪造分布
  const allMissing = cohortSize > 0 && (typesList == null || failed === cohortSize)

  if (mode !== 'homeroom') return null

  return (
    <Card>
      <CardHeader className="flex-row items-start justify-between space-y-0">
        <div>
          <CardTitle className="flex items-center gap-2">
            <Activity className="h-4 w-4 text-brand-600" />
            学情事实分布
          </CardTitle>
          <CardDescription
            title={
              summary?.rules_version
                ? `规则版本 ${summary.rules_version} · 口径版本 ${summary.calc_version}`
                : undefined
            }
          >
            班级诊断事实分布与优先关注（与学生页诊断卡、AI 助手同一数据源）
          </CardDescription>
        </div>
        <CardFoldToggle folded={overviewFolded} onToggle={toggleOverviewFold} />
      </CardHeader>
      {overviewFolded ? null : (
      <CardContent className="space-y-4">
        {loading ? (
          <div className="space-y-2">
            {Array.from({ length: 3 }).map((_, i) => (
              <Skeleton key={i} className="h-8 w-full" />
            ))}
          </div>
        ) : cohortSize === 0 ? (
          <div className="flex flex-col items-center justify-center rounded-lg border border-dashed border-slate-200 bg-slate-50 px-4 py-8 text-center">
            <p className="text-sm text-slate-500">当前范围暂无学生，无法生成事实分布</p>
            <p className="mt-1 text-xs text-slate-400">数据缺失态如实显示，不做任何估算。</p>
          </div>
        ) : allMissing ? (
          <div className="flex flex-col items-start gap-1.5 rounded-lg border border-dashed border-slate-200 bg-slate-50 px-4 py-6">
            <span className="inline-flex items-center gap-1.5 text-sm text-slate-600">
              <Info className="h-4 w-4" />
              诊断数据暂不可用（数据缺失）
            </span>
            <span className="text-xs text-slate-400">
              行动摘要中的班级诊断数据暂不可用；不做估算填充。
            </span>
          </div>
        ) : (
          <>
            {/* 分布 top（事实可并列：同一学生会出现在多行，各行人数不可相加；
                数据不足 / 未触发规则单列）；A5：行内展开该桶学生名单 */}
            <div className="space-y-2">
              {distribution.map((entry) => {
                const expanded = expandedBuckets.has(entry.key)
                const members = bucketGroups.get(entry.key) ?? []
                const tailBucket =
                  entry.key === INSUFFICIENT_BUCKET_KEY || entry.key === NO_FACT_BUCKET_KEY
                return (
                  <div key={entry.key} className="space-y-1">
                    <button
                      type="button"
                      onClick={() => toggleExpandedBucket(entry.key)}
                      className="flex w-full cursor-pointer items-center gap-2 text-xs"
                      aria-expanded={expanded}
                      title={expanded ? '点击收起该行学生名单' : '点击展开该行学生名单'}
                    >
                      <span className="w-28 shrink-0 truncate text-left text-slate-600" title={entry.label}>
                        {entry.label}
                      </span>
                      <div className="h-2.5 flex-1 overflow-hidden rounded-full bg-slate-100">
                        <div
                          className={cn(
                            'h-full rounded-full',
                            tailBucket
                              ? 'bg-slate-200'
                              : entry.attention
                                ? 'bg-gradient-to-r from-[#f0a83a] to-[#d7791f]'
                                : 'bg-gradient-to-r from-[#35b9e9] to-[#1f7fd6]',
                          )}
                          style={{ width: `${Math.round((entry.count / Math.max(1, cohortSize)) * 100)}%` }}
                        />
                      </div>
                      <span className="w-10 shrink-0 text-right tabular-nums text-slate-600">
                        {entry.count} 人
                      </span>
                      <ChevronDown
                        className={cn(
                          'h-3.5 w-3.5 shrink-0 text-slate-400 transition-transform',
                          expanded && 'rotate-180',
                        )}
                        aria-hidden="true"
                      />
                    </button>
                    {expanded ? (
                      members.length === 0 ? (
                        <p className="pl-1 text-[11px] text-slate-400">该行暂无可列出的学生</p>
                      ) : (
                        <ul className="flex flex-wrap gap-1.5 pl-1">
                          {members.map((pid) => (
                            <li key={pid}>
                              <Link
                                href={homeroomStudentReportHref(pid)}
                                className="inline-flex items-center rounded-md border border-slate-200 bg-white px-2 py-0.5 text-[11px] text-slate-600 hover:bg-slate-50 hover:text-slate-900"
                              >
                                {rosterStudentName(rosterNames, pid)}
                              </Link>
                            </li>
                          ))}
                        </ul>
                      )
                    ) : null}
                  </div>
                )
              })}
            </div>
            <p className="text-[11px] text-slate-400">
              每名学生可同时有多条事实，同一学生会出现在多行，各行人数不可相加。
            </p>

            {/* 优先关注（后端按「成绩下滑 + 作业缺交」事实选人排序，理由=事实句并列；
                A5：补学生姓名并链接其事实版报告页） */}
            <div>
              <div className="mb-1.5 text-xs font-medium text-slate-500">优先关注</div>
              {priority.length === 0 ? (
                <div className="rounded-lg bg-emerald-50 px-3 py-2 text-xs text-emerald-700">
                  当前无成绩下滑或作业缺交的学生
                </div>
              ) : (
                <ul className="space-y-1.5">
                  {priority.slice(0, 6).map((item) => (
                    <li
                      key={item.person_id}
                      className="flex flex-wrap items-baseline gap-x-2 rounded-lg bg-amber-50 px-3 py-2 text-xs"
                    >
                      <Link
                        href={homeroomStudentReportHref(item.person_id)}
                        className="font-medium text-amber-900 underline-offset-2 hover:underline"
                      >
                        {rosterStudentName(rosterNames, item.person_id)}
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
                    </li>
                  ))}
                </ul>
              )}
            </div>

            {rosterFailed ? (
              <p className="text-[11px] text-slate-400">
                本班名册加载失败，学生名单暂以编号显示；不影响事实分布本身。
              </p>
            ) : null}

            {failed != null && failed > 0 ? (
              <p className="text-[11px] text-slate-400">
                有 {failed} 名学生诊断数据加载失败，已计为数据不足；部分缺失如实标注，不代表完整人数。
              </p>
            ) : null}
          </>
        )}
      </CardContent>
      )}
    </Card>
  )
}
