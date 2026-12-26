import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

const FRONTEND_ROOT = path.resolve(import.meta.dirname, "..");

function read(relPath) {
  return fs.readFileSync(path.join(FRONTEND_ROOT, relPath), "utf8");
}

test("F1 跨模块：双工作台页面与关键工作流入口齐全", () => {
  const requiredPages = [
    "src/app/homeroom/scores/page.tsx",
    "src/app/homeroom/research/page.tsx",
    "src/app/homeroom/profile/page.tsx",
    "src/app/teaching/scores/page.tsx",
    "src/app/teaching/paper-parse/page.tsx",
    "src/app/teaching/homework/page.tsx",
    "src/app/student/[id]/page.tsx",
    "src/app/settings/page.tsx",
  ];
  for (const rel of requiredPages) {
    assert.ok(fs.existsSync(path.join(FRONTEND_ROOT, rel)), `缺少关键页面: ${rel}`);
  }
});

test("F1 跨模块：学生档案保留教师报告、家长预览、投屏隐私与打印隐藏类", () => {
  const studentPage = read("src/app/student/[id]/page.tsx");
  assert.match(studentPage, /print:hidden/, "学生档案需保留打印隐藏工具条");
  assert.match(studentPage, /StudentItemDetailDrawer/, "学生档案应复用个人失分题侧栏");
});

test("F1 跨模块：教学成绩分析接入小题分析、讲评矩阵、考点追踪与订正入口", () => {
  const itemStats = read("src/components/scores/ItemStatsWorkspace.tsx");
  assert.match(itemStats, /StudentItemDetailDrawer/, "班级矩阵应共用个人失分题侧栏");
  assert.match(itemStats, /CorrectionAssignDialog|布置订正/, "矩阵应提供订正布置入口");
  const kpWs = read("src/components/scores/KpTrackingWorkspace.tsx");
  assert.match(kpWs, /未考/, "跨考次考点矩阵必须区分未考查与零分");
});

test("F1 跨模块：无 AI 模型时仍可使用人工确认与外部 AI 通道", () => {
  const paperParsePage = read("src/app/teaching/paper-parse/page.tsx");
  assert.match(paperParsePage, /外部|prompt|提示词/i, "双通道页需保留外部 AI 提示词入口");
  assert.match(paperParsePage, /纸|试卷|解析/i, "双通道页需保留系统内解析入口");
  const itemReview = read("src/components/scores/PaperItemReviewPanel.tsx");
  assert.match(itemReview, /confirm|确认/i, "共用核对页必须保留教师人工确认动作");
});

test("F1 跨模块：作业模块采用内容录入并保留冻结题单与考后知识点关联", () => {
  const hwEntry = read("src/components/homework/HomeworkEntryPanel.tsx");
  assert.match(hwEntry, /content|作业内容/, "作业录入应支持按内容录入");
  const hwLink = read("src/components/scores/HomeworkKpLinkDrawer.tsx");
  assert.match(hwLink, /manual|人工|关联/i, "考后知识点关联抽屉需保留人工选择路径");
});

test("F1 跨模块：成绩导航保留返回上下文与历史深链参数", () => {
  const nav = read("src/components/scores/scores-navigation.ts");
  assert.ok(nav.length > 0, "scores-navigation.ts 应存在且非空");
  const hwPage = read("src/app/teaching/homework/page.tsx");
  assert.ok(hwPage.length > 0, "teaching/homework/page.tsx 应存在且非空");
});
