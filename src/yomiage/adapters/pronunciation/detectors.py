"""決定的な問い合わせ候補の検出器と、同形異音語の確定規則（ADR-0004 §5）。"""

from __future__ import annotations

import re

from ...core.pronunciation import ReadingTarget, TargetReason
from ...core.text import ReadingSpan, TextDocument
from .lexicon import HOMOGRAPH_KINDS, HomographLexicon, is_kanji

_LATIN = re.compile(r"[A-Za-z][A-Za-z0-9.+#_/-]*")


class ExplicitTargetDetector:
    """入力・利用者が範囲指定した ``TextDocument.reading_targets``。"""

    reason = TargetReason.EXPLICIT

    def detect(self, document: TextDocument) -> list[ReadingTarget]:
        return [
            ReadingTarget.at(document.original, start, end, (self.reason,))
            for start, end in document.reading_targets
        ]


class LatinTargetDetector:
    """原文中の英字語句（旧 ``analysis.suggest_readings``）。"""

    reason = TargetReason.LATIN

    def detect(self, document: TextDocument) -> list[ReadingTarget]:
        return [
            ReadingTarget.at(document.original, *match.span(), (self.reason,))
            for match in _LATIN.finditer(document.original)
        ]


class HomographDetector:
    """同形異音語表の表層に一致し、確定規則で読みが決まらない出現（§5）。

    前後が漢字の出現（「平仮名」の中の「仮名」、「一日中」など）は複合語として扱い対象にしない。
    """

    def __init__(self, lexicon: HomographLexicon, *, kind: str = "homograph") -> None:
        if kind not in HOMOGRAPH_KINDS:
            raise ValueError(f"unknown homograph kind: {kind}")
        self.reason = TargetReason.HOMOGRAPH if kind == "homograph" else TargetReason.NUMERIC_UNIT
        self.entries = lexicon.of_kind(kind)
        surfaces = sorted({entry.surface for entry in self.entries}, key=len, reverse=True)
        self._pattern = re.compile("|".join(map(re.escape, surfaces))) if surfaces else None
        self._by_surface = {entry.surface: entry for entry in self.entries}

    def detect(self, document: TextDocument) -> list[ReadingTarget]:
        if self._pattern is None:
            return []
        original = document.original
        targets = []
        for start in range(len(original)):
            match = self._pattern.match(original, start)
            if match is None:
                continue
            end = match.end()
            entry = self._by_surface[match.group()]
            if any(rule.matches(original, start, end) for rule in entry.rules):
                continue  # 規則で決まる（HomographRuleDictionary が読みを付ける）
            if (start and is_kanji(original[start - 1])) or (
                end < len(original) and is_kanji(original[end])
            ):
                continue
            targets.append(
                ReadingTarget.at(original, start, end, (self.reason,), candidates=entry.candidates)
            )
        return targets


class RareKanjiDetector:
    """常用漢字表外の字を含む漢字列（最長一致）。probe の無い実行では問い合わせない（§5）。"""

    reason = TargetReason.RARE_KANJI

    def __init__(self, joyo: frozenset[str]) -> None:
        self.joyo = joyo

    def detect(self, document: TextDocument) -> list[ReadingTarget]:
        original = document.original
        targets = []
        start = None
        for index, char in enumerate((*original, "")):
            if char and is_kanji(char):
                if start is None:
                    start = index
                continue
            if start is not None:
                run = original[start:index]
                if any(c not in self.joyo and c not in "々〆ヶ" for c in run):
                    targets.append(ReadingTarget.at(original, start, index, (self.reason,)))
                start = None
        return targets


class RubyPropagationDetector:
    """ルビの付いた表層が、同じ文書でルビ無しに再出現した箇所（§5 ルビの伝播）。

    LLM には問い合わせず、ルビの読みを ``proposer.kind=ruby`` の回答として回答ストアへ記録する。
    自動では適用しない。
    """

    reason = TargetReason.RUBY

    def detect(self, document: TextDocument) -> list[ReadingTarget]:
        original = document.original
        surfaces = {r.surface for r in document.readings if r.origin == "ruby"}
        targets = []
        for surface in sorted(surfaces, key=len, reverse=True):
            for match in re.finditer(re.escape(surface), original):
                start, end = match.span()
                if any(start < r.end and r.start < end for r in document.readings):
                    continue
                targets.append(ReadingTarget.at(original, start, end, (self.reason,)))
        return targets

    @staticmethod
    def ruby_readings(document: TextDocument) -> dict[str, str]:
        """表層ごとのルビの読み。同じ表層に複数の読みがあれば、その表層は伝播しない。"""

        readings: dict[str, set[str]] = {}
        for reading in document.readings:
            if reading.origin == "ruby":
                readings.setdefault(reading.surface, set()).add(reading.reading)
        return {
            surface: next(iter(values)) for surface, values in readings.items() if len(values) == 1
        }


class HomographRuleDictionary:
    """同形異音語表の確定規則（例: 「四月一日」→ついたち）を組み込み辞書として適用する。

    ``builtin:`` の entry id を付けるので、同じ範囲では利用者の辞書・ルビ・明示が優先する。
    """

    def __init__(self, lexicon: HomographLexicon) -> None:
        self.entries = tuple(entry for entry in lexicon.entries if entry.rules)

    def apply(self, document: TextDocument, *, work_key: str | None = None) -> TextDocument:
        original = document.original
        spans = []
        for entry in self.entries:
            for match in re.finditer(re.escape(entry.surface), original):
                start, end = match.span()
                rule = next((r for r in entry.rules if r.matches(original, start, end)), None)
                if rule is None:
                    continue
                spans.append(
                    ReadingSpan(
                        start,
                        end,
                        entry.surface,
                        rule.reading,
                        "common_dictionary",
                        "occurrence",
                        f"builtin:homograph:{entry.surface}",
                        "1",
                    )
                )
        return document.with_readings(spans) if spans else document


class ChainedDictionary:
    """複数の ``ReadingDictionary`` を順に適用する。"""

    def __init__(self, *dictionaries) -> None:
        self.dictionaries = dictionaries

    def apply(self, document: TextDocument, *, work_key: str | None = None) -> TextDocument:
        for dictionary in self.dictionaries:
            document = dictionary.apply(document, work_key=work_key)
        return document
