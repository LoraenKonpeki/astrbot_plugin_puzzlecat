from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from .puzzlecat_store import PuzzleCatStore


API_BASE = "https://puzzle.cat/api"


@dataclass
class PuzzleCatApiError(RuntimeError):
    message: str
    status: int | None = None
    payload: Any = None

    def __str__(self) -> str:
        return self.message


class PuzzleCatApi:
    def __init__(self, store: PuzzleCatStore):
        self.store = store
        self._refresh_locks: dict[str, asyncio.Lock] = {}

    @staticmethod
    def password_digest(password: str, email: str) -> str:
        source = f"{password}email:{email.strip().lower()}"
        return hashlib.md5(source.encode("utf-8")).hexdigest()

    async def login(self, user_key: str, email: str, password: str) -> dict[str, Any]:
        result = await self._request(
            "POST",
            "/auth/login",
            json_body={
                "email": email.strip(),
                "password": self.password_digest(password, email),
                "captchaToken": "",
                "altchaPayload": "",
            },
        )
        payload = self._data(result)
        token = str(payload.get("token") or "")
        refresh_token = str(payload.get("refreshToken") or "")
        user = payload.get("user") or {}
        if not token or not refresh_token or not isinstance(user, dict):
            raise PuzzleCatApiError("登录响应缺少令牌，请稍后重试。", payload=result)
        await asyncio.to_thread(self.store.save_login, user_key, token, refresh_token, user)
        return user

    async def logout(self, user_key: str) -> None:
        try:
            await self.request(user_key, "POST", "/auth/logout", require_login=True)
        except PuzzleCatApiError:
            pass
        await asyncio.to_thread(self.store.delete_login, user_key)

    async def request(
        self,
        user_key: str | None,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        require_login: bool = False,
    ) -> Any:
        login = await asyncio.to_thread(self.store.get_login, user_key) if user_key else None
        if require_login and not login:
            raise PuzzleCatApiError("请先使用 /pc login <邮箱> <密码> 登录 PuzzleCat。", status=401)
        token = login.get("token") if login else None
        try:
            return await self._request(method, path, params=params, json_body=json_body, token=token)
        except PuzzleCatApiError as exc:
            if exc.status != 401 or not login or path.startswith("/auth/"):
                raise
        refreshed = await self._refresh(user_key or "", login)
        return await self._request(
            method, path, params=params, json_body=json_body, token=refreshed.get("token")
        )

    async def _refresh(self, user_key: str, stale_login: dict[str, Any]) -> dict[str, Any]:
        lock = self._refresh_locks.setdefault(user_key, asyncio.Lock())
        async with lock:
            latest = await asyncio.to_thread(self.store.get_login, user_key)
            if not latest:
                raise PuzzleCatApiError("登录已过期，请重新登录。", status=401)
            if latest.get("token") != stale_login.get("token"):
                return latest
            try:
                result = await self._request(
                    "POST", "/auth/refresh", json_body={"refreshToken": latest.get("refreshToken", "")}
                )
                payload = self._data(result)
                token = str(payload.get("token") or "")
                refresh_token = str(payload.get("refreshToken") or "")
                if not token or not refresh_token:
                    raise PuzzleCatApiError("刷新登录状态失败。", status=401, payload=result)
                updated = {**latest, "token": token, "refreshToken": refresh_token}
                await asyncio.to_thread(
                    self.store.save_login,
                    user_key,
                    token,
                    refresh_token,
                    updated.get("user") or {},
                )
                return updated
            except PuzzleCatApiError:
                await asyncio.to_thread(self.store.delete_login, user_key)
                raise PuzzleCatApiError("登录已过期，请重新登录。", status=401)

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        token: str | None = None,
    ) -> Any:
        # IDs are normally short hashes, but Plog slugs can contain Chinese.
        # Preserve API separators and already-escaped values while quoting text.
        url = API_BASE + quote(path, safe="/%")
        if params:
            cleaned = {key: value for key, value in params.items() if value not in (None, "")}
            if cleaned:
                url += "?" + urlencode(cleaned, doseq=True)
        headers = {"Accept": "application/json", "User-Agent": "AstrBot-PuzzleCat/1.0"}
        body = None
        if json_body is not None:
            body = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return await asyncio.to_thread(self._sync_request, method, url, headers, body)

    @staticmethod
    def _sync_request(method: str, url: str, headers: dict[str, str], body: bytes | None) -> Any:
        request = Request(url, data=body, headers=headers, method=method.upper())
        try:
            with urlopen(request, timeout=20) as response:
                status = response.status
                raw = response.read().decode("utf-8", errors="replace")
        except HTTPError as exc:
            status = exc.code
            raw = exc.read().decode("utf-8", errors="replace")
        except URLError as exc:
            raise PuzzleCatApiError(f"连接 PuzzleCat 失败：{exc.reason}") from exc
        except OSError as exc:
            raise PuzzleCatApiError(f"连接 PuzzleCat 失败：{exc}") from exc
        try:
            payload = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            payload = {"message": raw[:500] or "PuzzleCat 返回了无效响应。"}
        if status >= 400:
            message = PuzzleCatApi._message(payload) or f"PuzzleCat 请求失败（HTTP {status}）。"
            raise PuzzleCatApiError(message, status=status, payload=payload)
        code = payload.get("code") if isinstance(payload, dict) else None
        if isinstance(code, int) and code >= 400:
            message = PuzzleCatApi._message(payload) or "PuzzleCat 请求失败。"
            raise PuzzleCatApiError(message, status=code, payload=payload)
        return payload

    @staticmethod
    def _data(payload: Any) -> Any:
        if isinstance(payload, dict) and "data" in payload:
            return payload["data"]
        return payload

    @staticmethod
    def _message(payload: Any) -> str:
        if not isinstance(payload, dict):
            return ""
        value = payload.get("message") or payload.get("error") or payload.get("detail")
        return str(value) if value else ""

    async def list_puzzles(self, user_key: str | None, params: dict[str, Any]) -> dict[str, Any]:
        return self._data(await self.request(user_key, "GET", "/puzzles", params=params))

    async def get_puzzle(self, user_key: str | None, puzzle_id: str) -> dict[str, Any]:
        return self._data(await self.request(user_key, "GET", f"/puzzles/{puzzle_id}"))

    async def get_cooldown(self, user_key: str, puzzle_id: str) -> dict[str, Any]:
        return self._data(
            await self.request(user_key, "GET", f"/puzzles/{puzzle_id}/cooldown", require_login=True)
        )

    async def submit_answer(self, user_key: str, puzzle_id: str, answer: str) -> dict[str, Any]:
        return self._data(
            await self.request(
                user_key,
                "POST",
                f"/puzzles/{puzzle_id}/submit",
                json_body={"puzzleId": puzzle_id, "answer": answer},
                require_login=True,
            )
        )

    async def list_hunts(self, user_key: str | None, params: dict[str, Any]) -> dict[str, Any]:
        return self._data(await self.request(user_key, "GET", "/hunts", params=params))

    async def get_hunt(self, user_key: str | None, hunt_id: str) -> dict[str, Any]:
        return self._data(await self.request(user_key, "GET", f"/hunts/{hunt_id}"))

    async def list_activities(self, user_key: str | None, params: dict[str, Any]) -> dict[str, Any]:
        return self._data(await self.request(user_key, "GET", "/activities", params=params))

    async def get_activity(self, user_key: str | None, activity_id: str) -> dict[str, Any]:
        return self._data(await self.request(user_key, "GET", f"/activities/{activity_id}"))

    async def list_plogs(self, user_key: str | None, params: dict[str, Any]) -> dict[str, Any]:
        return self._data(await self.request(user_key, "GET", "/plogs", params=params))

    async def get_plog(self, user_key: str | None, plog_id: str, board_slug: str | None = None) -> dict[str, Any]:
        # The public route contains author ID and article ID, but the API detail
        # endpoint is keyed by the article slug. Try a slug first, then resolve
        # a short article ID from the small public list.
        try:
            return self._data(await self.request(user_key, "GET", f"/plogs/{plog_id}"))
        except PuzzleCatApiError as exc:
            if exc.status != 404:
                raise
        listing = self._data(
            await self.request(user_key, "GET", "/plogs", params={"page": 1, "pageSize": 100})
        )
        for item in listing.get("items", []) if isinstance(listing, dict) else []:
            if isinstance(item, dict) and str(item.get("id")) == plog_id and item.get("slug"):
                return self._data(
                    await self.request(user_key, "GET", f"/plogs/{item['slug']}")
                )
        raise PuzzleCatApiError("未找到 Plog。", status=404)

    async def get_me(self, user_key: str) -> dict[str, Any]:
        return self._data(await self.request(user_key, "GET", "/users/profile/overview", require_login=True))

    async def find_users(self, user_key: str | None, query: str) -> list[dict[str, Any]]:
        attempts = [
            ("/users", {"search": query}),
            ("/users", {"q": query}),
            ("/users/mention-search", {"q": query}),
        ]
        for path, params in attempts:
            try:
                payload = self._data(
                    await self.request(user_key, "GET", path, params=params)
                )
            except PuzzleCatApiError as exc:
                if exc.status in (400, 401, 403, 404):
                    continue
                raise
            if isinstance(payload, list):
                return [item for item in payload if isinstance(item, dict)]
            if isinstance(payload, dict):
                for key in ("items", "users", "results", "data"):
                    values = payload.get(key)
                    if isinstance(values, list):
                        return [item for item in values if isinstance(item, dict)]
        leaderboard = self._data(
            await self.request(
                user_key,
                "GET",
                "/leaderboard/solvers",
                params={"search": query, "page": 1, "pageSize": 100},
            )
        )
        entries = leaderboard.get("items", []) if isinstance(leaderboard, dict) else []
        users = []
        for entry in entries:
            if isinstance(entry, dict) and isinstance(entry.get("user"), dict):
                users.append(entry["user"])
        return users

    async def get_user(self, user_key: str | None, target_id: str) -> dict[str, Any]:
        return self._data(await self.request(user_key, "GET", f"/users/{target_id}"))

    async def get_user_overview(self, user_key: str | None, target_id: str) -> dict[str, Any]:
        return self._data(await self.request(user_key, "GET", f"/users/{target_id}/overview"))
