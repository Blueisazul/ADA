import './mockSetup';
import * as assert from 'assert';
import * as path from 'path';
import { EventEmitter } from 'events';
import { PassThrough } from 'stream';
import { BoundedLineDecoder } from '../src/lineDecoder';
import { AdaClient } from '../src/client';
import {
    AdaRpcError,
    AdaTransportError,
    AdaProcessError,
    AdaTimeoutError,
    AdaInvalidStateError,
} from '../src/errors';
import { MAX_PAYLOAD_BYTES } from '../src/protocol';

describe('AdaClient Unit Tests & Transport Framing', () => {
    describe('BoundedLineDecoder Framing', () => {
        it('should assemble partial chunks correctly', () => {
            const decoder = new BoundedLineDecoder();
            const res1 = decoder.push(Buffer.from('{"json'));
            assert.strictEqual(res1.length, 0);

            const res2 = decoder.push(Buffer.from('rpc":"2.0"}\n'));
            assert.strictEqual(res2.length, 1);
            assert.strictEqual(res2[0].line, '{"jsonrpc":"2.0"}');
        });

        it('should extract multiple lines in a single chunk', () => {
            const decoder = new BoundedLineDecoder();
            const chunk = Buffer.from('{"id":1}\n{"id":2}\n{"id":3}\n');
            const res = decoder.push(chunk);

            assert.strictEqual(res.length, 3);
            assert.strictEqual(res[0].line, '{"id":1}');
            assert.strictEqual(res[1].line, '{"id":2}');
            assert.strictEqual(res[2].line, '{"id":3}');
        });

        it('should handle both LF and CRLF seamlessly', () => {
            const decoder = new BoundedLineDecoder();
            const chunk = Buffer.from('{"msg":"unix"}\n{"msg":"windows"}\r\n');
            const res = decoder.push(chunk);

            assert.strictEqual(res.length, 2);
            assert.strictEqual(res[0].line, '{"msg":"unix"}');
            assert.strictEqual(res[1].line, '{"msg":"windows"}');
        });

        it('should discard lines exceeding maxBytes limit safely', () => {
            const smallLimit = 100; // 100 bytes limit
            const decoder = new BoundedLineDecoder(smallLimit);

            // Push 150 bytes without newline
            const largeChunk = Buffer.alloc(150, 0x61); // 150 'a's
            const res1 = decoder.push(largeChunk);
            assert.strictEqual(res1.length, 1);
            assert.strictEqual(res1[0].oversized, true);

            // Push remainder of oversized line plus newline, followed by a valid line
            const nextChunk = Buffer.from('remainder\n{"valid":true}\n');
            const res2 = decoder.push(nextChunk);

            // Should have skipped the remainder of oversized line and parsed the valid line
            assert.strictEqual(res2.length, 1);
            assert.strictEqual(res2[0].line, '{"valid":true}');
        });

        it('should handle partial EOF without trailing newline', () => {
            const decoder = new BoundedLineDecoder();
            decoder.push(Buffer.from('{"incomplete":true'));
            const eof = decoder.end();

            assert.ok(eof);
            assert.strictEqual(eof.truncated, true);
            assert.strictEqual(eof.line, '{"incomplete":true');
        });

        it('should return null on clean EOF', () => {
            const decoder = new BoundedLineDecoder();
            decoder.push(Buffer.from('{"complete":true}\n'));
            const eof = decoder.end();
            assert.strictEqual(eof, null);
        });
    });

    describe('AdaClient Protocol & Concurrency (Mocked Transport)', () => {
        let mockProc: any;
        let stdinPassThrough: PassThrough;
        let stdoutPassThrough: PassThrough;
        let stderrPassThrough: PassThrough;
        let client: AdaClient;

        beforeEach(() => {
            stdinPassThrough = new PassThrough();
            stdoutPassThrough = new PassThrough();
            stderrPassThrough = new PassThrough();

            mockProc = new EventEmitter();
            mockProc.stdin = stdinPassThrough;
            mockProc.stdout = stdoutPassThrough;
            mockProc.stderr = stderrPassThrough;
            mockProc.exitCode = null;
            mockProc.signalCode = null;
            mockProc.kill = () => {
                mockProc.exitCode = 0;
                mockProc.emit('exit', 0, null);
                mockProc.emit('close');
            };

            client = new AdaClient({
                workspaceRoot: process.cwd(),
                requestTimeoutMs: 1000,
            });

            // Inject mocked child process and simulate RUNNING state
            (client as any).child = mockProc;
            (client as any)._state = 'RUNNING';
            (client as any).setupChildHandlers(mockProc);
        });

        afterEach(async () => {
            if (client.state !== 'DISPOSED') {
                await client.dispose();
            }
        });

        it('should send request and correlate response by id', async () => {
            const reqPromise = client.request('test_method', { foo: 'bar' });

            // Read what was written to stdin
            const written = await new Promise<string>((resolve) => {
                stdinPassThrough.once('data', (chunk) => resolve(chunk.toString('utf8')));
            });

            const parsedReq = JSON.parse(written);
            assert.strictEqual(parsedReq.jsonrpc, '2.0');
            assert.strictEqual(parsedReq.method, 'test_method');
            assert.strictEqual(parsedReq.params.foo, 'bar');
            assert.strictEqual(parsedReq.id, 1);

            // Respond on stdout
            stdoutPassThrough.write(JSON.stringify({ jsonrpc: '2.0', id: 1, result: { success: true } }) + '\n');

            const res = await reqPromise;
            assert.deepStrictEqual(res, { success: true });
        });

        it('should generate monotonically increasing request IDs', async () => {
            const p1 = client.request('m1');
            const p2 = client.request('m2');

            const chunks: string[] = [];
            await new Promise<void>((resolve) => {
                stdinPassThrough.on('data', (chunk) => {
                    chunks.push(chunk.toString('utf8'));
                    if (chunks.length >= 2) resolve();
                });
            });

            const req1 = JSON.parse(chunks[0].trim().split('\n')[0]);
            const req2 = JSON.parse(chunks[1].trim().split('\n')[0] || chunks[0].trim().split('\n')[1]);

            assert.strictEqual(req1.id, 1);
            assert.strictEqual(req2.id, 2);

            // Settle both
            stdoutPassThrough.write(JSON.stringify({ jsonrpc: '2.0', id: 1, result: 'r1' }) + '\n');
            stdoutPassThrough.write(JSON.stringify({ jsonrpc: '2.0', id: 2, result: 'r2' }) + '\n');

            assert.strictEqual(await p1, 'r1');
            assert.strictEqual(await p2, 'r2');
        });

        it('should support out-of-order responses for concurrent requests', async () => {
            const p1 = client.request('send_message', { prompt: 'slow' });
            const p2 = client.request('resolve_approval', { approved: true });

            // Respond to id=2 FIRST
            stdoutPassThrough.write(JSON.stringify({ jsonrpc: '2.0', id: 2, result: { resolved: true } }) + '\n');

            const res2 = await p2;
            assert.deepStrictEqual(res2, { resolved: true });

            // Now respond to id=1
            stdoutPassThrough.write(JSON.stringify({ jsonrpc: '2.0', id: 1, result: { status: 'completed' } }) + '\n');

            const res1 = await p1;
            assert.deepStrictEqual(res1, { status: 'completed' });
        });

        it('should propagate JSON-RPC error responses as AdaRpcError', async () => {
            const p = client.request('fail_method');

            stdoutPassThrough.write(
                JSON.stringify({
                    jsonrpc: '2.0',
                    id: 1,
                    error: { code: -32602, message: 'Invalid params', data: { detail: 'missing arg' } },
                }) + '\n'
            );

            await assert.rejects(
                async () => await p,
                (err: any) => {
                    assert.ok(err instanceof AdaRpcError);
                    assert.strictEqual(err.code, -32602);
                    assert.ok(err.message.includes('Invalid params'));
                    assert.deepStrictEqual(err.data, { detail: 'missing arg' });
                    return true;
                }
            );
        });

        it('should dispatch notifications transparently via onNotification without interpreting event_type', async () => {
            const received: any[] = [];
            const sub = client.onNotification((n) => {
                received.push(n);
            });

            // Emit a notification from Python
            stdoutPassThrough.write(
                JSON.stringify({
                    jsonrpc: '2.0',
                    method: 'event',
                    params: {
                        session_id: 'sess_1',
                        event_type: 'state_change',
                        payload: { change_type: 'approval_requested', request_id: 'appr_99' },
                        timestamp: '2026-09-12T15:00:00Z',
                    },
                }) + '\n'
            );

            // Wait for tick
            await new Promise((r) => setTimeout(r, 20));

            assert.strictEqual(received.length, 1);
            assert.strictEqual(received[0].method, 'event');
            assert.strictEqual(received[0].params.event_type, 'state_change');
            assert.strictEqual(received[0].params.payload.request_id, 'appr_99');

            sub.dispose();

            // Emit another; should not be received after dispose
            stdoutPassThrough.write(
                JSON.stringify({
                    jsonrpc: '2.0',
                    method: 'event',
                    params: { session_id: 'sess_1', event_type: 'step_complete', payload: {}, timestamp: '2026' },
                }) + '\n'
            );

            await new Promise((r) => setTimeout(r, 20));
            assert.strictEqual(received.length, 1);
        });

        it('should gracefully ignore malformed JSON or unknown response IDs without crashing', async () => {
            // Invalidate JSON
            stdoutPassThrough.write('{ this is broken json }\n');

            // Unknown ID
            stdoutPassThrough.write(JSON.stringify({ jsonrpc: '2.0', id: 9999, result: 'orphan' }) + '\n');

            // Legitimate request should still succeed immediately after
            const p = client.request('alive');
            stdoutPassThrough.write(JSON.stringify({ jsonrpc: '2.0', id: 1, result: 'yes' }) + '\n');

            const res = await p;
            assert.strictEqual(res, 'yes');
        });

        it('should reject outgoing payloads exceeding 10 MB limit', async () => {
            const hugeString = 'x'.repeat(MAX_PAYLOAD_BYTES + 100);

            await assert.rejects(
                async () => await client.request('huge', { data: hugeString }),
                (err: any) => {
                    assert.ok(err instanceof AdaTransportError);
                    assert.ok(err.message.includes('Outgoing payload exceeds maximum limit'));
                    return true;
                }
            );
        });

        it('should reject pending requests when child process exits unexpectedly', async () => {
            const p1 = client.request('slow_1');
            const p2 = client.request('slow_2');

            // Trigger unexpected child process exit
            mockProc.emit('exit', 1, 'SIGKILL');

            await assert.rejects(
                async () => await p1,
                (err: any) => {
                    assert.ok(err instanceof AdaProcessError);
                    assert.strictEqual(err.exitCode, 1);
                    return true;
                }
            );

            await assert.rejects(
                async () => await p2,
                (err: any) => {
                    assert.ok(err instanceof AdaProcessError);
                    return true;
                }
            );

            assert.strictEqual(client.state, 'FAILED');
        });

        it('should timeout request when response is not received within specified timeout', async () => {
            const p = client.request('timeout_method', {}, 50);

            await assert.rejects(
                async () => await p,
                (err: any) => {
                    assert.ok(err instanceof AdaTimeoutError);
                    assert.strictEqual(err.timeoutMs, 50);
                    return true;
                }
            );
        });

        it('should emit AdaTransportError via onError when receiving malformed JSON on stdout', async () => {
            const errors: any[] = [];
            client.onError((err) => {
                errors.push(err);
            });

            // Invalidate JSON line on stdout
            stdoutPassThrough.write('{ corrupted: true\n');
            await new Promise((r) => setTimeout(r, 20));

            assert.strictEqual(errors.length, 1);
            assert.ok(errors[0] instanceof AdaTransportError);
            assert.ok(errors[0].message.includes('JSON parse error'));

            // Client should still process subsequent valid message
            const p = client.request('subsequent');
            stdoutPassThrough.write(JSON.stringify({ jsonrpc: '2.0', id: 1, result: 'ok' }) + '\n');
            const res = await p;
            assert.strictEqual(res, 'ok');
        });

        it('should reject response missing both result and error as invalid JSON-RPC 2.0', async () => {
            const p = client.request('missing_both');

            // Send message that has id, but lacks both result and error
            stdoutPassThrough.write(JSON.stringify({ jsonrpc: '2.0', id: 1 }) + '\n');

            await assert.rejects(
                async () => await p,
                (err: any) => {
                    assert.ok(err instanceof AdaRpcError);
                    assert.strictEqual(err.code, -32600);
                    assert.ok(err.message.includes('missing both "result" and "error"'));
                    return true;
                }
            );
        });

        it('should return the same promise for concurrent start() calls', async () => {
            // Reset to STOPPED state
            (client as any)._state = 'STOPPED';
            (client as any).child = undefined;

            let spawnAttempts = 0;
            (client as any).spawnProcess = async () => {
                spawnAttempts++;
                await new Promise((r) => setTimeout(r, 50));
            };
            (client as any).request = async () => ({ protocol_version: '2.0' });

            const p1 = client.start();
            const p2 = client.start();

            assert.strictEqual(p1, p2, 'Concurrent start() calls must return the same promise');
            const [r1, r2] = await Promise.all([p1, p2]);
            assert.deepStrictEqual(r1, r2);
            assert.strictEqual(spawnAttempts, 1, 'Only one process spawn must be attempted');
        });

        it('should wait for in-flight start() to settle when stop() is called during STARTING', async () => {
            (client as any)._state = 'STOPPED';
            (client as any).child = undefined;

            (client as any).spawnProcess = async () => {
                await new Promise((r) => setTimeout(r, 60));
                (client as any).child = mockProc;
            };
            (client as any).request = async () => ({ protocol_version: '2.0' });

            const startPromise = client.start();
            assert.strictEqual(client.state, 'STARTING');

            // Invoke stop while still in STARTING
            const stopPromise = client.stop();

            await Promise.all([startPromise, stopPromise]);
            assert.strictEqual(client.state, 'STOPPED');
        });

        it('should reject requests when client is DISPOSED or STOPPED', async () => {
            await client.dispose();
            assert.strictEqual(client.state, 'DISPOSED');

            await assert.rejects(
                async () => await client.request('any'),
                (err: any) => {
                    assert.ok(err instanceof AdaInvalidStateError);
                    return true;
                }
            );

            // Double dispose should be safe no-op
            await client.dispose();
            assert.strictEqual(client.state, 'DISPOSED');
        });
    });

    describe('AdaClient Environment Construction & Spawn Options', () => {
        // eslint-disable-next-line @typescript-eslint/no-require-imports
        const cp = require('child_process');
        const originalSpawn = cp.spawn;
        let spawnedCalls: { command: string; args: string[]; options: any }[] = [];

        beforeEach(() => {
            spawnedCalls = [];
            cp.spawn = (command: string, args: string[], options: any) => {
                spawnedCalls.push({ command, args, options });
                const proc = new EventEmitter() as any;
                proc.stdout = new PassThrough();
                proc.stderr = new PassThrough();
                proc.stdin = new PassThrough();
                proc.exitCode = null;
                proc.signalCode = null;
                proc.kill = () => {};
                return proc;
            };
        });

        afterEach(() => {
            cp.spawn = originalSpawn;
        });

        it('1. should prepend serverRoot to existing PYTHONPATH using path.delimiter', async () => {
            const originalPythonPath = process.env.PYTHONPATH;
            process.env.PYTHONPATH = 'C:\\existing\\path1;C:\\existing\\path2';

            try {
                const clientWithServerRoot = new AdaClient({
                    workspaceRoot: 'C:\\workspace',
                    serverRoot: 'C:\\ada_repo',
                });

                await (clientWithServerRoot as any).trySpawnCandidate({ executable: 'python', prefixArgs: [] });

                assert.strictEqual(spawnedCalls.length, 1);
                const opts = spawnedCalls[0].options;
                assert.strictEqual(opts.cwd, 'C:\\workspace');
                assert.strictEqual(opts.shell, false);
                assert.strictEqual(
                    opts.env.PYTHONPATH,
                    `C:\\ada_repo${path.delimiter}C:\\existing\\path1;C:\\existing\\path2`
                );
                // process.env must NOT be mutated
                assert.strictEqual(process.env.PYTHONPATH, 'C:\\existing\\path1;C:\\existing\\path2');
            } finally {
                if (originalPythonPath === undefined) {
                    delete process.env.PYTHONPATH;
                } else {
                    process.env.PYTHONPATH = originalPythonPath;
                }
            }
        });

        it('2. should set PYTHONPATH to serverRoot when no existing PYTHONPATH is present', async () => {
            const originalPythonPath = process.env.PYTHONPATH;
            const originalLower = (process.env as any).pythonpath;
            delete process.env.PYTHONPATH;
            delete (process.env as any).pythonpath;

            try {
                const clientWithServerRoot = new AdaClient({
                    workspaceRoot: 'C:\\workspace',
                    serverRoot: 'C:\\ada_repo',
                });

                await (clientWithServerRoot as any).trySpawnCandidate({ executable: 'python', prefixArgs: [] });

                assert.strictEqual(spawnedCalls.length, 1);
                const opts = spawnedCalls[0].options;
                assert.strictEqual(opts.cwd, 'C:\\workspace');
                assert.strictEqual(opts.shell, false);
                assert.strictEqual(opts.env.PYTHONPATH, 'C:\\ada_repo');
                // process.env must NOT have PYTHONPATH added
                assert.strictEqual(process.env.PYTHONPATH, undefined);
            } finally {
                if (originalPythonPath !== undefined) {
                    process.env.PYTHONPATH = originalPythonPath;
                }
                if (originalLower !== undefined) {
                    (process.env as any).pythonpath = originalLower;
                }
            }
        });

        it('3. should not inject or modify PYTHONPATH when serverRoot is undefined', async () => {
            const originalPythonPath = process.env.PYTHONPATH;
            delete process.env.PYTHONPATH;
            delete (process.env as any).pythonpath;

            try {
                const clientNoServerRoot = new AdaClient({
                    workspaceRoot: 'C:\\workspace',
                });

                await (clientNoServerRoot as any).trySpawnCandidate({ executable: 'python', prefixArgs: [] });

                assert.strictEqual(spawnedCalls.length, 1);
                const opts = spawnedCalls[0].options;
                assert.strictEqual(opts.cwd, 'C:\\workspace');
                assert.strictEqual(opts.shell, false);
                assert.strictEqual(opts.env.PYTHONPATH, undefined);
                assert.strictEqual(process.env.PYTHONPATH, undefined);
            } finally {
                if (originalPythonPath !== undefined) {
                    process.env.PYTHONPATH = originalPythonPath;
                }
            }
        });

        it('4. should handle lowercase pythonpath in process.env without creating duplicate keys', async () => {
            const originalPythonPath = process.env.PYTHONPATH;
            const originalLower = (process.env as any).pythonpath;
            delete process.env.PYTHONPATH;
            (process.env as any).pythonpath = 'C:\\lower\\path';

            try {
                const clientWithServerRoot = new AdaClient({
                    workspaceRoot: 'C:\\workspace',
                    serverRoot: 'C:\\ada_repo',
                });

                await (clientWithServerRoot as any).trySpawnCandidate({ executable: 'python', prefixArgs: [] });

                assert.strictEqual(spawnedCalls.length, 1);
                const opts = spawnedCalls[0].options;
                assert.strictEqual(
                    opts.env.PYTHONPATH,
                    `C:\\ada_repo${path.delimiter}C:\\lower\\path`
                );
                assert.strictEqual((opts.env as any).pythonpath, undefined);
            } finally {
                if (originalPythonPath !== undefined) {
                    process.env.PYTHONPATH = originalPythonPath;
                }
                if (originalLower !== undefined) {
                    (process.env as any).pythonpath = originalLower;
                } else {
                    delete (process.env as any).pythonpath;
                }
            }
        });
    });
});
