"""B3 (#10): per-target result/classroom evidence columns and unified attention queue actions."""
import sqlalchemy as sa
from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = depends_on = None


def upgrade():
    conn = op.get_bind()
    inspector = sa.inspect(conn)

    target_cols = {c["name"] for c in inspector.get_columns("ws_intervention_target")}
    if "result_note" not in target_cols:
        op.add_column("ws_intervention_target", sa.Column("result_note", sa.Text(), nullable=True))
    if "classroom_evidence" not in target_cols:
        op.add_column("ws_intervention_target", sa.Column("classroom_evidence", sa.Text(), nullable=True))
    if "evidence_date" not in target_cols:
        op.add_column("ws_intervention_target", sa.Column("evidence_date", sa.Date(), nullable=True))
    if "outcome_status" not in target_cols:
        op.add_column("ws_intervention_target", sa.Column("outcome_status", sa.String(24), nullable=True))

    existing_tables = set(inspector.get_table_names())
    if "ws_attention_queue_action" not in existing_tables:
        op.create_table(
            "ws_attention_queue_action",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("data_domain", sa.String(16), nullable=False),
            sa.Column("academic_year_id", sa.Integer(), sa.ForeignKey("academic_year.id"), nullable=False),
            sa.Column("subject_scope", sa.String(32), nullable=True),
            sa.Column("person_id", sa.Integer(), sa.ForeignKey("ws_student_identity.id"), nullable=False),
            sa.Column("action_type", sa.String(24), nullable=False),
            sa.Column("reason", sa.Text(), nullable=True),
            sa.Column("defer_until", sa.Date(), nullable=True),
            sa.Column("evidence_key", sa.String(128), nullable=True),
            sa.Column("active", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("created_at", sa.DateTime(), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=True),
            sa.CheckConstraint(
                "data_domain IN ('homeroom', 'teaching')",
                name="ck_attention_queue_action_domain",
            ),
            sa.CheckConstraint(
                "action_type IN ('manual_add', 'defer', 'verify', 'praise')",
                name="ck_attention_queue_action_type",
            ),
        )
        op.create_index(
            "idx_attention_queue_action_scope",
            "ws_attention_queue_action",
            ["data_domain", "academic_year_id", "person_id"],
        )


def downgrade():
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    if "ws_attention_queue_action" in set(inspector.get_table_names()):
        op.drop_index("idx_attention_queue_action_scope", table_name="ws_attention_queue_action")
        op.drop_table("ws_attention_queue_action")

    target_cols = {c["name"] for c in inspector.get_columns("ws_intervention_target")}
    drop_cols = [c for c in ("outcome_status", "evidence_date", "classroom_evidence", "result_note") if c in target_cols]
    if drop_cols:
        with op.batch_alter_table("ws_intervention_target") as batch_op:
            for col in drop_cols:
                batch_op.drop_column(col)
