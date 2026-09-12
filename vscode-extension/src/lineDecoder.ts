/**
 * ADA 0.4 — Bounded Line Decoder
 * Parses line-delimited input from raw Buffer chunks.
 * Enforces strict byte-level size limits matching ada/server.py BoundedLineReader.
 */

import { MAX_PAYLOAD_BYTES } from './protocol';

export interface DecodedLine {
    line?: string;
    oversized?: boolean;
    truncated?: boolean;
}

export class BoundedLineDecoder {
    private buffer: Buffer = Buffer.alloc(0);
    private discardingOversized = false;
    private readonly maxBytes: number;

    constructor(maxBytes: number = MAX_PAYLOAD_BYTES) {
        this.maxBytes = maxBytes;
    }

    /**
     * Pushes a binary Buffer chunk and extracts all fully delimited lines (\n or \r\n).
     * If an incoming line exceeds maxBytes without a newline, it flags oversized and discards
     * remaining bytes until the next newline.
     */
    public push(chunk: Buffer): DecodedLine[] {
        const results: DecodedLine[] = [];
        this.buffer = Buffer.concat([this.buffer, chunk]);

        while (true) {
            const newlineIndex = this.buffer.indexOf(0x0a); // '\n'
            if (newlineIndex === -1) {
                if (this.discardingOversized) {
                    this.buffer = Buffer.alloc(0);
                } else if (this.buffer.length > this.maxBytes) {
                    this.discardingOversized = true;
                    this.buffer = Buffer.alloc(0);
                    results.push({ oversized: true });
                }
                break;
            }

            // Newline found at newlineIndex
            if (this.discardingOversized) {
                // Sliced past the remainder of the oversized line
                this.buffer = this.buffer.subarray(newlineIndex + 1);
                this.discardingOversized = false;
                continue;
            }

            if (newlineIndex > this.maxBytes) {
                this.buffer = this.buffer.subarray(newlineIndex + 1);
                results.push({ oversized: true });
                continue;
            }

            let lineSlice = this.buffer.subarray(0, newlineIndex);
            this.buffer = this.buffer.subarray(newlineIndex + 1);

            // Strip trailing \r (0x0d) if CRLF was received
            if (lineSlice.length > 0 && lineSlice[lineSlice.length - 1] === 0x0d) {
                lineSlice = lineSlice.subarray(0, lineSlice.length - 1);
            }

            const lineStr = lineSlice.toString('utf8');
            results.push({ line: lineStr });
        }

        return results;
    }

    /**
     * Called on stream EOF to extract any remaining trailing buffer.
     */
    public end(): DecodedLine | null {
        if (this.buffer.length === 0) {
            return null;
        }

        if (this.discardingOversized || this.buffer.length > this.maxBytes) {
            this.buffer = Buffer.alloc(0);
            return { oversized: true };
        }

        let lineSlice = this.buffer;
        this.buffer = Buffer.alloc(0);
        if (lineSlice.length > 0 && lineSlice[lineSlice.length - 1] === 0x0d) {
            lineSlice = lineSlice.subarray(0, lineSlice.length - 1);
        }

        return { line: lineSlice.toString('utf8'), truncated: true };
    }

    /**
     * Resets internal buffer and state.
     */
    public reset(): void {
        this.buffer = Buffer.alloc(0);
        this.discardingOversized = false;
    }
}
