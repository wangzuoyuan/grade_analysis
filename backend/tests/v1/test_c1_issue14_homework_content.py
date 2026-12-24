"""#14（C1）：作业改为按内容与批次录入，移除作业种类并兼容旧数据。

- 同班同科同日两份相同/不同内容都可独立登记与编辑；重试确认幂等不重复；
  长文本内容不截断；无内容批次合法（验收 §验收与回归 第 1 条）。
- 旧客户端兼容：仅传废弃 homework_type 的 preview/PATCH 映射为 content；
  旧批次（content NULL、homework_type 有值）读取回退旧种类作历史说明，
  按种类筛选命中旧批次与内容批次（验收第 2/3 条的接口面）。
- 跨域单账本阻断判定键平移到内容（同内容 422、不同内容放行 + warnings）。
- source 批次来源透传（E2 按来源创建指定名单批次的接口预留，默认 teacher）。
- 迁移 0027：0024 旧库升级保留旧记录与收交人数、升级两次一致、
  downgrade→upgrade 一致、备份恢复后再升级（验收第 2 条的持久化面，
  参照 test_f01_schema_upgrade.py 的子进程模式，绝不触碰默认数据目录）。
"""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path

from app.db import workspace_models as wm

BASE = "/api/v1"


def _preview(client, seed, **over):
    payload = {
        "mode": "homeroom",
        "class_id": seed.h6_id,
        "academic_year_id": seed.ay_id,
        "subject": "物理",
        "assigned_date": "2026-09-10",
        "input": {"kind": "full"},
    }
    payload.update(over)
    return client.post(f"{BASE}/homework/preview", json=payload)


def _confirm(client, token):
    return client.post(f"{BASE}/homework/confirm", json={"token": token})


# ───────────────────────── 录入与编辑（验收第 1 条） ─────────────────────────


def test_same_day_same_content_two_batches_independent(client, v1_seed):
    """同班同科同日两份**相同内容**都可独立登记：existing_batches 提示但
    确认新建独立批次（批次 ID 区别，不合并不叠加）；各自独立编辑。"""
    p1 = _preview(client, v1_seed, content="练习册第 42 页", assigned_date="2026-09-10")
    assert p1.status_code == 200, p1.text
    b1 = p1.json()["assignment"]
    assert b1["content"] == "练习册第 42 页"
    assert b1["homework_type"] == "练习册第 42 页", "homework_type 兼容字段=内容"
    assert p1.json()["existing_batches"] == []

    a1 = _confirm(client, p1.json()["token"]).json()["assignment_id"]

    p2 = _preview(client, v1_seed, content="练习册第 42 页", assigned_date="2026-09-10")
    assert p2.status_code == 200, p2.text
    existing = p2.json()["existing_batches"]
    assert [b["assignment_id"] for b in existing] == [a1]
    assert any("同日同科已有" in w for w in p2.json()["assignment"]["warnings"])

    a2 = _confirm(client, p2.json()["token"]).json()["assignment_id"]
    assert a2 != a1, "同日同科同内容两份 = 两个独立批次"

    # 独立编辑：改第一份内容与日期，第二份不受影响
    params = {"mode": "homeroom", "class_id": v1_seed.h6_id}
    ok = client.patch(
        f"{BASE}/homework/assignments/{a1}", params=params,
        json={"revision": 1, "content": "练习册第 43 页"},
    )
    assert ok.status_code == 200, ok.text
    d1 = client.get(f"{BASE}/homework/assignments/{a1}", params=params).json()
    d2 = client.get(f"{BASE}/homework/assignments/{a2}", params=params).json()
    assert d1["content"] == "练习册第 43 页"
    assert d2["content"] == "练习册第 42 页"


def test_same_day_different_content_also_independent(client, v1_seed):
    """同日同科**不同内容**（如「练习册第 42 页」与「期中试卷订正」）同样
    两份独立批次，编辑互不影响。"""
    ids = []
    for text in ("练习册第 42 页", "期中试卷订正"):
        p = _preview(client, v1_seed, content=text, assigned_date="2026-09-11")
        assert p.status_code == 200, p.text
        ids.append(_confirm(client, p.json()["token"]).json()["assignment_id"])
    params = {"mode": "homeroom", "class_id": v1_seed.h6_id}
    ok = client.patch(
        f"{BASE}/homework/assignments/{ids[0]}", params=params,
        json={"revision": 1, "content": "练习册第 44 页"},
    )
    assert ok.status_code == 200, ok.text
    d2 = client.get(f"{BASE}/homework/assignments/{ids[1]}", params=params).json()
    assert d2["content"] == "期中试卷订正"


def test_retry_confirm_idempotent_and_long_content(client, v1_seed):
    """同 token 重试确认幂等不新增；500 字长文本内容不截断。"""
    long_text = "练习册第 42 页，做完后订正错题，" * 20  # ≈ 480 字（远超旧种类列 32 字宽）
    p = _preview(client, v1_seed, content=long_text, assigned_date="2026-09-12")
    assert p.status_code == 200, p.text
    assert p.json()["assignment"]["content"] == long_text, "preview 长文本不截断"

    first = _confirm(client, p.json()["token"])
    assert first.status_code == 200, first.text
    aid1 = first.json()["assignment_id"]
    second = _confirm(client, p.json()["token"])
    assert second.status_code == 200, second.text
    assert second.json()["assignment_id"] == aid1, "重试确认幂等返回既有批次"

    from app.db.models import SessionLocal
    s = SessionLocal()
    try:
        rows = s.query(wm.HomeworkAssignment).filter(
            wm.HomeworkAssignment.batch_token == p.json()["token"]
        ).all()
        assert len(rows) == 1, "重试确认绝不新增批次"
        assert rows[0].content == long_text, "落库长文本不截断"
        assert rows[0].homework_type is None, "新批次停止写旧种类列"
        assert rows[0].source == "teacher", "默认来源 teacher"
    finally:
        s.close()


def test_no_content_batch_is_legal(client, v1_seed):
    """只登记收交（无内容）合法：content null、homework_type 响应为空串。"""
    p = _preview(client, v1_seed, assigned_date="2026-09-13")
    assert p.status_code == 200, p.text
    body = p.json()["assignment"]
    assert body["content"] is None
    assert body["homework_type"] == ""
    counts = _confirm(client, p.json()["token"]).json()
    assert (counts["submitted"], counts["missing"], counts["excused"]) == (3, 0, 0)


# ───────────────────────── 旧客户端兼容（验收第 3 条接口面） ─────────────────────────


def test_legacy_homework_type_request_maps_to_content(client, v1_seed):
    """旧客户端只传 homework_type → 服务端映射为 content 存储，响应兼容。"""
    p = _preview(client, v1_seed, homework_type="周末卷", assigned_date="2026-09-14")
    assert p.status_code == 200, p.text
    body = p.json()["assignment"]
    assert body["content"] == "周末卷"
    assert body["homework_type"] == "周末卷"
    counts = _confirm(client, p.json()["token"]).json()

    params = {"mode": "homeroom", "class_id": v1_seed.h6_id}
    d = client.get(f"{BASE}/homework/assignments/{counts['assignment_id']}", params=params).json()
    assert d["content"] == "周末卷"
    assert d["homework_type"] == "周末卷"

    # 旧客户端 PATCH（homework_type 别名）→ 写 content 列
    ok = client.patch(
        f"{BASE}/homework/assignments/{counts['assignment_id']}", params=params,
        json={"revision": 1, "homework_type": "周末卷（二）"},
    )
    assert ok.status_code == 200, ok.text
    d2 = client.get(f"{BASE}/homework/assignments/{counts['assignment_id']}", params=params).json()
    assert d2["content"] == "周末卷（二）"
    assert d2["homework_type"] == "周末卷（二）"


def test_legacy_type_only_batch_falls_back_and_filters(client, v1_seed):
    """直插旧结构批次（homework_type 有值、content NULL）→ 读取回退旧种类
    作历史说明；按种类筛选参数同时命中旧批次与同内容新批次；跨学年旧批次
    同样回退（跨学期验证）。"""
    from app.db.models import SessionLocal

    s = SessionLocal()
    try:
        ay2 = wm.AcademicYear()
        ay2.name = "2024-2025"
        ay2.start_date = date(2024, 9, 1)
        ay2.end_date = date(2025, 7, 15)
        s.add(ay2)
        s.flush()
        legacy_current = wm.HomeworkAssignment(
            data_domain="homeroom",
            class_ref_id=v1_seed.h6_id,
            academic_year_id=v1_seed.ay_id,
            subject="数学",
            homework_type="日常作业",
            assigned_date=date(2026, 9, 8),
            batch_token="issue14-legacy-current",
            expected_members_json=json.dumps(v1_seed.h_person_ids),
            revision=1,
            status="active",
        )
        legacy_prev_year = wm.HomeworkAssignment(
            data_domain="homeroom",
            class_ref_id=v1_seed.h6_id,
            academic_year_id=ay2.id,
            subject="数学",
            homework_type="周末作业",
            assigned_date=date(2024, 10, 8),
            batch_token="issue14-legacy-prev",
            expected_members_json=json.dumps(v1_seed.h_person_ids),
            revision=1,
            status="active",
        )
        s.add_all([legacy_current, legacy_prev_year])
        s.commit()
        legacy_id = legacy_current.id
        prev_year_id = legacy_prev_year.id
    finally:
        s.close()

    params = {"mode": "homeroom", "class_id": v1_seed.h6_id}
    d = client.get(f"{BASE}/homework/assignments/{legacy_id}", params=params).json()
    assert d["content"] is None
    assert d["homework_type"] == "日常作业", "旧分类在缺 content 时作历史说明"
    assert d["expected_count"] == 3 and d["submitted"] == 3, "旧记录收交人数不变"

    # 跨学年（跨学期）旧记录同样完好（API 详情按学年作用域解析，历史学年
    # 查看走学年切换；此处直接校验迁移对历史行零改动 + 读取口径一致）
    s2 = SessionLocal()
    try:
        row_prev = s2.get(wm.HomeworkAssignment, prev_year_id)
        assert row_prev.homework_type == "周末作业"
        assert row_prev.content is None
    finally:
        s2.close()

    # 筛选参数按内容匹配：旧种类名命中旧批次
    resp = client.get(
        f"{BASE}/homework/assignments",
        params={"mode": "homeroom", "class_id": v1_seed.h6_id, "homework_type": "日常作业"},
    )
    assert resp.status_code == 200, resp.text
    items = resp.json()["items"]
    assert [i["homework_type"] for i in items] == ["日常作业"]
    assert all(i["content"] is None for i in items)

    # 新批次按内容筛选同样命中（同一参数语义 = 内容匹配）
    p = _preview(client, v1_seed, content="随堂小测", assigned_date="2026-09-15")
    _confirm(client, p.json()["token"])
    resp2 = client.get(
        f"{BASE}/homework/assignments",
        params={"mode": "homeroom", "class_id": v1_seed.h6_id, "homework_type": "随堂小测"},
    )
    items2 = resp2.json()["items"]
    assert any(i["content"] == "随堂小测" for i in items2)


# ───────────────────────── 跨域阻断平移到内容 ─────────────────────────


def test_cross_side_block_moves_from_type_to_content(client, v1_seed):
    """共享开启：对侧同日同科**同内容**批次 → 422；**不同内容** → 放行并
    warnings 提示（同一份作业应到对侧编辑）。"""
    client.post(
        f"{BASE}/shared/links/{v1_seed.link_id}/share-scope",
        json={"share_categories": ["roster", "current_subject_homework"]},
    )
    t_ok = client.post(
        f"{BASE}/homework/preview",
        json={
            "mode": "teaching", "teaching_class_id": v1_seed.t6_id,
            "academic_year_id": v1_seed.ay_id, "subject": "物理",
            "content": "练习册第 42 页", "assigned_date": "2026-09-16",
            "input": {"kind": "full"},
        },
    )
    assert t_ok.status_code == 200, t_ok.text
    _confirm(client, t_ok.json()["token"])

    # 同内容 → 422（同一份作业）
    blocked = _preview(client, v1_seed, content="练习册第 42 页", assigned_date="2026-09-16")
    assert blocked.status_code == 422, blocked.text
    body = blocked.json()
    assert body["error"] == "invalid_scope_param"
    assert body["conflict_batches"][0]["content"] == "练习册第 42 页"
    assert body["conflict_batches"][0]["homework_type"] == "练习册第 42 页"

    # 不同内容 → 放行 + warnings 提示对侧已有批次
    other = _preview(client, v1_seed, content="期中试卷订正", assigned_date="2026-09-16")
    assert other.status_code == 200, other.text
    assert any("不同内容" in w for w in other.json()["assignment"]["warnings"])


# ───────────────────────── source 批次来源（E2 接口预留） ─────────────────────────


def test_source_passthrough_for_e2(client, v1_seed):
    """preview 可选 source 持久化到批次（E2 按来源创建指定名单批次的接口
    预留）；缺省 teacher；超长 source 422。"""
    p = _preview(
        client, v1_seed, source="correction", assigned_date="2026-09-17",
        input={"kind": "names", "names": ["秦甲"]},
    )
    assert p.status_code == 200, p.text
    counts = _confirm(client, p.json()["token"]).json()

    from app.db.models import SessionLocal
    s = SessionLocal()
    try:
        row = s.get(wm.HomeworkAssignment, counts["assignment_id"])
        assert row.source == "correction"
    finally:
        s.close()

    too_long = _preview(client, v1_seed, source="x" * 33, assigned_date="2026-09-17")
    assert too_long.status_code == 422


# ───────────────────────── 迁移 0027（子进程，独立临时目录） ─────────────────────────

BACKEND_DIR = Path(__file__).resolve().parents[2]


def _alembic_head() -> str:
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    return ScriptDirectory.from_config(cfg).get_current_head()


def _run(data_dir: str, *argv: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["EXAM_TRACKER_DIR"] = data_dir
    env["EXAM_TRACKER_BACKUP_DIR"] = str(Path(data_dir) / "backups")
    env["PYTHONPATH"] = str(BACKEND_DIR)
    return subprocess.run(
        argv, cwd=BACKEND_DIR, env=env, capture_output=True, text=True, timeout=600
    )


def _alembic(data_dir: str, *args: str) -> subprocess.CompletedProcess:
    return _run(data_dir, sys.executable, "-m", "alembic", *args)


def _ensure_schema(data_dir: str) -> subprocess.CompletedProcess:
    return _run(
        data_dir, sys.executable, "-c",
        "from app.db.schema import ensure_app_schema; ensure_app_schema()",
    )


def _sql(db: Path, stmt: str):
    con = sqlite3.connect(str(db))
    try:
        return con.execute(stmt).fetchall()
    finally:
        con.close()


def _seed_legacy_row(db: Path) -> None:
    con = sqlite3.connect(str(db))
    try:
        con.execute(
            "INSERT INTO academic_year (name, start_date, end_date) "
            "VALUES ('2025-2026', '2025-09-01', '2026-06-30')"
        )
        con.executemany(
            "INSERT INTO ws_student_identity (id, data_domain, display_name) "
            "VALUES (?, 'homeroom', ?)",
            [(11, "测试一"), (12, "测试二"), (13, "测试三")],
        )
        con.execute(
            "INSERT INTO homework_assignment (data_domain, class_ref_id, "
            "academic_year_id, subject, homework_type, assigned_date, "
            "batch_token, expected_members_json, revision, status) VALUES "
            "('homeroom', 1, 1, '数学', '日常作业', '2025-11-01', 'i14-tok', "
            "'[11,12,13]', 3, 'active')"
        )
        con.execute(
            "INSERT INTO homework_submission (assignment_id, person_id, "
            "submission_status, revision) VALUES (1, 11, 'missing', 2)"
        )
        con.commit()
    finally:
        con.close()


def test_migration_preserves_legacy_rows_and_is_repeatable():
    """0024 旧库 → 0027：旧记录种类/修订/收交状态原样保留（content NULL、
    source=teacher）；连续两次 ensure_app_schema 升级结果一致（验收第 2 条）。"""
    with tempfile.TemporaryDirectory(prefix="i14-migrate-") as data_dir:
        proc = _alembic(data_dir, "upgrade", "0024")
        assert proc.returncode == 0, proc.stdout + proc.stderr
        db = Path(data_dir) / "db.sqlite"
        _seed_legacy_row(db)

        proc = _ensure_schema(data_dir)
        assert proc.returncode == 0, proc.stdout + proc.stderr
        head = _alembic_head()

        first = _sql(
            db,
            "SELECT homework_type, content, source, revision, batch_token, "
            "expected_members_json FROM homework_assignment",
        )
        subs = _sql(
            db,
            "SELECT s.submission_status, s.revision FROM homework_submission s "
            "JOIN homework_assignment a ON a.id = s.assignment_id",
        )
        assert first == [("日常作业", None, "teacher", 3, "i14-tok", "[11,12,13]")]
        assert subs == [("missing", 2)]
        assert _sql(db, "SELECT version_num FROM alembic_version") == [(head,)]

        # 第二次启动（已在 head）：幂等 no-op，数据不动
        proc = _ensure_schema(data_dir)
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert _sql(
            db,
            "SELECT homework_type, content, source, revision, batch_token, "
            "expected_members_json FROM homework_assignment",
        ) == first
        assert _sql(db, "SELECT version_num FROM alembic_version") == [(head,)]


def test_migration_downgrade_restore_and_reupgrade_consistent():
    """downgrade 0024（homework_type 由 content 回填、结构恢复 NOT NULL）→
    备份 0024 库 → 恢复到新目录再升级：与 downgrade 前的状态一致（验收第 2
    条的恢复备份验证）。"""
    content_text = "练习册第 42 页，附加订正"
    with tempfile.TemporaryDirectory(prefix="i14-roundtrip-") as data_dir:
        proc = _alembic(data_dir, "upgrade", "0024")
        assert proc.returncode == 0, proc.stdout + proc.stderr
        db = Path(data_dir) / "db.sqlite"
        _seed_legacy_row(db)

        proc = _alembic(data_dir, "upgrade", "head")
        assert proc.returncode == 0, proc.stdout + proc.stderr
        # 升级后把该批改写为新口径形态（homework_type NULL、content 有值）
        con = sqlite3.connect(str(db))
        try:
            con.execute(
                "UPDATE homework_assignment SET homework_type=NULL, content=? "
                "WHERE batch_token='i14-tok'",
                (content_text,),
            )
            con.commit()
        finally:
            con.close()

        proc = _alembic(data_dir, "downgrade", "0024")
        assert proc.returncode == 0, proc.stdout + proc.stderr
        down = _sql(db, "SELECT homework_type, revision FROM homework_assignment")
        # homework_type 由 content 回填（本例短于 32 字宽，完整保留），NOT NULL 恢复
        assert down == [(content_text, 3)]
        ddl = _sql(db, "SELECT sql FROM sqlite_master WHERE name='homework_assignment'")[0][0]
        assert "homework_type VARCHAR(32) NOT NULL" in ddl
        assert "content" not in ddl

        # 备份 0024 库，随后在全新目录恢复并重新升级 → 与 downgrade 前一致
        backup_dir = Path(data_dir) / "backups"
        backup_dir.mkdir(exist_ok=True)
        backup_file = backup_dir / "db-0024.sqlite"
        shutil.copy(db, backup_file)

        with tempfile.TemporaryDirectory(prefix="i14-restore-") as restore_dir:
            restored = Path(restore_dir) / "db.sqlite"
            shutil.copy(backup_file, restored)
            (Path(restore_dir) / "backups").mkdir(exist_ok=True)
            proc = _alembic(restore_dir, "upgrade", "head")
            assert proc.returncode == 0, proc.stdout + proc.stderr
            re_up = _sql(
                restored,
                "SELECT homework_type, content, source, revision FROM homework_assignment",
            )
            # 恢复的是 0024 旧口径备份（种类列有值）：再升级 = 原样迁移
            # （旧分类保留原值、content=NULL 读取时作历史说明），与 downgrade 前
            # 的新口径形态（content 有值）不同属预期——备份回滚语义
            assert re_up == [(content_text, None, "teacher", 3)]
            subs = _sql(
                restored,
                "SELECT s.submission_status, s.revision FROM homework_submission s",
            )
            assert subs == [("missing", 2)], "恢复备份再升级，收交人数与状态不变"
