"""Durable JSON preferences and a SQLite cache that stores estimations only."""

import asyncio
import json
import sqlite3
import threading
import unittest
from contextlib import closing
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from blackjack_trainer.rules import DealerProcedure, SurrenderRule
from blackjack_trainer.storage.cache import EstimationCache, cache_key
from blackjack_trainer.storage.json_store import (
    JsonUserStore,
    StaleUserRevision,
    StorageError,
)
from blackjack_trainer.storage.models import USER_SCHEMA_VERSION, NavigationState


class JsonUserStoreTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name) / "users"
        self.store = JsonUserStore(self.directory)

    async def test_rules_and_pending_input_survive_reopening_without_user_leakage(
        self,
    ) -> None:
        original = await self.store.get(42)
        rules = replace(
            original.settings.rules,
            number_of_decks=8,
            dealer_procedure=DealerProcedure.NO_HOLE_CARD,
            blackjack_payout=Fraction(6, 5),
            surrender=SurrenderRule.LATE,
            double_totals=(9, 10, 11),
        )
        changed = await self.store.update(
            42,
            lambda doc: replace(
                doc,
                settings=replace(doc.settings, rules=rules),
                state=NavigationState(screen="edit", page=1, editing="blackjack_payout"),
            ),
            expected_revision=original.revision,
        )
        self.assertEqual(changed.revision, original.revision + 1)
        restored = await JsonUserStore(self.directory).get(42)
        self.assertEqual(restored, changed)
        self.assertIsInstance(restored.settings.rules.blackjack_payout, Fraction)
        self.assertIs(restored.settings.rules.dealer_procedure, DealerProcedure.NO_HOLE_CARD)
        self.assertEqual(restored.state.editing, "blackjack_payout")
        self.assertEqual(restored.settings.rules.double_totals, (9, 10, 11))
        other = await self.store.get(43)
        self.assertNotEqual(other.settings.rules, rules)
        self.assertEqual(other.user_id, 43)
        payload = json.loads((self.directory / "42.json").read_text(encoding="utf-8"))
        self.assertEqual(payload["schema_version"], USER_SCHEMA_VERSION)
        self.assertNotIn("token", str(payload).lower())

    async def test_duplicate_revision_accepts_only_one_concurrent_update(self) -> None:
        original = await self.store.get(42)

        def edit(doc):
            return replace(
                doc,
                settings=replace(
                    doc.settings,
                    rules=replace(doc.settings.rules, dealer_hit_soft_17=True),
                ),
            )

        outcomes = await asyncio.gather(
            self.store.update(42, edit, expected_revision=original.revision),
            self.store.update(42, edit, expected_revision=original.revision),
            return_exceptions=True,
        )
        self.assertEqual(sum(isinstance(item, StaleUserRevision) for item in outcomes), 1)
        restored = await self.store.get(42)
        self.assertEqual(restored.revision, original.revision + 1)
        self.assertTrue(restored.settings.rules.dealer_hit_soft_17)

    async def test_concurrent_updates_reload_the_latest_document(self) -> None:
        original = await self.store.get(42)

        def increment(doc):
            rules = replace(
                doc.settings.rules,
                number_of_decks=doc.settings.rules.number_of_decks + 1,
            )
            return replace(doc, settings=replace(doc.settings, rules=rules))

        await asyncio.gather(*(self.store.update(42, increment) for _ in range(12)))
        final = await self.store.get(42)
        self.assertEqual(final.revision, original.revision + 12)
        self.assertEqual(
            final.settings.rules.number_of_decks,
            original.settings.rules.number_of_decks + 12,
        )

    async def test_failed_atomic_replace_keeps_previous_document_and_cleans_temporary_file(
        self,
    ) -> None:
        await self.store.update(42, lambda doc: doc)
        path = self.directory / "42.json"
        previous = path.read_bytes()
        with (
            patch(
                "blackjack_trainer.storage.json_store.os.replace",
                side_effect=OSError("disk failure"),
            ),
            self.assertRaises((StorageError, OSError)),
        ):
            await self.store.update(
                42,
                lambda doc: replace(doc, state=NavigationState(screen="settings")),
            )
        self.assertEqual(path.read_bytes(), previous)
        self.assertEqual(list(self.directory.iterdir()), [path])

    async def test_corrupt_or_future_documents_are_reported_and_never_overwritten(
        self,
    ) -> None:
        await self.store.update(42, lambda doc: doc)
        path = self.directory / "42.json"
        valid = json.loads(path.read_text(encoding="utf-8"))
        future = dict(valid, schema_version=99)
        wrong_owner = dict(valid, user_id=999)
        bad_rule = json.loads(json.dumps(valid))
        bad_rule["settings"]["rules"]["number_of_decks"] = True
        for contents in (
            "{incomplete",
            json.dumps(future),
            json.dumps(wrong_owner),
            json.dumps(bad_rule),
        ):
            with self.subTest(contents=contents):
                path.write_text(contents, encoding="utf-8")
                with self.assertRaises(StorageError):
                    await self.store.get(42)
                with self.assertRaises(StorageError):
                    await self.store.update(42, lambda doc: doc)
                self.assertEqual(path.read_text(encoding="utf-8"), contents)

    async def test_invalid_user_ids_cannot_become_file_paths(self) -> None:
        for user_id in (-1, 0, True, 1.5, "../42"):
            with (
                self.subTest(user_id=user_id),
                self.assertRaises((TypeError, ValueError)),
            ):
                await self.store.get(user_id)

    async def test_cancellation_waits_for_the_write_before_releasing_session_lock(
        self,
    ) -> None:
        await self.store.update(42, lambda doc: doc)
        initial = await self.store.get(42)
        entered = threading.Event()
        release = threading.Event()
        second_started = threading.Event()
        import os

        original_replace = os.replace

        def blocked_replace(source, destination):
            if not entered.is_set():
                entered.set()
                if not release.wait(5):
                    raise TimeoutError("test did not release atomic write")
            return original_replace(source, destination)

        def increment(doc):
            rules = replace(
                doc.settings.rules,
                number_of_decks=doc.settings.rules.number_of_decks + 1,
            )
            return replace(doc, settings=replace(doc.settings, rules=rules))

        def second_increment(doc):
            second_started.set()
            return increment(doc)

        with patch(
            "blackjack_trainer.storage.json_store.os.replace",
            side_effect=blocked_replace,
        ):
            first = asyncio.create_task(self.store.update(42, increment))
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 3))
                first.cancel()
                second = asyncio.create_task(self.store.update(42, second_increment))
                await asyncio.sleep(0.03)
                self.assertFalse(
                    second_started.is_set(),
                    "cancelled writer released the lock too early",
                )
            finally:
                release.set()
            with self.assertRaises(asyncio.CancelledError):
                await first
            await second
        final = await self.store.get(42)
        self.assertEqual(final.revision, initial.revision + 2)
        self.assertEqual(
            final.settings.rules.number_of_decks,
            initial.settings.rules.number_of_decks + 2,
        )


class EstimationCacheTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / "cache" / "estimations.sqlite3"
        self.cache = EstimationCache(self.path)
        await self.cache.initialize()
        self.rules = (
            await JsonUserStore(Path(self.temporary.name) / "users").get(42)
        ).settings.rules

    async def test_cached_estimations_survive_reopening_and_ignore_deck_count(
        self,
    ) -> None:
        request = {"kind": "pairs", "tolerance": 1e-9}
        result = {"rows": [{"hand": [6, 6], "dealer": 6, "ev": 0.1234, "action": "split"}]}
        await self.cache.put("tables", self.rules, request, result)
        result["rows"].clear()
        reopened = EstimationCache(self.path)
        await reopened.initialize()
        hit = await reopened.get("tables", replace(self.rules, number_of_decks=2), request)
        self.assertEqual(hit["rows"][0]["action"], "split")
        self.assertEqual(hit["rows"][0]["ev"], 0.1234)
        hit["rows"].clear()
        self.assertEqual(len((await reopened.get("tables", self.rules, request))["rows"]), 1)

    async def test_cache_keys_separate_rules_requests_kinds_and_engine_versions(
        self,
    ) -> None:
        request = {"dealer": 6, "hand": [6, 6]}
        await self.cache.put(
            "strategy", self.rules, request, {"action": "split"}, engine_version="v1"
        )
        self.assertIsNone(
            await self.cache.get("strategy", self.rules, request, engine_version="v2")
        )
        self.assertIsNone(
            await self.cache.get(
                "strategy",
                replace(self.rules, dealer_hit_soft_17=True),
                request,
                engine_version="v1",
            )
        )
        self.assertIsNone(
            await self.cache.get(
                "strategy",
                self.rules,
                {"dealer": 10, "hand": [6, 6]},
                engine_version="v1",
            )
        )
        self.assertIsNone(
            await self.cache.get("probabilities", self.rules, request, engine_version="v1")
        )
        self.assertEqual(
            cache_key("strategy", self.rules, request, engine_version="v1"),
            cache_key(
                "strategy",
                self.rules,
                {"hand": [6, 6], "dealer": 6},
                engine_version="v1",
            ),
        )

    async def test_database_contains_estimation_cache_only(self) -> None:
        await self.cache.put(
            "strategy", self.rules, {"hand": [10, 6], "dealer": 10}, {"stand": -0.5}
        )
        with closing(sqlite3.connect(self.path)) as connection:
            tables = [
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                )
            ]
        self.assertEqual(tables, ["estimation_cache"])


if __name__ == "__main__":
    unittest.main()
