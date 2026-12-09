"""Foundation navigation/settings application logic, with no Telegram imports."""

import logging
from dataclasses import replace
from enum import StrEnum

from blackjack_trainer.practice.async_service import (
    AsyncEvaluator,
    CachedEvaluator,
    EvaluationError,
    PracticeSessions,
)
from blackjack_trainer.practice.generator import GenerationMode
from blackjack_trainer.settings import (
    GAME_RULE_OPTIONS,
    RuleOption,
    format_rule_value,
    update_rule,
)
from blackjack_trainer.storage.cache import EstimationCache
from blackjack_trainer.storage.json_store import JsonUserStore, StaleUserRevision
from blackjack_trainer.storage.models import NavigationState, UserDocument, UserSettings
from blackjack_trainer.telegram.callbacks import BotCallback
from blackjack_trainer.telegram.game_service import GameInputError, apply_game_callback
from blackjack_trainer.telegram.game_view import render_game
from blackjack_trainer.telegram.practice_view import render_practice
from blackjack_trainer.telegram.screens import Button, Screen
from blackjack_trainer.telegram.texts import TextCatalog

PAGE_SIZE = 6
logger = logging.getLogger(__name__)


class FoundationService:
    """JSON is authoritative; accepted navigation/settings actions advance revision."""

    def __init__(
        self,
        store: JsonUserStore,
        texts: TextCatalog | None = None,
        *,
        evaluator: AsyncEvaluator | None = None,
    ) -> None:
        self.store = store
        self.texts = texts if texts is not None else TextCatalog()
        self.practice = PracticeSessions(
            evaluator
            if evaluator is not None
            else CachedEvaluator(
                EstimationCache(store.directory.parent / "cache" / "estimations.sqlite3")
            )
        )

    def _label(self, option: RuleOption) -> str:
        return self.texts.text(f"rule_{option.field}", fallback=option.label)

    def _value(self, document: UserDocument, option: RuleOption) -> str:
        value = getattr(document.settings.rules, option.field)
        if isinstance(value, bool):
            return self.texts.text("yes" if value else "no")
        if isinstance(value, StrEnum):
            return self.texts.text(
                f"value_{value.value}",
                fallback=self.texts.text("none") if value.value == "none" else str(value),
            )
        if option.field == "double_totals" and value == tuple(range(4, 22)):
            return self.texts.text("any")
        if option.field == "double_totals" and not value:
            return self.texts.text("none")
        return format_rule_value(document.settings.rules, option)

    @staticmethod
    def _choices(option: RuleOption) -> tuple[str, ...]:
        if option.kind == "boolean":
            return ("yes", "no")
        if option.kind == "choice":
            return tuple(choice.value for choice in option.choices)
        if option.field == "number_of_decks":
            return ("1", "2", "4", "6", "8")
        if option.field == "max_split_hands":
            return ("1", "2", "3", "4")
        if option.kind == "ratio":
            return ("3:2", "6:5")
        return ("any", "9,10,11", "10,11", "11", "none")

    def render(
        self,
        document: UserDocument,
        *,
        notice: str | None = None,
        show_practice_rules: bool = False,
    ) -> Screen:
        t = self.texts.text

        def button(label: str, action: str, argument: str = "") -> Button:
            return Button(label, BotCallback(document.revision, action, argument).encode())

        menu_button = button(t("main_menu"), "menu")
        state = document.state
        if state.screen in ("practice", "practice_setup"):
            return render_practice(
                document, self.texts, notice=notice, show_rules=show_practice_rules
            )
        if state.screen in ("game", "game_setup"):
            return render_game(document, self.texts, notice=notice)
        if state.screen == "menu":
            return Screen(
                f"{t('menu_title')}\n\n{t('menu_body')}",
                (
                    (
                        button(t("practice"), "mode", "practice"),
                        button(t("game"), "mode", "game"),
                    ),
                    (
                        button(t("tables"), "mode", "tables"),
                        button(t("settings"), "settings", "0"),
                    ),
                ),
                notice,
            )
        if state.screen == "settings":
            pages = (len(GAME_RULE_OPTIONS) + PAGE_SIZE - 1) // PAGE_SIZE
            rows = [
                (
                    button(
                        f"{self._label(option)}: {self._value(document, option)}",
                        "field",
                        str(index),
                    ),
                )
                for index, option in enumerate(GAME_RULE_OPTIONS)
                if state.page * PAGE_SIZE <= index < (state.page + 1) * PAGE_SIZE
            ]
            navigation = []
            if state.page:
                navigation.append(button(t("previous"), "settings", str(state.page - 1)))
            if state.page + 1 < pages:
                navigation.append(button(t("next"), "settings", str(state.page + 1)))
            if navigation:
                rows.append(tuple(navigation))
            rows.append((button(t("reset"), "reset"), menu_button))
            text = (
                f"{t('settings_title', page=state.page + 1, pages=pages)}\n\n{t('settings_body')}"
            )
            return Screen(text, tuple(rows), notice)
        if state.screen == "edit":
            index = next(
                i for i, option in enumerate(GAME_RULE_OPTIONS) if option.field == state.editing
            )
            option = GAME_RULE_OPTIONS[index]
            choices = self._choices(option)
            choices_buttons = []
            for position, value in enumerate(choices):
                label = (
                    t(value)
                    if value in {"yes", "no", "any", "none"}
                    else t(f"value_{value}", fallback=value)
                )
                choices_buttons.append(button(label, "value", f"{index},{position}"))
            width = 1 if option.kind == "choice" else 2
            rows = [
                tuple(choices_buttons[start : start + width])
                for start in range(0, len(choices_buttons), width)
            ]
            rows.append((button(t("back"), "settings", str(state.page)), menu_button))
            hint = t(f"hint_{option.field}", fallback=option.hint)
            text = "\n\n".join(
                part
                for part in (
                    t("edit_title", label=self._label(option)),
                    t("current", value=self._value(document, option)),
                    hint,
                    t("enter_value"),
                )
                if part
            )
            return Screen(text, tuple(rows), notice)
        if state.screen == "help":
            return Screen(f"{t('help_title')}\n\n{t('help_body')}", ((menu_button,),), notice)
        return Screen(
            f"{t(state.screen)}\n\n{t(f'{state.screen}_soon')}\n\n{t('mode_rules')}",
            ((button(t("settings"), "settings", "0"), menu_button),),
            notice,
        )

    async def command(self, user_id: int, command: str) -> Screen:
        name = command.lstrip("/").split("@", 1)[0].split(" ", 1)[0].lower()
        screen = (
            "settings"
            if name == "settings"
            else "help"
            if name == "help"
            else "practice"
            if name == "practice"
            else "game"
            if name == "game"
            else "menu"
        )
        document = await self.store.update(
            user_id, lambda old: replace(old, state=NavigationState(screen=screen))
        )
        return self.render(document)

    @staticmethod
    def _index(value: str, length: int) -> int:
        if (
            not value.isascii()
            or not value.isdecimal()
            or len(value) > 3
            or not 0 <= int(value) < length
        ):
            raise ValueError("Invalid selection")
        return int(value)

    def _apply_callback(self, document: UserDocument, action: BotCallback) -> UserDocument:
        if action.action == "menu":
            return replace(document, state=NavigationState())
        if action.action == "settings":
            pages = (len(GAME_RULE_OPTIONS) + PAGE_SIZE - 1) // PAGE_SIZE
            return replace(
                document,
                state=NavigationState("settings", self._index(action.argument, pages)),
            )
        if action.action == "field":
            index = self._index(action.argument, len(GAME_RULE_OPTIONS))
            return replace(
                document,
                state=NavigationState("edit", index // PAGE_SIZE, GAME_RULE_OPTIONS[index].field),
            )
        if action.action == "value":
            pieces = action.argument.split(",")
            if len(pieces) != 2:
                raise ValueError("Invalid selection")
            index = self._index(pieces[0], len(GAME_RULE_OPTIONS))
            option = GAME_RULE_OPTIONS[index]
            if document.state.editing != option.field:
                raise ValueError("This setting is not being edited")
            choices = self._choices(option)
            value = choices[self._index(pieces[1], len(choices))]
            return self._set_rule(document, option.field, value)
        if action.action == "reset":
            return replace(document, settings=UserSettings(), state=NavigationState("settings"))
        if action.action == "mode" and action.argument in {
            "practice",
            "game",
            "tables",
        }:
            return replace(document, state=NavigationState(action.argument))
        raise ValueError("Invalid selection")

    @staticmethod
    def _set_rule(document: UserDocument, field: str, value: str) -> UserDocument:
        rules = update_rule(document.settings.rules, field, value, options=GAME_RULE_OPTIONS)
        return replace(
            document,
            settings=replace(document.settings, rules=rules),
            state=NavigationState("settings", document.state.page),
        )

    async def callback(self, user_id: int, data: str) -> Screen:
        try:
            action = BotCallback.decode(data)
            if action.action.startswith("practice_"):
                return await self._practice_callback(user_id, action)
            if action.action.startswith("game_"):
                return await self._game_callback(user_id, action)
            document = await self.store.update(
                user_id,
                lambda old: self._apply_callback(old, action),
                expected_revision=action.revision,
            )
            notice = (
                self.texts.text("saved")
                if action.action == "value"
                else (self.texts.text("reset_done") if action.action == "reset" else None)
            )
            return self.render(document, notice=notice)
        except StaleUserRevision:
            return self.render(await self.store.get(user_id), notice=self.texts.text("stale"))
        except GameInputError as error:
            return self.render(
                await self.store.get(user_id), notice=self.texts.text(error.text_key)
            )
        except EvaluationError:
            logger.exception("Practice estimation failed")
            return self.render(
                await self.store.get(user_id),
                notice=self.texts.text("practice_calculation_error"),
            )
        except (ValueError, TypeError):
            return self.render(
                await self.store.get(user_id), notice=self.texts.text("invalid_button")
            )

    async def _game_callback(self, user_id: int, action: BotCallback) -> Screen:
        document = await self.store.get(user_id)
        if document.revision != action.revision:
            raise StaleUserRevision("The saved screen has changed")
        if action.action in ("game_table_page", "game_results_page"):
            if document.game is None or document.state.screen != "game":
                raise ValueError("No game table")
            if (
                not action.argument.isascii()
                or not action.argument.isdecimal()
                or len(action.argument) > 5
            ):
                raise ValueError("Invalid page")
            page = int(action.argument)
            if action.action == "game_results_page" and not document.game.view().results:
                raise ValueError("No game results")
            if page > max(0, (len(document.game.view().hands) - 1) // 12):
                raise ValueError("Invalid page")
            return render_game(
                document,
                self.texts,
                table_page=page if action.action == "game_table_page" else None,
                results_page=page if action.action == "game_results_page" else None,
                target="table" if action.action == "game_table_page" else "results",
            )
        transition = action.action in ("game_round", "game_action")
        previous = document.game.view() if transition and document.game is not None else None
        document = await self.store.update(
            user_id,
            lambda old: apply_game_callback(old, action),
            expected_revision=action.revision,
        )
        return render_game(
            document,
            self.texts,
            previous=previous,
            round_start=action.action == "game_round",
            target="results" if action.action == "game_hands" else "both",
            action=action.argument if action.action == "game_action" else None,
        )

    async def _practice_callback(self, user_id: int, action: BotCallback) -> Screen:
        document = await self.store.get(user_id)
        if document.revision != action.revision:
            raise StaleUserRevision("The saved screen has changed")
        if action.action == "practice_setup":
            document = await self.store.update(
                user_id,
                lambda old: replace(old, state=NavigationState("practice_setup")),
                expected_revision=action.revision,
            )
            return self.render(document)
        if action.action == "practice_resume":
            if document.practice is None:
                raise ValueError("No saved practice session")
            document = await self.store.update(
                user_id,
                lambda old: replace(old, state=NavigationState("practice")),
                expected_revision=action.revision,
            )
            return self.render(document)
        if action.action == "practice_start":
            if document.state.screen not in ("practice", "practice_setup"):
                raise ValueError("Open practice first")
            if document.practice is not None and document.state.screen != "practice_setup":
                raise ValueError("Choose a new session explicitly")
            snapshot = await self.practice.start(
                document.settings.rules, GenerationMode(action.argument)
            )
        else:
            if document.state.screen != "practice" or document.practice is None:
                raise ValueError("No active practice question")
            if action.action == "practice_next":
                snapshot = await self.practice.next(document.practice)
            elif action.action == "practice_answer":
                snapshot = await self.practice.answer(document.practice, action.argument)
            else:
                raise ValueError("Invalid practice action")
            if snapshot is document.practice:
                return self.render(document)
        document = await self.store.update(
            user_id,
            lambda old: replace(old, practice=snapshot, state=NavigationState("practice")),
            expected_revision=action.revision,
        )
        return self.render(document, show_practice_rules=action.action == "practice_start")

    async def aclose(self) -> None:
        await self.practice.evaluator.aclose()

    async def text(self, user_id: int, value: str) -> Screen:
        document = await self.store.get(user_id)
        if document.state.screen == "game" and document.game is not None:
            view = document.game.view()
            command = value.strip().casefold()
            action = None
            if command in view.legal_actions:
                action = BotCallback(document.revision, "game_action", command)
            elif command in ("deal", "next"):
                action = BotCallback(document.revision, "game_round")
            elif command == "refill":
                action = BotCallback(document.revision, "game_refill")
            elif command.split()[:1] == ["hands"]:
                parts = command.split()
                if len(parts) == 2:
                    action = BotCallback(document.revision, "game_hands", parts[1])
            if action is not None:
                return await self.callback(user_id, action.encode())
            return self.render(document, notice=self.texts.text("game_use_buttons"))
        if document.state.screen == "practice" and document.practice is not None:
            practice = document.practice
            action = value.strip().casefold()
            if practice.feedback is None and action in practice.exercise.legal_actions:
                return await self.callback(
                    user_id,
                    BotCallback(document.revision, "practice_answer", action).encode(),
                )
            return self.render(document, notice=self.texts.text("practice_use_buttons"))
        if document.state.editing is None:
            return self.render(document, notice=self.texts.text("use_buttons"))
        if len(value) > 256:
            return self.render(
                document,
                notice=self.texts.text("invalid_value", reason="Value is too long"),
            )
        try:
            updated = await self.store.update(
                user_id,
                lambda old: self._set_rule(old, document.state.editing, value),
                expected_revision=document.revision,
            )
            return self.render(updated, notice=self.texts.text("saved"))
        except StaleUserRevision:
            return self.render(await self.store.get(user_id), notice=self.texts.text("stale"))
        except (ValueError, TypeError) as error:
            return self.render(document, notice=self.texts.text("invalid_value", reason=str(error)))
