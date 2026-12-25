"""Per-paper versioned storage and dynamic item-score import tables (D2 / #18)."""
import sqlalchemy as sa
from alembic import op

<<<<<<<< HEAD:backend/alembic/versions/0028_paper_item_scores.py
revision = "0028"
down_revision = "0027"  # 0027 已被 #43（作业内容与批次）合入 main 占用，本迁移顺延至其后
========
revision = "0026"
down_revision = "0025"
>>>>>>>> dedbeaf (feat(item-analysis): [D3] 共用题目核对页与人工录入，确认分值证据、题号映射和知识点 (#19)):backend/alembic/versions/0026_paper_item_scores.py
branch_labels = depends_on = None


def upgrade():
    op.create_table(
        "ws_paper_version",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("academic_year_id", sa.Integer(), sa.ForeignKey("academic_year.id"), nullable=False),
        sa.Column("exam_event_id", sa.Integer(), sa.ForeignKey("workspace_exam_event.id"), nullable=True),
        sa.Column("exam_name", sa.String(128), nullable=False),
        sa.Column("exam_date", sa.Date(), nullable=True),
        sa.Column("subject", sa.String(32), nullable=False),
        sa.Column("paper_variant", sa.String(32), nullable=False, server_default="main"),
        sa.Column("version_no", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("status", sa.String(16), nullable=False, server_default="draft"),
        sa.Column("paper_max", sa.Float(), nullable=True),
        sa.Column("answer_layout", sa.String(32), nullable=True),
        sa.Column("source_label", sa.String(128), nullable=True),
        sa.Column("confirmed_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint("status IN ('draft', 'confirmed', 'archived')", name="ck_paper_version_status"),
    )
    op.create_index(
        "idx_paper_version_scope",
        "ws_paper_version",
        ["academic_year_id", "exam_event_id", "subject", "paper_variant"],
    )

    op.create_table(
        "ws_paper_source_column",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "paper_version_id",
            sa.Integer(),
            sa.ForeignKey("ws_paper_version.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("sheet_name", sa.String(128), nullable=True),
        sa.Column("col_index", sa.Integer(), nullable=False),
        sa.Column("col_letter", sa.String(16), nullable=False),
        sa.Column("header_row_start", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("header_row_end", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("header_top", sa.Text(), nullable=True),
        sa.Column("header_bottom", sa.Text(), nullable=True),
        sa.Column("raw_header", sa.Text(), nullable=False),
        sa.Column("col_role", sa.String(32), nullable=False),
        sa.Column("override_role", sa.String(32), nullable=True),
        sa.Column("paired_col_index", sa.Integer(), nullable=True),
        sa.Column("group_key", sa.String(64), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.UniqueConstraint("paper_version_id", "col_index", name="uq_paper_source_col"),
    )
    op.create_index("idx_paper_source_col_version", "ws_paper_source_column", ["paper_version_id"])

    op.create_table(
        "ws_paper_scoring_item",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "paper_version_id",
            sa.Integer(),
            sa.ForeignKey("ws_paper_version.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("item_id", sa.String(64), nullable=False),
        sa.Column("col_key", sa.String(64), nullable=False),
        sa.Column("source_col_index", sa.Integer(), nullable=False),
        sa.Column("answer_col_index", sa.Integer(), nullable=True),
        sa.Column("source_label", sa.Text(), nullable=False),
        sa.Column("question_no", sa.String(32), nullable=True),
        sa.Column("sub_no", sa.String(32), nullable=True),
        sa.Column("group_key", sa.String(64), nullable=True),
        sa.Column("group_label", sa.String(128), nullable=True),
        sa.Column("has_answer_col", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("is_optional", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_points", sa.Float(), nullable=True),
        sa.Column("max_points_evidence", sa.Text(), nullable=True),
        sa.Column("max_points_source", sa.String(32), nullable=False, server_default="unknown"),
        sa.Column("paper_path", sa.String(128), nullable=True),
        sa.Column("primary_kp", sa.String(128), nullable=True),
        sa.Column("secondary_kps", sa.JSON(), nullable=True),
        sa.Column("review_status", sa.String(16), nullable=False, server_default="draft"),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint(
            "review_status IN ('draft', 'candidate', 'review', 'confirmed')",
            name="ck_paper_item_review_status",
        ),
        sa.UniqueConstraint("paper_version_id", "item_id", name="uq_paper_item_id"),
        sa.UniqueConstraint("paper_version_id", "col_key", name="uq_paper_item_col_key"),
    )
    op.create_index("idx_paper_item_version", "ws_paper_scoring_item", ["paper_version_id"])

    op.create_table(
        "ws_paper_item_group",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "paper_version_id",
            sa.Integer(),
            sa.ForeignKey("ws_paper_version.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("group_key", sa.String(64), nullable=False),
        sa.Column("group_label", sa.String(128), nullable=False),
        sa.Column("parent_header", sa.Text(), nullable=True),
        sa.Column("max_points", sa.Float(), nullable=True),
        sa.Column("member_item_ids", sa.JSON(), nullable=False),
        sa.Column("source_col_index", sa.Integer(), nullable=True),
        sa.Column("is_mixed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.UniqueConstraint("paper_version_id", "group_key", name="uq_paper_group_key"),
    )
    op.create_index("idx_paper_group_version", "ws_paper_item_group", ["paper_version_id"])

    op.create_table(
        "ws_paper_class_import",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "paper_version_id",
            sa.Integer(),
            sa.ForeignKey("ws_paper_version.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("academic_year_id", sa.Integer(), sa.ForeignKey("academic_year.id"), nullable=False),
        sa.Column("exam_event_id", sa.Integer(), sa.ForeignKey("workspace_exam_event.id"), nullable=True),
        sa.Column("teaching_class_id", sa.Integer(), sa.ForeignKey("teaching_class.id"), nullable=False),
        sa.Column("filename", sa.String(256), nullable=False),
        sa.Column("file_format", sa.String(16), nullable=False),
        sa.Column("content_digest", sa.String(128), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="confirmed"),
        sa.Column("column_mapping_json", sa.JSON(), nullable=True),
        sa.Column("summary_json", sa.JSON(), nullable=True),
        sa.Column("reverted_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint("status IN ('confirmed', 'reverted')", name="ck_paper_class_import_status"),
    )
    op.create_index(
        "idx_paper_class_import_scope",
        "ws_paper_class_import",
        ["paper_version_id", "teaching_class_id", "status"],
    )

    op.create_table(
        "ws_paper_student_response",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "class_import_id",
            sa.Integer(),
            sa.ForeignKey("ws_paper_class_import.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "paper_version_id",
            sa.Integer(),
            sa.ForeignKey("ws_paper_version.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("teaching_class_id", sa.Integer(), sa.ForeignKey("teaching_class.id"), nullable=False),
        sa.Column("identity_id", sa.Integer(), sa.ForeignKey("ws_student_identity.id"), nullable=True),
        sa.Column("row_index", sa.Integer(), nullable=False),
        sa.Column("student_id_text", sa.Text(), nullable=True),
        sa.Column("student_name", sa.String(64), nullable=True),
        sa.Column("match_status", sa.String(32), nullable=False),
        sa.Column("row_status", sa.String(16), nullable=False, server_default="committed"),
        sa.Column("reported_total", sa.Float(), nullable=True),
        sa.Column("computed_total", sa.Float(), nullable=True),
        sa.Column("total_diff", sa.Float(), nullable=True),
        sa.Column("has_rounding_diff", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("check_notes", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint(
            "match_status IN ('matched', 'duplicate_name', 'conflict', 'unmatched', 'absent')",
            name="ck_paper_resp_match_status",
        ),
        sa.CheckConstraint("row_status IN ('committed', 'held')", name="ck_paper_resp_row_status"),
    )
    op.create_index("idx_paper_resp_import", "ws_paper_student_response", ["class_import_id"])
    op.create_index("idx_paper_resp_identity", "ws_paper_student_response", ["paper_version_id", "identity_id"])

    op.create_table(
        "ws_paper_item_score",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "response_id",
            sa.Integer(),
            sa.ForeignKey("ws_paper_student_response.id", ondelete="CASCADE"),
            nullable=False,
        ),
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
        sa.Column("identity_id", sa.Integer(), sa.ForeignKey("ws_student_identity.id"), nullable=True),
        sa.Column("score", sa.Float(), nullable=True),
        sa.Column("score_status", sa.String(24), nullable=False),
        sa.Column("raw_answer", sa.Text(), nullable=True),
        sa.Column("raw_score_text", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint(
            "score_status IN ('scored', 'zero', 'absent', 'blank', 'optional_unselected', 'invalid')",
            name="ck_paper_item_score_status",
        ),
        sa.UniqueConstraint("response_id", "scoring_item_id", name="uq_paper_resp_item"),
    )
    op.create_index("idx_paper_item_score_item", "ws_paper_item_score", ["scoring_item_id"])
    op.create_index("idx_paper_item_score_version", "ws_paper_item_score", ["paper_version_id"])

    op.create_table(
        "ws_paper_revision_log",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "paper_version_id",
            sa.Integer(),
            sa.ForeignKey("ws_paper_version.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("action", sa.String(32), nullable=False),
        sa.Column("actor_teacher_id", sa.Integer(), nullable=True),
        sa.Column("detail_json", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
    )
    op.create_index("idx_paper_revision_version", "ws_paper_revision_log", ["paper_version_id"])


def downgrade():
    op.drop_index("idx_paper_revision_version", table_name="ws_paper_revision_log")
    op.drop_table("ws_paper_revision_log")
    op.drop_index("idx_paper_item_score_version", table_name="ws_paper_item_score")
    op.drop_index("idx_paper_item_score_item", table_name="ws_paper_item_score")
    op.drop_table("ws_paper_item_score")
    op.drop_index("idx_paper_resp_identity", table_name="ws_paper_student_response")
    op.drop_index("idx_paper_resp_import", table_name="ws_paper_student_response")
    op.drop_table("ws_paper_student_response")
    op.drop_index("idx_paper_class_import_scope", table_name="ws_paper_class_import")
    op.drop_table("ws_paper_class_import")
    op.drop_index("idx_paper_group_version", table_name="ws_paper_item_group")
    op.drop_table("ws_paper_item_group")
    op.drop_index("idx_paper_item_version", table_name="ws_paper_scoring_item")
    op.drop_table("ws_paper_scoring_item")
    op.drop_index("idx_paper_source_col_version", table_name="ws_paper_source_column")
    op.drop_table("ws_paper_source_column")
    op.drop_index("idx_paper_version_scope", table_name="ws_paper_version")
    op.drop_table("ws_paper_version")
