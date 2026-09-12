import * as assert from 'assert';
import {
    AdaSessionController,
    SessionControllerState,
    PendingApprovalRequest,
} from '../src/sessionController';
import {
    IAdaClient,
    ClientState,
    InitializeResult,
    StartSessionResult,
    SendMessageResult,
    AdaNotification,
    IDisposable,
} from '../src/protocol';
import {
    AdaInvalidStateError,
    AdaRpcError,
    AdaProcessError,
} from '../src/errors';

class MockAdaClient implements IAdaClient {
    public state: ClientState = 'STOPPED';
    public startCalls = 0;
    public stopCalls = 0;
    public restartCalls = 0;
    public closeSessionCalls: string[] = [];
    public cancelExecutionCalls: string[] = [];
    public resolveApprovalCalls: { requestId: string; approved: boolean; sessionId?: string }[] = [];
    public setSessionModeCalls: { sessionId: string; mode: string }[] = [];
    public sendMessageCalls: { sessionId: string; prompt: string }[] = [];

    public startDelayMs = 0;
    public failStart = false;
    public failSendMessage = false;
    public nextSessionId = 'test-session-123';
    public nextMode = 'CODE';

    private notificationListeners: ((n: AdaNotification) => void)[] = [];
    private errorListeners: ((err: any) => void)[] = [];

    async start(): Promise<InitializeResult> {
        this.startCalls++;
        if (this.startDelayMs > 0) {
            await new Promise((resolve) => setTimeout(resolve, this.startDelayMs));
        }
        if (this.failStart) {
            this.state = 'FAILED';
            throw new Error('Mock client start failure');
        }
        this.state = 'RUNNING';
        return {
            protocol_version: '2.0',
            server_version: '0.4.8.4',
            capabilities: {
                modes: ['ASK', 'ARCHITECT', 'CODE'],
                approvals: true,
                streaming_events: true,
            },
            workspace: '/test/workspace',
        };
    }

    async stop(): Promise<void> {
        this.stopCalls++;
        this.state = 'STOPPED';
    }

    async restart(): Promise<InitializeResult> {
        this.restartCalls++;
        this.nextSessionId = 'test-session-456';
        this.state = 'RUNNING';
        return {
            protocol_version: '2.0',
            server_version: '0.4.8.4',
            capabilities: {
                modes: ['ASK', 'ARCHITECT', 'CODE'],
                approvals: true,
                streaming_events: true,
            },
            workspace: '/test/workspace',
        };
    }

    async request<T = any>(_method: string, _params?: Record<string, any>): Promise<T> {
        return {} as T;
    }

    async startSession(sessionId?: string, mode?: 'ASK' | 'ARCHITECT' | 'CODE'): Promise<StartSessionResult> {
        const sid = sessionId || this.nextSessionId;
        const m = mode || this.nextMode;
        return {
            session_id: sid,
            active_mode: m,
            workspace_path: '/test/workspace',
        };
    }

    async setSessionMode(sessionId: string, mode: 'ASK' | 'ARCHITECT' | 'CODE'): Promise<{ session_id: string; active_mode: string }> {
        this.setSessionModeCalls.push({ sessionId, mode });
        this.nextMode = mode;
        return { session_id: sessionId, active_mode: mode };
    }

    async sendMessage(sessionId: string, prompt: string): Promise<SendMessageResult> {
        this.sendMessageCalls.push({ sessionId, prompt });
        if (this.failSendMessage) {
            throw new AdaRpcError(-32603, 'Internal execution error in Core');
        }
        return {
            session_id: sessionId,
            success: true,
            status: 'completed',
            output: `Executed: ${prompt}`,
            summary: `Executed: ${prompt}`,
            mode_used: this.nextMode,
            iterations: 1,
            errors: [],
            metadata: {},
        };
    }

    async resolveApproval(requestId: string, approved: boolean, sessionId?: string): Promise<{ request_id: string; resolved: boolean }> {
        this.resolveApprovalCalls.push({ requestId, approved, sessionId });
        return { request_id: requestId, resolved: true };
    }

    async cancelExecution(sessionId: string): Promise<{ session_id: string; cancelled: boolean }> {
        this.cancelExecutionCalls.push(sessionId);
        return { session_id: sessionId, cancelled: true };
    }

    async closeSession(sessionId: string): Promise<{ session_id: string; closed: boolean }> {
        this.closeSessionCalls.push(sessionId);
        return { session_id: sessionId, closed: true };
    }

    onNotification(listener: (notification: AdaNotification) => void): IDisposable {
        this.notificationListeners.push(listener);
        return {
            dispose: () => {
                const idx = this.notificationListeners.indexOf(listener);
                if (idx !== -1) {
                    this.notificationListeners.splice(idx, 1);
                }
            },
        };
    }

    onError(listener: (error: any) => void): IDisposable {
        this.errorListeners.push(listener);
        return {
            dispose: () => {
                const idx = this.errorListeners.indexOf(listener);
                if (idx !== -1) {
                    this.errorListeners.splice(idx, 1);
                }
            },
        };
    }

    emitNotification(notification: AdaNotification): void {
        for (const l of [...this.notificationListeners]) {
            l(notification);
        }
    }

    emitError(error: any): void {
        for (const l of [...this.errorListeners]) {
            l(error);
        }
    }

    dispose(): void {
        this.state = 'DISPOSED';
        this.notificationListeners = [];
        this.errorListeners = [];
    }
}

describe('AdaSessionController Unit Tests', () => {
    let mockClient: MockAdaClient;
    let controller: AdaSessionController;

    beforeEach(() => {
        mockClient = new MockAdaClient();
        controller = new AdaSessionController({
            workspaceRoot: '/test/workspace',
            client: mockClient,
            defaultMode: 'CODE',
        });
    });

    afterEach(() => {
        controller.dispose();
    });

    describe('1. Lifecycle & Transitions', () => {
        it('should initialize in STOPPED state', () => {
            assert.strictEqual(controller.state, 'STOPPED');
            assert.strictEqual(controller.sessionInfo, undefined);
            assert.strictEqual(controller.pendingApprovals.size, 0);
        });

        it('should transition STOPPED -> STARTING -> RUNNING on start()', async () => {
            const states: SessionControllerState[] = [];
            controller.onStateChange((e) => states.push(e.currentState));

            const info = await controller.start();

            assert.strictEqual(controller.state, 'RUNNING');
            assert.strictEqual(info.sessionId, 'test-session-123');
            assert.strictEqual(info.activeMode, 'CODE');
            assert.strictEqual(info.workspaceRoot, '/test/workspace');
            assert.deepStrictEqual(states, ['STARTING', 'RUNNING']);
        });

        it('should return exact same promise instance for concurrent start() calls', async () => {
            mockClient.startDelayMs = 20;

            const p1 = controller.start();
            const p2 = controller.start();

            assert.strictEqual(p1, p2, 'Concurrent start() calls must share promise reference');
            const [r1, r2] = await Promise.all([p1, p2]);
            assert.strictEqual(r1.sessionId, r2.sessionId);
            assert.strictEqual(mockClient.startCalls, 1, 'Client start must only be called once');
        });

        it('should be a no-op returning current sessionInfo if already RUNNING', async () => {
            const s1 = await controller.start();
            const s2 = await controller.start();

            assert.strictEqual(s1, s2);
            assert.strictEqual(mockClient.startCalls, 1);
        });

        it('should transition RUNNING -> STOPPING -> STOPPED on stop()', async () => {
            await controller.start();

            const states: SessionControllerState[] = [];
            controller.onStateChange((e) => states.push(e.currentState));

            await controller.stop();

            assert.strictEqual(controller.state, 'STOPPED');
            assert.strictEqual(controller.sessionInfo, undefined);
            assert.deepStrictEqual(states, ['STOPPING', 'STOPPED']);
            assert.strictEqual(mockClient.stopCalls, 1);
            assert.ok(mockClient.closeSessionCalls.includes('test-session-123'));
        });

        it('should wait for in-flight start() when stop() is invoked during STARTING', async () => {
            mockClient.startDelayMs = 30;

            const startPromise = controller.start();
            assert.strictEqual(controller.state, 'STARTING');

            const stopPromise = controller.stop();
            await Promise.all([startPromise.catch(() => {}), stopPromise]);

            assert.strictEqual(controller.state, 'STOPPED');
            assert.strictEqual(controller.sessionInfo, undefined);
        });

        it('should perform clean restart with new session identity', async () => {
            await controller.start();
            const initialSid = controller.sessionInfo?.sessionId;

            const states: SessionControllerState[] = [];
            controller.onStateChange((e) => states.push(e.currentState));

            const newInfo = await controller.restart();

            assert.strictEqual(controller.state, 'RUNNING');
            assert.notStrictEqual(newInfo.sessionId, initialSid, 'New session must have distinct sessionId');
            assert.strictEqual(newInfo.sessionId, 'test-session-456');
            assert.strictEqual(mockClient.restartCalls, 1);
            assert.ok(states.includes('STARTING'));
            assert.ok(states.includes('RUNNING'));
        });

        it('should share single promise instance for concurrent restart() calls', async () => {
            await controller.start();

            const p1 = controller.restart();
            const p2 = controller.restart();

            assert.strictEqual(p1, p2, 'Concurrent restart() calls must share promise reference');
            const [r1, r2] = await Promise.all([p1, p2]);
            assert.strictEqual(r1.sessionId, r2.sessionId);
            assert.strictEqual(mockClient.restartCalls, 1);
        });

        it('should clean up and prevent operations on dispose()', async () => {
            await controller.start();
            controller.dispose();

            assert.strictEqual(controller.state, 'DISPOSED');
            assert.strictEqual(mockClient.state, 'DISPOSED');

            await assert.rejects(
                () => controller.start(),
                AdaInvalidStateError,
                'Cannot start disposed controller'
            );
            await assert.rejects(
                () => controller.sendMessage('test'),
                AdaInvalidStateError,
                'Cannot send message on disposed controller'
            );
        });
    });

    describe('2. Session & Mode Management', () => {
        it('should update active mode via setMode()', async () => {
            await controller.start();
            assert.strictEqual(controller.sessionInfo?.activeMode, 'CODE');

            const newMode = await controller.setMode('ARCHITECT');

            assert.strictEqual(newMode, 'ARCHITECT');
            assert.strictEqual(controller.sessionInfo?.activeMode, 'ARCHITECT');
            assert.deepStrictEqual(mockClient.setSessionModeCalls, [
                { sessionId: 'test-session-123', mode: 'ARCHITECT' },
            ]);
        });

        it('should reflect mode changed notification from Python Core without taking authority', async () => {
            await controller.start();

            mockClient.emitNotification({
                method: 'event',
                params: {
                    session_id: 'test-session-123',
                    event_type: 'state_change',
                    payload: {
                        change_type: 'mode_changed',
                        old_mode: 'CODE',
                        new_mode: 'ASK',
                    },
                    timestamp: '2026-09-12T12:00:00Z',
                },
            });

            assert.strictEqual(controller.sessionInfo?.activeMode, 'ASK');
        });

        it('should reject setMode() when controller is STOPPED', async () => {
            await assert.rejects(
                () => controller.setMode('ASK'),
                AdaInvalidStateError
            );
        });
    });

    describe('3. Execution & Gating', () => {
        it('should execute sendMessage() transitioning RUNNING -> EXECUTING -> RUNNING', async () => {
            await controller.start();

            const states: SessionControllerState[] = [];
            controller.onStateChange((e) => states.push(e.currentState));

            const res = await controller.sendMessage('Fix the login bug');

            assert.strictEqual(res.success, true);
            assert.strictEqual(res.output, 'Executed: Fix the login bug');
            assert.strictEqual(controller.state, 'RUNNING');
            assert.deepStrictEqual(states, ['EXECUTING', 'RUNNING']);
        });

        it('should reject concurrent sendMessage() while EXECUTING', async () => {
            await controller.start();

            // Simulate slow execution
            mockClient.sendMessage = async () => {
                await new Promise((r) => setTimeout(r, 40));
                return {
                    session_id: 'test-session-123',
                    success: true,
                    status: 'completed',
                    output: 'done',
                    summary: 'done',
                    mode_used: 'CODE',
                    iterations: 1,
                    errors: [],
                    metadata: {},
                };
            };

            const p1 = controller.sendMessage('First task');
            assert.strictEqual(controller.state, 'EXECUTING');

            await assert.rejects(
                () => controller.sendMessage('Second task concurrent'),
                AdaInvalidStateError,
                'Should reject second message during execution'
            );

            await p1;
            assert.strictEqual(controller.state, 'RUNNING');
        });

        it('should reject empty or whitespace-only prompt', async () => {
            await controller.start();

            await assert.rejects(
                () => controller.sendMessage(''),
                AdaInvalidStateError
            );
            await assert.rejects(
                () => controller.sendMessage('   '),
                AdaInvalidStateError
            );
        });

        it('should reject sendMessage() when STOPPED', async () => {
            await assert.rejects(
                () => controller.sendMessage('Hello ADA'),
                AdaInvalidStateError
            );
        });

        it('should cancel execution via cancel()', async () => {
            await controller.start();

            // When not executing, cancel returns false safely
            const cancelledWhenIdle = await controller.cancel();
            assert.strictEqual(cancelledWhenIdle, false);

            // While executing
            mockClient.sendMessage = async () => {
                await new Promise((r) => setTimeout(r, 30));
                return {
                    session_id: 'test-session-123',
                    success: false,
                    status: 'cancelled',
                    output: '',
                    summary: '',
                    mode_used: 'CODE',
                    iterations: 0,
                    errors: [],
                    metadata: {},
                };
            };

            const execPromise = controller.sendMessage('Long task');
            const cancelPromise = controller.cancel();

            const [cancelled, result] = await Promise.all([cancelPromise, execPromise]);
            assert.strictEqual(cancelled, true);
            assert.strictEqual(result.status, 'cancelled');
            assert.ok(mockClient.cancelExecutionCalls.includes('test-session-123'));
            assert.strictEqual(controller.state, 'RUNNING');
        });

        it('should propagate RPC execution error and return to RUNNING state', async () => {
            await controller.start();
            mockClient.failSendMessage = true;

            await assert.rejects(
                () => controller.sendMessage('Task that fails'),
                AdaRpcError
            );

            assert.strictEqual(controller.state, 'RUNNING', 'State must return to RUNNING after error');
        });
    });

    describe('4. Events & Isolation', () => {
        it('should passthrough events for active session', async () => {
            await controller.start();

            const received: AdaNotification[] = [];
            controller.onEvent((n) => received.push(n));

            const testNotif: AdaNotification = {
                method: 'event',
                params: {
                    session_id: 'test-session-123',
                    event_type: 'step_start',
                    payload: { step_index: 0, description: 'Analyze files' },
                    timestamp: '2026-09-12T12:00:00Z',
                },
            };

            mockClient.emitNotification(testNotif);

            assert.strictEqual(received.length, 1);
            assert.strictEqual(received[0].params.event_type, 'step_start');
        });

        it('should discard stale events belonging to a previous or mismatched session', async () => {
            await controller.start();

            const received: AdaNotification[] = [];
            controller.onEvent((n) => received.push(n));

            const staleNotif: AdaNotification = {
                method: 'event',
                params: {
                    session_id: 'old-stale-session-999',
                    event_type: 'step_complete',
                    payload: {},
                    timestamp: '2026-09-12T11:00:00Z',
                },
            };

            mockClient.emitNotification(staleNotif);

            assert.strictEqual(received.length, 0, 'Stale event must be discarded');
        });

        it('should transition to FAILED and clear state when client emits fatal process error', async () => {
            await controller.start();

            const errors: Error[] = [];
            controller.onError((e) => errors.push(e));

            // Simulate process death in client
            mockClient.state = 'FAILED';
            mockClient.emitError(new AdaProcessError('Python process died unexpectedly with exit code 1', 1));

            assert.strictEqual(controller.state, 'FAILED');
            assert.strictEqual(controller.sessionInfo, undefined);
            assert.strictEqual(errors.length, 1);
        });
    });

    describe('5. Approvals Correlation & Multi-Approval', () => {
        it('should register approval_requested event in pendingApprovals and emit onApprovalRequested', async () => {
            await controller.start();

            const requested: PendingApprovalRequest[] = [];
            controller.onApprovalRequested((req) => requested.push(req));

            mockClient.emitNotification({
                method: 'event',
                params: {
                    session_id: 'test-session-123',
                    event_type: 'state_change',
                    payload: {
                        change_type: 'approval_requested',
                        request_id: 'appr_001',
                        tool_name: 'delete_file',
                        arguments: { path: 'critical.txt' },
                        reason: 'Tool delete_file requires host approval',
                    },
                    timestamp: '2026-09-12T12:00:00Z',
                },
            });

            assert.strictEqual(requested.length, 1);
            assert.strictEqual(requested[0].requestId, 'appr_001');
            assert.strictEqual(requested[0].toolName, 'delete_file');
            assert.ok(controller.pendingApprovals.has('appr_001'));
        });

        it('should support multiple concurrent approvals resolved out of order', async () => {
            await controller.start();

            // Emit approval A
            mockClient.emitNotification({
                method: 'event',
                params: {
                    session_id: 'test-session-123',
                    event_type: 'state_change',
                    payload: {
                        change_type: 'approval_requested',
                        request_id: 'appr_A',
                        tool_name: 'shell',
                        arguments: { cmd: 'rm -rf /' },
                        reason: 'Shell execution',
                    },
                    timestamp: '2026-09-12T12:00:00Z',
                },
            });

            // Emit approval B
            mockClient.emitNotification({
                method: 'event',
                params: {
                    session_id: 'test-session-123',
                    event_type: 'state_change',
                    payload: {
                        change_type: 'approval_requested',
                        request_id: 'appr_B',
                        tool_name: 'patch',
                        arguments: { file: 'main.py' },
                        reason: 'Patch modification',
                    },
                    timestamp: '2026-09-12T12:00:01Z',
                },
            });

            assert.strictEqual(controller.pendingApprovals.size, 2);

            // Resolve B first (approved = true)
            const resolvedB = await controller.resolveApproval('appr_B', true);
            assert.strictEqual(resolvedB, true);
            assert.strictEqual(controller.pendingApprovals.size, 1);
            assert.ok(controller.pendingApprovals.has('appr_A'));
            assert.strictEqual(controller.pendingApprovals.has('appr_B'), false);

            // Resolve A second (approved = false)
            const resolvedA = await controller.resolveApproval('appr_A', false);
            assert.strictEqual(resolvedA, true);
            assert.strictEqual(controller.pendingApprovals.size, 0);

            assert.strictEqual(mockClient.resolveApprovalCalls.length, 2);
            assert.deepStrictEqual(mockClient.resolveApprovalCalls[0], {
                requestId: 'appr_B',
                approved: true,
                sessionId: 'test-session-123',
            });
            assert.deepStrictEqual(mockClient.resolveApprovalCalls[1], {
                requestId: 'appr_A',
                approved: false,
                sessionId: 'test-session-123',
            });
        });

        it('should clear local approvals when stop() or restart() is executed', async () => {
            await controller.start();

            mockClient.emitNotification({
                method: 'event',
                params: {
                    session_id: 'test-session-123',
                    event_type: 'state_change',
                    payload: {
                        change_type: 'approval_requested',
                        request_id: 'appr_orphan',
                        tool_name: 'format_drive',
                        arguments: {},
                        reason: 'Dangerous',
                    },
                    timestamp: '2026-09-12T12:00:00Z',
                },
            });

            assert.strictEqual(controller.pendingApprovals.size, 1);

            await controller.stop();
            assert.strictEqual(controller.pendingApprovals.size, 0, 'Approvals must be cleared on stop()');
        });
    });

    describe('6. Workspace Handling', () => {
        it('should reject start() when workspaceRoot is empty', async () => {
            const emptyWsController = new AdaSessionController({
                workspaceRoot: '',
                client: mockClient,
            });

            await assert.rejects(
                () => emptyWsController.start(),
                AdaInvalidStateError
            );
            emptyWsController.dispose();
        });

        it('should stop session when workspace root changes', async () => {
            await controller.start();
            assert.strictEqual(controller.state, 'RUNNING');

            await controller.onWorkspaceChanged('/new/workspace/folder');

            assert.strictEqual(controller.state, 'STOPPED');
            assert.strictEqual(controller.workspaceRoot, '/new/workspace/folder');
            assert.strictEqual(mockClient.stopCalls, 1);
        });

        it('should ignore onWorkspaceChanged if new path is identical', async () => {
            await controller.start();

            await controller.onWorkspaceChanged('/test/workspace');

            assert.strictEqual(controller.state, 'RUNNING');
            assert.strictEqual(mockClient.stopCalls, 0);
        });
    });

    describe('7. Architectural Boundaries', () => {
        it('should verify AdaSessionController does not import child_process directly', () => {
            // eslint-disable-next-line @typescript-eslint/no-require-imports
            const fs = require('fs');
            // eslint-disable-next-line @typescript-eslint/no-require-imports
            const path = require('path');
            const fileContent = fs.readFileSync(path.resolve(__dirname, '../../src/sessionController.ts'), 'utf8');

            assert.ok(!fileContent.includes("from 'child_process'"), 'Must not import child_process');
            assert.ok(!fileContent.includes('require("child_process")'), 'Must not require child_process');
            assert.ok(!fileContent.includes("from 'vscode'"), 'Must not import vscode directly');
            assert.ok(!fileContent.includes('AgentLoop'), 'Must not contain AgentLoop');
            assert.ok(!fileContent.includes('PolicyEngine'), 'Must not contain PolicyEngine');
        });
    });

    describe('8. Session Events on Restart & Late Event Isolation', () => {
        it('should accept valid events of session B after restart while completely discarding late events of session A', async () => {
            await controller.start();
            const sidA = controller.sessionInfo!.sessionId;
            assert.strictEqual(sidA, 'test-session-123');

            const receivedEvents: AdaNotification[] = [];
            controller.onEvent((n) => receivedEvents.push(n));

            // Restart controller -> creates session B ('test-session-456')
            const infoB = await controller.restart();
            const sidB = infoB.sessionId;
            assert.strictEqual(sidB, 'test-session-456');

            // 1. Valid event of session B arrives
            mockClient.emitNotification({
                method: 'event',
                params: {
                    session_id: sidB,
                    event_type: 'step_start',
                    payload: { step: 1 },
                    timestamp: '2026-09-12T12:05:00Z',
                },
            });

            // 2. Late event of session A arrives
            mockClient.emitNotification({
                method: 'event',
                params: {
                    session_id: sidA,
                    event_type: 'step_start',
                    payload: { step: 99 },
                    timestamp: '2026-09-12T12:05:01Z',
                },
            });

            // Only event of session B must be in receivedEvents
            assert.strictEqual(receivedEvents.length, 1);
            assert.strictEqual(receivedEvents[0].params.session_id, sidB);
            assert.strictEqual(receivedEvents[0].params.payload.step, 1);
        });

        it('should ensure late events from session A cannot alter mode, create approvals, or affect session B', async () => {
            await controller.start();
            const sidA = controller.sessionInfo!.sessionId;

            // Restart to session B
            await controller.restart();
            assert.strictEqual(controller.sessionInfo!.activeMode, 'CODE');

            // 1. Late approval event from session A arrives
            mockClient.emitNotification({
                method: 'event',
                params: {
                    session_id: sidA,
                    event_type: 'state_change',
                    payload: {
                        change_type: 'approval_requested',
                        request_id: 'appr_stale_A',
                        tool_name: 'delete_file',
                        arguments: {},
                        reason: 'Dangerous',
                    },
                    timestamp: '2026-09-12T12:05:00Z',
                },
            });

            // Must NOT create approval in session B
            assert.strictEqual(controller.pendingApprovals.size, 0, 'Late event from A must not create approval in B');

            // 2. Late mode change event from session A arrives
            mockClient.emitNotification({
                method: 'event',
                params: {
                    session_id: sidA,
                    event_type: 'state_change',
                    payload: {
                        change_type: 'mode_changed',
                        old_mode: 'CODE',
                        new_mode: 'ASK',
                    },
                    timestamp: '2026-09-12T12:05:01Z',
                },
            });

            // Must NOT alter mode in session B
            assert.strictEqual(controller.sessionInfo!.activeMode, 'CODE', 'Late event from A must not alter activeMode of B');
            assert.strictEqual(controller.state, 'RUNNING');
        });
    });

    describe('9. onError and Error Handling Lifecycle (Cases A, B, C, D)', () => {
        it('Case A: should keep controller RUNNING and emit error when receiving recoverable transport error', async () => {
            await controller.start();
            assert.strictEqual(controller.state, 'RUNNING');

            const errors: Error[] = [];
            controller.onError((e) => errors.push(e));

            // Client remains in RUNNING state (e.g. malformed single packet or payload warning)
            mockClient.state = 'RUNNING';
            mockClient.emitError(new Error('Recoverable framing glitch'));

            assert.strictEqual(controller.state, 'RUNNING', 'Controller must remain RUNNING on recoverable client error');
            assert.strictEqual(errors.length, 1);
            assert.strictEqual(errors[0].message, 'Recoverable framing glitch');
        });

        it('Case B: should transition to FAILED and clear state when Python process dies', async () => {
            await controller.start();
            assert.strictEqual(controller.state, 'RUNNING');

            const errors: Error[] = [];
            controller.onError((e) => errors.push(e));

            // Process termination: client transitions to FAILED
            mockClient.state = 'FAILED';
            mockClient.emitError(new AdaProcessError('Python server exited unexpectedly with code 1', 1));

            assert.strictEqual(controller.state, 'FAILED', 'Controller must transition to FAILED when process dies');
            assert.strictEqual(controller.sessionInfo, undefined, 'Session info must be cleared');
            assert.strictEqual(errors.length, 1);
        });

        it('Case C: should NOT transition to FAILED if error occurs while STOPPING or STOPPED', async () => {
            await controller.start();

            // Intercept performStop to emit error while in STOPPING state
            mockClient.stop = async () => {
                mockClient.state = 'FAILED';
                mockClient.emitError(new Error('Process killed on shutdown'));
            };

            await controller.stop();

            assert.strictEqual(controller.state, 'STOPPED', 'Must remain STOPPED and not resurrect to FAILED');
        });

        it('Case D: should NOT emit errors or change state after DISPOSED', async () => {
            await controller.start();
            controller.dispose();
            assert.strictEqual(controller.state, 'DISPOSED');

            const errors: Error[] = [];
            controller.onError((e) => errors.push(e));

            mockClient.state = 'FAILED';
            mockClient.emitError(new Error('Error after dispose'));

            assert.strictEqual(controller.state, 'DISPOSED');
            assert.strictEqual(errors.length, 0, 'No errors must be emitted after DISPOSED');
        });
    });
});
