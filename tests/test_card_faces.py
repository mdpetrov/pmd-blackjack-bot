"""Text face identities preserve numeric blackjack rules and persisted draw ownership."""

import json
import random
import unittest
from collections import Counter
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from test_game_state import ordered_engine

from blackjack_trainer.card_faces import card_label, practice_card_label
from blackjack_trainer.cards import RANKS, initial_shoe
from blackjack_trainer.game.models import GAME_DEFAULT_RULES, Phase
from blackjack_trainer.game.state import GameSnapshot, game_from_json, game_to_json
from blackjack_trainer.storage.json_store import JsonUserStore
from blackjack_trainer.storage.models import (
    USER_SCHEMA_VERSION,
    NavigationState,
    UserDocument,
    user_to_json,
)

DISPLAY_SUITS = ("♠", "♥️", "♦️", "♣")


def face_rank(label):
    return next(label[: -len(suit)] for suit in DISPLAY_SUITS if label.endswith(suit))


def legacy_game(snapshot):
    value = game_to_json(snapshot)
    value["schema_version"] = 1
    value.pop("dealer_card_indices")
    value.pop("card_identity_seed")
    value.pop("opening_bankroll")
    for hand in value["hands"]:
        hand.pop("card_indices")
    return value


class CardFaceTests(unittest.TestCase):
    def test_full_shoe_has_correct_counts_of_all_fifty_two_faces(self):
        expected = {
            rank + suit
            for rank in ("2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K", "A")
            for suit in DISPLAY_SUITS
        }
        for decks in (1, 6, 8):
            with self.subTest(decks=decks):
                labels = Counter(
                    card_label(value, occurrence)
                    for value, count in zip(RANKS, initial_shoe(decks), strict=True)
                    for occurrence in range(count)
                )
                self.assertEqual(set(labels), expected)
                self.assertEqual(set(labels.values()), {decks})
                cards = tuple(
                    value
                    for value, count in zip(RANKS, initial_shoe(decks), strict=True)
                    for _ in range(count)
                )
                engine = ordered_engine(
                    cards, rules=replace(GAME_DEFAULT_RULES, number_of_decks=decks)
                )
                actual = Counter(engine._card_labels(list(range(len(cards)))))
                self.assertEqual(actual, labels)

    def test_practice_faces_are_stable_all_ten_ranks_appear_and_no_random_state_is_consumed(self):
        state = random.getstate()
        labels = [practice_card_label(10, f"{index:032x}", 1) for index in range(128)]
        self.assertEqual({face_rank(label) for label in labels}, {"10", "J", "Q", "K"})
        self.assertEqual(
            labels, [practice_card_label(10, f"{index:032x}", 1) for index in range(128)]
        )
        self.assertEqual(random.getstate(), state)
        self.assertTrue(all(label.endswith(DISPLAY_SUITS) for label in labels))

    def test_face_labels_stay_with_each_card_on_split_resplit_hit_and_restore(self):
        engine = ordered_engine((10, 6, 10, 7, 10, 10, 10, 10, 2))
        engine.start_round()
        initial = engine.view()
        original_labels = initial.hands[0].card_labels
        self.assertEqual(initial.hands[0].cards, (10, 10))
        self.assertNotEqual(face_rank(original_labels[0]), face_rank(original_labels[1]))
        self.assertIn(
            "split", initial.legal_actions, "Mixed ten-value ranks must still be splittable"
        )
        engine.act("split")
        first = engine.view()
        self.assertEqual(first.hands[0].card_labels[0], original_labels[0])
        self.assertEqual(first.hands[1].card_labels[0], original_labels[1])
        self.assertTrue(all(len(hand.card_labels) == 2 for hand in first.hands))
        engine.act("split")
        second = engine.view()
        self.assertEqual(second.hands[0].card_labels[0], first.hands[0].card_labels[0])
        self.assertEqual(second.hands[1].card_labels[0], first.hands[0].card_labels[1])
        self.assertEqual(second.hands[2].card_labels, first.hands[1].card_labels)
        restored = GameSnapshot.capture(engine).restore()
        self.assertEqual(restored.view(), second)
        engine.act("hit")
        restored.act("hit")
        self.assertEqual(engine.view(), restored.view())
        self.assertEqual(engine.view().hands[0].card_labels[:2], second.hands[0].card_labels)
        self.assertRegex(engine.view().hands[0].card_labels[-1], r"2[♠♥♦♣]")
        self.assertEqual(engine.view().hands[1].card_labels, second.hands[1].card_labels)
        self.assertEqual(engine.view().hands[2].card_labels, second.hands[2].card_labels)

    def test_hidden_hole_face_is_not_public_until_reveal_and_prefix_labels_never_change(self):
        engine = ordered_engine((10, 11, 8, 2, 2, 3))
        engine.start_round()
        initial = engine.view()
        original_labels = initial.dealer_labels
        self.assertEqual(len(original_labels), 1)
        hidden = engine._card_labels(engine.dealer_card_indices[1:])[0]
        self.assertNotIn(hidden, repr(initial))
        self.assertNotIn(engine.card_identity_seed, repr(initial))
        self.assertEqual(initial.dealer_events[0].card_labels, original_labels)
        engine.act("stand")
        final = engine.view()
        self.assertIs(final.phase, Phase.COMPLETE)
        self.assertEqual(len(final.dealer_labels), 4)
        self.assertEqual(
            [event.card_labels for event in final.dealer_events],
            [final.dealer_labels[:index] for index in range(1, 5)],
        )
        self.assertEqual(initial.dealer_labels, original_labels)

    def test_unknown_private_seed_prevents_known_face_ordinals_from_identifying_hole_value(self):
        observed = {10: set(), 3: set()}
        for hole in observed:
            for private_seed in range(64):
                engine = ordered_engine((2, 6, 2, hole, 10, 8, 8))
                engine.card_identity_seed = f"{private_seed:032x}"
                engine.start_round()
                engine.act("hit")
                visible = engine.view()
                self.assertIs(visible.phase, Phase.PLAYER)
                self.assertEqual(visible.dealer_cards, (6,))
                observed[hole].add(visible.hands[0].card_labels[-1])
                self.assertNotIn("card_identity_seed", repr(visible))
        self.assertGreater(len(observed[10]), 4)
        self.assertGreater(len(observed[3]), 4)
        self.assertTrue(
            observed[10] & observed[3], "A visible face must not uniquely identify the hidden value"
        )
        for labels in observed.values():
            self.assertEqual({face_rank(label) for label in labels}, {"10", "J", "Q", "K"})

    def test_public_views_and_face_formatting_never_draw_cards_or_advance_shoe_rng(self):
        engine = ordered_engine()
        engine.start_round()
        before = GameSnapshot.capture(engine)
        for _ in range(5):
            engine.view()
            for occurrence in range(16):
                card_label(10, occurrence)
        self.assertEqual(GameSnapshot.capture(engine), before)

    def test_legacy_embedded_game_migration_preserves_money_order_rng_and_future_numeric_actions(
        self,
    ):
        engine = ordered_engine((10, 6, 10, 7, 10, 10, 10))
        engine.start_round()
        engine.act("split")
        original = GameSnapshot.capture(engine)
        legacy = legacy_game(original)
        migrated = game_from_json(json.loads(json.dumps(legacy)))
        self.assertEqual(game_to_json(migrated)["schema_version"], 3)
        self.assertEqual(legacy_game(migrated), legacy)
        self.assertEqual(migrated, game_from_json(legacy))
        restored = migrated.restore()
        for action in ("stand", "stand"):
            engine.act(action)
            restored.act(action)
            self.assertEqual(
                legacy_game(GameSnapshot.capture(engine)),
                legacy_game(GameSnapshot.capture(restored)),
            )
        self.assertEqual(GameSnapshot.capture(restored).restore().view(), restored.view())

    def test_malformed_or_reused_draw_indices_are_rejected(self):
        engine = ordered_engine((10, 10, 10, 7, 2))
        engine.start_round()
        valid = game_to_json(GameSnapshot.capture(engine))
        corruptions = (
            lambda value: value.update(card_identity_seed="not-a-private-seed"),
            lambda value: value["hands"][0].update(card_indices=[]),
            lambda value: value["hands"][0].update(card_indices=[True, 2]),
            lambda value: value["hands"][0].update(card_indices=[-1, 2]),
            lambda value: value["hands"][0].update(card_indices=[0, 4]),
            lambda value: value["hands"][0].update(card_indices=[0, 3]),
            lambda value: value["hands"][0].update(card_indices=[0, 0]),
            lambda value: value["hands"][0].update(card_indices=[1, 2]),
            lambda value: value.update(dealer_card_indices=[]),
        )
        for index, mutate in enumerate(corruptions):
            with self.subTest(corruption=index):
                changed = deepcopy(valid)
                mutate(changed)
                with self.assertRaises((ValueError, TypeError)):
                    game_from_json(changed)


class LegacyFaceDocumentTests(unittest.IsolatedAsyncioTestCase):
    async def test_old_user_game_is_not_reset_or_rewritten_until_next_save(self):
        engine = ordered_engine((10, 6, 10, 7, 10, 10, 10))
        engine.start_round()
        engine.act("split")
        document = replace(
            UserDocument(42),
            game=GameSnapshot.capture(engine),
            bankroll=engine.bankroll,
            state=NavigationState("game"),
        )
        value = user_to_json(document)
        value["game"] = legacy_game(document.game)
        original = json.dumps(value)
        with TemporaryDirectory() as temporary:
            store = JsonUserStore(Path(temporary))
            path = Path(temporary) / "42.json"
            path.write_text(original, encoding="utf-8")
            loaded = await store.get(42)
            self.assertEqual(path.read_text(encoding="utf-8"), original)
            self.assertEqual(legacy_game(loaded.game), value["game"])
            first_labels = loaded.game.view()
            self.assertEqual(
                (await JsonUserStore(Path(temporary)).get(42)).game.view(), first_labels
            )
            updated = await store.update(42, lambda old: old)
            saved = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(saved["schema_version"], USER_SCHEMA_VERSION)
            self.assertEqual(saved["game"]["schema_version"], 3)
            self.assertEqual(updated.game.view(), first_labels)
