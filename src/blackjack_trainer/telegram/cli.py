"""Long-polling entry point; --check validates the foundation without a token."""

import argparse
import asyncio
import logging
import sqlite3
from collections.abc import Sequence
from pathlib import Path

from blackjack_trainer.storage.cache import EstimationCache
from blackjack_trainer.practice.async_service import CachedEvaluator
from blackjack_trainer.storage.json_store import JsonUserStore
from blackjack_trainer.telegram.config import BotConfig, ConfigError, load_config, load_token
from blackjack_trainer.telegram.service import FoundationService


async def initialize(config: BotConfig) -> tuple[FoundationService, EstimationCache]:
    """Only the SQL estimation cache is initialized; user JSON is on-demand."""
    cache = EstimationCache(config.cache_db)
    await cache.initialize()
    return FoundationService(JsonUserStore(config.users_dir), evaluator=CachedEvaluator(cache)), cache


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="blackjack_trainer bot", description="Run the Telegram bot foundation.")
    parser.add_argument("--config", type=Path, help="server TOML config path (or BLACKJACK_CONFIG)")
    parser.add_argument("--token-file", type=Path, help="separate file containing only the bot token")
    parser.add_argument("--users-dir", type=Path, help="directory for user JSON documents")
    parser.add_argument("--cache-db", type=Path, help="SQLite estimation-cache file")
    parser.add_argument("--data-dir", type=Path,
                        help="fallback base for unspecified user/cache paths (default: data)")
    parser.add_argument("--check", action="store_true", help="validate startup locally; no token or Telegram calls")
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        from blackjack_trainer.telegram.app import create_dispatcher, run_bot
        from aiogram.exceptions import TelegramAPIError
        from aiogram.utils.token import TokenValidationError
    except ImportError:
        parser.exit(2, "Telegram dependencies are missing. Install: python -m pip install -e '.[telegram]'\n")
    try:
        config = load_config(args.config, token_file=args.token_file, users_dir=args.users_dir,
                             cache_db=args.cache_db, data_dir=args.data_dir)
        token = "" if args.check else load_token(config)
    except ConfigError as error:
        parser.exit(2, f"{error}\n")

    async def start() -> None:
        service, cache = await initialize(config)
        try:
            if args.check:
                dispatcher = create_dispatcher(service)
                await dispatcher.storage.close()
                print(f"Foundation ready. JSON users: {service.store.directory.resolve()}")
                print(f"Estimation cache: {cache.path.resolve()}")
                if config.token_file is not None:
                    print("Token source: separate file (not read by --check).")
                print("No Telegram connection made. Practice is available; game and tables are not connected yet.")
                return
            await run_bot(token, service)
        finally:
            await service.aclose()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        asyncio.run(start())
    except KeyboardInterrupt:
        return 0
    except (OSError, sqlite3.Error, ValueError, TokenValidationError, TelegramAPIError) as error:
        # Never echo bot tokens or request URLs in startup diagnostics.
        parser.exit(2, f"Bot startup failed ({type(error).__name__}). Check token format and data directory.\n")
    return 0
