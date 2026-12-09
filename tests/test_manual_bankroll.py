"""Static-authored regressions for persistent profile cash and explicit refill."""

import json
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from test_game_state import ordered_engine
from test_telegram_practice import RecordingEvaluator

from blackjack_trainer.game.cli import run_game
from blackjack_trainer.game.engine import GameEngine
from blackjack_trainer.game.models import Phase
from blackjack_trainer.game.service import GameService, StaleGameRequest
from blackjack_trainer.game.state import GameSnapshot, game_from_json, game_to_json
from blackjack_trainer.storage.json_store import JsonUserStore, StorageError
from blackjack_trainer.storage.models import (
    USER_SCHEMA_VERSION,
    UserDocument,
    user_from_json,
    user_to_json,
)
from blackjack_trainer.telegram.callbacks import BotCallback
from blackjack_trainer.telegram.service import FoundationService


def action_names(screen):
    rows = screen.game.table_rows + screen.game.result_rows
    return {BotCallback.decode(button.data).action for row in rows for button in row}


class ManualBankrollTests(unittest.TestCase):
    def test_zero_and_insufficient_selected_stake_fail_before_shuffle_deal_or_any_mutation(self):
        for bankroll, hands in ((Decimal("0.00"), 1), (Decimal("5.00"), 1), (Decimal("25.00"), 3)):
            with self.subTest(bankroll=bankroll, hands=hands):
                engine = ordered_engine(initial_bankroll=bankroll, base_hands=hands)
                engine.shoe.request_shuffle()
                before = GameSnapshot.capture(engine)
                with self.assertRaises(ValueError):
                    engine.start_round()
                self.assertEqual(GameSnapshot.capture(engine), before)
                self.assertEqual(engine.bankroll, bankroll)
                self.assertEqual(engine.opening_bankroll, bankroll)

    def test_invalid_opening_money_is_rejected_before_shoe_allocation(self):
        for money in (True, "0", Decimal("-1.00"), Decimal("NaN"), Decimal("0.001")):
            with (
                self.subTest(money=money),
                patch("blackjack_trainer.game.engine.FiniteShoe") as allocate,
            ):
                with self.assertRaises((ValueError, TypeError)):
                    GameEngine(initial_bankroll=money)
                allocate.assert_not_called()

    def test_ready_refill_has_one_version_and_ledger_entry_with_no_round_and_survives_codec(self):
        engine = ordered_engine(initial_bankroll=Decimal("5.00"))
        version = engine.version
        engine.refill_bankroll()
        self.assertEqual(engine.bankroll, Decimal("205.00"))
        self.assertEqual(engine.version, version + 1)
        self.assertEqual(engine.replenishments, 1)
        self.assertIsNone(engine.round_id)
        self.assertEqual(engine.transactions[-1].kind, "replenishment")
        self.assertEqual(engine.transactions[-1].amount, Decimal("200.00"))
        self.assertIsNone(engine.transactions[-1].round_id)
        saved = GameSnapshot.capture(engine)
        self.assertEqual(game_to_json(saved)["schema_version"], 3)
        self.assertEqual(saved.restore().opening_bankroll, Decimal("5.00"))
        self.assertEqual(saved.restore().view(), engine.view())
        with self.assertRaises(ValueError):
            engine.refill_bankroll()
        self.assertEqual(GameSnapshot.capture(engine), saved)

    def test_paid_active_round_at_zero_keeps_free_actions_and_forbids_midround_refill(self):
        engine = ordered_engine((5, 6, 6, 10, 2, 5), initial_bankroll=Decimal("10.00"))
        engine.start_round()
        self.assertEqual(engine.bankroll, Decimal("0.00"))
        self.assertIn("stand", engine.legal_actions())
        self.assertIn("hit", engine.legal_actions())
        self.assertNotIn("double", engine.legal_actions())
        before = GameSnapshot.capture(engine)
        with self.assertRaises(ValueError):
            engine.refill_bankroll()
        self.assertEqual(GameSnapshot.capture(engine), before)
        engine.act("hit")
        self.assertEqual(engine.hands[0].cards, [5, 6, 2])
        engine.act("stand")
        self.assertIs(engine.phase, Phase.COMPLETE)
        self.assertEqual(engine.bankroll, Decimal("0.00"))
        engine.refill_bankroll()
        self.assertEqual(engine.bankroll, Decimal("200.00"))

    def test_service_refill_is_version_guarded_and_cli_requires_an_explicit_refill_command(self):
        service = GameService()
        initial = service.start_session(initial_bankroll=Decimal("0.00"))
        refilled = service.refill_bankroll(initial.session_id, expected_version=initial.version)
        with self.assertRaises(StaleGameRequest):
            service.refill_bankroll(initial.session_id, expected_version=initial.version)
        self.assertEqual(service.get_view(initial.session_id), refilled)
        service = GameService()
        engine = ordered_engine((10, 10, 6, 7), initial_bankroll=Decimal("0.00"))
        initial = service.start_session(initial_bankroll=Decimal("0.00"), shoe=engine.shoe)
        answers = iter(("refill", "", "stand"))
        final = run_game(
            service,
            initial,
            rounds=1,
            read=lambda _: next(answers),
            write=lambda _: None,
            pause=lambda _: None,
        )
        self.assertEqual(final.bankroll, Decimal("190.00"))
        self.assertEqual(final.replenishments, 1)

    def test_legacy_embedded_games_one_and_two_derive_opening_without_changing_cash_or_rng(self):
        engine = ordered_engine()
        engine.start_round()
        current = GameSnapshot.capture(engine)
        for version in (1, 2):
            payload = game_to_json(current)
            payload["schema_version"] = version
            payload.pop("opening_bankroll")
            if version == 1:
                payload.pop("dealer_card_indices")
                payload.pop("card_identity_seed")
                for hand in payload["hands"]:
                    hand.pop("card_indices")
            restored = game_from_json(payload).restore()
            self.assertEqual(restored.opening_bankroll, Decimal("200.00"))
            self.assertEqual(restored.bankroll, engine.bankroll)
            self.assertEqual(restored.transactions, engine.transactions)
            self.assertEqual(restored.shoe._cards, engine.shoe._cards)
            self.assertEqual(restored.shoe._rng.getstate(), engine.shoe._rng.getstate())
            self.assertEqual(game_to_json(GameSnapshot.capture(restored))["schema_version"], 3)


class ProfileBankrollTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.store = JsonUserStore(self.root)
        self.service = FoundationService(self.store, evaluator=RecordingEvaluator())
        self.addAsyncCleanup(self.service.aclose)

    async def action(self, name, argument=""):
        document = await self.store.get(42)
        return await self.service.callback(
            42, BotCallback(document.revision, name, argument).encode()
        )

    async def start(self, money, cards=(10, 10, 6, 7)):
        await self.store.update(42, lambda old: replace(old, bankroll=money))
        await self.service.command(42, "game")
        with patch(
            "blackjack_trainer.telegram.game_service.new_game",
            side_effect=lambda rules, initial_bankroll=None: ordered_engine(
                cards, rules=rules, initial_bankroll=initial_bankroll
            ),
        ):
            return await self.action("game_start")

    async def test_cash_zero_active_round_finishes_then_new_game_cannot_reset_cash(self):
        await self.start(Decimal("10.00"))
        active = await self.action("game_round")
        document = await self.store.get(42)
        self.assertEqual(document.bankroll, Decimal("0.00"))
        self.assertEqual(document.bankroll, document.game.view().bankroll)
        self.assertNotIn("game_refill", action_names(active))
        self.assertIn("game_action", action_names(active))
        finished = await self.action("game_action", "stand")
        self.assertEqual((await self.store.get(42)).bankroll, Decimal("0.00"))
        self.assertIn("game_refill", action_names(finished))
        self.assertNotIn("game_round", action_names(finished))
        await self.action("game_setup")
        with patch(
            "blackjack_trainer.telegram.game_service.new_game",
            side_effect=lambda rules, initial_bankroll=None: ordered_engine(
                rules=rules, initial_bankroll=initial_bankroll
            ),
        ):
            ready = await self.action("game_start")
        restarted = await self.store.get(42)
        self.assertEqual(restarted.bankroll, Decimal("0.00"))
        self.assertEqual(restarted.game.restore().opening_bankroll, Decimal("0.00"))
        self.assertIn("game_refill", action_names(ready))
        self.assertNotIn("game_round", action_names(ready))
        before = restarted
        denied = await self.action("game_round")
        self.assertTrue(denied.notice)
        self.assertEqual(await self.store.get(42), before)

    async def test_manual_refill_is_atomic_idempotent_and_preserves_profile_on_restart(self):
        ready = await self.start(Decimal("5.00"))
        document = await self.store.get(42)
        callback = BotCallback(document.revision, "game_refill").encode()
        self.assertIn("game_refill", action_names(ready))
        path = self.root / "42.json"
        before = path.read_bytes()
        with (
            patch(
                "blackjack_trainer.storage.json_store.os.replace",
                side_effect=OSError("offline failure"),
            ),
            self.assertRaises(StorageError),
        ):
            await self.service.callback(42, callback)
        self.assertEqual(path.read_bytes(), before)
        await self.service.callback(42, callback)
        saved = await self.store.get(42)
        self.assertEqual(saved.bankroll, Decimal("205.00"))
        self.assertEqual(saved.game.view().bankroll, saved.bankroll)
        self.assertEqual(saved.game.view().replenishments, 1)
        duplicate = await self.service.callback(42, callback)
        self.assertTrue(duplicate.notice)
        self.assertEqual(await self.store.get(42), saved)
        self.assertEqual((await JsonUserStore(self.root).get(42)).bankroll, Decimal("205.00"))
        current = self.service.render(saved)
        self.assertNotIn("game_refill", action_names(current))
        self.assertIn("game_round", action_names(current))

    async def test_no_game_refill_credits_only_profile_and_never_allocates_a_shoe(self):
        await self.store.update(42, lambda old: replace(old, bankroll=Decimal("0.00")))
        setup = await self.service.command(42, "game")
        self.assertIn("game_refill", action_names(setup))
        with patch("blackjack_trainer.telegram.game_service.GameEngine") as allocate:
            await self.action("game_refill")
        allocate.assert_not_called()
        saved = await self.store.get(42)
        self.assertIsNone(saved.game)
        self.assertEqual(saved.bankroll, Decimal("200.00"))

    async def test_legacy_user_four_derives_profile_from_saved_game_and_rejects_mismatched_five(
        self,
    ):
        engine = ordered_engine()
        engine.start_round()
        document = replace(
            UserDocument(42), game=GameSnapshot.capture(engine), bankroll=engine.bankroll
        )
        payload = user_to_json(document)
        payload["schema_version"] = 4
        payload.pop("bankroll")
        payload["game"]["schema_version"] = 2
        payload["game"].pop("opening_bankroll")
        loaded = user_from_json(payload, expected_user_id=42)
        self.assertEqual(loaded.bankroll, Decimal("190.00"))
        self.assertEqual(loaded.game.view().bankroll, loaded.bankroll)
        self.assertEqual(user_to_json(loaded)["schema_version"], USER_SCHEMA_VERSION)
        invalid = user_to_json(loaded)
        invalid["bankroll"] = "200.00"
        with self.assertRaises(ValueError):
            user_from_json(invalid, expected_user_id=42)
        invalid = user_to_json(loaded)
        invalid["bankroll"] = "NaN"
        with self.assertRaises(ValueError):
            user_from_json(invalid, expected_user_id=42)
        self.assertEqual(json.loads(json.dumps(user_to_json(loaded)))["bankroll"], "190.00")
