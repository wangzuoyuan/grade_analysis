"""Streamable HTTP 传输挂载（挂载于 FastAPI 的 /mcp）。

复用严格的安全防线：
- 启动时 fail-closed 校验 MCP_BEARER_TOKEN 与策略环境变量；
- 纯 ASGI BearerAuthMiddleware（hmac.compare_digest 恒定时间比较，先于 Host/Origin 校验）；
- MCP SDK TransportSecuritySettings（DNS rebinding / Host / Origin 白名单）；
- Stateless JSON 响应模式，零会话落库、完全物理只读。
"""

from __future__ import annotations

import hmac
import logging

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp

from app.mcp.config import (
    load_allowed_hosts,
    load_allowed_origins,
    load_bearer_token,
    load_data_policy,
)
from app.mcp.server import build_mcp_server

logger = logging.getLogger(__name__)


def _unauthorized() -> JSONResponse:
    return JSONResponse(
        {"error": "unauthorized", "error_description": "Missing or invalid bearer token"},
        status_code=401,
        headers={"WWW-Authenticate": 'Bearer realm="mcp"'},
    )


class BearerAuthMiddleware:
    """纯 ASGI Bearer 认证中间件：覆盖 /mcp 挂载点内全部路径与方法。"""

    def __init__(self, app: ASGIApp, token: str) -> None:
        self.app = app
        self.token = token.encode("utf-8")

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        header = request.headers.get("authorization", "")
        scheme, _, value = header.partition(" ")
        if scheme.lower() != "bearer" or not hmac.compare_digest(
            value.strip().encode("utf-8"), self.token
        ):
            logger.warning("MCP request rejected: invalid or missing bearer token")
            await _unauthorized()(scope, receive, send)
            return
        await self.app(scope, receive, send)


class MCPMount:
    """挂载结果：ASGI 子应用 + 供 FastAPI lifespan 托管的 session manager。"""

    def __init__(self, app: ASGIApp, server) -> None:
        self.app = app
        self.server = server

    def session_manager(self):
        return self.server.session_manager


def mount_mcp() -> MCPMount:
    """构建带认证与传输防护的 Streamable HTTP MCP 挂载（配置非法直接抛 MCPConfigError）。"""
    from mcp.server.transport_security import TransportSecuritySettings

    token = load_bearer_token()
    # 启动期预校验数据策略环境变量，fail-closed
    load_data_policy()

    server = build_mcp_server()
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=load_allowed_hosts(),
        allowed_origins=load_allowed_origins(),
    )
    inner = server.streamable_http_app(
        streamable_http_path="/",
        json_response=True,
        stateless_http=True,
        transport_security=security,
    )
    return MCPMount(BearerAuthMiddleware(inner, token), server)
