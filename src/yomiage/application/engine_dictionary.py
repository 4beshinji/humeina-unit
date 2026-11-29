"""確認済み辞書をエンジンのユーザー辞書へ反映する（ADR-0004 §6 の辞書同期）。

エンジンのユーザー辞書はエンジン全体で共有される状態で、他のアプリの読みにも影響する。
そのため明示実行（``yomiage dict sync``）だけから呼び、更新・削除は自分が登録した語
（``state`` に記録した ID）にだけ行う。利用者が GUI で登録した語には触れない。
同期するのは条件（前後）の無い surface 項目だけ。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from ..ports.pronunciation import EngineDictionary

_HIRAGANA = range(ord("ぁ"), ord("ゖ") + 1)


def katakana(reading: str) -> str | None:
    """読みをカタカナにする。かな・長音以外を含む読みはエンジン辞書に登録できないので ``None``。"""

    converted = "".join(chr(ord(c) + 0x60) if ord(c) in _HIRAGANA else c for c in reading)
    if not converted or any(not ("ァ" <= c <= "ヶ" or c in "ーヴ") for c in converted):
        return None
    return converted


@dataclass(frozen=True, slots=True)
class DesiredWord:
    surface: str
    pronunciation: str  # カタカナ
    accent: int | None = None


@dataclass(slots=True)
class SyncPlan:
    """同期で行う操作。``state`` は自分が登録した語の記録（表層 → ID・読み）。"""

    add: list[DesiredWord] = field(default_factory=list)
    update: list[tuple[str, DesiredWord]] = field(default_factory=list)
    delete: list[tuple[str, str]] = field(default_factory=list)  # (ID, 表層)
    unchanged: int = 0
    skipped: list[tuple[str, str]] = field(default_factory=list)  # (表層, 理由)
    #: エンジンから既に消えていた記録（GUI などで削除された）。記録からだけ外す。
    forgotten: list[str] = field(default_factory=list)


def desired_words(entries: Iterable[Any]) -> tuple[list[DesiredWord], list[tuple[str, str]]]:
    """辞書項目（``DictionaryEntry``）から同期する語を選ぶ。後の項目が先の項目より優先する。"""

    words: dict[str, DesiredWord] = {}
    skipped: list[tuple[str, str]] = []
    for entry in entries:
        if entry.before is not None or entry.after is not None:
            skipped.append((entry.surface, "conditional"))
            continue
        pronunciation = katakana(entry.reading)
        if pronunciation is None:
            skipped.append((entry.surface, "not kana"))
            continue
        words[entry.surface] = DesiredWord(entry.surface, pronunciation, entry.accent)
    return list(words.values()), skipped


def plan_sync(
    desired: Iterable[DesiredWord],
    state: Mapping[str, Mapping[str, Any]],
    engine_words: Mapping[str, str],
) -> SyncPlan:
    """``engine_words`` はエンジンの ID → 読み。``state`` に無い ID は操作しない。"""

    plan = SyncPlan()
    wanted = {word.surface: word for word in desired}
    for surface, word in wanted.items():
        record = state.get(surface)
        word_id = str(record.get("id")) if record else None
        if word_id and word_id in engine_words:
            same = engine_words[word_id] == word.pronunciation and record.get("accent") == (
                word.accent
            )
            if same:
                plan.unchanged += 1
            else:
                plan.update.append((word_id, word))
        else:
            if word_id:
                plan.forgotten.append(surface)
            plan.add.append(word)
    for surface, record in state.items():
        if surface in wanted:
            continue
        word_id = str(record.get("id"))
        if word_id in engine_words:
            plan.delete.append((word_id, surface))
        else:
            plan.forgotten.append(surface)
    return plan


async def apply_sync(
    dictionary: EngineDictionary,
    plan: SyncPlan,
    state: Mapping[str, Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    """計画を実行し、新しい記録を返す。途中で失敗したら例外（呼び出し側が途中までを保存する）。

    例外には ``partial_state``（失敗までに登録・更新した ID を含む記録）を付ける。
    """

    new_state = {surface: dict(record) for surface, record in state.items()}
    for surface in plan.forgotten:
        new_state.pop(surface, None)
    try:
        for word in plan.add:
            word_id = await dictionary.add(word.surface, word.pronunciation, word.accent)
            new_state[word.surface] = _record(word_id, word)
        for word_id, word in plan.update:
            await dictionary.update(word_id, word.surface, word.pronunciation, word.accent)
            new_state[word.surface] = _record(word_id, word)
        for word_id, surface in plan.delete:
            await dictionary.delete(word_id)
            new_state.pop(surface, None)
    except Exception as exc:
        exc.partial_state = new_state  # type: ignore[attr-defined]
        raise
    return new_state


def _record(word_id: str, word: DesiredWord) -> dict[str, Any]:
    return {"id": word_id, "pronunciation": word.pronunciation, "accent": word.accent}


__all__ = [
    "DesiredWord",
    "SyncPlan",
    "apply_sync",
    "desired_words",
    "katakana",
    "plan_sync",
]
