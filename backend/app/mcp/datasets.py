"""多维结构化原始数据集与通用表查询实现。

所有查询独立于应用内置分析 service（不依赖 app/api/chat_tools.py），直接经三层加固只读
SQLite 连接输出完整、细粒度、带清晰语义的原始记录，便于外部智能体自行执行任意统计建模。
"""

from __future__ import annotations

import calendar
import json
import re
import sqlite3
from typing import Any

from app.mcp.config import DataAccessPolicy, VALID_DOMAINS
from app.mcp.readonly_db import (
    DatabaseUnavailableError,
    open_metadata_conn,
    open_query_conn,
    quote_ident,
    table_domain_filter_sql,
)
from app.mcp.schema_catalog import get_visible_table_map

_YEAR_MONTH_RE = re.compile(r"^(\d{4})-(\d{2})$")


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


def _parse_expected_member_ids(raw: Any) -> list[int]:
    """解析 expected_members_json，兼容裸数组 [42, 43] 与对象格式 {"person_ids": [42, 43]}。"""
    parsed = _parse_json_field(raw)
    if isinstance(parsed, dict):
        parsed = parsed.get("person_ids")
    if not isinstance(parsed, list):
        return []
    out: list[int] = []
    for item in parsed:
        if isinstance(item, bool):
            continue
        try:
            out.append(int(item))
        except (TypeError, ValueError):
            continue
    return out


# SQLite 规范化表达式：兼容裸数组 [42, 43] 与对象封装 {"person_ids": [42, 43]}，非法 JSON 兜底为 '[]'
_NORMALIZED_EXPECTED_ARRAY_SQL = (
    "(CASE "
    "WHEN json_valid(ha.expected_members_json) AND json_type(ha.expected_members_json) = 'array' "
    "THEN ha.expected_members_json "
    "WHEN json_valid(ha.expected_members_json) AND json_type(ha.expected_members_json, '$.person_ids') = 'array' "
    "THEN json_extract(ha.expected_members_json, '$.person_ids') "
    "ELSE '[]' END)"
)


def _normalize_date_bound(
    value: str | None,
    *,
    param_name: str,
    is_upper: bool,
) -> tuple[str | None, dict[str, Any] | None]:
    """规范化日期边界：支持 YYYY-MM-DD 或 YYYY-MM；当上界为 YYYY-MM 时扩展到该月最后一天。"""
    if value is None:
        return None, None
    text = str(value).strip()
    if not text:
        return None, None
    m = _YEAR_MONTH_RE.match(text)
    if m:
        year, month = int(m.group(1)), int(m.group(2))
        if not (1 <= month <= 12):
            return None, {
                "error": "invalid_param",
                "detail": f"{param_name}={text!r} 月份非法，必须在 01..12 之间",
            }
        if is_upper:
            last_day = calendar.monthrange(year, month)[1]
            return f"{year:04d}-{month:02d}-{last_day:02d}", None
        return text, None
    return text, None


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
    """面向任意允许访问的数据表的通用结构化过滤、投影与分页查询（含统一单域父表隔离）。"""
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

    # 统一单域隔离规则（涵盖直接 data_domain 列、父表归属子表及域专属表）
    domain_where, domain_params = table_domain_filter_sql(
        table,
        policy,
        has_data_domain=meta["has_data_domain"],
    )
    if domain_where:
        where_clauses.append(domain_where)
        params.extend(domain_params)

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

    extra_allowed = frozenset({table}) if (not policy.all_domains_allowed and meta["has_data_domain"]) else None

    with open_query_conn(policy, extra_allowed_tables=extra_allowed) as conn:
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
            return {
                "total_count": 0,
                "row_count": 0,
                "limit": effective_limit,
                "offset": offset,
                "truncated": False,
                "students": [],
                "cross_domain_links": [],
            }
        where.append(_in_clause("si.id", pids, params))

    if name_query and name_query.strip():
        q = f"%{name_query.strip()}%"
        where.append(
            "(si.display_name LIKE ? OR EXISTS ("
            "SELECT 1 FROM ws_student_alias sa WHERE sa.identity_id = si.id AND sa.alias_value LIKE ?))"
        )
        params.extend([q, q])

    # 按学年/年级/班级过滤学生集合（同时兼容行政班与教学班，仅引用允许域对应的表）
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
    norm_from, err = _normalize_date_bound(date_from, param_name="date_from", is_upper=False)
    if err:
        return err
    norm_to, err = _normalize_date_bound(date_to, param_name="date_to", is_upper=True)
    if err:
        return err
    if record_kind not in ("all", "subject", "total"):
        return {
            "error": "invalid_param",
            "detail": "record_kind 必须为 'all'、'subject' 或 'total'",
        }

    offset = max(0, int(offset or 0))
    effective_limit = policy.clamp_limit(limit)

    include_homeroom = "homeroom" in domains
    include_teaching = "teaching" in domains

    join_parts = [
        "FROM score_fact sf",
        "JOIN ws_student_identity si ON si.id = sf.identity_id",
        "LEFT JOIN academic_year ay ON ay.id = sf.academic_year_id",
        "LEFT JOIN workspace_exam_event ev ON ev.id = sf.exam_event_id",
    ]
    grade_exprs: list[str] = []
    label_exprs: list[str] = []
    admin_class_num_expr = "NULL"

    if include_homeroom:
        join_parts.append("LEFT JOIN administrative_class ac ON sf.data_domain = 'homeroom' AND ac.id = sf.class_ref_id")
        grade_exprs.append("ac.grade")
        label_exprs.append("ac.label")
        admin_class_num_expr = "ac.class_num"
    if include_teaching:
        join_parts.append("LEFT JOIN teaching_class tc ON sf.data_domain = 'teaching' AND tc.id = sf.class_ref_id")
        grade_exprs.append("tc.grade")
        label_exprs.append("tc.label")

    grade_exprs.append("ev.grade")
    grade_sql = f"COALESCE({', '.join(grade_exprs)})" if len(grade_exprs) > 1 else grade_exprs[0]
    class_label_sql = f"COALESCE({', '.join(label_exprs)})" if len(label_exprs) > 1 else (label_exprs[0] if label_exprs else "NULL")

    where: list[str] = []
    params: list[Any] = []
    where.append(_in_clause("sf.data_domain", domains, params))

    if academic_year_id is not None:
        where.append("sf.academic_year_id = ?")
        params.append(int(academic_year_id))
    if grade is not None:
        where.append(f"{grade_sql} = ?")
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
            return {
                "total_count": 0,
                "row_count": 0,
                "limit": effective_limit,
                "offset": offset,
                "truncated": False,
                "rows": [],
            }
        where.append(_in_clause("sf.identity_id", pids, params))
    if norm_from:
        where.append("COALESCE(sf.exam_date, sf.source_exam_date) >= ?")
        params.append(norm_from)
    if norm_to:
        where.append("COALESCE(sf.exam_date, sf.source_exam_date) <= ?")
        params.append(norm_to)
    if not include_absent:
        where.append("sf.score IS NOT NULL")

    joins = " ".join(join_parts) + " "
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
                f"{grade_sql} AS grade, "
                f"{admin_class_num_expr} AS admin_class_num, "
                f"{class_label_sql} AS class_label, "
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


def _resolve_migrated_expected_rosters(
    conn: sqlite3.Connection,
    migrated_batches: list[dict[str, Any]],
) -> dict[int, list[int]]:
    """批量恢复 migration: 历史作业批次的应交名单（与 app/api/homework.py::_legacy_expected_ids_batch 同口径）。"""
    result: dict[int, list[int]] = {}
    homeroom_batches = [b for b in migrated_batches if b["data_domain"] == "homeroom"]
    teaching_batches = [b for b in migrated_batches if b["data_domain"] == "teaching"]

    for batches, table_name, class_col in (
        (homeroom_batches, "enrollment", "admin_class_id"),
        (teaching_batches, "teaching_class_member", "teaching_class_id"),
    ):
        if not batches:
            continue
        class_ids = sorted({int(b["class_ref_id"]) for b in batches})
        dates = [str(b["assigned_date"])[:10] for b in batches]
        min_d, max_d = min(dates), max(dates)
        ph = ",".join("?" for _ in class_ids)
        rows = conn.execute(
            f"SELECT identity_id, {class_col} AS cls_id, "
            f"SUBSTR(valid_from, 1, 10) AS vf, "
            f"CASE WHEN valid_to IS NULL THEN NULL ELSE SUBSTR(valid_to, 1, 10) END AS vt "
            f"FROM {table_name} "
            f"WHERE {class_col} IN ({ph}) "
            f"AND SUBSTR(valid_from, 1, 10) <= ? "
            f"AND (valid_to IS NULL OR SUBSTR(valid_to, 1, 10) >= ?)",
            [*class_ids, max_d, min_d],
        ).fetchall()
        for b in batches:
            ad = str(b["assigned_date"])[:10]
            cid = int(b["class_ref_id"])
            result[b["assignment_id"]] = sorted({
                int(r["identity_id"])
                for r in rows
                if int(r["cls_id"]) == cid
                and r["vf"] <= ad
                and (r["vt"] is None or r["vt"] >= ad)
            })
    return result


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

    - 指定 person_ids 时，先在 SQL 层按「显式提交记录 / expected_members_json 快照 /
      migration: 历史批次布置日名册」过滤后再计数与分页，保证 total_assignments、分页与结果完全一致；
    - 对 migration: 开头且 expected_members_json 为空的历史迁移批次，自动按布置日班级有效成员
      还原应交名单，并标注 expected_members_source；
    - expand_implicit_submitted=True 时按还原后的完整应交名单展开隐式已交记录。
    - homework_types 参数按"批次内容"匹配（#14 起作业种类废弃：content 优先、
      历史种类回退；新批次 homework_type 列恒 NULL，content 为作业内容）。
    """
    domains, err = _normalize_domains(data_domain, policy)
    if err:
        return err
    pids, err = _as_int_list(person_ids, "person_ids")
    if err:
        return err
    norm_from, err = _normalize_date_bound(date_from, param_name="date_from", is_upper=False)
    if err:
        return err
    norm_to, err = _normalize_date_bound(date_to, param_name="date_to", is_upper=True)
    if err:
        return err

    pid_set = set(pids) if pids is not None else None
    offset = max(0, int(offset or 0))
    effective_limit = policy.clamp_limit(limit)

    if pids is not None and not pids:
        return {
            "total_assignments": 0,
            "assignment_count": 0,
            "submission_count": 0,
            "expand_implicit_submitted": expand_implicit_submitted,
            "limit": effective_limit,
            "offset": offset,
            "truncated": False,
            "assignments": [],
            "submissions": [],
        }

    include_homeroom = "homeroom" in domains
    include_teaching = "teaching" in domains

    join_parts = [
        "FROM homework_assignment ha",
        "LEFT JOIN academic_year ay ON ay.id = ha.academic_year_id",
    ]
    label_exprs: list[str] = []
    grade_exprs: list[str] = []
    if include_homeroom:
        join_parts.append("LEFT JOIN administrative_class ac ON ha.data_domain = 'homeroom' AND ac.id = ha.class_ref_id")
        label_exprs.append("ac.label")
        grade_exprs.append("ac.grade")
    if include_teaching:
        join_parts.append("LEFT JOIN teaching_class tc ON ha.data_domain = 'teaching' AND tc.id = ha.class_ref_id")
        label_exprs.append("tc.label")
        grade_exprs.append("tc.grade")

    class_label_sql = f"COALESCE({', '.join(label_exprs)})" if len(label_exprs) > 1 else (label_exprs[0] if label_exprs else "NULL")
    grade_sql = f"COALESCE({', '.join(grade_exprs)})" if len(grade_exprs) > 1 else (grade_exprs[0] if grade_exprs else "NULL")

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
        # #14（2026-12-24）作业种类废弃：筛选参数按"批次内容"匹配
        # （ha.content 优先、历史种类回退），与 API 读侧口径一致
        content_clauses = []
        for x in homework_types:
            content_clauses.append(
                "(COALESCE(TRIM(ha.content), TRIM(ha.homework_type)) = ?)"
            )
            params.append(str(x))
        where.append("(" + " OR ".join(content_clauses) + ")")
    if norm_from:
        where.append("ha.assigned_date >= ?")
        params.append(norm_from)
    if norm_to:
        where.append("ha.assigned_date <= ?")
        params.append(norm_to)

    # 分页前在 SQL 层直接按目标学生过滤批次（涵盖显式提交、快照名单与迁移历史批次布置日名册）
    if pids is not None:
        pid_ph = ",".join("?" for _ in pids)
        person_branches: list[str] = []

        # (a) 显式提交/例外记录
        person_branches.append(
            f"EXISTS (SELECT 1 FROM homework_submission hs_f "
            f"WHERE hs_f.assignment_id = ha.id AND hs_f.person_id IN ({pid_ph}))"
        )
        params.extend(pids)

        # (b) expected_members_json 应交快照（同时兼容裸数组 [42, 43] 与对象格式 {"person_ids": [42, 43]}）
        person_branches.append(
            f"EXISTS ("
            f"SELECT 1 FROM json_each({_NORMALIZED_EXPECTED_ARRAY_SQL}) je_f "
            f"WHERE CAST(je_f.value AS INTEGER) IN ({pid_ph}))"
        )
        params.extend(pids)

        # (c) migration: 历史批次（且无有效快照名单）按布置当日有效在籍名册匹配；有有效快照时优先使用快照
        empty_migrated_sql = (
            f"(ha.batch_token LIKE 'migration:%' AND json_array_length({_NORMALIZED_EXPECTED_ARRAY_SQL}) = 0)"
        )
        if include_homeroom:
            person_branches.append(
                f"(ha.data_domain = 'homeroom' AND {empty_migrated_sql} AND EXISTS ("
                f"SELECT 1 FROM enrollment e_f "
                f"WHERE e_f.admin_class_id = ha.class_ref_id "
                f"AND e_f.identity_id IN ({pid_ph}) "
                f"AND SUBSTR(e_f.valid_from, 1, 10) <= SUBSTR(ha.assigned_date, 1, 10) "
                f"AND (e_f.valid_to IS NULL OR SUBSTR(e_f.valid_to, 1, 10) >= SUBSTR(ha.assigned_date, 1, 10))))"
            )
            params.extend(pids)
        if include_teaching:
            person_branches.append(
                f"(ha.data_domain = 'teaching' AND {empty_migrated_sql} AND EXISTS ("
                f"SELECT 1 FROM teaching_class_member tm_f "
                f"WHERE tm_f.teaching_class_id = ha.class_ref_id "
                f"AND tm_f.identity_id IN ({pid_ph}) "
                f"AND SUBSTR(tm_f.valid_from, 1, 10) <= SUBSTR(ha.assigned_date, 1, 10) "
                f"AND (tm_f.valid_to IS NULL OR SUBSTR(tm_f.valid_to, 1, 10) >= SUBSTR(ha.assigned_date, 1, 10))))"
            )
            params.extend(pids)

        where.append("(" + " OR ".join(person_branches) + ")")

    joins = " ".join(join_parts) + " "
    where_sql = " WHERE " + " AND ".join(where)

    try:
        with open_query_conn(policy) as conn:
            total_assignments = int(
                conn.execute(f"SELECT COUNT(*) AS c {joins}{where_sql}", params).fetchone()["c"]
            )
            assign_rows = conn.execute(
                f"SELECT ha.id AS assignment_id, ha.data_domain, ha.class_ref_id, "
                f"{class_label_sql} AS class_label, "
                f"{grade_sql} AS grade, "
                f"ha.academic_year_id, ay.name AS academic_year_name, "
                f"ha.subject, ha.homework_type, ha.content, ha.source, "
                f"ha.assigned_date, ha.due_date, "
                f"ha.batch_token, ha.expected_members_json, ha.status, ha.revision "
                f"{joins}{where_sql} "
                f"ORDER BY ha.assigned_date DESC, ha.id DESC LIMIT ? OFFSET ?",
                [*params, effective_limit, offset],
            ).fetchall()

            assignments: list[dict[str, Any]] = []
            migrated_needing_roster: list[dict[str, Any]] = []
            for r in assign_rows:
                d = dict(r)
                members = _parse_expected_member_ids(d.pop("expected_members_json"))
                batch_token = str(d.get("batch_token") or "")
                d["expected_members"] = members
                d["expected_count"] = len(members)
                d["expected_members_source"] = "snapshot"
                assignments.append(d)
                if not members and batch_token.startswith("migration:"):
                    migrated_needing_roster.append(d)

            # 批量恢复 migration: 历史批次的布置日班级有效名册
            if migrated_needing_roster:
                resolved_map = _resolve_migrated_expected_rosters(conn, migrated_needing_roster)
                for a in migrated_needing_roster:
                    restored = resolved_map.get(a["assignment_id"], [])
                    a["expected_members"] = restored
                    a["expected_count"] = len(restored)
                    a["expected_members_source"] = (
                        "event_date_roster" if restored else "event_date_roster_empty"
                    )

            assignment_ids = [a["assignment_id"] for a in assignments]
            all_member_ids: set[int] = set()
            for a in assignments:
                all_member_ids.update(a["expected_members"])

            submissions: list[dict[str, Any]] = []
            exclusions: set[tuple[str, int, int]] = set()
            name_by_pid: dict[int, str | None] = {}

            if assignment_ids:
                ph_a = ",".join("?" for _ in assignment_ids)
                sub_where = [f"hs.assignment_id IN ({ph_a})"]
                sub_params: list[Any] = list(assignment_ids)
                if pids is not None:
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

                excl_params: list[Any] = []
                excl_where = _in_clause("data_domain", domains, excl_params)
                excl_rows = conn.execute(
                    f"SELECT data_domain, class_ref_id, identity_id "
                    f"FROM homework_stats_exclusion WHERE {excl_where}",
                    excl_params,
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
                        # 补充不在 expected_members 但有显式记录的历史保留行
                        for (e_aid, e_pid), existing in explicit_by_pair.items():
                            if e_aid == aid and e_pid not in seen_in_batch:
                                submissions.append(existing)
                else:
                    submissions = list(explicit_by_pair.values())
    except DatabaseUnavailableError as exc:
        return {"error": "database_unavailable", "detail": str(exc)}

    return {
        "total_assignments": total_assignments,
        "assignment_count": len(assignments),
        "submission_count": len(submissions),
        "expand_implicit_submitted": expand_implicit_submitted,
        "limit": effective_limit,
        "offset": offset,
        "truncated": (offset + len(assignments)) < total_assignments,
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
    norm_from, err = _normalize_date_bound(date_from, param_name="date_from", is_upper=False)
    if err:
        return err
    norm_to, err = _normalize_date_bound(date_to, param_name="date_to", is_upper=True)
    if err:
        return err

    offset = max(0, int(offset or 0))
    effective_limit = policy.clamp_limit(limit)

    where: list[str] = [_in_clause("n.data_domain", domains, params := [])]
    if pids is not None:
        if not pids:
            return {
                "total_count": 0,
                "row_count": 0,
                "limit": effective_limit,
                "offset": offset,
                "truncated": False,
                "notes": [],
            }
        where.append(_in_clause("n.person_id", pids, params))
    if categories:
        where.append(_in_clause("n.category", [str(c) for c in categories], params))
    if only_interventions:
        where.append("n.status IS NOT NULL")
    if status:
        where.append("n.status = ?")
        params.append(str(status))
    if norm_from:
        where.append("n.date >= ?")
        params.append(norm_from)
    if norm_to:
        where.append("n.date <= ?")
        params.append(norm_to)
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


def _section_page_meta(total_count: int, row_count: int, limit: int, offset: int) -> dict[str, Any]:
    truncated = (offset + row_count) < total_count
    return {
        "total_count": total_count,
        "row_count": row_count,
        "limit": limit,
        "offset": offset,
        "truncated": truncated,
        "next_offset": (offset + row_count) if truncated else None,
    }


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
    offset: int = 0,
) -> dict[str, Any]:
    """导出全年级官方班级均分表、名次段表、教学单科质量表、对照名册与系统参考阈值。

    分页与截断语义：
    - 指定单一分页类 benchmark_type（class_averages / rank_bands / teaching_quality /
      comparison_rosters）时，使用唯一主键作为尾键稳定排序，顶层直接返回 total_count、
      row_count、limit、offset、truncated、next_offset 以及 pagination[<type>]；
    - benchmark_type='all' 时，各分页分区独立应用同一 (limit, offset) 并分别在
      pagination[<section>] 中汇报各自的 total_count、row_count、truncated 与 next_offset；
      顶层 truncated 表示是否存在任一分区被截断，调用方可据此针对具体 benchmark_type 翻页取全。
    """
    if benchmark_type not in _BENCHMARK_TYPES:
        return {
            "error": "invalid_param",
            "detail": f"benchmark_type 必须为 {', '.join(sorted(_BENCHMARK_TYPES))}",
        }
    domains, err = _normalize_domains(data_domain, policy)
    if err:
        return err

    offset = max(0, int(offset or 0))
    effective_limit = policy.clamp_limit(limit)
    pagination: dict[str, dict[str, Any]] = {}
    out: dict[str, Any] = {
        "benchmark_type": benchmark_type,
        "limit": effective_limit,
        "offset": offset,
    }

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
                where_sql = " AND ".join(w)
                total = int(
                    conn.execute(
                        f"SELECT COUNT(*) AS c FROM workspace_class_average ca WHERE {where_sql}",
                        p,
                    ).fetchone()["c"]
                )
                rows = conn.execute(
                    f"SELECT ca.id, ca.data_domain, ca.academic_year_id, ay.name AS academic_year_name, "
                    f"ca.exam_name, ca.exam_event_id, ca.exam_date, ca.grade, ca.class_type, "
                    f"ca.class_num, ca.teacher_name, ca.subject_averages, ca.total_averages, ca.source "
                    f"FROM workspace_class_average ca "
                    f"LEFT JOIN academic_year ay ON ay.id = ca.academic_year_id "
                    f"WHERE {where_sql} "
                    f"ORDER BY ca.exam_date DESC, ca.exam_name ASC, ca.grade ASC, ca.class_num ASC, ca.id DESC "
                    f"LIMIT ? OFFSET ?",
                    [*p, effective_limit, offset],
                ).fetchall()
                out["class_averages"] = [
                    {
                        **dict(r),
                        "subject_averages": _parse_json_field(r["subject_averages"]),
                        "total_averages": _parse_json_field(r["total_averages"]),
                    }
                    for r in rows
                ]
                pagination["class_averages"] = _section_page_meta(
                    total, len(out["class_averages"]), effective_limit, offset
                )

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
                where_sql = " AND ".join(w)
                total = int(
                    conn.execute(
                        f"SELECT COUNT(*) AS c FROM workspace_rank_band rb WHERE {where_sql}",
                        p,
                    ).fetchone()["c"]
                )
                rows = conn.execute(
                    f"SELECT rb.id, rb.data_domain, rb.academic_year_id, ay.name AS academic_year_name, "
                    f"rb.exam_name, rb.exam_event_id, rb.exam_date, rb.grade, rb.total_type, "
                    f"rb.class_num, rb.teacher_name, rb.bands, rb.source "
                    f"FROM workspace_rank_band rb "
                    f"LEFT JOIN academic_year ay ON ay.id = rb.academic_year_id "
                    f"WHERE {where_sql} "
                    f"ORDER BY rb.exam_date DESC, rb.exam_name ASC, rb.total_type ASC, rb.class_num ASC, rb.id DESC "
                    f"LIMIT ? OFFSET ?",
                    [*p, effective_limit, offset],
                ).fetchall()
                out["rank_bands"] = [
                    {**dict(r), "bands": _parse_json_field(r["bands"])}
                    for r in rows
                ]
                pagination["rank_bands"] = _section_page_meta(
                    total, len(out["rank_bands"]), effective_limit, offset
                )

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
                where_sql = " AND ".join(w)
                total = int(
                    conn.execute(
                        f"SELECT COUNT(*) AS c FROM teaching_exam_scope tes WHERE {where_sql}",
                        p,
                    ).fetchone()["c"]
                )
                scopes = conn.execute(
                    f"SELECT tes.id AS teaching_exam_id, tes.academic_year_id, ay.name AS academic_year_name, "
                    f"tes.grade, tes.subject, tes.exam_name, tes.exam_event_id, tes.exam_date, "
                    f"tes.class_snapshot, tes.aggregates "
                    f"FROM teaching_exam_scope tes "
                    f"LEFT JOIN academic_year ay ON ay.id = tes.academic_year_id "
                    f"WHERE {where_sql} "
                    f"ORDER BY tes.exam_date DESC, tes.id DESC LIMIT ? OFFSET ?",
                    [*p, effective_limit, offset],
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
                        f"ORDER BY class_kind, class_label, id",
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
                pagination["teaching_quality"] = _section_page_meta(
                    total, len(scope_list), effective_limit, offset
                )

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
                where_sql = " AND ".join(w)
                total = int(
                    conn.execute(
                        f"SELECT COUNT(*) AS c FROM teaching_comparison_roster tcr WHERE {where_sql}",
                        p,
                    ).fetchone()["c"]
                )
                rows = conn.execute(
                    f"SELECT tcr.id, tcr.academic_year_id, ay.name AS academic_year_name, "
                    f"tcr.grade, tcr.subject, tcr.version, tcr.source_exam_date, tcr.classes "
                    f"FROM teaching_comparison_roster tcr "
                    f"LEFT JOIN academic_year ay ON ay.id = tcr.academic_year_id "
                    f"WHERE {where_sql} "
                    f"ORDER BY tcr.academic_year_id DESC, tcr.version DESC, tcr.id DESC "
                    f"LIMIT ? OFFSET ?",
                    [*p, effective_limit, offset],
                ).fetchall()
                out["comparison_rosters"] = [
                    {**dict(r), "classes": _parse_json_field(r["classes"])}
                    for r in rows
                ]
                pagination["comparison_rosters"] = _section_page_meta(
                    total, len(out["comparison_rosters"]), effective_limit, offset
                )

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

    out["pagination"] = pagination
    if benchmark_type in pagination:
        sec = pagination[benchmark_type]
        out["total_count"] = sec["total_count"]
        out["row_count"] = sec["row_count"]
        out["truncated"] = sec["truncated"]
        out["next_offset"] = sec["next_offset"]
    else:
        out["truncated"] = any(sec["truncated"] for sec in pagination.values())
        if benchmark_type == "all" and pagination:
            out["pagination_note"] = (
                "all 模式下 limit/offset 独立作用于各分页分区（见 pagination 字段）；"
                "若某分区 truncated=true，请显式指定对应 benchmark_type 并传入其 next_offset 翻页取全。"
            )
    return out
