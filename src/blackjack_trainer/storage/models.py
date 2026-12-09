"""Versioned data-only user documents and explicit JSON rule codecs."""

from dataclasses import dataclass, fields, replace
from decimal import Decimal
from fractions import Fraction
from typing import Literal

from blackjack_trainer.game.models import GAME_DEFAULT_ECONOMY
from blackjack_trainer.game.state import GameSnapshot, game_from_json, game_to_json
from blackjack_trainer.practice.generator import GenerationMode, GeneratorSnapshot
from blackjack_trainer.practice.models import (
    Exercise,
    Feedback,
    HandCategory,
    SessionStats,
    Situation,
)
from blackjack_trainer.practice.state import PracticeSnapshot
from blackjack_trainer.rules import (
    DEFAULT_RULES,
    DealerBlackjackLoss,
    DealerProcedure,
    RuleSet,
    SurrenderRule,
)
from blackjack_trainer.settings import GAME_RULE_OPTIONS

type JSONValue = None | bool | int | float | str | list[JSONValue] | dict[str, JSONValue]
type ScreenName = Literal[
    "menu",
    "settings",
    "edit",
    "help",
    "practice",
    "practice_setup",
    "game",
    "game_setup",
    "tables",
]
USER_SCHEMA_VERSION = 5
BOT_DEFAULT_RULES = replace(DEFAULT_RULES, insurance_allowed=False, even_money_allowed=False)
_SCREENS = {
    "menu",
    "settings",
    "edit",
    "help",
    "practice",
    "practice_setup",
    "game",
    "game_setup",
    "tables",
}


def validate_user_id(user_id: int) -> None:
    if type(user_id) is not int or user_id < 1:
        raise ValueError("User ID must be a positive integer")


def _validate_bankroll(value: Decimal) -> None:
    if not isinstance(value, Decimal):
        raise TypeError("Profile bankroll must be a Decimal")
    try:
        if (
            not value.is_finite()
            or value < 0
            or value != value.quantize(GAME_DEFAULT_ECONOMY.currency_unit)
        ):
            raise ValueError("Profile bankroll must be finite, non-negative whole cents")
    except ArithmeticError as error:
        raise ValueError("Invalid profile bankroll") from error


def _bankroll_from_json(data: object) -> Decimal:
    if not isinstance(data, str) or len(data) > 40:
        raise ValueError("Profile bankroll must be a decimal string")
    try:
        value = Decimal(data)
    except ArithmeticError as error:
        raise ValueError("Invalid profile bankroll") from error
    _validate_bankroll(value)
    return value


@dataclass(frozen=True, slots=True)
class UserSettings:
    rules: RuleSet = BOT_DEFAULT_RULES
    language: str = "en"

    def __post_init__(self) -> None:
        if not isinstance(self.rules, RuleSet):
            raise TypeError("rules must be a RuleSet")
        if self.language != "en":
            raise ValueError("Only English is available")
        if self.rules.insurance_allowed or self.rules.even_money_allowed:
            raise ValueError("Insurance and even money are disabled in the bot")


@dataclass(frozen=True, slots=True)
class NavigationState:
    screen: ScreenName = "menu"
    page: int = 0
    editing: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.screen, str) or self.screen not in _SCREENS:
            raise ValueError("Unknown screen")
        if type(self.page) is not int or not 0 <= self.page <= (len(GAME_RULE_OPTIONS) - 1) // 6:
            raise ValueError("Invalid settings page")
        if self.editing is not None and (
            not isinstance(self.editing, str)
            or self.editing not in {option.field for option in GAME_RULE_OPTIONS}
        ):
            raise ValueError("Unknown pending setting")
        if (self.screen == "edit") != (self.editing is not None):
            raise ValueError("The edit screen requires exactly one pending setting")


@dataclass(frozen=True, slots=True)
class GameMessageState:
    """Last delivered game-message IDs; contains no Telegram or engine objects.

    The context describes the delivered table, which may briefly precede the
    current business state while a newly committed round is being displayed.
    """

    session_id: str | None = None
    round_id: str | None = None
    table_message_id: int | None = None
    results_message_id: int | None = None
    setup_message_id: int | None = None

    def __post_init__(self) -> None:
        for value in (self.session_id, self.round_id):
            if value is not None and (
                not isinstance(value, str)
                or len(value) != 32
                or any(character not in "0123456789abcdef" for character in value)
            ):
                raise ValueError("Invalid game message context")
        for value in (self.table_message_id, self.results_message_id, self.setup_message_id):
            if value is not None and (type(value) is not int or value < 1):
                raise ValueError("Game message IDs must be positive integers")
        if self.session_id is None and (
            self.round_id is not None or self.table_message_id is not None
        ):
            raise ValueError("A game table or round requires a session context")
        if self.results_message_id is not None and self.round_id is None:
            raise ValueError("Game results require a round context")
        if self.table_message_id is not None and self.table_message_id == self.results_message_id:
            raise ValueError("Game table and results must use separate messages")


@dataclass(frozen=True, slots=True)
class UserDocument:
    user_id: int
    revision: int = 0
    settings: UserSettings = UserSettings()
    state: NavigationState = NavigationState()
    practice: PracticeSnapshot | None = None
    game: GameSnapshot | None = None
    game_messages: GameMessageState = GameMessageState()
    bankroll: Decimal = GAME_DEFAULT_ECONOMY.starting_bankroll

    def __post_init__(self) -> None:
        validate_user_id(self.user_id)
        if type(self.revision) is not int or self.revision < 0:
            raise ValueError("Invalid user document revision")
        if not isinstance(self.settings, UserSettings) or not isinstance(
            self.state, NavigationState
        ):
            raise TypeError("Invalid user settings or navigation state")
        if self.practice is not None and not isinstance(self.practice, PracticeSnapshot):
            raise TypeError("Invalid practice snapshot")
        if self.game is not None and not isinstance(self.game, GameSnapshot):
            raise TypeError("Invalid game snapshot")
        if not isinstance(self.game_messages, GameMessageState):
            raise TypeError("Invalid game message state")
        _validate_bankroll(self.bankroll)
        if self.game is not None and self.game.restore().bankroll != self.bankroll:
            raise ValueError("Profile bankroll does not match the saved game")


def rules_to_json(rules: RuleSet) -> dict[str, JSONValue]:
    """Keep exact ratios and stable enum values; never pickle Python objects."""
    result: dict[str, JSONValue] = {}
    for field in fields(rules):
        value = getattr(rules, field.name)
        if isinstance(value, Fraction):
            result[field.name] = {
                "numerator": value.numerator,
                "denominator": value.denominator,
            }
        elif isinstance(value, tuple):
            result[field.name] = list(value)
        elif isinstance(value, (DealerProcedure, DealerBlackjackLoss, SurrenderRule)):
            result[field.name] = value.value
        else:
            result[field.name] = value
    return result


def rules_from_json(data: object) -> RuleSet:
    if not isinstance(data, dict) or set(data) != {field.name for field in fields(RuleSet)}:
        raise ValueError("Invalid rule fields")
    values = dict(data)
    for name in ("blackjack_payout", "insurance_payout"):
        ratio = values[name]
        if (
            not isinstance(ratio, dict)
            or set(ratio) != {"numerator", "denominator"}
            or any(type(ratio[key]) is not int for key in ratio)
        ):
            raise ValueError("Invalid payout ratio")
        values[name] = Fraction(ratio["numerator"], ratio["denominator"])
    for name, enum in (
        ("dealer_procedure", DealerProcedure),
        ("dealer_blackjack_loss", DealerBlackjackLoss),
        ("surrender", SurrenderRule),
    ):
        values[name] = enum(values[name])
    if not isinstance(values["double_totals"], list):
        raise ValueError("Invalid doubling totals")
    values["double_totals"] = tuple(values["double_totals"])
    return RuleSet(**values)


def user_to_json(document: UserDocument) -> dict[str, JSONValue]:
    return {
        "schema_version": USER_SCHEMA_VERSION,
        "user_id": document.user_id,
        "revision": document.revision,
        "settings": {
            "rules": rules_to_json(document.settings.rules),
            "language": document.settings.language,
        },
        "state": {
            "screen": document.state.screen,
            "page": document.state.page,
            "editing": document.state.editing,
        },
        "practice": practice_to_json(document.practice),
        "game": game_to_json(document.game),
        "game_messages": game_messages_to_json(document.game_messages),
        "bankroll": str(document.bankroll),
    }


def user_from_json(data: object, *, expected_user_id: int) -> UserDocument:
    if not isinstance(data, dict):
        raise ValueError("Invalid user document fields")
    version = data.get("schema_version")
    if type(version) is not int or version not in (1, 2, 3, 4, USER_SCHEMA_VERSION):
        raise ValueError("Unsupported user document schema")
    expected_fields = {"schema_version", "user_id", "revision", "settings", "state"}
    if version >= 2:
        expected_fields.add("practice")
    if version >= 3:
        expected_fields.add("game")
    if version >= 4:
        expected_fields.add("game_messages")
    if version >= 5:
        expected_fields.add("bankroll")
    if set(data) != expected_fields:
        raise ValueError("Invalid user document fields")
    if data["user_id"] != expected_user_id:
        raise ValueError("User document belongs to another user")
    settings, state = data["settings"], data["state"]
    if not isinstance(settings, dict) or set(settings) != {"rules", "language"}:
        raise ValueError("Invalid settings fields")
    if not isinstance(state, dict) or set(state) != {"screen", "page", "editing"}:
        raise ValueError("Invalid navigation fields")
    game = game_from_json(data.get("game"))
    if version >= 5:
        bankroll = _bankroll_from_json(data["bankroll"])
    else:
        bankroll = (
            game.restore().bankroll
            if game is not None
            else GAME_DEFAULT_ECONOMY.starting_bankroll
        )
    return UserDocument(
        data["user_id"],
        data["revision"],
        UserSettings(rules_from_json(settings["rules"]), settings["language"]),
        NavigationState(**state),
        practice_from_json(data.get("practice")),
        game,
        game_messages_from_json(data["game_messages"]) if version >= 4 else GameMessageState(),
        bankroll,
    )


def game_messages_to_json(messages: GameMessageState) -> dict[str, JSONValue]:
    """Encode only singular Telegram message IDs and their game context."""
    return {
        "session_id": messages.session_id,
        "round_id": messages.round_id,
        "table_message_id": messages.table_message_id,
        "results_message_id": messages.results_message_id,
        "setup_message_id": messages.setup_message_id,
    }


def game_messages_from_json(data: object) -> GameMessageState:
    """Reject malformed receipts without replacing the saved game or settings."""
    keys = {"session_id", "round_id", "table_message_id", "results_message_id", "setup_message_id"}
    if not isinstance(data, dict) or set(data) != keys:
        raise ValueError("Invalid game message state fields")
    return GameMessageState(**data)


def practice_to_json(snapshot: PracticeSnapshot | None) -> JSONValue:
    """Save session state and revealed feedback; reusable solutions live in SQL."""
    if snapshot is None:
        return None
    generator = snapshot.generator
    exercise = snapshot.exercise
    feedback = snapshot.feedback
    return {
        "session_id": snapshot.session_id,
        "rules": rules_to_json(snapshot.rules),
        "generator": {
            "mode": generator.mode.value,
            "random_state": [
                generator.random_state[0],
                list(generator.random_state[1]),
                generator.random_state[2],
            ],
            "categories": [category.value for category in generator.categories],
        },
        "exercise": {
            "exercise_id": exercise.exercise_id,
            "player_hand": list(exercise.situation.player_hand),
            "dealer_upcard": exercise.situation.dealer_upcard,
            "legal_actions": list(exercise.legal_actions),
        },
        "feedback": None
        if feedback is None
        else {
            "exercise_id": feedback.exercise_id,
            "selected_action": feedback.selected_action,
            "best_actions": list(feedback.best_actions),
            "is_correct": feedback.is_correct,
            "selected_ev": feedback.selected_ev,
            "best_ev": feedback.best_ev,
            "ev_loss": feedback.ev_loss,
            "action_evs": [[action, value] for action, value in feedback.action_evs],
        },
        "stats": {
            "answered": snapshot.stats.answered,
            "correct": snapshot.stats.correct,
            "total_ev_loss": snapshot.stats.total_ev_loss,
        },
    }


def _object_fields(data: object, keys: set[str]) -> dict[str, object]:
    if not isinstance(data, dict) or set(data) != keys:
        raise ValueError("Invalid practice snapshot fields")
    return data


def _array(data: object) -> list[object]:
    if not isinstance(data, list):
        raise ValueError("Invalid practice snapshot array")
    return data


def practice_from_json(data: object) -> PracticeSnapshot | None:
    if data is None:
        return None
    value = _object_fields(
        data, {"session_id", "rules", "generator", "exercise", "feedback", "stats"}
    )
    rules = rules_from_json(value["rules"])
    generator = _object_fields(value["generator"], {"mode", "random_state", "categories"})
    random_state = _array(generator["random_state"])
    if len(random_state) != 3:
        raise ValueError("Invalid saved random state")
    saved_generator = GeneratorSnapshot(
        GenerationMode(generator["mode"]),
        (random_state[0], tuple(_array(random_state[1])), random_state[2]),
        tuple(HandCategory(category) for category in _array(generator["categories"])),
    )
    saved_exercise = _object_fields(
        value["exercise"],
        {"exercise_id", "player_hand", "dealer_upcard", "legal_actions"},
    )
    exercise = Exercise(
        saved_exercise["exercise_id"],
        Situation(
            tuple(_array(saved_exercise["player_hand"])),
            saved_exercise["dealer_upcard"],
        ),
        rules,
        tuple(_array(saved_exercise["legal_actions"])),
    )
    feedback = None
    if value["feedback"] is not None:
        saved = _object_fields(
            value["feedback"],
            {
                "exercise_id",
                "selected_action",
                "best_actions",
                "is_correct",
                "selected_ev",
                "best_ev",
                "ev_loss",
                "action_evs",
            },
        )
        feedback = Feedback(
            saved["exercise_id"],
            saved["selected_action"],
            tuple(_array(saved["best_actions"])),
            saved["is_correct"],
            saved["selected_ev"],
            saved["best_ev"],
            saved["ev_loss"],
            tuple(tuple(_array(pair)) for pair in _array(saved["action_evs"])),
        )
    stats = _object_fields(value["stats"], {"answered", "correct", "total_ev_loss"})
    return PracticeSnapshot(
        value["session_id"],
        rules,
        saved_generator,
        exercise,
        feedback,
        SessionStats(**stats),
    )
