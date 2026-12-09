"""Portable value-card artwork and reusable PNG tables, independent of Telegram.

Pillow is loaded only while rendering. Data types remain available to the text
CLI and bot services without installing optional image dependencies. Cards have
values, not suits: 10 combines all ten-value ranks and 11 is displayed as A.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
from math import ceil
from threading import RLock
from typing import TYPE_CHECKING

from blackjack_trainer.cards import RANKS, CardValue

if TYPE_CHECKING:
    from PIL import Image, ImageDraw, ImageFont

MAX_PLAYER_ROWS = 12
MAX_CARDS_PER_ROW = 22
_WIDTH = 1080
_MARGIN = 48
_GAP = 20
_PAD = 10
_FELT = "#123e35"
_PANEL = "#19483e"
_PAPER = "#fffaf0"
_INK = "#22352f"
_TEXT = "#edf1e8"
_MUTED = "#bdd0c2"
_GOLD = "#e8cc8d"
_RENDER_LOCK = RLock()


class CardRenderingError(RuntimeError):
    """The optional image renderer could not be loaded or used."""


@dataclass(frozen=True, slots=True)
class CardRow:
    """One public hand; None represents an unrevealed card, never its value."""

    label: str
    cards: tuple[CardValue | None, ...]
    total: str | None = None
    active: bool = False

    def __post_init__(self) -> None:
        _validate_text(self.label, "label", 120, allow_empty=False)
        if not isinstance(self.cards, tuple) or len(self.cards) > MAX_CARDS_PER_ROW:
            raise ValueError(f"cards must be a tuple of at most {MAX_CARDS_PER_ROW} values")
        for card in self.cards:
            if card is not None and (type(card) is not int or card not in RANKS):
                raise ValueError("Card values must be 2-11, or None for a hidden card")
        if self.total is not None:
            _validate_text(self.total, "total", 24, allow_empty=False)
        if type(self.active) is not bool:
            raise TypeError("active must be a bool")


@dataclass(frozen=True, slots=True)
class CardTable:
    """Image-only view data; contains no rules engine, solution or user identity."""

    title: str
    dealer: CardRow
    players: tuple[CardRow, ...]
    footer: str = ""

    def __post_init__(self) -> None:
        _validate_text(self.title, "title", 240, allow_empty=False)
        _validate_text(self.footer, "footer", 240)
        if not isinstance(self.dealer, CardRow):
            raise TypeError("dealer must be a CardRow")
        if (
            not isinstance(self.players, tuple)
            or not 1 <= len(self.players) <= MAX_PLAYER_ROWS
            or any(not isinstance(player, CardRow) for player in self.players)
        ):
            raise ValueError(f"players must contain 1-{MAX_PLAYER_ROWS} CardRows")


def _validate_text(value: str, name: str, limit: int, *, allow_empty: bool = True) -> None:
    if not isinstance(value, str):
        raise TypeError(f"{name} must be a string")
    if len(value) > limit or any(character in value for character in ("\n", "\r", "\x00")):
        raise ValueError(f"{name} must be one line of at most {limit} characters")
    if not allow_empty and not value.strip():
        raise ValueError(f"{name} must not be empty")


@lru_cache(maxsize=1)
def _pillow():
    try:
        from PIL import Image, ImageDraw, ImageFilter, ImageFont
    except ImportError as error:
        raise CardRenderingError(
            "Install image support with: python -m pip install -e '.[rendering]'"
        ) from error
    return Image, ImageDraw, ImageFilter, ImageFont


@lru_cache(maxsize=32)
def _font(size: int) -> ImageFont.FreeTypeFont:
    # Pillow bundles this TrueType font; no OS-specific font path is required.
    return _pillow()[3].load_default(size=size)


def _fit_text(
    draw: ImageDraw.ImageDraw, text: str, width: int, size: int
) -> tuple[str, ImageFont.FreeTypeFont]:
    for candidate in range(size, max(12, size - 12) - 1, -1):
        font = _font(candidate)
        if draw.textlength(text, font=font) <= width:
            return text, font
    low, high = 0, len(text)
    while low < high:
        middle = (low + high + 1) // 2
        if draw.textlength(text[:middle] + "...", font=font) <= width:
            low = middle
        else:
            high = middle - 1
    return text[:low].rstrip() + "...", font


@lru_cache(maxsize=128)
def _card_face(value: CardValue | None, width: int, height: int) -> Image.Image:
    image, image_draw, image_filter, _ = _pillow()
    canvas = image.new("RGBA", (width + _PAD * 2, height + _PAD * 2), (0, 0, 0, 0))
    shadow = image.new("RGBA", canvas.size, (0, 0, 0, 0))
    image_draw.Draw(shadow).rounded_rectangle(
        (_PAD, _PAD + 4, _PAD + width - 1, _PAD + height - 1),
        radius=max(7, width // 12),
        fill=(0, 0, 0, 82),
    )
    canvas.alpha_composite(shadow.filter(image_filter.GaussianBlur(4)))
    draw = image_draw.Draw(canvas)
    box = (_PAD, _PAD, _PAD + width - 1, _PAD + height - 1)
    draw.rounded_rectangle(box, radius=max(7, width // 12), fill=_PAPER, outline="#d9d4c4", width=1)
    if value is None:
        _draw_back(draw, width, height)
    else:
        _draw_value(draw, value, width, height)
    return canvas


def _draw_back(draw: ImageDraw.ImageDraw, width: int, height: int) -> None:
    inset = max(6, width // 15)
    left, top = _PAD + inset, _PAD + inset
    right, bottom = _PAD + width - inset - 1, _PAD + height - inset - 1
    draw.rounded_rectangle((left, top, right, bottom), radius=max(4, width // 18), fill="#28574f")
    step = max(12, width // 7)
    # Repeated geometry is decorative artwork, not a fictional card suit.
    for y in range(top + step, bottom - step // 2, step):
        for x in range(left + step, right - step // 2, step):
            radius = max(2, step // 5)
            draw.polygon(
                ((x, y - radius), (x + radius, y), (x, y + radius), (x - radius, y)),
                outline="#819e89",
            )
    center = (_PAD + width // 2, _PAD + height // 2)
    radius = max(14, width // 6)
    draw.ellipse(
        (
            center[0] - radius,
            center[1] - radius,
            center[0] + radius,
            center[1] + radius,
        ),
        fill="#28574f",
        outline="#d0d5b9",
        width=1,
    )
    draw.text(center, "?", font=_font(max(18, width // 4)), fill=_PAPER, anchor="mm")


def _draw_value(draw: ImageDraw.ImageDraw, value: CardValue, width: int, height: int) -> None:
    rank = "A" if value == 11 else str(value)
    small = _font(max(12, height // 9))
    offset = max(8, width // 12)
    draw.text((_PAD + offset, _PAD + offset), rank, font=small, fill=_INK, anchor="lt")
    draw.text(
        (_PAD + width - offset, _PAD + height - offset),
        rank,
        font=small,
        fill=_INK,
        anchor="rb",
    )
    center = (_PAD + width // 2, _PAD + height // 2)
    draw.text(center, rank, font=_font(max(24, height * 2 // 5)), fill=_INK, anchor="mm")
    line_y = center[1] + height // 5
    draw.line(
        (center[0] - width // 7, line_y, center[0] + width // 7, line_y),
        fill="#d5c6a5",
        width=2,
    )


@dataclass(frozen=True, slots=True)
class _RowLayout:
    card_width: int
    card_height: int
    columns: int
    height: int


def _row_layout(row: CardRow, width: int, target_height: int) -> _RowLayout:
    inner_width, gap = width - 48, 14
    ideal_width = target_height * 7 // 10
    columns = min(max(1, len(row.cards)), max(1, (inner_width + gap) // (ideal_width + gap)))
    if len(row.cards) > columns * 3 and columns < 4:
        columns = min(4, len(row.cards))
    card_width = min(ideal_width, (inner_width - gap * (columns - 1)) // columns)
    card_height = card_width * 10 // 7
    lines = ceil(len(row.cards) / columns)
    cards_height = lines * card_height + max(0, lines - 1) * 14 if lines else 48
    return _RowLayout(card_width, card_height, columns, 58 + cards_height + 24)


def _draw_row(
    canvas: Image.Image,
    row: CardRow,
    position: tuple[int, int],
    width: int,
    layout: _RowLayout,
    *,
    dealer: bool = False,
    panel_height: int | None = None,
) -> None:
    draw = _pillow()[1].Draw(canvas)
    x, y = position
    height = layout.height if panel_height is None else panel_height
    draw.rounded_rectangle(
        (x, y, x + width - 1, y + height - 1),
        radius=18,
        fill=_PANEL,
        outline=_GOLD if row.active else None,
        width=2,
    )
    # A supplied total is never allowed to reveal a hidden card or label one upcard.
    total = row.total if row.cards and None not in row.cards else None
    if dealer and len(row.cards) < 2:
        total = None
    total_width = min(width // 3, 144) if total is not None else 0
    label, font = _fit_text(draw, row.label, width - 48 - total_width, 24)
    draw.text((x + 24, y + 20), label, font=font, fill=_TEXT, anchor="lt")
    if total is not None:
        score, font = _fit_text(draw, total, total_width - 12, 24)
        draw.text((x + width - 24, y + 20), score, font=font, fill=_GOLD, anchor="rt")
    if not row.cards:
        draw.text(
            (x + width // 2, y + 70),
            "No cards",
            font=_font(18),
            fill=_MUTED,
            anchor="mt",
        )
        return
    for start in range(0, len(row.cards), layout.columns):
        cards = row.cards[start : start + layout.columns]
        occupied = len(cards) * layout.card_width + (len(cards) - 1) * 14
        left = x + (width - occupied) // 2
        top = y + 58 + start // layout.columns * (layout.card_height + 14)
        for column, value in enumerate(cards):
            face = _card_face(value, layout.card_width, layout.card_height)
            canvas.paste(
                face,
                (left + column * (layout.card_width + 14) - _PAD, top - _PAD),
                face,
            )


def render_card_table(table: CardTable) -> bytes:
    """Return a deterministic opaque 1080px-wide PNG from public card values.

    Up to twelve player rows and twenty-two cards per row are laid out without
    overlapping cards. Long labels are fitted/ellipsized. Asset/font caches are
    bounded and protected from concurrent rendering threads; no sessions or
    complete table images are retained. Run this function off an async loop.
    """
    if not isinstance(table, CardTable):
        raise TypeError("table must be a CardTable")
    with _RENDER_LOCK:
        image, image_draw, _, _ = _pillow()
        inner_width = _WIDTH - _MARGIN * 2
        dealer_layout = _row_layout(table.dealer, inner_width, 184)
        columns = min(3, len(table.players))
        cell_width = (inner_width - _GAP * (columns - 1)) // columns
        target_height = 244 if columns == 1 else 200 if columns == 2 else 176
        layouts = [_row_layout(row, cell_width, target_height) for row in table.players]
        band_heights = [
            max(layout.height for layout in layouts[index : index + columns])
            for index in range(0, len(layouts), columns)
        ]
        height = (
            126
            + dealer_layout.height
            + _GAP
            + sum(band_heights)
            + _GAP * (len(band_heights) - 1)
            + 70
        )
        canvas = image.new("RGB", (_WIDTH, height), _FELT)
        draw = image_draw.Draw(canvas)
        draw.text((_MARGIN, 26), "BLACKJACK TRAINER", font=_font(16), fill=_MUTED, anchor="lt")
        title, font = _fit_text(draw, table.title, inner_width, 36)
        draw.text((_MARGIN, 56), title, font=font, fill=_TEXT, anchor="lt")
        draw.line((_MARGIN, 106, _WIDTH - _MARGIN, 106), fill="#56776a", width=1)
        _draw_row(
            canvas,
            table.dealer,
            (_MARGIN, 126),
            inner_width,
            dealer_layout,
            dealer=True,
        )
        top = 126 + dealer_layout.height + _GAP
        for index, row in enumerate(table.players):
            band, column = divmod(index, columns)
            _draw_row(
                canvas,
                row,
                (_MARGIN + column * (cell_width + _GAP), top),
                cell_width,
                layouts[index],
                panel_height=band_heights[band],
            )
            if column == columns - 1 or index == len(table.players) - 1:
                top += band_heights[band] + _GAP
        footer, font = _fit_text(draw, table.footer, inner_width, 18)
        draw.text((_MARGIN, height - 34), footer, font=font, fill=_MUTED, anchor="lm")
        output = BytesIO()
        canvas.save(output, format="PNG", optimize=True)
        return output.getvalue()
