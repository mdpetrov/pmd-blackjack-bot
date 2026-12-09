"""Drawable finite shoe with a random 10-20% cut-card reserve."""

from collections.abc import Iterable
from math import ceil, floor
from random import Random

from blackjack_trainer.cards import RANKS, CardValue, hand_state, initial_shoe


class ShoeExhaustedError(ValueError):
    """No physical cards remain; the round must be voided rather than redealt."""


class FiniteShoe:
    """Crossing the cut point never prevents finishing the current round.

    Ordered cards can be injected for tests. Reshuffling always restores full
    decks and chooses a new cut point. Production draws do not use replacement.
    """

    def __init__(
        self,
        decks: int = 6,
        rng: Random | None = None,
        *,
        ordered_cards: Iterable[CardValue] | None = None,
        cut_index: int | None = None,
    ) -> None:
        initial_shoe(decks)
        self.decks = decks
        self._rng = rng if rng is not None else Random()
        self.shuffle_count = 0
        self._force_shuffle = False
        if ordered_cards is None:
            self.shuffle()
        else:
            self._cards = tuple(ordered_cards)
            if not self._cards:
                raise ValueError("A shoe cannot be empty")
            hand_state(self._cards)
            self._position = 0
            self._cut_index = len(self._cards) if cut_index is None else cut_index
            if type(self._cut_index) is not int or not 1 <= self._cut_index <= len(self._cards):
                raise ValueError("cut_index must be inside the shoe")

    def shuffle(self) -> None:
        cards = [
            card
            for card, count in zip(RANKS, initial_shoe(self.decks), strict=False)
            for _ in range(count)
        ]
        self._rng.shuffle(cards)
        self._cards = tuple(cards)
        self._position = 0
        reserve = self._rng.randint(ceil(len(cards) * 0.10), floor(len(cards) * 0.20))
        self._cut_index = len(cards) - reserve
        self._force_shuffle = False
        self.shuffle_count += 1

    @property
    def remaining(self) -> int:
        return len(self._cards) - self._position

    @property
    def playable_remaining(self) -> int:
        """Undealt cards before the cut point; exclude the finishing reserve."""
        return max(0, self._cut_index - self._position)

    @property
    def shuffle_pending(self) -> bool:
        return self._force_shuffle or self._position >= self._cut_index

    def request_shuffle(self) -> None:
        self._force_shuffle = True

    def draw(self) -> CardValue:
        if self.remaining == 0:
            raise ShoeExhaustedError("The physical shoe is exhausted")
        card = self._cards[self._position]
        self._position += 1
        return card
