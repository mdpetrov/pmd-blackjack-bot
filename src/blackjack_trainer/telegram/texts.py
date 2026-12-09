"""English first; all Telegram wording has stable catalog keys for translation."""

import json
from importlib.resources import files


class TextCatalog:
    def __init__(self, language: str = "en") -> None:
        if language != "en":
            raise ValueError("Only English is available")
        self._texts: dict[str, str] = json.loads(
            files("blackjack_trainer.telegram")
            .joinpath("locales", f"{language}.json")
            .read_text(encoding="utf-8")
        )

    def text(self, key: str, *, fallback: str | None = None, **values: object) -> str:
        text = self._texts.get(key, fallback)
        if text is None:
            raise KeyError(f"Missing text key: {key}")
        return text.format(**values)
