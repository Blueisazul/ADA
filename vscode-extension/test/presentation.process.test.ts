import './mockSetup';
import * as assert from 'assert';
import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';
import {
    activate,
    deactivate,
    COMMANDS,
    getSessionController,
    setSessionController,
    getOutputChannel,
    getStatusBarManager,
    wireSessionController,
} from '../src/extension';
import {
    mockVscode,
    registeredCommands,
    createdStatusBarItem,
    resetMocks,
} from './mockVscode';
import { AdaSessionController } from '../src/sessionController';

describe('Presentation Layer Real Process Integration Tests (ada.server)', function () {
    this.timeout(35000);

    let tmpDir: string;
    let repoRoot: string;
    let mockContext: { subscriptions: any[] };

    before(() => {
        repoRoot = path.resolve(__dirname, '../../..');
        process.env.ADA_PROVIDER = 'test-mock';
        process.env.ADA_TEST_MOCK_TOOL = 'apply_patch';
        process.env.ADA_TEST_MOCK_FILE = 'sample.txt';
        process.env.ADA_APPROVAL_TIMEOUT = '5.0';
    });

    beforeEach(() => {
        resetMocks();
        tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'ada-pres-e2e-'));
        (mockVscode.workspace as any).workspaceFolders = [
            { uri: { fsPath: tmpDir } }
        ];
        mockContext = { subscriptions: [] };
    });

    afterEach(async () => {
        const ctrl = getSessionController();
        if (ctrl && ctrl.state !== 'DISPOSED' && ctrl.state !== 'STOPPED') {
            try {
                await ctrl.stop();
            } catch {
                // Ignore cleanup error
            }
        }
        deactivate();

        try {
            if (fs.existsSync(tmpDir)) {
                fs.rmSync(tmpDir, { recursive: true, force: true });
            }
        } catch {
            // Ignore tmpdir rm error
        }
    });

    it('1. should perform full lifecycle (start -> setMode -> sendMessage -> stop) with real Python server', async () => {
        activate(mockContext as any);

        const channel = getOutputChannel() as any;
        const sbItem = createdStatusBarItem!;
        assert.ok(sbItem, 'StatusBarItem must be created');
        assert.strictEqual(sbItem.text, '$(circle-slash) ADA: Stopped');

        // Override pythonPath on controller when start is invoked
        const startHandler = registeredCommands.get(COMMANDS.START)!;

        // Pre-create controller with explicit pythonPath before start to ensure correct interpreter on all platforms
        const customController = new AdaSessionController({
            workspaceRoot: tmpDir,
            serverRoot: repoRoot,
            pythonPath: process.env.PYTHON_PATH || 'C:\\Python313\\python.exe',
            requestTimeoutMs: 15000,
            shutdownTimeoutMs: 3000,
            defaultMode: 'CODE',
        });
        setSessionController(customController);
        wireSessionController(customController, channel, getStatusBarManager());

        // Execute ADA: Start
        await startHandler();

        const controller = getSessionController()!;
        assert.strictEqual(controller.state, 'RUNNING');
        assert.strictEqual(sbItem.text, '$(check) ADA [CODE]');
        assert.ok(channel.lines.some((l: string) => l.includes('[ADA Host] Session started')));

        // Execute ADA: Set Mode to ARCHITECT
        (mockVscode.window as any).showQuickPick = (items: any[]) => {
            return Promise.resolve(items.find((i: any) => i.mode === 'ARCHITECT'));
        };
        const setModeHandler = registeredCommands.get(COMMANDS.SET_MODE)!;
        await setModeHandler();

        assert.strictEqual(controller.sessionInfo?.activeMode, 'ARCHITECT');
        assert.strictEqual(sbItem.text, '$(check) ADA [ARCHITECT]');
        assert.ok(channel.lines.some((l: string) => l.includes('Mode switched to: ARCHITECT')));

        // Switch back to CODE for execution
        (mockVscode.window as any).showQuickPick = (items: any[]) => {
            return Promise.resolve(items.find((i: any) => i.mode === 'CODE'));
        };
        await setModeHandler();
        assert.strictEqual(sbItem.text, '$(check) ADA [CODE]');

        // Execute ADA: Send Message
        (mockVscode.window as any).showInputBox = () => Promise.resolve('Run test inspection');
        // Auto-approve any tool approvals triggered by mock provider
        (mockVscode.window as any).showInformationMessage = (_msg: string, ...items: string[]) => {
            if (items.includes('Approve')) {
                return Promise.resolve('Approve');
            }
            return Promise.resolve(items[0]);
        };

        const sendHandler = registeredCommands.get(COMMANDS.SEND_MESSAGE)!;
        await sendHandler();

        assert.strictEqual(controller.state, 'RUNNING');
        assert.strictEqual(sbItem.text, '$(check) ADA [CODE]');

        // Verify conversation was formatted into OutputChannel
        assert.ok(channel.lines.some((l: string) => l.includes('[ADA Final Output] (SUCCESS)')));

        // Execute ADA: Stop
        const stopHandler = registeredCommands.get(COMMANDS.STOP)!;
        await stopHandler();

        assert.strictEqual(controller.state, 'STOPPED');
        assert.strictEqual(sbItem.text, '$(circle-slash) ADA: Stopped');
        assert.ok(channel.lines.some((l: string) => l.includes('Session stopped successfully')));
    });

    it('2. should handle live approval dialog during real message execution', async () => {
        activate(mockContext as any);
        const channel = getOutputChannel() as any;

        const customController = new AdaSessionController({
            workspaceRoot: tmpDir,
            serverRoot: repoRoot,
            pythonPath: process.env.PYTHON_PATH || 'C:\\Python313\\python.exe',
            requestTimeoutMs: 15000,
            shutdownTimeoutMs: 3000,
            defaultMode: 'CODE',
        });
        setSessionController(customController);
        wireSessionController(customController, channel, getStatusBarManager());

        const startHandler = registeredCommands.get(COMMANDS.START)!;
        await startHandler();

        let approvalDialogShown = false;
        (mockVscode.window as any).showInformationMessage = (msg: string, ...items: string[]) => {
            if (msg.includes('requires approval')) {
                approvalDialogShown = true;
                return Promise.resolve('Approve');
            }
            return Promise.resolve(items[0]);
        };

        (mockVscode.window as any).showInputBox = () => Promise.resolve('Execute tool requiring approval');

        const sendHandler = registeredCommands.get(COMMANDS.SEND_MESSAGE)!;
        await sendHandler();

        assert.ok(approvalDialogShown, 'Approval dialog must be presented to user');
        assert.ok(channel.lines.some((l: string) => l.includes('[ADA Approval] Request') && l.includes('APPROVED')));
        assert.ok(channel.lines.some((l: string) => l.includes('[ADA Final Output] (SUCCESS)')));

        const stopHandler = registeredCommands.get(COMMANDS.STOP)!;
        await stopHandler();
    });
});
