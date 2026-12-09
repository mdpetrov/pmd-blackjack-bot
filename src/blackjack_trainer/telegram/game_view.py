"""One public round table and a separate numeric-only result summary."""

from dataclasses import replace
from decimal import Decimal

from blackjack_trainer.cards import CardValue, hand_state
from blackjack_trainer.game.models import GameEconomy, GameView, Phase
from blackjack_trainer.presentation.hand_labels import format_hand_total
from blackjack_trainer.rules import DealerProcedure
from blackjack_trainer.storage.models import UserDocument
from blackjack_trainer.telegram.callbacks import BotCallback
from blackjack_trainer.telegram.practice_view import _rule_summary
from blackjack_trainer.telegram.screens import Button, GamePresentation, Screen, ScreenFrame
from blackjack_trainer.telegram.texts import TextCatalog

HANDS_PER_PAGE = 12


def _economy_line(economy: GameEconomy, texts: TextCatalog) -> str:
    return texts.text(
        "game_economy",
        bet=f"{economy.base_bet:.2f}",
    )


def _header(
    number: int,
    bankroll: Decimal,
    shoe: int | str,
    texts: TextCatalog,
    status: str = "player",
) -> list[str]:
    return [
        texts.text("game_header", number=number, bankroll=f"{bankroll:.2f}")
        + texts.text("game_shoe", count=shoe),
        texts.text(f"game_status_{status}"),
    ]


def _cards(cards: tuple[CardValue, ...], labels: tuple[str, ...]) -> str:
    if len(labels) != len(cards):
        labels = tuple("A" if card == 11 else str(card) for card in cards)
    return " ".join(f"[{label}]" for label in labels)


def _dealer_line(
    cards: tuple[CardValue, ...], labels: tuple[str, ...], hidden: bool, label: str
) -> str:
    line = f"{label}\n{_cards(cards, labels)}" + (" [?]" if hidden else "")
    if len(cards) >= 2:
        total, soft = hand_state(cards)
        line += f" ({format_hand_total(total, bool(soft))})"
    return line


def _hand_label(view: GameView, index: int, texts: TextCatalog) -> str:
    label = texts.text("game_hand", number=index + 1)
    if len({hand.base_hand_index for hand in view.hands}) > 1:
        label += texts.text("game_base", number=view.hands[index].base_hand_index + 1)
    return label


def _page(view: GameView, page: int | None, *, active: bool = False) -> int:
    default = (view.active_hand or 0) // HANDS_PER_PAGE if active else 0
    return min(
        max(default if page is None else page, 0), max(0, (len(view.hands) - 1) // HANDS_PER_PAGE)
    )


def _indices(view: GameView, page: int) -> range:
    return range(page * HANDS_PER_PAGE, min(len(view.hands), (page + 1) * HANDS_PER_PAGE))


def _hand_marker(view: GameView, index: int, *, settled: bool) -> str:
    hand = view.hands[index]
    if settled:
        result = view.results[index]
        if "surrender" in result.outcome:
            return "🏳️ "
        if result.outcome == "void_shoe_exhausted":
            return "↩️ "
        return _profit_marker(result.profit) + " "
    if hand.surrender is not None:
        return "🏳️ "
    if hand.total > 21:
        return "💥 "
    if index == view.active_hand:
        return "▶️ "
    if hand.total == 21:
        return "🃏 "
    return "⏹️ " if hand.finished else "⏳ "


def _player_lines(
    view: GameView,
    texts: TextCatalog,
    page: int,
    *,
    settled: bool,
    omit_hand: int | None = None,
) -> list[str]:
    return [
        texts.text("game_hands_title"),
        *[
            texts.text(
                "game_player",
                active=_hand_marker(view, index, settled=settled),
                hand=_hand_label(view, index, texts),
                cards=_cards(view.hands[index].cards, view.hands[index].card_labels),
                total=format_hand_total(view.hands[index].total, view.hands[index].soft),
                wager=f"{view.hands[index].wager:.2f}",
            )
            for index in _indices(view, page)
            if index != omit_hand
        ],
    ]


def _table(
    view: GameView,
    texts: TextCatalog,
    page: int,
    *,
    cards: tuple[CardValue, ...] | None = None,
    labels: tuple[str, ...] | None = None,
    hidden: bool | None = None,
    note: str | None = None,
    bankroll: Decimal | None = None,
    shoe: int | None = None,
    status: str | None = None,
    omit_hand: int | None = None,
) -> str:
    status = status or ("result" if view.phase is Phase.COMPLETE and cards is None else "player")
    lines = [
        *_header(
            view.rounds_played,
            view.bankroll if bankroll is None else bankroll,
            view.playable_cards_remaining if shoe is None else shoe,
            texts,
            status,
        ),
        "",
        _dealer_line(
            view.dealer_cards if cards is None else cards,
            view.dealer_labels if labels is None else labels,
            view.dealer_hole_hidden if hidden is None else hidden,
            texts.text("game_dealer"),
        ),
        "",
        *_player_lines(
            view,
            texts,
            page,
            settled=view.phase is Phase.COMPLETE and cards is None,
            omit_hand=omit_hand,
        ),
    ]
    if note:
        lines.extend(("", note))
    if view.phase is Phase.EARLY_SURRENDER:
        lines.extend(("", texts.text("game_early")))
    return "\n".join(lines)


def _profit_marker(profit: Decimal) -> str:
    return "✅" if profit > 0 else "❌" if profit < 0 else "➖"


def _results(view: GameView, texts: TextCatalog, page: int) -> list[str]:
    dealer = texts.text("game_dealer_not_played")
    if len(view.dealer_cards) >= 2:
        total, _ = hand_state(view.dealer_cards)
        dealer = texts.text("game_dealer_total", total=total)
    lines = [
        *_header(view.rounds_played, view.bankroll, view.playable_cards_remaining, texts, "result"),
        "",
        texts.text("game_results_title"),
        dealer,
        "",
    ]
    for index in _indices(view, page):
        result, hand = view.results[index], view.hands[index]
        lines.append(
            texts.text(
                "game_result",
                marker=_profit_marker(result.profit),
                hand=_hand_label(view, index, texts),
                total=str(hand.total) if hand.cards else "—",
                wager=f"{result.wager:.2f}",
                outcome=texts.text(f"game_outcome_{result.outcome}"),
            )
        )
    lines.extend(
        (
            "",
            texts.text(
                "game_round_net",
                marker="📈" if view.round_profit > 0 else "📉" if view.round_profit < 0 else "➖",
                profit=f"{view.round_profit:+.2f}",
            ),
        )
    )
    if view.shuffle_pending:
        lines.append(texts.text("game_shuffle_next"))
    return lines


def _split_frames(
    previous: GameView,
    current: GameView,
    texts: TextCatalog,
    bankroll: Decimal,
) -> tuple[ScreenFrame, ...]:
    """Present the saved split in two steps without another engine action."""
    index = previous.active_hand
    if index is None or len(current.hands) != len(previous.hands) + 1:
        return ()
    second = index + 1
    if len(current.hands[index].cards) < 2 or len(current.hands[second].cards) < 2:
        return ()
    public = replace(
        current,
        dealer_cards=previous.dealer_cards,
        dealer_labels=previous.dealer_labels,
        dealer_total=previous.dealer_total,
        dealer_hole_hidden=previous.dealer_hole_hidden,
        bankroll=bankroll,
        phase=Phase.PLAYER,
        results=(),
    )
    first = replace(
        public,
        active_hand=None if public.active_hand == second else public.active_hand,
        playable_cards_remaining=max(0, previous.playable_cards_remaining - 1),
    )
    second_view = replace(
        public,
        playable_cards_remaining=max(0, previous.playable_cards_remaining - 2),
    )
    return (
        ScreenFrame(_table(first, texts, index // HANDS_PER_PAGE, omit_hand=second), 0.0),
        ScreenFrame(_table(second_view, texts, second // HANDS_PER_PAGE)),
    )


def _playback(
    previous: GameView,
    current: GameView,
    texts: TextCatalog,
    page: int,
    action: str | None = None,
) -> tuple[ScreenFrame, ...]:
    new_round = previous.round_id != current.round_id
    offset = 0 if new_round else len(previous.dealer_events)
    events = current.dealer_events[offset:]
    bankroll = current.bankroll - sum((result.returned for result in current.results), Decimal(0))
    frames = list(_split_frames(previous, current, texts, bankroll)) if action == "split" else []
    initial_dealer_count = (
        1 if current.rules.dealer_procedure is DealerProcedure.NO_HOLE_CARD else 2
    )
    initial_shoe = (
        max(
            0,
            current.round_start_cards_remaining
            - sum(len(hand.cards) for hand in current.hands)
            - initial_dealer_count,
        )
        if current.round_start_cards_remaining is not None
        else previous.playable_cards_remaining
    )
    if current.phase is Phase.COMPLETE or (new_round and events):
        frames.append(
            ScreenFrame(
                _table(
                    current,
                    texts,
                    page,
                    cards=current.dealer_cards[:1],
                    labels=current.dealer_labels[:1],
                    hidden=current.rules.dealer_procedure is not DealerProcedure.NO_HOLE_CARD,
                    bankroll=bankroll,
                    shoe=initial_shoe,
                    status="dealer" if current.phase is Phase.COMPLETE else "player",
                )
            )
        )
    for event in events:
        clear = event.kind == "peek_clear"
        note = texts.text(
            "game_peek_clear"
            if clear
            else "game_dealer_reveals"
            if event.kind == "reveal"
            else "game_dealer_draws"
        )
        frames.append(
            ScreenFrame(
                _table(
                    current,
                    texts,
                    page,
                    cards=event.cards,
                    labels=event.card_labels,
                    hidden=clear,
                    note=note,
                    bankroll=bankroll,
                    shoe=event.playable_cards_remaining,
                    status="dealer",
                )
            )
        )
    if frames:
        frames[0] = replace(frames[0], delay_seconds=0.0)
    return tuple(frames)


def render_game(
    document: UserDocument,
    texts: TextCatalog,
    *,
    notice: str | None = None,
    previous: GameView | None = None,
    round_start: bool = False,
    table_page: int | None = None,
    results_page: int | None = None,
    target: str = "both",
    action: str | None = None,
) -> Screen:
    t = texts.text

    def button(label: str, action: str, argument: str = "") -> Button:
        return Button(label, BotCallback(document.revision, action, argument).encode())

    menu, settings = button(t("main_menu"), "menu"), button(t("settings"), "settings", "0")
    view = document.game.view() if document.game else None
    session_id, round_id = (view.session_id, view.round_id) if view else (None, None)
    if view is None or document.state.screen == "game_setup":
        lines = [
            *_header(
                view.rounds_played if view else 0,
                document.bankroll,
                view.playable_cards_remaining if view else "—",
                texts,
            ),
            "",
            t("game_setup"),
            _economy_line(GameEconomy(), texts),
        ]
        if view:
            lines.append(t("game_new_warning"))
        lines.extend(
            (
                "",
                t("game_next_rules"),
                t("game_decks", decks=document.settings.rules.number_of_decks),
                *_rule_summary(document.settings.rules, texts),
            )
        )
        rows = [((button(t("game_resume"), "game_resume")),)] if view else []
        if view is None and document.bankroll < GameEconomy().base_bet:
            rows.append((button(t("game_refill"), "game_refill"),))
            lines.extend(("", t("game_refill_needed")))
        rows.extend(((button(t("game_start"), "game_start"),), (settings, menu)))
        text = "\n".join(lines)
        return Screen(
            text,
            tuple(rows),
            notice,
            game=GamePresentation(
                session_id, round_id, document.revision, text, tuple(rows), target="setup"
            ),
        )

    tp, rp = _page(view, table_page, active=True), _page(view, results_page)

    def pager(page: int, action: str) -> tuple[Button, ...]:
        last = max(0, (len(view.hands) - 1) // HANDS_PER_PAGE)
        return (
            tuple(
                button(t("previous" if step < 0 else "next"), action, str(page + step))
                for step in (-1, 1)
                if 0 <= page + step <= last
            )
            if last
            else ()
        )

    choice_rows = [
        tuple(button(t("game_hands", count=n), "game_hands", str(n)) for n in (1, 2, 3)),
    ]
    funding_note = None
    if view.bankroll < view.economy.base_bet:
        choice_rows.append((button(t("game_refill"), "game_refill"),))
        funding_note = t("game_refill_needed")
    elif view.bankroll < view.economy.base_bet * view.base_hands:
        funding_note = t("game_funds_error")
    else:
        choice_rows.append(
            (button(t("game_deal" if view.phase is Phase.READY else "game_next"), "game_round"),)
        )
    navigation = [(button(t("game_new"), "game_setup"),), (settings, menu)]
    hands_info = t(
        "game_hands_info",
        count=view.base_hands,
        maximum=view.base_hands * view.rules.max_split_hands,
        wager=f"{view.base_hands * view.economy.base_bet:.2f}",
    )
    if view.phase is Phase.READY:
        text = "\n".join(
            (
                *_header(view.rounds_played, view.bankroll, view.playable_cards_remaining, texts),
                "",
                t("game_ready"),
                _economy_line(view.economy, texts),
                t("game_decks", decks=view.rules.number_of_decks),
                *_rule_summary(view.rules, texts),
                "",
                hands_info,
                *([funding_note] if funding_note else []),
            )
        )
        rows = tuple(choice_rows + navigation)
        return Screen(
            text,
            rows,
            notice,
            game=GamePresentation(
                session_id, round_id, document.revision, text, rows, target="table"
            ),
        )
    note = (
        t("game_peek_clear")
        if any(e.kind == "peek_clear" for e in view.dealer_events)
        and view.phase is not Phase.COMPLETE
        else None
    )
    frames = _playback(previous, view, texts, tp, action) if previous is not None else ()
    table_text = _table(view, texts, tp, note=note)
    table_rows = []
    if view.phase is not Phase.COMPLETE:
        active_page = (view.active_hand or 0) // HANDS_PER_PAGE
        if tp == active_page:
            actions = tuple(button(t(f"action_{a}"), "game_action", a) for a in view.legal_actions)
            table_rows.extend(actions[i : i + 2] for i in range(0, len(actions), 2))
        else:
            table_rows.append((button(t("game_active_hand"), "game_table_page", str(active_page)),))
        table_rows.extend(navigation)
    if controls := pager(tp, "game_table_page"):
        table_rows.append(controls)
    result_text, result_rows = None, []
    if view.phase is Phase.COMPLETE:
        result_text = "\n".join(
            (*_results(view, texts, rp), "", hands_info, *([funding_note] if funding_note else []))
        )
        result_rows.extend(choice_rows + navigation)
        if controls := pager(rp, "game_results_page"):
            result_rows.append(controls)
    presentation = GamePresentation(
        session_id,
        round_id,
        document.revision,
        table_text,
        tuple(table_rows),
        frames,
        result_text,
        tuple(result_rows),
        target,
    )
    return Screen(
        result_text or table_text, tuple(result_rows or table_rows), notice, game=presentation
    )
