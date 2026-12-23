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

  // WorkspaceDataDashboard 不再混连 totals[0] 与 average(subjects)
  assert.match(dashboard, /buildHomeroomDashboardSeries/)
  assert.match(dashboard, /buildTeachingDashboardSeries/)
  assert.match(dashboard, /saveRememberedMetric/)
  assert.match(dashboard, /断线与缺口说明/)
  assert.doesNotMatch(dashboard, /stats\.totals\[0\]\?\.avg \?\? average/, '不得再把 totals[0] 与单科均分混连')

  // 教学学生档案：显式指标切换 + 记忆 + 断线说明 + 排名溯源，不再使用 metricValue 混算等级分与原始分
  assert.match(teachingArchive, /buildTeachingStudentMetricOptions/)
  assert.match(teachingArchive, /buildTeachingStudentSeries/)
  assert.match(teachingArchive, /buildTeachingStudentRankSeries/)
  assert.match(teachingArchive, /formatRankProvenance/)
  assert.match(teachingArchive, /缺指标 \/ 换口径断线说明/)
  assert.doesNotMatch(teachingArchive, /safeNum\(point\.grade_score\) \?\? safeNum\(point\.score\)/, '不得再混用等级分与原始分')

  // 教学打印页：不再混用 grade_score ?? score，且名次持平用共享比较函数
  assert.match(teachingReport, /compareComparableValues/)
  assert.doesNotMatch(teachingReport, /latest\.grade_score \?\? latest\.score/, '打印页不得混用等级分与原始分')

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
