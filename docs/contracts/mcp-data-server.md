# 全量数据只读 MCP 服务契约（`grade-analysis-data-mcp` v2）

## 1. 设计目标与边界

本 MCP 服务（`backend/app/mcp/`）面向外部智能体提供**独立于应用内置分析能力的全量原始数据只读接口**：

1. **与内置 AI 彻底解耦**：不依赖、不镜像 `app/api/chat_tools.py` 的业务分析工具表；应用内 AI 对话抽屉（`/api/v1/chat`）与本 MCP 互不干扰。
2. **工具面永久稳定**：仅对外暴露 **9 个数据层原语工具 + 3 个动态 MCP Resources**。无论应用后续如何增删业务分析页面或数据库迁移新增表/列，MCP 工具签名无需变动，外部客户端永不失步。
3. **运行时动态 Schema 自发现**：通过 SQLite `sqlite_master` 与 `PRAGMA` 实时内省真实表结构、列类型、外键、索引与行数，新迁移表立即可发现、立即可查。
4. **物理级只读与零写入**：完全不复用 SQLAlchemy 可写 `SessionLocal`，也不再向 `chat_session` 写入审计记录。所有查询均经四重防线：
   - Layer 1：SQLite URI `file:<path>?mode=ro` 物理只读打开；
   - Layer 2：`PRAGMA query_only = ON`；
   - Layer 3：C 级 `sqlite3.Connection.set_authorizer`（仅允许 `SELECT`/`READ`/`FUNCTION`/`RECURSIVE`，阻断所有写、DDL、`PRAGMA`、`ATTACH`、`load_extension` 与黑名单表）；
   - Layer 4：`set_progress_handler` 超时中止 + 单次行数上限截断。

---

## 2. 9 个稳定只读工具

| 工具名 | 定位 | 关键能力 |
|---|---|---|
| `get_data_catalog` | 动态自发现 | 扫描所有可访问表、实时行数、日期跨度、学年、学期、行政班/教学班、考试、学科、总分口径与跨域关联摘要 |
| `describe_schema` | 动态自发现 | 实时返回指定表（或全表）的列定义、数据类型、外键、索引、业务语义注释及可选样本行（样本数同时受 `10` 与 `MCP_MAX_ROWS` 双重上限约束） |
| `query_table` | 通用结构化查表 | 面向任意可见表（含未来新增表）的列投影、多条件过滤（`eq/ne/gt/gte/lt/lte/in/like/is_null`）、排序与分页 |
| `execute_readonly_sql` | 自由多维分析 | 执行任意单条只读 `SELECT` / `WITH (CTE)` 查询，支持参数绑定、多表 JOIN、窗口函数与 `json_each`/`json_extract`（重名输出列自动消歧） |
| `get_students_dataset` | 原始数据集 | 导出学生身份（含学籍代码 `xueji`）、历史学号别名演进、行政班/教学班历次在籍记录及显式跨域映射 |
| `get_scores_dataset` | 原始数据集 | 导出扁平化逐条成绩事实（原始分、等级分、年级百分位、学籍/年级名次、`is_absent` 标记、班级/学年/考试事件维度，`YYYY-MM` 截止日期覆盖整月） |
| `get_homework_dataset` | 原始数据集 | 导出作业批次（兼容 `[id,...]` 与 `{"person_ids":[...]}` 快照及 `migration:` 迁移批次名册还原）、逐人例外与评价、统计排除标记，支持 `expand_implicit_submitted=true` 展开隐式已交行。#14（2026-12-24）起作业按 `content` 内容录入（可空）；`homework_type` 为废弃种类列（仅历史批次有值，缺 content 时作历史说明），`homework_types` 筛选参数按内容匹配（content 优先、历史种类回退） |
| `get_notes_and_interventions_dataset` | 原始数据集 | 导出成长/谈话/家访/奖惩档案及多指标干预目标（`ws_intervention_target`）与基线 |
| `get_official_benchmarks_dataset` | 原始数据集 | 导出全年级班级均分表、名次段人数表、教学单科官方质量表、对照名册与系统参考阈值（支持稳定排序、`offset` 翻页、`total_count`、`truncated`、`next_offset` 与分区 `pagination` 信息） |

## 3. 3 个动态 MCP Resources

- `grade://catalog`（`application/json`）：实时数据库全景目录；
- `grade://semantics`（`text/markdown`）：领域语义与避坑指南（缺考 `NULL` vs `0`、作业例外登记分母、百分位方向、学籍与年级排名口径、多态 `class_ref_id`、选科均分 `0` 含义等）；
- `grade://sql-recipes`（`text/markdown`）：可直接传入 `execute_readonly_sql` 的多维分析 SQL 模板。

---

## 4. 双传输接入方式

### 4.1 本地 `stdio`（推荐本机智能体）

```bash
.venv/bin/python -m app.mcp --db-path /absolute/path/to/db.sqlite
# 或安装后直接运行：
.venv/bin/grade-analysis-mcp --db-path /absolute/path/to/db.sqlite
```

无需启动 FastAPI，也不需要配置 `MCP_BEARER_TOKEN`。所有日志仅写向 `stderr`，确保 `stdout` JSON-RPC 帧纯净。

### 4.2 远程 Streamable HTTP（挂载 `/mcp`）

设置环境变量后启动后端：

```dotenv
MCP_ENABLED=true
MCP_BEARER_TOKEN=<openssl rand -hex 32>
MCP_ALLOWED_HOSTS=school.example.com,school.example.com:*
MCP_ALLOWED_ORIGINS=https://school.example.com
```

客户端向 `https://school.example.com/mcp` 发送标准 Streamable HTTP MCP 请求，携带 `Authorization: Bearer <token>`。

---

## 5. 表可见性与可选环境变量策略

- **始终屏蔽内部运维表**：`alembic_version`、`sqlite_*`、`chat_session`、`chat_message`、`import_batch`、`migration_run`、`source_map`、`source_projection_map`、`ws_ai_model_connection`、`ws_ai_purpose_binding`（含模型凭据，绝不向 MCP 暴露）。
- **默认隐藏旧版遗留与归档表**：设 `MCP_INCLUDE_LEGACY_TABLES=true` 可按需只读开放（含 `imported_history`、`source_archive_record`、`pending_import_row` 等）。
- **可选屏蔽成长/干预档案**：设 `MCP_EXCLUDE_NOTES=true` 后，`get_notes_and_interventions_dataset` 与 SQL 引擎均拒绝访问 `ws_student_note` / `ws_intervention_target` / `student_note`。
- **可选限定数据域**：设 `MCP_ALLOWED_DOMAINS=homeroom` 或 `teaching` 时，所有结构化工具、目录计数与样本行共享统一的单域隔离规则：
  - 含 `data_domain` 列的表按行过滤；
  - 域专属表（如 `administrative_class`/`enrollment` 属 homeroom，`teaching_class*`/`teaching_exam_scope`/`teaching_comparison_roster` 属 teaching）仅向所属域开放；
  - 关联子表（`homework_submission`、`ws_intervention_target`、`workspace_exam_event`）按父表/引用表所属域做行级过滤；
  - 跨域关联表（`homeroom_teaching_link`、`linked_student`）及无法确认域归属的自定义/遗留表 fail-closed 隐藏；
  - 明确共享的基础元数据/配置表（`academic_year`、`term`、`cohort`、`ws_homework_semester`、`teacher`、`analysis_config`、`diagnosis_threshold_config`）单独放行；
  - 同时关闭 `execute_readonly_sql` 防止自由 SQL 绕过行级过滤。
- **资源与并发护栏**：`MCP_MAX_ROWS`（默认 500，最大 5000）、`MCP_SQL_TIMEOUT_MS`（默认 5000，范围 100..30000，同时覆盖查询与元数据/视图计数）、`MCP_MAX_CONCURRENCY`（默认 4，范围 1..16；所有同步 SQLite 操作均在独立工作线程池执行，不阻塞主事件循环）。
