#!/usr/bin/env bash
# Idempotently provision the copilot_readonly MariaDB user with field-limited grants.
# Safe to run on every `docker compose up`: CREATE USER IF NOT EXISTS + ALTER USER
# ensures the user exists with the configured password, and GRANT is idempotent.
set -euo pipefail

: "${MYSQL_HOST:=mysql}"
: "${MYSQL_ROOT_PASSWORD:=root}"
: "${COPILOT_DB_PASSWORD:?COPILOT_DB_PASSWORD must be set}"
: "${OPENEMR_DB_NAME:=openemr}"

mariadb \
    --host="${MYSQL_HOST}" \
    --user=root \
    --password="${MYSQL_ROOT_PASSWORD}" <<SQL
CREATE USER IF NOT EXISTS 'copilot_readonly'@'%' IDENTIFIED BY '${COPILOT_DB_PASSWORD}';
ALTER USER 'copilot_readonly'@'%' IDENTIFIED BY '${COPILOT_DB_PASSWORD}';

GRANT SELECT (id, uuid, username, active)
    ON \`${OPENEMR_DB_NAME}\`.users
    TO 'copilot_readonly'@'%';

GRANT SELECT (pid, uuid, providerID)
    ON \`${OPENEMR_DB_NAME}\`.patient_data
    TO 'copilot_readonly'@'%';

GRANT SELECT (pc_eid, pc_pid, pc_aid, pc_eventDate, pc_startTime, pc_catid, pc_hometext, pc_apptstatus)
    ON \`${OPENEMR_DB_NAME}\`.openemr_postcalendar_events
    TO 'copilot_readonly'@'%';

FLUSH PRIVILEGES;
SQL

echo "[copilot-db-init] copilot_readonly user provisioned successfully"
