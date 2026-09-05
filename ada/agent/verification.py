from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True)
class VerificationResult:
    verified: bool
    reason: str
    evidence: tuple[dict[str, Any], ...] = ()


class Verification(Protocol):
    required: bool

    def record(self, tool_name: str, result: object) -> None:
        ...

    def verify(self) -> VerificationResult:
        ...


@dataclass
class EvidenceVerification:
    required: bool = False
    _evidence: list[dict[str, Any]] = field(default_factory=list)

    def record(self, tool_name: str, result: object) -> None:
        evidence: dict[str, Any] = {"tool": tool_name}
        if hasattr(result, "returncode"):
            evidence["exit_code"] = getattr(result, "returncode")
            evidence["verified"] = getattr(result, "returncode") == 0
        elif isinstance(result, str) and result.startswith("exit_code="):
            evidence["verified"] = result.splitlines()[0] == "exit_code=0"
        else:
            evidence["verified"] = True
        self._evidence.append(evidence)

    def verify(self) -> VerificationResult:
        if not self._evidence:
            return VerificationResult(False, "No observable evidence was produced", tuple(self._evidence))
        if not all(item.get("verified", False) for item in self._evidence):
            return VerificationResult(False, "At least one verification evidence item failed", tuple(self._evidence))
        return VerificationResult(True, "Observable tool evidence supports the result", tuple(self._evidence))