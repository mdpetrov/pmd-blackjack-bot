"""Environment-only configuration and isolated startup, without live Telegram."""

import asyncio
import io
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

from blackjack_trainer.telegram.config import ConfigError, load_config, load_token


class BotConfigTests(unittest.TestCase):
    def test_local_defaults_remain_compatible(self) -> None:
        config = load_config(environ={})
        self.assertEqual(config.users_dir, Path('data/users').resolve())
        self.assertEqual(config.cache_db, Path('data/cache/estimations.sqlite3').resolve())

    def test_environment_paths_with_spaces_are_used_independently(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = load_config(environ={
                'BLACKJACK_USERS_DIR': str(root / 'user documents'),
                'BLACKJACK_CACHE_DB': str(root / 'separate cache/ev.sqlite3'),
            })
            self.assertEqual(config.users_dir, root / 'user documents')
            self.assertEqual(config.cache_db, root / 'separate cache/ev.sqlite3')

    def test_cli_overrides_each_environment_path(self) -> None:
        config = load_config(users_dir=Path('cli/users'), environ={
            'BLACKJACK_USERS_DIR': 'env/users', 'BLACKJACK_CACHE_DB': 'env/cache.sqlite3',
        })
        self.assertEqual(config.users_dir, Path('cli/users').resolve())
        self.assertEqual(config.cache_db, Path('env/cache.sqlite3').resolve())
        self.assertEqual(load_config(cache_db=Path('cli/cache.db'), environ={
            'BLACKJACK_CACHE_DB': 'env/cache.db',
        }).cache_db, Path('cli/cache.db').resolve())

    def test_data_directory_is_only_fallback_for_unspecified_paths(self) -> None:
        config = load_config(data_dir=Path('cli/base'), environ={
            'BLACKJACK_DATA_DIR': 'env/base', 'BLACKJACK_USERS_DIR': 'env/users',
        })
        self.assertEqual(config.users_dir, Path('env/users').resolve())
        self.assertEqual(config.cache_db, Path('cli/base/cache/estimations.sqlite3').resolve())
        fallback = load_config(environ={'BLACKJACK_DATA_DIR': 'env/base'})
        self.assertEqual(fallback.users_dir, Path('env/base/users').resolve())
        self.assertEqual(fallback.cache_db, Path('env/base/cache/estimations.sqlite3').resolve())

    def test_relative_paths_use_working_directory_and_dollar_values_are_literal(self) -> None:
        config = load_config(environ={
            'BLACKJACK_USERS_DIR': 'relative users/$BLACKJACK_DATA_DIR',
            'BLACKJACK_CACHE_DB': 'relative cache/ev.db', 'BLACKJACK_DATA_DIR': 'unused',
        })
        self.assertEqual(config.users_dir, Path('relative users/$BLACKJACK_DATA_DIR').resolve())
        self.assertEqual(config.cache_db, Path('relative cache/ev.db').resolve())

    def test_home_paths_expand(self) -> None:
        with TemporaryDirectory() as temporary, patch.dict(os.environ, {
            'HOME': temporary, 'USERPROFILE': temporary,
        }):
            config = load_config(environ={'BLACKJACK_USERS_DIR': '~/users'})
        self.assertEqual(config.users_dir, Path(temporary) / 'users')

    def test_explicit_blank_and_invalid_paths_fail_without_echoing_values(self) -> None:
        for variable in ('BLACKJACK_USERS_DIR', 'BLACKJACK_CACHE_DB', 'BLACKJACK_DATA_DIR'):
            for value in ('', ' ', '\t', 'private-path\x00bad'):
                with self.subTest(variable=variable, value=value), self.assertRaises(ConfigError) as error:
                    load_config(environ={variable: value})
                self.assertNotIn('private-path', str(error.exception))

    def test_old_config_and_token_file_variables_are_not_read(self) -> None:
        config = load_config(environ={
            'BLACKJACK_CONFIG': 'does-not-exist.toml',
            'TELEGRAM_BOT_TOKEN_FILE': 'does-not-exist-token',
        })
        self.assertEqual(config, load_config(environ={}))
        with self.assertRaises(ConfigError):
            load_token(environ={'TELEGRAM_BOT_TOKEN_FILE': 'does-not-exist-token'})

    def test_environment_token_is_stripped_and_never_part_of_config(self) -> None:
        token = '123456:example-test-token'
        environment = {'TELEGRAM_BOT_TOKEN': ' \t' + token + '\n'}
        self.assertEqual(load_token(environ=environment), token)
        config = load_config(environ=environment)
        self.assertNotIn(token, repr(config))
        self.assertFalse(hasattr(config, 'token'))
        self.assertFalse(hasattr(config, 'token_file'))

    def test_missing_empty_and_multiline_tokens_have_safe_errors(self) -> None:
        for environment in ({}, {'TELEGRAM_BOT_TOKEN': ''}, {'TELEGRAM_BOT_TOKEN': '  '},
                            {'TELEGRAM_BOT_TOKEN': 'private-first\nprivate-second'},
                            {'TELEGRAM_BOT_TOKEN': 'private-first private-second'}):
            with self.subTest(present=bool(environment)), self.assertRaises(ConfigError) as error:
                load_token(environ=environment)
            self.assertNotIn('private-first', str(error.exception))
            self.assertIn('TELEGRAM_BOT_TOKEN', str(error.exception))

    def test_environment_example_lists_required_settings_without_legacy_sources(self) -> None:
        example = (Path(__file__).resolve().parents[1] / 'env.example').read_text(encoding='utf-8')
        variables = {line.split('=', 1)[0].strip() for line in example.splitlines()
                     if line.strip() and not line.lstrip().startswith('#') and '=' in line}
        self.assertEqual(variables, {'TELEGRAM_BOT_TOKEN', 'BLACKJACK_USERS_DIR', 'BLACKJACK_CACHE_DB'})
        self.assertIn('BLACKJACK_DATA_DIR', example)
        for legacy in ('BLACKJACK_CONFIG', 'TOKEN_FILE', '.toml'):
            self.assertNotIn(legacy, example)


@unittest.skipUnless(find_spec('aiogram') is not None, 'Install bot dependencies for startup checks')
class BotEnvironmentStartupTests(unittest.TestCase):
    def setUp(self) -> None:
        self.environment = patch.dict(os.environ, {}, clear=True)
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def test_check_uses_environment_paths_without_loading_token_or_connecting(self) -> None:
        from blackjack_trainer.cli import main
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            users, cache = root / 'user documents', root / 'separate cache/ev.sqlite3'
            output = io.StringIO()
            with patch.dict(os.environ, {'BLACKJACK_USERS_DIR': str(users), 'BLACKJACK_CACHE_DB': str(cache)}):
                with patch('blackjack_trainer.telegram.cli.load_token') as read_secret:
                    with patch('blackjack_trainer.telegram.app.run_bot') as network, redirect_stdout(output):
                        self.assertEqual(main(['bot', '--check']), 0)
                    network.assert_not_called()
                    read_secret.assert_not_called()
            self.assertTrue(cache.is_file())
            self.assertFalse(users.exists())
            self.assertIn(str(users), output.getvalue())
            self.assertIn(str(cache), output.getvalue())

    def test_actual_json_and_sqlite_read_write_use_environment_locations(self) -> None:
        from blackjack_trainer.rules import DEFAULT_RULES
        from blackjack_trainer.telegram.cli import initialize

        async def exercise(config):
            service, cache = await initialize(config)
            try:
                await service.command(42, 'start')
                self.assertEqual((await service.store.get(42)).user_id, 42)
                await cache.put('env-test', DEFAULT_RULES, {'total': 12}, {'ev': 0.25})
                self.assertEqual(await cache.get('env-test', DEFAULT_RULES, {'total': 12}), {'ev': 0.25})
            finally:
                await service.aclose()

        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            users, cache = root / 'private user states', root / 'separate cache/estimations.sqlite3'
            fallback = root / 'unused fallback'
            with patch.dict(os.environ, {
                'BLACKJACK_USERS_DIR': str(users), 'BLACKJACK_CACHE_DB': str(cache),
                'BLACKJACK_DATA_DIR': str(fallback),
            }):
                asyncio.run(exercise(load_config()))
            self.assertTrue((users / '42.json').is_file())
            self.assertTrue(cache.is_file())
            self.assertFalse(fallback.exists())

    def test_start_passes_environment_token_and_paths_but_never_persists_token(self) -> None:
        from blackjack_trainer.cli import main
        token = '123456:example-test-token'
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            users, cache = root / 'user documents', root / 'separate cache/ev.sqlite3'

            async def transport_check(received_token, service):
                self.assertEqual(received_token, token)
                self.assertEqual(service.store.directory, users)
                await service.command(42, 'start')

            output = io.StringIO()
            with patch.dict(os.environ, {
                'TELEGRAM_BOT_TOKEN': token, 'BLACKJACK_USERS_DIR': str(users), 'BLACKJACK_CACHE_DB': str(cache),
            }):
                with patch('blackjack_trainer.telegram.app.run_bot', new_callable=AsyncMock,
                           side_effect=transport_check) as transport, redirect_stdout(output):
                    self.assertEqual(main(['bot']), 0)
            self.assertEqual(transport.await_count, 1)
            self.assertTrue(cache.is_file())
            self.assertNotIn(token, output.getvalue())
            for path in root.rglob('*'):
                if path.is_file():
                    self.assertNotIn(token.encode(), path.read_bytes())

    def test_missing_token_fails_before_initializing_data(self) -> None:
        from blackjack_trainer.cli import main
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exited:
                main(['bot', '--data-dir', str(root / 'data')])
            self.assertEqual(exited.exception.code, 2)
            self.assertFalse((root / 'data').exists())

    def test_removed_toml_and_token_file_cli_options_are_rejected(self) -> None:
        from blackjack_trainer.cli import main
        for option in ('--config', '--token-file'):
            with self.subTest(option=option), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
                main(['bot', option, 'unused-path', '--check'])
            self.assertEqual(error.exception.code, 2)

    def test_empty_or_whitespace_cli_paths_are_rejected_before_initialization(self) -> None:
        from blackjack_trainer.cli import main
        for option in ('--users-dir', '--cache-db', '--data-dir'):
            for value in ('', ' ', '\t'):
                with self.subTest(option=option, value=value):
                    with patch('blackjack_trainer.telegram.cli.initialize') as initialize:
                        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
                            main(['bot', option, value, '--check'])
                    self.assertEqual(error.exception.code, 2)
                    initialize.assert_not_called()


if __name__ == '__main__':
    unittest.main()
