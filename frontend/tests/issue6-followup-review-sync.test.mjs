// Issue #6 [A4] 统一到期复查与未关闭跟进的前端契约与纯函数测试。
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import vm from 'node:vm'
import ts from 'typescript'

const read = (p) => readFileSync(new URL(p, import.meta.url), 'utf8')

const syncSrc = read('../src/lib/follow-up-sync.ts')
const actionSummary = read('../src/app/homeroom/action-summary.tsx')
const dashboard = read('../src/components/dashboard/WorkspaceDataDashboard.tsx')
const researchView = read('../src/components/research/ResearchView.tsx')
const followUpReview = read('../src/components/research/FollowUpReview.tsx')
const focusApi = read('../src/components/research/focus-api.ts')
const interventionCard = read('../src/components/student/InterventionCard.tsx')
const studentNotes = read('../src/components/StudentNotes.tsx')
const teachingAttention = read('../src/components/dashboard/TeachingAttention.tsx')
const profileView = read('../src/components/students/HomeroomProfileView.tsx')

function loadFocusApiModule() {
  const compiled = ts.transpileModule(focusApi, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  }).outputText
  const mod = { exports: {} }
  vm.runInNewContext(compiled, {
    module: mod,
    exports: mod.exports,
    URLSearchParams,
    String,
  })
  return mod.exports
}

function loadSyncModule() {
  const compiled = ts.transpileModule(syncSrc, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  }).outputText
  const mod = { exports: {} }
  new Function('module', 'exports', compiled)(mod, mod.exports)
  return mod.exports
}

test('Issue #6：follow-up-sync URL 生成、筛选校验与本地日期格式化', () => {
  const sync = loadSyncModule()

  assert.equal(
    sync.buildHomeroomReviewHref('due', { academic_year_id: 2, class_id: 6 }),
    '/homeroom/research?tab=reviews&filter=due&academic_year_id=2&class_id=6',
  )
  assert.equal(
    sync.buildHomeroomReviewHref('due_ready', { academic_year_id: 2 }),
    '/homeroom/research?tab=reviews&filter=due_ready&academic_year_id=2',
  )
  assert.equal(
    sync.buildHomeroomReviewHref('due_pending'),
    '/homeroom/research?tab=reviews&filter=due_pending',
  )
  assert.equal(
    sync.buildHomeroomReviewHref('past_7d_due', { class_id: 6 }),
    '/homeroom/research?tab=reviews&filter=past_7d_due&class_id=6',
  )

  for (const key of ['due', 'due_ready', 'due_pending', 'overdue', 'today', 'next_7d', 'past_7d_due', 'undated', 'open', 'closed', 'all']) {
    assert.equal(sync.parseFollowUpFilter(key), key)
  }
  assert.equal(sync.parseFollowUpFilter('unknown_key', 'due'), 'due')
  assert.equal(sync.parseFollowUpFilter(null, 'actionable'), 'actionable')

  const today = sync.localTodayIso(0)
  assert.match(today, /^\d{4}-\d{2}-\d{2}$/, 'localTodayIso 返回 YYYY-MM-DD')
  assert.doesNotMatch(syncSrc, /toISOString\(\)\.slice\(0,\s*10\)/, '不得使用 UTC toISOString 截断日期')
})

test('Issue #6：班主任首页各数字链接带统一筛选参数并区分有新结果与暂不可评', () => {
  for (const key of ['due', 'due_ready', 'due_pending', 'overdue', 'today', 'next_7d', 'open', 'past_7d_due']) {
    assert.match(actionSummary, new RegExp(`home-followup-link-${key}`), `首页须提供 ${key} 直达数字链接`)
    assert.match(actionSummary, new RegExp(`buildHomeroomReviewHref\\('${key}', scopeQ\\)`), `首页 ${key} 链接须透传同一筛选与范围参数`)
  }
  assert.match(actionSummary, /已有新结果/, '首页须区分已有新结果')
  assert.match(actionSummary, /暂不可评/, '首页须区分暂不可评')
  assert.match(actionSummary, /独立回顾·过去 7 天到期/, '过去 7 天到期仅作独立回顾筛选')
  assert.match(actionSummary, /普通提醒 .*干预记录 .*进行中子目标 .*涉及 .*人/, '展示清晰计数单位')
  assert.match(actionSummary, /subscribeFollowUpChanged/, '结案/修改后首页须自动同步刷新')
  assert.match(actionSummary, /cache: 'no-store'/, '首页行动摘要拉取禁用陈旧缓存')
})

test('Issue #6：复查页读取 URL 筛选参数、与首页同源请求后端并支持结案与重新打开同步刷新', () => {
  assert.match(researchView, /useSearchParams/, 'ResearchView 须读取 URL 参数')
  assert.match(researchView, /searchParams\.get\('tab'\) === 'reviews'/, '支持 ?tab=reviews 直达复查页签')
  assert.match(researchView, /parseFollowUpFilter\(searchParams\.get\('filter'\)/, '支持 ?filter= 透传')
  assert.match(researchView, /initialFilter=\{urlFilter\}/, '把 URL 筛选传给 FollowUpReview')
  assert.match(followUpReview, /researchGet<FollowUps>\(FOLLOW_UPS_ENDPOINT,\s*\{\.\.\.scopeQ,\s*filter\}/, '复查页携带同一 filter 参数请求后端')
  assert.match(followUpReview, /data-record-id=\{record\.id\}/, '每行标记记录 ID')
  assert.match(followUpReview, /record\.record_kind === 'reminder' \? '普通提醒' : '干预记录'/, '明确区分普通提醒与干预记录')
  assert.match(followUpReview, /独立回顾·过去 7 天到期/, '过去 7 天到期作独立回顾筛选')
  assert.match(followUpReview, /结案关闭/, '复查页支持结案关闭')
  assert.match(followUpReview, /重新打开/, '复查页支持重新打开')
  assert.match(followUpReview, /notifyFollowUpChanged\(\)/, '结案或重新打开后通知首页同步刷新')
  assert.match(followUpReview, /subscribeFollowUpChanged/, '复查页订阅外部跟进变更')
  assert.match(focusApi, /cache: 'no-store'/, '复查请求禁用陈旧缓存')
})

test('Issue #6：教学看板最小接线、切班联动与学生档案本地日期/同步刷新', () => {
  assert.match(dashboard, /TeachingFollowUpSummary/, '教学看板接入统一到期复查与跟进摘要')
  assert.match(dashboard, /\/api\/v1\/teaching\/diagnosis\/action-summary/, '教学看板复用统一 action-summary 端点')
  assert.match(dashboard, /TEACHING_FOLLOW_UPS_ENDPOINT/, '教学看板明细复用统一 follow-ups 端点')
  assert.match(dashboard, /subscribeFollowUpChanged/, '看板订阅跟进变更实现同步刷新')
  assert.match(dashboard, /notifyFollowUpChanged\(\)/, '看板刷新/结案广播同步事件')

  assert.match(interventionCard, /localTodayIso/, '干预卡改用本地自然日（修复 UTC 跨日偏移）')
  assert.doesNotMatch(interventionCard, /toISOString\(\)\.slice\(0,\s*10\)/, '干预卡不再用 UTC toISOString')
  assert.match(interventionCard, /重新打开/, '干预卡支持重新打开已关闭干预')
  assert.match(interventionCard, /notifyFollowUpChanged\(\)/, '干预卡变更后广播刷新')

  assert.match(studentNotes, /localTodayIso/, '学生档案改用本地自然日')
  assert.doesNotMatch(studentNotes, /toISOString\(\)\.slice\(0,\s*10\)/, '学生档案不再用 UTC toISOString')
  assert.match(studentNotes, /notifyFollowUpChanged\(\)/, '学生档案变更后广播刷新')

  assert.match(teachingAttention, /notifyFollowUpChanged\(\)/, '教学优先关注结案后广播刷新')
  assert.match(teachingAttention, /subscribeFollowUpChanged/, '教学优先关注订阅变更')
})

test('Issue #6 PR复审修复：深链作用域贯通学生档案 + 教学抽屉切筛选失败清空陈旧结果并可重试', () => {
  const focus = loadFocusApiModule()
  assert.equal(focus.profileHref(2), '/homeroom/profile?person_id=2')
  assert.equal(
    focus.profileHref(2, { academic_year_id: 3, class_id: 6 }),
    '/homeroom/profile?person_id=2&academic_year_id=3&class_id=6',
  )
  assert.equal(
    focus.profileHref(2, { academic_year_id: 3 }),
    '/homeroom/profile?person_id=2&academic_year_id=3',
  )

  // ResearchView 与 HomeroomProfileView 均复用 resolveHomeroomUrlScope 解析显式 URL 范围
  assert.match(researchView, /resolveHomeroomUrlScope\(filter,\s*urlAcademicYearId,\s*urlClassId\)/, 'ResearchView 须复用 resolveHomeroomUrlScope')
  assert.match(researchView, /lastSyncedUrlScopeRef/, 'ResearchView 同步 URL 显式范围到工作台且避免覆盖后续手动切换')
  assert.match(researchView, /setFilter\(resolvedUrlScope\.filterPatch\)/, 'ResearchView 将书签 URL 范围（含跨学年清空旧 class_id/term_id）回写工作台筛选')
  assert.match(followUpReview, /profileHref\(record\.person_id, scopeQ\)/, '复查表学生与操作链接均携带 scopeQ')
  assert.match(profileView, /resolveHomeroomUrlScope\(filter,\s*urlAcademicYearId,\s*urlClassId\)/, 'HomeroomProfileView 须复用同一 resolveHomeroomUrlScope')
  assert.match(profileView, /searchParams\.get\('academic_year_id'\)/, 'HomeroomProfileView 读取深链 academic_year_id')
  assert.match(profileView, /searchParams\.get\('class_id'\)/, 'HomeroomProfileView 读取深链 class_id')
  assert.match(profileView, /lastSyncedUrlScopeRef/, 'HomeroomProfileView 同步深链范围到工作台')
  assert.match(profileView, /setFilter\(resolvedUrlScope\.filterPatch\)/, 'HomeroomProfileView 将书签 URL 范围（含跨学年清空旧 class_id/term_id）回写工作台筛选')

  // TeachingFollowUpSummary：发起新请求前清空 listData、请求失败清空 listData 并展示带重试的错误提示
  assert.match(dashboard, /const seq = \+\+listSeqRef\.current/, '教学抽屉按请求序号作废迟到响应')
  assert.match(dashboard, /setListData\(null\)\s*\n\s*setListError\(null\)\s*\n\s*setListLoading\(true\)/, '发起新筛选请求前清空旧列表数据')
  assert.match(dashboard, /setListData\(null\)\s*\n\s*setListError\(err instanceof Error/, '请求失败时清空陈旧列表并设置错误状态')
  assert.match(dashboard, /listError \? \(\s*<div role="alert"/, '抽屉错误状态展示 role="alert"')
  assert.match(dashboard, /onClick=\{\(\) => setListRetry\(\(n\) => n \+ 1\)\}/, '抽屉失败后提供重试按钮')
  assert.match(dashboard, /setActionError\(err instanceof Error/, '结案/重开失败展示错误提示而非静默吞错')
})

test('Issue #6 PR复审第2轮修复：resolveHomeroomUrlScope 跨学年清空旧 class_id/term_id、显式学年+班、同学年保班', () => {
  const sync = loadSyncModule()

  assert.equal(sync.parsePositiveInt('2'), 2)
  assert.equal(sync.parsePositiveInt('0'), undefined)
  assert.equal(sync.parsePositiveInt('-3'), undefined)
  assert.equal(sync.parsePositiveInt('1.5'), undefined)
  assert.equal(sync.parsePositiveInt('abc'), undefined)
  assert.equal(sync.parsePositiveInt(null), undefined)

  // 1) 跨学年仅带 academic_year_id（省略 class_id）：显式清空旧 class_id 与 term_id，避免旧班带入新学年 404
  const crossYearOnly = sync.resolveHomeroomUrlScope(
    { academic_year_id: 1, class_id: 1, term_id: 10 },
    2,
    undefined,
  )
  assert.deepEqual(crossYearOnly, {
    academic_year_id: 2,
    class_id: undefined,
    term_id: undefined,
    filterPatch: { academic_year_id: 2, class_id: undefined, term_id: undefined },
  })
  assert.equal('class_id' in crossYearOnly.filterPatch, true)
  assert.equal('term_id' in crossYearOnly.filterPatch, true)

  // 2) 跨学年同时显式指定 academic_year_id 与 class_id：同时采用两者并清旧 term_id
  const crossYearWithClass = sync.resolveHomeroomUrlScope(
    { academic_year_id: 1, class_id: 1, term_id: 10 },
    2,
    3,
  )
  assert.deepEqual(crossYearWithClass, {
    academic_year_id: 2,
    class_id: 3,
    term_id: undefined,
    filterPatch: { academic_year_id: 2, class_id: 3, term_id: undefined },
  })

  // 3) 同学年仅带 academic_year_id（省略 class_id）：保留当前工作台 class_id 与 term_id，无多余回写
  const sameYearKeepClass = sync.resolveHomeroomUrlScope(
    { academic_year_id: 1, class_id: 1, term_id: 10 },
    1,
    undefined,
  )
  assert.deepEqual(sameYearKeepClass, {
    academic_year_id: 1,
    class_id: 1,
    term_id: 10,
    filterPatch: null,
  })

  // 4) 同学年切换 class_id：更新 class_id，保留 term_id
  const sameYearSwitchClass = sync.resolveHomeroomUrlScope(
    { academic_year_id: 1, class_id: 1, term_id: 10 },
    1,
    4,
  )
  assert.deepEqual(sameYearSwitchClass, {
    academic_year_id: 1,
    class_id: 4,
    term_id: 10,
    filterPatch: { class_id: 4 },
  })

  // 5) 工作台尚未 hydrate（空 filter）打开仅带 academic_year_id 的深链：仅写入 academic_year_id
  const unhydratedYearOnly = sync.resolveHomeroomUrlScope({}, 2, undefined)
  assert.deepEqual(unhydratedYearOnly, {
    academic_year_id: 2,
    class_id: undefined,
    term_id: undefined,
    filterPatch: { academic_year_id: 2 },
  })

  // 6) URL 未指定学年与班级：完全沿用工作台 filter
  const noUrlScope = sync.resolveHomeroomUrlScope(
    { academic_year_id: 1, class_id: 1, term_id: 10 },
    undefined,
    undefined,
  )
  assert.deepEqual(noUrlScope, {
    academic_year_id: 1,
    class_id: 1,
    term_id: 10,
    filterPatch: null,
  })
})
