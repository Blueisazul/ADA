/**
 * ADA 0.4 — Python Command Resolver
 * Resolves Python executable and launcher arguments safely without shell interpolation.
 */

import * as fs from 'fs';
import * as path from 'path';
import { PythonCommand } from './protocol';

export function resolvePythonCommand(workspaceRoot: string, configuredPythonPath?: string): PythonCommand {
    if (configuredPythonPath && configuredPythonPath.trim()) {
        return {
            executable: configuredPythonPath.trim(),
            prefixArgs: [],
        };
    }

    const isWindows = process.platform === 'win32';
    const venvFolders = ['.venv', 'venv'];

    for (const venvFolder of venvFolders) {
        const candidate = isWindows
            ? path.join(workspaceRoot, venvFolder, 'Scripts', 'python.exe')
            : path.join(workspaceRoot, venvFolder, 'bin', 'python');

        if (fs.existsSync(candidate)) {
            return {
                executable: candidate,
                prefixArgs: [],
            };
        }
    }

    // Default system candidate
    return {
        executable: 'python',
        prefixArgs: [],
    };
}

export function getPythonCommandCandidates(workspaceRoot: string, configuredPythonPath?: string): PythonCommand[] {
    const candidates: PythonCommand[] = [];

    if (configuredPythonPath && configuredPythonPath.trim()) {
        candidates.push({
            executable: configuredPythonPath.trim(),
            prefixArgs: [],
        });
    }

    const isWindows = process.platform === 'win32';
    const venvFolders = ['.venv', 'venv'];

    for (const venvFolder of venvFolders) {
        const candidate = isWindows
            ? path.join(workspaceRoot, venvFolder, 'Scripts', 'python.exe')
            : path.join(workspaceRoot, venvFolder, 'bin', 'python');

        if (fs.existsSync(candidate)) {
            candidates.push({
                executable: candidate,
                prefixArgs: [],
            });
        }
    }

    candidates.push({
        executable: 'python',
        prefixArgs: [],
    });

    if (isWindows) {
        candidates.push({
            executable: 'py',
            prefixArgs: ['-3'],
        });
    }

    return candidates;
}

export function resolveServerRoot(
    configuredRoot?: string,
    extensionPath?: string,
    workspaceRoot?: string
): string | undefined {
    if (configuredRoot && configuredRoot.trim()) {
        const trimmed = configuredRoot.trim();
        const resolved = path.isAbsolute(trimmed)
            ? trimmed
            : workspaceRoot
                ? path.resolve(workspaceRoot, trimmed)
                : path.resolve(trimmed);

        const marker = path.join(resolved, 'ada', '__init__.py');
        if (fs.existsSync(marker)) {
            return resolved;
        }
    }

    if (extensionPath && extensionPath.trim()) {
        const fallback = path.resolve(extensionPath.trim(), '..');
        const marker = path.join(fallback, 'ada', '__init__.py');
        if (fs.existsSync(marker)) {
            return fallback;
        }
    }

    return undefined;
}
