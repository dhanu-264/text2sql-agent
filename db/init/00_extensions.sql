-- Runs once, as the bootstrap superuser, inside $POSTGRES_DB.
\set ON_ERROR_STOP on
CREATE EXTENSION IF NOT EXISTS vector;
