"""Item confirmation & revision fields for per-paper storage (D3 / #19).

在 D2（#18，0028_paper_item_scores）的按卷存储之上，为题目核对与人工确认
追加列；均为可空列或带常量默认值，SQLite 直接 ADD COLUMN，不重建表、不
改写任何既有值（旧库升级后旧行字段为 NULL / 默认，语义不变）。

- ws_paper_version：全卷总分来源/证据、整卷修订计数器（乐观锁）、统计脏标记
- ws_paper_scoring_item：题型、参考答案及证据来源、确认序号/人/时间、未裁定冲突
- ws_paper_item_group：组满分来源/证据与确认序号/人/时间
"""
import sqlalchemy as sa
from alembic import op

revision = "0029"
down_revision = "0028"
branch_labels = depends_on = None


def upgrade():
    op.add_column("ws_paper_version", sa.Column("paper_max_source", sa.String(32), nullable=True))
    op.add_column("ws_paper_version", sa.Column("paper_max_evidence", sa.Text(), nullable=True))
    # 每次确认/修订/撤销 +1；客户端提交 base_revision 必须与当前值一致（防错版本/并发）
    op.add_column(
        "ws_paper_version",
        sa.Column("revision_counter", sa.Integer(), nullable=False, server_default="1"),
    )
    # 已确认数据被修订后置 1，通知统计（#22/D6）刷新；刷新后由消费方清 0
    op.add_column(
        "ws_paper_version",
        sa.Column("stats_stale", sa.Integer(), nullable=False, server_default="0"),
    )

    op.add_column("ws_paper_scoring_item", sa.Column("question_type", sa.String(32), nullable=True))
    # 特殊计分：全卷合计只取 regular；旧行按 server_default 视为必做，语义不变
    op.add_column(
        "ws_paper_scoring_item",
        sa.Column("scoring_mode", sa.String(16), nullable=False, server_default="regular"),
    )
    op.add_column("ws_paper_scoring_item", sa.Column("reference_answer", sa.Text(), nullable=True))
    op.add_column("ws_paper_scoring_item", sa.Column("answer_evidence", sa.Text(), nullable=True))
    op.add_column("ws_paper_scoring_item", sa.Column("answer_source", sa.String(32), nullable=True))
    # 0=未确认；每次确认 +1（修订保留来源与版本，历史见 ws_paper_revision_log）
    op.add_column(
        "ws_paper_scoring_item",
        sa.Column("confirm_seq", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column("ws_paper_scoring_item", sa.Column("confirmed_by", sa.Integer(), nullable=True))
    op.add_column("ws_paper_scoring_item", sa.Column("confirmed_at", sa.DateTime(), nullable=True))
    # 未裁定的冲突（如实得分超满分：候选满分 vs 观察最高分两处值），JSON 数组
    op.add_column("ws_paper_scoring_item", sa.Column("conflict_json", sa.JSON(), nullable=True))

    op.add_column("ws_paper_item_group", sa.Column("max_points_source", sa.String(32), nullable=True))
    op.add_column("ws_paper_item_group", sa.Column("max_points_evidence", sa.Text(), nullable=True))
    op.add_column(
        "ws_paper_item_group",
        sa.Column("confirm_seq", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column("ws_paper_item_group", sa.Column("confirmed_by", sa.Integer(), nullable=True))
    op.add_column("ws_paper_item_group", sa.Column("confirmed_at", sa.DateTime(), nullable=True))


def downgrade():
    op.drop_column("ws_paper_item_group", "confirmed_at")
    op.drop_column("ws_paper_item_group", "confirmed_by")
    op.drop_column("ws_paper_item_group", "confirm_seq")
    op.drop_column("ws_paper_item_group", "max_points_evidence")
    op.drop_column("ws_paper_item_group", "max_points_source")
    op.drop_column("ws_paper_scoring_item", "conflict_json")
    op.drop_column("ws_paper_scoring_item", "scoring_mode")
    op.drop_column("ws_paper_scoring_item", "confirmed_at")
    op.drop_column("ws_paper_scoring_item", "confirmed_by")
    op.drop_column("ws_paper_scoring_item", "confirm_seq")
    op.drop_column("ws_paper_scoring_item", "answer_source")
    op.drop_column("ws_paper_scoring_item", "answer_evidence")
    op.drop_column("ws_paper_scoring_item", "reference_answer")
    op.drop_column("ws_paper_scoring_item", "question_type")
    op.drop_column("ws_paper_version", "stats_stale")
    op.drop_column("ws_paper_version", "revision_counter")
    op.drop_column("ws_paper_version", "paper_max_evidence")
    op.drop_column("ws_paper_version", "paper_max_source")
