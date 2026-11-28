"""同梱の読み資源（常用漢字表・同形異音語表）の読み込みと検証（BND-004）。

資源は ``scripts/build_reading_resources.py`` が外部データから生成する。壊れた資源は黙って空に
せず、読み込み時に ``ReadingResourceError`` で止める（誤検出・見逃しを気づかないまま進めない）。
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache

import yaml

from ...resource_loader import packaged_config_text

HOMOGRAPH_KINDS = ("homograph", "numeric_unit")
_KANA = re.compile(r"[ぁ-ゖー]+")
_KANJI_NAME_PREFIXES = ("CJK UNIFIED IDEOGRAPH", "CJK COMPATIBILITY IDEOGRAPH")


class ReadingResourceError(ValueError):
    """同梱の読み資源が壊れている。"""


def is_kanji(char: str) -> bool:
    """漢字（CJK 統合漢字・拡張・互換）と踊り字「々」「〆」「ヶ」を漢字列の一部とみなす。"""

    name = unicodedata.name(char, "")
    return char in "々〆ヶ" or name.startswith(_KANJI_NAME_PREFIXES)


@dataclass(frozen=True, slots=True)
class HomographRule:
    """前後の正規表現が一致すれば読みが決まる規則。"""

    reading: str
    before: re.Pattern[str] | None = None
    after: re.Pattern[str] | None = None

    def matches(self, original: str, start: int, end: int) -> bool:
        if self.before is not None and not self.before.search(original[:start]):
            return False
        if self.after is not None and not self.after.match(original[end:]):
            return False
        return True


@dataclass(frozen=True, slots=True)
class HomographEntry:
    surface: str
    kind: str
    candidates: tuple[str, ...]
    rules: tuple[HomographRule, ...] = ()


@dataclass(frozen=True, slots=True)
class HomographLexicon:
    entries: tuple[HomographEntry, ...]

    def of_kind(self, kind: str) -> tuple[HomographEntry, ...]:
        return tuple(entry for entry in self.entries if entry.kind == kind)


def _fail(source: str, message: str) -> ReadingResourceError:
    return ReadingResourceError(f"invalid reading resource {source}: {message}")


def parse_homographs(text: str, *, source: str = "homographs.yaml") -> HomographLexicon:
    """同形異音語表を厳密に検証して読み込む。"""

    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise _fail(source, f"YAML error: {exc}") from exc
    if not isinstance(raw, dict) or raw.get("schema_version") != 1:
        raise _fail(source, "schema_version 1 is required")
    items = raw.get("entries")
    if not isinstance(items, list) or not items:
        raise _fail(source, "entries must be a non-empty list")
    entries: list[HomographEntry] = []
    seen: set[str] = set()
    for index, item in enumerate(items):
        where = f"entries[{index}]"
        if not isinstance(item, dict):
            raise _fail(source, f"{where} must be a mapping")
        surface, kind, candidates = item.get("surface"), item.get("kind"), item.get("candidates")
        if not isinstance(surface, str) or not surface or not all(map(is_kanji, surface)):
            raise _fail(source, f"{where}.surface must be a kanji string")
        if surface in seen:
            raise _fail(source, f"duplicate surface {surface}")
        seen.add(surface)
        if kind not in HOMOGRAPH_KINDS:
            raise _fail(source, f"{where}.kind must be one of {HOMOGRAPH_KINDS}")
        if (
            not isinstance(candidates, list)
            or len(candidates) < 2
            or not all(isinstance(c, str) and _KANA.fullmatch(c) for c in candidates)
            or len(set(candidates)) != len(candidates)
        ):
            raise _fail(source, f"{where}.candidates must be two or more distinct hiragana")
        rules = []
        for rule_index, rule in enumerate(item.get("rules") or []):
            rule_where = f"{where}.rules[{rule_index}]"
            if not isinstance(rule, dict) or rule.get("reading") not in candidates:
                raise _fail(source, f"{rule_where}.reading must be one of the candidates")
            if not (rule.get("before") or rule.get("after")):
                raise _fail(source, f"{rule_where} needs before or after")
            try:
                before = re.compile(rule["before"]) if rule.get("before") else None
                after = re.compile(rule["after"]) if rule.get("after") else None
            except (re.error, TypeError) as exc:
                raise _fail(source, f"{rule_where} has an invalid pattern: {exc}") from exc
            rules.append(HomographRule(rule["reading"], before, after))
        entries.append(HomographEntry(surface, kind, tuple(candidates), tuple(rules)))
    return HomographLexicon(tuple(entries))


def parse_joyo(text: str, *, source: str = "joyo_kanji.txt") -> frozenset[str]:
    """常用漢字表（1 行 1 字）と ``# alternates:`` 行の通用字形を読み込む。"""

    chars: list[str] = []
    alternates: set[str] = set()
    for line in text.splitlines():
        if line.startswith("# alternates:"):
            for pair in line.removeprefix("# alternates:").split():
                alternate, _, canonical = pair.partition("=")
                if len(alternate) != 1 or len(canonical) != 1:
                    raise _fail(source, f"invalid alternate {pair}")
                alternates.add(alternate)
            continue
        if not line.strip() or line.startswith("#"):
            continue
        if len(line) != 1 or not is_kanji(line):
            raise _fail(source, f"invalid line {line!r}")
        chars.append(line)
    if len(chars) != 2136 or len(set(chars)) != 2136:
        raise _fail(source, f"2136 distinct characters are required, got {len(chars)}")
    return frozenset(chars) | frozenset(alternates)


@lru_cache(maxsize=1)
def packaged_homographs() -> HomographLexicon:
    return parse_homographs(packaged_config_text("homographs.yaml"))


@lru_cache(maxsize=1)
def packaged_joyo() -> frozenset[str]:
    return parse_joyo(packaged_config_text("joyo_kanji.txt"))


__all__ = [
    "HOMOGRAPH_KINDS",
    "HomographEntry",
    "HomographLexicon",
    "HomographRule",
    "ReadingResourceError",
    "is_kanji",
    "packaged_homographs",
    "packaged_joyo",
    "parse_homographs",
    "parse_joyo",
]
