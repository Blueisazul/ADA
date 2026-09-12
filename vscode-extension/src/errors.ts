/**
 * ADA 0.4 — VS Code Client Error Hierarchy
 * Standardized typed errors for protocol, transport, process, and lifecycle boundaries.
 */

export class AdaError extends Error {
    constructor(message: string) {
        super(message);
        this.name = 'AdaError';
    }
}

/** Error returned by the JSON-RPC server (standard -32xxx codes or application errors) */
export class AdaRpcError extends AdaError {
    constructor(
        public readonly code: number,
        message: string,
        public readonly data?: any
    ) {
        super(`RPC Error [${code}]: ${message}`);
        this.name = 'AdaRpcError';
    }
}

/** Error in transport I/O (EPIPE, corrupted JSON, 10 MB payload violation) */
export class AdaTransportError extends AdaError {
    constructor(message: string, public readonly cause?: Error) {
        super(message);
        this.name = 'AdaTransportError';
    }
}

/** Error caused by process termination, spawn failure, or unexpected exit */
export class AdaProcessError extends AdaError {
    constructor(
        message: string,
        public readonly exitCode?: number | null,
        public readonly stderrSummary?: string
    ) {
        super(message);
        this.name = 'AdaProcessError';
    }
}

/** Error triggered when a request or handshake times out */
export class AdaTimeoutError extends AdaError {
    constructor(message: string, public readonly timeoutMs: number) {
        super(message);
        this.name = 'AdaTimeoutError';
    }
}

/** Error triggered when an operation is invalid for current state or client is disposed */
export class AdaInvalidStateError extends AdaError {
    constructor(message: string) {
        super(message);
        this.name = 'AdaInvalidStateError';
    }
}
