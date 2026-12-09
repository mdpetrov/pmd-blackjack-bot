"""Money parameters, immutable public views, and game result records."""

from dataclasses import dataclass, replace
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum
from typing import Literal

from blackjack_trainer.cards import CardValue
from blackjack_trainer.rules import DEFAULT_RULES, RuleSet, SurrenderRule

GAME_DEFAULT_RULES = replace(DEFAULT_RULES, insurance_allowed=False, even_money_allowed=False)
MAX_BASE_HANDS = 3
type GameAction = Literal["continue", "stand", "hit", "double", "split", "surrender"]


class Phase(StrEnum):
    READY = "ready"
    EARLY_SURRENDER = "early_surrender"
    PLAYER = "player"
    COMPLETE = "complete"


@dataclass(frozen=True, slots=True)
class GameEconomy:
    """Developer parameters; the player cannot edit these in the settings menu."""

    starting_bankroll: Decimal = Decimal("200.00")
    base_bet: Decimal = Decimal("10.00")
    replenishment: Decimal = Decimal("200.00")
    currency_unit: Decimal = Decimal("0.01")
    rounding: str = ROUND_HALF_UP

    def __post_init__(self) -> None:
        for value in (
            self.starting_bankroll,
            self.base_bet,
            self.replenishment,
            self.currency_unit,
        ):
            if not isinstance(value, Decimal) or not value.is_finite() or value <= 0:
                raise ValueError("Money parameters must be finite, positive Decimals")
        if self.currency_unit != Decimal("0.01"):
            raise ValueError("This simulator accounts in cents")
        if any(
            value != value.quantize(self.currency_unit)
            for value in (self.starting_bankroll, self.base_bet, self.replenishment)
        ):
            raise ValueError("Money parameters must be whole cents")
        Decimal(0).quantize(self.currency_unit, rounding=self.rounding)

    def money(self, amount: Decimal) -> Decimal:
        """Round payouts to cents using the configured accounting policy."""
        return amount.quantize(self.currency_unit, rounding=self.rounding)


GAME_DEFAULT_ECONOMY = GameEconomy()


@dataclass(frozen=True, slots=True)
class Transaction:
    kind: str
    amount: Decimal
    balance: Decimal
    round_id: str | None


@dataclass(frozen=True, slots=True)
class HandView:
    cards: tuple[CardValue, ...]
    total: int
    soft: bool
    wager: Decimal
    from_split: bool
    finished: bool
    # Zero-based original betting position, shared by all its split descendants.
    base_hand_index: int = 0
    card_labels: tuple[str, ...] = ()
    surrender: SurrenderRule | None = None


@dataclass(frozen=True, slots=True)
class HandResult:
    hand_index: int
    outcome: str
    wager: Decimal
    returned: Decimal

    @property
    def profit(self) -> Decimal:
        return self.returned - self.wager


@dataclass(frozen=True, slots=True)
class DealerEvent:
    """Public dealer step with the score/count at the moment it occurred.

    A negative-peek step contains only the upcard, never the hidden card.
    """

    kind: Literal["peek_clear", "reveal", "draw"]
    cards: tuple[CardValue, ...]
    total: int
    soft: bool
    cards_remaining: int
    card_labels: tuple[str, ...] = ()
    playable_cards_remaining: int = 0


@dataclass(frozen=True, slots=True)
class GameView:
    """Public state: never contains a hidden card value, shoe order, or RNG state."""

    session_id: str
    round_id: str | None
    version: int
    phase: Phase
    bankroll: Decimal
    rules: RuleSet
    economy: GameEconomy
    dealer_cards: tuple[CardValue, ...]
    dealer_total: int | None
    dealer_hole_hidden: bool
    hands: tuple[HandView, ...]
    active_hand: int | None
    legal_actions: tuple[GameAction, ...]
    results: tuple[HandResult, ...]
    round_profit: Decimal
    rounds_played: int
    replenishments: int
    cards_remaining: int
    shuffle_count: int
    shuffle_pending: bool
    round_void: bool
    dealer_events: tuple[DealerEvent, ...] = ()
    # Snapshot after any shuffle, before the round's initial deal; excludes reserve.
    round_start_cards_remaining: int | None = None
    # Selected base hands for the next round; changeable only between rounds.
    base_hands: int = 1
    dealer_labels: tuple[str, ...] = ()
    playable_cards_remaining: int = 0
