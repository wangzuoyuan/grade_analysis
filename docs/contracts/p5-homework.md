# P5 接口契约：作业批次 / 双向共享 / 预警 / 相关性 / 学期（v1.10，2026-12-25 E2/#25 试卷订正与逐人题单快照；v1.9，2026-12-24 C2/#15 预警窗口统计与相关性移入教研（因果排名取消）；v1.8，2026-12-24 #14 作业改为按内容与批次录入（content 新字段、homework_type 废弃为兼容别名、取消面向教师的种类选择/自动分类/按种类筛选，批次来源 source 为 E2 预留）；v1.7=2026-11-09 PATCH 学科修改补教学域授权校验（原校验引用不存在的 ctx.authorized_subjects 必 500，从未生效）；v1.6=2026-11-05 出勤异常注记扩展到已交行；v1.5=2026-10-27 按天映射跨学科扩展；v1.4=2026-10-26 删除改物理删除 + 按天映射；v1.3=2026-10-25 冲突配对收窄到同作业种类）

依 `docs/planning/03-architecture.md` §4、`05-acceptance.md`（H01–H06）、
ADR-008 与 `docs/baseline/api-diff.md`（B5/D3）起草；表结构沿用 p1-api.md v2 §2.1（R10 已落地，
迁移 0003）。基础约定沿用 p1-api.md §0。

## 0. 核心语义（全端点统一执行，违反即返工）

- **v1.8（2026-12-24 #14）作业按内容与批次录入**：批次新增 `content`（作业内容，可空长
  文本）与 `source`（批次来源，恒非空，默认 `teacher`；E2 订正布置等后续来源经 preview
  请求 `source` 字段扩展，UI 不采集）。**作业种类（homework_type）废弃**：
  - 面向教师的种类选择、自动分类、按种类筛选统计一律取消；`input.kind`（录入模式）
    保留不变，普通保存不弹标签、不调用 AI。
  - 请求侧兼容：preview/PATCH 仍接受 `homework_type`，服务端把它映射为 `content`
    存储（废弃别名）；筛选参数（列表/看板/预警/相关性 `homework_type`）按"批次内容"
    匹配（见 `_effective_content`），旧客户端按旧种类名筛旧批次仍命中。
  - 存储侧：homework_type 列解除 NOT NULL（迁移 0027），新批次恒 NULL，历史批次的
    旧分类值原样保留；**旧分类仅在缺少 content 时作历史说明**（读取口径
    `_effective_content = content or homework_type`）。
  - 响应侧兼容：所有批次对象的 `homework_type` 字段保留且恒为字符串（值 =
    `_effective_content`，即内容或历史种类），新增 `content` 字段（可为 null）；
    新消费方一律读 `content`。
  - 同日同科多份作业靠**批次 ID**（batch_token 幂等键）区别，不再依赖种类；preview
    的 existing_batches 提示不再按种类过滤（同日同科全部 active 批次）。
  - 跨域单账本阻断判定键从"同作业种类"平移到"同内容"（`_effective_content` strip 后
    精确相等，两侧都无内容也视为同一份候选）：同日同学科对侧已有同内容批次 → 422；
    内容不同 = 两份不同作业，放行，preview warnings 另提示教师自行判断。连缺冲突日
    配对（v1.3 口径）同步平移到内容键。
- `subject`（学科）与作业内容分列；同日同科多份作业 = 多个
  assignment（不同 batch_token），绝不合并。
- 应交分母 = assignment.expected_members_json（确认时快照），不是当天班级人数；快照按规则
  扣除 excused 后为有效分母。旧迁移批次按原班级与事件日有效成员恢复名单。
- 状态：submitted/missing/excused。采用例外登记：名单中没有缺交或请假记录的人默认已交；
  旧 unknown 仅作存储兼容，业务读取归一为 submitted，不再向老师展示。反向录入
  （submitted_only/names）在 preview 内把应打名单展开为显式缺交行后覆盖，读取口径不变。
- 连续缺交按收交事件（assignment.assigned_date）排序：submitted 打断连续，excused 跳过。
- 双向共享：assignment 归属一域（data_domain + class_ref_id）；对侧经 **active link + 期满 +
  LinkedStudent 交集 + share_categories 含 current_subject_homework** 才可读/写同一事实（读走
  _queries 同风格的门；写走带 link 校验的端点）。其他教学班/其他学科绝不互见。
- 修订：编辑递增 assignment.revision（乐观锁，旧版改 409）。
- **v1.4（2026-10-26）删除即物理删除**：`DELETE` 直接删除批次与全部逐人行
  （及其衍生的忘带/出勤溯源笔记 `WsStudentNote.source=homework:{id}`），不再写
  `status='revoked'` 撤销记录；删除前有**晚于批次创建的评价/状态编辑 → 409 列
  冲突清单**（防误删护栏与原撤销一致，无强制删除口）。G02 跨域边界不变（整批
  删除仅数据归属域可发起）。列表端点只返回 active 批次——存量 revoked 行保留
  在库但不再下发（不做破坏性迁移）。删除后同日同科同种类可直接重录。
- **v2（G01/G02/G03）跨域共享的事件时点门与写边界**：
  - 读与写统一按 `assignment.assigned_date` 逐批次核验：link active 且 assigned_date 在
    [valid_from, valid_to] 内、assigned_date >= max(valid_from, share_history_from ?? valid_from)、
    双侧成员有效期覆盖 assigned_date（事件时点交集，历史 status 不参与，G07 口径）。
  - 跨域可写成员集 = 上述事件时点授权成员 **∩ 该批次 expected_members_json 快照**；
    不在快照内的人不得经跨域 PATCH 增添记录（快照变更须另行显式修订操作）。
  - 跨域 DELETE 只允许作用于**共享成员的事实**：源域独有成员存在后续编辑冲突时，跨域撤销
    409（错误信息不得反向泄露源域私有学生明细）；整批撤销（status=revoked）仅源域可发起，
    且须对全批次（含非共享成员）做后续依赖检查。
- 全部写路径两段式（preview token → confirm；R4 语义：pending/未过期/成员无漂移/单次消费）；
  同 token 重试不新增数据（batch_token 幂等）。

## 1. 录入（H 版全交台账思想 + T 版智能输入，统一两段式）

### 1.1 `POST /api/v1/homework/preview`（JSON）

- 请求：`{mode, class_id(homeroom)|teaching_class_id(teaching), academic_year_id?, subject, homework_type,
  assigned_date, due_date?, input: {kind: full|names|detailed|submitted_only, names?: [str], rows?: [{name_or_alias,
  status: submitted|missing|excused, evaluation?}], all_submitted?: bool, exceptions?: [{name_or_alias,
  status, evaluation?}]}}`
- 解析（零写入，token 化）：
  - `full`（全交台账）：展开当期应交成员快照为 submitted，再应用 exceptions（明确个人例外）；
    **先解析全批次再应用例外，行顺序不影响结果**（H01）。
  - `names`（交名单）：仅列出的学生为 submitted，**其余应交成员展开为 missing 行**
    （v1.1，2026-10-20：原"其余不写行"在例外登记读取下等于全班已交，与提示文案矛盾，已修正）。
  - `submitted_only`（已交台账，v1.1）：full 的镜像——展开应交成员快照为 missing，再应用
    exceptions 覆盖（裸姓名行 status=submitted；请假等状态行照常）。适用于只记谁交了的场景。
  - `detailed`：逐人行。姓名歧义（同班同名）→ 422 列候选；学号优先消歧。
  - 未列为缺交或请假的应交成员默认已交（full/detailed 语义；submitted_only/names 是
    反向展开，落库后全员有显式行）；不提供 unknown 录入。
  - 同日同科同种类已有批次：preview 返回 `existing_batches: [{assignment_id, batch_token, revision}]`
    提示"编辑既有批次或新建"；**不自动叠加**（H02）。
  - **v1.2（2026-10-24）录入跨侧冲突阻断（单账本）**：`current_subject_homework` 共享开启时，
    对侧关联班（link.subject == 录入学科）**同日同作业种类**已有 active 批次 → preview 直接
    **422** `invalid_scope_param`，details 带 `conflict_batches: [{assignment_id, homework_type,
    assigned_date, side, class_label}]` 与 `conflict_side`；不签发 token，confirm 无从提交。
    confirm 在漂移校验后**复查**同一条件（关掉"preview 后对侧才录"的 TTL 竞态，零写入）。
    同日判定不含 ±1 天；改既有批次（补例外/修订）不受影响；共享关闭时两域互不可见、
    不阻断。
  - **v1.3（2026-10-25）阻断收窄到同种类（用户拍板，同日两份作业的真实案例（匿名））**：同日同学科**不同作业
    种类**（如班主任侧《日常作业》+ 教学侧《周末卷订正》）= 两份不同作业，本来就该各记
    各的，**放行不阻断**（v1.2 会拦下并逼老师「调整收交日期重录」，属误伤）。种类比较取
    strip 后精确相等。文案改为「同种类应为同一份作业，到对侧批次编辑登记；确有两份不同
    作业请用不同作业种类区分」。
- 响应：`{token, expires_at, assignment: {subject, homework_type, assigned_date, expected_members:
  [{person_id, name}], submissions: [{person_id, name, status, evaluation?}], warnings}}`
  （expected_members = 当期有效成员快照；关联班含 LinkedStudent 交集内对侧投影成员——共享批次两侧
  名单一致）。

### 1.2 `POST /api/v1/homework/confirm` `{token}`

- 校验后单事务写入 HomeworkAssignment（batch_token、expected_members_json、status='active'）+
  HomeworkSubmission 逐人行；同 batch_token 重试 → 幂等返回既有结果（不新增）。
- 响应：`{assignment_id, revision, submitted, missing, excused}`。

### 1.3 编辑 / 撤销

- `PATCH /api/v1/homework/assignments/{id}` `{revision, rows?: [...], due_date?, subject?}`：revision 不符 409；
  逐行 upsert submission（唯一键 (assignment_id, person_id)）；行内矛盾（同人同批两种状态）422。
  **v1.7（2026-11-09）学科修改授权**：`subject` 可选——教学域批次只允许改为该教师任教学科
  （与解析出的 ctx.subject 一致），否则 422 `invalid_scope_param`；班主任域批次学科修改不受限
  （本班各学科批次可改科）。修复前该校验引用不存在的 `ctx.authorized_subjects`，教学域带
  subject 的 PATCH 一律 500，校验从未生效。
- `DELETE /api/v1/homework/assignments/{id}`：**物理删除**（2026-10-26）：逐人行、
  批次与 `homework:{id}` 溯源笔记一并删除；其上有**晚于创建的**评价编辑 → 409 列冲突清单；
  否则成功，响应 `status="deleted"`。指标即时重算；对侧详情随之 404。
- `GET /api/v1/homework/assignments/{id}` → 详情（含 submissions 与 expected_members）。
  **两个工作台**展开批次的逐人明细均在前端按姓名拼音升序（同姓再按名字，同名按 person_id），
  全部/缺交/已交等筛选及行编辑沿用同一排序；API 响应顺序不变（后端仍按 person_id 升序）。
  **2026-11-24 注**：班主任侧「作业记录」同步启用（教学侧先行；用户指示班主任侧「姓名按姓氏
  首字母排序」，仅改作业记录模块）。范围仅限逐人明细——班主任「按日合并」的全科透视面板
  （缺交次数降序、同次数按姓名）、后端响应顺序与 AI/MCP 等其他消费方均不变。

## 1.4 请假/出勤异常按天映射（2026-10-26）

当天任何**可见批次**（本域班 + 经作业共享门的关联班批次、仅事件时点授权成员）
上登记的请假（`excused`）与出勤异常（评价含 迟到/没来/早退/旷课/缺课/缺席，
含考勤批次缺勤行）是该生当天的出勤事实，读取时自动映射到当天其他可见批次：

- **请假**：该生当天非考勤批次一律按 `excused`（无条件覆盖，full 台账展开的
  已交行同样翻转——请假了就不可能有已交；认为确已交付应修正请假记录本身）。
  分母扣除、缺交计数剔除、连缺跳过。
- **出勤异常**：该生行补注出勤文本（考勤缺勤行无文本时回退「缺席」）；
  **v1.6（2026-11-05 扩展，用户拍板）不再限于缺交行——已交行同样挂注记**：
  收交状态原样保留（迟到但补交了作业仍算已交，submitted 计数与提交率分子分母
  均不变），仅出勤注记可见（列表 `attendance_ids`/`attendance_count`、详情行
  `attendance` 字段、画像事件评价自动包含）；缺交行维持缺交计数、纯缺交/
  连缺跳过（与同批次缺交+迟到既有口径一致）；行上已有出勤词不重复追加；
  诊断逐科分析/相关性窗口沿用既有规则「出勤/忘带行不进分子分母」（本地
  手填出勤文本早已如此，映射注记同口径）。
- 优先级：请假 > 出勤异常 > 原状态；考勤批次只作映射来源、不作映射目标；
  已删除批次不参与，存量 revoked 批次不参与；作业共享关闭时不跨域映射。
- **跨学科共享（2026-10-27 扩展，用户拍板：其他学科老师不该被冤枉）**：跨域
  事实采集不再限定 link.subject——对侧关联班**任意学科**（尤其考勤批次）登记的
  请假/出勤异常，经 link 成员交集映射到本侧（班主任考勤记请假 → 教学侧物理
  批次同样显示请假免交，反向同理）；仍只摘取出勤事实本身（excused/出勤词/
  考勤缺勤行），对侧作业内容、名单、计数一律不外泄；作业共享关闭时依旧不跨域。
- **读取即映射、零数据迁移**，历史记录同样生效。单一实现
  `_day_exception_flags`（按天聚合事实）+ `_adjusted_submission`（临时行修正，
  绝不写库），消费方：列表项计数与 `*_ids` 数组、批次详情、看板聚合、
  confirm/patch 回执、preview 展示装饰（附提示语）、学生事件流/画像连缺、
  预警 missing_count、相关性提交率、逐科作业分析（诊断 features/attention
  经事件加载器自动继承），前端天级透视与胶囊由列表 id 数组自动跟随。

## 2. 读取 / 看板

- `GET /api/v1/homework/assignments?mode=&class_id|teaching_class_id=&academic_year_id=&subject?
  &homework_type?&from_date?&to_date?` → 分页列表（含 revision/status/submitted_count/missing_count/
  submission_rate|null 分母标注 `rate_unavailable: true`）。
- `GET /api/v1/homework/dashboard?mode=&class_id|teaching_class_id=&group_by=day|week|month` → 按期聚合：
  `{groups: [{label, assignments, submitted, missing, expected_count, rate?, rate_unavailable?}]}`
  （v2：expected_count 必须返回组内批次应交快照的真实合计；不可计算时明确标注，不得恒 0 误导）。
- 学生维度（画像页消费）：`GET /api/v1/homework/students/{person_id}?mode=` → 该生事件流
  `{events: [{assignment_id, assigned_date, subject, homework_type, status, evaluation?,
  data_domain?}], streaks: {current_missing_streak: int, longest_missing_streak},
  conflicts?: [{date, subject, batches: [{assignment_id, homework_type, data_domain, status}]}]}`。
  - **v1.2（2026-10-24）单账本口径**：`data_domain` 标批次归属域，与当前工作台不同 =
    跨域共享行（前端标「班主任侧/教学侧」）。`conflicts` 列两侧同日同学科登记打架
    （一侧 missing + 另一侧 submitted）的冲突日——该天连缺**已按已交处理**、缺交行
    不进计数，单列供人工核实修正其中一侧。
  - **v1.3（2026-10-25）冲突配对收窄到同作业种类**：只有**同种类**跨域一侧缺交、另一侧
    已交才算「同一份作业记岔了」（冲突日）；**不同种类 = 同日两份不同作业**，缺交照实
    进 missing_count/recent_missing、不判冲突、无琥珀提示（v1.2 会把真缺交按已交藏起来）。
    当天既有冲突对又有未被解释的真实缺交 → 该天按缺交处理、不列冲突日（真实缺交优先
    如实计数；冲突对两行保留在明细中人工核对）。存量数据无需迁移：两名涉事学生（匿名）
    2026-09-23《日常作业》缺交在新口径下自动回归真实缺交。

## 3. 预警时间轴（H03 红线）

- `GET /api/v1/homework/warnings?mode=&class_id|teaching_class_id=&min_missing=2&subject?` →
  `{students: [{person_id, name, missing_count, current_streak, streak_basis: 'events'|'legacy_events',
  recent_missing: [{assigned_date, subject, homework_type}], conflicts?: [{date, subject}]}]}`。
- 连续缺交按天口径（与画像端点 streaks 同一实现）：同日多批次先合并成天（任一缺交该天计 1、
  已交清零停止、请假/出勤异常跳过）；**v1.2（2026-10-24）起跨域合并——班主任按学科、
  教学按天单线（不分作业种类），同一学科两域批次（行政班 + 关联教学班）并成一条线，
  events 与批次轴取并集**；**v1.3（2026-10-25）起冲突日按（域, 作业种类）配对**：同日同学科
  **同种类**一侧缺交 + 另一侧已交 = **冲突日**：按已交处理（打断连缺）、该缺交行不进
  missing_count/recent_missing、单列 `conflicts: [{date, subject}]` 返回；不同种类 = 两份
  不同作业，缺交照实计数、不判冲突；同域内同天混合（如卷一已交+卷二缺交）不算冲突、
  维持 missing；两侧都缺 = missing。
  迁移的仅缺交历史批次无 expected_members 快照时，班主任线按旧版班级级日期轴计算
  （basis='legacy_events'）。
- 仅缺交历史批次（无分母）的学生照常列出缺交计数（事件维度），但 submission_rate 类指标不计算。
- 日维度统计与事件维度预警分别标注口径（响应字段 `basis`）。
- **v1.9（C2/#15）近 7/30 天窗口统计**：每个学生并列 `recent_7d` / `recent_30d` =
  `{days, missing_count, opportunities, missing_rate, last_record_date, registered}` 与响应级
  `window_note`。按批口径（每份应交作业一次机会），窗口以最新批次日期为基准回溯（含当日）；
  机会数（分母）与提交率分母同一口径——请假、忘带、出勤异常行不计入分子分母，冲突日批次按
  已交处理仍计一次机会；缺交数沿用冲突日剔除后的纯缺交行（与全期 `missing_count` 同口径）。
  **无登记与零缺交分开**：`opportunities=0`（窗口内无应交批次，含退班学生不在新批次快照的
  情形）→ `registered=false`、`missing_rate=null`，绝不当作全交（空周不作全交）；零缺交 =
  `registered=true` 且 `missing_rate=0.0`。次数与比例并列展示：次数增多时比例可能降低。

## 4. 相关性（成绩 × 作业，Pearson 公共实现 + 两域口径）

- `GET /api/v1/homework/correlation?mode=&class_id|teaching_class_id=&subject=&homework_type?
  &exam_name=`（v2/G08：成绩侧必须复用 P3 统一可读事实查询 readable_facts——含 H-only/T-only
  投影与冲突规则，不得直连本域 facts 致使合法投影样本丢失）：
  - homeroom 口径：Y = 指定 total_type 总分排名（参数 total_type，默认主三门）；X = 作业提交率
    （分母不可用的批次剔除并 warnings 注明）。
  - teaching 口径：Y = 该科 exam 单科班级内名次；X 同上。
  - 响应：`{pairs: [{person_id, name, x, y}], n, r, direction('submit_up_rank_up'|'submit_up_rank_down'),
  caveats: [str]}`；n<5 或零方差 → `r: null, caveats 注明不可计算`；绝不表述为因果。

## 5. 学期管理（H06）

- `GET /api/v1/homework/semesters?academic_year_id=` → `{semesters: [{id, name, start_date, end_date,
  is_current}], auto: bool}`（auto = 按日期自动推算模式，H 版语义）。
- `POST /api/v1/homework/semesters` `{academic_year_id, name, start_date, end_date}`：重叠/同名 422。
- `PUT /api/v1/homework/semesters/{id}`：手工改日期；auto 模式下改过即转手工（保留可回自动）。
- `POST /api/v1/homework/semesters/{id}/restore-auto`：回自动模式（手工日期丢弃前 preview diff）。
- `PUT /api/v1/homework/semesters/{id}/current`：设当前；重复设同一条 → 422（不 500）。
- 前端在设当前成功后，必须立即把班主任与教学两个工作台的筛选记忆同步到返回的
  `academic_year_id`，清空旧学期与跨学年班级/教学班选择并作废在途范围请求；不得依赖
  仪表盘挂载后的纠偏。设置页顶部的学年下拉仅切换本页浏览，不改变全局当前学期。
- 学期表：新表 `ws_homework_semester`（迁移 0005，与 p4 迁移合并发布：`id, academic_year_id FK,
  name, start_date, end_date, is_current, mode('auto'|'manual'), created_at, updated_at`，唯一键
  (academic_year_id, name)）。

## 6. 验收映射

H01（全交+个人例外、两种行顺序一致、同人同批唯一、矛盾拒绝）→ §1.1 解析测试；
H02（重试同批次不增、同日两份不合并）→ §1.2 batch_token 幂等 + existing_batches 测试；
H03（仅缺交历史/名单改变/未知状态）→ §2/§3 分母与 streak 测试；
H04（关联班从任一侧修改物理作业，双方同一规范事实；并发 revision 冲突明确）→ 共享读写 + 乐观锁测试；
H05（换号后按人聚合，历史跟人，身份展开不越域）→ 学生事件流按 person 聚合测试（配 P4 alias 链）；
H06（学期自动/手工/重复编辑 4xx）→ §5 测试。

## 7. 前端（P5-FE 波次）

- `/homeroom/homework` 与 `/teaching/homework`：录入（智能输入框 + 全交/交名单/明细三模式 + 例外；
  智能输入支持「已交：名单」/「学科 已交：名单」反向行——列出的记已交、其余记缺交，
  交名单模式同口径）、批次列表（rate/无法计算标注）、撤销冲突展示。
- 预警时间轴页（events 口径标注）；**v1.9（C2/#15）起逐人作业与成绩分析（个人纵向）与
  班级横向分层相关统一移入教研页「作业相关分析」页签按需展开**（切到页签才发请求）；
  教学成绩页保留「前往作业相关分析」直达入口，日常页保留逐场明细；预警名单学生条目展示
  近 7/30 天窗口统计（次数/机会数/比例/最近记录日期，无登记不当作全交）。
  新页面遵循 [逐人契约](student-homework-analysis.md)。
- 学期设置卡（自动/手工切换、重复编辑错误提示）。
- 沿用 P2/P3/P4 组件与风格；旧 /homework 系列页迁移替换。

## 8. 试卷订正与逐人题单快照（v1.10，E2 / #25，迁移 0032）

- **来源字段约定（供 E3 / #26 复用）**：`homework_assignment` 新增可空/默认值列
  `source_paper_version_id`（与 E3 共用，不建表级 FK）、`source_exam_event_id`、
  `source_exam_name`、`source_exam_date`、`correction_mode`（`personal_loss` /
  `selected_units` / `full_paper` / `manual`）、`source_paper_revision`、
  `source_paper_version_no`、`source_paper_variant`、`source_data_fingerprint`、
  `source_unit_ids_json`、`source_include_zero_loss`。旧批次全为空/默认，行为不变。
  是否为订正批次仅凭明确的 `source='correction'` 或 `correction_mode` 判定；普通练习
  即使关联了往期 `source_paper_version_id`，也不视为订正或从考前作业窗口排除。
- **两张快照子表**：
  - `ws_homework_correction_item`：逐人逐题冻结布置时的得分/满分/失分/作答/参考答案/考点/
    页码/修订号，以及独立于收交状态的 `correction_status`（`pending`/`corrected`/`still_wrong`）、
    `is_active` 与 `removed_at_revision`。
  - `ws_homework_correction_revision`：保存创建（`created`）与重新核分同步
    （`synced_regrade`）的完整快照、差异摘要、原始布置范围（`scope_mode` /
    `scope_identity_ids`）及因核分移出应交名单学生的移出前状态（`removed_expected_students`）。
- **核心端点**（全部严守教学域本班本科归属，跨域/他班/他科一律 404）：
  - `GET /api/v1/homework/correction/papers?teaching_class_id=&academic_year_id=&subject=`：
    返回本班已导入的试卷版本、可分配题目与既有订正批次。
  - `POST /api/v1/homework/correction/preview`：复用 E1 `preview_paper_loss_lists`，
    零写入预览批次内容、来源版本、应交名单、逐人题单和排除原因（`personal_loss` 默认排除
    无失分题者，且布置日已离班学生不进入应交名单）；普通无明细订正继续走
    `POST /homework/preview`（传 `source='correction'`、`correction_mode='manual'` 和可选
    `source_exam_event_id` / `source_exam_name` / `source_exam_date`）。
  - `POST /api/v1/homework/correction/preview/{token}/cancel`：取消未确认预览（零写入）。
  - `POST /api/v1/homework/correction/confirm`：单事务原子创建**唯一**订正批次；同 token
    重复点击/超时重试幂等回放；并发改分（`revision_counter` 或 `data_fingerprint` 变化）
    与预览后转班/布置日班籍变化一律 409 拒绝。
  - `GET / PATCH /api/v1/homework/assignments/{id}/students/{person_id}/correction-items`：
    查看冻结题单并独立更新逐题改对状态（数据库条件更新 `revision` 原子乐观锁；省略
    `correction_note` 保留原备注，显式传 `null` 才清空），绝不修改
    `homework_submission.submission_status` 或原考试成绩（`ws_paper_item_score` /
    `score_fact`）。已因重新核分移出应交名单的历史学生返回
    `submission_status='removed'`、`in_expected_members=false`、`removed_from_expected=true`
    及 `historical_submission_status`，绝不误显示为默认已交；归档题单与修订历史仍允许查看
    （`has_correction_items=true`），且 `GET /homework/assignments/{id}` 仅向归属教学班额外返回
    只读的 `removed_correction_students` 列表（不计入应交人数、提交率分母和可编辑 `submissions`）。
  - `POST /api/v1/homework/assignments/{id}/correction-sync/preview` 与
    `/correction-sync/confirm`：重新核分后对比增删与分值差异（基于 `expected_members_json`
    与活跃题单共同识别存量学生，避免 `include_zero_loss=true` 的 0 题全对生误报新增；
    对 `selected_units` 中已切为子项计分的 `group:<key>` 自动展开为对应子题并返回
    `reconciled_units`）；新增应交者严格校验订正布置日班籍，预览→确认间成员变化返回 409；
    教师确认才递增快照版本，保留历史移出题目（`is_active=0`）、存活题目的逐题改对状态与
    已交/请假/已编辑提交状态。
- **撤销与删改保护**：刚创建的订正批次未有编辑时可物理删除并清理子表（不动原成绩）；
  一旦已有逐题改对状态/备注或已执行核分同步，DELETE 返回 409 冲突清单。
- **考后订正不混入本场考前作业**：`homework_correlation`、`diagnosis/correlation` 与
  `diagnosis/homework-students` 统一通过 `is_post_exam_correction_for` / `matches_exam_meta`
  排除与当前目标考试关联的考后订正批次（上一场考后订正在下一场考前窗口仍正常计入）。
