"""Email outbox, platform operators, sync-device evidence, and SECURITY DEFINER hardening.

Revision ID: 0003_onboarding_hardening
Revises: 0002_onboarding_pairing
Create Date: 2026-12-17
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_onboarding_hardening"
down_revision: str | Sequence[str] | None = "0002_onboarding_pairing"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OUTBOX_RLS_TABLES = [
    "email_outbox",
    "email_delivery_attempts",
]

HARDENED_EXISTING_FUNCTION_SIGS = (
    "public.resolve_terminal_tenant(uuid)",
    "public.resolve_user_memberships(uuid)",
    "public.resolve_payment_tenant(text, text)",
    "public.resolve_sale_tenant(uuid)",
    "public.bootstrap_tenant_record(uuid, text, text, text, text, text, text, text, text)",
    "public.resolve_email_verification_token(text)",
    "public.resolve_owner_activation_token(text)",
    "public.resolve_pairing_code_tenant(text)",
)

WORKER_FUNCTION_SIGS = (
    "public.claim_pending_email_outbox_batch(int)",
    "public.finalize_email_outbox_attempt(uuid, uuid, text, bool, text, text, timestamptz, text)",
)


def upgrade() -> None:
    # 1. Transactional Email Outbox & Delivery Attempts (tenant-owned, FORCE RLS)
    op.create_table(
        "email_outbox",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("recipient_email", sa.String(255), nullable=False),
        sa.Column("template_type", sa.String(48), nullable=False),
        sa.Column("subject", sa.String(255), nullable=False),
        sa.Column("text_body", sa.Text(), nullable=False),
        sa.Column("action_url", sa.Text(), nullable=False),
        sa.Column("status", sa.String(24), nullable=False, server_default="pending"),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="5"),
        sa.Column(
            "next_attempt_at_utc",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("locked_at_utc", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("provider_message_id", sa.String(128), nullable=True),
        sa.Column("sent_at_utc", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(
            "status IN ('pending','processing','sent','failed','dead_letter')",
            name="ck_email_outbox_status",
        ),
    )
    op.create_index("ix_email_outbox_tenant_id", "email_outbox", ["tenant_id"])
    op.create_index(
        "ix_email_outbox_status_next_attempt",
        "email_outbox",
        ["status", "next_attempt_at_utc"],
    )

    op.create_table(
        "email_delivery_attempts",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "outbox_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("email_outbox.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("attempt_no", sa.Integer(), nullable=False),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("provider_message_id", sa.String(128), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column(
            "attempted_at_utc",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "status IN ('sent','failed')",
            name="ck_email_delivery_attempts_status",
        ),
    )
    op.create_index(
        "ix_email_delivery_attempts_tenant_id", "email_delivery_attempts", ["tenant_id"]
    )
    op.create_index(
        "ix_email_delivery_attempts_outbox_id", "email_delivery_attempts", ["outbox_id"]
    )

    for tbl in OUTBOX_RLS_TABLES:
        op.execute(f"ALTER TABLE {tbl} ENABLE ROW LEVEL SECURITY;")
        op.execute(f"ALTER TABLE {tbl} FORCE ROW LEVEL SECURITY;")
        op.execute(
            f"""
            CREATE POLICY tenant_isolation_policy ON {tbl}
                USING (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid)
                WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid);
            """
        )
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE {tbl} TO esisama_app;")

    # 2. Dedicated Platform Operators & Sessions
    op.create_table(
        "platform_operators",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("email", sa.String(255), nullable=False, unique=True),
        sa.Column("full_name", sa.String(128), nullable=False),
        sa.Column("password_hash", sa.String(255), nullable=False),
        sa.Column("role", sa.String(32), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(
            "role IN ('super_admin','onboarding_operator','support_readonly')",
            name="ck_platform_operators_role",
        ),
    )
    op.create_index("ix_platform_operators_email", "platform_operators", ["email"])

    op.create_table(
        "platform_operator_sessions",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column(
            "operator_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("platform_operators.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("expires_at_utc", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at_utc", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_index(
        "ix_platform_operator_sessions_operator_id",
        "platform_operator_sessions",
        ["operator_id"],
    )
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE platform_operators TO esisama_app;")
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE platform_operator_sessions TO esisama_app;"
    )

    # 3. Sync-device evidence columns + backfill
    op.add_column(
        "sync_devices",
        sa.Column("last_successful_bootstrap_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "sync_devices",
        sa.Column("last_catalogue_sync_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "sync_devices",
        sa.Column("last_cashier_sync_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "sync_devices",
        sa.Column("last_sync_status", sa.String(24), nullable=False, server_default="never"),
    )
    op.create_check_constraint(
        "ck_sync_devices_last_sync_status",
        "sync_devices",
        "last_sync_status IN ('never','ok','failed')",
    )
    op.add_column(
        "sync_devices",
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.execute(
        """
        UPDATE public.sync_devices
        SET last_sync_status = 'ok',
            last_seen_at = last_sync_at,
            last_successful_bootstrap_at = last_sync_at,
            last_catalogue_sync_at = last_sync_at,
            last_cashier_sync_at = last_sync_at
        WHERE last_sync_at IS NOT NULL;
        """
    )

    # 4. Harden schema permissions and ALL SECURITY DEFINER functions (0001 + 0002)
    op.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC;")
    op.execute("GRANT USAGE ON SCHEMA public TO esisama_app;")

    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.resolve_terminal_tenant(p_terminal_id uuid)
        RETURNS uuid
        LANGUAGE sql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, pg_temp
        AS $$
            SELECT tenant_id FROM public.terminals WHERE id = p_terminal_id LIMIT 1;
        $$;
        """
    )
    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.resolve_user_memberships(p_user_id uuid)
        RETURNS TABLE(id uuid, tenant_id uuid, status text)
        LANGUAGE sql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, pg_temp
        AS $$
            SELECT id, tenant_id, status::text
            FROM public.tenant_memberships
            WHERE user_id = p_user_id;
        $$;
        """
    )
    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.resolve_payment_tenant(p_provider text, p_provider_ref text)
        RETURNS TABLE(payment_id uuid, tenant_id uuid)
        LANGUAGE sql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, pg_temp
        AS $$
            SELECT id, tenant_id FROM public.payments
            WHERE provider = p_provider AND provider_ref = p_provider_ref
            LIMIT 1;
        $$;
        """
    )
    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.resolve_sale_tenant(p_sale_id uuid)
        RETURNS uuid
        LANGUAGE sql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, pg_temp
        AS $$
            SELECT tenant_id FROM public.sales WHERE id = p_sale_id LIMIT 1;
        $$;
        """
    )
    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.bootstrap_tenant_record(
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
        SET search_path = pg_catalog, public, pg_temp
        AS $$
        BEGIN
            INSERT INTO public.tenants (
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

            PERFORM pg_catalog.set_config('app.current_tenant_id', p_tenant_id::text, true);
            RETURN p_tenant_id;
        END;
        $$;
        """
    )
    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.resolve_email_verification_token(p_token_hash text)
        RETURNS TABLE(token_id uuid, tenant_id uuid, user_id uuid)
        LANGUAGE sql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, pg_temp
        AS $$
            SELECT id, tenant_id, user_id
            FROM public.email_verification_tokens
            WHERE token_hash = p_token_hash
              AND consumed_at_utc IS NULL
              AND revoked_at_utc IS NULL
              AND expires_at_utc > pg_catalog.now()
            LIMIT 1;
        $$;
        """
    )
    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.resolve_owner_activation_token(p_token_hash text)
        RETURNS TABLE(token_id uuid, tenant_id uuid, user_id uuid)
        LANGUAGE sql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, pg_temp
        AS $$
            SELECT id, tenant_id, user_id
            FROM public.owner_activation_tokens
            WHERE token_hash = p_token_hash
              AND consumed_at_utc IS NULL
              AND revoked_at_utc IS NULL
              AND expires_at_utc > pg_catalog.now()
            LIMIT 1;
        $$;
        """
    )
    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.resolve_pairing_code_tenant(p_code_hash text)
        RETURNS TABLE(pairing_code_id uuid, tenant_id uuid, terminal_id uuid)
        LANGUAGE sql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, pg_temp
        AS $$
            SELECT tpc.id, tpc.tenant_id, tpc.terminal_id
            FROM public.terminal_pairing_codes AS tpc
            JOIN public.terminals AS term
              ON term.id = tpc.terminal_id AND term.tenant_id = tpc.tenant_id
            WHERE tpc.code_hash = p_code_hash
              AND tpc.consumed_at_utc IS NULL
              AND tpc.revoked_at_utc IS NULL
              AND tpc.expires_at_utc > pg_catalog.now()
              AND term.status = 'active'
            LIMIT 1;
        $$;
        """
    )

    # 5. SECURITY DEFINER Email Outbox Worker Functions (safe under FORCE RLS)
    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.claim_pending_email_outbox_batch(p_limit int DEFAULT 20)
        RETURNS TABLE(
            id uuid,
            tenant_id uuid,
            recipient_email text,
            template_type text,
            subject text,
            text_body text,
            action_url text,
            attempt_count int,
            max_attempts int
        )
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, pg_temp
        AS $$
        #variable_conflict use_column
        DECLARE
            v_limit int := GREATEST(1, LEAST(COALESCE(p_limit, 20), 100));
            v_now timestamptz := pg_catalog.clock_timestamp();
        BEGIN
            RETURN QUERY
            WITH picked AS (
                SELECT eo_pick.id
                FROM public.email_outbox AS eo_pick
                WHERE (
                    eo_pick.status IN ('pending', 'failed')
                    AND eo_pick.next_attempt_at_utc <= v_now
                )
                OR (
                    eo_pick.status = 'processing'
                    AND eo_pick.locked_at_utc < v_now - interval '5 minutes'
                )
                ORDER BY eo_pick.next_attempt_at_utc ASC, eo_pick.created_at ASC
                LIMIT v_limit
                FOR UPDATE SKIP LOCKED
            )
            UPDATE public.email_outbox AS eo
            SET status = 'processing',
                locked_at_utc = v_now,
                updated_at = v_now
            FROM picked
            WHERE eo.id = picked.id
            RETURNING
                eo.id,
                eo.tenant_id,
                eo.recipient_email::text,
                eo.template_type::text,
                eo.subject::text,
                eo.text_body,
                eo.action_url,
                eo.attempt_count,
                eo.max_attempts;
        END;
        $$;
        """
    )

    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.finalize_email_outbox_attempt(
            p_outbox_id uuid,
            p_tenant_id uuid,
            p_provider text,
            p_ok bool,
            p_message_id text DEFAULT NULL,
            p_error text DEFAULT NULL,
            p_next_attempt_at timestamptz DEFAULT NULL,
            p_terminal_status text DEFAULT 'failed'
        )
        RETURNS text
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, pg_temp
        AS $$
        #variable_conflict use_column
        DECLARE
            v_now timestamptz := pg_catalog.clock_timestamp();
            v_attempt_no int;
            v_max_attempts int;
            v_final_status text;
            v_attempt_status text;
            v_prev_tid text;
        BEGIN
            v_prev_tid := pg_catalog.current_setting('app.current_tenant_id', true);
            PERFORM pg_catalog.set_config('app.current_tenant_id', p_tenant_id::text, true);

            SELECT eo.attempt_count + 1, eo.max_attempts
            INTO v_attempt_no, v_max_attempts
            FROM public.email_outbox AS eo
            WHERE eo.id = p_outbox_id
              AND eo.tenant_id = p_tenant_id
            FOR UPDATE;

            IF NOT FOUND THEN
                PERFORM pg_catalog.set_config('app.current_tenant_id', COALESCE(v_prev_tid, ''), true);
                RAISE EXCEPTION 'email_outbox row % not found for tenant %', p_outbox_id, p_tenant_id;
            END IF;

            IF p_ok THEN
                v_final_status := 'sent';
                v_attempt_status := 'sent';
                UPDATE public.email_outbox AS eo
                SET status = 'sent',
                    attempt_count = v_attempt_no,
                    provider_message_id = p_message_id,
                    last_error = NULL,
                    locked_at_utc = NULL,
                    sent_at_utc = v_now,
                    updated_at = v_now
                WHERE eo.id = p_outbox_id
                  AND eo.tenant_id = p_tenant_id;
            ELSE
                v_attempt_status := 'failed';
                IF p_terminal_status = 'dead_letter' OR v_attempt_no >= v_max_attempts THEN
                    v_final_status := 'dead_letter';
                ELSE
                    v_final_status := 'failed';
                END IF;
                UPDATE public.email_outbox AS eo
                SET status = v_final_status,
                    attempt_count = v_attempt_no,
                    last_error = p_error,
                    locked_at_utc = NULL,
                    next_attempt_at_utc = COALESCE(p_next_attempt_at, v_now + interval '30 seconds'),
                    updated_at = v_now
                WHERE eo.id = p_outbox_id
                  AND eo.tenant_id = p_tenant_id;
            END IF;

            INSERT INTO public.email_delivery_attempts (
                id,
                tenant_id,
                outbox_id,
                attempt_no,
                provider,
                status,
                provider_message_id,
                error_message,
                attempted_at_utc
            )
            VALUES (
                pg_catalog.gen_random_uuid(),
                p_tenant_id,
                p_outbox_id,
                v_attempt_no,
                COALESCE(NULLIF(trim(p_provider), ''), 'unknown'),
                v_attempt_status,
                p_message_id,
                p_error,
                v_now
            );

            PERFORM pg_catalog.set_config('app.current_tenant_id', COALESCE(v_prev_tid, ''), true);
            RETURN v_final_status;
        END;
        $$;
        """
    )

    for fn_sig in (*HARDENED_EXISTING_FUNCTION_SIGS, *WORKER_FUNCTION_SIGS):
        op.execute(f"REVOKE ALL ON FUNCTION {fn_sig} FROM PUBLIC;")
        op.execute(f"GRANT EXECUTE ON FUNCTION {fn_sig} TO esisama_app;")


def downgrade() -> None:
    for fn_sig in WORKER_FUNCTION_SIGS:
        op.execute(f"DROP FUNCTION IF EXISTS {fn_sig};")

    # Restore 0001 / 0002 definitions for existing SECURITY DEFINER functions
    op.execute(
        """
        CREATE OR REPLACE FUNCTION resolve_terminal_tenant(p_terminal_id uuid)
        RETURNS uuid
        LANGUAGE sql
        SECURITY DEFINER
        SET search_path = public
        AS $$
            SELECT tenant_id FROM terminals WHERE id = p_terminal_id LIMIT 1;
        $$;
        """
    )
    op.execute(
        """
        CREATE OR REPLACE FUNCTION resolve_user_memberships(p_user_id uuid)
        RETURNS TABLE(id uuid, tenant_id uuid, status text)
        LANGUAGE sql
        SECURITY DEFINER
        SET search_path = public
        AS $$
            SELECT id, tenant_id, status::text FROM tenant_memberships WHERE user_id = p_user_id;
        $$;
        """
    )
    op.execute(
        """
        CREATE OR REPLACE FUNCTION resolve_payment_tenant(p_provider text, p_provider_ref text)
        RETURNS TABLE(payment_id uuid, tenant_id uuid)
        LANGUAGE sql
        SECURITY DEFINER
        SET search_path = public
        AS $$
            SELECT id, tenant_id FROM payments
            WHERE provider = p_provider AND provider_ref = p_provider_ref
            LIMIT 1;
        $$;
        """
    )
    op.execute(
        """
        CREATE OR REPLACE FUNCTION resolve_sale_tenant(p_sale_id uuid)
        RETURNS uuid
        LANGUAGE sql
        SECURITY DEFINER
        SET search_path = public
        AS $$
            SELECT tenant_id FROM sales WHERE id = p_sale_id LIMIT 1;
        $$;
        """
    )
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

    op.drop_constraint("ck_sync_devices_last_sync_status", "sync_devices", type_="check")
    op.drop_column("sync_devices", "last_seen_at")
    op.drop_column("sync_devices", "last_sync_status")
    op.drop_column("sync_devices", "last_cashier_sync_at")
    op.drop_column("sync_devices", "last_catalogue_sync_at")
    op.drop_column("sync_devices", "last_successful_bootstrap_at")

    op.drop_index(
        "ix_platform_operator_sessions_operator_id", table_name="platform_operator_sessions"
    )
    op.drop_table("platform_operator_sessions")
    op.drop_index("ix_platform_operators_email", table_name="platform_operators")
    op.drop_table("platform_operators")

    for tbl in reversed(OUTBOX_RLS_TABLES):
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation_policy ON {tbl};")
        op.execute(f"ALTER TABLE {tbl} NO FORCE ROW LEVEL SECURITY;")
        op.execute(f"ALTER TABLE {tbl} DISABLE ROW LEVEL SECURITY;")

    op.drop_index("ix_email_delivery_attempts_outbox_id", table_name="email_delivery_attempts")
    op.drop_index("ix_email_delivery_attempts_tenant_id", table_name="email_delivery_attempts")
    op.drop_table("email_delivery_attempts")
    op.drop_index("ix_email_outbox_status_next_attempt", table_name="email_outbox")
    op.drop_index("ix_email_outbox_tenant_id", table_name="email_outbox")
    op.drop_table("email_outbox")
