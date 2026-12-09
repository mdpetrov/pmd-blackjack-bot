"""Per-chat delivery pacing and bounded retries, independent of game mutations."""

import asyncio
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from time import monotonic
from typing import TypeVar
from weakref import WeakKeyDictionary

from aiogram.exceptions import TelegramRetryAfter

T = TypeVar("T")


class ChatDelivery:
    """Call under the dispatcher's per-user lock; never delay another chat.

    Only bounded timestamps are retained, not users' game state. Bot references
    are weak so closed bots/test sessions cannot retain delivery metadata.
    """

    def __init__(self, *, interval: float = 1.0, clock: Callable[[], float] = monotonic) -> None:
        self.interval = interval
        self.clock = clock
        self._recent: WeakKeyDictionary[object, OrderedDict[int, float]] = WeakKeyDictionary()

    async def request(self, bot: object, chat_id: int, operation: Callable[[], Awaitable[T]]) -> T:
        recent = self._recent.setdefault(bot, OrderedDict())
        for attempt in range(3):
            previous = recent.get(chat_id)
            if previous is not None and self.clock() - previous < self.interval:
                await asyncio.sleep(self.interval)
            recent[chat_id] = self.clock()
            recent.move_to_end(chat_id)
            if len(recent) > 2048:
                recent.popitem(last=False)
            try:
                return await operation()
            except TelegramRetryAfter as error:
                if attempt == 2:
                    raise
                await asyncio.sleep(max(1.0, float(error.retry_after)))
        raise RuntimeError("Unreachable delivery retry state")


delivery = ChatDelivery()
