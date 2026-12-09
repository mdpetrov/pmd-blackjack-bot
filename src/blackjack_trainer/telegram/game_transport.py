"""Edit durable game anchors without repeating any business transition."""

import asyncio
import logging
from dataclasses import replace

from aiogram import Bot
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramServerError,
)
from aiogram.types import Message

from blackjack_trainer.storage.json_store import StaleUserRevision
from blackjack_trainer.storage.models import GameMessageState
from blackjack_trainer.telegram.delivery import delivery
from blackjack_trainer.telegram.screens import Screen
from blackjack_trainer.telegram.service import FoundationService

logger = logging.getLogger(__name__)


async def _anchor(bot: Bot, user_id: int, message_id: int | None, screen: Screen) -> int:
    # Import the shared text/keyboard helpers after app initialization.
    from blackjack_trainer.telegram.app import keyboard, message_text

    text = message_text(screen)
    if len(text.encode("utf-16-le")) // 2 > 4096:
        raise ValueError("Game page exceeds Telegram's message limit")
    markup = keyboard(screen) if screen.rows else None
    if message_id is not None:
        try:
            await delivery.request(
                bot,
                user_id,
                lambda: bot.edit_message_text(
                    chat_id=user_id, message_id=message_id, text=text, reply_markup=markup
                ),
            )
            return message_id
        except TelegramBadRequest as error:
            reason = error.message.casefold()
            if "message is not modified" in reason:
                return message_id
            if not any(
                part in reason
                for part in (
                    "message to edit not found",
                    "message can't be edited",
                    "message_id_invalid",
                )
            ):
                raise
    message = await delivery.request(
        bot, user_id, lambda: bot.send_message(user_id, text, reply_markup=markup)
    )
    return message.message_id


async def _retire(bot: Bot, user_id: int, message_id: int | None) -> None:
    if message_id is None:
        return
    try:
        await delivery.request(
            bot,
            user_id,
            lambda: bot.edit_message_reply_markup(
                chat_id=user_id, message_id=message_id, reply_markup=None
            ),
        )
    except (TelegramBadRequest, TelegramNetworkError, TelegramRetryAfter, TelegramServerError):
        logger.debug("The old game keyboard could not be retired")


async def deliver_game(
    bot: Bot,
    user_id: int,
    screen: Screen,
    service: FoundationService,
    source: Message | None = None,
    *,
    reopen: bool = False,
) -> None:
    """Deliver saved state; explicit reopening brings fresh controls to chat's end."""
    try:
        await _deliver(bot, user_id, screen, service, source, reopen=reopen)
    except StaleUserRevision:
        logger.info("A newer saved screen superseded game delivery")


async def _deliver(
    bot: Bot,
    user_id: int,
    screen: Screen,
    service: FoundationService,
    source: Message | None,
    *,
    reopen: bool = False,
) -> None:
    presentation = screen.game
    if presentation is None:
        raise ValueError("Expected a game presentation")
    document = await service.store.get(user_id)
    if document.revision != presentation.revision:
        raise StaleUserRevision("The saved screen has changed")
    old = document.game_messages
    same_session = old.session_id == presentation.session_id
    same_scope = same_session and old.round_id == presentation.round_id
    source_id = source.message_id if source is not None and source.text is not None else None
    old_ids = {old.table_message_id, old.results_message_id, old.setup_message_id}

    async def save(messages: GameMessageState) -> GameMessageState:
        await service.store.update_game_messages(
            user_id, messages, expected_revision=presentation.revision
        )
        return messages

    if presentation.target == "setup":
        setup_id = old.setup_message_id if same_scope and not reopen else None
        if setup_id is None and source_id not in old_ids:
            setup_id = source_id
        setup_id = await _anchor(
            bot,
            user_id,
            setup_id,
            Screen(presentation.table_text, presentation.table_rows, screen.notice),
        )
        messages = GameMessageState(
            presentation.session_id,
            presentation.round_id,
            old.table_message_id if same_scope else None,
            old.results_message_id if same_scope else None,
            setup_id,
        )
        await save(messages)
        if reopen:
            for message_id in old_ids - {None, setup_id}:
                await _retire(bot, user_id, message_id)
        if source_id is not None and source_id != setup_id:
            await _retire(bot, user_id, source_id)
        return

    reuse = not reopen and same_session and (same_scope or old.round_id is None)
    table_id = old.table_message_id if reuse else None
    result_id = old.results_message_id if same_scope and not reopen else None
    if table_id is None and presentation.round_id is None and not reopen:
        table_id = old.setup_message_id
    retired_ids = set() if reuse else {old.table_message_id, old.results_message_id}
    if reopen:
        retired_ids.add(old.setup_message_id)
    messages = GameMessageState(presentation.session_id, presentation.round_id, table_id, result_id)
    frames = presentation.frames
    update_table = presentation.target != "results" or table_id is None
    if update_table:
        for index, frame in enumerate(frames):
            if index:
                await asyncio.sleep(frame.delay_seconds)
            try:
                changed_id = await _anchor(bot, user_id, table_id, Screen(frame.text, ()))
            except (TelegramNetworkError, TelegramServerError, TelegramRetryAfter):
                logger.warning("Dealer playback was interrupted; restoring the saved final table")
                break
            if changed_id != table_id:
                table_id = changed_id
                messages = await save(replace(messages, table_message_id=table_id))
        changed_id = await _anchor(
            bot,
            user_id,
            table_id,
            Screen(
                presentation.table_text,
                presentation.table_rows,
                screen.notice if presentation.result_text is None else None,
            ),
        )
        if changed_id != table_id:
            table_id = changed_id
        messages = await save(replace(messages, table_message_id=table_id))
    if presentation.result_text is not None and presentation.target != "table":
        if frames:
            await asyncio.sleep(1.0)
        result_id = await _anchor(
            bot,
            user_id,
            result_id,
            Screen(presentation.result_text, presentation.result_rows, screen.notice),
        )
        messages = await save(replace(messages, results_message_id=result_id))
    retired_ids.add(source_id)
    for message_id in retired_ids - {messages.table_message_id, messages.results_message_id}:
        await _retire(bot, user_id, message_id)
