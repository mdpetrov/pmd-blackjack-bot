"""Environment-based server configuration supplied by the process manager."""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path


class ConfigError(ValueError):
    """Invalid configuration, with diagnostics that never include secrets."""


@dataclass(frozen=True, slots=True)
class BotConfig:
    """Resolved storage paths only; credentials are never retained here."""

    users_dir: Path
    cache_db: Path


def _path(value: str, *, relative_to: Path) -> Path:
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ConfigError("Configuration paths must be non-empty strings without NUL characters.")
    try:
        path = Path(value).expanduser()
        return (path if path.is_absolute() else relative_to / path).resolve()
    except (OSError, ValueError, RuntimeError) as error:
        raise ConfigError("Cannot resolve a configuration path.") from error


def load_config(
    *, users_dir: Path | None = None, cache_db: Path | None = None,
    data_dir: Path | None = None, environ: Mapping[str, str] | None = None,
) -> BotConfig:
    """Resolve storage paths: CLI > environment > local data defaults.

    systemd's EnvironmentFile supplies environment variables; this application
    does not parse env files. Relative paths resolve from the working directory.
    BLACKJACK_DATA_DIR (default: data) is a fallback base only. Dollar expressions
    are literal path text, not references to other environment variables.
    """
    environment = os.environ if environ is None else environ
    current_directory = Path.cwd()
    base = _path(str(data_dir) if data_dir is not None else environment.get("BLACKJACK_DATA_DIR", "data"),
                 relative_to=current_directory)

    def select(explicit: Path | None, variable: str, default: Path) -> Path:
        value = str(explicit) if explicit is not None else environment.get(variable, str(default))
        return _path(value, relative_to=current_directory)

    return BotConfig(
        users_dir=select(users_dir, "BLACKJACK_USERS_DIR", base / "users"),
        cache_db=select(cache_db, "BLACKJACK_CACHE_DB", base / "cache" / "estimations.sqlite3"),
    )


def load_token(*, environ: Mapping[str, str] | None = None) -> str:
    """Read TELEGRAM_BOT_TOKEN without persisting or displaying its contents."""
    environment = os.environ if environ is None else environ
    token = environment.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token or any(character.isspace() for character in token):
        raise ConfigError("Set TELEGRAM_BOT_TOKEN to one non-empty token before starting the bot.")
    return token
