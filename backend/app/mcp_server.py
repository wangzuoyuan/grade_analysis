"""只读全量数据 MCP 服务端公开入口门面。

历史版本曾将 MCP 紧耦合到应用内 AI 助手的固定分析工具表（app/api/chat_tools.py）。
现已彻底推翻重构为独立的 `app.mcp` 包（见 docs/contracts/mcp-data-server.md）：
- 暴露 9 个永久稳定的数据层原语工具 + 3 个动态 MCP Resources；
- 运行时动态内省 SQLite Schema，随数据库迁移自动演化，工具面永不漂移；
- 三层加固只读 SQLite 连接（mode=ro + PRAGMA query_only=ON + C 级 set_authorizer +
  超时中断），零数据库写入；
- 同时支持 FastAPI `/mcp`（Streamable HTTP + Bearer Token）与本地 `python -m app.mcp`（stdio）。

本模块保留为与 `app.main` 对接的轻量兼容门面。
"""

from __future__ import annotations

from app.mcp import (
    BearerAuthMiddleware,
    DataAccessPolicy,
    MCPConfigError,
    MCPMount,
    MCP_MOUNT_PATH,
    RESOURCE_SPECS,
    SERVER_NAME,
    SERVER_VERSION,
    TOOL_NAMES,
    TOOL_SPECS,
    build_mcp_server,
    load_allowed_hosts,
    load_allowed_origins,
    load_bearer_token,
    load_data_policy,
    mcp_enabled,
    mount_mcp,
    resolve_db_path,
)

__all__ = [
    "BearerAuthMiddleware",
    "DataAccessPolicy",
    "MCPConfigError",
    "MCPMount",
    "MCP_MOUNT_PATH",
    "RESOURCE_SPECS",
    "SERVER_NAME",
    "SERVER_VERSION",
    "TOOL_NAMES",
    "TOOL_SPECS",
    "build_mcp_server",
    "load_allowed_hosts",
    "load_allowed_origins",
    "load_bearer_token",
    "load_data_policy",
    "mcp_enabled",
    "mount_mcp",
    "resolve_db_path",
]
