"""Add one-time Telegram account-link challenges."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0003_telegram_link_challenges"
down_revision = "0002_domain_records"
branch_labels = None
depends_on = None

def upgrade():
    op.create_table(
        "telegram_link_challenges",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("code_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_telegram_link_challenge_expiry", "telegram_link_challenges", ["expires_at", "consumed_at"])

def downgrade():
    op.drop_index("ix_telegram_link_challenge_expiry", table_name="telegram_link_challenges")
    op.drop_table("telegram_link_challenges")
