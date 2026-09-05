from dataclasses import dataclass


@dataclass(frozen=True)
class ImprovementProposal:
    title: str
    evidence: str
    proposed_change: str
    requires_human_approval: bool = True
