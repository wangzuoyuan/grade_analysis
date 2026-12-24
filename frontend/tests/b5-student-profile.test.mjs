import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import ts from 'typescript'

const read = (path) => readFileSync(new URL('../src/' + path, import.meta.url), 'utf8')
const compile = (source) => ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
}).outputText
const asModule = (source) => 'data:text/javascript;base64,' + Buffer.from(source).toString('base64')
const followUp = asModule(compile(read('lib/follow-up-sync.ts')))
const {
  isTeachingStudentProfilePath, profileScope, readStudentReportAnchor, setTeachingProfileClass,
  stageParentPreview, studentProfileHref, studentReportHref, takeParentPreview, teachingProfileTermFilter, updateProfileTermQuery,
} = await import(asModule(
  compile(read('lib/student-profile.ts')).replace("'@/lib/follow-up-sync'", JSON.stringify(followUp)),
))
const { fetchParentStudentReport, fetchTeacherStudentReport, fetchStudentProfileAttention } = await import(
  asModule(compile(read('lib/api-v1.ts'))),
)

test('B5 深链和返回链接保留显式学年、学期、班级和任课域', () => {
  const saved = { academic_year_id: 1, term_id: 2, teaching_class_id: 5, class_id: 6 }
  assert.deepEqual(profileScope('teaching', saved, new URLSearchParams('academic_year_id=9')), {
    academic_year_id: 9, term_id: undefined, teaching_class_id: undefined,
  })
  const query = new URLSearchParams('academic_year_id=9&term_id=7&class_id=3')
  const scope = profileScope('homeroom', saved, query)
  assert.deepEqual(scope, { academic_year_id: 9, term_id: 7, class_id: 3 })
  assert.equal(studentProfileHref('homeroom', 23, scope), '/homeroom/students/23?academic_year_id=9&term_id=7&class_id=3')
  assert.equal(studentReportHref('homeroom', 23, scope, 'teacher', { examName: 'event:12', sourceExamKey: 'event:12' }),
    '/homeroom/students/23/report?academic_year_id=9&term_id=7&class_id=3&audience=teacher&exam_name=event%3A12')
  assert.equal(studentReportHref('teaching', 23, { teaching_class_id: 4 }, 'parent', { examName: 'event:12', sourceExamKey: 'event:12' }),
    '/student/23/report?teaching_class_id=4&ws=teaching')
})

for (const [mode, scope] of [
  ['homeroom', { academic_year_id: 9, term_id: 7, class_id: 3 }],
  ['teaching', { academic_year_id: 9, term_id: 7, teaching_class_id: 4 }],
]) {
  test('B5 历史考次从教师报告返回档案或经过家长预览后保持原始锚点 · ' + mode, () => {
    const origin = 'https://example.test'
    const selectedExam = 'event:7'
    const profile = new URL(studentProfileHref(mode, 23, scope, selectedExam), origin)
    const queueAnchor = profile.searchParams.get('exam_key')
    const teacher = new URL(studentReportHref(mode, 23, scope, 'teacher', {
      examName: selectedExam, sourceExamKey: queueAnchor,
    }), origin)
    const preserved = readStudentReportAnchor(teacher.searchParams)
    assert.deepEqual(preserved, { examName: selectedExam, sourceExamKey: selectedExam })

    const parent = new URL(studentReportHref(mode, 23, scope, 'parent', preserved), origin)
    assert.equal(parent.searchParams.has('exam_name'), false)
    assert.equal(parent.searchParams.has('exam_key'), false)
    assert.deepEqual(readStudentReportAnchor(parent.searchParams), { examName: null, sourceExamKey: null })

    const resumed = new URL(studentReportHref(mode, 23, scope, 'teacher', preserved), origin)
    assert.equal(resumed.href, teacher.href)
    const back = new URL(studentProfileHref(mode, 23, scope, preserved.sourceExamKey), origin)
    assert.equal(back.href, profile.href)
  })
}

test('B5 档案主报告入口只在同一预览地址交接一次历史考次', () => {
  const anchor = { examName: 'event:7', sourceExamKey: 'event:7' }
  for (const mode of ['homeroom', 'teaching']) {
    const href = studentReportHref(mode, 23, { academic_year_id: 9 }, 'parent', anchor)
    stageParentPreview(href, anchor)
    const entry = takeParentPreview(href)
    assert.deepEqual(entry, { href, anchor })
    assert.equal(takeParentPreview(href), undefined)
    assert.match(studentReportHref(mode, 23, { academic_year_id: 9 }, 'teacher', entry.anchor), /exam_name=event%3A7/)
    assert.match(studentProfileHref(mode, 23, { academic_year_id: 9 }, entry.anchor.sourceExamKey), /exam_key=event%3A7/)
    stageParentPreview(href, anchor)
    assert.equal(takeParentPreview(studentReportHref(mode, 24, { academic_year_id: 9 })), undefined)
    assert.equal(takeParentPreview(href), undefined)
  }
})

test('B5 切换学期清除历史考试范围，重选同一学期保留来源', () => {
  for (const [current, next, explicit] of [
    [undefined, 2, false], [1, 2, true], [1, undefined, true], [1, 1, true],
    [undefined, undefined, false],
  ]) {
    const search = new URLSearchParams('academic_year_id=9&exam_key=event%3A7&ws=teaching')
    if (explicit) search.set('term_id', String(current))
    assert.equal(updateProfileTermQuery(search, current, next), explicit || current !== next)
    assert.equal(search.get('exam_key'), current === next ? 'event:7' : null)
    assert.equal(search.has('term_id'), false)
    assert.equal(search.get('academic_year_id'), '9')
    assert.equal(search.get('ws'), 'teaching')
  }
})

test('B5 教学档案跨学年深链选择或清除学期时使用当前学年和班级范围', () => {
  const saved = { academic_year_id: 1, term_id: 2, teaching_class_id: 4 }
  const search = new URLSearchParams('academic_year_id=9')
  const current = profileScope('teaching', saved, search)
  const selected = teachingProfileTermFilter(current, 7)
  assert.deepEqual(selected, { academic_year_id: 9, teaching_class_id: 'all', term_id: 7 })
  assert.equal(profileScope('teaching', { academic_year_id: selected.academic_year_id, term_id: selected.term_id }, search).term_id, 7)
  assert.deepEqual(teachingProfileTermFilter({ ...current, teaching_class_id: 5 }, undefined), {
    academic_year_id: 9, teaching_class_id: 5, term_id: undefined,
  })
})

test('B5 来源考次与教师报告考次可以分别往返', () => {
  const scope = { academic_year_id: 9, class_id: 3 }
  const anchor = { examName: null, sourceExamKey: 'legacy:合成测验|2026-12-01' }
  const report = new URL(studentReportHref('homeroom', 23, scope, 'teacher', anchor), 'https://example.test')
  assert.equal(report.searchParams.has('exam_name'), false, '学生没有该场成绩时，教师报告可以使用默认考次')
  assert.deepEqual(readStudentReportAnchor(report.searchParams), anchor)
})

test('B5 教学档案从显式深链切换其他班或全部，档案和报告跟随新范围', () => {
  assert.equal(isTeachingStudentProfilePath('/student/23'), true)
  assert.equal(isTeachingStudentProfilePath('/student/23/report'), false)
  assert.equal(isTeachingStudentProfilePath('/homeroom/students/23'), false)
  const search = new URLSearchParams('academic_year_id=9&term_id=7&teaching_class_id=4&exam_key=event%3A12&ws=teaching')
  const saved = { academic_year_id: 1, term_id: 2, teaching_class_id: 5 }
  assert.equal(profileScope('teaching', saved, search).teaching_class_id, 4)
  setTeachingProfileClass(search, 8)
  const scope = profileScope('teaching', saved, search)
  assert.deepEqual(scope, { academic_year_id: 9, term_id: 7, teaching_class_id: 8 })
  assert.equal(search.get('ws'), 'teaching')
  assert.equal(search.get('exam_key'), null)
  assert.equal(studentReportHref('teaching', 23, scope),
    '/student/23/report?academic_year_id=9&term_id=7&teaching_class_id=8&ws=teaching')
  setTeachingProfileClass(search, 'all')
  assert.equal(search.has('teaching_class_id'), false)
  const union = profileScope('teaching', { academic_year_id: 9, term_id: 7 }, search)
  assert.equal(union.teaching_class_id, undefined)
  assert.equal(studentReportHref('teaching', 23, union), '/student/23/report?academic_year_id=9&term_id=7&ws=teaching')
})

test('B5 家长预览、教师报告与单人关注依据分别请求各自端点并禁止缓存', async () => {
  const originalFetch = globalThis.fetch
  const calls = []
  const signal = new AbortController().signal
  globalThis.fetch = async (url, { cache, signal }) => {
    calls.push({ url, cache, signal })
    return { ok: true, json: async () => ({}) }
  }
  try {
    const scope = { academic_year_id: 3, term_id: 2, teaching_class_id: 1 }
    await fetchParentStudentReport('teaching', 12, scope, signal)
    await fetchTeacherStudentReport('teaching', 12, scope, 'event:2', signal)
    await fetchStudentProfileAttention('teaching', 12, scope, signal, 'event:2')
    assert.deepEqual(calls.map(({ url }) => url), [
      '/api/v1/teaching/diagnosis/parent-report?academic_year_id=3&term_id=2&teaching_class_id=1&person_id=12',
      '/api/v1/teaching/diagnosis/report?academic_year_id=3&term_id=2&teaching_class_id=1&person_id=12&exam_name=event%3A2',
      '/api/v1/teaching/diagnosis/profile-attention?academic_year_id=3&term_id=2&teaching_class_id=1&person_id=12&exam_key=event%3A2',
    ])
    for (const call of calls) {
      assert.equal(call.cache, 'no-store')
      assert.equal(call.signal, signal)
    }
  } finally {
    globalThis.fetch = originalFetch
  }
})

test('B5 投屏只有分数表而无教师详情，两个档案保留 B1 考试选择', () => {
  const overview = read('components/students/StudentProfileOverview.tsx')
  const presentation = overview.slice(overview.indexOf('export function ProfilePresentation'))
  assert.match(presentation, /showModal\(\)/)
  assert.match(presentation, /onCancel=\{\(event\) => event\.preventDefault\(\)/)
  assert.match(presentation, /exam\.subjects\[subject\]\?\.score/)
  assert.doesNotMatch(presentation, /exam\.(exam_label|exam_name|exam_date)|rank|percentile|ProfileAttention|StudentNotes/)
  for (const page of ['app/student/[id]/page.tsx', 'components/students/HomeroomProfileView.tsx']) {
    const src = read(page)
    assert.match(src, /if \(presenting\) \{\s*return <ProfilePresentation/)
    assert.match(src, /<MultiExamComparisonView/)
    assert.match(src, /<ProfileAttention/)
    assert.match(src, /<ProfileSection section="记录"/)
  }
})
