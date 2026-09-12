import './mockSetup';
import * as assert from 'assert';
import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';
import { AdaSessionController } from '../src/sessionController';
import { AdaNotification } from '../src/protocol';

describe('AdaSessionController Real Process Integration Tests (ada.server)', function () {
    this.timeout(30000);

    let tmpDir: string;
    let repoRoot: string;
    let controller: AdaSessionController;

    before(() => {
        repoRoot = path.resolve(__dirname, '../../..');
        process.env.PYTHONPATH = repoRoot;
        process.env.ADA_PROVIDER = 'test-mock';
        process.env.ADA_TEST_MOCK_TOOL = 'apply_patch';
        process.env.ADA_TEST_MOCK_FILE = 'sample.txt';
        process.env.ADA_APPROVAL_TIMEOUT = '5.0';
    });

    beforeEach(() => {
        tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'ada-ctrl-e2e-'));
        controller = new AdaSessionController({
            workspaceRoot: tmpDir,
            pythonPath: process.env.PYTHON_PATH || 'C:\\Python313\\python.exe',
            requestTimeoutMs: 15000,
            shutdownTimeoutMs: 3000,
            defaultMode: 'CODE',
        });
    });

    afterEach(async () => {
        try {
            if (controller && controller.state !== 'DISPOSED' && controller.state !== 'STOPPED') {
                await controller.stop();
            }
            controller.dispose();
        } catch {
            // Ignore cleanup errors
        }

        try {
            if (fs.existsSync(tmpDir)) {
                fs.rmSync(tmpDir, { recursive: true, force: true });
            }
        } catch {
            // Ignore tmpdir rm errors
        }
    });

    it('1. should start session on real Python server and populate sessionInfo', async () => {
        const info = await controller.start();

        assert.strictEqual(controller.state, 'RUNNING');
        assert.ok(info.sessionId, 'Session ID must be non-empty');
        assert.strictEqual(info.activeMode, 'CODE');
        assert.ok(info.workspaceRoot, 'Workspace root must be set');
    });

    it('2. should set session mode on real server and reflect it locally', async () => {
        await controller.start();

        const updatedMode = await controller.setMode('ASK');
        assert.strictEqual(updatedMode, 'ASK');
        assert.strictEqual(controller.sessionInfo?.activeMode, 'ASK');
    });

    it('3. should execute sendMessage against real ADA server and capture streaming events', async () => {
        await controller.start();

        const events: AdaNotification[] = [];
        controller.onEvent((n) => events.push(n));
        controller.onApprovalRequested(async (req) => {
            await controller.resolveApproval(req.requestId, true);
        });

        const result = await controller.sendMessage('Hello ADA Core');

        assert.strictEqual(controller.state, 'RUNNING');
        assert.strictEqual(result.success, true);
        assert.ok(events.length > 0, 'Must have received events from EventStream');
        assert.ok(
            events.some((e) => e.params.event_type === 'message_received' || e.params.event_type === 'session_started'),
            'Must contain expected Core event types'
        );
    });

    it('4. should handle approval flow with real PendingApprovalStore', async () => {
        await controller.start();

        let approvalReceived = false;
        controller.onApprovalRequested(async (req) => {
            approvalReceived = true;
            assert.ok(req.requestId);
            assert.strictEqual(req.toolName, 'apply_patch');
            // Resolve approval affirmatively
            await controller.resolveApproval(req.requestId, true);
        });

        // Send a message that triggers the mock tool apply_patch
        const result = await controller.sendMessage('Trigger patch');

        assert.strictEqual(result.success, true);
        assert.strictEqual(approvalReceived, true, 'Approval callback must have been triggered');
        assert.strictEqual(controller.pendingApprovals.size, 0, 'No pending approvals remaining');
    });

    it('5. should execute clean restart with new process and new sessionId', async () => {
        const initial = await controller.start();
        const firstSid = initial.sessionId;

        const restarted = await controller.restart();

        assert.strictEqual(controller.state, 'RUNNING');
        assert.notStrictEqual(restarted.sessionId, firstSid, 'Restarted session must have new sessionId');
    });

    it('6. should gracefully stop and clean up process', async () => {
        await controller.start();
        assert.strictEqual(controller.state, 'RUNNING');

        await controller.stop();
        assert.strictEqual(controller.state, 'STOPPED');
        assert.strictEqual(controller.sessionInfo, undefined);
    });
});
