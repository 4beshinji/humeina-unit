"""読み補正（Pronunciation）の値型（ADR-0004 §3.1）。

外部依存を持たない。``ReadingTarget`` は「LLM などに読みを問い合わせる箇所」、
``ReadingAnswer`` は proposer の回答。確定した読みは既存の ``ReadingSpan`` として文書に載せる。
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import Literal

from .identity import fingerprint

#: 再利用キーと保存に使う前後文脈の最大長。LLM へ渡す文脈（32 文字）はキーに含めない。
KEY_CONTEXT_CHARS = 8

TargetScope = Literal["occurrence", "surface"]
AnswerStatus = Literal["resolved", "deferred"]


class TargetReason(StrEnum):
    """問い合わせ対象になった理由。"""

    EXPLICIT = "explicit"  # 利用者・入力が範囲指定した（TextDocument.reading_targets）
    LATIN = "latin"  # 英字語句
    HOMOGRAPH = "homograph"  # 同形異音語で、確定規則で決まらない
    NUMERIC_UNIT = "numeric_unit"  # 数字＋助数詞・単位で、規則で決まらない
    RARE_KANJI = "rare_kanji"  # 常用漢字外を含む漢字列
    ENGINE_MISMATCH = "engine_mismatch"  # エンジンの読みが確定済みの読みと食い違う
    RUBY = "ruby"  # ルビの付いた表層がルビ無しで再出現した（LLM には聞かず、確認対象にする）


#: 問い合わせ対象を上限で切るときの優先順（小さいほど優先。§5）。
REASON_PRIORITY = {
    TargetReason.EXPLICIT: 0,
    TargetReason.ENGINE_MISMATCH: 1,
    TargetReason.HOMOGRAPH: 2,
    TargetReason.NUMERIC_UNIT: 3,
    TargetReason.RARE_KANJI: 4,
    TargetReason.LATIN: 5,
    TargetReason.RUBY: 6,
}

#: 出現ごとに読みが変わり得る理由。これらを含む target は occurrence scope になる。
OCCURRENCE_REASONS = frozenset(
    {TargetReason.EXPLICIT, TargetReason.HOMOGRAPH, TargetReason.NUMERIC_UNIT}
)


@dataclass(frozen=True, slots=True)
class ReadingTarget:
    """読みを問い合わせる原文上の一出現。座標は ``ReadingSpan`` と同じ原文座標。"""

    key: str
    start: int
    end: int
    surface: str
    reasons: frozenset[TargetReason]
    scope: TargetScope
    before: str = ""
    after: str = ""
    candidates: tuple[str, ...] = ()
    engine_reading: str | None = None

    def __post_init__(self) -> None:
        if (
            type(self.start) is not int
            or type(self.end) is not int
            or not 0 <= self.start < self.end
        ):
            raise ValueError("invalid reading target range")
        if not self.surface or not self.reasons:
            raise ValueError("reading target requires a surface and at least one reason")
        if self.scope not in ("occurrence", "surface"):
            raise ValueError(f"unknown reading target scope: {self.scope}")

    @classmethod
    def at(
        cls,
        original: str,
        start: int,
        end: int,
        reasons: Iterable[TargetReason],
        *,
        candidates: Iterable[str] = (),
    ) -> ReadingTarget:
        """原文の範囲から target を作る。scope と再利用キーは理由から決まる。"""

        reason_set = frozenset(TargetReason(reason) for reason in reasons)
        surface = original[start:end]
        scope: TargetScope = "occurrence" if reason_set & OCCURRENCE_REASONS else "surface"
        if scope == "occurrence":
            before = original[max(0, start - KEY_CONTEXT_CHARS) : start]
            after = original[end : end + KEY_CONTEXT_CHARS]
        else:
            before = after = ""
        return cls(
            key=target_key(surface, scope, before, after),
            start=start,
            end=end,
            surface=surface,
            reasons=reason_set,
            scope=scope,
            before=before,
            after=after,
            candidates=tuple(dict.fromkeys(candidates)),
        )

    def merged(self, other: ReadingTarget) -> ReadingTarget:
        """同じ範囲に別の検出器が付けた理由を統合する。"""

        if (self.start, self.end) != (other.start, other.end):
            raise ValueError("only targets with the same range can be merged")
        reasons = self.reasons | other.reasons
        scope: TargetScope = "occurrence" if reasons & OCCURRENCE_REASONS else "surface"
        before, after = (self.before or other.before, self.after or other.after)
        if scope == "surface":
            before = after = ""
        return ReadingTarget(
            key=target_key(self.surface, scope, before, after),
            start=self.start,
            end=self.end,
            surface=self.surface,
            reasons=reasons,
            scope=scope,
            before=before,
            after=after,
            candidates=tuple(dict.fromkeys((*self.candidates, *other.candidates))),
            engine_reading=self.engine_reading or other.engine_reading,
        )


def target_key(surface: str, scope: TargetScope, before: str = "", after: str = "") -> str:
    """同じ回答を共有する出現の再利用キー（§3.1）。"""

    if scope == "surface":
        return "s:" + fingerprint(surface)
    return "o:" + fingerprint((surface, before, after))


@dataclass(frozen=True, slots=True)
class ReadingAnswer:
    """proposer の回答。``resolved`` のときだけ読みを持つ。"""

    target_key: str
    status: AnswerStatus
    reading: str | None = None
    proposer: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.status not in ("resolved", "deferred"):
            raise ValueError(f"unknown reading answer status: {self.status}")
        if self.status == "resolved" and not (self.reading and self.reading.strip()):
            raise ValueError("resolved answer requires a reading")
        if self.status == "deferred" and self.reading is not None:
            raise ValueError("deferred answer must not carry a reading")
        object.__setattr__(self, "proposer", MappingProxyType(dict(self.proposer)))


# --- エンジンの読みとの照合（§4.3 / §6.1） ----------------------------------------------------

_VOWEL_ROWS = {
    "あ": "あかさたなはまやらわがざだばぱゃ",
    "い": "いきしちにひみりぎじぢびぴ",
    "う": "うくすつぬふむゆるぐずづぶぷゅ",
    "え": "えけせてねへめれげぜでべぺ",
    "お": "おこそとのほもよろをごぞどぼぽょ",
}
#: エンジンが出さない表記をエンジンの表記へ寄せる（§6.1 の実測）。
_ENGINE_SPELLING = str.maketrans({"ぢ": "じ", "づ": "ず", "ゔ": "ぶ"})
_V_SYLLABLES = {"ぶぁ": "ば", "ぶぃ": "び", "ぶぇ": "べ", "ぶぉ": "ぼ"}


def kana_key(kana: str) -> str:
    """表記ゆれを吸収した比較用の読み（§6.1）。判定できない組み合わせは別の読みのまま。

    カタカナはひらがなに、「きょう」「キョー」「きょお」、「せんせい」「センセー」は同じに、
    「ぢ」「づ」「ヴ」はエンジンの表記（じ・ず・バ行）にそろえる。
    """

    text = "".join(
        chr(ord(char) - 0x60) if "ァ" <= char <= "ヶ" else char
        for char in kana
        if char not in " 　・"
    ).translate(_ENGINE_SPELLING)
    for spelled, engine in _V_SYLLABLES.items():
        text = text.replace(spelled, engine)
    result: list[str] = []
    last_vowel = ""
    for char in text:
        long = char == "ー" or (
            (char == "う" and last_vowel in ("う", "お"))
            or (char == "お" and last_vowel == "お")
            or (char in ("い", "え") and last_vowel == "え")
        )
        if long and last_vowel:
            result.append("ー")
            continue
        result.append(char)
        last_vowel = next((v for v, row in _VOWEL_ROWS.items() if char in row), "")
    return "".join(result)


_KANJI_NAME_PREFIXES = ("CJK UNIFIED IDEOGRAPH", "CJK COMPATIBILITY IDEOGRAPH")


def is_kanji(char: str) -> bool:
    """漢字（CJK 統合漢字・拡張・互換）と踊り字「々」「〆」「ヶ」を漢字列の一部とみなす。"""

    name = unicodedata.name(char, "")
    return char in "々〆ヶ" or name.startswith(_KANJI_NAME_PREFIXES)


#: probe と合成時の照合で共通に使う文の区切り。句点に加えてかぎ括弧でも区切る（§6.1）。
_SENTENCE_BOUNDARY = re.compile(r"[。！？!?\n「」『』]")


def sentence_bounds(text: str, start: int, end: int) -> tuple[int, int]:
    """``text[start:end]`` を含む文の範囲。区切り文字は文に含めない。"""

    head = max((m.end() for m in _SENTENCE_BOUNDARY.finditer(text, 0, start)), default=0)
    match = _SENTENCE_BOUNDARY.search(text, end)
    return head, match.start() if match else len(text)


__all__ = [
    "KEY_CONTEXT_CHARS",
    "OCCURRENCE_REASONS",
    "REASON_PRIORITY",
    "AnswerStatus",
    "ReadingAnswer",
    "ReadingTarget",
    "TargetReason",
    "TargetScope",
    "is_kanji",
    "kana_key",
    "sentence_bounds",
    "target_key",
]
