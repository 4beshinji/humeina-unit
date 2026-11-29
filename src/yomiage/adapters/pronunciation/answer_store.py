"""読み回答ストアの SQLite 実装（ADR-0004 §3.3）。

読み上げ・batch・``serve`` の並行ジョブが同じ作品へ同時に書くため、YAML の読み書き戻しではなく
SQLite の UPSERT で記録する。接続と migration の作法は ``adapters/persistence/sqlite.py`` に合わせ、
呼び出しごとに接続を開いて閉じる（プロセスをまたいだ並行書き込みと、資源の取り残しを避ける）。

本文保護: LLM へ渡した 32 文字文脈は保存しない。保存するのは表層と前後最大 8 文字だけ。
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from ...core.pronunciation import ReadingAnswer, ReadingTarget
from ...ports.pronunciation import DECISIONS, Decision, StoredAnswer

SCHEMA_VERSION = 1
_COLUMNS = (
    "work_key, target_key, proposer_key, surface, scope, before, after, reasons, status, "
    "reading, proposer, decision, occurrences, first_seen, last_seen, promoted_to"
)


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


class SQLiteAnswerStore:
    """``(work_key, target_key, proposer_key)`` を主キーにした回答ストア。"""

    def __init__(self, path: str | Path, *, busy_timeout_ms: int = 5000) -> None:
        if isinstance(busy_timeout_ms, bool) or busy_timeout_ms < 0:
            raise ValueError("busy_timeout_ms must be non-negative")
        self.path = Path(path).expanduser().resolve()
        self.busy_timeout_ms = busy_timeout_ms
        self._migrated = False

    @contextmanager
    def _connect(self, *, create: bool) -> Iterator[sqlite3.Connection | None]:
        if not create and not self.path.exists():
            yield None
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(
            self.path, isolation_level=None, timeout=self.busy_timeout_ms / 1000
        )
        try:
            connection.row_factory = sqlite3.Row
            connection.execute(f"PRAGMA busy_timeout = {int(self.busy_timeout_ms)}")
            connection.execute("PRAGMA journal_mode = WAL")
            if not self._migrated:
                self._migrate(connection)
                self._migrated = True
            yield connection
        finally:
            connection.close()

    @staticmethod
    def _migrate(connection: sqlite3.Connection) -> None:
        connection.execute("BEGIN IMMEDIATE")
        try:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS schema_metadata "
                "(name TEXT PRIMARY KEY, version INTEGER NOT NULL)"
            )
            row = connection.execute(
                "SELECT version FROM schema_metadata WHERE name = 'reading_answers'"
            ).fetchone()
            if row is not None and int(row["version"]) > SCHEMA_VERSION:
                raise RuntimeError(f"unsupported reading answer schema: {row['version']}")
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS reading_answers (
                    work_key TEXT NOT NULL,
                    target_key TEXT NOT NULL,
                    proposer_key TEXT NOT NULL,
                    surface TEXT NOT NULL,
                    scope TEXT NOT NULL,
                    before TEXT NOT NULL,
                    after TEXT NOT NULL,
                    reasons TEXT NOT NULL,
                    status TEXT NOT NULL,
                    reading TEXT,
                    proposer TEXT NOT NULL,
                    decision TEXT NOT NULL DEFAULT 'pending',
                    occurrences INTEGER NOT NULL,
                    first_seen TEXT NOT NULL,
                    last_seen TEXT NOT NULL,
                    promoted_to TEXT,
                    PRIMARY KEY (work_key, target_key, proposer_key)
                )
                """
            )
            connection.execute(
                "INSERT OR IGNORE INTO schema_metadata (name, version) "
                "VALUES ('reading_answers', ?)",
                (SCHEMA_VERSION,),
            )
            connection.execute("COMMIT")
        except BaseException:
            connection.execute("ROLLBACK")
            raise

    @staticmethod
    def _row(row: sqlite3.Row) -> StoredAnswer:
        return StoredAnswer(
            work_key=row["work_key"],
            target_key=row["target_key"],
            proposer_key=row["proposer_key"],
            surface=row["surface"],
            scope=row["scope"],
            before=row["before"],
            after=row["after"],
            reasons=tuple(json.loads(row["reasons"])),
            status=row["status"],
            reading=row["reading"],
            proposer=json.loads(row["proposer"]),
            decision=row["decision"],
            occurrences=int(row["occurrences"]),
            first_seen=row["first_seen"],
            last_seen=row["last_seen"],
            promoted_to=row["promoted_to"],
        )

    def lookup(self, work_key: str, keys: Sequence[str]) -> dict[str, list[StoredAnswer]]:
        keys = list(dict.fromkeys(keys))
        result: dict[str, list[StoredAnswer]] = {}
        if not keys:
            return result
        with self._connect(create=False) as connection:
            if connection is None:
                return result
            for start in range(0, len(keys), 500):
                chunk = keys[start : start + 500]
                rows = connection.execute(
                    f"SELECT {_COLUMNS} FROM reading_answers WHERE work_key = ? "
                    f"AND target_key IN ({', '.join('?' * len(chunk))}) "
                    "ORDER BY target_key, proposer_key",
                    (work_key, *chunk),
                ).fetchall()
                for row in rows:
                    result.setdefault(row["target_key"], []).append(self._row(row))
        return result

    def record(
        self,
        work_key: str,
        targets: Sequence[ReadingTarget],
        answers: Sequence[ReadingAnswer],
        *,
        proposer_key: str,
    ) -> None:
        """回答を UPSERT する。既存行の decision は保ち、件数と最終観測時刻を更新する。"""

        by_key: dict[str, ReadingTarget] = {}
        occurrences: dict[str, int] = {}
        for target in targets:
            by_key.setdefault(target.key, target)
            occurrences[target.key] = occurrences.get(target.key, 0) + 1
        now = _now()
        rows = []
        for answer in answers:
            target = by_key.get(answer.target_key)
            if target is None:
                raise ValueError("answer does not belong to the recorded targets")
            rows.append(
                (
                    work_key,
                    target.key,
                    proposer_key,
                    target.surface,
                    target.scope,
                    target.before,
                    target.after,
                    json.dumps(sorted(str(reason) for reason in target.reasons)),
                    answer.status,
                    answer.reading,
                    json.dumps(dict(answer.proposer), sort_keys=True, ensure_ascii=False),
                    occurrences[target.key],
                    now,
                    now,
                )
            )
        if not rows:
            return
        with self._connect(create=True) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                connection.executemany(
                    """
                    INSERT INTO reading_answers (
                        work_key, target_key, proposer_key, surface, scope, before, after,
                        reasons, status, reading, proposer, occurrences, first_seen, last_seen
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (work_key, target_key, proposer_key) DO UPDATE SET
                        occurrences = reading_answers.occurrences + excluded.occurrences,
                        last_seen = excluded.last_seen,
                        status = CASE WHEN reading_answers.decision = 'pending'
                            THEN excluded.status ELSE reading_answers.status END,
                        reading = CASE WHEN reading_answers.decision = 'pending'
                            THEN excluded.reading ELSE reading_answers.reading END
                    """,
                    rows,
                )
                connection.execute("COMMIT")
            except BaseException:
                connection.execute("ROLLBACK")
                raise

    def decide(
        self,
        work_key: str,
        keys: Sequence[str],
        decision: Decision,
        *,
        proposer_key: str | None = None,
    ) -> int:
        """回答の採否を変える。``deferred``（読みの無い回答）は承認できない。"""

        if decision not in DECISIONS:
            raise ValueError(f"unknown decision: {decision}")
        keys = list(dict.fromkeys(keys))
        if not keys:
            return 0
        with self._connect(create=False) as connection:
            if connection is None:
                return 0
            clause = f"work_key = ? AND target_key IN ({', '.join('?' * len(keys))})"
            params: list[str] = [work_key, *keys]
            if proposer_key is not None:
                clause += " AND proposer_key = ?"
                params.append(proposer_key)
            if decision == "accepted":
                clause += " AND status = 'resolved'"
            connection.execute("BEGIN IMMEDIATE")
            try:
                cursor = connection.execute(
                    f"UPDATE reading_answers SET decision = ? WHERE {clause}",
                    (decision, *params),
                )
                connection.execute("COMMIT")
            except BaseException:
                connection.execute("ROLLBACK")
                raise
            return int(cursor.rowcount)

    def mark_promoted(
        self, work_key: str, rows: Sequence[tuple[str, str]], destination: str
    ) -> None:
        """``(target_key, proposer_key)`` の行を辞書へ昇格済みとして記録する。"""

        if not rows:
            return
        with self._connect(create=True) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                connection.executemany(
                    "UPDATE reading_answers SET promoted_to = ? "
                    "WHERE work_key = ? AND target_key = ? AND proposer_key = ?",
                    [(destination, work_key, key, proposer) for key, proposer in rows],
                )
                connection.execute("COMMIT")
            except BaseException:
                connection.execute("ROLLBACK")
                raise

    def answers(self, work_key: str) -> list[StoredAnswer]:
        with self._connect(create=False) as connection:
            if connection is None:
                return []
            rows = connection.execute(
                f"SELECT {_COLUMNS} FROM reading_answers WHERE work_key = ? "
                "ORDER BY surface, target_key, proposer_key",
                (work_key,),
            ).fetchall()
        return [self._row(row) for row in rows]

    def work_keys(self) -> list[str]:
        with self._connect(create=False) as connection:
            if connection is None:
                return []
            rows = connection.execute(
                "SELECT DISTINCT work_key FROM reading_answers ORDER BY work_key"
            ).fetchall()
        return [row["work_key"] for row in rows]


__all__ = ["SQLiteAnswerStore"]
