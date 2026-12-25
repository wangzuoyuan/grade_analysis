"""三层加固只读 SQLite 连接、表级可见性与统一单域隔离策略。

安全边界（纵深防御，完全不复用应用可写 SessionLocal）：
1. Layer 1：SQLite URI `mode=ro` 打开物理只读连接；
2. Layer 2：连接后立即执行 `PRAGMA query_only = ON`；
3. Layer 3：查询连接挂载 C 级 `set_authorizer`，仅放行 SELECT / READ / 安全 FUNCTION /
   RECURSIVE，严禁一切写、DDL、PRAGMA、ATTACH、DETACH 及策略禁止的表；
4. Layer 4：查询连接与元数据连接均挂载 `set_progress_handler`，严格遵守
   `MCP_SQL_TIMEOUT_MS` 超时中断，防止昂贵视图计数或慢查询绕过时限。

单域隔离（当 `MCP_ALLOWED_DOMAINS` 收窄为单域时）：
- 含 `data_domain` 列的表按 `data_domain IN (...)` 行级过滤；
- 域专属表（如 `enrollment` 仅属 homeroom、`teaching_class_member` 仅属 teaching）
  仅向所属域开放，对另一域隐藏；
- 关联子表（`homework_submission`、`ws_intervention_target`、`workspace_exam_event`）
  统一通过父表 `EXISTS` 谓词做行级域隔离；
- 跨域映射表（`homeroom_teaching_link`、`linked_student`）以及无法确认域归属的
  自定义/遗留表在单域模式下默认 fail-closed 隐藏；
- 明确共享的基础元数据/配置表（学年、学期、届别、教师与参考阈值）单独放行。
"""

from __future__ import annotations

import os
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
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
    # C3 #16：AI 模型连接与用途绑定（含明文 api_key，绝不向 MCP 暴露）
    "ws_ai_model_connection",
    "ws_ai_purpose_binding",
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

# 明确跨两域共享的基础元数据 / 配置表（单域模式下可安全放行）
SHARED_METADATA_TABLES: frozenset[str] = frozenset({
    "teacher",
    "academic_year",
    "term",
    "cohort",
    "ws_homework_semester",
    "analysis_config",
    "diagnosis_threshold_config",
})

# 自身带有 data_domain 列且按该列直接分区的已知表
DIRECT_DOMAIN_TABLES: frozenset[str] = frozenset({
    "ws_student_identity",
    "ws_student_alias",
    "score_fact",
    "workspace_class_average",
    "workspace_rank_band",
    "homework_assignment",
    "homework_stats_exclusion",
    "ws_student_note",
    "source_archive_record",
    "pending_import_row",
})

# 无 data_domain 列但天然归属单一工作台的域专属表
DOMAIN_EXCLUSIVE_TABLES: dict[str, str] = {
    "administrative_class": "homeroom",
    "enrollment": "homeroom",
    "teaching_class": "teaching",
    "teaching_class_member": "teaching",
    "teaching_exam_scope": "teaching",
    "teaching_class_quality": "teaching",
    "teaching_comparison_roster": "teaching",
}

# 无直接 data_domain 列、通过父表 / 引用表判定归属域的关联表
PARENT_DOMAIN_TABLES: frozenset[str] = frozenset({
    "homework_submission",
    "ws_homework_correction_item",
    "ws_homework_correction_revision",
    "ws_intervention_target",
    "workspace_exam_event",
})

# 跨域映射表：单域模式下必须隐藏（避免泄露另一工作台的班级或学生 ID）
CROSS_DOMAIN_ONLY_TABLES: frozenset[str] = frozenset({
    "homeroom_teaching_link",
    "linked_student",
})

# 当前新版工作台核心表（用于分类标注；双域模式下未来迁移新增表自动归入 custom_or_new）
CORE_WORKSPACE_TABLES: frozenset[str] = (
    SHARED_METADATA_TABLES
    | (DIRECT_DOMAIN_TABLES - LEGACY_TABLES)
    | frozenset(DOMAIN_EXCLUSIVE_TABLES.keys())
    | PARENT_DOMAIN_TABLES
    | CROSS_DOMAIN_ONLY_TABLES
)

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
    return "custom_or_new"


def is_table_allowed(
    table_name: str,
    policy: DataAccessPolicy,
    *,
    has_data_domain: bool | None = None,
) -> bool:
    """判定某张表在当前策略下是否允许读取。

    当 `policy.all_domains_allowed` 为 False（单域模式）时：
    - 隐藏跨域映射表（`homeroom_teaching_link` / `linked_student`）；
    - 域专属表仅对所属域开放；
    - 共享元数据表、父表归属关联表以及带 `data_domain` 列的表开放（并附加行级过滤）；
    - 其余无法确认归属域的自定义/遗留表一律 fail-closed 隐藏。
    """
    low = table_name.lower()
    if low in _SAFE_VIRTUAL_TABLES:
        return True
    if low in INTERNAL_HIDDEN_TABLES or low.startswith("sqlite_"):
        return False
    if policy.exclude_notes and low in NOTE_TABLES:
        return False
    if not policy.include_legacy_tables and low in LEGACY_TABLES:
        return False

    if not policy.all_domains_allowed:
        if low in CROSS_DOMAIN_ONLY_TABLES:
            return False
        if low in DOMAIN_EXCLUSIVE_TABLES:
            return DOMAIN_EXCLUSIVE_TABLES[low] in policy.allowed_domains
        if low in SHARED_METADATA_TABLES or low in PARENT_DOMAIN_TABLES:
            return True
        if has_data_domain is True:
            return True
        if has_data_domain is False:
            return False
        # authorizer 调用点未传入列信息时，仅放行已知带 data_domain 的表
        return low in DIRECT_DOMAIN_TABLES

    return True


def table_domain_filter_sql(
    table_name: str,
    policy: DataAccessPolicy,
    *,
    has_data_domain: bool,
    table_alias: str | None = None,
) -> tuple[str | None, list[Any]]:
    """生成单域模式下的统一行级域隔离 SQL 谓词（供目录计数、样本行与 query_table 共用）。

    返回 `(where_clause_or_none, params)`。全双域模式下返回 `(None, [])`。
    """
    if policy.all_domains_allowed:
        return None, []

    ref = quote_ident(table_alias) if table_alias else quote_ident(table_name)
    low = table_name.lower()
    domains = list(policy.allowed_domains)
    ph = ",".join("?" for _ in domains)

    if has_data_domain:
        return f"{ref}.{quote_ident('data_domain')} IN ({ph})", domains

    if low in ("homework_submission", "ws_homework_correction_item", "ws_homework_correction_revision"):
        return (
            f"EXISTS (SELECT 1 FROM homework_assignment _ha "
            f"WHERE _ha.id = {ref}.assignment_id AND _ha.data_domain IN ({ph}))",
            domains,
        )

    if low == "ws_intervention_target":
        return (
            f"EXISTS (SELECT 1 FROM ws_student_note _n "
            f"WHERE _n.id = {ref}.note_id AND _n.data_domain IN ({ph}))",
            domains,
        )

    if low == "workspace_exam_event":
        branches: list[str] = [
            f"EXISTS (SELECT 1 FROM score_fact _sf "
            f"WHERE _sf.exam_event_id = {ref}.id AND _sf.data_domain IN ({ph}))"
        ]
        params: list[Any] = list(domains)
        if "homeroom" in domains:
            branches.append(
                f"EXISTS (SELECT 1 FROM workspace_class_average _ca "
                f"WHERE _ca.exam_event_id = {ref}.id AND _ca.data_domain = 'homeroom')"
            )
            branches.append(
                f"EXISTS (SELECT 1 FROM workspace_rank_band _rb "
                f"WHERE _rb.exam_event_id = {ref}.id AND _rb.data_domain = 'homeroom')"
            )
        if "teaching" in domains:
            branches.append(
                f"EXISTS (SELECT 1 FROM teaching_exam_scope _tes "
                f"WHERE _tes.exam_event_id = {ref}.id)"
            )
        return "(" + " OR ".join(branches) + ")", params

    if low in SHARED_METADATA_TABLES:
        return None, []

    if low in DOMAIN_EXCLUSIVE_TABLES:
        if DOMAIN_EXCLUSIVE_TABLES[low] in domains:
            return None, []
        return "1 = 0", []

    # 无法确认归属域的表兜底 fail-closed
    return "1 = 0", []


def is_timeout_error(exc: BaseException) -> bool:
    return isinstance(exc, sqlite3.OperationalError) and "interrupted" in str(exc).lower()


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
        # 每个工作线程独立创建并关闭连接，保持默认 check_same_thread=True 保证线程隔离
        conn = sqlite3.connect(
            uri,
            uri=True,
            timeout=3.0,
        )
    except sqlite3.Error as exc:
        raise DatabaseUnavailableError(f"无法以只读模式打开数据库: {exc}") from exc

    conn.row_factory = sqlite3.Row
    # Layer 2：显式锁死只读，并容忍主应用 WAL 并发写锁
    conn.execute("PRAGMA query_only = ON")
    conn.execute("PRAGMA busy_timeout = 3000")
    return conn


def _install_deadline(conn: sqlite3.Connection, timeout_ms: int) -> None:
    deadline = time.monotonic() + (timeout_ms / 1000.0)

    def _progress_handler() -> int:
        if time.monotonic() > deadline:
            return 1
        return 0

    conn.set_progress_handler(_progress_handler, 2000)


def _make_strict_authorizer(
    policy: DataAccessPolicy,
    *,
    extra_allowed_tables: frozenset[str] | None = None,
):
    allowed_actions = {
        sqlite3.SQLITE_SELECT,
        sqlite3.SQLITE_READ,
        sqlite3.SQLITE_FUNCTION,
    }
    recursive = getattr(sqlite3, "SQLITE_RECURSIVE", None)
    if recursive is not None:
        allowed_actions.add(recursive)

    extra_low = frozenset(t.lower() for t in (extra_allowed_tables or ()))

    def authorizer(
        action: int,
        arg1: str | None,
        arg2: str | None,
        db_name: str | None,
        trigger_name: str | None,
    ) -> int:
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
            if table.lower() in extra_low:
                return sqlite3.SQLITE_OK
            if not is_table_allowed(table, policy):
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_OK

    return authorizer


@contextmanager
def open_metadata_conn(
    policy: DataAccessPolicy,
    *,
    timeout_ms: int | None = None,
) -> Iterator[sqlite3.Connection]:
    """打开只读元数据连接（允许 sqlite_master 与 PRAGMA 结构内省，同样受超时保护）。"""
    conn = _connect_ro(policy)
    effective_ms = policy.sql_timeout_ms if timeout_ms is None else timeout_ms
    _install_deadline(conn, effective_ms)
    try:
        yield conn
    except sqlite3.OperationalError as exc:
        if is_timeout_error(exc):
            raise QueryTimeoutError(
                f"元数据操作超过最大允许时长（{effective_ms} ms）已被中止。"
            ) from exc
        raise
    finally:
        conn.set_progress_handler(None, 0)
        conn.close()


@contextmanager
def open_query_conn(
    policy: DataAccessPolicy,
    *,
    timeout_ms: int | None = None,
    extra_allowed_tables: frozenset[str] | None = None,
) -> Iterator[sqlite3.Connection]:
    """打开严格受控的只读查询连接（URI mode=ro + query_only + C 级 authorizer + 超时中断）。"""
    conn = _connect_ro(policy)
    effective_ms = policy.sql_timeout_ms if timeout_ms is None else timeout_ms
    conn.set_authorizer(_make_strict_authorizer(policy, extra_allowed_tables=extra_allowed_tables))
    _install_deadline(conn, effective_ms)
    try:
        yield conn
    except sqlite3.OperationalError as exc:
        if is_timeout_error(exc):
            raise QueryTimeoutError(
                f"查询超过最大允许时长（{effective_ms} ms）已被中止，请缩小范围或优化过滤条件。"
            ) from exc
        raise
    finally:
        conn.set_progress_handler(None, 0)
        conn.set_authorizer(None)
        conn.close()


def quote_ident(identifier: str) -> str:
    """SQLite 双引号标识符转义（调用前仍须经白名单校验）。"""
    return '"' + identifier.replace('"', '""') + '"'
