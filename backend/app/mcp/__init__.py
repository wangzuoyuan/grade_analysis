"""全量只读数据多维分析 MCP 包。

彻底解耦应用内固定分析工具（chat_tools.py），面向外部智能体提供永久稳定的
9 个数据层只读工具 + 3 个动态资源，支持远程 Streamable HTTP（/mcp）与本地 stdio 双传输。
"""

from app.mcp.config import (
    DataAccessPolicy,
    MCP_MOUNT_PATH,
    MCPConfigError,
    load_allowed_hosts,
    load_allowed_origins,
    load_bearer_token,
    load_data_policy,
    mcp_enabled,
    resolve_db_path,
)
from app.mcp.http_mount import BearerAuthMiddleware, MCPMount, mount_mcp
from app.mcp.server import (
    RESOURCE_SPECS,
    SERVER_NAME,
    SERVER_VERSION,
    TOOL_NAMES,
    TOOL_SPECS,
    build_mcp_server,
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
