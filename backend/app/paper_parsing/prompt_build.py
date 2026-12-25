"""外部 AI 通道（#20）与系统内解析（#21）共用的本场提示词构建。

纯函数：给定 D1 通用模板（prompt_template.md，与
docs/contracts/paper-parsing/prompt.md 由一致性测试保持逐字相同）与任务
载荷（§3），生成「本场专用」完整提示词——只替换第五节的占位任务 JSON，
可选在第五节之前插入本场标准考点目录。不读数据库、不发起网络请求、
不调用任何模型。
"""

import json
import re
from pathlib import Path

from .tasks import new_item_id, new_task_id, validate_task

_TEMPLATE_PATH = Path(__file__).resolve().parent / "prompt_template.md"

# 模板中「本场任务数据」一节标题：任务数据必须保持在提示词末尾（正文
# 第二节「使用末尾给出的本场任务数据」），因此考点目录插到本标题之前。
_TASK_SECTION_HEADING = "## 五、本场任务数据"

_JSON_FENCE_RE = re.compile(r"```json\s*\n(.*?)\n\s*```", re.DOTALL)

_TITLE_PREFIX = "# "


class PromptTemplateError(ValueError):
    """模板文件缺失关键结构（标题或任务 JSON 占位围栏）。"""


def load_prompt_template() -> str:
    return _TEMPLATE_PATH.read_text(encoding="utf-8")


def build_task(columns, notes=None, task_id=None):
    """把去身份计分列组装成任务载荷（§3）。

    ``columns`` 每项至少含 ``source_label``，可选 ``hint`` 与
    ``has_answer_column``；原列名可以重复（重名列按不同 item_id 处理），
    item_id 按输入顺序从 I001 递增。task_id 缺省时为本卷独立生成，
    绝不从历史考试沿用。结构不合法时抛 ``ValueError``。
    """
    if not isinstance(columns, list) or not columns:
        raise ValueError("计分列至少需要 1 项")
    if task_id is None:
        task_id = new_task_id()
    items = []
    for i, col in enumerate(columns):
        if not isinstance(col, dict):
            raise ValueError(f"计分列第 {i + 1} 项必须是对象")
        explicit_id = col.get("item_id")
        item_id = (
            explicit_id.strip()
            if isinstance(explicit_id, str) and explicit_id.strip()
            else new_item_id(i + 1)
        )
        item = {
            "item_id": item_id,
            "source_label": col["source_label"],
            "has_answer_column": bool(col.get("has_answer_column", False)),
        }
        hint = col.get("hint")
        if hint:
            item["hint"] = hint
        items.append(item)
    task = {"task_id": task_id, "items": items}
    if notes:
        task["notes"] = notes
    issues = validate_task(task)
    if issues:
        raise ValueError("；".join(str(issue) for issue in issues))
    return task


def build_prompt(
    task,
    exam_name="",
    subject="",
    paper_label="",
    catalog=None,
    template=None,
):
    """生成本场专用完整提示词。

    - 模板正文逐字保留，仅把第五节占位任务 JSON 替换为 ``task``；
    - 考试 / 学科 / 卷别 / 任务号写入标题下的「本场」行（缺失字段省略）；
    - ``catalog``（标准考点目录，``[{"topic_id": ..., "name": ...}]``）非空时，
      以「附」节插入第五节之前，保证任务数据仍是末尾一节。
    """
    text = load_prompt_template() if template is None else template
    heading_at = text.find(_TASK_SECTION_HEADING)
    if heading_at < 0:
        raise PromptTemplateError("模板缺少「本场任务数据」一节")
    head, tail = text[:heading_at], text[heading_at:]

    banner_parts = []
    if exam_name:
        banner_parts.append(f"考试：{exam_name}")
    if subject:
        banner_parts.append(f"学科：{subject}")
    if paper_label:
        banner_parts.append(f"卷别：{paper_label}")
    banner_parts.append(f"任务号：{task.get('task_id', '')}")
    banner = "本场" + "　".join(banner_parts)

    title_end = head.find("\n")
    if title_end < 0 or not head.startswith(_TITLE_PREFIX):
        raise PromptTemplateError("模板缺少一级标题")
    head = (
        head[:title_end]
        + "\n\n"
        + banner
        + head[title_end:]
    )

    catalog_block = ""
    entries = []
    for entry in catalog if isinstance(catalog, list) else []:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        if not isinstance(name, str) or not name.strip():
            continue
        topic_id = entry.get("topic_id")
        entries.append(
            {
                "topic_id": topic_id if isinstance(topic_id, str) and topic_id.strip() else None,
                "name": name.strip(),
            }
        )
    if entries:
        catalog_block = (
            "## 附：本场标准考点目录（可选参照，如能对应请优先选用其中的 topic_id）\n\n"
            "```json\n"
            + json.dumps(entries, ensure_ascii=False, indent=2)
            + "\n```\n\n"
        )

    match = _JSON_FENCE_RE.search(tail)
    if match is None:
        raise PromptTemplateError("模板第五节缺少任务 JSON 占位围栏")
    tail = (
        tail[: match.start()]
        + "```json\n"
        + json.dumps(task, ensure_ascii=False, indent=2)
        + "\n```"
        + tail[match.end():]
    )
    return head + catalog_block + tail
