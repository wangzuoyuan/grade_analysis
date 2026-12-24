"""校验问题与报告的数据结构。

错误码语义见 docs/contracts/paper-parsing-v1.md §6；``path`` 为 JSON pointer
风格定位（如 ``items[1].max_points``），供核对页与离线脚本输出到行。
"""

from dataclasses import dataclass, field
from decimal import Decimal

# 文档层
CODE_INVALID_JSON = "invalid_json"
CODE_DUPLICATE_JSON_KEY = "duplicate_json_key"
CODE_INVALID_CONSTANT = "invalid_constant"
# 结构层
CODE_SCHEMA_INVALID = "schema_invalid"
# 任务层
CODE_TASK_INVALID = "task_invalid"
# 语义层
CODE_TASK_ID_MISMATCH = "task_id_mismatch"
CODE_ITEM_MISSING = "item_missing"
CODE_ITEM_EXTRA = "item_extra"
CODE_DUPLICATE_ITEM_ID = "duplicate_item_id"
CODE_SOURCE_LABEL_MISMATCH = "source_label_mismatch"
# 分组层
CODE_GROUP_UNKNOWN_ITEM = "group_unknown_item"
CODE_GROUP_OVERLAP = "group_overlap"
# 分值层
CODE_GROUP_POINTS_CONFLICT = "group_points_conflict"
CODE_TOTAL_MISMATCH = "total_mismatch"


@dataclass(frozen=True)
class PaperParseIssue:
    code: str
    path: str
    message: str

    def __str__(self):
        return f"{self.path} {self.code} {self.message}"


@dataclass
class PaperParseReport:
    ok: bool
    issues: list = field(default_factory=list)
    # verifiable_total=True 表示执行了全卷总分核对（无论是否一致）
    verifiable_total: bool = False
    # 仅核对一致时为 paper_max，否则 None（合计值写入 summary）
    verified_total: Decimal | None = None
    summary: str = ""
