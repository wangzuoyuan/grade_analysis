/**
 * Issue #8 [B1] 自动化测试：联动多场考试矩阵、雷达图与单科趋势，保留原始单位。
 *
 * 覆盖：
 * 1. 切换 1、2、3、5、全学期和非相邻多场，三视图范围相同且时间有序；
 * 2. 55 等级分映射坐标 50 时提示仍为 55 等级分（C+），不称为年级中位；缺考和未录入不画零点；
 * 3. 班主任与任课双视角、窄屏横向滚动、键盘可达性与返回保留选择（sessionStorage 持久化）；
 * 4. MultiExamComparisonView 独立嵌入视图 SSR 渲染与 HomeroomProfileView / student/[id] 接线契约。
 */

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

  const exports = {}
  moduleCache.set(resolved, exports)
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
    if (id === 'recharts') {
      const rc = nativeRequire(id)
      return {
        ...rc,
        ResponsiveContainer: (props) =>
          React.cloneElement(React.Children.only(props.children), { width: 420, height: 280 }),
      }
    }
    if (id === 'next/link') {
      return {
        __esModule: true,
        default: ({ href, children, ...rest }) =>
          React.createElement('a', { href: String(href), ...rest }, children),
      }
    }
    if (id.startsWith('@/')) {
      return loadTsModule(id.slice(2))
    }
    if (id.startsWith('.')) {
      const target = path.relative(srcRoot, path.resolve(path.dirname(resolved), id))
      return loadTsModule(target)
    }
    return nativeRequire(id)
  })
  return exports
}

const multiExam = loadTsModule('lib/multi-exam-comparison.ts')
const radarMod = loadTsModule('components/students/StudentScoreRadar.tsx')
const viewMod = loadTsModule('components/students/MultiExamComparisonView.tsx')

function createMemoryStorage() {
  const map = new Map()
  return {
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => {
      map.set(k, String(v))
    },
  }
}

/** 构造 7 场合成考试（故意乱序输入，用于检验时间有序与多场切换）。 */
function makeSyntheticExams() {
  const specs = [
    { key: 'event:4', name: '期中考试', date: '2026-11-12', yuwen: [82, 18], wuli: [76, 55], total: [480, 120, 20] },
    { key: 'event:1', name: '入学摸底', date: '2026-09-05', yuwen: [78, 32], wuli: [72, 52], total: [450, 180, 30] },
    { key: 'event:7', name: '期末考试', date: '2027-01-18', yuwen: [88, 12], wuli: [84, 61], total: [512, 75, 12.5] },
    { key: 'event:2', name: '9月月考', date: '2026-09-28', yuwen: [80, 25], wuli: [null, null], total: [462, 155, 26] },
    { key: 'event:5', name: '12月月考', date: '2026-12-08', yuwen: [82, 18], wuli: [79, 58], total: [490, 105, 17.5] },
    { key: 'event:3', name: '10月月考', date: '2026-10-20', yuwen: [79, 28], wuli: [75, 55], total: [470, 140, 23] },
    { key: 'event:6', name: '元旦联考', date: '2027-01-03', yuwen: [85, 15], wuli: null, total: [500, 90, 15] },
  ]
  return specs.map((s) => ({
    exam_key: s.key,
    exam_name: s.name,
    exam_label: s.name,
    exam_date: s.date,
    grade: 2,
    subjects: {
      语文: { present: true, score: s.yuwen[0], grade_score: null, percentile: s.yuwen[1] },
      ...(s.wuli !== null
        ? { 物理: { present: true, score: s.wuli[0], grade_score: s.wuli[1], percentile: null } }
        : {}),
    },
    totals: {
      '3+3': { present: true, score: s.total[0], rank: s.total[1], percentile: s.total[2] },
      '+3': { present: true, score: 171, rank: null, percentile: null },
    },
  }))
}

test('验收 1：切换 1、2、3、5、全学期和非相邻多场，三视图范围完全一致且按时间有序', () => {
  const rawExams = makeSyntheticExams()
  const subjects = ['语文', '物理']

  const checkRange = (preset, customKeys, expectedKeys) => {
    const selected = multiExam.filterSelectedExams(rawExams, preset, customKeys)
    assert.deepEqual(
      selected.map((e) => e.exam_key),
      expectedKeys,
      `preset=${preset} 选中考试应按时间有序`,
    )
    const matrix = multiExam.buildMultiExamMatrix({
      mode: 'homeroom',
      allExams: multiExam.sortExamsChronologically(rawExams),
      selectedExams: selected,
      subjects,
      totalTypes: ['3+3', '+3'],
      academicYearId: 2026,
    })
    const radarRows = viewMod.toRadarExamRows(selected)
    assert.deepEqual(
      matrix[0].cells.map((c) => c.examKey),
      expectedKeys,
      '矩阵列范围与顺序必须与所选考试完全一致',
    )
    assert.deepEqual(
      radarRows.map((r) => r.exam_key),
      expectedKeys,
      '雷达行范围与顺序必须与所选考试完全一致',
    )
  }

  // 默认近 5 场
  checkRange('recent_5', [], ['event:3', 'event:4', 'event:5', 'event:6', 'event:7'])
  // 近 3 场
  checkRange('recent_3', [], ['event:5', 'event:6', 'event:7'])
  // 全学期（7 场）
  checkRange('all', [], ['event:1', 'event:2', 'event:3', 'event:4', 'event:5', 'event:6', 'event:7'])
  // 1 场
  checkRange('custom', ['event:4'], ['event:4'])
  // 2 场（故意逆序传入）
  checkRange('custom', ['event:7', 'event:2'], ['event:2', 'event:7'])
  // 非相邻多场（故意乱序传入 event:7, event:1, event:4）
  checkRange('custom', ['event:7', 'event:1', 'event:4'], ['event:1', 'event:4', 'event:7'])

  // toggleCustomExamKey 至少保留 1 场
  const sorted = multiExam.sortExamsChronologically(rawExams)
  assert.deepEqual(multiExam.toggleCustomExamKey(sorted, ['event:4'], 'event:4'), ['event:4'])
})

test('验收 2：55 等级分映射坐标 50 时提示仍为 55 等级分（C+），不称为年级中位；缺考与未录入不画零点', () => {
  // 55 等级分线性映射到绘图坐标 50
  assert.equal(radarMod.gradeScoreToRadarScore(55), 50)

  const row = {
    exam_key: 'event:4',
    exam_name: '期中考试',
    exam_date: '2026-11-12',
    subjects: {
      语文: { percentile: 18, grade_score: null },
      物理: { percentile: null, grade_score: 55 },
      化学: { percentile: null, grade_score: null, missing_reason: '缺考' },
      // 生物未录入（不在 subjects 中）
    },
    totals: { '3+3': { percentile: 20, rank: 120 } },
  }

  const wuliAxis = { key: '物理', standard: 'grade', hasValue: true }
  const huaxueAxis = { key: '化学', standard: 'grade', hasValue: true }
  const shengwuAxis = { key: '生物', standard: 'grade', hasValue: true }

  const wuliReadout = radarMod.buildAxisReadout(wuliAxis, row)
  assert.equal(wuliReadout.plotCoord, 50)
  assert.equal(wuliReadout.rawLabel, '等级分 55（C+）')
  assert.equal(wuliReadout.gradeTier, 'C+')
  assert.doesNotMatch(wuliReadout.rawLabel, /年级中位/)

  // 缺考返回 null（绝不画 0 点）
  const huaxueReadout = radarMod.buildAxisReadout(huaxueAxis, row)
  assert.equal(radarMod.radarValue(huaxueAxis, row), null)
  assert.equal(huaxueReadout.plotCoord, null)
  assert.equal(huaxueReadout.isMissing, true)
  assert.equal(huaxueReadout.rawLabel, '缺考')

  // 未录入返回 null（绝不画 0 点）
  const shengwuReadout = radarMod.buildAxisReadout(shengwuAxis, row)
  assert.equal(radarMod.radarValue(shengwuAxis, row), null)
  assert.equal(shengwuReadout.plotCoord, null)
  assert.equal(shengwuReadout.isMissing, true)
  assert.equal(shengwuReadout.rawLabel, '未录入')
})

test('矩阵精确读数：分开显示等级分档位与前百分比、严格相邻变化、区分缺考与未录入、双视角单元格回原考次链接', () => {
  const sorted = multiExam.sortExamsChronologically(makeSyntheticExams())
  // 选取全部 7 场：event:2 物理缺考（score=null, grade_score=null），event:6 物理未录入
  const homeroomRows = multiExam.buildMultiExamMatrix({
    mode: 'homeroom',
    allExams: sorted,
    selectedExams: sorted,
    subjects: ['语文', '物理'],
    totalTypes: ['3+3', '+3'],
    academicYearId: 2026,
  })

  const yuwen = homeroomRows.find((r) => r.subject === '语文')
  const wuli = homeroomRows.find((r) => r.subject === '物理')
  const plus3 = homeroomRows.find((r) => r.totalType === '+3')
  assert.ok(yuwen && wuli && plus3)

  // 语文：年级前% 与等级分分开（只有 percentileText，无 gradeScoreText）
  assert.equal(yuwen.cells[0].percentileText, '前 32%')
  assert.equal(yuwen.cells[0].gradeScoreText, null)
  assert.equal(yuwen.cells[0].gradeTierLabel, null)
  // 语文 event:4 (前18%) → event:5 (前18%) 持平
  assert.equal(yuwen.cells[4].adjacentDelta.direction, 'flat')
  assert.equal(yuwen.cells[4].adjacentDelta.text, '持平')

  // 物理：等级分与档位分开展示，无 percentileText
  const wuliExam4 = wuli.cells.find((c) => c.examKey === 'event:4')
  assert.equal(wuliExam4.gradeScoreText, '55 等级分')
  assert.equal(wuliExam4.gradeTierLabel, 'C+')
  assert.equal(wuliExam4.percentileText, null)

  // 物理 event:2 缺考、event:6 未录入，且紧随缺口的 event:3 / event:7 不跨缺口计算相邻变化
  const wuliExam2 = wuli.cells.find((c) => c.examKey === 'event:2')
  const wuliExam3 = wuli.cells.find((c) => c.examKey === 'event:3')
  const wuliExam6 = wuli.cells.find((c) => c.examKey === 'event:6')
  const wuliExam7 = wuli.cells.find((c) => c.examKey === 'event:7')
  assert.equal(wuliExam2.missingReason, '缺考')
  assert.equal(wuliExam3.adjacentDelta.comparable, false)
  assert.equal(wuliExam6.missingReason, '未录入')
  assert.equal(wuliExam7.adjacentDelta.comparable, false)

  // +3 总分无排名
  assert.equal(plus3.cells[0].rankText, '无排名')

  // 班主任单元格回原考次链接
  assert.equal(wuliExam4.href, '/homeroom/scores?exam=event%3A4&academic_year_id=2026')

  // 任课视角单元格回原考次链接
  const teachingRows = multiExam.buildMultiExamMatrix({
    mode: 'teaching',
    allExams: sorted,
    selectedExams: sorted.slice(-3),
    subjects: ['物理'],
  })
  assert.equal(teachingRows[0].cells[0].href, '/teaching/scores?exam=event%3A5')
})

test('验收 3：返回页面保留考试选择与联动状态（sessionStorage 按工作台/学生/学年隔离）', () => {
  const store = createMemoryStorage()
  const keyHomeroom = multiExam.buildMultiExamStorageKey({ mode: 'homeroom', personId: 101, academicYearId: 2026 })
  const keyTeaching = multiExam.buildMultiExamStorageKey({ mode: 'teaching', personId: 101, academicYearId: 2026 })
  const keyOtherStudent = multiExam.buildMultiExamStorageKey({ mode: 'homeroom', personId: 102, academicYearId: 2026 })

  multiExam.saveMultiExamSelection(
    keyHomeroom,
    {
      preset: 'custom',
      customExamKeys: ['event:1', 'event:4', 'event:7'],
      focusedRowKey: 'subject:物理',
      radarMode: 'side_by_side',
      highlightedExamKey: 'event:4',
    },
    store,
  )

  const restored = multiExam.loadMultiExamSelection(keyHomeroom, store)
  assert.deepEqual(restored, {
    preset: 'custom',
    customExamKeys: ['event:1', 'event:4', 'event:7'],
    focusedRowKey: 'subject:物理',
    radarMode: 'side_by_side',
    highlightedExamKey: 'event:4',
  })
  assert.equal(multiExam.loadMultiExamSelection(keyTeaching, store), null, '班主任与任课选择互不污染')
  assert.equal(multiExam.loadMultiExamSelection(keyOtherStudent, store), null, '不同学生选择互不污染')
})

test('SSR 渲染：雷达图支持多场叠加、并排对照、突出单场、触摸读数及反误读声明', () => {
  const rows = [
    {
      exam_key: 'event:4',
      exam_name: '期中考试',
      exam_date: '2026-11-12',
      subjects: {
        语文: { percentile: 18, grade_score: null },
        数学: { percentile: 22, grade_score: null },
        英语: { percentile: 15, grade_score: null },
        物理: { percentile: null, grade_score: 55 },
      },
      totals: { '3+3': { percentile: 20, rank: 120 } },
    },
    {
      exam_key: 'event:7',
      exam_name: '期末考试',
      exam_date: '2027-01-18',
      subjects: {
        语文: { percentile: 12, grade_score: null },
        数学: { percentile: 16, grade_score: null },
        英语: { percentile: 10, grade_score: null },
        物理: { percentile: null, grade_score: 61 },
      },
      totals: { '3+3': { percentile: 12.5, rank: 75 } },
    },
  ]

  const overlayHtml = renderToStaticMarkup(
    React.createElement(radarMod.StudentScoreRadar, {
      rows,
      displayMode: 'overlay',
      highlightedExamKey: 'event:4',
    }),
  )
  assert.match(overlayHtml, /多场叠加/)
  assert.match(overlayHtml, /并排对照/)
  assert.match(overlayHtml, /已突出/)
  assert.match(overlayHtml, /aria-label="雷达原值读数"/)
  assert.match(overlayHtml, /等级分 55（C\+）/)
  assert.match(overlayHtml, /仅为绘图坐标，不代表年级中位；禁止按多边形面积下综合能力结论/)

  const sideBySideHtml = renderToStaticMarkup(
    React.createElement(radarMod.StudentScoreRadar, {
      rows,
      displayMode: 'side_by_side',
    }),
  )
  assert.match(sideBySideHtml, /aria-label="雷达并排对照"/)
  assert.equal((sideBySideHtml.match(/recharts-radar-polygon/g) ?? []).length, 2, '并排对照每场独立渲染一个雷达')
})

test('SSR 渲染：MultiExamComparisonView 独立嵌入视图（班主任 + 任课双视角、固定行列、键盘可达与回原考次）', () => {
  const exams = makeSyntheticExams()

  const homeroomHtml = renderToStaticMarkup(
    React.createElement(viewMod.MultiExamComparisonView, {
      mode: 'homeroom',
      personId: 101,
      academicYearId: 2026,
      exams,
      subjects: ['语文', '物理'],
      totalTypes: ['3+3', '+3'],
    }),
  )
  assert.match(homeroomHtml, /多场考试选择/)
  assert.match(homeroomHtml, /近 3 场/)
  assert.match(homeroomHtml, /近 5 场/)
  assert.match(homeroomHtml, /全学年/)
  assert.match(homeroomHtml, /自选多场/)
  assert.match(homeroomHtml, /历次考试矩阵/)
  assert.match(homeroomHtml, /sticky left-0/)
  assert.match(homeroomHtml, /sticky top-0/)
  assert.match(homeroomHtml, /overflow-auto/)
  assert.match(homeroomHtml, /focus-visible:ring-2/)
  assert.match(homeroomHtml, /\/homeroom\/scores\?exam=event%3A4/)
  assert.match(homeroomHtml, /55 等级分/)
  assert.match(homeroomHtml, /联动单科趋势/)

  const teachingHtml = renderToStaticMarkup(
    React.createElement(viewMod.MultiExamComparisonView, {
      mode: 'teaching',
      personId: 101,
      academicYearId: 2026,
      exams,
      subjects: ['物理'],
    }),
  )
  assert.match(teachingHtml, /\/teaching\/scores\?exam=event%3A4/)
  assert.match(teachingHtml, /未录入/)
})

test('双视角接线契约：HomeroomProfileView 与 student/[id] 均接入独立嵌入视图并同步三视图范围', () => {
  const homeroomView = readFileSync(path.join(srcRoot, 'components/students/HomeroomProfileView.tsx'), 'utf8')
  const teachingPage = readFileSync(path.join(srcRoot, 'app/student/[id]/page.tsx'), 'utf8')

  assert.match(homeroomView, /MultiExamComparisonView/)
  assert.match(homeroomView, /useMultiExamComparisonState/)
  assert.match(homeroomView, /selectedExamMatrix/)
  assert.match(homeroomView, /buildHomeroomTotalRankChart\(selectedExamMatrix/)
  assert.match(homeroomView, /syncHiddenSubjectsOnFocusChange/)
  assert.match(homeroomView, /listTerms\(effectiveAcademicYearId\)/)

  assert.match(teachingPage, /MultiExamComparisonView/)
  assert.match(teachingPage, /useMultiExamComparisonState/)
  assert.match(teachingPage, /selectedScoreTrend/)
  assert.match(teachingPage, /selectedMetricSeries/)
  assert.match(teachingPage, /listTerms\(academicYearId\)/)
})

test('Codex 审核回归 P2 #1：班主任自定义雷达插槽透传共享对比状态（聚焦/模式/突出/回调）', () => {
  const homeroomView = readFileSync(path.join(srcRoot, 'components/students/HomeroomProfileView.tsx'), 'utf8')
  assert.match(
    homeroomView,
    /renderRadarSlot=\{\(ctx\) => \([\s\S]*?<StudentScoreRadar[\s\S]*?subjectStandards=\{allRadarStandards\}[\s\S]*?displayMode=\{ctx\.radarMode\}[\s\S]*?onDisplayModeChange=\{ctx\.setRadarMode\}[\s\S]*?highlightedExamKey=\{ctx\.highlightedExamKey\}[\s\S]*?onHighlightExamChange=\{ctx\.setHighlightedExamKey\}[\s\S]*?focusedAxis=\{ctx\.focusedSubject\}[\s\S]*?onAxisSelect=\{\(axisKey\) => ctx\.setFocusedSubject\(axisKey\)\}/,
    '班主任雷达插槽必须透传共享对比状态及稳定口径',
  )
})

test('Codex 审核回归 P2 #2：任课多科趋势为缺失考次保留占位点，不跨未录入考次连线', () => {
  const teachingPage = readFileSync(path.join(srcRoot, 'app/student/[id]/page.tsx'), 'utf8')
  assert.match(teachingPage, /comparisonState\.selectedExams\.map<TeachingArchiveExamInput>/)
  assert.match(teachingPage, /score: null,\s*gradeScore: null,\s*gradeLabel: null,\s*gradePercentile: null/)
})

test('Codex 审核回归 P2 #3：筛选考试子集时雷达轴单位按完整考试集合锁定不跳变', () => {
  const allRows = [
    {
      exam_key: 'e1',
      exam_name: '10月考',
      exam_date: '2026-10-15',
      subjects: { 物理: { percentile: 20, grade_score: null } },
      totals: {},
    },
    {
      exam_key: 'e2',
      exam_name: '期中考',
      exam_date: '2026-11-15',
      subjects: { 物理: { percentile: null, grade_score: 55 } },
      totals: {},
    },
  ]
  const standards = radarMod.resolveRadarSubjectStandards(allRows)
  assert.equal(standards['物理'], 'grade')

  // 即使只选中 e1（只有 percentile 无 grade_score），传入完整集合口径后物理仍保持等级分轴且缺失，不跳变为前 20%
  const subsetHtml = renderToStaticMarkup(
    React.createElement(radarMod.StudentScoreRadar, {
      rows: [allRows[0]],
      subjectStandards: standards,
    }),
  )
  assert.doesNotMatch(subsetHtml, /前 20%/, '不得在取消勾选含等级分的考试后把轴单位跳变为年级前%')
  assert.match(subsetHtml, /暂无可画雷达的成绩数据/)
})

test('Codex 审核回归 P2 #4：矩阵相邻变化比较键纳入每场年级，跨年级拒算进退', () => {
  const crossGradeExams = [
    {
      exam_key: 'g2-1',
      exam_name: '高二期末',
      exam_label: '高二期末',
      exam_date: '2026-06-28',
      grade: 2,
      subjects: { 语文: { present: true, score: 80, grade_score: null, percentile: 30 } },
      totals: { 主三门: { present: true, score: 240, rank: 100, percentile: 30 } },
    },
    {
      exam_key: 'g3-1',
      exam_name: '高三摸底',
      exam_label: '高三摸底',
      exam_date: '2026-09-05',
      grade: 3,
      subjects: { 语文: { present: true, score: 88, grade_score: null, percentile: 20 } },
      totals: { 主三门: { present: true, score: 260, rank: 80, percentile: 20 } },
    },
  ]
  const rows = multiExam.buildMultiExamMatrix({
    mode: 'homeroom',
    allExams: crossGradeExams,
    selectedExams: crossGradeExams,
    subjects: ['语文'],
    totalTypes: ['主三门'],
    academicYearId: 2026,
  })
  const yuwenDelta = rows.find((r) => r.subject === '语文').cells[1].adjacentDelta
  const totalDelta = rows.find((r) => r.totalType === '主三门').cells[1].adjacentDelta
  assert.equal(yuwenDelta.comparable, false, '跨年级学科行必须拒算相邻变化')
  assert.match(yuwenDelta.reason, /年级变化/)
  assert.equal(totalDelta.comparable, false, '跨年级总分行必须拒算相邻变化')
  assert.match(totalDelta.reason, /年级变化/)
})

test('复审回归 P2 #1：任课趋势图保留同名不同日考试的 disambiguated exam_label（如 周测 (09-01) / 周测 (09-02)）', () => {
  const cmpMod = loadTsModule('lib/comparable-series.ts')
  const rawExams = cmpMod.disambiguateExamLabels([
    { exam_key: 'event:1', exam_name: '周测', exam_date: '2026-09-01' },
    { exam_key: 'event:2', exam_name: '周测', exam_date: '2026-09-02' },
  ])
  assert.deepEqual(
    rawExams.map((e) => e.exam_label),
    ['周测 (09-01)', '周测 (09-02)'],
  )

  const option = cmpMod.buildTeachingStudentMetricOptions(
    rawExams.map((e, idx) => ({
      examKey: e.exam_key,
      examName: e.exam_label,
      examDate: e.exam_date,
      academicYearId: 1,
      grade: 2,
      subject: '物理',
      score: 80 + idx * 5,
      gradeScore: 55 + idx * 3,
      gradeLabel: idx === 0 ? 'C+' : 'B-',
      gradePercentile: null,
      xuejiRank: null,
      rank: null,
      rankDenominator: null,
      rankRule: null,
      populationKey: null,
      applicableClassIds: null,
      populationLabel: null,
      classLabel: null,
      sourceDomain: 'teaching',
    })),
    { grade: 2, subject: '物理' },
  )[0]

  const series = cmpMod.buildTeachingStudentSeries(
    rawExams.map((e, idx) => ({
      examKey: e.exam_key,
      examName: e.exam_label,
      examDate: e.exam_date,
      academicYearId: 1,
      grade: 2,
      subject: '物理',
      score: 80 + idx * 5,
      gradeScore: 55 + idx * 3,
      gradeLabel: idx === 0 ? 'C+' : 'B-',
      gradePercentile: null,
      xuejiRank: null,
      rank: null,
      rankDenominator: null,
      rankRule: null,
      populationKey: null,
      applicableClassIds: null,
      populationLabel: null,
      classLabel: null,
      sourceDomain: 'teaching',
    })),
    option,
    { academicYearId: 1, grade: 2, subject: '物理', referenceGroup: 'teaching_class:1', populationLabel: '当前教学班' },
  )
  assert.deepEqual(
    series.chartRows.map((r) => r.exam),
    ['周测 (09-01)', '周测 (09-02)'],
    'chartRows.exam 必须携带带日期的去重标签，横轴与悬停可区分同名不同日考试',
  )

  const teachingPage = readFileSync(path.join(srcRoot, 'app/student/[id]/page.tsx'), 'utf8')
  assert.match(teachingPage, /examName: exam\.exam_label/, '任课趋势输入须映射到 exam.exam_label')
})

test('复审回归 P2 #2：班主任图A1/图A2 按可比键分段，跨年级保留两个有效点但不跨段连线', () => {
  const crossGrade = [
    {
      exam_key: 'g1',
      exam_label: '高一期末',
      grade: 1,
      subjects: {
        数学: { percentile: 20, grade_score: null },
        物理: { percentile: null, grade_score: 55 },
      },
    },
    {
      exam_key: 'g2',
      exam_label: '高二摸底',
      grade: 2,
      subjects: {
        数学: { percentile: 40, grade_score: null },
        物理: { percentile: null, grade_score: 61 },
      },
    },
  ]

  const pctChart = multiExam.buildHomeroomSubjectTrendChart(crossGrade, ['数学'], 'percent_rank', { academicYearId: 1 })
  assert.equal(pctChart.segmentKeysBySubject['数学'].length, 2, '跨年级年级前%必须拆为 2 段，物理断线')
  const [pctSeg0, pctSeg1] = pctChart.segmentKeysBySubject['数学']
  assert.equal(pctChart.rows[0][pctSeg0], 20)
  assert.equal(pctChart.rows[0][pctSeg1], null)
  assert.equal(pctChart.rows[1][pctSeg0], null)
  assert.equal(pctChart.rows[1][pctSeg1], 40)

  const gradeChart = multiExam.buildHomeroomSubjectTrendChart(crossGrade, ['物理'], 'grade_score', { academicYearId: 1 })
  assert.equal(gradeChart.segmentKeysBySubject['物理'].length, 2, '跨年级等级分必须拆为 2 段，物理断线')
  const [gSeg0, gSeg1] = gradeChart.segmentKeysBySubject['物理']
  assert.equal(gradeChart.rows[0][gSeg0], 55)
  assert.equal(gradeChart.rows[0][gSeg1], null)
  assert.equal(gradeChart.rows[1][gSeg0], null)
  assert.equal(gradeChart.rows[1][gSeg1], 61)

  const homeroomView = readFileSync(path.join(srcRoot, 'components/students/HomeroomProfileView.tsx'), 'utf8')
  assert.match(homeroomView, /buildHomeroomSubjectTrendChart\(selectedExamMatrix, percentileSubjects, 'percent_rank'/)
  assert.match(homeroomView, /buildHomeroomSubjectTrendChart\(selectedExamMatrix, gradeSubjects, 'grade_score'/)
})

test('审核回归 P1：叠加雷达悬停按当前轴列出全部可见考次与突出标记，切换突出或隐藏第一场后读数仍准确对应', () => {
  const rows = [
    {
      exam_key: 'event:1',
      exam_name: '第一次月考',
      exam_date: '2026-09-20',
      subjects: { 语文: { percentile: 80, grade_score: null } },
      totals: {},
    },
    {
      exam_key: 'event:2',
      exam_name: '第二次月考',
      exam_date: '2026-10-20',
      subjects: { 语文: { percentile: 10, grade_score: null } },
      totals: {},
    },
  ]
  const axes = [{ key: '语文', standard: 'percentile', hasValue: true }]

  // 叠加两场、突出第二场、悬停语文轴：第二场置顶标「已突出」且两场均显示各自真实前%
  const tooltipHighlighted2 = renderToStaticMarkup(
    React.createElement(radarMod.RadarTooltipContent, {
      active: true,
      label: '语文',
      payload: [
        { dataKey: 'event:1', payload: { axis: '语文' } },
        { dataKey: 'event:2', payload: { axis: '语文' } },
      ],
      rows,
      axes,
      highlightedExamKey: 'event:2',
      hiddenExams: new Set(),
    }),
  )
  assert.match(tooltipHighlighted2, /第二次月考[\s\S]*已突出[\s\S]*前 10%/)
  assert.match(tooltipHighlighted2, /第一次月考[\s\S]*前 80%/)
  assert.ok(
    tooltipHighlighted2.indexOf('第二次月考') < tooltipHighlighted2.indexOf('第一次月考'),
    '突出场次应置顶显示',
  )

  // 切换突出到第一场
  const resHighlight1 = radarMod.buildRadarTooltipEntries({
    hoveredAxisKey: '语文',
    payloadDataKeys: ['event:1', 'event:2'],
    rows,
    axes,
    highlightedExamKey: 'event:1',
    hiddenExams: new Set(),
  })
  assert.equal(resHighlight1.entries[0].examKey, 'event:1')
  assert.equal(resHighlight1.entries[0].isHighlighted, true)
  assert.equal(resHighlight1.entries[0].readout.rawLabel, '前 80%')

  // 隐藏第一场后，悬停只保留第二场的前 10%，绝不残留第一场
  const tooltipHidden1 = renderToStaticMarkup(
    React.createElement(radarMod.RadarTooltipContent, {
      active: true,
      label: '语文',
      payload: [
        { dataKey: 'event:1', payload: { axis: '语文' } },
        { dataKey: 'event:2', payload: { axis: '语文' } },
      ],
      rows,
      axes,
      highlightedExamKey: 'event:2',
      hiddenExams: new Set(['event:1']),
    }),
  )
  assert.doesNotMatch(tooltipHidden1, /第一次月考/)
  assert.doesNotMatch(tooltipHidden1, /前 80%/)
  assert.match(tooltipHidden1, /第二次月考[\s\S]*前 10%/)
})

test('审核回归 P2 #1：班主任单科模式点击新学科跟随切换唯一曲线，多科模式点击已隐藏学科仅恢复该科', () => {
  const allSubjects = ['语文', '数学', '英语', '物理']

  // 单科模式（仅看语文）→ 点击矩阵中的「数学」→ 唯一可见曲线切换为数学，语文被隐藏
  const afterSoloSwitch = multiExam.syncHiddenSubjectsOnFocusChange({
    allSubjects,
    prevHidden: new Set(['数学', '英语', '物理']),
    soloMode: true,
    nextFocused: '数学',
  })
  assert.deepEqual(
    allSubjects.filter((s) => !afterSoloSwitch.has(s)),
    ['数学'],
    '单科模式下点击新学科后，唯一可见学科应为数学',
  )

  // 多科模式（用户手动隐藏了数学和物理）→ 点击矩阵中的「数学」→ 恢复数学显示，物理仍保持隐藏
  const afterMultiSwitch = multiExam.syncHiddenSubjectsOnFocusChange({
    allSubjects,
    prevHidden: new Set(['数学', '物理']),
    soloMode: false,
    nextFocused: '数学',
  })
  assert.equal(afterMultiSwitch.has('数学'), false, '多科模式点击已隐藏学科应恢复显示')
  assert.equal(afterMultiSwitch.has('物理'), true, '其余图例隐藏状态应保留')
  assert.deepEqual(
    allSubjects.filter((s) => !afterMultiSwitch.has(s)),
    ['语文', '数学', '英语'],
  )
})

test('审核回归 P2 #2：同学年上下学期按所选学期过滤考试，未选学期明确标「全学年」，选定学期标「全学期」', () => {
  const term1 = { id: 1, name: '第一学期', start_date: '2026-09-01', end_date: '2027-01-31', is_shared_term: true }
  const term2 = { id: 2, name: '第二学期', start_date: '2027-02-15', end_date: '2027-07-15', is_shared_term: true }
  const yearExams = [
    { exam_key: 't1-1', exam_name: '上学期期中', exam_label: '上学期期中', exam_date: '2026-11-10', subjects: { 语文: { present: true, score: 85, grade_score: null, percentile: 20 } }, totals: {} },
    { exam_key: 't1-2', exam_name: '上学期期末', exam_label: '上学期期末', exam_date: '2027-01-15', subjects: { 语文: { present: true, score: 88, grade_score: null, percentile: 15 } }, totals: {} },
    { exam_key: 't2-1', exam_name: '下学期期中', exam_label: '下学期期中', exam_date: '2027-04-20', subjects: { 语文: { present: true, score: 90, grade_score: null, percentile: 12 } }, totals: {} },
    { exam_key: 't2-2', exam_name: '下学期期末', exam_label: '下学期期末', exam_date: '2027-06-28', subjects: { 语文: { present: true, score: 92, grade_score: null, percentile: 10 } }, totals: {} },
  ]

  assert.equal(multiExam.allRangePresetLabel(null), '全学年')
  assert.equal(multiExam.allRangePresetLabel(term1), '全学期')

  const onlyTerm1 = multiExam.filterExamsByTerm(yearExams, term1)
  const onlyTerm2 = multiExam.filterExamsByTerm(yearExams, term2)
  assert.deepEqual(onlyTerm1.map((e) => e.exam_key), ['t1-1', 't1-2'])
  assert.deepEqual(onlyTerm2.map((e) => e.exam_key), ['t2-1', 't2-2'])

  // 未选学期 SSR 展示「全学年」与「未选学期 · 全学年」
  const noTermHtml = renderToStaticMarkup(
    React.createElement(viewMod.MultiExamComparisonView, {
      mode: 'homeroom',
      personId: 101,
      academicYearId: 1,
      exams: yearExams,
      subjects: ['语文'],
      terms: [term1, term2],
      activeTerm: null,
      onSelectTerm: () => {},
    }),
  )
  assert.match(noTermHtml, /未选学期 · 全学年/)
  assert.match(noTermHtml, />全学年</)
  assert.match(noTermHtml, /上学期期中/)
  assert.match(noTermHtml, /下学期期末/)

  // 选定第一学期 SSR 仅展示上学期 2 场且按钮显示「全学期」
  const term1Html = renderToStaticMarkup(
    React.createElement(viewMod.MultiExamComparisonView, {
      mode: 'homeroom',
      personId: 101,
      academicYearId: 1,
      exams: yearExams,
      subjects: ['语文'],
      terms: [term1, term2],
      activeTerm: term1,
      onSelectTerm: () => {},
    }),
  )
  assert.match(term1Html, /学期：第一学期/)
  assert.match(term1Html, />全学期</)
  assert.match(term1Html, /上学期期中/)
  assert.match(term1Html, /上学期期末/)
  assert.doesNotMatch(term1Html, /下学期期中/)
  assert.doesNotMatch(term1Html, /下学期期末/)

  // 选定第二学期 SSR 仅展示下学期 2 场
  const term2Html = renderToStaticMarkup(
    React.createElement(viewMod.MultiExamComparisonView, {
      mode: 'teaching',
      personId: 201,
      academicYearId: 1,
      exams: yearExams,
      subjects: ['语文'],
      terms: [term1, term2],
      activeTerm: term2,
      onSelectTerm: () => {},
    }),
  )
  assert.match(term2Html, /学期：第二学期/)
  assert.match(term2Html, /下学期期中/)
  assert.match(term2Html, /下学期期末/)
  assert.doesNotMatch(term2Html, /上学期期中/)
  assert.doesNotMatch(term2Html, /上学期期末/)
})
