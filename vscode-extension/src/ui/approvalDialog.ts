/**
 * ADA 0.4 — Approval Dialog Handler
 * Concurrently presents and resolves human approval requests using native VS Code dialogs.
 * Preserves requestId correlation, guarantees fail-closed semantics, and supports argument inspection.
 */

import * as vscode from 'vscode';
import { PendingApprovalRequest, IAdaSessionController } from '../sessionController';

export class ApprovalDialogManager {
    /**
     * Handles a single incoming approval request.
     * Captures req.requestId in closure to ensure isolation among concurrent requests.
     */
    static async handleApprovalRequest(
        req: PendingApprovalRequest,
        controller: IAdaSessionController,
        channel: vscode.OutputChannel
    ): Promise<boolean> {
        channel.appendLine(`[ADA Approval] Request ${req.requestId} for tool '${req.toolName}': ${req.reason}`);

        // Present non-modal notification toast with 3 actions
        const choice = await vscode.window.showInformationMessage(
            `ADA requires approval to execute tool '${req.toolName}'.\nReason: ${req.reason}`,
            'Approve',
            'Reject',
            'View Arguments'
        );

        // Case 1: User requested argument inspection
        if (choice === 'View Arguments') {
            channel.appendLine(`\n--------------------------------------------------------------------------------`);
            channel.appendLine(`[ADA Approval Arguments] Request ${req.requestId} (Tool: ${req.toolName})`);
            channel.appendLine(JSON.stringify(req.arguments, null, 2));
            channel.appendLine(`--------------------------------------------------------------------------------\n`);
            channel.show(true);

            // Re-present dialog if still pending
            if (controller.pendingApprovals.has(req.requestId)) {
                return ApprovalDialogManager.handleApprovalRequest(req, controller, channel);
            }
            return false;
        }

        // Case 2: User explicitly clicked Approve
        if (choice === 'Approve') {
            try {
                const resolved = await controller.resolveApproval(req.requestId, true);
                channel.appendLine(`[ADA Approval] Request ${req.requestId} APPROVED (Resolved: ${resolved})`);
                return resolved;
            } catch (err: any) {
                channel.appendLine(`[ADA Approval Error] Failed to resolve ${req.requestId}: ${err.message || err}`);
                return false;
            }
        }

        // Case 3: User clicked Reject OR closed the notification dialog (undefined -> fail-closed)
        try {
            const resolved = await controller.resolveApproval(req.requestId, false);
            const action = choice === 'Reject' ? 'REJECTED' : 'DISMISSED (Fail-Closed)';
            channel.appendLine(`[ADA Approval] Request ${req.requestId} ${action} (Resolved: ${resolved})`);
            return resolved;
        } catch (err: any) {
            channel.appendLine(`[ADA Approval Error] Failed to reject ${req.requestId}: ${err.message || err}`);
            return false;
        }
    }
}
