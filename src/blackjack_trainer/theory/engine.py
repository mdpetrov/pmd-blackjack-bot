"""Infinite-deck player decisions and wager settlement.

Every draw is independent. There is no shoe inventory in theoretical estimates.
All EVs are net returns per original wager, including split/double bets. Split
hands are played sequentially and share a global resplit allowance. The original
wager stays on the first split branch, including resplits.

The expected payoff of a completed hand is unaffected by subsequent independent
player draws. Its value can therefore be added immediately to the continuation
without retaining a ledger of completed hands. Dealer cards remain unknown to
player decisions. Recursion and settlement use bounded in-memory LRU caches.
"""

from collections.abc import Iterable
from dataclasses import dataclass, replace
from functools import lru_cache
from typing import Literal, NamedTuple

from blackjack_trainer.cards import RANKS, CardValue, add_card, hand_state
from blackjack_trainer.rules import (
    DEFAULT_RULES,
    DealerBlackjackLoss,
    RuleSet,
    SurrenderRule,
)
from blackjack_trainer.theory.probabilities import (
    DRAW_PROBABILITIES,
    _dealer_peeks,
    _prepare_dealer_hand,
    _unconditional_blackjack_probability,
    dealer_blackjack_probability,
    dealer_probabilities,
)

type Action = Literal["stand", "hit", "double", "split", "surrender"]
type ActionValues = tuple[tuple[Action, float], ...]


@dataclass(frozen=True, slots=True)
class StrategyResult:
    """Legal decision EVs per original wager; exact ties favor earlier entries.

    Entries are legal stand/hit/double/split/surrender actions. Peek conditioning
    and early-surrender timing are derived from the rules. When early surrender
    is offered before a peek, all action EVs include the check's blackjack risk.
    action_evs returns a fresh dictionary to protect cached results from mutation.
    """

    values: ActionValues

    @property
    def action_evs(self) -> dict[Action, float]:
        return dict(self.values)

    @property
    def best_action(self) -> Action:
        return max(self.values, key=lambda item: item[1])[0]

    @property
    def best_ev(self) -> float:
        return max(value for _, value in self.values)


class HitStandValues(NamedTuple):
    """Single-hand hit/stand EVs; exact ties favor standing."""

    stand: float
    hit: float

    @property
    def best_action(self) -> Literal["hit", "stand"]:
        return "hit" if self.hit > self.stand else "stand"

    @property
    def best_ev(self) -> float:
        return max(self.stand, self.hit)


class _Hand(NamedTuple):
    """Compact immutable player state used in calculation cache keys."""

    total: int
    soft_aces: int
    card_count: int  # Three represents any count greater than two.
    pair_value: int = 0  # Zero means the hand is not an eligible pair.
    from_split: bool = False
    from_split_aces: bool = False
    wager: int = 1  # Units of the original wager; two after doubling.
    owns_original_wager: bool = True


class _Context(NamedTuple):
    """Dealer information and applicable rules shared by a decision tree."""

    dealer_hand: tuple[CardValue, ...]
    rules: RuleSet


def optimal_action(
    player_hand: Iterable[CardValue],
    dealer_hand: Iterable[CardValue],
    rules: RuleSet = DEFAULT_RULES,
) -> StrategyResult:
    """Evaluate every legal action using infinite-deck probabilities.

    player_hand is the original unsplit hand at this decision (at least two
    cards). dealer_hand contains known dealer cards, usually just the upcard.
    Card values are 2..11, with 11 for aces and 10 for ten-value ranks.

    HOLE_CARD_PEEK automatically conditions normal player decisions against
    ace/ten on no dealer blackjack. No-peek and no-hole-card games retain that
    possibility. Known dealer cards, including a revealed natural, are honored.

    Early surrender is offered before the check. When available, other initial
    action EVs include the risk of losing the original wager to dealer blackjack
    before that action can occur. Thus all returned actions share one timing
    basis. Subsequent play is optimized after a negative check. Late surrender
    is conditional on no blackjack. No timing flags are needed from callers.

    Returns a StrategyResult with net EVs per original wager. Finished hands
    return only stand settlement. Insurance/even money are excluded, deck count
    is ignored, and no shoe is required. Invalid inputs raise TypeError or
    ValueError. Split-hand context is managed internally.
    """
    hand, context = _prepare_decision(player_hand, dealer_hand, rules)
    values = _action_expected_values((hand,), 1, context)
    if _early_surrender_before_peek(hand, context):
        values = tuple((action, _include_peek_risk(value, context)) for action, value in values)
        values += (("surrender", -0.5),)
    return StrategyResult(values)


def stand_expected_value(
    player_hand: Iterable[CardValue],
    dealer_hand: Iterable[CardValue],
    rules: RuleSet = DEFAULT_RULES,
    *,
    from_split: bool = False,
) -> float:
    """Return stand EV for one unit wager; inputs/timing follow optimal_action.

    from_split identifies a single existing split hand. Its two-card 21 is
    ordinary unless blackjack_after_split enables natural treatment. No other
    split hands are valued. Ordinary wins pay +1, losses -1, pushes 0, and
    eligible naturals the configured payout. Busts lose immediately.
    """
    hand, context = _prepare_decision(player_hand, dealer_hand, rules, from_split=from_split)
    return _initial_action_value("stand", hand, context)


def hit_expected_value(
    player_hand: Iterable[CardValue],
    dealer_hand: Iterable[CardValue],
    rules: RuleSet = DEFAULT_RULES,
    *,
    from_split: bool = False,
) -> float:
    """Hit once, then optimize hit/stand; inputs/timing follow optimal_action.

    from_split identifies a single existing split hand, whose first card must
    be the retained split card, allowing split-ace restrictions to be enforced.
    No other hands are valued. Hitting forfeits double/split/surrender eligibility
    on this hand and post-hit 21 is not natural. A forbidden hit raises ValueError.
    """
    hand, context = _prepare_hit_decision(player_hand, dealer_hand, rules, from_split)
    return _initial_action_value("hit", hand, context)


def compare_hit_and_stand(
    player_hand: Iterable[CardValue],
    dealer_hand: Iterable[CardValue],
    rules: RuleSet = DEFAULT_RULES,
    *,
    from_split: bool = False,
) -> HitStandValues:
    """Compare only hit and stand; inputs/timing follow hit_expected_value.

    Use optimal_action() for all legal actions. Hitting must be legal here;
    use stand_expected_value() for a finished or restricted hand.
    """
    hand, context = _prepare_hit_decision(player_hand, dealer_hand, rules, from_split)
    return HitStandValues(
        _initial_action_value("stand", hand, context),
        _initial_action_value("hit", hand, context),
    )


def double_expected_value(
    player_hand: Iterable[CardValue],
    dealer_hand: Iterable[CardValue],
    rules: RuleSet = DEFAULT_RULES,
) -> float:
    """Force a legal double: wager two units, draw once, then stand.

    Inputs and the EV timing basis follow optimal_action(). Return is net EV
    per original wager, including dealer-blackjack liability. Double totals,
    soft-hand permission, and initial two-card eligibility are enforced.
    Unavailable actions raise ValueError.
    """
    return _evaluate_forced_action("double", player_hand, dealer_hand, rules)


def split_expected_value(
    player_hand: Iterable[CardValue],
    dealer_hand: Iterable[CardValue],
    rules: RuleSet = DEFAULT_RULES,
) -> float:
    """Force a legal equal-value split, then optimize all resulting hands.

    Inputs and the EV timing basis follow optimal_action(). Return is net EV
    per original wager summed across all hands. Resplits share one global hand
    cap. DAS, split-ace restrictions, payouts, and blackjack liability still
    apply. An unavailable split raises ValueError.
    """
    return _evaluate_forced_action("split", player_hand, dealer_hand, rules)


def surrender_expected_value(
    player_hand: Iterable[CardValue],
    dealer_hand: Iterable[CardValue],
    rules: RuleSet = DEFAULT_RULES,
) -> float:
    """Force legal initial-hand surrender, deriving early/late timing from rules.

    Inputs and the EV timing basis follow optimal_action(). Return is net EV
    per original wager. Unavailable actions raise ValueError. Surrender costs
    half a unit except that late surrender remains subject to unresolved dealer
    blackjack in no-peek/no-hole-card games.
    """
    return _evaluate_forced_action("surrender", player_hand, dealer_hand, rules)


def _prepare_decision(
    player_hand: Iterable[CardValue],
    dealer_hand: Iterable[CardValue],
    rules: RuleSet,
    *,
    from_split: bool = False,
) -> tuple[_Hand, _Context]:
    """Validate information and derive calculation context from the rule set."""
    dealer, _, _ = _prepare_dealer_hand(dealer_hand, rules)
    if type(from_split) is not bool:
        raise TypeError("from_split must be a bool")
    cards = tuple(player_hand)
    if len(cards) < 2:
        raise ValueError("player_hand must contain at least two cards")
    total, soft_aces = hand_state(cards)
    pair_value = cards[0] if len(cards) == 2 and cards[0] == cards[1] else 0
    hand = _Hand(
        total,
        soft_aces,
        min(len(cards), 3),
        pair_value,
        from_split=from_split,
        from_split_aces=from_split and cards[0] == 11,
    )
    return hand, _Context(dealer, replace(rules, number_of_decks=1))


def _prepare_hit_decision(
    player_hand: Iterable[CardValue],
    dealer_hand: Iterable[CardValue],
    rules: RuleSet,
    from_split: bool,
) -> tuple[_Hand, _Context]:
    """Prepare a single hand on which hitting must be legal."""
    hand, context = _prepare_decision(player_hand, dealer_hand, rules, from_split=from_split)
    if hand.total >= 21 or _dealer_round_finished(context):
        raise ValueError("Cannot hit a finished player hand or known dealer blackjack/bust")
    if hand.from_split_aces and not rules.hit_split_aces:
        raise ValueError("Hitting split aces is disabled by the rules")
    return hand, context


def _evaluate_forced_action(
    action: Action,
    player_hand: Iterable[CardValue],
    dealer_hand: Iterable[CardValue],
    rules: RuleSet,
) -> float:
    """Validate one requested action without computing the other root actions."""
    hand, context = _prepare_decision(player_hand, dealer_hand, rules)
    if action == "surrender" and _early_surrender_before_peek(hand, context):
        return -0.5
    if action not in _legal_actions(hand, 1, context):
        raise ValueError(f"{action} is not available for this hand and rules")
    return _initial_action_value(action, hand, context)


def _is_natural(hand: _Hand, rules: RuleSet) -> bool:
    """Whether this two-card 21 receives natural-blackjack treatment."""
    return (
        hand.card_count == 2
        and hand.total == 21
        and (not hand.from_split or rules.blackjack_after_split)
    )


def _dealer_round_finished(context: _Context) -> bool:
    """Known dealer blackjack/bust settles play before another player action."""
    total, _ = hand_state(context.dealer_hand)
    return total > 21 or (len(context.dealer_hand) == 2 and total == 21)


def _can_surrender(hand: _Hand, context: _Context, *, before_peek: bool = False) -> bool:
    """Apply eligibility, inferred surrender timing, and upcard exclusions."""
    rules = context.rules
    if (
        hand.from_split
        or hand.card_count != 2
        or hand.total >= 21
        or _dealer_round_finished(context)
    ):
        return False
    if rules.surrender is SurrenderRule.NONE:
        return False
    if before_peek and rules.surrender is not SurrenderRule.EARLY:
        return False
    if rules.surrender is SurrenderRule.EARLY:
        if not before_peek and _dealer_peeks(context.dealer_hand, rules):
            return False
        if context.dealer_hand[0] == 11 and not rules.early_surrender_against_ace:
            return False
        if context.dealer_hand[0] == 10 and not rules.early_surrender_against_ten:
            return False
    return True


def _legal_actions(hand: _Hand, hands_created: int, context: _Context) -> tuple[Action, ...]:
    """Return legal actions in deterministic tie-breaking order."""
    rules = context.rules
    if hand.total >= 21 or _dealer_round_finished(context):
        return ("stand",)
    actions: list[Action] = ["stand"]
    ace_restricted = hand.from_split_aces and not rules.hit_split_aces
    if not ace_restricted:
        actions.append("hit")
        if (
            hand.card_count == 2
            and hand.total in rules.double_totals
            and (not hand.soft_aces or rules.double_soft_hands)
            and (not hand.from_split or rules.double_after_split)
        ):
            actions.append("double")
    if (
        hand.pair_value
        and hands_created < rules.max_split_hands
        and (not hand.from_split or rules.resplit_pairs)
        and (not hand.from_split or hand.pair_value != 11 or rules.resplit_aces)
    ):
        actions.append("split")
    if _can_surrender(hand, context):
        actions.append("surrender")
    return tuple(actions)


def _hand_after_draw(hand: _Hand, card: CardValue) -> _Hand:
    """Update hand value, card count, and pair eligibility after one draw."""
    total, soft_aces = add_card(hand.total, hand.soft_aces, card)
    return hand._replace(
        total=total,
        soft_aces=soft_aces,
        card_count=min(hand.card_count + 1, 3),
        pair_value=card if hand.card_count == 1 and hand.pair_value == card else 0,
    )


@lru_cache(maxsize=131_072)
def _round_expected_value(
    hands: tuple[_Hand, ...],
    hands_created: int,
    context: _Context,
) -> float:
    """Optimize the current hand and subsequent hands under one global hand cap."""
    if not hands:
        return 0.0
    hand, *rest = hands
    if hand.card_count == 1:
        return sum(
            probability
            * _round_expected_value(
                (_hand_after_draw(hand, card), *rest),
                hands_created,
                context,
            )
            for card, probability in zip(RANKS, DRAW_PROBABILITIES, strict=False)
        )
    return max(value for _, value in _action_expected_values(hands, hands_created, context))


@lru_cache(maxsize=131_072)
def _action_expected_values(
    hands: tuple[_Hand, ...],
    hands_created: int,
    context: _Context,
) -> ActionValues:
    """Evaluate all legal actions without exposing hidden dealer cards."""
    return tuple(
        (action, _action_expected_value(action, hands, hands_created, context))
        for action in _legal_actions(hands[0], hands_created, context)
    )


@lru_cache(maxsize=65_536)
def _action_expected_value(
    action: Action,
    hands: tuple[_Hand, ...],
    hands_created: int,
    context: _Context,
) -> float:
    """Force the current action and optimize every subsequent player decision."""
    hand, *remaining_hands = hands
    rest = tuple(remaining_hands)
    if action == "stand":
        return _settle_hand(hand, context) + _round_expected_value(rest, hands_created, context)
    if action == "surrender":
        loss = -0.5
        if context.rules.surrender is SurrenderRule.LATE:
            loss -= 0.5 * dealer_blackjack_probability(
                context.dealer_hand,
                context.rules,
            )
        return loss + _round_expected_value(rest, hands_created, context)
    if action == "split":
        rank = hand.pair_value
        first = _Hand(
            rank,
            int(rank == 11),
            1,
            rank,
            True,
            rank == 11,
            owns_original_wager=hand.owns_original_wager,
        )
        second = first._replace(owns_original_wager=False)
        return _round_expected_value((first, second, *rest), hands_created + 1, context)
    if action not in ("hit", "double"):
        raise ValueError(f"Unknown action: {action}")
    value = 0.0
    for card, probability in zip(RANKS, DRAW_PROBABILITIES, strict=False):
        child = _hand_after_draw(hand, card)
        if action == "double":
            child = child._replace(wager=2)
            continuation = _settle_hand(child, context) + _round_expected_value(
                rest, hands_created, context
            )
        else:
            continuation = _round_expected_value((child, *rest), hands_created, context)
        value += probability * continuation
    return value


@lru_cache(maxsize=65_536)
def _settle_hand(hand: _Hand, context: _Context) -> float:
    """Value a completed hand, accounting for original/additional wager exposure."""
    rules, wager = context.rules, hand.wager
    if hand.total > 21:
        if rules.dealer_blackjack_loss is not DealerBlackjackLoss.ORIGINAL_ONLY:
            return -float(wager)
        if wager == int(hand.owns_original_wager):
            return -float(wager)
        probability = dealer_blackjack_probability(
            context.dealer_hand,
            rules,
        )
        return -wager + (wager - int(hand.owns_original_wager)) * probability
    if _is_natural(hand, rules):
        probability = dealer_blackjack_probability(
            context.dealer_hand,
            rules,
        )
        return float(rules.blackjack_payout) * wager * (1 - probability)
    dealer = dealer_probabilities(
        context.dealer_hand,
        rules,
    )
    blackjack_loss = (
        wager
        if rules.dealer_blackjack_loss is DealerBlackjackLoss.ALL_BETS
        else int(hand.owns_original_wager)
    )
    value = wager * dealer.bust - blackjack_loss * dealer.blackjack
    for total, probability in zip(range(17, 22), dealer[:5], strict=False):
        value += wager * ((hand.total > total) - (hand.total < total)) * probability
    return value


def _early_surrender_before_peek(hand: _Hand, context: _Context) -> bool:
    """Whether an early surrender choice precedes the inferred dealer check."""
    return _dealer_peeks(context.dealer_hand, context.rules) and _can_surrender(
        hand, context, before_peek=True
    )


def _include_peek_risk(conditional_ev: float, context: _Context) -> float:
    """Put a post-peek action on the same pre-check basis as early surrender."""
    blackjack_probability = _unconditional_blackjack_probability(context.dealer_hand)
    return -blackjack_probability + (1 - blackjack_probability) * conditional_ev


def _initial_action_value(action: Action, hand: _Hand, context: _Context) -> float:
    """Apply the inferred initial timing without affecting recursive decisions."""
    value = _action_expected_value(action, (hand,), 1, context)
    if action != "surrender" and _early_surrender_before_peek(hand, context):
        return _include_peek_risk(value, context)
    return value
