"""Private finite-game snapshots, exact restart continuity, and safe JSON migration."""

import json
import unittest
from copy import deepcopy
from dataclasses import FrozenInstanceError, asdict, replace
from decimal import Decimal
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from unittest.mock import patch

from blackjack_trainer.game.engine import GameEngine
from blackjack_trainer.game.models import GAME_DEFAULT_RULES, Phase
from blackjack_trainer.game.shoe import FiniteShoe
from blackjack_trainer.game.state import GameSnapshot, game_from_json, game_to_json
from blackjack_trainer.practice.generator import HandGenerator
from blackjack_trainer.practice.models import Exercise, Situation
from blackjack_trainer.practice.state import PracticeSnapshot
from blackjack_trainer.rules import DealerBlackjackLoss, DealerProcedure, SurrenderRule
from blackjack_trainer.storage.json_store import JsonUserStore, StorageError
from blackjack_trainer.storage.models import (
    USER_SCHEMA_VERSION,
    NavigationState,
    UserDocument,
    user_from_json,
    user_to_json,
)


def ordered_engine(
    cards=(10, 6, 9, 10, 5),
    *,
    rules=GAME_DEFAULT_RULES,
    cut_index=None,
    base_hands=1,
    initial_bankroll=None,
):
    # Production face identities use private entropy; keep fixtures reproducible.
    with patch("blackjack_trainer.game.engine.token_hex", return_value="0" * 32):
        return GameEngine(
            rules,
            base_hands=base_hands,
            initial_bankroll=initial_bankroll,
            shoe=FiniteShoe(
                rules.number_of_decks, Random(42), ordered_cards=cards, cut_index=cut_index
            ),
        )


class GameSnapshotTests(unittest.TestCase):
    def assert_exact_state(self, original, restored):
        self.assertEqual(restored.view(), original.view())
        self.assertEqual(restored.transactions, original.transactions)
        self.assertEqual(
            [asdict(hand) for hand in restored.hands],
            [asdict(hand) for hand in original.hands],
        )
        self.assertEqual(restored.dealer, original.dealer)
        self.assertEqual(restored.opening_bankroll, original.opening_bankroll)
        self.assertEqual(restored.card_identity_seed, original.card_identity_seed)
        self.assertEqual(restored.dealer_card_indices, original.dealer_card_indices)
        self.assertEqual(restored._dealer_revealed, original._dealer_revealed)
        for attribute in (
            "_cards",
            "_position",
            "_cut_index",
            "_force_shuffle",
            "shuffle_count",
        ):
            self.assertEqual(getattr(restored.shoe, attribute), getattr(original.shoe, attribute))
        self.assertEqual(restored.shoe._rng.getstate(), original.shoe._rng.getstate())

    def roundtrip(self, original):
        snapshot = GameSnapshot.capture(original)
        encoded = json.loads(json.dumps(game_to_json(snapshot), allow_nan=False))
        restored = game_from_json(encoded).restore()
        self.assert_exact_state(original, restored)
        return restored

    def test_nullable_immutable_snapshot_is_independent_of_engine_and_export_tree(self):
        self.assertIsNone(game_from_json(None))
        self.assertIsNone(game_to_json(None))
        engine = ordered_engine()
        snapshot = GameSnapshot.capture(engine)
        with self.assertRaises((FrozenInstanceError, AttributeError)):
            snapshot._data = "changed"
        exported = game_to_json(snapshot)
        exported["shoe"]["cards"][0] = 2
        self.assertEqual(snapshot.restore().shoe.draw(), 10)
        engine.start_round()
        self.assertIs(snapshot.view().phase, Phase.READY)
        self.assertEqual(snapshot.view().bankroll, Decimal("200.00"))
        self.assertNotIn("random_state", repr(snapshot))

    def test_ready_active_early_surrender_and_complete_roundtrip_without_redeal_or_payment(
        self,
    ):
        engine = ordered_engine()
        self.roundtrip(engine)
        engine.start_round()
        restored = self.roundtrip(engine)
        self.assertEqual(restored.view().dealer_cards, (6,))
        self.assertEqual(restored.dealer, [6, 10])
        engine.act("stand")
        restored.act("stand")
        self.assert_exact_state(engine, restored)
        completed = self.roundtrip(engine)
        self.assertEqual(completed.bankroll, Decimal("190.00"))
        rules = replace(GAME_DEFAULT_RULES, surrender=SurrenderRule.EARLY)
        early = ordered_engine((10, 11, 6, 10), rules=rules)
        early.start_round()
        self.assertIs(early.phase, Phase.EARLY_SURRENDER)
        restored = self.roundtrip(early)
        early.act("surrender")
        restored.act("surrender")
        self.assert_exact_state(early, restored)

    def test_split_ownership_wagers_and_deferred_blackjack_liability_survive_restart(
        self,
    ):
        for liability in DealerBlackjackLoss:
            with self.subTest(liability=liability):
                rules = replace(
                    GAME_DEFAULT_RULES,
                    dealer_procedure=DealerProcedure.HOLE_CARD_NO_PEEK,
                    dealer_blackjack_loss=liability,
                )
                engine = ordered_engine(
                    (8, 5, 10, 8, 6, 11, 2, 10, 10, 10), rules=rules, base_hands=2
                )
                engine.start_round()
                engine.act("split")
                restored = self.roundtrip(engine)
                self.assertEqual([hand.base_hand_index for hand in restored.hands], [0, 0, 1])
                self.assertEqual([hand.original for hand in restored.hands], [True, False, True])
                self.assertEqual([hand.cards for hand in restored.hands], [[8, 2], [8, 10], [5, 6]])
                for action in ("double", "stand", "double"):
                    engine.act(action)
                    restored.act(action)
                    self.assert_exact_state(engine, restored)
                self.roundtrip(restored)

    def test_rng_and_cut_state_produce_identical_next_shuffle_and_future_draws(self):
        engine = ordered_engine(cut_index=4)
        engine.start_round()
        engine.act("stand")
        self.assertTrue(engine.shoe.shuffle_pending)
        restored = self.roundtrip(engine)
        with patch("blackjack_trainer.game.engine.uuid4") as identifier:
            identifier.return_value.hex = "c" * 32
            engine.start_round()
            restored.start_round()
        self.assert_exact_state(engine, restored)
        self.assertEqual(engine.shoe.shuffle_count, 1)
        self.assertEqual(
            [engine.shoe.draw() for _ in range(10)],
            [restored.shoe.draw() for _ in range(10)],
        )

    def test_void_split_round_and_forced_shuffle_survive_restart(self):
        engine = ordered_engine((8, 10, 8, 7, 3))
        engine.start_round()
        engine.act("split")
        self.assertTrue(engine.round_void)
        self.assertEqual(engine.bankroll, Decimal("200.00"))
        restored = self.roundtrip(engine)
        self.assertTrue(restored.shoe._force_shuffle)
        self.assertTrue(all(result.returned == result.wager for result in restored.results))

    def test_completed_round_can_change_next_base_count_without_rewriting_old_hands(
        self,
    ):
        engine = ordered_engine((10, 10, 10, 10, 8, 8, 8, 7), base_hands=3)
        engine.start_round()
        for _ in range(3):
            engine.act("stand")
        engine.set_base_hands(1)
        restored = self.roundtrip(engine)
        self.assertEqual(restored.base_hands, 1)
        self.assertEqual([hand.base_hand_index for hand in restored.hands], [0, 1, 2])

    def test_completed_results_and_consumed_shoe_must_agree_with_saved_ledger_and_cards(
        self,
    ):
        engine = ordered_engine()
        engine.start_round()
        engine.act("stand")
        valid = game_to_json(GameSnapshot.capture(engine))
        corruptions = (
            lambda value: value["results"][0].update(returned="2000.00"),
            lambda value: value["results"][0].update(outcome="blackjack"),
            lambda value: value["shoe"].update(position=4),
            lambda value: value["shoe"]["cards"].__setitem__(0, 2),
        )
        for index, corrupt in enumerate(corruptions):
            with self.subTest(corruption=index):
                changed = deepcopy(valid)
                corrupt(changed)
                with self.assertRaises((ValueError, TypeError)):
                    game_from_json(changed)

    def test_malformed_private_game_state_is_rejected(self):
        engine = ordered_engine()
        engine.start_round()
        valid = game_to_json(GameSnapshot.capture(engine))
        corruptions = (
            lambda value: value.update(schema_version=True),
            lambda value: value.update(bankroll="NaN"),
            lambda value: value.update(bankroll="190.001"),
            lambda value: value.update(bankroll="999.00"),
            lambda value: value.update(phase="complete"),
            lambda value: value.update(active_hand=5),
            lambda value: value["shoe"].update(position=999),
            lambda value: value["shoe"].update(cut_index=0),
            lambda value: value["shoe"].update(random_state=[3, [0], None]),
            lambda value: value["shoe"]["cards"].__setitem__(0, True),
            lambda value: value["hands"][0].update(base_hand_index=2),
            lambda value: value["hands"][0].update(original=False),
            lambda value: value["transactions"][0].update(balance="1.00"),
            lambda value: value.update(unexpected="field"),
        )
        for index, corrupt in enumerate(corruptions):
            with self.subTest(corruption=index):
                changed = deepcopy(valid)
                corrupt(changed)
                with self.assertRaises((ValueError, TypeError)):
                    game_from_json(changed)


class GameDocumentTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_json_game_roundtrip_and_corrupt_file_never_reset_or_overwrite(
        self,
    ):
        with TemporaryDirectory() as temporary:
            directory = Path(temporary) / "users"
            store = JsonUserStore(directory)
            engine = ordered_engine()
            engine.start_round()
            saved = await store.update(
                42,
                lambda old: replace(
                    old,
                    game=GameSnapshot.capture(engine),
                    bankroll=engine.bankroll,
                    state=NavigationState("game"),
                ),
            )
            self.assertEqual(await JsonUserStore(directory).get(42), saved)
            path = directory / "42.json"
            document = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(document["schema_version"], USER_SCHEMA_VERSION)
            self.assertEqual(document["game"]["dealer"], [6, 10])
            self.assertEqual(document["game"]["bankroll"], "190.00")
            document["game"]["shoe"]["position"] = 999
            contents = json.dumps(document)
            path.write_text(contents, encoding="utf-8")
            with self.assertRaises(StorageError):
                await store.get(42)
            with self.assertRaises(StorageError):
                await store.update(42, lambda old: old)
            self.assertEqual(path.read_text(encoding="utf-8"), contents)

    async def test_schema_one_and_two_preserve_settings_and_practice_until_next_save(
        self,
    ):
        rules = replace(GAME_DEFAULT_RULES, dealer_hit_soft_17=True)
        exercise = Exercise("a" * 32, Situation((10, 6), 6), rules, ("stand", "hit", "double"))
        practice = PracticeSnapshot(
            "b" * 32, rules, HandGenerator(rng=Random(1)).snapshot(), exercise
        )
        for version in (1, 2):
            with self.subTest(version=version), TemporaryDirectory() as temporary:
                store = JsonUserStore(Path(temporary))
                document = UserDocument(42, revision=7, practice=practice if version == 2 else None)
                document = replace(document, settings=replace(document.settings, rules=rules))
                raw = user_to_json(document)
                raw["schema_version"] = version
                raw.pop("game")
                raw.pop("game_messages")
                raw.pop("bankroll")
                if version == 1:
                    raw.pop("practice")
                original = json.dumps(raw)
                path = Path(temporary) / "42.json"
                path.write_text(original, encoding="utf-8")
                loaded = await store.get(42)
                self.assertEqual(loaded, document)
                self.assertIsNone(loaded.game)
                self.assertEqual(path.read_text(encoding="utf-8"), original)
                updated = await store.update(
                    42, lambda old: replace(old, state=NavigationState("game"))
                )
                final = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(final["schema_version"], USER_SCHEMA_VERSION)
                self.assertIsNone(final["game"])
                self.assertEqual(updated.practice, document.practice)
                self.assertEqual(updated.settings, document.settings)
                self.assertEqual(user_from_json(final, expected_user_id=42), updated)
