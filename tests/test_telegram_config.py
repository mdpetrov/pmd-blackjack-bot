"""Independent server paths and file-based credentials without live Telegram."""

import io
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

from blackjack_trainer.telegram.config import BotConfig, ConfigError, load_config, load_token


class BotConfigTests(unittest.TestCase):
    def test_local_defaults_remain_compatible(self) -> None:
        config = load_config(environ={})
        self.assertIsNone(config.token_file)
        self.assertEqual(config.users_dir, Path('data/users').resolve())
        self.assertEqual(config.cache_db, Path('data/cache/estimations.sqlite3').resolve())

    def test_toml_paths_are_relative_to_config_not_working_directory(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            config_file = root / 'bot.toml'
            config_file.write_text(
                '[paths]\ntoken_file="secrets/token"\nusers_dir="state/users"\ncache_db="cache/ev.sqlite3"\n',
                encoding='utf-8')
            config = load_config(config_file, environ={})
            self.assertEqual(config.token_file, root / 'secrets/token')
            self.assertEqual(config.users_dir, root / 'state/users')
            self.assertEqual(config.cache_db, root / 'cache/ev.sqlite3')

    def test_cli_and_environment_override_individual_paths(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / 'bot.toml'
            source.write_text('[paths]\ntoken_file="secret"\nusers_dir="users"\ncache_db="cache.db"\n',
                              encoding='utf-8')
            environment = {'BLACKJACK_CONFIG': str(source),
                           'TELEGRAM_BOT_TOKEN_FILE': str(root / 'env-token'),
                           'BLACKJACK_USERS_DIR': str(root / 'env-users'),
                           'BLACKJACK_CACHE_DB': str(root / 'env-cache.db')}
            config = load_config(token_file=root / 'cli-token', users_dir=root / 'cli-users',
                                 environ=environment)
            self.assertEqual(config.token_file, root / 'cli-token')
            self.assertEqual(config.users_dir, root / 'cli-users')
            self.assertEqual(config.cache_db, root / 'env-cache.db')
            env_only = load_config(environ=environment)
            self.assertEqual(env_only.token_file, root / 'env-token')
            self.assertEqual(env_only.users_dir, root / 'env-users')

    def test_data_directory_is_only_fallback_for_unspecified_paths(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / 'bot.toml'
            source.write_text('[paths]\nusers_dir="chosen/users"\n', encoding='utf-8')
            config = load_config(source, data_dir=root / 'fallback', environ={})
            self.assertEqual(config.users_dir, root / 'chosen/users')
            self.assertEqual(config.cache_db, root / 'fallback/cache/estimations.sqlite3')

    def test_bad_configuration_has_clean_errors_without_file_contents(self) -> None:
        with TemporaryDirectory() as temporary:
            source = Path(temporary) / 'bot.toml'
            for contents in ('[paths', '[paths]\ntoken_file=42', '[paths]\nusers_dir=""',
                             '[paths]\nunknown="private-value"', '[unexpected]\ntoken="private-value"'):
                with self.subTest(contents=contents):
                    source.write_text(contents, encoding='utf-8')
                    with self.assertRaises(ConfigError) as error:
                        load_config(source, environ={})
                    self.assertNotIn('private-value', str(error.exception))
            with self.assertRaises(ConfigError):
                load_config(Path(temporary) / 'missing.toml', environ={})

    def test_token_file_is_used_without_modification(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            token_file = root / 'token'
            contents = b'123456:example-test-token\r\n'
            token_file.write_bytes(contents)
            config = BotConfig(token_file, root / 'users', root / 'cache.db')
            self.assertEqual(load_token(config, environ={'TELEGRAM_BOT_TOKEN': 'other-token'}),
                             '123456:example-test-token')
            self.assertEqual(token_file.read_bytes(), contents)

    def test_bad_token_file_never_falls_back_to_environment_or_echoes_contents(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            token_file = root / 'token'
            config = BotConfig(token_file, root / 'users', root / 'cache.db')
            for contents in (None, b'', b'private-first\nprivate-second', b'\xff'):
                with self.subTest(contents=contents):
                    if contents is not None:
                        token_file.write_bytes(contents)
                    with self.assertRaises(ConfigError) as error:
                        load_token(config, environ={'TELEGRAM_BOT_TOKEN': 'fallback-secret'})
                    self.assertNotIn('private-first', str(error.exception))
                    self.assertNotIn('fallback-secret', str(error.exception))

    def test_legacy_token_environment_is_only_used_without_a_file(self) -> None:
        config = load_config(environ={})
        self.assertEqual(load_token(config, environ={'TELEGRAM_BOT_TOKEN': ' legacy-token '}), 'legacy-token')
        with self.assertRaises(ConfigError):
            load_token(config, environ={})


@unittest.skipUnless(find_spec('aiogram') is not None, 'Install telegram extra for startup checks')
class BotFileStartupTests(unittest.TestCase):
    def setUp(self) -> None:
        self.environment = patch.dict(os.environ, {
            'TELEGRAM_BOT_TOKEN': '', 'TELEGRAM_BOT_TOKEN_FILE': '', 'BLACKJACK_CONFIG': '',
            'BLACKJACK_USERS_DIR': '', 'BLACKJACK_CACHE_DB': '', 'BLACKJACK_DATA_DIR': '',
        })
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def test_check_uses_separate_paths_without_reading_or_creating_secrets(self) -> None:
        from blackjack_trainer.cli import main
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / 'bot.toml'
            source.write_text('[paths]\ntoken_file="secrets/token"\nusers_dir="state/users"\n'
                              'cache_db="cached/estimations.sqlite3"\n', encoding='utf-8')
            with patch('blackjack_trainer.telegram.cli.load_token') as read_secret:
                with patch('blackjack_trainer.telegram.app.run_bot') as network, redirect_stdout(io.StringIO()):
                    self.assertEqual(main(['bot', '--config', str(source), '--check']), 0)
                network.assert_not_called()
                read_secret.assert_not_called()
            self.assertTrue((root / 'cached/estimations.sqlite3').is_file())
            self.assertFalse((root / 'secrets').exists())
            self.assertFalse((root / 'state').exists())

    def test_start_passes_file_token_to_transport_but_never_persists_it(self) -> None:
        from blackjack_trainer.cli import main
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            secret = root / 'secrets/token'
            secret.parent.mkdir()
            secret.write_text('123456:example-test-token\n', encoding='utf-8')
            with patch('blackjack_trainer.telegram.app.run_bot', new_callable=AsyncMock) as transport:
                self.assertEqual(main(['bot', '--token-file', str(secret), '--users-dir', str(root / 'users'),
                                       '--cache-db', str(root / 'cache/ev.sqlite3')]), 0)
            self.assertEqual(transport.await_count, 1)
            self.assertEqual(transport.await_args.args[0], '123456:example-test-token')
            self.assertEqual(transport.await_args.args[1].store.directory, root / 'users')
            self.assertTrue((root / 'cache/ev.sqlite3').is_file())
            self.assertFalse(list((root / 'users').glob('*.json')))
            self.assertEqual(secret.read_text(encoding='utf-8'), '123456:example-test-token\n')

    def test_unreadable_token_file_fails_cleanly_before_data_initialization(self) -> None:
        from blackjack_trainer.cli import main
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            error = io.StringIO()
            with redirect_stderr(error), self.assertRaises(SystemExit) as exited:
                main(['bot', '--token-file', str(root / 'missing'), '--data-dir', str(root / 'data')])
            self.assertEqual(exited.exception.code, 2)
            self.assertNotIn('Traceback', error.getvalue())
            self.assertFalse((root / 'data').exists())


if __name__ == '__main__':
    unittest.main()
