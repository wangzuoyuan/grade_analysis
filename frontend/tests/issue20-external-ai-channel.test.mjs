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

test('候选载荷转核对页草稿纯函数：精准映射、保留未知满分、跳过非法枚举与未匹配项', () => {
  const existing = [
    { item_id: 'item_001', source_label: '第1题' },
    { item_id: 'item_002', source_label: '第2题' },
  ]
  const draft = api.buildCandidateReviewDraft(existing, {
    paper_max: 11,
    paper_max_ref: '文件1 第1页 卷首共11分',
    items: [
      {
        item_id: 'item_001',
        source_label: '第1题',
        question_path: '第1题',
        kind: '单选',
        max_points: 3,
        points_source: 'paper',
        points_ref: '文件1 第1页 第1题',
        points_evidence: '第1题（3分）',
        reference_answer: 'B',
        answer_ref: '文件1 第2页 答案表',
        primary_topic: '平抛运动',
        secondary_topics: ['运动合成'],
        scoring_mode: 'regular',
      },
      {
        item_id: 'item_002',
        source_label: '第2题',
        question_path: '第2题',
        max_points: null,
        points_source: null,
        scoring_mode: 'unknown',
        primary_topic: '动量守恒',
      },
      {
        item_id: 'item_999',
        source_label: '第9题',
        max_points: 5,
        points_source: 'paper',
      },
    ],
  })
  assert.deepEqual(draft.matchedItemIds, ['item_001', 'item_002'])
  assert.deepEqual(draft.unmatchedItemIds, ['item_999'])
  assert.deepEqual(draft.mismatchedItems, [])
  assert.deepEqual(draft.oversizedFields, [])
  assert.equal(draft.edits.item_001.max_points, '3')
  assert.equal(draft.edits.item_001.max_points_source, 'paper')
  assert.equal(draft.edits.item_001.max_points_evidence, '文件1 第1页 第1题 · 第1题（3分）')
  assert.equal(draft.edits.item_001.paper_path, '第1题')
  assert.equal(draft.edits.item_001.reference_answer, 'B')
  assert.equal(draft.edits.item_001.answer_evidence, '文件1 第2页 答案表')
  assert.deepEqual(draft.edits.item_001.secondary_kps, ['运动合成'])
  assert.equal(draft.edits.item_001.scoring_mode, 'regular')
  // 缺失满分保持 undefined，scoring_mode="unknown" 不发送非法枚举
  assert.equal(draft.edits.item_002.max_points, undefined)
  assert.equal(draft.edits.item_002.scoring_mode, undefined)
  assert.equal(draft.edits.item_002.primary_kp, '动量守恒')
  assert.deepEqual(draft.paperMax, {
    paperMax: '11',
    source: 'paper',
    evidence: '文件1 第1页 卷首共11分',
  })
})

test('P1 回归：同编号错位（交换两列表头 / 跨卷共用 I001）必须拒绝带入核对草稿', () => {
  const target = [
    { item_id: 'I001', source_label: '第一题' },
    { item_id: 'I002', source_label: '第二题' },
  ]
  const swappedDraft = api.buildCandidateReviewDraft(target, {
    items: [
      { item_id: 'I001', source_label: '第二题', max_points: 8, points_source: 'paper', reference_answer: 'A' },
      { item_id: 'I002', source_label: '第一题', max_points: 3, points_source: 'paper', reference_answer: 'B' },
    ],
  })
  assert.deepEqual(swappedDraft.matchedItemIds, [])
  assert.deepEqual(swappedDraft.edits, {})
  assert.equal(swappedDraft.mismatchedItems.length, 2)
  assert.equal(swappedDraft.mismatchedItems[0].item_id, 'I001')
  assert.equal(swappedDraft.mismatchedItems[0].expected_label, '第一题')
  assert.equal(swappedDraft.mismatchedItems[0].actual_label, '第二题')

  // isTaskAlignedWithPaper：完全对齐返回 true，交换列名或增删项返回 false
  assert.equal(
    api.isTaskAlignedWithPaper(
      {
        task_id: 'paper-1',
        items: [
          { item_id: 'I001', source_label: '第一题', has_answer_column: false },
          { item_id: 'I002', source_label: '第二题', has_answer_column: false },
        ],
      },
      target,
    ),
    true,
  )
  assert.equal(
    api.isTaskAlignedWithPaper(
      {
        task_id: 'paper-1',
        items: [
          { item_id: 'I001', source_label: '第二题', has_answer_column: false },
          { item_id: 'I002', source_label: '第一题', has_answer_column: false },
        ],
      },
      target,
    ),
    false,
  )
})

test('P2 回归：超长参考答案（512 字 + 结论）绝不静默截断，保留原文并报告超限', () => {
  const longAnswer = `${'甲'.repeat(512)}结论`
  const draft = api.buildCandidateReviewDraft(
    [{ item_id: 'I001', source_label: '第一题' }],
    {
      items: [
        {
          item_id: 'I001',
          source_label: '第一题',
          max_points: 6,
          points_source: 'paper',
          reference_answer: longAnswer,
        },
      ],
    },
  )
  assert.equal(draft.edits.I001.reference_answer, longAnswer)
  assert.ok(draft.edits.I001.reference_answer.endsWith('结论'))
  assert.deepEqual(draft.oversizedFields, [
    { item_id: 'I001', field: 'reference_answer', length: 514, limit: 512 },
  ])
})

test('P2 回归：严格 UTF-8 解码拒绝非法字节，不静默替换成 U+FFFD', () => {
  const valid = new TextEncoder().encode('{"reference_answer":"正确"}')
  assert.equal(api.decodeStrictUtf8(valid), '{"reference_answer":"正确"}')
  const invalid = new Uint8Array([0x7b, 0x22, 0x61, 0x22, 0x3a, 0x22, 0xff, 0xfe, 0x22, 0x7d])
  assert.throws(() => api.decodeStrictUtf8(invalid), TypeError)
})

test('P1/P2 组件契约：切卷作废、丢弃迟到响应、表头锁定、清空总分残留与活跃任务持久化', () => {
  const reviewPanel = read('../src/components/scores/PaperItemReviewPanel.tsx')
  // 1) 切卷/离线→关联作废旧任务与候选，并丢弃迟到加载/生成/校验响应
  assert.match(panel, /linkedReqIdRef\.current \+= 1/)
  assert.match(panel, /genReqIdRef\.current \+= 1/)
  assert.match(panel, /previewReqIdRef\.current \+= 1/)
  assert.match(panel, /fileReqIdRef\.current \+= 1/)
  assert.match(panel, /reqId !== linkedReqIdRef\.current/)
  assert.match(panel, /reqId !== genReqIdRef\.current/)
  assert.match(panel, /reqId !== previewReqIdRef\.current/)
  assert.match(panel, /submittedText !== responseTextRef\.current/)
  assert.match(panel, /invalidateCurrentPreview\(\)/)
  assert.match(panel, /genPaperVersionId === linkedReview\.paper_version\.id/)
  assert.match(panel, /isTaskAlignedWithPaper\(gen\.task, linkedReview\.items\)/)
  // 2) 关联卷锁定计分列，禁止按下标盲目重排
  assert.match(panel, /readOnly=\{Boolean\(linkedReview\)\}/)
  assert.match(panel, /mismatched-items-warning/)
  // 3) 下一批无 paper_max 时清空总分草稿三项
  assert.match(reviewPanel, /setPaperMaxInput\(''\)\s*\n\s*setPaperMaxSource\('official'\)\s*\n\s*setPaperMaxEvidence\(''\)/)
  // 4) 文件导入走 arrayBuffer + decodeStrictUtf8
  assert.match(panel, /\.arrayBuffer\(\)/)
  assert.match(panel, /decodeStrictUtf8\(buf\)/)
  // 5) 超长字段显式告警不截断
  assert.match(panel, /oversized-fields-warning/)
  // 6) 按卷持久化与恢复活跃任务
  assert.match(panel, /ACTIVE_TASK_KEY/)
  assert.match(panel, /saveActiveTask/)
  assert.match(panel, /loadActiveTask/)
})

test('D2/D3 衔接：小题分析页提供外部 AI 入口，通道复用共用核对页并走 D3 确认端点', () => {
  const itemPanel = read('../src/components/scores/TeachingItemAnalysisPanel.tsx')
  assert.match(itemPanel, /data-slot="teaching-external-ai-entry"/)
  assert.match(itemPanel, /\/teaching\/paper-parse\?paper_version_id=/)
  assert.match(panel, /<PaperItemReviewPanel/)
  assert.match(panel, /confirmPaperItems/)
  assert.match(panel, /confirmWholePaper/)
  assert.match(panel, /buildCandidateReviewDraft/)
})
