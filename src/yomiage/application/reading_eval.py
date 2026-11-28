"""読み補正の provider 比較（ADR-0004 §11 / BND-010）。

正解読み付き fixture の各箇所について、LLM なし（辞書・規則・エンジン）の読みを基準にして、
provider の回答を適用した後の読みが「直した」「壊した」かを数える。fixture の ``engine`` は
LLM なしでエンジンが読んだ読み（``scripts/measure_engine_readings.py`` で測る）。
"""

from __future__ import annotations

import statistics
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from ..core.text import TextDocument

_VOWEL_ROWS = {
    "あ": "あかさたなはまやらわがざだばぱゃ",
    "い": "いきしちにひみりぎじぢびぴ",
    "う": "うくすつぬふむゆるぐずづぶぷゅ",
    "え": "えけせてねへめれげぜでべぺ",
    "お": "おこそとのほもよろをごぞどぼぽょ",
}


def phonetic_key(kana: str) -> str:
    """表記ゆれ（カタカナ・長音記号・「おう/おお/えい」）を吸収した比較用の読み。

    「きょう」「キョー」「きょお」は同じ、「せんせい」「センセー」も同じとみなす。
    判定できない組み合わせは別の読みとして扱う（§4.3）。
    """

    text = "".join(
        chr(ord(char) - 0x60) if "ァ" <= char <= "ヶ" else char
        for char in kana
        if char not in " 　・"
    )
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


@dataclass(frozen=True, slots=True)
class GoldItem:
    document_id: str
    surface: str
    occurrence: int
    start: int
    end: int
    readings: tuple[str, ...]
    engine: str | None = None

    def correct(self, reading: str | None) -> bool:
        return reading is not None and phonetic_key(reading) in {
            phonetic_key(r) for r in self.readings
        }


@dataclass(frozen=True, slots=True)
class EvalDocument:
    id: str
    text: str
    gold: tuple[GoldItem, ...]


def load_eval_fixture(data: Mapping[str, Any]) -> list[EvalDocument]:
    """fixture を検証して読み込む。表層が本文の該当出現と一致しない行は拒否する。"""

    if data.get("schema_version") != 1 or not isinstance(data.get("documents"), list):
        raise ValueError("eval fixture requires schema_version 1 and documents")
    documents = []
    for doc in data["documents"]:
        text, doc_id = doc.get("text"), doc.get("id")
        if not isinstance(text, str) or not isinstance(doc_id, str):
            raise ValueError("each document needs id and text")
        gold = []
        for row in doc.get("gold", []):
            surface, occurrence = row.get("surface"), row.get("occurrence", 1)
            readings = row.get("readings")
            if not isinstance(surface, str) or not surface or type(occurrence) is not int:
                raise ValueError(f"{doc_id}: gold rows need surface and occurrence")
            if not isinstance(readings, list) or not readings:
                raise ValueError(f"{doc_id}: {surface} needs readings")
            start = -1
            for _ in range(occurrence):
                start = text.find(surface, start + 1)
                if start < 0:
                    raise ValueError(
                        f"{doc_id}: {surface} occurrence {occurrence} is not in the text"
                    )
            gold.append(
                GoldItem(
                    doc_id,
                    surface,
                    occurrence,
                    start,
                    start + len(surface),
                    tuple(readings),
                    row.get("engine"),
                )
            )
        documents.append(EvalDocument(doc_id, text, tuple(gold)))
    return documents


@dataclass(slots=True)
class ItemResult:
    item: GoldItem
    detected: bool
    asked: bool
    status: str | None  # resolved / deferred / None（回答なし・未問い合わせ）
    baseline: str | None
    final: str | None


@dataclass(slots=True)
class ProviderReport:
    name: str
    items: list[ItemResult] = field(default_factory=list)
    requests: int = 0
    seconds: list[float] = field(default_factory=list)

    def summary(self) -> dict[str, Any]:
        known = [r for r in self.items if r.baseline is not None]
        asked = [r for r in self.items if r.asked]
        return {
            "provider": self.name,
            "items": len(self.items),
            "recall": _ratio(sum(r.detected for r in self.items), len(self.items)),
            "asked": len(asked),
            "baseline_correct": sum(r.item.correct(r.baseline) for r in known),
            "final_correct": sum(r.item.correct(r.final) for r in self.items),
            "fixed": sum(
                not r.item.correct(r.baseline) and r.item.correct(r.final) for r in known
            ),
            "broken": sum(
                r.item.correct(r.baseline) and not r.item.correct(r.final) for r in known
            ),
            "deferred_rate": _ratio(sum(r.status != "resolved" for r in asked), len(asked)),
            "requests": self.requests,
            "median_seconds": round(statistics.median(self.seconds), 3) if self.seconds else 0.0,
        }


def _ratio(numerator: int, denominator: int) -> float:
    return round(numerator / denominator, 3) if denominator else 0.0


def _reading_at(document: TextDocument, item: GoldItem) -> str | None:
    return next(
        (r.reading for r in document.readings if (r.start, r.end) == (item.start, item.end)),
        None,
    )


class _Recording:
    """proposer をくるんで、回答と物理要求数・所要時間を記録する。"""

    def __init__(self, proposer: Any) -> None:
        self.proposer = proposer
        self.answers: dict[str, str] = {}
        self.asked: set[str] = set()
        self.requests = 0
        self.seconds: list[float] = []

    def identity(self) -> dict:
        return self.proposer.identity()

    async def propose(self, document, targets, *, budget):
        started = time.perf_counter()
        outcome = await self.proposer.propose(document, targets, budget=budget)
        self.seconds.append(time.perf_counter() - started)
        self.requests += outcome.requests
        self.asked.update(target.key for target in targets)
        self.answers.update((a.target_key, a.status) for a in outcome.answers)
        return outcome


async def evaluate(
    name: str,
    documents: Sequence[EvalDocument],
    *,
    baseline_service: Any,
    service: Any,
) -> ProviderReport:
    """``service``（proposer 付き）と ``baseline_service``（proposer なし）で同じ文書を解決する。"""

    recording = _Recording(service.proposer)
    service.proposer = recording
    report = ProviderReport(name)
    try:
        for document in documents:
            baseline = (await baseline_service.resolve(document.text)).document
            prepared = service.dictionary.apply(service.processor.process_document(document.text))
            targets = service.targets(prepared)
            final = (await service.resolve(document.text)).document
            for item in document.gold:
                covering = [t for t in targets if t.start <= item.start and item.end <= t.end]
                exact = next(
                    (t for t in covering if (t.start, t.end) == (item.start, item.end)), None
                )
                base_reading = _reading_at(baseline, item) or item.engine
                report.items.append(
                    ItemResult(
                        item,
                        detected=bool(covering),
                        asked=exact is not None and exact.key in recording.asked,
                        status=recording.answers.get(exact.key) if exact is not None else None,
                        baseline=base_reading,
                        final=_reading_at(final, item) or item.engine,
                    )
                )
    finally:
        service.proposer = recording.proposer
    report.requests = recording.requests
    report.seconds = recording.seconds
    return report


def agreement(reports: Sequence[ProviderReport]) -> dict[str, Any]:
    """複数 proposer が同じ読みを返した割合と、そのときの正答率。"""

    by_item: dict[tuple[str, int, int], list[ItemResult]] = {}
    for report in reports:
        for result in report.items:
            if result.asked and result.status == "resolved":
                key = (result.item.document_id, result.item.start, result.item.end)
                by_item.setdefault(key, []).append(result)
    shared = [rows for rows in by_item.values() if len(rows) == len(reports) > 1]
    agreed = [rows for rows in shared if len({phonetic_key(r.final or "") for r in rows}) == 1]
    return {
        "compared": len(shared),
        "agreed": len(agreed),
        "agreement_rate": _ratio(len(agreed), len(shared)),
        "agreed_accuracy": _ratio(sum(rows[0].item.correct(rows[0].final) for rows in agreed),
                                  len(agreed)),
    }


__all__ = [
    "EvalDocument",
    "GoldItem",
    "ItemResult",
    "ProviderReport",
    "agreement",
    "evaluate",
    "load_eval_fixture",
    "phonetic_key",
]
