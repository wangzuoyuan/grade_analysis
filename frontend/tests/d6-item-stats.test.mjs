/**
 * D6 (#22) 前端测试：
 * 1) applyItemStatsFilters 纯函数数学对齐（单题/多题加权、筛选重算、整组防重计、未知满分不算失分）
 * 2) 组件契约（本地重算不调模型、个人明细侧栏插槽 data-slot、无错因臆断、导出参数对齐）
 */
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import ts from 'typescript'
import vm from 'node:vm'

const API_SRC = readFileSync(new URL('../src/lib/item-stats-api.ts', import.meta.url), 'utf8')
const WORKSPACE_SRC = readFileSync(
  new URL('../src/components/scores/ItemStatsWorkspace.tsx', import.meta.url),
  'utf8',
)
const DRAWER_SRC = readFileSync(
  new URL('../src/components/scores/StudentItemDetailDrawer.tsx', import.meta.url),
  'utf8',
)
const PANEL_SRC = readFileSync(
  new URL('../src/components/scores/TeachingItemAnalysisPanel.tsx', import.meta.url),
  'utf8',
)

const TRANSPILED_API = ts.transpileModule(API_SRC, {
  compilerOptions: {
    module: ts.ModuleKind.CommonJS,
    target: ts.ScriptTarget.ES2020,
    esModuleInterop: true,
  },
}).outputText

function loadApiModule() {
  const mod = { exports: {} }
  vm.runInNewContext(TRANSPILED_API, {
    exports: mod.exports,
    module: mod,
    URLSearchParams,
    document: { createElement: () => ({ click() {}, remove() {} }), body: { appendChild() {} } },
    Number,
    String,
    Object,
    Array,
    Math,
    Map,
    Set,
    Boolean,
    JSON,
    Promise,
  })
  return mod.exports
}

function makeSampleStats() {
  return {
    paper_version: {
      id: 1,
      exam_event_id: 1,
      exam_name: '合成物理期中',
      exam_date: '2026-11-20',
      subject: '物理',
      paper_variant: 'main',
      version_no: 1,
      status: 'confirmed',
      paper_max: 14,
      paper_max_source: 'rubric',
      revision_counter: 2,
      stats_stale: false,
    },
    cache: {
      hit: true,
      scope_key: 'classes:1,2',
      revision_counter: 2,
      computed_at: '2026-11-21T00:00:00',
      stats_stale_cleared: false,
    },
    available_classes: [
      { teaching_class_id: 1, class_label: '物理1班', class_import_id: 1, filename: 'c1.xlsx', imported_at: null },
      { teaching_class_id: 2, class_label: '物理2班', class_import_id: 2, filename: 'c2.xlsx', imported_at: null },
    ],
    selected_class_ids: [1, 2],
    unimported_requested_class_ids: [],
    unimported_requested_class_labels: [],
    filter_options: { primary_kps: ['牛顿定律', '动量守恒'], question_types: ['选择', '计算'], scoring_modes: ['regular', 'optional', 'bonus', 'excluded'] },
    summary: {
      expected_status: 'confirmed',
      student_count: 3,
      unit_count: 3,
      counted_unit_count: 2,
      effective_paper_max: 14,
      total_numerator: 24,
      total_denominator: 42,
      weighted_score_rate: 0.5714,
      total_loss: 18,
      valid_cell_count: 6,
      zero_cell_count: 1,
      absent_cell_count: 0,
      unrecorded_cell_count: 0,
      optional_unselected_cell_count: 0,
      pending_verification_cell_count: 0,
      unknown_max_unit_count: 1,
      group_whole_unit_count: 1,
      bonus_summary: { unit_count: 0, total_numerator: null, total_denominator: null, weighted_score_rate: null },
      disclaimer: '仅呈现经核实的客观得分、分值证据与作答事实，不根据失分推断具体错因。',
    },
    units: [
      {
        unit_id: 'q1',
        unit_kind: 'item',
        scoring_item_id: 1,
        item_id: 'q1',
        group_key: null,
        group_label: null,
        member_item_ids: [],
        member_labels: [],
        label: '第1题',
        question_no: '1',
        sub_no: null,
        paper_path: 'p1/Q1',
        page_label: 'p1',
        question_type: '选择',
        scoring_mode: 'regular',
        scoring_mode_label: '必做',
        review_status: 'confirmed',
        max_points: 6,
        max_points_source: 'paper',
        max_points_source_label: '卷面',
        max_points_evidence: 'p1',
        reference_answer: 'A',
        primary_kp: '牛顿定律',
        secondary_kps: [],
        counted_in_total: true,
        rate_status: 'ready',
        rate_reason: null,
        confirm_seq: 1,
        has_answer_col: true,
        expected_count: 3,
        valid_count: 3,
        coverage_ratio: 1,
        real_score_sum: 12,
        max_denominator: 18,
        score_rate: 0.6667,
        total_loss: 6,
        avg_score: 4,
        max_observed: 6,
        min_observed: 0,
        zero_count: 1,
        partial_count: 0,
        full_count: 2,
        lost_student_count: 1,
        absent_count: 0,
        unrecorded_count: 0,
        optional_unselected_count: 0,
        pending_verification_count: 0,
        excluded_reasons: [],
        answer_distribution: [],
      },
      {
        unit_id: 'group:g1',
        unit_kind: 'group_whole',
        scoring_item_id: null,
        item_id: null,
        group_key: 'g1',
        group_label: '第17题',
        member_item_ids: ['g1_1'],
        member_labels: ['17(1)'],
        label: '第17题',
        question_no: '17',
        sub_no: null,
        paper_path: 'p3/Q17',
        page_label: 'p3',
        question_type: '计算',
        scoring_mode: 'regular',
        scoring_mode_label: '必做',
        review_status: 'confirmed',
        max_points: 8,
        max_points_source: 'rubric',
        max_points_source_label: '评分细则',
        max_points_evidence: 'p3',
        reference_answer: null,
        primary_kp: '动量守恒',
        secondary_kps: [],
        counted_in_total: true,
        rate_status: 'ready',
        rate_reason: null,
        confirm_seq: 1,
        has_answer_col: false,
        expected_count: 3,
        valid_count: 2,
        coverage_ratio: 0.6667,
        real_score_sum: 12,
        max_denominator: 16,
        score_rate: 0.75,
        total_loss: 4,
        avg_score: 6,
        max_observed: 8,
        min_observed: 4,
        zero_count: 0,
        partial_count: 1,
        full_count: 1,
        lost_student_count: 1,
        absent_count: 1,
        unrecorded_count: 0,
        optional_unselected_count: 0,
        pending_verification_count: 0,
        excluded_reasons: [],
        answer_distribution: [],
      },
      {
        unit_id: 'g1_1',
        unit_kind: 'item',
        scoring_item_id: 2,
        item_id: 'g1_1',
        group_key: 'g1',
        group_label: '第17题',
        member_item_ids: [],
        member_labels: [],
        label: '17(1)',
        question_no: '17',
        sub_no: '1',
        paper_path: 'p3/Q17',
        page_label: 'p3',
        question_type: '计算',
        scoring_mode: 'regular',
        scoring_mode_label: '必做',
        review_status: 'confirmed',
        max_points: null,
        max_points_source: 'unknown',
        max_points_source_label: '未知',
        max_points_evidence: null,
        reference_answer: null,
        primary_kp: '动量守恒',
        secondary_kps: [],
        counted_in_total: false,
        rate_status: 'group_only',
        rate_reason: '仅知整题满分',
        confirm_seq: 1,
        has_answer_col: false,
        expected_count: 3,
        valid_count: 2,
        coverage_ratio: 0.6667,
        real_score_sum: 6,
        max_denominator: null,
        score_rate: null,
        total_loss: null,
        avg_score: 3,
        max_observed: 4,
        min_observed: 2,
        zero_count: 0,
        partial_count: null,
        full_count: null,
        lost_student_count: null,
        absent_count: 1,
        unrecorded_count: 0,
        optional_unselected_count: 0,
        pending_verification_count: 0,
        excluded_reasons: [],
        answer_distribution: [],
      },
    ],
    groups: [],
    class_comparison: [],
    matrix: {
      unit_ids: ['q1', 'group:g1', 'g1_1'],
      students: [
        {
          student_key: 'c1:p1', identity_id: 1, teaching_class_id: 1, class_label: '物理1班',
          student_name: '合成甲', student_id_text: '01', match_status: 'matched', row_status: 'committed',
          in_roster: true, is_held: false, check_notes: [], reported_total: 14,
          cells: {
            q1: { status: 'valid', status_label: '实考', score: 6, raw_answer: 'A', category: 'full', loss: 0, is_lost: false, reason: null },
            'group:g1': { status: 'valid', status_label: '实考', score: 8, raw_answer: null, category: 'full', loss: 0, is_lost: false, reason: null },
            g1_1: { status: 'valid', status_label: '实考', score: 4, raw_answer: null, category: 'indeterminable', loss: null, is_lost: false, reason: null },
          },
        },
        {
          student_key: 'c1:p2', identity_id: 2, teaching_class_id: 1, class_label: '物理1班',
          student_name: '合成乙', student_id_text: '02', match_status: 'matched', row_status: 'committed',
          in_roster: true, is_held: false, check_notes: [], reported_total: 4,
          cells: {
            q1: { status: 'valid', status_label: '实考', score: 0, raw_answer: 'B', category: 'zero', loss: 6, is_lost: true, reason: '实考零分（计入分母）' },
            'group:g1': { status: 'valid', status_label: '实考', score: 4, raw_answer: null, category: 'group_loss', loss: 4, is_lost: true, reason: null },
            g1_1: { status: 'valid', status_label: '实考', score: 2, raw_answer: null, category: 'indeterminable', loss: null, is_lost: false, reason: null },
          },
        },
        {
          student_key: 'c2:p3', identity_id: 3, teaching_class_id: 2, class_label: '物理2班',
          student_name: '合成丙', student_id_text: '03', match_status: 'matched', row_status: 'committed',
          in_roster: true, is_held: false, check_notes: [], reported_total: 6,
          cells: {
            q1: { status: 'valid', status_label: '实考', score: 6, raw_answer: 'A', category: 'full', loss: 0, is_lost: false, reason: null },
            'group:g1': { status: 'absent', status_label: '缺考', score: null, raw_answer: null, category: 'indeterminable', loss: null, is_lost: false, reason: '缺考' },
            g1_1: { status: 'absent', status_label: '缺考', score: null, raw_answer: null, category: 'indeterminable', loss: null, is_lost: false, reason: '缺考' },
          },
        },
      ],
    },
    disclaimer: '仅呈现经核实的客观得分、分值证据与作答事实，不根据失分推断具体错因。',
  }
}

test('applyItemStatsFilters: 分子分母与学生/讲评表联动一致且防重计/不算未知满分', () => {
  const { applyItemStatsFilters, EMPTY_ITEM_STATS_FILTERS } = loadApiModule()
  const base = makeSampleStats()

  // 仅看物理1班（2 人）：q1=(6+0)/(6*2)=6/12, group:g1=(8+4)/(8*2)=12/16, g1_1 不计入总分 → 18/28
  const c1Only = applyItemStatsFilters(base, { ...EMPTY_ITEM_STATS_FILTERS, teachingClassIds: [1] })
  assert.equal(c1Only.summary.student_count, 2)
  assert.equal(c1Only.summary.total_numerator, 18)
  assert.equal(c1Only.summary.total_denominator, 28)
  assert.equal(c1Only.summary.weighted_score_rate, Math.round((18 / 28) * 10000) / 10000)
  const g1Child = c1Only.units.find((u) => u.unit_id === 'g1_1')
  assert.equal(g1Child.score_rate, null)
  assert.equal(g1Child.total_loss, null)

  // 筛选有失分学生（仅合成乙）：q1=0/6, group:g1=4/8 → 4/14
  const lossOnly = applyItemStatsFilters(base, { ...EMPTY_ITEM_STATS_FILTERS, studentFilter: 'has_loss' })
  assert.equal(lossOnly.matrix.students.length, 1)
  assert.equal(lossOnly.matrix.students[0].student_name, '合成乙')
  assert.equal(lossOnly.summary.total_numerator, 4)
  assert.equal(lossOnly.summary.total_denominator, 14)

  // 筛选含实考零分学生（仅合成乙）
  const zeroOnly = applyItemStatsFilters(base, { ...EMPTY_ITEM_STATS_FILTERS, studentFilter: 'has_zero' })
  assert.equal(zeroOnly.matrix.students.length, 1)
  assert.equal(zeroOnly.matrix.students[0].student_name, '合成乙')
})

test('导出 URL 携带与界面一致的筛选参数', () => {
  const { buildPaperItemExportUrl, EMPTY_ITEM_STATS_FILTERS } = loadApiModule()
  const url = buildPaperItemExportUrl({
    paperVersionId: 7,
    kind: 'matrix',
    academicYearId: 2,
    filters: {
      ...EMPTY_ITEM_STATS_FILTERS,
      teachingClassIds: [1, 3],
      primaryKp: '动量守恒',
      studentFilter: 'has_loss',
      onlyConfirmed: true,
    },
  })
  assert.match(url, /\/papers\/7\/export\?/)
  assert.match(url, /kind=matrix/)
  assert.match(url, /teaching_class_ids=1%2C3/)
  assert.match(url, /only_confirmed=true/)
  assert.match(url, /student_filter=has_loss/)
})

test('UI 契约：工作台挂载、个人明细侧栏插槽、本地重算不调模型且无错因臆断', () => {
  assert.match(PANEL_SRC, /<ItemStatsWorkspace/, '小题分析页必须挂载 ItemStatsWorkspace')
  assert.match(DRAWER_SRC, /data-slot="student-item-detail-slot"/, '必须交付个人侧栏插槽给 E1')
  assert.match(WORKSPACE_SRC, /纯本地计算（不调用模型）/)
  assert.match(WORKSPACE_SRC, /导出讲评表 CSV/)
  assert.match(WORKSPACE_SRC, /导出矩阵 CSV/)
  for (const bad of ['粗心', '概念不清', '计算错误', '审题失误']) {
    assert.ok(!DRAWER_SRC.includes(bad), `个人明细不得臆断错因：${bad}`)
    assert.ok(!WORKSPACE_SRC.includes(bad), `工作台不得臆断错因：${bad}`)
  }
})


test('PR #47 审核 P2：班级与得分率分段联合筛选时先按班级重算单题得分率，再应用分段（与后端导出一致）', () => {
  const { applyItemStatsFilters, EMPTY_ITEM_STATS_FILTERS } = loadApiModule()
  const base = makeSampleStats()
  // 全样本 q1 得分率 = (6+0+6)/18 = 66.67%（medium），但仅物理 1 班时 q1 = (6+0)/12 = 50%（low）
  const class1Low = applyItemStatsFilters(base, {
    ...EMPTY_ITEM_STATS_FILTERS,
    teachingClassIds: [1],
    rateBand: 'low',
  })
  assert.deepEqual(
    class1Low.units.map((u) => u.unit_id),
    ['q1'],
    '物理 1 班下 q1 得分率为 50%（<60%），必须命中 low 分段',
  )
  assert.equal(class1Low.summary.total_numerator, 6)
  assert.equal(class1Low.summary.total_denominator, 12)
  assert.equal(class1Low.summary.weighted_score_rate, 0.5)
})

test('PR #47 审核 P2：核对页确认/修订/撤销与重载后均递增 nonce 触发统计工作台刷新', () => {
  for (const fnName of [
    'handleConfirmItems',
    'handleConfirmGroup',
    'handleConfirmPaperMax',
    'handleConfirmPaper',
    'handleUnconfirm',
  ]) {
    const start = PANEL_SRC.indexOf(`async function ${fnName}(`)
    assert.ok(start >= 0, `缺少 ${fnName}`)
    const slice = PANEL_SRC.slice(start, start + 1200)
    assert.match(slice, /setNonce\(\(n\) => n \+ 1\)/, `${fnName} 成功后必须递增 nonce 刷新 ItemStatsWorkspace`)
  }
})
