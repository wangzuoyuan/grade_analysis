// F1 (#27) 跨模块浏览器端到端验收与脱敏截图脚本（100% 合成数据）。
// 仅访问本地独立端口 backend=8127 / frontend=3127。
// 使用 PLAYWRIGHT_MODULE 指定已安装 Playwright 路径，不新增仓库依赖。
// 所有关键页面均断言真实合成数据、核心交互结果、后端健康与零 AI 模型前提；
// 任一必测入口缺失、打印正文为空或 390px 窄屏发生横向溢出均以非零码退出。
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");
const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");

const FRONTEND = process.env.F1_FRONTEND_URL || "http://127.0.0.1:3127";
const BACKEND = process.env.F1_BACKEND_URL || "http://127.0.0.1:8127";
const OUT_DIR = process.env.F1_SCREENSHOT_DIR || path.resolve(__dirname, "../docs/pr-assets/issue-27");

async function waitForPageReady(page, timeout = 30000) {
  await page.waitForLoadState("networkidle", { timeout }).catch(() => {});
  await page.waitForTimeout(500);
}

async function assertTextsVisible(page, texts, label, timeout = 20000) {
  for (const text of texts) {
    await page.getByText(text, { exact: false }).first().waitFor({ state: "visible", timeout }).catch((err) => {
      throw new Error(`[${label}] 缺少预期可见业务内容 "${text}": ${err.message}`);
    });
  }
}

(async () => {
  // 0) 后端健康与零 AI 模型前提检查（必须显式校验 JSON 字段，拒绝 HTTP 200 + failed 替身）
  const healthRes = await fetch(`${BACKEND}/api/health`);
  assert.equal(healthRes.status, 200, `/api/health HTTP ${healthRes.status}`);
  const health = await healthRes.json();
  assert.equal(health.ok, true, `后端健康检查未通过: ${JSON.stringify(health)}`);
  assert.notEqual(health.status, "failed", `后端健康检查返回 failed: ${JSON.stringify(health)}`);

  const aiRes = await fetch(`${BACKEND}/api/v1/ai-models`);
  assert.equal(aiRes.status, 200, `/api/v1/ai-models HTTP ${aiRes.status}`);
  const aiOverview = await aiRes.json();
  assert.ok(Array.isArray(aiOverview.connections), `AI 模型列表格式无效: ${JSON.stringify(aiOverview)}`);
  assert.equal(aiOverview.connections.length, 0, `零 AI 模型前提被破坏: connections=${aiOverview.connections.length}`);

  fs.mkdirSync(OUT_DIR, { recursive: true });
  const browser = await chromium.launch({ channel: "chrome", headless: true });
  let context;
  let report;
  try {
  context = await browser.newContext({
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

  // 1) 班主任成绩分析（真实合成学生、缺考显示、残留指标屏蔽）
  await page.goto(`${FRONTEND}/homeroom/scores`, { waitUntil: "domcontentloaded", timeout: 60000 });
  await waitForPageReady(page);
  await assertTextsVisible(
    page,
    ["演示教师（F1合成验收）", "学生成绩明细表", "演示甲", "演示乙", "演示丙", "已屏蔽残留指标"],
    "homeroom-scores"
  );
  await page.screenshot({ path: path.join(OUT_DIR, "01-homeroom-scores-matrix-goal.png"), fullPage: false });
  checks.push("homeroom-scores");

  // 2) 班主任关注回看 / 键盘 tablist / 真实操作结果
  await page.goto(`${FRONTEND}/homeroom/research`, { waitUntil: "domcontentloaded", timeout: 60000 });
  await waitForPageReady(page);
  await assertTextsVisible(page, ["关注学生回看", "问题学生回看", "已建档跟进复查"], "homeroom-research");
  const tabs = page.locator('[role="tab"]');
  const tabCount = await tabs.count();
  assert.ok(tabCount >= 4, `关注回看必测 tablist 数量不足: ${tabCount}`);
  await tabs.first().focus();
  await page.keyboard.press("ArrowRight");
  const secondTab = tabs.nth(1);
  assert.equal(await secondTab.getAttribute("aria-selected"), "true", "ArrowRight 未切至第二个页签");
  await assertTextsVisible(page, ["演示甲", "期中前物理与数学下滑"], "homeroom-research-followup");
  checks.push("keyboard-tablist");
  await page.keyboard.press("Home");
  assert.equal(await tabs.first().getAttribute("aria-selected"), "true", "Home 未切回第一个页签");
  const reviewBtn = page.getByRole("button", { name: "查看前后变化", exact: true });
  await reviewBtn.waitFor({ state: "visible", timeout: 15000 });
  await reviewBtn.click();
  await waitForPageReady(page);
  await assertTextsVisible(page, ["演示甲"], "homeroom-research-outcome");
  await page.screenshot({ path: path.join(OUT_DIR, "02-homeroom-attention-review-feedback.png"), fullPage: false });
  checks.push("homeroom-research");

  // 3) 学生档案桌面态 + 实际交互验收「投屏」隐私模式
  await page.goto(`${FRONTEND}/homeroom/profile?person_id=1`, { waitUntil: "domcontentloaded", timeout: 60000 });
  await waitForPageReady(page);
  await assertTextsVisible(
    page,
    ["演示甲", "2025H6-01", "最近三场表现", "1 条未关闭跟进"],
    "student-profile-desktop"
  );
  await page.screenshot({ path: path.join(OUT_DIR, "03-student-profile-desktop.png"), fullPage: false });
  checks.push("student-profile-desktop");

  const projBtn = page.getByRole("button", { name: "投屏", exact: true });
  await projBtn.waitFor({ state: "visible", timeout: 15000 });
  await projBtn.click();
  await assertTextsVisible(page, ["学生档案 · 投屏"], "student-profile-projection");
  await page.getByRole("region", { name: "投屏成绩表" }).waitFor({ state: "visible", timeout: 15000 });
  const projBodyText = await page.locator("body").innerText();
  assert.ok(
    !projBodyText.includes("虚拟私密谈话：用于验收投屏脱敏与教学域隔离"),
    "投屏隐私模式泄露了班主任私密谈话内容"
  );
  await page.screenshot({ path: path.join(OUT_DIR, "03c-student-profile-projection.png"), fullPage: false });
  const exitProjBtn = page.getByRole("button", { name: "退出投屏", exact: true });
  await exitProjBtn.click();
  await assertTextsVisible(page, ["最近三场表现"], "student-profile-exit-projection");
  checks.push("student-profile-projection");

  // 3b) 家长预览打印模式（@media print），断言打印正文非空且不含私密谈话
  await page.goto(`${FRONTEND}/homeroom/students/1/report`, { waitUntil: "domcontentloaded", timeout: 60000 });
  await waitForPageReady(page);
  await assertTextsVisible(page, ["学习情况 · 家长预览", "演示甲", "2025-11-20"], "student-report-screen");
  await page.emulateMedia({ media: "print" });
  await page.waitForTimeout(400);
  const printCheck = await page.evaluate(() => {
    const text = (document.body.innerText || "").trim();
    const aside = document.querySelector("aside");
    const header = document.querySelector("header");
    const asideHidden = !aside || window.getComputedStyle(aside).display === "none";
    const headerHidden = !header || window.getComputedStyle(header).display === "none";
    return { textLen: text.length, text, asideHidden, headerHidden };
  });
  assert.ok(printCheck.textLen > 50, `打印预览正文为空或过短: len=${printCheck.textLen}`);
  assert.ok(printCheck.text.includes("学习情况 · 家长预览"), "打印预览缺少标题");
  assert.ok(printCheck.text.includes("演示甲"), "打印预览缺少合成学生姓名");
  assert.ok(!printCheck.text.includes("虚拟私密谈话"), "家长预览打印态泄露了私密谈话");
  assert.ok(printCheck.asideHidden && printCheck.headerHidden, "打印态未隐藏侧栏或顶栏");
  await page.screenshot({ path: path.join(OUT_DIR, "03b-student-report-print-preview.png"), fullPage: false });
  await page.emulateMedia({ media: "screen" });
  checks.push("student-report-print");

  // 4) 教学成绩分析（零 AI 模型）+ 必测知识点追踪矩阵
  await page.goto(`${FRONTEND}/teaching/scores`, { waitUntil: "domcontentloaded", timeout: 60000 });
  await waitForPageReady(page);
  await assertTextsVisible(page, ["高二物理6班（合成）", "已屏蔽残留指标"], "teaching-scores-no-ai");
  await page.getByRole("button", { name: "小题分析" }).waitFor({ state: "visible", timeout: 15000 });
  await page.screenshot({ path: path.join(OUT_DIR, "04-teaching-item-analysis-no-ai.png"), fullPage: false });
  checks.push("teaching-scores-no-ai");

  const kpBtn = page.getByRole("button", { name: "知识点追踪" });
  await kpBtn.waitFor({ state: "visible", timeout: 15000 });
  await kpBtn.click();
  await waitForPageReady(page);
  await assertTextsVisible(
    page,
    ["跨考试知识点追踪", "牛顿运动定律", "动能定理", "电磁感应（待考查）", "未考查", "60.0%", "70.0%"],
    "teaching-kp-tracking"
  );
  await page.screenshot({ path: path.join(OUT_DIR, "04b-teaching-kp-tracking.png"), fullPage: false });
  checks.push("teaching-kp-tracking");

  // 5) 教学双通道解析页（无 AI 配置下仍展示外部 AI 通道提示词与校验入口）
  await page.goto(`${FRONTEND}/teaching/paper-parse`, { waitUntil: "domcontentloaded", timeout: 60000 });
  await waitForPageReady(page);
  await assertTextsVisible(
    page,
    ["外部 AI 解析（免密钥）", "系统内解析（应用内读图模型）", "第一步 · 生成本场提示词"],
    "teaching-paper-parse"
  );
  await page.screenshot({ path: path.join(OUT_DIR, "05-teaching-paper-parse-dual-channel.png"), fullPage: false });
  checks.push("teaching-paper-parse");

  // 6) 教学作业页（冻结订正批次 + C1 内容批次 + 旧版 homework_type 批次共存）
  await page.goto(`${FRONTEND}/teaching/homework`, { waitUntil: "domcontentloaded", timeout: 60000 });
  await waitForPageReady(page);
  await assertTextsVisible(
    page,
    ["期中物理错题个人订正（冻结题单）", "牛顿运动定律练习册第18-20页", "旧版校本作业（兼容样本）"],
    "teaching-homework"
  );
  await page.screenshot({ path: path.join(OUT_DIR, "06-teaching-homework-and-correction.png"), fullPage: false });
  checks.push("teaching-homework");

  // 7) 窄屏 390×844 横向溢出检查（严格断言 scrollWidth <= innerWidth）
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(`${FRONTEND}/homeroom/scores`, { waitUntil: "domcontentloaded", timeout: 60000 });
  await waitForPageReady(page);
  await assertTextsVisible(page, ["学生成绩明细表", "演示甲"], "mobile-390px");
  const mobileMetrics = await page.evaluate(() => ({
    innerWidth: window.innerWidth,
    scrollWidth: document.documentElement.scrollWidth,
  }));
  await page.screenshot({ path: path.join(OUT_DIR, "07-mobile-narrow-390px.png"), fullPage: false });
  assert.ok(
    mobileMetrics.scrollWidth <= mobileMetrics.innerWidth,
    `390px 窄屏存在横向溢出: scrollWidth=${mobileMetrics.scrollWidth} > innerWidth=${mobileMetrics.innerWidth}`
  );
  checks.push("mobile-390px");

  report = {
    checks,
    mobileMetrics,
    mobileOverflow: false,
    health,
    aiConnectionCount: aiOverview.connections.length,
    errors,
    assetWarnings,
  };
  } finally {
    await browser.close();
  }
  console.log(JSON.stringify(report, null, 2));
  assert.deepEqual(report.errors, [], `存在运行/API错误: ${report.errors.join("; ")}`);
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
