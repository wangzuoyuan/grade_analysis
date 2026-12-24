"""逐卷计分项与试卷解析契约 v1（docs/contracts/paper-parsing-v1.md）。

纯函数共享模块：不导入数据库、不发起网络请求。结构约束唯一权威为
``data/result.schema.json``；确认状态由服务端（D2，#18）另存，任何输入
路径都无法写入 ``confirmed``。
"""

from .documents import load_json_document, load_json_file
from .issues import PaperParseIssue, PaperParseReport
from .prompt_build import (
    PromptTemplateError,
    build_prompt,
    build_task,
    load_prompt_template,
)
from .schema import SCHEMA_VERSION, load_result_schema, validate_against_schema
from .tasks import new_item_id, new_task_id, reorder_items_to_task, validate_task
from .validate import normalize_result_fields, validate_parsing_result

__all__ = [
    "SCHEMA_VERSION",
    "PaperParseIssue",
    "PaperParseReport",
    "PromptTemplateError",
    "build_prompt",
    "build_task",
    "load_json_document",
    "load_json_file",
    "load_prompt_template",
    "load_result_schema",
    "validate_against_schema",
    "new_task_id",
    "new_item_id",
    "validate_task",
    "reorder_items_to_task",
    "validate_parsing_result",
    "normalize_result_fields",
]
