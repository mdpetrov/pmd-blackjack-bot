"""Shared editable rule definitions and validation, independent of any UI."""

from dataclasses import dataclass, replace
from enum import StrEnum
from fractions import Fraction
from typing import Literal

from blackjack_trainer.rules import (
    DealerBlackjackLoss,
    DealerProcedure,
    RuleSet,
    SurrenderRule,
)

type SettingKind = Literal["boolean", "integer", "ratio", "totals", "choice"]
type RuleValue = bool | int | Fraction | tuple[int, ...] | StrEnum


@dataclass(frozen=True, slots=True)
class RuleOption:
    """Editable rule metadata suitable for CLI or future Telegram controls."""

    field: str
    label: str
    kind: SettingKind
    hint: str
    choices: tuple[StrEnum, ...] = ()


RULE_OPTIONS: tuple[RuleOption, ...] = (
    RuleOption("dealer_hit_soft_17", "Dealer hits soft 17", "boolean", "yes/no"),
    RuleOption("dealer_procedure", "Dealer procedure", "choice", "", tuple(DealerProcedure)),
    RuleOption(
        "dealer_blackjack_loss",
        "Losses to dealer blackjack",
        "choice",
        "",
        tuple(DealerBlackjackLoss),
    ),
    RuleOption(
        "blackjack_payout",
        "Blackjack payout",
        "ratio",
        "3:2, 6:5, or another positive ratio",
    ),
    RuleOption(
        "double_totals",
        "Allowed doubling totals",
        "totals",
        "any, none, or totals such as 9,10,11",
    ),
    RuleOption("double_soft_hands", "Double soft hands", "boolean", "yes/no"),
    RuleOption("double_after_split", "Double after split", "boolean", "yes/no"),
    RuleOption(
        "max_split_hands",
        "Maximum split hands",
        "integer",
        "maximum per base hand; 1 disables splitting",
    ),
    RuleOption("resplit_pairs", "Resplit pairs", "boolean", "yes/no"),
    RuleOption("resplit_aces", "Resplit aces", "boolean", "yes/no"),
    RuleOption("hit_split_aces", "Hit split aces", "boolean", "yes/no"),
    RuleOption("blackjack_after_split", "Blackjack treatment after split", "boolean", "yes/no"),
    RuleOption("surrender", "Surrender", "choice", "", tuple(SurrenderRule)),
    RuleOption(
        "early_surrender_against_ace",
        "Early surrender against ace",
        "boolean",
        "yes/no",
    ),
    RuleOption(
        "early_surrender_against_ten",
        "Early surrender against ten",
        "boolean",
        "yes/no",
    ),
)


GAME_RULE_OPTIONS = (
    RuleOption("number_of_decks", "Number of decks", "integer", "positive integer; default 6"),
    *RULE_OPTIONS,
)


def format_rule_value(rules: RuleSet, option: RuleOption) -> str:
    """Describe one current value without modifying the rule snapshot."""
    value = getattr(rules, option.field)
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, Fraction):
        return f"{value.numerator}:{value.denominator}"
    if isinstance(value, tuple):
        if value == tuple(range(4, 22)):
            return "any"
        return ",".join(map(str, value)) if value else "none"
    return str(value)


def _parse_value(option: RuleOption, text: str) -> RuleValue:
    """Parse text input; RuleSet performs the final domain validation."""
    value = text.strip().lower()
    if option.kind == "boolean":
        if value in ("yes", "y", "true", "on", "1"):
            return True
        if value in ("no", "n", "false", "off", "0"):
            return False
        raise ValueError("Enter yes or no")
    if option.kind == "integer":
        return int(value)
    if option.kind == "ratio":
        try:
            return Fraction(value.replace(":", "/"))
        except (ValueError, ZeroDivisionError):
            raise ValueError("Enter a positive payout ratio such as 3:2") from None
    if option.kind == "totals":
        if value == "any":
            return tuple(range(4, 22))
        if value == "none":
            return ()
        if not value:
            raise ValueError("Enter any, none, or doubling totals")
        totals = value.replace(",", " ").split()
        if not totals:
            raise ValueError("Enter any, none, or doubling totals")
        return tuple(sorted(set(int(total) for total in totals)))
    if option.kind == "choice":
        if value.isdecimal() and 1 <= int(value) <= len(option.choices):
            return option.choices[int(value) - 1]
        for choice in option.choices:
            if value == choice.value:
                return choice
        raise ValueError("Select one of the listed choices")
    raise ValueError(f"Unsupported setting kind: {option.kind}")


def update_rule(
    rules: RuleSet,
    field: str,
    text: str,
    *,
    options: tuple[RuleOption, ...] = RULE_OPTIONS,
) -> RuleSet:
    """Return validated rules after one edit, leaving the original immutable.

    Disabling resplits also disables resplitting aces. Enabling ace resplits
    enables general resplits. These related edits keep the rules consistent.
    The default schema exposes theory rules. Other adapters can supply an
    explicit schema, for example to include deck count for finite-shoe games.
    """
    option = next((option for option in options if option.field == field), None)
    if option is None:
        raise ValueError(f"Unknown editable setting: {field}")
    value = _parse_value(option, text)
    changes: dict[str, RuleValue] = {field: value}
    if field == "resplit_pairs" and value is False:
        changes["resplit_aces"] = False
    elif field == "resplit_aces" and value is True:
        changes["resplit_pairs"] = True
    return replace(rules, **changes)
