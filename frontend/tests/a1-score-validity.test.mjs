// A1（Issue #3）前端单测与契约测试：
// 1. score-export.ts（CSV 导出保留真实 0、屏蔽缺考/负分残留指标、formatCoverageLine 覆盖摘要与待核对）；
// 2. teaching-score-display.ts（percentileTrendValue 屏蔽缺考与负分，保留 0 分与 0%）；
// 3. HomeroomScores / TeachingScores / WorkspaceDataDashboard / ImportsPreviewTable 接线契约。

import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import vm from 'node:vm'
import ts from 'typescript'

function loadTsModule(relPath, mocks = {}) {
  const src = readFileSync(new URL(relPath, import.meta.url), 'utf8')
  const transpiled = ts.transpileModule(src, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  }).outputText
  const mod = { exports: {} }
  const sandbox = {
    module: mod,
    exports: mod.exports,
    require: (id) => {
      if (id in mocks) return mocks[id]
      throw new Error(`Unexpected require: ${id}`)
    },
  }
  vm.runInNewContext(transpiled, sandbox)
  return mod.exports
}

const studentIdMod = loadTsModule('../src/lib/student-id.ts')
const studentOrderMod = loadTsModule('../src/lib/student-order.ts', {
  './student-id': studentIdMod,
})
const homeroomSortMod = loadTsModule('../src/lib/homeroom-score-sort.ts', {
  './student-id': studentIdMod,
  './student-order': studentOrderMod,
})
const scoreExportMod = loadTsModule('../src/lib/score-export.ts', {
  './homeroom-score-sort': homeroomSortMod,
  './student-id': studentIdMod,
})
const teachingDisplayMod = loadTsModule('../src/lib/teaching-score-display.ts')

test('percentileTrendValue：0 分与 0% 有效；缺考（null）、负分与越界百分位均返回 null', () => {
  assert.equal(teachingDisplayMod.percentileTrendValue({ score: 0, grade_percentile: 0 }), 0)
  assert.equal(teachingDisplayMod.percentileTrendValue({ score: 0, grade_percentile: 1 }), 100)
  assert.equal(teachingDisplayMod.percentileTrendValue({ score: 90, grade_percentile: 0.125 }), 12.5)
  assert.equal(teachingDisplayMod.percentileTrendValue({ score: null, grade_percentile: 0.01 }), null)
  assert.equal(teachingDisplayMod.percentileTrendValue({ score: -5, grade_percentile: 0.05 }), null)
  assert.equal(teachingDisplayMod.percentileTrendValue({ score: 80, grade_percentile: -0.01 }), null)
  assert.equal(teachingDisplayMod.percentileTrendValue({ score: 80, grade_percentile: 1.5 }), null)
})

test('formatCoverageLine：正常展示实考/0分/缺考/残留屏蔽，待核对与排除他年级清晰呈现', () => {
  assert.equal(scoreExportMod.formatCoverageLine(null), null)
  const confirmed = scoreExportMod.formatCoverageLine({
    expected_count: 3,
    expected_status: 'confirmed',
    expected_note: null,
    actual_count: 3,
    real_zero_count: 1,
    absent_count: 0,
    not_selected_count: 0,
    unimported_count: 0,
    stats_excluded_count: 0,
    invalid_score_count: 0,
    metric_missing_count: 0,
    masked_residual_count: 0,
    excluded_reasons: {},
    other_grade_excluded_count: 6,
    taught_total_count: 9,
  })
  assert.match(confirmed, /应考 3 人/)
  assert.match(confirmed, /实考 3 人（含 0 分 1 人）/)
  assert.match(confirmed, /缺考 0 人/)
  assert.match(confirmed, /任教 9 人（已排除其他年级 6 人）/)

  const needsCheck = scoreExportMod.formatCoverageLine({
    expected_count: null,
    expected_status: 'needs_check',
    expected_note: '教学班「未标年级物理班」未设置年级',
    actual_count: 3,
    real_zero_count: 0,
    absent_count: 1,
    not_selected_count: 0,
    unimported_count: 0,
    stats_excluded_count: 0,
    invalid_score_count: 0,
    metric_missing_count: 0,
    masked_residual_count: 1,
    excluded_reasons: { absent: 1 },
    other_grade_excluded_count: 0,
    taught_total_count: 5,
  })
  assert.match(needsCheck, /应考待核对/)
  assert.match(needsCheck, /已屏蔽残留指标 1 条/)
  assert.match(needsCheck, /未标年级物理班/)
})

test('formatCoverageLine：多场频次累计使用「人次」并展示去重人数；单场整场区分全场缺考与部分缺考', () => {
  // 审核意见 3（P2）：1 名学生参加 2 场不同考试 → 必须显示「2 人次」与「去重实考 1 人」，不得写成「实考 2 人」
  const multiExam = scoreExportMod.formatCoverageLine({
    scope_kind: 'multi_exam',
    scope_label: '数学',
    unit: '人次',
    expected_count: 2,
    expected_status: 'confirmed',
    expected_note: null,
    actual_count: 2,
    real_zero_count: 0,
    absent_count: 0,
    not_selected_count: 0,
    unimported_count: 0,
    stats_excluded_count: 0,
    invalid_score_count: 0,
    metric_missing_count: 0,
    masked_residual_count: 0,
    distinct_actual_count: 1,
    excluded_reasons: {},
    other_grade_excluded_count: 0,
    taught_total_count: null,
  })
  assert.match(multiExam, /多场累计（数学 · 按人次）/)
  assert.match(multiExam, /应考 2 人次/)
  assert.match(multiExam, /实考 2 人次/)
  assert.match(multiExam, /去重实考 1 人/)
  assert.doesNotMatch(multiExam, /实考 2 人(?!次)/)

  // 审核意见 2（P1）：单场整场按人汇总区分全场缺考与部分缺考
  const wholeExamPartial = scoreExportMod.formatCoverageLine({
    scope_kind: 'exam',
    scope_label: '整场（按人汇总）',
    unit: '人',
    expected_count: 1,
    expected_status: 'confirmed',
    expected_note: null,
    actual_count: 1,
    real_zero_count: 0,
    absent_count: 0,
    partial_absent_count: 1,
    partial_unimported_count: 0,
    not_selected_count: 0,
    unimported_count: 0,
    stats_excluded_count: 0,
    invalid_score_count: 0,
    metric_missing_count: 0,
    masked_residual_count: 0,
    excluded_reasons: { partial_absent: 1 },
    other_grade_excluded_count: 0,
    taught_total_count: null,
  })
  assert.match(wholeExamPartial, /整场（按人汇总）/)
  assert.match(wholeExamPartial, /应考 1 人 · 实考 1 人 · 全场缺考 0 人 · 部分缺考 1 人/)
})

test('buildHomeroomStudentsCsv：保留真实 0 分，缺考与负分导出为空且防御性屏蔽残留百分位/名次', () => {
  const csv = scoreExportMod.buildHomeroomStudentsCsv(
    [
      {
        person_id: 1,
        name: '示例甲',
        alias: '250601',
        xueji: 1,
        class_num: 6,
        scores: { 语文: 90, 数学: 0 },
        percentiles: { 语文: 0.1, 数学: 1, 主三门: 0.2 },
        totals: { 主三门: 240 },
        ranks: { 主三门: 120 },
      },
      {
        person_id: 2,
        name: '示例戊',
        alias: '250605',
        xueji: 1,
        class_num: 6,
        scores: { 语文: 85, 数学: null },
        // 即使防御测试传入残留值，导出层也绝不泄露
        percentiles: { 语文: 0.32, 数学: 0.01, 主三门: 0.32 },
        totals: { 主三门: 250 },
        ranks: { 主三门: 210 },
      },
    ],
    ['语文', '数学'],
    ['主三门'],
    2,
  )
  const lines = csv.split('\n')
  assert.equal(lines.length, 3)
  assert.equal(lines[0], '"学号","班级","学籍","姓名","语文分数","语文百分位","数学分数","数学百分位","主三门总分","主三门百分位","主三门名次"')
  // 示例甲：数学真实 0 分导出 "0" 与 "100%"
  assert.equal(lines[1], '"250601","06","1","示例甲","90","10%","0","100%","240","20%","120"')
  // 示例戊：数学缺考导出 "" 与 ""，绝不转 0 也绝不泄露 1%；语文 85、32% 与主三门 250 不受影响
  assert.equal(lines[2], '"250605","06","1","示例戊","85","32%","","","250","32%","210"')
})

test('buildTeachingStudentsCsv：保留真实 0 分，缺考标缺考且不泄露残留等级分与百分位', () => {
  const csv = scoreExportMod.buildTeachingStudentsCsv(
    [
      {
        person_id: 1,
        name: '高二甲1',
        class_label: '高二物理1班',
        score: 0,
        grade_score: 40,
        grade_label: 'E',
        grade_percentile: 1,
        rank: 3,
        source_domain: 'teaching',
      },
      {
        person_id: 2,
        name: '高二缺考',
        class_label: '高二物理1班',
        score: null,
        grade_score: 67,
        grade_label: 'A',
        grade_percentile: 0.01,
        rank: null,
        source_domain: 'teaching',
      },
    ],
    '物理',
    2,
  )
  const lines = csv.split('\n')
  assert.equal(lines.length, 3)
  assert.equal(lines[0], '"姓名","教学班","物理原始分","等级分","等级","年级前%","当前范围名次","出考状态"')
  assert.equal(lines[1], '"高二甲1","高二物理1班","0","40","E","100%","3","实考"')
  assert.equal(lines[2], '"高二缺考","高二物理1班","","","","","","缺考"')
})

test('A1 UI 接线契约：班主任/教学成绩页接入覆盖摘要、待核对徽标与明细导出，且不出现 ?? 0', () => {
  const homeroomSrc = readFileSync(new URL('../src/components/scores/HomeroomScores.tsx', import.meta.url), 'utf8')
  const teachingSrc = readFileSync(new URL('../src/components/scores/TeachingScores.tsx', import.meta.url), 'utf8')
  const dashSrc = readFileSync(new URL('../src/components/dashboard/WorkspaceDataDashboard.tsx', import.meta.url), 'utf8')
  const previewSrc = readFileSync(new URL('../src/components/upload/ImportsPreviewTable.tsx', import.meta.url), 'utf8')

  assert.match(homeroomSrc, /buildHomeroomStudentsCsv/)
  assert.match(homeroomSrc, /导出明细/)
  assert.match(homeroomSrc, /formatCoverageLine/)
  assert.match(homeroomSrc, /scope_kind: 'multi_exam'[\s\S]*?unit: '人次'/)
  assert.match(homeroomSrc, /应考待核对/)
  assert.doesNotMatch(homeroomSrc, /\?\? 0/)

  assert.match(teachingSrc, /buildTeachingStudentsCsv/)
  assert.match(teachingSrc, /导出明细/)
  assert.match(teachingSrc, /formatCoverageLine/)
  assert.match(teachingSrc, /应考待核对/)
  assert.doesNotMatch(teachingSrc, /\?\? 0/)

  assert.match(dashSrc, /expected_status === 'needs_check'/)
  assert.match(dashSrc, /other_grade_excluded_count/)
  assert.match(previewSrc, /矛盾字段提示/)
})

test('高二高三语数英导出保留百分比，排除残留的等级分', () => {
  for (const grade of [2, 3]) for (const subject of ['语文','数学','英语']) {
    const csv = scoreExportMod.buildTeachingStudentsCsv([{score:110, grade_score:67, grade_percentile:0.15}], subject, grade)
    assert.match(csv, /年级前%/)
    assert.doesNotMatch(csv, /等级|67/)
  }
})
