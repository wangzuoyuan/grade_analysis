"""Dynamic XLS/XLSX item-score parser for per-paper storage (D2 / #18).

Supports:
- .xlsx (via openpyxl, with merged cells & leading-zero text preservation)
- .xls (via xlrd if installed, else built-in pure-Python BIFF8/OLE2, SpreadsheetML XML,
  or HTML-table .xls reader, with merged cells preserved)
- Dynamic multi-row merged headers (no hardcoded row indices, question numbers, or counts)
- Paired score/answer columns, score-only columns, section/paper totals, group subtotals,
  mixed groups, duplicate headers, skipped numbers, unnumbered items, optional items
- Multi-row numeric verification for subtotal columns so subtotals are never double-counted
- Never guesses max_points from observed maximum scores (always leaves max_points=None)
"""

from __future__ import annotations

import io
import math
import re
import struct
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any, Optional

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from app.core.errors import InvalidScopeParam

MAX_ITEM_FILE_BYTES = 20 * 1024 * 1024  # 20 MB
MAX_ROWS = 5000
MAX_COLS = 500

_ABSENT_TOKENS = {"缺考", "缺", "absent", "ab", "未考", "免考"}
_ID_HEADERS = ("学号", "考号", "准考证号", "考生号", "学籍号", "编号", "student_id", "sid")
_NAME_HEADERS = ("姓名", "学生姓名", "考生姓名", "name")
_CLASS_HEADERS = ("班级", "教学班", "行政班", "班别", "class")
_TOTAL_HEADERS = ("总分", "卷面总分", "全卷总分", "总成绩", "实得总分", "卷面合计")
_SECTION_HEADERS = (
    "客观题总分", "主观题总分", "客观题", "主观题", "选择题总分", "非选择题总分",
    "i卷", "ii卷", "第i卷", "第ii卷", "ⅰ卷", "ⅱ卷", "a卷总分", "b卷总分",
    "分卷合计", "分卷总分", "客观分", "主观分",
)
_SCORE_SUBHEADERS = ("得分", "分数", "分值", "实得分", "成绩", "score", "分")
_ANSWER_SUBHEADERS = ("作答", "答案", "选项", "填涂", "客观题作答", "answer", "ans")
_SUBTOTAL_HINTS = ("小计", "合计", "总分", "汇总", "subtotal", "total")


@dataclass
class SheetGrid:
    sheet_name: str
    file_format: str
    rows: list[list[Any]]
    # (min_row, min_col, max_row, max_col) 0-based inclusive
    merged_ranges: list[tuple[int, int, int, int]] = field(default_factory=list)


@dataclass
class ParsedColumn:
    col_index: int
    col_letter: str
    header_row_start: int  # 1-based
    header_row_end: int  # 1-based
    header_top: str
    header_bottom: str
    raw_header: str
    col_role: str  # student_id | student_name | class_name | total_score | section_total | group_subtotal | item_score | item_answer | ignored
    override_role: Optional[str] = None
    paired_col_index: Optional[int] = None
    group_key: Optional[str] = None
    group_label: Optional[str] = None
    is_optional: bool = False


@dataclass
class ParsedScoringItem:
    item_id: str
    col_key: str
    source_col_index: int
    answer_col_index: Optional[int]
    source_label: str
    question_no: Optional[str]
    sub_no: Optional[str]
    group_key: Optional[str]
    group_label: Optional[str]
    has_answer_col: bool
    is_optional: bool
    sort_order: int


@dataclass
class ParsedItemGroup:
    group_key: str
    group_label: str
    parent_header: str
    member_item_ids: list[str]
    source_col_index: Optional[int]
    is_mixed: bool


@dataclass
class ParsedStudentRow:
    row_index: int  # 1-based Excel row number
    student_id_text: Optional[str]
    student_name: Optional[str]
    class_name: Optional[str]
    is_absent: bool
    reported_total: Optional[float]
    computed_total: Optional[float]
    total_diff: Optional[float]
    has_rounding_diff: bool
    total_mismatch: bool
    group_mismatches: list[str]
    # item_id -> (score, score_status, raw_answer, raw_score_text)
    item_values: dict[str, tuple[Optional[float], str, Optional[str], Optional[str]]]


@dataclass
class ParsedItemSheet:
    sheet_name: str
    file_format: str
    header_row_start: int
    header_row_end: int
    columns: list[ParsedColumn]
    items: list[ParsedScoringItem]
    groups: list[ParsedItemGroup]
    students: list[ParsedStudentRow]
    warnings: list[str] = field(default_factory=list)


# ─────────────────────────────────────────────────────────────
# Pure-Python BIFF8 (.xls) / XML / HTML readers
# ─────────────────────────────────────────────────────────────

def _decode_rk(rk: int) -> float:
    is_div100 = bool(rk & 0x01)
    is_int = bool(rk & 0x02)
    if is_int:
        val = float(struct.unpack("<i", struct.pack("<I", rk & 0xFFFFFFFC))[0] >> 2)
    else:
        raw = struct.pack("<II", 0, rk & 0xFFFFFFFC)
        val = struct.unpack("<d", raw)[0]
    if is_div100:
        val /= 100.0
    return val


def _extract_ole2_workbook_stream(data: bytes) -> bytes:
    """Extract the 'Workbook' or 'Book' stream from an OLE2 Compound Document."""
    if len(data) < 512 or data[:8] != b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1":
        raise ValueError("Not an OLE2 file")
    sector_shift = struct.unpack_from("<H", data, 30)[0]
    sector_size = 1 << sector_shift
    mini_sector_shift = struct.unpack_from("<H", data, 32)[0]
    mini_sector_size = 1 << mini_sector_shift
    first_dir_sect = struct.unpack_from("<i", data, 48)[0]
    mini_cutoff = struct.unpack_from("<I", data, 56)[0]
    first_minifat_sect = struct.unpack_from("<i", data, 60)[0]
    difat = list(struct.unpack_from("<109i", data, 76))
    first_difat_sect = struct.unpack_from("<i", data, 68)[0]

    def _sect_offset(sid: int) -> int:
        return (sid + 1) * sector_size

    # Follow extra DIFAT sectors if any
    cur_difat = first_difat_sect
    seen_difat = set()
    while cur_difat >= 0 and cur_difat not in seen_difat:
        seen_difat.add(cur_difat)
        off = _sect_offset(cur_difat)
        if off + sector_size > len(data):
            break
        entries = struct.unpack_from(f"<{sector_size // 4}i", data, off)
        difat.extend(entries[:-1])
        cur_difat = entries[-1]

    fat: list[int] = []
    for fsid in difat:
        if fsid < 0:
            continue
        off = _sect_offset(fsid)
        if off + sector_size > len(data):
            continue
        fat.extend(struct.unpack_from(f"<{sector_size // 4}i", data, off))

    def _read_chain(start_sid: int) -> bytes:
        out = bytearray()
        sid = start_sid
        seen = set()
        while sid >= 0 and sid not in seen and sid < len(fat):
            seen.add(sid)
            off = _sect_offset(sid)
            if off >= len(data):
                break
            out.extend(data[off : off + sector_size])
            sid = fat[sid]
        return bytes(out)

    dir_bytes = _read_chain(first_dir_sect)
    root_start = -1
    target_entry = None
    for i in range(0, len(dir_bytes), 128):
        entry = dir_bytes[i : i + 128]
        if len(entry) < 128:
            break
        name_len = struct.unpack_from("<H", entry, 64)[0]
        if name_len < 2 or name_len > 64:
            continue
        name = entry[: name_len - 2].decode("utf-16-le", errors="ignore")
        etype = entry[66]
        start_s = struct.unpack_from("<i", entry, 116)[0]
        size = struct.unpack_from("<I", entry, 120)[0]
        if etype == 5:
            root_start = start_s
        if name.lower() in ("workbook", "book") and etype == 2:
            target_entry = (start_s, size)

    if target_entry is None:
        raise ValueError("Workbook stream not found in OLE2")
    start_s, size = target_entry
    if size < mini_cutoff and root_start >= 0 and first_minifat_sect >= 0:
        mini_stream = _read_chain(root_start)
        minifat_bytes = _read_chain(first_minifat_sect)
        minifat = struct.unpack(f"<{len(minifat_bytes) // 4}i", minifat_bytes)
        out = bytearray()
        sid = start_s
        seen = set()
        while sid >= 0 and sid not in seen and sid < len(minifat):
            seen.add(sid)
            off = sid * mini_sector_size
            out.extend(mini_stream[off : off + mini_sector_size])
            sid = minifat[sid]
        return bytes(out[:size])
    return _read_chain(start_s)[:size]


def _parse_biff8_stream(stream: bytes) -> SheetGrid:
    """Parse first worksheet from a BIFF8 Workbook stream."""
    pos = 0
    n = len(stream)
    sst: list[str] = []
    sheet_names: list[str] = []
    sheet_offsets: list[int] = []

    def _read_biff_records(start: int):
        p = start
        while p + 4 <= n:
            rec_id, rec_len = struct.unpack_from("<HH", stream, p)
            p += 4
            payload = stream[p : p + rec_len]
            p += rec_len
            yield rec_id, payload, p

    # Pass 1: parse workbook globals (SST, BOUNDSHEET)
    sst_chunks: list[bytes] = []
    in_sst = False
    for rec_id, payload, _ in _read_biff_records(0):
        if rec_id == 0x000A:  # EOF
            break
        if rec_id == 0x0085 and len(payload) >= 8:  # BOUNDSHEET
            bof_pos = struct.unpack_from("<I", payload, 0)[0]
            name_len = payload[6]
            flags = payload[7]
            if flags & 0x01:
                sname = payload[8 : 8 + name_len * 2].decode("utf-16-le", errors="ignore")
            else:
                sname = payload[8 : 8 + name_len].decode("latin-1", errors="ignore")
            sheet_names.append(sname)
            sheet_offsets.append(bof_pos)
            in_sst = False
        elif rec_id == 0x00FC:  # SST
            sst_chunks = [payload]
            in_sst = True
        elif rec_id == 0x003C and in_sst:  # CONTINUE
            sst_chunks.append(payload)
        else:
            in_sst = False

    if sst_chunks:
        # Parse SST across chunks (handles simple strings and basic CONTINUE)
        buf = b"".join(sst_chunks)
        if len(buf) >= 8:
            unique_count = struct.unpack_from("<I", buf, 4)[0]
            p = 8
            for _ in range(unique_count):
                if p + 3 > len(buf):
                    break
                cch = struct.unpack_from("<H", buf, p)[0]
                flags = buf[p + 2]
                p += 3
                is_utf16 = bool(flags & 0x01)
                has_ext = bool(flags & 0x04)
                has_rich = bool(flags & 0x08)
                rt_runs = 0
                ext_size = 0
                if has_rich and p + 2 <= len(buf):
                    rt_runs = struct.unpack_from("<H", buf, p)[0]
                    p += 2
                if has_ext and p + 4 <= len(buf):
                    ext_size = struct.unpack_from("<I", buf, p)[0]
                    p += 4
                byte_len = cch * 2 if is_utf16 else cch
                raw_s = buf[p : p + byte_len]
                p += byte_len
                if is_utf16:
                    sst.append(raw_s.decode("utf-16-le", errors="ignore"))
                else:
                    sst.append(raw_s.decode("latin-1", errors="ignore"))
                p += rt_runs * 4 + ext_size

    if not sheet_offsets:
        raise ValueError("No worksheet found in BIFF8 stream")

    sheet_name = sheet_names[0]
    cells: dict[tuple[int, int], Any] = {}
    merged: list[tuple[int, int, int, int]] = []
    max_r = -1
    max_c = -1

    for rec_id, payload, _ in _read_biff_records(sheet_offsets[0]):
        if rec_id == 0x000A:  # EOF
            break
        if rec_id == 0x00FD and len(payload) >= 10:  # LABELSST
            r, c, _, idx = struct.unpack_from("<HHHI", payload, 0)
            val = sst[idx] if 0 <= idx < len(sst) else ""
            cells[(r, c)] = val
            max_r, max_c = max(max_r, r), max(max_c, c)
        elif rec_id == 0x0204 and len(payload) >= 8:  # LABEL
            r, c, _, slen = struct.unpack_from("<HHHH", payload, 0)
            if len(payload) >= 9:
                flags = payload[8]
                if flags & 0x01:
                    val = payload[9 : 9 + slen * 2].decode("utf-16-le", errors="ignore")
                else:
                    val = payload[9 : 9 + slen].decode("latin-1", errors="ignore")
            else:
                val = ""
            cells[(r, c)] = val
            max_r, max_c = max(max_r, r), max(max_c, c)
        elif rec_id == 0x0203 and len(payload) >= 14:  # NUMBER
            r, c, _ = struct.unpack_from("<HHH", payload, 0)
            val = struct.unpack_from("<d", payload, 6)[0]
            cells[(r, c)] = val
            max_r, max_c = max(max_r, r), max(max_c, c)
        elif rec_id == 0x027E and len(payload) >= 10:  # RK
            r, c, _, rk = struct.unpack_from("<HHHI", payload, 0)
            cells[(r, c)] = _decode_rk(rk)
            max_r, max_c = max(max_r, r), max(max_c, c)
        elif rec_id == 0x00BD and len(payload) >= 6:  # MULRK
            r, first_c = struct.unpack_from("<HH", payload, 0)
            last_c = struct.unpack_from("<H", payload, len(payload) - 2)[0]
            for idx_c, c in enumerate(range(first_c, last_c + 1)):
                off = 4 + idx_c * 6
                if off + 6 <= len(payload) - 2:
                    _, rk = struct.unpack_from("<HI", payload, off)
                    cells[(r, c)] = _decode_rk(rk)
                    max_r, max_c = max(max_r, r), max(max_c, c)
        elif rec_id == 0x0006 and len(payload) >= 14:  # FORMULA (cached numeric result)
            r, c, _ = struct.unpack_from("<HHH", payload, 0)
            res_bytes = payload[6:14]
            if res_bytes[6:8] != b"\xFF\xFF":
                cells[(r, c)] = struct.unpack("<d", res_bytes)[0]
                max_r, max_c = max(max_r, r), max(max_c, c)
        elif rec_id == 0x00E5 and len(payload) >= 2:  # MERGEDCELLS
            cnt = struct.unpack_from("<H", payload, 0)[0]
            for i in range(cnt):
                off = 2 + i * 8
                if off + 8 <= len(payload):
                    r1, r2, c1, c2 = struct.unpack_from("<HHHH", payload, off)
                    merged.append((r1, c1, r2, c2))
                    max_r, max_c = max(max_r, r2), max(max_c, c2)

    if max_r < 0 or max_c < 0:
        raise ValueError("Empty BIFF8 worksheet")
    if max_r + 1 > MAX_ROWS or max_c + 1 > MAX_COLS:
        raise InvalidScopeParam("表格行列数超过系统上限")

    rows = [[cells.get((r, c)) for c in range(max_c + 1)] for r in range(max_r + 1)]
    for r1, c1, r2, c2 in merged:
        top_val = rows[r1][c1] if r1 <= max_r and c1 <= max_c else None
        for r in range(r1, min(r2, max_r) + 1):
            for c in range(c1, min(c2, max_c) + 1):
                if rows[r][c] is None:
                    rows[r][c] = top_val
    return SheetGrid(sheet_name=sheet_name, file_format="xls", rows=rows, merged_ranges=merged)


class _HtmlTableParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows: list[list[tuple[str, int, int]]] = []
        self._cur_row: Optional[list[tuple[str, int, int]]] = None
        self._in_cell = False
        self._buf: list[str] = []
        self._colspan = 1
        self._rowspan = 1

    def handle_starttag(self, tag, attrs):
        t = tag.lower()
        if t == "tr":
            self._cur_row = []
        elif t in ("td", "th") and self._cur_row is not None:
            self._in_cell = True
            self._buf = []
            d = dict(attrs)
            self._colspan = max(1, int(d.get("colspan") or 1))
            self._rowspan = max(1, int(d.get("rowspan") or 1))

    def handle_endtag(self, tag):
        t = tag.lower()
        if t in ("td", "th") and self._in_cell and self._cur_row is not None:
            self._cur_row.append(("".join(self._buf).strip(), self._rowspan, self._colspan))
            self._in_cell = False
        elif t == "tr" and self._cur_row is not None:
            if self._cur_row:
                self.rows.append(self._cur_row)
            self._cur_row = None

    def handle_data(self, data):
        if self._in_cell:
            self._buf.append(data)


def _decode_html_text(data: bytes) -> str:
    """Decode an HTML-table export honoring its declared charset, else strict-then-fallback.

    学校系统导出的 HTML .xls 常见 GB2312/GB18030 编码：先按 <meta charset>
    声明严格解码；无声明时按 utf-8 → gb18030 严格试解——宽松 ignore 会把
    中文表头/姓名静默毁掉而 ASCII 标签存活，导致编码回退永不触发（#39 复审）。
    """
    head = data[:2048].decode("ascii", errors="ignore")
    m = re.search(r"charset\s*=\s*[\"']?([\w-]+)", head, re.IGNORECASE)
    if m:
        try:
            return data.decode(m.group(1))
        except (LookupError, UnicodeDecodeError):
            pass
    for enc in ("utf-8", "gb18030"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    # 声明与常见编码都解不了时的最后兜底：保住结构（可能丢中文）
    return data.decode("utf-8", errors="ignore")


def _parse_html_xls(data: bytes) -> SheetGrid:
    text = _decode_html_text(data)
    if "<table" not in text.lower():
        raise ValueError("Not an HTML table")
    parser = _HtmlTableParser()
    parser.feed(text)
    if not parser.rows:
        raise ValueError("Empty HTML table")
    grid: dict[tuple[int, int], Any] = {}
    merged: list[tuple[int, int, int, int]] = []
    max_c = 0
    for r_idx, row in enumerate(parser.rows):
        c_idx = 0
        for val, rspan, cspan in row:
            while (r_idx, c_idx) in grid:
                c_idx += 1
            if rspan > 1 or cspan > 1:
                merged.append((r_idx, c_idx, r_idx + rspan - 1, c_idx + cspan - 1))
            for dr in range(rspan):
                for dc in range(cspan):
                    grid[(r_idx + dr, c_idx + dc)] = val if val != "" else None
            max_c = max(max_c, c_idx + cspan - 1)
            c_idx += cspan
    max_r = max((r for r, _ in grid), default=0)
    rows = [[grid.get((r, c)) for c in range(max_c + 1)] for r in range(max_r + 1)]
    return SheetGrid(sheet_name="Sheet1", file_format="xls", rows=rows, merged_ranges=merged)


def _parse_xml_xls(data: bytes) -> SheetGrid:
    root = ET.fromstring(data)
    ns = "{urn:schemas-microsoft-com:office:spreadsheet}"
    ws = root.find(f".//{ns}Worksheet")
    if ws is None:
        raise ValueError("Not SpreadsheetML")
    sheet_name = ws.attrib.get(f"{ns}Name", "Sheet1")
    table = ws.find(f"{ns}Table")
    if table is None:
        raise ValueError("No Table in SpreadsheetML")
    grid: dict[tuple[int, int], Any] = {}
    merged: list[tuple[int, int, int, int]] = []
    r_idx = 0
    max_c = 0
    for row_el in table.findall(f"{ns}Row"):
        idx_attr = row_el.attrib.get(f"{ns}Index")
        if idx_attr:
            r_idx = int(idx_attr) - 1
        c_idx = 0
        for cell_el in row_el.findall(f"{ns}Cell"):
            c_attr = cell_el.attrib.get(f"{ns}Index")
            if c_attr:
                c_idx = int(c_attr) - 1
            m_across = int(cell_el.attrib.get(f"{ns}MergeAcross") or 0)
            m_down = int(cell_el.attrib.get(f"{ns}MergeDown") or 0)
            data_el = cell_el.find(f"{ns}Data")
            val: Any = data_el.text if data_el is not None else None
            if m_across > 0 or m_down > 0:
                merged.append((r_idx, c_idx, r_idx + m_down, c_idx + m_across))
            for dr in range(m_down + 1):
                for dc in range(m_across + 1):
                    grid[(r_idx + dr, c_idx + dc)] = val
            max_c = max(max_c, c_idx + m_across)
            c_idx += m_across + 1
        r_idx += 1
    max_r = max((r for r, _ in grid), default=0)
    rows = [[grid.get((r, c)) for c in range(max_c + 1)] for r in range(max_r + 1)]
    return SheetGrid(sheet_name=sheet_name, file_format="xls", rows=rows, merged_ranges=merged)


def read_tabular_sheet(content: bytes, filename: str) -> SheetGrid:
    """Read first worksheet of .xlsx or .xls into a normalized SheetGrid."""
    if not content:
        raise InvalidScopeParam("上传文件为空，请选择包含小题分的 Excel 文件")
    if len(content) > MAX_ITEM_FILE_BYTES:
        raise InvalidScopeParam("上传文件超过 20MB 限制，请拆分或压缩后重试")
    lower = (filename or "").lower()
    if lower.endswith(".xlsx"):
        try:
            wb = load_workbook(io.BytesIO(content), data_only=True, read_only=False)
        except Exception as exc:
            raise InvalidScopeParam(f"无法解析 XLSX 文件，请确认文件未损坏：{exc}") from None
        try:
            if not wb.sheetnames:
                raise InvalidScopeParam("XLSX 文件不含工作表")
            ws = wb[wb.sheetnames[0]]
            if ws.max_row == 0 or ws.max_column == 0:
                raise InvalidScopeParam("工作表为空")
            if ws.max_row > MAX_ROWS or ws.max_column > MAX_COLS:
                raise InvalidScopeParam("表格行列数超过系统上限")
            rows: list[list[Any]] = []
            for r in range(1, ws.max_row + 1):
                row_vals = []
                for c in range(1, ws.max_column + 1):
                    cell = ws.cell(row=r, column=c)
                    val = cell.value
                    # Preserve leading zeros when Excel formatted integer with 0000...
                    if isinstance(val, (int, float)) and not isinstance(val, bool):
                        nf = str(cell.number_format or "")
                        if re.fullmatch(r"0{2,}", nf) and float(val).is_integer():
                            val = str(int(val)).zfill(len(nf))
                    row_vals.append(val)
                rows.append(row_vals)
            merged: list[tuple[int, int, int, int]] = []
            for rng in ws.merged_cells.ranges:
                r1, c1, r2, c2 = rng.min_row - 1, rng.min_col - 1, rng.max_row - 1, rng.max_col - 1
                merged.append((r1, c1, r2, c2))
                top_val = rows[r1][c1]
                for r in range(r1, r2 + 1):
                    for c in range(c1, c2 + 1):
                        if rows[r][c] is None:
                            rows[r][c] = top_val
            return SheetGrid(sheet_name=ws.title, file_format="xlsx", rows=rows, merged_ranges=merged)
        finally:
            wb.close()

    if lower.endswith(".xls"):
        # 1. Try xlrd if installed
        try:
            import xlrd  # type: ignore

            wb = xlrd.open_workbook(file_contents=content, formatting_info=True)
            sh = wb.sheet_by_index(0)
            if sh.nrows > MAX_ROWS or sh.ncols > MAX_COLS:
                raise InvalidScopeParam("表格行列数超过系统上限")
            rows = [[sh.cell_value(r, c) for c in range(sh.ncols)] for r in range(sh.nrows)]
            merged = [(r1, c1, r2 - 1, c2 - 1) for r1, r2, c1, c2 in sh.merged_cells]
            for r1, c1, r2, c2 in merged:
                top_val = rows[r1][c1]
                for r in range(r1, r2 + 1):
                    for c in range(c1, c2 + 1):
                        if rows[r][c] in (None, ""):
                            rows[r][c] = top_val
            return SheetGrid(sheet_name=sh.name, file_format="xls", rows=rows, merged_ranges=merged)
        except ImportError:
            pass
        except InvalidScopeParam:
            raise
        except Exception:
            pass

        # 2. Pure-Python BIFF8 OLE2
        if content[:8] == b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1":
            try:
                stream = _extract_ole2_workbook_stream(content)
                return _parse_biff8_stream(stream)
            except InvalidScopeParam:
                raise
            except Exception as exc:
                raise InvalidScopeParam(f"无法解析 XLS 文件，请确认文件未损坏：{exc}") from None

        # 3. SpreadsheetML XML or HTML-table .xls
        for reader in (_parse_xml_xls, _parse_html_xls):
            try:
                return reader(content)
            except Exception:
                continue
        raise InvalidScopeParam("无法解析该 XLS 文件，请确认文件未损坏且为有效的 Excel 表格")

    raise InvalidScopeParam("仅支持 .xlsx 或 .xls 格式的小题分表格")


# ─────────────────────────────────────────────────────────────
# Helper utilities
# ─────────────────────────────────────────────────────────────

def _cell_str(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, bool):
        return str(val)
    if isinstance(val, float):
        if math.isnan(val) or math.isinf(val):
            return ""
        if val.is_integer():
            return str(int(val))
        return str(val).strip()
    return str(val).strip()


def _student_id_str(val: Any) -> Optional[str]:
    if val is None:
        return None
    if isinstance(val, str):
        s = val.strip()
        return s if s else None
    if isinstance(val, int) and not isinstance(val, bool):
        return str(val)
    if isinstance(val, float):
        if math.isnan(val) or math.isinf(val):
            return None
        if val.is_integer():
            return str(int(val))
        return str(val).strip()
    s = str(val).strip()
    return s if s else None


def _parse_number(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        f = float(val)
        return f if math.isfinite(f) else None
    s = str(val).strip()
    if not s:
        return None
    try:
        f = float(s)
        return f if math.isfinite(f) else None
    except ValueError:
        return None


def _is_absent_token(val: Any) -> bool:
    if val is None:
        return False
    return str(val).strip().lower() in _ABSENT_TOKENS


def _norm_header(s: str) -> str:
    return re.sub(r"\s+", "", s or "").lower()


def _looks_like_data_row(row: list[Any], header_hint_cols: dict[str, int]) -> bool:
    """Heuristic: a data row has numeric scores and/or a non-header name/id."""
    non_empty = [v for v in row if _cell_str(v) != ""]
    if len(non_empty) < 2:
        return False
    # If any cell is a known subheader keyword like 得分/作答/姓名/学号, it's a header row
    lowered = {_norm_header(_cell_str(v)) for v in non_empty}
    if lowered & {"姓名", "学号", "考号", "得分", "作答", "答案", "选项"}:
        return False
    num_count = sum(1 for v in non_empty if _parse_number(v) is not None)
    if num_count >= 2:
        return True
    name_col = header_hint_cols.get("student_name")
    if name_col is not None and name_col < len(row) and _cell_str(row[name_col]):
        return True
    return False


def _detect_header_bounds(grid: SheetGrid) -> tuple[int, int]:
    """Return 0-based (header_start, header_end) inclusive."""
    nrows = len(grid.rows)
    ncols = max((len(r) for r in grid.rows), default=0)
    if nrows < 2 or ncols < 2:
        raise InvalidScopeParam("表格行数或列数不足，至少需要表头行和数据行")

    header_start = 0
    # Skip leading title/banner rows (e.g. a single non-empty cell or merged across > half of sheet)
    while header_start < min(5, nrows - 1):
        row = grid.rows[header_start]
        non_empty_vals = {_cell_str(v) for v in row if _cell_str(v) != ""}
        has_id_or_name = any(
            _norm_header(v) in _ID_HEADERS or _norm_header(v) in _NAME_HEADERS
            for v in non_empty_vals
        )
        if len(non_empty_vals) <= 1 and not has_id_or_name:
            header_start += 1
        else:
            break

    # Find header_end: scan up to 4 rows from header_start
    header_end = header_start
    hint_cols: dict[str, int] = {}
    for c, v in enumerate(grid.rows[header_start]):
        nh = _norm_header(_cell_str(v))
        if nh in _NAME_HEADERS:
            hint_cols["student_name"] = c
        elif nh in _ID_HEADERS:
            hint_cols["student_id"] = c

    for r in range(header_start + 1, min(header_start + 4, nrows)):
        if _looks_like_data_row(grid.rows[r], hint_cols):
            break
        header_end = r

    if header_end + 1 >= nrows:
        raise InvalidScopeParam("未检测到学生数据行，请检查表头与数据内容")
    return header_start, header_end


def _extract_question_parts(label: str) -> tuple[Optional[str], Optional[str]]:
    """Extract (question_no, sub_no) from a label like '16(1)', '8-2', '多选8-4', 'T12'."""
    s = (label or "").strip()
    m = re.search(r"(\d+)\s*[-_(（\.]\s*(\d+|[a-zA-Z])\s*[)）]?", s)
    if m:
        return m.group(1), m.group(2)
    m2 = re.search(r"(?:第|T|Q)?\s*(\d+)\s*(?:题)?$", s, re.IGNORECASE)
    if m2:
        return m2.group(1), None
    m3 = re.search(r"(\d+)", s)
    if m3:
        return m3.group(1), None
    return None, None


def _is_subtotal_verified(
    data_rows: list[list[Any]],
    sub_col: int,
    member_cols: list[int],
    tolerance: float = 0.05,
) -> bool:
    """Multi-row numeric verification: check if sub_col ≈ sum(member_cols)."""
    if not member_cols:
        return False
    checked = 0
    matched = 0
    for row in data_rows:
        sv = _parse_number(row[sub_col]) if sub_col < len(row) else None
        if sv is None:
            continue
        mvals = [_parse_number(row[c]) if c < len(row) else None for c in member_cols]
        if all(v is None for v in mvals):
            continue
        s = sum(v for v in mvals if v is not None)
        checked += 1
        if abs(sv - s) <= tolerance:
            matched += 1
    return checked >= 1 and (matched / checked) >= 0.8


def parse_item_score_sheet(
    content: bytes,
    filename: str,
    column_overrides: Optional[dict[int, dict[str, Any]]] = None,
) -> ParsedItemSheet:
    """Parse an XLS/XLSX item-score sheet dynamically into columns, items, groups, and student rows."""
    grid = read_tabular_sheet(content, filename)
    h_start, h_end = _detect_header_bounds(grid)
    ncols = max(len(r) for r in grid.rows)
    # Normalize row lengths
    for r in grid.rows:
        if len(r) < ncols:
            r.extend([None] * (ncols - len(r)))

    data_rows = [
        (r_idx + 1, grid.rows[r_idx])
        for r_idx in range(h_end + 1, len(grid.rows))
        if any(_cell_str(v) != "" for v in grid.rows[r_idx])
    ]
    if not data_rows:
        raise InvalidScopeParam("未检测到有效的学生数据行")

    # Build horizontal merge map on header_start row
    top_merges: list[tuple[int, int, str]] = []
    for r1, c1, r2, c2 in grid.merged_ranges:
        if r1 <= h_start <= r2 and c2 > c1:
            top_merges.append((c1, c2, _cell_str(grid.rows[r1][c1])))

    columns: list[ParsedColumn] = []
    for c in range(ncols):
        top_txt = _cell_str(grid.rows[h_start][c])
        bot_txt = _cell_str(grid.rows[h_end][c]) if h_end > h_start else ""
        if h_end > h_start:
            parts = []
            for r in range(h_start, h_end + 1):
                t = _cell_str(grid.rows[r][c])
                if t and (not parts or parts[-1] != t):
                    parts.append(t)
            raw_h = " / ".join(parts) if parts else f"列{get_column_letter(c + 1)}"
        else:
            raw_h = top_txt or f"列{get_column_letter(c + 1)}"

        columns.append(
            ParsedColumn(
                col_index=c,
                col_letter=get_column_letter(c + 1),
                header_row_start=h_start + 1,
                header_row_end=h_end + 1,
                header_top=top_txt,
                header_bottom=bot_txt,
                raw_header=raw_h,
                col_role="item_score",
            )
        )

    # 1. Classify identity & total columns
    for col in columns:
        nh_all = _norm_header(col.raw_header)
        nh_top = _norm_header(col.header_top)
        nh_bot = _norm_header(col.header_bottom)
        if not col.header_top and not col.header_bottom:
            col.col_role = "ignored"
        elif nh_top in _ID_HEADERS or nh_bot in _ID_HEADERS or nh_all in _ID_HEADERS:
            col.col_role = "student_id"
        elif nh_top in _NAME_HEADERS or nh_bot in _NAME_HEADERS or nh_all in _NAME_HEADERS:
            col.col_role = "student_name"
        elif nh_top in _CLASS_HEADERS or nh_bot in _CLASS_HEADERS or nh_all in _CLASS_HEADERS:
            col.col_role = "class_name"
        elif nh_top in _TOTAL_HEADERS or nh_bot in _TOTAL_HEADERS or nh_all in _TOTAL_HEADERS:
            col.col_role = "total_score"
        elif any(k in nh_all for k in _SECTION_HEADERS):
            col.col_role = "section_total"

    # 2. Detect score/answer pairs (2-row merged or adjacent 1-row)
    paired_indices: set[int] = set()
    if h_end > h_start:
        for c1, c2, label in top_merges:
            if c2 - c1 == 1:
                b1 = _norm_header(columns[c1].header_bottom)
                b2 = _norm_header(columns[c2].header_bottom)
                if b1 in _SCORE_SUBHEADERS and b2 in _ANSWER_SUBHEADERS:
                    columns[c1].col_role = "item_score"
                    columns[c1].paired_col_index = c2
                    columns[c2].col_role = "item_answer"
                    columns[c2].paired_col_index = c1
                    paired_indices.update({c1, c2})
                elif b2 in _SCORE_SUBHEADERS and b1 in _ANSWER_SUBHEADERS:
                    columns[c2].col_role = "item_score"
                    columns[c2].paired_col_index = c1
                    columns[c1].col_role = "item_answer"
                    columns[c1].paired_col_index = c2
                    paired_indices.update({c1, c2})

    # Also check adjacent 1-row or unmerged 2-row score/answer pairs
    for c in range(ncols - 1):
        if c in paired_indices or (c + 1) in paired_indices:
            continue
        c_cur, c_nxt = columns[c], columns[c + 1]
        if c_cur.col_role != "item_score" or c_nxt.col_role != "item_score":
            continue
        b1, b2 = _norm_header(c_cur.header_bottom), _norm_header(c_nxt.header_bottom)
        if h_end > h_start and c_cur.header_top == c_nxt.header_top and c_cur.header_top:
            if b1 in _SCORE_SUBHEADERS and b2 in _ANSWER_SUBHEADERS:
                c_cur.paired_col_index = c + 1
                c_nxt.col_role = "item_answer"
                c_nxt.paired_col_index = c
                paired_indices.update({c, c + 1})
                continue
        # 1-row pattern: "1得分" + "1作答"
        m1 = re.match(r"^(.+?)(?:得分|分数)$", c_cur.raw_header.strip())
        m2 = re.match(r"^(.+?)(?:作答|答案|选项)$", c_nxt.raw_header.strip())
        if m1 and m2 and m1.group(1).strip() == m2.group(1).strip():
            c_cur.paired_col_index = c + 1
            c_nxt.col_role = "item_answer"
            c_nxt.paired_col_index = c
            paired_indices.update({c, c + 1})

    # 3. Detect groups & subtotals from multi-column top merges (>= 3 cols or >= 2 score cols)
    raw_data_only = [r for _, r in data_rows]
    group_defs: list[tuple[str, str, str, list[int], Optional[int], bool]] = []
    # (group_key, group_label, parent_header, member_col_indices, subtotal_col_index, is_mixed)
    for g_idx, (c1, c2, top_label) in enumerate(top_merges):
        if c2 - c1 < 1 or not top_label:
            continue
        span_score_cols = [
            c for c in range(c1, c2 + 1)
            if columns[c].col_role == "item_score"
        ]
        if len(span_score_cols) < 2:
            continue
        # Check if one column in the span is a subtotal of the other score columns
        subtotal_col: Optional[int] = None
        member_cols = list(span_score_cols)
        # 只把有表头证据的列当小计候选：bottom header 含小计提示或等于组标签。
        # 数值验证仅作为这些候选的复核——两个真实子题分值可能恰好相等
        # （如 8(1)=8(2)、全班同分），无表头证据就按数值猜小计会把子题整列
        # 静默吞掉；歧义列一律保留为计分项（#39 复审）。
        candidates = [
            c
            for c in sorted(span_score_cols)
            if (
                any(h in _norm_header(columns[c].header_bottom) for h in _SUBTOTAL_HINTS)
                or _norm_header(columns[c].header_bottom) == _norm_header(top_label)
            )
        ]
        for cand in candidates:
            others = [c for c in span_score_cols if c != cand]
            if _is_subtotal_verified(raw_data_only, cand, others):
                subtotal_col = cand
                member_cols = others
                break

        g_key = f"grp_{g_idx + 1}_{re.sub(r'[^0-9A-Za-z一-龥]+', '_', top_label).strip('_') or c1}"
        is_mixed = bool(re.search(r"[、,，/]", top_label))
        if subtotal_col is not None:
            columns[subtotal_col].col_role = "group_subtotal"
            columns[subtotal_col].group_key = g_key
            columns[subtotal_col].group_label = top_label
        for mc in member_cols:
            columns[mc].group_key = g_key
            columns[mc].group_label = top_label
        group_defs.append((g_key, top_label, top_label, member_cols, subtotal_col, is_mixed))

    # 4. Also check standalone subtotal columns right before/after a group (e.g. header "8" / "9、16、17")
    for col in columns:
        if col.col_role != "item_score" or col.group_key is not None:
            continue
        nh = _norm_header(col.raw_header)
        if any(h in nh for h in ("小计", "汇总")):
            # Check if it equals any group's members
            for g_key, g_label, p_hdr, m_cols, sub_c, is_m in group_defs:
                if sub_c is None and _is_subtotal_verified(raw_data_only, col.col_index, m_cols):
                    col.col_role = "group_subtotal"
                    col.group_key = g_key
                    col.group_label = g_label
                    break

    # 5. Apply manual column_overrides if provided
    if column_overrides:
        for col_idx, ov in column_overrides.items():
            idx = int(col_idx)
            if 0 <= idx < len(columns):
                if ov.get("col_role"):
                    columns[idx].override_role = ov["col_role"]
                    columns[idx].col_role = ov["col_role"]
                if "group_key" in ov:
                    columns[idx].group_key = ov["group_key"]
                if "is_optional" in ov:
                    columns[idx].is_optional = bool(ov["is_optional"])

    # Mark optional items from header text (e.g. "选做", "选考")
    for col in columns:
        if col.col_role == "item_score" and re.search(r"选做|选考|二选一|三选一", col.raw_header):
            col.is_optional = True

    # 6. Build ParsedScoringItem list (leaf item_score columns only!)
    items: list[ParsedScoringItem] = []
    col_to_item_id: dict[int, str] = {}
    for seq, col in enumerate([c for c in columns if c.col_role == "item_score"], start=1):
        item_id = f"item_{seq:03d}"
        col_key = f"c{col.col_index}_{col.col_letter}"
        # Prefer descriptive label
        if col.paired_col_index is not None and col.header_top:
            src_label = col.header_top
        elif col.header_bottom and col.header_top and col.header_bottom != col.header_top:
            if _norm_header(col.header_bottom) in _SCORE_SUBHEADERS:
                src_label = col.header_top
            else:
                src_label = f"{col.header_top}-{col.header_bottom}"
        else:
            src_label = col.raw_header
        q_no, sub_no = _extract_question_parts(src_label)
        items.append(
            ParsedScoringItem(
                item_id=item_id,
                col_key=col_key,
                source_col_index=col.col_index,
                answer_col_index=col.paired_col_index,
                source_label=src_label,
                question_no=q_no,
                sub_no=sub_no,
                group_key=col.group_key,
                group_label=col.group_label,
                has_answer_col=col.paired_col_index is not None,
                is_optional=col.is_optional,
                sort_order=seq,
            )
        )
        col_to_item_id[col.col_index] = item_id

    # 7. Build ParsedItemGroup list
    groups: list[ParsedItemGroup] = []
    group_by_key: dict[str, ParsedItemGroup] = {}
    for g_key, g_label, p_hdr, m_cols, sub_c, is_m in group_defs:
        member_ids = [col_to_item_id[c] for c in m_cols if c in col_to_item_id]
        if member_ids:
            grp = ParsedItemGroup(
                group_key=g_key,
                group_label=g_label,
                parent_header=p_hdr,
                member_item_ids=member_ids,
                source_col_index=sub_c,
                is_mixed=is_m,
            )
            groups.append(grp)
            group_by_key[g_key] = grp

    # 8. Parse student rows and reconcile totals
    id_col = next((c.col_index for c in columns if c.col_role == "student_id"), None)
    name_col = next((c.col_index for c in columns if c.col_role == "student_name"), None)
    cls_col = next((c.col_index for c in columns if c.col_role == "class_name"), None)
    total_col = next((c.col_index for c in columns if c.col_role == "total_score"), None)

    warnings: list[str] = []
    if id_col is None and name_col is None:
        warnings.append("未自动识别到学号或姓名列，请人工指定列角色")

    students: list[ParsedStudentRow] = []
    for excel_row_no, row in data_rows:
        sid = _student_id_str(row[id_col]) if id_col is not None else None
        sname = _cell_str(row[name_col]) if name_col is not None else None
        cname = _cell_str(row[cls_col]) if cls_col is not None else None
        if not sid and not sname:
            continue

        raw_total = row[total_col] if total_col is not None else None
        reported_total = _parse_number(raw_total)
        explicit_absent = _is_absent_token(raw_total)

        # Check if all item score cells are blank or absent
        raw_item_cells = [row[it.source_col_index] for it in items]
        all_items_blank_or_absent = all(
            _cell_str(v) == "" or _is_absent_token(v) for v in raw_item_cells
        )
        is_absent = explicit_absent or (reported_total is None and all_items_blank_or_absent)

        item_values: dict[str, tuple[Optional[float], str, Optional[str], Optional[str]]] = {}
        computed_sum = 0.0
        has_any_numeric = False

        for it in items:
            raw_s = row[it.source_col_index]
            raw_s_txt = _cell_str(raw_s) or None
            raw_a_txt = (
                _cell_str(row[it.answer_col_index]) or None
                if it.answer_col_index is not None
                else None
            )
            if is_absent or _is_absent_token(raw_s):
                item_values[it.item_id] = (None, "absent", raw_a_txt, raw_s_txt)
            elif raw_s_txt is None:
                status = "optional_unselected" if it.is_optional else "blank"
                item_values[it.item_id] = (None, status, raw_a_txt, None)
            else:
                num = _parse_number(raw_s)
                if num is None:
                    item_values[it.item_id] = (None, "invalid", raw_a_txt, raw_s_txt)
                else:
                    has_any_numeric = True
                    computed_sum += num
                    status = "zero" if num == 0.0 else "scored"
                    item_values[it.item_id] = (num, status, raw_a_txt, raw_s_txt)

        computed_total = round(computed_sum, 4) if has_any_numeric else None
        total_diff: Optional[float] = None
        has_rounding_diff = False
        total_mismatch = False
        if not is_absent and reported_total is not None and computed_total is not None:
            total_diff = round(computed_total - reported_total, 4)
            abs_diff = abs(total_diff)
            if 0.01 < abs_diff <= 0.5:
                has_rounding_diff = True
            elif abs_diff > 0.5:
                total_mismatch = True

        group_mismatches: list[str] = []
        if not is_absent:
            for grp in groups:
                if grp.source_col_index is not None:
                    g_rep = _parse_number(row[grp.source_col_index])
                    if g_rep is not None:
                        g_comp = sum(
                            item_values[mid][0]
                            for mid in grp.member_item_ids
                            if item_values.get(mid) and item_values[mid][0] is not None
                        )
                        if abs(g_comp - g_rep) > 0.5:
                            group_mismatches.append(
                                f"题组「{grp.group_label}」子项之和 {g_comp:g} 与汇总列 {g_rep:g} 不一致"
                            )

        students.append(
            ParsedStudentRow(
                row_index=excel_row_no,
                student_id_text=sid,
                student_name=sname or None,
                class_name=cname or None,
                is_absent=is_absent,
                reported_total=reported_total,
                computed_total=computed_total,
                total_diff=total_diff,
                has_rounding_diff=has_rounding_diff,
                total_mismatch=total_mismatch,
                group_mismatches=group_mismatches,
                item_values=item_values,
            )
        )

    return ParsedItemSheet(
        sheet_name=grid.sheet_name,
        file_format=grid.file_format,
        header_row_start=h_start + 1,
        header_row_end=h_end + 1,
        columns=columns,
        items=items,
        groups=groups,
        students=students,
        warnings=warnings,
    )
