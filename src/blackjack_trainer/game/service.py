"""Session/request boundary for CLI and future asynchronous Telegram adapters."""

from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal
from random import Random
from threading import RLock
from typing import Protocol

from blackjack_trainer.game.engine import GameEngine
from blackjack_trainer.game.models import (
    GAME_DEFAULT_ECONOMY,
    GAME_DEFAULT_RULES,
    GameAction,
    GameEconomy,
    GameView,
    Transaction,
)
from blackjack_trainer.game.shoe import FiniteShoe
from blackjack_trainer.rules import RuleSet


class GameStore(Protocol):
    """Storage boundary; a durable adapter must also preserve shoe/RNG state."""

    def get(self, session_id: str) -> GameEngine: ...

    def save(self, game: GameEngine) -> None: ...


class MemoryGameStore:
    def __init__(self) -> None:
        self._games: dict[str, GameEngine] = {}

    def get(self, session_id: str) -> GameEngine:
        try:
            return self._games[session_id]
        except KeyError:
            raise KeyError("Unknown game session") from None

    def save(self, game: GameEngine) -> None:
        self._games[game.session_id] = game


class StaleGameRequest(ValueError):
    """A button/action references a prior round or version of the game."""


class GameService:
    """Keep users isolated, serialize each session, and return safe public views.

    The version and round ID from a GameView must accompany actions. After one
    action succeeds, duplicate/stale requests fail without drawing or charging.
    A Telegram adapter can map its user IDs to these session IDs. These locks
    protect one service process; distributed deployments need equivalent atomic
    operations in their durable store. No Telegram objects or I/O are used here.
    """

    def __init__(self, store: GameStore | None = None) -> None:
        self._store = store if store is not None else MemoryGameStore()
        self._guard = RLock()
        self._locks: dict[str, RLock] = {}

    def start_session(
        self,
        rules: RuleSet = GAME_DEFAULT_RULES,
        *,
        economy: GameEconomy = GAME_DEFAULT_ECONOMY,
        rng: Random | None = None,
        shoe: FiniteShoe | None = None,
        base_hands: int = 1,
        initial_bankroll: Decimal | None = None,
    ) -> GameView:
        game = GameEngine(
            rules,
            economy,
            rng=rng,
            shoe=shoe,
            base_hands=base_hands,
            initial_bankroll=initial_bankroll,
        )
        with self._guard:
            self._locks[game.session_id] = RLock()
            self._store.save(game)
        return game.view()

    @contextmanager
    def _session(self, session_id: str) -> Iterator[GameEngine]:
        with self._guard:
            lock = self._locks.get(session_id)
            if lock is None:
                self._store.get(session_id)
                lock = self._locks.setdefault(session_id, RLock())
        with lock:
            yield self._store.get(session_id)

    def get_view(self, session_id: str) -> GameView:
        with self._session(session_id) as game:
            return game.view()

    def start_round(self, session_id: str, *, expected_version: int) -> GameView:
        with self._session(session_id) as game:
            if expected_version != game.version:
                raise StaleGameRequest("The game has changed; refresh its view")
            game.start_round()
            self._store.save(game)
            return game.view()

    def refill_bankroll(self, session_id: str, *, expected_version: int) -> GameView:
        """Explicit version-guarded refill; repeated requests cannot add money twice."""
        with self._session(session_id) as game:
            if expected_version != game.version:
                raise StaleGameRequest("The game has changed; refresh its view")
            game.refill_bankroll()
            self._store.save(game)
            return game.view()

    def set_base_hands(
        self, session_id: str, base_hands: int, *, expected_version: int
    ) -> GameView:
        """Select 1–3 betting positions between rounds, with stale-request checks."""
        with self._session(session_id) as game:
            if expected_version != game.version:
                raise StaleGameRequest("The game has changed; refresh its view")
            game.set_base_hands(base_hands)
            self._store.save(game)
            return game.view()

    def submit_action(
        self,
        session_id: str,
        round_id: str,
        expected_version: int,
        action: GameAction,
    ) -> GameView:
        with self._session(session_id) as game:
            if round_id != game.round_id or expected_version != game.version:
                raise StaleGameRequest("This action is stale or already processed")
            game.act(action)
            self._store.save(game)
            return game.view()

    def get_transactions(self, session_id: str) -> tuple[Transaction, ...]:
        with self._session(session_id) as game:
            return tuple(game.transactions)
