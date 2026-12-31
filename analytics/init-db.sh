#!/usr/bin/env bash
set -euo pipefail

# Runs once on first initialization of the bi-pgdata volume.
# Also safe to invoke idempotently via manage.sh if roles/databases are checked later.
: "${POSTGRES_USER:=postgres}"
: "${METABASE_APP_DB:=metabase_app}"
: "${METABASE_APP_USER:=metabase_app_user}"
: "${ANALYTICS_DB:=arivien_analytics}"
: "${ANALYTICS_ETL_USER:=analytics_etl}"
: "${ANALYTICS_RO_USER:=metabase_ro}"

METABASE_APP_PASSWORD="${METABASE_APP_DB_PASSWORD:-$(cat /run/secrets/metabase_app_db_password)}"
ANALYTICS_ETL_PASSWORD="${ANALYTICS_ETL_PASSWORD:-$(cat /run/secrets/analytics_etl_password)}"
ANALYTICS_RO_PASSWORD="${ANALYTICS_RO_PASSWORD:-$(cat /run/secrets/analytics_ro_password)}"

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres \
  -v mb_db="$METABASE_APP_DB" \
  -v mb_user="$METABASE_APP_USER" \
  -v mb_pw="$METABASE_APP_PASSWORD" \
  -v an_db="$ANALYTICS_DB" \
  -v etl_user="$ANALYTICS_ETL_USER" \
  -v etl_pw="$ANALYTICS_ETL_PASSWORD" \
  -v ro_user="$ANALYTICS_RO_USER" \
  -v ro_pw="$ANALYTICS_RO_PASSWORD" <<'EOSQL'
SELECT format('CREATE ROLE %I LOGIN PASSWORD %L', :'mb_user', :'mb_pw')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'mb_user')\gexec

SELECT format('CREATE ROLE %I LOGIN PASSWORD %L', :'etl_user', :'etl_pw')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'etl_user')\gexec

SELECT format('CREATE ROLE %I LOGIN PASSWORD %L', :'ro_user', :'ro_pw')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'ro_user')\gexec

SELECT format('ALTER ROLE %I SET default_transaction_read_only = on', :'ro_user')\gexec
SELECT format('ALTER ROLE %I SET statement_timeout = %L', :'ro_user', '30s')\gexec

SELECT format('CREATE DATABASE %I OWNER %I', :'mb_db', :'mb_user')
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = :'mb_db')\gexec

SELECT format('CREATE DATABASE %I OWNER %I', :'an_db', :'etl_user')
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = :'an_db')\gexec

SELECT format('REVOKE ALL ON DATABASE %I FROM PUBLIC', :'mb_db')\gexec
SELECT format('REVOKE ALL ON DATABASE %I FROM PUBLIC', :'an_db')\gexec
SELECT format('GRANT CONNECT ON DATABASE %I TO %I', :'an_db', :'ro_user')\gexec
EOSQL

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$ANALYTICS_DB" \
  -v etl_user="$ANALYTICS_ETL_USER" \
  -v ro_user="$ANALYTICS_RO_USER" <<'EOSQL'
CREATE SCHEMA IF NOT EXISTS analytics;
SELECT format('ALTER SCHEMA analytics OWNER TO %I', :'etl_user')\gexec
REVOKE ALL ON SCHEMA public FROM PUBLIC;
SELECT format('GRANT USAGE ON SCHEMA analytics TO %I', :'ro_user')\gexec
SELECT format('ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA analytics GRANT SELECT ON TABLES TO %I', :'etl_user', :'ro_user')\gexec
SELECT format('ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA analytics REVOKE USAGE, UPDATE ON SEQUENCES FROM %I', :'etl_user', :'ro_user')\gexec
SELECT format('REVOKE USAGE, UPDATE ON ALL SEQUENCES IN SCHEMA analytics FROM %I', :'ro_user')\gexec
SELECT format('ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA analytics GRANT SELECT ON SEQUENCES TO %I', :'etl_user', :'ro_user')\gexec
EOSQL
