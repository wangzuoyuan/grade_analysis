import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import vm from 'node:vm'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import ts from 'typescript'

// 执行页面中的真实表格组件，验证合并格和数据位置，而不是检查源码写法。
const source = readFileSync(new URL('../src/components/scores/HomeroomScores.tsx', import.meta.url), 'utf8')
const tableCss = readFileSync(new URL('../src/components/scores/homeroom-tables.module.css', import.meta.url), 'utf8')
const ast = ts.createSourceFile('HomeroomScores.tsx', source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX)
const names = new Set(['formatGradePct', 'subjectColumnGroups', 'summaryNumber', 'ClassAveragesTable'])
const extracted = ast.statements.filter(node => ts.isFunctionDeclaration(node) && names.has(node.name?.text))
assert.equal(extracted.length, names.size)
const code = ts.transpileModule(extracted.map(node => node.getText(ast)).join('\n'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.React, target: ts.ScriptTarget.ES2020 },
}).outputText
const tags = {
  Card: 'section', CardContent: 'div', CardHeader: 'div', CardTitle: 'h2', CardDescription: 'p',
  Table: 'table', TableBody: 'tbody', TableHeader: 'thead', TableRow: 'tr', TableCell: 'td', TableHead: 'th',
  Button: 'button', Download: 'span', FileSpreadsheet: 'span',
}
const scope = {
  React, Fragment: React.Fragment,
  cn: (...args) => args.filter(Boolean).join(' '),
  tableStyles: Object.fromEntries(['table', 'classType', 'classNumber', 'currentClassNumber', 'summaryGroup', 'summaryLabel', 'stickyCol', 'freezeCol'].map(key => [key, key])),
  formatScore: value => value == null ? '—' : Number.isInteger(value) ? String(value) : value.toFixed(1),
  ...tags,
}
vm.runInNewContext(code, scope)

test('平行班汇总紧随本组成绩，实验班汇总紧随实验班，合并格与各列数值对应', () => {
  const makeRow = (class_num, class_type, score) => ({
    class_num, class_type, teacher_name: '合成教师',
    subjects: { '语文': score, '物理_原始': score, '物理_等级': score },
    // 后端仍下发五指标包；组件应只取 均分，率值/标准差一律不渲染（2026-10-22 拍板）
    totals: { '3+3': { '均分': score, '及格率': 80, '高分率': null, '低分率': 5, '标准差': 10 } },
    total_ranks: { '3+3': 1 },
  })
  const markup = renderToStaticMarkup(React.createElement(scope.ClassAveragesTable, { data: {
    exam_name: '合成布局测评', current_class_num: 2,
    subjects: ['语文', '物理_原始', '物理_等级'], total_types: ['3+3'],
    rows: [makeRow(1, '平行班', 60), makeRow(2, '平行班', 80), makeRow(3, '实验班', 90)],
  } }))
  const body = markup.match(/<tbody>([\s\S]*?)<\/tbody>/)[1]
  const rows = [...body.matchAll(/<tr[^>]*>([\s\S]*?)<\/tr>/g)].map(match => match[1])
  assert.equal(rows.length, 9)
  assert.match(rows[0], /平行班/)
  assert.match(rows[1], /本班/)
  assert.match(rows[2], /rowspan="3"[^>]*>平行班汇总/)
  assert.match(rows[2], /colspan="2"[^>]*>各班均分的平均/i, '缺实考人数时明确标「各班均分的平均」，不标年级均分')
  assert.match(rows[2], />70<\/td>/, '平均值来自本组两班')
  assert.match(rows[3], />80<\/td>/, '最高值来自本组')
  assert.match(rows[4], />60<\/td>/, '最低值来自本组')
  assert.match(rows[5], /实验班/)
  assert.match(rows[6], /rowspan="3"[^>]*>实验班汇总/)
  assert.match(rows[6], />90<\/td>/)
  assert.equal((body.match(/汇总<\/td>/g) ?? []).length, 2, '每组名称仅渲染一次')
  assert.doesNotMatch(body, /及格率|高分率|低分率|标准差|80%|>10<\/td>/, '总分率值/标准差列已删除：后端五指标包在场也不渲染')
  // 2026-10-22 尺寸改造：限高双轴滚动 + 两级粘性表头（module.css 统一注入 top/z/行高）+ 冻结前两列
  assert.match(markup, /max-h-\[70vh\]/, '均分表容器限高 70vh')
  assert.match(markup, /overflow-auto/, '容器双轴滚动')
  assert.match(tableCss, /thead tr:first-child th\s*\{\s*position: sticky;\s*top: 0;\s*z-index: 30;/, '第一级表头吸顶（含 rowSpan 跨行格）')
  assert.match(tableCss, /thead tr:nth-child\(2\) th\s*\{\s*position: sticky;\s*top: 2rem;/, '第二级表头吸在第一级正下方（第一级行高 2rem）')
  assert.match(tableCss, /height: 2rem;/, '两级表头固定行高保证偏移对齐')
  assert.match(tableCss, /border-collapse: separate/, 'separate 边框：collapse 下粘性格边框不随定位移动')
  assert.match(tableCss, /td\.stickyCol\s*\{\s*background: inherit/, '冻结列背景继承所在行（斑马纹/汇总/悬浮同步，防滚动透字）')
  assert.match(markup, /sticky left-0 w-24/, '班级类型表头冻结在最左')
  assert.match(markup, /sticky left-24 w-16/, '班级表头冻结在类型列右侧（left=类型列宽 6rem）')
  assert.match(body, /sticky left-0 z-10 w-24/, '数据行班级类型格冻结')
  assert.match(body, /sticky left-24 z-10 w-16/, '数据行班级格冻结')
  assert.match(body, /stickyCol/, '冻结格带不透明背景类')
})

test('Issue #5 汇总口径：有效 0 分班不被丢弃，仅缺值（null）或实考 0 人班排除；有实考人数时按实考加权', () => {
  // 1. 缺人数场景：0 分班不被丢弃，(60+0+80)/3 = 46.67，明确标「各班均分的平均」
  const makeRow = (class_num, chinese, physics, counts = {}) => ({
    class_num, class_type: '平行班', teacher_name: '合成教师',
    subjects: { '语文': chinese, '物理_原始': physics, '物理_等级': physics, '化学_原始': null },
    totals: { '3+3': { '均分': physics } },
    total_ranks: { '3+3': 1 },
    ...counts,
  })
  const markup = renderToStaticMarkup(React.createElement(scope.ClassAveragesTable, { data: {
    exam_name: '合成汇总口径测评', current_class_num: 1,
    subjects: ['语文', '物理_原始', '物理_等级', '化学_原始'], total_types: ['3+3'],
    rows: [makeRow(1, 90, 60), makeRow(2, 88, 0), makeRow(3, 92, 80)],
  } }))
  const body = markup.match(/<tbody>([\s\S]*?)<\/tbody>/)[1]
  const rows = [...body.matchAll(/<tr[^>]*>([\s\S]*?)<\/tr>/g)].map(match => match[1])
  assert.equal(rows.length, 6, '3 数据行 + 3 汇总行')
  assert.match(rows[3], /colspan="2"[^>]*>各班均分的平均/i)
  assert.match(rows[3], />46\.7<\/td>/, '有效 0 分班不被丢弃：(60+0+80)/3=46.67')
  assert.match(rows[3], />90<\/td>/, '全有值列照常平均')
  assert.match(rows[4], />80<\/td>/, '最高为 80')
  assert.match(rows[5], />0<\/td>/, '有效 0 分班进入最低')
  for (const idx of [3, 4, 5]) {
    const cells = [...rows[idx].matchAll(/<td[^>]*>([\s\S]*?)<\/td>/g)].map(match => match[1])
    assert.ok(cells.includes('—'), `第 ${idx} 行全空列（化学_原始=null）应显示 —`)
  }

  // 2. 含同科实考人数场景：10 人均分 90 + 40 人均分 70 = 74，实考 0 人班排除
  const weightedMarkup = renderToStaticMarkup(React.createElement(scope.ClassAveragesTable, { data: {
    exam_name: '合成加权测评', current_class_num: 1,
    subjects: ['语文'], total_types: ['3+3'],
    rows: [
      makeRow(1, 90, 90, { subject_counts: { '语文': 10 }, total_counts: { '3+3': 10 } }),
      makeRow(2, 70, 70, { subject_counts: { '语文': 40 }, total_counts: { '3+3': 40 } }),
      makeRow(3, 0, 0, { subject_counts: { '语文': 0 }, total_counts: { '3+3': 0 } }),
    ],
  } }))
  const wBody = weightedMarkup.match(/<tbody>([\s\S]*?)<\/tbody>/)[1]
  const wRows = [...wBody.matchAll(/<tr[^>]*>([\s\S]*?)<\/tr>/g)].map(match => match[1])
  assert.match(wRows[3], /colspan="2"[^>]*>加权平均/i)
  assert.match(wRows[3], />74<\/td>/, '10 人 90 分 + 40 人 70 分加权 = 74（实考 0 人班不拉低）')
})

test('2026-10-22 明细表尺寸：限高容器+粘性表头+冻结学号/姓名列+3+3口径脚注', () => {
  const studentsIdx = source.indexOf('学生成绩明细表')
  const studentsTabIdx = source.indexOf('value="students"')
  assert.ok(studentsIdx > 0 && studentsTabIdx > 0, '应能定位学生成绩明细表板块')
  // 明细表容器限高 + 内层 Table 包装交还滚动容器（sticky 绑定外层）
  const containerIdx = source.indexOf('max-h-[70vh] overflow-auto rounded-lg border border-slate-200', studentsTabIdx)
  assert.ok(containerIdx > 0, '明细表容器应限高 70vh 双轴滚动')
  assert.match(source.slice(studentsTabIdx, containerIdx + 650), /wrapperClassName="overflow-visible"/, '内层 Table 包装须 overflow-visible（否则 sticky 被内层滚动容器截胡）')
  // 冻结学号（w-24）/姓名（left-24，紧贴学号列右缘）两列：表头 + 数据格
  // （表头吸顶由 module.css 注入，JSX 侧只断言冻结列的 left 偏移与列宽）
  assert.match(source, /sticky left-0 w-24[^\n]+tableStyles\.freezeCol,[^\n]+\)}>\s*<ScoreSortButton[^\n]+>学号/, '学号表头冻结最左并支持排序')
  assert.match(source, /sticky left-24 w-20 whitespace-nowrap border-r text-center text-xs', tableStyles\.freezeCol\)}>姓名/, '姓名表头冻结在学号右侧（freezeCol 抬 z）')
  assert.match(source, /sticky left-0 z-10 w-24 whitespace-nowrap border-r text-xs tabular-nums/, '学号数据格冻结')
  assert.match(source, /sticky left-24 z-10 w-20 whitespace-nowrap border-r text-sm font-medium/, '姓名数据格冻结')
  // +3 口径脚注
  assert.match(source, /\+3总分为选修三门等级分之和（学校导出口径），与各科原始分列不直接相加。/, '+3 口径脚注必须在场')
})

test('2026-10-28 明细表学科百分位列 + 高一五门/九门4子列 + 展开雷达脱滚', () => {
  // 学科百分位：非选科组 = 分数/百分位 两个子列（表头 + 数据格），与总分组同口径（年级前%）
  assert.match(source, /\$\{g\.subject\}-score`} aria-sort=\{isStudentSort\('scores', g\.subject\)/, '非选科组子列表头：分数（排序按钮移到子列）')
  assert.match(source, /\$\{g\.subject\}-pct`} className="whitespace-nowrap border-r text-center text-xs">百分位</, '非选科组子列表头：百分位')
  assert.match(source, /s\.percentiles\?\.\[g\.subject\]/, '学科百分位取 percentiles 单科键（接口本就下发，纯前端展示）')
  assert.match(source, /\$\{g\.subject\}-pct`} className="whitespace-nowrap border-r text-right tabular-nums text-xs text-slate-500"/, '学科百分位数据格（缺失上游已灰显「—」）')
  assert.equal(scope.formatGradePct(0.5696), '56.96%', '0–1 小数 → 「56.96%」前% 文案')
  assert.equal(scope.formatGradePct(0.0778), '7.78%', '前导 0 百分位不丢精度')
  assert.match(source, /formatGradePct\(pct\)/, '学科与总分组共用同一格式化 helper')
  // 高一五门/九门扩为 总分/百分位/名次/班名次 4 子列；+3 等级和无名次恒单列
  assert.match(source, /RANK_CAPABLE_TOTALS = new Set<string>\(\['主三门', '3\+3', '五门', '九门'\]\)/, '带百分位/名次的总分口径集合（totalCols 本身按年级下发）')
  assert.match(source, /totalCols\.filter\(\(tt\) => RANK_CAPABLE_TOTALS\.has\(tt\)\)/, 'rankTotalCols 按集合过滤')
  assert.match(source, /RANKLESS_TOTALS = new Set<string>\(\['\+3'\]\)/, '+3 不在名次口径集合（段位分布排除集仍在）')
  // 学科组恒 2 子列 → 展开行 colSpan 公式同步
  assert.match(source, /studentGroups\.length \* 2/, '展开行 colSpan：学科组恒 2 格')
  // 展开雷达脱滚：sticky 挂内层 div（不是 td——td 横跨全列=行宽零余量，sticky 不能越出包含块故永不钉住，
  // 真实浏览器实测 left=-571 随表滚走）+ 内层宽度=滚动容器可视宽（ResizeObserver 跟随）
  assert.match(source, /ref=\{studentsViewportRef\} className="max-h-\[70vh\] overflow-auto rounded-lg border border-slate-200"/, '滚动容器挂测宽 ref（class 原样保留供既有断言）')
  assert.match(source, /new ResizeObserver\(/, 'ResizeObserver 跟随容器尺寸变化')
  assert.match(source, /className="bg-white p-0 align-top"\s*>\s*<div\s+className="sticky left-0 z-10 border-t border-slate-100 bg-slate-50\/70 p-4"/, '展开行：td 不 sticky，sticky 挂在内层限宽 div 上')
  assert.doesNotMatch(source, /className="sticky left-0 z-10 bg-white p-0 align-top"/, 'td 上挂 sticky 是无效写法（包含块零余量），不得回退')
  assert.match(source, /width: Math\.max\(\(studentsViewportW \?\? 1124\) - 24, 480\), maxWidth: '100%'/, '面板宽度=容器可视宽−24px 余量（未测得前回退 1100px；不留余量滚到最右端会被钉出 ~10px）')
  assert.match(source, /groupClassName="max-w-\[560px\]"/, '展开区每张雷达限宽，两张相邻紧凑（档案页不传不受影响）')
})

test('2026-10-23 冻结表头 z 层级：冻结格必须高于同排滑动表头（否则被后画的滑动格盖住，横向滚动看似错位）', () => {
  // 根因：module.css 给同排所有表头格统一 z（一级 30 / 二级 20），z 相同时按 DOM
  // 顺序绘制，冻结列排最前先画、被后画的滑动表头格（不透明底色）整块盖住。
  // 表体不受影响：冻结 td 有 z-10，滑动 td 无 z。
  assert.match(tableCss, /thead tr:first-child th\.freezeCol\s*\{\s*z-index: 40;/, '冻结表头格 z=40，高于一级滑动 30 与二级滑动 20')
  // 均分表：班级类型/班级 两个冻结表头挂 freezeCol（渲染态 class 含 freezeCol）
  const avg = renderToStaticMarkup(React.createElement(scope.ClassAveragesTable, { data: {
    exam_name: '合成z层级测评', current_class_num: 1,
    subjects: ['语文'], total_types: ['3+3'],
    rows: [{ class_num: 1, class_type: '平行班', teacher_name: '合成教师', subjects: { '语文': 90 }, totals: { '3+3': { '均分': 90 } }, total_ranks: { '3+3': 1 } }],
  } }))
  assert.match(avg, /class="[^"]*freezeCol[^"]*"[^>]*>班级类型</, '均分表 班级类型 冻结表头挂 freezeCol')
  assert.match(avg, /class="[^"]*freezeCol[^"]*"[^>]*>班级</, '均分表 班级 冻结表头挂 freezeCol')
  // 明细表：学号/姓名 两个冻结表头挂 freezeCol
  assert.equal((source.match(/tableStyles\.freezeCol/g) ?? []).length, 4, '两张表共 4 个冻结表头格挂 freezeCol（类型/班级/学号/姓名）')
  // 教学侧学生明细表（无 module css，Tailwind 工具类）：冻结 th z-30 高于滑动 th z-20
  const teachingSource = readFileSync(new URL('../src/components/scores/TeachingStudentDetails.tsx', import.meta.url), 'utf8')
  assert.match(teachingSource, /sticky left-0 z-30 w-20 bg-white">姓名/, '教学学生表 姓名冻结表头 z=30')
  assert.match(teachingSource, /sticky left-20 z-30 w-24 bg-white">班级/, '教学学生表 班级冻结表头 z=30')
  assert.match(teachingSource, /sticky top-0 z-20 bg-white/, '教学学生表 滑动表头维持 z=20（低于冻结列）')
})
