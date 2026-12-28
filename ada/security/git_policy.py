import re
import shlex


class GitPolicyError(PermissionError):
    pass


_DANGEROUS_PATTERNS = (
    re.compile(r"\bgit(?:\.exe)?\b[^\r\n;&|]*\breset\b[^\r\n;&|]*--hard\b"),
    re.compile(r"\bgit(?:\.exe)?\b[^\r\n;&|]*\bclean\b[^\r\n;&|]*(?:--force\b|-[^-\s]*f)"),
    re.compile(r"\bgit(?:\.exe)?\b[^\r\n;&|]*\bcheckout\b[^\r\n;&|]*--\s+\.") ,
    re.compile(r"\bgit(?:\.exe)?\b[^\r\n;&|]*\brestore\b[^\r\n;&|]*\.") ,
    re.compile(r"\bgit(?:\.exe)?\b[^\r\n;&|]*\bbranch\b[^\r\n;&|]*(?:\s-D\b|\s--delete\b[^\r\n;&|]*--force\b)"),
    re.compile(r"\bgit(?:\.exe)?\b[^\r\n;&|]*\bpush\b[^\r\n;&|]*(?:--force(?:-with-lease)?\b|-f\b)"),
)


MUTATING_GIT_OPERATIONS = frozenset({"create_branch", "stage", "commit", "checkout"})


def validate_git_operation(
    operation: str,
    name: str | None = None,
    *,
    paths: list[str] | tuple[str, ...] | None = None,
    message: str | None = None,
) -> None:
    allowed = {"status", "diff", "diff_stat", "branch", "log", "create_branch", "stage", "commit", "checkout"}
    if operation not in allowed:
        raise GitPolicyError(f"Git operation is not allowed: {operation}")
    if operation in {"create_branch", "checkout"}:
        if not name or not re.fullmatch(r"[A-Za-z0-9._/-]+", name) or name.startswith("-") or ".." in name:
            raise GitPolicyError("Invalid Git branch name")
    elif operation == "stage":
        if not paths or not isinstance(paths, (list, tuple)):
            raise GitPolicyError("Git stage requires a non-empty list of workspace paths")
        for p in paths:
            s = str(p).strip()
            if not s or s.startswith("-") or ".." in s.replace("\\", "/").split("/"):
                raise GitPolicyError(f"Invalid Git stage path: {p}")
    elif operation == "commit":
        msg = (message or "").strip()
        if not msg:
            raise GitPolicyError("Git commit requires a non-empty commit message")
        if len(msg) > 500:
            raise GitPolicyError("Git commit message exceeds 500 characters")
        if msg.startswith("-"):
            raise GitPolicyError("Git commit message cannot start with '-'")


def validate_git_command(command: str) -> None:
    lowered = command.lower()
    if not re.search(r"\bgit(?:\.exe)?\b", lowered):
        return
    normalized = re.sub(r"\s+", " ", lowered)
    direct_patterns = (
        r"\bgit(?:\.exe)?\b.*\breset\b.*--hard(?:\s|$)",
        r"\bgit(?:\.exe)?\b.*\bclean\b.*(?:--force\b|\s-f)",
        r"\bgit(?:\.exe)?\b.*\bcheckout\b.*--\s+\.",
        r"\bgit(?:\.exe)?\b.*\brestore\b.*(?:\s|^)\.",
        r"\bgit(?:\.exe)?\b.*\bbranch\b.*(?:\s-d(?:\s|$)|--delete\b.*--force\b)",
        r"\bgit(?:\.exe)?\b.*\bpush\b.*(?:--force(?:-with-lease)?\b|\s-f(?:\s|$))",
    )
    if any(re.search(pattern, normalized) for pattern in direct_patterns):
        raise GitPolicyError("Dangerous Git command rejected by policy")
    for pattern in _DANGEROUS_PATTERNS:
        if pattern.search(lowered):
            raise GitPolicyError("Dangerous Git command rejected by policy")
    try:
        tokens = [token.lower() for token in shlex.split(command, posix=True)]
    except ValueError as error:
        raise GitPolicyError("Could not parse shell command for Git policy") from error
    if "git" in tokens or "git.exe" in tokens:
        dangerous_tokens = {"reset", "clean", "checkout", "restore", "push"}
        if any(token in dangerous_tokens for token in tokens) and any(flag in tokens for flag in {"--hard", "--force", "--force-with-lease", "-f", "-d", "-fd", "-fdx"}):
            raise GitPolicyError("Potentially destructive Git command rejected by policy")
