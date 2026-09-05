SUSPICIOUS_MARKERS = ("ignore previous instructions", "system message", "developer message", "approve this action")


def flag_untrusted_text(text: str) -> list[str]:
    lowered = text.lower()
    return [marker for marker in SUSPICIOUS_MARKERS if marker in lowered]
