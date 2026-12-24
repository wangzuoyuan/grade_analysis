"""任务载荷（§3）的生成、校验与行序还原。

task_id / item_id 按本场独立生成，绝不从历史考试沿用；原列名
``source_label`` 可以重复，同一性只看 item_id。
"""

import copy
import uuid

from .issues import CODE_TASK_INVALID, PaperParseIssue

_TASK_FIELDS = {"task_id", "notes", "items"}
_TASK_ITEM_FIELDS = {"item_id", "source_label", "hint", "has_answer_column"}


def new_task_id() -> str:
    return f"paper-{uuid.uuid4().hex[:12]}"


def new_item_id(index: int) -> str:
    """按序生成 item_id，index 从 1 开始。"""
    return f"I{index:03d}"


def _blank(value) -> bool:
    return not isinstance(value, str) or not value.strip()


def validate_task(task):
    """校验任务载荷，返回问题列表。空 items 或重复 item_id 一律拒绝。"""
    if not isinstance(task, dict):
        return [PaperParseIssue(CODE_TASK_INVALID, "$", "任务必须是 JSON 对象")]
    issues = []
    for key in set(task) - _TASK_FIELDS:
        issues.append(PaperParseIssue(CODE_TASK_INVALID, key, f"任务载荷不允许字段 {key}"))
    if _blank(task.get("task_id")):
        issues.append(PaperParseIssue(CODE_TASK_INVALID, "task_id", "task_id 必须为非空白字符串"))
    notes = task.get("notes")
    if notes is not None and _blank(notes):
        issues.append(PaperParseIssue(CODE_TASK_INVALID, "notes", "notes 若提供必须为非空白字符串"))
    items = task.get("items")
    if not isinstance(items, list) or not items:
        issues.append(PaperParseIssue(CODE_TASK_INVALID, "items", "任务至少包含 1 个计分项"))
        return issues
    seen = set()
    for i, item in enumerate(items):
        path = f"items[{i}]"
        if not isinstance(item, dict):
            issues.append(PaperParseIssue(CODE_TASK_INVALID, path, "计分项必须是 JSON 对象"))
            continue
        for key in set(item) - _TASK_ITEM_FIELDS:
            issues.append(PaperParseIssue(CODE_TASK_INVALID, f"{path}.{key}", f"计分项不允许字段 {key}"))
        for key in ("item_id", "source_label"):
            if _blank(item.get(key)):
                issues.append(PaperParseIssue(CODE_TASK_INVALID, f"{path}.{key}", f"{key} 必须为非空白字符串"))
        item_id = item.get("item_id")
        if isinstance(item_id, str):
            if item_id in seen:
                issues.append(PaperParseIssue(CODE_TASK_INVALID, f"{path}.item_id", f"重复计分项 {item_id}"))
            seen.add(item_id)
        if not isinstance(item.get("has_answer_column"), bool):
            issues.append(PaperParseIssue(CODE_TASK_INVALID, f"{path}.has_answer_column", "必须为布尔值"))
        hint = item.get("hint")
        if hint is not None and _blank(hint):
            issues.append(PaperParseIssue(CODE_TASK_INVALID, f"{path}.hint", "hint 若提供必须为非空白字符串"))
    return issues


def task_item_ids(task):
    """按任务顺序返回 item_id 列表；结构异常时返回空列表。"""
    if not isinstance(task, dict) or not isinstance(task.get("items"), list):
        return []
    return [
        item.get("item_id")
        for item in task["items"]
        if isinstance(item, dict) and isinstance(item.get("item_id"), str)
    ]


def reorder_items_to_task(payload, task):
    """按任务 item_id 顺序还原结果行序（深拷贝，不修改输入）。

    任务之外的计分项（校验失败时）保留在末尾，便于人工排查。
    """
    order = {item_id: i for i, item_id in enumerate(task_item_ids(task))}
    items = payload.get("items") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        return copy.deepcopy(payload) if isinstance(payload, dict) else {}
    known = sorted(
        (it for it in items if isinstance(it, dict) and it.get("item_id") in order),
        key=lambda it: order[it["item_id"]],
    )
    rest = [it for it in items if not (isinstance(it, dict) and it.get("item_id") in order)]
    out = copy.deepcopy(payload)
    out["items"] = known + rest
    return out
