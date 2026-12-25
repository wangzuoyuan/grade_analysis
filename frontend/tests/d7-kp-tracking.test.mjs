// D7 (#23) 跨考试知识点追踪 UI 契约测试：
// 核对入口插槽、7 种状态区分文案、只看考到的场次切换、班级/个人矩阵切换、原卷证据下钻
// 以及绝不包含“待复测”或自动创建待办文案。

import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'

const WORKSPACE_SRC = readFileSync(
  new URL('../src/components/scores/KpTrackingWorkspace.tsx', import.meta.url),
  'utf8',
)
const SCORES_SRC = readFileSync(
  new URL('../src/components/scores/TeachingScores.tsx', import.meta.url),
  'utf8',
)
const API_SRC = readFileSync(
  new URL('../src/lib/kp-tracking-api.ts', import.meta.url),
  'utf8',
)

test('TeachingScores exposes D7 KP tracking entry slot without breaking item analysis entry', () => {
  assert.match(SCORES_SRC, /data-slot="teaching-item-analysis-entry"/)
  assert.match(SCORES_SRC, /data-slot="teaching-kp-tracking-entry"/)
  assert.match(SCORES_SRC, /KpTrackingWorkspace/)
})

test('KpTrackingWorkspace distinguishes all required states and controls', () => {
  for (const label of [
    '只看考到的场次',
    '班级矩阵',
    '个人矩阵',
    '真实零分',
    '未考查',
    '尚未标注',
    '满分未知',
    '缺考',
    '未录',
    '要求不同·仅并排',
    '仅一次考查',
    '原卷与跨场对比证据',
    '标准知识点目录',
    '试卷考点确认',
  ]) {
    assert.ok(WORKSPACE_SRC.includes(label), `missing expected UI text: ${label}`)
  }
})

test('KpTrackingWorkspace does not introduce auto-retest or auto-todo workflows', () => {
  assert.doesNotMatch(WORKSPACE_SRC, /加入待复测|自动创建待办|生成待复测任务/)
})

test('kp-tracking-api covers class/student matrix, catalog, merge, confirm, and evidence endpoints', () => {
  for (const path of [
    '/teaching/kp-tracking/catalog',
    '/teaching/kp-tracking/catalog/merge',
    '/teaching/kp-tracking/matrix/class',
    '/teaching/kp-tracking/matrix/student/',
    '/teaching/kp-tracking/evidence',
    '/links/confirm',
  ]) {
    assert.ok(API_SRC.includes(path), `missing expected API path: ${path}`)
  }
})

test('PR #49 review: effective/paper max notice and draft retention on single-row confirm', () => {
  assert.ok(API_SRC.includes('paper_max_points'), 'API types missing paper_max_points')
  assert.ok(API_SRC.includes('effective_max_points'), 'API types missing effective_max_points')
  assert.ok(API_SRC.includes('partial_unrecorded'), 'API types missing partial_unrecorded')
  assert.ok(WORKSPACE_SRC.includes('有效满分'), 'evidence panel missing 有效满分 label')
  assert.ok(WORKSPACE_SRC.includes('有效总得分/有效总满分'), 'evidence panel missing 有效总得分/有效总满分 label')
  assert.ok(WORKSPACE_SRC.includes('各题均分之和'), 'evidence panel missing 各题均分之和 label')
  assert.ok(API_SRC.includes('item_avg_score_sum'), 'API types missing item_avg_score_sum')
  assert.ok(API_SRC.includes('prev_item_avg_score_sum'), 'API types missing prev_item_avg_score_sum')
  assert.ok(WORKSPACE_SRC.includes('卷面满分'), 'matrix/evidence missing 卷面满分 notice')
  assert.ok(WORKSPACE_SRC.includes('题未录'), 'matrix/evidence missing 题未录 notice')

  // fetchPaperKpLinks effect must NOT depend on matrixNonce (avoids wiping sibling unsaved drafts)
  const effectMatch = WORKSPACE_SRC.match(
    /fetchPaperKpLinks\([\s\S]*?\}, \[([^\]]+)\]\)/,
  )
  assert.ok(effectMatch, 'could not locate fetchPaperKpLinks useEffect deps')
  assert.doesNotMatch(
    effectMatch[1],
    /matrixNonce/,
    'fetchPaperKpLinks effect must not rerun on matrixNonce',
  )
  assert.match(
    WORKSPACE_SRC,
    /setItemDrafts\(\(prev\) => \(\{[\s\S]*?\.\.\.prev,[\s\S]*?\[scoringItemId\]:/,
    'handleConfirmItemLink must merge only the confirmed row draft',
  )
})
