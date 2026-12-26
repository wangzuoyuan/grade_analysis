# 学情追踪

学情追踪是一套可以在个人电脑或学校服务器上运行的教学工具。班主任可以从几次考试中找出需要跟进的学生，记录当时的判断，再用后续成绩复查。任课教师可以从一张小题分表出发，决定全班讲哪些题、每个人订正哪些题。

成绩、作业和跟进记录保存在部署端的 SQLite 数据库中。**不配置 AI 也能完成成绩分析、试卷核对、布置订正和复查。**

[教师操作手册](docs/guides/teacher-workflow-and-upgrade.md) · [本机运行](#本机运行) · [Docker 部署](#docker-部署) · [升级与恢复](#升级与恢复) · [下载正式版](https://github.com/wangzuoyuan/grade_analysis/releases/latest)

![班主任工作台的历次考试比较与目标线，使用虚构班级数据](docs/pr-assets/issue-27/01-homeroom-scores-matrix-goal.png)

本文所有界面示例均使用合成数据。

## 第一次导入成绩

1. **选工作台。** 看行政班多学科成绩，进入班主任工作台。分析所教科目，进入教学工作台。先核对学年、班级和学生名册。
2. **上传并预览。** 多个教学班共用一张成绩表时，可以按学号分班。先处理未匹配的学生，系统不会根据成绩表自动补齐教学班成员。
3. **确认考试。** 核对考试日期、科目、实考人数和缺考标记，再确认导入。同名考试可能发生在不同日期，比较前请看清场次。

## 班主任如何判断一次变化是否值得跟进

在「成绩分析」里选几场考试，用历次矩阵定位变化，再看单科趋势和雷达图。先核对纵轴单位与参照群体。班内名次、年级百分位和原始分回答的问题不同。需要观察达标情况时，再设置目标线。

例如，一名学生本次名次下降，先查看他上次是否实考、两次比较的范围是否一致。决定跟进后，在关注队列中记录措施，选定复查起点。下一次考试结束，打开「已建档跟进复查」，就能按当时的起点查看变化。即使学生已经改善，也能回到这条记录确认结果。

| 要做的事 | 从哪里看 |
| --- | --- |
| 评价一条提醒是否有用，或标记误报 | [关注队列](docs/pr-assets/issue-27/02-homeroom-attention-review-feedback.png)，评价与是否结案分别记录 |
| 查找可能遗漏的学生 | 教研中的「预警有效性」，抽查未被提醒的学生 |
| 准备家长沟通 | [学生档案](docs/pr-assets/issue-27/03-student-profile-desktop.png)，切换家长预览并核对打印内容 |
| 在教室展示 | 开启[投屏隐私模式](docs/pr-assets/issue-27/03c-student-profile-projection.png)，展示前再检查屏幕上的身份信息 |

## 任课教师如何从一张卷子布置订正

![教学工作台的小题分析与班级讲评表，使用合成成绩](docs/pr-assets/issue-27/04-teaching-item-analysis-no-ai.png)

1. **先看原始得分。** 在「成绩分析 → 小题分析」上传阅卷系统导出的 `.xls` 或 `.xlsx`。核对学生、题号和重名列，暂缓行先留待核实。
2. **补齐题目信息。** 可以手填满分、答案和考点，也可以用[试卷解析](docs/pr-assets/issue-27/05-teaching-paper-parse-dual-channel.png)生成候选。核对评分细则和题号映射后，由教师确认。
3. **决定全班讲什么。** 用班级讲评表看各题得分率，再从「学生 × 题目」矩阵点开个人失分题。需要线下整理时可导出 CSV。
4. **分发不同的题单。** 从试卷或个人失分题布置[订正作业](docs/pr-assets/issue-27/06-teaching-homework-and-correction.png)。确认时保存应交名单和每人的题单。后来重新核分，先看差异再决定是否同步。
5. **下次考试再看。** 在[知识点矩阵](docs/pr-assets/issue-27/04b-teaching-kp-tracking.png)中，只比较实际考查过该知识点的场次。也可以关联考前作业，回看学生此前练过哪些内容。

### 读表时容易混淆的几种情况

| 情况 | 系统如何处理 |
| --- | --- |
| 缺考、实考得零分 | 缺考显示「—」，实考的 0 分参与统计 |
| 有得分，缺少满分依据 | 保留得分，暂不计算得分率 |
| 这次没有考某个知识点 | 标记「未考查」，不按零分拉低平均值 |
| 作业没有登记例外 | 仅在批次有效且应交名单明确时，默认名单内未登记例外者已交 |
| 订正已交，仍有题做错 | 分别记录提交情况和逐题改对情况，原考试成绩保持不变 |

## 本机运行

以下命令适用于 macOS 或 Linux，使用 Python 3.11、Node.js 20 和 npm。在解压后的仓库根目录执行。

```bash
python3.11 -m venv .venv
.venv/bin/python -m pip install -e backend --constraint backend/requirements-lock.txt
(cd frontend && npm ci)
```

macOS 用户安装依赖后可运行 `bash 启动应用.command`，用完运行 `bash 停止应用.command`。脚本默认把本地数据放在 `.test-data/dev/exam-tracker/`。请保留这个目录，尤其是在更换源码目录之前。

手动启动时，在第一个终端运行后端。

```bash
export EXAM_TRACKER_DIR="$PWD/.test-data/dev/exam-tracker"
export EXAM_TRACKER_BACKUP_DIR="$PWD/.test-data/dev/backups"
mkdir -p "$EXAM_TRACKER_DIR" "$EXAM_TRACKER_BACKUP_DIR"
cd backend
../.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
```

在仓库根目录打开第二个终端，启动前端后访问 [本机工作台](http://127.0.0.1:3000)。

```bash
cd frontend
BACKEND_INTERNAL_URL=http://127.0.0.1:8000 npm run dev -- --hostname 127.0.0.1
```

未设置 `APP_PASSWORD` 时应用不要求登录。免登录开发环境只适合本人使用，请勿向网络开放。

## Docker 部署

新安装使用支持 `env_file.required` 的 Docker Compose v2。已有部署请先读[升级与恢复](#升级与恢复)，避免覆盖配置或连接空库。

```bash
cd deploy
cp -n compose.env.example compose.env
cp -n backend.env.example backend.env
```

启动前编辑两个文件，并将它们保存在版本控制之外。

- 在 `compose.env` 中把 `DATA_DIR` 改成宿主机上可写的持久化目录。仅供本机访问时，设置 `CADDY_PORT=127.0.0.1:8081` 和 `LAN_BIND_IP=127.0.0.1`。
- 在 `backend.env` 中替换示例密码 `APP_PASSWORD`。两端都需要登录时，保持 `AUTH_LAN_BYPASS_TOKEN` 未设置。

```bash
docker compose --env-file compose.env config --quiet
docker compose --env-file compose.env up -d --build
docker compose --env-file compose.env ps
curl --fail http://127.0.0.1:8081/api/health
```

服务就绪后访问 [登录入口](http://127.0.0.1:8081)。Caddy 将网页请求转发到 Next.js，将 `/api/*` 转发到 FastAPI。对外提供服务时使用 HTTPS，并正确传递 `X-Forwarded-Proto`。

**内网免登录会让能访问该端口的人直接读取业务数据。** 需要此功能时才配置随机密钥 `AUTH_LAN_BYPASS_TOKEN`，将 `LAN_BIND_IP` 绑定到受信任的内网地址，限制来源，禁止将 8090 映射到公网。详见[部署切换清单](deploy/SWITCHOVER.md)。

## AI 与外部数据访问

**试卷解析。** 使用外部工具时，在解析页生成本场提示词，粘贴或上传返回的 JSON，在本地校验。使用系统内解析时，在「设置 → AI 模型管理」添加连接、验证图片能力并指定用途。发送前检查试卷、答案和评分细则，移除学生身份信息。两条路径都需要人工确认。[查看试卷解析格式](docs/contracts/paper-parsing-v1.md)

**外部智能体。** 本地 MCP 客户端可使用虚拟环境中的 Python 运行以下命令，数据库路径需要替换为实际绝对路径。

```bash
.venv/bin/python -m app.mcp --db-path /path/to/db.sqlite
```

MCP 默认能读取两个工作台及成长档案，网页所选班级不会限制它。只读客户端仍能导出数据。授权前请检查以下选项。

- `MCP_ALLOWED_DOMAINS=teaching` 或 `homeroom` 限制到单个工作台，同时关闭自由 SQL。
- `MCP_EXCLUDE_NOTES=true` 屏蔽成长档案和干预记录。
- 远程 HTTP 默认关闭。启用前请按 [MCP 接入契约](docs/contracts/mcp-data-server.md)配置独立令牌、允许的主机和来源，并核对反向代理路由。

## 升级与恢复

1. 记录当前前后端镜像、配置和实际数据挂载位置。暂停写入，按[备份与恢复手册](docs/guides/teacher-workflow-and-upgrade.md)制作 SQLite 一致性备份，连同原始文件一起保存并验证。
2. 先用副本演练迁移。v1.1.0 的数据库迁移版本为 `0033`。正式升级时使用同一版本的前后端，保留原数据目录。只更新后端可能导致新页面仍然无法打开。
3. 检查健康接口、班级人数和历史成绩，再从网页打开「试卷解析」与「教研」。如需回退，先停止写入，按手册恢复配套的数据库、文件和应用版本。

## 项目资料

- [跨模块验收记录与合成样例](docs/acceptance/issue-27-cross-module-report.md)
- [考试与场次](docs/contracts/exam-events.md) · [成绩导入与分析](docs/contracts/p3-imports-analysis.md) · [作业记录](docs/contracts/p5-homework.md)
- [持续集成检查](.github/workflows/ci.yml) · [第三方来源](SOURCES.md) · [MIT 许可证](LICENSE)
