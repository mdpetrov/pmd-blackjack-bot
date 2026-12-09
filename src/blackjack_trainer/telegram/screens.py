"""Transport-neutral text screens, playback, and inline-button descriptions."""

from dataclasses import dataclass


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
class Screen:
    text: str
    rows: tuple[tuple[Button, ...], ...]
    notice: str | None = None
    playback: tuple[ScreenFrame, ...] = ()
