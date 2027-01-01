-- Gives postgres, replicator and rewind the passwords in the environment, all three or none. Patroni does that only
-- when it creates the cluster. Run it on the primary, as one step of docs/OPERASYON.md, Parolaları değiştirmek: every
-- node keeps using the old passwords until its container is made again.
\set ON_ERROR_STOP on
\set superuser ''
\set replication ''
\set rewind ''
\getenv superuser POSTGRES_PASSWORD
\getenv replication REPLICATION_PASSWORD
\getenv rewind REWIND_PASSWORD
-- The statements below carry the passwords: no log setting of the cluster may write them to the log.
SET log_statement = 'none';
SET log_min_duration_sample = -1;
SET log_transaction_sample_rate = 0;
SET log_min_duration_statement = -1;
SET log_min_error_statement = panic;
-- PostgreSQL takes an empty password as "no password".
SELECT '' IN (:'superuser', :'replication', :'rewind') AS empty \gset
\if :empty
  DO $$ BEGIN RAISE EXCEPTION 'POSTGRES_PASSWORD, REPLICATION_PASSWORD or REWIND_PASSWORD is empty'; END $$;
\endif
-- --- START FEATURE: change-passwords ---
-- All three in one transaction: with only some of them changed, nodes could not connect to each other.
BEGIN;
ALTER ROLE postgres PASSWORD :'superuser';
ALTER ROLE replicator PASSWORD :'replication';
ALTER ROLE rewind PASSWORD :'rewind';
COMMIT;
-- --- END FEATURE: change-passwords ---
