"""Dealer events, hidden-card safety, timed CLI sequencing, and shoe counters."""

import unittest
from dataclasses import replace

from blackjack_trainer.game.cli import run_game
from blackjack_trainer.game.models import GAME_DEFAULT_RULES, Phase
from blackjack_trainer.game.service import GameService
from blackjack_trainer.game.shoe import FiniteShoe
from blackjack_trainer.rules import DealerProcedure, SurrenderRule


class DealerPresentationTests(unittest.TestCase):
    def test_public_peek_does_not_expose_hole_and_each_draw_has_score_and_count(
        self,
    ) -> None:
        service = GameService()
        view = service.start_session(shoe=FiniteShoe(6, ordered_cards=(10, 11, 8, 2, 2, 3)))
        view = service.start_round(view.session_id, expected_version=view.version)
        self.assertEqual(len(view.dealer_events), 1)
        self.assertEqual(view.dealer_events[0].kind, "peek_clear")
        self.assertEqual(view.dealer_events[0].cards, (11,))
        self.assertEqual(view.dealer_cards, (11,))
        final = service.submit_action(view.session_id, view.round_id, view.version, "stand")
        steps = final.dealer_events[1:]
        self.assertEqual([step.kind for step in steps], ["reveal", "draw", "draw"])
        self.assertEqual(
            [(step.total, step.soft) for step in steps],
            [(13, True), (15, True), (18, True)],
        )
        self.assertEqual([step.cards_remaining for step in steps], [2, 1, 0])
        self.assertEqual(view.dealer_events[0].cards, (11,))

    def test_cli_orders_draws_results_then_bankroll_with_one_second_pauses(
        self,
    ) -> None:
        service = GameService()
        initial = service.start_session(shoe=FiniteShoe(6, ordered_cards=(10, 11, 8, 2, 2, 3)))
        answers = iter(("", "stand"))
        events: list[tuple[str, str | float]] = []
        final = run_game(
            service,
            initial,
            rounds=1,
            read=lambda _: next(answers),
            write=lambda text: events.append(("write", text)),
            pause=lambda seconds: events.append(("pause", seconds)),
        )
        transcript = "\n".join(str(value) for kind, value in events if kind == "write")
        self.assertEqual(final.phase, Phase.COMPLETE)
        self.assertIn("Dealer reveals hole card: [A] [2] (3/13)", transcript)
        self.assertEqual(transcript.count("Dealer: [A] [?]"), 1)
        self.assertIn("Dealer draws: [A] [2] [2] (5/15)", transcript)
        self.assertIn("Dealer draws: [A] [2] [2] [3] (8/18)", transcript)
        self.assertIn("Round 1 | Bankroll: $190.00 | Shoe: 6", transcript)
        self.assertEqual(transcript.count("Shoe:"), 1)
        self.assertNotIn("does not have blackjack", transcript)
        draw_indices = [
            index
            for index, (kind, value) in enumerate(events)
            if kind == "write" and str(value).startswith(("Dealer draws:", "Dealer reveals"))
        ]
        result_index = next(
            index
            for index, (kind, value) in enumerate(events)
            if kind == "write" and "returned $" in str(value)
        )
        money_index = next(
            index
            for index, (kind, value) in enumerate(events)
            if kind == "write" and str(value).startswith("Available bankroll:")
        )
        self.assertLess(max(draw_indices), result_index)
        self.assertLess(result_index, money_index)
        for index in (*draw_indices, result_index, money_index):
            self.assertEqual(events[index - 1], ("pause", 1.0))
        self.assertTrue(all(value == 1.0 for kind, value in events if kind == "pause"))

    def test_no_peek_and_early_surrender_do_not_claim_negative_check(self) -> None:
        for procedure in (
            DealerProcedure.HOLE_CARD_NO_PEEK,
            DealerProcedure.NO_HOLE_CARD,
        ):
            rules = replace(GAME_DEFAULT_RULES, dealer_procedure=procedure)
            service = GameService()
            view = service.start_session(rules, shoe=FiniteShoe(6, ordered_cards=(10, 11, 8, 7)))
            view = service.start_round(view.session_id, expected_version=view.version)
            self.assertFalse(any(step.kind == "peek_clear" for step in view.dealer_events))
            view = service.submit_action(view.session_id, view.round_id, view.version, "stand")
            self.assertFalse(any(step.kind == "peek_clear" for step in view.dealer_events))
        rules = replace(GAME_DEFAULT_RULES, surrender=SurrenderRule.EARLY)
        for action in ("surrender", "continue"):
            service = GameService()
            view = service.start_session(rules, shoe=FiniteShoe(6, ordered_cards=(10, 11, 8, 7)))
            view = service.start_round(view.session_id, expected_version=view.version)
            self.assertEqual(view.dealer_events, ())
            view = service.submit_action(view.session_id, view.round_id, view.version, action)
            self.assertEqual(
                any(step.kind == "peek_clear" for step in view.dealer_events),
                action == "continue",
            )

    def test_no_hole_card_announces_blackjack_check_before_player_payout(self) -> None:
        rules = replace(GAME_DEFAULT_RULES, dealer_procedure=DealerProcedure.NO_HOLE_CARD)
        for upcard, second, outcome in (
            (11, 10, "push"),
            (10, 11, "push"),
            (11, 6, "blackjack"),
            (10, 6, "blackjack"),
        ):
            with self.subTest(upcard=upcard, second=second):
                service = GameService()
                initial = service.start_session(
                    rules, shoe=FiniteShoe(6, ordered_cards=(11, upcard, 10, second, 2))
                )
                output: list[str] = []
                final = run_game(
                    service,
                    initial,
                    rounds=1,
                    read=lambda _: "",
                    write=output.append,
                    pause=lambda _: None,
                )
                transcript = "\n".join(output)
                self.assertEqual(final.results[0].outcome, outcome)
                self.assertEqual(final.dealer_cards, (upcard, second))
                self.assertLess(transcript.index("Dealer draws:"), transcript.index("returned $"))
                if outcome == "push":
                    message = "Dealer has blackjack!"
                    self.assertLess(transcript.index("Dealer draws:"), transcript.index(message))
                    self.assertLess(transcript.index(message), transcript.index("returned $"))
                else:
                    self.assertNotIn("Dealer has blackjack", transcript)
                    self.assertIn("returned $25.00", transcript)
                self.assertNotIn("checked the hole card", transcript)
                self.assertEqual(transcript.count("Dealer draws:"), 1)
                self.assertEqual(transcript.count("Shoe:"), 1)

    def test_automatic_blackjack_shows_safe_upcard_without_unnecessary_draw(self) -> None:
        rules = replace(GAME_DEFAULT_RULES, dealer_procedure=DealerProcedure.NO_HOLE_CARD)
        service = GameService()
        initial = service.start_session(rules, shoe=FiniteShoe(6, ordered_cards=(11, 6, 10, 10)))
        output: list[str] = []
        run_game(
            service,
            initial,
            rounds=1,
            read=lambda _: "",
            write=output.append,
            pause=lambda _: None,
        )
        transcript = "\n".join(output)
        self.assertIn("Dealer: [6]", output)
        self.assertNotIn("Dealer: [6] (", transcript)
        self.assertNotIn("Dealer draws:", transcript)
        self.assertLess(transcript.index("Dealer: [6]"), transcript.index("returned $25.00"))

    def test_round_events_reset_before_next_deal(self) -> None:
        service = GameService()
        view = service.start_session(shoe=FiniteShoe(6, ordered_cards=(10, 11, 8, 8, 10, 9, 7, 10)))
        view = service.start_round(view.session_id, expected_version=view.version)
        view = service.submit_action(view.session_id, view.round_id, view.version, "stand")
        self.assertTrue(view.dealer_events)
        view = service.start_round(view.session_id, expected_version=view.version)
        self.assertEqual(view.dealer_events, ())
        self.assertEqual(view.dealer_cards, (9,))

    def test_round_start_count_excludes_reserve_and_is_printed_once_per_round(
        self,
    ) -> None:
        service = GameService()
        shoe = FiniteShoe(6, ordered_cards=(10, 10, 9, 8, 10, 10, 9, 8), cut_index=6)
        initial = service.start_session(shoe=shoe)
        answers = iter(("", "stand", "", "stand"))
        output: list[str] = []
        final = run_game(
            service,
            initial,
            rounds=2,
            read=lambda _: next(answers),
            write=output.append,
            pause=lambda _: None,
        )
        transcript = "\n".join(output)
        self.assertEqual(transcript.count("Shoe:"), 2)
        self.assertIn("Round 1 | Bankroll: $190.00 | Shoe: 6", transcript)
        self.assertIn("Round 2 | Bankroll: $200.00 | Shoe: 2", transcript)
        self.assertNotIn("Shoe: 8", transcript)
        self.assertEqual(final.round_start_cards_remaining, 2)
        self.assertEqual(shoe.playable_remaining, 0)
        self.assertFalse(final.round_void)

    def test_cut_reserve_is_still_available_to_finish_current_round(self) -> None:
        shoe = FiniteShoe(6, ordered_cards=(10, 6, 6, 10, 5), cut_index=4)
        service = GameService()
        initial = service.start_session(shoe=shoe)
        view = service.start_round(initial.session_id, expected_version=initial.version)
        self.assertEqual(view.round_start_cards_remaining, 4)
        self.assertEqual(view.cards_remaining, 1)
        self.assertEqual(shoe.playable_remaining, 0)
        view = service.submit_action(view.session_id, view.round_id, view.version, "stand")
        self.assertFalse(view.round_void)
        self.assertEqual(view.dealer_cards, (6, 10, 5))
        view = service.start_round(view.session_id, expected_version=view.version)
        self.assertGreaterEqual(view.round_start_cards_remaining, 250)
        self.assertLessEqual(view.round_start_cards_remaining, 280)
        self.assertEqual(view.cards_remaining, 308)
        self.assertEqual(view.shuffle_count, 1)


if __name__ == "__main__":
    unittest.main()
