/**
 * ADA 0.4 — VS Code AdaClient Transport Client
 * Protocol and transport client connecting to ada.server over stdio JSON-RPC 2.0.
 * Preserves absolute authority in Python Core; TypeScript acts strictly as host transport.
 */

import * as child_process from 'child_process';
import * as path from 'path';
import {
    AdaRpcError,
    AdaTransportError,
    AdaProcessError,
    AdaTimeoutError,
    AdaInvalidStateError,
} from './errors';
import { BoundedLineDecoder } from './lineDecoder';
import {
    AdaClientOptions,
    AdaNotification,
    ClientState,
    IAdaClient,
    IDisposable,
    InitializeResult,
    MAX_PAYLOAD_BYTES,
    PythonCommand,
    SendMessageResult,
    StartSessionResult,
} from './protocol';
import { getPythonCommandCandidates } from './pythonResolver';

interface PendingRequest {
    id: number;
    method: string;
    resolve: (result: any) => void;
    reject: (error: Error) => void;
    timer?: NodeJS.Timeout;
    timestamp: number;
}

export class AdaClient implements IAdaClient {
    private _state: ClientState = 'STOPPED';
    private nextRequestId = 1;
    private readonly pendingRequests = new Map<number, PendingRequest>();
    private readonly notificationListeners = new Set<(notification: AdaNotification) => void>();
    private readonly errorListeners = new Set<(error: any) => void>();
    private child?: child_process.ChildProcess;
    private childExited = false;
    private lineDecoder = new BoundedLineDecoder();
    private stderrRingBuffer: string[] = [];
    private initResult?: InitializeResult;
    private activeStartPromise?: Promise<InitializeResult>;
    private activeRestartPromise?: Promise<InitializeResult>;
    private activeStopPromise?: Promise<void>;

    constructor(public readonly options: AdaClientOptions) {}

    public get state(): ClientState {
        return this._state;
    }

    private log(message: string): void {
        if (this.options.logger) {
            this.options.logger(message);
        }
    }

    private getStderrSummary(): string {
        return this.stderrRingBuffer.slice(-15).join('').trim();
    }

    private settleRequest(id: number, action: (req: PendingRequest) => void): void {
        const req = this.pendingRequests.get(id);
        if (!req) {
            return;
        }
        this.pendingRequests.delete(id);
        if (req.timer) {
            clearTimeout(req.timer);
            req.timer = undefined;
        }
        action(req);
    }

    private drainPendingRequests(error: Error): void {
        const entries = Array.from(this.pendingRequests.entries());
        this.pendingRequests.clear();
        for (const [, req] of entries) {
            if (req.timer) {
                clearTimeout(req.timer);
                req.timer = undefined;
            }
            req.reject(error);
        }
    }

    public onNotification(listener: (notification: AdaNotification) => void): IDisposable {
        this.notificationListeners.add(listener);
        return {
            dispose: () => {
                this.notificationListeners.delete(listener);
            },
        };
    }

    private emitNotification(notification: AdaNotification): void {
        for (const listener of this.notificationListeners) {
            try {
                listener(notification);
            } catch (err: any) {
                this.log(`[AdaClient] Error in notification listener: ${err.message}`);
            }
        }
    }

    public onError(listener: (error: any) => void): IDisposable {
        this.errorListeners.add(listener);
        return {
            dispose: () => {
                this.errorListeners.delete(listener);
            },
        };
    }

    private emitError(error: any): void {
        for (const listener of this.errorListeners) {
            try {
                listener(error);
            } catch (err: any) {
                this.log(`[AdaClient] Error in error listener: ${err.message}`);
            }
        }
    }

    public start(): Promise<InitializeResult> {
        if (this._state === 'DISPOSED') {
            return Promise.reject(new AdaInvalidStateError('Cannot start: AdaClient is DISPOSED'));
        }
        if (this._state === 'RUNNING') {
            return Promise.resolve(this.initResult!);
        }
        if (this._state === 'STARTING' && this.activeStartPromise) {
            return this.activeStartPromise;
        }
        if (this._state === 'STOPPING') {
            return Promise.reject(new AdaInvalidStateError('Cannot start: AdaClient is STOPPING'));
        }

        this._state = 'STARTING';
        this.lineDecoder.reset();
        this.stderrRingBuffer = [];

        this.activeStartPromise = (async () => {
            try {
                await this.spawnProcess();
                if ((this._state as ClientState) === 'DISPOSED' || (this._state as ClientState) === 'STOPPING') {
                    await this.cleanupProcess();
                    return { protocol_version: '2.0', server_version: '', capabilities: { modes: [], approvals: false, streaming_events: false }, workspace: '' };
                }
                this._state = 'RUNNING';

                // Perform initialize handshake
                const res = await this.request<InitializeResult>('initialize', {
                    workspace_root: this.options.workspaceRoot,
                });
                if ((this._state as ClientState) === 'DISPOSED' || (this._state as ClientState) === 'STOPPING') {
                    await this.cleanupProcess();
                    return res;
                }
                this.initResult = res;
                return res;
            } catch (err: any) {
                if ((this._state as ClientState) !== 'DISPOSED' && (this._state as ClientState) !== 'STOPPING') {
                    this._state = 'FAILED';
                }
                await this.cleanupProcess();
                throw err;
            } finally {
                this.activeStartPromise = undefined;
            }
        })();

        return this.activeStartPromise;
    }

    private async spawnProcess(): Promise<void> {
        const candidates = getPythonCommandCandidates(this.options.workspaceRoot, this.options.pythonPath);
        let lastError: Error | undefined;

        for (const cmd of candidates) {
            try {
                const child = await this.trySpawnCandidate(cmd);
                this.child = child;
                this.setupChildHandlers(child);
                return;
            } catch (err: any) {
                lastError = err;
                this.log(`[AdaClient] Candidate '${cmd.executable}' failed to spawn: ${err.message}`);
            }
        }

        throw new AdaProcessError(
            `Failed to spawn Python process. Checked candidates: ${candidates.map(c => c.executable).join(', ')}. Error: ${lastError?.message}`,
            null,
            this.getStderrSummary()
        );
    }

    private trySpawnCandidate(cmd: PythonCommand): Promise<child_process.ChildProcess> {
        return new Promise<child_process.ChildProcess>((resolve, reject) => {
            const customArgs = this.options.serverArgs || [];
            const fullArgs = [
                ...cmd.prefixArgs,
                '-u',
                '-m',
                'ada.server',
                '--workspace',
                this.options.workspaceRoot,
                ...customArgs,
            ];

            let spawned = false;
            let child: child_process.ChildProcess;

            try {
                const spawnEnv: NodeJS.ProcessEnv = {
                    ...process.env,
                    PYTHONUNBUFFERED: '1',
                    PYTHONIOENCODING: 'utf-8',
                };

                if (this.options.serverRoot) {
                    let existingPythonPath: string | undefined;
                    for (const key of Object.keys(process.env)) {
                        if (key.toLowerCase() === 'pythonpath' && process.env[key]) {
                            existingPythonPath = process.env[key];
                            break;
                        }
                    }

                    for (const key of Object.keys(spawnEnv)) {
                        if (key.toLowerCase() === 'pythonpath') {
                            delete spawnEnv[key];
                        }
                    }

                    spawnEnv.PYTHONPATH = existingPythonPath
                        ? `${this.options.serverRoot}${path.delimiter}${existingPythonPath}`
                        : this.options.serverRoot;
                }

                child = child_process.spawn(cmd.executable, fullArgs, {
                    cwd: this.options.workspaceRoot,
                    shell: false,
                    windowsHide: true,
                    stdio: ['pipe', 'pipe', 'pipe'],
                    env: spawnEnv,
                });
            } catch (err) {
                reject(err);
                return;
            }

            const onError = (err: Error) => {
                if (!spawned) {
                    reject(err);
                }
            };

            child.once('error', onError);

            // If it didn't error immediately, consider spawn successful
            setImmediate(() => {
                child.removeListener('error', onError);
                spawned = true;
                resolve(child);
            });
        });
    }

    private setupChildHandlers(child: child_process.ChildProcess): void {
        child.stdout?.on('data', (chunk: Buffer) => {
            const decodedLines = this.lineDecoder.push(chunk);
            for (const item of decodedLines) {
                if (item.oversized) {
                    this.log('[AdaClient] Warning: Received line exceeding 10 MB payload limit from server; discarded.');
                    continue;
                }
                if (item.line !== undefined) {
                    this.handleIncomingLine(item.line);
                }
            }
        });

        child.stdout?.on('end', () => {
            const trailing = this.lineDecoder.end();
            if (trailing?.line && !trailing.truncated) {
                this.handleIncomingLine(trailing.line);
            }
        });

        child.stderr?.on('data', (chunk: Buffer) => {
            const text = chunk.toString('utf8');
            this.log(`[ADA Server stderr] ${text}`);
            this.stderrRingBuffer.push(text);
            if (this.stderrRingBuffer.length > 50) {
                this.stderrRingBuffer.shift();
            }
        });

        child.stdin?.on('error', (err: Error) => {
            this.log(`[AdaClient] stdin error: ${err.message}`);
        });

        child.stdout?.on('error', (err: Error) => {
            this.log(`[AdaClient] stdout error: ${err.message}`);
        });

        child.on('error', (err: Error) => {
            this.log(`[AdaClient] Child process error: ${err.message}`);
            if (this._state === 'RUNNING') {
                this._state = 'FAILED';
                this.drainPendingRequests(new AdaProcessError(`Child process error: ${err.message}`, null, this.getStderrSummary()));
            }
        });

        child.on('exit', (code: number | null, signal: string | null) => {
            this.childExited = true;
            this.log(`[AdaClient] Child process exited (code: ${code}, signal: ${signal})`);
            if (this._state === 'RUNNING') {
                this._state = 'FAILED';
                this.drainPendingRequests(
                    new AdaProcessError(
                        `ADA server process exited unexpectedly (code: ${code}, signal: ${signal})`,
                        code,
                        this.getStderrSummary()
                    )
                );
            }
        });

        child.on('close', () => {
            this.childExited = true;
        });
    }

    private handleIncomingLine(lineStr: string): void {
        const trimmed = lineStr.trim();
        if (!trimmed) {
            return;
        }

        let msg: any;
        try {
            msg = JSON.parse(trimmed);
        } catch (err: any) {
            const parseErr = new AdaTransportError(
                `JSON parse error on incoming line: ${err.message}. Raw: ${trimmed.slice(0, 120)}`,
                err
            );
            this.log(`[AdaClient] ${parseErr.message}`);
            this.emitError(parseErr);
            return;
        }

        if (!msg || typeof msg !== 'object') {
            const protoErr = new AdaTransportError(`Invalid non-object payload on stdout: ${trimmed.slice(0, 120)}`);
            this.log(`[AdaClient] ${protoErr.message}`);
            this.emitError(protoErr);
            return;
        }

        // Check if JSON-RPC notification (method present, no id)
        if (typeof msg.method === 'string' && (msg.id === undefined || msg.id === null)) {
            this.emitNotification({
                method: msg.method,
                params: msg.params || {},
            });
            return;
        }

        // Response must contain id
        const id = msg.id;
        if (id === undefined || id === null) {
            return;
        }

        const numericId = typeof id === 'number' ? id : parseInt(id, 10);
        const pending = this.pendingRequests.get(numericId);
        if (!pending) {
            this.log(`[AdaClient] Received response for unknown/settled request id: ${id}`);
            return;
        }

        if ('error' in msg && msg.error !== null) {
            const errObj = msg.error;
            const code = typeof errObj.code === 'number' ? errObj.code : -32603;
            const message = errObj.message || 'Unknown RPC error';
            this.settleRequest(numericId, req => {
                req.reject(new AdaRpcError(code, message, errObj.data));
            });
        } else if ('result' in msg) {
            this.settleRequest(numericId, req => {
                req.resolve(msg.result);
            });
        } else {
            this.settleRequest(numericId, req => {
                req.reject(
                    new AdaRpcError(-32600, 'Invalid JSON-RPC 2.0 response: missing both "result" and "error" members')
                );
            });
        }
    }

    public async request<T = any>(method: string, params: Record<string, any> = {}, timeoutMs?: number): Promise<T> {
        if (this._state === 'DISPOSED') {
            throw new AdaInvalidStateError('Cannot send request: AdaClient is DISPOSED');
        }
        if (this._state !== 'RUNNING') {
            throw new AdaInvalidStateError(`Cannot send request '${method}' in state '${this._state}'`);
        }
        if (!this.child || !this.child.stdin || !this.child.stdin.writable) {
            throw new AdaTransportError('Cannot send request: Process stdin is not writable');
        }

        const id = this.nextRequestId++;
        const payload = {
            jsonrpc: '2.0',
            id,
            method,
            params,
        };

        const jsonStr = JSON.stringify(payload);
        const byteLen = Buffer.byteLength(jsonStr, 'utf8');
        if (byteLen > MAX_PAYLOAD_BYTES) {
            throw new AdaTransportError(
                `Outgoing payload exceeds maximum limit of ${MAX_PAYLOAD_BYTES} bytes (${byteLen} bytes)`
            );
        }

        return new Promise<T>((resolve, reject) => {
            const effTimeout = timeoutMs !== undefined ? timeoutMs : this.options.requestTimeoutMs;
            let timer: NodeJS.Timeout | undefined;

            if (effTimeout && effTimeout > 0) {
                timer = setTimeout(() => {
                    this.settleRequest(id, req => {
                        req.reject(
                            new AdaTimeoutError(
                                `Request '${method}' (id: ${id}) timed out after ${effTimeout}ms`,
                                effTimeout
                            )
                        );
                    });
                }, effTimeout);
            }

            const pending: PendingRequest = {
                id,
                method,
                resolve,
                reject,
                timer,
                timestamp: Date.now(),
            };

            this.pendingRequests.set(id, pending);

            try {
                this.child!.stdin!.write(jsonStr + '\n', 'utf8', (err) => {
                    if (err) {
                        this.settleRequest(id, req => {
                            req.reject(new AdaTransportError(`Failed to write request to stdin: ${err.message}`, err));
                        });
                    }
                });
            } catch (err: any) {
                this.settleRequest(id, req => {
                    req.reject(new AdaTransportError(`Exception writing request to stdin: ${err.message}`, err));
                });
            }
        });
    }

    public stop(): Promise<void> {
        if (this._state === 'DISPOSED') {
            return Promise.reject(new AdaInvalidStateError('Cannot stop: AdaClient is DISPOSED'));
        }
        if (this._state === 'STOPPED') {
            return Promise.resolve();
        }
        if (this._state === 'STOPPING' && this.activeStopPromise) {
            return this.activeStopPromise;
        }

        const inFlightStart = this.activeStartPromise;
        this._state = 'STOPPING';
        this.activeStopPromise = (async () => {
            try {
                if (inFlightStart) {
                    try {
                        await inFlightStart;
                    } catch {
                        return;
                    }
                }
                await this.performStop();
            } finally {
                this.activeStopPromise = undefined;
                if ((this._state as ClientState) !== 'DISPOSED') {
                    this._state = 'STOPPED';
                }
            }
        })();

        return this.activeStopPromise;
    }

    private async performStop(): Promise<void> {
        const child = this.child;
        const isAlreadyDead = !child || this.childExited || (child.exitCode !== null && child.exitCode !== undefined) || (child.signalCode !== null && child.signalCode !== undefined);
        if (isAlreadyDead) {
            this.drainPendingRequests(new AdaProcessError('Client is stopping; in-flight request aborted'));
            await this.cleanupProcess();
            return;
        }

        // Drain pending requests
        this.drainPendingRequests(new AdaProcessError('Client is stopping; in-flight request aborted'));

        const shutdownTimeout = this.options.shutdownTimeoutMs ?? 2000;
        let exitedCleanly = false;

        const exitPromise = new Promise<void>((resolve) => {
            if (!this.child || this.childExited || (this.child.exitCode !== null && this.child.exitCode !== undefined) || (this.child.signalCode !== null && this.child.signalCode !== undefined)) {
                resolve();
                return;
            }
            const onExit = () => resolve();
            child.once('exit', onExit);
            child.once('close', onExit);
        });

        try {
            if (child.stdin && child.stdin.writable) {
                const shutdownPayload = JSON.stringify({
                    jsonrpc: '2.0',
                    id: this.nextRequestId++,
                    method: 'shutdown',
                    params: {},
                });
                child.stdin.write(shutdownPayload + '\n');
                child.stdin.end();
            }

            await Promise.race([
                exitPromise,
                new Promise<void>((_, reject) => setTimeout(() => reject(new Error('Shutdown timeout')), shutdownTimeout)),
            ]);
            exitedCleanly = true;
        } catch {
            // Timeout or broken pipe
        }

        if (!exitedCleanly && this.child && !this.childExited && this.child.exitCode === null && this.child.signalCode === null) {
            this.log('[AdaClient] Graceful shutdown timed out; force killing process');
            try {
                this.child.kill();
            } catch {
                // Ignore kill errors
            }
            await Promise.race([
                exitPromise,
                new Promise<void>((r) => setTimeout(r, 1000)),
            ]);
        }

        await this.cleanupProcess();
    }

    public restart(): Promise<InitializeResult> {
        if (this._state === 'DISPOSED') {
            return Promise.reject(new AdaInvalidStateError('Cannot restart: AdaClient is DISPOSED'));
        }
        if (this.activeRestartPromise) {
            return this.activeRestartPromise;
        }

        this.activeRestartPromise = (async () => {
            try {
                if (this._state === 'STARTING' && this.activeStartPromise) {
                    try {
                        await this.activeStartPromise;
                    } catch {
                        // start failed, proceed to restart
                    }
                }
                if (this._state === 'STOPPING' && this.activeStopPromise) {
                    await this.activeStopPromise;
                }

                if (this.child && !this.childExited && this.child.exitCode === null && this.child.signalCode === null) {
                    await this.stop();
                } else {
                    await this.cleanupProcess();
                    this._state = 'STOPPED';
                }

                return await this.start();
            } finally {
                this.activeRestartPromise = undefined;
            }
        })();

        return this.activeRestartPromise;
    }

    public async dispose(): Promise<void> {
        if (this._state === 'DISPOSED') {
            return;
        }
        this._state = 'DISPOSED';

        this.drainPendingRequests(new AdaInvalidStateError('AdaClient has been DISPOSED'));
        this.notificationListeners.clear();
        this.errorListeners.clear();

        if (this.child && this.child.exitCode === null) {
            try {
                if (this.child.stdin && this.child.stdin.writable) {
                    this.child.stdin.end();
                }
                this.child.kill();
            } catch {
                // Ignore
            }
        }

        await this.cleanupProcess();
    }

    private async cleanupProcess(): Promise<void> {
        if (this.child) {
            this.child.removeAllListeners();
            this.child.stdout?.removeAllListeners();
            this.child.stderr?.removeAllListeners();
            this.child.stdin?.removeAllListeners();
            this.child = undefined;
        }
        this.childExited = false;
        this.lineDecoder.reset();
        this.initResult = undefined;
    }

    // High-level Protocol Methods matching ada.server.py exactly:

    public startSession(sessionId?: string, mode: 'ASK' | 'ARCHITECT' | 'CODE' = 'CODE'): Promise<StartSessionResult> {
        const params: Record<string, any> = { mode };
        if (sessionId) {
            params.session_id = sessionId;
        }
        return this.request<StartSessionResult>('start_session', params);
    }

    public setSessionMode(sessionId: string, mode: 'ASK' | 'ARCHITECT' | 'CODE'): Promise<{ session_id: string; active_mode: string }> {
        return this.request<{ session_id: string; active_mode: string }>('set_session_mode', {
            session_id: sessionId,
            mode,
        });
    }

    public sendMessage(sessionId: string, prompt: string): Promise<SendMessageResult> {
        return this.request<SendMessageResult>('send_message', {
            session_id: sessionId,
            prompt,
        });
    }

    public resolveApproval(requestId: string, approved: boolean, sessionId?: string): Promise<{ request_id: string; resolved: boolean }> {
        const params: Record<string, any> = {
            request_id: requestId,
            approved,
        };
        if (sessionId) {
            params.session_id = sessionId;
        }
        return this.request<{ request_id: string; resolved: boolean }>('resolve_approval', params);
    }

    public cancelExecution(sessionId: string): Promise<{ session_id: string; cancelled: boolean }> {
        return this.request<{ session_id: string; cancelled: boolean }>('cancel_execution', {
            session_id: sessionId,
        });
    }

    public closeSession(sessionId: string): Promise<{ session_id: string; closed: boolean }> {
        return this.request<{ session_id: string; closed: boolean }>('close_session', {
            session_id: sessionId,
        });
    }
}
