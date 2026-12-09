"""Public interface for theoretical blackjack strategy using infinite decks.

Import action EV functions and result types from here. All validation,
settlement, recursion, and calculation caching live in engine.py. Fixed card
weights and dealer outcomes live in probabilities.py. No theory function takes
an inventory or removes cards; shoe helpers are reserved for the game module.
"""

from blackjack_trainer.theory.engine import (
    Action,
    HitStandValues,
    StrategyResult,
    compare_hit_and_stand,
    double_expected_value,
    hit_expected_value,
    optimal_action,
    split_expected_value,
    stand_expected_value,
    surrender_expected_value,
)

__all__ = [
    "Action",
    "HitStandValues",
    "StrategyResult",
    "compare_hit_and_stand",
    "double_expected_value",
    "hit_expected_value",
    "optimal_action",
    "split_expected_value",
    "stand_expected_value",
    "surrender_expected_value",
]
