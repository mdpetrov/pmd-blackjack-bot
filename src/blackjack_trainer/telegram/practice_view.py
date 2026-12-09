"""Public card artwork, text labels, rules and EV feedback for practice."""

from blackjack_trainer.cards import CardValue, hand_state
from blackjack_trainer.presentation.card_png import CardRow, CardTable
from blackjack_trainer.presentation.hand_labels import format_hand_total
from blackjack_trainer.rules import DealerProcedure, RuleSet, SurrenderRule
from blackjack_trainer.storage.models import UserDocument
from blackjack_trainer.telegram.callbacks import BotCallback
from blackjack_trainer.telegram.screens import Button, Screen
from blackjack_trainer.telegram.texts import TextCatalog


_DISPLAY_SUITS = ("♠", "♥", "♦", "♣")


def _card_label(card: CardValue, question_number: int, position: int) -> str:
    """Stable decorative suit; this does not add a physical card identity."""
    rank = "A" if card == 11 else str(card)
    return rank + _DISPLAY_SUITS[(question_number - 1 + position) % len(_DISPLAY_SUITS)]


def _rule_summary(rules: RuleSet, texts: TextCatalog) -> list[str]:
    """Session-start rules; they are not repeated when a question is rerendered."""
    t = texts.text

    def yesno(value: bool) -> str:
        return t("yes" if value else "no")

    double = (t("any") if rules.double_totals == tuple(range(4, 22)) else
              ",".join(map(str, rules.double_totals)) if rules.double_totals else t("none"))
    lines = [t("practice_rules", soft17="H17" if rules.dealer_hit_soft_17 else "S17",
               procedure=t(f"value_{rules.dealer_procedure.value}"),
               payout=f"{rules.blackjack_payout.numerator}:{rules.blackjack_payout.denominator}"),
             t("practice_double_rules", totals=double, soft=yesno(rules.double_soft_hands),
               after_split=yesno(rules.double_after_split)),
             t("practice_split_rules", maximum=rules.max_split_hands, resplit=yesno(rules.resplit_pairs),
               aces=yesno(rules.resplit_aces), hit_aces=yesno(rules.hit_split_aces),
               natural=yesno(rules.blackjack_after_split)),
             t("practice_surrender_rules", surrender=t(f"value_{rules.surrender.value}", fallback=t("none")))]
    if rules.surrender is SurrenderRule.EARLY:
        lines.append(t("practice_early_rules", ace=yesno(rules.early_surrender_against_ace),
                       ten=yesno(rules.early_surrender_against_ten)))
    if rules.dealer_procedure is not DealerProcedure.HOLE_CARD_PEEK:
        lines.append(t("practice_loss_rules", policy=t(f"value_{rules.dealer_blackjack_loss.value}")))
    lines.append(t("practice_snapshot_note"))
    return lines


def _dealer_context(upcard: CardValue, rules: RuleSet, texts: TextCatalog) -> list[str]:
    """Keep the particular question's EV timing explicit without its rule block."""
    if upcard not in (10, 11):
        return []
    if rules.dealer_procedure is not DealerProcedure.HOLE_CARD_PEEK:
        return [texts.text("practice_blackjack_risk")]
    early = rules.surrender is SurrenderRule.EARLY and (
        rules.early_surrender_against_ace if upcard == 11 else rules.early_surrender_against_ten)
    return [texts.text("practice_before_peek" if early else "practice_peek_clear")]


def render_practice(
    document: UserDocument, texts: TextCatalog, *, notice: str | None = None, show_rules: bool = False,
) -> Screen:
    t = texts.text

    def button(label: str, action: str, argument: str = "") -> Button:
        return Button(label, BotCallback(document.revision, action, argument).encode())

    menu = button(t("main_menu"), "menu")
    settings = button(t("settings"), "settings", "0")
    snapshot = document.practice
    if snapshot is None or document.state.screen == "practice_setup":
        rows = []
        if snapshot is not None:
            rows.append((button(t("practice_resume"), "practice_resume"),))
        rows.extend(((button(t("practice_balanced"), "practice_start", "balanced"),),
                     (button(t("practice_random"), "practice_start", "random"),), (settings, menu)))
        return Screen(t("practice_setup") + ("\n\n" + t("practice_new_warning") if snapshot else ""),
                      tuple(rows), notice)

    exercise, rules = snapshot.exercise, snapshot.rules
    situation = exercise.situation
    total, soft = hand_state(situation.player_hand)
    cards = " ".join(f"[{_card_label(card, snapshot.question_number, position)}]"
                     for position, card in enumerate(situation.player_hand, start=1))
    dealer = _card_label(situation.dealer_upcard, snapshot.question_number, 0)
    lines = [t("practice_question", number=snapshot.question_number,
               mode=t(f"practice_mode_{snapshot.generator.mode.value}"),
               category=t(f"practice_category_{situation.category.value}")),
             t("practice_dealer", card=dealer),
             t("practice_player", cards=cards, total=format_hand_total(total, bool(soft)))]
    if show_rules:
        lines.extend(("", *_rule_summary(rules, texts)))
    lines.extend(_dealer_context(situation.dealer_upcard, rules, texts))

    rows = []
    feedback = snapshot.feedback
    if feedback is None:
        lines.extend(("", t("practice_choose")))
        actions = tuple(button(t(f"action_{action}"), "practice_answer", action)
                        for action in exercise.legal_actions)
        rows.extend(actions[index:index+2] for index in range(0, len(actions), 2))
    else:
        best = ", ".join(t(f"action_{action}") for action in feedback.best_actions)
        lines.extend(("", t("practice_correct" if feedback.is_correct else "practice_incorrect"),
                      t("practice_choice", action=t(f"action_{feedback.selected_action}")),
                      t("practice_best", actions=best), t("practice_ev_heading")))
        for action, ev in feedback.action_evs:
            marker = " ★" if action in feedback.best_actions else ""
            lines.append(f"{t(f'action_{action}')}: {ev:+.2%}{marker}")
        lines.append(t("practice_ev_loss", loss=f"{feedback.ev_loss * 100:.3f}"))
        rows.append((button(t("practice_next"), "practice_next"),))
    rows.extend(((button(t("practice_new"), "practice_setup"),), (settings, menu)))
    artwork = None
    if feedback is None:
        artwork = CardTable(
            title=t("practice_image_title", number=snapshot.question_number),
            dealer=CardRow(t("practice_image_dealer"), (situation.dealer_upcard,)),
            players=(CardRow(t("practice_image_player"), situation.player_hand,
                             total=format_hand_total(total, bool(soft)), active=True),),
            footer=t("practice_image_footer"),
        )
    return Screen("\n".join(lines), tuple(rows), notice, artwork)
