"""Text terminal adapter for decision exercises; no Telegram dependencies."""

import argparse
from collections.abc import Callable, Sequence
from random import Random

from blackjack_trainer.cards import hand_state
from blackjack_trainer.practice.generator import GenerationMode, HandGenerator
from blackjack_trainer.practice.models import Exercise, Feedback, SessionStats
from blackjack_trainer.practice.service import Trainer
from blackjack_trainer.practice.settings_cli import select_rules
from blackjack_trainer.presentation.hand_labels import format_hand_total
from blackjack_trainer.rules import (
    DEFAULT_RULES,
    DealerProcedure,
    RuleSet,
    SurrenderRule,
)
from blackjack_trainer.theory.strategy import Action


def _format_card(card: int) -> str:
    return "A" if card == 11 else str(card)


def _format_rules(rules: RuleSet) -> str:
    dealer = "H17" if rules.dealer_hit_soft_17 else "S17"
    double = (
        "any initial total"
        if rules.double_totals == tuple(range(4, 22))
        else ",".join(map(str, rules.double_totals))
        if rules.double_totals
        else "disabled"
    )
    return (
        f"Rules: {dealer}; {rules.dealer_procedure.value}; surrender {rules.surrender.value}\n"
        f"Double: {double}; soft {'yes' if rules.double_soft_hands else 'no'}; "
        f"after split {'yes' if rules.double_after_split else 'no'}\n"
        f"Split: max {rules.max_split_hands} hands; resplit {'yes' if rules.resplit_pairs else 'no'}; "
        f"resplit aces {'yes' if rules.resplit_aces else 'no'}; "
        f"hit split aces {'yes' if rules.hit_split_aces else 'no'}\n"
        f"Blackjack pays {rules.blackjack_payout.numerator}:{rules.blackjack_payout.denominator}."
    )


def _format_exercise(exercise: Exercise, number: int, total_questions: int) -> str:
    situation = exercise.situation
    total, soft_aces = hand_state(situation.player_hand)
    cards = " ".join(f"[{_format_card(card)}]" for card in situation.player_hand)
    lines = [
        "-" * 56,
        f"Exercise {number}/{total_questions} ({situation.category.value})",
        f"Dealer: [{_format_card(situation.dealer_upcard)}]",
        f"You:    {cards}  ({format_hand_total(total, bool(soft_aces))})",
    ]
    if situation.dealer_upcard in (10, 11):
        rules = exercise.rules
        if rules.dealer_procedure is DealerProcedure.HOLE_CARD_PEEK:
            early = rules.surrender is SurrenderRule.EARLY and (
                rules.early_surrender_against_ace
                if situation.dealer_upcard == 11
                else rules.early_surrender_against_ten
            )
            lines.append(
                "Early surrender is before the peek; action EVs include blackjack risk."
                if early
                else "Dealer checked: no blackjack."
            )
        else:
            lines.append("Dealer blackjack remains possible.")
    lines.append(
        "  ".join(
            f"{index}. {action.title()}"
            for index, action in enumerate(exercise.legal_actions, start=1)
        )
    )
    return "\n".join(lines)


def _parse_action(text: str, legal_actions: tuple[Action, ...]) -> Action | None:
    if text.isdecimal():
        index = int(text) - 1
        return legal_actions[index] if 0 <= index < len(legal_actions) else None
    return next((action for action in legal_actions if action == text), None)


def _format_feedback(feedback: Feedback) -> str:
    best = ", ".join(action.title() for action in feedback.best_actions)
    lines = [
        f"{'Correct!' if feedback.is_correct else 'Incorrect.'} Best: {best}.",
        "Action       EV per original wager",
    ]
    for action, ev in feedback.action_evs:
        marker = " *" if action in feedback.best_actions else ""
        lines.append(f"{action.title():<12} {ev:+.2%}{marker}")
    lines.append(f"EV lost: {feedback.ev_loss:.2%} units.")
    return "\n".join(lines)


def _format_summary(stats: SessionStats) -> str:
    return (
        f"\nSession: {stats.correct}/{stats.answered} correct ({stats.accuracy:.1%}).\n"
        f"Average EV lost: {stats.average_ev_loss:.6f} units per answer."
    )


def run_session(
    trainer: Trainer,
    questions: int = 10,
    rules: RuleSet = DEFAULT_RULES,
    *,
    read: Callable[[str], str] = input,
    write: Callable[[str], None] = print,
) -> SessionStats:
    """Run a terminal session; injectable I/O also supports noninteractive tests.

    Accept an action's number or full name; q/quit, EOF, and Ctrl+C end cleanly.
    Invalid input retries the current exercise without grading or advancing it.
    Returns the final statistics. Session state is currently in memory only.
    """
    if type(questions) is not int or questions < 1:
        raise ValueError("questions must be a positive integer")
    session_id = trainer.start_session(rules)
    write("Blackjack decision practice - infinite deck\nChoose an action number or name. q = quit.")
    write(_format_rules(rules))
    try:
        for number in range(1, questions + 1):
            exercise = trainer.next_exercise(session_id)
            write(_format_exercise(exercise, number, questions))
            while True:
                answer = read("Your action: ").strip().lower()
                if answer in ("q", "quit"):
                    stats = trainer.get_stats(session_id)
                    write(_format_summary(stats))
                    return stats
                action = _parse_action(answer, exercise.legal_actions)
                if action is None:
                    write("Enter a listed action number or name, or q to quit.")
                    continue
                feedback = trainer.submit_answer(session_id, exercise.exercise_id, action)
                write(_format_feedback(feedback))
                break
            if number < questions:
                continuation = read("\nPress Enter for the next exercise (q to quit): ")
                if continuation.strip().lower() in ("q", "quit"):
                    break
    except (EOFError, KeyboardInterrupt):
        write("\nSession ended.")
    stats = trainer.get_stats(session_id)
    write(_format_summary(stats))
    return stats


def _positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a positive integer") from None
    if number < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return number


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point: choose session length, generation mode, and optional seed."""
    parser = argparse.ArgumentParser(
        description="Practice optimal blackjack decisions in your terminal."
    )
    parser.add_argument(
        "-q",
        "--questions",
        type=_positive_int,
        default=10,
        help="number of exercises (default: 10)",
    )
    parser.add_argument(
        "-m",
        "--mode",
        choices=[mode.value for mode in GenerationMode],
        default=GenerationMode.BALANCED.value,
        help="balanced hard/soft/pair groups or random deals (default: balanced)",
    )
    parser.add_argument("-s", "--seed", type=int, help="repeat the same generated card situations")
    parser.add_argument(
        "--defaults",
        action="store_true",
        help="skip settings selection and use DEFAULT_RULES",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)
    rules = DEFAULT_RULES if args.defaults else select_rules()
    if rules is None:
        return 0
    generator = HandGenerator(GenerationMode(args.mode), Random(args.seed))
    print(f"Generation: {args.mode}. Progress lasts for this session.")
    run_session(Trainer(generator), args.questions, rules=rules)
    return 0
