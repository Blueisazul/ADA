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

    show(_preserveFocus?: boolean): void {
        // Mock show
    }

    dispose(): void {
        this.isDisposed = true;
    }
}

export class MockStatusBarItem {
    public text: string = '';
    public tooltip: string | undefined = undefined;
    public command: string | undefined = undefined;
    public isVisible: boolean = false;
    public isDisposed: boolean = false;

    show(): void {
        this.isVisible = true;
    }

    hide(): void {
        this.isVisible = false;
    }

    dispose(): void {
        this.isDisposed = true;
        this.isVisible = false;
    }
}

export const registeredCommands = new Map<string, (...args: any[]) => any>();
export const informationMessages: string[] = [];
export const errorMessages: string[] = [];
export const warningMessages: string[] = [];
export let createdOutputChannel: MockOutputChannel | undefined;
export let createdStatusBarItem: MockStatusBarItem | undefined;
export let mockQuickPickResult: any = undefined;
export let mockInformationMessageResult: string | undefined | null = null;
export let mockWarningMessageResult: string | undefined | null = null;
export let mockErrorMessageResult: string | undefined | null = null;
export let mockInputBoxResult: string | undefined | null = null;
export let workspaceFolderChangeListeners: ((e: any) => any)[] = [];
export let mockWorkspaceFolders: any[] | undefined = [
    { uri: { fsPath: '/test/workspace' } }
];

export let mockConfiguration: Record<string, Record<string, any>> = {};

export function setMockConfiguration(section: string, settings: Record<string, any>): void {
    mockConfiguration[section] = settings;
}

export const mockVscode = {
    commands: {
        registerCommand(command: string, callback: (...args: any[]) => any): MockDisposable {
            registeredCommands.set(command, callback);
            return {
                dispose: () => {
                    registeredCommands.delete(command);
                }
            };
        },
        executeCommand(command: string, ...args: any[]): Promise<any> {
            const handler = registeredCommands.get(command);
            if (handler) {
                return Promise.resolve(handler(...args));
            }
            return Promise.resolve(undefined);
        }
    },
    window: {
        createOutputChannel(name: string): MockOutputChannel {
            createdOutputChannel = new MockOutputChannel(name);
            return createdOutputChannel;
        },
        createStatusBarItem(_alignment?: number, _priority?: number): MockStatusBarItem {
            createdStatusBarItem = new MockStatusBarItem();
            return createdStatusBarItem;
        },
        showInformationMessage(message: string, ...items: string[]): Promise<string | undefined> {
            informationMessages.push(message);
            if (mockInformationMessageResult !== null) {
                return Promise.resolve(mockInformationMessageResult ?? undefined);
            }
            return Promise.resolve(items[0] || message);
        },
        showErrorMessage(message: string, ...items: string[]): Promise<string | undefined> {
            errorMessages.push(message);
            if (mockErrorMessageResult !== null) {
                return Promise.resolve(mockErrorMessageResult ?? undefined);
            }
            return Promise.resolve(items[0] || message);
        },
        showWarningMessage(message: string, ...items: string[]): Promise<string | undefined> {
            warningMessages.push(message);
            if (mockWarningMessageResult !== null) {
                return Promise.resolve(mockWarningMessageResult ?? undefined);
            }
            return Promise.resolve(items[0] || message);
        },
        showInputBox(_options?: any): Promise<string | undefined> {
            if (mockInputBoxResult !== null) {
                return Promise.resolve(mockInputBoxResult ?? undefined);
            }
            return Promise.resolve('test prompt');
        },
        showQuickPick(items: any[] | Promise<any[]>, _options?: any): Promise<any> {
            if (mockQuickPickResult !== undefined) {
                return Promise.resolve(mockQuickPickResult);
            }
            if (Array.isArray(items) && items.length > 0) {
                return Promise.resolve(items[0]);
            }
            return Promise.resolve(undefined);
        },
        withProgress(_options: any, task: (progress: any, token: any) => Promise<any>): Promise<any> {
            return task(
                { report: () => {} },
                { onCancellationRequested: (_cb: any) => ({ dispose: () => {} }) }
            );
        }
    },
    StatusBarAlignment: {
        Left: 1,
        Right: 2,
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
        set workspaceFolders(folders: any[] | undefined) {
            mockWorkspaceFolders = folders;
        },
        onDidChangeWorkspaceFolders(listener: any): MockDisposable {
            workspaceFolderChangeListeners.push(listener);
            return {
                dispose: () => {
                    const idx = workspaceFolderChangeListeners.indexOf(listener);
                    if (idx >= 0) {
                        workspaceFolderChangeListeners.splice(idx, 1);
                    }
                }
            };
        },
        getConfiguration(section?: string) {
            const sectionSettings = (section && mockConfiguration[section]) || {};
            return {
                get: <T>(key: string, defaultValue?: T): T | undefined => {
                    if (key in sectionSettings) {
                        return sectionSettings[key];
                    }
                    return defaultValue;
                },
                has: (key: string): boolean => {
                    return key in sectionSettings;
                },
            };
        }
    }
};

export function resetMocks(): void {
    registeredCommands.clear();
    informationMessages.length = 0;
    errorMessages.length = 0;
    warningMessages.length = 0;
    createdOutputChannel = undefined;
    createdStatusBarItem = undefined;
    mockQuickPickResult = undefined;
    mockInformationMessageResult = null;
    mockWarningMessageResult = null;
    mockErrorMessageResult = null;
    mockInputBoxResult = null;
    mockConfiguration = {};
    workspaceFolderChangeListeners.length = 0;
    mockWorkspaceFolders = [
        { uri: { fsPath: '/test/workspace' } }
    ];
}
