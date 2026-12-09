"""Data-only practice snapshots; no Telegram objects or retained user sessions."""

from dataclasses import dataclass
from math import isfinite

from blackjack_trainer.practice.generator import GeneratorSnapshot
from blackjack_trainer.practice.models import Exercise, Feedback, SessionStats
from blackjack_trainer.practice.service import grade_answer
from blackjack_trainer.rules import RuleSet
from blackjack_trainer.theory.strategy import StrategyResult

PRACTICE_ACTIONS = ("stand", "hit", "double", "split", "surrender")


def validate_values(values: object) -> None:
    """Validate complete numerical results before using a cache or saved feedback."""
    if not isinstance(values, tuple) or not 2 <= len(values) <= len(PRACTICE_ACTIONS):
        raise ValueError("Invalid practice action values")
    actions = []
    for pair in values:
        if (
            not isinstance(pair, tuple)
            or len(pair) != 2
            or pair[0] not in PRACTICE_ACTIONS
            or type(pair[1]) not in (int, float)
            or not isfinite(pair[1])
        ):
            raise ValueError("Invalid practice action value")
        actions.append(pair[0])
    if len(set(actions)) != len(actions) or not {"stand", "hit"} <= set(actions):
        raise ValueError("Incomplete practice action values")


@dataclass(frozen=True, slots=True)
class PracticeSnapshot:
    """Current question, immutable session rules, generator position and score."""

    session_id: str
    rules: RuleSet
    generator: GeneratorSnapshot
    exercise: Exercise
    feedback: Feedback | None = None
    stats: SessionStats = SessionStats()

    def __post_init__(self) -> None:
        if (
            not isinstance(self.exercise, Exercise)
            or not isinstance(self.stats, SessionStats)
            or (self.feedback is not None and not isinstance(self.feedback, Feedback))
        ):
            raise TypeError("Invalid practice question, feedback or statistics")
        for value in (self.session_id, self.exercise.exercise_id):
            if (
                not isinstance(value, str)
                or len(value) != 32
                or any(c not in "0123456789abcdef" for c in value)
            ):
                raise ValueError("Invalid practice identifier")
        if not isinstance(self.rules, RuleSet) or self.exercise.rules != self.rules:
            raise ValueError("The exercise must use its session rules")
        if not isinstance(self.generator, GeneratorSnapshot):
            raise TypeError("Invalid practice generator")
        actions = self.exercise.legal_actions
        if (
            not isinstance(actions, tuple)
            or not {"stand", "hit"} <= set(actions)
            or len(set(actions)) != len(actions)
            or any(action not in PRACTICE_ACTIONS for action in actions)
        ):
            raise ValueError("Invalid exercise actions")
        stats = self.stats
        if (
            type(stats.answered) is not int
            or type(stats.correct) is not int
            or not 0 <= stats.correct <= stats.answered
            or type(stats.total_ev_loss) not in (int, float)
            or not isfinite(stats.total_ev_loss)
            or stats.total_ev_loss < 0
        ):
            raise ValueError("Invalid practice statistics")
        if self.feedback is not None:
            feedback = self.feedback
            validate_values(feedback.action_evs)
            if (
                stats.answered < 1
                or feedback.exercise_id != self.exercise.exercise_id
                or tuple(action for action, _ in feedback.action_evs) != actions
                or type(feedback.is_correct) is not bool
                or not isinstance(feedback.best_actions, tuple)
                or any(
                    type(value) not in (int, float) or not isfinite(value)
                    for value in (
                        feedback.selected_ev,
                        feedback.best_ev,
                        feedback.ev_loss,
                    )
                )
            ):
                raise ValueError("Invalid practice feedback")
            expected = grade_answer(
                self.exercise,
                StrategyResult(feedback.action_evs),
                feedback.selected_action,
            )
            if (
                feedback != expected
                or stats.total_ev_loss < feedback.ev_loss
                or stats.correct < int(feedback.is_correct)
                or stats.answered - stats.correct < int(not feedback.is_correct)
            ):
                raise ValueError("Inconsistent practice feedback")

    @property
    def question_number(self) -> int:
        return self.stats.answered + int(self.feedback is None)
