"""MCP 服务端配置与数据访问策略加载（fail-closed）。

环境变量：
- MCP_ENABLED：默认 false；true 时在 FastAPI 挂载 /mcp。
- MCP_BEARER_TOKEN：HTTP 挂载时必填；空白、弱占位符或短于 32 字符直接拒绝启动。
- MCP_ALLOWED_HOSTS / MCP_ALLOWED_ORIGINS：逗号分隔，缺省 localhost 系列。
- MCP_DB_PATH：可选显式指定 db.sqlite 路径（否则读取 EXAM_TRACKER_DIR/db.sqlite）。
- MCP_ALLOWED_DOMAINS：默认 homeroom,teaching（全双域打通）；可收窄为单域。
- MCP_INCLUDE_LEGACY_TABLES：默认 false；true 时额外开放冻结遗留表与迁移归档表。
- MCP_EXCLUDE_NOTES：默认 false；true 时屏蔽学生成长档案与干预记录表。
- MCP_MAX_ROWS：单次查询默认最大返回行数（默认 500，上限 5000）。
- MCP_SQL_TIMEOUT_MS：单条只读 SQL 超时毫秒数（默认 5000，范围 100..30000）。
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass

MCP_MOUNT_PATH = "/mcp"
VALID_DOMAINS: tuple[str, ...] = ("homeroom", "teaching")

DEFAULT_MAX_ROWS = 500
HARD_MAX_ROWS = 5000
DEFAULT_SQL_TIMEOUT_MS = 5000
MIN_SQL_TIMEOUT_MS = 100
MAX_SQL_TIMEOUT_MS = 30000
DEFAULT_MAX_CONCURRENCY = 4
MAX_CONCURRENCY_LIMIT = 16

# 启用 HTTP MCP 时拒绝明显占位符 token（防止误把示例配置带入生产）
_WEAK_TOKEN_PLACEHOLDERS = frozenset({
    "changeme",
    "change-me",
    "your_token_here",
    "your-token-here",
    "yourtoken",
    "secret",
    "token",
    "test",
    "mcp",
    "password",
    "123456",
    "12345678",
    "1234567890",
    "abcdef",
    "abcdefg",
    "abcdefgh",
    "0123456789",
    "aaaaaaaaaa",
})


class MCPConfigError(RuntimeError):
    """MCP 配置非法（如启用 HTTP 挂载但 token 缺失/弱，或策略参数非法）。"""


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _env_int(name: str, default: int, *, minimum: int, maximum: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError as exc:
        raise MCPConfigError(f"环境变量 {name} 必须为整数，收到: {raw!r}") from exc
    if value < minimum or value > maximum:
        raise MCPConfigError(
            f"环境变量 {name} 必须在 [{minimum}, {maximum}] 范围内，收到: {value}"
        )
    return value


def _split_env_list(name: str) -> list[str]:
    raw = os.environ.get(name, "")
    return [item.strip() for item in raw.split(",") if item.strip()]


def mcp_enabled() -> bool:
    return _env_bool("MCP_ENABLED", default=False)


def load_bearer_token() -> str:
    """读取并校验 MCP_BEARER_TOKEN；非法配置抛 MCPConfigError（fail-closed）。"""
    token = os.environ.get("MCP_BEARER_TOKEN", "").strip()
    if not token:
        raise MCPConfigError(
            "MCP_ENABLED 已开启，但 MCP_BEARER_TOKEN 缺失或为空白；"
            "拒绝以无认证状态启动。请使用 openssl rand -hex 32 生成强随机 token。"
        )
    if token.lower() in _WEAK_TOKEN_PLACEHOLDERS:
        raise MCPConfigError(
            "MCP_BEARER_TOKEN 是弱占位符；拒绝以弱 token 启动。"
            "请使用 openssl rand -hex 32 生成强随机 token。"
        )
    if len(token) < 32:
        raise MCPConfigError(
            "MCP_BEARER_TOKEN 长度不足 32 字符；拒绝以弱 token 启动。"
            "请使用 openssl rand -hex 32 生成强随机 token。"
        )
    return token


def load_allowed_hosts() -> list[str]:
    """Host 头白名单；缺省仅允许本机 localhost 系列。"""
    configured = _split_env_list("MCP_ALLOWED_HOSTS")
    if configured:
        return configured
    return [
        "localhost",
        "127.0.0.1",
        "[::1]",
        "localhost:*",
        "127.0.0.1:*",
        "[::1]:*",
    ]


def load_allowed_origins() -> list[str]:
    """Origin 白名单；缺省仅允许本机。非浏览器客户端不带 Origin 时由 SDK 放行。"""
    configured = _split_env_list("MCP_ALLOWED_ORIGINS")
    if configured:
        return configured
    return [
        "http://localhost",
        "http://127.0.0.1",
        "http://[::1]",
        "http://localhost:*",
        "http://127.0.0.1:*",
        "http://[::1]:*",
    ]


def resolve_db_path(explicit_path: str | None = None) -> str:
    """解析 SQLite 数据库路径。

    优先级：
    1. 显式传入的 explicit_path（如 CLI --db-path）；
    2. 环境变量 MCP_DB_PATH；
    3. 若主应用 ORM 引擎（app.db.models.engine）已在当前进程加载，直接复用其真实
       SQLite 文件路径，确保挂载在 FastAPI 内的 MCP 与主应用始终指向同一数据库；
    4. 环境变量 EXAM_TRACKER_DIR 下的 db.sqlite；
    5. app.paths.DATA_DIR 下的 db.sqlite（默认 ~/.exam-tracker/db.sqlite）。
    """
    if explicit_path and explicit_path.strip():
        return os.path.abspath(os.path.expanduser(explicit_path.strip()))
    env_db = os.environ.get("MCP_DB_PATH", "").strip()
    if env_db:
        return os.path.abspath(os.path.expanduser(env_db))
    models_mod = sys.modules.get("app.db.models")
    if models_mod is not None:
        engine = getattr(models_mod, "engine", None)
        db_file = getattr(getattr(engine, "url", None), "database", None)
        if db_file and db_file != ":memory:":
            return os.path.abspath(db_file)
    env_dir = os.environ.get("EXAM_TRACKER_DIR", "").strip()
    if env_dir:
        return os.path.abspath(os.path.join(os.path.expanduser(env_dir), "db.sqlite"))
    from app.paths import DATA_DIR

    return os.path.abspath(os.path.join(os.path.expanduser(DATA_DIR), "db.sqlite"))


@dataclass(frozen=True)
class DataAccessPolicy:
    """只读数据访问策略快照。"""

    db_path: str
    allowed_domains: tuple[str, ...] = VALID_DOMAINS
    include_legacy_tables: bool = False
    exclude_notes: bool = False
    max_rows: int = DEFAULT_MAX_ROWS
    sql_timeout_ms: int = DEFAULT_SQL_TIMEOUT_MS
    max_concurrency: int = DEFAULT_MAX_CONCURRENCY

    @property
    def all_domains_allowed(self) -> bool:
        return set(self.allowed_domains) == set(VALID_DOMAINS)

    @property
    def sql_enabled(self) -> bool:
        # 仅当完整双域可读时开放自由 SQL，避免收窄为单域后通过原始 SQL 绕过行级过滤
        return self.all_domains_allowed

    def clamp_limit(self, requested: int | None, default: int | None = None) -> int:
        base = self.max_rows if default is None else min(default, self.max_rows)
        if requested is None:
            return base
        return max(1, min(int(requested), HARD_MAX_ROWS, self.max_rows))

    def to_public_dict(self) -> dict:
        return {
            "allowed_domains": list(self.allowed_domains),
            "include_legacy_tables": self.include_legacy_tables,
            "exclude_notes": self.exclude_notes,
            "sql_enabled": self.sql_enabled,
            "max_rows": self.max_rows,
            "sql_timeout_ms": self.sql_timeout_ms,
            "max_concurrency": self.max_concurrency,
        }


def load_max_concurrency() -> int:
    """读取 MCP 数据库工作线程池并发上限（默认 4，范围 1..16）。"""
    return _env_int(
        "MCP_MAX_CONCURRENCY",
        DEFAULT_MAX_CONCURRENCY,
        minimum=1,
        maximum=MAX_CONCURRENCY_LIMIT,
    )


def load_data_policy(explicit_db_path: str | None = None) -> DataAccessPolicy:
    """从当前环境变量加载数据访问策略（支持运行时热读，便于测试与配置切换）。"""
    raw_domains = _split_env_list("MCP_ALLOWED_DOMAINS")
    if raw_domains:
        normalized: list[str] = []
        for item in raw_domains:
            low = item.lower()
            if low not in VALID_DOMAINS:
                raise MCPConfigError(
                    f"MCP_ALLOWED_DOMAINS 包含非法域 {item!r}，仅允许: {', '.join(VALID_DOMAINS)}"
                )
            if low not in normalized:
                normalized.append(low)
        allowed_domains = tuple(normalized)
    else:
        allowed_domains = VALID_DOMAINS

    return DataAccessPolicy(
        db_path=resolve_db_path(explicit_db_path),
        allowed_domains=allowed_domains,
        include_legacy_tables=_env_bool("MCP_INCLUDE_LEGACY_TABLES", default=False),
        exclude_notes=_env_bool("MCP_EXCLUDE_NOTES", default=False),
        max_rows=_env_int(
            "MCP_MAX_ROWS",
            DEFAULT_MAX_ROWS,
            minimum=1,
            maximum=HARD_MAX_ROWS,
        ),
        sql_timeout_ms=_env_int(
            "MCP_SQL_TIMEOUT_MS",
            DEFAULT_SQL_TIMEOUT_MS,
            minimum=MIN_SQL_TIMEOUT_MS,
            maximum=MAX_SQL_TIMEOUT_MS,
        ),
        max_concurrency=load_max_concurrency(),
    )
