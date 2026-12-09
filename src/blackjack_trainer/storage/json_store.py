"""Load-update-save JSON persistence; no long-lived user or game object cache."""

import asyncio
import json
import os
import tempfile
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import TypeVar

from blackjack_trainer.storage.models import (
    GameMessageState,
    UserDocument,
    user_from_json,
    user_to_json,
    validate_user_id,
)

T = TypeVar("T")


class StorageError(RuntimeError):
    """Stored data cannot safely be read or written; keep the existing file."""


class StaleUserRevision(ValueError):
    """A button refers to an earlier saved screen or already accepted action."""


class KeyedLocks:
    """Single-event-loop locks, removed when neither held nor awaited."""

    def __init__(self) -> None:
        self._entries: dict[int, tuple[asyncio.Lock, int]] = {}

    @asynccontextmanager
    async def hold(self, key: int) -> AsyncIterator[None]:
        lock, users = self._entries.get(key, (asyncio.Lock(), 0))
        self._entries[key] = (lock, users + 1)
        try:
            async with lock:
                yield
        finally:
            _, users = self._entries[key]
            if users == 1:
                del self._entries[key]
            else:
                self._entries[key] = (lock, users - 1)


async def finish_io[T](function: Callable[..., T], *args: object) -> T:
    """Cancellation waits for a started file operation before releasing its lock."""
    task = asyncio.create_task(asyncio.to_thread(function, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
        task.result()
        raise


def atomic_write_json(path: Path, value: object) -> None:
    """Flush a complete temporary snapshot, then replace in the same directory."""
    text = json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary = handle.name
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        temporary = None
        if os.name == "posix":
            descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
    finally:
        if temporary is not None:
            Path(temporary).unlink(missing_ok=True)


class JsonUserStore:
    """One versioned document per user; share one store in one bot process.

    Multiple processes need inter-process locking before sharing these files.
    """

    def __init__(self, directory: Path) -> None:
        self.directory = Path(directory)
        self._locks = KeyedLocks()

    def _read(self, user_id: int) -> UserDocument:
        path = self.directory / f"{user_id}.json"
        try:
            return user_from_json(
                json.loads(path.read_text(encoding="utf-8")), expected_user_id=user_id
            )
        except FileNotFoundError:
            return UserDocument(user_id)
        except (OSError, ValueError, TypeError, KeyError, ZeroDivisionError) as error:
            raise StorageError(
                f"Cannot load user document {user_id}; existing data was not reset"
            ) from error

    async def get(self, user_id: int) -> UserDocument:
        validate_user_id(user_id)
        async with self._locks.hold(user_id):
            return await finish_io(self._read, user_id)

    def _update(
        self,
        user_id: int,
        transform: Callable[[UserDocument], UserDocument],
        expected_revision: int | None,
    ) -> UserDocument:
        current = self._read(user_id)
        if expected_revision is not None and current.revision != expected_revision:
            raise StaleUserRevision("The saved screen has changed")
        updated = transform(current)
        if not isinstance(updated, UserDocument) or updated.user_id != user_id:
            raise ValueError("An update must preserve the document owner")
        updated = replace(updated, revision=current.revision + 1)
        try:
            atomic_write_json(self.directory / f"{user_id}.json", user_to_json(updated))
        except (OSError, ValueError, TypeError) as error:
            raise StorageError(f"Cannot save user document {user_id}") from error
        return updated

    async def update(
        self,
        user_id: int,
        transform: Callable[[UserDocument], UserDocument],
        *,
        expected_revision: int | None = None,
    ) -> UserDocument:
        validate_user_id(user_id)
        if expected_revision is not None and (
            type(expected_revision) is not int or expected_revision < 0
        ):
            raise ValueError("Invalid expected revision")
        async with self._locks.hold(user_id):
            return await finish_io(self._update, user_id, transform, expected_revision)

    def _update_game_messages(
        self,
        user_id: int,
        messages: GameMessageState,
        expected_revision: int,
    ) -> UserDocument:
        current = self._read(user_id)
        if current.revision != expected_revision:
            raise StaleUserRevision("The saved screen has changed")
        if messages != GameMessageState():
            context = (None, None)
            if current.game is not None:
                engine = current.game.restore()
                context = (engine.session_id, engine.round_id)
            if (messages.session_id, messages.round_id) != context:
                raise StaleUserRevision("The game message context has changed")
        updated = replace(current, game_messages=messages)
        try:
            atomic_write_json(self.directory / f"{user_id}.json", user_to_json(updated))
        except (OSError, ValueError, TypeError) as error:
            raise StorageError(f"Cannot save game message state for user {user_id}") from error
        return updated

    async def update_game_messages(
        self,
        user_id: int,
        messages: GameMessageState,
        *,
        expected_revision: int,
    ) -> UserDocument:
        """Save delivery receipts without invalidating the current action buttons.

        Business revisions belong to game/navigation changes. Receipt writes
        compare that revision and game context but preserve every business field.
        A late delivery can therefore never overwrite a newer round's anchors.
        """
        validate_user_id(user_id)
        if not isinstance(messages, GameMessageState):
            raise TypeError("messages must be a GameMessageState")
        if type(expected_revision) is not int or expected_revision < 0:
            raise ValueError("Invalid expected revision")
        async with self._locks.hold(user_id):
            return await finish_io(self._update_game_messages, user_id, messages, expected_revision)
