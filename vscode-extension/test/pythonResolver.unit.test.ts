import './mockSetup';
import * as assert from 'assert';
import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';
import { resolveServerRoot, resolvePythonCommand, getPythonCommandCandidates } from '../src/pythonResolver';

describe('pythonResolver Unit Tests', () => {
    let tmpDir: string;

    beforeEach(() => {
        tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'ada-res-test-'));
    });

    afterEach(() => {
        try {
            if (fs.existsSync(tmpDir)) {
                fs.rmSync(tmpDir, { recursive: true, force: true });
            }
        } catch {
            // Ignore cleanup errors
        }
    });

    function createMockAdaPackage(parentDir: string): string {
        const adaDir = path.join(parentDir, 'ada');
        fs.mkdirSync(adaDir, { recursive: true });
        fs.writeFileSync(path.join(adaDir, '__init__.py'), '# mock ada\n', 'utf-8');
        return parentDir;
    }

    it('1. should resolve valid absolute configuredRoot', () => {
        const validRoot = createMockAdaPackage(path.join(tmpDir, 'valid_root'));
        const resolved = resolveServerRoot(validRoot, undefined);
        assert.strictEqual(resolved, validRoot);
    });

    it('2. should fallback to extensionPath parent if configuredRoot is invalid', () => {
        const invalidRoot = path.join(tmpDir, 'invalid_root');
        fs.mkdirSync(invalidRoot, { recursive: true });

        // Setup mock extension path: <parent>/vscode-extension
        const repoDir = createMockAdaPackage(path.join(tmpDir, 'mock_repo'));
        const extDir = path.join(repoDir, 'vscode-extension');
        fs.mkdirSync(extDir, { recursive: true });

        const resolved = resolveServerRoot(invalidRoot, extDir);
        assert.strictEqual(resolved, repoDir);
    });

    it('3. should resolve fallback from extensionPath when configuredRoot is empty or not provided', () => {
        const repoDir = createMockAdaPackage(path.join(tmpDir, 'dev_repo'));
        const extDir = path.join(repoDir, 'vscode-extension');
        fs.mkdirSync(extDir, { recursive: true });

        const resolvedFromEmpty = resolveServerRoot('', extDir);
        assert.strictEqual(resolvedFromEmpty, repoDir);

        const resolvedFromUndefined = resolveServerRoot(undefined, extDir);
        assert.strictEqual(resolvedFromUndefined, repoDir);
    });

    it('4. should return undefined when neither configuredRoot nor extensionPath fallback is valid', () => {
        const invalidRoot = path.join(tmpDir, 'invalid_root');
        fs.mkdirSync(invalidRoot, { recursive: true });

        const extDir = path.join(tmpDir, 'lonely_ext');
        fs.mkdirSync(extDir, { recursive: true });

        const resolved = resolveServerRoot(invalidRoot, extDir);
        assert.strictEqual(resolved, undefined);

        const resolvedBothUndefined = resolveServerRoot(undefined, undefined);
        assert.strictEqual(resolvedBothUndefined, undefined);
    });

    it('5. should resolve relative configuredRoot against workspaceRoot when provided', () => {
        const workspaceDir = path.join(tmpDir, 'workspace');
        fs.mkdirSync(workspaceDir, { recursive: true });

        const repoDir = createMockAdaPackage(path.join(tmpDir, 'repo'));
        // relative path from workspaceDir to repoDir
        const relativePath = path.relative(workspaceDir, repoDir);

        const resolved = resolveServerRoot(relativePath, undefined, workspaceDir);
        assert.strictEqual(resolved, repoDir);
    });

    it('6. should resolve python command candidates safely', () => {
        const candidates = getPythonCommandCandidates(tmpDir);
        assert.ok(candidates.length >= 1);
        assert.ok(candidates.some(c => c.executable === 'python'));

        const resolvedCustom = resolvePythonCommand(tmpDir, 'C:\\custom\\python.exe');
        assert.strictEqual(resolvedCustom.executable, 'C:\\custom\\python.exe');
    });
});
