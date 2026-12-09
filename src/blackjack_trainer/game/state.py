"""Private, immutable JSON snapshots for resumable finite-shoe games.

Snapshots are persistence data, not public views: they contain the dealer's
hole card and future shoe order. Only ``view()`` may be sent to a player.
"""

from __future__ import annotations

import json
import math
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from random import Random
from typing import TYPE_CHECKING

from blackjack_trainer.cards import RANKS, CardValue, hand_state
from blackjack_trainer.game.engine import GameEngine, _Hand
from blackjack_trainer.game.models import (
    DealerEvent,
    GameEconomy,
    GameView,
    HandResult,
    Phase,
    Transaction,
)
from blackjack_trainer.game.shoe import FiniteShoe
from blackjack_trainer.rules import DealerProcedure, SurrenderRule

if TYPE_CHECKING:
    from blackjack_trainer.storage.models import JSONValue


def _object(data: object, keys: set[str]) -> dict:
    if not isinstance(data, dict) or set(data) != keys:
        raise ValueError("Invalid saved game fields")
    return data


def _array(data: object) -> list:
    if not isinstance(data, list):
        raise ValueError("Invalid saved game array")
    return data


def _integer(data: object, minimum: int = 0, maximum: int | None = None) -> int:
    if type(data) is not int or data < minimum or (maximum is not None and data > maximum):
        raise ValueError("Invalid saved game integer")
    return data


def _boolean(data: object) -> bool:
    if type(data) is not bool:
        raise ValueError("Invalid saved game flag")
    return data


def _identifier(data: object, *, optional: bool = False) -> str | None:
    if optional and data is None:
        return None
    if (
        not isinstance(data, str)
        or len(data) != 32
        or any(char not in "0123456789abcdef" for char in data)
    ):
        raise ValueError("Invalid saved game identifier")
    return data


def _money(data: object, *, signed: bool = False) -> Decimal:
    if not isinstance(data, str) or len(data) > 40:
        raise ValueError("Invalid saved game money")
    try:
        amount = Decimal(data)
        if (
            not amount.is_finite()
            or amount != amount.quantize(Decimal("0.01"))
            or (not signed and amount < 0)
        ):
            raise ValueError("Invalid saved game money")
    except InvalidOperation as error:
        raise ValueError("Invalid saved game money") from error
    return amount


def _cards(data: object) -> list[CardValue]:
    cards = _array(data)
    if any(type(card) is not int or card not in RANKS for card in cards):
        raise ValueError("Invalid saved game cards")
    return list(cards)


def _random(data: object) -> Random:
    value = _array(data)
    if len(value) != 3 or type(value[0]) is not int or value[0] != 3:
        raise ValueError("Invalid saved shoe random state")
    state = _array(value[1])
    if len(state) != 625:
        raise ValueError("Invalid saved shoe random state")
    for item in state[:-1]:
        _integer(item, 0, 2**32 - 1)
    _integer(state[-1], 0, 624)
    if value[2] is not None and (type(value[2]) not in (int, float) or not math.isfinite(value[2])):
        raise ValueError("Invalid saved shoe random state")
    generator = Random()
    generator.setstate((3, tuple(state), value[2]))
    return generator


def _shoe_from_json(data: object, decks: int) -> FiniteShoe:
    value = _object(
        data,
        {
            "decks",
            "cards",
            "position",
            "cut_index",
            "shuffle_count",
            "force_shuffle",
            "random_state",
        },
    )
    if _integer(value["decks"], 1) != decks:
        raise ValueError("Saved shoe does not match game rules")
    cards = _cards(value["cards"])
    if not cards or len(cards) > decks * 52:
        raise ValueError("Invalid saved shoe size")
    shoe = FiniteShoe.__new__(FiniteShoe)
    shoe.decks = decks
    shoe._cards = tuple(cards)
    shoe._position = _integer(value["position"], 0, len(cards))
    shoe._cut_index = _integer(value["cut_index"], 1, len(cards))
    shoe.shuffle_count = _integer(value["shuffle_count"])
    shoe._force_shuffle = _boolean(value["force_shuffle"])
    shoe._rng = _random(value["random_state"])
    return shoe


def _economy_from_json(data: object) -> GameEconomy:
    value = _object(
        data,
        {"starting_bankroll", "base_bet", "replenishment", "currency_unit", "rounding"},
    )
    if not isinstance(value["rounding"], str):
        raise ValueError("Invalid saved game rounding")
    return GameEconomy(
        *(
            _money(value[key])
            for key in (
                "starting_bankroll",
                "base_bet",
                "replenishment",
                "currency_unit",
            )
        ),
        value["rounding"],
    )


def _hand_from_json(data: object, game: GameEngine, version: int) -> _Hand:
    keys = {
        "cards",
        "wager",
        "original",
        "split",
        "split_aces",
        "finished",
        "surrender",
        "base_hand_index",
    }
    if version >= 2:
        keys.add("card_indices")
    value = _object(
        data,
        keys,
    )
    cards = _cards(value["cards"])
    if len(cards) > 22:
        raise ValueError("Invalid saved player hand size")
    wager = _money(value["wager"])
    if wager not in (game.economy.base_bet, game.economy.base_bet * 2):
        raise ValueError("Invalid saved hand wager")
    surrender = None if value["surrender"] is None else SurrenderRule(value["surrender"])
    hand = _Hand(
        cards,
        wager,
        *(_boolean(value[key]) for key in ("original", "split", "split_aces", "finished")),
        surrender,
        _integer(value["base_hand_index"], 0, 2),
        card_indices=(
            [_integer(index) for index in _array(value["card_indices"])] if version >= 2 else []
        ),
    )
    if surrender is not None and (
        surrender is SurrenderRule.NONE
        or surrender is not game.rules.surrender
        or not hand.finished
    ):
        raise ValueError("Invalid saved surrender state")
    if hand.split_aces and (not hand.split or not cards or cards[0] != 11):
        raise ValueError("Invalid saved split ace state")
    if not hand.split and not hand.original:
        raise ValueError("Invalid saved original wager state")
    return hand


def _transactions_from_json(data: object, game: GameEngine) -> list[Transaction]:
    result, balance = [], Decimal(0)
    kinds = {
        "initial_bankroll",
        "replenishment",
        "bet",
        "double_bet",
        "split_bet",
        "settlement",
        "void_refund",
    }
    for raw in _array(data):
        value = _object(raw, {"kind", "amount", "balance", "round_id"})
        if value["kind"] not in kinds:
            raise ValueError("Invalid saved transaction kind")
        entry = Transaction(
            value["kind"],
            _money(value["amount"], signed=True),
            _money(value["balance"]),
            _identifier(value["round_id"], optional=True),
        )
        balance += entry.amount
        if balance != entry.balance or balance < 0:
            raise ValueError("Invalid saved transaction balance")
        if (
            entry.kind not in ("initial_bankroll", "replenishment")
            and entry.round_id is None
            or entry.kind == "replenishment"
            and entry.amount != game.economy.replenishment
            or entry.kind in ("bet", "double_bet", "split_bet")
            and entry.amount != -game.economy.base_bet
            or entry.kind in ("settlement", "void_refund")
            and entry.amount < 0
        ):
            raise ValueError("Invalid saved transaction amount")
        result.append(entry)
    if (
        not result
        or result[0]
        != Transaction(
            "initial_bankroll",
            game.opening_bankroll,
            game.opening_bankroll,
            None,
        )
        or balance != game.bankroll
        or sum(item.kind == "initial_bankroll" for item in result) != 1
        or sum(item.kind == "replenishment" for item in result) != game.replenishments
        or len({item.round_id for item in result if item.round_id is not None})
        != game.rounds_played
    ):
        raise ValueError("Invalid saved game ledger")
    return result


def _results_from_json(data: object, game: GameEngine) -> tuple[HandResult, ...]:
    outcomes = {
        "early_surrender",
        "push",
        "dealer_blackjack",
        "bust",
        "late_surrender",
        "blackjack",
        "win",
        "loss",
        "void_shoe_exhausted",
    }
    result = []
    for index, raw in enumerate(_array(data)):
        value = _object(raw, {"hand_index", "outcome", "wager", "returned"})
        if (
            _integer(value["hand_index"]) != index
            or value["outcome"] not in outcomes
            or index >= len(game.hands)
        ):
            raise ValueError("Invalid saved hand result")
        entry = HandResult(
            index, value["outcome"], _money(value["wager"]), _money(value["returned"])
        )
        if entry.wager != game.hands[index].wager:
            raise ValueError("Saved result does not match hand wager")
        result.append(entry)
    return tuple(result)


def _events_from_json(data: object, game: GameEngine) -> list[DealerEvent]:
    result = []
    previous_remaining = len(game.shoe._cards)
    for raw in _array(data):
        value = _object(raw, {"kind", "cards", "total", "soft", "cards_remaining"})
        cards = tuple(_cards(value["cards"]))
        if (
            value["kind"] not in ("peek_clear", "reveal", "draw")
            or not cards
            or tuple(game.dealer[: len(cards)]) != cards
        ):
            raise ValueError("Invalid saved dealer event")
        total, soft = hand_state(cards)
        if _integer(value["total"]) != total or _boolean(value["soft"]) != bool(soft):
            raise ValueError("Invalid saved dealer event score")
        remaining = _integer(value["cards_remaining"], game.shoe.remaining, previous_remaining)
        if (
            value["kind"] == "peek_clear"
            and len(cards) != 1
            or value["kind"] != "peek_clear"
            and len(cards) < 2
        ):
            raise ValueError("Invalid saved dealer event visibility")
        labels = game._card_labels(game.dealer_card_indices[: len(cards)])
        reserve = len(game.shoe._cards) - game.shoe._cut_index
        result.append(
            DealerEvent(
                value["kind"],
                cards,
                total,
                bool(soft),
                remaining,
                labels,
                max(0, remaining - reserve),
            )
        )
        previous_remaining = remaining
    return result


def _validate_round_accounting(game: GameEngine) -> None:
    entries = [item for item in game.transactions if item.round_id == game.round_id]
    committed = -sum(
        (item.amount for item in entries if item.kind in ("bet", "double_bet", "split_bet")),
        Decimal(0),
    )
    if committed != sum((hand.wager for hand in game.hands), Decimal(0)):
        raise ValueError("Saved wagers do not match round ledger")
    settlements = [item for item in entries if item.kind in ("settlement", "void_refund")]
    if game.phase is not Phase.COMPLETE:
        if settlements:
            raise ValueError("Active round cannot already be settled")
        return
    if not game.round_void and not game.dealer:
        raise ValueError("A completed round requires a dealer upcard")
    if len(settlements) != len(game.results):
        raise ValueError("Saved settlements do not match round results")
    for hand, result, entry in zip(game.hands, game.results, settlements, strict=False):
        returned, outcome = (
            (hand.wager, "void_shoe_exhausted") if game.round_void else game._hand_return(hand)
        )
        if (
            result.outcome != outcome
            or result.returned != game.economy.money(returned)
            or entry.amount != result.returned
            or entry.kind != ("void_refund" if game.round_void else "settlement")
        ):
            raise ValueError("Saved result does not match the completed game")


def _validate_round_cards(game: GameEngine) -> None:
    start_count = game.round_start_cards_remaining
    if start_count is None:
        raise ValueError("Invalid saved round start")
    start = game.shoe._cut_index - start_count
    dealt = game.dealer + [card for hand in game.hands for card in hand.cards]
    consumed = game.shoe._cards[start : game.shoe._position]
    if start < 0 or len(consumed) != len(dealt) or Counter(consumed) != Counter(dealt):
        raise ValueError("Saved cards do not match the shoe position")


def _migrate_card_indices(game: GameEngine) -> None:
    """Assign stable identities when the old save recorded numeric cards only."""
    game.dealer_card_indices = []
    if game.phase is Phase.READY:
        return
    _validate_round_cards(game)
    start = game.shoe._cut_index - game.round_start_cards_remaining
    available = defaultdict(deque)
    for index in range(start, game.shoe._position):
        available[game.shoe._cards[index]].append(index)
    for hand in game.hands:
        hand.card_indices = [available[card].popleft() for card in hand.cards]
    game.dealer_card_indices = [available[card].popleft() for card in game.dealer]


def _validate_card_indices(game: GameEngine) -> None:
    groups = [(game.dealer, game.dealer_card_indices)] + [
        (hand.cards, hand.card_indices) for hand in game.hands
    ]
    used = []
    start = (
        game.shoe._cut_index - game.round_start_cards_remaining
        if game.round_start_cards_remaining is not None
        else game.shoe._position
    )
    for cards, indices in groups:
        if len(cards) != len(indices):
            raise ValueError("Saved card identities do not match the hand")
        for card, index in zip(cards, indices, strict=True):
            if not start <= index < game.shoe._position or game.shoe._cards[index] != card:
                raise ValueError("Invalid saved card identity")
        used.extend(indices)
    if len(set(used)) != len(used):
        raise ValueError("Saved card identities must be unique")


def _validate_game(game: GameEngine) -> None:
    ready, complete = game.phase is Phase.READY, game.phase is Phase.COMPLETE
    if (
        (game.round_id is None) != ready
        or (game.rounds_played == 0) != ready
        or game.version < game.rounds_played
    ):
        raise ValueError("Invalid saved round identity")
    if ready:
        if (
            game.hands
            or game.dealer
            or game.results
            or game.dealer_events
            or game.active_hand
            or game.round_start_cards_remaining is not None
            or game._dealer_revealed
            or game.round_void
        ):
            raise ValueError("Invalid ready game state")
        return
    played_base_hands = (
        game.base_hands
        if not complete
        else max((hand.base_hand_index for hand in game.hands), default=-1) + 1
    )
    if not played_base_hands <= len(game.hands) <= played_base_hands * game.rules.max_split_hands:
        raise ValueError("Invalid saved hand count")
    owners = [hand.base_hand_index for hand in game.hands]
    if owners != sorted(owners) or set(owners) != set(range(played_base_hands)):
        raise ValueError("Invalid saved split ownership")
    for owner in range(played_base_hands):
        owned = [hand for hand in game.hands if hand.base_hand_index == owner]
        if len(owned) > game.rules.max_split_hands or sum(hand.original for hand in owned) != 1:
            raise ValueError("Invalid saved original hand ownership")
    if game.round_start_cards_remaining is None or game.active_hand > len(game.hands):
        raise ValueError("Invalid saved round position")
    if not complete:
        expected_dealer = 1 if game.rules.dealer_procedure is DealerProcedure.NO_HOLE_CARD else 2
        if (
            len(game.dealer) != expected_dealer
            or game.active_hand >= len(game.hands)
            or game.hands[game.active_hand].finished
            or game.results
            or game.round_void
            or game._dealer_revealed
            or any(len(hand.cards) < 2 for hand in game.hands)
        ):
            raise ValueError("Invalid active game state")
        if game.phase is Phase.EARLY_SURRENDER and game.rules.surrender is not SurrenderRule.EARLY:
            raise ValueError("Invalid early surrender phase")
    elif len(game.results) != len(game.hands) or any(not hand.finished for hand in game.hands):
        raise ValueError("Invalid completed game state")
    if game._dealer_revealed != (complete and len(game.dealer) >= 2):
        raise ValueError("Invalid saved dealer visibility")
    if game.round_void != any(result.outcome == "void_shoe_exhausted" for result in game.results):
        raise ValueError("Invalid saved void round")
    _validate_round_cards(game)
    _validate_round_accounting(game)


def _decode(data: object) -> GameEngine:
    from blackjack_trainer.storage.models import rules_from_json

    if not isinstance(data, dict):
        raise ValueError("Invalid saved game fields")
    version = data.get("schema_version")
    if type(version) is not int or version not in (1, 2, 3):
        raise ValueError("Unsupported saved game schema")
    keys = {
        "schema_version",
        "rules",
        "economy",
        "shoe",
        "session_id",
        "round_id",
        "version",
        "phase",
        "bankroll",
        "transactions",
        "hands",
        "dealer",
        "active_hand",
        "results",
        "rounds_played",
        "replenishments",
        "round_void",
        "dealer_events",
        "dealer_revealed",
        "round_start_cards_remaining",
        "base_hands",
    }
    if version >= 2:
        keys.add("dealer_card_indices")
        keys.add("card_identity_seed")
    if version >= 3:
        keys.add("opening_bankroll")
    value = _object(data, keys)
    game = GameEngine.__new__(GameEngine)
    game.rules = rules_from_json(value["rules"])
    if not 1 <= game.rules.number_of_decks <= 8:
        raise ValueError("Saved game requires one to eight decks")
    if game.rules.insurance_allowed or game.rules.even_money_allowed:
        raise ValueError("Insurance and even money are disabled")
    game.economy = _economy_from_json(value["economy"])
    game.opening_bankroll = (
        _money(value["opening_bankroll"])
        if version >= 3
        else game.economy.starting_bankroll
    )
    game.shoe = _shoe_from_json(value["shoe"], game.rules.number_of_decks)
    game.session_id = _identifier(value["session_id"])
    game.card_identity_seed = (
        _identifier(value["card_identity_seed"])
        if version >= 2
        else sha256(
            (
                json.dumps(value["shoe"]["random_state"], separators=(",", ":")) + game.session_id
            ).encode()
        ).hexdigest()[:32]
    )
    game.round_id = _identifier(value["round_id"], optional=True)
    game.version = _integer(value["version"])
    game.phase = Phase(value["phase"])
    game.bankroll = _money(value["bankroll"])
    game.base_hands = _integer(value["base_hands"], 1, 3)
    game.rounds_played = _integer(value["rounds_played"])
    game.replenishments = _integer(value["replenishments"])
    game.round_void = _boolean(value["round_void"])
    game._dealer_revealed = _boolean(value["dealer_revealed"])
    game.round_start_cards_remaining = (
        None
        if value["round_start_cards_remaining"] is None
        else _integer(value["round_start_cards_remaining"], 0, len(game.shoe._cards))
    )
    game.dealer = _cards(value["dealer"])
    if len(game.dealer) > 22:
        raise ValueError("Invalid saved dealer hand size")
    game.hands = [_hand_from_json(hand, game, version) for hand in _array(value["hands"])]
    game.active_hand = _integer(value["active_hand"])
    game.results = _results_from_json(value["results"], game)
    game.transactions = _transactions_from_json(value["transactions"], game)
    if version >= 2:
        game.dealer_card_indices = [
            _integer(index) for index in _array(value["dealer_card_indices"])
        ]
    else:
        _migrate_card_indices(game)
    _validate_card_indices(game)
    game.dealer_events = _events_from_json(value["dealer_events"], game)
    _validate_game(game)
    return game


def _encode(game: GameEngine) -> dict:
    from blackjack_trainer.storage.models import rules_to_json

    random_state = game.shoe._rng.getstate()
    return {
        "schema_version": 3,
        "opening_bankroll": str(game.opening_bankroll),
        "rules": rules_to_json(game.rules),
        "economy": {
            key: str(getattr(game.economy, key))
            for key in (
                "starting_bankroll",
                "base_bet",
                "replenishment",
                "currency_unit",
                "rounding",
            )
        },
        "shoe": {
            "decks": game.shoe.decks,
            "cards": list(game.shoe._cards),
            "position": game.shoe._position,
            "cut_index": game.shoe._cut_index,
            "shuffle_count": game.shoe.shuffle_count,
            "force_shuffle": game.shoe._force_shuffle,
            "random_state": [random_state[0], list(random_state[1]), random_state[2]],
        },
        "session_id": game.session_id,
        "card_identity_seed": game.card_identity_seed,
        "round_id": game.round_id,
        "version": game.version,
        "phase": game.phase.value,
        "bankroll": str(game.bankroll),
        "transactions": [
            {
                "kind": item.kind,
                "amount": str(item.amount),
                "balance": str(item.balance),
                "round_id": item.round_id,
            }
            for item in game.transactions
        ],
        "hands": [
            {
                "cards": list(hand.cards),
                "wager": str(hand.wager),
                "original": hand.original,
                "split": hand.split,
                "split_aces": hand.split_aces,
                "finished": hand.finished,
                "surrender": None if hand.surrender is None else hand.surrender.value,
                "base_hand_index": hand.base_hand_index,
                "card_indices": list(hand.card_indices),
            }
            for hand in game.hands
        ],
        "dealer": list(game.dealer),
        "dealer_card_indices": list(game.dealer_card_indices),
        "active_hand": game.active_hand,
        "results": [
            {
                "hand_index": item.hand_index,
                "outcome": item.outcome,
                "wager": str(item.wager),
                "returned": str(item.returned),
            }
            for item in game.results
        ],
        "rounds_played": game.rounds_played,
        "replenishments": game.replenishments,
        "round_void": game.round_void,
        "dealer_events": [
            {
                "kind": item.kind,
                "cards": list(item.cards),
                "total": item.total,
                "soft": item.soft,
                "cards_remaining": item.cards_remaining,
            }
            for item in game.dealer_events
        ],
        "dealer_revealed": game._dealer_revealed,
        "round_start_cards_remaining": game.round_start_cards_remaining,
        "base_hands": game.base_hands,
    }


@dataclass(frozen=True, slots=True)
class GameSnapshot:
    """Immutable private state; restoring returns an independent mutable engine."""

    _data: str = field(repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self._data, str):
            raise TypeError("Saved game data must be JSON text")
        try:
            game = _decode(json.loads(self._data))
            object.__setattr__(
                self,
                "_data",
                json.dumps(_encode(game), sort_keys=True, separators=(",", ":"), allow_nan=False),
            )
        except ArithmeticError as error:
            raise ValueError("Invalid saved game numeric data") from error

    @classmethod
    def capture(cls, game: GameEngine) -> GameSnapshot:
        """Copy and validate every state needed to resume this exact game."""
        if not isinstance(game, GameEngine):
            raise TypeError("game must be a GameEngine")
        return cls(
            json.dumps(_encode(game), sort_keys=True, separators=(",", ":"), allow_nan=False)
        )

    def restore(self) -> GameEngine:
        """Restore without creating a new shoe, dealing, charging or paying again."""
        return _decode(json.loads(self._data))

    def view(self) -> GameView:
        """Expose only public cards and outcomes, never the private snapshot."""
        return self.restore().view()


def game_to_json(snapshot: GameSnapshot | None) -> JSONValue:
    """Return a fresh JSON tree for the private user document only."""
    return None if snapshot is None else json.loads(snapshot._data)


def game_from_json(data: object) -> GameSnapshot | None:
    """Validate loaded state; malformed saves fail instead of resetting a game."""
    if data is None:
        return None
    return GameSnapshot(json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False))
