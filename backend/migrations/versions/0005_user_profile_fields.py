"""Add stream and subject to central user profiles."""
from alembic import op
import sqlalchemy as sa

revision = "0005_user_profile_fields"
down_revision = "0004_telegram_bot_tables"
branch_labels = None
depends_on = None

def upgrade():
    op.add_column("users", sa.Column("stream", sa.String(80), nullable=False, server_default=""))
    op.add_column("users", sa.Column("subject", sa.String(120), nullable=False, server_default=""))

def downgrade():
    op.drop_column("users", "subject")
    op.drop_column("users", "stream")
