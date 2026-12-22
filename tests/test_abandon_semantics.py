"""0.35.0: abandoning a round must not look like a resignation/victory in-game.

The shell's 放弃本局 flow calls ``_settle_stopped_room`` before finishing the
room.  Checkers used to fall into ``concede`` there and render a won/lost
board even though the top-level result was stopped.  These tests pin the
optional ``abandon`` hook and the games that use it.
"""

import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astrbot_plugin_play_together.games import GAMES  # noqa: E402
from astrbot_plugin_play_together.state import Room, _settle_stopped_room  # noqa: E402


class _SpyGame:
    def __init__(self):
        self.calls = []

    def abandon(self, data):
        self.calls.append(("abandon", dict(data)))
        data["status"] = "stopped"

    def concede(self, data):
        self.calls.append(("concede", dict(data)))
        data["status"] = "bot_won"


class AbandonHookTests(unittest.TestCase):
    def test_hook_prefers_abandon_when_present(self):
        game = _SpyGame()
        room = Room(scope="s", origin="o", game="spy", phase="playing", updated=1, expires=2, data={"x": 1})
        _settle_stopped_room(room, {"spy": game})
        self.assertEqual([name for name, _ in game.calls], ["abandon"])
        self.assertEqual(room.data["status"], "stopped")

    def test_old_games_without_abandon_keep_concede_fallback(self):
        class Legacy:
            def __init__(self): self.called = None
            def concede(self, data): self.called = data; data["status"] = "stopped"
        legacy = Legacy()
        room = Room(scope="s", origin="o", game="legacy", phase="playing", updated=1, expires=2, data={"x": 2})
        _settle_stopped_room(room, {"legacy": legacy})
        self.assertIs(legacy.called, room.data)
        self.assertEqual(room.data["status"], "stopped")

    def test_broken_hook_never_breaks_stop(self):
        class Broken:
            def abandon(self, data): raise RuntimeError("boom")
        room = Room(scope="s", origin="o", game="broken", phase="playing", updated=1, expires=2, data={})
        _settle_stopped_room(room, {"broken": Broken()})
        self.assertEqual(room.data, {})


class NewGameAbandonViewTests(unittest.TestCase):
    def stop_first(self, key):
        game = GAMES[key]
        data = game.start({}, random.Random(11))
        room = Room(scope="s", origin="o", game=key, phase="playing", updated=1, expires=2, data=data)
        _settle_stopped_room(room, GAMES)
        return game, data, game.public(data, "human")

    def test_checkers_abandon_is_stopped_and_concede_is_a_loss(self):
        game, data, view = self.stop_first("checkers")
        self.assertEqual((view["status"], view["outcome"], view["finished"], view["next"]),
                         ("stopped", "stopped", True, "finished"))
        self.assertEqual(view["legal_moves"], [])
        self.assertNotIn(view["status"], {"user_won", "bot_won"})
        # A fresh round still treats 认输 as a real loss for the records.
        other = game.start({}, random.Random(11))
        turn = game.concede(other)
        lost = game.public(other, "human")
        self.assertEqual((lost["status"], lost["outcome"], turn.outcome), ("bot_won", "bot_won", "bot_won"))
        self.assertEqual(lost["end_reason"], "resigned")

    def test_checkers_abandon_never_overrides_a_finished_result(self):
        game = GAMES["checkers"]
        data = game.start({}, random.Random(11))
        game.concede(data)
        room = Room(scope="s", origin="o", game="checkers", phase="finished", updated=1, expires=2, data=data)
        _settle_stopped_room(room, GAMES)
        self.assertEqual(game.public(data, "human")["status"], "bot_won")

    def test_battleship_abandon_is_stopped_while_concede_is_a_loss(self):
        game, data, view = self.stop_first("battleship")
        self.assertEqual((view["status"], view["outcome"], view["finished"], view["next"]),
                         ("stopped", "stopped", True, "finished"))
        self.assertEqual(view["end_reason"], "abandoned")
        self.assertNotIn(view["status"], {"user_won", "bot_won"})
        self.assertFalse(view.get("new_best_shots", False))
        self.assertIsNone(game.ai_delay(data))
        other = game.start({}, random.Random(11))
        turn = game.concede(other)
        lost = game.public(other, "human")
        self.assertEqual((lost["status"], lost["outcome"], turn.outcome), ("bot_won", "bot_won", "bot_won"))
        self.assertEqual(lost["end_reason"], "conceded")

    def test_battleship_abandon_during_placing_is_safe(self):
        game = GAMES["battleship"]
        data = game.start({}, random.Random(11))
        self.assertEqual(data["status"], "placing")
        room = Room(scope="s", origin="o", game="battleship", phase="playing", updated=1, expires=2, data=data)
        _settle_stopped_room(room, GAMES)
        view = game.public(data, "human")
        self.assertEqual((view["status"], view["outcome"], view["stage"]), ("stopped", "stopped", "placing"))
        # No more actions possible; a fresh start/restart works.
        stale = game.advance(data, '{"action":"fire","row":0,"col":0}', random.Random(1))
        self.assertTrue(stale.finished)

    def test_mastermind_and_nonogram_settle_as_stopped_without_abandon(self):
        for key in ("mastermind", "nonogram"):
            with self.subTest(game=key):
                game, _data, view = self.stop_first(key)
                self.assertEqual((view["status"], view["outcome"], view["finished"], view["next"]),
                                 ("stopped", "stopped", True, "finished"))
                # Never recorded as a played round.
                self.assertNotIn(view["outcome"], {"user_won", "bot_won", "puzzle_win", "puzzle_over"})

    def test_checkers_abandon_then_restart_gives_a_clean_round(self):
        game, data, _view = self.stop_first("checkers")
        fresh = game.restart({}, random.Random(12), game.public(data, "human"))
        view = game.public(fresh, "human")
        self.assertEqual((view["status"], view["finished"], view["next"]), ("playing", False, "human"))
        self.assertEqual(len(view["legal_moves"]), 7)

    def test_battleship_abandon_then_restart_gives_a_clean_round(self):
        game, data, _view = self.stop_first("battleship")
        fresh = game.restart({}, random.Random(12), game.public(data, "human"))
        view = game.public(fresh, "human")
        self.assertEqual((view["status"], view["stage"], view["finished"], view["next"]),
                         ("placing", "placing", False, "human"))
        self.assertEqual(view["shots"], 0)


if __name__ == "__main__":
    unittest.main()
