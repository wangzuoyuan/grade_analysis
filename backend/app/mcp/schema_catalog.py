"""动态 Schema 自发现、实时数据目录与领域语义词典。

所有表清单、列类型、外键、索引、实时行数、学年/学期/考试/学科维度均在调用时从
SQLite 现场内省生成——后续业务通过 Alembic 新增表或列时，外部智能体立即可见、
立即可查，无需修改 MCP 工具面。
"""

from __future__ import annotations

import os
import sqlite3
from typing import Any

from app.mcp.config import DataAccessPolicy
from app.mcp.readonly_db import (
    INTERNAL_HIDDEN_TABLES,
    LEGACY_TABLES,
    classify_table,
    is_table_allowed,
    open_metadata_conn,
    open_query_conn,
    quote_ident,
    table_domain_filter_sql,
)

# 已知业务表的语义说明（作为增强注解；未列出的未来新表同样自动发现并返回完整结构）
TABLE_DESCRIPTIONS: dict[str, str] = {
    "teacher": "教师基础信息与高一/高二/高三绑定行政班号（target_class_high1/2/3）。",
    "academic_year": "学年主表（如 2025-2026，含起止日期）。",
    "term": "预留学年学期表（真实作业/时间口径优先看 ws_homework_semester）。",
    "cohort": "入学届别（entry_year 如 2025 级；注意届别 != 当下年级）。",
    "ws_student_identity": "工作台学生身份主表（按 data_domain 分区；含 display_name、note、学籍代码 xueji）。",
    "ws_student_alias": "学生在各域/各学年的学号与别名历史（保留前导零字符串与有效期）。",
    "administrative_class": "行政班定义（按学年 + 年级 grade 1/2/3 + 班号 class_num 唯一）。",
    "enrollment": "学生在行政班的在籍记录（座号 seat_no、status=active/transferred/graduated、有效期）。",
    "teaching_class": "教学班定义（按学年 + 学科 subject + 标签 label 唯一，含 status=active/inactive）。",
    "teaching_class_member": "教学班成员名册及有效期（含 source 来源标记）。",
    "homeroom_teaching_link": "行政班 ↔ 教学班的显式关联配置（含有效期、共享类别、share_history_from、乐观锁 version、status）。",
    "linked_student": "同一学生在 homeroom 域与 teaching 域之间的显式人工确认身份映射。",
    "workspace_exam_event": "跨工作台稳定考试事件标识（支持历史重复考试合并 merged_into_id）。",
    "score_fact": "核心成绩事实明细表（按域分区；单科填 subject，总分填 total_type；缺考 score=NULL 绝非 0；含等级分 grade_score、年级百分位 grade_percentile、学籍名次 xueji_rank、年级名次 grade_rank）。",
    "teaching_exam_scope": "教学单科考试范围与汇总快照（含 class_snapshot、aggregates JSON）。",
    "teaching_comparison_roster": "教学单科对比参照班级版本快照。",
    "teaching_class_quality": "教学平台导入的官方教学班/行政班单科质量分析指标（metrics JSON）。",
    "workspace_class_average": "导入的官方全年级班级均分表（subject_averages / total_averages JSON；选科均分 0 表示无人选考）。",
    "workspace_rank_band": "导入的官方全年级名次段人数表（bands JSON 数组 [{label, lo, hi, count}]）。",
    "homework_assignment": "作业布置批次表（作业按 content 内容录入，可空；homework_type 为废弃种类列，仅历史批次有值、缺 content 时作历史说明；expected_members_json 为应交成员 ID 快照，migration: 历史批次需结合布置日班级名册还原）。",
    "homework_submission": "逐人作业例外/评价状态表（未登记缺交/请假且在应交名单内默认视为已交）。",
    "homework_stats_exclusion": "作业统计排除标记（仅影响看板聚合，原始提交记录仍完整保留）。",
    "ws_homework_semester": "作业与学情真实使用的学期配置表（含 is_current 与起止日期）。",
    "ws_student_note": "学生成长/谈话/观察/家访/家长沟通/奖惩档案与轻量干预主记录。",
    "ws_intervention_target": "干预记录的多指标目标子表（每项指标独立保留 baseline_value 与 status）。",
    "analysis_config": "应用内重点关注名次段阈值配置（高分段/临界段/薄弱段，仅作参考）。",
    "diagnosis_threshold_config": "应用内诊断名次变化阈值配置（仅作参考）。",
    "imported_history": "[遗留] 班主任手工导入的过往历史成绩（独立于全年级统计）。",
    "source_archive_record": "[归档] 双库迁移中未能自动业务化的来源行只读归档。",
    "pending_import_row": "[归档] 迁移待核实区暂存原始行。",
}

# 关键字段语义注解（帮助外部智能体避开常见口径陷阱）
COLUMN_NOTES: dict[str, dict[str, str]] = {
    "score_fact": {
        "data_domain": "'homeroom'=班主任行政班域（全科+总分）；'teaching'=任课教师教学班域（任教学科）。",
        "class_ref_id": "多态外键：data_domain='homeroom' 时指向 administrative_class.id；'teaching' 时指向 teaching_class.id。",
        "score": "原始分；NULL 表示缺考（绝不能当作 0 分计入均值或分母），真实 0 分存 0.0。",
        "grade_score": "高二/高三选考学科等级分（赋分，通常 40-70）；高一或未赋分学科为 NULL。",
        "grade_percentile": "年级百分位（0-1 之间，表示年级前百分之几，越小越靠前；若需越大越好请用 100 - grade_percentile*100）。",
        "xueji_rank": "学籍排名（面向本校正式学籍人群，越小越靠前）。",
        "grade_rank": "全年级排名（含非本校学籍/借读人群，越小越靠前）。",
        "subject": "单科行有值（如 语文/数学/物理），总分行时为 NULL。",
        "total_type": "总分行有值（如 主三门/五门/九门/3+3/+3），单科行时为 NULL。",
        "exam_date_precision": "日期精度：'day' 为完整日期；'month' 时 exam_date 可能为 NULL，原始年月见 source_exam_date。",
    },
    "ws_student_identity": {
        "data_domain": "'homeroom' 或 'teaching'；同名/同学号不代表跨域同一人，需经 linked_student 关联。",
        "xueji": "学籍代码：1=本校正式学籍（闵中），3=文绮学籍，4=外省市体育生和复学，NULL=未采集。",
    },
    "homework_assignment": {
        "class_ref_id": "多态外键：homeroom 指向 administrative_class.id，teaching 指向 teaching_class.id。",
        "expected_members_json": "JSON 数组，记录本批次应交学生 identity_id 列表；注意 batch_token 以 migration: 开头且本列为 [] 的迁移批次需按布置当日班级名册还原。",
        "status": "'active' 有效批次 | 'revoked' 已撤销批次（统计时通常过滤 status='active'）。",
    },
    "homework_submission": {
        "submission_status": "取值：submitted / missing / excused / unknown。未出现在本表但在应交名单中的学生默认视为已交。",
        "evaluation": "作业质量评价文本，与是否缺交相互独立。",
    },
    "workspace_class_average": {
        "subject_averages": "JSON 对象 {学科: 均分}。注意：选考学科值为 0 表示该班无人选该科，不是真实 0 分，比较或求均值时必须剔除！",
        "total_averages": "JSON 对象 {总分口径: 均分}。",
    },
    "ws_student_note": {
        "status": "NULL 表示普通成长档案；'open'/'done'/'dismissed' 表示带追踪状态的干预记录。",
        "follow_up_done": "0=待跟进，1=已完成。",
    },
}

DOMAIN_SEMANTICS_MD = """# 学情追踪数据库领域语义与多维分析避坑指南

本 MCP 直接面向底层 SQLite 原始记录，独立于应用自带的固定分析算法。外部智能体在做多维度分析前，请务必遵守以下数据口径：

## 1. 双工作台与跨域身份
- 库内业务表大多按 `data_domain` 区分：`homeroom`（班主任行政班全科视角）与 `teaching`（任课教师教学班单科视角）。
- **严禁仅凭 `display_name`（姓名）或 `alias_value`（裸学号）自动合并跨域同一人**；跨域同一人的权威映射在 `linked_student`（配合 `homeroom_teaching_link` 的 `status='active'`）。
- **多态外键 `class_ref_id`**（存在于 `score_fact`、`homework_assignment`、`homework_stats_exclusion`）：
  - `data_domain = 'homeroom'` → 关联 `administrative_class.id`
  - `data_domain = 'teaching'` → 关联 `teaching_class.id`

## 2. 成绩事实（`score_fact`）核心口径
- **缺考 vs 零分**：`score IS NULL` 表示缺考，**绝不能当作 `0` 分**纳入平均分、标准差、总分或分母；真实零分在库中显式存 `0.0`。
- **单科行 vs 总分行**：
  - 单科记录：`subject IS NOT NULL` 且 `total_type IS NULL`
  - 总分记录：`total_type IS NOT NULL`（如 `主三门`、`3+3`、`九门`）且 `subject IS NULL`
- **年级百分位（`grade_percentile`）方向**：取值通常在 `0 ~ 1`（或 `0 ~ 100`，视导入源而定，分析前可先 `MIN/MAX` 确认），代表“年级前百分之几”，**越小越靠前**。
- **名次双口径（`xueji_rank` vs `grade_rank`）**：
  - `ws_student_identity.xueji = 1` 为本校正式学籍，通常优先看 `xueji_rank`（缺失时用 `grade_rank` 兜底）；
  - `xueji != 1`（如借读/外校学籍 `3`/`4`）通常看 `grade_rank`；
  - 跨学生横向对比时，请明确标注所用排名口径。
- **跨考试可比指标**：原始分受试卷难度波动影响大；纵向趋势分析建议结合 `grade_percentile`（高一全科 & 高二/三语数英）、`grade_score`（高二/三六选科等级分）以及全年级官方基准表 `workspace_class_average` / `workspace_rank_band` / `teaching_class_quality`。

## 3. 作业例外登记制（`homework_assignment` + `homework_submission`）
- 本系统采用**例外登记制**：只有在 `homework_assignment.status = 'active'` 的有效批次内、且 `identity_id` 属于应交名单的学生，才属于应交分母。
- 新批次的应交名单直接存在 `expected_members_json`；**历史迁移批次（`batch_token LIKE 'migration:%'` 且 `expected_members_json = '[]'`）** 的应交名单需按 `assigned_date` 从当时有效在籍名册（`enrollment` 或 `teaching_class_member`）还原。
- `homework_submission` 通常只登记缺交（`missing`）、请假（`excused`）、带评价或特殊状态的记录；**在应交名单内但无例外记录的学生默认为已交**。
- 调用 `get_homework_dataset(expand_implicit_submitted=true)` 会自动处理迁移批次名册还原并展开隐式已交行。
- `homework_stats_exclusion` 标记“被排除出常规缺交看板统计”的学生（例如休学/特殊情况），原始记录仍在，请按分析目的决定是否排除。

## 4. 官方基准表注意事项
- `workspace_class_average.subject_averages`（JSON）：**选考学科值为 `0` 表示该班无人选考该科**，不是真实均分 0，求年级均值、找最低分或跨班对比时必须过滤掉 `<= 0` 的选科项。
- `workspace_class_average.class_type`（如平行班/实验班）可用于同班型横向对比。
- `workspace_rank_band.bands` 为有序 JSON 数组 `[{"label": "...", "lo": 1, "hi": 50, "count": 3}, ...]`。

## 5. 成长档案与干预追踪（`ws_student_note` + `ws_intervention_target`）
- `ws_student_note.status IS NULL` 为普通谈话/观察/家访/奖惩档案；`status IN ('open', 'done', 'dismissed')` 为结构化干预记录，可关联 `ws_intervention_target` 查看每项指标的基线（`baseline_value` JSON）与干预开始/复查日期，从而结合 `score_fact` 独立评估干预前后成效。
"""

SQL_RECIPES_MD = """# 多维分析只读 SQL 参考模板（SQLite）

以下 SQL 可直接传入 `execute_readonly_sql`（支持参数绑定与 CTE / 窗口函数 / JSON 函数）：

## 1. 某学生跨考试成绩纵向轨迹（含相邻场次差值）
```sql
WITH ordered AS (
    SELECT
        sf.identity_id,
        si.display_name,
        sf.data_domain,
        ay.name AS academic_year,
        sf.exam_name,
        COALESCE(sf.exam_date, sf.source_exam_date) AS exam_time,
        COALESCE(sf.subject, sf.total_type) AS metric,
        sf.score,
        sf.grade_score,
        sf.grade_percentile,
        sf.xueji_rank,
        sf.grade_rank,
        LAG(sf.score) OVER (
            PARTITION BY sf.identity_id, COALESCE(sf.subject, sf.total_type)
            ORDER BY COALESCE(sf.exam_date, sf.source_exam_date), sf.id
        ) AS prev_score,
        LAG(sf.grade_percentile) OVER (
            PARTITION BY sf.identity_id, COALESCE(sf.subject, sf.total_type)
            ORDER BY COALESCE(sf.exam_date, sf.source_exam_date), sf.id
        ) AS prev_percentile
    FROM score_fact sf
    JOIN ws_student_identity si ON si.id = sf.identity_id
    JOIN academic_year ay ON ay.id = sf.academic_year_id
    WHERE sf.identity_id = :person_id
)
SELECT
    *,
    ROUND(score - prev_score, 2) AS score_delta,
    ROUND(grade_percentile - prev_percentile, 4) AS percentile_delta
FROM ordered
ORDER BY exam_time, metric;
```

## 2. 展开作业批次应交分母并计算学生各科提交率（含隐式已交）
```sql
SELECT
    CAST(je.value AS INTEGER) AS person_id,
    si.display_name,
    ha.subject,
    COUNT(*) AS expected_batches,
    SUM(CASE WHEN hs.submission_status = 'missing' THEN 1 ELSE 0 END) AS missing_count,
    SUM(CASE WHEN hs.submission_status = 'excused' THEN 1 ELSE 0 END) AS excused_count,
    ROUND(
        1.0 * SUM(CASE WHEN hs.submission_status IS NULL OR hs.submission_status = 'submitted' THEN 1 ELSE 0 END)
        / NULLIF(SUM(CASE WHEN hs.submission_status != 'excused' OR hs.submission_status IS NULL THEN 1 ELSE 0 END), 0),
        4
    ) AS effective_submit_rate
FROM homework_assignment ha
JOIN json_each(ha.expected_members_json) je
JOIN ws_student_identity si ON si.id = CAST(je.value AS INTEGER)
LEFT JOIN homework_submission hs
    ON hs.assignment_id = ha.id AND hs.person_id = CAST(je.value AS INTEGER)
WHERE ha.status = 'active'
GROUP BY person_id, si.display_name, ha.subject
ORDER BY missing_count DESC, person_id;
```

## 3. 跨工作台联合分析：班主任总分/全科 × 显式关联教学班单科成绩
```sql
SELECT
    ls.homeroom_identity_id,
    sh.display_name AS homeroom_name,
    ls.teaching_identity_id,
    st.display_name AS teaching_name,
    htl.subject AS linked_subject,
    sf_h.exam_name,
    sf_h.score AS homeroom_total_score,
    sf_h.grade_rank AS homeroom_grade_rank,
    sf_t.score AS teaching_subject_score
FROM linked_student ls
JOIN homeroom_teaching_link htl ON htl.id = ls.link_id AND htl.status = 'active'
JOIN ws_student_identity sh ON sh.id = ls.homeroom_identity_id
JOIN ws_student_identity st ON st.id = ls.teaching_identity_id
LEFT JOIN score_fact sf_h
    ON sf_h.identity_id = ls.homeroom_identity_id
   AND sf_h.data_domain = 'homeroom'
   AND sf_h.total_type = '主三门'
LEFT JOIN score_fact sf_t
    ON sf_t.identity_id = ls.teaching_identity_id
   AND sf_t.data_domain = 'teaching'
   AND sf_t.subject = htl.subject
   AND sf_t.exam_name = sf_h.exam_name
ORDER BY sf_h.exam_date, ls.homeroom_identity_id;
```

## 4. 干预记录与干预后考试成绩变化联合追踪
```sql
SELECT
    n.id AS note_id,
    n.person_id,
    si.display_name,
    n.start_date,
    n.review_date,
    n.status AS intervention_status,
    n.problem,
    n.measures,
    t.metric AS target_metric,
    t.baseline_value,
    t.status AS target_status
FROM ws_student_note n
JOIN ws_student_identity si ON si.id = n.person_id
LEFT JOIN ws_intervention_target t ON t.note_id = n.id
WHERE n.status IS NOT NULL
ORDER BY n.start_date DESC, n.id DESC;
```
"""


def _raw_db_objects(conn: sqlite3.Connection) -> list[dict[str, str]]:
    rows = conn.execute(
        "SELECT name, type FROM sqlite_master "
        "WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite_%' "
        "ORDER BY name"
    ).fetchall()
    return [{"name": row["name"], "type": row["type"]} for row in rows]


def get_table_columns(conn: sqlite3.Connection, table_name: str) -> list[dict[str, Any]]:
    rows = conn.execute(f"PRAGMA table_info({quote_ident(table_name)})").fetchall()
    col_notes = COLUMN_NOTES.get(table_name.lower(), {})
    return [
        {
            "name": row["name"],
            "type": row["type"] or "ANY",
            "nullable": not bool(row["notnull"]),
            "default": row["dflt_value"],
            "primary_key": bool(row["pk"]),
            **({"note": col_notes[row["name"]]} if row["name"] in col_notes else {}),
        }
        for row in rows
    ]


def get_visible_table_map(conn: sqlite3.Connection, policy: DataAccessPolicy) -> dict[str, dict[str, Any]]:
    """返回当前策略下所有可见的表/视图元信息字典（按表名索引，单域模式严格校验归属）。"""
    result: dict[str, dict[str, Any]] = {}
    for obj in _raw_db_objects(conn):
        name = obj["name"]
        low = name.lower()
        if low in INTERNAL_HIDDEN_TABLES or low.startswith("sqlite_"):
            continue
        columns = get_table_columns(conn, name)
        col_names = [c["name"] for c in columns]
        has_data_domain = "data_domain" in col_names
        if not is_table_allowed(name, policy, has_data_domain=has_data_domain):
            continue
        result[name] = {
            "name": name,
            "object_type": obj["type"],
            "category": classify_table(name),
            "columns": columns,
            "column_names": col_names,
            "has_data_domain": has_data_domain,
        }
    return result


def _safe_count(
    conn: sqlite3.Connection,
    table_name: str,
    has_data_domain: bool,
    policy: DataAccessPolicy,
) -> int:
    qtable = quote_ident(table_name)
    where_clause, params = table_domain_filter_sql(
        table_name,
        policy,
        has_data_domain=has_data_domain,
    )
    where_sql = f" WHERE {where_clause}" if where_clause else ""
    row = conn.execute(f"SELECT COUNT(*) AS c FROM {qtable}{where_sql}", params).fetchone()
    return int(row["c"]) if row else 0


def _query_if_exists(
    conn: sqlite3.Connection,
    visible: dict[str, dict[str, Any]],
    table_name: str,
    sql: str,
    params: tuple[Any, ...] = (),
) -> list[dict[str, Any]]:
    if table_name not in visible:
        return []
    rows = conn.execute(sql, params).fetchall()
    return [dict(r) for r in rows]


def build_data_catalog(policy: DataAccessPolicy) -> dict[str, Any]:
    """实时构建全库数据目录与维度全景摘要（所有数据计数与维度查询均受 authorizer 与超时保护）。"""
    with open_metadata_conn(policy) as meta_conn:
        all_objects = _raw_db_objects(meta_conn)
        visible = get_visible_table_map(meta_conn, policy)

        hidden_legacy_populated: list[dict[str, Any]] = []
        # 仅全双域模式下提示被默认隐藏的有数据遗留表，避免单域模式泄露另一域旧表行数
        if policy.all_domains_allowed and not policy.include_legacy_tables:
            for obj in all_objects:
                low = obj["name"].lower()
                if low in LEGACY_TABLES and obj["type"] == "table":
                    if policy.exclude_notes and low == "student_note":
                        continue
                    cnt = int(
                        meta_conn.execute(
                            f"SELECT COUNT(*) AS c FROM {quote_ident(obj['name'])}"
                        ).fetchone()["c"]
                    )
                    if cnt > 0:
                        hidden_legacy_populated.append({"name": obj["name"], "row_count": cnt})

    # 单域模式下允许自定义带 data_domain 的表通过 authorizer
    extra_allowed = frozenset(
        name for name, meta in visible.items() if meta["has_data_domain"]
    )

    with open_query_conn(policy, extra_allowed_tables=extra_allowed) as conn:
        tables_info: list[dict[str, Any]] = []
        for name, meta in visible.items():
            tables_info.append({
                "name": name,
                "object_type": meta["object_type"],
                "category": meta["category"],
                "row_count": _safe_count(conn, name, meta["has_data_domain"], policy),
                "has_data_domain": meta["has_data_domain"],
                "column_count": len(meta["columns"]),
                "description": TABLE_DESCRIPTIONS.get(
                    name.lower(),
                    "动态发现的数据表（请调用 describe_schema 查看最新列定义与样本）。",
                ),
            })

        domain_placeholders = ",".join("?" for _ in policy.allowed_domains)
        domain_params = tuple(policy.allowed_domains)

        academic_years = _query_if_exists(
            conn,
            visible,
            "academic_year",
            "SELECT id, name, start_date, end_date FROM academic_year ORDER BY start_date DESC, id DESC",
        )
        semesters = _query_if_exists(
            conn,
            visible,
            "ws_homework_semester",
            "SELECT id, academic_year_id, name, start_date, end_date, is_current, mode "
            "FROM ws_homework_semester ORDER BY start_date DESC, id DESC",
        )
        admin_classes = _query_if_exists(
            conn,
            visible,
            "administrative_class",
            "SELECT id, academic_year_id, grade, class_num, label "
            "FROM administrative_class ORDER BY academic_year_id DESC, grade, class_num",
        ) if "homeroom" in policy.allowed_domains else []

        teaching_classes = _query_if_exists(
            conn,
            visible,
            "teaching_class",
            "SELECT id, academic_year_id, subject, grade, label, status, sort_order "
            "FROM teaching_class ORDER BY academic_year_id DESC, subject, sort_order, id",
        ) if "teaching" in policy.allowed_domains else []

        exams = _query_if_exists(
            conn,
            visible,
            "score_fact",
            f"SELECT data_domain, academic_year_id, exam_name, "
            f"MIN(COALESCE(exam_date, source_exam_date)) AS exam_date, "
            f"COUNT(*) AS fact_rows, COUNT(DISTINCT identity_id) AS student_count "
            f"FROM score_fact WHERE data_domain IN ({domain_placeholders}) "
            f"GROUP BY data_domain, academic_year_id, exam_name "
            f"ORDER BY exam_date DESC, exam_name",
            domain_params,
        )

        subjects = [
            r["subject"]
            for r in _query_if_exists(
                conn,
                visible,
                "score_fact",
                f"SELECT DISTINCT subject FROM score_fact "
                f"WHERE subject IS NOT NULL AND subject != '' "
                f"AND data_domain IN ({domain_placeholders}) ORDER BY subject",
                domain_params,
            )
        ]

        total_types = [
            r["total_type"]
            for r in _query_if_exists(
                conn,
                visible,
                "score_fact",
                f"SELECT DISTINCT total_type FROM score_fact "
                f"WHERE total_type IS NOT NULL AND total_type != '' "
                f"AND data_domain IN ({domain_placeholders}) ORDER BY total_type",
                domain_params,
            )
        ]

        note_categories = [
            r["category"]
            for r in _query_if_exists(
                conn,
                visible,
                "ws_student_note",
                f"SELECT DISTINCT category FROM ws_student_note "
                f"WHERE data_domain IN ({domain_placeholders}) ORDER BY category",
                domain_params,
            )
        ]

        links_summary = _query_if_exists(
            conn,
            visible,
            "homeroom_teaching_link",
            "SELECT id, admin_class_id, teaching_class_id, academic_year_id, subject, "
            "status, valid_from, valid_to, share_categories, share_history_from "
            "FROM homeroom_teaching_link ORDER BY id",
        ) if policy.all_domains_allowed else []

        date_span_rows = _query_if_exists(
            conn,
            visible,
            "score_fact",
            f"SELECT MIN(COALESCE(exam_date, source_exam_date)) AS earliest_exam, "
            f"MAX(COALESCE(exam_date, source_exam_date)) AS latest_exam "
            f"FROM score_fact WHERE data_domain IN ({domain_placeholders})",
            domain_params,
        )
        hw_span_rows = _query_if_exists(
            conn,
            visible,
            "homework_assignment",
            f"SELECT MIN(assigned_date) AS earliest_homework, "
            f"MAX(assigned_date) AS latest_homework "
            f"FROM homework_assignment WHERE status = 'active' "
            f"AND data_domain IN ({domain_placeholders})",
            domain_params,
        )

    return {
        "database": {
            "file_name": os.path.basename(policy.db_path),
            "policy": policy.to_public_dict(),
            "date_coverage": {
                **(date_span_rows[0] if date_span_rows else {}),
                **(hw_span_rows[0] if hw_span_rows else {}),
            },
        },
        "tables": tables_info,
        "hidden_legacy_tables_with_data": hidden_legacy_populated,
        "dimensions": {
            "academic_years": academic_years,
            "semesters": semesters,
            "administrative_classes": admin_classes,
            "teaching_classes": teaching_classes,
            "exams": exams,
            "subjects": subjects,
            "total_types": total_types,
            "note_categories": note_categories,
            "homeroom_teaching_links": links_summary,
        },
        "semantics_highlights": [
            "score_fact.score 为 NULL 表示缺考，绝非 0 分；真实 0 分存 0.0。",
            "homework_assignment 采用例外登记制：新批次看 expected_members_json，migration: 历史批次按布置日班级名册还原。",
            "score_fact.grade_percentile 为年级前百分之几（越小越靠前）；xueji_rank 与 grade_rank 分列。",
            "class_ref_id 为多态外键：homeroom 指向 administrative_class.id，teaching 指向 teaching_class.id。",
            "workspace_class_average.subject_averages 中选科值 0 表示该班无人选考，比较/均值时必须剔除。",
            "更多细节与 SQL 模板请读取 MCP Resources: grade://semantics 与 grade://sql-recipes。",
        ],
    }


def describe_tables(
    policy: DataAccessPolicy,
    tables: list[str] | None = None,
    *,
    include_samples: bool = False,
    sample_limit: int = 3,
) -> dict[str, Any]:
    """动态内省指定表（或全部可见表）的列定义、外键、索引、实时行数及可选样本行。"""
    sample_limit = max(1, min(int(sample_limit), 10, policy.max_rows))
    with open_metadata_conn(policy) as meta_conn:
        visible = get_visible_table_map(meta_conn, policy)

        if tables:
            unknown = [t for t in tables if t not in visible]
            if unknown:
                return {
                    "error": "table_not_accessible",
                    "detail": f"以下表不存在或当前策略禁止访问: {', '.join(unknown)}",
                    "available_tables": sorted(visible.keys()),
                }
            target_names = list(dict.fromkeys(tables))
        else:
            target_names = sorted(visible.keys())

        described: list[dict[str, Any]] = []
        for name in target_names:
            meta = visible[name]
            qtable = quote_ident(name)
            fks = [
                {
                    "column": r["from"],
                    "ref_table": r["table"],
                    "ref_column": r["to"],
                    "on_delete": r["on_delete"],
                }
                for r in meta_conn.execute(f"PRAGMA foreign_key_list({qtable})").fetchall()
            ]
            indexes: list[dict[str, Any]] = []
            for idx in meta_conn.execute(f"PRAGMA index_list({qtable})").fetchall():
                idx_cols = [
                    c["name"]
                    for c in meta_conn.execute(
                        f"PRAGMA index_info({quote_ident(idx['name'])})"
                    ).fetchall()
                ]
                indexes.append({
                    "name": idx["name"],
                    "unique": bool(idx["unique"]),
                    "columns": idx_cols,
                })

            described.append({
                "name": name,
                "object_type": meta["object_type"],
                "category": meta["category"],
                "description": TABLE_DESCRIPTIONS.get(
                    name.lower(),
                    "动态发现的数据表。",
                ),
                "row_count": 0,
                "columns": meta["columns"],
                "foreign_keys": fks,
                "indexes": indexes,
            })

    extra_allowed = frozenset(
        name for name, meta in visible.items() if meta["has_data_domain"]
    )
    if described:
        with open_query_conn(policy, extra_allowed_tables=extra_allowed) as qconn:
            for entry in described:
                name = entry["name"]
                meta = visible[name]
                entry["row_count"] = _safe_count(qconn, name, meta["has_data_domain"], policy)
                if include_samples:
                    qtable = quote_ident(name)
                    where_clause, params = table_domain_filter_sql(
                        name,
                        policy,
                        has_data_domain=meta["has_data_domain"],
                    )
                    where_sql = f" WHERE {where_clause}" if where_clause else ""
                    rows = qconn.execute(
                        f"SELECT * FROM {qtable}{where_sql} LIMIT ?",
                        [*params, sample_limit],
                    ).fetchall()
                    entry["sample_rows"] = [dict(r) for r in rows]

    return {
        "table_count": len(described),
        "tables": described,
    }
