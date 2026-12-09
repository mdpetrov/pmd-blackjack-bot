"""One anchored game table and one numeric results message per completed round."""

import unittest
from dataclasses import replace
from datetime import UTC, datetime
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

from test_game_state import ordered_engine
from test_telegram_practice import RecordingEvaluator

from blackjack_trainer.game.models import Phase
from blackjack_trainer.game.state import GameSnapshot
from blackjack_trainer.rules import DealerProcedure
from blackjack_trainer.storage.json_store import JsonUserStore, StaleUserRevision, StorageError
from blackjack_trainer.storage.models import BOT_DEFAULT_RULES, NavigationState
from blackjack_trainer.telegram.callbacks import BotCallback
from blackjack_trainer.telegram.service import FoundationService

HAS_TELEGRAM = find_spec("aiogram") is not None
if HAS_TELEGRAM:
    from aiogram import Bot
    from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError, TelegramRetryAfter
    from aiogram.methods import (
        EditMessageReplyMarkup,
        EditMessageText,
        SendMessage,
        SendPhoto,
    )
    from aiogram.types import CallbackQuery, Chat, Message, Update, User
    from test_telegram_foundation import RecordingSession

    class GameRecordingSession(RecordingSession):
        def __init__(self):
            super().__init__()
            self.uneditable_ids = set()
            self.rate_limits = 0
            self.fail_writes = 0

        async def make_request(self, bot, method, timeout=None):
            if isinstance(method, (SendMessage, EditMessageText)):
                if self.rate_limits:
                    self.rate_limits -= 1
                    self.calls.append(method)
                    raise TelegramRetryAfter(
                        method=method, message="offline rate limit", retry_after=3
                    )
                if self.fail_writes:
                    self.fail_writes -= 1
                    self.calls.append(method)
                    raise TelegramNetworkError(method=method, message="offline failure")
            if isinstance(method, EditMessageText) and method.message_id in self.uneditable_ids:
                self.calls.append(method)
                raise TelegramBadRequest(
                    method=method, message="Bad Request: message can't be edited"
                )
            return await super().make_request(bot, method, timeout)


def controls(method):
    return bool(method.reply_markup and method.reply_markup.inline_keyboard)


class GameUiCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from blackjack_trainer.telegram.app import create_dispatcher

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
        pacing = patch("blackjack_trainer.telegram.delivery.delivery.interval", 0)
        pacing.start()
        self.addCleanup(pacing.stop)
        sleeper = patch("blackjack_trainer.telegram.app.asyncio.sleep", new_callable=AsyncMock)
        self.sleep = sleeper.start()
        self.addCleanup(sleeper.stop)
        self.sequence = 0

    async def asyncTearDown(self):
        self.assertFalse(any(isinstance(call, SendPhoto) for call in self.session.calls))
        self.assertEqual(self.evaluator.calls, [])
        await self.service.aclose()

    def latest(self, message_id, user_id=42):
        return next(
            message
            for message in reversed(self.session.messages)
            if message.message_id == message_id and message.chat.id == user_id
        )

    async def anchor(self, pane="table", user_id=42):
        messages = (await self.store.get(user_id)).game_messages
        message_id = getattr(messages, f"{pane}_message_id")
        self.assertIsNotNone(message_id)
        return self.latest(message_id, user_id)

    async def message(self, text, *, user_id=42, group=False):
        self.sequence += 1
        incoming = Message(
            message_id=self.sequence,
            date=datetime.now(UTC),
            chat=Chat(id=-100 if group else user_id, type="group" if group else "private"),
            from_user=User(id=user_id, is_bot=False, first_name="Player"),
            text=text,
        )
        before = len(self.session.calls)
        await self.dispatcher.feed_update(
            self.bot, Update(update_id=self.sequence, message=incoming)
        )
        return self.session.calls[before:]

    async def click_data(self, source, data, *, user_id=42):
        self.sequence += 1
        query = CallbackQuery(
            id=str(self.sequence),
            from_user=User(id=user_id, is_bot=False, first_name="Player"),
            chat_instance="test-chat",
            data=data,
            message=source,
        )
        before = len(self.session.calls)
        await self.dispatcher.feed_update(
            self.bot, Update(update_id=self.sequence, callback_query=query)
        )
        return self.session.calls[before:]

    async def click(self, source, action, argument="", *, user_id=42):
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
        return await self.click_data(source, selected.callback_data, user_id=user_id)

    async def start(
        self,
        cards=(10, 6, 9, 10, 2, 10, 10, 8, 7),
        *,
        rules=None,
        base_hands=1,
        cut_index=None,
        user_id=42,
    ):
        if rules is not None:
            await self.store.update(
                user_id, lambda old: replace(old, settings=replace(old.settings, rules=rules))
            )
        await self.message("/game", user_id=user_id)
        setup = await self.anchor("setup", user_id)
        with patch(
            "blackjack_trainer.telegram.game_service.new_game",
            side_effect=lambda selected, initial_bankroll=None: ordered_engine(
                cards, rules=selected, cut_index=cut_index, initial_bankroll=initial_bankroll
            ),
        ):
            await self.click(setup, "game_start", user_id=user_id)
        ready = await self.anchor("table", user_id)
        self.assertEqual(ready.message_id, setup.message_id)
        if base_hands != 1:
            await self.click(ready, "game_hands", str(base_hands), user_id=user_id)
            ready = await self.anchor("table", user_id)
        await self.click(ready, "game_round", user_id=user_id)
        return await self.anchor("table", user_id)


@unittest.skipUnless(HAS_TELEGRAM, "Install bot dependencies for offline game UI tests")
class GameMessageFlowTests(GameUiCase):
    async def test_soft_scores_stay_dual_on_table_but_results_use_only_final_numeric_totals(self):
        table = await self.start((11, 10, 7, 8))
        self.assertIn("Total: 8/18", table.text)
        await self.click(table, "game_action", "stand")
        table, result = await self.anchor(), await self.anchor("results")
        self.assertIn("Total: 8/18", table.text)
        self.assertIn("Dealer total: 18", result.text)
        self.assertIn("Hand 1: 18", result.text)
        self.assertNotRegex(result.text, r"\d+/\d+|[♠♥♦♣]|\b(?:A|J|Q|K)\b")

    async def test_no_hole_player_blackjack_reports_dealer_not_played_without_upcard_total(self):
        rules = replace(BOT_DEFAULT_RULES, dealer_procedure=DealerProcedure.NO_HOLE_CARD)
        table = await self.start((11, 6, 10, 10), rules=rules)
        saved = (await self.store.get(42)).game.view()
        self.assertIs(saved.phase, Phase.COMPLETE)
        self.assertEqual(saved.dealer_cards, (6,))
        self.assertRegex(table.text, r"🎩 Dealer\n\[6(?:♠|♥️|♦️|♣)\]")
        result = await self.anchor("results")
        self.assertIn("Dealer did not play.", result.text)
        self.assertNotIn("Dealer total:", result.text)
        self.assertIn("Hand 1: 21", result.text)
        self.assertIn("$215.00", result.text)
        self.assertNotRegex(result.text, r"[♠♥♦♣]|\[[^\]]+\]")

    async def test_three_base_hands_stay_on_same_table_through_all_decisions(self):
        table = await self.start((2, 3, 4, 10, 5, 6, 7, 8, 2), base_hands=3)
        table_id = table.message_id
        for index in range(3):
            calls = await self.click(await self.anchor(), "game_action", "stand")
            self.assertEqual((await self.anchor()).message_id, table_id)
            self.assertEqual(
                len([call for call in calls if isinstance(call, SendMessage)]), int(index == 2)
            )
        final = await self.anchor()
        for hand in (1, 2, 3):
            self.assertIn(f"Hand {hand}", final.text)
        self.assertNotIn("[?]", final.text)
        self.assertEqual(
            len([call for call in self.session.calls if isinstance(call, SendMessage)]), 2
        )

    async def seed_many_hands(self, *, complete):
        rules = replace(BOT_DEFAULT_RULES, number_of_decks=8, max_split_hands=5)
        engine = ordered_engine(
            (8,) * 3 + (10,) + (8,) * 3 + (7,) + (8,) * 24, rules=rules, base_hands=3
        )
        engine.start_round()
        while engine.phase is Phase.PLAYER:
            if not complete and len(engine.hands) == 15:
                break
            engine.act("split" if "split" in engine.legal_actions() else "stand")
        await self.store.update(
            42,
            lambda old: replace(
                old,
                game=GameSnapshot.capture(engine),
                bankroll=engine.bankroll,
                state=NavigationState("game"),
            ),
        )
        await self.message("/game")
        return engine

    async def test_large_round_pages_edit_only_existing_pane_without_business_or_revision_changes(
        self,
    ):
        await self.seed_many_hands(complete=True)
        table, result = await self.anchor(), await self.anchor("results")
        before = await self.store.get(42)
        calls = await self.click(table, "game_table_page", "1")
        self.assertFalse(any(isinstance(call, SendMessage) for call in calls))
        self.assertEqual(await self.store.get(42), before)
        self.assertIn("Hand 15", (await self.anchor()).text)
        self.assertEqual(self.latest(result.message_id).text, result.text)
        calls = await self.click(result, "game_results_page", "1")
        self.assertFalse(any(isinstance(call, SendMessage) for call in calls))
        self.assertEqual(await self.store.get(42), before)
        self.assertIn("Hand 15", (await self.anchor("results")).text)
        self.assertNotRegex((await self.anchor("results")).text, r"[♠♥♦♣]|\[[^\]]+\]")
        for pane in (await self.anchor(), await self.anchor("results")):
            self.assertLessEqual(len(pane.text.encode("utf-16-le")) // 2, 4096)
        self.assertEqual(
            len([call for call in self.session.calls if isinstance(call, SendMessage)]), 2
        )

    async def test_non_active_table_page_hides_actions_and_return_to_active_hand_restores_them(
        self,
    ):
        engine = await self.seed_many_hands(complete=False)
        self.assertEqual(engine.active_hand, 10)
        table = await self.anchor()
        before = await self.store.get(42)
        await self.click(table, "game_table_page", "1")
        other_page = await self.anchor()
        actions = [
            BotCallback.decode(button.callback_data).action
            for row in other_page.reply_markup.inline_keyboard
            for button in row
        ]
        self.assertNotIn("game_action", actions)
        self.assertEqual(await self.store.get(42), before)
        await self.click(other_page, "game_table_page", "0")
        active = await self.anchor()
        self.assertIn("▶️ Hand 11", active.text)
        actions = [
            BotCallback.decode(button.callback_data).action
            for row in active.reply_markup.inline_keyboard
            for button in row
        ]
        self.assertIn("game_action", actions)
        await self.click(active, "game_action", "stand")
        self.assertIn("▶️ Hand 12", (await self.anchor()).text)
        self.assertEqual(
            len([call for call in self.session.calls if isinstance(call, SendMessage)]), 1
        )

    async def test_setup_deal_play_and_complete_use_one_table_and_one_numeric_results_message(self):
        table = await self.start()
        table_id = table.message_id
        self.assertEqual(
            len([call for call in self.session.calls if isinstance(call, SendMessage)]), 1
        )
        self.assertIn("🎩 Dealer", table.text)
        self.assertIn("🃏 Hands", table.text)
        self.assertIn("Wager: $10.00", table.text)
        self.assertIn("Bankroll: $190.00", table.text)
        self.assertIn("Player turn", table.text)
        await self.click(table, "game_action", "stand")
        final_table, result = await self.anchor(), await self.anchor("results")
        saved = await self.store.get(42)
        self.assertEqual(final_table.message_id, table_id)
        self.assertNotEqual(result.message_id, table_id)
        self.assertEqual(
            len([call for call in self.session.calls if isinstance(call, SendMessage)]), 2
        )
        self.assertIs(saved.game.view().phase, Phase.COMPLETE)
        self.assertIn("19", final_table.text)
        self.assertIn("18", final_table.text)
        self.assertRegex(final_table.text, r"\[(?:10|J|Q|K|[2-9A])(?:♠|♥️|♦️|♣)\]")
        for forbidden in (
            "Available bankroll:",
            "Round net:",
            "Returned:",
            "🏁 Results",
            "Base hands:",
        ):
            self.assertNotIn(forbidden, final_table.text)
        self.assertIn("Bankroll: $210.00", final_table.text)
        self.assertIn("Result", final_table.text.splitlines())
        self.assertNotRegex(result.text, r"[♠♥♦♣]|\[[^\]]+\]")
        self.assertIn("19", result.text)
        self.assertIn("18", result.text)
        self.assertIn("Wager: $10.00", result.text)
        self.assertIn("$210.00", result.text)
        self.assertTrue(result.reply_markup.inline_keyboard)
        table_actions = [
            BotCallback.decode(button.callback_data).action
            for row in (
                final_table.reply_markup.inline_keyboard if final_table.reply_markup else []
            )
            for button in row
        ]
        self.assertNotIn("game_round", table_actions)
        self.assertNotIn("settings", table_actions)

    async def test_next_round_from_results_preserves_both_old_panes_and_creates_only_one_new_table(
        self,
    ):
        first = await self.start()
        await self.click(first, "game_action", "stand")
        old_table, old_result = await self.anchor(), await self.anchor("results")
        calls = await self.click(old_result, "game_round")
        new_table = await self.anchor()
        self.assertNotIn(new_table.message_id, (old_table.message_id, old_result.message_id))
        self.assertEqual(self.latest(old_table.message_id).text, old_table.text)
        self.assertEqual(self.latest(old_result.message_id).text, old_result.text)
        self.assertEqual(len([call for call in calls if isinstance(call, SendMessage)]), 1)
        self.assertFalse(
            any(
                isinstance(call, EditMessageText)
                and call.message_id in (old_table.message_id, old_result.message_id)
                for call in calls
            )
        )
        self.assertIsNone((await self.store.get(42)).game_messages.results_message_id)
        self.assertIn("Round 2", new_table.text)

    async def test_typed_actions_edit_table_and_restart_command_reopens_saved_game(
        self,
    ):
        table = await self.start((5, 6, 6, 10, 2, 2))
        table_id = table.message_id
        calls = await self.message("hit")
        self.assertTrue(
            any(isinstance(call, EditMessageText) and call.message_id == table_id for call in calls)
        )
        self.assertFalse(any(isinstance(call, SendMessage) for call in calls))
        self.assertEqual((await self.store.get(42)).game.view().hands[0].cards, (5, 6, 2))
        from blackjack_trainer.telegram.app import create_dispatcher

        self.service = FoundationService(
            JsonUserStore(self.root / "users"), evaluator=self.evaluator
        )
        self.dispatcher = create_dispatcher(self.service)
        before = (await self.store.get(42)).game
        calls = await self.message("/game")
        self.assertEqual(sum(isinstance(call, SendMessage) for call in calls), 1)
        reopened = await self.anchor()
        self.assertNotEqual(reopened.message_id, table_id)
        self.assertTrue(reopened.reply_markup.inline_keyboard)
        self.assertEqual((await self.store.get(42)).game, before)
        sent = next(index for index, call in enumerate(calls) if isinstance(call, SendMessage))
        retired = next(
            index
            for index, call in enumerate(calls)
            if isinstance(call, EditMessageReplyMarkup)
            and call.message_id == table_id
            and call.reply_markup is None
        )
        self.assertLess(sent, retired)
        await self.click(reopened, "game_action", "stand")
        self.assertIs((await self.store.get(42)).game.view().phase, Phase.COMPLETE)

    async def test_hand_count_changes_edit_only_results_and_resume_keeps_final_table(self):
        table = await self.start()
        await self.click(table, "game_action", "stand")
        table, result = await self.anchor(), await self.anchor("results")
        calls = await self.click(result, "game_hands", "2")
        self.assertFalse(any(isinstance(call, SendMessage) for call in calls))
        self.assertFalse(
            any(
                isinstance(call, EditMessageText) and call.message_id == table.message_id
                for call in calls
            )
        )
        self.assertEqual(self.latest(table.message_id).text, table.text)
        self.assertIn("Base hands: 2", (await self.anchor("results")).text)
        before = (await self.store.get(42)).game
        await self.message("/game")
        self.assertEqual(self.latest(table.message_id).text, table.text)
        self.assertNotEqual((await self.anchor()).message_id, table.message_id)
        self.assertNotEqual((await self.anchor("results")).message_id, result.message_id)
        self.assertEqual((await self.store.get(42)).game, before)
        self.assertIn("Base hands: 2", (await self.anchor("results")).text)

    async def test_navigation_from_anchors_sends_new_navigation_and_resume_keeps_game_panes(self):
        table = await self.start()
        for action, argument in (("menu", ""), ("settings", "0")):
            before_text = (await self.anchor()).text
            document = await self.store.get(42)
            source = await self.anchor()
            calls = await self.click_data(
                source, BotCallback(document.revision, action, argument).encode()
            )
            self.assertTrue(any(isinstance(call, SendMessage) for call in calls))
            self.assertFalse(
                any(
                    isinstance(call, EditMessageText) and call.message_id == table.message_id
                    for call in calls
                )
            )
            self.assertEqual(self.latest(table.message_id).text, before_text)
            await self.message("/game")
        await self.click(await self.anchor(), "game_action", "stand")
        result = await self.anchor("results")
        old_text = result.text
        calls = await self.click(result, "settings", "0")
        self.assertTrue(any(isinstance(call, SendMessage) for call in calls))
        self.assertEqual(self.latest(result.message_id).text, old_text)
        before = (await self.store.get(42)).game
        await self.message("/game")
        self.assertNotEqual((await self.anchor("results")).message_id, result.message_id)
        self.assertEqual((await self.store.get(42)).game, before)
        self.assertEqual((await self.anchor("results")).text, old_text)

    async def test_stale_callback_on_same_edited_table_does_not_remove_fresh_legal_controls(self):
        old = await self.start((5, 6, 6, 10, 2, 2))
        await self.click(old, "game_action", "hit")
        current = await self.anchor()
        self.assertEqual(current.message_id, old.message_id)
        before = (await self.store.get(42)).game
        calls = await self.click(old, "game_action", "stand")
        self.assertEqual((await self.store.get(42)).game, before)
        self.assertTrue((await self.anchor()).reply_markup.inline_keyboard)
        self.assertFalse(
            any(
                isinstance(call, EditMessageReplyMarkup)
                and call.message_id == current.message_id
                and call.reply_markup is None
                for call in calls
            )
        )
        self.assertFalse(any(isinstance(call, SendMessage) for call in calls))

    async def test_new_game_warning_has_separate_setup_anchor_until_confirmed(self):
        table = await self.start()
        await self.click(table, "game_action", "stand")
        table, result = await self.anchor(), await self.anchor("results")
        before = (await self.store.get(42)).game
        await self.click(result, "game_setup")
        setup = await self.anchor("setup")
        self.assertNotIn(setup.message_id, (table.message_id, result.message_id))
        self.assertEqual((await self.store.get(42)).game, before)
        self.assertEqual(self.latest(table.message_id).text, table.text)
        with patch(
            "blackjack_trainer.telegram.game_service.new_game",
            side_effect=lambda rules, initial_bankroll=None: ordered_engine(
                rules=rules, initial_bankroll=initial_bankroll
            ),
        ):
            await self.click(setup, "game_start")
        self.assertEqual((await self.anchor()).message_id, setup.message_id)
        self.assertEqual(self.latest(table.message_id).text, table.text)
        self.assertNotEqual(
            (await self.store.get(42)).game.view().session_id, before.view().session_id
        )

    async def test_deleted_anchors_are_replaced_and_replacement_receipts_survive_restart(self):
        table = await self.start((5, 6, 6, 10, 2, 2))
        self.session.uneditable_ids.add(table.message_id)
        calls = await self.message("hit")
        replacement = await self.anchor()
        self.assertNotEqual(replacement.message_id, table.message_id)
        self.assertTrue(
            any(
                isinstance(call, EditMessageText) and call.message_id == table.message_id
                for call in calls
            )
        )
        self.assertEqual((await self.store.get(42)).game.view().hands[0].cards, (5, 6, 2))
        await self.click(replacement, "game_action", "stand")
        result = await self.anchor("results")
        self.session.uneditable_ids.add(result.message_id)
        calls = await self.click(result, "game_hands", "2")
        replaced_result = await self.anchor("results")
        self.assertNotEqual(replaced_result.message_id, result.message_id)
        self.assertTrue(
            any(
                isinstance(call, EditMessageText) and call.message_id == result.message_id
                for call in calls
            )
        )
        self.assertIn("Base hands: 2", replaced_result.text)
        before = await self.store.get(42)
        calls = await self.message("/game")
        self.assertEqual(sum(isinstance(call, SendMessage) for call in calls), 2)
        reopened = await self.store.get(42)
        self.assertNotEqual(
            reopened.game_messages.table_message_id, before.game_messages.table_message_id
        )
        self.assertNotEqual(
            reopened.game_messages.results_message_id, before.game_messages.results_message_id
        )
        self.assertEqual(reopened.game_messages.session_id, before.game_messages.session_id)
        self.assertEqual(reopened.game_messages.round_id, before.game_messages.round_id)
        self.assertEqual((await self.store.get(42)).game, before.game)

    async def test_receipt_cas_race_aborts_stale_delivery_without_reapplying_game_action(self):
        table = await self.start()
        original = self.store.update_game_messages
        failed = False

        async def save(user_id, messages, *, expected_revision):
            nonlocal failed
            if not failed:
                failed = True
                raise StaleUserRevision("simulated competing revision")
            return await original(user_id, messages, expected_revision=expected_revision)

        with patch.object(self.store, "update_game_messages", side_effect=save):
            await self.click(table, "game_action", "stand")
        saved = (await self.store.get(42)).game
        self.assertIs(saved.view().phase, Phase.COMPLETE)
        await self.message("/game")
        self.assertEqual((await self.store.get(42)).game, saved)
        self.assertEqual(
            sum(entry.kind == "settlement" for entry in saved.restore().transactions), 1
        )
        self.assertIn("$210.00", (await self.anchor("results")).text)

    async def test_failed_receipt_save_keeps_committed_game_and_resume_does_not_pay_again(self):
        table = await self.start()
        with (
            patch.object(
                self.store, "update_game_messages", side_effect=StorageError("offline disk failure")
            ),
            self.assertLogs("blackjack_trainer.telegram.app", level="ERROR"),
        ):
            await self.click(table, "game_action", "stand")
        saved = (await self.store.get(42)).game
        self.assertIs(saved.view().phase, Phase.COMPLETE)
        await self.message("/game")
        self.assertEqual((await self.store.get(42)).game, saved)
        self.assertEqual(
            sum(entry.kind == "settlement" for entry in saved.restore().transactions), 1
        )
        self.assertTrue((await self.anchor("results")).reply_markup.inline_keyboard)
