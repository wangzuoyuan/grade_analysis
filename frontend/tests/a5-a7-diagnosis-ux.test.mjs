// A5/A6/A7 诊断展示改进契约测试（docs/diagnosis-roadmap 展示层三件套）：
// - A5：班主任首页事实分布卡下钻——分布行行内展开该桶学生名单、姓名走本班
//   名册映射（拿不到兜底「学生 {person_id}」绝不编造）、名单与优先关注均链接
//   /homeroom/students/{person_id}/report（带 /report 后缀）；
// - A5 / #7：诊断改为可并列的事实——事实徽章/事实句逐条展示、不强制唯一主类型、
//   不再升级「综合风险型」；分布按事实分桶（同一学生可出现在多行）；规则版本、
//   阈值与证据数随卡输出（共享模块 lib/diagnosis-facts 只做展示映射）；
// - A6：学生页诊断卡六类指标的「偏科」处补口径短句（title 提示，一处即可）；
// - A7：missing_reason 机器码 → 中文映射（共享模块，两文件共用；含未知码兜底）
//   + 副标题汉化（去口径版本号 / 去英文端点表述 / 侧栏英文标语）。
// 风格沿用 diagnosis-card.test.mjs（源码正则断言）+ homeroom-entry-exclusion.test.mjs
// （ts.transpileModule + vm 执行真实源码做行为断言；组件渲染部分不触网不挂载）。
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import vm from 'node:vm'
import test from 'node:test'
import ts from 'typescript'

const card = readFileSync(new URL('../src/components/student/DiagnosisCard.tsx', import.meta.url), 'utf8')
const reportView = readFileSync(
  new URL('../src/components/student/DiagnosisReport.tsx', import.meta.url),
  'utf8',
)
const sidebar = readFileSync(new URL('../src/components/layout/Sidebar.tsx', import.meta.url), 'utf8')
const labelsSrc = readFileSync(new URL('../src/lib/diagnosis-labels.ts', import.meta.url), 'utf8')
const factsSrc = readFileSync(new URL('../src/lib/diagnosis-facts.ts', import.meta.url), 'utf8')

/** 纯 TS 模块（无外部依赖）编译后进沙箱执行，返回其导出。 */
function loadModule(src) {
  const compiled = ts.transpileModule(src, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  }).outputText
  const module = { exports: {} }
  vm.runInNewContext(compiled, { module, exports: module.exports })
  return module.exports
}

/** 组件模块编译后以宽容 stub 加载（只取纯函数导出，不渲染、不触网）。
 *  纯函数依赖的共享展示映射（@/lib/diagnosis-facts）给真实实现，其余一律 stub。 */
function loadCardModule() {
  const compiled = ts.transpileModule(card, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2020,
      jsx: ts.JsxEmit.React,
    },
  }).outputText
  const stub = new Proxy(function () {}, { get: () => stub, apply: () => stub })
  const factsModule = loadModule(factsSrc)
  const module = { exports: {} }
  vm.runInNewContext(compiled, {
    module,
    exports: module.exports,
    require: (id) => (id === '@/lib/diagnosis-facts' ? factsModule : stub),
  })
  return module.exports
}

/* ------------------------------ A7：机器码中文映射 ------------------------------ */

test('A7：missing_reason 机器码→中文映射齐备（含未知码兜底与空值语义）', () => {
  const { DIAGNOSIS_MISSING_REASON_LABELS, diagnosisMissingReasonLabel } = loadModule(labelsSrc)
  assert.equal(DIAGNOSIS_MISSING_REASON_LABELS.no_main3_row, '本场无总分行')
  assert.equal(DIAGNOSIS_MISSING_REASON_LABELS.main3_absent, '本场缺考')
  assert.equal(DIAGNOSIS_MISSING_REASON_LABELS.no_main3_percentile, '总分无可读名次/百分位')
  assert.equal(DIAGNOSIS_MISSING_REASON_LABELS.not_computable, '不可计算')
  assert.equal(diagnosisMissingReasonLabel('no_main3_row'), '本场无总分行')
  assert.equal(diagnosisMissingReasonLabel('main3_absent'), '本场缺考')
  assert.equal(diagnosisMissingReasonLabel('no_main3_percentile'), '总分无可读名次/百分位')
  assert.equal(diagnosisMissingReasonLabel('not_computable'), '不可计算')
  // 未知码兜底：如实透出原始码，绝不吞信息
  assert.equal(diagnosisMissingReasonLabel('weird_new_code'), '数据不足（原始码：weird_new_code）')
  // null/undefined/空串 → null（由调用方决定是否渲染括号）
  assert.equal(diagnosisMissingReasonLabel(null), null)
  assert.equal(diagnosisMissingReasonLabel(undefined), null)
  assert.equal(diagnosisMissingReasonLabel(''), null)
})

test('A7：DiagnosisCard 与 DiagnosisReport 两处渲染共用同一中文映射模块', () => {
  for (const [name, src] of [
    ['DiagnosisCard', card],
    ['DiagnosisReport', reportView],
  ]) {
    assert.match(src, /@\/lib\/diagnosis-labels/, `${name} 从共享映射模块导入`)
    assert.match(src, /diagnosisMissingReasonLabel/, `${name} 渲染处须走映射而非裸机器码`)
  }
  // 旧写法（直接渲染英文机器码）不得回归
  assert.doesNotMatch(reportView, /（\$\{ls\.main3\.missing_reason\}\）/, 'main3 缺失原因不得直接渲染机器码')
  assert.doesNotMatch(reportView, /sp\.imbalance\.missing_reason \?\? '数据不足'/, '偏科缺失原因须经映射')
})

/* ------------------------------ A5：事实分布下钻 ------------------------------ */

/** 合成事实（契约 §3 facts[] 形状；A5 / #7）。 */
function fact(code, kind, label, evidence = {}) {
  return {
    code, kind, label, detail: `${label}事实句`,
    direction: kind === 'change' ? (code.includes('decline') ? '退步' : '进步') : null,
    metric: 'total:主三门', event: '2025期中', window: 'recent_5_points', source: 'score_fact',
    rules_version: 'facts-v1', evidence, thresholds: {}, legacy_types: [], key: `${code}-${label}-${JSON.stringify(evidence)}`,
  }
}

function studentWithFacts(pid, facts, status = 'classified') {
  return { person_id: pid, calc_version: 'p1-v1', rules_version: 'facts-v1', facts, legacy_types: [], main_type: null, secondary_tags: [], evidence: [], classification_status: status, thresholds: {}, evidence_counts: {} }
}

test('A5：事实分布分桶下钻与分布计数同一口径（事实可并列；数据不足/单人请求失败同桶）', () => {
  const { aggregateFactDistribution, groupPersonIdsByBucket, rosterStudentName, INSUFFICIENT_BUCKET_KEY } = loadCardModule()
  // 101：临界 + 持续下降 + 作业缺交三条事实并列（#7 验收：不合并成「综合风险型」、不重复成多条下降）
  const jia = studentWithFacts(101, [
    fact('position_critical', 'position', '临界段'),
    fact('sustained_decline', 'change', '持续下降'),
    fact('homework_missing_30d', 'homework', '作业缺交'),
  ])
  // 102：单场第 50 → 只有本场位置事实，不判稳定优秀
  const yi = studentWithFacts(102, [fact('position_high', 'position', '高分段')], 'insufficient_data')
  // 103：两科相对偏弱 → 同一桶只算 1 人
  const bing = studentWithFacts(103, [
    fact('relative_weakness', 'relative', '相对偏弱', { subject: '数学' }),
    fact('relative_weakness', 'relative', '相对偏弱', { subject: '英语' }),
  ])
  // 104：请求失败（null 占位）；106：只有临界段（使「临界段」成为人数最多的事实行）
  const memberIds = [101, 102, 103, 104, 106]
  const typesList = [jia, yi, bing, null, studentWithFacts(106, [fact('position_critical', 'position', '临界段')])]
  const groups = groupPersonIdsByBucket(memberIds, typesList)
  // 沙箱与宿主分属不同 realm，数组断言用 JSON 序列化比对（避免原型不相等）
  assert.equal(JSON.stringify(groups.get('position:临界段')), JSON.stringify([101, 106]))
  assert.equal(JSON.stringify(groups.get('change:持续下降')), JSON.stringify([101]))
  assert.equal(JSON.stringify(groups.get('homework:作业缺交')), JSON.stringify([101]))
  assert.equal(JSON.stringify(groups.get('relative:相对偏弱')), JSON.stringify([103]), '两科相对偏弱同一生只算 1 人')
  // 数据不足的学生仍保留其位置事实（单场只显示本场位置）
  assert.equal(JSON.stringify(groups.get('position:高分段')), JSON.stringify([102]))
  assert.equal(
    JSON.stringify(groups.get(INSUFFICIENT_BUCKET_KEY)),
    JSON.stringify([102, 104]),
    '数据不足与请求失败进同一桶（与聚合计数口径一致）',
  )
  // 每个分布条目的 count 与下钻名单人数一致（下钻绝不虚报/漏报）
  const distribution = aggregateFactDistribution(typesList)
  for (const entry of distribution) {
    assert.equal(entry.count, (groups.get(entry.key) ?? []).length, `桶 ${entry.label} 人数一致`)
  }
  // 事实可并列：101 出现在三行，各行人数不可相加
  const factRows = distribution.filter((entry) => entry.key !== INSUFFICIENT_BUCKET_KEY)
  assert.equal(factRows.filter((entry) => (groups.get(entry.key) ?? []).includes(101)).length, 3)
  assert.equal(factRows[0].label, '临界段', '事实行按人数降序（2 人的临界段行在前）')
  // 人数相同的行：需留意的事实排前，中性事实排后
  const rankOf = (label) => factRows.findIndex((entry) => entry.label === label)
  assert.ok(rankOf('持续下降') < rankOf('高分段') && rankOf('作业缺交') < rankOf('高分段'))
  // 数据不足行固定置后、配色为非留意色
  const last = distribution[distribution.length - 1]
  assert.equal(last.key, INSUFFICIENT_BUCKET_KEY)
  assert.equal(last.label, '数据不足')
  assert.equal(last.attention, false)
  // 留意色：下降/作业/临界为 true，高分段为 false
  const attentionOf = (label) => factRows.find((entry) => entry.label === label).attention
  assert.equal(attentionOf('持续下降'), true)
  assert.equal(attentionOf('作业缺交'), true)
  assert.equal(attentionOf('临界段'), true)
  assert.equal(attentionOf('相对偏弱'), true)
  assert.equal(attentionOf('高分段'), false)
  // 有效数据充分但无事实命中 → 单列「未触发任何诊断规则」，不进数据不足桶
  const none = studentWithFacts(105, [])
  const dist = aggregateFactDistribution([none])
  assert.equal(dist.length, 1)
  assert.equal(dist[0].label, '未触发任何诊断规则')
  assert.equal(dist[0].key, '__no_fact__')
  assert.equal(JSON.stringify(groupPersonIdsByBucket([105], [none]).get('__no_fact__')), JSON.stringify([105]))
  // 名册兜底：拿不到名字显示「学生 {person_id}」，绝不编造
  assert.equal(rosterStudentName(new Map([[101, '张三']]), 101), '张三')
  assert.equal(rosterStudentName(null, 42), '学生 42')
  assert.equal(rosterStudentName(new Map(), 42), '学生 42')
})

test('A5：分布行渲染可展开交互与 /report 链接（行内展开，不新开页面）', () => {
  assert.match(card, /groupPersonIdsByBucket/, '事实桶→学生名单纯函数')
  assert.match(card, /toggleExpandedBucket/, '分布行点击 toggle 展开/收起')
  assert.match(card, /expandedBuckets\.has\(entry\.key\)/, '展开态按事实桶键记录')
  assert.match(card, /aria-expanded=\{expanded\}/, '展开态带无障碍标注')
  assert.match(card, /<button[\s\S]*?onClick=\{\(\) => toggleExpandedBucket\(entry\.key\)\}/, '分布行为原生按钮可点击')
  assert.match(card, /members\.map\(\(pid\) =>/, '展开后逐生渲染名单')
  assert.match(card, /rosterStudentName\(rosterNames, pid\)/, '名单姓名走名册映射')
  // 链接：班主任域学生事实版报告页，必须带 /report 后缀
  assert.match(card, /\/homeroom\/students\/\$\{personId\}\/report/, '链接助手带 /report 后缀')
  assert.match(card, /homeroomStudentReportHref\(pid\)/, '名单项链接报告页')
  // 名册：既有 students 端点拉一次本班名册做映射（types 端点无姓名字段）
  assert.match(card, /fetchStudents\('homeroom', \{/, '名册走既有 fetchStudents（homeroom）')
  assert.match(card, /`学生 \$\{personId\}`/, '无名兜底「学生 {person_id}」')
  // 优先关注行补姓名并链接同上报告页；理由=事实句逐条并列（不带类型标签）
  assert.match(card, /rosterStudentName\(rosterNames, item\.person_id\)/, '优先关注补学生姓名')
  assert.match(card, /homeroomStudentReportHref\(item\.person_id\)/, '优先关注链接报告页')
  assert.doesNotMatch(card, /item\.main_type/, '优先关注不再渲染主类型徽章')
  // 不新增依赖：仍是 next/link + 原生 button，无新 import 的新第三方库
  assert.match(card, /import Link from 'next\/link'/, '链接用 next/link')
})

/* --------------------- A5 / #7：事实展示映射（共享模块） --------------------- */

test('A5/#7：事实徽章色调与文案只做展示映射（下降暖色、进步绿色、相对弱科带学科名）', () => {
  const { diagnosisFactTone, diagnosisFactLabel, diagnosisFactNeedsAttention } = loadModule(factsSrc)
  const pick = (f) => ({ code: f.code, kind: f.kind, direction: f.direction })
  assert.equal(diagnosisFactTone(pick(fact('sustained_decline', 'change', '持续下降'))), 'destructive')
  assert.equal(diagnosisFactTone(pick(fact('short_term_decline', 'change', '短期下降'))), 'warning')
  assert.equal(diagnosisFactTone(pick(fact('recovery', 'change', '恢复'))), 'success')
  assert.equal(diagnosisFactTone(pick(fact('position_weak', 'position', '薄弱段'))), 'destructive')
  assert.equal(diagnosisFactTone(pick(fact('position_critical', 'position', '临界段'))), 'warning')
  assert.equal(diagnosisFactTone(pick(fact('position_high', 'position', '高分段'))), 'default')
  assert.equal(diagnosisFactTone(pick(fact('volatile', 'span', '波动'))), 'warning')
  assert.equal(diagnosisFactTone(pick(fact('stable', 'span', '稳定'))), 'secondary')
  assert.equal(diagnosisFactTone(pick(fact('relative_weakness', 'relative', '相对偏弱'))), 'warning')
  assert.equal(diagnosisFactTone(pick(fact('homework_streak', 'homework', '连续缺交'))), 'warning')
  // 未知机器码走中性兜底，不吞信息
  assert.equal(diagnosisFactTone({ code: 'weird_new_code', kind: 'weird', direction: null }), 'secondary')
  // 文案：相对弱科带学科名（两科并列的徽章须可区分），其余原样
  assert.equal(diagnosisFactLabel(fact('relative_weakness', 'relative', '相对偏弱', { subject: '数学' })), '相对偏弱·数学')
  assert.equal(diagnosisFactLabel(fact('sustained_decline', 'change', '持续下降')), '持续下降')
  // 留意色与分桶键
  assert.equal(diagnosisFactNeedsAttention(pick(fact('sustained_progress', 'change', '持续进步'))), false)
  assert.equal(diagnosisFactNeedsAttention(pick(fact('homework_missing_30d', 'homework', '作业缺交'))), true)
})

test('A5/#7：阈值快照转中文展示行（0–1 小数换算为百分点、band 拆段位、未知键如实透出）', () => {
  const { diagnosisThresholdRows, diagnosisThresholdText, diagnosisEvidenceCountText } = loadModule(factsSrc)
  const rows = diagnosisThresholdRows({
    trend_direction_rank_change: 80,
    volatility_min_reversals: 1,
    volatility_min_swing_pct: 0.05,
    imbalance_min_consecutive: 2,
    homework_risk_streak_days: 2,
    band: { high_score_max: 120, critical_min: 431, critical_max: 480, weak_min: 481 },
    weird_new_key: 7,
    unset_key: null,
  })
  const byKey = Object.fromEntries(rows.map((row) => [row.key, row]))
  assert.equal(byKey.trend_direction_rank_change.value, '80名')
  assert.equal(byKey.volatility_min_reversals.value, '1次')
  assert.equal(byKey.volatility_min_swing_pct.value, '5个百分点', '0–1 小数按百分点展示')
  assert.equal(byKey.imbalance_min_consecutive.value, '2场')
  assert.equal(byKey['band.critical_min'].label, '临界段起点')
  assert.equal(byKey['band.critical_min'].value, '431 名')
  assert.equal(byKey['band.weak_min'].value, '481 名')
  assert.equal(byKey.weird_new_key.label, 'weird_new_key', '未知键如实透出原始键')
  assert.equal(byKey.unset_key.value, '—', '缺值不编造')
  assert.equal(diagnosisThresholdRows(null).length, 0)
  assert.match(diagnosisThresholdText({ volatility_min_reversals: 1 }), /判「波动」所需方向反转 1次/)
  // 证据计数：缺键不编造，连续连击带方向
  assert.equal(diagnosisEvidenceCountText(undefined), '')
  assert.equal(
    diagnosisEvidenceCountText({ valid_exam_count: 5, trend_comparison_count: 4, trend_gap_comparisons: 1, consecutive_streak: { kind: '进步', count: 2 } }),
    '有效考试 5 场 · 相邻有效比较 4 次 · 其中隔着无有效名次的考试 1 次 · 连续考试进步 2 次',
  )
  // PR #32 审核修复：趋势锁定的不是默认优先排名列时，证据短句写明按哪一列比较
  assert.equal(
    diagnosisEvidenceCountText({ valid_exam_count: 3, trend_comparison_count: 2, rank_column_switched: true, rank_column_label: '年级排名' }),
    '有效考试 3 场 · 相邻有效比较 2 次 · 趋势按年级排名列比较',
  )
  assert.equal(
    diagnosisEvidenceCountText({ valid_exam_count: 3, rank_column_switched: false, rank_column_label: '学籍排名' }),
    '有效考试 3 场',
    '默认优先列不加说明',
  )
  // 有场次只有另一列名次时，后端给整句：点名是哪几场、未参与名次比较
  assert.equal(
    diagnosisEvidenceCountText({
      valid_exam_count: 4,
      trend_valid_points: 1,
      rank_column_switched: true,
      rank_column_label: '年级排名',
      rank_column_note: '趋势按年级排名列比较（合成一测、合成二测、合成三测 只有学籍排名，参照群体不同，未参与名次比较）',
    }),
    '有效考试 4 场 · 趋势有效点 1 个 · 趋势按年级排名列比较（合成一测、合成二测、合成三测 只有学籍排名，参照群体不同，未参与名次比较）',
  )
})

test('PR #32 审核修复：进退步/极差按锁定的同一排名列比较，偏离默认列时界面注明', () => {
  const scores = readFileSync(new URL('../src/components/scores/HomeroomScores.tsx', import.meta.url), 'utf8')
  const api = readFileSync(new URL('../src/lib/api-v1.ts', import.meta.url), 'utf8')
  // 学籍排名与年级排名参照群体不同：后端进比较前锁定同一列，响应带实际取值列与说明
  assert.match(api, /rank_column\?: string \| null/)
  assert.match(api, /rank_note\?: string \| null/)
  // 重点关注名单的「较前次 / 近 N 次排名极差」后面跟名次列说明（没有说明时不加括号）
  assert.match(scores, /排名极差 \$\{String\(student\.rank_range\)\} 名`\}\s*\{student\.rank_note \? `（\$\{student\.rank_note\}）` : ''\}/)
})

/* ------------------------------ A6：偏科口径短句 ------------------------------ */

test('A6：六类指标「偏科」处补口径短句（title 提示，一处即可）', () => {
  assert.match(
    card,
    /＝该科年级百分位 − 本人总分年级百分位（同场比较，单位百分点）/,
    '口径短句原文：该科年级百分位 − 本人总分年级百分位',
  )
  assert.match(card, /row\.key === 'imbalance'/, '口径提示只挂在偏科行')
  assert.match(card, /title="＝该科年级百分位/, '以 title 提示呈现')
})

/* ------------------------------ A7：副标题汉化 ------------------------------ */

test('A7：副标题汉化（去口径版本号 / 去英文端点表述 / 侧栏英文标语）', () => {
  assert.match(
    card,
    /班级诊断事实分布与优先关注（与学生页诊断卡、AI 助手同一数据源）/,
    '首页分布卡副标题去版本号',
  )
  assert.doesNotMatch(card, /口径 p1-v1/, '副标题不得再对教师露出口径版本号')
  assert.doesNotMatch(card, /features \+ types 端点/, '不得露出英文端点技术表述')
  assert.match(reportView, /与学生页诊断卡、AI 助手同一数据源/, '诊断报告页副标题汉化')
  assert.match(sidebar, /学情数据分析/, '侧栏副标题改「学情数据分析」')
  assert.doesNotMatch(sidebar, /Performance Analysis/, '不得残留英文标语')
  assert.doesNotMatch(sidebar, /uppercase/, 'uppercase 对中文无效，须去掉以免布局异常')
})
