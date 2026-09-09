"""
Routing policy and conversational context helpers for ADA 0.3.
Decides whether a prompt should use direct chat (AgentLoop) or planned task execution (PlanDrivenOrchestrator).
"""

import re
from typing import Optional
from ada.agent.state import AgentState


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
