export interface MockDisposable {
    dispose: () => void;
}

export class MockOutputChannel {
    public lines: string[] = [];
    public isDisposed = false;

    constructor(public name: string) {}

    appendLine(line: string): void {
        this.lines.push(line);
    }

    dispose(): void {
        this.isDisposed = true;
    }
}

export const registeredCommands = new Map<string, (...args: any[]) => any>();
export const informationMessages: string[] = [];
export const errorMessages: string[] = [];
export const warningMessages: string[] = [];
export let createdOutputChannel: MockOutputChannel | undefined;
export let mockWorkspaceFolders: any[] | undefined = [
    { uri: { fsPath: '/test/workspace' } }
];

export const mockVscode = {
    commands: {
        registerCommand(command: string, callback: (...args: any[]) => any): MockDisposable {
            registeredCommands.set(command, callback);
            return {
                dispose: () => {
                    registeredCommands.delete(command);
                }
            };
        }
    },
    window: {
        createOutputChannel(name: string): MockOutputChannel {
            createdOutputChannel = new MockOutputChannel(name);
            return createdOutputChannel;
        },
        showInformationMessage(message: string, ...items: string[]): Promise<string | undefined> {
            informationMessages.push(message);
            return Promise.resolve(items[0] || message);
        },
        showErrorMessage(message: string, ...items: string[]): Promise<string | undefined> {
            errorMessages.push(message);
            return Promise.resolve(items[0] || message);
        },
        showWarningMessage(message: string, ...items: string[]): Promise<string | undefined> {
            warningMessages.push(message);
            return Promise.resolve(items[0] || message);
        },
        showInputBox(_options?: any): Promise<string | undefined> {
            return Promise.resolve('test prompt');
        },
        withProgress(_options: any, task: (progress: any, token: any) => Promise<any>): Promise<any> {
            return task(
                { report: () => {} },
                { onCancellationRequested: (_cb: any) => ({ dispose: () => {} }) }
            );
        }
    },
    ProgressLocation: {
        SourceControl: 1,
        Window: 10,
        Notification: 15,
    },
    workspace: {
        get workspaceFolders() {
            return mockWorkspaceFolders;
        },
        onDidChangeWorkspaceFolders(_listener: any): MockDisposable {
            return { dispose: () => {} };
        }
    }
};

export function resetMocks(): void {
    registeredCommands.clear();
    informationMessages.length = 0;
    errorMessages.length = 0;
    warningMessages.length = 0;
    createdOutputChannel = undefined;
    mockWorkspaceFolders = [
        { uri: { fsPath: '/test/workspace' } }
    ];
}
