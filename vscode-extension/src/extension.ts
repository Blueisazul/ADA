import * as vscode from 'vscode';
import { AdaSessionController } from './sessionController';
import { StatusBarManager } from './ui/statusBar';
import { ConversationFormatter } from './ui/conversationFormatter';
import { ApprovalDialogManager } from './ui/approvalDialog';
import { resolveServerRoot } from './pythonResolver';

let outputChannel: vscode.OutputChannel | undefined;
let activeController: AdaSessionController | undefined;
let statusBarManager: StatusBarManager | undefined;
let wsWatcher: vscode.Disposable | undefined;

export const COMMANDS = {
    START: 'ada.start',
    STOP: 'ada.stop',
    SEND_MESSAGE: 'ada.sendMessage',
    CANCEL: 'ada.cancel',
    RESTART: 'ada.restart',
    SET_MODE: 'ada.setMode',
} as const;

export function getOutputChannel(): vscode.OutputChannel {
    if (!outputChannel) {
        outputChannel = vscode.window.createOutputChannel('ADA Assistant');
    }
    return outputChannel;
}

export function getSessionController(): AdaSessionController | undefined {
    return activeController;
}

export function setSessionController(controller: AdaSessionController | undefined): void {
    activeController = controller;
}

export function getStatusBarManager(): StatusBarManager | undefined {
    return statusBarManager;
}

export function createSessionController(
    rootPath: string,
    extensionPath: string,
    channel: vscode.OutputChannel
): AdaSessionController {
    const config = vscode.workspace.getConfiguration('ada');
    const configuredServerRoot = config.get<string>('serverRoot')?.trim();
    const configuredPythonPath = config.get<string>('pythonPath')?.trim();
    const serverRoot = resolveServerRoot(configuredServerRoot, extensionPath, rootPath);

    return new AdaSessionController({
        workspaceRoot: rootPath,
        serverRoot,
        pythonPath: configuredPythonPath || undefined,
        logger: (msg) => channel.appendLine(`[ADA Client] ${msg}`),
    });
}

export function wireSessionController(
    controller: AdaSessionController,
    channel: vscode.OutputChannel,
    sbManager?: StatusBarManager
): vscode.Disposable[] {
    const disposables: vscode.Disposable[] = [];

    if (sbManager) {
        sbManager.bindController(controller);
    }

    disposables.push(
        controller.onStateChange((evt) => {
            channel.appendLine(`[ADA State] ${evt.previousState} -> ${evt.currentState}${evt.reason ? ` (${evt.reason})` : ''}`);
        })
    );

    disposables.push(
        controller.onEvent((notif) => {
            const formatted = ConversationFormatter.formatEvent(notif);
            if (formatted) {
                channel.appendLine(formatted);
            }
        })
    );

    disposables.push(
        controller.onApprovalRequested(async (req) => {
            await ApprovalDialogManager.handleApprovalRequest(req, controller, channel);
        })
    );

    disposables.push(
        controller.onError((err) => {
            channel.appendLine(`[ADA Error] ${err.name}: ${err.message}`);
        })
    );

    return disposables;
}

export function activate(context: vscode.ExtensionContext): void {
    const channel = getOutputChannel();
    channel.appendLine('[ADA Host Scaffold] Extension activated on demand.');

    const statusBarItem = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Right, 100);
    statusBarManager = new StatusBarManager(statusBarItem);
    statusBarManager.update('STOPPED');

    const startCmd = vscode.commands.registerCommand(COMMANDS.START, async () => {
        channel.appendLine('[ADA Host Scaffold] Command executed: ADA: Start');
        vscode.window.showInformationMessage('ADA: Start command invoked (Scaffold ready)');

        const folders = vscode.workspace.workspaceFolders;
        if (!folders || folders.length === 0) {
            const errMsg = 'ADA requires an open workspace folder.';
            channel.appendLine(`[ADA Error] ${errMsg}`);
            vscode.window.showErrorMessage(errMsg);
            return;
        }

        channel.show(true);
        const rootPath = folders[0].uri.fsPath;
        if (!activeController || activeController.state === 'DISPOSED') {
            activeController = createSessionController(rootPath, context.extensionPath, channel);
            wireSessionController(activeController, channel, statusBarManager);
        }

        try {
            await activeController.start();
            channel.appendLine(`\n================================================================================`);
            channel.appendLine(`[ADA Host] Session started: ${activeController.sessionInfo?.sessionId} (Mode: ${activeController.sessionInfo?.activeMode})`);
            channel.appendLine(`Workspace: ${activeController.sessionInfo?.workspaceRoot}`);
            channel.appendLine(`================================================================================\n`);
        } catch (err: any) {
            channel.appendLine(`[ADA Error] Failed to start ADA: ${err.message || err}`);
            vscode.window.showErrorMessage(`Failed to start ADA: ${err.message || err}`);
        }
    });

    const stopCmd = vscode.commands.registerCommand(COMMANDS.STOP, async () => {
        channel.appendLine('[ADA Host Scaffold] Command executed: ADA: Stop');
        vscode.window.showInformationMessage('ADA: Stop command invoked (Scaffold ready)');

        if (!activeController || activeController.state === 'STOPPED') {
            channel.appendLine('[ADA Host] No active ADA session to stop.');
            return;
        }

        try {
            await activeController.stop();
            channel.appendLine('[ADA Host] Session stopped successfully.');
        } catch (err: any) {
            channel.appendLine(`[ADA Error] Failed to stop ADA: ${err.message || err}`);
            vscode.window.showErrorMessage(`Failed to stop ADA: ${err.message || err}`);
        }
    });

    const sendMsgCmd = vscode.commands.registerCommand(COMMANDS.SEND_MESSAGE, async () => {
        channel.appendLine('[ADA Host Scaffold] Command executed: ADA: Send Message');
        vscode.window.showInformationMessage('ADA: Send Message command invoked (Scaffold ready)');

        if (!activeController || activeController.state === 'STOPPED') {
            const choice = await vscode.window.showWarningMessage('ADA is not running. Please start ADA first.', 'Start ADA');
            if (choice === 'Start ADA') {
                await vscode.commands.executeCommand(COMMANDS.START);
            }
            return;
        }
        if (activeController.state === 'EXECUTING') {
            const choice = await vscode.window.showWarningMessage('ADA is currently executing a task.', 'Cancel Task');
            if (choice === 'Cancel Task') {
                await vscode.commands.executeCommand(COMMANDS.CANCEL);
            }
            return;
        }
        if (activeController.state !== 'RUNNING') {
            vscode.window.showWarningMessage(`Cannot send message while ADA is in state ${activeController.state}.`);
            return;
        }

        const prompt = await vscode.window.showInputBox({
            prompt: 'Enter your instruction for ADA',
            placeHolder: 'e.g. Analyze this project and propose test improvements',
        });

        if (!prompt || prompt.trim() === '') {
            return;
        }

        channel.show(true);

        await vscode.window.withProgress(
            {
                location: vscode.ProgressLocation.Notification,
                title: 'ADA is working...',
                cancellable: true,
            },
            async (_progress, token) => {
                token.onCancellationRequested(() => {
                    channel.appendLine('\n⚠ [ADA Host] Cancellation requested by user.');
                    activeController?.cancel();
                });

                try {
                    const result = await activeController!.sendMessage(prompt);
                    channel.appendLine(ConversationFormatter.formatFinalResult(result.output, result.status, result.success));
                } catch (err: any) {
                    channel.appendLine(`\n❌ [ADA Error] Execution error: ${err.message || err}`);
                    vscode.window.showErrorMessage(`ADA execution error: ${err.message || err}`);
                }
            }
        );
    });

    const cancelCmd = vscode.commands.registerCommand(COMMANDS.CANCEL, async () => {
        channel.appendLine('[ADA Host Scaffold] Command executed: ADA: Cancel');
        vscode.window.showInformationMessage('ADA: Cancel command invoked (Scaffold ready)');

        if (!activeController || activeController.state !== 'EXECUTING') {
            channel.appendLine('[ADA Host] No active execution to cancel.');
            return;
        }

        try {
            const cancelled = await activeController.cancel();
            channel.appendLine(`[ADA Host] Cancellation dispatched: ${cancelled}`);
        } catch (err: any) {
            channel.appendLine(`[ADA Error] Cancellation failed: ${err.message || err}`);
        }
    });

    const restartCmd = vscode.commands.registerCommand(COMMANDS.RESTART, async () => {
        channel.appendLine('[ADA Host Scaffold] Command executed: ADA: Restart');
        vscode.window.showInformationMessage('ADA: Restart command invoked (Scaffold ready)');

        channel.show(true);
        if (!activeController || activeController.state === 'DISPOSED') {
            const folders = vscode.workspace.workspaceFolders;
            if (!folders || folders.length === 0) {
                vscode.window.showErrorMessage('ADA requires an open workspace folder.');
                return;
            }
            activeController = createSessionController(folders[0].uri.fsPath, context.extensionPath, channel);
            wireSessionController(activeController, channel, statusBarManager);
            try {
                await activeController.start();
            } catch (err: any) {
                channel.appendLine(`[ADA Error] Start failed: ${err.message || err}`);
            }
            return;
        }

        try {
            await activeController.restart();
            channel.appendLine(`\n================================================================================`);
            channel.appendLine(`[ADA Host] Session restarted: ${activeController.sessionInfo?.sessionId}`);
            channel.appendLine(`================================================================================\n`);
        } catch (err: any) {
            channel.appendLine(`[ADA Error] Restart failed: ${err.message || err}`);
            vscode.window.showErrorMessage(`Failed to restart ADA: ${err.message || err}`);
        }
    });

    const setModeCmd = vscode.commands.registerCommand(COMMANDS.SET_MODE, async () => {
        channel.appendLine('[ADA Host Scaffold] Command executed: ADA: Set Mode');
        vscode.window.showInformationMessage('ADA: Set Mode command invoked (Scaffold ready)');

        if (!activeController || activeController.state === 'STOPPED') {
            const choice = await vscode.window.showWarningMessage('ADA is not running. Please start ADA first.', 'Start ADA');
            if (choice === 'Start ADA') {
                await vscode.commands.executeCommand(COMMANDS.START);
            }
            return;
        }

        const items: { label: string; description: string; mode: 'ASK' | 'ARCHITECT' | 'CODE' }[] = [
            { label: 'CODE', description: 'Active implementation. Can edit files and execute tools.', mode: 'CODE' },
            { label: 'ARCHITECT', description: 'Design and planning. Produces technical designs.', mode: 'ARCHITECT' },
            { label: 'ASK', description: 'Read-only consultation. Does not mutate files or execute tools.', mode: 'ASK' },
        ];

        const selection = await vscode.window.showQuickPick(items, {
            placeHolder: 'Select active mode for ADA',
        });

        if (!selection) {
            return;
        }

        try {
            const newMode = await activeController.setMode(selection.mode);
            statusBarManager?.update(activeController.state, newMode);
            channel.appendLine(`[ADA State] Mode switched to: ${newMode}`);
            vscode.window.showInformationMessage(`ADA: Mode switched to ${newMode}`);
        } catch (err: any) {
            channel.appendLine(`[ADA Error] Failed to switch mode: ${err.message || err}`);
            vscode.window.showErrorMessage(`Failed to switch mode: ${err.message || err}`);
        }
    });

    if (vscode.workspace && vscode.workspace.onDidChangeWorkspaceFolders) {
        wsWatcher = vscode.workspace.onDidChangeWorkspaceFolders(async () => {
            const newRoot = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
            if (activeController && newRoot) {
                await activeController.onWorkspaceChanged(newRoot);
            }
        });
    }

    context.subscriptions.push(startCmd, stopCmd, sendMsgCmd, cancelCmd, restartCmd, setModeCmd, channel, statusBarItem);
}

export function deactivate(): void {
    if (activeController) {
        activeController.dispose();
        activeController = undefined;
    }
    if (statusBarManager) {
        statusBarManager.dispose();
        statusBarManager = undefined;
    }
    if (wsWatcher) {
        wsWatcher.dispose();
        wsWatcher = undefined;
    }
    outputChannel = undefined;
}
