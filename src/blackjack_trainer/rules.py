"""Standard casino blackjack rules, independent of the game or user interface.

Create variations with ``dataclasses.replace(DEFAULT_RULES, ...)``. Frozen fields
allow a RuleSet to be used in calculation cache keys. Defining a rule here does
not imply that the strategy engine already supports it.
"""

from dataclasses import dataclass
from enum import StrEnum
from fractions import Fraction


class DealerProcedure(StrEnum):
    """When the dealer receives and checks the hidden card."""

    HOLE_CARD_PEEK = "hole_card_peek"
    HOLE_CARD_NO_PEEK = "hole_card_no_peek"
    NO_HOLE_CARD = "no_hole_card"


class DealerBlackjackLoss(StrEnum):
    """Exposure to dealer blackjack when it is not checked before player play.

    Original-only returns additional split/double bets. Original-and-busted
    also loses bets on hands that have already busted. All-bets loses every
    main wager. The original unit is never counted twice when its hand busts;
    it stays with the first split branch, including resplits. Insurance is
    settled separately. Eligible natural blackjacks push against dealer blackjack.
    """

    ALL_BETS = "all_bets"
    ORIGINAL_ONLY = "original_only"
    ORIGINAL_AND_BUSTED = "original_and_busted"


class SurrenderRule(StrEnum):
    """Late surrender is conditional on the dealer not having blackjack."""

    NONE = "none"
    LATE = "late"
    EARLY = "early"


@dataclass(frozen=True, slots=True)
class RuleSet:
    """Immutable rules for standard blackjack.

    Payouts are net profit per unit wager; a push returns the wager. A natural
    is an unsplit two-card 21 by default; blackjack_after_split can extend this
    treatment to split hands. Dealer blackjack pushes against a player natural.
    Double totals refer to the best non-busting initial two-card total, counting
    aces as 1 when necessary. Soft-hand doubling has a separate switch.

    Pairs are defined by equal card value, so any two ten-value cards qualify
    for splitting regardless of rank. Splitting remains subject to hand limits
    and the resplitting restrictions below.

    Surrender, if enabled, is offered only on the initial unsplit hand before
    other actions and returns half the wager. Early surrender can be restricted
    by dealer upcard. Insurance is offered against an ace for up to half the
    original wager. Even money applies to a player natural against an ace.
    """

    # Used by the future game shoe; infinite-deck theory ignores this setting.
    number_of_decks: int = 6
    dealer_hit_soft_17: bool = False
    dealer_procedure: DealerProcedure = DealerProcedure.HOLE_CARD_PEEK
    dealer_blackjack_loss: DealerBlackjackLoss = DealerBlackjackLoss.ALL_BETS

    blackjack_payout: Fraction = Fraction(3, 2)
    insurance_allowed: bool = True
    insurance_payout: Fraction = Fraction(2, 1)
    even_money_allowed: bool = True

    # An empty tuple disables doubling. Doubling draws exactly one card.
    double_totals: tuple[int, ...] = tuple(range(4, 22))
    double_soft_hands: bool = True
    double_after_split: bool = True

    # Maximum descendants per original/base hand, including it; 1 disables splitting.
    max_split_hands: int = 4
    resplit_pairs: bool = True
    resplit_aces: bool = True
    hit_split_aces: bool = True
    # When False, a two-card 21 after splitting pays an ordinary win (1:1).
    blackjack_after_split: bool = False

    surrender: SurrenderRule = SurrenderRule.NONE
    early_surrender_against_ace: bool = True
    early_surrender_against_ten: bool = True

    def __post_init__(self) -> None:
        for name in ("number_of_decks", "max_split_hands"):
            value = getattr(self, name)
            if type(value) is not int:
                raise TypeError(f"{name} must be an integer")
            if value < 1:
                raise ValueError(f"{name} must be at least 1")

        boolean_fields = (
            "dealer_hit_soft_17",
            "insurance_allowed",
            "even_money_allowed",
            "double_soft_hands",
            "double_after_split",
            "resplit_pairs",
            "resplit_aces",
            "hit_split_aces",
            "blackjack_after_split",
            "early_surrender_against_ace",
            "early_surrender_against_ten",
        )
        for name in boolean_fields:
            if type(getattr(self, name)) is not bool:
                raise TypeError(f"{name} must be a bool")

        for name, enum_type in (
            ("dealer_procedure", DealerProcedure),
            ("dealer_blackjack_loss", DealerBlackjackLoss),
            ("surrender", SurrenderRule),
        ):
            if not isinstance(getattr(self, name), enum_type):
                raise TypeError(f"{name} must be a {enum_type.__name__}")

        for name in ("blackjack_payout", "insurance_payout"):
            value = getattr(self, name)
            if not isinstance(value, Fraction):
                raise TypeError(f"{name} must be a Fraction")
            if value <= 0:
                raise ValueError(f"{name} must be positive")

        if not isinstance(self.double_totals, tuple):
            raise TypeError("double_totals must be a tuple")
        if any(type(total) is not int for total in self.double_totals):
            raise TypeError("double_totals must contain integers")
        if any(not 4 <= total <= 21 for total in self.double_totals):
            raise ValueError("double_totals must be between 4 and 21")
        if tuple(sorted(set(self.double_totals))) != self.double_totals:
            raise ValueError("double_totals must be sorted and unique")

        if self.resplit_aces and not self.resplit_pairs:
            raise ValueError("resplit_aces requires resplit_pairs")


DEFAULT_RULES = RuleSet()
