-- Demo seed for Clinical Co-Pilot lab-result flows.
--
-- Adds one Hemoglobin A1c result for the Susan Underwood demo patient when it
-- is not already present. This is intentionally idempotent so it can be rerun
-- against local or deployed demo databases without creating duplicate A1c rows.

SET @demo_pid := (
    SELECT pid
    FROM patient_data
    WHERE fname = 'Susan' AND lname = 'Underwood'
    ORDER BY pid
    LIMIT 1
);

INSERT INTO procedure_order (
    provider_id,
    patient_id,
    encounter_id,
    date_collected,
    date_ordered,
    order_priority,
    order_status,
    activity,
    lab_id,
    clinical_hx,
    procedure_order_type
)
SELECT
    1,
    @demo_pid,
    0,
    '2026-01-15 09:00:00',
    '2026-01-15 09:00:00',
    'routine',
    'complete',
    1,
    0,
    'Diabetes follow-up demo lab seed',
    'laboratory_test'
WHERE @demo_pid IS NOT NULL
  AND NOT EXISTS (
      SELECT 1
      FROM procedure_order AS po
      JOIN procedure_report AS rpt
        ON rpt.procedure_order_id = po.procedure_order_id
      JOIN procedure_result AS pr
        ON pr.procedure_report_id = rpt.procedure_report_id
      WHERE po.patient_id = @demo_pid
        AND pr.result_code = '4548-4'
  );

SET @demo_order_id := LAST_INSERT_ID();

INSERT INTO procedure_order_code (
    procedure_order_id,
    procedure_order_seq,
    procedure_code,
    procedure_name,
    procedure_source,
    procedure_order_title,
    procedure_type
)
SELECT
    @demo_order_id,
    1,
    '4548-4',
    'Hemoglobin A1c',
    '1',
    'Hemoglobin A1c',
    'laboratory'
WHERE @demo_order_id > 0;

INSERT INTO procedure_report (
    procedure_order_id,
    procedure_order_seq,
    date_collected,
    date_report,
    source,
    report_status,
    review_status,
    report_notes
)
SELECT
    @demo_order_id,
    1,
    '2026-01-15 09:00:00',
    '2026-01-15 10:00:00',
    1,
    'complete',
    'reviewed',
    'Clinical Co-Pilot demo A1c seed'
WHERE @demo_order_id > 0;

SET @demo_report_id := LAST_INSERT_ID();

INSERT INTO procedure_result (
    procedure_report_id,
    result_data_type,
    result_code,
    result_text,
    date,
    units,
    result,
    `range`,
    abnormal,
    result_status
)
SELECT
    @demo_report_id,
    'N',
    '4548-4',
    'Hemoglobin A1c',
    '2026-01-15 10:00:00',
    '%',
    '8.4',
    '4.0-5.6',
    'high',
    'final'
WHERE @demo_report_id > 0;
