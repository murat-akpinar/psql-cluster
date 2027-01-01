-- The role PgBouncer looks passwords up with. Runs at the first bootstrap. Run it by hand to add
-- PgBouncer to an older cluster or to apply a new PGBOUNCER_PASSWORD (docs/OPERASYON.md).
\getenv password PGBOUNCER_PASSWORD
-- A statement below carries the password: no log setting of the cluster may write it to the log.
SET log_statement = 'none';
SET log_min_duration_sample = -1;
SET log_transaction_sample_rate = 0;
SET log_min_duration_statement = -1;
SET log_min_error_statement = panic;
SET client_min_messages = warning;
-- PostgreSQL takes an empty password as "no password". Only the first bootstrap may leave the role without one.
\if :{?bootstrap}
\else
  SELECT :'password' = '' AS empty \gset
  \if :empty
    DO $$ BEGIN RAISE EXCEPTION 'PGBOUNCER_PASSWORD is empty'; END $$;
  \endif
\endif
BEGIN;
SELECT 'CREATE ROLE pgbouncer' WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'pgbouncer') \gexec
ALTER ROLE pgbouncer LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD :'password';
CREATE SCHEMA IF NOT EXISTS pgbouncer AUTHORIZATION postgres;
-- --- START FEATURE: pooler-lookup ---
-- Reads password hashes with the rights of postgres: only the role pgbouncer may call it.
-- Left out, so they cannot log in through the pooler: superusers, replication roles, and Patroni's rewind role,
-- which can read server files.
CREATE OR REPLACE FUNCTION pgbouncer.user_lookup(name text) RETURNS TABLE (usename name, passwd text)
  LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp
  AS $$
    SELECT rolname, rolpassword FROM pg_authid
    WHERE rolname = $1 AND rolcanlogin AND NOT rolsuper AND NOT rolreplication AND rolname <> 'rewind'
      AND rolpassword IS NOT NULL AND (rolvaliduntil IS NULL OR rolvaliduntil > now())
  $$;
REVOKE ALL ON FUNCTION pgbouncer.user_lookup(text) FROM PUBLIC;
-- scripts/create-app.sql takes this away from PUBLIC.
GRANT CONNECT ON DATABASE postgres TO pgbouncer;
GRANT USAGE ON SCHEMA pgbouncer TO pgbouncer;
GRANT EXECUTE ON FUNCTION pgbouncer.user_lookup(text) TO pgbouncer;
-- --- END FEATURE: pooler-lookup ---
COMMIT;
