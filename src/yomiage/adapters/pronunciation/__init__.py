"""読み補正（Pronunciation）の adapter 群（ADR-0004）。"""

from .detectors import ExplicitTargetDetector, LatinTargetDetector
from .legacy_yaml import LegacyProposalFile
from .llm_proposer import LLMReadingProposer

__all__ = [
    "ExplicitTargetDetector",
    "LLMReadingProposer",
    "LatinTargetDetector",
    "LegacyProposalFile",
]
