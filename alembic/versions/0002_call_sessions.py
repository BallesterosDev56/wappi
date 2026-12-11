import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

# --- CONSTANTS ----------------------------------------------------------------

OPEN_STATUSES_FILTER = "status IN ('accepting','active')"


# Creates call_sessions: only ids, status and timing, never SDP, phones, BSUIDs or audio.
def upgrade() -> None:
    op.create_table(
        "call_sessions",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("call_id", sa.Text(), nullable=False, unique=True),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
        ),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("end_reason", sa.Text()),
        sa.Column("started_at", sa.DateTime(timezone=True), server_default=sa.text("now()")),
        sa.Column("ended_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("source IN ('kapso','local')", name="ck_call_sessions_source"),
        sa.CheckConstraint(
            "status IN ('accepting','active','ended','rejected')", name="ck_call_sessions_status"
        ),
    )
    op.create_index(
        "ix_call_sessions_open",
        "call_sessions",
        ["status"],
        postgresql_where=sa.text(OPEN_STATUSES_FILTER),
    )


# Drops the table (the partial index goes with it).
def downgrade() -> None:
    op.drop_table("call_sessions")
