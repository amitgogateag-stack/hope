#!/bin/bash
set -euo pipefail
export PGHOST=/var/run/postgresql
until psql -X -At -U postgres -c "SELECT pg_postmaster_start_time() IS NOT NULL AND NOT pg_is_in_recovery()" 2>/dev/null | grep -qx t; do sleep .3; done
sleep 2
psql -X -v ON_ERROR_STOP=1 -U postgres <<'SQL'
CREATE ROLE hope_synth_next_runner LOGIN CREATEDB;
CREATE ROLE unrelated_backend LOGIN;
CREATE DATABASE hope_research_fixture_control;
SQL
runner=(psql -X -v ON_ERROR_STOP=1 -U hope_synth_next_runner -d hope_research_fixture_control)
db=hope_lab_chain_8c7a6df20d1c4dc4bdfcb039392b21fd
"${runner[@]}" -c "CREATE DATABASE $db"
psql -X -U unrelated_backend -d "$db" -c 'SELECT pg_sleep(7)' &
active=$!
for i in {1..30}; do
    if [[ $(psql -X -At -U postgres -c "SELECT count(*) FROM pg_stat_activity WHERE datname='$db'") == 1 ]]; then break; fi
    sleep .1
done
if "${runner[@]}" -c "DROP DATABASE $db WITH (FORCE)"; then
    echo 'Forced cleanup unexpectedly succeeded'; exit 1
fi
if "${runner[@]}" -c "DROP DATABASE $db"; then
    echo 'Cleanup unexpectedly removed active database'; exit 1
fi
wait "$active"
"${runner[@]}" -c "DROP DATABASE $db"
"${runner[@]}" -At -c "SELECT count(*) FROM pg_database WHERE datname='$db'" | grep -x 0
