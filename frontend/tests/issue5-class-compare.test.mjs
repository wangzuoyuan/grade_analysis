// Issue #5 (A3) 前端综合回归测试：
// 覆盖分母加权（10人90+40人70=74）、缺人数标「各班均分的平均」（80不标年级均分）、
// 有效0分班不丢弃、覆盖不全/同人重叠/仅任教班样本/不同卷别不冒充全级、
// 150分卷均分120不截顶、满分不明用数值、自算中位数/IQR、折叠细项及导出与页面一致。

import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import path from 'node:path'
import { createRequire } from 'node:module'
import { fileURLToPath } from 'node:url'
import test from 'node:test'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import ts from 'typescript'

const nativeRequire = createRequire(import.meta.url)
const root = path.resolve(fileURLToPath(new URL('../src', import.meta.url)))
const cache = new Map()

function loadTs(file) {
  const resolved = path.join(root, file)
  if (cache.has(resolved)) return cache.get(resolved)
  const exports = {}
  cache.set(resolved, exports)
  const source = readFileSync(resolved, 'utf8')
  const code = ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2020,
      jsx: ts.JsxEmit.ReactJSX,
      esModuleInterop: true,
    },
  }).outputText
  new Function('exports', 'require', code)(exports, (id) => {
    if (id === 'next/link') {
      return { __esModule: true, default: ({ children, ...props }) => React.createElement('a', props, children) }
    }
    if (id === '@/lib/workspace') return { workspaceHref: (url, mode) => `${url}?ws=${mode}` }
    if (id.startsWith('@/') || id.startsWith('.')) {
      const target = id.startsWith('@/')
        ? id.slice(2)
        : path.relative(root, path.resolve(path.dirname(resolved), id))
      const tsFiles = new Set([
        'lib/utils',
        'lib/class-compare',
        'lib/comparable-series',
        'lib/teaching-score-display',
        'components/scores/shared',
        'components/scores/band-colors',
      ])
      return loadTs(target + (tsFiles.has(target) ? '.ts' : '.tsx'))
    }
    return nativeRequire(id)
  })
  return exports
}

const compareLib = loadTs('lib/class-compare.ts')
const { DashboardCompareCard } = loadTs('components/dashboard/DashboardCompareCard.tsx')
const { TeachingQualityTables, buildTeachingCompareCsv } = loadTs('components/scores/TeachingQualityTables.tsx')

test('验收 1：10 人均分 90 + 40 人均分 70 = 74；缺人数展示 80 且标「各班均分的平均」；有效 0 分班不被丢弃', () => {
  const weighted = compareLib.computeReferenceMean([
    { id: 'administrative:1', label: '1班', value: 90, actualCount: 10, source: 'official', classKind: 'administrative' },
    { id: 'administrative:2', label: '2班', value: 70, actualCount: 40, source: 'official', classKind: 'administrative' },
  ])
  assert.equal(weighted.reference.value, 74)
  assert.equal(weighted.reference.method, 'weighted_classes')
  assert.equal(weighted.reference.denominator, 50)
  assert.equal(weighted.reference.canClaimGrade, true)

  const missingCounts = compareLib.computeReferenceMean([
    { id: 'administrative:1', label: '1班', value: 90, actualCount: null, source: 'official', classKind: 'administrative' },
    { id: 'administrative:2', label: '2班', value: 70, actualCount: null, source: 'official', classKind: 'administrative' },
  ])
  assert.equal(missingCounts.reference.value, 80)
  assert.equal(missingCounts.reference.method, 'unweighted_class_mean')
  assert.equal(missingCounts.reference.canClaimGrade, false)
  assert.match(missingCounts.reference.label, /各班均分的平均/)
  assert.doesNotMatch(missingCounts.reference.label, /年级均分/)
  assert.equal(compareLib.diffColumnLabel(missingCounts.reference), '较各班均分平均差')

  // 有效 0 分班（10 人 0 分）不被丢弃：(900 + 2800 + 0) / 60 = 61.6667
  const validZero = compareLib.computeReferenceMean([
    { id: 'administrative:1', label: '1班', value: 90, actualCount: 10, source: 'official', classKind: 'administrative' },
    { id: 'administrative:2', label: '2班', value: 70, actualCount: 40, source: 'official', classKind: 'administrative' },
    { id: 'administrative:3', label: '3班', value: 0, actualCount: 10, source: 'official', classKind: 'administrative' },
  ])
  assert.equal(validZero.reference.value, 61.6667)
  assert.equal(validZero.reference.denominator, 60)

  // 实考 0 人班排除，有效 0 分班保留排名
  const ranks = compareLib.deriveGroupRanks([
    { id: '1', value: 90, actualCount: 10 },
    { id: '2', value: 0, actualCount: 10 },
    { id: '3', value: 0, actualCount: 0 },
    { id: '4', value: null, actualCount: 10 },
  ])
  assert.equal(ranks.get('1'), 1)
  assert.equal(ranks.get('2'), 2)
  assert.equal(ranks.get('3'), null)
  assert.equal(ranks.get('4'), null)
})

test('验收 2：覆盖不全、同人重叠、仅任教班样本、不同卷别均不冒充全级；150 分卷均分 120 不截顶，满分不明用数值', () => {
  // 覆盖不全
  const partial = compareLib.computeReferenceMean(
    [
      { id: 'administrative:1', label: '1班', value: 90, actualCount: 10, source: 'official', classKind: 'administrative' },
      { id: 'administrative:2', label: '2班', value: null, actualCount: null, source: 'unavailable', classKind: 'administrative' },
    ],
    { expectedTotalClasses: 2 },
  )
  assert.equal(partial.reference.canClaimGrade, false)
  assert.match(partial.reference.label, /覆盖不全/)

  // 同人重叠（行政班 + 教学班混合）
  const mixedKind = compareLib.computeReferenceMean([
    { id: 'administrative:1', label: '1班', value: 90, actualCount: 10, source: 'official', classKind: 'administrative' },
    { id: 'teaching:A', label: '物理A', value: 70, actualCount: 40, source: 'official', classKind: 'teaching' },
  ])
  assert.equal(mixedKind.reference, null)
  assert.match(mixedKind.blockedReason, /重叠/)

  // 仅任教班样本
  const sampleOnly = compareLib.computeReferenceMean([
    { id: 'teaching:A', label: '物理A', value: 90, actualCount: 10, source: 'estimated', classKind: 'teaching' },
    { id: 'teaching:B', label: '物理B', value: 70, actualCount: 40, source: 'estimated', classKind: 'teaching' },
  ])
  assert.equal(sampleOnly.reference.canClaimGrade, false)
  assert.match(sampleOnly.reference.label, /非全级/)

  // 不同卷别
  const mixedPaper = compareLib.computeReferenceMean([
    { id: 'administrative:1', label: '1班', value: 90, actualCount: 10, source: 'official', classKind: 'administrative', paperType: 'A卷' },
    { id: 'administrative:2', label: '2班', value: 70, actualCount: 40, source: 'official', classKind: 'administrative', paperType: 'B卷' },
  ])
  assert.equal(mixedPaper.reference, null)
  assert.match(mixedPaper.blockedReason, /不同卷别/)

  // 150 分卷均分 120 不截顶 → 占比 80%
  assert.equal(compareLib.proportionalBarWidthPct(120, 150), 80)
  assert.deepEqual(compareLib.resolveFullScorePlot([120, 110], 150), {
    mode: 'bar',
    fullScore: 150,
    reason: '按真实满分 150 分绘图',
  })
  // 满分不明 → 纯数值
  assert.equal(compareLib.proportionalBarWidthPct(120, null), null)
  assert.equal(compareLib.resolveFullScorePlot([120], null).mode, 'numeric')
  // 超出标注满分 → 自动降级纯数值（绝不截顶）
  assert.equal(compareLib.proportionalBarWidthPct(120, 100), null)
  assert.equal(compareLib.resolveFullScorePlot([120], 100).mode, 'numeric')
})

test('首页 DashboardCompareCard：150 分卷均分 120 占比 80% 不截顶、满分不明纯数值、并列查数无跨学科强弱推断、中位数/IQR 与折叠极值', () => {
  const dashboardSrc = readFileSync(path.join(root, 'components/dashboard/WorkspaceDataDashboard.tsx'), 'utf8')
  assert.doesNotMatch(dashboardSrc, /Math\.min\(100/, 'WorkspaceDataDashboard 不得再残留 100 分截顶写法')

  const homeroomHtml = renderToStaticMarkup(
    React.createElement(DashboardCompareCard, {
      mode: 'homeroom',
      examName: '合成期中',
      cohortSize: 40,
      subjectRows: [
        {
          subject: '语文',
          avg: 120,
          max: 142,
          min: 95,
          median: 121.5,
          q1: 112,
          q3: 130,
          stddev: 11.4,
          full_score: 150,
          valid_count: 40,
          missing_count: 0,
          score_basis: 'raw',
        },
        {
          subject: '数学',
          avg: 118,
          max: 145,
          min: 80,
          median: 119,
          q1: 105,
          q3: 132,
          stddev: 15.2,
          full_score: null,
          valid_count: 4,
          missing_count: 1,
          score_basis: 'raw',
          small_sample: true,
        },
      ],
      compareResponse: null,
      folded: false,
      onToggleFold: () => {},
    }),
  )
  assert.match(homeroomHtml, /各科原始均分并列查数（不做跨学科强弱推断）/)
  assert.match(homeroomHtml, /width:80%/, '150 分卷均分 120 绘制为 80% 宽度，不截顶为 100%')
  assert.match(homeroomHtml, /\/ 150/)
  assert.match(homeroomHtml, /满分不明·仅数值/, '数学满分不明退回纯数值')
  assert.match(homeroomHtml, /中位数 121\.5/)
  assert.match(homeroomHtml, /中间 50%：112–130/)
  assert.match(homeroomHtml, /样本&lt;5/)
  assert.match(homeroomHtml, /<details[\s\S]*展开极值、标准差与算法说明/)
  assert.match(homeroomHtml, /Excel PERCENTILE\.INC/)

  const teachingHtml = renderToStaticMarkup(
    React.createElement(DashboardCompareCard, {
      mode: 'teaching',
      examName: '合成期中',
      cohortSize: 50,
      subjectRows: [],
      compareResponse: {
        classes: [
          {
            teaching_class_id: 1,
            class_label: '物理1班',
            member_count: 10,
            expected_count: 12,
            missing_count: 2,
            subject_avg: 90,
            median: 91,
            q1: 85,
            q3: 95,
            max: 98,
            min: 76,
            stddev: 6.2,
            full_score: 150,
            score_basis: 'raw',
            source: 'estimated',
          },
          {
            teaching_class_id: 2,
            class_label: '物理2班',
            member_count: 40,
            expected_count: 40,
            missing_count: 0,
            subject_avg: 70,
            median: 71,
            q1: 65,
            q3: 78,
            max: 90,
            min: 48,
            stddev: 9.8,
            full_score: 150,
            score_basis: 'raw',
            source: 'estimated',
          },
        ],
        small_sample: false,
        has_population_overlap: false,
        sample_summary: {
          value: 74,
          source: 'estimated',
          method: 'weighted_classes',
          label: '任教班样本加权均分（仅任教班，非全级）',
          can_claim_grade: false,
          denominator: 50,
          denominator_type: 'examinees',
          total_expected_count: 52,
          median: 74,
          q1: 66,
          q3: 82,
        },
        warnings: [],
      },
      folded: false,
      onToggleFold: () => {},
    }),
  )
  assert.match(teachingHtml, /仅本人任教班 · 非全级/)
  assert.match(teachingHtml, /任教班样本加权均分（仅任教班，非全级）：74/)
  assert.match(teachingHtml, /实考 10\/12 人/)
  assert.match(teachingHtml, /width:60%/, '90/150 = 60%')
})

test('验收 3：导出 CSV 与页面一致（含来源、分母、口径、排名与学校切线说明）', () => {
  const csv = buildTeachingCompareCsv({
    examName: '合成期中',
    grade: 2,
    subject: '物理',
    sectionTitle: '行政班官方质量对比',
    sourceLabel: '官方质量分析表（行政班）',
    basis: 'raw',
    classTypeFilter: '平行班',
    paperTypeFilter: '__all__',
    pageSort: 'avg_desc',
    reference: {
      value: 74,
      source: 'official',
      method: 'weighted_classes',
      label: '平行班实考人数加权均分',
      canClaimGrade: false,
      denominator: 50,
      denominatorType: 'examinees',
      coveredClassCount: 2,
      participatingClassCount: 2,
      totalClassCount: 2,
      coverageComplete: true,
      smallSample: false,
    },
    blockedReason: null,
    cutlineSource: '学校质量分析表 11 档等级切线（A+ 至 E，原表）',
    rows: [
      {
        cls: {
          id: 'administrative:1',
          class_kind: 'administrative',
          class_label: '1班',
          class_type: '平行班',
          teacher_name: '合成甲师',
          source: 'official',
          metrics: {},
          raw_avg: 90,
          grade_avg: 64,
          sample_count: 0,
        },
        value: 90,
        actualCount: 10,
        expectedCount: 10,
        diff: 16,
        groupRank: 1,
        smallSample: false,
        mine: true,
      },
      {
        cls: {
          id: 'administrative:2',
          class_kind: 'administrative',
          class_label: '2班',
          class_type: '平行班',
          teacher_name: '合成乙师',
          source: 'official',
          metrics: {},
          raw_avg: 70,
          grade_avg: 58,
          sample_count: 0,
        },
        value: 70,
        actualCount: 40,
        expectedCount: 40,
        diff: -4,
        groupRank: 2,
        smallSample: false,
        mine: false,
      },
    ],
    isEstimated: false,
  })
  assert.match(csv, /官方质量分析表（行政班）/)
  assert.match(csv, /平行班实考人数加权均分/)
  assert.match(csv, /实考 50 人/)
  assert.match(csv, /均分降序（仅改变顺序，不改变排名）/)
  assert.match(csv, /学校质量分析表 11 档等级切线/)
  assert.match(csv, /"1班","行政班","平行班","合成甲师","10","10","90\.00","\+16\.00","1","官方质量表"/)
  assert.match(csv, /"2班","行政班","平行班","合成乙师","40","40","70\.00","-4\.00","2","官方质量表"/)
})

test('PR #31 P1 回归：卷别留空但满分冲突（100 vs 150）时停用跨满分原始分均分、均差与排名；同为 150 分正常展示', () => {
  const conflictEval = compareLib.computeReferenceMean(
    [
      { id: 'administrative:甲班', label: '甲班', value: 90, actualCount: 10, source: 'official', classKind: 'administrative', classType: '平行班', fullScore: 100 },
      { id: 'administrative:乙班', label: '乙班', value: 120, actualCount: 40, source: 'official', classKind: 'administrative', classType: '平行班', fullScore: 150 },
    ],
    { expectedTotalClasses: 2, allowWeightedWithoutAggregate: true, isFullGradeScope: true, checkFullScoreConflict: true },
  )
  assert.equal(conflictEval.reference, null)
  assert.match(conflictEval.blockedReason ?? '', /不同满分/)
  assert.match(conflictEval.blockedReason ?? '', /100 分 \/ 150 分/)

  const conflictHtml = renderToStaticMarkup(
    React.createElement(TeachingQualityTables, {
      grade: 2,
      data: {
        exam: { id: 1, exam_name: '满分冲突考', grade: 2, subject: '物理', exam_date: '2026-11-20', full_score: null, grade_full_score: 70, paper_types: [] },
        metadata: { mode: 'teaching', membership_basis: 'exam_snapshot', data_revision: 1 },
        classes: [
          { id: 'administrative:甲班', class_kind: 'administrative', class_label: '甲班', class_type: '平行班', teacher_name: '合成甲师', source: 'official', metrics: { actual_count: 10, expected_count: 10, raw_avg: 90, full_score: 100 }, raw_avg: 90, grade_avg: 64, actual_count: 10, expected_count: 10, full_score: 100, sample_count: 0 },
          { id: 'administrative:乙班', class_kind: 'administrative', class_label: '乙班', class_type: '平行班', teacher_name: '合成乙师', source: 'official', metrics: { actual_count: 40, expected_count: 40, raw_avg: 120, full_score: 150 }, raw_avg: 120, grade_avg: 67, actual_count: 40, expected_count: 40, full_score: 150, sample_count: 0 },
        ],
        overall: { raw: null, grade: null },
        groups: [],
        aggregates: [],
        warnings: [],
      },
    }),
  )
  assert.match(conflictHtml, /不同满分/)
  assert.doesNotMatch(conflictHtml, /114\.00/, '满分冲突时不得展示 114.00 合并均分')
  assert.doesNotMatch(conflictHtml, />#1</, '满分冲突时不得展示跨满分原始分排名')

  const same150Html = renderToStaticMarkup(
    React.createElement(TeachingQualityTables, {
      grade: 2,
      data: {
        exam: { id: 2, exam_name: '同为150分考', grade: 2, subject: '物理', exam_date: '2026-11-20', full_score: 150, grade_full_score: 70, paper_types: [] },
        metadata: { mode: 'teaching', membership_basis: 'exam_snapshot', data_revision: 1 },
        classes: [
          { id: 'administrative:甲班', class_kind: 'administrative', class_label: '甲班', class_type: '平行班', teacher_name: '合成甲师', source: 'official', metrics: { actual_count: 10, expected_count: 10, raw_avg: 90, full_score: 150 }, raw_avg: 90, grade_avg: 64, actual_count: 10, expected_count: 10, full_score: 150, sample_count: 0 },
          { id: 'administrative:乙班', class_kind: 'administrative', class_label: '乙班', class_type: '平行班', teacher_name: '合成乙师', source: 'official', metrics: { actual_count: 40, expected_count: 40, raw_avg: 120, full_score: 150 }, raw_avg: 120, grade_avg: 67, actual_count: 40, expected_count: 40, full_score: 150, sample_count: 0 },
        ],
        overall: { raw: null, grade: null },
        groups: [],
        aggregates: [],
        warnings: [],
      },
    }),
  )
  assert.match(same150Html, /真实满分 150 分/)
  assert.match(same150Html, /114\.00/)
  assert.match(same150Html, /#1/)
})
