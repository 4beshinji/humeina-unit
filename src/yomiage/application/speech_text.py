"""Planの読み指定から合成用本文を生成する共通境界。表示本文は変更しない。"""

from __future__ import annotations

from collections.abc import Collection
from functools import lru_cache

from ..core.models import Utterance
from ..core.text import ReadingSpan, TextDocument
from ..nlp.math_processor import MathProcessor


@lru_cache(maxsize=1)
def _math_processor() -> MathProcessor:
    return MathProcessor()


def render_speech_text(value: Utterance | TextDocument) -> str:
    """位置付き読みの適用後に、既存の数式辞書・規則を一度適用する。"""
    return _math_processor().process_text(value.synthesis_text)


def render_keeping(document: TextDocument, keep: Collection[ReadingSpan]) -> str | None:
    """``keep`` の読みだけ置換せず表層を残した合成用本文（ADR-0004 §4.3）。

    数式処理は本文全体に一度かける規則なので、残す表層の前後で区切って処理した結果が
    全体を処理した ``render_speech_text`` と一致するときだけ使う。一致しなければ ``None``
    （呼び出し側は全置換＝``KANA_SUBSTITUTION`` に戻す）。
    """

    keep = set(keep)
    segments: list[str] = []  # 残す表層で区切った置換済みの区間
    kept: list[tuple[str, str]] = []  # (読み, 表層)
    current: list[str] = []
    pos = 0
    for reading in document.readings:
        indices = [
            i
            for i, (a, b) in enumerate(document.source_map)
            if a < reading.end and reading.start < b
        ]
        if not indices:
            continue
        start, end = indices[0], indices[-1] + 1
        current.append(document.text[pos:start])
        if reading in keep:
            segments.append("".join(current))
            kept.append((reading.reading, document.text[start:end]))
            current = []
        else:
            current.append(reading.reading)
        pos = end
    current.append(document.text[pos:])
    segments.append("".join(current))
    if not kept:
        return render_speech_text(document)
    math = _math_processor().process_text
    pieces = [math(segments[0])]
    for (reading, _), segment in zip(kept, segments[1:]):
        pieces.extend((math(reading), math(segment)))
    if "".join(pieces) != render_speech_text(document):
        return None
    if any(math(surface) != surface for _, surface in kept):
        return None
    out = [pieces[0]]
    for index, (_, surface) in enumerate(kept):
        out.extend((surface, pieces[2 * index + 2]))
    return "".join(out)
