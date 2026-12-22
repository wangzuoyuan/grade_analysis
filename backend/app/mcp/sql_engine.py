"""受控只读 SQLite 分析引擎（execute_readonly_sql）。

面向外部智能体提供完全自由的多表 JOIN、CTE、窗口函数、JSON 展开与自定义聚合能力，
同时通过四重防线确保绝对只读与资源可控：
1. 词法级单语句校验 + 仅允许 SELECT / WITH 开头；
2. SQLite URI `mode=ro` + `PRAGMA query_only=ON`；
3. C 级 `set_authorizer` 强制拦截写操作、DDL、PRAGMA、ATTACH 与隐藏/受限表；
4. `set_progress_handler` 超时中断 + 行数上限截断；
5. 输出重名列自动消歧（同步更新 columns 与 renamed_columns），绝不静默覆盖数据。
"""

from __future__ import annotations

import sqlite3
import time
from typing import Any

from app.mcp.config import DataAccessPolicy
from app.mcp.readonly_db import (
    DatabaseUnavailableError,
    QueryTimeoutError,
    open_query_conn,
)


def _strip_comments_and_check_single_statement(sql: str) -> tuple[str, str | None]:
    """剥离末尾多余分号，检查是否存在多语句注入，并返回剥离前导注释后的 SQL 用于首词校验。"""
    if not sql or not sql.strip():
        return "", "SQL 语句不能为空"

    n = len(sql)
    i = 0
    in_single = False
    in_double = False
    in_line_comment = False
    in_block_comment = False
    first_semicolon_idx: int | None = None
    non_comment_parts: list[str] = []

    while i < n:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""

        if in_line_comment:
            if ch == "\n":
                in_line_comment = False
                non_comment_parts.append(" ")
            i += 1
            continue

        if in_block_comment:
            if ch == "*" and nxt == "/":
                in_block_comment = False
                non_comment_parts.append(" ")
                i += 2
            else:
                i += 1
            continue

        if in_single:
            non_comment_parts.append(ch)
            if ch == "'" and nxt == "'":
                non_comment_parts.append(nxt)
                i += 2
                continue
            if ch == "'":
                in_single = False
            i += 1
            continue

        if in_double:
            non_comment_parts.append(ch)
            if ch == '"' and nxt == '"':
                non_comment_parts.append(nxt)
                i += 2
                continue
            if ch == '"':
                in_double = False
            i += 1
            continue

        if ch == "-" and nxt == "-":
            in_line_comment = True
            i += 2
            continue
        if ch == "/" and nxt == "*":
            in_block_comment = True
            i += 2
            continue
        if ch == "'":
            in_single = True
            non_comment_parts.append(ch)
            i += 1
            continue
        if ch == '"':
            in_double = True
            non_comment_parts.append(ch)
            i += 1
            continue

        if ch == ";":
            if first_semicolon_idx is None:
                first_semicolon_idx = i
            else:
                return "", "禁止在单次调用中执行多条 SQL 语句"
            i += 1
            continue

        if first_semicolon_idx is not None and not ch.isspace():
            return "", "禁止在分号后拼接第二条 SQL 语句"

        non_comment_parts.append(ch)
        i += 1

    if in_single or in_double or in_block_comment:
        return "", "SQL 存在未闭合的引号或注释块"

    cleaned_for_exec = sql[:first_semicolon_idx].strip() if first_semicolon_idx is not None else sql.strip()
    uncommented = "".join(non_comment_parts).strip()
    if not uncommented:
        return "", "SQL 不包含可执行语句"

    first_token = uncommented.split(None, 1)[0].upper()
    if first_token not in ("SELECT", "WITH"):
        return "", f"只读分析引擎仅允许 SELECT 或 WITH (CTE) 查询，拒绝以 {first_token} 开头的语句"

    return cleaned_for_exec, None


def _disambiguate_columns(raw_columns: list[str]) -> tuple[list[str], dict[str, str]]:
    """为 SQL 输出中的重名列生成无碰撞唯一键，避免字典序列化静默覆盖先出现的列值。"""
    raw_set = set(raw_columns)
    counts: dict[str, int] = {}
    used: set[str] = set()
    final_cols: list[str] = []
    renamed: dict[str, str] = {}

    for col in raw_columns:
        base = col or "col"
        if base not in used:
            used.add(base)
            counts[base] = 1
            final_cols.append(base)
        else:
            n = counts.get(base, 1) + 1
            candidate = f"{base}__{n}"
            while candidate in used or candidate in raw_set:
                n += 1
                candidate = f"{base}__{n}"
            counts[base] = n
            used.add(candidate)
            final_cols.append(candidate)
            renamed[candidate] = col

    return final_cols, renamed


def _serialize_value(value: Any) -> Any:
    if isinstance(value, bytes):
        try:
            return value.decode("utf-8")
        except UnicodeDecodeError:
            return value.hex()
    return value


def execute_readonly_sql(
    policy: DataAccessPolicy,
    sql: str,
    *,
    params: list[Any] | dict[str, Any] | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """在三层只读保护下执行任意 SELECT/WITH SQLite 分析查询。"""
    if not policy.sql_enabled:
        return {
            "error": "sql_disabled_in_restricted_domain",
            "detail": (
                "当前 MCP 实例通过 MCP_ALLOWED_DOMAINS 收窄为单域访问"
                f"（{', '.join(policy.allowed_domains)}），为防止自由 SQL 绕过行级域过滤，"
                "已关闭 execute_readonly_sql；请使用结构化数据集工具或 query_table。"
            ),
        }

    cleaned_sql, validation_err = _strip_comments_and_check_single_statement(sql)
    if validation_err:
        return {"error": "invalid_sql", "detail": validation_err}

    if params is not None and not isinstance(params, (list, dict)):
        return {
            "error": "invalid_params",
            "detail": "params 必须是 JSON 数组（对应 ? 占位符）或 JSON 对象（对应 :name 占位符）",
        }

    effective_limit = policy.clamp_limit(limit)
    started = time.monotonic()

    try:
        with open_query_conn(policy) as conn:
            cursor = conn.execute(cleaned_sql, params if params is not None else ())
            raw_columns = [desc[0] for desc in (cursor.description or ())]
            fetched = cursor.fetchmany(effective_limit + 1)
    except DatabaseUnavailableError as exc:
        return {"error": "database_unavailable", "detail": str(exc)}
    except QueryTimeoutError as exc:
        return {"error": "query_timeout", "detail": str(exc)}
    except sqlite3.OperationalError as exc:
        msg = str(exc)
        low = msg.lower()
        if "interrupted" in low:
            return {
                "error": "query_timeout",
                "detail": f"查询超过最大允许时长（{policy.sql_timeout_ms} ms）已被中止，请缩小范围或优化 JOIN/过滤条件。",
            }
        if (
            "not authorized" in low
            or "prohibited" in low
            or "readonly" in low
            or "read-only" in low
            or "attempt to write" in low
        ):
            return {
                "error": "readonly_violation",
                "detail": f"查询被只读与表级策略拦截: {msg}",
            }
        return {"error": "sql_error", "detail": msg}
    except sqlite3.DatabaseError as exc:
        msg = str(exc)
        low = msg.lower()
        if "not authorized" in low or "prohibited" in low or "readonly" in low or "read-only" in low:
            return {
                "error": "readonly_violation",
                "detail": f"查询被只读与表级策略拦截: {msg}",
            }
        return {"error": "sql_error", "detail": msg}
    except (TypeError, ValueError) as exc:
        return {"error": "invalid_params", "detail": str(exc)}

    truncated = len(fetched) > effective_limit
    if truncated:
        fetched = fetched[:effective_limit]

    columns, renamed_columns = _disambiguate_columns(raw_columns)
    rows = [
        {col: _serialize_value(row[idx]) for idx, col in enumerate(columns)}
        for row in fetched
    ]
    elapsed_ms = round((time.monotonic() - started) * 1000.0, 2)

    result: dict[str, Any] = {
        "columns": columns,
        "row_count": len(rows),
        "limit": effective_limit,
        "truncated": truncated,
        "elapsed_ms": elapsed_ms,
        "rows": rows,
    }
    if renamed_columns:
        result["renamed_columns"] = renamed_columns
    if truncated:
        result["hint"] = (
            f"结果超过单次返回上限（{effective_limit} 行）已截断；"
            "请在 SQL 中增加聚合（GROUP BY）或显式使用 ORDER BY + LIMIT/OFFSET 分页。"
        )
    return result
