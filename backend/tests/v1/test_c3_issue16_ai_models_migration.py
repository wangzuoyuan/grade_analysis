"""0024 -> 0026（ws_ai_model_connection / ws_ai_purpose_binding）旧库升级演练。

可升级、旧数据原样、可回退、单一 head。在独立临时 EXAM_TRACKER_DIR 中以
子进程运行 alembic（与部署同一路径），分别从 0023（直升路径）与 0024
（当前 main 链头，已含 #11 目标线的库升级路径）演练：

- 0023 → head：#11 的 ws_goal_line 与本单两张 AI 连接表同时就位，既有数据逐列不变；
- 0024 → head：仅追加本单两表，#11 已有记录逐列不变；
- 回退 0024：本单两表被移除、其余数据完整（迁移可恢复）；
- 链头单一且与 ALEMBIC_HEAD 常量一致。

编号说明：0025 已被并行 PR 占用（#38/#39/#43），本单顺延为 0026（审核
合并协调）；down_revision 暂指 0024，合入前随 rebase 顺延至实际 main 链头。
后续 #14（PR #43）迁移 0027 串到本单之后（0026→0027），链头演进见
test_single_head_matches_constant 的动态一致性断言。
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


SEED_0023 = r'''
from sqlalchemy import text
from app.db.schema import ensure_app_schema, _alembic_config
from app.db.models import engine
from alembic import command

ensure_app_schema()
cfg = _alembic_config()
command.downgrade(cfg, "0023")
with engine.begin() as c:
    # 旧结构（0023 及以前）数据：学年 + 身份 + 成绩行
    c.execute(text("INSERT INTO academic_year(id,name,start_date,end_date) VALUES(1,'合成C3学年','2030-09-01','2031-08-31')"))
    c.execute(text("INSERT INTO ws_student_identity(id,data_domain,display_name) VALUES(1,'teaching','合成C3学生')"))
    c.execute(text("INSERT INTO score_fact(data_domain,academic_year_id,exam_name,exam_date,class_ref_id,identity_id,subject,total_type,subject_key,total_key,score,grade_score,source,data_revision,exam_date_precision,field_sources) VALUES('teaching',1,'合成C3考试','2030-11-01',1,1,'物理','', '', '',91.0,66.0,'synthetic',1,'day','{}')"))
    tables = ["academic_year", "ws_student_identity", "score_fact"]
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
    # #11 的表与本单两张 AI 表同时就位
    names = {r[0] for r in c.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))}
    assert "ws_goal_line" in names
    assert "ws_ai_model_connection" in names
    assert "ws_ai_purpose_binding" in names
print("0023->head OK")
'''

SEED_0025 = r'''
from sqlalchemy import text
from app.db.schema import ensure_app_schema, _alembic_config
from app.db.models import engine
from alembic import command

ensure_app_schema()
cfg = _alembic_config()
command.downgrade(cfg, "0025")
with engine.begin() as c:
    # 现有 0025 库：#11 目标线 + #13 预警反馈/漏报抽查记录（逐列核对升级前后不变）
    c.execute(text("INSERT INTO ws_goal_line(lineage_key,version_no,data_domain,metric,line_value,band_width,direction,source,enabled) VALUES('synthetic-c3',1,'teaching','raw_score',90.0,2,'higher_better','teacher',1)"))
    before_goal = c.execute(text("SELECT id,lineage_key,version_no,data_domain,metric,line_value,band_width,direction,source,enabled FROM ws_goal_line ORDER BY id")).fetchall()
    c.execute(text("INSERT INTO academic_year(id,name,start_date,end_date) VALUES(1,'合成C3学年','2030-09-01','2031-08-31')"))
    c.execute(text("INSERT INTO ws_student_identity(id,data_domain,display_name) VALUES(1,'homeroom','合成C3学生')"))
    c.execute(text("INSERT INTO ws_alert_feedback(id,data_domain,academic_year_id,subject_key,person_id,alert_key,alert_kind,rules_version,feedback,version_no,active) VALUES(1,'homeroom',1,'',1,'k1','score_decline','v1','helpful',1,1)"))
    before_feedback = c.execute(text("SELECT id,data_domain,academic_year_id,subject_key,person_id,alert_key,alert_kind,rules_version,feedback,version_no,active FROM ws_alert_feedback ORDER BY id")).fetchall()
    c.execute(text("INSERT INTO ws_missed_alert_sample(id,data_domain,academic_year_id,subject_key,person_id,batch_id,check_status) VALUES(1,'homeroom',1,'',1,'b1','pending')"))
    before_sample = c.execute(text("SELECT id,data_domain,academic_year_id,subject_key,person_id,batch_id,check_status FROM ws_missed_alert_sample ORDER BY id")).fetchall()

# 0025 -> head：仅追加本单两表
command.upgrade(cfg, "head")
with engine.begin() as c:
    from app.db.schema import ALEMBIC_HEAD
    assert c.execute(text("SELECT COUNT(*) FROM alembic_version")).scalar() == 1
    assert c.execute(text("SELECT version_num FROM alembic_version")).scalar() == ALEMBIC_HEAD
    # #11/#13 记录逐列不变（预警数据保留）
    assert c.execute(text("SELECT id,lineage_key,version_no,data_domain,metric,line_value,band_width,direction,source,enabled FROM ws_goal_line ORDER BY id")).fetchall() == before_goal
    assert c.execute(text("SELECT id,data_domain,academic_year_id,subject_key,person_id,alert_key,alert_kind,rules_version,feedback,version_no,active FROM ws_alert_feedback ORDER BY id")).fetchall() == before_feedback
    assert c.execute(text("SELECT id,data_domain,academic_year_id,subject_key,person_id,batch_id,check_status FROM ws_missed_alert_sample ORDER BY id")).fetchall() == before_sample
    # 本单两表可用且可写：连接 + 用途绑定（含 FK 约束生效）
    c.execute(text("INSERT INTO ws_ai_model_connection(id,name,provider,base_url,api_key,model,max_tokens,enabled) VALUES(1,'合成连接','anthropic','https://gw.example','sk-synthetic','claude-synthetic',16384,1)"))
    c.execute(text("INSERT INTO ws_ai_purpose_binding(purpose,connection_id) VALUES('chat',1)"))
    assert c.execute(text("SELECT COUNT(*) FROM ws_ai_purpose_binding WHERE purpose='chat' AND connection_id=1")).scalar() == 1

# 回退演练：head -> 0025，本单两表移除、其余数据完整（迁移可恢复）
command.downgrade(cfg, "0025")
with engine.connect() as c:
    names = {r[0] for r in c.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))}
    assert "ws_ai_model_connection" not in names
    assert "ws_ai_purpose_binding" not in names
    assert "ws_goal_line" in names
    assert "ws_alert_feedback" in names
    assert "ws_missed_alert_sample" in names
    assert c.execute(text("SELECT COUNT(*) FROM ws_goal_line")).scalar() == 1
    assert c.execute(text("SELECT COUNT(*) FROM ws_alert_feedback")).scalar() == 1
    assert c.execute(text("SELECT COUNT(*) FROM ws_missed_alert_sample")).scalar() == 1
    assert c.execute(text("SELECT COUNT(*) FROM ws_student_identity")).scalar() == 1
    assert c.execute(text("SELECT COUNT(*) FROM academic_year")).scalar() == 1
print("0025->head->0025 OK")
'''


def test_upgrade_from_0023_to_head(tmp_path):
    _run(SEED_0023, tmp_path)


def test_upgrade_from_0025_and_rollback(tmp_path):
    _run(SEED_0025, tmp_path)


def test_single_head_matches_constant():
    """迁移链单一 head，且与 ALEMBIC_HEAD 内置常量一致（漂移防御）。

    #14（PR #43）迁移 0027 串入后链头演进为 0027：head 与常量的一致性
    断言改为动态比对（后续链头演进不再破本测试），具体值断言兜底防常量
    意外漂移。"""
    from pathlib import Path

    from alembic.config import Config
    from alembic.script import ScriptDirectory

    from app.db.schema import ALEMBIC_HEAD

    root = Path(__file__).resolve().parents[2]
    cfg = Config(str(root / "alembic.ini"))
    cfg.set_main_option("script_location", str(root / "alembic"))
    heads = ScriptDirectory.from_config(cfg).get_heads()
    assert heads == [ALEMBIC_HEAD], heads
    assert ALEMBIC_HEAD == "0032"
