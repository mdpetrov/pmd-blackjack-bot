"""Disposable SQLite storage exclusively for reusable estimation results."""

import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from blackjack_trainer.rules import RuleSet
from blackjack_trainer.storage.json_store import finish_io
from blackjack_trainer.storage.models import JSONValue, rules_to_json

ESTIMATION_ENGINE_VERSION = "1"
CACHE_SCHEMA_VERSION = 1


def cache_key(
    kind: str,
    rules: RuleSet,
    request: JSONValue,
    *,
    engine_version: str = ESTIMATION_ENGINE_VERSION,
) -> str:
    """Cache numerical results only; display rules belong to the current request."""
    if not kind or not engine_version:
        raise ValueError("Estimation kind and engine version are required")
    rule_data = rules_to_json(rules)
    del rule_data["number_of_decks"]  # All current theoretical estimates use infinite decks.
    canonical = json.dumps(
        {
            "kind": kind,
            "engine_version": engine_version,
            "rules": rule_data,
            "request": request,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class EstimationCache:
    """Short-lived connections run off the event loop; no users or sessions here.

    Later bot modes can check this cache before dispatching CPU calculations.
    Increment engine_version whenever numerical behavior changes.
    """

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def _initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, CACHE_SCHEMA_VERSION):
                raise ValueError("Unsupported estimation cache schema")
            connection.execute("PRAGMA journal_mode=WAL")
            with connection:
                connection.execute("""CREATE TABLE IF NOT EXISTS estimation_cache (
                    cache_key TEXT PRIMARY KEY, kind TEXT NOT NULL, engine_version TEXT NOT NULL,
                    result_json TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
                )""")
                connection.execute(f"PRAGMA user_version={CACHE_SCHEMA_VERSION}")

    async def initialize(self) -> None:
        await finish_io(self._initialize)

    def _get(self, key: str) -> JSONValue:
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            row = connection.execute(
                "SELECT result_json FROM estimation_cache WHERE cache_key=?", (key,)
            ).fetchone()
        if row is None:
            return None
        try:
            return json.loads(row[0])
        except (ValueError, TypeError):
            return None

    async def get(
        self,
        kind: str,
        rules: RuleSet,
        request: JSONValue,
        *,
        engine_version: str = ESTIMATION_ENGINE_VERSION,
    ) -> JSONValue:
        return await finish_io(
            self._get, cache_key(kind, rules, request, engine_version=engine_version)
        )

    def _put(self, key: str, kind: str, engine_version: str, result: str) -> None:
        with closing(sqlite3.connect(self.path, timeout=10)) as connection, connection:
            connection.execute(
                """INSERT INTO estimation_cache(cache_key,kind,engine_version,result_json)
                    VALUES(?,?,?,?) ON CONFLICT(cache_key) DO UPDATE SET
                    result_json=excluded.result_json, created_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')""",
                (key, kind, engine_version, result),
            )

    async def put(
        self,
        kind: str,
        rules: RuleSet,
        request: JSONValue,
        value: JSONValue,
        *,
        engine_version: str = ESTIMATION_ENGINE_VERSION,
    ) -> None:
        key = cache_key(kind, rules, request, engine_version=engine_version)
        result = json.dumps(value, allow_nan=False, ensure_ascii=False, separators=(",", ":"))
        await finish_io(self._put, key, kind, engine_version, result)
