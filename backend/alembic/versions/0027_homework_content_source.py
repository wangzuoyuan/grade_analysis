"""#14 作业按内容与批次录入：homework_assignment 增加 content/source，
homework_type 解除 NOT NULL（废弃为兼容列，仅历史批次保留旧分类值）。

SQLite 解除 NOT NULL 无法原地 ALTER：本迁移按 SQLite 官方重建流程执行——
先建临时名新结构表、搬数据、DROP 旧表、RENAME 回原表名。全程引用方
（homework_submission）的 FK 定义字符串始终指向原表名 "homework_assignment"：
DROP 后短暂悬空、RENAME 后重新命中新表，不用 RENAME 旧表（3.25+ 会改写
引用方 FK 字符串致其悬空）。foreign_keys=OFF 保证 DROP 被引用表可行，
收尾对作业两表 foreign_key_check 校验完整性。旧数据逐列原样搬运：
homework_type 保留原值（content=NULL → 读取时作历史说明回退），新增列
content=NULL、source='teacher'（列默认值自动填充），收交人数与逐人状态
不动。

升级幂等：重复 upgrade 仅首次改结构，其余 no-op；downgrade 先把
homework_type 为 NULL 的行按 content 前 32 字符回填（无内容回填
'legacy'），再恢复 NOT NULL 结构，保证可逆。"""

import sqlalchemy as sa  # noqa: F401（与迁移链其他文件保持一致的导入形态）
from alembic import op

revision = "0027"
# 0025 = #38（B6 预警反馈，已合入 main）；0026 = #41（AI 模型连接，未合）。
# 合并前始终串到最新 main head：若 0026 先于本 PR 合入，此处将再次串联。
down_revision = "0025"
branch_labels = None
depends_on = None

_TABLE = "homework_assignment"
_NEW_TABLE = "homework_assignment_new_0027"

# 0003 期既有列（重建表数据搬运共用；不含 0027 新增的 content/source）
_COPY_COLUMNS = (
    "id, data_domain, class_ref_id, academic_year_id, subject, homework_type, "
    "assigned_date, due_date, batch_token, expected_members_json, revision, "
    "status, created_at, updated_at"
)

_CHECKS = (
    "CONSTRAINT ck_homework_assignment_domain CHECK (data_domain IN ('homeroom', 'teaching')),\n"
    "            CONSTRAINT ck_homework_assignment_status CHECK (status IN ('active', 'revoked'))"
)


def _table_ddl(table: str, with_new_columns: bool) -> str:
    """homework_assignment 建表 DDL（与 0003 同构 + 0027 变化列）。

    with_new_columns=False 用于 downgrade：恢复 homework_type NOT NULL、
    去掉 content/source，与 0024 期结构一致（约束、唯一键同名）。"""
    homework_type_col = (
        "homework_type VARCHAR(32),"
        if with_new_columns
        else "homework_type VARCHAR(32) NOT NULL,"
    )
    new_columns = (
        "content TEXT,\n            source VARCHAR(32) NOT NULL DEFAULT 'teacher',"
        if with_new_columns
        else ""
    )
    return f"""
        CREATE TABLE {table} (
            id INTEGER NOT NULL PRIMARY KEY,
            data_domain VARCHAR(16) NOT NULL,
            class_ref_id INTEGER NOT NULL,
            academic_year_id INTEGER NOT NULL,
            subject VARCHAR(32) NOT NULL,
            {homework_type_col}
            {new_columns}
            assigned_date DATE NOT NULL,
            due_date DATE,
            batch_token VARCHAR(64) NOT NULL,
            expected_members_json TEXT NOT NULL,
            revision INTEGER DEFAULT 1 NOT NULL,
            status VARCHAR(16) DEFAULT 'active' NOT NULL,
            created_at DATETIME,
            updated_at DATETIME,
            {_CHECKS},
            UNIQUE (batch_token)
        )
    """


def _has_column(conn, table: str, column: str):
    return conn.exec_driver_sql(
        "SELECT 1 FROM pragma_table_info(?) WHERE name = ?", (table, column)
    ).fetchone()


def _rebuild(conn, with_new_columns: bool) -> None:
    """官方重建流程：建临时名新表 → 搬数据 → DROP 旧表 → RENAME 回原名 →
    重建作用域索引。引用方 FK 字符串全程指向原表名（见模块 docstring）。

    DROP 被引用表需要 foreign_keys=OFF 放行，而该 PRAGMA 在事务内是 no-op
    （downgrade 的回填 UPDATE 已开事务）：先显式 COMMIT 提交 pending 写入，
    在事务外设置 OFF 后再做重建 DDL（pysqlite legacy 模式下 DDL 隐式提交，
    INSERT 重新开的事务继续保持连接级 OFF 状态）。"""
    if conn.connection.driver_connection.in_transaction:
        conn.exec_driver_sql("COMMIT")
    conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
    conn.exec_driver_sql(_table_ddl(_NEW_TABLE, with_new_columns))
    conn.exec_driver_sql(
        f"INSERT INTO {_NEW_TABLE} ({_COPY_COLUMNS}) "
        f"SELECT {_COPY_COLUMNS} FROM {_TABLE}"
    )
    conn.exec_driver_sql(f"DROP TABLE {_TABLE}")
    conn.exec_driver_sql(f"ALTER TABLE {_NEW_TABLE} RENAME TO {_TABLE}")
    conn.exec_driver_sql(
        "CREATE INDEX idx_homework_assignment_scope "
        f"ON {_TABLE} (data_domain, class_ref_id)"
    )


def _verify_foreign_keys(conn) -> None:
    # 只校验作业两表（本迁移重建/受影响的范围）：全库校验会把与本次改动
    # 无关的既有脏数据一并报出，阻塞升级（production 数据库以 0027 前口径
    # 落库的孤儿行不该由本迁移负责）。
    broken: list = []
    for table in (_TABLE, "homework_submission"):
        broken.extend(
            conn.exec_driver_sql(f"PRAGMA foreign_key_check({table})").fetchall()
        )
    if broken:
        raise RuntimeError("homework content migration would break foreign keys")


def upgrade() -> None:
    conn = op.get_bind()
    if _has_column(conn, _TABLE, "content"):
        return  # 幂等：重复 upgrade no-op

    _rebuild(conn, with_new_columns=True)
    _verify_foreign_keys(conn)
    conn.exec_driver_sql("PRAGMA foreign_keys=ON")


def downgrade() -> None:
    conn = op.get_bind()
    if not _has_column(conn, _TABLE, "content"):
        return  # 幂等：重复 downgrade no-op

    # homework_type 恢复 NOT NULL 前，先给 NULL 行回填非空值：content 前
    # 32 字符（列宽），无内容回填 'legacy'（前端已有历史批次展示兜底）。
    conn.exec_driver_sql(
        f"UPDATE {_TABLE} SET homework_type = CASE "
        "WHEN content IS NOT NULL AND TRIM(content) != '' "
        "THEN SUBSTR(TRIM(content), 1, 32) ELSE 'legacy' END "
        "WHERE homework_type IS NULL"
    )
    _rebuild(conn, with_new_columns=False)
    _verify_foreign_keys(conn)
    conn.exec_driver_sql("PRAGMA foreign_keys=ON")
