"""#25 (E2) 订正批次来源试卷元数据与逐人题单快照表。

- `homework_assignment` 新增可空/带默认值字段记录来源试卷、考试事件、订正模式、
  版本与数据指纹（供 E2 订正与 E3 #26 共用，旧批次完全不受影响，原表无需重建）。
- 新增 `ws_homework_correction_item`：逐人逐题冻结快照 + 独立逐题改对状态。
- 新增 `ws_homework_correction_revision`：快照修订历史（含原始范围与增删差异）。

升级幂等：重复 `upgrade head` 仅首次生效。
降级可逆：`downgrade 0031` 删除新增两表与索引，并通过 SQLite 官方临时名重建流程
安全移除新增列，同时保证 `homework_submission` 的 FK 字符串始终指向原表名并完成
`PRAGMA foreign_key_check` 校验。
"""

import sqlalchemy as sa
from alembic import op

revision = "0032"
down_revision = "0031"
branch_labels = None
depends_on = None

_HW_TABLE = "homework_assignment"
_HW_TMP = "homework_assignment_downgrade_0032"

_NEW_HW_COLUMNS = (
    ("source_paper_version_id", "INTEGER REFERENCES ws_paper_version(id) ON DELETE SET NULL"),
    ("source_exam_event_id", "INTEGER REFERENCES workspace_exam_event(id) ON DELETE SET NULL"),
    ("source_exam_name", "VARCHAR(128)"),
    ("source_exam_date", "DATE"),
    ("correction_mode", "VARCHAR(24)"),
    ("source_paper_revision", "INTEGER"),
    ("source_paper_version_no", "INTEGER"),
    ("source_paper_variant", "VARCHAR(64)"),
    ("source_data_fingerprint", "VARCHAR(64)"),
    ("source_unit_ids_json", "TEXT"),
    ("source_include_zero_loss", "INTEGER NOT NULL DEFAULT 0"),
)

_BASE_HW_COLUMNS = (
    "id, data_domain, class_ref_id, academic_year_id, subject, homework_type, "
    "content, source, assigned_date, due_date, batch_token, expected_members_json, "
    "revision, status, created_at, updated_at"
)


def _has_column(conn, table: str, column: str) -> bool:
    return (
        conn.exec_driver_sql(
            "SELECT 1 FROM pragma_table_info(?) WHERE name = ?", (table, column)
        ).fetchone()
        is not None
    )


def _has_table(conn, table: str) -> bool:
    return (
        conn.exec_driver_sql(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
        ).fetchone()
        is not None
    )


def upgrade():
    conn = op.get_bind()

    for col_name, col_ddl in _NEW_HW_COLUMNS:
        if not _has_column(conn, _HW_TABLE, col_name):
            conn.exec_driver_sql(f"ALTER TABLE {_HW_TABLE} ADD COLUMN {col_name} {col_ddl}")

    conn.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS idx_homework_assignment_source_paper "
        f"ON {_HW_TABLE} (source_paper_version_id)"
    )
    conn.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS idx_homework_assignment_source_exam "
        f"ON {_HW_TABLE} (source_exam_event_id)"
    )

    if not _has_table(conn, "ws_homework_correction_item"):
        op.create_table(
            "ws_homework_correction_item",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "assignment_id",
                sa.Integer(),
                sa.ForeignKey("homework_assignment.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "person_id",
                sa.Integer(),
                sa.ForeignKey("ws_student_identity.id"),
                nullable=False,
            ),
            sa.Column("unit_id", sa.String(128), nullable=False),
            sa.Column("unit_kind", sa.String(24), nullable=False, server_default="item"),
            sa.Column("item_id", sa.String(64), nullable=True),
            sa.Column("group_key", sa.String(64), nullable=True),
            sa.Column("label", sa.String(128), nullable=False),
            sa.Column("question_no", sa.String(32), nullable=True),
            sa.Column("sub_no", sa.String(32), nullable=True),
            sa.Column("paper_path", sa.String(128), nullable=True),
            sa.Column("page_label", sa.String(64), nullable=True),
            sa.Column("question_type", sa.String(32), nullable=True),
            sa.Column("scoring_mode", sa.String(24), nullable=True),
            sa.Column("member_labels_json", sa.JSON(), nullable=True),
            sa.Column("score_snapshot", sa.Float(), nullable=True),
            sa.Column("max_points_snapshot", sa.Float(), nullable=True),
            sa.Column("loss_snapshot", sa.Float(), nullable=True),
            sa.Column("category_snapshot", sa.String(24), nullable=True),
            sa.Column("status_snapshot", sa.String(32), nullable=True),
            sa.Column("status_label_snapshot", sa.String(32), nullable=True),
            sa.Column("raw_answer_snapshot", sa.Text(), nullable=True),
            sa.Column("reference_answer_snapshot", sa.Text(), nullable=True),
            sa.Column("primary_kp_snapshot", sa.String(128), nullable=True),
            sa.Column("secondary_kps_json", sa.JSON(), nullable=True),
            sa.Column("max_points_source_snapshot", sa.String(32), nullable=True),
            sa.Column("max_points_evidence_snapshot", sa.Text(), nullable=True),
            sa.Column("source_paper_revision", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("display_order", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("is_active", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("removed_at_revision", sa.Integer(), nullable=True),
            sa.Column("correction_status", sa.String(24), nullable=False, server_default="pending"),
            sa.Column("correction_note", sa.Text(), nullable=True),
            sa.Column("corrected_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=True),
            sa.CheckConstraint("is_active IN (0, 1)", name="ck_hw_corr_item_active"),
            sa.CheckConstraint(
                "correction_status IN ('pending', 'corrected', 'still_wrong')",
                name="ck_hw_corr_item_status",
            ),
            sa.UniqueConstraint(
                "assignment_id", "person_id", "unit_id", name="uq_hw_correction_item"
            ),
        )
        op.create_index(
            "idx_hw_corr_item_assign_person",
            "ws_homework_correction_item",
            ["assignment_id", "person_id", "is_active"],
        )

    if not _has_table(conn, "ws_homework_correction_revision"):
        op.create_table(
            "ws_homework_correction_revision",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "assignment_id",
                sa.Integer(),
                sa.ForeignKey("homework_assignment.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("snapshot_version", sa.Integer(), nullable=False),
            sa.Column("action", sa.String(24), nullable=False),
            sa.Column("source_paper_version_id", sa.Integer(), nullable=True),
            sa.Column("source_paper_revision", sa.Integer(), nullable=False),
            sa.Column("source_data_fingerprint", sa.String(64), nullable=True),
            sa.Column("expected_members_json", sa.Text(), nullable=False),
            sa.Column("diff_summary_json", sa.JSON(), nullable=True),
            sa.Column("snapshot_payload_json", sa.JSON(), nullable=False),
            sa.Column("actor_teacher_id", sa.Integer(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=True),
            sa.UniqueConstraint(
                "assignment_id", "snapshot_version", name="uq_hw_correction_rev"
            ),
        )
        op.create_index(
            "idx_hw_corr_rev_assign",
            "ws_homework_correction_revision",
            ["assignment_id"],
        )


def downgrade():
    conn = op.get_bind()

    if _has_table(conn, "ws_homework_correction_revision"):
        conn.exec_driver_sql("DROP INDEX IF EXISTS idx_hw_corr_rev_assign")
        conn.exec_driver_sql("DROP TABLE ws_homework_correction_revision")

    if _has_table(conn, "ws_homework_correction_item"):
        conn.exec_driver_sql("DROP INDEX IF EXISTS idx_hw_corr_item_assign_person")
        conn.exec_driver_sql("DROP TABLE ws_homework_correction_item")

    conn.exec_driver_sql("DROP INDEX IF EXISTS idx_homework_assignment_source_paper")
    conn.exec_driver_sql("DROP INDEX IF EXISTS idx_homework_assignment_source_exam")

    if any(_has_column(conn, _HW_TABLE, col) for col, _ddl in _NEW_HW_COLUMNS):
        if conn.connection.driver_connection.in_transaction:
            conn.exec_driver_sql("COMMIT")
        conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
        conn.exec_driver_sql(f"DROP TABLE IF EXISTS {_HW_TMP}")
        conn.exec_driver_sql(
            f"""
            CREATE TABLE {_HW_TMP} (
                id INTEGER NOT NULL PRIMARY KEY,
                data_domain VARCHAR(16) NOT NULL,
                class_ref_id INTEGER NOT NULL,
                academic_year_id INTEGER NOT NULL,
                subject VARCHAR(32) NOT NULL,
                homework_type VARCHAR(32),
                content TEXT,
                source VARCHAR(32) NOT NULL DEFAULT 'teacher',
                assigned_date DATE NOT NULL,
                due_date DATE,
                batch_token VARCHAR(64) NOT NULL,
                expected_members_json TEXT NOT NULL,
                revision INTEGER DEFAULT 1 NOT NULL,
                status VARCHAR(16) DEFAULT 'active' NOT NULL,
                created_at DATETIME,
                updated_at DATETIME,
                CONSTRAINT ck_homework_assignment_domain CHECK (data_domain IN ('homeroom', 'teaching')),
                CONSTRAINT ck_homework_assignment_status CHECK (status IN ('active', 'revoked')),
                UNIQUE (batch_token),
                FOREIGN KEY(academic_year_id) REFERENCES academic_year (id)
            )
            """
        )
        conn.exec_driver_sql(
            f"INSERT INTO {_HW_TMP} ({_BASE_HW_COLUMNS}) "
            f"SELECT {_BASE_HW_COLUMNS} FROM {_HW_TABLE}"
        )
        conn.exec_driver_sql(f"DROP TABLE {_HW_TABLE}")
        conn.exec_driver_sql(f"ALTER TABLE {_HW_TMP} RENAME TO {_HW_TABLE}")
        conn.exec_driver_sql(
            f"CREATE INDEX IF NOT EXISTS idx_homework_assignment_scope "
            f"ON {_HW_TABLE} (data_domain, class_ref_id)"
        )
        fk_errors = conn.exec_driver_sql(
            f"PRAGMA foreign_key_check({_HW_TABLE})"
        ).fetchall() + conn.exec_driver_sql(
            "PRAGMA foreign_key_check(homework_submission)"
        ).fetchall()
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
        if fk_errors:
            raise RuntimeError(
                f"0032 downgrade foreign_key_check failed: {fk_errors}"
            )
