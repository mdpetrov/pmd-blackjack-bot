"""Atomic JSON transforms for finite-shoe games; no live engine cache."""

from dataclasses import replace
from decimal import Decimal

from blackjack_trainer.game.engine import GameEngine
from blackjack_trainer.game.models import GAME_DEFAULT_ECONOMY, Phase
from blackjack_trainer.game.state import GameSnapshot
from blackjack_trainer.rules import RuleSet
from blackjack_trainer.storage.models import NavigationState, UserDocument
from blackjack_trainer.telegram.callbacks import BotCallback


class GameInputError(ValueError):
    """An expected game decision error, translated by the presentation service."""

    def __init__(self, text_key: str) -> None:
        super().__init__(text_key)
        self.text_key = text_key


def new_game(rules: RuleSet, *, initial_bankroll: Decimal | None = None) -> GameEngine:
    """Bound the user-selected finite shoe before allocating its cards."""
    if not 1 <= rules.number_of_decks <= 8:
        raise GameInputError("game_decks_error")
    return GameEngine(rules, initial_bankroll=initial_bankroll)


def apply_game_callback(document: UserDocument, action: BotCallback) -> UserDocument:
    """Run inside JsonUserStore.update so a failed save never keeps mutations."""
    if action.action == "game_setup":
        return replace(document, state=NavigationState("game_setup"))
    if action.action == "game_resume":
        if document.game is None:
            raise ValueError("No saved game")
        return replace(document, state=NavigationState("game"))
    if action.action == "game_refill" and document.game is None:
        if (
            document.state.screen not in ("game", "game_setup")
            or document.bankroll >= GAME_DEFAULT_ECONOMY.base_bet
        ):
            raise ValueError("Refill is not available")
        return replace(document, bankroll=document.bankroll + GAME_DEFAULT_ECONOMY.replenishment)
    if action.action == "game_start":
        if document.state.screen not in ("game", "game_setup"):
            raise ValueError("Open game first")
        if document.game is not None and document.state.screen != "game_setup":
            raise ValueError("Choose a new game explicitly")
        game = new_game(document.settings.rules, initial_bankroll=document.bankroll)
    else:
        if document.state.screen != "game" or document.game is None:
            raise ValueError("No active game")
        game = document.game.restore()
        if action.action == "game_round":
            if (
                game.phase in (Phase.READY, Phase.COMPLETE)
                and game.bankroll < game.economy.base_bet
            ):
                raise GameInputError("game_refill_needed")
            if (
                game.phase in (Phase.READY, Phase.COMPLETE)
                and game.economy.base_bet <= game.bankroll < game.economy.base_bet * game.base_hands
            ):
                raise GameInputError("game_funds_error")
            game.start_round()
        elif action.action == "game_hands":
            if action.argument not in ("1", "2", "3"):
                raise ValueError("Invalid hand count")
            game.set_base_hands(int(action.argument))
        elif action.action == "game_action":
            game.act(action.argument)
        elif action.action == "game_refill":
            game.refill_bankroll()
        else:
            raise ValueError("Invalid game action")
    return replace(
        document,
        game=GameSnapshot.capture(game),
        bankroll=game.bankroll,
        state=NavigationState("game"),
    )
