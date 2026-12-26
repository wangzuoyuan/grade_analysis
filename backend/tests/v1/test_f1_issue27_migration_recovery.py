"""F1 (#27) 旧库迁移、重复升级幂等、WAL 一致性备份恢复与新数据回退限制验证。

全部在独立临时 EXAM_TRACKER_DIR / EXAM_TRACKER_BACKUP_DIR 子进程内运行，
不读取或修改任何默认目录或生产数据。
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[2]
REPO_ROOT = BACKEND_DIR.parent
REHEARSAL_SCRIPT = REPO_ROOT / "scripts" / "migration" / "rehearse_backup_restore.py"

ALEMBIC_HEAD = "0033"


def _env(data_dir: str) -> dict:
    env = dict(os.environ)
    env["EXAM_TRACKER_DIR"] = data_dir
    env["EXAM_TRACKER_BACKUP_DIR"] = str(Path(data_dir) / "backups")
    env["PYTHONPATH"] = str(BACKEND_DIR)
    return env


def _run(args: list[str], data_dir: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        args,
        cwd=BACKEND_DIR,
        env=_env(data_dir),
        capture_output=True,
        text=True,
        timeout=300,
    )


def _alembic(data_dir: str, *argv: str) -> subprocess.CompletedProcess:
    return _run([sys.executable, "-m", "alembic", *argv], data_dir)


def _ensure_schema(data_dir: str) -> subprocess.CompletedProcess:
    return _run(
        [sys.executable, "-c", "from app.db.schema import ensure_app_schema; ensure_app_schema()"],
        data_dir,
    )


def _db_path(data_dir: str) -> Path:
    return Path(data_dir) / "db.sqlite"


def _query(db_path: Path, sql: str) -> list[tuple]:
    conn = sqlite3.connect(str(db_path))
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


def _counts(db_path: Path, tables: tuple[str, ...]) -> dict[str, int]:
    return {t: _query(db_path, f"SELECT COUNT(*) FROM {t}")[0][0] for t in tables}


def test_f1_upgrade_0022_to_head_idempotent_backup_restore_and_downgrade_limits():
    """完整验证 0022 → 0033 升级、旧数据保全、重复升级幂等、WAL 备份恢复与降级回退限制。"""
    with tempfile.TemporaryDirectory(prefix="f1-mig-0022-") as tmp:
        data_dir = str(Path(tmp) / "data")
        restore_dir = str(Path(tmp) / "restored")
        Path(data_dir).mkdir(parents=True)
        Path(restore_dir).mkdir(parents=True)

        # 1) 构建 0022 旧库（先用 ensure_app_schema 建齐 legacy 基线表再降级至 0022）并写入代表性合成数据
        proc_init = _ensure_schema(data_dir)
        assert proc_init.returncode == 0, proc_init.stdout + proc_init.stderr
        proc = _alembic(data_dir, "downgrade", "0022")
        assert proc.returncode == 0, proc.stdout + proc.stderr
        db_path = _db_path(data_dir)
        conn = sqlite3.connect(str(db_path))
        conn.execute("PRAGMA foreign_keys=ON")
        conn.executescript(
            """
            INSERT INTO teacher (id, name, school, target_class_high2)
              VALUES (1, 'F1迁移测试教师', '合成学校', 6);
            INSERT INTO academic_year (id, name, start_date, end_date)
              VALUES (1, '2025-2026', '2025-09-01', '2026-07-15');
            INSERT INTO administrative_class (id, academic_year_id, grade, class_num, label)
              VALUES (1, 1, 2, 6, '高二6班');
            INSERT INTO teaching_class (id, academic_year_id, subject, grade, label, status, sort_order)
              VALUES (1, 1, '物理', 2, '高二物理6班', 'active', 0);
            INSERT INTO ws_student_identity (id, data_domain, display_name)
              VALUES (1, 'homeroom', '迁甲'), (2, 'teaching', '迁甲');
            INSERT INTO enrollment (admin_class_id, identity_id, valid_from, status)
              VALUES (1, 1, '2025-09-01', 'active');
            INSERT INTO teaching_class_member (teaching_class_id, identity_id, valid_from, source)
              VALUES (1, 2, '2025-09-01', 'manual');
            INSERT INTO workspace_exam_event (id, academic_year_id, grade, exam_name, data_revision)
              VALUES (1, 1, 2, '迁移期中', 1);
            INSERT INTO score_fact (data_domain, academic_year_id, class_ref_id, identity_id,
              exam_name, exam_date, exam_event_id, subject, total_type, subject_key, total_key,
              score, grade_percentile, source, data_revision, exam_date_precision, field_sources)
              VALUES
              ('homeroom', 1, 1, 1, '迁移期中', '2025-11-10', 1, '物理', '', '物理', '', 88.0, 0.25, 'legacy', 1, 'day', '{}'),
              ('homeroom', 1, 1, 1, '迁移期中', '2025-11-10', 1, '数学', '', '数学', '', NULL, 0.01, 'legacy', 1, 'day', '{}'),
              ('teaching', 1, 1, 2, '迁移期中', '2025-11-10', 1, '物理', '', '物理', '', 0.0, 0.90, 'legacy', 1, 'day', '{}');
            INSERT INTO homework_assignment (id, data_domain, class_ref_id, academic_year_id,
              subject, homework_type, assigned_date, batch_token, expected_members_json, revision, status)
              VALUES (1, 'teaching', 1, 1, '物理', '旧版校本作业', '2025-11-01', 'mig-hw-001', '[2]', 1, 'active');
            INSERT INTO homework_submission (assignment_id, person_id, submission_status, revision)
              VALUES (1, 2, 'missing', 1);
            INSERT INTO ws_student_note (id, data_domain, person_id, date, category, content, status, source, follow_up_done)
              VALUES (1, 'homeroom', 1, '2025-11-12', '谈话', '迁移前旧谈话记录', 'open', 'legacy', 0);
            """
        )
        conn.commit()
        conn.close()

        core_tables = (
            "academic_year",
            "administrative_class",
            "teaching_class",
            "ws_student_identity",
            "score_fact",
            "homework_assignment",
            "homework_submission",
            "ws_student_note",
        )
        before_counts = _counts(db_path, core_tables)

        # 2) 模拟真实应用启动升级至 head (0033)
        proc = _ensure_schema(data_dir)
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert _query(db_path, "SELECT version_num FROM alembic_version") == [(ALEMBIC_HEAD,)]
        assert _query(db_path, "PRAGMA integrity_check") == [("ok",)]
        assert _query(db_path, "PRAGMA foreign_key_check") == []
        assert _counts(db_path, core_tables) == before_counts

        # 验证旧作业内容兼容列（content 为 NULL，homework_type 原样保留）
        assert _query(db_path, "SELECT homework_type, content, source FROM homework_assignment WHERE id=1") == [
            ("旧版校本作业", None, "teacher")
        ]

        # 3) 重复升级幂等
        proc_rep1 = _alembic(data_dir, "upgrade", "head")
        assert proc_rep1.returncode == 0, proc_rep1.stdout + proc_rep1.stderr
        proc_rep2 = _ensure_schema(data_dir)
        assert proc_rep2.returncode == 0, proc_rep2.stdout + proc_rep2.stderr
        assert _counts(db_path, core_tables) == before_counts

        # 4) WAL 模式下写入 0023-0033 新表数据，使用 SQLite backup API 做一致性备份并恢复到全新目录
        conn = sqlite3.connect(str(db_path))
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.executescript(
            """
            INSERT INTO ws_goal_line (lineage_key, version_no, data_domain, academic_year_id, subject, metric, line_value, band_width, direction, source, enabled)
              VALUES ('lin-f1', 1, 'homeroom', 1, NULL, 'percent_rank', 40.0, 3.0, 'lower_better', 'teacher', 1);
            INSERT INTO ws_ai_model_connection (name, provider, base_url, api_key, model, max_tokens, enabled)
              VALUES ('升级后模拟连接', 'openai', 'https://example.invalid/v1', 'sk-fake', 'mock-v1', 2048, 1);
            INSERT INTO ws_knowledge_point (id, subject, kp_code, canonical_name, status, revision_no)
              VALUES (1, '物理', 'KP-PHY-F1', 'F1迁移测试考点', 'active', 1);
            INSERT INTO ws_homework_kp_link (assignment_id, kp_id, subject, confirm_state, source)
              VALUES (1, 1, '物理', 'confirmed', 'teacher');
            """
        )
        conn.commit()
        # 在 WAL 仍活跃未主动 checkpoint 的情况下执行一致性 backup
        backup_db = Path(tmp) / "wal_consistent_backup.sqlite"
        dst = sqlite3.connect(str(backup_db))
        conn.backup(dst)
        dst.close()
        conn.close()

        restored_db = _db_path(restore_dir)
        shutil.copy2(backup_db, restored_db)
        assert _query(restored_db, "PRAGMA integrity_check") == [("ok",)]
        assert _query(restored_db, "PRAGMA foreign_key_check") == []
        assert _query(restored_db, "SELECT COUNT(*) FROM ws_goal_line") == [(1,)]
        assert _query(restored_db, "SELECT COUNT(*) FROM ws_homework_kp_link") == [(1,)]
        assert _counts(restored_db, core_tables) == before_counts

        # 5) 降级回退限制演练：downgrade 0022 会移除 0023-0033 新表，但核心旧数据完整保留
        proc_down = _alembic(data_dir, "downgrade", "0022")
        assert proc_down.returncode == 0, proc_down.stdout + proc_down.stderr
        assert _query(db_path, "SELECT version_num FROM alembic_version") == [("0022",)]
        assert _query(db_path, "PRAGMA foreign_key_check") == []
        assert _counts(db_path, core_tables) == before_counts
        tables_at_0022 = {
            r[0] for r in _query(db_path, "SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert "ws_goal_line" not in tables_at_0022
        assert "ws_homework_kp_link" not in tables_at_0022
        assert "ws_homework_correction_item" not in tables_at_0022
        # 若要保留新写入数据，必须从备份恢复或先导出增量清单
        assert _query(restored_db, "SELECT COUNT(*) FROM ws_homework_kp_link") == [(1,)]

        # 6) 再次升级回 head (0033) 可逆且无残留异常
        proc_up2 = _alembic(data_dir, "upgrade", "head")
        assert proc_up2.returncode == 0, proc_up2.stdout + proc_up2.stderr
        assert _query(db_path, "SELECT version_num FROM alembic_version") == [(ALEMBIC_HEAD,)]
        assert _query(db_path, "PRAGMA integrity_check") == [("ok",)]
        assert _query(db_path, "PRAGMA foreign_key_check") == []
        assert _counts(db_path, core_tables) == before_counts


def test_f1_continuous_upgrade_0003_to_head_preserves_legacy_homework():
    """早期 0003 历史库连续跨 30 个迁移直达 0033，旧数据完好且外键检查为空。"""
    with tempfile.TemporaryDirectory(prefix="f1-mig-0003-") as tmp:
        data_dir = str(Path(tmp) / "data")
        Path(data_dir).mkdir(parents=True)

        proc = _alembic(data_dir, "upgrade", "0003")
        assert proc.returncode == 0, proc.stdout + proc.stderr
        db_path = _db_path(data_dir)
        conn = sqlite3.connect(str(db_path))
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute(
            "INSERT INTO academic_year (id, name, start_date, end_date) "
            "VALUES (1, '2024-2025', '2024-09-01', '2025-07-15')"
        )
        conn.execute(
            "INSERT INTO homework_assignment (data_domain, class_ref_id, academic_year_id, "
            "subject, homework_type, assigned_date, batch_token, expected_members_json) "
            "VALUES ('teaching', 1, 1, '物理', '早期作业种类', '2024-11-01', 'f1-0003-hw', '[]')"
        )
        conn.commit()
        conn.close()

        proc_up = _ensure_schema(data_dir)
        assert proc_up.returncode == 0, proc_up.stdout + proc_up.stderr
        assert _query(db_path, "SELECT version_num FROM alembic_version") == [(ALEMBIC_HEAD,)]
        assert _query(db_path, "PRAGMA integrity_check") == [("ok",)]
        assert _query(db_path, "PRAGMA foreign_key_check") == []
        assert _query(
            db_path, "SELECT homework_type, content FROM homework_assignment WHERE batch_token='f1-0003-hw'"
        ) == [("早期作业种类", None)]


def _extract_guide_python_block(guide_text: str, marker: str) -> str:
    """从升级指南 Markdown 中提取包含指定标记的 fenced ```python 代码块。"""
    blocks = re.findall(r"```python\n(.*?)\n[ \t]*```", guide_text, flags=re.DOTALL)
    matches = [b for b in blocks if marker in b]
    assert len(matches) == 1, f"期望找到唯一包含 {marker!r} 的 Python 代码块，实际 {len(matches)}"
    # 去掉 Markdown 列表缩进（3 个空格）
    lines = matches[0].splitlines()
    non_empty = [ln for ln in lines if ln.strip()]
    indent = min(len(ln) - len(ln.lstrip(" ")) for ln in non_empty)
    return "\n".join(ln[indent:] for ln in lines) + "\n"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    h.update(path.read_bytes())
    return h.hexdigest()


def test_guide_backup_and_restore_scripts_handle_percent20_and_tamper(tmp_path: Path):
    """直接提取并在 ``python -O`` / ``PYTHONOPTIMIZE=1`` 下执行手册中的备份/恢复核验脚本：

    1) 两段脚本 AST 零 ``assert`` 且禁止 f-string 拼接 SQLite ``file:`` URI；
    2) 同级存在 ``a b`` (0022) 与已关闭 WAL 模式 ``a%20b`` (0033) 时，备份 ``a%20b``
       必须精确命中 0033 库与对应资产，且备份/校验/暂存目录均不产生 ``-wal``/``-shm`` 伴生文件；
    3) 活跃未 checkpoint WAL 源库仍以 ``mode=ro`` 备份，完整捕获已提交 WAL 页且备份目录无伴生文件；
    4) 必须落盘 ``manifest.json`` 并在备份阶段与源文件比对 SHA-256；
    5) ``python -O`` + ``PYTHONOPTIMIZE=1`` 下 8 项负测（未登记文件、资产/DB 篡改 1 字节、
       缺失文件、遗留 ``db.sqlite-wal``、版本不匹配、外键违规、路径越界）均必须报错退出。
    """
    sidecars = ("db.sqlite-wal", "db.sqlite-shm", "db.sqlite-journal")
    guide_path = REPO_ROOT / "docs" / "guides" / "teacher-workflow-and-upgrade.md"
    guide_text = guide_path.read_text(encoding="utf-8")
    assert 'f"file:' not in guide_text, "手册严禁直接用 f-string 拼接 SQLite file: URI"

    backup_tpl = _extract_guide_python_block(guide_text, "BACKUP_OK")
    restore_tpl = _extract_guide_python_block(guide_text, "RESTORE_VERIFY_OK")

    for label, snippet in (("backup", backup_tpl), ("restore", restore_tpl)):
        tree = ast.parse(snippet, filename=f"guide-{label}.py")
        assert_nodes = [node for node in ast.walk(tree) if isinstance(node, ast.Assert)]
        assert assert_nodes == [], f"手册 {label} 脚本不得使用 assert（会在 python -O 下被移除）: {assert_nodes}"

    opt_env = dict(os.environ)
    opt_env["PYTHONOPTIMIZE"] = "1"

    def _run_opt(code: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-O", "-c", code],
            env=opt_env,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def _run_backup(src_d: Path, bk_d: Path) -> subprocess.CompletedProcess:
        code = backup_tpl.replace(
            'src_dir = Path("/path/to/data")', f"src_dir = Path({str(src_d)!r})"
        ).replace(
            'backup_dir = Path(f"/path/to/backups/pre-upgrade-{stamp}")',
            f"backup_dir = Path({str(bk_d)!r})",
        )
        return _run_opt(code)

    def _run_restore_verify(bk_d: Path, st_d: Path) -> subprocess.CompletedProcess:
        code = restore_tpl.replace(
            'backup_dir = Path("/path/to/backups/pre-upgrade-YYYYMMDD-HHMMSS")',
            f"backup_dir = Path({str(bk_d)!r})",
        ).replace(
            'staging_dir = Path("/path/to/data-restored-staging")',
            f"staging_dir = Path({str(st_d)!r})",
        )
        return _run_opt(code)

    # 1) 构造同级双目录：a b (0022) vs WAL 模式 a%20b (0033)
    dir_space = tmp_path / "a b"
    dir_pct20 = tmp_path / "a%20b"
    dir_space.mkdir()
    dir_pct20.mkdir()

    proc_s_init = _ensure_schema(str(dir_space))
    assert proc_s_init.returncode == 0, proc_s_init.stdout + proc_s_init.stderr
    proc_s_down = _alembic(str(dir_space), "downgrade", "0022")
    assert proc_s_down.returncode == 0, proc_s_down.stdout + proc_s_down.stderr
    conn_s = sqlite3.connect(str(dir_space / "db.sqlite"))
    conn_s.execute(
        "INSERT INTO academic_year (id, name, start_date, end_date) "
        "VALUES (1, 'YEAR-SPACE-0022', '2024-09-01', '2025-07-15')"
    )
    conn_s.commit()
    conn_s.close()
    (dir_space / "raw").mkdir()
    (dir_space / "raw" / "sample.txt").write_text("from-space-dir", encoding="utf-8")

    proc_p_init = _ensure_schema(str(dir_pct20))
    assert proc_p_init.returncode == 0, proc_p_init.stdout + proc_p_init.stderr
    conn_p = sqlite3.connect(str(dir_pct20 / "db.sqlite"))
    conn_p.execute("PRAGMA journal_mode=WAL")
    conn_p.execute(
        "INSERT INTO academic_year (id, name, start_date, end_date) "
        "VALUES (1, 'YEAR-PCT20-0033', '2025-09-01', '2026-07-15')"
    )
    conn_p.commit()
    conn_p.close()
    (dir_pct20 / "raw").mkdir()
    (dir_pct20 / "raw" / "sample.txt").write_text("from-percent20-dir", encoding="utf-8")

    # 2) 在 -O / PYTHONOPTIMIZE=1 下执行手册原样备份脚本（WAL 源库含字面 %20）
    backup_dir = tmp_path / "backups" / "bk%20pct20"
    backup_dir.parent.mkdir(parents=True)
    res_bk = _run_backup(dir_pct20, backup_dir)
    assert res_bk.returncode == 0, res_bk.stdout + res_bk.stderr
    assert "BACKUP_OK" in res_bk.stdout, res_bk.stdout
    for sc in sidecars:
        assert not (backup_dir / sc).exists(), f"备份目录不应存在伴生文件: {sc}"

    manifest_path = backup_dir / "manifest.json"
    assert manifest_path.is_file(), "备份脚本必须将 manifest.json 持久化落盘"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["version"] == [ALEMBIC_HEAD], manifest

    bk_db_conn = sqlite3.connect(
        (backup_dir / "db.sqlite").resolve().as_uri() + "?mode=ro&immutable=1", uri=True
    )
    try:
        years = [r[0] for r in bk_db_conn.execute("SELECT name FROM academic_year").fetchall()]
        versions = [r[0] for r in bk_db_conn.execute("SELECT version_num FROM alembic_version").fetchall()]
    finally:
        bk_db_conn.close()
    assert versions == [ALEMBIC_HEAD], versions
    assert years == ["YEAR-PCT20-0033"], years
    assert "YEAR-SPACE-0022" not in years
    for sc in sidecars:
        assert not (backup_dir / sc).exists(), f"immutable 只读检查后备份目录不应产生伴生文件: {sc}"

    bk_asset = backup_dir / "raw" / "sample.txt"
    assert bk_asset.read_text(encoding="utf-8") == "from-percent20-dir"
    assert manifest["files"]["raw/sample.txt"] == _sha256_file(dir_pct20 / "raw" / "sample.txt")
    assert manifest["files"]["raw/sample.txt"] == _sha256_file(bk_asset)
    assert manifest["files"]["db.sqlite"] == _sha256_file(backup_dir / "db.sqlite")

    # 3) 执行手册原样恢复核验脚本（正常 WAL 备份应通过且不产生伴生文件）
    staging_ok = tmp_path / "restored%20staging"
    res_ok = _run_restore_verify(backup_dir, staging_ok)
    assert res_ok.returncode == 0, res_ok.stdout + res_ok.stderr
    assert "RESTORE_VERIFY_OK" in res_ok.stdout, res_ok.stdout
    for sc in sidecars:
        assert not (staging_ok / sc).exists(), f"暂存目录不应产生伴生文件: {sc}"

    # 4) 活跃未 checkpoint WAL 源库：源库必须保留 mode=ro（不能 immutable=1）以捕获活跃 WAL 已提交页
    dir_active = tmp_path / "wal_active%20dir"
    dir_active.mkdir()
    proc_a_init = _ensure_schema(str(dir_active))
    assert proc_a_init.returncode == 0, proc_a_init.stdout + proc_a_init.stderr
    conn_a = sqlite3.connect(str(dir_active / "db.sqlite"))
    try:
        conn_a.execute("PRAGMA journal_mode=WAL")
        conn_a.execute("PRAGMA wal_autocheckpoint=0")
        conn_a.execute(
            "INSERT INTO academic_year (id, name, start_date, end_date) "
            "VALUES (1, 'YEAR-ACTIVE-WAL-0033', '2025-09-01', '2026-07-15')"
        )
        conn_a.commit()
        assert (dir_active / "db.sqlite-wal").is_file(), "前置条件：应存在活跃未 checkpoint WAL 文件"

        bk_active = tmp_path / "backups" / "bk%20active"
        res_bk_active = _run_backup(dir_active, bk_active)
        assert res_bk_active.returncode == 0, res_bk_active.stdout + res_bk_active.stderr
        assert "BACKUP_OK" in res_bk_active.stdout, res_bk_active.stdout
    finally:
        conn_a.close()

    for sc in sidecars:
        assert not (bk_active / sc).exists(), f"活跃 WAL 备份目录不应存在伴生文件: {sc}"
    bk_active_conn = sqlite3.connect(
        (bk_active / "db.sqlite").resolve().as_uri() + "?mode=ro&immutable=1", uri=True
    )
    try:
        active_years = [r[0] for r in bk_active_conn.execute("SELECT name FROM academic_year").fetchall()]
    finally:
        bk_active_conn.close()
    assert active_years == ["YEAR-ACTIVE-WAL-0033"], active_years
    res_active_ok = _run_restore_verify(bk_active, tmp_path / "st%20active")
    assert res_active_ok.returncode == 0, res_active_ok.stdout + res_active_ok.stderr
    assert "RESTORE_VERIFY_OK" in res_active_ok.stdout, res_active_ok.stdout

    # 5) 在 python -O / PYTHONOPTIMIZE=1 下运行 8 项负测，每一项都必须非零退出
    def _clone_backup(name: str) -> Path:
        dst = tmp_path / name
        shutil.copytree(backup_dir, dst)
        return dst

    # 5a) 未登记额外文件
    bk_extra = _clone_backup("bk_extra")
    (bk_extra / "raw" / "undeclared").write_text("extra", encoding="utf-8")
    res_extra = _run_restore_verify(bk_extra, tmp_path / "st_extra")
    assert res_extra.returncode != 0, "python -O 下存在未登记文件时恢复核验必须失败"

    # 5b) 资产被篡改 1 字节
    bk_tamper_asset = _clone_backup("bk_tamper_asset")
    raw_file = bk_tamper_asset / "raw" / "sample.txt"
    raw_bytes = bytearray(raw_file.read_bytes())
    raw_bytes[0] ^= 0x01
    raw_file.write_bytes(raw_bytes)
    res_bad_asset = _run_restore_verify(bk_tamper_asset, tmp_path / "st_bad_asset")
    assert res_bad_asset.returncode != 0, "python -O 下资产被篡改时恢复核验必须失败"

    # 5c) DB 被篡改 1 字节
    bk_tamper_db = _clone_backup("bk_tamper_db")
    db_file = bk_tamper_db / "db.sqlite"
    db_bytes = bytearray(db_file.read_bytes())
    db_bytes[-1] ^= 0x01
    db_file.write_bytes(db_bytes)
    res_bad_db = _run_restore_verify(bk_tamper_db, tmp_path / "st_bad_db")
    assert res_bad_db.returncode != 0, "python -O 下 DB 被篡改时恢复核验必须失败"

    # 5d) 清单登记文件缺失
    bk_missing = _clone_backup("bk_missing")
    (bk_missing / "raw" / "sample.txt").unlink()
    res_missing = _run_restore_verify(bk_missing, tmp_path / "st_missing")
    assert res_missing.returncode != 0, "python -O 下清单文件缺失时恢复核验必须失败"

    # 5e) 遗留 db.sqlite-wal
    bk_stale_wal = _clone_backup("bk_stale_wal")
    (bk_stale_wal / "db.sqlite-wal").write_bytes(b"stale-wal-bytes")
    res_bad_wal = _run_restore_verify(bk_stale_wal, tmp_path / "st_bad_wal")
    assert res_bad_wal.returncode != 0, "python -O 下存在遗留 db.sqlite-wal 时恢复核验必须失败"

    # 5f) manifest 版本不匹配
    bk_bad_ver = _clone_backup("bk_bad_ver")
    bad_ver_manifest = json.loads((bk_bad_ver / "manifest.json").read_text(encoding="utf-8"))
    bad_ver_manifest["version"] = ["0022"]
    (bk_bad_ver / "manifest.json").write_text(json.dumps(bad_ver_manifest), encoding="utf-8")
    res_bad_ver = _run_restore_verify(bk_bad_ver, tmp_path / "st_bad_ver")
    assert res_bad_ver.returncode != 0, "python -O 下版本不匹配时恢复核验必须失败"

    # 5g) 外键违规（同步更新 manifest 中 db.sqlite SHA-256，确保只能被 foreign_key_check 拦截）
    bk_fk = _clone_backup("bk_fk")
    fk_conn = sqlite3.connect(str(bk_fk / "db.sqlite"))
    fk_conn.execute("PRAGMA foreign_keys=OFF")
    fk_conn.execute(
        "INSERT INTO administrative_class (id, academic_year_id, grade, class_num, label) "
        "VALUES (99, 99999, 2, 9, '孤儿班')"
    )
    fk_conn.commit()
    fk_conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    fk_conn.execute("PRAGMA journal_mode=DELETE")
    fk_conn.close()
    fk_manifest = json.loads((bk_fk / "manifest.json").read_text(encoding="utf-8"))
    fk_manifest["files"]["db.sqlite"] = _sha256_file(bk_fk / "db.sqlite")
    (bk_fk / "manifest.json").write_text(json.dumps(fk_manifest), encoding="utf-8")
    res_fk = _run_restore_verify(bk_fk, tmp_path / "st_fk")
    assert res_fk.returncode != 0, "python -O 下存在外键违规时恢复核验必须失败"

    # 5h) 清单路径越界（../escape.txt）
    bk_trav = _clone_backup("bk_trav")
    trav_manifest = json.loads((bk_trav / "manifest.json").read_text(encoding="utf-8"))
    trav_manifest["files"]["../escape.txt"] = "0" * 64
    (bk_trav / "manifest.json").write_text(json.dumps(trav_manifest), encoding="utf-8")
    res_trav = _run_restore_verify(bk_trav, tmp_path / "st_trav")
    assert res_trav.returncode != 0, "python -O 下清单含路径越界时恢复核验必须失败"
