"""Create a local PNG preview without Telegram, credentials, or databases."""

import argparse
from collections.abc import Sequence
from pathlib import Path
from typing import cast

from blackjack_trainer.cards import CardValue, hand_state
from blackjack_trainer.presentation.card_png import (
    CardRenderingError,
    CardRow,
    CardTable,
    render_card_table,
)
from blackjack_trainer.presentation.hand_labels import format_hand_total


def _cards(value: str) -> tuple[CardValue | None, ...]:
    try:
        result = tuple(
            None
            if card.strip() == "?"
            else 11
            if card.strip().upper() == "A"
            else int(card.strip())
            for card in value.split(",")
        )
        CardRow("Preview", result)
        return cast(tuple[CardValue | None, ...], result)
    except (ValueError, TypeError) as error:
        raise argparse.ArgumentTypeError(
            "Use comma-separated values 2-10, A, or ? for a hidden card"
        ) from error


def _total(cards: tuple[CardValue | None, ...]) -> str | None:
    if not cards or None in cards:
        return None
    total, soft = hand_state(tuple(card for card in cards if card is not None))
    return format_hand_total(total, bool(soft))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="blackjack_trainer render-cards", description="Save an offline card PNG."
    )
    parser.add_argument(
        "--player",
        type=_cards,
        action="append",
        required=True,
        help="player values, e.g. A,6; repeat for more hands (up to 12)",
    )
    parser.add_argument(
        "--dealer", type=_cards, required=True, help="dealer values, e.g. 10 or A,?"
    )
    parser.add_argument("--output", type=Path, required=True, help="destination .png file")
    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.output.suffix.lower() != ".png":
        parser.error("--output must name a .png file")
    try:
        players = tuple(
            CardRow(
                "Your hand" if len(args.player) == 1 else f"Hand {index + 1}",
                cards,
                _total(cards),
                active=index == 0,
            )
            for index, cards in enumerate(args.player)
        )
        table = CardTable(
            "Card preview",
            CardRow("Dealer", args.dealer, _total(args.dealer)),
            players,
            "Value cards: 2-10 and A. A question mark is an unrevealed card.",
        )
        png = render_card_table(table)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_bytes(png)
    except (CardRenderingError, OSError, ValueError, TypeError) as error:
        parser.exit(2, f"Could not render cards: {error}\n")
    print(f"Saved card preview: {args.output.resolve()}")
    return 0
