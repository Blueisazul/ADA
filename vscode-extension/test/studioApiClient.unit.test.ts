import * as assert from 'assert';
import {
    AdaStudioApiClient,
    StudioApiError,
    StudioStreamEvent,
    validateStudioBaseUrl,
} from '../src/studioApiClient';

describe('AdaStudioApiClient (Developer Studio 2.6 — AD-23.3)', () => {
    it('enforces local loopback-only baseUrl by default (fail-closed)', () => {
        assert.strictEqual(validateStudioBaseUrl('http://127.0.0.1:8765/'), 'http://127.0.0.1:8765');
        assert.strictEqual(validateStudioBaseUrl('http://localhost:8765'), 'http://localhost:8765');
        assert.throws(() => validateStudioBaseUrl('https://evil.example.com'), /non-loopback/);
        assert.throws(() => validateStudioBaseUrl('ftp://127.0.0.1:8765'), /Unsupported ADA Studio protocol/);
    });

    it('rejects empty authentication token fail-closed', () => {
        assert.throws(
            () => new AdaStudioApiClient({ baseUrl: 'http://127.0.0.1:8765', token: '   ' }),
            /non-empty authentication token/
        );
    });

    it('sends Bearer auth headers for session, job, cancel, and approval endpoints', async () => {
        const calls: Array<{ url: string; method: string; auth?: string; body?: string }> = [];
        const fakeFetch = (async (input: string | URL | Request, init?: RequestInit) => {
            const url = String(input);
            const headers = (init?.headers || {}) as Record<string, string>;
            calls.push({
                url,
                method: init?.method || 'GET',
                auth: headers.Authorization,
                body: typeof init?.body === 'string' ? init.body : undefined,
            });
            if (url.endsWith('/api/v1/sessions') && init?.method === 'POST') {
                return new Response(JSON.stringify({ session_id: 'sess_1', mode: 'CODE' }), { status: 200 });
            }
            if (url.includes('/messages')) {
                return new Response(JSON.stringify({ job_id: 'job_1', session_id: 'sess_1', status: 'QUEUED' }), { status: 200 });
            }
            if (url.includes('/cancel')) {
                return new Response(JSON.stringify({ job_id: 'job_1', session_id: 'sess_1', status: 'CANCELLED' }), { status: 200 });
            }
            if (url.includes('/approvals/req_9')) {
                return new Response(JSON.stringify({ request_id: 'req_9', approved: false }), { status: 200 });
            }
            return new Response(JSON.stringify({ status: 'ok' }), { status: 200 });
        }) as typeof fetch;

        const client = new AdaStudioApiClient({
            baseUrl: 'http://127.0.0.1:8765',
            token: 'secret-token-123',
            fetchImpl: fakeFetch,
        });

        const sess = await client.createSession('CODE', 'Test');
        assert.strictEqual(sess.session_id, 'sess_1');
        const job = await client.sendMessage('sess_1', 'run tests');
        assert.strictEqual(job.job_id, 'job_1');
        const cancelled = await client.cancelJob('job_1');
        assert.strictEqual(cancelled.status, 'CANCELLED');
        const appr = await client.resolveApproval('req_9', false, 'denied by user');
        assert.strictEqual(appr.approved, false);

        for (const c of calls) {
            assert.strictEqual(c.auth, 'Bearer secret-token-123');
        }
    });

    it('fails closed on 401 Unauthorized without retrying SSE', async () => {
        let attempts = 0;
        const fakeFetch = (async () => {
            attempts += 1;
            return new Response(JSON.stringify({ detail: 'Invalid token' }), { status: 401 });
        }) as typeof fetch;

        const client = new AdaStudioApiClient({
            baseUrl: 'http://127.0.0.1:8765',
            token: 'wrong-token',
            reconnectDelayMs: 10,
            maxReconnectAttempts: 3,
            fetchImpl: fakeFetch,
        });

        const err = await new Promise<Error>((resolve) => {
            client.subscribeEvents('sess_1', () => undefined, resolve);
        });
        assert.ok(err instanceof StudioApiError);
        assert.strictEqual((err as StudioApiError).statusCode, 401);
        assert.strictEqual(attempts, 1);
    });

    it('reconnects SSE stream using monotonic after_seq cursor without losing events', async () => {
        const seenUrls: string[] = [];
        let callCount = 0;
        const fakeFetch = (async (input: string | URL | Request) => {
            seenUrls.push(String(input));
            callCount += 1;
            const enc = new TextEncoder();
            if (callCount === 1) {
                const stream = new ReadableStream<Uint8Array>({
                    start(controller) {
                        controller.enqueue(enc.encode('id: 1\ndata: {"seq":1,"event_type":"job_started","payload":{"job_id":"j1"}}\n\n'));
                        controller.close(); // simulate disconnect
                    },
                });
                return new Response(stream, { status: 200 });
            }
            const stream = new ReadableStream<Uint8Array>({
                start(controller) {
                    controller.enqueue(enc.encode('id: 2\ndata: {"seq":2,"event_type":"goal_evaluated","payload":{"status":"FULFILLED"}}\n\n'));
                    controller.close();
                },
            });
            return new Response(stream, { status: 200 });
        }) as typeof fetch;

        const client = new AdaStudioApiClient({
            baseUrl: 'http://127.0.0.1:8765',
            token: 'tok',
            reconnectDelayMs: 15,
            maxReconnectAttempts: 2,
            fetchImpl: fakeFetch,
        });

        const received: StudioStreamEvent[] = [];
        const sub = client.subscribeEvents('sess_1', (evt) => {
            received.push(evt);
            if (received.length >= 2) {
                sub.close();
            }
        });

        await new Promise((r) => setTimeout(r, 120));
        sub.close();

        assert.strictEqual(received.length, 2);
        assert.strictEqual(received[0].seq, 1);
        assert.strictEqual(received[1].seq, 2);
        assert.strictEqual(sub.getLastSeq(), 2);
        assert.ok(seenUrls[0].includes('after_seq=0'));
        assert.ok(seenUrls[1].includes('after_seq=1'));
    });
});
