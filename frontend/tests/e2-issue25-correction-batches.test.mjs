/**
 * E2 (#25) 前端契约与交互源码回归测试：
 * - CorrectionAssignDialog：三模式（个人失分题/指定题/全卷）、无种类/专题、先预览后确认、取消清理 token、防重复点击；
 * - CorrectionStudentSheet：提交状态与逐题改对状态分离展示、显示冻结分值/来源版本/历史移出区；
 * - CorrectionSyncDialog：差异核对需教师明确确认更新、保留已交与历史说明；
 * - 入口接线：ItemStatsWorkspace（矩阵工具栏 + 抽屉底部）、student/[id]/page.tsx、
 *   HomeworkEntryPanel（关联试卷 + 无明细普通订正）、AssignmentTable（点姓名开题单 + 重新核分差异按钮）。
 */
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { fileURLToPath } from 'node:url'
import vm from 'node:vm'
import test from 'node:test'

const require = createRequire(import.meta.url)
const ts = require('typescript')

const read = (rel) => readFileSync(new URL(rel, import.meta.url), 'utf8')

const ASSIGN_SRC = read('../src/components/homework/CorrectionAssignDialog.tsx')
const SHEET_SRC = read('../src/components/homework/CorrectionStudentSheet.tsx')
const SYNC_SRC = read('../src/components/homework/CorrectionSyncDialog.tsx')
const ENTRY_CARD_SRC = read('../src/components/homework/HomeworkCorrectionEntryCard.tsx')
const ENTRY_PANEL_SRC = read('../src/components/homework/HomeworkEntryPanel.tsx')
const TABLE_SRC = read('../src/components/homework/AssignmentTable.tsx')
const MATRIX_SRC = read('../src/components/scores/ItemStatsWorkspace.tsx')
const PROFILE_SRC = read('../src/app/student/[id]/page.tsx')
const API_SRC = read('../src/lib/api-v1.ts')

test('API client exposes all E2 correction endpoints and source-paper fields', () => {
  for (const needle of [
    'export function homeworkCorrectionPapers(',
    'export function homeworkCorrectionPreview(',
    'export function homeworkCorrectionCancelPreview(',
    'export function homeworkCorrectionConfirm(',
    'export function homeworkStudentCorrectionItems(',
    'export function homeworkPatchStudentCorrectionItems(',
    'export function homeworkCorrectionSyncPreview(',
    'export function homeworkCorrectionSyncConfirm(',
    'source_paper_version_id?: number | null',
    'paper_regraded?: boolean',
    'correction_item_count?: number | null',
  ]) {
    assert.ok(API_SRC.includes(needle), `api-v1.ts missing: ${needle}`)
  }
})

test('CorrectionAssignDialog enforces preview-before-confirm, cancel cleanup, and no homework_type/topic', () => {
  assert.ok(ASSIGN_SRC.includes('personal_loss'))
  assert.ok(ASSIGN_SRC.includes('selected_units'))
  assert.ok(ASSIGN_SRC.includes('full_paper'))
  assert.ok(ASSIGN_SRC.includes('homeworkCorrectionCancelPreview'))
  assert.ok(ASSIGN_SRC.includes('confirmingRef.current'))
  assert.ok(ASSIGN_SRC.includes('expected_revision_counter'))
  assert.ok(ASSIGN_SRC.includes('homeworkCorrectionPapers'), 'should fallback-fetch units when opened from profile')
  assert.ok(!ASSIGN_SRC.includes('homework_type'), 'must not collect homework_type')
  assert.ok(ASSIGN_SRC.includes('exclude_reason'))
})

test('CorrectionStudentSheet separates submission status from per-item mastery and shows history', () => {
  assert.ok(SHEET_SRC.includes('data-testid="sheet-submission-status"'))
  assert.ok(SHEET_SRC.includes('待改对'))
  assert.ok(SHEET_SRC.includes('已改对'))
  assert.ok(SHEET_SRC.includes('仍错'))
  assert.ok(SHEET_SRC.includes('homeworkPatchStudentCorrectionItems'))
  assert.ok(SHEET_SRC.includes('removed_items'))
  assert.ok(SHEET_SRC.includes('revision_history'))
})

test('CorrectionSyncDialog requires explicit teacher confirmation and explains preservation', () => {
  assert.ok(SYNC_SRC.includes('homeworkCorrectionSyncPreview'))
  assert.ok(SYNC_SRC.includes('homeworkCorrectionSyncConfirm'))
  assert.ok(SYNC_SRC.includes('data-testid="correction-sync-confirm-btn"'))
  assert.ok(SYNC_SRC.includes('will_preserve_submitted'))
  assert.ok(SYNC_SRC.includes('保留'))
})

test('All entry points are wired: Matrix, Student Drawer, Student Profile, HomeworkEntryPanel, AssignmentTable', () => {
  assert.ok(MATRIX_SRC.includes('data-testid="matrix-assign-correction-btn"'))
  assert.ok(MATRIX_SRC.includes('data-testid="drawer-assign-correction-btn"'))
  assert.ok(MATRIX_SRC.includes('<CorrectionAssignDialog'))

  assert.ok(PROFILE_SRC.includes('data-testid="profile-assign-correction-btn"'))
  assert.ok(PROFILE_SRC.includes('<CorrectionAssignDialog'))

  assert.ok(ENTRY_PANEL_SRC.includes('paper_correction'))
  assert.ok(ENTRY_PANEL_SRC.includes('manual_correction'))
  assert.ok(ENTRY_CARD_SRC.includes("source: 'correction'"))
  assert.ok(ENTRY_CARD_SRC.includes("correction_mode: 'manual'"))
  assert.ok(!ENTRY_CARD_SRC.includes('homework_type'))

  assert.ok(TABLE_SRC.includes('<CorrectionStudentSheet'))
  assert.ok(TABLE_SRC.includes('<CorrectionSyncDialog'))
  assert.ok(TABLE_SRC.includes('data-testid="correction-sync-btn"'))
  assert.ok(TABLE_SRC.includes('correction-student-btn-'))
})

test('PR #51 review fixes: sheet reset/guard, removed status label, correction_mode gate, group reconcile', () => {
  const SHARED_SRC = read('../src/components/homework/shared.ts')
  assert.ok(SHARED_SRC.includes("removed: '已移出名单'"))

  // 切换学生或关闭时立即清空 data/drafts，并按当前 target 守卫保存与渲染
  assert.ok(SHEET_SRC.includes('isCurrentTargetLoaded'))
  assert.ok(SHEET_SRC.includes('data.person_id === personId'))
  assert.ok(SHEET_SRC.includes('data.assignment_id === assignmentId'))
  assert.ok(SHEET_SRC.includes('removed_from_expected'))
  assert.ok(SHEET_SRC.includes('historical_submission_status'))

  // 普通练习即便挂接 source_paper_version_id 也不误标为试卷订正
  assert.ok(TABLE_SRC.includes("detail.correction_mode !== 'manual'"))
  assert.ok(TABLE_SRC.includes("item.correction_mode !== 'manual'"))

  // 同步弹窗提示题组口径自动对齐
  assert.ok(SYNC_SRC.includes('reconciled_units'))
  assert.ok(SYNC_SRC.includes('题组口径已自动对齐'))
})

test('PR #51 r2 review contracts: HomeworkCorrectionEntryCard guard and AssignmentTable read-only removed section', () => {
  assert.ok(API_SRC.includes('export interface HomeworkRemovedCorrectionStudent'))
  assert.ok(API_SRC.includes('removed_correction_students?: HomeworkRemovedCorrectionStudent[]'))

  assert.ok(ENTRY_CARD_SRC.includes('invalidatePaperPreview'))
  assert.ok(ENTRY_CARD_SRC.includes('paperReqSeqRef'))
  assert.ok(ENTRY_CARD_SRC.includes('isPaperPreviewMatched'))

  assert.ok(TABLE_SRC.includes('data-testid="removed-correction-students-section"'))
  assert.ok(TABLE_SRC.includes('removed-correction-student-btn-'))
  assert.ok(TABLE_SRC.includes('detail.removed_correction_students'))
  assert.ok(TABLE_SRC.includes('不计入应交人数与提交率分母'))
})

// ───────────────────── 真实 TSX 行为测试：CorrectionAssignDialog 慢响应与会话隔离 ─────────────────────

function createDeferred() {
  let resolve, reject
  const promise = new Promise((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

function findNode(node, predicate) {
  if (!node || typeof node !== 'object') return null
  if (Array.isArray(node)) {
    for (const child of node) {
      const hit = findNode(child, predicate)
      if (hit) return hit
    }
    return null
  }
  if (predicate(node)) return node
  if (node.props && 'children' in node.props) {
    return findNode(node.props.children, predicate)
  }
  return null
}

function createDialogHarness(apiMocks) {
  const states = []
  const refs = []
  const effects = []
  let sIdx = 0
  let rIdx = 0
  let eIdx = 0
  let lastTree = null
  let lastProps = null

  const depsEqual = (a, b) =>
    Boolean(a && b && a.length === b.length && a.every((v, i) => Object.is(v, b[i])))

  const reactStub = {
    Fragment: Symbol('Fragment'),
    createElement(type, props, ...children) {
      return { type, props: { ...(props || {}), children } }
    },
    useState(init) {
      const idx = sIdx++
      if (!(idx in states)) {
        states[idx] = typeof init === 'function' ? init() : init
      }
      const setState = (val) => {
        states[idx] = typeof val === 'function' ? val(states[idx]) : val
      }
      return [states[idx], setState]
    },
    useRef(init) {
      const idx = rIdx++
      if (!(idx in refs)) {
        refs[idx] = { current: init }
      }
      return refs[idx]
    },
    useMemo(factory, deps) {
      const idx = rIdx++
      const prev = refs[idx]
      if (!prev || !depsEqual(prev.deps, deps)) {
        const value = factory()
        refs[idx] = { value, deps }
        return value
      }
      return prev.value
    },
    useEffect(fn, deps) {
      const idx = eIdx++
      const prev = effects[idx]
      const shouldRun = !prev || !depsEqual(prev.deps, deps)
      effects[idx] = { fn, deps, shouldRun, cleanup: prev?.cleanup }
    },
  }

  const jsxRuntimeStub = {
    Fragment: reactStub.Fragment,
    jsx(type, props) {
      return { type, props: props || {} }
    },
    jsxs(type, props) {
      return { type, props: props || {} }
    },
  }

  const passthrough = (name) => (props) => ({ type: name, props: props || {} })

  const tsxPath = fileURLToPath(
    new URL('../src/components/homework/CorrectionAssignDialog.tsx', import.meta.url),
  )
  const transpiled = ts.transpileModule(ASSIGN_SRC, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2020,
      jsx: ts.JsxEmit.ReactJSX,
    },
    fileName: tsxPath,
  }).outputText

  const mod = { exports: {} }
  const customRequire = (id) => {
    if (id === 'react') return reactStub
    if (id === 'react/jsx-runtime') return jsxRuntimeStub
    if (id === 'lucide-react') {
      return {
        AlertCircle: passthrough('AlertCircle'),
        CheckCircle2: passthrough('CheckCircle2'),
        Loader2: passthrough('Loader2'),
        RefreshCw: passthrough('RefreshCw'),
      }
    }
    if (id === '@/components/link/error-text') {
      return { apiErrorMessage: (e) => (e && e.message) || String(e) }
    }
    if (id === '@/components/ui/badge') return { Badge: passthrough('Badge') }
    if (id === '@/components/ui/button') return { Button: passthrough('button') }
    if (id === '@/components/ui/input') return { Input: passthrough('input') }
    if (id === '@/components/ui/dialog') {
      return {
        Dialog: passthrough('Dialog'),
        DialogContent: passthrough('DialogContent'),
        DialogDescription: passthrough('DialogDescription'),
        DialogFooter: passthrough('DialogFooter'),
        DialogHeader: passthrough('DialogHeader'),
        DialogTitle: passthrough('DialogTitle'),
      }
    }
    if (id === '@/lib/item-stats-api') {
      return { formatScoreNum: (n) => (n == null ? '—' : String(n)) }
    }
    if (id === '@/lib/api-v1') {
      class ApiV1Error extends Error {
        constructor(status, message) {
          super(message)
          this.status = status
        }
      }
      return {
        ApiV1Error,
        homeworkCorrectionPapers: apiMocks.homeworkCorrectionPapers,
        homeworkCorrectionPreview: apiMocks.homeworkCorrectionPreview,
        homeworkCorrectionCancelPreview: apiMocks.homeworkCorrectionCancelPreview,
        homeworkCorrectionConfirm: apiMocks.homeworkCorrectionConfirm,
      }
    }
    throw new Error(`Unexpected require in CorrectionAssignDialog test: ${id}`)
  }

  vm.runInNewContext(
    `(function(require, module, exports){${transpiled}\n})`,
    { console, Date, Promise, JSON, Set, Number, String, Boolean, Error },
  )(customRequire, mod, mod.exports)

  const Comp = mod.exports.CorrectionAssignDialog

  function render(props) {
    lastProps = props
    sIdx = 0
    rIdx = 0
    eIdx = 0
    lastTree = Comp(props)
    for (const ef of effects) {
      if (ef.shouldRun) {
        ef.shouldRun = false
        if (typeof ef.cleanup === 'function') ef.cleanup()
        ef.cleanup = ef.fn()
      }
    }
    return lastTree
  }

  function rerender(nextProps = lastProps) {
    return render(nextProps)
  }

  async function flushMicrotasks() {
    for (let i = 0; i < 6; i++) {
      await Promise.resolve()
    }
    rerender()
  }

  function unmount() {
    for (const ef of effects) {
      if (typeof ef.cleanup === 'function') ef.cleanup()
    }
  }

  return { render, rerender, flushMicrotasks, unmount, getTree: () => lastTree }
}

function makePreviewPayload(overrides = {}) {
  return {
    token: 'tok-cls1',
    expires_at: '2026-12-25T13:00:00',
    can_confirm: true,
    content: '期中测试 订正',
    subject: '物理',
    teaching_class_id: 1,
    assigned_date: new Date(Date.now() - new Date().getTimezoneOffset() * 60_000).toISOString().slice(0, 10),
    due_date: null,
    initial_status: 'missing',
    correction_mode: 'personal_loss',
    include_zero_loss: false,
    paper_version: { id: 10, exam_name: '期中测试', exam_date: '2026-11-10', paper_variant: 'A卷', version_no: 1, revision_counter: 1 },
    data_fingerprint: 'fp1',
    expected_student_count: 1,
    excluded_student_count: 0,
    total_item_count: 1,
    students: [{ identity_id: 101, student_key: 'c1:p101', student_name: '张明', student_id_text: 'T001', teaching_class_id: 1, class_label: '物理1班', item_count: 1, lost_unit_count: 1, loss_sum: 4, items: [{ unit_id: 'q1', label: '第1题', status: 'valid', score: 0, max_points: 4, status_label: '正常' }] }],
    excluded_students: [],
    existing_batches: [],
    existing_correction_batches: [],
    warnings: [],
    ...overrides,
  }
}

const BASE_CLASSES = [
  { teaching_class_id: 1, class_label: '高二物理1班' },
  { teaching_class_id: 2, class_label: '高二物理2班' },
]
const BASE_UNITS = [{ unit_id: 'q1', label: '第1题', max_points: 4, scoring_mode: 'regular' }]

function makeBaseProps(overrides = {}) {
  return {
    open: true,
    onOpenChange: () => {},
    paperVersionId: 10,
    examName: '期中测试',
    paperVariant: 'A卷',
    versionNo: 1,
    revisionCounter: 1,
    academicYearId: 1,
    subject: '物理',
    availableClasses: BASE_CLASSES,
    defaultTeachingClassId: 1,
    availableUnits: BASE_UNITS,
    ...overrides,
  }
}

test('PR #51 r2 P1: slow preview response after switching class is discarded and cancelled', async () => {
  const deferred1 = createDeferred()
  const cancelled = []
  const confirmed = []
  const previewCalls = []

  const h = createDialogHarness({
    homeworkCorrectionPapers: async () => ({ papers: [] }),
    homeworkCorrectionPreview: (req) => {
      previewCalls.push(req)
      return deferred1.promise
    },
    homeworkCorrectionCancelPreview: async (tok) => {
      cancelled.push(tok)
      return { success: true }
    },
    homeworkCorrectionConfirm: async (tok) => {
      confirmed.push(tok)
      return { assignment_id: 99, snapshot_version: 1, expected_count: 1, total_item_count: 1 }
    },
  })

  h.render(makeBaseProps())
  h.rerender()

  // 班级 1 点击预览
  const prevBtn = findNode(h.getTree(), (n) => n.props?.['data-testid'] === 'correction-preview-btn')
  assert.ok(prevBtn)
  const inFlight = prevBtn.props.onClick()
  assert.equal(previewCalls.length, 1)
  assert.equal(previewCalls[0].teaching_class_id, 1)

  // 等待期间切换为班级 2
  h.rerender()
  const clsSelect = findNode(h.getTree(), (n) => n.props?.id === 'corr-class')
  assert.ok(clsSelect)
  clsSelect.props.onChange({ target: { value: '2' } })
  h.rerender()

  // 放行班级 1 的慢响应
  deferred1.resolve(makePreviewPayload({ token: 'tok-cls1', teaching_class_id: 1 }))
  await inFlight
  await h.flushMicrotasks()

  assert.deepEqual(cancelled, ['tok-cls1'], 'stale class-1 preview token must be cancelled')
  const confirmBtn = findNode(h.getTree(), (n) => n.props?.['data-testid'] === 'correction-confirm-btn')
  assert.equal(confirmBtn, null, 'confirm button must not be rendered for discarded preview')
  assert.deepEqual(confirmed, [])
  h.unmount()
})

test('PR #51 r2 P1: slow preview response after changing date or initialStatus is discarded and cancelled', async () => {
  const deferred1 = createDeferred()
  const cancelled = []
  const confirmed = []

  const h = createDialogHarness({
    homeworkCorrectionPapers: async () => ({ papers: [] }),
    homeworkCorrectionPreview: () => deferred1.promise,
    homeworkCorrectionCancelPreview: async (tok) => {
      cancelled.push(tok)
      return { success: true }
    },
    homeworkCorrectionConfirm: async (tok) => {
      confirmed.push(tok)
      return { assignment_id: 100 }
    },
  })

  h.render(makeBaseProps())
  h.rerender()

  const prevBtn = findNode(h.getTree(), (n) => n.props?.['data-testid'] === 'correction-preview-btn')
  const inFlight = prevBtn.props.onClick()
  h.rerender()

  // 等待期间修改布置日期和初始收交状态
  const dateInput = findNode(h.getTree(), (n) => n.props?.id === 'corr-assigned-date')
  assert.ok(dateInput)
  dateInput.props.onChange({ target: { value: '2026-11-20' } })
  h.rerender()
  const statusSelect = findNode(h.getTree(), (n) => n.props?.['aria-label'] === '初始收交状态')
  assert.ok(statusSelect)
  statusSelect.props.onChange({ target: { value: 'submitted' } })
  h.rerender()

  deferred1.resolve(makePreviewPayload({ token: 'tok-old-date', teaching_class_id: 1 }))
  await inFlight
  await h.flushMicrotasks()

  assert.deepEqual(cancelled, ['tok-old-date'])
  assert.equal(findNode(h.getTree(), (n) => n.props?.['data-testid'] === 'correction-confirm-btn'), null)
  assert.deepEqual(confirmed, [])
  h.unmount()
})

test('PR #51 r2 P1: slow preview response across close/reopen dialog session is discarded and cancelled', async () => {
  const deferredOld = createDeferred()
  const cancelled = []
  const confirmed = []

  const h = createDialogHarness({
    homeworkCorrectionPapers: async () => ({ papers: [] }),
    homeworkCorrectionPreview: () => deferredOld.promise,
    homeworkCorrectionCancelPreview: async (tok) => {
      cancelled.push(tok)
      return { success: true }
    },
    homeworkCorrectionConfirm: async (tok) => {
      confirmed.push(tok)
      return { assignment_id: 101 }
    },
  })

  const propsOpen = makeBaseProps({ open: true })
  const propsClosed = makeBaseProps({ open: false })
  h.render(propsOpen)
  h.rerender(propsOpen)

  // 会话 1 点击预览
  const prevBtn = findNode(h.getTree(), (n) => n.props?.['data-testid'] === 'correction-preview-btn')
  const inFlight = prevBtn.props.onClick()
  h.rerender(propsOpen)

  // 关闭弹窗并重新打开（会话 2）
  h.rerender(propsClosed)
  h.rerender(propsOpen)

  // 会话 1 慢响应返回
  deferredOld.resolve(makePreviewPayload({ token: 'tok-session1', teaching_class_id: 1 }))
  await inFlight
  await h.flushMicrotasks()

  assert.deepEqual(cancelled, ['tok-session1'], 'stale session token must be cancelled')
  assert.equal(findNode(h.getTree(), (n) => n.props?.['data-testid'] === 'correction-confirm-btn'), null)
  assert.deepEqual(confirmed, [])
  h.unmount()
})

test('PR #51 r2 P1: matching preview enables confirm and submits exact current token once', async () => {
  const confirmed = []
  const cancelled = []

  const h = createDialogHarness({
    homeworkCorrectionPapers: async () => ({ papers: [] }),
    homeworkCorrectionPreview: async (req) =>
      makePreviewPayload({
        token: 'tok-match-cls2',
        teaching_class_id: req.teaching_class_id,
        assigned_date: req.assigned_date,
        initial_status: req.initial_status,
      }),
    homeworkCorrectionCancelPreview: async (tok) => {
      cancelled.push(tok)
      return { success: true }
    },
    homeworkCorrectionConfirm: async (tok) => {
      confirmed.push(tok)
      return { assignment_id: 102, snapshot_version: 1, expected_count: 1, total_item_count: 1 }
    },
  })

  h.render(makeBaseProps())
  h.rerender()

  const clsSelect = findNode(h.getTree(), (n) => n.props?.id === 'corr-class')
  clsSelect.props.onChange({ target: { value: '2' } })
  h.rerender()

  const prevBtn = findNode(h.getTree(), (n) => n.props?.['data-testid'] === 'correction-preview-btn')
  await prevBtn.props.onClick()
  await h.flushMicrotasks()

  const confirmBtn = findNode(h.getTree(), (n) => n.props?.['data-testid'] === 'correction-confirm-btn')
  assert.ok(confirmBtn, 'matching preview should render confirm button')
  assert.equal(confirmBtn.props.disabled, false)
  await confirmBtn.props.onClick()
  await h.flushMicrotasks()

  assert.deepEqual(confirmed, ['tok-match-cls2'])
  assert.deepEqual(cancelled, [])
  h.unmount()
})

test('PR #51 r3 P2: checking includeZeroLoss then switching to full_paper or selected_units still confirms', async () => {
  for (const targetMode of ['full_paper', 'selected_units']) {
    const previewReqs = []
    const confirmed = []
    const h = createDialogHarness({
      homeworkCorrectionPapers: async () => ({ papers: [] }),
      homeworkCorrectionPreview: async (req) => {
        previewReqs.push(req)
        return makePreviewPayload({
          token: `tok-${targetMode}`,
          teaching_class_id: req.teaching_class_id,
          assigned_date: req.assigned_date,
          initial_status: req.initial_status,
          correction_mode: req.correction_mode,
          include_zero_loss: req.include_zero_loss,
        })
      },
      homeworkCorrectionCancelPreview: async () => ({ success: true }),
      homeworkCorrectionConfirm: async (tok) => {
        confirmed.push(tok)
        return { assignment_id: 200, snapshot_version: 1, expected_count: 1, total_item_count: 1 }
      },
    })

    h.render(makeBaseProps())
    h.rerender()

    // 在 personal_loss 下勾选「包含无失分题学生」
    const checkbox = findNode(h.getTree(), (n) => n.type === 'input' && n.props?.type === 'checkbox')
    assert.ok(checkbox, 'includeZeroLoss checkbox should exist in personal_loss mode')
    checkbox.props.onChange({ target: { checked: true } })
    h.rerender()

    // 切换为目标模式
    const modeBtn = findNode(h.getTree(), (n) => n.props?.['data-testid'] === `corr-mode-${targetMode}`)
    assert.ok(modeBtn)
    modeBtn.props.onClick()
    h.rerender()

    // selected_units 下选择第1题
    if (targetMode === 'selected_units') {
      const unitBtn = findNode(
        h.getTree(),
        (n) =>
          n.type === 'button' &&
          typeof n.props?.onClick === 'function' &&
          Array.isArray(n.props?.children) &&
          n.props.children.some((c) => typeof c === 'string' && c.includes('第1题')),
      )
      assert.ok(unitBtn, 'unit q1 button should exist in selected_units mode')
      unitBtn.props.onClick()
      h.rerender()
    }

    const prevBtn = findNode(h.getTree(), (n) => n.props?.['data-testid'] === 'correction-preview-btn')
    await prevBtn.props.onClick()
    await h.flushMicrotasks()

    assert.equal(previewReqs.length, 1)
    assert.equal(
      previewReqs[0].include_zero_loss,
      false,
      `${targetMode} request must send effective include_zero_loss=false`,
    )

    const confirmBtn = findNode(h.getTree(), (n) => n.props?.['data-testid'] === 'correction-confirm-btn')
    assert.ok(confirmBtn, `${targetMode} preview must render confirm button even after toggling includeZeroLoss`)
    assert.equal(confirmBtn.props.disabled, false)

    await confirmBtn.props.onClick()
    await h.flushMicrotasks()
    assert.deepEqual(confirmed, [`tok-${targetMode}`])
    h.unmount()
  }
})

test('PR #51 r3 P2: late confirm success from closed session never overwrites new dialog or cancels submitted token', async () => {
  const deferredConfirm1 = createDeferred()
  const cancelled = []
  const confirmed = []
  const createdIds = []

  const h = createDialogHarness({
    homeworkCorrectionPapers: async () => ({ papers: [] }),
    homeworkCorrectionPreview: async (req) =>
      makePreviewPayload({
        token: req.teaching_class_id === 1 ? 'tok-s1-cls1' : 'tok-s2-cls2',
        teaching_class_id: req.teaching_class_id,
        assigned_date: req.assigned_date,
        initial_status: req.initial_status,
      }),
    homeworkCorrectionCancelPreview: async (tok) => {
      cancelled.push(tok)
      return { success: true }
    },
    homeworkCorrectionConfirm: (tok) => {
      confirmed.push(tok)
      if (tok === 'tok-s1-cls1') return deferredConfirm1.promise
      return Promise.resolve({ assignment_id: 202, snapshot_version: 1, expected_count: 1, total_item_count: 1 })
    },
  })

  const propsCls1 = makeBaseProps({
    open: true,
    defaultTeachingClassId: 1,
    onCreated: (res) => createdIds.push(res.assignment_id),
  })
  const propsClosed = makeBaseProps({ open: false, defaultTeachingClassId: 1 })
  const propsCls2 = makeBaseProps({ open: true, defaultTeachingClassId: 2 })

  h.render(propsCls1)
  h.rerender(propsCls1)

  // 会话 1：班级 1 预览并点击确认（保持确认请求在途）
  await findNode(h.getTree(), (n) => n.props?.['data-testid'] === 'correction-preview-btn').props.onClick()
  await h.flushMicrotasks()
  const confirm1Promise = findNode(
    h.getTree(),
    (n) => n.props?.['data-testid'] === 'correction-confirm-btn',
  ).props.onClick()
  h.rerender(propsCls1)

  // 关闭弹窗并以班级 2 重开（会话 2）
  h.getTree().props.onOpenChange(false)
  h.rerender(propsClosed)
  h.rerender(propsCls2)
  h.rerender(propsCls2) // flush React useEffect state updates (selectedClassId -> 2)
  assert.deepEqual(cancelled, [], 'already-submitted confirm token must not be cancelled on close')

  // 会话 2：班级 2 预览通过
  await findNode(h.getTree(), (n) => n.props?.['data-testid'] === 'correction-preview-btn').props.onClick()
  await h.flushMicrotasks()
  assert.ok(findNode(h.getTree(), (n) => n.props?.['data-testid'] === 'correction-confirm-btn'))

  // 放行会话 1 的迟到确认成功结果
  deferredConfirm1.resolve({
    assignment_id: 101,
    snapshot_version: 1,
    expected_count: 1,
    total_item_count: 1,
  })
  await confirm1Promise
  await h.flushMicrotasks()

  assert.deepEqual(createdIds, [101], 'onCreated should still notify parent refresh')
  assert.equal(
    findNode(h.getTree(), (n) => n.props?.['data-testid'] === 'correction-assign-success'),
    null,
    'stale confirm success must not replace new dialog with old success banner',
  )
  assert.ok(
    findNode(h.getTree(), (n) => n.props?.['data-testid'] === 'correction-confirm-btn'),
    'new dialog preview and confirm button must remain intact',
  )
  assert.equal(
    findNode(h.getTree(), (n) => n.props?.['data-testid'] === 'correction-confirm-btn').props.disabled,
    false,
  )
  h.unmount()
})

test('PR #51 r3 P2: late confirm 409 from closed session never clears new dialog preview, error, or busy state', async () => {
  const deferredConfirm1 = createDeferred()
  const deferredConfirm2 = createDeferred()
  const cancelled = []

  const h = createDialogHarness({
    homeworkCorrectionPapers: async () => ({ papers: [] }),
    homeworkCorrectionPreview: async (req) =>
      makePreviewPayload({
        token: req.teaching_class_id === 1 ? 'tok-409-s1' : 'tok-409-s2',
        teaching_class_id: req.teaching_class_id,
        assigned_date: req.assigned_date,
        initial_status: req.initial_status,
      }),
    homeworkCorrectionCancelPreview: async (tok) => {
      cancelled.push(tok)
      return { success: true }
    },
    homeworkCorrectionConfirm: (tok) => {
      if (tok === 'tok-409-s1') return deferredConfirm1.promise
      return deferredConfirm2.promise
    },
  })

  const propsCls1 = makeBaseProps({ open: true, defaultTeachingClassId: 1 })
  const propsClosed = makeBaseProps({ open: false, defaultTeachingClassId: 1 })
  const propsCls2 = makeBaseProps({ open: true, defaultTeachingClassId: 2 })

  h.render(propsCls1)
  h.rerender(propsCls1)

  // 会话 1：预览并点击确认
  await findNode(h.getTree(), (n) => n.props?.['data-testid'] === 'correction-preview-btn').props.onClick()
  await h.flushMicrotasks()
  const confirm1Promise = findNode(
    h.getTree(),
    (n) => n.props?.['data-testid'] === 'correction-confirm-btn',
  ).props.onClick()

  // 关闭并用班级 2 重开
  h.rerender(propsClosed)
  h.rerender(propsCls2)
  h.rerender(propsCls2) // flush React useEffect state updates (selectedClassId -> 2)
  assert.deepEqual(cancelled, [])

  // 会话 2：预览并开始确认（保持忙碌态）
  await findNode(h.getTree(), (n) => n.props?.['data-testid'] === 'correction-preview-btn').props.onClick()
  await h.flushMicrotasks()
  const confirm2Promise = findNode(
    h.getTree(),
    (n) => n.props?.['data-testid'] === 'correction-confirm-btn',
  ).props.onClick()
  h.rerender(propsCls2)
  assert.equal(
    findNode(h.getTree(), (n) => n.props?.['data-testid'] === 'correction-confirm-btn').props.disabled,
    true,
    'session 2 confirm button should be disabled while session 2 is confirming',
  )

  // 放行会话 1 的迟到 409 错误（用带 status=409 的错误对象）
  const err409 = Object.assign(new Error('stale conflict'), { status: 409 })
  deferredConfirm1.reject(err409)
  await confirm1Promise
  await h.flushMicrotasks()

  // 会话 2 的预览、忙碌态和无旧错误均须保持完好
  const btn2 = findNode(h.getTree(), (n) => n.props?.['data-testid'] === 'correction-confirm-btn')
  assert.ok(btn2, 'stale 409 must not clear session 2 preview')
  assert.equal(btn2.props.disabled, true, 'stale 409 finally must not clear session 2 busy state')
  const staleErrNode = findNode(
    h.getTree(),
    (n) => typeof n.props?.children === 'string' && n.props.children.includes('请重新预览后再确认'),
  )
  assert.equal(staleErrNode, null, 'stale 409 must not inject error into session 2')

  // 结束会话 2 确认
  deferredConfirm2.resolve({
    assignment_id: 203,
    snapshot_version: 1,
    expected_count: 1,
    total_item_count: 1,
  })
  await confirm2Promise
  await h.flushMicrotasks()
  assert.ok(findNode(h.getTree(), (n) => n.props?.['data-testid'] === 'correction-assign-success'))
  h.unmount()
})

// ───────────────────── 四轮复审：同窗口内切班 / 切卷，旧确认回包不干扰新预览 ─────────────────────

function createEntryCardHarness(apiMocks) {
  const states = []
  const refs = []
  const effects = []
  let sIdx = 0
  let rIdx = 0
  let eIdx = 0
  let lastTree = null
  let lastProps = null

  const depsEqual = (a, b) =>
    Boolean(a && b && a.length === b.length && a.every((v, i) => Object.is(v, b[i])))

  const reactStub = {
    Fragment: Symbol('Fragment'),
    createElement(type, props, ...children) {
      return { type, props: { ...(props || {}), children } }
    },
    useState(init) {
      const idx = sIdx++
      if (!(idx in states)) states[idx] = typeof init === 'function' ? init() : init
      const setState = (val) => {
        states[idx] = typeof val === 'function' ? val(states[idx]) : val
      }
      return [states[idx], setState]
    },
    useRef(init) {
      const idx = rIdx++
      if (!(idx in refs)) refs[idx] = { current: init }
      return refs[idx]
    },
    useMemo(factory, deps) {
      const idx = rIdx++
      const prev = refs[idx]
      if (!prev || !depsEqual(prev.deps, deps)) {
        const value = factory()
        refs[idx] = { value, deps }
        return value
      }
      return prev.value
    },
    useEffect(fn, deps) {
      const idx = eIdx++
      const prev = effects[idx]
      const shouldRun = !prev || !depsEqual(prev.deps, deps)
      effects[idx] = { fn, deps, shouldRun, cleanup: prev?.cleanup }
    },
  }

  const jsxRuntimeStub = {
    Fragment: reactStub.Fragment,
    jsx: (type, props) => ({ type, props: props || {} }),
    jsxs: (type, props) => ({ type, props: props || {} }),
  }

  class MockApiV1Error extends Error {
    constructor(status, message) {
      super(message)
      this.status = status
    }
  }

  const passthrough = (name) => (props) => ({ type: name, props: props || {} })
  const tsxPath = fileURLToPath(
    new URL('../src/components/homework/HomeworkCorrectionEntryCard.tsx', import.meta.url),
  )
  const transpiled = ts.transpileModule(ENTRY_CARD_SRC, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2020,
      jsx: ts.JsxEmit.ReactJSX,
    },
    fileName: tsxPath,
  }).outputText

  const mod = { exports: {} }
  const customRequire = (id) => {
    if (id === 'react') return reactStub
    if (id === 'react/jsx-runtime') return jsxRuntimeStub
    if (id === 'lucide-react') {
      return {
        AlertCircle: passthrough('AlertCircle'),
        CheckCircle2: passthrough('CheckCircle2'),
        Loader2: passthrough('Loader2'),
        RefreshCw: passthrough('RefreshCw'),
      }
    }
    if (id === '@/components/link/error-text') {
      return { apiErrorMessage: (e) => (e && e.message) || String(e) }
    }
    if (id === '@/components/ui/badge') return { Badge: passthrough('Badge') }
    if (id === '@/components/ui/button') return { Button: passthrough('button') }
    if (id === '@/components/ui/input') return { Input: passthrough('input') }
    if (id === '@/components/ui/card') {
      return {
        Card: passthrough('Card'),
        CardContent: passthrough('CardContent'),
        CardDescription: passthrough('CardDescription'),
        CardHeader: passthrough('CardHeader'),
        CardTitle: passthrough('CardTitle'),
      }
    }
    if (id === '@/lib/item-stats-api') {
      return { formatScoreNum: (n) => (n == null ? '—' : String(n)) }
    }
    if (id === '@/lib/api-v1') {
      return {
        ApiV1Error: MockApiV1Error,
        homeworkConfirm: apiMocks.homeworkConfirm ?? (async () => ({})),
        homeworkPreview: apiMocks.homeworkPreview ?? (async () => ({})),
        homeworkCorrectionPapers: apiMocks.homeworkCorrectionPapers,
        homeworkCorrectionPreview: apiMocks.homeworkCorrectionPreview,
        homeworkCorrectionCancelPreview: apiMocks.homeworkCorrectionCancelPreview,
        homeworkCorrectionConfirm: apiMocks.homeworkCorrectionConfirm,
      }
    }
    throw new Error(`Unexpected require in HomeworkCorrectionEntryCard test: ${id}`)
  }

  vm.runInNewContext(
    `(function(require, module, exports){${transpiled}\n})`,
    { console, Date, Promise, JSON, Set, Number, String, Boolean, Error },
  )(customRequire, mod, mod.exports)

  const Comp = mod.exports.HomeworkCorrectionEntryCard

  function render(props) {
    lastProps = props
    sIdx = 0
    rIdx = 0
    eIdx = 0
    lastTree = Comp(props)
    for (const ef of effects) {
      if (ef.shouldRun) {
        ef.shouldRun = false
        if (typeof ef.cleanup === 'function') ef.cleanup()
        ef.cleanup = ef.fn()
      }
    }
    return lastTree
  }

  async function flushMicrotasks() {
    for (let i = 0; i < 6; i++) await Promise.resolve()
    render(lastProps)
  }

  function unmount() {
    for (const ef of effects) {
      if (typeof ef.cleanup === 'function') ef.cleanup()
    }
  }

  return { render, rerender: () => render(lastProps), flushMicrotasks, unmount, getTree: () => lastTree, ApiV1Error: MockApiV1Error }
}

test('PR #51 r4 P2: CorrectionAssignDialog switching class in same window isolates late confirm success and 409', async () => {
  for (const outcome of ['success', '409']) {
    const deferredConfirm1 = createDeferred()
    const cancelled = []
    const createdIds = []

    const h = createDialogHarness({
      homeworkCorrectionPapers: async () => ({ papers: [] }),
      homeworkCorrectionPreview: async (req) =>
        makePreviewPayload({
          token: req.teaching_class_id === 1 ? `tok-r4-d-c1-${outcome}` : `tok-r4-d-c2-${outcome}`,
          teaching_class_id: req.teaching_class_id,
          assigned_date: req.assigned_date,
          initial_status: req.initial_status,
        }),
      homeworkCorrectionCancelPreview: async (tok) => {
        cancelled.push(tok)
        return { success: true }
      },
      homeworkCorrectionConfirm: (tok) => {
        if (tok.includes('-c1-')) return deferredConfirm1.promise
        return Promise.resolve({ assignment_id: 302, snapshot_version: 1, expected_count: 1, total_item_count: 1 })
      },
    })

    h.render(makeBaseProps({ open: true, defaultTeachingClassId: 1, onCreated: (r) => createdIds.push(r.assignment_id) }))
    h.rerender()

    // 班级 1 预览并点击确认（不关闭弹窗）
    await findNode(h.getTree(), (n) => n.props?.['data-testid'] === 'correction-preview-btn').props.onClick()
    await h.flushMicrotasks()
    const confirm1Promise = findNode(h.getTree(), (n) => n.props?.['data-testid'] === 'correction-confirm-btn').props.onClick()
    h.rerender()

    // 同一窗口直接切换班级 2 并重新预览
    findNode(h.getTree(), (n) => n.props?.id === 'corr-class').props.onChange({ target: { value: '2' } })
    h.rerender()
    assert.deepEqual(cancelled, [], 'submitted class-1 token must not be cancelled on class switch')

    await findNode(h.getTree(), (n) => n.props?.['data-testid'] === 'correction-preview-btn').props.onClick()
    await h.flushMicrotasks()
    assert.ok(findNode(h.getTree(), (n) => n.props?.['data-testid'] === 'correction-confirm-btn'))

    // 放行班级 1 的迟到确认结果（成功或真实 ApiV1Error(409)）
    if (outcome === 'success') {
      deferredConfirm1.resolve({ assignment_id: 301, snapshot_version: 1, expected_count: 1, total_item_count: 1 })
    } else {
      deferredConfirm1.reject(Object.assign(new Error('stale 409'), { status: 409 }))
    }
    await confirm1Promise
    await h.flushMicrotasks()

    assert.equal(findNode(h.getTree(), (n) => n.props?.['data-testid'] === 'correction-assign-success'), null)
    const btn2 = findNode(h.getTree(), (n) => n.props?.['data-testid'] === 'correction-confirm-btn')
    assert.ok(btn2, `class-2 confirm button must remain visible after stale confirm ${outcome}`)
    assert.equal(btn2.props.disabled, false)
    assert.equal(findNode(h.getTree(), (n) => n.props?.id === 'corr-class').props.value, 2)
    const staleErrNode = findNode(
      h.getTree(),
      (n) => typeof n.props?.children === 'string' && n.props.children.includes('请重新预览后再确认'),
    )
    assert.equal(staleErrNode, null, `stale ${outcome} must not inject error into class-2 preview`)
    if (outcome === 'success') assert.deepEqual(createdIds, [301])
    h.unmount()
  }
})

test('PR #51 r4 P2: HomeworkCorrectionEntryCard switching paper in same window isolates late confirm success and 409', async () => {
  for (const outcome of ['success', '409']) {
    const deferredConfirm10 = createDeferred()
    const cancelled = []
    let confirmedCount = 0

    const papers = [
      { id: 10, exam_name: '期中A卷', exam_date: '2026-11-10', paper_variant: 'A卷', version_no: 1, revision_counter: 1, student_count: 2, units: BASE_UNITS, existing_correction_batches: [] },
      { id: 20, exam_name: '月考B卷', exam_date: '2026-11-20', paper_variant: 'B卷', version_no: 1, revision_counter: 1, student_count: 2, units: BASE_UNITS, existing_correction_batches: [] },
    ]

    const h = createEntryCardHarness({
      homeworkCorrectionPapers: async () => ({ papers }),
      homeworkCorrectionPreview: async (req) =>
        makePreviewPayload({
          token: req.paper_version_id === 10 ? `tok-r4-p10-${outcome}` : `tok-r4-p20-${outcome}`,
          teaching_class_id: req.teaching_class_id,
          assigned_date: req.assigned_date,
          initial_status: req.initial_status,
          correction_mode: req.correction_mode,
          include_zero_loss: req.include_zero_loss,
          paper_version: { id: req.paper_version_id, exam_name: req.paper_version_id === 10 ? '期中A卷' : '月考B卷', exam_date: '2026-11-10', paper_variant: 'A卷', version_no: 1, revision_counter: 1 },
        }),
      homeworkCorrectionCancelPreview: async (tok) => {
        cancelled.push(tok)
        return { success: true }
      },
      homeworkCorrectionConfirm: (tok) => {
        if (tok.includes('-p10-')) return deferredConfirm10.promise
        return Promise.resolve({ assignment_id: 402, expected_count: 1, total_item_count: 1 })
      },
    })

    h.render({
      mode: 'paper',
      scopeSubject: '物理',
      teachingClassId: 1,
      academicYearId: 1,
      onConfirmed: () => {
        confirmedCount += 1
      },
    })
    await h.flushMicrotasks()
    h.rerender()

    // 试卷 10 预览并点击确认（不离开页面）
    await findNode(h.getTree(), (n) => n.props?.['data-testid'] === 'hw-entry-corr-preview-btn').props.onClick()
    await h.flushMicrotasks()
    const confirm10Promise = findNode(h.getTree(), (n) => n.props?.['data-testid'] === 'hw-entry-corr-confirm-btn').props.onClick()
    h.rerender()

    // 切换至试卷 20 并重新预览
    findNode(h.getTree(), (n) => n.props?.id === 'hw-corr-paper').props.onChange({ target: { value: '20' } })
    h.rerender()
    assert.deepEqual(cancelled, [], 'submitted paper-10 token must not be cancelled on paper switch')

    await findNode(h.getTree(), (n) => n.props?.['data-testid'] === 'hw-entry-corr-preview-btn').props.onClick()
    await h.flushMicrotasks()
    assert.ok(findNode(h.getTree(), (n) => n.props?.['data-testid'] === 'hw-entry-corr-confirm-btn'))

    // 放行试卷 10 的迟到确认结果（成功或真实 ApiV1Error(409)）
    if (outcome === 'success') {
      deferredConfirm10.resolve({ assignment_id: 401, expected_count: 1, total_item_count: 1 })
    } else {
      deferredConfirm10.reject(new h.ApiV1Error(409, '试卷版本已变动'))
    }
    await confirm10Promise
    await h.flushMicrotasks()

    assert.equal(findNode(h.getTree(), (n) => n.props?.id === 'hw-corr-paper').props.value, 20)
    const confirm20Btn = findNode(h.getTree(), (n) => n.props?.['data-testid'] === 'hw-entry-corr-confirm-btn')
    assert.ok(confirm20Btn, `paper-20 confirm button must remain visible after stale confirm ${outcome}`)
    assert.equal(confirm20Btn.props.disabled, false)
    const staleErr = findNode(
      h.getTree(),
      (n) => typeof n.props?.children === 'string' && n.props.children.includes('请重新预览后再确认'),
    )
    assert.equal(staleErr, null, `stale ${outcome} must not inject error into paper-20 preview`)
    if (outcome === 'success') assert.equal(confirmedCount, 1)
    h.unmount()
  }
})

test('PR #51 r5 P2: manual correction late confirm success/error/busy never overwrites new exam form', async () => {
  for (const outcome of ['success', 'error', 'late_while_b_confirming']) {
    const deferredA = createDeferred()
    const deferredB = createDeferred()
    let confirmedCount = 0

    const h = createEntryCardHarness({
      homeworkCorrectionPapers: async () => ({ papers: [] }),
      homeworkCorrectionPreview: async () => makePreviewPayload(),
      homeworkCorrectionCancelPreview: async () => ({ success: true }),
      homeworkCorrectionConfirm: async () => ({}),
      homeworkPreview: async (req) => ({
        token: req.source_exam_name === 'A' ? 'tok-manual-A' : 'tok-manual-B',
        assignment: { expected_members: [{ person_id: 1, name: '张明' }] },
      }),
      homeworkConfirm: (tok) => {
        if (tok === 'tok-manual-A') return deferredA.promise
        return deferredB.promise
      },
    })

    h.render({
      mode: 'manual',
      scopeSubject: '物理',
      teachingClassId: 1,
      academicYearId: 1,
      onConfirmed: () => {
        confirmedCount += 1
      },
    })
    h.rerender()

    // 1. 填考试名 A → 预览 → 点击确认（延迟响应）
    findNode(h.getTree(), (n) => n.props?.id === 'manual-corr-exam').props.onChange({ target: { value: 'A' } })
    h.rerender()
    await findNode(h.getTree(), (n) => n.props?.['data-testid'] === 'hw-entry-manual-preview-btn').props.onClick()
    await h.flushMicrotasks()
    const confirmAPromise = findNode(h.getTree(), (n) => n.props?.['data-testid'] === 'hw-entry-manual-confirm-btn').props.onClick()
    h.rerender()

    // 2. 不离页改考试名为 B → 预览 B
    findNode(h.getTree(), (n) => n.props?.id === 'manual-corr-exam').props.onChange({ target: { value: 'B' } })
    h.rerender()
    await findNode(h.getTree(), (n) => n.props?.['data-testid'] === 'hw-entry-manual-preview-btn').props.onClick()
    await h.flushMicrotasks()
    assert.ok(findNode(h.getTree(), (n) => n.props?.['data-testid'] === 'hw-entry-manual-confirm-btn'))

    if (outcome === 'late_while_b_confirming') {
      // 3a. B 进入确认中（忙碌态）时放行 A 的迟到成功回包
      const confirmBPromise = findNode(h.getTree(), (n) => n.props?.['data-testid'] === 'hw-entry-manual-confirm-btn').props.onClick()
      h.rerender()
      assert.equal(findNode(h.getTree(), (n) => n.props?.['data-testid'] === 'hw-entry-manual-confirm-btn').props.disabled, true)

      deferredA.resolve({ assignment_id: 501 })
      await confirmAPromise
      await h.flushMicrotasks()

      assert.equal(confirmedCount, 1)
      const btnB = findNode(h.getTree(), (n) => n.props?.['data-testid'] === 'hw-entry-manual-confirm-btn')
      assert.ok(btnB, 'B confirm button must remain while B is confirming')
      assert.equal(btnB.props.disabled, true, 'late A must not clear B confirming busy state')
      assert.equal(
        findNode(
          h.getTree(),
          (n) => Array.isArray(n.props?.children) && n.props.children.filter((c) => typeof c === 'string').join('').includes('#501'),
        ),
        null,
        'late A result must not overwrite B form',
      )

      // 放行 B 成功 → 页面显示 B 的批次号 #502
      deferredB.resolve({ assignment_id: 502 })
      await confirmBPromise
      await h.flushMicrotasks()
      assert.equal(confirmedCount, 2)
      const bResult = findNode(
        h.getTree(),
        (n) => Array.isArray(n.props?.children) && n.props.children.filter((c) => typeof c === 'string').join('').includes('#502'),
      )
      assert.ok(bResult, 'B success banner #502 should be rendered')
    } else if (outcome === 'success') {
      deferredA.resolve({ assignment_id: 501 })
      await confirmAPromise
      await h.flushMicrotasks()

      assert.equal(confirmedCount, 1, 'onConfirmed should still refresh parent list for A')
      const btnB = findNode(h.getTree(), (n) => n.props?.['data-testid'] === 'hw-entry-manual-confirm-btn')
      assert.ok(btnB, 'B confirm button must remain after late A success')
      assert.equal(btnB.props.disabled, false)
      assert.equal(
        findNode(
          h.getTree(),
          (n) => Array.isArray(n.props?.children) && n.props.children.filter((c) => typeof c === 'string').join('').includes('#501'),
        ),
        null,
        'late A success banner must not overwrite B form',
      )
    } else {
      deferredA.reject(new Error('A 确认失败旧错误'))
      await confirmAPromise
      await h.flushMicrotasks()

      assert.equal(confirmedCount, 0)
      const btnB = findNode(h.getTree(), (n) => n.props?.['data-testid'] === 'hw-entry-manual-confirm-btn')
      assert.ok(btnB, 'B confirm button must remain after late A error')
      assert.equal(btnB.props.disabled, false)
      assert.equal(
        findNode(h.getTree(), (n) => typeof n.props?.children === 'string' && n.props.children.includes('A 确认失败旧错误')),
        null,
        'late A error must not appear in B form',
      )
    }
    h.unmount()
  }
})
