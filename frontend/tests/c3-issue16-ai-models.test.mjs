// C3 / Issue #16 前端契约测试：AI 模型连接管理与按功能分配设置卡。
// 风格沿用 tests/rank-bands-settings.test.mjs：直接读源码断言关键结构，不启动浏览器。
//
// 覆盖：设置页挂载、连接 CRUD 与能力实测端点、密钥仅后端保存（掩码 + 留空
// 保持不变 + 绝不回显）、用途分配（作业关联默认关闭、未验证图像能力不承诺
// 处理试卷）、环境配置导入与回退说明。

import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'

const settingsPage = readFileSync(new URL('../src/app/settings/page.tsx', import.meta.url), 'utf8')
const card = readFileSync(new URL('../src/components/settings/AiModelSettingsCard.tsx', import.meta.url), 'utf8')

test('设置页挂载 AI 模型连接设置卡（C3 #16）', () => {
  assert.match(settingsPage, /AiModelSettingsCard/, '设置页须挂载 AI 模型连接设置卡')
  assert.match(card, /AI 模型连接/, '设置卡须明确标识「AI 模型连接」')
})

test('端点接线：连接 CRUD / 能力实测 / 停用 / 删除 / 用途分配 / 导入', () => {
  assert.match(card, /const ENDPOINT = '\/api\/v1\/ai-models'/, '端点前缀统一常量')
  // 新增（POST）与编辑（PUT /{id}）
  assert.match(card, /method: isCreate \? 'POST' : 'PUT'/, '新增与编辑复用同一表单提交')
  // 能力实测三选项：文字 / 图像 / 结构化
  for (const cap of ['text', 'image', 'structured']) {
    assert.match(card, new RegExp(`value: '${cap}'`), `能力实测须支持 ${cap}`)
  }
  assert.match(card, /\/test`/, '能力实测端点')
  assert.match(card, /\/enabled`/, '停用/恢复端点')
  assert.match(card, /method: 'DELETE'/, '删除端点')
  assert.match(card, /\/purposes\/\$\{purpose\}`/, '用途分配端点')
  assert.match(card, /\/import-env`/, '环境配置导入端点')
})

test('密钥仅后端保存：掩码显示、编辑留空保持不变、绝不回显', () => {
  assert.match(card, /api_key_masked/, '须展示掩码而非原文')
  assert.match(card, /type="password"/, '密钥输入框须用 password 类型')
  assert.match(card, /留空保持不变/, '编辑态须说明密钥留空即保持不变')
  assert.match(card, /仅后端保存，不回显/, '须说明密钥仅后端保存且不回显')
  // 编辑提交时空密钥不上送（保持不变语义），仅新增时才携带
  assert.match(card, /if \(form\.api_key\.trim\(\) !== '' \|\| isCreate\) body\.api_key = form\.api_key\.trim\(\)/,
    '编辑留空时不得把空密钥发给后端')
  assert.match(card, /密钥留空 = 保持不变/, '表单标题须说明编辑语义')
})

test('用途分配：四用途、作业关联默认关闭、未验证图像不承诺处理试卷', () => {
  for (const purpose of ['chat', 'paper_parse', 'homework_link', 'report']) {
    assert.match(card, new RegExp(`${purpose}:`), `用途目录须含 ${purpose}`)
  }
  assert.match(card, /默认关闭，开启须绑定连接/, '作业关联须标注默认关闭')
  assert.match(card, /关闭（不启用）/, '作业关联未绑定时显示「关闭（不启用）」')
  assert.match(card, /未验证图像能力，不承诺处理试卷/, '未验证图像能力时须明示不承诺处理试卷')
  assert.match(card, /image_verified/, '须消费后端 image_verified 门')
})

test('失败语义：不静默换服务、停用连接不可测、删除检查', () => {
  assert.match(card, /绝不静默换用其他服务/, '须说明解析失败不静默换服务')
  assert.match(card, /已停用，请先恢复再测试|!row\.enabled/, '停用连接须禁用测试入口')
  assert.match(card, /仍被用途绑定时须先解绑/, '删除确认须提示用途绑定检查')
  assert.match(card, /window\.confirm/, '删除与导入须二次确认')
})

test('环境配置回退：旧配置可用可见，可导入为默认对话配置', () => {
  assert.match(card, /导入为默认对话配置/, '须提供环境配置导入入口')
  assert.match(card, /env_fallback/, '须展示环境回退状态')
  assert.match(card, /作为对话助手的回退/, '须说明环境配置仅作为对话回退')
})

test('能力徽章：未实测（—）/ 通过（✓）/ 失败（✗）三态可见', () => {
  assert.match(card, /'✓' : status === 'failed' \? '✗' : '—'/, '能力三态标记')
  assert.match(card, /未实测/, '未实测须有提示')
})
