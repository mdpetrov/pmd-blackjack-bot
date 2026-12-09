"""Terminal table layout, colors, settings flow, and clean JSON output."""

import io
import json
import re
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from unittest.mock import patch

from blackjack_trainer.presentation.terminal_tables import render_table, render_tables
from blackjack_trainer.rules import DEFAULT_RULES
from blackjack_trainer.theory.tables import (
    EVCell,
    EVRow,
    EVTable,
    TableKind,
    estimate_table,
)
from blackjack_trainer.theory.tables_cli import main


class RenderingTests(unittest.TestCase):
    def test_plain_layout_fits_terminal_and_has_all_columns(self) -> None:
        table = estimate_table(TableKind.SOFT)
        text = render_table(table, width=80)
        self.assertIn("SOFT HANDS", text)
        self.assertIn("A,2", text)
        self.assertIn("A,9", text)
        self.assertIn("S Stand", text)
        self.assertIn("EV = net return", text)
        self.assertNotIn("\033[", text)
        # All ten upcards are present once across the column-panel headings.
        headings = [line for line in text.splitlines() if line.startswith("| Hand")]
        upcards = [value.strip() for line in headings for value in line.split("|")[2:-1]]
        self.assertEqual(upcards, [str(card) for card in range(2, 11)] + ["A"])
        self.assertTrue(
            all(len(line) <= 80 for line in text.splitlines() if line.startswith(("|", "+")))
        )

    def test_color_does_not_change_visible_alignment_or_estimates(self) -> None:
        table = estimate_table(TableKind.PAIRS)
        plain = render_table(table, width=160)
        colored = render_table(table, width=160, color=True)
        self.assertIn("\033[97;45m", colored)
        self.assertIn("+15.37% P", plain)
        self.assertEqual(re.sub(r"\x1b\[[0-9;]*m", "", colored), plain)
        self.assertEqual(table.get_cell((6, 6), 6).best_action, "split")

    def test_tied_actions_remain_visible_without_color(self) -> None:
        cell = EVCell(6, (("stand", 0.1), ("hit", 0.1)), ("stand", "hit"))
        table = EVTable(TableKind.HARD, DEFAULT_RULES, (6,), (EVRow(11, (5, 6), (cell,)),), 1e-9)
        self.assertIn("+10.00% S/H", render_table(table))

    def test_empty_and_mixed_rule_tables(self) -> None:
        self.assertEqual(render_tables(()), "")
        with self.assertRaises(ValueError):
            render_table(estimate_table(TableKind.SOFT), width=0)
        original = estimate_table(TableKind.SOFT)
        changed = replace(original, rules=replace(DEFAULT_RULES, dealer_hit_soft_17=True))
        with self.assertRaises(ValueError):
            render_tables((original, changed))


class TableSettingsCommandTests(unittest.TestCase):
    def test_selected_settings_are_used_before_rendering(self) -> None:
        rules = replace(DEFAULT_RULES, dealer_hit_soft_17=True)
        output = io.StringIO()
        with (
            patch("blackjack_trainer.theory.tables_cli.select_rules", return_value=rules) as menu,
            redirect_stdout(output),
        ):
            self.assertEqual(main(["--kind", "hard", "--color", "never"]), 0)
        menu.assert_called_once()
        self.assertIn("Table settings", menu.call_args.kwargs["title"])
        self.assertIn("Dealer hits soft 17: yes", output.getvalue())
        self.assertIn("HARD TOTALS", output.getvalue())
        self.assertNotIn("SOFT HANDS", output.getvalue())

    def test_cancel_does_not_estimate_or_return_tables(self) -> None:
        with (
            patch("blackjack_trainer.theory.tables_cli.select_rules", return_value=None),
            patch("blackjack_trainer.theory.tables_cli.estimate_table") as estimate,
        ):
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(main([]), 0)
            self.assertEqual(output.getvalue(), "")
            estimate.assert_not_called()

    def test_json_with_interactive_settings_remains_clean(self) -> None:
        answers = iter(("dealer_hit_soft_17", "yes", "s"))
        output, prompts = io.StringIO(), io.StringIO()
        with (
            patch("builtins.input", side_effect=lambda: next(answers)),
            redirect_stdout(output),
            redirect_stderr(prompts),
        ):
            main(["--kind", "soft", "--format", "json"])
        data = json.loads(output.getvalue())
        self.assertTrue(data["tables"][0]["rules"]["dealer_hit_soft_17"])
        self.assertIn("Table settings", prompts.getvalue())
        self.assertNotIn("\033[", output.getvalue())

    def test_defaults_skip_settings_and_forced_color_is_available(self) -> None:
        output = io.StringIO()
        with patch("blackjack_trainer.theory.tables_cli.select_rules") as menu:
            with redirect_stdout(output):
                main(
                    [
                        "--kind",
                        "soft",
                        "--defaults",
                        "--color",
                        "always",
                        "--width",
                        "80",
                    ]
                )
            menu.assert_not_called()
        self.assertIn("\033[", output.getvalue())


if __name__ == "__main__":
    unittest.main()
