"""Dedicated table command, JSON output, and backward-compatible dispatch."""

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from blackjack_trainer.cli import main
from blackjack_trainer.theory.tables_cli import main as tables_main


class CommandTests(unittest.TestCase):
    def test_selected_table_json_contains_estimates_and_rule_snapshot(self) -> None:
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(
                main(["tables", "--kind", "pairs", "--format", "json", "--defaults"]), 0
            )
        payload = json.loads(output.getvalue())
        self.assertEqual(payload["model"], "infinite_deck")
        self.assertEqual(len(payload["tables"]), 1)
        table = payload["tables"][0]
        self.assertEqual(table["kind"], "pairs")
        self.assertEqual(len(table["rows"]), 10)
        self.assertEqual(table["dealer_upcards"], list(range(2, 12)))
        self.assertEqual(table["rules"]["blackjack_payout"], {"numerator": 3, "denominator": 2})
        cell = next(
            cell
            for row in table["rows"]
            if row["key"] == [6, 6]
            for cell in row["cells"]
            if cell["dealer_upcard"] == 6
        )
        self.assertEqual(cell["best_action"], "split")
        self.assertIn("split", cell["best_actions"])
        self.assertEqual(cell["best_ev"], cell["action_evs"]["split"])
        self.assertAlmostEqual(cell["ev_percent"], cell["best_ev"] * 100)

    def test_default_command_outputs_all_three_tables(self) -> None:
        output = io.StringIO()
        with redirect_stdout(output):
            tables_main(["--format", "json", "--defaults"])
        tables = json.loads(output.getvalue())["tables"]
        self.assertEqual([table["kind"] for table in tables], ["hard", "soft", "pairs"])
        self.assertEqual([len(table["rows"]) for table in tables], [17, 8, 10])

    def test_invalid_kind_and_tolerance_are_argument_errors(self) -> None:
        for args in (
            ["--kind", "unknown"],
            ["--ev-tolerance", "-1"],
            ["--ev-tolerance", "nan"],
        ):
            with (
                self.subTest(args=args),
                redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit) as error,
            ):
                tables_main(args)
            self.assertEqual(error.exception.code, 2)

    def test_explicit_and_legacy_practice_arguments_are_preserved(self) -> None:
        for args, forwarded in (
            ([], []),
            (["--questions", "2"], ["--questions", "2"]),
            (["practice", "-q", "2"], ["-q", "2"]),
        ):
            with (
                self.subTest(args=args),
                patch("blackjack_trainer.cli.practice_main", return_value=0) as practice,
            ):
                self.assertEqual(main(args), 0)
                practice.assert_called_once_with(forwarded)

    def test_help_and_unknown_command_do_not_start_practice(self) -> None:
        with patch("blackjack_trainer.cli.practice_main") as practice:
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(main(["--help"]), 0)
            self.assertIn("tables", output.getvalue())
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
                main(["unknown"])
            self.assertEqual(error.exception.code, 2)
            practice.assert_not_called()


if __name__ == "__main__":
    unittest.main()
