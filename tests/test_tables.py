"""EV table structure, rule isolation, action selection, and numerical ties."""

import io
import unittest
from contextlib import redirect_stdout
from dataclasses import FrozenInstanceError, replace
from typing import ClassVar
from unittest.mock import patch

from blackjack_trainer.cards import RANKS, hand_state
from blackjack_trainer.rules import DEFAULT_RULES, SurrenderRule
from blackjack_trainer.theory.strategy import StrategyResult, optimal_action
from blackjack_trainer.theory.tables import (
    EVTables,
    TableKind,
    _estimate_table,
    estimate_table,
    estimate_tables,
)


class TableTests(unittest.TestCase):
    tables: ClassVar[EVTables]

    @classmethod
    def setUpClass(cls) -> None:
        cls.tables = estimate_tables()

    def test_row_and_column_structure(self) -> None:
        self.assertEqual(tuple(row.key for row in self.tables.hard.rows), tuple(range(4, 21)))
        self.assertEqual(
            tuple(row.key for row in self.tables.soft.rows),
            tuple((11, card) for card in range(2, 10)),
        )
        self.assertEqual(
            tuple(row.key for row in self.tables.pairs.rows),
            tuple((card, card) for card in RANKS),
        )
        cells = 0
        for table in (self.tables.hard, self.tables.soft, self.tables.pairs):
            self.assertEqual(table.dealer_upcards, RANKS)
            self.assertEqual(table.rules, DEFAULT_RULES)
            for row in table.rows:
                self.assertEqual(tuple(cell.dealer_upcard for cell in row.cells), RANKS)
                self.assertEqual(len(row.player_hand), 2)
                cells += len(row.cells)
        self.assertEqual(cells, 350)

    def test_hard_rows_are_initial_hard_hands_and_exclude_splitting(self) -> None:
        for row in self.tables.hard.rows:
            self.assertEqual(hand_state(row.player_hand), (row.key, 0))
            for cell in row.cells:
                self.assertNotIn("split", dict(cell.action_evs))
        # 2,2 actually favors splitting against 6, but hard 4 must not use it.
        pair = self.tables.pairs.get_cell((2, 2), 6)
        hard = self.tables.hard.get_cell(4, 6)
        self.assertEqual(pair.best_action, "split")
        self.assertEqual(hard.best_action, "hit")
        self.assertLess(hard.best_ev, pair.best_ev)
        self.assertIn("double", dict(hard.action_evs))
        self.assertNotIn("split", dict(self.tables.hard.get_cell(20, 6).action_evs))

    def test_cells_match_strategy_for_grouped_and_exact_hands(self) -> None:
        cases = (
            (self.tables.hard, 11, (6, 5)),
            (self.tables.hard, 12, (6, 6)),
            (self.tables.soft, (11, 7), (11, 7)),
            (self.tables.pairs, (6, 6), (6, 6)),
            (self.tables.pairs, (11, 11), (11, 11)),
        )
        for table, key, hand in cases:
            for dealer in RANKS:
                expected = optimal_action(hand, (dealer,)).action_evs
                if table.kind is TableKind.HARD:
                    expected.pop("split", None)
                cell = table.get_cell(key, dealer)
                self.assertEqual(dict(cell.action_evs), expected)
                self.assertEqual(cell.best_ev, max(expected.values()))
                self.assertAlmostEqual(cell.ev_percent, cell.best_ev * 100)
                self.assertIn(cell.best_action, cell.best_actions)

    def test_rule_changes_are_applied_without_changing_original_snapshot(self) -> None:
        rules = replace(DEFAULT_RULES, max_split_hands=1, surrender=SurrenderRule.LATE)
        changed = estimate_tables(rules)
        cell = changed.pairs.get_cell((6, 6), 6)
        self.assertEqual(dict(cell.action_evs), optimal_action((6, 6), (6,), rules).action_evs)
        self.assertNotIn("split", dict(cell.action_evs))
        self.assertIn("surrender", dict(changed.hard.get_cell(16, 11).action_evs))
        self.assertEqual(changed.hard.rules, rules)
        self.assertEqual(self.tables.hard.rules, DEFAULT_RULES)
        self.assertEqual(self.tables.pairs.get_cell((6, 6), 6).best_action, "split")

    def test_cached_results_are_immutable_and_lookup_errors_are_clear(self) -> None:
        first = estimate_table(TableKind.HARD)
        self.assertIs(first, estimate_table(TableKind.HARD))
        with self.assertRaises(FrozenInstanceError):
            first.kind = TableKind.PAIRS
        with self.assertRaises(FrozenInstanceError):
            first.get_cell(4, 6).best_actions = ("split",)
        with self.assertRaises(KeyError):
            first.get_row(21)
        with self.assertRaises(KeyError):
            first.get_cell(4, 1)

    def test_numerical_ties_keep_unrounded_ev_and_tolerance_separate(self) -> None:
        _estimate_table.cache_clear()
        self.addCleanup(_estimate_table.cache_clear)
        solution = StrategyResult((("stand", 0.25), ("hit", 0.25 - 5e-10)))
        with patch("blackjack_trainer.theory.tables.optimal_action", return_value=solution):
            tolerant = estimate_table(TableKind.SOFT)
            exact = estimate_table(TableKind.SOFT, ev_tolerance=0)
        cell = tolerant.get_cell((11, 2), 2)
        self.assertEqual(cell.best_actions, ("stand", "hit"))
        self.assertEqual(exact.get_cell((11, 2), 2).best_actions, ("stand",))
        self.assertEqual(cell.action_evs, solution.values)
        self.assertEqual(cell.ev_percent, 25)

    def test_invalid_inputs(self) -> None:
        for kwargs, error in (
            ({"kind": "hard"}, TypeError),
            ({"kind": TableKind.HARD, "rules": None}, TypeError),
            ({"kind": TableKind.HARD, "ev_tolerance": True}, TypeError),
            ({"kind": TableKind.HARD, "ev_tolerance": "0.1"}, TypeError),
            ({"kind": TableKind.HARD, "ev_tolerance": -1}, ValueError),
            ({"kind": TableKind.HARD, "ev_tolerance": float("nan")}, ValueError),
            ({"kind": TableKind.HARD, "ev_tolerance": float("inf")}, ValueError),
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(error):
                estimate_table(**kwargs)

    def test_estimation_does_not_render_or_print(self) -> None:
        output = io.StringIO()
        with redirect_stdout(output):
            estimate_tables()
        self.assertEqual(output.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
