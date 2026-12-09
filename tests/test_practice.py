"""Exercise generation, answer lifecycle, and terminal adapter checks."""

import io
import unittest
from contextlib import redirect_stderr
from dataclasses import replace
from random import Random

from blackjack_trainer.cards import CardValue, hand_state
from blackjack_trainer.practice.cli import main, run_session
from blackjack_trainer.practice.generator import GenerationMode, HandGenerator
from blackjack_trainer.practice.models import HandCategory, Situation
from blackjack_trainer.practice.service import (
    AlreadyAnsweredError,
    StaleExerciseError,
    Trainer,
)
from blackjack_trainer.rules import DEFAULT_RULES, RuleSet, SurrenderRule
from blackjack_trainer.theory.strategy import StrategyResult


class FixedGenerator:
    def generate(self) -> Situation:
        return Situation((6, 6), 6)


def tied_evaluator(
    player: tuple[CardValue, CardValue],
    dealer: tuple[CardValue],
    rules: RuleSet,
) -> StrategyResult:
    return StrategyResult((("stand", 0.25), ("hit", 0.25 - 5e-10), ("double", -0.1)))


class GeneratorTests(unittest.TestCase):
    def test_balanced_mode_visits_every_category_once_per_block(self) -> None:
        generator = HandGenerator(rng=Random(42))
        for _ in range(20):
            situations = [generator.generate() for _ in range(3)]
            self.assertEqual({situation.category for situation in situations}, set(HandCategory))
            for situation in situations:
                self.assertEqual(len(situation.player_hand), 2)
                self.assertLess(hand_state(situation.player_hand)[0], 21)

    def test_seed_reproduces_situations_in_both_modes(self) -> None:
        for mode in GenerationMode:
            first = HandGenerator(mode, Random(12))
            second = HandGenerator(mode, Random(12))
            self.assertEqual(
                [first.generate() for _ in range(50)],
                [second.generate() for _ in range(50)],
            )

    def test_random_deals_omit_naturals(self) -> None:
        generator = HandGenerator(GenerationMode.RANDOM, Random(3))
        for _ in range(500):
            self.assertLess(hand_state(generator.generate().player_hand)[0], 21)

    def test_situation_validation_and_pair_precedence(self) -> None:
        self.assertEqual(Situation((11, 11), 10).category, HandCategory.PAIR)
        self.assertEqual(Situation((11, 6), 10).category, HandCategory.SOFT)
        self.assertEqual(Situation((10, 6), 10).category, HandCategory.HARD)
        for cards, dealer, error in (
            ((11, 10), 6, ValueError),
            ((2,), 6, ValueError),
            ((True, 6), 6, TypeError),
            ((2, 6), 1, ValueError),
        ):
            with self.assertRaises(error):
                Situation(cards, dealer)


class TrainerTests(unittest.TestCase):
    def test_real_theory_integration_and_ev_loss(self) -> None:
        trainer = Trainer(FixedGenerator())
        session = trainer.start_session()
        exercise = trainer.next_exercise(session)
        self.assertIn("split", exercise.legal_actions)
        feedback = trainer.submit_answer(session, exercise.exercise_id, "stand")
        self.assertFalse(feedback.is_correct)
        self.assertIn("split", feedback.best_actions)
        self.assertGreater(feedback.ev_loss, 0)
        self.assertAlmostEqual(feedback.ev_loss, feedback.best_ev - feedback.selected_ev)
        self.assertEqual(trainer.get_stats(session).answered, 1)
        self.assertEqual(trainer.get_stats(session).correct, 0)
        next_exercise = trainer.next_exercise(session)
        trainer.submit_answer(session, next_exercise.exercise_id, "split")
        self.assertEqual(trainer.get_stats(session).accuracy, 0.5)

    def test_unanswered_question_is_not_replaced_and_illegal_answer_is_not_graded(
        self,
    ) -> None:
        trainer = Trainer(FixedGenerator())
        session = trainer.start_session()
        exercise = trainer.next_exercise(session)
        self.assertIs(exercise, trainer.next_exercise(session))
        with self.assertRaises(ValueError):
            trainer.submit_answer(session, exercise.exercise_id, "surrender")
        self.assertEqual(trainer.get_stats(session).answered, 0)
        self.assertIs(exercise, trainer.next_exercise(session))

    def test_duplicate_and_stale_answers_do_not_change_statistics(self) -> None:
        trainer = Trainer(FixedGenerator())
        session = trainer.start_session()
        exercise = trainer.next_exercise(session)
        feedback = trainer.submit_answer(session, exercise.exercise_id, "split")
        self.assertIs(trainer.submit_answer(session, exercise.exercise_id, "split"), feedback)
        with self.assertRaises(AlreadyAnsweredError):
            trainer.submit_answer(session, exercise.exercise_id, "stand")
        trainer.next_exercise(session)
        with self.assertRaises(StaleExerciseError):
            trainer.submit_answer(session, exercise.exercise_id, "split")
        self.assertEqual(trainer.get_stats(session).answered, 1)

    def test_tied_optimal_actions_are_accepted(self) -> None:
        trainer = Trainer(FixedGenerator(), evaluator=tied_evaluator)
        session = trainer.start_session()
        exercise = trainer.next_exercise(session)
        feedback = trainer.submit_answer(session, exercise.exercise_id, "hit")
        self.assertTrue(feedback.is_correct)
        self.assertEqual(feedback.best_actions, ("stand", "hit"))
        self.assertEqual(trainer.get_stats(session).accuracy, 1)
        trainer = Trainer(FixedGenerator(), evaluator=tied_evaluator, ev_tolerance=0.0)
        session = trainer.start_session()
        exercise = trainer.next_exercise(session)
        self.assertFalse(trainer.submit_answer(session, exercise.exercise_id, "hit").is_correct)

    def test_sessions_keep_rules_and_progress_separate(self) -> None:
        trainer = Trainer(FixedGenerator())
        first = trainer.start_session()
        other_rules = replace(DEFAULT_RULES, surrender=SurrenderRule.EARLY)
        second = trainer.start_session(other_rules)
        first_exercise = trainer.next_exercise(first)
        second_exercise = trainer.next_exercise(second)
        self.assertEqual(first_exercise.rules, DEFAULT_RULES)
        self.assertEqual(second_exercise.rules, other_rules)
        self.assertNotIn("surrender", first_exercise.legal_actions)
        self.assertIn("surrender", second_exercise.legal_actions)
        trainer.submit_answer(first, first_exercise.exercise_id, "split")
        self.assertEqual(trainer.get_stats(second).answered, 0)

    def test_unknown_session_and_invalid_tolerance(self) -> None:
        with self.assertRaises(KeyError):
            Trainer().next_exercise("missing")
        for value in (-1.0, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                Trainer(ev_tolerance=value)


class CliTests(unittest.TestCase):
    def test_invalid_input_retries_and_number_selects_action(self) -> None:
        output: list[str] = []
        answers = iter(("not an action", "4"))

        def read(prompt: str) -> str:
            self.assertNotIn("EV per original wager", "\n".join(output))
            return next(answers)

        stats = run_session(Trainer(FixedGenerator()), 1, read=read, write=output.append)
        transcript = "\n".join(output)
        self.assertEqual(stats.correct, 1)
        self.assertEqual(stats.answered, 1)
        self.assertIn("Enter a listed action", transcript)
        self.assertIn("Correct!", transcript)
        self.assertIn("EV per original wager", transcript)
        self.assertIn("1/1 correct", transcript)

    def test_named_wrong_answer_is_graded(self) -> None:
        output: list[str] = []
        stats = run_session(
            Trainer(FixedGenerator()), 1, read=lambda _: " STAND ", write=output.append
        )
        self.assertEqual(stats.correct, 0)
        self.assertEqual(stats.answered, 1)
        self.assertGreater(stats.total_ev_loss, 0)
        self.assertIn("Incorrect.", "\n".join(output))

    def test_continuation_uses_injected_read_only_between_questions(self) -> None:
        answers = iter(("split", "", "split"))
        prompts: list[str] = []

        def read(prompt: str) -> str:
            prompts.append(prompt)
            return next(answers)

        stats = run_session(Trainer(FixedGenerator()), 2, read=read, write=lambda _: None)
        self.assertEqual(stats.answered, 2)
        self.assertEqual(stats.correct, 2)
        self.assertEqual(len(prompts), 3)
        self.assertEqual(prompts[0], "Your action: ")
        self.assertIn("next exercise", prompts[1])
        self.assertEqual(prompts[2], "Your action: ")

    def test_quit_at_continuation_preserves_answer_without_generating_next_question(self) -> None:
        answers = iter(("split", " QUIT "))
        output: list[str] = []
        stats = run_session(
            Trainer(FixedGenerator()), 3, read=lambda _: next(answers), write=output.append
        )
        self.assertEqual(stats.answered, 1)
        self.assertEqual(stats.correct, 1)
        self.assertEqual(
            sum(text.startswith("Exercise 1/") for text in "\n".join(output).splitlines()), 1
        )
        self.assertNotIn("Exercise 2/", "\n".join(output))
        self.assertIn("1/1 correct", "\n".join(output))

    def test_quit_eof_and_interrupt_finish_without_grading(self) -> None:
        for exit_mode in ("quit", "eof", "interrupt"):

            def read(prompt: str, exit_mode: str = exit_mode) -> str:
                if exit_mode == "eof":
                    raise EOFError
                if exit_mode == "interrupt":
                    raise KeyboardInterrupt
                return "q"

            output: list[str] = []
            stats = run_session(Trainer(FixedGenerator()), read=read, write=output.append)
            self.assertEqual(stats.answered, 0)
            self.assertIn("0/0 correct", "\n".join(output))

    def test_invalid_question_count(self) -> None:
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
            main(["--questions", "0"])
        self.assertEqual(error.exception.code, 2)
        with self.assertRaises(ValueError):
            run_session(Trainer(), questions=0)


if __name__ == "__main__":
    unittest.main()
