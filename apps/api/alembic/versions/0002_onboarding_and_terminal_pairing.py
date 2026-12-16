"""Customer onboarding, email verification, assisted activation, terminal pairing & CSV import.

Revision ID: 0002_onboarding_pairing
Revises: 0001_initial_schema
Create Date: 2026-12-16
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002_onboarding_pairing"
down_revision: str | Sequence[str] | None = "0001_initial_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NEW_STRICT_TENANT_TABLES = [
    "email_verification_tokens",
    "owner_activation_tokens",
    "terminal_pairing_codes",
    "catalogue_import_batches",
]


def upgrade() -> None:
    # 1. Existing tables: onboarding, verification, and terminal pairing metadata
    op.add_column(
        "users",
        sa.Column("email_verified_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.execute(
        "UPDATE users SET email_verified_at = created_at "
        "WHERE is_active IS TRUE AND email_verified_at IS NULL;"
    )

    op.add_column("tenants", sa.Column("business_type", sa.String(64), nullable=True))
    op.add_column("tenants", sa.Column("contact_email", sa.String(255), nullable=True))
    op.add_column("tenants", sa.Column("contact_phone", sa.String(32), nullable=True))

    op.add_column(
        "tenant_settings",
        sa.Column(
            "onboarding_status",
            sa.String(24),
            nullable=False,
            server_default="completed",
        ),
    )
    op.create_check_constraint(
        "ck_tenant_settings_onboarding_status",
        "tenant_settings",
        "onboarding_status IN ('not_started', 'in_progress', 'completed')",
    )
    op.add_column(
        "tenant_settings",
        sa.Column(
            "onboarding_current_step",
            sa.String(48),
            nullable=False,
            server_default="business_profile",
        ),
    )
    op.add_column(
        "tenant_settings",
        sa.Column(
            "onboarding_completed_steps_json",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )
    op.add_column(
        "tenant_settings",
        sa.Column("onboarding_completed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "tenant_settings",
        sa.Column(
            "inventory_tracking_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ),
    )

    op.add_column(
        "terminals",
        sa.Column("paired_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.execute("UPDATE terminals SET paired_at = created_at WHERE paired_at IS NULL;")

    # 2. New tenant-owned onboarding, pairing & CSV batch tables
    op.create_table(
        "email_verification_tokens",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("expires_at_utc", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at_utc", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at_utc", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_index(
        "ix_email_verification_tokens_tenant_id", "email_verification_tokens", ["tenant_id"]
    )
    op.create_index(
        "ix_email_verification_tokens_user_id", "email_verification_tokens", ["user_id"]
    )

    op.create_table(
        "owner_activation_tokens",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("expires_at_utc", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at_utc", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at_utc", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by_operator", sa.String(128), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_index(
        "ix_owner_activation_tokens_tenant_id", "owner_activation_tokens", ["tenant_id"]
    )
    op.create_index("ix_owner_activation_tokens_user_id", "owner_activation_tokens", ["user_id"])

    op.create_table(
        "terminal_pairing_codes",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "terminal_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("terminals.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("code_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("expires_at_utc", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at_utc", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at_utc", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_index("ix_terminal_pairing_codes_tenant_id", "terminal_pairing_codes", ["tenant_id"])
    op.create_index(
        "ix_terminal_pairing_codes_terminal_id", "terminal_pairing_codes", ["terminal_id"]
    )

    op.create_table(
        "catalogue_import_batches",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("created_by", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("branch_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("filename", sa.Text(), nullable=False),
        sa.Column("payload_sha256", sa.String(64), nullable=False),
        sa.Column("validated_rows_json", postgresql.JSONB(), nullable=False),
        sa.Column("error_rows_json", postgresql.JSONB(), nullable=False),
        sa.Column("summary_json", postgresql.JSONB(), nullable=False),
        sa.Column("status", sa.String(24), nullable=False, server_default="previewed"),
        sa.Column("idempotency_key", sa.String(128), nullable=True),
        sa.Column("expires_at_utc", sa.DateTime(timezone=True), nullable=False),
        sa.Column("committed_at_utc", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(
            "status IN ('previewed', 'committed', 'expired', 'failed')",
            name="ck_catalogue_import_batches_status",
        ),
    )
    op.create_index(
        "ix_catalogue_import_batches_tenant_id", "catalogue_import_batches", ["tenant_id"]
    )
    op.execute(
        """
        CREATE UNIQUE INDEX uq_cat_import_batch_idempotency
        ON catalogue_import_batches (tenant_id, idempotency_key)
        WHERE idempotency_key IS NOT NULL;
        """
    )

    # 3. Enable and FORCE RLS on all 4 new tenant-owned tables
    for tbl in NEW_STRICT_TENANT_TABLES:
        op.execute(f"ALTER TABLE {tbl} ENABLE ROW LEVEL SECURITY;")
        op.execute(f"ALTER TABLE {tbl} FORCE ROW LEVEL SECURITY;")
        op.execute(
            f"""
            CREATE POLICY tenant_isolation_policy ON {tbl}
                USING (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid)
                WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid);
            """
        )

    # 4. Restricted SECURITY DEFINER functions (fixed search_path, REVOKE FROM PUBLIC)
    op.execute(
        """
        CREATE OR REPLACE FUNCTION bootstrap_tenant_record(
            p_tenant_id uuid,
            p_slug text,
            p_name text,
            p_country_code text DEFAULT 'GH',
            p_currency_code text DEFAULT 'GHS',
            p_tin text DEFAULT NULL,
            p_business_type text DEFAULT NULL,
            p_contact_email text DEFAULT NULL,
            p_contact_phone text DEFAULT NULL
        )
        RETURNS uuid
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = public
        AS $$
        BEGIN
            INSERT INTO tenants (
                id,
                slug,
                name,
                country_code,
                currency_code,
                tin,
                business_type,
                contact_email,
                contact_phone,
                status
            )
            VALUES (
                p_tenant_id,
                p_slug,
                p_name,
                COALESCE(NULLIF(trim(p_country_code), ''), 'GH'),
                COALESCE(NULLIF(trim(p_currency_code), ''), 'GHS'),
                p_tin,
                p_business_type,
                p_contact_email,
                p_contact_phone,
                'active'
            );

            PERFORM set_config('app.current_tenant_id', p_tenant_id::text, true);
            RETURN p_tenant_id;
        END;
        $$;
        """
    )

    op.execute(
        """
        CREATE OR REPLACE FUNCTION resolve_email_verification_token(p_token_hash text)
        RETURNS TABLE(token_id uuid, tenant_id uuid, user_id uuid)
        LANGUAGE sql
        SECURITY DEFINER
        SET search_path = public
        AS $$
            SELECT id, tenant_id, user_id
            FROM email_verification_tokens
            WHERE token_hash = p_token_hash
              AND consumed_at_utc IS NULL
              AND revoked_at_utc IS NULL
              AND expires_at_utc > now()
            LIMIT 1;
        $$;
        """
    )

    op.execute(
        """
        CREATE OR REPLACE FUNCTION resolve_owner_activation_token(p_token_hash text)
        RETURNS TABLE(token_id uuid, tenant_id uuid, user_id uuid)
        LANGUAGE sql
        SECURITY DEFINER
        SET search_path = public
        AS $$
            SELECT id, tenant_id, user_id
            FROM owner_activation_tokens
            WHERE token_hash = p_token_hash
              AND consumed_at_utc IS NULL
              AND revoked_at_utc IS NULL
              AND expires_at_utc > now()
            LIMIT 1;
        $$;
        """
    )

    op.execute(
        """
        CREATE OR REPLACE FUNCTION resolve_pairing_code_tenant(p_code_hash text)
        RETURNS TABLE(pairing_code_id uuid, tenant_id uuid, terminal_id uuid)
        LANGUAGE sql
        SECURITY DEFINER
        SET search_path = public
        AS $$
            SELECT tpc.id, tpc.tenant_id, tpc.terminal_id
            FROM terminal_pairing_codes AS tpc
            JOIN terminals AS term
              ON term.id = tpc.terminal_id AND term.tenant_id = tpc.tenant_id
            WHERE tpc.code_hash = p_code_hash
              AND tpc.consumed_at_utc IS NULL
              AND tpc.revoked_at_utc IS NULL
              AND tpc.expires_at_utc > now()
              AND term.status = 'active'
            LIMIT 1;
        $$;
        """
    )

    # Lock down execution to esisama_app only and revoke direct tenant INSERT/DELETE
    for fn_sig in (
        "bootstrap_tenant_record(uuid, text, text, text, text, text, text, text, text)",
        "resolve_email_verification_token(text)",
        "resolve_owner_activation_token(text)",
        "resolve_pairing_code_tenant(text)",
    ):
        op.execute(f"REVOKE ALL ON FUNCTION {fn_sig} FROM PUBLIC;")
        op.execute(f"GRANT EXECUTE ON FUNCTION {fn_sig} TO esisama_app;")

    for tbl in NEW_STRICT_TENANT_TABLES:
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE {tbl} TO esisama_app;")

    op.execute("REVOKE INSERT, DELETE ON TABLE tenants FROM esisama_app;")


def downgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'esisama_app') THEN
                GRANT INSERT, DELETE ON TABLE tenants TO esisama_app;
            END IF;
        END $$;
        """
    )

    op.execute("DROP FUNCTION IF EXISTS resolve_pairing_code_tenant(text);")
    op.execute("DROP FUNCTION IF EXISTS resolve_owner_activation_token(text);")
    op.execute("DROP FUNCTION IF EXISTS resolve_email_verification_token(text);")
    op.execute(
        "DROP FUNCTION IF EXISTS "
        "bootstrap_tenant_record(uuid, text, text, text, text, text, text, text, text);"
    )

    for tbl in reversed(NEW_STRICT_TENANT_TABLES):
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation_policy ON {tbl};")
        op.execute(f"ALTER TABLE {tbl} NO FORCE ROW LEVEL SECURITY;")
        op.execute(f"ALTER TABLE {tbl} DISABLE ROW LEVEL SECURITY;")

    op.execute("DROP INDEX IF EXISTS uq_cat_import_batch_idempotency;")
    op.drop_table("catalogue_import_batches")
    op.drop_table("terminal_pairing_codes")
    op.drop_table("owner_activation_tokens")
    op.drop_table("email_verification_tokens")

    op.drop_column("terminals", "paired_at")
    op.drop_column("tenant_settings", "inventory_tracking_enabled")
    op.drop_column("tenant_settings", "onboarding_completed_at")
    op.drop_column("tenant_settings", "onboarding_completed_steps_json")
    op.drop_column("tenant_settings", "onboarding_current_step")
    op.drop_constraint("ck_tenant_settings_onboarding_status", "tenant_settings", type_="check")
    op.drop_column("tenant_settings", "onboarding_status")

    op.drop_column("tenants", "contact_phone")
    op.drop_column("tenants", "contact_email")
    op.drop_column("tenants", "business_type")
    op.drop_column("users", "email_verified_at")
