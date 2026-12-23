// Issue #4 [A2] 前端可比指标、断线规则、范围记忆与 UI 接线自动化测试。
// 同时覆盖：
// 1. comparable-series.ts 纯函数真实执行（编译 TS 后在 VM 中运行）；
// 2. WorkspaceDataDashboard / student/[id] / student/[id]/report / HomeroomProfileView 接线契约。

import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import vm from 'node:vm'
import test from 'node:test'
import ts from 'typescript'

function loadComparableModule() {
  const displaySrc = readFileSync(new URL('../src/lib/teaching-score-display.ts', import.meta.url), 'utf8')
  const seriesSrc = readFileSync(new URL('../src/lib/comparable-series.ts', import.meta.url), 'utf8')
  const compile = (src) =>
    ts.transpileModule(src, {
      compilerOptions: {
        module: ts.ModuleKind.CommonJS,
        target: ts.ScriptTarget.ES2020,
      },
    }).outputText

  const displayMod = { exports: {} }
  vm.runInNewContext(compile(displaySrc), { module: displayMod, exports: displayMod.exports, require: () => ({}) })

  const seriesMod = { exports: {} }
  vm.runInNewContext(compile(seriesSrc), {
    module: seriesMod,
    exports: seriesMod.exports,
    require: (id) => (String(id).includes('teaching-score-display') ? displayMod.exports : {}),
  })
  return seriesMod.exports
}

const cmp = loadComparableModule()

function memoryStorage() {
  const map = new Map()
  return {
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => {
      map.set(k, String(v))
    },
  }
}

test('验收 1：高二物理五场等级分显示五点；去掉第二场等级分但保留原始分，第二场留空且不跨缺口算相邻变化', () => {
  const makeFive = (dropSecondGrade) => [
    { examKey: 'e1', examName: '第1次考', examDate: '2025-10-10', academicYearId: 1, grade: 2, subject: '物理', score: 88, gradeScore: 64, gradePercentile: null, rank: 2, rankDenominator: 40, populationLabel: '高二6班', classLabel: '高二6班', sourceDomain: 'teaching' },
    { examKey: 'e2', examName: '第2次考', examDate: '2025-10-25', academicYearId: 1, grade: 2, subject: '物理', score: 85, gradeScore: dropSecondGrade ? null : 61, gradePercentile: null, rank: 4, rankDenominator: 40, populationLabel: '高二6班', classLabel: '高二6班', sourceDomain: 'teaching' },
    { examKey: 'e3', examName: '第3次考', examDate: '2025-11-10', academicYearId: 1, grade: 2, subject: '物理', score: 82, gradeScore: 58, gradePercentile: null, rank: 6, rankDenominator: 40, populationLabel: '高二6班', classLabel: '高二6班', sourceDomain: 'teaching' },
    { examKey: 'e4', examName: '第4次考', examDate: '2025-11-25', academicYearId: 1, grade: 2, subject: '物理', score: 90, gradeScore: 67, gradePercentile: null, rank: 1, rankDenominator: 40, populationLabel: '高二6班', classLabel: '高二6班', sourceDomain: 'teaching' },
    { examKey: 'e5', examName: '第5次考', examDate: '2025-12-10', academicYearId: 1, grade: 2, subject: '物理', score: 92, gradeScore: 70, gradePercentile: null, rank: 1, rankDenominator: 40, populationLabel: '高二6班', classLabel: '高二6班', sourceDomain: 'teaching' },
  ]

  const ctx = { academicYearId: 1, grade: 2, subject: '物理', referenceGroup: 'teaching_class:6', populationLabel: '高二6班' }

  // 5 场均有等级分 → 默认选等级分，完整显示 5 点，原始分另列
  const fullInputs = makeFive(false)
  const opts = cmp.buildTeachingStudentMetricOptions(fullInputs, { grade: 2, subject: '物理' })
  assert.deepEqual(Array.from(opts, (o) => o.id), ['grade_score', 'raw_score'])
  const fullSeries = cmp.buildTeachingStudentSeries(fullInputs, opts[0], ctx)
  assert.equal(fullSeries.validCount, 5)
  assert.equal(fullSeries.gapCount, 0)
  assert.deepEqual(Array.from(fullSeries.points, (p) => p.value), [64, 61, 58, 67, 70])
  assert.equal(fullSeries.points[0].displayValue, '64（B+）')
  assert.equal(fullSeries.points[4].displayValue, '70（A+）')

  // 去掉第二场等级分但保留原始分 85 → 第二场留空且不跨缺口计算相邻变化
  const gapInputs = makeFive(true)
  const gapSeries = cmp.buildTeachingStudentSeries(gapInputs, opts[0], ctx)
  assert.equal(gapSeries.validCount, 4)
  assert.equal(gapSeries.gapCount, 1)
  assert.equal(gapSeries.points[1].value, null)
  assert.match(gapSeries.points[1].missingReason, /保留原始分 85/)
  assert.equal(gapSeries.points[1].adjacentDelta.comparable, false)
  assert.equal(gapSeries.points[2].adjacentDelta.comparable, false)
  assert.equal(gapSeries.points[2].adjacentDelta.value, null)
  assert.match(gapSeries.points[2].adjacentDelta.reason, /不跨缺口/)
  // 图表行中第 2 场在所有段上均为 null（物理断线）
  for (const seg of gapSeries.segmentKeys) {
    assert.equal(gapSeries.chartRows[1][seg], null)
  }
  // 切到另列的「原始分」时，5 场均为原始分（不混入等级分）
  const rawSeries = cmp.buildTeachingStudentSeries(gapInputs, opts[1], ctx)
  assert.equal(rawSeries.validCount, 5)
  assert.deepEqual(Array.from(rawSeries.points, (p) => p.value), [88, 85, 82, 90, 92])
})

test('验收 2：主三门 250、+3 165、仅单科均分 80 不连成一条线；跨学年/换群体/改筛选范围不产生虚假变化', () => {
  const exams = [
    { exam_name: '考1_主三门', exam_key: 'event:1', exam_date: '2025-10-10', row_count: 30, subjects: [] },
    { exam_name: '考2_加三', exam_key: 'event:2', exam_date: '2025-11-01', row_count: 30, subjects: [] },
    { exam_name: '考3_单科', exam_key: 'event:3', exam_date: '2025-11-20', row_count: 30, subjects: ['语文'] },
  ]
  const meta = (ay, cls) => ({ mode: 'homeroom', subject: null, scope: { academic_year_id: ay, class_id: cls }, cohort_size: 30, data_revision: 1 })
  const historyStats = [
    { metadata: meta(1, 6), grade: 2, subjects: [], totals: [{ total_type: '主三门', avg: 250, max: 290, min: 190, valid_count: 30, rank_min: 12, rank_max: 240, rank_count: 30 }], cohort_size: 30 },
    { metadata: meta(1, 6), grade: 2, subjects: [], totals: [{ total_type: '+3', avg: 165, max: 204, min: 132, valid_count: 30, rank_min: null, rank_max: null, rank_count: 0 }], cohort_size: 30 },
    { metadata: meta(1, 6), grade: 2, subjects: [{ subject: '语文', avg: 80, max: 96, min: 60, valid_count: 30, missing_count: 0, score_basis: 'raw' }], totals: [], cohort_size: 30 },
  ]

  const catalog = cmp.buildHomeroomDashboardOptions(historyStats)
  assert.deepEqual(Array.from(catalog.options, (o) => o.id), ['total:+3', 'total:主三门', 'subject:语文'])
  assert.equal(catalog.defaultOptionId, 'total:主三门', '默认优先有名次的总分口径，不落到无排名的 +3')

  // 选中「主三门」：仅考 1 有值 250，考 2（+3 165）和考 3（仅单科 80）严格留空断线
  const main3Opt = catalog.options.find((o) => o.id === 'total:主三门')
  const main3Series = cmp.buildHomeroomDashboardSeries(exams, historyStats, main3Opt, { academicYearId: 1, classId: 6, grade: 2 })
  assert.deepEqual(Array.from(main3Series.points, (p) => p.value), [250, null, null])
  assert.equal(main3Series.validCount, 1)
  assert.match(main3Series.points[1].missingReason, /\+3/)
  assert.match(main3Series.points[2].missingReason, /单科/)

  // 选中「+3」：仅考 2 有值 165，且 rankMin/rankMax 留空并标注不反推名次
  const plus3Opt = catalog.options.find((o) => o.id === 'total:+3')
  const plus3Series = cmp.buildHomeroomDashboardSeries(exams, historyStats, plus3Opt, { academicYearId: 1, classId: 6, grade: 2 })
  assert.deepEqual(Array.from(plus3Series.points, (p) => p.value), [null, 165, null])
  assert.equal(plus3Series.points[1].meta.rankMin, null)
  assert.match(plus3Series.points[1].meta.rankRule, /不从等级分反推名次/)

  // 跨学年、换排名人群、改筛选范围：即便相邻两点均非空，也必须物理分到不同段且不计算虚假变化
  const crossExams = [
    { exam_name: '高一期末', exam_key: 'event:10', exam_date: '2025-06-20', row_count: 30, subjects: [] },
    { exam_name: '高二期中', exam_key: 'event:11', exam_date: '2025-11-10', row_count: 30, subjects: [] },
    { exam_name: '高二期末', exam_key: 'event:12', exam_date: '2026-01-15', row_count: 30, subjects: [] },
  ]
  const crossStats = [
    { metadata: meta(1, 6), grade: 1, subjects: [], totals: [{ total_type: '主三门', avg: 240, max: 280, min: 180, valid_count: 30, rank_min: 10, rank_max: 200 }], cohort_size: 30 },
    { metadata: meta(2, 6), grade: 2, subjects: [], totals: [{ total_type: '主三门', avg: 260, max: 295, min: 200, valid_count: 30, rank_min: 8, rank_max: 190 }], cohort_size: 30 },
    { metadata: meta(2, 7), grade: 2, subjects: [], totals: [{ total_type: '主三门', avg: 255, max: 290, min: 195, valid_count: 30, rank_min: 15, rank_max: 210 }], cohort_size: 30 },
  ]
  const crossSeries = cmp.buildHomeroomDashboardSeries(crossExams, crossStats, main3Opt, { academicYearId: 2, classId: 6, grade: 2 })
  assert.equal(crossSeries.segmentKeys.length, 3, '跨学年与换班级各自独立成段，Recharts 绝不连线')
  assert.equal(crossSeries.points[1].adjacentDelta.comparable, false)
  assert.match(crossSeries.points[1].adjacentDelta.reason, /跨学年/)
  assert.equal(crossSeries.points[2].adjacentDelta.comparable, false)
  assert.match(crossSeries.points[2].adjacentDelta.reason, /参照群体|筛选范围/)
})

test('验收 3：前 34% 到前 41% 显示后退 7 个百分点；1、2、2、4 并列正确；+3 缺排名留空；持平不写下降', () => {
  const drop = cmp.compareComparableValues({ value: 34 }, { value: 41 }, 'percent_rank')
  assert.equal(drop.comparable, true)
  assert.equal(drop.value, 7)
  assert.equal(drop.direction, 'declined')
  assert.equal(drop.text, '后退 7 个百分点')

  const rise = cmp.compareComparableValues({ value: 41 }, { value: 34 }, 'percent_rank')
  assert.equal(rise.value, -7)
  assert.equal(rise.direction, 'improved')
  assert.equal(rise.text, '前进 7 个百分点')

  for (const unit of ['percent_rank', 'grade_score', 'raw_score', 'rank', 'total_avg']) {
    const flat = cmp.compareComparableValues({ value: 50 }, { value: 50 }, unit)
    assert.equal(flat.direction, 'flat')
    assert.equal(flat.directionLabel, '持平')
    assert.equal(flat.text, '持平')
  }

  // 1、2、2、4 并列与缺考留空
  const r = cmp.minRanks([
    { id: 'a', score: 95 },
    { id: 'b', score: 88 },
    { id: 'c', score: 88 },
    { id: 'd', score: 80 },
    { id: 'e', score: null },
  ])
  assert.deepEqual(Object.fromEntries(r), { a: 1, b: 2, c: 2, d: 4, e: null })

  // +3 缺排名留空，学籍=1 回退年级排名，学籍=2 不回退学籍排名
  const plus3 = cmp.resolveYearRankDetail({ xuejiRank: null, gradeRank: null, xueji: 1, totalType: '+3' })
  assert.equal(plus3.rank, null)
  assert.match(plus3.missingReason, /不从等级分反推名次/)

  const xj1Fallback = cmp.resolveYearRankDetail({ xuejiRank: null, gradeRank: 33, xueji: 1, totalType: '主三门' })
  assert.equal(xj1Fallback.rank, 33)
  assert.equal(xj1Fallback.column, 'grade_rank')
  assert.equal(xj1Fallback.fallbackUsed, true)

  const xj2NoFallback = cmp.resolveYearRankDetail({ xuejiRank: 4, gradeRank: null, xueji: 2, totalType: '主三门' })
  assert.equal(xj2NoFallback.rank, null)
  assert.equal(xj2NoFallback.fallbackUsed, false)

  // 前百分比与等级分分榜 + 持平不写下降
  const boards = cmp.splitTopMovers([
    { subject: '语文', percentile_change: 7.0, grade_score_change: null },
    { subject: '数学', percentile_change: 0.0, grade_score_change: null },
    { subject: '物理', percentile_change: null, grade_score_change: 6.0 },
    { subject: '化学', percentile_change: null, grade_score_change: 0.0 },
  ])
  assert.deepEqual(Array.from(boards.grade_percentile, (m) => [m.subject, m.direction, m.changeText]), [
    ['语文', '相对位置下降', '后退 7 个百分点'],
    ['数学', '持平', '持平'],
  ])
  assert.deepEqual(Array.from(boards.grade_score, (m) => [m.subject, m.direction, m.changeText]), [
    ['物理', '等级分上升', '+6 分'],
    ['化学', '持平', '持平'],
  ])
})

test('按范围显式记忆指标 + 目标线同口径校验（供 #8/#11 复用）', () => {
  const store = memoryStorage()
  const scopeA = cmp.buildScopePreferenceKey({ mode: 'teaching', surface: 'student-archive', academicYearId: 1, grade: 2, subject: '物理', referenceGroup: 'teaching_class:6' })
  const scopeB = cmp.buildScopePreferenceKey({ mode: 'teaching', surface: 'student-archive', academicYearId: 1, grade: 1, subject: '物理', referenceGroup: 'teaching_class:9' })

  cmp.saveRememberedMetric(scopeA, 'raw_score', store)
  assert.equal(cmp.loadRememberedMetric(scopeA, ['grade_score', 'raw_score'], store), 'raw_score')
  assert.equal(cmp.loadRememberedMetric(scopeB, ['grade_percentile', 'raw_score'], store), null, '不同范围互不污染')
  assert.equal(cmp.loadRememberedMetric(scopeA, ['grade_score'], store), null, '已存指标不在新范围允许列表时自动忽略')

  const kPct = cmp.buildComparableKey({ academicYearId: 1, grade: 1, subject: '物理', referenceGroup: 'school_grade:1', metric: 'grade_percentile' })
  const kGrade = cmp.buildComparableKey({ academicYearId: 1, grade: 2, subject: '物理', referenceGroup: 'school_grade:2', metric: 'grade_score' })
  assert.equal(cmp.compareToTarget({ value: 20, comparableKey: kPct }, { value: 25, comparableKey: kPct }, 'percent_rank').met, true)
  assert.equal(cmp.compareToTarget({ value: 67, comparableKey: kGrade }, { value: 25, comparableKey: kPct }, 'percent_rank').comparable, false)
})

test('UI 接线契约：首页看板与教学/班主任档案共用 comparable-series，禁止混连和混算', () => {
  const dashboard = readFileSync(new URL('../src/components/dashboard/WorkspaceDataDashboard.tsx', import.meta.url), 'utf8')
  const teachingArchive = readFileSync(new URL('../src/app/student/[id]/page.tsx', import.meta.url), 'utf8')
  const teachingReport = readFileSync(new URL('../src/app/student/[id]/report/page.tsx', import.meta.url), 'utf8')
  const homeroomProfile = readFileSync(new URL('../src/components/students/HomeroomProfileView.tsx', import.meta.url), 'utf8')

  // WorkspaceDataDashboard 不再混连 totals[0] 与 average(subjects)，且班主任名次卡不冒充全校分母
  assert.match(dashboard, /buildHomeroomDashboardSeries/)
  assert.match(dashboard, /buildTeachingDashboardSeries/)
  assert.match(dashboard, /formatHomeroomRankRangeNote/)
  assert.match(dashboard, /saveRememberedMetric/)
  assert.match(dashboard, /断线与缺口说明/)
  assert.doesNotMatch(dashboard, /stats\.totals\[0\]\?\.avg \?\? average/, '不得再把 totals[0] 与单科均分混连')
  assert.doesNotMatch(dashboard, /分母 \$\{cnt\} 人/, '班主任名次卡不得把本班有名次人数标为分母')
  assert.doesNotMatch(dashboard, /rank_count \?\? homeroomTotal\.valid_count/, '不得回退到 valid_count 冒充名次分母')

  // 教学学生档案：显式指标切换 + 记忆 + 断线说明 + 排名溯源 + population_key 传递，不再使用 metricValue 混算等级分与原始分
  assert.match(teachingArchive, /buildTeachingStudentMetricOptions/)
  assert.match(teachingArchive, /buildTeachingStudentSeries/)
  assert.match(teachingArchive, /buildTeachingStudentRankSeries/)
  assert.match(teachingArchive, /population_key/)
  assert.match(teachingArchive, /populationKey:/)
  assert.match(teachingArchive, /formatRankProvenance/)
  assert.match(teachingArchive, /缺指标 \/ 换口径断线说明/)
  assert.doesNotMatch(teachingArchive, /safeNum\(point\.grade_score\) \?\? safeNum\(point\.score\)/, '不得再混用等级分与原始分')

  // 教学打印页：与档案页同源复用 buildTeachingStudentReportSummary，保留 population_key 与 population_label 且绝不裸比名次
  assert.match(teachingReport, /buildTeachingStudentReportSummary/)
  assert.match(teachingReport, /population_key/)
  assert.match(teachingReport, /populationKey:/)
  assert.match(teachingReport, /population_label/)
  assert.doesNotMatch(teachingReport, /latest\.grade_score \?\? latest\.score/, '打印页不得混用等级分与原始分')
  assert.doesNotMatch(
    teachingReport,
    /compareComparableValues\(\s*\{\s*value:\s*firstRanked\.rank\s*\}/,
    '打印页不得绕过 comparableKey 直接比较首末名次',
  )

  // 班主任档案：复用共享比较函数、稳定 exam_key 与图B 名次列切换断线
  assert.match(homeroomProfile, /from '@\/lib\/comparable-series'/)
  assert.match(homeroomProfile, /cmp\.direction === 'flat' \? '持平'/)
  assert.match(homeroomProfile, /stableExamKey\(e\)/, 'examMatrix 必须按稳定 exam_key 分组')
  assert.doesNotMatch(homeroomProfile, /examMap\.get\(exam_name\)/, '禁止按裸 exam_name 作为 examMatrix 键')
  assert.match(homeroomProfile, /<TableRow key=\{row\.exam_key\}>/, '明细表行 key 必须用 exam_key')
  assert.match(homeroomProfile, /exam_key: row\.exam_key/, '雷达行 key 必须用 exam_key')
  assert.match(homeroomProfile, /buildHomeroomTotalRankChart/, '图B 必须按 rank_column 分段断线')
  assert.match(homeroomProfile, /名次列切换断线说明/)
})

test('审核 P1 #1：校名次取值列切换（学籍排名 ↔ 年级排名）拒算变化，图B 物理断线并输出说明', () => {
  // 双向切换均拒算变化
  const fwd = cmp.compareYearRankDetails(
    { rank: 10, column: 'xueji_rank', columnLabel: '学籍排名' },
    { rank: 20, column: 'grade_rank', columnLabel: '年级排名' },
  )
  assert.equal(fwd.comparable, false)
  assert.equal(fwd.value, null)
  assert.match(fwd.reason, /学籍排名 → 年级排名/)

  const rev = cmp.compareYearRankDetails(
    { rank: 20, column: 'grade_rank', columnLabel: '年级排名' },
    { rank: 10, column: 'xueji_rank', columnLabel: '学籍排名' },
  )
  assert.equal(rev.comparable, false)
  assert.equal(rev.value, null)
  assert.match(rev.reason, /年级排名 → 学籍排名/)

  // 同列正常计算
  const same = cmp.compareYearRankDetails(
    { rank: 20, column: 'grade_rank' },
    { rank: 15, column: 'grade_rank' },
  )
  assert.equal(same.comparable, true)
  assert.equal(same.value, -5)
  assert.equal(same.text, '前进 5 名')

  // 图B：学籍排名 → 年级排名 → 学籍排名 必须物理拆成 3 段并输出 2 条断线说明
  const switchedMatrix = cmp.buildHomeroomExamMatrix({
    subjects: [],
    totals: [
      {
        total_type: '主三门',
        exams: [
          { exam_key: 'event:1', exam_name: '一模', exam_date: '2026-01-10', grade: 2, score: 250, rank: 10, rank_column: 'xueji_rank' },
          { exam_key: 'event:2', exam_name: '二模', exam_date: '2026-02-10', grade: 2, score: 250, rank: 20, rank_column: 'grade_rank' },
          { exam_key: 'event:3', exam_name: '三模', exam_date: '2026-03-10', grade: 2, score: 255, rank: 12, rank_column: 'xueji_rank' },
        ],
      },
    ],
  })
  const chart = cmp.buildHomeroomTotalRankChart(switchedMatrix, ['主三门'], { academicYearId: 1 })
  const segs = chart.segmentKeysByTotal['主三门']
  assert.equal(segs.length, 3, '两次列切换应拆为 3 条独立线段，绝不跨列连线')
  assert.equal(chart.rows[0][segs[0]], 10)
  assert.equal(chart.rows[1][segs[0]], null)
  assert.equal(chart.rows[1][segs[1]], 20)
  assert.equal(chart.rows[2][segs[1]], null)
  assert.equal(chart.rows[2][segs[2]], 12)
  assert.equal(chart.breakNotices.length, 2)
  assert.match(chart.breakNotices[0].reason, /学籍排名 → 年级排名/)
  assert.match(chart.breakNotices[1].reason, /年级排名 → 学籍排名/)

  // 同列连续考试保持 1 段，不断线
  const sameColMatrix = cmp.buildHomeroomExamMatrix({
    subjects: [],
    totals: [
      {
        total_type: '主三门',
        exams: [
          { exam_key: 'event:1', exam_name: '一模', exam_date: '2026-01-10', grade: 2, score: 250, rank: 10, rank_column: 'xueji_rank' },
          { exam_key: 'event:2', exam_name: '二模', exam_date: '2026-02-10', grade: 2, score: 260, rank: 8, rank_column: 'xueji_rank' },
        ],
      },
    ],
  })
  const sameChart = cmp.buildHomeroomTotalRankChart(sameColMatrix, ['主三门'], { academicYearId: 1 })
  assert.equal(sameChart.segmentKeysByTotal['主三门'].length, 1)
  assert.equal(sameChart.breakNotices.length, 0)
})

test('审核 P1 #2：同名不同事件/不同日期考试不互相覆盖，不拼接不存在的成绩行', () => {
  // 复现场景：两场均名为「月考」，event:101（09-01，250 + 语文 90）与 event:102（10-01，265，无语文）
  const matrix = cmp.buildHomeroomExamMatrix({
    totals: [
      {
        total_type: '主三门',
        exams: [
          { exam_key: 'event:101', exam_name: '月考', exam_date: '2025-09-01', score: 250, rank: 10, rank_column: 'xueji_rank' },
          { exam_key: 'event:102', exam_name: '月考', exam_date: '2025-10-01', score: 265, rank: 6, rank_column: 'xueji_rank' },
        ],
      },
    ],
    subjects: [
      {
        subject: '语文',
        exams: [
          { exam_key: 'event:101', exam_name: '月考', exam_date: '2025-09-01', score: 90, grade_percentile: 0.2 },
        ],
      },
    ],
  })
  assert.equal(matrix.length, 2, '两场同名考试必须保留为两行')
  assert.equal(matrix[0].exam_key, 'event:101')
  assert.equal(matrix[0].exam_date, '2025-09-01')
  assert.equal(matrix[0].totals['主三门'].score, 250)
  assert.equal(matrix[0].subjects['语文'].score, 90)
  assert.equal(matrix[1].exam_key, 'event:102')
  assert.equal(matrix[1].exam_date, '2025-10-01')
  assert.equal(matrix[1].totals['主三门'].score, 265)
  assert.equal(matrix[1].subjects['语文'], undefined, '第二场月考不得拼入第一场的语文成绩')
  assert.notEqual(matrix[0].exam_label, matrix[1].exam_label, '同名考试展示标签应消歧')
  assert.match(matrix[0].exam_label, /09-01/)
  assert.match(matrix[1].exam_label, /10-01/)

  // 旧库无 exam_key 或裸 exam_name 时也按 exam_name|exam_date 稳定分离
  const legacyMatrix = cmp.buildHomeroomExamMatrix({
    totals: [
      {
        total_type: '主三门',
        exams: [
          { exam_key: '月考', exam_name: '月考', exam_date: '2025-09-05', score: 240, rank: 15 },
          { exam_key: null, exam_name: '月考', exam_date: '2025-10-05', score: 255, rank: 11 },
        ],
      },
    ],
    subjects: [],
  })
  assert.equal(legacyMatrix.length, 2)
  assert.equal(legacyMatrix[0].exam_key, 'legacy:月考|2025-09-05')
  assert.equal(legacyMatrix[1].exam_key, 'legacy:月考|2025-10-05')
  assert.equal(legacyMatrix[0].totals['主三门'].score, 240)
  assert.equal(legacyMatrix[1].totals['主三门'].score, 255)
})

test('二轮审核 P1：教学打印报告与学生档案排名同源（群体切换、年级切换拒算进退；同群体正常进退与持平）', () => {
  const baseCtx = {
    academicYearId: 1,
    subject: '物理',
    referenceGroup: 'teaching_class:all',
    populationLabel: '全部所教班',
  }

  // 1) 复现用例：两场均为高二物理、原始分均 78，群体从「全部所教班（2 个班）」第 20/80 切到「全部所教班（1 个班）」第 10/40
  const popSwitchInputs = [
    {
      examKey: 'event:201',
      examName: '一模',
      examDate: '2026-01-10',
      academicYearId: 1,
      grade: 2,
      subject: '物理',
      score: 78,
      gradeScore: 58,
      gradePercentile: null,
      rank: 20,
      rankDenominator: 80,
      populationLabel: '全部所教班（2 个班）',
      classLabel: '高二6班(物理)',
      sourceDomain: 'teaching',
    },
    {
      examKey: 'event:202',
      examName: '二模',
      examDate: '2026-02-10',
      academicYearId: 1,
      grade: 2,
      subject: '物理',
      score: 78,
      gradeScore: 58,
      gradePercentile: null,
      rank: 10,
      rankDenominator: 40,
      populationLabel: '全部所教班（1 个班）',
      classLabel: '高二6班(物理)',
      sourceDomain: 'teaching',
    },
  ]
  const archivePopRank = cmp.buildTeachingStudentRankSeries(popSwitchInputs, { ...baseCtx, grade: 2 })
  const reportPop = cmp.buildTeachingStudentReportSummary(popSwitchInputs, baseCtx)

  // 档案与打印报告同源判不可比，绝不返回「前进 10 名」
  assert.equal(archivePopRank.segmentKeys.length, 2)
  assert.equal(archivePopRank.points[1].adjacentDelta.comparable, false)
  assert.equal(reportPop.rankSummary.delta.comparable, false)
  assert.equal(reportPop.rankSummary.delta.value, null)
  assert.equal(reportPop.rankSummary.delta.direction, null)
  assert.match(reportPop.rankSummary.delta.reason, /参照群体/)
  assert.equal(reportPop.rankSummary.fromComparableKey, archivePopRank.points[0].comparableKey)
  assert.equal(reportPop.rankSummary.toComparableKey, archivePopRank.points[1].comparableKey)
  assert.equal(reportPop.rankSummary.fromValue, 20)
  assert.equal(reportPop.rankSummary.toValue, 10)
  assert.equal(reportPop.rankSummary.fromPopulation, '全部所教班（2 个班）')
  assert.equal(reportPop.rankSummary.toPopulation, '全部所教班（1 个班）')

  // 2) 年级切换（高一 → 高二）：即使群体标签相同，档案与打印报告同样拒算排名进退
  const gradeSwitchInputs = [
    { ...popSwitchInputs[0], grade: 1, populationLabel: '物理1班', rank: 18, rankDenominator: 45 },
    { ...popSwitchInputs[1], grade: 2, populationLabel: '物理1班', rank: 9, rankDenominator: 45 },
  ]
  const archiveGradeRank = cmp.buildTeachingStudentRankSeries(gradeSwitchInputs, { ...baseCtx, grade: null })
  const reportGrade = cmp.buildTeachingStudentReportSummary(gradeSwitchInputs, baseCtx)
  assert.equal(archiveGradeRank.segmentKeys.length, 2)
  assert.equal(archiveGradeRank.points[1].adjacentDelta.comparable, false)
  assert.equal(reportGrade.rankSummary.delta.comparable, false)
  assert.equal(reportGrade.rankSummary.delta.value, null)
  assert.match(reportGrade.rankSummary.delta.reason, /年级变化/)
  assert.equal(reportGrade.rankSummary.fromComparableKey, archiveGradeRank.points[0].comparableKey)
  assert.equal(reportGrade.rankSummary.toComparableKey, archiveGradeRank.points[1].comparableKey)

  // 3) 同群体、同年级正常进步、退步与持平
  const sameImproved = cmp.buildTeachingStudentReportSummary(
    [
      { ...popSwitchInputs[0], rank: 20, rankDenominator: 80, populationLabel: '全部所教班（2 个班）' },
      { ...popSwitchInputs[1], rank: 12, rankDenominator: 79, populationLabel: '全部所教班（2 个班）' },
    ],
    baseCtx,
  )
  assert.equal(sameImproved.rankSummary.delta.comparable, true)
  assert.equal(sameImproved.rankSummary.delta.value, -8)
  assert.equal(sameImproved.rankSummary.delta.direction, 'improved')
  assert.equal(sameImproved.rankSummary.delta.text, '前进 8 名')

  const sameDeclined = cmp.buildTeachingStudentReportSummary(
    [
      { ...popSwitchInputs[0], rank: 12, rankDenominator: 80, populationLabel: '全部所教班（2 个班）' },
      { ...popSwitchInputs[1], rank: 18, rankDenominator: 80, populationLabel: '全部所教班（2 个班）' },
    ],
    baseCtx,
  )
  assert.equal(sameDeclined.rankSummary.delta.comparable, true)
  assert.equal(sameDeclined.rankSummary.delta.value, 6)
  assert.equal(sameDeclined.rankSummary.delta.direction, 'declined')
  assert.equal(sameDeclined.rankSummary.delta.text, '后退 6 名')

  const sameFlat = cmp.buildTeachingStudentReportSummary(
    [
      { ...popSwitchInputs[0], rank: 15, rankDenominator: 80, populationLabel: '全部所教班（2 个班）' },
      { ...popSwitchInputs[1], rank: 15, rankDenominator: 80, populationLabel: '全部所教班（2 个班）' },
    ],
    baseCtx,
  )
  assert.equal(sameFlat.rankSummary.delta.comparable, true)
  assert.equal(sameFlat.rankSummary.delta.value, 0)
  assert.equal(sameFlat.rankSummary.delta.direction, 'flat')
  assert.equal(sameFlat.rankSummary.delta.directionLabel, '持平')
  assert.equal(sameFlat.rankSummary.delta.text, '持平')
})

test('复审补充 1：任课首页全部所教班纳入实际适用班级集合标识（1班→2班与同班数换班断线，同组班实考人数变化正常比较）', () => {
  const exams = [
    { exam_name: '一模', exam_key: 'event:301', exam_date: '2026-03-01', row_count: 40, subjects: ['物理'] },
    { exam_name: '二模', exam_key: 'event:302', exam_date: '2026-04-01', row_count: 80, subjects: ['物理'] },
  ]
  const metaAll = { mode: 'teaching', subject: '物理', scope: { academic_year_id: 1 }, cohort_size: 40, data_revision: 1 }
  const makeStat = (avg, validCount, popKey, classIds, popLabel) => ({
    metadata: metaAll,
    subject: '物理',
    grade: 2,
    avg,
    max: avg + 10,
    min: avg - 10,
    valid_count: validCount,
    missing_count: 0,
    rank_min: 1,
    rank_max: validCount,
    population_key: popKey,
    applicable_class_ids: classIds,
    population_label: popLabel,
    score_basis: 'raw',
    cohort_size: validCount,
  })
  const rawOpt = cmp.buildTeachingDashboardOptions([
    makeStat(80, 40, 'teaching_classes:6', [6], '全部所教班（1 个班）'),
  ]).options.find((o) => o.id === 'subject_avg')

  // 1) 1 个班 40 人均分 80 → 2 个班 80 人均分 90：必须断成 2 段，绝不输出 +10 分
  const oneToTwo = cmp.buildTeachingDashboardSeries(
    exams,
    [
      makeStat(80, 40, 'teaching_classes:6', [6], '全部所教班（1 个班）'),
      makeStat(90, 80, 'teaching_classes:6,8', [6, 8], '全部所教班（2 个班）'),
    ],
    rawOpt,
    { academicYearId: 1, teachingClassId: 'all', subject: '物理', grade: 2 },
  )
  assert.equal(oneToTwo.segmentKeys.length, 2)
  assert.equal(oneToTwo.points[1].adjacentDelta.comparable, false)
  assert.equal(oneToTwo.points[1].adjacentDelta.value, null)
  assert.match(oneToTwo.points[1].adjacentDelta.reason, /参照群体/)

  // 2) 班数相同（均为 1 个班）但班级替换（6班 → 8班）：同样必须断成 2 段且无变化量
  const swappedClass = cmp.buildTeachingDashboardSeries(
    exams,
    [
      makeStat(80, 40, 'teaching_classes:6', [6], '全部所教班（1 个班）'),
      makeStat(90, 40, 'teaching_classes:8', [8], '全部所教班（1 个班）'),
    ],
    rawOpt,
    { academicYearId: 1, teachingClassId: 'all', subject: '物理', grade: 2 },
  )
  assert.equal(swappedClass.segmentKeys.length, 2)
  assert.equal(swappedClass.points[1].adjacentDelta.comparable, false)
  assert.equal(swappedClass.points[1].adjacentDelta.value, null)
  assert.match(swappedClass.points[1].adjacentDelta.reason, /参照群体|筛选范围/)

  // 3) 同一组班级（6班+8班），仅实考人数从 78 变为 80：正常连成 1 段并计算变化量
  const sameClasses = cmp.buildTeachingDashboardSeries(
    exams,
    [
      makeStat(80, 78, 'teaching_classes:6,8', [6, 8], '全部所教班（2 个班）'),
      makeStat(86, 80, 'teaching_classes:6,8', [6, 8], '全部所教班（2 个班）'),
    ],
    rawOpt,
    { academicYearId: 1, teachingClassId: 'all', subject: '物理', grade: 2 },
  )
  assert.equal(sameClasses.segmentKeys.length, 1)
  assert.equal(sameClasses.points[1].adjacentDelta.comparable, true)
  assert.equal(sameClasses.points[1].adjacentDelta.value, 6)
  assert.equal(sameClasses.points[1].adjacentDelta.text, '+6 分')
})

test('复审补充 2：班主任首页年级名次卡标注「本班有名次 N 人」，不误标全校分母且不回退 valid_count', () => {
  const main3Opt = { subject: null, totalType: '主三门' }
  const noteWith40 = cmp.formatHomeroomRankRangeNote(main3Opt, {
    total_type: '主三门',
    rank_min: 100,
    rank_max: 500,
    rank_count: 40,
    valid_count: 42,
  })
  assert.match(noteWith40, /本班有名次 40 人/)
  assert.doesNotMatch(noteWith40, /分母/)

  // 缺少 rank_count 时不回退到 valid_count（42），也不显示分母
  const noteNoRankCount = cmp.formatHomeroomRankRangeNote(main3Opt, {
    total_type: '主三门',
    rank_min: 100,
    rank_max: 500,
    valid_count: 42,
  })
  assert.doesNotMatch(noteNoRankCount, /42/)
  assert.doesNotMatch(noteNoRankCount, /分母/)
  assert.match(noteNoRankCount, /学籍=1取学籍排名/)
})

test('复审补充 3：档案与打印报告纳入稳定 population_key（同班数换班断线无进退；同集合仅实考人数变化正常比较）', () => {
  const ctx = {
    academicYearId: 1,
    grade: 2,
    subject: '物理',
    referenceGroup: 'teaching_class:all',
    populationLabel: '全部所教班',
  }

  // 复现用例：班 1 学生参加两场，第一场集合 teaching_classes:1,4（2 个班，第 2/2 名），
  // 第二场集合 teaching_classes:1,5（同样 2 个班，第 1/2 名），标签均为「全部所教班（2 个班）」
  const swappedInputs = [
    {
      examKey: 'event:401',
      examName: '一模',
      examDate: '2026-03-10',
      academicYearId: 1,
      grade: 2,
      subject: '物理',
      score: 80,
      gradeScore: 58,
      gradePercentile: null,
      rank: 2,
      rankDenominator: 2,
      populationKey: 'teaching_classes:1,4',
      applicableClassIds: [1, 4],
      populationLabel: '全部所教班（2 个班）',
      classLabel: '高二物理1班',
      sourceDomain: 'teaching',
    },
    {
      examKey: 'event:402',
      examName: '二模',
      examDate: '2026-04-10',
      academicYearId: 1,
      grade: 2,
      subject: '物理',
      score: 90,
      gradeScore: 67,
      gradePercentile: null,
      rank: 1,
      rankDenominator: 2,
      populationKey: 'teaching_classes:1,5',
      applicableClassIds: [1, 5],
      populationLabel: '全部所教班（2 个班）',
      classLabel: '高二物理1班',
      sourceDomain: 'teaching',
    },
  ]

  const archiveSwap = cmp.buildTeachingStudentRankSeries(swappedInputs, ctx)
  const reportSwap = cmp.buildTeachingStudentReportSummary(swappedInputs, ctx)
  // 档案物理断线并保留每场原始名次
  assert.equal(archiveSwap.segmentKeys.length, 2)
  assert.equal(archiveSwap.points[0].value, 2)
  assert.equal(archiveSwap.points[1].value, 1)
  assert.equal(archiveSwap.points[1].adjacentDelta.comparable, false)
  assert.equal(archiveSwap.points[1].adjacentDelta.value, null)
  assert.match(archiveSwap.points[1].adjacentDelta.reason, /参照群体|筛选范围/)
  // 打印报告与档案同源判不可比，不输出进退并保留原值
  assert.equal(reportSwap.rankSummary.delta.comparable, false)
  assert.equal(reportSwap.rankSummary.delta.value, null)
  assert.equal(reportSwap.rankSummary.delta.direction, null)
  assert.equal(reportSwap.rankSummary.fromValue, 2)
  assert.equal(reportSwap.rankSummary.toValue, 1)
  assert.equal(reportSwap.rankSummary.fromComparableKey, archiveSwap.points[0].comparableKey)
  assert.equal(reportSwap.rankSummary.toComparableKey, archiveSwap.points[1].comparableKey)
  assert.match(reportSwap.rankSummary.delta.reason, /参照群体|筛选范围/)

  // 同一班级集合（teaching_classes:1,4），仅实考人数从 78 变为 80：档案与报告均正常比较
  const sameSetInputs = [
    { ...swappedInputs[0], rank: 12, rankDenominator: 78, populationKey: 'teaching_classes:1,4', applicableClassIds: [1, 4] },
    { ...swappedInputs[1], rank: 7, rankDenominator: 80, populationKey: 'teaching_classes:1,4', applicableClassIds: [1, 4] },
  ]
  const archiveSame = cmp.buildTeachingStudentRankSeries(sameSetInputs, ctx)
  const reportSame = cmp.buildTeachingStudentReportSummary(sameSetInputs, ctx)
  assert.equal(archiveSame.segmentKeys.length, 1)
  assert.equal(archiveSame.points[1].adjacentDelta.comparable, true)
  assert.equal(archiveSame.points[1].adjacentDelta.value, -5)
  assert.equal(archiveSame.points[1].adjacentDelta.text, '前进 5 名')
  assert.equal(reportSame.rankSummary.delta.comparable, true)
  assert.equal(reportSame.rankSummary.delta.value, -5)
  assert.equal(reportSame.rankSummary.delta.text, '前进 5 名')
})
