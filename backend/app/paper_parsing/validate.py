"""解析结果的全量校验（语义、分组、总分）与持久化白名单净化。

算术语义与总计划 #17 附带的离线校验示例一致：组内子项满分齐全时合计必须
等于组满分，部分已知时已知和必须小于组满分；存在选做、加分、未匹配题、
未知满分或 paper_max 缺失时跳过全卷核对，绝不倒推缺失满分。
"""

import copy
import math
from decimal import Decimal, InvalidOperation

from .issues import (
    CODE_DUPLICATE_ITEM_ID,
    CODE_GROUP_OVERLAP,
    CODE_GROUP_POINTS_CONFLICT,
    CODE_GROUP_UNKNOWN_ITEM,
    CODE_ITEM_EXTRA,
    CODE_ITEM_MISSING,
    CODE_INVALID_CONSTANT,
    CODE_SOURCE_LABEL_MISMATCH,
    CODE_TASK_ID_MISMATCH,
    CODE_TOTAL_MISMATCH,
    PaperParseIssue,
    PaperParseReport,
)
from .schema import load_result_schema, validate_against_schema
from .tasks import task_item_ids, validate_task

_TOP_FIELDS = set(load_result_schema()["properties"])
_ITEM_FIELDS = set(load_result_schema()["properties"]["items"]["items"]["properties"])
_GROUP_FIELDS = set(load_result_schema()["properties"]["groups"]["items"]["properties"])


def _is_number(value) -> bool:
    return isinstance(value, (int, Decimal, float)) and not isinstance(value, bool)


def _scan_non_finite(value, path=""):
    """深度扫描非有限数。

    手工构造的 dict 不经过 JSON 解析层，而 jsonschema 对 NaN 的
    ``exclusiveMinimum`` 比较恒为 False 会漏过，这里统一兜底拒绝。
    """
    issues = []
    if isinstance(value, float) and not math.isfinite(value):
        issues.append(PaperParseIssue(CODE_INVALID_CONSTANT, path, f"不合法的数值 {value}"))
    elif isinstance(value, dict):
        for key, child in value.items():
            issues.extend(_scan_non_finite(child, f"{path}.{key}" if path else key))
    elif isinstance(value, list):
        for i, child in enumerate(value):
            issues.extend(_scan_non_finite(child, f"{path}[{i}]"))
    return issues


def _as_decimal(value):
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def normalize_result_fields(payload):
    """按 Schema properties 白名单净化（顶层 / items / groups 递归）。

    持久化（D2，#18）前必须以本函数输出为准，杜绝任意附加字段进入数据库。
    """
    if not isinstance(payload, dict):
        return {}
    out = {k: copy.deepcopy(v) for k, v in payload.items() if k in _TOP_FIELDS}
    items = out.get("items")
    if isinstance(items, list):
        out["items"] = [
            {k: copy.deepcopy(v) for k, v in it.items() if k in _ITEM_FIELDS}
            if isinstance(it, dict) else it
            for it in items
        ]
    groups = out.get("groups")
    if isinstance(groups, list):
        out["groups"] = [
            {k: copy.deepcopy(v) for k, v in it.items() if k in _GROUP_FIELDS}
            if isinstance(it, dict) else it
            for it in groups
        ]
    return out


def _index_result_items(payload):
    """返回 items 按 item_id 索引（重复行保留首个用于对应检查）。"""
    items = payload.get("items") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        return None
    rows = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        item_id = item.get("item_id")
        if isinstance(item_id, str) and item_id not in rows:
            rows[item_id] = item
    return rows


def validate_parsing_result(task, payload) -> PaperParseReport:
    """全量校验：任务载荷 → Schema 结构 → 任务对应 → 分组与总分。"""
    issues: list[PaperParseIssue] = []
    issues.extend(validate_task(task))

    issues.extend(_scan_non_finite(payload))
    issues.extend(validate_against_schema(payload))

    task_id = task.get("task_id") if isinstance(task, dict) else None
    if isinstance(payload, dict) and task_id is not None:
        result_task_id = payload.get("task_id")
        if isinstance(result_task_id, str) and result_task_id != task_id:
            issues.append(PaperParseIssue(
                CODE_TASK_ID_MISMATCH, "task_id",
                f"任务编号不匹配，请检查试卷或版本（期望 {task_id}，实际 {result_task_id}）",
            ))

    rows = _index_result_items(payload)
    if rows is not None:
        issues.extend(_check_task_mapping(task, payload, rows))
        total, covered = _collect_points(payload, rows, issues)
        issues, verifiable, verified = _check_total(payload, rows, issues, total, covered)
    else:
        verifiable, verified = False, None

    issues.sort(key=lambda i: (i.code, i.path, i.message))
    ok = not issues
    return PaperParseReport(
        ok=ok,
        issues=issues,
        verifiable_total=verifiable,
        verified_total=verified,
        summary=_build_summary(payload, rows, ok, verifiable, verified),
    )


def _check_task_mapping(task, payload, rows):
    """漏项、多项、重复 item_id 与原列名篡改检查。"""
    issues = []
    items = payload.get("items")
    result_items = items if isinstance(items, list) else []
    seen = set()
    for i, item in enumerate(result_items):
        if isinstance(item, dict) and isinstance(item.get("item_id"), str):
            item_id = item["item_id"]
            if item_id in seen:
                issues.append(PaperParseIssue(
                    CODE_DUPLICATE_ITEM_ID, f"items[{i}].item_id", f"重复计分项 {item_id}",
                ))
            seen.add(item_id)

    expected = {item_id: i for i, item_id in enumerate(task_item_ids(task))}
    for item_id in sorted(expected.keys() - rows.keys()):
        issues.append(PaperParseIssue(
            CODE_ITEM_MISSING, f"items[{expected[item_id]}]",
            f"任务计分项 {item_id} 在返回中缺失",
        ))
    for i, item in enumerate(result_items):
        if not isinstance(item, dict):
            continue
        item_id = item.get("item_id")
        if not isinstance(item_id, str) or item_id not in expected:
            continue
        if rows.get(item_id) is not item:
            continue  # 重复行的第二份已按 duplicate_item_id 报告
        expected_label = _task_source_label(task, item_id)
        actual_label = item.get("source_label")
        if expected_label is not None and actual_label != expected_label:
            issues.append(PaperParseIssue(
                CODE_SOURCE_LABEL_MISMATCH, f"items[{i}].source_label",
                f"{item_id} 原表列名不符（期望 {expected_label}，实际 {actual_label}）",
            ))
    for i, item in enumerate(result_items):
        if not isinstance(item, dict):
            continue
        item_id = item.get("item_id")
        if not isinstance(item_id, str) or item_id in expected:
            continue
        issues.append(PaperParseIssue(
            CODE_ITEM_EXTRA, f"items[{i}].item_id", f"任务之外的计分项 {item_id}",
        ))
    return issues


def _task_source_label(task, item_id):
    items = task.get("items") if isinstance(task, dict) else None
    for item in items if isinstance(items, list) else []:
        if isinstance(item, dict) and item.get("item_id") == item_id:
            label = item.get("source_label")
            return label if isinstance(label, str) else None
    return None


def _collect_points(payload, rows, issues):
    """分组检查：未知子项、重叠组、组分值冲突；返回 (合计, 已分组计分项)。

    item_ids 中非字符串元素已在 Schema 层报错，这里剔除后再参与集合运算，
    确保非法输入也能返回带路径的校验报告而不抛异常。
    """
    total = Decimal(0)
    covered = set()
    groups = payload.get("groups") if isinstance(payload, dict) else None
    if not isinstance(groups, list):
        return total, covered
    for gi, group in enumerate(groups):
        path = f"groups[{gi}]"
        if not isinstance(group, dict):
            continue  # 结构问题已由 Schema 层报告
        ids = group.get("item_ids")
        keys = {i for i in ids if isinstance(i, str)} if isinstance(ids, list) else set()
        if not keys:
            continue
        unknown = keys - rows.keys()
        if unknown:
            issues.append(PaperParseIssue(
                CODE_GROUP_UNKNOWN_ITEM, f"{path}.item_ids",
                f"引用了不存在的计分项 {sorted(unknown)}",
            ))
            continue
        if covered & keys:
            issues.append(PaperParseIssue(
                CODE_GROUP_OVERLAP, f"{path}.item_ids",
                f"{group.get('label', path)} 与其他组重叠，请人工核对，保留一层互不重叠的分组",
            ))
        covered.update(keys)
        members = [rows[k] for k in keys]
        if not all(_is_regular(m) for m in members):
            continue
        cap = _as_decimal(group.get("max_points")) if _is_number(group.get("max_points")) else None
        known = [
            _as_decimal(m["max_points"])
            for m in members
            if _is_number(m.get("max_points"))
        ]
        if cap is None:
            continue  # 组满分缺失属结构问题，由 Schema 层报告
        if len(known) == len(keys):
            if sum(known, Decimal(0)) != cap:
                issues.append(PaperParseIssue(
                    CODE_GROUP_POINTS_CONFLICT, path,
                    f"{group.get('label', path)} 小问满分与组满分冲突",
                ))
        elif len(known) < len(keys):
            if sum(known, Decimal(0)) >= cap:
                issues.append(PaperParseIssue(
                    CODE_GROUP_POINTS_CONFLICT, path,
                    f"{group.get('label', path)} 已知小问满分之和已不小于组满分",
                ))
        total += cap
    for item_id in rows.keys() - covered:
        value = rows[item_id].get("max_points")
        if _is_number(value):
            total += _as_decimal(value)
    return total, covered


def _is_regular(item) -> bool:
    return item.get("scoring_mode") == "regular" and item.get("match") == "matched"


def _check_total(payload, rows, issues, total, covered):
    """全卷总分核对：只在口径完整时执行，不硬凑、不倒推。"""
    if not rows:
        return issues, False, None
    incomplete_reason = None
    unmatched_q = payload.get("unmatched_questions") if isinstance(payload, dict) else None
    if isinstance(unmatched_q, list) and unmatched_q:
        incomplete_reason = "存在未匹配题目"
    elif not all(_is_regular(it) for it in rows.values()):
        incomplete_reason = "存在选做、加分、不计分、未匹配或不明确计分的题目"
    else:
        for item_id, item in rows.items():
            value = item.get("max_points")
            if _is_number(value):
                continue
            if item_id not in covered:
                incomplete_reason = "存在组外计分项满分未知"
                break
    paper_max = payload.get("paper_max") if isinstance(payload, dict) else None
    if not _is_number(paper_max):
        paper_max = None
    conflict = any(i.code == CODE_GROUP_POINTS_CONFLICT or i.code == CODE_GROUP_UNKNOWN_ITEM for i in issues)
    if incomplete_reason or paper_max is None or conflict:
        return issues, False, None
    verifiable = True
    if total != Decimal(str(paper_max)):
        issues.append(PaperParseIssue(
            CODE_TOTAL_MISMATCH, "paper_max",
            f"分项及分组合计 {total} 与卷面总分冲突",
        ))
        return issues, verifiable, None
    return issues, verifiable, Decimal(str(paper_max))


def _build_summary(payload, rows, ok, verifiable, verified):
    lines = []
    if verifiable and verified is not None:
        lines.append(f"卷面总分核对一致，共 {verified} 分，组与子项未重复相加。")
    elif verifiable:
        lines.append("全卷总分核对未通过，请核对分项、分组与卷面总分。")
    else:
        lines.append("尚不能核对全卷总分，请查缺失、特殊计分和题目对应。")
    if rows is not None:
        unknown_points = sum(1 for it in rows.values() if not _is_number(it.get("max_points")))
        lines.append(f"结构核对{'通过' if ok else '未通过'}，共 {len(rows)} 项，{unknown_points} 项满分未知。所有候选均需教师确认。")
        for item in rows.values():
            if item.get("status") == "review":
                item_issues = item.get("issues")
                joined = " / ".join(
                    x for x in item_issues if isinstance(x, str)
                ) if isinstance(item_issues, list) else ""
                if joined:
                    lines.append(f"{item.get('item_id')} {item.get('source_label')} {joined}")
        warnings = payload.get("warnings") if isinstance(payload, dict) else None
        unmatched_q = payload.get("unmatched_questions") if isinstance(payload, dict) else None
        for note in warnings if isinstance(warnings, list) else []:
            if isinstance(note, str):
                lines.append(f"请核对 {note}")
        for note in unmatched_q if isinstance(unmatched_q, list) else []:
            if isinstance(note, str):
                lines.append(f"请核对 {note}")
    return "\n".join(lines)
