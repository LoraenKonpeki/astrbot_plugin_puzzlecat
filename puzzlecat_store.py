from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken


class PuzzleCatStore:
    """Small, local persistence layer. Tokens are encrypted before SQLite storage."""

    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = data_dir / "puzzlecat.db"
        self._cipher = Fernet(self._load_or_create_key())
        self._initialize()

    def _load_or_create_key(self) -> bytes:
        key_path = self.data_dir / ".token-key"
        if key_path.exists():
            return key_path.read_bytes().strip()
        key = Fernet.generate_key()
        fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(key)
        return key

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        return connection

    def _initialize(self) -> None:
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS logins (
                    user_key TEXT PRIMARY KEY,
                    encrypted_tokens BLOB NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS current_puzzles (
                    state_key TEXT PRIMARY KEY,
                    puzzle_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    expires_at REAL NOT NULL,
                    cooldown_until REAL NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS selections (
                    state_key TEXT PRIMARY KEY,
                    items_json TEXT NOT NULL,
                    expires_at REAL NOT NULL
                );
                """
            )

    def save_login(self, user_key: str, token: str, refresh_token: str, user: dict[str, Any]) -> None:
        payload = json.dumps(
            {"token": token, "refreshToken": refresh_token, "user": user}, ensure_ascii=False
        ).encode("utf-8")
        encrypted = self._cipher.encrypt(payload)
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO logins(user_key, encrypted_tokens, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(user_key) DO UPDATE SET
                    encrypted_tokens=excluded.encrypted_tokens,
                    updated_at=excluded.updated_at
                """,
                (user_key, encrypted, time.time()),
            )

    def get_login(self, user_key: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT encrypted_tokens FROM logins WHERE user_key=?", (user_key,)
            ).fetchone()
        if not row:
            return None
        try:
            return json.loads(self._cipher.decrypt(row["encrypted_tokens"]).decode("utf-8"))
        except (InvalidToken, UnicodeDecodeError, json.JSONDecodeError):
            self.delete_login(user_key)
            return None

    def delete_login(self, user_key: str) -> None:
        with self._connect() as connection:
            connection.execute("DELETE FROM logins WHERE user_key=?", (user_key,))

    def save_current_puzzle(self, state_key: str, puzzle_id: str, title: str, lifetime: int = 3600) -> None:
        now = time.time()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO current_puzzles(state_key, puzzle_id, title, expires_at, cooldown_until)
                VALUES (?, ?, ?, ?, 0)
                ON CONFLICT(state_key) DO UPDATE SET
                    puzzle_id=excluded.puzzle_id,
                    title=excluded.title,
                    expires_at=excluded.expires_at,
                    cooldown_until=0
                """,
                (state_key, puzzle_id, title, now + lifetime),
            )

    def get_current_puzzle(self, state_key: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM current_puzzles WHERE state_key=?", (state_key,)
            ).fetchone()
        if not row:
            return None
        result = dict(row)
        if result["expires_at"] <= time.time():
            with self._connect() as connection:
                connection.execute("DELETE FROM current_puzzles WHERE state_key=?", (state_key,))
            return None
        return result

    def set_cooldown(self, state_key: str, cooldown_until: float) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE current_puzzles SET cooldown_until=? WHERE state_key=?",
                (cooldown_until, state_key),
            )

    def save_selection(self, state_key: str, items: list[dict[str, str]], lifetime: int = 3600) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO selections(state_key, items_json, expires_at)
                VALUES (?, ?, ?)
                ON CONFLICT(state_key) DO UPDATE SET
                    items_json=excluded.items_json,
                    expires_at=excluded.expires_at
                """,
                (state_key, json.dumps(items, ensure_ascii=False), time.time() + lifetime),
            )

    def get_selection(self, state_key: str, number: int) -> dict[str, str] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT items_json, expires_at FROM selections WHERE state_key=?", (state_key,)
            ).fetchone()
        if not row or row["expires_at"] <= time.time():
            return None
        try:
            items = json.loads(row["items_json"])
        except json.JSONDecodeError:
            return None
        index = number - 1
        return items[index] if 0 <= index < len(items) else None
