#!/bin/sh
# Выполняется один раз, при создании базы primary.
set -e

psql -v ON_ERROR_STOP=1 -U postgres -d shop <<'SQL'
CREATE ROLE replicator LOGIN REPLICATION PASSWORD 'replicator';
CREATE ROLE app LOGIN PASSWORD 'app';                  -- роль приложения: не владелец таблиц, DDL ей недоступен
GRANT CREATE, USAGE ON SCHEMA public TO postgres;
GRANT pg_read_all_stats TO app;                        -- pg_stat_replication: без этого прав отставание реплики — NULL
SELECT pg_create_physical_replication_slot('replica');
SQL

echo "host replication replicator all scram-sha-256" >> "$PGDATA/pg_hba.conf"
