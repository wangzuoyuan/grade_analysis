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
  filterAttentionQueueItems,
  formatOriginBadge,
  outcomeStatusLabel,
  reconcileQueueCounts,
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
