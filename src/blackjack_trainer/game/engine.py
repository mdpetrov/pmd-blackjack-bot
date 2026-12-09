"""Finite-shoe game state machine; no UI, sleeps, network, or theoretical EVs."""

from dataclasses import dataclass, field, replace
from decimal import Decimal
from hashlib import sha256
from random import Random
from secrets import token_hex
from typing import Literal
from uuid import uuid4

from blackjack_trainer.card_faces import card_label
from blackjack_trainer.cards import CardValue, hand_state
from blackjack_trainer.game.models import (
    GAME_DEFAULT_ECONOMY,
    GAME_DEFAULT_RULES,
    MAX_BASE_HANDS,
    DealerEvent,
    GameAction,
    GameEconomy,
    GameView,
    HandResult,
    HandView,
    Phase,
    Transaction,
)
from blackjack_trainer.game.shoe import FiniteShoe, ShoeExhaustedError
from blackjack_trainer.rules import (
    DealerBlackjackLoss,
    DealerProcedure,
    RuleSet,
    SurrenderRule,
)


@dataclass(slots=True)
class _Hand:
    cards: list[CardValue]
    wager: Decimal
    original: bool = True
    split: bool = False
    split_aces: bool = False
    finished: bool = False
    surrender: SurrenderRule | None = None
    base_hand_index: int = 0
    card_indices: list[int] = field(default_factory=list)


class GameEngine:
    """One player's game. Call through GameService for request/version protection.

    Initial deal: one card per base hand, dealer upcard, one per base hand,
    then the dealer's hole card if applicable. Each base hand owns its wager
    and split allowance independently. Base-hand count changes between rounds.
    Both new hands receive one card immediately after each split, left first.
    Player decisions then proceed in left-to-right order.
    True shoe exhaustion voids/refunds the entire round and schedules a shuffle;
    crossing the cut point alone never interrupts the round.
    """

    def __init__(
        self,
        rules: RuleSet = GAME_DEFAULT_RULES,
        economy: GameEconomy = GAME_DEFAULT_ECONOMY,
        *,
        rng: Random | None = None,
        shoe: FiniteShoe | None = None,
        base_hands: int = 1,
        initial_bankroll: Decimal | None = None,
    ) -> None:
        if not isinstance(rules, RuleSet):
            raise TypeError("rules must be a RuleSet")
        if not isinstance(economy, GameEconomy):
            raise TypeError("economy must be a GameEconomy")
        opening = economy.starting_bankroll if initial_bankroll is None else initial_bankroll
        if not isinstance(opening, Decimal):
            raise TypeError("initial_bankroll must be a Decimal")
        try:
            if not opening.is_finite() or opening < 0 or opening != economy.money(opening):
                raise ValueError("Initial bankroll must be finite, non-negative whole cents")
        except ArithmeticError as error:
            raise ValueError("Invalid initial bankroll") from error
        self._validate_base_hands(base_hands)
        self.base_hands = base_hands
        self.rules = replace(rules, insurance_allowed=False, even_money_allowed=False)
        self.economy = economy
        if shoe is not None and shoe.decks != rules.number_of_decks:
            raise ValueError("Shoe deck count must match the game rules")
        self.shoe = shoe if shoe is not None else FiniteShoe(rules.number_of_decks, rng)
        self.session_id = uuid4().hex
        self.card_identity_seed = token_hex(16)
        self.round_id: str | None = None
        self.version = 0
        self.phase = Phase.READY
        self.bankroll = Decimal("0.00")
        self.opening_bankroll = opening
        self.transactions: list[Transaction] = []
        self.hands: list[_Hand] = []
        self.dealer: list[CardValue] = []
        self.dealer_card_indices: list[int] = []
        self.active_hand = 0
        self.results: tuple[HandResult, ...] = ()
        self.rounds_played = 0
        self.replenishments = 0
        self.round_void = False
        self._post(opening, "initial_bankroll")
        self.dealer_events: list[DealerEvent] = []
        self._dealer_revealed = False
        self.round_start_cards_remaining: int | None = None

    def _post(self, amount: Decimal, kind: str) -> None:
        if self.bankroll + amount < 0:
            raise ValueError("Insufficient available bankroll")
        self.bankroll += amount
        self.transactions.append(Transaction(kind, amount, self.bankroll, self.round_id))

    def _draw_player(self, hand: _Hand) -> None:
        index = self.shoe._position
        hand.cards.append(self.shoe.draw())
        hand.card_indices.append(index)

    def _draw_dealer(self) -> None:
        index = self.shoe._position
        self.dealer.append(self.shoe.draw())
        self.dealer_card_indices.append(index)

    def _card_labels(self, indices: list[int]) -> tuple[str, ...]:
        # A visible face must never reveal how many matching values are hidden.
        # Permute identities independently of the numeric shoe's RNG and order.
        values = {self.shoe._cards[index] for index in indices}
        buckets = {}
        for value in values:
            count = max(
                self.rules.number_of_decks * (16 if value == 10 else 4),
                self.shoe._cards.count(value),
            )
            bucket = [card_label(value, number) for number in range(count)]
            seed = sha256(
                f"{self.card_identity_seed}:{self.shoe.shuffle_count}:{value}".encode()
            ).digest()
            Random(seed).shuffle(bucket)
            buckets[value] = bucket
        return tuple(
            buckets[self.shoe._cards[index]][
                self.shoe._cards[:index].count(self.shoe._cards[index])
            ]
            for index in indices
        )

    def _natural(self, hand: _Hand) -> bool:
        return (
            len(hand.cards) == 2
            and hand_state(hand.cards)[0] == 21
            and (not hand.split or self.rules.blackjack_after_split)
        )

    def _dealer_natural(self) -> bool:
        return len(self.dealer) == 2 and hand_state(self.dealer)[0] == 21

    @staticmethod
    def _validate_base_hands(base_hands: int) -> None:
        if type(base_hands) is not int or not 1 <= base_hands <= MAX_BASE_HANDS:
            raise ValueError(f"Base hands must be an integer from 1 to {MAX_BASE_HANDS}")

    def set_base_hands(self, base_hands: int) -> None:
        """Change the next round's betting positions without drawing or charging."""
        self._validate_base_hands(base_hands)
        if self.phase not in (Phase.READY, Phase.COMPLETE):
            raise ValueError("Base hands can only be changed between rounds")
        if self.base_hands != base_hands:
            self.base_hands = base_hands
            self.version += 1

    def refill_bankroll(self) -> None:
        """Explicitly add the configured replenishment when the base bet is unaffordable."""
        if self.phase not in (Phase.READY, Phase.COMPLETE):
            raise ValueError("Bankroll can only be refilled between rounds")
        if self.bankroll >= self.economy.base_bet:
            raise ValueError("Refill is available only below the base bet")
        self.version += 1
        self._post(self.economy.replenishment, "replenishment")
        self.replenishments += 1

    def start_round(self) -> None:
        if self.phase not in (Phase.READY, Phase.COMPLETE):
            raise ValueError("Finish the active round first")
        total_bet = self.economy.base_bet * self.base_hands
        if self.bankroll < total_bet:
            raise ValueError(
                f"Need ${total_bet:.2f} for {self.base_hands} base hands; "
                f"bankroll is ${self.bankroll:.2f}. "
                "Refill when below the base bet, or reduce the base hand count."
            )
        if self.shoe.shuffle_pending:
            self.shoe.shuffle()
        self.round_start_cards_remaining = self.shoe.playable_remaining
        self.round_id = uuid4().hex
        self.version += 1
        self.rounds_played += 1
        self.results = ()
        self.dealer_events = []
        self._dealer_revealed = False
        self.round_void = False
        self.hands = []
        self.dealer = []
        self.dealer_card_indices = []
        self.active_hand = 0
        self.hands = [
            _Hand([], self.economy.base_bet, base_hand_index=index)
            for index in range(self.base_hands)
        ]
        for hand in self.hands:
            self._post(-hand.wager, "bet")
        try:
            for hand in self.hands:
                self._draw_player(hand)
            self._draw_dealer()
            for hand in self.hands:
                self._draw_player(hand)
            if self.rules.dealer_procedure is not DealerProcedure.NO_HOLE_CARD:
                self._draw_dealer()
            if all(self._natural(hand) for hand in self.hands):
                self._finish_round()
            elif self._early_surrender_available():
                self.phase = Phase.EARLY_SURRENDER
                self._advance_early_decision()
            else:
                self._after_early_decision()
        except ShoeExhaustedError:
            self._void_round()

    def _early_surrender_available(self) -> bool:
        return (
            self.rules.surrender is SurrenderRule.EARLY
            and (self.dealer[0] != 11 or self.rules.early_surrender_against_ace)
            and (self.dealer[0] != 10 or self.rules.early_surrender_against_ten)
        )

    def _after_early_decision(self) -> None:
        self.active_hand = 0
        if (
            self.rules.dealer_procedure is DealerProcedure.HOLE_CARD_PEEK
            and self.dealer[0] in (10, 11)
            and self._dealer_natural()
        ):
            self._finish_round()
        else:
            self._record_negative_peek()
            self.phase = Phase.PLAYER
            self._advance_hand()

    def _advance_early_decision(self) -> None:
        """Offer each non-natural base hand surrender before the common peek."""
        while self.active_hand < len(self.hands):
            hand = self.hands[self.active_hand]
            if not self._natural(hand):
                return
            hand.finished = True
            self.active_hand += 1
        if all(hand.surrender is SurrenderRule.EARLY for hand in self.hands):
            self._finish_round(early_surrender=True)
        else:
            self._after_early_decision()

    def _record_dealer_event(self, kind: Literal["peek_clear", "reveal", "draw"]) -> None:
        """Capture public card/score/count data without exposing a peeked hole."""
        cards = tuple(self.dealer[:1] if kind == "peek_clear" else self.dealer)
        total, soft = hand_state(cards)
        labels = self._card_labels(self.dealer_card_indices[: len(cards)])
        self.dealer_events.append(
            DealerEvent(
                kind,
                cards,
                total,
                bool(soft),
                self.shoe.remaining,
                labels,
                self.shoe.playable_remaining,
            )
        )

    def _record_negative_peek(self) -> None:
        if (
            self.rules.dealer_procedure is DealerProcedure.HOLE_CARD_PEEK
            and self.dealer[0] in (10, 11)
            and len(self.dealer) == 2
            and not self._dealer_natural()
            and not any(event.kind == "peek_clear" for event in self.dealer_events)
        ):
            self._record_dealer_event("peek_clear")

    def _reveal_dealer(self) -> None:
        if not self._dealer_revealed and len(self.dealer) >= 2:
            self._dealer_revealed = True
            self._record_dealer_event("reveal")

    def _can_split(self, hand: _Hand) -> bool:
        return (
            len(hand.cards) == 2
            and hand.cards[0] == hand.cards[1]
            and sum(other.base_hand_index == hand.base_hand_index for other in self.hands)
            < self.rules.max_split_hands
            and self.bankroll >= hand.wager
            and (not hand.split or self.rules.resplit_pairs)
            and (not hand.split or hand.cards[0] != 11 or self.rules.resplit_aces)
        )

    def legal_actions(self) -> tuple[GameAction, ...]:
        if self.phase is Phase.EARLY_SURRENDER:
            return ("continue", "surrender")
        if self.phase is not Phase.PLAYER:
            return ()
        hand = self.hands[self.active_hand]
        total, soft = hand_state(hand.cards)
        actions: list[GameAction] = ["stand"]
        restricted = hand.split_aces and not self.rules.hit_split_aces
        if not restricted:
            actions.append("hit")
            if (
                len(hand.cards) == 2
                and total in self.rules.double_totals
                and (not soft or self.rules.double_soft_hands)
                and (not hand.split or self.rules.double_after_split)
                and self.bankroll >= hand.wager
            ):
                actions.append("double")
        if self._can_split(hand):
            actions.append("split")
        if not hand.split and len(hand.cards) == 2 and self.rules.surrender is SurrenderRule.LATE:
            actions.append("surrender")
        return tuple(actions)

    def act(self, action: GameAction) -> None:
        if action not in self.legal_actions():
            raise ValueError("Action is not legal in the current game state")
        self.version += 1
        try:
            if self.phase is Phase.EARLY_SURRENDER:
                if action == "surrender":
                    self.hands[self.active_hand].surrender = SurrenderRule.EARLY
                    self.hands[self.active_hand].finished = True
                self.active_hand += 1
                self._advance_early_decision()
                return
            hand = self.hands[self.active_hand]
            if action == "stand":
                hand.finished = True
            elif action == "surrender":
                hand.surrender = SurrenderRule.LATE
                hand.finished = True
            elif action == "hit":
                self._draw_player(hand)
                hand.finished = hand_state(hand.cards)[0] >= 21
            elif action == "double":
                self._post(-hand.wager, "double_bet")
                hand.wager *= 2
                self._draw_player(hand)
                hand.finished = True
            elif action == "split":
                self._post(-hand.wager, "split_bet")
                rank = hand.cards[0]
                split_hands = [
                    _Hand(
                        [rank],
                        hand.wager,
                        hand.original,
                        True,
                        rank == 11,
                        base_hand_index=hand.base_hand_index,
                        card_indices=[hand.card_indices[0]],
                    ),
                    _Hand(
                        [rank],
                        hand.wager,
                        False,
                        True,
                        rank == 11,
                        base_hand_index=hand.base_hand_index,
                        card_indices=[hand.card_indices[1]],
                    ),
                ]
                # Register both wagers before drawing so exhaustion refunds both.
                self.hands[self.active_hand : self.active_hand + 1] = split_hands
                for split_hand in split_hands:
                    self._draw_player(split_hand)
            self._advance_hand()
        except ShoeExhaustedError:
            self._void_round()

    def _advance_hand(self) -> None:
        while self.active_hand < len(self.hands):
            hand = self.hands[self.active_hand]
            if hand_state(hand.cards)[0] >= 21:
                hand.finished = True
            if hand.split_aces and not self.rules.hit_split_aces and not self._can_split(hand):
                hand.finished = True
            if not hand.finished:
                return
            self.active_hand += 1
        self._finish_round()

    def _finish_round(self, *, early_surrender: bool = False) -> None:
        if not early_surrender:
            self._record_negative_peek()
        live = any(
            hand_state(hand.cards)[0] <= 21 and hand.surrender is None and not self._natural(hand)
            for hand in self.hands
        )
        needs_blackjack_check = self.dealer[0] in (10, 11) and any(
            self._natural(hand)
            or hand.surrender is SurrenderRule.LATE
            or (
                hand_state(hand.cards)[0] > 21
                and self.rules.dealer_blackjack_loss is DealerBlackjackLoss.ORIGINAL_ONLY
                and hand.wager > (self.economy.base_bet if hand.original else Decimal(0))
            )
            for hand in self.hands
        )
        if len(self.dealer) == 1 and not early_surrender and (live or needs_blackjack_check):
            self._draw_dealer()
            self._dealer_revealed = True
            self._record_dealer_event("draw")
        else:
            self._reveal_dealer()
        if live and not self._dealer_natural():
            while True:
                total, soft = hand_state(self.dealer)
                if total > 17 or (total == 17 and not (soft and self.rules.dealer_hit_soft_17)):
                    break
                self._draw_dealer()
                self._record_dealer_event("draw")
        results: list[HandResult] = []
        for index, hand in enumerate(self.hands):
            returned, outcome = self._hand_return(hand)
            returned = self.economy.money(returned)
            self._post(returned, "settlement")
            hand.finished = True
            results.append(HandResult(index, outcome, hand.wager, returned))
        self.results = tuple(results)
        self.phase = Phase.COMPLETE

    def _hand_return(self, hand: _Hand) -> tuple[Decimal, str]:
        wager = hand.wager
        total, _ = hand_state(hand.cards)
        if hand.surrender is SurrenderRule.EARLY:
            return wager / 2, "early_surrender"
        if self._dealer_natural():
            if self._natural(hand):
                return wager, "push"
            if self.rules.dealer_blackjack_loss is DealerBlackjackLoss.ALL_BETS:
                return Decimal(0), "dealer_blackjack"
            if (
                self.rules.dealer_blackjack_loss is DealerBlackjackLoss.ORIGINAL_AND_BUSTED
                and total > 21
            ):
                return Decimal(0), "bust"
            original = self.economy.base_bet if hand.original else Decimal(0)
            return wager - original, "dealer_blackjack"
        if hand.surrender is SurrenderRule.LATE:
            return wager / 2, "late_surrender"
        if total > 21:
            return Decimal(0), "bust"
        if self._natural(hand):
            payout = self.rules.blackjack_payout
            return wager + wager * Decimal(payout.numerator) / Decimal(
                payout.denominator
            ), "blackjack"
        dealer_total, _ = hand_state(self.dealer)
        if dealer_total > 21 or total > dealer_total:
            return wager * 2, "win"
        if total == dealer_total:
            return wager, "push"
        return Decimal(0), "loss"

    def _void_round(self) -> None:
        self._reveal_dealer()
        results = []
        for index, hand in enumerate(self.hands):
            self._post(hand.wager, "void_refund")
            hand.finished = True
            results.append(HandResult(index, "void_shoe_exhausted", hand.wager, hand.wager))
        self.results = tuple(results)
        self.phase = Phase.COMPLETE
        self.round_void = True
        self.shoe.request_shuffle()

    def view(self) -> GameView:
        complete = self.phase is Phase.COMPLETE
        visible = tuple(self.dealer if complete else self.dealer[:1])
        hands = tuple(
            HandView(
                tuple(hand.cards),
                hand_state(hand.cards)[0],
                bool(hand_state(hand.cards)[1]),
                hand.wager,
                hand.split,
                hand.finished,
                hand.base_hand_index,
                self._card_labels(hand.card_indices),
                hand.surrender,
            )
            for hand in self.hands
        )
        return GameView(
            self.session_id,
            self.round_id,
            self.version,
            self.phase,
            self.bankroll,
            self.rules,
            self.economy,
            visible,
            hand_state(visible)[0] if complete and len(visible) >= 2 else None,
            not complete and len(self.dealer) > 1,
            hands,
            self.active_hand if self.phase in (Phase.PLAYER, Phase.EARLY_SURRENDER) else None,
            self.legal_actions(),
            self.results,
            sum((result.profit for result in self.results), Decimal(0)),
            self.rounds_played,
            self.replenishments,
            self.shoe.remaining,
            self.shoe.shuffle_count,
            self.shoe.shuffle_pending,
            self.round_void,
            tuple(self.dealer_events),
            self.round_start_cards_remaining,
            self.base_hands,
            self._card_labels(self.dealer_card_indices[: len(visible)]),
            self.shoe.playable_remaining,
        )
