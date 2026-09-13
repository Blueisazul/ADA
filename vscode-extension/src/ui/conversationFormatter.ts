/**
 * ADA 0.4 — Conversation Formatter
 * Pure presentational formatter for transforming EventStream events into readable text.
 * Contains no business logic, no policy checks, and no state.
 */

import { AdaNotification } from '../protocol';

export function truncateText(text: string, maxLength: number = 300): string {
    if (!text || typeof text !== 'string') {
        return '';
    }
    if (text.length <= maxLength) {
        return text;
    }
    const truncatedCount = text.length - maxLength;
    return `${text.substring(0, maxLength)}... [${truncatedCount} chars truncated]`;
}

export function formatArguments(args: Record<string, any> | undefined): string {
    if (!args || Object.keys(args).length === 0) {
        return '';
    }
    try {
        const entries = Object.entries(args).map(([k, v]) => {
            const valStr = typeof v === 'string' ? `"${v}"` : JSON.stringify(v);
            return `${k}=${valStr}`;
        });
        const fullStr = entries.join(', ');
        return fullStr.length > 120 ? `${fullStr.substring(0, 120)}...` : fullStr;
    } catch {
        return '[args]';
    }
}

export class ConversationFormatter {
    /**
     * Formats an incoming AdaNotification into a human-readable string.
     * Returns null if the event is intentionally ignored in the conversation view.
     */
    static formatEvent(notification: AdaNotification): string | null {
        const eventType = notification.params?.event_type;
        const payload = notification.params?.payload || {};

        switch (eventType) {
            case 'message_received': {
                const prompt = payload.prompt || '';
                return `\n================================================================================\n[USER]\n> ${prompt}\n================================================================================`;
            }

            case 'step_start': {
                const idx = typeof payload.step_index === 'number' ? payload.step_index + 1 : 1;
                const desc = payload.description || '';
                return `  ⚡ [Step ${idx}] ${desc}`;
            }

            case 'step_complete': {
                const idx = typeof payload.step_index === 'number' ? payload.step_index + 1 : 1;
                return `  ✓ [Step ${idx} Complete]`;
            }

            case 'tool_call': {
                const toolName = payload.tool_name || payload.message || payload.name || 'unknown_tool';
                const argsStr = formatArguments(payload.arguments);
                return `  🔧 [Tool] ${toolName}(${argsStr})`;
            }

            case 'tool_result': {
                const resultVal = payload.result !== undefined ? payload.result : (payload.output !== undefined ? payload.output : '');
                const rawOutput = typeof resultVal === 'string' ? resultVal : JSON.stringify(resultVal);
                const cleanOutput = truncateText(rawOutput.trim(), 300);
                return `  ✓ [Result] ${cleanOutput}`;
            }

            case 'tool_error': {
                const err = payload.error || payload.message || 'Tool execution failed';
                return `  ❌ [Tool Error] ${err}`;
            }

            case 'checkpoint_created': {
                const hash = payload.commit_hash ? String(payload.commit_hash).substring(0, 7) : 'created';
                return `  💾 [Checkpoint] ${hash}`;
            }

            case 'rollback_started':
                return '  🔄 [Rollback Started] Reverting workspace changes...';

            case 'rollback_completed':
                return '  ✓ [Rollback Complete] Workspace restored successfully.';

            case 'rollback_blocked': {
                const reason = payload.reason || 'Uncommitted changes conflict';
                return `  ⚠ [Rollback Blocked] ${reason}`;
            }

            case 'state_change': {
                const changeType = payload.change_type;
                if (changeType === 'approval_requested') {
                    const tool = payload.tool_name || 'tool';
                    const reason = payload.reason || 'Requires host approval';
                    return `  🛡 [Approval Required] '${tool}': ${reason}`;
                }
                if (changeType === 'mode_changed') {
                    const oldMode = payload.old_mode || '?';
                    const newMode = payload.new_mode || '?';
                    return `  ⚙ [Mode Changed] ${oldMode} -> ${newMode}`;
                }
                return null;
            }

            case 'session_completed': {
                const summary = payload.summary || payload.output || 'Task completed.';
                return `\n[ADA] Response:\n${summary}\n`;
            }

            case 'session_failed': {
                const err = payload.summary || payload.error || 'Session failed.';
                return `\n❌ [ADA Failed]: ${err}\n`;
            }

            case 'session_cancelled':
                return '\n⚠ [ADA Cancelled]: Task was interrupted by user.\n';

            case 'error': {
                const msg = payload.message || payload.error || 'An error occurred';
                return `  ❌ [Error] ${msg}`;
            }

            case 'routing_decision':
                // Intentionally ignored in conversational output
                return null;

            default:
                return null;
        }
    }

    /**
     * Formats final output when sendMessage completes.
     */
    static formatFinalResult(output: string, status: string, success: boolean): string {
        const border = '================================================================================';
        const cleanStatus = success ? 'SUCCESS' : status.toUpperCase();
        return `\n${border}\n[ADA Final Output] (${cleanStatus})\n${output.trim()}\n${border}\n`;
    }
}
