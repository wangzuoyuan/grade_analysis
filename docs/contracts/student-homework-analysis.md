# 逐人作业与成绩分析（2026-10-17）

`GET /api/v1/{homeroom|teaching}/diagnosis/homework-students`

参数：沿用工作台 `academic_year_id`、`class_id` / `teaching_class_id`；班主任 `subject` 指定同科成绩与作业，教学恒钉任教学科；可选 `grade=1|2|3`、`person_id`、`end_exam_name`、`window_days=14|30`、教学 `homework_type`、`window_mode=fixed|between_exams`（C2/#15 起透传，默认 `fixed` 既有口径；非法 422）。越界人/考试404，考试同名跨范围歧义422。无学科班主任请求422。**挂载位置（C2/#15）：个人纵向与班级横向相关分析移入教研页「作业相关分析」页签按需展开；日常成绩页保留逐场明细直达入口，不再整页挂载相关卡。**

返回 `students` 每人含基本身份、逐场 `timeline`、`correlations`（提交率对成绩水平、提交率对进步、负面评价率对成绩水平）、`latest_change`、`advice`、`caveats`。所有数值有相应口径、分子分母、缺失原因；没有全班系数或总分分层。

- 当前成员清单遵循后端范围。历史事实只读统一 readable_facts，并逐班核验考试时点成员；作业使用当前授权的事件时点共享门和确认快照。统计豁免只用于预警等聚合，本个人分析保留。不自动关联同名身份。
- 成绩口径按学科分（2026-10-22 起，与 AI 工具口径一致）：高一全部学科用 `grade_percentile`；高二/三语数英（语文/数学/英语）同样用 `grade_percentile`——归一化后原值是“前百分之几”（小为好），计算成绩值 `100*(1-p)`（大为好），取不到记 `percentile_missing`；高二/三六选科（物理/化学/生物/政治/历史/地理）用 `grade_score`，取不到记 `grade_score_missing`。timeline 点的 `percentile` 字段凡 basis=grade_percentile 均返回（不再仅高一）。原始分仅供明细参考。缺考即使残留指标也不参与；真实0分/0百分位保留。未知年级、跨年级、缺指标不得用原始分/班内排名/学校人数补造。
- 一个观察是一场考试。精确日期窗口 `[max(考试日-N, 上一场同科考试日+1),考试日)`；上一场依据当前学生可读的同科考试时间线（包括缺考场）。同日多场保留明细但排除关联及进步比较。月份/缺日期不伪造考前日期。截止考试含该场，未来场不参与。
- 窗口截断与重叠批次（C2/#15，仅 fixed 口径）：理论窗口 `[考试日-N, 考试日)` 与上一场窗口有交集（考试间隔 ≤ N）时，实际窗口从上一场次日截断；timeline 点返回 `window_truncated=true`、`window_start_untruncated`（理论起点）与重叠应交批次统计——`overlap_batches`（该生应交且落在重叠区 `[考试日-N, 上一场考试日)` 的批次数，**按人按批**计数，同日多批不合并）与 `overlap_first_date` / `overlap_last_date`（重叠批次的日期范围，单独展示，避免把天数显示成批数）。批次取舍与窗口分母**共用同一有效应交判断**（`_counts_toward_denominator`）：显式请假、忘带与出勤异常行不计入；分母未知批次不进任何人的分母，不计入。重叠批次只按截断口径计入上一场或不计入，绝不重复计入两场提交率；`_summarize` caveats 汇总提示截断场数。`between_exams` 区间口径天然不重叠，恒不标注。缺考不产生跨场连续进步：进步只比较相邻两场且两侧成绩均有效，缺考/指标缺失/跨年级不补连。
- 有应交快照才可默认已交。请假、忘带、出勤行不计提交率分子分母；考勤批次整批排除。取消批次排除。负面评价只在有效已交作业中计数，负面率分母为有评价作业数；覆盖率为有评价作业数 / 已交数；其他评价不当正面，无评价不当优良。评价关联要求每窗至少3份有文字评价的作业且覆盖率至少50%。分母不明批次在个人窗口内超过已知有效份数时，该窗也不参与系数。
- 系数配对每窗至少3份有效作业；4场有效配对起展示探索系数，少于10场提示样本少（均为产品门槛，不是统计显著性界限）。提交率零方差/成绩零方差返回null及原因，集中或并列提示辨别力受限。Kendall tau-b 为主（校正并列），Spearman平均秩供对照；删一场的tau-b范围为敏感性检查，不是置信区间。进步仅比较时间线上相邻且同口径的两场，不跨缺考/缺失/未知场补连。负面评价率高对应成绩低时相关为负，不倒置含义。
- 只描述该学生在所选条件下的共变；时间趋势、考试内容、辅导与记录偏差仍可能影响。没有p值、因果、提分预测、能力标签或全班系数推断。

方法参考：[NIST并列平均秩Spearman](https://itl.nist.gov/div898/software/dataplot/refman1/auxillar/rankcorr.htm)、[Bland与Altman关于个体内与个体间关联的区别](https://www.bmj.com/content/308/6933/896)。


## 班级横向与个人纵向相关移入教研详情（C2/#15，2026-12-24）

- 交付范围调整（总计划 #2 / #15）：日常作业页与成绩页保留日常提交、缺交预警和逐场明细；**班级横向**（`GET /{domain}/diagnosis/correlation`，P2-C1 分层 r/rho）与**个人纵向**（本契约 homework-students）相关分析统一移入教研页「作业相关分析」页签，**按需展开**（切到页签才发请求），防止把统计关联解释成教学措施效果。教学成绩页保留「前往作业相关分析」直达入口，明细（逐场配对表）仍在分析卡内直达。
- 取消因果排名：AI 工具 `homework_grade_correlation` 不再输出 `subject_correlation`（各科「缺交拖成绩」皮尔逊排序），`app/homework/service.py` 的 `subject_correlation_ranking` 与 `/api/homework/correlation/subjects` 端点一并移除；响应附 `limitations` 观察性限制说明。相关性不构成因果结论，也不据此给作业布置剂量建议。
- 个人纵向相关继续保留 Pearson r、Spearman ρ、Kendall τb（主）、删一场敏感性范围与小样本保护；班级横向继续保留分层（全班+段位）与 n<8、零方差、分母未知占比>50% 不可算保护。


## 少量考试与稳定考试标识（2026-10-17）

- 1场展示当场成绩和考前作业，2至3场展示个人时间线及相邻变化；4场是界面策略，不能保证关联可靠或显著。4场最多3组相邻进步，各系数独立计有效配对数，不为凑数混入其他学生或作业条目。
- `correlations` 增 `tau`、`tau_without_one`，保留 `rho`、`r` 兼容字段。常量、考试不足、相邻进步配对不足、评价覆盖不足分别返回原因；跨年级全部系数置空。删去后常量或方向变化计为敏感。
- 公式按 [SciPy Kendall tau-b 定义](https://docs.scipy.org/doc/scipy/reference/generated/scipy.stats.kendalltau.html)：一致对减不一致对，除以两轴非并列对数乘积的平方根。只展示系数，不输出显著性、置信区间或因果判断。
- 考试以 `workspace_exam_event` 根事件标识，subject 的真实日期继续决定考前窗口。归并来源不重复计场；同一学科同事件日期冲突仍排除，不伪造日期。旧未绑定记录保留原始平台范围/日期和明确年级约束。

## 单人逐学科总览端点（2026-10-22；2026-10-23 窗口改考试区间）

`GET /api/v1/homeroom/diagnosis/homework-student-subjects`（仅班主任域，教学域不提供）

参数：`person_id`（必填，须在当前班主任范围内，越界 404）、`window_days=14|30`（非法 422）、`window_mode`（2026-10-23 起，默认 `between_exams`；非法 422）、`academic_year_id`/`class_id` 可选（与 homework-students 同一作用域解析）。

实现：按规范学科序 语文/数学/英语/物理/化学/生物/政治/历史/地理 逐科复用 `student_homework_analysis`（钉 person_id 单人、不设截止考试与年级过滤）；timeline 为空的学科跳过（不占位）。响应 `{person_id, name, window_days, window_mode, subjects[], note}`，每个学科 `{subject, paired_n, total_n, timeline[]}`；timeline 点为单科 homework-students 同源投影：`exam_key/exam_name/exam_date/grade/basis/raw_score/achievement/percentile/submission_rate/submitted/eligible/pair_reason/window_start/window_end`（作业字段取自该场窗口 homework 摘要，无窗口时为 null）。成绩口径由各点 `basis` 自带（上一节按学科规则）。相关性、进步、评价等完整结论仍在单科 homework-students，本端点只做单人跨科总览。

### 提交率窗口模式（2026-10-23，总览端点默认 between_exams）

- `between_exams`（默认）：每场考试的提交率统计区间为 **上一次考试次日至本次考试前**（`[上一场+1, 考试日)`，同年级相邻场依据该生可读同科时间线，与既有「窗口不重复/不跨缺考场补连」同一来源）；**首场考试（同年级无前场）自本学期开始**至考试前。学期起点取作业学期设置 `ws_homework_semester` 的手工行（含考试日的学期；落在学期之间取最近已开始学期，早于所有学期取最早学期）；同学年无手工行时与作业模块同规则按学年日期二分推导（auto）。无任何学期数据时该场窗口不可计算（`window_start`/`submission_rate` 为 null，`insufficient_homework`）。
- `fixed`：既有口径不变——`[max(考试日-window_days, 上一场+1), 考试日)`。单科 homework-students（班主任/教学）与 AI get_homework_correlation 仍为 fixed，不受本变更影响。
- 区间变长后单场窗口可含更多批次，「每窗至少 3 份有效作业」「分母不明批次过半不参与」等门槛与分母规则全部不变。AI 工具 `get_homework_student_subjects` 为本端点薄封装，新增 `window_mode` 参数（默认 between_exams），`window_days` 仅 fixed 模式生效。
