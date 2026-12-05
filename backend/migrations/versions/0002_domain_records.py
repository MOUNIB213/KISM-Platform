"""Add PostgreSQL-backed KISM domain records."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0002_domain_records"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "domain_records",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("kind", sa.String(40), nullable=False),
        sa.Column("owner_user_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("external_id", sa.String(180), nullable=True),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False,
                  server_default=sa.text("'{}'::jsonb")),
        sa.Column("is_deleted", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_domain_kind_created", "domain_records", ["kind", "created_at"])
    op.create_index("ix_domain_owner_kind", "domain_records", ["owner_user_id", "kind"])
    op.create_index("ix_domain_external_id", "domain_records", ["kind", "external_id"], unique=True)


def downgrade():
    op.drop_index("ix_domain_external_id", table_name="domain_records")
    op.drop_index("ix_domain_owner_kind", table_name="domain_records")
    op.drop_index("ix_domain_kind_created", table_name="domain_records")
    op.drop_table("domain_records")
