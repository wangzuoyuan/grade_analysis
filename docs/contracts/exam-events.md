# 统一考试标识与确认规则

## 身份与范围

`workspace_exam_event.id` 是稳定的考试归属，名称仅作标签。学年和明确年级参与匹配；成绩、单科官方范围、均分各自保留 `exam_event_id`。归并只设置 `merged_into_id`，原事实、原事件与字段来源不变。解析根事件后去重，不放大个人考试次数或成绩分母。

本应用首版为老师本人使用，考试名称、日期、年级这些事件元数据可跨工作台用于识别；它们不授予成绩读取权限。两域事实仍通过 `readable_facts`、显式班级关联、已确认身份映射、任教学科、历史授权与考试时点成员交集读取。教学侧不得读取其他班、其他科或总分。确认台账不复制对侧全科成绩。

数据库表达式唯一索引以非空事件标识为考试键，旧无事件行退回原名称约束。这样同名异日考试能分开保存，直接 SQL 与 ORM 行为一致。

## 新导入

- 预览仅写短期 `ImportBatch`，不创建事件或成绩。返回 `exam_resolution`：候选 ID、名称、年级、日期、来源、默认选择和是否必须选择。
- 学年、年级、名称、日期完整且唯一匹配时自动选中，显示“将归入已有考试”；普通导入确认后生效。无同名候选且元数据完整时默认新建。
- 同名异日、多候选、缺日期、缺年级、批内同名异日必须明确选已有考试或 `new`。多日事件由老师明确选择，原学科日期不改写。
- 旧模板确认传 `exam_choices: {filename: event_id | "new"}`；教学平台确认传 `exam_choice`。候选漂移、范围变化、已消费或过期令牌整批拒绝；SQLite 写锁覆盖重验和写入，失败回滚。
- 同事件内已有本域成绩仍按逐字段差异处理，禁止静默覆盖。缺考保持 NULL。平台补录不改原始分，空白不清除已有指标。

## 历史考试与指标补齐

- 0020 迁移按原来源分别建立事件，不自动合并历史跨域同名记录。迁移事务保留所有旧列值、成员和外键；外键图检查通过后提交版本标记。
- 两域考试管理 `/exams/merge-preview` 接收 `source_event_id` 和 `target_event_id`，列出当前可读来源、班级、字段差异；`/merge-confirm` 要求一次性 token、目标完整名称、差异保留确认。锁内重验全来源指纹；不同年级、未知年级、越界或已归并来源拒绝。
- 归并不覆盖原始分、等级分、百分位。两个工作台保留各自值并提示差异。当前可读事实按本域优先、同域最新行展示，原行仍可核对。
- `/metric-fill-preview` 接收本域 `fact_id`；只在已确认同人、同事件、同学科且两边原始分相同并且非缺考时，列出可填补的空白等级分或百分位（两域隔离后补齐来源为同域重复导入的第二条事实）。`/metric-fill-confirm` 确认后只填空值，保留源事实 ID、来源域和确认时间，已存在不同值不覆盖。补齐来自同域重复来源注记（2026-10 两域隔离后不再有跨域来源）。
- 删除按根事件聚合当前域的来源，依旧预览及完整名称确认；只删本域数据，另一工作台和只读投影保留。已归并多份官方范围都纳入本域删除，历史参照回退到未删除考试。

## 读取

`/shared/exams` 返回 `exam_name`、`exam_key`、日期和统计；选择器传稳定 `exam_key`（`event:<id>`），界面显示名称和日期。旧名称调用保留兼容，但存在多场同名根事件时明确拒绝。成绩分析、画像、诊断、个人作业时间线和管理目录均解析同一根事件；原学科日期冲突保留缺失原因，不猜测先后顺序。原始旧接口的标签字段继续显示可读名称。

诊断域（2026-10-18 审查修复 3/12 起）遵循同一契约：报告、指标时间线、关注回看与干预复查的 `exam_name` 字段一律输出人类可读考试名，并附 `exam_key`（事件=`event:<id>`，无事件事实 `exam_key==exam_name`）；`exam_name` / `from_exam` / `to_exam` / 锚点入参同时接受 `exam_key` 与唯一考试名并解析到同一场，同名多场必须用 `exam_key`，报错清单以「名称 (key)」双标；内部截断与过滤按 key 比较，不做 key 与名称的字典序。教学域总分依赖的诊断指标带 `teaching_no_total`（口径不适用，区别于数据缺失），学生类型输出 `classification_status="not_computable"`；有效考试数只计有有效成绩证据的场次，全缺考进数据不足状态。

## 成绩有效性、缺考与分母口径（A1）

- 公共入口集中在 `backend/app/analysis/validity.py`（并由 `app.analysis.definitions` 重导出）：`evaluate_fact_validity`、`evaluate_metric_validity`、`resolve_exam_applicable_scope`、`evaluate_exam_availability`、`evaluate_student_exam_availability`、`build_exam_overall_coverage` 与 `inspect_import_row_contradictions`。明细、统计、区间、频次、分布、重点关注、报告、诊断、导出与对话工具统一复用同一实现，沿用 `exam_event_id`、根事件去重和 `readable_facts` 权限门。
- 区分七类状态与事实：应考（`counts_in_expected`）、实考有效（`valid`，其中 `0.0` 为真实零分 `is_real_zero=True` 并参与均分/分母/名次）、缺考（`absent`，有行但原始分为空）、未选（`not_selected`，仅当存在可靠选科名单 `selected_person_ids` / `not_selected_person_ids` 或明确未选导入标记 `subject_selected=False` / `selection_status="not_selected"` 时确认未选并扣减应考分母；高二/三选考科缺行若缺少选科依据，绝不凭「同场其他科有成绩」推断未选，而是记为 `unimported` + `selection_unconfirmed=True` 并将应考数标为 `needs_check` 待核对）、未导入（`unimported`，应考成员无该场/该科记录）、统计豁免（`stats_excluded`）、指标缺失（`metric_missing`，实考有效但缺少所需排名/百分位/等级分）与无效原始分（`invalid_score`，负分/NaN/Inf）。
- 保留数据库 `ScoreFact` 原始来源值不改写，原始只读 MCP（`backend/app/mcp/`）保持事实语义。导入预览（`/api/v1/imports/preview` 与 `/api/v1/teaching/platform/imports/preview`）对缺考行附带残留排名/百分位/等级分以及越界/非法值输出矛盾字段提示；存量记录与新入库记录在读取期统一屏蔽缺考残留值及非法原始分（`<0`/非有限）、非法排名（`<=0`/非整数）、非法前百分比（`<0` 或 `>100`，不再截断洗白）和非法等级分（`<0` 或 `>100`），避免残留值（如缺考行 `grade_percentile=0.01`）进入前 0–5%、前 20% 频次、偏科/预警或档案趋势，同时仍保留缺考状态可查，且同场其他实考学科不受影响。
- 稳定事件键去重与歧义保护：排名频次（`rank-frequency`）、统计、明细与成绩查询在当前授权范围内先经 `exam_events.resolve_stable_exam_key` 与 `_queries._deduplicate_entries` 对全部稳定键并集（`event:<root_id>` 与无事件旧行 `legacy:<name>|<date>`）做歧义检查并统一解析到同一规范根键再去重。同一名称命中超过一个稳定键（含无 `exam_event_id` 的同名异日旧行）时一律拒绝裸名称并提示按日期与考试标识选择；唯一名称（含唯一旧日期或已归并旧名）与稳定键混传自动归并去重，不重复计数。
- 分母与覆盖汇总（`coverage`）按口径区分 `scope_kind`（`exam` 整场按人汇总 / `metric` 单科或单总分口径 / `multi_exam` 多场累计）与 `unit`（单场为「人」，多场频次累计为「人次」并附去重实考人数 `distinct_actual_count`）：
  - 班主任 `stats` 与 `students` 顶层 `coverage` 按人汇总全科与总分有效事实（与科目顺序无关）：至少一科实考者计入 `actual_count` 而绝不算全场缺考；同时存在缺考科/总分者单列 `partial_absent_count`，存在非选考未导入项者单列 `partial_unimported_count`；全科皆缺考才计全场 `absent_count`。
  - 教学侧按考试适用年级、任教学科与考试时点成员（`members_at`）解析应考范围（教学班名册即该学科可靠选课名单），其他年级教学班不计入应考；考试日期未知、年级冲突或存在未标年级且有成员的教学班时，`expected_status` 标为 `needs_check`（应考待核对）且 `expected_count=None`，不编造分母。

