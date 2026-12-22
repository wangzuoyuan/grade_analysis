"""本地 stdio MCP 命令行入口。

用法：
  python -m app.mcp
  python -m app.mcp --db-path /path/to/db.sqlite
  grade-analysis-mcp --db-path /path/to/db.sqlite

供本机 Claude Desktop / Cursor / Codex / Antigravity / Hermes 等客户端直接通过
stdio 子进程接入，无需启动 FastAPI Web 后端，也无需配置 HTTP Bearer Token。
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from collections.abc import Sequence

from app.mcp.config import load_data_policy
from app.mcp.server import build_mcp_server


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="grade-analysis-mcp",
        description="学情追踪全量只读数据 MCP 服务端（stdio 模式）",
    )
    parser.add_argument(
        "--db-path",
        default=None,
        help="显式指定 SQLite 数据库路径（默认读取 MCP_DB_PATH 或 EXAM_TRACKER_DIR/db.sqlite）",
    )
    return parser.parse_args(argv)


async def run_stdio(*, explicit_db_path: str | None = None) -> None:
    from mcp.server.stdio import stdio_server

    # 启动前校验策略参数合法性（fail-closed）
    load_data_policy(explicit_db_path=explicit_db_path)
    server = build_mcp_server(explicit_db_path=explicit_db_path)
    async with stdio_server() as (read_stream, write_stream):
        await server.run(
            read_stream,
            write_stream,
            server.create_initialization_options(),
        )


def main(argv: Sequence[str] | None = None) -> None:
    # stdio 模式下 stdout 专用于 JSON-RPC 协议帧，日志一律输出到 stderr
    logging.basicConfig(
        stream=sys.stderr,
        level=logging.WARNING,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    ns = parse_args(argv)
    asyncio.run(run_stdio(explicit_db_path=ns.db_path))


if __name__ == "__main__":
    main()
