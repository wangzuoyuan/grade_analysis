"""0023 -> 0024（ws_goal_line）旧库升级演练：可升级、旧数据原样、可回退、单一 head。

0023 已被 #34（attention queue & target evidence）占用，本迁移顺延为 0024。
在独立临时 EXAM_TRACKER_DIR 中以子进程运行 alembic（与部署同一路径），分别
从 0022（直升路径）与 0023（已含 #34 的库升级路径）演练：

- 0022 → head：#34 的表/列与本单的 ws_goal_line 同时就位，既有数据逐列不变；
- 0023 → head：目标线表就位，#34 已有记录逐列不变；
- 回退后目标线表被移除、其余数据完整（迁移可恢复）；链头单一且与
  ALEMBIC_HEAD 常量一致。
"""
import os
import subprocess
import sys
from pathlib import Path


def _run(script: str, tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[2]
    (tmp_path / "data").mkdir(exist_ok=True)
    (tmp_path / "backups").mkdir(exist_ok=True)
    env = {**os.environ, "EXAM_TRACKER_DIR": str(tmp_path / "data"),
           "EXAM_TRACKER_BACKUP_DIR": str(tmp_path / "backups"), "PYTHONPATH": str(root)}
    result = subprocess.run([sys.executable, "-c", script], cwd=root, env=env,
                            capture_output=True, text=True, timeout=300)
    assert result.returncode == 0, result.stdout + result.stderr


SEED_0022 = r'''
from sqlalchemy import text
from app.db.schema import ensure_app_schema, _alembic_config
from app.db.models import engine
from alembic import command

ensure_app_schema()
cfg = _alembic_config()
command.downgrade(cfg, "0022")
with engine.begin() as c:
    # 旧结构（0022 及以前）数据：学年 + 身份 + 成绩行
    c.execute(text("INSERT INTO academic_year(id,name,start_date,end_date) VALUES(1,'合成B4学年','2030-09-01','2031-08-31')"))
    c.execute(text("INSERT INTO teaching_class(id,academic_year_id,grade,subject,label,sort_order) VALUES(1,1,2,'物理','合成教学班',0)"))
    c.execute(text("INSERT INTO ws_student_identity(id,data_domain,display_name) VALUES(1,'teaching','合成B4学生')"))
    c.execute(text("INSERT INTO score_fact(data_domain,academic_year_id,exam_name,exam_date,class_ref_id,identity_id,subject,total_type,subject_key,total_key,score,grade_score,source,data_revision,exam_date_precision,field_sources) VALUES('teaching',1,'合成B4考试','2030-11-01',1,1,'物理','', '', '',91.0,66.0,'synthetic',1,'day','{}')"))
    tables = ["academic_year", "teaching_class", "ws_student_identity", "score_fact"]
    columns = {t: [r[1] for r in c.execute(text("PRAGMA table_info(" + t + ")"))] for t in tables}
    before = {t: c.execute(text("SELECT " + ",".join(columns[t]) + " FROM " + t + " ORDER BY id")).fetchall() for t in tables}

command.upgrade(cfg, "head")
with engine.connect() as c:
    # 单一 head 且与常量一致
    from app.db.schema import ALEMBIC_HEAD
    assert c.execute(text("SELECT COUNT(*) FROM alembic_version")).scalar() == 1
    assert c.execute(text("SELECT version_num FROM alembic_version")).scalar() == ALEMBIC_HEAD
    # 旧数据逐列不变
    for t in tables:
        assert c.execute(text("SELECT " + ",".join(columns[t]) + " FROM " + t + " ORDER BY id")).fetchall() == before[t], t
    # #34 的表/列与本单的表同时就位
    names = {r[0] for r in c.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))}
    assert "ws_attention_queue_action" in names
    assert "ws_goal_line" in names
    it_cols = {r[1] for r in c.execute(text("PRAGMA table_info(ws_intervention_target)"))}
    assert {"result_note", "classroom_evidence", "evidence_date", "outcome_status"} <= it_cols
    # 新表结构就绪：版本行可插入、约束生效
    c.execute(text("INSERT INTO ws_goal_line(id,lineage_key,version_no,data_domain,academic_year_id,subject,metric,line_value,band_width,direction,source,enabled,created_at) VALUES(1,'synthetic',1,'teaching',1,'物理','grade_score',61.0,3.0,'higher_better','school',1,'2030-11-01 00:00:00')"))
    row = c.execute(text("SELECT lineage_key,version_no,metric,line_value,band_width,enabled FROM ws_goal_line WHERE id=1")).one()
    assert row == ("synthetic", 1, "grade_score", 61.0, 3.0, 1)
    assert c.execute(text("PRAGMA foreign_key_check")).fetchall() == []
    assert c.execute(text("PRAGMA integrity_check")).scalar() == "ok"

command.downgrade(cfg, "0022")
with engine.connect() as c:
    names = {r[0] for r in c.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))}
    assert "ws_goal_line" not in names
    assert "ws_attention_queue_action" not in names
    for t in tables:
        assert c.execute(text("SELECT " + ",".join(columns[t]) + " FROM " + t + " ORDER BY id")).fetchall() == before[t], t
    assert c.execute(text("PRAGMA foreign_key_check")).fetchall() == []

command.upgrade(cfg, "head")
'''

SEED_0023 = r'''
from sqlalchemy import text
from app.db.schema import ensure_app_schema, _alembic_config
from app.db.models import engine
from alembic import command

ensure_app_schema()
cfg = _alembic_config()
command.downgrade(cfg, "0023")
with engine.begin() as c:
    # 已含 #34 的 0023 库：插入 ws_attention_queue_action 一条既有记录
    c.execute(text("INSERT INTO academic_year(id,name,start_date,end_date) VALUES(1,'合成B4学年','2030-09-01','2031-08-31')"))
    c.execute(text("INSERT INTO ws_student_identity(id,data_domain,display_name) VALUES(1,'teaching','合成B4学生')"))
    c.execute(text("INSERT INTO ws_attention_queue_action(id,data_domain,academic_year_id,person_id,action_type,reason,active,created_at,updated_at) VALUES(1,'teaching',1,1,'manual_add','合成队列动作',1,'2030-11-01 00:00:00','2030-11-01 00:00:00')"))
    tables = ["academic_year", "ws_student_identity", "ws_attention_queue_action"]
    columns = {t: [r[1] for r in c.execute(text("PRAGMA table_info(" + t + ")"))] for t in tables}
    before = {t: c.execute(text("SELECT " + ",".join(columns[t]) + " FROM " + t + " ORDER BY id")).fetchall() for t in tables}

command.upgrade(cfg, "head")
with engine.connect() as c:
    from app.db.schema import ALEMBIC_HEAD
    assert c.execute(text("SELECT COUNT(*) FROM alembic_version")).scalar() == 1
    assert c.execute(text("SELECT version_num FROM alembic_version")).scalar() == ALEMBIC_HEAD
    # #34 已有记录逐列不变，目标线表就位
    for t in tables:
        assert c.execute(text("SELECT " + ",".join(columns[t]) + " FROM " + t + " ORDER BY id")).fetchall() == before[t], t
    assert c.execute(text("SELECT COUNT(*) FROM ws_goal_line")).scalar() == 0

command.downgrade(cfg, "0023")
with engine.connect() as c:
    names = {r[0] for r in c.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))}
    assert "ws_goal_line" not in names
    for t in tables:
        assert c.execute(text("SELECT " + ",".join(columns[t]) + " FROM " + t + " ORDER BY id")).fetchall() == before[t], t
    assert c.execute(text("PRAGMA foreign_key_check")).fetchall() == []

command.upgrade(cfg, "head")
'''


def test_goal_line_upgrade_from_0022_preserves_old_data_and_rolls_back(tmp_path):
    _run(SEED_0022, tmp_path)


def test_goal_line_upgrade_from_0023_with_b3_tables(tmp_path):
    _run(SEED_0023, tmp_path)
