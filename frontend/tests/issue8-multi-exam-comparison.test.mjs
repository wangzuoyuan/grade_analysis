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
  assert.match(homeroomHtml, /全学期/)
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

  assert.match(teachingPage, /MultiExamComparisonView/)
  assert.match(teachingPage, /useMultiExamComparisonState/)
  assert.match(teachingPage, /selectedScoreTrend/)
  assert.match(teachingPage, /selectedMetricSeries/)
})
