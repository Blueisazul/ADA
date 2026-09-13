"""
Routing policy and conversational context helpers for ADA 0.3.
Decides whether a prompt should use direct chat (AgentLoop) or planned task execution (PlanDrivenOrchestrator).
"""

from dataclasses import dataclass, field
from enum import Enum
import re
from typing import Any, Dict, List, Optional, Tuple, Union
from ada.agent.state import AgentState
from ada.security.modes import Capability, ModeRegistry


class IntentMode(str, Enum):
    """Canonical intent modes for ADA 0.4 execution governance."""
    ANALYSIS_ONLY = "ANALYSIS_ONLY"
    PROPOSE_ONLY = "PROPOSE_ONLY"
    MUTATION_GATED = "MUTATION_GATED"
    DIRECT_EXECUTION = "DIRECT_EXECUTION"


@dataclass(frozen=True)
class ExecutionIntent:
    """
    Deterministic conceptual model representing operational boundaries and governance rules.
    Immutable value object enforced prior to planning and tool execution.
    """
    mode: IntentMode
    read_only: bool
    mutation_allowed: bool
    approval_required: bool
    test_allowed: bool
    destructive_allowed: bool
    target_paths: Tuple[str, ...] = field(default_factory=tuple)
    source: str = "deterministic_rule"

    def __post_init__(self) -> None:
        if not isinstance(self.mode, IntentMode):
            object.__setattr__(self, "mode", IntentMode(self.mode))
        if isinstance(self.target_paths, (list, set)):
            object.__setattr__(self, "target_paths", tuple(str(p) for p in self.target_paths))

    @classmethod
    def analysis_only(
        cls,
        target_paths: Tuple[str, ...] = (),
        source: str = "deterministic_rule",
    ) -> "ExecutionIntent":
        return cls(
            mode=IntentMode.ANALYSIS_ONLY,
            read_only=True,
            mutation_allowed=False,
            approval_required=False,
            test_allowed=False,
            destructive_allowed=False,
            target_paths=tuple(target_paths),
            source=source,
        )

    @classmethod
    def propose_only(
        cls,
        target_paths: Tuple[str, ...] = (),
        source: str = "deterministic_rule",
    ) -> "ExecutionIntent":
        return cls(
            mode=IntentMode.PROPOSE_ONLY,
            read_only=True,
            mutation_allowed=False,
            approval_required=False,
            test_allowed=False,
            destructive_allowed=False,
            target_paths=tuple(target_paths),
            source=source,
        )

    @classmethod
    def mutation_gated(
        cls,
        target_paths: Tuple[str, ...] = (),
        test_allowed: bool = True,
        source: str = "deterministic_rule",
    ) -> "ExecutionIntent":
        return cls(
            mode=IntentMode.MUTATION_GATED,
            read_only=False,
            mutation_allowed=True,
            approval_required=True,
            test_allowed=test_allowed,
            destructive_allowed=False,
            target_paths=tuple(target_paths),
            source=source,
        )

    @classmethod
    def direct_execution(
        cls,
        target_paths: Tuple[str, ...] = (),
        test_allowed: bool = True,
        destructive_allowed: bool = False,
        source: str = "deterministic_rule",
    ) -> "ExecutionIntent":
        return cls(
            mode=IntentMode.DIRECT_EXECUTION,
            read_only=False,
            mutation_allowed=True,
            approval_required=False,
            test_allowed=test_allowed,
            destructive_allowed=destructive_allowed,
            target_paths=tuple(target_paths),
            source=source,
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "mode": self.mode.value if isinstance(self.mode, Enum) else str(self.mode),
            "read_only": self.read_only,
            "mutation_allowed": self.mutation_allowed,
            "approval_required": self.approval_required,
            "test_allowed": self.test_allowed,
            "destructive_allowed": self.destructive_allowed,
            "target_paths": list(self.target_paths),
            "source": self.source,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ExecutionIntent":
        if not isinstance(data, dict):
            raise TypeError("ExecutionIntent dictionary data must be a dict")
        raw_mode = data.get("mode", IntentMode.DIRECT_EXECUTION.value)
        mode = IntentMode(raw_mode) if isinstance(raw_mode, str) else raw_mode
        paths = tuple(data.get("target_paths", []))
        return cls(
            mode=mode,
            read_only=bool(data.get("read_only", False)),
            mutation_allowed=bool(data.get("mutation_allowed", True)),
            approval_required=bool(data.get("approval_required", False)),
            test_allowed=bool(data.get("test_allowed", True)),
            destructive_allowed=bool(data.get("destructive_allowed", False)),
            target_paths=paths,
            source=str(data.get("source", "deterministic_rule")),
        )


def extract_execution_intent(prompt: str, active_mode: str = "CODE") -> ExecutionIntent:
    """
    Extracts deterministic execution intent from user prompt and active mode.
    Enforces governance boundaries prior to planning or execution.
    Deterministic function: performs zero I/O, zero network calls, and invokes zero LLMs.
    """
    clean_prompt = (prompt or "").strip()
    p = clean_prompt.lower()

    # 1. Extract explicit target file paths cleanly
    # Matches filenames/paths with standard code extensions, cleanly handling quotes and backticks.
    # Zero filesystem I/O, zero workspace scan, zero RepoMap, zero LLM queries, no path invention.
    file_pattern = r"""[`'"]?([a-zA-Z0-9_./\\-]+\.(?:py|json|txt|md|sh|js|ts|html|css|yaml|yml|sql|toml|cfg|ini|c|cpp|h|java|go|rs))[`'"]?"""
    found_paths = re.findall(file_pattern, clean_prompt)
    cleaned_paths: List[str] = []
    for raw_p in found_paths:
        p_clean = raw_p.strip("`'\" \t").replace("\\", "/")
        if p_clean and p_clean not in cleaned_paths:
            cleaned_paths.append(p_clean)
    target_paths: Tuple[str, ...] = tuple(cleaned_paths)

    # 2. Check active mode permissions (Separation of user intent and system permissions)
    # Active mode permissions are an architectural ceiling: prompt CANNOT elevate permissions!
    clean_mode = (active_mode or "CODE").strip().upper()
    mode_def = ModeRegistry.get(clean_mode)
    mode_allows_mutation = (
        mode_def is not None and Capability.WRITE_WORKSPACE in mode_def.allowed_capabilities
    )

    if not mode_allows_mutation:
        # Prompt cannot elevate active mode permissions. ASK and ARCHITECT are strictly read-only.
        mode = IntentMode.PROPOSE_ONLY if clean_mode == "ARCHITECT" else IntentMode.ANALYSIS_ONLY
        return ExecutionIntent(
            mode=mode,
            read_only=True,
            mutation_allowed=False,
            approval_required=False,
            test_allowed=False,
            destructive_allowed=False,
            target_paths=target_paths,
            source="deterministic_rule",
        )

    # 3. Detect explicit negative constraints (CRITICAL: NEGATION HAS ABSOLUTE PRIORITY)
    # Absolute prohibitions of mutation for the current interaction/turn.
    # No approval phrase can defeat an explicit negative prohibition!
    no_modify_patterns = (
        r"no\s+modifiqu\w+",                        # no modifiques, no modificar, no modifique
        r"sin\s+modificar\w*",                       # sin modificar, sin modificarlo
        r"no\s+hagas?\s+(?:ning[uú]n\s+)?cambio\w*", # no hagas cambios, no hagas ningún cambio
        r"sin\s+hacer\s+cambios?",                  # sin hacer cambios
        r"no\s+cambies?\s+nada",                    # no cambies nada
        r"sin\s+tocar",                             # sin tocar
        r"no\s+toques?",                            # no toques
        r"no\s+(?:hagas?\s+)?mutaci[oó]n",          # no mutacion, no hagas mutacion
        r"no\s+escribas?",                          # no escribas
        r"no\s+ejecutes?\s+(?:ning[uú]n\s+)?cambio\w*", # no ejecutes ningún cambio, no ejecutes cambios
        r"no\s+ejecutes?\s+nada",                   # no ejecutes nada
        r"no\s+ejecutes?\s+todav[ií]a",             # no ejecutes todavía
        r"s[oó]lo\s+dime\s+qu[eé]\s+(?:cambiar[ií]as|modificar[ií]as)", # solo dime qué cambiarías
        r"solo\s+dime\s+qu[eé]\s+(?:cambiar[ií]as|modificar[ií]as)",
        r"don'?t\s+modify",                         # don't modify
        r"without\s+modify\w+",                     # without modifying
        r"don'?t\s+make\s+(?:any\s+)?changes?",     # don't make changes
        r"without\s+making\s+(?:any\s+)?changes?",  # without making changes
        r"don'?t\s+execute\s+(?:any\s+)?(?:changes?|yet)", # don't execute yet
        r"read[ -]?only",                           # read only
        r"s[oó]lo\s+analiz\w+",                     # solo analiza, solo analizar
        r"solo\s+analiz\w+",
        r"[uú]nicamente\s+revisa\w*",               # únicamente revisa
        r"s[oó]lo\s+revisa\w*",                     # solo revisa
        r"solo\s+revisa\w*",
        r"s[oó]lo\s+inspecciona\w*",
        r"solo\s+inspecciona\w*",
        r"only\s+analyze",
        r"just\s+analyze",
        r"only\s+read",
        r"just\s+read",
    )
    has_negative_constraint = any(re.search(pat, p) for pat in no_modify_patterns)

    # 4. Detect proposal / planning / prepare requests
    proposal_patterns = (
        r"dime\s+qu[eé]\s+(?:cambiar[ií]as|modificar[ií]as)",
        r"mu[eé]strame\s+(?:primero\s+)?qu[eé]\s+(?:vas\s+a\s+)?cambiar",
        r"prop[oó]n\s+(?:los\s+|un\s+)?cambios?",
        r"hazme\s+un\s+plan",
        r"crea\s+un\s+plan",
        r"genera\s+un\s+plan",
        r"primero\s+expl[ií]came\s+qu[eé]\s+cambiar[ií]as",
        r"show\s+(?:me\s+)?what\s+you\s+would\s+change",
        r"\bprepar\w*",                             # prepara, prepares, prepáralo
        r"todav[ií]a",                              # no hagas cambios todavía
    )
    is_proposal = any(re.search(pat, p) for pat in proposal_patterns)

    # 5. Detect approval requirements (gated mutation)
    approval_patterns = (
        r"p[ií]deme\s+aprobaci[oó]n",
        r"pide\s+aprobaci[oó]n",
        r"pedir\s+aprobaci[oó]n",
        r"espera\s+(?:mi\s+)?aprobaci[oó]n",
        r"esperar\s+(?:mi\s+)?aprobaci[oó]n",
        r"hasta\s+que\s+(?:yo\s+)?(?:lo\s+)?apruebe",
        r"quiero\s+aprobar\s+(?:el\s+cambio\s+)?primero",
        r"con\s+aprobaci[oó]n\s+previa",
        r"previa\s+aprobaci[oó]n",
        r"ask\s+(?:for\s+)?(?:my\s+)?approval",
        r"wait\s+for\s+(?:my\s+)?approval",
        r"require\s+(?:my\s+)?approval",
        r"until\s+i\s+approve",
        r"primero\s+mu[eé]strame\s+(?:el\s+cambio|los\s+cambios)",
        r"mu[eé]strame\s+primero\s+(?:el\s+cambio|los\s+cambios)",
        r"mu[eé]strame\s+(?:el\s+cambio|los\s+cambios)\s+primero",
    )
    requires_approval = any(re.search(pat, p) for pat in approval_patterns)

    # 6. Detect positive action / modification requests
    action_patterns = (
        r"\bagreg\w*", r"\badd\w*",
        r"\bmodific\w*", r"\bmodify\b",
        r"\bcorrig\w*", r"\bcorrij\w*", r"\bcorreg\w*", r"\bfix\w*",
        r"\bimplement\w*",
        r"\bcre\w*", r"\bcreate\w*",
        r"\brefactor\w*",
        r"\belimin\w*", r"\bremove\b", r"\bdelete\b",
    )
    has_positive_action = any(re.search(pat, p) for pat in action_patterns)

    # 7. Detect explicit test execution request
    test_patterns = (
        r"ejecuta\w*\s+(?:los\s+|las\s+)?(?:tests?|pruebas?)",
        r"corra?\w*\s+(?:los\s+|las\s+)?(?:tests?|pruebas?)",
        r"run\s+tests?",
    )
    explicit_test_requested = any(re.search(pat, p) for pat in test_patterns)

    # --- STRICT DETERMINISTIC HIERARCHY ---
    # NEGACIÓN EXPLÍCITA > PROPUESTA > APROBACIÓN GATED > ACCIÓN DIRECTA > DEFAULT READ-ONLY

    # Hierarchy Rule 1: Explicit Negative Constraint (Absolute prohibition of mutation)
    # An explicit negative constraint CANNOT be defeated by approval conditions or positive verbs.
    if has_negative_constraint:
        mode = IntentMode.PROPOSE_ONLY if is_proposal else IntentMode.ANALYSIS_ONLY
        return ExecutionIntent(
            mode=mode,
            read_only=True,
            mutation_allowed=False,
            approval_required=False,
            test_allowed=explicit_test_requested,
            destructive_allowed=False,
            target_paths=target_paths,
            source="deterministic_rule",
        )

    # Hierarchy Rule 2: Gated Mutation (User permits eventual mutation, but execution is gated behind approval)
    if requires_approval and (has_positive_action or "cambio" in p or "ejecut" in p):
        return ExecutionIntent(
            mode=IntentMode.MUTATION_GATED,
            read_only=False,
            mutation_allowed=True,
            approval_required=True,
            test_allowed=True,
            destructive_allowed=False,
            target_paths=target_paths,
            source="deterministic_rule",
        )

    # Hierarchy Rule 3: Proposal without mutation (e.g. "Dime qué cambiarías", "Hazme un plan")
    if is_proposal:
        return ExecutionIntent(
            mode=IntentMode.PROPOSE_ONLY,
            read_only=True,
            mutation_allowed=False,
            approval_required=False,
            test_allowed=explicit_test_requested,
            destructive_allowed=False,
            target_paths=target_paths,
            source="deterministic_rule",
        )

    # Hierarchy Rule 4: Direct Execution (Positive modification requested without gating or prohibitions)
    if has_positive_action:
        return ExecutionIntent(
            mode=IntentMode.DIRECT_EXECUTION,
            read_only=False,
            mutation_allowed=True,
            approval_required=False,
            test_allowed=True,
            destructive_allowed=False,
            target_paths=target_paths,
            source="deterministic_rule",
        )

    # Hierarchy Rule 5: Default / conversational / read-only inspection query
    return ExecutionIntent(
        mode=IntentMode.ANALYSIS_ONLY,
        read_only=True,
        mutation_allowed=False,
        approval_required=False,
        test_allowed=explicit_test_requested,
        destructive_allowed=False,
        target_paths=target_paths,
        source="deterministic_rule",
    )


def should_plan(prompt: str) -> bool:
    """
    Simple, conservative policy to decide whether a prompt requires task planning.

    Returns True for engineering/action tasks (inspecting, modifying, fixing,
    implementing, running tests, refactoring, working on files/code).
    Returns False for direct conversational queries (questions, greetings, explanations).
    """
    if not prompt or not prompt.strip():
        return False

    p = prompt.lower().strip()

    # Direct conversational signals -> AgentLoop
    chat_patterns = (
        "hola", "hello", "hi", "quien eres", "quién eres", "who are you",
        "que puedes hacer", "qué puedes hacer", "what can you do",
        "gracias", "thanks", "thank you", "adios", "chau", "bye",
    )
    if any(p == cp or p.startswith(cp + " ") or p.endswith(" " + cp) for cp in chat_patterns):
        action_overrides = ("arregla", "fix", "corrige", "modifica", "implementa", "crea", "run", "test", "ejecuta")
        if not any(w in p for w in action_overrides):
            return False

    action_keywords = (
        "corrige", "corregir", "fix", "arregla", "arreglar", "repair",
        "implementa", "implementar", "implement", "crea", "crear", "create",
        "modifica", "modificar", "modify", "refactor", "refactora",
        "agrega", "agregar", "add", "elimina", "eliminar", "remove",
        "ejecuta los tests", "ejecutar tests", "run tests", "test",
        "inspecciona", "inspeccionar", "inspect", "analiza", "analizar", "analyze",
        "patch", "parche", "escribe", "escribir", "write",
    )

    for kw in action_keywords:
        if kw in p:
            return True

    # Match actual filenames or file paths with standard code extensions (e.g. calculator.py, src/app.js)
    if re.search(r"\b[\w/\\-]+\.(?:py|json|txt|md|sh|js|ts|html|css)\b", p, re.IGNORECASE):
        return True

    return False


def extract_conversation_context(state: Optional[AgentState], max_messages: int = 6) -> str:
    """
    Extracts recent user and assistant text messages from AgentState to pass
    as context summary to QwenPlanner without introducing a parallel memory store.
    """
    if not state or not state.messages:
        return ""

    recent = [
        m for m in state.messages
        if m.get("role") in ("user", "assistant") and m.get("content")
    ]
    recent = recent[-max_messages:]
    if not recent:
        return ""

    lines = []
    for msg in recent:
        role = msg["role"].capitalize()
        content = str(msg["content"]).strip()
        lines.append(f"{role}: {content}")
    return "\n".join(lines)
