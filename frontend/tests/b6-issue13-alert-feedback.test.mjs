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
  ALERT_FEEDBACK_OPTIONS,
  alertFeedbackLabel,
  buildAlertFeedbackMeta,
  feedbackableSources,
  nextFeedbackOnClick,
} = mod.exports

test('B6 (#13): feedback options are lightweight and re-click retracts', () => {
  // vm realm 跨原型比较：展开为当前 realm 数组再比
  assert.deepEqual(
    [...ALERT_FEEDBACK_OPTIONS.map((o) => o.value)],
    ['helpful', 'duplicate', 'false_positive', 'bad_data'],
  )
  // 再点当前值 = 撤回；不同值 = 改选
  assert.equal(nextFeedbackOnClick('helpful', 'helpful'), 'retracted')
  assert.equal(nextFeedbackOnClick(null, 'helpful'), 'helpful')
  assert.equal(nextFeedbackOnClick('duplicate', 'helpful'), 'helpful')
  assert.equal(nextFeedbackOnClick('false_positive', 'false_positive'), 'retracted')
  assert.equal(alertFeedbackLabel(null), '未反馈')
  assert.equal(alertFeedbackLabel('retracted'), '已撤回')
  assert.equal(alertFeedbackLabel('bad_data'), '数据有误')
})

const makeItem = (sources) => ({
  person_id: 1,
  name: '合成甲',
  buckets: ['new_check'],
  sources,
})

test('B6 (#13): only alert-keyed sources (system alerts + due follow-ups) are feedbackable', () => {
  const item = makeItem([
    { kind: 'score_decline', origin: 'system', label: '短期下降', detail: 'x', record_id: null, bucket: 'new_check', alert_key: 'k'.repeat(64) },
    { kind: 'homework_risk', origin: 'system', label: '作业异常', detail: 'y', record_id: null, bucket: 'new_check', alert_key: 'h'.repeat(64) },
    { kind: 'praise', origin: 'system', label: '表扬', detail: 'z', record_id: null, bucket: 'praise_worthy' },
    { kind: 'manual', origin: 'manual', label: '教师手动补选', detail: 'm', record_id: null, bucket: 'new_check' },
    { kind: 'follow_up', origin: 'manual', label: '跟进中 #9', detail: 'f', record_id: 9, bucket: 'follow_up', alert_key: null },
  ])
  const feedbackable = feedbackableSources(item)
  assert.equal(feedbackable.length, 2)
  assert.deepEqual(feedbackable.map((s) => s.kind), ['score_decline', 'homework_risk'])

  // 到期复查提醒（due_ready/due_pending）带 alert_key，可反馈
  const dueItem = makeItem([
    { kind: 'follow_up', origin: 'manual', label: '到期有结果 #3', detail: 'd', record_id: 3, bucket: 'due_ready', alert_key: 'f'.repeat(64) },
  ])
  assert.equal(feedbackableSources(dueItem).length, 1)
})

test('B6 (#13): alert meta is built from queue source and locks first version', () => {
  const meta = buildAlertFeedbackMeta({
    kind: 'score_decline',
    origin: 'system',
    label: '短期下降',
    detail: '最近一次相邻有效比较主三门名次下降 100 名（100→200）',
    record_id: null,
    bucket: 'new_check',
    alert_key: 'a'.repeat(64),
    fact_code: 'short_term_decline',
    exam_key: '期末',
    exam_name: '期末',
    rules_version: 'facts-v1',
  })
  assert.equal(meta.alert_kind, 'score_decline')
  assert.equal(meta.fact_code, 'short_term_decline')
  assert.equal(meta.exam_name, '期末')
  assert.equal(meta.rules_version, 'facts-v1')
  assert.equal(meta.evidence_snapshot.label, '短期下降')
  // 宽 kind（manual/praise）兜底不崩，运行时不会出现在 feedbackable source 上
  const fallback = buildAlertFeedbackMeta({ kind: 'praise', record_id: null, rules_version: null })
  assert.equal(fallback.alert_kind, 'follow_up')
  assert.equal(fallback.rules_version, 'unknown')
})

test('B6 (#13): dashboards wire AlertFeedbackSlot into both queues and research page adds alerts tab', () => {
  const queueUi = readFileSync(new URL('../src/components/dashboard/UnifiedAttentionQueue.tsx', import.meta.url), 'utf8')
  const slot = readFileSync(new URL('../src/components/dashboard/AlertFeedbackSlot.tsx', import.meta.url), 'utf8')
  const homeroom = readFileSync(new URL('../src/components/dashboard/HomeroomUnifiedAttentionQueue.tsx', import.meta.url), 'utf8')
  const teaching = readFileSync(new URL('../src/components/dashboard/TeachingAttention.tsx', import.meta.url), 'utf8')
  const researchView = readFileSync(new URL('../src/components/research/ResearchView.tsx', import.meta.url), 'utf8')
  const alertEffectiveness = readFileSync(new URL('../src/components/research/AlertEffectiveness.tsx', import.meta.url), 'utf8')

  assert.match(slot, /renderFeedbackSlot|AlertFeedbackSlot/)
  assert.match(slot, /feedbackableSources/)
  assert.match(slot, /反馈可跳过|可跳过/)
  // 两侧工作台都传入 renderFeedbackSlot 挂载反馈插槽
  assert.match(homeroom, /renderFeedbackSlot=\{\(item\) =>/)
  assert.match(homeroom, /AlertFeedbackSlot/)
  assert.match(teaching, /renderFeedbackSlot=\{\(item\) =>/)
  assert.match(teaching, /AlertFeedbackSlot/)
  assert.match(queueUi, /renderFeedbackSlot \? renderFeedbackSlot\(item\) : null/)

  // 教研页第三 tab：预警有效性
  assert.match(researchView, /'alerts','预警有效性'/)
  assert.match(researchView, /AlertEffectiveness/)
  assert.match(alertEffectiveness, /fetchAlertEffectiveness/)
  assert.match(alertEffectiveness, /generateMissedAlertSamples/)
  assert.match(alertEffectiveness, /checkMissedAlertSample/)
  assert.match(alertEffectiveness, /暂无/)
  // 不宣称因果：展示后端 limitations
  assert.match(alertEffectiveness, /data\.limitations/)
})

test('B6 (#13): api-v1 exposes feedback endpoints and queue source feedback echo types', () => {
  const api = readFileSync(new URL('../src/lib/api-v1.ts', import.meta.url), 'utf8')
  assert.match(api, /export function postAlertFeedback/)
  assert.match(api, /export function fetchAlertEffectiveness/)
  assert.match(api, /export function generateMissedAlertSamples/)
  assert.match(api, /export function checkMissedAlertSample/)
  assert.match(api, /current_feedback\?:/)
  assert.match(api, /alert_key\?: string \| null/)
  assert.match(api, /AlertFeedbackMetaPayload/)
})

test('PR #38 review: saved feedback syncs back to the parent queue and research stats', () => {
  const sync = readFileSync(new URL('../src/lib/alert-feedback-sync.ts', import.meta.url), 'utf8')
  const slot = readFileSync(new URL('../src/components/dashboard/AlertFeedbackSlot.tsx', import.meta.url), 'utf8')
  const queueUi = readFileSync(new URL('../src/components/dashboard/UnifiedAttentionQueue.tsx', import.meta.url), 'utf8')
  const stats = readFileSync(new URL('../src/components/research/AlertEffectiveness.tsx', import.meta.url), 'utf8')

  assert.match(sync, /export function notifyAlertFeedbackChanged/)
  assert.match(sync, /export function subscribeAlertFeedbackChanged/)
  // 提交成功后广播刷新（结果不只留在插槽本地状态）
  assert.match(slot, /notifyAlertFeedbackChanged\(\)/)
  // 插槽与父队列、教研统计订阅同一广播，刷新后以服务端回显为准
  assert.match(slot, /subscribeAlertFeedbackChanged/)
  assert.match(queueUi, /subscribeAlertFeedbackChanged/)
  assert.match(stats, /subscribeAlertFeedbackChanged/)
  // 首次响应口径的统一命名（编辑不改写首次耗时）
  assert.match(stats, /导入至首次响应耗时/)
})
