import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import ts from 'typescript'
import vm from 'node:vm'

const helperSrc = readFileSync(new URL('../src/lib/attention-queue.ts', import.meta.url), 'utf8')
const compiled = ts.transpileModule(helperSrc, {
  compilerOptions: { module: ts.ModuleKind.CommonJS },
}).outputText
const mod = { exports: {} }
vm.runInNewContext(compiled, { exports: mod.exports, module: mod })
const {
  ATTENTION_QUEUE_BUCKETS,
  buildTargetReviewPatch,
  filterAttentionQueueItems,
  formatOriginBadge,
  outcomeStatusLabel,
  reconcileQueueCounts,
  selectDefaultTargetMetric,
} = mod.exports

test('B3 (#10): attention-queue helper filters buckets, distinguishes manual vs system, and reconciles counts', () => {
  assert.deepEqual(
    Array.from(ATTENTION_QUEUE_BUCKETS, (b) => b.key),
    ['due_ready', 'due_pending', 'new_check', 'praise_worthy'],
  )

  const sampleQueue = {
    calc_version: 'b3-queue-v1',
    mode: 'homeroom',
    as_of: '2026-12-24',
    anchor_exam: null,
    exams: [],
    buckets: {
      due_ready: { person_count: 1, record_count: 1 },
      due_pending: { person_count: 1, record_count: 1 },
      new_check: { person_count: 2, record_count: 3 },
      praise_worthy: { person_count: 1, record_count: 1 },
    },
    totals: {
      person_count: 3,
      record_count: 6,
      open_follow_up_records: 2,
      due_follow_up_records: 2,
      manual_person_count: 1,
      deferred_person_count: 0,
    },
    items: [
      {
        person_id: 1,
        name: '合成甲',
        in_current_roster: true,
        buckets: ['due_ready', 'due_pending', 'new_check'],
        origin: 'system',
        is_manual_added: false,
        manual_queue_state: null,
        sources: [],
        follow_up_summary: { open_record_count: 2, due_record_count: 2, due_ready_count: 1, due_pending_count: 1, records: [] },
      },
      {
        person_id: 2,
        name: '合成丙',
        in_current_roster: true,
        buckets: ['new_check'],
        origin: 'manual',
        is_manual_added: true,
        manual_queue_state: { state: 'manual', defer_until: null, reason: '手动补选', updated_at: null },
        sources: [],
        follow_up_summary: { open_record_count: 0, due_record_count: 0, due_ready_count: 0, due_pending_count: 0, records: [] },
      },
      {
        person_id: 3,
        name: '合成乙',
        in_current_roster: true,
        buckets: ['praise_worthy'],
        origin: 'system',
        is_manual_added: false,
        manual_queue_state: null,
        sources: [],
        follow_up_summary: { open_record_count: 0, due_record_count: 0, due_ready_count: 0, due_pending_count: 0, records: [] },
      },
    ],
  }

  const rec = reconcileQueueCounts(sampleQueue)
  assert.equal(rec.ok, true)
  assert.equal(rec.mismatches.length, 0)
  assert.deepEqual(
    Array.from(filterAttentionQueueItems(sampleQueue.items, 'due_ready'), (i) => i.person_id),
    [1],
  )
  assert.deepEqual(
    Array.from(filterAttentionQueueItems(sampleQueue.items, 'new_check', 'manual'), (i) => i.person_id),
    [2],
  )
  assert.equal(formatOriginBadge(sampleQueue.items[1]).label, '教师手动补选')
  assert.equal(formatOriginBadge(sampleQueue.items[0]).label, '系统推荐')
  assert.equal(outcomeStatusLabel('classroom_observed'), '课堂证据已登记')
})

test('B3 (#10): both homeroom and teaching dashboards wire UnifiedAttentionQueue with B6 feedback slot', () => {
  const queueUi = readFileSync(new URL('../src/components/dashboard/UnifiedAttentionQueue.tsx', import.meta.url), 'utf8')
  const homeroomPage = readFileSync(new URL('../src/app/homeroom/page.tsx', import.meta.url), 'utf8')
  const teachingCard = readFileSync(new URL('../src/components/dashboard/TeachingAttention.tsx', import.meta.url), 'utf8')

  assert.match(homeroomPage, /HomeroomUnifiedAttentionQueue/)
  assert.match(teachingCard, /UnifiedAttentionQueue/)
  assert.match(queueUi, /renderFeedbackSlot/)
  assert.match(queueUi, /data-feedback-slot/)
  assert.match(queueUi, /手动补选/)
  assert.match(queueUi, /记录表扬/)
  assert.match(queueUi, /按目标记录结果 \/ 课堂证据/)
})

test('B3 (#10): fixed-anchor review defaults to exam_anchor, renders fixed two-exam headers, preserves improved students, and shows incomparable actions', () => {
  const researchView = readFileSync(new URL('../src/components/research/ResearchView.tsx', import.meta.url), 'utf8')
  const focusResults = readFileSync(new URL('../src/components/research/FocusResults.tsx', import.meta.url), 'utf8')
  const teachingResearchPage = readFileSync(new URL('../src/app/teaching/research/page.tsx', import.meta.url), 'utf8')

  assert.match(researchView, /useState\('exam_anchor'\)/)
  assert.match(researchView, /TEACHING_COHORTS_ENDPOINT/)
  assert.match(teachingResearchPage, /ResearchView/)
  assert.match(focusResults, /data-testid="fixed-header-from"/)
  assert.match(focusResults, /data-testid="fixed-header-to"/)
  assert.match(focusResults, /已改善 · 固定起点保留/)
  assert.match(focusResults, /student\.recommended_action/)
})

test('PR #34 P1 #4: selectDefaultTargetMetric chooses only metrics present in current grade catalog', () => {
  const grade2Physics = [{ value: 'subject_grade:物理', label: '物理等级分' }]
  assert.equal(selectDefaultTargetMetric(grade2Physics, 'teaching', '物理'), 'subject_grade:物理')

  const grade1Physics = [{ value: 'subject:物理', label: '物理（年级前百分位）' }]
  assert.equal(selectDefaultTargetMetric(grade1Physics, 'teaching', '物理'), 'subject:物理')

  const homeroomCatalog = [
    { value: 'subject:数学', label: '数学' },
    { value: 'total:主三门', label: '主三门总分名次' },
  ]
  assert.equal(selectDefaultTargetMetric(homeroomCatalog, 'homeroom'), 'total:主三门')
  assert.equal(selectDefaultTargetMetric([], 'teaching', '物理'), null)
})

test('PR #34 P1 #5: buildTargetReviewPatch preserves untouched historical evidence_date and omits date when empty', () => {
  const patch = buildTargetReviewPatch(
    [
      {
        metric: 'total:主三门',
        status: 'done',
        outcome_status: 'classroom_observed',
        result_note: '历史记录',
        classroom_evidence: '11月课堂板演',
        original: {
          status: 'done',
          outcome_status: 'classroom_observed',
          result_note: '历史记录',
          classroom_evidence: '11月课堂板演',
          evidence_date: '2026-11-24',
        },
      },
      {
        metric: 'subject:数学',
        status: 'open',
        outcome_status: 'classroom_observed',
        result_note: '今日补写数学结果',
        classroom_evidence: '',
        original: {
          status: 'open',
          outcome_status: '',
          result_note: '',
          classroom_evidence: '',
          evidence_date: null,
        },
      },
      {
        metric: 'subject:英语',
        status: 'open',
        outcome_status: '',
        result_note: '',
        classroom_evidence: '',
        original: {
          status: 'open',
          outcome_status: '',
          result_note: '',
          classroom_evidence: '',
          evidence_date: null,
        },
      },
    ],
    '2026-12-24',
  )

  assert.equal(patch[0].metric, 'total:主三门')
  assert.equal(patch[0].status, 'done')
  assert.equal('evidence_date' in patch[0], false)

  assert.equal(patch[1].metric, 'subject:数学')
  assert.equal(patch[1].result_note, '今日补写数学结果')
  assert.equal(patch[1].evidence_date, '2026-12-24')

  assert.equal(patch[2].metric, 'subject:英语')
  assert.equal('evidence_date' in patch[2], false)
})

test('PR #34 P2 #6: UnifiedAttentionQueue resolves default bound/visible classes and distinguishes roster errors from empty roster', () => {
  const queueUi = readFileSync(new URL('../src/components/dashboard/UnifiedAttentionQueue.tsx', import.meta.url), 'utf8')

  assert.match(queueUi, /fetchClasses\(ayId\)/)
  assert.match(queueUi, /catalog\.homeroom\?\.class_id/)
  assert.match(queueUi, /rosterError/)
  assert.match(queueUi, /学生名册加载失败/)
})

test('PR #34 R2 P1 #3: ResearchView uses unique exam_key values and dated labels for same-name exams', () => {
  const researchView = readFileSync(new URL('../src/components/research/ResearchView.tsx', import.meta.url), 'utf8')
  assert.match(researchView, /function examValueKey/)
  assert.match(researchView, /function examDisplayLabel/)
  assert.match(researchView, /value=\{examValueKey\(e\)\}/)
  assert.match(researchView, /\{examDisplayLabel\(e\)\}/)
})
