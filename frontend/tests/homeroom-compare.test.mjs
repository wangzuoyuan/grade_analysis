// 班主任工作台「班级对比」页契约测试（Issue #5 / A3；契约 p3-imports-analysis.md §2.1）。

import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'

const apiV1 = readFileSync(new URL('../src/lib/api-v1.ts', import.meta.url), 'utf8')
const sidebar = readFileSync(new URL('../src/components/layout/Sidebar.tsx', import.meta.url), 'utf8')
const topbar = readFileSync(new URL('../src/components/layout/Topbar.tsx', import.meta.url), 'utf8')
const comparePage = readFileSync(new URL('../src/app/compare/page.tsx', import.meta.url), 'utf8')
const homeroomComparePage = readFileSync(new URL('../src/app/homeroom/compare/page.tsx', import.meta.url), 'utf8')
const component = readFileSync(new URL('../src/components/scores/HomeroomCompare.tsx', import.meta.url), 'utf8')

test('侧栏有班主任「班级对比」入口（仅班主任域，插在成绩分析之后）', () => {
  const idx = sidebar.indexOf("href: '/homeroom/compare'")
  assert.ok(idx > 0, '侧栏应有 /homeroom/compare 条目')
  const ctx = sidebar.slice(idx, idx + 320)
  assert.match(ctx, /label: '班级对比'/, '条目文案为「班级对比」')
  assert.match(ctx, /match: \(p\) => p\.startsWith\('\/homeroom\/compare'\)/, '条目匹配 /homeroom/compare 前缀')
  assert.match(ctx, /modes: \['homeroom'\]/, '条目仅班主任域可见')
  assert.match(ctx, /icon: BarChart3/, '沿用 BarChart3 图标')
  const scoresIdx = sidebar.indexOf("href: '/homeroom/scores'")
  assert.ok(scoresIdx > 0 && scoresIdx < idx, '班主任班级对比应插在「成绩分析」条目之后')
  const teachIdx = sidebar.indexOf("href: '/compare'")
  assert.ok(teachIdx > 0, '教学侧 /compare 条目保留')
  const teachCtx = sidebar.slice(teachIdx, teachIdx + 260)
  assert.match(teachCtx, /modes: \['teaching'\]/, '教学侧 /compare 仍仅教学域可见')
  assert.match(topbar, /compare: '班级对比'/, 'Topbar compare 段标签应为「班级对比」')
})

test('班主任班级对比页存在并渲染 HomeroomCompare', () => {
  assert.match(homeroomComparePage, /HomeroomCompare/, '页面应渲染 HomeroomCompare 组件')
  assert.match(homeroomComparePage, /班级对比 · 班主任工作台/, 'metadata 标题应为「班级对比 · 班主任工作台」')
  assert.match(homeroomComparePage, /Suspense/, '页面应有 Suspense 边界（useSearchParams 预渲染）')
})

test('组件读取官方班级均分表与 homeroom 考试清单，绝不触教学域', () => {
  assert.match(component, /fetchHomeroomClassAverages/, '必须读取官方班级均分表端点')
  assert.match(component, /listExams\('homeroom'/, '必须按 homeroom 模式拉考试清单')
  assert.doesNotMatch(component, /fetchTeaching|platformCompare|platformExams/, '班主任班级对比组件不得发教学域请求')
  assert.match(apiV1, /current_class_num\?: number \| null/, 'api-v1 类型应含 current_class_num 可空字段')
})

test('Issue #5：按真实满分绘图、满分不明退回纯数值（不截顶、不硬编码 100 分）', () => {
  assert.match(component, /resolveFullScorePlot/, '必须调用 resolveFullScorePlot 解析真实满分与纯数值回退')
  assert.match(component, /domain=\{\[0, plotResolution\.fullScore\]\}/, '柱状图 YAxis 必须按真实满分绘图')
  assert.match(component, /满分不明 · 按数值展示/, '满分不明时须标注按数值展示')
  assert.doesNotMatch(component, /Math\.min\(100/, '不得按 100 分截顶')
})

test('本班高亮使用 current_class_num，本班柱不透明其他班灰色半透明', () => {
  assert.match(component, /current_class_num/, '必须消费 current_class_num')
  assert.match(component, /row\.class_num === currentClassNum/, '本班判断须按 class_num 与 current_class_num 相等')
  assert.match(component, /entry\.isCurrent \? CURRENT_BAR_COLOR : OTHER_BAR_COLOR/, '柱色须逐格区分本班与其他班')
  assert.match(component, /formatClassLabel/, '本班徽章须用规范年级标签（如「高二6班」），不得裸拼数字年级')
})

test('Issue #5：缺数据显示「—」不转 0；均差动态标口径（绝不把等权平均标成较年级均差）；区分班型/官方排名/页面排序与导出', () => {
  assert.match(component, /value\.toFixed\(1\) : '—'/, '均分缺值单元格应渲染「—」而非折算 0')
  assert.match(component, /diff == null \? \(\s*'—'/, '均差缺值单元格应渲染「—」')
  assert.doesNotMatch(component, /\?\? 0/, '不得把缺值转 0')
  assert.match(component, /totals\.includes\('主三门'\)/, '默认口径优先「主三门」')
  assert.match(component, /averages\?\.total_types/, 'total 口径下拉须来自接口返回')
  assert.match(component, /averages\?\.subjects/, '单科口径下拉须来自接口返回')
  assert.match(component, /computeReferenceMean/, '基准均分须走共享 computeReferenceMean 规则')
  assert.match(component, /diffColumnLabel/, '均差列标题须动态跟随基准算法，绝不写死「较年级均差」')
  assert.doesNotMatch(component, /label="较年级均差"/, '不得硬编码「较年级均差」')
  assert.match(component, /label="班型内排名"/, '系统计算的班型内排名须标明口径')
  assert.match(component, /label="官方校名次"/, '官方原表校名次须单列区分')
  assert.match(component, /页面排序：\{sortDescription\}/, '须明示页面排序不改变排名值')
  assert.match(component, /导出当前对比/, '须提供与页面一致的 CSV 导出')
  assert.match(component, /<details/, '极值、标准差与原表细项须默认折叠')
  assert.match(component, /数值 0 按有效 0 分保留/, '有效 0 分班不被丢弃')
})

test('/compare 在 homeroom 模式直达 /homeroom/compare，teaching 模式渲染官方质量分析', () => {
  assert.match(comparePage, /router\.replace\('\/homeroom\/compare'\)/, 'homeroom 模式必须 replace 到 /homeroom/compare')
  assert.match(comparePage, /if \(mode === 'homeroom'\) router\.replace/, '跳转须以 homeroom 模式为条件')
  assert.match(comparePage, /<TeachingPlatformCompare \/>/, 'teaching 模式渲染官方质量分析主视图')
  assert.doesNotMatch(comparePage, /fetchTeachingClassCompare/, '本页不再发起样本班对比取数')
  assert.doesNotMatch(comparePage, /listExams\('teaching'/, '本页不再拉教学域考试清单')
  assert.doesNotMatch(comparePage, /WorkspaceSwitcher/, 'homeroom 分支不再渲染切换指引卡')
})
