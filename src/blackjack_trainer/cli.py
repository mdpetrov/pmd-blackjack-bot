"""Route top-level commands while preserving existing practice invocations."""

import argparse
import sys
from collections.abc import Sequence

from blackjack_trainer.game.cli import main as game_main
from blackjack_trainer.practice.cli import main as practice_main
from blackjack_trainer.theory.tables_cli import main as tables_main


def main(argv: Sequence[str] | None = None) -> int:
    """Run tables, explicit practice, or the original command-free practice CLI."""
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] == "tables":
        return tables_main(args[1:])
    if args and args[0] == "practice":
        return practice_main(args[1:])
    if args and args[0] == "game":
        return game_main(args[1:])
    if args and args[0] == "bot":
        from blackjack_trainer.telegram.cli import main as bot_main

        return bot_main(args[1:])
    if args and args[0] == "render-cards":
        from blackjack_trainer.presentation.cards_cli import main as render_main

        return render_main(args[1:])
    parser = argparse.ArgumentParser(
        prog="blackjack_trainer",
        description="Blackjack theory tables and decision practice.",
        epilog="No command starts practice. Existing practice options also work without a command.",
    )
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("practice", help="start terminal decision exercises")
    commands.add_parser("tables", help="select rules and display EV tables or export JSON")
    commands.add_parser("game", help="play finite-shoe blackjack")
    commands.add_parser("bot", help="run the Telegram foundation (optional telegram dependencies)")
    commands.add_parser(
        "render-cards",
        help="save an offline PNG card preview (optional rendering dependencies)",
    )
    if args and args[0] in ("-h", "--help"):
        parser.print_help()
        return 0
    if args and not args[0].startswith("-"):
        parser.error(f"unknown command: {args[0]}")
    return practice_main(args)
