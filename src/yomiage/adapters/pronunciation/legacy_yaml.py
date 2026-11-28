"""旧 ``analysis.reading_proposals`` の未確認 YAML へ回答を書き出す互換 recorder。

BND-002 で設定を廃止し、BND-005 の回答ストア（SQLite）へ置き換える。それまでは
現行どおり実行ごとに上書きする（他の実行の回答とは統合しない）。
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from ...core.identity import fingerprint
from ...core.pronunciation import ReadingAnswer, ReadingTarget
from ...core.text import TextDocument
from ..persistence.pronunciation import DictionaryEntry, PronunciationDictionary

_LEGACY_CONTEXT_CHARS = 32


class LegacyProposalFile:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def record(
        self,
        document: TextDocument,
        targets: Sequence[ReadingTarget],
        answers: Sequence[ReadingAnswer],
    ) -> None:
        resolved = {a.target_key: a.reading for a in answers if a.status == "resolved"}
        entries = [
            DictionaryEntry(
                "proposal:" + fingerprint((t.start, t.end, resolved[t.key])),
                t.surface,
                resolved[t.key],
                before=document.original[max(0, t.start - _LEGACY_CONTEXT_CHARS) : t.start],
                after=document.original[t.end : t.end + _LEGACY_CONTEXT_CHARS],
            )
            for t in targets
            if t.key in resolved
        ]
        if entries:
            PronunciationDictionary.save(self.path, entries, confirmed=False)
