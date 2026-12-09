"""Static-authored cases for visible game statuses, split stages and manual funding UI."""

import unittest
from dataclasses import replace
from decimal import Decimal
from importlib.util import find_spec
from unittest.mock import patch

from test_telegram_game_messages import GameUiCase

from blackjack_trainer.card_faces import card_label
from blackjack_trainer.game.models import Phase
from blackjack_trainer.game.state import game_from_json, game_to_json
from blackjack_trainer.presentation.hand_labels import format_hand_total
from blackjack_trainer.rules import SurrenderRule
from blackjack_trainer.storage.models import BOT_DEFAULT_RULES
from blackjack_trainer.telegram.callbacks import BotCallback

HAS_TELEGRAM = find_spec("aiogram") is not None
if HAS_TELEGRAM:
    from aiogram.methods import EditMessageReplyMarkup, EditMessageText, SendMessage


class DisplayNotationTests(unittest.TestCase):
    def test_soft_twenty_one_is_only_twenty_one_and_red_suits_have_emoji_presentation(self):
        self.assertEqual(format_hand_total(21, True), "21")
        self.assertEqual(format_hand_total(21, False), "21")
        self.assertEqual(format_hand_total(17, True), "7/17")
        self.assertEqual(card_label(11, 1), "A♥️")
        self.assertEqual(card_label(11, 2), "A♦️")
        labels = [card_label(10, index) for index in range(16)]
        self.assertIn("J♥️", labels)
        self.assertIn("Q♦️", labels)
        self.assertFalse(any(f"[{label}]".endswith(("♥]", "♦]")) for label in labels))


@unittest.skipUnless(HAS_TELEGRAM, "Install bot dependencies for offline game display tests")
class GameStatusTests(GameUiCase):
    async def test_surrender_is_marked_immediately_while_other_hands_are_still_active(self):
        rules = replace(BOT_DEFAULT_RULES, surrender=SurrenderRule.LATE)
        table = await self.start((10, 9, 10, 6, 7, 8), rules=rules, base_hands=2)
        await self.click(table, "game_action", "surrender")
        document = await self.store.get(42)
        view = document.game.view()
        self.assertIs(view.phase, Phase.PLAYER)
        self.assertIs(view.hands[0].surrender, SurrenderRule.LATE)
        self.assertEqual(view.active_hand, 1)
        self.assertEqual(document.bankroll, Decimal("180.00"))
        self.assertEqual(document.bankroll, view.bankroll)
        self.assertIn("🏳️ Hand 1", (await self.anchor()).text)
        self.assertIn("▶️ Hand 2", (await self.anchor()).text)
        self.assertIsNone(document.game_messages.results_message_id)

    async def test_split_is_saved_once_but_second_child_appears_after_one_second(self):
        table = await self.start((8, 10, 8, 7, 3, 2, 5), cut_index=6)
        before = await self.store.get(42)
        response = await self.service.callback(
            42, BotCallback(before.revision, "game_action", "split").encode()
        )
        document = await self.store.get(42)
        view = document.game.view()
        self.assertEqual([hand.cards for hand in view.hands], [(8, 3), (8, 2)])
        self.assertEqual(document.bankroll, Decimal("180.00"))
        first, second = response.game.frames[:2]
        self.assertEqual(first.delay_seconds, 0.0)
        self.assertEqual(second.delay_seconds, 1.0)
        self.assertIn("Hand 1", first.text)
        self.assertNotIn("Hand 2", first.text)
        self.assertIn("Hand 2", second.text)
        self.assertIn("Shoe: 1", first.text)
        self.assertIn("Shoe: 0", second.text)
        for frame in (first, second):
            self.assertIn("Bankroll: $180.00", frame.text)
            self.assertIn("Player turn", frame.text.splitlines())
            self.assertIn("[?]", frame.text)
        trace = []
        original = self.session.make_request

        async def record(bot, method, timeout=None):
            if isinstance(method, EditMessageText):
                trace.append(("edit", method.text))
            return await original(bot, method, timeout)

        async def pause(delay):
            trace.append(("sleep", delay))

        self.sleep.side_effect = pause
        from blackjack_trainer.telegram.game_transport import deliver_game

        with patch.object(self.session, "make_request", side_effect=record):
            await deliver_game(self.bot, 42, response, self.service, source=table)
        self.assertEqual(trace[:3], [("edit", first.text), ("sleep", 1.0), ("edit", second.text)])
        saved = (await self.store.get(42)).game.restore()
        self.assertEqual(sum(entry.kind == "split_bet" for entry in saved.transactions), 1)

    async def test_frame_headers_use_step_playable_counts_and_pre_settlement_cash(self):
        await self.start((10, 6, 9, 10, 2, 4, 5), cut_index=5)
        before = await self.store.get(42)
        response = await self.service.callback(
            42, BotCallback(before.revision, "game_action", "stand").encode()
        )
        document = await self.store.get(42)
        self.assertEqual(document.bankroll, Decimal("210.00"))
        events = document.game.view().dealer_events
        self.assertEqual([event.playable_cards_remaining for event in events], [1, 0])
        self.assertEqual([event.cards_remaining for event in events], [3, 2])
        for frame in response.game.frames:
            self.assertRegex(
                frame.text.splitlines()[0],
                r"Round 1 \| 💰 Bankroll: \$190\.00 \| Shoe: [01]$",
            )
            self.assertIn("Dealer turn", frame.text.splitlines())
            self.assertNotIn("$210.00", frame.text)
        for text in (response.game.table_text, response.game.result_text):
            self.assertIn("Round 1 | 💰 Bankroll: $210.00 | Shoe: 0", text)
            self.assertIn("Result", text.splitlines())
        legacy = game_to_json(document.game)
        legacy["schema_version"] = 2
        legacy.pop("opening_bankroll")
        restored = game_from_json(legacy)
        self.assertEqual(
            [event.playable_cards_remaining for event in restored.view().dealer_events], [1, 0]
        )
        self.assertEqual(restored.view().playable_cards_remaining, 0)

    async def test_controls_retire_only_after_updated_table_is_visible_for_split_stand_and_next(
        self,
    ):
        table = await self.start((8, 10, 8, 7, 3, 2, 10, 10))
        calls = await self.click(table, "game_action", "split")
        self.assert_retirement_after_text(calls)
        calls = await self.click(await self.anchor(), "game_action", "stand")
        self.assert_retirement_after_text(calls)
        await self.click(await self.anchor(), "game_action", "stand")
        calls = await self.click(await self.anchor("results"), "game_round")
        self.assert_retirement_after_text(calls)

    def assert_retirement_after_text(self, calls):
        first = next(
            index
            for index, call in enumerate(calls)
            if isinstance(call, (SendMessage, EditMessageText))
        )
        self.assertFalse(any(isinstance(call, EditMessageReplyMarkup) for call in calls[:first]))
