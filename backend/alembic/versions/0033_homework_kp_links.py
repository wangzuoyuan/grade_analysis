"""Homework <-> knowledge point links (E3 / #26).

纯增量迁移（0032 → 0033），紧接 E2 (#25) 的 0032_homework_correction_snapshots：
- `homework_assignment.source_paper_version_id` 与索引 `idx_homework_assignment_source_paper`
  已由 0032 创建与持有，本迁移不重复创建，降级回 0032 时亦严禁删除共享列或 E2 表；
- 新增 `ws_homework_kp_link`（批次 ↔ 标准知识点关联，同批次同考点唯一去重）；
- 新增 `ws_paper_homework_exclusion`（按本场试卷排除已确认的复用关联，不影响历史场次）；
- 新增 `ws_homework_kp_link_log`（关联确认/修改/忽略/撤销/本场排除审计日志）。
"""
import sqlalchemy as sa
from alembic import op

revision = "0033"
down_revision = "0032"
branch_labels = depends_on = None


def _has_table(conn, table: str) -> bool:
    return (
        conn.exec_driver_sql(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        is not None
    )


def _has_index(conn, index: str) -> bool:
    return (
        conn.exec_driver_sql(
            "SELECT 1 FROM sqlite_master WHERE type='index' AND name=?", (index,)
        ).fetchone()
        is not None
    )


def upgrade():
    conn = op.get_bind()

    if not _has_table(conn, "ws_homework_kp_link"):
        op.create_table(
            "ws_homework_kp_link",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "assignment_id",
                sa.Integer(),
                sa.ForeignKey("homework_assignment.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "kp_id",
                sa.Integer(),
                sa.ForeignKey("ws_knowledge_point.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("subject", sa.String(32), nullable=False),
            sa.Column("confirm_state", sa.String(16), nullable=False, server_default="suggested"),
            sa.Column("source", sa.String(24), nullable=False, server_default="teacher"),
            sa.Column(
                "suggested_for_paper_version_id",
                sa.Integer(),
                sa.ForeignKey("ws_paper_version.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("evidence_excerpt", sa.Text(), nullable=True),
            sa.Column("reason", sa.Text(), nullable=True),
            sa.Column("matched_questions_json", sa.JSON(), nullable=True),
            sa.Column("material_excerpt", sa.Text(), nullable=True),
            sa.Column("confirmed_by", sa.Integer(), nullable=True),
            sa.Column("confirmed_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=True),
            sa.CheckConstraint(
                "confirm_state IN ('suggested', 'confirmed', 'ignored', 'revoked')",
                name="ck_hw_kp_link_confirm_state",
            ),
            sa.CheckConstraint(
                "source IN ('teacher', 'ai', 'paper_reuse')",
                name="ck_hw_kp_link_source",
            ),
            sa.UniqueConstraint("assignment_id", "kp_id", name="uq_hw_kp_link_pair"),
        )
    if not _has_index(conn, "idx_hw_kp_link_assignment"):
        op.create_index(
            "idx_hw_kp_link_assignment",
            "ws_homework_kp_link",
            ["assignment_id", "confirm_state"],
        )
    if not _has_index(conn, "idx_hw_kp_link_kp"):
        op.create_index(
            "idx_hw_kp_link_kp",
            "ws_homework_kp_link",
            ["kp_id", "confirm_state"],
        )
    if not _has_index(conn, "idx_hw_kp_link_subject"):
        op.create_index(
            "idx_hw_kp_link_subject",
            "ws_homework_kp_link",
            ["subject", "confirm_state"],
        )

    if not _has_table(conn, "ws_paper_homework_exclusion"):
        op.create_table(
            "ws_paper_homework_exclusion",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "paper_version_id",
                sa.Integer(),
                sa.ForeignKey("ws_paper_version.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "assignment_id",
                sa.Integer(),
                sa.ForeignKey("homework_assignment.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "kp_id",
                sa.Integer(),
                sa.ForeignKey("ws_knowledge_point.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("reason", sa.Text(), nullable=True),
            sa.Column("created_by", sa.Integer(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=True),
            sa.UniqueConstraint(
                "paper_version_id", "assignment_id", "kp_id", name="uq_paper_hw_kp_excl"
            ),
        )
    if not _has_index(conn, "idx_paper_hw_excl_paper"):
        op.create_index(
            "idx_paper_hw_excl_paper",
            "ws_paper_homework_exclusion",
            ["paper_version_id"],
        )

    if not _has_table(conn, "ws_homework_kp_link_log"):
        op.create_table(
            "ws_homework_kp_link_log",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "assignment_id",
                sa.Integer(),
                sa.ForeignKey("homework_assignment.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "kp_id",
                sa.Integer(),
                sa.ForeignKey("ws_knowledge_point.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "paper_version_id",
                sa.Integer(),
                sa.ForeignKey("ws_paper_version.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("action", sa.String(32), nullable=False),
            sa.Column("actor_teacher_id", sa.Integer(), nullable=True),
            sa.Column("detail_json", sa.JSON(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=True),
        )
    if not _has_index(conn, "idx_hw_kp_log_assignment"):
        op.create_index(
            "idx_hw_kp_log_assignment",
            "ws_homework_kp_link_log",
            ["assignment_id", "created_at"],
        )


def downgrade():
    # 仅移除 E3 新增三表，严格保留 0032 持有的 source_paper_version_id 共享列及 E2 数据
    conn = op.get_bind()

    if _has_table(conn, "ws_homework_kp_link_log"):
        op.drop_table("ws_homework_kp_link_log")
    if _has_table(conn, "ws_paper_homework_exclusion"):
        op.drop_table("ws_paper_homework_exclusion")
    if _has_table(conn, "ws_homework_kp_link"):
        op.drop_table("ws_homework_kp_link")
