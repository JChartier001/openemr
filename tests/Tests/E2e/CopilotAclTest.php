<?php

/**
 * Clinical Co-Pilot ACL rendering tests.
 *
 * @package   OpenEMR
 * @link      https://www.open-emr.org
 * @author    OpenEMR Contributors
 * @copyright Copyright (c) 2026 OpenEMR Contributors
 * @license   https://github.com/openemr/openemr/blob/master/LICENSE GNU General Public License 3
 */

declare(strict_types=1);

namespace OpenEMR\Tests\E2e;

use OpenEMR\Tests\E2e\Base\BaseTrait;
use OpenEMR\Tests\E2e\Login\LoginTestData;
use OpenEMR\Tests\E2e\Login\LoginTrait;
use PHPUnit\Framework\Attributes\Test;
use Symfony\Component\Panther\PantherTestCase;

class CopilotAclTest extends PantherTestCase
{
    use BaseTrait;
    use LoginTrait;

    private $crawler;

    #[Test]
    public function testClinicalReadUserSeesCopilotDrawer(): void
    {
        $this->base();
        try {
            $this->login(LoginTestData::username, LoginTestData::password);
            $this->openSeedPatientDashboard();

            $state = $this->copilotDomState();
            $this->assertTrue($state['context'], 'Clinical-read user should receive Co-Pilot patient context.');
            $this->assertTrue($state['drawer'], 'Clinical-read user should see the Co-Pilot drawer.');
            $this->assertTrue($state['toggle'], 'Clinical-read user should see the Co-Pilot toggle.');
        } finally {
            $this->client->quit();
        }
    }

    #[Test]
    public function testSchedulingOnlyUserDoesNotSeeCopilotDrawer(): void
    {
        $this->base();
        try {
            $this->login('receptionist', 'receptionist');
            $this->openSeedPatientDashboard();

            $state = $this->copilotDomState();
            $this->assertFalse($state['context'], 'Scheduling-only user should not receive Co-Pilot patient context.');
            $this->assertFalse($state['drawer'], 'Scheduling-only user should not see the Co-Pilot drawer.');
            $this->assertFalse($state['toggle'], 'Scheduling-only user should not see the Co-Pilot toggle.');
        } finally {
            $this->client->quit();
        }
    }

    /**
     * @return array{context: bool, drawer: bool, toggle: bool}
     */
    private function copilotDomState(): array
    {
        $state = $this->client->executeScript(<<<'JS'
            return {
                context: Boolean(window.CLINICAL_COPILOT_CONTEXT),
                drawer: Boolean(document.getElementById('copilot-drawer')),
                toggle: Boolean(document.getElementById('copilot-toggle')),
            };
        JS);

        $this->assertIsArray($state);

        return [
            'context' => (bool) ($state['context'] ?? false),
            'drawer' => (bool) ($state['drawer'] ?? false),
            'toggle' => (bool) ($state['toggle'] ?? false),
        ];
    }

    private function openSeedPatientDashboard(): void
    {
        $this->crawler = $this->client->request(
            'GET',
            '/interface/patient_file/summary/demographics.php?set_pid=2&testing_mode=1'
        );
        $this->client->waitFor('//*[contains(text(), "Medical Record Dashboard - Susan")]');
    }
}
