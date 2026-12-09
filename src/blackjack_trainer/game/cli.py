"""Linux terminal adapter for the finite-shoe game service."""

import argparse
from collections.abc import Callable, Sequence
from decimal import Decimal
from random import Random
from time import sleep
from typing import Final

from blackjack_trainer.cards import CardValue, hand_state
from blackjack_trainer.game.models import (
    GAME_DEFAULT_RULES,
    MAX_BASE_HANDS,
    GameView,
    Phase,
)
from blackjack_trainer.game.service import GameService
from blackjack_trainer.practice.settings_cli import select_rules
from blackjack_trainer.presentation.hand_labels import format_hand_total
from blackjack_trainer.rules import DealerProcedure, RuleSet
from blackjack_trainer.settings import GAME_RULE_OPTIONS

ACTION_PAUSE_SECONDS: Final[float] = 1.0


def _cards(cards: tuple[int, ...]) -> str:
    return " ".join(f"[{'A' if card == 11 else card}]" for card in cards)


def _dealer_line(
    cards: tuple[CardValue, ...], *, hidden: bool = False, label: str = "Dealer"
) -> str:
    if not cards:
        return f"{label}: no cards dealt"
    line = f"{label}: {_cards(cards)}{' [?]' if hidden else ''}"
    if len(cards) == 1:
        return line
    total, soft = hand_state(cards)
    score = format_hand_total(total, bool(soft))
    return f"{line} ({'visible ' if hidden else ''}{score})"


def _player_lines(view: GameView) -> list[str]:
    lines: list[str] = []
    for index, hand in enumerate(view.hands):
        marker = " ->" if index == view.active_hand else "   "
        lines.append(
            f"{marker} {_hand_label(view, index)}: {_cards(hand.cards)} "
            f"({format_hand_total(hand.total, hand.soft)}), wager ${hand.wager:.2f}"
        )
    return lines


def _hand_label(view: GameView, index: int) -> str:
    label = f"Hand {index + 1}"
    if view.base_hands > 1:
        label += f" (base {view.hands[index].base_hand_index + 1})"
    return label


def _format_money(view: GameView) -> str:
    return f"Available bankroll: ${view.bankroll:.2f}"


def _format_view(view: GameView, *, round_start: bool = False) -> str:
    """Format the current player decision without announcing future settlement."""
    header = f"Round {view.rounds_played} | Bankroll: ${view.bankroll:.2f}"
    if round_start:
        header += f" | Shoe: {view.round_start_cards_remaining}"
    lines = ["-" * 64, header]
    lines.extend(
        [
            _dealer_line(view.dealer_cards, hidden=view.dealer_hole_hidden),
            *_player_lines(view),
        ]
    )
    if view.phase is Phase.EARLY_SURRENDER:
        lines.append("Early surrender: decide before the dealer checks for blackjack.")
    if view.shuffle_pending:
        lines.append("Cut point reached: shuffle before the next round.")
    if view.legal_actions:
        lines.append(
            " | ".join(
                f"{index}. {action.title()}" for index, action in enumerate(view.legal_actions, 1)
            )
        )
    return "\n".join(lines)


def _show_transition(
    previous: GameView,
    current: GameView,
    *,
    write: Callable[[str], None],
    pause: Callable[[float], None],
) -> None:
    """Replay newly public dealer events, then results, then the money status.

    Simulation/settlement are atomic in the service. Only this adapter waits;
    a future Telegram adapter can replay the same data with asyncio.sleep().
    """
    pause(ACTION_PAUSE_SECONDS)
    new_round = previous.round_id != current.round_id
    if current.phase is Phase.COMPLETE:
        header = f"Round {current.rounds_played}"
        if new_round:
            # Automatic settlements (e.g. blackjack) must not reveal the final
            # bankroll in the header before the result is presented.
            committed_balance = current.bankroll - sum(
                (result.returned for result in current.results), Decimal(0)
            )
            header += f" | Bankroll: ${committed_balance:.2f} | Shoe: {current.round_start_cards_remaining}"
        write("\n".join(["-" * 64, header, *_player_lines(current)]))
        if new_round and len(current.dealer_cards) == 1:
            write(_dealer_line(current.dealer_cards))
    else:
        write(_format_view(current, round_start=new_round))
    offset = len(previous.dealer_events) if previous.round_id == current.round_id else 0
    for event in current.dealer_events[offset:]:
        if event.kind != "peek_clear":
            pause(ACTION_PAUSE_SECONDS)
            label = "Dealer reveals hole card" if event.kind == "reveal" else "Dealer draws"
            write(_dealer_line(event.cards, label=label))
            if (
                current.rules.dealer_procedure is DealerProcedure.NO_HOLE_CARD
                and len(event.cards) == 2
                and event.cards[0] in (10, 11)
                and event.total == 21
            ):
                write("Dealer has blackjack!")
    if current.phase is Phase.COMPLETE:
        pause(ACTION_PAUSE_SECONDS)
        lines = [
            f"{_hand_label(current, result.hand_index)}: {result.outcome.replace('_', ' ')}; "
            f"returned ${result.returned:.2f}; net ${result.profit:+.2f}"
            for result in current.results
        ]
        lines.append(f"Round net: ${current.round_profit:+.2f}")
        write("\n".join(lines))
        pause(ACTION_PAUSE_SECONDS)
        write(_format_money(current))
        if current.shuffle_pending:
            write("Shoe will be reshuffled before the next round.")


def run_game(
    service: GameService,
    initial_view: GameView,
    *,
    read: Callable[[str], str] = input,
    write: Callable[[str], None] = print,
    pause: Callable[[float], None] = sleep,
    rounds: int | None = None,
) -> GameView:
    """Play with one-second presentation pauses; inject pause to test without waiting."""
    view = initial_view
    economy = view.economy
    write(
        f"Blackjack game - finite shoe\nBase bet: ${economy.base_bet:.2f}. "
        f"Available bankroll: ${view.bankroll:.2f}. Insurance/even money disabled."
    )
    write(
        f"Decks: {view.rules.number_of_decks}; {view.rules.dealer_procedure.value}; "
        f"{'H17' if view.rules.dealer_hit_soft_17 else 'S17'}; surrender {view.rules.surrender.value}."
    )
    write(
        f"Base hands: {view.base_hands}; maximum hands after splits: "
        f"{view.base_hands * view.rules.max_split_hands}. Change with 'hands 1', 'hands 2', or 'hands 3' between rounds."
    )
    try:
        while True:
            if view.phase in (Phase.READY, Phase.COMPLETE):
                if rounds is not None and view.rounds_played >= rounds:
                    break
                total_bet = economy.base_bet * view.base_hands
                command = (
                    read(
                        f"Enter to deal ({view.base_hands} base hands, ${total_bet:.2f}); "
                        f"hands 1-{MAX_BASE_HANDS} to change; refill when below the base bet; q to quit: "
                    )
                    .strip()
                    .lower()
                )
                if command in ("q", "quit"):
                    break
                if command == "refill":
                    try:
                        view = service.refill_bankroll(
                            view.session_id,
                            expected_version=view.version,
                        )
                    except ValueError as error:
                        write(str(error))
                    else:
                        write(f"Added ${economy.replenishment:.2f}. {_format_money(view)}")
                    continue
                if command.split()[:1] == ["hands"]:
                    parts = command.split()
                    try:
                        if len(parts) != 2:
                            raise ValueError(f"Use hands N, where N is 1-{MAX_BASE_HANDS}.")
                        view = service.set_base_hands(
                            view.session_id,
                            int(parts[1]),
                            expected_version=view.version,
                        )
                    except ValueError as error:
                        write(str(error))
                    else:
                        write(
                            f"Base hands: {view.base_hands}; maximum hands after splits: "
                            f"{view.base_hands * view.rules.max_split_hands}; "
                            f"total base bet: ${economy.base_bet * view.base_hands:.2f}."
                        )
                    continue
                if command not in ("", "deal", "d"):
                    write(
                        f"Press Enter to deal, hands 1-{MAX_BASE_HANDS} to change, "
                        "refill when below the base bet, or q to quit."
                    )
                    continue
                previous_shuffles = view.shuffle_count
                previous = view
                try:
                    view = service.start_round(view.session_id, expected_version=view.version)
                except ValueError as error:
                    write(str(error))
                    continue
                if view.shuffle_count > previous_shuffles:
                    write("Shoe reshuffled.")
                _show_transition(previous, view, write=write, pause=pause)
                continue
            command = read("Action number/name (q quits): ").strip().lower()
            if command in ("q", "quit"):
                break
            action = next(
                (
                    action
                    for index, action in enumerate(view.legal_actions, 1)
                    if command in (str(index), action)
                ),
                None,
            )
            if action is None:
                write("Select a listed action number or name.")
                continue
            if view.round_id is None:
                raise RuntimeError("An active round must have an ID")
            previous = view
            view = service.submit_action(view.session_id, view.round_id, view.version, action)
            _show_transition(previous, view, write=write, pause=pause)
    except (EOFError, KeyboardInterrupt):
        write("\nGame stopped.")
    write(
        f"Session ended. Available bankroll: ${view.bankroll:.2f}; "
        f"rounds started: {view.rounds_played}; replenishments: {view.replenishments}."
    )
    if view.phase in (Phase.PLAYER, Phase.EARLY_SURRENDER):
        write(
            "The active round is unfinished; its wagers remain committed. Sessions are not saved yet."
        )
    return view


def _positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be positive")
    return number


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="blackjack_trainer game", description="Play finite-shoe blackjack."
    )
    parser.add_argument("--defaults", action="store_true", help="skip the game settings menu")
    parser.add_argument("--seed", type=int, help="reproduce shuffle/deal sequences")
    parser.add_argument("--rounds", type=_positive_int, help="stop after this many rounds")
    parser.add_argument(
        "--hands",
        type=int,
        choices=range(1, MAX_BASE_HANDS + 1),
        default=1,
        help="initial base hands; change between rounds with hands N (default: 1)",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)
    rules: RuleSet | None = (
        GAME_DEFAULT_RULES
        if args.defaults
        else select_rules(
            GAME_DEFAULT_RULES,
            options=GAME_RULE_OPTIONS,
            default_rules=GAME_DEFAULT_RULES,
            title="Game settings (this session)",
            start_label="start game",
            cancel_message="Game cancelled.",
        )
    )
    if rules is None:
        return 0
    service = GameService()
    view = service.start_session(rules, rng=Random(args.seed), base_hands=args.hands)
    run_game(service, view, rounds=args.rounds)
    return 0
