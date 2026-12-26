# F1 跨模块验收报告（Issue #27）

- **总计划**：`wangzuoyuan/grade_analysis#2`
- **本单**：`wangzuoyuan/grade_analysis#27`
- **基线提交**：`origin/main` @ `8813f54`（含全部 24 个前置子单 `#3`–`#26`，迁移链头 `0033`）
- **验收分支**：`feat/issue-27-cross-module-acceptance`
- **运行环境**：macOS（arm64）、Python `3.11.16`、Node.js `22`、Chromium Headless（Playwright）
- **数据原则**：100% 公开可复现合成数据与独立临时目录，零真实学生信息、零生产数据库、零真实 API Key

---

## 一、CI 自动化验证汇总

| 检查项 | 命令 | 结果 |
|---|---|---|
| 后端全量（含 F1 新增 8 项） | `EXAM_TRACKER_DIR=... EXAM_TRACKER_BACKUP_DIR=... .venv/bin/pytest tests/ -q -rs`（于 `backend/`） | **1568 passed, 9 skipped, 1 warning**（基线 `origin/main` 为 `1560 passed, 9 skipped`） |
| 后端 F1 专项 | `pytest tests/v1/test_f1_issue27_cross_module_acceptance.py tests/v1/test_f1_issue27_migration_recovery.py -v` | **8 passed** |
| 前端类型检查 | `npx tsc --noEmit`（于 `frontend/`） | **0 errors** |
| 前端 UI 契约测试（含 F1 新增 6 项） | `npm run test:ui`（于 `frontend/`） | **513 passed, 0 failed**（基线 `origin/main` 为 `507 passed`） |
| 前端生产构建 | `npm run build`（于 `frontend/`） | **31/31 static pages succeeded** |
| 部署器验证（Python） | `.venv/bin/python -m unittest discover -s deploy/tests -p 'test_*.py' -v` | **28/28 OK** |
| 部署器验证（Node） | `node --test deploy/tests/backend-gate.test.cjs` | **2/2 passed** |
| 浏览器端到端验收（Playwright） | `scripts/seed_f1_acceptance_demo.py` + `scripts/verify_f1_acceptance.cjs` | **11/11 checks passed, 0 console/API errors**（强制断言后端 `ok: true`、零 AI 连接、每页真实业务文本、键盘切换、投屏脱敏、打印非空及 `390px` 零溢出；1 条已知非阻塞 `/favicon.ico` 404） |

### 9 项后端 `SKIPPED` 原因记录
均为历史单库基线测试，在空/隔离合成库下按设计跳过，不构成缺陷：
1. `tests/test_api.py:65` — `no exams in local tracker database`
2. `tests/test_api.py:116` — `no plus-three subject scores in local tracker database`
3. `tests/test_api.py:127` — `local database does not contain regression student 9900615`
4. `tests/test_api.py:145` — `no grade1 five-total scores in local tracker database`
5. `tests/test_api.py:175` — `no total scores in local tracker database`
6. `tests/test_api.py:192` — `no exams in local tracker database`
7. `tests/test_chat_tools.py:26` — `该年级可比较的考试少于2次`
8. `tests/test_chat_tools.py:42` — `no students in local tracker database`
9. `tests/test_chat_tools.py:57` — `未找到学生`

---

## 二、跨模块端到端验收矩阵

### 1. 双工作台与五面口径一致性（`test_five_surface_consistency_and_isolation`）
- **同名异日与根事件**：同一学年两场同名「月考」（`2025-09-20`、`2025-10-20`）与「期中」（`2025-11-20`）通过 `WorkspaceExamEvent`（`event_id`）及独立哈希键完全区分，不混并。
- **跨班换科与碰撞隔离**：未关联教学班 `T8` 含与行政班 `H6` 完全同名同裸号的学生；非绑定行政班 `H9` 含高分学生。在 v1 API、报告、应用内对话工具及指定 `class_id=T6` 的单域 MCP 查询中均**无越界泄露**；未传 `class_id` 的域级单域 MCP 按数据域授权仍包含同域其他教学班（`T8`），详见下方「五面核对」。
- **缺考、零分与残留值屏蔽**：真实 `0.0` 分保留；缺考行故意写入残留 `grade_percentile=0.01`、`grade_score=99.0`，在 API（`score`/`percentiles`/`grade_scores` 均为 `None`、`statuses` 为 `absent`）及学生明细界面（明确显示「已屏蔽残留指标 2 条 / 1 条」）中均正确屏蔽。
- **改分重算**：修改 `ScoreFact` 后，API 即时返回最新分值。
- **旧版作业兼容**：旧版 `homework_type`-only 批次与 C1 `content` 批次在 API、MCP 与前端列表中共存展示，互不丢失。
- **五面核对（严格区分 MCP 数据域授权与应用班级权限）**：
  - **v1 REST API、CSV 导出与学生/诊断报告**：教学侧不出现班主任私密谈话、总分或语文；`event:<ev2_id>`（无回退）严格返回 `T6` 集合与 `林乙` 真实 `0.0` 分，`event:<ev3_id>` 保持 `林丙` 缺考 `None`。
  - **应用内只读对话工具**：教学域调用班主任专属 `get_exam_students` 被显式拒绝（`error="tool_not_in_scope"`）；改用教学域可用的 `get_scores_table` 查询 `event:<ev2_id>` 返回 `T6` 完整学生集合与真实 `0.0` 分，并排除 `T8` 碰撞学生。
  - **只读 MCP（`allowed_domains=("teaching",)`, `exclude_notes=True`）**：域级未传 `class_id` 的查询仅含 `teaching` 域物理记录（屏蔽 `homeroom` 域及 `语文`/`数学`），**但仍包含同域其他教学班（如 `T8` 碰撞学生）——单域 MCP 为数据域级授权，不替代网页端 `T6` 班级权限隔离**；显式传入 `class_id=T6` 后，仅返回 `T6` 学生并排除 `T8`。单域 MCP 同步拒绝自由 SQL 与档案工具。

### 2. 教师路径 1（`test_teacher_journey_1_comparison_attention_review_feedback`）
- 无目标线时正常展示自然变化；启用可选目标线（如 `percent_rank = 40.0`）后跨线分析激活。
- 行动首页摘要（`open_n=1, due_ready_n=1`）、关注队列（`林甲` 位于 `due_ready` 桶）与固定起点复查（`follow-ups`）读取同源数据，已建档跟进（基线学籍名次 `180` → 期中 `320`，`contrast.status=ready`）保留可见。
- 预警反馈与处置状态分离：对关注队列真实提醒提交 `helpful`（`version_no=1`）再改为 `duplicate`（`version_no=2`），`alert-effectiveness` 同步反映 `reviewed_n=1, duplicate_n=1`，且处置状态仍保持 `due_ready` 未被反馈改写；漏报抽查批次同日生成返回非空且一致的 `batch_id`（`reused=true`）。

### 3. 教师路径 2 · 零 AI 模型基线（`test_teacher_journey_2_zero_ai_full_pipeline`）
- 在 `ws_ai_model_connection` 与 `ws_ai_purpose_binding` 均为空（零模型、零密钥）的前提下，完整跑通：
  `.xlsx` 动态小题分导入 → D3 人工确认与整卷确认 → D6 本地讲评表与含 BOM CSV 导出（断言包含题项、考点、`50%`/`80%` 与未录排除说明）→ E1 个人失分题清单（全对无失分、部分/零分精确列出）→ E2 个人订正批次创建（同 token 幂等、仅应交有失分者、逐题改对状态与交作业状态分离、回查确认已持久化且不回写原成绩）→ D7 跨考次知识点矩阵（`电磁感应` 未考查 `tested_exam_count=0`、`latest_tested=None`、`pv:1` 单元格 `tested=false, status=not_tested, actual_score=None, score_rate=None`，不记 0 分）→ E3 考后按需人工关联考前窗口作业与知识点（考前窗口精确截止 `2025-09-19`）→ 陈旧 `base_revision=1` 返回 `409` 防覆盖 → 改分后 `correction-sync/preview` 严格断言 `has_changes=true`、`token` 非空、`林乙` 的 `removed_items` 含被改满分的 `item_001`（快照分 `0.0`、`corrected`），且确认前重读的冻结题单（版本、提交状态、每题快照与备注）完全不变。

### 4. 双 AI 通道同候选一致性（`test_dual_ai_channels_produce_identical_official_outputs`）
- 将**完全相同的 D1 v1 候选 JSON** 分别注入：
  - 外部 AI 通道（D4 `POST /api/v1/teaching/paper-channel/prompt` + `/preview`）
  - 系统内解析通道（D5 `sessions → materials → prepare → run`，替身 `_invoke_vision_provider` 返回相同候选结构）
- 验证：截断 JSON 被干净拦截并返回 `invalid_json`；两条通道返回项状态均为 `candidate`/`review`，**均不自动确认**；经 D3 确认至两份同分平行卷后，D6 `units` 统计与 E1 `loss_items`/`summary` **逐值完全一致**。

---

## 三、旧库迁移、幂等、一致性备份恢复与回退限制

由 `backend/tests/v1/test_f1_issue27_migration_recovery.py` 在独立临时子进程实测通过：

| 场景 | 迁移路径 | 升级前核心行数 | 升级后核心行数 | 完整性 / 外键检查 | 结果 |
|---|---|---|---|---|---|
| 代表性旧库升级 | `0022 → 0033` | `academic_year:1, administrative_class:1, teaching_class:1, ws_student_identity:2, score_fact:3, homework_assignment:1, homework_submission:1, ws_student_note:1` | **完全一致（100% 保留）** | `integrity_check=ok`, `foreign_key_check=[]` | 通过（旧 `homework_type='旧版校本作业'` 原样保留、`content=NULL`） |
| 重复升级幂等 | `0033 → upgrade head` + `ensure_app_schema()` | 同上 | **零新增、零异常** | `ok` / `[]` | 通过 |
| 活跃 WAL 一致性备份恢复 | `sqlite3.Connection.backup` → 全新目录 | 含升级后新写入 `ws_goal_line:1, ws_ai_model_connection:1, ws_knowledge_point:1, ws_homework_kp_link:1` | **100% 保留** | `ok` / `[]` | 通过 |
| 降级回退限制演练 | `0033 → downgrade 0022 → upgrade 0033` | 核心旧表同上 | 核心旧表保留；**`0023–0033` 新表在 `0022` 下被移除** | `ok` / `[]` | 通过（确认新数据回退需先留存升级后备份与增量清单） |
| 早期历史库连续升级 | `0003 → 0033` | `homework_assignment:1`（`早期作业种类`） | `homework_assignment:1`（`content=NULL`） | `ok` / `[]` | 通过 |
| 手册备份/恢复脚本实测 | `a b` (`0022`) 与 WAL 模式 `a%20b` (`0033`) 同级并存 + 活跃未 checkpoint WAL | 含字面 `%20` 路径、WAL 源库及配套 `raw/sample.txt` | 精确命中 `0033` 与 `a%20b` 资产；源库保留 `mode=ro` 捕获活跃 WAL 已提交页；独立快照使用 `mode=ro&immutable=1` 不产生 `-wal`/`-shm` 伴生文件；`manifest.json` 落盘并与源 SHA-256 一致；两段脚本 AST 零 `assert`；在 `python -O` / `PYTHONOPTIMIZE=1` 下完成全部正测及 8 项负测（未登记文件、资产/DB 篡改 1 字节、缺失文件、遗留 `db.sqlite-wal`、版本不匹配、外键违规、路径越界均报错退出） | `ok` / `[]` | 通过（`test_guide_backup_and_restore_scripts_handle_percent20_and_tamper`） |

---

## 四、多端、键盘、投屏隐私与打印验收

基于 `scripts/seed_f1_acceptance_demo.py`（零 AI 连接）与 `scripts/verify_f1_acceptance.cjs`（Playwright Chromium Headless）：

| 维度 | 验证方式 | 结果 |
|---|---|---|
| 桌面 `1440×900` | 全主流程页面截图与接口检查 | 通过（0 JS/API 错误） |
| 窄屏 `390×844` | `documentElement.scrollWidth <= window.innerWidth` | **通过**（`innerWidth: 390, scrollWidth: 390`） |
| 触控（真机手指手势） | 无头 Chromium 未覆盖真实触控手势 | **待真机人工验证**（本单仅验证 `390×844` 窄屏排版与零溢出） |
| 键盘导航 | `/homeroom/research` tablist `focus → ArrowRight → Home` | **通过**（断言 `aria-selected="true"` 且切入「已建档跟进复查」真实展示 `演示甲` 跟进记录） |
| 投屏隐私 | `/homeroom/profile` 点击「投屏」→ 验证 `学生档案 · 投屏` 与 `投屏成绩表` 可见且不含私密谈话 → 点击「退出投屏」 | **通过**（见截图 `03c`） |
| 打印预览 `@media print` | `/homeroom/students/1/report` 模拟打印媒体 | **通过**（断言正文非空且含标题/学生姓名、不含私密谈话、侧栏/顶栏隐藏；见截图 `03b`） |

### 脱敏截图清单（`docs/pr-assets/issue-27/`）
- `01-homeroom-scores-matrix-goal.png`：班主任成绩分析（缺考显示「—」、显示「已屏蔽残留指标 2 条」）
- `02-homeroom-attention-review-feedback.png`：关注回看 4 页签（问题学生回看 / 已建档跟进复查 / 预警有效性 / 作业相关分析）及真实操作结果
- `03-student-profile-desktop.png`：学生档案（最近三场口径明确、`报告与打印`/`投屏` 入口、1 条到期跟进）
- `03b-student-report-print-preview.png`：家长预览打印模式（`@media print`）
- `03c-student-profile-projection.png`：投屏隐私模式（已隐藏班主任私密谈话）
- `04-teaching-item-analysis-no-ai.png`：教学成绩分析（无 AI、显示「已屏蔽残留指标 1 条」、小题分析与知识点追踪入口）
- `04b-teaching-kp-tracking.png`：跨考试知识点矩阵（区分实考得分、尚未标注与本场未考查）
- `05-teaching-paper-parse-dual-channel.png`：双通道试卷解析页（外部 AI 免密钥 vs 系统内解析）
- `06-teaching-homework-and-correction.png`：教学作业记录（冻结订正批次 + C1 内容批次 + 旧版 `homework_type` 批次共存）
- `07-mobile-narrow-390px.png`：390×844 窄屏验收（零横向溢出）

---

## 五、模拟与实测范围说明

- **实测范围**：真实 FastAPI 后端 + 真实 SQLite（含 WAL 模式）+ 真实 Alembic 迁移链（`0003→0033`、`0022→0033`）+ 真实 Next.js 前端 + 真实无头 Chromium 交互与打印媒体渲染。
- **模拟范围**：
  - 全部学生、成绩、作业与试卷为 100% 虚构合成数据；
  - D5 系统内视觉解析双通道一致性核对通过 monkeypatch `_invoke_vision_provider` 注入确定性 v1 候选；
  - **未调用**任何真实外部付费 LLM API，**未访问**真实生产数据库、NAS 或学校网络。

---

## 六、跨模块发现与遗留问题（未在本单越界修改，关联责任子单）

经全面核查，**未发现阻塞性的越权/泄露、数据丢失或统计分母错误**。以下非阻塞/已知限制按责任子单单独登记：

| 级别 | 关联子单 | 问题描述 | 验证/现状 |
|---|---|---|---|
| P2（已知限制） | #19 (D3) | `backend/app/api/item_confirmation.py` 的 6 个写端点（`items/confirm`、`groups/confirm`、`paper-max/confirm`、`confirm-paper`、`unconfirm`、`items/manual`）硬编码 `_teaching_ctx(db, None, None)`，多学年库中修订非最新学年试卷会返回 `404` | 已由 `test_cross_module_observation_d3_non_latest_year_write` 锁定复现 |
| P3（观察） | #13 (B6) / MCP | `backend/app/mcp/readonly_db.py` 的 `NOTE_TABLES` 已屏蔽 `ws_student_note`/`ws_intervention_target`/`student_note` 且 `INTERNAL_HIDDEN_TABLES` 已屏蔽 `ws_ai_model_connection`/`ws_ai_purpose_binding`；若需在 `MCP_EXCLUDE_NOTES=true` 时同步屏蔽预警反馈文本表 `ws_alert_feedback`/`ws_missed_alert_sample`，建议单独评估 | 只读检查确认 |
| P3（UI 细节） | #12 (B5) | 直接对 `/homeroom/profile` 执行 `@media print` 时渲染空白，正式打印路径为 `/homeroom/students/[id]/report`（已验证正常，见 `03b`） | 浏览器实测确认 |
| P3（UI 细节） | #21 (D5) | `/teaching/paper-parse` 顶栏面包屑显示为 `教学工作台 #paper-parse`，可后续替换为中文标题「试卷解析」 | 见截图 `05` |
| P3（UI 细节） | #24 (E1) | 开发模式打开 `StudentItemDetailDrawer` 时存在 Radix `SheetDescription` 内嵌套 `<Badge>`（`<div>` inside `<p>`）的 React 控制台警告（PR #48 已知） | 不影响功能 |
| P3（资产） | 公共 | 仓库未提供 `favicon.ico`，浏览器控制台会出现 1 条 `/favicon.ico` 404（不影响业务 API） | 实测记录 |
| 已知未测 | #21 / #26 | 真实线上付费视觉模型与作业关联模型的效果未纳入 CI，需教师配置自有密钥后人工实测 | 已在指南与 README 声明 |
