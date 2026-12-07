"""Transport-neutral screens, public card artwork, and inline-button descriptions."""

from dataclasses import dataclass

from blackjack_trainer.presentation.card_png import CardTable


@dataclass(frozen=True, slots=True)
class Button:
    text: str
    data: str


@dataclass(frozen=True, slots=True)
class Screen:
    text: str
    rows: tuple[tuple[Button, ...], ...]
    notice: str | None = None
    cards: CardTable | None = None
