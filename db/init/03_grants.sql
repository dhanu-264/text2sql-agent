-- Read-only sandbox grants. Runs after the schema exists.
\set ON_ERROR_STOP on
GRANT USAGE ON SCHEMA public TO readonly_agent;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO readonly_agent;

-- Any table migration_admin creates later (migrations) is automatically SELECT-able, and ONLY that.
ALTER DEFAULT PRIVILEGES FOR ROLE migration_admin IN SCHEMA public
    GRANT SELECT ON TABLES TO readonly_agent;
