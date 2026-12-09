"""Text-only Telegram screens retain navigation, grading and restart safety."""

import json
import os
import subprocess
import sys
import unittest
from datetime import UTC, datetime
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from blackjack_trainer.storage.json_store import JsonUserStore
from blackjack_trainer.telegram.screens import Button, Screen
from blackjack_trainer.telegram.service import FoundationService

HAS_TELEGRAM = find_spec("aiogram") is not None
if HAS_TELEGRAM:
    from aiogram import Bot
    from aiogram.methods import (
        AnswerCallbackQuery,
        EditMessageReplyMarkup,
        EditMessageText,
        SendMessage,
        SendPhoto,
    )
    from aiogram.types import CallbackQuery, Chat, Message, PhotoSize, Update, User
    from test_telegram_foundation import RecordingSession
    from test_telegram_practice import RecordingEvaluator, SeededSessions


@unittest.skipUnless(HAS_TELEGRAM, "Install bot dependencies for offline transport tests")
class TelegramTextTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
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

    async def message(self, text):
        self.sequence += 1
        incoming = Message(
            message_id=self.sequence,
            date=datetime.now(UTC),
            chat=Chat(id=42, type="private"),
            from_user=User(id=42, is_bot=False, first_name="Player"),
            text=text,
        )
        await self.dispatcher.feed_update(
            self.bot, Update(update_id=self.sequence, message=incoming)
        )
        return self.session.messages[-1]

    async def click(self, source, label):
        self.sequence += 1
        selected = next(
            button
            for row in source.reply_markup.inline_keyboard
            for button in row
            if button.text == label
        )
        query = CallbackQuery(
            id=str(self.sequence),
            from_user=User(id=42, is_bot=False, first_name="Player"),
            chat_instance="test-chat",
            data=selected.callback_data,
            message=source,
        )
        before = len(self.session.calls)
        await self.dispatcher.feed_update(
            self.bot, Update(update_id=self.sequence, callback_query=query)
        )
        return self.session.calls[before:]

    async def start_question(self):
        setup = await self.message("/practice")
        calls = await self.click(setup, "Start balanced session")
        return self.session.messages[-1], calls

    async def asyncTearDown(self):
        self.assertFalse(any(isinstance(call, SendPhoto) for call in self.session.calls))

    async def test_start_answer_and_next_edit_current_text_without_photos(self):
        question, calls = await self.start_question()
        self.assertEqual([type(call) for call in calls], [AnswerCallbackQuery, EditMessageText])
        self.assertIn("🎩 Dealer", question.text)
        self.assertIn("🃏 Your hand", question.text)
        self.assertIn("Rules:", question.text)
        self.assertNotIn("Action EV", question.text)
        self.assertFalse(hasattr(self.service.render(await self.store.get(42)), "cards"))
        calls = await self.click(question, "🟩 Stand")
        self.assertEqual([type(call) for call in calls], [AnswerCallbackQuery, EditMessageText])
        feedback = self.session.messages[-1]
        self.assertIn("Your choice: 🟩 Stand", feedback.text)
        self.assertIn("Action EV", feedback.text)
        self.assertNotIn("Rules:", feedback.text)
        self.assertNotIn("Session:", feedback.text)
        calls = await self.click(feedback, "Next question")
        self.assertEqual([type(call) for call in calls], [AnswerCallbackQuery, EditMessageText])
        next_question = self.session.messages[-1]
        self.assertEqual(next_question.message_id, question.message_id)
        self.assertIn("Question 2", next_question.text)
        self.assertNotIn("Rules:", next_question.text)
        saved = json.loads((self.root / "users/42.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["practice"]["stats"]["answered"], 1)
        self.assertIsNone(saved["practice"]["feedback"])
        self.assertNotIn("card_table", saved)

    async def test_callback_resume_edits_current_text_and_keeps_cards_and_rules_hidden(self):
        question, _ = await self.start_question()
        original = (await self.store.get(42)).practice
        await self.click(question, "New session")
        setup = self.session.messages[-1]
        calls = await self.click(setup, "Resume practice")
        self.assertEqual([type(call) for call in calls], [AnswerCallbackQuery, EditMessageText])
        resumed = self.session.messages[-1]
        self.assertEqual(resumed.message_id, setup.message_id)
        self.assertNotIn("Rules:", resumed.text)
        self.assertEqual((await self.store.get(42)).practice, original)
        self.assertIn("Choose the optimal continuation:", resumed.text)

    async def test_stale_question_sends_fresh_text_without_regrading(self):
        old, _ = await self.start_question()
        await self.click(old, "🟩 Stand")
        await self.click(self.session.messages[-1], "Next question")
        before = await self.store.get(42)
        calls = await self.click(old, "🟦 Hit")
        self.assertEqual(await self.store.get(42), before)
        self.assertTrue(any(isinstance(call, SendMessage) for call in calls))
        self.assertFalse(any(isinstance(call, EditMessageText) for call in calls))
        self.assertIn("screen has changed", self.session.messages[-1].text)
        self.assertIn("Question 2", self.session.messages[-1].text)
        self.assertNotIn("Rules:", self.session.messages[-1].text)

    async def test_deleted_message_recovers_with_fresh_text_and_no_double_grading(self):
        question, _ = await self.start_question()
        self.session.fail_next_edit = "Bad Request: message to edit not found"
        calls = await self.click(question, "🟩 Stand")
        self.assertTrue(any(isinstance(call, EditMessageText) for call in calls))
        self.assertTrue(any(isinstance(call, SendMessage) for call in calls))
        self.assertIn("Action EV", self.session.messages[-1].text)
        self.assertEqual((await self.store.get(42)).practice.stats.answered, 1)

    async def test_legacy_photo_callback_is_replaced_with_text_and_old_keyboard_retired(self):
        question, _ = await self.start_question()
        legacy = question.model_copy(
            update={
                "text": None,
                "caption": "Legacy card image",
                "photo": [
                    PhotoSize(file_id="old", file_unique_id="old-unique", width=100, height=100)
                ],
            }
        )
        calls = await self.click(legacy, "🟩 Stand")
        self.assertTrue(any(isinstance(call, SendMessage) for call in calls))
        self.assertTrue(any(isinstance(call, EditMessageReplyMarkup) for call in calls))
        self.assertFalse(any(isinstance(call, EditMessageText) for call in calls))
        self.assertEqual((await self.store.get(42)).practice.stats.answered, 1)

    async def test_text_over_photo_caption_limit_is_delivered_completely(self):
        from blackjack_trainer.telegram.app import _send_screen

        text = "Rules and feedback\n" + "Long custom rule. " * 100
        self.assertGreater(len(text), 1024)
        screen = Screen(text, ((Button("🟩 Stand", "b:1:practice_answer:stand"),),))
        await _send_screen(self.bot, 42, screen)
        self.assertEqual([type(call) for call in self.session.calls], [SendMessage])
        self.assertEqual(self.session.messages[-1].text, text)
        self.assertTrue(self.session.messages[-1].reply_markup.inline_keyboard)


@unittest.skipUnless(HAS_TELEGRAM, "Install bot dependencies for import smoke test")
class NoImageDependenciesTests(unittest.TestCase):
    def test_practice_and_game_work_when_pillow_and_renderer_imports_are_blocked(self):
        script = """
import asyncio
import importlib.abc
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch
class BlockImages(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "PIL" or fullname.startswith("PIL.") or fullname == "blackjack_trainer.presentation.card_png":
            raise ModuleNotFoundError("Image dependency deliberately blocked")
sys.meta_path.insert(0, BlockImages())
sys.path.insert(0, "tests")
from aiogram import Bot
from blackjack_trainer.storage.json_store import JsonUserStore
from blackjack_trainer.telegram.app import _send_screen, create_dispatcher
from blackjack_trainer.telegram.callbacks import BotCallback
from blackjack_trainer.telegram.service import FoundationService
from test_telegram_foundation import RecordingSession
from test_telegram_practice import RecordingEvaluator, SeededSessions
async def exercise():
    with TemporaryDirectory() as temporary:
        service = FoundationService(JsonUserStore(Path(temporary)), evaluator=RecordingEvaluator())
        service.practice = SeededSessions(service.practice.evaluator)
        session = RecordingSession()
        async with Bot("123456:ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789", session=session) as bot:
            with patch("blackjack_trainer.telegram.delivery.delivery.interval", 0), patch("blackjack_trainer.telegram.app.asyncio.sleep", new_callable=AsyncMock):
                setup = await service.command(42, "practice")
                start = next(b for row in setup.rows for b in row if ":practice_start:" in b.data)
                question = await service.callback(42, start.data)
                await _send_screen(bot, 42, question)
                await service.command(42, "game")
                document = await service.store.get(42)
                await service.callback(42, BotCallback(document.revision, "game_start").encode())
                document = await service.store.get(42)
                game = await service.callback(42, BotCallback(document.revision, "game_round").encode())
                await _send_screen(bot, 42, game)
                assert all(type(call).__name__ != "SendPhoto" for call in session.calls)
                dispatcher = create_dispatcher(service)
                await dispatcher.storage.close()
        await service.aclose()
asyncio.run(exercise())
assert "PIL" not in sys.modules
assert "blackjack_trainer.presentation.card_png" not in sys.modules
print("text-only bot ready")
"""
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("BLACKJACK_", "TELEGRAM_"))
        }
        env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
        result = subprocess.run(
            [sys.executable, "-B", "-c", script],
            capture_output=True,
            text=True,
            env=env,
            cwd=Path(__file__).resolve().parents[1],
            timeout=40,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("text-only bot ready", result.stdout)
