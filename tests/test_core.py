from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from astrbot_plugin_puzzlecat.puzzlecat_api import PuzzleCatApi, PuzzleCatApiError
from astrbot_plugin_puzzlecat.main import (
    _choose_user,
    _help_detail_text,
    _help_text,
    _is_correct,
    _parse_params,
    _parse_plog_target,
    _tool_puzzle_params,
    _tool_text_with_images,
)
from astrbot_plugin_puzzlecat.puzzlecat_format import generic_detail_text, puzzle_detail_text, rich_content, user_text
from astrbot_plugin_puzzlecat.puzzlecat_store import PuzzleCatStore


class PuzzleCatCoreTests(unittest.TestCase):
    def test_password_digest_matches_frontend_md5(self):
        self.assertEqual(
            PuzzleCatApi.password_digest("secret", "User@Example.COM"),
            "dbe654dc6820a6f4d4e008932a0b9c5e",
        )

    def test_html_content_preserves_text_and_images(self):
        text, images = rich_content(
            {"type": "html", "data": '<p>题干<br>第二行</p><img src="/api/creator/assets/x/file">'}
        )
        self.assertEqual(text, "题干\n第二行")
        self.assertEqual(images, ["https://puzzle.cat/api/creator/assets/x/file"])

    def test_current_puzzle_and_login_are_persistent(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            store = PuzzleCatStore(Path(temp_dir))
            store.save_login("qq:1", "token", "refresh", {"id": "user"})
            self.assertEqual(store.get_login("qq:1")["refreshToken"], "refresh")
            store.save_current_puzzle("qq:1:session", "abc", "示例题")
            self.assertEqual(store.get_current_puzzle("qq:1:session")["puzzle_id"], "abc")

    def test_puzzle_detail_contains_required_stats(self):
        text, images = puzzle_detail_text(
            {
                "id": "abc",
                "title": "示例题",
                "authors": [{"nickname": "作者"}],
                "tags": ["中文"],
                "ratingSummary": {"average": 4.2},
                "solveCount": 4,
                "viewCount": 8,
                "flavorText": "风味文本",
                "content": {"type": "html", "data": "<p>题干</p>"},
            }
        )
        self.assertIn("通过率：50%", text)
        self.assertIn("【Flavortext】", text)
        self.assertFalse(images)

    def test_puzzle_detail_reads_frontend_rating_and_cooldown_policy(self):
        text, _ = puzzle_detail_text(
            {
                "title": "示例题",
                "ratingSummary": {"avgStars": 3.8},
                "answerPolicy": {"mode": "fixed_cooldown", "cooldownMinutes": 2},
            }
        )
        self.assertIn("评分：3.8", text)
        self.assertIn("答错冷却：120 秒", text)

    def test_hunt_detail_includes_text_faq_and_puzzle_count(self):
        text, _ = generic_detail_text(
            "hunt",
            {"title": "Hunt", "faq": "请勿剧透", "puzzleIndex": [{}, {}]},
        )
        self.assertIn("【FAQ】\n请勿剧透", text)
        self.assertIn("题目数量：2", text)

    def test_submit_result_uses_frontend_result_status(self):
        self.assertTrue(_is_correct({"result": "correct"}))
        self.assertTrue(_is_correct({"result": "already_solved"}))
        self.assertFalse(_is_correct({"result": "incorrect"}))

    def test_user_lookup_falls_back_to_public_leaderboard(self):
        class PublicLookupApi(PuzzleCatApi):
            def __init__(self):
                self.store = None
                self.calls = []

            async def request(self, user_key, method, path, **kwargs):
                self.calls.append((path, kwargs.get("require_login", False)))
                if path == "/leaderboard/solvers":
                    return {"data": {"items": [{"user": {"id": "friend", "nickname": "凌风cold"}}]}}
                raise PuzzleCatApiError("not available", status=401)

        api = PublicLookupApi()
        import asyncio

        users = asyncio.run(api.find_users(None, "凌风cold"))
        self.assertEqual(users, [{"id": "friend", "nickname": "凌风cold"}])
        self.assertTrue(all(not require_login for _, require_login in api.calls))

    def test_user_summary_uses_safe_profile_stats(self):
        text = user_text(
            {
                "nickname": "测试用户",
                "email": "must-not-be-rendered@example.com",
                "stats": {"puzzleSolved": 12, "successRate": 0.75, "badgeCount": 2},
                "finishedHunts": [{}, {}],
                "followerCount": 3,
                "followingCount": 4,
            }
        )
        self.assertIn("已解谜题：12", text)
        self.assertIn("通过率：75%", text)
        self.assertIn("完成 Hunt：2", text)
        self.assertNotIn("must-not-be-rendered", text)

    def test_user_choice_requires_an_exact_name_match(self):
        candidates = [{"id": "unrelated", "nickname": "其他用户"}]
        self.assertIsNone(_choose_user(candidates, "不存在的用户"))
        self.assertEqual(_choose_user(candidates, "其他用户"), candidates[0])

    def test_llm_puzzle_params_are_bounded_and_preserve_filters(self):
        params = _tool_puzzle_params(
            keyword="字谜",
            page=0,
            limit=99,
            tag="中文",
            rating_min=4,
            pass_rate_min=50,
        )
        self.assertEqual(params["page"], 1)
        self.assertEqual(params["pageSize"], 10)
        self.assertEqual(params["search"], "字谜")
        self.assertEqual(params["tag"], "中文")
        self.assertEqual(params["ratingMin"], 4.0)
        self.assertEqual(params["passRateMin"], 50.0)

    def test_llm_detail_appends_only_unique_image_links(self):
        output = _tool_text_with_images("题目", ["https://a.example/image", "https://a.example/image"])
        self.assertEqual(output.count("https://a.example/image"), 1)
        self.assertIn("【图片链接】", output)

    def test_plog_target_accepts_url_and_board_prefix(self):
        self.assertEqual(_parse_plog_target("writeup/article"), ("writeup", "article"))
        self.assertEqual(
            _parse_plog_target("https://puzzle.cat/plog/writeup/article"),
            ("writeup", "article"),
        )

    def test_help_mentions_private_login_and_detail_command(self):
        self.assertIn("登录请私聊", _help_text())
        self.assertIn("/pc help detail", _help_text())
        self.assertIn("/pc answer <答案>", _help_detail_text())
        self.assertIn("/pc puzzles page=2 pageSize=20", _help_detail_text())
        self.assertIn("/pc random tag=中文", _help_detail_text())

    def test_puzzle_page_supports_number_shortcut_and_parameter(self):
        self.assertEqual(_parse_params("2", {"sortBy": "featured_preferred"})["page"], 2)
        self.assertEqual(
            _parse_params("page=2 pageSize=20", {"sortBy": "featured_preferred"})["page"],
            2,
        )


if __name__ == "__main__":
    unittest.main()
