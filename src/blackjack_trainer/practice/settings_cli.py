"""Shared terminal rule-selection menu for practice and table estimation."""

from collections.abc import Callable

from blackjack_trainer.rules import DEFAULT_RULES, RuleSet
from blackjack_trainer.settings import (
    RULE_OPTIONS,
    RuleOption,
    format_rule_value,
    update_rule,
)


def _find_option(selection: str, options: tuple[RuleOption, ...]) -> RuleOption | None:
    if selection.isdecimal():
        index = int(selection) - 1
        return options[index] if 0 <= index < len(options) else None
    return next((option for option in options if option.field == selection), None)


def select_rules(
    initial_rules: RuleSet = DEFAULT_RULES,
    *,
    read: Callable[[str], str] = input,
    write: Callable[[str], None] = print,
    title: str = "Practice settings (this session)",
    start_label: str = "start practice",
    cancel_message: str = "Practice cancelled.",
    options: tuple[RuleOption, ...] = RULE_OPTIONS,
    default_rules: RuleSet = DEFAULT_RULES,
) -> RuleSet | None:
    """Review/edit rules, then start with Enter/s; return None if cancelled.

    Values are validated before replacing the current immutable rules. Invalid
    input retries the value prompt. Empty/back preserves the existing value.
    r resets defaults; q, EOF, or Ctrl+C cancels before any exercise is created.
    Changes affect this session only; no preferences are written to disk.
    """
    rules = initial_rules
    try:
        while True:
            lines = [f"\n{title}"]
            lines.extend(
                f"{index:>2}. {option.label}: {format_rule_value(rules, option)}"
                for index, option in enumerate(options, start=1)
            )
            lines.extend(
                [
                    "Related resplit settings are adjusted together when necessary.",
                    f"Enter / s: {start_label} | r: reset defaults | q: quit",
                ]
            )
            write("\n".join(lines))
            selection = read("Select setting: ").strip().lower()
            if selection in ("", "s", "start"):
                return rules
            if selection in ("q", "quit"):
                break
            if selection in ("r", "reset"):
                rules = default_rules
                write("Default rules restored.")
                continue
            option = _find_option(selection, options)
            if option is None:
                write("Select a listed setting, start, reset, or quit.")
                continue
            hint = option.hint or " | ".join(
                f"{index}: {choice.value}" for index, choice in enumerate(option.choices, start=1)
            )
            while True:
                value = read(f"{option.label} ({hint}; Enter/back keeps current): ").strip()
                if value.lower() in ("q", "quit"):
                    write(cancel_message)
                    return None
                if value.lower() in ("", "back"):
                    break
                try:
                    rules = update_rule(rules, option.field, value, options=options)
                except (TypeError, ValueError) as error:
                    write(f"Invalid value: {error}")
                    continue
                write(f"Updated {option.label}: {format_rule_value(rules, option)}")
                break
    except (EOFError, KeyboardInterrupt):
        pass
    write(cancel_message)
    return None
