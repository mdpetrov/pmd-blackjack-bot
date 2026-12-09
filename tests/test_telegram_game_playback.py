"""Dealer animation edits one full table before a separate numeric summary."""

import asyncio
import unittest
from importlib.util import find_spec

from test_telegram_game_messages import GameUiCase, controls

from blackjack_trainer.game.models import Phase
from blackjack_trainer.telegram.screens import Button, Screen

HAS_TELEGRAM = find_spec("aiogram") is not None
if HAS_TELEGRAM:
    from aiogram.exceptions import TelegramNetworkError
    from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage


@unittest.skipUnless(HAS_TELEGRAM, "Install bot dependencies for offline game playback tests")
class TelegramGamePlaybackTests(GameUiCase):
    async def test_round_header_shoe_count_excludes_cut_reserve_and_hidden_hole_is_never_sent(self):
        table = await self.start((10, 6, 9, 10, 5, 2, 3), cut_index=5)
        self.assertIn("Round 1", table.text)
        self.assertIn("Shoe: 1", table.text)
        self.assertNotIn("Shoe: 3", table.text)
        lines = table.text.splitlines()
        dealer = lines[lines.index("🎩 Dealer") + 1]
        self.assertRegex(dealer, r"\[6(?:♠|♥️|♦️|♣)\] \[\?\]")
        self.assertNotIn("(", dealer)
        self.assertNotRegex(dealer, r"\[(?:10|J|Q|K)")
        for forbidden in ("random_state", "card_identity_seed", "cut_index"):
            self.assertNotIn(forbidden, table.text)
        self.assertEqual((await self.store.get(42)).game.restore().dealer, [6, 10])

    async def test_dealer_reveals_and_draws_are_full_table_edits_before_one_result_send(self):
        table = await self.start((10, 2, 9, 3, 4, 10, 2))
        self.sleep.reset_mock()
        calls = await self.click(table, "game_action", "stand")
        self.assertIsInstance(calls[0], AnswerCallbackQuery)
        updates = [call for call in calls if isinstance(call, EditMessageText)]
        self.assertTrue(updates)
        self.assertEqual({call.message_id for call in updates}, {table.message_id})
        for update in updates:
            self.assertIn("🎩 Dealer", update.text)
            self.assertIn("🃏 Hands", update.text)
            self.assertIn("Hand 1", update.text)
            self.assertIn("Total: 19", update.text)
            self.assertIn("Wager: $10.00", update.text)
            self.assertIn("Bankroll:", update.text)
            self.assertIn("Shoe:", update.text)
            if "Result" not in update.text.splitlines():
                self.assertIn("Bankroll: $190.00", update.text)
            self.assertNotIn("🏁 Results", update.text)
            self.assertFalse(controls(update))
        texts = [call.text for call in updates]
        reveal = next(index for index, text in enumerate(texts) if "reveals" in text.lower())
        draw = next(index for index, text in enumerate(texts) if "takes a card" in text.lower())
        self.assertLess(reveal, draw)
        self.assertNotIn("[?]", texts[-1])
        sends = [call for call in calls if isinstance(call, SendMessage)]
        self.assertEqual(len(sends), 1)
        self.assertTrue(controls(sends[0]))
        self.assertNotRegex(sends[0].text, r"[♠♥♦♣]|\[[^\]]+\]")
        self.assertIn("Bankroll:", sends[0].text)
        self.assertGreaterEqual(self.sleep.await_count, 3)
        self.assertTrue(all(call.args in ((1.0,), (1,)) for call in self.sleep.await_args_list))

    async def test_negative_peek_and_automatic_blackjack_reuse_table_without_future_card_disclosure(
        self,
    ):
        table = await self.start((10, 11, 8, 2, 2, 3))
        self.assertIn("no blackjack", table.text)
        before = (await self.store.get(42)).game
        self.assertEqual(before.view().dealer_cards, (11,))
        self.assertEqual(len(before.view().dealer_labels), 1)
        self.assertEqual(
            len([call for call in self.session.calls if isinstance(call, SendMessage)]), 1
        )
        self.assertIsNone((await self.store.get(42)).game_messages.results_message_id)
        await self.click(table, "game_action", "stand")
        self.assertEqual((await self.anchor()).message_id, table.message_id)
        result = await self.anchor("results")
        self.assertNotRegex(result.text, r"[♠♥♦♣]|\[[^\]]+\]|\d+/\d+")

    async def test_state_is_saved_before_animation_and_other_users_remain_responsive(self):
        table = await self.start()
        entered, release = asyncio.Event(), asyncio.Event()
        observed = []

        async def pause(delay):
            if not entered.is_set():
                observed.append(await self.store.get(42))
                entered.set()
                await release.wait()

        self.sleep.side_effect = pause
        before = len(self.session.calls)
        pending = asyncio.create_task(self.click(table, "game_action", "stand"))
        try:
            await asyncio.wait_for(entered.wait(), 3)
            self.assertIs(observed[0].game.view().phase, Phase.COMPLETE)
            self.assertEqual(str(observed[0].game.view().bankroll), "210.00")
            self.assertIsNone(observed[0].game_messages.results_message_id)
            self.assertIsInstance(self.session.calls[before], AnswerCallbackQuery)
            self.assertFalse(
                any(isinstance(call, SendMessage) for call in self.session.calls[before:])
            )
            calls = await asyncio.wait_for(self.message("/help", user_id=43), 3)
            self.assertTrue(
                any(isinstance(call, SendMessage) and call.chat_id == 43 for call in calls)
            )
            self.assertIsNone((await self.store.get(43)).game)
        finally:
            release.set()
            await pending
        self.assertEqual((await self.anchor()).message_id, table.message_id)
        self.assertIn("$210.00", (await self.anchor("results")).text)

    async def test_future_bankroll_is_hidden_until_final_board_and_numeric_results(self):
        table = await self.start()
        calls = await self.click(table, "game_action", "stand")
        for call in calls:
            if isinstance(call, EditMessageText):
                if "Result" in call.text.splitlines():
                    self.assertIn("$210.00", call.text)
                else:
                    self.assertNotIn("$210.00", call.text)
                self.assertNotIn("Returned:", call.text)
                self.assertNotIn("Round net:", call.text)
        results = [call for call in calls if isinstance(call, SendMessage)]
        self.assertEqual(len(results), 1)
        self.assertIn("$210.00", results[0].text)
        self.assertNotRegex(results[0].text, r"[♠♥♦♣]|\[[^\]]+\]")

    async def test_one_failed_frame_recovers_to_actual_final_table_and_results(self):
        table = await self.start()
        self.session.fail_writes = 1
        with self.assertLogs("blackjack_trainer.telegram.game_transport", level="WARNING"):
            await self.click(table, "game_action", "stand")
        self.assertEqual((await self.anchor()).message_id, table.message_id)
        self.assertNotIn("[?]", (await self.anchor()).text)
        self.assertIn("$210.00", (await self.anchor("results")).text)
        self.assertEqual(sum(call.__class__ is SendMessage for call in self.session.calls), 2)

    async def test_two_failed_writes_resume_saved_panes_without_redraw_or_second_payment(self):
        table = await self.start()
        self.session.fail_writes = 2
        with (
            self.assertLogs("blackjack_trainer.telegram.game_transport", level="WARNING"),
            self.assertRaises(TelegramNetworkError),
        ):
            await self.click(table, "game_action", "stand")
        saved = (await self.store.get(42)).game
        self.assertIs(saved.view().phase, Phase.COMPLETE)
        self.sleep.reset_mock()
        await self.message("/game")
        self.sleep.assert_not_awaited()
        self.assertEqual((await self.store.get(42)).game, saved)
        self.assertNotEqual((await self.anchor()).message_id, table.message_id)
        self.assertIn("$210.00", (await self.anchor("results")).text)
        self.assertEqual(
            sum(entry.kind == "settlement" for entry in saved.restore().transactions), 1
        )

    async def test_groups_and_other_user_callbacks_never_create_or_change_games(self):
        await self.message("/game", group=True)
        self.assertFalse((self.root / "users/42.json").exists())
        table = await self.start()
        before = await self.store.get(42)
        calls = await self.click(table, "game_action", "stand", user_id=43)
        self.assertTrue(calls[0].show_alert)
        self.assertEqual(await self.store.get(42), before)
        self.assertFalse((self.root / "users/43.json").exists())

    async def test_duplicate_action_refreshes_anchors_without_new_messages_or_replaying_frames(
        self,
    ):
        table = await self.start()
        await self.click(table, "game_action", "stand")
        before = await self.store.get(42)
        self.sleep.reset_mock()
        calls = await self.click(table, "game_action", "stand")
        self.assertIsInstance(calls[0], AnswerCallbackQuery)
        self.sleep.assert_not_awaited()
        self.assertFalse(any(isinstance(call, SendMessage) for call in calls))
        after = await self.store.get(42)
        self.assertEqual(after.game, before.game)
        self.assertEqual(after.game_messages, before.game_messages)
        self.assertTrue((await self.anchor("results")).reply_markup.inline_keyboard)

    async def test_generic_long_text_still_chunks_without_affecting_game_panes(self):
        from blackjack_trainer.telegram.app import _send_screen

        text = ("Long practice details 🟪\n" * 600).rstrip()
        screen = Screen(text, ((Button("Main menu", "b:1:menu:"),),))
        await _send_screen(self.bot, 42, screen)
        messages = [call for call in self.session.calls if isinstance(call, SendMessage)]
        self.assertGreater(len(messages), 1)
        self.assertEqual("".join(call.text for call in messages), text)
        self.assertTrue(all(len(call.text.encode("utf-16-le")) // 2 <= 4096 for call in messages))
        self.assertTrue(all(not controls(call) for call in messages[:-1]))
        self.assertTrue(controls(messages[-1]))

    async def test_rate_limit_retries_only_the_table_edit_and_never_charges_or_pays_again(self):
        table = await self.start()
        self.session.rate_limits = 1
        self.sleep.reset_mock()
        await self.click(table, "game_action", "stand")
        saved = (await self.store.get(42)).game
        self.assertEqual(str(saved.view().bankroll), "210.00")
        self.assertEqual(
            sum(entry.kind == "settlement" for entry in saved.restore().transactions), 1
        )
        self.assertIn(3.0, [call.args[0] for call in self.sleep.await_args_list])
        self.assertEqual((await self.anchor()).message_id, table.message_id)
        self.assertEqual(
            len([call for call in self.session.calls if isinstance(call, SendMessage)]), 2
        )
        await self.message("/game")
        self.assertEqual((await self.store.get(42)).game, saved)
