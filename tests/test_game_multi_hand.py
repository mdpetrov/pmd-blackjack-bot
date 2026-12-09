"""Multiple betting positions, independent split families, and between-round edits."""

import io
import unittest
from collections import Counter
from contextlib import redirect_stderr
from dataclasses import replace
from decimal import Decimal
from random import Random
from unittest.mock import patch

from blackjack_trainer.cards import CardValue
from blackjack_trainer.game.cli import main, run_game
from blackjack_trainer.game.models import (
    GAME_DEFAULT_ECONOMY,
    GAME_DEFAULT_RULES,
    GameEconomy,
    GameView,
    Phase,
)
from blackjack_trainer.game.service import GameService, StaleGameRequest
from blackjack_trainer.game.shoe import FiniteShoe
from blackjack_trainer.rules import (
    DealerBlackjackLoss,
    DealerProcedure,
    RuleSet,
    SurrenderRule,
)


def session(
    cards: tuple[CardValue, ...],
    *,
    base_hands: int = 2,
    rules: RuleSet = GAME_DEFAULT_RULES,
    economy: GameEconomy = GAME_DEFAULT_ECONOMY,
    cut_index: int | None = None,
) -> tuple[GameService, GameView]:
    service = GameService()
    initial = service.start_session(
        rules,
        base_hands=base_hands,
        economy=economy,
        shoe=FiniteShoe(
            rules.number_of_decks, Random(42), ordered_cards=cards, cut_index=cut_index
        ),
    )
    return service, initial


def deal(service: GameService, view: GameView) -> GameView:
    return service.start_round(view.session_id, expected_version=view.version)


def act(service: GameService, view: GameView, action: str) -> GameView:
    return service.submit_action(view.session_id, view.round_id, view.version, action)


class MultiHandRoundTests(unittest.TestCase):
    def test_round_robin_deal_one_dealer_and_reserve_finishes_round(self) -> None:
        service, view = session((2, 3, 4, 10, 5, 6, 7, 8, 2), base_hands=3, cut_index=7)
        view = deal(service, view)
        self.assertEqual([hand.cards for hand in view.hands], [(2, 5), (3, 6), (4, 7)])
        self.assertEqual([hand.base_hand_index for hand in view.hands], [0, 1, 2])
        self.assertEqual(view.bankroll, Decimal("170.00"))
        self.assertEqual(view.dealer_cards, (10,))
        self.assertIsNone(view.dealer_total)
        self.assertTrue(view.shuffle_pending)
        for expected_active in range(3):
            self.assertEqual(view.active_hand, expected_active)
            view = act(service, view, "stand")
        self.assertEqual(view.phase, Phase.COMPLETE)
        self.assertEqual(view.dealer_cards, (10, 8))
        self.assertEqual(view.cards_remaining, 1)
        self.assertEqual(view.shuffle_count, 0)
        self.assertFalse(view.round_void)
        self.assertEqual([event.kind for event in view.dealer_events], ["peek_clear", "reveal"])

    def test_each_base_hand_can_reach_its_own_split_limit(self) -> None:
        for base_hands in (1, 2, 3):
            for maximum in (1, 2, 4):
                with self.subTest(base_hands=base_hands, maximum=maximum):
                    cards = (
                        (8,) * base_hands
                        + (10,)
                        + (8,) * base_hands
                        + (7,)
                        + (8,) * (2 * base_hands * (maximum - 1))
                    )
                    service, view = session(
                        cards,
                        base_hands=base_hands,
                        rules=replace(GAME_DEFAULT_RULES, max_split_hands=maximum),
                    )
                    view = deal(service, view)
                    splits = 0
                    while view.phase is Phase.PLAYER:
                        action = "split" if "split" in view.legal_actions else "stand"
                        splits += action == "split"
                        view = act(service, view, action)
                    self.assertEqual(view.phase, Phase.COMPLETE)
                    self.assertFalse(view.round_void)
                    self.assertEqual(len(view.hands), base_hands * maximum)
                    self.assertEqual(
                        Counter(hand.base_hand_index for hand in view.hands),
                        {index: maximum for index in range(base_hands)},
                    )
                    self.assertEqual(splits, base_hands * (maximum - 1))
                    self.assertEqual(view.bankroll, Decimal(200 - 10 * base_hands * maximum))

    def test_split_deals_both_children_without_changing_other_base_hand(self) -> None:
        service, view = session((8, 5, 10, 8, 6, 8, 3, 2, 5))
        view = act(service, deal(service, view), "split")
        self.assertEqual([hand.cards for hand in view.hands], [(8, 3), (8, 2), (5, 6)])
        self.assertEqual([hand.base_hand_index for hand in view.hands], [0, 0, 1])
        self.assertEqual(view.cards_remaining, 1)
        self.assertEqual(view.bankroll, Decimal("170.00"))
        view = act(service, view, "hit")
        self.assertEqual([hand.cards for hand in view.hands], [(8, 3, 5), (8, 2), (5, 6)])

    def test_restricted_split_aces_keep_separate_family_limits(self) -> None:
        rules = replace(GAME_DEFAULT_RULES, max_split_hands=2, hit_split_aces=False)
        service, view = session((11, 11, 10, 11, 11, 7, 11, 10, 10, 10), rules=rules)
        view = act(service, deal(service, view), "split")
        self.assertEqual(view.active_hand, 2)
        self.assertEqual([hand.finished for hand in view.hands], [True, True, False])
        self.assertIn("split", view.legal_actions)
        view = act(service, view, "split")
        self.assertEqual(view.phase, Phase.COMPLETE)
        self.assertEqual(Counter(hand.base_hand_index for hand in view.hands), {0: 2, 1: 2})
        self.assertEqual(view.bankroll, Decimal("220.00"))

    def test_mixed_blackjack_does_not_finish_other_base_hands(self) -> None:
        for procedure in DealerProcedure:
            with self.subTest(procedure=procedure):
                cards = (11, 10, 9, 10, 10, 8, 7) + (
                    (5, 7) if procedure is DealerProcedure.NO_HOLE_CARD else (7, 5)
                )
                service, view = session(
                    cards,
                    base_hands=3,
                    rules=replace(GAME_DEFAULT_RULES, dealer_procedure=procedure),
                )
                view = deal(service, view)
                self.assertEqual(view.phase, Phase.PLAYER)
                self.assertEqual(view.active_hand, 1)
                self.assertTrue(view.hands[0].finished)
                self.assertEqual(view.bankroll, Decimal("170.00"))
                view = act(service, view, "stand")
                self.assertEqual(view.active_hand, 2)
                view = act(service, view, "hit")
                self.assertEqual(
                    [result.outcome for result in view.results],
                    ["blackjack", "win", "win"],
                )
                self.assertEqual(view.bankroll, Decimal("235.00"))

    def test_all_naturals_check_no_hole_card_blackjack_only_if_possible(self) -> None:
        for upcard, second, balance, remaining in (
            (10, 11, "200.00", 0),
            (6, 2, "230.00", 1),
        ):
            with self.subTest(upcard=upcard):
                service, view = session(
                    (11, 11, upcard, 10, 10, second),
                    rules=replace(
                        GAME_DEFAULT_RULES,
                        dealer_procedure=DealerProcedure.NO_HOLE_CARD,
                    ),
                )
                view = deal(service, view)
                self.assertEqual(view.phase, Phase.COMPLETE)
                self.assertEqual(view.bankroll, Decimal(balance))
                self.assertEqual(view.cards_remaining, remaining)

    def test_dealer_peek_blackjack_settles_all_bases_and_pushes_natural(self) -> None:
        service, view = session((11, 10, 9, 11, 10, 8, 7, 10), base_hands=3)
        view = deal(service, view)
        self.assertEqual(view.phase, Phase.COMPLETE)
        self.assertEqual(
            [result.outcome for result in view.results],
            ["push", "dealer_blackjack", "dealer_blackjack"],
        )
        self.assertEqual(view.bankroll, Decimal("180.00"))

    def test_deferred_blackjack_liability_preserves_each_original_wager(self) -> None:
        for procedure in (
            DealerProcedure.HOLE_CARD_NO_PEEK,
            DealerProcedure.NO_HOLE_CARD,
        ):
            for liability in DealerBlackjackLoss:
                for busted in (False, True):
                    with self.subTest(procedure=procedure, liability=liability, busted=busted):
                        cards = (
                            (8, 5, 10, 8, 6)
                            + (() if procedure is DealerProcedure.NO_HOLE_CARD else (11,))
                            + ((8 if busted else 2), 10, 10, 10)
                            + ((11,) if procedure is DealerProcedure.NO_HOLE_CARD else ())
                        )
                        rules = replace(
                            GAME_DEFAULT_RULES,
                            dealer_procedure=procedure,
                            dealer_blackjack_loss=liability,
                        )
                        service, view = session(cards, rules=rules)
                        view = deal(service, view)
                        for action in ("split", "double", "stand", "double"):
                            view = act(service, view, action)
                        expected = (
                            "150.00"
                            if liability is DealerBlackjackLoss.ALL_BETS
                            else (
                                "170.00"
                                if busted and liability is DealerBlackjackLoss.ORIGINAL_AND_BUSTED
                                else "180.00"
                            )
                        )
                        self.assertEqual(view.phase, Phase.COMPLETE)
                        self.assertFalse(view.round_void)
                        self.assertEqual(view.bankroll, Decimal(expected))

    def test_early_surrender_is_offered_per_hand_before_common_peek(self) -> None:
        service, view = session(
            (11, 10, 9, 11, 10, 6, 7, 10),
            base_hands=3,
            rules=replace(GAME_DEFAULT_RULES, surrender=SurrenderRule.EARLY),
        )
        view = deal(service, view)
        self.assertEqual(view.phase, Phase.EARLY_SURRENDER)
        self.assertEqual(view.active_hand, 1)  # A natural is never offered surrender.
        view = act(service, view, "surrender")
        self.assertEqual(view.phase, Phase.EARLY_SURRENDER)
        self.assertEqual(view.active_hand, 2)
        self.assertEqual(view.dealer_events, ())
        view = act(service, view, "continue")
        self.assertEqual(view.phase, Phase.COMPLETE)
        self.assertEqual(
            [result.outcome for result in view.results],
            ["push", "early_surrender", "dealer_blackjack"],
        )
        self.assertEqual(view.bankroll, Decimal("185.00"))

    def test_all_early_surrender_needs_no_dealer_draw(self) -> None:
        service, view = session(
            (10, 9, 11, 6, 7),
            rules=replace(
                GAME_DEFAULT_RULES,
                surrender=SurrenderRule.EARLY,
                dealer_procedure=DealerProcedure.NO_HOLE_CARD,
            ),
        )
        view = deal(service, view)
        for _ in range(2):
            view = act(service, view, "surrender")
        self.assertEqual(view.bankroll, Decimal("190.00"))
        self.assertEqual(view.dealer_cards, (11,))
        self.assertFalse(view.round_void)
        self.assertEqual(view.dealer_events, ())

    def test_continue_all_early_decisions_returns_to_first_playable_hand(self) -> None:
        service, view = session(
            (10, 9, 11, 6, 7, 7),
            rules=replace(GAME_DEFAULT_RULES, surrender=SurrenderRule.EARLY),
        )
        view = deal(service, view)
        for _ in range(2):
            view = act(service, view, "continue")
        self.assertEqual(view.phase, Phase.PLAYER)
        self.assertEqual(view.active_hand, 0)
        self.assertEqual([event.kind for event in view.dealer_events], ["peek_clear"])

    def test_late_surrender_on_all_bases_checks_deferred_blackjack(self) -> None:
        for procedure in (
            DealerProcedure.HOLE_CARD_NO_PEEK,
            DealerProcedure.NO_HOLE_CARD,
        ):
            for second, expected in ((11, "180.00"), (9, "190.00")):
                with self.subTest(procedure=procedure, second=second):
                    service, view = session(
                        (10, 9, 10, 6, 7, second),
                        rules=replace(
                            GAME_DEFAULT_RULES,
                            surrender=SurrenderRule.LATE,
                            dealer_procedure=procedure,
                        ),
                    )
                    view = deal(service, view)
                    for _ in range(2):
                        view = act(service, view, "surrender")
                    self.assertEqual(view.phase, Phase.COMPLETE)
                    self.assertEqual(view.dealer_cards, (10, second))
                    self.assertEqual(view.bankroll, Decimal(expected))
                    self.assertFalse(view.round_void)

    def test_initial_deal_and_partial_split_exhaustion_refund_every_bet(self) -> None:
        for cards, count, split in (
            ((8,), 3, False),
            ((8, 10, 10, 8, 7), 2, False),
            ((8, 10, 10, 8, 7, 8, 2), 2, True),
        ):
            with self.subTest(cards=cards):
                service, view = session(cards, base_hands=count)
                view = deal(service, view)
                if split:
                    view = act(service, view, "split")
                self.assertTrue(view.round_void)
                self.assertEqual(view.bankroll, Decimal("200.00"))
                self.assertEqual(view.round_profit, 0)
                self.assertEqual(len(view.results), count + int(split))
                self.assertEqual(
                    sum(
                        (entry.amount for entry in service.get_transactions(view.session_id)),
                        Decimal(0),
                    ),
                    view.bankroll,
                )


class MultiHandSelectionTests(unittest.TestCase):
    def test_count_is_bounded_and_changes_only_between_rounds(self) -> None:
        cards = (10, 9, 10, 8, 9, 7, 2, 3, 4, 10, 5, 6, 7, 8)
        service, initial = session(cards, base_hands=1)
        for invalid in (0, 4, -1, True, 2.0, "2"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                service.set_base_hands(
                    initial.session_id, invalid, expected_version=initial.version
                )
            self.assertEqual(service.get_view(initial.session_id), initial)
        selected = service.set_base_hands(initial.session_id, 2, expected_version=initial.version)
        self.assertEqual(selected.cards_remaining, initial.cards_remaining)
        self.assertEqual(selected.bankroll, initial.bankroll)
        with self.assertRaises(StaleGameRequest):
            service.set_base_hands(initial.session_id, 3, expected_version=initial.version)
        view = deal(service, selected)
        with self.assertRaises(ValueError):
            service.set_base_hands(view.session_id, 3, expected_version=view.version)
        self.assertEqual(service.get_view(view.session_id), view)
        for _ in range(2):
            view = act(service, view, "stand")
        self.assertEqual(view.bankroll, Decimal("220.00"))
        selected = service.set_base_hands(view.session_id, 3, expected_version=view.version)
        self.assertEqual(selected.bankroll, view.bankroll)
        self.assertEqual(selected.cards_remaining, view.cards_remaining)
        self.assertEqual(len(deal(service, selected).hands), 3)

    def test_insufficient_total_stake_requires_reducing_count_without_mutation(
        self,
    ) -> None:
        service, view = session(
            (10, 9, 10, 8, 9, 7),
            base_hands=3,
            economy=GameEconomy(starting_bankroll=Decimal("25.00")),
        )
        with self.assertRaisesRegex(ValueError, "(?i)reduce the base hand count"):
            deal(service, view)
        self.assertEqual(service.get_view(view.session_id), view)
        self.assertEqual(len(service.get_transactions(view.session_id)), 1)
        view = service.set_base_hands(view.session_id, 2, expected_version=view.version)
        view = deal(service, view)
        self.assertEqual(view.bankroll, Decimal("5.00"))
        self.assertEqual(view.replenishments, 0)

    def test_below_one_bet_requires_manual_refill_before_funding_selected_hands(self) -> None:
        service, view = session(
            (2, 3, 4, 10, 5, 6, 7, 8),
            base_hands=3,
            economy=GameEconomy(starting_bankroll=Decimal("5.00")),
        )
        with self.assertRaises(ValueError):
            deal(service, view)
        self.assertEqual(service.get_view(view.session_id), view)
        view = service.refill_bankroll(view.session_id, expected_version=view.version)
        self.assertEqual(view.bankroll, Decimal("205.00"))
        view = deal(service, view)
        self.assertEqual(view.bankroll, Decimal("175.00"))
        self.assertEqual(view.replenishments, 1)

    def test_seeded_accounting_with_changing_base_hand_count(self) -> None:
        service = GameService()
        view = service.start_session(rng=Random(27))
        for round_index in range(90):
            if view.bankroll < view.economy.base_bet:
                view = service.refill_bankroll(view.session_id, expected_version=view.version)
            selected = round_index % 3 + 1
            if view.bankroll >= view.economy.base_bet:
                selected = min(selected, int(view.bankroll // view.economy.base_bet))
            view = service.set_base_hands(view.session_id, selected, expected_version=view.version)
            view = deal(service, view)
            while view.legal_actions:
                total = view.hands[view.active_hand].total
                view = act(
                    service,
                    view,
                    "hit" if total < 17 and "hit" in view.legal_actions else "stand",
                )
            entries = service.get_transactions(view.session_id)
            self.assertEqual(sum((entry.amount for entry in entries), Decimal(0)), view.bankroll)
            self.assertTrue(all(entry.balance >= 0 for entry in entries))


class MultiHandCliTests(unittest.TestCase):
    def test_cli_changes_count_between_rounds_and_labels_base_families(self) -> None:
        service, initial = session((10, 9, 10, 8, 9, 7, 2, 3, 4, 10, 5, 6, 7, 8), base_hands=1)
        answers = iter(("hands 2", "", "stand", "stand", "hands 3", "", "stand", "stand", "stand"))
        output: list[str] = []
        final = run_game(
            service,
            initial,
            read=lambda _: next(answers),
            write=output.append,
            pause=lambda _: None,
            rounds=2,
        )
        transcript = "\n".join(output)
        self.assertEqual(final.base_hands, 3)
        self.assertEqual(final.rounds_played, 2)
        self.assertEqual(final.bankroll, Decimal("190.00"))
        self.assertIn("Base hands: 2; maximum hands after splits: 8", transcript)
        self.assertIn("Base hands: 3; maximum hands after splits: 12", transcript)
        self.assertIn("Hand 3 (base 3):", transcript)
        self.assertEqual(transcript.count("Shoe:"), 2)

    def test_cli_handles_bad_count_and_unaffordable_round_before_dealing(self) -> None:
        service, initial = session(
            (10, 9, 10, 8, 9, 7),
            base_hands=3,
            economy=GameEconomy(starting_bankroll=Decimal("25.00")),
        )
        answers = iter(("hands 4", "hands", "", "hands 2", "", "hands 1", "stand", "stand"))
        output: list[str] = []
        final = run_game(
            service,
            initial,
            read=lambda _: next(answers),
            write=output.append,
            pause=lambda _: None,
            rounds=1,
        )
        self.assertEqual(final.base_hands, 2)
        self.assertEqual(final.rounds_played, 1)
        self.assertEqual(final.bankroll, Decimal("45.00"))
        self.assertIn("reduce the base hand count", "\n".join(output).lower())
        self.assertIn("Select a listed action number or name.", "\n".join(output))

    def test_cli_initial_count_flag_is_forwarded_and_bounded(self) -> None:
        with patch("blackjack_trainer.game.cli.run_game") as run:
            self.assertEqual(main(["--defaults", "--hands", "3"]), 0)
            self.assertEqual(run.call_args.args[1].base_hands, 3)
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exited:
            main(["--defaults", "--hands", "4"])
        self.assertEqual(exited.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
