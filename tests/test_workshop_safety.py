import copy
import json
import random
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astrbot_plugin_play_together.browser_game import (  # noqa: E402
    BrowserGame,
    MAX_CHECKPOINT_DEPTH,
    checkpoint_depth_ok,
)
from astrbot_plugin_play_together.framework import committed_scene, room_game  # noqa: E402
from astrbot_plugin_play_together.games import GAMES  # noqa: E402
from astrbot_plugin_play_together.studio_games import Adventure  # noqa: E402


class WorkshopSafetyTests(unittest.TestCase):
    def test_checkpoint_depth_is_bounded_without_python_recursion(self):
        nested = 0
        for _ in range(MAX_CHECKPOINT_DEPTH):
            nested = [nested]
        self.assertTrue(checkpoint_depth_ok(nested))
        self.assertFalse(checkpoint_depth_ok([nested]))

        value = {"state": 1}
        for _ in range(MAX_CHECKPOINT_DEPTH + 2):
            value = {"next": value}
        self.assertFalse(checkpoint_depth_ok(value))

    def test_browser_game_rejects_deep_checkpoint_before_mutating(self):
        game = BrowserGame({"name": "深井", "description": "测试用", "html": "<p>x</p>", "script": ""}, 1)
        data = game.start({}, random.Random(0))
        before = copy.deepcopy(data)
        nested = 0
        for _ in range(MAX_CHECKPOINT_DEPTH + 2):
            nested = [nested]
        with self.assertRaises(ValueError):
            game.advance(data, json.dumps({"state": nested}), random.Random(0))
        self.assertEqual(data, before)

        accepted = {"level": 3, "bag": [{"name": "钥匙", "count": 2}], "done": False}
        turn = game.advance(data, json.dumps({"state": accepted}), random.Random(0))
        self.assertFalse(turn.finished)
        self.assertEqual(data["checkpoint"], accepted)

    def test_open_adventure_keeps_its_original_name_and_definition(self):
        old_definition = {
            "name": "旧灯塔", "description": "旧版简介", "start": "dock",
            "nodes": {"dock": {"title": "码头", "text": "旧版码头。", "ending": "end"}},
        }
        new_definition = {
            "name": "新灯塔", "description": "新版简介", "start": "top",
            "nodes": {"top": {"title": "塔顶", "text": "新版塔顶。", "ending": "end"}},
        }
        current = Adventure(new_definition, 2)
        room = SimpleNamespace(game="studio_lighthouse", data={"definition": old_definition, "version": 1})
        handler = room_game(room, {"studio_lighthouse": current})
        self.assertIsInstance(handler, Adventure)
        self.assertEqual(handler.name, "旧灯塔")
        self.assertEqual(handler.description, "旧版简介")
        self.assertEqual(handler.definition["nodes"]["dock"]["text"], "旧版码头。")

    def test_puzzle_outcomes_have_explicit_chat_result_labels(self):
        game = GAMES["merge_2048"]
        data = game.start({}, random.Random(1))
        view = game.public(data)
        for outcome, label in (("puzzle_win", "用户完成挑战"), ("puzzle_over", "挑战结束，未完成目标")):
            scene = committed_scene({"game": "merge_2048", "phase": "finished", "outcome": outcome, "view": view})
            self.assertEqual(scene["result"], label)


if __name__ == "__main__":
    unittest.main()
