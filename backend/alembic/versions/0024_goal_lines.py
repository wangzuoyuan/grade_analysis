"""Optional goal lines (B4 / #11): append-only version rows.

顺延为 0024：0023 已被 #34（B3 attention queue & target evidence）占用。
"""
import sqlalchemy as sa
from alembic import op

revision = "0024"
down_revision = "0023"
branch_labels = depends_on = None


def upgrade():
    op.create_table(
        "ws_goal_line",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("lineage_key", sa.String(64), nullable=False),
        sa.Column("version_no", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("data_domain", sa.String(16), nullable=False),
        sa.Column("academic_year_id", sa.Integer(),
                  sa.ForeignKey("academic_year.id"), nullable=True),
        sa.Column("subject", sa.String(32), nullable=True),
        sa.Column("metric", sa.String(16), nullable=False),
        sa.Column("line_value", sa.Float(), nullable=False),
        sa.Column("band_width", sa.Float(), nullable=False, server_default="0"),
        sa.Column("direction", sa.String(16), nullable=False),
        sa.Column("source", sa.String(16), nullable=False, server_default="teacher"),
        sa.Column("source_note", sa.String(200), nullable=True),
        sa.Column("grade", sa.Integer(), nullable=True),
        sa.Column("class_ids", sa.JSON(), nullable=True),
        sa.Column("valid_from", sa.Date(), nullable=True),
        sa.Column("valid_to", sa.Date(), nullable=True),
        sa.Column("enabled", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint("data_domain IN ('homeroom', 'teaching')",
                           name="ck_goal_line_domain"),
        sa.CheckConstraint("metric IN ('grade_score', 'percent_rank', 'raw_score')",
                           name="ck_goal_line_metric"),
        sa.CheckConstraint("direction IN ('higher_better', 'lower_better')",
                           name="ck_goal_line_direction"),
        sa.CheckConstraint("source IN ('school', 'teacher')",
                           name="ck_goal_line_source"),
        sa.CheckConstraint("enabled IN (0, 1)", name="ck_goal_line_enabled"),
        sa.UniqueConstraint("lineage_key", "version_no", name="uq_goal_line_version"),
    )
    op.create_index(
        "idx_goal_line_scope", "ws_goal_line",
        ["data_domain", "academic_year_id", "subject", "metric"],
    )


def downgrade():
    op.drop_index("idx_goal_line_scope", table_name="ws_goal_line")
    op.drop_table("ws_goal_line")
