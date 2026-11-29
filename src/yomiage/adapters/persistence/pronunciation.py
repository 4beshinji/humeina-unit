"""確認済みの共通・作品辞書（YAML、schema_version 2）。単一更新元向け。

人が直接編集する資産なので YAML のまま保存する。v1 ファイルも読み込め、書き込みは v2。
未確認の LLM 回答は回答ストア（``adapters.pronunciation.answer_store``）が持つ。
"""

from __future__ import annotations

import os
import re
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path

import yaml

from ...core.text import ReadingSpan, TextDocument

SCHEMA_VERSION = 2
SUPPORTED_SCHEMA_VERSIONS = frozenset({1, 2})
DICTIONARY_ORIGINS = frozenset({"manual", "proposal"})


@dataclass(frozen=True)
class DictionaryEntry:
    id: str
    surface: str
    reading: str
    version: str = "1"
    before: str | None = None
    after: str | None = None
    #: 任意のアクセント位置。エンジン辞書同期で使う。人が入力したときだけ持つ（v2）。
    accent: int | None = None
    #: ``manual``（人が書いた）/ ``proposal``（回答ストアから昇格した）。監査用（v2）。
    origin: str = "manual"

    def __post_init__(self) -> None:
        for name in ("id", "surface", "reading", "version"):
            if not isinstance(getattr(self, name), str) or not getattr(self, name).strip():
                raise ValueError(f"dictionary {name} must be a non-empty string")
        for name in ("before", "after"):
            if getattr(self, name) is not None and not isinstance(getattr(self, name), str):
                raise ValueError(f"dictionary {name} must be a literal string")
        if self.accent is not None and (type(self.accent) is not int or self.accent < 0):
            raise ValueError("dictionary accent must be a non-negative integer")
        if self.origin not in DICTIONARY_ORIGINS:
            raise ValueError(f"unknown dictionary origin: {self.origin}")


class PronunciationDictionary:
    """大小文字と前後のリテラル条件を区別する。LLM候補は読み込まない。"""

    def __init__(
        self,
        common: Path | str | None = None,
        work: Path | str | None = None,
        *,
        work_dir: Path | str | None = None,
    ):
        self.paths = [(Path(p), scope) for p, scope in ((common, "common"), (work, "work")) if p]
        #: 作品辞書を明示しないとき、``work_key`` ごとの作品辞書を置くディレクトリ。
        self.work_dir = Path(work_dir) if work_dir is not None and work is None else None

    def work_path(self, work_key: str) -> Path | None:
        """``work_key`` の既定の作品辞書パス（明示の作品辞書があれば ``None``）。"""

        if self.work_dir is None:
            return None
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", work_key) or work_key.startswith("."):
            raise ValueError("work key must be a safe file name")
        return self.work_dir / f"{work_key}.yaml"

    @staticmethod
    def load(path: Path) -> tuple[DictionaryEntry, ...]:
        if not path.exists():
            return ()
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or raw.get("schema_version") not in SUPPORTED_SCHEMA_VERSIONS:
            raise ValueError(f"invalid pronunciation dictionary: {path}")
        if raw.get("status", "confirmed") != "confirmed":
            raise ValueError("unconfirmed proposals cannot be used as a dictionary")
        entries = tuple(DictionaryEntry(**entry) for entry in raw.get("entries", []))
        if len({e.id for e in entries}) != len(entries):
            raise ValueError("duplicate dictionary entry id")
        return entries

    @staticmethod
    def save(path: Path, entries: list[DictionaryEntry], *, confirmed: bool = True) -> None:
        # 書き込み前に全件検証する。既存ファイルはatomic replaceまで変更しない。
        entries = [DictionaryEntry(**asdict(entry)) for entry in entries]
        if len({e.id for e in entries}) != len(entries):
            raise ValueError("duplicate dictionary entry id")
        payload = {
            "schema_version": SCHEMA_VERSION,
            "status": "confirmed" if confirmed else "proposed",
            "entries": [asdict(entry) for entry in entries],
        }
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                yaml.safe_dump(payload, stream, allow_unicode=True, sort_keys=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            Path(temporary).unlink(missing_ok=True)

    @classmethod
    def append(cls, path: Path, entries: list[DictionaryEntry]) -> None:
        """確認済み辞書へ追記する。id 重複・未確認ファイルなら何も書き換えずに拒否する。"""

        path = Path(path)
        existing = cls.load(path)  # 未確認・壊れたファイルはここで ValueError
        known = {entry.id for entry in existing}
        duplicated = sorted(known.intersection(entry.id for entry in entries))
        if duplicated or len({entry.id for entry in entries}) != len(entries):
            raise ValueError(f"duplicate dictionary entry id: {', '.join(duplicated) or 'new'}")
        cls.save(path, [*existing, *entries])

    def apply(self, document: TextDocument, *, work_key: str | None = None) -> TextDocument:
        candidates: list[ReadingSpan] = []
        paths = list(self.paths)
        work_path = self.work_path(work_key) if work_key else None
        if work_path is not None:
            paths.append((work_path, "work"))
        for path, scope in paths:
            for entry in self.load(path):
                for match in re.finditer(re.escape(entry.surface), document.original):
                    a, b = match.span()
                    if entry.before is not None and not document.original[:a].endswith(
                        entry.before
                    ):
                        continue
                    if entry.after is not None and not document.original[b:].startswith(
                        entry.after
                    ):
                        continue
                    # 英字単語の部分一致で別単語を壊さない。
                    if re.fullmatch(r"[A-Za-z0-9_]+", entry.surface):
                        if (a and re.match(r"[A-Za-z0-9_]", document.original[a - 1])) or (
                            b < len(document.original)
                            and re.match(r"[A-Za-z0-9_]", document.original[b])
                        ):
                            continue
                    candidates.append(
                        ReadingSpan(
                            a,
                            b,
                            entry.surface,
                            entry.reading,
                            f"{scope}_dictionary",
                            scope,
                            entry.id,
                            entry.version,
                        )
                    )
        return document.with_readings(candidates)
