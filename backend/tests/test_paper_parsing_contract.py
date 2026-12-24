"""试卷解析契约 v1 一致性测试（docs/contracts/paper-parsing-v1.md）。

自动保持「提示词 ↔ Schema ↔ 样例 ↔ 校验函数」一致。样例与提示词均为虚构
物理卷数据，不含学生记录；本模块不读写数据库、不连接模型。
"""

import copy
import json
import re
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import pytest

from app.paper_parsing import (
    load_json_document,
    load_result_schema,
    new_item_id,
    new_task_id,
    normalize_result_fields,
    reorder_items_to_task,
    validate_against_schema,
    validate_parsing_result,
    validate_task,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
PROMPT_PATH = REPO_ROOT / "docs" / "contracts" / "paper-parsing" / "prompt.md"
TASK_SAMPLE_PATH = REPO_ROOT / "docs" / "contracts" / "paper-parsing" / "task.sample.json"
RESULT_SAMPLE_PATH = REPO_ROOT / "docs" / "contracts" / "paper-parsing" / "result.sample.json"
CHECK_SCRIPT = REPO_ROOT / "scripts" / "check_paper_parsing.py"

_JSON_BLOCK_RE = re.compile(r"```json\s*(.*?)```", re.DOTALL)


def _load(path):
    payload, issues = load_json_document(Path(path).read_text(encoding="utf-8-sig"))
    assert issues == []
    return payload


def _codes(report):
    return {i.code for i in report.issues}


def _validate(task, payload):
    return validate_parsing_result(task, payload)


@pytest.fixture(scope="module")
def sample_task():
    return _load(TASK_SAMPLE_PATH)


@pytest.fixture(scope="module")
def sample_result():
    return _load(RESULT_SAMPLE_PATH)


# ---------------------------------------------------------------- 结构与样例


def test_schema_file_is_valid_and_enforces_sample(sample_result):
    schema = load_result_schema()
    assert schema["$schema"].endswith("draft/2020-12/schema")
    assert validate_against_schema(sample_result) == []


def test_sample_task_and_result_pass_full_validation(sample_task, sample_result):
    assert validate_task(sample_task) == []
    report = _validate(sample_task, sample_result)
    assert report.issues == []
    assert report.ok
    # 3 项总分 11 分核对一致；两小问满分保持空值
    assert report.verifiable_total
    assert report.verified_total == Decimal("11")
    points = {it["item_id"]: it["max_points"] for it in sample_result["items"]}
    assert points["T1"] == 3
    assert points["T2"] is None and points["T3"] is None


def test_row_order_insensitive_and_restorable_by_id(sample_task, sample_result):
    shuffled = copy.deepcopy(sample_result)
    shuffled["items"] = [shuffled["items"][2], shuffled["items"][0], shuffled["items"][1]]
    report = _validate(sample_task, shuffled)
    assert report.ok, report.issues
    restored = reorder_items_to_task(shuffled, sample_task)
    assert restored == sample_result


# ---------------------------------------------------------------- 拒绝用例


def test_reject_wrong_task_id(sample_task, sample_result):
    payload = copy.deepcopy(sample_result)
    payload["task_id"] = "demo-paper-v2"
    report = _validate(sample_task, payload)
    assert not report.ok
    assert "task_id_mismatch" in _codes(report)


def test_reject_missing_and_extra_items(sample_task, sample_result):
    missing = copy.deepcopy(sample_result)
    missing["items"] = [it for it in missing["items"] if it["item_id"] != "T2"]
    report = _validate(sample_task, missing)
    assert "item_missing" in _codes(report)

    extra = copy.deepcopy(sample_result)
    extra["items"].append(copy.deepcopy(extra["items"][0]) | {"item_id": "T4"})
    report = _validate(sample_task, extra)
    assert "item_extra" in _codes(report)


def test_reject_duplicate_item_id(sample_task, sample_result):
    payload = copy.deepcopy(sample_result)
    payload["items"][2]["item_id"] = "T1"  # 与 T1 同 ID、内容不同
    report = _validate(sample_task, payload)
    assert "duplicate_item_id" in _codes(report)


def test_reject_duplicate_json_key():
    payload, issues = load_json_document('{"a": 1, "a": 2}')
    assert payload is None
    assert [i.code for i in issues] == ["duplicate_json_key"]


def test_reject_source_label_tamper(sample_task, sample_result):
    payload = copy.deepcopy(sample_result)
    payload["items"][1]["source_label"] = "2-1x"
    report = _validate(sample_task, payload)
    assert "source_label_mismatch" in _codes(report)


def test_reject_non_finite_numbers(sample_task, sample_result):
    for raw in ('{"x": NaN}', '{"x": Infinity}', '{"x": -Infinity}'):
        payload, issues = load_json_document(raw)
        assert payload is None
        assert [i.code for i in issues] == ["invalid_constant"]
    # 手工构造的 dict 不经解析层，由校验函数深度扫描兜底拒绝
    payload = copy.deepcopy(sample_result)
    payload["paper_max"] = float("nan")
    report = _validate(sample_task, payload)
    assert "invalid_constant" in _codes(report)


def test_reject_points_evidence_rules(sample_task, sample_result):
    # 满分缺失证据
    payload = copy.deepcopy(sample_result)
    payload["items"][0]["points_source"] = None
    report = _validate(sample_task, payload)
    assert "schema_invalid" in _codes(report)
    # 带证据却无满分
    payload = copy.deepcopy(sample_result)
    payload["items"][0]["max_points"] = None
    report = _validate(sample_task, payload)
    assert "schema_invalid" in _codes(report)


def _candidate_item(item_id, source_label, path, max_points):
    return {
        "item_id": item_id,
        "source_label": source_label,
        "question_path": path,
        "question_ref": f"文件1 第1页 {item_id}",
        "match": "matched",
        "kind": "单选",
        "max_points": max_points,
        "points_source": "paper",
        "points_ref": f"文件1 第1页 {path}",
        "points_evidence": f"{path}（{max_points}分）",
        "reference_answer": "B",
        "answer_ref": f"文件1 第2页 答案表 {item_id}",
        "primary_topic": "平抛运动",
        "topic_id": None,
        "secondary_topics": [],
        "skill": "分解初速度",
        "evidence": "小球水平抛出",
        "compare_when": "同考点且设问和难度相近",
        "scoring_mode": "regular",
        "status": "candidate",
        "issues": [],
    }


def _complete_payload(task, points, paper_max=11):
    """全部 candidate、满分齐全的无组结果，用于分值算术用例。"""
    return {
        "schema_version": "1.0",
        "task_id": task["task_id"],
        "answer_layout": "embedded",
        "answer_regions": ["文件1 第2页 下半部答案表"],
        "paper_max": paper_max,
        "paper_max_ref": "文件1 第1页 卷首共11分",
        "items": [
            _candidate_item(it["item_id"], it["source_label"], f"第{idx + 1}题", point)
            for idx, (it, point) in enumerate(zip(task["items"], points))
        ],
        "groups": [],
        "unmatched_questions": [],
        "warnings": [],
    }


def test_reject_total_mismatch(sample_task):
    task = copy.deepcopy(sample_task)
    report = _validate(task, _complete_payload(task, [3, 4, 4]))
    assert report.ok and report.verified_total == Decimal("11")
    report = _validate(task, _complete_payload(task, [3, 4, 5]))
    assert not report.ok
    assert "total_mismatch" in _codes(report)
    assert report.verifiable_total and report.verified_total is None


def test_reject_group_unknown_item_and_overlap(sample_task, sample_result):
    payload = copy.deepcopy(sample_result)
    payload["groups"][0]["item_ids"].append("T9")
    report = _validate(sample_task, payload)
    assert "group_unknown_item" in _codes(report)

    payload = copy.deepcopy(sample_result)
    payload["groups"].append({
        "label": "第1题组",
        "item_ids": ["T3", "T1"],
        "max_points": 4,
        "points_ref": "文件1 第1页 第1题",
    })
    report = _validate(sample_task, payload)
    assert "group_overlap" in _codes(report)


def test_reject_group_points_conflicts(sample_task):
    task = copy.deepcopy(sample_task)
    payload = _complete_payload(task, [3, 4, 4])
    payload["groups"] = [{
        "label": "第2题",
        "item_ids": ["T2", "T3"],
        "max_points": 9,
        "points_ref": "文件1 第1页 第2题（共8分）",
    }]
    report = _validate(task, payload)
    # 子项齐全时合计必须等于组满分
    assert "group_points_conflict" in _codes(report)

    payload = copy.deepcopy(payload)
    payload["groups"][0]["max_points"] = 8
    payload["items"][1]["max_points"] = 9  # T2 已知 9 已不小于组满分 8，T3 未知
    report = _validate(task, payload)
    assert "group_points_conflict" in _codes(report)


def test_reject_forced_confirmed(sample_task, sample_result):
    payload = copy.deepcopy(sample_result)
    payload["items"][0]["status"] = "confirmed"
    report = _validate(sample_task, payload)
    assert not report.ok
    assert "schema_invalid" in _codes(report)


def test_malformed_payloads_return_report_not_exception(sample_task, sample_result):
    """Schema 已收集结构错误；语义层与摘要生成不得对垃圾输入抛未捕获异常。

    覆盖审核复现的 groups=[{"item_ids": [{}]}]（unhashable type）及同类
    非法形态；所有输入都必须返回带路径的问题列表。
    """
    def malformed():
        payload = copy.deepcopy(sample_result)
        payload["groups"] = [{"item_ids": [{}]}]  # 元素非字符串（审核复现）
        yield payload
        payload = copy.deepcopy(sample_result)
        payload["groups"][0]["item_ids"] = "T2T3"  # 字符串而非列表
        yield payload
        payload = copy.deepcopy(sample_result)
        payload["items"][0]["issues"] = [1, {}]  # 摘要拼接遇非字符串元素
        yield payload
        payload = copy.deepcopy(sample_result)
        payload["warnings"] = "不是列表"  # 顶层集合字段类型错误
        payload["unmatched_questions"] = {"a": 1}
        yield payload
        payload = copy.deepcopy(sample_result)
        payload["items"] = "不是列表"  # 结果 items 非列表
        yield payload
        yield [1, 2]  # 结果整体非对象
        yield None

    for payload in malformed():
        report = _validate(sample_task, payload)
        assert not report.ok
        assert report.issues, "非法输入必须返回带路径的问题"
        assert all(issue.path for issue in report.issues)
        assert "schema_invalid" in _codes(report)

    # 任务侧垃圾输入同样不得抛异常
    task = copy.deepcopy(sample_task)
    task["items"] = 5
    report = _validate(task, copy.deepcopy(sample_result))
    assert "task_invalid" in _codes(report)
    assert "item_extra" in _codes(report)


# ------------------------------------------------- 不硬凑全卷


@pytest.mark.parametrize("mode", ["optional", "bonus", "excluded", "unknown"])
def test_special_scoring_modes_do_not_force_total(sample_task, sample_result, mode):
    payload = copy.deepcopy(sample_result)
    payload["items"][0]["scoring_mode"] = mode
    payload["items"][0]["status"] = "review"
    payload["items"][0]["issues"] = ["特殊计分，请人工核对"]
    report = _validate(sample_task, payload)
    assert report.ok, report.issues
    assert not report.verifiable_total
    assert report.verified_total is None


def test_unmatched_item_and_questions_do_not_force_total(sample_task, sample_result):
    payload = copy.deepcopy(sample_result)
    item = payload["items"][0]
    item.update({
        "match": "unmatched",
        "max_points": None,
        "points_source": None,
        "points_ref": None,
        "points_evidence": None,
        "reference_answer": None,
        "answer_ref": None,
        "status": "review",
        "issues": ["卷面第1题为判断题，任务中无对应列"],
    })
    report = _validate(sample_task, payload)
    assert report.ok, report.issues
    assert not report.verifiable_total

    payload = copy.deepcopy(sample_result)
    payload["unmatched_questions"] = ["第4题（判断题）在任务中无对应列"]
    report = _validate(sample_task, payload)
    assert report.ok, report.issues
    assert not report.verifiable_total


def test_group_partial_known_with_known_group_total(sample_task, sample_result):
    """组内子项满分未知但组满分已知、其余齐全：可按组核对，不倒推子项。"""
    payload = copy.deepcopy(sample_result)
    item = payload["items"][1]  # T2 已知 3 分，T3 仍未知
    item.update({
        "max_points": 3,
        "points_source": "paper",
        "points_ref": "文件1 第1页 第2题(1)",
        "points_evidence": "第2题(1)（3分）",
        "status": "candidate",
        "issues": [],
    })
    report = _validate(sample_task, payload)
    assert report.ok, report.issues
    assert report.verifiable_total and report.verified_total == Decimal("11")


# ------------------------------------------------- 列数、重号与短卷


def test_different_column_counts(sample_task):
    task = copy.deepcopy(sample_task)
    payload = _complete_payload(task, [3, 4, 4])
    payload["items"] = payload["items"][:2]
    report = _validate(task, payload)
    assert "item_missing" in _codes(report)

    payload = _complete_payload(task, [3, 4, 4])
    payload["items"].append(_candidate_item("T4", "4", "第4题", 2))
    report = _validate(task, payload)
    assert "item_extra" in _codes(report)


def test_duplicate_source_labels_resolved_by_item_id(sample_task):
    task = {
        "task_id": "demo-paper-dup",
        "notes": "虚构重名列样例",
        "items": [
            {"item_id": "I001", "source_label": "3", "hint": "3", "has_answer_column": True},
            {"item_id": "I002", "source_label": "3", "hint": "3(2)", "has_answer_column": True},
        ],
    }
    assert validate_task(task) == []
    payload = _complete_payload(task, [2, 2], paper_max=4)
    payload["paper_max_ref"] = "文件1 第1页 卷首共4分"
    payload["items"][1]["question_path"] = "第3题(2)"
    report = _validate(task, payload)
    assert report.ok, report.issues
    assert report.verified_total == Decimal("4")

    tampered = copy.deepcopy(payload)
    tampered["items"][1]["source_label"] = "4"
    report = _validate(task, tampered)
    assert "source_label_mismatch" in _codes(report)


def test_short_paper_single_item(sample_task):
    task = {
        "task_id": "demo-paper-short",
        "notes": "虚构短卷样例",
        "items": [{"item_id": "I001", "source_label": "1", "hint": "1", "has_answer_column": True}],
    }
    payload = _complete_payload(task, [2], paper_max=2)
    payload["paper_max_ref"] = "文件1 第1页 卷首共2分"
    report = _validate(task, payload)
    assert report.ok, report.issues
    assert report.verifiable_total and report.verified_total == Decimal("2")


# ------------------------------------------------- 标识、白名单与一致性


def test_identifier_generators():
    first, second = new_task_id(), new_task_id()
    assert first != second
    for task_id in (first, second):
        assert re.fullmatch(r"paper-[0-9a-f]{12}", task_id)
    assert new_item_id(1) == "I001"
    assert new_item_id(12) == "I012"


def test_task_validation_rejects_bad_payloads():
    assert validate_task({"task_id": "t", "items": []}) != []
    assert validate_task({"task_id": "t", "items": [
        {"item_id": "I001", "source_label": "1", "has_answer_column": False},
        {"item_id": "I001", "source_label": "2", "has_answer_column": False},
    ]}) != []
    assert validate_task({"task_id": "t", "items": [
        {"item_id": "I001", "source_label": "1", "has_answer_column": False, "bonus": 1},
    ]}) != []
    assert validate_task({"task_id": "t", "items": [
        {"item_id": "I001", "source_label": "1", "has_answer_column": "no"},
    ]}) != []
    assert validate_task("not-a-dict") != []


def test_normalize_strips_extra_fields_and_blocks_student_data(sample_task, sample_result):
    payload = copy.deepcopy(sample_result)
    payload["students"] = [{"name": "张三"}]  # 伪造学生记录
    payload["items"][0]["internal_note"] = "附加字段"
    report = _validate(sample_task, payload)
    assert not report.ok
    assert "schema_invalid" in _codes(report)  # 学生数据在结构层即被拒绝

    cleaned = normalize_result_fields(payload)
    assert "students" not in cleaned
    assert "internal_note" not in cleaned["items"][0]
    assert normalize_result_fields(sample_result) == sample_result


def test_samples_contain_no_student_records():
    for path in (TASK_SAMPLE_PATH, RESULT_SAMPLE_PATH):
        text = path.read_text(encoding="utf-8")
        for forbidden in ("students", "person", "student_id", "姓名", "学号", "成绩"):
            assert forbidden not in text, f"{path.name} 含疑似学生字段 {forbidden}"


def _prompt_json_blocks():
    return [
        json.loads(match, parse_float=Decimal)
        for match in _JSON_BLOCK_RE.findall(PROMPT_PATH.read_text(encoding="utf-8"))
    ]


def test_prompt_json_blocks_pass_their_checks():
    blocks = _prompt_json_blocks()
    assert len(blocks) == 2
    # 第四节结构示例通过结果 Schema；第五节占位任务通过任务校验
    assert validate_against_schema(blocks[0]) == []
    assert validate_task(blocks[1]) == []
    assert blocks[0] == _load(RESULT_SAMPLE_PATH)  # 与样例返回保持一致


def test_prompt_covers_all_schema_enums():
    props = load_result_schema()["properties"]
    item_props = props["items"]["items"]["properties"]
    text = PROMPT_PATH.read_text(encoding="utf-8")
    for values in (
        props["answer_layout"]["enum"],
        item_props["match"]["enum"],
        item_props["points_source"]["anyOf"][0]["enum"],
        item_props["scoring_mode"]["enum"],
        item_props["status"]["enum"],
    ):
        for value in values:
            assert value in text, f"提示词缺少枚举值 {value}"


def test_offline_check_script(sample_task, sample_result, tmp_path):
    def run(task_path, result_path):
        return subprocess.run(
            [sys.executable, str(CHECK_SCRIPT), str(task_path), str(result_path)],
            capture_output=True, text=True, encoding="utf-8",
        )

    done = run(TASK_SAMPLE_PATH, RESULT_SAMPLE_PATH)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "校验通过" in done.stdout

    broken = copy.deepcopy(sample_result)
    broken["paper_max"] = 12
    broken_path = tmp_path / "broken.json"
    broken_path.write_text(json.dumps(broken, ensure_ascii=False), encoding="utf-8")
    failed = run(TASK_SAMPLE_PATH, broken_path)
    assert failed.returncode != 0
    assert "total_mismatch" in failed.stdout


def test_wheel_packages_schema(tmp_path):
    """安装包必须随包分发 Schema：脱离源码目录解包导入并校验样例。

    pip wheel → 解包 → 摘除 editable 安装的 finder 后仅从解包目录导入，
    断言 schema 模块确来自解包目录且 load_result_schema / 样例全量校验通过。
    """
    import zipfile
    backend_root = REPO_ROOT / "backend"
    dist = tmp_path / "dist"
    build = subprocess.run(
        [sys.executable, "-m", "pip", "wheel", "--no-deps", "--no-build-isolation",
         "--wheel-dir", str(dist), str(backend_root)],
        capture_output=True, text=True,
    )
    assert build.returncode == 0, build.stdout + build.stderr
    wheel_path = next(dist.glob("*.whl"))
    unpacked = tmp_path / "unpacked"
    with zipfile.ZipFile(wheel_path) as zf:
        assert "app/paper_parsing/result.schema.json" in zf.namelist()
        zf.extractall(unpacked)
    probe = tmp_path / "probe.py"
    probe.write_text(
        "import sys\n"
        "target = sys.argv[1]\n"
        # 摘除 PEP660 editable 安装的 finder，确保 app 只从解包目录解析
        "sys.meta_path[:] = [f for f in sys.meta_path\n"
        "                   if 'editable' not in type(f).__name__.lower()]\n"
        "sys.path.insert(0, target)\n"
        "from app.paper_parsing import schema as pp\n"
        "assert pp.__file__.startswith(target), pp.__file__\n"
        "assert pp.load_result_schema()['type'] == 'object'\n"
        "from app.paper_parsing import load_json_file, validate_parsing_result\n"
        "task, _ = load_json_file(sys.argv[2])\n"
        "result, _ = load_json_file(sys.argv[3])\n"
        "report = validate_parsing_result(task, result)\n"
        "assert report.ok, report.issues\n"
        "print('wheel-import ok')\n",
        encoding="utf-8",
    )
    run = subprocess.run(
        [sys.executable, str(probe), str(unpacked), str(TASK_SAMPLE_PATH), str(RESULT_SAMPLE_PATH)],
        capture_output=True, text=True,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    assert "wheel-import ok" in run.stdout
