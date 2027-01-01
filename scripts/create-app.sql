-- Creates a database and two roles for an application: NAME_owner owns the tables and runs the migrations, NAME only
-- reads and writes rows. Run it on the primary; a second run changes nothing. Passwords and usage: docs/OPERASYON.md.
-- The first run also closes the databases postgres and template1 to every role that has no CONNECT of its own.
--   docker compose exec -T db psql -U postgres -X -v app=NAME [-v limit=60] < scripts/create-app.sql
\set ON_ERROR_STOP on
SET search_path = pg_catalog, pg_temp;
SET client_min_messages = warning;
\if :{?app}
\else
  DO $$ BEGIN RAISE EXCEPTION 'name the application: -v app=NAME'; END $$;
\endif
-- Three nodes with PgBouncer's default pool of 20.
\if :{?limit}
\else
  \set limit 60
\endif
SELECT :'app' || '_owner' AS owner \gset
-- A DO block does not see psql's variables.
SELECT set_config('create_app.app', :'app', false), set_config('create_app.owner', :'owner', false) \g /dev/null

DO $$
DECLARE
  app text := current_setting('create_app.app');
  owner text := current_setting('create_app.owner');
  other text;
BEGIN
  -- PostgreSQL cuts a name at 63 bytes, and both roles would be the same one. \connect takes a name with "=" for a
  -- connection string.
  IF app !~ '^[A-Za-z_][A-Za-z0-9_-]{0,56}$' THEN
    RAISE EXCEPTION 'the name must be 1 to 57 letters, digits, "_" or "-", and start with a letter or "_"';
  END IF;
  -- The role of application "x_owner" would become the owner of application "x".
  IF app LIKE '%\_owner' THEN
    RAISE EXCEPTION 'the name must not end in _owner';
  END IF;
  IF app IN ('pgbouncer', 'rewind', 'replicator', 'template0', 'template1') THEN
    RAISE EXCEPTION '% belongs to the cluster', app;
  END IF;
  SELECT rolname INTO other FROM pg_roles
    WHERE rolname IN (app, owner) AND (rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls);
  IF other IS NOT NULL THEN
    RAISE EXCEPTION '% is not a plain role: it exists and may do more than an application should', other;
  END IF;
  SELECT format('%s is a member of %s', pg_get_userbyid(member), pg_get_userbyid(roleid)) INTO other
    FROM pg_auth_members WHERE pg_get_userbyid(member) IN (app, owner) LIMIT 1;
  IF other IS NOT NULL THEN
    RAISE EXCEPTION '% and could act as that role', other;
  END IF;
  SELECT pg_get_userbyid(datdba) INTO other FROM pg_database WHERE datname = app;
  IF other NOT IN (app, owner) THEN
    RAISE EXCEPTION 'database % exists and is owned by %', app, other;
  END IF;
END $$;

SELECT format('CREATE ROLE %I LOGIN', name) FROM unnest(ARRAY[:'app', :'owner']) name
  WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = name) \gexec

-- A temporary table of an open session is owned by the application too. Only its own database knows that it is temporary.
SELECT CASE WHEN EXISTS (SELECT FROM pg_database WHERE datname = :'app' AND datallowconn) THEN :'app' ELSE 'postgres' END AS look \gset
\connect :"look"
SET search_path = pg_catalog, pg_temp;
SET client_min_messages = warning;
SELECT set_config('create_app.app', :'app', false), set_config('create_app.owner', :'owner', false) \g /dev/null
DO $$
DECLARE
  app text := current_setting('create_app.app');
  owner text := current_setting('create_app.owner');
BEGIN
  IF EXISTS (SELECT FROM pg_shdepend s WHERE refclassid = 'pg_authid'::regclass AND refobjid = quote_ident(app)::regrole AND deptype = 'o'
      AND NOT (classid = 'pg_class'::regclass AND dbid = (SELECT oid FROM pg_database WHERE datname = current_database())
        AND EXISTS (SELECT FROM pg_class c WHERE c.oid = s.objid AND relpersistence = 't'))) THEN
    RAISE EXCEPTION '% owns a database or tables. In each database where it does: REASSIGN OWNED BY % TO %; then run this again',
      app, quote_ident(app), quote_ident(owner);
  END IF;
END $$;
\connect postgres
SET search_path = pg_catalog, pg_temp;
SET client_min_messages = warning;

SELECT format('ALTER ROLE %I CONNECTION LIMIT %s', :'app', :'limit'::int) \gexec
-- Only databases that are open to PUBLIC so far: a new one closes nobody out.
SELECT format('Notice: database %I is now closed to %I. If it needs it: GRANT CONNECT ON DATABASE %1$I TO %2$I;', datname, rolname)
  FROM pg_database JOIN pg_roles ON rolcanlogin AND NOT rolsuper
  WHERE datname IN ('postgres', :'app') AND rolname NOT IN (:'app', :'owner', 'pgbouncer', 'rewind', 'replicator')
    AND EXISTS (SELECT FROM aclexplode(coalesce(datacl, acldefault('d', datdba))) WHERE grantee = 0 AND privilege_type = 'CONNECT')
    AND NOT EXISTS (SELECT FROM aclexplode(datacl) WHERE grantee <> 0 AND privilege_type = 'CONNECT' AND pg_has_role(rolname, grantee, 'USAGE'))
  ORDER BY datname, rolname \g (format=unaligned tuples_only=on)
SELECT format('CREATE DATABASE %I OWNER %I', :'app', :'owner')
  WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = :'app') \gexec

-- --- START FEATURE: close-databases ---
-- Every role may connect to every database until this is taken away from PUBLIC.
BEGIN;
SELECT format('GRANT CONNECT ON DATABASE postgres TO %I', rolname) FROM pg_roles WHERE rolname IN ('pgbouncer', 'rewind') \gexec
REVOKE CONNECT, TEMPORARY ON DATABASE postgres, template1 FROM PUBLIC;
REVOKE CONNECT, TEMPORARY ON DATABASE :"app" FROM PUBLIC;
REVOKE ALL ON DATABASE :"app" FROM :"app";
GRANT CONNECT, TEMPORARY ON DATABASE :"app" TO :"app";
COMMIT;
-- --- END FEATURE: close-databases ---

SELECT format('Still open to %s: database %I. To close it, GRANT CONNECT to the roles that use it, then REVOKE CONNECT ON DATABASE %2$I FROM PUBLIC;',
    :'app', datname)
  FROM pg_database WHERE datallowconn AND datname <> :'app' AND has_database_privilege(:'app', oid, 'CONNECT')
  ORDER BY datname \g (format=unaligned tuples_only=on)

\connect :"app"
-- The owner of this database decides its default search_path and could put a function of its own before a built-in one.
SET search_path = pg_catalog, pg_temp;
SET client_min_messages = warning;
BEGIN;
-- --- START FEATURE: app-rights ---
-- The application's role only reads and writes rows; it must not own, create or change a table.
-- PostgreSQL 14 and older let everybody create tables here, and an upgraded database keeps that. There the schema
-- belongs to postgres, so the owner of the database needs the right.
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE, CREATE ON SCHEMA public TO :"owner";
-- Here and below, REVOKE takes back what the role was given by hand.
REVOKE ALL ON SCHEMA public FROM :"app";
GRANT USAGE ON SCHEMA public TO :"app";
ALTER DEFAULT PRIVILEGES FOR ROLE :"owner" REVOKE ALL ON SCHEMAS FROM :"app";
ALTER DEFAULT PRIVILEGES FOR ROLE :"owner" REVOKE ALL ON TABLES FROM :"app";
ALTER DEFAULT PRIVILEGES FOR ROLE :"owner" REVOKE ALL ON SEQUENCES FROM :"app";
ALTER DEFAULT PRIVILEGES FOR ROLE :"owner" GRANT USAGE ON SCHEMAS TO :"app";
ALTER DEFAULT PRIVILEGES FOR ROLE :"owner" GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO :"app";
ALTER DEFAULT PRIVILEGES FOR ROLE :"owner" GRANT USAGE, SELECT ON SEQUENCES TO :"app";
-- What the owner has already, such as after REASSIGN OWNED.
SELECT format('REVOKE ALL ON SCHEMA %1$I FROM %2$I; GRANT USAGE ON SCHEMA %1$I TO %2$I', nspname, :'app') FROM pg_namespace WHERE nspowner = quote_ident(:'owner')::regrole \gexec
SELECT format('REVOKE ALL ON %1$s %2$s FROM %4$I; GRANT %3$s ON %1$s %2$s TO %4$I', kind, oid::regclass, rights, :'app')
  FROM pg_class CROSS JOIN LATERAL (SELECT CASE relkind WHEN 'S' THEN 'SEQUENCE' ELSE 'TABLE' END,
      CASE relkind WHEN 'S' THEN 'USAGE, SELECT' ELSE 'SELECT, INSERT, UPDATE, DELETE' END) _ (kind, rights)
  WHERE relowner = quote_ident(:'owner')::regrole AND relkind IN ('r', 'p', 'v', 'm', 'f', 'S') \gexec
-- --- END FEATURE: app-rights ---
COMMIT;
