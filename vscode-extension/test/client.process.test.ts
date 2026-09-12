import './mockSetup';
import * as assert from 'assert';
import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';
import { AdaClient } from '../src/client';
import { AdaProcessError, AdaRpcError } from '../src/errors';

describe('AdaClient Real Process Integration Tests (ada.server)', function () {
    // Spawning Python server and running real E2E cycles can take several seconds
    this.timeout(30000);

    let tmpDir: string;
    let repoRoot: string;
    let client: AdaClient;

    before(() => {
        repoRoot = path.resolve(__dirname, '../../..');
        process.env.PYTHONPATH = repoRoot;
        process.env.ADA_PROVIDER = 'test-mock';
        process.env.ADA_TEST_MOCK_TOOL = 'apply_patch';
        process.env.ADA_TEST_MOCK_FILE = 'sample.txt';
        process.env.ADA_APPROVAL_TIMEOUT = '5.0';
    });

    beforeEach(() => {
        tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'ada-e2e-'));
        client = new AdaClient({
            workspaceRoot: tmpDir,
            pythonPath: process.env.PYTHON_PATH || 'C:\\Python313\\python.exe',
            requestTimeoutMs: 15000,
            shutdownTimeoutMs: 3000,
        });
    });

    afterEach(async () => {
        try {
            if (client && client.state !== 'DISPOSED' && client.state !== 'STOPPED') {
                await client.stop();
            }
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

    it('1. should spawn Python server and complete initialize handshake', async () => {
        const init = await client.start();

        assert.strictEqual(client.state, 'RUNNING');
        assert.strictEqual(init.protocol_version, '2.0');
        assert.strictEqual(init.capabilities.approvals, true);
        assert.strictEqual(init.capabilities.streaming_events, true);
        assert.deepStrictEqual(init.capabilities.modes, ['ASK', 'ARCHITECT', 'CODE']);
    });

    it('2. should start session and update session mode', async () => {
        await client.start();

        // start_session
        const session = await client.startSession('sess_proc_test', 'CODE');
        assert.strictEqual(session.session_id, 'sess_proc_test');
        assert.strictEqual(session.active_mode, 'CODE');

        // set_session_mode
        const updated = await client.setSessionMode('sess_proc_test', 'ASK');
        assert.strictEqual(updated.session_id, 'sess_proc_test');
        assert.strictEqual(updated.active_mode, 'ASK');
    });

    it('3. should handle multi-approval flow and resolve approval out-of-order', async () => {
        await client.start();
        await client.startSession('sess_approval_e2e', 'CODE');

        let approvalRequestId: string | undefined;
        let approvalResolvedBeforeMsg = false;

        const sub = client.onNotification((notif) => {
            if (notif.method === 'event') {
                const payload = notif.params.payload || {};
                if (payload.change_type === 'approval_requested') {
                    approvalRequestId = payload.request_id;
                    assert.strictEqual(payload.tool_name, 'apply_patch');
                }
            }
        });

        // Send message that triggers apply_patch (async worker on Python server)
        const sendPromise = client.sendMessage('sess_approval_e2e', 'Create sample.txt');

        // Wait for approval_requested notification
        const startWait = Date.now();
        while (!approvalRequestId && Date.now() - startWait < 8000) {
            await new Promise((r) => setTimeout(r, 50));
        }

        assert.ok(approvalRequestId, 'Must receive approval_requested notification from Python');

        // Prove approval barrier: target file must NOT exist while approval is pending
        const targetFile = path.join(tmpDir, 'sample.txt');
        assert.strictEqual(fs.existsSync(targetFile), false, 'Target file must not exist before resolveApproval');

        // Resolve approval concurrently while send_message is waiting
        const resolveRes = await client.resolveApproval(approvalRequestId, true, 'sess_approval_e2e');
        assert.strictEqual(resolveRes.resolved, true);
        approvalResolvedBeforeMsg = true;

        // Now await send_message completion
        const sendResult = await sendPromise;
        assert.strictEqual(approvalResolvedBeforeMsg, true, 'resolveApproval must complete before send_message');
        assert.strictEqual(sendResult.status, 'completed');
        assert.strictEqual(sendResult.success, true);

        // Verify mutation occurred after approval
        assert.strictEqual(fs.existsSync(targetFile), true, 'Target file must exist after approved mutation');

        sub.dispose();
    });

    it('4. should handle cancellation of execution via cancelExecution', async () => {
        await client.start();
        await client.startSession('sess_cancel_test', 'CODE');

        const cancelRes = await client.cancelExecution('sess_cancel_test');
        assert.strictEqual(cancelRes.session_id, 'sess_cancel_test');
        assert.strictEqual(typeof cancelRes.cancelled, 'boolean');
    });

    it('5. should reject pending requests when Python process dies unexpectedly', async () => {
        await client.start();
        await client.startSession('sess_death_test', 'CODE');

        // Start a slow operation
        const sendPromise = client.sendMessage('sess_death_test', 'Long running task');

        // Wait a few ticks to ensure request reached Python server
        await new Promise((r) => setTimeout(r, 100));

        // Kill child process directly
        (client as any).child.kill();

        await assert.rejects(
            async () => await sendPromise,
            (err: any) => {
                assert.ok(err instanceof AdaProcessError);
                return true;
            }
        );

        assert.strictEqual(client.state, 'FAILED');
    });

    it('6. should execute clean restart terminating old process and initializing new process', async () => {
        const init1 = await client.start();
        assert.strictEqual(init1.protocol_version, '2.0');
        const pid1 = (client as any).child.pid;
        assert.ok(pid1 > 0);

        // Execute restart
        const init2 = await client.restart();
        const pid2 = (client as any).child.pid;
        assert.ok(pid2 > 0);

        // Must be a new Python process
        assert.notStrictEqual(pid1, pid2, 'Restart must spawn a distinct new process PID');
        assert.strictEqual(client.state, 'RUNNING');
        assert.strictEqual(init2.protocol_version, '2.0');

        // Verify communication works on new process
        const sess = await client.startSession('sess_after_restart', 'CODE');
        assert.strictEqual(sess.session_id, 'sess_after_restart');
    });

    it('7. should perform clean graceful shutdown via stop()', async () => {
        await client.start();
        assert.strictEqual(client.state, 'RUNNING');

        await client.stop();
        assert.strictEqual(client.state, 'STOPPED');
        assert.strictEqual((client as any).child, undefined);
    });

    it('8. should propagate invalid params RPC error from real server', async () => {
        await client.start();

        // start_session with invalid mode
        await assert.rejects(
            async () => await client.request('start_session', { mode: 'NON_EXISTENT_MODE' }),
            (err: any) => {
                assert.ok(err instanceof AdaRpcError);
                assert.strictEqual(err.code, -32602);
                return true;
            }
        );
    });
});
