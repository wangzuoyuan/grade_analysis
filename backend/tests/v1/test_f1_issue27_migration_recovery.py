"""F1 (#27) 旧库迁移、重复升级幂等、WAL 一致性备份恢复与新数据回退限制验证。

全部在独立临时 EXAM_TRACKER_DIR / EXAM_TRACKER_BACKUP_DIR 子进程内运行，
不读取或修改任何默认目录或生产数据。
"""

from __future__ import annotations

import json
import os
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
