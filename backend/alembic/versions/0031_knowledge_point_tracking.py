"""Knowledge point catalog, aliases, item links & revision log (D7 / #23).

纯增量建表迁移（0030 → 0031），不修改任何既有表结构或历史数据：
- ws_knowledge_point：标准知识点目录（稳定 kp_code、标准名、学科域、消歧说明、合并指向）
- ws_knowledge_point_alias：同义词别名与建议/确认状态
- ws_paper_item_kp_link：试卷计分项 ↔ 标准知识点主/辅关联（模型仅建议，人工确认后生效）
- ws_kp_revision_log：目录变更、合并与绑定确认的可追溯审计日志
"""
import sqlalchemy as sa
from alembic import op

revision = "0031"
down_revision = "0030"
branch_labels = depends_on = None


def upgrade():
    op.create_table(
        "ws_knowledge_point",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("subject", sa.String(32), nullable=False),
        sa.Column("kp_code", sa.String(64), nullable=False),
        sa.Column("canonical_name", sa.String(128), nullable=False),
        sa.Column("domain", sa.String(64), nullable=True),
        sa.Column("disambiguation_note", sa.Text(), nullable=True),
        sa.Column("status", sa.String(16), nullable=False, server_default="active"),
        sa.Column(
            "merged_into_id",
            sa.Integer(),
            sa.ForeignKey("ws_knowledge_point.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("revision_no", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint("status IN ('active', 'merged', 'archived')", name="ck_kp_status"),
        sa.UniqueConstraint("subject", "kp_code", name="uq_kp_subject_code"),
    )
    op.create_index("idx_kp_subject_status", "ws_knowledge_point", ["subject", "status"])

    op.create_table(
        "ws_knowledge_point_alias",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "kp_id",
            sa.Integer(),
            sa.ForeignKey("ws_knowledge_point.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("subject", sa.String(32), nullable=False),
        sa.Column("alias_text", sa.String(128), nullable=False),
        sa.Column("normalized_alias", sa.String(128), nullable=False),
        sa.Column("source", sa.String(16), nullable=False, server_default="teacher"),
        sa.Column("confirm_state", sa.String(16), nullable=False, server_default="confirmed"),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint(
            "confirm_state IN ('suggested', 'confirmed')",
            name="ck_kp_alias_confirm_state",
        ),
        sa.UniqueConstraint("kp_id", "normalized_alias", name="uq_kp_alias_per_kp"),
    )
    op.create_index(
        "idx_kp_alias_lookup", "ws_knowledge_point_alias", ["subject", "normalized_alias"]
    )

    op.create_table(
        "ws_paper_item_kp_link",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "paper_version_id",
            sa.Integer(),
            sa.ForeignKey("ws_paper_version.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "scoring_item_id",
            sa.Integer(),
            sa.ForeignKey("ws_paper_scoring_item.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "kp_id",
            sa.Integer(),
            sa.ForeignKey("ws_knowledge_point.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("confirm_state", sa.String(16), nullable=False, server_default="suggested"),
        sa.Column("source", sa.String(24), nullable=False, server_default="teacher"),
        sa.Column("raw_label", sa.String(128), nullable=True),
        sa.Column("cognitive_action", sa.String(64), nullable=True),
        sa.Column("difficulty_evidence", sa.Text(), nullable=True),
        sa.Column("confirmed_by", sa.Integer(), nullable=True),
        sa.Column("confirmed_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint("role IN ('primary', 'secondary')", name="ck_item_kp_role"),
        sa.CheckConstraint(
            "confirm_state IN ('suggested', 'confirmed')",
            name="ck_item_kp_confirm_state",
        ),
        sa.UniqueConstraint("scoring_item_id", "kp_id", "role", name="uq_item_kp_role"),
    )
    op.create_index(
        "idx_item_kp_paper",
        "ws_paper_item_kp_link",
        ["paper_version_id", "role", "confirm_state"],
    )
    op.create_index(
        "idx_item_kp_kp",
        "ws_paper_item_kp_link",
        ["kp_id", "role", "confirm_state"],
    )

    op.create_table(
        "ws_kp_revision_log",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("subject", sa.String(32), nullable=False),
        sa.Column(
            "kp_id",
            sa.Integer(),
            sa.ForeignKey("ws_knowledge_point.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("action", sa.String(32), nullable=False),
        sa.Column("actor_teacher_id", sa.Integer(), nullable=True),
        sa.Column("detail_json", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
    )
    op.create_index("idx_kp_rev_kp", "ws_kp_revision_log", ["kp_id"])
    op.create_index("idx_kp_rev_subject", "ws_kp_revision_log", ["subject", "created_at"])


def downgrade():
    op.drop_index("idx_kp_rev_subject", table_name="ws_kp_revision_log")
    op.drop_index("idx_kp_rev_kp", table_name="ws_kp_revision_log")
    op.drop_table("ws_kp_revision_log")

    op.drop_index("idx_item_kp_kp", table_name="ws_paper_item_kp_link")
    op.drop_index("idx_item_kp_paper", table_name="ws_paper_item_kp_link")
    op.drop_table("ws_paper_item_kp_link")

    op.drop_index("idx_kp_alias_lookup", table_name="ws_knowledge_point_alias")
    op.drop_table("ws_knowledge_point_alias")

    op.drop_index("idx_kp_subject_status", table_name="ws_knowledge_point")
    op.drop_table("ws_knowledge_point")
