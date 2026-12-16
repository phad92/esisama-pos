#!/bin/sh
(
  set -eu

  if [ -z "${POSTGRES_APP_PASSWORD:-}" ]; then
    echo "POSTGRES_APP_PASSWORD must be set" >&2
    exit 1
  fi

  psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" -v app_pw="$POSTGRES_APP_PASSWORD" <<'EOSQL'
BEGIN;
SELECT set_config('esisama.init_app_pw', :'app_pw', true);
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'esisama_app') THEN
    EXECUTE format(
      'CREATE ROLE esisama_app LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS',
      current_setting('esisama.init_app_pw', false)
    );
  ELSE
    EXECUTE format(
      'ALTER ROLE esisama_app WITH LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS',
      current_setting('esisama.init_app_pw', false)
    );
  END IF;
END
$$;
COMMIT;
EOSQL
)
