/**
 * Issue #11 [B4] 回归测试：学生档案趋势图目标线叠加与考试选择/跨指标版本隔离。
 *
 * 覆盖 PR #36 第三轮复审两项 P1：
 * 1. 无目标及启用目标下自选两场非相邻考试，趋势图横轴严格跟随 selectedMetricSeries
 *    （与多场矩阵一致，不回退全量 5 场），保留所选学科、考次和去重标签；
 * 2. 换指标（v1 等级分 61 -> v2 年级前 20%）在等级分轴与百分比轴来回切换时，
 *    按 history 各版本 metric 匹配当前轴，只画该版本适用的选中考次，按该版单位/线值
 *    生成名称；Tooltip 格式化区分成绩曲线与目标线名称。
 */

import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import path from 'node:path'
import { createRequire } from 'node:module'
import { fileURLToPath } from 'node:url'
import test from 'node:test'
import ts from 'typescript'

const nativeRequire = createRequire(import.meta.url)
const srcRoot = path.resolve(fileURLToPath(new URL('../src', import.meta.url)))
const moduleCache = new Map()

function loadTsModule(relPath) {
  const tryCandidates = [
    path.join(srcRoot, relPath),
    path.join(srcRoot, `${relPath}.ts`),
    path.join(srcRoot, `${relPath}.tsx`),
  ]
  const resolved = tryCandidates.find((p) => {
    try {
      readFileSync(p)
      return true
    } catch {
      return false
    }
  })
  if (!resolved) throw new Error(`Cannot resolve module: ${relPath}`)
  if (moduleCache.has(resolved)) return moduleCache.get(resolved)

  const source = readFileSync(resolved, 'utf8')
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2020,
      jsx: ts.JsxEmit.React,
      esModuleInterop: true,
    },
    fileName: resolved,
  })
  const mod = { exports: {} }
  moduleCache.set(resolved, mod.exports)
  const localRequire = (specifier) => {
    if (specifier.startsWith('@/')) {
      return loadTsModule(specifier.slice(2))
    }
    if (specifier.startsWith('.')) {
      const target = path.relative(srcRoot, path.resolve(path.dirname(resolved), specifier))
      return loadTsModule(target)
    }
    return nativeRequire(specifier)
  }
  const fn = new Function('require', 'module', 'exports', outputText)
  fn(localRequire, mod, mod.exports)
  moduleCache.set(resolved, mod.exports)
  return mod.exports
}

const {
  buildGoalChartData,
  formatTrendTooltipEntry,
  goalMetricMatchesAxis,
} = loadTsModule('lib/goal-chart')

const {
  buildTeachingStudentMetricOptions,
  buildTeachingStudentSeries,
  formatMetricValue,
} = loadTsModule('lib/comparable-series')

const FIVE_EXAMS = [
  { examName: '月考 (03-10)', examDate: '2026-03-10', examKey: 'legacy:月考|2026-03-10', subject: '物理', gradeScore: 55, gradePercentile: 38, rawScore: 62 },
  { examName: '期中', examDate: '2026-04-10', examKey: 'legacy:期中|2026-04-10', subject: '物理', gradeScore: 58, gradePercentile: 30, rawScore: 68 },
  { examName: '月考 (05-10)', examDate: '2026-05-10', examKey: 'legacy:月考|2026-05-10', subject: '物理', gradeScore: 62, gradePercentile: 22, rawScore: 74 },
  { examName: '模拟一', examDate: '2026-06-05', examKey: 'legacy:模拟一|2026-06-05', subject: '物理', gradeScore: 64, gradePercentile: 18, rawScore: 78 },
  { examName: '期末', examDate: '2026-06-25', examKey: 'legacy:期末|2026-06-25', subject: '物理', gradeScore: 66, gradePercentile: 15, rawScore: 82 },
]

function makeSwitchedMetricLine() {
  const v1 = {
    id: 1,
    lineage_key: 'lin-phys-001',
    version_no: 1,
    data_domain: 'teaching',
    academic_year_id: 1,
    subject: '物理',
    metric: 'grade_score',
    line_value: 61,
    band_width: 3,
    direction: 'higher_better',
    source: 'teacher',
    source_note: '初定等级分线',
    grade: 2,
    class_ids: [10],
    valid_from: '2026-03-01',
    valid_to: '2026-05-31',
    enabled: true,
    created_at: '2026-03-01T00:00:00Z',
  }
  const v2 = {
    ...v1,
    id: 2,
    version_no: 2,
    metric: 'percent_rank',
    line_value: 20,
    band_width: 5,
    direction: 'lower_better',
    source_note: '改按年级前20%',
    valid_from: '2026-06-01',
    valid_to: '2026-07-31',
    created_at: '2026-06-01T00:00:00Z',
  }
  return {
    lineage_key: 'lin-phys-001',
    version_no: 2,
    enabled: true,
    line: v2,
    line_label: '物理年级前20%',
    judged_version_no: 2,
    judged_label: '物理年级前20%',
    per_exam: [
      { exam_key: 'legacy:月考|2026-03-10', exam_name: '月考', exam_date: '2026-03-10', version_no: 1, state: 'below' },
      { exam_key: 'legacy:期中|2026-04-10', exam_name: '期中', exam_date: '2026-04-10', version_no: 1, state: 'critical' },
      { exam_key: 'legacy:月考|2026-05-10', exam_name: '月考', exam_date: '2026-05-10', version_no: 1, state: 'met' },
      { exam_key: 'legacy:模拟一|2026-06-05', exam_name: '模拟一', exam_date: '2026-06-05', version_no: 2, state: 'met' },
      { exam_key: 'legacy:期末|2026-06-25', exam_name: '期末', exam_date: '2026-06-25', version_no: 2, state: 'met' },
    ],
    migration: { code: 'sustained_met', label: '持续达到', streak_n: 3 },
    last_state: 'met',
    last_reason: null,
    history: [v1, v2],
  }
}

test('无目标时自选两场非相邻考试：横轴严格与 selectedMetricSeries 一致并保留去重标签', () => {
  const options = buildTeachingStudentMetricOptions(FIVE_EXAMS, {
    grade: 2,
    subject: '物理',
  })
  const gradeOption = options.find((o) => o.metric === 'grade_score')
  assert.ok(gradeOption, 'should have grade_score option')

  // 从 5 场中自选两场非相邻同名考试（3月月考、5月月考）
  const selectedTwo = [FIVE_EXAMS[0], FIVE_EXAMS[2]]
  const selectedSeries = buildTeachingStudentSeries(selectedTwo, gradeOption, {
    academicYearId: 1,
    grade: 2,
    subject: '物理',
    referenceGroup: '年级',
    populationLabel: '年级全体',
  })

  const result = buildGoalChartData(selectedSeries.chartRows, [], gradeOption.metric)
  assert.equal(result.rows.length, 2, 'rows must stay at 2 selected exams, not all 5')
  assert.deepEqual(
    result.rows.map((r) => r.examKey),
    ['legacy:月考|2026-03-10', 'legacy:月考|2026-05-10'],
  )
  // 同名「月考」保留去重标签
  assert.notEqual(result.rows[0].exam, result.rows[1].exam)
  assert.deepEqual(result.series, [])
})

test('启用目标下自选两场非相邻考试：横轴与矩阵一致，且只生成选中考次涉及的版本', () => {
  const options = buildTeachingStudentMetricOptions(FIVE_EXAMS, {
    grade: 2,
    subject: '物理',
  })
  const gradeOption = options.find((o) => o.metric === 'grade_score')
  assert.ok(gradeOption)

  // 自选第 2 场（v1 等级分）和第 5 场（v2 百分比）
  const selectedTwo = [FIVE_EXAMS[1], FIVE_EXAMS[4]]
  const selectedSeries = buildTeachingStudentSeries(selectedTwo, gradeOption, {
    academicYearId: 1,
    grade: 2,
    subject: '物理',
    referenceGroup: '年级',
    populationLabel: '年级全体',
  })

  const line = makeSwitchedMetricLine()
  const result = buildGoalChartData(selectedSeries.chartRows, [line], gradeOption.metric)

  assert.equal(result.rows.length, 2)
  assert.deepEqual(
    result.rows.map((r) => r.examKey),
    ['legacy:期中|2026-04-10', 'legacy:期末|2026-06-25'],
  )
  assert.equal(result.series.length, 1)
  assert.equal(result.series[0].versionNo, 1)
  assert.equal(result.series[0].label, '目标线 v1 物理等级分61分')
  const key = result.series[0].key
  assert.equal(result.rows[0][key], 61)
  assert.equal(result.rows[1][key], null)
})

test('换指标（等级分 61 -> 年级前 20%）在等级分轴与百分比轴来回切换不串轴', () => {
  const line = makeSwitchedMetricLine()
  const baseRows = FIVE_EXAMS.map((e) => ({
    exam: e.exam,
    examKey: e.examKey,
    seg_0: e.gradeScore,
  }))

  // 1. 切到百分比轴（grade_percentile）：只画 v2（20%），绝不把 v1 的 61 画到百分比轴
  const pctResult = buildGoalChartData(baseRows, [line], 'grade_percentile')
  assert.equal(pctResult.series.length, 1)
  assert.equal(pctResult.series[0].versionNo, 2)
  assert.equal(pctResult.series[0].metric, 'percent_rank')
  assert.equal(pctResult.series[0].label, '目标线 v2 物理年级前20%')
  const pctKey = pctResult.series[0].key
  assert.deepEqual(
    pctResult.rows.map((r) => r[pctKey]),
    [null, null, null, 20, 20],
  )
  // 确认没有任何列包含 61
  for (const row of pctResult.rows) {
    for (const s of pctResult.series) {
      assert.notEqual(row[s.key], 61)
    }
  }

  // 2. 切回等级分轴（grade_score）：只画 v1（61 分），绝不画 v2（20）
  const gradeResult = buildGoalChartData(baseRows, [line], 'grade_score')
  assert.equal(gradeResult.series.length, 1)
  assert.equal(gradeResult.series[0].versionNo, 1)
  assert.equal(gradeResult.series[0].metric, 'grade_score')
  assert.equal(gradeResult.series[0].label, '目标线 v1 物理等级分61分')
  const gradeKey = gradeResult.series[0].key
  assert.deepEqual(
    gradeResult.rows.map((r) => r[gradeKey]),
    [61, 61, 61, null, null],
  )

  // 3. 切到原始分轴（raw_score）：两版均不匹配
  const rawResult = buildGoalChartData(baseRows, [line], 'raw_score')
  assert.deepEqual(rawResult.series, [])
  assert.equal(goalMetricMatchesAxis('percent_rank', 'grade_percentile'), true)
  assert.equal(goalMetricMatchesAxis('grade_score', 'grade_percentile'), false)
})

test('Tooltip 悬停格式化区分成绩曲线与目标线系列名', () => {
  const scoreEntry = formatTrendTooltipEntry(
    58,
    '等级分（40–70）',
    '等级分（40–70）',
    (n) => formatMetricValue(n, 'grade_score'),
  )
  const goalEntry = formatTrendTooltipEntry(
    61,
    '目标线 v1 物理等级分61分',
    '等级分（40–70）',
    (n) => formatMetricValue(n, 'grade_score'),
  )
  const pctGoalEntry = formatTrendTooltipEntry(
    20,
    '目标线 v2 物理年级前20%',
    '年级前百分比',
    (n) => formatMetricValue(n, 'percent_rank'),
  )

  assert.equal(scoreEntry[1], '等级分（40–70）')
  assert.equal(goalEntry[1], '目标线 v1 物理等级分61分')
  assert.notEqual(goalEntry[1], scoreEntry[1])
  assert.equal(pctGoalEntry[1], '目标线 v2 物理年级前20%')
})

test('student/[id]/page.tsx 接线契约：统一使用 selectedMetricSeries ?? metricSeries 与 formatTrendTooltipEntry', () => {
  const pageSrc = readFileSync(
    path.join(srcRoot, 'app/student/[id]/page.tsx'),
    'utf8',
  )
  assert.match(pageSrc, /const activeSeries = selectedMetricSeries \?\? metricSeries\s+return buildGoalChartData\(/)
  assert.match(pageSrc, /formatter=\{\(value, name\) =>\s+formatTrendTooltipEntry\(/)
})
