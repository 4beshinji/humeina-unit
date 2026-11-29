"""VOICEVOX の読み probe とユーザー辞書（ADR-0004 §6 / BND-006）。

probe は ``POST /accent_phrases`` の mora 列からエンジンの読みを取り出す。文全体・範囲より前・
範囲より後の 3 つを渡し、文全体の mora 列から前後を除いた部分をその範囲の読みとする（§6.1）。
結果は ``(provider, engine version, surface, 前後の fingerprint)`` で SQLite に cache する。
本文を data 領域に残さないため、前後の文字列そのものは保存しない。
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping, Sequence
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Any

import aiohttp

from ...core.identity import fingerprint
from ...core.pronunciation import sentence_bounds
from ...ports.pronunciation import EngineWord, ProbeError

#: ``(method, path, params) -> JSON``。テストはこれを差し替える。
Transport = Callable[[str, str, Mapping[str, Any]], Awaitable[Any]]


class VoicevoxClient:
    """VOICEVOX ENGINE の HTTP 呼び出し。失敗はすべて ``ProbeError`` にする。"""

    def __init__(
        self,
        url: str = "http://localhost:50021",
        *,
        timeout: float = 10.0,
        transport: Transport | None = None,
    ) -> None:
        self.url = url.rstrip("/")
        self.timeout = timeout
        self._transport = transport

    @asynccontextmanager
    async def session(self) -> AsyncIterator[Transport]:
        """一連の要求で 1 つの HTTP session を共有する。"""

        if self._transport is not None:
            yield self._transport
            return
        timeout = aiohttp.ClientTimeout(total=self.timeout)
        async with aiohttp.ClientSession(timeout=timeout) as http:

            async def call(method: str, path: str, params: Mapping[str, Any]) -> Any:
                try:
                    async with http.request(
                        method, f"{self.url}{path}", params=dict(params)
                    ) as response:
                        if response.status >= 400:
                            raise ProbeError(f"VOICEVOX {path} returned HTTP {response.status}")
                        if response.status == 204:
                            return None
                        return await response.json(content_type=None)
                except ProbeError:
                    raise
                except Exception as exc:  # 接続・timeout・JSON の失敗
                    raise ProbeError(f"VOICEVOX {path} failed: {type(exc).__name__}") from exc

            yield call


class ProbeCache:
    """probe 結果の SQLite cache。読みが取り出せなかった範囲も空文字で記録する。"""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path).expanduser()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, isolation_level=None, timeout=5)
        try:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute(
                "CREATE TABLE IF NOT EXISTS engine_readings ("
                "provider TEXT NOT NULL, version TEXT NOT NULL, surface TEXT NOT NULL, "
                "context TEXT NOT NULL, reading TEXT NOT NULL, "
                "PRIMARY KEY (provider, version, surface, context))"
            )
            yield connection
        finally:
            connection.close()

    def get(self, keys: Sequence[tuple[str, str, str, str]]) -> dict[tuple, str]:
        if not keys or not self.path.exists():
            return {}
        found: dict[tuple, str] = {}
        with self._connect() as connection:
            for key in dict.fromkeys(keys):
                row = connection.execute(
                    "SELECT reading FROM engine_readings WHERE provider = ? AND version = ? "
                    "AND surface = ? AND context = ?",
                    key,
                ).fetchone()
                if row is not None:
                    found[key] = row[0]
        return found

    def put(self, values: Mapping[tuple[str, str, str, str], str]) -> None:
        if not values:
            return
        with self._connect() as connection:
            connection.executemany(
                "INSERT OR REPLACE INTO engine_readings VALUES (?, ?, ?, ?, ?)",
                [(*key, reading) for key, reading in values.items()],
            )


async def _moras(call: Transport, text: str, speaker: int, memo: dict[str, str]) -> str:
    if not text:
        return ""
    if text not in memo:
        phrases = await call("POST", "/accent_phrases", {"text": text, "speaker": speaker})
        try:
            memo[text] = "".join(
                str(mora["text"]) for phrase in phrases for mora in phrase["moras"]
            )
        except (KeyError, TypeError) as exc:
            raise ProbeError("VOICEVOX /accent_phrases returned an unexpected shape") from exc
    return memo[text]


class VoicevoxReadingProbe:
    """``ports.pronunciation.ReadingProbe`` の VOICEVOX 実装。"""

    def __init__(
        self,
        client: VoicevoxClient,
        cache: ProbeCache,
        *,
        speaker: int = 1,
        provider: str = "voicevox",
    ) -> None:
        self.client = client
        self.cache = cache
        self.speaker = speaker
        self.provider = provider
        self._version: str | None = None
        self._version_failed_at: float | None = None

    #: エンジンに繋がらなかった後、版の再取得を控える秒数（合成の各発話で待たないため）。
    RETRY_AFTER = 60.0

    async def _engine_version(self, call: Transport) -> str:
        if self._version is not None:
            return self._version
        failed = self._version_failed_at
        if failed is not None and time.monotonic() - failed < self.RETRY_AFTER:
            raise ProbeError("VOICEVOX is unavailable (recent failure)")
        try:
            version = await call("GET", "/version", {})
        except ProbeError:
            self._version_failed_at = time.monotonic()
            raise
        if not isinstance(version, str) or not version:
            raise ProbeError("VOICEVOX /version returned an unexpected value")
        self._version = version
        return version

    async def readings(
        self,
        text: str,
        spans: Sequence[tuple[int, int]],
        *,
        cached_only: bool = False,
    ) -> dict[tuple[int, int], str | None]:
        if not spans:
            return {}
        async with self.client.session() as call:
            version = await self._engine_version(call)
            keys: dict[tuple[int, int], tuple[str, str, str, str]] = {}
            bounds: dict[tuple[int, int], tuple[int, int]] = {}
            for start, end in spans:
                head, tail = sentence_bounds(text, start, end)
                bounds[(start, end)] = (head, tail)
                context = fingerprint((text[head:start], text[end:tail]))
                keys[(start, end)] = (self.provider, version, text[start:end], context)
            cached = self.cache.get(list(keys.values()))
            if cached_only:
                return {span: cached.get(key) or None for span, key in keys.items()}
            memo: dict[str, str] = {}
            measured: dict[tuple[str, str, str, str], str] = {}
            for span, key in keys.items():
                if key in cached or key in measured:
                    continue
                (start, end), (head, tail) = span, bounds[span]
                whole = await _moras(call, text[head:tail], self.speaker, memo)
                before = await _moras(call, text[head:start], self.speaker, memo)
                after = await _moras(call, text[end:tail], self.speaker, memo)
                aligned = (
                    whole.startswith(before)
                    and whole.endswith(after)
                    and len(whole) > len(before) + len(after)
                )
                measured[key] = whole[len(before) : len(whole) - len(after)] if aligned else ""
            self.cache.put(measured)
            values = {**cached, **measured}
            return {span: values.get(key) or None for span, key in keys.items()}


class VoicevoxDictionary:
    """``ports.pronunciation.EngineDictionary`` の VOICEVOX 実装（``/user_dict*``）。

    登録は既定の優先度 5。それより上げると複合語の読みまで変わる（§6.1 の実測）。
    """

    def __init__(self, client: VoicevoxClient, *, provider: str = "voicevox") -> None:
        self.client = client
        self.provider = provider

    async def words(self) -> list[EngineWord]:
        async with self.client.session() as call:
            data = await call("GET", "/user_dict", {})
        if not isinstance(data, Mapping):
            raise ProbeError("VOICEVOX /user_dict returned an unexpected value")
        return [
            EngineWord(
                str(word_id), str(word.get("surface", "")), str(word.get("pronunciation", ""))
            )
            for word_id, word in data.items()
            if isinstance(word, Mapping)
        ]

    async def _params(
        self, call: Transport, surface: str, pronunciation: str, accent: int | None
    ) -> dict:
        if accent is None:
            # 辞書にアクセントが無ければ、エンジン自身がその読みに付けるものを使う。
            phrases = await call(
                "POST", "/accent_phrases", {"text": pronunciation, "speaker": 1}
            )
            accent = 0
            if isinstance(phrases, list) and len(phrases) == 1 and isinstance(
                phrases[0], Mapping
            ):
                value = phrases[0].get("accent")
                accent = value if isinstance(value, int) and value >= 0 else 0
        return {"surface": surface, "pronunciation": pronunciation, "accent_type": accent}

    async def add(self, surface: str, pronunciation: str, accent: int | None = None) -> str:
        async with self.client.session() as call:
            params = await self._params(call, surface, pronunciation, accent)
            word_id = await call("POST", "/user_dict_word", params)
        if not isinstance(word_id, str) or not word_id:
            raise ProbeError("VOICEVOX /user_dict_word returned no word id")
        return word_id

    async def update(
        self, word_id: str, surface: str, pronunciation: str, accent: int | None = None
    ) -> None:
        async with self.client.session() as call:
            params = await self._params(call, surface, pronunciation, accent)
            await call("PUT", f"/user_dict_word/{word_id}", params)

    async def delete(self, word_id: str) -> None:
        async with self.client.session() as call:
            await call("DELETE", f"/user_dict_word/{word_id}", {})


def voicevox_client(config: Any) -> VoicevoxClient:
    """設定の ``voicevox.url``（raw dict・型付き ``Settings`` のどちらでも）から client を作る。"""

    from ...config import get_tts_config

    section = get_tts_config(config if config is not None else {}, "voicevox") or {}
    return VoicevoxClient(str(section.get("url") or "http://localhost:50021"))


def build_reading_probes(
    config: Any,
    *,
    store_dir: Path,
    providers: Sequence[str] = ("voicevox",),
) -> dict[str, VoicevoxReadingProbe]:
    """probe を持つ provider（現在は VOICEVOX）の probe を作る。接続はまだ行わない。"""

    if "voicevox" not in providers:
        return {}
    return {
        "voicevox": VoicevoxReadingProbe(
            voicevox_client(config), ProbeCache(store_dir / "engine_readings.sqlite3")
        )
    }


__all__ = [
    "ProbeCache",
    "VoicevoxClient",
    "VoicevoxDictionary",
    "VoicevoxReadingProbe",
    "build_reading_probes",
    "voicevox_client",
]
