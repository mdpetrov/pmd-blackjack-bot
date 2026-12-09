"""Theoretical decisions: analytical EVs, legality, settlement, and caching."""

import unittest
from dataclasses import replace
from fractions import Fraction
from functools import cache

from blackjack_trainer.cards import RANKS
from blackjack_trainer.rules import (
    DEFAULT_RULES,
    DealerBlackjackLoss,
    DealerProcedure,
    SurrenderRule,
)
from blackjack_trainer.theory.engine import _action_expected_values
from blackjack_trainer.theory.probabilities import (
    DRAW_PROBABILITIES,
    dealer_probabilities,
)
from blackjack_trainer.theory.strategy import (
    compare_hit_and_stand,
    double_expected_value,
    hit_expected_value,
    optimal_action,
    split_expected_value,
    stand_expected_value,
    surrender_expected_value,
)


class StrategyTests(unittest.TestCase):
    def test_aces_against_ace_automatically_conditions_on_peek(self) -> None:
        comparison = compare_hit_and_stand((11, 11), (11,))
        result = optimal_action((11, 11), (11,))
        self.assertAlmostEqual(comparison.stand, result.action_evs["stand"])
        self.assertAlmostEqual(comparison.hit, result.action_evs["hit"])
        self.assertEqual(result.best_action, "split")
        self.assertEqual(dealer_probabilities((11,)).blackjack, 0)
        no_peek = replace(DEFAULT_RULES, dealer_procedure=DealerProcedure.HOLE_CARD_NO_PEEK)
        self.assertAlmostEqual(dealer_probabilities((11,), no_peek).blackjack, 4 / 13)
        self.assertNotEqual(result.best_ev, optimal_action((11, 11), (11,), no_peek).best_ev)

    def test_early_surrender_wrappers_share_the_comparison_timing(self) -> None:
        early = replace(DEFAULT_RULES, surrender=SurrenderRule.EARLY)
        for dealer, probability in (((10,), 1 / 13), ((11,), 4 / 13)):
            conditional = optimal_action((11, 11), dealer)
            initial = optimal_action((11, 11), dealer, early)
            for action, function in (
                ("stand", stand_expected_value),
                ("hit", hit_expected_value),
                ("double", double_expected_value),
                ("split", split_expected_value),
            ):
                with self.subTest(dealer=dealer, action=action):
                    expected = -probability + (1 - probability) * conditional.action_evs[action]
                    self.assertAlmostEqual(initial.action_evs[action], expected)
                    self.assertAlmostEqual(function((11, 11), dealer, early), expected)
            self.assertEqual(initial.action_evs["surrender"], -0.5)

    def test_early_surrender_is_not_reapplied_after_a_hit_or_split(self) -> None:
        early = replace(DEFAULT_RULES, surrender=SurrenderRule.EARLY)
        for dealer in ((10,), (11,)):
            self.assertEqual(
                optimal_action((2, 4, 10), dealer, early).action_evs,
                optimal_action((2, 4, 10), dealer).action_evs,
            )
            self.assertEqual(
                stand_expected_value((11, 6), dealer, early, from_split=True),
                stand_expected_value((11, 6), dealer, from_split=True),
            )

    def test_stand_naturals_split_21_and_configured_payout(self) -> None:
        self.assertEqual(stand_expected_value((11, 10), (7, 7, 7)), 1.5)
        self.assertEqual(stand_expected_value((11, 10), (11, 10)), 0)
        self.assertEqual(stand_expected_value((11, 10), (7, 7, 7), from_split=True), 0)
        self.assertEqual(stand_expected_value((11, 10), (11, 10), from_split=True), -1)
        rules = replace(DEFAULT_RULES, blackjack_payout=Fraction(6, 5))
        self.assertEqual(stand_expected_value((11, 10), (10, 7), rules), 1.2)
        self.assertEqual(stand_expected_value((10, 10, 2), (10, 10, 2)), -1)

    def test_double_and_split_eligibility(self) -> None:
        for player, changes in (
            ((5, 6), {"double_totals": ()}),
            ((5, 6), {"double_totals": (9, 10)}),
            ((11, 6), {"double_soft_hands": False}),
            ((2, 3, 6), {}),
        ):
            with (
                self.subTest(player=player),
                self.assertRaisesRegex(ValueError, "double"),
            ):
                double_expected_value(player, (6,), replace(DEFAULT_RULES, **changes))
        for player, changes in (
            ((8, 9), {}),
            ((8, 8), {"max_split_hands": 1}),
            ((2, 2, 2), {}),
        ):
            with (
                self.subTest(player=player),
                self.assertRaisesRegex(ValueError, "split"),
            ):
                split_expected_value(player, (6,), replace(DEFAULT_RULES, **changes))

    def test_surrender_availability_and_upcard_restrictions(self) -> None:
        with self.assertRaisesRegex(ValueError, "surrender"):
            surrender_expected_value((10, 6), (6,))
        rules = replace(
            DEFAULT_RULES,
            surrender=SurrenderRule.EARLY,
            early_surrender_against_ace=False,
            early_surrender_against_ten=False,
        )
        for upcard in (10, 11):
            with self.subTest(upcard=upcard), self.assertRaises(ValueError):
                surrender_expected_value((10, 6), (upcard,), rules)
        with self.assertRaises(ValueError):
            surrender_expected_value((2, 4, 10), (6,), rules)

    def test_iterator_inputs_and_result_immutability(self) -> None:
        first = optimal_action(iter((5, 6)), iter((6,)))
        self.assertEqual(first, optimal_action((5, 6), (6,)))
        expected = first.best_ev
        first.action_evs["double"] = -100
        self.assertEqual(first.best_ev, expected)

    def test_hit_and_double_against_known_17_analytically(self) -> None:
        # 16: A pushes; 2..5 win; 6..10 bust (ten has four rank weights).
        self.assertAlmostEqual(hit_expected_value((10, 6), (10, 7)), -4 / 13)
        self.assertAlmostEqual(double_expected_value((10, 6), (10, 7)), -8 / 13)
        # Double 11: A,2,3,4,5 lose; 6 pushes; 7,8,9,10 win.
        self.assertAlmostEqual(double_expected_value((5, 6), (10, 7)), 4 / 13)
        result = compare_hit_and_stand((10, 6), (10, 7))
        self.assertEqual(result.best_action, "hit")
        self.assertEqual(result.stand, -1)

    def test_player_draws_stay_independent_after_negative_peek(self) -> None:
        player, dealer = (10, 6), (11,)
        expected = sum(
            probability * 2 * stand_expected_value((*player, card), dealer)
            for card, probability in zip(RANKS, DRAW_PROBABILITIES, strict=False)
        )
        self.assertAlmostEqual(double_expected_value(player, dealer), expected)

    def test_split_aces_without_resplitting_analytically(self) -> None:
        rules = replace(DEFAULT_RULES, max_split_hands=2, hit_split_aces=False)
        # Against 20: A..8 lose, 9 pushes, and ten wins on each split ace.
        self.assertAlmostEqual(split_expected_value((11, 11), (10, 10), rules), -8 / 13)
        rules = replace(rules, blackjack_after_split=True)
        self.assertAlmostEqual(split_expected_value((11, 11), (10, 10), rules), -4 / 13)

    def test_global_resplit_cap_against_independent_ace_branch_reference(self) -> None:
        for cap in (2, 3, 4):

            @cache
            def reference(pending: int, created: int, cap: int = cap) -> Fraction:
                if not pending:
                    return Fraction(0)
                rest = reference(pending - 1, created)
                ace = reference(pending + 1, created + 1) if created < cap else -1 + rest
                # Against 17, non-ace second-card payoffs sum to +3/13;
                # each non-ace then continues with one fewer pending hand.
                return ace / 13 + Fraction(3, 13) + Fraction(12, 13) * rest

            rules = replace(DEFAULT_RULES, max_split_hands=cap, hit_split_aces=False)
            self.assertAlmostEqual(
                split_expected_value((11, 11), (10, 7), rules), float(reference(2, 2))
            )

    def test_six_six_recommends_split_and_action_wrappers_agree(self) -> None:
        rules = replace(DEFAULT_RULES, surrender=SurrenderRule.EARLY)
        result = optimal_action((6, 6), (6,), rules)
        self.assertEqual(result.best_action, "split")
        for action, function in (
            ("stand", stand_expected_value),
            ("hit", hit_expected_value),
            ("double", double_expected_value),
            ("split", split_expected_value),
            ("surrender", surrender_expected_value),
        ):
            self.assertAlmostEqual(function((6, 6), (6,), rules), result.action_evs[action])
        self.assertNotIn("surrender", optimal_action((6, 6), (6,)).action_evs)

    def test_das_and_split_ace_restrictions(self) -> None:
        allowed = split_expected_value((6, 6), (6,))
        rules = replace(DEFAULT_RULES, double_after_split=False)
        self.assertGreater(allowed, split_expected_value((6, 6), (6,), rules))
        rules = replace(DEFAULT_RULES, hit_split_aces=False)
        with self.assertRaisesRegex(ValueError, "split aces"):
            hit_expected_value((11, 6), (6,), rules, from_split=True)

    def test_deck_count_does_not_change_results_and_reuses_cache(self) -> None:
        first = optimal_action((6, 6), (6,))
        hits = _action_expected_values.cache_info().hits
        second = optimal_action((6, 6), (6,), replace(DEFAULT_RULES, number_of_decks=8))
        self.assertEqual(first, second)
        self.assertEqual(_action_expected_values.cache_info().hits, hits + 1)

    def test_unresolved_blackjack_double_liability(self) -> None:
        dealer = dealer_probabilities(
            (10,),
            replace(DEFAULT_RULES, dealer_procedure=DealerProcedure.HOLE_CARD_NO_PEEK),
        )
        for liability in DealerBlackjackLoss:
            rules = replace(
                DEFAULT_RULES,
                dealer_procedure=DealerProcedure.HOLE_CARD_NO_PEEK,
                dealer_blackjack_loss=liability,
            )
            actual = double_expected_value((10, 6), (10,), rules)
            # Compare with ordinary twice-unit settlement plus the exact
            # refund for a surviving (or protected busted) doubled hand.
            base = 2 * sum(
                probability * stand_expected_value((10, 6, card), (10,), rules)
                for card, probability in zip(RANKS, DRAW_PROBABILITIES, strict=False)
            )
            refund = 0.0
            if liability is DealerBlackjackLoss.ORIGINAL_ONLY:
                refund = dealer.blackjack
            elif liability is DealerBlackjackLoss.ORIGINAL_AND_BUSTED:
                refund = dealer.blackjack * 5 / 13  # A,2,3,4,5 survive a hit on 16.
            self.assertAlmostEqual(actual, base + refund)

    def test_surrender_timing_is_inferred_from_rules(self) -> None:
        late = replace(DEFAULT_RULES, surrender=SurrenderRule.LATE)
        self.assertEqual(surrender_expected_value((10, 6), (10,), late), -0.5)
        no_peek = replace(late, dealer_procedure=DealerProcedure.HOLE_CARD_NO_PEEK)
        self.assertAlmostEqual(surrender_expected_value((10, 6), (10,), no_peek), -0.5 - 0.5 / 13)
        early = replace(DEFAULT_RULES, surrender=SurrenderRule.EARLY)
        before = optimal_action((10, 6), (10,), early)
        after = optimal_action((10, 6), (10,))
        for action, conditional_ev in after.action_evs.items():
            self.assertAlmostEqual(before.action_evs[action], -1 / 13 + 12 / 13 * conditional_ev)
        self.assertEqual(before.action_evs["surrender"], -0.5)
        self.assertEqual(surrender_expected_value((10, 6), (10,), early), -0.5)
        self.assertNotIn("continue", before.action_evs)

    def test_validation_and_terminal_hands(self) -> None:
        for player, dealer, kwargs, error in (
            ((10,), (6,), {}, ValueError),
            ((True, 6), (6,), {}, TypeError),
            ((10, 6), (), {}, ValueError),
            ((10, 6), (6,), {"stage": "player_turn"}, TypeError),
            ((10, 6), (6,), {"rules": None}, TypeError),
        ):
            with self.assertRaises(error):
                optimal_action(player, dealer, **kwargs)
        self.assertEqual(optimal_action((11, 10), (6,)).action_evs, {"stand": 1.5})
        self.assertEqual(optimal_action((10, 10, 2), (6,)).best_ev, -1)
        with self.assertRaises(TypeError):
            optimal_action((6, 6), (6,), shoe=(0,) * 10)
        with self.assertRaises(ValueError):
            split_expected_value((6, 7), (6,))
        with self.assertRaises(ValueError):
            double_expected_value((2, 4, 6), (6,))


if __name__ == "__main__":
    unittest.main()
