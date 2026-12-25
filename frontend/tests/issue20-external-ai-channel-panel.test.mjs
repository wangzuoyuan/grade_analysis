// 外部 AI 通道（D4 / #20）组件级实跑回归测试：
// 覆盖 PR #44 复审 P1/P2 全部交互场景：
// 1. 先离线生成并校验，再关联试卷 → 作废旧任务与候选，不带入核对页；
// 2. 换卷同编号（卷 A / 卷 B 共用 I001/I002）→ 切卷立即作废旧任务与候选；
// 3. 关联卷锁定表头 → 尝试交换两列表头被忽略，生成任务保持卷内真实 item_id 与列名；
// 4. 旧请求迟到 → 切卷后卷 A 的迟到 fetchPaperReview / previewPaperResult 被丢弃；
// 5. 刷新恢复活跃任务与上次通过结果；
// 6. 非法 UTF-8 响应文件被严格拒绝，不写入 responseText。

import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import ts from 'typescript'
import vm from 'node:vm'

const PANEL_SRC = readFileSync(
  new URL('../src/components/paper/ExternalAiParsePanel.tsx', import.meta.url),
  'utf8',
)
const API_SRC = readFileSync(
  new URL('../src/lib/paper-channel-api.ts', import.meta.url),
  'utf8',
)

const TRANSPILED_PANEL = ts.transpileModule(PANEL_SRC, {
  compilerOptions: {
    module: ts.ModuleKind.CommonJS,
    jsx: ts.JsxEmit.React,
    target: ts.ScriptTarget.ES2020,
    esModuleInterop: true,
  },
}).outputText

const TRANSPILED_API = ts.transpileModule(API_SRC, {
  compilerOptions: {
    module: ts.ModuleKind.CommonJS,
    target: ts.ScriptTarget.ES2020,
    esModuleInterop: true,
  },
}).outputText

function deferred() {
  let resolve
  let reject
  const promise = new Promise((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

function makeReview(id, variant, items) {
  return {
    paper_version: {
      id,
      version_no: 1,
      status: 'draft',
      paper_variant: variant,
      exam_name: '合成期中考试',
      exam_event_id: 1,
      paper_max: null,
      paper_max_source: null,
      paper_max_evidence: null,
      revision_counter: 1,
      stats_stale: false,
      confirmed_at: null,
      source_label: null,
    },
    columns: [],
    items: items.map((it, idx) => ({
      id: id * 100 + idx + 1,
      item_id: it.item_id,
      source_col_index: idx,
      col_key: `col_${idx}`,
      source_label: it.source_label,
      question_no: String(idx + 1),
      sub_no: null,
      paper_path: null,
      group_key: null,
      group_label: null,
      has_answer_col: false,
      is_optional: false,
      scoring_mode: 'regular',
      max_points: null,
      max_points_source: null,
      max_points_evidence: null,
      question_type: null,
      reference_answer: null,
      answer_evidence: null,
      answer_source: null,
      primary_kp: null,
      secondary_kps: [],
      review_status: 'draft',
      confirm_seq: 0,
      conflicts: [],
      stats: {
        valid_count: 0,
        zero_count: 0,
        absent_count: 0,
        blank_count: 0,
        avg_score: null,
        max_observed: null,
        min_observed: null,
      },
    })),
    groups: [],
    conflicts: [],
    summary: {
      total_items: items.length,
      confirmed_items: 0,
      pending_items: items.length,
      conflict_items: 0,
      verifiable_total: false,
      computed_total: null,
      paper_max_match: null,
    },
  }
}

function findAll(node, pred, out = []) {
  if (!node || typeof node !== 'object') return out
  if (Array.isArray(node)) {
    for (const child of node) findAll(child, pred, out)
    return out
  }
  if (pred(node)) out.push(node)
  if (node.props && node.props.children !== undefined) {
    findAll(node.props.children, pred, out)
  }
  return out
}

function textOf(node) {
  if (node == null || typeof node === 'boolean') return ''
  if (typeof node === 'string' || typeof node === 'number') return String(node)
  if (Array.isArray(node)) return node.map(textOf).join('')
  if (typeof node === 'object' && node.props) return textOf(node.props.children)
  return ''
}

function findByTestId(tree, testId) {
  return findAll(tree, n => n.props && n.props['data-testid'] === testId)[0] ?? null
}

function findByAria(tree, label) {
  return findAll(tree, n => n.props && n.props['aria-label'] === label)[0] ?? null
}

async function flushMicrotasks(rounds = 8) {
  for (let i = 0; i < rounds; i += 1) {
    await new Promise(r => setImmediate(r))
  }
}

function createStorage() {
  const map = new Map()
  return {
    getItem: k => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => {
      map.set(k, String(v))
    },
    removeItem: k => {
      map.delete(k)
    },
    clear: () => map.clear(),
  }
}

function mountPanel({ mocks, search = '', storage = createStorage() }) {
  const states = []
  const refs = []
  const memos = []
  const effects = []
  let hookIdx = 0
  let refIdx = 0
  let memoIdx = 0
  let effIdx = 0
  let tree = null
  let reviewPropsCapture = null

  const React = {
    createElement(type, elProps, ...children) {
      const mergedProps = { ...(elProps || {}) }
      if (children.length === 1) mergedProps.children = children[0]
      else if (children.length > 1) mergedProps.children = children
      return { type, props: mergedProps }
    },
    useState(initial) {
      const i = hookIdx++
      if (!(i in states)) {
        states[i] = typeof initial === 'function' ? initial() : initial
      }
      const setState = val => {
        states[i] = typeof val === 'function' ? val(states[i]) : val
      }
      return [states[i], setState]
    },
    useRef(initial) {
      const i = refIdx++
      if (!(i in refs)) refs[i] = { current: initial }
      return refs[i]
    },
    useMemo(fn, deps) {
      const i = memoIdx++
      const prev = memos[i]
      const changed =
        !prev ||
        !deps ||
        !prev.deps ||
        deps.length !== prev.deps.length ||
        deps.some((d, idx) => !Object.is(d, prev.deps[idx]))
      if (changed) {
        memos[i] = { deps, value: fn() }
      }
      return memos[i].value
    },
    useEffect(fn, deps) {
      const i = effIdx++
      const prev = effects[i]
      const changed =
        !prev ||
        !deps ||
        !prev.deps ||
        deps.length !== prev.deps.length ||
        deps.some((d, idx) => !Object.is(d, prev.deps[idx]))
      if (changed) {
        if (prev && typeof prev.cleanup === 'function') prev.cleanup()
        effects[i] = { deps, cleanup: null, pending: fn }
      }
    },
  }

  const realApiMod = { exports: {} }
  vm.runInNewContext(TRANSPILED_API, {
    exports: realApiMod.exports,
    module: realApiMod,
    TextDecoder,
    TextEncoder,
    Uint8Array,
    URL,
    Blob,
    JSON,
    Error,
    Set,
    Map,
    Array,
    Object,
    Number,
    String,
    Boolean,
  })
  const realApi = realApiMod.exports

  const passthrough = tag => ({ children, ...rest }) => React.createElement(tag, rest, children)
  const icon = () => () => null

  const customRequire = id => {
    if (id === 'react') return React
    if (id === 'lucide-react') {
      return {
        AlertTriangle: icon(),
        CheckCircle2: icon(),
        ClipboardList: icon(),
        Copy: icon(),
        Download: icon(),
        Link2: icon(),
        Loader2: icon(),
        Upload: icon(),
      }
    }
    if (id === '@/lib/api-v1') {
      return {
        listManagedExams: mocks.listManagedExams ?? (async () => ({ exams: [{ key: 'event:1', exam_name: '合成期中考试', subject: '物理' }] })),
      }
    }
    if (id === '@/lib/item-analysis-api') {
      return {
        fetchItemAnalysisOverview: mocks.fetchItemAnalysisOverview ?? (async () => ({ paper_versions: [] })),
        fetchPaperReview: mocks.fetchPaperReview,
        confirmPaperItems: mocks.confirmPaperItems ?? (async () => ({ success: true })),
        confirmPaperGroups: mocks.confirmPaperGroups ?? (async () => ({ success: true })),
        confirmPaperMax: mocks.confirmPaperMax ?? (async () => ({ success: true })),
        confirmWholePaper: mocks.confirmWholePaper ?? (async () => ({ success: true })),
        unconfirmPaper: mocks.unconfirmPaper ?? (async () => ({ success: true })),
      }
    }
    if (id === '@/lib/paper-channel-api') {
      return {
        ...realApi,
        generatePaperPrompt: mocks.generatePaperPrompt,
        previewPaperResult: mocks.previewPaperResult,
      }
    }
    if (id === '@/lib/workspace') {
      return {
        useWorkspace: () => ({ filter: { academic_year_id: 1 }, scope: { subject: '物理' } }),
      }
    }
    if (id === '@/components/scores/PaperItemReviewPanel') {
      return {
        PaperItemReviewPanel: p => {
          reviewPropsCapture = p
          return React.createElement('div', { 'data-testid': 'mock-review-panel' })
        },
      }
    }
    if (id === '@/components/ui/badge') return { Badge: passthrough('span') }
    if (id === '@/components/ui/button') return { Button: passthrough('button') }
    if (id === '@/components/ui/card') {
      return {
        Card: passthrough('div'),
        CardContent: passthrough('div'),
        CardDescription: passthrough('p'),
        CardHeader: passthrough('div'),
        CardTitle: passthrough('h2'),
      }
    }
    throw new Error(`Unexpected require: ${id}`)
  }

  const fakeWindow = {
    location: { search },
    localStorage: storage,
  }

  const mod = { exports: {} }
  vm.runInNewContext(TRANSPILED_PANEL, {
    exports: mod.exports,
    module: mod,
    require: customRequire,
    React,
    window: fakeWindow,
    URLSearchParams,
    TextDecoder,
    Uint8Array,
    console,
    Number,
    String,
    Boolean,
    Array,
    Object,
    JSON,
    Date,
    Math,
    Error,
  })
  const Component = mod.exports.ExternalAiParsePanel

  function renderOnce() {
    hookIdx = 0
    refIdx = 0
    memoIdx = 0
    effIdx = 0
    reviewPropsCapture = null
    tree = Component()
    for (let i = 0; i < effects.length; i += 1) {
      const entry = effects[i]
      if (entry && entry.pending) {
        const fn = entry.pending
        entry.pending = null
        const cleanup = fn()
        entry.cleanup = typeof cleanup === 'function' ? cleanup : null
      }
    }
  }

  async function settle() {
    for (let i = 0; i < 4; i += 1) {
      renderOnce()
      await flushMicrotasks()
    }
    renderOnce()
  }

  return {
    settle,
    renderOnce,
    getTree: () => tree,
    getReviewProps: () => reviewPropsCapture,
    storage,
  }
}

test('用例 1 & 2：先离线生成再关联卷、换卷同编号（I001/I002）均立即作废旧任务与候选', async () => {
  const reviewA = makeReview(10, 'A卷', [
    { item_id: 'I001', source_label: '第一题' },
    { item_id: 'I002', source_label: '第二题' },
  ])
  const reviewB = makeReview(20, 'B卷', [
    { item_id: 'I001', source_label: '第一题' },
    { item_id: 'I002', source_label: '第二题' },
  ])
  let taskSeq = 0
  const mocks = {
    fetchItemAnalysisOverview: async () => ({
      paper_versions: [
        { id: 10, paper_variant: 'A卷', version_no: 1, status: 'draft' },
        { id: 20, paper_variant: 'B卷', version_no: 1, status: 'draft' },
      ],
    }),
    fetchPaperReview: async ({ paperVersionId }) => (paperVersionId === 10 ? reviewA : reviewB),
    generatePaperPrompt: async req => ({
      task: {
        task_id: `paper-t${++taskSeq}`,
        items: req.columns.map((c, idx) => ({
          item_id: c.item_id ?? `I00${idx + 1}`,
          source_label: c.source_label,
          has_answer_column: Boolean(c.has_answer_column),
        })),
      },
      prompt: 'PROMPT',
      warnings: [],
      item_count: req.columns.length,
      prompt_chars: 6,
    }),
    previewPaperResult: async task => ({
      ok: true,
      task_id: task.task_id,
      issues: [],
      summary: 'ok',
      verifiable_total: true,
      verified_total: 10,
      payload: {
        task_id: task.task_id,
        paper_max: 10,
        items: task.items.map(it => ({
          item_id: it.item_id,
          source_label: it.source_label,
          max_points: 5,
          points_source: 'paper',
          reference_answer: 'A',
          status: 'candidate',
        })),
      },
    }),
  }

  const h = mountPanel({ mocks, search: '?exam_key=event:1' })
  await h.settle()

  // 1) 先离线手工输入表头、生成并校验通过
  const textareas = findAll(h.getTree(), n => n.type === 'textarea')
  textareas[0].props.onChange({ target: { value: '第一题\n第二题' } })
  await h.settle()
  findByTestId(h.getTree(), 'generate-prompt').props.onClick()
  await h.settle()
  findByTestId(h.getTree(), 'response-input').props.onChange({ target: { value: '{}' } })
  await h.settle()
  findByTestId(h.getTree(), 'validate-response').props.onClick()
  await h.settle()
  assert.ok(findByTestId(h.getTree(), 'items-preview'), '离线校验应展示预览')
  assert.equal(findByTestId(h.getTree(), 'open-d3-review'), null, '离线任务不得提供进入核对页按钮')

  // 切换到关联卷 A：离线任务与候选立即作废
  findByAria(h.getTree(), '关联试卷版本').props.onChange({ target: { value: '10' } })
  await h.settle()
  assert.equal(findByTestId(h.getTree(), 'task-meta'), null, '离线切到关联卷后旧任务必须作废')
  assert.equal(findByTestId(h.getTree(), 'items-preview'), null, '离线切到关联卷后旧候选必须作废')

  // 2) 在卷 A 生成并校验通过
  findByTestId(h.getTree(), 'generate-prompt').props.onClick()
  await h.settle()
  findByTestId(h.getTree(), 'response-input').props.onChange({ target: { value: '{}' } })
  await h.settle()
  findByTestId(h.getTree(), 'validate-response').props.onClick()
  await h.settle()
  assert.ok(findByTestId(h.getTree(), 'open-d3-review'), '卷 A 校验通过后应可进入核对页')

  // 切到同编号的卷 B：卷 A 的任务、预览、上次结果与核对按钮全部作废
  findByAria(h.getTree(), '关联试卷版本').props.onChange({ target: { value: '20' } })
  await h.settle()
  assert.equal(findByTestId(h.getTree(), 'task-meta'), null, '切到同编号卷 B 后卷 A 任务必须作废')
  assert.equal(findByTestId(h.getTree(), 'items-preview'), null, '切到同编号卷 B 后卷 A 候选必须作废')
  assert.equal(findByTestId(h.getTree(), 'open-d3-review'), null, '切到同编号卷 B 后不得用卷 A 候选打开核对页')
})

test('用例 3：关联卷锁定计分列，尝试交换两列表头被忽略，不会按下标错配旧 ID', async () => {
  const reviewA = makeReview(10, 'A卷', [
    { item_id: 'I001', source_label: '第一题' },
    { item_id: 'I002', source_label: '第二题' },
  ])
  let capturedColumns = null
  const mocks = {
    fetchItemAnalysisOverview: async () => ({
      paper_versions: [{ id: 10, paper_variant: 'A卷', version_no: 1, status: 'draft' }],
    }),
    fetchPaperReview: async () => reviewA,
    generatePaperPrompt: async req => {
      capturedColumns = req.columns
      return {
        task: { task_id: 'paper-locked', items: req.columns },
        prompt: 'PROMPT',
        warnings: [],
        item_count: req.columns.length,
        prompt_chars: 6,
      }
    },
    previewPaperResult: async () => ({ ok: true, task_id: 'paper-locked', issues: [], summary: 'ok', verifiable_total: false, verified_total: null, payload: null }),
  }

  const h = mountPanel({ mocks, search: '?paper_version_id=10&exam_key=event:1' })
  await h.settle()

  const textareas = findAll(h.getTree(), n => n.type === 'textarea')
  assert.equal(textareas[0].props.readOnly, true, '关联卷状态下计分列表头必须锁定只读')
  // 即使尝试触发 onChange 交换两列表头，也应被忽略
  textareas[0].props.onChange({ target: { value: '第二题\n第一题' } })
  await h.settle()

  findByTestId(h.getTree(), 'generate-prompt').props.onClick()
  await h.settle()
  assert.deepEqual(
    capturedColumns.map(c => ({ item_id: c.item_id, source_label: c.source_label })),
    [
      { item_id: 'I001', source_label: '第一题' },
      { item_id: 'I002', source_label: '第二题' },
    ],
  )
})

test('用例 4：旧请求迟到（切到卷 B 后卷 A 的迟到校验响应与加载响应均被丢弃）', async () => {
  const reviewA = makeReview(10, 'A卷', [{ item_id: 'I001', source_label: '卷A第一题' }])
  const reviewB = makeReview(20, 'B卷', [{ item_id: 'I001', source_label: '卷B第一题' }])
  const slowPreviewA = deferred()
  const mocks = {
    fetchItemAnalysisOverview: async () => ({
      paper_versions: [
        { id: 10, paper_variant: 'A卷', version_no: 1, status: 'draft' },
        { id: 20, paper_variant: 'B卷', version_no: 1, status: 'draft' },
      ],
    }),
    fetchPaperReview: async ({ paperVersionId }) => (paperVersionId === 10 ? reviewA : reviewB),
    generatePaperPrompt: async req => ({
      task: { task_id: 'paper-slow-a', items: req.columns },
      prompt: 'PROMPT',
      warnings: [],
      item_count: req.columns.length,
      prompt_chars: 6,
    }),
    previewPaperResult: () => slowPreviewA.promise,
  }

  const h = mountPanel({ mocks, search: '?paper_version_id=10&exam_key=event:1' })
  await h.settle()

  // 在卷 A 发起校验（在途未返回）
  findByTestId(h.getTree(), 'generate-prompt').props.onClick()
  await h.settle()
  findByTestId(h.getTree(), 'response-input').props.onChange({ target: { value: '{}' } })
  await h.settle()
  findByTestId(h.getTree(), 'validate-response').props.onClick()
  await h.settle()

  // 立即切换到卷 B
  findByAria(h.getTree(), '关联试卷版本').props.onChange({ target: { value: '20' } })
  await h.settle()

  // 此时卷 A 的迟到校验响应才回来
  slowPreviewA.resolve({
    ok: true,
    task_id: 'paper-slow-a',
    issues: [],
    summary: 'stale A',
    verifiable_total: true,
    verified_total: 5,
    payload: {
      task_id: 'paper-slow-a',
      items: [{ item_id: 'I001', source_label: '卷A第一题', max_points: 5, points_source: 'paper', reference_answer: 'A', status: 'candidate' }],
    },
  })
  await h.settle()

  assert.equal(findByTestId(h.getTree(), 'items-preview'), null, '迟到的卷 A 校验响应必须被丢弃')
  assert.equal(findByTestId(h.getTree(), 'open-d3-review'), null, '不得用迟到的卷 A 响应打开卷 B 核对页')
})

test('P2 实跑：刷新页面可恢复活跃任务与上次通过结果；非法 UTF-8 文件被拒绝', async () => {
  const reviewA = makeReview(10, 'A卷', [{ item_id: 'I001', source_label: '第一题' }])
  const sharedStorage = createStorage()
  const mocks = {
    fetchItemAnalysisOverview: async () => ({
      paper_versions: [{ id: 10, paper_variant: 'A卷', version_no: 1, status: 'draft' }],
    }),
    fetchPaperReview: async () => reviewA,
    generatePaperPrompt: async req => ({
      task: { task_id: 'paper-persist-1', items: req.columns },
      prompt: 'PROMPT',
      warnings: [],
      item_count: req.columns.length,
      prompt_chars: 6,
    }),
    previewPaperResult: async task => ({
      ok: true,
      task_id: task.task_id,
      issues: [],
      summary: 'ok',
      verifiable_total: true,
      verified_total: 4,
      payload: {
        task_id: task.task_id,
        paper_max: 4,
        items: [{ item_id: 'I001', source_label: '第一题', max_points: 4, points_source: 'paper', reference_answer: 'C', status: 'candidate' }],
      },
    }),
  }

  const h1 = mountPanel({ mocks, search: '?paper_version_id=10&exam_key=event:1', storage: sharedStorage })
  await h1.settle()
  findByTestId(h1.getTree(), 'generate-prompt').props.onClick()
  await h1.settle()

  // 导入非法 UTF-8 字节文件：必须报错且不写入 responseText
  const badBytes = new Uint8Array([0x7b, 0x22, 0x78, 0x22, 0x3a, 0x22, 0xff, 0xfe, 0x22, 0x7d])
  findByTestId(h1.getTree(), 'response-file').props.onChange({
    target: {
      files: [{ name: 'bad.json', size: badBytes.byteLength, arrayBuffer: async () => badBytes.buffer }],
    },
  })
  await h1.settle()
  assert.equal(findByTestId(h1.getTree(), 'response-input').props.value, '', '非法 UTF-8 文件不得写入输入框')
  assert.match(textOf(h1.getTree()), /非法 UTF-8 字节/)

  // 正常提交并校验通过
  findByTestId(h1.getTree(), 'response-input').props.onChange({ target: { value: '{}' } })
  await h1.settle()
  findByTestId(h1.getTree(), 'validate-response').props.onClick()
  await h1.settle()
  assert.ok(findByTestId(h1.getTree(), 'items-preview'))

  // 模拟刷新页面（重新挂载同卷）→ 活跃任务与上次通过结果自动恢复
  const h2 = mountPanel({ mocks, search: '?paper_version_id=10&exam_key=event:1', storage: sharedStorage })
  await h2.settle()
  assert.ok(textOf(findByTestId(h2.getTree(), 'task-meta')).includes('paper-persist-1'), '刷新后应恢复活跃任务号')
  assert.ok(findByTestId(h2.getTree(), 'items-preview'), '刷新后应恢复上次通过结果')
  assert.ok(findByTestId(h2.getTree(), 'open-d3-review'), '恢复的结果应可直接进入核对页')
})

test('同卷重生成任务后丢弃旧校验和文件读取，新任务仍可校验', async () => {
  const item = { item_id: 'I001', source_label: '第一题' }
  const oldPreview = deferred()
  const oldFile = deferred()
  let seq = 0
  const result = task_id => ({
    ok: true, task_id, issues: [], summary: 'ok', verifiable_total: false, verified_total: null,
    payload: { task_id, items: [{ ...item, max_points: 4, points_source: 'paper', reference_answer: task_id }] },
  })
  const mocks = {
    fetchItemAnalysisOverview: async () => ({
      paper_versions: [{ id: 10, paper_variant: 'A卷', version_no: 1, status: 'draft' }],
    }),
    fetchPaperReview: async () => makeReview(10, 'A卷', [item]),
    generatePaperPrompt: async req => ({
      task: { task_id: 'T' + ++seq, items: req.columns },
      prompt: 'PROMPT', warnings: [], item_count: 1, prompt_chars: 6,
    }),
    previewPaperResult: async task => task.task_id === 'T1' ? oldPreview.promise : result(task.task_id),
  }
  const h = mountPanel({ mocks, search: '?paper_version_id=10&exam_key=event:1' })
  const get = id => findByTestId(h.getTree(), id)
  const click = async id => {
    assert.ok(!get(id).props.disabled, id)
    get(id).props.onClick()
    await h.settle()
  }
  await h.settle()
  await click('generate-prompt')
  get('response-input').props.onChange({ target: { value: '{}' } })
  await h.settle()
  await click('validate-response')
  get('response-file').props.onChange({ target: { files: [
    { name: 'old.json', size: 2, arrayBuffer: () => oldFile.promise },
  ] } })
  await click('generate-prompt')
  assert.equal(seq, 2)
  assert.equal(get('validate-response').props.disabled, false)
  oldPreview.resolve(result('T1'))
  oldFile.resolve(new Uint8Array([123, 125]).buffer)
  await h.settle()
  assert.equal(get('items-preview'), null)
  assert.equal(get('open-d3-review'), null)
  assert.equal(get('response-input').props.value, '')
  get('response-input').props.onChange({ target: { value: '{}' } })
  await h.settle()
  await click('validate-response')
  assert.ok(get('items-preview'))
  assert.ok(get('open-d3-review'))
})

test('P2 回归：同任务内粘贴替换 JSON（A 挂起期间改成 INVALID），丢弃 A 且保留历史结果标注，新输入可校验', async () => {
  const item = { item_id: 'I001', source_label: '第一题' }
  const slowA = deferred()
  const slowAWithHistory = deferred()
  const okRes = (ans, pts) => ({
    ok: true,
    task_id: 'T1',
    issues: [],
    summary: `ok-${ans}`,
    verifiable_total: true,
    verified_total: pts,
    payload: {
      task_id: 'T1',
      paper_max: pts,
      items: [{ ...item, max_points: pts, points_source: 'paper', reference_answer: ans, status: 'candidate' }],
    },
  })
  const invalidRes = {
    ok: false,
    task_id: 'T1',
    issues: [{ code: 'invalid_json', path: '$', message: '非合法 JSON' }],
    summary: 'invalid',
    verifiable_total: false,
    verified_total: null,
    payload: null,
  }

  let aCall = 0
  const mocks = {
    fetchItemAnalysisOverview: async () => ({
      paper_versions: [{ id: 10, paper_variant: 'A卷', version_no: 1, status: 'draft' }],
    }),
    fetchPaperReview: async () => makeReview(10, 'A卷', [item]),
    generatePaperPrompt: async req => ({
      task: { task_id: 'T1', items: req.columns },
      prompt: 'PROMPT',
      warnings: [],
      item_count: 1,
      prompt_chars: 6,
    }),
    previewPaperResult: async (_task, text) => {
      if (text === '{"src":"A"}') {
        aCall += 1
        return aCall === 1 ? slowA.promise : slowAWithHistory.promise
      }
      if (text === 'INVALID') return invalidRes
      return okRes('H1', 3)
    },
  }

  const h = mountPanel({ mocks, search: '?paper_version_id=10&exam_key=event:1' })
  const get = id => findByTestId(h.getTree(), id)
  await h.settle()
  get('generate-prompt').props.onClick()
  await h.settle()

  // 场景 A（无历史通过结果）：提交 A 挂起 → 校验期间把输入改成 INVALID → 放行 A
  get('response-input').props.onChange({ target: { value: '{"src":"A"}' } })
  await h.settle()
  get('validate-response').props.onClick()
  await h.settle()
  assert.equal(get('validate-response').props.disabled, true, 'A 校验在途时按钮 busy')

  get('response-input').props.onChange({ target: { value: 'INVALID' } })
  await h.settle()
  assert.equal(get('validate-response').props.disabled, false, '修改输入后立即复位 busy')

  slowA.resolve(okRes('OLD_A', 5))
  await h.settle()
  assert.equal(get('response-input').props.value, 'INVALID')
  assert.equal(get('preview-result'), null, '迟到的 A 成功响应不得显示为本次校验通过')
  assert.equal(get('items-preview'), null, '无历史结果时迟到的 A 不得污染预览表')
  assert.equal(get('open-d3-review'), null, '迟到的 A 不得进入 D3 核对页')

  // 新输入 INVALID 可以立刻正常校验并报错
  get('validate-response').props.onClick()
  await h.settle()
  assert.ok(get('preview-issues'), '新输入 INVALID 应能正常校验并报错')

  // 场景 B（已有历史通过结果 H1）：先校验 H1 通过，再提交 A 挂起 → 改输入为 INVALID → 放行 A
  get('response-input').props.onChange({ target: { value: '{"src":"H1"}' } })
  await h.settle()
  get('validate-response').props.onClick()
  await h.settle()
  assert.ok(textOf(get('items-preview')).includes('本次校验通过的解析结果'))

  get('response-input').props.onChange({ target: { value: '{"src":"A"}' } })
  await h.settle()
  assert.equal(get('preview-result'), null, '编辑文本应清除本次校验提示')
  assert.ok(textOf(get('items-preview')).includes('上次校验通过的结果'), '历史通过结果应明确标为上次结果')

  get('validate-response').props.onClick()
  await h.settle()
  get('response-input').props.onChange({ target: { value: 'INVALID' } })
  await h.settle()
  slowAWithHistory.resolve(okRes('STALE_A', 8))
  await h.settle()
  assert.equal(get('preview-result'), null, '迟到的 A 不得再次显示为本次校验通过')
  const previewText = textOf(get('items-preview'))
  assert.ok(previewText.includes('上次校验通过的结果'), '应继续明确标为上次结果')
  assert.ok(previewText.includes('H1') && !previewText.includes('STALE_A'), '迟到的 A 不得覆盖历史结果 H1')
})

test('P2 回归：同任务内上传文件替换 JSON（A 挂起期间上传文件 B），丢弃 A 且文件 B 可正常校验', async () => {
  const item = { item_id: 'I001', source_label: '第一题' }
  const slowA = deferred()
  const okRes = (ans, pts) => ({
    ok: true,
    task_id: 'T1',
    issues: [],
    summary: `ok-${ans}`,
    verifiable_total: true,
    verified_total: pts,
    payload: {
      task_id: 'T1',
      paper_max: pts,
      items: [{ ...item, max_points: pts, points_source: 'paper', reference_answer: ans, status: 'candidate' }],
    },
  })

  const mocks = {
    fetchItemAnalysisOverview: async () => ({
      paper_versions: [{ id: 10, paper_variant: 'A卷', version_no: 1, status: 'draft' }],
    }),
    fetchPaperReview: async () => makeReview(10, 'A卷', [item]),
    generatePaperPrompt: async req => ({
      task: { task_id: 'T1', items: req.columns },
      prompt: 'PROMPT',
      warnings: [],
      item_count: 1,
      prompt_chars: 6,
    }),
    previewPaperResult: async (_task, text) =>
      text === '{"src":"A"}' ? slowA.promise : okRes('FILE_B', 6),
  }

  const h = mountPanel({ mocks, search: '?paper_version_id=10&exam_key=event:1' })
  const get = id => findByTestId(h.getTree(), id)
  await h.settle()
  get('generate-prompt').props.onClick()
  await h.settle()

  // 1) 提交 A 挂起
  get('response-input').props.onChange({ target: { value: '{"src":"A"}' } })
  await h.settle()
  get('validate-response').props.onClick()
  await h.settle()

  // 2) 上传文件 B 替换输入
  const fileBBytes = new TextEncoder().encode('{"src":"FILE_B"}')
  get('response-file').props.onChange({
    target: {
      files: [{ name: 'b.json', size: fileBBytes.byteLength, arrayBuffer: async () => fileBBytes.buffer }],
    },
  })
  await h.settle()
  assert.equal(get('response-input').props.value, '{"src":"FILE_B"}')
  assert.equal(get('validate-response').props.disabled, false, '上传文件后应复位 busy')

  // 3) 放行迟到的 A 响应：必须被忽略
  slowA.resolve(okRes('STALE_A', 9))
  await h.settle()
  assert.equal(get('preview-result'), null, '上传替换后迟到的 A 不得显示成功提示')
  assert.equal(get('items-preview'), null, '上传替换后迟到的 A 不得进入预览')
  assert.equal(get('open-d3-review'), null, '上传替换后迟到的 A 不得进入 D3 核对')

  // 4) 对文件 B 发起校验：正常通过并带入 FILE_B 候选
  get('validate-response').props.onClick()
  await h.settle()
  assert.ok(textOf(get('items-preview')).includes('FILE_B'))
  assert.ok(get('open-d3-review'))
})

test('额外竞态防护：加载关联卷中禁用生成、切卷丢弃迟到加载、生成中改表单作废旧生成', async () => {
  const reviewA = makeReview(10, 'A卷', [{ item_id: 'I001', source_label: '卷A第一题' }])
  const reviewB = makeReview(20, 'B卷', [{ item_id: 'I001', source_label: '卷B第一题' }])
  const slowReviewA = deferred()
  const slowGen = deferred()
  const mocks = {
    fetchItemAnalysisOverview: async () => ({
      paper_versions: [
        { id: 10, paper_variant: 'A卷', version_no: 1, status: 'draft' },
        { id: 20, paper_variant: 'B卷', version_no: 1, status: 'draft' },
      ],
    }),
    fetchPaperReview: ({ paperVersionId }) =>
      paperVersionId === 10 ? slowReviewA.promise : Promise.resolve(reviewB),
    generatePaperPrompt: () => slowGen.promise,
    previewPaperResult: async () => ({ ok: false, task_id: null, issues: [], summary: '', verifiable_total: false, verified_total: null, payload: null }),
  }

  const h = mountPanel({ mocks, search: '?paper_version_id=10&exam_key=event:1' })
  await h.settle()
  assert.equal(findByTestId(h.getTree(), 'generate-prompt').props.disabled, true, '加载关联卷中禁用生成')

  // 切到卷 B，再放行卷 A 迟到加载
  findByAria(h.getTree(), '关联试卷版本').props.onChange({ target: { value: '20' } })
  await h.settle()
  slowReviewA.resolve(reviewA)
  await h.settle()
  assert.ok(textOf(findByTestId(h.getTree(), 'linked-paper-bar')).includes('B卷'))

  // 发起生成并挂起，随后修改卷别说明 → 作废在途生成
  findByTestId(h.getTree(), 'generate-prompt').props.onClick()
  await h.settle()
  assert.equal(findByTestId(h.getTree(), 'generate-prompt').props.disabled, true)
  const inputs = findAll(h.getTree(), n => n.type === 'input' && n.props.placeholder === '如：第5题为选做题')
  inputs[0].props.onChange({ target: { value: '补充说明' } })
  await h.settle()
  assert.equal(findByTestId(h.getTree(), 'generate-prompt').props.disabled, false, '修改表单应复位生成 busy')
  slowGen.resolve({
    task: { task_id: 'STALE_GEN', items: [{ item_id: 'I001', source_label: '卷B第一题', has_answer_column: false }] },
    prompt: 'OLD',
    warnings: [],
    item_count: 1,
    prompt_chars: 3,
  })
  await h.settle()
  assert.equal(findByTestId(h.getTree(), 'task-meta'), null, '修改表单后迟到的生成响应必须被丢弃')
})
