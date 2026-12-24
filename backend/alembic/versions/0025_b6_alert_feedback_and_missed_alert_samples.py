"""B6 (#13): alert feedback version rows, missed-alert sampling, and manual_add already_warned."""
import sqlalchemy as sa
from alembic import op

revision = "0025"
down_revision = "0024"
branch_labels = depends_on = None


def upgrade():
    conn = op.get_bind()
    inspector = sa.inspect(conn)

    action_cols = {c["name"] for c in inspector.get_columns("ws_attention_queue_action")}
    if "already_warned" not in action_cols:
        with op.batch_alter_table("ws_attention_queue_action") as batch_op:
            batch_op.add_column(sa.Column("already_warned", sa.Integer(), nullable=True))

    existing_tables = set(inspector.get_table_names())
    if "ws_alert_feedback" not in existing_tables:
        op.create_table(
            "ws_alert_feedback",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("data_domain", sa.String(16), nullable=False),
            sa.Column("academic_year_id", sa.Integer(), sa.ForeignKey("academic_year.id"), nullable=False),
            sa.Column("subject_scope", sa.String(32), nullable=True),
            sa.Column("subject_key", sa.String(32), nullable=False, server_default=""),
            sa.Column("person_id", sa.Integer(), sa.ForeignKey("ws_student_identity.id"), nullable=False),
            sa.Column("alert_key", sa.String(64), nullable=False),
            sa.Column("alert_kind", sa.String(32), nullable=False),
            sa.Column("fact_code", sa.String(64), nullable=True),
            sa.Column("record_id", sa.Integer(), nullable=True),
            sa.Column("exam_key", sa.String(128), nullable=True),
            sa.Column("exam_name", sa.String(128), nullable=True),
            sa.Column("rules_version", sa.String(32), nullable=False),
            sa.Column("feedback", sa.String(24), nullable=False),
            sa.Column("comment", sa.Text(), nullable=True),
            sa.Column("evidence_snapshot", sa.JSON(), nullable=True),
            sa.Column("version_no", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("active", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("created_at", sa.DateTime(), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=True),
            sa.CheckConstraint(
                "data_domain IN ('homeroom', 'teaching')",
                name="ck_alert_feedback_domain",
            ),
            sa.CheckConstraint(
                "feedback IN ('helpful', 'duplicate', 'false_positive', 'bad_data', 'retracted')",
                name="ck_alert_feedback_value",
            ),
            sa.CheckConstraint("active IN (0, 1)", name="ck_alert_feedback_active"),
            sa.UniqueConstraint(
                "data_domain",
                "academic_year_id",
                "subject_key",
                "person_id",
                "alert_key",
                "version_no",
                name="uq_alert_feedback_version",
            ),
        )
        op.create_index(
            "idx_alert_feedback_scope",
            "ws_alert_feedback",
            ["data_domain", "academic_year_id", "subject_key", "active"],
        )

    if "ws_missed_alert_sample" not in existing_tables:
        op.create_table(
            "ws_missed_alert_sample",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("data_domain", sa.String(16), nullable=False),
            sa.Column("academic_year_id", sa.Integer(), sa.ForeignKey("academic_year.id"), nullable=False),
            sa.Column("subject_scope", sa.String(32), nullable=True),
            sa.Column("subject_key", sa.String(32), nullable=False, server_default=""),
            sa.Column("person_id", sa.Integer(), sa.ForeignKey("ws_student_identity.id"), nullable=False),
            sa.Column("batch_id", sa.String(64), nullable=False),
            sa.Column("window_start", sa.Date(), nullable=True),
            sa.Column("window_end", sa.Date(), nullable=True),
            sa.Column("sampled_at", sa.DateTime(), nullable=True),
            sa.Column("check_status", sa.String(24), nullable=False, server_default="pending"),
            sa.Column("comment", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=True),
            sa.CheckConstraint(
                "data_domain IN ('homeroom', 'teaching')",
                name="ck_missed_alert_sample_domain",
            ),
            sa.CheckConstraint(
                "check_status IN ('pending', 'not_missing', 'missed', 'skipped')",
                name="ck_missed_alert_sample_status",
            ),
            sa.UniqueConstraint(
                "data_domain",
                "academic_year_id",
                "subject_key",
                "person_id",
                "batch_id",
                name="uq_missed_alert_sample_batch",
            ),
        )
        op.create_index(
            "idx_missed_alert_sample_scope",
            "ws_missed_alert_sample",
            ["data_domain", "academic_year_id", "subject_key", "batch_id"],
        )


def downgrade():
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = set(inspector.get_table_names())

    if "ws_missed_alert_sample" in existing_tables:
        op.drop_index("idx_missed_alert_sample_scope", table_name="ws_missed_alert_sample")
        op.drop_table("ws_missed_alert_sample")
    if "ws_alert_feedback" in existing_tables:
        op.drop_index("idx_alert_feedback_scope", table_name="ws_alert_feedback")
        op.drop_table("ws_alert_feedback")

    action_cols = {c["name"] for c in inspector.get_columns("ws_attention_queue_action")}
    if "already_warned" in action_cols:
        with op.batch_alter_table("ws_attention_queue_action") as batch_op:
            batch_op.drop_column("already_warned")
