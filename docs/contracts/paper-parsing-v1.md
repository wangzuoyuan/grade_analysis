# 逐卷计分项与试卷解析契约（v1，2026-12-24）

对应总计划任务 [#17](https://github.com/wangzuoyuan/grade_analysis/issues/17)（D1），下游
[#18](https://github.com/wangzuoyuan/grade_analysis/issues/18)（D2 存储）、#19（核对与确认）、
#20（外部 AI 通道）、#21（应用内解析）、#22（本地统计）。本契约约定「一场考试 × 一个学科 ×
一份卷别」的计分项标注数据如何被描述、交换与校验，作为手工录入、应用内模型、外部 AI、导入
预览与本地统计共同遵守的单一事实来源。实现不得自行偏离；字段级约束以
`backend/app/paper_parsing/data/result.schema.json`（JSON Schema draft 2020-12）为准，
本文只解释语义与流程。

## 0. 定位与红线

- v1 只描述**卷面计分事实**（题目、分值、答案、考点、证据），不含任何学生身份、个人作答或
  个人成绩。分值、名单和统计由本地程序核算；AI 只能返回 `candidate` 或 `review`，两者都待
  教师确认。确认状态由服务端另存，任何输入路径都无法写入 `confirmed`（Schema 枚举层直接拒绝）。
- 无试卷可查实得分，无参考答案也能标考点，满分不明不算得分率。不根据学生最高得分、作答频率
  或某校惯例推算满分与答案；不硬凑全卷（见 §7 总分核对）。
- 本契约不改变学生成绩有效性口径（A1，见 `exam-events.md`）：解析层的 `match`/`scoring_mode`/
  `status` 是**计分项状态**，与成绩事实的七类有效性状态无关。

## 1. 对象定义

| 对象 | 定义 | 字段 |
|---|---|---|
| 考试根事件 | 解析任务归属的考试，沿用 `exam-events.md` 的 `workspace_exam_event.id` 与稳定键 `event:<id>`；task_id 与事件解耦，一个事件可挂多份卷（学科 × 卷别） | 由 D2 存储层关联，不在解析 JSON 内 |
| 学科 | 每份卷属一个学科（教学侧一卷一科）；总分类计分项不属本契约 | 由 D2 存储层关联 |
| 卷别及版本 | 同一场考试可有 A/B 卷或重排版次；v1 由 task_id 唯一承载，卷别标签与版次留给 D2 存储 | task_id、notes |
| 计分项 item | 最小计分单元（一个小问、一个空、一个评分点），对应成绩表中的一列或一组拆分列之一 | `items[]` |
| 原始表头 | 导入表的原始列名，**可以重复**（重名列按不同 item_id 处理）；输出必须原样保留 | `source_label` |
| 卷面路径 | 卷面完整题号路径（如 `第2题(1)`），不直接照抄导出列名；附证据位置 | `question_path`、`question_ref` |
| 题组 group | 整题/大题的展示与核对分组；只用于展示与核对，不参与逐项重复求和 | `groups[]` |
| 主辅考点 | 每个计分项一个最直接主知识点，可附辅助考点；有目录优先取 `topic_id`，否则建议名称 | `primary_topic`、`secondary_topics`、`topic_id` |
| 证据 | 分值、答案、卷面、考点均须带位置引用与简短原文；答案区域逐条登记 | `*_ref`、`points_evidence`、`evidence`、`answer_regions` |
| 确认版本 | 服务端另存确认人、时间、修订序号与所基于的 `schema_version`；AI 输出无确认字段 | 服务端职责（D2） |

## 2. 标识生成

- `task_id`：服务端为「本场考试 × 学科 × 卷别 × 生成批次」独立生成，默认格式
  `paper-<12 位随机十六进制>`（`paper_parsing.new_task_id()`）；v1 只要求非空白字符串且本场唯一，
  文档与测试样例用 `demo-paper-v1` 标记虚构。严禁从历史考试沿用 task_id、题号、数量或列序。
- `item_id`：任务内唯一（建议 `I001` 起递增，`paper_parsing.new_item_id()`），**只在当前 task_id
  内有效**；原列名可重复。
- 输出必须逐项回应任务：每个输入 item_id 恰好输出一次，`source_label` 原样保留。行序不作为
  校验依据——服务端按 ID 还原顺序（`paper_parsing.reorder_items_to_task()`），调换行序不改变
  校验结论。

## 3. 任务载荷（生成 / 读取）

任务由系统生成并持久化（D2 持有数据库基础模型），向 AI / 人工提供只读快照：

```json
{
  "task_id": "paper-3f9a2c1b7d4e",
  "notes": "本卷特别说明",
  "items": [
    {"item_id": "I001", "source_label": "本卷实际列名", "hint": "候选卷面位置", "has_answer_column": false}
  ]
}
```

- `item_id`、`source_label`、`has_answer_column` 必填；`notes`、`hint` 可选。`hint` 只是定位提示，
  答案列存在不代表题型一定是多选。
- 空的正式任务不得提交：`items` 至少 1 项，`item_id` 不得重复，`source_label` 不得为空白。
- 校验入口：`paper_parsing.validate_task(task)`。

## 4. 解析结果 v1（AI 输出）

- 顶层字段：`schema_version`（恒 `"1.0"`）、`task_id`、`answer_layout`、`answer_regions`、
  `paper_max`、`paper_max_ref`、`items`、`groups`、`unmatched_questions`、`warnings`。
  全字段必填，`additionalProperties: false`——禁止添加任何新字段，附加字段一律拒绝。
- 枚举（禁止出现枚举外的值）：
  - `answer_layout`: `embedded`（仅卷内）/ `separate`（仅独立材料）/ `both` / `none`（未找到）/ `uncertain`；
  - `match`: `matched`（明确对应）/ `ambiguous`（多个可能位置）/ `unmatched`（无对应）；
  - `points_source`: `rubric` / `paper` / `shared_rule` / `official`；
  - `scoring_mode`: `regular`（必做）/ `optional`（选做）/ `bonus`（加分）/ `excluded`（不计分）/ `unknown`；
  - `status`: `candidate` / `review`（`confirmed` 由服务端另存，出现在输入中即拒绝）。
- 条件约束（Schema allOf 强制，概要）：
  - `max_points` 非 null ⇔ `points_source`/`points_ref`/`points_evidence` 三者同时非空；每个
    非空满分必须为正数并带证据；缺满分证据即拒绝。
  - `reference_answer` 非 null ⇔ `answer_ref` 非 null；无答案时两者均 null。
  - `match == "matched"` ⇒ `question_path`、`question_ref` 非空；否则 `max_points`、
    `reference_answer` 必须为 null 且 `status == "review"`。
  - `status == "candidate"` ⇒ `match == "matched"`、`scoring_mode == "regular"`、`max_points` 为
    正数、`primary_topic` 与 `evidence` 非空、`issues` 为空；`status == "review"` ⇒ `issues`
    至少一项。分值不明、对应冲突、题页缺失、主考点不明、选做或特殊计分必须 `review`。
  - `answer_layout ∈ {embedded, separate, both}` ⇒ `answer_regions` 至少 1 条；
    `answer_layout == "none"` ⇒ `answer_regions` 为空且所有 `reference_answer` 为 null。
- 数值不带单位；缺失一律 JSON `null`（禁止空字符串、"未知"、NaN、0 分冒充未知满分、Infinity）；
  空集合用 `[]`；仅缺标准答案不必阻塞其他标注。
- 已知整组满分单列 `groups`，`item_ids` 至少 2 项且确切覆盖，不与子项重复相加；组范围不清时只
  记入 `warnings`。一个小问有多个得分列时分别保留，不把整问满分重复分给每一列；若只有合并列，
  保留其真实粒度，不虚构分项得分。
- 无法对应的卷面题目写入 `unmatched_questions`；`paper_max` 只取正式明示值并附 `paper_max_ref`，
  无法确定则两者均为 null。

## 5. 流程、载荷与归属

| 阶段 | 载荷 | 职责方 | 主要错误（见 §6） |
|---|---|---|---|
| 任务生成 | §3 任务 JSON（快照持久化） | D2（#18） | `task_invalid` |
| 预览 / 校验 | 任务 JSON + 解析结果 JSON → `PaperParseReport` | 共享校验函数（本文 §7）；#19 核对页、#20/#21 通道共用 | 全部 |
| 确认 | 服务端按 item 写确认台账（确认人、时间、修订序号、schema_version） | D2 存储 + #19 界面 | — |
| 读取 | 已确认计分项快照 | #22 只读经核实的计分事实 | — |
| 修订 | 重新生成任务或重新提交解析结果，重新走预览 + 确认；原确认记录保留修订序号 | D2 + #19 | 同预览 |
| 撤销 | 待确认候选的撤销为删除草稿；已确认数据的撤销属 D2 存储职责 | D2 | — |

外部 AI 通道（#20）按本场任务用 `docs/contracts/paper-parsing/prompt.md` 模板生成完整提示词，
支持粘贴或上传返回 JSON；应用内解析（#21）共用同一结果格式与校验。两个入口独立交付，均不得
替教师自动确认。

## 6. 错误码

共享校验函数以 `PaperParseIssue(code, path, message)` 逐条报告，`path` 为 JSON pointer 风格
定位（如 `items[1].max_points`）；离线脚本按此输出到行。一次校验收集全部问题（文档层错误除外，
解析失败时无法继续）。

| code | 层级 | 触发 |
|---|---|---|
| `invalid_json` | 文档 | 非 UTF-8 文本或 JSON 语法错误 |
| `duplicate_json_key` | 文档 | 同一对象出现重复键 |
| `invalid_constant` | 文档 | NaN / Infinity 等非常量数值 |
| `schema_invalid` | 结构 | 违反 `result.schema.json` 任一约束（附加字段、未知枚举、缺满分证据、伪造 `confirmed`、空白字符串、`review` 无 issues 等） |
| `task_invalid` | 任务 | 任务载荷违反 §3（缺 task_id / 空 items / 重复 item_id 等） |
| `task_id_mismatch` | 语义 | 返回 `task_id` 与任务不一致 |
| `item_missing` | 语义 | 任务计分项在返回中缺失 |
| `item_extra` | 语义 | 返回多出任务之外的计分项 |
| `duplicate_item_id` | 语义 | 返回 `items` 内 `item_id` 重复 |
| `source_label_mismatch` | 语义 | 某项 `source_label` 与任务对应行不符（原列名篡改） |
| `group_unknown_item` | 分组 | 组 `item_ids` 引用任务/返回中不存在的计分项 |
| `group_overlap` | 分组 | 两个组覆盖同一 item（重叠组，要求保留一层互不重叠的分组） |
| `group_points_conflict` | 分值 | 组满分与子项满分冲突（齐全时不等；部分已知时已知和已 ≥ 组满分） |
| `total_mismatch` | 分值 | 可核对全卷总分时，分项及分组合计与 `paper_max` 不一致 |

## 7. 共享校验函数

实现位于 `backend/app/paper_parsing/`，**纯函数模块，不导入数据库**；D2（#18）持有数据库基础
模型，持久化前必须经 `normalize_result_fields()` 白名单净化——只复制 Schema `properties` 声明
过的字段，杜绝任意附加字段进入数据库。公共入口：

| 入口 | 用途 |
|---|---|
| `new_task_id()` / `new_item_id(i)` | §2 标识生成 |
| `validate_task(task)` | 校验任务载荷（§3），返回 `list[PaperParseIssue]` |
| `load_json_document(text)` | 严格解析：UTF-8（含 BOM）、拒绝重复键、拒绝 NaN/Infinity、浮点取 `Decimal`；返回 `(payload, issues)` |
| `load_result_schema()` / `validate_against_schema(payload)` | 加载内置 Schema；Schema 层校验返回行级问题 |
| `validate_parsing_result(task, payload)` | 全量校验 → `PaperParseReport(ok, issues, verifiable_total, verified_total, summary)` |
| `reorder_items_to_task(payload, task)` | 按 ID 还原行序（深拷贝） |
| `normalize_result_fields(payload)` | 白名单净化，供持久化 |

总分核对规则（不硬凑全卷）：仅当**无 `unmatched_questions`、所有计分项均为 `regular` 且
`matched`、未覆盖组外的计分项满分齐全、`paper_max` 非 null** 时才执行核对——组内子项满分齐全
时合计必须等于组满分（`group_points_conflict`），部分已知时已知和必须小于组满分；核对通过则
`verifiable_total=True` 且 `verified_total == paper_max`，不一致报 `total_mismatch`。存在选做、
加分、未匹配题、未知满分或 `paper_max` 缺失时跳过核对并在 `summary` 说明原因，**绝不报错、绝不
倒推缺失满分**。

离线脚本 `scripts/check_paper_parsing.py` 复用同一实现：`python3 scripts/check_paper_parsing.py
任务.json 返回.json`，只读、不连接数据库，失败退出码非 0。

## 8. 一致性测试与隔离

`backend/tests/test_paper_parsing_contract.py` 自动保持「提示词 ↔ Schema ↔ 样例 ↔ 校验函数」
一致：Schema 文件本身合法；提示词中的 JSON 示例块逐一通过对应校验；Schema 全部枚举值都出现在
提示词中；样例任务 + 样例返回通过全量校验（3 项总分 11 分核对一致，两小问满分保持空值）。
样例（`docs/contracts/paper-parsing/task.sample.json`、`result.sample.json`）全部为虚构物理卷
数据，无学生记录——结构层亦保证：Schema 顶层 `additionalProperties: false` 且不含任何学生字段，
携带学生数据的载荷在 Schema 层即被拒绝。

## 9. 隔离与接线归属

| 任务 | 归属 |
|---|---|
| #17（本文） | 契约文档、提示词模板、Schema、虚构样例、共享校验函数、契约测试、离线脚本 |
| #18（D2） | 数据库基础模型：任务 / 结果 / 确认台账的持久化、迁移、按卷存储；`task_id` ↔ 考试事件关联 |
| #19 | 核对页与人工录入，最终校验与确认动作；分值证据、题号映射、知识点确认 |
| #20 | 外部 AI 通道：按本场生成提示词、粘贴 / 上传 JSON、调用共享校验预览 |
| #21 | 应用内解析：按页识别，输出同一 v1 格式 |
| #22 | 只读经核实的计分事实；小题得分率与班级矩阵只在已确认分值上计算 |

涉及同一数据库注册点时使用独立迁移并在最新 main 上验证旧库和连续升级（D2 职责）；本契约不
引入迁移。既有成绩导入、分析端点与学生成绩口径不受影响。
