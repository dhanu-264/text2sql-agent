-- Least-privilege role model.
--   postgres         : bootstrap superuser, never used by the application
--   migration_admin  : owns every object in the schema; used by DDL + the seeder
--   readonly_agent   : the ONLY role the LLM-generated SQL ever runs under
\set ON_ERROR_STOP on
\getenv admin_pw MIGRATION_ADMIN_PASSWORD
\getenv ro_pw READONLY_AGENT_PASSWORD
SELECT current_database() AS dbname \gset

CREATE ROLE migration_admin LOGIN PASSWORD :'admin_pw'
    NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION CONNECTION LIMIT 10;

CREATE ROLE readonly_agent LOGIN PASSWORD :'ro_pw'
    NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION CONNECTION LIMIT 20;

-- Per-role guardrails enforced by the server, independent of any application code.
ALTER ROLE readonly_agent SET statement_timeout = '5s';
ALTER ROLE readonly_agent SET default_transaction_read_only = on;
ALTER ROLE readonly_agent SET lock_timeout = '2s';
ALTER ROLE readonly_agent SET idle_in_transaction_session_timeout = '10s';
ALTER ROLE readonly_agent SET search_path = public;

-- Nobody gets anything by default.
REVOKE ALL ON DATABASE :"dbname" FROM PUBLIC;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;

GRANT CONNECT ON DATABASE :"dbname" TO readonly_agent, migration_admin;
GRANT CREATE  ON DATABASE :"dbname" TO migration_admin;
GRANT USAGE, CREATE ON SCHEMA public TO migration_admin;
