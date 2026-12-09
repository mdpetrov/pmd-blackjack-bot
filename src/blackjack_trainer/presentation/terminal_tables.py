"""Pure, width-aware ASCII table rendering with optional ANSI action colors."""

from collections.abc import Sequence
from math import ceil
from textwrap import wrap
from typing import Final

from blackjack_trainer.settings import RULE_OPTIONS, format_rule_value
from blackjack_trainer.theory.strategy import Action
from blackjack_trainer.theory.tables import EVCell, EVTable, RowKey, TableKind

_ACTION_LABELS: Final[dict[Action, str]] = {
    "stand": "S",
    "hit": "H",
    "double": "D",
    "split": "P",
    "surrender": "R",
}
_ACTION_COLORS: Final[dict[Action, str]] = {
    "stand": "\033[30;42m",
    "hit": "\033[97;44m",
    "double": "\033[30;43m",
    "split": "\033[97;45m",
    "surrender": "\033[97;41m",
}
_TITLES: Final[dict[TableKind, str]] = {
    TableKind.HARD: "HARD TOTALS (splitting excluded)",
    TableKind.SOFT: "SOFT HANDS",
    TableKind.PAIRS: "PAIRS",
}


def _row_label(key: RowKey) -> str:
    if isinstance(key, int):
        return str(key)
    return ",".join("A" if card == 11 else str(card) for card in key)


def _cell_label(cell: EVCell) -> str:
    actions = "/".join(_ACTION_LABELS[action] for action in cell.best_actions)
    return f"{cell.ev_percent:+.2f}% {actions}"


def _paint(text: str, action: Action, color: bool) -> str:
    return f"{_ACTION_COLORS[action]}{text}\033[0m" if color else text


def _render_panels(table: EVTable, width: int, color: bool) -> str:
    """Split dealer columns into balanced panels that fit the available width."""
    row_width = max(len("Hand"), *(len(_row_label(row.key)) for row in table.rows))
    cell_width = max(len(_cell_label(cell)) for row in table.rows for cell in row.cells)
    fitting_columns = max(1, (width - row_width - 4) // (cell_width + 3))
    panel_count = ceil(len(table.dealer_upcards) / fitting_columns)
    columns_per_panel = ceil(len(table.dealer_upcards) / panel_count)
    panels: list[str] = [_TITLES[table.kind]]
    for offset in range(0, len(table.dealer_upcards), columns_per_panel):
        upcards = table.dealer_upcards[offset : offset + columns_per_panel]
        border = "+-" + "-+-".join(["-" * row_width, *(["-" * cell_width] * len(upcards))]) + "-+"
        headings = [("A" if card == 11 else str(card)).center(cell_width) for card in upcards]
        lines = [
            border,
            "| " + " | ".join(["Hand".ljust(row_width), *headings]) + " |",
            border,
        ]
        for row in table.rows:
            labels = [
                _paint(
                    _cell_label(row.get_cell(card)).rjust(cell_width),
                    row.get_cell(card).best_action,
                    color,
                )
                for card in upcards
            ]
            lines.append("| " + " | ".join([_row_label(row.key).ljust(row_width), *labels]) + " |")
        lines.append(border)
        panels.append("\n".join(lines))
    return "\n\n".join(panels)


def render_tables(tables: Sequence[EVTable], *, width: int = 120, color: bool = False) -> str:
    """Render separate tables, rules, and a legend without performing terminal I/O.

    Cell percentages have two decimals; underlying estimates remain unrounded.
    Colors identify actions, not profit/loss. Tied actions are all abbreviated;
    their cell color follows the highest-EV action. Narrow terminals get multiple
    dealer-column panels. At least one column is shown even below minimum width.
    All input tables must share the same rules snapshot.
    """
    if type(width) is not int or width < 1:
        raise ValueError("width must be a positive integer")
    if not tables:
        return ""
    rules = tables[0].rules
    if any(table.rules != rules for table in tables):
        raise ValueError("Rendered tables must use the same rules")
    lines = ["BLACKJACK EV TABLES - infinite deck", "Rules:"]
    for option in RULE_OPTIONS:
        lines.extend(
            wrap(
                f"  {option.label}: {format_rule_value(rules, option)}",
                width=max(width, 24),
                subsequent_indent="    ",
            )
        )
    lines.extend(
        [
            "EV = net return per original wager, not win probability.",
            "Peek ace/ten: after a negative check; early surrender: before the check.",
            " | ".join(
                _paint(f"{label} {action.title()}", action, color)
                for action, label in _ACTION_LABELS.items()
            ),
            "Ties show all actions; color follows the highest-EV action.",
        ]
    )
    lines.extend("\n" + _render_panels(table, width, color) for table in tables)
    return "\n".join(lines)


def render_table(table: EVTable, *, width: int = 120, color: bool = False) -> str:
    """Render one table using the same rules header, legend, and panel layout."""
    return render_tables((table,), width=width, color=color)
