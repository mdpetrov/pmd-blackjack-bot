"""Terminal tables, optional JSON export, and shared startup rule selection."""

import argparse
import json
import os
import sys
from collections.abc import Sequence
from dataclasses import asdict
from fractions import Fraction
from math import isfinite
from shutil import get_terminal_size

from blackjack_trainer.practice.settings_cli import select_rules
from blackjack_trainer.presentation.terminal_tables import render_tables
from blackjack_trainer.rules import DEFAULT_RULES
from blackjack_trainer.theory.tables import EVTable, TableKind, estimate_table


def _table_payload(table: EVTable) -> dict[str, object]:
    """Export immutable results to JSON-compatible containers without rounding."""
    return {
        "kind": table.kind.value,
        "rules": asdict(table.rules),
        "dealer_upcards": table.dealer_upcards,
        "ev_tolerance": table.ev_tolerance,
        "rows": [
            {
                "key": row.key,
                "player_hand": row.player_hand,
                "cells": [
                    {
                        "dealer_upcard": cell.dealer_upcard,
                        "action_evs": dict(cell.action_evs),
                        "best_action": cell.best_action,
                        "best_actions": cell.best_actions,
                        "best_ev": cell.best_ev,
                        "ev_percent": cell.ev_percent,
                    }
                    for cell in row.cells
                ],
            }
            for row in table.rows
        ],
    }


def _json_default(value: object) -> dict[str, int]:
    """Preserve payout ratios exactly in exported rule snapshots."""
    if isinstance(value, Fraction):
        return {"numerator": value.numerator, "denominator": value.denominator}
    raise TypeError(f"Cannot serialize {type(value).__name__}")


def _nonnegative_float(value: str) -> float:
    number = float(value)
    if not isfinite(number) or number < 0:
        raise argparse.ArgumentTypeError("must be finite and non-negative")
    return number


def _positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return number


def _read_setting(prompt: str) -> str:
    """Keep prompts off stdout so JSON output can be redirected safely."""
    print(prompt, file=sys.stderr, end="", flush=True)
    return input()


def _use_color(mode: str) -> bool:
    return mode == "always" or (
        mode == "auto"
        and sys.stdout.isatty()
        and os.environ.get("TERM") != "dumb"
        and "NO_COLOR" not in os.environ
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Select rules, estimate tables, and print terminal output or JSON."""
    parser = argparse.ArgumentParser(
        prog="blackjack_trainer tables",
        description="Select blackjack rules and show infinite-deck EV tables.",
    )
    parser.add_argument(
        "--kind",
        choices=["all", *(kind.value for kind in TableKind)],
        default="all",
        help="table to estimate (default: all)",
    )
    parser.add_argument(
        "--ev-tolerance",
        type=_nonnegative_float,
        default=1e-9,
        help="absolute EV tolerance for optimal-action ties (default: 1e-9)",
    )
    parser.add_argument(
        "--defaults",
        action="store_true",
        help="skip settings selection and use DEFAULT_RULES",
    )
    parser.add_argument(
        "--format",
        choices=("text", "json"),
        default="text",
        help="terminal table or structured JSON (default: text)",
    )
    parser.add_argument(
        "--color",
        choices=("auto", "always", "never"),
        default="auto",
        help="action colors for text output (default: auto)",
    )
    parser.add_argument(
        "--width",
        type=_positive_int,
        help="text layout width (default: detected terminal width)",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)
    rules = (
        DEFAULT_RULES
        if args.defaults
        else select_rules(
            read=_read_setting,
            write=lambda text: print(text, file=sys.stderr),
            title="Table settings (this estimation)",
            start_label="estimate tables",
            cancel_message="Table estimation cancelled.",
        )
    )
    if rules is None:
        return 0
    kinds = tuple(TableKind) if args.kind == "all" else (TableKind(args.kind),)
    try:
        tables = [estimate_table(kind, rules, ev_tolerance=args.ev_tolerance) for kind in kinds]
    except ValueError as error:
        parser.error(str(error))
    if args.format == "json":
        payload = {
            "model": "infinite_deck",
            "ev_unit": "net_return_per_original_wager",
            "tables": [_table_payload(table) for table in tables],
        }
        output = json.dumps(payload, indent=2, default=_json_default, allow_nan=False)
    else:
        output = render_tables(
            tables,
            width=args.width or get_terminal_size((120, 24)).columns,
            color=_use_color(args.color),
        )
    try:
        sys.stdout.write(output + "\n")
    except BrokenPipeError:
        sys.stdout.close()
    return 0
