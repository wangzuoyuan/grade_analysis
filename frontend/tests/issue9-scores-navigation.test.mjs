// Issue #9 [B2] 成绩分析导航收敛、分段与筛选、返回位置与旧深链自动化测试。

import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import ts from 'typescript'

const navSrc = readFileSync(new URL('../src/components/scores/scores-navigation.ts', import.meta.url), 'utf8')
const homeroomSrc = readFileSync(new URL('../src/components/scores/HomeroomScores.tsx', import.meta.url), 'utf8')
const teachingSrc = readFileSync(new URL('../src/components/scores/TeachingScores.tsx', import.meta.url), 'utf8')
const teachingDetailsSrc = readFileSync(new URL('../src/components/scores/TeachingStudentDetails.tsx', import.meta.url), 'utf8')
const pairedSrc = readFileSync(new URL('../src/components/scores/PairedComparePanel.tsx', import.meta.url), 'utf8')
const redirectSrc = readFileSync(new URL('../src/components/LegacyWorkspaceRedirect.tsx', import.meta.url), 'utf8')

function loadNavModule() {
  const { outputText } = ts.transpileModule(navSrc, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  })
  const mod = { exports: {} }
  const fn = new Function('exports', 'module', outputText)
  fn(mod.exports, mod)
  return mod.exports
}

const nav = loadNavModule()

test('班主任成绩页收敛为 4 个主入口，且完整映射旧 7 页签深链', () => {
  assert.deepEqual([...nav.HOMEROOM_PRIMARY_TABS], ['students', 'distribution', 'compare', 'followup'])
  assert.deepEqual(nav.resolveLegacyHomeroomTab('averages'), { tab: 'compare' })
  assert.deepEqual(nav.resolveLegacyHomeroomTab('bands'), {
    tab: 'distribution',
    distSource: 'official',
    distSection: 'bands',
  })
  assert.deepEqual(nav.resolveLegacyHomeroomTab('duanwei'), {
    tab: 'distribution',
    distSource: 'class',
    distSection: 'bands',
  })
  assert.deepEqual(nav.resolveLegacyHomeroomTab('frequency'), {
    tab: 'distribution',
    distSection: 'frequency',
  })
  assert.deepEqual(nav.resolveLegacyHomeroomTab('range'), {
    tab: 'distribution',
    distSection: 'range',
  })
  assert.deepEqual(nav.resolveLegacyHomeroomTab('focus'), { tab: 'followup' })
  assert.equal(nav.resolveLegacyHomeroomTab('unknown_legacy'), null)
  assert.equal(nav.resolveLegacyHomeroomTab(null), null)
})

test('默认入口规则：有成绩默认学生，仅官方质量表默认对比，无数据回退学生', () => {
  assert.equal(
    nav.resolveDefaultHomeroomTab({ hasStudents: true, hasClassAverages: true }),
    'students',
  )
  assert.equal(
    nav.resolveDefaultHomeroomTab({ hasStudents: true, hasClassAverages: false }),
    'students',
  )
  assert.equal(
    nav.resolveDefaultHomeroomTab({ hasStudents: false, hasClassAverages: true }),
    'compare',
  )
  assert.equal(
    nav.resolveDefaultHomeroomTab({ hasStudents: false, hasClassAverages: false }),
    'students',
  )
})

test('常用区间预设覆盖排名（含 81–399 其他有名次）、前百分比与等级分', () => {
  const rankPresets = nav.rangePresetsForKind('total_rank', {
    high_score_max: 80,
    critical_min: 400,
    critical_max: 500,
    weak_min: 501,
  })
  assert.ok(rankPresets.some((p) => p.min === 1 && p.max === 80), '包含前 80 名')
  assert.ok(rankPresets.some((p) => p.min === 81 && p.max === 399), '包含未覆盖的 81–399 名')
  assert.ok(rankPresets.some((p) => p.min === 400 && p.max === 500), '包含 400–500 临界段')
  assert.ok(rankPresets.some((p) => p.min === 501), '包含 501 名以后')

  const pctPresets = nav.rangePresetsForKind('subject_percentile')
  assert.ok(pctPresets.some((p) => p.min === 0 && p.max === 20), '包含前 20%')

  const gradePresets = nav.rangePresetsForKind('subject_grade_score')
  const byId = Object.fromEntries(gradePresets.map((p) => [p.id, p]))
  assert.deepEqual([byId['grade-a'].min, byId['grade-a'].max], [67, 70], 'A+/A 对应 67–70')
  assert.deepEqual([byId['grade-bplus'].min, byId['grade-bplus'].max], [64, 70], 'B+ 以上对应 64–70')
  assert.deepEqual([byId['grade-b'].min, byId['grade-b'].max], [58, 64], 'B 段对应 B+/B/B-（58–64）')
  assert.deepEqual([byId['grade-c'].min, byId['grade-c'].max], [49, 55], 'C 段对应 C+/C/C-（49–55）')
  assert.deepEqual([byId['grade-de'].min, byId['grade-de'].max], [40, 46], 'D/E 段对应 D+/D/E（40–46）')
})

test('分数段标签按实际满分适配 150 分卷与 100 分卷', () => {
  assert.equal(nav.formatScoreBandLabel(140, null, 150), '[140, 150]')
  assert.equal(nav.formatScoreBandLabel(130, 140, 150), '[130, 140)')
  assert.equal(nav.formatScoreBandLabel(90, null, 100), '[90, 100]')
  assert.equal(nav.formatScoreBandLabel(90, null, null), '[90, +∞)')
})

test('班主任成绩页：4 入口导航、学校原表/本班现算切换、返回位置、导出一致与 B3 插槽', () => {
  assert.match(homeroomSrc, /<TabsTrigger value="students"[^>]*>学生<\/TabsTrigger>/)
  assert.match(homeroomSrc, /<TabsTrigger value="distribution"[^>]*>分布<\/TabsTrigger>/)
  assert.match(homeroomSrc, /<TabsTrigger value="compare"[^>]*>对比<\/TabsTrigger>/)
  assert.match(homeroomSrc, /<TabsTrigger value="followup"[^>]*>跟进<\/TabsTrigger>/)
  assert.match(homeroomSrc, /aria-label="学校原表与本班现算切换"/)
  assert.match(homeroomSrc, /返回原分布位置/)
  assert.match(homeroomSrc, /buildHomeroomStudentsCsv\(visibleStudents/)
  assert.match(homeroomSrc, /data-person-id=\{key\}/)
  assert.match(homeroomSrc, /data-slot="homeroom-followup-b3-slot"/)
  assert.match(homeroomSrc, /缺考数/)
  assert.match(homeroomSrc, /高级查询（完整矩阵 \/ 首末散点 \/ 首末差）/)
  assert.match(homeroomSrc, /<PairedComparePanel/)
})

test('教学成绩页：固定上下文、分数段点击筛人、共享快筛、导出一致、返回原行与 D2 小题插槽', () => {
  assert.match(teachingSrc, /data-slot="teaching-item-analysis-entry"/)
  assert.match(teachingSrc, /返回原分数段/)
  assert.match(teachingSrc, /常用区间：/)
  assert.match(teachingSrc, /const rowsToExport = filteredStudents \?\? students/)
  assert.match(teachingSrc, /saveScoresState\('teaching'/)
  assert.match(teachingSrc, /loadScoresState\('teaching'/)
  assert.match(teachingDetailsSrc, /data-person-id=\{pid\}/)
  assert.match(teachingDetailsSrc, /focusedPersonId === pid/)
})

test('两次考试对比组件展示参与对比人数、未计入人数、小样本、各段变化与对比组内名次变化', () => {
  assert.match(pairedSrc, /参与对比人数/)
  assert.match(pairedSrc, /未计入 \{String\(data\.excluded_count\)\} 人/)
  assert.match(pairedSrc, /column_mismatch_count/)
  assert.match(pairedSrc, /examAOptions/)
  assert.match(pairedSrc, /examBOptions/)
  assert.match(pairedSrc, /个人成绩变化的中位数/)
  assert.match(pairedSrc, /两次考试各自中位数/)
  assert.match(pairedSrc, /按前一次成绩分层变化/)
  assert.match(pairedSrc, /对比组内名次变化/)
  assert.match(pairedSrc, /不代表成绩没进步/)
  assert.doesNotMatch(pairedSrc, /班内名次|班内排名|两场都考|只考前一次|只考后一次/)
  assert.match(pairedSrc, /onSelectStudent\(String\(s\.person_id\), examB\)/)
  assert.match(homeroomSrc, /resolvePairedStudentJump\(/)
  assert.match(homeroomSrc, /if \(restore\.exam != null && studentsLoadedExam !== restore\.exam\) return/)
})

test('两次考试对比默认配对与下拉过滤防止倒序选择（P1 回归）', () => {
  const exams = [
    { exam_key: 'e3', exam_name: '期末', exam_date: '2025-12-20' },
    { exam_key: 'e2', exam_name: '期中', exam_date: '2025-11-15' },
    { exam_key: 'e1', exam_name: '月考', exam_date: '2025-10-10' },
    { exam_key: 'e_nodate', exam_name: '补录考', exam_date: null },
  ]
  // 顶栏在最新场（期末）→ 前一次=期中、后一次=期末
  assert.deepEqual(nav.resolveDefaultPairedExams(exams.slice(0, 3), 'e3'), { examA: 'e2', examB: 'e3' })
  // 顶栏在中间场（期中）→ 前一次=月考、后一次=期中
  assert.deepEqual(nav.resolveDefaultPairedExams(exams.slice(0, 3), 'e2'), { examA: 'e1', examB: 'e2' })
  // 顶栏在最早场（月考）→ 自动正向配对为「前一次=月考、后一次=期中」，绝不倒序成「期末→月考」
  assert.deepEqual(nav.resolveDefaultPairedExams(exams.slice(0, 3), 'e1'), { examA: 'e1', examB: 'e2' })

  // 下拉过滤：当前前一次=期中(11-15)、后一次=期末(12-20)
  // 前一次候选排除期末（及任何更晚考试）；后一次候选排除月考（早于期中）和期中本身；无日期场仍保留供核对
  const filtered = nav.filterPairedExamOptions(exams, 'e2', 'e3')
  assert.deepEqual(filtered.examAOptions.map((e) => e.exam_key), ['e2', 'e1', 'e_nodate'])
  assert.deepEqual(filtered.examBOptions.map((e) => e.exam_key), ['e3', 'e_nodate'])

  // 倒序检测：期末(12-20) 作为前一次、月考(10-10) 作为后一次 → true
  assert.equal(nav.isReversePairedExamOrder(exams, 'e3', 'e1'), true)
  assert.equal(nav.isReversePairedExamOrder(exams, 'e1', 'e3'), false)
  assert.equal(nav.isReversePairedExamOrder(exams, 'e_nodate', 'e1'), false)
  // 已知不同日期不允许互换（防止把正向配对倒置）
  assert.equal(nav.pairedExamOrderUncertainty(exams, 'e2', 'e3'), null)
  assert.equal(nav.canSwapPairedExams(exams, 'e2', 'e3'), false)
  assert.deepEqual(nav.swapPairedExams(exams, 'e2', 'e3'), { examA: 'e2', examB: 'e3' })
})

test('两次考试对比：同日考试与缺日期考试的默认配对、可选项、顺序提示与一键互换（复审 P1/P2 回归）', () => {
  // P1：只有两场同日考试，按「上午考、下午考」传入，顶栏选上午考或下午考均保持 上午考 → 下午考，并允许一键互换
  const sameDay = [
    { exam_key: 'am', exam_name: '上午考', exam_date: '2025-11-15' },
    { exam_key: 'pm', exam_name: '下午考', exam_date: '2025-11-15' },
  ]
  const defaultAm = nav.resolveDefaultPairedExams(sameDay, 'am')
  assert.deepEqual(defaultAm, { examA: 'am', examB: 'pm' })
  assert.deepEqual(nav.resolveDefaultPairedExams(sameDay, 'pm'), { examA: 'am', examB: 'pm' })
  assert.equal(nav.isReversePairedExamOrder(sameDay, 'pm', 'am'), false)
  assert.equal(nav.pairedExamOrderUncertainty(sameDay, defaultAm.examA, defaultAm.examB), 'same_day')
  assert.equal(nav.canSwapPairedExams(sameDay, defaultAm.examA, defaultAm.examB), true)

  // 验证实际可选项（互不重复）及交换后同时更新 A、B 与可选项
  const optsBefore = nav.filterPairedExamOptions(sameDay, defaultAm.examA, defaultAm.examB)
  assert.deepEqual(optsBefore.examAOptions.map((e) => e.exam_key), ['am'])
  assert.deepEqual(optsBefore.examBOptions.map((e) => e.exam_key), ['pm'])

  const swapped = nav.swapPairedExams(sameDay, defaultAm.examA, defaultAm.examB)
  assert.deepEqual(swapped, { examA: 'pm', examB: 'am' })
  const optsAfter = nav.filterPairedExamOptions(sameDay, swapped.examA, swapped.examB)
  assert.deepEqual(optsAfter.examAOptions.map((e) => e.exam_key), ['pm'])
  assert.deepEqual(optsAfter.examBOptions.map((e) => e.exam_key), ['am'])
  assert.deepEqual(nav.swapPairedExams(sameDay, swapped.examA, swapped.examB), { examA: 'am', examB: 'pm' })

  // 仅两场且一场缺日期：可一键互换并标 missing_date
  const oneDatedOneUndated = [
    { exam_key: 'm1', exam_name: '月考', exam_date: '2025-12-10' },
    { exam_key: 'makeup', exam_name: '补录', exam_date: null },
  ]
  const pairMissing = nav.resolveDefaultPairedExams(oneDatedOneUndated, 'm1')
  assert.deepEqual(pairMissing, { examA: 'makeup', examB: 'm1' })
  assert.equal(nav.pairedExamOrderUncertainty(oneDatedOneUndated, pairMissing.examA, pairMissing.examB), 'missing_date')
  assert.equal(nav.canSwapPairedExams(oneDatedOneUndated, pairMissing.examA, pairMissing.examB), true)
  assert.deepEqual(nav.swapPairedExams(oneDatedOneUndated, pairMissing.examA, pairMissing.examB), { examA: 'm1', examB: 'makeup' })

  // P2：三场混合「期末(12-20)、月考(12-10)、补录(日期未知)」，顶栏选月考应配「月考 → 期末」，不优先拿无日期补录充当更早场
  const mixedThree = [
    { exam_key: 'final', exam_name: '期末', exam_date: '2025-12-20' },
    { exam_key: 'monthly', exam_name: '月考', exam_date: '2025-12-10' },
    { exam_key: 'makeup', exam_name: '补录', exam_date: null },
  ]
  const mixedPair = nav.resolveDefaultPairedExams(mixedThree, 'monthly')
  assert.deepEqual(mixedPair, { examA: 'monthly', examB: 'final' })
  assert.equal(nav.canSwapPairedExams(mixedThree, mixedPair.examA, mixedPair.examB), false)
  // 缺日期的补录场仍保留在下拉中供教师手动选择
  const mixedOpts = nav.filterPairedExamOptions(mixedThree, mixedPair.examA, mixedPair.examB)
  assert.deepEqual(mixedOpts.examAOptions.map((e) => e.exam_key), ['monthly', 'makeup'])
  assert.deepEqual(mixedOpts.examBOptions.map((e) => e.exam_key), ['final', 'makeup'])

  // 四场混合：最早有日期场优先匹配最邻近的更晚有日期场（期中，而非期末或补录）
  const mixedFour = [
    { exam_key: 'final', exam_name: '期末', exam_date: '2025-12-20' },
    { exam_key: 'midterm', exam_name: '期中', exam_date: '2025-11-15' },
    { exam_key: 'monthly', exam_name: '月考', exam_date: '2025-10-10' },
    { exam_key: 'makeup', exam_name: '补录', exam_date: null },
  ]
  assert.deepEqual(nav.resolveDefaultPairedExams(mixedFour, 'monthly'), { examA: 'monthly', examB: 'midterm' })

  // 面板接线：接入一键互换按钮与同日/缺日期两类顺序提示
  assert.match(pairedSrc, /swapPairedExams/)
  assert.match(pairedSrc, /canSwapPairedExams/)
  assert.match(pairedSrc, /pairedExamOrderUncertainty/)
  assert.match(pairedSrc, /互换两场/)
  assert.match(pairedSrc, /两场考试日期相同/)
  assert.match(pairedSrc, /所选考试缺少日期信息/)
})

test('配对表点击姓名切换至目标考次并清除不适用的分段筛选（三场考试场景）', () => {
  // 场景 1：顶栏在「期末」，配对区选「月考 → 期中」，即使无分段筛选也必须切换到「期中」
  const jumpDifferentExam = nav.resolvePairedStudentJump({
    personId: '10',
    targetExamKey: 'event:midterm',
    currentExam: 'event:final',
    activeBandFilter: null,
  })
  assert.equal(jumpDifferentExam.nextExam, 'event:midterm')
  assert.equal(jumpDifferentExam.examChanged, true)
  assert.equal(jumpDifferentExam.nextFilter, null)

  // 场景 2：同考次但原分段筛选不包含目标学生 -> 清空原分段筛选
  const jumpExcludedByFilter = nav.resolvePairedStudentJump({
    personId: '10',
    targetExamKey: 'event:midterm',
    currentExam: 'event:midterm',
    activeBandFilter: { label: '高分段', personIds: ['1', '2'], sourceTab: 'distribution' },
  })
  assert.equal(jumpExcludedByFilter.examChanged, false)
  assert.equal(jumpExcludedByFilter.filterCleared, true)
  assert.equal(jumpExcludedByFilter.nextFilter, null)

  // 场景 3：切到不同考次且存在旧分段筛选（即使含相同 personId） -> 必须清空旧考次筛选
  const jumpCrossExamWithFilter = nav.resolvePairedStudentJump({
    personId: '10',
    targetExamKey: 'event:midterm',
    currentExam: 'event:final',
    activeBandFilter: { label: '期末高分段', personIds: ['10'], sourceTab: 'distribution' },
  })
  assert.equal(jumpCrossExamWithFilter.examChanged, true)
  assert.equal(jumpCrossExamWithFilter.filterCleared, true)
  assert.equal(jumpCrossExamWithFilter.nextFilter, null)
})

test('作用域切换清理旧筛选且带 ?tab= 深链返回时恢复与历史记录绑定', () => {
  assert.match(teachingSrc, /if \(!saved\) \{\s*setActiveBandFilter\(null\)/)
  assert.match(homeroomSrc, /if \(isScoresHistoryReturn\(saved\) && saved\)/)
  assert.match(homeroomSrc, /markScoresHistoryReturn\(\)/)
  assert.match(teachingSrc, /markScoresHistoryReturn\(\)/)
  assert.match(teachingSrc, /isScoresHistoryReturn\(saved\)/)
  assert.match(homeroomSrc, /if \(!saved\) \{\s*setActiveBandFilter\(null\)/)
  assert.match(homeroomSrc, /if \(!savedMatchesChosen\) \{/)
  assert.match(teachingSrc, /if \(!savedMatchesChosen\) \{/)
  assert.match(teachingSrc, /const isElectiveGradeSubject =/)
  assert.match(teachingSrc, /const isCore = isBaseSubject/)
  assert.match(teachingSrc, /examGrade !== 1 && !isCore/)
  assert.match(homeroomSrc, /s\.first_last_delta != null/)
  // 教学侧筛选统一持久化（含清除、返回原分数段、改选常用区间）
  assert.match(teachingSrc, /function updateTeachingBandFilter\(/)
  assert.match(teachingSrc, /updateTeachingBandFilter\(null, \{ scrollY: targetY \}\)/)
  assert.match(teachingSrc, /onClick=\{\(\) => updateTeachingBandFilter\(null\)\}/)
})

test('isScoresHistoryReturn 仅在后退回到离开时的浏览器历史条目时生效', () => {
  const prevWindow = globalThis.window
  const fakeHistory = {
    state: null,
    replaceState(next) {
      this.state = next
    },
  }
  globalThis.window = { history: fakeHistory }
  try {
    const key = nav.markScoresHistoryReturn()
    assert.ok(key && typeof key === 'string', '应写入历史恢复锚点键')
    const saved = { exam: 'examB', returnHistoryKey: key, activeBandFilter: { label: '90+', personIds: ['1'], sourceTab: 'bands' } }

    // 路径 1：按浏览器后退回到离开时的同一历史条目 -> 允许恢复 B 与筛选
    assert.equal(nav.isScoresHistoryReturn(saved), true)

    // 路径 2：从学生档案主动打开 ?exam=B 新链接（新历史条目，无锚点键） -> 禁止覆盖目标考次
    fakeHistory.state = null
    assert.equal(nav.isScoresHistoryReturn(saved), false)
  } finally {
    globalThis.window = prevWindow
  }
})

test('旧深链重定向保留非 ws 查询参数（如 ?tab= 与 ?exam=）', () => {
  assert.match(redirectSrc, /if \(key !== 'ws'\) forwarded\.append\(key, value\)/)
})

test('行政班去除全局分数开关，配对对比沿用明细的选科判断', () => {
  assert.doesNotMatch(homeroomSrc, /分数口径|scoreBasis|ScoreBasis/)
  assert.match(homeroomSrc, /subjects=\{studentGroups\}/)
  assert.match(pairedSrc, /if \(paired\) \{\s*opts.push\(\{ value: .subject_grade:/)
})
