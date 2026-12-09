"""Deterministic pacing and rate-limit recovery without Telegram requests."""

import unittest
from importlib.util import find_spec
from unittest.mock import patch

HAS_TELEGRAM = find_spec("aiogram") is not None
if HAS_TELEGRAM:
    from aiogram.exceptions import TelegramRetryAfter
    from aiogram.methods import SendMessage

    from blackjack_trainer.telegram.delivery import ChatDelivery


class DummyBot:
    pass


@unittest.skipUnless(HAS_TELEGRAM, "Install bot dependencies for delivery tests")
class ChatDeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.time = 0.0
        self.waits = []
        self.bot = DummyBot()
        self.delivery = ChatDelivery(clock=lambda: self.time)

        async def sleep(delay):
            self.waits.append(delay)
            self.time += delay

        self.sleep_patch = patch(
            "blackjack_trainer.telegram.delivery.asyncio.sleep", side_effect=sleep
        )
        self.sleep_patch.start()
        self.addCleanup(self.sleep_patch.stop)

    async def test_photo_text_and_chunks_are_paced_per_chat_without_delaying_other_chat(
        self,
    ):
        observed = []

        async def send():
            observed.append(self.time)
            return "sent"

        await self.delivery.request(self.bot, 42, send)
        await self.delivery.request(self.bot, 42, send)
        await self.delivery.request(self.bot, 43, send)
        await self.delivery.request(self.bot, 42, send)
        self.assertEqual(observed, [0.0, 1.0, 1.0, 2.0])
        self.assertEqual(self.waits, [1.0, 1.0])

    async def test_retry_after_retries_only_the_send_and_honors_delay(self):
        attempts = []

        async def send():
            attempts.append(self.time)
            if len(attempts) == 1:
                raise TelegramRetryAfter(
                    method=SendMessage(chat_id=42, text="test"),
                    message="rate limited",
                    retry_after=3,
                )
            return "delivered"

        self.assertEqual(await self.delivery.request(self.bot, 42, send), "delivered")
        self.assertEqual(attempts, [0.0, 3.0])
        self.assertEqual(self.waits, [3.0])

    async def test_persistent_rate_limit_has_bounded_attempts(self):
        attempts = []

        async def send():
            attempts.append(self.time)
            raise TelegramRetryAfter(
                method=SendMessage(chat_id=42, text="test"),
                message="rate limited",
                retry_after=0,
            )

        with self.assertRaises(TelegramRetryAfter):
            await self.delivery.request(self.bot, 42, send)
        self.assertEqual(len(attempts), 3)
        self.assertEqual(self.waits, [1.0, 1.0])

    async def test_metadata_is_bounded_and_separate_for_each_bot(self):
        async def send():
            return None

        for chat_id in range(2050):
            await self.delivery.request(self.bot, chat_id, send)
        other = DummyBot()
        await self.delivery.request(other, 2049, send)
        self.assertEqual(len(self.delivery._recent[self.bot]), 2048)
        self.assertEqual(self.waits, [])
