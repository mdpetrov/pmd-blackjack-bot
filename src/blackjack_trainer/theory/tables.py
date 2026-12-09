"""Estimate immutable EV tables without formatting, colors, or terminal I/O.

Rows represent initial two-card hands. Hard totals exclude splitting, even for
4 (2,2) and 20 (10,10). In the infinite-deck model, other non-pair combinations
of a hard total have the same action EVs as the chosen representative. Soft and
pair tables preserve their actual two-card values. Dealer columns run 2..10,A.

EVs follow strategy.py's inferred peek/early-surrender timing and are net profit
per original wager, not win probabilities. Tables keep the supplied rules
snapshot. The strategy engine still ignores deck count for numerical estimates.
"""

from dataclasses import dataclass, replace
from enum import StrEnum
from functools import lru_cache
from math import isclose, isfinite

from blackjack_trainer.cards import RANKS, CardValue
from blackjack_trainer.rules import DEFAULT_RULES, RuleSet
from blackjack_trainer.theory.strategy import Action, optimal_action

type RowKey = int | tuple[CardValue, CardValue]


class TableKind(StrEnum):
    """The three independent player-hand table layouts."""

    HARD = "hard"
    SOFT = "soft"
    PAIRS = "pairs"


@dataclass(frozen=True, slots=True)
class EVCell:
    """One dealer-upcard evaluation, keeping every legal action's unrounded EV.

    best_actions includes numerical ties within the requested absolute tolerance.
    best_action selects the actual maximum, breaking exact ties in engine order.
    Renderers can map these action names to their own colors and abbreviations.
    """

    dealer_upcard: CardValue
    action_evs: tuple[tuple[Action, float], ...]
    best_actions: tuple[Action, ...]

    @property
    def best_action(self) -> Action:
        return max(self.action_evs, key=lambda item: item[1])[0]

    @property
    def best_ev(self) -> float:
        return max(value for _, value in self.action_evs)

    @property
    def ev_percent(self) -> float:
        """Net return as a percentage of the original wager, without rounding."""
        return self.best_ev * 100


@dataclass(frozen=True, slots=True)
class EVRow:
    """A total or exact-card row, plus the two-card hand used for estimation.

    key is an integer for hard totals and a card tuple for soft/pair rows.
    player_hand is only a representative for hard rows, with splitting disabled.
    cells follow the parent table's dealer_upcards order.
    """

    key: RowKey
    player_hand: tuple[CardValue, CardValue]
    cells: tuple[EVCell, ...]

    def get_cell(self, dealer_upcard: CardValue) -> EVCell:
        """Look up an upcard; raise KeyError when it is absent."""
        for cell in self.cells:
            if cell.dealer_upcard == dealer_upcard:
                return cell
        raise KeyError(dealer_upcard)


@dataclass(frozen=True, slots=True)
class EVTable:
    """One table and its immutable configuration; contains no presentation data."""

    kind: TableKind
    rules: RuleSet
    dealer_upcards: tuple[CardValue, ...]
    rows: tuple[EVRow, ...]
    ev_tolerance: float

    def get_row(self, key: RowKey) -> EVRow:
        """Look up a hard total or exact-card tuple; raise KeyError if absent."""
        for row in self.rows:
            if row.key == key:
                return row
        raise KeyError(key)

    def get_cell(self, row_key: RowKey, dealer_upcard: CardValue) -> EVCell:
        """Look up a cell by its player row and dealer upcard."""
        return self.get_row(row_key).get_cell(dealer_upcard)


@dataclass(frozen=True, slots=True)
class EVTables:
    """Separate hard, soft, and pair tables estimated from the same rules."""

    hard: EVTable
    soft: EVTable
    pairs: EVTable


def estimate_table(
    kind: TableKind,
    rules: RuleSet = DEFAULT_RULES,
    *,
    ev_tolerance: float = 1e-9,
) -> EVTable:
    """Estimate one infinite-deck table without rendering.

    HARD: totals 4..20, with splitting excluded and other legal actions retained.
    SOFT: A,2 through A,9. PAIRS: 2,2 through 10,10 and A,A, including splitting.
    All have ten dealer columns in order 2..10,A. ev_tolerance is the absolute
    tolerance for identifying tied optimal actions; it never rounds stored EVs.

    Completed tables use a bounded in-memory LRU cache keyed by kind, full rules
    snapshot, and tolerance. No disk cache is written. Invalid rule/kind/tolerance
    types raise TypeError; negative/non-finite tolerance raises ValueError.
    """
    if not isinstance(kind, TableKind):
        raise TypeError("kind must be a TableKind")
    if not isinstance(rules, RuleSet):
        raise TypeError("rules must be a RuleSet")
    if isinstance(ev_tolerance, bool) or not isinstance(ev_tolerance, (int, float)):
        raise TypeError("ev_tolerance must be a number")
    tolerance = float(ev_tolerance)
    if not isfinite(tolerance) or tolerance < 0:
        raise ValueError("ev_tolerance must be finite and non-negative")
    return _estimate_table(kind, rules, tolerance)


def estimate_tables(rules: RuleSet = DEFAULT_RULES, *, ev_tolerance: float = 1e-9) -> EVTables:
    """Estimate the 17 hard, 8 soft, and 10 pair rows (350 cells in total)."""
    return EVTables(
        estimate_table(TableKind.HARD, rules, ev_tolerance=ev_tolerance),
        estimate_table(TableKind.SOFT, rules, ev_tolerance=ev_tolerance),
        estimate_table(TableKind.PAIRS, rules, ev_tolerance=ev_tolerance),
    )


def _player_rows(
    kind: TableKind,
) -> tuple[tuple[RowKey, tuple[CardValue, CardValue]], ...]:
    """Create ordered row keys and valid initial two-card representatives."""
    if kind is TableKind.HARD:
        return tuple(
            (
                total,
                next(
                    (first, second)
                    for first in RANKS
                    for second in RANKS
                    if first != 11 and second != 11 and first + second == total
                ),
            )
            for total in range(4, 21)
        )
    if kind is TableKind.SOFT:
        return tuple(((11, card), (11, card)) for card in RANKS if card not in (10, 11))
    if kind is TableKind.PAIRS:
        return tuple(((card, card), (card, card)) for card in RANKS)
    raise ValueError(f"Unknown table kind: {kind}")


@lru_cache(maxsize=24)
def _estimate_table(kind: TableKind, rules: RuleSet, tolerance: float) -> EVTable:
    """Build cached, immutable results; suppress splitting only for hard rows."""
    evaluation_rules = replace(rules, max_split_hands=1) if kind is TableKind.HARD else rules
    rows: list[EVRow] = []
    for key, player_hand in _player_rows(kind):
        cells: list[EVCell] = []
        for dealer_upcard in RANKS:
            result = optimal_action(player_hand, (dealer_upcard,), evaluation_rules)
            best_actions = tuple(
                action
                for action, ev in result.values
                if isclose(ev, result.best_ev, rel_tol=0.0, abs_tol=tolerance)
            )
            cells.append(EVCell(dealer_upcard, result.values, best_actions))
        rows.append(EVRow(key, player_hand, tuple(cells)))
    return EVTable(kind, rules, RANKS, tuple(rows), tolerance)
