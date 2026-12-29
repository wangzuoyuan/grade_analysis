// 「作业提交率 × 成绩相关性」卡挂载契约测试（P2-C1 起改接
// /api/v1/{域}/diagnosis/correlation：Pearson + Spearman 双指标分层，
// 契约 docs/diagnosis-roadmap/p2-contracts.md §2）。
// 风格沿用 tests/homeroom-compare.test.mjs：直接读源码断言关键结构，不启动浏览器。

import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'

const workspace = readFileSync(
  new URL('../src/components/homework/HomeworkWorkspace.tsx', import.meta.url), 'utf8')
const card = readFileSync(
  new URL('../src/components/homework/CorrelationCard.tsx', import.meta.url), 'utf8')
const shared = readFileSync(
  new URL('../src/components/homework/shared.ts', import.meta.url), 'utf8')
const apiV1 = readFileSync(new URL('../src/lib/api-v1.ts', import.meta.url), 'utf8')
const homeroomPage = readFileSync(
  new URL('../src/app/homeroom/homework/page.tsx', import.meta.url), 'utf8')
const teachingPage = readFileSync(
  new URL('../src/app/teaching/homework/page.tsx', import.meta.url), 'utf8')
const homeroomScores = readFileSync(
  new URL('../src/components/scores/HomeroomScores.tsx', import.meta.url), 'utf8')
const teachingScores = readFileSync(
  new URL('../src/components/scores/TeachingScores.tsx', import.meta.url), 'utf8')
const researchView = readFileSync(
  new URL('../src/components/research/ResearchView.tsx', import.meta.url), 'utf8')
const classCorrelationCard = readFileSync(
  new URL('../src/components/homework/ClassCorrelationCard.tsx', import.meta.url), 'utf8')
const warningsPanel = readFileSync(
  new URL('../src/components/homework/WarningsPanel.tsx', import.meta.url), 'utf8')
const chatTools = readFileSync(
  new URL('../../backend/app/api/chat_tools.py', import.meta.url), 'utf8')

test('相关性分析移入教研页按需展开（C2/#15），成绩页保留明细直达入口', () => {
  assert.doesNotMatch(homeroomScores, /CorrelationCard/,
    'HomeroomScores 不再挂载相关性卡（「个人作业与成绩分析」并入学生档案页）')
  assert.doesNotMatch(homeroomScores, /homeworkScopeQuery/,
    '随卡卸载作业域作用域映射（班主任成绩页不再需要）')
  assert.doesNotMatch(teachingScores, /CorrelationCard/,
    'C2/#15：教学成绩页不再挂载 CorrelationCard（统计关联移入教研详情）')
  assert.match(teachingScores, /teaching\/research\?tab=correlation/,
    '教学成绩页保留「前往作业相关分析」直达入口（日常页仍能到达明细）')
  assert.match(researchView, /'correlation'/,
    '教研页提供「作业相关分析」页签')
  assert.match(researchView, /tab === 'correlation' && scopeQ && scope && !scopeError/,
    '相关分析按需展开（切到页签才挂载请求）')
  assert.match(researchView, /<CorrelationCard mode=\{mode\}/,
    '个人纵向分析挂入教研页')
  assert.match(researchView, /<ClassCorrelationCard mode=\{mode\}/,
    '班级横向分层相关挂入教研页')
  assert.match(classCorrelationCard, /diagnosisCorrelation\(/,
    '班级横向卡消费 P2-C1 分层端点')
  assert.match(classCorrelationCard, /n_too_small/,
    '小样本保护（覆盖分层少于 8 对不输出系数）如实展示')
  assert.match(classCorrelationCard, /不表示缺交拖了成绩/,
    '观察性限制说明（取消因果排名与剂量建议）')
  assert.match(warningsPanel, /recent_7d[\s\S]*recent_30d|recent_30d[\s\S]*recent_7d/,
    '预警名单并列近 7/30 天窗口统计')
  assert.match(warningsPanel, /不当作全交/,
    '无登记与零缺交分开（空周不作全交）')
  assert.doesNotMatch(workspace, /CorrelationCard/, '作业跟进页不再挂载相关性卡')
  // 两域路由都渲染同一容器（mode 由路径注入），作业域作用域映射不变
  assert.match(homeroomPage, /HomeworkWorkspace mode="homeroom"/)
  assert.match(teachingPage, /HomeworkWorkspace mode="teaching"/)
})

test('个人卡走独立逐人端点，拒绝班级系数与迟到响应', () => {
  assert.match(card, /studentHomeworkAnalysis\(mode, \{/)
  assert.match(apiV1, /diagnosis\/homework-students/)
  assert.doesNotMatch(card, /diagnosisCorrelation\(|corr\.layers|LayerRow|全班/)
  assert.match(card, /cancelled = true/)
  assert.match(card, /result\?\.key === key/)
  assert.match(card, /preferredExamName/)
  assert.match(card, /student\.timeline/)
})

test('个人分析显示年级与学科口径、配对分母与评价覆盖', () => {
  assert.match(card, /isBaseSubject\(subject\) \? '年级百分位' : '等级分'/)
  assert.match(card, /p.basis === 'grade_percentile' && p.percentile != null \? p.percentile \* 100/)
  assert.match(card, /reversed=\{percentileBasis && series.field === 'achievement'\}/)
  assert.match(card, /不含考试当日与考后作业/)
  assert.match(card, /提交率 × 较上次进步/)
  assert.match(card, /负面评价率 × 成绩水平/)
  assert.match(card, /evaluation_coverage/)
  assert.match(card, /unknown_batches/)
  assert.match(card, /Kendall τb为主/)
  assert.match(card, /不是置信区间/)
  assert.match(card, /tau_without_one/)
})

test('教学学科固定，个人选择可搜索，缺失趋势不补连', () => {
  assert.match(card, /const subject = teaching \? scopeSubject \?\? '' : subjectDraft/)
  assert.match(card, /搜索学生姓名或学号/)
  assert.match(card, /aria-pressed=/)
  assert.match(card, /connectNulls=\{false\}/)
  assert.match(card, /没有评价不代表优良/)
})

test('AI 工具注册表含 get_homework_correlation（两域可用，薄封装 P2 诊断模块）', () => {
  assert.match(chatTools, /def _tool_get_homework_correlation/, '工具 handler 存在')
  const specIdx = chatTools.indexOf('name="get_homework_correlation"')
  assert.ok(specIdx > 0, '注册表应有 get_homework_correlation 条目')
  const specBlock = chatTools.slice(specIdx, chatTools.indexOf('handler=_tool_get_homework_correlation', specIdx))
  assert.match(specBlock, /domains=\("homeroom", "teaching"\)/, '两域可用')
  assert.match(specBlock, /exam_name/, 'schema 含 exam_name')
  assert.match(specBlock, /person_id/, '单生必须传身份ID')
  assert.match(chatTools, /from app\.diagnosis\.student_homework import student_homework_analysis/)
  assert.match(chatTools, /from app\.diagnosis\.correlation import exam_homework_correlation/,
    '薄封装 P2 诊断相关性模块（A01 同源，不另写计算）')
})
