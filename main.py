from __future__ import annotations

import asyncio
import random
import re
import shlex
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, register

try:
    from .puzzlecat_api import PuzzleCatApi, PuzzleCatApiError
    from .puzzlecat_format import (
        content_list_text,
        generic_detail_text,
        puzzle_detail_text,
        puzzle_list_text,
        user_text,
    )
    from .puzzlecat_store import PuzzleCatStore
except ImportError:
    from puzzlecat_api import PuzzleCatApi, PuzzleCatApiError
    from puzzlecat_format import content_list_text, generic_detail_text, puzzle_detail_text, puzzle_list_text, user_text
    from puzzlecat_store import PuzzleCatStore


PLUGIN_DIR = Path(__file__).resolve().parent
MAX_LIST_SIZE = 20
MAX_IMAGES = 5
MAX_TOOL_LIST_SIZE = 10


@register("astrbot_plugin_puzzlecat", "Loraen_Konpeki", "PuzzleCat 解谜助手", "1.0.0")
class PuzzleCatPlugin(Star):
    def __init__(self, context: Context, config=None):
        super().__init__(context)
        self.config = config or {}
        self.store = PuzzleCatStore(PLUGIN_DIR / "data")
        self.api = PuzzleCatApi(self.store)

    @filter.command_group("pc", alias={"puzzlecat"})
    def pc(self, event: AstrMessageEvent):
        """PuzzleCat 指令组。"""
        pass

    @pc.command("help", alias={"h"})
    async def help(self, event: AstrMessageEvent, topic: str = ""):
        if topic.strip().lower() in {"detail", "d", "详细"}:
            yield event.plain_result(_help_detail_text())
            return
        yield event.plain_result(_help_text())

    @pc.command("login")
    async def login(self, event: AstrMessageEvent, email: str = "", password: str = ""):
        if not event.is_private_chat():
            yield event.plain_result("为保护账号密码，请私聊机器人后再使用 /pc login。")
            return
        if not email or not password:
            yield event.plain_result("用法：/pc login <邮箱> <密码>")
            return
        try:
            user = await self.api.login(self._user_key(event), email, password)
            yield event.plain_result(f"PuzzleCat 登录成功：{user.get('nickname') or '已登录用户'}")
        except PuzzleCatApiError as exc:
            yield event.plain_result(f"PuzzleCat 登录失败：{exc}")

    @pc.command("logout")
    async def logout(self, event: AstrMessageEvent):
        await self.api.logout(self._user_key(event))
        yield event.plain_result("已退出 PuzzleCat 登录。")

    @pc.command("puzzles", alias={"p", "search"})
    async def puzzles(self, event: AstrMessageEvent, query: str = ""):
        params = _parse_params(query, {"sortBy": "featured_preferred", "solved": "unsolved"})
        params["pageSize"] = _list_size(params.get("pageSize"))
        async for response in self._list_puzzles(event, params):
            yield response

    @pc.command("random", alias={"r"})
    async def random_puzzle(self, event: AstrMessageEvent, query: str = ""):
        params = _parse_params(query, {"sortBy": "featured_preferred", "solved": "unsolved"})
        user_key = self._user_key(event)
        try:
            probe = await self.api.list_puzzles(user_key, {**params, "page": 1, "pageSize": 1})
            total = int(probe.get("total") or 0)
            if total <= 0:
                yield event.plain_result("没有符合筛选条件的谜题。")
                return
            index = random.randrange(total)
            page_size = 48
            page = index // page_size + 1
            result = await self.api.list_puzzles(
                user_key, {**params, "page": page, "pageSize": page_size}
            )
            items = _items(result)
            puzzle = items[index % page_size] if index % page_size < len(items) else random.choice(items)
            async for response in self._show_puzzle(event, str(puzzle["id"])):
                yield response
        except PuzzleCatApiError as exc:
            yield event.plain_result(f"随机获取谜题失败：{exc}")

    @pc.command("puzzle", alias={"detail"})
    async def puzzle(self, event: AstrMessageEvent, target: str = ""):
        target = target.strip()
        state_key = self._state_key(event)
        if target.isdigit():
            selected = await asyncio.to_thread(self.store.get_selection, state_key, int(target))
            if selected:
                target = selected["id"]
        if not target:
            current = await asyncio.to_thread(self.store.get_current_puzzle, state_key)
            if current:
                target = current["puzzle_id"]
        if not target:
            yield event.plain_result("请提供题目 ID 或列表序号，例如：/pc puzzle 2")
            return
        try:
            async for response in self._show_puzzle(event, target):
                yield response
        except PuzzleCatApiError as exc:
            yield event.plain_result(f"获取谜题详情失败：{exc}")

    @pc.command("answer", alias={"a", "submit"})
    async def answer(self, event: AstrMessageEvent, answer: str = ""):
        answer = answer.strip()
        if not answer:
            yield event.plain_result("用法：/pc answer <答案>")
            return
        state_key = self._state_key(event)
        current = await asyncio.to_thread(self.store.get_current_puzzle, state_key)
        if not current:
            yield event.plain_result("当前没有可作答的谜题，或详情已超过 1 小时。")
            return
        remaining = max(0, int(current["cooldown_until"] - time.time()))
        if remaining:
            yield event.plain_result(f"本题仍在答错冷却中，请 {remaining} 秒后再试。")
            return
        try:
            result = await self.api.submit_answer(self._user_key(event), current["puzzle_id"], answer)
            if _is_correct(result):
                yield event.plain_result(f"回答正确，已通过「{current['title']}」。")
                return
            cooldown = _cooldown_seconds(result)
            if cooldown > 0:
                await asyncio.to_thread(self.store.set_cooldown, state_key, time.time() + cooldown)
            message = _result_message(result) or "答案不正确。"
            suffix = f" 请等待 {cooldown} 秒后再试。" if cooldown else ""
            yield event.plain_result(message + suffix)
        except PuzzleCatApiError as exc:
            cooldown = _cooldown_seconds(exc.payload)
            if cooldown > 0:
                await asyncio.to_thread(self.store.set_cooldown, state_key, time.time() + cooldown)
            suffix = f" 请等待 {cooldown} 秒后再试。" if cooldown else ""
            yield event.plain_result(f"提交答案失败：{exc}{suffix}")

    @pc.command("hunts")
    async def hunts(self, event: AstrMessageEvent, query: str = ""):
        async for response in self._list_content(event, "hunts", _parse_params(query, {"page": 1})):
            yield response

    @pc.command("hunt")
    async def hunt(self, event: AstrMessageEvent, hunt_id: str = ""):
        async for response in self._show_content(event, "hunt", hunt_id.strip()):
            yield response

    @pc.command("activities")
    async def activities(self, event: AstrMessageEvent, query: str = ""):
        async for response in self._list_content(event, "activities", _parse_params(query, {"page": 1})):
            yield response

    @pc.command("activity")
    async def activity(self, event: AstrMessageEvent, activity_id: str = ""):
        async for response in self._show_content(event, "activity", activity_id.strip()):
            yield response

    @pc.command("plogs")
    async def plogs(self, event: AstrMessageEvent, query: str = ""):
        async for response in self._list_content(event, "plogs", _parse_params(query, {"page": 1})):
            yield response

    @pc.command("plog")
    async def plog(self, event: AstrMessageEvent, target: str = ""):
        board_slug, target = _parse_plog_target(target)
        if not target:
            yield event.plain_result("用法：/pc plog <Plog ID>，或 /pc plog <board>/<Plog ID>")
            return
        try:
            item = await self.api.get_plog(self._user_key(event), target, board_slug)
            text, images = generic_detail_text("plog", item)
            yield event.plain_result(text)
            for image in images[:MAX_IMAGES]:
                yield event.image_result(image)
        except PuzzleCatApiError as exc:
            yield event.plain_result(f"获取 Plog 详情失败：{exc}")

    @pc.command("me")
    async def me(self, event: AstrMessageEvent):
        try:
            profile = await self.api.get_me(self._user_key(event))
            yield event.plain_result(user_text(profile))
        except PuzzleCatApiError as exc:
            yield event.plain_result(f"获取个人资料失败：{exc}")

    @pc.command("user")
    async def user(self, event: AstrMessageEvent, target: str = ""):
        target = target.strip()
        if not target:
            yield event.plain_result("用法：/pc user <用户昵称或 ID>")
            return
        user_key = self._user_key(event)
        try:
            candidates = await self.api.find_users(user_key, target)
            chosen = _choose_user(candidates, target)
            target_id = str(chosen.get("id") or "") if chosen else target
            if not target_id:
                yield event.plain_result("没有找到该用户。")
                return
            profile = await self.api.get_user(user_key, target_id)
            try:
                overview = await self.api.get_user_overview(user_key, target_id)
            except PuzzleCatApiError:
                overview = {}
            yield event.plain_result(user_text(profile, overview))
        except PuzzleCatApiError as exc:
            yield event.plain_result(f"获取用户资料失败：{exc}")

    # LLM tools deliberately expose only read-only operations. Account login,
    # logout, answer submission, and private profile access remain commands.
    @filter.llm_tool(name="puzzlecat_search_puzzles")
    async def puzzlecat_search_puzzles_tool(
        self,
        event: AstrMessageEvent,
        keyword: str = "",
        page: int = 1,
        sort_by: str = "featured_preferred",
        solved: str = "unsolved",
        tag: str = "",
        primary_language: str = "",
        rating_min: float | None = None,
        pass_rate_min: float | None = None,
        limit: int = 8,
    ) -> str:
        """搜索 PuzzleCat 谜题并返回列表。默认搜索热门且未通过的谜题。

        Args:
            keyword(string): 标题、作者或标签关键词；没有则留空。
            page(int): 页码，从 1 开始。
            sort_by(string): 排序，如 featured_preferred、newest、rating_desc、pass_rate_desc。
            solved(string): solved、unsolved 或空字符串；默认 unsolved。
            tag(string): 精确标签，如 字谜。
            primary_language(string): 语言代码，如 zh-CN。
            rating_min(number): 最低评分，范围通常为 0 至 5。
            pass_rate_min(number): 最低通过率，范围为 0 至 100。
            limit(int): 返回题目数，默认 8，最多 10。
        """
        params = _tool_puzzle_params(
            keyword=keyword,
            page=page,
            sort_by=sort_by,
            solved=solved,
            tag=tag,
            primary_language=primary_language,
            rating_min=rating_min,
            pass_rate_min=pass_rate_min,
            limit=limit,
        )
        try:
            result = await self.api.list_puzzles(self._user_key(event), params)
            items = _items(result)
            if not items:
                return "没有符合筛选条件的 PuzzleCat 谜题。"
            return puzzle_list_text(
                items,
                int(result.get("page") or params["page"]),
                int(result.get("total") or len(items)),
            )
        except PuzzleCatApiError as exc:
            return f"搜索 PuzzleCat 谜题失败：{exc}"

    @filter.llm_tool(name="puzzlecat_random_puzzle")
    async def puzzlecat_random_puzzle_tool(
        self,
        event: AstrMessageEvent,
        keyword: str = "",
        tag: str = "",
        primary_language: str = "",
        solved: str = "unsolved",
    ) -> str:
        """从 PuzzleCat 随机挑选一道谜题并返回详情。此工具只读取题目，不提交答案。

        Args:
            keyword(string): 可选关键词。
            tag(string): 可选精确标签。
            primary_language(string): 可选语言代码，例如 zh-CN。
            solved(string): solved、unsolved 或空字符串；默认 unsolved。
        """
        params = _tool_puzzle_params(
            keyword=keyword,
            solved=solved,
            tag=tag,
            primary_language=primary_language,
            limit=1,
        )
        user_key = self._user_key(event)
        try:
            probe = await self.api.list_puzzles(user_key, {**params, "page": 1, "pageSize": 1})
            total = int(probe.get("total") or 0)
            if total <= 0:
                return "没有符合筛选条件的 PuzzleCat 谜题。"
            index = random.randrange(total)
            page_size = 48
            result = await self.api.list_puzzles(
                user_key,
                {**params, "page": index // page_size + 1, "pageSize": page_size},
            )
            items = _items(result)
            if not items:
                return "随机获取 PuzzleCat 谜题失败：该页没有返回题目。"
            puzzle = items[index % page_size] if index % page_size < len(items) else random.choice(items)
            return await self._tool_puzzle_detail(user_key, str(puzzle["id"]))
        except PuzzleCatApiError as exc:
            return f"随机获取 PuzzleCat 谜题失败：{exc}"

    @filter.llm_tool(name="puzzlecat_get_puzzle")
    async def puzzlecat_get_puzzle_tool(
        self, event: AstrMessageEvent, puzzle_id: str
    ) -> str:
        """获取指定 PuzzleCat 谜题的完整题面、Flavortext、统计数据和图片链接。

        Args:
            puzzle_id(string): PuzzleCat 谜题 ID，可从 puzzlecat_search_puzzles 的列表中取得。
        """
        if not puzzle_id.strip():
            return "请提供 PuzzleCat 谜题 ID。"
        try:
            return await self._tool_puzzle_detail(self._user_key(event), puzzle_id.strip())
        except PuzzleCatApiError as exc:
            return f"获取 PuzzleCat 谜题详情失败：{exc}"

    @filter.llm_tool(name="puzzlecat_list_content")
    async def puzzlecat_list_content_tool(
        self,
        event: AstrMessageEvent,
        content_type: str,
        page: int = 1,
        keyword: str = "",
        sort_by: str = "",
        limit: int = 8,
    ) -> str:
        """列出 PuzzleCat 的 Puzzlehunt、活动或 Plog。

        Args:
            content_type(string): 只能是 hunts、activities 或 plogs。
            page(int): 页码，从 1 开始。
            keyword(string): 可选搜索关键词。
            sort_by(string): 可选前端排序参数。
            limit(int): 返回条目数，默认 8，最多 10。
        """
        kind = content_type.strip().lower()
        if kind not in {"hunts", "activities", "plogs"}:
            return "content_type 只能是 hunts、activities 或 plogs。"
        params: dict[str, Any] = {"page": _positive_page(page), "pageSize": _tool_list_size(limit)}
        if keyword.strip():
            params["search"] = keyword.strip()
        if sort_by.strip():
            params["sortBy"] = sort_by.strip()
        try:
            result = await getattr(self.api, f"list_{kind}")(self._user_key(event), params)
            items = _items(result)
            if not items:
                return "没有符合筛选条件的 PuzzleCat 内容。"
            return content_list_text(
                kind,
                items,
                int(result.get("page") or params["page"]),
                int(result.get("total") or len(items)),
            )
        except PuzzleCatApiError as exc:
            return f"获取 PuzzleCat 内容列表失败：{exc}"

    @filter.llm_tool(name="puzzlecat_get_content")
    async def puzzlecat_get_content_tool(
        self, event: AstrMessageEvent, content_type: str, content_id: str
    ) -> str:
        """获取 PuzzleCat 的 Hunt、活动或 Plog 的详情与图片链接。

        Args:
            content_type(string): 只能是 hunt、activity 或 plog。
            content_id(string): 条目 ID；Plog 也可使用 board/id 或完整 PuzzleCat Plog URL。
        """
        kind = content_type.strip().lower()
        if kind not in {"hunt", "activity", "plog"}:
            return "content_type 只能是 hunt、activity 或 plog。"
        target = content_id.strip()
        if not target:
            return "请提供 PuzzleCat 内容 ID。"
        user_key = self._user_key(event)
        try:
            if kind == "plog":
                board_slug, target = _parse_plog_target(target)
                if not target:
                    return "请提供 PuzzleCat Plog ID。"
                item = await self.api.get_plog(user_key, target, board_slug)
            else:
                item = await getattr(self.api, f"get_{kind}")(user_key, target)
            text, images = generic_detail_text(kind, item)
            return _tool_text_with_images(text, images)
        except PuzzleCatApiError as exc:
            return f"获取 PuzzleCat 内容详情失败：{exc}"

    @filter.llm_tool(name="puzzlecat_get_user")
    async def puzzlecat_get_user_tool(self, event: AstrMessageEvent, user: str) -> str:
        """查询指定 PuzzleCat 用户的公开资料摘要，不返回邮箱或逐题记录。

        Args:
            user(string): 用户昵称或用户 ID。昵称必须精确匹配。
        """
        target = user.strip()
        if not target:
            return "请提供 PuzzleCat 用户昵称或用户 ID。"
        try:
            candidates = await self.api.find_users(None, target)
            chosen = _choose_user(candidates, target)
            target_id = str(chosen.get("id") or "") if chosen else target
            profile = await self.api.get_user(None, target_id)
            try:
                overview = await self.api.get_user_overview(None, target_id)
            except PuzzleCatApiError:
                overview = {}
            return user_text(profile, overview)
        except PuzzleCatApiError as exc:
            return f"获取 PuzzleCat 用户资料失败：{exc}"

    async def _list_puzzles(self, event: AstrMessageEvent, params: dict[str, Any]) -> None:
        try:
            result = await self.api.list_puzzles(self._user_key(event), params)
            items = _items(result)
            if not items:
                yield event.plain_result("没有符合筛选条件的谜题。")
                return
            await asyncio.to_thread(
                self.store.save_selection,
                self._state_key(event),
                [{"id": str(item["id"]), "title": str(item.get("title") or "未命名")} for item in items],
            )
            yield event.plain_result(
                puzzle_list_text(items, int(result.get("page") or params.get("page") or 1), int(result.get("total") or len(items)))
            )
        except PuzzleCatApiError as exc:
            yield event.plain_result(f"搜索谜题失败：{exc}")

    async def _show_puzzle(self, event: AstrMessageEvent, puzzle_id: str):
        user_key = self._user_key(event)
        puzzle = await self.api.get_puzzle(user_key, puzzle_id)
        try:
            cooldown = await self.api.get_cooldown(user_key, puzzle_id)
        except PuzzleCatApiError:
            cooldown = None
        await asyncio.to_thread(
            self.store.save_current_puzzle,
            self._state_key(event),
            str(puzzle.get("id") or puzzle_id),
            str(puzzle.get("title") or "未命名谜题"),
        )
        text, images = puzzle_detail_text(puzzle, cooldown)
        yield event.plain_result(text)
        for image in images[:MAX_IMAGES]:
            yield event.image_result(image)

    async def _list_content(self, event: AstrMessageEvent, kind: str, params: dict[str, Any]) -> None:
        params["pageSize"] = _list_size(params.get("pageSize"))
        try:
            method = getattr(self.api, f"list_{kind}")
            result = await method(self._user_key(event), params)
            items = _items(result)
            if not items:
                yield event.plain_result("没有符合筛选条件的内容。")
                return
            yield event.plain_result(
                content_list_text(kind, items, int(result.get("page") or params.get("page") or 1), int(result.get("total") or len(items)))
            )
        except PuzzleCatApiError as exc:
            yield event.plain_result(f"获取{kind}失败：{exc}")

    async def _show_content(self, event: AstrMessageEvent, kind: str, item_id: str) -> None:
        if not item_id:
            yield event.plain_result(f"请提供 {kind} ID。")
            return
        try:
            item = await getattr(self.api, f"get_{kind}")(self._user_key(event), item_id)
            text, images = generic_detail_text(kind, item)
            yield event.plain_result(text)
            for image in images[:MAX_IMAGES]:
                yield event.image_result(image)
        except PuzzleCatApiError as exc:
            yield event.plain_result(f"获取 {kind} 详情失败：{exc}")

    async def _tool_puzzle_detail(self, user_key: str, puzzle_id: str) -> str:
        puzzle = await self.api.get_puzzle(user_key, puzzle_id)
        try:
            cooldown = await self.api.get_cooldown(user_key, puzzle_id)
        except PuzzleCatApiError:
            cooldown = None
        text, images = puzzle_detail_text(puzzle, cooldown)
        return _tool_text_with_images(text, images)

    @staticmethod
    def _user_key(event: AstrMessageEvent) -> str:
        return f"{event.get_platform_name()}:{event.get_sender_id()}"

    def _state_key(self, event: AstrMessageEvent) -> str:
        return f"{self._user_key(event)}:{getattr(event, 'session_id', '')}"


def _parse_params(query: str, defaults: dict[str, Any]) -> dict[str, Any]:
    params = dict(defaults)
    try:
        tokens = shlex.split(query)
    except ValueError:
        tokens = query.split()
    free_text = []
    for token in tokens:
        if "=" in token:
            key, value = token.split("=", 1)
            if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", key):
                params[key] = value
        elif token.isdigit() and "page" not in params:
            params["page"] = int(token)
        else:
            free_text.append(token)
    if free_text and "search" not in params:
        params["search"] = " ".join(free_text)
    params["page"] = max(1, int(params.get("page") or 1))
    return params


def _list_size(value: Any) -> int:
    try:
        return max(1, min(MAX_LIST_SIZE, int(value or 10)))
    except (TypeError, ValueError):
        return 10


def _positive_page(value: Any) -> int:
    try:
        return max(1, int(value or 1))
    except (TypeError, ValueError):
        return 1


def _tool_list_size(value: Any) -> int:
    try:
        return max(1, min(MAX_TOOL_LIST_SIZE, int(value or 8)))
    except (TypeError, ValueError):
        return 8


def _tool_puzzle_params(
    *,
    keyword: str = "",
    page: int = 1,
    sort_by: str = "featured_preferred",
    solved: str = "unsolved",
    tag: str = "",
    primary_language: str = "",
    rating_min: float | None = None,
    pass_rate_min: float | None = None,
    limit: int = 8,
) -> dict[str, Any]:
    params: dict[str, Any] = {
        "page": _positive_page(page),
        "pageSize": _tool_list_size(limit),
        "sortBy": sort_by.strip() or "featured_preferred",
        "solved": solved.strip() or "unsolved",
    }
    for key, value in (
        ("search", keyword),
        ("tag", tag),
        ("primaryLanguage", primary_language),
    ):
        if value.strip():
            params[key] = value.strip()
    for key, value in (("ratingMin", rating_min), ("passRateMin", pass_rate_min)):
        if value is not None:
            try:
                params[key] = float(value)
            except (TypeError, ValueError):
                pass
    return params


def _tool_text_with_images(text: str, images: list[str]) -> str:
    urls = list(dict.fromkeys(image for image in images if image))[:MAX_IMAGES]
    if not urls:
        return text
    return text + "\n\n【图片链接】\n" + "\n".join(urls)


def _parse_plog_target(target: str) -> tuple[str | None, str]:
    target = target.strip()
    board_slug = None
    if target.startswith("http"):
        pieces = [part for part in urlparse(target).path.split("/") if part]
        if len(pieces) >= 3 and pieces[-3] == "plog":
            board_slug, target = pieces[-2], pieces[-1]
    elif "/" in target:
        board_slug, target = target.split("/", 1)
    return board_slug, target.strip()


def _items(result: Any) -> list[dict[str, Any]]:
    if isinstance(result, dict):
        values = result.get("items") or result.get("puzzles") or result.get("hunts") or result.get("plogs") or []
    else:
        values = result
    return [item for item in values if isinstance(item, dict)] if isinstance(values, list) else []


def _is_correct(result: Any) -> bool:
    if not isinstance(result, dict):
        return False
    return bool(
        result.get("correct")
        or result.get("isCorrect")
        or result.get("success")
        or result.get("result") in {"correct", "already_solved"}
    )


def _result_message(result: Any) -> str:
    if not isinstance(result, dict):
        return ""
    for key in ("message", "wrongMessage", "feedback", "detail"):
        if result.get(key):
            return str(result[key])
    return ""


def _cooldown_seconds(result: Any) -> int:
    if not isinstance(result, dict):
        return 0
    for key in ("cooldownSeconds", "remainingSeconds", "remaining", "retryAfter"):
        try:
            return max(0, int(float(result.get(key) or 0)))
        except (TypeError, ValueError):
            pass
    message = _result_message(result)
    match = re.search(r"(\d+)\s*(?:秒|second)", message, flags=re.I)
    return int(match.group(1)) if match else 0


def _choose_user(candidates: list[dict[str, Any]], target: str) -> dict[str, Any] | None:
    target_folded = target.casefold()
    for candidate in candidates:
        name = str(candidate.get("nickname") or candidate.get("name") or "")
        if name.casefold() == target_folded:
            return candidate
    return None


def _help_text() -> str:
    return """PuzzleCat 助手

登录请私聊机器人后使用 /pc login。
使用 /pc help detail 获取所有指令的超详细信息。

账号：
/pc login <邮箱> <密码>
/pc logout
/pc me
/pc user <昵称或 ID>

谜题：
/pc puzzles [页码] [key=value ...]
/pc puzzle <列表序号或题目 ID>
/pc random [key=value ...]
/pc answer <答案>

内容：
/pc hunts [key=value ...]  /pc hunt <ID>
/pc activities [key=value ...]  /pc activity <ID>
/pc plogs [key=value ...]  /pc plog <ID 或 board/ID>

筛选参数会原样转发给 PuzzleCat 前端接口，例如：
/pc puzzles search="字谜" sortBy=rating_desc ratingMin=4 passRateMin=50 page=2
可用的常见参数包括 search、sortBy、solved、tag、primaryLanguage、author、authorTierMin、ratingMin/Max、passRateMin/Max、solveCountMin/Max、viewCountMin/Max、dateAfter、dateBefore、dateFilterTz、page 和 pageSize。

默认谜题列表为热门且未通过。题目详情在当前会话保留一小时，答错冷却会同时由 PuzzleCat 和插件限制。"""


def _help_detail_text() -> str:
    return """PuzzleCat 助手 - 详细指令

登录请私聊机器人后使用 /pc login。

【账号】
/pc login <邮箱> <密码>
仅限私聊。登录态按 QQ 用户保存，之后的查看与答题会使用该 PuzzleCat 账号。
/pc logout
删除本机器保存的登录态。
/pc me
查看自己账号的详细资料；需要已登录。
/pc user <昵称或 ID>
查询指定 PuzzleCat 用户的公开资料。昵称需精确匹配。

【谜题】
/pc puzzles [页码] [key=value ...]
分页获取谜题。默认 sortBy=featured_preferred solved=unsolved，即热门且未通过。
列表返回后可用 /pc puzzle <序号> 查看对应题目，也可直接使用题目 ID。
/pc puzzle <列表序号或题目 ID>
返回题目、Flavortext、题干、统计数据、图片和答错冷却；本会话可作答状态保留一小时。
/pc random [key=value ...]
按同一筛选条件随机抽一道题并显示详情。
/pc answer <答案>
仅能在发送题目详情后的一小时内使用。答错时会同时遵循 PuzzleCat 返回的冷却与插件本地冷却。

【Puzzlehunt、活动与 Plog】
/pc hunts [key=value ...]      /pc hunt <ID>
/pc activities [key=value ...] /pc activity <ID>
/pc plogs [key=value ...]      /pc plog <ID 或 board/ID>
列表命令支持 page、search、sortBy、pageSize 等前端参数；详情会返回正文、简介和图片。
Plog 也接受完整的 puzzle.cat/plog/... 链接。

【谜题列表、分页与筛选】
参数写法为 key=value，等号两侧不要留空格；值中有空格时用英文双引号包裹。
/pc puzzles
默认获取第 1 页热门且未通过的题目。
/pc puzzles 2
简写：获取第 2 页。
/pc puzzles page=2 pageSize=20
推荐分页写法。page 从 1 开始，pageSize 可为 1-20，超出范围会自动限制。
/pc puzzles 字谜
不写 key 的文字会作为 search 关键词。
/pc puzzles search="字谜 诗词" tag=中文 primaryLanguage=zh-CN
按关键词、标签和主要语言筛选。
/pc puzzles sortBy=rating_desc ratingMin=4 ratingMax=5 passRateMin=50
按评分排序，并筛选评分 4-5、通过率至少 50% 的题目。
/pc puzzles solved=solved solveCountMin=10 viewCountMax=1000
查看已通过的题，且限定通过人数和浏览量范围；使用 solved=unsolved 可只看未通过题。
/pc puzzles author="用户名" authorTierMin=2 dateAfter=2026-01-01 dateBefore=2026-12-31
按作者、作者认证等级和日期范围筛选。前端未识别的参数会原样转发给 PuzzleCat。
/pc random tag=中文 primaryLanguage=zh-CN
按筛选条件随机抽一题；可使用与 /pc puzzles 相同的筛选参数。

常用参数：search、sortBy、solved、tag、primaryLanguage、author、authorTierMin、
ratingMin/Max、passRateMin/Max、solveCountMin/Max、viewCountMin/Max、
dateAfter、dateBefore、dateFilterTz、page、pageSize。

【内容列表示例】
/pc hunts page=2 pageSize=10
/pc activities search="线上" page=1
/pc plogs sortBy=newest page=1
Hunt、活动和 Plog 列表同样支持 page、pageSize、search、sortBy 等前端参数。
/pc plog writeup/article
/pc plog https://puzzle.cat/plog/writeup/article
两种写法都可查看指定 Plog。

【LLM 工具】
支持工具调用的模型可只读地搜索与查看 PuzzleCat 内容；登录、退出、答题和个人资料仍需显式使用上述 /pc 指令。"""
