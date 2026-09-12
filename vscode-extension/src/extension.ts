import * as vscode from 'vscode';

let outputChannel: vscode.OutputChannel | undefined;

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

export function activate(context: vscode.ExtensionContext): void {
    const channel = getOutputChannel();
    channel.appendLine('[ADA Host Scaffold] Extension activated on demand.');

    const startCmd = vscode.commands.registerCommand(COMMANDS.START, () => {
        channel.appendLine('[ADA Host Scaffold] Command executed: ADA: Start');
        vscode.window.showInformationMessage('ADA: Start command invoked (Scaffold ready)');
    });

    const stopCmd = vscode.commands.registerCommand(COMMANDS.STOP, () => {
        channel.appendLine('[ADA Host Scaffold] Command executed: ADA: Stop');
        vscode.window.showInformationMessage('ADA: Stop command invoked (Scaffold ready)');
    });

    const sendMsgCmd = vscode.commands.registerCommand(COMMANDS.SEND_MESSAGE, () => {
        channel.appendLine('[ADA Host Scaffold] Command executed: ADA: Send Message');
        vscode.window.showInformationMessage('ADA: Send Message command invoked (Scaffold ready)');
    });

    const cancelCmd = vscode.commands.registerCommand(COMMANDS.CANCEL, () => {
        channel.appendLine('[ADA Host Scaffold] Command executed: ADA: Cancel');
        vscode.window.showInformationMessage('ADA: Cancel command invoked (Scaffold ready)');
    });

    const restartCmd = vscode.commands.registerCommand(COMMANDS.RESTART, () => {
        channel.appendLine('[ADA Host Scaffold] Command executed: ADA: Restart');
        vscode.window.showInformationMessage('ADA: Restart command invoked (Scaffold ready)');
    });

    context.subscriptions.push(startCmd, stopCmd, sendMsgCmd, cancelCmd, restartCmd, channel);
}

export function deactivate(): void {
    // Single canonical owner: context.subscriptions handles disposing the OutputChannel.
    // Reset local module reference.
    outputChannel = undefined;
}
