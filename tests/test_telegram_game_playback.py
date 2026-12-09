"""Offline dealer playback, durability before transport, and Telegram ownership."""

import asyncio
import unittest
from datetime import UTC, datetime
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

from test_game_state import ordered_engine
from test_telegram_practice import RecordingEvaluator

from blackjack_trainer.game.models import Phase
from blackjack_trainer.storage.json_store import JsonUserStore
from blackjack_trainer.telegram.screens import Button, Screen
from blackjack_trainer.telegram.service import FoundationService

HAS_TELEGRAM = find_spec("aiogram") is not None
if HAS_TELEGRAM:
    from aiogram import Bot
    from aiogram.exceptions import TelegramNetworkError, TelegramRetryAfter
    from aiogram.methods import (
        AnswerCallbackQuery,
        EditMessageText,
        SendMessage,
        SendPhoto,
    )
    from aiogram.types import CallbackQuery, Chat, Message, Update, User
    from test_telegram_foundation import RecordingSession

    class GameRecordingSession(RecordingSession):
        def __init__(self):
            super().__init__()
            self.fail_next_message = False
            self.rate_limits = 0

        async def make_request(self, bot, method, timeout=None):
            if isinstance(method, SendMessage) and self.rate_limits:
                self.rate_limits -= 1
                self.calls.append(method)
                raise TelegramRetryAfter(method=method, message="offline rate limit", retry_after=3)
            if isinstance(method, SendMessage) and self.fail_next_message:
                self.fail_next_message -= 1
                self.calls.append(method)
                raise TelegramNetworkError(method=method, message="offline test failure")
            return await super().make_request(bot, method, timeout)


def controls(method):
    return bool(method.reply_markup and method.reply_markup.inline_keyboard)


@unittest.skipUnless(HAS_TELEGRAM, "Install bot dependencies for offline dispatcher tests")
class TelegramGamePlaybackTests(unittest.IsolatedAsyncioTestCase):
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
        self.dispatcher = create_dispatcher(self.service)
        self.session = GameRecordingSession()
        self.bot = Bot("123456:ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789", session=self.session)
        self.addAsyncCleanup(self.bot.session.close)
        self.sleep_patch = patch(
            "blackjack_trainer.telegram.app.asyncio.sleep", new_callable=AsyncMock
        )
        self.sleep = self.sleep_patch.start()
        self.addCleanup(self.sleep_patch.stop)
        self.sequence = 0

    async def message(self, text, *, user_id=42, group=False):
        self.sequence += 1
        incoming = Message(
            message_id=self.sequence,
            date=datetime.now(UTC),
            chat=Chat(id=-100 if group else user_id, type="group" if group else "private"),
            from_user=User(id=user_id, is_bot=False, first_name="Player"),
            text=text,
        )
        await self.dispatcher.feed_update(
            self.bot, Update(update_id=self.sequence, message=incoming)
        )
        return self.session.messages[-1]

    async def click(self, source, action, argument="", *, user_id=42):
        from blackjack_trainer.telegram.callbacks import BotCallback

        self.sequence += 1
        selected = next(
            button
            for row in source.reply_markup.inline_keyboard
            for button in row
            if (
                BotCallback.decode(button.callback_data).action,
                BotCallback.decode(button.callback_data).argument,
            )
            == (action, argument)
        )
        query = CallbackQuery(
            id=str(self.sequence),
            from_user=User(id=user_id, is_bot=False, first_name="Player"),
            chat_instance="test-chat",
            data=selected.callback_data,
            message=source,
        )
        before = len(self.session.calls)
        await self.dispatcher.feed_update(
            self.bot, Update(update_id=self.sequence, callback_query=query)
        )
        return self.session.calls[before:]

    async def start(self, cards=(10, 6, 9, 10, 5), *, cut_index=None):
        setup = await self.message("/game")
        with patch(
            "blackjack_trainer.telegram.game_service.new_game",
            side_effect=lambda rules: ordered_engine(cards, rules=rules, cut_index=cut_index),
        ):
            await self.click(setup, "game_start")
        ready = self.session.messages[-1]
        await self.click(ready, "game_round")
        return self.session.messages[-1]

    async def test_round_header_shoe_count_excludes_cut_reserve_and_hidden_hole_is_never_sent(
        self,
    ):
        question = await self.start((10, 6, 9, 10, 5, 2, 3), cut_index=5)
        self.assertIn("Round 1", question.text)
        texts = [
            method.text
            for method in self.session.calls
            if isinstance(method, (SendMessage, EditMessageText))
        ]
        shoe_lines = [line for text in texts for line in text.splitlines() if "Shoe:" in line]
        self.assertEqual(len(shoe_lines), 1)
        self.assertIn("Shoe: 5", shoe_lines[0])
        self.assertNotIn("Shoe: 7", shoe_lines[0])
        lines = question.text.splitlines()
        dealer_lines = [
            lines[index + 1] for index, line in enumerate(lines[:-1]) if line == "🎩 Dealer"
        ]
        self.assertEqual(len(dealer_lines), 1)
        self.assertNotIn("(", dealer_lines[0])
        self.assertRegex(dealer_lines[0], r"\[6[♠♥♦♣]\] \[\?\]")
        self.assertNotRegex(dealer_lines[0], r"\[(?:10|J|Q|K)")
        for text in texts:
            self.assertNotIn("random_state", text)
            self.assertNotIn("cut_index", text)
            self.assertNotIn('"shoe"', text)
        snapshot = (await self.store.get(42)).game
        self.assertEqual(snapshot.restore().dealer, [6, 10])
        self.assertEqual(snapshot.view().dealer_cards, (6,))

    async def test_dealer_reveals_then_draws_then_results_then_final_bankroll_with_one_second_pauses(
        self,
    ):
        question = await self.start((10, 2, 9, 3, 4, 10, 2))
        self.sleep.reset_mock()
        calls = await self.click(question, "game_action", "stand")
        self.assertIsInstance(calls[0], AnswerCallbackQuery)
        messages = [method for method in calls if isinstance(method, SendMessage)]
        self.assertTrue(messages)
        texts = [method.text for method in messages]
        reveal = next(index for index, text in enumerate(texts) if "reveal" in text.lower())
        draws = [
            index
            for index, text in enumerate(texts)
            if "draw" in text.lower() or "takes" in text.lower()
        ]
        self.assertTrue(draws)
        self.assertLess(reveal, draws[0])
        self.assertIn("19", texts[draws[-1]])
        self.assertTrue(controls(messages[-1]))
        self.assertTrue(all(not controls(method) for method in messages[:-1]))
        self.assertTrue(
            all(not controls(method) for method in calls if isinstance(method, SendPhoto))
        )
        for text in texts[:-1]:
            self.assertNotIn("Available bankroll:", text)
            self.assertNotIn("Shoe:", text)
            self.assertNotIn("🎩 Dealer\n", text)
        self.assertIn("Bankroll:", texts[-1])
        self.assertGreaterEqual(self.sleep.await_count, 4)
        self.assertTrue(
            all(call.args == (1.0,) or call.args == (1,) for call in self.sleep.await_args_list)
        )
        self.assertNotIn("random_state", "\n".join(texts))
        self.assertFalse(any(isinstance(method, SendPhoto) for method in calls))

    async def test_state_is_saved_before_playback_and_other_users_remain_responsive(
        self,
    ):
        question = await self.start((10, 6, 9, 10, 2))
        entered, release = asyncio.Event(), asyncio.Event()
        snapshot_seen = []

        async def pause(delay):
            if not entered.is_set():
                snapshot_seen.append((await self.store.get(42)).game)
                entered.set()
                await release.wait()

        self.sleep.side_effect = pause
        before_calls = len(self.session.calls)
        pending = asyncio.create_task(self.click(question, "game_action", "stand"))
        try:
            await asyncio.wait_for(entered.wait(), 3)
            self.assertIs(snapshot_seen[0].view().phase, Phase.COMPLETE)
            self.assertEqual(str(snapshot_seen[0].view().bankroll), "210.00")
            self.assertIsInstance(self.session.calls[before_calls], AnswerCallbackQuery)
            self.assertFalse(
                any(
                    isinstance(method, (SendMessage, SendPhoto))
                    for method in self.session.calls[before_calls:]
                )
            )
            help_screen = await asyncio.wait_for(self.message("/help", user_id=43), 3)
            self.assertEqual(help_screen.chat.id, 43)
            self.assertIn("Help", help_screen.text)
            self.assertEqual((await self.store.get(43)).game, None)
        finally:
            release.set()
            await pending
        self.assertIs((await self.store.get(42)).game.view().phase, Phase.COMPLETE)
        self.assertEqual(str((await self.store.get(42)).game.view().bankroll), "210.00")

    async def test_intermediate_playback_does_not_expose_future_settled_bankroll(self):
        question = await self.start((10, 6, 9, 10, 2))
        calls = await self.click(question, "game_action", "stand")
        messages = [method for method in calls if isinstance(method, SendMessage)]
        self.assertIn("$210.00", messages[-1].text)
        self.assertTrue(all("$210.00" not in method.text for method in messages[:-1]))
        self.assertEqual((await self.store.get(42)).game.view().round_profit, 10)

    async def test_failed_playback_can_resume_without_replay_draw_or_duplicate_payout(
        self,
    ):
        question = await self.start((10, 6, 9, 10, 2))
        # Fail both a playback step and its best-effort final summary.
        self.session.fail_next_message = 2
        with (
            self.assertLogs("blackjack_trainer.telegram.app", level="WARNING"),
            self.assertRaises(TelegramNetworkError),
        ):
            await self.click(question, "game_action", "stand")
        saved = (await self.store.get(42)).game
        self.assertIs(saved.view().phase, Phase.COMPLETE)
        from blackjack_trainer.telegram.app import create_dispatcher

        self.service = FoundationService(
            JsonUserStore(self.root / "users"), evaluator=self.evaluator
        )
        self.dispatcher = create_dispatcher(self.service)
        self.sleep.reset_mock()
        resumed = await self.message("/game")
        self.assertEqual((await self.store.get(42)).game, saved)
        self.sleep.assert_not_awaited()
        self.assertIn("$210.00", resumed.text)
        self.assertEqual(
            sum(entry.kind == "settlement" for entry in saved.restore().transactions), 1
        )
        self.assertTrue(resumed.reply_markup.inline_keyboard)

    async def test_group_and_other_user_callbacks_never_create_or_change_games(self):
        await self.message("/game", group=True)
        self.assertFalse((self.root / "users/42.json").exists())
        question = await self.start()
        before = await self.store.get(42)
        calls = await self.click(question, "game_action", "stand", user_id=43)
        self.assertTrue(calls[0].show_alert)
        self.assertEqual(await self.store.get(42), before)
        self.assertFalse((self.root / "users/43.json").exists())

    async def test_duplicate_action_is_acknowledged_and_never_plays_dealer_twice(self):
        question = await self.start((10, 6, 9, 10, 2))
        await self.click(question, "game_action", "stand")
        before = (await self.store.get(42)).game
        self.sleep.reset_mock()
        calls = await self.click(question, "game_action", "stand")
        self.assertIsInstance(calls[0], AnswerCallbackQuery)
        self.sleep.assert_not_awaited()
        self.assertEqual((await self.store.get(42)).game, before)
        self.assertIn("screen has changed", self.session.messages[-1].text)

    async def test_long_text_delivery_chunks_at_telegram_utf16_limit_and_controls_only_last(
        self,
    ):
        from blackjack_trainer.telegram.app import _send_screen

        text = ("Long game results 🟪\n" * 600).rstrip()
        screen = Screen(text, ((Button("Next round", "b:1:game_round:"),),))
        await _send_screen(self.bot, 42, screen)
        messages = [method for method in self.session.calls if isinstance(method, SendMessage)]
        self.assertGreater(len(messages), 1)
        self.assertTrue(
            all(len(method.text.encode("utf-16-le")) // 2 <= 4096 for method in messages)
        )
        self.assertEqual("".join(method.text for method in messages), text)
        self.assertTrue(all(not controls(method) for method in messages[:-1]))
        self.assertTrue(controls(messages[-1]))

    async def test_rate_limit_retries_delivery_without_drawing_or_paying_again(self):
        question = await self.start((10, 6, 9, 10, 2))
        self.session.rate_limits = 1
        self.sleep.reset_mock()
        await self.click(question, "game_action", "stand")
        saved = (await self.store.get(42)).game
        self.assertIs(saved.view().phase, Phase.COMPLETE)
        self.assertEqual(str(saved.view().bankroll), "210.00")
        self.assertEqual(
            sum(entry.kind == "settlement" for entry in saved.restore().transactions), 1
        )
        self.assertIn(3.0, [call.args[0] for call in self.sleep.await_args_list])
        self.assertTrue(self.session.messages[-1].reply_markup.inline_keyboard)
        await self.message("/game")
        self.assertEqual((await self.store.get(42)).game, saved)
