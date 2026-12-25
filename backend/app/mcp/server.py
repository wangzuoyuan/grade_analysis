"""全量数据多维分析 MCP Server 核心构建器（9 个永久稳定只读工具 + 3 个动态资源）。

与传输层解耦：同一 Server 实例同时服务于
- 远程 Streamable HTTP（/mcp，带 Bearer Token + Host/Origin 校验）
- 本地 stdio 子进程（python -m app.mcp，零 HTTP 配置直连 SQLite）

并发隔离：所有同步 SQLite 查询与目录内省都在独立有界工作线程池（MCP_MAX_CONCURRENCY）中
执行，且每个查询在同一工作线程内打开与关闭连接，避免在单进程 ASGI 部署下阻塞主事件循环
或拖慢同进程的普通业务 API。
"""

from __future__ import annotations

import asyncio
import atexit
import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Callable, TypeVar

from app.mcp.config import DataAccessPolicy, load_data_policy, load_max_concurrency
from app.mcp.datasets import (
    get_homework_dataset,
    get_notes_and_interventions_dataset,
    get_official_benchmarks_dataset,
    get_scores_dataset,
    get_students_dataset,
    query_table,
)
from app.mcp.readonly_db import DatabaseUnavailableError, QueryTimeoutError
from app.mcp.schema_catalog import (
    DOMAIN_SEMANTICS_MD,
    SQL_RECIPES_MD,
    build_data_catalog,
    describe_tables,
)
from app.mcp.sql_engine import execute_readonly_sql

logger = logging.getLogger(__name__)

SERVER_NAME = "grade-analysis-data-mcp"
SERVER_VERSION = "2.0.0"

_T = TypeVar("_T")
_EXECUTOR_LOCK = threading.Lock()
_DB_EXECUTOR: ThreadPoolExecutor | None = None
_DB_EXECUTOR_WORKERS: int = 0


def _get_db_executor(max_workers: int) -> ThreadPoolExecutor:
    """获取按并发上限配置的有界 MCP 数据库工作线程池。"""
    global _DB_EXECUTOR, _DB_EXECUTOR_WORKERS
    with _EXECUTOR_LOCK:
        if _DB_EXECUTOR is None or _DB_EXECUTOR_WORKERS != max_workers:
            old = _DB_EXECUTOR
            _DB_EXECUTOR = ThreadPoolExecutor(
                max_workers=max_workers,
                thread_name_prefix="mcp-db",
            )
            _DB_EXECUTOR_WORKERS = max_workers
            if old is not None:
                old.shutdown(wait=False)
        return _DB_EXECUTOR


def _shutdown_db_executor() -> None:
    global _DB_EXECUTOR, _DB_EXECUTOR_WORKERS
    with _EXECUTOR_LOCK:
        if _DB_EXECUTOR is not None:
            _DB_EXECUTOR.shutdown(wait=False)
            _DB_EXECUTOR = None
            _DB_EXECUTOR_WORKERS = 0


atexit.register(_shutdown_db_executor)


async def _run_in_db_pool(
    max_workers: int,
    func: Callable[..., _T],
    *args: Any,
) -> _T:
    """将同步数据库调用卸载至独立有界工作线程池，避免阻塞主 ASGI 事件循环。"""
    loop = asyncio.get_running_loop()
    executor = _get_db_executor(max_workers)
    return await loop.run_in_executor(executor, func, *args)


SERVER_INSTRUCTIONS = (
    "这是面向学情追踪数据库的全量只读原始数据 MCP 服务，独立于应用自带的固定分析功能。"
    "推荐分析流程：\n"
    "1. 先调用 get_data_catalog（或读取 grade://catalog、grade://semantics 资源）了解当前库内所有表、"
    "学年、学期、班级、考试、学科与关键数据口径（特别是缺考 NULL != 0、作业例外登记制与迁移批次还原、百分位越小越靠前）。\n"
    "2. 需要探索最新表结构或未来新增表/列时调用 describe_schema。\n"
    "3. 拉取常见多维原始数据时可直接用 get_students_dataset / get_scores_dataset / "
    "get_homework_dataset / get_notes_and_interventions_dataset / get_official_benchmarks_dataset 或 query_table。\n"
    "4. 需要跨表 JOIN、窗口函数、CTE、相关性或自定义统计维度时，直接使用 execute_readonly_sql 执行只读 SELECT/WITH 查询。"
)


@dataclass(frozen=True)
class DataToolSpec:
    name: str
    description: str
    input_schema: dict[str, Any]
    handler: Callable[[DataAccessPolicy, dict[str, Any]], dict[str, Any]]


def _h_get_data_catalog(policy: DataAccessPolicy, args: dict[str, Any]) -> dict[str, Any]:
    return build_data_catalog(policy)


def _h_describe_schema(policy: DataAccessPolicy, args: dict[str, Any]) -> dict[str, Any]:
    tables = args.get("tables")
    if tables is not None and not isinstance(tables, list):
        return {"error": "invalid_param", "detail": "tables 必须是表名字符串数组"}
    raw_sample_limit = args.get("sample_limit")
    sample_limit = 3 if raw_sample_limit is None else int(raw_sample_limit)
    return describe_tables(
        policy,
        tables=[str(t) for t in tables] if tables else None,
        include_samples=bool(args.get("include_samples", False)),
        sample_limit=sample_limit,
    )


def _h_query_table(policy: DataAccessPolicy, args: dict[str, Any]) -> dict[str, Any]:
    table = args.get("table")
    if not table or not isinstance(table, str):
        return {"error": "invalid_param", "detail": "必填参数 table 必须是表名字符串"}
    return query_table(
        policy,
        table=table.strip(),
        columns=args.get("columns"),
        filters=args.get("filters"),
        order_by=args.get("order_by"),
        limit=args.get("limit"),
        offset=int(args.get("offset", 0) or 0),
    )


def _h_execute_readonly_sql(policy: DataAccessPolicy, args: dict[str, Any]) -> dict[str, Any]:
    sql = args.get("sql")
    if not sql or not isinstance(sql, str):
        return {"error": "invalid_param", "detail": "必填参数 sql 必须是 SELECT 或 WITH 查询字符串"}
    return execute_readonly_sql(
        policy,
        sql=sql,
        params=args.get("params"),
        limit=args.get("limit"),
    )


def _h_get_students_dataset(policy: DataAccessPolicy, args: dict[str, Any]) -> dict[str, Any]:
    return get_students_dataset(
        policy,
        data_domain=args.get("data_domain"),
        academic_year_id=args.get("academic_year_id"),
        grade=args.get("grade"),
        class_id=args.get("class_id"),
        person_ids=args.get("person_ids"),
        name_query=args.get("name_query"),
        include_history=bool(args.get("include_history", True)),
        limit=args.get("limit"),
        offset=int(args.get("offset", 0) or 0),
    )


def _h_get_scores_dataset(policy: DataAccessPolicy, args: dict[str, Any]) -> dict[str, Any]:
    return get_scores_dataset(
        policy,
        data_domain=args.get("data_domain"),
        academic_year_id=args.get("academic_year_id"),
        grade=args.get("grade"),
        class_id=args.get("class_id"),
        exam_names=args.get("exam_names"),
        exam_name_contains=args.get("exam_name_contains"),
        subjects=args.get("subjects"),
        total_types=args.get("total_types"),
        record_kind=str(args.get("record_kind", "all")),
        person_ids=args.get("person_ids"),
        date_from=args.get("date_from"),
        date_to=args.get("date_to"),
        include_absent=bool(args.get("include_absent", True)),
        limit=args.get("limit"),
        offset=int(args.get("offset", 0) or 0),
    )


def _h_get_homework_dataset(policy: DataAccessPolicy, args: dict[str, Any]) -> dict[str, Any]:
    return get_homework_dataset(
        policy,
        data_domain=args.get("data_domain"),
        academic_year_id=args.get("academic_year_id"),
        class_id=args.get("class_id"),
        subjects=args.get("subjects"),
        homework_types=args.get("homework_types"),
        person_ids=args.get("person_ids"),
        date_from=args.get("date_from"),
        date_to=args.get("date_to"),
        include_revoked=bool(args.get("include_revoked", False)),
        expand_implicit_submitted=bool(args.get("expand_implicit_submitted", False)),
        limit=args.get("limit"),
        offset=int(args.get("offset", 0) or 0),
    )


def _h_get_notes_and_interventions(policy: DataAccessPolicy, args: dict[str, Any]) -> dict[str, Any]:
    return get_notes_and_interventions_dataset(
        policy,
        data_domain=args.get("data_domain"),
        person_ids=args.get("person_ids"),
        categories=args.get("categories"),
        only_interventions=bool(args.get("only_interventions", False)),
        status=args.get("status"),
        date_from=args.get("date_from"),
        date_to=args.get("date_to"),
        keyword=args.get("keyword"),
        limit=args.get("limit"),
        offset=int(args.get("offset", 0) or 0),
    )


def _h_get_official_benchmarks(policy: DataAccessPolicy, args: dict[str, Any]) -> dict[str, Any]:
    return get_official_benchmarks_dataset(
        policy,
        benchmark_type=str(args.get("benchmark_type", "all")),
        data_domain=args.get("data_domain"),
        academic_year_id=args.get("academic_year_id"),
        grade=args.get("grade"),
        exam_name=args.get("exam_name"),
        subject=args.get("subject"),
        limit=args.get("limit"),
        offset=int(args.get("offset", 0) or 0),
    )


TOOL_SPECS: tuple[DataToolSpec, ...] = (
    DataToolSpec(
        name="get_data_catalog",
        description=(
            "运行时动态扫描数据库，返回所有可访问数据表清单、实时行数、时间范围，以及当前库内的学年、"
            "学期、行政班/教学班、考试、学科、总分口径、跨域关联与核心口径摘要。未来数据库新增表也会实时出现。"
        ),
        input_schema={
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
        handler=_h_get_data_catalog,
    ),
    DataToolSpec(
        name="describe_schema",
        description=(
            "实时内省指定表（或全部可访问表）的真实 SQLite 列定义、数据类型、外键、索引、实时行数、"
            "字段业务语义注解与可选样本行。自动适配未来迁移新增的表与字段。"
        ),
        input_schema={
            "type": "object",
            "properties": {
                "tables": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "可选：指定要查看的表名列表；留空返回全部可访问表。",
                },
                "include_samples": {
                    "type": "boolean",
                    "default": False,
                    "description": "是否附带每张表的前几条真实样本行（默认 false）。",
                },
                "sample_limit": {
                    "type": "integer",
                    "default": 3,
                    "minimum": 1,
                    "maximum": 10,
                    "description": "include_samples=true 时每张表返回的样本行数（1-10，同时受全局 MCP_MAX_ROWS 上限约束，默认 3）。",
                },
            },
            "additionalProperties": False,
        },
        handler=_h_describe_schema,
    ),
    DataToolSpec(
        name="query_table",
        description=(
            "通用 Schema 驱动的只读表查询器：可对库内任意允许访问的表（含未来新增表）进行列投影、"
            "多条件过滤、多列排序与分页拉取，无需手写 SQL。"
        ),
        input_schema={
            "type": "object",
            "required": ["table"],
            "properties": {
                "table": {"type": "string", "description": "必填：目标表名（可先通过 get_data_catalog 查看）。"},
                "columns": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "可选：需要返回的列名列表；留空返回全部列。",
                },
                "filters": {
                    "type": "array",
                    "description": "可选：过滤条件数组（AND 组合）。",
                    "items": {
                        "type": "object",
                        "required": ["column"],
                        "properties": {
                            "column": {"type": "string"},
                            "op": {
                                "type": "string",
                                "enum": ["eq", "ne", "gt", "gte", "lt", "lte", "in", "like", "is_null"],
                                "default": "eq",
                            },
                            "value": {"description": "过滤值；op=in 时传数组，op=is_null 时传 true/false。"},
                        },
                    },
                },
                "order_by": {
                    "type": "array",
                    "description": "可选：排序规则数组。",
                    "items": {
                        "type": "object",
                        "required": ["column"],
                        "properties": {
                            "column": {"type": "string"},
                            "direction": {"type": "string", "enum": ["asc", "desc"], "default": "asc"},
                        },
                    },
                },
                "limit": {"type": "integer", "minimum": 1, "maximum": 5000, "description": "返回行数上限。"},
                "offset": {"type": "integer", "minimum": 0, "default": 0, "description": "分页偏移量。"},
            },
            "additionalProperties": False,
        },
        handler=_h_query_table,
    ),
    DataToolSpec(
        name="execute_readonly_sql",
        description=(
            "三层加固只读 SQLite 分析引擎（仅允许单条 SELECT 或 WITH CTE 查询）：支持任意多表 JOIN、"
            "窗口函数（LAG/RANK/OVER）、分组聚合与 json_each/json_extract；重名输出列自动消歧不覆盖，"
            "供外部智能体完全独立于应用内置逻辑做多维分析。"
        ),
        input_schema={
            "type": "object",
            "required": ["sql"],
            "properties": {
                "sql": {"type": "string", "description": "必填：单条只读 SQLite SELECT 或 WITH 查询语句。"},
                "params": {
                    "description": "可选：参数绑定（数组对应 ?，对象对应 :name 命名占位符）。",
                    "oneOf": [
                        {"type": "array"},
                        {"type": "object"},
                    ],
                },
                "limit": {"type": "integer", "minimum": 1, "maximum": 5000, "description": "最大返回行数（受服务端上限约束）。"},
            },
            "additionalProperties": False,
        },
        handler=_h_execute_readonly_sql,
    ),
    DataToolSpec(
        name="get_students_dataset",
        description=(
            "导出学生全景主数据：身份（含学籍代码 xueji）、全量历史学号别名演进、行政班与教学班历次在籍记录"
            "（含座号/状态/起止有效期）以及班主任↔教学班的显式跨域身份映射。"
        ),
        input_schema={
            "type": "object",
            "properties": {
                "data_domain": {"type": "string", "enum": ["homeroom", "teaching"], "description": "可选：按域过滤；留空返回所有允许的域。"},
                "academic_year_id": {"type": "integer", "description": "可选：按学年 ID 过滤。"},
                "grade": {"type": "integer", "enum": [1, 2, 3], "description": "可选：按年级（1=高一, 2=高二, 3=高三）过滤。"},
                "class_id": {"type": "integer", "description": "可选：按行政班或教学班 ID 过滤。"},
                "person_ids": {"type": "array", "items": {"type": "integer"}, "description": "可选：指定学生 identity_id 列表。"},
                "name_query": {"type": "string", "description": "可选：按姓名或学号别名子串检索。"},
                "include_history": {"type": "boolean", "default": True, "description": "是否包含历史离班/转班/毕业记录（默认 true）。"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 5000},
                "offset": {"type": "integer", "minimum": 0, "default": 0},
            },
            "additionalProperties": False,
        },
        handler=_h_get_students_dataset,
    ),
    DataToolSpec(
        name="get_scores_dataset",
        description=(
            "导出扁平化、可直接用于多维统计建模的逐条原始成绩事实（score_fact）：包含原始分、等级分、年级百分位、"
            "学籍排名、年级排名、显式缺考标记 is_absent（缺考 score=null 绝非 0）以及学生/班级/学年/考试事件维度。"
        ),
        input_schema={
            "type": "object",
            "properties": {
                "data_domain": {"type": "string", "enum": ["homeroom", "teaching"]},
                "academic_year_id": {"type": "integer"},
                "grade": {"type": "integer", "enum": [1, 2, 3]},
                "class_id": {"type": "integer", "description": "行政班或教学班 ID（匹配 class_ref_id）。"},
                "exam_names": {"type": "array", "items": {"type": "string"}, "description": "精确考试名称列表。"},
                "exam_name_contains": {"type": "string", "description": "考试名称子串过滤。"},
                "subjects": {"type": "array", "items": {"type": "string"}, "description": "学科名称列表（如 语文/数学/物理）。"},
                "total_types": {"type": "array", "items": {"type": "string"}, "description": "总分口径列表（如 主三门/3+3/九门）。"},
                "record_kind": {"type": "string", "enum": ["all", "subject", "total"], "default": "all", "description": "all=单科+总分，subject=仅单科，total=仅总分。"},
                "person_ids": {"type": "array", "items": {"type": "integer"}},
                "date_from": {"type": "string", "description": "起始考试日期（YYYY-MM-DD 或 YYYY-MM）。"},
                "date_to": {"type": "string", "description": "截止考试日期（YYYY-MM-DD 或 YYYY-MM；YYYY-MM 自动包含整月）。"},
                "include_absent": {"type": "boolean", "default": True, "description": "是否包含缺考行（默认 true）。"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 5000},
                "offset": {"type": "integer", "minimum": 0, "default": 0},
            },
            "additionalProperties": False,
        },
        handler=_h_get_scores_dataset,
    ),
    DataToolSpec(
        name="get_homework_dataset",
        description=(
            "导出作业布置批次与逐人提交/评价原始明细（附统计排除标记 is_stats_excluded；对 migration: 历史批次自动"
            "按布置日班级有效名册还原应交名单）。设 expand_implicit_submitted=true 可自动展开隐式已交记录。"
        ),
        input_schema={
            "type": "object",
            "properties": {
                "data_domain": {"type": "string", "enum": ["homeroom", "teaching"]},
                "academic_year_id": {"type": "integer"},
                "class_id": {"type": "integer"},
                "subjects": {"type": "array", "items": {"type": "string"}},
                "homework_types": {"type": "array", "items": {"type": "string"}, "description": "按作业内容过滤（#14 起作业种类废弃，此参数匹配 content，历史批次回退旧种类值）。"},
                "person_ids": {"type": "array", "items": {"type": "integer"}},
                "date_from": {"type": "string", "description": "布置日期起（YYYY-MM-DD 或 YYYY-MM）。"},
                "date_to": {"type": "string", "description": "布置日期止（YYYY-MM-DD 或 YYYY-MM；YYYY-MM 自动包含整月）。"},
                "include_revoked": {"type": "boolean", "default": False, "description": "是否包含已撤销批次（默认 false）。"},
                "expand_implicit_submitted": {
                    "type": "boolean",
                    "default": False,
                    "description": "是否展开应交名单中未登记例外的隐式已交行（默认 false）。",
                },
                "limit": {"type": "integer", "minimum": 1, "maximum": 5000, "description": "作业批次分页上限。"},
                "offset": {"type": "integer", "minimum": 0, "default": 0},
            },
            "additionalProperties": False,
        },
        handler=_h_get_homework_dataset,
    ),
    DataToolSpec(
        name="get_notes_and_interventions_dataset",
        description=(
            "导出学生成长/谈话/观察/家访/家长沟通/奖惩档案（ws_student_note）及结构化干预目标与基线状态"
            "（ws_intervention_target），供结合成绩与作业做纵向归因与干预成效分析。"
        ),
        input_schema={
            "type": "object",
            "properties": {
                "data_domain": {"type": "string", "enum": ["homeroom", "teaching"]},
                "person_ids": {"type": "array", "items": {"type": "integer"}},
                "categories": {"type": "array", "items": {"type": "string"}, "description": "如 谈话/观察/家访/家长沟通/奖惩/其他。"},
                "only_interventions": {"type": "boolean", "default": False, "description": "true 时仅返回带干预状态的记录。"},
                "status": {"type": "string", "enum": ["open", "done", "dismissed"], "description": "按干预状态过滤。"},
                "date_from": {"type": "string", "description": "记录日期起（YYYY-MM-DD 或 YYYY-MM）。"},
                "date_to": {"type": "string", "description": "记录日期止（YYYY-MM-DD 或 YYYY-MM；YYYY-MM 自动包含整月）。"},
                "keyword": {"type": "string", "description": "按内容/跟进/问题/措施关键词模糊搜索。"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 5000},
                "offset": {"type": "integer", "minimum": 0, "default": 0},
            },
            "additionalProperties": False,
        },
        handler=_h_get_notes_and_interventions,
    ),
    DataToolSpec(
        name="get_official_benchmarks_dataset",
        description=(
            "导出学校/年级层面的官方基准原始数据：全年级班级均分表（workspace_class_average）、"
            "全年级名次段表（workspace_rank_band）、教学单科官方质量分析表（teaching_exam_scope + "
            "teaching_class_quality）、教学对照名册与系统参考阈值配置。支持稳定排序、offset 翻页、"
            "total_count 与 truncated/next_offset 截断提示（all 模式下 pagination 按分区独立汇报）。"
        ),
        input_schema={
            "type": "object",
            "properties": {
                "benchmark_type": {
                    "type": "string",
                    "enum": ["all", "class_averages", "rank_bands", "teaching_quality", "comparison_rosters", "thresholds"],
                    "default": "all",
                },
                "data_domain": {"type": "string", "enum": ["homeroom", "teaching"]},
                "academic_year_id": {"type": "integer"},
                "grade": {"type": "integer", "enum": [1, 2, 3]},
                "exam_name": {"type": "string", "description": "按考试名称子串过滤。"},
                "subject": {"type": "string", "description": "按教学学科过滤（用于 teaching_quality / comparison_rosters）。"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 5000, "description": "每个分页分区单页返回上限（受 MCP_MAX_ROWS 约束）。"},
                "offset": {"type": "integer", "minimum": 0, "default": 0, "description": "分页偏移量（all 模式下应用于各分页分区，翻页建议指定单一 benchmark_type）。"},
            },
            "additionalProperties": False,
        },
        handler=_h_get_official_benchmarks,
    ),
)

TOOL_BY_NAME: dict[str, DataToolSpec] = {spec.name: spec for spec in TOOL_SPECS}
TOOL_NAMES: tuple[str, ...] = tuple(spec.name for spec in TOOL_SPECS)

RESOURCE_SPECS: tuple[dict[str, str], ...] = (
    {
        "uri": "grade://catalog",
        "name": "grade-data-catalog",
        "description": "实时生成的数据库全景目录（全部可见表、行数、学年、学期、班级、考试与学科维度 JSON）。",
        "mime_type": "application/json",
    },
    {
        "uri": "grade://semantics",
        "name": "grade-domain-semantics",
        "description": "学情数据库领域语义与多维分析避坑指南（缺考 NULL、作业例外制、百分位方向、学籍名次口径等）。",
        "mime_type": "text/markdown",
    },
    {
        "uri": "grade://sql-recipes",
        "name": "grade-sql-recipes",
        "description": "可直接传给 execute_readonly_sql 的常用多维分析 SQL 模板（窗口函数/作业展开/跨域关联/干预追踪）。",
        "mime_type": "text/markdown",
    },
)


def _json_text(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, default=str)


def build_mcp_server(*, explicit_db_path: str | None = None):
    """构建全新数据层 MCP Server（支持 Streamable HTTP 与本地 stdio 两种传输）。"""
    from mcp.server import Server
    from mcp.shared.exceptions import MCPError
    from mcp.types import (
        INTERNAL_ERROR,
        INVALID_PARAMS,
        CallToolRequestParams,
        CallToolResult,
        ErrorData,
        ListResourcesResult,
        ListToolsResult,
        ReadResourceRequestParams,
        ReadResourceResult,
        Resource,
        TextContent,
        TextResourceContents,
        Tool,
        ToolAnnotations,
    )

    readonly_annotations = ToolAnnotations(
        read_only_hint=True,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    )

    # 预先按并发配置初始化工作线程池
    _get_db_executor(load_max_concurrency())

    async def list_tools(ctx, params):
        tools = [
            Tool(
                name=spec.name,
                description=spec.description,
                input_schema=spec.input_schema,
                annotations=readonly_annotations,
            )
            for spec in TOOL_SPECS
        ]
        return ListToolsResult(tools=tools)

    async def call_tool(ctx, params: CallToolRequestParams) -> CallToolResult:
        spec = TOOL_BY_NAME.get(params.name)
        if spec is None:
            return CallToolResult(
                content=[
                    TextContent(
                        type="text",
                        text=_json_text({
                            "error": "unknown_tool",
                            "detail": f"未知工具: {params.name}",
                            "available_tools": list(TOOL_NAMES),
                        }),
                    )
                ],
                is_error=True,
            )

        args = dict(params.arguments or {})
        try:
            policy = load_data_policy(explicit_db_path=explicit_db_path)
            payload = await _run_in_db_pool(policy.max_concurrency, spec.handler, policy, args)
        except DatabaseUnavailableError as exc:
            payload = {"error": "database_unavailable", "detail": str(exc)}
        except QueryTimeoutError as exc:
            payload = {"error": "query_timeout", "detail": str(exc)}
        except Exception as exc:
            logger.exception("MCP tool %s execution failed", params.name)
            payload = {
                "error": "internal_error",
                "detail": f"执行工具 {params.name} 时发生异常: {type(exc).__name__}: {exc}",
            }

        return CallToolResult(
            content=[TextContent(type="text", text=_json_text(payload))],
            is_error="error" in payload,
        )

    async def list_resources(ctx, params):
        resources = [
            Resource(
                name=r["name"],
                uri=r["uri"],
                description=r["description"],
                mimeType=r["mime_type"],
            )
            for r in RESOURCE_SPECS
        ]
        return ListResourcesResult(resources=resources)

    async def read_resource(ctx, params: ReadResourceRequestParams) -> ReadResourceResult:
        uri = str(params.uri)
        if uri == "grade://catalog":
            try:
                policy = load_data_policy(explicit_db_path=explicit_db_path)
                catalog = await _run_in_db_pool(policy.max_concurrency, build_data_catalog, policy)
            except (DatabaseUnavailableError, QueryTimeoutError) as exc:
                raise MCPError(
                    ErrorData(code=INTERNAL_ERROR, message=str(exc))
                ) from exc
            text = _json_text(catalog)
            mime = "application/json"
        elif uri == "grade://semantics":
            text = DOMAIN_SEMANTICS_MD
            mime = "text/markdown"
        elif uri == "grade://sql-recipes":
            text = SQL_RECIPES_MD
            mime = "text/markdown"
        else:
            raise MCPError(
                ErrorData(
                    code=INVALID_PARAMS,
                    message=f"未知资源 URI: {uri}",
                )
            )
        return ReadResourceResult(
            contents=[
                TextResourceContents(
                    uri=uri,
                    mimeType=mime,
                    text=text,
                )
            ]
        )

    return Server(
        SERVER_NAME,
        version=SERVER_VERSION,
        instructions=SERVER_INSTRUCTIONS,
        on_list_tools=list_tools,
        on_call_tool=call_tool,
        on_list_resources=list_resources,
        on_read_resource=read_resource,
    )
