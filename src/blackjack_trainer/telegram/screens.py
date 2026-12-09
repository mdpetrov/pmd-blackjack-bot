"""Transport-neutral text screens, playback, and inline-button descriptions."""

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True, slots=True)
class Button:
    text: str
    data: str


@dataclass(frozen=True, slots=True)
class ScreenFrame:
    """Transient public playback; never persisted and never carries controls."""

    text: str
    delay_seconds: float = 1.0


@dataclass(frozen=True, slots=True)
class GamePresentation:
    session_id: str | None
    round_id: str | None
    revision: int
    table_text: str
    table_rows: tuple[tuple[Button, ...], ...]
    frames: tuple[ScreenFrame, ...] = ()
    result_text: str | None = None
    result_rows: tuple[tuple[Button, ...], ...] = ()
    target: Literal["setup", "table", "results", "both"] = "both"


@dataclass(frozen=True, slots=True)
class Screen:
    text: str
    rows: tuple[tuple[Button, ...], ...]
    notice: str | None = None
    playback: tuple[ScreenFrame, ...] = ()
    game: GamePresentation | None = None
