#!/bin/sh
# Первый запуск: копия primary через pg_basebackup. Дальше — обычный старт.
# -R пишет standby.signal и primary_conninfo, -X stream — WAL параллельно с копией, -S — слот репликации.
set -e

if [ ! -s "$PGDATA/PG_VERSION" ]; then
  mkdir -p "$PGDATA"
  chmod 700 "$PGDATA"
  pg_basebackup -h "${PRIMARY_HOST:-primary}" -U replicator -D "$PGDATA" -R -X stream -S replica -c fast
  # Пароль в primary_conninfo pg_basebackup взял из PGPASSWORD. В проде — файл .pgpass или сертификат.
fi

exec postgres "$@"
