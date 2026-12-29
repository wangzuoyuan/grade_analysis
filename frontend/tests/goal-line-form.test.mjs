import assert from 'node:assert/strict'
import test from 'node:test'
import { readFileSync } from 'node:fs'
import ts from 'typescript'

function load(name) {
  const src = readFileSync(new URL('../src/lib/' + name + '.ts', import.meta.url), 'utf8')
  const { outputText } = ts.transpileModule(src, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  })
  const exports = {}
  new Function('exports', 'require', outputText)(exports, id => load(id))
  return exports
}
const { goalMetricFields, thresholdError } = load('goal-line-form')
const old = { metric: 'grade_score', line_value: '61', band_width: '3', grade: '2', subject: '物理', source_note: '备注' }

test('编辑旧的语数英或高一等级分目标时清空两项数值，修改备注不能绕过校验', () => {
  for (const [form, teaching] of [
    [{ ...old, subject: '语文' }], [{ ...old, subject: '数学' }],
    [{ ...old, subject: '' }, '英语'], [{ ...old, grade: '1' }],
  ]) {
    assert.ok(thresholdError(form, teaching))
    const draft = goalMetricFields(form, teaching)
    assert.equal(draft.metric, 'percent_rank')
    assert.equal(draft.line_value, '')
    assert.equal(draft.band_width, '')
    assert.equal(form.line_value, '61')
    assert.ok(thresholdError({ ...draft, source_note: '新备注' }, teaching))
    for (const line_value of ['0', '20', '100']) {
      assert.equal(thresholdError({ ...draft, line_value }, teaching), null)
    }
    for (const line_value of [' ', '-1', '101']) {
      assert.ok(thresholdError({ ...draft, line_value }, teaching))
    }
  }
})

test('有效目标保留线值与带宽，手动变更单位清空两项', () => {
  assert.deepEqual(goalMetricFields(old), old)
  const pct = { ...old, metric: 'percent_rank', subject: '英语' }
  assert.deepEqual(goalMetricFields(pct), pct)
  assert.deepEqual(goalMetricFields(old, null, 'raw_score'),
    { ...old, metric: 'raw_score', line_value: '', band_width: '' })
})

test('主三门总分和未识别科目不允许等级分，六选科按年级和教学范围判断', () => {
  for (const subject of ['', '  ', '主三门', '其他']) {
    const form = { ...old, subject, grade: '' }
    assert.ok(thresholdError(form))
    assert.deepEqual(goalMetricFields(form), { ...form, metric: 'percent_rank', line_value: '', band_width: '' })
    assert.equal(thresholdError({ ...form, metric: 'raw_score' }), null)
    assert.equal(thresholdError({ ...form, metric: 'percent_rank' }), null)
  }
  for (const subject of ['物理', '化学', '生物', '政治', '历史', '地理']) {
    assert.equal(thresholdError({ ...old, subject }), null)
    assert.equal(thresholdError({ ...old, subject: '' }, subject), null)
    assert.ok(thresholdError({ ...old, subject, grade: '1' }))
  }
})
