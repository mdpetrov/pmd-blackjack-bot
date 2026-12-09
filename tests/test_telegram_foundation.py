"""Foundation flows through persistent controllers and real aiogram dispatch."""

import asyncio
import importlib.util
import io
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from blackjack_trainer.storage.json_store import JsonUserStore
from blackjack_trainer.telegram.service import FoundationService


def all_buttons(screen):
    return [button for row in screen.rows for button in row]


def button_with(screen, text: str):
    return next(
        button for button in all_buttons(screen) if text.casefold() in button.text.casefold()
    )


class FoundationControllerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name) / "users"
        self.store = JsonUserStore(self.directory)
        self.service = FoundationService(self.store)

    async def setting(self, label: str):
        screen = await self.service.command(42, "settings")
        for _ in range(10):
            found = [
                button
                for button in all_buttons(screen)
                if label.casefold() in button.text.casefold()
            ]
            if found:
                return await self.service.callback(42, found[0].data)
            screen = await self.service.callback(42, button_with(screen, "Next").data)
        self.fail(f"Setting not found: {label}")

    async def test_main_menu_opens_modes_without_starting_practice_or_game_implicitly(
        self,
    ) -> None:
        for label in ("Practice", "Game", "tables"):
            screen = await self.service.command(42, "start")
            screen = await self.service.callback(42, button_with(screen, label).data)
            self.assertTrue(screen.text)
            self.assertTrue(any("menu" in button.text.casefold() for button in all_buttons(screen)))
        document = await self.store.get(42)
        self.assertFalse(document.settings.rules.insurance_allowed)
        self.assertFalse(document.settings.rules.even_money_allowed)
        self.assertIsNone(document.game)
        self.assertIsNone(document.practice)
        self.assertEqual(list(self.directory.glob("*.json")), [self.directory / "42.json"])

    async def test_pending_custom_input_survives_service_restart(self) -> None:
        await self.setting("Number of decks")
        self.assertEqual((await self.store.get(42)).state.editing, "number_of_decks")
        restored = FoundationService(JsonUserStore(self.directory))
        screen = await restored.text(42, "8")
        document = await JsonUserStore(self.directory).get(42)
        self.assertEqual(document.settings.rules.number_of_decks, 8)
        self.assertIsNone(document.state.editing)
        self.assertTrue(screen.rows)
        self.assertEqual((await self.store.get(43)).settings.rules.number_of_decks, 6)

    async def test_invalid_input_does_not_replace_settings_or_finish_edit(self) -> None:
        await self.setting("Blackjack payout")
        before = await self.store.get(42)
        invalid = await self.service.text(42, "3:0")
        after = await self.store.get(42)
        self.assertEqual(after.settings, before.settings)
        self.assertEqual(after.state.editing, "blackjack_payout")
        self.assertTrue(invalid.notice or "invalid" in invalid.text.casefold())
        await self.service.text(42, "6:5")
        self.assertEqual(str((await self.store.get(42)).settings.rules.blackjack_payout), "6/5")

    async def test_resplit_dependencies_use_existing_shared_validation(self) -> None:
        await self.setting("Resplit pairs")
        await self.service.text(42, "no")
        rules = (await self.store.get(42)).settings.rules
        self.assertFalse(rules.resplit_pairs)
        self.assertFalse(rules.resplit_aces)
        await self.setting("Resplit aces")
        await self.service.text(42, "yes")
        rules = (await self.store.get(42)).settings.rules
        self.assertTrue(rules.resplit_pairs)
        self.assertTrue(rules.resplit_aces)

    async def test_choice_buttons_save_rule_values_rather_than_display_labels(
        self,
    ) -> None:
        screen = await self.setting("Dealer procedure")
        await self.service.callback(42, button_with(screen, "No hole card").data)
        self.assertEqual(
            (await self.store.get(42)).settings.rules.dealer_procedure.value,
            "no_hole_card",
        )
        screen = await self.setting("Allowed doubling totals")
        await self.service.callback(42, button_with(screen, "9,10,11").data)
        self.assertEqual((await self.store.get(42)).settings.rules.double_totals, (9, 10, 11))

    async def test_concurrent_duplicate_buttons_change_settings_only_once(self) -> None:
        screen = await self.setting("Dealer hits soft 17")
        value = next(button for button in all_buttons(screen) if ":value:" in button.data)
        before = await self.store.get(42)
        replies = await asyncio.gather(
            self.service.callback(42, value.data), self.service.callback(42, value.data)
        )
        after = await self.store.get(42)
        self.assertEqual(after.revision, before.revision + 1)
        self.assertEqual(
            sum(screen.notice == self.service.texts.text("stale") for screen in replies),
            1,
        )

    async def test_cancel_clears_pending_input_and_old_controls_cannot_change_rules(
        self,
    ) -> None:
        edit = await self.setting("Number of decks")
        old = next(button for button in all_buttons(edit) if ":value:" in button.data)
        screen = await self.service.command(42, "cancel")
        self.assertIsNone((await self.store.get(42)).state.editing)
        self.assertTrue(any("Settings" in button.text for button in all_buttons(screen)))
        before = await self.store.get(42)
        stale = await self.service.callback(42, old.data)
        self.assertTrue(stale.notice)
        self.assertEqual((await self.store.get(42)).settings, before.settings)

    async def test_settings_reset_and_callback_lengths(self) -> None:
        await self.setting("Number of decks")
        screen = await self.service.text(42, "2")
        screen = await self.service.callback(42, button_with(screen, "Reset").data)
        self.assertEqual((await self.store.get(42)).settings.rules.number_of_decks, 6)
        for _ in range(3):
            for button in all_buttons(screen):
                self.assertLessEqual(len(button.data.encode("utf-8")), 64)
            next_buttons = [
                button for button in all_buttons(screen) if "next" in button.text.casefold()
            ]
            if not next_buttons:
                break
            screen = await self.service.callback(42, next_buttons[0].data)


AIOGRAM_AVAILABLE = importlib.util.find_spec("aiogram") is not None
if AIOGRAM_AVAILABLE:
    from aiogram import Bot
    from aiogram.client.session.base import BaseSession
    from aiogram.exceptions import (
        TelegramBadRequest,
        TelegramNetworkError,
        TelegramServerError,
    )
    from aiogram.methods import (
        AnswerCallbackQuery,
        EditMessageReplyMarkup,
        EditMessageText,
        GetMe,
        SendMessage,
        SendPhoto,
        SetMyCommands,
    )
    from aiogram.types import (
        CallbackQuery,
        Chat,
        Message,
        MessageEntity,
        PhotoSize,
        Update,
        User,
    )

    class RecordingSession(BaseSession):
        """Telegram transport that records actual method objects without network I/O."""

        def __init__(self) -> None:
            super().__init__()
            self.calls = []
            self.messages = []
            self.fail_next_edit = None
            self.fail_next_photo = None
            self.fail_next_markup = None

        async def close(self) -> None:
            pass

        async def make_request(self, bot, method, timeout=None):
            self.calls.append(method)
            if isinstance(method, (AnswerCallbackQuery, SetMyCommands)):
                return True
            if isinstance(method, GetMe):
                return User(
                    id=bot.id,
                    is_bot=True,
                    first_name="Trainer",
                    username="test_trainer_bot",
                )
            if isinstance(method, SendPhoto):
                if self.fail_next_photo:
                    reason, self.fail_next_photo = self.fail_next_photo, None
                    error_type = {
                        "network": TelegramNetworkError,
                        "server": TelegramServerError,
                    }.get(reason, TelegramBadRequest)
                    raise error_type(method=method, message=reason)
                message = Message(
                    message_id=len(self.messages) + 100,
                    date=datetime.now(UTC),
                    chat=Chat(id=method.chat_id, type="private"),
                    from_user=User(id=bot.id, is_bot=True, first_name="Trainer"),
                    caption=method.caption,
                    reply_markup=method.reply_markup,
                    photo=[
                        PhotoSize(
                            file_id="photo-id",
                            file_unique_id="photo-unique-id",
                            width=1080,
                            height=800,
                        )
                    ],
                )
                self.messages.append(message)
                return message
            if isinstance(method, EditMessageReplyMarkup):
                if self.fail_next_markup:
                    reason, self.fail_next_markup = self.fail_next_markup, None
                    raise TelegramBadRequest(method=method, message=reason)
                previous = next(
                    (
                        message
                        for message in reversed(self.messages)
                        if message.message_id == method.message_id
                    ),
                    None,
                )
                if previous is None:
                    raise TelegramBadRequest(
                        method=method, message="Bad Request: message to edit not found"
                    )
                # This is cleanup of a historical source, not a newly delivered screen.
                # Keep captured historical messages immutable for queued stale-click tests.
                return previous.model_copy(update={"reply_markup": method.reply_markup})
            if isinstance(method, (SendMessage, EditMessageText)):
                if isinstance(method, EditMessageText) and self.fail_next_edit:
                    reason, self.fail_next_edit = self.fail_next_edit, None
                    raise TelegramBadRequest(method=method, message=reason)
                message = Message(
                    message_id=getattr(method, "message_id", None) or len(self.messages) + 100,
                    date=datetime.now(UTC),
                    chat=Chat(id=method.chat_id, type="private"),
                    from_user=User(id=bot.id, is_bot=True, first_name="Trainer"),
                    text=method.text,
                    reply_markup=method.reply_markup,
                )
                self.messages.append(message)
                return message
            raise AssertionError(f"Unexpected Telegram API method: {type(method).__name__}")

        async def stream_content(
            self, url, headers=None, timeout=30, chunk_size=65536, raise_for_status=True
        ):
            yield b""


@unittest.skipUnless(
    AIOGRAM_AVAILABLE,
    "Install the optional telegram dependencies to test aiogram dispatch",
)
class TelegramDispatcherTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        from blackjack_trainer.telegram.app import create_dispatcher

        pacing = patch("blackjack_trainer.telegram.delivery.delivery.interval", 0)
        pacing.start()
        self.addCleanup(pacing.stop)
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name) / "users"
        self.store = JsonUserStore(self.directory)
        self.service = FoundationService(self.store)
        self.dispatcher = create_dispatcher(self.service)
        self.session = RecordingSession()
        self.bot = Bot("123456:ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789", session=self.session)
        self.addAsyncCleanup(self.bot.session.close)
        self.sequence = 0

    async def message(self, text: str, *, user_id=42, group=False):
        self.sequence += 1
        entities = (
            [MessageEntity(type="bot_command", offset=0, length=len(text.split()[0]))]
            if text.startswith("/")
            else None
        )
        message = Message(
            message_id=self.sequence,
            date=datetime.now(UTC),
            chat=Chat(id=-100 if group else user_id, type="group" if group else "private"),
            from_user=User(id=user_id, is_bot=False, first_name="Player"),
            text=text,
            entities=entities,
        )
        await self.dispatcher.feed_update(
            self.bot, Update(update_id=self.sequence, message=message)
        )
        return self.session.messages[-1]

    async def callback(self, data: str, message=None, *, user_id=42):
        self.sequence += 1
        source = self.session.messages[-1] if message is None else message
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

    def button(self, message, text: str):
        return next(
            button
            for row in message.reply_markup.inline_keyboard
            for button in row
            if text.casefold() in button.text.casefold()
        )

    async def test_start_settings_custom_input_are_dispatched_and_saved(self) -> None:
        menu = await self.message("/start")
        self.assertTrue(self.button(menu, "Practice"))
        self.assertTrue(self.button(menu, "Game"))
        calls = await self.callback(self.button(menu, "Settings").callback_data)
        self.assertIsInstance(calls[0], AnswerCallbackQuery)
        settings = self.session.messages[-1]
        await self.callback(self.button(settings, "Number of decks").callback_data)
        await self.message("8")
        self.assertEqual((await self.store.get(42)).settings.rules.number_of_decks, 8)
        self.assertTrue(any(isinstance(method, EditMessageText) for method in self.session.calls))

    async def test_group_messages_and_callbacks_do_not_create_user_state(self) -> None:
        await self.message("/start", group=True)
        self.assertFalse(self.directory.exists() and list(self.directory.glob("*.json")))
        await self.callback("b:0:settings:0", user_id=42)
        self.assertFalse(self.directory.exists() and list(self.directory.glob("*.json")))

    async def test_malformed_callback_is_acknowledged_without_settings_changes(
        self,
    ) -> None:
        await self.message("/start")
        before = await self.store.get(42)
        calls = await self.callback("b:not-a-revision:field:99999")
        self.assertTrue(any(isinstance(call, AnswerCallbackQuery) for call in calls))
        self.assertEqual((await self.store.get(42)).settings, before.settings)

    async def test_callback_for_another_private_chat_is_not_accepted(self) -> None:
        menu = await self.message("/start")
        before = await self.store.get(42)
        await self.callback(self.button(menu, "Settings").callback_data, user_id=43)
        self.assertEqual(await self.store.get(42), before)
        self.assertFalse((self.directory / "43.json").exists())

    async def test_deleted_message_recovers_with_new_controls_after_state_is_saved(
        self,
    ) -> None:
        menu = await self.message("/start")
        self.session.fail_next_edit = "Bad Request: message to edit not found"
        calls = await self.callback(self.button(menu, "Settings").callback_data)
        self.assertTrue(any(isinstance(method, SendMessage) for method in calls))
        self.assertEqual((await self.store.get(42)).state.screen, "settings")
        self.assertTrue(self.button(self.session.messages[-1], "Number of decks"))

    async def test_storage_failure_is_reported_without_replacing_saved_settings(
        self,
    ) -> None:
        menu = await self.message("/start")
        before = (self.directory / "42.json").read_bytes()
        with (
            patch(
                "blackjack_trainer.storage.json_store.os.replace",
                side_effect=OSError("disk failure"),
            ),
            self.assertLogs("blackjack_trainer.telegram.app", level="ERROR"),
        ):
            await self.callback(self.button(menu, "Settings").callback_data)
        self.assertEqual((self.directory / "42.json").read_bytes(), before)
        self.assertIn("could not", self.session.messages[-1].text.casefold())


@unittest.skipUnless(
    AIOGRAM_AVAILABLE, "Install optional telegram dependencies to test bot startup"
)
class BotStartupTests(unittest.TestCase):
    def setUp(self) -> None:
        # Startup tests never inherit real server storage or credentials.
        self.environment = patch.dict(os.environ, {}, clear=True)
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def test_root_help_lists_bot_without_starting_practice(self) -> None:
        from blackjack_trainer.cli import main

        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(["--help"]), 0)
        self.assertIn("bot", output.getvalue())

    def test_check_initializes_only_estimation_database_without_contacting_telegram(
        self,
    ) -> None:
        from blackjack_trainer.cli import main

        with (
            TemporaryDirectory() as temporary,
            patch.dict(
                os.environ,
                {
                    "TELEGRAM_BOT_TOKEN": "123456:example-test-token",
                    "BLACKJACK_USERS_DIR": str(Path(temporary) / "users"),
                    "BLACKJACK_CACHE_DB": str(Path(temporary) / "cache/estimations.sqlite3"),
                },
            ),
        ):
            with patch("blackjack_trainer.telegram.app.run_bot") as network:
                output = io.StringIO()
                with redirect_stdout(output):
                    self.assertEqual(main(["bot", "--check"]), 0)
                network.assert_not_called()
            root = Path(temporary)
            self.assertTrue((root / "cache" / "estimations.sqlite3").exists())
            self.assertFalse(list(root.rglob("*.json")))
            self.assertIn("No Telegram connection made", output.getvalue())

    def test_missing_and_invalid_tokens_have_clean_errors_without_echoing_secrets(
        self,
    ) -> None:
        from blackjack_trainer.cli import main

        for token in ("", "invalid-sensitive-token"):
            with (
                self.subTest(token_present=bool(token)),
                TemporaryDirectory() as temporary,
            ):
                error = io.StringIO()
                with (
                    patch.dict(
                        os.environ,
                        {
                            "TELEGRAM_BOT_TOKEN": token,
                            "BLACKJACK_USERS_DIR": str(Path(temporary) / "users"),
                            "BLACKJACK_CACHE_DB": str(
                                Path(temporary) / "cache/estimations.sqlite3"
                            ),
                        },
                    ),
                    redirect_stderr(error),
                    self.assertRaises(SystemExit) as exit_error,
                ):
                    main(["bot"])
                self.assertEqual(exit_error.exception.code, 2)
                self.assertNotIn("Traceback", error.getvalue())
                if token:
                    self.assertNotIn(token, error.getvalue())


if __name__ == "__main__":
    unittest.main()
