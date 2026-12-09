"""Receipt-only JSON writes retain business revisions and legacy game state."""

import json
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from unittest.mock import patch

from test_game_state import ordered_engine

from blackjack_trainer.game.state import GameSnapshot
from blackjack_trainer.practice.generator import HandGenerator
from blackjack_trainer.practice.models import Exercise, Situation
from blackjack_trainer.practice.state import PracticeSnapshot
from blackjack_trainer.storage.json_store import JsonUserStore, StaleUserRevision, StorageError
from blackjack_trainer.storage.models import (
    USER_SCHEMA_VERSION,
    GameMessageState,
    NavigationState,
    UserDocument,
    user_from_json,
    user_to_json,
)


class GameMessageStateTests(unittest.TestCase):
    def test_receipt_ids_and_context_are_strict_and_default_is_empty(self):
        self.assertEqual(GameMessageState(), GameMessageState(None, None, None, None, None))
        valid = dict(
            session_id="a" * 32,
            round_id="b" * 32,
            table_message_id=100,
            results_message_id=101,
            setup_message_id=102,
        )
        for field in ("table_message_id", "results_message_id", "setup_message_id"):
            for invalid in (0, -1, True, 1.5, "100"):
                with (
                    self.subTest(field=field, invalid=invalid),
                    self.assertRaises((TypeError, ValueError)),
                ):
                    GameMessageState(**dict(valid, **{field: invalid}))
        invalid_contexts = (
            dict(round_id="b" * 32),
            dict(table_message_id=100),
            dict(session_id="a" * 32, results_message_id=101),
            dict(session_id="not-an-id"),
            dict(session_id="A" * 32),
            dict(valid, results_message_id=100),
        )
        for invalid in invalid_contexts:
            with self.subTest(context=invalid), self.assertRaises((TypeError, ValueError)):
                GameMessageState(**invalid)
        self.assertEqual(GameMessageState(setup_message_id=100).setup_message_id, 100)


class GameMessageStoreTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.store = JsonUserStore(self.root)

    async def active_document(self):
        engine = ordered_engine()
        engine.start_round()
        document = await self.store.update(
            42,
            lambda old: replace(
                old,
                game=GameSnapshot.capture(engine),
                bankroll=engine.bankroll,
                state=NavigationState("game"),
            ),
        )
        return document

    async def test_receipt_save_is_atomic_and_does_not_change_business_revision_or_state(self):
        before = await self.active_document()
        view = before.game.view()
        messages = GameMessageState(view.session_id, view.round_id, 100, None, None)
        saved = await self.store.update_game_messages(
            42, messages, expected_revision=before.revision
        )
        self.assertEqual(saved, replace(before, game_messages=messages))
        self.assertEqual(await JsonUserStore(self.root).get(42), saved)
        self.assertEqual(saved.revision, before.revision)
        self.assertEqual(saved.game, before.game)
        payload = json.loads((self.root / "42.json").read_text(encoding="utf-8"))
        self.assertEqual(payload["schema_version"], USER_SCHEMA_VERSION)
        self.assertEqual(payload["game_messages"]["table_message_id"], 100)

    async def test_stale_revision_or_wrong_round_never_overwrites_current_receipts(self):
        before = await self.active_document()
        view = before.game.view()
        messages = GameMessageState(view.session_id, view.round_id, 100)
        await self.store.update_game_messages(42, messages, expected_revision=before.revision)
        current = await self.store.update(
            42, lambda old: replace(old, state=NavigationState("menu"))
        )
        path = self.root / "42.json"
        contents = path.read_bytes()
        for state, revision in (
            (replace(messages, table_message_id=101), before.revision),
            (replace(messages, round_id="c" * 32), current.revision),
            (replace(messages, session_id="c" * 32), current.revision),
        ):
            with self.subTest(state=state, revision=revision), self.assertRaises(StaleUserRevision):
                await self.store.update_game_messages(42, state, expected_revision=revision)
            self.assertEqual(path.read_bytes(), contents)
        self.assertEqual((await self.store.get(43)).game_messages, GameMessageState())
        self.assertFalse((self.root / "43.json").exists())

    async def test_failed_receipt_replace_preserves_previously_saved_game_and_receipts(self):
        before = await self.active_document()
        view = before.game.view()
        path = self.root / "42.json"
        contents = path.read_bytes()
        with (
            patch(
                "blackjack_trainer.storage.json_store.os.replace",
                side_effect=OSError("disk failure"),
            ),
            self.assertRaises(StorageError),
        ):
            await self.store.update_game_messages(
                42,
                GameMessageState(view.session_id, view.round_id, 100),
                expected_revision=before.revision,
            )
        self.assertEqual(path.read_bytes(), contents)
        self.assertEqual(await self.store.get(42), before)
        self.assertEqual(list(self.root.iterdir()), [path])

    async def test_setup_receipt_without_game_and_old_delivery_context_survives_business_changes(
        self,
    ):
        empty = await self.store.get(42)
        saved = await self.store.update_game_messages(
            42, GameMessageState(setup_message_id=100), expected_revision=empty.revision
        )
        self.assertEqual(saved.revision, 0)
        self.assertEqual(saved.game_messages.setup_message_id, 100)
        before = await self.active_document()
        view = before.game.view()
        old = GameMessageState(view.session_id, view.round_id, 101)
        await self.store.update_game_messages(42, old, expected_revision=before.revision)
        engine = ordered_engine((8, 10, 8, 7, 3, 10))
        changed = await self.store.update(
            42,
            lambda doc: replace(doc, game=GameSnapshot.capture(engine), bankroll=engine.bankroll),
        )
        self.assertEqual((await self.store.get(42)).game_messages, old)
        self.assertNotEqual(changed.game.view().session_id, old.session_id)
        with self.assertRaises(StaleUserRevision):
            await self.store.update_game_messages(42, old, expected_revision=changed.revision)
        cleared = await self.store.update_game_messages(
            42, GameMessageState(), expected_revision=changed.revision
        )
        self.assertEqual(cleared.game_messages, GameMessageState())
        self.assertEqual(cleared.game, changed.game)

    async def test_legacy_user_versions_one_two_three_four_preserve_business_data_without_eager_rewrite(
        self,
    ):
        engine = ordered_engine()
        engine.start_round()
        rules = engine.rules
        exercise = Exercise("a" * 32, Situation((10, 6), 6), rules, ("stand", "hit", "double"))
        practice = PracticeSnapshot(
            "b" * 32, rules, HandGenerator(rng=Random(1)).snapshot(), exercise
        )
        original = replace(
            UserDocument(42, revision=7),
            practice=practice,
            game=GameSnapshot.capture(engine),
            bankroll=engine.bankroll,
            state=NavigationState("game"),
        )
        for version in (1, 2, 3, 4):
            with self.subTest(version=version):
                payload = user_to_json(original)
                payload["schema_version"] = version
                payload.pop("bankroll")
                if version < 4:
                    payload.pop("game_messages")
                expected = original
                if version < 3:
                    payload.pop("game")
                    expected = replace(expected, game=None, bankroll=Decimal("200.00"))
                if version < 2:
                    payload.pop("practice")
                    expected = replace(expected, practice=None)
                contents = json.dumps(payload)
                path = self.root / "42.json"
                path.write_text(contents, encoding="utf-8")
                loaded = await self.store.get(42)
                self.assertEqual(loaded, expected)
                self.assertEqual(path.read_text(encoding="utf-8"), contents)
                saved = await self.store.update(42, lambda old: old)
                migrated = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(migrated["schema_version"], USER_SCHEMA_VERSION)
                self.assertEqual(user_from_json(migrated, expected_user_id=42), saved)
                self.assertEqual(saved.practice, expected.practice)
                self.assertEqual(saved.game, expected.game)
                self.assertEqual(saved.game_messages, GameMessageState())
