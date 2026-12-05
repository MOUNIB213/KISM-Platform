"""Create the Neon-backed Telegram bot tables."""
from alembic import op
import sqlalchemy as sa

revision = "0004_telegram_bot_tables"
down_revision = "0003_telegram_link_challenges"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "bot_users",
        sa.Column("telegram_id", sa.BigInteger(), primary_key=True),
        sa.Column("username", sa.Text(), nullable=False, server_default=""),
        sa.Column("real_name", sa.Text(), nullable=False, server_default=""),
        sa.Column("role", sa.Text(), nullable=False, server_default="student"),
        sa.Column("subject", sa.Text(), nullable=False, server_default=""),
        sa.Column("is_banned", sa.SmallInteger(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.Text(), nullable=False,
                  server_default=sa.text("to_char(CURRENT_TIMESTAMP, 'YYYY-MM-DD HH24:MI:SS')")),
    )
    op.create_table(
        "channels",
        sa.Column("key", sa.Text(), primary_key=True),
        sa.Column("chat_id", sa.Text(), nullable=False, server_default=""),
        sa.Column("invite_link", sa.Text(), nullable=False, server_default=""),
        sa.Column("title", sa.Text(), nullable=False, server_default=""),
    )
    op.create_table(
        "files",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("uploader_id", sa.BigInteger(), nullable=True),
        sa.Column("subject", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("file_id", sa.Text(), nullable=False),
        sa.Column("storage_msg_id", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("file_name", sa.Text(), nullable=False, server_default=""),
        sa.Column("category", sa.Text(), nullable=False, server_default="shared"),
        sa.Column("firebase_uid", sa.Text(), nullable=True),
        sa.Column("created_at", sa.Text(), nullable=False,
                  server_default=sa.text("to_char(CURRENT_TIMESTAMP, 'YYYY-MM-DD HH24:MI:SS')")),
    )
    op.create_table(
        "grades",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("student_id", sa.BigInteger(), nullable=False),
        sa.Column("teacher_id", sa.BigInteger(), nullable=False),
        sa.Column("subject", sa.Text(), nullable=False),
        sa.Column("exam_title", sa.Text(), nullable=False),
        sa.Column("score", sa.Float(), nullable=False),
        sa.Column("max_score", sa.Float(), nullable=False, server_default="20.0"),
        sa.Column("correction_file_id", sa.Text(), nullable=False, server_default=""),
        sa.Column("correction_title", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_at", sa.Text(), nullable=False,
                  server_default=sa.text("to_char(CURRENT_TIMESTAMP, 'YYYY-MM-DD HH24:MI:SS')")),
    )
    op.create_table(
        "announcements",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("teacher_id", sa.BigInteger(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("target_type", sa.Text(), nullable=False, server_default="all"),
        sa.Column("target_ids", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("created_at", sa.Text(), nullable=False,
                  server_default=sa.text("to_char(CURRENT_TIMESTAMP, 'YYYY-MM-DD HH24:MI:SS')")),
    )
    op.create_table(
        "auth_sessions",
        sa.Column("session_id", sa.Text(), primary_key=True),
        sa.Column("telegram_id", sa.BigInteger(), nullable=False),
        sa.Column("code", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default="pending"),
        sa.Column("token", sa.Text(), nullable=False, server_default=""),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("NOW() + INTERVAL '10 minutes'")),
        sa.Column("token_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.Text(), nullable=False,
                  server_default=sa.text("to_char(CURRENT_TIMESTAMP, 'YYYY-MM-DD HH24:MI:SS')")),
    )
    op.create_index("ix_bot_users_role", "bot_users", ["role", "is_banned"])
    op.create_index("ix_files_subject", "files", ["subject", "id"])
    op.create_index("ix_grades_student", "grades", ["student_id", "id"])
    op.create_index("ix_auth_sessions_token", "auth_sessions", ["token"])


def downgrade():
    op.drop_index("ix_auth_sessions_token", table_name="auth_sessions")
    op.drop_index("ix_grades_student", table_name="grades")
    op.drop_index("ix_files_subject", table_name="files")
    op.drop_index("ix_bot_users_role", table_name="bot_users")
    op.drop_table("auth_sessions")
    op.drop_table("announcements")
    op.drop_table("grades")
    op.drop_table("files")
    op.drop_table("channels")
    op.drop_table("bot_users")
