"""多维结构化原始数据集与通用表查询实现。

所有查询独立于应用内置分析 service（不依赖 app/api/chat_tools.py），直接经三层加固只读
SQLite 连接输出完整、细粒度、带清晰语义的原始记录，便于外部智能体自行执行任意统计建模。
"""

from __future__ import annotations

import json
from typing import Any

from app.mcp.config import DataAccessPolicy, VALID_DOMAINS
from app.mcp.readonly_db import (
    DatabaseUnavailableError,
    open_metadata_conn,
    open_query_conn,
    quote_ident,
)
from app.mcp.schema_catalog import get_visible_table_map


def _parse_json_field(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    s = value.strip()
    if not s:
        return value
    if (s.startswith("{") and s.endswith("}")) or (s.startswith("[") and s.endswith("]")):
        try:
            return json.loads(s)
        except json.JSONDecodeError:
            return value
    return value


def _normalize_domains(
    requested: str | list[str] | None,
    policy: DataAccessPolicy,
) -> tuple[list[str] | None, dict[str, Any] | None]:
    """解析并校验 data_domain 过滤参数，返回 (有效域列表, 错误对象)。"""
    if requested is None:
        return list(policy.allowed_domains), None
    items = [requested] if isinstance(requested, str) else list(requested)
    cleaned: list[str] = []
    for item in items:
        low = str(item).strip().lower()
        if not low:
            continue
        if low not in VALID_DOMAINS:
            return None, {
                "error": "invalid_param",
                "detail": f"非法 data_domain={item!r}，仅允许: {', '.join(VALID_DOMAINS)}",
            }
        if low not in policy.allowed_domains:
            return None, {
                "error": "domain_not_allowed",
                "detail": f"当前策略禁止访问域 {low!r}，允许的域: {', '.join(policy.allowed_domains)}",
            }
        if low not in cleaned:
            cleaned.append(low)
    return (cleaned or list(policy.allowed_domains)), None


def _as_int_list(values: list[Any] | None, param_name: str) -> tuple[list[int] | None, dict[str, Any] | None]:
    if values is None:
        return None, None
    out: list[int] = []
    for v in values:
        if isinstance(v, bool):
            return None, {"error": "invalid_param", "detail": f"{param_name} 必须为整数数组"}
        try:
            out.append(int(v))
        except (TypeError, ValueError):
            return None, {"error": "invalid_param", "detail": f"{param_name} 包含非法整数: {v!r}"}
    return out, None


def _in_clause(column_sql: str, values: list[Any], params: list[Any]) -> str:
    placeholders = ",".join("?" for _ in values)
    params.extend(values)
    return f"{column_sql} IN ({placeholders})"


# ─────────────────────── 1. 通用 Schema 驱动表查询 ───────────────────────


_ALLOWED_OPS = frozenset({"eq", "ne", "gt", "gte", "lt", "lte", "in", "like", "is_null"})


def query_table(
    policy: DataAccessPolicy,
    table: str,
    *,
    columns: list[str] | None = None,
    filters: list[dict[str, Any]] | None = None,
    order_by: list[dict[str, Any]] | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> dict[str, Any]:
    """面向任意允许访问的数据表的通用结构化过滤、投影与分页查询（自动适配未来新表）。"""
    offset = max(0, int(offset or 0))
    effective_limit = policy.clamp_limit(limit)

    try:
        with open_metadata_conn(policy) as meta_conn:
            visible = get_visible_table_map(meta_conn, policy)
    except DatabaseUnavailableError as exc:
        return {"error": "database_unavailable", "detail": str(exc)}

    if table not in visible:
        return {
            "error": "table_not_accessible",
            "detail": f"表 {table!r} 不存在或当前策略禁止访问",
            "available_tables": sorted(visible.keys()),
        }

    meta = visible[table]
    valid_cols = set(meta["column_names"])

    if columns:
        bad_cols = [c for c in columns if c not in valid_cols]
        if bad_cols:
            return {
                "error": "invalid_column",
                "detail": f"表 {table} 不存在列: {', '.join(bad_cols)}",
                "available_columns": meta["column_names"],
            }
        select_cols = list(dict.fromkeys(columns))
    else:
        select_cols = list(meta["column_names"])

    where_clauses: list[str] = []
    params: list[Any] = []

    # 策略若收窄为单域且表含 data_domain 列，强制追加行级域过滤
    if meta["has_data_domain"] and not policy.all_domains_allowed:
        where_clauses.append(_in_clause(quote_ident("data_domain"), list(policy.allowed_domains), params))

    for idx, flt in enumerate(filters or []):
        if not isinstance(flt, dict):
            return {"error": "invalid_filter", "detail": f"filters[{idx}] 必须是对象"}
        col = flt.get("column")
        op = str(flt.get("op", "eq")).lower()
        val = flt.get("value")
        if col not in valid_cols:
            return {
                "error": "invalid_column",
                "detail": f"过滤列 {col!r} 不在表 {table} 中",
                "available_columns": meta["column_names"],
            }
        if op not in _ALLOWED_OPS:
            return {
                "error": "invalid_filter",
                "detail": f"不支持的过滤操作符 {op!r}，允许: {', '.join(sorted(_ALLOWED_OPS))}",
            }
        qcol = quote_ident(col)
        if op == "is_null":
            where_clauses.append(f"{qcol} IS NULL" if bool(val) else f"{qcol} IS NOT NULL")
        elif op == "in":
            if not isinstance(val, list) or not val:
                return {"error": "invalid_filter", "detail": f"列 {col} 的 in 操作符需要非空数组"}
            where_clauses.append(_in_clause(qcol, val, params))
        elif op == "like":
            where_clauses.append(f"{qcol} LIKE ?")
            params.append(str(val))
        else:
            sql_op = {"eq": "=", "ne": "!=", "gt": ">", "gte": ">=", "lt": "<", "lte": "<="}[op]
            where_clauses.append(f"{qcol} {sql_op} ?")
            params.append(val)

    order_parts: list[str] = []
    for idx, item in enumerate(order_by or []):
        if not isinstance(item, dict):
            return {"error": "invalid_order_by", "detail": f"order_by[{idx}] 必须是对象"}
        col = item.get("column")
        direction = str(item.get("direction", "asc")).lower()
        if col not in valid_cols:
            return {
                "error": "invalid_column",
                "detail": f"排序列 {col!r} 不在表 {table} 中",
                "available_columns": meta["column_names"],
            }
        if direction not in ("asc", "desc"):
            return {"error": "invalid_order_by", "detail": f"排序方向 {direction!r} 必须为 asc 或 desc"}
        order_parts.append(f"{quote_ident(col)} {'DESC' if direction == 'desc' else 'ASC'}")

    qtable = quote_ident(table)
    select_sql = ", ".join(quote_ident(c) for c in select_cols)
    where_sql = f" WHERE {' AND '.join(where_clauses)}" if where_clauses else ""
    order_sql = f" ORDER BY {', '.join(order_parts)}" if order_parts else ""

    with open_query_conn(policy) as conn:
        total_count = int(
            conn.execute(f"SELECT COUNT(*) AS c FROM {qtable}{where_sql}", params).fetchone()["c"]
        )
        rows_raw = conn.execute(
            f"SELECT {select_sql} FROM {qtable}{where_sql}{order_sql} LIMIT ? OFFSET ?",
            [*params, effective_limit, offset],
        ).fetchall()

    rows = [
        {col: _parse_json_field(row[col]) for col in select_cols}
        for row in rows_raw
    ]
    return {
        "table": table,
        "columns": select_cols,
        "total_count": total_count,
        "row_count": len(rows),
        "limit": effective_limit,
        "offset": offset,
        "truncated": (offset + len(rows)) < total_count,
        "rows": rows,
    }


# ─────────────────────── 2. 学生主数据、名册历史与跨域关联 ───────────────────────


def get_students_dataset(
    policy: DataAccessPolicy,
    *,
    data_domain: str | None = None,
    academic_year_id: int | None = None,
    grade: int | None = None,
    class_id: int | None = None,
    person_ids: list[int] | None = None,
    name_query: str | None = None,
    include_history: bool = True,
    limit: int | None = None,
    offset: int = 0,
) -> dict[str, Any]:
    """导出学生身份、全部学号别名演进、行政班/教学班历次在籍记录及显式跨域关联。"""
    domains, err = _normalize_domains(data_domain, policy)
    if err:
        return err
    pids, err = _as_int_list(person_ids, "person_ids")
    if err:
        return err

    offset = max(0, int(offset or 0))
    effective_limit = policy.clamp_limit(limit)

    where: list[str] = []
    params: list[Any] = []
    where.append(_in_clause("si.data_domain", domains, params))

    if pids is not None:
        if not pids:
            return {"total_count": 0, "row_count": 0, "limit": effective_limit, "offset": offset, "truncated": False, "students": [], "cross_domain_links": []}
        where.append(_in_clause("si.id", pids, params))

    if name_query and name_query.strip():
        q = f"%{name_query.strip()}%"
        where.append(
            "(si.display_name LIKE ? OR EXISTS ("
            "SELECT 1 FROM ws_student_alias sa WHERE sa.identity_id = si.id AND sa.alias_value LIKE ?))"
        )
        params.extend([q, q])

    # 按学年/年级/班级过滤学生集合（同时兼容行政班与教学班）
    if academic_year_id is not None or grade is not None or class_id is not None:
        sub_clauses: list[str] = []
        if "homeroom" in domains:
            hc = ["e.identity_id = si.id"]
            if academic_year_id is not None:
                hc.append("ac.academic_year_id = ?")
                params.append(int(academic_year_id))
            if grade is not None:
                hc.append("ac.grade = ?")
                params.append(int(grade))
            if class_id is not None:
                hc.append("ac.id = ?")
                params.append(int(class_id))
            if not include_history:
                hc.append("e.status = 'active' AND e.valid_to IS NULL")
            sub_clauses.append(
                "EXISTS (SELECT 1 FROM enrollment e "
                "JOIN administrative_class ac ON ac.id = e.admin_class_id "
                f"WHERE {' AND '.join(hc)})"
            )
        if "teaching" in domains:
            tc = ["tm.identity_id = si.id"]
            if academic_year_id is not None:
                tc.append("tcls.academic_year_id = ?")
                params.append(int(academic_year_id))
            if grade is not None:
                tc.append("tcls.grade = ?")
                params.append(int(grade))
            if class_id is not None:
                tc.append("tcls.id = ?")
                params.append(int(class_id))
            if not include_history:
                tc.append("tm.valid_to IS NULL AND tcls.status = 'active'")
            sub_clauses.append(
                "EXISTS (SELECT 1 FROM teaching_class_member tm "
                "JOIN teaching_class tcls ON tcls.id = tm.teaching_class_id "
                f"WHERE {' AND '.join(tc)})"
            )
        if sub_clauses:
            where.append("(" + " OR ".join(sub_clauses) + ")")

    where_sql = " WHERE " + " AND ".join(where)

    try:
        with open_query_conn(policy) as conn:
            total_count = int(
                conn.execute(
                    f"SELECT COUNT(*) AS c FROM ws_student_identity si{where_sql}",
                    params,
                ).fetchone()["c"]
            )
            ident_rows = conn.execute(
                f"SELECT si.id AS person_id, si.data_domain, si.display_name, si.xueji, "
                f"si.note, si.created_at, si.updated_at "
                f"FROM ws_student_identity si{where_sql} "
                f"ORDER BY si.data_domain, si.id LIMIT ? OFFSET ?",
                [*params, effective_limit, offset],
            ).fetchall()

            students = [dict(r) for r in ident_rows]
            id_list = [s["person_id"] for s in students]

            aliases_by_pid: dict[int, list[dict[str, Any]]] = {pid: [] for pid in id_list}
            enroll_by_pid: dict[int, list[dict[str, Any]]] = {pid: [] for pid in id_list}
            tmem_by_pid: dict[int, list[dict[str, Any]]] = {pid: [] for pid in id_list}
            links_by_pid: dict[int, list[dict[str, Any]]] = {pid: [] for pid in id_list}
            links_meta: list[dict[str, Any]] = []

            if id_list:
                ph = ",".join("?" for _ in id_list)
                for row in conn.execute(
                    f"SELECT a.identity_id, a.alias_value, a.data_domain, a.source, a.school, "
                    f"a.academic_year_id, ay.name AS academic_year_name, a.valid_from, a.valid_to "
                    f"FROM ws_student_alias a "
                    f"LEFT JOIN academic_year ay ON ay.id = a.academic_year_id "
                    f"WHERE a.identity_id IN ({ph}) ORDER BY a.academic_year_id, a.id",
                    id_list,
                ).fetchall():
                    d = dict(row)
                    pid = d.pop("identity_id")
                    aliases_by_pid[pid].append(d)

                if "homeroom" in domains:
                    hist_clause = "" if include_history else " AND e.status = 'active' AND e.valid_to IS NULL"
                    for row in conn.execute(
                        f"SELECT e.identity_id, e.admin_class_id, ac.academic_year_id, "
                        f"ay.name AS academic_year_name, ac.grade, ac.class_num, ac.label AS class_label, "
                        f"e.seat_no, e.status, e.valid_from, e.valid_to "
                        f"FROM enrollment e "
                        f"JOIN administrative_class ac ON ac.id = e.admin_class_id "
                        f"LEFT JOIN academic_year ay ON ay.id = ac.academic_year_id "
                        f"WHERE e.identity_id IN ({ph}){hist_clause} "
                        f"ORDER BY ac.academic_year_id, e.valid_from, e.id",
                        id_list,
                    ).fetchall():
                        d = dict(row)
                        pid = d.pop("identity_id")
                        enroll_by_pid[pid].append(d)

                if "teaching" in domains:
                    hist_clause = "" if include_history else " AND tm.valid_to IS NULL AND tc.status = 'active'"
                    for row in conn.execute(
                        f"SELECT tm.identity_id, tm.teaching_class_id, tc.academic_year_id, "
                        f"ay.name AS academic_year_name, tc.subject, tc.grade, tc.label AS class_label, "
                        f"tc.status AS class_status, tm.source, tm.valid_from, tm.valid_to "
                        f"FROM teaching_class_member tm "
                        f"JOIN teaching_class tc ON tc.id = tm.teaching_class_id "
                        f"LEFT JOIN academic_year ay ON ay.id = tc.academic_year_id "
                        f"WHERE tm.identity_id IN ({ph}){hist_clause} "
                        f"ORDER BY tc.academic_year_id, tc.subject, tm.valid_from, tm.id",
                        id_list,
                    ).fetchall():
                        d = dict(row)
                        pid = d.pop("identity_id")
                        tmem_by_pid[pid].append(d)

                if policy.all_domains_allowed:
                    link_rows = conn.execute(
                        f"SELECT ls.link_id, ls.homeroom_identity_id, ls.teaching_identity_id, "
                        f"ls.confirm_basis, htl.academic_year_id, htl.subject, htl.status AS link_status, "
                        f"htl.admin_class_id, htl.teaching_class_id, htl.valid_from, htl.valid_to, "
                        f"htl.share_categories, htl.share_history_from, "
                        f"sh.display_name AS homeroom_name, st.display_name AS teaching_name "
                        f"FROM linked_student ls "
                        f"JOIN homeroom_teaching_link htl ON htl.id = ls.link_id "
                        f"LEFT JOIN ws_student_identity sh ON sh.id = ls.homeroom_identity_id "
                        f"LEFT JOIN ws_student_identity st ON st.id = ls.teaching_identity_id "
                        f"WHERE ls.homeroom_identity_id IN ({ph}) OR ls.teaching_identity_id IN ({ph}) "
                        f"ORDER BY ls.link_id, ls.id",
                        [*id_list, *id_list],
                    ).fetchall()
                    seen_links: set[int] = set()
                    for row in link_rows:
                        d = dict(row)
                        h_id = d["homeroom_identity_id"]
                        t_id = d["teaching_identity_id"]
                        if h_id in links_by_pid:
                            links_by_pid[h_id].append({
                                "link_id": d["link_id"],
                                "counterpart_domain": "teaching",
                                "counterpart_person_id": t_id,
                                "counterpart_name": d["teaching_name"],
                                "subject": d["subject"],
                                "link_status": d["link_status"],
                                "confirm_basis": d["confirm_basis"],
                            })
                        if t_id in links_by_pid:
                            links_by_pid[t_id].append({
                                "link_id": d["link_id"],
                                "counterpart_domain": "homeroom",
                                "counterpart_person_id": h_id,
                                "counterpart_name": d["homeroom_name"],
                                "subject": d["subject"],
                                "link_status": d["link_status"],
                                "confirm_basis": d["confirm_basis"],
                            })
                        if d["link_id"] not in seen_links:
                            seen_links.add(d["link_id"])
                            links_meta.append({
                                "link_id": d["link_id"],
                                "academic_year_id": d["academic_year_id"],
                                "admin_class_id": d["admin_class_id"],
                                "teaching_class_id": d["teaching_class_id"],
                                "subject": d["subject"],
                                "status": d["link_status"],
                                "valid_from": d["valid_from"],
                                "valid_to": d["valid_to"],
                                "share_categories": d["share_categories"],
                                "share_history_from": d["share_history_from"],
                            })

            for s in students:
                pid = s["person_id"]
                s["aliases"] = aliases_by_pid[pid]
                s["enrollments"] = enroll_by_pid[pid]
                s["teaching_memberships"] = tmem_by_pid[pid]
                if policy.all_domains_allowed:
                    s["cross_domain_links"] = links_by_pid[pid]
    except DatabaseUnavailableError as exc:
        return {"error": "database_unavailable", "detail": str(exc)}

    return {
        "total_count": total_count,
        "row_count": len(students),
        "limit": effective_limit,
        "offset": offset,
        "truncated": (offset + len(students)) < total_count,
        "students": students,
        "cross_domain_links": links_meta,
    }


# ─────────────────────── 3. 扁平化多维成绩事实数据集 ───────────────────────


def get_scores_dataset(
    policy: DataAccessPolicy,
    *,
    data_domain: str | None = None,
    academic_year_id: int | None = None,
    grade: int | None = None,
    class_id: int | None = None,
    exam_names: list[str] | None = None,
    exam_name_contains: str | None = None,
    subjects: list[str] | None = None,
    total_types: list[str] | None = None,
    record_kind: str = "all",
    person_ids: list[int] | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    include_absent: bool = True,
    limit: int | None = None,
    offset: int = 0,
) -> dict[str, Any]:
    """导出扁平化、可直接分析的逐条原始成绩事实（保留缺考 NULL、原始分、等级分、百分位与双口径名次）。"""
    domains, err = _normalize_domains(data_domain, policy)
    if err:
        return err
    pids, err = _as_int_list(person_ids, "person_ids")
    if err:
        return err
    if record_kind not in ("all", "subject", "total"):
        return {
            "error": "invalid_param",
            "detail": "record_kind 必须为 'all'、'subject' 或 'total'",
        }

    offset = max(0, int(offset or 0))
    effective_limit = policy.clamp_limit(limit)

    where: list[str] = []
    params: list[Any] = []
    where.append(_in_clause("sf.data_domain", domains, params))

    if academic_year_id is not None:
        where.append("sf.academic_year_id = ?")
        params.append(int(academic_year_id))
    if grade is not None:
        where.append("COALESCE(ac.grade, tc.grade, ev.grade) = ?")
        params.append(int(grade))
    if class_id is not None:
        where.append("sf.class_ref_id = ?")
        params.append(int(class_id))
    if exam_names:
        where.append(_in_clause("sf.exam_name", [str(x) for x in exam_names], params))
    if exam_name_contains and exam_name_contains.strip():
        where.append("sf.exam_name LIKE ?")
        params.append(f"%{exam_name_contains.strip()}%")
    if record_kind == "subject":
        where.append("sf.subject IS NOT NULL AND sf.subject != ''")
    elif record_kind == "total":
        where.append("sf.total_type IS NOT NULL AND sf.total_type != ''")
    if subjects:
        where.append(_in_clause("sf.subject", [str(x) for x in subjects], params))
    if total_types:
        where.append(_in_clause("sf.total_type", [str(x) for x in total_types], params))
    if pids is not None:
        if not pids:
            return {"total_count": 0, "row_count": 0, "limit": effective_limit, "offset": offset, "truncated": False, "rows": []}
        where.append(_in_clause("sf.identity_id", pids, params))
    if date_from:
        where.append("COALESCE(sf.exam_date, sf.source_exam_date) >= ?")
        params.append(str(date_from))
    if date_to:
        where.append("COALESCE(sf.exam_date, sf.source_exam_date) <= ?")
        params.append(str(date_to))
    if not include_absent:
        where.append("sf.score IS NOT NULL")

    joins = (
        "FROM score_fact sf "
        "JOIN ws_student_identity si ON si.id = sf.identity_id "
        "LEFT JOIN academic_year ay ON ay.id = sf.academic_year_id "
        "LEFT JOIN administrative_class ac ON sf.data_domain = 'homeroom' AND ac.id = sf.class_ref_id "
        "LEFT JOIN teaching_class tc ON sf.data_domain = 'teaching' AND tc.id = sf.class_ref_id "
        "LEFT JOIN workspace_exam_event ev ON ev.id = sf.exam_event_id "
    )
    where_sql = " WHERE " + " AND ".join(where)

    try:
        with open_query_conn(policy) as conn:
            total_count = int(
                conn.execute(f"SELECT COUNT(*) AS c {joins}{where_sql}", params).fetchone()["c"]
            )
            raw_rows = conn.execute(
                f"SELECT "
                f"sf.id AS score_fact_id, sf.data_domain, sf.academic_year_id, ay.name AS academic_year_name, "
                f"sf.exam_event_id, ev.merged_into_id AS exam_event_merged_into_id, "
                f"sf.exam_name, sf.exam_date, sf.source_exam_date, sf.exam_date_precision, "
                f"sf.class_ref_id, "
                f"COALESCE(ac.grade, tc.grade, ev.grade) AS grade, "
                f"ac.class_num AS admin_class_num, "
                f"COALESCE(ac.label, tc.label) AS class_label, "
                f"sf.identity_id AS person_id, si.display_name AS student_name, si.xueji, "
                f"sf.subject, sf.total_type, "
                f"sf.score, sf.grade_score, sf.grade_percentile, sf.xueji_rank, sf.grade_rank, "
                f"sf.teaching_exam_id, sf.field_sources, sf.source, sf.data_revision "
                f"{joins}{where_sql} "
                f"ORDER BY COALESCE(sf.exam_date, sf.source_exam_date) DESC, sf.exam_name, sf.data_domain, sf.identity_id, sf.id "
                f"LIMIT ? OFFSET ?",
                [*params, effective_limit, offset],
            ).fetchall()

            rows: list[dict[str, Any]] = []
            for r in raw_rows:
                d = dict(r)
                d["is_absent"] = d["score"] is None
                d["metric_kind"] = "total" if d["total_type"] else "subject"
                d["field_sources"] = _parse_json_field(d["field_sources"])
                rows.append(d)
    except DatabaseUnavailableError as exc:
        return {"error": "database_unavailable", "detail": str(exc)}

    return {
        "total_count": total_count,
        "row_count": len(rows),
        "limit": effective_limit,
        "offset": offset,
        "truncated": (offset + len(rows)) < total_count,
        "notes": {
            "absence_semantics": "score 为 null 且 is_absent=true 表示缺考，切勿折算为 0；真实 0 分表现为 score=0.0 且 is_absent=false。",
            "percentile_direction": "grade_percentile 越小越靠前（表示年级前百分之几）。",
        },
        "rows": rows,
    }


# ─────────────────────── 4. 作业批次与逐人状态数据集 ───────────────────────


def get_homework_dataset(
    policy: DataAccessPolicy,
    *,
    data_domain: str | None = None,
    academic_year_id: int | None = None,
    class_id: int | None = None,
    subjects: list[str] | None = None,
    homework_types: list[str] | None = None,
    person_ids: list[int] | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    include_revoked: bool = False,
    expand_implicit_submitted: bool = False,
    limit: int | None = None,
    offset: int = 0,
) -> dict[str, Any]:
    """导出作业布置批次、逐人提交/评价状态及统计排除标记。

    - expand_implicit_submitted=False（默认）：返回匹配的作业批次（附解码后的 expected_members）
      以及 homework_submission 显式记录（紧凑高效）；
    - expand_implicit_submitted=True：按每个批次的 expected_members_json 展开完整「批次 × 应交学生」
      状态表，未登记例外记录的应交学生显式补齐 submission_status='submitted', is_implicit=True。
    """
    domains, err = _normalize_domains(data_domain, policy)
    if err:
        return err
    pids, err = _as_int_list(person_ids, "person_ids")
    if err:
        return err
    pid_set = set(pids) if pids is not None else None

    offset = max(0, int(offset or 0))
    effective_limit = policy.clamp_limit(limit)

    where: list[str] = []
    params: list[Any] = []
    where.append(_in_clause("ha.data_domain", domains, params))

    if not include_revoked:
        where.append("ha.status = 'active'")
    if academic_year_id is not None:
        where.append("ha.academic_year_id = ?")
        params.append(int(academic_year_id))
    if class_id is not None:
        where.append("ha.class_ref_id = ?")
        params.append(int(class_id))
    if subjects:
        where.append(_in_clause("ha.subject", [str(x) for x in subjects], params))
    if homework_types:
        where.append(_in_clause("ha.homework_type", [str(x) for x in homework_types], params))
    if date_from:
        where.append("ha.assigned_date >= ?")
        params.append(str(date_from))
    if date_to:
        where.append("ha.assigned_date <= ?")
        params.append(str(date_to))

    joins = (
        "FROM homework_assignment ha "
        "LEFT JOIN academic_year ay ON ay.id = ha.academic_year_id "
        "LEFT JOIN administrative_class ac ON ha.data_domain = 'homeroom' AND ac.id = ha.class_ref_id "
        "LEFT JOIN teaching_class tc ON ha.data_domain = 'teaching' AND tc.id = ha.class_ref_id "
    )
    where_sql = " WHERE " + " AND ".join(where)

    try:
        with open_query_conn(policy) as conn:
            total_assignments = int(
                conn.execute(f"SELECT COUNT(*) AS c {joins}{where_sql}", params).fetchone()["c"]
            )
            assign_rows = conn.execute(
                f"SELECT ha.id AS assignment_id, ha.data_domain, ha.class_ref_id, "
                f"COALESCE(ac.label, tc.label) AS class_label, "
                f"COALESCE(ac.grade, tc.grade) AS grade, "
                f"ha.academic_year_id, ay.name AS academic_year_name, "
                f"ha.subject, ha.homework_type, ha.assigned_date, ha.due_date, "
                f"ha.expected_members_json, ha.status, ha.revision "
                f"{joins}{where_sql} "
                f"ORDER BY ha.assigned_date DESC, ha.id DESC LIMIT ? OFFSET ?",
                [*params, effective_limit, offset],
            ).fetchall()

            assignments: list[dict[str, Any]] = []
            assignment_ids: list[int] = []
            all_member_ids: set[int] = set()
            for r in assign_rows:
                d = dict(r)
                raw_members = _parse_json_field(d.pop("expected_members_json"))
                members = [int(m) for m in raw_members] if isinstance(raw_members, list) else []
                if pid_set is not None and not (set(members) & pid_set):
                    # 若指定了 person_ids，仍保留在 submission 中出现的批次；此处暂收齐再滤
                    pass
                d["expected_members"] = members
                d["expected_count"] = len(members)
                assignments.append(d)
                assignment_ids.append(d["assignment_id"])
                all_member_ids.update(members)

            submissions: list[dict[str, Any]] = []
            exclusions: set[tuple[str, int, int]] = set()
            name_by_pid: dict[int, str | None] = {}

            if assignment_ids:
                ph_a = ",".join("?" for _ in assignment_ids)
                sub_where = [f"hs.assignment_id IN ({ph_a})"]
                sub_params: list[Any] = list(assignment_ids)
                if pids is not None:
                    if not pids:
                        sub_where.append("1 = 0")
                    else:
                        sub_where.append(_in_clause("hs.person_id", pids, sub_params))

                sub_rows = conn.execute(
                    f"SELECT hs.id AS submission_id, hs.assignment_id, hs.person_id, "
                    f"si.display_name AS student_name, hs.submission_status, "
                    f"hs.evaluation, hs.submitted_at, hs.revision "
                    f"FROM homework_submission hs "
                    f"LEFT JOIN ws_student_identity si ON si.id = hs.person_id "
                    f"WHERE {' AND '.join(sub_where)} "
                    f"ORDER BY hs.assignment_id, hs.person_id",
                    sub_params,
                ).fetchall()

                # 读取所有相关统计排除标记
                excl_rows = conn.execute(
                    f"SELECT data_domain, class_ref_id, identity_id FROM homework_stats_exclusion "
                    f"WHERE {_in_clause('data_domain', domains, [])}",
                    domains,
                ).fetchall()
                for er in excl_rows:
                    exclusions.add((er["data_domain"], int(er["class_ref_id"]), int(er["identity_id"])))

                assign_by_id = {a["assignment_id"]: a for a in assignments}
                explicit_by_pair: dict[tuple[int, int], dict[str, Any]] = {}
                for sr in sub_rows:
                    sd = dict(sr)
                    a = assign_by_id[sd["assignment_id"]]
                    sd["is_implicit"] = False
                    sd["is_stats_excluded"] = (
                        a["data_domain"],
                        int(a["class_ref_id"]),
                        int(sd["person_id"]),
                    ) in exclusions
                    explicit_by_pair[(sd["assignment_id"], int(sd["person_id"]))] = sd
                    all_member_ids.add(int(sd["person_id"]))

                if expand_implicit_submitted:
                    lookup_ids = sorted(all_member_ids & pid_set) if pid_set is not None else sorted(all_member_ids)
                    if lookup_ids:
                        ph_p = ",".join("?" for _ in lookup_ids)
                        for nr in conn.execute(
                            f"SELECT id, display_name FROM ws_student_identity WHERE id IN ({ph_p})",
                            lookup_ids,
                        ).fetchall():
                            name_by_pid[int(nr["id"])] = nr["display_name"]

                    for a in assignments:
                        aid = a["assignment_id"]
                        seen_in_batch: set[int] = set()
                        for mid in a["expected_members"]:
                            if pid_set is not None and mid not in pid_set:
                                continue
                            seen_in_batch.add(mid)
                            existing = explicit_by_pair.get((aid, mid))
                            if existing is not None:
                                submissions.append(existing)
                            else:
                                submissions.append({
                                    "submission_id": None,
                                    "assignment_id": aid,
                                    "person_id": mid,
                                    "student_name": name_by_pid.get(mid),
                                    "submission_status": "submitted",
                                    "evaluation": None,
                                    "submitted_at": None,
                                    "revision": None,
                                    "is_implicit": True,
                                    "is_stats_excluded": (
                                        a["data_domain"],
                                        int(a["class_ref_id"]),
                                        mid,
                                    ) in exclusions,
                                })
                        # 补充不在 expected_members 但有显式记录的极端情况
                        for (e_aid, e_pid), existing in explicit_by_pair.items():
                            if e_aid == aid and e_pid not in seen_in_batch:
                                submissions.append(existing)
                else:
                    submissions = list(explicit_by_pair.values())

                if pid_set is not None:
                    # 若指定了 person_ids，仅返回与这些学生相关的批次
                    relevant_aids = {s["assignment_id"] for s in submissions}
                    assignments = [
                        a for a in assignments
                        if a["assignment_id"] in relevant_aids or (set(a["expected_members"]) & pid_set)
                    ]
    except DatabaseUnavailableError as exc:
        return {"error": "database_unavailable", "detail": str(exc)}

    return {
        "total_assignments": total_assignments,
        "assignment_count": len(assignments),
        "submission_count": len(submissions),
        "expand_implicit_submitted": expand_implicit_submitted,
        "limit": effective_limit,
        "offset": offset,
        "truncated": (offset + len(assign_rows)) < total_assignments,
        "assignments": assignments,
        "submissions": submissions,
    }


# ─────────────────────── 5. 成长档案与干预目标数据集 ───────────────────────


def get_notes_and_interventions_dataset(
    policy: DataAccessPolicy,
    *,
    data_domain: str | None = None,
    person_ids: list[int] | None = None,
    categories: list[str] | None = None,
    only_interventions: bool = False,
    status: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    keyword: str | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> dict[str, Any]:
    """导出学生成长档案、谈话/家访记录以及结构化干预目标与基线。"""
    if policy.exclude_notes:
        return {
            "error": "notes_excluded_by_policy",
            "detail": "当前 MCP 实例已设置 MCP_EXCLUDE_NOTES=true，学生成长档案与干预记录不可访问。",
        }

    domains, err = _normalize_domains(data_domain, policy)
    if err:
        return err
    pids, err = _as_int_list(person_ids, "person_ids")
    if err:
        return err

    offset = max(0, int(offset or 0))
    effective_limit = policy.clamp_limit(limit)

    where: list[str] = [_in_clause("n.data_domain", domains, params := [])]
    if pids is not None:
        if not pids:
            return {"total_count": 0, "row_count": 0, "limit": effective_limit, "offset": offset, "truncated": False, "notes": []}
        where.append(_in_clause("n.person_id", pids, params))
    if categories:
        where.append(_in_clause("n.category", [str(c) for c in categories], params))
    if only_interventions:
        where.append("n.status IS NOT NULL")
    if status:
        where.append("n.status = ?")
        params.append(str(status))
    if date_from:
        where.append("n.date >= ?")
        params.append(str(date_from))
    if date_to:
        where.append("n.date <= ?")
        params.append(str(date_to))
    if keyword and keyword.strip():
        kw = f"%{keyword.strip()}%"
        where.append("(n.content LIKE ? OR n.follow_up LIKE ? OR n.problem LIKE ? OR n.measures LIKE ?)")
        params.extend([kw, kw, kw, kw])

    where_sql = " WHERE " + " AND ".join(where)

    try:
        with open_query_conn(policy) as conn:
            total_count = int(
                conn.execute(f"SELECT COUNT(*) AS c FROM ws_student_note n{where_sql}", params).fetchone()["c"]
            )
            note_rows = conn.execute(
                f"SELECT n.id AS note_id, n.data_domain, n.person_id, si.display_name AS student_name, "
                f"n.date, n.category, n.content, n.follow_up, n.follow_up_done, "
                f"n.problem, n.subject_scope, n.measures, n.target_metric, n.baseline_value, "
                f"n.start_date, n.review_date, n.status, n.source, n.created_at, n.updated_at "
                f"FROM ws_student_note n "
                f"LEFT JOIN ws_student_identity si ON si.id = n.person_id "
                f"{where_sql} "
                f"ORDER BY n.date DESC, n.id DESC LIMIT ? OFFSET ?",
                [*params, effective_limit, offset],
            ).fetchall()

            notes: list[dict[str, Any]] = []
            note_ids: list[int] = []
            for r in note_rows:
                d = dict(r)
                d["follow_up_done"] = bool(d["follow_up_done"])
                d["baseline_value"] = _parse_json_field(d["baseline_value"])
                d["is_intervention"] = d["status"] is not None
                d["targets"] = []
                notes.append(d)
                note_ids.append(d["note_id"])

            if note_ids:
                ph = ",".join("?" for _ in note_ids)
                targets_by_note: dict[int, list[dict[str, Any]]] = {nid: [] for nid in note_ids}
                for tr in conn.execute(
                    f"SELECT id, note_id, metric, baseline_value, status, closed_at "
                    f"FROM ws_intervention_target WHERE note_id IN ({ph}) ORDER BY id",
                    note_ids,
                ).fetchall():
                    td = dict(tr)
                    td["baseline_value"] = _parse_json_field(td["baseline_value"])
                    nid = td.pop("note_id")
                    targets_by_note[nid].append(td)
                for n in notes:
                    n["targets"] = targets_by_note[n["note_id"]]
    except DatabaseUnavailableError as exc:
        return {"error": "database_unavailable", "detail": str(exc)}

    return {
        "total_count": total_count,
        "row_count": len(notes),
        "limit": effective_limit,
        "offset": offset,
        "truncated": (offset + len(notes)) < total_count,
        "notes": notes,
    }


# ─────────────────────── 6. 官方基准与质量分析原始表 ───────────────────────


_BENCHMARK_TYPES = frozenset({
    "all",
    "class_averages",
    "rank_bands",
    "teaching_quality",
    "comparison_rosters",
    "thresholds",
})


def get_official_benchmarks_dataset(
    policy: DataAccessPolicy,
    *,
    benchmark_type: str = "all",
    data_domain: str | None = None,
    academic_year_id: int | None = None,
    grade: int | None = None,
    exam_name: str | None = None,
    subject: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """导出全年级官方班级均分表、名次段表、教学单科质量表、对照名册与系统参考阈值。"""
    if benchmark_type not in _BENCHMARK_TYPES:
        return {
            "error": "invalid_param",
            "detail": f"benchmark_type 必须为 {', '.join(sorted(_BENCHMARK_TYPES))}",
        }
    domains, err = _normalize_domains(data_domain, policy)
    if err:
        return err

    effective_limit = policy.clamp_limit(limit)
    out: dict[str, Any] = {"benchmark_type": benchmark_type}

    try:
        with open_query_conn(policy) as conn:
            if benchmark_type in ("all", "class_averages"):
                w = [_in_clause("ca.data_domain", domains, p := [])]
                if academic_year_id is not None:
                    w.append("ca.academic_year_id = ?")
                    p.append(int(academic_year_id))
                if grade is not None:
                    w.append("ca.grade = ?")
                    p.append(int(grade))
                if exam_name:
                    w.append("ca.exam_name LIKE ?")
                    p.append(f"%{exam_name}%")
                rows = conn.execute(
                    f"SELECT ca.id, ca.data_domain, ca.academic_year_id, ay.name AS academic_year_name, "
                    f"ca.exam_name, ca.exam_event_id, ca.exam_date, ca.grade, ca.class_type, "
                    f"ca.class_num, ca.teacher_name, ca.subject_averages, ca.total_averages, ca.source "
                    f"FROM workspace_class_average ca "
                    f"LEFT JOIN academic_year ay ON ay.id = ca.academic_year_id "
                    f"WHERE {' AND '.join(w)} "
                    f"ORDER BY ca.exam_date DESC, ca.exam_name, ca.grade, ca.class_num LIMIT ?",
                    [*p, effective_limit],
                ).fetchall()
                out["class_averages"] = [
                    {
                        **dict(r),
                        "subject_averages": _parse_json_field(r["subject_averages"]),
                        "total_averages": _parse_json_field(r["total_averages"]),
                    }
                    for r in rows
                ]

            if benchmark_type in ("all", "rank_bands"):
                w = [_in_clause("rb.data_domain", domains, p := [])]
                if academic_year_id is not None:
                    w.append("rb.academic_year_id = ?")
                    p.append(int(academic_year_id))
                if grade is not None:
                    w.append("rb.grade = ?")
                    p.append(int(grade))
                if exam_name:
                    w.append("rb.exam_name LIKE ?")
                    p.append(f"%{exam_name}%")
                rows = conn.execute(
                    f"SELECT rb.id, rb.data_domain, rb.academic_year_id, ay.name AS academic_year_name, "
                    f"rb.exam_name, rb.exam_event_id, rb.exam_date, rb.grade, rb.total_type, "
                    f"rb.class_num, rb.teacher_name, rb.bands, rb.source "
                    f"FROM workspace_rank_band rb "
                    f"LEFT JOIN academic_year ay ON ay.id = rb.academic_year_id "
                    f"WHERE {' AND '.join(w)} "
                    f"ORDER BY rb.exam_date DESC, rb.exam_name, rb.total_type, rb.class_num LIMIT ?",
                    [*p, effective_limit],
                ).fetchall()
                out["rank_bands"] = [
                    {**dict(r), "bands": _parse_json_field(r["bands"])}
                    for r in rows
                ]

            if benchmark_type in ("all", "teaching_quality") and "teaching" in domains:
                w = ["1 = 1"]
                p = []
                if academic_year_id is not None:
                    w.append("tes.academic_year_id = ?")
                    p.append(int(academic_year_id))
                if grade is not None:
                    w.append("tes.grade = ?")
                    p.append(int(grade))
                if exam_name:
                    w.append("tes.exam_name LIKE ?")
                    p.append(f"%{exam_name}%")
                if subject:
                    w.append("tes.subject = ?")
                    p.append(str(subject))

                scopes = conn.execute(
                    f"SELECT tes.id AS teaching_exam_id, tes.academic_year_id, ay.name AS academic_year_name, "
                    f"tes.grade, tes.subject, tes.exam_name, tes.exam_event_id, tes.exam_date, "
                    f"tes.class_snapshot, tes.aggregates "
                    f"FROM teaching_exam_scope tes "
                    f"LEFT JOIN academic_year ay ON ay.id = tes.academic_year_id "
                    f"WHERE {' AND '.join(w)} "
                    f"ORDER BY tes.exam_date DESC, tes.id DESC LIMIT ?",
                    [*p, effective_limit],
                ).fetchall()
                scope_list: list[dict[str, Any]] = []
                scope_ids: list[int] = []
                for s in scopes:
                    sd = dict(s)
                    sd["class_snapshot"] = _parse_json_field(sd["class_snapshot"])
                    sd["aggregates"] = _parse_json_field(sd["aggregates"])
                    sd["class_qualities"] = []
                    scope_list.append(sd)
                    scope_ids.append(sd["teaching_exam_id"])

                if scope_ids:
                    ph = ",".join("?" for _ in scope_ids)
                    q_by_exam: dict[int, list[dict[str, Any]]] = {eid: [] for eid in scope_ids}
                    for qr in conn.execute(
                        f"SELECT id, exam_id, class_kind, class_label, metrics, source "
                        f"FROM teaching_class_quality WHERE exam_id IN ({ph}) "
                        f"ORDER BY class_kind, class_label",
                        scope_ids,
                    ).fetchall():
                        qd = dict(qr)
                        qd["metrics"] = _parse_json_field(qd["metrics"])
                        qd["source"] = _parse_json_field(qd["source"])
                        eid = qd.pop("exam_id")
                        q_by_exam[eid].append(qd)
                    for sd in scope_list:
                        sd["class_qualities"] = q_by_exam[sd["teaching_exam_id"]]
                out["teaching_quality"] = scope_list

            if benchmark_type in ("all", "comparison_rosters") and "teaching" in domains:
                w = ["1 = 1"]
                p = []
                if academic_year_id is not None:
                    w.append("tcr.academic_year_id = ?")
                    p.append(int(academic_year_id))
                if grade is not None:
                    w.append("tcr.grade = ?")
                    p.append(int(grade))
                if subject:
                    w.append("tcr.subject = ?")
                    p.append(str(subject))
                rows = conn.execute(
                    f"SELECT tcr.id, tcr.academic_year_id, ay.name AS academic_year_name, "
                    f"tcr.grade, tcr.subject, tcr.version, tcr.source_exam_date, tcr.classes "
                    f"FROM teaching_comparison_roster tcr "
                    f"LEFT JOIN academic_year ay ON ay.id = tcr.academic_year_id "
                    f"WHERE {' AND '.join(w)} "
                    f"ORDER BY tcr.academic_year_id DESC, tcr.version DESC LIMIT ?",
                    [*p, effective_limit],
                ).fetchall()
                out["comparison_rosters"] = [
                    {**dict(r), "classes": _parse_json_field(r["classes"])}
                    for r in rows
                ]

            if benchmark_type in ("all", "thresholds"):
                ac_rows = conn.execute(
                    "SELECT id, high_score_max, critical_min, critical_max, weak_min, updated_at FROM analysis_config"
                ).fetchall()
                dc_rows = conn.execute(
                    "SELECT id, direction_rank_change, streak_rank_change, updated_at FROM diagnosis_threshold_config"
                ).fetchall()
                out["thresholds"] = {
                    "analysis_config": [dict(r) for r in ac_rows],
                    "diagnosis_threshold_config": [dict(r) for r in dc_rows],
                    "note": "以上仅为应用内置分析所使用的参考阈值，外部智能体可完全独立定义自己的分段与统计口径。",
                }
    except DatabaseUnavailableError as exc:
        return {"error": "database_unavailable", "detail": str(exc)}

    return out
