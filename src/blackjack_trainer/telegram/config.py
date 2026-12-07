"""Server configuration contains paths; the bot token stays in its own file."""

import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path


class ConfigError(ValueError):
    """Invalid configuration or unreadable credentials, without secret contents."""


@dataclass(frozen=True, slots=True)
class BotConfig:
    token_file: Path | None
    users_dir: Path
    cache_db: Path


def _path(value: object, *, relative_to: Path) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError("Configuration paths must be non-empty strings.")
    try:
        path = Path(value).expanduser()
        return (path if path.is_absolute() else relative_to / path).resolve()
    except (OSError, ValueError, RuntimeError) as error:
        raise ConfigError("Cannot resolve a configuration path.") from error


def load_config(
    config_file: Path | None = None, *, token_file: Path | None = None,
    users_dir: Path | None = None, cache_db: Path | None = None,
    data_dir: Path | None = None, environ: Mapping[str, str] | None = None,
) -> BotConfig:
    """Individual paths: CLI > environment > TOML > local data defaults.

    TOML-relative paths are anchored to its directory. CLI/environment-relative
    paths are anchored to the working directory. data_dir is a fallback base,
    not an override of explicitly configured users_dir/cache_db paths.
    """
    environment = os.environ if environ is None else environ
    current_directory = Path.cwd()
    source = config_file or environment.get("BLACKJACK_CONFIG")
    configured: dict[str, object] = {}
    source_directory = current_directory
    if source:
        source_path = _path(str(source), relative_to=current_directory)
        try:
            with source_path.open("rb") as handle:
                document = tomllib.load(handle)
        except (OSError, ValueError) as error:
            raise ConfigError("Cannot read bot configuration; check its path and TOML syntax.") from error
        if (set(document) - {"paths"} or not isinstance(document.get("paths", {}), dict)
                or set(document.get("paths", {})) - {"token_file", "users_dir", "cache_db"}):
            raise ConfigError("Bot configuration supports only token_file, users_dir and cache_db in [paths].")
        configured = document.get("paths", {})
        source_directory = source_path.parent
    base = _path(str(data_dir or environment.get("BLACKJACK_DATA_DIR") or "data"),
                 relative_to=current_directory)

    def select(name: str, explicit: Path | None, variable: str, default: Path | None) -> Path | None:
        if explicit is not None:
            return _path(str(explicit), relative_to=current_directory)
        if environment.get(variable):
            return _path(environment[variable], relative_to=current_directory)
        if name in configured:
            return _path(configured[name], relative_to=source_directory)
        return default

    selected_users = select("users_dir", users_dir, "BLACKJACK_USERS_DIR", base / "users")
    selected_cache = select("cache_db", cache_db, "BLACKJACK_CACHE_DB", base / "cache" / "estimations.sqlite3")
    # These defaults are always present; only the token file is optional.
    assert selected_users is not None and selected_cache is not None
    return BotConfig(select("token_file", token_file, "TELEGRAM_BOT_TOKEN_FILE", None),
                     selected_users, selected_cache)


def load_token(config: BotConfig, *, environ: Mapping[str, str] | None = None) -> str:
    """Read one token; an explicitly configured file never falls back silently.

    TELEGRAM_BOT_TOKEN remains a legacy development fallback only when no token
    file is configured. Neither configuration nor runtime persistence stores it.
    """
    if config.token_file is not None:
        try:
            token = config.token_file.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError) as error:
            raise ConfigError("Cannot read the bot token file; check its path and permissions.") from error
        if not token or any(character.isspace() for character in token):
            raise ConfigError("The bot token file must contain one non-empty token.")
        return token
    environment = os.environ if environ is None else environ
    token = environment.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        raise ConfigError("Configure a token_file, --token-file, or TELEGRAM_BOT_TOKEN_FILE before starting the bot.")
    return token
