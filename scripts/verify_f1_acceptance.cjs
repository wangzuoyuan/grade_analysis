// F1 (#27) 跨模块浏览器端到端验收与脱敏截图脚本（100% 合成数据）。
// 仅访问本地独立端口 backend=8127 / frontend=3127。
// 使用 PLAYWRIGHT_MODULE 指定已安装 Playwright 路径，不新增仓库依赖。
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");
const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");

const FRONTEND = process.env.F1_FRONTEND_URL || "http://127.0.0.1:3127";
const BACKEND = process.env.F1_BACKEND_URL || "http://127.0.0.1:8127";
const OUT_DIR = path.resolve(__dirname, "../docs/pr-assets/issue-27");

async function waitForPageReady(page, timeout = 30000) {
  await page.waitForLoadState("networkidle", { timeout }).catch(() => {});
  await page.waitForTimeout(800);
}

(async () => {
  fs.mkdirSync(OUT_DIR, { recursive: true });
  const browser = await chromium.launch({ channel: "chrome", headless: true });
  const context = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    deviceScaleFactor: 1,
  });
  await context.addInitScript(() => {
    localStorage.setItem(
      "workspace-scope:homeroom",
      JSON.stringify({ academic_year_id: 2, class_id: 1 })
    );
    localStorage.setItem(
      "workspace-scope:teaching",
      JSON.stringify({ academic_year_id: 2, teaching_class_id: 1, subject: "物理" })
    );
  });

  const page = await context.newPage();
  const errors = [];
  const assetWarnings = [];

  page.on("pageerror", (err) => errors.push(`pageerror: ${err.message}`));
  page.on("console", (msg) => {
    if (msg.type() !== "error") return;
    const text = msg.text();
    const loc = msg.location()?.url || "";
    if (loc.endsWith("/favicon.ico") && text.includes("404")) {
      assetWarnings.push(`favicon 404: ${loc}`);
      return;
    }
    errors.push(`console.error: ${text} (${loc})`);
  });
  page.on("response", (res) => {
    if (res.url().includes("/api/") && res.status() >= 400) {
      errors.push(`api ${res.status()}: ${res.url()}`);
    }
  });

  const checks = [];

  // 1) 班主任成绩分析（多场矩阵/雷达/可选目标线）
  await page.goto(`${FRONTEND}/homeroom/scores`, { waitUntil: "domcontentloaded", timeout: 60000 });
  await waitForPageReady(page);
  await page.screenshot({ path: path.join(OUT_DIR, "01-homeroom-scores-matrix-goal.png"), fullPage: false });
  checks.push("homeroom-scores");

  // 2) 班主任关注回看 / 复查 / 预警反馈
  await page.goto(`${FRONTEND}/homeroom/research`, { waitUntil: "domcontentloaded", timeout: 60000 });
  await waitForPageReady(page);
  // 键盘导航验证（如存在 tablist）
  const firstTab = page.locator('[role="tab"]').first();
  if ((await firstTab.count()) > 0) {
    await firstTab.focus();
    await page.keyboard.press("ArrowRight");
    await page.waitForTimeout(300);
    await page.keyboard.press("Home");
    await page.waitForTimeout(300);
    checks.push("keyboard-tablist");
  }
  await page.screenshot({ path: path.join(OUT_DIR, "02-homeroom-attention-review-feedback.png"), fullPage: false });
  checks.push("homeroom-research");

  // 3) 学生档案（桌面态）+ 家长报告（打印态 @media print）
  await page.goto(`${FRONTEND}/homeroom/profile?person_id=1`, { waitUntil: "domcontentloaded", timeout: 60000 });
  await waitForPageReady(page);
  await page.screenshot({ path: path.join(OUT_DIR, "03-student-profile-desktop.png"), fullPage: false });
  checks.push("student-profile-desktop");

  await page.goto(`${FRONTEND}/homeroom/students/1/report`, { waitUntil: "domcontentloaded", timeout: 60000 });
  await waitForPageReady(page);
  await page.emulateMedia({ media: "print" });
  await page.waitForTimeout(500);
  await page.screenshot({ path: path.join(OUT_DIR, "03b-student-report-print-preview.png"), fullPage: false });
  await page.emulateMedia({ media: "screen" });
  checks.push("student-report-print");

  // 4) 教学成绩分析（无 AI 模型：分段 + 小题分析 + 知识点追踪）
  await page.goto(`${FRONTEND}/teaching/scores`, { waitUntil: "domcontentloaded", timeout: 60000 });
  await waitForPageReady(page);
  await page.screenshot({ path: path.join(OUT_DIR, "04-teaching-item-analysis-no-ai.png"), fullPage: false });
  checks.push("teaching-scores-no-ai");

  const kpBtn = page.getByRole("button", { name: "知识点追踪" });
  if ((await kpBtn.count()) > 0) {
    await kpBtn.click();
    await waitForPageReady(page);
    await page.screenshot({ path: path.join(OUT_DIR, "04b-teaching-kp-tracking.png"), fullPage: false });
    checks.push("teaching-kp-tracking");
  }

  // 5) 教学双通道解析页（无 AI 配置下仍展示外部 AI 通道提示词与校验入口）
  await page.goto(`${FRONTEND}/teaching/paper-parse`, { waitUntil: "domcontentloaded", timeout: 60000 });
  await waitForPageReady(page);
  await page.screenshot({ path: path.join(OUT_DIR, "05-teaching-paper-parse-dual-channel.png"), fullPage: false });
  checks.push("teaching-paper-parse");

  // 6) 教学作业页（内容录入 + 冻结订正批次）
  await page.goto(`${FRONTEND}/teaching/homework`, { waitUntil: "domcontentloaded", timeout: 60000 });
  await waitForPageReady(page);
  await page.screenshot({ path: path.join(OUT_DIR, "06-teaching-homework-and-correction.png"), fullPage: false });
  checks.push("teaching-homework");

  // 7) 窄屏 390×844 横向溢出检查
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(`${FRONTEND}/homeroom/scores`, { waitUntil: "domcontentloaded", timeout: 60000 });
  await waitForPageReady(page);
  const mobileMetrics = await page.evaluate(() => ({
    innerWidth: window.innerWidth,
    scrollWidth: document.documentElement.scrollWidth,
  }));
  await page.screenshot({ path: path.join(OUT_DIR, "07-mobile-narrow-390px.png"), fullPage: false });
  checks.push("mobile-390px");

  // 核对后端无 AI 配置状态
  const health = await (await fetch(`${BACKEND}/api/health`)).json();

  await browser.close();

  const report = {
    checks,
    mobileMetrics,
    mobileOverflow: mobileMetrics.scrollWidth > mobileMetrics.innerWidth,
    health,
    errors,
    assetWarnings,
  };
  console.log(JSON.stringify(report, null, 2));
  assert.deepEqual(errors, [], `存在运行/API错误: ${errors.join("; ")}`);
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
