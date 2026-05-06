<?php

/**
 * Signed Clinical Co-Pilot document binary bridge for embedded OpenEMR sessions.
 *
 * @package   OpenEMR
 * @link      https://www.open-emr.org
 * @license   https://github.com/openemr/openemr/blob/master/LICENSE GNU General Public License 3
 */

declare(strict_types=1);

$ignoreAuth = true;

require_once(dirname(__DIR__) . "/globals.php");

use OpenEMR\Common\Database\QueryUtils;
use OpenEMR\Common\Uuid\UuidRegistry;

header('X-Content-Type-Options: nosniff');

if ($_SERVER['REQUEST_METHOD'] !== 'POST') {
    http_response_code(405);
    header('Content-Type: application/json');
    echo json_encode(['error' => 'method_not_allowed']);
    exit;
}

$input = json_decode((string) file_get_contents('php://input'), true);
if (!is_array($input) || empty($input['assertion']) || !is_string($input['assertion'])) {
    http_response_code(400);
    header('Content-Type: application/json');
    echo json_encode(['error' => 'missing_assertion']);
    exit;
}

$payload = verifyCopilotDocumentAssertion($input['assertion']);
if ($payload === null) {
    http_response_code(401);
    header('Content-Type: application/json');
    echo json_encode(['error' => 'invalid_assertion']);
    exit;
}

$patientUuid = (string) ($payload['patient_uuid'] ?? '');
$documentReferenceId = (string) ($payload['document_reference_id'] ?? '');
if ($patientUuid === '' || $documentReferenceId === '') {
    http_response_code(400);
    header('Content-Type: application/json');
    echo json_encode(['error' => 'invalid_payload']);
    exit;
}

$patientRows = QueryUtils::fetchRecords(
    'SELECT pid FROM patient_data WHERE uuid = ?',
    [UuidRegistry::uuidToBytes($patientUuid)]
);
$documentRows = QueryUtils::fetchRecords(
    'SELECT id, foreign_id, mimetype, name FROM documents WHERE uuid = ? AND deleted = 0',
    [UuidRegistry::uuidToBytes($documentReferenceId)]
);
$patientRow = $patientRows[0] ?? [];
$documentRow = $documentRows[0] ?? [];
if (empty($patientRow['pid']) || empty($documentRow['id'])) {
    http_response_code(404);
    header('Content-Type: application/json');
    echo json_encode(['error' => 'not_found']);
    exit;
}
if ((int) $documentRow['foreign_id'] !== (int) $patientRow['pid']) {
    http_response_code(403);
    header('Content-Type: application/json');
    echo json_encode(['error' => 'patient_document_mismatch']);
    exit;
}

$document = new Document((int) $documentRow['id']);
try {
    $documentBytes = $document->get_data();
} catch (Throwable) {
    http_response_code(422);
    header('Content-Type: application/json');
    echo json_encode(['error' => 'document_unavailable']);
    exit;
}
if ($documentBytes === false || $documentBytes === '') {
    http_response_code(422);
    header('Content-Type: application/json');
    echo json_encode(['error' => 'document_unavailable']);
    exit;
}

$mimetype = is_string($documentRow['mimetype']) && $documentRow['mimetype'] !== ''
    ? $documentRow['mimetype']
    : 'application/octet-stream';
$filename = is_string($documentRow['name']) && $documentRow['name'] !== ''
    ? $documentRow['name']
    : 'openemr-document';

header('Content-Type: ' . $mimetype);
header('Content-Disposition: inline; filename="' . addcslashes($filename, "\"\\") . '"');
header('Content-Length: ' . strlen($documentBytes));
echo $documentBytes;

/**
 * @return array<string, mixed>|null
 */
function verifyCopilotDocumentAssertion(string $assertion): ?array
{
    $parts = explode('.', $assertion, 2);
    if (count($parts) !== 2) {
        return null;
    }

    [$payloadPart, $signaturePart] = $parts;
    $secret = getenv('COPILOT_BOOTSTRAP_SECRET') ?: 'dev-copilot-bootstrap-secret';
    $expected = b64urlEncode(hash_hmac('sha256', $payloadPart, $secret, true));
    if (!hash_equals($expected, $signaturePart)) {
        return null;
    }

    $decoded = b64urlDecode($payloadPart);
    if ($decoded === false) {
        return null;
    }
    $payload = json_decode($decoded, true);
    if (!is_array($payload)) {
        return null;
    }
    $expiresAt = (int) ($payload['exp'] ?? 0);
    if ($expiresAt < time()) {
        return null;
    }

    return $payload;
}

function b64urlEncode(string $value): string
{
    return rtrim(strtr(base64_encode($value), '+/', '-_'), '=');
}

function b64urlDecode(string $value): string|false
{
    $padding = str_repeat('=', (4 - strlen($value) % 4) % 4);
    return base64_decode(strtr($value . $padding, '-_', '+/'), true);
}
