// 教学工作台学生明细与班级对比契约测试（Issue #5 / A3 升级：分开行政班与教学班、
// 任教班样本自算、真实满分绘图与纯数值回退、折叠原表细项与学校切线来源标注）。
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import path from 'node:path'
import { createRequire } from 'node:module'
import { fileURLToPath } from 'node:url'
import test from 'node:test'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import ts from 'typescript'
const nativeRequire = createRequire(import.meta.url)
const root = path.resolve(fileURLToPath(new URL('../src', import.meta.url)))
const cache = new Map()
function load(file) {
  const resolved = path.join(root, file)
  if (cache.has(resolved)) return cache.get(resolved)
  const exports = {}
  cache.set(resolved, exports)
  const source = readFileSync(resolved, 'utf8')
  const code = ts.transpileModule(source, { compilerOptions: {
    module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true,
  }}).outputText
  new Function('exports', 'require', code)(exports, id => {
    if (id === 'next/link') return { __esModule: true, default: ({children,...props}) => React.createElement('a', props, children) }
    if (id === '@/lib/workspace') return { workspaceHref: (url, mode) => `${url}?ws=${mode}` }
    if (id.startsWith('@/') || id.startsWith('.')) {
      const target = id.startsWith('@/') ? id.slice(2) : path.relative(root, path.resolve(path.dirname(resolved), id))
      return load(target + (['lib/utils','lib/comparable-series','lib/teaching-score-display','lib/class-compare','components/scores/band-colors'].includes(target) ? '.ts' : '.tsx'))
    }
    return nativeRequire(id)
  })
  return exports
}
const { TeachingStudentDetails } = load('components/scores/TeachingStudentDetails.tsx')
const { TeachingQualityTables } = load('components/scores/TeachingQualityTables.tsx')
const { percentileTrendValue } = load('lib/teaching-score-display.ts')
const render = (component, props) => renderToStaticMarkup(React.createElement(component, props))
const student = {person_id:7,name:'合成甲',class_label:'合成B',score:0,grade_score:40,grade_label:'E',rank:3,xueji_rank:12,grade_percentile:.023,source_domain:'teaching'}

test('合并学生明细使用后端顺序和名次，零值、姓名链接及缺考正确，无来源列', () => {
  const html=render(TeachingStudentDetails,{grade:2, rows:[student,{...student,person_id:8,name:'合成乙',score:null,grade_score:null,grade_label:null,rank:null}]})
  for(const h of ['姓名','班级','原始分','等级分','等级','范围内名次']) assert(html.includes(`>${h}<`))
  assert.doesNotMatch(html,/来源|教学域|学籍排名|年级百分比/)
  assert.match(html,/href="\/student\/7\?ws=teaching"/)
  assert(html.indexOf('合成甲')<html.indexOf('合成乙'))
  assert.match(html,/>0<\/td>/)
  assert.match(html,/>3<\/td>/,'直接呈现给定的后端名次')
  assert.match(html,/>—<\/td>/)
  assert.match(html,/class="[^"]*sticky left-0 z-30[^"]*"[^>]*>姓名</)
  assert.match(html,/class="[^"]*sticky left-20 z-30[^"]*"[^>]*>班级</)
})

test('高一显示来源学籍排名与百分比，未知年级显示指标并集，HTML 转义',()=>{
  const html=render(TeachingStudentDetails,{grade:1,rows:[{...student,name:'<script>合成</script>'}]})
  assert.match(html,/>学籍排名</);assert.match(html,/>年级百分比</);assert.match(html,/>2\.3%</)
  assert.doesNotMatch(html,/>等级分<|>等级<|<script>/)
  const unknown=render(TeachingStudentDetails,{grade:null,rows:[student]})
  for(const h of ['等级分','等级','学籍排名','年级百分比']) assert(unknown.includes(`>${h}<`))
})

const cls=(label,kind='administrative',source='official')=>({
  id:kind+':'+label,class_kind:kind,class_label:label,teacher_name:null,class_type:null,source,
  raw_avg:source==='official'?0:72,grade_avg:source==='official'?55:null,managed_class_id:kind==='teaching'?7:null,
  actual_count:source==='official'?0:10,expected_count:source==='official'?0:10,sample_count:source==='official'?0:10,
  sample_stats:source==='estimated'?{valid_count:10,missing_count:0,expected_count:10,avg:72,median:73,q1:68,q3:78,max:90,min:55,stddev:10.2,quantile_method:'linear_r7'}:null,
  metrics:{expected_count:0,actual_count:0,raw_avg:0,grade_avg:55,stddev:0,chinese_avg:91.2,math_avg:0,english_avg:null,main_three_avg:280.7,bands:[{label:'C+',count:0,ratio:.833}]},
  raw_rank:1,raw_diff:null,
})
const comparison={
  exam:{id:1,exam_name:'合成月考',exam_date:'2030-11-01',grade:2,subject:'物理'},
  metadata:{data_revision:1},
  overall:{raw:null,grade:null},
  warnings:[],
  classes:[cls('10'),cls('2'),cls('合成A2','teaching'),cls('合成A10','teaching'),cls('样本','teaching','estimated')],
}

test('Issue #5：分开行政班官方、教学班官方与任教班样本自算，不跨班类合并（防同人重叠）；原表细项默认折叠',()=>{
  const html=render(TeachingQualityTables,{data:comparison,grade:2})
  assert.match(html,/行政班与教学班包含同一批学生（同人重叠）/, '同时存在两类班时必须提示同人重叠并分开展示')
  assert.match(html,/行政班官方质量对比/, '行政班官方独立成卡')
  assert.match(html,/教学班官方质量对比/, '教学班官方独立成卡')
  assert.match(html,/任教班自算对比（非全级）/, '任教班样本估算独立成卡并标明非全级')
  assert.match(html,/中位数/, '任教班样本自算卡展示中位数')
  assert.match(html,/>中间 50%</, '任教班样本自算卡展示中间 50% 区间')
  assert.doesNotMatch(html,/中间 50%（25%–75% 百分位）/, '中间 50% 列头不再冗长')
  assert.match(html,/<details/, '极值、标准差与官方原表细项默认折叠')
  assert.match(html,/aria-label="质量分析表"/, '折叠区内保留完整官方原表')
  assert.doesNotMatch(html,/>语文<|>数学<|>英语<|>三大门<|>280\.7<|>91\.2</,'不展示跨学科语数英三大门列')
  assert(html.indexOf('>2<span')<html.indexOf('>10<span'),'行政班自然序 2 < 10')
  assert(html.indexOf('>合成A2<span')<html.indexOf('>合成A10<span'),'教学班自然序 A2 < A10')
  assert.match(html,/>83\.3%/)
})

const bandCls=(label,kind,counts,avg=70,actual=40,fullScore=null)=>({
  id:kind+':'+label,class_kind:kind,class_label:label,teacher_name:null,class_type:null,source:'official',
  raw_avg:avg,grade_avg:null,actual_count:actual,expected_count:actual,full_score:fullScore,
  managed_class_id:kind==='teaching'?7:null,sample_count:0,
  metrics:{expected_count:actual,actual_count:actual,raw_avg:avg,stddev:5,full_score:fullScore,bands:Object.entries(counts).map(([l,count])=>({label:l,count,ratio:count/actual}))},
  raw_rank:1,
})
const banded={
  ...comparison,
  classes:[
    bandCls('1','administrative',{'A+':1,A:8,'B+':10},90,10),
    bandCls('2','administrative',{'A+':2,A:6,'B+':12},70,40),
    bandCls('合成A2','teaching',{A:3,'B+':8},70,40),
    bandCls('合成A10','teaching',{'A+':2,A:5,'B+':7},60,40),
  ],
}

test('Issue #5：切线堆叠条按班类严格隔离（行政班合计仅含行政班且 10人90+40人70=74，教学班无互斥证据不合并合计）',()=>{
  const html=render(TeachingQualityTables,{data:banded,grade:2})
  // 行政班 2 行 + 本组切线合计 = 3 条轨道；教学班 2 行（无官方汇总且无互斥证据 → 不出合计）= 2 条轨道；共 5 条
  assert.equal((html.match(/rounded-full bg-slate-100/g)??[]).length,5)
  assert.match(html,/本组合计（共 39 人）/, '行政班合计仅含行政班 19+20=39 人，绝不叠算教学班')
  assert.match(html,/实考人数加权均分：74\.00/, '10 人 90 分 + 40 人 70 分按实考加权得 74')
  assert.match(html,/均 74<\/span>/, '行政班合计均分为加权 74')
  assert.match(html,/分段标准来源：按学校质量分析表 11 档等级|学校原表分段人数（按学校质量分析表 11 档等级/, '学校分段必须标明来源')
  assert.match(html,/暂不合并计算总体均分：教学班缺少同范围官方汇总，且各班可能存在重复学生/, '教学班无互斥证据时拒绝直接合并总体均分')
})

test('堆叠条交互契约：Radix 悬浮 150ms、同等级跨行联动高亮、白色细分隔线、Viridis 按等级总数取色',()=>{
  const tables=readFileSync(path.join(root,'components/scores/TeachingQualityTables.tsx'),'utf8')
  assert.match(tables,/<TooltipProvider delayDuration=\{150\}>/)
  assert.match(tables,/<TooltipTrigger asChild>\s*<div\s+className=\{cn\(/)
  assert.match(tables,/\[&>\*\+\*\]:border-l \[&>\*\+\*\]:border-white\/90/)
  assert.match(tables,/hoverBand != null && hoverBand !== i && 'opacity-25'/)
  assert.match(tables,/hoverBand === i && 'ring-1 ring-inset ring-slate-900\/50'/)
  assert.match(tables,/onMouseEnter=\{\(\) => setHoverBand\(i\)\}/);assert.match(tables,/onMouseLeave=\{\(\) => setHoverBand\(null\)\}/)
  assert.match(tables,/bandBarColor\(i, labels\.length\)/)
  assert.doesNotMatch(tables,/INFERNO_ANCHORS/)
  assert.match(tables,/toFixed\(1\)\}%/)
})

test('等级人数全空或未导入时不出堆叠条',()=>{
  const html=render(TeachingQualityTables,{data:comparison,grade:2})
  assert.doesNotMatch(html,/rounded-full bg-slate-100|h-2 w-2 rounded-sm/)
  const noBands=render(TeachingQualityTables,{data:{...comparison,classes:comparison.classes.map(c=>({...c,metrics:{...c.metrics,bands:undefined}}))},grade:2})
  assert.doesNotMatch(noBands,/rounded-full bg-slate-100/)
})

test('Issue #5：150 分卷均分 120 按真实满分 150 绘图不截顶，满分不明退回纯数值展示',()=>{
  const paper150={
    ...comparison,
    exam:{...comparison.exam,grade:1,full_score:150},
    classes:[
      bandCls('1','administrative',{'优秀人数（150-128）':10},120,40,150),
      bandCls('2','administrative',{'优秀人数（150-128）':8},110,40,150),
    ],
  }
  const html150=render(TeachingQualityTables,{data:paper150,grade:1})
  assert.match(html150,/真实满分 150 分/, '150 分卷按真实满分 150 绘图')
  assert.doesNotMatch(html150,/满分不明 · 按数值展示/)

  const unknownPaper={
    ...comparison,
    exam:{...comparison.exam,grade:2,full_score:null},
    classes:[bandCls('1','administrative',{'A+':2},120,40,null)],
  }
  const htmlUnknown=render(TeachingQualityTables,{data:unknownPaper,grade:2})
  assert.match(htmlUnknown,/满分不明 · 按数值展示/, '满分不明时退回纯数值展示')
  assert.match(htmlUnknown,/>120</, '均分 120 完整显示不截顶')
})

test('图例圆点颜色回归：recharts 图例圆点取 Bar 系列 fill 且两色可区分',()=>{
  const rc=nativeRequire('recharts')
  const data=[{n:'甲',raw:66,grade:53,mine:true},{n:'乙',raw:60,grade:49,mine:false}]
  const el=React.createElement(rc.BarChart,{width:400,height:250,data},
    React.createElement(rc.XAxis,{dataKey:'n'}),
    React.createElement(rc.YAxis,null),
    React.createElement(rc.Legend,{iconType:'circle'}),
    React.createElement(rc.Bar,{dataKey:'raw',name:'原始分均分',fill:'#1f7fd6'},
      data.map((d,i)=>React.createElement(rc.Cell,{key:i,fillOpacity:d.mine?0.9:0.35}))),
    React.createElement(rc.Bar,{dataKey:'grade',name:'等级分均分',fill:'#94a3b8'},
      data.map((d,i)=>React.createElement(rc.Cell,{key:i,fillOpacity:d.mine?0.9:0.35}))),
  )
  const html=renderToStaticMarkup(el)
  const attr=(tag,name)=>{const m=tag.match(new RegExp(' '+name+'="([^"]*)"'));return m?m[1]:null}
  const paths=[...html.matchAll(/<path [^>]*>/g)].map(m=>m[0])
  const dots=paths.filter(t=>t.includes('recharts-symbols')).map(t=>attr(t,'fill'))
  assert.deepEqual(dots,['#1f7fd6','#94a3b8'])
})

test('样本估算视图退役：compare 页只渲染官方质量分析，无旧模板入口',()=>{
  const page=readFileSync(path.join(root,'app/compare/page.tsx'),'utf8')
  assert.doesNotMatch(page,/样本估算|LegacyComparePage|fetchTeachingClassCompare|fetchTeachingStats|deriveRanks|SortableHead|listExams/)
  assert.match(page,/<TeachingPlatformCompare \/>/)
  assert.match(page,/router\.replace\('\/homeroom\/compare'\)/)
  const compare=readFileSync(path.join(root,'components/scores/TeachingPlatformCompare.tsx'),'utf8')
  assert.doesNotMatch(compare,/onLegacy|旧模板/)
})

test('高一质量表折叠细项保留原分数段与单科指标',()=>{
  const html=render(TeachingQualityTables,{data:comparison,grade:1})
  assert.match(html,/单科总分/);assert.match(html,/最高分/);assert.match(html,/最低分/)
  assert.doesNotMatch(html,/>语文<|>等级<|>A\+<|三大门/)
})

test('趋势仅使用导入百分比，0分及0%有效，缺考和无百分比均断开',()=>{
  assert.equal(percentileTrendValue({score:90,grade_percentile:.023}),2.3)
  assert.equal(percentileTrendValue({score:0,grade_percentile:0}),0)
  assert.equal(percentileTrendValue({score:1,grade_percentile:1}),100)
  for(const p of [null,undefined,NaN,Infinity,-.1,1.1])assert.equal(percentileTrendValue({score:90,grade_percentile:p}),null)
  assert.equal(percentileTrendValue({score:null,grade_percentile:.1}),null)
  const page=readFileSync(path.join(root,'app/student/[id]/page.tsx'),'utf8')
  const comparable=readFileSync(path.join(root,'lib/comparable-series.ts'),'utf8')
  assert.match(page,/domain=\{\[0, 100\]\} reversed/)
  assert.match(page,/ticks=\{\[0, 25, 50, 75, 100\]\} interval=\{0\}/)
  assert.match(page,/connectNulls=\{false\}/)
  assert.match(page,/buildTeachingStudentSeries/)
  assert.match(comparable,/percentileTrendValue\(\{ score: p\.score, grade_percentile: p\.gradePercentile \}\)/)
  assert.doesNotMatch(page,/value: metricValue\(p\)/)
})

test('成绩页去除分班计算与重复对比，对比页不再读取或显示学生明细',()=>{
  const page=readFileSync(path.join(root,'components/scores/TeachingScores.tsx'),'utf8')
  assert.match(page,/<TeachingStudentDetails[\s\S]{0,120}rows=\{(?:students|filteredStudents)\}[\s\S]{0,120}grade=\{examGrade\}/)
  assert.doesNotMatch(page,/classGroups|fetchTeachingClassCompare|ClassComparePanel/)
  const compare=readFileSync(path.join(root,'components/scores/TeachingPlatformCompare.tsx'),'utf8')
  assert.doesNotMatch(compare,/platformStudents|学生成绩明细|TeachingQualitySupplement/)
})

test('高二语数英明细按年级百分比展示，隐藏残留等级', () => {
  const html = render(TeachingStudentDetails, {grade:2, isCore:true, rows:[student]})
  assert.match(html, /年级百分比/)
  assert.doesNotMatch(html, />等级分<|>等级</)
})
