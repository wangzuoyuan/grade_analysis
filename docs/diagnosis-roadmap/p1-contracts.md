# P1 诊断特征层接口契约（主控定稿，Wave B 各任务的唯一依据）

本文件由主控（ZCode / GLM-5.3）在 Wave B 派发前定稿。**五个任务并行开发，接口以本契约为准；契约即接口冻结，实现中发现契约不可行须在交付说明中列出，不得私自变更接口形状。**

## 0. 通用规则（全部任务适用）

1. 计算语义一律复用 `backend/app/analysis/definitions.py`（P0-A1 共享定义）：名次解析 `resolve_year_rank`、进退步 `progress_issue`、波动 `volatility_issue`、偏科 `subject_weakness_subjects`、段位 `band_flags/band_issues`、分箱 `percentile_bin/rank_bin`。禁止在诊断模块内重新实现任何已有共享定义。
2. 作用域隔离：所有服务函数接收已解析的 scope（复用 `app/api/chat_tools.py` 的 `resolve_scope_snapshot` 同源机制或其等价物）。班主任域=本班全科+总分；教学域=仅任教学科。缺总体指标时输出 `status: "not_computable"` 与原因，**绝不跨域取数**。
3. 缺失纪律（与 P0-A1 一致）：缺考不转 0、不进分母、不残留上次值；任何指标缺输入→该指标 `null` + `missing_reason`，聚合层如实标注有效样本数。
   - **score=NULL 行的残留指标一律不取**（2026-09-29）：缺考行内残留的名次/百分位/等级分绝不冒充成绩；当前水平 main3 增加专属 `missing_reason=main3_absent`（区别于 rank_missing=有分无名次）。
   - **连续进步跨缺考保留**（用户 2026-09-29 裁决）：缺考场次不进名次序列（本就跳过），300→200→缺考→100 判「连续进步 2 次」——缺考跳过、连击延续是产品口径，回归测试 test_wave_e_review_fixes 已钉死，改动须先过用户。
   - B3 学生分解 2026-09-29 增补 `totals` 全口径名次变化（主三门/五门/3+3 各读各的，教研结局聚合按所选 metric 取用；`main3` 既有键保留兼容）。
4. 作业口径：沿用既有例外登记语义与按天连缺算法（班主任按学科、教学不分作业种类）；无有效批次/分母未知→不给提交率，只给计数类特征。
5. 所有输出携带 `calc_version: "p1-v1"`；阈值常量集中在 `backend/app/diagnosis/thresholds.py`（本契约新建），命名与默认值见 §4，改动阈值不改版本号。
6. 测试一律合成姓名（沿用 tests 现有合成风格）；真实数据只允许主控冒烟使用。
7. 时间窗口（天）一律按自然日回溯，窗口边界含当日；「考前」窗口不含考后作业（P2 用，本波仅预留字段）。

## 1. 文件归属（并行边界，越界即违规）

| 任务 | 独占文件 | 附带测试 |
|---|---|---|
| B1 特征层 | `app/diagnosis/__init__.py`、`app/diagnosis/thresholds.py`、`app/diagnosis/features.py`、`app/diagnosis/router.py`、`app/api/__init__.py`（仅追加 include 一行） | `backend/tests/v1/test_p1_b1_features.py` |
| B2 类型引擎 | `app/diagnosis/types.py`、`app/diagnosis/types_router.py`、`app/api/__init__.py`（仅追加 include 一行） | `backend/tests/v1/test_p1_b2_types.py` |
| B3 变化分解 | `app/diagnosis/changes.py`、`app/diagnosis/changes_router.py`、`app/api/__init__.py`（仅追加 include 一行） | `backend/tests/v1/test_p1_b3_changes.py` |
| B4 纵向切片 | `frontend/src/components/student/DiagnosisCard.tsx`、`frontend/src/app/homeroom/page.tsx` 与学生页装配点、`app/api/chat_tools.py`（仅新增 1 个 WsToolSpec） | `frontend/tests/diagnosis-card.test.mjs`、`backend/tests/v1/test_p1_b4_tool.py` |
| B5 旧判定收编 | `app/chat/tools.py`（仅判定逻辑段） | 既有测试调整 + `backend/tests/test_chat_tools_union.py` 补例 |

`app/api/__init__.py` 会被 B1/B2/B3 各追加一行 include —— 预期合并时相邻行冲突由主控解决，各任务自行运行全量测试时其余两行的缺失不影响自身。

## 2. B1 特征层：`features.py` 与端点

服务函数（B2/B3/B4 依赖此签名，冻结）：

```python
def student_features(db, scope, person_id: int, academic_year_id: int) -> dict
def class_features(db, scope, academic_year_id: int) -> dict  # 每生 features 的列表 + 班级级汇总
```

`HTTP`：`GET /api/v1/{mode 域前缀}/diagnosis/features?person_id=&academic_year_id=`（域前缀与现有 v1 路由一致：homeroom / teaching）。

返回 JSON（单生）：

```jsonc
{
  "person_id": 9, "calc_version": "p1-v1",
  "indicators": {
    "current_level": {          // 当前水平（最近一场有数据考试）
      "exam_name": "…", "as_of": "2026-05-01",
      "main3": {"rank": 123, "percentile": 0.21, "basis": "school", "missing_reason": null},
      "subjects": [{"subject": "语文", "percentile": 0.34, "grade_score": null}],
      "bands": {"high_score": false, "critical": false, "weak": false}
    },
    "trend": {                   // 趋势（学年内）
      // rank_change = 本次名次 − 上次名次（路线图全局规则：负值 = 名次数值变小 = 相对位置上升）
      "last_change": {"from": "…", "to": "…", "rank_change": -12},
      "direction_recent": "进步|退步|持平|数据不足",   // 近 2-3 次
      "streak": {"kind": "进步|退步|null", "count": 2},
      "long_term": "上升|下降|平稳|数据不足",
      "valid_exam_count": 5
    },
    "stability": {               // 稳定性（主三门百分位）
      "window_n": 5, "statistic": "range",     // 极差；版本化常量
      "value": 0.18, "label": "稳定|中等波动|高波动|数据不足",
      "min_points": 3
    },
    "imbalance": {               // 偏科（同场可比）
      // diff_pct_point = 单科百分位 − 总体百分位（百分点）；正值 = 该科弱于总体（路线图公式）
      "subjects": [{"subject": "英语", "diff_pct_point": 22.0, "consecutive_exams": 3}],
      "severe": ["英语"]         // 复用 subject_weakness_subjects 口径
    },
    "homework_behavior": {       // 作业行为（7/30 天窗口）
      "missing_7d": 2, "missing_30d": 5,
      "current_streak_days": 3,  // 按天连缺（复用既有算法）
      "trend": "恶化|改善|持平|无数据",
      "forgot_30d": 1, "negative_notes_30d": 0,
      "missing_by_subject": {"数学": 3}
    },
    "teacher_attention": {       // 教师关注（follow_up/note 域内）
      "last_contact": {"kind": "谈话|家访|家长沟通|null", "days_ago": 12},
      "open_follow_ups": 1, "done_follow_ups_30d": 2
    }
  },
  "data_quality": {"valid_exam_count": 5, "notes": []}
}
```

实现要点：`current_level.main3` 名次走 `resolve_year_rank`；百分位与名次同点输出；`subjects.grade_score` 仅选考等级分；`homework_behavior` 从既有作业服务/查询取数，不改作业代码；`teacher_attention` 从 `follow_up`/`student_note` 读，空数据如实输出 null。

## 3. B2 类型引擎：`types.py`

```python
def classify_student(features: dict) -> dict   # 输入= B1 单生 features JSON
```

`HTTP`：`GET /api/v1/{域}/diagnosis/types?person_id=&academic_year_id=`。

输出：

```jsonc
{
  "person_id": 9, "calc_version": "p1-v1",
  "main_type": "持续进步型",           // 或 null（数据不足不强行归类）
  "secondary_tags": ["作业风险"],
  "evidence": [{"type": "持续进步型", "basis": "近 3 场主三门名次 -12/-15/-9，连续进步 3 次"},
               {"type": "作业风险", "basis": "近 30 天缺交 5 次，当前连缺 3 天"}],
  "classification_status": "classified|insufficient_data"
}
```

11 类型判定规则（输入全为 B1 字段；阈值见 §4；规则按序首个命中为主类型，其余命中为次标签）：

1. **稳定优秀型**：最近一场 `bands.high_score=true` 且 `stability.label∈{稳定}` 且无严重偏科且近 3 次 `direction_recent≠退步`
2. **高位波动型**：`bands.high_score=true` 且 `stability.label=高波动`
3. **持续进步型**：`trend.streak.kind=进步` 且 `streak.count≥2`
4. **短期下滑型**：`direction_recent=退步` 且 `streak.count<2`
5. **持续下滑型**：`trend.streak.kind=退步` 且 `streak.count≥2`
6. **稳定临界型**：`bands.critical=true` 且 `stability.label=稳定` 且 `direction_recent∈{持平,数据不足}`
7. **临界上升型**：`bands.critical=true` 且 `direction_recent=进步`
8. **临界下滑型**：`bands.critical=true` 且 `direction_recent=退步`
9. **明显偏科型**：`imbalance.severe` 非空（连续 ≥2 场）
10. **作业风险型**（仅次标签或数据充分可主）：`homework_behavior.missing_30d≥3` 或 `current_streak_days≥2`——描述已观察到的作业异常，**不预测成绩**
11. **综合风险型**：命中≥2 个风险面（{5,8}∪`bands.weak`∪`imbalance.severe`∪作业风险）

顺序：3/4/5（趋势类）→ 1/2（高位类）→ 6/7/8（临界类）→ 9 → 11 → 10；`valid_exam_count<2` → `insufficient_data`。规则可解释：每条 evidence 必须引用具体 B1 字段值。

## 4. 阈值常量（`diagnosis/thresholds.py`，B1 建、B2/B3 import）

```python
STABILITY_WINDOW_N = 5            # 稳定性窗口场次
STABILITY_MIN_POINTS = 3
STABILITY_RANGE_LABELS = ((0.10, "稳定"), (0.25, "中等波动"))  # 极差>0.25→高波动
TREND_DIRECTION_MIN_CHANGE = 80   # 最近三次相邻考试的名次净变化默认阈值；回看名次同口径
TREND_STREAK_MIN_CHANGE = 50      # 连续进退步要求每次相邻考试均达到的默认阈值
HOMEWORK_RISK_30D = 3             # 30 天缺交次数阈值
HOMEWORK_RISK_STREAK_DAYS = 2     # 当前连缺天数阈值
IMBALANCE_MIN_CONSECUTIVE = 2     # 偏科连续场数
CHANGE_DECOMPOSITION_TOP_N = 3    # B3 主要变化科目数
CLASS_GROUP_MIN_SIZE = 3          # B3 班级分组最小样本
```

以上两个名次阈值可在全局设置中分别调整，持久化于 `diagnosis_threshold_config`；未配置时使用 80/50。诊断特征、学生类型、关注回看与教研名次三段统计读取同一配置。百分点和等级分展示阈值仍分别为 5 和 3。

## 5. B3 变化分解：`changes.py`

```python
def student_change decomposition(db, scope, person_id, from_exam, to_exam) -> dict
def class_change_decomposition(db, scope, from_exam, to_exam) -> dict
```

`HTTP`：`GET /api/v1/{域}/diagnosis/changes/student?person_id=&from_exam=&to_exam=`；`GET /api/v1/{域}/diagnosis/changes/class?from_exam=&to_exam=`。

学生分解：按相同考试对列出各科 `percentile_change`（百分点，本次−上次，**负值=相对位置上升**，文案必须带方向解释）、主三门名次变化、等级分变化；输出 `top_movers`（|变化| 前 N 科）+ 每科缺失说明；禁止因果断言字段。

班级分解：固定可比集合=两场都有效的学生交集；按基期 `percentile_bin`/学校段位分组；组内输出可加指标（总分变化均值）与名次类指标的**仅变化描述**（不做贡献分解）；每组可下钻学生名单（`person_id` 列表，前端再取详情）；显式 `excluded` 计数（缺考/转入/转出）与 `comparable_n`。

## 6. B4 纵向切片：三处同源

同一数据源 = B1/B2 的 HTTP 端点。

1. 前端学生页新卡 `DiagnosisCard`：主类型+次标签+证据+六类指标摘要（数据不足如实显示），风格随现有学生档案卡。
2. 班主任首页卡片：班级 `types` 分布 top + 优先关注（综合风险/持续下滑/临界下滑前若干，附 evidence 一句）。
3. AI 工具：`app/api/chat_tools.py` 新增 `WsToolSpec` `get_diagnosis_summary`（参数：person_id 可选、academic_year_id 可选；返回单生或班级汇总；描述写明只读与口径版本）。**新工具会自动进入 MCP 目录（P0-A2 的注册表机制）——测试需断言 MCP 目录含第 25 个工具且同名同源。**

前端契约测试沿用 `readFileSync+assert` 模式；后端测试断言「学生页端点、首页端点、AI 工具」三者对同一 person_id 返回的 features/types 数据**逐字段一致**。

## 7. B5 旧判定收编：`app/chat/tools.py`

范围仅限判定逻辑：`classify_trend`（约 :895）、focus_list 的 999999 哨兵（约 :668）、band-trend 同型计数（约 :1162 起）——改为委托 `app/analysis/definitions.py` 的共享实现，保持函数对外行为与返回结构不变（数值口径已是同源，本次收编代码路径）；既有测试全部保持通过，另在 `test_chat_tools_union.py` 补「旧工具判定=definitions 直算」等价测试。禁止改 `app/api/chat_tools.py` 与 `mcp_server.py`。

## 8. 交付与门禁（各任务相同）

- 工作树内全量 `backend/tests -q` 通过（B4 另加前端 `npm run test:ui`）；新增测试覆盖：缺考、缺科、百分位方向与单位、同分、跨学年、范围隔离（教学域不读全科）、稀疏历史。
- 提交信息 `feat(p1-bN): <摘要>`；返回 TaskResult（同 Wave A 结构）。
- 本契约文件路径：`docs/diagnosis-roadmap/p1-contracts.md`；实现与契约的任何偏差写入 `interfaceImpacts`。


## 9. Wave B 合并裁决（主控 2026-09-29）

- `rank_change`（trend.last_change）导出符号 = 本次−上次（负=进步），内部计算保持共享口径（上次−本次）不变——features.py 已按此实现。
- `diff_pct_point` = 单科百分位 − 总体百分位（正值=该科更弱），B1 实现与路线图公式一致；§2 示例原 -22.0 系主控笔误，已改为 +22.0。
- B2 types 端点已接线 B1.student_features（临时最小提取器删除）；scope 双载体（WorkspaceContext / 快照 dict）经 _ScopeShim 等价（as_of 字符串自动转 date），与 changes.py 先例一致。
- B4 班级路径 classify 入参修正为 row.features（wrapper 形状），兼容裸 dict。

## 10. A5 事实化修订（Issue #7，2026-12-24）

§3 的 11 类型规则与 §6 的「唯一主类型 + 类型优先级」自本节起由**可查证的事实**取代；§3 的响应字段保留为兼容投影，旧筛选继续可用。§3、§6 原文仅作历史记录。

### 10.1 输出：`facts` 为唯一判定输出

```jsonc
{
  "person_id": 9, "calc_version": "p1-v1", "rules_version": "facts-v1",
  "facts": [                                 // 可并列；按（学生、事实码、事件、指标、窗口、来源）去重
    {"code": "sustained_decline", "kind": "change", "label": "持续下降", "direction": "退步",
     "detail": "连续 2 场相邻考试主三门名次下降（250→330→410，每次下降 ≥50 名）",
     "metric": "total:主三门", "event": "2025期中", "window": "recent_5_points",
     "source": "score_fact", "rules_version": "facts-v1",
     "evidence": {"ranks": [250, 330, 410], "comparisons": [/* 只含连续后缀的逐次比较，每项带 rank_column */],
                  "consecutive_streak": 2, "spans_gap": false, "rank_column": "xueji_rank", "rank_column_excluded": []},
     "thresholds": {"streak_rank_change": 50, "direction_rank_change": 80},
     "legacy_types": ["持续下滑型"], "key": "<去重键摘要前 16 位>"}
  ],
  "legacy_types": ["持续下滑型", "临界下滑型", "综合风险型", "作业风险型"],  // 旧筛选兼容口径（含综合风险型）
  "main_type": "持续下滑型", "secondary_tags": ["作业风险型"],           // 兼容投影；综合风险型与派生重复类型不出现
  "evidence": [{"type": "持续下滑型", "basis": "<支撑该历史类型的事实句>"}],
  "classification_status": "classified|insufficient_data|not_computable",
  "thresholds": { /* 当前生效阈值快照，见 rule_thresholds */ },
  "evidence_counts": { /* 有效考试、趋势有效点、相邻有效比较、其中隔着无有效名次考试的比较、连续考试连击、稳定性有效点与反转次数、名次取值列（rank_column / rank_column_label / rank_column_switched / rank_column_note） */ }
}
```

- `kind` ∈ `position / change / span / relative / homework`；`code` 为稳定键：`position_high|position_critical|position_weak`、`sustained_progress|progress|recovery`、`short_term_decline|sustained_decline`、`stable|volatile`、`relative_weakness`、`homework_missing_30d|homework_streak`。
- 同一（事件、指标、窗口、来源）至多一条变化事实：持续与短期互斥、进步与下降互斥，方向单列在 `direction`。
- **事实码进去重键**：段位阈值重叠时同一场可同时命中两个段位（如临界 400–500、薄弱 ≥450，第 480 名），两条位置事实的事件、指标、窗口、来源完全相同，须都保留（位置事实的 `evidence.band` 标明命中的段位）；薄弱段位置仍是历史口径「综合风险型」的一个风险面。
- `calc_version`（口径形状）与 `rules_version`（判定规则）分开：口径形状不变、规则变则仅 `rules_version` 变。
- 有效考试 < 2 场 → `insufficient_data`：位置事实照常给（单场只显示本场位置），不判趋势/稳定性/相对弱科。

### 10.2 判定口径（取代 §3 的 11 条规则）

1. **百分比定点**：百分位的比较与相减一律先 `definitions.percentile_fixed`（0–1 口径 4 位小数 = 0.01 个百分点）。相对弱科 = 单科年级百分位 − 主三门年级百分位 ≥ `SUBJECT_WEAKNESS_PCT_DIFF`（20 个百分点：20.00 判、19.99 不判），两侧须同为年级百分位（等级分不与百分比相减），且同科连续 ≥ `IMBALANCE_MIN_CONSECUTIVE` 场；单场只展示本场差距。跨度事实直接复用 B1 的 `stability.span_pct_point`（百分点定点值），不再把 0–1 的跨度换算后二次定点。
2. **相邻有效比较 ≠ 连续考试**：`trend.streak` = 相邻有效比较连击（语义不变）；`trend.consecutive_streak` = 连续考试连击（两次有效成绩之间隔着缺考/未导入/名次不可得的考试即断开，`adjacent_changes[].consecutive/gap_exams` 逐次标注）。只有 `consecutive_streak.count ≥ 2` 才写「连续 N 场进步/下降」，且事实句、`evidence.ranks` 与 `evidence.comparisons` **只取连续后缀**（500→缺考→400→300→200 的连续进步只写 400→300→200；`evidence.streak_adjacent_valid` 仍如实记相邻有效比较连击 3）；跨缺考的连击写「相邻 N 次有效比较…其中 M 次之间隔着该生无有效名次的考试（缺考、未导入或名次不可得），不构成连续场次」。「恢复」事实（由降转升）的正文与证据同取前一次下降 + 最近一次进步两段，`spans_gap` 据此计算（第三轮审核 P2）。
3. **名次比较锁定同一排名列**：`resolve_year_rank` 逐场选列（学籍=1 或未采集：学籍排名优先、缺则年级排名；学籍非 1 只认年级排名），逐场解析的值直接相减会跨参照群体（学籍排名 310 对年级排名 440，进步被写成下降）。名次序列（趋势、极差、波动）进入比较窗口**之前**先由 `definitions.lock_rank_column` 锁定一列：锁定列必须是最近一个有效点上可用的列（最近一场一定在序列里）；候选列中取窗口内有效点最多的一列；并列按 `year_rank_columns` 的优先序。**所有入口共用同一选列窗口**（`EVIDENCE_WINDOW_N`）：诊断趋势、`data_quality` 备注与 v1 重点关注名单都按「最近 5 个有效点」选列（第三轮审核 P1：按全年选列会在两列点数不同时选出另一列，同一学生同一场在两处方向相反）；极差、波动、稳定优秀与有效考试数覆盖全年时，在锁定列上按 `sequence` 单独扩展历史。窗口内所有点只取这一列，方向、连续性、首末差与事实证据都基于同一份序列。`trend.rank_column` / `rank_column_label`（`xueji_rank` 学籍排名、`grade_rank` 年级排名，与学籍档案趋势的取值列标识一致）、`rank_column_switched`（锁定的不是该生默认优先列）、`rank_column_excluded`（只有另一列名次而未进序列的考试）；`adjacent_changes[].rank_column`、`last_change.rank_column` 同标；位置是单场事实不相减，`current_level.main3.rank_column / rank_column_label` 标明本场取自哪一列。`evidence_counts.rank_column_note` 是给界面的一句话说明：有场次因只有另一列名次未参与时点名是哪几场，否则只在偏离默认优先列时说明按哪一列比较。
4. **极差只描述跨度**：`stability.span_pct_point` 仅描述跨度；判「波动」须极差达阈值且出现方向反转（`reversal_count ≥ VOLATILITY_MIN_REVERSALS`，相邻两段各 ≥ `VOLATILITY_MIN_SWING_PCT`）。单调序列（如 340→260→180）只判进步、不判波动；无反转的大跨度输出 `stability.label = "单向变化"`。
5. **位置与方向分列**：高分段/临界段/薄弱段是位置事实，本场有名次即输出（单场第 50 → 只显示本场位置，不判稳定/严重偏科）；进步/下降是变化事实，另列。位置事实正文按本场实际取值列描述（`主三门学籍排名第 X 名` / `主三门年级排名第 X 名`），旧数据没有列标识时写 `主三门名次第 X 名`，与 `evidence.rank_column` 一致（第三轮审核 P2）。
6. **作业事实**不依赖考试数：`missing_30d ≥ HOMEWORK_RISK_30D`、`current_streak_days ≥ HOMEWORK_RISK_STREAK_DAYS` 各成一条，与其他事实并列。
7. **不再自动升级**：取消综合风险型升级、类型优先级排序与唯一主类型；仅凭极差、单次结果或重复事实不升级。

### 10.3 旧筛选兼容

11 个历史类型名继续作为筛选口径（`legacy_types` 任一命中即入选）：关注回看 `focus:` / `current-focus:` 队列、教研 `type:` 队列、`focus.PROBLEMS` 全部保留。「综合风险型」只在这里保留（≥2 个风险面），不进入任何标签。

### 10.4 阈值常量补充（§4 续）

```python
RULES_VERSION = "facts-v1"            # 事实规则版本（与 calc_version 分开）
EVIDENCE_WINDOW_N = 5                # 趋势/稳定性统一比较窗口：最近 5 个有效点（至多 4 次相邻有效比较）
VOLATILITY_MIN_REVERSALS = 1         # 判「波动」所需方向反转次数
VOLATILITY_MIN_SWING_PCT = 0.05      # 百分位反转的幅度证据：相邻两段各 ≥5 个百分点
VOLATILITY_MIN_SWING_RANK = 50       # v1 重点关注（名次）反转的幅度证据（app/analysis/config.py）
STABILITY_LABEL_UNIDIRECTIONAL = "单向变化"
```

### 10.5 消费端（取代 §6 第 1、2 条的类型表述）

- 学生页诊断卡 / 诊断报告（P2 §4）：事实徽章与事实句逐条并列；折叠展示规则版本、阈值快照与证据计数。
- 班主任首页：事实分布（每生可命中多行，各行人数不可相加）+ 优先关注（直接读 `priority_persons`，前端不复算排序），见 P2 §3 修订。
- AI 工具 `get_diagnosis_summary`：返回同一份 `facts` 与 `rules_version`。
- 教学关注 `teaching/diagnosis/attention`：学习信号按定点整数比较（成就值定点到 0.01），每条信号带 `rules_version` / `source` / `metric` / `window` / `threshold` / `evidence_count`；响应带 `rules_version` 与 `rules` 说明。未设定学科目标不判「持续需要支持」（目标只是提醒门槛，不是达标评价）。信号 `key` 公式保持不变——已存跟进快照（`ws_student_note.baseline_value.signals[].key`）靠它识别「已处理证据」，不得改动。
- v1 重点关注 `/analysis/exams/{exam}/focus` 与旧库按场工具（`/api/focus-list`、旧 chat `focus_list`）：波动须方向反转、稳定优秀须 ≥3 个有效点且极差小于阈值、严重偏科须同科连续多场（旧库按「同年级时间升序、截至指定考试」取逐场证据）；响应带 `rules_version`。名次序列与诊断趋势同一锁定规则（`lock_rank_column`）：v1 每生带 `rank_column`，锁定的不是默认优先列或有场次因只有另一列名次未参与时带 `rank_note`（如「按年级排名列比较」）；「较前次」只在锁定序列的末点就是本场时计算。旧库按场工具的本场各科成绩与偏科历史证据按请求批量读取（`legacy_evidence.load_weakness_history`，查询次数固定，不随学生数、学科数、考试数增长）。

### 10.6 审核修复（PR #32，2026-12-24）

按 Issue #7 的 PR 审核意见修订，口径以 10.1–10.5 的现行文本为准：

1. **名次比较锁定同一排名列**（10.2 第 3 条）：学籍排名与年级排名参照群体不同，逐场解析的值不再直接相减；诊断趋势与 v1 重点关注名单共用 `definitions.lock_rank_column`。
2. **跨度复用百分点定点值**：跨度 ≤1 个百分点时曾被二次定点放大（0.5 个百分点写成 50），现直接用 B1 的 `stability.span_pct_point`。
3. **连续事实只取连续后缀**：跨缺考的相邻有效比较不混进「连续 N 场」的文本、比较列表与名次路径。
4. **事实码进去重键**：段位阈值重叠时命中的全部位置都保留（10.1）。
5. **旧关注名单批量读取**：两个旧库按场入口的查询次数固定为 7 次（段位配置、本场总分、本场各科、历史证据 4 次）。

回归用例：`backend/tests/v1/test_a5_issue7_facts.py`（正反向切换、两列齐全、跨列排除、跨度 0.5 / 1 / 1.01、连续后缀、重叠段位）、`test_p0_a1_definitions.py` 与 `test_chat_tools_union.py`（查询次数不随人数增长）。

### 10.7 审核修复（PR #32 第三轮，2026-12-24）

1. **选列窗口统一**（10.2 第 3 条）：趋势、`data_quality` 备注与 v1 重点关注名单共用同一有窗口的选列结果；`lock_rank_column` 返回 `sequence`（锁定列全年序列）供极差/场数扩展。
2. **位置事实正文带取值列**（10.2 第 5 条）。
3. **恢复事实证据两段**（10.2 第 2 条）。

回归用例：`test_rank_column_window_consistent_across_interfaces`（六场、两列反向的跨接口一致）、`test_rank_column_locked_when_xueji_rank_missing_earlier`（位置正文 + 证据列）、`test_recovery_evidence_keeps_the_gap_before_the_turn`（100→缺考→300→180）。
