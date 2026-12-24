-- A runtime role that can read and write rows but cannot change the schema.
--
-- Run once as the database owner (the role that runs the migrations), after the first
-- `alembic upgrade head`, passing the password for the new role:
--   psql "$MIGRATION_DATABASE_URL" -v app_password="'a-long-random-password'" \
--        -f docker/db-roles.sql
-- Then point DATABASE_URL at invoice_app and MIGRATION_DATABASE_URL at the owner. If the app
-- is compromised (SQL injection, a stolen DATABASE_URL) it cannot DROP, ALTER or CREATE.
-- Tables that later migrations create get the same rights through the default privileges.

CREATE ROLE invoice_app LOGIN PASSWORD :app_password
    NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT;

SELECT format('GRANT CONNECT ON DATABASE %I TO invoice_app', current_database()) \gexec

GRANT USAGE ON SCHEMA public TO invoice_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO invoice_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO invoice_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO invoice_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO invoice_app;

-- The app never needs to touch the migration bookkeeping.
REVOKE ALL ON alembic_version FROM invoice_app;
