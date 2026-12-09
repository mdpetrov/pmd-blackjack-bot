"""Public finite-shoe game screens and transient dealer playback frames."""

from decimal import Decimal

from blackjack_trainer.cards import CardValue, hand_state
from blackjack_trainer.game.models import GameEconomy, GameView, Phase
from blackjack_trainer.presentation.card_png import CardRow, CardTable, MAX_CARDS_PER_ROW, MAX_PLAYER_ROWS
from blackjack_trainer.presentation.hand_labels import format_hand_total
from blackjack_trainer.rules import DealerProcedure
from blackjack_trainer.storage.models import UserDocument
from blackjack_trainer.telegram.callbacks import BotCallback
from blackjack_trainer.telegram.practice_view import _rule_summary
from blackjack_trainer.telegram.screens import Button, Screen, ScreenFrame
from blackjack_trainer.telegram.texts import TextCatalog


def _economy_line(economy: GameEconomy, texts: TextCatalog) -> str:
    return texts.text("game_economy", starting=f"{economy.starting_bankroll:.2f}",
                      bet=f"{economy.base_bet:.2f}", replenishment=f"{economy.replenishment:.2f}")


def _cards(cards: tuple[CardValue, ...], round_number: int, group: int = 0) -> str:
    # Decorative suits only; a value-based engine does not model physical suits.
    suits = ("♠", "♥", "♦", "♣")
    return " ".join(f"[{'A' if card == 11 else card}{suits[(round_number - 1 + group + index) % 4]}]"
                    for index, card in enumerate(cards))


def _dealer_line(cards: tuple[CardValue, ...], hidden: bool, label: str, round_number: int) -> str:
    line = f"{label}: {_cards(cards, round_number)}" + (" [?]" if hidden else "")
    if len(cards) >= 2:
        total, soft = hand_state(cards)
        line += f" ({format_hand_total(total, bool(soft))})"
    return line


def _hand_label(view: GameView, index: int, texts: TextCatalog) -> str:
    label = texts.text("game_hand", number=index + 1)
    if view.base_hands > 1:
        label += texts.text("game_base", number=view.hands[index].base_hand_index + 1)
    return label


def _player_lines(view: GameView, texts: TextCatalog) -> list[str]:
    return [texts.text("game_player", active="▶ " if index == view.active_hand else "",
                       hand=_hand_label(view, index, texts), cards=_cards(hand.cards, view.rounds_played, index + 1),
                       total=format_hand_total(hand.total, hand.soft), wager=f"{hand.wager:.2f}")
            for index, hand in enumerate(view.hands)]


def _artwork(
    view: GameView, texts: TextCatalog, *, dealer_cards: tuple[CardValue, ...], hidden: bool,
) -> CardTable | None:
    """Use explicit public cards, including for frames before final settlement."""
    dealer = dealer_cards + ((None,) if hidden else ())
    if (not view.hands or len(view.hands) > MAX_PLAYER_ROWS or len(dealer) > MAX_CARDS_PER_ROW
            or any(len(hand.cards) > MAX_CARDS_PER_ROW for hand in view.hands)):
        return None  # All hands remain available in the complete text view.
    dealer_score = None
    if len(dealer_cards) >= 2 and not hidden:
        total, soft = hand_state(dealer_cards)
        dealer_score = format_hand_total(total, bool(soft))
    return CardTable(
        texts.text("game_round_title", number=view.rounds_played),
        CardRow(texts.text("game_dealer"), dealer, total=dealer_score),
        tuple(CardRow(_hand_label(view, index, texts), hand.cards,
                      total=format_hand_total(hand.total, hand.soft), active=index == view.active_hand)
              for index, hand in enumerate(view.hands)),
        footer=texts.text("game_image_footer"),
    )


def _results(view: GameView, texts: TextCatalog) -> list[str]:
    lines = [texts.text("game_result", hand=_hand_label(view, result.hand_index, texts),
                        outcome=texts.text(f"game_outcome_{result.outcome}"),
                        returned=f"{result.returned:.2f}", profit=f"{result.profit:+.2f}")
             for result in view.results]
    lines.append(texts.text("game_round_net", profit=f"{view.round_profit:+.2f}"))
    return lines


def _playback(previous: GameView, current: GameView, texts: TextCatalog) -> tuple[ScreenFrame, ...]:
    """Only newly public dealer events; settled balances wait until the end."""
    new_round = previous.round_id != current.round_id
    offset = 0 if new_round else len(previous.dealer_events)
    events = current.dealer_events[offset:]
    frames: list[ScreenFrame] = []
    if current.phase is Phase.COMPLETE or (new_round and events):
        lines = [texts.text("game_round_title", number=current.rounds_played)]
        artwork = None
        if new_round:
            committed = current.bankroll - sum((result.returned for result in current.results), Decimal(0))
            lines[0] = texts.text("game_header", number=current.rounds_played, bankroll=f"{committed:.2f}")
            lines[0] += texts.text("game_shoe", count=current.round_start_cards_remaining)
            upcard = current.dealer_cards[:1]
            hidden = current.rules.dealer_procedure is not DealerProcedure.NO_HOLE_CARD
            lines.append(_dealer_line(upcard, hidden, texts.text("game_dealer"), current.rounds_played))
            artwork = _artwork(current, texts, dealer_cards=upcard, hidden=hidden)
        lines.extend(_player_lines(current, texts))
        if current.shuffle_count > previous.shuffle_count:
            lines.append(texts.text("game_shuffled"))
        if current.replenishments > previous.replenishments:
            lines.append(texts.text("game_replenished", amount=f"{current.economy.replenishment:.2f}"))
        frames.append(ScreenFrame("\n".join(lines), artwork))
    for event in events:
        if event.kind == "peek_clear":
            frames.append(ScreenFrame(texts.text("game_peek_clear")))
            continue
        label = texts.text("game_dealer_reveals" if event.kind == "reveal" else "game_dealer_draws")
        line = _dealer_line(event.cards, False, label, current.rounds_played)
        if len(event.cards) == 2 and event.total == 21:
            line += "\n" + texts.text("game_dealer_blackjack")
        frames.append(ScreenFrame(line, _artwork(current, texts, dealer_cards=event.cards, hidden=False)))
    if current.phase is Phase.COMPLETE:
        frames.append(ScreenFrame("\n".join(_results(current, texts))))
    return tuple(frames)


def render_game(
    document: UserDocument, texts: TextCatalog, *, notice: str | None = None,
    previous: GameView | None = None, round_start: bool = False,
) -> Screen:
    t = texts.text

    def button(label: str, action: str, argument: str = "") -> Button:
        return Button(label, BotCallback(document.revision, action, argument).encode())

    menu = button(t("main_menu"), "menu")
    settings = button(t("settings"), "settings", "0")
    if document.game is None or document.state.screen == "game_setup":
        lines = [t("game_setup"), _economy_line(GameEconomy(), texts)]
        if document.game is not None:
            lines.append(t("game_new_warning"))
        lines.extend(("", t("game_next_rules"), t("game_decks", decks=document.settings.rules.number_of_decks),
                      *_rule_summary(document.settings.rules, texts)))
        rows = []
        if document.game is not None:
            rows.append((button(t("game_resume"), "game_resume"),))
        rows.extend(((button(t("game_start"), "game_start"),), (settings, menu)))
        return Screen("\n".join(lines), tuple(rows), notice)

    view = document.game.view()
    rows = []
    if view.phase is Phase.READY:
        lines = [t("game_ready"), _economy_line(view.economy, texts), t("game_bankroll", bankroll=f"{view.bankroll:.2f}"),
                 t("game_decks", decks=view.rules.number_of_decks), *_rule_summary(view.rules, texts)]
    else:
        header = t("game_header", number=view.rounds_played, bankroll=f"{view.bankroll:.2f}")
        opening_playback = previous is not None and previous.round_id != view.round_id and view.dealer_events
        if round_start and view.phase is not Phase.COMPLETE and not opening_playback:
            header += t("game_shoe", count=view.round_start_cards_remaining)
        lines = [header, _dealer_line(view.dealer_cards, view.dealer_hole_hidden, t("game_dealer"), view.rounds_played),
                 *_player_lines(view, texts)]
        if view.phase is Phase.EARLY_SURRENDER:
            lines.append(t("game_early"))
        if view.phase is Phase.COMPLETE:
            lines.extend(("", *_results(view, texts), "", t("game_bankroll", bankroll=f"{view.bankroll:.2f}")))
            if view.shuffle_pending:
                lines.append(t("game_shuffle_next"))
        elif any(event.kind == "peek_clear" for event in view.dealer_events):
            lines.append(t("game_peek_clear"))
    if view.phase in (Phase.READY, Phase.COMPLETE):
        lines.extend(("", t("game_hands_info", count=view.base_hands,
                             maximum=view.base_hands * view.rules.max_split_hands,
                             wager=f"{view.base_hands * view.economy.base_bet:.2f}")))
        rows.append(tuple(button(t("game_hands", count=count), "game_hands", str(count)) for count in (1, 2, 3)))
        rows.append((button(t("game_deal" if view.phase is Phase.READY else "game_next"), "game_round"),))
    else:
        actions = tuple(button(t(f"action_{action}"), "game_action", action) for action in view.legal_actions)
        rows.extend(actions[index:index + 2] for index in range(0, len(actions), 2))
    rows.extend(((button(t("game_new"), "game_setup"),), (settings, menu)))
    playback = _playback(previous, view, texts) if previous is not None else ()
    if round_start and previous is not None and view.phase is not Phase.COMPLETE:
        if view.shuffle_count > previous.shuffle_count:
            lines.append(t("game_shuffled"))
        if view.replenishments > previous.replenishments:
            lines.append(t("game_replenished", amount=f"{view.economy.replenishment:.2f}"))
    return Screen("\n".join(lines), tuple(rows), notice,
                  _artwork(view, texts, dealer_cards=view.dealer_cards, hidden=view.dealer_hole_hidden), playback)
