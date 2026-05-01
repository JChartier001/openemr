<?php

/**
 * This contains the tab set for encounter forms.
 *
 * @package   OpenEMR
 * @link      https://www.open-emr.org
 * @author    Rod Roark <rod@sunsetsystems.com>
 * @author    Brady Miller <brady.g.miller@gmail.com>
 * @copyright Copyright (c) 2017 Rod Roark <rod@sunsetsystems.com>
 * @copyright Copyright (c) 2018 Brady Miller <brady.g.miller@gmail.com>
 * @license   https://github.com/openemr/openemr/blob/master/LICENSE GNU General Public License 3
 */

require_once(__DIR__ . '/../../globals.php');
require_once("$srcdir/pid.inc.php");
require_once("$srcdir/encounter.inc.php");
require_once("$srcdir/forms.inc.php");

use OpenEMR\Common\Session\SessionWrapperFactory;
use OpenEMR\Common\Acl\AclMain;
use OpenEMR\Common\Csrf\CsrfUtils;
use OpenEMR\Common\Uuid\UuidRegistry;
use OpenEMR\Core\Header;
use OpenEMR\Core\OEGlobalsBag;
use OpenEMR\Tabs\TabsWrapper;

$session = SessionWrapperFactory::getInstance()->getActiveSession();

if (isset($_GET["set_encounter"])) {
    // The billing page might also be setting a new pid.
    if (isset($_GET["set_pid"])) {
        $set_pid = $_GET["set_pid"];
    } elseif (isset($_GET["pid"])) {
        $set_pid = $_GET["pid"];
    } else {
        $set_pid = false;
    }

    if ($set_pid && $set_pid != $session->get("pid")) {
        setpid($set_pid);
    }

    setencounter($_GET["set_encounter"]);
}

$tabset = new TabsWrapper('enctabs');
$tabset->declareInitialTab(
    xl('Summary'),
    "<iframe class='w-100' style='height:94.5vh;border: 0;' src='forms.php'>" . xlt('Problem loading.') . "</iframe>"
);
// We might have been invoked to load a particular encounter form.
// In that case it will be the second tab, and removable.
if (!empty($_GET['formname'])) {
    $url = $rootdir . "/patient_file/encounter/load_form.php?formname=" . attr_url($_GET['formname']);
    $tabset->declareInitialTab(
        $_GET['formdesc'],
        "<iframe name='enctabs-2' class='w-100' style='height:94.5vh;border: 0;' src='$url'>" . xlt('Problem loading.') . "</iframe>",
        true
    );
}

// This is for making the page title which will be picked up as the tab label.
$dateres = getEncounterDateByEncounter($encounter);
$encounter_date = date("Y-m-d", strtotime((string) $dateres["date"]));
?>
<!DOCTYPE html>
<html>
<head>
<title><?php echo text(oeFormatShortDate($encounter_date)) . ' ' . xlt('Encounter'); ?></title>
    <?php Header::setupHeader(); ?>
<?php echo $tabset->genCss(); ?>
<?php echo $tabset->genJavaScript(); ?>
<script>

$(function () {
  // Initialize support for the tab set.
  twSetup('enctabs');
});

// This is called to refresh encounter display data after something has changed it.
// Currently only the encounter summary tab will be refreshed.
function refreshVisitDisplay() {
  for (var i = 0; i < window.frames.length; ++i) {
    if (window.frames[i].refreshVisitDisplay) {
      window.frames[i].refreshVisitDisplay();
    }
  }
}

// Called from the individual iframes when their forms want to close.
// The iframe window name is passed and identifies which tab it is.
// The "refresh" argument indicates if encounter data may have changed.
function closeTab(winname, refresh) {
  twCloseTab('enctabs', winname);
  if (refresh) {
    refreshVisitDisplay();
  }
}

</script>
</head>
<body class='m-0'>
<?php echo $tabset->genHtml(); ?>
<?php
$copilotPid = (int) ($pid ?? 0);
$copilotEncounterId = (int) ($encounter ?? 0);
$copilotCanReadPatientData = $copilotPid > 0
    && $copilotEncounterId > 0
    && AclMain::aclCheckCore('patients', 'med');
if ($copilotCanReadPatientData) {
    $copilotPatient = sqlQuery("SELECT uuid, fname, lname FROM patient_data WHERE pid = ?", [$copilotPid]);
    $copilotEncounter = sqlQuery(
        "SELECT encounter FROM form_encounter WHERE pid = ? AND encounter = ?",
        [$copilotPid, $copilotEncounterId]
    );
    $copilotPatientUuid = '';
    if (!empty($copilotPatient['uuid'])) {
        $copilotPatientUuid = UuidRegistry::uuidToString($copilotPatient['uuid']);
    }
    $copilotCanRender = !empty($copilotPatientUuid) && !empty($copilotEncounter['encounter']);
    if ($copilotCanRender) {
        $copilotEnvUrl = getenv('COPILOT_AGENT_URL') ?: '';
        $copilotGlobalUrl = (string) (OEGlobalsBag::getInstance()->get('copilot_agent_url') ?? '');
        $copilotHost = strtolower((string) ($_SERVER['HTTP_HOST'] ?? ''));
        $copilotIsLocal = str_starts_with($copilotHost, 'localhost') || str_starts_with($copilotHost, '127.0.0.1');
        $copilotAgentUrl = $copilotEnvUrl
            ?: ($copilotGlobalUrl
                ?: ($copilotIsLocal
                    ? 'http://localhost:8000'
                    : 'https://clinical-copilot-production-14c2.up.railway.app'));
        $copilotWebRoot = OEGlobalsBag::getInstance()->getWebRoot();
        $copilotPhysicianId = (int) ($session->get('authUserID') ?? 0);
        ?>
        <link rel="stylesheet" href="<?php echo attr($copilotWebRoot); ?>/interface/copilot/drawer.css?v=<?php echo attr((string) filemtime($GLOBALS['fileroot'] . '/interface/copilot/drawer.css')); ?>">
        <button id="copilot-toggle" type="button" title="Open Clinical Co-Pilot">Co-Pilot</button>
        <aside id="copilot-drawer" aria-label="Clinical Co-Pilot">
            <div class="cp-head">
                <div class="cp-head-titles">
                    <h2>Clinical Co-Pilot</h2>
                    <span class="cp-patient"><?php echo text(trim(($copilotPatient['fname'] ?? '') . ' ' . ($copilotPatient['lname'] ?? ''))); ?></span>
                </div>
                <button type="button" class="cp-close" aria-label="Close drawer">&times;</button>
            </div>
            <div class="cp-quick-actions">
                <button type="button" data-query="Summarize this encounter">Encounter brief</button>
                <button type="button" data-query="What is missing before I close this encounter?">Close check</button>
                <button type="button" data-query="Draft assessment and plan from this encounter">Draft A/P</button>
                <button type="button" class="cp-reset" title="Start a new session">New session</button>
            </div>
            <section class="cp-thread" aria-live="polite">
                <div class="cp-empty">Open the co-pilot when you need encounter context.</div>
            </section>
            <form class="cp-composer">
                <textarea class="cp-query" rows="2" placeholder="Ask about this encounter..." required></textarea>
                <button type="submit" class="cp-send">Send</button>
            </form>
        </aside>
        <script>
            window.CLINICAL_COPILOT_CONTEXT = {
                patientUuid: <?php echo js_escape($copilotPatientUuid); ?>,
                pid: <?php echo js_escape($copilotPid); ?>,
                encounterId: <?php echo js_escape($copilotEncounterId); ?>,
                physicianId: <?php echo js_escape($copilotPhysicianId); ?>,
                agentBaseUrl: <?php echo js_escape($copilotAgentUrl); ?>,
                bootstrapUrl: <?php echo js_escape($copilotWebRoot . '/interface/copilot/bootstrap.php'); ?>,
                csrfToken: <?php echo js_escape(CsrfUtils::collectCsrfToken(session: $session)); ?>,
                canReadPatientData: true,
                mode: "encounter",
                autoOpen: false
            };
        </script>
        <script src="<?php echo attr($copilotWebRoot); ?>/interface/copilot/drawer.js?v=<?php echo attr((string) filemtime($GLOBALS['fileroot'] . '/interface/copilot/drawer.js')); ?>"></script>
        <?php
    }
}
?>
</body>
</html>
