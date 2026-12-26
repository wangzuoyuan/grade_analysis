// E3 (#26) 考后按需关联作业与知识点 UI 契约测试：
// 核对入口插槽、窗口切换、截止未知单列、脱敏预览与隐私承诺、无密钥降级、
// 确认/修改/忽略/撤销/本场排除、按题去重与按生非推断声明，以及无“作业种类”/“待复测”文案。

import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'

const DRAWER_SRC = readFileSync(
  new URL('../src/components/scores/HomeworkKpLinkDrawer.tsx', import.meta.url),
  'utf8',
)
const WORKSPACE_SRC = readFileSync(
  new URL('../src/components/scores/ItemStatsWorkspace.tsx', import.meta.url),
  'utf8',
)
const STUDENT_DRAWER_SRC = readFileSync(
  new URL('../src/components/scores/StudentItemDetailDrawer.tsx', import.meta.url),
  'utf8',
)
const API_SRC = readFileSync(
  new URL('../src/lib/homework-kp-link-api.ts', import.meta.url),
  'utf8',
)

test('ItemStatsWorkspace and StudentItemDetailDrawer expose E3 entry slots', () => {
  assert.match(WORKSPACE_SRC, /data-slot="item-stats-homework-link-entry"/)
  assert.match(WORKSPACE_SRC, /HomeworkKpLinkDrawer/)
  assert.match(WORKSPACE_SRC, /相关练习/)
  assert.match(STUDENT_DRAWER_SRC, /data-slot="student-drawer-homework-status"/)
  assert.match(STUDENT_DRAWER_SRC, /考前相关练习（仅实际应交与提交状态）/)
})

test('HomeworkKpLinkDrawer covers required windows, controls, and privacy notices', () => {
  for (const label of [
    '上次同科考后~本场考前',
    '全学期',
    '自选日期',
    '截止日期未知（单独列出',
    '预览脱敏载荷',
    '发起 AI 批量建议',
    '未启用 AI',
    '严禁发送学生姓名、学号、成绩、收交明细和评价',
    '待确认·不计入',
    '确认',
    '修改',
    '忽略',
    '撤销',
    '本场排除',
    '恢复复用',
    '复用原卷考点',
    '按题看批次',
    '按学生看提交状态',
  ]) {
    assert.ok(DRAWER_SRC.includes(label), `missing expected UI text: ${label}`)
  }
})

test('HomeworkKpLinkDrawer does not add homework_type or retest tasks', () => {
  assert.doesNotMatch(DRAWER_SRC, /作业种类|待复测|自动创建待办|错因推断/)
  assert.doesNotMatch(STUDENT_DRAWER_SRC, /作业种类|待复测|错因推断/)
})

test('homework-kp-link-api covers all E3 endpoints', () => {
  for (const path of [
    '/teaching/homework-links/papers/',
    '/manual',
    '/reuse-paper-hints',
    '/ai-preview',
    '/ai-suggest',
    '/confirm',
    '/ignore',
    '/undo',
    '/exclusions',
    '/questions/',
    '/students/',
  ]) {
    assert.ok(API_SRC.includes(path), `missing API endpoint fragment: ${path}`)
  }
})

test('PR #50 review fixes: student race guard, window reset, and outbound blocking UI', () => {
  // Codex #5054712706: 切换学生时丢弃过期作业请求响应
  assert.match(STUDENT_DRAWER_SRC, /hwStatusReqIdRef/)
  assert.match(STUDENT_DRAWER_SRC, /hwStatusReqIdRef\.current !== reqId/)

  // wangzuoyuan P2: 切换窗口清空选择/作废预览、加载中禁用发送、透传 windowMode
  assert.match(DRAWER_SRC, /setSelectedBatchIds\(\[\]\)/)
  assert.match(DRAWER_SRC, /prev\.filter\(\(id\) => visibleIds\.has\(id\)\)/)
  assert.match(DRAWER_SRC, /disabled=\{busy \|\| loading \|\| selectedBatchIds\.length === 0\}/)
  assert.match(DRAWER_SRC, /windowMode,/)
  assert.match(API_SRC, /window_mode: params\.windowMode \?\? null/)

  // wangzuoyuan P1: 预览阻断提示与禁用发起 AI 按钮
  assert.match(DRAWER_SRC, /data-testid="ai-preview-blocked"/)
  assert.match(DRAWER_SRC, /Boolean\(aiPreview\?\.blocked\)/)
})
