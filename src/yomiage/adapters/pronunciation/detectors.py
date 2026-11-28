"""決定的な問い合わせ候補の検出器。BND-004 で同形異音語・数字単位・難読漢字を追加する。"""

from __future__ import annotations

import re

from ...core.pronunciation import ReadingTarget, TargetReason
from ...core.text import TextDocument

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
