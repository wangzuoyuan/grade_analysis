// 外部 AI 通道（D4 / #20）前端契约测试。
// 纯函数（拆列 / 拆目录 / 重试提示 / 客户端上限）编译后实跑；
// 组件行为（脱敏告警、剪贴板失败下载、文件导入、保留上次结果、未确认不写正式数据）
// 按仓库惯例做源码断言。

import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import ts from 'typescript'

const read = path => readFileSync(new URL(path, import.meta.url), 'utf8')
const compile = source =>
  ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  }).outputText

const api = {}
new Function('exports', compile(read('../src/lib/paper-channel-api.ts')))(api)
const panel = read('../src/components/paper/ExternalAiParsePanel.tsx')
const page = read('../src/app/teaching/paper-parse/page.tsx')
const backend = read('../../backend/app/api/paper_channel.py')

test('拆列纯函数：每行一列、支持定位提示、重名列允许、超限行报错不丢弃计数', () => {
  const { columns, errors } = api.parseColumnsText('第1题\n第2题(1)|大题2第1小问\n第2题(1)\n\n总分\t附加提示')
  assert.deepEqual(columns, [
    { source_label: '第1题' },
    { source_label: '第2题(1)', hint: '大题2第1小问' },
    { source_label: '第2题(1)' },
    { source_label: '总分', hint: '附加提示' },
  ])
  assert.equal(errors.length, 0)
  const many = Array.from({ length: 501 }, (_, i) => `题${i + 1}`).join('\n')
  const capped = api.parseColumnsText(many)
  assert.equal(capped.columns.length, 500)
  assert.ok(capped.errors[0].includes('500'))
  const blank = api.parseColumnsText('|提示\n   ')
  assert.equal(blank.columns.length, 0)
  assert.ok(blank.errors[0].includes('缺少列名'))
})

test('考点目录纯函数：编号+名称识别为 topic_id，纯名称条目 topic_id 缺省', () => {
  const items = api.parseCatalogText('M1-1 平抛运动\n动量守恒定律\n\nM2/2 机械能')
  assert.deepEqual(items, [
    { topic_id: 'M1-1', name: '平抛运动' },
    { name: '动量守恒定律' },
    { topic_id: 'M2/2', name: '机械能' },
  ])
})

test('重试办法逐类覆盖契约 §6 错误码，过期任务给出明确指引', () => {
  for (const code of [
    'invalid_json', 'duplicate_json_key', 'invalid_constant', 'schema_invalid',
    'task_invalid', 'task_id_mismatch', 'item_missing', 'item_extra',
    'duplicate_item_id', 'source_label_mismatch', 'group_unknown_item',
    'group_overlap', 'group_points_conflict', 'total_mismatch',
  ]) {
    assert.ok(api.ISSUE_RETRY_HINTS[code], `缺少 ${code} 的重试办法`)
  }
  assert.match(api.ISSUE_RETRY_HINTS.task_id_mismatch, /重新生成提示词|已过期/)
  assert.match(api.ISSUE_RETRY_HINTS.invalid_json, /截断/)
})

test('客户端与后端一致限大小：先限大小再解析校验', () => {
  assert.equal(api.MAX_RESPONSE_BYTES, 2_000_000)
  assert.match(backend, /MAX_RESPONSE_BYTES = 2_000_000/)
  assert.match(backend, /_utf8_len\(req\.response_text\) > MAX_RESPONSE_BYTES/, '后端先限大小')
  assert.match(panel, /file\.size > MAX_RESPONSE_BYTES/, '前端文件导入同样先限大小')
  assert.match(panel, /UTF-8/, '界面说明 UTF-8 导入')
})

test('界面说明连同空白卷提交、答案可在卷末、独立评分细则可选、保存纯 JSON', () => {
  assert.match(panel, /空白试卷/)
  assert.match(panel, /卷末|答案区/)
  assert.match(panel, /评分细则/)
  assert.match(panel, /纯 JSON/)
  assert.match(panel, /不需要任何模型密钥|不调用后端模型/)
  assert.match(panel, /断网/)
})

test('剪贴板失败自动走下载路径；下载按钮始终可用', () => {
  assert.match(panel, /navigator\.clipboard\.writeText/)
  assert.match(panel, /catch[\s\S]{0,120}setCopyFailed\(true\)[\s\S]{0,160}downloadTextFile/, '复制失败必须回退下载')
  assert.match(panel, /downloadTextFile\(`提示词-\$\{gen\.task\.task_id\}\.txt`/)
  assert.match(panel, /下载提示词/)
})

test('文件导入限类型，读取失败提示 UTF-8 编码问题', () => {
  assert.match(panel, /accept="\.json,\.txt,\.md[^"]*"/)
  assert.match(panel, /文件读取失败，请确认是 UTF-8 编码的文本文件/)
})

test('校验失败不覆盖已保留结果；本场任务持久保留上次通过结果', () => {
  assert.match(panel, /loadLastResult|LAST_RESULT_KEY/, '按任务号恢复上次结果')
  assert.match(panel, /saveLastResult/, '通过后保存本场结果')
  assert.match(panel, /上次校验通过的结果/, '失败时提示结果仍保留')
  assert.match(panel, /校验失败时不覆盖 lastValid/, '实现处注明不覆盖语义')
})

test('预览表展示文件序号与页码（证据位置），无原卷也可靠 ref 定位', () => {
  assert.match(panel, /question_ref/)
  assert.match(panel, /answer_ref/)
  assert.match(panel, /证据位置（文件 · 页码）/)
})

test('未确认不写正式数据：界面与后端双侧声明，通道无写入、无确认状态', () => {
  assert.match(panel, /未写入正式数据|不写入正式数据/)
  assert.match(page, /ExternalAiParsePanel/)
  assert.doesNotMatch(backend, /\.commit\(|\.add\(/, '通道后端不得写库')
  assert.match(backend, /确认动作由 #19 核对页负责/)
  assert.ok(!/anthropic|openai|httpx|requests/.test(backend), '全程不调用后端模型')
})

test('生成入口：先校验列非空，携带学年与学科上下文；异常表头先核查提示', () => {
  assert.match(panel, /请先粘贴成绩表的计分列表头/)
  assert.match(panel, /academic_year_id: academicYearId \?\? undefined/)
  assert.match(panel, /subject: subject \?\? undefined/)
  assert.match(panel, /deid-warnings/)
  assert.match(panel, /请先核查再使用/)
})
