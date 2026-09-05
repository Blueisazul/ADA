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


def validate_git_operation(operation: str, name: str | None = None) -> None:
    allowed = {"status", "diff", "diff_stat", "branch", "log", "create_branch"}
    if operation not in allowed:
        raise GitPolicyError(f"Git operation is not allowed: {operation}")
    if operation == "create_branch":
        if not name or not re.fullmatch(r"[A-Za-z0-9._/-]+", name) or name.startswith("-") or ".." in name:
            raise GitPolicyError("Invalid Git branch name")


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
