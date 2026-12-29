/**
 * ADA Developer Studio 2.6 — Governed HTTP & SSE Client for VS Code (AD-23.3 / Block 5.5).
 *
 * Pure client adapter consuming ADA Core's existing local HTTP/SSE API (`ada/api/app.py`):
 * - Loopback-only enforcement (`127.0.0.1` / `localhost` / `[::1]`) by default.
 * - Bearer token authentication (`Authorization: Bearer <token>`), never logged.
 * - Session management, governed job submission & cancellation, approval/rejection resolution,
 *   and SSE streaming with monotonic sequence cursor recovery (`after_seq` / `Last-Event-ID`).
 * - Zero parallel orchestrator, zero direct privileged command execution, zero telemetry.
 */

export interface StudioClientOptions {
    baseUrl?: string;
    token: string;
    allowNonLoopback?: boolean;
    reconnectDelayMs?: number;
    maxReconnectAttempts?: number;
    fetchImpl?: typeof fetch;
}

export interface StudioSession {
    session_id: string;
    mode: string;
    title?: string;
    [key: string]: unknown;
}

export interface StudioJob {
    job_id: string;
    session_id: string;
    status: string;
    error?: string | null;
    result?: unknown;
    [key: string]: unknown;
}

export interface StudioApproval {
    request_id: string;
    session_id?: string;
    tool_name?: string;
    arguments?: Record<string, unknown>;
    status?: string;
    [key: string]: unknown;
}

export interface StudioStreamEvent {
    seq: number;
    event_type: string;
    session_id?: string;
    payload: Record<string, unknown>;
}

export interface EventSubscription {
    close(): void;
    getLastSeq(): number;
}

export class StudioApiError extends Error {
    public readonly statusCode: number;
    constructor(message: string, statusCode: number) {
        super(message);
        this.name = 'StudioApiError';
        this.statusCode = statusCode;
    }
}

const LOOPBACK_HOSTS = new Set(['127.0.0.1', 'localhost', '::1', '[::1]']);

export function validateStudioBaseUrl(rawUrl: string, allowNonLoopback = false): string {
    let parsed: URL;
    try {
        parsed = new URL(rawUrl);
    } catch {
        throw new Error(`Invalid ADA Studio baseUrl: ${rawUrl}`);
    }
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
        throw new Error(`Unsupported ADA Studio protocol: ${parsed.protocol}`);
    }
    if (!allowNonLoopback && !LOOPBACK_HOSTS.has(parsed.hostname.toLowerCase())) {
        throw new Error(
            `Refusing non-loopback ADA Studio host '${parsed.hostname}' (fail-closed local-first policy).`
        );
    }
    return parsed.toString().replace(/\/+$/, '');
}

export class AdaStudioApiClient {
    private readonly baseUrl: string;
    private readonly token: string;
    private readonly reconnectDelayMs: number;
    private readonly maxReconnectAttempts: number;
    private readonly fetchFn: typeof fetch;

    constructor(options: StudioClientOptions) {
        const token = (options.token || '').trim();
        if (!token) {
            throw new Error('AdaStudioApiClient requires a non-empty authentication token.');
        }
        this.baseUrl = validateStudioBaseUrl(
            options.baseUrl || 'http://127.0.0.1:8765',
            Boolean(options.allowNonLoopback)
        );
        this.token = token;
        this.reconnectDelayMs = options.reconnectDelayMs ?? 500;
        this.maxReconnectAttempts = options.maxReconnectAttempts ?? 5;
        this.fetchFn = options.fetchImpl ?? fetch;
    }

    private authHeaders(extra?: Record<string, string>): Record<string, string> {
        return {
            Authorization: `Bearer ${this.token}`,
            Accept: 'application/json',
            ...(extra || {}),
        };
    }

    private async requestJson<T>(
        method: string,
        path: string,
        body?: Record<string, unknown>
    ): Promise<T> {
        const headers = this.authHeaders(
            body !== undefined ? { 'Content-Type': 'application/json' } : undefined
        );
        const resp = await this.fetchFn(`${this.baseUrl}${path}`, {
            method,
            headers,
            body: body !== undefined ? JSON.stringify(body) : undefined,
        });
        if (!resp.ok) {
            let detail = resp.statusText;
            try {
                const errBody = (await resp.json()) as { detail?: string };
                if (errBody && typeof errBody.detail === 'string') {
                    detail = errBody.detail;
                }
            } catch {
                // keep statusText
            }
            throw new StudioApiError(`ADA Studio API ${method} ${path} failed (${resp.status}): ${detail}`, resp.status);
        }
        return (await resp.json()) as T;
    }

    async checkHealth(): Promise<Record<string, unknown>> {
        const resp = await this.fetchFn(`${this.baseUrl}/health`, {
            method: 'GET',
            headers: { Accept: 'application/json' },
        });
        if (!resp.ok) {
            throw new StudioApiError(`Health check failed (${resp.status})`, resp.status);
        }
        return (await resp.json()) as Record<string, unknown>;
    }

    async createSession(mode: 'ASK' | 'ARCHITECT' | 'CODE' = 'ASK', title = 'VS Code Session'): Promise<StudioSession> {
        return this.requestJson<StudioSession>('POST', '/api/v1/sessions', { mode, title });
    }

    async listSessions(): Promise<StudioSession[]> {
        const res = await this.requestJson<{ sessions?: StudioSession[] } | StudioSession[]>('GET', '/api/v1/sessions');
        return Array.isArray(res) ? res : (res.sessions || []);
    }

    async getSession(sessionId: string): Promise<StudioSession> {
        return this.requestJson<StudioSession>('GET', `/api/v1/sessions/${encodeURIComponent(sessionId)}`);
    }

    async sendMessage(
        sessionId: string,
        content: string,
        mode?: 'ASK' | 'ARCHITECT' | 'CODE'
    ): Promise<StudioJob> {
        const payload: Record<string, unknown> = { content };
        if (mode) {
            payload.mode = mode;
        }
        return this.requestJson<StudioJob>(
            'POST',
            `/api/v1/sessions/${encodeURIComponent(sessionId)}/messages`,
            payload
        );
    }

    async listJobs(): Promise<StudioJob[]> {
        const res = await this.requestJson<{ jobs?: StudioJob[] } | StudioJob[]>('GET', '/api/v1/jobs');
        return Array.isArray(res) ? res : (res.jobs || []);
    }

    async getJob(jobId: string): Promise<StudioJob> {
        return this.requestJson<StudioJob>('GET', `/api/v1/jobs/${encodeURIComponent(jobId)}`);
    }

    async cancelJob(jobId: string): Promise<StudioJob> {
        return this.requestJson<StudioJob>('POST', `/api/v1/jobs/${encodeURIComponent(jobId)}/cancel`, {});
    }

    async listApprovals(sessionId: string): Promise<StudioApproval[]> {
        const res = await this.requestJson<{ approvals?: StudioApproval[] } | StudioApproval[]>(
            'GET',
            `/api/v1/sessions/${encodeURIComponent(sessionId)}/approvals`
        );
        return Array.isArray(res) ? res : (res.approvals || []);
    }

    async resolveApproval(requestId: string, approved: boolean, note = ''): Promise<Record<string, unknown>> {
        return this.requestJson<Record<string, unknown>>(
            'POST',
            `/api/v1/approvals/${encodeURIComponent(requestId)}`,
            { approved, note }
        );
    }

    /**
     * Subscribes to ADA Core's SSE event stream with monotonic cursor tracking (`after_seq`)
     * and bounded automatic reconnection so disconnects do not silently lose state.
     */
    subscribeEvents(
        sessionId: string,
        onEvent: (evt: StudioStreamEvent) => void,
        onError?: (err: Error) => void,
        initialAfterSeq = 0
    ): EventSubscription {
        let closed = false;
        let lastSeq = initialAfterSeq;
        let activeAbort: AbortController | undefined;

        const parseSseBlock = (block: string): void => {
            const lines = block.split(/\r?\n/);
            let dataLines: string[] = [];
            let eventId: number | undefined;
            for (const line of lines) {
                if (line.startsWith('id:')) {
                    const parsedId = Number(line.slice(3).trim());
                    if (!Number.isNaN(parsedId)) {
                        eventId = parsedId;
                    }
                } else if (line.startsWith('data:')) {
                    dataLines.push(line.slice(5).trim());
                }
            }
            if (dataLines.length === 0) {
                return;
            }
            try {
                const parsed = JSON.parse(dataLines.join('\n')) as Record<string, unknown>;
                const seq = typeof parsed.seq === 'number' ? parsed.seq : (eventId ?? lastSeq + 1);
                if (seq > lastSeq) {
                    lastSeq = seq;
                }
                onEvent({
                    seq,
                    event_type: String(parsed.event_type || parsed.type || 'event'),
                    session_id: typeof parsed.session_id === 'string' ? parsed.session_id : sessionId,
                    payload: (parsed.payload && typeof parsed.payload === 'object'
                        ? (parsed.payload as Record<string, unknown>)
                        : parsed),
                });
            } catch {
                // Ignore non-JSON keepalive comments/heartbeats
            }
        };

        const runLoop = async (): Promise<void> => {
            let attempts = 0;
            while (!closed && attempts <= this.maxReconnectAttempts) {
                activeAbort = new AbortController();
                try {
                    const url = `${this.baseUrl}/api/v1/sessions/${encodeURIComponent(sessionId)}/events?after_seq=${lastSeq}`;
                    const resp = await this.fetchFn(url, {
                        method: 'GET',
                        headers: {
                            Authorization: `Bearer ${this.token}`,
                            Accept: 'text/event-stream',
                            'Last-Event-ID': String(lastSeq),
                        },
                        signal: activeAbort.signal,
                    });
                    if (!resp.ok) {
                        throw new StudioApiError(`SSE stream rejected (${resp.status})`, resp.status);
                    }
                    if (!resp.body) {
                        throw new Error('SSE response has no readable body.');
                    }
                    attempts = 0;
                    const reader = resp.body.getReader();
                    const decoder = new TextDecoder();
                    let buffer = '';
                    while (!closed) {
                        const { done, value } = await reader.read();
                        if (done) {
                            break;
                        }
                        buffer += decoder.decode(value, { stream: true });
                        const parts = buffer.split(/\r?\n\r?\n/);
                        buffer = parts.pop() || '';
                        for (const part of parts) {
                            if (part.trim()) {
                                parseSseBlock(part);
                            }
                        }
                    }
                } catch (err) {
                    if (closed) {
                        return;
                    }
                    const error = err instanceof Error ? err : new Error(String(err));
                    // Auth failures (401/403) must fail-closed without retrying
                    if (error instanceof StudioApiError && (error.statusCode === 401 || error.statusCode === 403)) {
                        if (onError) onError(error);
                        return;
                    }
                    attempts += 1;
                    if (attempts > this.maxReconnectAttempts) {
                        if (onError) onError(error);
                        return;
                    }
                    await new Promise((r) => setTimeout(r, this.reconnectDelayMs));
                }
            }
        };

        void runLoop();

        return {
            close(): void {
                closed = true;
                if (activeAbort) {
                    activeAbort.abort();
                }
            },
            getLastSeq(): number {
                return lastSeq;
            },
        };
    }
}
