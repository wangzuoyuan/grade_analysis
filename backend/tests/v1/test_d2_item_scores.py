"""D2 (#18) automated tests: per-paper storage, dynamic XLS/XLSX item-score import,
reconciliation, reuse across classes, revert/reimport, auth/permissions, and 0027->0028 migration.

Uses only synthetic data and isolated temporary directories.
"""

from __future__ import annotations

import io
import json
import os
import struct
from datetime import date

import pytest
from alembic import command
from alembic.config import Config
from openpyxl import Workbook

from app.db.models import SessionLocal, engine
from app.db.workspace_models import (
    AcademicYear,
    ImportBatch,
    ScoreFact,
    TeachingClass,
    TeachingClassMember,
    WorkspaceExamEvent,
    WsPaperClassImport,
    WsPaperItemScore,
    WsPaperScoringItem,
    WsPaperStudentResponse,
    WsPaperVersion,
    WsStudentAlias,
    WsStudentIdentity,
)
from app.ingest.item_scores import MAX_ITEM_FILE_BYTES, parse_item_score_sheet


def _make_38_item_xlsx() -> bytes:
    """Acceptance synthetic sheet:
    - 2-row merged header
    - 21 paired (score + answer) items
    - 17 score-only items (total = 38 scoring items)
    - Group '8' has subtotal + 7 sub-items; standalone '多选8-4' is NOT in group '8'
    - Mixed group '9、16、17' has subtotal + 5 sub-items; independent 16(3), 17(3) outside group
    - Leading-zero student IDs, real zero score, absent student, rounding diff, total mismatch
    """
    wb = Workbook()
    ws = wb.active
    ws.title = "物理小题分"

    # Row 1 & Row 2 headers
    col = 1
    ws.cell(1, col, "学号")
    ws.merge_cells(start_row=1, start_column=col, end_row=2, end_column=col)
    col += 1

    ws.cell(1, col, "姓名")
    ws.merge_cells(start_row=1, start_column=col, end_row=2, end_column=col)
    col += 1

    ws.cell(1, col, "总分")
    ws.merge_cells(start_row=1, start_column=col, end_row=2, end_column=col)
    total_col = col
    col += 1

    # 21 paired score/answer items (1..21)
    paired_cols = []
    for q in range(1, 22):
        ws.cell(1, col, str(q))
        ws.merge_cells(start_row=1, start_column=col, end_row=1, end_column=col + 1)
        ws.cell(2, col, "得分")
        ws.cell(2, col + 1, "作答")
        paired_cols.append((col, col + 1))
        col += 2

    # Group "8": 1 subtotal col + 7 score-only items
    g8_start = col
    ws.cell(1, col, "8")
    ws.merge_cells(start_row=1, start_column=g8_start, end_row=1, end_column=g8_start + 7)
    ws.cell(2, col, "小计")
    g8_sub_col = col
    col += 1
    g8_item_cols = []
    for k in range(1, 8):
        ws.cell(2, col, f"8-{k}")
        g8_item_cols.append(col)
        col += 1

    # Standalone "多选8-4" (NOT in group "8") -> 8th score-only item
    ws.cell(1, col, "多选8-4")
    ws.merge_cells(start_row=1, start_column=col, end_row=2, end_column=col)
    dx84_col = col
    col += 1

    # Mixed group "9、16、17": 1 subtotal col + 5 score-only items -> total 13 score-only so far
    gm_start = col
    ws.cell(1, col, "9、16、17")
    ws.merge_cells(start_row=1, start_column=gm_start, end_row=1, end_column=gm_start + 5)
    ws.cell(2, col, "小计")
    gm_sub_col = col
    col += 1
    gm_item_cols = []
    for lbl in ["9(1)", "9(2)", "16(1)", "16(2)", "17(1)"]:
        ws.cell(2, col, lbl)
        gm_item_cols.append(col)
        col += 1

    # 4 more independent score-only items including 16(3), 17(2), 17(3), 18 -> total 17 score-only
    extra_cols = []
    for lbl in ["16(3)", "17(2)", "17(3)", "18"]:
        ws.cell(1, col, lbl)
        ws.merge_cells(start_row=1, start_column=col, end_row=2, end_column=col)
        extra_cols.append(col)
        col += 1

    assert len(paired_cols) == 21
    assert len(g8_item_cols) + 1 + len(gm_item_cols) + len(extra_cols) == 17

    # Synthetic student rows
    # Row 3: 0001 张三 (normal, with one real 0.0)
    r = 3
    ws.cell(r, 1, "0001")
    ws.cell(r, 2, "张三")
    p_scores = [2.0 if i > 0 else 0.0 for i in range(21)]  # first item is real 0
    for idx, (sc, ac) in enumerate(paired_cols):
        ws.cell(r, sc, p_scores[idx])
        ws.cell(r, ac, "A" if idx % 2 == 0 else "B")
    g8_vals = [1.0] * 7
    ws.cell(r, g8_sub_col, sum(g8_vals))
    for c_i, v in zip(g8_item_cols, g8_vals):
        ws.cell(r, c_i, v)
    ws.cell(r, dx84_col, 3.0)
    gm_vals = [2.0, 2.0, 1.0, 1.0, 2.0]
    ws.cell(r, gm_sub_col, sum(gm_vals))
    for c_i, v in zip(gm_item_cols, gm_vals):
        ws.cell(r, c_i, v)
    ex_vals = [3.0, 2.0, 2.0, 4.0]
    for c_i, v in zip(extra_cols, ex_vals):
        ws.cell(r, c_i, v)
    ws.cell(r, total_col, sum(p_scores) + sum(g8_vals) + 3.0 + sum(gm_vals) + sum(ex_vals))

    # Row 4: 0002 李四 (normal + slight rounding diff 0.2)
    r = 4
    ws.cell(r, 1, "0002")
    ws.cell(r, 2, "李四")
    p_scores2 = [2.0] * 21
    for idx, (sc, ac) in enumerate(paired_cols):
        ws.cell(r, sc, p_scores2[idx])
        ws.cell(r, ac, "A")
    g8_vals2 = [2.0] * 7
    ws.cell(r, g8_sub_col, sum(g8_vals2))
    for c_i, v in zip(g8_item_cols, g8_vals2):
        ws.cell(r, c_i, v)
    ws.cell(r, dx84_col, 2.0)
    gm_vals2 = [1.0, 1.0, 2.0, 2.0, 1.0]
    ws.cell(r, gm_sub_col, sum(gm_vals2))
    for c_i, v in zip(gm_item_cols, gm_vals2):
        ws.cell(r, c_i, v)
    ex_vals2 = [2.0, 1.0, 1.0, 3.0]
    for c_i, v in zip(extra_cols, ex_vals2):
        ws.cell(r, c_i, v)
    exact_sum2 = sum(p_scores2) + sum(g8_vals2) + 2.0 + sum(gm_vals2) + sum(ex_vals2)
    ws.cell(r, total_col, exact_sum2 - 0.2)  # rounding diff 0.2

    # Row 5: 0003 王五 (absent)
    r = 5
    ws.cell(r, 1, "0003")
    ws.cell(r, 2, "王五")
    ws.cell(r, total_col, "缺考")

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _make_html_xls_bytes() -> bytes:
    """Create a synthetic .xls (HTML table format exported by school systems) with merged headers,
    duplicate column names, optional item, and leading-zero student IDs."""
    html = """
    <html><head><meta charset="utf-8"></head><body>
    <table>
      <tr>
        <th rowspan="2">学号</th>
        <th rowspan="2">姓名</th>
        <th rowspan="2">总分</th>
        <th colspan="2">1</th>
        <th rowspan="2">16</th>
        <th rowspan="2">16</th>
        <th rowspan="2">选做21</th>
      </tr>
      <tr>
        <th>得分</th>
        <th>作答</th>
      </tr>
      <tr>
        <td>0001</td><td>张三</td><td>11</td><td>3</td><td>C</td><td>4</td><td>4</td><td></td>
      </tr>
      <tr>
        <td>0002</td><td>李四</td><td>13</td><td>0</td><td>D</td><td>5</td><td>3</td><td>5</td>
      </tr>
    </table>
    </body></html>
    """
    return html.encode("utf-8")


def _make_biff8_xls_bytes() -> bytes:
    """Build a minimal valid OLE2 + BIFF8 binary .xls file with 1 worksheet."""
    def rec(rec_id: int, payload: bytes) -> bytes:
        return struct.pack("<HH", rec_id, len(payload)) + payload

    def biff_label(r: int, c: int, text: str) -> bytes:
        enc = text.encode("utf-16-le")
        return rec(0x0204, struct.pack("<HHHHB", r, c, 0, len(text), 1) + enc)

    def biff_num(r: int, c: int, val: float) -> bytes:
        return rec(0x0203, struct.pack("<HHHd", r, c, 0, float(val)))

    # Build sheet stream first
    sheet_body = bytearray()
    sheet_body += rec(0x0809, struct.pack("<HHHHII", 0x0600, 0x0010, 0, 0, 0, 0))
    headers = ["学号", "姓名", "总分", "T1", "T2"]
    for c_i, h in enumerate(headers):
        sheet_body += biff_label(0, c_i, h)
    sheet_body += biff_label(1, 0, "0001")
    sheet_body += biff_label(1, 1, "张三")
    sheet_body += biff_num(1, 2, 10.0)
    sheet_body += biff_num(1, 3, 4.0)
    sheet_body += biff_num(1, 4, 6.0)
    sheet_body += rec(0x000A, b"")

    # Build globals with BOUNDSHEET pointing to sheet_body
    sname = "Sheet1".encode("latin-1")
    globals_pre = rec(0x0809, struct.pack("<HHHHII", 0x0600, 0x0005, 0, 0, 0, 0))
    bs_placeholder = rec(0x0085, struct.pack("<IHBB", 0, 0, len(sname), 0) + sname)
    eof_rec = rec(0x000A, b"")
    sheet_offset = len(globals_pre) + len(bs_placeholder) + len(eof_rec)
    bs_real = rec(0x0085, struct.pack("<IHBB", sheet_offset, 0, len(sname), 0) + sname)
    workbook_stream = globals_pre + bs_real + eof_rec + bytes(sheet_body)

    # Pad workbook stream to >= 4096 bytes so it uses regular FAT sectors (not mini-stream)
    if len(workbook_stream) < 4096:
        workbook_stream += b"\x00" * (4096 - len(workbook_stream))
    wb_sectors = (len(workbook_stream) + 511) // 512
    workbook_stream += b"\x00" * (wb_sectors * 512 - len(workbook_stream))

    # Layout:
    # Sector 0: FAT
    # Sector 1: Directory
    # Sectors 2 .. 2+wb_sectors-1: Workbook stream
    fat_entries = [-1] * 128
    fat_entries[0] = -3  # FATSECT
    fat_entries[1] = -2  # ENDOFCHAIN (dir)
    for i in range(wb_sectors):
        fat_entries[2 + i] = (2 + i + 1) if i + 1 < wb_sectors else -2
    fat_sector = struct.pack("<128i", *fat_entries)

    def dir_entry(name: str, etype: int, start_s: int, size: int, child: int = -1) -> bytes:
        nm = (name + "\x00").encode("utf-16-le")
        buf = bytearray(128)
        buf[: len(nm)] = nm
        struct.pack_into("<H", buf, 64, len(nm))
        buf[66] = etype
        buf[67] = 1  # black
        struct.pack_into("<iii", buf, 68, -1, -1, child)
        struct.pack_into("<iI", buf, 116, start_s, size)
        return bytes(buf)

    dir_sector = (
        dir_entry("Root Entry", 5, -2, 0, child=1)
        + dir_entry("Workbook", 2, 2, len(workbook_stream), child=-1)
        + b"\x00" * (512 - 256)
    )

    # OLE2 Header (512 bytes)
    hdr = bytearray(512)
    hdr[0:8] = b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1"
    struct.pack_into("<HH", hdr, 24, 0x003E, 0x0003)
    struct.pack_into("<H", hdr, 28, 0xFFFE)
    struct.pack_into("<HH", hdr, 30, 9, 6)  # 512, 64
    struct.pack_into("<i", hdr, 44, 1)  # 1 FAT sector
    struct.pack_into("<i", hdr, 48, 1)  # first dir sector = 1
    struct.pack_into("<I", hdr, 56, 4096)  # mini cutoff
    struct.pack_into("<i", hdr, 60, -2)  # no miniFAT
    struct.pack_into("<i", hdr, 68, -2)  # no DIFAT chain
    difat = [-1] * 109
    difat[0] = 0
    struct.pack_into("<109i", hdr, 76, *difat)

    return bytes(hdr) + fat_sector + dir_sector + workbook_stream


def _seed_teaching_exam(db, ay_name: str = "2025-2026"):
    """Create a synthetic teaching workspace with 2 classes, students, and 1 exam event.

    同一模块库可能被多个用例各 seed 一次：学年名是唯一字段，逐次传不同值。
    """
    ay = AcademicYear(name=ay_name, start_date=date(2025, 9, 1), end_date=date(2026, 7, 1))
    db.add(ay)
    db.flush()

    c1 = TeachingClass(academic_year_id=ay.id, subject="物理", grade=2, label="高二物理1班")
    c2 = TeachingClass(academic_year_id=ay.id, subject="物理", grade=2, label="高二物理2班")
    db.add_all([c1, c2])
    db.flush()

    ev = WorkspaceExamEvent(academic_year_id=ay.id, grade=2, exam_name="高二期中物理")
    db.add(ev)
    db.flush()

    # Class 1 students: 0001 张三, 0002 李四, 0003 王五
    for sid, name in [("0001", "张三"), ("0002", "李四"), ("0003", "王五")]:
        ident = WsStudentIdentity(data_domain="teaching", display_name=name)
        db.add(ident)
        db.flush()
        db.add(
            WsStudentAlias(
                identity_id=ident.id,
                alias_value=sid,
                data_domain="teaching",
                academic_year_id=ay.id,
                alias_scope=str(ay.id),
            )
        )
        db.add(
            TeachingClassMember(
                teaching_class_id=c1.id,
                identity_id=ident.id,
                valid_from=date(2025, 9, 1),
            )
        )
        db.add(
            ScoreFact(
                data_domain="teaching",
                academic_year_id=ay.id,
                exam_name="高二期中物理",
                exam_event_id=ev.id,
                exam_date=date(2025, 11, 10),
                class_ref_id=c1.id,
                identity_id=ident.id,
                subject="物理",
                score=None if name == "王五" else 75.0,
            )
        )

    # Class 2 student: 0101 赵六
    ident6 = WsStudentIdentity(data_domain="teaching", display_name="赵六")
    db.add(ident6)
    db.flush()
    db.add(
        WsStudentAlias(
            identity_id=ident6.id,
            alias_value="0101",
            data_domain="teaching",
            academic_year_id=ay.id,
            alias_scope=str(ay.id),
        )
    )
    db.add(
        TeachingClassMember(
            teaching_class_id=c2.id,
            identity_id=ident6.id,
            valid_from=date(2025, 9, 1),
        )
    )
    db.commit()
    return ay.id, ev.id, c1.id, c2.id


def test_parse_38_items_groups_and_no_double_counting():
    """Acceptance #1: 21 paired + 17 score-only = 38 items, group 8 (7 items) vs 多选8-4,
    mixed group 9、16、17 (5 items) vs independent 16/17 sub-questions, no double counting."""
    xlsx = _make_38_item_xlsx()
    parsed = parse_item_score_sheet(xlsx, "期中小题分.xlsx")

    assert parsed.file_format == "xlsx"
    assert len(parsed.items) == 38
    assert sum(1 for it in parsed.items if it.has_answer_col) == 21
    assert sum(1 for it in parsed.items if not it.has_answer_col) == 17

    # Group "8" has 7 members; "多选8-4" is standalone (group_key is None)
    g8 = next(g for g in parsed.groups if g.group_label == "8")
    assert len(g8.member_item_ids) == 7
    dx84 = next(it for it in parsed.items if "多选8-4" in it.source_label)
    assert dx84.group_key is None

    # Mixed group "9、16、17" has 5 members; independent 16(3), 17(2), 17(3) are outside
    gm = next(g for g in parsed.groups if "9、16、17" in g.group_label)
    assert gm.is_mixed is True
    assert len(gm.member_item_ids) == 5
    indep_16_3 = next(it for it in parsed.items if it.source_label == "16(3)")
    assert indep_16_3.group_key is None

    # Student 0001: leading zero preserved, exact total match (no double counting), real zero
    s1 = parsed.students[0]
    assert s1.student_id_text == "0001"
    assert s1.total_mismatch is False
    assert s1.computed_total == s1.reported_total
    first_item_val = s1.item_values[parsed.items[0].item_id]
    assert first_item_val[0] == 0.0 and first_item_val[1] == "zero"

    # Student 0002: rounding diff 0.2 flagged, not total_mismatch
    s2 = parsed.students[1]
    assert s2.has_rounding_diff is True
    assert s2.total_mismatch is False

    # Student 0003: absent, all scores None with status 'absent'
    s3 = parsed.students[2]
    assert s3.is_absent is True
    assert all(v[0] is None and v[1] == "absent" for v in s3.item_values.values())


def test_parse_both_xls_formats_biff8_and_html():
    """Acceptance #2: both binary BIFF8 .xls and HTML-table .xls with duplicate headers & optional items."""
    biff_xls = _make_biff8_xls_bytes()
    p_biff = parse_item_score_sheet(biff_xls, "biff8_exam.xls")
    assert p_biff.file_format == "xls"
    assert len(p_biff.items) == 2
    assert p_biff.students[0].student_id_text == "0001"
    assert p_biff.students[0].computed_total == 10.0

    html_xls = _make_html_xls_bytes()
    p_html = parse_item_score_sheet(html_xls, "html_exam.xls")
    assert p_html.file_format == "xls"
    assert len(p_html.items) == 4  # 1 (paired), 16, 16 (duplicate header!), 选做21
    # Duplicate "16" columns have distinct col_key & item_id
    dup16 = [it for it in p_html.items if it.source_label == "16"]
    assert len(dup16) == 2
    assert dup16[0].col_key != dup16[1].col_key
    assert dup16[0].item_id != dup16[1].item_id
    # Optional item unselected -> optional_unselected
    opt_item = next(it for it in p_html.items if it.is_optional)
    assert p_html.students[0].item_values[opt_item.item_id][1] == "optional_unselected"
    assert p_html.students[1].item_values[opt_item.item_id][0] == 5.0


def test_api_preview_confirm_double_confirm_overview_reuse_revert(client):
    """End-to-end API test: preview -> confirm -> double-confirm blocked -> overview without paper
    -> reuse across another class -> revert & reimport -> corrupted/oversized file rejected."""
    db = SessionLocal()
    try:
        ay_id, ev_id, c1_id, c2_id = _seed_teaching_exam(db)
    finally:
        db.close()

    xlsx = _make_38_item_xlsx()
    exam_key = f"event:{ev_id}"

    # 1. Preview
    resp = client.post(
        "/api/v1/teaching/item-analysis/preview",
        data={
            "exam_key": exam_key,
            "teaching_class_id": str(c1_id),
            "academic_year_id": str(ay_id),
            "paper_variant": "A卷",
        },
        files={"file": ("期中小题.xlsx", xlsx, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert resp.status_code == 200, resp.text
    pv_data = resp.json()
    assert pv_data["summary"]["item_count"] == 38
    assert pv_data["summary"]["matched_count"] == 2
    assert pv_data["summary"]["absent_count"] == 1
    assert pv_data["summary"]["rounding_diff_count"] == 1
    token = pv_data["token"]

    # 2. Confirm
    c_resp = client.post("/api/v1/teaching/item-analysis/confirm", json={"token": token})
    assert c_resp.status_code == 200, c_resp.text
    c_data = c_resp.json()
    pv_id = c_data["paper_version_id"]
    imp_id = c_data["class_import_id"]

    # 3. Double confirm must be rejected (409)
    dup_resp = client.post("/api/v1/teaching/item-analysis/confirm", json={"token": token})
    assert dup_resp.status_code == 409

    # 4. Overview works without physical paper (max_points is None, avg_score & answer_distribution present)
    ov_resp = client.get(
        f"/api/v1/teaching/item-analysis/overview?exam_key={exam_key}&academic_year_id={ay_id}&teaching_class_id={c1_id}"
    )
    assert ov_resp.status_code == 200, ov_resp.text
    ov = ov_resp.json()
    assert len(ov["items"]) == 38
    assert all(it["max_points"] is None for it in ov["items"])
    first_item = ov["items"][0]
    assert first_item["valid_count"] == 2
    assert first_item["zero_count"] == 1
    assert first_item["absent_count"] == 1
    assert first_item["avg_score"] == 1.0
    assert first_item["answer_distribution"] == {"A": 2}

    # 5. Reuse paper version on Class 2 with a different file
    wb2 = Workbook()
    ws2 = wb2.active
    ws2.append(["学号", "姓名", "总分", "16(3)", "18"])
    ws2.append(["0101", "赵六", 7, 3, 4])
    b2 = io.BytesIO()
    wb2.save(b2)
    r_prev = client.post(
        "/api/v1/teaching/item-analysis/preview",
        data={
            "exam_key": exam_key,
            "teaching_class_id": str(c2_id),
            "academic_year_id": str(ay_id),
            "reuse_paper_version_id": str(pv_id),
        },
        files={"file": ("二班小题.xlsx", b2.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert r_prev.status_code == 200, r_prev.text
    assert r_prev.json()["reuse_info"]["mapped_count"] == 2
    r_conf = client.post("/api/v1/teaching/item-analysis/confirm", json={"token": r_prev.json()["token"]})
    assert r_conf.status_code == 200
    assert r_conf.json()["paper_version_id"] == pv_id

    # 6. Revert Class 1 import
    rev = client.post(f"/api/v1/teaching/item-analysis/imports/{imp_id}/revert?academic_year_id={ay_id}")
    assert rev.status_code == 200
    assert rev.json()["success"] is True

    # 7. Corrupted file & wrong extension rejected with 422
    bad = client.post(
        "/api/v1/teaching/item-analysis/preview",
        data={"exam_key": exam_key, "teaching_class_id": str(c1_id), "academic_year_id": str(ay_id)},
        files={"file": ("broken.xlsx", b"not-a-zip", "application/octet-stream")},
    )
    assert bad.status_code == 422

    # 8. Out-of-scope teaching_class_id rejected
    unauth_cls = client.post(
        "/api/v1/teaching/item-analysis/preview",
        data={"exam_key": exam_key, "teaching_class_id": "999999", "academic_year_id": str(ay_id)},
        files={"file": ("ok.xlsx", xlsx, "application/octet-stream")},
    )
    assert unauth_cls.status_code in (400, 403, 404)


def _class_state(import_id: int) -> tuple[str, int, int]:
    """单个班导入的存储状态快照：(状态, 答卷行数, 逐题得分行数)。

    每次调用自开短会话，避免长会话缓存遮蔽 TestClient 写入的数据。
    """
    own = SessionLocal()
    try:
        ci = own.get(WsPaperClassImport, import_id)
        resp_ids = [
            r.id
            for r in own.query(WsPaperStudentResponse)
            .filter(WsPaperStudentResponse.class_import_id == import_id)
            .all()
        ]
        score_count = (
            own.query(WsPaperItemScore)
            .filter(WsPaperItemScore.response_id.in_(resp_ids))
            .count()
            if resp_ids
            else 0
        )
        return (ci.status, len(resp_ids), score_count)
    finally:
        own.close()


def _make_reuse_xlsx(score_headers: list[str], student: tuple[str, str] = ("0101", "赵六")) -> bytes:
    """两列小题分文件：单行表头 + 单学生（学号带前导零），学生可指定。"""
    wb = Workbook()
    ws = wb.active
    ws.append(["学号", "姓名", "总分", *score_headers])
    ws.append([student[0], student[1], 7, *[3, 4][: len(score_headers)]])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _preview_reuse_request(client, c_id, ay_id, exam_key, pv_id, content, filename="复用.xlsx"):
    return client.post(
        "/api/v1/teaching/item-analysis/preview",
        data={
            "exam_key": exam_key,
            "teaching_class_id": str(c_id),
            "academic_year_id": str(ay_id),
            "reuse_paper_version_id": str(pv_id),
        },
        files={"file": (filename, content, "application/octet-stream")},
    )


def test_reuse_same_class_blocked_when_no_matched_student(client):
    """#39 复审 P1：同班同卷复用、题目全映射但文件里没有任何可匹配学生
    （学号全是陌生号）时，确认必须阻断且旧导入逐位不变；换成真学生后
    同班重导路径仍然成立（旧导入撤销、新导入确认）。"""
    db = SessionLocal()
    try:
        ay_id, ev_id, c1_id, c2_id = _seed_teaching_exam(db, ay_name="2027-2028")
    finally:
        db.close()
    exam_key = f"event:{ev_id}"

    # 一班全量导入作为同班要复用的卷
    resp = client.post(
        "/api/v1/teaching/item-analysis/preview",
        data={
            "exam_key": exam_key,
            "teaching_class_id": str(c1_id),
            "academic_year_id": str(ay_id),
            "paper_variant": "A卷",
        },
        files={"file": ("一班小题.xlsx", _make_38_item_xlsx(), "application/octet-stream")},
    )
    assert resp.status_code == 200, resp.text
    c_resp = client.post("/api/v1/teaching/item-analysis/confirm", json={"token": resp.json()["token"]})
    assert c_resp.status_code == 200, c_resp.text
    pv_id = c_resp.json()["paper_version_id"]
    imp1_id = c_resp.json()["class_import_id"]
    base = _class_state(imp1_id)
    assert base == ("confirmed", 3, 114)

    db = SessionLocal()
    try:
        item_163 = (
            db.query(WsPaperScoringItem)
            .filter(WsPaperScoringItem.paper_version_id == pv_id, WsPaperScoringItem.source_label == "16(3)")
            .one()
        )
        item_172 = (
            db.query(WsPaperScoringItem)
            .filter(WsPaperScoringItem.paper_version_id == pv_id, WsPaperScoringItem.source_label == "17(2)")
            .one()
        )
    finally:
        db.close()

    # 同班（c1）复用同卷：列能全映射，但学号 9999 是陌生人 → matched_count=0
    r_prev = _preview_reuse_request(
        client, c1_id, ay_id, exam_key, pv_id,
        _make_reuse_xlsx(["16(3)", "17(2)"], student=("9999", "陌生甲")),
    )
    assert r_prev.status_code == 200, r_prev.text
    ri = r_prev.json()
    assert ri["reuse_info"]["mapped_count"] == 2
    assert ri["summary"]["matched_count"] == 0

    r_conf = client.post("/api/v1/teaching/item-analysis/confirm", json={"token": ri["token"]})
    assert r_conf.status_code == 422, r_conf.text
    assert "可匹配的学生行" in r_conf.json()["detail"]
    # 旧同班导入逐位不变
    assert _class_state(imp1_id) == base

    # 换成真学生（0001 张三）后同班重导路径成立：旧导入撤销、新导入确认
    r_prev2 = _preview_reuse_request(
        client, c1_id, ay_id, exam_key, pv_id,
        _make_reuse_xlsx(["16(3)", "17(2)"], student=("0001", "张三")),
    )
    assert r_prev2.status_code == 200, r_prev2.text
    assert r_prev2.json()["summary"]["matched_count"] == 1
    r_conf2 = client.post("/api/v1/teaching/item-analysis/confirm", json={"token": r_prev2.json()["token"]})
    assert r_conf2.status_code == 200, r_conf2.text
    assert _class_state(imp1_id) == ("reverted", 0, 0)
    new_imp_id = r_conf2.json()["class_import_id"]
    assert _class_state(new_imp_id) == ("confirmed", 1, 2)


def test_reuse_rejected_when_paper_version_belongs_to_other_exam(client):
    """#39 复审 P1（cc8b2fe）：复用目标卷属于另一场考试时，预览与确认都必须拒绝，
    原考试的导入、答卷与逐题得分逐位不变。覆盖：event 卷 → legacy 考试键、
    legacy 卷 → 同名异日 legacy 键、确认时缓存被篡改指向别场考试。"""
    db = SessionLocal()
    try:
        ay_id, ev_id, c1_id, c2_id = _seed_teaching_exam(db, ay_name="2033-2034")
    finally:
        db.close()
    exam_key = f"event:{ev_id}"

    resp = client.post(
        "/api/v1/teaching/item-analysis/preview",
        data={"exam_key": exam_key, "teaching_class_id": str(c1_id),
              "academic_year_id": str(ay_id), "paper_variant": "A卷"},
        files={"file": ("一班小题.xlsx", _make_38_item_xlsx(), "application/octet-stream")},
    )
    assert resp.status_code == 200, resp.text
    c_resp = client.post("/api/v1/teaching/item-analysis/confirm", json={"token": resp.json()["token"]})
    assert c_resp.status_code == 200, c_resp.text
    pv_id = c_resp.json()["paper_version_id"]
    imp1_id = c_resp.json()["class_import_id"]
    base = _class_state(imp1_id)
    assert base == ("confirmed", 3, 114)

    real = _make_reuse_xlsx(["16(3)", "17(2)"], student=("0001", "张三"))

    # 1) 审核复现：event 考试的卷 + 另一场 legacy 考试键 → 预览即拒绝
    other_key = "legacy:另一场考试|2026-01-10"
    r = _preview_reuse_request(client, c1_id, ay_id, other_key, pv_id, real)
    assert r.status_code == 422, r.text
    assert "不属于当前所选考试" in r.json()["detail"]
    assert _class_state(imp1_id) == base

    # 2) 确认时服务端再核对：合法预览后把缓存里的考试篡改为别场，确认被拒且回滚
    ok = _preview_reuse_request(client, c1_id, ay_id, exam_key, pv_id, real)
    assert ok.status_code == 200, ok.text
    token = ok.json()["token"]
    db = SessionLocal()
    try:
        from app.db.workspace_models import ImportBatch
        batch = db.query(ImportBatch).filter(ImportBatch.token == token).one()
        cache_path = json.loads(batch.scope_json)["cache_path"]
    finally:
        db.close()
    with open(cache_path, encoding="utf-8") as fh:
        payload = json.load(fh)
    payload.update(exam_event_id=None, exam_name="另一场考试", exam_date="2026-01-10")
    with open(cache_path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False)
    bad = client.post("/api/v1/teaching/item-analysis/confirm", json={"token": token})
    assert bad.status_code == 422, bad.text
    assert _class_state(imp1_id) == base
    db = SessionLocal()
    try:
        from app.db.workspace_models import ImportBatch
        assert db.query(ImportBatch).filter(ImportBatch.token == token).one().status == "pending"
    finally:
        db.close()

    # 3) legacy 卷：同名异日 legacy 键复用被拒，同名同日放行
    d1 = "legacy:旧考试|2026-03-01"
    lp = client.post(
        "/api/v1/teaching/item-analysis/preview",
        data={"exam_key": d1, "teaching_class_id": str(c2_id), "academic_year_id": str(ay_id)},
        files={"file": ("旧.xlsx", _make_reuse_xlsx(["16(3)", "17(2)"]), "application/octet-stream")},
    )
    assert lp.status_code == 200, lp.text
    lc = client.post("/api/v1/teaching/item-analysis/confirm", json={"token": lp.json()["token"]})
    assert lc.status_code == 200, lc.text
    legacy_pv = lc.json()["paper_version_id"]
    legacy_imp = lc.json()["class_import_id"]
    legacy_base = _class_state(legacy_imp)

    other_day = _preview_reuse_request(client, c2_id, ay_id, "legacy:旧考试|2026-03-02", legacy_pv,
                                       _make_reuse_xlsx(["16(3)", "17(2)"]))
    assert other_day.status_code == 422, other_day.text
    other_name = _preview_reuse_request(client, c2_id, ay_id, "legacy:新考试|2026-03-01", legacy_pv,
                                        _make_reuse_xlsx(["16(3)", "17(2)"]))
    assert other_name.status_code == 422, other_name.text
    as_event = _preview_reuse_request(client, c2_id, ay_id, exam_key, legacy_pv,
                                      _make_reuse_xlsx(["16(3)", "17(2)"]))
    assert as_event.status_code == 422, as_event.text
    assert _class_state(legacy_imp) == legacy_base

    same = _preview_reuse_request(client, c2_id, ay_id, d1, legacy_pv, _make_reuse_xlsx(["16(3)", "17(2)"]))
    assert same.status_code == 200, same.text


def test_empty_scoring_items_rejected_preserves_previous_import(client):
    """#39 复审 P1（b5f8e4f）：只有总分列或手动忽略全部计分列导致 item_count=0 时，
    预览须明确告警、确认须 422 阻断且旧导入逐位不变；含真实零分的合法导入不受影响。"""
    db = SessionLocal()
    try:
        ay_id, ev_id, c1_id, _ = _seed_teaching_exam(db, ay_name="2034-2035")
    finally:
        db.close()
    exam_key = f"event:{ev_id}"

    # 先导入一班 38 题作为旧数据
    resp = client.post(
        "/api/v1/teaching/item-analysis/preview",
        data={
            "exam_key": exam_key,
            "teaching_class_id": str(c1_id),
            "academic_year_id": str(ay_id),
            "paper_variant": "A卷",
        },
        files={"file": ("一班小题.xlsx", _make_38_item_xlsx(), "application/octet-stream")},
    )
    assert resp.status_code == 200, resp.text
    c_resp = client.post("/api/v1/teaching/item-analysis/confirm", json={"token": resp.json()["token"]})
    assert c_resp.status_code == 200, c_resp.text
    pv_id = c_resp.json()["paper_version_id"]
    imp1_id = c_resp.json()["class_import_id"]
    base = _class_state(imp1_id)
    assert base == ("confirmed", 3, 114)

    # 1) 仅含学号、姓名、总分三列（0 计分项）
    only_total = _make_reuse_xlsx([], student=("0001", "张三"))
    p_empty = _preview_reuse_request(client, c1_id, ay_id, exam_key, pv_id, only_total, filename="仅总分.xlsx")
    assert p_empty.status_code == 200, p_empty.text
    pe_data = p_empty.json()
    assert pe_data["summary"]["item_count"] == 0
    assert pe_data["reuse_info"]["complete"] is False
    assert any("未识别到任何计分项" in w for w in pe_data["warnings"])

    c_empty = client.post("/api/v1/teaching/item-analysis/confirm", json={"token": pe_data["token"]})
    assert c_empty.status_code == 422, c_empty.text
    assert "未包含任何计分项" in c_empty.json()["detail"]
    assert _class_state(imp1_id) == base

    # 2) 手动把全部计分列覆盖为 ignored
    two_cols = _make_reuse_xlsx(["16(3)", "17(2)"], student=("0001", "张三"))
    p_ign = client.post(
        "/api/v1/teaching/item-analysis/preview",
        data={
            "exam_key": exam_key,
            "teaching_class_id": str(c1_id),
            "academic_year_id": str(ay_id),
            "reuse_paper_version_id": str(pv_id),
            "column_overrides_json": json.dumps({"3": {"col_role": "ignored"}, "4": {"col_role": "ignored"}}),
        },
        files={"file": ("全忽略.xlsx", two_cols, "application/octet-stream")},
    )
    assert p_ign.status_code == 200, p_ign.text
    pi_data = p_ign.json()
    assert pi_data["summary"]["item_count"] == 0
    assert any("未识别到任何计分项" in w for w in pi_data["warnings"])

    c_ign = client.post("/api/v1/teaching/item-analysis/confirm", json={"token": pi_data["token"]})
    assert c_ign.status_code == 422, c_ign.text
    assert _class_state(imp1_id) == base

    # 3a) 有有效题头与匹配学生，但小题分全空白（复审 23ff153 复现场景）
    wb_blank = Workbook()
    ws_b = wb_blank.active
    ws_b.append(["学号", "姓名", "总分", "16(3)", "17(2)"])
    ws_b.append(["0001", "张三", 88, None, None])
    p_blank = _preview_reuse_request(client, c1_id, ay_id, exam_key, pv_id, _wb_bytes(wb_blank), filename="全空白.xlsx")
    assert p_blank.status_code == 200, p_blank.text
    pb_data = p_blank.json()
    assert pb_data["summary"]["matched_count"] == 1
    assert pb_data["summary"]["held_count"] == 0
    assert any("未检测到任何有效小题分" in w for w in pb_data["warnings"])

    c_blank = client.post("/api/v1/teaching/item-analysis/confirm", json={"token": pb_data["token"]})
    assert c_blank.status_code == 422, c_blank.text
    assert "不包含任何有效小题分" in c_blank.json()["detail"]
    assert _class_state(imp1_id) == base

    # 3b) 有有效题头与匹配学生，但小题分全为非法文本
    wb_inv = Workbook()
    ws_i = wb_inv.active
    ws_i.append(["学号", "姓名", "总分", "16(3)", "17(2)"])
    ws_i.append(["0001", "张三", 88, "abc", "N/A"])
    p_inv = _preview_reuse_request(client, c1_id, ay_id, exam_key, pv_id, _wb_bytes(wb_inv), filename="全非法.xlsx")
    assert p_inv.status_code == 200, p_inv.text
    assert any("未检测到任何有效小题分" in w for w in p_inv.json()["warnings"])
    c_inv = client.post("/api/v1/teaching/item-analysis/confirm", json={"token": p_inv.json()["token"]})
    assert c_inv.status_code == 422, c_inv.text
    assert _class_state(imp1_id) == base

    # 4) 真实零分的合法导入仍正常通过
    wb_zero = Workbook()
    ws_z = wb_zero.active
    ws_z.append(["学号", "姓名", "总分", "16(3)", "17(2)"])
    ws_z.append(["0001", "张三", 0, 0, 0])
    p_zero = _preview_reuse_request(client, c1_id, ay_id, exam_key, pv_id, _wb_bytes(wb_zero), filename="真零分.xlsx")
    assert p_zero.status_code == 200, p_zero.text
    assert p_zero.json()["summary"]["item_count"] == 2
    c_zero = client.post("/api/v1/teaching/item-analysis/confirm", json={"token": p_zero.json()["token"]})
    assert c_zero.status_code == 200, c_zero.text
    assert _class_state(c_zero.json()["class_import_id"]) == ("confirmed", 1, 2)


def test_duplicate_resolved_identity_rows_held(client):
    """#39 复审 P2：同一学生的两行（一行有学号、一行只有姓名）都会解析到
    同一身份，提交前必须全部暂缓，防止同一人成绩被双重聚合。"""
    db = SessionLocal()
    try:
        ay_id, ev_id, c1_id, c2_id = _seed_teaching_exam(db, ay_name="2028-2029")
    finally:
        db.close()
    exam_key = f"event:{ev_id}"

    wb = Workbook()
    ws = wb.active
    ws.append(["学号", "姓名", "总分", "16(3)", "18"])
    ws.append(["0001", "张三", 7, 3, 4])
    ws.append(["", "张三", 7, 2, 1])  # 只有姓名，姓名在班内唯一 → 同一身份
    buf = io.BytesIO()
    wb.save(buf)

    resp = client.post(
        "/api/v1/teaching/item-analysis/preview",
        data={"exam_key": exam_key, "teaching_class_id": str(c1_id), "academic_year_id": str(ay_id)},
        files={"file": ("重名两行.xlsx", buf.getvalue(), "application/octet-stream")},
    )
    assert resp.status_code == 200, resp.text
    students = resp.json()["students"]
    assert len(students) == 2
    assert all(s["row_status"] == "held" for s in students), students
    assert resp.json()["summary"]["held_count"] == 2

    # 确认（新建版本）成功，但两行都以 held 入库，概览的 held_rows 可见
    c_resp = client.post("/api/v1/teaching/item-analysis/confirm", json={"token": resp.json()["token"]})
    assert c_resp.status_code == 200, c_resp.text
    ov_resp = client.get(
        f"/api/v1/teaching/item-analysis/overview?exam_key={exam_key}&academic_year_id={ay_id}&teaching_class_id={c1_id}"
    )
    assert ov_resp.status_code == 200, ov_resp.text
    assert len(ov_resp.json()["held_rows"]) == 2
    # 两行 held：已提交统计不含他们的逐题得分
    first_item = ov_resp.json()["items"][0]
    assert first_item["valid_count"] == 0


def test_roster_empty_before_enrollment_leaves_rows_unmatched(client):
    """#39 复审 P2：考试日期早于全部成员入班时，名册保持为空，
    期外学生一律 unmatched，不得回退到历史成员误匹配。"""
    db = SessionLocal()
    try:
        ay_id, _, c1_id, _ = _seed_teaching_exam(db, ay_name="2029-2030")
        # 新建一场早于入班（valid_from=2025-09-01）的考试：exam_date=2025-08-20
        ev2 = WorkspaceExamEvent(academic_year_id=ay_id, grade=2, exam_name="入学前摸底")
        db.add(ev2)
        db.flush()
        db.add(
            ScoreFact(
                data_domain="teaching",
                academic_year_id=ay_id,
                exam_name="入学前摸底",
                exam_event_id=ev2.id,
                exam_date=date(2025, 8, 20),
                class_ref_id=c1_id,
                identity_id=1,
                subject="物理",
                score=70.0,
            )
        )
        db.commit()
        early_key = f"event:{ev2.id}"
    finally:
        db.close()

    resp = client.post(
        "/api/v1/teaching/item-analysis/preview",
        data={"exam_key": early_key, "teaching_class_id": str(c1_id), "academic_year_id": str(ay_id)},
        files={"file": ("期外.xlsx", _make_reuse_xlsx(["16(3)", "18"]), "application/octet-stream")},
    )
    assert resp.status_code == 200, resp.text
    summary = resp.json()["summary"]
    assert summary["matched_count"] == 0
    assert summary["unmatched_count"] == 1


def test_parse_group_equal_subquestions_not_treated_as_subtotal():
    """#39 复审 P1：组内两个真实子题分值恰好相等时，第一列不得因数值吻合
    被误判为小计——无表头证据的歧义列一律保留为计分项。"""
    wb = Workbook()
    ws = wb.active
    ws.cell(1, 1, "学号")
    ws.merge_cells(start_row=1, start_column=1, end_row=2, end_column=1)
    ws.cell(1, 2, "姓名")
    ws.merge_cells(start_row=1, start_column=2, end_row=2, end_column=2)
    ws.cell(1, 3, "总分")
    ws.merge_cells(start_row=1, start_column=3, end_row=2, end_column=3)
    ws.cell(1, 4, "题组八")
    ws.merge_cells(start_row=1, start_column=4, end_row=1, end_column=5)
    ws.cell(2, 4, "8(1)")
    ws.cell(2, 5, "8(2)")
    ws.cell(3, 1, "0001")
    ws.cell(3, 2, "张三")
    ws.cell(3, 3, 6)
    ws.cell(3, 4, 3)
    ws.cell(3, 5, 3)
    ws.cell(4, 1, "0002")
    ws.cell(4, 2, "李四")
    ws.cell(4, 3, 8)
    ws.cell(4, 4, 4)
    ws.cell(4, 5, 4)

    parsed = parse_item_score_sheet(_wb_bytes(wb), "等分子题.xlsx")

    assert len(parsed.items) == 2
    # 组成员列的 source_label 组合了组标签（如「题组八-8(1)」），按叶头判断
    assert all(
        any(it.source_label.endswith(leaf) for leaf in ("8(1)", "8(2)"))
        for it in parsed.items
    )
    assert not any(col.col_role == "group_subtotal" for col in parsed.columns)
    g = parsed.groups[0]
    assert len(g.member_item_ids) == 2
    s1 = parsed.students[0]
    assert s1.computed_total == 6.0
    assert s1.total_mismatch is False


def _wb_bytes(wb) -> bytes:
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_parse_html_xls_gb18030_keeps_chinese():
    """#39 复审 P2：GB18030 编码的 HTML .xls 不得因 utf-8 宽松解码丢失
    中文表头与姓名——严格解码回退后身份列与姓名完整保留。"""
    html = (
        "<html><head><meta charset=\"gb2312\"></head><body><table>"
        "<tr><th>学号</th><th>姓名</th><th>总分</th><th>16</th></tr>"
        "<tr><td>0001</td><td>张三</td><td>7</td><td>4</td></tr>"
        "</table></body></html>"
    )
    parsed = parse_item_score_sheet(html.encode("gb18030"), "gb_exam.xls")
    assert parsed.file_format == "xls"
    assert len(parsed.items) == 1
    s = parsed.students[0]
    assert s.student_name == "张三"
    assert s.student_id_text == "0001"
    assert s.computed_total == 4.0

    # 无 charset 声明的 GB18030 同样可解
    html2 = (
        "<html><body><table>"
        "<tr><th>学号</th><th>姓名</th><th>总分</th><th>16</th></tr>"
        "<tr><td>0002</td><td>李四</td><td>5</td><td>5</td></tr>"
        "</table></body></html>"
    )
    parsed2 = parse_item_score_sheet(html2.encode("gb18030"), "gb_no_charset.xls")
    assert parsed2.students[0].student_name == "李四"


def test_overview_filters_legacy_versions_by_exam_date(client):
    """#39 复审 P2：同名异日的 legacy 考试在概览中按考试日期过滤版本，
    复用下拉不再暴露另一场考试的卷。"""
    db = SessionLocal()
    try:
        ay_id, _, c1_id, _ = _seed_teaching_exam(db, ay_name="2030-2031")
        for day, label in ((date(2020, 1, 1), "一月卷"), (date(2020, 2, 1), "二月卷")):
            db.add(
                WsPaperVersion(
                    academic_year_id=ay_id,
                    exam_event_id=None,
                    exam_name="合成旧测",
                    exam_date=day,
                    subject="物理",
                    paper_variant="main",
                    version_no=1,
                    status="confirmed",
                    source_label=label,
                )
            )
        db.commit()
    finally:
        db.close()

    ov1 = client.get(
        f"/api/v1/teaching/item-analysis/overview?exam_key=legacy:合成旧测|2020-01-01&academic_year_id={ay_id}&teaching_class_id={c1_id}"
    )
    assert ov1.status_code == 200, ov1.text
    v1 = ov1.json()["paper_versions"]
    assert len(v1) == 1
    assert v1[0]["source_label"] == "一月卷"

    # 不带日期的 legacy 键只看 exam_date 为空的版本（本场没有 → 空）
    ov_none = client.get(
        f"/api/v1/teaching/item-analysis/overview?exam_key=legacy:合成旧测|&academic_year_id={ay_id}&teaching_class_id={c1_id}"
    )
    assert ov_none.status_code == 200, ov_none.text
    assert ov_none.json()["paper_versions"] == []


def test_reuse_confirm_blocked_on_incomplete_mapping_preserves_previous_import(client):
    """#18 审核 P1：复用映射零匹配/部分匹配必须阻断确认，未映射列绝不能被
    静默跳过后仍撤销同班旧导入；人工映射显式错误在预览期即拒绝；
    确认失败后旧导入的答卷与逐题得分逐位不变。"""
    db = SessionLocal()
    try:
        ay_id, ev_id, c1_id, c2_id = _seed_teaching_exam(db, ay_name="2026-2027")
    finally:
        db.close()
    exam_key = f"event:{ev_id}"

    # 一班全量导入 38 题卷（3 学生 × 38 题 = 114 行得分），作为要复用的卷
    resp = client.post(
        "/api/v1/teaching/item-analysis/preview",
        data={
            "exam_key": exam_key,
            "teaching_class_id": str(c1_id),
            "academic_year_id": str(ay_id),
            "paper_variant": "A卷",
        },
        files={"file": ("一班小题.xlsx", _make_38_item_xlsx(), "application/octet-stream")},
    )
    assert resp.status_code == 200, resp.text
    c_resp = client.post("/api/v1/teaching/item-analysis/confirm", json={"token": resp.json()["token"]})
    assert c_resp.status_code == 200, c_resp.text
    pv_id = c_resp.json()["paper_version_id"]
    imp1_id = c_resp.json()["class_import_id"]

    db = SessionLocal()
    try:
        base = _class_state(imp1_id)
        assert base == ("confirmed", 3, 114), base
        item_163 = (
            db.query(WsPaperScoringItem)
            .filter(WsPaperScoringItem.paper_version_id == pv_id, WsPaperScoringItem.source_label == "16(3)")
            .one()
        )
        # 卷上 "18" 有两列（paired 第 18 题与独立 18 列）同名，人工映射目标
        # 选用唯一标签 "17(2)" 保证确定性
        item_172 = (
            db.query(WsPaperScoringItem)
            .filter(WsPaperScoringItem.paper_version_id == pv_id, WsPaperScoringItem.source_label == "17(2)")
            .one()
        )
    finally:
        db.close()

    def _preview_reuse(headers, mapping=None):
        form = {
            "exam_key": exam_key,
            "teaching_class_id": str(c2_id),
            "academic_year_id": str(ay_id),
            "reuse_paper_version_id": str(pv_id),
        }
        if mapping is not None:
            form["reuse_mapping_json"] = json.dumps(mapping)
        return client.post(
            "/api/v1/teaching/item-analysis/preview",
            data=form,
            files={"file": ("二班小题.xlsx", _make_reuse_xlsx(headers), "application/octet-stream")},
        )

    def _confirm_and_check_reverted(token, bad_token_preserved=True):
        r = client.post("/api/v1/teaching/item-analysis/confirm", json={"token": token})
        assert r.status_code == 422, r.text
        assert r.json()["error"] == "invalid_scope_param"
        if bad_token_preserved:
            db = SessionLocal()
            try:
                batch = db.query(ImportBatch).filter(ImportBatch.token == token).one()
                # 失败回滚后凭据回到 pending，绝不卡死在 applying
                assert batch.status == "pending", batch.status
            finally:
                db.close()
        assert _class_state(imp1_id) == base
        return r

    # 1) 零匹配（91/92 与卷上任何列都对不上）：预览可见未映射，确认被阻断
    r_prev = _preview_reuse(["91", "92"])
    assert r_prev.status_code == 200, r_prev.text
    ri = r_prev.json()["reuse_info"]
    assert ri["mapped_count"] == 0
    assert ri["complete"] is False
    assert len(ri["unmapped_source_items"]) == 2
    r_conf = _confirm_and_check_reverted(r_prev.json()["token"])
    assert "2/2" in r_conf.json()["detail"]

    # 2) 部分匹配（16(3) 自动命中、91 匹配不上）：同样阻断，不允许部分导入
    r_prev2 = _preview_reuse(["16(3)", "91"])
    assert r_prev2.status_code == 200, r_prev2.text
    ri2 = r_prev2.json()["reuse_info"]
    assert ri2["mapped_count"] == 1
    assert ri2["complete"] is False
    assert len(ri2["unmapped_source_items"]) == 1
    r_conf2 = _confirm_and_check_reverted(r_prev2.json()["token"])
    assert "1/2" in r_conf2.json()["detail"]

    # 3) 人工映射的显式错误在预览期即拒绝（撞车 / 目标不存在 / 列号不存在）
    dup = _preview_reuse(["16(3)", "18"], mapping={"3": item_163.item_id, "4": item_163.item_id})
    assert dup.status_code == 422
    missing = _preview_reuse(["16(3)", "18"], mapping={"3": "no-such-target-item"})
    assert missing.status_code == 422
    bad_col = _preview_reuse(["16(3)", "18"], mapping={"99": item_163.item_id})
    assert bad_col.status_code == 422
    assert _class_state(imp1_id) == base

    # 4) 人工把 91→16(3)、92→17(2) 显式映射（列号错位纠正）后可正常确认
    r_prev3 = _preview_reuse(["91", "92"], mapping={"3": item_163.item_id, "4": item_172.item_id})
    assert r_prev3.status_code == 200, r_prev3.text
    ri3 = r_prev3.json()["reuse_info"]
    assert ri3["mapped_count"] == 2 and ri3["complete"] is True
    r_conf3 = client.post("/api/v1/teaching/item-analysis/confirm", json={"token": r_prev3.json()["token"]})
    assert r_conf3.status_code == 200, r_conf3.text
    assert r_conf3.json()["paper_version_id"] == pv_id

    db = SessionLocal()
    try:
        # 二班新导入成立：1 名学生 × 2 个已映射题目
        imp2 = (
            db.query(WsPaperClassImport)
            .filter(
                WsPaperClassImport.paper_version_id == pv_id,
                WsPaperClassImport.teaching_class_id == c2_id,
                WsPaperClassImport.status == "confirmed",
            )
            .one()
        )
        state2 = _class_state(imp2.id)
    finally:
        db.close()
    # 一班旧导入逐位不变（短会话读取，放在二班写入之后核验）
    assert _class_state(imp1_id) == base
    assert state2 == ("confirmed", 1, 2)


def test_alembic_0027_to_0028_upgrade_and_downgrade():
    """Verify old DB at 0027 (#43 head) upgrades cleanly to 0028 and can downgrade/re-upgrade."""
    from app.db.schema import ensure_app_schema

    ensure_app_schema()
    backend_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    cfg = Config(os.path.join(backend_dir, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(backend_dir, "alembic"))

    command.downgrade(cfg, "0027")
    command.upgrade(cfg, "0028")

    from sqlalchemy import inspect

    tables = set(inspect(engine).get_table_names())
    for expected in (
        "ws_paper_version",
        "ws_paper_source_column",
        "ws_paper_scoring_item",
        "ws_paper_item_group",
        "ws_paper_class_import",
        "ws_paper_student_response",
        "ws_paper_item_score",
        "ws_paper_revision_log",
    ):
        assert expected in tables

    # 恢复到 head：迁移测试结束时账本必须与最新迁移一致——共享测试库的
    # isolated_module_schema 只重建业务表（create_all 按 head 形态）而保留
    # alembic_version 账本；若本模块把账本留在非 head，后续模块调用
    # ensure_app_schema 会把 head 迁移重放到「已是 head 形态」的表上，
    # 报 duplicate column 并连锁失败（D3 引入 0027 后暴露）。
    command.upgrade(cfg, "head")
