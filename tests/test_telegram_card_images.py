"""Offline photo/text delivery and existing practice-state safeguards."""

import io
import json
import threading
import unittest
from datetime import UTC, datetime
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from blackjack_trainer.presentation.card_png import CardRenderingError, CardRow, CardTable, render_card_table
from blackjack_trainer.storage.json_store import JsonUserStore
from blackjack_trainer.telegram.screens import Button, Screen
from blackjack_trainer.telegram.service import FoundationService

HAS_IMAGES = find_spec('PIL') is not None and find_spec('aiogram') is not None
if HAS_IMAGES:
    from PIL import Image
    from aiogram import Bot
    from aiogram.methods import AnswerCallbackQuery, EditMessageReplyMarkup, EditMessageText, SendMessage, SendPhoto
    from aiogram.types import CallbackQuery, Chat, Message, Update, User
    from test_telegram_foundation import RecordingSession
    from test_telegram_practice import RecordingEvaluator, SeededSessions


@unittest.skipUnless(HAS_IMAGES, 'Install optional telegram/image dependencies')
class TelegramCardImageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        from blackjack_trainer.telegram.app import create_dispatcher
        pacing = patch('blackjack_trainer.telegram.delivery.delivery.interval', 0)
        pacing.start()
        self.addCleanup(pacing.stop)
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.store = JsonUserStore(self.root / 'users')
        self.evaluator = RecordingEvaluator()
        self.service = FoundationService(self.store, evaluator=self.evaluator)
        self.service.practice = SeededSessions(self.evaluator)
        self.dispatcher = create_dispatcher(self.service)
        self.session = RecordingSession()
        self.bot = Bot('123456:ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789', session=self.session)
        self.addAsyncCleanup(self.bot.session.close)
        self.sequence = 0
        self.table = CardTable('Practice - Question 1', CardRow('Dealer', (10,)),
                               (CardRow('Your hand', (11, 6), total='7/17', active=True),))

    async def message(self, text: str, user_id: int = 42):
        self.sequence += 1
        incoming = Message(message_id=self.sequence, date=datetime.now(UTC), chat=Chat(id=user_id, type='private'),
                           from_user=User(id=user_id, is_bot=False, first_name='Player'), text=text)
        await self.dispatcher.feed_update(self.bot, Update(update_id=self.sequence, message=incoming))
        return self.session.messages[-1]

    async def click(self, source, label: str, user_id: int = 42):
        self.sequence += 1
        selected = next(button for row in source.reply_markup.inline_keyboard for button in row
                        if button.text == label)
        query = CallbackQuery(id=str(self.sequence), from_user=User(id=user_id, is_bot=False, first_name='Player'),
                              chat_instance='test-chat', data=selected.callback_data, message=source)
        before = len(self.session.calls)
        await self.dispatcher.feed_update(self.bot, Update(update_id=self.sequence, callback_query=query))
        return self.session.calls[before:]

    async def start_question(self):
        setup = await self.message('/practice')
        calls = await self.click(setup, 'Start balanced session')
        return self.session.messages[-1], calls

    async def test_unanswered_question_sends_photo_then_full_text_and_retires_source_keyboard(self) -> None:
        question, calls = await self.start_question()
        self.assertEqual([type(call) for call in calls],
                         [AnswerCallbackQuery, SendPhoto, SendMessage, EditMessageReplyMarkup])
        photo = calls[1]
        self.assertIsNone(photo.caption)
        self.assertIsNone(photo.reply_markup)
        self.assertEqual(photo.photo.filename, 'practice-cards.png')
        with Image.open(io.BytesIO(photo.photo.data)) as image:
            self.assertEqual(image.format, 'PNG')
        self.assertTrue(question.reply_markup.inline_keyboard)
        self.assertIn('Dealer:', question.text)
        self.assertIn('You:', question.text)
        self.assertNotIn('Action EV', question.text)
        self.assertIn('Rules:', question.text)
        self.assertNotIn('Session:', question.text)
        self.assertIsNone(calls[-1].reply_markup)
        document = await self.store.get(42)
        artwork = self.service.render(document).cards
        self.assertEqual(artwork.dealer.cards, (document.practice.exercise.situation.dealer_upcard,))
        self.assertIsNone(artwork.dealer.total)
        self.assertEqual(artwork.players[0].cards, document.practice.exercise.situation.player_hand)
        saved = json.loads((self.root / 'users/42.json').read_text(encoding='utf-8'))
        self.assertIsNone(saved['practice']['feedback'])
        self.assertNotIn('card_table', saved)

    async def test_answer_edits_text_without_uploading_the_same_image_again(self) -> None:
        question, _ = await self.start_question()
        calls = await self.click(question, '🟩 Stand')
        self.assertEqual([type(call) for call in calls], [AnswerCallbackQuery, EditMessageText])
        feedback = self.session.messages[-1]
        self.assertIn('Action EV', feedback.text)
        self.assertIn('Your choice: 🟩 Stand', feedback.text)
        self.assertNotIn('Rules:', feedback.text)
        self.assertNotIn('Session:', feedback.text)
        self.assertEqual((await self.store.get(42)).practice.stats.answered, 1)
        self.assertIsNone(self.service.render(await self.store.get(42)).cards)

    async def test_next_question_gets_new_pair_and_only_then_retires_old_controls(self) -> None:
        question, _ = await self.start_question()
        await self.click(question, '🟩 Stand')
        feedback = self.session.messages[-1]
        calls = await self.click(feedback, 'Next question')
        self.assertEqual([type(call) for call in calls],
                         [AnswerCallbackQuery, SendPhoto, SendMessage, EditMessageReplyMarkup])
        self.assertEqual(calls[-1].message_id, feedback.message_id)
        self.assertIn('Question 2', self.session.messages[-1].text)
        self.assertNotIn('Rules:', self.session.messages[-1].text)
        self.assertNotIn('Session:', self.session.messages[-1].text)
        self.assertNotEqual(self.session.messages[-1].message_id, feedback.message_id)

    async def test_long_rule_feedback_text_is_not_truncated_to_photo_caption_limit(self) -> None:
        from blackjack_trainer.telegram.app import _send_screen
        full_text = 'Rules and feedback\n' + 'Long custom rule. ' * 100
        self.assertGreater(len(full_text), 1024)
        screen = Screen(full_text, ((Button('🟩 Stand', 'b:1:practice_answer:stand'),),), cards=self.table)
        await _send_screen(self.bot, 42, screen)
        self.assertIsInstance(self.session.calls[0], SendPhoto)
        self.assertIsNone(self.session.calls[0].caption)
        self.assertEqual(self.session.messages[-1].text, full_text)
        self.assertEqual(self.session.calls[-1].text, full_text)

    async def test_rendering_runs_outside_the_async_event_loop_thread(self) -> None:
        from blackjack_trainer.telegram.app import _send_screen
        loop_thread = threading.get_ident()
        observed_threads = []

        def capture(table):
            observed_threads.append(threading.get_ident())
            return render_card_table(table)

        with patch('blackjack_trainer.telegram.app.render_card_table', side_effect=capture):
            await _send_screen(self.bot, 42, Screen('Choose an action.', (), cards=self.table))
        self.assertTrue(observed_threads)
        self.assertTrue(all(thread != loop_thread for thread in observed_threads))

    async def test_renderer_dependency_error_falls_back_to_actionable_text(self) -> None:
        setup = await self.message('/practice')
        with patch('blackjack_trainer.telegram.app.render_card_table',
                   side_effect=CardRenderingError('Install optional rendering support')):
            with self.assertLogs('blackjack_trainer.telegram.app', level='WARNING'):
                calls = await self.click(setup, 'Start balanced session')
        self.assertFalse(any(isinstance(call, SendPhoto) for call in calls))
        self.assertIn('You:', self.session.messages[-1].text)
        self.assertIsNotNone(self.session.messages[-1].reply_markup)
        self.assertIsNone((await self.store.get(42)).practice.feedback)
        await self.click(self.session.messages[-1], '🟩 Stand')
        self.assertEqual((await self.store.get(42)).practice.stats.answered, 1)

    async def test_photo_delivery_failure_keeps_saved_question_playable(self) -> None:
        for failure in ('network', 'server', 'Bad Request: photo invalid'):
            with self.subTest(failure=failure):
                setup = await self.message('/practice')
                if (await self.store.get(42)).practice is not None:
                    await self.click(setup, 'New session')
                    setup = self.session.messages[-1]
                self.session.fail_next_photo = failure
                with self.assertLogs('blackjack_trainer.telegram.app', level='WARNING'):
                    calls = await self.click(setup, 'Start balanced session')
                self.assertTrue(any(isinstance(call, SendPhoto) for call in calls))
                self.assertTrue(any(isinstance(call, SendMessage) for call in calls))
                question = self.session.messages[-1]
                self.assertIn('Dealer:', question.text)
                self.assertIn('You:', question.text)
                self.assertIsNotNone(question.reply_markup)
                await self.click(question, '🟩 Stand')
                self.assertEqual((await self.store.get(42)).practice.stats.answered, 1)

    async def test_stale_question_refreshes_new_pair_without_regrading(self) -> None:
        old_question, _ = await self.start_question()
        await self.click(old_question, '🟩 Stand')
        await self.click(self.session.messages[-1], 'Next question')
        before = await self.store.get(42)
        calls = await self.click(old_question, '🟦 Hit')
        self.assertEqual(await self.store.get(42), before)
        self.assertTrue(any(isinstance(call, SendPhoto) for call in calls))
        self.assertFalse(any(isinstance(call, EditMessageText) for call in calls))
        self.assertIn('screen has changed', self.session.messages[-1].text)
        self.assertIn('Question 2', self.session.messages[-1].text)
        self.assertNotIn('Rules:', self.session.messages[-1].text)

    async def test_stale_feedback_is_sent_fresh_instead_of_beneath_an_old_image(self) -> None:
        old_question, _ = await self.start_question()
        await self.click(old_question, '🟩 Stand')
        await self.click(self.session.messages[-1], 'Next question')
        await self.click(self.session.messages[-1], '🟩 Stand')
        before = await self.store.get(42)
        calls = await self.click(old_question, '🟦 Hit')
        self.assertEqual(await self.store.get(42), before)
        self.assertTrue(any(isinstance(call, SendMessage) for call in calls))
        self.assertFalse(any(isinstance(call, (SendPhoto, EditMessageText)) for call in calls))
        self.assertIn('Question 2', self.session.messages[-1].text)

    async def test_deleted_feedback_source_recovers_without_regrading_or_reupload(self) -> None:
        question, _ = await self.start_question()
        self.session.fail_next_edit = 'Bad Request: message to edit not found'
        calls = await self.click(question, '🟩 Stand')
        self.assertTrue(any(isinstance(call, EditMessageText) for call in calls))
        self.assertTrue(any(isinstance(call, SendMessage) for call in calls))
        self.assertFalse(any(isinstance(call, SendPhoto) for call in calls))
        self.assertIn('Action EV', self.session.messages[-1].text)
        self.assertEqual((await self.store.get(42)).practice.stats.answered, 1)

    async def test_photo_origin_callback_sends_text_instead_of_editing_photo_as_text(self) -> None:
        question, _ = await self.start_question()
        photo = next(message for message in self.session.messages if message.photo)
        legacy_photo_control = photo.model_copy(update={'reply_markup': question.reply_markup})
        calls = await self.click(legacy_photo_control, '🟩 Stand')
        self.assertTrue(any(isinstance(call, SendMessage) for call in calls))
        self.assertFalse(any(isinstance(call, EditMessageText) for call in calls))
        self.assertIn('Action EV', self.session.messages[-1].text)

    async def test_keyboard_cleanup_failure_does_not_hide_delivered_next_question(self) -> None:
        question, _ = await self.start_question()
        await self.click(question, '🟩 Stand')
        self.session.fail_next_markup = "Bad Request: message can't be edited"
        await self.click(self.session.messages[-1], 'Next question')
        self.assertIn('Question 2', self.session.messages[-1].text)
        self.assertTrue(self.session.messages[-1].reply_markup.inline_keyboard)
        self.assertIsNone((await self.store.get(42)).practice.feedback)


if __name__ == '__main__':
    unittest.main()
