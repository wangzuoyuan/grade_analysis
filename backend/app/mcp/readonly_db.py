"""三层加固只读 SQLite 连接与表级访问策略。

安全边界（纵深防御，完全不复用应用可写 SessionLocal）：
1. Layer 1：SQLite URI `mode=ro` 打开物理只读连接；
2. Layer 2：连接后立即执行 `PRAGMA query_only = ON`；
3. Layer 3：查询连接挂载 C 级 `set_authorizer`，仅放行 SELECT / READ / 安全 FUNCTION /
   RECURSIVE，严禁一切写、DDL、PRAGMA、ATTACH、DETACH 及策略禁止的表；
4. Layer 4：挂载 `set_progress_handler` 按超时毫秒数强制中断慢查询。
"""

from __future__ import annotations

import os
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from urllib.parse import quote

from app.mcp.config import DataAccessPolicy


class DatabaseUnavailableError(RuntimeError):
    """数据库文件不存在或无法以只读方式打开。"""


class ReadOnlyViolationError(PermissionError):
    """触发只读或表可见性策略拦截。"""


class QueryTimeoutError(TimeoutError):
    """查询超过允许的最大执行时长。"""


# 始终屏蔽的内部运维 / 会话 / 迁移映射表（非学情业务数据）
INTERNAL_HIDDEN_TABLES: frozenset[str] = frozenset({
    "alembic_version",
    "sqlite_sequence",
    "sqlite_stat1",
    "sqlite_stat4",
    "chat_session",
    "chat_message",
    "import_batch",
    "migration_run",
    "source_map",
    "source_projection_map",
})

# 旧版单应用冻结遗留表与迁移归档暂存表（默认隐藏，避免与新版工作台表混淆；
# 设 MCP_INCLUDE_LEGACY_TABLES=true 可按需只读开放）
LEGACY_TABLES: frozenset[str] = frozenset({
    "exam",
    "upload",
    "subject_score",
    "total_score",
    "class_average",
    "class_roster",
    "homework_record",
    "homework_collection",
    "special_record",
    "homework_setting",
    "homework_semester",
    "student_identity",
    "student_alias",
    "rollover_confirm_batch",
    "roster_import_batch",
    "imported_history",
    "student_note",
    "student_change_log",
    "source_archive_record",
    "pending_import_row",
})

# 学生私密成长档案与干预记录表（设 MCP_EXCLUDE_NOTES=true 时全面屏蔽）
NOTE_TABLES: frozenset[str] = frozenset({
    "ws_student_note",
    "ws_intervention_target",
    "student_note",
})

# 当前新版工作台核心表（用于分类标注；未来迁移新增的表会自动归为 custom_or_new 并可访问）
CORE_WORKSPACE_TABLES: frozenset[str] = frozenset({
    "teacher",
    "academic_year",
    "term",
    "cohort",
    "ws_student_identity",
    "ws_student_alias",
    "administrative_class",
    "enrollment",
    "teaching_class",
    "teaching_class_member",
    "homeroom_teaching_link",
    "linked_student",
    "workspace_exam_event",
    "score_fact",
    "teaching_exam_scope",
    "teaching_comparison_roster",
    "teaching_class_quality",
    "workspace_class_average",
    "workspace_rank_band",
    "homework_assignment",
    "homework_submission",
    "homework_stats_exclusion",
    "ws_homework_semester",
    "ws_student_note",
    "ws_intervention_target",
    "analysis_config",
    "diagnosis_threshold_config",
})

# SQLite 内置安全表值函数（用于 JSON 展开分析，如 json_each(expected_members_json)）
_SAFE_VIRTUAL_TABLES: frozenset[str] = frozenset({
    "json_each",
    "json_tree",
})

# 明确禁用的高危 SQL 函数
_DENIED_FUNCTIONS: frozenset[str] = frozenset({
    "load_extension",
    "sqlite_compileoption_used",
    "sqlite_compileoption_get",
})


def classify_table(table_name: str) -> str:
    low = table_name.lower()
    if low in INTERNAL_HIDDEN_TABLES or low.startswith("sqlite_"):
        return "internal"
    if low in LEGACY_TABLES:
        return "legacy_or_archive"
    if low in ("teacher", "analysis_config", "diagnosis_threshold_config"):
        return "config_and_meta"
    if low in CORE_WORKSPACE_TABLES:
        return "workspace_core"
    # 未来 Alembic 迁移新增的任何业务表，自动归入此类别并实时可用
    return "custom_or_new"


def is_table_allowed(table_name: str, policy: DataAccessPolicy) -> bool:
    """判定某张表在当前策略下是否允许读取。"""
    low = table_name.lower()
    if low in _SAFE_VIRTUAL_TABLES:
        return True
    if low in INTERNAL_HIDDEN_TABLES or low.startswith("sqlite_"):
        return False
    if policy.exclude_notes and low in NOTE_TABLES:
        return False
    if not policy.include_legacy_tables and low in LEGACY_TABLES:
        return False
    return True


def _build_readonly_uri(db_path: str) -> str:
    abs_path = os.path.abspath(db_path)
    if not os.path.exists(abs_path):
        raise DatabaseUnavailableError(
            f"数据库文件不存在: {abs_path}（请检查 EXAM_TRACKER_DIR 或 MCP_DB_PATH）"
        )
    encoded = quote(abs_path, safe="/:")
    return f"file:{encoded}?mode=ro"


def _connect_ro(policy: DataAccessPolicy) -> sqlite3.Connection:
    uri = _build_readonly_uri(policy.db_path)
    try:
        conn = sqlite3.connect(
            uri,
            uri=True,
            timeout=3.0,
            check_same_thread=False,
        )
    except sqlite3.Error as exc:
        raise DatabaseUnavailableError(f"无法以只读模式打开数据库: {exc}") from exc

    conn.row_factory = sqlite3.Row
    # Layer 2：显式锁死只读，并容忍主应用 WAL 并发写锁
    conn.execute("PRAGMA query_only = ON")
    conn.execute("PRAGMA busy_timeout = 3000")
    return conn


def _make_strict_authorizer(policy: DataAccessPolicy):
    allowed_actions = {
        sqlite3.SQLITE_SELECT,
        sqlite3.SQLITE_READ,
        sqlite3.SQLITE_FUNCTION,
    }
    recursive = getattr(sqlite3, "SQLITE_RECURSIVE", None)
    if recursive is not None:
        allowed_actions.add(recursive)

    def authorizer(action: int, arg1: str | None, arg2: str | None, db_name: str | None, trigger_name: str | None) -> int:
        if action not in allowed_actions:
            return sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_FUNCTION:
            fn = (arg2 or "").lower()
            if fn in _DENIED_FUNCTIONS:
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_READ:
            if db_name and db_name.lower() not in ("main", "temp", ""):
                return sqlite3.SQLITE_DENY
            table = (arg1 or "").strip()
            if not table:
                return sqlite3.SQLITE_OK
            if not is_table_allowed(table, policy):
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_OK

    return authorizer


@contextmanager
def open_metadata_conn(policy: DataAccessPolicy) -> Iterator[sqlite3.Connection]:
    """打开只读元数据连接（允许读取 sqlite_master 与 PRAGMA 结构信息，禁止写入）。"""
    conn = _connect_ro(policy)
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def open_query_conn(
    policy: DataAccessPolicy,
    *,
    timeout_ms: int | None = None,
) -> Iterator[sqlite3.Connection]:
    """打开严格受控的只读查询连接（URI mode=ro + query_only + C 级 authorizer + 超时中断）。"""
    conn = _connect_ro(policy)
    effective_ms = policy.sql_timeout_ms if timeout_ms is None else timeout_ms
    deadline = time.monotonic() + (effective_ms / 1000.0)

    def _progress_handler() -> int:
        if time.monotonic() > deadline:
            return 1
        return 0

    conn.set_authorizer(_make_strict_authorizer(policy))
    conn.set_progress_handler(_progress_handler, 2000)
    try:
        yield conn
    finally:
        conn.set_progress_handler(None, 0)
        conn.set_authorizer(None)
        conn.close()


def quote_ident(identifier: str) -> str:
    """SQLite 双引号标识符转义（调用前仍须经白名单校验）。"""
    return '"' + identifier.replace('"', '""') + '"'
