"""Durable Telegram exercises, shared grading, worker caching and real dispatch."""

import asyncio
import json
import sqlite3
import unittest
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime
from importlib.util import find_spec
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from unittest.mock import patch

from blackjack_trainer.practice.async_service import (
    CachedEvaluator,
    EvaluationError,
    PracticeSessions,
)
from blackjack_trainer.practice.generator import GenerationMode, HandGenerator
from blackjack_trainer.practice.models import Exercise, SessionStats, Situation
from blackjack_trainer.practice.state import PracticeSnapshot
from blackjack_trainer.rules import DealerProcedure, SurrenderRule
from blackjack_trainer.storage.cache import EstimationCache
from blackjack_trainer.storage.json_store import JsonUserStore, StorageError
from blackjack_trainer.storage.models import (
    BOT_DEFAULT_RULES,
    USER_SCHEMA_VERSION,
    NavigationState,
    UserDocument,
    user_to_json,
)
from blackjack_trainer.telegram.callbacks import BotCallback
from blackjack_trainer.telegram.service import FoundationService
from blackjack_trainer.theory.strategy import StrategyResult, optimal_action


class RecordingEvaluator:
    """Fast deterministic test evaluator; production work uses process workers."""

    def __init__(self) -> None:
        self.calls = []
        self.result = None
        self.failure = None
        self.entered = None
        self.release = None

    async def evaluate(self, situation, rules):
        self.calls.append((situation, rules))
        if self.entered is not None:
            self.entered.set()
            await self.release.wait()
        if self.failure is not None:
            raise self.failure
        return self.result or optimal_action(
            situation.player_hand, (situation.dealer_upcard,), rules
        )

    async def aclose(self):
        pass


class SeededSessions(PracticeSessions):
    async def start(self, rules, mode, *, rng=None):
        return await super().start(rules, mode, rng=Random(18) if rng is None else rng)


ACTION_LABELS = {
    "stand": "🟩 Stand",
    "hit": "🟦 Hit",
    "double": "🟨 Double",
    "split": "🟪 Split",
    "surrender": "🟥 Surrender",
}


def card_lines(screen):
    lines = screen.text.splitlines()
    return tuple(
        lines[index + 1]
        for index, line in enumerate(lines[:-1])
        if line in ("🎩 Dealer", "🃏 Your hand")
    )


def buttons(screen):
    return [button for row in screen.rows for button in row]


def button(screen, label):
    return next(candidate for candidate in buttons(screen) if candidate.text == label)


class DurablePracticeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.store = JsonUserStore(self.root / "users")
        self.evaluator = RecordingEvaluator()
        self.service = self.new_service()

    def new_service(self):
        service = FoundationService(JsonUserStore(self.root / "users"), evaluator=self.evaluator)
        service.practice = SeededSessions(self.evaluator)
        return service

    async def start(self, mode="balanced", user_id=42):
        setup = await self.service.command(user_id, "practice")
        return await self.service.callback(user_id, button(setup, f"Start {mode} session").data)

    async def answer(self, screen, action=None, user_id=42):
        snapshot = (await self.store.get(user_id)).practice
        solution = self.evaluator.result or optimal_action(
            snapshot.exercise.situation.player_hand,
            (snapshot.exercise.situation.dealer_upcard,),
            snapshot.rules,
        )
        selected = solution.best_action if action is None else action
        return await self.service.callback(user_id, button(screen, ACTION_LABELS[selected]).data)

    async def test_complete_practice_flow_hides_solution_until_answer(self) -> None:
        screen = await self.start()
        document = await self.store.get(42)
        snapshot = document.practice
        self.assertIn("🎩 Dealer", screen.text)
        self.assertIn("🃏 Your hand", screen.text)
        self.assertNotIn("Best:", screen.text)
        self.assertNotIn("Action EV", screen.text)
        self.assertNotIn("$", screen.text)
        self.assertNotIn("Session:", screen.text)
        self.assertNotIn("Average EV loss:", screen.text)
        self.assertEqual(
            {
                candidate.data.split(":")[3]
                for candidate in buttons(screen)
                if ":practice_answer:" in candidate.data
            },
            set(snapshot.exercise.legal_actions),
        )
        self.assertTrue(
            all(len(candidate.data.encode("utf-8")) <= 64 for candidate in buttons(screen))
        )
        saved = json.loads((self.root / "users/42.json").read_text(encoding="utf-8"))
        self.assertIsNone(saved["practice"]["feedback"])
        self.assertNotIn("solution", saved["practice"])
        feedback = await self.answer(screen)
        snapshot = (await self.store.get(42)).practice
        self.assertIn("Correct!", feedback.text)
        self.assertIn("Action EV", feedback.text)
        self.assertIn("percentage points", feedback.text)
        self.assertNotIn("Session:", feedback.text)
        self.assertNotIn("Average EV loss:", feedback.text)
        self.assertEqual(snapshot.stats, SessionStats(1, 1, 0.0))
        next_screen = await self.service.callback(42, button(feedback, "Next question").data)
        next_snapshot = (await self.store.get(42)).practice
        self.assertNotEqual(snapshot.exercise.exercise_id, next_snapshot.exercise.exercise_id)
        self.assertEqual(next_snapshot.stats, snapshot.stats)
        self.assertIn("Question 2", next_screen.text)
        self.assertNotIn("Session:", next_screen.text)

    async def test_rules_appear_only_after_successful_new_session_start(self) -> None:
        setup = await self.service.command(42, "practice")
        start_data = button(setup, "Start balanced session").data
        initial = await self.service.callback(42, start_data)
        self.assertIn("Rules: S17", initial.text)
        self.assertIn("Double:", initial.text)
        self.assertIn("Split:", initial.text)
        self.assertIn("Surrender:", initial.text)
        stale = await self.service.callback(42, start_data)
        self.assertEqual(stale.notice, self.service.texts.text("stale"))
        retry = await self.service.text(42, "not an action")
        self.service = self.new_service()
        resumed = await self.service.command(42, "practice")
        feedback = await self.answer(resumed)
        next_question = await self.service.callback(42, button(feedback, "Next question").data)
        for screen in (stale, retry, resumed, feedback, next_question):
            with self.subTest(screen=screen.text):
                for heading in (
                    "Rules:",
                    "Double:",
                    "Split:",
                    "Surrender:",
                    "Session rules stay fixed.",
                ):
                    self.assertFalse(
                        any(line.startswith(heading) for line in screen.text.splitlines())
                    )

    async def test_decorative_suits_remain_stable_without_mutating_saved_cards_or_generator(
        self,
    ) -> None:
        initial = await self.start()
        snapshot = (await self.store.get(42)).practice
        self.assertRegex(initial.text, r"🎩 Dealer\n\[(?:A|10|J|Q|K|[2-9])(?:♠|♥️|♦️|♣)\]")
        self.assertRegex(
            initial.text,
            r"🃏 Your hand\n🔹 \[(?:A|10|J|Q|K|[2-9])(?:♠|♥️|♦️|♣)\] \[(?:A|10|J|Q|K|[2-9])(?:♠|♥️|♦️|♣)\]",
        )
        dealer_line = card_lines(initial)[0]
        self.assertNotIn("(", dealer_line)
        self.service = self.new_service()
        resumed = await self.service.command(42, "practice")
        self.assertEqual(card_lines(resumed), card_lines(initial))
        self.assertEqual((await self.store.get(42)).practice, snapshot)
        feedback = await self.answer(resumed)
        self.assertEqual(card_lines(feedback), card_lines(initial))
        saved = (await self.store.get(42)).practice
        self.assertEqual(saved.exercise, snapshot.exercise)
        self.assertEqual(saved.generator, snapshot.generator)

    async def test_all_action_labels_have_expected_colors_with_plain_callback_keys(
        self,
    ) -> None:
        rules = replace(BOT_DEFAULT_RULES, surrender=SurrenderRule.LATE)
        exercise = Exercise("a" * 32, Situation((8, 8), 6), rules, tuple(ACTION_LABELS))
        snapshot = PracticeSnapshot(
            "b" * 32, rules, HandGenerator(rng=Random(1)).snapshot(), exercise
        )
        document = await self.store.update(
            42,
            lambda old: replace(old, practice=snapshot, state=NavigationState("practice")),
        )
        screen = self.service.render(document)
        action_buttons = [
            candidate for candidate in buttons(screen) if ":practice_answer:" in candidate.data
        ]
        self.assertEqual(
            [candidate.text for candidate in action_buttons],
            list(ACTION_LABELS.values()),
        )
        self.assertEqual(
            [BotCallback.decode(candidate.data).argument for candidate in action_buttons],
            list(ACTION_LABELS),
        )
        for action, label in ACTION_LABELS.items():
            self.assertEqual(self.service.texts.text(f"action_{action}"), label)
        self.evaluator.result = StrategyResult(
            tuple((action, index / 10) for index, action in enumerate(ACTION_LABELS))
        )
        feedback = await self.service.text(42, "stand")
        for label in ACTION_LABELS.values():
            self.assertIn(f"{label}:", feedback.text)
        self.assertIn("Your choice: 🟩 Stand", feedback.text)
        self.assertNotIn("Session:", feedback.text)
        persisted = json.loads((self.root / "users/42.json").read_text(encoding="utf-8"))
        self.assertEqual(persisted["practice"]["stats"]["answered"], 1)
        self.assertEqual(persisted["practice"]["stats"]["correct"], 0)
        self.assertAlmostEqual(persisted["practice"]["stats"]["total_ev_loss"], 0.4)

    async def test_dealer_peek_and_blackjack_risk_context_remains_on_resumed_questions(
        self,
    ) -> None:
        cases = (
            (BOT_DEFAULT_RULES, "Dealer checked: no blackjack."),
            (
                replace(BOT_DEFAULT_RULES, dealer_procedure=DealerProcedure.NO_HOLE_CARD),
                "Dealer blackjack remains possible.",
            ),
            (
                replace(BOT_DEFAULT_RULES, surrender=SurrenderRule.EARLY),
                "Early surrender precedes the peek; all action EVs include dealer-blackjack risk.",
            ),
        )
        for rules, expected in cases:
            with self.subTest(procedure=rules.dealer_procedure, surrender=rules.surrender):
                exercise = Exercise("a" * 32, Situation((11, 6), 11), rules, ("stand", "hit"))
                snapshot = PracticeSnapshot(
                    "b" * 32, rules, HandGenerator(rng=Random(1)).snapshot(), exercise
                )
                document = await self.store.update(
                    42,
                    lambda old, snapshot=snapshot: replace(
                        old, practice=snapshot, state=NavigationState("practice")
                    ),
                )
                screen = self.service.render(document)
                self.assertIn(expected, screen.text)
                self.assertNotIn("Rules:", screen.text)
                self.assertNotIn("Session:", screen.text)

    async def test_random_mode_and_restart_keep_exact_unanswered_question(self) -> None:
        screen = await self.start("random")
        before = (await self.store.get(42)).practice
        calls = len(self.evaluator.calls)
        self.service = self.new_service()
        restored = await self.service.command(42, "practice")
        self.assertEqual((await self.store.get(42)).practice, before)
        self.assertEqual(len(self.evaluator.calls), calls)
        self.assertEqual(card_lines(restored), card_lines(screen))
        self.assertIn("Rules:", screen.text)
        self.assertNotIn("Rules:", restored.text)
        self.assertIs(before.generator.mode, GenerationMode.RANDOM)

    async def test_feedback_and_balanced_cycle_survive_restarts(self) -> None:
        screen = await self.start()
        categories = []
        for index in range(3):
            snapshot = (await self.store.get(42)).practice
            categories.append(snapshot.exercise.situation.category)
            feedback = await self.answer(screen)
            saved = (await self.store.get(42)).practice
            self.service = self.new_service()
            restored = await self.service.command(42, "practice")
            self.assertEqual((await self.store.get(42)).practice, saved)
            self.assertEqual(restored.text, feedback.text)
            if index < 2:
                expected_generator = HandGenerator.from_snapshot(saved.generator)
                expected_situation = expected_generator.generate()
                screen = await self.service.callback(42, button(restored, "Next question").data)
                current = (await self.store.get(42)).practice
                self.assertEqual(current.exercise.situation, expected_situation)
                self.assertEqual(current.generator, expected_generator.snapshot())
        self.assertEqual(len(set(categories)), 3)
        self.assertEqual((await self.store.get(42)).practice.stats.answered, 3)

    async def test_duplicate_answers_and_next_buttons_count_once(self) -> None:
        screen = await self.start()
        snapshot = (await self.store.get(42)).practice
        old_answer = button(screen, ACTION_LABELS[snapshot.exercise.legal_actions[0]]).data
        replies = await asyncio.gather(
            self.service.callback(42, old_answer), self.service.callback(42, old_answer)
        )
        self.assertEqual((await self.store.get(42)).practice.stats.answered, 1)
        self.assertEqual(
            sum(reply.notice == self.service.texts.text("stale") for reply in replies),
            1,
        )
        current = self.service.render(await self.store.get(42))
        next_button = button(current, "Next question").data
        generator = HandGenerator.from_snapshot((await self.store.get(42)).practice.generator)
        generator.generate()
        await asyncio.gather(
            self.service.callback(42, next_button),
            self.service.callback(42, next_button),
        )
        after = await self.store.get(42)
        self.assertEqual(after.practice.stats.answered, 1)
        self.assertEqual(after.practice.generator, generator.snapshot())
        stale = await self.service.callback(42, old_answer)
        self.assertEqual(stale.notice, self.service.texts.text("stale"))
        self.assertEqual(await self.store.get(42), after)

    async def test_forged_next_and_illegal_action_do_not_mutate_question(self) -> None:
        await self.start()
        before = await self.store.get(42)
        for action, argument in (
            ("practice_next", ""),
            ("practice_answer", "insurance"),
        ):
            reply = await self.service.callback(
                42, BotCallback(before.revision, action, argument).encode()
            )
            self.assertEqual(reply.notice, self.service.texts.text("invalid_button"))
            self.assertEqual(await self.store.get(42), before)

    async def test_tied_actions_use_same_grading_as_cli(self) -> None:
        self.evaluator.result = StrategyResult((("stand", 0.25), ("hit", 0.2500000005)))
        screen = await self.start()
        feedback = await self.answer(screen, "stand")
        saved = (await self.store.get(42)).practice
        self.assertEqual(saved.feedback.best_actions, ("stand", "hit"))
        self.assertTrue(saved.feedback.is_correct)
        self.assertIn("Best: 🟩 Stand, 🟦 Hit", feedback.text)
        self.assertEqual(saved.stats.correct, 1)

    async def test_settings_changes_preserve_session_rules_until_new_session(
        self,
    ) -> None:
        await self.start()
        original = (await self.store.get(42)).practice
        await self.store.update(
            42,
            lambda old: replace(
                old,
                settings=replace(
                    old.settings,
                    rules=replace(old.settings.rules, dealer_hit_soft_17=True),
                ),
            ),
        )
        resumed = await self.service.command(42, "practice")
        self.assertEqual((await self.store.get(42)).practice, original)
        self.assertNotIn("Rules:", resumed.text)
        self.assertFalse((await self.store.get(42)).practice.rules.dealer_hit_soft_17)
        setup = await self.service.callback(42, button(resumed, "New session").data)
        self.assertIn("resets", setup.text)
        fresh = await self.service.callback(42, button(setup, "Start balanced session").data)
        snapshot = (await self.store.get(42)).practice
        self.assertNotEqual(snapshot.session_id, original.session_id)
        self.assertTrue(snapshot.rules.dealer_hit_soft_17)
        self.assertEqual(snapshot.stats.answered, 0)
        self.assertIn("H17", fresh.text)
        resumed_fresh = await self.service.command(42, "practice")
        self.assertNotIn("Rules:", resumed_fresh.text)

    async def test_new_session_setup_can_resume_instead_of_reset(self) -> None:
        screen = await self.start()
        await self.answer(screen)
        snapshot = (await self.store.get(42)).practice
        current = self.service.render(await self.store.get(42))
        setup = await self.service.callback(42, button(current, "New session").data)
        await self.service.callback(42, button(setup, "Resume practice").data)
        self.assertEqual((await self.store.get(42)).practice, snapshot)

    async def test_profiles_and_scores_are_isolated_between_users(self) -> None:
        first = await self.start(user_id=42)
        await self.start(user_id=43)
        other = await self.store.get(43)
        await self.answer(first, user_id=42)
        self.assertEqual(await self.store.get(43), other)
        self.assertNotEqual(
            (await self.store.get(42)).practice.session_id, other.practice.session_id
        )

    async def test_failed_calculation_keeps_old_question_and_score(self) -> None:
        screen = await self.start()
        before = await self.store.get(42)
        self.evaluator.failure = EvaluationError("worker failed")
        with self.assertLogs("blackjack_trainer.telegram.service", level="ERROR"):
            response = await self.service.callback(42, button(screen, "🟩 Stand").data)
        self.assertEqual(response.notice, self.service.texts.text("practice_calculation_error"))
        self.assertNotIn("Rules:", response.text)
        self.assertEqual(await self.store.get(42), before)

    async def test_failed_save_can_retry_answer_without_double_scoring(self) -> None:
        screen = await self.start()
        action = button(screen, "🟩 Stand").data
        before = (self.root / "users/42.json").read_bytes()
        with (
            patch(
                "blackjack_trainer.storage.json_store.os.replace",
                side_effect=OSError("disk failure"),
            ),
            self.assertRaises(StorageError),
        ):
            await self.service.callback(42, action)
        self.assertEqual((self.root / "users/42.json").read_bytes(), before)
        await self.service.callback(42, action)
        self.assertEqual((await self.store.get(42)).practice.stats.answered, 1)

    async def test_navigation_during_calculation_cannot_be_overwritten(self) -> None:
        setup = await self.service.command(42, "practice")
        self.evaluator.entered, self.evaluator.release = (
            asyncio.Event(),
            asyncio.Event(),
        )
        request = asyncio.create_task(
            self.service.callback(42, button(setup, "Start balanced session").data)
        )
        await asyncio.wait_for(self.evaluator.entered.wait(), 3)
        await self.service.command(42, "menu")
        self.evaluator.release.set()
        reply = await request
        self.assertEqual(reply.notice, self.service.texts.text("stale"))
        self.assertEqual((await self.store.get(42)).state.screen, "menu")
        self.assertIsNone((await self.store.get(42)).practice)

    async def test_text_action_and_cancel_resume_preserve_score(self) -> None:
        await self.start()
        feedback = await self.service.text(42, "stand")
        self.assertIn("Your choice: 🟩 Stand", feedback.text)
        await self.service.command(42, "cancel")
        await self.service.command(42, "start")
        restored = await self.service.command(42, "practice")
        self.assertEqual(restored.text, feedback.text)
        self.assertEqual((await self.store.get(42)).practice.stats.answered, 1)

    async def test_rules_control_action_buttons_and_ace_score(self) -> None:
        rules = replace(
            BOT_DEFAULT_RULES,
            double_totals=(),
            max_split_hands=1,
            surrender=SurrenderRule.NONE,
            dealer_procedure=DealerProcedure.NO_HOLE_CARD,
        )
        situation = Situation((11, 6), 6)
        exercise = Exercise("a" * 32, situation, rules, ("stand", "hit"))
        saved = PracticeSnapshot("b" * 32, rules, HandGenerator(rng=Random(1)).snapshot(), exercise)
        document = await self.store.update(
            42,
            lambda old: replace(old, practice=saved, state=NavigationState("practice")),
        )
        screen = self.service.render(document)
        self.assertRegex(
            screen.text, r"🃏 Your hand\n🔹 \[A(?:♠|♥️|♦️|♣)\] \[6(?:♠|♥️|♦️|♣)\] · Total: 7/17"
        )
        self.assertRegex(screen.text, r"🎩 Dealer\n\[6(?:♠|♥️|♦️|♣)\]\n")
        self.assertNotIn("blackjack remains possible", screen.text)
        self.assertEqual(
            [
                candidate.text
                for candidate in buttons(screen)
                if ":practice_answer:" in candidate.data
            ],
            ["🟩 Stand", "🟦 Hit"],
        )

    async def test_existing_version_one_settings_migrate_without_reset(self) -> None:
        source = user_to_json(UserDocument(42, revision=8))
        source["schema_version"] = 1
        source.pop("practice")
        source.pop("game")
        source.pop("game_messages")
        source.pop("bankroll")
        source["settings"]["rules"]["number_of_decks"] = 8
        self.store.directory.mkdir()
        path = self.store.directory / "42.json"
        original = json.dumps(source)
        path.write_text(original, encoding="utf-8")
        loaded = await self.store.get(42)
        self.assertEqual(loaded.settings.rules.number_of_decks, 8)
        self.assertEqual(loaded.revision, 8)
        self.assertIsNone(loaded.practice)
        self.assertEqual(path.read_text(encoding="utf-8"), original)
        await self.service.command(42, "practice")
        updated = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(updated["schema_version"], USER_SCHEMA_VERSION)
        self.assertEqual(updated["settings"]["rules"]["number_of_decks"], 8)

    async def test_corrupt_practice_is_rejected_without_overwriting_saved_data(
        self,
    ) -> None:
        screen = await self.start()
        await self.answer(screen)
        path = self.root / "users/42.json"
        valid = json.loads(path.read_text(encoding="utf-8"))
        corruptions = [
            lambda value: value["practice"]["stats"].update(correct=99),
            lambda value: value["practice"]["stats"].update(total_ev_loss=float("nan")),
            lambda value: value["practice"]["exercise"].update(player_hand=[True, 6]),
            lambda value: value["practice"]["feedback"].update(best_ev=99),
            lambda value: value["practice"]["generator"].update(random_state=[3, [], None]),
        ]
        for corrupt in corruptions:
            value = json.loads(json.dumps(valid))
            corrupt(value)
            contents = json.dumps(value)
            path.write_text(contents, encoding="utf-8")
            with self.assertRaises(StorageError):
                await self.store.get(42)
            self.assertEqual(path.read_text(encoding="utf-8"), contents)


class CachedEvaluationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.cache = EstimationCache(Path(self.temporary.name) / "estimates.sqlite3")
        self.evaluator = CachedEvaluator(self.cache, workers=1)
        self.addAsyncCleanup(self.evaluator.aclose)

    async def test_real_worker_and_reopened_cache_ignore_decks_and_card_order(
        self,
    ) -> None:
        situation = Situation((6, 5), 11)
        result = await self.evaluator.evaluate(situation, BOT_DEFAULT_RULES)
        self.assertEqual(result, optimal_action((6, 5), (11,), BOT_DEFAULT_RULES))
        self.assertIsNotNone(self.evaluator._pool)
        await self.evaluator.aclose()
        reopened = CachedEvaluator(self.cache)
        self.addAsyncCleanup(reopened.aclose)
        hit = await reopened.evaluate(
            Situation((5, 6), 11), replace(BOT_DEFAULT_RULES, number_of_decks=8)
        )
        self.assertEqual(hit, result)
        self.assertIsNone(reopened._pool, "A cache hit started a worker")
        with closing(sqlite3.connect(self.cache.path)) as connection:
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM estimation_cache").fetchone()[0],
                1,
            )
            payload = json.loads(
                connection.execute("SELECT result_json FROM estimation_cache").fetchone()[0]
            )
            self.assertEqual(set(payload), {"values"})

    async def test_malformed_numeric_cache_is_recomputed(self) -> None:
        situation = Situation((6, 6), 6)
        await self.cache.initialize()
        request = {"player_hand": [6, 6], "dealer_upcard": 6}
        await self.cache.put(
            "strategy",
            BOT_DEFAULT_RULES,
            request,
            {"values": [["stand", float(0)], ["hit", "invalid"]]},
        )
        result = await self.evaluator.evaluate(situation, BOT_DEFAULT_RULES)
        self.assertEqual(result, optimal_action((6, 6), (6,), BOT_DEFAULT_RULES))
        cached = await self.cache.get("strategy", BOT_DEFAULT_RULES, request)
        self.assertTrue(all(isinstance(value, (int, float)) for _, value in cached["values"]))

    async def test_concurrent_requests_share_work_and_one_cancel_does_not_cancel_other(
        self,
    ) -> None:
        entered, release = asyncio.Event(), asyncio.Event()
        solution = StrategyResult((("stand", 0.1), ("hit", 0.2)))

        async def calculate(*args):
            entered.set()
            await release.wait()
            return solution

        with patch.object(self.evaluator, "_calculate", side_effect=calculate) as work:
            first = asyncio.create_task(
                self.evaluator.evaluate(Situation((5, 6), 6), BOT_DEFAULT_RULES)
            )
            await asyncio.wait_for(entered.wait(), 3)
            second = asyncio.create_task(
                self.evaluator.evaluate(Situation((6, 5), 6), BOT_DEFAULT_RULES)
            )
            await asyncio.sleep(0.03)
            first.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await first
            release.set()
            self.assertEqual(await second, solution)
            self.assertEqual(work.call_count, 1)


HAS_AIOGRAM = find_spec("aiogram") is not None
if HAS_AIOGRAM:
    from aiogram import Bot
    from aiogram.methods import AnswerCallbackQuery
    from aiogram.types import CallbackQuery, Chat, Message, Update, User
    from test_telegram_foundation import RecordingSession


@unittest.skipUnless(HAS_AIOGRAM, "Install telegram extra for dispatcher tests")
class PracticeDispatcherTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        from blackjack_trainer.telegram.app import create_dispatcher

        pacing = patch("blackjack_trainer.telegram.delivery.delivery.interval", 0)
        pacing.start()
        self.addCleanup(pacing.stop)
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.store = JsonUserStore(self.root / "users")
        self.evaluator = RecordingEvaluator()
        self.service = FoundationService(self.store, evaluator=self.evaluator)
        self.service.practice = SeededSessions(self.evaluator)
        self.dispatcher = create_dispatcher(self.service)
        self.session = RecordingSession()
        self.bot = Bot("123456:ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789", session=self.session)
        self.addAsyncCleanup(self.bot.session.close)
        self.sequence = 0

    async def message(self, text, user_id=42):
        self.sequence += 1
        incoming = Message(
            message_id=self.sequence,
            date=datetime.now(UTC),
            chat=Chat(id=user_id, type="private"),
            from_user=User(id=user_id, is_bot=False, first_name="Player"),
            text=text,
        )
        await self.dispatcher.feed_update(
            self.bot, Update(update_id=self.sequence, message=incoming)
        )
        return self.session.messages[-1]

    async def click(self, message, label, user_id=42):
        self.sequence += 1
        selected = next(
            candidate
            for row in message.reply_markup.inline_keyboard
            for candidate in row
            if candidate.text == label
        )
        query = CallbackQuery(
            id=str(self.sequence),
            from_user=User(id=user_id, is_bot=False, first_name="Player"),
            chat_instance="test-chat",
            data=selected.callback_data,
            message=message,
        )
        before = len(self.session.calls)
        await self.dispatcher.feed_update(
            self.bot, Update(update_id=self.sequence, callback_query=query)
        )
        return self.session.calls[before:]

    async def test_question_answer_next_and_stale_buttons_through_dispatcher(
        self,
    ) -> None:
        setup = await self.message("/practice")
        calls = await self.click(setup, "Start balanced session")
        self.assertIsInstance(calls[0], AnswerCallbackQuery)
        question = self.session.messages[-1]
        self.assertNotIn("Action EV", question.text)
        await self.click(question, "🟩 Stand")
        feedback = self.session.messages[-1]
        self.assertIn("Your choice: 🟩 Stand", feedback.text)
        self.assertEqual((await self.store.get(42)).practice.stats.answered, 1)
        await self.click(feedback, "Next question")
        current = (await self.store.get(42)).practice
        await self.click(question, "🟦 Hit")
        self.assertEqual((await self.store.get(42)).practice, current)
        self.assertIn("screen has changed", self.session.messages[-1].text)

    async def test_text_answer_and_restart_resume_through_dispatcher(self) -> None:
        setup = await self.message("/practice")
        await self.click(setup, "Start random session")
        await self.message("hit")
        saved = (await self.store.get(42)).practice
        from blackjack_trainer.telegram.app import create_dispatcher

        self.service = FoundationService(
            JsonUserStore(self.root / "users"), evaluator=self.evaluator
        )
        self.dispatcher = create_dispatcher(self.service)
        resumed = await self.message("/practice")
        self.assertEqual((await self.store.get(42)).practice, saved)
        self.assertIn("Your choice: 🟦 Hit", resumed.text)

    async def test_calculating_user_does_not_block_another_user_and_is_acknowledged(
        self,
    ) -> None:
        setup = await self.message("/practice")
        self.evaluator.entered, self.evaluator.release = (
            asyncio.Event(),
            asyncio.Event(),
        )
        pending = asyncio.create_task(self.click(setup, "Start balanced session"))
        await asyncio.wait_for(self.evaluator.entered.wait(), 3)
        self.assertIsInstance(self.session.calls[-1], AnswerCallbackQuery)
        help_screen = await asyncio.wait_for(self.message("/help", user_id=43), 3)
        self.assertEqual(help_screen.chat.id, 43)
        self.assertIn("Help", help_screen.text)
        self.evaluator.release.set()
        await pending
        self.assertIsNotNone((await self.store.get(42)).practice)
        self.assertIsNone((await self.store.get(43)).practice)


if __name__ == "__main__":
    unittest.main()
