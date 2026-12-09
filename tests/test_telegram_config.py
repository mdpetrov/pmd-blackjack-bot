"""Strict environment-only startup configuration, without live Telegram."""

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


def environment(
    users: str = "user documents", cache: str = "separate cache/ev.db"
) -> dict[str, str]:
    return {
        "BLACKJACK_USERS_DIR": users,
        "BLACKJACK_CACHE_DB": cache,
        "TELEGRAM_BOT_TOKEN": "123456:example-test-token",
    }


class BotConfigTests(unittest.TestCase):
    def test_environment_paths_with_spaces_are_used_independently(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = load_config(
                environ=environment(str(root / "user documents"), str(root / "cache/ev.db"))
            )
            self.assertEqual(config.users_dir, root / "user documents")
            self.assertEqual(config.cache_db, root / "cache/ev.db")

    def test_missing_storage_variables_have_no_defaults(self) -> None:
        for missing in ("BLACKJACK_USERS_DIR", "BLACKJACK_CACHE_DB"):
            values = environment()
            del values[missing]
            with self.subTest(missing=missing), self.assertRaises(ConfigError) as error:
                load_config(environ=values)
            self.assertIn(missing, str(error.exception))
        with self.assertRaises(ConfigError):
            load_config(environ={})

    def test_removed_data_directory_cannot_supply_missing_storage_paths(self) -> None:
        with self.assertRaises(ConfigError):
            load_config(environ={"BLACKJACK_DATA_DIR": "unused"})
        values = environment()
        values["BLACKJACK_DATA_DIR"] = "ignored fallback"
        self.assertEqual(load_config(environ=values), load_config(environ=environment()))

    def test_relative_paths_use_working_directory_and_dollar_values_are_literal(
        self,
    ) -> None:
        config = load_config(
            environ=environment("relative users/$UNEXPANDED", "relative cache/ev.db")
        )
        self.assertEqual(config.users_dir, Path("relative users/$UNEXPANDED").resolve())
        self.assertEqual(config.cache_db, Path("relative cache/ev.db").resolve())

    def test_home_paths_expand(self) -> None:
        with (
            TemporaryDirectory() as temporary,
            patch.dict(os.environ, {"HOME": temporary, "USERPROFILE": temporary}),
        ):
            config = load_config(environ=environment("~/users"))
        self.assertEqual(config.users_dir, Path(temporary) / "users")

    def test_blank_and_invalid_storage_values_have_safe_errors(self) -> None:
        for variable in ("BLACKJACK_USERS_DIR", "BLACKJACK_CACHE_DB"):
            for value in ("", " ", "\t", "private-path\x00bad"):
                values = environment()
                values[variable] = value
                with (
                    self.subTest(variable=variable, value=value),
                    self.assertRaises(ConfigError) as error,
                ):
                    load_config(environ=values)
                self.assertNotIn("private-path", str(error.exception))

    def test_old_config_and_token_file_variables_are_not_read(self) -> None:
        values = environment()
        values.update(
            BLACKJACK_CONFIG="does-not-exist.toml",
            TELEGRAM_BOT_TOKEN_FILE="does-not-exist-token",
        )
        self.assertEqual(load_config(environ=values), load_config(environ=environment()))
        with self.assertRaises(ConfigError):
            load_token(environ={"TELEGRAM_BOT_TOKEN_FILE": "does-not-exist-token"})

    def test_environment_token_is_stripped_and_never_part_of_config(self) -> None:
        values = environment()
        token = values["TELEGRAM_BOT_TOKEN"]
        values["TELEGRAM_BOT_TOKEN"] = " \t" + token + "\n"
        self.assertEqual(load_token(environ=values), token)
        config = load_config(environ=values)
        self.assertNotIn(token, repr(config))
        self.assertFalse(hasattr(config, "token"))
        self.assertFalse(hasattr(config, "token_file"))

    def test_missing_empty_and_multiline_tokens_have_safe_errors(self) -> None:
        for values in (
            {},
            {"TELEGRAM_BOT_TOKEN": ""},
            {"TELEGRAM_BOT_TOKEN": "  "},
            {"TELEGRAM_BOT_TOKEN": "private-first\nprivate-second"},
            {"TELEGRAM_BOT_TOKEN": "private-first private-second"},
        ):
            with (
                self.subTest(present=bool(values)),
                self.assertRaises(ConfigError) as error,
            ):
                load_token(environ=values)
            self.assertNotIn("private-first", str(error.exception))
            self.assertIn("TELEGRAM_BOT_TOKEN", str(error.exception))

    def test_environment_example_lists_only_three_required_variables(self) -> None:
        example = (Path(__file__).resolve().parents[1] / "env.example").read_text(encoding="utf-8")
        variables = {
            line.split("=", 1)[0].strip()
            for line in example.splitlines()
            if line.strip() and not line.lstrip().startswith("#") and "=" in line
        }
        self.assertEqual(variables, set(environment()))
        for legacy in ("BLACKJACK_CONFIG", "TOKEN_FILE", ".toml", "BLACKJACK_DATA_DIR"):
            self.assertNotIn(legacy, example)


@unittest.skipUnless(
    find_spec("aiogram") is not None, "Install bot dependencies for startup checks"
)
class BotEnvironmentStartupTests(unittest.TestCase):
    def setUp(self) -> None:
        self.environment = patch.dict(os.environ, {}, clear=True)
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def test_check_validates_all_environment_values_without_network_or_printing_token(
        self,
    ) -> None:
        from blackjack_trainer.cli import main

        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            users, cache = root / "user documents", root / "separate cache/ev.sqlite3"
            values = environment(str(users), str(cache))
            output = io.StringIO()
            with (
                patch.dict(os.environ, values),
                patch("blackjack_trainer.telegram.cli.load_token", wraps=load_token) as read_secret,
            ):
                with (
                    patch("blackjack_trainer.telegram.app.run_bot") as network,
                    redirect_stdout(output),
                ):
                    self.assertEqual(main(["bot", "--check"]), 0)
                network.assert_not_called()
                read_secret.assert_called_once_with()
            self.assertTrue(cache.is_file())
            self.assertFalse(users.exists())
            self.assertIn(str(users), output.getvalue())
            self.assertIn(str(cache), output.getvalue())
            self.assertNotIn(values["TELEGRAM_BOT_TOKEN"], output.getvalue())

    def test_actual_json_and_sqlite_read_write_use_environment_locations(self) -> None:
        from blackjack_trainer.rules import DEFAULT_RULES
        from blackjack_trainer.telegram.cli import initialize

        async def exercise(config):
            service, cache = await initialize(config)
            try:
                await service.command(42, "start")
                self.assertEqual((await service.store.get(42)).user_id, 42)
                await cache.put("env-test", DEFAULT_RULES, {"total": 12}, {"ev": 0.25})
                self.assertEqual(
                    await cache.get("env-test", DEFAULT_RULES, {"total": 12}),
                    {"ev": 0.25},
                )
            finally:
                await service.aclose()

        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            users, cache = (
                root / "private user states",
                root / "separate cache/estimations.sqlite3",
            )
            values = environment(str(users), str(cache))
            values["BLACKJACK_DATA_DIR"] = str(root / "unused fallback")
            with patch.dict(os.environ, values):
                asyncio.run(exercise(load_config()))
            self.assertTrue((users / "42.json").is_file())
            self.assertTrue(cache.is_file())
            self.assertFalse((root / "unused fallback").exists())

    def test_start_passes_environment_token_and_paths_but_never_persists_token(
        self,
    ) -> None:
        from blackjack_trainer.cli import main

        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            users, cache = root / "user documents", root / "separate cache/ev.sqlite3"
            values = environment(str(users), str(cache))

            async def transport_check(received_token, service):
                self.assertEqual(received_token, values["TELEGRAM_BOT_TOKEN"])
                self.assertEqual(service.store.directory, users)
                await service.command(42, "start")

            output = io.StringIO()
            with (
                patch.dict(os.environ, values),
                patch(
                    "blackjack_trainer.telegram.app.run_bot",
                    new_callable=AsyncMock,
                    side_effect=transport_check,
                ) as transport,
                redirect_stdout(output),
            ):
                self.assertEqual(main(["bot"]), 0)
            self.assertEqual(transport.await_count, 1)
            self.assertTrue(cache.is_file())
            self.assertNotIn(values["TELEGRAM_BOT_TOKEN"], output.getvalue())
            for path in root.rglob("*"):
                if path.is_file():
                    self.assertNotIn(values["TELEGRAM_BOT_TOKEN"].encode(), path.read_bytes())

    def test_every_missing_or_blank_variable_fails_before_initialization_for_start_and_check(
        self,
    ) -> None:
        from blackjack_trainer.cli import main

        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            valid = environment(str(root / "users"), str(root / "cache/ev.db"))
            for variable in valid:
                for invalid in (None, "", " ", "\t"):
                    for arguments in (["bot"], ["bot", "--check"]):
                        values = dict(valid)
                        if invalid is None:
                            del values[variable]
                        else:
                            values[variable] = invalid
                        with self.subTest(variable=variable, invalid=invalid, arguments=arguments):
                            error = io.StringIO()
                            with patch.dict(os.environ, values, clear=True):
                                with patch(
                                    "blackjack_trainer.telegram.cli.initialize"
                                ) as initialize:
                                    with (
                                        patch(
                                            "blackjack_trainer.telegram.app.run_bot"
                                        ) as transport,
                                        redirect_stderr(error),
                                        self.assertRaises(SystemExit) as exited,
                                    ):
                                        main(arguments)
                                    transport.assert_not_called()
                                initialize.assert_not_called()
                            self.assertEqual(exited.exception.code, 2)
                            self.assertIn(variable, error.getvalue())
                            self.assertNotIn(valid["TELEGRAM_BOT_TOKEN"], error.getvalue())
            self.assertEqual(list(root.iterdir()), [])

    def test_removed_configuration_and_storage_cli_flags_cannot_bypass_environment(
        self,
    ) -> None:
        from blackjack_trainer.cli import main

        for option in (
            "--config",
            "--token-file",
            "--users-dir",
            "--cache-db",
            "--data-dir",
        ):
            with (
                self.subTest(option=option),
                patch("blackjack_trainer.telegram.cli.initialize") as initialize,
            ):
                with (
                    redirect_stderr(io.StringIO()),
                    self.assertRaises(SystemExit) as error,
                ):
                    main(["bot", option, "unused-path", "--check"])
                self.assertEqual(error.exception.code, 2)
                initialize.assert_not_called()


if __name__ == "__main__":
    unittest.main()
