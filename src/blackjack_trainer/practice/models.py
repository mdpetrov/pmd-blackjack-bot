"""Structured exercise data shared by terminal and Telegram interfaces."""

from dataclasses import dataclass
from enum import StrEnum

from blackjack_trainer.cards import CardValue, hand_state
from blackjack_trainer.rules import RuleSet
from blackjack_trainer.theory.strategy import Action


class HandCategory(StrEnum):
    """Disjoint exercise groups; pairs take precedence over hard/soft totals."""

    HARD = "hard"
    SOFT = "soft"
    PAIR = "pair"


@dataclass(frozen=True, slots=True)
class Situation:
    """Two player card values and one dealer upcard, without an answer key."""

    player_hand: tuple[CardValue, CardValue]
    dealer_upcard: CardValue

    def __post_init__(self) -> None:
        if not isinstance(self.player_hand, tuple):
            raise TypeError("player_hand must be a tuple")
        if len(self.player_hand) != 2:
            raise ValueError("An exercise requires exactly two player cards")
        total, _ = hand_state(self.player_hand)
        hand_state((self.dealer_upcard,))
        if total == 21:
            raise ValueError("Natural blackjack has no player decision to train")

    @property
    def category(self) -> HandCategory:
        if self.player_hand[0] == self.player_hand[1]:
            return HandCategory.PAIR
        return HandCategory.SOFT if hand_state(self.player_hand)[1] else HandCategory.HARD


@dataclass(frozen=True, slots=True)
class Exercise:
    """Public exercise view; rules are fixed for the lifetime of the exercise."""

    exercise_id: str
    situation: Situation
    rules: RuleSet
    legal_actions: tuple[Action, ...]


@dataclass(frozen=True, slots=True)
class Feedback:
    """Answer feedback revealed only after submitting a legal action."""

    exercise_id: str
    selected_action: Action
    best_actions: tuple[Action, ...]
    is_correct: bool
    selected_ev: float
    best_ev: float
    ev_loss: float
    action_evs: tuple[tuple[Action, float], ...]


@dataclass(frozen=True, slots=True)
class SessionStats:
    """In-session progress; EV loss is measured per original unit wager."""

    answered: int = 0
    correct: int = 0
    total_ev_loss: float = 0.0

    @property
    def accuracy(self) -> float:
        return self.correct / self.answered if self.answered else 0.0

    @property
    def average_ev_loss(self) -> float:
        return self.total_ev_loss / self.answered if self.answered else 0.0
