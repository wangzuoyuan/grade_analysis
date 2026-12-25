/**
 * E2 (#25) 前端契约与交互源码回归测试：
 * - CorrectionAssignDialog：三模式（个人失分题/指定题/全卷）、无种类/专题、先预览后确认、取消清理 token、防重复点击；
 * - CorrectionStudentSheet：提交状态与逐题改对状态分离展示、显示冻结分值/来源版本/历史移出区；
 * - CorrectionSyncDialog：差异核对需教师明确确认更新、保留已交与历史说明；
 * - 入口接线：ItemStatsWorkspace（矩阵工具栏 + 抽屉底部）、student/[id]/page.tsx、
 *   HomeworkEntryPanel（关联试卷 + 无明细普通订正）、AssignmentTable（点姓名开题单 + 重新核分差异按钮）。
 */
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'

const read = (rel) => readFileSync(new URL(rel, import.meta.url), 'utf8')

const ASSIGN_SRC = read('../src/components/homework/CorrectionAssignDialog.tsx')
const SHEET_SRC = read('../src/components/homework/CorrectionStudentSheet.tsx')
const SYNC_SRC = read('../src/components/homework/CorrectionSyncDialog.tsx')
const ENTRY_CARD_SRC = read('../src/components/homework/HomeworkCorrectionEntryCard.tsx')
const ENTRY_PANEL_SRC = read('../src/components/homework/HomeworkEntryPanel.tsx')
const TABLE_SRC = read('../src/components/homework/AssignmentTable.tsx')
const MATRIX_SRC = read('../src/components/scores/ItemStatsWorkspace.tsx')
const PROFILE_SRC = read('../src/app/student/[id]/page.tsx')
const API_SRC = read('../src/lib/api-v1.ts')

test('API client exposes all E2 correction endpoints and source-paper fields', () => {
  for (const needle of [
    'export function homeworkCorrectionPapers(',
    'export function homeworkCorrectionPreview(',
    'export function homeworkCorrectionCancelPreview(',
    'export function homeworkCorrectionConfirm(',
    'export function homeworkStudentCorrectionItems(',
    'export function homeworkPatchStudentCorrectionItems(',
    'export function homeworkCorrectionSyncPreview(',
    'export function homeworkCorrectionSyncConfirm(',
    'source_paper_version_id?: number | null',
    'paper_regraded?: boolean',
    'correction_item_count?: number | null',
  ]) {
    assert.ok(API_SRC.includes(needle), `api-v1.ts missing: ${needle}`)
  }
})

test('CorrectionAssignDialog enforces preview-before-confirm, cancel cleanup, and no homework_type/topic', () => {
  assert.ok(ASSIGN_SRC.includes('personal_loss'))
  assert.ok(ASSIGN_SRC.includes('selected_units'))
  assert.ok(ASSIGN_SRC.includes('full_paper'))
  assert.ok(ASSIGN_SRC.includes('homeworkCorrectionCancelPreview'))
  assert.ok(ASSIGN_SRC.includes('confirmingRef.current'))
  assert.ok(ASSIGN_SRC.includes('expected_revision_counter'))
  assert.ok(ASSIGN_SRC.includes('homeworkCorrectionPapers'), 'should fallback-fetch units when opened from profile')
  assert.ok(!ASSIGN_SRC.includes('homework_type'), 'must not collect homework_type')
  assert.ok(ASSIGN_SRC.includes('exclude_reason'))
})

test('CorrectionStudentSheet separates submission status from per-item mastery and shows history', () => {
  assert.ok(SHEET_SRC.includes('data-testid="sheet-submission-status"'))
  assert.ok(SHEET_SRC.includes('待改对'))
  assert.ok(SHEET_SRC.includes('已改对'))
  assert.ok(SHEET_SRC.includes('仍错'))
  assert.ok(SHEET_SRC.includes('homeworkPatchStudentCorrectionItems'))
  assert.ok(SHEET_SRC.includes('removed_items'))
  assert.ok(SHEET_SRC.includes('revision_history'))
})

test('CorrectionSyncDialog requires explicit teacher confirmation and explains preservation', () => {
  assert.ok(SYNC_SRC.includes('homeworkCorrectionSyncPreview'))
  assert.ok(SYNC_SRC.includes('homeworkCorrectionSyncConfirm'))
  assert.ok(SYNC_SRC.includes('data-testid="correction-sync-confirm-btn"'))
  assert.ok(SYNC_SRC.includes('will_preserve_submitted'))
  assert.ok(SYNC_SRC.includes('保留'))
})

test('All entry points are wired: Matrix, Student Drawer, Student Profile, HomeworkEntryPanel, AssignmentTable', () => {
  assert.ok(MATRIX_SRC.includes('data-testid="matrix-assign-correction-btn"'))
  assert.ok(MATRIX_SRC.includes('data-testid="drawer-assign-correction-btn"'))
  assert.ok(MATRIX_SRC.includes('<CorrectionAssignDialog'))

  assert.ok(PROFILE_SRC.includes('data-testid="profile-assign-correction-btn"'))
  assert.ok(PROFILE_SRC.includes('<CorrectionAssignDialog'))

  assert.ok(ENTRY_PANEL_SRC.includes('paper_correction'))
  assert.ok(ENTRY_PANEL_SRC.includes('manual_correction'))
  assert.ok(ENTRY_CARD_SRC.includes("source: 'correction'"))
  assert.ok(ENTRY_CARD_SRC.includes("correction_mode: 'manual'"))
  assert.ok(!ENTRY_CARD_SRC.includes('homework_type'))

  assert.ok(TABLE_SRC.includes('<CorrectionStudentSheet'))
  assert.ok(TABLE_SRC.includes('<CorrectionSyncDialog'))
  assert.ok(TABLE_SRC.includes('data-testid="correction-sync-btn"'))
  assert.ok(TABLE_SRC.includes('correction-student-btn-'))
})

test('PR #51 review fixes: sheet reset/guard, removed status label, correction_mode gate, group reconcile', () => {
  const SHARED_SRC = read('../src/components/homework/shared.ts')
  assert.ok(SHARED_SRC.includes("removed: '已移出名单'"))

  // 切换学生或关闭时立即清空 data/drafts，并按当前 target 守卫保存与渲染
  assert.ok(SHEET_SRC.includes('isCurrentTargetLoaded'))
  assert.ok(SHEET_SRC.includes('data.person_id === personId'))
  assert.ok(SHEET_SRC.includes('data.assignment_id === assignmentId'))
  assert.ok(SHEET_SRC.includes('removed_from_expected'))
  assert.ok(SHEET_SRC.includes('historical_submission_status'))

  // 普通练习即便挂接 source_paper_version_id 也不误标为试卷订正
  assert.ok(TABLE_SRC.includes("detail.correction_mode !== 'manual'"))
  assert.ok(TABLE_SRC.includes("item.correction_mode !== 'manual'"))

  // 同步弹窗提示题组口径自动对齐
  assert.ok(SYNC_SRC.includes('reconciled_units'))
  assert.ok(SYNC_SRC.includes('题组口径已自动对齐'))
})
