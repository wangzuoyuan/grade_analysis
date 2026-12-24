import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'

const card = readFileSync(new URL('../src/app/homeroom/action-summary.tsx', import.meta.url), 'utf8')
const indexPage = readFileSync(new URL('../src/app/homeroom/students/[id]/page.tsx', import.meta.url), 'utf8')

test('B5 行动卡姓名与查看档案链接都使用学生档案入口', () => {
  assert.match(card, /查看档案/)
  const hrefs = card.match(/href=\{`\/homeroom\/students\/\$\{encodeURIComponent\(String\(item\.person_id\)\)\}`\}/g) ?? []
  assert.equal(hrefs.length, 2)
})

test('B5 班主任学生档案深链保留学生及作用域，目标路由有效', () => {
  assert.match(indexPage, /URLSearchParams\(\{ person_id: params\.id \}\)/)
  assert.match(indexPage, /'academic_year_id', 'class_id', 'term_id', 'exam_key'/)
  assert.match(indexPage, /redirect\(`\/homeroom\/profile\?\$\{query\.toString\(\)\}`\)/)
  assert.match(readFileSync(new URL('../src/app/homeroom/profile/page.tsx', import.meta.url), 'utf8'), /<HomeroomProfileView/)
})
