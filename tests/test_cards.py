"""Run with: PYTHONPATH=src python3 -m unittest discover -s tests."""

import unittest
from itertools import product

from blackjack_trainer.cards import (
    RANKS,
    add_card,
    hand_state,
    initial_shoe,
    remove_cards,
)


class ShoeTests(unittest.TestCase):
    def test_full_shoe_composition(self) -> None:
        for decks in (1, 2, 6, 8):
            with self.subTest(decks=decks):
                shoe = initial_shoe(decks)
                self.assertEqual(sum(shoe), 52 * decks)
                self.assertEqual(dict(zip(RANKS, shoe, strict=False))[10], 16 * decks)
                self.assertEqual(dict(zip(RANKS, shoe, strict=False))[11], 4 * decks)
                self.assertEqual(hash(shoe), hash(initial_shoe(decks)))

    def test_removal_preserves_original_and_supports_iterators(self) -> None:
        shoe = initial_shoe(1)
        remaining = remove_cards(shoe=shoe, cards=iter((11, 10, 10, 2)))
        self.assertEqual(remaining, (3, 4, 4, 4, 4, 4, 4, 4, 14, 3))
        self.assertEqual(shoe, initial_shoe(1))
        self.assertEqual(remove_cards(shoe, ()), shoe)

    def test_exhaustion_and_impossible_removal(self) -> None:
        shoe = initial_shoe(1)
        cards = tuple(card for card, count in zip(RANKS, shoe, strict=False) for _ in range(count))
        empty = remove_cards(shoe, cards)
        self.assertEqual(empty, (0,) * 10)
        with self.assertRaises(ValueError):
            remove_cards(empty, (2,))
        with self.assertRaises(ValueError):
            remove_cards(shoe, (11,) * 5)
        self.assertEqual(shoe, initial_shoe(1))

    def test_invalid_decks(self) -> None:
        for value in (0, -1):
            with self.assertRaises(ValueError):
                initial_shoe(value)
        for value in (True, 1.5, "6", None):
            with self.assertRaises(TypeError):
                initial_shoe(value)

    def test_invalid_counts(self) -> None:
        for counts, error in (
            ([4] * 10, TypeError),
            ((4,) * 9, ValueError),
            ((-1,) + (4,) * 9, ValueError),
            ((True,) + (4,) * 9, TypeError),
            ((4.0,) * 10, TypeError),
        ):
            with self.subTest(counts=counts), self.assertRaises(error):
                remove_cards(counts, ())


class HandTests(unittest.TestCase):
    def test_known_hands(self) -> None:
        for cards, expected in (
            ((), (0, 0)),
            ((11, 10), (21, 1)),
            ((11, 11), (12, 1)),
            ((11, 11, 9), (21, 1)),
            ((11, 6, 10), (17, 0)),
            ((11, 11, 10), (12, 0)),
            ((10, 10, 2), (22, 0)),
            ((11, 11, 11, 11), (14, 1)),
        ):
            with self.subTest(cards=cards):
                self.assertEqual(hand_state(hand=iter(cards)), expected)

    def test_all_hands_up_to_four_cards_against_ace_low_reference(self) -> None:
        for size in range(1, 5):
            for cards in product(RANKS, repeat=size):
                ace_low_total = sum(1 if card == 11 else card for card in cards)
                soft = int(11 in cards and ace_low_total + 10 <= 21)
                expected = (ace_low_total + 10 * soft, soft)
                self.assertEqual(hand_state(cards), expected, cards)

    def test_invalid_cards(self) -> None:
        for card, error in (
            (1, ValueError),
            (12, ValueError),
            (True, TypeError),
            (10.0, TypeError),
            ("A", TypeError),
        ):
            with self.subTest(card=card):
                with self.assertRaises(error):
                    hand_state((card,))
                with self.assertRaises(error):
                    remove_cards(initial_shoe(1), (card,))

    def test_invalid_incremental_states(self) -> None:
        for total, soft, error in (
            (-1, 0, ValueError),
            (12, 2, ValueError),
            (10, 1, ValueError),
            (22, 1, ValueError),
            (True, 0, TypeError),
            (12, True, TypeError),
        ):
            with self.subTest(total=total, soft=soft), self.assertRaises(error):
                add_card(total, soft, 2)


if __name__ == "__main__":
    unittest.main()
