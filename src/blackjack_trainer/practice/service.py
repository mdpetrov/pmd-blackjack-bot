"""Practice application logic with in-memory sessions and no UI dependencies."""

from collections.abc import Callable
from dataclasses import dataclass, field
from math import isclose, isfinite
from uuid import uuid4

from blackjack_trainer.cards import CardValue
from blackjack_trainer.practice.generator import HandGenerator, SituationGenerator
from blackjack_trainer.practice.models import Exercise, Feedback, SessionStats
from blackjack_trainer.rules import DEFAULT_RULES, RuleSet
from blackjack_trainer.theory.strategy import Action, StrategyResult, optimal_action

type Evaluator = Callable[
    [tuple[CardValue, CardValue], tuple[CardValue], RuleSet],
    StrategyResult,
]


class StaleExerciseError(ValueError):
    """An answer refers to an exercise that is no longer active."""


class AlreadyAnsweredError(ValueError):
    """A different answer was submitted after an exercise was graded."""


def grade_answer(
    exercise: Exercise,
    solution: StrategyResult,
    action: Action,
    *,
    ev_tolerance: float = 1e-9,
) -> Feedback:
    """Grade one legal answer without mutating a session; shared by CLI and bot."""
    if not isfinite(ev_tolerance) or ev_tolerance < 0:
        raise ValueError("ev_tolerance must be finite and non-negative")
    if action not in exercise.legal_actions:
        raise ValueError("Select one of the exercise's legal actions")
    best_ev = solution.best_ev
    best_actions = tuple(
        candidate
        for candidate, ev in solution.values
        if isclose(ev, best_ev, rel_tol=0.0, abs_tol=ev_tolerance)
    )
    selected_ev = solution.action_evs[action]
    return Feedback(
        exercise.exercise_id,
        action,
        best_actions,
        action in best_actions,
        selected_ev,
        best_ev,
        max(0.0, best_ev - selected_ev),
        solution.values,
    )


def record_feedback(stats: SessionStats, feedback: Feedback) -> SessionStats:
    """Add an answer exactly once after the caller validates session/version IDs."""
    return SessionStats(
        stats.answered + 1,
        stats.correct + int(feedback.is_correct),
        stats.total_ev_loss + feedback.ev_loss,
    )


@dataclass(slots=True)
class _Session:
    """Server-side state; solution must never be exposed in an exercise view."""

    rules: RuleSet
    exercise: Exercise | None = None
    solution: StrategyResult | None = None
    feedback: Feedback | None = None
    stats: SessionStats = field(default_factory=SessionStats)


class Trainer:
    """Create exercises, grade legal answers, and track progress by session ID.

    This service is synchronous and stores sessions in memory. An adapter may
    map a Telegram user to a session ID; persistence and concurrency management
    can be added there without changing exercise/feedback models. Inject an
    evaluator/generator to test grading independently of expensive calculations.
    """

    def __init__(
        self,
        generator: SituationGenerator | None = None,
        *,
        evaluator: Evaluator = optimal_action,
        ev_tolerance: float = 1e-9,
    ) -> None:
        if not isfinite(ev_tolerance) or ev_tolerance < 0:
            raise ValueError("ev_tolerance must be finite and non-negative")
        self._generator = generator if generator is not None else HandGenerator()
        self._evaluator = evaluator
        self._ev_tolerance = ev_tolerance
        self._sessions: dict[str, _Session] = {}

    def start_session(self, rules: RuleSet = DEFAULT_RULES) -> str:
        """Start a session with an immutable rules snapshot and return its ID."""
        if not isinstance(rules, RuleSet):
            raise TypeError("rules must be a RuleSet")
        session_id = uuid4().hex
        self._sessions[session_id] = _Session(rules)
        return session_id

    def _get_session(self, session_id: str) -> _Session:
        try:
            return self._sessions[session_id]
        except KeyError:
            raise KeyError("Unknown practice session") from None

    def next_exercise(self, session_id: str) -> Exercise:
        """Return the active unanswered exercise, or generate the next one.

        Repeating this call before answering returns the same exercise, so an
        adapter retry cannot silently replace a user's question.
        """
        session = self._get_session(session_id)
        if session.exercise is not None and session.feedback is None:
            return session.exercise
        situation = self._generator.generate()
        solution = self._evaluator(situation.player_hand, (situation.dealer_upcard,), session.rules)
        exercise = Exercise(
            uuid4().hex,
            situation,
            session.rules,
            tuple(action for action, _ in solution.values),
        )
        session.exercise = exercise
        session.solution = solution
        session.feedback = None
        return exercise

    def submit_answer(self, session_id: str, exercise_id: str, action: Action) -> Feedback:
        """Grade an answer and return feedback, accepting EV ties within tolerance.

        Illegal/stale answers do not change statistics. Repeating the same
        submitted answer returns its feedback without counting it again; a
        different answer to an already graded exercise is rejected.
        """
        session = self._get_session(session_id)
        exercise, solution = session.exercise, session.solution
        if exercise is None or exercise.exercise_id != exercise_id or solution is None:
            raise StaleExerciseError("This exercise is no longer active")
        if session.feedback is not None:
            if action == session.feedback.selected_action:
                return session.feedback
            raise AlreadyAnsweredError("This exercise has already been answered")
        feedback = grade_answer(exercise, solution, action, ev_tolerance=self._ev_tolerance)
        session.stats = record_feedback(session.stats, feedback)
        session.feedback = feedback
        return feedback

    def get_stats(self, session_id: str) -> SessionStats:
        """Return an immutable progress snapshot without an answer key."""
        return self._get_session(session_id).stats
