import './mockSetup';
import * as assert from 'assert';
import { ConversationFormatter, truncateText, formatArguments } from '../src/ui/conversationFormatter';
import { StatusBarManager } from '../src/ui/statusBar';
import { ApprovalDialogManager } from '../src/ui/approvalDialog';
import {
    activate,
    deactivate,
    COMMANDS,
    wireSessionController,
    getSessionController,
    setSessionController,
    getOutputChannel,
} from '../src/extension';
import {
    mockVscode,
    registeredCommands,
    errorMessages,
    createdOutputChannel,
    resetMocks,
    MockStatusBarItem,
    workspaceFolderChangeListeners,
} from './mockVscode';
import { SessionControllerState, SessionInfo, PendingApprovalRequest } from '../src/sessionController';
import { AdaNotification, SendMessageResult } from '../src/protocol';
import { EventEmitter } from 'events';

class MockSessionController extends EventEmitter {
    public state: SessionControllerState = 'STOPPED';
    public sessionInfo: SessionInfo | null = null;
    public pendingApprovals = new Map<string, PendingApprovalRequest>();
    public startCalled = 0;
    public stopCalled = 0;
    public restartCalled = 0;
    public cancelCalled = 0;
    public setModeCalled: string[] = [];
    public sendMessageCalled: string[] = [];
    public resolveApprovalCalls: { requestId: string; approved: boolean }[] = [];
    public workspaceChangedCalls: string[] = [];

    onStateChange(listener: (event: any) => void) {
        this.on('stateChange', listener);
        return { dispose: () => this.off('stateChange', listener) };
    }

    onEvent(listener: (notif: AdaNotification) => void) {
        this.on('event', listener);
        return { dispose: () => this.off('event', listener) };
    }

    onApprovalRequested(listener: (req: PendingApprovalRequest) => void) {
        this.on('approvalRequested', listener);
        return { dispose: () => this.off('approvalRequested', listener) };
    }

    onApprovalResolved(listener: (res: any) => void) {
        this.on('approvalResolved', listener);
        return { dispose: () => this.off('approvalResolved', listener) };
    }

    onError(listener: (err: Error) => void) {
        this.on('error', listener);
        return { dispose: () => this.off('error', listener) };
    }

    async start(): Promise<SessionInfo> {
        this.startCalled++;
        this.state = 'RUNNING';
        this.sessionInfo = {
            sessionId: 'mock-session-1',
            activeMode: 'CODE',
            workspaceRoot: '/test/workspace',
        };
        this.emit('stateChange', { previousState: 'STARTING', currentState: 'RUNNING' });
        return this.sessionInfo;
    }

    async stop(): Promise<void> {
        this.stopCalled++;
        this.state = 'STOPPED';
        this.sessionInfo = null;
        this.emit('stateChange', { previousState: 'STOPPING', currentState: 'STOPPED' });
    }

    async restart(): Promise<SessionInfo> {
        this.restartCalled++;
        this.state = 'RUNNING';
        this.sessionInfo = {
            sessionId: 'mock-session-2',
            activeMode: 'CODE',
            workspaceRoot: '/test/workspace',
        };
        this.emit('stateChange', { previousState: 'STARTING', currentState: 'RUNNING' });
        return this.sessionInfo;
    }

    async sendMessage(prompt: string): Promise<SendMessageResult> {
        this.sendMessageCalled.push(prompt);
        return {
            session_id: 'mock-session-1',
            success: true,
            status: 'completed',
            output: 'Mock execution finished',
            summary: 'Mock execution finished',
            mode_used: 'CODE',
            iterations: 1,
            errors: [],
            metadata: {},
        };
    }

    async cancel(): Promise<boolean> {
        this.cancelCalled++;
        return true;
    }

    async setMode(mode: 'ASK' | 'ARCHITECT' | 'CODE'): Promise<string> {
        this.setModeCalled.push(mode);
        if (this.sessionInfo) {
            this.sessionInfo = {
                ...this.sessionInfo,
                activeMode: mode,
            };
        }
        this.emit('stateChange', { previousState: this.state, currentState: this.state, reason: `mode:${mode}` });
        return mode;
    }

    async resolveApproval(requestId: string, approved: boolean): Promise<boolean> {
        this.resolveApprovalCalls.push({ requestId, approved });
        const exists = this.pendingApprovals.has(requestId);
        if (exists) {
            this.pendingApprovals.delete(requestId);
            return true;
        }
        return false;
    }

    async onWorkspaceChanged(newRoot: string): Promise<void> {
        this.workspaceChangedCalls.push(newRoot);
        await this.stop();
    }

    dispose(): void {
        this.state = 'DISPOSED';
        this.removeAllListeners();
    }
}

function createNotification(eventType: string, payload: Record<string, any>): AdaNotification {
    return {
        method: 'session/event',
        params: {
            session_id: 's1',
            event_type: eventType,
            payload,
            timestamp: new Date().toISOString(),
        },
    };
}

describe('Phase 8.4.5 — Presentation & Native VS Code UI Unit Tests', () => {
    let mockContext: { subscriptions: any[] };

    beforeEach(() => {
        resetMocks();
        mockContext = { subscriptions: [] };
    });

    afterEach(() => {
        deactivate();
    });

    // =========================================================================
    // 1. Status Bar Projection Tests
    // =========================================================================
    describe('1. Status Bar Projection & Interactions', () => {
        it('should display correct text, tooltip and command across all states', () => {
            const item = new MockStatusBarItem();
            const sbManager = new StatusBarManager(item as any);

            // STOPPED
            sbManager.update('STOPPED', 'CODE');
            assert.strictEqual(item.text, '$(circle-slash) ADA: Stopped');
            assert.strictEqual(item.command, 'ada.start');
            assert.strictEqual(item.isVisible, true);

            // STARTING
            sbManager.update('STARTING', 'CODE');
            assert.strictEqual(item.text, '$(sync~spin) ADA: Starting...');
            assert.strictEqual(item.command, undefined);

            // RUNNING (CODE)
            sbManager.update('RUNNING', 'CODE');
            assert.strictEqual(item.text, '$(check) ADA [CODE]');
            assert.strictEqual(item.command, 'ada.setMode');

            // RUNNING (ARCHITECT)
            sbManager.update('RUNNING', 'ARCHITECT');
            assert.strictEqual(item.text, '$(check) ADA [ARCHITECT]');
            assert.strictEqual(item.command, 'ada.setMode');

            // RUNNING (ASK)
            sbManager.update('RUNNING', 'ASK');
            assert.strictEqual(item.text, '$(check) ADA [ASK]');
            assert.strictEqual(item.command, 'ada.setMode');

            // EXECUTING
            sbManager.update('EXECUTING', 'CODE');
            assert.strictEqual(item.text, '$(loading~spin) ADA: Executing...');
            assert.strictEqual(item.command, 'ada.cancel');

            // STOPPING
            sbManager.update('STOPPING', 'CODE');
            assert.strictEqual(item.text, '$(sync~spin) ADA: Stopping...');
            assert.strictEqual(item.command, undefined);

            // FAILED
            sbManager.update('FAILED', 'CODE');
            assert.strictEqual(item.text, '$(error) ADA: Failed');
            assert.strictEqual(item.command, 'ada.restart');

            // DISPOSED
            sbManager.update('DISPOSED', 'CODE');
            assert.strictEqual(item.isVisible, false);

            sbManager.dispose();
            assert.strictEqual(item.isDisposed, true);
        });

        it('should update status bar upon controller onStateChange events', () => {
            const item = new MockStatusBarItem();
            const controller = new MockSessionController();
            const sbManager = new StatusBarManager(item as any, controller as any);

            assert.strictEqual(item.text, '$(circle-slash) ADA: Stopped');

            controller.state = 'STARTING';
            controller.emit('stateChange', { previousState: 'STOPPED', currentState: 'STARTING' });
            assert.strictEqual(item.text, '$(sync~spin) ADA: Starting...');

            controller.state = 'RUNNING';
            controller.sessionInfo = { sessionId: 's1', activeMode: 'ARCHITECT', workspaceRoot: '/w' };
            controller.emit('stateChange', { previousState: 'STARTING', currentState: 'RUNNING' });
            assert.strictEqual(item.text, '$(check) ADA [ARCHITECT]');

            sbManager.dispose();
        });
    });

    // =========================================================================
    // 2. Conversation Formatter Tests
    // =========================================================================
    describe('2. Conversation Formatter', () => {
        it('should format truncateText defensively', () => {
            assert.strictEqual(truncateText('hello', 10), 'hello');
            assert.strictEqual(truncateText('', 10), '');
            assert.strictEqual(truncateText(null as any, 10), '');

            const longText = 'a'.repeat(350);
            const truncated = truncateText(longText, 300);
            assert.strictEqual(truncated.length, 300 + '... [50 chars truncated]'.length);
            assert.ok(truncated.includes('... [50 chars truncated]'));
        });

        it('should format tool arguments cleanly', () => {
            assert.strictEqual(formatArguments(undefined), '');
            assert.strictEqual(formatArguments({}), '');
            assert.strictEqual(formatArguments({ path: 'test.py', count: 42 }), 'path="test.py", count=42');
        });

        it('should format all required events per specification', () => {
            // message_received
            const userMsg = ConversationFormatter.formatEvent(
                createNotification('message_received', { prompt: 'Fix issue' })
            );
            assert.ok(userMsg?.includes('[USER]'));
            assert.ok(userMsg?.includes('> Fix issue'));

            // step_start
            const stepStart = ConversationFormatter.formatEvent(
                createNotification('step_start', { step_index: 0, description: 'Read file' })
            );
            assert.strictEqual(stepStart, '  ⚡ [Step 1] Read file');

            // step_complete
            const stepDone = ConversationFormatter.formatEvent(
                createNotification('step_complete', { step_index: 0 })
            );
            assert.strictEqual(stepDone, '  ✓ [Step 1 Complete]');

            // tool_call — real ADA Core contract with message
            const toolCallListFiles = ConversationFormatter.formatEvent(
                createNotification('tool_call', { message: 'list_files', arguments: { path: '.' } })
            );
            assert.strictEqual(toolCallListFiles, '  🔧 [Tool] list_files(path=".")');

            const toolCallReadFiles = ConversationFormatter.formatEvent(
                createNotification('tool_call', { message: 'read_files', arguments: { paths: ['calculator.py'] } })
            );
            assert.strictEqual(toolCallReadFiles, '  🔧 [Tool] read_files(paths=["calculator.py"])');

            // tool_call — fallback to unknown_tool when no identifier exists
            const toolCallUnknown = ConversationFormatter.formatEvent(
                createNotification('tool_call', { arguments: { foo: 'bar' } })
            );
            assert.strictEqual(toolCallUnknown, '  🔧 [Tool] unknown_tool(foo="bar")');

            // tool_call — backwards compatibility with tool_name
            const toolCallCompat = ConversationFormatter.formatEvent(
                createNotification('tool_call', { tool_name: 'read_file', arguments: { path: 'a.txt' } })
            );
            assert.strictEqual(toolCallCompat, '  🔧 [Tool] read_file(path="a.txt")');

            // tool_result — real ADA Core contract with result
            const toolResResult = ConversationFormatter.formatEvent(
                createNotification('tool_result', { message: 'list_files', result: 'calculator.py\nREADME.md' })
            );
            assert.strictEqual(toolResResult, '  ✓ [Result] calculator.py\nREADME.md');

            // tool_result (truncated to 300 chars) using result
            const longResult = 'x'.repeat(400);
            const toolResTruncated = ConversationFormatter.formatEvent(
                createNotification('tool_result', { result: longResult })
            );
            assert.ok(toolResTruncated?.includes('✓ [Result]'));
            assert.ok(toolResTruncated?.includes('... [100 chars truncated]'));

            // tool_result — backwards compatibility with output
            const toolResCompat = ConversationFormatter.formatEvent(
                createNotification('tool_result', { output: 'legacy output' })
            );
            assert.strictEqual(toolResCompat, '  ✓ [Result] legacy output');

            // tool_error
            const toolErr = ConversationFormatter.formatEvent(
                createNotification('tool_error', { error: 'Permission denied' })
            );
            assert.strictEqual(toolErr, '  ❌ [Tool Error] Permission denied');

            // checkpoint_created
            const cp = ConversationFormatter.formatEvent(
                createNotification('checkpoint_created', { commit_hash: 'abcdef123456' })
            );
            assert.strictEqual(cp, '  💾 [Checkpoint] abcdef1');

            // rollback events
            assert.strictEqual(
                ConversationFormatter.formatEvent(createNotification('rollback_started', {})),
                '  🔄 [Rollback Started] Reverting workspace changes...'
            );
            assert.strictEqual(
                ConversationFormatter.formatEvent(createNotification('rollback_completed', {})),
                '  ✓ [Rollback Complete] Workspace restored successfully.'
            );
            assert.strictEqual(
                ConversationFormatter.formatEvent(createNotification('rollback_blocked', { reason: 'Dirty repo' })),
                '  ⚠ [Rollback Blocked] Dirty repo'
            );

            // session_completed & session_cancelled
            const comp = ConversationFormatter.formatEvent(
                createNotification('session_completed', { summary: 'All tests pass.' })
            );
            assert.ok(comp?.includes('[ADA] Response:'));
            assert.ok(comp?.includes('All tests pass.'));

            const canc = ConversationFormatter.formatEvent(
                createNotification('session_cancelled', {})
            );
            assert.ok(canc?.includes('⚠ [ADA Cancelled]'));

            // routing_decision MUST be ignored (returns null)
            const routing = ConversationFormatter.formatEvent(
                createNotification('routing_decision', { decision: 'fast_path' })
            );
            assert.strictEqual(routing, null);
        });

        it('should format final result with status banner', () => {
            const banner = ConversationFormatter.formatFinalResult('Detailed summary output', 'completed', true);
            assert.ok(banner.includes('[ADA Final Output] (SUCCESS)'));
            assert.ok(banner.includes('Detailed summary output'));
        });
    });

    // =========================================================================
    // 3. Approval Dialog Manager Tests
    // =========================================================================
    describe('3. Approval Dialog Manager (Fail-Closed, Isolation, Inspection)', () => {
        it('should approve request when user clicks Approve', async () => {
            const controller = new MockSessionController();
            const channel = getOutputChannel();
            const req: PendingApprovalRequest = {
                requestId: 'appr-1',
                sessionId: 's1',
                toolName: 'delete_file',
                arguments: { path: '/sensitive/file.txt' },
                reason: 'Permanent deletion',
                createdAt: Date.now(),
            };
            controller.pendingApprovals.set(req.requestId, req);

            (mockVscode.window as any).showInformationMessage = () => Promise.resolve('Approve');

            const result = await ApprovalDialogManager.handleApprovalRequest(req, controller as any, channel);
            assert.strictEqual(result, true);
            assert.strictEqual(controller.resolveApprovalCalls.length, 1);
            assert.deepStrictEqual(controller.resolveApprovalCalls[0], { requestId: 'appr-1', approved: true });
        });

        it('should reject request when user clicks Reject', async () => {
            const controller = new MockSessionController();
            const channel = getOutputChannel();
            const req: PendingApprovalRequest = {
                requestId: 'appr-2',
                sessionId: 's1',
                toolName: 'shell_execute',
                arguments: { cmd: 'rm -rf /' },
                reason: 'Danger',
                createdAt: Date.now(),
            };
            controller.pendingApprovals.set(req.requestId, req);

            (mockVscode.window as any).showInformationMessage = () => Promise.resolve('Reject');

            const result = await ApprovalDialogManager.handleApprovalRequest(req, controller as any, channel);
            assert.strictEqual(result, true);
            assert.strictEqual(controller.resolveApprovalCalls.length, 1);
            assert.deepStrictEqual(controller.resolveApprovalCalls[0], { requestId: 'appr-2', approved: false });
        });

        it('should fail-closed when user closes/dismisses dialog (undefined -> reject)', async () => {
            const controller = new MockSessionController();
            const channel = getOutputChannel();
            const req: PendingApprovalRequest = {
                requestId: 'appr-dismiss',
                sessionId: 's1',
                toolName: 'shell_execute',
                arguments: { cmd: 'npm test' },
                reason: 'Run test suite',
                createdAt: Date.now(),
            };
            controller.pendingApprovals.set(req.requestId, req);

            // User dismissed notification toast
            (mockVscode.window as any).showInformationMessage = () => Promise.resolve(undefined);

            const result = await ApprovalDialogManager.handleApprovalRequest(req, controller as any, channel);
            assert.strictEqual(result, true);
            assert.strictEqual(controller.resolveApprovalCalls.length, 1);
            assert.deepStrictEqual(controller.resolveApprovalCalls[0], { requestId: 'appr-dismiss', approved: false });
        });

        it('should handle View Arguments by dumping args to OutputChannel and re-prompting', async () => {
            const controller = new MockSessionController();
            const channel = getOutputChannel();
            const req: PendingApprovalRequest = {
                requestId: 'appr-view',
                sessionId: 's1',
                toolName: 'write_file',
                arguments: { path: 'test.txt', content: 'hello world' },
                reason: 'Create new file',
                createdAt: Date.now(),
            };
            controller.pendingApprovals.set(req.requestId, req);

            let invocationCount = 0;
            (mockVscode.window as any).showInformationMessage = () => {
                invocationCount++;
                if (invocationCount === 1) {
                    return Promise.resolve('View Arguments');
                }
                return Promise.resolve('Approve');
            };

            const result = await ApprovalDialogManager.handleApprovalRequest(req, controller as any, channel);
            assert.strictEqual(result, true);
            assert.strictEqual(invocationCount, 2);
            assert.strictEqual(controller.resolveApprovalCalls.length, 1);
            assert.deepStrictEqual(controller.resolveApprovalCalls[0], { requestId: 'appr-view', approved: true });

            // Verify arguments were printed in channel
            const dumped = createdOutputChannel!.lines.some(l => l.includes('"path": "test.txt"'));
            assert.ok(dumped, 'Arguments must be printed in output channel');
        });

        it('should preserve isolation for concurrent approvals A and B', async () => {
            const controller = new MockSessionController();
            const channel = getOutputChannel();

            const reqA: PendingApprovalRequest = {
                requestId: 'req-A',
                sessionId: 's1',
                toolName: 'tool_a',
                arguments: {},
                reason: 'Reason A',
                createdAt: Date.now(),
            };
            const reqB: PendingApprovalRequest = {
                requestId: 'req-B',
                sessionId: 's1',
                toolName: 'tool_b',
                arguments: {},
                reason: 'Reason B',
                createdAt: Date.now(),
            };
            controller.pendingApprovals.set(reqA.requestId, reqA);
            controller.pendingApprovals.set(reqB.requestId, reqB);

            (mockVscode.window as any).showInformationMessage = (msg: string) => {
                if (msg.includes('tool_a')) {
                    return Promise.resolve('Approve');
                }
                return Promise.resolve('Reject');
            };

            // Run concurrently
            const [resA, resB] = await Promise.all([
                ApprovalDialogManager.handleApprovalRequest(reqA, controller as any, channel),
                ApprovalDialogManager.handleApprovalRequest(reqB, controller as any, channel),
            ]);

            assert.strictEqual(resA, true);
            assert.strictEqual(resB, true);
            assert.strictEqual(controller.resolveApprovalCalls.length, 2);

            const callA = controller.resolveApprovalCalls.find(c => c.requestId === 'req-A');
            const callB = controller.resolveApprovalCalls.find(c => c.requestId === 'req-B');
            assert.ok(callA && callA.approved === true);
            assert.ok(callB && callB.approved === false);
        });

        it('should handle stale approval without error when request was already cleared', async () => {
            const controller = new MockSessionController();
            const channel = getOutputChannel();
            const req: PendingApprovalRequest = {
                requestId: 'stale-req',
                sessionId: 's1',
                toolName: 'tool_stale',
                arguments: {},
                reason: 'Stale',
                createdAt: Date.now(),
            };
            // Note: Not registered in pendingApprovals (simulates cleared by restart/stop)
            (mockVscode.window as any).showInformationMessage = () => Promise.resolve('Approve');

            const result = await ApprovalDialogManager.handleApprovalRequest(req, controller as any, channel);
            assert.strictEqual(result, false, 'Should return false when controller cannot find request');
        });
    });

    // =========================================================================
    // 4. Commands Integration Tests
    // =========================================================================
    describe('4. Commands & Extension Controller Coordination', () => {
        it('should execute ada.start and show output channel', async () => {
            activate(mockContext as any);
            const mockCtrl = new MockSessionController();
            setSessionController(mockCtrl as any);
            const startHandler = registeredCommands.get(COMMANDS.START)!;

            await startHandler();

            const controller = getSessionController();
            assert.ok(controller, 'SessionController must be initialized');
            assert.strictEqual(controller.state, 'RUNNING');
            assert.ok(createdOutputChannel!.lines.some(l => l.includes('[ADA Host] Session started')));
        });

        it('should reject ada.start if no workspace is open', async () => {
            // Set workspaceFolders to empty
            (mockVscode.workspace as any).workspaceFolders = [];
            activate(mockContext as any);

            const startHandler = registeredCommands.get(COMMANDS.START)!;
            await startHandler();

            assert.ok(errorMessages.some(m => m.includes('requires an open workspace folder')));
        });

        it('should execute ada.stop gracefully', async () => {
            activate(mockContext as any);
            const mockCtrl = new MockSessionController();
            setSessionController(mockCtrl as any);
            const startHandler = registeredCommands.get(COMMANDS.START)!;
            await startHandler();

            const stopHandler = registeredCommands.get(COMMANDS.STOP)!;
            await stopHandler();

            const controller = getSessionController();
            assert.ok(controller);
            assert.strictEqual(controller.state, 'STOPPED');
            assert.ok(createdOutputChannel!.lines.some(l => l.includes('Session stopped successfully')));
        });

        it('should execute ada.sendMessage with prompt input and withProgress', async () => {
            activate(mockContext as any);
            const mockCtrl = new MockSessionController();
            setSessionController(mockCtrl as any);
            const startHandler = registeredCommands.get(COMMANDS.START)!;
            await startHandler();

            (mockVscode.window as any).showInputBox = () => Promise.resolve('Build the unit tests');

            const sendHandler = registeredCommands.get(COMMANDS.SEND_MESSAGE)!;
            await sendHandler();

            assert.ok(createdOutputChannel!.lines.some(l => l.includes('[ADA Final Output]')));
        });

        it('should warn when ada.sendMessage is invoked while STOPPED and offer to start', async () => {
            activate(mockContext as any);
            let startExecuted = false;
            registeredCommands.set(COMMANDS.START, async () => {
                startExecuted = true;
            });

            (mockVscode.window as any).showWarningMessage = () => Promise.resolve('Start ADA');

            const sendHandler = registeredCommands.get(COMMANDS.SEND_MESSAGE)!;
            await sendHandler();

            assert.strictEqual(startExecuted, true);
        });

        it('should execute ada.cancel when in EXECUTING state', async () => {
            activate(mockContext as any);
            const mockCtrl = new MockSessionController();
            mockCtrl.state = 'EXECUTING';
            setSessionController(mockCtrl as any);

            const cancelHandler = registeredCommands.get(COMMANDS.CANCEL)!;
            await cancelHandler();

            assert.strictEqual(mockCtrl.cancelCalled, 1);
            assert.ok(createdOutputChannel!.lines.some(l => l.includes('Cancellation dispatched: true')));
        });

        it('should execute ada.restart cleanly', async () => {
            activate(mockContext as any);
            const mockCtrl = new MockSessionController();
            mockCtrl.state = 'RUNNING';
            mockCtrl.sessionInfo = { sessionId: 's1', activeMode: 'CODE', workspaceRoot: '/w' };
            setSessionController(mockCtrl as any);

            const restartHandler = registeredCommands.get(COMMANDS.RESTART)!;
            await restartHandler();

            assert.strictEqual(mockCtrl.restartCalled, 1);
            assert.ok(createdOutputChannel!.lines.some(l => l.includes('Session restarted')));
        });

        it('should execute ada.setMode and update mode only after controller confirms', async () => {
            activate(mockContext as any);
            const mockCtrl = new MockSessionController();
            mockCtrl.state = 'RUNNING';
            mockCtrl.sessionInfo = { sessionId: 's1', activeMode: 'CODE', workspaceRoot: '/w' };
            setSessionController(mockCtrl as any);

            (mockVscode.window as any).showQuickPick = (items: any[]) => {
                return Promise.resolve(items.find((i: any) => i.mode === 'ARCHITECT'));
            };

            const setModeHandler = registeredCommands.get(COMMANDS.SET_MODE)!;
            await setModeHandler();

            assert.deepStrictEqual(mockCtrl.setModeCalled, ['ARCHITECT']);
            assert.strictEqual(mockCtrl.sessionInfo.activeMode, 'ARCHITECT');
            assert.ok(createdOutputChannel!.lines.some(l => l.includes('Mode switched to: ARCHITECT')));
        });
    });

    // =========================================================================
    // 5. Workspace Change & Error Handling Tests
    // =========================================================================
    describe('5. Workspace Change & Error Handling', () => {
        it('should invoke controller.onWorkspaceChanged upon onDidChangeWorkspaceFolders', async () => {
            activate(mockContext as any);
            const mockCtrl = new MockSessionController();
            mockCtrl.state = 'RUNNING';
            setSessionController(mockCtrl as any);

            (mockVscode.workspace as any).workspaceFolders = [{ uri: { fsPath: '/new/workspace' } }];

            // Trigger workspace folder listeners
            for (const listener of workspaceFolderChangeListeners) {
                await listener({});
            }

            assert.deepStrictEqual(mockCtrl.workspaceChangedCalls, ['/new/workspace']);
            assert.strictEqual(mockCtrl.stopCalled, 1);
        });

        it('should log controller errors cleanly to OutputChannel without crashing host', () => {
            const channel = getOutputChannel();
            const mockCtrl = new MockSessionController();
            wireSessionController(mockCtrl as any, channel);

            mockCtrl.emit('error', new Error('Simulated transport fault'));

            assert.ok(createdOutputChannel!.lines.some(l => l.includes('[ADA Error] Error: Simulated transport fault')));
        });
    });
});
