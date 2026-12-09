"""Durable Telegram game actions use the finite engine and isolated per-user JSON."""

import asyncio
import re
import sqlite3
import unittest
from collections import Counter
from contextlib import closing
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from test_game_state import ordered_engine
from test_telegram_practice import RecordingEvaluator

from blackjack_trainer.game.models import Phase
from blackjack_trainer.rules import DealerProcedure, SurrenderRule
from blackjack_trainer.storage.cache import EstimationCache
from blackjack_trainer.storage.json_store import JsonUserStore, StorageError
from blackjack_trainer.storage.models import BOT_DEFAULT_RULES
from blackjack_trainer.telegram.callbacks import BotCallback
from blackjack_trainer.telegram.service import FoundationService


def game_button(screen, action, argument=""):
    return next(
        button
        for row in (
            screen.game.table_rows + screen.game.result_rows if screen.game else screen.rows
        )
        for button in row
        if (
            BotCallback.decode(button.data).action,
            BotCallback.decode(button.data).argument,
        )
        == (action, argument)
    )


class TelegramGameTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.store = JsonUserStore(self.root / "users")
        self.evaluator = RecordingEvaluator()
        self.service = FoundationService(self.store, evaluator=self.evaluator)

    async def asyncTearDown(self):
        self.assertEqual(
            self.evaluator.calls,
            [],
            "Finite games must not call infinite-deck estimations",
        )
        await self.service.aclose()

    async def current(self, user_id=42):
        return self.service.render(await self.store.get(user_id))

    async def click(self, action, argument="", *, screen=None, user_id=42):
        screen = await self.current(user_id) if screen is None else screen
        return await self.service.callback(user_id, game_button(screen, action, argument).data)

    async def start(
        self,
        cards=(10, 6, 9, 10, 5),
        *,
        rules=None,
        base_hands=1,
        cut_index=None,
        user_id=42,
    ):
        if rules is not None:
            await self.store.update(
                user_id,
                lambda old: replace(old, settings=replace(old.settings, rules=rules)),
            )
        setup = await self.service.command(user_id, "game")
        self.assertIsNone((await self.store.get(user_id)).game)
        with patch(
            "blackjack_trainer.telegram.game_service.new_game",
            side_effect=lambda selected, initial_bankroll=None: ordered_engine(
                cards, rules=selected, cut_index=cut_index, initial_bankroll=initial_bankroll
            ),
        ):
            ready = await self.click("game_start", screen=setup, user_id=user_id)
        game = (await self.store.get(user_id)).game.view()
        self.assertIs(game.phase, Phase.READY)
        self.assertEqual(game.bankroll, Decimal("200.00"))
        self.assertFalse(game.hands)
        if base_hands != 1:
            ready = await self.click("game_hands", str(base_hands), screen=ready, user_id=user_id)
        return await self.click("game_round", screen=ready, user_id=user_id)

    async def test_full_round_restart_settings_snapshot_and_explicit_new_game_warning(
        self,
    ):
        first = await self.start()
        before = (await self.store.get(42)).game
        self.assertEqual(before.view().dealer_cards, (6,))
        self.assertIsNone(before.view().dealer_total)
        self.assertEqual(before.view().bankroll, Decimal("190.00"))
        self.assertFalse(hasattr(first, "cards"))
        self.assertRegex(first.game.table_text, r"🎩 Dealer\n\[6(?:♠|♥️|♦️|♣)\] \[\?\]")
        self.assertIn("🃏 Hands\n▶️ Hand 1 · Total: 19", first.game.table_text)
        self.assertIn("\n  Wager: $10.00", first.game.table_text)
        self.service = FoundationService(
            JsonUserStore(self.root / "users"), evaluator=self.evaluator
        )
        resumed = await self.service.command(42, "game")
        self.assertEqual((await self.store.get(42)).game, before)
        self.assertFalse(resumed.game.frames)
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
        finished = await self.click("game_action", "stand")
        saved = (await self.store.get(42)).game
        self.assertIs(saved.view().phase, Phase.COMPLETE)
        self.assertFalse(saved.view().rules.dealer_hit_soft_17)
        self.assertEqual(saved.view().bankroll, Decimal("190.00"))
        self.assertTrue(finished.game.frames)
        existing = await self.store.get(42)
        denied = await self.service.callback(
            42, BotCallback(existing.revision, "game_start").encode()
        )
        self.assertTrue(denied.notice)
        self.assertEqual(await self.store.get(42), existing)
        warning = await self.click("game_setup", screen=finished)
        self.assertEqual((await self.store.get(42)).game, saved)
        self.assertRegex(warning.game.table_text.lower(), r"(reset|replace|discard)")
        self.assertTrue(game_button(warning, "game_resume"))
        with patch(
            "blackjack_trainer.telegram.game_service.new_game",
            side_effect=lambda rules, initial_bankroll=None: ordered_engine(
                rules=rules, initial_bankroll=initial_bankroll
            ),
        ):
            await self.click("game_start", screen=warning)
        fresh = (await self.store.get(42)).game.view()
        self.assertNotEqual(fresh.session_id, before.view().session_id)
        self.assertTrue(fresh.rules.dealer_hit_soft_17)
        self.assertEqual(fresh.bankroll, saved.view().bankroll)
        self.assertEqual((await self.store.get(42)).bankroll, saved.view().bankroll)

    async def test_practice_and_game_resume_independently_and_typed_game_commands_keep_versions(
        self,
    ):
        await self.start((5, 6, 6, 10, 2, 2))
        before = (await self.store.get(42)).game
        await self.service.command(42, "practice")
        self.assertEqual((await self.store.get(42)).game, before)
        await self.service.command(42, "game")
        response = await self.service.text(42, "hit")
        self.assertEqual((await self.store.get(42)).game.view().hands[0].cards, (5, 6, 2))
        self.assertFalse(response.game.frames)
        self.assertEqual((await self.store.get(42)).game.view().version, before.view().version + 1)
        self.assertTrue(
            all(
                len(button.data.encode("utf-8")) <= 64
                for row in response.game.table_rows
                for button in row
            )
        )

    async def test_every_enabled_action_is_executed_and_disabled_actions_are_rejected(
        self,
    ):
        cases = (
            ((5, 10, 6, 8, 10), "double", "220.00"),
            ((10, 10, 6, 7, 10), "hit", "190.00"),
            ((10, 10, 6, 7), "surrender", "195.00"),
        )
        for index, (cards, action, balance) in enumerate(cases):
            user_id = 50 + index
            rules = replace(BOT_DEFAULT_RULES, surrender=SurrenderRule.LATE)
            await self.start(cards, rules=rules, user_id=user_id)
            await self.click("game_action", action, user_id=user_id)
            view = (await self.store.get(user_id)).game.view()
            self.assertIs(view.phase, Phase.COMPLETE)
            self.assertEqual(view.bankroll, Decimal(balance))
        await self.start(
            rules=replace(BOT_DEFAULT_RULES, double_totals=(), surrender=SurrenderRule.NONE)
        )
        before = await self.store.get(42)
        screen = await self.current()
        actions = {
            BotCallback.decode(button.data).argument
            for row in screen.game.table_rows
            for button in row
            if BotCallback.decode(button.data).action == "game_action"
        }
        self.assertEqual(actions, {"stand", "hit"})
        response = await self.service.callback(
            42, BotCallback(before.revision, "game_action", "double").encode()
        )
        self.assertTrue(response.notice)
        self.assertEqual(await self.store.get(42), before)

    async def test_text_blocks_mark_wins_losses_pushes_and_show_wagers_separately(self):
        cases = (
            ((10, 10, 9, 8), "✅", "📈", "+10.00"),
            ((10, 10, 6, 7), "❌", "📉", "-10.00"),
            ((10, 10, 8, 8), "➖", "➖", "+0.00"),
        )
        for user_id, (cards, marker, trend, profit) in enumerate(cases, start=60):
            initial = await self.start(cards, user_id=user_id)
            self.assertRegex(
                initial.text, r"🃏 Hands\n▶️ Hand 1 · Total: \d+\n  \[[^\n]+\n  Wager: \$10.00"
            )
            complete = await self.click("game_action", "stand", user_id=user_id)
            self.assertIn("🏁 Results", complete.game.result_text)
            self.assertIn(f"{marker} Hand 1", complete.game.result_text)
            self.assertNotIn("Returned:", complete.game.result_text)
            self.assertIn(f"{trend} Round net: ${profit}", complete.game.result_text)
            self.assertIn("💰 Bankroll:", complete.game.result_text)

    async def test_early_surrender_continue_and_no_hole_card_player_blackjack(self):
        rules = replace(BOT_DEFAULT_RULES, surrender=SurrenderRule.EARLY)
        for user_id, action, expected in (
            (42, "surrender", "195.00"),
            (43, "continue", "190.00"),
        ):
            await self.start((10, 11, 6, 10), rules=rules, user_id=user_id)
            self.assertIs((await self.store.get(user_id)).game.view().phase, Phase.EARLY_SURRENDER)
            await self.click("game_action", action, user_id=user_id)
            self.assertEqual(
                (await self.store.get(user_id)).game.view().bankroll, Decimal(expected)
            )
        rules = replace(BOT_DEFAULT_RULES, dealer_procedure=DealerProcedure.NO_HOLE_CARD)
        completed = await self.start((11, 11, 10, 10, 2), rules=rules, user_id=44)
        view = (await self.store.get(44)).game.view()
        self.assertIs(view.phase, Phase.COMPLETE)
        self.assertEqual(view.dealer_cards, (11, 10))
        self.assertEqual(view.results[0].outcome, "push")
        self.assertEqual(view.bankroll, Decimal("200.00"))
        self.assertTrue(
            any(
                "draw" in frame.text.lower() or "takes" in frame.text.lower()
                for frame in completed.game.frames
            )
        )
        self.assertTrue(all("Bankroll:" in frame.text for frame in completed.game.frames))
        self.assertFalse(hasattr(completed.game.frames[0], "cards"))
        self.assertRegex(completed.game.frames[0].text, r"🎩 Dealer\n\[A(?:♠|♥️|♦️|♣)\]\n")

    async def test_three_base_hands_keep_independent_split_limits_and_deal_both_children(
        self,
    ):
        rules = replace(BOT_DEFAULT_RULES, max_split_hands=2)
        cards = (8, 8, 8, 10, 8, 8, 8, 7) + (8,) * 6
        await self.start(cards, rules=rules, base_hands=3)
        view = (await self.store.get(42)).game.view()
        self.assertEqual(len(view.hands), 3)
        self.assertEqual(view.bankroll, Decimal("170.00"))
        await self.click("game_action", "split")
        view = (await self.store.get(42)).game.view()
        self.assertEqual([hand.cards for hand in view.hands[:2]], [(8, 8), (8, 8)])
        self.assertEqual([hand.base_hand_index for hand in view.hands], [0, 0, 1, 2])
        while view.phase is Phase.PLAYER:
            action = "split" if "split" in view.legal_actions else "stand"
            await self.click("game_action", action)
            view = (await self.store.get(42)).game.view()
        self.assertEqual(Counter(hand.base_hand_index for hand in view.hands), {0: 2, 1: 2, 2: 2})
        await self.click("game_hands", "1")
        self.assertEqual((await self.store.get(42)).game.view().base_hands, 1)

    async def test_duplicate_actions_and_old_round_buttons_do_not_draw_or_settle_twice(
        self,
    ):
        initial = await self.start()
        action = game_button(initial, "game_action", "stand").data
        replies = await asyncio.gather(
            self.service.callback(42, action), self.service.callback(42, action)
        )
        complete = await self.store.get(42)
        self.assertEqual(
            sum(reply.notice == self.service.texts.text("stale") for reply in replies),
            1,
        )
        self.assertEqual(complete.game.restore().rounds_played, 1)
        self.assertEqual(
            sum(entry.kind == "settlement" for entry in complete.game.restore().transactions),
            1,
        )
        self.assertEqual(sum(bool(reply.game.frames) for reply in replies), 1)
        await self.click("game_round")
        next_round = await self.store.get(42)
        await self.service.callback(42, action)
        self.assertEqual(await self.store.get(42), next_round)

    async def test_failed_atomic_save_can_retry_with_exact_shoe_and_bankroll_unchanged(
        self,
    ):
        screen = await self.start((8, 10, 8, 8, 3, 10, 10))
        action = game_button(screen, "game_action", "split").data
        path = self.root / "users/42.json"
        before = path.read_bytes()
        with (
            patch(
                "blackjack_trainer.storage.json_store.os.replace",
                side_effect=OSError("disk failure"),
            ),
            self.assertRaises(StorageError),
        ):
            await self.service.callback(42, action)
        self.assertEqual(path.read_bytes(), before)
        await self.service.callback(42, action)
        view = (await self.store.get(42)).game.view()
        self.assertEqual([hand.cards for hand in view.hands], [(8, 3), (8, 10)])
        self.assertEqual(view.bankroll, Decimal("180.00"))
        self.assertEqual(view.cards_remaining, 1)

    async def test_game_is_json_only_isolated_from_other_users_and_estimation_cache(
        self,
    ):
        await self.start(user_id=42)
        await self.start(user_id=43)
        other = await self.store.get(43)
        await self.click("game_action", "stand")
        self.assertEqual(await self.store.get(43), other)
        self.assertNotEqual(
            (await self.store.get(42)).game.view().session_id,
            other.game.view().session_id,
        )
        cache = EstimationCache(self.root / "cache/estimations.sqlite3")
        await cache.initialize()
        with closing(sqlite3.connect(cache.path)) as connection:
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM estimation_cache").fetchone()[0],
                0,
            )
            tables = {
                row[0]
                for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            self.assertEqual(tables, {"estimation_cache"})
        self.assertTrue((self.root / "users/42.json").is_file())

    async def test_invalid_hand_counts_mid_round_changes_and_oversized_decks_do_not_allocate(
        self,
    ):
        await self.start()
        before = await self.store.get(42)
        for count in ("0", "4", "2", "999", "two"):
            response = await self.service.callback(
                42, BotCallback(before.revision, "game_hands", count).encode()
            )
            self.assertTrue(response.notice)
            self.assertEqual(await self.store.get(42), before)
        await self.store.update(
            44,
            lambda old: replace(
                old,
                settings=replace(
                    old.settings,
                    rules=replace(old.settings.rules, number_of_decks=10**9),
                ),
            ),
        )
        setup = await self.service.command(44, "game")
        original = await self.store.get(44)
        with patch("blackjack_trainer.telegram.game_service.GameEngine") as allocate:
            response = await self.click("game_start", screen=setup, user_id=44)
        allocate.assert_not_called()
        self.assertEqual(await self.store.get(44), original)
        self.assertTrue(response.notice)
        self.assertIn("8", response.notice)

    async def test_bankroll_replenishment_and_cut_shuffle_resume_exactly(self):
        cards = (10, 10, 6, 7) * 21
        await self.start(cards)
        for index in range(20):
            await self.click("game_action", "stand")
            if index < 19:
                await self.click("game_round")
        self.assertEqual((await self.store.get(42)).game.view().bankroll, Decimal("0.00"))
        self.service = FoundationService(
            JsonUserStore(self.root / "users"), evaluator=self.evaluator
        )
        await self.service.command(42, "game")
        self.assertEqual((await self.store.get(42)).bankroll, Decimal("0.00"))
        await self.click("game_refill")
        self.assertEqual((await self.store.get(42)).bankroll, Decimal("200.00"))
        await self.click("game_round")
        view = (await self.store.get(42)).game.view()
        self.assertEqual(view.bankroll, Decimal("190.00"))
        self.assertEqual(view.replenishments, 1)
        cut_screen = await self.start((10, 6, 9, 10, 5), cut_index=4, user_id=43)
        self.assertEqual((await self.store.get(43)).game.view().round_start_cards_remaining, 4)
        self.assertIn("Shoe: 0", cut_screen.game.table_text)
        self.assertTrue(all("Shoe:" in frame.text for frame in cut_screen.game.frames))
        await self.click("game_action", "stand", user_id=43)
        self.assertTrue((await self.store.get(43)).game.view().shuffle_pending)
        await self.click("game_round", user_id=43)
        self.assertEqual((await self.store.get(43)).game.view().shuffle_count, 1)

    async def test_many_split_hands_remain_available_in_complete_text_view(
        self,
    ):
        rules = replace(BOT_DEFAULT_RULES, number_of_decks=8, max_split_hands=5)
        cards = (8,) * 3 + (10,) + (8,) * 3 + (7,) + (8,) * 24
        await self.start(cards, rules=rules, base_hands=3)
        view = (await self.store.get(42)).game.view()
        screen = None
        while view.phase is Phase.PLAYER:
            action = "split" if "split" in view.legal_actions else "stand"
            screen = await self.click("game_action", action)
            view = (await self.store.get(42)).game.view()
        self.assertEqual(len(view.hands), 15)
        self.assertFalse(hasattr(screen, "cards"))
        before = await self.store.get(42)
        table_page = await self.click("game_table_page", "1", screen=screen)
        self.assertEqual(await self.store.get(42), before)
        self.assertEqual(table_page.game.target, "table")
        self.assertIn("Hand 15", table_page.game.table_text)
        self.assertNotIn("🏁 Results", table_page.game.table_text)
        results_page = await self.click("game_results_page", "1", screen=screen)
        self.assertEqual(await self.store.get(42), before)
        self.assertEqual(results_page.game.target, "results")
        self.assertIn("Hand 15", results_page.game.result_text)
        self.assertNotRegex(results_page.game.result_text, r"[♠♥♦♣]|\[[^\]]+\]")
        for text in (table_page.game.table_text, results_page.game.result_text):
            self.assertLessEqual(len(re.findall(r"\bHand \d+", text)), 12)
            self.assertLessEqual(len(text.encode("utf-16-le")) // 2, 4096)
