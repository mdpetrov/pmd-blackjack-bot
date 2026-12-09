"""Rule editing, startup-menu input handling, and CLI session integration."""

import io
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from fractions import Fraction
from unittest.mock import patch

from blackjack_trainer.practice.cli import main
from blackjack_trainer.practice.settings import update_rule
from blackjack_trainer.practice.settings_cli import select_rules
from blackjack_trainer.rules import (
    DEFAULT_RULES,
    DealerBlackjackLoss,
    DealerProcedure,
    SurrenderRule,
)


class RuleEditingTests(unittest.TestCase):
    def test_supported_value_types(self) -> None:
        changes = (
            ("dealer_hit_soft_17", "yes", True),
            ("dealer_procedure", "no_hole_card", DealerProcedure.NO_HOLE_CARD),
            (
                "dealer_blackjack_loss",
                "original_only",
                DealerBlackjackLoss.ORIGINAL_ONLY,
            ),
            ("blackjack_payout", "6:5", Fraction(6, 5)),
            ("double_totals", "11,9,10,9", (9, 10, 11)),
            ("double_totals", "none", ()),
            ("double_totals", "any", tuple(range(4, 22))),
            ("max_split_hands", "2", 2),
            ("surrender", "late", SurrenderRule.LATE),
            ("dealer_procedure", "2", DealerProcedure.HOLE_CARD_NO_PEEK),
        )
        for field, text, expected in changes:
            with self.subTest(field=field, text=text):
                result = update_rule(DEFAULT_RULES, field, text)
                self.assertEqual(getattr(result, field), expected)
        self.assertFalse(DEFAULT_RULES.dealer_hit_soft_17)
        self.assertEqual(DEFAULT_RULES.surrender, SurrenderRule.NONE)

    def test_resplit_dependencies_are_consistent(self) -> None:
        disabled = update_rule(DEFAULT_RULES, "resplit_pairs", "no")
        self.assertFalse(disabled.resplit_pairs)
        self.assertFalse(disabled.resplit_aces)
        enabled = update_rule(disabled, "resplit_aces", "yes")
        self.assertTrue(enabled.resplit_pairs)
        self.assertTrue(enabled.resplit_aces)

    def test_invalid_values_do_not_change_defaults(self) -> None:
        for field, text in (
            ("max_split_hands", "0"),
            ("blackjack_payout", "0:1"),
            ("blackjack_payout", "3:0"),
            ("blackjack_payout", "invalid"),
            ("double_totals", "3,10"),
            ("double_totals", ","),
            ("dealer_hit_soft_17", "maybe"),
            ("surrender", "unknown"),
            ("number_of_decks", "8"),
        ):
            with self.subTest(field=field, text=text), self.assertRaises(ValueError):
                update_rule(DEFAULT_RULES, field, text)


class SettingsMenuTests(unittest.TestCase):
    def test_accepts_defaults_and_edits_before_starting(self) -> None:
        self.assertEqual(select_rules(read=lambda _: "", write=lambda _: None), DEFAULT_RULES)
        answers = iter(("1", "yes", "surrender", "late", "s"))
        output: list[str] = []
        rules = select_rules(read=lambda _: next(answers), write=output.append)
        self.assertTrue(rules.dealer_hit_soft_17)
        self.assertEqual(rules.surrender, SurrenderRule.LATE)
        self.assertIn("Updated", "\n".join(output))

    def test_invalid_selection_and_value_retry_without_losing_edits(self) -> None:
        answers = iter(("unknown", "max_split_hands", "0", "2", "s"))
        output: list[str] = []
        rules = select_rules(read=lambda _: next(answers), write=output.append)
        self.assertEqual(rules.max_split_hands, 2)
        self.assertIn("Invalid value:", "\n".join(output))

    def test_reset_and_back(self) -> None:
        answers = iter(("1", "yes", "r", "surrender", "back", "s"))
        rules = select_rules(read=lambda _: next(answers), write=lambda _: None)
        self.assertEqual(rules, DEFAULT_RULES)

    def test_quit_eof_and_interrupt_cancel(self) -> None:
        for exit_mode in ("q", "eof", "interrupt"):

            def read(prompt: str, exit_mode: str = exit_mode) -> str:
                if exit_mode == "eof":
                    raise EOFError
                if exit_mode == "interrupt":
                    raise KeyboardInterrupt
                return exit_mode

            self.assertIsNone(select_rules(read=read, write=lambda _: None))

    def test_cli_passes_selected_rules_to_session(self) -> None:
        selected = replace(DEFAULT_RULES, dealer_hit_soft_17=True)
        with (
            patch("blackjack_trainer.practice.cli.select_rules", return_value=selected) as menu,
            patch("blackjack_trainer.practice.cli.run_session") as run,
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(main(["--questions", "3"]), 0)
            menu.assert_called_once()
            self.assertEqual(run.call_args.kwargs["rules"], selected)
            self.assertEqual(run.call_args.args[1], 3)

    def test_cancel_does_not_start_and_defaults_flag_skips_menu(self) -> None:
        with (
            patch("blackjack_trainer.practice.cli.select_rules", return_value=None),
            patch("blackjack_trainer.practice.cli.run_session") as run,
        ):
            self.assertEqual(main([]), 0)
            run.assert_not_called()
        with (
            patch("blackjack_trainer.practice.cli.select_rules") as menu,
            patch("blackjack_trainer.practice.cli.run_session") as run,
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(main(["--defaults"]), 0)
            menu.assert_not_called()
            self.assertEqual(run.call_args.kwargs["rules"], DEFAULT_RULES)


if __name__ == "__main__":
    unittest.main()
