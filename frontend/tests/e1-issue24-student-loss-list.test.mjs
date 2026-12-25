/**
 * E1 (#24) 前端测试：
 * 1) matchStudentPapersToExam 与档案历次考试对齐（exam_key 优先、名称/日期/学科回退、多卷别、跨科隔离）
 * 2) fetchStudentItemAnalysisPapers 与 fetchPaperLossListPreview URL/参数契约（含 E2 修订版本校验）
 * 3) UI 契约：StudentItemDetailDrawer 失分题默认标签/全对与缺数据空态/整组不虚构/无错因臆断、
 *    ItemStatsWorkspace 返回保留原筛选与核分同步、student/[id]/page.tsx 复用同一侧栏插槽且不渗入投屏。
 */
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import ts from 'typescript'
import vm from 'node:vm'

const API_SRC = readFileSync(new URL('../src/lib/item-stats-api.ts', import.meta.url), 'utf8')
const DRAWER_SRC = readFileSync(
  new URL('../src/components/scores/StudentItemDetailDrawer.tsx', import.meta.url),
  'utf8',
)
const WORKSPACE_SRC = readFileSync(
  new URL('../src/components/scores/ItemStatsWorkspace.tsx', import.meta.url),
  'utf8',
)
const PROFILE_PAGE_SRC = readFileSync(
  new URL('../src/app/student/[id]/page.tsx', import.meta.url),
  'utf8',
)

const TRANSPILED_API = ts.transpileModule(API_SRC, {
  compilerOptions: {
    module: ts.ModuleKind.CommonJS,
    target: ts.ScriptTarget.ES2020,
    esModuleInterop: true,
  },
}).outputText

function loadApiModule(fetchImpl) {
  const mod = { exports: {} }
  vm.runInNewContext(TRANSPILED_API, {
    exports: mod.exports,
    module: mod,
    URLSearchParams,
    fetch: fetchImpl,
    document: { createElement: () => ({ click() {}, remove() {} }), body: { appendChild() {} } },
    Number,
    String,
    Object,
    Array,
    Math,
    Map,
    Set,
    Boolean,
    JSON,
    Promise,
  })
  return mod.exports
}

test('matchStudentPapersToExam: 优先按稳定 exam_key 匹配，回退名称/日期/学科，隔离跨科', () => {
  const { matchStudentPapersToExam } = loadApiModule()
  const papers = [
    {
      exam_key: 'event:11',
      paper_version: { id: 101, exam_name: '期中测试', exam_date: '2026-11-10', subject: '物理', paper_variant: 'A卷', version_no: 1, revision_counter: 2 },
    },
    {
      exam_key: 'event:11',
      paper_version: { id: 102, exam_name: '期中测试', exam_date: '2026-11-10', subject: '物理', paper_variant: 'B卷', version_no: 1, revision_counter: 1 },
    },
    {
      exam_key: 'event:11',
      paper_version: { id: 103, exam_name: '期中测试', exam_date: '2026-11-10', subject: '化学', paper_variant: 'main', version_no: 1, revision_counter: 1 },
    },
    {
      exam_key: 'legacy:月考一|2026-10-08',
      paper_version: { id: 104, exam_name: '月考一', exam_date: '2026-10-08', subject: '物理', paper_variant: 'main', version_no: 1, revision_counter: 3 },
    },
  ]

  // 同场物理双卷（A/B卷）均命中，且不混入化学卷
  const matchedPhysics = matchStudentPapersToExam(papers, {
    examKey: 'event:11',
    examName: '期中测试',
    examDate: '2026-11-10',
    subject: '物理',
  })
  assert.deepEqual(
    matchedPhysics.map((p) => p.paper_version.id),
    [101, 102],
  )

  // exam_key 不一致时按名称+日期+学科回退命中
  const fallbackHit = matchStudentPapersToExam(papers, {
    examKey: 'event:999',
    examName: '月考一',
    examDate: '2026-10-08',
    subject: '物理',
  })
  assert.deepEqual(
    fallbackHit.map((p) => p.paper_version.id),
    [104],
  )

  // 日期不匹配不误绑
  const wrongDate = matchStudentPapersToExam(papers, {
    examKey: 'event:999',
    examName: '月考一',
    examDate: '2026-10-20',
    subject: '物理',
  })
  assert.deepEqual(wrongDate, [])
})

test('fetchStudentItemAnalysisPapers & fetchPaperLossListPreview 请求路径与查询参数', async () => {
  const urls = []
  const fakeFetch = async (url) => {
    urls.push(url)
    return {
      ok: true,
      status: 200,
      text: async () => JSON.stringify({ ok: true }),
    }
  }
  const { fetchStudentItemAnalysisPapers, fetchPaperLossListPreview } = loadApiModule(fakeFetch)

  await fetchStudentItemAnalysisPapers({
    identityId: 42,
    academicYearId: 3,
    termId: 5,
    subject: '物理',
    teachingClassId: 7,
  })
  await fetchPaperLossListPreview({
    paperVersionId: 19,
    academicYearId: 3,
    subject: '物理',
    teachingClassIds: [7, 8],
    identityIds: [42, 43],
    mode: 'personal_loss',
    includeZeroLoss: true,
    expectedRevisionCounter: 4,
  })

  assert.equal(
    urls[0],
    '/api/v1/teaching/item-analysis/students/42/papers?academic_year_id=3&term_id=5&subject=%E7%89%A9%E7%90%86&teaching_class_id=7',
  )
  assert.match(urls[1], /^\/api\/v1\/teaching\/item-analysis\/papers\/19\/loss-list-preview\?/)
  assert.match(urls[1], /teaching_class_ids=7%2C8/)
  assert.match(urls[1], /identity_ids=42%2C43/)
  assert.match(urls[1], /mode=personal_loss/)
  assert.match(urls[1], /include_zero_loss=true/)
  assert.match(urls[1], /expected_revision_counter=4/)
})

test('E1 UI 契约：侧栏默认聚焦失分题、展示全部可追溯字段、矩阵保留原筛选、档案复用同一侧栏', () => {
  // 1) StudentItemDetailDrawer
  assert.match(DRAWER_SRC, /key: 'lost', label: '失分题'/, '侧栏必须提供失分题标签')
  assert.match(DRAWER_SRC, /defaultCategory = 'lost'/, '默认进入个人失分题清单')
  assert.match(DRAWER_SRC, /data-testid="student-detail-revision"/, '必须显式展示修订版本')
  assert.match(DRAWER_SRC, /页码：/, '必须展示页码')
  assert.match(DRAWER_SRC, /未标考点/, '未标考点时应清晰呈现且不阻断生成')
  assert.match(DRAWER_SRC, /本人作答：/, '必须展示本人作答')
  assert.match(DRAWER_SRC, /参考答案：/, '必须展示参考答案')
  assert.match(DRAWER_SRC, /本卷已核实计分题全部满分，暂无失分题/, '必须覆盖全对空态')
  assert.match(DRAWER_SRC, /本卷暂无可判定的失分题/, '必须覆盖缺数据空态')
  assert.match(DRAWER_SRC, /仅按已确认整组满分计入一次，不拆分推断各分问错因/, '整组失分不得虚构分问错因')

  for (const bad of ['粗心', '概念不清', '计算错误', '审题失误']) {
    assert.ok(!DRAWER_SRC.includes(bad), `侧栏不得臆断错因：${bad}`)
    assert.ok(!PROFILE_PAGE_SRC.includes(bad), `档案页不得臆断错因：${bad}`)
  }

  // 2) ItemStatsWorkspace：跳回该题不清空原筛选，且传递 refreshKey 同步核分
  const jumpIdx = WORKSPACE_SRC.indexOf('function handleJumpToUnit(')
  assert.ok(jumpIdx >= 0, '缺少 handleJumpToUnit')
  const jumpBody = WORKSPACE_SRC.slice(jumpIdx, jumpIdx + 500)
  assert.ok(!jumpBody.includes('setFilters('), '跳回题目不得重置用户原筛选')
  assert.match(WORKSPACE_SRC, /refreshKey=\{refreshNonce\}/, '必须向侧栏传递 refreshKey 以同步重新核分')

  // 3) student/[id]/page.tsx：复用同一侧栏插槽并接入历次考试明细
  assert.match(PROFILE_PAGE_SRC, /import \{ StudentItemDetailDrawer \}/, '档案页必须复用 StudentItemDetailDrawer')
  assert.match(PROFILE_PAGE_SRC, /fetchStudentItemAnalysisPapers/, '档案页必须拉取学生小题试卷清单')
  assert.match(PROFILE_PAGE_SRC, /<TableHead>失分题清单<\/TableHead>/, '历次考试明细表必须展示失分题清单入口')
  assert.match(PROFILE_PAGE_SRC, /<StudentItemDetailDrawer/, '档案页必须渲染共用个人失分题侧栏')
})
