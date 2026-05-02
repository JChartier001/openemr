#!/usr/bin/env bash
# Idempotently provision the copilot_readonly MariaDB user with field-limited grants.
# Safe to run on every `docker compose up`: CREATE USER IF NOT EXISTS + ALTER USER
# ensures the user exists with the configured password, and GRANT is idempotent.
set -euo pipefail

: "${MYSQL_HOST:=mysql}"
: "${MYSQL_PORT:=3306}"
: "${MYSQL_ROOT_PASSWORD:=root}"
: "${COPILOT_DB_PASSWORD:?COPILOT_DB_PASSWORD must be set}"
: "${OPENEMR_DB_NAME:=openemr}"

mariadb \
    --host="${MYSQL_HOST}" \
    --port="${MYSQL_PORT}" \
    --user=root \
    --password="${MYSQL_ROOT_PASSWORD}" <<SQL
CREATE USER IF NOT EXISTS 'copilot_readonly'@'%' IDENTIFIED BY '${COPILOT_DB_PASSWORD}';
ALTER USER 'copilot_readonly'@'%' IDENTIFIED BY '${COPILOT_DB_PASSWORD}';

GRANT SELECT (id, uuid, username, active)
    ON \`${OPENEMR_DB_NAME}\`.users
    TO 'copilot_readonly'@'%';

GRANT SELECT (pid, uuid, providerID, fname, lname, DOB, sex)
    ON \`${OPENEMR_DB_NAME}\`.patient_data
    TO 'copilot_readonly'@'%';

GRANT SELECT (pc_eid, pc_pid, pc_aid, pc_eventDate, pc_startTime, pc_catid, pc_hometext, pc_apptstatus)
    ON \`${OPENEMR_DB_NAME}\`.openemr_postcalendar_events
    TO 'copilot_readonly'@'%';

GRANT SELECT (id, date, type, title, begdate, enddate, diagnosis, reaction, severity_al, activity, pid)
    ON \`${OPENEMR_DB_NAME}\`.lists
    TO 'copilot_readonly'@'%';

GRANT SELECT (id, patient_id, date_added, start_date, drug, dosage, active, drug_dosage_instructions)
    ON \`${OPENEMR_DB_NAME}\`.prescriptions
    TO 'copilot_readonly'@'%';

GRANT SELECT (id, encounter, date, reason, pid, class_code)
    ON \`${OPENEMR_DB_NAME}\`.form_encounter
    TO 'copilot_readonly'@'%';

GRANT SELECT (id, date, pid, activity, bps, bpd, pulse, BMI, weight, oxygen_saturation)
    ON \`${OPENEMR_DB_NAME}\`.form_vitals
    TO 'copilot_readonly'@'%';

GRANT SELECT (procedure_result_id, uuid, procedure_report_id, result_code, result_text, units, result, date)
    ON \`${OPENEMR_DB_NAME}\`.procedure_result
    TO 'copilot_readonly'@'%';

GRANT SELECT (procedure_report_id, procedure_order_id, date_report, date_collected)
    ON \`${OPENEMR_DB_NAME}\`.procedure_report
    TO 'copilot_readonly'@'%';

GRANT SELECT (procedure_order_id, uuid, provider_id, patient_id, encounter_id, date_ordered, order_status, activity, procedure_order_type)
    ON \`${OPENEMR_DB_NAME}\`.procedure_order
    TO 'copilot_readonly'@'%';

GRANT SELECT (procedure_order_id, procedure_order_seq, procedure_code, procedure_name, procedure_order_title, procedure_type)
    ON \`${OPENEMR_DB_NAME}\`.procedure_order_code
    TO 'copilot_readonly'@'%';

GRANT SELECT (id, date, encounter, form_id, pid, deleted, formdir)
    ON \`${OPENEMR_DB_NAME}\`.forms
    TO 'copilot_readonly'@'%';

GRANT SELECT (id, activity, subjective, objective, assessment, plan)
    ON \`${OPENEMR_DB_NAME}\`.form_soap
    TO 'copilot_readonly'@'%';

GRANT SELECT (id, date, pid, encounter, activity, clinical_notes_type, description)
    ON \`${OPENEMR_DB_NAME}\`.form_clinical_notes
    TO 'copilot_readonly'@'%';

GRANT SELECT (id, uuid, type, date, mimetype, foreign_id, docdate, name, encounter_id, deleted)
    ON \`${OPENEMR_DB_NAME}\`.documents
    TO 'copilot_readonly'@'%';

GRANT SELECT (category_id, document_id)
    ON \`${OPENEMR_DB_NAME}\`.categories_to_documents
    TO 'copilot_readonly'@'%';

GRANT SELECT (id, name)
    ON \`${OPENEMR_DB_NAME}\`.categories
    TO 'copilot_readonly'@'%';

FLUSH PRIVILEGES;
SQL

echo "[copilot-db-init] copilot_readonly user provisioned successfully"
