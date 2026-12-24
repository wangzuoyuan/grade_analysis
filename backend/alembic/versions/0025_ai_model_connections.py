"""AI model connections & purpose bindings (C3 / #16).

顺延为 0025：0024 已被 #11（goal lines）占用。新增两张纯追加表：
- ws_ai_model_connection：多模型连接（协议/地址/密钥/模型名/启用/能力实测）；
- ws_ai_purpose_binding：用途（chat/paper_parse/homework_link/report）→ 连接绑定。
均为全新表，不改动既有表；旧库升级后既有数据逐列不变。
"""
import sqlalchemy as sa
from alembic import op

revision = "0025"
down_revision = "0024"
branch_labels = depends_on = None


def upgrade():
    op.create_table(
        "ws_ai_model_connection",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("provider", sa.String(16), nullable=False),
        sa.Column("base_url", sa.String(255), nullable=False, server_default=""),
        sa.Column("api_key", sa.String(512), nullable=False, server_default=""),
        sa.Column("model", sa.String(128), nullable=False),
        sa.Column("max_tokens", sa.Integer(), nullable=True),
        sa.Column("enabled", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("abilities_json", sa.JSON(), nullable=True),
        sa.Column("remark", sa.String(200), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint(
            "provider IN ('anthropic', 'openai')", name="ck_ai_conn_provider"
        ),
        sa.CheckConstraint("enabled IN (0, 1)", name="ck_ai_conn_enabled"),
        sa.UniqueConstraint("name", name="uq_ai_conn_name"),
    )
    op.create_table(
        "ws_ai_purpose_binding",
        sa.Column("purpose", sa.String(32), primary_key=True),
        sa.Column(
            "connection_id",
            sa.Integer(),
            sa.ForeignKey("ws_ai_model_connection.id"),
            nullable=True,
        ),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint(
            "purpose IN ('chat', 'paper_parse', 'homework_link', 'report')",
            name="ck_ai_purpose",
        ),
    )


def downgrade():
    op.drop_table("ws_ai_purpose_binding")
    op.drop_table("ws_ai_model_connection")
