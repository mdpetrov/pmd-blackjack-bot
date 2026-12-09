"""Text card identities without changing blackjack's numeric value model."""

from hashlib import sha256

from blackjack_trainer.cards import RANKS, CardValue

_SUITS = ("♠", "♥️", "♦️", "♣")
_TEN_RANKS = ("10", "J", "Q", "K")


def card_label(value: CardValue, occurrence: int) -> str:
    """Label a canonical physical identity before a shoe privately shuffles it.

    Every sixteen ten-value cards cover 10/J/Q/K in all four suits. Other
    values cover all suits every four cards, repeating once per deck. Finite
    games must privately permute these identities rather than expose this order.
    """
    if type(value) is not int or value not in RANKS:
        raise ValueError("Card values must be integers from 2 to 11")
    if type(occurrence) is not int or occurrence < 0:
        raise ValueError("Card occurrence must be a non-negative integer")
    if value == 10:
        return _TEN_RANKS[occurrence % 4] + _SUITS[(occurrence // 4) % 4]
    return ("A" if value == 11 else str(value)) + _SUITS[occurrence % 4]


def practice_card_label(value: CardValue, exercise_id: str, position: int) -> str:
    """Stable illustrative face for independent practice draws; consume no RNG."""
    if not isinstance(exercise_id, str) or not exercise_id:
        raise ValueError("An exercise ID is required")
    if type(position) is not int or position < 0:
        raise ValueError("Card position must be a non-negative integer")
    digest = sha256(f"{exercise_id}:{position}".encode()).digest()
    return card_label(value, int.from_bytes(digest[:8], "big"))
