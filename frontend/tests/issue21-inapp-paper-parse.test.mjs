// 系统内试卷解析（D5 / #21）前端单元测试与契约回归：
// 1. 纯函数 precheckMaterialFile 与枚举标签；
// 2. 双通道容器 PaperParseWorkspace：切换模式不触发任何网络转发；
// 3. 页面与入口接线：page.tsx 同时挂载双通道，TeachingItemAnalysisPanel
//    保留 teaching-external-ai-entry 并新增 teaching-inapp-parse-entry；
// 4. InAppPaperParsePanel 核心交互：未验证图像模型拦截、发送前清单确认门、
//    失败/取消不覆盖上次有效候选、复用 D3 PaperItemReviewPanel 不自动确认。

import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import ts from 'typescript'
import vm from 'node:vm'

const read = p => readFileSync(new URL(p, import.meta.url), 'utf8')
const compile = src =>
  ts.transpileModule(src, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2020,
      esModuleInterop: true,
    },
  }).outputText

const apiSrc = read('../src/lib/paper-inapp-api.ts')
const api = {}
new Function('exports', compile(apiSrc))(api)

const panelSrc = read('../src/components/paper/InAppPaperParsePanel.tsx')
const workspaceSrc = read('../src/components/paper/PaperParseWorkspace.tsx')
const pageSrc = read('../src/app/teaching/paper-parse/page.tsx')
const itemPanelSrc = read('../src/components/scores/TeachingItemAnalysisPanel.tsx')

test('材料文件预检：仅放行 PDF/PNG/JPEG/WebP 且限制空文件与 20MB 上限', () => {
  assert.equal(api.precheckMaterialFile({ name: 'paper.pdf', size: 1024, type: 'application/pdf' }), null)
  assert.equal(api.precheckMaterialFile({ name: 'p1.png', size: 512, type: 'image/png' }), null)
  assert.equal(api.precheckMaterialFile({ name: 'p2.jpg', size: 512, type: 'image/jpeg' }), null)
  assert.equal(api.precheckMaterialFile({ name: 'p3.webp', size: 512, type: 'image/webp' }), null)
  assert.match(api.precheckMaterialFile({ name: 'empty.pdf', size: 0, type: 'application/pdf' }), /为空/)
  assert.match(
    api.precheckMaterialFile({ name: 'huge.pdf', size: 25 * 1024 * 1024, type: 'application/pdf' }),
    /20 MB/,
  )
  assert.match(api.precheckMaterialFile({ name: 'scores.xlsx', size: 100, type: 'application/vnd.ms-excel' }), /格式不支持/)
})

test('枚举与错误提示完整：覆盖全部 5 类 answer_layout 与 8 类内容块', () => {
  for (const key of ['embedded', 'separate', 'both', 'none', 'uncertain']) {
    assert.ok(api.ANSWER_LAYOUT_LABELS[key], `缺少 answer_layout 文案：${key}`)
  }
  const blockValues = api.BLOCK_TYPE_OPTIONS.map(o => o.value)
  for (const b of ['stem', 'diagram', 'answer_area', 'embedded_answer', 'solution', 'rubric', 'header_notes', 'ignore']) {
    assert.ok(blockValues.includes(b), `缺少内容块类型：${b}`)
  }
  for (const err of ['timeout', 'rate_limited', 'truncated', 'cancelled', 'invalid_json', 'validation_failed']) {
    assert.ok(api.RUN_ERROR_HINTS[err], `缺少错误提示：${err}`)
  }
})

test('双通道切换与入口接线：保留外部 AI 通道，切换不自动转发任何材料', () => {
  assert.match(pageSrc, /ExternalAiParsePanel/, 'page.tsx 须继续包含外部 AI 通道')
  assert.match(pageSrc, /InAppPaperParsePanel/, 'page.tsx 须包含系统内解析通道')
  assert.match(pageSrc, /PaperParseWorkspace/, 'page.tsx 须使用双通道切换容器')
  assert.doesNotMatch(workspaceSrc, /fetch\(/, '双通道切换容器不得发起任何网络请求或自动转发材料')
  assert.match(workspaceSrc, /不会自动转发任何材料/)

  assert.match(itemPanelSrc, /data-slot="teaching-external-ai-entry"/, '须保留外部 AI 入口')
  assert.match(itemPanelSrc, /data-slot="teaching-inapp-parse-entry"/, '须新增系统内解析入口')
  assert.match(itemPanelSrc, /\/teaching\/paper-parse\?mode=inapp&paper_version_id=/, '系统内解析入口须携带 mode=inapp 与 paper_version_id')
})

test('系统内解析面板契约：C3 图像验证门、发送前清单确认、复用 D3 核对页且不自动确认', () => {
  assert.match(panelSrc, /image_verified/, '须展示 C3 图像能力验证状态')
  assert.match(panelSrc, /前往 AI 模型设置/, '模型未就绪时须引导至设置页')
  assert.match(panelSrc, /改用外部 AI（不转发材料）/, '须提供显式切回外部通道按钮且声明不转发')
  assert.match(panelSrc, /prepareInAppManifest/, '发送前须生成确认清单')
  assert.match(panelSrc, /confirm_token/, '执行请求须携带 confirm_token 防篡改')
  assert.match(panelSrc, /cancelInAppParse/, '须支持取消在途解析')
  assert.match(panelSrc, /deleteInAppSession/, '须支持清理临时材料')
  assert.match(panelSrc, /<PaperItemReviewPanel/, '须复用 D3 共用题目核对页')
  assert.match(panelSrc, /未写入正式数据|不会自动确认/, '须显式提示未自动确认')
  assert.match(panelSrc, /模拟调用/, '须区分模拟调用与真实读图验证结果')
})

function findAllNodes(node, pred, out = []) {
  if (!node || typeof node !== 'object') return out
  if (Array.isArray(node)) {
    for (const c of node) findAllNodes(c, pred, out)
    return out
  }
  if (pred(node)) out.push(node)
  if (node.props && node.props.children !== undefined) {
    findAllNodes(node.props.children, pred, out)
  }
  return out
}

function findTestId(tree, id) {
  return findAllNodes(tree, n => n.props && n.props['data-testid'] === id)[0] ?? null
}

function nodeText(node) {
  if (node == null || typeof node === 'boolean') return ''
  if (typeof node === 'string' || typeof node === 'number') return String(node)
  if (Array.isArray(node)) return node.map(nodeText).join('')
  if (node.props) return nodeText(node.props.children)
  return ''
}

function mountComponent(tsxSrc, { mocks = {}, search = '' } = {}) {
  const states = []
  const refs = []
  const effects = []
  let sIdx = 0
  let rIdx = 0
  let eIdx = 0

  const react = {
    createElement(type, props, ...children) {
      const flat = children.length === 0 ? undefined : children.length === 1 ? children[0] : children
      return { type, props: { ...(props || {}), ...(flat !== undefined ? { children: flat } : {}) } }
    },
    Fragment: Symbol.for('react.fragment'),
    useState(init) {
      const i = sIdx++
      if (!(i in states)) states[i] = typeof init === 'function' ? init() : init
      const setter = val => {
        states[i] = typeof val === 'function' ? val(states[i]) : val
      }
      return [states[i], setter]
    },
    useRef(init) {
      const i = rIdx++
      if (!(i in refs)) refs[i] = { current: init }
      return refs[i]
    },
    useMemo(fn) {
      return fn()
    },
    useEffect(fn, deps) {
      const i = eIdx++
      const prev = effects[i]
      const changed = !prev || !deps || deps.some((d, k) => !Object.is(d, prev.deps?.[k]))
      effects[i] = { fn, deps, dirty: changed }
    },
  }

  let fetchCalls = 0
  const compiled = ts.transpileModule(tsxSrc, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      jsx: ts.JsxEmit.React,
      target: ts.ScriptTarget.ES2020,
      esModuleInterop: true,
    },
  }).outputText

  const mod = { exports: {} }
  const ctx = vm.createContext({
    module: mod,
    exports: mod.exports,
    React: react,
    require(id) {
      if (id === 'react') return react
      if (id in mocks) return mocks[id]
      if (id === 'lucide-react') return new Proxy({}, { get: (_, k) => k })
      if (id === 'next/link') return { __esModule: true, default: props => react.createElement('a', props, props.children) }
      if (id.startsWith('@/components/ui/')) return new Proxy({}, { get: (_, k) => k })
      throw new Error(`Unexpected import in test: ${id}`)
    },
    window: {
      location: { search, href: `http://127.0.0.1:3000/teaching/paper-parse${search}` },
      history: { replaceState() {} },
      addEventListener() {},
      removeEventListener() {},
      dispatchEvent() {},
      setInterval: () => 1,
      clearInterval() {},
    },
    URL,
    URLSearchParams,
    CustomEvent: class CustomEvent { constructor(type, opts) { this.type = type; this.detail = opts?.detail } },
    fetch: () => {
      fetchCalls += 1
      throw new Error('fetch should not be called')
    },
    console,
  })
  vm.runInContext(compiled, ctx)

  function render(Comp, props = {}) {
    sIdx = 0
    rIdx = 0
    eIdx = 0
    const tree = Comp(props)
    for (const e of effects) {
      if (e && e.dirty) {
        e.dirty = false
        e.fn()
      }
    }
    return tree
  }

  return { exports: mod.exports, render, getFetchCalls: () => fetchCalls }
}

test('运行时：PaperParseWorkspace 切换双通道保持面板挂载且不触发任何 fetch 或自动转发', () => {
  const h = mountComponent(workspaceSrc, { search: '?mode=inapp' })
  const Comp = h.exports.PaperParseWorkspace
  const extNode = { type: 'div', props: { 'data-testid': 'mock-ext' } }
  const inAppNode = { type: 'div', props: { 'data-testid': 'mock-inapp' } }

  let tree = h.render(Comp, { externalPanel: extNode, inAppPanel: inAppNode })
  tree = h.render(Comp, { externalPanel: extNode, inAppPanel: inAppNode })
  const inAppSlot1 = findTestId(tree, 'panel-slot-inapp')
  const extSlot1 = findTestId(tree, 'panel-slot-external')
  assert.ok(inAppSlot1 && extSlot1, '双通道面板均须保持挂载以保留会话状态')
  assert.equal(inAppSlot1.props.hidden, false, 'mode=inapp 时系统内解析面板可见')
  assert.equal(extSlot1.props.hidden, true, 'mode=inapp 时外部 AI 面板隐藏')

  findTestId(tree, 'tab-mode-external').props.onClick()
  tree = h.render(Comp, { externalPanel: extNode, inAppPanel: inAppNode })
  assert.equal(findTestId(tree, 'panel-slot-external').props.hidden, false, '点击后外部 AI 面板可见')
  assert.equal(findTestId(tree, 'panel-slot-inapp').props.hidden, true, '点击后系统内面板隐藏但不卸载')
  assert.ok(findTestId(tree, 'mock-inapp'), '切回前系统内面板节点仍保留在树中')
  assert.equal(h.getFetchCalls(), 0, '双通道切换不得发起任何网络请求或自动转发')
})

test('运行时：InAppPaperParsePanel 在创建会话进行中切换作用域时会复位 busy 并丢弃迟到响应', async () => {
  let resolveCreate
  const pendingCreate = new Promise(res => {
    resolveCreate = res
  })
  let currentAy = 1
  const h = mountComponent(panelSrc, {
    search: '?mode=inapp',
    mocks: {
      '@/lib/workspace': {
        useWorkspace: () => ({ filter: { academic_year_id: currentAy }, scope: { subject: '物理' } }),
      },
      '@/lib/api-v1': { listManagedExams: async () => ({ exams: [] }) },
      '@/lib/item-analysis-api': {
        fetchItemAnalysisOverview: async () => ({ paper_versions: [] }),
        fetchPaperReview: async () => { throw new Error('unused') },
        confirmPaperItems: async () => ({}),
        confirmPaperGroups: async () => ({}),
        confirmPaperMax: async () => ({}),
        confirmWholePaper: async () => ({}),
        unconfirmPaper: async () => ({}),
      },
      '@/lib/paper-channel-api': {
        buildCandidateReviewDraft: () => null,
        isTaskAlignedWithPaper: () => false,
        parseCatalogText: () => [],
        parseColumnsText: () => ({ columns: [{ source_label: '第1题' }], errors: [] }),
      },
      '@/lib/paper-inapp-api': {
        ...api,
        fetchInAppModelStatus: async () => ({
          purpose: 'paper_parse',
          configured: true,
          image_verified: true,
          ready: true,
          connection_id: 1,
          connection_name: '测试模型',
          provider: 'openai',
          base_url_display: 'https://v.example.invalid/v1',
          model: 'v1',
          image_tested_at: '2026-12-25T00:00:00',
          image_test_detail: 'ok',
          detail: 'ok',
        }),
        createInAppSession: () => pendingCreate,
      },
      '@/components/scores/PaperItemReviewPanel': { PaperItemReviewPanel: () => null },
    },
  })

  const Comp = h.exports.InAppPaperParsePanel
  h.render(Comp, {})
  await new Promise(r => setImmediate(r))
  let tree = h.render(Comp, {})
  // 点击创建会话进入 busy=true
  findTestId(tree, 'create-inapp-session-btn').props.onClick()
  tree = h.render(Comp, {})
  assert.equal(findTestId(tree, 'create-inapp-session-btn').props.disabled, true, '创建进行中按钮应禁用')

  // 在途期间切换学年 → 触发作用域重置，busy 必须立即复位为 false
  currentAy = 2
  h.render(Comp, {})
  tree = h.render(Comp, {})
  assert.equal(findTestId(tree, 'create-inapp-session-btn').props.disabled, false, '切换作用域后 busy 必须立即复位')

  // 旧请求迟到返回必须被丢弃，不污染新作用域
  resolveCreate({
    session_id: 'stale12345678901234567890',
    academic_year_id: 1,
    subject: '物理',
    paper_version_id: null,
    exam_name: '',
    paper_label: '正卷',
    notes: null,
    task: { task_id: 'paper-stale', items: [{ item_id: 'I001', source_label: '第1题', has_answer_column: false }] },
    catalog: [],
    deid_warnings: [],
    files: [],
    pages: [],
    included_page_count: 0,
    has_paper_page: false,
    total_bytes: 0,
    limits: { max_file_bytes: 1, max_session_bytes: 1, max_files_per_session: 1, max_pages_per_file: 1, max_total_pages: 1 },
    confirm_token: 'tok',
    model_status: null,
    run: { status: 'idle', run_id: null, started_at: null, finished_at: null, execution_mode: null, target_model: null, error_code: null, error_message: null, retryable: false, issues: [], summary: '' },
    last_valid_result: null,
    created_at: '',
    updated_at: '',
  })
  await new Promise(r => setImmediate(r))
  tree = h.render(Comp, {})
  assert.equal(findTestId(tree, 'inapp-session-meta'), null, '迟到的旧作用域会话响应必须被丢弃')
})

test('运行时：InAppPaperParsePanel 在 image_verified=false 时明确拦截并引导至 /settings', async () => {
  const h = mountComponent(panelSrc, {
    search: '?mode=inapp',
    mocks: {
      '@/lib/workspace': { useWorkspace: () => ({ filter: { academic_year_id: 1 }, scope: { subject: '物理' } }) },
      '@/lib/api-v1': { listManagedExams: async () => ({ exams: [] }) },
      '@/lib/item-analysis-api': {
        fetchItemAnalysisOverview: async () => ({ paper_versions: [] }),
        fetchPaperReview: async () => { throw new Error('unused') },
        confirmPaperItems: async () => ({}),
        confirmPaperGroups: async () => ({}),
        confirmPaperMax: async () => ({}),
        confirmWholePaper: async () => ({}),
        unconfirmPaper: async () => ({}),
      },
      '@/lib/paper-channel-api': {
        buildCandidateReviewDraft: () => null,
        isTaskAlignedWithPaper: () => false,
        parseCatalogText: () => [],
        parseColumnsText: () => ({ columns: [{ source_label: '第1题' }], errors: [] }),
      },
      '@/lib/paper-inapp-api': {
        ...api,
        fetchInAppModelStatus: async () => ({
          purpose: 'paper_parse',
          configured: true,
          image_verified: false,
          ready: false,
          connection_id: 7,
          connection_name: '仅文字模型',
          provider: 'openai',
          base_url_display: 'https://text-only.example.invalid/v1',
          model: 'text-only-v1',
          image_tested_at: '',
          image_test_detail: '',
          detail: '当前绑定的试卷解析模型尚未通过图像能力实测（image_verified=false）',
        }),
      },
      '@/components/scores/PaperItemReviewPanel': { PaperItemReviewPanel: () => null },
    },
  })

  const Comp = h.exports.InAppPaperParsePanel
  h.render(Comp, {})
  await new Promise(r => setImmediate(r))
  h.render(Comp, {})
  await new Promise(r => setImmediate(r))
  const tree = h.render(Comp, {})
  const banner = findTestId(tree, 'inapp-model-status-banner')
  assert.ok(banner, '应显示模型就绪横幅')
  assert.match(nodeText(banner), /未通过读图验证|图像未验证/)
  const settingsLink = findAllNodes(tree, n => n.props && n.props.href === '/settings')
  assert.ok(settingsLink.length >= 1, '未验证图像能力时须提供前往 /settings 的入口')
  assert.equal(findTestId(tree, 'run-inapp-parse-btn'), null, '未生成清单且未验证模型时不得出现发送按钮')
})
