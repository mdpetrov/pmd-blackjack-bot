"""Shared hand-value notation for terminal and future message adapters."""


def format_hand_total(total: int, soft: bool) -> str:
    """Display a normalized soft total as low/high, otherwise one number.

    For example, an ace and six display as 7/17. Once the ace must count as
    one, only the hard total is shown. Card evaluation remains in cards.py.
    """
    return f"{total - 10}/{total}" if soft and total != 21 else str(total)
