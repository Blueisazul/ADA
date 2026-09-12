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
export let createdOutputChannel: MockOutputChannel | undefined;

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
        showInformationMessage(message: string): Promise<string | undefined> {
            informationMessages.push(message);
            return Promise.resolve(message);
        }
    }
};

export function resetMocks(): void {
    registeredCommands.clear();
    informationMessages.length = 0;
    createdOutputChannel = undefined;
}
