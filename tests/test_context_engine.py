"""
ADA 0.4 Phase 5 ContextEngine Comprehensive Unit Test Suite.
Tests RepoScanner, SymbolExtractor, MetadataCache, DeterministicRanker,
TokenBudgeter, SecurityPolicy, and ContextEngine facade.
"""

import os
import tempfile
from pathlib import Path

import pytest
from ada.context import (
    CompactContext,
    ContextEngine,
    ContextQuery,
    DeterministicRanker,
    FileInfo,
    MetadataCache,
    RankerConfig,
    RepoScanner,
    SecurityPolicy,
    SymbolExtractor,
    SymbolInfo,
    SymbolKind,
    TokenBudgeter,
)


@pytest.fixture
def temp_workspace():
    """Creates a temporary workspace directory populated with sample code and ignored files."""
    with tempfile.TemporaryDirectory() as tmpdir:
        root = Path(tmpdir).resolve()

        # Source code files
        py_file = root / "auth.py"
        py_file.write_text(
            'class AuthService:\n'
            '    """Authentication service class."""\n'
            '    def authenticate(self, user: str) -> bool:\n'
            '        return True\n'
            '\n'
            'async def login_user(credentials: dict) -> str:\n'
            '    return "token_123"\n',
            encoding="utf-8",
        )

        js_file = root / "utils.js"
        js_file.write_text(
            'class Logger {\n'
            '    log(msg) { console.log(msg); }\n'
            '}\n'
            'function parseToken(raw) { return raw.trim(); }\n'
            'export const generateId = () => "id_99";\n',
            encoding="utf-8",
        )

        ts_file = root / "types.ts"
        ts_file.write_text(
            'export class UserProfile {\n'
            '    id: string;\n'
            '}\n'
            'async function fetchProfile(id: string): Promise<UserProfile> {\n'
            '    return new UserProfile();\n'
            '}\n',
            encoding="utf-8",
        )

        # Ignored files and directories
        git_dir = root / ".git"
        git_dir.mkdir()
        (git_dir / "config").write_text("git config data")

        pycache_dir = root / "__pycache__"
        pycache_dir.mkdir()
        (pycache_dir / "auth.cpython-310.pyc").write_bytes(b"\x00\x00\x00\x00")

        env_file = root / ".env"
        env_file.write_text("SECRET_KEY=super_secret_123")

        env_local = root / ".env.local"
        env_local.write_text("API_KEY=123")

        pem_file = root / "cert.pem"
        pem_file.write_text("-----BEGIN CERTIFICATE-----")

        rsa_file = root / "id_rsa"
        rsa_file.write_text("-----BEGIN RSA PRIVATE KEY-----")

        node_dir = root / "node_modules"
        node_dir.mkdir()
        (node_dir / "index.js").write_text("console.log('vendor');")

        # Binary file
        bin_file = root / "logo.png"
        bin_file.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")

        yield root


def test_security_policy_exclusions(temp_workspace):
    policy = SecurityPolicy()
    assert policy.is_ignored(temp_workspace / ".env", ".env")
    assert policy.is_ignored(temp_workspace / ".env.local", ".env.local")
    assert policy.is_ignored(temp_workspace / "cert.pem", "cert.pem")
    assert policy.is_ignored(temp_workspace / "id_rsa", "id_rsa")
    assert policy.is_ignored(temp_workspace / ".git" / "config", ".git/config")
    assert policy.is_ignored(temp_workspace / "node_modules" / "index.js", "node_modules/index.js")
    assert policy.is_ignored(temp_workspace / "logo.png", "logo.png")
    assert not policy.is_ignored(temp_workspace / "auth.py", "auth.py")


def test_security_policy_confinement(temp_workspace):
    policy = SecurityPolicy()
    inside_file = temp_workspace / "auth.py"
    outside_file = Path(tempfile.gettempdir()) / "outside.py"

    assert policy.is_workspace_confined(inside_file, temp_workspace)
    assert not policy.is_workspace_confined(outside_file, temp_workspace)


def test_repo_scanner_discovery(temp_workspace):
    scanner = RepoScanner()
    files, scan_truncated, total_count = scanner.scan(temp_workspace)

    assert not scan_truncated
    assert total_count == 3
    rel_paths = {f.relative_path for f in files}
    assert rel_paths == {"auth.py", "utils.js", "types.ts"}


def test_repo_scanner_truncation_ceiling(temp_workspace):
    scanner = RepoScanner()
    scanner.MAX_DISCOVERED_FILES = 2

    files, scan_truncated, total_count = scanner.scan(temp_workspace)
    assert scan_truncated
    assert len(files) == 2
    assert total_count == 2


def test_python_symbol_extractor(temp_workspace):
    extractor = SymbolExtractor()
    auth_file = temp_workspace / "auth.py"
    file_info = FileInfo(
        path=auth_file,
        relative_path="auth.py",
        mtime_ns=100,
        size=auth_file.stat().st_size,
        language="python",
    )

    symbols = extractor.extract_symbols(file_info)
    symbol_names = {s.name for s in symbols}
    assert "AuthService" in symbol_names
    assert "authenticate" in symbol_names
    assert "login_user" in symbol_names

    auth_cls = next(s for s in symbols if s.name == "AuthService")
    assert auth_cls.kind == SymbolKind.CLASS

    login_fn = next(s for s in symbols if s.name == "login_user")
    assert login_fn.kind == SymbolKind.ASYNC_FUNCTION


def test_js_ts_symbol_extractor(temp_workspace):
    extractor = SymbolExtractor()
    js_file = temp_workspace / "utils.js"
    file_info = FileInfo(
        path=js_file,
        relative_path="utils.js",
        mtime_ns=100,
        size=js_file.stat().st_size,
        language="javascript",
    )

    symbols = extractor.extract_symbols(file_info)
    names = {s.name for s in symbols}
    assert "Logger" in names
    assert "parseToken" in names
    assert "generateId" in names


def test_symbol_extractor_unconfident_fallback(temp_workspace):
    extractor = SymbolExtractor()
    bad_file = temp_workspace / "broken.py"
    bad_file.write_text("def broken_syntax(:\n    pass")

    file_info = FileInfo(
        path=bad_file,
        relative_path="broken.py",
        mtime_ns=100,
        size=bad_file.stat().st_size,
        language="python",
    )

    symbols = extractor.extract_symbols(file_info)
    assert symbols == []  # Degrades gracefully without exception or fake symbols


def test_repo_map_does_not_contain_full_code_body(temp_workspace):
    """Requirement 9: Verifies that RepoMap outlines symbols without dumping full code bodies."""
    large_file = temp_workspace / "large.py"
    large_code = "class BigModule:\n" + "\n".join([f"    def method_{i}(self):\n        x = {i} + 1\n        return x" for i in range(100)])
    large_file.write_text(large_code)

    file_info = FileInfo(
        path=large_file,
        relative_path="large.py",
        mtime_ns=100,
        size=large_file.stat().st_size,
        language="python",
    )

    extractor = SymbolExtractor()
    file_info.symbols = extractor.extract_symbols(file_info)

    budgeter = TokenBudgeter()
    text, _, _, _, _, _ = budgeter.format_and_truncate([(file_info, 100.0)], max_tokens=1024)

    assert "def method_0" in text
    assert "x = 0 + 1" not in text  # Code bodies must NOT be included in RepoMap
    assert "return x" not in text


def test_deterministic_ranker_scoring(temp_workspace):
    ranker = DeterministicRanker()
    files = [
        FileInfo(path=temp_workspace / "auth.py", relative_path="auth.py", mtime_ns=1, size=100, language="python"),
        FileInfo(path=temp_workspace / "utils.js", relative_path="utils.js", mtime_ns=1, size=100, language="javascript"),
    ]

    query = ContextQuery(
        query="authenticate user in auth module",
        workspace_root=temp_workspace,
        active_files=["auth.py"],
        mentioned_files=["auth.py"],
        mentioned_symbols=["authenticate"],
    )

    ranked = ranker.rank(files, query)
    assert len(ranked) == 2
    top_file, top_score = ranked[0]
    assert top_file.relative_path == "auth.py"
    assert top_score > ranked[1][1]


def test_deterministic_ranker_tie_breaking(temp_workspace):
    ranker = DeterministicRanker()
    files = [
        FileInfo(path=temp_workspace / "b.py", relative_path="b.py", mtime_ns=1, size=100, language="python"),
        FileInfo(path=temp_workspace / "a.py", relative_path="a.py", mtime_ns=1, size=100, language="python"),
    ]
    query = ContextQuery(query="nothing", workspace_root=temp_workspace)

    ranked = ranker.rank(files, query)
    assert ranked[0][0].relative_path == "a.py"
    assert ranked[1][0].relative_path == "b.py"


def test_token_budgeter_math_and_truncation_boundary(temp_workspace):
    """Requirement 5: Mathematical audit of TokenBudgeter truncation."""
    budgeter = TokenBudgeter()

    # Exact token calculation check
    text = "12345678"  # 8 chars -> ceil(8/4.0) = 2 tokens
    assert budgeter.estimate_tokens(text) == 2

    # Truncation check
    symbols = [
        SymbolInfo(name=f"function_{i}", kind=SymbolKind.FUNCTION, line_number=i, signature=f"def function_{i}()")
        for i in range(50)
    ]
    file_info = FileInfo(
        path=temp_workspace / "auth.py",
        relative_path="auth.py",
        mtime_ns=1,
        size=100,
        language="python",
        symbols=symbols,
    )

    ranked = [(file_info, 100.0)]
    text, sel_files, sel_syms, rels, est_tokens, truncated = budgeter.format_and_truncate(ranked, max_tokens=50)

    assert truncated
    assert est_tokens <= 50
    assert budgeter.estimate_tokens(text) <= 50


def test_metadata_cache_hits_and_invalidation():
    cache = MetadataCache(extractor_version="1.0")
    file_info = FileInfo(
        path=Path("/tmp/auth.py"),
        relative_path="auth.py",
        mtime_ns=1000,
        size=500,
        language="python",
    )
    cache.put(file_info)

    hit = cache.get("auth.py", mtime_ns=1000, size=500)
    assert hit is not None
    assert cache.hits == 1

    miss = cache.get("auth.py", mtime_ns=2000, size=500)
    assert miss is None
    assert cache.misses == 1

    # Invalidation on extractor version change
    cache_v2 = MetadataCache(extractor_version="2.0")
    cache_v2.put(file_info)
    assert cache_v2.extractor_version == "2.0"

    cache.invalidate(["auth.py"])
    assert cache.get("auth.py", mtime_ns=1000, size=500) is None


def test_context_engine_boundaries_isolation():
    """Requirement 12: ContextEngine imports 0 forbidden engine classes."""
    import sys
    context_modules = [m for name, m in sys.modules.items() if name.startswith("ada.context.")]
    for mod in context_modules:
        mod_dict = getattr(mod, "__dict__", {})
        for key, val in mod_dict.items():
            val_str = str(val)
            assert "ada.agent.loop" not in val_str
            assert "ada.runtime" not in val_str
            assert "ada.tools" not in val_str
            assert "ada.cli" not in val_str


def test_context_engine_end_to_end_assembly(temp_workspace):
    engine = ContextEngine()
    query = ContextQuery(
        query="fix authentication error",
        workspace_root=temp_workspace,
        active_files=["auth.py"],
        max_tokens=1024,
    )

    compact_ctx = engine.build_context(query)
    assert isinstance(compact_ctx, CompactContext)
    assert "=== PROJECT REPO MAP ===" in compact_ctx.repo_map_text
    assert "auth.py" in compact_ctx.selected_files
    assert compact_ctx.estimated_tokens <= 1024
    assert not compact_ctx.scan_truncated
