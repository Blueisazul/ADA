/**
 * ADA 0.4 — VS Code Client Protocol & Transport Contracts
 * Derives strictly from ada.server.py JSON-RPC 2.0 specifications.
 */

export const MAX_PAYLOAD_BYTES = 10 * 1024 * 1024; // 10 MB

export type ClientState = 'STOPPED' | 'STARTING' | 'RUNNING' | 'STOPPING' | 'FAILED' | 'DISPOSED';

export interface PythonCommand {
    executable: string;
    prefixArgs: string[];
}

export interface AdaClientOptions {
    workspaceRoot: string;
    serverRoot?: string;
    pythonPath?: string;
    serverArgs?: string[];
    requestTimeoutMs?: number;
    shutdownTimeoutMs?: number;
    logger?: (message: string) => void;
}

export interface InitializeResult {
    protocol_version: string;
    server_version: string;
    capabilities: {
        modes: string[];
        approvals: boolean;
        streaming_events: boolean;
    };
    workspace: string;
}

export interface StartSessionResult {
    session_id: string;
    active_mode: string;
    workspace_path: string;
}

export interface SendMessageResult {
    session_id: string;
    success: boolean;
    status: string;
    output: string;
    summary: string;
    mode_used: string;
    iterations: number;
    errors: string[];
    metadata: Record<string, any>;
}

export interface AdaNotification {
    method: string;
    params: {
        session_id: string;
        event_type: string;
        payload: Record<string, any>;
        timestamp: string;
    };
}

export interface IDisposable {
    dispose(): void;
}

export interface IAdaClient extends IDisposable {
    readonly state: ClientState;

    start(): Promise<InitializeResult>;
    stop(): Promise<void>;
    restart(): Promise<InitializeResult>;

    request<T = any>(method: string, params?: Record<string, any>, timeoutMs?: number): Promise<T>;

    startSession(sessionId?: string, mode?: 'ASK' | 'ARCHITECT' | 'CODE'): Promise<StartSessionResult>;
    setSessionMode(sessionId: string, mode: 'ASK' | 'ARCHITECT' | 'CODE'): Promise<{ session_id: string; active_mode: string }>;
    sendMessage(sessionId: string, prompt: string): Promise<SendMessageResult>;
    resolveApproval(requestId: string, approved: boolean, sessionId?: string): Promise<{ request_id: string; resolved: boolean }>;
    cancelExecution(sessionId: string): Promise<{ session_id: string; cancelled: boolean }>;
    closeSession(sessionId: string): Promise<{ session_id: string; closed: boolean }>;

    onNotification(listener: (notification: AdaNotification) => void): IDisposable;
    onError(listener: (error: any) => void): IDisposable;
}
