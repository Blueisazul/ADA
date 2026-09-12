import * as vscode from 'vscode';
import { AdaSessionController } from './sessionController';

let outputChannel: vscode.OutputChannel | undefined;
let activeController: AdaSessionController | undefined;
let wsWatcher: vscode.Disposable | undefined;

export const COMMANDS = {
    START: 'ada.start',
    STOP: 'ada.stop',
    SEND_MESSAGE: 'ada.sendMessage',
    CANCEL: 'ada.cancel',
    RESTART: 'ada.restart',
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

export function wireSessionController(
    controller: AdaSessionController,
    channel: vscode.OutputChannel
): vscode.Disposable[] {
    const disposables: vscode.Disposable[] = [];

    disposables.push(
        controller.onStateChange((evt) => {
            channel.appendLine(`[ADA State] ${evt.previousState} -> ${evt.currentState}${evt.reason ? ` (${evt.reason})` : ''}`);
        })
    );

    disposables.push(
        controller.onEvent((notif) => {
            const p = notif.params;
            channel.appendLine(`[ADA Event] [${p?.event_type}] ${JSON.stringify(p?.payload || {})}`);
        })
    );

    disposables.push(
        controller.onApprovalRequested(async (req) => {
            channel.appendLine(`[ADA Approval] Request ${req.requestId} for '${req.toolName}': ${req.reason}`);
            const selection = await vscode.window.showInformationMessage(
                `ADA requires approval to execute tool '${req.toolName}'. Reason: ${req.reason}`,
                'Approve',
                'Reject'
            );
            const approved = selection === 'Approve';
            try {
                await controller.resolveApproval(req.requestId, approved);
                channel.appendLine(`[ADA Approval] Request ${req.requestId} resolved as: ${approved ? 'APPROVED' : 'REJECTED'}`);
            } catch (err: any) {
                channel.appendLine(`[ADA Approval Error] Failed to resolve ${req.requestId}: ${err.message || err}`);
            }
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

        const rootPath = folders[0].uri.fsPath;
        if (!activeController || activeController.state === 'DISPOSED') {
            activeController = new AdaSessionController({
                workspaceRoot: rootPath,
                logger: (msg) => channel.appendLine(`[ADA Client] ${msg}`),
            });
            wireSessionController(activeController, channel);
        }

        try {
            await activeController.start();
            channel.appendLine(`[ADA Host] Session started: ${activeController.sessionInfo?.sessionId} (Mode: ${activeController.sessionInfo?.activeMode})`);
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
            vscode.window.showWarningMessage('ADA is not running. Please start ADA first.');
            return;
        }
        if (activeController.state === 'EXECUTING') {
            vscode.window.showWarningMessage('ADA is currently executing a task. Please wait or cancel.');
            return;
        }
        if (activeController.state !== 'RUNNING') {
            vscode.window.showWarningMessage(`Cannot send message while ADA is in state ${activeController.state}.`);
            return;
        }

        const prompt = await vscode.window.showInputBox({
            prompt: 'Enter your instruction for ADA',
            placeHolder: 'e.g. Implement user login flow',
        });

        if (!prompt || prompt.trim() === '') {
            return;
        }

        await vscode.window.withProgress(
            {
                location: vscode.ProgressLocation.Notification,
                title: 'ADA is working...',
                cancellable: true,
            },
            async (_progress, token) => {
                token.onCancellationRequested(() => {
                    channel.appendLine('[ADA Host] Cancellation requested by user.');
                    activeController?.cancel();
                });

                try {
                    channel.appendLine(`[ADA User Prompt] ${prompt}`);
                    const result = await activeController!.sendMessage(prompt);
                    channel.appendLine(`[ADA Result] Status: ${result.status}, Success: ${result.success}`);
                    if (result.output) {
                        channel.appendLine(`[ADA Output]\n${result.output}`);
                    }
                } catch (err: any) {
                    channel.appendLine(`[ADA Error] Execution error: ${err.message || err}`);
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

        if (!activeController || activeController.state === 'DISPOSED') {
            const folders = vscode.workspace.workspaceFolders;
            if (!folders || folders.length === 0) {
                vscode.window.showErrorMessage('ADA requires an open workspace folder.');
                return;
            }
            activeController = new AdaSessionController({
                workspaceRoot: folders[0].uri.fsPath,
                logger: (msg) => channel.appendLine(`[ADA Client] ${msg}`),
            });
            wireSessionController(activeController, channel);
            try {
                await activeController.start();
            } catch (err: any) {
                channel.appendLine(`[ADA Error] Start failed: ${err.message || err}`);
            }
            return;
        }

        try {
            await activeController.restart();
            channel.appendLine(`[ADA Host] Session restarted: ${activeController.sessionInfo?.sessionId}`);
        } catch (err: any) {
            channel.appendLine(`[ADA Error] Restart failed: ${err.message || err}`);
            vscode.window.showErrorMessage(`Failed to restart ADA: ${err.message || err}`);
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

    context.subscriptions.push(startCmd, stopCmd, sendMsgCmd, cancelCmd, restartCmd, channel);
}

export function deactivate(): void {
    if (activeController) {
        activeController.dispose();
        activeController = undefined;
    }
    if (wsWatcher) {
        wsWatcher.dispose();
        wsWatcher = undefined;
    }
    // Single canonical owner: context.subscriptions handles disposing the OutputChannel.
    outputChannel = undefined;
}
