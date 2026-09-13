/**
 * ADA 0.4 — VS Code Session Controller
 * Coordinates VS Code session lifecycle, command dispatch, approval management,
 * and high-level typed events without holding Agent authority.
 */

import {
    IAdaClient,
    AdaNotification,
    SendMessageResult,
    IDisposable,
} from './protocol';
import {
    AdaInvalidStateError,
} from './errors';
import { AdaClient } from './client';

export type SessionControllerState =
    | 'STOPPED'
    | 'STARTING'
    | 'RUNNING'
    | 'EXECUTING'
    | 'STOPPING'
    | 'FAILED'
    | 'DISPOSED';

export interface SessionInfo {
    readonly sessionId: string;
    readonly activeMode: string;
    readonly workspaceRoot: string;
}

export interface PendingApprovalRequest {
    readonly requestId: string;
    readonly sessionId: string;
    readonly toolName: string;
    readonly arguments: Record<string, any>;
    readonly reason: string;
    readonly createdAt: number;
}

export interface ControllerStateChangeEvent {
    readonly previousState: SessionControllerState;
    readonly currentState: SessionControllerState;
    readonly reason?: string;
}

export interface ApprovalResolvedEvent {
    readonly requestId: string;
    readonly approved: boolean;
    readonly resolved: boolean;
}

export interface AdaSessionControllerOptions {
    readonly workspaceRoot: string;
    readonly client?: IAdaClient;
    readonly serverRoot?: string;
    readonly pythonPath?: string;
    readonly defaultMode?: 'ASK' | 'ARCHITECT' | 'CODE';
    readonly requestTimeoutMs?: number;
    readonly shutdownTimeoutMs?: number;
    readonly logger?: (message: string) => void;
}

export interface IAdaSessionController extends IDisposable {
    readonly state: SessionControllerState;
    readonly sessionInfo: SessionInfo | undefined;
    readonly pendingApprovals: ReadonlyMap<string, PendingApprovalRequest>;
    readonly workspaceRoot: string;

    start(): Promise<SessionInfo>;
    stop(): Promise<void>;
    restart(): Promise<SessionInfo>;

    sendMessage(prompt: string): Promise<SendMessageResult>;
    cancel(): Promise<boolean>;
    setMode(mode: 'ASK' | 'ARCHITECT' | 'CODE'): Promise<string>;
    resolveApproval(requestId: string, approved: boolean): Promise<boolean>;

    onWorkspaceChanged(newWorkspaceRoot: string): Promise<void>;

    onStateChange(listener: (event: ControllerStateChangeEvent) => void): IDisposable;
    onEvent(listener: (notification: AdaNotification) => void): IDisposable;
    onApprovalRequested(listener: (request: PendingApprovalRequest) => void): IDisposable;
    onApprovalResolved(listener: (event: ApprovalResolvedEvent) => void): IDisposable;
    onError(listener: (error: Error) => void): IDisposable;
}

class SimpleEmitter<T> implements IDisposable {
    private listeners: ((event: T) => void)[] = [];

    event = (listener: (event: T) => void): IDisposable => {
        this.listeners.push(listener);
        return {
            dispose: () => {
                const idx = this.listeners.indexOf(listener);
                if (idx !== -1) {
                    this.listeners.splice(idx, 1);
                }
            },
        };
    };

    fire(data: T): void {
        const copy = [...this.listeners];
        for (const listener of copy) {
            try {
                listener(data);
            } catch {
                // Isolate listener errors
            }
        }
    }

    dispose(): void {
        this.listeners = [];
    }
}

export class AdaSessionController implements IAdaSessionController {
    private _state: SessionControllerState = 'STOPPED';
    private _sessionInfo: SessionInfo | undefined = undefined;
    private _pendingApprovals: Map<string, PendingApprovalRequest> = new Map();
    private _workspaceRoot: string;
    private client: IAdaClient;
    private clientDisposables: IDisposable[] = [];

    private activeStartPromise: Promise<SessionInfo> | undefined;
    private activeStopPromise: Promise<void> | undefined;
    private activeRestartPromise: Promise<SessionInfo> | undefined;

    private invalidatedSessionIds: Set<string> = new Set();

    private stateChangeEmitter = new SimpleEmitter<ControllerStateChangeEvent>();
    private eventEmitter = new SimpleEmitter<AdaNotification>();
    private approvalRequestedEmitter = new SimpleEmitter<PendingApprovalRequest>();
    private approvalResolvedEmitter = new SimpleEmitter<ApprovalResolvedEvent>();
    private errorEmitter = new SimpleEmitter<Error>();

    constructor(private readonly options: AdaSessionControllerOptions) {
        this._workspaceRoot = options.workspaceRoot;
        if (options.client) {
            this.client = options.client;
        } else {
            this.client = new AdaClient({
                workspaceRoot: this._workspaceRoot,
                serverRoot: options.serverRoot,
                pythonPath: options.pythonPath,
                requestTimeoutMs: options.requestTimeoutMs,
                shutdownTimeoutMs: options.shutdownTimeoutMs,
                logger: options.logger,
            });
        }

        this.clientDisposables.push(
            this.client.onNotification((notif) => this.handleNotification(notif)),
            this.client.onError((err) => this.handleClientError(err))
        );
    }

    get state(): SessionControllerState {
        return this._state;
    }

    get sessionInfo(): SessionInfo | undefined {
        return this._sessionInfo;
    }

    get pendingApprovals(): ReadonlyMap<string, PendingApprovalRequest> {
        return this._pendingApprovals;
    }

    get workspaceRoot(): string {
        return this._workspaceRoot;
    }

    start(): Promise<SessionInfo> {
        if (this._state === 'DISPOSED') {
            return Promise.reject(new AdaInvalidStateError('Cannot start: AdaSessionController is disposed'));
        }
        if ((this._state === 'RUNNING' || this._state === 'EXECUTING') && this._sessionInfo) {
            return Promise.resolve(this._sessionInfo);
        }
        if (this.activeStartPromise) {
            return this.activeStartPromise;
        }
        if (this._state === 'STOPPING') {
            return Promise.reject(new AdaInvalidStateError('Cannot start while controller is stopping'));
        }
        if (!this._workspaceRoot || this._workspaceRoot.trim() === '') {
            return Promise.reject(new AdaInvalidStateError('ADA requires an open workspace folder. Please open a folder before starting.'));
        }

        this._transitionTo('STARTING');
        this.activeStartPromise = (async () => {
            try {
                await this.client.start();
                const defaultMode = this.options.defaultMode || 'CODE';
                const sessionRes = await this.client.startSession(undefined, defaultMode);
                this._sessionInfo = {
                    sessionId: sessionRes.session_id,
                    activeMode: sessionRes.active_mode,
                    workspaceRoot: sessionRes.workspace_path || this._workspaceRoot,
                };
                this._transitionTo('RUNNING');
                return this._sessionInfo;
            } catch (err: any) {
                this._sessionInfo = undefined;
                this._transitionTo('FAILED', err?.message || String(err));
                this.errorEmitter.fire(err instanceof Error ? err : new Error(String(err)));
                throw err;
            } finally {
                this.activeStartPromise = undefined;
            }
        })();
        return this.activeStartPromise;
    }

    stop(): Promise<void> {
        if (this._state === 'STOPPED' || this._state === 'DISPOSED') {
            return Promise.resolve();
        }
        if (this.activeStopPromise) {
            return this.activeStopPromise;
        }

        const inFlightStart = this.activeStartPromise;
        this.activeStopPromise = (async () => {
            if (inFlightStart) {
                try {
                    await inFlightStart;
                } catch {
                    // Ignore start error during stop
                }
            }
            await this.performStop();
        })().finally(() => {
            this.activeStopPromise = undefined;
        });
        return this.activeStopPromise;
    }

    private async performStop(): Promise<void> {
        this._transitionTo('STOPPING');
        this.clearPendingApprovals('Session stopped');

        const sid = this._sessionInfo?.sessionId;
        if (sid) {
            this.invalidatedSessionIds.add(sid);
        }
        this._sessionInfo = undefined;

        if (sid && this.client.state === 'RUNNING') {
            try {
                await this.client.cancelExecution(sid);
            } catch {
                // Best effort
            }
            try {
                await this.client.closeSession(sid);
            } catch {
                // Best effort
            }
        }

        try {
            await this.client.stop();
        } catch {
            // Best effort
        }

        if (this._state !== 'DISPOSED') {
            this._transitionTo('STOPPED');
        }
    }

    restart(): Promise<SessionInfo> {
        if (this._state === 'DISPOSED') {
            return Promise.reject(new AdaInvalidStateError('Cannot restart: AdaSessionController is disposed'));
        }
        if (this.activeRestartPromise) {
            return this.activeRestartPromise;
        }

        this.activeRestartPromise = (async () => {
            try {
                const inFlightStart = this.activeStartPromise;
                if (inFlightStart) {
                    try {
                        await inFlightStart;
                    } catch {
                        // Start failed, proceed with restart
                    }
                }

                const sid = this._sessionInfo?.sessionId;
                if (sid) {
                    this.invalidatedSessionIds.add(sid);
                }
                if (sid && this.client.state === 'RUNNING') {
                    try {
                        await this.client.cancelExecution(sid);
                    } catch {
                        // Best effort
                    }
                    try {
                        await this.client.closeSession(sid);
                    } catch {
                        // Best effort
                    }
                }

                this.clearPendingApprovals('Session restarted');
                this._sessionInfo = undefined;

                this._transitionTo('STARTING');
                await this.client.restart();

                const defaultMode = this.options.defaultMode || 'CODE';
                const sessionRes = await this.client.startSession(undefined, defaultMode);

                this._sessionInfo = {
                    sessionId: sessionRes.session_id,
                    activeMode: sessionRes.active_mode,
                    workspaceRoot: sessionRes.workspace_path || this._workspaceRoot,
                };

                this._transitionTo('RUNNING');
                return this._sessionInfo;
            } catch (err: any) {
                this._sessionInfo = undefined;
                this._transitionTo('FAILED', err?.message || String(err));
                this.errorEmitter.fire(err instanceof Error ? err : new Error(String(err)));
                throw err;
            } finally {
                this.activeRestartPromise = undefined;
            }
        })();
        return this.activeRestartPromise;
    }

    async sendMessage(prompt: string): Promise<SendMessageResult> {
        if (this._state !== 'RUNNING') {
            throw new AdaInvalidStateError(`Cannot send message: controller is in state ${this._state}. Expected RUNNING.`);
        }
        if (!this._sessionInfo) {
            throw new AdaInvalidStateError('Cannot send message: no active session.');
        }
        if (!prompt || typeof prompt !== 'string' || prompt.trim() === '') {
            throw new AdaInvalidStateError('Prompt cannot be empty.');
        }

        this._transitionTo('EXECUTING');
        try {
            const result = await this.client.sendMessage(this._sessionInfo.sessionId, prompt);
            return result;
        } catch (err: any) {
            this.errorEmitter.fire(err instanceof Error ? err : new Error(String(err)));
            throw err;
        } finally {
            if ((this._state as SessionControllerState) === 'EXECUTING') {
                this._transitionTo('RUNNING');
            }
        }
    }

    async cancel(): Promise<boolean> {
        if (this._state !== 'EXECUTING' || !this._sessionInfo) {
            return false;
        }
        try {
            const res = await this.client.cancelExecution(this._sessionInfo.sessionId);
            return res.cancelled;
        } catch (err: any) {
            this.errorEmitter.fire(err instanceof Error ? err : new Error(String(err)));
            return false;
        }
    }

    async setMode(mode: 'ASK' | 'ARCHITECT' | 'CODE'): Promise<string> {
        if (this._state !== 'RUNNING' && this._state !== 'EXECUTING') {
            throw new AdaInvalidStateError(`Cannot set mode while controller is in state ${this._state}.`);
        }
        if (!this._sessionInfo) {
            throw new AdaInvalidStateError('Cannot set mode: no active session.');
        }
        try {
            const res = await this.client.setSessionMode(this._sessionInfo.sessionId, mode);
            if (this._sessionInfo && this._sessionInfo.sessionId === res.session_id) {
                this._sessionInfo = {
                    ...this._sessionInfo,
                    activeMode: res.active_mode,
                };
            }
            return res.active_mode;
        } catch (err: any) {
            this.errorEmitter.fire(err instanceof Error ? err : new Error(String(err)));
            throw err;
        }
    }

    async resolveApproval(requestId: string, approved: boolean): Promise<boolean> {
        if (this._state === 'DISPOSED' || this._state === 'STOPPED') {
            throw new AdaInvalidStateError(`Cannot resolve approval in state ${this._state}.`);
        }
        const req = this._pendingApprovals.get(requestId);
        if (!req) {
            return false;
        }
        this._pendingApprovals.delete(requestId);

        try {
            const res = await this.client.resolveApproval(requestId, approved, req.sessionId);
            this.approvalResolvedEmitter.fire({
                requestId,
                approved,
                resolved: res.resolved,
            });
            return res.resolved;
        } catch (err: any) {
            this.errorEmitter.fire(err instanceof Error ? err : new Error(String(err)));
            throw err;
        }
    }

    async onWorkspaceChanged(newWorkspaceRoot: string): Promise<void> {
        if (this._state === 'DISPOSED') {
            return;
        }
        if (newWorkspaceRoot === this._workspaceRoot) {
            return;
        }
        this._workspaceRoot = newWorkspaceRoot;
        if (this._state !== 'STOPPED') {
            await this.stop();
            this.errorEmitter.fire(
                new AdaInvalidStateError(
                    `Workspace changed to '${newWorkspaceRoot}'. Active ADA session was stopped.`
                )
            );
        }
    }

    onStateChange(listener: (event: ControllerStateChangeEvent) => void): IDisposable {
        return this.stateChangeEmitter.event(listener);
    }

    onEvent(listener: (notification: AdaNotification) => void): IDisposable {
        return this.eventEmitter.event(listener);
    }

    onApprovalRequested(listener: (request: PendingApprovalRequest) => void): IDisposable {
        return this.approvalRequestedEmitter.event(listener);
    }

    onApprovalResolved(listener: (event: ApprovalResolvedEvent) => void): IDisposable {
        return this.approvalResolvedEmitter.event(listener);
    }

    onError(listener: (error: Error) => void): IDisposable {
        return this.errorEmitter.event(listener);
    }

    private handleNotification(notification: AdaNotification): void {
        if (this._state === 'DISPOSED' || this._state === 'STOPPED') {
            return;
        }

        const sid = notification.params?.session_id;

        // 1. Immediately drop events from any previously invalidated/stale session
        if (sid && this.invalidatedSessionIds.has(sid)) {
            return;
        }

        // 2. If active sessionInfo is already established, drop events with mismatching session_id
        if (this._sessionInfo && sid && sid !== this._sessionInfo.sessionId) {
            return;
        }

        const eventType = notification.params?.event_type;
        const payload = notification.params?.payload;

        // Capture approval requested
        if (eventType === 'state_change' && payload?.change_type === 'approval_requested') {
            const reqId = payload.request_id;
            if (reqId) {
                const req: PendingApprovalRequest = {
                    requestId: reqId,
                    sessionId: payload.session_id || sid || '',
                    toolName: payload.tool_name || '',
                    arguments: payload.arguments || {},
                    reason: payload.reason || '',
                    createdAt: Date.now(),
                };
                this._pendingApprovals.set(reqId, req);
                this.approvalRequestedEmitter.fire(req);
            }
        }

        // Capture mode changed
        if (eventType === 'state_change' && payload?.change_type === 'mode_changed') {
            const newMode = payload.new_mode;
            if (newMode && this._sessionInfo) {
                this._sessionInfo = {
                    ...this._sessionInfo,
                    activeMode: newMode,
                };
            }
        }

        // Forward to event listeners
        this.eventEmitter.fire(notification);
    }

    private handleClientError(err: any): void {
        if (this._state === 'DISPOSED' || this._state === 'STOPPING' || this._state === 'STOPPED') {
            return;
        }

        if (this.client.state === 'FAILED' || this.client.state === 'STOPPED') {
            this.clearPendingApprovals('Process terminated');
            this._sessionInfo = undefined;
            this._transitionTo('FAILED', err?.message || String(err));
        }

        this.errorEmitter.fire(err instanceof Error ? err : new Error(String(err)));
    }

    private clearPendingApprovals(_reason: string): void {
        for (const [reqId] of this._pendingApprovals) {
            this.approvalResolvedEmitter.fire({
                requestId: reqId,
                approved: false,
                resolved: false,
            });
        }
        this._pendingApprovals.clear();
    }

    private _transitionTo(newState: SessionControllerState, reason?: string): void {
        if (this._state === newState) {
            return;
        }
        const previousState = this._state;
        this._state = newState;
        this.stateChangeEmitter.fire({
            previousState,
            currentState: newState,
            reason,
        });
    }

    dispose(): void {
        if (this._state === 'DISPOSED') {
            return;
        }
        this._transitionTo('DISPOSED');
        this.clearPendingApprovals('Disposed');
        this._sessionInfo = undefined;
        this.invalidatedSessionIds.clear();

        for (const d of this.clientDisposables) {
            try {
                d.dispose();
            } catch {
                // Ignore
            }
        }
        this.clientDisposables = [];

        try {
            this.client.dispose();
        } catch {
            // Ignore
        }

        this.stateChangeEmitter.dispose();
        this.eventEmitter.dispose();
        this.approvalRequestedEmitter.dispose();
        this.approvalResolvedEmitter.dispose();
        this.errorEmitter.dispose();
    }
}
