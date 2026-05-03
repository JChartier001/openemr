<?php

/**
 * Clinical Co-Pilot OpenEMR session bootstrap.
 *
 * @package   OpenEMR
 * @link      https://www.open-emr.org
 * @license   https://github.com/openemr/openemr/blob/master/LICENSE GNU General Public License 3
 */

require_once(dirname(__DIR__) . "/globals.php");

use OpenEMR\Common\Acl\AclMain;
use OpenEMR\Common\Csrf\CsrfUtils;
use OpenEMR\Common\Session\SessionWrapperFactory;
use OpenEMR\Common\Uuid\UuidRegistry;

header('Content-Type: application/json');

$session = SessionWrapperFactory::getInstance()->getActiveSession();

if ($_SERVER['REQUEST_METHOD'] !== 'POST') {
    http_response_code(405);
    echo json_encode(['error' => 'method_not_allowed']);
    exit;
}

$csrfToken = $_POST['csrf_token_form'] ?? '';
if (!is_string($csrfToken) || !CsrfUtils::verifyCsrfToken($csrfToken, session: $session)) {
    http_response_code(403);
    echo json_encode(['error' => 'invalid_csrf']);
    exit;
}

if (!AclMain::aclCheckCore('patients', 'med')) {
    http_response_code(403);
    echo json_encode(['error' => 'missing_patient_read_acl']);
    exit;
}

$pid = filter_input(INPUT_POST, 'pid', FILTER_VALIDATE_INT);
$patientUuid = $_POST['patient_uuid'] ?? '';
if (!$pid || !is_string($patientUuid) || $patientUuid === '') {
    http_response_code(400);
    echo json_encode(['error' => 'invalid_patient_context']);
    exit;
}

$row = sqlQuery('SELECT uuid FROM patient_data WHERE pid = ?', [$pid]);
if (empty($row['uuid']) || UuidRegistry::uuidToString($row['uuid']) !== $patientUuid) {
    http_response_code(403);
    echo json_encode(['error' => 'patient_context_mismatch']);
    exit;
}

$encounterId = filter_input(INPUT_POST, 'encounter_id', FILTER_VALIDATE_INT);
if ($encounterId) {
    $encounterRow = sqlQuery(
        'SELECT encounter FROM form_encounter WHERE pid = ? AND encounter = ?',
        [$pid, $encounterId]
    );
    if (empty($encounterRow['encounter'])) {
        http_response_code(403);
        echo json_encode(['error' => 'encounter_context_mismatch']);
        exit;
    }
}

$secret = getenv('COPILOT_BOOTSTRAP_SECRET') ?: 'dev-copilot-bootstrap-secret';
$payload = [
    'patient_uuid' => $patientUuid,
    'pid' => $pid,
    'encounter_id' => $encounterId ?: null,
    'physician_id' => (int) ($session->get('authUserID') ?? 0),
    'username' => (string) ($session->get('authUser') ?? ''),
    'exp' => time() + 300,
    'nonce' => bin2hex(random_bytes(16)),
];
$payloadJson = json_encode($payload, JSON_THROW_ON_ERROR);
$payloadPart = rtrim(strtr(base64_encode($payloadJson), '+/', '-_'), '=');
$signature = hash_hmac('sha256', $payloadPart, $secret, true);
$signaturePart = rtrim(strtr(base64_encode($signature), '+/', '-_'), '=');

echo json_encode([
    'assertion' => $payloadPart . '.' . $signaturePart,
    'expires_in' => 300,
], JSON_THROW_ON_ERROR);
