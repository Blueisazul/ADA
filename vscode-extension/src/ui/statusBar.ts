/**
 * ADA 0.4 — Status Bar Manager
 * Manages the native VS Code StatusBarItem reflecting AdaSessionController state and mode.
 * Contains no duplicate state machine; strictly projects controller state.
 */

import * as vscode from 'vscode';
import { SessionControllerState, IAdaSessionController } from '../sessionController';
import { IDisposable } from '../protocol';

export class StatusBarManager implements IDisposable {
    private disposables: IDisposable[] = [];

    constructor(
        private readonly statusBarItem: vscode.StatusBarItem,
        controller?: IAdaSessionController
    ) {
        if (controller) {
            this.bindController(controller);
        }
    }

    bindController(controller: IAdaSessionController): void {
        this.disposables.push(
            controller.onStateChange((evt) => {
                const mode = controller.sessionInfo?.activeMode || 'CODE';
                this.update(evt.currentState, mode);
            })
        );
        this.disposables.push(
            controller.onEvent((notif) => {
                if (notif.params?.event_type === 'state_change' && notif.params?.payload?.change_type === 'mode_changed') {
                    const newMode = notif.params.payload.new_mode || controller.sessionInfo?.activeMode || 'CODE';
                    this.update(controller.state, newMode);
                }
            })
        );
        const initialMode = controller.sessionInfo?.activeMode || 'CODE';
        this.update(controller.state, initialMode);
    }

    update(state: SessionControllerState, mode: string = 'CODE'): void {
        switch (state) {
            case 'STOPPED':
                this.statusBarItem.text = '$(circle-slash) ADA: Stopped';
                this.statusBarItem.tooltip = 'ADA is stopped. Click to start.';
                this.statusBarItem.command = 'ada.start';
                this.statusBarItem.show();
                break;

            case 'STARTING':
                this.statusBarItem.text = '$(sync~spin) ADA: Starting...';
                this.statusBarItem.tooltip = 'ADA is starting server and initializing session...';
                this.statusBarItem.command = undefined;
                this.statusBarItem.show();
                break;

            case 'RUNNING':
                this.statusBarItem.text = `$(check) ADA [${mode}]`;
                this.statusBarItem.tooltip = `ADA is ready. Mode: ${mode}. Click to change mode.`;
                this.statusBarItem.command = 'ada.setMode';
                this.statusBarItem.show();
                break;

            case 'EXECUTING':
                this.statusBarItem.text = '$(loading~spin) ADA: Executing...';
                this.statusBarItem.tooltip = 'ADA is executing a task. Click to cancel.';
                this.statusBarItem.command = 'ada.cancel';
                this.statusBarItem.show();
                break;

            case 'STOPPING':
                this.statusBarItem.text = '$(sync~spin) ADA: Stopping...';
                this.statusBarItem.tooltip = 'ADA session is stopping...';
                this.statusBarItem.command = undefined;
                this.statusBarItem.show();
                break;

            case 'FAILED':
                this.statusBarItem.text = '$(error) ADA: Failed';
                this.statusBarItem.tooltip = 'ADA process failed. Click to restart.';
                this.statusBarItem.command = 'ada.restart';
                this.statusBarItem.show();
                break;

            case 'DISPOSED':
                this.statusBarItem.hide();
                break;
        }
    }

    dispose(): void {
        for (const d of this.disposables) {
            try {
                d.dispose();
            } catch {
                // Ignore
            }
        }
        this.disposables = [];
        this.statusBarItem.dispose();
    }
}
