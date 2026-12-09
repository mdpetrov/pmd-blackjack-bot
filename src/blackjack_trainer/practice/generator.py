"""Reproducible exercise generation without a finite shoe."""

from dataclasses import dataclass
from enum import StrEnum
from math import isfinite
from random import Random
from typing import Final, Protocol

from blackjack_trainer.cards import RANKS, CardValue
from blackjack_trainer.practice.models import HandCategory, Situation
from blackjack_trainer.theory.probabilities import DRAW_PROBABILITIES


class GenerationMode(StrEnum):
    """Balanced training groups, or independently drawn infinite-deck deals."""

    BALANCED = "balanced"
    RANDOM = "random"


type RandomState = tuple[int, tuple[int, ...], float | None]


@dataclass(frozen=True, slots=True)
class GeneratorSnapshot:
    """Exact random sequence and unfinished balanced cycle for a saved session."""

    mode: GenerationMode
    random_state: RandomState
    categories: tuple[HandCategory, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.mode, GenerationMode):
            raise TypeError("Invalid generator mode")
        state = self.random_state
        if (
            not isinstance(state, tuple)
            or len(state) != 3
            or type(state[0]) is not int
            or not isinstance(state[1], tuple)
            or any(type(value) is not int for value in state[1])
            or (
                state[2] is not None
                and (type(state[2]) not in (int, float) or not isfinite(state[2]))
            )
        ):
            raise ValueError("Invalid saved random state")
        Random().setstate(state)
        if (
            not isinstance(self.categories, tuple)
            or len(set(self.categories)) != len(self.categories)
            or any(not isinstance(category, HandCategory) for category in self.categories)
            or (self.mode is GenerationMode.RANDOM and self.categories)
        ):
            raise ValueError("Invalid saved category cycle")


class SituationGenerator(Protocol):
    """Generator contract; useful for deterministic tests and future curricula."""

    def generate(self) -> Situation:
        """Return a non-blackjack two-card decision situation."""
        ...


_HARD_HANDS: Final[tuple[tuple[CardValue, CardValue], ...]] = tuple(
    (first, second) for first in RANKS for second in RANKS if first < second and second != 11
)
_SOFT_HANDS: Final[tuple[tuple[CardValue, CardValue], ...]] = tuple(
    (11, card) for card in RANKS if card not in (10, 11)
)


class HandGenerator:
    """Generate cards independently of UI, rules, or the strategy evaluator.

    Balanced mode shuffles hard/soft/pair groups and visits each once per three
    exercises. Within a group it samples uniformly from value combinations;
    this is a training distribution. Random mode uses independent blackjack
    card weights and rejects player naturals. Dealer upcards always use the
    infinite-deck weights. Inject Random(seed) for reproducible situations.
    """

    def __init__(
        self,
        mode: GenerationMode = GenerationMode.BALANCED,
        rng: Random | None = None,
    ) -> None:
        if not isinstance(mode, GenerationMode):
            raise TypeError("mode must be a GenerationMode")
        self.mode = mode
        self._rng = rng if rng is not None else Random()
        self._categories: list[HandCategory] = []

    def _draw_card(self) -> CardValue:
        return self._rng.choices(RANKS, weights=DRAW_PROBABILITIES, k=1)[0]

    def snapshot(self) -> GeneratorSnapshot:
        return GeneratorSnapshot(self.mode, self._rng.getstate(), tuple(self._categories))

    @classmethod
    def from_snapshot(cls, snapshot: GeneratorSnapshot) -> "HandGenerator":
        rng = Random()
        rng.setstate(snapshot.random_state)
        generator = cls(snapshot.mode, rng)
        generator._categories = list(snapshot.categories)
        return generator

    def generate(self) -> Situation:
        if self.mode is GenerationMode.RANDOM:
            while True:
                first, second = self._draw_card(), self._draw_card()
                if {first, second} != {10, 11}:
                    return Situation((first, second), self._draw_card())
        if not self._categories:
            self._categories = list(HandCategory)
            self._rng.shuffle(self._categories)
        category = self._categories.pop()
        if category is HandCategory.PAIR:
            card = self._rng.choice(RANKS)
            cards = (card, card)
        else:
            cards = self._rng.choice(_HARD_HANDS if category is HandCategory.HARD else _SOFT_HANDS)
            if self._rng.getrandbits(1):
                cards = (cards[1], cards[0])
        return Situation(cards, self._draw_card())
