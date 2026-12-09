"""Compact, versioned callback payloads; actual settings remain server-side."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class BotCallback:
    revision: int
    action: str
    argument: str = ""

    def encode(self) -> str:
        data = f"b:{self.revision}:{self.action}:{self.argument}"
        if len(data.encode("utf-8")) > 64:
            raise ValueError("Callback payload exceeds Telegram's limit")
        return data

    @classmethod
    def decode(cls, data: str) -> "BotCallback":
        if not isinstance(data, str) or len(data.encode("utf-8")) > 64:
            raise ValueError("Invalid callback payload")
        parts = data.split(":")
        if (
            len(parts) != 4
            or parts[0] != "b"
            or not parts[1].isascii()
            or not parts[1].isdecimal()
            or len(parts[1]) > 18
            or parts[2]
            not in {
                "menu",
                "settings",
                "field",
                "value",
                "reset",
                "mode",
                "practice_start",
                "practice_setup",
                "practice_resume",
                "practice_answer",
                "practice_next",
                "game_setup",
                "game_start",
                "game_resume",
                "game_round",
                "game_hands",
                "game_action",
                    "game_refill",
                "game_table_page",
                "game_results_page",
            }
        ):
            raise ValueError("Invalid callback payload")
        return cls(int(parts[1]), parts[2], parts[3])
