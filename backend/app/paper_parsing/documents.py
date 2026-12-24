"""解析结果 JSON 的严格文档级解析。

只读纯函数：拒绝重复键与 NaN/Infinity，浮点取 ``Decimal`` 保证分值求和
精度。不连接数据库、不读取外部资源。
"""

import json
from decimal import Decimal
from pathlib import Path

from .issues import (
    CODE_DUPLICATE_JSON_KEY,
    CODE_INVALID_CONSTANT,
    CODE_INVALID_JSON,
    PaperParseIssue,
)


def _unique_pairs(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise _DuplicateKeyError(key)
        out[key] = value
    return out


class _DuplicateKeyError(ValueError):
    pass


def _reject_constant(value):
    raise _InvalidConstantError(value)


class _InvalidConstantError(ValueError):
    pass


def load_json_document(text):
    """严格解析 JSON 文本，返回 ``(payload, issues)``。

    接受 ``str`` 或 ``bytes``；``bytes`` 按 UTF-8（含 BOM）解码。语法错误、
    重复键、NaN/Infinity 分别以 ``invalid_json`` / ``duplicate_json_key`` /
    ``invalid_constant`` 报告；解析失败时 payload 为 None。
    """
    if isinstance(text, bytes):
        text = text.decode("utf-8-sig")
    elif text.startswith("\ufeff"):
        text = text[1:]
    try:
        payload = json.loads(
            text,
            object_pairs_hook=_unique_pairs,
            parse_float=Decimal,
            parse_constant=_reject_constant,
        )
        return payload, []
    except _DuplicateKeyError as exc:
        return None, [
            PaperParseIssue(CODE_DUPLICATE_JSON_KEY, "$", f"JSON 对象出现重复键 {exc.args[0]}")
        ]
    except _InvalidConstantError as exc:
        return None, [
            PaperParseIssue(CODE_INVALID_CONSTANT, "$", f"不合法的数值常量 {exc.args[0]}")
        ]
    except (ValueError, UnicodeDecodeError) as exc:
        return None, [PaperParseIssue(CODE_INVALID_JSON, "$", f"JSON 解析失败：{exc}")]


def load_json_file(path):
    """读取并严格解析 UTF-8 文件（含 BOM），供离线脚本使用。"""
    return load_json_document(Path(path).read_text(encoding="utf-8-sig"))
