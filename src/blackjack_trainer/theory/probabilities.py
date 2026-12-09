"""Infinite-deck card and dealer probabilities for theoretical calculations.

Every card is drawn independently: 2..9 and ace have probability 1/13, and
combined ten-value cards have 4/13. There is no shoe or card-removal state.
"""

from collections.abc import Iterable
from functools import lru_cache
from typing import Final, NamedTuple

from blackjack_trainer.cards import RANKS, CardValue, add_card, hand_state
from blackjack_trainer.rules import DEFAULT_RULES, DealerProcedure, RuleSet

# Fixed probabilities in RANKS order. Ten combines 10/J/Q/K.
DRAW_PROBABILITIES: Final[tuple[float, ...]] = (
    1 / 13,
    1 / 13,
    1 / 13,
    1 / 13,
    1 / 13,
    1 / 13,
    1 / 13,
    1 / 13,
    4 / 13,
    1 / 13,
)


class DealerProbabilities(NamedTuple):
    """Immutable, mutually exclusive outcomes whose probabilities sum to one.

    total_21 excludes natural blackjack, which has its own field. Values are
    floating-point probabilities between zero and one; rounding is not applied.
    """

    total_17: float = 0.0
    total_18: float = 0.0
    total_19: float = 0.0
    total_20: float = 0.0
    total_21: float = 0.0
    bust: float = 0.0
    blackjack: float = 0.0


def dealer_probabilities(
    dealer_hand: Iterable[CardValue],
    rules: RuleSet = DEFAULT_RULES,
) -> DealerProbabilities:
    """Return dealer outcomes at a normal player decision, deriving peek behavior.

    dealer_hand contains known cards in deal order, usually one upcard. Values
    are 2..11, with 11 for aces and 10 for ten-value ranks. With HOLE_CARD_PEEK
    and one ace/ten upcard, a negative peek is assumed: blackjack is excluded
    and other second cards are reweighted. Other procedures retain blackjack.
    Known multi-card hands are evaluated as supplied, including revealed naturals.

    Draws are independent and deck count has no effect. Returns named totals
    17..21, bust, and natural blackjack, all mutually exclusive. Invalid types
    raise TypeError; empty hands and invalid card values raise ValueError.
    """
    cards, total, soft_aces = _prepare_dealer_hand(dealer_hand, rules)
    excluded: CardValue | None = None
    if _dealer_peeks(cards, rules):
        excluded = 10 if cards[0] == 11 else 11
    return _dealer_outcomes(
        total, soft_aces, min(len(cards), 3), rules.dealer_hit_soft_17, excluded
    )


def dealer_blackjack_probability(
    dealer_hand: Iterable[CardValue],
    rules: RuleSet = DEFAULT_RULES,
) -> float:
    """Return natural probability at player turn, with the same assumptions as
    dealer_probabilities(). Peek ace/ten upcards give zero; no-peek ace gives
    4/13 and ten 1/13. A known two-card 21 gives one under any procedure.
    """
    cards, _, _ = _prepare_dealer_hand(dealer_hand, rules)
    if _dealer_peeks(cards, rules):
        return 0.0
    return _unconditional_blackjack_probability(cards)


def _prepare_dealer_hand(
    dealer_hand: Iterable[CardValue],
    rules: RuleSet,
) -> tuple[tuple[CardValue, ...], int, int]:
    """Validate information and return (cards, total, soft aces)."""
    if not isinstance(rules, RuleSet):
        raise TypeError("rules must be a RuleSet")
    cards = tuple(dealer_hand)
    if not cards:
        raise ValueError("dealer_hand must contain at least one card")
    total, soft_aces = hand_state(cards)
    return cards, total, soft_aces


def _dealer_peeks(dealer_hand: tuple[CardValue, ...], rules: RuleSet) -> bool:
    """Whether one ace/ten upcard implies a completed negative peek at player turn."""
    return (
        rules.dealer_procedure is DealerProcedure.HOLE_CARD_PEEK
        and len(dealer_hand) == 1
        and dealer_hand[0] in (10, 11)
    )


def _unconditional_blackjack_probability(dealer_hand: tuple[CardValue, ...]) -> float:
    """Raw blackjack risk before a check; inputs have already been validated."""
    if len(dealer_hand) != 1:
        total, _ = hand_state(dealer_hand)
        return float(len(dealer_hand) == 2 and total == 21)
    if dealer_hand[0] == 11:
        return 4 / 13
    return 1 / 13 if dealer_hand[0] == 10 else 0.0


@lru_cache(maxsize=8_192)
def _dealer_outcomes(
    total: int,
    soft_aces: int,
    card_count: int,
    hit_soft_17: bool,
    excluded_hole_card: CardValue | None = None,
) -> DealerProbabilities:
    """Evaluate a validated hand; card counts above two share the value three."""
    if total > 21:
        return DealerProbabilities(bust=1.0)
    if total == 21 and card_count == 2:
        return DealerProbabilities(blackjack=1.0)
    if total >= 17 and not (total == 17 and soft_aces and hit_soft_17):
        probabilities = [0.0] * 7
        probabilities[total - 17] = 1.0
        return DealerProbabilities(*probabilities)
    allowed_probability = (
        1.0 if excluded_hole_card is None else 1.0 - DRAW_PROBABILITIES[excluded_hole_card - 2]
    )
    probabilities = [0.0] * 7
    for card, probability in zip(RANKS, DRAW_PROBABILITIES, strict=False):
        if card == excluded_hole_card:
            continue
        next_total, next_soft_aces = add_card(total, soft_aces, card)
        child = _dealer_outcomes(next_total, next_soft_aces, min(card_count + 1, 3), hit_soft_17)
        for outcome, value in enumerate(child):
            probabilities[outcome] += probability / allowed_probability * value
    return DealerProbabilities(*probabilities)
