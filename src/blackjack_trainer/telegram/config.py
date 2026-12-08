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


def load_config(*, environ: Mapping[str, str] | None = None) -> BotConfig:
    """Resolve both required storage paths from the environment.

    systemd's EnvironmentFile supplies environment variables; this application
    does not parse env files. Relative paths resolve from the working directory.
    Dollar expressions are literal path text, not references to other variables.
    """
    environment = os.environ if environ is None else environ
    current_directory = Path.cwd()

    def required_path(variable: str) -> Path:
        value = environment.get(variable, "")
        if not value.strip():
            raise ConfigError(f"Set {variable} to a non-empty path before starting the bot.")
        return _path(value, relative_to=current_directory)

    return BotConfig(
        users_dir=required_path("BLACKJACK_USERS_DIR"),
        cache_db=required_path("BLACKJACK_CACHE_DB"),
    )


def load_token(*, environ: Mapping[str, str] | None = None) -> str:
    """Read TELEGRAM_BOT_TOKEN without persisting or displaying its contents."""
    environment = os.environ if environ is None else environ
    token = environment.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token or any(character.isspace() for character in token):
        raise ConfigError("Set TELEGRAM_BOT_TOKEN to one non-empty token before starting the bot.")
    return token
