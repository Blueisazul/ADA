import './mockSetup';
import * as assert from 'assert';
import * as fs from 'fs';
import * as path from 'path';
import { activate, deactivate, COMMANDS, createSessionController } from '../src/extension';
import { registeredCommands, informationMessages, createdOutputChannel, resetMocks, setMockConfiguration } from './mockVscode';

describe('ADA VS Code Extension Scaffold Tests', () => {
    let mockContext: {
        subscriptions: any[];
        extensionPath?: string;
    };

    beforeEach(() => {
        resetMocks();
        mockContext = {
            subscriptions: [],
            extensionPath: path.resolve(__dirname, '../..'),
        };
    });

    afterEach(() => {
        deactivate();
    });

    it('should activate extension and register all six MVP commands and UI elements without error', () => {
        activate(mockContext as any);

        // 1. Verify 6 commands + 1 output channel + 1 status bar item registered in subscriptions
        assert.strictEqual(mockContext.subscriptions.length, 8, 'Must push 6 commands, 1 output channel, and 1 status bar item to subscriptions');

        // 2. Verify all six commands are registered by exact name
        assert.ok(registeredCommands.has(COMMANDS.START), 'ada.start must be registered');
        assert.ok(registeredCommands.has(COMMANDS.STOP), 'ada.stop must be registered');
        assert.ok(registeredCommands.has(COMMANDS.SEND_MESSAGE), 'ada.sendMessage must be registered');
        assert.ok(registeredCommands.has(COMMANDS.CANCEL), 'ada.cancel must be registered');
        assert.ok(registeredCommands.has(COMMANDS.RESTART), 'ada.restart must be registered');
        assert.ok(registeredCommands.has(COMMANDS.SET_MODE), 'ada.setMode must be registered');
    });

    it('should not spawn or execute Python during activation', () => {
        // eslint-disable-next-line @typescript-eslint/no-require-imports
        const cp = require('child_process');
        const originalSpawn = cp.spawn;
        const originalExec = cp.exec;
        let processStarted = false;

        cp.spawn = () => {
            processStarted = true;
            throw new Error('child_process.spawn called during activation');
        };
        cp.exec = () => {
            processStarted = true;
            throw new Error('child_process.exec called during activation');
        };

        try {
            activate(mockContext as any);

            assert.strictEqual(processStarted, false, 'No process must be spawned or executed during activation');
            assert.ok(createdOutputChannel, 'Output channel must be created');
            assert.ok(
                createdOutputChannel.lines.some(l => l.includes('Extension activated on demand')),
                'Must log on-demand activation'
            );
        } finally {
            cp.spawn = originalSpawn;
            cp.exec = originalExec;
        }
    });

    it('should execute commands and log to output channel when invoked', () => {
        activate(mockContext as any);

        // Invoke ada.start
        const startHandler = registeredCommands.get(COMMANDS.START)!;
        startHandler();

        assert.ok(
            createdOutputChannel!.lines.some(l => l.includes('Command executed: ADA: Start')),
            'Output channel must log start execution'
        );
        assert.ok(
            informationMessages.some(m => m.includes('ADA: Start command invoked')),
            'Info message must be shown'
        );

        // Invoke ada.stop
        const stopHandler = registeredCommands.get(COMMANDS.STOP)!;
        stopHandler();
        assert.ok(
            createdOutputChannel!.lines.some(l => l.includes('Command executed: ADA: Stop')),
            'Output channel must log stop execution'
        );

        // Invoke ada.sendMessage
        const sendMsgHandler = registeredCommands.get(COMMANDS.SEND_MESSAGE)!;
        sendMsgHandler();
        assert.ok(
            createdOutputChannel!.lines.some(l => l.includes('Command executed: ADA: Send Message')),
            'Output channel must log send message execution'
        );

        // Invoke ada.cancel
        const cancelHandler = registeredCommands.get(COMMANDS.CANCEL)!;
        cancelHandler();
        assert.ok(
            createdOutputChannel!.lines.some(l => l.includes('Command executed: ADA: Cancel')),
            'Output channel must log cancel execution'
        );

        // Invoke ada.restart
        const restartHandler = registeredCommands.get(COMMANDS.RESTART)!;
        restartHandler();
        assert.ok(
            createdOutputChannel!.lines.some(l => l.includes('Command executed: ADA: Restart')),
            'Output channel must log restart execution'
        );

        // Invoke ada.setMode
        const setModeHandler = registeredCommands.get(COMMANDS.SET_MODE)!;
        setModeHandler();
        assert.ok(
            createdOutputChannel!.lines.some(l => l.includes('Command executed: ADA: Set Mode')),
            'Output channel must log setMode execution'
        );
    });

    it('should register output channel in context.subscriptions for canonical lifecycle disposal (H1)', () => {
        activate(mockContext as any);
        const channel = createdOutputChannel!;
        assert.strictEqual(channel.isDisposed, false);

        // Assert channel is owned by context.subscriptions (single canonical owner)
        assert.ok(mockContext.subscriptions.includes(channel), 'Channel must be in context.subscriptions');

        // Disposing subscriptions disposes the channel
        for (const sub of mockContext.subscriptions) {
            sub.dispose();
        }
        assert.strictEqual(channel.isDisposed, true, 'Output channel must be disposed via context.subscriptions');

        // Deactivate only cleans local references without redundant dispose
        deactivate();
    });

    it('should validate package.json manifest integrity against extension.ts and compiled output (H2)', () => {
        const pkgPath = path.resolve(__dirname, '../../package.json');
        assert.ok(fs.existsSync(pkgPath), 'package.json must exist');

        const pkg = JSON.parse(fs.readFileSync(pkgPath, 'utf8'));

        // 1. Verify package.json.main resolves to an existing file in build output
        assert.ok(pkg.main, 'package.json must define main');
        const mainPath = path.resolve(__dirname, '../../', pkg.main);
        assert.ok(fs.existsSync(mainPath), `package.json.main (${pkg.main}) must exist on disk at ${mainPath}`);

        // 2. Verify contributes.commands contains exactly the 6 MVP commands derived from COMMANDS
        assert.ok(pkg.contributes && Array.isArray(pkg.contributes.commands), 'package.json must declare contributes.commands');
        const manifestCommands = pkg.contributes.commands;
        assert.strictEqual(manifestCommands.length, 6, 'Must contain exactly 6 commands in manifest');

        const manifestCommandIds = manifestCommands.map((c: any) => c.command).sort();
        const expectedCommandIds = Object.values(COMMANDS).slice().sort();

        // 3. Verify exact 1:1 match with extension.ts COMMANDS
        assert.deepStrictEqual(manifestCommandIds, expectedCommandIds, 'Manifest commands must match extension.ts COMMANDS');

        // 4. Verify titles match expected format
        const expectedTitles: Record<string, string> = {
            [COMMANDS.START]: 'ADA: Start',
            [COMMANDS.STOP]: 'ADA: Stop',
            [COMMANDS.SEND_MESSAGE]: 'ADA: Send Message',
            [COMMANDS.CANCEL]: 'ADA: Cancel',
            [COMMANDS.RESTART]: 'ADA: Restart',
            [COMMANDS.SET_MODE]: 'ADA: Set Mode',
        };
        for (const cmd of manifestCommands) {
            assert.strictEqual(cmd.title, expectedTitles[cmd.command], `Command ${cmd.command} must have exact expected title`);
        }

        // 5. Verify activationEvents is empty array for on-demand activation
        assert.deepStrictEqual(pkg.activationEvents, [], 'activationEvents must be empty array for on-demand activation');

        // 6. Verify contributes.configuration declares ada.serverRoot and ada.pythonPath
        assert.ok(pkg.contributes.configuration, 'Must declare contributes.configuration');
        const props = pkg.contributes.configuration.properties;
        assert.ok(props['ada.serverRoot'], 'Must declare ada.serverRoot setting');
        assert.ok(props['ada.pythonPath'], 'Must declare ada.pythonPath setting');
        assert.strictEqual(props['ada.serverRoot'].default, '');
        assert.strictEqual(props['ada.pythonPath'].default, '');
    });

    it('should read and resolve serverRoot and pythonPath from VS Code configuration', () => {
        const channel = createdOutputChannel || ({ appendLine: () => {} } as any);
        const repoRoot = path.resolve(__dirname, '../../..');

        setMockConfiguration('ada', {
            serverRoot: repoRoot,
            pythonPath: 'C:\\custom\\python.exe',
        });

        const controller = createSessionController('/workspace/test', '/dummy/ext', channel);
        assert.strictEqual((controller as any).options.serverRoot, repoRoot);
        assert.strictEqual((controller as any).options.pythonPath, 'C:\\custom\\python.exe');
    });

    it('should auto-detect development serverRoot from extensionPath when configuration is empty', () => {
        const channel = createdOutputChannel || ({ appendLine: () => {} } as any);
        const extPath = path.resolve(__dirname, '../..'); // Points to vscode-extension
        const expectedRepo = path.resolve(__dirname, '../../..'); // Points to repo root containing ada/

        setMockConfiguration('ada', {});

        const controller = createSessionController('/workspace/test', extPath, channel);
        assert.strictEqual((controller as any).options.serverRoot, expectedRepo);
    });
});
