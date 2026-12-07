"""Independent-draw dealer probabilities and negative-peek validation."""

import unittest
from dataclasses import replace

from blackjack_trainer.cards import RANKS
from blackjack_trainer.rules import DEFAULT_RULES, DealerProcedure
from blackjack_trainer.theory.probabilities import (
    DRAW_PROBABILITIES, DealerProbabilities,
    dealer_blackjack_probability, dealer_probabilities,
)


class DealerProbabilityTests(unittest.TestCase):
    def test_draw_weights(self) -> None:
        self.assertAlmostEqual(sum(DRAW_PROBABILITIES), 1)
        for rank, probability in zip(RANKS, DRAW_PROBABILITIES):
            self.assertEqual(probability, 4 / 13 if rank == 10 else 1 / 13)


    def test_dealer_mass_and_blackjack_for_all_upcards(self) -> None:
        for procedure in DealerProcedure:
            for h17 in (False, True):
                rules = replace(DEFAULT_RULES, dealer_procedure=procedure, dealer_hit_soft_17=h17)
                for upcard in RANKS:
                    result = dealer_probabilities((upcard,), rules)
                    with self.subTest(upcard=upcard, h17=h17, procedure=procedure):
                        self.assertAlmostEqual(sum(result), 1)
                        self.assertTrue(all(0 <= value <= 1 for value in result))
                        expected = 0.0
                        if procedure is not DealerProcedure.HOLE_CARD_PEEK:
                            expected = 4 / 13 if upcard == 11 else 1 / 13 if upcard == 10 else 0
                        self.assertAlmostEqual(result.blackjack, expected)
                        self.assertEqual(dealer_blackjack_probability((upcard,), rules), expected)


    def test_natural_ordinary_21_and_soft_17(self) -> None:
        self.assertEqual(dealer_probabilities((11, 10)),
                         DealerProbabilities(blackjack=1))
        self.assertEqual(dealer_probabilities((11, 5, 5)),
                         DealerProbabilities(total_21=1))
        self.assertEqual(dealer_probabilities((10, 10, 2)),
                         DealerProbabilities(bust=1))
        self.assertEqual(dealer_probabilities((11, 6)).total_17, 1)
        h17 = replace(DEFAULT_RULES, dealer_hit_soft_17=True)
        self.assertLess(dealer_probabilities((11, 6), h17).total_17, 1)
        for card in (7, 8, 9):
            self.assertEqual(dealer_probabilities((11, card), h17)[11 + card - 17], 1)


    def test_rule_derived_peek_matches_bayes(self) -> None:
        no_peek = replace(DEFAULT_RULES, dealer_procedure=DealerProcedure.HOLE_CARD_NO_PEEK)
        for upcard in (10, 11):
            before = dealer_probabilities((upcard,), no_peek)
            after = dealer_probabilities((upcard,))
            self.assertEqual(after.blackjack, 0)
            self.assertAlmostEqual(sum(after), 1)
            for actual, prior in zip(after[:-1], before[:-1]):
                self.assertAlmostEqual(actual, prior / (1 - before.blackjack))


    def test_probability_validation(self) -> None:
        for dealer, rules, error in (
            ((), DEFAULT_RULES, ValueError),
            ((True,), DEFAULT_RULES, TypeError),
            ((1,), DEFAULT_RULES, ValueError),
            ((11,), None, TypeError),
        ):
            for function in (dealer_probabilities, dealer_blackjack_probability):
                with self.subTest(function=function.__name__), self.assertRaises(error):
                    function(dealer, rules)
        with self.assertRaises(TypeError):
            dealer_probabilities((11,), peeked_no_blackjack=True)



if __name__ == "__main__":
    unittest.main()
