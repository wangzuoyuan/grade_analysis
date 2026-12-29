"""Fill the shipped downloads and read them with the actual import adapters."""
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook

from app.ingest.teaching_platform import parse
from app.ingest.ws_parse import parse_homeroom_file, parse_teaching_file


TEMPLATES = Path(__file__).resolve().parents[2] / "frontend/public/templates/scores/v1"
DETAILS = ["teaching-g1-students", "teaching-g23-students", "homeroom-g1-students", "homeroom-g23-students"]
QUALITY = ["teaching-g1-quality", "teaching-g23-teaching-quality", "teaching-g23-admin-quality"]
AVERAGES = ["homeroom-g1-averages", "homeroom-g23-averages"]


@pytest.mark.parametrize("template", DETAILS + QUALITY + AVERAGES)
def test_downloads_are_blank_single_sheet_workbooks(template):
    wb = load_workbook(TEMPLATES / f"{template}.xlsx")
    assert len(wb.worksheets) == 1
    ws = wb.active
    header_rows = 3 if template.startswith("homeroom") and template.endswith("students") else 1 if template.startswith("teaching") and template.endswith("students") else 2
    assert all(cell.value is None for row in ws.iter_rows(min_row=header_rows + 1) for cell in row)
    if template.endswith("students"):
        assert ws.cell(header_rows + 1, 1).number_format == "@"


@pytest.mark.parametrize("grade", [1, 2, 3])
@pytest.mark.parametrize("subject", ["语文", "数学", "英语", "物理"])
def test_platform_detail_download_supports_blank_supplement_and_zero(tmp_path, grade, subject):
    percentile = grade == 1 or subject in ("语文", "数学", "英语")
    name = f"teaching-g{'1' if percentile else '23'}-students"
    wb = load_workbook(TEMPLATES / f"{name}.xlsx")
    ws = wb.active
    for c, value in enumerate(["000TEST01", "模板测试甲", 0], 1):
        ws.cell(2, c, value)
    target = tmp_path / "details.xlsx"
    wb.save(target)
    row = parse(target.read_bytes(), target.name, grade, subject)["rows"][0]
    assert row["alias"] == "000TEST01" and row["score"] == 0
    assert row.get("grade_score") is None and row.get("xueji_rank") is None
    assert row.get("grade_percentile") is None
    ws.cell(2, 4, 9 if percentile else 64)
    if percentile:
        ws.cell(2, 5, 0.25)
    wb.save(target)
    row = parse(target.read_bytes(), target.name, grade, subject)["rows"][0]
    assert row["score"] == 0
    if percentile:
        assert row.get("grade_score") is None
        assert row["xueji_rank"] == 9 and row["grade_percentile"] == 0.25
    else:
        assert row["grade_score"] == 64
        ws.cell(2, 5, 0.023)
        wb.save(target)
        assert parse(target.read_bytes(), target.name, grade, subject)["rows"][0]["grade_percentile"] == 0.023


@pytest.mark.parametrize("grade", [1, 2, 3])
@pytest.mark.parametrize("subject,administrative", [
    ("语文", True), ("数学", True), ("英语", True), ("物理", False), ("物理", True),
])
def test_platform_quality_downloads_preserve_case_and_teacher_rules(tmp_path, grade, administrative, subject):
    percentile = grade == 1 or subject in ("语文", "数学", "英语")
    name = "teaching-g1-quality" if percentile else f"teaching-g23-{'admin' if administrative else 'teaching'}-quality"
    wb = load_workbook(TEMPLATES / f"{name}.xlsx")
    ws = wb.active
    if percentile:
        values = ["模板班型", "TemplateAa", None, 2, 2, 0, 0, 0, 0, 0] + [0] * 8
    else:
        bands = [0] * 22
        bands[6:8] = [2, 1]  # B: both students, 100%.
        values = (["模板班型", "TemplateAa", "模板任课教师"] if administrative else ["TemplateAa", None]) + [2, 2, 0, 61, 0, 91.2, 0, None, 280.7] + bands
    for c, value in enumerate(values, 1):
        ws.cell(3, c, value)
        ws.cell(4, c, value)
    label_col = 2 if percentile or administrative else 1
    teacher_col = label_col + 1
    ws.cell(4, label_col, "TemplateaA")
    ws.cell(4, teacher_col).value = None
    # 百分位模板按表头识别，等级分模板保留下载时的中文班级类别。
    prefix = {1: "高一", 2: "高二", 3: "高三"}[grade]
    kind = "" if percentile else ("行政班" if administrative else "教学班")
    target = tmp_path / f"{prefix}{kind}成绩质量分析模板.xlsx"
    wb.save(target)
    result = parse(target.read_bytes(), target.name, grade, subject)
    expected = ["TemplateAa", "TemplateaA"]
    assert [c["class_label"] for c in result["classes"]] == expected
    assert result["classes"][0]["metrics"]["raw_avg"] == 0
    assert result["classes"][0]["metrics"]["stddev"] == 0
    m = result["classes"][0]["metrics"]
    if percentile:
        assert m["band_scheme"] == "score_range"
        assert m.get("grade_avg") is None
    else:
        assert m["band_scheme"] == "grade11"
        assert (m["chinese_avg"], m["math_avg"], m["english_avg"], m["main_three_avg"]) == (91.2, 0, None, 280.7)
        assert m["grade_avg"] == 61
        b = next(b for b in result["classes"][0]["metrics"]["bands"] if b["label"] == "B")
        assert b == {"label": "B", "count": 2, "ratio": 1}


@pytest.mark.parametrize("grade", [2, 3])
@pytest.mark.parametrize("subject", ["语文", "数学", "英语"])
def test_core_subjects_reject_elective_downloads(grade, subject):
    for kind in ("students", "teaching-quality", "admin-quality"):
        data = (TEMPLATES / f"teaching-g23-{kind}.xlsx").read_bytes()
        with pytest.raises(ValueError, match="年级百分位" if kind == "students" else "质量表格式"):
            parse(data, "教学班模板.xlsx", grade, subject)


@pytest.mark.parametrize("grade", [1, 2, 3])
def test_full_subject_detail_downloads_work_in_both_legacy_adapters(tmp_path, grade):
    source = TEMPLATES / f"homeroom-g{'1' if grade == 1 else '23'}-students.xlsx"
    wb = load_workbook(source)
    ws = wb.active
    values = {1: "000TEST01", 2: 6, 3: 1, 4: "模板测试甲", 5: 0}
    values.update({6: 0.25, 7: 88, 23: 240, 24: 0.5, 25: 9} if grade == 1 else {6: 88, 8: 0, 9: 61, 21: 240, 22: 0.5, 23: 9})
    for c, value in values.items():
        ws.cell(4, c, value)
    # The legacy adapter also uses the grade-bearing download filename.
    filename = f"高{'一' if grade == 1 else '二' if grade == 2 else '三'}全科成绩明细模板.xlsx"
    target = tmp_path / filename
    wb.save(target)
    homeroom = parse_homeroom_file(target, filename, grade, 6, "模板合成考试", "2030-10-10")
    assert homeroom.parsed_ok and homeroom.kind == "student_scores"
    chinese = next(r for r in homeroom.rows if r.get("subject") == "语文")
    assert chinese["score"] == 0 and chinese["alias"] == "000TEST01"
    total = next(r for r in homeroom.rows if r.get("total_type") == "主三门")
    assert total["score"] == 240
    teaching = parse_teaching_file(target, filename, "数学", None, "模板合成考试", "2030-10-10")
    assert teaching.parsed_ok and teaching.rows
    assert all(r.get("subject") == "数学" for r in teaching.rows)
    assert teaching.rows[0]["score"] == 88


@pytest.mark.parametrize("grade", [1, 2, 3])
def test_homeroom_class_average_downloads(tmp_path, grade):
    wb = load_workbook(TEMPLATES / f"homeroom-g{'1' if grade == 1 else '23'}-averages.xlsx")
    ws = wb.active
    for c, value in {1: "模板班型", 2: 6, 3: "模板教师", 4: 0, 5: 88, 13 if grade == 1 else 20: 240}.items():
        ws.cell(3, c, value)
    target = tmp_path / "averages.xlsx"
    wb.save(target)
    result = parse_homeroom_file(target, target.name, grade, 6, "模板合成考试", "2030-10-10")
    assert result.parsed_ok and result.kind == "class_averages"
    row = result.class_averages[0]
    assert row["class_num"] == 6
    assert row["subject_averages"]["语文"] == 0 and row["subject_averages"]["数学"] == 88
    # 高二三总分口径升级为指标包（模板无子列 → {均分: v}）；高一路径仍为裸数值
    assert row["total_averages"]["主三门"] == ({"均分": 240.0} if grade in (2, 3) else 240)
    teaching = parse_teaching_file(target, f"高{'一' if grade == 1 else '二' if grade == 2 else '三'}班级均分模板.xlsx", "数学", None, "模板合成考试", "2030-10-10")
    assert teaching.parsed_ok and teaching.grade == grade
    assert teaching.class_averages[0]["subject_averages"]["数学"] == 88


def test_homeroom_rank_band_file_roundtrip(tmp_path):
    # ws_parse 对名次段文件：kind=rank_bands、rank_band 原样透传、message 含口径与人数
    wb = Workbook()
    ws = wb.active
    ws.append(["六门总分名次段表一（在籍）"])
    ws.append(["班级", "班主任", "1-40", "41-80", "81-120", "121-160"])
    ws.append(["06", "模板教师", 2, 3, 1, 0])
    ws.append(["合计", "—", 2, 3, 1, 0])  # 非数字班级行：忽略
    target = tmp_path / "高二合成名次段期初考名次段.xlsx"
    wb.save(target)
    result = parse_homeroom_file(target, target.name, 2, 6, "模板合成考试", "2030-10-10")
    assert result.parsed_ok and result.kind == "rank_bands"
    assert result.rank_bands["total_type"] == "3+3"
    assert [c["class_num"] for c in result.rank_bands["classes"]] == [6]
    assert result.rank_bands["classes"][0]["bands"][0] == {"label": "1-40", "lo": 1, "hi": 40, "count": 2}
    assert "3+3 口径" in result.message and "共 6 人" in result.message
