/**
 * D3 (#19) 题目核对确认页 · 前端契约测试。
 *
 * 按仓库 UI 测试惯例做源码级契约断言：共用核对组件的数据驱动 props、
 * 待核对优先、范围批量、仅保存确定项、撤销与「未确认项不进正式统计」的
 * 入口文案都落在源码里，防止后续改动静默破坏子单验收关键行为。
 */
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'

const reviewPanel = readFileSync(
  new URL('../src/components/scores/PaperItemReviewPanel.tsx', import.meta.url),
  'utf8',
)
const teachingPanel = readFileSync(
  new URL('../src/components/scores/TeachingItemAnalysisPanel.tsx', import.meta.url),
  'utf8',
)
const apiClient = readFileSync(new URL('../src/lib/item-analysis-api.ts', import.meta.url), 'utf8')

test('共用核对组件以 props 注入数据，候选通道 (#20/#21) 可复用且不绑定数据获取', () => {
  assert.match(reviewPanel, /export function PaperItemReviewPanel\(/, '必须导出共用组件')
  assert.match(reviewPanel, /review: PaperReviewResponse/, '数据经 props 注入')
  assert.match(reviewPanel, /onConfirmItems:/, '确认动作由宿主回调上抛')
  assert.match(reviewPanel, /#20 外部 AI 通道与 #21 应用内/, '组件注释声明复用归属')
})

test('核对组件展示满分依据枚举且绝不从最高分/合计倒推', () => {
  for (const label of ['官方满分字段', '评分细则', '卷面', '统一说明', '教师核实']) {
    assert.ok(reviewPanel.includes(label), `满分依据必须包含「${label}」`)
  }
  assert.match(reviewPanel, /满分依据绝不取自最高分或合计倒推/, '页面明示红线')
  assert.match(reviewPanel, /仅保存确定项/, '支持仅保存确定项')
  assert.match(reviewPanel, /范围批量确认/, '支持按题号范围批量确认')
  assert.match(reviewPanel, /待核对优先/, '待核对优先排序')
  assert.match(reviewPanel, /冲突原因/, '展示冲突原因')
  assert.match(reviewPanel, /答案可空/, '无答案仍可确认分值与考点')
})

test('确认入口接入确认/修订/撤销与整卷复核端点', () => {
  for (const fn of [
    'confirmPaperItems',
    'confirmPaperGroups',
    'confirmPaperMax',
    'confirmWholePaper',
    'unconfirmPaper',
    'addManualItem',
    'createPaperManually',
    'fetchPaperReview',
  ]) {
    assert.ok(apiClient.includes(`export async function ${fn}`), `API 客户端必须提供 ${fn}`)
  }
  assert.match(apiClient, /base_revision: params\.baseRevision/, '所有确认动作携带 base_revision 乐观锁')
  assert.match(apiClient, /request_id: params\.requestId/, '所有确认动作携带 request_id 防重复提交')
})

test('教学面板提供先建卷入口与题目核对入口，并声明未确认项不进正式统计', () => {
  assert.match(teachingPanel, /先建卷标注（无成绩文件）/, '先建卷标注入口（开发步骤 1）')
  assert.match(teachingPanel, /复用同卷标注」绑定成绩/, '建卷后经复用绑定成绩的路径文案')
  assert.match(teachingPanel, /题目核对与人工录入/, '核对页入口按钮')
  assert.match(teachingPanel, /未确认项不能进入正式统计/, '正式统计口径文案')
  assert.match(teachingPanel, /data-slot="teaching-item-review-entry"/, '入口保留稳定 data-slot')
})

test('确认失败项保留原值并在界面反馈（不硬凑、可裁定）', () => {
  assert.match(reviewPanel, /已保留原值/, '拒绝项保留原值的用户反馈')
  assert.match(teachingPanel, /toConfirmResults/, '宿主汇总逐项结果反馈')
})
