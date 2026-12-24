"""结果 Schema（draft 2020-12）的加载与结构校验。

Schema 文件随包分发于 ``data/result.schema.json``，是 v1 结构约束的唯一
权威来源；本文档之外的语义检查由 ``validate.py`` 补充。
"""

import json
from functools import lru_cache
from pathlib import Path

from jsonschema import Draft202012Validator

from .issues import CODE_SCHEMA_INVALID, PaperParseIssue

SCHEMA_VERSION = "1.0"

_SCHEMA_PATH = Path(__file__).resolve().parent / "data" / "result.schema.json"


def load_result_schema():
    return json.loads(_SCHEMA_PATH.read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def _validator():
    schema = load_result_schema()
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def _json_path(error):
    path = error.json_path
    return path[2:] if path.startswith("$.") else path


def validate_against_schema(payload):
    """Schema 层校验，返回按位置排序的行级问题。"""
    errors = sorted(_validator().iter_errors(payload), key=lambda e: (_json_path(e), e.message))
    return [
        PaperParseIssue(CODE_SCHEMA_INVALID, _json_path(e), e.message)
        for e in errors
    ]
