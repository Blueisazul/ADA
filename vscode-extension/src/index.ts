/**
 * ADA 0.4 — VS Code Extension Host Adapter Exports
 */

export * from './errors';
export * from './protocol';
export * from './lineDecoder';
export * from './pythonResolver';
export * from './client';
export * from './sessionController';
export * from './ui/conversationFormatter';
export * from './ui/statusBar';
export { AdaStudioApiClient, StudioApiError, validateStudioBaseUrl } from './studioApiClient';
export type { StudioClientOptions, StudioSession, StudioJob, StudioApproval, StudioStreamEvent, EventSubscription } from './studioApiClient';
export * from './ui/approvalDialog';
