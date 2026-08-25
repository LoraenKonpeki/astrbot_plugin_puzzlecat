from __future__ import annotations

import re
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin


SITE_BASE = "https://puzzle.cat"


class _ContentParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.images: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag in {"p", "div", "section", "article", "br", "li", "h1", "h2", "h3", "h4", "h5", "h6"}:
            self.parts.append("\n")
        if tag == "img" and values.get("src"):
            self.images.append(urljoin(SITE_BASE, values["src"]))

    def handle_endtag(self, tag: str) -> None:
        if tag in {"p", "div", "section", "article", "li", "h1", "h2", "h3", "h4", "h5", "h6"}:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def _html_content(value: str) -> tuple[str, list[str]]:
    parser = _ContentParser()
    parser.feed(value)
    text = re.sub(r"[ \t]+\n", "\n", "".join(parser.parts))
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    markdown_images = re.findall(r"!\[[^\]]*\]\((https?://[^)\s]+)\)", value)
    return text, list(dict.fromkeys(parser.images + markdown_images))


def rich_content(value: Any) -> tuple[str, list[str]]:
    if value is None:
        return "", []
    if isinstance(value, dict):
        raw = value.get("data") or value.get("content") or value.get("text") or ""
        content_type = str(value.get("type") or "").lower()
        if content_type == "html" or "<" in str(raw):
            return _html_content(str(raw))
        return str(raw).strip(), []
    text = str(value).strip()
    if "<" in text and ">" in text:
        return _html_content(text)
    images = re.findall(r"!\[[^\]]*\]\((https?://[^)\s]+)\)", text)
    text = re.sub(r"!\[[^\]]*\]\([^)\s]+\)", "", text).strip()
    return text, images


def authors(value: Any) -> str:
    if not isinstance(value, list):
        return "未知"
    names = []
    for item in value:
        if isinstance(item, dict):
            name = item.get("nickname") or item.get("name") or item.get("displayName")
            if name:
                names.append(str(name))
    return "、".join(names) or "未知"


def tags(value: Any) -> str:
    if not isinstance(value, list):
        return ""
    return "、".join(str(item) for item in value if item is not None)


def _first(mapping: dict[str, Any], *keys: str, default: Any = "") -> Any:
    for key in keys:
        value = mapping.get(key)
        if value not in (None, ""):
            return value
    return default


def _rating(mapping: dict[str, Any]) -> str:
    summary = mapping.get("ratingSummary")
    if isinstance(summary, dict):
        value = _first(summary, "average", "avgRating", "avgStars", "rating", default="")
    else:
        value = _first(mapping, "avgRating", "rating", default="")
    try:
        return f"{float(value):.1f}" if value != "" else "暂无"
    except (TypeError, ValueError):
        return str(value or "暂无")


def truncate(text: str, limit: int = 3400) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def puzzle_list_text(items: list[dict[str, Any]], page: int, total: int) -> str:
    lines = [f"PuzzleCat 谜题列表 | 第 {page} 页，共 {total} 题"]
    for index, item in enumerate(items, 1):
        solved = "已通过" if item.get("isSolved") else "未通过"
        views = _first(item, "viewCount", default=0)
        solves = _first(item, "solveCount", default=0)
        rate = f"{round(100 * solves / views)}%" if isinstance(views, (int, float)) and views else "-"
        lines.append(
            f"{index}. {item.get('title') or '未命名'} [{item.get('id')}]\n"
            f"   {authors(item.get('authors'))} | 评分 {_rating(item)} | {solved}\n"
            f"   {solves} 人通过 / {views} 浏览 / 通过率 {rate}"
        )
    lines.append("使用 /pc puzzle <序号或题目 ID> 查看详情。")
    return "\n".join(lines)


def puzzle_detail_text(puzzle: dict[str, Any], cooldown: dict[str, Any] | None = None) -> tuple[str, list[str]]:
    flavor, flavor_images = rich_content(puzzle.get("flavorText"))
    content, content_images = rich_content(puzzle.get("content"))
    views = _first(puzzle, "viewCount", default=0)
    solves = _first(puzzle, "solveCount", default=0)
    rate = f"{round(100 * solves / views)}%" if isinstance(views, (int, float)) and views else "-"
    policy = puzzle.get("answerPolicy") if isinstance(puzzle.get("answerPolicy"), dict) else {}
    answer_cd = _first(policy, "wrongAnswerCooldownSeconds", "cooldownSeconds", default="")
    if answer_cd == "" and policy.get("mode") != "none":
        minutes = _first(policy, "cooldownMinutes", default="")
        try:
            answer_cd = int(float(minutes) * 60)
        except (TypeError, ValueError):
            answer_cd = ""
    lines = [
        f"{puzzle.get('title') or '未命名谜题'}\nID: {puzzle.get('id')}",
        f"作者：{authors(puzzle.get('authors'))}\n标签：{tags(puzzle.get('tags')) or '无'}",
        f"评分：{_rating(puzzle)} | 通过：{solves} | 浏览：{views} | 通过率：{rate}",
    ]
    if flavor:
        lines.append(f"【Flavortext】\n{flavor}")
    if content:
        lines.append(f"【题目】\n{content}")
    if answer_cd:
        lines.append(f"答错冷却：{answer_cd} 秒")
    if cooldown:
        remaining = _first(cooldown, "remainingSeconds", "remaining", "cooldownSeconds", default=0)
        try:
            if cooldown.get("inCooldown") and float(remaining) > 0:
                lines.append(f"当前仍需等待 {int(float(remaining))} 秒后才能作答。")
        except (TypeError, ValueError):
            pass
    lines.append("本题已在当前会话保留 1 小时；使用 /pc answer <答案> 提交。")
    return truncate("\n\n".join(lines)), list(dict.fromkeys(flavor_images + content_images))


def content_list_text(kind: str, items: list[dict[str, Any]], page: int, total: int) -> str:
    labels = {"hunts": "Puzzlehunt", "activities": "活动", "plogs": "Plog"}
    lines = [f"PuzzleCat {labels.get(kind, kind)} | 第 {page} 页，共 {total} 条"]
    for index, item in enumerate(items, 1):
        item_id = item.get("id") or item.get("slug") or "-"
        summary = str(item.get("summary") or "").strip().replace("\n", " ")
        meta = []
        if item.get("status"):
            meta.append(str(item["status"]))
        if item.get("startAt"):
            meta.append(str(item["startAt"])[:16].replace("T", " "))
        if kind == "plogs":
            meta.append(f"{item.get('viewCount', 0)} 浏览")
        lines.append(
            f"{index}. {item.get('title') or '未命名'} [{item_id}]"
            + (f"\n   {' | '.join(meta)}" if meta else "")
            + (f"\n   {truncate(summary, 180)}" if summary else "")
        )
    return "\n".join(lines)


def generic_detail_text(kind: str, item: dict[str, Any]) -> tuple[str, list[str]]:
    summary, summary_images = rich_content(item.get("summary") or item.get("description"))
    content, content_images = rich_content(
        item.get("content") or item.get("contentDataPublic") or item.get("body")
    )
    image_urls = summary_images + content_images
    for key in ("coverUrl", "coverThumbnailUrl", "headerImage"):
        value = item.get(key)
        if isinstance(value, str) and value.startswith(("http://", "https://")):
            image_urls.append(value)
    lines = [f"{item.get('title') or '未命名'}\nID: {item.get('id') or item.get('slug') or '-'}"]
    if item.get("status"):
        lines.append(f"状态：{item['status']}")
    if item.get("tags"):
        lines.append(f"标签：{tags(item['tags'])}")
    if item.get("startAt") or item.get("endAt"):
        lines.append(f"时间：{item.get('startAt') or '-'} 至 {item.get('endAt') or '未结束'}")
    if summary:
        lines.append(f"【简介】\n{summary}")
    if content and content != summary:
        lines.append(f"【正文】\n{content}")
    if kind == "hunt":
        rules, rule_images = rich_content(item.get("rulesText"))
        if rules:
            lines.append(f"【规则】\n{rules}")
        image_urls.extend(rule_images)
        faq = item.get("faq")
        if isinstance(faq, str) and faq.strip():
            lines.append(f"【FAQ】\n{faq.strip()}")
        if isinstance(faq, list):
            faq_lines = []
            for entry in faq:
                if not isinstance(entry, dict):
                    continue
                question = entry.get("question") or entry.get("title")
                answer, faq_images = rich_content(entry.get("answer") or entry.get("content"))
                if question or answer:
                    faq_lines.append(f"{question or '问'}：{answer}".strip())
                image_urls.extend(faq_images)
            if faq_lines:
                lines.append("【FAQ】\n" + "\n".join(faq_lines))
        puzzle_index = item.get("puzzleIndex")
        if isinstance(puzzle_index, list):
            lines.append(f"题目数量：{len(puzzle_index)}")
    return truncate("\n\n".join(lines)), list(dict.fromkeys(image_urls))


def user_text(user: dict[str, Any], overview: dict[str, Any] | None = None) -> str:
    overview = overview or {}
    base = user.get("user") if isinstance(user.get("user"), dict) else user
    lines = [f"{base.get('nickname') or 'PuzzleCat 用户'}\nID: {base.get('id') or '-'}"]
    if base.get("bio"):
        lines.append(f"简介：{base['bio']}")
    verification = base.get("authorVerification")
    if isinstance(verification, dict) and verification.get("tier"):
        lines.append(f"作者认证：{verification['tier']}")
    values = {**base, **overview}
    stats = values.get("stats") if isinstance(values.get("stats"), dict) else {}
    labels = {
        "solveCount": "已解谜题",
        "createdPuzzleCount": "出题数量",
        "passRate": "通过率",
        "viewCount": "总浏览",
        "badgeCount": "勋章",
    }
    stats = [f"{label}：{values[key]}" for key, label in labels.items() if values.get(key) is not None]
    profile_stats = values.get("stats") if isinstance(values.get("stats"), dict) else {}
    profile_labels = {
        "puzzleSolved": "已解谜题",
        "puzzleCreated": "出题数量",
        "attemptCount": "作答次数",
        "avgPuzzleRating": "平均评分",
        "badgeCount": "勋章",
    }
    existing_labels = {line.split("：", 1)[0] for line in stats}
    for key, label in profile_labels.items():
        if label not in existing_labels and profile_stats.get(key) is not None:
            stats.append(f"{label}：{profile_stats[key]}")
    success_rate = profile_stats.get("successRate", values.get("passRate"))
    if success_rate is not None and "通过率" not in existing_labels:
        try:
            rate = float(success_rate)
            stats.append(f"通过率：{rate * 100:.0f}%" if 0 <= rate <= 1 else f"通过率：{rate:.0f}%")
        except (TypeError, ValueError):
            stats.append(f"通过率：{success_rate}")
    collection_counts = (
        ("solvedPuzzles", "hideSolvedPuzzles", "已解谜题"),
        ("createdPuzzles", None, "出题数量"),
        ("createdHunts", None, "创建 Hunt"),
        ("finishedHunts", "hideSolvedHunts", "完成 Hunt"),
    )
    rendered_labels = {line.split("：", 1)[0] for line in stats}
    for key, hidden_key, label in collection_counts:
        if label in rendered_labels or (hidden_key and values.get(hidden_key)):
            continue
        items = values.get(key)
        if isinstance(items, list):
            stats.append(f"{label}：{len(items)}")
            rendered_labels.add(label)
    if not values.get("hideFollowersList") and values.get("followerCount") is not None:
        stats.append(f"关注者：{values['followerCount']}")
    if not values.get("hideFollowingList") and values.get("followingCount") is not None:
        stats.append(f"正在关注：{values['followingCount']}")
    if stats:
        lines.append("\n".join(stats))
    return truncate("\n".join(lines), 2000)
