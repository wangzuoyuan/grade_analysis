"""系统内试卷解析（D5 / #21）的空白材料校验、本地转图与临时会话存储。

安全与资源边界：
- 所有临时上传原件、渲染后 PNG 与 session.json 均落在
  ``<EXAM_TRACKER_DIR>/paper_parse_tmp/<session_id>/`` 下，不修改数据库结构，
  不写入任何正式计分项或确认状态。
- ``session_id`` 与 ``page_id`` 严格正则校验并做 ``Path.resolve().is_relative_to``
  目录越界防护。
- 先检查魔数与资源上限（文件大小、会话总量、页数、像素数），再解码 PDF 或图片；
  PDF 本地经 ``pypdfium2`` 转 PNG，图片经 ``Pillow`` 做 EXIF 方向归一化、像素限制、
  RGB 转换与长边缩放，避免把恶意超大文件或加密 PDF 送入模型或耗尽内存。
- 教师可重排页序、开关 ``included``、覆写 ``material_role``，以及逐页手改内容块
  （题干 / 图表 / 答题区 / 卷内答案 / 逐题解析 / 评分细则 / 卷头说明 / 忽略）。
- 显式清理会终止在途任务并物理删除会话目录；新建会话时顺带清理超过 TTL 的
  过期临时会话（best-effort）。
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import secrets
import shutil
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps, UnidentifiedImageError

from app.core.errors import InvalidScopeParam, ResourceOutOfScope

# ── 资源与安全上限（测试可经 monkeypatch 覆写） ────────────────────────
MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_SESSION_BYTES = 50 * 1024 * 1024
MAX_FILES_PER_SESSION = 30
MAX_PAGES_PER_FILE = 25
MAX_TOTAL_PAGES = 30
MAX_IMAGE_PIXELS = 25_000_000
MAX_RENDER_EDGE = 2048
PDF_RENDER_SCALE = 2.0
SESSION_TTL_SECONDS = 24 * 3600

# ── 枚举与标签 ────────────────────────────────────────────────────────
ALLOWED_ROLES = ("paper", "answer", "rubric")
ROLE_LABELS = {
    "paper": "空白试卷",
    "answer": "独立参考答案",
    "rubric": "独立评分细则",
}

BLOCK_TYPES = (
    "stem",
    "diagram",
    "answer_area",
    "embedded_answer",
    "solution",
    "rubric",
    "header_notes",
    "ignore",
)
BLOCK_TYPE_LABELS = {
    "stem": "题干",
    "diagram": "图表/示意图",
    "answer_area": "空白答题区",
    "embedded_answer": "卷内答案",
    "solution": "逐题解析",
    "rubric": "评分细则",
    "header_notes": "卷头/说明",
    "ignore": "忽略区域",
}

REGION_KEYS = ("full", "top", "bottom", "left", "right", "custom")
REGION_LABELS = {
    "full": "整页",
    "top": "上半部",
    "bottom": "下半部",
    "left": "左半部",
    "right": "右半部",
    "custom": "自定义区域",
}

_SESSION_ID_RE = re.compile(r"^[a-f0-9]{24}$")
_PAGE_ID_RE = re.compile(r"^f[1-9]\d*_p[1-9]\d*$")

_LOCKS_GUARD = threading.Lock()
_SESSION_LOCKS: dict[str, threading.Lock] = {}


def get_session_lock(session_id: str) -> threading.Lock:
    with _LOCKS_GUARD:
        lock = _SESSION_LOCKS.get(session_id)
        if lock is None:
            lock = threading.Lock()
            _SESSION_LOCKS[session_id] = lock
        return lock


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _tmp_root() -> Path:
    """动态解析临时目录：优先读取运行时 EXAM_TRACKER_DIR，回落 app.paths.DATA_DIR。"""
    from app.paths import DATA_DIR

    base = os.environ.get("EXAM_TRACKER_DIR") or DATA_DIR
    root = (Path(base) / "paper_parse_tmp").resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def validate_session_id(session_id: str) -> str:
    sid = (session_id or "").strip()
    if not _SESSION_ID_RE.match(sid):
        raise ResourceOutOfScope("解析会话不存在或标识无效")
    return sid


def validate_page_id(page_id: str) -> str:
    pid = (page_id or "").strip()
    if not _PAGE_ID_RE.match(pid):
        raise ResourceOutOfScope("页面不存在或标识无效")
    return pid


def _session_dir(session_id: str, *, must_exist: bool = True) -> Path:
    sid = validate_session_id(session_id)
    root = _tmp_root()
    target = (root / sid).resolve()
    if not target.is_relative_to(root):
        raise ResourceOutOfScope("解析会话路径非法")
    if must_exist and not (target / "session.json").is_file():
        raise ResourceOutOfScope("解析会话不存在或已清理")
    return target


def session_page_image_path(session_id: str, page_id: str) -> Path:
    pid = validate_page_id(page_id)
    sdir = _session_dir(session_id, must_exist=True)
    pages_dir = (sdir / "pages").resolve()
    target = (pages_dir / f"{pid}.png").resolve()
    if not target.is_relative_to(pages_dir) or not target.is_file():
        raise ResourceOutOfScope("页面预览图不存在或已清理")
    return target


def _write_json_atomic(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(f".{secrets.token_hex(4)}.tmp")
    payload = json.dumps(data, ensure_ascii=False, indent=2)
    tmp_path.write_text(payload, encoding="utf-8")
    os.replace(tmp_path, path)


def _sweep_expired_sessions() -> None:
    """best-effort 清理超过 TTL 的遗留临时会话目录。"""
    root = _tmp_root()
    cutoff = time.time() - SESSION_TTL_SECONDS
    try:
        entries = list(root.iterdir())
    except OSError:
        return
    for entry in entries:
        if not entry.is_dir() or not _SESSION_ID_RE.match(entry.name):
            continue
        meta = entry / "session.json"
        try:
            mtime = meta.stat().st_mtime if meta.exists() else entry.stat().st_mtime
            if mtime < cutoff:
                shutil.rmtree(entry, ignore_errors=True)
        except OSError:
            continue


def _default_block(material_role: str) -> dict[str, str]:
    if material_role == "answer":
        return {
            "block_type": "embedded_answer",
            "region": "full",
            "region_label": "独立参考答案",
            "note": "",
        }
    if material_role == "rubric":
        return {
            "block_type": "rubric",
            "region": "full",
            "region_label": "独立评分细则",
            "note": "",
        }
    return {
        "block_type": "stem",
        "region": "full",
        "region_label": "",
        "note": "",
    }


def _sanitize_filename(raw_name: str | None) -> str:
    name = (raw_name or "material").replace("\\", "/").split("/")[-1].strip()
    if not name:
        name = "material"
    return name[:120]


def _detect_magic(raw: bytes) -> str:
    """按魔数识别文件格式，拒绝伪装扩展名。"""
    if raw.startswith(b"%PDF-"):
        return "pdf"
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "webp"
    raise InvalidScopeParam(
        "不支持的文件类型：仅接受 PDF、PNG、JPEG 或 WebP（已按文件头魔数校验）"
    )


def _normalize_image_to_png(img: Image.Image) -> tuple[bytes, int, int]:
    """RGB 归一化 + 长边缩放，编码为 PNG 并返回字节与尺寸。"""
    rgb = img.convert("RGB")
    w, h = rgb.size
    if w <= 0 or h <= 0:
        raise InvalidScopeParam("图片尺寸无效")
    longest = max(w, h)
    if longest > MAX_RENDER_EDGE:
        scale = MAX_RENDER_EDGE / float(longest)
        new_w = max(1, int(round(w * scale)))
        new_h = max(1, int(round(h * scale)))
        rgb = rgb.resize((new_w, new_h), Image.Resampling.LANCZOS)
        w, h = rgb.size
    buf = io.BytesIO()
    rgb.save(buf, format="PNG", optimize=False)
    return buf.getvalue(), w, h


def _decode_image_bytes(raw: bytes) -> tuple[bytes, int, int]:
    old_limit = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
    try:
        try:
            with Image.open(io.BytesIO(raw)) as probe:
                w, h = probe.size
                if w <= 0 or h <= 0:
                    raise InvalidScopeParam("图片尺寸无效")
                if w * h > MAX_IMAGE_PIXELS:
                    raise InvalidScopeParam(
                        f"图片像素数 {w * h:,} 超过安全上限 {MAX_IMAGE_PIXELS:,}，请压缩后重试"
                    )
                probe.load()
                transposed = ImageOps.exif_transpose(probe)
                return _normalize_image_to_png(transposed)
        except Image.DecompressionBombError as exc:
            raise InvalidScopeParam("图片像素规模超过安全限制（疑似炸弹图），已拒绝") from exc
        except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as exc:
            raise InvalidScopeParam(f"图片文件无法解码或已损坏：{exc}") from exc
    finally:
        Image.MAX_IMAGE_PIXELS = old_limit


def _render_pdf_bytes(
    raw: bytes, *, existing_page_count: int
) -> list[tuple[bytes, int, int]]:
    """使用 pypdfium2 在本地逐页将 PDF 渲染为 PNG。"""
    import pypdfium2 as pdfium

    try:
        pdf = pdfium.PdfDocument(raw)
    except Exception as exc:
        msg = str(exc)
        if "password" in msg.lower() or "encrypt" in msg.lower():
            raise InvalidScopeParam("暂不支持加密 PDF，请先在本地解除密码保护") from exc
        raise InvalidScopeParam(f"PDF 文件无法打开或已损坏：{msg}") from exc

    try:
        page_count = len(pdf)
        if page_count <= 0:
            raise InvalidScopeParam("PDF 不包含任何页面")
        if page_count > MAX_PAGES_PER_FILE:
            raise InvalidScopeParam(
                f"单个 PDF 共 {page_count} 页，超过单文件上限 {MAX_PAGES_PER_FILE} 页，请拆分后上传"
            )
        if existing_page_count + page_count > MAX_TOTAL_PAGES:
            raise InvalidScopeParam(
                f"本次添加后总页数将达 {existing_page_count + page_count} 页，"
                f"超过会话上限 {MAX_TOTAL_PAGES} 页，请精简无关页面或移除部分材料"
            )
        rendered: list[tuple[bytes, int, int]] = []
        for idx in range(page_count):
            page = pdf[idx]
            try:
                pw, ph = page.get_size()
                if pw <= 0 or ph <= 0:
                    raise InvalidScopeParam(f"PDF 第 {idx + 1} 页尺寸无效（{pw}×{ph}）")
                longest = float(max(pw, ph))
                scale = PDF_RENDER_SCALE
                if longest * scale > MAX_RENDER_EDGE:
                    scale = MAX_RENDER_EDGE / longest
                est_w = int(round(pw * scale))
                est_h = int(round(ph * scale))
                if est_w < 1 or est_h < 1:
                    raise InvalidScopeParam(
                        f"PDF 第 {idx + 1} 页长宽比或页面尺寸异常（{int(pw)}×{int(ph)} pt），"
                        "缩放至安全边长后无法保持有效图像尺寸，已拒绝渲染"
                    )
                if est_w > MAX_RENDER_EDGE + 1 or est_h > MAX_RENDER_EDGE + 1 or est_w * est_h > MAX_IMAGE_PIXELS:
                    raise InvalidScopeParam(
                        f"PDF 第 {idx + 1} 页渲染尺寸（{est_w}×{est_h}）超过安全上限，已拒绝渲染"
                    )
                bitmap = page.render(scale=scale)
                try:
                    pil_img = bitmap.to_pil()
                    try:
                        rendered.append(_normalize_image_to_png(pil_img))
                    finally:
                        pil_img.close()
                finally:
                    if hasattr(bitmap, "close"):
                        bitmap.close()
            finally:
                if hasattr(page, "close"):
                    page.close()
        return rendered
    except InvalidScopeParam:
        raise
    except Exception as exc:
        raise InvalidScopeParam(f"PDF 页面本地转图失败：{exc}") from exc
    finally:
        if hasattr(pdf, "close"):
            pdf.close()


# ── 会话 CRUD 与持久化 ─────────────────────────────────────────────────

def create_session(
    *,
    academic_year_id: int,
    subject: str,
    paper_version_id: int | None,
    exam_name: str,
    paper_label: str,
    notes: str | None,
    task: dict[str, Any],
    catalog: list[dict[str, Any]] | None,
    deid_warnings: list[dict[str, str]],
) -> dict[str, Any]:
    _sweep_expired_sessions()
    session_id = secrets.token_hex(12)
    sdir = _session_dir(session_id, must_exist=False)
    (sdir / "pages").mkdir(parents=True, exist_ok=True)
    now = _now_iso()
    data: dict[str, Any] = {
        "session_id": session_id,
        "academic_year_id": academic_year_id,
        "subject": subject,
        "paper_version_id": paper_version_id,
        "exam_name": exam_name,
        "paper_label": paper_label,
        "notes": notes,
        "task": task,
        "catalog": catalog or [],
        "deid_warnings": deid_warnings,
        "next_file_index": 1,
        "files": [],
        "pages": [],
        "total_bytes": 0,
        "run": {
            "status": "idle",  # idle | running | succeeded | failed | cancelled
            "run_id": None,
            "started_at": None,
            "finished_at": None,
            "execution_mode": None,  # live_provider | simulated
            "target_model": None,
            "error_code": None,
            "error_message": None,
            "retryable": False,
            "issues": [],
            "summary": "",
        },
        "last_valid_result": None,
        "created_at": now,
        "updated_at": now,
    }
    _write_json_atomic(sdir / "session.json", data)
    return data


def load_session(session_id: str) -> dict[str, Any]:
    sdir = _session_dir(session_id, must_exist=True)
    try:
        return json.loads((sdir / "session.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ResourceOutOfScope("解析会话元数据已损坏或不存在") from exc


def save_session(session_id: str, data: dict[str, Any]) -> dict[str, Any]:
    sdir = _session_dir(session_id, must_exist=False)
    data["updated_at"] = _now_iso()
    _write_json_atomic(sdir / "session.json", data)
    return data


def update_session_deid_warnings(
    session_id: str,
    compute_fn,
) -> dict[str, Any]:
    """在会话锁内重新加载最新状态并只更新 deid_warnings，绝不覆盖并发中的 run/last_valid_result。"""
    lock = get_session_lock(session_id)
    with lock:
        data = load_session(session_id)
        data["deid_warnings"] = compute_fn(data)
        return save_session(session_id, data)


def add_material_files(
    session_id: str,
    *,
    file_items: list[tuple[str, bytes]],
    material_role: str,
) -> dict[str, Any]:
    if material_role not in ALLOWED_ROLES:
        raise InvalidScopeParam(
            f"material_role 仅支持 {'/'.join(ALLOWED_ROLES)}",
            details={"param": "material_role", "value": material_role},
        )
    if not file_items:
        raise InvalidScopeParam("请至少选择一个 PDF 或图片文件")

    lock = get_session_lock(session_id)
    with lock:
        data = load_session(session_id)
        if data["run"]["status"] == "running":
            raise InvalidScopeParam("当前正在解析中，请先取消后再修改材料")

        if len(data["files"]) + len(file_items) > MAX_FILES_PER_SESSION:
            raise InvalidScopeParam(
                f"会话材料文件总数超过上限 {MAX_FILES_PER_SESSION} 个"
            )

        incoming_bytes = sum(len(raw) for _, raw in file_items)
        for fname, raw in file_items:
            if not raw:
                raise InvalidScopeParam(f"文件「{_sanitize_filename(fname)}」为空")
            if len(raw) > MAX_FILE_BYTES:
                raise InvalidScopeParam(
                    f"文件「{_sanitize_filename(fname)}」超过单文件大小上限 "
                    f"{MAX_FILE_BYTES // (1024 * 1024)} MB"
                )
        if data["total_bytes"] + incoming_bytes > MAX_SESSION_BYTES:
            raise InvalidScopeParam(
                f"本会话累计材料大小超过上限 {MAX_SESSION_BYTES // (1024 * 1024)} MB"
            )

        sdir = _session_dir(session_id, must_exist=True)
        pages_dir = sdir / "pages"
        pages_dir.mkdir(parents=True, exist_ok=True)

        # 先全部校验/渲染到内存列表，任一失败则零写入会话目录
        staged_files: list[dict[str, Any]] = []
        staged_pages: list[dict[str, Any]] = []
        staged_blobs: list[tuple[str, bytes]] = []
        next_fi = int(data.get("next_file_index", 1))
        running_page_count = len(data["pages"])

        for fname, raw in file_items:
            clean_name = _sanitize_filename(fname)
            kind = _detect_magic(raw)
            if kind == "pdf":
                rendered = _render_pdf_bytes(raw, existing_page_count=running_page_count)
            else:
                if running_page_count + 1 > MAX_TOTAL_PAGES:
                    raise InvalidScopeParam(
                        f"本次添加后总页数将超过会话上限 {MAX_TOTAL_PAGES} 页"
                    )
                rendered = [_decode_image_bytes(raw)]

            fi = next_fi
            next_fi += 1
            file_pages: list[str] = []
            for p_idx, (png_bytes, width, height) in enumerate(rendered, start=1):
                page_id = f"f{fi}_p{p_idx}"
                sha = hashlib.sha256(png_bytes).hexdigest()
                staged_blobs.append((page_id, png_bytes))
                file_pages.append(page_id)
                staged_pages.append(
                    {
                        "page_id": page_id,
                        "file_index": fi,
                        "file_name": clean_name,
                        "page_no": p_idx,
                        "order": running_page_count + 1,
                        "width": width,
                        "height": height,
                        "sha256": sha,
                        "byte_size": len(png_bytes),
                        "material_role": material_role,
                        "included": True,
                        "blocks": [_default_block(material_role)],
                    }
                )
                running_page_count += 1

            staged_files.append(
                {
                    "file_index": fi,
                    "file_name": clean_name,
                    "material_role": material_role,
                    "file_kind": kind,
                    "byte_size": len(raw),
                    "page_count": len(rendered),
                    "page_ids": file_pages,
                    "uploaded_at": _now_iso(),
                }
            )

        for page_id, png_bytes in staged_blobs:
            (pages_dir / f"{page_id}.png").write_bytes(png_bytes)

        data["next_file_index"] = next_fi
        data["files"].extend(staged_files)
        data["pages"].extend(staged_pages)
        data["total_bytes"] = int(data["total_bytes"]) + incoming_bytes
        return save_session(session_id, data)


def remove_material_file(session_id: str, file_index: int) -> dict[str, Any]:
    lock = get_session_lock(session_id)
    with lock:
        data = load_session(session_id)
        if data["run"]["status"] == "running":
            raise InvalidScopeParam("当前正在解析中，请先取消后再移除材料")
        target = next((f for f in data["files"] if f["file_index"] == file_index), None)
        if target is None:
            raise ResourceOutOfScope("未找到指定材料文件")

        sdir = _session_dir(session_id, must_exist=True)
        pages_dir = sdir / "pages"
        removed_ids = set(target.get("page_ids") or [])
        for pid in removed_ids:
            if _PAGE_ID_RE.match(pid):
                img_path = pages_dir / f"{pid}.png"
                if img_path.exists():
                    img_path.unlink()

        data["files"] = [f for f in data["files"] if f["file_index"] != file_index]
        remaining_pages = [p for p in data["pages"] if p["page_id"] not in removed_ids]
        for idx, p in enumerate(remaining_pages, start=1):
            p["order"] = idx
        data["pages"] = remaining_pages
        data["total_bytes"] = max(0, int(data["total_bytes"]) - int(target.get("byte_size", 0)))
        return save_session(session_id, data)


def _validate_blocks(raw_blocks: Any) -> list[dict[str, str]]:
    if not isinstance(raw_blocks, list):
        raise InvalidScopeParam("blocks 必须是数组")
    if len(raw_blocks) > 20:
        raise InvalidScopeParam("单页内容块标注最多 20 条")
    out: list[dict[str, str]] = []
    for i, blk in enumerate(raw_blocks):
        if not isinstance(blk, dict):
            raise InvalidScopeParam(f"第 {i + 1} 个内容块格式无效")
        btype = str(blk.get("block_type") or "").strip()
        if btype not in BLOCK_TYPES:
            raise InvalidScopeParam(
                f"不支持的内容块类型「{btype}」",
                details={"allowed": list(BLOCK_TYPES)},
            )
        region = str(blk.get("region") or "full").strip()
        if region not in REGION_KEYS:
            raise InvalidScopeParam(
                f"不支持的区域「{region}」",
                details={"allowed": list(REGION_KEYS)},
            )
        region_label = str(blk.get("region_label") or "").strip()[:80]
        note = str(blk.get("note") or "").strip()[:200]
        out.append(
            {
                "block_type": btype,
                "region": region,
                "region_label": region_label,
                "note": note,
            }
        )
    return out


def update_session_pages(
    session_id: str,
    *,
    pages_update: list[dict[str, Any]] | None = None,
    paper_label: str | None = None,
    notes: str | None = None,
    catalog: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    lock = get_session_lock(session_id)
    with lock:
        data = load_session(session_id)
        if data["run"]["status"] == "running":
            raise InvalidScopeParam("当前正在解析中，请先取消后再调整页面范围")

        if paper_label is not None:
            cleaned = paper_label.strip()
            if not cleaned:
                raise InvalidScopeParam("卷别不能为空")
            data["paper_label"] = cleaned[:100]
        if notes is not None:
            cleaned_notes = notes.strip()
            data["notes"] = cleaned_notes[:500] if cleaned_notes else None
            if data["notes"]:
                data["task"]["notes"] = data["notes"]
            else:
                data["task"].pop("notes", None)
        if catalog is not None:
            data["catalog"] = catalog

        if pages_update is not None:
            existing_by_id = {p["page_id"]: p for p in data["pages"]}
            if len(pages_update) != len(existing_by_id):
                raise InvalidScopeParam("页面更新列表必须覆盖本会话全部页面（不得遗漏或重复）")
            seen: set[str] = set()
            reordered: list[dict[str, Any]] = []
            for idx, patch in enumerate(pages_update, start=1):
                pid = str(patch.get("page_id") or "").strip()
                if pid in seen or pid not in existing_by_id:
                    raise InvalidScopeParam(f"页面标识无效或重复：{pid}")
                seen.add(pid)
                cur = dict(existing_by_id[pid])
                if "material_role" in patch and patch["material_role"] is not None:
                    role = str(patch["material_role"]).strip()
                    if role not in ALLOWED_ROLES:
                        raise InvalidScopeParam(f"不支持的材料角色「{role}」")
                    cur["material_role"] = role
                if "included" in patch and patch["included"] is not None:
                    cur["included"] = bool(patch["included"])
                if "blocks" in patch and patch["blocks"] is not None:
                    cur["blocks"] = _validate_blocks(patch["blocks"])
                cur["order"] = idx
                reordered.append(cur)
            data["pages"] = reordered

        return save_session(session_id, data)


def cleanup_session(session_id: str) -> bool:
    """物理删除临时会话目录及其全部上传/转图产物。"""
    sid = validate_session_id(session_id)
    root = _tmp_root()
    target = (root / sid).resolve()
    if not target.is_relative_to(root):
        raise ResourceOutOfScope("解析会话路径非法")
    lock = get_session_lock(sid)
    with lock:
        if not target.exists():
            return False
        shutil.rmtree(target, ignore_errors=False)
    with _LOCKS_GUARD:
        _SESSION_LOCKS.pop(sid, None)
    return True


def included_pages(session_data: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        p
        for p in sorted(session_data.get("pages") or [], key=lambda x: int(x.get("order", 0)))
        if p.get("included", True)
    ]


def compute_confirm_token(
    session_data: dict[str, Any],
    *,
    connection_id: int | None,
    provider: str | None,
    base_url: str | None,
    model: str | None,
) -> str:
    """基于目标模型与待发送脱敏清单计算确定性确认令牌。

    只要页面增删、排序、内容块标注、任务列、目录或目标模型发生变化，
    confirm_token 立即变化，旧确认不能直接发往新目标或新材料。
    """
    inc = [
        {
            "page_id": p["page_id"],
            "sha256": p["sha256"],
            "material_role": p["material_role"],
            "blocks": p.get("blocks") or [],
        }
        for p in included_pages(session_data)
    ]
    payload = {
        "target": {
            "connection_id": connection_id,
            "provider": provider or "",
            "base_url": (base_url or "").strip(),
            "model": (model or "").strip(),
        },
        "paper_label": session_data.get("paper_label") or "",
        "notes": session_data.get("notes") or "",
        "task": session_data.get("task") or {},
        "catalog": session_data.get("catalog") or [],
        "pages": inc,
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:24]
