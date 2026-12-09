"""Deterministic game sequences, finite-shoe behavior, accounting, and sessions."""

import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from decimal import Decimal
from fractions import Fraction
from random import Random
from unittest.mock import patch

from blackjack_trainer.cards import CardValue
from blackjack_trainer.game.cli import GAME_RULE_OPTIONS, run_game
from blackjack_trainer.game.models import (
    GAME_DEFAULT_ECONOMY,
    GAME_DEFAULT_RULES,
    GameEconomy,
    GameView,
    Phase,
)
from blackjack_trainer.game.service import GameService, StaleGameRequest
from blackjack_trainer.game.shoe import FiniteShoe
from blackjack_trainer.practice.settings import update_rule
from blackjack_trainer.rules import (
    DealerBlackjackLoss,
    DealerProcedure,
    RuleSet,
    SurrenderRule,
)


def start_game(
    cards: tuple[CardValue, ...],
    rules: RuleSet = GAME_DEFAULT_RULES,
    *,
    economy: GameEconomy = GAME_DEFAULT_ECONOMY,
    cut_index: int | None = None,
) -> tuple[GameService, GameView]:
    service = GameService()
    shoe = FiniteShoe(rules.number_of_decks, Random(42), ordered_cards=cards, cut_index=cut_index)
    view = service.start_session(rules, economy=economy, shoe=shoe)
    return service, service.start_round(view.session_id, expected_version=view.version)


def act(service: GameService, view: GameView, action: str) -> GameView:
    return service.submit_action(view.session_id, view.round_id, view.version, action)


class RoundTests(unittest.TestCase):
    def test_stand_win_push_loss_bust_and_blackjack(self) -> None:
        cases = (
            ((10, 10, 9, 8), "stand", "210.00", "win"),
            ((10, 10, 8, 8), "stand", "200.00", "push"),
            ((10, 10, 6, 7), "stand", "190.00", "loss"),
            ((10, 10, 6, 7, 10), "hit", "190.00", "bust"),
            ((11, 9, 10, 7), None, "215.00", "blackjack"),
            ((11, 11, 10, 10), None, "200.00", "push"),
            ((9, 11, 7, 10), None, "190.00", "dealer_blackjack"),
        )
        for cards, action, balance, outcome in cases:
            with self.subTest(cards=cards):
                service, view = start_game(cards)
                if action is not None:
                    view = act(service, view, action)
                self.assertEqual(view.phase, Phase.COMPLETE)
                self.assertEqual(view.bankroll, Decimal(balance))
                self.assertEqual(view.results[0].outcome, outcome)

    def test_no_hole_card_checks_player_blackjack_before_settlement(self) -> None:
        rules = replace(GAME_DEFAULT_RULES, dealer_procedure=DealerProcedure.NO_HOLE_CARD)
        for upcard, second, outcome, balance in (
            (11, 10, "push", "200.00"),
            (10, 11, "push", "200.00"),
            (11, 6, "blackjack", "215.00"),
            (10, 6, "blackjack", "215.00"),
        ):
            with self.subTest(upcard=upcard, second=second):
                _, view = start_game((11, upcard, 10, second, 2), rules)
                self.assertEqual(view.phase, Phase.COMPLETE)
                self.assertEqual(view.dealer_cards, (upcard, second))
                self.assertEqual(view.cards_remaining, 1)
                self.assertEqual(view.bankroll, Decimal(balance))
                self.assertEqual(view.results[0].outcome, outcome)
                self.assertEqual([event.kind for event in view.dealer_events], ["draw"])

    def test_no_hole_card_pays_player_blackjack_without_unnecessary_draw(self) -> None:
        rules = replace(GAME_DEFAULT_RULES, dealer_procedure=DealerProcedure.NO_HOLE_CARD)
        for upcard in range(2, 10):
            with self.subTest(upcard=upcard):
                _, view = start_game((11, upcard, 10, 10), rules)
                self.assertEqual(view.phase, Phase.COMPLETE)
                self.assertEqual(view.dealer_cards, (upcard,))
                self.assertEqual(view.cards_remaining, 1)
                self.assertEqual(view.bankroll, Decimal("215.00"))
                self.assertEqual(view.results[0].outcome, "blackjack")

    def test_custom_payout_and_rounding(self) -> None:
        rules = replace(GAME_DEFAULT_RULES, blackjack_payout=Fraction(6, 5))
        _, view = start_game((11, 9, 10, 7), rules)
        self.assertEqual(view.bankroll, Decimal("212.00"))
        rules = replace(rules, blackjack_payout=Fraction(4, 3))
        _, view = start_game((11, 9, 10, 7), rules)
        self.assertEqual(view.bankroll, Decimal("213.33"))

    def test_double_draws_once_and_reserves_extra_wager(self) -> None:
        service, view = start_game((5, 10, 6, 8, 10))
        view = act(service, view, "double")
        self.assertEqual(view.hands[0].cards, (5, 6, 10))
        self.assertEqual(view.hands[0].wager, Decimal("20.00"))
        self.assertEqual(view.bankroll, Decimal("220.00"))

    def test_hidden_card_view_is_safe_and_does_not_change_later(self) -> None:
        service, first = start_game((10, 2, 7, 9, 10))
        self.assertEqual(first.dealer_cards, (2,))
        self.assertTrue(first.dealer_hole_hidden)
        self.assertIsNone(first.dealer_total)
        finished = act(service, first, "stand")
        self.assertEqual(finished.dealer_cards, (2, 9, 10))
        self.assertEqual(first.dealer_cards, (2,))

    def test_soft_17_hits_only_when_enabled(self) -> None:
        for h17, expected in ((False, "210.00"), (True, "190.00")):
            rules = replace(GAME_DEFAULT_RULES, dealer_hit_soft_17=h17)
            service, view = start_game((10, 11, 8, 6, 2), rules)
            self.assertEqual(act(service, view, "stand").bankroll, Decimal(expected))
        rules = replace(GAME_DEFAULT_RULES, dealer_hit_soft_17=True)
        service, view = start_game((10, 11, 9, 7, 2), rules)
        self.assertEqual(act(service, view, "stand").dealer_cards, (11, 7))

    def test_early_surrender_before_blackjack_check(self) -> None:
        rules = replace(GAME_DEFAULT_RULES, surrender=SurrenderRule.EARLY)
        for action, expected in (("surrender", "195.00"), ("continue", "190.00")):
            service, view = start_game((10, 11, 6, 10), rules)
            self.assertEqual(view.phase, Phase.EARLY_SURRENDER)
            self.assertEqual(view.dealer_cards, (11,))
            self.assertEqual(act(service, view, action).bankroll, Decimal(expected))
        rules = replace(rules, early_surrender_against_ace=False)
        _, view = start_game((10, 11, 6, 10), rules)
        self.assertEqual(view.phase, Phase.COMPLETE)

    def test_late_surrender_retains_unresolved_blackjack_risk(self) -> None:
        rules = replace(GAME_DEFAULT_RULES, surrender=SurrenderRule.LATE)
        service, view = start_game((10, 10, 6, 7), rules)
        self.assertEqual(act(service, view, "surrender").bankroll, Decimal("195.00"))
        rules = replace(rules, dealer_procedure=DealerProcedure.HOLE_CARD_NO_PEEK)
        service, view = start_game((10, 10, 6, 11), rules)
        self.assertEqual(act(service, view, "surrender").bankroll, Decimal("190.00"))

    def test_dealer_blackjack_liability_for_both_deferred_procedures(self) -> None:
        for procedure in (
            DealerProcedure.HOLE_CARD_NO_PEEK,
            DealerProcedure.NO_HOLE_CARD,
        ):
            for busted in (False, True):
                for loss in DealerBlackjackLoss:
                    rules = replace(
                        GAME_DEFAULT_RULES,
                        dealer_procedure=procedure,
                        dealer_blackjack_loss=loss,
                    )
                    player = (10, 6) if busted else (5, 6)
                    cards = (
                        (player[0], 10, player[1], 11, 10)
                        if procedure is DealerProcedure.HOLE_CARD_NO_PEEK
                        else (player[0], 10, player[1], 10, 11)
                    )
                    service, view = start_game(cards, rules)
                    view = act(service, view, "double")
                    loss_units = (
                        2
                        if loss is DealerBlackjackLoss.ALL_BETS
                        or (busted and loss is DealerBlackjackLoss.ORIGINAL_AND_BUSTED)
                        else 1
                    )
                    self.assertEqual(view.bankroll, Decimal(200 - 10 * loss_units))

    def test_split_hands_and_double_after_split(self) -> None:
        service, view = start_game((8, 10, 8, 8, 3, 10, 10))
        view = act(service, view, "split")
        self.assertEqual(view.hands[0].cards, (8, 3))
        self.assertEqual(view.hands[1].cards, (8, 10))
        view = act(service, view, "double")
        self.assertEqual(view.active_hand, 1)
        view = act(service, view, "stand")
        self.assertEqual(view.bankroll, Decimal("220.00"))
        self.assertEqual([result.outcome for result in view.results], ["win", "push"])
        rules = replace(GAME_DEFAULT_RULES, double_after_split=False)
        service, view = start_game((8, 10, 8, 8, 3, 10, 10), rules)
        self.assertNotIn("double", act(service, view, "split").legal_actions)

    def test_split_deals_both_hands_before_hits_and_uses_cut_reserve(self) -> None:
        service, view = start_game((8, 10, 8, 8, 3, 2, 5, 10), cut_index=5)
        view = act(service, view, "split")
        self.assertEqual([hand.cards for hand in view.hands], [(8, 3), (8, 2)])
        self.assertEqual(view.active_hand, 0)
        self.assertEqual(view.bankroll, Decimal("180.00"))
        self.assertEqual(view.cards_remaining, 2)
        self.assertTrue(view.shuffle_pending)
        self.assertFalse(view.round_void)
        self.assertEqual(view.shuffle_count, 0)
        view = act(service, view, "hit")
        self.assertEqual(view.hands[0].cards, (8, 3, 5))
        self.assertEqual(view.hands[1].cards, (8, 2))
        view = act(service, view, "stand")
        self.assertEqual(view.active_hand, 1)
        self.assertEqual(view.hands[1].cards, (8, 2))
        self.assertEqual(view.cards_remaining, 1)
        view = act(service, view, "stand")
        self.assertEqual(view.bankroll, Decimal("180.00"))
        self.assertFalse(view.round_void)

    def test_resplit_deals_both_new_hands_without_changing_other_hands(self) -> None:
        rules = replace(GAME_DEFAULT_RULES, max_split_hands=3)
        service, view = start_game((8, 10, 8, 8, 8, 2, 3, 4, 10), rules)
        view = act(service, view, "split")
        self.assertEqual([hand.cards for hand in view.hands], [(8, 8), (8, 2)])
        view = act(service, view, "split")
        self.assertEqual([hand.cards for hand in view.hands], [(8, 3), (8, 4), (8, 2)])
        self.assertEqual(view.cards_remaining, 1)
        self.assertEqual(view.bankroll, Decimal("170.00"))
        self.assertEqual(view.active_hand, 0)
        view = act(service, view, "hit")
        self.assertEqual(view.hands[0].cards, (8, 3, 10))
        self.assertEqual(view.active_hand, 1)
        self.assertEqual(view.hands[1].cards, (8, 4))
        self.assertEqual(view.cards_remaining, 0)

    def test_split_wager_ownership_in_blackjack_settlement(self) -> None:
        for liability in DealerBlackjackLoss:
            rules = replace(
                GAME_DEFAULT_RULES,
                max_split_hands=2,
                dealer_procedure=DealerProcedure.HOLE_CARD_NO_PEEK,
                dealer_blackjack_loss=liability,
            )
            # First/original hand stands; the additional split hand busts.
            service, view = start_game((8, 10, 8, 11, 10, 8, 10), rules)
            for action in ("split", "stand", "hit"):
                view = act(service, view, action)
            expected = "190.00" if liability is DealerBlackjackLoss.ORIGINAL_ONLY else "180.00"
            self.assertEqual(view.bankroll, Decimal(expected))
            # Original hand doubles and busts; the other hand stands.
            service, view = start_game((8, 10, 8, 11, 8, 10, 10), rules)
            for action in ("split", "double", "stand"):
                view = act(service, view, action)
            expected = {
                DealerBlackjackLoss.ALL_BETS: "170.00",
                DealerBlackjackLoss.ORIGINAL_ONLY: "190.00",
                DealerBlackjackLoss.ORIGINAL_AND_BUSTED: "180.00",
            }[liability]
            self.assertEqual(view.bankroll, Decimal(expected))

    def test_split_ace_rules_and_payout(self) -> None:
        for natural, expected in ((False, "220.00"), (True, "225.00")):
            rules = replace(GAME_DEFAULT_RULES, hit_split_aces=False, blackjack_after_split=natural)
            service, view = start_game((11, 10, 11, 8, 10, 9), rules)
            view = act(service, view, "split")
            self.assertEqual(view.phase, Phase.COMPLETE)
            self.assertEqual(view.bankroll, Decimal(expected))

    def test_resplit_aces_with_global_hand_limit(self) -> None:
        rules = replace(GAME_DEFAULT_RULES, max_split_hands=3, hit_split_aces=False)
        service, view = start_game((11, 10, 11, 7, 11, 10, 10, 10), rules)
        view = act(service, view, "split")
        self.assertEqual(view.legal_actions, ("stand", "split"))
        view = act(service, view, "split")
        self.assertEqual(len(view.hands), 3)
        self.assertEqual(view.phase, Phase.COMPLETE)
        self.assertEqual(view.bankroll, Decimal("230.00"))

    def test_no_hole_card_early_surrender_needs_no_more_cards(self) -> None:
        rules = replace(
            GAME_DEFAULT_RULES,
            dealer_procedure=DealerProcedure.NO_HOLE_CARD,
            surrender=SurrenderRule.EARLY,
        )
        service, view = start_game((10, 11, 6), rules)
        view = act(service, view, "surrender")
        self.assertFalse(view.round_void)
        self.assertEqual(view.bankroll, Decimal("195.00"))

    def test_irrelevant_dealer_draws_do_not_void_resolved_hands(self) -> None:
        rules = replace(GAME_DEFAULT_RULES, dealer_procedure=DealerProcedure.NO_HOLE_CARD)
        service, view = start_game((10, 6, 6, 10), rules)
        view = act(service, view, "hit")
        self.assertFalse(view.round_void)
        self.assertEqual(view.bankroll, Decimal("190.00"))
        self.assertEqual(view.dealer_cards, (6,))
        _, view = start_game((11, 6, 10), rules)
        self.assertFalse(view.round_void)
        self.assertEqual(view.bankroll, Decimal("215.00"))


class ShoeAndMoneyTests(unittest.TestCase):
    def test_shoe_composition_and_cut_range(self) -> None:
        shoe = FiniteShoe(6, Random(5))
        dealt = []
        while not shoe.shuffle_pending:
            dealt.append(shoe.draw())
        self.assertGreaterEqual(shoe.remaining, 32)
        self.assertLessEqual(shoe.remaining, 62)
        while shoe.remaining:
            dealt.append(shoe.draw())
        self.assertEqual(len(dealt), 312)
        self.assertEqual(dealt.count(10), 96)
        self.assertEqual(dealt.count(11), 24)

    def test_cut_point_finishes_round_then_reshuffles(self) -> None:
        service, view = start_game((10, 6, 6, 10, 5), cut_index=4)
        self.assertTrue(view.shuffle_pending)
        self.assertEqual(view.shuffle_count, 0)
        view = act(service, view, "stand")
        self.assertFalse(view.round_void)
        self.assertEqual(view.dealer_cards, (6, 10, 5))
        self.assertEqual(view.shuffle_count, 0)
        view = service.start_round(view.session_id, expected_version=view.version)
        self.assertEqual(view.shuffle_count, 1)

    def test_actual_exhaustion_refunds_all_committed_bets(self) -> None:
        for cards, action in (
            ((10, 6, 6, 10), "stand"),
            ((5, 6, 6, 10), "double"),
            ((8, 6, 8, 10), "split"),
            ((8, 6, 8, 10, 3), "split"),
        ):
            with self.subTest(cards=cards, action=action):
                service, view = start_game(cards)
                view = act(service, view, action)
                self.assertTrue(view.round_void)
                self.assertEqual(view.bankroll, Decimal("200.00"))
                self.assertEqual(view.round_profit, 0)
                self.assertTrue(view.shuffle_pending)
                self.assertEqual(
                    sum(
                        (item.amount for item in service.get_transactions(view.session_id)),
                        Decimal(0),
                    ),
                    view.bankroll,
                )

    def test_funds_limit_actions_and_manual_replenishment_preserves_remainder(self) -> None:
        economy = GameEconomy(starting_bankroll=Decimal("15.00"))
        service, view = start_game((8, 10, 8, 7, 10, 10, 6, 7), economy=economy)
        self.assertNotIn("double", view.legal_actions)
        self.assertNotIn("split", view.legal_actions)
        view = act(service, view, "stand")
        self.assertEqual(view.bankroll, Decimal("5.00"))
        with self.assertRaises(ValueError):
            service.start_round(view.session_id, expected_version=view.version)
        self.assertEqual(service.get_view(view.session_id), view)
        view = service.refill_bankroll(view.session_id, expected_version=view.version)
        self.assertEqual(view.bankroll, Decimal("205.00"))
        view = service.start_round(view.session_id, expected_version=view.version)
        self.assertEqual(view.bankroll, Decimal("195.00"))
        self.assertEqual(view.replenishments, 1)
        self.assertEqual(
            sum(
                (item.amount for item in service.get_transactions(view.session_id)),
                Decimal(0),
            ),
            view.bankroll,
        )

    def test_money_parameters_and_game_only_settings(self) -> None:
        rules = update_rule(GAME_DEFAULT_RULES, "number_of_decks", "2", options=GAME_RULE_OPTIONS)
        self.assertEqual(rules.number_of_decks, 2)
        view = GameService().start_session(
            replace(rules, insurance_allowed=True, even_money_allowed=True)
        )
        self.assertFalse(view.rules.insurance_allowed)
        self.assertFalse(view.rules.even_money_allowed)
        for value in (Decimal(-1), Decimal("NaN"), Decimal("0.001")):
            with self.assertRaises(ValueError):
                GameEconomy(base_bet=value)

    def test_seeded_multi_round_accounting(self) -> None:
        service = GameService()
        view = service.start_session(rng=Random(15))
        for _ in range(100):
            if view.bankroll < view.economy.base_bet:
                view = service.refill_bankroll(view.session_id, expected_version=view.version)
            view = service.start_round(view.session_id, expected_version=view.version)
            while view.legal_actions:
                total = view.hands[view.active_hand].total
                action = "hit" if total < 17 and "hit" in view.legal_actions else "stand"
                view = act(service, view, action)
            ledger = service.get_transactions(view.session_id)
            self.assertEqual(sum((item.amount for item in ledger), Decimal(0)), view.bankroll)
            self.assertTrue(all(item.balance >= 0 for item in ledger))


class SessionAndCliTests(unittest.TestCase):
    def test_stale_duplicate_and_concurrent_actions(self) -> None:
        service, view = start_game((10, 10, 6, 7))

        def submit() -> str:
            try:
                act(service, view, "stand")
                return "accepted"
            except StaleGameRequest:
                return "stale"

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(
                list(pool.map(lambda _: submit(), range(2))), ["accepted", "stale"]
            )
        self.assertEqual(service.get_view(view.session_id).bankroll, Decimal("190.00"))

    def test_sessions_are_isolated_and_invalid_actions_do_not_charge(self) -> None:
        service = GameService()
        first, second = (
            service.start_session(rng=Random(1)),
            service.start_session(rng=Random(2)),
        )
        first = service.start_round(first.session_id, expected_version=first.version)
        with self.assertRaises(ValueError):
            act(service, first, "insurance")
        self.assertEqual(service.get_view(first.session_id), first)
        self.assertEqual(service.get_view(second.session_id).bankroll, Decimal("200.00"))

    def test_cli_deal_stand_and_exit(self) -> None:
        service = GameService()
        initial = service.start_session(shoe=FiniteShoe(6, ordered_cards=(10, 10, 9, 8)))
        answers = iter(("", "invalid", "stand"))
        output: list[str] = []
        view = run_game(
            service,
            initial,
            read=lambda _: next(answers),
            write=output.append,
            pause=lambda _: None,
            rounds=1,
        )
        self.assertEqual(view.bankroll, Decimal("210.00"))
        self.assertIn("[?]", "\n".join(output))
        self.assertIn("returned $20.00", "\n".join(output))

    def test_root_game_command_dispatch(self) -> None:
        from blackjack_trainer.cli import main

        with patch("blackjack_trainer.cli.game_main", return_value=0) as game:
            self.assertEqual(main(["game", "--defaults"]), 0)
            game.assert_called_once_with(["--defaults"])

    def test_cancelled_settings_do_not_create_a_game(self) -> None:
        from blackjack_trainer.game.cli import main

        with (
            patch("blackjack_trainer.game.cli.select_rules", return_value=None),
            patch("blackjack_trainer.game.cli.GameService") as service,
        ):
            self.assertEqual(main([]), 0)
            service.assert_not_called()


if __name__ == "__main__":
    unittest.main()
