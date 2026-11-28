"""読み補正（Pronunciation）の adapter 群（ADR-0004）。"""

from .detectors import (
    ChainedDictionary,
    ExplicitTargetDetector,
    HomographDetector,
    HomographRuleDictionary,
    LatinTargetDetector,
    RareKanjiDetector,
    RubyPropagationDetector,
)
from .llm_proposer import LLMReadingProposer

__all__ = [
    "ChainedDictionary",
    "ExplicitTargetDetector",
    "HomographDetector",
    "HomographRuleDictionary",
    "RareKanjiDetector",
    "RubyPropagationDetector",
    "LLMReadingProposer",
    "LatinTargetDetector",
]
