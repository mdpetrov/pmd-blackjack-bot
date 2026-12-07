"""Async aiogram transport; services/storage remain usable without Telegram."""

import asyncio
import logging

from aiogram import Bot, Dispatcher, Router
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError, TelegramServerError
from aiogram.types import (
    BotCommand, BufferedInputFile, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message,
)

from blackjack_trainer.presentation.card_png import CardRenderingError, render_card_table
from blackjack_trainer.storage.json_store import KeyedLocks, StorageError
from blackjack_trainer.telegram.service import FoundationService, Screen

logger = logging.getLogger(__name__)


def keyboard(screen: Screen) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=button.text, callback_data=button.data) for button in row]
        for row in screen.rows
    ])


def message_text(screen: Screen) -> str:
    return f"{screen.notice}\n\n{screen.text}" if screen.notice else screen.text


async def _send_screen(bot: Bot, user_id: int, screen: Screen) -> Message:
    """Keep the image separate from full rules/feedback and their action buttons.

    Photo captions have a smaller limit than text messages. No rule or EV text
    is truncated to fit one. An unavailable image never prevents text practice.
    """
    if screen.cards is not None:
        try:
            data = await asyncio.to_thread(render_card_table, screen.cards)
        except (CardRenderingError, ImportError, OSError, ValueError):
            logger.warning("Card rendering failed; using the text practice screen", exc_info=True)
        else:
            try:
                await bot.send_photo(user_id, BufferedInputFile(data, filename="practice-cards.png"))
            except (TelegramBadRequest, TelegramNetworkError, TelegramServerError):
                logger.warning("Card photo could not be delivered; using the text practice screen", exc_info=True)
    return await bot.send_message(user_id, message_text(screen), reply_markup=keyboard(screen))


async def _retire_keyboard(bot: Bot, user_id: int, message: Message) -> None:
    """Best-effort cleanup after replacement; versions still reject old actions."""
    if message.reply_markup is None:
        return
    try:
        await bot.edit_message_reply_markup(chat_id=user_id, message_id=message.message_id, reply_markup=None)
    except (TelegramBadRequest, TelegramNetworkError):
        logger.debug("The previous keyboard could not be retired")


async def _edit_or_send(
    bot: Bot, user_id: int, message: Message, screen: Screen, *, force_new: bool = False,
) -> None:
    if screen.cards is not None or force_new or message.text is None:
        await _send_screen(bot, user_id, screen)
        await _retire_keyboard(bot, user_id, message)
        return
    try:
        await bot.edit_message_text(chat_id=user_id, message_id=message.message_id,
                                    text=message_text(screen), reply_markup=keyboard(screen))
    except TelegramBadRequest as error:
        reason = error.message.casefold()
        if "message is not modified" in reason:
            return
        if any(part in reason for part in ("message to edit not found", "message can't be edited", "message_id_invalid")):
            await _send_screen(bot, user_id, screen)
            await _retire_keyboard(bot, user_id, message)
            return
        raise


def create_dispatcher(service: FoundationService) -> Dispatcher:
    """One shared service/store per process; no framework FSM or memory sessions.

    Per-user transport locks serialize rendering too, so older screens cannot
    overwrite a later accepted action while Telegram requests are in flight.
    Callback acknowledgements happen before waiting for that lock.
    """
    dispatcher = Dispatcher(disable_fsm=True)
    router = Router(name="foundation")
    presentation_locks = KeyedLocks()

    @router.message()
    async def on_message(message: Message, bot: Bot) -> None:
        if message.chat.type != "private":
            await message.answer(service.texts.text("private_only"))
            return
        if message.from_user is None or message.chat.id != message.from_user.id:
            return
        user_id = message.from_user.id
        async with presentation_locks.hold(user_id):
            try:
                text = message.text or ""
                if text.startswith("/"):
                    command = text.split(" ", 1)[0].split("@", 1)[0].lstrip("/").lower()
                    if command not in {"start", "menu", "settings", "cancel", "help", "practice"}:
                        command = "help"
                    screen = await service.command(user_id, command)
                else:
                    screen = await service.text(user_id, text)
                await _send_screen(bot, user_id, screen)
            except StorageError:
                logger.exception("User settings could not be loaded or saved")
                await bot.send_message(user_id, service.texts.text("storage_error"))

    @router.callback_query()
    async def on_callback(query: CallbackQuery, bot: Bot) -> None:
        if (not isinstance(query.message, Message) or query.message.chat.type != "private"
                or query.message.chat.id != query.from_user.id):
            await query.answer(service.texts.text("private_only"), show_alert=True)
            return
        await query.answer()
        user_id = query.from_user.id
        async with presentation_locks.hold(user_id):
            try:
                screen = await service.callback(user_id, query.data or "")
                force_new = screen.notice in (service.texts.text("stale"), service.texts.text("invalid_button"))
                await _edit_or_send(bot, user_id, query.message, screen, force_new=force_new)
            except StorageError:
                logger.exception("User settings could not be loaded or saved")
                await bot.send_message(user_id, service.texts.text("storage_error"))

    dispatcher.include_router(router)
    return dispatcher


async def run_bot(token: str, service: FoundationService) -> None:
    """Run long polling, preserving pending updates and closing HTTP resources."""
    async with Bot(token=token) as bot:
        await bot.set_my_commands([
            BotCommand(command="menu", description="Main menu"),
            BotCommand(command="practice", description="Start or resume decision practice"),
            BotCommand(command="settings", description="Saved table rules"),
            BotCommand(command="cancel", description="Leave a settings edit"),
            BotCommand(command="help", description="Help"),
        ])
        await bot.delete_webhook(drop_pending_updates=False)
        dispatcher = create_dispatcher(service)
        try:
            await dispatcher.start_polling(bot, allowed_updates=dispatcher.resolve_used_update_types(),
                                           close_bot_session=False)
        finally:
            await dispatcher.storage.close()
