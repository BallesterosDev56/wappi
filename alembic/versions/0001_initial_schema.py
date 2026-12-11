import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

# --- CONSTANTS ----------------------------------------------------------------

NOW = sa.text("now()")
NEW_UUID = sa.text("gen_random_uuid()")
USER_FK = "users.id"


# --- HELPERS ------------------------------------------------------------------


# A timestamptz column that defaults to now() on the server.
def now_column(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=False, server_default=NOW)


# A non-null FK to users that is also deleted with its user.
def user_fk_column(name: str = "user_id", **kwargs) -> sa.Column:
    return sa.Column(
        name, postgresql.UUID(as_uuid=True), sa.ForeignKey(USER_FK, ondelete="CASCADE"), **kwargs
    )


# --- MIGRATION ----------------------------------------------------------------


# Creates the 7 tables of SPEC section 4 with their constraints and indexes.
def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=NEW_UUID),
        sa.Column("rappi_user_id", sa.Text()),
        now_column("created_at"),
        now_column("last_seen_at"),
    )
    op.create_table(
        "user_identities",
        user_fk_column(nullable=False),
        sa.Column("channel", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("value", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint(
            "channel", "kind", "value", name="uq_user_identities_channel_kind_value"
        ),
    )
    op.create_index("ix_user_identities_user_id", "user_identities", ["user_id"])
    op.create_table(
        "rappi_credentials",
        user_fk_column(primary_key=True),
        sa.Column("access_token_enc", sa.LargeBinary(), nullable=False),
        sa.Column("refresh_token_enc", sa.LargeBinary(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("key_version", sa.Integer(), nullable=False, server_default="1"),
        now_column("updated_at"),
    )
    op.create_table(
        "oauth_link_requests",
        user_fk_column(nullable=False),
        sa.Column("token_hash", sa.LargeBinary(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("code_verifier_enc", sa.LargeBinary(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("token_hash", name="uq_oauth_link_requests_token_hash"),
        sa.UniqueConstraint("state", name="uq_oauth_link_requests_state"),
    )
    op.create_index("ix_oauth_link_requests_user_id", "oauth_link_requests", ["user_id"])
    op.create_table(
        "inbound_messages",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("channel", sa.Text(), nullable=False),
        sa.Column("external_id", sa.Text(), nullable=False),
        user_fk_column(nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("payload", postgresql.JSONB()),
        sa.Column("status", sa.Text(), nullable=False, server_default="queued"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        now_column("available_at"),
        sa.Column("locked_at", sa.DateTime(timezone=True)),
        sa.Column("last_error", sa.Text()),
        sa.Column("trace_id", sa.Text()),
        now_column("received_at"),
        sa.UniqueConstraint("source", "external_id", name="uq_inbound_messages_source_external_id"),
    )
    op.create_index(
        "ix_inbound_messages_queued",
        "inbound_messages",
        ["available_at"],
        postgresql_where=sa.text("status = 'queued'"),
    )
    op.create_index(
        "uq_inbound_messages_one_processing_per_user",
        "inbound_messages",
        ["user_id"],
        unique=True,
        postgresql_where=sa.text("status = 'processing'"),
    )
    op.create_table(
        "order_intents",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=NEW_UUID),
        user_fk_column(nullable=False),
        sa.Column("channel", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("order_mode", sa.Text(), nullable=False),
        sa.Column("cart_hash", sa.Text(), nullable=False),
        sa.Column("store_id", sa.BigInteger(), nullable=False),
        sa.Column("store_type", sa.Text(), nullable=False),
        sa.Column("total_minor", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.Text(), nullable=False),
        sa.Column("address_id", sa.BigInteger(), nullable=False),
        sa.Column("unclear_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("rappi_order_id", sa.Text()),
        sa.Column("error_code", sa.Text()),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        now_column("created_at"),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
    )
    op.create_index(
        "uq_order_intents_one_live_per_user",
        "order_intents",
        ["user_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('PENDING','PLACING')"),
    )
    op.create_table(
        "events",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("trace_id", sa.Text()),
        sa.Column("user_id", postgresql.UUID(as_uuid=True)),
        sa.Column("channel", sa.Text()),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("properties", postgresql.JSONB()),
        sa.Column("latency_ms", sa.Integer()),
        now_column("occurred_at"),
    )
    op.create_index("ix_events_name_occurred_at", "events", ["name", "occurred_at"])


# Drops everything in reverse order so foreign keys never block it.
def downgrade() -> None:
    for table in (
        "events",
        "order_intents",
        "inbound_messages",
        "oauth_link_requests",
        "rappi_credentials",
        "user_identities",
        "users",
    ):
        op.drop_table(table)
