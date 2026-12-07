"""Pure card, hand, and finite-shoe helpers for blackjack calculations.

Cards use values 2 through 11: 10 combines ten, jack, queen, and king;
11 represents an ace. Shoe counts follow RANKS and are immutable cache keys.
This representation does not retain suits or distinguish ten-value ranks.
"""

from collections.abc import Iterable
from typing import Final, Literal


type CardValue = Literal[2, 3, 4, 5, 6, 7, 8, 9, 10, 11]
# Ten non-negative counts, one for each value in RANKS (not individual cards).
type Shoe = tuple[int, ...]
# (best total, number of aces still valued at 11).
type HandState = tuple[int, int]


RANKS: Final[tuple[CardValue, ...]] = (2, 3, 4, 5, 6, 7, 8, 9, 10, 11)
_COUNTS_PER_DECK: Final[tuple[int, ...]] = (4, 4, 4, 4, 4, 4, 4, 4, 16, 4)


def _validate_card(card: int) -> None:
    if type(card) is not int:
        raise TypeError("card must be an integer")
    if card not in RANKS:
        raise ValueError("card must be between 2 and 11 (ace = 11)")


def initial_shoe(number_of_decks: int) -> Shoe:
    """Create the card inventory for one or more complete decks.

    Args:
        number_of_decks: Positive integer number of standard 52-card decks.

    Returns:
        Counts for card values (2, 3, 4, 5, 6, 7, 8, 9, 10, 11), in that order.
        One deck gives (4, 4, 4, 4, 4, 4, 4, 4, 16, 4).

    Raises:
        TypeError: The deck count is not an integer (booleans are rejected).
        ValueError: The deck count is less than one.
    """
    if type(number_of_decks) is not int:
        raise TypeError("number_of_decks must be an integer")
    if number_of_decks < 1:
        raise ValueError("number_of_decks must be at least 1")
    return tuple(count * number_of_decks for count in _COUNTS_PER_DECK)


def remove_cards(shoe: Shoe, cards: Iterable[CardValue]) -> Shoe:
    """Remove known or hypothetically drawn cards from a shoe inventory.

    Args:
        shoe: Tuple of ten non-negative counts in RANKS order. For example,
            shoe[0] counts twos and shoe[9] counts aces. An empty inventory
            is represented by ten zeros, not an empty tuple.
        cards: Card values to remove, including repetitions. Accepts a list,
            tuple, or iterator; 10 represents any ten-value card and 11 an ace.

    Returns:
        A new count tuple. The input shoe is never modified, even on failure.

    Raises:
        TypeError: The shoe is not a tuple, or counts/cards are not integers.
        ValueError: The shoe has an invalid length or negative count, a card
            value is invalid, or more cards are requested than remain.

    Example:
        remove_cards(initial_shoe(1), [11, 10]) removes one ace and one ten.
    """
    if not isinstance(shoe, tuple):
        raise TypeError("shoe must be a tuple of counts in RANKS order")
    if len(shoe) != len(RANKS):
        raise ValueError(f"shoe must contain {len(RANKS)} counts")
    if any(type(count) is not int for count in shoe):
        raise TypeError("shoe counts must be integers")
    if any(count < 0 for count in shoe):
        raise ValueError("shoe counts cannot be negative")

    remaining = list(shoe)
    for card in cards:
        _validate_card(card)
        index = card - 2
        if remaining[index] == 0:
            raise ValueError(f"Cannot remove card {card}: none remain in the shoe")
        remaining[index] -= 1
    return tuple(remaining)


def add_card(total: int, soft_aces: int, card: CardValue) -> HandState:
    """Calculate an updated hand value after drawing one card.

    Args:
        total: Current hand total, already adjusted for aces. Use zero for an
            empty hand. This is a number, not a collection of the hand's cards.
        soft_aces: Number of aces currently counted as 11: zero for a hard hand,
            one for a soft hand. Other aces are already counted as 1 in total.
        card: Newly drawn card value (2 through 11, with 11 representing an ace).

    Returns:
        (updated total, updated soft_aces). Aces are reduced from 11 to 1 when
        needed. If the hand still busts, its total remains above 21. This result
        tracks hand value only; it does not retain cards or identify pairs.

    Raises:
        TypeError: An argument is not an integer (booleans are rejected).
        ValueError: The total is negative, the soft-ace state is inconsistent,
            or the card value is invalid.

    Example:
        add_card(total=17, soft_aces=1, card=10) returns (17, 0):
        drawing a ten on soft 17 converts the ace to 1, giving hard 17.
    """
    if type(total) is not int or type(soft_aces) is not int:
        raise TypeError("total and soft_aces must be integers")
    if total < 0:
        raise ValueError("total cannot be negative")
    if soft_aces not in (0, 1):
        raise ValueError("soft_aces must be 0 or 1 for a normalized hand")
    if soft_aces and not 11 <= total <= 21:
        raise ValueError("a soft hand must have a total between 11 and 21")
    _validate_card(card)

    total += card
    soft_aces += int(card == 11)
    while total > 21 and soft_aces:
        total -= 10
        soft_aces -= 1
    return total, soft_aces


def hand_state(hand: Iterable[CardValue]) -> HandState:
    """Evaluate a complete hand, choosing ace values to avoid busting if possible.

    Args:
        hand: Card values in a list, tuple, or iterator. Values range from 2
            through 11; 10 combines ten-value ranks and 11 represents an ace.

    Returns:
        (best total, soft_aces), where soft_aces is 1 if an ace is counted as 11,
        otherwise 0. An empty hand gives (0, 0); a busted total exceeds 21.

    Raises:
        TypeError: A card is not an integer (booleans are rejected).
        ValueError: A card value is outside 2 through 11.

    A total of 21 alone does not identify a natural blackjack: the caller must
    also consider the number of cards and whether the hand came from a split.

    Examples:
        hand_state([11, 6]) returns (17, 1): soft 17.
        hand_state([11, 6, 10]) returns (17, 0): hard 17.
    """
    total, soft_aces = 0, 0
    for card in hand:
        total, soft_aces = add_card(total, soft_aces, card)
    return total, soft_aces
