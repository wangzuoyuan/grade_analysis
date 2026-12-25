"""Persistent local item-score statistics cache table (D6 / #22).

在 D3（#19，0029_item_confirmation）之上纯增量新增 ws_paper_stats_cache 表，
用于按 (paper_version_id, scope_key) 缓存本地小题得分率计算结果；不触动任何
既有业务表或数据行，升级/降级幂等可逆。
"""
import sqlalchemy as sa
from alembic import op

revision = "0030"
down_revision = "0029"
branch_labels = depends_on = None


def upgrade():
    op.create_table(
        "ws_paper_stats_cache",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "paper_version_id",
            sa.Integer(),
            sa.ForeignKey("ws_paper_version.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("scope_key", sa.String(128), nullable=False),
        sa.Column("revision_counter", sa.Integer(), nullable=False),
        sa.Column("data_fingerprint", sa.String(64), nullable=False),
        sa.Column("payload_json", sa.JSON(), nullable=False),
        sa.Column("computed_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint(
            "paper_version_id",
            "scope_key",
            name="uq_paper_stats_cache_scope",
        ),
    )
    op.create_index(
        "idx_paper_stats_cache_version",
        "ws_paper_stats_cache",
        ["paper_version_id"],
    )


def downgrade():
    op.drop_index("idx_paper_stats_cache_version", table_name="ws_paper_stats_cache")
    op.drop_table("ws_paper_stats_cache")
