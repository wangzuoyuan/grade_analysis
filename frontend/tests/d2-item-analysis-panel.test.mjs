// D2 (#18) PR #39 复审 P1 回归测试：切换教学班 / 卷别 / 复用版本后旧预览凭据
// 必须失效，请求未返回时切换也必须丢弃迟到响应/错误且不卡在 busy 状态。
//
// 不引入新依赖：用 typescript 转译真实组件源码，并配合最小确定性 Hooks 运行器
// 挂载 TeachingItemAnalysisPanel、触发 DOM 事件、核对渲染树与 API 调用参数。

import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import ts from 'typescript'
import vm from 'node:vm'

const PANEL_SRC = readFileSync(
  new URL('../src/components/scores/TeachingItemAnalysisPanel.tsx', import.meta.url),
  'utf8',
)

const TRANSPILED = ts.transpileModule(PANEL_SRC, {
  compilerOptions: {
    module: ts.ModuleKind.CommonJS,
    jsx: ts.JsxEmit.React,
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

function makePreviewResponse(token, filename = '合成.xlsx') {
  return {
    token,
    expires_at: '2026-12-31T00:00:00Z',
    exam_name: '高二物理期中',
    paper_variant: 'main',
    filename,
    file_format: 'xlsx',
    sheet_name: 'Sheet1',
    summary: {
      total_rows: 1,
      matched_count: 1,
      absent_count: 0,
      held_count: 0,
      conflict_count: 0,
      duplicate_name_count: 0,
      unmatched_count: 0,
      rounding_diff_count: 0,
      item_count: 2,
      paired_count: 0,
      score_only_count: 2,
      group_count: 0,
    },
    columns: [
      {
        col_index: 0,
        col_letter: 'A',
        header_row_start: 1,
        header_row_end: 1,
        header_top: '1',
        header_bottom: '',
        raw_header: '1',
        col_role: 'item_score',
        override_role: null,
        paired_col_index: null,
        group_key: null,
        group_label: null,
        is_optional: false,
      },
    ],
    items: [],
    groups: [],
    reuse_info: null,
    warnings: [],
    students: [
      {
        row_index: 2,
        student_id_text: '0001',
        student_name: '合成甲',
        identity_id: 1,
        match_status: 'matched',
        row_status: 'committed',
        is_absent: false,
        reported_total: 10,
        computed_total: 10,
        total_diff: 0,
        has_rounding_diff: false,
        check_notes: [],
      },
    ],
  }
}

function makeOverviewResponse(versions = []) {
  return {
    exam_name: '高二物理期中',
    paper_versions: versions,
    selected_paper_version: versions[0] ?? null,
    class_imports: [],
    items: [],
    groups: [],
    held_rows: [],
  }
}

function expandNode(node) {
  let cur = node
  while (cur && typeof cur === 'object' && typeof cur.type === 'function') {
    cur = cur.type(cur.props || {})
  }
  return cur
}

function textOf(node) {
  const n = expandNode(node)
  if (n == null || typeof n === 'boolean') return ''
  if (typeof n === 'string' || typeof n === 'number') return String(n)
  if (Array.isArray(n)) return n.map(textOf).join('')
  if (typeof n === 'object' && n.props) return textOf(n.props.children)
  return ''
}

function findAll(node, predicate, acc = []) {
  const n = expandNode(node)
  if (n == null || typeof n === 'boolean') return acc
  if (Array.isArray(n)) {
    for (const child of n) findAll(child, predicate, acc)
    return acc
  }
  if (typeof n === 'object' && 'type' in n) {
    if (predicate(n)) acc.push(n)
    if (n.props && n.props.children !== undefined) {
      findAll(n.props.children, predicate, acc)
    }
  }
  return acc
}

function findByAriaLabel(tree, label) {
  return findAll(tree, (n) => n.props && n.props['aria-label'] === label)[0] ?? null
}

function findButtonByText(tree, label) {
  return findAll(tree, (n) => n.type === 'button' && textOf(n).includes(label))[0] ?? null
}

async function flushMicrotasks(rounds = 6) {
  for (let i = 0; i < rounds; i += 1) {
    await new Promise((r) => setImmediate(r))
  }
}

function mountPanel(apiMocks, initialProps) {
  const states = []
  const refs = []
  const effects = []
  let hookIdx = 0
  let refIdx = 0
  let effIdx = 0
  let props = { ...initialProps }
  let tree = null

  const React = {
    createElement(type, elProps, ...children) {
      const mergedProps = { ...(elProps || {}) }
      if (children.length === 1) {
        mergedProps.children = children[0]
      } else if (children.length > 1) {
        mergedProps.children = children
      }
      return { type, props: mergedProps }
    },
    useState(initial) {
      const i = hookIdx++
      if (!(i in states)) {
        states[i] = typeof initial === 'function' ? initial() : initial
      }
      const setState = (val) => {
        states[i] = typeof val === 'function' ? val(states[i]) : val
      }
      return [states[i], setState]
    },
    useRef(initial) {
      const i = refIdx++
      if (!(i in refs)) {
        refs[i] = { current: initial }
      }
      return refs[i]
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
        const entry = { deps, cleanup: null, pending: fn }
        effects[i] = entry
      }
    },
  }

  const passthrough = (tag) => ({ children, ...rest }) => React.createElement(tag, rest, children)
  const icon = () => () => null

  const customRequire = (id) => {
    if (id === 'react') return React
    if (id === 'lucide-react') {
      return { AlertCircle: icon(), ArrowLeft: icon(), CheckCircle2: icon(), ClipboardList: icon(), FileSpreadsheet: icon(), RotateCcw: icon(), Upload: icon() }
    }
    if (id === '@/lib/item-analysis-api') return apiMocks
    if (id === '@/components/link/error-text') {
      return { apiErrorMessage: (e) => (e && e.message ? e.message : String(e)) }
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
    if (id === '@/components/ui/table') {
      return {
        Table: passthrough('table'),
        TableBody: passthrough('tbody'),
        TableCell: passthrough('td'),
        TableHead: passthrough('th'),
        TableHeader: passthrough('thead'),
        TableRow: passthrough('tr'),
      }
    }
    if (id === '@/components/scores/PaperItemReviewPanel') {
      return { PaperItemReviewPanel: passthrough('div') }
    }
    if (id === '@/components/scores/ItemStatsWorkspace') {
      return { ItemStatsWorkspace: passthrough('div') }
    }
    throw new Error(`Unexpected require in test harness: ${id}`)
  }

  const mod = { exports: {} }
  vm.runInNewContext(TRANSPILED, {
    exports: mod.exports,
    module: mod,
    require: customRequire,
    React,
    console,
    Number,
    String,
    Object,
    Array,
    JSON,
    Promise,
  })
  const Component = mod.exports.TeachingItemAnalysisPanel

  async function render() {
    hookIdx = 0
    refIdx = 0
    effIdx = 0
    tree = Component(props)
    for (const eff of effects) {
      if (eff && eff.pending) {
        const fn = eff.pending
        eff.pending = null
        eff.cleanup = fn() || null
      }
    }
    await flushMicrotasks()
    hookIdx = 0
    refIdx = 0
    effIdx = 0
    tree = Component(props)
    return tree
  }

  return {
    getTree: () => tree,
    render,
    async updateProps(next) {
      props = { ...props, ...next }
      return render()
    },
  }
}

const BASE_PROPS = {
  examKey: 'event:1',
  examLabel: '高二物理期中',
  academicYearId: 1,
  classes: [
    { id: 1, label: '高二物理1班' },
    { id: 2, label: '高二物理2班' },
  ],
  defaultClassId: 1,
  onBack: () => {},
}

test('PR #39 P1: 1班完成预览后切到2班，旧预览与确认按钮立即清除且不会提交1班凭据', async () => {
  const previewCalls = []
  const confirmCalls = []
  const app = mountPanel(
    {
      fetchItemAnalysisOverview: async () => makeOverviewResponse(),
      previewItemScoreImport: async (params) => {
        previewCalls.push(params)
        return makePreviewResponse(`token-class-${String(params.teachingClassId)}`)
      },
      confirmItemScoreImport: async (token) => {
        confirmCalls.push(token)
        return { success: true, paper_version_id: 10, class_import_id: 20, summary: makePreviewResponse(token).summary }
      },
      revertItemClassImport: async () => ({ success: true, already_reverted: false, import_id: 1 }),
    },
    BASE_PROPS,
  )

  let tree = await app.render()
  // 选择文件并解析预览（1班）
  findByAriaLabel(tree, '选择小题分表格').props.onChange({
    target: { files: [{ name: '一班.xlsx' }] },
  })
  tree = await app.render()
  await findButtonByText(tree, '解析并预览').props.onClick()
  tree = await app.render()

  assert.equal(previewCalls.length, 1)
  assert.equal(previewCalls[0].teachingClassId, 1)
  const confirmBtn1 = findButtonByText(tree, '确认入库')
  assert.ok(confirmBtn1, '1班预览完成后应显示确认入库按钮')
  assert.equal(confirmBtn1.props.disabled, false)

  // 切到 2 班：旧预览与确认按钮必须立即清除，且不调用 confirmItemScoreImport
  const classSelect = findByAriaLabel(tree, '小题导入教学班')
  classSelect.props.onChange({ target: { value: '2' } })
  tree = await app.render()

  assert.equal(findByAriaLabel(tree, '小题导入教学班').props.value, '2')
  assert.equal(findButtonByText(tree, '确认入库'), null, '切到2班后不得保留1班确认按钮')
  assert.equal(textOf(tree).includes('导入预览 ·'), false, '切到2班后不得继续展示1班预览卡片')

  // 即使保留了切班前的按钮闭包并误触发点击，也必须拒绝提交 1 班凭据
  await confirmBtn1.props.onClick()
  tree = await app.render()
  assert.deepEqual(confirmCalls, [], '绝不允许提交已失效的 1 班预览凭据')
})

test('PR #39 P1: 预览请求在途时切班，丢弃迟到响应与迟到报错且2班不被卡在 busy', async () => {
  const req1 = deferred()
  const req2 = deferred()
  const previewCalls = []
  const confirmCalls = []

  const app = mountPanel(
    {
      fetchItemAnalysisOverview: async () => makeOverviewResponse(),
      previewItemScoreImport: (params) => {
        previewCalls.push(params)
        return previewCalls.length === 1 ? req1.promise : req2.promise
      },
      confirmItemScoreImport: async (token) => {
        confirmCalls.push(token)
        return { success: true, paper_version_id: 10, class_import_id: 21, summary: makePreviewResponse(token).summary }
      },
      revertItemClassImport: async () => ({ success: true, already_reverted: false, import_id: 1 }),
    },
    BASE_PROPS,
  )

  let tree = await app.render()
  findByAriaLabel(tree, '选择小题分表格').props.onChange({
    target: { files: [{ name: '一班.xlsx' }] },
  })
  tree = await app.render()

  // 发起 1 班预览请求（暂不 resolve）
  const p1Promise = findButtonByText(tree, '解析并预览').props.onClick()
  tree = await app.render()
  assert.equal(findButtonByText(tree, '解析中…').props.disabled, true)

  // 请求未返回时切到 2 班：立即解除 busy，预览按钮恢复可用
  findByAriaLabel(tree, '小题导入教学班').props.onChange({ target: { value: '2' } })
  tree = await app.render()
  assert.equal(findButtonByText(tree, '解析并预览').props.disabled, false, '切班后不得被1班在途请求卡住')

  // 1 班迟到响应到达：必须丢弃，不得显示预览卡片或确认按钮
  req1.resolve(makePreviewResponse('token-class-1'))
  await p1Promise
  tree = await app.render()
  assert.equal(findButtonByText(tree, '确认入库'), null, '1班迟到响应不得渲染确认按钮')
  assert.equal(textOf(tree).includes('导入预览 ·'), false, '1班迟到响应不得渲染预览卡片')
  assert.deepEqual(confirmCalls, [])

  // 验证迟到报错也被丢弃（不污染 2 班状态）
  const p2Promise = findButtonByText(tree, '解析并预览').props.onClick()
  tree = await app.render()
  findByAriaLabel(tree, '小题导入教学班').props.onChange({ target: { value: '1' } })
  tree = await app.render()
  req2.reject(new Error('2班迟到错误'))
  await p2Promise
  tree = await app.render()
  assert.equal(textOf(tree).includes('2班迟到错误'), false, '在途请求被切班作废后，迟到错误不得污染当前视图')
})

test('PR #39 P1: 切到 2 班重新预览后，确认入库仅提交 2 班凭据', async () => {
  const previewCalls = []
  const confirmCalls = []

  const app = mountPanel(
    {
      fetchItemAnalysisOverview: async () => makeOverviewResponse(),
      previewItemScoreImport: async (params) => {
        previewCalls.push(params)
        return makePreviewResponse(`token-class-${String(params.teachingClassId)}`)
      },
      confirmItemScoreImport: async (token) => {
        confirmCalls.push(token)
        return { success: true, paper_version_id: 10, class_import_id: 22, summary: makePreviewResponse(token).summary }
      },
      revertItemClassImport: async () => ({ success: true, already_reverted: false, import_id: 1 }),
    },
    BASE_PROPS,
  )

  let tree = await app.render()
  findByAriaLabel(tree, '选择小题分表格').props.onChange({
    target: { files: [{ name: '成绩表.xlsx' }] },
  })
  tree = await app.render()

  // 1 班预览
  await findButtonByText(tree, '解析并预览').props.onClick()
  tree = await app.render()
  assert.equal(previewCalls[0].teachingClassId, 1)

  // 切到 2 班并重新预览、确认
  findByAriaLabel(tree, '小题导入教学班').props.onChange({ target: { value: '2' } })
  tree = await app.render()
  assert.equal(findButtonByText(tree, '确认入库'), null)

  await findButtonByText(tree, '解析并预览').props.onClick()
  tree = await app.render()
  assert.equal(previewCalls.length, 2)
  assert.equal(previewCalls[1].teachingClassId, 2)

  await findButtonByText(tree, '确认入库').props.onClick()
  tree = await app.render()
  assert.deepEqual(confirmCalls, ['token-class-2'], '必须仅提交 2 班的新预览凭据')
})

test('PR #39 P1: 切换卷别或复用版本时，在途迟到预览响应也会被丢弃', async () => {
  const reqVariant = deferred()
  const reqReuse = deferred()
  let callCount = 0

  const app = mountPanel(
    {
      fetchItemAnalysisOverview: async () =>
        makeOverviewResponse([
          { id: 101, paper_variant: 'A卷', version_no: 1, status: 'draft', paper_max: null, source_label: 'a.xlsx', created_at: null },
        ]),
      previewItemScoreImport: () => {
        callCount += 1
        return callCount === 1 ? reqVariant.promise : reqReuse.promise
      },
      confirmItemScoreImport: async () => {
        throw new Error('不应触发确认')
      },
      revertItemClassImport: async () => ({ success: true, already_reverted: false, import_id: 1 }),
    },
    BASE_PROPS,
  )

  let tree = await app.render()
  findByAriaLabel(tree, '选择小题分表格').props.onChange({
    target: { files: [{ name: '一班.xlsx' }] },
  })
  tree = await app.render()

  // 发起预览期间切换卷别
  const pVariant = findButtonByText(tree, '解析并预览').props.onClick()
  tree = await app.render()
  findByAriaLabel(tree, '卷别').props.onChange({ target: { value: 'B卷' } })
  tree = await app.render()
  reqVariant.resolve(makePreviewResponse('stale-variant-token'))
  await pVariant
  tree = await app.render()
  assert.equal(findButtonByText(tree, '确认入库'), null, '切换卷别后的迟到预览响应必须丢弃')

  // 发起预览期间切换复用版本
  const pReuse = findButtonByText(tree, '解析并预览').props.onClick()
  tree = await app.render()
  findByAriaLabel(tree, '复用同卷标注').props.onChange({ target: { value: '101' } })
  tree = await app.render()
  reqReuse.resolve(makePreviewResponse('stale-reuse-token'))
  await pReuse
  tree = await app.render()
  assert.equal(findButtonByText(tree, '确认入库'), null, '切换复用版本后的迟到预览响应必须丢弃')
})

test('PR #39 P2: 修改列角色后重解析失败，旧凭据立即禁止提交，重试成功后仅提交新凭据', async () => {
  const previewCalls = []
  const confirmCalls = []
  let attempt = 0

  const app = mountPanel(
    {
      fetchItemAnalysisOverview: async () => makeOverviewResponse(),
      previewItemScoreImport: async (params) => {
        attempt += 1
        previewCalls.push(params)
        if (attempt === 2) {
          throw new Error('网络抖动，重解析失败')
        }
        return makePreviewResponse(`token-attempt-${String(attempt)}`)
      },
      confirmItemScoreImport: async (token) => {
        confirmCalls.push(token)
        return { success: true, paper_version_id: 10, class_import_id: 30, summary: makePreviewResponse(token).summary }
      },
      revertItemClassImport: async () => ({ success: true, already_reverted: false, import_id: 1 }),
    },
    BASE_PROPS,
  )

  let tree = await app.render()
  findByAriaLabel(tree, '选择小题分表格').props.onChange({
    target: { files: [{ name: '一班.xlsx' }] },
  })
  tree = await app.render()

  // 第 1 次预览成功
  await findButtonByText(tree, '解析并预览').props.onClick()
  tree = await app.render()
  assert.equal(findButtonByText(tree, '确认入库').props.disabled, false)

  // 修改列 A 角色为 ignored，触发第 2 次预览并失败
  const roleSelect = findByAriaLabel(tree, '列 A 角色')
  assert.ok(roleSelect)
  await roleSelect.props.onChange({ target: { value: 'ignored' } })
  tree = await app.render()

  // 下拉保持 ignored，确认按钮必须立即禁用，且点击也不会提交第 1 次的 token
  assert.equal(findByAriaLabel(tree, '列 A 角色').props.value, 'ignored')
  const disabledConfirm = findButtonByText(tree, '确认入库')
  assert.ok(disabledConfirm)
  assert.equal(disabledConfirm.props.disabled, true, '列角色重解析失败后确认按钮必须禁用')
  await disabledConfirm.props.onClick()
  tree = await app.render()
  assert.deepEqual(confirmCalls, [], '重解析失败后绝不允许提交修改前的旧凭据')

  // 重试「解析并预览」成功（第 3 次），确认按钮恢复可用并仅提交新凭据
  await findButtonByText(tree, '解析并预览').props.onClick()
  tree = await app.render()
  const enabledConfirm = findButtonByText(tree, '确认入库')
  assert.equal(enabledConfirm.props.disabled, false)
  await enabledConfirm.props.onClick()
  tree = await app.render()
  assert.deepEqual(confirmCalls, ['token-attempt-3'], '重试成功后必须仅提交最新凭据')
})
